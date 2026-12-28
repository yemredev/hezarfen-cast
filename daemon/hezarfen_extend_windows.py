"""Keeps windows on the virtual monitor when they are maximized, made fullscreen or opened there.

Deepin's KWin does not know the virtual monitor and sends such windows to a physical one.
"""

import ctypes as c
import subprocess

_STATE = "_NET_WM_STATE"


def contains(area, x, y):
    return area[0] <= x < area[0] + area[2] and area[1] <= y < area[1] + area[3]


def centered(area, rect):
    ax, ay, aw, ah = area
    w, h = min(rect[2], aw), min(rect[3], ah)
    return ax + (aw - w) // 2, ay + (ah - h) // 2, w, h


def maximize_target(area, home, previous):
    """Maximizing a window that already fills the area restores it, like the real button does."""
    return previous if home == area and previous else area


class WindowKeeper:
    def __init__(self, area, screen, mouse):
        from gi.repository import Gdk  # here so that the functions above work without GTK

        self.gdk = Gdk
        self.area, self.screen, self.mouse = area, screen, mouse
        self.root = screen.get_root_window()
        self.home = {}  # xid: last normal frame on the virtual monitor
        self.previous = {}  # xid: frame before the window filled the virtual monitor
        self.goal = {}  # xid: (frame to reach, fullscreen, tries left)
        self.seen = {w.get_xid() for w in screen.get_window_stack() or ()}
        x = self.x = c.CDLL("libX11.so.6")
        x.XOpenDisplay.restype = c.c_void_p
        x.XOpenDisplay.argtypes = [c.c_char_p]
        x.XInternAtom.restype = c.c_ulong
        x.XInternAtom.argtypes = [c.c_void_p, c.c_char_p, c.c_int]
        x.XFree.argtypes = [c.c_void_p]
        x.XGetWindowProperty.argtypes = [
            c.c_void_p, c.c_ulong, c.c_ulong, c.c_long, c.c_long, c.c_int, c.c_ulong,
            c.POINTER(c.c_ulong), c.POINTER(c.c_int), c.POINTER(c.c_ulong), c.POINTER(c.c_ulong),
            c.POINTER(c.POINTER(c.c_ulong)),
        ]
        self.d = x.XOpenDisplay(None)
        if not self.d:
            raise OSError("no X display")
        names = ("_FULLSCREEN", "_MAXIMIZED_VERT", "_MAXIMIZED_HORZ", "_SKIP_TASKBAR")
        self.states = {x.XInternAtom(self.d, (_STATE + n).encode(), 0): n for n in names}
        self.state_atom = x.XInternAtom(self.d, _STATE.encode(), 0)
        self.shadow_atom = x.XInternAtom(self.d, b"_GTK_FRAME_EXTENTS", 0)

    def _property(self, xid, atom):
        kind, fmt, n, rest, data = c.c_ulong(), c.c_int(), c.c_ulong(), c.c_ulong(), c.POINTER(c.c_ulong)()
        failed = self.x.XGetWindowProperty(
            self.d, xid, atom, 0, 64, 0, 0, c.byref(kind), c.byref(fmt), c.byref(n), c.byref(rest), c.byref(data),
        )
        values = data[: n.value] if not failed and data else []
        if data:
            self.x.XFree(data)
        return values

    def _shadow(self, xid):
        """Left, right, top, bottom of the invisible border of windows that draw their own title bar."""
        values = self._property(xid, self.shadow_atom)
        return values if len(values) == 4 else (0, 0, 0, 0)

    def _place(self, w, rect):
        # wmctrl takes the position of the frame but the size of the client.
        f, (_x, _y, cw, ch) = w.get_frame_extents(), w.get_geometry()
        left, right, top, bottom = self._shadow(w.get_xid())
        x, y, width, height = rect
        geometry = (
            x - left, y - top,
            width + left + right - (f.width - cw), height + top + bottom - (f.height - ch),
        )
        subprocess.call(["wmctrl", "-i", "-r", hex(w.get_xid()), "-e", "0,%d,%d,%d,%d" % geometry])

    def tick(self):
        _w, px, py, mask = self.root.get_device_position(self.mouse)
        if not mask & self.gdk.ModifierType.BUTTON1_MASK:
            self.gdk.error_trap_push()  # windows can close at any moment
            for w in self.screen.get_window_stack() or ():
                self._check(w, contains(self.area, px, py))
            self.gdk.error_trap_pop()
        return True

    def _check(self, w, pointer_here):
        xid = w.get_xid()
        opened_here = xid not in self.seen and pointer_here
        self.seen.add(xid)
        f, (left, right, top, bottom) = w.get_frame_extents(), self._shadow(xid)
        frame = (f.x + left, f.y + top, f.width - left - right, f.height - top - bottom)
        states = {self.states.get(atom) for atom in self._property(xid, self.state_atom)}
        fullscreen = "_FULLSCREEN" in states
        maximized = not fullscreen and bool(states & {"_MAXIMIZED_VERT", "_MAXIMIZED_HORZ"})

        rect, was_fullscreen, tries = self.goal.pop(xid, (None, None, 0))
        if tries and frame != rect and fullscreen == was_fullscreen:
            # KWin and the app need a moment to drop the maximized state and its borders.
            self.goal[xid] = (rect, fullscreen, tries - 1)
            self._place(w, rect)
            return
        if contains(self.area, frame[0] + frame[2] // 2, frame[1] + frame[3] // 2):
            if not fullscreen and not maximized:
                if frame == self.area and self.home.get(xid, frame) != frame:
                    self.previous[xid] = self.home[xid]
                self.home[xid] = frame
            return
        if opened_here and "_SKIP_TASKBAR" not in states and w.get_type_hint() in (
            self.gdk.WindowTypeHint.NORMAL, self.gdk.WindowTypeHint.DIALOG,
        ):
            self.home[xid] = rect = centered(self.area, frame)
        if xid not in self.home:
            return
        if fullscreen:
            rect = self.area
        elif maximized:
            subprocess.call(["wmctrl", "-i", "-r", hex(xid), "-b", "remove,maximized_vert,maximized_horz"])
            rect = maximize_target(self.area, self.home[xid], self.previous.get(xid))
        elif not opened_here:
            del self.home[xid]  # the user moved it to another monitor
            return
        self.goal[xid] = (rect, fullscreen, 8)
        self._place(w, rect)
