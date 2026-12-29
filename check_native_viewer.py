"""Windows native --remote smoke test. Uses only private child pipes and synthetic frames."""
import argparse
import ctypes as c
from ctypes import wintypes as wt
import io
import json
from pathlib import Path
import struct
import subprocess
import threading
import time

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
user, gdi = c.windll.user32, c.windll.gdi32
user.SetProcessDpiAwarenessContext(c.c_void_p(-4))
enum_callback = c.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
user.GetClientRect.argtypes = (wt.HWND, c.POINTER(wt.RECT))
user.GetWindowThreadProcessId.argtypes = (wt.HWND, c.POINTER(wt.DWORD))
user.PostMessageW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
user.SetWindowPos.argtypes = (wt.HWND, wt.HWND, c.c_int, c.c_int, c.c_int, c.c_int, wt.UINT)
user.PrintWindow.argtypes = (wt.HWND, wt.HDC, wt.UINT)
gdi.CreateCompatibleDC.argtypes = (wt.HDC,)
gdi.CreateCompatibleDC.restype = wt.HDC
gdi.CreateDIBSection.argtypes = (wt.HDC, c.c_void_p, wt.UINT, c.POINTER(c.c_void_p), wt.HANDLE, wt.DWORD)
gdi.CreateDIBSection.restype = wt.HBITMAP
gdi.SelectObject.argtypes = (wt.HDC, wt.HANDLE)
gdi.SelectObject.restype = wt.HANDLE
gdi.DeleteObject.argtypes = (wt.HANDLE,)
gdi.DeleteDC.argtypes = (wt.HDC,)


def owns(hwnd, pid):
    actual = wt.DWORD()
    user.GetWindowThreadProcessId(hwnd, c.byref(actual))
    return actual.value == pid


def size(hwnd):
    rect = wt.RECT()
    assert user.GetClientRect(hwnd, c.byref(rect))
    return rect.right, rect.bottom


def find_window(pid):
    found = []

    @enum_callback
    def visit(hwnd, _):
        if owns(hwnd, pid) and user.IsWindowVisible(hwnd):
            w, h = size(hwnd)
            if w > 200 and h > 150:
                found.append(hwnd)
        return True

    user.EnumWindows(visit, 0)
    return found[0] if found else None


def capture(hwnd, pid):
    # No desktop capture fallback. Use only the fixture window's client area.
    assert owns(hwnd, pid)
    w, h = size(hwnd)
    dc = gdi.CreateCompatibleDC(None)
    assert dc
    bits = c.c_void_p()
    header = struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    bitmap = gdi.CreateDIBSection(dc, header, 0, c.byref(bits), None, 0)
    try:
        assert bitmap and bits.value
        previous = gdi.SelectObject(dc, bitmap)
        try:
            if not user.PrintWindow(hwnd, dc, 3):
                return None
            gdi.GdiFlush()
            return Image.frombytes("RGB", (w, h), c.string_at(bits, w*h*4), "raw", "BGRX")
        finally:
            gdi.SelectObject(dc, previous)
    finally:
        if bitmap:
            gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)


def make_jpeg(name, color):
    image = Image.new("RGB", (960, 540), color)
    draw = ImageDraw.Draw(image)
    draw.text((60,56), name, fill="white", font=ImageFont.truetype("segoeui.ttf", 38))
    draw.text((60,122), "WindowLink    /    960 x 540", fill="white", font=ImageFont.truetype("segoeui.ttf", 21))
    draw.rectangle((60,218,900,222), fill="white")
    output = io.BytesIO()
    image.save(output, "JPEG", quality=90)
    return output.getvalue()


class Fixture:
    def __init__(self, exe, key, color):
        self.key, self.name = key, "Test " + key.upper()
        self.frames = self.pings = 0
        self.ops = []
        self.error = self.hwnd = None
        self.update(color)
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 4  # SW_SHOWNOACTIVATE
        self.proc = subprocess.Popen([str(exe), "--remote"], cwd=ROOT, startupinfo=startup,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.reader = threading.Thread(target=self.pump, daemon=True)
        self.reader.start()

    def update(self, color):
        self.jpeg = make_jpeg(self.name, color)
        self.color = color

    def send(self, value):
        packet = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.proc.stdin.write(struct.pack(">I", len(packet)) + packet)
        self.proc.stdin.flush()

    def pump(self):
        try:
            stream = self.proc.stdin
            stream.write(json.dumps(dict(pipe=True,name=self.name)).encode()+b"\n")
            stream.flush()
            item = dict(id=self.key,key=self.key,title=self.name,app="Fixture",w=960,h=540,
                        preview=False,virtualDesktop="",minimized=False)
            self.send(dict(windows=[item],active=self.key,control=True,files=False,clipboard=False,
                           pushing=False,remaining=None,video=None,hostName=self.name,
                           restoreWindows=False,canSwitchDesktop=False))
            for line in self.proc.stdout:
                msg = json.loads(line)
                op = msg.get("op")
                if op == "ping":
                    self.send(dict(pong=msg["t"],mediaDelay=0,protected=False,paused=False))
                    self.pings += 1
                elif op in ("frame", "select"):
                    assert msg.get("id")==self.key, "frame requested from the wrong window"
                    self.send(self.jpeg)
                    if self.frames==0:
                        self.send(dict(cursorShape="text",id=self.key))
                    self.frames += 1
                elif op in ("move", "down", "up", "tap", "scroll"):
                    assert msg.get("id")==self.key, "input routed to the wrong window"
                    self.ops.append((op,msg.get("x"),msg.get("y")))
        except (BrokenPipeError, OSError):
            pass
        except Exception as exc:
            self.error = exc

    def wait(self, condition, reason, seconds=8):
        until = time.monotonic()+seconds
        while time.monotonic()<until:
            if self.error:
                raise self.error
            assert self.proc.poll() is None, f"{self.name} exited early"
            if condition():
                return
            time.sleep(.05)
        raise AssertionError(f"{self.name}: {reason} (frames={self.frames}, pings={self.pings})")

    def ready(self):
        self.wait(lambda: self.frames>=2 and find_window(self.proc.pid), "no window or frames", 15)
        self.hwnd = find_window(self.proc.pid)
        assert self.hwnd and owns(self.hwnd, self.proc.pid)
        # HWND_BOTTOM, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE.
        user.SetWindowPos(self.hwnd,1,0,0,0,0,0x13)

    def verify_pixels(self, preview=False):
        def rendered():
            picture = capture(self.hwnd,self.proc.pid)
            if picture is None:
                return False
            w,h=picture.size
            test = picture.crop((w*2//5,h*3//5,w*3//5,h*2//3)).resize((1,1)).getpixel((0,0))
            if max(abs(a-b) for a,b in zip(test,self.color)) > 16:
                return False
            if preview:
                picture.save(ROOT/"target/viewer-preview.png")
            return True
        self.wait(rendered, "no matching rendered pixels from PrintWindow", 5)

    def post(self, msg, buttons=0, x=0, y=0):
        assert self.proc.poll() is None and owns(self.hwnd,self.proc.pid)
        assert user.PostMessageW(self.hwnd,msg,buttons,(y<<16)|x)

    def drag(self):
        if user.GetAsyncKeyState(1)&0x8000:
            raise RuntimeError("Local mouse is busy; skipping directed drag")
        w,h=size(self.hwnd)
        # winit tracks WM_NCACTIVATE and WM_SETFOCUS separately. Supply
        # both only to our fixture; do not take the desktop foreground.
        self.post(0x86,1)
        self.post(0x07)
        time.sleep(.2)
        start=len(self.ops)
        for msg,buttons,x in [(0x200,0,4),(0x201,1,4),(0x200,1,5),(0x200,1,6),(0x202,0,6)]:
            self.post(msg,buttons,w*x//10,h*3//5)
            time.sleep(.075)
        self.wait(lambda:any(op=="up" for op,_,_ in self.ops[start:]), f"no targeted drag release {self.ops[start:]}", 3)
        self.post(0x08)  # WM_KILLFOCUS
        self.post(0x86,0)
        events=self.ops[start:]
        ops=[v[0] for v in events]
        assert ops.count("down")==ops.count("up")==1 and "move" in ops[ops.index("down")+1:ops.index("up")],ops
        assert "scroll" not in ops and "tap" not in ops,ops
        assert events[ops.index("up")][1]>events[ops.index("down")][1]

    def close(self):
        if self.proc.poll() is None:
            if self.hwnd and owns(self.hwnd,self.proc.pid):
                self.post(0x10)
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                self.proc.wait(timeout=5)
        self.reader.join(timeout=1)
        self.proc.stdin.close()
        self.proc.stdout.close()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("exe",nargs="?",type=Path,default=ROOT/"target/console/debug/windowlink.exe")
    args=parser.parse_args()
    fixtures=[]
    try:
        for key,color in [("a",(18,126,113)),("b",(48,93,176))]:
            fixture=Fixture(args.exe.resolve(),key,color)
            fixtures.append(fixture)
            fixture.ready()
        a,b=fixtures
        assert a.hwnd!=b.hwnd
        a.verify_pixels(preview=True)
        b.verify_pixels()
        print("Distinct windows and rendered fixture pixels OK",flush=True)
        a.drag()
        assert all(op not in ("down","up") for op,_,_ in b.ops)
        print("Directed mouse drag, isolation and release OK",flush=True)
        a.post(0x10)
        assert a.proc.wait(timeout=6)==0
        before=b.frames
        b.update((161,58,92))
        b.wait(lambda:b.frames>=before+3 and b.pings>=1, "surviving viewer stopped")
        b.verify_pixels()
        print(f"Close A, updated B rendered and pong sent OK; frames={a.frames}/{b.frames}")
    finally:
        for fixture in fixtures:
            fixture.close()


if __name__=="__main__":
    main()
