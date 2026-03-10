#!/usr/bin/env python3
import asyncio
import json
import logging
import mimetypes
import re
import socket
import time
from pathlib import Path

from aiohttp import web

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CONFIG
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
COLS = 6
ROWS = 7
PORT = 9200
HOST_BIND = "0.0.0.0"

# How many seconds in the future we schedule "play" so clients can buffer & align
PLAY_START_DELAY_SEC = 6.0

UPLOAD_DIR = Path("./uploads")
UPLOAD_DIR.mkdir(exist_ok=True)

TITLE = f"Bad Apple, but on {COLS*ROWS} Betterspace tablets"
TOTAL = COLS * ROWS

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s │ %(levelname)-7s │ %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("videowall")

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# STATE
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
clients = {}     # "1A" -> ws
controls = set() # ws set

video_source = None          # {"stype": "...", "url": "..."}
playback_active = False
playback_start = 0.0


def label(c, r):
    return f"{c+1}{chr(65+r)}"


def valid_positions():
    return {label(c, r) for r in range(ROWS) for c in range(COLS)}


def grid_state():
    return {label(c, r): (label(c, r) in clients) for r in range(ROWS) for c in range(COLS)}


def get_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


async def ws_send(ws, obj) -> bool:
    try:
        await ws.send_str(json.dumps(obj))
        return True
    except Exception:
        return False


async def broadcast_controls(obj):
    if not controls:
        return
    ws_list = list(controls)
    results = await asyncio.gather(
        *(ws_send(ws, obj) for ws in ws_list),
        return_exceptions=True,
    )
    for ws, ok in zip(ws_list, results):
        if not ok or isinstance(ok, Exception):
            controls.discard(ws)


async def broadcast_clients(obj):
    if not clients:
        return
    items = list(clients.items())
    results = await asyncio.gather(
        *(ws_send(ws, obj) for _, ws in items),
        return_exceptions=True,
    )
    for (pos, _ws), ok in zip(items, results):
        if not ok or isinstance(ok, Exception):
            clients.pop(pos, None)


async def broadcast_state():
    msg = {"type": "state", "clients": grid_state()}
    await broadcast_controls(msg)
    await broadcast_clients(msg)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# HTML / CSS
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _apply_tokens(html: str) -> str:
    return (
        html
        .replace("__TITLE__", TITLE)
        .replace("__COLS__", str(COLS))
        .replace("__ROWS__", str(ROWS))
        .replace("__TOTAL__", str(TOTAL))
    )


def control_html():
    html = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Control — __TITLE__</title>
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&display=swap');

*,*::before,*::after{margin:0;padding:0;box-sizing:border-box}

:root{
  --bg:#000;--fg:#fff;--muted:#666;--subtle:#1a1a1a;--border:#282828;
  --radius:12px;--glass:rgba(255,255,255,.04);
}

html{font-size:15px}
body{background:var(--bg);color:var(--fg);font-family:'Inter',system-ui,-apple-system,sans-serif;
  min-height:100vh;display:flex;flex-direction:column;align-items:center;padding:40px 20px 60px;
  -webkit-font-smoothing:antialiased}

::selection{background:#fff;color:#000}
::-webkit-scrollbar{width:6px;background:transparent}
::-webkit-scrollbar-thumb{background:#333;border-radius:3px}

/* ── Header ─────────────────────────────── */
.header{text-align:center;margin-bottom:48px}
.header h1{font-size:clamp(1rem,2.5vw,1.3rem);font-weight:300;letter-spacing:.35em;text-transform:uppercase;margin-bottom:8px}
.header .sub{font-size:.75rem;color:var(--muted);letter-spacing:.15em;text-transform:uppercase}

/* ── Cards ──────────────────────────────── */
.card{width:100%;max-width:640px;background:var(--glass);border:1px solid var(--border);
  border-radius:var(--radius);padding:28px 28px 24px;margin-bottom:20px;
  backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px)}
.card-label{font-size:.6rem;font-weight:600;letter-spacing:.25em;text-transform:uppercase;
  color:var(--muted);margin-bottom:18px;display:flex;align-items:center;gap:10px}
.card-label::after{content:'';flex:1;height:1px;background:var(--border)}

/* ── Inputs ─────────────────────────────── */
.field{display:flex;gap:10px;margin-bottom:12px}
.field input[type=text]{flex:1;background:transparent;border:1px solid var(--border);
  border-radius:8px;padding:12px 16px;color:#fff;font-family:inherit;font-size:.85rem;
  transition:border-color .2s}
.field input[type=text]::placeholder{color:#444}
.field input[type=text]:focus{border-color:#555;outline:none}

/* ── Buttons ────────────────────────────── */
.btn{background:transparent;border:1px solid var(--border);border-radius:8px;
  padding:12px 24px;color:#fff;font-family:inherit;font-size:.75rem;font-weight:500;
  letter-spacing:.12em;text-transform:uppercase;cursor:pointer;
  transition:all .25s ease;white-space:nowrap;user-select:none}
.btn:hover{background:#fff;color:#000;border-color:#fff}
.btn:active{transform:scale(.97)}
.btn:disabled{border-color:#1a1a1a;color:#333;cursor:not-allowed;pointer-events:none}

.btn-primary{background:#fff;color:#000;border-color:#fff;font-weight:600}
.btn-primary:hover{background:transparent;color:#fff}
.btn-primary:disabled{background:#1a1a1a;border-color:#1a1a1a;color:#333}

.btn-large{padding:18px 52px;font-size:.9rem;letter-spacing:.2em;border-radius:10px}

/* ── Upload row ─────────────────────────── */
.upload-row{display:flex;align-items:center;gap:14px;padding-top:14px;
  border-top:1px solid var(--border);margin-top:4px}
.upload-stat{font-size:.75rem;color:var(--muted)}

/* ── Status pill ────────────────────────── */
.source-pill{display:inline-flex;align-items:center;gap:8px;margin-top:16px;
  padding:8px 16px;border-radius:20px;font-size:.7rem;letter-spacing:.08em;
  background:var(--subtle);color:var(--muted);transition:all .3s}
.source-pill.active{background:rgba(255,255,255,.08);color:#fff}
.source-pill .dot{width:6px;height:6px;border-radius:50%;background:var(--muted);transition:background .3s}
.source-pill.active .dot{background:#fff}

/* ── Grid ───────────────────────────────── */
.grid-wrap{display:flex;justify-content:center;margin-bottom:14px}
.grid{display:inline-grid;gap:3px}
.gcell{width:32px;height:32px;border-radius:6px;display:flex;align-items:center;justify-content:center;
  font-size:.55rem;font-weight:500;letter-spacing:.05em;color:#333;
  background:var(--subtle);border:1px solid var(--border);transition:all .3s}
.gcell.on{background:#fff;color:#000;border-color:#fff;font-weight:700}
.conn-stat{text-align:center;font-size:.7rem;color:var(--muted);letter-spacing:.1em}

/* ── Playback ───────────────────────────── */
.playback-row{display:flex;justify-content:center;gap:16px}

/* ── Log ────────────────────────────────── */
.log{max-height:160px;overflow-y:auto;font-size:.7rem;color:#444;
  font-family:'SF Mono',ui-monospace,'Cascadia Code',monospace;line-height:1.8}
.log div{border-bottom:1px solid rgba(255,255,255,.03);padding:2px 0}
.log .ts{color:#333;margin-right:8px}
</style>
</head><body>

<div class="header">
  <h1>__TITLE__</h1>
  <div class="sub">Control Panel OLD</div>
</div>

<!-- SOURCE -->
<div class="card">
  <div class="card-label">Video Source</div>

  <div class="field">
    <input type="text" id="vu" placeholder="Direct URL  ·  /uploads/file.mp4">
    <button class="btn" onclick="sendSrc('url', document.getElementById('vu').value)">Set</button>
  </div>

  <div class="upload-row">
    <button class="btn" onclick="document.getElementById('fu').click()">Upload MP4</button>
    <input type="file" id="fu" style="display:none" accept="video/mp4,video/webm,video/quicktime,.mp4,.webm,.mov">
    <span class="upload-stat" id="up-stat"></span>
  </div>

  <div style="text-align:center">
    <div class="source-pill" id="src-stat">
      <span class="dot"></span>
      <span>No source</span>
    </div>
  </div>
</div>

<!-- GRID -->
<div class="card">
  <div class="card-label">Device Grid</div>
  <div class="grid-wrap"><div class="grid" id="grid"></div></div>
  <div class="conn-stat" id="conn-stat">—</div>
</div>

<!-- PLAYBACK -->
<div class="card">
  <div class="card-label">Playback</div>
  <div class="playback-row">
    <button class="btn btn-primary btn-large" id="btn-play" disabled onclick="sendCmd('play')">Play</button>
    <button class="btn btn-large" id="btn-stop" disabled onclick="sendCmd('stop')">Stop</button>
  </div>
</div>

<!-- LOG -->
<div class="card">
  <div class="card-label">Event Log</div>
  <div class="log" id="log"></div>
</div>

<script>
const C=__COLS__, R=__ROWS__, T=__TOTAL__;
let ws, src=null, playing=false;

function logm(m) {
    const d = document.getElementById('log');
    const t = new Date().toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit',second:'2-digit'});
    d.innerHTML += '<div><span class="ts">' + t + '</span>' + m + '</div>';
    d.scrollTop = d.scrollHeight;
}

function initGrid() {
    const g = document.getElementById('grid');
    g.style.gridTemplateColumns = 'repeat(' + C + ', 1fr)';
    g.innerHTML = '';
    for(let r=0; r<R; r++) {
        const rowL = String.fromCharCode(65+r);
        for(let c=0; c<C; c++) {
            const id = (c+1)+rowL;
            g.innerHTML += '<div class="gcell" id="c-'+id+'">'+id+'</div>';
        }
    }
}

function updateUI(state) {
    let count = 0;
    for(const [id, connected] of Object.entries(state)) {
        const el = document.getElementById('c-'+id);
        if(el) {
            el.className = connected ? 'gcell on' : 'gcell';
            if(connected) count++;
        }
    }
    document.getElementById('conn-stat').innerText = count + ' / ' + T + ' connected';

    const pill = document.getElementById('src-stat');
    if(src) {
        pill.className = 'source-pill active';
        const name = src.url.length > 50 ? '…' + src.url.slice(-45) : src.url;
        pill.innerHTML = '<span class="dot"></span><span>' + name + '</span>';
    } else {
        pill.className = 'source-pill';
        pill.innerHTML = '<span class="dot"></span><span>No source</span>';
    }

    document.getElementById('btn-play').disabled = !src || playing;
    document.getElementById('btn-stop').disabled = !playing;
}

function waitForSocket(cb) {
    if (ws && ws.readyState === WebSocket.OPEN) return cb();
    logm("Waiting for socket…");
    const i = setInterval(function() {
        if (ws && ws.readyState === WebSocket.OPEN) { clearInterval(i); cb(); }
    }, 100);
}

function sendSrc(type, url) {
    if(!url) return;
    waitForSocket(function() {
        ws.send(JSON.stringify({type: 'set_source', stype: type, url: url}));
        logm("Source set: " + url);
    });
}

function sendCmd(cmd) {
    waitForSocket(function() {
        ws.send(JSON.stringify({type: cmd}));
    });
}

document.getElementById('fu').onchange = async function(e) {
    const f = e.target.files[0];
    if(!f) return;
    const stat = document.getElementById('up-stat');
    stat.innerText = "Uploading…";
    const fd = new FormData();
    fd.append('file', f);

    try {
        const r = await fetch('/upload', {method:'POST', body:fd});
        const j = await r.json();
        if(j.ok) {
            stat.innerText = "Done ✓";
            logm("Upload OK → " + j.url);
            sendSrc('url', j.url);
        } else {
            stat.innerText = "Error";
            logm("Upload fail: " + j.error);
        }
    } catch(err) {
        stat.innerText = "Failed";
        logm("Upload error: " + err);
    }
};

function connect() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const hostFixed = (location.hostname === '0.0.0.0') ? '127.0.0.1:'+location.port : location.host;

    ws = new WebSocket(proto + '://' + hostFixed + '/ws/control');
    ws.onopen = function() { logm("Connected"); };
    ws.onclose = function() { logm("Disconnected — retrying…"); setTimeout(connect, 1000); };
    ws.onmessage = function(e) {
        const m = JSON.parse(e.data);
        if(m.type === 'init' || m.type === 'state') updateUI(m.clients);
        if(m.type === 'init' && m.source) { src = m.source; playing = m.playing; updateUI(m.clients); }
        if(m.type === 'source_set') { src = m.source; updateUI(m.clients || {}); }
        if(m.type === 'playback') { playing = m.playing; updateUI(m.clients || {}); }
        if(m.type === 'client_status') {
            logm('[' + m.id + '] ' + m.msg);
            var el = document.getElementById('c-'+m.id);
            if(el) {
                el.title = m.msg;
                // Color code: green=playing, yellow=buffered, red=error
                if(m.msg.indexOf('playing') >= 0) el.style.boxShadow = 'inset 0 0 0 2px #0f0';
                else if(m.msg.indexOf('buffered') >= 0) el.style.boxShadow = 'inset 0 0 0 2px #ff0';
                else if(m.msg.indexOf('ERROR') >= 0 || m.msg.indexOf('failed') >= 0) el.style.boxShadow = 'inset 0 0 0 2px #f00';
                else el.style.boxShadow = '';
            }
        }
    };
}

initGrid();
connect();
</script></body></html>
"""
    return _apply_tokens(html)


def client_html():
    html = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>__TITLE__</title>
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&display=swap');

*,*::before,*::after{margin:0;padding:0;box-sizing:border-box}

:root{--bg:#000;--fg:#fff;--muted:#555;--border:#282828;--subtle:#111;--radius:14px}

html,body{width:100%;height:100%;overflow:hidden;background:var(--bg);color:var(--fg);
  font-family:'Inter',system-ui,-apple-system,sans-serif;-webkit-font-smoothing:antialiased}

::selection{background:#fff;color:#000}

/* ── Setup Screen ───────────────────────── */
#setup{width:100%;height:100%;display:flex;flex-direction:column;align-items:center;
  justify-content:center;padding:30px;text-align:center}

.setup-title{font-size:clamp(.7rem,2vw,1rem);font-weight:300;letter-spacing:.4em;
  text-transform:uppercase;margin-bottom:8px}
.setup-sub{font-size:.7rem;color:var(--muted);letter-spacing:.15em;text-transform:uppercase;
  margin-bottom:40px}

.grid{display:inline-grid;gap:6px}
.cell{width:clamp(56px,14vw,80px);height:clamp(56px,14vw,80px);border-radius:var(--radius);
  display:flex;align-items:center;justify-content:center;font-size:clamp(.7rem,2vw,.9rem);
  font-weight:500;letter-spacing:.08em;color:var(--muted);
  background:var(--subtle);border:1.5px solid var(--border);
  cursor:pointer;transition:all .3s ease;user-select:none;
  -webkit-tap-highlight-color:transparent}
.cell:active{transform:scale(.93)}
.cell.free:hover{background:rgba(255,255,255,.06);border-color:#444;color:#aaa}
.cell.taken{background:rgba(255,255,255,.04);border-color:#222;color:#2a2a2a;
  cursor:not-allowed;pointer-events:none}
.cell.taken::after{content:'';position:absolute;width:8px;height:8px;border-radius:50%;
  background:#333}

.conn-info{margin-top:32px;font-size:.65rem;color:#333;letter-spacing:.15em;text-transform:uppercase}

/* ── Stage ──────────────────────────────── */
#stage{display:none;width:100vw;height:100vh;background:#000;position:relative;overflow:hidden}

#lbl{font-size:min(25vw,25vh);font-weight:200;color:rgba(255,255,255,.04);
  position:absolute;top:50%;left:50%;transform:translate(-50%,-50%);z-index:1;
  letter-spacing:.15em;user-select:none;font-family:'Inter',sans-serif}

#video-layer{position:absolute;top:0;left:0;width:100%;height:100%;z-index:2}

#syncstat{position:absolute;left:12px;bottom:12px;font-size:10px;color:rgba(255,255,255,.15);
  z-index:3;font-family:'SF Mono',ui-monospace,monospace;letter-spacing:.03em}
</style></head><body>

<div id="setup">
    <div class="setup-title">__TITLE__</div>
    <div class="setup-sub">Select your position</div>
    <div id="grid" class="grid"></div>
    <div class="conn-info" id="conn-info">Connecting…</div>
</div>

<div id="stage">
    <div id="lbl"></div>
    <div id="video-layer"></div>
    <div id="syncstat"></div>
    <div id="audio-stat" style="position:absolute;right:12px;bottom:12px;font-size:10px;color:rgba(255,255,255,.15);
      z-index:3;font-family:'SF Mono',ui-monospace,monospace;letter-spacing:.03em"></div>
    <div id="unmute-btn" style="display:none;position:absolute;bottom:20px;right:20px;z-index:10;
      background:rgba(255,255,255,.12);backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);
      border:1px solid rgba(255,255,255,.2);border-radius:10px;padding:10px 18px;
      font-size:.7rem;letter-spacing:.1em;text-transform:uppercase;color:#fff;
      cursor:pointer;font-family:'Inter',sans-serif;user-select:none;
      -webkit-tap-highlight-color:transparent" onclick="forceUnmute()">
      ♪ Tap for Sound
    </div>
</div>

<script>
const C=__COLS__, R=__ROWS__;

let ws, myId=null, clients={};
let serverOffsetMs = 0;
let syncSamples = [];
let syncing = false;

let currentVideoEl = null;
let prepared = null;
let pendingStartTimer = null;
let audioUnlocked = false;

// High-precision timing base (set once at load)
var perfTimeBase = performance.now();
var perfDateBase = Date.now();
function preciseNowMs() {
    return perfDateBase + (performance.now() - perfTimeBase);
}

function clientNowMs() { return preciseNowMs(); }
function serverNowMs() { return clientNowMs() + serverOffsetMs; }

/* ── Audio Unlock (call on user gesture) ── */
function unlockAudio() {
    if(audioUnlocked) return;
    // Create & resume AudioContext to unlock audio on this page
    try {
        var ctx = new (window.AudioContext || window.webkitAudioContext)();
        var osc = ctx.createOscillator();
        var gain = ctx.createGain();
        gain.gain.value = 0; // silent
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(0);
        osc.stop(ctx.currentTime + 0.001);
        ctx.resume();
        // Keep reference so GC doesn't kill it
        window.__audioCtx = ctx;
    } catch(e) {}
    audioUnlocked = true;
}

function median(arr) {
    const a = arr.slice().sort(function(x,y){return x-y});
    const m = Math.floor(a.length/2);
    return a.length % 2 ? a[m] : (a[m-1]+a[m])/2;
}

function setSyncText(t) {
    const el = document.getElementById('syncstat');
    if(el) el.innerText = t;
}

/* ── Grid ───────────────────────────────── */
function buildGrid() {
    const g = document.getElementById('grid');
    g.style.gridTemplateColumns = 'repeat(' + C + ', 1fr)';
    g.innerHTML = '';
    for(let r=0; r<R; r++) {
        const rowL = String.fromCharCode(65+r);
        for(let c=0; c<C; c++) {
            const id = (c+1)+rowL;
            const d = document.createElement('div');
            d.className = 'cell free';
            d.innerText = id;
            d.id = 'c-'+id;
            d.style.position = 'relative';
            d.onclick = function() { register(id); };
            g.appendChild(d);
        }
    }
    refreshGrid();
}

function refreshGrid() {
    let count = 0, total = 0;
    for(const [id, taken] of Object.entries(clients)) {
        total++;
        if(taken) count++;
        const el = document.getElementById('c-'+id);
        if(el) el.className = taken ? 'cell taken' : 'cell free';
    }
    const info = document.getElementById('conn-info');
    if(info) info.innerText = count + ' / ' + total + ' connected';
}

function register(id) {
    if(!ws || ws.readyState !== WebSocket.OPEN) return;
    unlockAudio();
    ws.send(JSON.stringify({type: 'register', id: id}));
}

/* ── Fullscreen helper ──────────────────── */
var fullscreenActive = false;

function tryFullscreen() {
    const el = document.documentElement;
    var rfs = el.requestFullscreen || el.webkitRequestFullscreen || el.mozRequestFullScreen || el.msRequestFullscreen;
    if(rfs) {
        try {
            var p = rfs.call(el);
            if(p && p.then) p.then(function(){ fullscreenActive = true; }).catch(function(){});
            else fullscreenActive = true;
        } catch(e) {}
    }
    // Lock to landscape if possible
    try {
        if(screen.orientation && screen.orientation.lock) {
            screen.orientation.lock('landscape').catch(function(){});
        }
    } catch(e) {}
}

function showStage(id) {
    document.getElementById('setup').style.display = 'none';
    document.getElementById('stage').style.display = 'block';
    document.getElementById('lbl').innerText = id;
    // Always triggered by user tap on grid cell → fullscreen works
    tryFullscreen();
}

function hardStopPlayback() {
    if(pendingStartTimer) {
        clearTimeout(pendingStartTimer);
        pendingStartTimer = null;
    }
    stopAudioCycling();
    var ctr = document.getElementById('video-layer');
    ctr.innerHTML = '';
    currentVideoEl = null;
    prepared = null;
    videoReady = false;
    playbackStarted = false;
    document.getElementById('unmute-btn').style.display = 'none';
}

function reset() {
    myId = null;
    videoReady = false;
    playbackStarted = false;
    hardStopPlayback();
    stopAudioCycling();
    document.getElementById('stage').style.display = 'none';
    document.getElementById('setup').style.display = 'flex';
    // Exit fullscreen
    fullscreenActive = false;
    var efs = document.exitFullscreen || document.webkitExitFullscreen || document.mozCancelFullScreen || document.msExitFullscreen;
    if(efs) try { efs.call(document); } catch(e) {}
}

function calcTransformStyle() {
    var match = myId.match(/(\d+)([A-Z])/);
    if (!match) return null;
    var col = parseInt(match[1]) - 1;
    var row = match[2].charCodeAt(0) - 65;

    var w = C * 100;
    var h = R * 100;
    var x = -(col * 100);
    var y = -(row * 100);

    return 'position:absolute;width:'+w+'vw;height:'+h+'vh;left:'+x+'vw;top:'+y+'vh;object-fit:fill;pointer-events:none;';
}

/* ── Video (MP4 only) ───────────────────── */
var videoReady = false;
var playbackStarted = false;

function logStatus(msg) {
    setSyncText(msg);
    console.log('[VW ' + (myId||'?') + '] ' + msg);
    // Report status to server for debugging
    if(ws && ws.readyState === WebSocket.OPEN) {
        try { ws.send(JSON.stringify({type:'status', id:myId, msg:msg})); } catch(e){}
    }
}

function prepareVideo(type, url, seek) {
    if(!myId) return;
    var style = calcTransformStyle();
    if(!style) return;

    // If already prepared with same URL, don't destroy - just re-seek
    if(currentVideoEl && prepared && prepared.url === url) {
        prepared.seek = seek;
        try { currentVideoEl.currentTime = seek; } catch(e) {}
        logStatus('reuse existing · ready=' + videoReady + ' · rs=' + currentVideoEl.readyState);
        return;
    }

    var ctr = document.getElementById('video-layer');
    ctr.innerHTML = '';
    videoReady = false;
    playbackStarted = false;

    prepared = {stype:type, url:url, seek:seek};

    var v = document.createElement('video');
    v.style.cssText = style;
    v.autoplay = false;
    v.playsInline = true;
    v.muted = true;
    v.volume = 1.0;
    v.preload = 'auto';
    v.setAttribute('playsinline','');
    v.setAttribute('webkit-playsinline','');
    // Set src BEFORE appending to DOM (fixes some mobile browsers)
    v.src = url;
    ctr.appendChild(v);
    currentVideoEl = v;

    logStatus('preparing ' + url.split('/').pop());

    v.addEventListener('canplay', function() {
        videoReady = true;
        if(!playbackStarted) {
            try {
                v.pause();
                v.currentTime = seek;
            } catch(e) {}
            logStatus('buffered ✓ offset ' + Math.round(serverOffsetMs) + 'ms');
        } else {
            logStatus('buffered ✓ (already playing)');
        }
    }, {once:true});

    v.addEventListener('error', function(e) {
        var code = v.error ? v.error.code : '?';
        var msg = v.error ? v.error.message : 'unknown';
        logStatus('VIDEO ERROR code=' + code + ' ' + msg);
    });

    v.addEventListener('stalled', function() {
        if(!playbackStarted) logStatus('stalled (network slow?)');
    });

    // Force browser to start downloading
    v.load();
    // Muted play() is the best way to force mobile browsers to buffer
    var playPromise = v.play();
    if(playPromise && playPromise.catch) {
        playPromise.catch(function(e) {
            logStatus('preload-play: ' + e.message);
            // Not critical — startPreparedPlayback will call play() again
            try { v.pause(); } catch(ex) {}
        });
    }
}

function startPreparedPlayback() {
    if(!prepared || !currentVideoEl) {
        logStatus('nothing prepared!');
        return;
    }
    playbackStarted = true;
    var v = currentVideoEl;

    logStatus('starting playback · ready=' + videoReady + ' · rs=' + v.readyState);

    // Seek to start
    try { v.currentTime = prepared.seek || 0; } catch(e) {}

    // If video never started loading, force it now
    if(v.readyState === 0) {
        logStatus('readyState=0, reloading src…');
        v.src = prepared.url;
        v.load();
    }

    // Always start muted - audio cycling will handle unmuting
    v.muted = true;
    v.volume = 1.0;
    var playPromise = v.play();
    if(playPromise && playPromise.then) {
        playPromise.then(function() {
            logStatus('playing ✓ (audio cycling active)');
            document.getElementById('unmute-btn').style.display = 'none';
        }).catch(function(e) {
            logStatus('play failed: ' + e.message + ' · retrying…');
            try {
                v.src = prepared.url;
                v.load();
                v.muted = true;
                var retry = v.play();
                if(retry && retry.catch) retry.catch(function(e2) {
                    logStatus('retry also failed: ' + e2.message);
                });
            } catch(ex) {}
            document.getElementById('unmute-btn').style.display = 'block';
        });
    }
}

function forceUnmute() {
    unlockAudio();
    document.getElementById('unmute-btn').style.display = 'none';
}

/* ── Audio Cycling (one tablet at a time, 5s each) ── */
var audioCycleInterval = null;
var playbackStartServerMs = 0;
var AUDIO_SLOT_SEC = 5;

function getMyAudioIndex() {
    if(!myId) return -1;
    var match = myId.match(/(\d+)([A-Z])/);
    if(!match) return -1;
    var col = parseInt(match[1]) - 1;
    var row = match[2].charCodeAt(0) - 65;
    return row * C + col;  // row-major: 1A=0, 2A=1, ..., 6A=5, 1B=6, ...
}

function startAudioCycling(serverStartMs) {
    playbackStartServerMs = serverStartMs;
    stopAudioCycling();

    var myIdx = getMyAudioIndex();
    if(myIdx < 0) return;
    var total = C * R;

    var audioEl = document.getElementById('audio-stat');

    audioCycleInterval = setInterval(function() {
        if(!currentVideoEl || !playbackStarted) return;
        var elapsed = (serverNowMs() - playbackStartServerMs) / 1000;
        if(elapsed < 0) elapsed = 0;
        var slot = Math.floor(elapsed / AUDIO_SLOT_SEC) % total;

        if(slot === myIdx) {
            if(currentVideoEl.muted) {
                try {
                    currentVideoEl.muted = false;
                    currentVideoEl.volume = 1.0;
                } catch(e) {}
            }
            if(audioEl) audioEl.innerText = '♪ MY TURN';
        } else {
            if(!currentVideoEl.muted) {
                try { currentVideoEl.muted = true; } catch(e) {}
            }
            // Show which position has audio
            var slotRow = Math.floor(slot / C);
            var slotCol = slot % C;
            var slotId = (slotCol+1) + String.fromCharCode(65+slotRow);
            if(audioEl) audioEl.innerText = '♪ ' + slotId;
        }
    }, 150);
}

function stopAudioCycling() {
    if(audioCycleInterval) {
        clearInterval(audioCycleInterval);
        audioCycleInterval = null;
    }
    var audioEl = document.getElementById('audio-stat');
    if(audioEl) audioEl.innerText = '';
}

function scheduleStartAt(serverStartAtMs) {
    var nowS = serverNowMs();
    var delay = Math.max(0, serverStartAtMs - nowS);

    setSyncText('offset ' + Math.round(serverOffsetMs) + 'ms · start in ' + Math.round(delay) + 'ms');

    if(pendingStartTimer) {
        clearTimeout(pendingStartTimer);
        pendingStartTimer = null;
    }

    pendingStartTimer = setTimeout(function() {
        pendingStartTimer = null;
        startPreparedPlayback();
    }, delay);
}

/* ── Time Sync (high precision) ───────────── */
function doTimeSync(sampleCount) {
    if(!sampleCount) sampleCount = 21;
    if(!ws || ws.readyState !== WebSocket.OPEN) return;
    if(syncing) return;
    syncing = true;
    syncSamples = [];
    var sent = 0;

    var sendOne = function() {
        // Use performance.now() for precise RTT, but send Date.now() compatible value
        var t0 = preciseNowMs();
        ws.send(JSON.stringify({type:'sync_req', t0: t0}));
        sent++;
        if(sent < sampleCount) {
            setTimeout(sendOne, 50);
        }
    };

    sendOne();

    setTimeout(function() {
        if(syncSamples.length >= 5) {
            // Sort by RTT, keep only the best 50% (lowest RTT = most accurate)
            syncSamples.sort(function(a,b){ return a.rtt - b.rtt; });
            var bestHalf = syncSamples.slice(0, Math.ceil(syncSamples.length * 0.5));
            var offsets = bestHalf.map(function(s){ return s.offset; });
            serverOffsetMs = median(offsets);
            var bestRtt = Math.round(bestHalf[0].rtt);
            setSyncText('offset ' + Math.round(serverOffsetMs) + 'ms · rtt ' + bestRtt + 'ms (' + syncSamples.length + '/' + sampleCount + ')');
        } else if(syncSamples.length > 0) {
            var offsets = syncSamples.map(function(s){ return s.offset; });
            serverOffsetMs = median(offsets);
            setSyncText('offset ' + Math.round(serverOffsetMs) + 'ms (low samples)');
        } else {
            setSyncText('sync failed');
        }
        syncing = false;
    }, 50 * sampleCount + 400);
}

/* ── WebSocket ──────────────────────────── */
var syncInterval = null;

function connect() {
    var proto = location.protocol === 'https:' ? 'wss' : 'ws';
    var hostFixed = (location.hostname === '0.0.0.0') ? '127.0.0.1:'+location.port : location.host;

    ws = new WebSocket(proto + '://' + hostFixed + '/ws/client');
    ws.onopen = function() {
        // High-precision time sync: 21 samples initial, 13 every 10s
        doTimeSync(21);
        if(syncInterval) clearInterval(syncInterval);
        syncInterval = setInterval(function(){ doTimeSync(13); }, 10000);
    };

    ws.onmessage = function(e) {
        var m = JSON.parse(e.data);

        if(m.type === 'init' || m.type === 'state') {
            clients = m.clients;
            refreshGrid();
        }

        if(m.type === 'registered') {
            myId = m.id;
            showStage(myId);
        }

        if(m.type === 'replaced') reset();

        // time sync reply (high precision)
        if(m.type === 'sync_res') {
            var t3 = preciseNowMs();
            var t0 = m.t0;
            var serverMs = m.server_ms;
            var rtt = t3 - t0;
            var offset = serverMs - (t0 + rtt / 2);
            // Only accept low-RTT samples for accuracy
            if(rtt < 80) {
                syncSamples.push({offset: offset, rtt: rtt});
            }
            return;
        }

        // preload/prepare
        if(m.type === 'prepare') {
            prepareVideo(m.stype, m.url, 0);
        }

        // synced play
        if(m.type === 'play') {
            var seek = (typeof m.seek === 'number') ? m.seek : 0;
            // Only re-prepare if source changed or nothing prepared
            if(!prepared || prepared.url !== m.url) {
                prepareVideo(m.stype, m.url, seek);
            } else if(seek > 0 && currentVideoEl) {
                prepared.seek = seek;
                try { currentVideoEl.currentTime = seek; } catch(e) {}
            }

            var startAtMs = m.start_at_ms ? m.start_at_ms : Math.round((m.start_at || 0) * 1000);
            if(startAtMs > 0) {
                scheduleStartAt(startAtMs);
                startAudioCycling(startAtMs);
            } else {
                startPreparedPlayback();
                startAudioCycling(serverNowMs());
            }
        }

        if(m.type === 'stop') {
            hardStopPlayback();
        }
    };

    ws.onclose = function() { setTimeout(connect, 1000); };
}

buildGrid();
connect();
</script></body></html>
"""
    return _apply_tokens(html)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# ROUTES
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
async def route_control(request):
    return web.Response(text=control_html(), content_type="text/html")


async def route_client(request):
    return web.Response(text=client_html(), content_type="text/html")


async def route_upload(request):
    reader = await request.multipart()
    part = await reader.next()
    if not part or part.name != "file":
        return web.json_response({"ok": False, "error": "no_file"}, status=400)

    filename = part.filename or "upload.bin"
    safe_fn = re.sub(r"[^a-zA-Z0-9.-]", "_", filename)
    path = UPLOAD_DIR / safe_fn

    size = 0
    with path.open("wb") as f:
        while True:
            chunk = await part.read_chunk()
            if not chunk:
                break
            size += len(chunk)
            f.write(chunk)

    log.info(f"File uploaded: {safe_fn} ({size} bytes)")
    return web.json_response({"ok": True, "url": f"/uploads/{safe_fn}"})


async def route_uploads(request):
    name = request.match_info["name"]
    path = (UPLOAD_DIR / name).resolve()
    if not str(path).startswith(str(UPLOAD_DIR.resolve())) or not path.exists():
        log.warning(f"  404 /uploads/{name}")
        return web.Response(status=404, text="Not Found")

    file_size = path.stat().st_size
    ct = mimetypes.guess_type(str(path))[0] or "application/octet-stream"

    range_header = request.headers.get("Range")
    peer = request.remote or "?"
    log.info(f"  GET /uploads/{name} ({file_size} bytes) from {peer} Range={range_header or 'none'}")

    # Common headers for all responses
    common_headers = {
        "Access-Control-Allow-Origin": "*",
        "Accept-Ranges": "bytes",
        "Cache-Control": "public, max-age=3600",
        "Content-Type": ct,
    }

    # Handle Range requests (critical for mobile video playback)
    range_header = request.headers.get("Range")
    if range_header:
        # Parse "bytes=START-END"
        try:
            range_spec = range_header.replace("bytes=", "").strip()
            parts = range_spec.split("-")
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if parts[1] else file_size - 1
        except (ValueError, IndexError):
            start = 0
            end = file_size - 1

        end = min(end, file_size - 1)
        length = end - start + 1

        resp = web.StreamResponse(
            status=206,
            headers={
                **common_headers,
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Content-Length": str(length),
            },
        )
        await resp.prepare(request)

        chunk_size = 256 * 1024  # 256 KB chunks
        with open(path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                to_read = min(chunk_size, remaining)
                data = f.read(to_read)
                if not data:
                    break
                await resp.write(data)
                remaining -= len(data)

        await resp.write_eof()
        return resp
    else:
        # No Range header — serve full file
        resp = web.StreamResponse(
            status=200,
            headers={
                **common_headers,
                "Content-Length": str(file_size),
            },
        )
        await resp.prepare(request)

        chunk_size = 256 * 1024
        with open(path, "rb") as f:
            while True:
                data = f.read(chunk_size)
                if not data:
                    break
                await resp.write(data)

        await resp.write_eof()
        return resp


async def ws_control(request):
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)

    controls.add(ws)
    log.info(f"Control connected ({len(controls)} total)")

    await ws_send(ws, {
        "type": "init",
        "cols": COLS, "rows": ROWS, "total": TOTAL,
        "clients": grid_state(),
        "source": video_source,
        "playing": playback_active,
    })

    try:
        async for msg in ws:
            if msg.type == web.WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue
                await process_control_msg(data)
            elif msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.ERROR):
                break
    finally:
        controls.discard(ws)
        log.info("Control disconnected")
    return ws


async def ws_client(request):
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)

    pos = None

    await ws_send(ws, {"type": "init", "cols": COLS, "rows": ROWS, "clients": grid_state()})

    try:
        async for msg in ws:
            if msg.type == web.WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue

                mtype = data.get("type")

                if mtype == "sync_req":
                    t0 = data.get("t0")
                    if isinstance(t0, (int, float)):
                        await ws_send(ws, {"type": "sync_res", "t0": t0, "server_ms": int(time.time() * 1000)})
                    continue

                if mtype == "status":
                    cid = data.get("id", pos or "?")
                    smsg = data.get("msg", "")
                    log.info(f"  [{cid}] {smsg}")
                    await broadcast_controls({"type": "client_status", "id": cid, "msg": smsg})
                    continue

                if mtype == "register":
                    new_pos = data.get("id", "")
                    if new_pos not in valid_positions():
                        continue

                    if new_pos in clients and clients[new_pos] is not ws:
                        await ws_send(clients[new_pos], {"type": "replaced"})

                    if pos and clients.get(pos) is ws:
                        clients.pop(pos, None)

                    pos = new_pos
                    clients[pos] = ws

                    log.info(f"Client registered: {pos}")
                    await ws_send(ws, {"type": "registered", "id": pos})
                    await broadcast_state()

                    if playback_active and video_source:
                        elapsed = time.time() - playback_start
                        await ws_send(ws, {
                            "type": "play",
                            "seek": max(0, elapsed),
                            "start_at": playback_start,
                            "start_at_ms": int(playback_start * 1000),
                            **video_source,
                        })

            elif msg.type in (web.WSMsgType.CLOSE, web.WSMsgType.ERROR):
                break
    finally:
        if pos and clients.get(pos) is ws:
            clients.pop(pos, None)
            await broadcast_state()

    return ws


async def process_control_msg(msg):
    global video_source, playback_active, playback_start

    t = msg.get("type")

    if t == "set_source":
        stype = msg.get("stype")
        url = msg.get("url")
        if not stype or not url:
            return

        video_source = {"stype": stype, "url": url}
        playback_active = False

        log.info(f"Source: {stype} {url}")
        await broadcast_controls({"type": "source_set", "source": video_source})

        await broadcast_clients({"type": "prepare", **video_source})

    elif t == "play":
        if not video_source:
            return

        playback_active = True
        playback_start = time.time() + PLAY_START_DELAY_SEC
        log.info(f"▶ Playback Triggered (scheduled in {PLAY_START_DELAY_SEC:.1f}s)")

        await broadcast_clients({
            "type": "play",
            "seek": 0,
            "start_at": playback_start,
            "start_at_ms": int(playback_start * 1000),
            **video_source
        })
        await broadcast_controls({"type": "playback", "playing": True})

    elif t == "stop":
        playback_active = False
        log.info("■ Stop Triggered")
        await broadcast_clients({"type": "stop"})
        await broadcast_controls({"type": "playback", "playing": False})


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# MAIN
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def make_app():
    app = web.Application(client_max_size=2 * 1024 * 1024 * 1024)

    app.router.add_get("/", route_client)
    app.router.add_get("/control", route_control)
    app.router.add_post("/upload", route_upload)
    app.router.add_get("/uploads/{name}", route_uploads)

    app.router.add_get("/ws/control", ws_control)
    app.router.add_get("/ws/client", ws_client)

    return app


if __name__ == "__main__":
    lan = get_lan_ip()
    log.info("═" * 60)
    log.info(f"  {TITLE}")
    log.info(f"  Grid: {COLS} x {ROWS} ({TOTAL} Devices)")
    log.info(f"  Open Control (local):  http://127.0.0.1:{PORT}/control")
    log.info(f"  Open Control (LAN):    http://{lan}:{PORT}/control")
    log.info(f"  Client (LAN):          http://{lan}:{PORT}/")
    log.info("═" * 60)

    web.run_app(make_app(), host=HOST_BIND, port=PORT)
