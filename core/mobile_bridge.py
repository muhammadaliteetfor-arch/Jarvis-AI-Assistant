"""Cross-device Mobile PWA Companion & PC<->Phone Bridge (Universal Clipboard, File Drop, Find My Phone, ADB)."""
import base64
import hmac
import json
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, unquote, urlparse

from core.device_control import get_pc_health, set_brightness_percent, set_volume_percent


class MobileBridge:
    """Thread-safe queue for PC -> Mobile commands and Mobile -> PC notifications."""

    def __init__(self, drops_dir, captures_dir):
        self.drops_dir = drops_dir
        self.captures_dir = captures_dir
        os.makedirs(self.drops_dir, exist_ok=True)
        os.makedirs(self.captures_dir, exist_ok=True)
        self._lock = threading.Lock()
        self._queue = []
        self._seq = 0
        self.last_seen = 0.0
        self.notifications = []

    def is_phone_connected(self, within_seconds=12.0):
        return (time.time() - self.last_seen) <= within_seconds

    def push_command(self, kind, **payload):
        with self._lock:
            self._seq += 1
            item = {"id": self._seq, "kind": kind, "ts": time.time(), **payload}
            self._queue.append(item)
            self._queue = self._queue[-25:]
            return item

    def pop_commands(self):
        with self._lock:
            self.last_seen = time.time()
            items = list(self._queue)
            self._queue.clear()
            return items

    def add_notification(self, title, body, app="Phone"):
        entry = {
            "app": (app or "Phone")[:40],
            "title": (title or "Notification")[:120],
            "body": (body or "")[:300],
            "time": time.strftime("%I:%M %p"),
        }
        with self._lock:
            self.notifications.insert(0, entry)
            self.notifications = self.notifications[:20]
        return entry


def has_adb_device():
    """Check if Android Debug Bridge has an authorized connected phone."""
    if not shutil.which("adb"):
        return False
    try:
        res = subprocess.run(
            ["adb", "devices"],
            capture_output=True, text=True, timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        lines = [ln.strip() for ln in (res.stdout or "").splitlines()[1:] if ln.strip()]
        return any(ln.endswith("\tdevice") or " device" in ln for ln in lines)
    except Exception:
        return False


def run_adb(args):
    try:
        res = subprocess.run(
            ["adb"] + list(args),
            capture_output=True, text=True, timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return res.returncode == 0, (res.stdout or res.stderr or "").strip()
    except Exception as e:
        return False, str(e)


MANIFEST_JSON = json.dumps({
    "name": "Jarvis Companion",
    "short_name": "Jarvis",
    "start_url": ".",
    "display": "standalone",
    "background_color": "#050d1a",
    "theme_color": "#27d3ff",
    "icons": [],
})

SW_JS = (
    "self.addEventListener('install', function(){ self.skipWaiting(); });\n"
    "self.addEventListener('activate', function(e){ e.waitUntil(self.clients.claim()); });\n"
)


MOBILE_PWA_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<meta name="theme-color" content="#050d1a">
<link rel="manifest" id="mf">
<title>JARVIS Companion</title>
<style>
:root{--bg:#050d1a;--panel:#08172b;--edge:#14456f;--cyan:#27d3ff;--txt:#cfeaff;--dim:#7fa4c4;--ok:#37e6a0;--err:#ff5a5a}
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--txt);margin:0;padding:12px 12px 76px}
header{display:flex;justify-content:space-between;align-items:center;padding:8px 4px 12px;border-bottom:1px solid var(--edge);margin-bottom:12px}
.brand{font-family:monospace;font-size:18px;font-weight:700;color:var(--cyan);letter-spacing:1px}
.pill{font-size:12px;padding:4px 10px;border-radius:999px;border:1px solid var(--edge);background:var(--panel);color:var(--ok)}
.tabs{position:fixed;bottom:0;left:0;right:0;display:grid;grid-template-columns:repeat(4,1fr);background:#071222;border-top:1px solid var(--edge);z-index:20}
.tab{padding:12px 4px;text-align:center;font-size:12px;color:var(--dim);cursor:pointer;border:none;background:none}
.tab.active{color:var(--cyan);font-weight:700;border-top:2px solid var(--cyan)}
.page{display:none}.page.active{display:block}
.card{background:var(--panel);border:1px solid var(--edge);border-radius:12px;padding:12px;margin-bottom:12px}
.card h3{margin:0 0 10px;font-size:13px;color:var(--cyan);letter-spacing:.6px;text-transform:uppercase}
input,select,textarea,button{font-size:15px;padding:10px 12px;border-radius:10px;border:1px solid var(--edge);background:#0a1f38;color:var(--txt);width:100%;margin:5px 0}
button{background:#0b3a5e;font-weight:600;cursor:pointer}
button:active{transform:scale(.98)}
.row{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.row3{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}
#out{white-space:pre-wrap;background:#040a14;border:1px solid var(--edge);border-radius:10px;padding:10px;min-height:68px;font-size:14px;line-height:1.45}
.stat-grid{display:grid;grid-template-columns:repeat(2,1fr);gap:8px;font-size:13px}
.stat{background:#0a1f38;border:1px solid var(--edge);border-radius:8px;padding:8px}
.stat b{color:var(--cyan);display:block;font-size:16px}
.list-item{padding:8px;border-bottom:1px solid #0f2c4a;font-size:14px;display:flex;justify-content:space-between;align-items:center;gap:8px}
.list-item:last-child{border-bottom:none}
.banner{display:none;position:fixed;inset:0;background:rgba(255,40,40,.92);color:#fff;z-index:99;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:24px}
.banner.show{display:flex}
.action-card{background:#12385a;border:1px solid var(--cyan);border-radius:10px;padding:10px;margin-bottom:10px;display:none}
a.btn-link{display:inline-block;text-align:center;background:var(--cyan);color:#04101f;padding:10px 14px;border-radius:8px;text-decoration:none;font-weight:700;margin-top:6px;width:100%}
</style>
</head>
<body>
<div id="ringBanner" class="banner">
  <h1>FIND MY PHONE</h1>
  <p>Jarvis on your PC is ringing this phone.</p>
  <button onclick="stopRing()" style="max-width:240px;background:#050d1a;color:#fff;border:2px solid #fff">STOP RINGING</button>
</div>
<header>
  <div class="brand">JARVIS HUB</div>
  <div class="pill" id="conn">Connected</div>
</header>
<div id="phoneAction" class="action-card"></div>

<!-- TAB 1: VOICE & REMOTE -->
<div id="p-voice" class="page active">
  <div class="card">
    <h3>Voice & Command</h3>
    <input id="cmd" placeholder="Ask Jarvis or control PC...">
    <div class="row">
      <button onclick="sendCmd()">Send</button>
      <button onclick="listenMic()" style="background:#104e7a">Speak</button>
    </div>
    <div class="row">
      <select id="lang"><option value="en-IN">English</option><option value="ur-PK">Urdu</option></select>
      <button id="ttsBtn" onclick="toggleTTS()">Voice Reply: ON</button>
    </div>
    <div id="out">Ready. Say or type a command.</div>
  </div>

  <div class="card">
    <h3>Quick PC Controls</h3>
    <div class="row3">
      <button onclick="quick('play pause')">Play/Pause</button>
      <button onclick="quick('volume up')">Vol +</button>
      <button onclick="quick('volume down')">Vol -</button>
      <button onclick="quick('mute')">Mute</button>
      <button onclick="quick('lock screen')">Lock PC</button>
      <button onclick="quick('take a screenshot')">Screenshot</button>
      <button onclick="quick('brightness up')">Bright +</button>
      <button onclick="quick('brightness down')">Bright -</button>
      <button onclick="quick('good morning')">Briefing</button>
    </div>
    <div style="margin-top:8px">
      <label style="font-size:12px;color:var(--dim)">Volume: <span id="volLbl">--</span>%</label>
      <input type="range" min="0" max="100" value="50" onchange="setSlider('volume',this.value)">
      <label style="font-size:12px;color:var(--dim)">Brightness: <span id="briLbl">--</span>%</label>
      <input type="range" min="10" max="100" value="70" onchange="setSlider('brightness',this.value)">
    </div>
  </div>
</div>

<!-- TAB 2: PC HEALTH & STATUS -->
<div id="p-health" class="page">
  <div class="card">
    <h3>PC Health Monitor</h3>
    <div class="stat-grid" id="stats">Loading...</div>
    <button onclick="refreshState()" style="margin-top:8px">Refresh Status</button>
  </div>
  <div class="card">
    <h3>Tasks & Habits</h3>
    <div class="row">
      <input id="newTask" placeholder="New task...">
      <button onclick="addTask()">Add Task</button>
    </div>
    <div id="taskList"></div>
  </div>
</div>

<!-- TAB 3: CLIPBOARD & FILE DROP -->
<div id="p-bridge" class="page">
  <div class="card">
    <h3>Universal Clipboard (PC &lt;-&gt; Phone)</h3>
    <textarea id="clipBox" rows="3" placeholder="Paste text or link here..."></textarea>
    <div class="row">
      <button onclick="pullClip()">Get PC Clipboard</button>
      <button onclick="pushClip()">Send to PC Clipboard</button>
    </div>
  </div>
  <div class="card">
    <h3>File Drop & Camera Capture</h3>
    <input type="file" id="fileInput">
    <button onclick="uploadFile(false)">Send File to PC</button>
    <input type="file" id="camInput" accept="image/*" capture="environment" style="display:none" onchange="uploadCam()">
    <button onclick="document.getElementById('camInput').click()" style="background:#104e7a">Quick Camera -&gt; PC Vault</button>
    <div id="fileMsg" style="font-size:13px;color:var(--ok);margin-top:4px"></div>
    <h3 style="margin-top:12px">PC Shared Files</h3>
    <div id="pcFiles"></div>
  </div>
</div>

<!-- TAB 4: PHONE TOOLS -->
<div id="p-phone" class="page">
  <div class="card">
    <h3>Phone &lt;-&gt; PC Bridge</h3>
    <p style="font-size:13px;color:var(--dim);margin:0 0 8px">Keep this tab open on Wi-Fi so PC Jarvis can ring this phone, send calls/SMS links, or snap photos.</p>
    <button onclick="unlockAudio()">Enable Sound &amp; Alarm Permissions</button>
    <button onclick="sendPhoneNote()">Test Send Notification to PC</button>
  </div>
  <div class="card">
    <h3>Recent Phone Alerts</h3>
    <div id="notifList">None yet.</div>
  </div>
</div>

<div class="tabs">
  <button class="tab active" onclick="showTab('voice',this)">Voice/PC</button>
  <button class="tab" onclick="showTab('health',this)">Status</button>
  <button class="tab" onclick="showTab('bridge',this)">Clip/Drop</button>
  <button class="tab" onclick="showTab('phone',this)">Phone</button>
</div>

<script>
var key = new URLSearchParams(location.search).get('key') || '';
document.getElementById('mf').href = '/manifest.json?key=' + encodeURIComponent(key);
if ('serviceWorker' in navigator) { navigator.serviceWorker.register('/sw.js?key=' + encodeURIComponent(key)).catch(function(){}); }
var ttsOn = true, ringTimer = null, audioCtx = null;

function api(path, opts) {
  opts = opts || {};
  var sep = path.indexOf('?') >= 0 ? '&' : '?';
  return fetch(path + sep + 'key=' + encodeURIComponent(key), opts).then(function(r){ return r.json(); });
}

function showTab(name, el) {
  document.querySelectorAll('.page').forEach(function(p){ p.classList.remove('active'); });
  document.querySelectorAll('.tab').forEach(function(t){ t.classList.remove('active'); });
  document.getElementById('p-' + name).classList.add('active');
  el.classList.add('active');
  if (name === 'health' || name === 'phone') refreshState();
  if (name === 'bridge') listFiles();
}

function toggleTTS() {
  ttsOn = !ttsOn;
  document.getElementById('ttsBtn').textContent = 'Voice Reply: ' + (ttsOn ? 'ON' : 'OFF');
}

function speakOut(txt) {
  if (!ttsOn || !txt || !('speechSynthesis' in window)) return;
  try {
    speechSynthesis.cancel();
    var u = new SpeechSynthesisUtterance(txt.slice(0, 350));
    u.lang = document.getElementById('lang').value;
    speechSynthesis.speak(u);
  } catch(e){}
}

function sendCmd(override) {
  var text = override || document.getElementById('cmd').value.trim();
  if (!text) return;
  var out = document.getElementById('out');
  out.textContent = 'Working...';
  api('/cmd', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({key:key, text:text})})
    .then(function(j){ out.textContent = j.reply || 'Done'; speakOut(j.reply); })
    .catch(function(){ out.textContent = 'Could not reach PC Jarvis.'; });
}

function quick(c) { document.getElementById('cmd').value = c; sendCmd(c); }

function setSlider(kind, val) {
  if (kind === 'volume') document.getElementById('volLbl').textContent = val;
  if (kind === 'brightness') document.getElementById('briLbl').textContent = val;
  api('/api/device', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({key:key, kind:kind, value:Number(val)})});
}

function listenMic() {
  var R = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!R) { alert('Use your keyboard microphone.'); return; }
  var r = new R();
  r.lang = document.getElementById('lang').value;
  r.onresult = function(e){
    var s = e.results[0][0].transcript;
    document.getElementById('cmd').value = s;
    sendCmd(s);
  };
  r.start();
}

function refreshState() {
  api('/api/state').then(function(s){
    var h = s.health || {};
    var wifi = (h.wifi && h.wifi.connected) ? (h.wifi.ssid + ' ' + (h.wifi.signal||'')) : 'Disconnected';
    document.getElementById('stats').innerHTML =
      '<div class="stat">CPU<b>' + (h.cpu ?? '--') + '%</b></div>' +
      '<div class="stat">RAM<b>' + (h.ram ?? '--') + '%</b></div>' +
      '<div class="stat">Battery<b>' + (h.battery ?? '--') + '%</b></div>' +
      '<div class="stat">Wi-Fi<b style="font-size:13px">' + wifi + '</b></div>';
    if (h.volume !== undefined) document.getElementById('volLbl').textContent = h.volume;
    var tl = document.getElementById('taskList');
    tl.innerHTML = (s.tasks || []).slice(-10).map(function(t){
      return '<div class="list-item"><span>' + (t.done ? '✓ ' : '○ ') + t.text + '</span></div>';
    }).join('') || '<div style="color:var(--dim)">No tasks yet.</div>';
    var nl = document.getElementById('notifList');
    nl.innerHTML = (s.notifications || []).map(function(n){
      return '<div class="list-item"><div><b>' + n.title + '</b><br><span style="color:var(--dim)">' + n.body + '</span></div><span>' + n.time + '</span></div>';
    }).join('') || 'None yet.';
  }).catch(function(){});
}

function addTask() {
  var v = document.getElementById('newTask').value.trim();
  if (!v) return;
  document.getElementById('newTask').value = '';
  sendCmd('add task ' + v);
  setTimeout(refreshState, 500);
}

function pullClip() {
  api('/api/clipboard').then(function(j){ document.getElementById('clipBox').value = j.text || ''; });
}
function pushClip() {
  var txt = document.getElementById('clipBox').value;
  api('/api/clipboard', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({key:key, text:txt})})
    .then(function(j){ alert(j.ok ? 'Copied to PC clipboard!' : 'Failed'); });
}

function uploadFile(isCam) {
  var inp = document.getElementById(isCam ? 'camInput' : 'fileInput');
  if (!inp.files || !inp.files[0]) return;
  var f = inp.files[0];
  var rd = new FileReader();
  rd.onload = function() {
    var b64 = (rd.result || '').split(',')[1] || '';
    api('/api/upload', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({key:key, name:f.name || 'capture.jpg', data:b64, capture:isCam})
    }).then(function(j){
      document.getElementById('fileMsg').textContent = j.message || 'Uploaded!';
      listFiles();
    });
  };
  rd.readAsDataURL(f);
}
function uploadCam() { uploadFile(true); }

function listFiles() {
  api('/api/files').then(function(j){
    var el = document.getElementById('pcFiles');
    el.innerHTML = (j.files || []).map(function(fn){
      var u = '/api/download?key=' + encodeURIComponent(key) + '&name=' + encodeURIComponent(fn);
      return '<div class="list-item"><span>' + fn + '</span><a href="' + u + '" style="color:var(--cyan)">Download</a></div>';
    }).join('') || '<div style="color:var(--dim)">No dropped files yet.</div>';
  });
}

function unlockAudio() {
  try {
    audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
    if (audioCtx.state === 'suspended') audioCtx.resume();
    var o = audioCtx.createOscillator(), g = audioCtx.createGain();
    g.gain.value = 0.001; o.connect(g); g.connect(audioCtx.destination); o.start(); o.stop(audioCtx.currentTime + 0.05);
    alert('Audio ready for Find My Phone & Alerts!');
  } catch(e){}
}

function startRing() {
  document.getElementById('ringBanner').classList.add('show');
  if (navigator.vibrate) navigator.vibrate([400, 200, 400, 200, 400]);
  if (ringTimer) return;
  ringTimer = setInterval(function(){
    try {
      if (navigator.vibrate) navigator.vibrate([300, 150, 300]);
      audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
      var o = audioCtx.createOscillator(), g = audioCtx.createGain();
      o.type = 'square'; o.frequency.value = 880;
      g.gain.value = 0.35; o.connect(g); g.connect(audioCtx.destination);
      o.start(); o.stop(audioCtx.currentTime + 0.35);
    } catch(e){}
  }, 600);
}
function stopRing() {
  document.getElementById('ringBanner').classList.remove('show');
  if (ringTimer) { clearInterval(ringTimer); ringTimer = null; }
}

function sendPhoneNote() {
  api('/api/mobile/notify', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({key:key, app:'Mobile', title:'Test Alert', body:'Ping from Phone Companion'})
  }).then(function(){ refreshState(); });
}

function handleMobileCmd(cmd) {
  var box = document.getElementById('phoneAction');
  if (cmd.kind === 'ring') { startRing(); return; }
  if (cmd.kind === 'camera') { document.getElementById('camInput').click(); return; }
  if (cmd.kind === 'call' && cmd.url) {
    box.style.display = 'block';
    box.innerHTML = '<b>Call ' + (cmd.label || '') + '</b><a class="btn-link" href="' + cmd.url + '">Tap to Call</a>';
    location.href = cmd.url;
  } else if (cmd.kind === 'sms' && cmd.url) {
    box.style.display = 'block';
    box.innerHTML = '<b>Message ' + (cmd.label || '') + '</b><a class="btn-link" href="' + cmd.url + '">Tap to Send</a>';
    location.href = cmd.url;
  } else if (cmd.kind === 'alert') {
    speakOut(cmd.text || '');
    box.style.display = 'block';
    box.innerHTML = '<b>Jarvis:</b> ' + (cmd.text || '') + ' <button onclick="this.parentNode.style.display=\'none\'" style="margin-top:6px">Dismiss</button>';
  }
}

setInterval(function(){
  api('/api/mobile/poll').then(function(j){
    document.getElementById('conn').textContent = 'Connected';
    document.getElementById('conn').style.color = 'var(--ok)';
    (j.commands || []).forEach(handleMobileCmd);
  }).catch(function(){
    document.getElementById('conn').textContent = 'Offline';
    document.getElementById('conn').style.color = 'var(--err)';
  });
}, 2000);
refreshState();
</script>
</body></html>
"""


def build_phone_handler(token, bridge, run_phone_command, get_tasks_fn, log_fn, speak_queue, is_locked_fn=None):
    """Create the HTTP handler for the Mobile PWA Companion & Cross-Device Bridge."""

    def same(a, b):
        return hmac.compare_digest(str(a).encode(), str(b).encode())

    def locked():
        return bool(is_locked_fn and is_locked_fn())

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="text/html; charset=utf-8"):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _json(self, code, obj):
            self._send(code, json.dumps(obj), "application/json; charset=utf-8")

        def _read_json(self, limit=15 * 1024 * 1024):
            try:
                size = min(int(self.headers.get("Content-Length", 0)), limit)
                return json.loads(self.rfile.read(size))
            except Exception:
                return {}

        def _auth_get(self, parsed):
            qkey = parse_qs(parsed.query).get("key", [""])[0]
            hkey = self.headers.get("X-Jarvis-Key", "")
            return same(qkey, token) or (hkey and same(hkey, token))

        def do_GET(self):
            parsed = urlparse(self.path)
            if not self._auth_get(parsed):
                self._send(403, "Wrong key")
                return
            p = parsed.path
            if p == "/" or p == "/index.html":
                self._send(200, MOBILE_PWA_HTML)
            elif p == "/manifest.json":
                self._send(200, MANIFEST_JSON, "application/manifest+json")
            elif p == "/sw.js":
                self._send(200, SW_JS, "application/javascript")
            elif p == "/api/state":
                if locked():
                    self._json(423, {"locked": True, "health": {}, "tasks": [], "notifications": []})
                    return
                self._json(200, {
                    "health": get_pc_health(),
                    "tasks": get_tasks_fn()[-15:],
                    "notifications": bridge.notifications[:10],
                })
            elif p == "/api/clipboard":
                if locked():
                    self._json(423, {"locked": True, "text": ""})
                    return
                try:
                    import pyperclip
                    txt = pyperclip.paste() or ""
                except Exception:
                    txt = ""
                self._json(200, {"text": txt})
            elif p == "/api/files":
                if locked():
                    self._json(423, {"locked": True, "files": []})
                    return
                try:
                    names = sorted(
                        f for f in os.listdir(bridge.drops_dir)
                        if os.path.isfile(os.path.join(bridge.drops_dir, f))
                    )
                except Exception:
                    names = []
                self._json(200, {"files": names[-30:]})
            elif p == "/api/download":
                if locked():
                    self._send(423, "Jarvis is locked")
                    return
                name = os.path.basename(unquote(parse_qs(parsed.query).get("name", [""])[0]))
                target = os.path.join(bridge.drops_dir, name)
                if not name or not os.path.isfile(target):
                    self._send(404, "Not found")
                    return
                ctype = mimetypes.guess_type(target)[0] or "application/octet-stream"
                with open(target, "rb") as f:
                    self._send(200, f.read(), ctype)
            elif p == "/api/mobile/poll":
                self._json(200, {"commands": bridge.pop_commands()})
            else:
                self._send(404, "Not found")

        def do_POST(self):
            parsed = urlparse(self.path)
            data = self._read_json()
            key = data.get("key", "") or parse_qs(parsed.query).get("key", [""])[0] or self.headers.get("X-Jarvis-Key", "")
            if not same(key, token):
                self._json(403, {"reply": "Wrong key"})
                return
            p = parsed.path
            if p == "/cmd":
                reply = run_phone_command(str(data.get("text", ""))[:400])
                self._json(200, {"reply": reply})
            elif p == "/api/device":
                if locked():
                    self._json(423, {"ok": False, "locked": True})
                    return
                kind = data.get("kind")
                val = data.get("value", 50)
                if kind == "volume":
                    ok, pct = set_volume_percent(val)
                    self._json(200, {"ok": ok, "value": pct})
                elif kind == "brightness":
                    ok, pct = set_brightness_percent(val)
                    self._json(200, {"ok": ok, "value": pct})
                else:
                    self._json(400, {"ok": False})
            elif p == "/api/clipboard":
                if locked():
                    self._json(423, {"ok": False, "locked": True})
                    return
                txt = str(data.get("text", ""))
                try:
                    import pyperclip
                    pyperclip.copy(txt)
                    log_fn("Mobile -> PC Clipboard updated.")
                    self._json(200, {"ok": True})
                except Exception as e:
                    self._json(500, {"ok": False, "error": str(e)})
            elif p == "/api/upload":
                if locked():
                    self._json(423, {"ok": False, "message": "Jarvis is locked on PC."})
                    return
                raw_name = os.path.basename(str(data.get("name", "drop.bin")))
                clean = re.sub(r"[^a-zA-Z0-9._-]", "_", raw_name) or "drop.bin"
                b64 = str(data.get("data", ""))
                try:
                    blob = base64.b64decode(b64)
                except Exception:
                    self._json(400, {"ok": False, "message": "Invalid file data"})
                    return
                dest_dir = bridge.captures_dir if data.get("capture") else bridge.drops_dir
                os.makedirs(dest_dir, exist_ok=True)
                dest = os.path.join(dest_dir, clean)
                if os.path.exists(dest):
                    stem, suf = os.path.splitext(clean)
                    dest = os.path.join(dest_dir, f"{stem}_{int(time.time())}{suf}")
                with open(dest, "wb") as f:
                    f.write(blob)
                log_fn(f"Mobile Drop saved: {dest}")
                self._json(200, {"ok": True, "message": f"Saved {os.path.basename(dest)} on PC!"})
            elif p == "/api/mobile/notify":
                entry = bridge.add_notification(data.get("title"), data.get("body"), data.get("app"))
                msg = f"Phone {entry['app']}: {entry['title']} - {entry['body']}".strip(" -")
                log_fn(msg)
                if re.search(r"missed call|urgent|otp|alarm|emergency", msg, re.I):
                    speak_queue.append(msg)
                self._json(200, {"ok": True})
            else:
                self._json(404, {"ok": False})

    return Handler
