"""X11 single-window backend. Never substitute the root drawable or global input."""
from Xlib import X, display, error, protocol
from Xlib.ext import composite

from host import Window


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

    async def pipe(self, cmd, n=0):
        self.check()
        while self.display.pending_events():
            if self.display.next_event().type == X.DestroyNotify:
                raise RuntimeError("X11 window destroyed")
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
