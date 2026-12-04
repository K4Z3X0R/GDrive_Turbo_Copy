"""Self-contained Local Web UI Cockpit HTML/CSS/JS (zero external build deps)."""

from __future__ import annotations

import html
import json


def render_cockpit_html(*, session_token: str, version: str) -> str:
    """Return the complete Local Web UI Cockpit SPA HTML document."""
    safe_ver = html.escape(version)
    token_json = json.dumps(session_token)
    return _HTML_TEMPLATE.replace("__VERSION__", safe_ver).replace("__SESSION_TOKEN_JSON__", token_json)


_HTML_TEMPLATE = """<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>GDrive Turbo Copy v__VERSION__ — Local Cockpit</title>
<style>
  :root {
    --bg: #070b14;
    --surface: #0d1424;
    --surface-2: #111b30;
    --border: rgba(56, 189, 248, 0.18);
    --border-strong: rgba(56, 189, 248, 0.42);
    --text: #e6f1ff;
    --muted: #8ea4c4;
    --cyan: #00e5ff;
    --violet: #8b5cf6;
    --emerald: #34d399;
    --amber: #fbbf24;
    --rose: #fb7185;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    --sans: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: radial-gradient(circle at 12% 0%, rgba(0, 229, 255, 0.08), transparent 42%),
                radial-gradient(circle at 88% 10%, rgba(139, 92, 246, 0.09), transparent 45%),
                var(--bg);
    color: var(--text);
    font-family: var(--sans);
    min-height: 100vh;
    line-height: 1.45;
  }
  .topbar {
    position: sticky;
    top: 0;
    z-index: 20;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
    padding: 12px 22px;
    background: rgba(7, 11, 20, 0.88);
    backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--border);
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    font-weight: 800;
    letter-spacing: 0.3px;
    font-size: 16px;
  }
  .brand-badge {
    font-size: 11px;
    font-family: var(--mono);
    color: var(--cyan);
    background: rgba(0, 229, 255, 0.10);
    border: 1px solid rgba(0, 229, 255, 0.32);
    padding: 2px 8px;
    border-radius: 999px;
  }
  .top-pills {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 5px 11px;
    border-radius: 999px;
    font-size: 12px;
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .pill b { color: var(--text); }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--muted); }
  .dot.live { background: var(--emerald); box-shadow: 0 0 8px var(--emerald); }
  .dot.warn { background: var(--amber); }
  .dot.err { background: var(--rose); }
  .btn {
    appearance: none;
    border: 1px solid var(--border-strong);
    background: rgba(0, 229, 255, 0.10);
    color: var(--cyan);
    padding: 7px 13px;
    border-radius: 10px;
    font-size: 12.5px;
    font-weight: 600;
    cursor: pointer;
    transition: background .15s, border-color .15s, transform .1s;
  }
  .btn:hover { background: rgba(0, 229, 255, 0.18); border-color: var(--cyan); }
  .btn:active { transform: translateY(1px); }
  .btn.primary {
    background: linear-gradient(135deg, #00c6ff, #6d28d9);
    border-color: transparent;
    color: #fff;
    padding: 10px 16px;
    font-size: 13.5px;
  }
  .btn.primary:hover { filter: brightness(1.08); }
  .btn.danger { background: rgba(251, 113, 133, 0.12); border-color: rgba(251, 113, 133, 0.45); color: var(--rose); }
  .btn.danger:hover { background: rgba(251, 113, 133, 0.22); }
  .btn.ghost { background: transparent; border-color: var(--border); color: var(--muted); }
  .btn.ghost:hover { color: var(--text); border-color: var(--border-strong); }
  .btn.sm { padding: 4px 9px; font-size: 11.5px; border-radius: 8px; }
  .shell {
    max-width: 1420px;
    margin: 0 auto;
    padding: 18px 22px 34px;
    display: grid;
    grid-template-columns: 430px 1fr;
    gap: 18px;
    align-items: start;
  }
  @media (max-width: 1020px) {
    .shell { grid-template-columns: 1fr; }
  }
  .panel {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 16px 18px;
    box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
  }
  .panel-title {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin: 0 0 12px;
    font-size: 13.5px;
    font-weight: 700;
    letter-spacing: 0.4px;
    text-transform: uppercase;
    color: var(--cyan);
  }
  .tabs {
    display: flex;
    gap: 6px;
    margin-bottom: 12px;
  }
  .tab {
    flex: 1;
    text-align: center;
    padding: 7px 10px;
    border-radius: 10px;
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--muted);
    font-size: 12.5px;
    font-weight: 600;
    cursor: pointer;
  }
  .tab.active {
    border-color: var(--cyan);
    color: var(--cyan);
    background: rgba(0, 229, 255, 0.10);
  }
  .presets {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
    margin-bottom: 12px;
  }
  .preset-btn {
    padding: 5px 10px;
    border-radius: 999px;
    font-size: 11.5px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--muted);
    cursor: pointer;
  }
  .preset-btn:hover, .preset-btn.active {
    color: var(--cyan);
    border-color: var(--cyan);
    background: rgba(0, 229, 255, 0.10);
  }
  .field { margin-bottom: 10px; }
  .field label {
    display: block;
    font-size: 11.5px;
    font-weight: 600;
    color: var(--muted);
    margin-bottom: 4px;
  }
  .field input[type="text"],
  .field input[type="number"],
  .field select,
  .field textarea {
    width: 100%;
    background: #070c17;
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 8px 11px;
    font-size: 13px;
    font-family: var(--sans);
    outline: none;
  }
  .field textarea {
    font-family: var(--mono);
    font-size: 12px;
    min-height: 104px;
    resize: vertical;
  }
  .field input:focus, .field select:focus, .field textarea:focus {
    border-color: var(--cyan);
    box-shadow: 0 0 0 2px rgba(0, 229, 255, 0.18);
  }
  .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  .checks {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 7px 10px;
    margin: 10px 0 14px;
  }
  .check {
    display: flex;
    align-items: center;
    gap: 7px;
    font-size: 12px;
    color: var(--text);
    cursor: pointer;
    user-select: none;
  }
  .check input { accent-color: var(--cyan); width: 15px; height: 15px; }
  .alert {
    display: none;
    margin-top: 10px;
    padding: 9px 12px;
    border-radius: 10px;
    font-size: 12px;
    border: 1px solid rgba(251, 113, 133, 0.45);
    background: rgba(251, 113, 133, 0.10);
    color: #fecdd3;
  }
  .alert.ok {
    border-color: rgba(52, 211, 153, 0.45);
    background: rgba(52, 211, 153, 0.10);
    color: #a7f3d0;
  }
  .kpis {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 12px;
    margin-bottom: 16px;
  }
  @media (max-width: 720px) { .kpis { grid-template-columns: repeat(2, 1fr); } }
  .kpi {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 12px 14px;
  }
  .kpi-label { font-size: 11px; text-transform: uppercase; letter-spacing: 0.4px; color: var(--muted); }
  .kpi-val {
    font-size: 22px;
    font-weight: 800;
    margin-top: 4px;
    font-variant-numeric: tabular-nums;
    color: var(--text);
  }
  .kpi-sub { font-size: 11.5px; color: var(--muted); margin-top: 2px; font-variant-numeric: tabular-nums; }
  .queue-list { display: flex; flex-direction: column; gap: 10px; }
  .empty-state {
    text-align: center;
    padding: 28px 14px;
    color: var(--muted);
    font-size: 13px;
    border: 1px dashed var(--border);
    border-radius: 12px;
  }
  .job-card {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 13px;
    padding: 12px 14px;
    transition: border-color .15s;
  }
  .job-card.selected { border-color: var(--cyan); }
  .job-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }
  .job-title { display: flex; align-items: center; gap: 8px; font-weight: 700; font-size: 13.5px; }
  .status-badge {
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.4px;
    padding: 2px 8px;
    border-radius: 999px;
    font-family: var(--mono);
  }
  .st-queued { background: rgba(142, 164, 196, 0.16); color: #cbd5e1; }
  .st-running { background: rgba(0, 229, 255, 0.16); color: var(--cyan); }
  .st-completed { background: rgba(52, 211, 153, 0.16); color: var(--emerald); }
  .st-stopped { background: rgba(251, 191, 36, 0.16); color: var(--amber); }
  .st-failed, .st-error { background: rgba(251, 113, 133, 0.16); color: var(--rose); }
  .job-meta {
    margin-top: 6px;
    font-size: 11.5px;
    color: var(--muted);
    font-family: var(--mono);
    word-break: break-all;
  }
  .job-stats {
    display: flex;
    flex-wrap: wrap;
    gap: 7px;
    margin-top: 9px;
  }
  .job-stop {
    margin-top: 8px;
    font-size: 12px;
    color: #fecdd3;
    background: rgba(251, 113, 133, 0.08);
    border: 1px solid rgba(251, 113, 133, 0.25);
    padding: 6px 9px;
    border-radius: 8px;
  }
  .fail-box {
    margin-top: 8px;
    padding: 8px 10px;
    border-radius: 8px;
    background: rgba(7, 11, 20, 0.7);
    border: 1px solid rgba(251, 113, 133, 0.25);
    font-size: 11.5px;
    font-family: var(--mono);
    max-height: 150px;
    overflow: auto;
  }
  .fail-row { padding: 2px 0; color: #fecdd3; }
  .log-panel { margin-top: 16px; }
  .log-box {
    background: #050811;
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 10px 12px;
    height: 290px;
    overflow: auto;
    font-family: var(--mono);
    font-size: 11.8px;
    line-height: 1.5;
    color: #a5d8ff;
    white-space: pre-wrap;
    word-break: break-word;
  }
  .log-warn { color: var(--amber); }
  .log-err { color: var(--rose); }
  .hidden { display: none !important; }
  .hint { font-size: 11.5px; color: var(--muted); margin-top: 6px; }
</style>
</head>
<body>
  <header class="topbar">
    <div class="brand">
      <span>⚡ GDrive Turbo Copy</span>
      <span class="brand-badge">v__VERSION__ · LOCAL COCKPIT</span>
    </div>
    <div class="top-pills">
      <span class="pill" id="sse-pill"><span class="dot" id="sse-dot"></span><b id="sse-text">Connecting...</b></span>
      <span class="pill" id="pacer-pill">AIMD TPS: <b id="pacer-val">–</b></span>
      <span class="pill" id="auth-pill">Auth: <b id="auth-val">checking...</b></span>
      <button class="btn sm" id="btn-check-auth" type="button">Check Auth</button>
    </div>
  </header>

  <main class="shell">
    <section class="panel">
      <h2 class="panel-title">
        <span>New Copy Job</span>
        <span style="font-size:11px;color:var(--muted);font-weight:500;">Ctrl+Enter to queue</span>
      </h2>

      <div class="tabs">
        <button class="tab active" id="tab-single" type="button">Single Job</button>
        <button class="tab" id="tab-batch" type="button">Batch Queue</button>
      </div>

      <div class="presets">
        <button class="preset-btn active" data-preset="balanced" type="button">⚡ Balanced (4w)</button>
        <button class="preset-btn" data-preset="turbo" type="button">🚀 Turbo Fast-List (6w)</button>
        <button class="preset-btn" data-preset="safe" type="button">🛡️ Safe (2w · 6 TPS)</button>
        <button class="preset-btn" data-preset="dry" type="button">🧪 Dry-Run</button>
      </div>

      <div id="mode-single">
        <div class="field">
          <label for="f-name">Job Label (optional)</label>
          <input id="f-name" type="text" placeholder="e.g. Photos Archive 2026" />
        </div>
        <div class="field">
          <label for="f-source">Source Folder Link or ID</label>
          <input id="f-source" type="text" placeholder="https://drive.google.com/drive/folders/..." />
        </div>
        <div class="field">
          <label for="f-dest">Destination Folder Link or ID</label>
          <input id="f-dest" type="text" placeholder="https://drive.google.com/drive/folders/..." />
        </div>
      </div>

      <div id="mode-batch" class="hidden">
        <div class="field">
          <label for="f-batch">One job per line: SOURCE | DEST (optional: | LABEL)</label>
          <textarea id="f-batch" placeholder="https://drive.google.com/drive/folders/SRC1 | https://drive.google.com/drive/folders/DST1 | Backup 1&#10;https://drive.google.com/drive/folders/SRC2 | https://drive.google.com/drive/folders/DST2"></textarea>
        </div>
      </div>

      <div class="grid-2">
        <div class="field">
          <label for="f-workers">Workers (1–16)</label>
          <input id="f-workers" type="number" min="1" max="16" value="4" />
        </div>
        <div class="field">
          <label for="f-tps">Max TPS (0 = off)</label>
          <input id="f-tps" type="number" min="0" step="0.5" value="10" />
        </div>
      </div>

      <div class="grid-2">
        <div class="field">
          <label for="f-size">Max Size GB (0 = unlimited)</label>
          <input id="f-size" type="number" min="0" step="1" value="730" />
        </div>
        <div class="field">
          <label for="f-verify">Duplicate Check</label>
          <select id="f-verify">
            <option value="checksum" selected>Checksum (MD5, safest)</option>
            <option value="name_size">Name + Size (faster)</option>
            <option value="name_only">Name Only (unsafe)</option>
          </select>
        </div>
      </div>

      <div class="field">
        <label for="f-exclude">Exclude Substrings (comma-separated)</label>
        <input id="f-exclude" type="text" placeholder="tmp, .log, .DS_Store" />
      </div>

      <div class="grid-2">
        <div class="field">
          <label for="f-from-page">From Page (0 = all)</label>
          <input id="f-from-page" type="number" min="0" value="0" />
        </div>
        <div class="field">
          <label for="f-to-page">To Page (0 = all)</label>
          <input id="f-to-page" type="number" min="0" value="0" />
        </div>
      </div>

      <div class="checks">
        <label class="check"><input id="c-meta" type="checkbox" checked />Preserve Metadata</label>
        <label class="check"><input id="c-fast" type="checkbox" />Fast-List (50x OR)</label>
        <label class="check"><input id="c-skip" type="checkbox" />Skip Completed Folders</label>
        <label class="check"><input id="c-dry" type="checkbox" />Dry-Run Preview</label>
        <label class="check"><input id="c-vis" type="checkbox" />Ignore Default Visibility</label>
        <label class="check"><input id="c-rev" type="checkbox" />Keep Revision Forever</label>
        <label class="check"><input id="c-nameonly" type="checkbox" />Allow Name-Only</label>
      </div>

      <button class="btn primary" id="btn-enqueue" type="button" style="width:100%;">+ Add to Queue</button>
      <div class="alert" id="form-alert"></div>
      <div class="hint">Jobs run sequentially to respect Google Drive's per-account ~10 TPS &amp; 750 GB/day limits while each job runs multi-threaded inside.</div>
    </section>

    <section>
      <div class="kpis">
        <div class="kpi">
          <div class="kpi-label">Queue</div>
          <div class="kpi-val" id="kpi-queue">0 / 0</div>
          <div class="kpi-sub" id="kpi-queue-sub">Idle</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Copied Files</div>
          <div class="kpi-val" id="kpi-copied">0</div>
          <div class="kpi-sub" id="kpi-skipped">Skipped: 0</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Volume</div>
          <div class="kpi-val" id="kpi-gb">0.00 GB</div>
          <div class="kpi-sub" id="kpi-failed">Failed: 0</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Throughput</div>
          <div class="kpi-val" id="kpi-speed">0.0 MB/s</div>
          <div class="kpi-sub" id="kpi-rate">0 files/min</div>
        </div>
      </div>

      <div class="panel">
        <h2 class="panel-title">
          <span>Job Queue</span>
          <button class="btn ghost sm" id="btn-clear-finished" type="button">Clear Finished</button>
        </h2>
        <div class="queue-list" id="queue-list">
          <div class="empty-state">No jobs queued yet. Paste a source &amp; destination link on the left to start.</div>
        </div>
      </div>

      <div class="panel log-panel">
        <h2 class="panel-title">
          <span id="log-title">Live Logs</span>
          <div style="display:flex;gap:6px;align-items:center;">
            <select id="log-filter" style="background:#070c17;color:var(--text);border:1px solid var(--border);border-radius:8px;padding:3px 7px;font-size:11.5px;">
              <option value="ALL">All levels</option>
              <option value="WARN">Warnings &amp; Errors</option>
            </select>
            <button class="btn ghost sm" id="btn-copy-logs" type="button">Copy</button>
          </div>
        </h2>
        <div class="log-box" id="log-box">Waiting for job logs...</div>
      </div>
    </section>
  </main>

<script>
(() => {
  const TOKEN = __SESSION_TOKEN_JSON__;
  const state = {
    mode: "single",
    jobs: [],
    selectedJobId: null,
    logsByJob: {},
    status: null,
  };

  const $ = (id) => document.getElementById(id);

  function fmtGB(bytes) {
    return ((bytes || 0) / (1024 ** 3)).toFixed(2) + " GB";
  }

  function fmtDur(sec) {
    const s = Math.max(0, Math.round(sec || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    if (h) return `${h}h ${String(m).padStart(2, "0")}m ${String(r).padStart(2, "0")}s`;
    if (m) return `${m}m ${String(r).padStart(2, "0")}s`;
    return `${r}s`;
  }

  function showAlert(msg, ok = false) {
    const el = $("form-alert");
    el.textContent = msg;
    el.className = ok ? "alert ok" : "alert";
    el.style.display = "block";
    if (ok) setTimeout(() => { el.style.display = "none"; }, 3500);
  }

  async function api(path, opts = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    if (opts.method && opts.method !== "GET") {
      headers["X-Session-Token"] = TOKEN;
    }
    const res = await fetch(path, Object.assign({}, opts, { headers }));
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || (data.errors ? data.errors.join("; ") : `HTTP ${res.status}`));
    }
    return data;
  }

  function setMode(mode) {
    state.mode = mode;
    $("tab-single").classList.toggle("active", mode === "single");
    $("tab-batch").classList.toggle("active", mode === "batch");
    $("mode-single").classList.toggle("hidden", mode !== "single");
    $("mode-batch").classList.toggle("hidden", mode !== "batch");
  }

  const PRESETS = {
    balanced: { workers: 4, max_tps: 10, fast_list: false, skip_completed_folders: false, dry_run: false },
    turbo: { workers: 6, max_tps: 10, fast_list: true, skip_completed_folders: true, dry_run: false },
    safe: { workers: 2, max_tps: 6, fast_list: false, skip_completed_folders: false, dry_run: false },
    dry: { workers: 4, max_tps: 10, fast_list: true, skip_completed_folders: false, dry_run: true },
  };

  function applyPreset(key) {
    const p = PRESETS[key];
    if (!p) return;
    $("f-workers").value = String(p.workers);
    $("f-tps").value = String(p.max_tps);
    $("c-fast").checked = p.fast_list;
    $("c-skip").checked = p.skip_completed_folders;
    $("c-dry").checked = p.dry_run;
    document.querySelectorAll(".preset-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.preset === key);
    });
  }

  function collectCommonOptions() {
    return {
      workers: Number($("f-workers").value || 4),
      max_tps: Number($("f-tps").value === "" ? 10 : $("f-tps").value),
      max_copy_size_gb: Number($("f-size").value === "" ? 730 : $("f-size").value),
      verify_mode: $("f-verify").value,
      exclude_substrings: ($("f-exclude").value || "").split(",").map((s) => s.trim()).filter(Boolean),
      from_page: Number($("f-from-page").value || 0),
      to_page: Number($("f-to-page").value || 0),
      preserve_metadata: $("c-meta").checked,
      fast_list: $("c-fast").checked,
      skip_completed_folders: $("c-skip").checked,
      dry_run: $("c-dry").checked,
      ignore_default_visibility: $("c-vis").checked,
      keep_revision_forever: $("c-rev").checked,
      allow_name_only: $("c-nameonly").checked,
    };
  }

  async function enqueueFromForm() {
    $("form-alert").style.display = "none";
    const opts = collectCommonOptions();
    let payload;
    if (state.mode === "single") {
      payload = Object.assign({
        name: $("f-name").value.trim(),
        source_link: $("f-source").value.trim(),
        dest_link: $("f-dest").value.trim(),
      }, opts);
    } else {
      const lines = ($("f-batch").value || "").split(/\\r?\\n/).map((l) => l.trim()).filter(Boolean);
      if (!lines.length) {
        showAlert("Paste at least one 'SOURCE | DEST' line.");
        return;
      }
      const jobs = [];
      for (const line of lines) {
        const parts = line.split("|").map((p) => p.trim());
        if (parts.length < 2) {
          showAlert(`Invalid batch line (expected SOURCE | DEST): ${line}`);
          return;
        }
        jobs.push(Object.assign({
          source_link: parts[0],
          dest_link: parts[1],
          name: parts[2] || "",
        }, opts));
      }
      payload = { jobs };
    }
    try {
      const resp = await api("/api/jobs", { method: "POST", body: JSON.stringify(payload) });
      const created = resp.jobs || [resp.job];
      if (created.length && created[0]) {
        state.selectedJobId = created[0].id;
      }
      if (state.mode === "single") {
        $("f-name").value = "";
        $("f-source").value = "";
      } else {
        $("f-batch").value = "";
      }
      showAlert(`Queued ${created.length} job(s).`, true);
      await refreshAll();
    } catch (err) {
      showAlert(err.message);
    }
  }

  function renderKPIs() {
    const running = state.jobs.find((j) => j.status === "running");
    const queuedCount = state.jobs.filter((j) => j.status === "queued").length;
    const totalCopied = state.jobs.reduce((acc, j) => acc + (j.stats.copied || 0), 0);
    const totalSkipped = state.jobs.reduce((acc, j) => acc + (j.stats.skipped || 0), 0);
    const totalFailed = state.jobs.reduce((acc, j) => acc + (j.stats.failed || 0), 0);
    const totalBytes = state.jobs.reduce((acc, j) => acc + (j.stats.copied_bytes || 0), 0);

    $("kpi-queue").textContent = `${running ? 1 : 0} / ${queuedCount}`;
    $("kpi-queue-sub").textContent = running ? `Running: ${running.name}` : "Idle";
    $("kpi-copied").textContent = String(totalCopied);
    $("kpi-skipped").textContent = `Skipped: ${totalSkipped}`;
    $("kpi-gb").textContent = fmtGB(totalBytes);
    $("kpi-failed").textContent = `Failed: ${totalFailed}`;

    const active = running || state.jobs[0];
    const mbS = active ? (active.stats.mb_s || 0) : 0;
    const fMin = active ? (active.stats.files_min || 0) : 0;
    $("kpi-speed").textContent = `${Number(mbS).toFixed(1)} MB/s`;
    $("kpi-rate").textContent = `${Number(fMin).toFixed(1)} files/min`;

    if (running && running.stats.pacer_rate != null) {
      $("pacer-val").textContent = `${Number(running.stats.pacer_rate).toFixed(1)} / ${Number(running.stats.pacer_max_rate || 0).toFixed(1)}`;
    } else {
      $("pacer-val").textContent = "idle";
    }
  }

  function makePill(label, val) {
    const span = document.createElement("span");
    span.className = "pill";
    span.append(label + " ");
    const b = document.createElement("b");
    b.textContent = String(val);
    span.append(b);
    return span;
  }

  function renderQueue() {
    const list = $("queue-list");
    list.textContent = "";
    if (!state.jobs.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "No jobs queued yet. Paste a source & destination link on the left to start.";
      list.append(empty);
      return;
    }

    for (const job of state.jobs) {
      const card = document.createElement("div");
      card.className = "job-card" + (job.id === state.selectedJobId ? " selected" : "");

      const head = document.createElement("div");
      head.className = "job-head";

      const title = document.createElement("div");
      title.className = "job-title";
      const badge = document.createElement("span");
      badge.className = `status-badge st-${job.status}`;
      badge.textContent = job.status;
      const nameSpan = document.createElement("span");
      nameSpan.textContent = job.name;
      title.append(badge, nameSpan);

      const actions = document.createElement("div");
      actions.style.display = "flex";
      actions.style.gap = "6px";

      const btnLogs = document.createElement("button");
      btnLogs.className = "btn ghost sm";
      btnLogs.textContent = "Logs";
      btnLogs.onclick = () => selectJob(job.id);
      actions.append(btnLogs);

      if (job.status === "running" || job.status === "queued") {
        const btnStop = document.createElement("button");
        btnStop.className = "btn danger sm";
        btnStop.textContent = "Stop";
        btnStop.onclick = async () => {
          await api(`/api/jobs/${job.id}/stop`, { method: "POST" }).catch((e) => showAlert(e.message));
          await refreshAll();
        };
        actions.append(btnStop);
      } else {
        const btnRetry = document.createElement("button");
        btnRetry.className = "btn sm";
        btnRetry.textContent = "Retry / Resume";
        btnRetry.onclick = async () => {
          const resp = await api(`/api/jobs/${job.id}/retry`, { method: "POST" }).catch((e) => showAlert(e.message));
          if (resp && resp.job) state.selectedJobId = resp.job.id;
          await refreshAll();
        };
        const btnDel = document.createElement("button");
        btnDel.className = "btn ghost sm";
        btnDel.textContent = "Remove";
        btnDel.onclick = async () => {
          await api(`/api/jobs/${job.id}`, { method: "DELETE" }).catch((e) => showAlert(e.message));
          if (state.selectedJobId === job.id) state.selectedJobId = null;
          await refreshAll();
        };
        actions.append(btnRetry, btnDel);
      }

      head.append(title, actions);
      card.append(head);

      const meta = document.createElement("div");
      meta.className = "job-meta";
      const flags = [];
      if (job.config.fast_list) flags.push("fast-list");
      if (job.config.skip_completed_folders) flags.push("skip-completed");
      if (job.config.dry_run) flags.push("dry-run");
      meta.textContent = `${job.config.source_link} -> ${job.config.dest_link}` + (flags.length ? `  [${flags.join(", ")}]` : "");
      card.append(meta);

      const stats = document.createElement("div");
      stats.className = "job-stats";
      if (job.config.dry_run) {
        stats.append(
          makePill("Would copy", job.stats.would_copy_count || 0),
          makePill("Est", fmtGB(job.stats.would_copy_bytes || 0)),
        );
      } else {
        stats.append(
          makePill("Copied", job.stats.copied || 0),
          makePill("Skipped", job.stats.skipped || 0),
        );
        if (job.stats.skipped_folders) {
          stats.append(makePill("Skipped folders", job.stats.skipped_folders));
        }
        stats.append(
          makePill("Failed", job.stats.failed || 0),
          makePill("Vol", fmtGB(job.stats.copied_bytes || 0)),
        );
      }
      stats.append(makePill("Time", fmtDur(job.elapsed_sec || 0)));
      if (job.stats.current_folder && job.status === "running") {
        stats.append(makePill("Folder", job.stats.current_folder));
      }
      card.append(stats);

      if (job.stats.stop_reason) {
        const stop = document.createElement("div");
        stop.className = "job-stop";
        stop.textContent = "⚠️ " + job.stats.stop_reason;
        card.append(stop);
      }

      if (job.failed_items && job.failed_items.length) {
        const box = document.createElement("div");
        box.className = "fail-box";
        for (const fi of job.failed_items.slice(0, 20)) {
          const row = document.createElement("div");
          row.className = "fail-row";
          row.textContent = `✗ ${fi.name} [${fi.reason}] ${fi.error_message || ""}`;
          box.append(row);
        }
        if (job.failed_items.length > 20) {
          const more = document.createElement("div");
          more.className = "fail-row";
          more.textContent = `... +${job.failed_items.length - 20} more (see failed_report.json)`;
          box.append(more);
        }
        card.append(box);
      }

      list.append(card);
    }
  }

  function renderLogs() {
    const box = $("log-box");
    const jid = state.selectedJobId || (state.jobs[0] && state.jobs[0].id);
    if (!jid) {
      $("log-title").textContent = "Live Logs";
      box.textContent = "Waiting for job logs...";
      return;
    }
    const job = state.jobs.find((j) => j.id === jid);
    $("log-title").textContent = job ? `Live Logs — ${job.name} (${job.id})` : `Live Logs (${jid})`;
    const filter = $("log-filter").value;
    const lines = state.logsByJob[jid] || [];
    const filtered = filter === "WARN" ? lines.filter((l) => l.level === "WARNING" || l.level === "ERROR") : lines;
    box.textContent = "";
    if (!filtered.length) {
      box.textContent = "No log lines yet.";
      return;
    }
    const frag = document.createDocumentFragment();
    for (const entry of filtered) {
      const div = document.createElement("div");
      if (entry.level === "WARNING") div.className = "log-warn";
      else if (entry.level === "ERROR") div.className = "log-err";
      div.textContent = `${entry.ts}  ${entry.level.padEnd(7)} ${entry.message}`;
      frag.append(div);
    }
    box.append(frag);
    box.scrollTop = box.scrollHeight;
  }

  async function selectJob(jid) {
    state.selectedJobId = jid;
    renderQueue();
    try {
      const detail = await api(`/api/jobs/${jid}`);
      state.logsByJob[jid] = detail.logs || [];
    } catch (_) {}
    renderLogs();
  }

  function upsertJob(job) {
    const idx = state.jobs.findIndex((j) => j.id === job.id);
    if (idx >= 0) state.jobs[idx] = job;
    else state.jobs.unshift(job);
    if (!state.selectedJobId) state.selectedJobId = job.id;
  }

  async function refreshAll() {
    const [st, jobsResp] = await Promise.all([api("/api/status"), api("/api/jobs")]);
    state.status = st;
    state.jobs = jobsResp.jobs || [];
    if (st.auth) {
      $("auth-val").textContent = st.auth.account || `${st.auth.method} (${st.auth.detail})`;
    }
    if (!state.selectedJobId && state.jobs.length) {
      state.selectedJobId = state.jobs[0].id;
    }
    if (state.selectedJobId && !state.logsByJob[state.selectedJobId]) {
      const detail = await api(`/api/jobs/${state.selectedJobId}`).catch(() => null);
      if (detail) state.logsByJob[state.selectedJobId] = detail.logs || [];
    }
    renderKPIs();
    renderQueue();
    renderLogs();
  }

  function connectSSE() {
    const es = new EventSource("/api/events");
    es.onopen = () => {
      $("sse-dot").className = "dot live";
      $("sse-text").textContent = "LIVE";
    };
    es.onerror = () => {
      $("sse-dot").className = "dot warn";
      $("sse-text").textContent = "Reconnecting...";
    };
    es.addEventListener("snapshot", (ev) => {
      const data = JSON.parse(ev.data);
      state.jobs = data.jobs || [];
      if (!state.selectedJobId && state.jobs.length) state.selectedJobId = state.jobs[0].id;
      renderKPIs();
      renderQueue();
      renderLogs();
    });
    es.addEventListener("job_update", (ev) => {
      const job = JSON.parse(ev.data);
      upsertJob(job);
      renderKPIs();
      renderQueue();
    });
    es.addEventListener("log", (ev) => {
      const entry = JSON.parse(ev.data);
      const list = (state.logsByJob[entry.job_id] = state.logsByJob[entry.job_id] || []);
      list.push(entry);
      if (list.length > 400) list.shift();
      if ((state.selectedJobId || (state.jobs[0] && state.jobs[0].id)) === entry.job_id) {
        renderLogs();
      }
    });
  }

  $("tab-single").onclick = () => setMode("single");
  $("tab-batch").onclick = () => setMode("batch");
  document.querySelectorAll(".preset-btn").forEach((b) => {
    b.onclick = () => applyPreset(b.dataset.preset);
  });
  $("btn-enqueue").onclick = enqueueFromForm;
  $("btn-clear-finished").onclick = async () => {
    await api("/api/queue/clear", { method: "POST" }).catch((e) => showAlert(e.message));
    await refreshAll();
  };
  $("btn-check-auth").onclick = async () => {
    $("auth-val").textContent = "checking...";
    try {
      const resp = await api("/api/auth/check", { method: "POST" });
      $("auth-val").textContent = resp.account || "Authenticated";
      showAlert(`Connected as ${resp.account || "authenticated user"}.`, true);
    } catch (err) {
      $("auth-val").textContent = "not signed in";
      showAlert(`Auth check failed: ${err.message}`);
    }
  };
  $("log-filter").onchange = renderLogs;
  $("btn-copy-logs").onclick = () => {
    navigator.clipboard && navigator.clipboard.writeText($("log-box").textContent || "");
  };
  document.addEventListener("keydown", (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") enqueueFromForm();
  });

  refreshAll().then(connectSSE);
})();
</script>
</body>
</html>
"""
