#!/usr/bin/env python3
"""
Qodora PhantomDroid v1.0.0
==========================
A real-world Android device manager + screen-sharing console for your OWN
authorized Android phone, rebuilt from the workflow shown in the reference
video (menu 1-55, QR session registration, option 37 screen sharing).

How it works (no magic, no stealth):
  * Everything runs through official ADB (Android Debug Bridge). The phone
    must have Developer options + USB/Wireless Debugging ON and must accept
    the RSA authorization prompt. Nothing here bypasses that.
  * The QR code only registers the phone's local IP address with this PC
    (same Wi-Fi). It does not install anything and does not grant access.
  * Screen sharing uses scrcpy when available (smooth, full control).
    Without scrcpy it falls back to a built-in browser mirror on
    127.0.0.1 that streams ADB screenshots and forwards taps/keys.

Original Qodora code. Not affiliated with HexSec / PhantomDroid.
Only use on devices you own or are explicitly authorized to manage.
"""
from __future__ import annotations

import hashlib
import html
import io
import json
import os
import platform
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

APP_NAME = "Qodora PhantomDroid"
VERSION = "1.0.3"
BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
OUTPUT_DIR = BASE_DIR / "output"
TOOLS_DIR = BASE_DIR / "tools"
FALLBACK_TOOLS_DIR = Path.home() / "QodoraPhantomDroid" / "tools"

def writable_tools_dir() -> Path:
    """tools/ next to the script; if that folder is read-only (e.g. the zip
    was extracted into Program Files), fall back to the user's home."""
    try:
        TOOLS_DIR.mkdir(parents=True, exist_ok=True)
        probe = TOOLS_DIR / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return TOOLS_DIR
    except OSError:
        FALLBACK_TOOLS_DIR.mkdir(parents=True, exist_ok=True)
        return FALLBACK_TOOLS_DIR
SESSION_PORT = 8765
SESSION_TTL_SECONDS = 1800

# --------------------------------------------------------------------------
# Terminal colours
# --------------------------------------------------------------------------
class C:
    RED = "\033[91m"; GREEN = "\033[92m"; CYAN = "\033[96m"
    YELLOW = "\033[93m"; MAGENTA = "\033[95m"; DIM = "\033[2m"
    BOLD = "\033[1m"; RESET = "\033[0m"

def enable_windows_ansi() -> None:
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
        except Exception:
            os.system("")

def say(msg: str = "") -> None:
    print(msg)

def ok(msg: str) -> None: say(f"{C.GREEN}[OK]{C.RESET} {msg}")
def warn(msg: str) -> None: say(f"{C.YELLOW}[!]{C.RESET} {msg}")
def err(msg: str) -> None: say(f"{C.RED}[X]{C.RESET} {msg}")
def info(msg: str) -> None: say(f"{C.CYAN}[i]{C.RESET} {msg}")

def ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        value = input(f"{C.CYAN}{prompt}{suffix}: {C.RESET}").strip().strip('"')
    except (EOFError, KeyboardInterrupt):
        return default
    return value or default

def ask_int(prompt: str, default: int, lo: int, hi: int) -> int:
    raw = ask(prompt, str(default))
    try:
        return max(lo, min(hi, int(raw)))
    except ValueError:
        return default

def confirm(prompt: str, default_no: bool = True) -> bool:
    hint = "y/N" if default_no else "Y/n"
    raw = ask(f"{prompt} ({hint})").lower()
    if not raw:
        return not default_no
    return raw in ("y", "yes")

def pause() -> None:
    try:
        input(f"\n{C.DIM}Press Enter to continue...{C.RESET}")
    except (EOFError, KeyboardInterrupt):
        pass

# --------------------------------------------------------------------------
# Validation helpers (unit-tested)
# --------------------------------------------------------------------------
PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")
HOSTPORT_RE = re.compile(r"^[A-Za-z0-9.\-]+(:\d{1,5})?$")

def valid_package(name: str) -> bool:
    return bool(PACKAGE_RE.match(name or ""))

def valid_hostport(value: str) -> bool:
    if not HOSTPORT_RE.match(value or ""):
        return False
    if ":" in value:
        port = int(value.rsplit(":", 1)[1])
        return 1 <= port <= 65535
    return True

def with_default_port(value: str, port: int = 5555) -> str:
    return value if ":" in value else f"{value}:{port}"

def valid_remote_path(path: str) -> bool:
    return bool(path) and path.startswith("/") and "\n" not in path and "\x00" not in path

def parse_devices(output: str) -> list[dict]:
    """Parse `adb devices -l` output."""
    devices = []
    for line in (output or "").splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        extras = {}
        for token in parts[2:]:
            if ":" in token:
                k, v = token.split(":", 1)
                extras[k] = v
        devices.append({"serial": serial, "state": state, **extras})
    return devices

def parse_wm_size(output: str) -> tuple[int, int] | None:
    m = re.search(r"(?:Override|Physical) size:\s*(\d+)x(\d+)", output or "")
    if not m:
        m = re.search(r"(\d+)x(\d+)", output or "")
    return (int(m.group(1)), int(m.group(2))) if m else None

def parse_battery_level(output: str) -> int | None:
    m = re.search(r"^\s*level:\s*(\d+)", output or "", re.M)
    return int(m.group(1)) if m else None

def local_lan_ip() -> str:
    """Best-effort LAN IP of this PC (no traffic is sent)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()

_VIRTUAL_HINTS = ("vmware", "virtualbox", "hyper-v", "vethernet", "wsl",
                  "docker", "tailscale", "zerotier", "vpn", "loopback",
                  "bluetooth", "virtual")

def parse_ipconfig(output: str) -> list[dict]:
    """Parse Windows `ipconfig` into [{adapter, ip, gateway}] for IPv4."""
    results, adapter, current = [], "", None
    for line in (output or "").splitlines():
        if line and not line[0].isspace() and line.rstrip().endswith(":"):
            adapter = line.rstrip()[:-1].strip()
            current = None
        m = re.search(r"IPv4 Address[.\s]*:\s*(\d+\.\d+\.\d+\.\d+)", line)
        if m:
            current = {"adapter": adapter, "ip": m.group(1), "gateway": ""}
            results.append(current)
            continue
        g = re.search(r"Default Gateway[.\s]*:\s*(\d+\.\d+\.\d+\.\d+)", line)
        if g and current is not None:
            current["gateway"] = g.group(1)
    return results

def same_subnet(ip_a: str, ip_b: str) -> bool:
    """True if both look like the same home /24 network (192.168.0.x)."""
    a, b = ip_a.split("."), ip_b.split(".")
    return len(a) == 4 and len(b) == 4 and a[:3] == b[:3]

def ping_host(ip: str) -> bool:
    if not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ip or ""):
        return False
    cmd = (["ping", "-n", "1", "-w", "1200", ip] if os.name == "nt"
           else ["ping", "-c", "1", "-W", "2", ip])
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10,
                             errors="ignore")
        return out.returncode == 0 and "unreachable" not in out.stdout.lower()
    except OSError:
        return False

def _is_private_ipv4(ip: str) -> bool:
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        a, b = int(parts[0]), int(parts[1])
    except ValueError:
        return False
    return (a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168))

def lan_ip_candidates() -> list[dict]:
    """All plausible LAN IPs of this PC, best first. On Windows the adapter
    name matters: a VMware/VirtualBox/WSL address in the QR is unreachable
    from the phone ('site cannot be reached'), so real Wi-Fi/Ethernet
    adapters rank first and virtual ones last."""
    found: list[dict] = []
    if os.name == "nt":
        try:
            out = subprocess.run(["ipconfig"], capture_output=True, text=True,
                                 timeout=15, errors="ignore")
            found = parse_ipconfig(out.stdout)
        except OSError:
            found = []
    if not found:
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None,
                                           socket.AF_INET):
                ip = info[4][0]
                if ip not in [f["ip"] for f in found]:
                    found.append({"adapter": "network", "ip": ip})
        except OSError:
            pass
    default_ip = local_lan_ip()
    if default_ip != "127.0.0.1" and default_ip not in [f["ip"] for f in found]:
        found.append({"adapter": "default route", "ip": default_ip})
    found = [f for f in found if _is_private_ipv4(f["ip"])]

    def rank(item: dict) -> tuple:
        name = item["adapter"].lower()
        virtual = any(hint in name for hint in _VIRTUAL_HINTS)
        wifi = "wi-fi" in name or "wifi" in name or "wireless" in name
        ethernet = "ethernet" in name
        return (virtual, not wifi, not ethernet, item["ip"] != default_ip)

    return sorted(found, key=rank)

def ensure_windows_firewall(port: int) -> str:
    """Allow inbound TCP `port` on Private networks. Returns
    'ok' / 'exists' / 'needs-admin' / 'not-windows' / 'failed'.
    Windows Firewall silently blocking python.exe is the #1 reason the
    phone shows 'site cannot be reached' for the QR page."""
    if os.name != "nt":
        return "not-windows"
    rule = "Qodora PhantomDroid QR"
    try:
        check = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule", f"name={rule}"],
            capture_output=True, text=True, timeout=20, errors="ignore")
        if check.returncode == 0 and str(port) in check.stdout:
            return "exists"
        add = subprocess.run(
            ["netsh", "advfirewall", "firewall", "add", "rule", f"name={rule}",
             "dir=in", "action=allow", "protocol=TCP",
             f"localport={port}", "profile=any"],
            capture_output=True, text=True, timeout=20, errors="ignore")
        if add.returncode == 0:
            return "ok"
        text = (add.stdout + add.stderr).lower()
        if "administrator" in text or "elevat" in text or "access" in text:
            return "needs-admin"
        return "failed"
    except OSError:
        return "failed"

def qr_svg(url: str) -> str | None:
    """Render a QR code as inline SVG if the optional `qrcode` package exists."""
    try:
        import qrcode
        import qrcode.image.svg
    except ImportError:
        return None
    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage,
                      box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf)
    svg = buf.getvalue().decode("utf-8", "ignore")
    # Strip XML header so it can be embedded in HTML.
    return re.sub(r"^<\?xml[^>]*\?>\s*", "", svg)

# --------------------------------------------------------------------------
# Tool discovery (adb / scrcpy)
# --------------------------------------------------------------------------
def _exe(name: str) -> str:
    return name + (".exe" if os.name == "nt" else "")

def find_tool(name: str) -> str | None:
    env = os.environ.get("QODORA_" + name.upper())
    if env and Path(env).exists():
        return env
    candidates = []
    for tools in (TOOLS_DIR, FALLBACK_TOOLS_DIR):
        candidates += [
            tools / "platform-tools" / _exe(name),
            tools / name / _exe(name),
        ]
        # scrcpy downloads extract into a versioned folder.
        if tools.exists():
            candidates += sorted(tools.glob(f"*/{_exe(name)}"))
    candidates.append(BASE_DIR / _exe(name))
    for cand in candidates:
        if cand.exists():
            return str(cand)
    found = shutil.which(name)
    if found:
        return found
    if name == "adb":
        sdk_roots = []
        if os.name == "nt":
            local = os.environ.get("LOCALAPPDATA", "")
            if local:
                sdk_roots.append(Path(local) / "Android" / "Sdk")
        sdk_roots += [Path.home() / "Android" / "Sdk",
                      Path("/usr/lib/android-sdk"),
                      Path.home() / "Library" / "Android" / "sdk"]
        for root in sdk_roots:
            cand = root / "platform-tools" / _exe("adb")
            if cand.exists():
                return str(cand)
    return None

# --------------------------------------------------------------------------
# ADB client
# --------------------------------------------------------------------------
@dataclass
class Result:
    returncode: int
    stdout: str = ""
    stderr: str = ""
    raw: bytes = b""

    @property
    def success(self) -> bool:
        return self.returncode == 0

    @property
    def text(self) -> str:
        return (self.stdout or self.stderr or "").strip()

class AdbClient:
    def __init__(self, adb_path: str | None = None):
        self.adb_path = adb_path  # resolved lazily so setup can install it

    def path(self) -> str | None:
        if not self.adb_path or not Path(self.adb_path).exists():
            self.adb_path = find_tool("adb")
        return self.adb_path

    def run(self, args: list[str], serial: str | None = None,
            timeout: int = 60, binary: bool = False) -> Result:
        adb = self.path()
        if not adb:
            return Result(127, "", "ADB not found and auto-install failed. Check internet and restart, or use menu 47.")
        cmd = [adb]
        if serial:
            cmd += ["-s", serial]
        cmd += args
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return Result(124, "", f"Command timed out after {timeout}s: {' '.join(args)}")
        except OSError as exc:
            return Result(126, "", str(exc))
        if binary:
            return Result(proc.returncode, "", proc.stderr.decode("utf-8", "ignore"), proc.stdout)
        return Result(proc.returncode,
                      proc.stdout.decode("utf-8", "ignore"),
                      proc.stderr.decode("utf-8", "ignore"))

    def shell(self, command: str, serial: str | None = None, timeout: int = 60) -> Result:
        return self.run(["shell", command], serial=serial, timeout=timeout)

    def devices(self) -> list[dict]:
        res = self.run(["devices", "-l"], timeout=20)
        return parse_devices(res.stdout) if res.success else []

    def ready_devices(self) -> list[dict]:
        return [d for d in self.devices() if d["state"] == "device"]

# --------------------------------------------------------------------------
# QR session registration server (phone scans -> registers its LAN IP)
# --------------------------------------------------------------------------
@dataclass
class Session:
    token: str
    created: float = field(default_factory=time.time)
    phone_ip: str = ""
    user_agent: str = ""
    registered_at: float = 0.0

    @property
    def expired(self) -> bool:
        return time.time() - self.created > SESSION_TTL_SECONDS

    @property
    def ready(self) -> bool:
        return bool(self.phone_ip) and not self.expired

    @property
    def target(self) -> str:
        return f"{self.phone_ip}:5555" if self.phone_ip else ""

PAGE_STYLE = """
body{font-family:system-ui,Segoe UI,Arial,sans-serif;background:#0b1220;color:#e8f0ff;
margin:0;display:flex;min-height:100vh;align-items:center;justify-content:center}
.card{background:#111c33;border:1px solid #24406e;border-radius:18px;padding:32px;
max-width:520px;width:92%;text-align:center;box-shadow:0 20px 60px #0009}
h1{color:#38bdf8;margin:0 0 8px;font-size:28px} p{color:#b9c8e4;line-height:1.55}
.qr{background:#fff;border-radius:14px;padding:18px;display:inline-block;margin:14px 0}
.qr svg{width:280px;height:280px;display:block}
.url{word-break:break-all;background:#0b1220;border:1px solid #24406e;border-radius:10px;
padding:12px;color:#7dd3fc;font-size:14px}
.big{font-size:22px;color:#4ade80;font-weight:700}
"""

class SessionStore:
    def __init__(self):
        self.sessions: dict[str, Session] = {}
        self.lock = threading.Lock()

    def create(self) -> Session:
        session = Session(token=secrets.token_urlsafe(18))
        with self.lock:
            self.sessions[session.token] = session
        return session

    def get(self, token: str) -> Session | None:
        with self.lock:
            return self.sessions.get(token)

    def ready_sessions(self) -> list[Session]:
        with self.lock:
            return [s for s in self.sessions.values() if s.ready]

def make_session_handler(store: SessionStore, lan_ip: str, port: int):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep console clean
            pass

        def _send(self, body: str, status: int = 200, ctype: str = "text/html; charset=utf-8"):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 2 and parts[0] == "pc":
                session = store.get(parts[1])
                if not session or session.expired:
                    return self._send("<h1>Session expired</h1><p>Generate a new QR (menu 38).</p>", 410)
                join_url = f"http://{lan_ip}:{port}/join/{session.token}"
                svg = qr_svg(join_url)
                qr_block = (f'<div class="qr">{svg}</div>' if svg else
                            '<p><b>QR library not installed.</b> Run '
                            '<code>pip install qrcode</code>, or open the URL below '
                            'on the phone browser.</p>')
                return self._send(f"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Remote Android Screen QR</title><style>{PAGE_STYLE}</style></head><body>
<div class=card><h1>Scan the QR to open Remote Android Screen</h1>
<p>Open this page on your PC and scan from the connected phone
(same Wi-Fi). Scanning only registers the phone IP with this PC —
nothing is installed on the phone.</p>{qr_block}
<div class=url>{html.escape(join_url)}</div>
<p>After scanning, return to the main console and choose
<b>37. Start screen sharing</b>.</p></div></body></html>""")
            if len(parts) == 2 and parts[0] == "join":
                session = store.get(parts[1])
                if not session or session.expired:
                    return self._send("<h1>Session expired</h1><p>Ask the PC to generate a new QR.</p>", 410)
                session.phone_ip = self.client_address[0]
                session.user_agent = self.headers.get("User-Agent", "")
                session.registered_at = time.time()
                return self._send(f"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Remote Android Screen Ready</title><style>{PAGE_STYLE}</style></head><body>
<div class=card><div class=big>Remote Android Screen<br>Ready</div>
<p>Session registered successfully. You may now return to the main console.</p>
<p>Phone IP: <b>{html.escape(session.phone_ip)}</b></p>
<p>Keep this phone unlocked. Android will still ask you to allow
USB/Wireless Debugging before any screen sharing can start.</p>
</div></body></html>""")
            if parsed.path == "/api/sessions":
                data = [{"target": s.target, "phone_ip": s.phone_ip, "ready": s.ready}
                        for s in store.ready_sessions()]
                return self._send(json.dumps(data), ctype="application/json")
            return self._send("<h1>Qodora PhantomDroid</h1><p>Generate a QR from the console (menu 38).</p>", 404)
    return Handler

class SessionServer:
    def __init__(self, port: int = SESSION_PORT, lan_ip: str | None = None):
        self.port = port
        self.store = SessionStore()
        candidates = lan_ip_candidates()
        self.lan_ip = lan_ip or (candidates[0]["ip"] if candidates
                                 else local_lan_ip())
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None

    def start(self) -> bool:
        if self.httpd:
            return True
        # If 8765 is busy (old console still running), take the next free
        # port instead of failing — the QR URL always shows the real port.
        last_exc: OSError | None = None
        for port in range(self.port, self.port + 10):
            try:
                handler = make_session_handler(self.store, self.lan_ip, port)
                self.httpd = ThreadingHTTPServer(("0.0.0.0", port), handler)
                self.port = port
                break
            except OSError as exc:
                last_exc = exc
                self.httpd = None
        if not self.httpd:
            err(f"Cannot start session server near port {self.port}: {last_exc}")
            return False
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return True

    def self_test(self, token: str) -> bool:
        """Fetch our own PC page over localhost to prove the server is up."""
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/pc/{token}", timeout=5) as resp:
                return resp.status == 200
        except Exception:
            return False

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None

# --------------------------------------------------------------------------
# Built-in browser mirror (fallback when scrcpy is not installed)
# --------------------------------------------------------------------------
MIRROR_PAGE = """<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Remote Android Screen</title><style>
body{font-family:system-ui;background:#0b1220;color:#e8f0ff;margin:0;text-align:center}
h1{color:#38bdf8;font-size:20px;margin:14px}
#screen{max-height:78vh;max-width:96vw;border:2px solid #24406e;border-radius:16px;cursor:pointer;background:#000}
button{background:#16294d;color:#e8f0ff;border:1px solid #2b4a7d;border-radius:10px;
padding:10px 16px;margin:4px;cursor:pointer;font-size:15px}button:hover{background:#1e3a68}
input{background:#111c33;color:#fff;border:1px solid #2b4a7d;border-radius:10px;padding:10px;width:260px}
#status{color:#93a7c9;font-size:13px;margin:8px}</style></head><body>
<h1>Remote Android Screen — __SERIAL__</h1>
<img id=screen alt="phone screen">
<div id=status>Connecting… click the screen to tap on the phone.</div>
<div>
<button onclick="key(4)">◀ Back</button><button onclick="key(3)">● Home</button>
<button onclick="key(187)">▢ Recents</button><button onclick="key(26)">⏻ Power</button>
<button onclick="key(24)">Vol +</button><button onclick="key(25)">Vol −</button>
</div><div><input id=text placeholder="Type text to send to phone">
<button onclick="sendText()">Send text</button></div>
<script>
const img=document.getElementById('screen'),st=document.getElementById('status');
let busy=false;
async function frame(){ if(busy) return; busy=true;
 try{ const r=await fetch('frame?ts='+Date.now()); if(!r.ok) throw 0;
  const b=await r.blob(); const old=img.src; img.src=URL.createObjectURL(b);
  if(old.startsWith('blob:')) URL.revokeObjectURL(old);
  st.textContent='Live (ADB screenshot mirror). Click screen = tap.';
 }catch(e){ st.textContent='Waiting for phone frame… is it unlocked + authorized?'; }
 busy=false; }
setInterval(frame,450); frame();
img.onclick=async e=>{ const r=img.getBoundingClientRect();
 await fetch('tap',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({x:(e.clientX-r.left)/r.width,y:(e.clientY-r.top)/r.height})}); frame(); };
async function key(code){ await fetch('key',{method:'POST',
 headers:{'Content-Type':'application/json'},body:JSON.stringify({code})}); setTimeout(frame,350); }
async function sendText(){ const v=document.getElementById('text').value; if(!v)return;
 await fetch('text',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({text:v})}); document.getElementById('text').value=''; setTimeout(frame,350); }
</script></body></html>"""

class MirrorServer:
    """Localhost-only screenshot mirror with tap/key forwarding."""
    def __init__(self, adb: AdbClient, serial: str, port: int = 0):
        self.adb, self.serial = adb, serial
        self.token = secrets.token_urlsafe(16)
        self._frame_cache: tuple[float, bytes] = (0.0, b"")
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _authorized(self, parts) -> bool:
                return bool(parts) and secrets.compare_digest(parts[0], outer.token)

            def _send(self, data: bytes, status=200, ctype="text/html; charset=utf-8"):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                parts = [p for p in urlparse(self.path).path.split("/") if p]
                if not self._authorized(parts):
                    return self._send(b"Forbidden", 403, "text/plain")
                if len(parts) == 1:
                    page = MIRROR_PAGE.replace("__SERIAL__", html.escape(outer.serial))
                    return self._send(page.encode())
                if parts[1] == "frame":
                    png = outer.frame()
                    if not png:
                        return self._send(b"no frame", 503, "text/plain")
                    return self._send(png, ctype="image/png")
                return self._send(b"Not found", 404, "text/plain")

            def do_POST(self):
                parts = [p for p in urlparse(self.path).path.split("/") if p]
                if not self._authorized(parts) or len(parts) < 2:
                    return self._send(b"Forbidden", 403, "text/plain")
                try:
                    length = int(self.headers.get("Content-Length", 0))
                    payload = json.loads(self.rfile.read(length) or b"{}")
                except (ValueError, json.JSONDecodeError):
                    return self._send(b"Bad request", 400, "text/plain")
                action = parts[1]
                if action == "tap":
                    outer.tap(float(payload.get("x", 0)), float(payload.get("y", 0)))
                elif action == "key":
                    code = int(payload.get("code", 0))
                    if code in (3, 4, 24, 25, 26, 66, 187):
                        outer.adb.shell(f"input keyevent {code}", serial=outer.serial, timeout=15)
                elif action == "text":
                    outer.send_text(str(payload.get("text", ""))[:500])
                else:
                    return self._send(b"Not found", 404, "text/plain")
                return self._send(b'{"ok":true}', ctype="application/json")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/{self.token}/"

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def frame(self) -> bytes:
        now = time.time()
        with self._lock:
            if now - self._frame_cache[0] < 0.25 and self._frame_cache[1]:
                return self._frame_cache[1]
        res = self.adb.run(["exec-out", "screencap", "-p"], serial=self.serial,
                           timeout=20, binary=True)
        png = res.raw if res.success and res.raw[:8] == b"\x89PNG\r\n\x1a\n" else b""
        if png:
            with self._lock:
                self._frame_cache = (now, png)
        return png

    def tap(self, x_ratio: float, y_ratio: float) -> None:
        res = self.adb.shell("wm size", serial=self.serial, timeout=15)
        size = parse_wm_size(res.text) or (1080, 2400)
        x = int(max(0.0, min(1.0, x_ratio)) * size[0])
        y = int(max(0.0, min(1.0, y_ratio)) * size[1])
        self.adb.shell(f"input tap {x} {y}", serial=self.serial, timeout=15)

    def send_text(self, text: str) -> None:
        if text:
            escaped = text.replace(" ", "%s").replace("'", "")
            self.adb.shell(f"input text {shlex.quote(escaped)}",
                           serial=self.serial, timeout=15)

# --------------------------------------------------------------------------
# Menu (1-55, 99 exit) — layout reconstructed from the reference video.
# Visible in video: 1-18, 28-46. 19-27 / 47-55 were hidden behind the
# phone, so they are rebuilt as File Management / Utilities.
# --------------------------------------------------------------------------
MENU_SECTIONS = [
    ("DEVICE MANAGEMENT", [
        (1, "List devices"), (2, "Connect WiFi"), (3, "Disconnect device"),
        (4, "Device info"), (5, "Restart PhantomDroid"), (6, "Check connection"),
        (7, "Execute shell command"), (8, "Get device logs"), (9, "Reboot device"),
    ]),
    ("APP MANAGEMENT", [
        (10, "Install APK"), (11, "Uninstall app"), (12, "List packages"),
        (13, "Package info"), (14, "Clear app data"), (15, "Force stop app"),
        (16, "Start app"), (17, "Backup app"), (18, "Batch install"),
    ]),
    ("FILE MANAGEMENT", [
        (19, "List files"), (20, "Push file to device"), (21, "Pull file from device"),
        (22, "Create folder"), (23, "Delete file/folder"), (24, "Rename / move"),
        (25, "File info + SHA-256"), (26, "Take screenshot"), (27, "Pull folder (photos)"),
    ]),
    ("SYSTEM MONITORING", [
        (28, "Battery info"), (29, "Memory info"), (30, "CPU info"),
        (31, "Storage info"), (32, "Running processes"), (33, "Network info"),
        (34, "System properties"), (35, "Apps with size"), (36, "Monitor performance"),
    ]),
    ("SCREEN SHARING", [
        (37, "Start screen sharing"), (38, "Generate QR session"),
        (39, "Custom screen sharing"), (40, "Stop screen sharing"),
        (41, "Stop all sharing"), (42, "Show active sessions"),
        (43, "Multi-device sharing"), (44, "Check / install scrcpy"),
        (45, "Record screen"), (46, "Sync folder"),
    ]),
    ("UTILITIES", [
        (47, "Check / install ADB"), (48, "Pair wireless debugging"),
        (49, "Enable WiFi ADB (USB)"), (50, "Bug report"),
        (51, "Remote keys"), (52, "Send text to phone"),
        (53, "Tap / swipe"), (54, "Open phone settings"),
        (55, "Export device report"),
    ]),
]
MENU_LABELS = {num: label for _, items in MENU_SECTIONS for num, label in items}

BANNER = r"""
  ____  _                 _                    ____            _     _
 |  _ \| |__   __ _ _ __ | |_ ___  _ __ ___   |  _ \ _ __ ___ (_) __| |
 | |_) | '_ \ / _` | '_ \| __/ _ \| '_ ` _ \  | | | | '__/ _ \| |/ _` |
 |  __/| | | | (_| | | | | || (_) | | | | | | | |_| | | | (_) | | (_| |
 |_|   |_| |_|\__,_|_| |_|\__\___/|_| |_| |_| |____/|_|  \___/|_|\__,_|
"""

def render_menu(width: int | None = None) -> str:
    width = width or shutil.get_terminal_size((120, 40)).columns
    lines = [f"{C.RED}{BANNER}{C.RESET}",
             f"{C.CYAN}{APP_NAME} v{VERSION}{C.RESET}   "
             f"{C.DIM}Created by Qodora Software Solution Service Ltd.{C.RESET}",
             f"{C.DIM}Own authorized Android phone only — ADB authorization required.{C.RESET}",
             ""]
    # Three columns like the video: (Device|System) (App|Screen) (File|Utilities)
    columns = [[MENU_SECTIONS[0], MENU_SECTIONS[3]],
               [MENU_SECTIONS[1], MENU_SECTIONS[4]],
               [MENU_SECTIONS[2], MENU_SECTIONS[5]]]
    col_w = 37
    if width >= col_w * 3:
        for row in range(2):
            headers = [columns[c][row][0] for c in range(3)]
            lines.append("".join(f"{C.CYAN}{C.BOLD}{h:<{col_w}}{C.RESET}" for h in headers))
            lines.append("".join(f"{C.DIM}{'-' * (col_w - 2):<{col_w}}{C.RESET}" for _ in range(3)))
            item_lists = [columns[c][row][1] for c in range(3)]
            for i in range(max(len(x) for x in item_lists)):
                cells = []
                for items in item_lists:
                    if i < len(items):
                        num, label = items[i]
                        cells.append(f"{C.GREEN}{num:>2}. {label:<{col_w - 5}}{C.RESET}")
                    else:
                        cells.append(" " * col_w)
                lines.append("".join(cells))
            lines.append("")
    else:
        for title, items in MENU_SECTIONS:
            lines.append(f"{C.CYAN}{C.BOLD}{title}{C.RESET}")
            for num, label in items:
                lines.append(f"  {C.GREEN}{num:>2}. {label}{C.RESET}")
            lines.append("")
    lines.append(f"{C.YELLOW}99. Exit{C.RESET}")
    return "\n".join(lines)

# --------------------------------------------------------------------------
# Downloads (official sources only, user-confirmed)
# --------------------------------------------------------------------------
def safe_extract_zip(zip_path: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.namelist():
            target = (dest / member).resolve()
            if root not in target.parents and target != root:
                raise ValueError(f"Unsafe path in zip: {member}")
        zf.extractall(dest)
        # zipfile drops Unix executable bits — restore them so adb/scrcpy
        # actually run on Linux/macOS (Windows .exe does not need this).
        if os.name != "nt":
            for info in zf.infolist():
                mode = (info.external_attr >> 16) & 0o777
                target = dest / info.filename
                if mode and target.is_file():
                    target.chmod(mode | 0o111 if mode & 0o111 else mode)

def download_file(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{VERSION}"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as fh:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  Downloading... {done * 100 // total}% "
                      f"({done // 1048576} MB)", end="", flush=True)
    print()

# --------------------------------------------------------------------------
# Main application
# --------------------------------------------------------------------------
class PhantomDroid:
    def __init__(self, adb: AdbClient | None = None):
        self.adb = adb or AdbClient()
        self.config = self._load_config()
        self.selected: str = self.config.get("selected_device", "")
        self.session_server = SessionServer(
            int(self.config.get("session_port", SESSION_PORT)))
        self.mirrors: dict[str, MirrorServer] = {}
        self.scrcpy_procs: dict[str, subprocess.Popen] = {}

    # -- config ---------------------------------------------------------
    def _load_config(self) -> dict:
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def save_config(self) -> None:
        self.config["selected_device"] = self.selected
        try:
            CONFIG_PATH.write_text(json.dumps(self.config, indent=2), encoding="utf-8")
        except OSError:
            pass

    def out_dir(self, name: str) -> Path:
        path = OUTPUT_DIR / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def stamp(self) -> str:
        return datetime.now().strftime("%Y%m%d-%H%M%S")

    # -- device selection ------------------------------------------------
    def install_adb_official(self) -> bool:
        """Download official Google platform-tools into tools/ (no admin)."""
        system = platform.system().lower()
        name = {"windows": "windows", "linux": "linux", "darwin": "darwin"}.get(system)
        if not name:
            err(f"Unsupported OS for auto-download: {system}")
            return False
        url = f"https://dl.google.com/android/repository/platform-tools-latest-{name}.zip"
        tools = writable_tools_dir()
        info("ADB not found — downloading official Google platform-tools "
             f"(one time, ~15 MB)...\n  {url}")
        try:
            zip_path = tools / f"platform-tools-{name}.zip"
            download_file(url, zip_path)
            safe_extract_zip(zip_path, tools)
        except Exception as exc:
            err(f"ADB download failed: {exc}")
            info("Check internet connection / firewall / antivirus, then retry.")
            info("Manual download: https://developer.android.com/tools/releases/platform-tools")
            info(f"Extract it so adb is at: {tools / 'platform-tools'}")
            return False
        self.adb.adb_path = None
        found = self.adb.path()
        if not found:
            err(f"Downloaded but adb not found under {tools / 'platform-tools'}")
            return False
        res = self.adb.run(["version"], timeout=20)
        if not res.success:
            err(f"ADB downloaded but does not run: {res.text}")
            info("Antivirus may have blocked adb.exe — allow it, then retry menu 47.")
            return False
        ok(f"ADB installed: {found}")
        if res.text:
            say("  " + res.text.splitlines()[0])
        return True

    def ensure_adb(self) -> bool:
        """ADB missing? Install it automatically (once per run) instead of
        sending the user to another menu."""
        if self.adb.path():
            return True
        if getattr(self, "_adb_install_tried", False):
            err("ADB still not found. Check internet, then restart the tool "
                "or use menu 47.")
            return False
        self._adb_install_tried = True
        return self.install_adb_official()

    def pick_device(self, prompt: str = "Select device") -> str:
        devices = self.adb.devices()
        ready = [d for d in devices if d["state"] == "device"]
        for d in devices:
            if d["state"] == "unauthorized":
                warn(f"{d['serial']}: UNAUTHORIZED — unlock the phone and tap "
                     "'Allow USB debugging'.")
            elif d["state"] == "offline":
                warn(f"{d['serial']}: offline — reconnect cable/Wi-Fi, toggle debugging.")
        if not ready:
            err("No authorized device found.")
            info("1) Phone: Settings > Developer options > USB debugging ON")
            info("2) Connect USB cable, unlock phone, tap Allow")
            info("3) Or pair wireless debugging with menu 48")
            return ""
        if self.selected and any(d["serial"] == self.selected for d in ready) \
                and len(ready) == 1:
            return self.selected
        if len(ready) == 1:
            self.selected = ready[0]["serial"]
            self.save_config()
            return self.selected
        say(f"\n{C.BOLD}{prompt}:{C.RESET}")
        for i, d in enumerate(ready, 1):
            model = d.get("model", "").replace("_", " ")
            mark = " (selected)" if d["serial"] == self.selected else ""
            say(f"  {i}. {d['serial']}  {model}{mark}")
        choice = ask_int("Device number", 1, 1, len(ready))
        self.selected = ready[choice - 1]["serial"]
        self.save_config()
        return self.selected

    def device(self) -> str:
        return self.pick_device() if self.ensure_adb() else ""

    def show_result(self, res: Result, limit: int = 120) -> None:
        text = res.text
        if not text:
            ok("Done (no output).") if res.success else err("Failed with no output.")
            return
        lines = text.splitlines()
        for line in lines[:limit]:
            say(line)
        if len(lines) > limit:
            info(f"... {len(lines) - limit} more lines (save/export to see all).")
        if not res.success:
            err(f"Exit code {res.returncode}")

    # ==================================================================
    # DEVICE MANAGEMENT 1-9
    # ==================================================================
    def act_list_devices(self):
        if not self.ensure_adb():
            return
        info(f"ADB: {self.adb.path()}")
        devices = self.adb.devices()
        if not devices:
            warn("No devices. Connect USB (USB debugging ON) or use menu 2/48.")
            return
        for d in devices:
            model = d.get("model", "").replace("_", " ")
            colour = C.GREEN if d["state"] == "device" else C.YELLOW
            say(f"  {d['serial']:<28} {colour}{d['state']:<14}{C.RESET} {model}")
        ready = [d for d in devices if d["state"] == "device"]
        if ready:
            self.pick_device()

    def act_connect_wifi(self):
        if not self.ensure_adb():
            return
        target = ask("Phone IP[:port]", self.config.get("last_ip", "192.168.1.6"))
        if not valid_hostport(target):
            return err("Invalid IP/host. Example: 192.168.1.6 or 192.168.1.6:5555")
        target = with_default_port(target)
        info(f"Connecting to {target} ... (phone must already allow Wi-Fi ADB: "
             "menu 49 via USB, or pair with menu 48)")
        res = self.adb.run(["connect", target], timeout=30)
        self.show_result(res)
        if "connected" in res.text.lower():
            self.selected = target
            self.config["last_ip"] = target.rsplit(":", 1)[0]
            self.save_config()
            ok(f"Selected device: {target}")

    def act_disconnect(self):
        if not self.ensure_adb():
            return
        target = ask("IP[:port] to disconnect (blank = selected, 'all' = all)",
                     self.selected)
        if target.lower() == "all":
            res = self.adb.run(["disconnect"], timeout=20)
        elif target:
            res = self.adb.run(["disconnect", with_default_port(target)], timeout=20)
        else:
            return warn("Nothing selected.")
        self.show_result(res)

    def device_props(self, serial: str) -> dict:
        keys = {
            "Model": "ro.product.model", "Brand": "ro.product.brand",
            "Manufacturer": "ro.product.manufacturer", "Device": "ro.product.device",
            "Android version": "ro.build.version.release",
            "SDK level": "ro.build.version.sdk",
            "Build": "ro.build.display.id",
            "CPU ABI": "ro.product.cpu.abi",
            "Security patch": "ro.build.version.security_patch",
        }
        props = {}
        for label, key in keys.items():
            res = self.adb.shell(f"getprop {key}", serial=serial, timeout=15)
            props[label] = res.text
        size = self.adb.shell("wm size", serial=serial, timeout=15).text
        density = self.adb.shell("wm density", serial=serial, timeout=15).text
        battery = self.adb.shell("dumpsys battery", serial=serial, timeout=15).text
        props["Screen"] = size
        props["Density"] = density
        level = parse_battery_level(battery)
        props["Battery"] = f"{level}%" if level is not None else "?"
        return props

    def act_device_info(self):
        serial = self.device()
        if not serial:
            return
        say(f"\n{C.BOLD}Device: {serial}{C.RESET}")
        for label, value in self.device_props(serial).items():
            say(f"  {label:<18} {value}")

    def act_restart(self):
        info("Restarting PhantomDroid...")
        self.stop_all_sharing(silent=True)
        os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve())])

    def act_check_connection(self):
        serial = self.device()
        if not serial:
            return
        state = self.adb.run(["get-state"], serial=serial, timeout=15)
        echo = self.adb.shell("echo phantomdroid-ok", serial=serial, timeout=15)
        if state.text == "device" and "phantomdroid-ok" in echo.text:
            ok(f"{serial} is connected and responding.")
            props = self.device_props(serial)
            say(f"  {props.get('Brand','')} {props.get('Model','')} · "
                f"Android {props.get('Android version','')} · Battery {props.get('Battery','')}")
        else:
            err(f"Connection problem: state={state.text or '?'} echo={echo.text or '?'}")

    def act_shell(self):
        serial = self.device()
        if not serial:
            return
        warn("Shell runs on YOUR authorized phone. Type 'exit' to return.")
        while True:
            cmd = ask(f"shell@{serial}")
            if cmd.lower() in ("exit", "quit", ""):
                break
            self.show_result(self.adb.shell(cmd, serial=serial, timeout=120))

    def act_logs(self):
        serial = self.device()
        if not serial:
            return
        lines = ask_int("How many log lines", 500, 50, 20000)
        res = self.adb.run(["logcat", "-d", "-t", str(lines)], serial=serial, timeout=60)
        if not res.success:
            return self.show_result(res)
        path = self.out_dir("logs") / f"logcat-{self.stamp()}.txt"
        path.write_text(res.stdout, encoding="utf-8", errors="ignore")
        for line in res.stdout.splitlines()[-40:]:
            say(line)
        ok(f"Full log saved: {path}")

    def act_reboot(self):
        serial = self.device()
        if not serial:
            return
        say("  1. Normal reboot\n  2. Recovery\n  3. Bootloader")
        choice = ask_int("Reboot mode", 1, 1, 3)
        mode = {1: [], 2: ["recovery"], 3: ["bootloader"]}[choice]
        if confirm(f"Reboot {serial} now?"):
            self.show_result(self.adb.run(["reboot"] + mode, serial=serial, timeout=30))

    # ==================================================================
    # APP MANAGEMENT 10-18
    # ==================================================================
    def ask_package(self, prompt: str = "Package name (e.g. com.whatsapp)") -> str:
        pkg = ask(prompt)
        if not valid_package(pkg):
            err("Invalid package name. Use menu 12 to list packages.")
            return ""
        return pkg

    def install_apks(self, serial: str, paths: list[Path]) -> bool:
        if len(paths) == 1:
            res = self.adb.run(["install", "-r", str(paths[0])], serial=serial, timeout=600)
        else:
            res = self.adb.run(["install-multiple", "-r"] + [str(p) for p in paths],
                               serial=serial, timeout=900)
        self.show_result(res, limit=20)
        return "success" in res.text.lower()

    def act_install_apk(self):
        serial = self.device()
        if not serial:
            return
        raw = ask("APK file path on this PC")
        path = Path(raw).expanduser()
        if path.is_dir():  # split APK folder
            apks = sorted(path.glob("*.apk"))
            if not apks:
                return err("No .apk files in that folder.")
            info(f"Installing {len(apks)} split APKs...")
            self.install_apks(serial, apks)
        elif path.exists() and path.suffix.lower() == ".apk":
            self.install_apks(serial, [path])
        else:
            err("File not found or not an .apk")

    def act_uninstall(self):
        serial = self.device()
        pkg = self.ask_package() if serial else ""
        if not pkg:
            return
        keep = confirm("Keep app data (-k)?")
        if confirm(f"Uninstall {pkg} from {serial}?"):
            args = ["uninstall"] + (["-k"] if keep else []) + [pkg]
            self.show_result(self.adb.run(args, serial=serial, timeout=180))

    def list_packages(self, serial: str, kind: str, needle: str = "") -> list[str]:
        flag = {"third": ["-3"], "system": ["-s"], "all": []}[kind]
        res = self.adb.shell("pm list packages " + " ".join(flag), serial=serial, timeout=60)
        pkgs = [line.replace("package:", "").strip()
                for line in res.stdout.splitlines() if line.startswith("package:")]
        if needle:
            pkgs = [p for p in pkgs if needle.lower() in p.lower()]
        return sorted(pkgs)

    def act_list_packages(self):
        serial = self.device()
        if not serial:
            return
        say("  1. Third-party apps\n  2. System apps\n  3. All")
        kind = {1: "third", 2: "system", 3: "all"}[ask_int("Type", 1, 1, 3)]
        needle = ask("Filter text (blank = all)")
        pkgs = self.list_packages(serial, kind, needle)
        for pkg in pkgs:
            say(f"  {pkg}")
        path = self.out_dir("reports") / f"packages-{self.stamp()}.txt"
        path.write_text("\n".join(pkgs), encoding="utf-8")
        ok(f"{len(pkgs)} packages. Saved: {path}")

    def act_package_info(self):
        serial = self.device()
        pkg = self.ask_package() if serial else ""
        if not pkg:
            return
        paths = self.adb.shell(f"pm path {pkg}", serial=serial, timeout=30).text
        say(f"APK path(s):\n{paths or 'not found'}")
        res = self.adb.shell(f"dumpsys package {pkg}", serial=serial, timeout=60)
        keep = ("versionName", "versionCode", "firstInstallTime", "lastUpdateTime",
                "installerPackageName", "primaryCpuAbi", "dataDir")
        for line in res.stdout.splitlines():
            if any(k in line for k in keep):
                say(" ", line.strip())
        path = self.out_dir("reports") / f"package-{pkg}-{self.stamp()}.txt"
        path.write_text(res.stdout, encoding="utf-8", errors="ignore")
        ok(f"Full dumpsys saved: {path}")

    def act_clear_app(self):
        serial = self.device()
        pkg = self.ask_package() if serial else ""
        if pkg and confirm(f"Clear ALL data of {pkg}? (login/settings will be lost)"):
            self.show_result(self.adb.shell(f"pm clear {pkg}", serial=serial, timeout=60))

    def act_force_stop(self):
        serial = self.device()
        pkg = self.ask_package() if serial else ""
        if pkg:
            res = self.adb.shell(f"am force-stop {pkg}", serial=serial, timeout=30)
            if res.success:
                ok(f"Force-stopped {pkg}")
            else:
                self.show_result(res)

    def act_start_app(self):
        serial = self.device()
        pkg = self.ask_package() if serial else ""
        if not pkg:
            return
        res = self.adb.shell(
            f"cmd package resolve-activity --brief -c android.intent.category.LAUNCHER {pkg}",
            serial=serial, timeout=30)
        component = ""
        for line in res.stdout.splitlines():
            if "/" in line and pkg.split(".")[0] in line:
                component = line.strip()
        if component:
            out = self.adb.shell(f"am start -n {shlex.quote(component)}",
                                 serial=serial, timeout=30)
        else:
            out = self.adb.shell(
                f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1",
                serial=serial, timeout=30)
        self.show_result(out, limit=15)

    def act_backup_app(self):
        serial = self.device()
        pkg = self.ask_package() if serial else ""
        if not pkg:
            return
        warn("Backup = APK file(s) only. Android blocks private app data "
             "without root / app backup permission — that data is NOT copied.")
        res = self.adb.shell(f"pm path {pkg}", serial=serial, timeout=30)
        remote_paths = [line.replace("package:", "").strip()
                        for line in res.stdout.splitlines() if line.startswith("package:")]
        if not remote_paths:
            return err("App not found on device.")
        dest = self.out_dir("backups") / pkg / self.stamp()
        dest.mkdir(parents=True, exist_ok=True)
        saved = []
        for remote in remote_paths:
            name = Path(remote).name
            pull = self.adb.run(["pull", remote, str(dest / name)],
                                serial=serial, timeout=600)
            if pull.success and (dest / name).exists():
                digest = hashlib.sha256((dest / name).read_bytes()).hexdigest()
                saved.append({"file": name, "remote": remote, "sha256": digest,
                              "bytes": (dest / name).stat().st_size})
                ok(f"Pulled {name} ({saved[-1]['bytes'] // 1024} KB)")
            else:
                err(f"Failed: {remote} — {pull.text}")
        (dest / "backup.json").write_text(json.dumps(
            {"package": pkg, "device": serial, "created": self.stamp(), "files": saved},
            indent=2), encoding="utf-8")
        if saved and confirm("Restore test info: install this backup back now (-r)?"):
            self.install_apks(serial, [dest / s["file"] for s in saved])
        ok(f"Backup folder: {dest}")

    def act_batch_install(self):
        serial = self.device()
        if not serial:
            return
        folder = Path(ask("Folder containing APK files")).expanduser()
        if not folder.is_dir():
            return err("Folder not found.")
        apks = sorted(folder.glob("*.apk"))
        if not apks:
            return err("No .apk files found.")
        info(f"{len(apks)} APKs found.")
        done = failed = 0
        for apk in apks:
            say(f"\nInstalling {apk.name} ...")
            if self.install_apks(serial, [apk]):
                done += 1
            else:
                failed += 1
        ok(f"Batch install finished: {done} success, {failed} failed.")

    # ==================================================================
    # FILE MANAGEMENT 19-27
    # ==================================================================
    def ask_remote(self, prompt: str, default: str = "/sdcard/") -> str:
        path = ask(prompt, default)
        if not valid_remote_path(path):
            err("Remote path must start with / (example /sdcard/Download/)")
            return ""
        return path

    def act_list_files(self):
        serial = self.device()
        path = self.ask_remote("Phone folder", "/sdcard/") if serial else ""
        if path:
            self.show_result(self.adb.shell(f"ls -la {shlex.quote(path)}",
                                            serial=serial, timeout=60), limit=200)

    def act_push_file(self):
        serial = self.device()
        if not serial:
            return
        local = Path(ask("File/folder on this PC")).expanduser()
        if not local.exists():
            return err("Local path not found.")
        remote = self.ask_remote("Phone destination folder", "/sdcard/Download/")
        if remote:
            res = self.adb.run(["push", str(local), remote], serial=serial, timeout=1800)
            self.show_result(res, limit=20)

    def act_pull_file(self):
        serial = self.device()
        remote = self.ask_remote("Phone file path", "/sdcard/Download/") if serial else ""
        if not remote:
            return
        dest = Path(ask("Save to folder on PC", str(self.out_dir("downloads")))).expanduser()
        dest.mkdir(parents=True, exist_ok=True)
        self.show_result(self.adb.run(["pull", remote, str(dest)],
                                      serial=serial, timeout=1800), limit=20)

    def act_mkdir(self):
        serial = self.device()
        path = self.ask_remote("New phone folder", "/sdcard/Qodora/") if serial else ""
        if path:
            self.show_result(self.adb.shell(f"mkdir -p {shlex.quote(path)}",
                                            serial=serial, timeout=30))

    def act_delete_remote(self):
        serial = self.device()
        path = self.ask_remote("Phone file/folder to DELETE") if serial else ""
        if not path:
            return
        if path.rstrip("/") in ("/sdcard", "/storage/emulated/0", "/"):
            return err("Refusing to delete a storage root.")
        listing = self.adb.shell(f"ls -ld {shlex.quote(path)}", serial=serial, timeout=30)
        self.show_result(listing, limit=5)
        if confirm(f"Permanently delete {path} from phone?"):
            self.show_result(self.adb.shell(f"rm -rf {shlex.quote(path)}",
                                            serial=serial, timeout=300))

    def act_rename_remote(self):
        serial = self.device()
        src = self.ask_remote("Current phone path") if serial else ""
        dst = self.ask_remote("New phone path") if src else ""
        if src and dst:
            self.show_result(self.adb.shell(
                f"mv {shlex.quote(src)} {shlex.quote(dst)}", serial=serial, timeout=300))

    def act_file_info(self):
        serial = self.device()
        path = self.ask_remote("Phone file path") if serial else ""
        if not path:
            return
        for cmd in (f"ls -lh {shlex.quote(path)}", f"stat {shlex.quote(path)}",
                    f"sha256sum {shlex.quote(path)}"):
            self.show_result(self.adb.shell(cmd, serial=serial, timeout=300), limit=20)

    def take_screenshot(self, serial: str) -> Path | None:
        res = self.adb.run(["exec-out", "screencap", "-p"], serial=serial,
                           timeout=30, binary=True)
        if not res.success or res.raw[:8] != b"\x89PNG\r\n\x1a\n":
            err("Screenshot failed — phone locked or secure screen?")
            return None
        path = self.out_dir("screenshots") / f"screenshot-{self.stamp()}.png"
        path.write_bytes(res.raw)
        ok(f"Screenshot saved: {path} ({len(res.raw) // 1024} KB)")
        return path

    def act_screenshot(self):
        serial = self.device()
        if serial:
            self.take_screenshot(serial)

    def act_pull_folder(self):
        serial = self.device()
        if not serial:
            return
        say("  1. Camera photos (/sdcard/DCIM)\n  2. Pictures\n  3. Download\n  4. Custom")
        choice = ask_int("Folder", 1, 1, 4)
        remote = {1: "/sdcard/DCIM", 2: "/sdcard/Pictures",
                  3: "/sdcard/Download"}.get(choice) or self.ask_remote("Phone folder")
        if not remote:
            return
        dest = self.out_dir("downloads") / f"{Path(remote).name}-{self.stamp()}"
        dest.mkdir(parents=True, exist_ok=True)
        warn("Large folders can take a while over Wi-Fi; USB is faster.")
        self.show_result(self.adb.run(["pull", remote, str(dest)],
                                      serial=serial, timeout=3600), limit=30)
        ok(f"Saved under: {dest}")

    # ==================================================================
    # SYSTEM MONITORING 28-36
    # ==================================================================
    def shell_show(self, serial: str, command: str, limit: int = 80):
        self.show_result(self.adb.shell(command, serial=serial, timeout=120), limit=limit)

    def act_battery(self):
        serial = self.device()
        if serial:
            self.shell_show(serial, "dumpsys battery", limit=40)

    def act_memory(self):
        serial = self.device()
        if serial:
            self.shell_show(serial, "cat /proc/meminfo", limit=25)
            self.shell_show(serial, "dumpsys meminfo | head -n 30", limit=35)

    def act_cpu(self):
        serial = self.device()
        if serial:
            self.shell_show(serial, "cat /proc/cpuinfo | head -n 40", limit=45)
            self.shell_show(serial, "top -b -n 1 | head -n 20", limit=25)

    def act_storage(self):
        serial = self.device()
        if serial:
            self.shell_show(serial, "df -h", limit=30)
            self.shell_show(serial, "du -sh /sdcard/DCIM /sdcard/Download "
                                    "/sdcard/Pictures 2>/dev/null", limit=10)

    def act_processes(self):
        serial = self.device()
        if serial:
            self.shell_show(serial, "ps -A | head -n 80", limit=85)

    def act_network(self):
        serial = self.device()
        if serial:
            self.shell_show(serial, "ip addr", limit=60)
            self.shell_show(serial, "ip route", limit=20)

    def act_sysprops(self):
        serial = self.device()
        if not serial:
            return
        needle = ask("Filter text (blank = all)")
        res = self.adb.shell("getprop", serial=serial, timeout=60)
        lines = [l for l in res.stdout.splitlines()
                 if not needle or needle.lower() in l.lower()]
        for line in lines[:150]:
            say(line)
        path = self.out_dir("reports") / f"getprop-{self.stamp()}.txt"
        path.write_text(res.stdout, encoding="utf-8", errors="ignore")
        ok(f"{len(lines)} properties shown. Full list: {path}")

    def act_apps_with_size(self):
        serial = self.device()
        if not serial:
            return
        limit = ask_int("Max apps to measure (APK size only)", 60, 5, 500)
        pkgs = self.list_packages(serial, "third")[:limit]
        rows = []
        for i, pkg in enumerate(pkgs, 1):
            print(f"\r  Measuring {i}/{len(pkgs)} {pkg[:40]:<40}", end="", flush=True)
            path_res = self.adb.shell(f"pm path {pkg}", serial=serial, timeout=20)
            total = 0
            for line in path_res.stdout.splitlines():
                if line.startswith("package:"):
                    remote = line.replace("package:", "").strip()
                    stat = self.adb.shell(f"stat -c %s {shlex.quote(remote)}",
                                          serial=serial, timeout=20)
                    if stat.text.isdigit():
                        total += int(stat.text)
            rows.append((total, pkg))
        print()
        for size, pkg in sorted(rows, reverse=True):
            say(f"  {size / 1048576:8.1f} MB  {pkg}")
        info("APK size only — app data/cache size needs Android Settings > Apps.")

    def act_monitor(self):
        serial = self.device()
        if not serial:
            return
        interval = ask_int("Interval seconds", 3, 1, 60)
        count = ask_int("Samples", 10, 1, 200)
        info("Monitoring... Ctrl+C to stop early.")
        try:
            for i in range(count):
                battery = parse_battery_level(
                    self.adb.shell("dumpsys battery", serial=serial, timeout=20).text)
                mem = self.adb.shell("grep -E 'MemTotal|MemAvailable' /proc/meminfo",
                                     serial=serial, timeout=20).text.replace("\n", "  ")
                top = self.adb.shell("top -b -n 1 | head -n 5",
                                     serial=serial, timeout=30).text.splitlines()
                say(f"\n[{datetime.now():%H:%M:%S}] sample {i + 1}/{count} "
                    f"battery={battery}%  {mem}")
                for line in top:
                    say("  " + line)
                if i < count - 1:
                    time.sleep(interval)
        except KeyboardInterrupt:
            warn("Monitor stopped.")

    # ==================================================================
    # SCREEN SHARING 37-46
    # ==================================================================
    def open_browser(self, url: str) -> None:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass
        info(f"Open in browser: {url}")

    def start_sharing_for(self, serial: str, custom: dict | None = None) -> bool:
        custom = custom or {}
        scrcpy = find_tool("scrcpy")
        if scrcpy:
            args = [scrcpy, "-s", serial, "--window-title",
                    f"Remote Android Screen — {serial}"]
            if custom.get("max_size"):
                args += ["--max-size", str(custom["max_size"])]
            if custom.get("bitrate"):
                args += ["--video-bit-rate", f"{custom['bitrate']}M"]
            if custom.get("fps"):
                args += ["--max-fps", str(custom["fps"])]
            if custom.get("no_audio"):
                args.append("--no-audio")
            if custom.get("stay_awake"):
                args.append("--stay-awake")
            if custom.get("fullscreen"):
                args.append("--fullscreen")
            if custom.get("record"):
                args += ["--record", str(custom["record"])]
            try:
                proc = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)
            except OSError as exc:
                err(f"scrcpy failed to start: {exc}")
                return False
            self.scrcpy_procs[serial] = proc
            ok(f"Screen sharing started for {serial} (scrcpy, full control).")
            return True
        # Built-in fallback mirror.
        if serial in self.mirrors:
            self.mirrors[serial].stop()
        mirror = MirrorServer(self.adb, serial)
        mirror.start()
        self.mirrors[serial] = mirror
        warn("scrcpy not found — using built-in browser mirror "
             "(lower FPS). Menu 44 installs scrcpy for smooth sharing.")
        ok(f"Screen sharing started for {serial}")
        self.open_browser(mirror.url)
        return True

    def act_start_sharing(self):
        if not self.ensure_adb():
            return
        ready = self.session_server.store.ready_sessions()
        devices = self.adb.ready_devices()
        say(f"\n{C.BOLD}READY sessions:{C.RESET}")
        options: list[tuple[str, str]] = []  # (label, serial-or-target)
        for session in ready:
            label = f"{session.target} ({session.phone_ip}) [READY]"
            options.append((label, session.target))
        for d in devices:
            if d["serial"] not in [o[1] for o in options]:
                model = d.get("model", "").replace("_", " ")
                options.append((f"{d['serial']} {model} [ADB]", d["serial"]))
        if not options:
            warn("No READY session and no ADB device.")
            info("Do this first: menu 38 (Generate QR) and scan with the phone,")
            info("or connect USB with USB debugging ON, then try again.")
            manual = ask("Or type phone IP[:port] manually (blank = cancel)")
            if not manual or not valid_hostport(manual):
                return
            options.append((manual, with_default_port(manual)))
        for i, (label, _) in enumerate(options, 1):
            say(f"  {i}. {label}")
        say(f"  {len(options) + 1}. Select device manually (IP)")
        choice = ask_int("Session number", 1, 1, len(options) + 1)
        if choice == len(options) + 1:
            manual = ask("Phone IP[:port]")
            if not manual or not valid_hostport(manual):
                return err("Invalid IP.")
            target = with_default_port(manual)
        else:
            target = options[choice - 1][1]
        serial = target
        if ":" in target and target not in [d["serial"] for d in devices]:
            info(f"Connecting ADB to {target} ...")
            res = self.adb.run(["connect", target], timeout=30)
            self.show_result(res, limit=5)
            if "connected" not in res.text.lower():
                err("ADB connect failed. The QR only registered the IP — Android "
                    "still needs debugging authorization.")
                info("Fix: connect USB once and run menu 49 (Enable WiFi ADB),")
                info("or Android 11+: menu 48 (Pair wireless debugging).")
                return
            self.selected = target
            self.config["last_ip"] = target.rsplit(":", 1)[0]
            self.save_config()
        self.start_sharing_for(serial)

    def act_generate_qr(self):
        # 0) USB cable already connected? QR/Wi-Fi not needed at all —
        #    this is the most reliable path when LAN routing fails.
        if self.adb.path():
            usb = [d for d in self.adb.ready_devices() if ":" not in d["serial"]]
            if usb and confirm(
                    f"USB phone found ({usb[0]['serial']}). "
                    "Start screen sharing directly by USB (no QR needed)?"):
                self.selected = usb[0]["serial"]
                self.save_config()
                self.start_sharing_for(usb[0]["serial"])
                return
        # 1) Pick the real Wi-Fi/Ethernet IP. A virtual-adapter IP in the QR
        #    is unreachable from the phone ("site cannot be reached").
        candidates = lan_ip_candidates()
        chosen = None
        if candidates:
            say(f"\n{C.BOLD}PC network addresses found:{C.RESET}")
            for i, cand in enumerate(candidates, 1):
                gw = f"  gateway {cand['gateway']}" if cand.get("gateway") else ""
                say(f"  {i}. {cand['ip']:<16} {cand['adapter']}{gw}")
            if len(candidates) > 1:
                info("Choose the Wi-Fi/Ethernet your phone is also connected to.")
                choice = ask_int("Address number", 1, 1, len(candidates))
            else:
                choice = 1
            chosen = candidates[choice - 1]
            if chosen["ip"] != self.session_server.lan_ip:
                self.session_server.stop()
                self.session_server.lan_ip = chosen["ip"]
        # 1b) Network diagnostic: ERR_ADDRESS_UNREACHABLE on the phone means
        #     no route between phone and PC (different network/subnet).
        pc_ip = self.session_server.lan_ip
        say(f"\n{C.BOLD}Network check:{C.RESET}")
        say(f"  PC IP: {pc_ip}"
            + (f"   Router/gateway: {chosen['gateway']}"
               if chosen and chosen.get("gateway") else ""))
        info("Phone: Settings > Wi-Fi > (connected network) > IP address.")
        phone_ip = ask("Phone IP address (blank = skip check)")
        if phone_ip:
            if not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", phone_ip):
                warn("That does not look like an IP address — skipping check.")
            elif not same_subnet(pc_ip, phone_ip):
                err(f"PROBLEM FOUND: PC is {pc_ip} but phone is {phone_ip} — "
                    "different networks!")
                err("Connect BOTH to the same router Wi-Fi (not guest Wi-Fi, "
                    "not mobile hotspot), then menu 38 again.")
                return
            else:
                ok(f"Same network: PC {pc_ip} / phone {phone_ip}")
                if ping_host(phone_ip):
                    ok("PC can reach the phone (ping OK).")
                else:
                    warn("Ping to phone failed — router may block device-to-device "
                         "(AP/client isolation) or phone Wi-Fi is asleep. "
                         "Wake the phone, or use USB cable sharing instead.")
        # 2) Start server (auto next free port if 8765 is busy).
        if not self.session_server.start():
            return
        port = self.session_server.port
        # 3) Windows Firewall: allow inbound on Private network.
        fw = ensure_windows_firewall(port)
        if fw in ("ok", "exists"):
            ok(f"Windows Firewall: port {port} allowed.")
        elif fw == "needs-admin":
            warn("Windows Firewall needs Administrator permission (one time).")
            bat = BASE_DIR / "allow_firewall_admin.bat"
            if bat.exists() and confirm(
                    "Open the firewall fix now? (Windows will ask Yes/No)"):
                try:
                    subprocess.Popen([str(bat)], shell=True)
                except OSError as exc:
                    err(f"Could not open {bat.name}: {exc}")
                info("Click YES on the Windows permission prompt, wait for "
                     "'[OK] Firewall allowed', then press Enter here.")
                ask("Press Enter after firewall window says OK")
                fw = ensure_windows_firewall(port)
                if fw in ("ok", "exists"):
                    ok(f"Windows Firewall: port {port} allowed.")
                else:
                    warn("Firewall still not confirmed. If the phone cannot "
                         "reach the QR page, run allow_firewall_admin.bat "
                         "as administrator manually, then menu 38 again.")
        # 4) Session + self-test so we never show a dead QR.
        session = self.session_server.store.create()
        pc_url = f"http://127.0.0.1:{port}/pc/{session.token}"
        join_url = f"http://{self.session_server.lan_ip}:{port}/join/{session.token}"
        say(f"\n{C.BOLD}Remote Android Screen QR{C.RESET}")
        if self.session_server.self_test(session.token):
            ok(f"QR server is running: {join_url}")
        else:
            err("QR server self-test failed — restart the tool and try again.")
            return
        info("Phone + PC must be on the SAME Wi-Fi. QR valid 30 minutes.")
        warn("Keep this console OPEN while scanning — closing it stops the server.")
        if qr_svg(join_url) is None:
            warn("Python 'qrcode' package missing — browser page will show the "
                 "URL instead of a QR image. Fix: pip install qrcode "
                 "(run_windows.bat does this automatically).")
        self.open_browser(pc_url)
        info("Scan the QR with the phone camera. Waiting for registration... "
             "(Ctrl+C returns to menu, session stays READY)")
        deadline = time.time() + 300
        try:
            while time.time() < deadline:
                if session.ready:
                    ok(f"Session registered: {session.target} [READY]")
                    info("Now choose 37. Start screen sharing and pick this session.")
                    return
                print("\r  Waiting for phone scan...", end="", flush=True)
                time.sleep(1)
            print()
            warn("No scan yet. Session stays valid 30 minutes — "
                 "menu 42 shows it when the phone registers.")
            info("Phone says 'cannot be reached'? Check: same Wi-Fi, "
                 "allow_firewall_admin.bat run once as administrator, "
                 "correct IP chosen above, console still open.")
        except KeyboardInterrupt:
            print()
            warn("Stopped waiting. Session remains valid for 30 minutes.")

    def act_custom_sharing(self):
        serial = self.device()
        if not serial:
            return
        say("Custom screen sharing (0 = default):")
        custom = {
            "max_size": ask_int("Max size px (e.g. 1280)", 0, 0, 4096),
            "bitrate": ask_int("Video bitrate Mbps (e.g. 8)", 0, 0, 100),
            "fps": ask_int("Max FPS (e.g. 30)", 0, 0, 240),
            "no_audio": confirm("Disable audio?"),
            "stay_awake": confirm("Keep phone awake while sharing?"),
            "fullscreen": confirm("Fullscreen window?"),
        }
        self.start_sharing_for(serial, custom)

    def stop_sharing_for(self, serial: str) -> bool:
        stopped = False
        proc = self.scrcpy_procs.pop(serial, None)
        if proc and proc.poll() is None:
            proc.terminate()
            stopped = True
        mirror = self.mirrors.pop(serial, None)
        if mirror:
            mirror.stop()
            stopped = True
        return stopped

    def stop_all_sharing(self, silent: bool = False) -> None:
        for serial in list(self.scrcpy_procs) + list(self.mirrors):
            self.stop_sharing_for(serial)
        self.session_server.stop()
        if not silent:
            ok("All screen sharing stopped (scrcpy, browser mirrors, QR server).")

    def act_stop_sharing(self):
        active = sorted(set(self.scrcpy_procs) | set(self.mirrors))
        if not active:
            return warn("No active screen sharing.")
        for i, serial in enumerate(active, 1):
            say(f"  {i}. {serial}")
        choice = ask_int("Stop which", 1, 1, len(active))
        serial = active[choice - 1]
        if self.stop_sharing_for(serial):
            ok(f"Stopped sharing for {serial}")

    def act_stop_all(self):
        self.stop_all_sharing()

    def act_active_sessions(self):
        ready = self.session_server.store.ready_sessions()
        say(f"\n{C.BOLD}QR sessions [READY]:{C.RESET}")
        if ready:
            for s in ready:
                when = datetime.fromtimestamp(s.registered_at).strftime("%H:%M:%S")
                say(f"  {s.target}  registered {when}")
        else:
            say("  (none — menu 38 generates a QR session)")
        say(f"\n{C.BOLD}Active sharing:{C.RESET}")
        active = False
        for serial, proc in self.scrcpy_procs.items():
            state = "running" if proc.poll() is None else "ended"
            say(f"  scrcpy  {serial}  [{state}]")
            active = True
        for serial, mirror in self.mirrors.items():
            say(f"  browser mirror  {serial}  {mirror.url}")
            active = True
        if not active:
            say("  (none)")
        say(f"\n{C.BOLD}ADB devices:{C.RESET}")
        for d in self.adb.devices():
            say(f"  {d['serial']}  {d['state']}")

    def act_multi_sharing(self):
        if not self.ensure_adb():
            return
        devices = self.adb.ready_devices()
        if len(devices) < 2:
            warn(f"Only {len(devices)} authorized device(s) found. "
                 "Connect more phones (USB/Wi-Fi) first.")
            if devices and confirm("Start sharing for the single device anyway?"):
                self.start_sharing_for(devices[0]["serial"])
            return
        for d in devices:
            self.start_sharing_for(d["serial"])
        ok(f"Multi-device sharing started for {len(devices)} devices.")

    def act_check_scrcpy(self):
        scrcpy = find_tool("scrcpy")
        if scrcpy:
            try:
                out = subprocess.run([scrcpy, "--version"], capture_output=True,
                                     text=True, timeout=20)
                ok(f"scrcpy found: {scrcpy}")
                say((out.stdout or out.stderr).strip().splitlines()[0]
                    if (out.stdout or out.stderr).strip() else "")
            except OSError as exc:
                err(str(exc))
            return
        warn("scrcpy not found. Without it, menu 37 uses the slower browser mirror.")
        if os.name != "nt":
            info("Install: Linux `sudo apt install scrcpy`, macOS `brew install scrcpy`.")
            return
        if not confirm("Download official scrcpy (Genymobile GitHub) into tools\\ ?"):
            return
        try:
            info("Checking latest scrcpy release...")
            req = urllib.request.Request(
                "https://api.github.com/repos/Genymobile/scrcpy/releases/latest",
                headers={"User-Agent": f"{APP_NAME}/{VERSION}"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                release = json.loads(resp.read().decode("utf-8"))
            asset = next((a for a in release.get("assets", [])
                          if "win64" in a["name"] and a["name"].endswith(".zip")), None)
            if not asset:
                return err("No win64 asset in latest release.")
            tools = writable_tools_dir()
            zip_path = tools / asset["name"]
            download_file(asset["browser_download_url"], zip_path)
            safe_extract_zip(zip_path, tools)
            found = find_tool("scrcpy")
            ok(f"scrcpy installed: {found}") if found else err("Extracted but scrcpy.exe not found.")
        except Exception as exc:  # network / API errors shown plainly
            err(f"scrcpy download failed: {exc}")
            info("Manual download: https://github.com/Genymobile/scrcpy/releases")

    def act_record_screen(self):
        serial = self.device()
        if not serial:
            return
        duration = ask_int("Record seconds (max 180, no audio)", 30, 3, 180)
        remote = f"/sdcard/qodora-record-{self.stamp()}.mp4"
        info(f"Recording {duration}s on phone... keep using the phone normally.")
        res = self.adb.shell(f"screenrecord --time-limit {duration} {remote}",
                             serial=serial, timeout=duration + 60)
        if res.returncode not in (0, 124):
            self.show_result(res, limit=10)
        dest = self.out_dir("recordings") / Path(remote).name
        pull = self.adb.run(["pull", remote, str(dest)], serial=serial, timeout=900)
        self.show_result(pull, limit=10)
        if dest.exists():
            ok(f"Recording saved: {dest} ({dest.stat().st_size // 1048576} MB)")
            self.adb.shell(f"rm {shlex.quote(remote)}", serial=serial, timeout=30)

    def act_sync_folder(self):
        serial = self.device()
        if not serial:
            return
        say("  1. PC folder -> phone (adb push --sync, only changed files)")
        say("  2. Phone folder -> PC (adb pull)")
        direction = ask_int("Direction", 1, 1, 2)
        if direction == 1:
            local = Path(ask("PC folder")).expanduser()
            if not local.is_dir():
                return err("PC folder not found.")
            remote = self.ask_remote("Phone destination folder", "/sdcard/QodoraSync/")
            if remote:
                self.adb.shell(f"mkdir -p {shlex.quote(remote)}", serial=serial, timeout=30)
                self.show_result(self.adb.run(
                    ["push", "--sync", str(local) + os.sep, remote],
                    serial=serial, timeout=3600), limit=30)
        else:
            remote = self.ask_remote("Phone folder", "/sdcard/DCIM")
            if not remote:
                return
            dest = self.out_dir("sync") / f"{Path(remote).name}-{self.stamp()}"
            dest.mkdir(parents=True, exist_ok=True)
            self.show_result(self.adb.run(["pull", remote, str(dest)],
                                          serial=serial, timeout=3600), limit=30)
            ok(f"Synced to: {dest}")

    # ==================================================================
    # UTILITIES 47-55
    # ==================================================================
    def act_setup_adb(self):
        adb = self.adb.path()
        if adb:
            res = self.adb.run(["version"], timeout=20)
            ok(f"ADB found: {adb}")
            say(res.text.splitlines()[0] if res.text else "")
            if not confirm("Download fresh official platform-tools anyway?"):
                return
        if confirm("Download official Google platform-tools now?"):
            self._adb_install_tried = True
            self.install_adb_official()

    def act_pair_wireless(self):
        if not self.ensure_adb():
            return
        info("Phone: Developer options > Wireless debugging > Pair device with pairing code")
        target = ask("Pairing IP:port shown on phone (e.g. 192.168.1.6:37123)")
        if not valid_hostport(target) or ":" not in target:
            return err("Need IP:port exactly as shown on the pairing screen.")
        code = ask("6-digit pairing code")
        if not re.fullmatch(r"\d{6}", code):
            return err("Pairing code must be 6 digits.")
        res = self.adb.run(["pair", target, code], timeout=60)
        self.show_result(res, limit=10)
        if "success" in res.text.lower():
            ok("Paired. Now connect with the IP:port on the Wireless debugging main screen.")
            connect_target = ask("Connect IP:port (main wireless screen)",
                                 target.rsplit(":", 1)[0] + ":")
            if valid_hostport(connect_target) and ":" in connect_target:
                out = self.adb.run(["connect", connect_target], timeout=30)
                self.show_result(out, limit=5)
                if "connected" in out.text.lower():
                    self.selected = connect_target
                    self.save_config()

    def act_enable_tcpip(self):
        serial = self.device()
        if not serial:
            return
        if ":" in serial:
            warn("Selected device is already Wi-Fi. Connect USB first for this step.")
        info("Switching phone ADB to TCP/IP port 5555 (USB can be unplugged after)...")
        res = self.adb.run(["tcpip", "5555"], serial=serial, timeout=30)
        self.show_result(res, limit=5)
        time.sleep(2)
        route = self.adb.shell("ip route", serial=serial, timeout=20).text
        match = re.search(r"src\s+(\d+\.\d+\.\d+\.\d+)", route)
        if not match:
            addr = self.adb.shell("ip -f inet addr show wlan0", serial=serial,
                                  timeout=20).text
            match = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", addr)
        if match:
            target = f"{match.group(1)}:5555"
            out = self.adb.run(["connect", target], timeout=30)
            self.show_result(out, limit=5)
            if "connected" in out.text.lower():
                self.selected = target
                self.config["last_ip"] = match.group(1)
                self.save_config()
                ok(f"Wi-Fi ADB ready: {target}. Menu 37 can share this phone now.")
        else:
            warn("Could not read phone Wi-Fi IP. Check phone Wi-Fi, then menu 2.")

    def act_bugreport(self):
        serial = self.device()
        if not serial:
            return
        warn("Bug report can be 50-300 MB and take several minutes.")
        if not confirm("Create bug report zip?"):
            return
        dest = self.out_dir("reports") / f"bugreport-{self.stamp()}.zip"
        res = self.adb.run(["bugreport", str(dest)], serial=serial, timeout=1800)
        self.show_result(res, limit=15)
        if dest.exists():
            ok(f"Bug report: {dest} ({dest.stat().st_size // 1048576} MB)")

    def act_remote_keys(self):
        serial = self.device()
        if not serial:
            return
        keys = {"1": (4, "Back"), "2": (3, "Home"), "3": (187, "Recents"),
                "4": (26, "Power"), "5": (24, "Volume +"), "6": (25, "Volume -"),
                "7": (66, "Enter"), "8": (82, "Menu / unlock")}
        while True:
            say("\n  " + "  ".join(f"{k}.{v[1]}" for k, v in keys.items()) + "  0.Exit")
            choice = ask("Key")
            if choice in ("0", ""):
                break
            if choice in keys:
                code, label = keys[choice]
                self.adb.shell(f"input keyevent {code}", serial=serial, timeout=15)
                ok(label)

    def act_send_text(self):
        serial = self.device()
        if not serial:
            return
        text = ask("Text to type on phone (focus a text field first)")
        if text:
            escaped = text.replace(" ", "%s").replace("'", "")
            self.show_result(self.adb.shell(f"input text {shlex.quote(escaped)}",
                                            serial=serial, timeout=30), limit=5)

    def act_tap_swipe(self):
        serial = self.device()
        if not serial:
            return
        size = parse_wm_size(self.adb.shell("wm size", serial=serial, timeout=15).text)
        info(f"Screen size: {size[0]}x{size[1]}" if size else "Screen size unknown")
        say("  1. Tap\n  2. Swipe\n  3. Long press")
        choice = ask_int("Action", 1, 1, 3)
        x = ask_int("X", 500, 0, 10000)
        y = ask_int("Y", 1000, 0, 10000)
        if choice == 1:
            cmd = f"input tap {x} {y}"
        elif choice == 3:
            cmd = f"input swipe {x} {y} {x} {y} 800"
        else:
            x2 = ask_int("End X", x, 0, 10000)
            y2 = ask_int("End Y", y - 600, 0, 10000)
            ms = ask_int("Duration ms", 300, 50, 5000)
            cmd = f"input swipe {x} {y} {x2} {y2} {ms}"
        self.show_result(self.adb.shell(cmd, serial=serial, timeout=30), limit=5)

    def act_open_settings(self):
        serial = self.device()
        if not serial:
            return
        say("  1. Settings home\n  2. Developer options\n  3. Wireless debugging\n  4. About phone")
        choice = ask_int("Open", 1, 1, 4)
        action = {1: "android.settings.SETTINGS",
                  2: "android.settings.APPLICATION_DEVELOPMENT_SETTINGS",
                  3: "android.settings.WIRELESS_DEBUGGING_SETTINGS",
                  4: "android.settings.DEVICE_INFO_SETTINGS"}[choice]
        self.show_result(self.adb.shell(f"am start -a {action}",
                                        serial=serial, timeout=30), limit=10)

    def act_export_report(self):
        serial = self.device()
        if not serial:
            return
        report = {
            "tool": f"{APP_NAME} {VERSION}",
            "created": datetime.now().isoformat(timespec="seconds"),
            "serial": serial,
            "device": self.device_props(serial),
            "battery_raw": self.adb.shell("dumpsys battery", serial=serial,
                                          timeout=30).text,
            "storage": self.adb.shell("df -h", serial=serial, timeout=30).text,
            "third_party_packages": self.list_packages(serial, "third"),
        }
        stamp = self.stamp()
        json_path = self.out_dir("reports") / f"device-report-{stamp}.json"
        txt_path = self.out_dir("reports") / f"device-report-{stamp}.txt"
        json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        lines = [f"{APP_NAME} device report — {report['created']}", f"Serial: {serial}", ""]
        lines += [f"{k}: {v}" for k, v in report["device"].items()]
        lines += ["", "Storage:", report["storage"], "",
                  f"Third-party apps ({len(report['third_party_packages'])}):"]
        lines += report["third_party_packages"]
        txt_path.write_text("\n".join(lines), encoding="utf-8")
        ok(f"Report saved:\n  {txt_path}\n  {json_path}")

    # -- dispatch ---------------------------------------------------------
    def actions(self) -> dict:
        return {
            1: self.act_list_devices, 2: self.act_connect_wifi,
            3: self.act_disconnect, 4: self.act_device_info,
            5: self.act_restart, 6: self.act_check_connection,
            7: self.act_shell, 8: self.act_logs, 9: self.act_reboot,
            10: self.act_install_apk, 11: self.act_uninstall,
            12: self.act_list_packages, 13: self.act_package_info,
            14: self.act_clear_app, 15: self.act_force_stop,
            16: self.act_start_app, 17: self.act_backup_app,
            18: self.act_batch_install, 19: self.act_list_files,
            20: self.act_push_file, 21: self.act_pull_file,
            22: self.act_mkdir, 23: self.act_delete_remote,
            24: self.act_rename_remote, 25: self.act_file_info,
            26: self.act_screenshot, 27: self.act_pull_folder,
            28: self.act_battery, 29: self.act_memory, 30: self.act_cpu,
            31: self.act_storage, 32: self.act_processes,
            33: self.act_network, 34: self.act_sysprops,
            35: self.act_apps_with_size, 36: self.act_monitor,
            37: self.act_start_sharing, 38: self.act_generate_qr,
            39: self.act_custom_sharing, 40: self.act_stop_sharing,
            41: self.act_stop_all, 42: self.act_active_sessions,
            43: self.act_multi_sharing, 44: self.act_check_scrcpy,
            45: self.act_record_screen, 46: self.act_sync_folder,
            47: self.act_setup_adb, 48: self.act_pair_wireless,
            49: self.act_enable_tcpip, 50: self.act_bugreport,
            51: self.act_remote_keys, 52: self.act_send_text,
            53: self.act_tap_swipe, 54: self.act_open_settings,
            55: self.act_export_report,
        }

    def run(self) -> int:
        enable_windows_ansi()
        # First run on a PC without ADB: install it now, before the menu,
        # so "1. List devices" works immediately instead of erroring.
        if not self.adb.path():
            self.ensure_adb()
        actions = self.actions()
        while True:
            say(render_menu())
            if self.selected:
                info(f"Selected device: {self.selected}")
            raw = ask("Enter your choice (1-55, 99 to exit)")
            if raw == "99":
                self.stop_all_sharing(silent=True)
                say(f"{C.GREEN}Goodbye — {APP_NAME}{C.RESET}")
                return 0
            try:
                choice = int(raw)
            except ValueError:
                warn("Type a number 1-55, or 99 to exit.")
                continue
            action = actions.get(choice)
            if not action:
                warn("Invalid choice. Use 1-55, or 99 to exit.")
                continue
            say(f"\n{C.BOLD}== {choice}. {MENU_LABELS[choice]} =={C.RESET}")
            try:
                action()
            except KeyboardInterrupt:
                warn("Cancelled.")
            except Exception as exc:  # never crash the console on one action
                err(f"Action failed: {exc}")
            pause()

def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if argv and argv[0] in ("--version", "-v"):
        print(f"{APP_NAME} {VERSION}")
        return 0
    if argv and argv[0] == "--menu":
        enable_windows_ansi()
        print(render_menu())
        return 0
    if argv and argv[0] == "--setup-adb":
        enable_windows_ansi()
        app = PhantomDroid()
        if app.adb.path():
            print(f"ADB OK: {app.adb.path()}")
            return 0
        return 0 if app.ensure_adb() else 1
    if argv and argv[0] == "--check":
        adb = find_tool("adb")
        scrcpy = find_tool("scrcpy")
        print(f"ADB:    {adb or 'NOT FOUND (menu 47 installs official platform-tools)'}")
        print(f"scrcpy: {scrcpy or 'not found (browser mirror fallback; menu 44 installs)'}")
        try:
            import qrcode  # noqa: F401
            print("QR:     qrcode package OK")
        except ImportError:
            print("QR:     qrcode package missing (pip install qrcode)")
        print(f"LAN IP: {local_lan_ip()}")
        return 0
    return PhantomDroid().run()

if __name__ == "__main__":
    raise SystemExit(main())
