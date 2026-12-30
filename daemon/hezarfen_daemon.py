#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Hezarfen Cast - Universal Linux Screen Mirroring Daemon
Provides D-Bus service: org.hezarfen.Cast1 at /org/hezarfen/Cast1

Built-in Mirroring & Casting Engines:
  1. webos       - LG webOS Direct Engine (SSAP WebSocket wss://:3001 & ws://:3000 + DLNA)
  2. tizen       - Samsung Tizen SmartView Engine (SmartView WS/WSS :8001/:8002 + REST + DLNA)
  3. chromecast  - Android TV / Google TV / Chromecast Engine (PyChromecast :8009 + DIAL :8008)
  4. airplay     - Apple TV / AirPlay 2 Engine (Port :7000 PTTH /play + Live VA-API HLS .m3u8)
  5. dlna        - Universal DLNA / UPnP AVTransport Engine (LG, Samsung, Sony, Philips, TCL, Vestel)
  6. miracast    - Miracast Wi-Fi Direct P2P Engine (NetworkManager WifiP2P + Deepin NetworkDisplay)
  7. webreceiver - Universal Smart TV Web Receiver (MJPEG + VA-API H.264 fMP4 + Apple HLS .m3u8)
"""

import os
import re
import ssl
import sys
import hmac
import json
import stat
import time
import uuid
import shutil
import struct
import base64
import hashlib
import secrets
import plistlib
import select
import socket
import signal
import tempfile
import ipaddress
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib

DBUS_SERVICE_NAME = "org.hezarfen.Cast1"
DBUS_OBJECT_PATH = "/org/hezarfen/Cast1"
DBUS_INTERFACE = "org.hezarfen.Cast1"

def _parse_stream_port():
    try:
        p = int(os.environ.get("HEZARFEN_PORT", "8989"))
        if 1 <= p <= 65535:
            return p
    except Exception:
        pass
    return 8989


def _resolve_hls_dir():
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg:
        try:
            st = os.lstat(xdg)
            if not stat.S_ISLNK(st.st_mode) and stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid():
                return os.path.join(xdg, "hezarfen-cast-hls")
        except Exception:
            pass
    return tempfile.mkdtemp(prefix="hezarfen-cast-hls-")


STREAM_PORT = _parse_stream_port()
VAAPI_DEVICE = "/dev/dri/renderD128"
DAEMON_DIR = os.path.dirname(os.path.abspath(__file__))
if DAEMON_DIR not in sys.path:
    sys.path.insert(0, DAEMON_DIR)


def get_app_version():
    for candidate in (
        os.path.join(os.path.dirname(DAEMON_DIR), "VERSION"),
        "/usr/lib/hezarfen-cast/VERSION",
    ):
        try:
            if os.path.exists(candidate):
                with open(candidate, "r", encoding="utf-8") as f:
                    v = f.read().strip().lstrip("v")
                    if v:
                        return v
        except Exception:
            pass
    return "1.1.0"


APP_VERSION = get_app_version()

try:
    from hezarfen_webrtc import WebRTCManager, GST_WEBRTC_AVAILABLE, detect_gpu_label
except Exception as _webrtc_imp_err:
    print(f"[hezarfen-cast] WebRTC module load warning: {_webrtc_imp_err}", file=sys.stderr, flush=True)
    WebRTCManager = None
    GST_WEBRTC_AVAILABLE = False
    def detect_gpu_label():
        return "VA-API GPU H.264" if os.path.exists(VAAPI_DEVICE) else "x264 (CPU)"

try:
    from hezarfen_virtual_display import VirtualDisplayManager
except Exception as _vdisp_err:
    print(f"[hezarfen-cast] VirtualDisplay module load warning: {_vdisp_err}", file=sys.stderr, flush=True)
    VirtualDisplayManager = None

try:
    from hezarfen_extend_compositor import ExtendCompositor, canvas_client_rect, cleanup_hidden_windows
except Exception as _ecomp_err:
    print(f"[hezarfen-cast] Extend compositor load warning: {_ecomp_err}", file=sys.stderr, flush=True)
    ExtendCompositor = None
    canvas_client_rect = None
    def cleanup_hidden_windows(*_args, **_kwargs):
        return None

try:
    from hezarfen_updater import UpdateReminderManager, is_safe_release_url
except Exception as _upd_err:
    print(f"[hezarfen-cast] Updater module load warning: {_upd_err}", file=sys.stderr, flush=True)
    UpdateReminderManager = None
    def is_safe_release_url(_u):
        return False

WEB_RECEIVER_HTML = os.path.join(DAEMON_DIR, "web_receiver.html")
CONFIG_DIR = os.path.expanduser("~/.config/hezarfen-cast")
LG_KEYS_FILE = os.path.join(CONFIG_DIR, "lg_keys.json")
SAMSUNG_TOKENS_FILE = os.path.join(CONFIG_DIR, "samsung_tokens.json")
HLS_DIR = _resolve_hls_dir()
_HLS_SAFE_FILE_RE = re.compile(r"^(stream\.m3u8|seg_\d{5}\.ts)$")


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler)


def _safe_urlopen(req, timeout=1.5):
    return _NO_REDIRECT_OPENER.open(req, timeout=timeout)


def _is_valid_lan_ip(ip_str):
    try:
        addr = ipaddress.ip_address(str(ip_str).strip())
    except Exception:
        return False
    return bool(
        addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_unspecified
    )


def _is_safe_device_url(url, expected_host=None):
    try:
        parsed = urllib.parse.urlsplit(str(url or "").strip())
    except Exception:
        return False
    if parsed.scheme.lower() != "http" or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    host = parsed.hostname.strip()
    if not _is_valid_lan_ip(host):
        return False
    if expected_host and host != str(expected_host).strip():
        return False
    return True


def _ensure_secure_hls_dir():
    os.makedirs(HLS_DIR, mode=0o700, exist_ok=True)
    st = os.lstat(HLS_DIR)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise PermissionError("Insecure HLS directory ownership or type")
    os.chmod(HLS_DIR, 0o700)


def _cleanup_hls_files():
    try:
        st = os.lstat(HLS_DIR)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            return
        for fname in os.listdir(HLS_DIR):
            if _HLS_SAFE_FILE_RE.fullmatch(fname):
                try:
                    os.unlink(os.path.join(HLS_DIR, fname))
                except Exception:
                    pass
    except Exception:
        pass


def _log(msg):
    print(f"[hezarfen-cast] {msg}", file=sys.stderr, flush=True)


def _start_stderr_drain(proc, max_bytes=4096):
    buf = bytearray()
    if not proc or not proc.stderr:
        return buf

    def _drain():
        try:
            while True:
                chunk = proc.stderr.read(1024)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    del buf[:-max_bytes]
        except Exception:
            pass

    threading.Thread(target=_drain, daemon=True).start()
    return buf

ENGINE_CATALOG = [
    {
        "id": "auto",
        "name": "Auto (Best Engine per Device)",
        "brands": "All Smart TVs",
        "description": "Automatically selects the best low-latency engine for each TV or receiver",
    },
    {
        "id": "webos",
        "name": "LG webOS Direct (SSAP WSS + DLNA)",
        "brands": "LG webOS TV",
        "description": "Direct SSAP WebSocket (3001/3000) launch with GPU WebRTC / MSE receiver",
    },
    {
        "id": "tizen",
        "name": "Samsung Tizen SmartView (WS + DLNA)",
        "brands": "Samsung Smart TV",
        "description": "Connects to Samsung Tizen Smart TVs via SmartView API (8001/8002) and DLNA",
    },
    {
        "id": "chromecast",
        "name": "Android TV / Google Cast (Chromecast)",
        "brands": "Android TV, Google TV, Xiaomi, Sony, TCL, Philips",
        "description": "Streams WebRTC GPU H.264 + Opus (via DashCast) with live VA-API fMP4 fallback",
    },
    {
        "id": "airplay",
        "name": "Apple TV / AirPlay (Live HLS)",
        "brands": "Apple TV, Mac, LG/Samsung AirPlay 2",
        "description": "Streams live hardware H.264 HLS (.m3u8) to AirPlay receivers",
    },
    {
        "id": "dlna",
        "name": "DLNA / UPnP MediaRenderer (Universal TV)",
        "brands": "LG, Samsung, Sony, Philips, Vestel, Arçelik, Grundig, TCL",
        "description": "Streams live VA-API H.264 + AAC MPEG-TS over UPnP AVTransport SOAP",
    },
    {
        "id": "miracast",
        "name": "Miracast Wi-Fi Direct (Wireless Display)",
        "brands": "Miracast-capable TVs & Projectors",
        "description": "Direct routerless Wi-Fi P2P display casting via NetworkManager & NetworkDisplays",
    },
    {
        "id": "webreceiver",
        "name": "Universal Browser Receiver (WebRTC / MSE / HLS)",
        "brands": "Any Smart TV, Phone, Tablet, or PC Browser",
        "description": "Zero-install low-latency WebRTC GPU H.264, MSE fMP4, and HLS web receiver",
    },
]


def load_json_store(path):
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def save_json_store(path, data):
    tmp_path = None
    try:
        parent = os.path.dirname(path)
        os.makedirs(parent, mode=0o700, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=".tmp-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
        except Exception:
            try:
                os.close(fd)
            except Exception:
                pass
            raise
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


class MinimalWebSocket:
    """Dependency-free RFC 6455 WebSocket + TLS client for LG webOS SSAP & Samsung Tizen SmartView."""

    def __init__(self, host, port, path="/", use_ssl=False, timeout=4.0):
        self.host = host
        self.port = int(port)
        self.path = path
        self.use_ssl = bool(use_ssl)
        self.timeout = timeout
        self.sock = None
        self.rx_buf = bytearray()

    def connect(self):
        raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        try:
            if self.use_ssl:
                ctx = ssl._create_unverified_context()
                self.sock = ctx.wrap_socket(raw, server_hostname=self.host)
            else:
                self.sock = raw
            self.sock.settimeout(self.timeout)

            key = base64.b64encode(os.urandom(16)).decode("ascii")
            req = (
                f"GET {self.path} HTTP/1.1\r\n"
                f"Host: {self.host}:{self.port}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            )
            self.sock.sendall(req.encode("utf-8"))
            resp = b""
            while b"\r\n\r\n" not in resp:
                chunk = self.sock.recv(1024)
                if not chunk:
                    raise ConnectionError("WebSocket handshake closed early")
                resp += chunk
            hdr_bytes, remainder = resp.split(b"\r\n\r\n", 1)
            if remainder:
                self.rx_buf.extend(remainder)
            header_line = hdr_bytes.splitlines()[0].decode("utf-8", errors="ignore")
            if "101" not in header_line:
                raise ConnectionError(f"WebSocket upgrade failed: {header_line}")
        except Exception:
            self.close()
            try:
                raw.close()
            except Exception:
                pass
            raise

    def send_text(self, text):
        payload = text.encode("utf-8")
        mask_key = os.urandom(4)
        header = bytearray([0x81])  # FIN + text frame
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask_key)
        masked = bytearray(length)
        for i in range(length):
            masked[i] = payload[i] ^ mask_key[i % 4]
        self.sock.sendall(header + masked)

    def send_json(self, obj):
        self.send_text(json.dumps(obj))

    def recv_text(self):
        first2 = self._recv_exact(2)
        if not first2:
            return ""
        b1, b2 = first2[0], first2[1]
        opcode = b1 & 0x0F
        masked = (b2 & 0x80) != 0
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        mask_key = self._recv_exact(4) if masked else b""
        data = bytearray(self._recv_exact(length))
        if masked:
            for i in range(length):
                data[i] ^= mask_key[i % 4]
        if opcode == 0x8:  # Close
            return ""
        if opcode == 0x9:  # Ping -> send Pong
            self._send_pong(data)
            return self.recv_text()
        return data.decode("utf-8", errors="ignore")

    def recv_json(self):
        txt = self.recv_text()
        return json.loads(txt) if txt else {}

    def _send_pong(self, payload):
        try:
            mask_key = os.urandom(4)
            header = bytearray([0x8A, 0x80 | min(len(payload), 125)]) + mask_key
            masked = bytes(payload[i] ^ mask_key[i % 4] for i in range(min(len(payload), 125)))
            self.sock.sendall(header + masked)
        except Exception:
            pass

    def _recv_exact(self, n):
        buf = bytearray()
        if self.rx_buf:
            take = min(n, len(self.rx_buf))
            buf.extend(self.rx_buf[:take])
            del self.rx_buf[:take]
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
        return bytes(buf)

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None


def get_lan_ip(target_ip=None):
    """Return the host's primary LAN IPv4 address, preferring wired Ethernet over Wi-Fi on dual-homed subnets."""
    try:
        out = subprocess.check_output(["ip", "-4", "-o", "addr", "show"], text=True, timeout=2)
        candidates = []
        target_prefix = ".".join(str(target_ip).split(".")[:3]) + "." if (target_ip and "." in str(target_ip) and not str(target_ip).startswith("127.")) else ""
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            ifname = parts[1]
            if ifname == "lo" or ifname.startswith(("docker", "br-", "veth", "virbr", "tun", "tap")):
                continue
            for idx, tok in enumerate(parts):
                if tok == "inet" and idx + 1 < len(parts):
                    ip = parts[idx + 1].split("/")[0]
                    if ip.startswith(("127.", "169.254.")):
                        continue
                    is_wired = ifname.startswith(("eth", "enx", "enp", "eno", "ens"))
                    same_subnet = bool(target_prefix and ip.startswith(target_prefix))
                    candidates.append((same_subnet, is_wired, ip))
        if candidates:
            candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
            if target_prefix and candidates[0][0]:
                return candidates[0][2]
            if not target_prefix:
                return candidates[0][2]
    except Exception:
        pass

    probe_target = target_ip if target_ip and target_ip not in ("127.0.0.1", "localhost") else "8.8.8.8"
    if ":" in str(probe_target):
        probe_target = "8.8.8.8"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect((probe_target, 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    try:
        out = subprocess.check_output(["hostname", "-I"], text=True, timeout=2).strip()
        for part in out.split():
            if "." in part and not part.startswith("127.") and not part.startswith("169.254."):
                return part
    except Exception:
        pass
    return "127.0.0.1"


def get_all_lan_Subnets():
    """Return list of (interface_ip, subnet_prefix) for active non-container IPv4 interfaces."""
    subnets = []
    seen_prefixes = set()
    try:
        out = subprocess.check_output(["ip", "-4", "-o", "addr", "show", "up"], text=True, timeout=2)
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            ifname = parts[1]
            if ifname == "lo" or ifname.startswith(("docker", "br-", "veth", "virbr", "tun", "tap", "wg", "tailscale")):
                continue
            m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)/(\d+)", line)
            if m:
                ip = m.group(1)
                if not ip.startswith(("127.", "169.254.")):
                    prefix = ".".join(ip.split(".")[:3])
                    if prefix not in seen_prefixes:
                        seen_prefixes.add(prefix)
                        subnets.append((ip, prefix))
    except Exception:
        ip = get_lan_ip()
        if not ip.startswith("127."):
            subnets.append((ip, ".".join(ip.split(".")[:3])))
    return subnets


def detect_default_audio_monitor():
    """Detect PipeWire / PulseAudio default sink monitor source (never falls back to mic)."""
    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        sink = subprocess.check_output(
            ["pactl", "get-default-sink"], text=True, timeout=2, env=env, stderr=subprocess.DEVNULL
        ).strip()
        if sink and sink != "@DEFAULT_SINK@":
            return f"{sink}.monitor"
    except Exception:
        pass
    try:
        out = subprocess.check_output(
            ["pactl", "list", "short", "sources"], text=True, timeout=2, env=env, stderr=subprocess.DEVNULL
        )
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].endswith(".monitor"):
                return parts[1]
    except Exception:
        pass
    return ""


def _en_only(_tr_text, en_text):
    return en_text


def get_user_wallpaper_path():
    """Return the user's current desktop wallpaper file path from Deepin Appearance1 or GSettings."""
    candidates = []
    try:
        bus = dbus.SessionBus()
        app_obj = bus.get_object("org.deepin.dde.Appearance1", "/org/deepin/dde/Appearance1")
        app_iface = dbus.Interface(app_obj, "org.deepin.dde.Appearance1")
        uri = str(app_iface.GetCurrentWorkspaceBackground() or "").strip()
        if uri:
            candidates.append(uri)
    except Exception:
        pass

    try:
        out = subprocess.check_output(
            ["gsettings", "get", "com.deepin.wrap.gnome.desktop.background", "picture-uri"],
            text=True,
            timeout=1.0,
            stderr=subprocess.DEVNULL,
        ).strip()
        if out:
            candidates.append(out.strip("'").strip('"'))
    except Exception:
        pass

    candidates.append("/usr/share/backgrounds/default_background.jpg")

    for c in candidates:
        path = urllib.parse.unquote(c)
        if path.startswith("file://"):
            path = path[7:]
        if path and os.path.exists(path):
            return path
    return ""


def parse_open_windows():
    """Return list of open top-level user application windows for Extend / Window-Cast mode."""
    env = os.environ.copy()
    env.setdefault("DISPLAY", ":0")
    windows = []
    skip_titles = (
        "org.deepin.ds.dock",
        "Desktop",
        "HezarfenExtendedScreen",
        "Hezarfen Cast",
        "dde-desktop",
        "dde-launchpad",
        "gnome-shell",
        "plasmashell",
    )
    win_prefix = _en_only("Pencere", "Window")
    try:
        out = subprocess.check_output(
            ["wmctrl", "-l"], text=True, timeout=1.5, env=env, stderr=subprocess.DEVNULL
        )
        for line in out.splitlines():
            parts = line.split(None, 3)
            if len(parts) < 4:
                continue
            wid, desk, _host, title = parts
            title = title.strip()
            if not title or desk == "-1":
                continue
            if any(sk in title for sk in skip_titles):
                continue
            short_title = title if len(title) <= 34 else (title[:31] + "...")
            windows.append({
                "id": f"win-{wid}",
                "window_id": wid,
                "desktop": int(desk) if desk.lstrip("-").isdigit() else 0,
                "label": f"{win_prefix}: {short_title}",
                "width": 1920,
                "height": 1080,
                "x": 0,
                "y": 0,
                "primary": False,
                "mode": "extend",
            })
    except Exception:
        pass
    return windows


def parse_monitors(ignore_output=""):
    """Parse active monitors from xrandr --listmonitors, plus Extend / Second Screen options."""
    env = os.environ.copy()
    env.setdefault("DISPLAY", ":0")
    monitors = []
    total_w, total_h = 1920, 1080
    try:
        xr_out = subprocess.check_output(
            ["xrandr", "--current"], text=True, timeout=2, env=env, stderr=subprocess.DEVNULL
        )
        m_scr = re.search(r"current\s+(\d+)\s+x\s+(\d+)", xr_out)
        if m_scr:
            total_w, total_h = int(m_scr.group(1)), int(m_scr.group(2))
    except Exception:
        pass

    try:
        out = subprocess.check_output(
            ["xrandr", "--listmonitors"], text=True, timeout=2, env=env, stderr=subprocess.DEVNULL
        )
        for line in out.splitlines():
            line = line.strip()
            m = re.match(
                r"^(\d+):\s+(\S+)\s+(\d+)/\d+x(\d+)/\d+\+(\d+)\+(\d+)\s+(\S+)",
                line,
            )
            if m:
                idx, flags, w, h, x, y, name = m.groups()
                if ignore_output and name == ignore_output:
                    continue
                is_primary = "*" in flags
                w_i, h_i, x_i, y_i = int(w), int(h), int(x), int(y)
                w_even = w_i - (w_i % 2)
                h_even = h_i - (h_i % 2)
                n_low = name.lower()
                if is_primary:
                    friendly_mon = _en_only(f"1. Ana Ekran ({w_i}×{h_i})", f"1. Main Display ({w_i}×{h_i})")
                elif "hdmi" in n_low:
                    friendly_mon = _en_only(f"Harici Ekran • HDMI ({w_i}×{h_i})", f"External Display • HDMI ({w_i}×{h_i})")
                elif "dp" in n_low or "displayport" in n_low:
                    friendly_mon = _en_only(f"Harici Ekran • DP ({w_i}×{h_i})", f"External Display • DP ({w_i}×{h_i})")
                else:
                    friendly_mon = _en_only(f"Ekran • {name} ({w_i}×{h_i})", f"Display • {name} ({w_i}×{h_i})")
                monitors.append({
                    "id": name,
                    "window_id": "",
                    "label": friendly_mon,
                    "width": w_even,
                    "height": h_even,
                    "x": x_i,
                    "y": y_i,
                    "primary": is_primary,
                    "mode": "mirror",
                })
    except Exception:
        pass

    if not monitors:
        monitors.append({
            "id": "eDP",
            "window_id": "",
            "label": _en_only("1. Ana Ekran (1920×1200)", "1. Main Display (1920×1200)"),
            "width": 1920,
            "height": 1200,
            "x": 0,
            "y": 0,
            "primary": True,
            "mode": "mirror",
        })

    monitors.sort(key=lambda item: (0 if item.get("primary") else 1, item["id"]))

    if len(monitors) > 1:
        tw_even = total_w - (total_w % 2)
        th_even = total_h - (total_h % 2)
        monitors.append({
            "id": "all",
            "window_id": "",
            "label": _en_only(f"Tüm Ekranlar Birleşik ({total_w}×{total_h})", f"All Displays Combined ({total_w}×{total_h})"),
            "width": tw_even,
            "height": th_even,
            "x": 0,
            "y": 0,
            "primary": False,
            "mode": "mirror",
        })

    # Add Extend Display (2. Ekran / Çalışma Alanı 2) & individual application window extend options
    prim_x = monitors[0]["x"] if monitors else 0
    prim_y = monitors[0]["y"] if monitors else 0
    monitors.append({
        "id": "extend-ws2",
        "window_id": "",
        "label": _en_only("Boş 2. Ekran • Genişlet (1920×1080)", "Empty 2nd Screen • Extend (1920×1080)"),
        "width": 1920,
        "height": 1080,
        "x": prim_x,
        "y": prim_y,
        "primary": False,
        "mode": "extend",
    })
    monitors.extend(parse_open_windows())
    return monitors


def unescape_avahi(s):
    """Decode Avahi decimal byte escapes (e.g. \\091 -> '[', \\226\\128\\153 -> UTF-8 apostrophe)."""
    if not s:
        return ""
    out = bytearray()
    i = 0
    n = len(s)
    while i < n:
        if s[i] == "\\" and i + 3 < n and s[i + 1 : i + 4].isdigit():
            val = int(s[i + 1 : i + 4])
            if 0 <= val <= 255:
                out.append(val)
                i += 4
                continue
        out.extend(s[i].encode("utf-8"))
        i += 1
    return out.decode("utf-8", errors="replace")


def is_computer_or_non_tv(name="", model="", txt=""):
    """Return True if the discovered mDNS/UPnP/network node is a personal computer/laptop (MacBook, iMac, PC) rather than a TV."""
    n = (name or "").lower()
    m = (model or "").lower()
    t = (txt or "").lower()

    # Built-in Virtual TV on localhost is allowed
    if "[sanal tv]" in n or "pc test ekranı" in n:
        return False

    # 1. Check mDNS / UPnP hardware model identifiers (macOS ControlCenter AirPlay advertises model=Mac14,7 / MacBookPro / iMac / etc.)
    if m:
        if m.startswith(("mac", "imac", "powermac", "xserve", "pc", "win", "linux", "ubuntu", "deepin", "x86")):
            return True
        if any(k in m for k in ("macbook", "imac", "macmini", "macstudio", "macpro", "laptop", "desktop", "workstation", "notebook")):
            return True

    if any(
        pat in t
        for pat in (
            "model=mac",
            "model=imac",
            "osxvers=",
            "workstation",
            "ubuntu",
            "debian",
            "deepin",
        )
    ):
        return True

    # 2. Check friendly name for computer/laptop keywords
    comp_keywords = (
        "macbook",
        "imac",
        "mac mini",
        "macmini",
        "mac studio",
        "macstudio",
        "mac pro",
        "macpro",
        "mbp",
        "mba",
        "mbk",
        "laptop",
        "notebook",
        "desktop",
        "workstation",
        "thinkpad",
        "ideapad",
        "zenbook",
        "vivobook",
        "matebook",
        "elitebook",
        "probook",
        "latitude",
        "optiplex",
        "pavilion",
        "legion",
        "monster",
        "excalibur",
        "tulpar",
        "abra",
        "casper",
        "computer",
        "epson",
        "laserjet",
        "deskjet",
        "officejet",
        "envy",
        "canon",
        "pixma",
        "brother",
        "printer",
        "scanner",
        "xerox",
        "ricoh",
        "kyocera",
        "lexmark",
    )
    if any(k in n for k in comp_keywords):
        return True

    if re.search(r"\b(pc|mac|desktop|laptop)\b", n):
        return True

    return False


def infer_brand(text):
    """Infer TV brand from friendly name, manufacturer, or model string."""
    t = (text or "").lower()
    if re.search(r"\blg\b", t) or "webos" in t:
        return "LG"
    if "samsung" in t or "tizen" in t:
        return "Samsung"
    if "sony" in t or "bravia" in t:
        return "Sony"
    if "philips" in t:
        return "Philips"
    if "tcl" in t:
        return "TCL"
    if "vestel" in t or "arcelik" in t or "beko" in t or "grundig" in t:
        return "Smart TV"
    if "xiaomi" in t or "mi " in t or "mibox" in t:
        return "Xiaomi"
    if "apple" in t or "airplay" in t:
        return "Apple"
    if "chromecast" in t or "android" in t or "google" in t or "shield" in t:
        return "Android TV"
    return "Smart TV"


class FastStreamingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def _start_extend_feeder(daemon, proc, comp):
    """Feed raw composited frames into an ffmpeg process for the Extend canvas."""
    if not comp or ExtendCompositor is None:
        return None
    stop_epoch = daemon.stop_epoch if daemon else 0

    def _run():
        try:
            ec = ExtendCompositor(
                comp.get("canvas_wid", ""),
                comp.get("display"),
                comp.get("fps", 20),
            )
            ec.feed(proc, lambda: bool(daemon is not None and daemon.stop_epoch != stop_epoch))
        except Exception as exc:
            _log(f"extend compositor error: {exc}")

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t


class StreamHandler(BaseHTTPRequestHandler):
    """Multi-format live screen & audio HTTP/WebSocket streaming handler (WS-Binary, MPEG-TS, fMP4, HLS .m3u8, MJPEG, AAC)."""

    daemon_ref = None
    protocol_version = "HTTP/1.1"
    timeout = 15

    def setup(self):
        try:
            self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.request.settimeout(self.timeout)
        except Exception:
            pass
        super().setup()

    def log_message(self, fmt, *args):
        pass

    @staticmethod
    def _strip_host_port(host_hdr):
        val = (host_hdr or "").strip()
        if not val:
            return ""
        if val.startswith("["):
            end = val.find("]")
            if end > 1:
                return val[1:end].lower()
            return ""
        if ":" in val:
            return val.split(":", 1)[0].strip().lower()
        return val.lower()

    def _check_host_and_origin(self, daemon):
        host_hdr = self.headers.get("Host", "").strip()
        host_name = self._strip_host_port(host_hdr)
        if daemon and host_name:
            allowed = {h.lower() for h in daemon.get_allowed_hosts() if h}
            if host_name not in allowed:
                self._send_json(403, {"error": "forbidden host"})
                return False
        origin = self.headers.get("Origin", "").strip()
        if origin:
            if origin.lower() == "null":
                self._send_json(403, {"error": "forbidden origin"})
                return False
            try:
                parsed_org = urllib.parse.urlsplit(origin)
            except Exception:
                self._send_json(403, {"error": "forbidden origin"})
                return False
            org_host = (parsed_org.hostname or "").lower()
            if parsed_org.scheme.lower() != "http" or not org_host:
                self._send_json(403, {"error": "forbidden origin"})
                return False
            if host_name and org_host != host_name:
                self._send_json(403, {"error": "forbidden origin"})
                return False
            if ":" in host_hdr and not host_hdr.startswith("["):
                host_port = host_hdr.rsplit(":", 1)[-1]
                org_port = str(parsed_org.port or 80)
                if host_port.isdigit() and org_port != host_port:
                    self._send_json(403, {"error": "forbidden origin"})
                    return False
        return True

    def _extract_token(self):
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        tok = (qs.get("k") or [""])[0].strip()
        if tok:
            return tok
        return self.headers.get("X-Hezarfen-Token", "").strip()

    def _add_dlna_headers(self, content_type):
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Accept-Ranges", "none")
        self.send_header("transferMode.dlna.org", "Streaming")
        if content_type == "video/mp2t":
            self.send_header(
                "contentFeatures.dlna.org",
                "DLNA.ORG_PN=AVC_TS_MP_HD_AAC_MULT5;DLNA.ORG_OP=00;DLNA.ORG_CI=1;DLNA.ORG_FLAGS=8d700000000000000000000000000000",
            )
        else:
            self.send_header(
                "contentFeatures.dlna.org",
                "DLNA.ORG_OP=00;DLNA.ORG_CI=1;DLNA.ORG_FLAGS=8d700000000000000000000000000000",
            )
        self.send_header("Connection", "close")

    def do_HEAD(self):
        path = self.path.split("?")[0]
        daemon = self.daemon_ref
        if not self._check_host_and_origin(daemon):
            return
        if path in ("/stream.ts", "/stream.mp4", "/stream.m3u8", "/stream.mjpeg"):
            if not daemon or not daemon.is_cast_active() or not daemon.verify_session_token(self._extract_token()):
                self.send_response(403)
                self.send_header("Connection", "close")
                self.end_headers()
                return
        if path == "/stream.ts":
            self.send_response(200)
            self._add_dlna_headers("video/mp2t")
            self.end_headers()
        elif path == "/stream.mp4":
            self.send_response(200)
            self._add_dlna_headers("video/mp4")
            self.end_headers()
        elif path == "/stream.m3u8":
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Connection", "close")
            self.end_headers()
        elif path == "/stream.mjpeg":
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace;boundary=ffmpeg")
            self.send_header("Connection", "close")
            self.end_headers()
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Connection", "close")
            self.end_headers()

    def _send_json(self, status_code, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        if not self._check_host_and_origin(self.daemon_ref):
            return
        self.send_response(204)
        self.send_header("Connection", "close")
        self.end_headers()

    def do_POST(self):
        path = self.path.split("?")[0]
        daemon = self.daemon_ref
        if not daemon:
            self._send_json(503, {"error": "daemon unavailable"})
            return
        if not self._check_host_and_origin(daemon):
            return

        ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self._send_json(415, {"error": "unsupported media type"})
            return

        try:
            clen = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            self._send_json(400, {"error": "invalid content-length"})
            return
        if clen < 0:
            self._send_json(400, {"error": "invalid content-length"})
            return
        if clen > 131072:
            self._send_json(413, {"error": "payload too large"})
            return

        raw = self.rfile.read(clen) if clen > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8", errors="ignore")) if raw.strip() else {}
        except Exception:
            self._send_json(400, {"error": "invalid json"})
            return
        if not isinstance(body, dict):
            self._send_json(400, {"error": "json object required"})
            return

        if not daemon.is_cast_active():
            self._send_json(410, {"stopped": True, "error": "cast stopped"})
            return
        if not daemon.verify_session_token(self._extract_token()):
            self._send_json(403, {"error": "unauthorized"})
            return

        client_ip = self.client_address[0]

        if path == "/api/webrtc/start":
            if daemon.active_protocol in ("dlna", "airplay", "miracast"):
                self._send_json(503, {"error": "different engine active"})
                return
            if not daemon.webrtc or not daemon.webrtc.available:
                self._send_json(503, {"error": "webrtc unavailable"})
                return
            daemon.touch_web_client()
            mon = daemon.get_selected_monitor_geometry()
            with daemon.lock:
                quality = daemon.quality
                audio_enabled = daemon.audio_enabled
            audio_src = detect_default_audio_monitor() if audio_enabled else ""
            sid, sdp, err = daemon.webrtc.create_session(client_ip, mon, quality, audio_enabled, audio_src)
            if err or not sid:
                self._send_json(500, {"error": err or "webrtc start failed"})
                return
            self._send_json(200, {
                "session_id": sid,
                "type": "offer",
                "sdp": sdp,
                "audio": bool(audio_enabled and audio_src),
                "quality": quality,
                "config_epoch": daemon.config_epoch,
            })
            return

        if path == "/api/webrtc/answer":
            sid = str(body.get("session_id", "")).strip()
            sdp = str(body.get("sdp", ""))
            if not sid or not sdp or not daemon.webrtc:
                self._send_json(400, {"error": "missing session_id or sdp"})
                return
            ok, err = daemon.webrtc.set_answer(sid, sdp)
            if not ok:
                self._send_json(400, {"error": err or "answer rejected"})
                return
            daemon.touch_web_client()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/webrtc/stop":
            sid = str(body.get("session_id", "")).strip()
            if sid and daemon.webrtc:
                daemon.webrtc.close_session(sid)
            self._send_json(200, {"ok": True})
            return

        if path == "/api/webrtc/stats":
            daemon.touch_web_client()
            daemon.record_client_stats(client_ip, body)
            self._send_json(200, {"ok": True})
            return

        self._send_json(404, {"error": "not found"})

    def do_GET(self):
        path = self.path.split("?")[0]
        daemon = self.daemon_ref
        if not self._check_host_and_origin(daemon):
            return

        if path in ("/", "/index.html"):
            try:
                with open(WEB_RECEIVER_HTML, "rb") as f:
                    body = f.read()
            except Exception:
                body = b"<h1>Hezarfen Cast Active</h1>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/status":
            if not daemon or not daemon.verify_session_token(self._extract_token()):
                self._send_json(403, {"error": "unauthorized"})
                return
            daemon.touch_web_client()
            state = daemon.get_state_dict()
            body = json.dumps(state).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            return

        # Apple TV / AirPlay / Safari Live HLS Playlist & Segments
        if path == "/stream.m3u8" or path.startswith("/hls/"):
            if not daemon or not daemon.is_cast_active():
                self.send_response(410)
                self.send_header("Connection", "close")
                self.end_headers()
                return
            tok = self._extract_token()
            seg_name = ""
            if path.startswith("/hls/"):
                parts = [p for p in path.split("/") if p]
                if len(parts) == 3 and parts[0] == "hls":
                    tok = tok or parts[1]
                    seg_name = parts[2]
                elif len(parts) == 2 and parts[0] == "hls":
                    seg_name = parts[1]
            if not daemon.verify_session_token(tok):
                self.send_response(403)
                self.send_header("Connection", "close")
                self.end_headers()
                return
            daemon.ensure_hls_stream()
            daemon.notify_client_connected(self.client_address[0], path)
            if path == "/stream.m3u8":
                m3u8_file = os.path.join(HLS_DIR, "stream.m3u8")
                deadline = time.time() + 3.5
                while not os.path.exists(m3u8_file) and time.time() < deadline:
                    time.sleep(0.15)
                try:
                    fd = os.open(m3u8_file, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                    with os.fdopen(fd, "rb") as f:
                        data = f.read(262144)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-cache, no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(data)
                    return
                except Exception:
                    pass
            else:
                if re.fullmatch(r"seg_\d{5}\.ts", seg_name):
                    seg_file = os.path.join(HLS_DIR, seg_name)
                    try:
                        fd = os.open(seg_file, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                        with os.fdopen(fd, "rb") as f:
                            st_f = os.fstat(f.fileno())
                            if stat.S_ISREG(st_f.st_mode):
                                data = f.read()
                                self.send_response(200)
                                self.send_header("Content-Type", "video/mp2t")
                                self.send_header("Content-Length", str(len(data)))
                                self.send_header("Connection", "close")
                                self.end_headers()
                                self.wfile.write(data)
                                return
                    except Exception:
                        pass
            self.send_response(404)
            self.send_header("Connection", "close")
            self.end_headers()
            return

        # Hardware-Accelerated MSE fMP4 over Binary WebSocket (Fallback when WebRTC is unsupported)
        if path == "/ws-fmp4" and "websocket" in self.headers.get("Upgrade", "").lower():
            if not daemon or not daemon.is_cast_active():
                self.send_response(410)
                self.send_header("Connection", "close")
                self.end_headers()
                return
            if not daemon.verify_session_token(self._extract_token()):
                self.send_response(403)
                self.send_header("Connection", "close")
                self.end_headers()
                return
            if daemon.active_protocol in ("dlna", "airplay", "miracast"):
                self.send_response(503)
                self.send_header("Connection", "close")
                self.end_headers()
                return
            self._serve_ws_fmp4(daemon)
            return

        # Legacy Binary WebSocket JPEG Stream (Last-resort fallback for non-WebRTC/non-MSE TVs)
        if path == "/ws-stream" and "websocket" in self.headers.get("Upgrade", "").lower():
            if not daemon or not daemon.is_cast_active():
                self.send_response(410)
                self.send_header("Connection", "close")
                self.end_headers()
                return
            if not daemon.verify_session_token(self._extract_token()):
                self.send_response(403)
                self.send_header("Connection", "close")
                self.end_headers()
                return
            if daemon.active_protocol in ("dlna", "airplay", "miracast"):
                self.send_response(503)
                self.send_header("Connection", "close")
                self.end_headers()
                return
            self._serve_ws_stream(daemon)
            return

        # Zero-Freeze Latest-Frame Endpoint (HTTP/1.1 Keep-Alive, 0 WebKit memory leak, 0 queue lag)
        if path == "/frame.jpg":
            if (
                not daemon
                or not daemon.is_cast_active()
                or daemon.active_protocol in ("dlna", "airplay", "miracast")
            ):
                self.send_response(410)
                self.send_header("Connection", "close")
                self.end_headers()
                return
            if not daemon.verify_session_token(self._extract_token()):
                self.send_response(403)
                self.send_header("Connection", "close")
                self.end_headers()
                return
            daemon.notify_client_connected(self.client_address[0], path)
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            after_seq = 0
            try:
                after_seq = int(qs.get("after", ["0"])[0])
            except Exception:
                after_seq = 0
            frame_bytes, seq = daemon.get_latest_jpeg_frame(after_seq=after_seq, timeout=0.22)
            if not frame_bytes or (after_seq > 0 and seq <= after_seq):
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.send_header("X-Frame-Seq", str(seq))
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(frame_bytes)))
            self.send_header("X-Frame-Seq", str(seq))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(frame_bytes)
            self.wfile.flush()
            return

        if path in ("/stream.ts", "/stream.mp4", "/stream.mjpeg", "/stream.aac"):
            if not daemon or not daemon.is_cast_active():
                self.send_response(410)
                self.send_header("Connection", "close")
                self.end_headers()
                return
            if not daemon.verify_session_token(self._extract_token()):
                self.send_response(403)
                self.send_header("Connection", "close")
                self.end_headers()
                return
            if path in ("/stream.mjpeg", "/stream.aac") and (
                daemon.active_protocol in ("dlna", "airplay", "miracast")
            ):
                self.send_response(503)
                self.send_header("Connection", "close")
                self.end_headers()
                return
            client_ip = self.client_address[0]
            daemon.notify_client_connected(client_ip, path)
            try:
                self._serve_ffmpeg_stream(path, daemon)
            finally:
                daemon.notify_client_disconnected(client_ip, path)
            return

        self.send_response(404)
        self.send_header("Connection", "close")
        self.end_headers()

    def _serve_ws_stream(self, daemon):
        self.close_connection = True
        ws_key = self.headers.get("Sec-WebSocket-Key", "").strip()
        if not ws_key or not daemon:
            self.send_response(400)
            self.send_header("Connection", "close")
            self.end_headers()
            return

        accept = base64.b64encode(
            hashlib.sha1((ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")

        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        self.wfile.flush()

        sock = self.request
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(8.0)
        except Exception:
            pass

        client_ip = self.client_address[0]
        stop_epoch = daemon.stop_epoch
        daemon.notify_client_connected(client_ip, "/ws-stream")
        last_seq = 0
        in_flight = 0
        last_send_ts = 0.0
        rx_buf = bytearray()

        def drain_ws_rx(wait_sec):
            nonlocal in_flight
            rlist, _, _ = select.select([sock], [], [], wait_sec)
            if not rlist:
                return True
            chunk = sock.recv(4096)
            if not chunk:
                return False
            rx_buf.extend(chunk)
            if len(rx_buf) > 131072:
                return False
            while len(rx_buf) >= 2:
                b0 = rx_buf[0]
                b1 = rx_buf[1]
                opcode = b0 & 0x0F
                masked = (b1 & 0x80) != 0
                plen = b1 & 0x7F
                hdr_len = 2
                if plen == 126:
                    if len(rx_buf) < 4:
                        break
                    plen = struct.unpack("!H", rx_buf[2:4])[0]
                    hdr_len = 4
                elif plen == 127:
                    if len(rx_buf) < 10:
                        break
                    plen = struct.unpack("!Q", rx_buf[2:10])[0]
                    hdr_len = 10
                if plen > 65536:
                    return False
                total_len = hdr_len + (4 if masked else 0) + plen
                if len(rx_buf) < total_len:
                    break
                payload = bytes(rx_buf[hdr_len + (4 if masked else 0) : total_len])
                if masked and plen > 0:
                    mkey = rx_buf[hdr_len : hdr_len + 4]
                    payload = bytes(payload[i] ^ mkey[i & 3] for i in range(plen))
                del rx_buf[:total_len]

                if opcode == 0x08:  # Close
                    try:
                        sock.sendall(b"\x88\x00")
                    except Exception:
                        pass
                    return False
                if opcode == 0x09:  # Ping -> Pong
                    if len(payload) < 126:
                        sock.sendall(struct.pack("!BB", 0x8A, len(payload)) + payload)
                elif opcode in (0x01, 0x02):  # Client ACK
                    in_flight = max(0, in_flight - 1)
            return True

        try:
            while daemon.stop_epoch == stop_epoch:
                if not drain_ws_rx(0.0):
                    return

                if in_flight >= 2:
                    if (time.time() - last_send_ts) < 0.25:
                        if not drain_ws_rx(0.003):
                            return
                        continue
                    # Safety release if an ACK was lost on Wi-Fi
                    in_flight = 0

                frame_bytes, seq = daemon.get_latest_jpeg_frame(after_seq=last_seq, timeout=0.22)
                if daemon.stop_epoch != stop_epoch:
                    try:
                        sock.sendall(b"\x88\x00")
                    except Exception:
                        pass
                    return
                if not frame_bytes or seq <= last_seq:
                    continue

                last_seq = seq
                n = len(frame_bytes)
                if n < 126:
                    ws_hdr = struct.pack("!BB", 0x82, n)
                elif n <= 65535:
                    ws_hdr = struct.pack("!BBH", 0x82, 126, n)
                else:
                    ws_hdr = struct.pack("!BBQ", 0x82, 127, n)

                if hasattr(sock, "sendmsg"):
                    sent = 0
                    total = len(ws_hdr) + n
                    mv_hdr = memoryview(ws_hdr)
                    mv_body = memoryview(frame_bytes)
                    while sent < total:
                        if sent < len(ws_hdr):
                            s = sock.sendmsg([mv_hdr[sent:], mv_body])
                        else:
                            s = sock.sendmsg([mv_body[sent - len(ws_hdr) :]])
                        if s <= 0:
                            raise BrokenPipeError()
                        sent += s
                else:
                    sock.sendall(ws_hdr + frame_bytes)

                in_flight += 1
                last_send_ts = time.time()
        except (BrokenPipeError, ConnectionResetError, socket.timeout, OSError):
            pass
        finally:
            daemon.notify_client_disconnected(client_ip, "/ws-stream")

    def _ws_send_binary(self, sock, data):
        n = len(data)
        if n < 126:
            ws_hdr = struct.pack("!BB", 0x82, n)
        elif n <= 65535:
            ws_hdr = struct.pack("!BBH", 0x82, 126, n)
        else:
            ws_hdr = struct.pack("!BBQ", 0x82, 127, n)
        sock.sendall(ws_hdr + data)

    def _build_fmp4_cmd(self, daemon, is_mse=False):
        mon = daemon.get_selected_monitor_geometry() if daemon else {
            "width": 1920, "height": 1200, "x": 0, "y": 0
        }
        quality = daemon.quality if daemon else "1080p60"
        audio_enabled = daemon.audio_enabled if daemon else True
        display = os.environ.get("DISPLAY", ":0")

        w, h, x, y = mon["width"], mon["height"], mon["x"], mon["y"]
        win_id = mon.get("window_id", "")
        comp = None
        if mon.get("compositor") and ExtendCompositor is not None:
            comp = {
                "canvas_wid": str(mon.get("window_id", "") or ""),
                "display": display,
                "fps": 20,
            }
            win_id = ""
        elif mon.get("grab_region"):
            win_id = ""
        target_w = 1920 if "1080" in quality else 1280
        target_h = 1080 if target_w == 1920 else 720
        fps = "60" if "60" in quality else "30"
        gop = "30" if fps == "60" else "30"
        if target_w == 1920:
            bv = "6000k" if fps == "60" else "4500k"
            bufsize = "3000k"
        else:
            bv = "4000k" if fps == "60" else "2800k"
            bufsize = "2000k"

        env = os.environ.copy()
        env["DISPLAY"] = display
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")

        audio_src = detect_default_audio_monitor()
        use_vaapi = os.path.exists(VAAPI_DEVICE) and (daemon.vaapi_available if daemon else True)

        cmd = [
            "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "warning",
            "-flags", "+low_delay",
            "-filter_threads", "2",
        ]
        if use_vaapi:
            cmd += ["-vaapi_device", VAAPI_DEVICE]

        # Both sound and picture carry real-time (wallclock) timestamps from the same
        # clock. That keeps audio and video in step even if a frame is late, so a long
        # cast never drifts and any TV buffering delay is the same for both.
        if audio_enabled and audio_src:
            cmd += [
                "-f", "pulse", "-fragment_size", "1024", "-thread_queue_size", "512",
                "-use_wallclock_as_timestamps", "1", "-i", audio_src,
            ]
        else:
            cmd += [
                "-f", "lavfi", "-thread_queue_size", "32",
                "-use_wallclock_as_timestamps", "1",
                "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
            ]

        if comp:
            cmd += [
                "-f", "rawvideo", "-pix_fmt", "rgb24",
                "-thread_queue_size", "16",
                "-use_wallclock_as_timestamps", "1",
                "-framerate", str(comp["fps"]),
                "-video_size", f"{w}x{h}",
                "-i", "pipe:0",
            ]
        else:
            cmd += [
                "-f", "x11grab", "-draw_mouse", "1",
                "-thread_queue_size", "16",
                "-use_wallclock_as_timestamps", "1",
                "-framerate", fps,
            ]
            if win_id:
                cmd += ["-window_id", win_id, "-i", display]
            else:
                cmd += ["-video_size", f"{w}x{h}", "-i", f"{display}+{x},{y}"]

        cmd += ["-map", "1:v:0", "-map", "0:a:0"]

        exact_fit = (not win_id) and (not comp) and (w == target_w) and (h == target_h)
        if use_vaapi:
            if exact_fit:
                vf_vaapi = "scale=out_color_matrix=bt709,format=nv12,hwupload"
            else:
                vf_vaapi = (
                    f"scale=w={target_w}:h={target_h}:force_original_aspect_ratio=decrease:flags=bicubic:out_color_matrix=bt709:threads=4,"
                    f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,format=nv12,hwupload"
                )
            cmd += [
                "-vf", vf_vaapi,
                "-c:v", "h264_vaapi", "-rc_mode", "CBR",
                "-b:v", bv, "-bufsize", bufsize,
                "-async_depth", "1",
                "-profile:v", "main", "-level", "4.2",
                "-g", gop, "-bf", "0",
                "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
            ]
        else:
            if exact_fit:
                vf_cpu = "scale=out_color_matrix=bt709,format=yuv420p"
            else:
                vf_cpu = (
                    f"scale=w={target_w}:h={target_h}:force_original_aspect_ratio=decrease:flags=bicubic:out_color_matrix=bt709:threads=4,"
                    f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,format=yuv420p"
                )
            cmd += [
                "-vf", vf_cpu,
                "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                "-profile:v", "main",
                "-b:v", bv, "-maxrate", bv, "-bufsize", bufsize, "-g", gop, "-bf", "0",
                "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
            ]

        # Fill tiny capture gaps without touching the shared wallclock time line.
        cmd += [
            "-af", "aresample=async=1000",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-max_delay", "0", "-flush_packets", "1",
        ]
        return cmd, env, comp

    def _serve_ws_fmp4(self, daemon):
        self.close_connection = True
        ws_key = self.headers.get("Sec-WebSocket-Key", "").strip()
        if not ws_key or not daemon:
            self.send_response(400)
            self.send_header("Connection", "close")
            self.end_headers()
            return

        accept = base64.b64encode(
            hashlib.sha1((ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        self.wfile.flush()

        sock = self.request
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(25.0)
        except Exception:
            pass

        client_ip = self.client_address[0]
        stop_epoch = daemon.stop_epoch
        daemon.notify_client_connected(client_ip, "/ws-fmp4")
        proc = None
        try:
            cmd, env, comp = self._build_fmp4_cmd(daemon, is_mse=True)
            cmd += [
                "-movflags", "+frag_keyframe+empty_moov+default_base_moof+omit_tfhd_offset",
                "-frag_duration", "120000",
                "-f", "mp4", "pipe:1",
            ]
            if "-f" in cmd and "pulse" in cmd:
                daemon.ensure_audio_keepalive()
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE if comp else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                bufsize=0,
            )
            err_buf = _start_stderr_drain(proc)
            daemon.register_stream_process(proc, is_video_stream=True)
            _start_extend_feeder(daemon, proc, comp)
            fd = proc.stdout.fileno()
            while daemon.stop_epoch == stop_epoch:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                self._ws_send_binary(sock, chunk)
        except (BrokenPipeError, ConnectionResetError, socket.timeout, OSError):
            pass
        except Exception as exc:
            _log(f"ws-fmp4 error: {exc}")
        finally:
            if proc:
                daemon.unregister_stream_process(proc)
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except Exception:
                    pass
                if proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=0.8)
                    except Exception:
                        try:
                            proc.kill()
                            proc.wait(timeout=0.5)
                        except Exception:
                            pass
                try:
                    if proc.stderr:
                        proc.stderr.close()
                    err_txt = bytes(err_buf).decode("utf-8", errors="ignore").strip() if "err_buf" in locals() else ""
                    if err_txt and proc.returncode not in (0, -15, -9, None):
                        _log(f"ws-fmp4 ffmpeg ({proc.returncode}): {err_txt[-400:]}")
                except Exception:
                    pass
            daemon.notify_client_disconnected(client_ip, "/ws-fmp4")

    def _serve_ffmpeg_stream(self, path, daemon):
        if path in ("/stream.mp4", "/stream.ts"):
            range_hdr = self.headers.get("Range", "").strip()
            if range_hdr.startswith("bytes="):
                start_str = range_hdr[6:].split("-")[0].strip()
                if start_str and start_str != "0":
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */*")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
        try:
            self.request.settimeout(30.0)
        except Exception:
            pass
        mon = daemon.get_selected_monitor_geometry() if daemon else {
            "width": 1920, "height": 1200, "x": 0, "y": 0
        }
        quality = daemon.quality if daemon else "1080p60"
        audio_enabled = daemon.audio_enabled if daemon else True
        display = os.environ.get("DISPLAY", ":0")

        w, h, x, y = mon["width"], mon["height"], mon["x"], mon["y"]
        win_id = mon.get("window_id", "")
        if mon.get("compositor") or mon.get("grab_region"):
            win_id = ""
        target_w = 1920 if "1080" in quality else 1280
        target_h = 1080 if target_w == 1920 else 720

        env = os.environ.copy()
        env["DISPLAY"] = display
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")

        if path == "/stream.mjpeg":
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace;boundary=ffmpeg")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Connection", "close")
            self.end_headers()

            if daemon:
                stop_epoch = daemon.stop_epoch
                last_seq = 0
                try:
                    while daemon.stop_epoch == stop_epoch:
                        frame_bytes, new_seq = daemon.get_latest_jpeg_frame(after_seq=last_seq, timeout=0.22)
                        if daemon.stop_epoch != stop_epoch:
                            break
                        if not frame_bytes or new_seq <= last_seq:
                            continue
                        last_seq = new_seq
                        hdr = (
                            b"--ffmpeg\r\n"
                            b"Content-Type: image/jpeg\r\n"
                            b"Content-Length: " + str(len(frame_bytes)).encode("ascii") + b"\r\n\r\n"
                        )
                        self.wfile.write(hdr + frame_bytes + b"\r\n")
                        self.wfile.flush()
                except Exception:
                    pass
                return

            cmd = [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-fflags", "nobuffer", "-flags", "low_delay",
                "-filter_threads", "2",
                "-f", "x11grab", "-draw_mouse", "1",
                "-framerate", "30",
            ]
            if win_id:
                cmd += ["-window_id", win_id, "-i", display]
            else:
                cmd += ["-video_size", f"{w}x{h}", "-i", f"{display}+{x},{y}"]
            cmd += [
                "-vf", f"scale=w={target_w}:h={target_h}:force_original_aspect_ratio=decrease:flags=bicubic:threads=4,pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,format=yuvj420p",
                "-c:v", "mjpeg", "-q:v", "4", "-strict", "-1",
                "-f", "mpjpeg", "pipe:1",
            ]
            self._pipe_process(cmd, env, daemon, is_video_stream=False)
            return

        if path == "/stream.aac":
            audio_src = detect_default_audio_monitor() if audio_enabled else ""
            if not audio_enabled or not audio_src:
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "audio/aac")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            cmd = [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-fflags", "nobuffer", "-flags", "+low_delay",
                "-probesize", "32", "-analyzeduration", "0",
                "-f", "pulse", "-fragment_size", "1024", "-thread_queue_size", "48", "-i", audio_src,
                "-af", "aresample=async=1000:first_pts=0",
                "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
                "-max_delay", "0", "-flush_packets", "1",
                "-f", "adts", "pipe:1",
            ]
            self._pipe_process(cmd, env, daemon, is_video_stream=False)
            return

        is_mp4 = (path == "/stream.mp4")
        self.send_response(200)
        self._add_dlna_headers("video/mp4" if is_mp4 else "video/mp2t")
        self.end_headers()

        cmd, env, comp = self._build_fmp4_cmd(daemon, is_mse=False)
        if is_mp4:
            cmd += [
                "-movflags", "+frag_keyframe+empty_moov+default_base_moof+omit_tfhd_offset",
                "-f", "mp4", "pipe:1",
            ]
        else:
            cmd += [
                "-mpegts_flags", "+initial_discontinuity+resend_headers",
                "-f", "mpegts", "pipe:1",
            ]

        self._pipe_process(cmd, env, daemon, is_video_stream=True, comp=comp)

    def _pipe_process(self, cmd, env, daemon, is_video_stream=True, comp=None):
        proc = None
        stop_epoch = daemon.stop_epoch if daemon else 0
        try:
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except Exception:
                pass
            if daemon and is_video_stream:
                daemon.stop_video_stream_processes()
            if daemon and "-f" in cmd and "pulse" in cmd:
                daemon.ensure_audio_keepalive()
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE if comp else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                bufsize=0,
            )
            err_buf = _start_stderr_drain(proc)
            if daemon:
                daemon.register_stream_process(proc, is_video_stream=is_video_stream)
            if comp:
                _start_extend_feeder(daemon, proc, comp)
            fd = proc.stdout.fileno()
            try:
                import fcntl
                fcntl.fcntl(fd, 1031, 65536)  # F_SETPIPE_SZ = 64KB
            except Exception:
                pass
            first_chunk = True
            while True:
                if daemon and daemon.stop_epoch != stop_epoch:
                    break
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                if first_chunk and daemon and is_video_stream:
                    daemon.last_stream_start_ts = time.time()
                    first_chunk = False
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, socket.timeout, OSError):
            pass
        except Exception as exc:
            _log(f"stream pipe error: {exc}")
        finally:
            if daemon and proc:
                daemon.unregister_stream_process(proc)
            if proc:
                try:
                    if proc.stdout:
                        proc.stdout.close()
                except Exception:
                    pass
                try:
                    if proc.stdin:
                        proc.stdin.close()
                except Exception:
                    pass
                if proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=1.0)
                    except Exception:
                        try:
                            proc.kill()
                            proc.wait(timeout=0.5)
                        except Exception:
                            pass
                try:
                    if proc.stderr:
                        proc.stderr.close()
                    err_txt = bytes(err_buf).decode("utf-8", errors="ignore").strip() if "err_buf" in locals() else ""
                    if (
                        err_txt
                        and proc.returncode not in (0, -15, -9, None)
                        and "Broken pipe" not in err_txt
                    ):
                        _log(f"ffmpeg exit {proc.returncode}: {err_txt[-400:]}")
                except Exception:
                    pass


class HezarfenCastDaemon(dbus.service.Object):
    """D-Bus Service & 7-Engine Universal Screen Mirroring Controller."""

    def __init__(self, bus_name):
        super().__init__(bus_name, DBUS_OBJECT_PATH)
        self.bus_name = bus_name
        self.lock = threading.RLock()
        self.lan_ip = get_lan_ip()
        self.monitors = parse_monitors()
        self.selected_monitor = self.monitors[0]["id"] if self.monitors else "eDP"
        self.audio_enabled = True
        self.quality = "1080p60"
        self.preferred_engine = "auto"
        self.status = "idle"
        self.active_device_id = ""
        self.active_device_name = ""
        self.active_protocol = ""
        self.last_error = ""
        self.vaapi_available = os.path.exists(VAAPI_DEVICE)
        self.active_stream_procs = set()
        self.active_video_stream_procs = set()
        self.audio_keepalive_proc = None
        self.hls_proc = None
        self.last_hls_request_ts = 0.0
        self.grabber_lock = threading.Lock()
        self.grabber_generation = 0
        self.stop_epoch = 0
        self.cast_attempt_id = 0
        self.catchup_gen = 0
        self.frame_grabber_proc = None
        self.frame_cond = threading.Condition()
        self.latest_frame_bytes = b""
        self.latest_frame_seq = 0
        self.last_frame_request_ts = 0.0
        self.last_stream_start_ts = 0.0
        self.last_web_poll_ts = 0.0
        self.active_web_clients = 0
        self.active_chromecast = None
        self.active_chromecast_is_webrtc = False
        self.active_airplay_sock = None
        self.active_webos_ws = None
        self.active_miracast_sink_path = ""
        self.extend_screen_proc = None
        self.extend_screen_wid = ""
        self.vdisplay = VirtualDisplayManager() if VirtualDisplayManager is not None else None
        self.updater = UpdateReminderManager(APP_VERSION) if UpdateReminderManager is not None else None
        self._last_notif_id = 0
        self._idle_check_gen = 0
        self._screensaver_cookie = None
        self.scanning = False
        self.ignored_computer_ips = set()
        self.last_stop_ts = 0.0
        self.last_config_ts = 0.0
        self.config_epoch = 0
        self.session_token = ""
        self._gpu_label = detect_gpu_label()
        self._stats_state = {}
        self.device_last_seen = {}
        self.webrtc = (
            WebRTCManager(on_client_change=self._on_webrtc_client_change)
            if WebRTCManager is not None
            else None
        )
        if self.vdisplay is not None:
            self.vdisplay.cleanup_stale()
        try:
            cleanup_hidden_windows()
        except Exception:
            pass
        self.stop_extend_screen_window()

        self.devices = {}
        self._ensure_builtin_devices()

        StreamHandler.daemon_ref = self
        self.http_server = FastStreamingHTTPServer(("0.0.0.0", STREAM_PORT), StreamHandler)
        self.http_thread = threading.Thread(target=self.http_server.serve_forever, daemon=True)
        self.http_thread.start()

        _log(
            f"started v{APP_VERSION} (LAN={self.lan_ip}, WebRTC={'ON/' + self.webrtc.encoder_name if (self.webrtc and self.webrtc.available) else 'OFF'})"
        )
        self._setup_notification_actions()
        threading.Thread(target=self._run_full_scan, daemon=True).start()
        # Second scan shortly after login in case Wi-Fi / Avahi settled late, then periodic idle refresh
        GLib.timeout_add_seconds(5, self._delayed_initial_scan)
        GLib.timeout_add_seconds(45, self._periodic_idle_scan)
        GLib.timeout_add_seconds(20, self._initial_update_check)
        GLib.timeout_add_seconds(60, self._periodic_update_tick)

    def _delayed_initial_scan(self):
        threading.Thread(target=self._run_full_scan, daemon=True).start()
        return False

    def _periodic_idle_scan(self):
        if self.status == "idle" and not self.scanning:
            threading.Thread(target=self._run_full_scan, daemon=True).start()
        return True

    def is_cast_active(self):
        with self.lock:
            return self.status in ("connecting", "casting")

    def get_session_token(self):
        with self.lock:
            return self.session_token

    def verify_session_token(self, candidate):
        with self.lock:
            tok = self.session_token
        if not tok or not candidate:
            return False
        return hmac.compare_digest(str(candidate), tok)

    def get_allowed_hosts(self):
        hosts = {"127.0.0.1", "localhost", "::1"}
        with self.lock:
            if self.lan_ip:
                hosts.add(self.lan_ip)
        for ip, _prefix in get_all_lan_Subnets():
            if ip:
                hosts.add(ip)
        return hosts

    def _on_webrtc_client_change(self, client_ip, connected):
        if connected:
            self.notify_client_connected(client_ip, "/api/webrtc/start")
        else:
            self.notify_client_disconnected(client_ip, "/api/webrtc/start")

    def _ensure_builtin_devices(self):
        self.lan_ip = get_lan_ip()
        self.devices.pop("virtual-tv", None)
        web_id = "web-receiver"
        web_state = "available"
        if self.active_device_id == web_id:
            if self.status == "casting":
                web_state = "casting"
            elif self.status == "connecting":
                web_state = "connecting"
        mode_tag = "WebRTC GPU H.264 / MSE fMP4" if (self.webrtc and self.webrtc.available) else "MSE GPU H.264 / HLS"
        tok_q = f"/?k={self.session_token}" if (self.status in ("connecting", "casting") and self.session_token) else ""
        self.devices[web_id] = {
            "id": web_id,
            "name": _en_only(
                "Smart TV Tarayıcı Receiver (LG / Samsung / Android / Apple)",
                "Smart TV Browser Receiver (LG / Samsung / Android / Apple)",
            ),
            "brand": _en_only("Universal", "Universal"),
            "protocol": "webreceiver",
            "address": self.lan_ip,
            "port": STREAM_PORT,
            "state": web_state,
            "details": f"http://{self.lan_ip}:{STREAM_PORT}{tok_q} • {mode_tag}",
            "control_url": "",
        }

    def register_stream_process(self, proc, is_video_stream=False):
        with self.lock:
            self.active_stream_procs.add(proc)
            if is_video_stream:
                self.active_video_stream_procs.add(proc)

    def unregister_stream_process(self, proc):
        with self.lock:
            self.active_stream_procs.discard(proc)
            self.active_video_stream_procs.discard(proc)

    def stop_video_stream_processes(self):
        with self.lock:
            procs = list(self.active_video_stream_procs)
            self.active_video_stream_procs.clear()
        for p in procs:
            try:
                if p.poll() is None:
                    p.terminate()
            except Exception:
                pass
        for p in procs:
            try:
                if p.poll() is None:
                    p.wait(timeout=0.4)
            except Exception:
                try:
                    p.kill()
                    p.wait(timeout=0.5)
                except Exception:
                    pass

    def ensure_frame_grabber(self):
        """Maintain a single shared, native-resolution ring-buffer grabber with static-frame deduplication."""
        self.last_frame_request_ts = time.time()
        proc_ref = self.frame_grabber_proc
        if proc_ref is not None and proc_ref.poll() is None:
            return
        with self.grabber_lock:
            if self.frame_grabber_proc is not None and self.frame_grabber_proc.poll() is None:
                return
            mon = self.get_selected_monitor_geometry()
            with self.lock:
                quality = self.quality

            w, h, x, y = mon["width"], mon["height"], mon["x"], mon["y"]
            win_id = mon.get("window_id", "")
            if mon.get("grab_region"):
                win_id = ""
            is_1080 = "1080" in quality
            fps = "30"
            qv = "5"
            target_w = 1920 if is_1080 else 1280
            target_h = 1080 if is_1080 else 720
            sws_hq = "bicubic"

            # Legacy MJPEG fallback: always preserve aspect ratio so 16:10 / portrait displays never stretch
            if (not win_id) and w == target_w and h == target_h:
                vf_filter = "format=yuvj420p"
            else:
                vf_filter = (
                    f"scale=w={target_w}:h={target_h}:force_original_aspect_ratio=decrease:flags={sws_hq}:threads=4,"
                    f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,format=yuvj420p"
                )

            display = os.environ.get("DISPLAY", ":0")
            env = os.environ.copy()
            env["DISPLAY"] = display
            env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")

            cmd = [
                "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
                "-fflags", "nobuffer", "-flags", "low_delay",
                "-filter_threads", "2",
                "-probesize", "32", "-analyzeduration", "0",
                "-f", "x11grab", "-draw_mouse", "1",
                "-thread_queue_size", "4",
                "-framerate", fps,
            ]
            if win_id:
                cmd += ["-window_id", win_id, "-i", display]
            else:
                cmd += ["-video_size", f"{w}x{h}", "-i", f"{display}+{x},{y}"]
            cmd += [
                "-vf", vf_filter,
                "-c:v", "mjpeg", "-threads", "4", "-q:v", qv, "-strict", "-1",
                "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
            ]
            with self.frame_cond:
                self.grabber_generation += 1
                my_gen = self.grabber_generation
                self.latest_frame_bytes = b""

            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                bufsize=0,
            )
            self.frame_grabber_proc = proc
            self.register_stream_process(proc)

            def reader_loop(p, gen):
                buf = bytearray()
                fd = p.stdout.fileno()
                last_emit_ts = 0.0
                try:
                    while p.poll() is None:
                        idle_for = time.time() - self.last_frame_request_ts
                        if idle_for > 90.0 and self.active_web_clients <= 0:
                            with self.lock:
                                if self.active_device_id == "web-receiver" and (time.time() - self.last_web_poll_ts) > 90.0:
                                    self.status = "idle"
                                    self.active_device_id = ""
                                    self.active_device_name = ""
                                    self.active_protocol = ""
                                    self._schedule_emit_state()
                            if self.status != "casting":
                                break
                        chunk = os.read(fd, 131072)
                        if not chunk:
                            break
                        buf.extend(chunk)
                        # Always extract the newest complete JPEG frame and discard stale intermediate frames
                        latest_jpg = None
                        while True:
                            soi = buf.find(b"\xff\xd8")
                            if soi < 0:
                                if buf.endswith(b"\xff"):
                                    del buf[:-1]
                                else:
                                    buf.clear()
                                break
                            eoi = buf.find(b"\xff\xd9", soi + 2)
                            if eoi < 0:
                                if soi > 0:
                                    del buf[:soi]
                                break
                            latest_jpg = bytes(buf[soi : eoi + 2])
                            del buf[: eoi + 2]
                        if latest_jpg:
                            now = time.time()
                            with self.frame_cond:
                                if gen != self.grabber_generation:
                                    break
                                # Deduplicate byte-identical static frames unless 250ms keepalive elapsed
                                if latest_jpg == self.latest_frame_bytes and (now - last_emit_ts) < 0.25:
                                    continue
                                self.latest_frame_bytes = latest_jpg
                                self.latest_frame_seq += 1
                                last_emit_ts = now
                                self.frame_cond.notify_all()
                except Exception:
                    pass
                finally:
                    self.unregister_stream_process(p)
                    with self.grabber_lock:
                        if self.frame_grabber_proc is p:
                            self.frame_grabber_proc = None
                    try:
                        if p.stdout:
                            p.stdout.close()
                    except Exception:
                        pass
                    if p.poll() is None:
                        try:
                            p.terminate()
                            p.wait(timeout=1.0)
                        except Exception:
                            try:
                                p.kill()
                                p.wait(timeout=0.5)
                            except Exception:
                                pass

            threading.Thread(target=reader_loop, args=(proc, my_gen), daemon=True).start()

    def get_latest_jpeg_frame(self, after_seq=0, timeout=0.22):
        self.ensure_frame_grabber()
        with self.frame_cond:
            if not self.latest_frame_bytes:
                self.frame_cond.wait(timeout=0.8)
            elif self.latest_frame_seq <= after_seq:
                self.frame_cond.wait(timeout=timeout)
            return self.latest_frame_bytes, self.latest_frame_seq

    def ensure_hls_stream(self):
        """Start hardware-accelerated VA-API HLS segmenter for Apple TV / AirPlay / Safari."""
        with self.lock:
            self.last_hls_request_ts = time.time()
            if self.hls_proc and self.hls_proc.poll() is None:
                return
            _ensure_secure_hls_dir()
            _cleanup_hls_files()
            tok = self.session_token
            mon = self.get_selected_monitor_geometry()
            w, h, x, y = mon["width"], mon["height"], mon["x"], mon["y"]
            win_id = mon.get("window_id", "")
            if mon.get("grab_region"):
                win_id = ""
            target_w = 1920 if "1080" in self.quality else 1280
            target_h = 1080 if "1080" in self.quality else 720
            display = os.environ.get("DISPLAY", ":0")
            audio_src = detect_default_audio_monitor()

            env = os.environ.copy()
            env["DISPLAY"] = display
            env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")

            cmd = ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
            if self.vaapi_available:
                cmd += ["-vaapi_device", VAAPI_DEVICE]
            fps_hls = "60" if "60" in self.quality else "30"
            cmd += [
                "-f", "x11grab", "-draw_mouse", "1", "-framerate", fps_hls,
            ]
            if win_id:
                cmd += ["-window_id", win_id, "-i", display]
            else:
                cmd += ["-video_size", f"{w}x{h}", "-i", f"{display}+{x},{y}"]
            if self.audio_enabled and audio_src:
                cmd += ["-f", "pulse", "-i", audio_src]
            else:
                cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]

            sws_hq = "bicubic"
            exact_fit = (not win_id) and (w == target_w) and (h == target_h)
            if self.vaapi_available:
                if exact_fit:
                    vf_hls = "scale=out_color_matrix=bt709,format=nv12,hwupload"
                else:
                    vf_hls = (
                        f"scale=w={target_w}:h={target_h}:force_original_aspect_ratio=decrease:flags={sws_hq}:out_color_matrix=bt709,"
                        f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,format=nv12,hwupload"
                    )
                cmd += [
                    "-vf", vf_hls,
                    "-c:v", "h264_vaapi", "-rc_mode", "CQP", "-qp", "15",
                    "-profile:v", "high", "-quality", "1", "-g", "30", "-bf", "0",
                    "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                ]
            else:
                if exact_fit:
                    vf_cpu = "scale=out_color_matrix=bt709,format=yuv420p"
                else:
                    vf_cpu = (
                        f"scale=w={target_w}:h={target_h}:force_original_aspect_ratio=decrease:flags={sws_hq}:out_color_matrix=bt709,"
                        f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,format=yuv420p"
                    )
                cmd += [
                    "-vf", vf_cpu,
                    "-c:v", "libx264", "-preset", "superfast", "-tune", "zerolatency",
                    "-profile:v", "high", "-crf", "16", "-maxrate", "18M", "-bufsize", "6M", "-g", "30", "-bf", "0",
                    "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                ]

            cmd += [
                "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
                "-f", "hls",
                "-hls_time", "1",
                "-hls_list_size", "4",
                "-hls_flags", "delete_segments+independent_segments+split_by_time",
                "-hls_base_url", f"/hls/{tok}/" if tok else "/hls/",
                "-hls_segment_filename", os.path.join(HLS_DIR, "seg_%05d.ts"),
                os.path.join(HLS_DIR, "stream.m3u8"),
            ]
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
            self.hls_proc = proc
            self.active_stream_procs.add(proc)

            def hls_watchdog(p):
                while p.poll() is None:
                    time.sleep(2.0)
                    if time.time() - self.last_hls_request_ts > 20.0 and self.active_protocol != "airplay":
                        break
                self.unregister_stream_process(p)
                with self.lock:
                    if self.hls_proc is p:
                        self.hls_proc = None
                if p.poll() is None:
                    try:
                        p.terminate()
                        p.wait(timeout=1.0)
                    except Exception:
                        try:
                            p.kill()
                            p.wait(timeout=0.5)
                        except Exception:
                            pass

            threading.Thread(target=hls_watchdog, args=(proc,), daemon=True).start()

    def stop_extend_screen_window(self):
        if self.vdisplay is not None:
            self.vdisplay.deactivate()
        self.extend_screen_proc = None
        self.extend_screen_wid = ""

    def ensure_audio_keepalive(self):
        """Keep PipeWire default sink RUNNING with silent stream so .monitor never suspends/stalls muxing."""
        with self.lock:
            p = self.audio_keepalive_proc
            if p is not None and p.poll() is None:
                return
            try:
                env = os.environ.copy()
                env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
                self.audio_keepalive_proc = subprocess.Popen(
                    ["pacat", "--playback", "--rate=48000", "--channels=2", "--format=s16le", "--latency-msec=20", "/dev/zero"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=env,
                )
            except Exception:
                self.audio_keepalive_proc = None

    def stop_audio_keepalive(self):
        with self.lock:
            p = self.audio_keepalive_proc
            self.audio_keepalive_proc = None
        if p is not None and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=0.3)
            except Exception:
                try:
                    p.kill()
                    p.wait(timeout=0.5)
                except Exception:
                    pass

    def stop_all_stream_processes(self):
        if self.webrtc is not None:
            self.webrtc.stop_all()
        with self.frame_cond:
            self.grabber_generation += 1
            self.latest_frame_bytes = b""
            self.frame_cond.notify_all()
        with self.grabber_lock:
            self.frame_grabber_proc = None
        with self.lock:
            procs = list(self.active_stream_procs)
            self.active_stream_procs.clear()
            self.active_video_stream_procs.clear()
            self.hls_proc = None
            self.last_stream_start_ts = 0.0
            keep_extend = (self.status in ("connecting", "casting") and self.selected_monitor == "extend-ws2")
            keep_audio = (self.status in ("connecting", "casting") and self.audio_enabled)
        if not keep_extend:
            self.stop_extend_screen_window()
        if not keep_audio:
            self.stop_audio_keepalive()
        for p in procs:
            if p and p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=0.5)
                except Exception:
                    try:
                        p.kill()
                        p.wait(timeout=0.5)
                    except Exception:
                        pass

    def touch_web_client(self):
        with self.lock:
            self.last_web_poll_ts = time.time()

    def _inhibit_screensaver(self):
        if self._screensaver_cookie is not None:
            return
        try:
            bus = self.bus_name.get_bus()
            obj = bus.get_object("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver")
            iface = dbus.Interface(obj, "org.freedesktop.ScreenSaver")
            self._screensaver_cookie = int(iface.Inhibit("Hezarfen Cast", "Screen mirroring active"))
        except Exception:
            self._screensaver_cookie = None

    def _uninhibit_screensaver(self):
        cookie = self._screensaver_cookie
        self._screensaver_cookie = None
        if cookie is None:
            return
        try:
            bus = self.bus_name.get_bus()
            obj = bus.get_object("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver")
            iface = dbus.Interface(obj, "org.freedesktop.ScreenSaver")
            iface.UnInhibit(dbus.UInt32(cookie))
        except Exception:
            pass

    def notify_client_connected(self, client_ip, path):
        with self.lock:
            if self.status not in ("connecting", "casting"):
                return
            self._idle_check_gen += 1
            if path in ("/api/webrtc/start", "/ws-fmp4", "/ws-stream", "/stream.ts", "/stream.mp4", "/stream.mjpeg"):
                self.active_web_clients += 1
                self.last_web_poll_ts = time.time()
            else:
                self.last_web_poll_ts = time.time()

    def record_client_stats(self, client_ip, stats):
        if not isinstance(stats, dict):
            return
        def _num(val, cast=int, default=0):
            try:
                return cast(val)
            except Exception:
                return default
        clean = {}
        for k in ("fps", "dec", "drop", "lost", "nack", "pli", "frz"):
            if k in stats:
                clean[k] = _num(stats[k], float if k == "fps" else int, 0)
        for k in ("impl", "res"):
            if k in stats and isinstance(stats[k], str):
                clean[k] = stats[k][:64]
        now = time.time()
        with self.lock:
            if len(self._stats_state) >= 32 and client_ip not in self._stats_state:
                self._stats_state.clear()
            prev = self._stats_state.get(client_ip)
            cnt = (prev["cnt"] + 1) if prev else 1
            lost = clean.get("lost", 0)
            drop = clean.get("drop", 0)
            frz = clean.get("frz", 0)
            changed = (
                prev is None
                or cnt <= 2
                or (now - prev["ts"]) >= 30.0
                or lost > prev["lost"]
                or frz > prev["frz"]
                or (drop - prev["drop"]) >= 15
            )
            if changed:
                self._stats_state[client_ip] = {"cnt": cnt, "ts": now, "lost": lost, "drop": drop, "frz": frz}
                _log(f"client-stats ({client_ip}): {json.dumps(clean, ensure_ascii=False)[:512]}")
            else:
                prev["cnt"] = cnt

    def notify_client_disconnected(self, client_ip, path):
        should_schedule_idle = False
        my_gen = 0
        with self.lock:
            if path in ("/api/webrtc/start", "/ws-fmp4", "/ws-stream", "/stream.ts", "/stream.mp4", "/stream.mjpeg"):
                self.active_web_clients = max(0, self.active_web_clients - 1)
                if self.active_web_clients == 0 and self.status == "casting" and self.active_device_id == "web-receiver":
                    should_schedule_idle = True
                    self._idle_check_gen += 1
                    my_gen = self._idle_check_gen
        if should_schedule_idle:
            def _maybe_idle():
                with self.lock:
                    if (
                        self._idle_check_gen == my_gen
                        and self.status == "casting"
                        and self.active_device_id == "web-receiver"
                        and self.active_web_clients == 0
                        and (self.webrtc is None or self.webrtc.active_count() == 0)
                        and (time.time() - self.last_config_ts) >= 5.0
                        and (time.time() - self.last_web_poll_ts) >= 90.0
                    ):
                        self.status = "idle"
                        self.active_device_id = ""
                        self.active_device_name = ""
                        self.active_protocol = ""
                        for d in self.devices.values():
                            d["state"] = "available"
                        self._schedule_emit_devices()
                return False
            GLib.timeout_add_seconds(90, _maybe_idle)

    def resolve_extend_workspace_window(self):
        """Activate hybrid virtual 2nd screen (XRandR virtual monitor first, visible canvas fallback)."""
        if self.vdisplay is None:
            return {}
        tw = 1280 if "720" in str(self.quality) else 1920
        th = 720 if tw == 1280 else 1080
        fps = 30 if "30" in str(self.quality) else 60
        return self.vdisplay.activate(
            width=tw,
            height=th,
            fps=fps,
            wallpaper_path=get_user_wallpaper_path(),
        )

    def get_selected_monitor_geometry(self):
        ignore_out = self.vdisplay.get_active_output_name() if self.vdisplay is not None else ""
        with self.lock:
            self.monitors = parse_monitors(ignore_output=ignore_out)
            sel = self.selected_monitor
            chosen = None
            for m in self.monitors:
                if m["id"] == sel:
                    chosen = dict(m)
                    break
            if not chosen:
                chosen = dict(self.monitors[0])
            active = self.status in ("connecting", "casting")
        if chosen.get("id") == "extend-ws2" and active:
            vres = self.resolve_extend_workspace_window()
            if vres:
                chosen["width"] = int(vres.get("width", chosen["width"]))
                chosen["height"] = int(vres.get("height", chosen["height"]))
                chosen["x"] = int(vres.get("x", chosen["x"]))
                chosen["y"] = int(vres.get("y", chosen["y"]))
                chosen["window_id"] = str(vres.get("window_id", "") or "")
                # A compositor returns only the canvas pixels for -window_id, so grabbed windows on top
                # would never show. Use the window compositor for the canvas backend instead.
                chosen["grab_region"] = vres.get("backend") == "canvas"
                if chosen["grab_region"] and chosen["window_id"]:
                    chosen["compositor"] = True
                    rect = None
                    if canvas_client_rect is not None:
                        try:
                            rect = canvas_client_rect(chosen["window_id"])
                        except Exception:
                            rect = None
                    if rect:
                        chosen["x"], chosen["y"], chosen["width"], chosen["height"] = rect
                    else:
                        try:
                            env = os.environ.copy()
                            env.setdefault("DISPLAY", ":0")
                            info = subprocess.check_output(
                                ["xwininfo", "-id", chosen["window_id"]],
                                text=True, timeout=1.0, env=env, stderr=subprocess.DEVNULL,
                            )
                            kv = {}
                            for line in info.splitlines():
                                if ":" in line:
                                    k, v = line.split(":", 1)
                                    kv[k.strip()] = v.strip().split()[0] if v.strip() else ""
                            chosen["x"] = int(kv.get("Absolute upper-left X", chosen["x"]))
                            chosen["y"] = int(kv.get("Absolute upper-left Y", chosen["y"]))
                            chosen["width"] = int(kv.get("Width", chosen["width"]))
                            chosen["height"] = int(kv.get("Height", chosen["height"]))
                        except Exception:
                            pass
        return chosen

    def _setup_notification_actions(self):
        try:
            self.bus_name.get_bus().add_signal_receiver(
                self._on_notification_action,
                signal_name="ActionInvoked",
                dbus_interface="org.freedesktop.Notifications",
                path="/org/freedesktop/Notifications",
            )
        except Exception:
            pass

    def _on_notification_action(self, notif_id, action_key):
        try:
            if int(notif_id) != int(self._last_notif_id):
                return
        except Exception:
            return
        if self.updater is None:
            return
        act = str(action_key)
        if act == "update":
            self._start_install_update_async()
            self._schedule_emit_state()
        elif act == "dismiss":
            self.updater.dismiss()
            self._schedule_emit_state()

    def _send_update_notification(self, fields):
        if not fields.get("update_available"):
            return
        ver = fields.get("update_version", "")
        snooze_min = int(fields.get("update_next_snooze_min", 30))
        snooze_lbl = (
            _en_only("Daha Sonra (1 saat)", "Later (1 hour)")
            if snooze_min >= 60
            else _en_only("Daha Sonra (30 dk)", "Later (30 min)")
        )
        title = _en_only(
            f"Hezarfen Cast Güncellemesi (v{ver})",
            f"Hezarfen Cast Update Available (v{ver})",
        )
        body = _en_only(
            f"Yeni sürüm v{ver} yayınlandı (mevcut: v{APP_VERSION}).",
            f"Version v{ver} is ready to download (current: v{APP_VERSION}).",
        )
        actions = dbus.Array([
            "update", _en_only("Şimdi Güncelle", "Update Now"),
            "dismiss", snooze_lbl,
        ], signature="s")
        try:
            bus = self.bus_name.get_bus()
            nobj = bus.get_object("org.freedesktop.Notifications", "/org/freedesktop/Notifications")
            niface = dbus.Interface(nobj, "org.freedesktop.Notifications")
            nid = niface.Notify(
                "Hezarfen Cast",
                dbus.UInt32(self._last_notif_id),
                "hezarfen-cast",
                title,
                body,
                actions,
                dbus.Dictionary({"urgency": dbus.Byte(1)}, signature="sv"),
                dbus.Int32(12000),
            )
            self._last_notif_id = int(nid)
        except Exception:
            pass

    def _start_install_update_async(self):
        if self.updater is None:
            return False, "Updater unavailable"
        if self.is_cast_active():
            return False, "Stop casting before updating"
        def _worker():
            self.updater.install_update(
                on_status=lambda _st, _err: self._schedule_emit_state(),
                is_cast_active=self.is_cast_active,
            )
            self._schedule_emit_state()
        threading.Thread(target=_worker, daemon=True).start()
        return True, "Update started"

    def _run_update_check_async(self, force=False):
        if self.updater is None:
            return
        def _worker():
            fields = self.updater.check_now(force=force)
            if (
                fields.get("update_available")
                and fields.get("auto_update_enabled")
                and fields.get("install_method") == "user_install"
                and not self.is_cast_active()
                and not fields.get("update_status")
            ):
                self._start_install_update_async()
                return
            if self.updater.is_reminder_due():
                self.updater.mark_notified()
                GLib.idle_add(self._send_update_notification, fields)
            self._schedule_emit_state()
        threading.Thread(target=_worker, daemon=True).start()

    def _initial_update_check(self):
        self._run_update_check_async(force=False)
        return False

    def _periodic_update_tick(self):
        if self.updater is None:
            return True
        if self.updater.should_check():
            self._run_update_check_async(force=False)
        else:
            fields = self.updater.get_state_fields()
            if (
                fields.get("update_available")
                and fields.get("auto_update_enabled")
                and fields.get("install_method") == "user_install"
                and not self.is_cast_active()
                and not fields.get("update_status")
            ):
                self._start_install_update_async()
            elif self.updater.is_reminder_due():
                self.updater.mark_notified()
                self._send_update_notification(fields)
                self._schedule_emit_state()
        return True

    def get_state_dict(self):
        v_status = self.vdisplay.get_status() if self.vdisplay is not None else {"backend": "", "output": "", "info": ""}
        upd = self.updater.get_state_fields() if self.updater is not None else {
            "update_available": False,
            "update_version": "",
            "update_url": "",
            "update_reject_count": 0,
            "update_next_snooze_min": 30,
            "update_reminders_enabled": True,
        }
        with self.lock:
            self.lan_ip = get_lan_ip()
            mon_label = self.selected_monitor
            for m in self.monitors:
                if m["id"] == self.selected_monitor:
                    mon_label = m["label"]
                    break
            st = {
                "version": APP_VERSION,
                "status": self.status,
                "active_device_id": self.active_device_id,
                "active_device_name": self.active_device_name,
                "active_protocol": self.active_protocol,
                "preferred_engine": self.preferred_engine,
                "selected_monitor": self.selected_monitor,
                "selected_monitor_label": mon_label,
                "audio_enabled": bool(self.audio_enabled),
                "quality": self.quality,
                "encoder": self._gpu_label,
                "virtual_display_backend": v_status.get("backend", ""),
                "virtual_display_info": v_status.get("info", ""),
                "stream_url": (
                    f"http://{self.lan_ip}:{STREAM_PORT}/?k={self.session_token}"
                    if (self.status in ("connecting", "casting") and self.session_token)
                    else f"http://{self.lan_ip}:{STREAM_PORT}"
                ),
                "lan_ip": self.lan_ip,
                "device_count": len(self.devices),
                "engine_count": len(ENGINE_CATALOG),
                "scanning": bool(self.scanning),
                "config_epoch": int(self.config_epoch),
                "error": self.last_error,
            }
            st.update(upd)
            return st

    def _to_dbus_dict(self, d):
        out = dbus.Dictionary({}, signature="sv")
        for k, v in d.items():
            if isinstance(v, bool):
                out[str(k)] = dbus.Boolean(v)
            elif isinstance(v, int):
                out[str(k)] = dbus.Int32(v)
            else:
                out[str(k)] = dbus.String(str(v) if v is not None else "")
        return out

    def _schedule_emit_state(self):
        GLib.idle_add(self._emit_state_now)

    def _schedule_emit_devices(self):
        GLib.idle_add(self._emit_devices_now)

    def _emit_state_now(self):
        try:
            self.StateChanged(self._to_dbus_dict(self.get_state_dict()))
        except Exception:
            pass
        return False

    def _emit_devices_now(self):
        try:
            self.DevicesChanged()
            self.StateChanged(self._to_dbus_dict(self.get_state_dict()))
        except Exception:
            pass
        return False

    # -------------------- Discovery Engines --------------------

    def _discover_saved_lg_tvs(self):
        """Probe previously paired LG webOS TVs only if they are actually reachable right now."""
        lg_keys = load_json_store(LG_KEYS_FILE)
        for lg_ip in list(lg_keys.keys()):
            if not lg_ip or lg_ip == "127.0.0.1":
                continue
            reachable = False
            for port in (3001, 3000):
                try:
                    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    s.settimeout(0.45)
                    if s.connect_ex((lg_ip, port)) == 0:
                        reachable = True
                    s.close()
                    if reachable:
                        break
                except Exception:
                    pass
            if reachable:
                self._query_unicast_ssdp(lg_ip)
                self._probe_tv_direct_engines(lg_ip, is_manual=True)

    def _run_full_scan(self):
        with self.lock:
            if self.scanning:
                return
            self.scanning = True
            self._ensure_builtin_devices()
        self._schedule_emit_state()
        scan_started_ts = time.time()

        try:
            threads = [
                threading.Thread(target=self._discover_ssdp_dlna, daemon=True),
                threading.Thread(target=self._discover_avahi_mdns, daemon=True),
                threading.Thread(target=self._discover_miracast_p2p, daemon=True),
                threading.Thread(target=self._discover_subnet_smart_tvs, daemon=True),
                threading.Thread(target=self._discover_saved_lg_tvs, daemon=True),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)
        finally:
            with self.lock:
                # Prune offline / stale TVs not seen for >90s unless currently active
                stale_ids = [
                    did
                    for did in list(self.devices.keys())
                    if did not in ("web-receiver", "virtual-tv", self.active_device_id)
                    and self.device_last_seen.get(did, 0.0) < (scan_started_ts - 90.0)
                ]
                for did in stale_ids:
                    self.devices.pop(did, None)
                    self.device_last_seen.pop(did, None)
                self.scanning = False
            self._schedule_emit_devices()

    def _purge_computer_ip_locked(self, ip):
        if not ip:
            return
        self.ignored_computer_ips.add(ip)
        to_del = [
            k
            for k, v in self.devices.items()
            if k not in ("virtual-tv", "web-receiver") and v.get("address") == ip
        ]
        for k in to_del:
            self.devices.pop(k, None)

    def _register_discovered_device(self, dev):
        with self.lock:
            addr = dev.get("address", "").strip()
            proto = dev.get("protocol", "").strip().lower()
            raw_id = dev.get("id", "")

            if raw_id not in ("virtual-tv", "web-receiver"):
                if addr in self.ignored_computer_ips or is_computer_or_non_tv(
                    dev.get("name", ""), dev.get("model", ""), dev.get("details", "")
                ):
                    self._purge_computer_ip_locked(addr)
                    return

            # Deduplicate physical TVs/receivers by IP address so the same TV
            # never appears multiple times for webOS, DLNA, Chromecast, AirPlay.
            if addr and proto in ("webos", "tizen", "dlna", "chromecast", "airplay"):
                dev_id = f"tv-{addr}"
                dev["id"] = dev_id
            else:
                dev_id = dev["id"]

            if self.active_device_id == dev_id:
                if self.status == "casting":
                    dev["state"] = "casting"
                elif self.status == "connecting":
                    dev["state"] = "connecting"
                else:
                    dev["state"] = "available"
            else:
                dev["state"] = "available"

            proto_rank = {
                "webos": 0,
                "tizen": 1,
                "chromecast": 2,
                "dlna": 3,
                "airplay": 4,
                "miracast": 5,
                "webreceiver": 6,
            }

            existing = self.devices.get(dev_id)
            if existing:
                # Merge supported protocols & preserve DLNA control_url
                if existing.get("control_url") and not dev.get("control_url"):
                    dev["control_url"] = existing["control_url"]

                old_proto = existing.get("protocol", "")
                if proto_rank.get(old_proto, 99) < proto_rank.get(proto, 99):
                    dev["protocol"] = old_proto
                    dev["port"] = existing.get("port", dev.get("port", 0))

                old_name = existing.get("name", "")
                new_name = dev.get("name", "")
                if old_name and (
                    new_name.endswith(f"({addr})")
                    or "Receiver" in new_name
                    or (old_name.startswith("[") and not new_name.startswith("["))
                ):
                    dev["name"] = old_name
                if existing.get("brand") and existing.get("brand") not in ("Smart TV", "Apple"):
                    dev["brand"] = existing["brand"]

            brand = dev.get("brand", "Smart TV")
            primary_proto = dev.get("protocol", proto).upper()
            if addr:
                dev["details"] = f"{brand} • {addr} ({primary_proto})"
            self.devices[dev_id] = dev
            self.device_last_seen[dev_id] = time.time()
        self._schedule_emit_devices()

    def _discover_ssdp_dlna(self):
        search_targets = [
            "urn:schemas-upnp-org:device:MediaRenderer:1",
            "urn:schemas-upnp-org:service:AVTransport:1",
            "urn:samsung.com:device:RemoteControlReceiver:1",
            "urn:lge-com:service:webos-second-screen:1",
            "urn:dial-multiscreen-org:service:dial:1",
            "ssdp:all",
        ]
        locations = set()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.settimeout(1.8)
        try:
            for st in search_targets:
                msg = (
                    "M-SEARCH * HTTP/1.1\r\n"
                    "HOST: 239.255.255.250:1900\r\n"
                    'MAN: "ssdp:discover"\r\n'
                    "MX: 1\r\n"
                    f"ST: {st}\r\n\r\n"
                ).encode("utf-8")
                sock.sendto(msg, ("239.255.255.250", 1900))

            deadline = time.time() + 1.8
            while time.time() < deadline:
                try:
                    data, addr = sock.recvfrom(4096)
                    text = data.decode("utf-8", errors="ignore")
                    m = re.search(r"(?i)^LOCATION:\s*(http\S+)", text, re.MULTILINE)
                    if m:
                        locations.add((m.group(1).strip(), addr[0]))
                except socket.timeout:
                    break
                except Exception:
                    break
        except Exception:
            pass
        finally:
            sock.close()

        for loc_url, ip in locations:
            self._parse_upnp_description(loc_url, ip)

    def _query_unicast_ssdp(self, target_ip):
        """Send unicast SSDP M-SEARCH + probe LG webOS (3001/3000) & Samsung Tizen (8001/8002) ports."""
        locations = set()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.settimeout(0.8)
        try:
            msg = (
                "M-SEARCH * HTTP/1.1\r\n"
                "HOST: 239.255.255.250:1900\r\n"
                'MAN: "ssdp:discover"\r\n'
                "MX: 1\r\n"
                "ST: ssdp:all\r\n\r\n"
            ).encode("utf-8")
            sock.sendto(msg, (target_ip, 1900))
            deadline = time.time() + 0.8
            while time.time() < deadline:
                try:
                    data, addr = sock.recvfrom(4096)
                    text = data.decode("utf-8", errors="ignore")
                    m = re.search(r"(?i)^LOCATION:\s*(http\S+)", text, re.MULTILINE)
                    if m:
                        locations.add((m.group(1).strip(), addr[0]))
                except socket.timeout:
                    break
                except Exception:
                    break
        except Exception:
            pass
        finally:
            sock.close()

        for loc_url, ip in locations:
            self._parse_upnp_description(loc_url, ip)

        # Also check if target_ip has LG webOS SSAP (3001/3000) or Samsung Tizen SmartView (8002/8001)
        self._probe_tv_direct_engines(target_ip)

    def _probe_tv_direct_engines(self, ip, known_name="", is_manual=False):
        """Detect native LG webOS SSAP (3001/3000) and Samsung Tizen SmartView (8001/8002) engines."""
        with self.lock:
            if ip in self.ignored_computer_ips:
                return
        if is_computer_or_non_tv(known_name):
            with self.lock:
                self._purge_computer_ip_locked(ip)
            return

        # Find friendly name if already discovered on this IP
        friendly = known_name
        dlna_ctrl = ""
        known_brand = ""
        with self.lock:
            for d in self.devices.values():
                if d.get("address") == ip:
                    if not friendly and not d.get("name", "").endswith(f"({ip})"):
                        friendly = d.get("name", "")
                    if d.get("control_url"):
                        dlna_ctrl = d["control_url"]
                    if d.get("brand"):
                        known_brand = d["brand"]

        # 1. Check LG webOS SSAP:
        # If SSDP/mDNS already verified this IP as an LG webOS TV, register webOS SSAP (:3001) directly
        # without raw-probing port 3001 (which can stall webOS's TLS accept loop).
        is_verified_lg = known_brand == "LG" or "lg" in (friendly or "").lower() or "webos" in (friendly or "").lower()
        if is_verified_lg and not is_manual:
            tv_name = friendly or f"LG webOS Smart TV ({ip})"
            self._register_discovered_device({
                "id": f"webos-{ip}",
                "name": tv_name,
                "brand": "LG",
                "protocol": "webos",
                "address": ip,
                "port": 3001,
                "details": f"LG • webOS SSAP Direct WSS ({ip}:3001)",
                "control_url": dlna_ctrl,
            })
        elif is_manual:
            for lg_port, proto_tag in [(3000, "WS"), (3001, "WSS")]:
                try:
                    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    s.settimeout(0.3)
                    if s.connect_ex((ip, lg_port)) == 0:
                        s.close()
                        tv_name = friendly or f"LG webOS Smart TV ({ip})"
                        self._register_discovered_device({
                            "id": f"webos-{ip}",
                            "name": tv_name,
                            "brand": "LG",
                            "protocol": "webos",
                            "address": ip,
                            "port": 3001,
                            "details": f"LG • webOS SSAP Direct {proto_tag} ({ip}:3001)",
                            "control_url": dlna_ctrl,
                        })
                        break
                    s.close()
                except Exception:
                    pass

        # 2. Check Samsung Tizen SmartView (port 8001 / 8002) — verify via /api/v2/ JSON endpoint unless manual
        for sam_port in (8001, 8002):
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(0.3)
                if s.connect_ex((ip, sam_port)) == 0:
                    s.close()
                    tv_name = friendly or f"Samsung Tizen Smart TV ({ip})"
                    verified_tizen = is_manual or known_brand == "Samsung"
                    try:
                        with urllib.request.urlopen(f"http://{ip}:8001/api/v2/", timeout=0.6) as r:
                            info = json.loads(r.read().decode("utf-8", errors="ignore"))
                            api_name = info.get("device", {}).get("name") or info.get("name")
                            if api_name:
                                tv_name = api_name
                                verified_tizen = True
                    except Exception:
                        pass
                    if not verified_tizen:
                        continue
                    self._register_discovered_device({
                        "id": f"tizen-{ip}",
                        "name": tv_name,
                        "brand": "Samsung",
                        "protocol": "tizen",
                        "address": ip,
                        "port": sam_port,
                        "details": f"Samsung • Tizen SmartView ({ip}:{sam_port})",
                        "control_url": dlna_ctrl,
                    })
                    break
                s.close()
            except Exception:
                pass

        # 3. Check Google Cast / Google TV / Android TV (port 8008 /setup/eureka_info)
        # Fallback when mDNS/Avahi only resolves IPv6 (e.g. dual-homed Ethernet + Wi-Fi)
        if not is_verified_lg:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(0.3)
                rc = s.connect_ex((ip, 8008))
                s.close()
                if rc == 0:
                    cast_name = ""
                    cast_model = ""
                    try:
                        with urllib.request.urlopen(f"http://{ip}:8008/setup/eureka_info", timeout=0.8) as r:
                            info = json.loads(r.read().decode("utf-8", errors="ignore"))
                            cast_name = (info.get("name") or "").strip()
                            cast_model = (info.get("device_info", {}).get("model_name") or "").strip()
                    except Exception:
                        pass
                    if cast_name and not is_computer_or_non_tv(cast_name, cast_model):
                        brand = infer_brand(f"{cast_name} {cast_model} chromecast")
                        self._register_discovered_device({
                            "id": f"chromecast-{ip}",
                            "name": cast_name,
                            "brand": brand,
                            "protocol": "chromecast",
                            "address": ip,
                            "port": 8009,
                            "model": cast_model,
                            "details": f"{brand} • Android TV / Google Cast ({ip}:8009)",
                            "control_url": dlna_ctrl,
                        })
            except Exception:
                pass

    def _parse_upnp_description(self, loc_url, fallback_ip):
        if not _is_safe_device_url(loc_url, expected_host=fallback_ip):
            return
        try:
            req = urllib.request.Request(loc_url, headers={"User-Agent": "Hezarfen-Cast/1.0"})
            with _safe_urlopen(req, timeout=1.5) as resp:
                xml_bytes = resp.read(65536)
            xml_text = xml_bytes.decode("utf-8", errors="ignore")
            xml_clean = re.sub(r'\s+xmlns(:[a-zA-Z0-9_-]+)?="[^"]*"', "", xml_text)
            xml_clean = re.sub(r"<(/?)[a-zA-Z0-9_-]+:", r"<\1", xml_clean)
            root = ET.fromstring(xml_clean.encode("utf-8"))

            dev_node = root.find(".//device")
            if dev_node is None:
                return
            friendly = (dev_node.findtext("friendlyName") or "").strip()
            manuf = (dev_node.findtext("manufacturer") or "").strip()
            model = (dev_node.findtext("modelName") or "").strip()
            device_type = (dev_node.findtext("deviceType") or "").strip()

            control_url = ""
            for srv in root.findall(".//service"):
                stype = (srv.findtext("serviceType") or "").strip()
                if "AVTransport" in stype:
                    ctrl = (srv.findtext("controlURL") or "").strip()
                    if ctrl:
                        cand_ctrl = urllib.parse.urljoin(loc_url, ctrl)
                        if _is_safe_device_url(cand_ctrl, expected_host=fallback_ip):
                            control_url = cand_ctrl
                        break

            combined = f"{friendly} {manuf} {model} {device_type}"
            is_tv_or_renderer = (
                bool(control_url)
                or "MediaRenderer" in device_type
                or "RemoteControlReceiver" in device_type
                or any(k in combined.lower() for k in ("tv", "webos", "tizen", "bravia", "samsung", "lg", "dlna", "renderer"))
            )
            if not is_tv_or_renderer:
                return

            parsed = urllib.parse.urlparse(loc_url)
            host_ip = parsed.hostname or fallback_ip
            port = parsed.port or 1900
            brand = infer_brand(combined)
            name = friendly or f"{brand} ({host_ip})"
            dev_id = f"dlna-{host_ip}"

            if control_url:
                self._register_discovered_device({
                    "id": dev_id,
                    "name": name,
                    "brand": brand,
                    "protocol": "dlna",
                    "address": host_ip,
                    "port": port,
                    "details": f"{brand} • DLNA / UPnP ({host_ip})",
                    "control_url": control_url,
                })
                # Propagate DLNA control_url to any webos/tizen engine entry on the same IP
                with self.lock:
                    for d in self.devices.values():
                        if d.get("address") == host_ip and not d.get("control_url"):
                            d["control_url"] = control_url

            # Always probe direct TV engines (LG webOS 3001/3000, Samsung Tizen 8001/8002) for discovered TVs
            if host_ip:
                self._probe_tv_direct_engines(host_ip, known_name=name)
        except Exception:
            pass

    def _discover_avahi_mdns(self):
        services = [
            ("_googlecast._tcp", "chromecast"),
            ("_airplay._tcp", "airplay"),
        ]
        unicast_probed_ips = set()
        probe_threads = []
        for svc_type, proto in services:
            out = ""
            try:
                out = subprocess.check_output(
                    ["avahi-browse", "-rpt", svc_type],
                    text=True,
                    timeout=2.5,
                    stderr=subprocess.DEVNULL,
                )
            except subprocess.TimeoutExpired as te:
                if te.output:
                    out = te.output.decode("utf-8", errors="ignore") if isinstance(te.output, bytes) else str(te.output)
            except Exception:
                out = ""

            for line in out.splitlines():
                if not line.startswith("="):
                    continue
                parts = line.split(";")
                if len(parts) < 9:
                    continue
                ip_ver = parts[2]
                raw_name = unescape_avahi(parts[3])
                address = parts[7]
                port_str = parts[8]
                txt = unescape_avahi(parts[9]) if len(parts) > 9 else ""
                if ip_ver != "IPv4" or not address or address.startswith("127."):
                    continue
                port = int(port_str) if port_str.isdigit() else (8009 if proto == "chromecast" else 7000)

                fn_match = re.search(r'"fn=([^"]+)"', txt)
                md_match = re.search(r'"md=([^"]+)"', txt)
                model_match = re.search(r'"model=([^"]+)"', txt)
                friendly = fn_match.group(1) if fn_match else raw_name
                model = md_match.group(1) if md_match else (model_match.group(1) if model_match else "")

                # Filter out MacBooks, iMacs, Mac minis, and PCs advertising AirPlay Receiver on port 7000
                if is_computer_or_non_tv(friendly, model, txt):
                    with self.lock:
                        self._purge_computer_ip_locked(address)
                    continue

                brand = infer_brand(f"{friendly} {model} {txt} {proto}")
                eff_proto = "webos" if (brand == "LG" or "webos" in friendly.lower()) else proto
                eff_port = 3001 if eff_proto == "webos" else port
                dev_id = f"{eff_proto}-{address}"
                proto_label = (
                    "LG webOS SSAP"
                    if eff_proto == "webos"
                    else (
                        "Android TV / Google Cast"
                        if eff_proto == "chromecast"
                        else f"Apple TV / AirPlay 2{' (' + model + ')' if model else ''}"
                    )
                )

                self._register_discovered_device({
                    "id": dev_id,
                    "name": friendly,
                    "brand": brand,
                    "protocol": eff_proto,
                    "address": address,
                    "port": eff_port,
                    "model": model,
                    "details": f"{brand} • {proto_label} ({address}:{eff_port})",
                    "control_url": "",
                })
                if address not in unicast_probed_ips:
                    unicast_probed_ips.add(address)
                    t = threading.Thread(target=self._query_unicast_ssdp, args=(address,), daemon=True)
                    t.start()
                    probe_threads.append(t)

        for t in probe_threads:
            t.join(timeout=1.5)

    def _discover_miracast_p2p(self):
        try:
            sys_bus = dbus.SystemBus()
            nm = dbus.Interface(
                sys_bus.get_object("org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager"),
                "org.freedesktop.NetworkManager",
            )
            for dev_path in nm.GetDevices():
                dev_props = dbus.Interface(
                    sys_bus.get_object("org.freedesktop.NetworkManager", dev_path),
                    "org.freedesktop.DBus.Properties",
                )
                dtype = int(dev_props.Get("org.freedesktop.NetworkManager.Device", "DeviceType"))
                if dtype == 30:
                    p2p_iface = dbus.Interface(
                        sys_bus.get_object("org.freedesktop.NetworkManager", dev_path),
                        "org.freedesktop.NetworkManager.Device.WifiP2P",
                    )
                    try:
                        p2p_iface.StartFind(dbus.Dictionary({}, signature="sv"))
                    except Exception:
                        pass
                    peers = dev_props.Get("org.freedesktop.NetworkManager.Device.WifiP2P", "Peers")
                    for peer_path in peers:
                        p_props = dbus.Interface(
                            sys_bus.get_object("org.freedesktop.NetworkManager", peer_path),
                            "org.freedesktop.DBus.Properties",
                        )
                        p_name = str(p_props.Get("org.freedesktop.NetworkManager.WifiP2PPeer", "Name"))
                        p_mac = str(p_props.Get("org.freedesktop.NetworkManager.WifiP2PPeer", "HwAddress"))
                        try:
                            wfd_ies = p_props.Get("org.freedesktop.NetworkManager.WifiP2PPeer", "WfdIEs")
                        except Exception:
                            wfd_ies = b""
                        # Skip non-Miracast Wi-Fi Direct devices (e.g. Epson/HP printers have empty WfdIEs)
                        if not wfd_ies or len(wfd_ies) == 0:
                            continue
                        if is_computer_or_non_tv(p_name):
                            continue
                        if p_name or p_mac:
                            brand = infer_brand(p_name)
                            self._register_discovered_device({
                                "id": f"miracast-{p_mac}",
                                "name": p_name or f"Miracast TV ({p_mac})",
                                "brand": brand,
                                "protocol": "miracast",
                                "address": p_mac,
                                "port": 7236,
                                "details": f"{brand} • Miracast Wi-Fi Direct ({p_mac})",
                                "control_url": "",
                            })
        except Exception:
            pass

        try:
            sess_bus = dbus.SessionBus()
            nd_obj = sess_bus.get_object(
                "com.deepin.Cooperation.NetworkDisplay",
                "/com/deepin/Cooperation/NetworkDisplay",
            )
            nd_iface = dbus.Interface(nd_obj, "com.deepin.Cooperation.NetworkDisplay")
            nd_props = dbus.Interface(nd_obj, "org.freedesktop.DBus.Properties")
            try:
                nd_iface.Enable(dbus.Boolean(True))
                nd_iface.Refresh()
            except Exception:
                pass
            sink_paths = nd_props.Get("com.deepin.Cooperation.NetworkDisplay", "SinkList")
            for sink_path in sink_paths:
                try:
                    s_obj = sess_bus.get_object("com.deepin.Cooperation.NetworkDisplay", str(sink_path))
                    s_props = dbus.Interface(s_obj, "org.freedesktop.DBus.Properties")
                    name = str(s_props.Get("com.deepin.Cooperation.NetworkDisplay.Sink", "Name"))
                    mac = str(s_props.Get("com.deepin.Cooperation.NetworkDisplay.Sink", "HwAddress"))
                    if name or mac:
                        brand = infer_brand(name)
                        self._register_discovered_device({
                            "id": f"miracast-{mac or name}",
                            "name": name or f"Miracast Display ({mac})",
                            "brand": brand,
                            "protocol": "miracast",
                            "address": mac or str(sink_path),
                            "port": 7236,
                            "details": f"{brand} • Miracast P2P ({mac})",
                            "control_url": str(sink_path),
                        })
                except Exception:
                    pass
        except Exception:
            pass

    def _discover_subnet_smart_tvs(self):
        subnets = get_all_lan_Subnets()
        for self_ip, prefix in subnets[:2]:
            candidate_ips = set()
            try:
                neigh_out = subprocess.check_output(["ip", "neigh", "show"], text=True, timeout=1.5)
                for line in neigh_out.splitlines():
                    parts = line.split()
                    if parts and parts[0].startswith(prefix + ".") and parts[0] != self_ip:
                        candidate_ips.add(parts[0])
            except Exception:
                pass

            probe_threads = []
            for ip in list(candidate_ips)[:32]:
                with self.lock:
                    if ip in self.ignored_computer_ips:
                        continue
                t = threading.Thread(target=self._query_unicast_ssdp, args=(ip,), daemon=True)
                t.start()
                probe_threads.append(t)
            for t in probe_threads:
                t.join(timeout=2.5)

    def _probe_single_ip(self, ip, custom_name="", forced_proto="", is_manual=True):
        if forced_proto == "auto":
            forced_proto = ""

        with self.lock:
            if not is_manual and ip in self.ignored_computer_ips:
                return ""

        # Probe LG webOS & Samsung Tizen direct engines first
        self._probe_tv_direct_engines(ip, known_name=custom_name, is_manual=is_manual)

        # During automatic ARP neighbor scanning (is_manual=False), NEVER blindly register port 7000 (macOS AirPlay ControlCenter)
        # or port 3000 (Node.js/React dev server on developer laptops). Real AirPlay TVs are discovered with model metadata via mDNS.
        if is_manual:
            ports_to_test = [
                (3001, "webos", "LG Smart TV (webOS SSAP)"),
                (3000, "webos", "LG Smart TV (webOS SSAP)"),
                (8002, "tizen", "Samsung Smart TV (Tizen SmartView)"),
                (8001, "tizen", "Samsung Smart TV (Tizen SmartView)"),
                (8443, "chromecast", "Android TV / Chromecast"),
                (8008, "chromecast", "Android TV / Chromecast"),
                (7000, "airplay", "Apple TV / AirPlay Receiver"),
                (7676, "dlna", "Samsung DLNA TV"),
                (52235, "dlna", "Samsung DLNA TV"),
            ]
        else:
            ports_to_test = [
                (3000, "webos", "LG Smart TV (webOS SSAP)"),
                (8443, "chromecast", "Android TV / Chromecast"),
                (8008, "chromecast", "Android TV / Chromecast"),
                (7676, "dlna", "Samsung DLNA TV"),
                (52235, "dlna", "Samsung DLNA TV"),
            ]
        first_id = ""
        for port, proto, default_label in ports_to_test:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(0.25)
                res = s.connect_ex((ip, port))
                s.close()
                if res == 0:
                    use_proto = forced_proto or proto
                    reg_port = 8009 if use_proto == "chromecast" else (3001 if use_proto == "webos" else port)
                    name = custom_name or f"{default_label} ({ip})"
                    brand = infer_brand(f"{name} {use_proto}")
                    dev_id = f"tv-{ip}"
                    self._register_discovered_device({
                        "id": dev_id,
                        "name": name,
                        "brand": brand,
                        "protocol": use_proto,
                        "address": ip,
                        "port": reg_port,
                        "details": f"{brand} • {ip} ({use_proto.upper()})",
                        "control_url": "",
                    })
                    if not first_id:
                        first_id = dev_id
                    if forced_proto:
                        return dev_id
            except Exception:
                pass

        if first_id:
            return first_id

        if custom_name or forced_proto:
            use_proto = forced_proto or "dlna"
            brand = infer_brand(f"{custom_name} {use_proto}")
            dev_id = f"{use_proto}-{ip}"
            self._register_discovered_device({
                "id": dev_id,
                "name": custom_name or f"{brand} ({ip})",
                "brand": brand,
                "protocol": use_proto,
                "address": ip,
                "port": 8989,
                "details": f"{brand} • {use_proto.upper()} ({ip})",
                "control_url": "",
            })
            return dev_id
        return ""

    # -------------------- 7 Protocol Casting Engines (Strict Device Approval) --------------------

    def _confirm_cast_approved(self, device_id, info_msg="", attempt_id=None):
        with self.lock:
            if attempt_id is not None and self.cast_attempt_id != attempt_id:
                return False
            if self.active_device_id != device_id or self.status not in ("connecting", "casting"):
                return False
            self.status = "casting"
            self.last_error = info_msg
            for d in self.devices.values():
                d["state"] = "casting" if d["id"] == device_id else "available"
        self._schedule_emit_devices()
        return True

    def _fail_cast_connection(self, device_id, err_msg, attempt_id=None):
        owns_active = False
        stale_cast = None
        with self.lock:
            if (attempt_id is None or self.cast_attempt_id == attempt_id) and self.active_device_id == device_id:
                owns_active = True
                self.status = "idle"
                self.active_device_id = ""
                self.active_device_name = ""
                self.active_protocol = ""
                self.last_error = err_msg
                stale_cast = self.active_chromecast
                self.active_chromecast = None
                for d in self.devices.values():
                    d["state"] = "available"
        if stale_cast is not None:
            try:
                stale_cast.disconnect(timeout=1.0)
            except Exception:
                pass
        if owns_active:
            self.stop_all_stream_processes()
            self._schedule_emit_devices()

    def _ensure_virtual_tv_running(self):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(0.25)
            if s.connect_ex(("127.0.0.1", 3099)) == 0:
                s.close()
                return True
            s.close()
        except Exception:
            pass

        vtv_bin = ""
        if os.path.exists(vtv_bin):
            env = os.environ.copy()
            env.setdefault("DISPLAY", ":0")
            env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
            subprocess.Popen([vtv_bin], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
            for _ in range(15):
                time.sleep(0.15)
                try:
                    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    s.settimeout(0.2)
                    if s.connect_ex(("127.0.0.1", 3099)) == 0:
                        s.close()
                        return True
                    s.close()
                except Exception:
                    pass
        return False

    def _wake_lg_wowlan(self, target_ip):
        """Send 802.11 Wake-on-WLAN Magic Packet so LG webOS TV wakes its Wi-Fi chip from DTIM sleep."""
        if not target_ip or target_ip == "127.0.0.1":
            return
        mac_hex = ""
        try:
            out = subprocess.check_output(["ip", "neigh", "show", target_ip], text=True, timeout=0.5)
            m = re.search(r"lladdr\s+([0-9a-fA-F:]{17})", out)
            if m:
                mac_hex = m.group(1).replace(":", "").lower()
        except Exception:
            pass
        if len(mac_hex) != 12:
            return
        try:
            pkt = b"\xff" * 6 + bytes.fromhex(mac_hex) * 16
            parts = target_ip.split(".")
            bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255" if len(parts) == 4 else "255.255.255.255"
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for _ in range(3):
                for dst in (bcast, target_ip, "255.255.255.255"):
                    for port in (9, 7, 3001, 3000):
                        try:
                            s.sendto(pkt, (dst, port))
                        except Exception:
                            pass
            s.close()
        except Exception:
            pass

    def _start_lg_webos_engine(self, dev):
        """Engine 1: LG webOS Direct SSAP WebSocket (wss://:3001 / ws://:3000) with explicit TV pairing approval."""
        dev_id = dev["id"]
        target_ip = dev.get("address", "")
        local_ip = "127.0.0.1" if target_ip == "127.0.0.1" else get_lan_ip(target_ip)
        tok = self.get_session_token()
        web_url = f"http://{local_ip}:{STREAM_PORT}/?autostart=1&k={tok}&t={int(time.time() * 1000)}"
        attempt_id = self.cast_attempt_id

        def worker():
            if target_ip == "127.0.0.1":
                self._ensure_virtual_tv_running()
            else:
                self._wake_lg_wowlan(target_ip)

            keys = load_json_store(LG_KEYS_FILE)
            # For Virtual Smart TV (127.0.0.1), always request interactive on-screen TV approval
            client_key = "" if target_ip == "127.0.0.1" else keys.get(target_ip, "")
            ws = None
            approved = False
            ports = [(3099, False)] if target_ip == "127.0.0.1" else [(3001, True), (3001, True), (3001, True), (3000, False)]
            reg_payload = {
                "forcePairing": False,
                "pairingType": "PROMPT",
                "manifest": {
                    "manifestVersion": 1,
                    "appVersion": APP_VERSION,
                    "permissions": [
                        "LAUNCH",
                        "LAUNCH_WEBAPP",
                        "APP_TO_APP",
                        "CONTROL_AUDIO",
                        "CONTROL_DISPLAY",
                        "CONTROL_INPUT_MEDIA_PLAYBACK",
                        "READ_INSTALLED_APPS",
                        "READ_RUNNING_APPS",
                    ],
                },
            }
            if client_key:
                reg_payload["client-key"] = client_key

            for port, use_ssl in ports:
                candidate = MinimalWebSocket(target_ip, port, "/", use_ssl=use_ssl, timeout=4.0)
                try:
                    candidate.connect()
                    candidate.send_json({
                        "id": "reg_1",
                        "type": "register",
                        "payload": reg_payload,
                    })
                    with self.lock:
                        if self.cast_attempt_id == attempt_id:
                            self.last_error = "Waiting for 'Accept' on TV screen..."
                    self._schedule_emit_state()

                    candidate.sock.settimeout(25.0)
                    got_eof = False
                    for _ in range(6):
                        resp = candidate.recv_json()
                        if not resp:
                            got_eof = True
                            break
                        rtype = resp.get("type", "")
                        if rtype == "registered":
                            approved = True
                            ws = candidate
                            new_key = resp.get("payload", {}).get("client-key")
                            if new_key and target_ip != "127.0.0.1":
                                keys[target_ip] = new_key
                                save_json_store(LG_KEYS_FILE, keys)
                            break
                        if rtype == "error":
                            candidate.close()
                            self._fail_cast_connection(dev_id, "Connection declined on TV", attempt_id)
                            return
                    if approved:
                        break
                    candidate.close()
                    if got_eof:
                        self._wake_lg_wowlan(target_ip)
                        time.sleep(0.55)
                except Exception:
                    candidate.close()
                    self._wake_lg_wowlan(target_ip)
                    time.sleep(0.55)
                    continue

            if not approved or ws is None:
                self._fail_cast_connection(dev_id, "TV approval timed out or declined", attempt_id)
                return

            try:
                self.active_webos_ws = ws

                with self.lock:
                    if self.cast_attempt_id != attempt_id or self.active_device_id != dev_id:
                        return

                toast_msg = (
                    "Hezarfen Cast Connected (WebRTC GPU H.264)"
                    if (self.webrtc and self.webrtc.available)
                    else "Hezarfen Cast Connected (MSE GPU H.264)"
                )
                ws.send_json({
                    "id": "toast_1",
                    "type": "request",
                    "uri": "ssap://system.notifications/createToast",
                    "payload": {"message": toast_msg},
                })

                # Launch LG webOS borderless full-screen PWA container (com.webos.app.tinybrowser)
                # for real-time WebRTC GPU H.264 + Opus streaming (with automatic MSE fMP4 fallback)
                if target_ip != "127.0.0.1":
                    try:
                        ws.sock.settimeout(1.5)
                        try:
                            ws.recv_json()  # Drain toast_1 response
                        except Exception:
                            pass
                        ws.send_json({
                            "id": "fg_check_tiny",
                            "type": "request",
                            "uri": "ssap://com.webos.applicationManager/getForegroundAppInfo",
                        })
                        fg_resp = ws.recv_json()
                        fg_app = fg_resp.get("payload", {}).get("appId", "")
                        if fg_app == "com.webos.app.tinybrowser":
                            ws.send_json({
                                "id": "close_tiny_pre",
                                "type": "request",
                                "uri": "ssap://system.launcher/close",
                                "payload": {"id": "com.webos.app.tinybrowser"},
                            })
                            try:
                                ws.recv_json()
                            except Exception:
                                pass
                            time.sleep(0.85)
                        launch_ts = time.time()
                        ws.send_json({
                            "id": "launch_tiny_1",
                            "type": "request",
                            "uri": "ssap://system.launcher/launch",
                            "payload": {
                                "id": "com.webos.app.tinybrowser",
                                "params": {"contentTarget": web_url},
                            },
                        })
                        launch_resp = ws.recv_json()
                        if launch_resp.get("payload", {}).get("returnValue", False):
                            deadline = time.time() + 3.5
                            while time.time() < deadline:
                                with self.lock:
                                    if self.cast_attempt_id != attempt_id or self.active_device_id != dev_id:
                                        return
                                    if self.active_web_clients > 0 or self.last_web_poll_ts >= launch_ts:
                                        self._confirm_cast_approved(dev_id, "", attempt_id)
                                        return
                                time.sleep(0.1)
                            self._confirm_cast_approved(dev_id, "", attempt_id)
                            return
                    except Exception:
                        pass

                # Fallback for Virtual Smart TV (127.0.0.1) or older LG webOS TVs without tinybrowser
                ws.send_json({
                    "id": "open_browser_1",
                    "type": "request",
                    "uri": "ssap://system.launcher/open",
                    "payload": {"target": web_url},
                })
                self._confirm_cast_approved(dev_id, "", attempt_id)
            except Exception:
                self._fail_cast_connection(dev_id, "TV rejected connection or closed", attempt_id)
            finally:
                if target_ip != "127.0.0.1":
                    with self.lock:
                        if self.active_webos_ws is ws:
                            self.active_webos_ws = None
                    ws.close()

        threading.Thread(target=worker, daemon=True).start()
        return True, f"Waiting for TV approval ({target_ip})..."

    def _start_samsung_tizen_engine(self, dev):
        """Engine 2: Samsung Tizen SmartView WebSocket (:8002/:8001) with explicit TV pairing approval."""
        dev_id = dev["id"]
        target_ip = dev.get("address", "")
        local_ip = get_lan_ip(target_ip)
        tok = self.get_session_token()
        web_url = f"http://{local_ip}:{STREAM_PORT}/?autostart=1&k={tok}"
        attempt_id = self.cast_attempt_id

        def worker():
            tokens = load_json_store(SAMSUNG_TOKENS_FILE)
            token = tokens.get(target_ip, "")
            app_name_b64 = base64.b64encode(b"Deepin Ekran Yansitma").decode("ascii")
            approved = False

            for port, use_ssl in [(8002, True), (8001, False)]:
                path = f"/api/v2/channels/samsung.remote.control?name={app_name_b64}"
                if token:
                    path += f"&token={token}"
                ws = MinimalWebSocket(target_ip, port, path, use_ssl=use_ssl, timeout=15.0)
                try:
                    ws.connect()
                    resp = ws.recv_json()
                    if resp.get("event") != "ms.channel.connect":
                        ws.close()
                        continue
                    new_tok = resp.get("data", {}).get("token")
                    if new_tok:
                        tokens[target_ip] = new_tok
                        save_json_store(SAMSUNG_TOKENS_FILE, tokens)

                    with self.lock:
                        if self.cast_attempt_id != attempt_id or self.active_device_id != dev_id:
                            ws.close()
                            return

                    self.ensure_frame_grabber()
                    ws.send_json({
                        "method": "ms.channel.emit",
                        "params": {
                            "event": "ed.apps.launch",
                            "to": "host",
                            "data": {
                                "appId": "org.tizen.browser",
                                "action_type": "NATIVE_LAUNCH",
                                "metaTag": web_url,
                            },
                        },
                    })
                    approved = self._confirm_cast_approved(dev_id, "", attempt_id)
                    time.sleep(0.5)
                    ws.close()
                    break
                except Exception:
                    ws.close()
                    continue

            if not approved:
                self._fail_cast_connection(dev_id, "Samsung TV rejected connection", attempt_id)

        threading.Thread(target=worker, daemon=True).start()
        return True, f"Samsung Waiting for TV approval ({target_ip})..."

    def _start_dlna_cast(self, dev):
        """Engine 5: Universal DLNA / UPnP AVTransport SOAP Engine."""
        dev_id = dev["id"]
        target_ip = dev.get("address", "")
        local_ip = get_lan_ip(target_ip)
        tok = self.get_session_token()
        stream_url = f"http://{local_ip}:{STREAM_PORT}/stream.ts?k={tok}"
        safe_stream_url = xml_escape(stream_url)
        control_url = dev.get("control_url", "")
        attempt_id = self.cast_attempt_id

        def worker():
            ctrl = control_url
            if not ctrl:
                with self.lock:
                    for d in self.devices.values():
                        if d.get("address") == target_ip and d.get("control_url"):
                            ctrl = d["control_url"]
                            break
            if not ctrl or not _is_safe_device_url(ctrl, expected_host=target_ip):
                self._fail_cast_connection(dev_id, "DLNA control URL not found", attempt_id)
                return

            didl_metadata = (
                '&lt;DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/" '
                'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/"&gt;'
                '&lt;item id="0" parentID="-1" restricted="1"&gt;'
                '&lt;dc:title&gt;Hezarfen Cast&lt;/dc:title&gt;'
                '&lt;upnp:class&gt;object.item.videoItem&lt;/upnp:class&gt;'
                f'&lt;res protocolInfo="http-get:*:video/mp2t:DLNA.ORG_PN=AVC_TS_MP_HD_AAC_MULT5;DLNA.ORG_OP=00;DLNA.ORG_CI=1;DLNA.ORG_FLAGS=8d700000000000000000000000000000"&gt;{safe_stream_url}&lt;/res&gt;'
                '&lt;/item&gt;&lt;/DIDL-Lite&gt;'
            )
            set_uri_body = f"""<?xml version="1.0" encoding="utf-8"?>
<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">
  <s:Body>
    <u:SetAVTransportURI xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">
      <InstanceID>0</InstanceID>
      <CurrentURI>{safe_stream_url}</CurrentURI>
      <CurrentURIMetaData>{didl_metadata}</CurrentURIMetaData>
    </u:SetAVTransportURI>
  </s:Body>
</s:Envelope>"""
            play_body = """<?xml version="1.0" encoding="utf-8"?>
<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">
  <s:Body>
    <u:Play xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">
      <InstanceID>0</InstanceID>
      <Speed>1</Speed>
    </u:Play>
  </s:Body>
</s:Envelope>"""
            stop_body = """<?xml version="1.0" encoding="utf-8"?>
<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">
  <s:Body>
    <u:Stop xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">
      <InstanceID>0</InstanceID>
    </u:Stop>
  </s:Body>
</s:Envelope>"""
            try:
                # Best-effort Stop first to avoid UPnPError 701 (Transition not available)
                try:
                    sreq = urllib.request.Request(
                        ctrl,
                        data=stop_body.encode("utf-8"),
                        headers={
                            "Content-Type": 'text/xml; charset="utf-8"',
                            "SOAPAction": '"urn:schemas-upnp-org:service:AVTransport:1#Stop"',
                            "User-Agent": "Hezarfen-Cast-DLNA/1.0",
                        },
                        method="POST",
                    )
                    with _safe_urlopen(sreq, timeout=2.0) as sresp:
                        sresp.read(65536)
                except Exception:
                    pass
                for action, soap_xml in [("SetAVTransportURI", set_uri_body), ("Play", play_body)]:
                    req = urllib.request.Request(
                        ctrl,
                        data=soap_xml.encode("utf-8"),
                        headers={
                            "Content-Type": 'text/xml; charset="utf-8"',
                            "SOAPAction": f'"urn:schemas-upnp-org:service:AVTransport:1#{action}"',
                            "User-Agent": "Hezarfen-Cast-DLNA/1.0",
                        },
                        method="POST",
                    )
                    with _safe_urlopen(req, timeout=6.0) as resp:
                        if resp.status >= 300:
                            raise RuntimeError(f"HTTP {resp.status}")
                        resp.read(65536)
                self._confirm_cast_approved(dev_id, "", attempt_id)
            except Exception:
                self._fail_cast_connection(dev_id, "DLNA renderer rejected connection", attempt_id)

        threading.Thread(target=worker, daemon=True).start()
        return True, f"Waiting for DLNA renderer ({dev['name']})..."

    def _stop_dlna_cast(self, dev):
        control_url = dev.get("control_url", "")
        target_ip = dev.get("address", "")
        if not control_url or not _is_safe_device_url(control_url, expected_host=target_ip or None):
            return
        stop_body = """<?xml version="1.0" encoding="utf-8"?>
<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">
  <s:Body>
    <u:Stop xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">
      <InstanceID>0</InstanceID>
    </u:Stop>
  </s:Body>
</s:Envelope>"""
        try:
            req = urllib.request.Request(
                control_url,
                data=stop_body.encode("utf-8"),
                headers={
                    "Content-Type": 'text/xml; charset="utf-8"',
                    "SOAPAction": '"urn:schemas-upnp-org:service:AVTransport:1#Stop"',
                },
                method="POST",
            )
            with _safe_urlopen(req, timeout=1.5) as resp:
                resp.read(4096)
        except Exception:
            pass

    def _catchup_chromecast_live_edge(self, cast, attempt_id, gen=0, target_ip=""):
        """Clean live-stream watchdog: no playback-rate pitch distortion; reloads only on hard stall."""
        mc = cast.media_controller
        last_reload_ts = time.time()
        stall_since = 0.0
        last_ct = -1.0

        try:
            while True:
                with self.lock:
                    if (
                        self.cast_attempt_id != attempt_id
                        or self.active_chromecast is not cast
                        or self.status not in ("connecting", "casting")
                        or (gen > 0 and self.catchup_gen != gen)
                    ):
                        break

                evt = threading.Event()
                try:
                    mc.update_status(callback_function_param=lambda *_: evt.set())
                except Exception:
                    try:
                        mc.update_status()
                    except Exception:
                        pass
                evt.wait(timeout=0.4)

                sid = mc.status.media_session_id if mc.status else None
                if not sid:
                    time.sleep(0.5)
                    continue

                state = mc.status.player_state
                now = time.time()
                ct = getattr(mc.status, "adjusted_current_time", None)
                if ct is None:
                    ct = mc.status.current_time or 0.0
                start_ts = self.last_stream_start_ts
                true_lag = ((now - start_ts) - ct) if (start_ts > 0 and ct > 0.1) else 0.0

                if state == "PLAYING" and ct > last_ct + 0.01:
                    last_ct = ct
                    stall_since = 0.0
                elif state in ("BUFFERING", "PAUSED") or (state == "PLAYING" and abs(ct - last_ct) < 0.01):
                    if stall_since == 0.0:
                        stall_since = now

                need_reload = (
                    (true_lag > 10.0 and (now - last_reload_ts) > 25.0)
                    or (stall_since > 0.0 and (now - stall_since) > 9.0 and (now - last_reload_ts) > 20.0)
                )
                if need_reload:
                    _log(f"chromecast live reload (lag={true_lag:.1f}s)")
                    last_reload_ts = now
                    stall_since = 0.0
                    last_ct = -1.0
                    self.last_stream_start_ts = 0.0
                    local_ip = get_lan_ip(target_ip)
                    tok = self.get_session_token()
                    fresh_url = f"http://{local_ip}:{STREAM_PORT}/stream.mp4?k={tok}&t={int(now * 1000)}"
                    try:
                        mc.play_media(
                            fresh_url,
                            "video/mp4",
                            title="Hezarfen Cast",
                            stream_type="LIVE",
                            autoplay=True,
                        )
                    except Exception:
                        pass
                    time.sleep(2.0)
                    continue

                time.sleep(1.0)
        except Exception:
            pass

    def _start_chromecast(self, dev):
        """Engine 3: Android TV / Google TV / Chromecast Engine (WebRTC GPU H.264 via DashCast + clean LIVE fMP4 Fallback)."""
        dev_id = dev["id"]
        target_ip = dev.get("address", "")
        port = int(dev.get("port", 8009) or 8009)
        local_ip = get_lan_ip(target_ip)
        ts_ms = int(time.time() * 1000)
        tok = self.get_session_token()
        web_url = f"http://{local_ip}:{STREAM_PORT}/?cast=1&k={tok}&t={ts_ms}"
        stream_url = f"http://{local_ip}:{STREAM_PORT}/stream.mp4?k={tok}&t={ts_ms}"
        attempt_id = self.cast_attempt_id

        def worker():
            cast = None
            try:
                import pychromecast
                from pychromecast.controllers.dashcast import DashCastController
                if hasattr(pychromecast, "get_chromecast_from_host"):
                    cast = pychromecast.get_chromecast_from_host(
                        (target_ip, port, None, dev.get("model") or "", dev.get("name", "Chromecast")),
                        timeout=5.0,
                    )
                else:
                    cast = pychromecast.Chromecast(target_ip, port=port, timeout=5.0, retry_wait=1.5)
                cast.wait(timeout=6.0)
                with self.lock:
                    if self.cast_attempt_id != attempt_id or self.active_device_id != dev_id:
                        try:
                            cast.quit_app()
                            cast.disconnect(timeout=1.0)
                        except Exception:
                            pass
                        return
                    self.active_chromecast = cast
                    self.active_chromecast_is_webrtc = False
                    self.catchup_gen += 1
                    my_gen = self.catchup_gen

                # 1. Primary: Launch our real-time WebRTC GPU H.264 + Opus receiver inside Android TV Chromium via DashCast
                if self.webrtc and self.webrtc.available:
                    launch_ts = time.time()
                    try:
                        d_ctrl = DashCastController()
                        cast.register_handler(d_ctrl)
                        d_ctrl.load_url(web_url, force=True)
                        # Android TV boxes can take 30+ s to open the app, and any new launch cancels the pending one.
                        deadline = launch_ts + 45.0
                        app_open = False
                        while time.time() < deadline:
                            if not app_open and cast.app_id == d_ctrl.supporting_app_id:
                                app_open = True
                                deadline = time.time() + 8.5
                            if getattr(cast.socket_client.receiver_controller, "launch_failure", None):
                                break
                            with self.lock:
                                if self.cast_attempt_id != attempt_id or self.active_device_id != dev_id:
                                    return
                                if self.active_web_clients > 0 or self.last_web_poll_ts >= launch_ts:
                                    self.active_chromecast_is_webrtc = True
                                    _log(f"chromecast ({target_ip}) connected via WebRTC GPU H.264!")
                                    self._confirm_cast_approved(dev_id, "", attempt_id)
                                    return
                            time.sleep(0.15)
                        _log(f"chromecast ({target_ip}) DashCast WebRTC timeout -> falling back to LIVE fMP4")
                    except Exception as dexc:
                        _log(f"chromecast ({target_ip}) DashCast warning: {dexc}")

                # 2. Fallback: Default Media Receiver (/stream.mp4) with monotonic-DTS VA-API H.264 + AAC
                if self.audio_enabled:
                    self.ensure_audio_keepalive()
                mc = cast.media_controller
                mc.play_media(
                    stream_url,
                    "video/mp4",
                    title="Hezarfen Cast",
                    stream_type="LIVE",
                    autoplay=True,
                )
                mc.block_until_active(timeout=20.0)
                if mc.status.media_session_id is None:
                    raise RuntimeError("receiver never started playback")
                self._confirm_cast_approved(dev_id, "", attempt_id)
                threading.Thread(
                    target=self._catchup_chromecast_live_edge,
                    args=(cast, attempt_id, my_gen, target_ip),
                    daemon=True,
                ).start()
            except Exception as exc:
                _log(f"chromecast error ({target_ip}): {exc}")
                if cast is not None and self.active_chromecast is not cast:
                    try:
                        cast.disconnect(timeout=1.0)
                    except Exception:
                        pass
                self._fail_cast_connection(dev_id, "Android TV / Chromecast failed to connect", attempt_id)

        threading.Thread(target=worker, daemon=True).start()
        return True, f"Connecting to Android TV / Chromecast ({target_ip})..."

    def _start_airplay_engine(self, dev):
        """Engine 4: Apple TV / AirPlay 2 Engine (Port 7000 PTTH /play + Live VA-API HLS .m3u8)."""
        dev_id = dev["id"]
        target_ip = dev.get("address", "")
        port = int(dev.get("port", 7000) or 7000)
        local_ip = get_lan_ip(target_ip)
        tok = self.get_session_token()
        hls_url = f"http://{local_ip}:{STREAM_PORT}/stream.m3u8?k={tok}"
        attempt_id = self.cast_attempt_id

        self.ensure_hls_stream()

        def worker():
            session_id = str(uuid.uuid4()).upper()
            play_sock = None
            try:
                m3u8_file = os.path.join(HLS_DIR, "stream.m3u8")
                deadline = time.time() + 2.5
                while not os.path.exists(m3u8_file) and time.time() < deadline:
                    time.sleep(0.15)

                s = socket.create_connection((target_ip, port), timeout=3.0)
                with self.lock:
                    if self.cast_attempt_id != attempt_id or self.active_device_id != dev_id:
                        s.close()
                        return
                    self.active_airplay_sock = s

                rev_req = (
                    "POST /reverse HTTP/1.1\r\n"
                    f"Host: {target_ip}:{port}\r\n"
                    "Upgrade: PTTH/1.0\r\n"
                    "Connection: Upgrade\r\n"
                    "X-Apple-Purpose: event\r\n"
                    "User-Agent: MediaControl/1.0\r\n"
                    f"X-Apple-Session-ID: {session_id}\r\n"
                    "Content-Length: 0\r\n\r\n"
                )
                s.sendall(rev_req.encode("utf-8"))

                play_sock = socket.create_connection((target_ip, port), timeout=3.0)
                plist_body = plistlib.dumps({
                    "Content-Location": hls_url,
                    "Start-Position": 0.0,
                }, fmt=plistlib.FMT_BINARY)
                play_req = (
                    "POST /play HTTP/1.1\r\n"
                    f"Host: {target_ip}:{port}\r\n"
                    "User-Agent: MediaControl/1.0\r\n"
                    f"X-Apple-Session-ID: {session_id}\r\n"
                    "Content-Type: application/x-apple-binary-plist\r\n"
                    f"Content-Length: {len(plist_body)}\r\n\r\n"
                ).encode("utf-8") + plist_body
                play_sock.sendall(play_req)
                raw_resp = play_sock.recv(1024).decode("utf-8", errors="ignore")
                first_line = raw_resp.splitlines()[0] if raw_resp else ""
                if " 200 " in first_line:
                    self._confirm_cast_approved(dev_id, "", attempt_id)
                else:
                    self._fail_cast_connection(dev_id, "AirPlay rejected: pairing/PIN required", attempt_id)
            except Exception:
                self._fail_cast_connection(dev_id, "AirPlay receiver did not respond", attempt_id)
            finally:
                if play_sock is not None:
                    try:
                        play_sock.close()
                    except Exception:
                        pass

        threading.Thread(target=worker, daemon=True).start()
        return True, f"Waiting for AirPlay receiver ({target_ip})..."

    def _start_miracast(self, dev):
        """Engine 6: Miracast Wi-Fi Direct P2P Engine (Deepin NetworkDisplay Sink + WebOS Miracast Trigger)."""
        dev_id = dev["id"]
        mac_or_ip = dev.get("address", "")
        sink_path = dev.get("control_url", "")
        attempt_id = self.cast_attempt_id

        def worker():
            try:
                sess_bus = dbus.SessionBus()
                nd_obj = sess_bus.get_object(
                    "com.deepin.Cooperation.NetworkDisplay",
                    "/com/deepin/Cooperation/NetworkDisplay",
                )
                nd_iface = dbus.Interface(nd_obj, "com.deepin.Cooperation.NetworkDisplay")
                nd_props = dbus.Interface(nd_obj, "org.freedesktop.DBus.Properties")
                nd_iface.Enable(dbus.Boolean(True))
                nd_iface.Refresh()

                # If invoked on an LG webOS TV IP, wake up its native Miracast Screen Share listener first
                if "." in mac_or_ip and dev.get("brand") == "LG":
                    keys = load_json_store(LG_KEYS_FILE)
                    ckey = keys.get(mac_or_ip, "")
                    reg_payload = {
                        "forcePairing": False,
                        "pairingType": "PROMPT",
                        "manifest": {
                            "manifestVersion": 1,
                            "appVersion": APP_VERSION,
                            "permissions": ["LAUNCH", "LAUNCH_WEBAPP"],
                        },
                    }
                    if ckey:
                        reg_payload["client-key"] = ckey
                    for lg_port, use_ssl in ((3001, True), (3000, False)):
                        ws = None
                        try:
                            ws = MinimalWebSocket(mac_or_ip, lg_port, "/", use_ssl=use_ssl, timeout=3.5)
                            ws.connect()
                            ws.send_json({"id": "reg_mira", "type": "register", "payload": reg_payload})
                            resp = ws.recv_json()
                            if resp and resp.get("type") == "response":
                                resp = ws.recv_json()
                            ws.send_json({
                                "id": "mira_1",
                                "type": "request",
                                "uri": "ssap://system.launcher/launch",
                                "payload": {"id": "com.webos.app.miracast"},
                            })
                            try:
                                ws.recv_json()
                            except Exception:
                                pass
                            break
                        except Exception as exc:
                            _log(f"LG Miracast wake ({mac_or_ip}:{lg_port}) warning: {exc}")
                        finally:
                            if ws is not None:
                                ws.close()

                # Wait up to 12 seconds for a matching Sink on com.deepin.Cooperation.NetworkDisplay
                chosen_sink = sink_path if sink_path.startswith("/com/deepin/") else ""
                want_mac = mac_or_ip.strip().lower() if ":" in mac_or_ip else ""
                want_name = dev.get("name", "").strip().lower()
                for _ in range(24):
                    with self.lock:
                        if self.cast_attempt_id != attempt_id or self.active_device_id != dev_id:
                            return
                    if chosen_sink:
                        break
                    sinks = nd_props.Get("com.deepin.Cooperation.NetworkDisplay", "SinkList")
                    if sinks:
                        for cand_path in sinks:
                            cand_str = str(cand_path)
                            try:
                                sp_obj = sess_bus.get_object("com.deepin.Cooperation.NetworkDisplay", cand_str)
                                sp_props = dbus.Interface(sp_obj, "org.freedesktop.DBus.Properties")
                                sp_hw = str(sp_props.Get("com.deepin.Cooperation.NetworkDisplay.Sink", "HwAddress") or "").strip().lower()
                                sp_nm = str(sp_props.Get("com.deepin.Cooperation.NetworkDisplay.Sink", "Name") or "").strip().lower()
                                if (want_mac and sp_hw == want_mac) or (not want_mac and want_name and sp_nm == want_name):
                                    chosen_sink = cand_str
                                    break
                            except Exception:
                                continue
                        if chosen_sink:
                            break
                    nd_iface.Refresh()
                    time.sleep(0.5)

                if not chosen_sink:
                    # Fallback seamlessly to WebRTC GPU H.264 on LG webOS if TV/Wi-Fi blocks P2P beacon
                    if "." in mac_or_ip and dev.get("brand") == "LG":
                        _log("Miracast P2P sink not found in 12s -> falling back to LG webOS WebRTC")
                        with self.lock:
                            self.active_protocol = "webos"
                        self._start_lg_webos_engine(dev)
                        return
                    self._fail_cast_connection(dev_id, "No matching Miracast P2P sink found", attempt_id)
                    return

                with self.lock:
                    self.active_miracast_sink_path = chosen_sink
                s_obj = sess_bus.get_object("com.deepin.Cooperation.NetworkDisplay", chosen_sink)
                s_iface = dbus.Interface(s_obj, "com.deepin.Cooperation.NetworkDisplay.Sink")
                s_iface.Connect()
                self._confirm_cast_approved(dev_id, "", attempt_id)
            except Exception as exc:
                _log(f"miracast error: {exc}")
                self._fail_cast_connection(dev_id, "Miracast P2P connection failed", attempt_id)

        threading.Thread(target=worker, daemon=True).start()
        return True, f"Connecting via Miracast P2P ({dev['name']})..."

    # -------------------- D-Bus Methods --------------------

    @dbus.service.method(DBUS_INTERFACE, in_signature="", out_signature="a{sv}")
    def GetState(self):
        return self._to_dbus_dict(self.get_state_dict())

    @dbus.service.method(DBUS_INTERFACE, in_signature="", out_signature="aa{sv}")
    def GetEngines(self):
        return dbus.Array([self._to_dbus_dict(e) for e in ENGINE_CATALOG], signature="a{sv}")

    @dbus.service.method(DBUS_INTERFACE, in_signature="", out_signature="aa{sv}")
    def GetDevices(self):
        with self.lock:
            self._ensure_builtin_devices()
            items = list(self.devices.values())

        def sort_priority(d):
            if d.get("state") in ("casting", "connecting"):
                return (0, 0, d.get("name", ""))
            if d.get("id") == "virtual-tv":
                return (0, 1, d.get("name", ""))
            if d.get("id") == "web-receiver":
                return (4, 0, d.get("name", ""))
            proto = d.get("protocol", "")
            brand = d.get("brand", "")
            proto_order = {
                "webos": 0,
                "tizen": 1,
                "dlna": 2,
                "chromecast": 3,
                "miracast": 4,
                "airplay": 5,
            }.get(proto, 6)
            if brand in ("LG", "Samsung", "Sony", "Philips", "TCL", "Smart TV", "Xiaomi", "Android TV"):
                return (1, proto_order, d.get("name", ""))
            return (2, proto_order, d.get("name", ""))

        items.sort(key=sort_priority)
        return dbus.Array([self._to_dbus_dict(d) for d in items], signature="a{sv}")

    @dbus.service.method(DBUS_INTERFACE, in_signature="", out_signature="aa{sv}")
    def GetMonitors(self):
        ignore_out = self.vdisplay.get_active_output_name() if self.vdisplay is not None else ""
        with self.lock:
            self.monitors = parse_monitors(ignore_output=ignore_out)
            mons = list(self.monitors)
        return dbus.Array([self._to_dbus_dict(m) for m in mons], signature="a{sv}")

    @dbus.service.method(DBUS_INTERFACE, in_signature="", out_signature="b")
    def ScanDevices(self):
        threading.Thread(target=self._run_full_scan, daemon=True).start()
        return dbus.Boolean(True)

    @dbus.service.method(DBUS_INTERFACE, in_signature="sss", out_signature="s")
    def AddManualDevice(self, ip, name, protocol):
        ip = str(ip).strip()
        name = str(name).strip()
        protocol = str(protocol).strip().lower() or "auto"
        if not ip or not _is_valid_lan_ip(ip):
            return dbus.String("")
        dev_id = self._probe_single_ip(ip, custom_name=name, forced_proto=protocol)
        return dbus.String(dev_id)

    @dbus.service.method(DBUS_INTERFACE, in_signature="sbs", out_signature="b")
    def SetConfig(self, monitor, audio_enabled, quality):
        with self.lock:
            if monitor:
                self.selected_monitor = str(monitor)
            self.audio_enabled = bool(audio_enabled)
            if quality:
                self.quality = str(quality)
            self.config_epoch += 1
            self.last_config_ts = time.time()
            self._stats_state.clear()
            cast_ref = (
                self.active_chromecast
                if (self.status == "casting" and not self.active_chromecast_is_webrtc)
                else None
            )
            attempt_id = self.cast_attempt_id
            active_dev = self.devices.get(self.active_device_id)
            target_ip = active_dev.get("address", "") if active_dev else ""
            if cast_ref is not None:
                self.catchup_gen += 1
                my_gen = self.catchup_gen
            else:
                my_gen = 0
        self.stop_all_stream_processes()
        if self.status in ("connecting", "casting") and self.selected_monitor == "extend-ws2":
            self.get_selected_monitor_geometry()
        if self.status in ("connecting", "casting") and self.audio_enabled:
            self.ensure_audio_keepalive()
        if cast_ref is not None:
            def _reload_cc():
                try:
                    local_ip = get_lan_ip(target_ip)
                    tok = self.get_session_token()
                    stream_url = f"http://{local_ip}:{STREAM_PORT}/stream.mp4?k={tok}&t={int(time.time() * 1000)}"
                    mc = cast_ref.media_controller
                    mc.play_media(
                        stream_url,
                        "video/mp4",
                        title="Hezarfen Cast",
                        stream_type="LIVE",
                        autoplay=True,
                    )
                    self._catchup_chromecast_live_edge(cast_ref, attempt_id, my_gen, target_ip)
                except Exception:
                    pass
            threading.Thread(target=_reload_cc, daemon=True).start()
        self._schedule_emit_state()
        return dbus.Boolean(True)

    @dbus.service.method(DBUS_INTERFACE, in_signature="s", out_signature="b")
    def SetPreferredEngine(self, engine_id):
        with self.lock:
            engine_id = str(engine_id).strip().lower() or "auto"
            self.preferred_engine = engine_id
        self._schedule_emit_state()
        return dbus.Boolean(True)

    @dbus.service.method(DBUS_INTERFACE, in_signature="s", out_signature="(bs)")
    def StartCast(self, device_id):
        device_id = str(device_id).strip()
        if self.is_cast_active():
            self._teardown_active_cast(emit=False)
        with self.lock:
            self._ensure_builtin_devices()
            dev = self.devices.get(device_id)
            if not dev:
                return (dbus.Boolean(False), dbus.String("Device not found"))
            chosen_engine = (
                self.preferred_engine
                if (self.preferred_engine and self.preferred_engine != "auto")
                else dev["protocol"]
            )
            self.cast_attempt_id += 1
            attempt_id = self.cast_attempt_id
            self.last_stream_start_ts = 0.0
            self.session_token = secrets.token_urlsafe(16)
            tok = self.session_token
            # Stay in "connecting" (spinning) until the target TV/device approves!
            self.status = "connecting"
            self.active_device_id = dev["id"]
            self.active_device_name = dev["name"]
            self.active_protocol = chosen_engine
            self.last_error = "Waiting for device approval..."
            for d in self.devices.values():
                d["state"] = "connecting" if d["id"] == device_id else "available"

        if self.selected_monitor == "extend-ws2":
            self.get_selected_monitor_geometry()
        self._inhibit_screensaver()
        if self.audio_enabled:
            self.ensure_audio_keepalive()
        self._schedule_emit_devices()

        ok, msg = True, f"Waiting for TV approval..."
        if chosen_engine == "webos":
            ok, msg = self._start_lg_webos_engine(dev)
        elif chosen_engine == "tizen":
            ok, msg = self._start_samsung_tizen_engine(dev)
        elif chosen_engine == "dlna":
            ok, msg = self._start_dlna_cast(dev)
        elif chosen_engine == "chromecast":
            ok, msg = self._start_chromecast(dev)
        elif chosen_engine == "airplay":
            ok, msg = self._start_airplay_engine(dev)
        elif chosen_engine == "miracast":
            ok, msg = self._start_miracast(dev)
        elif chosen_engine == "webreceiver":
            self._confirm_cast_approved(device_id, "", attempt_id)
            ok, msg = True, f"Universal TV Receiver aktif: http://{self.lan_ip}:{STREAM_PORT}/?k={tok}"
        else:
            self._fail_cast_connection(device_id, f"Unsupported engine: {chosen_engine}", attempt_id)
            return (dbus.Boolean(False), dbus.String(f"Unsupported engine: {chosen_engine}"))

        return (dbus.Boolean(ok), dbus.String(msg))

    def _teardown_active_cast(self, emit=True):
        with self.lock:
            self.stop_epoch += 1
            self.cast_attempt_id += 1
            self.last_stop_ts = time.time()
            self.session_token = ""
            prev_dev = self.devices.get(self.active_device_id)
            self.status = "idle"
            self.active_device_id = ""
            self.active_device_name = ""
            self.active_protocol = ""
            self.last_error = ""
            for d in self.devices.values():
                d["state"] = "available"
            cast_obj = self.active_chromecast
            self.active_chromecast = None
            self.active_chromecast_is_webrtc = False
            airplay_sock = self.active_airplay_sock
            self.active_airplay_sock = None
            webos_ws = self.active_webos_ws
            self.active_webos_ws = None
            miracast_sink = self.active_miracast_sink_path
            self.active_miracast_sink_path = ""

        self._uninhibit_screensaver()
        self.stop_all_stream_processes()
        _cleanup_hls_files()

        if miracast_sink:
            def _stop_miracast(sink_p):
                try:
                    s_bus = dbus.SessionBus()
                    s_obj = s_bus.get_object("com.deepin.Cooperation.NetworkDisplay", sink_p)
                    dbus.Interface(s_obj, "com.deepin.Cooperation.NetworkDisplay.Sink").Disconnect()
                except Exception:
                    pass
            threading.Thread(target=_stop_miracast, args=(miracast_sink,), daemon=True).start()

        if prev_dev:
            threading.Thread(target=self._stop_dlna_cast, args=(prev_dev,), daemon=True).start()
            if prev_dev.get("protocol") == "webos" and prev_dev.get("address") and prev_dev.get("address") != "127.0.0.1":
                def _close_lg_tiny(lip):
                    cws = None
                    try:
                        keys = load_json_store(LG_KEYS_FILE)
                        ckey = keys.get(lip, "")
                        if not ckey:
                            return
                        cws = MinimalWebSocket(lip, 3001, "/", use_ssl=True, timeout=2.0)
                        cws.connect()
                        cws.send_json({
                            "id": "reg_stop",
                            "type": "register",
                            "payload": {
                                "forcePairing": False,
                                "pairingType": "PROMPT",
                                "client-key": ckey,
                                "manifest": {"manifestVersion": 1, "appVersion": APP_VERSION, "permissions": ["LAUNCH"]},
                            },
                        })
                        cws.recv_json()
                        cws.send_json({
                            "id": "close_tiny_stop",
                            "type": "request",
                            "uri": "ssap://system.launcher/close",
                            "payload": {"id": "com.webos.app.tinybrowser"},
                        })
                    except Exception:
                        pass
                    finally:
                        if cws is not None:
                            cws.close()
                threading.Thread(target=_close_lg_tiny, args=(prev_dev.get("address"),), daemon=True).start()
        if webos_ws is not None:
            try:
                webos_ws.close()
            except Exception:
                pass
        if airplay_sock is not None:
            try:
                airplay_sock.close()
            except Exception:
                pass
        if cast_obj is not None:
            def _stop_cc():
                try:
                    cast_obj.quit_app()
                except Exception:
                    pass
                try:
                    cast_obj.disconnect(timeout=1.5)
                except Exception:
                    pass
            threading.Thread(target=_stop_cc, daemon=True).start()

        if emit:
            self._schedule_emit_devices()

    @dbus.service.method(DBUS_INTERFACE, in_signature="", out_signature="(bss)")
    def CheckForUpdates(self):
        if self.updater is None:
            return (dbus.Boolean(False), dbus.String(""), dbus.String(""))
        fields = self.updater.check_now(force=True)
        self._schedule_emit_state()
        return (
            dbus.Boolean(bool(fields.get("update_available"))),
            dbus.String(str(fields.get("update_version", ""))),
            dbus.String(str(fields.get("update_url", ""))),
        )

    @dbus.service.method(DBUS_INTERFACE, in_signature="", out_signature="i")
    def DismissUpdateReminder(self):
        if self.updater is None:
            return dbus.Int32(30)
        mins = self.updater.dismiss()
        self._schedule_emit_state()
        return dbus.Int32(int(mins))

    @dbus.service.method(DBUS_INTERFACE, in_signature="b", out_signature="b")
    def SetUpdateRemindersEnabled(self, enabled):
        if self.updater is None:
            return dbus.Boolean(False)
        res = self.updater.set_enabled(bool(enabled))
        self._schedule_emit_state()
        return dbus.Boolean(res)

    @dbus.service.method(DBUS_INTERFACE, in_signature="", out_signature="(bs)")
    def InstallUpdate(self):
        ok, msg = self._start_install_update_async()
        self._schedule_emit_state()
        return (dbus.Boolean(bool(ok)), dbus.String(str(msg)))

    @dbus.service.method(DBUS_INTERFACE, in_signature="b", out_signature="b")
    def SetAutoUpdateEnabled(self, enabled):
        if self.updater is None:
            return dbus.Boolean(False)
        res = self.updater.set_auto_update(bool(enabled))
        self._schedule_emit_state()
        return dbus.Boolean(res)

    @dbus.service.method(DBUS_INTERFACE, in_signature="", out_signature="b")
    def StopCast(self):
        _log(f"StopCast called (was status={self.status}, device={self.active_device_id})")
        self._teardown_active_cast(emit=True)
        return dbus.Boolean(True)

    # -------------------- D-Bus Signals --------------------

    @dbus.service.signal(DBUS_INTERFACE, signature="a{sv}")
    def StateChanged(self, state):
        pass

    @dbus.service.signal(DBUS_INTERFACE, signature="")
    def DevicesChanged(self):
        pass


def main():
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    dbus.mainloop.glib.threads_init()
    bus = dbus.SessionBus()
    try:
        bus_name = dbus.service.BusName(
            DBUS_SERVICE_NAME,
            bus,
            allow_replacement=False,
            replace_existing=False,
            do_not_queue=True,
        )
    except dbus.exceptions.NameExistsException:
        sys.exit(0)
    daemon = HezarfenCastDaemon(bus_name)

    loop = GLib.MainLoop()

    def _on_shutdown():
        try:
            daemon.StopCast()
        except Exception:
            pass
        try:
            daemon.http_server.shutdown()
        except Exception:
            pass
        loop.quit()
        return False

    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, _on_shutdown)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, _on_shutdown)
    loop.run()


if __name__ == "__main__":
    main()
