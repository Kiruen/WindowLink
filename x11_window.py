"""X11 single-window backend. Never substitute the root drawable or global input."""
from Xlib import X, XK, display, error, protocol
from Xlib.ext import composite

from host import Window


NAVIGATION = {
    33: XK.XK_Prior, 34: XK.XK_Next, 35: XK.XK_End, 36: XK.XK_Home,
    37: XK.XK_Left, 38: XK.XK_Up, 39: XK.XK_Right, 40: XK.XK_Down, 46: XK.XK_Delete,
}
TEXT_KEYS = {8: XK.XK_BackSpace, 9: XK.XK_Tab, 10: XK.XK_Return, 13: XK.XK_Return}


def text_symbol(code):
    if code in TEXT_KEYS:
        return TEXT_KEYS[code]
    if 32 <= code <= 126 or 160 <= code <= 255:
        return code
    if 256 <= code <= 0x10ffff and not 0xd800 <= code <= 0xdfff:
        return 0x01000000 | code
    return None


def available():
    d = display.Display()
    try:
        result = {}
        prop = d.screen().root.get_full_property(d.intern_atom("_NET_CLIENT_LIST"), X.AnyPropertyType)
        for xid in prop.value if prop else []:
            win = d.create_resource_object("window", int(xid))
            try:
                if win.get_attributes().map_state != X.IsViewable:
                    continue
                name = win.get_full_property(d.intern_atom("_NET_WM_NAME"), X.AnyPropertyType)
                title = name.value.decode(errors="replace") if name else win.get_wm_name()
                pid = win.get_full_property(d.intern_atom("_NET_WM_PID"), X.AnyPropertyType)
                if title and title != "WindowLink":
                    result[int(xid)] = (int(pid.value[0]) if pid else 0, title, "X11")
            except error.XError:
                continue
        return result
    finally:
        d.close()


class X11Window(Window):
    avc = False
    native_jpeg = False

    def __init__(self, xid):
        super().__init__(xid, 0, f"X11 {xid:#x}", "X11")
        self.display = None
        self.pressed = False

    def check(self):
        if not self.display:
            raise RuntimeError("Window closed")
        try:
            if self.window.get_attributes().map_state != X.IsViewable:
                raise RuntimeError("X11 target is not visible")
            geom = self.window.get_geometry()
            if (geom.width, geom.height) != (self.w, self.h):
                raise RuntimeError("X11 target resized; select it again")
        except error.XError as exc:
            raise RuntimeError("X11 window lost") from exc

    async def start(self, restore):
        self.display = d = display.Display()
        if not d.has_extension("Composite") or self.hwnd <= 0:
            raise RuntimeError("A composited X11 session and a window ID are required")
        self.root = d.screen().root
        if self.hwnd in [d.screen(i).root.id for i in range(d.screen_count())]:
            raise ValueError("Select an application window, not a desktop")
        self.window = d.create_resource_object("window", self.hwnd)
        geom = self.window.get_geometry()
        self.w, self.h = geom.width, geom.height
        if geom.depth not in (24, 32) or self.w * self.h > 16777216:
            raise ValueError("Unsupported X11 window format")
        self.check()
        self.refresh_title()
        self.window.change_attributes(event_mask=X.StructureNotifyMask)
        self.window.composite_redirect_window(composite.RedirectAutomatic)
        d.sync()
        self.capture()

    def refresh_title(self):
        try:
            title = self.window.get_wm_name()
        except error.XError as exc:
            raise RuntimeError("X11 window lost") from exc
        if isinstance(title, str) and title and title != self.title:
            self.title = title
            return True
        return False

    async def stop(self):
        if self.display:
            self.display.close()
            self.display = None

    def capture(self):
        self.check()
        pixmap = self.window.composite_name_window_pixmap()
        try:
            image = pixmap.get_image(0, 0, self.w, self.h, X.ZPixmap, 0xffffffff)
            if len(image.data) != self.w * self.h * 4:
                raise RuntimeError("Unsupported X11 pixel layout")
            return image.data
        except error.XError as exc:
            raise RuntimeError("X11 capture failed") from exc
        finally:
            pixmap.free()

    async def raw_frame(self):
        async with self.lock:
            return self.capture()

    def keyboard(self, symbols):
        # Preflight the whole message: never submit a partial line if a key is
        # unmapped. Only the current base layout and its Shift level are safe.
        keys = []
        for symbol in symbols:
            if symbol is None:
                return
            for keycode, level in self.display.keysym_to_keycodes(symbol):
                if level in (0, 1):
                    keys.append((keycode, X.ShiftMask if level else 0))
                    break
            else:
                return
        for keycode, state in keys:
            for kind, mask in ((protocol.event.KeyPress, X.KeyPressMask),
                               (protocol.event.KeyRelease, X.KeyReleaseMask)):
                event = kind(time=X.CurrentTime, root=self.root, window=self.window,
                             child=X.NONE, root_x=0, root_y=0, event_x=0, event_y=0,
                             same_screen=1, state=state, detail=keycode)
                self.window.send_event(event, event_mask=mask, propagate=False)
        self.display.flush()

    async def pipe(self, cmd, n=0):
        self.check()
        while self.display.pending_events():
            event = self.display.next_event()
            if event.type == X.DestroyNotify:
                raise RuntimeError("X11 window destroyed")
            if event.type == X.MappingNotify:
                self.display.refresh_keyboard_mapping(event)
        if cmd.startswith("key "):
            self.keyboard([NAVIGATION.get(int(cmd[4:]))])
            return
        if cmd.startswith("text "):
            codes = cmd.split()[1:513]
            self.keyboard(text_symbol(int(code)) for code in codes)
            return
        if not cmd.startswith("mouse "):
            return
        mask, x, y = map(int, cmd.split()[1:])
        if mask == 0:
            self.x, self.y = x, y
        if not hasattr(self, "x"):
            return
        point = self.root.translate_coords(self.window, self.x, self.y)
        coords = dict(time=X.CurrentTime, root=self.root, window=self.window, child=X.NONE,
                      root_x=point.x, root_y=point.y, event_x=self.x, event_y=self.y, same_screen=1)
        def emit(kind, detail, state, event_mask):
            self.window.send_event(kind(detail=detail, state=state, **coords), event_mask=event_mask)
        if mask == 0:
            emit(protocol.event.MotionNotify, 0, X.Button1Mask if self.pressed else 0, X.PointerMotionMask)
        elif mask == 3:
            button = 4 if y > 0 else 5
            emit(protocol.event.ButtonPress, button, 0, X.ButtonPressMask)
            emit(protocol.event.ButtonRelease, button, 1 << (7+button), X.ButtonReleaseMask)
        elif mask in (9, 10, 17, 18):
            button = 1 if mask < 16 else 3
            self.pressed = mask == 9
            if mask in (9, 17):
                emit(protocol.event.ButtonPress, button, 0, X.ButtonPressMask)
            else:
                emit(protocol.event.ButtonRelease, button, 1 << (7+button), X.ButtonReleaseMask)
        self.display.flush()
