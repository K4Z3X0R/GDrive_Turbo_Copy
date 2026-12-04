"""Tests for CLI, AdaptiveConcurrencyController, auth helpers, and logging_utils."""

from __future__ import annotations

import json
import logging
import signal
import threading
import time

import pytest

from fakes import FakeDriveClient, folder_link
from gdrive_turbo_copy import __version__, cli
from gdrive_turbo_copy.auth import fetch_account_identifier
from gdrive_turbo_copy.concurrency import AdaptiveConcurrencyController
from gdrive_turbo_copy.logging_utils import log_event, setup_logging
from gdrive_turbo_copy.models import OperationType, VerifyMode

# --- CLI ---------------------------------------------------------------------


def test_cli_config_from_args():
    link = "https://drive.google.com/drive/folders/1AbC_dEfGhIjKlMnOpQrStUvWxYz0123456"
    args = cli.build_parser().parse_args(
        [
            "--source", link,
            "--dest", link,
            "--workers", "6",
            "--max-size-gb", "250",
            "--max-tps", "5",
            "--verify-mode", "name_size",
            "--exclude", "tmp, .log ,",
            "--from-page", "1",
            "--to-page", "3",
            "--no-preserve-metadata",
            "--ignore-default-visibility",
            "--keep-revision-forever",
            "--fast-list",
            "--skip-completed-folders",
            "--dry-run",
        ]
    )
    cfg = cli.config_from_args(args)
    assert cfg.workers == 6
    assert cfg.max_copy_size_gb == 250.0
    assert cfg.max_tps == 5.0
    assert cfg.verify_mode is VerifyMode.NAME_SIZE
    assert cfg.exclude_substrings == ["tmp", ".log"]
    assert cfg.from_page == 1 and cfg.to_page == 3
    assert not cfg.preserve_metadata
    assert cfg.ignore_default_visibility
    assert cfg.keep_revision_forever
    assert cfg.fast_list
    assert cfg.skip_completed_folders
    assert cfg.dry_run


def test_cli_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.build_parser().parse_args(["--version"])
    assert exc.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_cli_invalid_input_returns_2():
    code = cli.main(["--source", "bad", "--dest", "bad"])
    assert code == 2


def test_cli_exit_codes_and_signal_restoration(monkeypatch):
    import gdrive_turbo_copy.auth as auth_mod
    import gdrive_turbo_copy.drive_client as dc_mod

    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    bad = c.add_file("secret.txt", src_root, size=3, md5="m", mime="text/plain")
    c.copy_fail_ids = {bad}

    monkeypatch.setattr(auth_mod, "make_service_factory", lambda **_kw: (lambda: None))
    monkeypatch.setattr(dc_mod, "DriveClient", lambda *_a, **_kw: c)

    orig_sigint = signal.getsignal(signal.SIGINT)
    code_fail = cli.main(["--source", folder_link(src_root), "--dest", folder_link(dst_parent), "--no-colab"])
    assert code_fail == 1  # failed items must return non-zero
    assert signal.getsignal(signal.SIGINT) == orig_sigint  # restored cleanly

    c.copy_fail_ids = set()
    code_ok = cli.main(["--source", folder_link(src_root), "--dest", folder_link(dst_parent), "--no-colab"])
    assert code_ok == 0


# --- AdaptiveConcurrencyController ------------------------------------------


def test_concurrency_controller_throttle_and_recovery():
    ctrl = AdaptiveConcurrencyController(copy_workers=4, increase_after=2)
    assert ctrl.limits()[OperationType.COPY] == 4

    # Successes at ceiling stay capped and don't grow unbounded.
    for _ in range(5):
        ctrl.record_success(OperationType.COPY)
    assert ctrl.limits()[OperationType.COPY] == 4

    ctrl.record_throttle(OperationType.COPY)
    assert ctrl.limits()[OperationType.COPY] == 2
    ctrl.record_throttle(OperationType.COPY)
    assert ctrl.limits()[OperationType.COPY] == 1
    ctrl.record_throttle(OperationType.COPY)
    assert ctrl.limits()[OperationType.COPY] == 1  # floored at 1

    ctrl.record_success(OperationType.COPY)
    assert ctrl.limits()[OperationType.COPY] == 1
    ctrl.record_success(OperationType.COPY)
    assert ctrl.limits()[OperationType.COPY] == 2


def test_concurrency_controller_blocks_when_full():
    ctrl = AdaptiveConcurrencyController(copy_workers=1)
    entered = threading.Event()
    second_acquired = threading.Event()

    def worker():
        entered.wait(timeout=2)
        with ctrl.slot(OperationType.COPY):
            second_acquired.set()

    t = threading.Thread(target=worker)
    with ctrl.slot(OperationType.COPY):
        t.start()
        entered.set()
        time.sleep(0.05)
        assert not second_acquired.is_set()
    t.join(timeout=2)
    assert second_acquired.is_set()


# --- Auth helper -------------------------------------------------------------


def test_fetch_account_identifier_fallbacks():
    c = FakeDriveClient(email="user@example.com")
    assert fetch_account_identifier(c) == "user@example.com"

    class _NoEmailClient(FakeDriveClient):
        def about_user(self):
            raise RuntimeError("no about scope")

    assert fetch_account_identifier(_NoEmailClient()) == "root-root"

    class _EmptyRootClient(_NoEmailClient):
        def get_metadata(self, file_id, *, fields=None):
            return {}

    assert fetch_account_identifier(_EmptyRootClient()) is None


def test_auth_build_configures_http_timeout(monkeypatch):
    import sys
    import types

    from gdrive_turbo_copy.auth import DEFAULT_HTTP_TIMEOUT, _build

    captured: dict[str, object] = {}

    fake_httplib2 = types.ModuleType("httplib2")
    fake_httplib2.Http = lambda timeout=None: ("HTTP", timeout)

    fake_ga_http = types.ModuleType("google_auth_httplib2")
    fake_ga_http.AuthorizedHttp = lambda creds, http=None: ("AUTHED", creds, http)

    fake_disc = types.ModuleType("googleapiclient.discovery")
    fake_disc.build = lambda api, ver, **kw: captured.update({"api": api, "ver": ver, "kw": kw}) or "SVC"
    fake_gapi = types.ModuleType("googleapiclient")
    fake_gapi.discovery = fake_disc

    monkeypatch.setitem(sys.modules, "httplib2", fake_httplib2)
    monkeypatch.setitem(sys.modules, "google_auth_httplib2", fake_ga_http)
    monkeypatch.setitem(sys.modules, "googleapiclient", fake_gapi)
    monkeypatch.setitem(sys.modules, "googleapiclient.discovery", fake_disc)

    assert _build(credentials="CREDS") == "SVC"
    assert captured["kw"]["http"] == ("AUTHED", "CREDS", ("HTTP", DEFAULT_HTTP_TIMEOUT))
    assert captured["kw"]["cache_discovery"] is False


def test_thread_safe_oauth_refresh_single_flight():
    from gdrive_turbo_copy.auth import _wrap_thread_safe_refresh

    class _FakeCreds:
        def __init__(self) -> None:
            self.valid = False
            self.expired = True
            self.refresh_calls = 0

        def refresh(self, _request) -> None:
            time.sleep(0.03)
            self.refresh_calls += 1
            self.valid = True
            self.expired = False

    creds = _wrap_thread_safe_refresh(_FakeCreds())
    barrier = threading.Barrier(8)

    def hit():
        barrier.wait()
        creds.refresh(object())

    threads = [threading.Thread(target=hit) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert creds.refresh_calls == 1
    assert creds.valid and not creds.expired


# --- Logging utils -----------------------------------------------------------


def test_setup_logging_switches_to_json_formatter():
    logger = setup_logging("INFO", json_format=False)
    logger = setup_logging("INFO", json_format=True)

    records: list[str] = []

    class _MemHandler(logging.Handler):
        def emit(self, record):
            records.append(self.format(record))

    managed = next(h for h in logger.handlers if getattr(h, "_gdrive_turbo_managed", False))
    probe = _MemHandler()
    probe.setFormatter(managed.formatter)
    logger.addHandler(probe)
    try:
        log_event(logger, logging.INFO, "ping", count=3, note="a b")
    finally:
        logger.removeHandler(probe)

    assert len(records) == 1
    parsed = json.loads(records[0])
    assert parsed["level"] == "INFO"
    assert parsed["fields"] == {"count": 3, "note": "a b"}
