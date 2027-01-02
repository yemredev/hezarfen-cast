#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Hybrid Virtual 2nd Display Manager for Hezarfen Cast (X11).

Tier 1: Try to activate a real XRandR virtual/disconnected output (VKMS / VIRTUAL /
        free DisplayPort/HDMI) and verify via `xrandr --listmonitors` so the user
        gets a true edge-extended 2nd monitor (mouse + window drag across screens).
Tier 2: If the GPU/KMS driver rejects disconnected outputs, fall back cleanly to a
        visible, keep-below virtual 2nd screen canvas on the current workspace
        (`IsViewable` guaranteed for GStreamer `ximagesrc` and FFmpeg `x11grab`).
"""

import inspect
import json
import os
import re
import subprocess
import tempfile
import threading
import time

MODE_PREFIX = "hezarfen_"

# Standard CVT 60 Hz modelines as offline/no-cvt fallback
FALLBACK_MODELINES = {
    (1920, 1080, 60): "173.00 1920 2048 2248 2572 1080 1083 1088 1120 -hsync +vsync",
    (1280, 720, 60): "74.50 1280 1344 1472 1664 720 723 728 748 -hsync +vsync",
}


def get_vdisplay_state_file():
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if runtime_dir and os.path.isdir(runtime_dir):
        return os.path.join(runtime_dir, "hezarfen-cast-vdisplay.json")
    return os.path.join(tempfile.gettempdir(), f"hezarfen-cast-vdisplay-{os.getuid()}.json")


def _save_state_atomic(path, data):
    tmp_path = None
    try:
        parent = os.path.dirname(path)
        os.makedirs(parent, mode=0o700, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=".tmp-vd-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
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


def parse_xrandr_state(xr_text):
    """Parse `xrandr --query` output into active monitors and candidate virtual outputs."""
    max_w, max_h = 16384, 16384
    cur_w, cur_h = 1920, 1080
    m_scr = re.search(
        r"current\s+(\d+)\s*x\s*(\d+).*?maximum\s+(\d+)\s*x\s*(\d+)",
        xr_text or "",
    )
    if m_scr:
        cur_w, cur_h = int(m_scr.group(1)), int(m_scr.group(2))
        max_w, max_h = int(m_scr.group(3)), int(m_scr.group(4))

    active = []
    virt_connected_idle = []
    virt_disconnected = []
    other_disconnected = []

    for line in (xr_text or "").splitlines():
        m_act = re.match(
            r"^(\S+)\s+connected\s+(primary\s+)?(\d+)x(\d+)\+(-?\d+)\+(-?\d+)",
            line,
        )
        if m_act:
            out, prim, w, h, x, y = m_act.groups()
            active.append({
                "name": out,
                "primary": bool(prim),
                "w": int(w),
                "h": int(h),
                "x": int(x),
                "y": int(y),
            })
            continue

        m_conn_idle = re.match(r"^(\S+)\s+connected\b", line)
        if m_conn_idle:
            out = m_conn_idle.group(1)
            if out.lower().startswith("virtual"):
                virt_connected_idle.append(out)
            continue

        m_disc = re.match(r"^(\S+)\s+disconnected\b", line)
        if m_disc:
            out = m_disc.group(1)
            low = out.lower()
            if low.startswith("virtual"):
                virt_disconnected.append(out)
            elif any(low.startswith(p) for p in ("displayport", "dp", "hdmi", "dvi", "vga")):
                other_disconnected.append(out)

    # Prefer highest-numbered ports first to avoid colliding with primary physical ports
    other_disconnected.reverse()
    candidates = virt_connected_idle + virt_disconnected + other_disconnected

    def next_pos(width, height):
        if not active:
            return 0, 0
        max_right_x = max(m["x"] + m["w"] for m in active)
        prim_y = next((m["y"] for m in active if m["primary"]), active[0]["y"])
        if max_right_x + int(width) <= max_w:
            return max(0, max_right_x), max(0, prim_y)
        max_bottom_y = max(m["y"] + m["h"] for m in active)
        if max_bottom_y + int(height) <= max_h:
            return 0, max(0, max_bottom_y)
        return 0, 0

    return {
        "current_w": cur_w,
        "current_h": cur_h,
        "max_w": max_w,
        "max_h": max_h,
        "active": active,
        "candidates": candidates,
        "next_pos": next_pos,
    }


def parse_active_monitor_rect(listmonitors_text, output_name):
    """Return (x, y, w, h) if `output_name` is active in `xrandr --listmonitors`."""
    if not output_name:
        return None
    for line in (listmonitors_text or "").splitlines():
        m = re.match(
            r"^\d+:\s+\S+\s+(\d+)/\d+x(\d+)/\d+\+(-?\d+)\+(-?\d+)\s+(\S+)",
            line.strip(),
        )
        if m and m.group(5) == output_name:
            w, h, x, y, _ = m.groups()
            return int(x), int(y), int(w), int(h)
    return None


def _build_cvt_modeline(width, height, fps, env):
    try:
        out = subprocess.check_output(
            ["cvt", str(int(width)), str(int(height)), str(int(fps))],
            text=True,
            timeout=2.0,
            env=env,
            stderr=subprocess.DEVNULL,
        )
        m = re.search(r'Modeline\s+"[^"]+"\s+(.+)', out)
        if m:
            return m.group(1).strip().split()
    except Exception:
        pass
    fb = FALLBACK_MODELINES.get((int(width), int(height), int(fps)))
    if fb:
        return fb.split()
    fb60 = FALLBACK_MODELINES.get((int(width), int(height), 60))
    return fb60.split() if fb60 else None


def _window_region(win_id, env):
    """Visible window's (x, y, width, height) clipped to the screen, or None if it is not visible."""
    if not win_id:
        return None
    try:
        info, screen = (
            subprocess.check_output(
                ["xwininfo"] + target,
                text=True,
                timeout=1.5,
                env=env,
                stderr=subprocess.DEVNULL,
            )
            for target in (["-id", str(win_id)], ["-root"])
        )
        if "Map State: IsViewable" not in info:
            return None
        x, y, w, h = (
            int(re.search(rf"{key}:\s*(-?\d+)", info).group(1))
            for key in ("Absolute upper-left X", "Absolute upper-left Y", "Width", "Height")
        )
        sw, sh = (int(re.search(rf"{key}:\s*(\d+)", screen).group(1)) for key in ("Width", "Height"))
        left, top = max(0, x), max(0, y)
        w, h = (min(x + w, sw) - left) & ~1, (min(y + h, sh) - top) & ~1
        return (left, top, w, h) if w >= 64 and h >= 64 else None
    except Exception:
        return None


def drop_position(area, start, now, pointer, grab):
    """Where to put a window dropped on the virtual monitor, or None if it was not dragged there.

    area, start and now are (x, y, w, h); start and now are the window's frame before and after.
    """
    ax, ay, aw, ah = area
    px, py = pointer
    if not (ax <= px < ax + aw and ay <= py < ay + ah) or start[:2] == now[:2]:
        return None
    if start[2:] != now[2:] and start[0] >= ax:
        return None  # resized in place; a maximized window dragged over also changes size
    x = px - min(max(grab[0], 0), now[2] - 1)
    y = py - min(max(grab[1], 0), now[3] - 1)
    return max(ax, min(x, ax + aw - now[2])), max(ay, min(y, ay + ah - now[3]))


class VirtualDisplayManager:
    """Manages hybrid XRandR virtual monitor + visible fallback canvas 2nd screen."""

    def __init__(self, state_file=None):
        self.lock = threading.RLock()
        self.state_file = state_file or get_vdisplay_state_file()
        self.backend = ""       # "" | "xrandr" | "canvas"
        self.output = ""
        self.mode_name = ""
        self.geometry = None
        self.canvas_proc = None
        self.canvas_wid = ""
        self.info_message = ""

    def _x11_env(self, env=None):
        e = (env or os.environ).copy()
        e.setdefault("DISPLAY", ":0")
        e.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        return e

    def get_active_output_name(self):
        with self.lock:
            return self.output if self.backend == "xrandr" else ""

    def get_status(self):
        with self.lock:
            return {
                "backend": self.backend,
                "output": self.output,
                "info": self.info_message,
            }

    def _cleanup_xrandr_output(self, output, mode_name, env):
        if output:
            try:
                subprocess.run(
                    ["xrandr", "--output", output, "--off"],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                )
            except Exception:
                pass
        if output and mode_name and mode_name.startswith(MODE_PREFIX):
            try:
                subprocess.run(
                    ["xrandr", "--delmode", output, mode_name],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                )
            except Exception:
                pass
        if mode_name and mode_name.startswith(MODE_PREFIX):
            try:
                subprocess.run(
                    ["xrandr", "--rmmode", mode_name],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                )
            except Exception:
                pass

    def _remove_state_file(self):
        try:
            if os.path.exists(self.state_file):
                os.unlink(self.state_file)
        except Exception:
            pass

    def cleanup_stale(self, env=None):
        """Clean up any leftover virtual XRandR output from a crashed daemon."""
        e = self._x11_env(env)
        try:
            if not os.path.exists(self.state_file):
                return False
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            out = str(data.get("output", "")).strip()
            mode = str(data.get("mode_name", "")).strip()
            if out or (mode and mode.startswith(MODE_PREFIX)):
                self._cleanup_xrandr_output(out, mode, e)
            self._remove_state_file()
            return True
        except Exception:
            self._remove_state_file()
            return False

    def _try_activate_xrandr(self, width, height, fps, env):
        try:
            xr_out = subprocess.check_output(
                ["xrandr", "--query"],
                text=True,
                timeout=2.5,
                env=env,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            return None

        parsed = parse_xrandr_state(xr_out)
        candidates = parsed["candidates"][:3]
        if not candidates:
            return None

        modeline_tokens = _build_cvt_modeline(width, height, fps, env)
        if not modeline_tokens:
            return None

        mode_name = f"{MODE_PREFIX}{int(width)}x{int(height)}_{int(fps)}"
        px, py = parsed["next_pos"](width, height)

        for out in candidates:
            # Clean any leftover mode with the same name first
            self._cleanup_xrandr_output(out, mode_name, env)
            try:
                r1 = subprocess.run(
                    ["xrandr", "--newmode", mode_name] + modeline_tokens,
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                )
                r2 = subprocess.run(
                    ["xrandr", "--addmode", out, mode_name],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                )
                r3 = subprocess.run(
                    ["xrandr", "--output", out, "--mode", mode_name, "--pos", f"{px}x{py}"],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.5,
                )
                if r1.returncode != 0 or r2.returncode != 0 or r3.returncode != 0:
                    self._cleanup_xrandr_output(out, mode_name, env)
                    continue

                time.sleep(0.25)
                lm_out = subprocess.check_output(
                    ["xrandr", "--listmonitors"],
                    text=True,
                    timeout=2.0,
                    env=env,
                    stderr=subprocess.DEVNULL,
                )
                rect = parse_active_monitor_rect(lm_out, out)
                if rect is None:
                    self._cleanup_xrandr_output(out, mode_name, env)
                    continue

                rx, ry, rw, rh = rect
                rw_even = rw - (rw % 2)
                rh_even = rh - (rh % 2)
                _save_state_atomic(self.state_file, {"output": out, "mode_name": mode_name})
                return {
                    "backend": "xrandr",
                    "output": out,
                    "mode_name": mode_name,
                    "width": rw_even,
                    "height": rh_even,
                    "x": rx,
                    "y": ry,
                    "window_id": "",
                    "info": f"XRandR 2nd Screen ({out} {rw_even}×{rh_even})",
                }
            except Exception:
                self._cleanup_xrandr_output(out, mode_name, env)
        return None

    def _spawn_canvas(self, cw, ch, wallpaper_path, env, pos=None):
        """Show the wallpaper in a window, or as the desktop of the virtual monitor at pos."""
        helper_code = f"""
import gi, os, sys, dbus, subprocess
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GdkPixbuf, GLib

wp = {repr(wallpaper_path or "")}
cw, ch = {cw}, {ch}
win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
win.set_title("HezarfenExtendedScreen")
win.set_default_size(cw, ch)
pos = {pos!r}
win.set_decorated(pos is None)
if pos:
    win.set_type_hint(Gdk.WindowTypeHint.DESKTOP)
    win.set_accept_focus(False)
    win.move(*pos)
win.set_keep_below(True)
win.set_skip_pager_hint(True)

def on_destroy(*_args):
    try:
        bus = dbus.SessionBus()
        obj = bus.get_object("org.hezarfen.Cast1", "/org/hezarfen/Cast1")
        dbus.Interface(obj, "org.hezarfen.Cast1").StopCast()
    except Exception:
        pass
    Gtk.main_quit()

win.connect("destroy", on_destroy)

overlay = Gtk.Overlay()
bg_added = False
if wp and os.path.exists(wp):
    try:
        _fmt, iw, ih = GdkPixbuf.Pixbuf.get_file_info(wp)
        k = max(cw / iw, ch / ih)
        sw, sh = max(cw, round(iw * k)), max(ch, round(ih * k))
        pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(wp, sw, sh, False)
        pix = pix.new_subpixbuf((sw - cw) // 2, (sh - ch) // 2, cw, ch)
        img = Gtk.Image.new_from_pixbuf(pix)
        overlay.add(img)
        bg_added = True
    except Exception:
        pass
if not bg_added:
    eb = Gtk.EventBox()
    eb.override_background_color(Gtk.StateFlags.NORMAL, Gdk.RGBA(0.08, 0.10, 0.14, 1.0))
    overlay.add(eb)

hint = Gtk.Label(label="Hezarfen 2nd Screen — Drag any window onto this area")
hint.set_halign(Gtk.Align.END)
hint.set_valign(Gtk.Align.START)
hint.set_margin_top(10)
hint.set_margin_end(12)
css = Gtk.CssProvider()
css.load_from_data(b"label {{ background-color: rgba(15, 20, 30, 0.72); color: #e8eef6; padding: 5px 10px; border-radius: 6px; font-size: 12px; }}")
hint.get_style_context().add_provider(css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
overlay.add_overlay(hint)

win.add(overlay)
win.show_all()

{inspect.getsource(drop_position)}
drag = None

def frame(w):
    f = w.get_frame_extents()
    return f.x, f.y, f.width, f.height

def drop(w, start, pointer, grab):
    Gdk.error_trap_push()
    to = drop_position((*pos, cw, ch), start, frame(w), pointer, grab)
    if not Gdk.error_trap_pop() and to:
        subprocess.call(["wmctrl", "-i", "-r", hex(w.get_xid()), "-e", "0,%d,%d,-1,-1" % to])

def follow_drag():
    global drag
    _w, x, y, mask = root.get_device_position(mouse)
    if mask & Gdk.ModifierType.BUTTON1_MASK:
        w = screen.get_active_window()
        if w and (drag is None or drag[0].get_xid() != w.get_xid()):
            Gdk.error_trap_push()
            f = frame(w)
            drag = None if Gdk.error_trap_pop() else (w, f, (x - f[0], y - f[1]))
    elif drag:
        GLib.timeout_add(100, drop, drag[0], drag[1], (x, y), drag[2])  # after KWin ends its own move
        drag = None
    return True

def area_is_black():
    shot = Gdk.pixbuf_get_from_window(root, *pos, cw, ch)
    return shot is not None and not any(shot.get_pixels())

def take_over():
    # Our own window is never fully black, so a black area means the window manager skips this monitor.
    if not area_is_black():
        return
    GLib.timeout_add(60, follow_drag)
    sys.path.insert(0, {os.path.dirname(os.path.abspath(__file__))!r})
    from hezarfen_extend_painter import Painter
    from hezarfen_extend_windows import WindowKeeper
    GLib.timeout_add(16, Painter((*pos, cw, ch)).paint)
    GLib.timeout_add(60, WindowKeeper((*pos, cw, ch), screen, mouse).tick)

if pos:
    # Deepin's KWin ignores outputs that are not physically connected: it leaves them black and
    # stops windows at their edge.
    gi.require_version("GdkX11", "3.0")
    from gi.repository import GdkX11
    screen = Gdk.Screen.get_default()
    root = screen.get_root_window()
    mouse = Gdk.Display.get_default().get_default_seat().get_pointer()
    GLib.timeout_add(1000, take_over)

Gtk.main()
"""
        if pos:
            env = {**env, "GDK_SCALE": "1", "GDK_BACKEND": "x11"}  # pos and size are physical X11 pixels
        return subprocess.Popen(
            ["python3", "-c", helper_code],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )

    def _try_activate_canvas(self, width, height, wallpaper_path, env):
        # Compute canvas size that fits comfortably inside the primary screen
        cw, ch = int(width), int(height)
        try:
            xr_out = subprocess.check_output(
                ["xrandr", "--query"],
                text=True,
                timeout=2.0,
                env=env,
                stderr=subprocess.DEVNULL,
            )
            parsed = parse_xrandr_state(xr_out)
            if parsed["active"]:
                prim = next((m for m in parsed["active"] if m["primary"]), parsed["active"][0])
                cw = min(cw, max(640, int(prim["w"] * 0.72)))
                ch = min(ch, max(480, int(prim["h"] * 0.72)))
        except Exception:
            cw = min(cw, 1280)
            ch = min(ch, 720)
        cw -= (cw % 2)
        ch -= (ch % 2)

        try:
            proc = self._spawn_canvas(cw, ch, wallpaper_path, env)
            for _ in range(20):
                time.sleep(0.12)
                if proc.poll() is not None:
                    break
                try:
                    out = subprocess.check_output(
                        ["xdotool", "search", "--name", "HezarfenExtendedScreen"],
                        text=True,
                        timeout=1.0,
                        env=env,
                        stderr=subprocess.DEVNULL,
                    ).strip()
                    if out:
                        wid = out.splitlines()[-1].strip()
                        region = _window_region(wid, env)
                        if region:
                            return {
                                "backend": "canvas",
                                "proc": proc,
                                "window_id": wid,
                                "region": region,
                                "info": f"2nd Screen Canvas ({cw}×{ch}; enable VKMS for edge-extend)",
                            }
                except Exception:
                    pass
            try:
                proc.terminate()
                proc.wait(timeout=0.4)
            except Exception:
                pass
        except Exception:
            pass
        return None

    def activate(self, width=1920, height=1080, fps=60, wallpaper_path="", env=None):
        """Activate hybrid virtual 2nd screen and return its capture geometry."""
        e = self._x11_env(env)
        with self.lock:
            if self.backend == "xrandr" and self.geometry and self.output:
                if self.geometry.get("width") == int(width) and self.geometry.get("height") == int(height):
                    try:
                        lm_out = subprocess.check_output(
                            ["xrandr", "--listmonitors"],
                            text=True,
                            timeout=1.5,
                            env=e,
                            stderr=subprocess.DEVNULL,
                        )
                        if parse_active_monitor_rect(lm_out, self.output) is not None:
                            return dict(self.geometry)
                    except Exception:
                        pass
            elif self.backend == "canvas" and self.canvas_proc is not None and self.canvas_proc.poll() is None:
                region = _window_region(self.canvas_wid, e)
                if region:
                    self.geometry.update(zip(("x", "y", "width", "height"), region))
                    return dict(self.geometry)

            self.deactivate(env=e)

            res = self._try_activate_xrandr(width, height, fps, e)
            if res is not None:
                self.backend = "xrandr"
                self.output = res["output"]
                self.mode_name = res["mode_name"]
                self.info_message = res["info"]
                self.geometry = {
                    "backend": "xrandr",
                    "output": res["output"],
                    "width": res["width"],
                    "height": res["height"],
                    "x": res["x"],
                    "y": res["y"],
                    "window_id": "",
                    "info": res["info"],
                }
                # Deepin paints no desktop on an output it sees as disconnected, so the TV would stay black.
                try:
                    self.canvas_proc = self._spawn_canvas(
                        res["width"], res["height"], wallpaper_path, e, pos=(res["x"], res["y"])
                    )
                except OSError:
                    pass
                return dict(self.geometry)

            c_res = self._try_activate_canvas(width, height, wallpaper_path, e)
            if c_res is not None:
                self.backend = "canvas"
                self.canvas_proc = c_res["proc"]
                self.canvas_wid = c_res["window_id"]
                self.info_message = c_res["info"]
                x, y, w, h = c_res["region"]
                # Capturing the window itself leaves out the windows placed on it, so capture its screen area.
                # shortcut: a running cast does not follow a moved canvas, re-resolve it if users move it.
                self.geometry = {
                    "backend": "canvas",
                    "output": "",
                    "width": w,
                    "height": h,
                    "x": x,
                    "y": y,
                    "window_id": "",
                    "info": c_res["info"],
                }
                return dict(self.geometry)

            return {
                "backend": "",
                "output": "",
                "width": int(width),
                "height": int(height),
                "x": 0,
                "y": 0,
                "window_id": "",
                "info": "2nd Screen unavailable",
            }

    def deactivate(self, env=None):
        """Cleanly tear down whichever virtual 2nd screen backend is active."""
        e = self._x11_env(env)
        with self.lock:
            backend = self.backend
            out = self.output
            mode = self.mode_name
            proc = self.canvas_proc
            self.backend = ""
            self.output = ""
            self.mode_name = ""
            self.geometry = None
            self.canvas_proc = None
            self.canvas_wid = ""
            self.info_message = ""

        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=0.4)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=0.5)
                except Exception:
                    pass
        if backend == "xrandr" or out or mode:
            self._cleanup_xrandr_output(out, mode, e)
            self._remove_state_file()

        if backend == "canvas":
            try:
                subprocess.run(
                    ["wmctrl", "-c", "HezarfenExtendedScreen"],
                    env=e,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=0.5,
                )
            except Exception:
                pass
