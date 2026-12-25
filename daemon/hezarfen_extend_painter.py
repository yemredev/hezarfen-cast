"""Paints the windows of the virtual monitor onto the X11 root window.

Deepin's KWin only composites physically connected outputs and leaves any other area black.
Turning compositing off would fix that area but breaks the real monitors, so this copies the
(redirected) windows there itself. All pixel work happens in the X server.
"""

import ctypes as c

XID = c.c_ulong
_VIEWABLE = 2
_INPUT_OUTPUT = 1
_INCLUDE_INFERIORS = 1
_SUBSTRUCTURE_NOTIFY = 1 << 19
_CP_SUBWINDOW_MODE = 1 << 8
_OP_SRC, _OP_OVER = 1, 3


class _Color(c.Structure):
    _fields_ = [("red", c.c_ushort), ("green", c.c_ushort), ("blue", c.c_ushort), ("alpha", c.c_ushort)]


_TITLE_BAR = _Color(0x2A2A, 0x2D2D, 0x3232, 0xFFFF)


class _Attributes(c.Structure):
    _fields_ = [
        ("x", c.c_int), ("y", c.c_int), ("width", c.c_int), ("height", c.c_int),
        ("border_width", c.c_int), ("depth", c.c_int), ("visual", c.c_void_p), ("root", XID),
        ("c_class", c.c_int), ("bit_gravity", c.c_int), ("win_gravity", c.c_int),
        ("backing_store", c.c_int), ("backing_planes", c.c_ulong), ("backing_pixel", c.c_ulong),
        ("save_under", c.c_int), ("colormap", XID), ("map_installed", c.c_int), ("map_state", c.c_int),
        ("all_event_masks", c.c_long), ("your_event_mask", c.c_long),
        ("do_not_propagate_mask", c.c_long), ("override_redirect", c.c_int), ("screen", c.c_void_p),
    ]


class _PictureAttributes(c.Structure):
    _fields_ = [
        ("repeat", c.c_int), ("alpha_map", XID), ("alpha_x_origin", c.c_int), ("alpha_y_origin", c.c_int),
        ("clip_x_origin", c.c_int), ("clip_y_origin", c.c_int), ("clip_mask", XID),
        ("graphics_exposures", c.c_int), ("subwindow_mode", c.c_int), ("poly_edge", c.c_int),
        ("poly_mode", c.c_int), ("dither", c.c_ulong), ("component_alpha", c.c_int),
    ]


def overlaps(area, rect):
    ax, ay, aw, ah = area
    x, y, w, h = rect
    return x < ax + aw and ax < x + w and y < ay + ah and ay < y + h


class Painter:
    def __init__(self, area):
        self.area = area
        x, r, comp = c.CDLL("libX11.so.6"), c.CDLL("libXrender.so.1"), c.CDLL("libXcomposite.so.1")
        self.x, self.r = x, r
        P, I, U = c.c_void_p, c.c_int, c.c_uint
        for fn, res, args in (
            (x.XOpenDisplay, P, [c.c_char_p]),
            (x.XDefaultRootWindow, XID, [P]),
            (x.XDefaultVisual, P, [P, I]),
            (x.XCreatePixmap, XID, [P, XID, U, U, U]),
            (x.XSelectInput, I, [P, XID, c.c_long]),
            (x.XPending, I, [P]),
            (x.XNextEvent, I, [P, P]),
            (x.XFlush, I, [P]),
            (x.XFree, I, [P]),
            (x.XQueryTree, I, [P, XID, P, P, P, P]),
            (x.XGetWindowAttributes, I, [P, XID, P]),
            (r.XRenderFindVisualFormat, P, [P, P]),
            (r.XRenderCreatePicture, XID, [P, XID, P, c.c_ulong, P]),
            (x.XInternAtom, c.c_ulong, [P, c.c_char_p, I]),
            (x.XListProperties, c.POINTER(c.c_ulong), [P, XID, P]),
            (r.XRenderFillRectangle, None, [P, I, XID, P, I, I, U, U]),
            (r.XRenderFreePicture, None, [P, XID]),
            (r.XRenderComposite, None, [P, I, XID, XID, XID] + [I] * 6 + [U, U]),
            (comp.XCompositeGetOverlayWindow, XID, [P, XID]),
            (comp.XCompositeReleaseOverlayWindow, None, [P, XID]),
        ):
            fn.restype, fn.argtypes = res, args
        self.d = x.XOpenDisplay(None)
        if not self.d:
            raise OSError("no X display")
        # Windows can vanish between two calls; ignore errors on our own connection only.
        handler = c.CFUNCTYPE(I, P, P)
        x.XSetErrorHandler.restype, x.XSetErrorHandler.argtypes = P, [P]
        self._on_error = handler(lambda d, e: 0 if d == self.d or not self._previous else self._previous(d, e))
        previous = x.XSetErrorHandler(c.cast(self._on_error, P))
        self._previous = handler(previous) if previous else None

        self.root = x.XDefaultRootWindow(self.d)
        self.overlay = comp.XCompositeGetOverlayWindow(self.d, self.root)
        comp.XCompositeReleaseOverlayWindow(self.d, self.root)
        visual = x.XDefaultVisual(self.d, 0)
        _x, _y, w, h = area
        self.back = self._picture(x.XCreatePixmap(self.d, self.root, w, h, 24), visual)
        self.front = self._picture(self.root, visual)
        self.wm_state = x.XInternAtom(self.d, b"WM_STATE", 0)
        self.windows = []  # bottom to top: (picture or None for a title bar, x, y, width, height)
        x.XSelectInput(self.d, self.root, _SUBSTRUCTURE_NOTIFY)
        self._scan()

    def _picture(self, drawable, visual):
        attrs = _PictureAttributes(subwindow_mode=_INCLUDE_INFERIORS)
        fmt = self.r.XRenderFindVisualFormat(self.d, visual)
        return self.r.XRenderCreatePicture(self.d, drawable, fmt, _CP_SUBWINDOW_MODE, c.byref(attrs))

    def _children(self, wid):
        root, parent, kids, n = XID(), XID(), c.POINTER(XID)(), c.c_uint()
        if not self.x.XQueryTree(self.d, wid, c.byref(root), c.byref(parent), c.byref(kids), c.byref(n)):
            return []
        ids = kids[: n.value]
        if kids:
            self.x.XFree(kids)
        return ids

    def _visible(self, wid):
        a = _Attributes()
        if self.x.XGetWindowAttributes(self.d, wid, c.byref(a)):
            if a.map_state == _VIEWABLE and a.c_class == _INPUT_OUTPUT:
                return a
        return None

    def _is_client(self, wid):
        n = c.c_int()
        props = self.x.XListProperties(self.d, wid, c.byref(n))
        found = self.wm_state in props[: n.value] if props else False
        if props:
            self.x.XFree(props)
        return found

    def _framed_client(self, frame):
        """KWin nests frame > wrapper > client: return the client and its position in the frame."""
        for wrapper in self._children(frame):
            w = self._visible(wrapper)
            for client in self._children(wrapper) if w else ():
                a = self._visible(client)
                if a and self._is_client(client):
                    return client, a, w.x + a.x, w.y + a.y
        return None

    def _scan(self):
        for win in self.windows:
            if win[0]:
                self.r.XRenderFreePicture(self.d, win[0])
        self.windows = []
        for wid in self._children(self.root):
            a = None if wid == self.overlay else self._visible(wid)
            if not a or not overlaps(self.area, (a.x, a.y, a.width, a.height)):
                continue
            framed = self._framed_client(wid)
            if framed:
                # KWin keeps title bars in its own textures; in the X frame that area is stale memory
                # that can show other windows, so never copy it.
                client, b, dx, dy = framed
                if (b.width, b.height) != (a.width, a.height):
                    self.windows.append((None, a.x, a.y, a.width, a.height))
                self.windows.append((self._picture(client, b.visual), a.x + dx, a.y + dy, b.width, b.height))
            else:
                self.windows.append((self._picture(wid, a.visual), a.x, a.y, a.width, a.height))

    def paint(self):
        # shortcut: repaints the whole area every tick, use XDamage if GPU load becomes a problem
        changed, event = False, (c.c_long * 24)()
        while self.x.XPending(self.d):
            self.x.XNextEvent(self.d, event)
            changed = True
        if changed:
            self._scan()
        ax, ay, aw, ah = self.area
        for pic, x, y, w, h in self.windows:
            if pic:
                self.r.XRenderComposite(self.d, _OP_OVER, pic, 0, self.back, 0, 0, 0, 0, x - ax, y - ay, w, h)
            else:
                self.r.XRenderFillRectangle(self.d, _OP_SRC, self.back, c.byref(_TITLE_BAR), x - ax, y - ay, w, h)
        self.r.XRenderComposite(self.d, _OP_SRC, self.back, 0, self.front, 0, 0, 0, 0, ax, ay, aw, ah)
        self.x.XFlush(self.d)
        return True
