#!/data/data/com.termux/files/usr/bin/python3
"""
mediaforge_web.py — MediaForge Web UI
A Flask wrapper that serves a Material Design interface
and runs your existing backend scripts unchanged.

Install:
    pip install flask --break-system-packages

Run:
    python3 mediaforge_web.py
    Then open http://localhost:5000 in your browser.
"""

import os
import sys
import shutil
import subprocess
import threading
import queue
import json
from pathlib import Path


# ── Dependency bootstrap ──────────────────────────────────────────────────────

from mf_deps import ensure_pkg

def _ensure_pkg(*tools):
    """Auto-install ffmpeg via the shared mf_deps helper."""
    missing = [t for t in tools if shutil.which(t) is None]
    if not missing:
        return
    print(f"[MediaForge] Missing: {', '.join(missing)} - installing ffmpeg ...")
    ensure_pkg(missing[0], "ffmpeg")
    still_missing = [t for t in tools if shutil.which(t) is None]
    if still_missing:
        print(f"[MediaForge] ERROR: still missing after install: {', '.join(still_missing)}")
        print("  Try manually:  pkg install ffmpeg")
        sys.exit(1)
    print(f"[MediaForge] OK - {', '.join(tools)} ready.\n")


def _ensure_flask():
    """Auto-install flask via pip if not importable."""
    try:
        import flask  # noqa: F401
        return
    except ImportError:
        pass
    print("[MediaForge] flask not found — attempting pip install flask …")
    try:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "flask",
             "--break-system-packages", "-q"],
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        print("[MediaForge] ERROR: pip install timed out.")
        sys.exit(1)
    try:
        import flask  # noqa: F401
        print("[MediaForge] OK — flask installed.\n")
    except ImportError:
        print("[MediaForge] ERROR: flask still not importable after install.")
        print("  Try manually:  pip install flask --break-system-packages")
        sys.exit(1)


_ensure_pkg("ffmpeg", "ffprobe")
_ensure_flask()

from flask import Flask, render_template_string, request, jsonify, Response
import time

app = Flask(__name__)

# ── Path to your existing scripts (same folder as this file) ──────────────────
SCRIPT_DIR = Path(__file__).parent

# ── Job output queue (for streaming progress to browser) ─────────────────────
_job_output: queue.Queue = queue.Queue()
_job_running: bool = False
_job_proc = None
_job_paused: bool = False
_job_stopped: bool = False


# ══════════════════════════════════════════════════════════════════════════════
#  HTML — The entire Material Design UI in one string
#  (Single-file approach — no separate template files needed)
# ══════════════════════════════════════════════════════════════════════════════

HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0">
  <title>MediaForge</title>
  <link rel="manifest" href="/manifest.json">
  <link rel="icon" type="image/png" href="/icon-192.png">
  <link rel="apple-touch-icon" href="/icon-192.png">
  <meta name="theme-color" content="#0f1117">

  <!-- Material Icons + Google Fonts -->
  <link href="https://fonts.googleapis.com/css2?family=Syne:wght@400;600;700;800&family=DM+Sans:wght@300;400;500&display=swap" rel="stylesheet">
  <link href="https://fonts.googleapis.com/icon?family=Material+Icons+Round" rel="stylesheet">

  <style>
    /* ── Reset & Base ─────────────────────────────────────────────────── */
    *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

    :root {
      --bg:         #0f1117;
      --surface:    #1a1d27;
      --surface2:   #22263a;
      --border:     #2e3247;
      --accent:     #7c6af7;
      --accent2:    #a78bfa;
      --green:      #34d399;
      --yellow:     #fbbf24;
      --red:        #f87171;
      --text:       #e2e8f0;
      --text-dim:   #64748b;
      --radius:     16px;
      --radius-sm:  10px;
    }

    html, body {
      background: var(--bg);
      color: var(--text);
      font-family: 'DM Sans', sans-serif;
      font-size: 15px;
      line-height: 1.6;
      min-height: 100vh;
    }

    /* ── Layout ───────────────────────────────────────────────────────── */
    .app-bar {
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      padding: 0 20px;
      height: 64px;
      display: flex;
      align-items: center;
      gap: 14px;
      position: sticky;
      top: 0;
      z-index: 100;
    }

    .app-bar-logo {
      width: 36px; height: 36px;
      background: linear-gradient(135deg, var(--accent), var(--accent2));
      border-radius: 10px;
      display: flex; align-items: center; justify-content: center;
    }

    .app-bar-logo .material-icons-round { font-size: 20px; color: white; }

    .app-bar-title {
      font-family: 'Syne', sans-serif;
      font-weight: 800;
      font-size: 20px;
      letter-spacing: -0.3px;
    }

    .app-bar-title span {
      color: var(--accent2);
    }

    .main {
      max-width: 680px;
      margin: 0 auto;
      padding: 24px 16px 48px;
    }

    /* ── Tool Cards ───────────────────────────────────────────────────── */
    .section-label {
      font-family: 'Syne', sans-serif;
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 1.5px;
      text-transform: uppercase;
      color: var(--text-dim);
      margin-bottom: 12px;
      margin-top: 28px;
    }

    .tool-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 12px;
      margin-bottom: 8px;
    }

    .tool-card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 18px 16px;
      cursor: pointer;
      transition: border-color 0.15s, transform 0.15s, background 0.15s;
      text-align: left;
      display: flex;
      flex-direction: column;
      gap: 8px;
      -webkit-tap-highlight-color: transparent;
    }

    .tool-card:hover, .tool-card:active {
      border-color: var(--accent);
      background: var(--surface2);
      transform: translateY(-1px);
    }

    .tool-card.active {
      border-color: var(--accent);
      background: var(--surface2);
    }

    .tool-icon {
      width: 40px; height: 40px;
      border-radius: var(--radius-sm);
      display: flex; align-items: center; justify-content: center;
      font-size: 20px;
    }

    .tool-name {
      font-family: 'Syne', sans-serif;
      font-weight: 700;
      font-size: 14px;
      line-height: 1.3;
    }

    .tool-desc {
      font-size: 12px;
      color: var(--text-dim);
      line-height: 1.4;
    }

    /* ── Panel (settings + run area) ──────────────────────────────────── */
    .panel {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      margin-top: 16px;
      overflow: hidden;
      display: none;
    }

    .panel.visible { display: block; }

    .panel-header {
      padding: 18px 20px 14px;
      border-bottom: 1px solid var(--border);
      display: flex;
      align-items: center;
      gap: 10px;
    }

    .panel-header-title {
      font-family: 'Syne', sans-serif;
      font-weight: 700;
      font-size: 16px;
      flex: 1;
    }

    .panel-body { padding: 20px; }

    /* ── Form Controls ────────────────────────────────────────────────── */
    .field {
      margin-bottom: 16px;
    }

    .field label {
      display: block;
      font-size: 12px;
      font-weight: 500;
      color: var(--text-dim);
      margin-bottom: 6px;
      letter-spacing: 0.3px;
    }

    .field input[type="text"],
    .field select {
      width: 100%;
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
      padding: 11px 14px;
      color: var(--text);
      font-family: 'DM Sans', sans-serif;
      font-size: 14px;
      outline: none;
      transition: border-color 0.15s;
      -webkit-appearance: none;
    }

    .field input[type="text"]:focus,
    .field select:focus {
      border-color: var(--accent);
    }

    .field select {
      background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='%2364748b'%3E%3Cpath d='M7 10l5 5 5-5z'/%3E%3C/svg%3E");
      background-repeat: no-repeat;
      background-position: right 12px center;
      padding-right: 36px;
    }

    /* Toggle switch */
    .toggle-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 10px 0;
      border-bottom: 1px solid var(--border);
    }

    .toggle-row:last-child { border-bottom: none; }

    .toggle-label { font-size: 14px; }
    .toggle-hint  { font-size: 12px; color: var(--text-dim); }

    .toggle {
      position: relative;
      width: 44px; height: 24px;
      flex-shrink: 0;
    }

    .toggle input { opacity: 0; width: 0; height: 0; }

    .toggle-track {
      position: absolute;
      inset: 0;
      background: var(--border);
      border-radius: 12px;
      transition: background 0.2s;
      cursor: pointer;
    }

    .toggle-track::after {
      content: '';
      position: absolute;
      width: 18px; height: 18px;
      background: white;
      border-radius: 50%;
      top: 3px; left: 3px;
      transition: transform 0.2s;
    }

    .toggle input:checked + .toggle-track { background: var(--accent); }
    .toggle input:checked + .toggle-track::after { transform: translateX(20px); }

    /* ── Run Button ───────────────────────────────────────────────────── */
    .btn-run {
      width: 100%;
      background: linear-gradient(135deg, var(--accent), #6d5ce7);
      color: white;
      border: none;
      border-radius: var(--radius-sm);
      padding: 14px;
      font-family: 'Syne', sans-serif;
      font-weight: 700;
      font-size: 15px;
      letter-spacing: 0.3px;
      cursor: pointer;
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      margin-top: 20px;
      transition: opacity 0.15s, transform 0.15s;
      -webkit-tap-highlight-color: transparent;
    }

    .btn-run:hover   { opacity: 0.9; transform: translateY(-1px); }
    .btn-run:active  { transform: translateY(0); }
    .btn-run:disabled {
      opacity: 0.4;
      cursor: not-allowed;
      transform: none;
    }

    /* ── Output Terminal ──────────────────────────────────────────────── */
    .output-panel {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      margin-top: 16px;
      overflow: hidden;
      display: none;
    }

    .output-panel.visible { display: block; }

    .output-header {
      padding: 12px 16px;
      border-bottom: 1px solid var(--border);
      display: flex;
      align-items: center;
      gap: 8px;
      font-family: 'Syne', sans-serif;
      font-weight: 700;
      font-size: 13px;
    }

    .status-dot {
      width: 8px; height: 8px;
      border-radius: 50%;
      background: var(--text-dim);
      transition: background 0.3s;
    }

    .status-dot.running  { background: var(--yellow); animation: pulse 1s infinite; }
    .status-dot.done     { background: var(--green); }
    .status-dot.error    { background: var(--red); }

    @keyframes pulse {
      0%, 100% { opacity: 1; }
      50%       { opacity: 0.3; }
    }

    .output-body {
      padding: 14px 16px;
      font-family: 'Courier New', monospace;
      font-size: 12px;
      line-height: 1.7;
      max-height: 320px;
      overflow-y: auto;
      color: #94a3b8;
    }

    .output-body .line-ok     { color: var(--green); }
    .output-body .line-warn   { color: var(--yellow); }
    .output-body .line-error  { color: var(--red); }
    .output-body .line-info   { color: var(--accent2); }

    /* ── Bottom nav hint ──────────────────────────────────────────────── */
    .nav-hint {
      text-align: center;
      color: var(--text-dim);
      font-size: 12px;
      margin-top: 40px;
      padding-top: 20px;
      border-top: 1px solid var(--border);
    }

    /* ── Responsive ───────────────────────────────────────────────────── */
    @media (max-width: 400px) {
      .tool-grid { grid-template-columns: 1fr; }
    }

    /* ── Folder Picker ────────────────────────────────────────────────── */
    .path-row {
      display: flex;
      gap: 8px;
      align-items: stretch;
    }

    .path-row input[type="text"] {
      flex: 1;
      min-width: 0;
    }

    .btn-browse {
      background: var(--surface2);
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
      color: var(--accent2);
      padding: 0 14px;
      font-size: 20px;
      cursor: pointer;
      display: flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
      transition: background 0.15s, border-color 0.15s;
      -webkit-tap-highlight-color: transparent;
    }

    .btn-browse:hover, .btn-browse:active {
      background: var(--border);
      border-color: var(--accent);
    }

    /* Modal overlay */
    .picker-overlay {
      display: none;
      position: fixed;
      inset: 0;
      background: rgba(0,0,0,0.7);
      z-index: 500;
      align-items: flex-end;
      justify-content: center;
    }

    .picker-overlay.open {
      display: flex;
    }

    .picker-sheet {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius) var(--radius) 0 0;
      width: 100%;
      max-width: 680px;
      max-height: 75vh;
      display: flex;
      flex-direction: column;
      overflow: hidden;
      animation: slide-up 0.2s ease;
    }

    @keyframes slide-up {
      from { transform: translateY(40px); opacity: 0; }
      to   { transform: translateY(0);    opacity: 1; }
    }

    .picker-quick {
      display: flex; gap: 8px; padding: 10px 16px 0;
    }
    .picker-quick button {
      flex: 1; display: flex; align-items: center; justify-content: center; gap: 6px;
      padding: 9px 10px; border-radius: 10px; cursor: pointer;
      background: rgba(139,92,246,0.15); color: #c4b5fd;
      border: 1px solid rgba(139,92,246,0.4); font: inherit; font-size: 14px;
    }
    .picker-quick button:active { background: rgba(139,92,246,0.35); }
    .picker-header {
      padding: 16px 20px 12px;
      border-bottom: 1px solid var(--border);
      display: flex;
      align-items: center;
      gap: 10px;
    }

    .picker-header-title {
      font-family: 'Syne', sans-serif;
      font-weight: 700;
      font-size: 15px;
      flex: 1;
    }

    .picker-close {
      background: none;
      border: none;
      color: var(--text-dim);
      font-size: 22px;
      cursor: pointer;
      padding: 4px;
      line-height: 1;
    }

    .picker-breadcrumb {
      padding: 10px 20px;
      border-bottom: 1px solid var(--border);
      display: flex;
      flex-wrap: wrap;
      gap: 4px;
      align-items: center;
      font-size: 12px;
      color: var(--text-dim);
    }

    .picker-breadcrumb .crumb {
      color: var(--accent2);
      cursor: pointer;
      background: none;
      border: none;
      font-size: 12px;
      font-family: 'DM Sans', sans-serif;
      padding: 2px 4px;
      border-radius: 4px;
    }

    .picker-breadcrumb .crumb:hover {
      background: var(--surface2);
    }

    .picker-breadcrumb .sep {
      color: var(--border);
    }

    .picker-list {
      overflow-y: auto;
      flex: 1;
    }

    .picker-item {
      display: flex;
      align-items: center;
      gap: 12px;
      padding: 14px 20px;
      cursor: pointer;
      border-bottom: 1px solid var(--border);
      font-size: 14px;
      background: none;
      border-left: none;
      border-right: none;
      border-top: none;
      width: 100%;
      text-align: left;
      color: var(--text);
      font-family: 'DM Sans', sans-serif;
      -webkit-tap-highlight-color: transparent;
    }

    .picker-item:last-child { border-bottom: none; }

    .picker-item:hover, .picker-item:active {
      background: var(--surface2);
    }

    .picker-item-icon {
      color: var(--accent2);
      font-size: 20px;
      flex-shrink: 0;
    }

    .picker-empty {
      padding: 32px 20px;
      text-align: center;
      color: var(--text-dim);
      font-size: 14px;
    }

    .picker-footer {
      padding: 14px 20px;
      border-top: 1px solid var(--border);
      display: flex;
      gap: 10px;
    }

    .btn-select-folder {
      flex: 1;
      background: linear-gradient(135deg, var(--accent), #6d5ce7);
      color: white;
      border: none;
      border-radius: var(--radius-sm);
      padding: 13px;
      font-family: 'Syne', sans-serif;
      font-weight: 700;
      font-size: 14px;
      cursor: pointer;
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      transition: opacity 0.15s;
    }

    .btn-select-folder:hover { opacity: 0.9; }

    .btn-cancel-picker {
      background: var(--surface2);
      border: 1px solid var(--border);
      color: var(--text-dim);
      border-radius: var(--radius-sm);
      padding: 13px 18px;
      font-family: 'DM Sans', sans-serif;
      font-size: 14px;
      cursor: pointer;
    }

    .picker-loading {
      padding: 32px 20px;
      text-align: center;
      color: var(--text-dim);
      font-size: 14px;
    }

    .picker-item-file {
      /* slightly different look for file entries */
    }

    .picker-item-name {
      flex: 1;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .picker-item-ext {
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.5px;
      color: var(--text-dim);
      background: var(--surface2);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 2px 6px;
      flex-shrink: 0;
    }

    .pwrap{padding:12px 16px;border-bottom:1px solid var(--border);display:none}
    .plabel{display:flex;justify-content:space-between;gap:8px;font-size:12px;color:var(--text-dim);margin:6px 0 4px}
    .plabel span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .pbar{height:10px;background:var(--bg);border:1px solid var(--border);border-radius:6px;overflow:hidden}
    .pbar>div{height:100%;width:0;background:linear-gradient(90deg,var(--accent),var(--accent2));transition:width .3s}
    .jobctl{display:none;gap:8px;padding:10px 16px;border-bottom:1px solid var(--border)}
    .jobctl button{flex:1;padding:11px;border-radius:10px;border:1px solid var(--border);background:var(--surface2);color:var(--text);font-family:'Syne',sans-serif;font-weight:700;font-size:13px;cursor:pointer}
    .jobctl button.stop{border-color:var(--red);color:var(--red)}
  </style>
<style id="mfs-css">
.btn-run,.btn-select-folder{background:var(--btn-bg,linear-gradient(135deg,var(--accent),#6d5ce7));color:var(--btn-fg,#fff);border:var(--btn-border,none)}
.btn-run,.btn-select-folder,.btn-browse,.btn-cancel-picker,.jobctl button{border-radius:var(--btn-radius,10px)}
.mfs-btn{margin-left:auto;flex-shrink:0;background:var(--surface2);border:1px solid var(--border);color:var(--text);width:40px;height:40px;border-radius:12px;cursor:pointer;display:flex;align-items:center;justify-content:center;-webkit-tap-highlight-color:transparent}
.mfs-overlay{position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,.55);z-index:9999;display:none;align-items:flex-end;justify-content:center}
.mfs-panel{background:var(--surface);color:var(--text);width:100%;max-width:560px;max-height:90vh;border-radius:20px 20px 0 0;display:flex;flex-direction:column;border:1px solid var(--border)}
.mfs-head{display:flex;justify-content:space-between;align-items:center;padding:16px 18px;font-family:'Syne',sans-serif;font-weight:800;font-size:18px;border-bottom:1px solid var(--border)}
.mfs-x{background:none;border:0;color:var(--text-dim);font-size:22px;cursor:pointer;padding:4px 8px}
.mfs-body{padding:6px 18px 24px;overflow-y:auto}
.mfs-sec{margin:18px 0 8px;font-family:'Syne',sans-serif;font-weight:700;font-size:12px;letter-spacing:1px;text-transform:uppercase;color:var(--text-dim)}
.mfs-chips{display:flex;flex-wrap:wrap;gap:8px}
.mfs-chip{padding:9px 14px;border-radius:999px;border:1px solid var(--border);background:var(--surface2);color:var(--text);font-size:13px;cursor:pointer}
.mfs-chip.on{background:var(--accent);border-color:var(--accent);color:#fff}
.mfs-row{display:flex;align-items:center;gap:10px;margin:8px 0;font-size:14px}
.mfs-row span{flex:1}
.mfs-row input[type=color]{width:46px;height:34px;border:1px solid var(--border);border-radius:8px;background:none;padding:2px}
.mfs-mini{padding:7px 11px;border-radius:8px;border:1px solid var(--border);background:var(--surface2);color:var(--text-dim);font-size:12px;cursor:pointer}
.mfs-lab{display:flex;flex-direction:column;gap:4px;margin:8px 0;font-size:12px;color:var(--text-dim)}
.mfs-lab input{padding:10px;border-radius:10px;border:1px solid var(--border);background:var(--bg);color:var(--text);font-size:14px}
.mfs-reset{margin-top:20px;width:100%;padding:12px;border-radius:10px;border:1px solid var(--red);background:none;color:var(--red);font-weight:700;cursor:pointer}
</style>
<script>
var MF_THEMES={
 dark:{n:'Dark',s:'dark',v:{'--bg':'#0f1117','--surface':'#1a1d27','--surface2':'#22263a','--border':'#2e3247','--accent':'#7c6af7','--accent2':'#a78bfa','--text':'#e2e8f0','--text-dim':'#64748b'}},
 light:{n:'Light',s:'light',v:{'--bg':'#f4f5fb','--surface':'#ffffff','--surface2':'#eceef8','--border':'#d5d9ea','--accent':'#6d5ce7','--accent2':'#5b49d6','--text':'#1f2437','--text-dim':'#6b7388'}},
 amoled:{n:'AMOLED',s:'dark',v:{'--bg':'#000000','--surface':'#0b0b0f','--surface2':'#14141c','--border':'#25252f','--accent':'#7c6af7','--accent2':'#a78bfa','--text':'#f1f5f9','--text-dim':'#7a8699'}},
 ocean:{n:'Ocean',s:'dark',v:{'--bg':'#08141f','--surface':'#0f2233','--surface2':'#153047','--border':'#1f4560','--accent':'#22b8cf','--accent2':'#66d9e8','--text':'#e3f4f8','--text-dim':'#6f94a6'}},
 forest:{n:'Forest',s:'dark',v:{'--bg':'#0d1410','--surface':'#15211a','--surface2':'#1c2d23','--border':'#2a4435','--accent':'#34d399','--accent2':'#6ee7b7','--text':'#e6f4ea','--text-dim':'#6b8f7a'}},
 sunset:{n:'Sunset',s:'dark',v:{'--bg':'#170f12','--surface':'#241519','--surface2':'#321c22','--border':'#4a2a32','--accent':'#fb7185','--accent2':'#fdba74','--text':'#fde8e4','--text-dim':'#a07a7a'}}
};
var MF_STYLES={gradient:{n:'Gradient',r:'10px'},solid:{n:'Solid',r:'10px'},pill:{n:'Pill',r:'999px'},square:{n:'Square',r:'3px'},outline:{n:'Outline',r:'10px'}};
var MF_DEF={theme:'dark',bg:null,btn:null,style:'gradient',labels:{}};
function mfClone(o){return JSON.parse(JSON.stringify(o));}
function mfLoad(){try{var j=JSON.parse(localStorage.getItem('mf_theme')||'null');if(j&&typeof j==='object'){var c=mfClone(MF_DEF);for(var k in j)c[k]=j[k];if(!c.labels)c.labels={};return c;}}catch(e){}return mfClone(MF_DEF);}
function mfSave(c){try{localStorage.setItem('mf_theme',JSON.stringify(c));}catch(e){}}
function mfRGB(h){h=(h||'').trim();if(h.charAt(0)!=='#'||h.length!==7)return null;return [parseInt(h.substr(1,2),16),parseInt(h.substr(3,2),16),parseInt(h.substr(5,2),16)];}
function mfHex(r,g,b){return '#'+[r,g,b].map(function(x){x=Math.max(0,Math.min(255,Math.round(x)));return (x<16?'0':'')+x.toString(16);}).join('');}
function mfShade(h,f){var c=mfRGB(h);return c?mfHex(c[0]*f,c[1]*f,c[2]*f):h;}
function mfFg(h){var c=mfRGB(h);if(!c)return '#fff';return (0.299*c[0]+0.587*c[1]+0.114*c[2])/255>0.62?'#111':'#fff';}
function mfApply(c){
 var t=c.theme;
 if(t==='auto'){t=(window.matchMedia&&window.matchMedia('(prefers-color-scheme: light)').matches)?'light':'dark';}
 var th=MF_THEMES[t]||MF_THEMES.dark,st=document.documentElement.style;
 for(var k in th.v)st.setProperty(k,th.v[k]);
 if(c.bg)st.setProperty('--bg',c.bg);
 st.setProperty('color-scheme',th.s);
 var sty=MF_STYLES[c.style]||MF_STYLES.gradient;
 st.setProperty('--btn-radius',sty.r);
 var col=c.btn,acc=th.v['--accent'];
 if(c.style==='outline'){st.setProperty('--btn-bg','transparent');st.setProperty('--btn-fg',col||th.v['--accent2']);st.setProperty('--btn-border','2px solid '+(col||acc));}
 else if(c.style==='solid'){var b=col||acc;st.setProperty('--btn-bg',b);st.setProperty('--btn-fg',mfFg(b));st.setProperty('--btn-border','none');}
 else if(col){st.setProperty('--btn-bg','linear-gradient(135deg,'+col+','+mfShade(col,0.8)+')');st.setProperty('--btn-fg',mfFg(col));st.setProperty('--btn-border','none');}
 else{st.removeProperty('--btn-bg');st.removeProperty('--btn-fg');st.removeProperty('--btn-border');}
 var m=document.querySelector('meta[name="theme-color"]');if(m)m.setAttribute('content',c.bg||th.v['--bg']);
}
var MF_CFG=mfLoad();mfApply(MF_CFG);
</script>
</head>
<body>

<!-- App Bar -->
<div class="app-bar">
  <div class="app-bar-logo">
    <span class="material-icons-round">audio_file</span>
  </div>
  <div class="app-bar-title">Media<span>Forge</span></div>
  <button type="button" class="mfs-btn" onclick="mfsOpen()" aria-label="Settings"><span class="material-icons-round">settings</span></button>
</div>

<!-- Settings panel -->
<div id="mf-settings" class="mfs-overlay">
 <div class="mfs-panel">
  <div class="mfs-head"><span>Settings</span><button type="button" class="mfs-x" onclick="mfsClose()">&#10005;</button></div>
  <div class="mfs-body">
   <div class="mfs-sec">Theme</div>
   <div id="mfs-themes" class="mfs-chips"></div>
   <div class="mfs-sec">Colors</div>
   <div class="mfs-row"><span>Background</span><input type="color" id="mfs-bgc"><button type="button" class="mfs-mini" onclick="mfsResetBg()">Reset</button></div>
   <div class="mfs-row"><span>Button color</span><input type="color" id="mfs-btc"><button type="button" class="mfs-mini" onclick="mfsResetBtn()">Reset</button></div>
   <div class="mfs-sec">Button style</div>
   <div id="mfs-styles" class="mfs-chips"></div>
   <div class="mfs-sec">Labels (blank = default)</div>
   <div id="mfs-labels"></div>
   <button type="button" class="mfs-reset" onclick="mfsResetAll()">Reset everything</button>
  </div>
 </div>
</div>

<!-- Main Content -->
<div class="main">

  <div class="section-label">Tools</div>

  <div class="tool-grid">

    <button class="tool-card" onclick="selectTool('scanner')" id="card-scanner">
      <div class="tool-icon" style="background:var(--surface2)">🔍</div>
      <div class="tool-name">MP3 Scanner</div>
      <div class="tool-desc">Audit files for corruption and missing tags</div>
    </button>

    <button class="tool-card" onclick="selectTool('compressor')" id="card-compressor">
      <div class="tool-icon" style="background:var(--surface2)">🎵</div>
      <div class="tool-name">MP3 Compressor</div>
      <div class="tool-desc">Re-encode high-bitrate MP3s to save space</div>
    </button>

    <button class="tool-card" onclick="selectTool('audiobook')" id="card-audiobook">
      <div class="tool-icon" style="background:var(--surface2)">📖</div>
      <div class="tool-name">Audiobook Split</div>
      <div class="tool-desc">Split audiobooks into chapter files</div>
    </button>

    <button class="tool-card" onclick="selectTool('video')" id="card-video">
      <div class="tool-icon" style="background:var(--surface2)">🎬</div>
      <div class="tool-name">Video Converter</div>
      <div class="tool-desc">Convert video files via ffmpeg</div>
    </button>

    <button class="tool-card" onclick="selectTool('organizer')" id="card-organizer">
      <div class="tool-icon" style="background:var(--surface2)">🎵</div>
      <div class="tool-name">Music Organizer</div>
      <div class="tool-desc">Sort music into Artist / Album folders</div>
    </button>

    <button class="tool-card" onclick="selectTool('amv')" id="card-amv">
      <div class="tool-icon" style="background:var(--surface2)">📼</div>
      <div class="tool-name">AMV Converter</div>
      <div class="tool-desc">Convert video to AMV player format</div>
    </button>

  </div>

  <!-- ── MP3 SCANNER PANEL ─────────────────────────────────────────── -->
  <div class="panel" id="panel-scanner">
    <div class="panel-header">
      <span class="material-icons-round" style="color:var(--accent2)">search</span>
      <div class="panel-header-title">MP3 Scanner</div>
    </div>
    <div class="panel-body">

      <div class="field">
        <label>FOLDER TO SCAN</label>
        <div class="path-row">
          <input type="text" id="scanner-dir"
            value="/storage/emulated/0/Music"
            placeholder="/storage/emulated/0/Music">
          <button class="btn-browse" onclick="openPicker('scanner-dir')" title="Browse">📁</button>
        </div>
      </div>

      <div class="field">
        <label>MINIMUM FILE SIZE (bytes)</label>
        <input type="text" id="scanner-minsize" value="10000">
      </div>

      <div class="field">
        <label>DUPLICATE DETECTION</label>
        <select id="scanner-dupes">
          <option value="both">By name and size</option>
          <option value="name">By name only</option>
          <option value="size">By size only</option>
          <option value="off">Off</option>
        </select>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Recursive scan</div>
          <div class="toggle-hint">Include all subfolders</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="scanner-recursive" checked>
          <div class="toggle-track"></div>
        </label>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Flag missing ID3 tags</div>
          <div class="toggle-hint">Warn on files with no artist or title</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="scanner-id3" checked>
          <div class="toggle-track"></div>
        </label>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Save CSV report</div>
          <div class="toggle-hint">Write results to scan folder</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="scanner-csv" checked>
          <div class="toggle-track"></div>
        </label>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Move files after scan</div>
          <div class="toggle-hint">Sort into complete / incomplete folders</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="scanner-move">
          <div class="toggle-track"></div>
        </label>
      </div>

      <button class="btn-run" id="btn-scanner" onclick="runTool('scanner')">
        <span class="material-icons-round">play_arrow</span>
        Run Scanner
      </button>

    </div>
  </div>

  <!-- ── MP3 COMPRESSOR PANEL ──────────────────────────────────────── -->
  <div class="panel" id="panel-compressor">
    <div class="panel-header">
      <span class="material-icons-round" style="color:var(--accent2)">compress</span>
      <div class="panel-header-title">MP3 Compressor</div>
    </div>
    <div class="panel-body">

      <div class="field">
        <label>SOURCE FOLDER</label>
        <div class="path-row">
          <input type="text" id="compressor-source"
            value="/storage/emulated/0/Music">
          <button class="btn-browse" onclick="openPicker('compressor-source')" title="Browse">📁</button>
          <button class="btn-browse" onclick="openQueuePicker()" title="Add files to queue">🎵</button>
        </div>
      </div>

      <div class="field">
        <label>OUTPUT FOLDER</label>
        <div class="path-row">
          <input type="text" id="compressor-output"
            value="/storage/emulated/0/Music/compressed">
          <button class="btn-browse" onclick="openPicker('compressor-output')" title="Browse">📁</button>
        </div>
      </div>

      <div class="field">
        <label>TARGET BITRATE</label>
        <select id="compressor-bitrate">
          <option>128k</option>
          <option selected>192k</option>
          <option>256k</option>
          <option>320k</option>
          <option>ultra-32k</option>
          <option>ultra-24k</option>
          <option>ultra-64k</option>
        </select>
      </div>

      <div class="field">
        <label>SKIP THRESHOLD (kbps — files at or below are skipped)</label>
        <input type="text" id="compressor-skip" value="" placeholder="blank = target bitrate">
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Recursive scan</div>
          <div class="toggle-hint">Include all subfolders</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="compressor-recursive" checked>
          <div class="toggle-track"></div>
        </label>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Delete original after verify</div>
          <div class="toggle-hint">Removes source only after output confirmed good</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="compressor-delete">
          <div class="toggle-track"></div>
        </label>
      </div>

      <div class="field">
        <label>PRESET</label>
        <div style="display:flex;gap:6px">
          <select id="compressor-preset" onchange="cmpPresetChange()" style="flex:1"></select>
          <button class="btn-browse" onclick="cmpPresetSave()" title="Save preset">💾</button>
          <button class="btn-browse" onclick="cmpPresetDelete()" title="Delete preset">🗑</button>
        </div>
      </div>

      <details id="compressor-opts" style="display:none;margin:10px 0">
        <summary style="cursor:pointer;padding:8px 0">More options</summary>
        <div id="compressor-opts-body"></div>
      </details>

      <button class="btn-run" id="btn-compressor" onclick="runTool('compressor')">
        <span class="material-icons-round">play_arrow</span>
        Run Compressor
      </button>

    </div>
  </div>

  <!-- ── AUDIOBOOK PANEL ───────────────────────────────────────────── -->
  <div class="panel" id="panel-audiobook">
    <div class="panel-header">
      <span class="material-icons-round" style="color:var(--accent2)">menu_book</span>
      <div class="panel-header-title">Audiobook Splitter</div>
    </div>
    <div class="panel-body">

      <div class="field">
        <label>INPUT — FOLDER OR SINGLE FILE</label>
        <div class="path-row">
          <input type="text" id="audiobook-input"
            value="/storage/emulated/0/Audiobooks">
          <button class="btn-browse" onclick="openPicker('audiobook-input','folders')" title="Browse folders">📁</button>
          <button class="btn-browse" onclick="openPicker('audiobook-input','both','.m4b,.mp3,.flac,.ogg,.opus,.aac,.wma,.wav,.m4a,.mp4')" title="Browse files">🎵</button>
        </div>
      </div>

      <div class="field">
        <label>OUTPUT FOLDER</label>
        <div class="path-row">
          <input type="text" id="audiobook-output"
            value="/storage/emulated/0/Audiobooks/split">
          <button class="btn-browse" onclick="openPicker('audiobook-output')" title="Browse">📁</button>
        </div>
      </div>

      <div class="field">
        <label>OUTPUT BITRATE (kbps)</label>
        <select id="audiobook-bitrate">
          <option>24</option>
          <option>32</option>
          <option>48</option>
          <option selected>64</option>
          <option>96</option>
          <option>128</option>
        </select>
      </div>

      <div class="field">
        <label>CHANNELS</label>
        <select id="audiobook-channels">
          <option value="source" selected>Keep source</option>
          <option value="mono">Mono</option>
          <option value="stereo">Stereo</option>
        </select>
      </div>

      <div class="field">
        <label>FALLBACK INTERVAL (minutes, used when no chapters detected)</label>
        <input type="text" id="audiobook-interval" value="30">
      </div>

      <div class="field">
        <label>SHORT NAME (blank = auto-detect; used for a single book)</label>
        <input type="text" id="audiobook-shortname" value="" placeholder="e.g. Precipice">
      </div>

      <div class="field">
        <label>FILENAME FORMAT</label>
        <input type="text" id="audiobook-nameformat" value="{num} - {name}">
        <div style="font-size:11px;color:var(--text-dim);margin-top:4px">Tokens: {num} {n} {total} {name} {chapter} {prefix}</div>
      </div>

      <div class="field">
        <label>NAME STYLE (filenames only)</label>
        <select id="audiobook-namestyle">
          <option value="plain" selected>Plain (keep capitals and spaces)</option>
          <option value="slug">Slug (lowercase-with-hyphens)</option>
        </select>
      </div>

      <div class="field">
        <label>AUTO-NAME SOURCE</label>
        <select id="audiobook-namesrc">
          <option value="tags" selected>Book tags (album/title)</option>
          <option value="filename">Source filename</option>
        </select>
      </div>

      <div class="field">
        <label>CHAPTER FILENAME PREFIX</label>
        <input type="text" id="audiobook-prefix" value="Chapter">
      </div>

      <div class="field">
        <label>SILENCE THRESHOLD (dB)</label>
        <input type="text" id="audiobook-silthresh" value="-40">
      </div>

      <div class="field">
        <label>MIN SILENCE LENGTH (seconds)</label>
        <input type="text" id="audiobook-sildur" value="2.0">
      </div>

      <div class="field">
        <label>MIN CHAPTER LENGTH (minutes, silence detection only)</label>
        <input type="text" id="audiobook-minchap" value="10">
      </div>

      <div class="field">
        <label>MAX CHAPTER LENGTH (minutes, 0 = off)</label>
        <input type="text" id="audiobook-maxchap" value="45">
      </div>

      <div class="field">
        <label>ID3 TAG MODE</label>
        <select id="audiobook-id3">
          <option value="keep" selected>Keep existing tags</option>
          <option value="write">Write new tags</option>
        </select>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Recursive scan</div>
          <div class="toggle-hint">Include all subfolders</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="audiobook-recursive" checked>
          <div class="toggle-track"></div>
        </label>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Delete original after verify</div>
          <div class="toggle-hint">Removes source only if every chunk succeeded</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="audiobook-delete">
          <div class="toggle-track"></div>
        </label>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Verbose ffmpeg output</div>
          <div class="toggle-hint">Show full ffmpeg logs</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="audiobook-verbose">
          <div class="toggle-track"></div>
        </label>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Reset resume progress first</div>
          <div class="toggle-hint">Clears saved progress, then runs</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="audiobook-reset">
          <div class="toggle-track"></div>
        </label>
      </div>


      <div class="toggle-row">
        <div>
          <div class="toggle-label">Dry run</div>
          <div class="toggle-hint">Preview only — no files written</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="audiobook-dryrun">
          <div class="toggle-track"></div>
        </label>
      </div>

      <div class="field">
        <label>PRESET</label>
        <div style="display:flex;gap:6px">
          <select id="audiobook-preset" onchange="abPresetChange()" style="flex:1"></select>
          <button class="btn-browse" onclick="abPresetSave()" title="Save preset"><span class="material-icons-round" style="font-size:18px">save</span></button>
          <button class="btn-browse" onclick="abPresetDelete()" title="Delete preset"><span class="material-icons-round" style="font-size:18px">delete</span></button>
        </div>
      </div>

      <button class="btn-run" id="btn-audiobook" onclick="runTool('audiobook')">
        <span class="material-icons-round">play_arrow</span>
        Run Splitter
      </button>

    </div>
  </div>

  <!-- ── VIDEO CONVERTER PANEL ─────────────────────────────────────── -->
  <div class="panel" id="panel-video">
    <div class="panel-header">
      <span class="material-icons-round" style="color:var(--accent2)">movie</span>
      <div class="panel-header-title">Video Converter</div>
    </div>
    <div class="panel-body">

      <div class="field">
        <label>INPUT — FOLDER OR SINGLE FILE</label>
        <div class="path-row">
          <input type="text" id="video-input"
            value="/storage/emulated/0/Movies">
          <button class="btn-browse" onclick="openPicker('video-input','folders')" title="Browse folders">📁</button>
          <button class="btn-browse" onclick="openPicker('video-input','files','.mp4,.mkv,.avi,.mov,.wmv,.flv')" title="Browse files">🎬</button>
        </div>
      </div>

      <div class="field">
        <label>OUTPUT SUBFOLDER NAME</label>
        <input type="text" id="video-output" value="converted">
      </div>

      <div class="field">
        <label>PRESET</label>
        <select id="video-preset">
          <option>Mobile</option>
          <option>High Quality</option>
          <option>Web Ready</option>
          <option>Audio Only</option>
          <option>AMV Compatible</option>
        </select>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Recursive scan</div>
          <div class="toggle-hint">Include all subfolders</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="video-recursive" checked>
          <div class="toggle-track"></div>
        </label>
      </div>

      <button class="btn-run" id="btn-video" onclick="runTool('video')">
        <span class="material-icons-round">play_arrow</span>
        Run Converter
      </button>

    </div>
  </div>

  <!-- ── MUSIC ORGANIZER PANEL ─────────────────────────────────────── -->
  <div class="panel" id="panel-organizer">
    <div class="panel-header">
      <span class="material-icons-round" style="color:var(--accent2)">folder_special</span>
      <div class="panel-header-title">Music Organizer</div>
    </div>
    <div class="panel-body">

      <div class="field">
        <label>SOURCE FOLDER</label>
        <div class="path-row">
          <input type="text" id="organizer-source"
            value="/storage/emulated/0/Music/unsorted">
          <button class="btn-browse" onclick="openPicker('organizer-source')" title="Browse">📁</button>
        </div>
      </div>

      <div class="field">
        <label>OUTPUT ROOT</label>
        <div class="path-row">
          <input type="text" id="organizer-output"
            value="/storage/emulated/0/Music">
          <button class="btn-browse" onclick="openPicker('organizer-output')" title="Browse">📁</button>
        </div>
      </div>

      <div class="field">
        <label>CONFLICT MODE</label>
        <select id="organizer-conflict">
          <option value="skip" selected>Skip (don't overwrite)</option>
          <option value="overwrite">Overwrite</option>
          <option value="keep-both">Keep both</option>
        </select>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Dry run</div>
          <div class="toggle-hint">Preview moves without touching files</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="organizer-dryrun">
          <div class="toggle-track"></div>
        </label>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Write inferred tags</div>
          <div class="toggle-hint">Save resolved tags back to files</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="organizer-writetags" checked>
          <div class="toggle-track"></div>
        </label>
      </div>

      <button class="btn-run" id="btn-organizer" onclick="runTool('organizer')">
        <span class="material-icons-round">play_arrow</span>
        Run Organizer
      </button>

    </div>
  </div>

  <!-- ── AMV CONVERTER PANEL ───────────────────────────────────────── -->
  <div class="panel" id="panel-amv">
    <div class="panel-header">
      <span class="material-icons-round" style="color:var(--accent2)">videocam</span>
      <div class="panel-header-title">AMV Converter</div>
    </div>
    <div class="panel-body">

      <div class="field">
        <label>INPUT FOLDER</label>
        <div class="path-row">
          <input type="text" id="amv-input"
            value="/storage/emulated/0/Movies">
          <button class="btn-browse" onclick="openPicker('amv-input')" title="Browse">📁</button>
        </div>
      </div>

      <div class="field">
        <label>OUTPUT FOLDER</label>
        <div class="path-row">
          <input type="text" id="amv-output" value="" placeholder="blank = same folder as each video">
          <button class="btn-browse" onclick="openPicker('amv-output')" title="Browse">📁</button>
        </div>
      </div>

      <div class="field">
        <label>OUTPUT FPS</label>
        <select id="amv-fps">
          <option value="15" selected>15 FPS (smaller files)</option>
          <option value="21">21 FPS (smoother)</option>
        </select>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Recursive scan</div>
          <div class="toggle-hint">Include all subfolders</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="amv-recursive" checked>
          <div class="toggle-track"></div>
        </label>
      </div>

      <div class="toggle-row">
        <div>
          <div class="toggle-label">Delete original after verify</div>
          <div class="toggle-hint">Removes source only after the AMV is confirmed good</div>
        </div>
        <label class="toggle">
          <input type="checkbox" id="amv-delete">
          <div class="toggle-track"></div>
        </label>
      </div>

      <div class="field">
        <label>PRESET</label>
        <div style="display:flex;gap:6px">
          <select id="amv-preset" onchange="amvPresetChange()" style="flex:1"></select>
          <button class="btn-browse" onclick="amvPresetSave()" title="Save preset"><span class="material-icons-round" style="font-size:18px">save</span></button>
          <button class="btn-browse" onclick="amvPresetDelete()" title="Delete preset"><span class="material-icons-round" style="font-size:18px">delete</span></button>
        </div>
      </div>

      <button class="btn-run" id="btn-amv" onclick="runTool('amv')">
        <span class="material-icons-round">play_arrow</span>
        Run AMV Converter
      </button>

    </div>
  </div>

  <!-- ── OUTPUT TERMINAL ───────────────────────────────────────────── -->
  <div class="output-panel" id="output-panel">
    <div class="output-header">
      <div class="status-dot" id="status-dot"></div>
      <span id="output-title">Output</span>
    </div>
    <div class="pwrap" id="pwrap">
      <div class="plabel"><span id="pl-main">Overall</span><span id="pp-main"></span></div>
      <div class="pbar"><div id="pb-main"></div></div>
      <div id="pw-sub" style="display:none">
        <div class="plabel"><span id="pl-sub"></span><span id="pp-sub"></span></div>
        <div class="pbar"><div id="pb-sub"></div></div>
      </div>
    </div>
    <div class="jobctl" id="jobctl">
      <button id="btn-pause" onclick="mfPauseToggle()">⏸ Pause</button>
      <button class="stop" onclick="mfStop()">⏹ Stop</button>
    </div>
    <div class="output-body" id="output-body"></div>
  </div>

  <div class="nav-hint">
    MediaForge — running locally on your device
  </div>

</div><!-- /main -->

<!-- ── Folder Picker Modal ─────────────────────────────────────────────── -->
<div class="picker-overlay" id="picker-overlay" onclick="pickerOverlayClick(event)">
  <div class="picker-sheet">
    <div class="picker-header">
      <span class="material-icons-round" style="color:var(--accent2)">folder_open</span>
      <div class="picker-header-title">Choose Folder</div>
      <button class="picker-close" onclick="closePicker()">✕</button>
    </div>
    <div class="picker-quick" id="picker-quick"></div>
    <div class="picker-breadcrumb" id="picker-breadcrumb"></div>
    <div class="picker-list" id="picker-list">
      <div class="picker-loading">Loading…</div>
    </div>
    <div class="picker-footer">
      <button class="btn-cancel-picker" onclick="closePicker()">Cancel</button>
      <button class="btn-select-folder" onclick="confirmPickerSelection()">
        <span class="material-icons-round" style="font-size:18px">check</span>
        Select This Folder
      </button>
    </div>
  </div>
</div>

<script>
  let currentTool = null;
  let eventSource = null;

  // ── Tool card selection ──────────────────────────────────────────────────
  function selectTool(tool) {
    // Deactivate all cards and hide all panels
    document.querySelectorAll('.tool-card').forEach(c => c.classList.remove('active'));
    document.querySelectorAll('.panel').forEach(p => p.classList.remove('visible'));

    if (currentTool === tool) {
      currentTool = null;
      return;
    }

    currentTool = tool;
    document.getElementById('card-' + tool).classList.add('active');
    document.getElementById('panel-' + tool).classList.add('visible');

    // Scroll panel into view
    setTimeout(() => {
      document.getElementById('panel-' + tool)
        .scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }, 50);
  }

  // ── Collect settings per tool ────────────────────────────────────────────
  const CMP_MAP = {
    MP3C_SOURCE_DIR:'compressor-source', MP3C_TEMP_DIR:'compressor-output',
    MP3C_TARGET_BITRATE:'compressor-bitrate', MP3C_SKIP_KBP:'compressor-skip',
    MP3C_RECURSIVE:'compressor-recursive', MP3C_DELETE_ORIGINAL:'compressor-delete'
  };
  const CMP_API = '/api/settings/mp3_compressor';
  let CMP = {fields:[], presets:{}, last:{}};
  const cmpEsc = t => String(t).replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;');

  function cmpDynamic() {
    const o = {};
    document.querySelectorAll('#compressor-opts-body [data-e]').forEach(i => {
      o[i.dataset.e] = i.type === 'checkbox' ? (i.checked ? '1' : '0') : i.value;
    });
    return o;
  }
  function cmpVals() {
    const o = {};
    Object.entries(CMP_MAP).forEach(([k, id]) => {
      const el = document.getElementById(id);
      if (el) o[k] = el.type === 'checkbox' ? (el.checked ? '1' : '0') : el.value;
    });
    return Object.assign(o, cmpDynamic());
  }
  function cmpApply(v) {
    v = v || {};
    Object.entries(CMP_MAP).forEach(([k, id]) => {
      const el = document.getElementById(id);
      if (el && (k in v)) {
        if (el.type === 'checkbox') el.checked = (String(v[k]) === '1'); else el.value = v[k];
      }
    });
    CMP.fields.filter(x => !(x.env in CMP_MAP)).forEach(x => {
      const el = document.getElementById('cmpopt-' + x.env);
      if (!el) return;
      const val = (x.env in v) ? v[x.env] : x.default;
      if (el.type === 'checkbox') el.checked = (String(val) === '1'); else el.value = (val == null ? '' : val);
    });
  }
  function cmpBuildOpts() {
    const body = document.getElementById('compressor-opts-body');
    const box = document.getElementById('compressor-opts');
    const extra = CMP.fields.filter(x => !(x.env in CMP_MAP));
    body.innerHTML = '';
    box.style.display = extra.length ? '' : 'none';
    extra.forEach(x => {
      const id = 'cmpopt-' + x.env, d = document.createElement('div');
      if (x.type === 'bool') {
        d.className = 'toggle-row';
        d.innerHTML = '<div><div class="toggle-label">' + cmpEsc(x.label) + (x.danger ? ' ⚠' : '') + '</div></div>'
          + '<label class="toggle"><input type="checkbox" id="' + id + '" data-e="' + x.env + '"' + (x.danger ? ' data-d="1"' : '') + '><div class="toggle-track"></div></label>';
      } else {
        d.className = 'field';
        d.innerHTML = '<label>' + cmpEsc(x.label) + '</label>' + (x.type === 'path'
          ? '<div class="path-row"><input type="text" id="' + id + '" data-e="' + x.env + '"><button class="btn-browse" onclick="openPicker(&#39;' + id + '&#39;)">📁</button></div>'
          : '<input type="text" id="' + id + '" data-e="' + x.env + '">');
      }
      body.appendChild(d);
    });
  }
  function cmpFillPresets(sel) {
    const p = document.getElementById('compressor-preset');
    p.innerHTML = '<option value="">Last used</option>'
      + Object.keys(CMP.presets).map(n => '<option>' + cmpEsc(n) + '</option>').join('');
    p.value = sel || '';
  }
  async function cmpLoad() {
    try {
      CMP = await (await fetch(CMP_API)).json();
    } catch (e) { return; }
    cmpBuildOpts();
    cmpFillPresets('');
    cmpApply(CMP.last);
    document.getElementById('compressor-opts-body').addEventListener('change', e => {
      if (e.target.dataset.d && e.target.checked && !confirm('Really enable this?')) e.target.checked = false;
    });
  }
  function cmpPresetChange() {
    const n = document.getElementById('compressor-preset').value;
    cmpApply(n ? CMP.presets[n] : CMP.last);
  }
  async function cmpPresetSave() {
    const n = prompt('Preset name');
    if (!n) return;
    await fetch(CMP_API + '/preset', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({name:n, values:cmpVals()})});
    CMP = await (await fetch(CMP_API)).json();
    cmpFillPresets(n);
  }
  async function cmpPresetDelete() {
    const n = document.getElementById('compressor-preset').value;
    if (!n || !confirm('Delete ' + n + '?')) return;
    await fetch(CMP_API + '/preset/' + encodeURIComponent(n), {method:'DELETE'});
    CMP = await (await fetch(CMP_API)).json();
    cmpFillPresets('');
    cmpApply(CMP.last);
  }
  function cmpSaveLast() {
    fetch(CMP_API + '/last', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(cmpVals())}).catch(() => {});
  }
  window.addEventListener('DOMContentLoaded', cmpLoad);

  function getSettings(tool) {
    const v = id => document.getElementById(id)?.value || '';
    const b = id => document.getElementById(id)?.checked ? '1' : '0';

    const map = {
      scanner: {
        MP3SCAN_DIR:             v('scanner-dir'),
        MP3SCAN_MIN_SIZE:        v('scanner-minsize'),
        MP3SCAN_DUPE_DETECT:     v('scanner-dupes'),
        MP3SCAN_RECURSIVE:       b('scanner-recursive'),
        MP3SCAN_FLAG_MISSING_ID3:b('scanner-id3'),
        MP3SCAN_CSV_REPORT:      b('scanner-csv'),
        MP3SCAN_MOVE_FILES:      b('scanner-move'),
      },
      compressor: {
        MP3C_SOURCE_DIR:     v('compressor-source'),
        MP3C_TEMP_DIR:       v('compressor-output'),
        MP3C_TARGET_BITRATE: v('compressor-bitrate'),
        MP3C_SKIP_KBP:       v('compressor-skip'),
        MP3C_RECURSIVE:      b('compressor-recursive'),
        MP3C_DELETE_ORIGINAL:b('compressor-delete'),
      },
      audiobook: {
        ABSPLIT_INPUT:      v('audiobook-input'),
        ABSPLIT_OUT_ROOT:   v('audiobook-output'),
        ABSPLIT_TARGET_KBPS:v('audiobook-bitrate'), ABSPLIT_CHANNELS:v('audiobook-channels'),
        ABSPLIT_RECURSIVE:        b('audiobook-recursive'),
        ABSPLIT_CHAPTER_PREFIX:   v('audiobook-prefix'),
        ABSPLIT_SHORT_NAME:       v('audiobook-shortname'),
        ABSPLIT_NAME_FORMAT:      v('audiobook-nameformat'),
        ABSPLIT_NAME_SOURCE:      v('audiobook-namesrc'),
        ABSPLIT_NAME_STYLE:       v('audiobook-namestyle'),
        ABSPLIT_SILENCE_THRESH:   v('audiobook-silthresh'),
        ABSPLIT_SILENCE_DURATION: v('audiobook-sildur'),
        ABSPLIT_MIN_CHAPTER_MIN:  v('audiobook-minchap'),
        ABSPLIT_ID3_MODE:         v('audiobook-id3'),
        ABSPLIT_DELETE_ORIGINAL:  b('audiobook-delete'),
        max_chapter:              v('audiobook-maxchap'),
        verbose:                  b('audiobook-verbose'),
        reset_resume:             b('audiobook-reset'),
        dry_run:            b('audiobook-dryrun'),
        interval:           v('audiobook-interval'),
      },
      video: {
        VC_INPUT_DIR:     v('video-input'),
        VC_OUTPUT_SUBDIR: v('video-output'),
        VC_PRESET:        v('video-preset'),
        VC_RECURSIVE:     b('video-recursive'),
      },
      organizer: {
        MO_SOURCE_DIR:  v('organizer-source'),
        MO_OUTPUT_DIR:  v('organizer-output'),
        MO_CONFLICT:    v('organizer-conflict'),
        MO_DRY_RUN:     b('organizer-dryrun'),
        MO_WRITE_TAGS:  b('organizer-writetags'),
        MO_RECURSIVE:   '1',
      },
      amv: {
        AMV_INPUT_DIR: v('amv-input'),
        AMV_FPS:       v('amv-fps'),
        AMV_OUTPUT_DIR: v('amv-output'),
        AMV_RECURSIVE:       b('amv-recursive'),
        AMV_DELETE_ORIGINAL: b('amv-delete'),
      },
    };
    const out = map[tool] || {};
    if (tool === 'compressor') { Object.assign(out, cmpDynamic()); cmpSaveLast(); } if (tool === 'amv') { amvSaveLast(); } if (tool === 'audiobook') { abSaveLast(); }
    return out;
  }

  // ── Run a tool ───────────────────────────────────────────────────────────
  function runTool(tool) {
    const settings = getSettings(tool);
    const btn = document.getElementById('btn-' + tool);
    btn.disabled = true;

    // Show output panel
    const outputPanel = document.getElementById('output-panel');
    const outputBody  = document.getElementById('output-body');
    const statusDot   = document.getElementById('status-dot');
    const outputTitle = document.getElementById('output-title');

    outputPanel.classList.add('visible');
    outputBody.innerHTML = '';
    statusDot.className  = 'status-dot running';
    mfReset(tool);
    outputTitle.textContent = tool.charAt(0).toUpperCase() + tool.slice(1) + ' — Running…';

    outputPanel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });

    // Close any existing stream
    if (eventSource) { eventSource.close(); eventSource = null; }

    // POST settings, then stream output via SSE
    fetch('/run/' + tool, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(settings),
    }).then(r => r.json()).then(data => {
      if (!data.ok) {
        appendLine(outputBody, '✗ ' + (data.error || 'Failed to start'), 'line-error');
        statusDot.className = 'status-dot error'; mfCtl(false);
        btn.disabled = false;
        return;
      }

      // Stream output
      eventSource = new EventSource('/stream');
      eventSource.onmessage = e => {
        const msg = e.data;
        if (msg === '__DONE__') {
          eventSource.close();
          statusDot.className = 'status-dot done'; mfDone();
          outputTitle.textContent = tool.charAt(0).toUpperCase() + tool.slice(1) + ' — Complete';
          btn.disabled = false;
        } else if (msg === '__ERROR__') {
          eventSource.close();
          statusDot.className = 'status-dot error'; mfCtl(false);
          outputTitle.textContent = tool.charAt(0).toUpperCase() + tool.slice(1) + ' — Error';
          btn.disabled = false;
        } else {
          if (mfProgress(msg)) return;
          const cls = msg.startsWith('✓') || msg.includes('Done') ? 'line-ok'
                    : msg.startsWith('✗') || msg.includes('Error') || msg.includes('FAIL') ? 'line-error'
                    : msg.startsWith('⚠') || msg.includes('SKIP') ? 'line-warn'
                    : msg.startsWith('  ') ? ''
                    : 'line-info';
          appendLine(outputBody, msg, cls);
        }
      };
      eventSource.onerror = () => {
        eventSource.close();
        statusDot.className = 'status-dot error'; mfCtl(false);
        btn.disabled = false;
      };
    }).catch(err => {
      appendLine(outputBody, '✗ Network error: ' + err, 'line-error');
      statusDot.className = 'status-dot error'; mfCtl(false);
      btn.disabled = false;
    });
  }

  function appendLine(container, text, cls) {
    const div = document.createElement('div');
    if (cls) div.className = cls;
    div.textContent = text;
    container.appendChild(div);
    container.scrollTop = container.scrollHeight;
  }

  // ══════════════════════════════════════════════════════════════════════
  //  FOLDER / FILE PICKER
  // ══════════════════════════════════════════════════════════════════════

  let _pickerTargetId    = null;
  let _pickerCurrentPath = null;
  let _pickerMode        = 'folders';   // 'folders' | 'files' | 'both'
  let _pickerExts        = '';          // comma-separated e.g. '.mp3,.m4b'

  // FILE extension → friendly icon
  const EXT_ICON = {
    '.mp3':'audio_file', '.m4b':'audio_file', '.flac':'audio_file',
    '.ogg':'audio_file', '.opus':'audio_file', '.aac':'audio_file',
    '.wma':'audio_file', '.wav':'audio_file', '.m4a':'audio_file',
    '.mp4':'movie',      '.mkv':'movie',       '.avi':'movie',
    '.mov':'movie',      '.wmv':'movie',       '.flv':'movie',
  };

  function openPicker(inputId, mode, exts) {
    _pickerTargetId = inputId;
    _pickerMode     = mode  || 'folders';
    _pickerExts     = exts  || '';

    const currentVal = document.getElementById(inputId)?.value?.trim();

    // If current value is a file path, start in its parent directory
    let startPath;
    if (currentVal && currentVal.startsWith('/')) {
      const lastSlash = currentVal.lastIndexOf('/');
      startPath = lastSlash > 0 ? currentVal.substring(0, lastSlash) : '/';
    } else {
      startPath = '/storage/emulated/0';
    }

    // Update modal title to reflect mode
    const modeLabel = _pickerMode === 'files'   ? 'Choose File'
                    : _pickerMode === 'both'    ? 'Choose File or Folder'
                    :                             'Choose Folder';
    document.querySelector('.picker-header-title').textContent = modeLabel;

    // Show/hide "Select This Folder" based on mode
    const selectBtn = document.querySelector('.btn-select-folder');
    if (_pickerMode === 'files') {
      selectBtn.style.display = 'none';
    } else {
      selectBtn.style.display = '';
      selectBtn.innerHTML = `<span class="material-icons-round" style="font-size:18px">check</span> Select This Folder`;
    }

    document.getElementById('picker-overlay').classList.add('open');
    document.body.style.overflow = 'hidden';
    pickerLoadQuick();
    pickerNavigate(startPath);
  }

  async function pickerLoadQuick() {
    const bar = document.getElementById('picker-quick');
    if (!bar) return;
    let roots = [{name: 'Internal', path: '/storage/emulated/0'}];
    try {
      const r = await fetch('/browse?path=' + encodeURIComponent('/storage'));
      const d = await r.json();
      if (d.ok) roots = d.entries;
    } catch (e) {}
    bar.innerHTML = '';
    roots.forEach(en => {
      const b = document.createElement('button');
      b.type = 'button';
      const icon = en.name === 'Internal' ? 'smartphone' : 'sd_card';
      b.innerHTML = '<span class="material-icons-round" style="font-size:18px">'
                  + icon + '</span> ' + en.name;
      b.onclick = () => pickerNavigate(en.path);
      bar.appendChild(b);
    });
  }

  function closePicker() {
    document.getElementById('picker-overlay').classList.remove('open');
    document.body.style.overflow = '';
    _pickerTargetId    = null;
    _pickerCurrentPath = null;
  }

  function pickerOverlayClick(e) {
    if (e.target === document.getElementById('picker-overlay')) closePicker();
  }

  function confirmPickerSelection() {
    if (_pickerTargetId && _pickerCurrentPath) {
      document.getElementById(_pickerTargetId).value = _pickerCurrentPath;
    }
    closePicker();
  }

  function pickerNavigate(path) {
    _pickerCurrentPath = path;
    const list  = document.getElementById('picker-list');
    const crumb = document.getElementById('picker-breadcrumb');
    list.innerHTML  = '<div class="picker-loading">Loading…</div>';
    crumb.innerHTML = '';

    const url = '/browse?path=' + encodeURIComponent(path)
              + '&mode=' + encodeURIComponent(_pickerMode)
              + (_pickerExts ? '&exts=' + encodeURIComponent(_pickerExts) : '');

    fetch(url)
      .then(r => r.json())
      .then(data => {
        if (!data.ok) {
          list.innerHTML = `<div class="picker-empty">Could not open folder:<br>${data.error}</div>`;
          return;
        }

        _pickerCurrentPath = data.path;

        // Render breadcrumb
        crumb.innerHTML = '';
        data.breadcrumb.forEach((part, i) => {
          if (i > 0) {
            const sep = document.createElement('span');
            sep.className = 'sep';
            sep.textContent = '/';
            crumb.appendChild(sep);
          }
          const btn = document.createElement('button');
          btn.className = 'crumb';
          btn.textContent = part.name || '/';
          btn.onclick = () => pickerNavigate(part.path);
          crumb.appendChild(btn);
        });

        // Render list
        if (data.entries.length === 0) {
          const msg = _pickerMode === 'files'
            ? 'No matching files here.'
            : 'No subfolders here.';
          list.innerHTML = `<div class="picker-empty">${msg}<br>`
            + (_pickerMode !== 'files' ? 'Tap "Select This Folder" to choose the current location.' : '')
            + '</div>';
          return;
        }

        list.innerHTML = '';
        data.entries.forEach(entry => {
          const btn = document.createElement('button');
          btn.className = 'picker-item' + (entry.type === 'file' ? ' picker-item-file' : '');

          if (entry.type === 'folder') {
            btn.innerHTML = `
              <span class="material-icons-round picker-item-icon">folder</span>
              <span>${entry.name}</span>
            `;
            btn.onclick = () => pickerNavigate(entry.path);
          } else {
            const icon = EXT_ICON[entry.ext] || 'insert_drive_file';
            btn.innerHTML = `
              <span class="material-icons-round picker-item-icon" style="color:var(--green)">${icon}</span>
              <span class="picker-item-name">${entry.name}</span>
              <span class="picker-item-ext">${entry.ext.replace('.','').toUpperCase()}</span>
            `;
            // Tapping a file selects it immediately
            btn.onclick = () => {
              if (_pickerTargetId) {
                document.getElementById(_pickerTargetId).value = entry.path;
              }
              closePicker();
            };
          }

          list.appendChild(btn);
        });
      })
      .catch(err => {
        list.innerHTML = `<div class="picker-empty">Network error: ${err}</div>`;
      });
  }

  // ===== FILE QUEUE + FILE LISTING (patch_queue.py) =====
  const _MF_SUPPORTED = '.mp3,.m4b,.flac,.ogg,.opus,.aac,.wma,.wav,.m4a,.mp4,.mkv,.avi,.mov,.wmv,.flv,.jpg,.jpeg,.png,.bmp,.gif,.webp';
  const _MF_IMG = ['.jpg', '.jpeg', '.png', '.bmp', '.gif', '.webp'];
  const _qBtn = 'padding:4px 10px;border-radius:8px;border:1px solid rgba(139,92,246,0.5);background:transparent;color:inherit;font-size:12px;cursor:pointer';
  let _qMode = false;
  let _qSel = new Map();
  let _qFiles = [];
  let _qLastDir = ''; let _amvQueue = []; let _qWhich = 'cmp'; function _qCur() { return _qWhich === 'amv' ? _amvQueue : (_qWhich === 'ab' ? _abQueue : _cmpQueue); }
  let _cmpQueue = [];
  window._cmpQueueRun = false;

  function _qDir(p)  { const i = p.lastIndexOf('/'); return i > 0 ? p.substring(0, i) : '/'; }
  function _qBase(p) { return p.substring(p.lastIndexOf('/') + 1); }
  function _qEsc(s)  { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }

  function _cmpSave() { try { localStorage.setItem('mf_cmp_queue', JSON.stringify(_cmpQueue)); } catch (e) {} }
  function _cmpLoad() {
    try {
      const v = JSON.parse(localStorage.getItem('mf_cmp_queue') || '[]');
      if (Array.isArray(v)) _cmpQueue = v.filter(x => typeof x === 'string');
    } catch (e) {}
  }

  function cmpRenderQueue() {
    const box = document.getElementById('cmp-queue-panel');
    if (!box) return;
    box.style.display = _cmpQueue.length ? '' : 'none';
    let h = '<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">'
          + '<b style="flex:1">File queue (' + _cmpQueue.length + ')</b>'
          + '<button type="button" style="' + _qBtn + '" onclick="cmpClearResume()">Reset resume</button>'
          + '<button type="button" style="' + _qBtn + '" onclick="cmpClearQueue()">Clear</button></div>';
    h += '<div style="max-height:180px;overflow-y:auto">';
    _cmpQueue.forEach((p, i) => {
      h += '<div style="display:flex;align-items:center;gap:6px;padding:4px 0;border-top:1px solid rgba(255,255,255,0.08)">'
         + '<div style="flex:1;min-width:0">'
         + '<div style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:13px">' + _qEsc(_qBase(p)) + '</div>'
         + '<div style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:11px;opacity:.6">' + _qEsc(_qDir(p)) + '</div></div>'
         + '<button type="button" style="' + _qBtn + '" onclick="cmpRemove(' + i + ')">✕</button></div>';
    });
    h += '</div>';
    h += '<button type="button" style="width:100%;margin-top:8px;padding:10px;border-radius:10px;border:0;background:var(--accent2);color:#fff;font-weight:600" onclick="cmpRunQueue(this)">▶ Run queue (' + _cmpQueue.length + ')</button>';
    box.innerHTML = h;
  }

  function cmpRemove(i) { _cmpQueue.splice(i, 1); _cmpSave(); cmpRenderQueue(); }
  function cmpClearQueue() {
    if (!confirm('Clear the whole queue?')) return;
    _cmpQueue = []; _cmpSave(); cmpRenderQueue();
  }
  function cmpClearResume() {
    if (!confirm('Clear the compressor resume history? (A .bak copy is kept.)')) return;
    fetch('/clear_resume/compressor', { method: 'POST' })
      .then(r => r.json())
      .then(d => alert(d.ok ? 'Resume history cleared.' : (d.error || 'Failed')))
      .catch(e => alert('Failed: ' + e));
  }

  function cmpRunQueue(btn) {
    if (!_cmpQueue.length) return;
    const src = document.getElementById('compressor-source');
    if (src && !src.value.trim()) src.value = _qDir(_cmpQueue[0]);
    window._cmpQueueRun = true;
    setTimeout(function () { window._cmpQueueRun = false; }, 3000);
    runTool('compressor');
  }

  // Inject the queue into the compressor run request
  const _mfFetch = window.fetch.bind(window);
  window.fetch = function (url, opts) {
    try {
      if (window._cmpQueueRun && typeof url === 'string' && url.indexOf('/run/compressor') === 0 && opts && opts.body) {
        const b = JSON.parse(opts.body);
        b.queue_files = _cmpQueue.slice();
        opts = Object.assign({}, opts, { body: JSON.stringify(b) });
        window._cmpQueueRun = false;
      }
    } catch (e) {}
    return _mfFetch(url, opts);
  };

  // ---- picker: queue UI helpers ----
  function _qEnsureUi() {
    if (document.getElementById('picker-qbar')) return;
    const list = document.getElementById('picker-list');
    const bar = document.createElement('div');
    bar.id = 'picker-qbar';
    bar.style.cssText = 'display:none;align-items:center;gap:8px;padding:6px 12px';
    bar.innerHTML = '<button type="button" style="' + _qBtn + '" onclick="_qToggleAll()">Select all here</button>'
                  + '<span id="picker-qcount" style="flex:1;font-size:13px;opacity:.8"></span>';
    list.parentNode.insertBefore(bar, list);
    const add = document.createElement('button');
    add.id = 'picker-qadd';
    add.type = 'button';
    add.className = 'btn-select-folder';
    add.style.display = 'none';
    add.onclick = _qCommit;
    document.querySelector('.picker-footer').appendChild(add);
  }

  function _qUiSync() {
    _qEnsureUi();
    const bar = document.getElementById('picker-qbar');
    const add = document.getElementById('picker-qadd');
    const sel = document.querySelector('.btn-select-folder:not(#picker-qadd)');
    bar.style.display = _qMode ? 'flex' : 'none';
    add.style.display = _qMode ? '' : 'none';
    if (sel && _qMode) sel.style.display = 'none';
    const n = _qSel.size;
    document.getElementById('picker-qcount').textContent = n + ' selected';
    add.innerHTML = '<span class="material-icons-round" style="font-size:18px">playlist_add</span> Add ' + n + ' to queue';
    add.disabled = (n === 0);
    add.style.opacity = n ? '' : '0.5';
  }

  function _qRefreshRows() {
    document.querySelectorAll('#picker-list [data-qpath]').forEach(b => {
      const p = b.dataset.qpath;
      if (_qCur().indexOf(p) >= 0) return;
      const on = _qSel.has(p);
      b.querySelector('.q-ck').textContent = on ? 'check_box' : 'check_box_outline_blank';
      b.style.background = on ? 'rgba(139,92,246,0.22)' : '';
    });
    _qUiSync();
  }

  function _qToggleAll() {
    const avail = _qFiles.filter(f => _qCur().indexOf(f.path) < 0);
    const allOn = avail.length > 0 && avail.every(f => _qSel.has(f.path));
    avail.forEach(f => { if (allOn) _qSel.delete(f.path); else _qSel.set(f.path, f.name); });
    _qRefreshRows();
  }

  function _qCommit() {
    const _q = _qCur(); _qSel.forEach((name, p) => { if (_q.indexOf(p) < 0) _q.push(p); }); if (_qWhich === 'ab') { _abSave(); abRenderQueue(); closePicker(); return; } if (_qWhich === 'amv') { _amvSave(); amvRenderQueue(); closePicker(); return; }
    _cmpSave();
    cmpRenderQueue();
    closePicker();
  }

  function openQueuePicker() {
    _qMode = true;
    _qSel = new Map();
    _qWhich = 'cmp'; openPicker('compressor-source', 'both', '.mp3');
    document.querySelector('.picker-header-title').textContent = 'Add MP3s to queue';
    _qUiSync();
    const sv = (document.getElementById('compressor-source') || {}).value || '';
    const start = _qLastDir || sv.trim();
    if (start && start.charAt(0) === '/') pickerNavigate(start);
  }

  // ---- picker: overrides (later declarations replace the originals) ----
  function closePicker() {
    document.getElementById('picker-overlay').classList.remove('open');
    document.body.style.overflow = '';
    _pickerTargetId    = null;
    _pickerCurrentPath = null;
    _qMode = false;
    _qSel = new Map();
    _qUiSync();
  }

  function pickerNavigate(path) {
    _pickerCurrentPath = path;
    const list  = document.getElementById('picker-list');
    const crumb = document.getElementById('picker-breadcrumb');
    list.innerHTML  = '<div class="picker-loading">Loading…</div>';
    crumb.innerHTML = '';

    const asFolders = (_pickerMode === 'folders');
    const srvMode   = asFolders ? 'both' : _pickerMode;
    const srvExts   = asFolders ? _MF_SUPPORTED : _pickerExts;
    const url = '/browse?path=' + encodeURIComponent(path)
              + '&mode=' + encodeURIComponent(srvMode)
              + (srvExts ? '&exts=' + encodeURIComponent(srvExts) : '');

    fetch(url)
      .then(r => r.json())
      .then(data => {
        if (!data.ok) {
          list.innerHTML = '<div class="picker-empty">Could not open folder:<br>' + _qEsc(data.error) + '</div>';
          return;
        }
        _pickerCurrentPath = data.path;
        if (_qMode) _qLastDir = data.path;

        crumb.innerHTML = '';
        data.breadcrumb.forEach((part, i) => {
          if (i > 0) {
            const sep = document.createElement('span');
            sep.className = 'sep';
            sep.textContent = '/';
            crumb.appendChild(sep);
          }
          const cb = document.createElement('button');
          cb.className = 'crumb';
          cb.textContent = part.name || '/';
          cb.onclick = () => pickerNavigate(part.path);
          crumb.appendChild(cb);
        });

        const folders = data.entries.filter(e => e.type === 'folder');
        const files   = data.entries.filter(e => e.type === 'file');
        _qFiles = files;

        if (data.entries.length === 0) {
          list.innerHTML = '<div class="picker-empty">Nothing here.'
            + ((_pickerMode !== 'files' && !_qMode) ? '<br>Tap "Select This Folder" to choose the current location.' : '')
            + '</div>';
          _qUiSync();
          return;
        }

        list.innerHTML = '';
        folders.forEach(entry => {
          const btn = document.createElement('button');
          btn.className = 'picker-item';
          btn.innerHTML = '<span class="material-icons-round picker-item-icon">folder</span><span>' + _qEsc(entry.name) + '</span>';
          btn.onclick = () => pickerNavigate(entry.path);
          list.appendChild(btn);
        });

        if (asFolders && files.length) {
          const note = document.createElement('div');
          note.style.cssText = 'font-size:11px;opacity:.6;padding:8px 14px 2px';
          note.textContent = 'Files in this folder (' + files.length + ')';
          list.appendChild(note);
        }

        const shown = asFolders ? files.slice(0, 300) : files;
        shown.forEach(entry => {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'picker-item picker-item-file';
          const icon = _MF_IMG.indexOf(entry.ext) >= 0 ? 'image' : (EXT_ICON[entry.ext] || 'insert_drive_file');
          const ext  = entry.ext.replace('.', '').toUpperCase();

          if (_qMode) {
            const queued = _qCur().indexOf(entry.path) >= 0;
            btn.dataset.qpath = entry.path;
            btn.innerHTML = '<span class="material-icons-round picker-item-icon q-ck" style="color:var(--green)">'
                          + (queued ? 'check_box' : 'check_box_outline_blank') + '</span>'
                          + '<span class="picker-item-name">' + _qEsc(entry.name) + '</span>'
                          + '<span class="picker-item-ext">' + (queued ? 'QUEUED' : ext) + '</span>';
            if (queued) {
              btn.style.opacity = '0.5';
            } else {
              btn.onclick = () => {
                if (_qSel.has(entry.path)) _qSel.delete(entry.path);
                else _qSel.set(entry.path, entry.name);
                _qRefreshRows();
              };
            }
          } else {
            btn.innerHTML = '<span class="material-icons-round picker-item-icon" style="color:var(--green)">' + icon + '</span>'
                          + '<span class="picker-item-name">' + _qEsc(entry.name) + '</span>'
                          + '<span class="picker-item-ext">' + ext + '</span>';
            if (asFolders) {
              btn.style.opacity = '0.55';
              btn.style.pointerEvents = 'none';
            } else {
              btn.onclick = () => {
                if (_pickerTargetId) document.getElementById(_pickerTargetId).value = entry.path;
                closePicker();
              };
            }
          }
          list.appendChild(btn);
        });

        if (asFolders && files.length > 300) {
          const more = document.createElement('div');
          more.style.cssText = 'font-size:11px;opacity:.6;padding:4px 14px';
          more.textContent = '+ ' + (files.length - 300) + ' more files not shown';
          list.appendChild(more);
        }
        if (_qMode) _qRefreshRows(); else _qUiSync();
      })
      .catch(err => {
        list.innerHTML = '<div class="picker-empty">Network error: ' + _qEsc(err) + '</div>';
      });
  }

  function _cmpInit() {
    _cmpLoad();
    if (_cmpQueue.length) _qLastDir = _qDir(_cmpQueue[_cmpQueue.length - 1]);
    const src = document.getElementById('compressor-source');
    if (src && !document.getElementById('cmp-queue-panel')) {
      const row = src.closest('.path-row') || src.parentElement;
      const box = document.createElement('div');
      box.id = 'cmp-queue-panel';
      box.style.cssText = 'display:none;margin:8px 0;padding:10px;border:1px solid rgba(139,92,246,0.35);border-radius:10px;background:rgba(139,92,246,0.08)';
      row.insertAdjacentElement('afterend', box);
    }
    cmpRenderQueue();
  }
  try { _cmpInit(); } catch (e) { console.error('queue init', e); }

  // ---- AMV queue (mirrors the compressor queue) ----
  const AMV_EXTS = '.mp4,.mkv,.avi,.mov,.wmv,.flv,.webm,.m4v,.3gp,.mpg,.mpeg,.ts,.mts';
  window._amvQueueRun = false;
  function _amvSave() { try { localStorage.setItem('mf_amv_queue', JSON.stringify(_amvQueue)); } catch (e) {} }
  function _amvLoad() {
    try {
      const v = JSON.parse(localStorage.getItem('mf_amv_queue') || '[]');
      if (Array.isArray(v)) _amvQueue = v.filter(x => typeof x === 'string');
    } catch (e) {}
  }
  function amvRenderQueue() {
    const box = document.getElementById('amv-queue-panel');
    if (!box) return;
    box.style.display = _amvQueue.length ? '' : 'none';
    let h = '<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">'
          + '<b style="flex:1">Video queue (' + _amvQueue.length + ')</b>'
          + '<button type="button" style="' + _qBtn + '" onclick="amvClearQueue()">Clear</button></div>';
    h += '<div style="max-height:180px;overflow-y:auto">';
    _amvQueue.forEach((p, i) => {
      h += '<div style="display:flex;align-items:center;gap:6px;padding:4px 0;border-top:1px solid rgba(255,255,255,0.08)">'
         + '<div style="flex:1;min-width:0">'
         + '<div style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:13px">' + _qEsc(_qBase(p)) + '</div>'
         + '<div style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:11px;opacity:.6">' + _qEsc(_qDir(p)) + '</div></div>'
         + '<button type="button" style="' + _qBtn + '" onclick="amvRemove(' + i + ')">x</button></div>';
    });
    h += '</div>';
    h += '<button type="button" style="width:100%;margin-top:8px;padding:10px;border-radius:10px;border:0;background:var(--accent2);color:#fff;font-weight:600" onclick="amvRunQueue()">Run queue (' + _amvQueue.length + ')</button>';
    box.innerHTML = h;
  }
  function amvRemove(i) { _amvQueue.splice(i, 1); _amvSave(); amvRenderQueue(); }
  function amvClearQueue() {
    if (!confirm('Clear the whole AMV queue?')) return;
    _amvQueue = []; _amvSave(); amvRenderQueue();
  }
  function amvRunQueue() {
    if (!_amvQueue.length) return;
    window._amvQueueRun = true;
    setTimeout(function () { window._amvQueueRun = false; }, 3000);
    runTool('amv');
  }
  function openAmvQueuePicker() {
    _qWhich = 'amv';
    _qMode = true;
    _qSel = new Map();
    openPicker('amv-input', 'both', AMV_EXTS);
    document.querySelector('.picker-header-title').textContent = 'Add videos to queue';
    _qUiSync();
    const sv = (document.getElementById('amv-input') || {}).value || '';
    const last = _amvQueue.length ? _qDir(_amvQueue[_amvQueue.length - 1]) : '';
    const start = last || sv.trim();
    if (start && start.charAt(0) === '/') pickerNavigate(start);
  }
  const _mfFetchAmv = window.fetch.bind(window);
  window.fetch = function (url, opts) {
    try {
      if (window._amvQueueRun && typeof url === 'string' && url.indexOf('/run/amv') === 0 && opts && opts.body) {
        const b = JSON.parse(opts.body);
        b.queue_files = _amvQueue.slice();
        opts = Object.assign({}, opts, { body: JSON.stringify(b) });
        window._amvQueueRun = false;
      }
    } catch (e) {}
    return _mfFetchAmv(url, opts);
  };
  function _amvInit() {
    _amvLoad();
    const src = document.getElementById('amv-input');
    if (src && !document.getElementById('amv-queue-panel')) {
      const row = src.closest('.path-row') || src.parentElement;
      const add = document.createElement('button');
      add.type = 'button';
      add.className = 'btn-browse';
      add.title = 'Add files to queue';
      add.innerHTML = '<span class="material-icons-round" style="font-size:18px">video_library</span>';
      add.onclick = openAmvQueuePicker;
      row.appendChild(add);
      const box = document.createElement('div');
      box.id = 'amv-queue-panel';
      box.style.cssText = 'display:none;margin:8px 0;padding:10px;border:1px solid rgba(139,92,246,0.35);border-radius:10px;background:rgba(139,92,246,0.08)';
      row.insertAdjacentElement('afterend', box);
    }
    amvRenderQueue();
  }
  try { _amvInit(); } catch (e) { console.error('amv queue init', e); }

  // ---- AMV presets (same backend as the compressor) ----
  const AMV_API = '/api/settings/amv_convert';
  const AMV_MAP = {AMV_INPUT_DIR:'amv-input', AMV_OUTPUT_DIR:'amv-output', AMV_FPS:'amv-fps', AMV_RECURSIVE:'amv-recursive', AMV_DELETE_ORIGINAL:'amv-delete'};
  let AMVP = {presets:{}, last:{}};
  function amvVals() {
    const o = {};
    Object.entries(AMV_MAP).forEach(([k, id]) => { const e = document.getElementById(id); if (e) o[k] = e.type === 'checkbox' ? (e.checked ? '1' : '0') : e.value; });
    return o;
  }
  function amvApply(v) {
    if (!v) return;
    Object.entries(AMV_MAP).forEach(([k, id]) => {
      const e = document.getElementById(id);
      if (e && v[k] !== undefined) { if (e.type === 'checkbox') e.checked = (String(v[k]) === '1' || v[k] === true); else e.value = v[k]; }
    });
  }
  function amvFillPresets(sel) {
    const s = document.getElementById('amv-preset');
    if (!s) return;
    s.innerHTML = '<option value="">(last used)</option>'
      + Object.keys(AMVP.presets).map(n => '<option>' + _qEsc(n) + '</option>').join('');
    s.value = sel || '';
  }
  async function amvRefresh() {
    try {
      const d = await (await fetch(AMV_API)).json();
      AMVP = {presets: d.presets || {}, last: d.last || {}};
    } catch (e) {}
  }
  async function amvPresetsInit() {
    await amvRefresh();
    amvFillPresets('');
    amvApply(AMVP.last);
  }
  function amvPresetChange() {
    const n = document.getElementById('amv-preset').value;
    amvApply(n ? AMVP.presets[n] : AMVP.last);
  }
  async function amvPresetSave() {
    const n = (prompt('Preset name?') || '').trim();
    if (!n) return;
    await fetch(AMV_API + '/preset', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({name:n, values:amvVals()})});
    await amvRefresh();
    amvFillPresets(n);
  }
  async function amvPresetDelete() {
    const n = document.getElementById('amv-preset').value;
    if (!n) return;
    if (!confirm('Delete preset ' + n + '?')) return;
    try {
      const r = await fetch(AMV_API + '/preset/' + encodeURIComponent(n), {method:'DELETE'});
      if (!r.ok) alert('Delete failed (server error ' + r.status + ')');
    } catch (e) { alert('Delete failed: ' + e); }
    await amvRefresh();
    amvFillPresets('');
    amvApply(AMVP.last);
  }
  function amvSaveLast() {
    fetch(AMV_API + '/last', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(amvVals())}).catch(() => {});
  }
  try { amvPresetsInit(); } catch (e) { console.error('amv presets init', e); }



  // ===== PROGRESS BARS + JOB CONTROLS =====
  let _mfT0 = 0, _mfSeen = false, _mfTop = false, _mfTitle = '';
  let _mfPaused = false, _mfPauseAt = 0, _mfPausedMs = 0;
  const _$ = id => document.getElementById(id);
  function _mfFmt(sec) {
    sec = Math.max(0, Math.round(sec));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), r = sec % 60;
    return h ? h + 'h ' + m + 'm' : (m ? m + 'm ' + r + 's' : r + 's');
  }
  function mfSet(k, pct, label) {
    pct = Math.max(0, Math.min(100, pct));
    if (k === 'sub') _$('pw-sub').style.display = '';
    _$('pb-' + k).style.width = pct.toFixed(1) + '%';
    _$('pl-' + k).textContent = label || '';
    let t = pct.toFixed(0) + '%';
    if (k === 'main' && pct >= 1 && pct < 100) {
      const el = (Date.now() - _mfT0 - _mfPausedMs) / 1000;
      t += ' · ETA ' + _mfFmt(el * (100 - pct) / pct);
    }
    _$('pp-' + k).textContent = t;
  }
  function mfCtl(show) {
    _$('jobctl').style.display = show ? 'flex' : 'none';
    _mfPaused = false;
    _$('btn-pause').textContent = '⏸ Pause';
  }
  function mfReset(tool) {
    _mfT0 = Date.now(); _mfPausedMs = 0;
    _mfSeen = (tool === 'audiobook'); _mfTop = false;
    _mfTitle = tool.charAt(0).toUpperCase() + tool.slice(1);
    ['main', 'sub'].forEach(k => { _$('pb-' + k).style.width = '0%'; _$('pl-' + k).textContent = ''; _$('pp-' + k).textContent = ''; });
    _$('pl-main').textContent = 'Overall';
    _$('pw-sub').style.display = 'none';
    _$('pwrap').style.display = 'block';
    mfCtl(true);
  }
  function mfDone() {
    mfSet('main', 100, 'Finished');
    if (_$('pw-sub').style.display !== 'none') mfSet('sub', 100, '');
    mfCtl(false);
  }
  function mfProgress(msg) {
    if (msg.startsWith('##P ')) {
      const m = msg.match(/^##P (\\w+) ([\\d.]+) ?(.*)$/);
      if (m) { _mfSeen = true; mfSet(m[1], parseFloat(m[2]), m[3]); }
      return true;
    }
    if (!_mfSeen) {
      const g = msg.match(/^(\\s*)\\[(\\d+)\\/(\\d+)\\]/);
      if (g) {
        if (g[1] === '') _mfTop = true; else if (_mfTop) return false;
        mfSet('main', (parseInt(g[2]) - 1) / parseInt(g[3]) * 100, 'File ' + g[2] + ' of ' + g[3]);
      }
    }
    return false;
  }
  async function mfPauseToggle() {
    const a = _mfPaused ? 'resume' : 'pause';
    const r = await (await fetch('/job/' + a, {method: 'POST'})).json();
    if (!r.ok) { alert(r.error || 'Failed'); return; }
    if (a === 'pause') { _mfPaused = true; _mfPauseAt = Date.now(); }
    else { _mfPaused = false; _mfPausedMs += Date.now() - _mfPauseAt; }
    _$('btn-pause').textContent = _mfPaused ? '▶ Resume' : '⏸ Pause';
    _$('status-dot').className = _mfPaused ? 'status-dot' : 'status-dot running';
    _$('output-title').textContent = _mfTitle + (_mfPaused ? ' — Paused' : ' — Running…');
  }
  async function mfStop() {
    if (!confirm('Stop the job? Finished work is kept. Run again to resume.')) return;
    await fetch('/job/stop', {method: 'POST'});
  }

  // ===== AUDIOBOOK QUEUE + PRESETS =====
  const AB_EXTS = '.m4b,.mp3,.flac,.ogg,.opus,.aac,.wma,.wav,.m4a,.mp4';
  let _abQueue = [];
  window._abQueueRun = false;
  function _abSave() { try { localStorage.setItem('mf_ab_queue', JSON.stringify(_abQueue)); } catch (e) {} }
  function _abLoad() {
    try {
      const v = JSON.parse(localStorage.getItem('mf_ab_queue') || '[]');
      if (Array.isArray(v)) _abQueue = v.filter(x => typeof x === 'string');
    } catch (e) {}
  }
  function abRenderQueue() {
    const box = _$('ab-queue-panel');
    if (!box) return;
    box.style.display = _abQueue.length ? '' : 'none';
    let h = '<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">'
          + '<b style="flex:1">Book queue (' + _abQueue.length + ')</b>'
          + '<button type="button" style="' + _qBtn + '" onclick="abClearQueue()">Clear</button></div>';
    h += '<div style="max-height:180px;overflow-y:auto">';
    _abQueue.forEach((p, i) => {
      h += '<div style="display:flex;align-items:center;gap:6px;padding:4px 0;border-top:1px solid rgba(255,255,255,0.08)">'
         + '<div style="flex:1;min-width:0">'
         + '<div style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:13px">' + _qEsc(_qBase(p)) + '</div>'
         + '<div style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:11px;opacity:.6">' + _qEsc(_qDir(p)) + '</div></div>'
         + '<button type="button" style="' + _qBtn + '" onclick="abRemove(' + i + ')">x</button></div>';
    });
    h += '</div>';
    h += '<button type="button" style="width:100%;margin-top:8px;padding:10px;border-radius:10px;border:0;background:var(--accent2);color:#fff;font-weight:600" onclick="abRunQueue()">Run queue (' + _abQueue.length + ')</button>';
    box.innerHTML = h;
  }
  function abRemove(i) { _abQueue.splice(i, 1); _abSave(); abRenderQueue(); }
  function abClearQueue() {
    if (!confirm('Clear the whole book queue?')) return;
    _abQueue = []; _abSave(); abRenderQueue();
  }
  function abRunQueue() {
    if (!_abQueue.length) return;
    window._abQueueRun = true;
    setTimeout(function () { window._abQueueRun = false; }, 3000);
    runTool('audiobook');
  }
  function openAbQueuePicker() {
    _qWhich = 'ab';
    _qMode = true;
    _qSel = new Map();
    openPicker('audiobook-input', 'both', AB_EXTS);
    document.querySelector('.picker-header-title').textContent = 'Add books to queue';
    _qUiSync();
    const sv = (_$('audiobook-input') || {}).value || '';
    const last = _abQueue.length ? _qDir(_abQueue[_abQueue.length - 1]) : '';
    const start = last || sv.trim();
    if (start && start.charAt(0) === '/') pickerNavigate(start);
  }
  const _mfFetchAb = window.fetch.bind(window);
  window.fetch = function (url, opts) {
    try {
      if (window._abQueueRun && typeof url === 'string' && url.indexOf('/run/audiobook') === 0 && opts && opts.body) {
        const b = JSON.parse(opts.body);
        b.queue_files = _abQueue.slice();
        opts = Object.assign({}, opts, { body: JSON.stringify(b) });
        window._abQueueRun = false;
      }
    } catch (e) {}
    return _mfFetchAb(url, opts);
  };
  function _abInit() {
    _abLoad();
    const src = _$('audiobook-input');
    if (src && !_$('ab-queue-panel')) {
      const row = src.closest('.path-row') || src.parentElement;
      const add = document.createElement('button');
      add.type = 'button';
      add.className = 'btn-browse';
      add.title = 'Add books to queue';
      add.innerHTML = '<span class="material-icons-round" style="font-size:18px">video_library</span>';
      add.onclick = openAbQueuePicker;
      row.appendChild(add);
      const box = document.createElement('div');
      box.id = 'ab-queue-panel';
      box.style.cssText = 'display:none;margin:8px 0;padding:10px;border:1px solid rgba(139,92,246,0.35);border-radius:10px;background:rgba(139,92,246,0.08)';
      row.insertAdjacentElement('afterend', box);
    }
    abRenderQueue();
  }
  try { _abInit(); } catch (e) { console.error('ab queue init', e); }

  const AB_API = '/api/settings/audiobook_split';
  const AB_MAP = {
    ABSPLIT_INPUT: 'audiobook-input', ABSPLIT_OUT_ROOT: 'audiobook-output',
    ABSPLIT_TARGET_KBPS: 'audiobook-bitrate', ABSPLIT_CHANNELS: 'audiobook-channels', interval: 'audiobook-interval',
    ABSPLIT_CHAPTER_PREFIX: 'audiobook-prefix', ABSPLIT_SHORT_NAME: 'audiobook-shortname', ABSPLIT_NAME_FORMAT: 'audiobook-nameformat', ABSPLIT_NAME_SOURCE: 'audiobook-namesrc', ABSPLIT_NAME_STYLE: 'audiobook-namestyle', ABSPLIT_SILENCE_THRESH: 'audiobook-silthresh',
    ABSPLIT_SILENCE_DURATION: 'audiobook-sildur', ABSPLIT_MIN_CHAPTER_MIN: 'audiobook-minchap',
    max_chapter: 'audiobook-maxchap', ABSPLIT_ID3_MODE: 'audiobook-id3',
    ABSPLIT_RECURSIVE: 'audiobook-recursive', ABSPLIT_DELETE_ORIGINAL: 'audiobook-delete',
    verbose: 'audiobook-verbose', dry_run: 'audiobook-dryrun'
  };
  let ABP = {presets: {}, last: {}};
  function abVals() {
    const o = {};
    Object.entries(AB_MAP).forEach(([k, id]) => { const e = _$(id); if (e) o[k] = e.type === 'checkbox' ? (e.checked ? '1' : '0') : e.value; });
    return o;
  }
  function abApply(v) {
    if (!v) return;
    Object.entries(AB_MAP).forEach(([k, id]) => {
      const e = _$(id);
      if (e && v[k] !== undefined) { if (e.type === 'checkbox') e.checked = (String(v[k]) === '1' || v[k] === true); else e.value = v[k]; }
    });
  }
  function abFillPresets(sel) {
    const s = _$('audiobook-preset');
    if (!s) return;
    s.innerHTML = '<option value="">(last used)</option>' + Object.keys(ABP.presets).map(n => '<option>' + _qEsc(n) + '</option>').join('');
    s.value = sel || '';
  }
  async function abRefresh() {
    try { const d = await (await fetch(AB_API)).json(); ABP = {presets: d.presets || {}, last: d.last || {}}; } catch (e) {}
  }
  async function abPresetsInit() { await abRefresh(); abFillPresets(''); abApply(ABP.last); }
  function abPresetChange() { const n = _$('audiobook-preset').value; abApply(n ? ABP.presets[n] : ABP.last); }
  async function abPresetSave() {
    const n = (prompt('Preset name?') || '').trim();
    if (!n) return;
    await fetch(AB_API + '/preset', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name: n, values: abVals()})});
    await abRefresh(); abFillPresets(n);
  }
  async function abPresetDelete() {
    const n = _$('audiobook-preset').value;
    if (!n || !confirm('Delete preset ' + n + '?')) return;
    try { await fetch(AB_API + '/preset/' + encodeURIComponent(n), {method: 'DELETE'}); } catch (e) { alert('Delete failed: ' + e); }
    await abRefresh(); abFillPresets(''); abApply(ABP.last);
  }
  function abSaveLast() {
    fetch(AB_API + '/last', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(abVals())}).catch(() => {});
  }
  try { abPresetsInit(); } catch (e) { console.error('ab presets init', e); }

</script>

<script>
(function(){
var C=window.MF_CFG;
function $(i){return document.getElementById(i);}
function cssv(n){return getComputedStyle(document.documentElement).getPropertyValue(n).trim();}
function toHex(v){return /^#[0-9a-fA-F]{6}$/.test(v)?v:'#000000';}
function esc(x){return String(x).replace(/"/g,'&quot;');}
function getLabel(el){
 var tn=[].filter.call(el.childNodes,function(n){return n.nodeType===3&&n.textContent.trim();});
 if(tn.length)return tn[tn.length-1].textContent.trim();
 var kids=[].filter.call(el.children,function(c){return !c.classList.contains('material-icons-round');});
 return kids.length?kids[kids.length-1].textContent.trim():'';
}
function setLabel(el,t){
 var tn=[].filter.call(el.childNodes,function(n){return n.nodeType===3&&n.textContent.trim();});
 if(tn.length){tn[tn.length-1].textContent=' '+t;return;}
 var kids=[].filter.call(el.children,function(c){return !c.classList.contains('material-icons-round');});
 if(kids.length){kids[kids.length-1].textContent=t;return;}
 el.appendChild(document.createTextNode(' '+t));
}
var T=[];
document.querySelectorAll('.tool-card[id]').forEach(function(c){var n=c.querySelector('.tool-name');if(n){var o=getLabel(n);T.push({key:c.id,el:n,orig:o,title:'Tool card: '+o});}});
document.querySelectorAll('.btn-run[id]').forEach(function(b){T.push({key:b.id,el:b,orig:getLabel(b),title:'Run button: '+b.id.replace('btn-','')});});
function labels(){T.forEach(function(t){var v=C.labels[t.key];var want=v||t.orig;if(want&&getLabel(t.el)!==want)setLabel(t.el,want);});}
function save(){mfSave(C);mfApply(C);}
function chips(id,obj,cur){var h='';for(var k in obj){h+='<button type="button" class="mfs-chip'+(cur===k?' on':'')+'" data-k="'+k+'">'+obj[k].n+'</button>';}$(id).innerHTML=h;}
function build(){
 var th={auto:{n:'Auto (phone)'}};for(var k in MF_THEMES)th[k]=MF_THEMES[k];
 chips('mfs-themes',th,C.theme);chips('mfs-styles',MF_STYLES,C.style);
 $('mfs-bgc').value=toHex(C.bg||cssv('--bg'));
 $('mfs-btc').value=toHex(C.btn||cssv('--accent'));
 var h='';
 T.forEach(function(t){h+='<label class="mfs-lab">'+t.title+'<input type="text" data-key="'+t.key+'" placeholder="'+esc(t.orig)+'" value="'+esc(C.labels[t.key]||'')+'"></label>';});
 $('mfs-labels').innerHTML=h;
}
$('mfs-themes').addEventListener('click',function(e){var k=e.target.getAttribute('data-k');if(!k)return;C.theme=k;C.bg=null;C.btn=null;save();build();});
$('mfs-styles').addEventListener('click',function(e){var k=e.target.getAttribute('data-k');if(!k)return;C.style=k;save();build();});
$('mfs-bgc').addEventListener('input',function(){C.bg=this.value;save();});
$('mfs-btc').addEventListener('input',function(){C.btn=this.value;save();});
$('mfs-labels').addEventListener('input',function(e){var k=e.target.getAttribute('data-key');if(!k)return;var v=e.target.value.trim();if(v)C.labels[k]=v;else delete C.labels[k];mfSave(C);labels();});
$('mf-settings').addEventListener('click',function(e){if(e.target===this)window.mfsClose();});
window.mfsOpen=function(){$('mf-settings').style.display='flex';build();};
window.mfsClose=function(){$('mf-settings').style.display='none';};
window.mfsResetBg=function(){C.bg=null;save();build();};
window.mfsResetBtn=function(){C.btn=null;save();build();};
window.mfsResetAll=function(){if(!confirm('Reset all appearance settings?'))return;for(var k in C)delete C[k];var d=mfClone(MF_DEF);for(var j in d)C[j]=d[j];save();labels();build();};
labels();
})();
</script>

</body>
</html>
"""


# ══════════════════════════════════════════════════════════════════════════════
#  FLASK ROUTES
# ══════════════════════════════════════════════════════════════════════════════

@app.route('/')
def index():
    return HTML


@app.route('/run/<tool>', methods=['POST'])
def run_tool(tool):
    """Start a tool job in a background thread."""
    global _job_running

    if _job_running:
        return jsonify({'ok': False, 'error': 'A job is already running.'})

    settings = request.get_json() or {}

    # Map tool name → script filename + build the command
    script_map = {
        'scanner':    ('mp3scan.py',          _env_scanner),
        'compressor': ('mp3_compressor.py',   _env_compressor),
        'audiobook':  ('audiobook_split.py',  _env_audiobook),
        'video':      ('video_converter.py',  _env_video),
        'organizer':  ('music_organizer.py',  _env_organizer),
        'amv':        ('amv_convert.py',      _env_amv),
    }

    if tool not in script_map:
        return jsonify({'ok': False, 'error': 'Unknown tool.'})

    script_file, env_builder = script_map[tool]
    script_path = SCRIPT_DIR / script_file

    if not script_path.exists():
        return jsonify({'ok': False,
                        'error': f'{script_file} not found in {SCRIPT_DIR}'})

    cmd = [sys.executable, str(script_path)]
    built = {k: v for k, v in env_builder(settings).items() if v != ''}
    extra = {k: str(v) for k, v in settings.items() if k.isupper() and str(v) != ''}
    env = {**os.environ, **built, **extra}
    env['PYTHONUNBUFFERED'] = '1'

    # Queue mode: run exactly the files picked in the web app (compressor only)
    qfiles = settings.get('queue_files')
    if tool == 'compressor' and isinstance(qfiles, list) and qfiles:
        qpath = Path.home() / 'mf_queue_compressor.txt'
        qpath.write_text('\n'.join(str(x) for x in qfiles if isinstance(x, str)) + '\n', encoding='utf-8')
        env['MP3C_FILE_LIST'] = str(qpath)

    # AMV queue: run the AMV converter once per picked file, in order
    if tool == 'amv' and isinstance(qfiles, list) and qfiles:
        qpath = Path.home() / 'mf_queue_amv.txt'
        qpath.write_text('\n'.join(str(x) for x in qfiles if isinstance(x, str)) + '\n', encoding='utf-8')
        cmd = [sys.executable, '-u', str(Path.home() / 'mf_amv_queue.py'), str(script_path), str(qpath)]

    # Audiobook queue: run exactly the books picked in the web app
    if tool == 'audiobook' and isinstance(qfiles, list) and qfiles:
        qpath = Path.home() / 'mf_queue_audiobook.txt'
        qpath.write_text('\n'.join(str(x) for x in qfiles if isinstance(x, str)) + '\n', encoding='utf-8')
        env['ABSPLIT_FILE_LIST'] = str(qpath)

    # Audiobook splitter takes CLI args too
    if tool == 'audiobook':
        cmd += ['--interval', settings.get('interval', '30')]
        if settings.get('dry_run') == '1':
            cmd.append('--dry-run')
        if str(settings.get('max_chapter', '')) != '':
            cmd += ['--max-chapter', str(settings['max_chapter'])]
        if settings.get('verbose') == '1':
            cmd.append('--verbose')
        if settings.get('reset_resume') == '1':
            cmd.append('--reset-resume')

    _job_running = True  # claim the lock before the thread starts
    threading.Thread(target=_run_job, args=(cmd, env), daemon=True).start()
    return jsonify({'ok': True})


@app.route('/clear_resume/<tool>', methods=['POST'])
def clear_resume(tool):
    """Empty the compressor's resume (progress) files; a .bak copy is kept."""
    import shutil
    if tool != 'compressor':
        return jsonify({'ok': False, 'error': 'Unknown tool.'})
    if _job_running:
        return jsonify({'ok': False, 'error': 'A job is running. Try again when it finishes.'})
    cleared = 0
    for name in ('mp3compress_progress.txt', 'mp3compress_ultra_progress.txt'):
        f = Path.home() / name
        if f.exists() and f.stat().st_size > 0:
            shutil.copy(f, str(f) + '.bak')
            f.write_text('')
            cleared += 1
    return jsonify({'ok': True, 'cleared': cleared})


@app.route('/browse')
def browse():
    """Return directory contents for the folder/file picker.

    Query params:
      path      – directory to list (default: /storage/emulated/0)
      mode      – 'folders' (default), 'files', or 'both'
      exts      – comma-separated allowed extensions e.g. '.mp3,.m4b'
                  (only applies when mode includes files)
    """
    path = request.args.get('path', '/storage/emulated/0')
    mode = request.args.get('mode', 'folders')          # folders | files | both
    raw_exts = request.args.get('exts', '')
    allowed_exts = {e.strip().lower() for e in raw_exts.split(',') if e.strip()}

    # --- SD card support: /storage can't be listed, so serve detected roots ---
    if path.rstrip('/') == '/storage':
        import sys as _sys
        _d = os.path.dirname(os.path.abspath(__file__))
        if _d not in _sys.path:
            _sys.path.insert(0, _d)
        from mf_storage import storage_roots
        roots = [{'name': l, 'path': pth, 'type': 'folder'}
                 for l, pth in storage_roots() if pth.startswith('/storage/')]
        return jsonify({'ok': True, 'path': '/storage', 'entries': roots,
                        'breadcrumb': [{'name': '/', 'path': '/'},
                                       {'name': 'storage', 'path': '/storage'}],
                        'mode': mode})
    try:
        p = Path(path).resolve()
        if not p.exists() or not p.is_dir():
            p = Path('/storage/emulated/0') if Path('/storage/emulated/0').exists() else Path.home()

        folders = []
        files   = []
        try:
            for child in sorted(p.iterdir(), key=lambda c: (c.is_file(), c.name.lower())):
                if child.name.startswith('.'):
                    continue
                if child.is_dir() and mode in ('folders', 'both'):
                    folders.append({'name': child.name, 'path': str(child), 'type': 'folder'})
                elif child.is_file() and mode in ('files', 'both'):
                    ext = child.suffix.lower()
                    if not allowed_exts or ext in allowed_exts:
                        files.append({'name': child.name, 'path': str(child), 'type': 'file',
                                      'ext': ext})
        except PermissionError:
            pass

        entries = folders + files

        # Breadcrumb
        parts = []
        current = p
        while True:
            parts.insert(0, {'name': current.name or str(current), 'path': str(current)})
            parent = current.parent
            if parent == current:
                break
            current = parent

        return jsonify({'ok': True, 'path': str(p), 'entries': entries,
                        'breadcrumb': parts, 'mode': mode})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)})


import signal as _sig


def _signal_job(sig, group=True):
    p = _job_proc
    if p is None or p.poll() is not None:
        return False
    try:
        if group:
            os.killpg(p.pid, sig)
        else:
            os.kill(p.pid, sig)
        return True
    except OSError:
        return False


@app.route('/manifest.json')
def pwa_manifest():
    return jsonify({
        "name": "MediaForge", "short_name": "MediaForge",
        "start_url": "/", "display": "standalone",
        "background_color": "#0f1117", "theme_color": "#0f1117",
        "icons": [
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"},
        ],
    })


@app.route('/icon-<int:size>.png')
def pwa_icon(size):
    from flask import send_file
    f = os.path.expanduser("~/mf_assets/icon-%d.png" % size)
    if size not in (192, 512) or not os.path.exists(f):
        return ("", 404)
    return send_file(f, mimetype="image/png", max_age=0)


@app.route('/favicon.ico')
def pwa_favicon():
    from flask import send_file
    f = os.path.expanduser("~/mf_assets/icon-192.png")
    if not os.path.exists(f):
        return ("", 404)
    return send_file(f, mimetype="image/png", max_age=0)


@app.route('/job/pause', methods=['POST'])
def job_pause():
    global _job_paused
    if _signal_job(_sig.SIGSTOP):
        _job_paused = True
        return jsonify({'ok': True})
    return jsonify({'ok': False, 'error': 'No running job.'})


@app.route('/job/resume', methods=['POST'])
def job_resume():
    global _job_paused
    if _signal_job(_sig.SIGCONT):
        _job_paused = False
        return jsonify({'ok': True})
    return jsonify({'ok': False, 'error': 'No running job.'})


@app.route('/job/stop', methods=['POST'])
def job_stop():
    global _job_stopped, _job_paused
    p = _job_proc
    if p is None or p.poll() is not None:
        return jsonify({'ok': False, 'error': 'No running job.'})
    _job_stopped = True
    if _job_paused:
        _signal_job(_sig.SIGCONT)
        _job_paused = False
    _signal_job(_sig.SIGTERM, group=False)

    def _reap(pid):
        time.sleep(5)
        try:
            os.killpg(pid, _sig.SIGKILL)
        except OSError:
            pass
    threading.Thread(target=_reap, args=(p.pid,), daemon=True).start()
    return jsonify({'ok': True})


@app.route('/stream')
def stream():
    """SSE endpoint — streams job output lines to the browser."""
    def generate():
        while True:
            try:
                line = _job_output.get(timeout=30)
                yield f'data: {line}\n\n'
                if line in ('__DONE__', '__ERROR__'):
                    break
            except queue.Empty:
                if _job_running:
                    yield ': keepalive\n\n'
                    continue
                yield 'data: __DONE__\n\n'
                break
    return Response(generate(), mimetype='text/event-stream')


# ══════════════════════════════════════════════════════════════════════════════
#  JOB RUNNER
# ══════════════════════════════════════════════════════════════════════════════

def _run_job(cmd: list, env: dict):
    """Run a subprocess and push its output into the queue."""
    global _job_running, _job_proc, _job_paused, _job_stopped
    _job_running = True
    _job_paused = False
    _job_stopped = False

    # Drain old queue items
    while not _job_output.empty():
        try: _job_output.get_nowait()
        except queue.Empty: break

    try:
        proc = subprocess.Popen(
            cmd, env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True, bufsize=1,
            start_new_session=True,
        )
        _job_proc = proc
        for line in proc.stdout:
            _job_output.put(line.rstrip())
        proc.wait()
        if _job_stopped:
            _job_output.put('⚠ Stopped by user. Run again to resume where it left off.')
            _job_output.put('__ERROR__')
        else:
            _job_output.put('__DONE__' if proc.returncode == 0 else '__ERROR__')
    except Exception as e:
        _job_output.put(f'✗ {e}')
        _job_output.put('__ERROR__')
    finally:
        _job_running = False
        _job_proc = None
        _job_paused = False


# ══════════════════════════════════════════════════════════════════════════════
#  ENV BUILDERS — translate UI settings → environment variables per script
# ══════════════════════════════════════════════════════════════════════════════

def _env_scanner(s):
    return {
        'MP3SCAN_DIR':              s.get('MP3SCAN_DIR', ''),
        'MP3SCAN_MIN_SIZE':         s.get('MP3SCAN_MIN_SIZE', '10000'),
        'MP3SCAN_DUPE_DETECT':      s.get('MP3SCAN_DUPE_DETECT', 'both'),
        'MP3SCAN_RECURSIVE':        s.get('MP3SCAN_RECURSIVE', '1'),
        'MP3SCAN_FLAG_MISSING_ID3': s.get('MP3SCAN_FLAG_MISSING_ID3', '1'),
        'MP3SCAN_CSV_REPORT':       s.get('MP3SCAN_CSV_REPORT', '1'),
        'MP3SCAN_MOVE_FILES':       s.get('MP3SCAN_MOVE_FILES', '0'),
    }

def _env_compressor(s):
    return {
        'MP3C_SOURCE_DIR':     s.get('MP3C_SOURCE_DIR', ''),
        'MP3C_TEMP_DIR':       s.get('MP3C_TEMP_DIR', ''),
        'MP3C_TARGET_BITRATE': ('128k' if str(s.get('MP3C_TARGET_BITRATE','')).startswith('ultra-') else s.get('MP3C_TARGET_BITRATE', '192k')),
        'MP3C_ULTRA': ('1' if str(s.get('MP3C_TARGET_BITRATE','')).startswith('ultra-') else '0'),
        'MP3C_ULTRA_BITRATE': (str(s.get('MP3C_TARGET_BITRATE','')).split('-')[-1].rstrip('k') if str(s.get('MP3C_TARGET_BITRATE','')).startswith('ultra-') else '32'),
        'MP3C_ULTRA_MONO': '1',
        'MP3C_SKIP_KBP':       s.get('MP3C_SKIP_KBP', ''),
        'MP3C_RECURSIVE':      s.get('MP3C_RECURSIVE', '1'),
        'MP3C_DELETE_ORIGINAL':s.get('MP3C_DELETE_ORIGINAL', '0'),
    }

def _env_audiobook(s):
    return {
        'ABSPLIT_INPUT':      s.get('ABSPLIT_INPUT', ''),
        'ABSPLIT_OUT_ROOT':   s.get('ABSPLIT_OUT_ROOT', ''),
        'ABSPLIT_TARGET_KBPS':s.get('ABSPLIT_TARGET_KBPS', '64'), 'ABSPLIT_CHANNELS':s.get('ABSPLIT_CHANNELS', 'source'),
        'ABSPLIT_RECURSIVE':  '1',
    }

def _env_video(s):
    return {
        'VC_INPUT_DIR':     s.get('VC_INPUT_DIR', ''),
        'VC_OUTPUT_SUBDIR': s.get('VC_OUTPUT_SUBDIR', 'converted'),
        'VC_PRESET':        s.get('VC_PRESET', 'Mobile'),
        'VC_RECURSIVE':     s.get('VC_RECURSIVE', '1'),
    }

def _env_organizer(s):
    return {
        'MO_SOURCE_DIR':  s.get('MO_SOURCE_DIR', ''),
        'MO_OUTPUT_DIR':  s.get('MO_OUTPUT_DIR', ''),
        'MO_CONFLICT':    s.get('MO_CONFLICT', 'skip'),
        'MO_DRY_RUN':     s.get('MO_DRY_RUN', '0'),
        'MO_WRITE_TAGS':  s.get('MO_WRITE_TAGS', '1'),
        'MO_RECURSIVE':   '1',
    }

def _env_amv(s):
    return {
        'AMV_INPUT_DIR': s.get('AMV_INPUT_DIR', ''),
        'AMV_FPS':       s.get('AMV_FPS', '15'),
        'AMV_OUTPUT_DIR': s.get('AMV_OUTPUT_DIR', ''),
        'AMV_RECURSIVE': s.get('AMV_RECURSIVE', '1'),
        'AMV_DELETE_ORIGINAL': s.get('AMV_DELETE_ORIGINAL', '0'),
    }


# ══════════════════════════════════════════════════════════════════════════════
#  ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════

import mf_settings
app.register_blueprint(mf_settings.bp)

if __name__ == '__main__':
    print()
    print('  ╔══════════════════════════════════════╗')
    print('  ║       MediaForge Web UI              ║')
    print('  ╚══════════════════════════════════════╝')
    print()
    print('  Open your browser and go to:')
    print('  → http://localhost:5000')
    print()
    print('  Press Ctrl+C to stop.')
    print()
    app.run(host='127.0.0.1', port=5000, debug=False, threaded=True)
