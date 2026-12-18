import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import zipfile
from flask import (
    Flask,
    jsonify,
    request,
    render_template_string,
    send_from_directory,
    abort,
)

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APPS_DIR = os.path.join(BASE_DIR, "deployments")
BACKUPS_DIR = os.path.join(BASE_DIR, "backups")
DATA_FILE = os.path.join(BASE_DIR, "axc_state.json")

os.makedirs(APPS_DIR, exist_ok=True)
os.makedirs(BACKUPS_DIR, exist_ok=True)

STATE_LOCK = threading.Lock()
PROCS = {}          # dep_id -> subprocess.Popen
LOGS = {}           # dep_id -> list[str]
MAX_LOG_LINES = 400

DEFAULT_STATE = {
    "deployments": [],
    "events": [],
    "domains": [],
    "settings": {
        "default_python_entry": "app.py",
        "default_node_entry": "index.js",
        "auto_restart": False,
    },
}


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", (name or "app").strip().lower()).strip("-")
    return (s or "app")[:32]


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _dir_size_mb(path: str) -> int:
    total = 0
    if not os.path.exists(path):
        return 0
    for root, _, files in os.walk(path):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                total += os.path.getsize(fp)
            except OSError:
                pass
    return max(0, round(total / (1024 * 1024), 1))


def load_state():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
                deps = raw.get("deployments", [])
                # Sync real folders & reset stale running flags after reboot
                clean_deps = []
                for d in deps:
                    slug = _slugify(d.get("slug") or d.get("name", "app"))
                    folder = os.path.join(APPS_DIR, slug)
                    if os.path.isdir(folder):
                        d["slug"] = slug
                        d["status"] = "Stopped"
                        d["pid"] = None
                        d["started_at"] = None
                        d["storage_used"] = _dir_size_mb(folder)
                        clean_deps.append(d)
                settings = {**DEFAULT_STATE["settings"], **(raw.get("settings") or {})}
                return clean_deps, raw.get("events", []), raw.get("domains", []), settings
        except Exception:
            pass
    return [], [], [], dict(DEFAULT_STATE["settings"])


def save_state():
    try:
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "deployments": deployments,
                    "events": events,
                    "domains": domains,
                    "settings": settings,
                },
                f,
                indent=2,
            )
        os.replace(tmp, DATA_FILE)
    except Exception:
        pass


deployments, events, domains, settings = load_state()


def log_event(msg: str, level: str = "info"):
    events.insert(0, {"t": time.time(), "msg": msg, "level": level})
    del events[80:]


def append_app_log(dep_id: str, line: str):
    buf = LOGS.setdefault(dep_id, [])
    ts = time.strftime("%H:%M:%S")
    buf.append(f"[{ts}] {line.rstrip()}")
    if len(buf) > MAX_LOG_LINES:
        del buf[: len(buf) - MAX_LOG_LINES]


def _reader_thread(dep_id: str, proc: subprocess.Popen):
    try:
        for raw in iter(proc.stdout.readline, b""):
            if not raw:
                break
            append_app_log(dep_id, raw.decode("utf-8", errors="replace"))
    except Exception:
        pass
    rc = proc.poll()
    with STATE_LOCK:
        if PROCS.get(dep_id) is proc:
            PROCS.pop(dep_id, None)
        dep = next((d for d in deployments if d["id"] == dep_id), None)
        if dep and dep["status"] == "Running":
            dep["status"] = "Stopped"
            dep["pid"] = None
            dep["started_at"] = None
            append_app_log(dep_id, f"Process exited (code={rc})")
            log_event(f"'{dep['name']}' exited (code={rc})", "warn")
            save_state()


def _safe_extract_zip(zip_bytes: bytes, dest_dir: str):
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for member in zf.infolist():
            norm = os.path.normpath(member.filename)
            if norm.startswith("..") or os.path.isabs(norm):
                continue
            target = os.path.abspath(os.path.join(dest_dir, norm))
            if not target.startswith(os.path.abspath(dest_dir) + os.sep) and target != os.path.abspath(dest_dir):
                continue
            if member.is_dir():
                os.makedirs(target, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)


def _detect_entry(folder: str, runtime: str) -> str:
    if runtime == "Static":
        return "index.html"
    if runtime == "Python":
        for cand in (settings.get("default_python_entry"), "app.py", "main.py", "bot.py", "server.py"):
            if cand and os.path.isfile(os.path.join(folder, cand)):
                return cand
        return settings.get("default_python_entry") or "app.py"
    if runtime == "Node.js":
        for cand in (settings.get("default_node_entry"), "index.js", "server.js", "app.js", "bot.js"):
            if cand and os.path.isfile(os.path.join(folder, cand)):
                return cand
        return settings.get("default_node_entry") or "index.js"
    return "index.html"


def _start_process(dep: dict):
    dep_id = dep["id"]
    folder = os.path.join(APPS_DIR, dep["slug"])
    runtime = dep["runtime"]
    entry = dep.get("entry") or _detect_entry(folder, runtime)

    if runtime == "Static":
        dep["status"] = "Running"
        dep["started_at"] = time.time()
        dep["pid"] = None
        append_app_log(dep_id, f"Static site live at /apps/{dep['slug']}/")
        return

    entry_path = os.path.join(folder, entry)
    if not os.path.isfile(entry_path):
        raise RuntimeError(f"Entry file '{entry}' not found in {dep['slug']}/")

    if runtime == "Python":
        cmd = [sys.executable, "-u", entry]
    elif runtime == "Node.js":
        cmd = ["node", entry]
    else:
        raise RuntimeError("Unsupported runtime")

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["PORT"] = str(dep.get("port") or 0)

    proc = subprocess.Popen(
        cmd,
        cwd=folder,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        preexec_fn=os.setsid if os.name != "nt" else None,
    )
    PROCS[dep_id] = proc
    dep["status"] = "Running"
    dep["pid"] = proc.pid
    dep["started_at"] = time.time()
    append_app_log(dep_id, f"Started {' '.join(cmd)} (PID {proc.pid})")
    threading.Thread(target=_reader_thread, args=(dep_id, proc), daemon=True).start()


def _stop_process(dep: dict):
    dep_id = dep["id"]
    proc = PROCS.pop(dep_id, None)
    if proc and proc.poll() is None:
        try:
            if os.name != "nt":
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            else:
                proc.terminate()
            proc.wait(timeout=4)
        except Exception:
            try:
                if os.name != "nt":
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                else:
                    proc.kill()
            except Exception:
                pass
        append_app_log(dep_id, "Process stopped.")
    dep["status"] = "Stopped"
    dep["pid"] = None
    dep["started_at"] = None


# ------------------------------------------------------------------
#  HTML UI
# ------------------------------------------------------------------
HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>AXC HOSTING // REAL PANEL</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Rajdhani:wght@500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap" rel="stylesheet">
<style>
  *{box-sizing:border-box;margin:0;padding:0}
  :root{
    --bg:#0a0507;--panel:#130a0d;--border:#3a1620;--border-soft:#2a1017;
    --red:#ff2d3f;--red-dim:#b81f2c;--red-glow:rgba(255,45,63,.45);
    --text:#f2e7e9;--muted:#9a727a;--green:#00e6a0;--amber:#ffb020;
    --mono:'JetBrains Mono',ui-monospace,Menlo,Consolas,monospace;
    --display:'Rajdhani','Segoe UI',sans-serif;
  }
  html,body{height:100%}
  body{background:var(--bg);color:var(--text);font-family:var(--mono);font-size:12.5px;overflow:hidden}
  body::before{
    content:'';position:fixed;inset:0;pointer-events:none;
    background-image:linear-gradient(rgba(255,45,63,.035) 1px,transparent 1px),linear-gradient(90deg,rgba(255,45,63,.035) 1px,transparent 1px);
    background-size:44px 44px;
  }
  .app{position:relative;z-index:1;display:flex;height:100vh}
  .sidebar{width:214px;flex-shrink:0;background:linear-gradient(180deg,#150a0e,#0d0608);border-right:1px solid var(--border);display:flex;flex-direction:column;padding:12px 10px}
  .brand{display:flex;align-items:center;gap:9px;padding:6px 8px 14px;margin-bottom:10px;border-bottom:1px solid var(--border-soft)}
  .brand-mark{width:28px;height:28px;border-radius:3px;background:linear-gradient(135deg,#ff2d3f,#7d0f19);display:grid;place-items:center;font-family:var(--display);font-weight:700;font-size:15px;color:#fff}
  .brand-name{font-family:var(--display);font-weight:700;font-size:15px;letter-spacing:.06em;text-transform:uppercase}
  .brand-name span{color:var(--red)}
  .nav-label{font-size:9.5px;letter-spacing:.18em;text-transform:uppercase;color:#6d4a52;padding:10px 8px 6px}
  .nav-item{display:flex;align-items:center;justify-content:space-between;padding:7px 8px;color:var(--muted);cursor:pointer;border-left:2px solid transparent;margin-bottom:2px}
  .nav-item:hover{background:rgba(255,45,63,.07);color:var(--text)}
  .nav-item.active{background:linear-gradient(90deg,rgba(255,45,63,.16),transparent);color:#fff;border-left-color:var(--red)}
  .nav-badge{background:rgba(255,45,63,.18);color:#ff8a95;font-size:10px;padding:1px 6px;border:1px solid rgba(255,45,63,.25);border-radius:2px}
  .main{flex:1;display:flex;flex-direction:column;min-width:0}
  .topbar{height:52px;border-bottom:1px solid var(--border);background:#100709;display:flex;align-items:center;justify-content:space-between;padding:0 16px;gap:12px}
  .search{flex:1;max-width:440px;display:flex;align-items:center;gap:8px;background:#0c0507;border:1px solid var(--border-soft);padding:6px 10px}
  .search input{flex:1;background:transparent;border:none;outline:none;color:var(--text);font-family:var(--mono);font-size:12px}
  .btn{font-family:var(--mono);font-size:11px;letter-spacing:.06em;text-transform:uppercase;background:#1a0c10;border:1px solid var(--border);color:var(--text);padding:6px 12px;cursor:pointer;border-radius:2px;text-decoration:none;display:inline-flex;align-items:center;gap:5px}
  .btn:hover{background:#251015;border-color:var(--red-dim);color:#fff}
  .btn.primary{background:linear-gradient(180deg,#ff2d3f,#c81828);border-color:#ff5a68;color:#fff;font-weight:700}
  .btn.danger:hover{background:rgba(255,45,63,.16);border-color:var(--red);color:#ff8a95}
  .btn-xs{font-family:var(--mono);font-size:10px;text-transform:uppercase;padding:4px 7px;border:1px solid var(--border);background:#1a0c10;color:var(--muted);cursor:pointer;border-radius:2px;text-decoration:none}
  .btn-xs:hover{color:#fff;border-color:var(--red-dim)}
  .btn-xs.danger:hover{color:#ff8a95;border-color:var(--red)}
  .scroll{flex:1;overflow-y:auto;padding:18px 20px 36px}
  .hero{display:flex;justify-content:space-between;align-items:center;margin-bottom:14px;padding-bottom:12px;border-bottom:1px solid var(--border)}
  .hero h1{font-family:var(--display);font-size:24px;text-transform:uppercase;letter-spacing:.05em}
  .hero h1 em{font-style:normal;color:var(--red)}
  .stat-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:14px}
  .stat{background:#12080b;border:1px solid var(--border-soft);border-left:2px solid var(--red);padding:10px 12px}
  .stat-label{font-size:9.5px;letter-spacing:.15em;text-transform:uppercase;color:#7a555d}
  .stat-value{font-family:var(--display);font-size:25px;font-weight:700;margin-top:2px}
  .window{background:#12080b;border:1px solid var(--border);margin-bottom:14px}
  .window-bar{display:flex;align-items:center;justify-content:space-between;padding:8px 12px;background:#1c0c11;border-bottom:1px solid var(--border)}
  .window-title{font-size:10.5px;letter-spacing:.16em;text-transform:uppercase;color:#ff7b87;font-weight:600}
  table{width:100%;border-collapse:collapse;font-size:11.5px}
  thead th{text-align:left;padding:8px 10px;font-size:9.5px;letter-spacing:.13em;text-transform:uppercase;color:#8a5a63;border-bottom:1px solid var(--border)}
  tbody td{padding:10px;border-bottom:1px solid rgba(255,45,63,.07);vertical-align:middle}
  .status{display:inline-flex;align-items:center;gap:6px;font-size:11px;text-transform:uppercase}
  .dot{width:7px;height:7px;border-radius:50%}
  .dot.Running{background:var(--green);box-shadow:0 0 8px var(--green)}
  .dot.Stopped{background:var(--red)}
  .acts{display:flex;gap:5px;justify-content:flex-end;flex-wrap:wrap}
  .grid-2{display:grid;grid-template-columns:1fr 340px;gap:12px}
  @media(max-width:1100px){.grid-2,.stat-grid{grid-template-columns:1fr 1fr}}
  .log-list{max-height:280px;overflow-y:auto;padding:8px 12px;font-size:11px}
  .log-line{padding:3px 0;border-bottom:1px dashed rgba(255,45,63,.06);word-break:break-word}
  .modal-bg{position:fixed;inset:0;background:rgba(0,0,0,.78);display:none;align-items:center;justify-content:center;z-index:100;padding:16px}
  .modal-bg.open{display:flex}
  .modal{width:520px;max-width:100%;background:#130a0d;border:1px solid var(--border)}
  .modal-body{padding:16px}
  .field{margin-bottom:12px}
  .field label{display:block;font-size:10px;letter-spacing:.12em;text-transform:uppercase;color:#9a727a;margin-bottom:5px}
  .field input[type=text],.field select,.field textarea{width:100%;background:#0c0507;border:1px solid var(--border-soft);color:var(--text);padding:8px 10px;font-family:var(--mono);font-size:12px;outline:none}
  .modal-foot{display:flex;justify-content:flex-end;gap:8px;padding:10px 16px 14px;border-top:1px solid var(--border-soft)}
  .toasts{position:fixed;bottom:14px;right:14px;z-index:200;display:flex;flex-direction:column;gap:7px}
  .toast{background:#170c10;border:1px solid var(--border);border-left:3px solid var(--red);padding:9px 13px;font-size:11px}
  .toast.success{border-left-color:var(--green)}
  .empty{padding:34px;text-align:center;color:var(--muted)}
  .file-row{display:flex;justify-content:space-between;align-items:center;padding:6px 0;border-bottom:1px solid rgba(255,45,63,.08)}
  .view{display:none}.view.active{display:block}
  code{color:#ff8a95}
</style>
</head>
<body>
<div class="app">
  <aside class="sidebar">
    <div class="brand">
      <div class="brand-mark">A</div>
      <div>
        <div class="brand-name">AXC<span>·</span>Hosting</div>
        <div style="font-size:9px;color:#6d4a52;letter-spacing:.16em">REAL PANEL</div>
      </div>
    </div>
    <div class="nav-label">Platform</div>
    <div class="nav-item active" data-view="deployments" onclick="switchView('deployments',this)">
      <span>Deployments</span><span class="nav-badge" id="navCount">0</span>
    </div>
    <div class="nav-item" data-view="overview" onclick="switchView('overview',this)"><span>Overview</span></div>
    <div class="nav-item" data-view="templates" onclick="switchView('templates',this)"><span>Templates</span></div>
    <div class="nav-item" data-view="domains" onclick="switchView('domains',this)"><span>Domains / Routes</span></div>
    <div class="nav-item" data-view="backups" onclick="switchView('backups',this)"><span>Backups</span></div>
    <div class="nav-item" data-view="settings" onclick="switchView('settings',this)"><span>Settings</span></div>
  </aside>

  <div class="main">
    <header class="topbar">
      <div class="search">
        <input type="text" id="searchInput" placeholder="search deployments..." oninput="renderDeployments()">
      </div>
      <button class="btn primary" onclick="openDeployModal()">+ Upload & Deploy</button>
    </header>

    <div class="scroll">
      <!-- DEPLOYMENTS VIEW -->
      <section class="view active" id="view-deployments">
        <div class="hero">
          <h1>AXC <em>Deployments</em></h1>
          <div style="color:var(--muted);font-size:11px">Upload ZIP or files → Live URL at <code>/apps/&lt;slug&gt;/</code></div>
        </div>
        <div class="stat-grid">
          <div class="stat"><div class="stat-label">Total Apps</div><div class="stat-value" id="sTotal">0</div></div>
          <div class="stat"><div class="stat-label">Running</div><div class="stat-value" id="sRun">0</div></div>
          <div class="stat"><div class="stat-label">Disk Used</div><div class="stat-value" id="sDisk">0 MB</div></div>
          <div class="stat"><div class="stat-label">Backups</div><div class="stat-value" id="sBackups">0</div></div>
        </div>
        <div class="grid-2">
          <div class="window">
            <div class="window-bar">
              <div class="window-title">Real Deployments</div>
              <button class="btn-xs" onclick="loadAll()">Refresh</button>
            </div>
            <table>
              <thead>
                <tr><th>Name / Runtime</th><th>Status</th><th>Entry</th><th>Disk</th><th>Actions</th></tr>
              </thead>
              <tbody id="tbody"></tbody>
            </table>
          </div>
          <div class="window">
            <div class="window-bar"><div class="window-title">Activity Log</div></div>
            <div class="log-list" id="eventLog"></div>
          </div>
        </div>
      </section>

      <!-- OVERVIEW -->
      <section class="view" id="view-overview">
        <div class="hero"><h1>System <em>Overview</em></h1></div>
        <div class="window" style="padding:14px">
          <p style="margin-bottom:8px">Storage path: <code id="ovDir"></code></p>
          <p style="margin-bottom:8px">Python: <code id="ovPy"></code></p>
          <p>Active processes: <code id="ovProcs">0</code></p>
        </div>
      </section>

      <!-- TEMPLATES -->
      <section class="view" id="view-templates">
        <div class="hero"><h1>Quick <em>Templates</em></h1></div>
        <div class="window" style="padding:14px;display:flex;gap:10px;flex-wrap:wrap">
          <button class="btn primary" onclick="quickTemplate('static')">Deploy Static HTML Starter</button>
          <button class="btn" onclick="quickTemplate('python')">Deploy Python HTTP Server</button>
          <button class="btn" onclick="quickTemplate('node')">Deploy Node HTTP Server</button>
        </div>
      </section>

      <!-- DOMAINS -->
      <section class="view" id="view-domains">
        <div class="hero">
          <h1>Routes & <em>Aliases</em></h1>
          <button class="btn primary" onclick="addDomain()">+ Add Alias</button>
        </div>
        <div class="window" style="padding:14px">
          <div style="display:flex;gap:8px;margin-bottom:12px">
            <input type="text" id="domPath" placeholder="/my-site" style="background:#0c0507;border:1px solid var(--border);color:#fff;padding:7px;font-family:var(--mono)">
            <select id="domSlug" style="background:#0c0507;border:1px solid var(--border);color:#fff;padding:7px;font-family:var(--mono)"></select>
          </div>
          <div id="domList"></div>
        </div>
      </section>

      <!-- BACKUPS -->
      <section class="view" id="view-backups">
        <div class="hero"><h1>ZIP <em>Backups</em></h1></div>
        <div class="window" style="padding:14px" id="backupList"></div>
      </section>

      <!-- SETTINGS -->
      <section class="view" id="view-settings">
        <div class="hero"><h1>Panel <em>Settings</em></h1></div>
        <div class="window" style="padding:14px;max-width:480px">
          <div class="field"><label>Default Python Entry</label><input type="text" id="setPy"></div>
          <div class="field"><label>Default Node Entry</label><input type="text" id="setNode"></div>
          <button class="btn primary" onclick="saveSettings()">Save Settings</button>
        </div>
      </section>
    </div>
  </div>
</div>

<!-- DEPLOY MODAL -->
<div class="modal-bg" id="deployModal">
  <div class="modal">
    <div class="window-bar">
      <div class="window-title">Upload & Deploy App</div>
      <button class="btn-xs" onclick="closeModal('deployModal')">✕</button>
    </div>
    <div class="modal-body">
      <div class="field"><label>App Name</label><input type="text" id="dName" placeholder="e.g. my-portfolio"></div>
      <div class="field">
        <label>Runtime</label>
        <select id="dRuntime">
          <option value="Static">Static (HTML/CSS/JS hosted at /apps/&lt;slug&gt;/)</option>
          <option value="Python">Python (runs background process)</option>
          <option value="Node.js">Node.js (runs background process)</option>
        </select>
      </div>
      <div class="field"><label>Entry File (optional)</label><input type="text" id="dEntry" placeholder="index.html / app.py / index.js"></div>
      <div class="field"><label>Upload ZIP Archive</label><input type="file" id="dZip" accept=".zip"></div>
      <div class="field"><label>Or Upload Individual Files</label><input type="file" id="dFiles" multiple></div>
    </div>
    <div class="modal-foot">
      <button class="btn" onclick="closeModal('deployModal')">Cancel</button>
      <button class="btn primary" onclick="submitDeploy()">Deploy</button>
    </div>
  </div>
</div>

<!-- LOGS / FILES MODAL -->
<div class="modal-bg" id="inspectModal">
  <div class="modal" style="width:660px">
    <div class="window-bar">
      <div class="window-title" id="inspectTitle">Inspector</div>
      <button class="btn-xs" onclick="closeModal('inspectModal')">✕</button>
    </div>
    <div class="modal-body">
      <div style="display:flex;gap:8px;margin-bottom:10px">
        <button class="btn-xs" onclick="switchInspectTab('logs')">Console Logs</button>
        <button class="btn-xs" onclick="switchInspectTab('files')">Files</button>
        <button class="btn-xs" id="btnBackupNow">Create ZIP Backup</button>
      </div>
      <pre id="inspectLogs" style="background:#090406;border:1px solid var(--border-soft);padding:10px;max-height:320px;overflow:auto;font-size:11px;color:#00e6a0"></pre>
      <div id="inspectFiles" style="display:none;max-height:320px;overflow:auto"></div>
    </div>
  </div>
</div>

<div class="toasts" id="toasts"></div>

<script>
let state = { deployments: [], events: [], domains: [], backups: [], settings: {}, info: {} };
let activeInspectId = null;

function esc(s){return String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function toast(msg, type){
  const el=document.createElement('div');
  el.className='toast '+(type||'');
  el.textContent=msg;
  document.getElementById('toasts').appendChild(el);
  setTimeout(()=>el.remove(),2800);
}
function openModal(id){document.getElementById(id).classList.add('open');}
function closeModal(id){document.getElementById(id).classList.remove('open');}
function switchView(name, el){
  document.querySelectorAll('.nav-item').forEach(n=>n.classList.remove('active'));
  if(el) el.classList.add('active');
  document.querySelectorAll('.view').forEach(v=>v.classList.remove('active'));
  document.getElementById('view-'+name).classList.add('active');
}
function openDeployModal(){openModal('deployModal');}

async function loadAll(){
  const res = await fetch('/api/state');
  state = await res.json();
  renderDeployments();
  renderEvents();
  renderDomains();
  renderBackups();
  renderOverview();
  document.getElementById('setPy').value = state.settings.default_python_entry || 'app.py';
  document.getElementById('setNode').value = state.settings.default_node_entry || 'index.js';
  if(activeInspectId) refreshInspect();
}

function renderDeployments(){
  const q = (document.getElementById('searchInput').value||'').toLowerCase();
  const deps = state.deployments.filter(d=>d.name.toLowerCase().includes(q)||d.runtime.toLowerCase().includes(q));
  const running = state.deployments.filter(d=>d.status==='Running').length;
  const disk = state.deployments.reduce((s,d)=>s+(d.storage_used||0),0).toFixed(1);
  document.getElementById('sTotal').textContent = state.deployments.length;
  document.getElementById('navCount').textContent = state.deployments.length;
  document.getElementById('sRun').textContent = running;
  document.getElementById('sDisk').textContent = disk + ' MB';
  document.getElementById('sBackups').textContent = state.backups.length;

  const tb = document.getElementById('tbody');
  if(!deps.length){
    tb.innerHTML = '<tr><td colspan="5" class="empty">No deployments yet. Click <b>+ Upload & Deploy</b> or pick a Template.</td></tr>';
    return;
  }
  tb.innerHTML = deps.map(d=>{
    const isRun = d.status === 'Running';
    const openLink = d.runtime === 'Static'
      ? `<a class="btn-xs" href="/apps/${esc(d.slug)}/" target="_blank">Open</a>`
      : '';
    return `<tr>
      <td><b>${esc(d.name)}</b><br><span style="color:var(--muted);font-size:10px">${esc(d.runtime)} · /apps/${esc(d.slug)}/</span></td>
      <td><span class="status"><i class="dot ${d.status}"></i>${d.status}</span></td>
      <td><code>${esc(d.entry||'—')}</code></td>
      <td>${d.storage_used||0} MB</td>
      <td><div class="acts">
        ${openLink}
        <button class="btn-xs" onclick="toggleDep('${d.id}')">${isRun?'Stop':'Start'}</button>
        <button class="btn-xs" onclick="inspectDep('${d.id}','${esc(d.name)}')">Logs/Files</button>
        <button class="btn-xs danger" onclick="deleteDep('${d.id}')">Delete</button>
      </div></td>
    </tr>`;
  }).join('');
}

function renderEvents(){
  const el = document.getElementById('eventLog');
  if(!state.events.length){el.innerHTML='<div class="empty">No events yet</div>';return;}
  el.innerHTML = state.events.map(e=>`<div class="log-line"><span style="color:#6d4a52">${new Date(e.t*1000).toLocaleTimeString()}</span> ${esc(e.msg)}</div>`).join('');
}

function renderOverview(){
  document.getElementById('ovDir').textContent = state.info.apps_dir || '';
  document.getElementById('ovPy').textContent = state.info.python || '';
  document.getElementById('ovProcs').textContent = state.info.active_procs || 0;
}

function renderDomains(){
  const sel = document.getElementById('domSlug');
  sel.innerHTML = state.deployments.map(d=>`<option value="${esc(d.slug)}">${esc(d.name)} (${esc(d.slug)})</option>`).join('');
  const el = document.getElementById('domList');
  el.innerHTML = (state.domains||[]).map(x=>`<div class="file-row"><code>${esc(x.path)}</code> → <span>/apps/${esc(x.slug)}/</span></div>`).join('') || '<div class="empty">No custom aliases</div>';
}

function renderBackups(){
  const el = document.getElementById('backupList');
  el.innerHTML = (state.backups||[]).map(b=>`<div class="file-row"><span>${esc(b.name)}</span><a class="btn-xs" href="/api/backups/${encodeURIComponent(b.name)}">Download</a></div>`).join('') || '<div class="empty">No backups yet</div>';
}

async function submitDeploy(){
  const fd = new FormData();
  fd.append('name', document.getElementById('dName').value || 'app');
  fd.append('runtime', document.getElementById('dRuntime').value);
  fd.append('entry', document.getElementById('dEntry').value);
  const zip = document.getElementById('dZip').files[0];
  if(zip) fd.append('zip_file', zip);
  for(const f of document.getElementById('dFiles').files) fd.append('files', f);
  const res = await fetch('/api/deployments', { method:'POST', body:fd });
  const data = await res.json();
  if(!res.ok){ toast(data.error||'Deploy failed'); return; }
  toast('Deployed '+data.name, 'success');
  closeModal('deployModal');
  document.getElementById('dName').value='';
  document.getElementById('dEntry').value='';
  document.getElementById('dZip').value='';
  document.getElementById('dFiles').value='';
  loadAll();
}

async function quickTemplate(kind){
  const res = await fetch('/api/templates/'+kind, { method:'POST' });
  const data = await res.json();
  if(res.ok){ toast('Template deployed: '+data.name, 'success'); loadAll(); switchView('deployments'); }
}

async function toggleDep(id){
  const res = await fetch(`/api/deployments/${id}/toggle`, { method:'POST' });
  const data = await res.json();
  if(!res.ok) toast(data.error||'Failed');
  loadAll();
}

async function deleteDep(id){
  if(!confirm('Delete deployment and its files?')) return;
  await fetch(`/api/deployments/${id}`, { method:'DELETE' });
  toast('Deleted');
  loadAll();
}

function inspectDep(id, name){
  activeInspectId = id;
  document.getElementById('inspectTitle').textContent = 'Inspector — ' + name;
  document.getElementById('btnBackupNow').onclick = async()=>{
    const r = await fetch(`/api/deployments/${id}/backup`, { method:'POST' });
    if(r.ok){ toast('Backup created', 'success'); loadAll(); }
  };
  switchInspectTab('logs');
  openModal('inspectModal');
  refreshInspect();
}

function switchInspectTab(tab){
  document.getElementById('inspectLogs').style.display = tab==='logs'?'block':'none';
  document.getElementById('inspectFiles').style.display = tab==='files'?'block':'none';
}

async function refreshInspect(){
  if(!activeInspectId) return;
  const [lRes, fRes] = await Promise.all([
    fetch(`/api/deployments/${activeInspectId}/logs`),
    fetch(`/api/deployments/${activeInspectId}/files`),
  ]);
  const logs = await lRes.json();
  const files = await fRes.json();
  const pre = document.getElementById('inspectLogs');
  pre.textContent = (logs.lines||[]).join('\n') || '(no logs yet)';
  pre.scrollTop = pre.scrollHeight;
  document.getElementById('inspectFiles').innerHTML = (files.files||[]).map(f=>`<div class="file-row"><code>${esc(f.path)}</code><span>${f.size} B</span></div>`).join('') || '<div class="empty">Empty</div>';
}

async function addDomain(){
  const path = document.getElementById('domPath').value.trim();
  const slug = document.getElementById('domSlug').value;
  if(!path) return;
  await fetch('/api/domains', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({path, slug}) });
  document.getElementById('domPath').value='';
  loadAll();
}

async function saveSettings(){
  await fetch('/api/settings', {
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({
      default_python_entry: document.getElementById('setPy').value,
      default_node_entry: document.getElementById('setNode').value,
    }),
  });
  toast('Settings saved', 'success');
  loadAll();
}

loadAll();
setInterval(loadAll, 3000);
</script>
</body>
</html>
"""


@app.route("/")
def index():
    return render_template_string(HTML)


@app.route("/apps/<slug>/", defaults={"subpath": "index.html"})
@app.route("/apps/<slug>/<path:subpath>")
def serve_app(slug, subpath):
    slug = _slugify(slug)
    folder = os.path.join(APPS_DIR, slug)
    if not os.path.isdir(folder):
        abort(404)
    dep = next((d for d in deployments if d["slug"] == slug), None)
    if dep and dep["status"] != "Running":
        return "Deployment is stopped.", 503
    target = os.path.abspath(os.path.join(folder, subpath))
    if not target.startswith(os.path.abspath(folder)):
        abort(403)
    if os.path.isdir(target):
        subpath = os.path.join(subpath, "index.html")
    return send_from_directory(folder, subpath)


@app.route("/r/<path:alias>")
def serve_alias(alias):
    path = "/" + alias.lstrip("/")
    dom = next((x for x in domains if x["path"] == path), None)
    if not dom:
        abort(404)
    return serve_app(dom["slug"], "index.html")


@app.route("/api/state")
def api_state():
    backups = sorted(
        [{"name": fn} for fn in os.listdir(BACKUPS_DIR) if fn.endswith(".zip")],
        key=lambda x: x["name"],
        reverse=True,
    )
    with STATE_LOCK:
        for d in deployments:
            d["storage_used"] = _dir_size_mb(os.path.join(APPS_DIR, d["slug"]))
        return jsonify({
            "deployments": deployments,
            "events": events,
            "domains": domains,
            "backups": backups,
            "settings": settings,
            "info": {
                "apps_dir": APPS_DIR,
                "python": sys.executable,
                "active_procs": len(PROCS),
            },
        })


@app.route("/api/deployments", methods=["POST"])
def api_create_dep():
    name = (request.form.get("name") or "app").strip()[:32]
    runtime = request.form.get("runtime", "Static")
    if runtime not in ("Static", "Python", "Node.js"):
        runtime = "Static"
    entry = (request.form.get("entry") or "").strip()

    with STATE_LOCK:
        base_slug = _slugify(name)
        slug = base_slug
        i = 2
        while os.path.exists(os.path.join(APPS_DIR, slug)):
            slug = f"{base_slug}-{i}"
            i += 1
        folder = os.path.join(APPS_DIR, slug)
        os.makedirs(folder, exist_ok=True)

        zip_file = request.files.get("zip_file")
        if zip_file and zip_file.filename:
            _safe_extract_zip(zip_file.read(), folder)

        for f in request.files.getlist("files"):
            if f and f.filename:
                rel = os.path.normpath(f.filename).lstrip("/\\")
                out_path = os.path.abspath(os.path.join(folder, rel))
                if out_path.startswith(os.path.abspath(folder)):
                    os.makedirs(os.path.dirname(out_path), exist_ok=True)
                    f.save(out_path)

        # If Static and no index.html uploaded, create a minimal placeholder
        if runtime == "Static" and not os.path.exists(os.path.join(folder, "index.html")):
            with open(os.path.join(folder, "index.html"), "w", encoding="utf-8") as fp:
                fp.write(f"<h1>{name}</h1><p>Uploaded to AXC Hosting.</p>")

        dep = {
            "id": f"app-{int(time.time() * 1000)}",
            "name": name,
            "slug": slug,
            "runtime": runtime,
            "entry": entry or _detect_entry(folder, runtime),
            "status": "Stopped",
            "pid": None,
            "started_at": None,
            "storage_used": _dir_size_mb(folder),
        }
        try:
            _start_process(dep)
        except Exception as e:
            append_app_log(dep["id"], f"Start error: {e}")

        deployments.insert(0, dep)
        log_event(f"Deployed '{name}' ({runtime}) -> /apps/{slug}/", "success")
        save_state()
    return jsonify(dep), 201


@app.route("/api/templates/<kind>", methods=["POST"])
def api_template(kind):
    slug = f"starter-{kind}-{int(time.time()) % 10000}"
    folder = os.path.join(APPS_DIR, slug)
    os.makedirs(folder, exist_ok=True)
    if kind == "python":
        runtime, entry = "Python", "app.py"
        with open(os.path.join(folder, "app.py"), "w") as f:
            f.write("import time\nwhile True:\n    print('AXC Python worker alive', flush=True)\n    time.sleep(10)\n")
    elif kind == "node":
        runtime, entry = "Node.js", "index.js"
        with open(os.path.join(folder, "index.js"), "w") as f:
            f.write("setInterval(() => console.log('AXC Node worker alive'), 10000);\n")
    else:
        runtime, entry = "Static", "index.html"
        with open(os.path.join(folder, "index.html"), "w") as f:
            f.write("<!doctype html><meta charset=utf-8><title>AXC Starter</title><body style='background:#0a0507;color:#f2e7e9;font-family:monospace;padding:40px'><h1>AXC Static Site Live</h1></body>")

    dep = {
        "id": f"app-{int(time.time() * 1000)}",
        "name": slug,
        "slug": slug,
        "runtime": runtime,
        "entry": entry,
        "status": "Stopped",
        "pid": None,
        "started_at": None,
        "storage_used": _dir_size_mb(folder),
    }
    with STATE_LOCK:
        try:
            _start_process(dep)
        except Exception as e:
            append_app_log(dep["id"], str(e))
        deployments.insert(0, dep)
        log_event(f"Template '{slug}' deployed", "success")
        save_state()
    return jsonify(dep), 201


@app.route("/api/deployments/<dep_id>/toggle", methods=["POST"])
def api_toggle(dep_id):
    with STATE_LOCK:
        dep = next((d for d in deployments if d["id"] == dep_id), None)
        if not dep:
            return jsonify({"error": "Not found"}), 404
        if dep["status"] == "Running":
            _stop_process(dep)
            log_event(f"Stopped '{dep['name']}'", "warn")
        else:
            try:
                _start_process(dep)
                log_event(f"Started '{dep['name']}'", "success")
            except Exception as e:
                save_state()
                return jsonify({"error": str(e)}), 400
        save_state()
        return jsonify(dep)


@app.route("/api/deployments/<dep_id>", methods=["DELETE"])
def api_delete(dep_id):
    global deployments
    with STATE_LOCK:
        dep = next((d for d in deployments if d["id"] == dep_id), None)
        if not dep:
            return jsonify({"error": "Not found"}), 404
        _stop_process(dep)
        folder = os.path.join(APPS_DIR, dep["slug"])
        shutil.rmtree(folder, ignore_errors=True)
        deployments = [d for d in deployments if d["id"] != dep_id]
        log_event(f"Deleted '{dep['name']}'", "danger")
        save_state()
    return jsonify({"ok": True})


@app.route("/api/deployments/<dep_id>/logs")
def api_logs(dep_id):
    return jsonify({"lines": LOGS.get(dep_id, [])})


@app.route("/api/deployments/<dep_id>/files")
def api_files(dep_id):
    dep = next((d for d in deployments if d["id"] == dep_id), None)
    if not dep:
        return jsonify({"files": []})
    folder = os.path.join(APPS_DIR, dep["slug"])
    out = []
    for root, _, files in os.walk(folder):
        for fn in files:
            fp = os.path.join(root, fn)
            out.append({"path": os.path.relpath(fp, folder), "size": os.path.getsize(fp)})
    return jsonify({"files": out})


@app.route("/api/deployments/<dep_id>/backup", methods=["POST"])
def api_backup(dep_id):
    dep = next((d for d in deployments if d["id"] == dep_id), None)
    if not dep:
        return jsonify({"error": "Not found"}), 404
    folder = os.path.join(APPS_DIR, dep["slug"])
    fname = f"{dep['slug']}-{int(time.time())}.zip"
    out_zip = os.path.join(BACKUPS_DIR, fname)
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(folder):
            for fn in files:
                fp = os.path.join(root, fn)
                zf.write(fp, os.path.relpath(fp, folder))
    log_event(f"Backup created: {fname}", "info")
    save_state()
    return jsonify({"ok": True, "file": fname})


@app.route("/api/backups/<filename>")
def api_dl_backup(filename):
    safe = os.path.basename(filename)
    return send_from_directory(BACKUPS_DIR, safe, as_attachment=True)


@app.route("/api/domains", methods=["POST"])
def api_add_domain():
    body = request.get_json(silent=True) or {}
    path = "/" + str(body.get("path", "")).strip().lstrip("/")
    slug = _slugify(body.get("slug", ""))
    if not slug or path == "/":
        return jsonify({"error": "Invalid alias"}), 400
    with STATE_LOCK:
        domains.append({"path": path, "slug": slug})
        save_state()
    return jsonify({"ok": True})


@app.route("/api/settings", methods=["POST"])
def api_settings():
    body = request.get_json(silent=True) or {}
    with STATE_LOCK:
        if body.get("default_python_entry"):
            settings["default_python_entry"] = str(body["default_python_entry"]).strip()
        if body.get("default_node_entry"):
            settings["default_node_entry"] = str(body["default_node_entry"]).strip()
        save_state()
    return jsonify({"ok": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
