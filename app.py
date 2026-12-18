import json
import os
import random
import threading
import time
from flask import Flask, jsonify, request, render_template_string

app = Flask(__name__)

# ------------------------------------------------------------------
#  STATE (Auto-saved to axc_state.json so restarts don't wipe data)
# ------------------------------------------------------------------
DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "axc_state.json")
STATE_LOCK = threading.Lock()

DEFAULT_DEPLOYMENTS = [
    {
        "id": "axc-1",
        "name": "axc",
        "runtime": "Python",
        "status": "Suspended",
        "started_at": None,
        "backup": "2d ago",
        "mem_used": 0,
        "mem_limit": 256,
        "cpu_used": 0,
        "cpu_limit": 25,
        "storage_used": 174,
        "storage_limit": 512,
    },
    {
        "id": "axc-2",
        "name": "web-frontend",
        "runtime": "Node.js",
        "status": "Running",
        "started_at": time.time() - 7300,
        "backup": "4h ago",
        "mem_used": 180,
        "mem_limit": 512,
        "cpu_used": 12,
        "cpu_limit": 50,
        "storage_used": 310,
        "storage_limit": 1024,
    },
    {
        "id": "axc-3",
        "name": "api-gateway",
        "runtime": "Go",
        "status": "Running",
        "started_at": time.time() - 940,
        "backup": "12m ago",
        "mem_used": 64,
        "mem_limit": 256,
        "cpu_used": 4,
        "cpu_limit": 40,
        "storage_used": 88,
        "storage_limit": 512,
    },
]


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def load_state():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
                return raw.get("deployments", DEFAULT_DEPLOYMENTS), raw.get("events", [])
        except Exception:
            pass
    now = time.time()
    init_events = [
        {"t": now, "msg": "Deployment 'api-gateway' started", "level": "success"},
        {"t": now, "msg": "Deployment 'web-frontend' started", "level": "success"},
        {"t": now, "msg": "Deployment 'axc' suspended by user", "level": "warn"},
        {"t": now, "msg": "Workspace 'AXC' initialized", "level": "info"},
    ]
    return [dict(d) for d in DEFAULT_DEPLOYMENTS], init_events


def save_state():
    try:
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"deployments": deployments, "events": events}, f)
        os.replace(tmp, DATA_FILE)
    except Exception:
        pass


deployments, events = load_state()


def log_event(msg, level="info"):
    events.insert(0, {"t": time.time(), "msg": msg, "level": level})
    del events[60:]


# ------------------------------------------------------------------
#  TEMPLATE
# ------------------------------------------------------------------
HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>AXC HOSTING // WORKSPACE</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Rajdhani:wght@500;600;700&family=JetBrains+Mono:wght@400;500;700&display=swap" rel="stylesheet">
<style>
  *{box-sizing:border-box;margin:0;padding:0}
  :root{
    --bg:#0a0507;
    --panel:#130a0d;
    --panel-2:#170c10;
    --titlebar:#1e0d12;
    --border:#3a1620;
    --border-soft:#2a1017;
    --red:#ff2d3f;
    --red-dim:#b81f2c;
    --red-glow:rgba(255,45,63,.45);
    --text:#f2e7e9;
    --muted:#9a727a;
    --green:#00e6a0;
    --amber:#ffb020;
    --mono:'JetBrains Mono',ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
    --display:'Rajdhani','Segoe UI',sans-serif;
  }
  html,body{height:100%}
  body{
    background:var(--bg);
    color:var(--text);
    font-family:var(--mono);
    font-size:12.5px;
    overflow:hidden;
    -webkit-font-smoothing:antialiased;
  }
  body::before{
    content:'';position:fixed;inset:0;z-index:0;pointer-events:none;
    background-image:
      linear-gradient(rgba(255,45,63,.035) 1px,transparent 1px),
      linear-gradient(90deg,rgba(255,45,63,.035) 1px,transparent 1px);
    background-size:44px 44px;
    -webkit-mask-image:radial-gradient(ellipse at 50% 30%,#000 25%,transparent 80%);
    mask-image:radial-gradient(ellipse at 50% 30%,#000 25%,transparent 80%);
  }
  body::after{
    content:'';position:fixed;inset:0;z-index:0;pointer-events:none;
    background:
      radial-gradient(ellipse 60% 40% at 50% 0%,rgba(255,45,63,.16),transparent 70%),
      radial-gradient(ellipse 45% 35% at 88% 100%,rgba(255,45,63,.10),transparent 70%);
  }
  .app{position:relative;z-index:1;display:flex;height:100vh;width:100%}
  .sidebar{
    width:214px;flex-shrink:0;
    background:linear-gradient(180deg,#150a0e,#0d0608);
    border-right:1px solid var(--border);
    display:flex;flex-direction:column;
    padding:12px 10px;overflow-y:auto;
  }
  .brand{
    display:flex;align-items:center;gap:9px;
    padding:6px 8px 14px;margin-bottom:12px;
    border-bottom:1px solid var(--border-soft);
  }
  .brand-mark{
    width:28px;height:28px;border-radius:3px;
    background:linear-gradient(135deg,#ff2d3f,#7d0f19);
    display:grid;place-items:center;
    font-family:var(--display);font-weight:700;font-size:15px;color:#fff;
    box-shadow:0 0 14px var(--red-glow),inset 0 0 0 1px rgba(255,255,255,.18);
  }
  .brand-name{
    font-family:var(--display);font-weight:700;font-size:15px;
    letter-spacing:.06em;text-transform:uppercase;line-height:1;
  }
  .brand-name span{color:var(--red)}
  .brand-sub{font-size:9px;color:#6d4a52;letter-spacing:.18em;text-transform:uppercase;margin-top:3px}
  .nav-label{
    font-size:9.5px;letter-spacing:.18em;text-transform:uppercase;
    color:#6d4a52;padding:10px 8px 6px;
    display:flex;justify-content:space-between;align-items:center;
  }
  .nav-label b{color:var(--red);cursor:pointer;font-size:12px}
  .nav-item{
    display:flex;align-items:center;justify-content:space-between;
    padding:6px 8px;color:var(--muted);cursor:pointer;
    border-left:2px solid transparent;margin-bottom:1px;
    transition:background .12s,color .12s,border-color .12s;
  }
  .nav-item:hover{background:rgba(255,45,63,.07);color:var(--text)}
  .nav-item.active{
    background:linear-gradient(90deg,rgba(255,45,63,.16),rgba(255,45,63,.02));
    color:#fff;border-left-color:var(--red);
    box-shadow:inset 0 0 22px rgba(255,45,63,.08);
  }
  .nav-badge{
    background:rgba(255,45,63,.18);color:#ff8a95;font-size:10px;
    padding:1px 6px;border:1px solid rgba(255,45,63,.25);border-radius:2px;
  }
  .sidebar-foot{margin-top:auto;border-top:1px solid var(--border-soft);padding-top:6px}
  .main{flex:1;display:flex;flex-direction:column;min-width:0}
  .topbar{
    height:52px;flex-shrink:0;
    border-bottom:1px solid var(--border);
    background:linear-gradient(180deg,#150a0e,#100709);
    display:flex;align-items:center;justify-content:space-between;
    padding:0 16px;gap:14px;
  }
  .search{
    flex:1;max-width:440px;display:flex;align-items:center;gap:8px;
    background:#0c0507;border:1px solid var(--border-soft);
    padding:6px 10px;border-radius:2px;transition:.15s;
  }
  .search:focus-within{
    border-color:var(--red);
    box-shadow:0 0 0 1px rgba(255,45,63,.25),0 0 18px rgba(255,45,63,.12);
  }
  .search input{
    flex:1;background:transparent;border:none;outline:none;
    color:var(--text);font-family:var(--mono);font-size:12px;
  }
  .search input::placeholder{color:#5f4047}
  .kbd{
    font-size:10px;color:#7a555d;border:1px solid var(--border-soft);
    padding:1px 5px;border-radius:2px;background:#150a0e;flex-shrink:0;
  }
  .top-actions{display:flex;align-items:center;gap:8px}
  .avatar{
    width:30px;height:30px;border-radius:3px;
    background:linear-gradient(135deg,#ff2d3f,#7d0f19);
    display:grid;place-items:center;font-family:var(--display);
    font-weight:700;font-size:13px;color:#fff;
    box-shadow:0 0 12px rgba(255,45,63,.35);
  }
  .btn{
    font-family:var(--mono);font-size:11px;letter-spacing:.06em;
    text-transform:uppercase;background:#1a0c10;
    border:1px solid var(--border);color:var(--text);
    padding:6px 12px;border-radius:2px;cursor:pointer;
    transition:.12s;white-space:nowrap;
  }
  .btn:hover{background:#251015;border-color:var(--red-dim);color:#fff}
  .btn:active{transform:translateY(1px)}
  .btn.primary{
    background:linear-gradient(180deg,#ff2d3f,#c81828);
    border-color:#ff5a68;color:#fff;font-weight:700;
    box-shadow:0 0 16px rgba(255,45,63,.35),inset 0 1px 0 rgba(255,255,255,.25);
  }
  .btn.primary:hover{
    box-shadow:0 0 26px rgba(255,45,63,.55),inset 0 1px 0 rgba(255,255,255,.3);
    filter:brightness(1.08);
  }
  .btn.danger:hover{background:rgba(255,45,63,.15);border-color:var(--red);color:#ff8a95}
  .scroll{flex:1;overflow-y:auto;overflow-x:hidden;padding-bottom:36px}
  .scroll::-webkit-scrollbar{width:8px;height:8px}
  .scroll::-webkit-scrollbar-track{background:#0c0507}
  .scroll::-webkit-scrollbar-thumb{background:#3a1620;border:1px solid #4a1c28}
  .scroll::-webkit-scrollbar-thumb:hover{background:var(--red-dim)}
  .hero{
    padding:22px 20px 0;border-bottom:1px solid var(--border);
    background:linear-gradient(180deg,rgba(255,45,63,.06),transparent);
    position:relative;
  }
  .hero::after{
    content:'';position:absolute;left:0;right:0;bottom:-1px;height:1px;
    background:linear-gradient(90deg,transparent,var(--red),transparent);
    opacity:.55;
  }
  .hero h1{
    font-family:var(--display);font-size:24px;font-weight:700;
    letter-spacing:.05em;text-transform:uppercase;margin-bottom:14px;
  }
  .hero h1 em{font-style:normal;color:var(--red);text-shadow:0 0 22px var(--red-glow)}
  .tabs{display:flex;gap:22px}
  .tab{
    padding:8px 2px;color:var(--muted);cursor:pointer;
    font-size:11.5px;letter-spacing:.09em;text-transform:uppercase;
    border-bottom:2px solid transparent;transition:.12s;
  }
  .tab:hover{color:var(--text)}
  .tab.active{color:#fff;border-bottom-color:var(--red);text-shadow:0 0 12px var(--red-glow)}
  .stat-grid{
    display:grid;grid-template-columns:repeat(4,1fr);
    gap:10px;padding:16px 20px 4px;
  }
  .stat{
    background:linear-gradient(180deg,#170c10,#100709);
    border:1px solid var(--border-soft);border-left:2px solid var(--red);
    padding:10px 12px;position:relative;overflow:hidden;
  }
  .stat::after{
    content:'';position:absolute;top:0;right:0;width:46px;height:46px;
    background:radial-gradient(circle at top right,rgba(255,45,63,.18),transparent 70%);
  }
  .stat-label{font-size:9.5px;letter-spacing:.16em;text-transform:uppercase;color:#7a555d}
  .stat-value{font-family:var(--display);font-size:26px;font-weight:700;line-height:1.15;margin-top:2px}
  .stat-value .unit{font-size:13px;color:var(--muted);font-family:var(--mono)}
  .grid{
    display:grid;grid-template-columns:minmax(0,1fr) 330px;
    gap:12px;padding:16px 20px;align-items:start;
  }
  @media(max-width:1150px){.grid{grid-template-columns:1fr}}
  .window{
    background:linear-gradient(180deg,#150a0e,#110709);
    border:1px solid var(--border);
    box-shadow:0 0 0 1px rgba(0,0,0,.6),0 12px 40px rgba(0,0,0,.55),inset 0 1px 0 rgba(255,255,255,.03);
  }
  .window-bar{
    display:flex;align-items:center;justify-content:space-between;
    padding:7px 10px 7px 14px;
    background:linear-gradient(180deg,#220f15,#1a0b10);
    border-bottom:1px solid var(--border);
    position:relative;
  }
  .window-bar::before{
    content:'';position:absolute;left:0;top:0;bottom:0;width:2px;
    background:var(--red);box-shadow:0 0 10px var(--red);
  }
  .window-title{
    font-size:10.5px;letter-spacing:.16em;text-transform:uppercase;
    color:#ff7b87;font-weight:600;
  }
  .window-title span{color:#6d4a52;margin-left:6px;letter-spacing:.08em}
  .window-tools{display:flex;gap:6px;align-items:center}
  .table-wrap{overflow-x:auto}
  table{width:100%;border-collapse:collapse;font-size:11.5px}
  thead th{
    text-align:left;padding:8px 10px;font-size:9.5px;
    letter-spacing:.14em;text-transform:uppercase;color:#8a5a63;
    font-weight:600;background:rgba(255,45,63,.045);
    border-bottom:1px solid var(--border);white-space:nowrap;
  }
  tbody td{padding:10px;border-bottom:1px solid rgba(255,45,63,.07);vertical-align:middle}
  tbody tr:last-child td{border-bottom:none}
  tbody tr{transition:background .12s}
  tbody tr:hover{background:rgba(255,45,63,.055)}
  .dep{display:flex;align-items:center;gap:10px}
  .dep-icon{
    width:30px;height:30px;display:grid;place-items:center;
    background:#1c0c11;border:1px solid var(--border);
    font-family:var(--display);font-weight:700;font-size:12px;
    color:#ff6b7a;letter-spacing:.02em;flex-shrink:0;
  }
  .dep-name{font-weight:600;color:#fff;font-size:12.5px;white-space:nowrap}
  .dep-sub{font-size:9.5px;color:var(--muted);letter-spacing:.08em;text-transform:uppercase;margin-top:2px}
  .status{display:inline-flex;align-items:center;gap:6px;font-size:11px;font-weight:600;letter-spacing:.06em;text-transform:uppercase}
  .dot{width:7px;height:7px;border-radius:50%;flex-shrink:0}
  .dot.Running{background:var(--green);box-shadow:0 0 10px var(--green);animation:pulse 1.8s infinite}
  .dot.Suspended{background:var(--red);box-shadow:0 0 8px rgba(255,45,63,.6)}
  @keyframes pulse{0%,100%{opacity:1}50%{opacity:.35}}
  .status.Running{color:var(--green)}
  .status.Suspended{color:#ff6b7a}
  .bar{min-width:112px}
  .bar-top{display:flex;justify-content:space-between;font-size:10px;color:var(--muted);margin-bottom:4px}
  .bar-top b{color:#fff;font-weight:500}
  .bar-track{height:4px;background:#200e13;border:1px solid rgba(255,45,63,.12);position:relative;overflow:hidden}
  .bar-fill{height:100%;background:linear-gradient(90deg,#ff2d3f,#ff7b87);box-shadow:0 0 8px rgba(255,45,63,.6);transition:width .4s ease}
  .acts{display:flex;gap:5px;justify-content:flex-end}
  .btn-xs{
    font-family:var(--mono);font-size:10px;letter-spacing:.06em;text-transform:uppercase;
    padding:4px 8px;border:1px solid var(--border);background:#1a0c10;
    color:var(--muted);cursor:pointer;transition:.12s;border-radius:2px;white-space:nowrap;
  }
  .btn-xs:hover{color:#fff;border-color:var(--red-dim);background:#251015}
  .btn-xs.danger:hover{color:#ff8a95;border-color:var(--red);background:rgba(255,45,63,.14)}
  .chart-wrap{padding:10px 10px 6px}
  canvas#chart{width:100%;height:118px;display:block}
  .legend{display:flex;gap:14px;padding:0 10px 10px;font-size:10px;color:var(--muted);letter-spacing:.06em;text-transform:uppercase}
  .legend span{display:inline-flex;align-items:center;gap:5px}
  .swatch{width:8px;height:8px;display:inline-block}
  .log-list{max-height:300px;overflow-y:auto;padding:8px 10px;font-size:11px}
  .log-list::-webkit-scrollbar{width:6px}
  .log-list::-webkit-scrollbar-track{background:#0c0507}
  .log-list::-webkit-scrollbar-thumb{background:#3a1620}
  .log-line{display:flex;gap:8px;padding:3px 0;border-bottom:1px dashed rgba(255,45,63,.06)}
  .log-line:last-child{border-bottom:none}
  .log-t{color:#6d4a52;flex-shrink:0;font-size:10px}
  .log-m{color:#c7a9af;word-break:break-word}
  .log-m.success{color:var(--green)}
  .log-m.warn{color:var(--amber)}
  .log-m.danger{color:#ff6b7a}
  .log-empty{color:var(--muted);padding:16px;text-align:center;font-size:11px}
  .statusbar{
    height:26px;flex-shrink:0;border-top:1px solid var(--border);
    background:#0e0608;display:flex;align-items:center;gap:18px;
    padding:0 16px;font-size:10px;color:#6d4a52;letter-spacing:.08em;text-transform:uppercase;
  }
  .statusbar b{color:#ff7b87;font-weight:600}
  .live-dot{width:6px;height:6px;border-radius:50%;background:var(--green);box-shadow:0 0 8px var(--green);animation:pulse 1.6s infinite;display:inline-block;margin-right:5px}
  .modal-bg{position:fixed;inset:0;background:rgba(3,1,2,.78);-webkit-backdrop-filter:blur(4px);backdrop-filter:blur(4px);display:none;align-items:center;justify-content:center;z-index:100;padding:16px}
  .modal-bg.open{display:flex}
  .modal{width:440px;max-width:100%;background:linear-gradient(180deg,#170c10,#110709);border:1px solid var(--border);box-shadow:0 0 0 1px #000,0 0 60px rgba(255,45,63,.15),0 24px 60px rgba(0,0,0,.7);animation:pop .18s ease}
  @keyframes pop{from{opacity:0;transform:scale(.96) translateY(6px)}to{opacity:1;transform:none}}
  .modal-bar{display:flex;align-items:center;justify-content:space-between;padding:9px 14px;background:linear-gradient(180deg,#220f15,#1a0b10);border-bottom:1px solid var(--border);position:relative}
  .modal-bar::before{content:'';position:absolute;left:0;top:0;bottom:0;width:2px;background:var(--red);box-shadow:0 0 10px var(--red)}
  .modal-bar h2{font-size:11px;letter-spacing:.16em;text-transform:uppercase;color:#ff7b87;font-weight:600}
  .modal-close{background:transparent;border:none;color:#8a5a63;cursor:pointer;font-size:14px;line-height:1;padding:2px 4px;transition:.12s}
  .modal-close:hover{color:var(--red)}
  .modal-body{padding:18px 16px 6px}
  .field{margin-bottom:14px}
  .field label{display:flex;justify-content:space-between;align-items:baseline;font-size:10px;letter-spacing:.12em;text-transform:uppercase;color:#8a5a63;margin-bottom:6px}
  .field label b{color:#ff7b87;font-weight:600;letter-spacing:.04em}
  .field input[type=text],.field select{width:100%;background:#0c0507;border:1px solid var(--border-soft);color:var(--text);padding:8px 10px;font-family:var(--mono);font-size:12px;outline:none;border-radius:2px;transition:.15s}
  .field input[type=text]:focus,.field select:focus{border-color:var(--red);box-shadow:0 0 0 1px rgba(255,45,63,.25)}
  .field input[type=text]::placeholder{color:#5f4047}
  .field select option{background:#150a0e;color:var(--text)}
  input[type=range]{-webkit-appearance:none;appearance:none;width:100%;height:5px;background:#200e13;border:1px solid var(--border-soft);outline:none;border-radius:0;cursor:pointer}
  input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;appearance:none;width:12px;height:16px;background:var(--red);border:1px solid #ff6b7a;cursor:pointer;box-shadow:0 0 10px rgba(255,45,63,.7)}
  input[type=range]::-moz-range-thumb{width:12px;height:16px;background:var(--red);border:1px solid #ff6b7a;cursor:pointer;border-radius:0;box-shadow:0 0 10px rgba(255,45,63,.7)}
  .modal-foot{display:flex;justify-content:flex-end;gap:8px;padding:12px 16px 16px}
  .toasts{position:fixed;bottom:16px;right:16px;z-index:200;display:flex;flex-direction:column;gap:8px}
  .toast{background:#170c10;border:1px solid var(--border);border-left:3px solid var(--red);padding:10px 14px;font-size:11px;color:var(--text);box-shadow:0 8px 30px rgba(0,0,0,.6);animation:slideIn .2s ease;max-width:280px}
  .toast.success{border-left-color:var(--green)}
  .toast.danger{border-left-color:#ff6b7a}
  @keyframes slideIn{from{opacity:0;transform:translateX(20px)}to{opacity:1;transform:none}}
</style>
</head>
<body>
<div class="app">
  <aside class="sidebar">
    <div class="brand">
      <div class="brand-mark">A</div>
      <div>
        <div class="brand-name">AXC<span>·</span>Hosting</div>
        <div class="brand-sub">node v2.4</div>
      </div>
    </div>
    <div class="nav-label">Platform</div>
    <div class="nav-item"><span>Overview</span></div>
    <div class="nav-item"><span>Templates</span></div>
    <div class="nav-item"><span>Domains</span></div>
    <div class="nav-item"><span>Backups</span></div>
    <div class="nav-label">Projects <b>+</b></div>
    <div class="nav-item active">
      <span>AXC's Workspace</span>
      <span class="nav-badge" id="navCount">0</span>
    </div>
    <div class="nav-label">Account</div>
    <div class="nav-item"><span>Billing</span></div>
    <div class="nav-item"><span>Referrals</span></div>
    <div class="nav-item"><span>Settings</span></div>
    <div class="sidebar-foot">
      <div class="nav-label">Resources</div>
      <div class="nav-item"><span>Documentation</span></div>
      <div class="nav-item"><span>Developer</span></div>
      <div class="nav-item"><span>Status</span></div>
      <div class="nav-item"><span>Discord</span></div>
    </div>
  </aside>
  <div class="main">
    <header class="topbar">
      <div class="search">
        <input type="text" id="searchInput" placeholder="search deployments / runtimes ..." oninput="render()">
        <span class="kbd">CTRL K</span>
      </div>
      <div class="top-actions">
        <button class="btn">Ask AI</button>
        <button class="btn">Support</button>
        <div class="avatar">A</div>
      </div>
    </header>
    <div class="scroll">
      <section class="hero">
        <h1>AXC's <em>Workspace</em></h1>
        <div class="tabs">
          <div class="tab active">Deployments</div>
          <div class="tab">Activity</div>
          <div class="tab">Shared</div>
          <div class="tab">Settings</div>
        </div>
      </section>
      <div class="stat-grid">
        <div class="stat"><div class="stat-label">Total Deployments</div><div class="stat-value" id="statTotal">0</div></div>
        <div class="stat"><div class="stat-label">Running</div><div class="stat-value" id="statRunning">0</div></div>
        <div class="stat"><div class="stat-label">Cluster CPU</div><div class="stat-value"><span id="statCpu">0</span><span class="unit">%</span></div></div>
        <div class="stat"><div class="stat-label">Cluster Memory</div><div class="stat-value"><span id="statMem">0</span><span class="unit">%</span></div></div>
      </div>
      <div class="grid">
        <section class="window">
          <div class="window-bar">
            <div class="window-title">Deployments <span id="depCount">0</span></div>
            <div class="window-tools">
              <button class="btn primary" onclick="openModal()">+ New Deployment</button>
            </div>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Name</th><th>Status</th><th>Uptime</th><th>Backup</th>
                  <th>Memory</th><th>CPU</th><th>Storage</th><th></th>
                </tr>
              </thead>
              <tbody id="tbody"></tbody>
            </table>
          </div>
        </section>
        <div style="display:flex;flex-direction:column;gap:12px">
          <section class="window">
            <div class="window-bar">
              <div class="window-title">Resource Monitor</div>
              <div class="window-tools" style="font-size:9px;color:#6d4a52;letter-spacing:.1em">LIVE</div>
            </div>
            <div class="chart-wrap"><canvas id="chart"></canvas></div>
            <div class="legend">
              <span><i class="swatch" style="background:#ff2d3f"></i>CPU</span>
              <span><i class="swatch" style="background:#00e6a0"></i>MEMORY</span>
            </div>
          </section>
          <section class="window">
            <div class="window-bar">
              <div class="window-title">Activity Log</div>
              <div class="window-tools" style="font-size:9px;color:#6d4a52;letter-spacing:.1em">EVENTS</div>
            </div>
            <div class="log-list" id="logList"><div class="log-empty">Loading activity ...</div></div>
          </section>
        </div>
      </div>
    </div>
    <div class="statusbar">
      <span><i class="live-dot"></i>Live</span>
      <span>Polling <b>2s</b></span>
      <span>Nodes <b>3</b></span>
      <span style="margin-left:auto">AXC Hosting © 2026</span>
    </div>
  </div>
</div>
<div class="modal-bg" id="modal">
  <div class="modal">
    <div class="modal-bar">
      <h2>New Deployment</h2>
      <button class="modal-close" onclick="closeModal()">✕</button>
    </div>
    <div class="modal-body">
      <div class="field"><label><span>Name</span></label><input type="text" id="mName" placeholder="e.g. my-discord-bot" maxlength="32"></div>
      <div class="field"><label><span>Runtime</span></label><select id="mRuntime"><option value="Python">Python</option><option value="Node.js">Node.js</option><option value="Go">Go</option></select></div>
      <div class="field"><label><span>Memory (RAM)</span><b id="lblMem">512 MB</b></label><input type="range" id="mMem" min="128" max="4096" step="128" value="512" oninput="document.getElementById('lblMem').textContent=this.value+' MB'"></div>
      <div class="field"><label><span>CPU Limit</span><b id="lblCpu">50%</b></label><input type="range" id="mCpu" min="10" max="100" step="5" value="50" oninput="document.getElementById('lblCpu').textContent=this.value+'%'"></div>
      <div class="field"><label><span>Storage</span><b id="lblStorage">1024 MB</b></label><input type="range" id="mStorage" min="256" max="8192" step="256" value="1024" oninput="document.getElementById('lblStorage').textContent=this.value+' MB'"></div>
    </div>
    <div class="modal-foot">
      <button class="btn" onclick="closeModal()">Cancel</button>
      <button class="btn primary" onclick="createDep()">Deploy</button>
    </div>
  </div>
</div>
<div class="toasts" id="toasts"></div>
<script>
let data = [], events = [];
const hist = { cpu: [], mem: [] };
function esc(s){return String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function clamp(v,lo,hi){return Math.max(lo,Math.min(hi,v));}
function fmtUptime(sec){if(!sec)return '—';const h=Math.floor(sec/3600),m=Math.floor((sec%3600)/60),s=Math.floor(sec%60);return h>0?h+'h '+m+'m':m>0?m+'m '+s+'s':s+'s';}
function fmtTime(t){return new Date(t*1000).toLocaleTimeString('en-GB',{hour12:false});}
function toast(msg,type){const box=document.getElementById('toasts'),el=document.createElement('div');el.className='toast '+(type||'');el.textContent=msg;box.appendChild(el);setTimeout(()=>{el.style.transition='opacity .25s,transform .25s';el.style.opacity='0';el.style.transform='translateX(20px)';setTimeout(()=>el.remove(),260);},2600);}
function openModal(){document.getElementById('modal').classList.add('open');setTimeout(()=>document.getElementById('mName').focus(),60);}
function closeModal(){document.getElementById('modal').classList.remove('open');}
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeModal();if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'){e.preventDefault();document.getElementById('searchInput').focus();}});
document.getElementById('modal').addEventListener('click',e=>{if(e.target.id==='modal')closeModal();});
async function load(){
  try{
    const [r1,r2]=await Promise.all([fetch('/api/deployments'),fetch('/api/events')]);
    data=await r1.json();events=await r2.json();
    pushHistory();render();renderEvents();drawChart();
  }catch(err){console.error('load failed',err);}
}
function pushHistory(){
  const running=data.filter(d=>d.status==='Running');
  const cpuLim=running.reduce((s,d)=>s+d.cpu_limit,0)||1;
  const memLim=running.reduce((s,d)=>s+d.mem_limit,0)||1;
  hist.cpu.push(clamp(Math.round(running.reduce((s,d)=>s+d.cpu_used,0)/cpuLim*100),0,100));
  hist.mem.push(clamp(Math.round(running.reduce((s,d)=>s+d.mem_used,0)/memLim*100),0,100));
  if(hist.cpu.length>60){hist.cpu.shift();hist.mem.shift();}
}
function render(){
  const q=(document.getElementById('searchInput').value||'').toLowerCase();
  const list=data.filter(d=>d.name.toLowerCase().includes(q)||d.runtime.toLowerCase().includes(q));
  const running=data.filter(d=>d.status==='Running');
  const totalCpuLim=data.reduce((s,d)=>s+d.cpu_limit,0)||1;
  const totalMemLim=data.reduce((s,d)=>s+d.mem_limit,0)||1;
  document.getElementById('statTotal').textContent=data.length;
  document.getElementById('statRunning').textContent=running.length;
  document.getElementById('statCpu').textContent=Math.round(running.reduce((s,d)=>s+d.cpu_used,0)/totalCpuLim*100);
  document.getElementById('statMem').textContent=Math.round(running.reduce((s,d)=>s+d.mem_used,0)/totalMemLim*100);
  document.getElementById('depCount').textContent=list.length;
  document.getElementById('navCount').textContent=data.length;
  const tbody=document.getElementById('tbody');
  if(!list.length){tbody.innerHTML='<tr><td colspan="8" style="padding:28px;text-align:center;color:#9a727a">No deployments match your search.</td></tr>';return;}
  tbody.innerHTML=list.map(d=>{
    const memPct=Math.min(100,Math.round((d.mem_used/d.mem_limit)*100));
    const stoPct=Math.min(100,Math.round((d.storage_used/d.storage_limit)*100));
    const icon=d.runtime==='Python'?'PY':d.runtime==='Node.js'?'JS':'GO';
    const isRunning=d.status==='Running';
    return `<tr>
      <td><div class="dep"><div class="dep-icon">${icon}</div><div><div class="dep-name">${esc(d.name)}</div><div class="dep-sub">${esc(d.runtime)}</div></div></div></td>
      <td><span class="status ${d.status}"><span class="dot ${d.status}"></span>${d.status}</span></td>
      <td style="color:#9a727a">${fmtUptime(d.uptime)}</td>
      <td style="color:#9a727a">${esc(d.backup)}</td>
      <td><div class="bar"><div class="bar-top"><b>${d.mem_used} MB</b><span>/ ${d.mem_limit} MB</span></div><div class="bar-track"><div class="bar-fill" style="width:${memPct}%"></div></div></div></td>
      <td style="color:#9a727a">${d.cpu_used}% <span style="color:#6d4a52">/ ${d.cpu_limit}%</span></td>
      <td><div class="bar"><div class="bar-top"><b>${d.storage_used} MB</b><span>/ ${d.storage_limit} MB</span></div><div class="bar-track"><div class="bar-fill" style="width:${stoPct}%"></div></div></div></td>
      <td><div class="acts"><button class="btn-xs" onclick="toggleDep('${d.id}')">${isRunning?'Stop':'Start'}</button><button class="btn-xs danger" onclick="deleteDep('${d.id}')">Delete</button></div></td>
    </tr>`;
  }).join('');
}
function renderEvents(){
  const el=document.getElementById('logList');
  if(!events.length){el.innerHTML='<div class="log-empty">No activity yet</div>';return;}
  el.innerHTML=events.map(e=>`<div class="log-line"><span class="log-t">${fmtTime(e.t)}</span><span class="log-m ${esc(e.level)}">${esc(e.msg)}</span></div>`).join('');
}
function drawChart(){
  const c=document.getElementById('chart');if(!c)return;
  const dpr=window.devicePixelRatio||1,w=c.clientWidth||300,h=c.clientHeight||118;
  if(c.width!==Math.round(w*dpr)||c.height!==Math.round(h*dpr)){c.width=Math.round(w*dpr);c.height=Math.round(h*dpr);}
  const ctx=c.getContext('2d');ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,w,h);
  ctx.strokeStyle='rgba(255,45,63,.10)';ctx.lineWidth=1;
  for(let i=1;i<4;i++){const y=Math.round(h*i/4)+0.5;ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(w,y);ctx.stroke();}
  for(let i=1;i<6;i++){const x=Math.round(w*i/6)+0.5;ctx.beginPath();ctx.moveTo(x,0);ctx.lineTo(x,h);ctx.stroke();}
  const series=(arr,stroke,fill)=>{
    if(arr.length<2)return;
    const step=w/Math.max(arr.length-1,1);
    const pt=(v,i)=>({x:i*step,y:h-(v/100)*h*0.88-h*0.06});
    ctx.beginPath();arr.forEach((v,i)=>{const p=pt(v,i);i?ctx.lineTo(p.x,p.y):ctx.moveTo(p.x,p.y);});
    ctx.strokeStyle=stroke;ctx.lineWidth=1.7;ctx.lineJoin='round';ctx.shadowColor=stroke;ctx.shadowBlur=10;ctx.stroke();ctx.shadowBlur=0;
    const last=pt(arr[arr.length-1],arr.length-1);ctx.lineTo(last.x,h);ctx.lineTo(0,h);ctx.closePath();ctx.fillStyle=fill;ctx.fill();
  };
  series(hist.cpu,'#ff2d3f','rgba(255,45,63,.13)');
  series(hist.mem,'#00e6a0','rgba(0,230,160,.10)');
}
async function createDep(){
  const payload={name:(document.getElementById('mName').value||'').trim()||'new-app',runtime:document.getElementById('mRuntime').value,mem_limit:Number(document.getElementById('mMem').value),cpu_limit:Number(document.getElementById('mCpu').value),storage_limit:Number(document.getElementById('mStorage').value)};
  try{
    const res=await fetch('/api/deployments',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    if(!res.ok)throw new Error('deploy failed');
    toast(`Deployed "${payload.name}"`,'success');
  }catch(err){toast('Deployment failed','danger');}
  document.getElementById('mName').value='';closeModal();load();
}
async function toggleDep(id){
  try{
    await fetch(`/api/deployments/${id}/toggle`,{method:'POST'});
    const dep=data.find(d=>d.id===id);
    if(dep)toast(`${dep.name} → ${dep.status==='Running'?'Suspended':'Running'}`);
  }catch(err){toast('Toggle failed','danger');}
  load();
}
async function deleteDep(id){
  const dep=data.find(d=>d.id===id);
  if(dep&&!confirm(`Delete deployment "${dep.name}"?`))return;
  try{await fetch(`/api/deployments/${id}`,{method:'DELETE'});toast('Deployment deleted','danger');}catch(err){toast('Delete failed','danger');}
  load();
}
window.addEventListener('resize',drawChart);load();setInterval(load,2000);
</script>
</body>
</html>"""


@app.route("/")
def index():
    return render_template_string(HTML)


@app.route("/health")
def health():
    return jsonify({"ok": True, "deployments": len(deployments)})


@app.route("/api/deployments", methods=["GET"])
def get_deps():
    now = time.time()
    out = []
    with STATE_LOCK:
        for d in deployments:
            if d["status"] == "Running":
                d["mem_used"] = _clamp(d["mem_used"] + random.randint(-10, 12), 12, d["mem_limit"])
                d["cpu_used"] = _clamp(d["cpu_used"] + random.randint(-2, 3), 1, d["cpu_limit"])
                if random.random() < 0.2:
                    d["storage_used"] = min(d["storage_limit"], d["storage_used"] + random.randint(1, 4))
            item = dict(d)
            item["uptime"] = int(now - d["started_at"]) if d["status"] == "Running" and d["started_at"] else 0
            out.append(item)
    return jsonify(out)


@app.route("/api/deployments", methods=["POST"])
def add_dep():
    body = request.get_json(silent=True) or {}
    name = str(body.get("name") or "app").strip()[:32] or "app"
    runtime = body.get("runtime", "Python")
    if runtime not in ("Python", "Node.js", "Go"):
        runtime = "Python"
    try:
        mem_limit = _clamp(int(body.get("mem_limit", 512)), 128, 8192)
        cpu_limit = _clamp(int(body.get("cpu_limit", 50)), 5, 100)
        storage_limit = _clamp(int(body.get("storage_limit", 1024)), 128, 16384)
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid resource values"}), 400

    dep = {
        "id": f"axc-{int(time.time() * 1000)}",
        "name": name,
        "runtime": runtime,
        "status": "Running",
        "started_at": time.time(),
        "backup": "just now",
        "mem_used": min(64, mem_limit),
        "mem_limit": mem_limit,
        "cpu_used": min(5, cpu_limit),
        "cpu_limit": cpu_limit,
        "storage_used": 24,
        "storage_limit": storage_limit,
    }
    with STATE_LOCK:
        deployments.append(dep)
        log_event(f"Deployment '{name}' deployed ({runtime})", "success")
        save_state()
    return jsonify(dep), 201


@app.route("/api/deployments/<dep_id>/toggle", methods=["POST"])
def toggle_dep(dep_id):
    with STATE_LOCK:
        for d in deployments:
            if d["id"] == dep_id:
                if d["status"] == "Running":
                    d["status"] = "Suspended"
                    d["started_at"] = None
                    d["mem_used"] = 0
                    d["cpu_used"] = 0
                    log_event(f"Deployment '{d['name']}' suspended", "warn")
                else:
                    d["status"] = "Running"
                    d["started_at"] = time.time()
                    d["mem_used"] = min(84, d["mem_limit"])
                    d["cpu_used"] = min(6, d["cpu_limit"])
                    log_event(f"Deployment '{d['name']}' started", "success")
                save_state()
                return jsonify(d)
    return jsonify({"error": "Not found"}), 404


@app.route("/api/deployments/<dep_id>", methods=["DELETE"])
def delete_dep(dep_id):
    global deployments
    with STATE_LOCK:
        target = next((d for d in deployments if d["id"] == dep_id), None)
        if not target:
            return jsonify({"error": "Not found"}), 404
        deployments = [d for d in deployments if d["id"] != dep_id]
        log_event(f"Deployment '{target['name']}' deleted", "danger")
        save_state()
    return jsonify({"ok": True})


@app.route("/api/events", methods=["GET"])
def get_events():
    with STATE_LOCK:
        return jsonify(list(events))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
