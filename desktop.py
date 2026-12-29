"""Explicitly authorized interactive desktop mode, separate from HWND sharing."""
import asyncio
import ctypes
from functools import lru_cache
from ctypes import wintypes
from concurrent.futures import ThreadPoolExecutor

import mss
from host import Window


def displays():
    with mss.mss() as source:
        return {-(i+1): (0, f"显示器 {i+1}   {m['width']} × {m['height']}   ({m['left']}, {m['top']})", "完整桌面")
                for i,m in enumerate(source.monitors[1:])}


class CursorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("handle", wintypes.HANDLE), ("position", wintypes.POINT)]


@lru_cache(maxsize=1)
def system_cursors():
    load = ctypes.windll.user32.LoadCursorW
    load.argtypes = (wintypes.HINSTANCE, ctypes.c_void_p)
    load.restype = wintypes.HANDLE
    shapes = {32513: "text", 32514: "wait", 32515: "crosshair",
              32642: "nwse-resize", 32643: "nesw-resize", 32644: "ew-resize",
              32645: "ns-resize", 32646: "move", 32648: "not-allowed", 32649: "pointer"}
    return {handle: name for number, name in shapes.items() if (handle := load(None, number))}


class Desktop(Window):
    cursor_overlay = False

    def cursor_sample(self):
        info = CursorInfo()
        info.size = ctypes.sizeof(info)
        if not ctypes.windll.user32.GetCursorInfo(ctypes.byref(info)) or info.flags != 1:
            return None, "default"
        x = info.position.x - self.monitor["left"]
        y = info.position.y - self.monitor["top"]
        if 0 <= x < self.w and 0 <= y < self.h:
            return (x, y), system_cursors().get(info.handle, "default")
        return None, "default"

    def cursor_position(self):
        return self.cursor_sample()[0]

    def __init__(self,*args):
        super().__init__(*args)
        self.executor=ThreadPoolExecutor(max_workers=1)
        self.index=-self.hwnd
        self.held=False
        self.source=None

    def describe(self):
        return dict(super().describe(),desktop=True)

    def setup(self):
        from pynput import mouse,keyboard
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        if (self.pid,self.title,self.app)!=displays().get(self.hwnd):
            raise RuntimeError("显示器配置已改变")
        self.source=mss.mss()
        self.monitor=self.source.monitors[self.index]
        self.w,self.h=self.monitor["width"],self.monitor["height"]
        self.mouse=mouse.Controller()
        self.keyboard=keyboard.Controller()

    async def start(self,restore):
        await asyncio.get_running_loop().run_in_executor(self.executor,self.setup)

    def release(self):
        if self.held:
            from pynput.mouse import Button
            self.mouse.release(Button.left)
            self.held=False

    def close(self):
        self.release()
        if self.source:
            self.source.close()

    async def stop(self):
        await asyncio.get_running_loop().run_in_executor(self.executor,self.close)
        self.executor.shutdown()

    def grab(self,quality,bounds):
        screen=self.source.grab(self.monitor)
        return self.encode(screen.bgra,quality,bounds)

    def video_sources(self):
        if len(self.source.monitors) == 2 and self.monitor["left"] == self.monitor["top"] == 0:
            return ("wgc", "dxgi", "raw")
        return ("wgc", "raw")

    def wgc_source(self, fps):
        from ctypes.wintypes import POINT

        user = ctypes.windll.user32
        user.MonitorFromPoint.restype = ctypes.c_void_p
        monitor = user.MonitorFromPoint(POINT(self.monitor["left"] + 1, self.monitor["top"] + 1), 0)
        if not monitor:
            raise RuntimeError("Display is unavailable")
        return f"gfxcapture=hmonitor={monitor}:max_framerate={fps}:capture_cursor={int(not self.cursor_overlay)}"

    async def raw_frame(self):
        async with self.lock:
            return await asyncio.get_running_loop().run_in_executor(
                self.executor, lambda: self.source.grab(self.monitor).bgra)

    async def frame(self,quality,bounds=(1760,1440)):
        async with self.lock:
            return await asyncio.get_running_loop().run_in_executor(self.executor,self.grab,quality,bounds)

    async def pipe(self,cmd,n=0):
        if cmd!="check" or (self.pid,self.title,self.app)!=displays().get(self.hwnd):
            raise RuntimeError("显示器已改变")

    def operate(self,data):
        from pynput.mouse import Button
        from pynput.keyboard import Key
        op=data.get("op")
        if op=="text":
            self.keyboard.type(str(data["text"])[:512])
        elif op=="key":
            keys={8:Key.backspace,9:Key.tab,13:Key.enter,27:Key.esc,33:Key.page_up,
                  34:Key.page_down,35:Key.end,36:Key.home,37:Key.left,38:Key.up,
                  39:Key.right,40:Key.down,46:Key.delete}
            if data["key"] in keys:
                self.keyboard.tap(keys[data["key"]])
        elif op=="shortcut":
            key=data.get("key")
            if key in ("a","c","v","x","z","s","f","y"):
                with self.keyboard.pressed(Key.ctrl):
                    self.keyboard.tap(key)
            elif key=="switch":
                with self.keyboard.pressed(Key.alt):
                    self.keyboard.tap(Key.tab)
        elif op in ("tap","right","down","up","move","scroll"):
            x,y=int(data["x"]),int(data["y"])
            if not 0<=x<self.w or not 0<=y<self.h:
                if op=="up":
                    self.release()
                return
            self.mouse.position=(self.monitor["left"]+x,self.monitor["top"]+y)
            if op in ("tap","right"):
                self.mouse.click(Button.left if op=="tap" else Button.right)
            elif op=="down":
                self.mouse.press(Button.left)
                self.held=True
            elif op=="up":
                self.release()
            elif op=="scroll":
                self.mouse.scroll(0,1 if data["dy"]>0 else -1)
