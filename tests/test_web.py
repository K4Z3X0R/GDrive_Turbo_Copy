"""Tests for the Local Web UI Cockpit server, multi-job queue, SSE stream, and Desktop OAuth."""

from __future__ import annotations

import json
import sys
import threading
import time
import types
import urllib.error
import urllib.request

from fakes import FakeDriveClient, folder_link
from gdrive_turbo_copy import __version__, cli
from gdrive_turbo_copy.auth import describe_auth_environment
from gdrive_turbo_copy.models import CopyConfig, VerifyMode
from gdrive_turbo_copy.pacer import AdaptivePacer
from gdrive_turbo_copy.web import CockpitServer, JobManager, config_from_payload


def _wait_until(predicate, *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for condition")


def _http_json(url: str, *, method: str = "GET", body: dict | None = None, token: str | None = None):
    raw = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["X-Session-Token"] = token
    req = urllib.request.Request(url, data=raw, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


# --- Payload validation ------------------------------------------------------


def test_config_from_payload_valid_and_invalid():
    link = "https://drive.google.com/drive/folders/1AbC_dEfGhIjKlMnOpQrStUvWxYz0123456"
    cfg, errs = config_from_payload(
        {
            "source_link": link,
            "dest_link": link,
            "workers": 6,
            "max_tps": 8.5,
            "exclude_substrings": "tmp, .log",
            "fast_list": True,
            "skip_completed_folders": True,
        }
    )
    assert errs == [] and cfg is not None
    assert cfg.workers == 6 and cfg.max_tps == 8.5
    assert cfg.exclude_substrings == ["tmp", ".log"]
    assert cfg.fast_list and cfg.skip_completed_folders

    bad_cfg, bad_errs = config_from_payload(
        {"source_link": "", "dest_link": "nope", "workers": True, "verify_mode": "invalid"}
    )
    assert bad_cfg is None
    assert len(bad_errs) >= 3


# --- JobManager unit tests ---------------------------------------------------


def test_job_manager_runs_queue_records_failures_retries_and_persists_history(tmp_path):
    c = FakeDriveClient(email="desktop@example.com")
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    c.add_file("ok.txt", src_root, size=10, md5="m1", mime="text/plain")
    bad = c.add_file("locked.txt", src_root, size=20, md5="m2", mime="text/plain")
    c.copy_fail_ids = {bad}

    pacer = AdaptivePacer(10.0)
    history = tmp_path / "history.json"
    mgr = JobManager(client_factory=lambda _cfg, _log: (c, pacer), history_path=str(history))
    try:
        auth = mgr.check_auth()
        assert auth == {"ok": True, "account": "desktop@example.com"}

        cfg = CopyConfig(
            source_link=folder_link(src_root),
            dest_link=folder_link(dst_parent),
            workers=2,
            verify_mode=VerifyMode.CHECKSUM,
        )
        rec = mgr.enqueue(cfg, name="Archive 1")
        _wait_until(lambda: mgr.get_job(rec.id)["status"] == "failed")

        detail = mgr.get_job(rec.id)
        assert detail["stats"]["copied"] == 1
        assert detail["stats"]["failed"] == 1
        assert detail["stats"]["pacer_rate"] == 10.0
        assert len(detail["failed_items"]) == 1
        assert detail["failed_items"][0]["name"] == "locked.txt"
        assert detail["logs"]  # live logs captured
        assert history.exists()

        # Fix permission and 1-click retry -> resumes and completes cleanly!
        c.copy_fail_ids = set()
        retried = mgr.retry_job(rec.id)
        assert retried is not None
        _wait_until(lambda: mgr.get_job(retried.id)["status"] == "completed")
        d2 = mgr.get_job(retried.id)
        assert d2["stats"]["copied"] == 1
        assert d2["stats"]["skipped"] == 1
        assert d2["stats"]["failed"] == 0
    finally:
        mgr.shutdown()

    # Reload history in a fresh JobManager
    mgr2 = JobManager(client_factory=lambda _cfg, _log: (c, pacer), history_path=str(history))
    try:
        loaded = mgr2.list_jobs()
        assert len(loaded) == 2
        assert {j["status"] for j in loaded} == {"completed", "failed"}
    finally:
        mgr2.shutdown()


def test_job_manager_stops_active_and_queued_jobs():
    started = threading.Event()
    release = threading.Event()

    class _SlowClient(FakeDriveClient):
        def copy_file(self, file_id, body, **kwargs):
            started.set()
            release.wait(timeout=3.0)
            return super().copy_file(file_id, body, **kwargs)

    c = _SlowClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    for i in range(4):
        c.add_file(f"f{i}.txt", src_root, size=10, md5=f"m{i}", mime="text/plain")

    mgr = JobManager(client_factory=lambda _cfg, _log: (c, None))
    try:
        cfg = CopyConfig(
            source_link=folder_link(src_root),
            dest_link=folder_link(dst_parent),
            workers=1,
            verify_mode=VerifyMode.CHECKSUM,
        )
        j1 = mgr.enqueue(cfg, name="Slow 1")
        j2 = mgr.enqueue(cfg, name="Queued 2")
        assert started.wait(timeout=3.0)

        # Cancel queued job immediately, and gracefully stop running job.
        s2 = mgr.stop_job(j2.id)
        assert s2 is not None and s2["status"] == "stopped"
        mgr.stop_job(j1.id)
        release.set()

        _wait_until(lambda: mgr.get_job(j1.id)["status"] == "stopped")
        assert mgr.get_job(j1.id)["stats"]["copied"] < 4
        assert mgr.clear_finished() == 2
        assert mgr.list_jobs() == []
    finally:
        release.set()
        mgr.shutdown()


# --- Full HTTP + CSRF + SSE Server Integration ------------------------------


def test_cockpit_http_api_csrf_batch_and_sse():
    c = FakeDriveClient(email="cockpit@example.com")
    src_a = c.add_folder("SrcA")
    src_b = c.add_folder("SrcB")
    dst = c.add_folder("Dest")
    c.add_file("a.txt", src_a, size=5, md5="ma", mime="text/plain")
    c.add_file("b.txt", src_b, size=6, md5="mb", mime="text/plain")

    mgr = JobManager(client_factory=lambda _cfg, _log: (c, AdaptivePacer(10.0)))
    server = CockpitServer(("127.0.0.1", 0), mgr, session_token="test-secret-token")
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    srv_thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    srv_thread.start()

    try:
        # 1) GET / serves Cockpit HTML with version + embedded session token
        with urllib.request.urlopen(f"{base}/", timeout=5) as resp:
            page = resp.read().decode("utf-8")
            assert resp.status == 200
            assert __version__ in page
            assert "test-secret-token" in page

        # 2) GET /api/status works
        code, st = _http_json(f"{base}/api/status")
        assert code == 200 and st["version"] == __version__

        # 3) CSRF guard: POST without X-Session-Token must be rejected with 403!
        code, err = _http_json(
            f"{base}/api/jobs",
            method="POST",
            body={"source_link": folder_link(src_a), "dest_link": folder_link(dst)},
        )
        assert code == 403 and "token" in err["error"].lower()

        # 4) Connect to real SSE stream and verify initial snapshot arrives
        sse_events: list[str] = []
        sse_ready = threading.Event()

        def read_sse():
            try:
                with urllib.request.urlopen(f"{base}/api/events", timeout=5) as resp:
                    for raw_line in resp:
                        line = raw_line.decode("utf-8").strip()
                        if line.startswith("event:"):
                            sse_events.append(line)
                            if len(sse_events) == 1:
                                sse_ready.set()
                            if len(sse_events) >= 3:
                                break
            except Exception:
                pass

        sse_thread = threading.Thread(target=read_sse, daemon=True)
        sse_thread.start()
        assert sse_ready.wait(timeout=3.0)
        assert sse_events[0] == "event: snapshot"

        # 5) POST /api/auth/check with token
        code, auth_resp = _http_json(f"{base}/api/auth/check", method="POST", token="test-secret-token")
        assert code == 200 and auth_resp["account"] == "cockpit@example.com"

        # 6) POST /api/jobs batch (2 jobs) with valid token
        code, created = _http_json(
            f"{base}/api/jobs",
            method="POST",
            token="test-secret-token",
            body={
                "jobs": [
                    {"name": "Batch A", "source_link": folder_link(src_a), "dest_link": folder_link(dst)},
                    {"name": "Batch B", "source_link": folder_link(src_b), "dest_link": folder_link(dst), "dry_run": True},
                ]
            },
        )
        assert code == 201 and len(created["jobs"]) == 2
        ids = [j["id"] for j in created["jobs"]]

        _wait_until(
            lambda: all(
                _http_json(f"{base}/api/jobs/{jid}")[1]["status"] == "completed" for jid in ids
            )
        )
        sse_thread.join(timeout=3.0)
        assert any("job_update" in e for e in sse_events)

        _, j_a = _http_json(f"{base}/api/jobs/{ids[0]}")
        _, j_b = _http_json(f"{base}/api/jobs/{ids[1]}")
        assert j_a["stats"]["copied"] == 1
        assert j_b["stats"]["would_copy_count"] == 1

        # 7) DELETE job + clear queue
        code, _ = _http_json(f"{base}/api/jobs/{ids[0]}", method="DELETE", token="test-secret-token")
        assert code == 200
        code, cleared = _http_json(f"{base}/api/queue/clear", method="POST", token="test-secret-token")
        assert code == 200 and cleared["removed"] == 1
    finally:
        mgr.shutdown()
        server.shutdown()
        server.server_close()


# --- CLI --web & Desktop OAuth helpers --------------------------------------


def test_cli_web_flag_and_web_main(monkeypatch):
    import gdrive_turbo_copy.web as web_mod

    called: list[dict] = []
    monkeypatch.setattr(web_mod, "serve_web", lambda **kw: called.append(kw) or 0)

    assert cli.main(["--web", "--port", "9999", "--no-browser"]) == 0
    assert called[-1]["port"] == 9999 and called[-1]["open_browser"] is False

    assert cli.web_main(["--host", "127.0.0.1", "--port", "8777", "--no-browser"]) == 0
    assert called[-1]["port"] == 8777 and called[-1]["host"] == "127.0.0.1"


def test_describe_auth_environment_and_desktop_token_loading(monkeypatch, tmp_path):
    monkeypatch.delenv("GDRIVE_SERVICE_ACCOUNT_FILE", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("GDRIVE_OAUTH_CLIENT_SECRETS", raising=False)
    monkeypatch.delenv("GDRIVE_TOKEN_FILE", raising=False)

    tok = tmp_path / "token.json"
    tok.write_text('{"token":"abc"}', encoding="utf-8")
    info = describe_auth_environment(token_file=str(tok))
    assert info["method"] == "oauth_token" and info["configured"] is True

    # Test _load_or_refresh_user_token with mocked google.oauth2.credentials
    import gdrive_turbo_copy.auth as auth_mod

    class _FakeCreds:
        valid = True
        expired = False
        refresh_token = "rt"

    fake_creds_mod = types.ModuleType("google.oauth2.credentials")
    fake_creds_mod.Credentials = types.SimpleNamespace(
        from_authorized_user_file=lambda path, scopes=None: _FakeCreds()
    )
    fake_req_mod = types.ModuleType("google.auth.transport.requests")
    fake_req_mod.Request = object
    monkeypatch.setitem(sys.modules, "google.oauth2.credentials", fake_creds_mod)
    monkeypatch.setitem(sys.modules, "google.auth.transport.requests", fake_req_mod)

    loaded = auth_mod._load_or_refresh_user_token(str(tok), ["scope"], None)
    assert isinstance(loaded, _FakeCreds)
