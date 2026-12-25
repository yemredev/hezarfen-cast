#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Hezarfen Cast - GStreamer WebRTC GPU H.264 + Opus Sender Engine.

Streams X11 displays or application windows over real-time UDP/SRTP (WebRTC)
with hardware-accelerated H.264 encoding (AMD/Intel VA-API via vah264enc,
NVIDIA NVENC via nvh264enc, or ultrafast x264enc fallback) and synchronized
Opus 48 kHz stereo audio.
"""

import os
import re
import socket
import sys
import time
import uuid
import subprocess
import threading

GST_WEBRTC_AVAILABLE = False
GST_ENCODER_NAME = ""

try:
    import gi
    gi.require_version("Gst", "1.0")
    gi.require_version("GstWebRTC", "1.0")
    gi.require_version("GstSdp", "1.0")
    from gi.repository import Gst, GstWebRTC, GstSdp, GLib
    Gst.init(None)

    _has_webrtc = (
        Gst.ElementFactory.find("webrtcbin") is not None
        and Gst.ElementFactory.find("nicesrc") is not None
        and Gst.ElementFactory.find("nicesink") is not None
    )
    def _probe_gst_encoder(cand):
        if Gst.ElementFactory.find(cand) is None:
            return False
        if cand == "x264enc":
            return True
        pipe = None
        try:
            pipe = Gst.parse_launch(
                # AMD VCN rejects frames below 128x128, so a tiny probe would wrongly force CPU encoding
                f"videotestsrc num-buffers=1 ! video/x-raw,width=640,height=480,format=NV12 ! {cand} ! fakesink"
            )
            bus = pipe.get_bus()
            pipe.set_state(Gst.State.PLAYING)
            msg = bus.timed_pop_filtered(
                int(1.5 * Gst.SECOND),
                Gst.MessageType.ERROR | Gst.MessageType.EOS,
            )
            return msg is not None and msg.type != Gst.MessageType.ERROR
        except Exception:
            return False
        finally:
            if pipe is not None:
                try:
                    pipe.set_state(Gst.State.NULL)
                except Exception:
                    pass

    for _cand in ("vah264enc", "nvh264enc", "x264enc"):
        if _probe_gst_encoder(_cand):
            GST_ENCODER_NAME = _cand
            break

    GST_WEBRTC_AVAILABLE = bool(_has_webrtc and GST_ENCODER_NAME)
except Exception as exc:
    print(f"[hezarfen-webrtc] GStreamer WebRTC unavailable: {exc}", file=sys.stderr, flush=True)


def _log(msg):
    print(f"[hezarfen-webrtc] {msg}", file=sys.stderr, flush=True)


def detect_gpu_label():
    """Return a clean human-readable GPU/encoder name dynamically for any Linux machine."""
    gpu_name = ""
    try:
        out = subprocess.check_output(["lspci"], text=True, timeout=1.5, stderr=subprocess.DEVNULL)
        for line in out.splitlines():
            low = line.lower()
            if "vga compatible controller" in low or "display controller" in low or "3d controller" in low:
                # Extract clean model after ': '
                desc = line.split(":", 2)[-1].strip()
                desc = re.sub(r"\s*\(rev [^)]+\)\s*$", "", desc)
                brackets = [b.strip() for b in re.findall(r"\[([^\]]+)\]", desc) if b.strip().upper() not in ("AMD/ATI", "INTEL")]
                model = brackets[-1] if brackets else ""
                if "amd" in low or "ati" in low:
                    gpu_name = f"AMD {model}" if model else "AMD VA-API GPU"
                elif "intel" in low:
                    gpu_name = f"Intel {model}" if model else "Intel VA-API GPU"
                elif "nvidia" in low:
                    gpu_name = f"NVIDIA {model}" if model else "NVIDIA GPU"
                else:
                    gpu_name = model or desc[:36]
                break
    except Exception:
        pass

    if GST_WEBRTC_AVAILABLE:
        if GST_ENCODER_NAME == "vah264enc":
            prefix = gpu_name or "VA-API GPU"
            return f"{prefix} • WebRTC GPU H.264"
        if GST_ENCODER_NAME == "nvh264enc":
            prefix = gpu_name or "NVIDIA NVENC"
            return f"{prefix} • WebRTC GPU H.264"
        return "CPU x264 • WebRTC H.264"
    if os.path.exists("/dev/dri/renderD128"):
        return f"{gpu_name or 'VA-API GPU'} (H.264)"
    return "x264 (CPU)"


def _get_allowed_host_ips(allow_loopback=False):
    """Return active non-container IPv4 addresses so TVs don't waste ICE checks on Docker/VPN bridges."""
    allowed = set()
    if allow_loopback:
        allowed.add("127.0.0.1")
    try:
        out = subprocess.check_output(["ip", "-4", "-o", "addr", "show", "up"], text=True, timeout=1.5)
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            ifname = parts[1]
            if ifname == "lo" or ifname.startswith(("docker", "br-", "veth", "virbr", "tun", "tap", "wg", "tailscale", "podman")):
                continue
            for idx, tok in enumerate(parts):
                if tok == "inet" and idx + 1 < len(parts):
                    ip = parts[idx + 1].split("/")[0]
                    if not ip.startswith(("127.", "169.254.")):
                        allowed.add(ip)
    except Exception:
        pass
    return allowed


def filter_sdp_candidates(sdp_text, client_ip=""):
    """Strip Docker bridge and link-local IPv6 candidates so LAN TVs connect in <50ms."""
    allow_lo = client_ip in ("127.0.0.1", "::1", "localhost")
    allowed_ips = _get_allowed_host_ips(allow_loopback=allow_lo)
    if not allowed_ips:
        return sdp_text

    out_lines = []
    kept_any = False
    for line in sdp_text.splitlines():
        if line.startswith("a=candidate:"):
            parts = line.split()
            cand_ip = parts[4] if len(parts) >= 6 else ""
            cand_proto = parts[2].upper() if len(parts) >= 3 else ""
            if cand_ip in allowed_ips and cand_proto == "UDP":
                out_lines.append(line)
                kept_any = True
        else:
            out_lines.append(line)

    if not kept_any:
        return sdp_text
    return "\r\n".join(out_lines) + "\r\n"


def _get_x11_root_size():
    try:
        env = os.environ.copy()
        env.setdefault("DISPLAY", ":0")
        out = subprocess.check_output(["xrandr", "--current"], text=True, timeout=1.5, env=env, stderr=subprocess.DEVNULL)
        m = re.search(r"current\s+(\d+)\s+x\s+(\d+)", out)
        if m:
            return int(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return 0, 0


def _resolve_window_crop(win_id):
    """Resolve visible X11 window bounds via xwininfo to avoid fatal BadMatch on ARGB/unmapped xid."""
    try:
        env = os.environ.copy()
        env.setdefault("DISPLAY", ":0")
        info = subprocess.check_output(["xwininfo", "-id", str(win_id)], text=True, timeout=1.5, env=env, stderr=subprocess.DEVNULL)
        if "Map State: IsViewable" not in info:
            return None
        mx = re.search(r"Absolute upper-left X:\s*(-?\d+)", info)
        my = re.search(r"Absolute upper-left Y:\s*(-?\d+)", info)
        mw = re.search(r"Width:\s*(\d+)", info)
        mh = re.search(r"Height:\s*(\d+)", info)
        if not (mx and my and mw and mh):
            return None
        return int(mx.group(1)), int(my.group(1)), int(mw.group(1)), int(mh.group(1))
    except Exception:
        return None


def _enlarge_udp_send_buffers(size=2 * 1024 * 1024):
    """Keep keyframe bursts from overflowing the default ~208 KB socket buffer, which silently drops RTP packets."""
    # shortcut: libnice exposes no send-buffer option, so this covers every IPv4/IPv6 UDP socket of the daemon
    # and the kernel caps it at net.core.wmem_max; upgrade when GStreamer gains such a property.
    for fd in os.listdir("/proc/self/fd"):
        try:
            sock = socket.socket(fileno=int(fd))
        except OSError:
            continue  # not a socket
        try:
            if sock.type == socket.SOCK_DGRAM and sock.family in (socket.AF_INET, socket.AF_INET6):
                if sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF) < size:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, size)
        except OSError:
            pass
        finally:
            sock.detach()  # the fd belongs to its original owner, never close it here


def _quality_params(quality):
    q = (quality or "1080p60").lower()
    if "720" in q:
        fps = 60 if "60" in q else 30
        bitrate = 3500 if fps == 60 else 2500
        cpb = 1000 if fps == 60 else 800
        return 1280, 720, fps, bitrate, cpb
    fps = 60 if "60" in q else 30
    bitrate = 5000 if fps == 60 else 4000
    cpb = 1500 if fps == 60 else 1200
    return 1920, 1080, fps, bitrate, cpb


class WebRTCSession:
    def __init__(self, sid, client_ip, manager):
        self.sid = sid
        self.client_ip = client_ip
        self.manager = manager
        self.created_ts = time.time()
        self.answered = False
        self.counted = False
        self._disc_gen = 0
        self.closed = False
        self.pipeline = None
        self.webrtc = None
        self.offer_event = threading.Event()
        self.offer_sdp = ""
        self.offer_error = ""
        self._offer_started = False
        self._offer_done = False

    def build_pipeline_str(self, mon, quality, audio_enabled, audio_src):
        tw, th, fps, bitrate, cpb = _quality_params(quality)
        w = int(mon.get("width", 1920))
        h = int(mon.get("height", 1080))
        x = int(mon.get("x", 0))
        y = int(mon.get("y", 0))
        win_id = str(mon.get("window_id", "") or "").strip()

        if win_id:
            crop = _resolve_window_crop(win_id)
            if crop is not None:
                x, y, w, h = crop
            else:
                raise RuntimeError("Selected window is not viewable")

        # Clamp strictly within X11 root bounds so XShmGetImage never throws fatal BadMatch
        rw, rh = _get_x11_root_size()
        sx = max(0, x)
        sy = max(0, y)
        ex = x + max(64, w) - 1
        ey = y + max(64, h) - 1
        if rw > 0 and rh > 0:
            sx = max(0, min(sx, max(0, rw - 64)))
            sy = max(0, min(sy, max(0, rh - 64)))
            ex = max(sx + 63, min(ex, rw - 1))
            ey = max(sy + 63, min(ey, rh - 1))
        cap_w = max(64, ex - sx + 1)
        cap_h = max(64, ey - sy + 1)
        src = f"ximagesrc use-damage=false show-pointer=true startx={sx} starty={sy} endx={ex} endy={ey}"

        key_int = fps * 3
        if GST_ENCODER_NAME == "vah264enc":
            enc = (
                f"vah264enc name=venc bitrate={bitrate} cpb-size={cpb} key-int-max={key_int} "
                "ref-frames=1 b-frames=0 target-usage=7 ! "
                "video/x-h264,profile=constrained-baseline,stream-format=byte-stream"
            )
        elif GST_ENCODER_NAME == "nvh264enc":
            enc = (
                f"nvh264enc name=venc bitrate={bitrate} gop-size={key_int} rc-mode=cbr preset=low-latency-hq zerolatency=true ! "
                "video/x-h264,profile=constrained-baseline,stream-format=byte-stream"
            )
        else:
            enc = (
                f"x264enc name=venc bitrate={bitrate} vbv-buf-capacity={cpb * 1000 // bitrate} key-int-max={key_int} ref=1 bframes=0 "
                "speed-preset=ultrafast tune=zerolatency ! "
                "video/x-h264,profile=constrained-baseline,stream-format=byte-stream"
            )

        scale_stage = "" if (cap_w == tw and cap_h == th) else "videoscale n-threads=4 add-borders=true ! "
        video_branch = (
            f"{src} ! "
            f"video/x-raw,framerate={fps}/1 ! "
            f"{scale_stage}videoconvert n-threads=4 ! "
            f"video/x-raw,width={tw},height={th},pixel-aspect-ratio=1/1,format=NV12 ! "
            "queue leaky=downstream max-size-buffers=2 ! "
            f"{enc} ! "
            "h264parse config-interval=-1 ! "
            "rtph264pay mtu=1200 config-interval=-1 aggregate-mode=zero-latency pt=96 ! "
            "application/x-rtp,media=video,encoding-name=H264,payload=96 ! wb."
        )

        audio_branch = ""
        if audio_enabled and audio_src:
            safe_dev = audio_src.replace('"', "")
            audio_branch = (
                " audiomixer name=amix latency=20000000 ! "
                "audio/x-raw,rate=48000,channels=2 ! "
                "queue leaky=downstream max-size-time=60000000 ! "
                "opusenc bitrate=128000 audio-type=restricted-lowdelay frame-size=20 ! "
                "rtpopuspay pt=111 ! "
                "application/x-rtp,media=audio,encoding-name=OPUS,payload=111 ! wb. "
                f'pulsesrc device="{safe_dev}" buffer-time=20000 latency-time=10000 ! '
                "audioconvert ! audioresample ! audio/x-raw,rate=48000,channels=2 ! "
                "queue leaky=downstream max-size-time=60000000 ! amix. "
                "audiotestsrc is-live=true wave=silence ! audio/x-raw,rate=48000,channels=2 ! amix."
            )

        return f"webrtcbin name=wb bundle-policy=balanced latency=60 {video_branch}{audio_branch}"

    def start_on_glib(self, mon, quality, audio_enabled, audio_src):
        if self.closed:
            return False
        try:
            pipe_str = self.build_pipeline_str(mon, quality, audio_enabled, audio_src)
            self.pipeline = Gst.parse_launch(pipe_str)
            self.webrtc = self.pipeline.get_by_name("wb")
            if self.webrtc is None:
                raise RuntimeError("webrtcbin element not found")

            for idx in range(2 if audio_enabled else 1):
                trans = self.webrtc.emit("get-transceiver", idx)
                if trans is not None:
                    trans.set_property("direction", GstWebRTC.WebRTCRTPTransceiverDirection.SENDONLY)
                    if idx == 0:
                        trans.set_property("do-nack", True)

            self.webrtc.connect("on-negotiation-needed", self._on_negotiation_needed)
            self.webrtc.connect("notify::ice-gathering-state", self._on_ice_gathering_state)
            self.webrtc.connect("notify::ice-connection-state", self._on_ice_connection_state)
            self.webrtc.connect("notify::connection-state", self._on_connection_state)

            bus = self.pipeline.get_bus()
            bus.add_signal_watch()
            bus.connect("message", self._on_bus_message)

            ret = self.pipeline.set_state(Gst.State.PLAYING)
            if ret == Gst.StateChangeReturn.FAILURE:
                raise RuntimeError("GStreamer pipeline failed to start")

            GLib.timeout_add(1800, self._finish_offer_if_ready)
            GLib.timeout_add(15000, self._check_unanswered)
        except Exception as exc:
            self.offer_error = str(exc)
            _log(f"start error ({self.sid}): {exc}")
            self.offer_event.set()
            self.close_on_glib()
        return False

    def _on_negotiation_needed(self, elem):
        if self.closed or self._offer_started:
            return
        self._offer_started = True
        p = Gst.Promise.new_with_change_func(self._on_offer_created, elem)
        elem.emit("create-offer", None, p)

    def _on_offer_created(self, promise, elem):
        if self.closed:
            return
        try:
            reply = promise.get_reply()
            offer = reply.get_value("offer") if reply else None
            if offer is None:
                self.offer_error = "create-offer returned empty offer"
                self.offer_event.set()
                return
            elem.emit("set-local-description", offer, Gst.Promise.new())
        except Exception as exc:
            self.offer_error = str(exc)
            self.offer_event.set()

    def _on_ice_gathering_state(self, elem, _pspec):
        if self.closed or self._offer_done:
            return
        if elem.get_property("ice-gathering-state") == GstWebRTC.WebRTCICEGatheringState.COMPLETE:
            self._complete_offer()

    def _finish_offer_if_ready(self):
        if not self.closed and not self._offer_done and self.webrtc is not None:
            ld = self.webrtc.get_property("local-description")
            if ld is not None and ld.sdp is not None:
                self._complete_offer()
        return False

    def _complete_offer(self):
        if self._offer_done or self.closed or self.webrtc is None:
            return
        ld = self.webrtc.get_property("local-description")
        if ld is None or ld.sdp is None:
            return
        self._offer_done = True
        _enlarge_udp_send_buffers()
        self.offer_sdp = filter_sdp_candidates(ld.sdp.as_text(), client_ip=self.client_ip)
        self.offer_event.set()

    def apply_answer_on_glib(self, answer_sdp, done_evt, result_box):
        if self.closed or self.webrtc is None:
            result_box["error"] = "session closed"
            done_evt.set()
            return False
        try:
            res, msg = GstSdp.SDPMessage.new_from_text(answer_sdp)
            if res != GstSdp.SDPResult.OK:
                raise RuntimeError(f"Invalid answer SDP ({res})")
            ans = GstWebRTC.WebRTCSessionDescription.new(GstWebRTC.WebRTCSDPType.ANSWER, msg)
            self.webrtc.emit("set-remote-description", ans, Gst.Promise.new())
            self.answered = True
            GLib.timeout_add(350, self._request_keyframe)
        except Exception as exc:
            result_box["error"] = str(exc)
            _log(f"answer error ({self.sid}): {exc}")
        done_evt.set()
        return False

    def _request_keyframe(self):
        if self.closed or self.webrtc is None:
            return False
        try:
            ev = Gst.Event.new_custom(
                Gst.EventType.CUSTOM_UPSTREAM,
                Gst.Structure.new_empty("GstForceKeyUnit"),
            )
            self.webrtc.send_event(ev)
        except Exception:
            pass
        return False

    def _check_unanswered(self):
        if not self.closed and not self.answered:
            _log(f"closing unanswered session {self.sid}")
            self.manager.close_session(self.sid)
        return False

    def _on_ice_connection_state(self, elem, _pspec):
        if self.closed:
            return
        st = elem.get_property("ice-connection-state")
        if st in (
            GstWebRTC.WebRTCICEConnectionState.CONNECTED,
            GstWebRTC.WebRTCICEConnectionState.COMPLETED,
        ):
            self._disc_gen += 1
            _log(f"ICE connected ({self.sid}, client={self.client_ip})")
            self._request_keyframe()
        elif st == GstWebRTC.WebRTCICEConnectionState.DISCONNECTED:
            self._disc_gen += 1
            my_gen = self._disc_gen
            def _close_if_still_disc():
                if not self.closed and self.webrtc is not None and self._disc_gen == my_gen:
                    cur = self.webrtc.get_property("ice-connection-state")
                    if cur in (
                        GstWebRTC.WebRTCICEConnectionState.DISCONNECTED,
                        GstWebRTC.WebRTCICEConnectionState.FAILED,
                        GstWebRTC.WebRTCICEConnectionState.CLOSED,
                    ):
                        _log(f"ICE stayed disconnected -> closing {self.sid}")
                        self.manager.close_session(self.sid)
                return False
            GLib.timeout_add(12000, _close_if_still_disc)
        elif st in (
            GstWebRTC.WebRTCICEConnectionState.FAILED,
            GstWebRTC.WebRTCICEConnectionState.CLOSED,
        ):
            _log(f"ICE state {st.value_nick} -> closing {self.sid}")
            self.manager.close_session(self.sid)

    def _on_connection_state(self, elem, _pspec):
        if self.closed:
            return
        st = elem.get_property("connection-state")
        if st in (
            GstWebRTC.WebRTCPeerConnectionState.FAILED,
            GstWebRTC.WebRTCPeerConnectionState.CLOSED,
        ):
            _log(f"PeerConnection {st.value_nick} -> closing {self.sid}")
            self.manager.close_session(self.sid)

    def _on_bus_message(self, _bus, msg):
        if self.closed:
            return
        if msg.type == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            _log(f"pipeline error ({self.sid}): {err} | {dbg}")
            if not self._offer_done:
                self.offer_error = str(err)
                self.offer_event.set()
            self.manager.close_session(self.sid)
        elif msg.type == Gst.MessageType.EOS:
            self.manager.close_session(self.sid)

    def close_on_glib(self):
        if self.closed:
            return False
        self.closed = True
        self.offer_event.set()
        pipe = self.pipeline
        self.pipeline = None
        self.webrtc = None
        if pipe is not None:
            try:
                bus = pipe.get_bus()
                if bus is not None:
                    bus.remove_signal_watch()
            except Exception:
                pass
            try:
                pipe.set_state(Gst.State.NULL)
            except Exception:
                pass
        return False


class WebRTCManager:
    """Manages active GStreamer WebRTC sender sessions safely on the daemon's GLib.MainLoop."""

    MAX_SESSIONS = 3

    def __init__(self, on_client_change=None):
        self.lock = threading.RLock()
        self.sessions = {}
        self.on_client_change = on_client_change

    @property
    def available(self):
        return GST_WEBRTC_AVAILABLE

    @property
    def encoder_name(self):
        return GST_ENCODER_NAME

    def active_count(self):
        with self.lock:
            return sum(1 for s in self.sessions.values() if not s.closed)

    def create_session(self, client_ip, mon, quality, audio_enabled, audio_src, timeout=4.0):
        if not GST_WEBRTC_AVAILABLE:
            return None, "", "GStreamer WebRTC unavailable"

        to_close = []
        with self.lock:
            for sid, sess in list(self.sessions.items()):
                if sess.client_ip == client_ip or sess.closed:
                    to_close.append(sid)
            if len(self.sessions) - len(to_close) >= self.MAX_SESSIONS:
                oldest = sorted(
                    (s for s in self.sessions.values() if s.sid not in to_close),
                    key=lambda s: s.created_ts,
                )
                if oldest:
                    to_close.append(oldest[0].sid)
        for sid in to_close:
            self.close_session(sid)

        sid = uuid.uuid4().hex[:12]
        sess = WebRTCSession(sid, client_ip, self)
        with self.lock:
            self.sessions[sid] = sess

        GLib.idle_add(sess.start_on_glib, mon, quality, audio_enabled, audio_src)
        if not sess.offer_event.wait(timeout=timeout):
            self.close_session(sid)
            return None, "", "WebRTC offer timeout"
        if sess.offer_error or not sess.offer_sdp:
            err = sess.offer_error or "Empty SDP offer"
            self.close_session(sid)
            return None, "", err

        if self.on_client_change:
            sess.counted = True
            try:
                self.on_client_change(client_ip, True)
            except Exception:
                pass
        return sid, sess.offer_sdp, ""

    def set_answer(self, sid, answer_sdp, timeout=3.0):
        with self.lock:
            sess = self.sessions.get(sid)
        if sess is None or sess.closed:
            return False, "Session not found"
        done = threading.Event()
        result = {"error": ""}
        GLib.idle_add(sess.apply_answer_on_glib, answer_sdp, done, result)
        if not done.wait(timeout=timeout):
            return False, "Timeout applying answer"
        if result["error"]:
            return False, result["error"]
        return True, ""

    def close_session(self, sid):
        with self.lock:
            sess = self.sessions.pop(sid, None)
        if sess is None:
            return
        GLib.idle_add(sess.close_on_glib)
        if sess.counted and self.on_client_change:
            sess.counted = False
            try:
                self.on_client_change(sess.client_ip, False)
            except Exception:
                pass

    def stop_all(self):
        with self.lock:
            sids = list(self.sessions.keys())
        for sid in sids:
            self.close_session(sid)
