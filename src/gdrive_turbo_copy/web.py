"""Local Web UI Cockpit server (stdlib-only HTTP + SSE, Multi-Job Queue).

Run locally via ``gdrive-turbo-copy --web`` or ``gdrive-turbo-copy-web``:

* Binds to ``127.0.0.1`` by default with a per-session CSRF token required on
  all mutating API routes.
* Runs queued copy jobs sequentially (avoiding per-account Drive TPS clashes)
  while each job executes multi-threaded with AIMD pacing and full resume.
* Streams live progress, AIMD TPS telemetry, failed-item details, and logs to
  connected browser tabs over Server-Sent Events (``/api/events``).
* Pure-Python core: injectable ``client_factory`` makes the entire queue and
  HTTP/SSE server unit-testable with ``FakeDriveClient`` and zero credentials.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import secrets
import threading
import time
import uuid
import webbrowser
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from . import __version__
from .auth import describe_auth_environment, fetch_account_identifier, make_service_factory
from .concurrency import AdaptiveConcurrencyController
from .copier import Copier
from .drive_client import DriveClient
from .logging_utils import get_logger
from .models import (
    DEFAULT_MAX_COPY_SIZE_GB,
    DEFAULT_MAX_TPS,
    DEFAULT_WORKERS,
    CopyConfig,
    CopyResult,
    DriveClientProtocol,
    VerifyMode,
    now_iso,
)
from .pacer import make_pacer
from .urls import extract_folder_id
from .web_ui import render_cockpit_html

MAX_JOB_LOG_LINES = 400
MAX_REQUEST_BODY_BYTES = 1024 * 1024  # 1 MiB safety cap


def config_from_payload(payload: dict[str, Any]) -> tuple[CopyConfig | None, list[str]]:
    """Parse and validate a JSON job payload into a :class:`CopyConfig`."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return None, ["Request payload must be a JSON object."]

    def _num(key: str, default: float, cast: type) -> Any:
        raw = payload.get(key, default)
        if raw is None or raw == "":
            return default
        if isinstance(raw, bool):
            errors.append(f"{key} must be a number (got boolean).")
            return default
        try:
            return cast(raw)
        except (TypeError, ValueError):
            errors.append(f"{key} must be a valid {cast.__name__} (got {raw!r}).")
            return default

    raw_mode = payload.get("verify_mode", VerifyMode.CHECKSUM.value)
    try:
        mode = VerifyMode(str(raw_mode))
    except ValueError:
        errors.append(f"verify_mode is invalid: {raw_mode!r}.")
        mode = VerifyMode.CHECKSUM

    raw_excl = payload.get("exclude_substrings", [])
    if isinstance(raw_excl, str):
        excludes = [s.strip() for s in raw_excl.split(",") if s.strip()]
    elif isinstance(raw_excl, list):
        excludes = [str(s).strip() for s in raw_excl if str(s).strip()]
    else:
        excludes = []

    cfg = CopyConfig(
        source_link=str(payload.get("source_link") or "").strip(),
        dest_link=str(payload.get("dest_link") or "").strip(),
        workers=_num("workers", DEFAULT_WORKERS, int),
        max_copy_size_gb=_num("max_copy_size_gb", DEFAULT_MAX_COPY_SIZE_GB, float),
        verify_mode=mode,
        exclude_substrings=excludes,
        dry_run=bool(payload.get("dry_run", False)),
        from_page=_num("from_page", 0, int),
        to_page=_num("to_page", 0, int),
        allow_name_only=bool(payload.get("allow_name_only", False)),
        max_tps=_num("max_tps", DEFAULT_MAX_TPS, float),
        preserve_metadata=bool(payload.get("preserve_metadata", True)),
        ignore_default_visibility=bool(payload.get("ignore_default_visibility", False)),
        keep_revision_forever=bool(payload.get("keep_revision_forever", False)),
        fast_list=bool(payload.get("fast_list", False)),
        skip_completed_folders=bool(payload.get("skip_completed_folders", False)),
    )
    errors.extend(cfg.validate())
    return (cfg if not errors else None), errors


def _config_to_dict(cfg: CopyConfig) -> dict[str, Any]:
    return {
        "source_link": cfg.source_link,
        "dest_link": cfg.dest_link,
        "workers": cfg.workers,
        "max_copy_size_gb": cfg.max_copy_size_gb,
        "verify_mode": cfg.verify_mode.value,
        "exclude_substrings": list(cfg.exclude_substrings),
        "dry_run": cfg.dry_run,
        "from_page": cfg.from_page,
        "to_page": cfg.to_page,
        "allow_name_only": cfg.allow_name_only,
        "max_tps": cfg.max_tps,
        "preserve_metadata": cfg.preserve_metadata,
        "ignore_default_visibility": cfg.ignore_default_visibility,
        "keep_revision_forever": cfg.keep_revision_forever,
        "fast_list": cfg.fast_list,
        "skip_completed_folders": cfg.skip_completed_folders,
    }


@dataclass
class JobRecord:
    id: str
    name: str
    config: CopyConfig
    status: str = "queued"  # queued | running | completed | stopped | failed | error
    created_at: str = field(default_factory=now_iso)
    started_at: str | None = None
    finished_at: str | None = None
    started_mono: float | None = None
    elapsed_sec: float = 0.0
    stats: dict[str, Any] = field(
        default_factory=lambda: {
            "copied": 0,
            "skipped": 0,
            "skipped_folders": 0,
            "failed": 0,
            "prior_failed": 0,
            "copied_bytes": 0,
            "would_copy_count": 0,
            "would_copy_bytes": 0,
            "mb_s": 0.0,
            "files_min": 0.0,
            "pacer_rate": None,
            "pacer_max_rate": None,
            "current_folder": "",
            "stop_reason": None,
            "had_listing_errors": False,
            "log_save_failed": False,
            "log_save_error": None,
        }
    )
    failed_items: list[dict[str, Any]] = field(default_factory=list)
    logs: deque[dict[str, str]] = field(default_factory=lambda: deque(maxlen=MAX_JOB_LOG_LINES))

    def to_summary(self) -> dict[str, Any]:
        elapsed = self.elapsed_sec
        if self.status == "running" and self.started_mono is not None:
            elapsed = max(0.0, time.monotonic() - self.started_mono)
        return {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_sec": round(elapsed, 2),
            "config": _config_to_dict(self.config),
            "stats": dict(self.stats),
            "failed_items": list(self.failed_items),
        }

    def to_detail(self) -> dict[str, Any]:
        out = self.to_summary()
        out["logs"] = list(self.logs)
        return out


class _JobLogHandler(logging.Handler):
    """Forwards structured Copier log events into a JobRecord + SSE bus."""

    def __init__(self, manager: JobManager, job_id: str, pacer: Any = None) -> None:
        super().__init__()
        self._manager = manager
        self._job_id = job_id
        self._pacer = pacer

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
            fields = getattr(record, "fields", None)
            self._manager._on_job_log(
                self._job_id,
                level=record.levelname,
                message=msg,
                fields=(fields if isinstance(fields, dict) else {}),
                pacer=self._pacer,
            )
        except Exception:  # pragma: no cover - defensive
            pass


class JobManager:
    """Thread-safe sequential multi-job copy queue with live SSE event fan-out."""

    def __init__(
        self,
        *,
        client_factory: Callable[[CopyConfig, logging.Logger], tuple[DriveClientProtocol, Any]] | None = None,
        service_account_file: str | None = None,
        client_secrets_file: str | None = None,
        token_file: str | None = None,
        history_path: str | None = None,
    ) -> None:
        self._client_factory = client_factory
        self._sa_file = service_account_file
        self._client_secrets_file = client_secrets_file
        self._token_file = token_file
        self._history_path = history_path

        self._lock = threading.RLock()
        self._jobs: dict[str, JobRecord] = {}
        self._order: list[str] = []  # newest first for UI display
        self._pending: deque[str] = deque()
        self._wake = threading.Event()
        self._shutdown = threading.Event()
        self._active_copier: Copier | None = None
        self._active_job_id: str | None = None
        self._subscribers: set[queue.Queue[tuple[str, dict[str, Any]]]] = set()
        self._auth_account: str | None = None
        self._job_counter = 0

        self._load_history()
        self._worker = threading.Thread(target=self._worker_loop, name="gdrive-web-queue", daemon=True)
        self._worker.start()

    # -- public API ---------------------------------------------------------

    def shutdown(self, *, timeout: float = 5.0) -> None:
        self._shutdown.set()
        with self._lock:
            if self._active_copier is not None:
                self._active_copier.request_stop("Web Cockpit server shutting down; progress saved.")
        self._wake.set()
        self._worker.join(timeout=timeout)

    def enqueue(self, config: CopyConfig, *, name: str | None = None) -> JobRecord:
        errors = config.validate()
        if errors:
            raise ValueError("; ".join(errors))
        with self._lock:
            self._job_counter += 1
            job_id = uuid.uuid4().hex[:8]
            src_id = extract_folder_id(config.source_link) or ""
            label = (name or "").strip() or f"Job #{self._job_counter} ({src_id[:10]})"
            rec = JobRecord(id=job_id, name=label, config=config)
            self._jobs[job_id] = rec
            self._order.insert(0, job_id)
            self._pending.append(job_id)
            summary = rec.to_summary()
        self._publish("job_update", summary)
        self._wake.set()
        return rec

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._jobs[jid].to_summary() for jid in self._order if jid in self._jobs]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._jobs.get(job_id)
            return rec.to_detail() if rec is not None else None

    def stop_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return None
            if rec.status == "queued":
                rec.status = "stopped"
                rec.finished_at = now_iso()
                rec.stats["stop_reason"] = "Cancelled while queued."
                summary = rec.to_summary()
            elif rec.status == "running" and self._active_job_id == job_id and self._active_copier is not None:
                self._active_copier.request_stop("Stopped by user from Web UI; progress saved to the resume log.")
                rec.stats["stop_reason"] = "Stopping gracefully and saving resume log..."
                summary = rec.to_summary()
            else:
                return rec.to_summary()
        self._publish("job_update", summary)
        self._save_history()
        return summary

    def retry_job(self, job_id: str) -> JobRecord | None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return None
            cfg = CopyConfig(**_config_to_dict_for_copy(rec.config))
            base_name = rec.name
        return self.enqueue(cfg, name=f"{base_name} (retry)")

    def remove_job(self, job_id: str) -> bool:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None or rec.status == "running":
                return False
            self._jobs.pop(job_id, None)
            if job_id in self._order:
                self._order.remove(job_id)
            snapshot = {"jobs": self.list_jobs()}
        self._publish("snapshot", snapshot)
        self._save_history()
        return True

    def clear_finished(self) -> int:
        with self._lock:
            removable = [
                jid for jid, rec in self._jobs.items() if rec.status not in ("queued", "running")
            ]
            for jid in removable:
                self._jobs.pop(jid, None)
                if jid in self._order:
                    self._order.remove(jid)
            snapshot = {"jobs": self.list_jobs()}
        if removable:
            self._publish("snapshot", snapshot)
            self._save_history()
        return len(removable)

    def check_auth(self) -> dict[str, Any]:
        logger = get_logger("web.auth")
        client, _ = self._build_client(
            CopyConfig(
                source_link="https://drive.google.com/drive/folders/1AbC_dEfGhIjKlMnOpQrStUvWxYz0123456",
                dest_link="https://drive.google.com/drive/folders/1AbC_dEfGhIjKlMnOpQrStUvWxYz0123456",
            ),
            logger,
        )
        account = fetch_account_identifier(client)
        with self._lock:
            self._auth_account = account
        return {"ok": True, "account": account}

    def status_summary(self) -> dict[str, Any]:
        auth_info = describe_auth_environment(
            service_account_file=self._sa_file,
            client_secrets_file=self._client_secrets_file,
            token_file=self._token_file,
        )
        with self._lock:
            auth_payload: dict[str, Any] = dict(auth_info)
            if self._auth_account:
                auth_payload["account"] = self._auth_account
            running = self._active_job_id
            queued = sum(1 for r in self._jobs.values() if r.status == "queued")
        return {
            "version": __version__,
            "auth": auth_payload,
            "active_job_id": running,
            "queued_count": queued,
            "total_jobs": len(self._jobs),
        }

    # -- SSE pub/sub --------------------------------------------------------

    def subscribe(self) -> queue.Queue[tuple[str, dict[str, Any]]]:
        q: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue(maxsize=200)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[tuple[str, dict[str, Any]]]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _publish(self, event: str, data: dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait((event, data))
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait((event, data))
                except queue.Empty:
                    pass

    # -- internal worker & execution ---------------------------------------

    def _build_client(self, config: CopyConfig, logger: logging.Logger) -> tuple[DriveClientProtocol, Any]:
        if self._client_factory is not None:
            return self._client_factory(config, logger)
        factory = make_service_factory(
            prefer_colab=False,
            service_account_file=self._sa_file,
            client_secrets_file=self._client_secrets_file,
            token_file=self._token_file,
        )
        controller = AdaptiveConcurrencyController(copy_workers=max(1, min(config.workers, 16)))
        pacer = make_pacer(config.max_tps)
        client = DriveClient(factory, controller=controller, pacer=pacer, logger=logger)
        return client, pacer

    def _worker_loop(self) -> None:
        while not self._shutdown.is_set():
            next_id: str | None = None
            with self._lock:
                while self._pending:
                    cand = self._pending.popleft()
                    rec = self._jobs.get(cand)
                    if rec is not None and rec.status == "queued":
                        next_id = cand
                        break
            if next_id is None:
                self._wake.wait(timeout=0.5)
                self._wake.clear()
                continue
            self._run_job(next_id)

    def _run_job(self, job_id: str) -> None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None or rec.status != "queued":
                return
            rec.status = "running"
            rec.started_at = now_iso()
            rec.started_mono = time.monotonic()
            self._active_job_id = job_id
            cfg = rec.config
            summary = rec.to_summary()
        self._publish("job_update", summary)

        job_logger = logging.getLogger(f"gdrive_turbo_copy.web.job.{job_id}")
        job_logger.setLevel(logging.INFO)
        job_logger.propagate = False
        job_logger.handlers.clear()

        pacer: Any = None
        handler: _JobLogHandler | None = None
        try:
            client, pacer = self._build_client(cfg, job_logger)
            handler = _JobLogHandler(self, job_id, pacer=pacer)
            job_logger.addHandler(handler)

            with self._lock:
                if pacer is not None and hasattr(pacer, "rate"):
                    rec.stats["pacer_rate"] = pacer.rate
                    rec.stats["pacer_max_rate"] = getattr(pacer, "max_rate", pacer.rate)

            copier = Copier(client, cfg, logger=job_logger)
            with self._lock:
                self._active_copier = copier

            result = copier.run()
            self._apply_result(job_id, result, pacer)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                rec = self._jobs.get(job_id)
                if rec is not None:
                    rec.status = "error"
                    rec.finished_at = now_iso()
                    if rec.started_mono is not None:
                        rec.elapsed_sec = max(0.0, time.monotonic() - rec.started_mono)
                    rec.stats["stop_reason"] = str(exc)
                    rec.logs.append({"ts": time.strftime("%H:%M:%S"), "level": "ERROR", "message": str(exc)})
                    summary = rec.to_summary()
            self._publish("job_update", summary)
        finally:
            if handler is not None:
                job_logger.removeHandler(handler)
            with self._lock:
                self._active_copier = None
                self._active_job_id = None
            self._save_history()

    def _apply_result(self, job_id: str, result: CopyResult, pacer: Any) -> None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return
            rec.finished_at = now_iso()
            elapsed = max(0.0, time.monotonic() - (rec.started_mono or time.monotonic()))
            rec.elapsed_sec = elapsed
            rec.stats.update(
                {
                    "copied": result.copied_count,
                    "skipped": result.skipped_count,
                    "skipped_folders": result.skipped_complete_folders,
                    "failed": len(result.failed_items),
                    "prior_failed": len(result.previous_failed_items),
                    "copied_bytes": result.copied_bytes,
                    "would_copy_count": result.would_copy_count,
                    "would_copy_bytes": result.would_copy_bytes,
                    "stop_reason": result.stop_reason,
                    "had_listing_errors": result.had_listing_errors,
                    "log_save_failed": result.log_save_failed,
                    "log_save_error": result.log_save_error,
                    "mb_s": round((result.copied_bytes / (1024 * 1024)) / max(elapsed, 0.001), 2)
                    if result.copied_bytes
                    else 0.0,
                    "files_min": round(result.copied_count / (max(elapsed, 0.001) / 60.0), 1)
                    if result.copied_count
                    else 0.0,
                }
            )
            if pacer is not None and hasattr(pacer, "rate"):
                rec.stats["pacer_rate"] = pacer.rate
                rec.stats["pacer_max_rate"] = getattr(pacer, "max_rate", pacer.rate)

            all_failed = list(result.failed_items) + list(result.previous_failed_items)
            rec.failed_items = [fi.to_dict() for fi in all_failed]

            if result.dry_run:
                rec.status = (
                    "failed"
                    if (result.stop_reason or result.has_failures or result.had_listing_errors)
                    else "completed"
                )
            elif result.fully_ok:
                rec.status = "completed"
            elif result.stop_reason:
                rec.status = "stopped"
            else:
                rec.status = "failed"
            summary = rec.to_summary()
        self._publish("job_update", summary)

    def _on_job_log(
        self,
        job_id: str,
        *,
        level: str,
        message: str,
        fields: dict[str, Any],
        pacer: Any = None,
    ) -> None:
        ts = time.strftime("%H:%M:%S")
        entry = {"job_id": job_id, "ts": ts, "level": level, "message": message}
        update_summary: dict[str, Any] | None = None
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return
            rec.logs.append({"ts": ts, "level": level, "message": message})
            changed = False
            if message.startswith("folder_enter") and "name" in fields:
                rec.stats["current_folder"] = str(fields["name"])
                changed = True
            elif message.startswith("folder_skip_complete"):
                rec.stats["skipped_folders"] = int(rec.stats.get("skipped_folders", 0)) + 1
                changed = True
            elif message.startswith("progress"):
                rec.stats["copied"] = int(fields.get("copied", rec.stats["copied"]))
                rec.stats["skipped"] = int(fields.get("skipped", rec.stats["skipped"]))
                rec.stats["failed"] = int(fields.get("failed", rec.stats["failed"]))
                rec.stats["mb_s"] = float(fields.get("mb_s", rec.stats["mb_s"]))
                rec.stats["files_min"] = float(fields.get("files_min", rec.stats["files_min"]))
                changed = True
            elif message.startswith("item_failed"):
                rec.stats["failed"] = int(rec.stats.get("failed", 0)) + 1
                changed = True
            if pacer is not None and hasattr(pacer, "rate"):
                rec.stats["pacer_rate"] = pacer.rate
                rec.stats["pacer_max_rate"] = getattr(pacer, "max_rate", pacer.rate)
            if changed:
                update_summary = rec.to_summary()

        self._publish("log", entry)
        if update_summary is not None:
            self._publish("job_update", update_summary)

    # -- optional local history --------------------------------------------

    def _save_history(self) -> None:
        if not self._history_path:
            return
        try:
            with self._lock:
                finished = [
                    self._jobs[jid].to_summary()
                    for jid in self._order
                    if jid in self._jobs and self._jobs[jid].status not in ("queued", "running")
                ][:50]
            parent = os.path.dirname(os.path.abspath(self._history_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp = f"{self._history_path}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"jobs": finished}, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self._history_path)
        except OSError:
            pass

    def _load_history(self) -> None:
        if not self._history_path or not os.path.exists(self._history_path):
            return
        try:
            with open(self._history_path, encoding="utf-8") as fh:
                data = json.load(fh)
            for item in data.get("jobs") or []:
                cfg, errs = config_from_payload(item.get("config") or {})
                if cfg is None or errs:
                    continue
                rec = JobRecord(
                    id=str(item.get("id") or uuid.uuid4().hex[:8]),
                    name=str(item.get("name") or "Past Job"),
                    config=cfg,
                    status=str(item.get("status") or "completed"),
                    created_at=str(item.get("created_at") or now_iso()),
                    started_at=item.get("started_at"),
                    finished_at=item.get("finished_at"),
                    elapsed_sec=float(item.get("elapsed_sec") or 0.0),
                    stats=dict(item.get("stats") or {}),
                    failed_items=list(item.get("failed_items") or []),
                )
                self._jobs[rec.id] = rec
                self._order.append(rec.id)
        except Exception:  # pragma: no cover - corrupt history never blocks startup
            pass


def _config_to_dict_for_copy(cfg: CopyConfig) -> dict[str, Any]:
    return {
        "source_link": cfg.source_link,
        "dest_link": cfg.dest_link,
        "workers": cfg.workers,
        "max_copy_size_gb": cfg.max_copy_size_gb,
        "verify_mode": cfg.verify_mode,
        "exclude_substrings": list(cfg.exclude_substrings),
        "dry_run": cfg.dry_run,
        "from_page": cfg.from_page,
        "to_page": cfg.to_page,
        "allow_name_only": cfg.allow_name_only,
        "max_tps": cfg.max_tps,
        "preserve_metadata": cfg.preserve_metadata,
        "ignore_default_visibility": cfg.ignore_default_visibility,
        "keep_revision_forever": cfg.keep_revision_forever,
        "fast_list": cfg.fast_list,
        "skip_completed_folders": cfg.skip_completed_folders,
    }


# --- HTTP / SSE Server -------------------------------------------------------


class CockpitServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        manager: JobManager,
        *,
        session_token: str | None = None,
    ) -> None:
        self.manager = manager
        self.session_token = session_token or secrets.token_urlsafe(24)
        self.cockpit_html = render_cockpit_html(
            session_token=self.session_token, version=__version__
        ).encode("utf-8")
        super().__init__(server_address, _CockpitRequestHandler)


class _CockpitRequestHandler(BaseHTTPRequestHandler):
    server: CockpitServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return  # quiet stdlib HTTP request spam

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _require_token(self) -> bool:
        got = self.headers.get("X-Session-Token") or ""
        if not secrets.compare_digest(got, self.server.session_token):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid or missing session token."})
            return False
        return True

    def _read_json(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length."})
            return None
        if length < 0 or length > MAX_REQUEST_BODY_BYTES:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Payload too large."})
            return None
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc}"})
            return None
        if not isinstance(data, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "JSON body must be an object."})
            return None
        return data

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            body = self.server.cockpit_html
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/status":
            self._send_json(HTTPStatus.OK, self.server.manager.status_summary())
            return

        if path == "/api/jobs":
            self._send_json(HTTPStatus.OK, {"jobs": self.server.manager.list_jobs()})
            return

        if path.startswith("/api/jobs/"):
            job_id = path[len("/api/jobs/") :].strip("/")
            if "/" not in job_id and job_id:
                detail = self.server.manager.get_job(job_id)
                if detail is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found."})
                else:
                    self._send_json(HTTPStatus.OK, detail)
                return

        if path == "/api/events":
            self._handle_sse()
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

    def do_POST(self) -> None:
        if not self._require_token():
            return
        path = urlparse(self.path).path

        if path == "/api/jobs":
            data = self._read_json()
            if data is None:
                return
            raw_list = data.get("jobs") if isinstance(data.get("jobs"), list) else [data]
            if not raw_list:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "No jobs provided."})
                return
            parsed: list[tuple[CopyConfig, str]] = []
            for idx, item in enumerate(raw_list, start=1):
                cfg, errs = config_from_payload(item)
                if cfg is None or errs:
                    prefix = f"Job #{idx}: " if len(raw_list) > 1 else ""
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": prefix + "; ".join(errs), "errors": errs},
                    )
                    return
                parsed.append((cfg, str(item.get("name") or "")))
            created = [self.server.manager.enqueue(cfg, name=name).to_summary() for cfg, name in parsed]
            if len(created) == 1 and "jobs" not in data:
                self._send_json(HTTPStatus.CREATED, {"job": created[0], "jobs": created})
            else:
                self._send_json(HTTPStatus.CREATED, {"jobs": created})
            return

        if path == "/api/queue/clear":
            removed = self.server.manager.clear_finished()
            self._send_json(HTTPStatus.OK, {"removed": removed})
            return

        if path == "/api/auth/check":
            try:
                info = self.server.manager.check_auth()
            except Exception as exc:  # noqa: BLE001
                self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, info)
            return

        if path.startswith("/api/jobs/"):
            parts = path[len("/api/jobs/") :].strip("/").split("/")
            if len(parts) == 2 and parts[1] == "stop":
                summary = self.server.manager.stop_job(parts[0])
                if summary is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found."})
                else:
                    self._send_json(HTTPStatus.OK, {"job": summary})
                return
            if len(parts) == 2 and parts[1] == "retry":
                rec = self.server.manager.retry_job(parts[0])
                if rec is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found."})
                else:
                    self._send_json(HTTPStatus.CREATED, {"job": rec.to_summary()})
                return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

    def do_DELETE(self) -> None:
        if not self._require_token():
            return
        path = urlparse(self.path).path
        if path.startswith("/api/jobs/"):
            job_id = path[len("/api/jobs/") :].strip("/")
            if "/" not in job_id and job_id:
                if self.server.manager.remove_job(job_id):
                    self._send_json(HTTPStatus.OK, {"removed": job_id})
                else:
                    self._send_json(
                        HTTPStatus.CONFLICT, {"error": "Job not found or currently running."}
                    )
                return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

    def _handle_sse(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        q = self.server.manager.subscribe()
        try:
            self._write_sse("snapshot", {"jobs": self.server.manager.list_jobs()})
            while not self.server.manager._shutdown.is_set():
                try:
                    event, data = q.get(timeout=15.0)
                    self._write_sse(event, data)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            self.server.manager.unsubscribe(q)

    def _write_sse(self, event: str, data: dict[str, Any]) -> None:
        payload = json.dumps(data, ensure_ascii=False)
        chunk = f"event: {event}\ndata: {payload}\n\n".encode()
        self.wfile.write(chunk)
        self.wfile.flush()


def serve_web(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    service_account_file: str | None = None,
    client_secrets_file: str | None = None,
    token_file: str | None = None,
    history_path: str | None = None,
) -> int:
    """Start the Local Web UI Cockpit and block until Ctrl-C."""
    if history_path is None:
        history_path = os.path.join(os.path.expanduser("~"), ".gdrive_turbo_copy", "web_history.json")
    manager = JobManager(
        service_account_file=service_account_file,
        client_secrets_file=client_secrets_file,
        token_file=token_file,
        history_path=history_path,
    )
    server = CockpitServer((host, port), manager)
    actual_host, actual_port = server.server_address[:2]
    url = f"http://{actual_host}:{actual_port}/"
    print(f"⚡ GDrive Turbo Copy v{__version__} — Local Web Cockpit")
    print(f"   URL: {url}")
    print("   Press Ctrl-C to stop gracefully (active jobs will save resume logs).")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nStopping Web Cockpit and flushing active resume logs...")
    finally:
        manager.shutdown(timeout=10.0)
        server.server_close()
    return 0
