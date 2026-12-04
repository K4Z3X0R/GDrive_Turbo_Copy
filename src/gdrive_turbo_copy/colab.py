"""Colab & Colab Pro+ runtime helpers (pure-Python, lazy Colab imports).

Designed for both interactive Colab sessions and long-running **Colab Pro+**
background executions (up to 24h on High-RAM / High-CPU runtimes):

* Bounded live widget log buffer so reconnecting after hours never freezes the
  browser with tens of thousands of DOM nodes.
* Optional rotating persistent log file (``/content/gdrive_turbo_copy.log``)
  plus plain-text milestone output preserved when the tab is closed.
* Optional runtime auto-disconnect (``google.colab.runtime.unassign()``) on
  completion to conserve Colab Pro+ Compute Units.
* Pure input parsing and escaped HTML result cards — 100% unit-testable with
  no real Colab kernel or Drive credentials.
"""

from __future__ import annotations

import html
import logging
import os
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from typing import Any

from .logging_utils import LOGGER_NAME
from .models import (
    DEFAULT_MAX_COPY_SIZE_GB,
    DEFAULT_MAX_TPS,
    DEFAULT_WORKERS,
    GIB,
    CopyConfig,
    CopyResult,
    VerifyMode,
)

DEFAULT_COLAB_LOG_FILE = "/content/gdrive_turbo_copy.log"
DEFAULT_WIDGET_MAX_LINES = 250

COLAB_PRESETS: dict[str, dict[str, Any]] = {
    "balanced": {
        "workers": DEFAULT_WORKERS,
        "max_tps": DEFAULT_MAX_TPS,
        "fast_list": False,
        "skip_completed_folders": False,
        "auto_disconnect": False,
    },
    "pro_plus": {
        "workers": 6,
        "max_tps": DEFAULT_MAX_TPS,
        "fast_list": True,
        "skip_completed_folders": True,
        "auto_disconnect": False,
    },
    "pro_plus_bg": {
        "workers": 6,
        "max_tps": DEFAULT_MAX_TPS,
        "fast_list": True,
        "skip_completed_folders": True,
        "auto_disconnect": True,
    },
    "safe": {
        "workers": 2,
        "max_tps": 6.0,
        "fast_list": False,
        "skip_completed_folders": False,
        "auto_disconnect": False,
    },
}

_MILESTONE_EVENTS = (
    "run_start",
    "root_listed",
    "progress",
    "folder_skip_complete",
    "logs_cleaned",
    "run_summary",
)


@dataclass(frozen=True)
class RuntimeInfo:
    in_colab: bool
    cpu_count: int
    ram_gb: float | None
    high_ram: bool
    tier_hint: str
    recommended_workers: int

    @property
    def badge_text(self) -> str:
        ram_part = f" · {self.ram_gb:.1f} GB RAM" if self.ram_gb is not None else ""
        return f"{self.tier_hint} · {self.cpu_count} CPU{ram_part}"


def _read_linux_ram_gb(meminfo_path: str = "/proc/meminfo") -> float | None:
    try:
        with open(meminfo_path, encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    parts = line.split()
                    if len(parts) >= 2:
                        kb = int(parts[1])
                        return round(kb / (1024 * 1024), 1)
    except OSError:
        return None
    except ValueError:
        return None
    return None


def detect_runtime_info(
    *,
    env: dict[str, str] | None = None,
    meminfo_path: str = "/proc/meminfo",
) -> RuntimeInfo:
    """Detect Colab / Colab Pro+ hardware profile without failing outside Colab."""
    environ = env if env is not None else os.environ
    in_colab = bool(
        environ.get("COLAB_RELEASE_TAG")
        or environ.get("COLAB_GPU")
        or "google.colab" in sys.modules
    )
    cpus = max(1, os.cpu_count() or 1)
    ram_gb = _read_linux_ram_gb(meminfo_path)
    high_ram = ram_gb is not None and ram_gb >= 24.0

    if in_colab and high_ram:
        tier = "Colab Pro / Pro+ High-RAM"
        rec_workers = 6
    elif in_colab and cpus >= 4:
        tier = "Colab Pro / Pro+"
        rec_workers = 6
    elif in_colab:
        tier = "Google Colab"
        rec_workers = DEFAULT_WORKERS
    else:
        tier = "Local Python"
        rec_workers = DEFAULT_WORKERS

    return RuntimeInfo(
        in_colab=in_colab,
        cpu_count=cpus,
        ram_gb=ram_gb,
        high_ram=high_ram,
        tier_hint=tier,
        recommended_workers=rec_workers,
    )


def _parse_int(value: Any, default: int, label: str, errors: list[str]) -> int:
    text = str(value if value is not None else "").strip()
    if not text:
        return default
    try:
        return int(text)
    except (TypeError, ValueError):
        errors.append(f"{label} phải là số nguyên (nhận được {text!r}).")
        return default


def _parse_float(value: Any, default: float, label: str, errors: list[str]) -> float:
    text = str(value if value is not None else "").strip()
    if not text:
        return default
    try:
        return float(text)
    except (TypeError, ValueError):
        errors.append(f"{label} phải là số (nhận được {text!r}).")
        return default


def parse_widget_inputs(
    *,
    source_link: str,
    dest_link: str,
    workers: Any = DEFAULT_WORKERS,
    max_copy_size_gb: Any = DEFAULT_MAX_COPY_SIZE_GB,
    max_tps: Any = DEFAULT_MAX_TPS,
    verify_mode: str = VerifyMode.CHECKSUM.value,
    exclude_str: str = "",
    from_page: Any = 0,
    to_page: Any = 0,
    dry_run: bool = False,
    preserve_metadata: bool = True,
    ignore_default_visibility: bool = False,
    keep_revision_forever: bool = False,
    fast_list: bool = False,
    skip_completed_folders: bool = False,
    allow_name_only: bool = False,
) -> tuple[CopyConfig, list[str]]:
    """Parse raw Colab form strings into a validated :class:`CopyConfig`."""
    parse_errors: list[str] = []
    try:
        mode = VerifyMode(verify_mode)
    except ValueError:
        parse_errors.append(f"Chế độ kiểm tra trùng không hợp lệ: {verify_mode!r}.")
        mode = VerifyMode.CHECKSUM

    config = CopyConfig(
        source_link=str(source_link or ""),
        dest_link=str(dest_link or ""),
        workers=_parse_int(workers, DEFAULT_WORKERS, "Số luồng song song", parse_errors),
        max_copy_size_gb=_parse_float(
            max_copy_size_gb, DEFAULT_MAX_COPY_SIZE_GB, "Dung lượng tối đa (GB)", parse_errors
        ),
        verify_mode=mode,
        exclude_substrings=[s.strip() for s in str(exclude_str or "").split(",") if s.strip()],
        dry_run=bool(dry_run),
        from_page=_parse_int(from_page, 0, "Từ trang", parse_errors),
        to_page=_parse_int(to_page, 0, "Đến trang", parse_errors),
        allow_name_only=bool(allow_name_only),
        max_tps=_parse_float(max_tps, DEFAULT_MAX_TPS, "Trần tốc độ (req/s)", parse_errors),
        preserve_metadata=bool(preserve_metadata),
        ignore_default_visibility=bool(ignore_default_visibility),
        keep_revision_forever=bool(keep_revision_forever),
        fast_list=bool(fast_list),
        skip_completed_folders=bool(skip_completed_folders),
    )
    return config, parse_errors + config.validate()


class BoundedWidgetLogHandler(logging.Handler):
    """Thread-safe log handler tuned for long Colab Pro+ background runs.

    * Keeps only the latest ``max_lines`` in the widget panel so reconnecting
      after hours never freezes Chrome with unbounded DOM output.
    * Mirrors warnings/errors and key progress milestones to plain ``stdout``
      so Colab Pro+'s background execution output always stays readable even
      when the browser tab was closed.
    """

    def __init__(
        self,
        widget_output: Any = None,
        *,
        max_lines: int = DEFAULT_WIDGET_MAX_LINES,
        stdout_stream: Any = None,
        status_widget: Any = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__()
        self._widget = widget_output
        self._stdout = stdout_stream
        self._status_widget = status_widget
        self._monotonic = monotonic
        self._started_at = monotonic()
        self._lines: deque[str] = deque(maxlen=max(10, int(max_lines)))
        self._total_lines = 0
        self._stats: dict[str, Any] = {
            "copied": 0,
            "skipped": 0,
            "skipped_folders": 0,
            "failed": 0,
            "gb": 0.0,
            "mb_s": 0.0,
            "state": "Đang khởi tạo...",
        }
        self._mu = threading.Lock()
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def _update_status_html_locked(self, msg: str, fields: dict[str, Any] | None) -> str | None:
        if self._status_widget is None:
            return None
        f = fields or {}
        changed = False
        if msg.startswith("run_start"):
            self._stats["state"] = f"Đang chạy ({f.get('workers', '?')} luồng)"
            changed = True
        elif msg.startswith("progress"):
            self._stats["copied"] = f.get("copied", self._stats["copied"])
            self._stats["skipped"] = f.get("skipped", self._stats["skipped"])
            self._stats["failed"] = f.get("failed", self._stats["failed"])
            self._stats["gb"] = f.get("gb", self._stats["gb"])
            self._stats["mb_s"] = f.get("mb_s", self._stats["mb_s"])
            changed = True
        elif msg.startswith("folder_skip_complete"):
            self._stats["skipped_folders"] += 1
            changed = True
        elif msg.startswith("item_failed"):
            self._stats["failed"] += 1
            changed = True
        elif msg.startswith("run_summary"):
            self._stats["copied"] = f.get("copied", self._stats["copied"])
            self._stats["skipped"] = f.get("skipped", self._stats["skipped"])
            self._stats["failed"] = f.get("failed", self._stats["failed"])
            self._stats["gb"] = f.get("gb", self._stats["gb"])
            self._stats["state"] = "Hoàn tất" if f.get("completed") else "Đã dừng"
            changed = True
        if not changed:
            return None
        elapsed = format_duration(self._monotonic() - self._started_at)
        s = self._stats
        speed_pill = f"<span class='gd-pill'>⚡ <b>{s['mb_s']} MB/s</b></span>" if s["mb_s"] else ""
        skip_fld = (
            f"<span class='gd-pill'>Nhánh bỏ qua <b>{s['skipped_folders']}</b></span>"
            if s["skipped_folders"]
            else ""
        )
        return (
            "<div class='gd-live'>"
            f"<span class='gd-pill'>🔄 <b>{html.escape(str(s['state']))}</b></span>"
            f"<span class='gd-pill'>Đã copy <b>{s['copied']}</b></span>"
            f"<span class='gd-pill'>Bỏ qua <b>{s['skipped']}</b></span>"
            f"{skip_fld}"
            f"<span class='gd-pill'>Lỗi <b>{s['failed']}</b></span>"
            f"<span class='gd-pill'><b>{s['gb']} GB</b></span>"
            f"{speed_pill}"
            f"<span class='gd-pill'>⏱️ <b>{html.escape(elapsed)}</b></span>"
            "</div>"
        )

    @property
    def lines(self) -> list[str]:
        with self._mu:
            return list(self._lines)

    @property
    def total_lines(self) -> int:
        with self._mu:
            return self._total_lines

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
            msg = record.getMessage()
            is_milestone = record.levelno >= logging.WARNING or any(
                msg.startswith(ev) for ev in _MILESTONE_EVENTS
            )
            fields = getattr(record, "fields", None)
            with self._mu:
                self._lines.append(line)
                self._total_lines += 1
                overflow = self._total_lines > (self._lines.maxlen or DEFAULT_WIDGET_MAX_LINES)
                snapshot = "\n".join(self._lines) + "\n" if overflow else None
                status_html = self._update_status_html_locked(
                    msg, fields if isinstance(fields, dict) else None
                )

            if status_html is not None and self._status_widget is not None:
                self._status_widget.value = status_html

            if self._widget is not None:
                if snapshot is not None and hasattr(self._widget, "clear_output"):
                    # Periodically compact widget DOM when ring wraps so DOM size stays O(max_lines).
                    if self._total_lines % 50 == 0:
                        self._widget.clear_output(wait=True)
                        self._widget.append_stdout(
                            f"... (hiển thị {len(self._lines)} dòng gần nhất / tổng {self._total_lines}) ...\n"
                            + snapshot
                        )
                    else:
                        self._widget.append_stdout(line + "\n")
                elif hasattr(self._widget, "append_stdout"):
                    self._widget.append_stdout(line + "\n")

            if self._stdout is not None and is_milestone:
                self._stdout.write(line + "\n")
                self._stdout.flush()
        except Exception:  # pragma: no cover - detached frontend must never kill copier
            pass


def format_duration(seconds: float) -> str:
    secs = max(0, int(round(seconds)))
    hours, rem = divmod(secs, 3600)
    minutes, sec = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {sec:02d}s"
    if minutes:
        return f"{minutes}m {sec:02d}s"
    return f"{sec}s"


def format_plain_summary(
    result: CopyResult,
    *,
    elapsed_sec: float = 0.0,
    log_file: str | None = None,
) -> str:
    """Plain-text summary preserved in Colab Pro+ background cell outputs."""
    lines = ["=" * 58, "  GDRIVE TURBO COPY — SUMMARY", "=" * 58]
    if result.dry_run:
        lines.append(
            f"  [DRY-RUN] would copy {result.would_copy_count} files "
            f"(~{result.would_copy_bytes / GIB:.2f} GB). Nothing created."
        )
    else:
        lines.append(f"  Copied:          {result.copied_count} files")
        lines.append(f"  Skipped:         {result.skipped_count} files")
        if result.skipped_complete_folders:
            lines.append(f"  Skipped folders: {result.skipped_complete_folders} (complete subtrees)")
        lines.append(f"  Failed:          {len(result.failed_items)} (this run)")
        if result.previous_failed_items:
            lines.append(f"  Prior failures:  {len(result.previous_failed_items)} unresolved")
        lines.append(f"  Volume:          {result.copied_bytes / GIB:.2f} GB")
    lines.append(f"  Elapsed:         {format_duration(elapsed_sec)}")
    if not result.dry_run and elapsed_sec > 0 and (result.copied_count or result.copied_bytes):
        mb_s = (result.copied_bytes / (1024 * 1024)) / elapsed_sec
        files_min = result.copied_count / (elapsed_sec / 60.0)
        lines.append(f"  Avg speed:       {mb_s:.2f} MB/s ({files_min:.1f} files/min)")
    if log_file:
        lines.append(f"  Full log:        {log_file}")
    if result.stop_reason:
        lines.append(f"  Stop reason:     {result.stop_reason}")
    if result.had_listing_errors:
        lines.append("  WARNING:         One or more folders had listing errors.")
    if result.log_save_failed:
        lines.append(f"  WARNING:         Resume log save failed: {result.log_save_error}")
    lines.append("=" * 58)
    return "\n".join(lines)


def render_result_card_html(
    result: CopyResult,
    *,
    elapsed_sec: float = 0.0,
    log_file: str | None = None,
    auto_disconnected: bool = False,
) -> str:
    """Build an HTML-escaped neon result card for Colab display."""
    if result.dry_run:
        pills = (
            f"<span class='gd-pill'>DRY-RUN · dự kiến <b>{result.would_copy_count}</b> file "
            f"(~{result.would_copy_bytes / GIB:.2f} GB)</span>"
        )
    else:
        pills_parts = [
            f"<span class='gd-pill'>Đã copy <b>{result.copied_count}</b></span>",
            f"<span class='gd-pill'>Bỏ qua <b>{result.skipped_count}</b></span>",
        ]
        if result.skipped_complete_folders:
            pills_parts.append(
                f"<span class='gd-pill'>Nhánh bỏ qua <b>{result.skipped_complete_folders}</b></span>"
            )
        pills_parts.append(f"<span class='gd-pill'>Thất bại <b>{len(result.failed_items)}</b></span>")
        if result.previous_failed_items:
            pills_parts.append(
                f"<span class='gd-pill'>Lỗi cũ chưa xong <b>{len(result.previous_failed_items)}</b></span>"
            )
        pills_parts.append(f"<span class='gd-pill'><b>{result.copied_bytes / GIB:.2f} GB</b></span>")
        pills = "".join(pills_parts)

    pills += f"<span class='gd-pill'>⏱️ <b>{html.escape(format_duration(elapsed_sec))}</b></span>"
    if not result.dry_run and elapsed_sec > 0 and (result.copied_count or result.copied_bytes):
        mb_s = (result.copied_bytes / (1024 * 1024)) / elapsed_sec
        pills += f"<span class='gd-pill'>⚡ <b>{mb_s:.1f} MB/s</b></span>"

    ok_state = (
        result.dry_run
        and not result.stop_reason
        and not result.has_failures
        and not result.had_listing_errors
    ) or result.fully_ok
    klass = "ok" if ok_state else "warn"

    extras = ""
    if log_file:
        extras += f"<div class='gd-meta'>📝 Log đầy đủ: <code>{html.escape(log_file)}</code></div>"
    if auto_disconnected:
        extras += "<div class='gd-meta'>💤 Đã gửi lệnh ngắt runtime Colab Pro+ để tiết kiệm Compute Units.</div>"
    if result.stop_reason:
        extras += f"<div class='gd-stop'>⚠️ {html.escape(result.stop_reason)}</div>"
    if result.had_listing_errors:
        extras += "<div class='gd-stop'>⚠️ Có lỗi khi liệt kê một số thư mục (xem log / failed_report.json).</div>"
    if result.log_save_failed:
        extras += (
            f"<div class='gd-stop'>⚠️ Lưu resume log thất bại: "
            f"{html.escape(str(result.log_save_error or ''))}</div>"
        )
    all_failed = list(result.failed_items) + list(result.previous_failed_items)
    if all_failed:
        preview_limit = 8
        rows = "".join(
            f"<li><code>{html.escape(fi.name)}</code> — {html.escape(fi.reason)}</li>"
            for fi in all_failed[:preview_limit]
        )
        more = (
            f"<li>... và còn <b>{len(all_failed) - preview_limit}</b> mục khác (xem <code>failed_report.json</code>)</li>"
            if len(all_failed) > preview_limit
            else ""
        )
        extras += f"<ul class='gd-fail-list'>{rows}{more}</ul>"
    return (
        f"<div class='gd-result {klass}'><h3>⚡ KẾT QUẢ SAO CHÉP</h3>"
        f"<div class='gd-stats'>{pills}</div>{extras}</div>"
    )


def disconnect_colab_runtime(
    *,
    delay_seconds: float = 5.0,
    sleep: Callable[[float], None] | None = None,
) -> bool:
    """Release the Colab runtime (saves Compute Units on Colab Pro+).

    Returns ``True`` if ``google.colab.runtime.unassign()`` was invoked, else
    ``False`` (e.g. when running outside Colab).
    """
    try:
        from google.colab import runtime as colab_runtime  # type: ignore
    except Exception:
        return False
    unassign = getattr(colab_runtime, "unassign", None)
    if not callable(unassign):
        return False
    if delay_seconds > 0:
        (sleep or time.sleep)(delay_seconds)
    unassign()
    return True


def run_colab_session(
    config: CopyConfig,
    *,
    client: Any = None,
    widget_output: Any = None,
    status_widget: Any = None,
    log_file: str | None = DEFAULT_COLAB_LOG_FILE,
    stdout_stream: Any = None,
    max_widget_lines: int = DEFAULT_WIDGET_MAX_LINES,
    monotonic: Callable[[], float] = time.monotonic,
) -> tuple[CopyResult | None, float, bool, str | None]:
    """Run a copy session with Colab Pro+ logging (bounded widget + file log).

    Returns ``(result, elapsed_seconds, interrupted, active_log_file)``.
    """
    from .auth import make_service_factory
    from .concurrency import AdaptiveConcurrencyController
    from .copier import Copier
    from .drive_client import DriveClient
    from .pacer import make_pacer

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for existing in list(logger.handlers):
        logger.removeHandler(existing)

    widget_handler = BoundedWidgetLogHandler(
        widget_output,
        max_lines=max_widget_lines,
        stdout_stream=stdout_stream,
        status_widget=status_widget,
        monotonic=monotonic,
    )
    logger.addHandler(widget_handler)

    file_handler: RotatingFileHandler | None = None
    active_log_file: str | None = None
    cleaned_log_path = (log_file or "").strip()
    if cleaned_log_path:
        try:
            parent = os.path.dirname(os.path.abspath(cleaned_log_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            file_handler = RotatingFileHandler(
                cleaned_log_path, maxBytes=10 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
            file_handler.setFormatter(
                logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
            )
            logger.addHandler(file_handler)
            active_log_file = cleaned_log_path
        except OSError:
            active_log_file = None

    start = monotonic()
    interrupted = False
    result: CopyResult | None = None
    try:
        if client is None:
            factory = make_service_factory(prefer_colab=True)
            controller = AdaptiveConcurrencyController(
                copy_workers=max(1, min(config.workers, 16))
            )
            pacer = make_pacer(config.max_tps)
            client = DriveClient(factory, controller=controller, pacer=pacer, logger=logger)
        result = Copier(client, config, logger=logger).run()
    except KeyboardInterrupt:
        interrupted = True
    finally:
        logger.removeHandler(widget_handler)
        if file_handler is not None:
            logger.removeHandler(file_handler)
            try:
                file_handler.flush()
                file_handler.close()
            except Exception:
                pass

    elapsed = max(0.0, monotonic() - start)
    return result, elapsed, interrupted, active_log_file
