#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""TV frame source for the 2nd Screen (Extend) stream.

The TV shows a full-size frame (1920x1080 by default). Only parked TV windows
are drawn on it: laptop windows the user drags onto the TV area of the TV
Parking panel, windows sent from the hub page, and tablet/phone mirror windows.
Parked windows are hidden on the laptop (opacity 0, empty input shape, no
taskbar entry) while XComposite keeps reading their live pixels, so they show
on the TV and leave the laptop screen free.

By default parked windows are resized to fill the TV: one window becomes the
full 1920x1080 frame, and two or more windows fill a grid that covers the whole
frame. When the mouse is on the TV, drag any edge or corner to resize a TV
window. The new sizes are saved in the layout file. Choosing a tile layout
resets them to full tiles. When a window leaves the TV, its original size,
position, and maximized state come back.
"""

import ctypes
import json
import math
import os
import subprocess
import time

from PIL import Image, ImageDraw
from Xlib import X, XK, display
from Xlib.ext import composite, shape, xfixes  # noqa: F401
from Xlib.protocol import event

CACHE_DIR = os.path.expanduser("~/.cache")
HIDDEN_STATE_FILE = os.path.join(CACHE_DIR, "hezarfen-cast-hidden.json")
PARKED_FILE = os.path.join(CACHE_DIR, "hezarfen-cast-parked.json")
UNPARK_FILE = os.path.join(CACHE_DIR, "hezarfen-cast-unpark.json")
PARK_FILE = os.path.join(CACHE_DIR, "hezarfen-cast-park.json")
MOUSE_FILE = os.path.join(CACHE_DIR, "hezarfen-cast-mouse.json")
MOUSE_STATE_FILE = os.path.join(CACHE_DIR, "hezarfen-cast-mouse-state.json")
TRAY_FILE = os.path.join(CACHE_DIR, "tv-cast-hub", "tray.json")
LAYOUT_FILE = os.path.join(CACHE_DIR, "hezarfen-cast-layout.json")
LAYOUT_MODES = ("auto", "side", "stack")
MIN_TV_W = 200
MIN_TV_H = 140
RESIZE_EDGE = 7
RESIZE_CORNER = 14

_BARRIER_POSITIVE_X = 1 << 0
_BARRIER_POSITIVE_Y = 1 << 1
_BARRIER_NEGATIVE_X = 1 << 2
_BARRIER_NEGATIVE_Y = 1 << 3

_SKIP_TYPE_NAMES = (
    "_NET_WM_WINDOW_TYPE_DOCK",
    "_NET_WM_WINDOW_TYPE_DESKTOP",
    "_NET_WM_WINDOW_TYPE_MENU",
    "_NET_WM_WINDOW_TYPE_DROPDOWN_MENU",
    "_NET_WM_WINDOW_TYPE_POPUP_MENU",
    "_NET_WM_WINDOW_TYPE_TOOLTIP",
    "_NET_WM_WINDOW_TYPE_NOTIFICATION",
    "_NET_WM_WINDOW_TYPE_COMBO",
    "_NET_WM_WINDOW_TYPE_DND",
)


def _boot_id():
    try:
        with open("/proc/sys/kernel/random/boot_id") as f:
            return f.read().strip()
    except Exception:
        return ""


def _load_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def _write_json_atomic(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _hidden_env(display_name=None):
    env = os.environ.copy()
    env["DISPLAY"] = display_name or env.get("DISPLAY", ":0")
    gdm_auth = f"/run/user/{os.getuid()}/gdm/Xauthority"
    if not env.get("XAUTHORITY") and os.path.exists(gdm_auth):
        env["XAUTHORITY"] = gdm_auth
    return env


def _save_hidden_state(clients):
    if not clients:
        try:
            os.remove(HIDDEN_STATE_FILE)
        except OSError:
            pass
        return
    _write_json_atomic(HIDDEN_STATE_FILE, {"boot_id": _boot_id(), "clients": clients})


def _load_hidden_state():
    data = _load_json(HIDDEN_STATE_FILE)
    if not data:
        return {}
    boot = data.get("boot_id")
    # Old files without boot_id are accepted as legacy state.  A file from a
    # previous boot is stale: window ids may belong to unrelated windows now.
    if boot is not None and boot != _boot_id():
        try:
            os.remove(HIDDEN_STATE_FILE)
        except OSError:
            pass
        return {}
    try:
        return {int(k): v for k, v in (data.get("clients") or {}).items()}
    except Exception:
        return {}


def _save_parked_state(entries):
    if not entries:
        try:
            os.remove(PARKED_FILE)
        except OSError:
            pass
        return
    _write_json_atomic(PARKED_FILE, {"boot_id": _boot_id(), "windows": entries})


def _save_mouse_state(on_tv):
    _write_json_atomic(MOUSE_STATE_FILE, {"on_tv": bool(on_tv)})


def _create_pointer_barriers(display_name, root_wid, x, y, w, h):
    """Keep relative pointer motion inside the TV rectangle."""
    try:
        x11 = ctypes.CDLL("libX11.so.6")
        xf = ctypes.CDLL("libXfixes.so.3")
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x11.XFlush.argtypes = [ctypes.c_void_p]
        xf.XFixesCreatePointerBarrier.restype = ctypes.c_ulong
        xf.XFixesCreatePointerBarrier.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
        ]
        xf.XFixesDestroyPointerBarrier.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        dpy = x11.XOpenDisplay((display_name or os.environ.get("DISPLAY", ":0")).encode())
        if not dpy:
            return None
        x0, y0 = int(x), int(y)
        x1, y1 = int(x + w - 1), int(y + h - 1)
        specs = (
            (x0, y0, x0, y1, _BARRIER_POSITIVE_X),
            (x1, y0, x1, y1, _BARRIER_NEGATIVE_X),
            (x0, y0, x1, y0, _BARRIER_POSITIVE_Y),
            (x0, y1, x1, y1, _BARRIER_NEGATIVE_Y),
        )
        barriers = []
        for bx1, by1, bx2, by2, directions in specs:
            try:
                b = xf.XFixesCreatePointerBarrier(
                    dpy, ctypes.c_ulong(int(root_wid)), bx1, by1, bx2, by2,
                    directions, 0, None,
                )
                if b:
                    barriers.append(b)
            except Exception:
                pass
        x11.XFlush(dpy)
        return (x11, xf, dpy, barriers)
    except Exception:
        return None


def _close_pointer_barriers(state):
    if not state:
        return
    try:
        x11, xf, dpy, barriers = state
        for b in barriers:
            try:
                xf.XFixesDestroyPointerBarrier(dpy, b)
            except Exception:
                pass
        x11.XFlush(dpy)
        x11.XCloseDisplay(dpy)
    except Exception:
        pass


def _make_tv_cursor():
    """Small arrow cursor drawn into the TV frame while the mouse is on TV."""
    try:
        im = Image.new("RGBA", (24, 32), (0, 0, 0, 0))
        draw = ImageDraw.Draw(im)
        pts = [(2, 2), (2, 25), (8, 19), (12, 29), (16, 27), (12, 17), (20, 17)]
        draw.polygon(pts, fill=(255, 255, 255, 255))
        draw.line(pts + [pts[0]], fill=(0, 0, 0, 255), width=2)
        draw.line([(3, 4), (3, 21)], fill=(0, 0, 0, 255), width=1)
        return im
    except Exception:
        return None


def tv_grid_cells(cw, ch, n):
    """Return grid cells that cover the full TV frame, with a small gap.

    Full rows use the same cell width. A shorter last row stretches across
    the frame, so there is no unused dark area for any window count.
    """
    n = int(n)
    cw, ch = int(cw), int(ch)
    if n <= 1:
        return [(0, 0, cw, ch)]
    cols = int(math.ceil(math.sqrt(n)))
    rows = int(math.ceil(n / float(cols)))
    gap = 4
    cell_h = (ch - gap * (rows - 1)) // rows
    cells = []
    for r in range(rows):
        count = cols if r < rows - 1 else n - cols * (rows - 1)
        if count <= 0:
            count = cols
        cell_w = (cw - gap * (count - 1)) // count
        y = r * (cell_h + gap)
        h = (ch - y) if r == rows - 1 else cell_h
        for c in range(count):
            x = c * (cell_w + gap)
            w = (cw - x) if c == count - 1 else cell_w
            cells.append((x, y, w, h))
    return cells


def tv_layout_cells(cw, ch, n, mode="auto"):
    """Return TV cells for the chosen tile layout, covering the frame."""
    n = int(n)
    cw, ch = int(cw), int(ch)
    gap = 4
    if n <= 1:
        return [(0, 0, cw, ch)]
    mode = str(mode or "auto").lower()
    if mode == "side":
        w = (cw - gap * (n - 1)) // n
        cells = []
        for c in range(n):
            x = c * (w + gap)
            cells.append((x, 0, (cw - x) if c == n - 1 else w, ch))
        return cells
    if mode == "stack":
        h = (ch - gap * (n - 1)) // n
        cells = []
        for r in range(n):
            y = r * (h + gap)
            cells.append((0, y, cw, (ch - y) if r == n - 1 else h))
        return cells
    return tv_grid_cells(cw, ch, n)


def _clamp_tv_rect(rect, cw, ch, min_w=MIN_TV_W, min_h=MIN_TV_H, max_w=0, max_h=0):
    """Fit one TV window rectangle inside the TV frame."""
    try:
        x, y, w, h = [int(v) for v in rect]
    except Exception:
        return (0, 0, int(cw), int(ch))
    lim_w = min(int(cw), int(max_w)) if max_w and int(max_w) > 0 else int(cw)
    lim_h = min(int(ch), int(max_h)) if max_h and int(max_h) > 0 else int(ch)
    min_w = min(max(1, int(min_w)), lim_w)
    min_h = min(max(1, int(min_h)), lim_h)
    w = max(min_w, min(w, lim_w))
    h = max(min_h, min(h, lim_h))
    x = max(0, min(x, int(cw) - w))
    y = max(0, min(y, int(ch) - h))
    return (int(x), int(y), int(w), int(h))


def _subtract_rect(rect, covers):
    """Return non-overlapping parts of rect that no cover rectangle hides."""
    pieces = [tuple(int(v) for v in rect)]
    for cover in covers:
        cx, cy, cw, ch = [int(v) for v in cover]
        if cw <= 0 or ch <= 0:
            continue
        nxt = []
        for x, y, w, h in pieces:
            ix1 = max(x, cx)
            iy1 = max(y, cy)
            ix2 = min(x + w, cx + cw)
            iy2 = min(y + h, cy + ch)
            if ix2 <= ix1 or iy2 <= iy1:
                nxt.append((x, y, w, h))
                continue
            if iy1 > y:
                nxt.append((x, y, w, iy1 - y))
            if iy2 < y + h:
                nxt.append((x, iy2, w, (y + h) - iy2))
            if ix1 > x:
                nxt.append((x, y, ix1 - x, h))
            if ix2 < x + w:
                nxt.append((ix2, y, (x + w) - ix2, h))
        pieces = nxt
        if not pieces:
            break
    return pieces


MAX_STATE_FLAGS = ("maximized_horz", "maximized_vert")


def _clean_max_flags(flags):
    return [f for f in (flags or []) if f in MAX_STATE_FLAGS]


def _wmctrl_state(display_name, wid, action, flags):
    if not flags:
        return
    try:
        subprocess.run(
            ["wmctrl", "-i", "-r", hex(int(wid)), "-b", f"{action},{','.join(flags)}"],
            env=_hidden_env(display_name), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=1.5,
        )
    except Exception:
        pass


def _wmctrl_activate(display_name, wid):
    try:
        subprocess.run(
            ["wmctrl", "-i", "-a", hex(int(wid))],
            env=_hidden_env(display_name), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=1.5,
        )
    except Exception:
        pass


def _focus_window(display_name, wid):
    """Raise a window and make sure it has keyboard focus."""
    _wmctrl_activate(display_name, wid)
    env = _hidden_env(display_name)
    try:
        subprocess.run(
            ["xdotool", "windowraise", str(int(wid))],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5,
        )
    except Exception:
        pass
    try:
        subprocess.run(
            ["xdotool", "windowfocus", str(int(wid))],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5,
        )
    except Exception:
        pass


def _client_origin(env, wid):
    try:
        out = subprocess.check_output(
            ["xwininfo", "-id", str(int(wid))],
            env=env, stderr=subprocess.DEVNULL, timeout=1.5, text=True,
        )
        x = y = None
        for line in out.splitlines():
            s = line.strip()
            if s.startswith("Absolute upper-left X:"):
                x = int(s.split(":", 1)[1].strip())
            elif s.startswith("Absolute upper-left Y:"):
                y = int(s.split(":", 1)[1].strip())
        if x is not None and y is not None:
            return x, y
    except Exception:
        pass
    return None


def _move_window(display_name, wid, rect, root_w, root_h):
    try:
        x, y, w, h = [int(v) for v in rect]
        w = max(80, w)
        h = max(60, h)

        # Keep at least 80x60 px on screen. A window that was partly off-screen
        # before parking gets its saved position back instead of being shifted.
        def clamp_x(v):
            return max(-(w - 80), min(int(v), int(root_w) - 80))

        def clamp_y(v):
            return max(-(h - 60), min(int(v), int(root_h) - 60))

        x, y = clamp_x(x), clamp_y(y)
        env = _hidden_env(display_name)
        subprocess.run(
            ["xdotool", "windowsize", str(int(wid)), str(w), str(h)],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5,
        )
        def send_move(mx, my):
            subprocess.run(
                ["xdotool", "windowmove", str(int(wid)), str(mx), str(my)],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.5,
            )

        def settled_origin():
            prev = None
            for _ in range(10):
                time.sleep(0.04)
                org = _client_origin(env, wid)
                if org is None:
                    return None
                if org == prev:
                    return org
                prev = org
            return prev

        req_x, req_y = x, y
        send_move(req_x, req_y)
        # Window managers add a title bar offset to move requests. Wait until
        # the move is applied, then measure the real client origin and correct
        # the request so the window returns to its exact spot before parking.
        for _ in range(2):
            org = settled_origin()
            if not org:
                break
            dx, dy = x - org[0], y - org[1]
            if abs(dx) <= 1 and abs(dy) <= 1:
                break
            nx = clamp_x(req_x + dx)
            ny = clamp_y(req_y + dy)
            if (nx, ny) == (req_x, req_y):
                break
            req_x, req_y = nx, ny
            send_move(req_x, req_y)
    except Exception:
        pass


def _get_input_rects(win):
    """Return the input region rectangles, or None when it cannot be read."""
    try:
        rc = win.shape_get_rectangles(2)
        return [[int(r.x), int(r.y), int(r.width), int(r.height)] for r in rc.rectangles]
    except Exception:
        return None


def _set_input_rects(win, rects):
    try:
        win.shape_rectangles(0, 2, 0, 0, 0, [tuple(r) for r in rects])
        return True
    except Exception:
        return False


def _set_input_empty(win):
    return _set_input_rects(win, [])


def _restore_one(d, wid, entry, display_name):
    root = d.screen().root
    try:
        win = d.create_resource_object("window", int(wid))
        opacity = entry.get("opacity")
        if opacity is None:
            win.delete_property(d.intern_atom("_NET_WM_WINDOW_OPACITY"))
        else:
            win.change_property(d.intern_atom("_NET_WM_WINDOW_OPACITY"), 6, 32, [int(opacity)])
        rects = entry.get("client_rects")
        if rects is None:
            g = win.get_geometry()
            rects = [[0, 0, int(g.width), int(g.height)]]
        _set_input_rects(win, rects)
        parent_id = int(entry.get("parent") or 0)
        if parent_id and parent_id != int(root.id):
            try:
                par = d.create_resource_object("window", parent_id)
                p_rects = entry.get("parent_rects")
                if p_rects is None:
                    pg = par.get_geometry()
                    p_rects = [[0, 0, int(pg.width), int(pg.height)]]
                _set_input_rects(par, p_rects)
            except Exception:
                pass
    except Exception:
        try:
            win = d.create_resource_object("window", int(wid))
            win.delete_property(d.intern_atom("_NET_WM_WINDOW_OPACITY"))
            g = win.get_geometry()
            _set_input_rects(win, [[0, 0, int(g.width), int(g.height)]])
        except Exception:
            pass
    if entry.get("added_mouse_above"):
        _wmctrl_state(display_name, wid, "remove", ["above"])
    if "added_flags" in entry:
        flags = entry.get("added_flags") or []
    else:
        # Legacy state files did not record which hints were added.
        flags = ["skip_taskbar", "skip_pager"]
    _wmctrl_state(display_name, wid, "remove", flags)


def cleanup_hidden_windows(display_name=None):
    """Restore any windows left hidden by a crashed daemon."""
    clients = _load_hidden_state()
    if not clients:
        return
    display_name = display_name or os.environ.get("DISPLAY", ":0")
    try:
        d = display.Display(display_name)
    except Exception:
        return
    try:
        d.set_error_handler(lambda *args: None)
    except Exception:
        pass
    try:
        rg = d.screen().root.get_geometry()
    except Exception:
        rg = None
    try:
        for wid, entry in clients.items():
            try:
                _restore_one(d, wid, entry, display_name)
                d.sync()
            except Exception:
                pass
            geom = entry.get("restore_geom")
            if geom and rg is not None:
                try:
                    _move_window(display_name, wid, geom, rg.width, rg.height)
                except Exception:
                    pass
            flags = _clean_max_flags(entry.get("restore_max"))
            if flags:
                try:
                    _wmctrl_state(display_name, wid, "add", flags)
                except Exception:
                    pass
    finally:
        try:
            d.close()
        except Exception:
            pass
    _save_hidden_state({})


def canvas_client_rect(canvas_wid, display_name=None):
    """Return (x, y, width, height) of the canvas client window on the X root."""
    d = display.Display(display_name)
    try:
        win = d.create_resource_object("window", int(canvas_wid))
        g = win.get_geometry()
        p = win.translate_coords(d.screen().root, 0, 0)
        return int(-p.x), int(-p.y), int(g.width), int(g.height)
    finally:
        d.close()


class ExtendCompositor:
    def __init__(self, canvas_wid, display_name=None, fps=20):
        self.display_name = display_name or os.environ.get("DISPLAY", ":0")
        self.d = display.Display(self.display_name)
        try:
            self.d.set_error_handler(lambda *args: None)
        except Exception:
            pass
        try:
            # XFixes version 4 is required before HideCursor/ShowCursor requests.
            self.d.xfixes_query_version()
        except Exception:
            pass
        self.root = self.d.screen().root
        self.canvas_wid = int(canvas_wid)
        self.fps = max(5, min(int(fps), 30))
        self.canvas_win = self.d.create_resource_object("window", self.canvas_wid)
        self.atom_stacking = self.d.intern_atom("_NET_CLIENT_LIST_STACKING")
        self.atom_active = self.d.intern_atom("_NET_ACTIVE_WINDOW")
        self.atom_state = self.d.intern_atom("_NET_WM_STATE")
        self.atom_type = self.d.intern_atom("_NET_WM_WINDOW_TYPE")
        self.atom_opacity = self.d.intern_atom("_NET_WM_WINDOW_OPACITY")
        self.atom_moveresize = self.d.intern_atom("_NET_MOVERESIZE_WINDOW")
        self.atom_net_wm_name = self.d.intern_atom("_NET_WM_NAME")
        self.atom_pid = self.d.intern_atom("_NET_WM_PID")
        self.atom_transient = self.d.intern_atom("WM_TRANSIENT_FOR")
        self.state_above = self.d.intern_atom("_NET_WM_STATE_ABOVE")
        self.state_hidden = self.d.intern_atom("_NET_WM_STATE_HIDDEN")
        self.state_full = self.d.intern_atom("_NET_WM_STATE_FULLSCREEN")
        self.state_skip_taskbar = self.d.intern_atom("_NET_WM_STATE_SKIP_TASKBAR")
        self.state_skip_pager = self.d.intern_atom("_NET_WM_STATE_SKIP_PAGER")
        self.state_max_h = self.d.intern_atom("_NET_WM_STATE_MAXIMIZED_HORZ")
        self.state_max_v = self.d.intern_atom("_NET_WM_STATE_MAXIMIZED_VERT")
        self.skip_types = {self.d.intern_atom(n) for n in _SKIP_TYPE_NAMES}
        self.hidden = {}
        self.parked = {}        # wid -> {title, device, restore_geom}; ordered by park time
        self.titles = {}        # wid -> window title cache
        self.last_outside = {}  # wid -> (x, y, w, h) last geometry while not dragging
        self.cache = {}         # wid -> last good PIL image of a parked window
        self.tray = None        # (x, y, w, h, wid) of the TV Parking panel
        self.tray_zone = None   # (x, y, w, h) TV drop area inside the panel
        self._tray_zone_rel = None
        self._tray_mtime = None
        self._tray_wid = 0
        self._unpark_seen = None
        self._park_seen = None
        self._parked_dirty = True
        self._frame_no = 0
        self._ptr_down = False
        self._press_inside_tray = False
        self._press_geoms = {}
        self._press_wid = 0
        self.canvas_rect = None
        self.canvas_cap = None  # (capture window id, offset x, offset y)
        self.last_bg = None
        self._layout_sig = None
        self._layout_pending = {}
        self._layout_tries = {}
        self._layout_retry_at = 0.0
        self._reshape_at = 0.0
        self._layout_cfg_key = "unset"
        self._layout_mode = "auto"
        self._layout_order = []
        self._layout_rects = {}
        self.mouse_on_tv = False
        self._mouse_seen = None
        try:
            st = os.stat(MOUSE_FILE)
            self._mouse_seen = (st.st_mtime_ns, st.st_size)
        except OSError:
            pass
        self._mouse_prev_xy = None
        self._mouse_prev_active = 0
        self._mouse_wids = []
        self._mouse_above_wids = set()
        self._mouse_device_geo = {}
        self._tv_popup_hidden = {}
        self._cursor_hidden = False
        self._mouse_layout_sig = None
        self._mouse_rects = {}
        self._mouse_overlay_order = []
        self._shield_win = None
        self._shield_rect = None
        self._shield_shape_sig = None
        self._resize_handles = {}
        self._resize_handle_wins = {}
        self._resize_handle_sig = None
        self._resize_drag = None
        self._popups_visible = False
        self._popup_cache = []
        self._popup_cache_frame = -1
        self._popup_meta_cache = {}
        self._popup_identity_sig = None
        self._esc_keycode = 0
        self._esc_prev_down = False
        self._barriers = None
        self._mouse_cursor = None
        _save_mouse_state(False)

    def _current_rect(self):
        try:
            g = self.canvas_win.get_geometry()
            p = self.canvas_win.translate_coords(self.root, 0, 0)
            x, y, w, h = int(-p.x), int(-p.y), int(g.width), int(g.height)
            if self.canvas_rect is None or (w, h) == (self.canvas_rect[2], self.canvas_rect[3]):
                self.canvas_rect = (x, y, w, h)
            if self.canvas_cap is None:
                self.canvas_cap = self._capture_target(self.canvas_win)
        except Exception:
            pass
        return self.canvas_rect

    def _capture_target(self, win):
        """Return (top-level window id, client offset inside it) for XComposite."""
        cur = win
        for _ in range(8):
            parent = cur.query_tree().parent
            if parent is None:
                break
            if parent.id == self.root.id:
                break
            cur = parent
        if cur.id == win.id:
            return cur.id, 0, 0
        p = win.translate_coords(cur, 0, 0)
        off_x, off_y = int(-p.x), int(-p.y)
        if off_x < -5000 or off_y < -5000:
            off_x = off_y = 0
        return cur.id, max(0, off_x), max(0, off_y)

    def _win_info(self, wid):
        win = self.d.create_resource_object("window", wid)
        attrs = win.get_attributes()
        if attrs.override_redirect:
            return None
        typ = win.get_full_property(self.atom_type, X.AnyPropertyType)
        if typ and (set(typ.value) & self.skip_types):
            return None
        g = win.get_geometry()
        p = win.translate_coords(self.root, 0, 0)
        x, y = int(-p.x), int(-p.y)
        st = win.get_full_property(self.atom_state, X.AnyPropertyType)
        states = set(st.value) if st else set()
        fullscreen = self.state_full in states
        full = (
            fullscreen
            or (self.state_max_h in states and self.state_max_v in states)
        )
        cap_wid, off_x, off_y = self._capture_target(win)
        return {
            "x": x,
            "y": y,
            "w": int(g.width),
            "h": int(g.height),
            "viewable": attrs.map_state == X.IsViewable,
            "full": full,
            "fullscreen": fullscreen,
            "cap_wid": cap_wid,
            "off_x": off_x,
            "off_y": off_y,
        }

    def _title_of(self, wid):
        try:
            win = self.d.create_resource_object("window", int(wid))
            prop = win.get_full_property(self.atom_net_wm_name, X.AnyPropertyType)
            if prop and prop.value is not None:
                raw = prop.value
                if isinstance(raw, str):
                    text = raw
                else:
                    text = bytes(raw).decode("utf-8", "replace")
                text = " ".join(text.split())
                if text:
                    return text[:100]
            name = win.get_wm_name()
            if name:
                if isinstance(name, bytes):
                    name = name.decode("utf-8", "replace")
                return " ".join(str(name).split())[:100]
        except Exception:
            pass
        return ""

    def _state_set(self, wid):
        try:
            win = self.d.create_resource_object("window", int(wid))
            st = win.get_full_property(self.atom_state, X.AnyPropertyType)
            return set(st.value) if st else set()
        except Exception:
            return set()

    def _focused_on(self, wid):
        wid = int(wid)
        try:
            prop = self.root.get_full_property(self.atom_active, X.AnyPropertyType)
            if prop and prop.value and int(prop.value[0]) == wid:
                return True
        except Exception:
            pass
        try:
            cur = self.d.get_input_focus().focus
            for _ in range(8):
                if cur is None:
                    break
                cid = int(getattr(cur, "id", cur))
                if cid == wid:
                    return True
                if cid == int(self.root.id) or cid <= 1:
                    break
                try:
                    cur = self.d.create_resource_object("window", cid).query_tree().parent
                except Exception:
                    break
        except Exception:
            pass
        return False

    def _pick_focus_target(self, exclude):
        try:
            prop = self.root.get_full_property(self.atom_stacking, X.AnyPropertyType)
            wids = [int(v) for v in prop.value] if prop else []
        except Exception:
            wids = []
        first = None
        for cand in reversed(wids):
            if cand in exclude or cand == self.canvas_wid:
                continue
            try:
                info = self._win_info(cand)
                if not info or not info["viewable"] or info.get("fullscreen"):
                    continue
                states = self._state_set(cand)
                if self.state_hidden in states:
                    continue
                if self.state_skip_taskbar not in states:
                    return cand
                if first is None:
                    first = cand
            except Exception:
                continue
        return first

    def _defocus_if_needed(self, wid):
        if not self._focused_on(wid):
            return
        exclude = set(self.parked) | set(self.hidden) | {int(wid), self.canvas_wid}
        if self.tray:
            exclude.add(int(self.tray[4]))
        target = self._pick_focus_target(exclude)
        if target:
            _wmctrl_activate(self.display_name, target)
            for _ in range(4):
                time.sleep(0.02)
                if not self._focused_on(wid) and self._focused_on(target):
                    return
            _focus_window(self.display_name, target)
            for _ in range(8):
                time.sleep(0.02)
                if not self._focused_on(wid):
                    return
        try:
            self.d.set_input_focus(X.PointerRoot, X.RevertToPointerRoot, X.CurrentTime)
            self.d.sync()
        except Exception:
            pass

    def _refresh_tray(self):
        try:
            st = os.stat(TRAY_FILE)
        except OSError:
            self.tray = None
            self.tray_zone = None
            self._tray_mtime = None
            self._tray_wid = 0
            self._tray_zone_rel = None
            return
        key = (st.st_mtime_ns, st.st_size)
        if key != self._tray_mtime:
            self._tray_mtime = key
            data = _load_json(TRAY_FILE) or {}
            try:
                self._tray_wid = int(data.get("wid") or 0)
            except Exception:
                self._tray_wid = 0
            rel = None
            tv = data.get("tv")
            if isinstance(tv, (list, tuple)) and len(tv) == 4:
                try:
                    rel = (
                        int(tv[0]) - int(data.get("x", 0)),
                        int(tv[1]) - int(data.get("y", 0)),
                        int(tv[2]), int(tv[3]),
                    )
                except Exception:
                    rel = None
            self._tray_zone_rel = rel
        if not self._tray_wid:
            self.tray = None
            self.tray_zone = None
            return
        # Read the real window every frame: a dead or minimized panel must
        # never leave an invisible drop zone behind.
        try:
            tw = self.d.create_resource_object("window", self._tray_wid)
            attrs = tw.get_attributes()
            if attrs.map_state != X.IsViewable:
                self.tray = None
                self.tray_zone = None
                return
            if self.state_hidden in self._state_set(self._tray_wid):
                self.tray = None
                self.tray_zone = None
                return
            g = tw.get_geometry()
            p = tw.translate_coords(self.root, 0, 0)
            x, y = int(-p.x), int(-p.y)
            w, h = int(g.width), int(g.height)
            if w < 20 or h < 20:
                self.tray = None
                self.tray_zone = None
                return
            self.tray = (x, y, w, h, self._tray_wid)
            zone = None
            if self._tray_zone_rel is not None:
                rx, ry, rw, rh = self._tray_zone_rel
                zx = max(x, x + rx)
                zy = max(y, y + ry)
                zw = min(rw, x + w - zx)
                zh = min(rh, y + h - zy)
                if zw >= 40 and zh >= 40:
                    zone = (zx, zy, zw, zh)
            self.tray_zone = zone or (x, y, w, h)
        except Exception:
            self.tray = None
            self.tray_zone = None

    def _poll(self):
        prop = self.root.get_full_property(self.atom_stacking, X.AnyPropertyType)
        wids = [int(v) for v in prop.value] if prop else []
        tray_wid = int(self.tray[4]) if self.tray else 0
        infos = {}
        ordered = []
        for wid in wids:
            if wid == self.canvas_wid or (tray_wid and wid == tray_wid):
                continue
            try:
                info = self._win_info(wid)
            except Exception:
                info = None
            if not info:
                continue
            infos[wid] = info
            ordered.append((wid, info))
        for wid in infos:
            if not self.titles.get(wid):
                self.titles[wid] = self._title_of(wid)
        for wid in list(self.titles):
            if wid not in infos:
                self.titles.pop(wid, None)
        for wid in list(self.last_outside):
            if wid not in infos:
                self.last_outside.pop(wid, None)
        rects_dropped = False
        for wid in list(self.parked):
            if wid not in infos:
                self.parked.pop(wid, None)
                self.cache.pop(wid, None)
                self._mouse_rects.pop(int(wid), None)
                if self._resize_drag is not None and int(self._resize_drag.get("wid", -1)) == int(wid):
                    self._resize_drag = None
                if self._layout_rects.pop(int(wid), None) is not None:
                    rects_dropped = True
                self._layout_sig = None
                self._layout_pending.clear()
                self._layout_tries.clear()
                self._layout_retry_at = 0.0
                if self.hidden.pop(wid, None) is not None:
                    _save_hidden_state(self.hidden)
                self._parked_dirty = True
        if rects_dropped:
            self._save_layout_cfg()
        return ordered, infos

    def _process_park_commands(self, infos):
        try:
            st = os.stat(PARK_FILE)
        except OSError:
            return
        key = (st.st_mtime_ns, st.st_size)
        if key == self._park_seen:
            return
        self._park_seen = key
        data = _load_json(PARK_FILE) or {}
        try:
            os.remove(PARK_FILE)
        except OSError:
            pass
        tray_wid = int(self.tray[4]) if self.tray else 0
        requests = []
        for raw in data.get("windows") or []:
            if isinstance(raw, dict):
                requests.append((raw.get("id"), raw.get("title")))
        for raw in data.get("ids") or []:
            requests.append((raw, None))
        for raw, expect_title in requests:
            try:
                wid = int(raw)
            except Exception:
                continue
            if wid in self.parked or wid in (self.canvas_wid, tray_wid):
                continue
            info = infos.get(wid)
            if not info or not info["viewable"] or info["full"]:
                continue
            if self.state_hidden in self._state_set(wid):
                continue
            title = self.titles.get(wid, self._title_of(wid))
            # A window can close and its X id can be reused. Only park the
            # window the user asked for.
            if expect_title is not None:
                if str(title or "").strip()[:100] != str(expect_title).strip()[:100]:
                    continue
            low = (title or "").lower()
            if low.startswith("tvcast tablet") or low.startswith("tvcast phone"):
                continue
            geom = (info["x"], info["y"], info["w"], info["h"])
            self._park(wid, title, "", geom)

    def _process_unpark_commands(self):
        try:
            st = os.stat(UNPARK_FILE)
        except OSError:
            return
        key = (st.st_mtime_ns, st.st_size)
        if key == self._unpark_seen:
            return
        self._unpark_seen = key
        data = _load_json(UNPARK_FILE) or {}
        ids = data.get("ids") or []
        try:
            os.remove(UNPARK_FILE)
        except OSError:
            pass
        for raw in ids:
            try:
                wid = int(raw)
            except Exception:
                continue
            meta = self.parked.get(wid)
            if meta is not None:
                self._unpark(wid, meta)

    def _unpark(self, wid, meta):
        wid = int(wid)
        if self.mouse_on_tv:
            self._release_mouse_window(wid)
        rect_dropped = self._layout_rects.pop(wid, None) is not None
        entry = self.hidden.pop(wid, None)
        if entry is not None:
            try:
                _restore_one(self.d, wid, entry, self.display_name)
                self.d.sync()
            except Exception:
                pass
            _save_hidden_state(self.hidden)
        geom = meta.get("restore_geom")
        if geom:
            try:
                rg = self.root.get_geometry()
                _move_window(self.display_name, wid, geom, rg.width, rg.height)
            except Exception:
                pass
        flags = _clean_max_flags(meta.get("restore_max"))
        if flags:
            try:
                time.sleep(0.05)
                _wmctrl_state(self.display_name, wid, "add", flags)
            except Exception:
                pass
        self.parked.pop(wid, None)
        self.cache.pop(wid, None)
        self._layout_sig = None
        self._layout_pending.clear()
        self._layout_tries.clear()
        self._layout_retry_at = 0.0
        if rect_dropped:
            self._save_layout_cfg()
        self._parked_dirty = True
        _focus_window(self.display_name, wid)

    def _maximized_flags(self, wid):
        try:
            states = self._state_set(wid)
        except Exception:
            return []
        flags = []
        if self.state_max_h in states:
            flags.append("maximized_horz")
        if self.state_max_v in states:
            flags.append("maximized_vert")
        return flags

    def _park(self, wid, title, device, geom):
        wid = int(wid)
        if wid in self.parked:
            return
        restore_max = [] if device else self._maximized_flags(wid)
        if self._layout_rects.pop(wid, None) is not None:
            self._save_layout_cfg()
        self.parked[wid] = {
            "title": (title or "Window")[:100],
            "device": device or "",
            "restore_geom": [int(geom[0]), int(geom[1]), int(geom[2]), int(geom[3])],
            "restore_max": restore_max,
        }
        self._layout_sig = None
        self._layout_pending.clear()
        self._layout_tries.clear()
        self._layout_retry_at = 0.0
        self._parked_dirty = True
        # Only TV windows are parked: hide it on the laptop right away.
        self._hide_window(wid)

    def _pointer_state(self):
        try:
            q = self.root.query_pointer()
            return int(q.root_x), int(q.root_y), bool(int(q.mask) & X.Button1Mask)
        except Exception:
            return 0, 0, False

    def _active_wid(self):
        try:
            prop = self.root.get_full_property(self.atom_active, X.AnyPropertyType)
            if prop and prop.value:
                return int(prop.value[0])
        except Exception:
            pass
        return 0

    def _track_pointer_drop(self, infos):
        """Park a window when it is dragged by the mouse and dropped on TV Parking."""
        px, py, down = self._pointer_state()
        active = self._active_wid()
        if down and not self._ptr_down:
            self._ptr_down = True
            self._press_wid = active
            tray0 = self.tray
            self._press_inside_tray = bool(
                tray0 and tray0[0] <= px < tray0[0] + tray0[2]
                and tray0[1] <= py < tray0[1] + tray0[3]
            )
            self._press_geoms = {
                wid: (info["x"], info["y"], info["w"], info["h"])
                for wid, info in infos.items()
            }
            return
        if not self._ptr_down:
            return
        if down:
            return
        # Mouse button went up in this frame.
        self._ptr_down = False
        press_geoms = self._press_geoms
        press_wid = self._press_wid
        press_inside_tray = self._press_inside_tray
        self._press_geoms = {}
        self._press_wid = 0
        self._press_inside_tray = False
        if press_inside_tray:
            # A drag that starts on the panel (window card or button) is not
            # a laptop-window drag.
            return
        tray = self.tray
        if not tray:
            return
        tray_wid = tray[4]
        zone = self.tray_zone or tray[:4]
        zx, zy, zw, zh = zone
        if not (zx <= px < zx + zw and zy <= py < zy + zh):
            return
        # Use the window that was active when the drag started. The active
        # window can change during a drag (focus handoff, click on the panel),
        # and another window must never be parked by mistake.
        wid = press_wid if press_wid in infos else 0
        if not wid or wid not in infos or wid in self.parked:
            return
        if wid in (self.canvas_wid, tray_wid):
            return
        info = infos[wid]
        if not info["viewable"] or info["full"]:
            return
        cur = (info["x"], info["y"], info["w"], info["h"])
        moved = press_geoms.get(wid) != cur
        if not moved:
            return
        overlaps = not (
            info["x"] + info["w"] <= zx or info["x"] >= zx + zw
            or info["y"] + info["h"] <= zy or info["y"] >= zy + zh
        )
        if not overlaps:
            return
        geom = press_geoms.get(wid) or self.last_outside.get(wid) or cur
        title = self.titles.get(wid, self._title_of(wid))
        self._park(wid, title, "", geom)

    def _detect_parking(self, ordered, infos):
        for wid, info in ordered:
            if wid in self.parked:
                continue
            title = self.titles.get(wid, "")
            low = title.lower()
            device = ""
            if low.startswith("tvcast tablet"):
                device = "tablet"
            elif low.startswith("tvcast phone"):
                device = "phone"
            if device:
                self._park(wid, title, device, (info["x"], info["y"], info["w"], info["h"]))
                continue
            if not info["viewable"] or info["full"]:
                continue
            # While the mouse button is held the user is dragging a window;
            # keep its pre-drag spot for unpark.
            if not self._ptr_down:
                self.last_outside[wid] = (info["x"], info["y"], info["w"], info["h"])

    def _refresh_parked_titles(self):
        for wid, meta in self.parked.items():
            if meta.get("device"):
                continue
            title = self._title_of(wid)
            if title and title != meta.get("title"):
                meta["title"] = title
                self._parked_dirty = True

    def _parked_entries(self):
        entries = []
        for wid, meta in self.parked.items():
            entries.append({
                "id": int(wid),
                "title": meta.get("title") or "Window",
                "device": meta.get("device") or "",
            })
        return entries

    def _save_parked(self):
        if not self._parked_dirty:
            return
        _save_parked_state(self._parked_entries())
        self._parked_dirty = False

    def _grab(self, cap_wid, px, py, w, h):
        cap = self.d.create_resource_object("window", int(cap_wid))
        pix = composite.name_window_pixmap(cap)
        try:
            res = pix.get_image(int(px), int(py), int(w), int(h), X.ZPixmap, 0xFFFFFFFF)
            return Image.frombytes("RGB", (int(w), int(h)), res._data["data"], "raw", "BGRX")
        finally:
            pix.free()

    def _canvas_on_screen(self):
        try:
            if self.canvas_win.get_attributes().map_state != X.IsViewable:
                return False
            st = self.canvas_win.get_full_property(self.atom_state, X.AnyPropertyType)
            if st and self.state_hidden in set(st.value):
                return False
            return True
        except Exception:
            return True

    def _reshape_hidden(self, win, wid):
        """Make a hidden window and its frame click-through."""
        try:
            _set_input_empty(win)
            parent = win.query_tree().parent
            if parent is not None and int(parent.id) != int(self.root.id):
                _set_input_empty(parent)
            self.d.sync()
        except Exception:
            pass

    def _mouse_xy(self):
        try:
            q = self.root.query_pointer()
            return int(q.root_x), int(q.root_y)
        except Exception:
            return None

    def _warp_pointer(self, x, y):
        try:
            self.root.warp_pointer(int(x), int(y))
            self.d.sync()
            return True
        except Exception:
            return False

    def _mouse_clamp_xy(self, px, py, cx, cy, cw, ch):
        return (
            max(int(cx), min(int(px), int(cx + cw - 1))),
            max(int(cy), min(int(py), int(cy + ch - 1))),
        )

    def _esc_down(self):
        try:
            if not self._esc_keycode:
                self._esc_keycode = int(
                    self.d.keysym_to_keycode(XK.string_to_keysym("Escape"))
                )
            km = self.d.query_keymap()
            idx = self._esc_keycode // 8
            bit = 1 << (self._esc_keycode % 8)
            return bool(idx < len(km) and (km[idx] & bit))
        except Exception:
            return False

    def _process_mouse_commands(self):
        try:
            st = os.stat(MOUSE_FILE)
        except OSError:
            return None
        key = (st.st_mtime_ns, st.st_size)
        if key == self._mouse_seen:
            return None
        self._mouse_seen = key
        data = _load_json(MOUSE_FILE) or {}
        try:
            os.remove(MOUSE_FILE)
        except OSError:
            pass
        action = str(data.get("action") or "").strip().lower()
        return action if action in ("tv", "laptop") else None

    def _hide_laptop_cursor(self, hide):
        # XFixes HideCursor/ShowCursor hide the cursor for the whole screen
        # for this client. Keep exactly one outstanding request.
        try:
            if hide:
                if not self._cursor_hidden:
                    self.root.xfixes_hide_cursor()
                    self.d.sync()
                    self._cursor_hidden = True
            elif self._cursor_hidden:
                self.root.xfixes_show_cursor()
                self.d.sync()
                self._cursor_hidden = False
        except Exception:
            pass

    def _grab_escape(self, grab):
        try:
            if not self._esc_keycode:
                self._esc_keycode = int(
                    self.d.keysym_to_keycode(XK.string_to_keysym("Escape"))
                )
            if not self._esc_keycode:
                return
            mods = (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask)
            for mod in mods:
                if grab:
                    self.root.grab_key(
                        self._esc_keycode, mod, False,
                        X.GrabModeAsync, X.GrabModeAsync,
                    )
                else:
                    self.root.ungrab_key(self._esc_keycode, mod)
            self.d.sync()
        except Exception:
            pass

    def _poll_mouse_events(self):
        esc = False
        try:
            while self.d.pending_events():
                ev = self.d.next_event()
                if ev.type == X.KeyPress and int(getattr(ev, "detail", 0)) == self._esc_keycode:
                    esc = True
                elif ev.type == X.ButtonPress:
                    try:
                        hid = int(ev.window.id)
                    except Exception:
                        hid = 0
                    target = self._resize_handles.get(hid)
                    if target is not None:
                        wid, edge = target
                        try:
                            sx = int(getattr(ev, "root_x", 0))
                            sy = int(getattr(ev, "root_y", 0))
                        except Exception:
                            sx = sy = 0
                        if not sx and not sy:
                            pos = self._mouse_xy()
                            if pos:
                                sx, sy = pos
                        self._begin_resize(wid, edge, sx, sy)
                elif ev.type == X.ButtonRelease:
                    if self._resize_drag is not None:
                        try:
                            detail = int(getattr(ev, "detail", 0))
                        except Exception:
                            detail = 0
                        if detail in (0, 1):
                            try:
                                rx = int(getattr(ev, "root_x", 0))
                                ry = int(getattr(ev, "root_y", 0))
                            except Exception:
                                pos = self._mouse_xy()
                                rx, ry = pos if pos else (None, None)
                            self._end_resize(commit=True, px=rx, py=ry)
                elif ev.type in (X.MapNotify, X.UnmapNotify, X.DestroyNotify):
                    try:
                        self._popup_meta_cache.pop(int(ev.window.id), None)
                    except Exception:
                        pass
        except Exception:
            pass
        try:
            if self._resize_drag is not None:
                try:
                    q = self.root.query_pointer()
                    if not (int(q.mask) & X.Button1Mask):
                        self._end_resize(
                            commit=True, px=int(q.root_x), py=int(q.root_y)
                        )
                except Exception:
                    pass
            down = self._esc_down()
            if down and not self._esc_prev_down:
                esc = True
            self._esc_prev_down = down
        except Exception:
            pass
        return esc

    def _clamp_mouse_pointer(self, cx, cy, cw, ch):
        try:
            q = self.root.query_pointer()
            px, py = int(q.root_x), int(q.root_y)
        except Exception:
            return
        nx, ny = self._mouse_clamp_xy(px, py, cx, cy, cw, ch)
        if (nx, ny) != (px, py):
            self._warp_pointer(nx, ny)

    def _make_barriers(self, cx, cy, cw, ch):
        self._close_barriers()
        self._barriers = _create_pointer_barriers(
            self.display_name, int(self.root.id), cx, cy, cw, ch
        )

    def _close_barriers(self):
        if self._barriers:
            _close_pointer_barriers(self._barriers)
            self._barriers = None

    def _set_mouse_window_input(self, wid):
        try:
            win = self.d.create_resource_object("window", int(wid))
            g = win.get_geometry()
            _set_input_rects(win, [[0, 0, int(g.width), int(g.height)]])
            parent = win.query_tree().parent
            if parent is not None and int(parent.id) != int(self.root.id):
                pg = parent.get_geometry()
                _set_input_rects(parent, [[0, 0, int(pg.width), int(pg.height)]])
        except Exception:
            pass

    def _sync_mouse_inputs(self):
        for wid in list(self._mouse_wids):
            if wid in self.hidden:
                self._set_mouse_window_input(wid)

    def _release_mouse_window(self, wid):
        try:
            wid = int(wid)
        except Exception:
            return
        if self._resize_drag is not None and int(self._resize_drag.get("wid", -1)) == wid:
            self._end_resize(commit=False)
        if wid in self._mouse_above_wids:
            _wmctrl_state(self.display_name, wid, "remove", ["above"])
            self._mouse_above_wids.discard(wid)
            entry = self.hidden.get(wid)
            if entry is not None and entry.get("added_mouse_above"):
                entry["added_mouse_above"] = False
                _save_hidden_state(self.hidden)
        self._mouse_device_geo.pop(wid, None)
        self._mouse_rects.pop(wid, None)
        rect_dropped = self._layout_rects.pop(wid, None) is not None
        if rect_dropped:
            self._save_layout_cfg()
        if wid in self._mouse_wids:
            self._mouse_wids.remove(wid)
            self._mouse_layout_sig = None

    def _apply_mouse_targets(self, cx, cy, cw, ch):
        keys = self._ordered_parked_keys()
        if not keys:
            return False
        rects = self._effective_tv_rects(keys, cw, ch)
        layout = tuple(
            (int(wid), int(x), int(y), int(w), int(h))
            for wid, (x, y, w, h) in zip(keys, rects)
        )
        sig = (int(cx), int(cy), int(cw), int(ch), self._layout_mode, layout)
        self._mouse_wids = [int(w) for w in keys]
        self._mouse_rects = {
            int(wid): (int(x), int(y), int(w), int(h))
            for wid, (x, y, w, h) in zip(keys, rects)
        }
        if sig == self._mouse_layout_sig:
            return False
        self._mouse_layout_sig = sig
        try:
            rg = self.root.get_geometry()
            root_w, root_h = int(rg.width), int(rg.height)
        except Exception:
            root_w = root_h = 0
        for wid, x, y, w, h in layout:
            meta = self.parked.get(wid) or {}
            target = (int(cx + x), int(cy + y), int(w), int(h))
            try:
                info = self._win_info(wid)
            except Exception:
                info = None
            if meta.get("device") and wid not in self._mouse_device_geo and info:
                self._mouse_device_geo[wid] = (
                    info["x"], info["y"], info["w"], info["h"]
                )
            try:
                if not (info and (info["x"], info["y"], info["w"], info["h"]) == target):
                    _move_window(self.display_name, wid, target, root_w, root_h)
            except Exception:
                pass
            self._set_mouse_window_input(wid)
            if self.state_above not in self._state_set(wid):
                _wmctrl_state(self.display_name, wid, "add", ["above"])
                self._mouse_above_wids.add(wid)
                entry = self.hidden.get(wid)
                if entry is not None and not entry.get("added_mouse_above"):
                    entry["added_mouse_above"] = True
                    _save_hidden_state(self.hidden)
        return True

    def _min_max_size(self, wid):
        min_w, min_h, max_w, max_h = MIN_TV_W, MIN_TV_H, 0, 0
        try:
            win = self.d.create_resource_object("window", int(wid))
            hints = win.get_wm_normal_hints()
        except Exception:
            hints = None
        if hints:
            try:
                if hints.min_width:
                    min_w = max(min_w, int(hints.min_width))
                if hints.min_height:
                    min_h = max(min_h, int(hints.min_height))
                if hints.max_width and int(hints.max_width) > 0:
                    max_w = int(hints.max_width)
                if hints.max_height and int(hints.max_height) > 0:
                    max_h = int(hints.max_height)
            except Exception:
                pass
        return int(min_w), int(min_h), int(max_w), int(max_h)

    def _moveresize_client(self, wid, root_rect):
        """Move and resize one client to an exact root rectangle."""
        try:
            x, y, w, h = [int(v) for v in root_rect]
            win = self.d.create_resource_object("window", int(wid))
            msg = event.ClientMessage(
                window=win,
                client_type=self.atom_moveresize,
                data=(32, [10 | 0xF00, x, y, w, h]),
            )
            self.root.send_event(
                msg,
                event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask,
            )
            self.d.sync()
            return True
        except Exception:
            return False

    def _new_input_window(self, x, y, w, h, event_mask):
        try:
            win = self.root.create_window(
                int(x), int(y), int(w), int(h), 0, 0,
                X.InputOnly, X.CopyFromParent,
                override_redirect=True,
                event_mask=event_mask,
            )
            win.map()
            return win
        except Exception:
            return None

    def _destroy_handles_only(self):
        for win in list(self._resize_handle_wins.values()):
            try:
                win.destroy()
            except Exception:
                pass
        self._resize_handle_wins = {}
        self._resize_handles = {}
        self._resize_handle_sig = None

    def _destroy_mouse_overlay(self):
        self._destroy_handles_only()
        if self._shield_win is not None:
            try:
                self._shield_win.destroy()
            except Exception:
                pass
        self._shield_win = None
        self._shield_rect = None
        self._shield_shape_sig = None
        self._resize_drag = None
        self._popups_visible = False
        self._popup_cache = []
        self._popup_cache_frame = -1
        try:
            self.d.sync()
        except Exception:
            pass

    def _ensure_shield(self, cx, cy, cw, ch):
        rect = (int(cx), int(cy), int(cw), int(ch))
        created = False
        if self._shield_win is None:
            self._shield_win = self._new_input_window(
                rect[0], rect[1], rect[2], rect[3],
                X.ButtonPressMask | X.ButtonReleaseMask,
            )
            if self._shield_win is None:
                return False
            self._shield_rect = rect
            created = True
        elif self._shield_rect != rect:
            try:
                self._shield_win.configure(
                    x=rect[0], y=rect[1], width=rect[2], height=rect[3]
                )
                self._shield_rect = rect
            except Exception:
                pass
        if created:
            try:
                self.d.sync()
            except Exception:
                pass
        return created

    def _raise_resize_handles(self):
        if not self._resize_handle_wins or self._popups_visible:
            return
        try:
            for win in self._resize_handle_wins.values():
                win.configure(stack_mode=X.Above)
            self.d.sync()
        except Exception:
            pass

    def _ensure_handles_raised(self, ordered):
        if not self._resize_handle_wins or self._popups_visible:
            return
        try:
            children = self.root.query_tree().children
            idx = {int(child.id): i for i, child in enumerate(children)}
        except Exception:
            return
        positions = [idx.get(hid) for hid in self._resize_handle_wins]
        if any(pos is None for pos in positions):
            self._raise_resize_handles()
            return
        lowest_handle = min(positions)
        frame_ids = set()
        for wid, info in ordered or []:
            if int(wid) in self.parked:
                try:
                    frame_ids.add(int(info.get("cap_wid") or wid))
                except Exception:
                    pass
        if any(idx.get(cap, -1) > lowest_handle for cap in frame_ids):
            self._raise_resize_handles()

    def _update_mouse_overlay(self, cx, cy, cw, ch, ordered):
        if not self.mouse_on_tv or not self._mouse_rects:
            return
        self._ensure_shield(cx, cy, cw, ch)
        self._frame_popups()
        rank = {}
        for i, item in enumerate(ordered or []):
            wid = int(item[0])
            rank[wid] = i
        layout_order = [
            int(w) for w in self._ordered_parked_keys() if int(w) in self._mouse_rects
        ]
        fallback = {int(w): i for i, w in enumerate(layout_order)}
        layout_order.sort(key=lambda w: (rank.get(w, 10**9), fallback[w]))
        self._mouse_overlay_order = layout_order
        if self._resize_drag is not None:
            self._ensure_handles_raised(ordered)
            return
        rect_map = {}
        for wid in layout_order:
            rect = self._mouse_rects.get(wid)
            if rect:
                rect_map[wid] = tuple(int(v) for v in rect)
        resizable = [
            wid for wid in layout_order
            if wid in rect_map and not ((self.parked.get(wid) or {}).get("device"))
        ]
        shape_sig = (
            int(cx), int(cy), int(cw), int(ch),
            tuple((wid, rect_map[wid]) for wid in layout_order if wid in rect_map),
        )
        if self._shield_win is not None and shape_sig != self._shield_shape_sig:
            self._shield_shape_sig = shape_sig
            # Keep empty TV areas click-safe without blocking app windows.
            covers = [rect_map[w] for w in layout_order if w in rect_map]
            pieces = _subtract_rect((0, 0, cw, ch), covers)
            if pieces:
                _set_input_rects(
                    self._shield_win,
                    [[int(px), int(py), int(pw), int(ph)] for px, py, pw, ph in pieces],
                )
            else:
                _set_input_empty(self._shield_win)
        if self._popups_visible:
            if self._resize_handle_wins:
                self._destroy_handles_only()
                try:
                    self.d.sync()
                except Exception:
                    pass
            self._resize_handle_sig = None
            return
        sig = (
            int(cx), int(cy), int(cw), int(ch),
            tuple((wid, rect_map[wid]) for wid in layout_order if wid in rect_map),
            tuple(resizable),
        )
        if sig == self._resize_handle_sig:
            self._ensure_handles_raised(ordered)
            return
        self._destroy_handles_only()
        self._resize_handle_sig = sig
        for wid in resizable:
            x, y, w, h = rect_map[wid]
            idx = layout_order.index(wid)
            covers = [rect_map[k] for k in layout_order[idx + 1:] if k in rect_map]
            handles = (
                ("l", (x, y, RESIZE_EDGE, h)),
                ("r", (x + w - RESIZE_EDGE, y, RESIZE_EDGE, h)),
                ("t", (x, y, w, RESIZE_EDGE)),
                ("b", (x, y + h - RESIZE_EDGE, w, RESIZE_EDGE)),
                ("tl", (x, y, RESIZE_CORNER, RESIZE_CORNER)),
                ("tr", (x + w - RESIZE_CORNER, y, RESIZE_CORNER, RESIZE_CORNER)),
                ("bl", (x, y + h - RESIZE_CORNER, RESIZE_CORNER, RESIZE_CORNER)),
                ("br", (x + w - RESIZE_CORNER, y + h - RESIZE_CORNER,
                        RESIZE_CORNER, RESIZE_CORNER)),
            )
            for edge, (hx, hy, hw, hh) in handles:
                hx = max(0, min(int(hx), int(cw) - 1))
                hy = max(0, min(int(hy), int(ch) - 1))
                hw = max(1, min(int(hw), int(cw) - hx))
                hh = max(1, min(int(hh), int(ch) - hy))
                pieces = _subtract_rect((hx, hy, hw, hh), covers)
                hwin = self._new_input_window(
                    int(cx + hx), int(cy + hy), hw, hh,
                    X.ButtonPressMask | X.ButtonReleaseMask,
                )
                if hwin is None:
                    continue
                hid = int(hwin.id)
                if pieces:
                    rel = [
                        [int(px - hx), int(py - hy), int(pw), int(ph)]
                        for (px, py, pw, ph) in pieces
                    ]
                    _set_input_rects(hwin, rel)
                else:
                    _set_input_empty(hwin)
                self._resize_handles[hid] = (int(wid), edge)
                self._resize_handle_wins[hid] = hwin
        try:
            self.d.sync()
        except Exception:
            pass
        self._raise_resize_handles()

    def _hover_resize_target(self, cx, cy):
        if not self.mouse_on_tv or self.canvas_rect is None:
            return None
        try:
            q = self.root.query_pointer()
            rx, ry = int(q.root_x) - int(cx), int(q.root_y) - int(cy)
        except Exception:
            return None
        rects = self._mouse_rects
        order = self._mouse_overlay_order or [int(w) for w in self._ordered_parked_keys()]
        for wid in reversed(order):
            if wid not in rects:
                continue
            if (self.parked.get(wid) or {}).get("device"):
                continue
            x, y, w, h = [int(v) for v in rects[wid]]
            if not (x <= rx < x + w and y <= ry < y + h):
                continue
            dl, dr = rx - x, x + w - 1 - rx
            dt, db = ry - y, y + h - 1 - ry
            edge = None
            if dl < RESIZE_CORNER and dt < RESIZE_CORNER:
                edge = "tl"
            elif dr < RESIZE_CORNER and dt < RESIZE_CORNER:
                edge = "tr"
            elif dl < RESIZE_CORNER and db < RESIZE_CORNER:
                edge = "bl"
            elif dr < RESIZE_CORNER and db < RESIZE_CORNER:
                edge = "br"
            elif dt < RESIZE_EDGE:
                edge = "t"
            elif db < RESIZE_EDGE:
                edge = "b"
            elif dl < RESIZE_EDGE:
                edge = "l"
            elif dr < RESIZE_EDGE:
                edge = "r"
            return int(wid), (x, y, w, h), edge
        return None

    def _draw_resize_hints(self, frame):
        if not self.mouse_on_tv or frame is None:
            return frame
        if self.canvas_rect is None or not self._mouse_rects:
            return frame
        try:
            cx, cy, cw, ch = [int(v) for v in self.canvas_rect]
            draw = ImageDraw.Draw(frame)
            order = self._mouse_overlay_order or [
                int(w) for w in self._ordered_parked_keys()
            ]
            rects = self._mouse_rects
            for wid in order:
                if wid not in rects:
                    continue
                if (self.parked.get(wid) or {}).get("device"):
                    continue
                x, y, w, h = [int(v) for v in rects[wid]]
                if w < 8 or h < 8:
                    continue
                x0, y0 = max(0, x), max(0, y)
                x1, y1 = min(cw - 1, x + w - 1), min(ch - 1, y + h - 1)
                draw.rectangle([x0, y0, x1, y1], outline=(70, 115, 180), width=1)
                col = (160, 205, 255)
                length = 10
                for px, py, dx, dy in (
                    (x0, y0, 1, 1), (x1, y0, -1, 1),
                    (x0, y1, 1, -1), (x1, y1, -1, -1),
                ):
                    draw.line([(px, py), (px + dx * (length - 1), py)], fill=col, width=2)
                    draw.line([(px, py), (px, py + dy * (length - 1))], fill=col, width=2)
            hover = None
            if self._resize_drag is not None:
                wid = int(self._resize_drag["wid"])
                rect = self._resize_drag.get("rect") or rects.get(wid)
                if rect:
                    hover = (wid, tuple(int(v) for v in rect), self._resize_drag.get("edge"))
            if hover is None:
                hover = self._hover_resize_target(cx, cy)
            if hover and hover[2]:
                _wid, (x, y, w, h), edge = hover
                hx0, hy0 = max(0, x), max(0, y)
                hx1, hy1 = min(cw - 1, x + w - 1), min(ch - 1, y + h - 1)
                col = (120, 210, 255)
                if edge in ("t", "tl", "tr"):
                    draw.line([(hx0, hy0), (hx1, hy0)], fill=col, width=4)
                if edge in ("b", "bl", "br"):
                    draw.line([(hx0, hy1), (hx1, hy1)], fill=col, width=4)
                if edge in ("l", "tl", "bl"):
                    draw.line([(hx0, hy0), (hx0, hy1)], fill=col, width=4)
                if edge in ("r", "tr", "br"):
                    draw.line([(hx1, hy0), (hx1, hy1)], fill=col, width=4)
                if self._resize_drag is not None:
                    label = "%d x %d" % (int(w), int(h))
                    try:
                        q = self.root.query_pointer()
                        mx = int(q.root_x) - cx
                        my = int(q.root_y) - cy
                    except Exception:
                        mx, my = x + w // 2, y + h // 2
                    bx = max(4, min(cw - 96, mx + 14))
                    by = max(4, min(ch - 28, my + 14))
                    draw.rectangle(
                        [bx, by, bx + 88, by + 20],
                        fill=(10, 18, 32), outline=(120, 210, 255), width=1,
                    )
                    draw.text((bx + 7, by + 4), label, fill=(238, 246, 255))
        except Exception:
            pass
        return frame

    def _compute_resize_rect(self, drag, px, py, cw, ch):
        ox, oy, ow, oh = drag["orig_rect"]
        dx = int(px) - int(drag["start_px"])
        dy = int(py) - int(drag["start_py"])
        edge = drag["edge"]
        x, y, w, h = ox, oy, ow, oh
        min_w, min_h = drag["min_w"], drag["min_h"]
        max_w, max_h = drag.get("max_w") or 0, drag.get("max_h") or 0
        if edge in ("l", "tl", "bl"):
            right = ox + ow
            nx = max(0, min(ox + dx, right - min_w))
            if max_w:
                nx = max(nx, right - max_w)
            x, w = nx, right - nx
        elif edge in ("r", "tr", "br"):
            nw = max(min_w, min(ow + dx, cw - ox))
            if max_w:
                nw = min(nw, max_w)
            x, w = ox, nw
        if edge in ("t", "tl", "tr"):
            bottom = oy + oh
            ny = max(0, min(oy + dy, bottom - min_h))
            if max_h:
                ny = max(ny, bottom - max_h)
            y, h = ny, bottom - ny
        elif edge in ("b", "bl", "br"):
            nh = max(min_h, min(oh + dy, ch - oy))
            if max_h:
                nh = min(nh, max_h)
            y, h = oy, nh
        return (int(x), int(y), int(w), int(h))

    def _begin_resize(self, wid, edge, sx, sy):
        try:
            wid = int(wid)
        except Exception:
            return
        if (self.parked.get(wid) or {}).get("device"):
            return
        rect = self._mouse_rects.get(wid)
        if not rect:
            return
        min_w, min_h, max_w, max_h = self._min_max_size(wid)
        self._resize_drag = {
            "wid": wid,
            "edge": edge,
            "start_px": int(sx),
            "start_py": int(sy),
            "orig_rect": tuple(int(v) for v in rect),
            "rect": tuple(int(v) for v in rect),
            "min_w": int(min_w),
            "min_h": int(min_h),
            "max_w": int(max_w),
            "max_h": int(max_h),
            "last_root_rect": None,
        }

    def _apply_drag_rect(self, drag, rect, cx, cy):
        wid = int(drag["wid"])
        drag["rect"] = tuple(int(v) for v in rect)
        self._mouse_rects[wid] = tuple(int(v) for v in rect)
        root_rect = (
            int(cx + rect[0]), int(cy + rect[1]), int(rect[2]), int(rect[3])
        )
        if drag.get("last_root_rect") != root_rect:
            drag["last_root_rect"] = root_rect
            self._moveresize_client(wid, root_rect)

    def _update_resize_drag(self, cx, cy, cw, ch):
        drag = self._resize_drag
        if drag is None:
            return False
        try:
            q = self.root.query_pointer()
            px, py, mask = int(q.root_x), int(q.root_y), int(q.mask)
        except Exception:
            return False
        if not (mask & X.Button1Mask):
            self._end_resize(commit=True, px=px, py=py)
            return True
        rect = self._compute_resize_rect(drag, px, py, cw, ch)
        if rect == tuple(drag.get("rect") or ()):
            return False
        self._apply_drag_rect(drag, rect, cx, cy)
        return True

    def _end_resize(self, commit, px=None, py=None):
        drag = self._resize_drag
        if drag is None:
            return
        self._resize_drag = None
        wid = int(drag["wid"])
        rect = tuple(int(v) for v in (drag.get("rect") or drag["orig_rect"]))
        cx, cy = 0, 0
        cw, ch = 0, 0
        if self.canvas_rect is not None:
            cx, cy, cw, ch = [int(v) for v in self.canvas_rect]
        if commit and px is not None and py is not None and cw > 0 and ch > 0:
            rect = self._compute_resize_rect(drag, px, py, cw, ch)
        if not commit:
            rect = tuple(int(v) for v in drag["orig_rect"])
        self._mouse_rects[wid] = rect
        root_rect = (
            int(cx + rect[0]), int(cy + rect[1]), int(rect[2]), int(rect[3])
        )
        self._moveresize_client(wid, root_rect)
        if commit and wid in self.parked and not (self.parked.get(wid) or {}).get("device"):
            match = False
            deadline = time.monotonic() + 0.14
            while time.monotonic() < deadline:
                try:
                    info = self._win_info(wid)
                except Exception:
                    info = None
                if info and (info["x"], info["y"], info["w"], info["h"]) == root_rect:
                    match = True
                    break
                time.sleep(0.015)
            if not match:
                try:
                    rg = self.root.get_geometry()
                    _move_window(
                        self.display_name, wid, root_rect,
                        int(rg.width), int(rg.height),
                    )
                except Exception:
                    pass
                try:
                    info = self._win_info(wid)
                except Exception:
                    info = None
                if info and cw > 0 and ch > 0:
                    actual_root = (info["x"], info["y"], info["w"], info["h"])
                    if actual_root != root_rect:
                        # The window manager or app enforced another size or
                        # position. Show and save what the window really has.
                        rect = _clamp_tv_rect(
                            (actual_root[0] - cx, actual_root[1] - cy,
                             actual_root[2], actual_root[3]),
                            cw, ch,
                        )
                        self._mouse_rects[wid] = rect
                        root_rect = (
                            int(cx + rect[0]), int(cy + rect[1]),
                            int(rect[2]), int(rect[3]),
                        )
                        if actual_root != root_rect:
                            try:
                                rg = self.root.get_geometry()
                                _move_window(
                                    self.display_name, wid, root_rect,
                                    int(rg.width), int(rg.height),
                                )
                            except Exception:
                                pass
            self._layout_rects[wid] = [int(v) for v in rect]
            self._save_layout_cfg()
            self._layout_sig = None
            self._mouse_layout_sig = None
        else:
            self._mouse_layout_sig = None
        try:
            self._set_mouse_window_input(wid)
        except Exception:
            pass
        self._resize_handle_sig = None
        if self.mouse_on_tv:
            try:
                self.d.sync()
            except Exception:
                pass

    def _enter_mouse_mode(self, cx, cy, cw, ch):
        if self.mouse_on_tv:
            return
        if not self._ordered_parked_keys():
            _save_mouse_state(False)
            return
        self._mouse_prev_xy = self._mouse_xy()
        self._mouse_prev_active = self._active_wid()
        self.mouse_on_tv = True
        self._mouse_layout_sig = None
        self._mouse_wids = []
        self._ptr_down = False
        self._press_geoms = {}
        self._press_wid = 0
        self._press_inside_tray = False
        self._esc_prev_down = self._esc_down()
        _save_mouse_state(True)
        self._apply_mouse_targets(cx, cy, cw, ch)
        self._sync_mouse_inputs()
        rects = [self._mouse_rects.get(int(wid)) for wid in self._mouse_wids]
        rects = [r for r in rects if r]
        if rects:
            fx, fy, fw, fh = rects[0]
            self._warp_pointer(cx + fx + fw // 2, cy + fy + fh // 2)
        else:
            self._warp_pointer(cx + cw // 2, cy + ch // 2)
        self._hide_laptop_cursor(True)
        self._grab_escape(True)
        self._make_barriers(cx, cy, cw, ch)
        try:
            self.root.change_attributes(event_mask=X.SubstructureNotifyMask)
            self.d.sync()
        except Exception:
            pass

    def _exit_mouse_mode(self):
        try:
            self.root.change_attributes(event_mask=0)
            while self.d.pending_events():
                self.d.next_event()
            self.d.sync()
        except Exception:
            pass
        if self._resize_drag is not None:
            self._end_resize(commit=False)
        self._destroy_mouse_overlay()
        was_on = self.mouse_on_tv
        self._close_barriers()
        if was_on:
            self._grab_escape(False)
            self._hide_laptop_cursor(False)
        for wid in list(self._tv_popup_hidden):
            self._restore_popup_opacity(wid)
        above = list(self._mouse_above_wids)
        self._mouse_above_wids.clear()
        for wid in above:
            _wmctrl_state(self.display_name, int(wid), "remove", ["above"])
            entry = self.hidden.get(int(wid))
            if entry is not None and entry.get("added_mouse_above"):
                entry["added_mouse_above"] = False
        if above:
            _save_hidden_state(self.hidden)
        if was_on and self._mouse_device_geo:
            try:
                rg = self.root.get_geometry()
                root_w, root_h = int(rg.width), int(rg.height)
            except Exception:
                root_w = root_h = 0
            for wid, geom in list(self._mouse_device_geo.items()):
                meta = self.parked.get(int(wid))
                if meta is None or not meta.get("device") or int(wid) not in self.hidden:
                    continue
                try:
                    _move_window(
                        self.display_name, int(wid),
                        tuple(int(v) for v in geom), root_w, root_h,
                    )
                except Exception:
                    pass
        self._mouse_device_geo = {}
        for wid in list(self.hidden):
            try:
                win = self.d.create_resource_object("window", int(wid))
                self._reshape_hidden(win, int(wid))
            except Exception:
                pass
        self.mouse_on_tv = False
        self._mouse_wids = []
        self._mouse_rects = {}
        self._mouse_overlay_order = []
        self._mouse_layout_sig = None
        self._layout_sig = None
        if was_on:
            prev = int(self._mouse_prev_active or 0)
            restored = False
            if prev and prev not in self.parked and prev != self.canvas_wid:
                try:
                    info = self._win_info(prev)
                    if info and info["viewable"] and self.state_hidden not in self._state_set(prev):
                        _wmctrl_activate(self.display_name, prev)
                        for _ in range(6):
                            time.sleep(0.02)
                            if self._focused_on(prev):
                                restored = True
                                break
                        if not restored:
                            _focus_window(self.display_name, prev)
                            restored = True
                except Exception:
                    restored = False
            if not restored:
                for wid in list(self.parked):
                    if self._focused_on(wid):
                        self._defocus_if_needed(wid)
            if self._mouse_prev_xy is not None:
                self._warp_pointer(self._mouse_prev_xy[0], self._mouse_prev_xy[1])
        self._mouse_prev_xy = None
        self._mouse_prev_active = 0
        _save_mouse_state(False)

    def _restore_popup_opacity(self, wid):
        try:
            wid = int(wid)
        except Exception:
            return
        if wid not in self._tv_popup_hidden:
            return
        orig = self._tv_popup_hidden.pop(wid)
        try:
            win = self.d.create_resource_object("window", wid)
            if orig is None:
                win.delete_property(self.atom_opacity)
            else:
                win.change_property(self.atom_opacity, 6, 32, [int(orig)])
            self.d.sync()
        except Exception:
            pass

    def _tv_popup_identity(self):
        wids = {int(w) for w in self.parked}
        pids = set()
        classes = set()
        for wid in list(wids):
            try:
                win = self.d.create_resource_object("window", int(wid))
                prop = win.get_full_property(self.atom_pid, X.AnyPropertyType)
                if prop and prop.value:
                    pids.add(int(prop.value[0]))
                cls = win.get_wm_class()
                if cls:
                    classes.add(tuple(cls))
            except Exception:
                pass
        return wids, pids, classes

    def _frame_popups(self):
        if self._popup_cache_frame == self._frame_no:
            return self._popup_cache
        popups = self._tv_popup_windows() if self.mouse_on_tv else []
        self._popup_cache = popups
        self._popup_cache_frame = self._frame_no
        self._popups_visible = bool(popups)
        return popups

    def _tv_popup_windows(self):
        """Return TV-app popups (menus, tooltips) overlapping the TV frame."""
        if not self.parked or self.canvas_rect is None:
            return []
        cx, cy, cw, ch = self.canvas_rect
        parked_ids, parked_pids, parked_classes = self._tv_popup_identity()
        ident_sig = (
            tuple(sorted(parked_ids)),
            tuple(sorted(parked_pids)),
            tuple(sorted(parked_classes)),
        )
        if ident_sig != self._popup_identity_sig:
            self._popup_identity_sig = ident_sig
            self._popup_meta_cache = {}
        own_ids = {int(w) for w in self._resize_handle_wins}
        if self._shield_win is not None:
            own_ids.add(int(self._shield_win.id))
        found = []
        try:
            children = self.root.query_tree().children
        except Exception:
            return []
        if self._frame_no % 60 == 0:
            # Safety sweep in case an X map event was missed.
            self._popup_meta_cache = {
                wid: val for wid, val in self._popup_meta_cache.items()
                if val != "unmapped"
            }
        alive = set()
        for win in children:
            try:
                wid = int(win.id)
            except Exception:
                continue
            alive.add(wid)
            if wid == self.canvas_wid or wid in parked_ids or wid in own_ids or wid == int(self.root.id):
                continue
            if self._popup_meta_cache.get(wid) in ("nonmatch", "unmapped"):
                continue
            try:
                attrs = win.get_attributes()
                if attrs.map_state != X.IsViewable:
                    self._popup_meta_cache[wid] = "unmapped"
                    continue
                g = win.get_geometry()
                w, h = int(g.width), int(g.height)
                if w < 2 or h < 2:
                    self._popup_meta_cache[wid] = "nonmatch"
                    continue
                typ = win.get_full_property(self.atom_type, X.AnyPropertyType)
                types = set(typ.value) if (typ and typ.value) else set()
                if not (attrs.override_redirect or (types & self.skip_types)):
                    self._popup_meta_cache[wid] = "nonmatch"
                    continue
                tf = win.get_full_property(self.atom_transient, X.AnyPropertyType)
                tfor = int(tf.value[0]) if (tf and tf.value) else 0
                prop = win.get_full_property(self.atom_pid, X.AnyPropertyType)
                pid = int(prop.value[0]) if (prop and prop.value) else 0
                cls = win.get_wm_class()
                match = (
                    (tfor and tfor in parked_ids)
                    or (pid and pid in parked_pids)
                    or (cls and tuple(cls) in parked_classes)
                )
                if not match:
                    self._popup_meta_cache[wid] = "nonmatch"
                    continue
                p = win.translate_coords(self.root, 0, 0)
                x, y = int(-p.x), int(-p.y)
                if x + w <= cx or x >= cx + cw or y + h <= cy or y >= cy + ch:
                    continue
                # Keep menus inside the TV frame, like a screen edge.
                if w <= cw:
                    nx = max(int(cx), min(int(x), int(cx + cw - w)))
                    if nx != x:
                        try:
                            win.configure(x=int(nx))
                            self.d.sync()
                            x = int(nx)
                        except Exception:
                            pass
                if h <= ch:
                    ny = max(int(cy), min(int(y), int(cy + ch - h)))
                    if ny != y:
                        try:
                            win.configure(y=int(ny))
                            self.d.sync()
                            y = int(ny)
                        except Exception:
                            pass
                found.append((win, wid, x, y, w, h))
            except Exception:
                self._popup_meta_cache.pop(wid, None)
                continue
        if any(wid not in alive for wid in self._popup_meta_cache):
            self._popup_meta_cache = {
                wid: val for wid, val in self._popup_meta_cache.items() if wid in alive
            }
        return found

    def _compose_tv_popups(self, frame):
        if self.canvas_rect is None:
            self._popups_visible = False
            return frame
        cx, cy, cw, ch = self.canvas_rect
        popups = self._frame_popups()
        seen = set()
        for win, wid, x, y, w, h in popups:
            seen.add(wid)
            if wid not in self._tv_popup_hidden:
                try:
                    prop = win.get_full_property(self.atom_opacity, X.AnyPropertyType)
                    orig = int(prop.value[0]) if (prop and prop.value) else None
                    win.change_property(self.atom_opacity, 6, 32, [0])
                    self.d.sync()
                    self._tv_popup_hidden[wid] = orig
                except Exception:
                    pass
            try:
                cap_wid, off_x, off_y = self._capture_target(win)
                im = self._grab(cap_wid, off_x, off_y, w, h)
            except Exception:
                continue
            if im is None:
                continue
            rx, ry = x - cx, y - cy
            left = max(0, -rx)
            top = max(0, -ry)
            right = min(w, frame.width - rx)
            bottom = min(h, frame.height - ry)
            if right > left and bottom > top:
                frame.paste(
                    im.crop((left, top, right, bottom)),
                    (rx + left, ry + top),
                )
        for wid in list(self._tv_popup_hidden):
            if wid not in seen:
                self._restore_popup_opacity(wid)
        return frame

    def _finish_tv_frame(self, frame):
        if self.mouse_on_tv:
            try:
                frame = self._draw_resize_hints(frame)
            except Exception:
                pass
            try:
                frame = self._compose_tv_popups(frame)
            except Exception:
                pass
        return self._draw_mouse_cursor(frame)

    def _draw_mouse_cursor(self, frame):
        if not self.mouse_on_tv or frame is None:
            return frame
        try:
            q = self.root.query_pointer()
            px, py = int(q.root_x), int(q.root_y)
            if self.canvas_rect is None:
                return frame
            cx, cy, cw, ch = self.canvas_rect
            if self._mouse_cursor is None:
                self._mouse_cursor = _make_tv_cursor()
            cur = self._mouse_cursor
            if cur is None:
                return frame
            rel_x = max(0, min(cw - 1, px - cx))
            rel_y = max(0, min(ch - 1, py - cy))
            dx = max(0, min(max(0, frame.width - cur.width), rel_x - 2))
            dy = max(0, min(max(0, frame.height - cur.height), rel_y - 2))
            frame.paste(cur, (dx, dy), cur)
        except Exception:
            pass
        return frame

    def _resize_hidden_window(self, wid, tw, th, env):
        """Resize one hidden window to its cell; return (done, changed)."""
        meta = self.parked.get(wid)
        if meta is None:
            return True, False
        try:
            win = self.d.create_resource_object("window", wid)
            flags = self._maximized_flags(wid)
            if flags:
                # A maximized window ignores resize requests. Remove the
                # state while hidden and keep it for unpark and crash recovery.
                _wmctrl_state(self.display_name, wid, "remove", flags)
                meta["restore_max"] = sorted(
                    set(meta.get("restore_max") or []) | set(flags)
                )
                self._parked_dirty = True
                hentry = self.hidden.get(wid)
                if hentry is not None:
                    hentry["restore_max"] = sorted(
                        set(hentry.get("restore_max") or []) | set(flags)
                    )
                    _save_hidden_state(self.hidden)
                time.sleep(0.05)
            try:
                hints = win.get_wm_normal_hints()
                min_w = max(0, int(hints.min_width or 0)) if hints else 0
                min_h = max(0, int(hints.min_height or 0)) if hints else 0
            except Exception:
                min_w = min_h = 0
            # Accept a real app minimum size; cover-crop fills the rest.
            want_w, want_h = max(int(tw), min_w), max(int(th), min_h)
            g = win.get_geometry()
            cur = (int(g.width), int(g.height))
            if cur == (want_w, want_h):
                if flags:
                    self._reshape_hidden(win, wid)
                return True, False
            start = cur
            for _ in range(4):
                subprocess.run(
                    ["xdotool", "windowsize", str(wid), str(want_w), str(want_h)],
                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=1.5,
                )
                self.d.sync()
                time.sleep(0.07)
                try:
                    g = win.get_geometry()
                    cur = (int(g.width), int(g.height))
                except Exception:
                    break
                if cur == (want_w, want_h):
                    break
            # A resize can reset the X input shape. Make it click-through again.
            self._reshape_hidden(win, wid)
            return cur == (want_w, want_h), cur != start
        except Exception:
            return False, False

    def _refresh_layout_cfg(self):
        try:
            st = os.stat(LAYOUT_FILE)
            key = (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            key = None
        if key == self._layout_cfg_key:
            return
        self._layout_cfg_key = key
        mode = "auto"
        order = []
        rects = {}
        if key is not None:
            data = _load_json(LAYOUT_FILE) or {}
            raw_mode = str(data.get("mode") or "auto").lower()
            if raw_mode in LAYOUT_MODES:
                mode = raw_mode
            for raw in data.get("order") or []:
                try:
                    wid = int(raw)
                except Exception:
                    continue
                if wid not in order:
                    order.append(wid)
            raw_rects = data.get("rects")
            if isinstance(raw_rects, dict):
                for raw_wid, raw_rect in raw_rects.items():
                    try:
                        wid = int(raw_wid)
                    except Exception:
                        continue
                    if not isinstance(raw_rect, (list, tuple)) or len(raw_rect) != 4:
                        continue
                    try:
                        rect = [int(v) for v in raw_rect]
                    except Exception:
                        continue
                    if rect[2] > 0 and rect[3] > 0:
                        rects[wid] = rect
        self._layout_mode = mode
        self._layout_order = order
        self._layout_rects = rects
        self._layout_sig = None
        self._mouse_layout_sig = None

    def _save_layout_cfg(self):
        rects = {}
        for raw_wid, raw_rect in self._layout_rects.items():
            try:
                wid = int(raw_wid)
                rect = [int(v) for v in raw_rect]
            except Exception:
                continue
            meta = self.parked.get(wid) or {}
            if wid in self.parked and not meta.get("device"):
                rects[str(wid)] = rect
        data = {"mode": self._layout_mode, "order": list(self._layout_order)}
        if rects:
            data["rects"] = rects
        if _write_json_atomic(LAYOUT_FILE, data):
            try:
                st = os.stat(LAYOUT_FILE)
                self._layout_cfg_key = (int(st.st_mtime_ns), int(st.st_size))
            except OSError:
                self._layout_cfg_key = "unset"

    def _effective_tv_rects(self, keys, cw, ch):
        cells = tv_layout_cells(cw, ch, len(keys), self._layout_mode)
        rects = []
        for wid, cell in zip(keys, cells):
            meta = self.parked.get(int(wid)) or {}
            custom = self._layout_rects.get(int(wid)) if not meta.get("device") else None
            if custom:
                rects.append(_clamp_tv_rect(custom, cw, ch))
            else:
                x, y, w, h = cell
                rects.append((int(x), int(y), int(w), int(h)))
        return rects

    def _ordered_parked_keys(self):
        self._refresh_layout_cfg()
        keys = [int(w) for w in self.parked]
        if not self._layout_order:
            return keys
        wanted = set(self._layout_order)
        ordered = [wid for wid in self._layout_order if wid in keys]
        ordered.extend(wid for wid in keys if wid not in wanted)
        return ordered

    def _apply_tv_layout(self, cw, ch):
        """Resize hidden parked windows so each one fills its TV rectangle."""
        keys = self._ordered_parked_keys()
        rects = self._effective_tv_rects(keys, cw, ch)
        targets = []
        for wid, (_x, _y, w, h) in zip(keys, rects):
            meta = self.parked.get(wid) or {}
            if meta.get("device"):
                continue
            targets.append((int(wid), int(w), int(h)))
        sig = (self._layout_mode, tuple(sorted(targets)))
        if sig != self._layout_sig:
            self._layout_sig = sig
            self._layout_pending = {wid: (w, h) for wid, w, h in targets}
            self._layout_tries = {}
            self._layout_retry_at = 0.0
        if not self._layout_pending:
            return False
        now = time.monotonic()
        if now < self._layout_retry_at:
            return False
        # Short retry delay so a temporary WM rejection does not leave a
        # window stuck at the wrong size until the layout changes.
        self._layout_retry_at = now + 0.75
        changed = False
        env = _hidden_env(self.display_name)
        for wid, (tw, th) in list(self._layout_pending.items()):
            if wid not in self.parked:
                self._layout_pending.pop(wid, None)
                self._layout_tries.pop(wid, None)
                continue
            done, moved = self._resize_hidden_window(wid, tw, th, env)
            changed = changed or moved
            tries = self._layout_tries.get(wid, 0) + 1
            # Retry a few times, then let cover-crop fill the cell if the window
            # cannot reach the target size for a non-minimum-size reason.
            if done or tries >= 5:
                self._layout_pending.pop(wid, None)
                self._layout_tries.pop(wid, None)
            else:
                self._layout_tries[wid] = tries
        return changed

    def _compose_stage(self, cw, ch, infos, on_screen, ordered=None):
        if on_screen and self.canvas_cap is not None:
            cap_wid, off_x, off_y = self.canvas_cap
            try:
                self.last_bg = self._grab(cap_wid, off_x, off_y, cw, ch)
            except Exception:
                pass
        keys = self._ordered_parked_keys()
        items = []
        for wid in keys:
            info = infos.get(wid)
            im = None
            if info and info["viewable"]:
                try:
                    im = self._grab(
                        info["cap_wid"], info["off_x"], info["off_y"], info["w"], info["h"]
                    )
                except Exception:
                    im = self.cache.get(wid)
            else:
                im = self.cache.get(wid)
            if im is not None:
                self.cache[wid] = im
            items.append(im)
        bg = self.last_bg if (self.last_bg is not None and self.last_bg.size == (cw, ch)) else None
        if not any(im is not None for im in items):
            if bg is not None:
                frame = bg.copy()
            else:
                frame = Image.new("RGB", (cw, ch), (8, 10, 14))
            return self._finish_tv_frame(frame)
        # Parked windows fill their TV rectangle. Cover-crop ensures no bars
        # remain even if an app refuses the exact rectangle size. A missing
        # capture keeps its slot so other windows stay in place.
        frame = bg.copy() if bg is not None else Image.new("RGB", (cw, ch), (8, 10, 14))
        if self.mouse_on_tv and self._mouse_rects:
            base = self._effective_tv_rects(keys, cw, ch)
            rects = [
                tuple(int(v) for v in self._mouse_rects.get(int(wid), base[i]))
                for i, wid in enumerate(keys)
            ]
        else:
            rects = self._effective_tv_rects(keys, cw, ch)
        entries = list(zip(keys, items, rects))
        if self.mouse_on_tv and ordered:
            rank = {int(wid): i for i, (wid, _info) in enumerate(ordered)}
            entries.sort(key=lambda e: rank.get(int(e[0]), 10**9))
        for _wid, im, (x, y, w, h) in entries:
            if im is None:
                continue
            iw, ih = im.size
            if iw <= 0 or ih <= 0 or w <= 0 or h <= 0:
                continue
            scale = max(w / float(iw), h / float(ih))
            nw = max(w, int(round(iw * scale)))
            nh = max(h, int(round(ih * scale)))
            if (nw, nh) != (iw, ih):
                im = im.resize((nw, nh), Image.BILINEAR)
            if (nw, nh) != (w, h):
                left = (nw - w) // 2
                top = (nh - h) // 2
                im = im.crop((left, top, left + w, top + h))
            frame.paste(im, (x, y))
        return self._finish_tv_frame(frame)

    def _hide_window(self, wid):
        wid = int(wid)
        if wid in self.hidden:
            return
        entry = None
        try:
            win = self.d.create_resource_object("window", wid)
            g = win.get_geometry()
            parent = win.query_tree().parent
            parent_id = int(parent.id) if (parent is not None and int(parent.id) != int(self.root.id)) else 0
            meta = self.parked.get(wid) or {}
            entry = {
                "parent": parent_id,
                "client_geom": [int(g.width), int(g.height)],
                "restore_geom": list(meta.get("restore_geom") or []),
                "restore_max": list(meta.get("restore_max") or []),
                "client_rects": _get_input_rects(win),
                "parent_rects": _get_input_rects(parent) if parent_id else None,
            }
            op_prop = win.get_full_property(self.atom_opacity, X.AnyPropertyType)
            entry["opacity"] = int(op_prop.value[0]) if (op_prop and op_prop.value) else None
            if parent_id:
                try:
                    pg = parent.get_geometry()
                    entry["parent_geom"] = [int(pg.width), int(pg.height)]
                except Exception:
                    pass
            states = self._state_set(wid)
            added = []
            if self.state_skip_taskbar not in states:
                added.append("skip_taskbar")
            if self.state_skip_pager not in states:
                added.append("skip_pager")
            entry["added_flags"] = added
            # Hand keyboard focus to a visible window before hiding this one.
            self._defocus_if_needed(wid)
            win.change_property(self.atom_opacity, 6, 32, [0])
            _set_input_empty(win)
            if parent_id:
                try:
                    _set_input_empty(parent)
                except Exception:
                    pass
            self.d.sync()
            self.hidden[wid] = entry
            _wmctrl_state(self.display_name, wid, "add", added)
            _save_hidden_state(self.hidden)
        except Exception:
            # Never leave a window changed without tracking it for restore.
            if entry is not None:
                try:
                    _restore_one(self.d, wid, entry, self.display_name)
                    self.d.sync()
                except Exception:
                    pass
            self.hidden.pop(wid, None)
            _save_hidden_state(self.hidden)

    def _restore_hidden(self, on_screen=None):
        if not self.hidden:
            return
        restored = []
        for wid in list(self.hidden):
            entry = self.hidden.pop(int(wid), None)
            if entry is None:
                continue
            try:
                _restore_one(self.d, wid, entry, self.display_name)
                self.d.sync()
                restored.append(int(wid))
            except Exception:
                pass
        self.hidden = {}
        _save_hidden_state({})
        if on_screen is None:
            on_screen = self._canvas_on_screen()
        if restored and on_screen:
            for wid in restored:
                try:
                    win = self.d.create_resource_object("window", wid)
                    win.configure(stack_mode=X.Above)
                    self.d.sync()
                except Exception:
                    pass

    def compose(self):
        rect = self._current_rect()
        if rect is None:
            raise RuntimeError("canvas window not found")
        cx, cy, cw, ch = rect
        self._frame_no += 1
        self._refresh_tray()
        on_screen = self._canvas_on_screen()
        self._process_unpark_commands()
        ordered, infos = self._poll()
        self._process_park_commands(infos)
        if self._frame_no % 30 == 0:
            self._refresh_parked_titles()
        if not self.mouse_on_tv:
            self._track_pointer_drop(infos)
            self._detect_parking(ordered, infos)
        for wid in list(self.parked):
            if wid not in self.hidden:
                self._hide_window(wid)
            elif not self.mouse_on_tv and self._focused_on(wid):
                # A window can get focus from the window manager right after it
                # is mapped; never leave keyboard focus on a parked window.
                self._defocus_if_needed(wid)
        # The window manager can reset a window's input shape after a late
        # unmaximize or configure event. Reapply click-through once a second.
        now_ts = time.monotonic()
        if self.hidden and not self.mouse_on_tv and now_ts >= self._reshape_at:
            for wid in list(self.hidden):
                try:
                    win = self.d.create_resource_object("window", wid)
                    self._reshape_hidden(win, wid)
                except Exception:
                    pass
            self._reshape_at = now_ts + 1.0
        if not self.mouse_on_tv and self._apply_tv_layout(cw, ch):
            # Refresh window sizes before grabbing the frame.
            time.sleep(0.06)
            ordered, infos = self._poll()
        mouse_action = self._process_mouse_commands()
        if mouse_action == "tv" and not self.mouse_on_tv:
            self._enter_mouse_mode(cx, cy, cw, ch)
        elif mouse_action == "laptop" and self.mouse_on_tv:
            self._exit_mouse_mode()
        if self.mouse_on_tv:
            if not self._ordered_parked_keys():
                self._exit_mouse_mode()
            else:
                if self._resize_drag is None and self._apply_mouse_targets(cx, cy, cw, ch):
                    self._hide_laptop_cursor(True)
                self._sync_mouse_inputs()
                esc_now = self._poll_mouse_events()
                if esc_now:
                    if self._resize_drag is not None:
                        self._end_resize(commit=False)
                    self._exit_mouse_mode()
                else:
                    if self._resize_drag is not None:
                        self._update_resize_drag(cx, cy, cw, ch)
                    self._clamp_mouse_pointer(cx, cy, cw, ch)
                    self._update_mouse_overlay(cx, cy, cw, ch, ordered)
        self._save_parked()
        return self._compose_stage(cw, ch, infos, on_screen, ordered)

    def feed(self, proc, should_stop):
        """Write raw RGB frames to the ffmpeg process until stopped."""
        stdin = proc.stdin
        period = 1.0 / self.fps
        next_ts = time.monotonic()
        fallback = None
        try:
            while not should_stop() and proc.poll() is None:
                try:
                    frame = self.compose()
                    fallback = frame
                    data = frame.tobytes()
                except Exception:
                    if fallback is None and self.canvas_rect:
                        fallback = Image.new(
                            "RGB",
                            (self.canvas_rect[2], self.canvas_rect[3]),
                            (8, 10, 14),
                        )
                    data = fallback.tobytes() if fallback is not None else b""
                if not data:
                    time.sleep(period)
                    continue
                try:
                    stdin.write(data)
                    stdin.flush()
                except Exception:
                    break
                next_ts += period
                delay = next_ts - time.monotonic()
                if delay > 0:
                    time.sleep(min(delay, period))
                else:
                    next_ts = time.monotonic()
        finally:
            try:
                self._exit_mouse_mode()
            except Exception:
                pass
            # Put every TV window back on the laptop at its original spot when
            # the TV stream stops or restarts.
            try:
                for wid in list(self.parked):
                    meta = self.parked.get(wid)
                    if meta is not None:
                        try:
                            self._unpark(wid, meta)
                        except Exception:
                            pass
            except Exception:
                pass
            try:
                self._restore_hidden()
            except Exception:
                pass
            try:
                self.parked.clear()
                _save_parked_state([])
                for p in (UNPARK_FILE, PARK_FILE, MOUSE_FILE):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            except Exception:
                pass
            try:
                stdin.close()
            except Exception:
                pass
            try:
                self.d.close()
            except Exception:
                pass
