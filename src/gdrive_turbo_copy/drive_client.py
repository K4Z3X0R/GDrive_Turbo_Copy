"""Concrete Drive API client.

This is the only core module (besides :mod:`auth`) that imports Google
libraries. It implements :class:`~gdrive_turbo_copy.models.DriveClientProtocol`,
wraps every call in :func:`~gdrive_turbo_copy.retry.execute_with_retry`, and
routes operations through an optional adaptive concurrency controller.

A fresh ``service`` object is built per thread (Google's client objects are not
thread-safe) via the injected ``service_factory``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from typing import Callable

from .concurrency import AdaptiveConcurrencyController
from .logging_utils import get_logger
from .models import FOLDER_MIME, OperationType
from .retry import (
    RetryEvent,
    RetryPolicy,
    execute_with_retry,
    parse_http_error,
    parse_retry_after,
)

_FILE_SUBFIELDS = (
    "id,name,mimeType,size,md5Checksum,shortcutDetails,resourceKey,driveId,"
    "capabilities(canCopy),appProperties,trashed,modifiedTime,createdTime,description"
)
_LIST_FIELDS = f"files({_FILE_SUBFIELDS}),nextPageToken"
_LIST_FIELDS_WITH_PARENTS = f"files({_FILE_SUBFIELDS},parents),nextPageToken"
_FILE_FIELDS = f"{_FILE_SUBFIELDS},parents"
# Enough for the copier to verify a copy straight from the copy response,
# avoiding a second metadata round-trip per file (~2x fewer API calls).
_COPY_RETURN_FIELDS = "id,name,mimeType,size,md5Checksum,appProperties"
_RESOURCE_KEYS_HEADER = "X-Goog-Drive-Resource-Keys"


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


class DriveClient:
    def __init__(
        self,
        service_factory: Callable[[], object],
        *,
        controller: AdaptiveConcurrencyController | None = None,
        retry_policy: RetryPolicy | None = None,
        pacer: object | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._factory = service_factory
        self._local = threading.local()
        self._controller = controller
        self._policy = retry_policy or RetryPolicy()
        self._pacer = pacer
        self._logger = logger or get_logger("drive")
        self._meta_lock = threading.Lock()
        # File/folder ID -> resourceKey (from share links & API metadata), sent
        # via X-Goog-Drive-Resource-Keys so link-shared items don't 404/403.
        self._resource_keys: dict[str, str] = {}
        # Folder ID -> Shared Drive ID (from API metadata), used to scope
        # files.list queries with corpora="drive" + driveId for faster listing
        # without ever breaking cross-drive shortcuts.
        self._folder_drive_ids: dict[str, str] = {}

    # -- internals ----------------------------------------------------------

    def register_resource_key(self, file_id: str | None, resource_key: str | None) -> None:
        """Register a Drive ``resourceKey`` so subsequent requests send the header."""
        if file_id and resource_key:
            with self._meta_lock:
                self._resource_keys[file_id] = resource_key

    def _observe_item(self, item: object) -> None:
        if not isinstance(item, dict):
            return
        fid = item.get("id")
        rkey = item.get("resourceKey")
        did = item.get("driveId")
        shortcut = item.get("shortcutDetails") or {}
        t_id = shortcut.get("targetId") if isinstance(shortcut, dict) else None
        t_key = shortcut.get("targetResourceKey") if isinstance(shortcut, dict) else None
        if not (rkey or did or t_key):
            return
        with self._meta_lock:
            if fid and rkey:
                self._resource_keys[fid] = str(rkey)
            if fid and did and item.get("mimeType") in (None, FOLDER_MIME):
                self._folder_drive_ids[fid] = str(did)
            if t_id and t_key:
                self._resource_keys[str(t_id)] = str(t_key)

    def _observe_items(self, items: Iterable[object]) -> None:
        for item in items:
            self._observe_item(item)

    def _resource_key_header_for(self, file_ids: Iterable[str]) -> str | None:
        pairs: list[str] = []
        seen: set[str] = set()
        with self._meta_lock:
            for fid in file_ids:
                if not fid or fid in seen:
                    continue
                seen.add(fid)
                rkey = self._resource_keys.get(fid)
                if rkey:
                    pairs.append(f"{fid}/{rkey}")
        return ",".join(pairs) if pairs else None

    def _attach_resource_keys(self, req: object, file_ids: Iterable[str]) -> object:
        header_val = self._resource_key_header_for(file_ids)
        if header_val:
            headers = getattr(req, "headers", None)
            if isinstance(headers, dict):
                headers[_RESOURCE_KEYS_HEADER] = header_val
        return req

    def _drive_scope_for(self, folder_ids: list[str]) -> dict[str, str]:
        """Return ``{"corpora": "drive", "driveId": ...}`` when all folders share
        one known Shared Drive; empty dict otherwise (safe for My Drive & mixed)."""
        if not folder_ids:
            return {}
        with self._meta_lock:
            drive_ids = [self._folder_drive_ids.get(fid) for fid in folder_ids]
        if drive_ids[0] and all(d == drive_ids[0] for d in drive_ids):
            return {"corpora": "drive", "driveId": drive_ids[0]}
        return {}

    def _svc(self):
        svc = getattr(self._local, "svc", None)
        if svc is None:
            svc = self._factory()
            self._local.svc = svc
        return svc

    def _run(self, op: OperationType, build_request: Callable[[], object]):
        if self._controller is not None:
            with self._controller.slot(op):
                return self._exec(op, build_request)
        return self._exec(op, build_request)

    def _exec(self, op: OperationType, build_request: Callable[[], object]):
        def notify_throttle(reason: str, status: int | None, retry_after: float | None) -> None:
            is_throttle = status == 429 or reason.lower() in (
                "ratelimitexceeded",
                "userratelimitexceeded",
            )
            if not is_throttle:
                return
            if self._controller is not None:
                self._controller.record_throttle(op)
            if self._pacer is not None:
                self._pacer.record_throttle(retry_after=retry_after)

        def on_event(event: RetryEvent) -> None:
            # A 429 or a rate-limit 403 means "slow down": tell both the
            # concurrency controller and the adaptive pacer to back off. Any
            # Retry-After is forwarded so the pacer can open a global cooldown.
            notify_throttle(event.reason, event.status, event.retry_after)

        def call():
            # Proactive pacing applies to every actual HTTP attempt (incl. retries).
            if self._pacer is not None:
                self._pacer.acquire()
            return build_request().execute()

        try:
            result = execute_with_retry(
                call,
                operation=op.value,
                policy=self._policy,
                logger=self._logger,
                on_event=on_event,
            )
        except Exception as exc:
            # Forward throttle/Retry-After from the final failed attempt too
            # (execute_with_retry only emits on_event when another retry follows).
            reason, _, status = parse_http_error(exc)
            notify_throttle(reason, status, parse_retry_after(exc))
            raise
        if self._controller is not None:
            self._controller.record_success(op)
        if self._pacer is not None:
            self._pacer.record_success()
        return result

    # -- protocol -----------------------------------------------------------

    def list_children(
        self,
        folder_id: str,
        *,
        exclude_substrings: Iterable[str] = (),
        order_by: str | None = None,
        page_token: str | None = None,
    ):
        query = f"'{_escape(folder_id)}' in parents and trashed = false"
        excludes = [s for s in exclude_substrings if s]
        if excludes:
            clause = " and ".join(f"not name contains '{_escape(s)}'" for s in excludes)
            query += f" and ({clause})"

        def build():
            kwargs: dict = dict(
                q=query,
                pageSize=1000,
                fields=_LIST_FIELDS,
                pageToken=page_token,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            # Only send orderBy when explicitly requested (e.g. root pagination):
            # Drive's server-side sorting (especially createdTime) is slow and
            # prone to 503 timeouts on large folders and Shared Drives.
            if order_by:
                kwargs["orderBy"] = order_by
            kwargs.update(self._drive_scope_for([folder_id]))
            return self._attach_resource_keys(self._svc().files().list(**kwargs), (folder_id,))

        res = self._run(OperationType.LIST, build)
        files = res.get("files", [])
        self._observe_items(files)
        return files, res.get("nextPageToken")

    def list_children_multi(
        self,
        parent_ids: list[str],
        *,
        exclude_substrings: Iterable[str] = (),
        page_token: str | None = None,
    ):
        if not parent_ids:
            return [], None
        # OR the parents into one query (rclone-style fast-list). Results carry
        # `parents` so the caller can map each file back to its source folder.
        parent_clause = " or ".join(f"'{_escape(pid)}' in parents" for pid in parent_ids)
        query = f"({parent_clause}) and trashed = false"
        excludes = [s for s in exclude_substrings if s]
        if excludes:
            clause = " and ".join(f"not name contains '{_escape(s)}'" for s in excludes)
            query += f" and ({clause})"

        def build():
            # Omit orderBy: sorting across up to 50 OR'd parents slows Drive down
            # and causes 503 timeouts; the copier does not need sorted children.
            kwargs: dict = dict(
                q=query,
                pageSize=1000,
                fields=_LIST_FIELDS_WITH_PARENTS,
                pageToken=page_token,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            kwargs.update(self._drive_scope_for(parent_ids))
            return self._attach_resource_keys(self._svc().files().list(**kwargs), parent_ids)

        res = self._run(OperationType.LIST, build)
        files = res.get("files", [])
        self._observe_items(files)
        return files, res.get("nextPageToken")

    def get_metadata(self, file_id: str, *, fields: str | None = None):
        def build():
            return self._attach_resource_keys(
                self._svc().files().get(
                    fileId=file_id, fields=fields or _FILE_FIELDS, supportsAllDrives=True
                ),
                (file_id,),
            )

        res = self._run(OperationType.METADATA, build)
        self._observe_item(res)
        return res

    def copy_file(
        self,
        file_id: str,
        body: dict,
        *,
        ignore_default_visibility: bool = False,
        keep_revision_forever: bool = False,
    ):
        def build():
            kwargs = dict(
                fileId=file_id, body=body, fields=_COPY_RETURN_FIELDS, supportsAllDrives=True
            )
            if ignore_default_visibility:
                kwargs["ignoreDefaultVisibility"] = True
            if keep_revision_forever:
                kwargs["keepRevisionForever"] = True
            key_ids = [file_id, *(body.get("parents") or ())]
            return self._attach_resource_keys(self._svc().files().copy(**kwargs), key_ids)

        return self._run(OperationType.COPY, build)

    def create_folder(self, name: str, parent_id: str, *, app_properties: dict | None = None):
        body = {"name": name, "mimeType": FOLDER_MIME, "parents": [parent_id]}
        if app_properties:
            body["appProperties"] = app_properties

        def build():
            return self._attach_resource_keys(
                self._svc().files().create(body=body, fields="id", supportsAllDrives=True),
                (parent_id,),
            )

        res = self._run(OperationType.CREATE_FOLDER, build)
        new_id = res.get("id") if isinstance(res, dict) else None
        if new_id:
            with self._meta_lock:
                parent_drive = self._folder_drive_ids.get(parent_id)
                if parent_drive:
                    self._folder_drive_ids[new_id] = parent_drive
        return res

    def search(
        self,
        query: str,
        *,
        fields: str | None = None,
        page_size: int = 100,
        page_token: str | None = None,
    ):
        def build():
            return self._svc().files().list(
                q=query,
                fields=fields or _LIST_FIELDS,
                pageSize=page_size,
                pageToken=page_token,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )

        res = self._run(OperationType.LIST, build)
        return res.get("files", []), res.get("nextPageToken")

    def get_media(self, file_id: str) -> bytes:
        def build():
            return self._attach_resource_keys(
                self._svc().files().get_media(fileId=file_id, supportsAllDrives=True),
                (file_id,),
            )

        return self._run(OperationType.METADATA, build)

    def create_json_file(
        self, name: str, parent_id: str, data: bytes, *, app_properties: dict | None = None
    ):
        from googleapiclient.http import MediaInMemoryUpload

        body: dict = {"name": name, "parents": [parent_id]}
        if app_properties:
            body["appProperties"] = app_properties

        def build():
            # Fresh media per attempt: MediaInMemoryUpload streams are single-use.
            media = MediaInMemoryUpload(data, mimetype="application/json", resumable=False)
            return self._svc().files().create(
                body=body, media_body=media, fields="id", supportsAllDrives=True
            )

        return self._run(OperationType.LOG_UPDATE, build)

    def update_file_content(self, file_id: str, data: bytes):
        from googleapiclient.http import MediaInMemoryUpload

        def build():
            # Fresh media per attempt: MediaInMemoryUpload streams are single-use.
            media = MediaInMemoryUpload(data, mimetype="application/json", resumable=False)
            return self._svc().files().update(
                fileId=file_id, media_body=media, supportsAllDrives=True
            )

        return self._run(OperationType.LOG_UPDATE, build)

    def trash_file(self, file_id: str) -> None:
        def build():
            return self._svc().files().update(
                fileId=file_id, body={"trashed": True}, supportsAllDrives=True
            )

        self._run(OperationType.LOG_UPDATE, build)

    def about_user(self) -> dict:
        def build():
            return self._svc().about().get(fields="user(emailAddress)")

        return self._run(OperationType.METADATA, build)
