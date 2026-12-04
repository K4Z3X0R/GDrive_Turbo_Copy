"""Tests for Colab & Colab Pro+ helpers and end-to-end notebook cell execution."""

from __future__ import annotations

import io
import json
import logging
import sys
import types
from pathlib import Path

from fakes import FakeDriveClient, folder_link
from gdrive_turbo_copy.colab import (
    COLAB_PRESETS,
    BoundedWidgetLogHandler,
    detect_runtime_info,
    disconnect_colab_runtime,
    format_duration,
    format_plain_summary,
    parse_widget_inputs,
    render_result_card_html,
    run_colab_session,
)
from gdrive_turbo_copy.models import CopyConfig, CopyResult, FailedItem, VerifyMode


def test_detect_runtime_info_colab_pro_plus_high_ram(tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       53477376 kB\nMemFree: 1000 kB\n", encoding="utf-8")
    info = detect_runtime_info(env={"COLAB_RELEASE_TAG": "release-colab"}, meminfo_path=str(meminfo))
    assert info.in_colab
    assert info.high_ram
    assert info.ram_gb == 51.0
    assert "Pro+" in info.tier_hint
    assert info.recommended_workers == 6
    assert "51.0 GB RAM" in info.badge_text


def test_detect_runtime_info_local_fallback(tmp_path):
    info = detect_runtime_info(env={}, meminfo_path=str(tmp_path / "missing"))
    assert not info.in_colab
    assert not info.high_ram
    assert info.ram_gb is None
    assert info.tier_hint == "Local Python"


def test_parse_widget_inputs_valid_and_invalid():
    link = "https://drive.google.com/drive/folders/1AbC_dEfGhIjKlMnOpQrStUvWxYz0123456"
    cfg, errors = parse_widget_inputs(
        source_link=link,
        dest_link=link,
        workers="",
        max_copy_size_gb="",
        max_tps="",
        fast_list=True,
        skip_completed_folders=True,
    )
    assert errors == []
    assert cfg.workers == 4 and cfg.max_copy_size_gb == 730.0 and cfg.max_tps == 10.0
    assert cfg.fast_list and cfg.skip_completed_folders

    _, bad_errors = parse_widget_inputs(
        source_link=link,
        dest_link=link,
        workers="abc",
        max_copy_size_gb="10GB",
        verify_mode="bogus",
    )
    assert len(bad_errors) == 3


def test_bounded_widget_log_handler_caps_dom_and_mirrors_milestones():
    class _FakeOutput:
        def __init__(self) -> None:
            self.chunks: list[str] = []
            self.clears = 0

        def append_stdout(self, text: str) -> None:
            self.chunks.append(text)

        def clear_output(self, wait: bool = False) -> None:
            self.clears += 1
            self.chunks.clear()

    out = _FakeOutput()
    stdout = io.StringIO()
    handler = BoundedWidgetLogHandler(out, max_lines=20, stdout_stream=stdout)
    logger = logging.getLogger("test_bounded_colab")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.handlers = [handler]

    for i in range(60):
        logger.info("folder_enter name=dir%d", i)
    logger.info("progress copied=50 gb=1.2")
    logger.warning("item_failed name=bad.txt reason=denied")

    assert handler.total_lines == 62
    assert len(handler.lines) == 20  # bounded ring buffer
    assert out.clears >= 1  # compacted widget DOM
    mirrored = stdout.getvalue()
    assert "progress copied=50" in mirrored
    assert "item_failed name=bad.txt" in mirrored
    assert "folder_enter name=dir0" not in mirrored


def test_render_result_card_escapes_html_and_formats_summary():
    result = CopyResult(
        copied_count=12,
        skipped_count=3,
        skipped_complete_folders=2,
        failed_items=[FailedItem("f1", "x.bin", "application/octet-stream", "denied", "err")],
        previous_failed_items=[FailedItem("f0", "old.bin", "application/octet-stream", "denied", "err")],
        copied_bytes=2 * 1024**3,
        had_listing_errors=True,
        stop_reason="Quota <hit> & stopped",
        log_save_failed=True,
        log_save_error="<boom>",
    )
    card = render_result_card_html(
        result,
        elapsed_sec=3665,
        log_file="/content/run.log",
        auto_disconnected=True,
    )
    assert "1h 01m 05s" in card
    assert "MB/s" in card
    assert "Nhánh bỏ qua <b>2</b>" in card
    assert "Lỗi cũ chưa xong <b>1</b>" in card
    assert "Quota &lt;hit&gt; &amp; stopped" in card
    assert "&lt;boom&gt;" in card
    assert "<hit>" not in card
    assert "Compute Units" in card
    assert "gd-fail-list" in card and "x.bin" in card and "old.bin" in card

    plain = format_plain_summary(result, elapsed_sec=65, log_file="/content/run.log")
    assert "Skipped folders: 2" in plain
    assert "Prior failures:  1" in plain
    assert "Avg speed:" in plain and "MB/s" in plain
    assert "1m 05s" in plain
    assert format_duration(42) == "42s"


def test_disconnect_colab_runtime_uses_google_colab(monkeypatch):
    # Outside Colab: returns False cleanly.
    monkeypatch.delitem(sys.modules, "google.colab", raising=False)
    monkeypatch.delitem(sys.modules, "google.colab.runtime", raising=False)
    assert disconnect_colab_runtime(delay_seconds=0) is False

    # Inside Colab Pro+: sleeps grace period and calls runtime.unassign().
    called = {"unassign": 0, "slept": []}
    fake_runtime = types.ModuleType("google.colab.runtime")
    fake_runtime.unassign = lambda: called.__setitem__("unassign", called["unassign"] + 1)
    fake_colab = types.ModuleType("google.colab")
    fake_colab.runtime = fake_runtime
    fake_google = sys.modules.get("google") or types.ModuleType("google")
    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.colab", fake_colab)
    monkeypatch.setitem(sys.modules, "google.colab.runtime", fake_runtime)

    assert disconnect_colab_runtime(delay_seconds=2.5, sleep=called["slept"].append) is True
    assert called["slept"] == [2.5]
    assert called["unassign"] == 1


def test_run_colab_session_writes_rotating_log_and_copies(tmp_path):
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    c.add_file("a.txt", src_root, size=10, md5="ma", mime="text/plain")
    c.add_file("b.txt", src_root, size=20, md5="mb", mime="text/plain")

    log_file = tmp_path / "pro_plus.log"
    cfg = CopyConfig(
        source_link=folder_link(src_root),
        dest_link=folder_link(dst_parent),
        workers=2,
        verify_mode=VerifyMode.CHECKSUM,
    )
    stdout = io.StringIO()
    result, elapsed, interrupted, active_log = run_colab_session(
        cfg, client=c, log_file=str(log_file), stdout_stream=stdout
    )
    assert not interrupted
    assert result is not None and result.fully_ok and result.copied_count == 2
    assert elapsed >= 0.0
    assert active_log == str(log_file)
    assert log_file.exists() and "run_summary" in log_file.read_text(encoding="utf-8")


def test_notebook_cells_execute_end_to_end_colab_pro_plus(monkeypatch, tmp_path):
    """Execute the actual Input + Run code cells of GDrive_Turbo_Copy.ipynb."""
    nb_path = Path(__file__).resolve().parent.parent / "GDrive_Turbo_Copy.ipynb"
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    code_cells = ["".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code"]
    assert len(code_cells) == 3  # Install, Input, Run
    input_code, run_code = code_cells[1], code_cells[2]

    # Minimal stub modules for IPython.display, ipywidgets, and google.colab.runtime.
    displayed: list[object] = []

    class _Widget:
        def __init__(self, **kw):
            self.value = kw.get("value", "")
            self.options = kw.get("options", [])
            self.children = kw.get("children", [])
            self._observers: list = []
            self.classes: list[str] = []

        def add_class(self, cls: str) -> None:
            self.classes.append(cls)

        def observe(self, cb, names=None) -> None:
            self._observers.append(cb)

        def trigger(self, new_val) -> None:
            old = self.value
            self.value = new_val
            for cb in self._observers:
                cb({"old": old, "new": new_val})

    class _Output(_Widget):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.lines: list[str] = []

        def append_stdout(self, text: str) -> None:
            self.lines.append(text)

        def clear_output(self, wait: bool = False) -> None:
            self.lines.clear()

    class _VBox(_Widget):
        def __init__(self, children=(), **kw):
            super().__init__(children=list(children), **kw)

    class _HTML(_Widget):
        def __init__(self, value="", **kw):
            super().__init__(value=value, **kw)

    fake_widgets_ns = types.SimpleNamespace(
        Layout=lambda **kw: kw,
        Text=_Widget,
        Checkbox=_Widget,
        Dropdown=_Widget,
        VBox=_VBox,
        HTML=_HTML,
        Output=_Output,
    )
    fake_ipywidgets = types.ModuleType("ipywidgets")
    fake_ipywidgets.widgets = fake_widgets_ns

    fake_ipython_display = types.ModuleType("IPython.display")
    fake_ipython_display.display = displayed.append
    fake_ipython_display.HTML = lambda s: ("HTML", s)
    fake_ipython = types.ModuleType("IPython")
    fake_ipython.display = fake_ipython_display

    unassigned = {"count": 0}
    fake_runtime = types.ModuleType("google.colab.runtime")
    fake_runtime.unassign = lambda: unassigned.__setitem__("count", unassigned["count"] + 1)
    fake_colab = types.ModuleType("google.colab")
    fake_colab.runtime = fake_runtime
    fake_google = sys.modules.get("google") or types.ModuleType("google")

    monkeypatch.setitem(sys.modules, "ipywidgets", fake_ipywidgets)
    monkeypatch.setitem(sys.modules, "IPython", fake_ipython)
    monkeypatch.setitem(sys.modules, "IPython.display", fake_ipython_display)
    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.colab", fake_colab)
    monkeypatch.setitem(sys.modules, "google.colab.runtime", fake_runtime)

    # Wire FakeDriveClient through auth/DriveClient so Run cell performs a real mocked copy.
    c = FakeDriveClient()
    src_root = c.add_folder("SourceRoot")
    dst_parent = c.add_folder("DestParent")
    c.add_file("hello.txt", src_root, size=12, md5="m1", mime="text/plain")

    import gdrive_turbo_copy.auth as auth_mod
    import gdrive_turbo_copy.colab as colab_mod
    import gdrive_turbo_copy.drive_client as dc_mod

    monkeypatch.setattr(auth_mod, "make_service_factory", lambda **_kw: (lambda: None))
    monkeypatch.setattr(dc_mod, "DriveClient", lambda *_a, **_kw: c)
    monkeypatch.setattr(colab_mod.time, "sleep", lambda _s: None)

    ns: dict[str, object] = {}
    exec(compile(input_code, "GDrive_Turbo_Copy.ipynb:Input", "exec"), ns)

    # Switch to Colab Pro+ Background + Auto-Disconnect preset and verify observer updates widgets!
    ns["preset_dropdown"].trigger("pro_plus_bg")
    assert ns["workers_text"].value == str(COLAB_PRESETS["pro_plus_bg"]["workers"])
    assert ns["fast_list_checkbox"].value is True
    assert ns["skip_completed_checkbox"].value is True
    assert ns["auto_disconnect_checkbox"].value is True

    ns["source_text"].value = folder_link(src_root)
    ns["dest_text"].value = folder_link(dst_parent)
    ns["log_file_text"].value = str(tmp_path / "nb_run.log")

    exec(compile(run_code, "GDrive_Turbo_Copy.ipynb:Run", "exec"), ns)

    assert ns["result"] is not None
    assert ns["result"].fully_ok
    assert ns["result"].copied_count == 1
    assert "Hoàn tất" in ns["status_bar"].value and "Đã copy <b>1</b>" in ns["status_bar"].value
    assert unassigned["count"] == 1  # Colab Pro+ auto-disconnect fired cleanly
    assert (tmp_path / "nb_run.log").exists()
    html_cards = [item[1] for item in displayed if isinstance(item, tuple) and item[0] == "HTML"]
    assert any("KẾT QUẢ SAO CHÉP" in h and "Đã copy <b>1</b>" in h for h in html_cards)
