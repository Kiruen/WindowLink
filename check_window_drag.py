"""Exercise Win32 selection via the private single-window helper."""
import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import subprocess
import sys
import time


user = c.WinDLL("user32", use_last_error=True)
user.CreateWindowExW.restype = w.HWND
user.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, c.c_int, c.c_int,
                                c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
user.SendMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
user.SendMessageW.restype = w.LPARAM
user.GetCapture.restype = w.HWND
user.GetForegroundWindow.restype = w.HWND
user.SetThreadDpiAwarenessContext(c.c_void_p(-4))
TEXT = "alpha bravo charlie delta echo"


def create(kind, text, parent, x, y, width, height):
    styles = 0x50000000 if parent else 0x80000000
    if kind == "EDIT":
        styles |= 0x00800000
    result = user.CreateWindowExW(0 if parent else 0x08000080, kind, text, styles,
                                  x, y, width, height, parent, None, None, None)
    if not result:
        raise c.WinError(c.get_last_error())
    return result


def pump():
    stop = time.monotonic() + .04
    msg = w.MSG()
    while time.monotonic() < stop:
        while user.PeekMessageW(c.byref(msg), None, 0, 0, 1):
            user.TranslateMessage(c.byref(msg))
            user.DispatchMessageW(c.byref(msg))
        time.sleep(.002)


def selection(edit):
    result = user.SendMessageW(edit, 0x00B0, 0, 0)  # EM_GETSEL
    return (result & 65535, (result >> 16) & 65535)


def value(edit):
    text = c.create_unicode_buffer(256)
    user.GetWindowTextW(edit, text, len(text))
    return text.value


def main(helper, depth):
    parent = create("STATIC", "WindowLink fixture", None, -12000, -12000, 780, 280)
    try:
        panel = create("STATIC", "", parent, 41, 37, 670, 172)
        for index in range(depth - 2):
            panel = create("STATIC", "", panel, 2, 1, 660-index*2, 170-index)
        edit = create("EDIT", TEXT, panel, 77, 32, 520, 52)
        sibling = create("EDIT", "must not change", panel, 77, 100, 520, 52)
        user.ShowWindow(parent, 4)  # SW_SHOWNOACTIVATE
        pump()

        def point(index):
            coord = user.SendMessageW(edit, 0x00D6, index, 0)  # EM_POSFROMCHAR
            assert coord != -1
            p = w.POINT(coord & 65535, (coord >> 16) + 5)
            user.MapWindowPoints(edit, parent, c.byref(p), 1)
            return f"mouse 0 {p.x} {p.y}"

        with subprocess.Popen([helper, "--pipe", str(parent), str(os.getpid()), "keep"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
            assert proc.stdout.readline().split()[:2] == [b"780", b"280"]

            def send(*commands):
                proc.stdin.write(("\n".join(commands) + "\ncheck\n").encode("ascii"))
                proc.stdin.flush()
                assert proc.stdout.read(2) == b"ok"
                pump()

            for start, end in ((6, 11), (19, 12)):
                send(point(start), "mouse 9 0 0", point((start+end)//2), point(end), "mouse 10 0 0")
                left, right = selection(edit)
                print("selection", left, right, repr(TEXT[left:right]))
                assert (left, right) == tuple(sorted((start, end)))
                assert not user.GetCapture()
                assert selection(sibling) == (0, 0)
            send("text 65 66")
            assert value(edit) == "alpha bravo AB delta echo"
            send("key 36", "key 39")  # Home, Right
            assert selection(edit) == (1, 1)
            assert value(sibling) == "must not change"
            send(point(6), "mouse 9 0 0", "mouse 0 222 150", "mouse 10 0 0")
            assert selection(sibling) == (0, 0)
            assert not user.GetCapture()
            assert user.GetForegroundWindow() != parent
            send(point(6), "mouse 9 0 0", point(11), "mouse 0 -1 160")
            assert not user.GetCapture(), "Capture stuck after out-of-bounds motion"
            send(point(6), "mouse 9 0 0", point(11))
            assert user.GetCapture() == edit
            proc.stdin.close()
            proc.wait(timeout=3)
            pump()
            assert not user.GetCapture(), "Capture stuck after pipe closed"
    finally:
        user.DestroyWindow(parent)


if __name__ == "__main__":
    helper = Path(sys.argv[1]) if len(sys.argv)>1 else Path("target/release/windowlink-capture.exe")
    for depth in [int(sys.argv[2])] if len(sys.argv)>2 else [2,16,18]:
        print("depth", depth)
        main(helper, depth)
    print("Window selection OK")
