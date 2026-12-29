"""Share an explicit list of windows over one paired Tailscale connection."""
import asyncio
import contextlib
import ctypes as c
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import subprocess
import time

from aiohttp import web
from PIL import Image

ROOT = Path(__file__).resolve().parent
RELEASE_CAPTURE = ROOT / "target/release/windowlink-capture.exe"
TAIL = ipaddress.ip_network("100.64.0.0/10")
LIMIT = 32 * 1024 * 1024


def file_path(folder, name):
    if not folder or not name or name.startswith(".") or name.endswith((" ", ".")):
        raise web.HTTPForbidden()
    if any(ch in name for ch in '/\\:*?"<>|') or any(ord(c) < 32 for c in name):
        raise web.HTTPForbidden()
    path = folder / name
    if path.is_reserved() or path.is_symlink() or path.resolve().parent != folder:
        raise web.HTTPForbidden()
    return path


class Window:
    avc = True
    def __init__(self, hwnd, pid, title, app):
        self.hwnd, self.pid = hwnd, pid
        self.title, self.app = title, app
        self.id = secrets.token_urlsafe(12)
        self.key = hashlib.sha256(f"{app}:{hwnd}:{pid}".encode()).hexdigest()[:32]
        self.lock = asyncio.Lock()
        self.proc = None
        self.listed = False
        self.desktop_label = ""
        self.minimized = False

    async def start(self, restore):
        self.native_jpeg = RELEASE_CAPTURE.is_file()
        capture = RELEASE_CAPTURE if self.native_jpeg else ROOT / "target/debug/windowlink-capture.exe"
        self.proc = await asyncio.create_subprocess_exec(
            str(capture), "--pipe", str(self.hwnd), str(self.pid),
            "restore" if restore else "keep", stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            env={**os.environ, "WINDOWLINK_PIPE_CAPS": "1"},
            creationflags=subprocess.CREATE_NO_WINDOW)
        size = await asyncio.wait_for(self.proc.stdout.readline(), 8)
        if not size:
            raise RuntimeError("无法绑定窗口：" + self.title)
        w, h, *caps = size.split()
        self.w, self.h = int(w), int(h)
        self.native_changes = b"changed" in caps

    async def stop(self):
        if self.proc is not None and self.proc.returncode is None:
            self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(), 2)
            except asyncio.TimeoutError:
                self.proc.kill()
                await self.proc.wait()
        self.proc = None

    def describe(self):
        return dict(id=self.id, key=self.key, title=self.title, app=self.app, w=self.w, h=self.h,
                    preview=not self.desktop_label and not self.minimized,
                    virtualDesktop=self.desktop_label, minimized=self.minimized)

    async def thumbnail(self):
        if not self.listed:
            return await self.frame(72, (384, 240))
        # An ephemeral capture must never restore or activate an idle window.
        probe = Window(self.hwnd, self.pid, self.title, self.app)
        try:
            async def read_preview():
                await probe.start(False)
                return await probe.frame(65, (384, 240))
            return await asyncio.wait_for(read_preview(), 2)
        finally:
            await probe.stop()

    async def pipe(self, cmd, n=0):
        self.proc.stdin.write((cmd + "\n").encode("ascii"))
        await self.proc.stdin.drain()
        if n:
            return await asyncio.wait_for(self.proc.stdout.readexactly(n), 5)

    def encode(self, raw, quality, bounds):
        image = Image.frombytes("RGB", (self.w, self.h), raw, "raw", "BGRX")
        image.thumbnail(bounds)
        buf = io.BytesIO()
        image.save(buf, "JPEG", quality=quality)
        return buf.getvalue()

    def video_sources(self):
        return ("wgc", "raw")

    def wgc_source(self, fps):
        return (f"gfxcapture=hwnd={self.hwnd}:max_framerate={fps}:capture_border=0:"
                "capture_cursor=0:display_border=0")

    async def raw_frame(self):
        async with self.lock:
            return await self.pipe("frame", self.w * self.h * 4)

    def refresh_title(self):
        title = c.create_unicode_buffer(512)
        c.windll.user32.GetWindowTextW(c.c_void_p(self.hwnd), title, len(title))
        if title.value and title.value != self.title:
            self.title = title.value
            return True
        return False

    async def changed_frame(self, force):
        async with self.lock:
            flag = await self.pipe("changed force" if force else "changed", 1)
            if flag == b"\x00":
                return None
            if flag != b"\x01":
                raise RuntimeError("Invalid frame marker")
            return await asyncio.wait_for(self.proc.stdout.readexactly(self.w * self.h * 4), 5)

    async def frame(self, quality, bounds=(1760, 1440)):
        if self.native_jpeg:
            async with self.lock:
                header = await self.pipe(f"jpeg {quality} {bounds[0]} {bounds[1]}", 4)
                size = int.from_bytes(header, "little")
                if not 0 < size <= LIMIT:
                    raise RuntimeError("Invalid JPEG size")
                return await asyncio.wait_for(self.proc.stdout.readexactly(size), 5)
        frame = await self.raw_frame()
        return await asyncio.to_thread(self.encode, frame, quality, bounds)


class Share:
    def __init__(self, local, peer, control, folder=None, lifetime=None, *, lan=False):
        self.local, self.peer = map(lambda addr: str(ipaddress.IPv4Address(addr)), (local, peer))
        self.lan = lan
        if lan:
            from lan import private_address
            if self.local == self.peer or not all(private_address(ipaddress.ip_address(ip)) for ip in (local, peer)):
                raise ValueError("LAN mode requires two private IPv4 addresses")
        elif self.local != self.peer or self.local != "127.0.0.1":
            if self.local == self.peer or any(ipaddress.ip_address(ip) not in TAIL for ip in (local, peer)):
                raise ValueError("Tailscale IPv4 required")
        self.folder = Path(folder).resolve(strict=True) if folder else None
        self.control = control
        self.token = secrets.token_urlsafe(24)
        self.expires = time.monotonic() + lifetime if lifetime is not None else None
        self.done = asyncio.Event()
        self.connection = None
        self.media_owner = None
        self.trusted = None
        self.controller = None
        self.media_delay = 0
        self.media_ticket = None
        self.media_stats = asyncio.Queue(maxsize=16)
        self.video_reports = asyncio.Queue(maxsize=8)
        self.windows = {}
        self.active = None
        self.preview_slots = asyncio.Semaphore(2)
        self.events = asyncio.Queue()
        self.paused = False
        self.protect = False
        self.remember = False
        self.clipboard = False
        self.discover = None
        self.prepare_target = None
        self.restore_windows = False
        self.pair_path = Path(os.getenv("LOCALAPPDATA", Path.home())) / "WindowLink" / (self.peer + ".pair")

    def accepts(self, token):
        if hmac.compare_digest(token.encode(), self.token.encode()):
            return True
        if not self.lan and self.remember and len(token) == 32 and self.pair_path.is_file():
            return hmac.compare_digest(hashlib.sha256(token.encode()).digest(), self.pair_path.read_bytes())
        return False

    def bearer(self, request):
        auth = request.headers.get("Authorization", "")
        return auth.startswith("Bearer ") and self.accepts(auth[7:])

    def protected(self, window):
        return self.protect and (window.hwnd < 0 or c.windll.user32.GetForegroundWindow() == window.hwnd)

    async def start(self, hwnd, pid, restore=True, port=21129):
        await self.start_many([Window(hwnd, pid, "共享窗口", "Windows")], restore, port)

    async def start_many(self, windows, restore=True, port=21129):
        await self.bind_windows(windows, restore)
        await self.listen(port)
        self.watcher = asyncio.create_task(self.watch())

    async def bind_windows(self, windows, restore):
        if not windows or len({w.hwnd for w in windows}) != len(windows):
            raise ValueError("请选择不同的窗口")
        self.windows = {w.id: w for w in windows}
        for window in windows:
            await window.start(restore)
        self.restore_windows = restore
        if self.discover:
            await self.refresh_targets()
        elif len(windows) == 1:
            self.active = windows[0]

    async def listen(self, port):
        self.authority = f"{self.local}:{port}"
        self.origin = ("https://" if self.lan else "http://") + self.authority
        tls, pin = None, ""
        if self.lan:
            from lan import invite_context
            tls, fingerprint = invite_context(self.local)
            pin = "." + fingerprint
        self.link = self.origin + "/#" + self.token + pin
        app = web.Application(middlewares=[self.guard], client_max_size=LIMIT)
        for url, file in [("/", "index.html"), ("/app.js", "app.js"), ("/app.css", "app.css"),
                          ("/manager.js", "manager.js"), ("/manager.css", "manager.css"), ("/rtc.js","rtc.js"),
                          ("/icons.js", "node_modules/lucide/dist/umd/lucide.min.js")]:
            async def asset(request, filename=file):
                return web.FileResponse(ROOT / filename)
            app.router.add_get(url, asset)
        app.router.add_get("/session", self.session)
        if self.trusted is not None:
            app.router.add_post("/desktop-access", self.desktop_access)
        app.router.add_get("/video/{id}", self.video)
        app.router.add_get("/preview/{id}", self.preview)
        app.router.add_get("/files", self.files)
        app.router.add_put("/files", self.files)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=8)
        await self.runner.setup()
        await web.TCPSite(self.runner, self.local, port, ssl_context=tls).start()

    async def stop(self):
        self.done.set()
        if hasattr(self, "watcher"):
            self.watcher.cancel()
            await asyncio.gather(self.watcher,return_exceptions=True)
        if self.media_owner is not None:
            await self.media_owner.close()
        if self.connection is not None:
            await self.connection.close()
        if hasattr(self, "runner"):
            await self.runner.cleanup()
        await asyncio.gather(*(w.stop() for w in self.windows.values()))

    async def catalog(self, ws, pushing=False):
        await ws.send_json(dict(windows=[w.describe() for w in self.windows.values()],
                                active=self.active.id if self.active else None,
                                control=self.control, files=bool(self.folder), pushing=pushing,
                                hostName=socket.gethostname(), restoreWindows=self.restore_windows,
                                canSwitchDesktop=self.control and not self.protect and not self.paused,
                                clipboard=self.clipboard,
                                video=self.media_ticket if getattr(self.active, "avc", True) else None,
                                remaining=None if self.expires is None else max(0, int(self.expires-time.monotonic()))))

    async def video(self, req):
        import video

        control = self.connection
        target = self.windows.get(req.match_info["id"])
        tier = req.query.get("tier", "1")
        if (control is None or control.closed or target is None or target is not self.active
                or not getattr(target, "avc", True) or self.media_ticket is None or not hmac.compare_digest(
                    req.headers.get("Authorization", "").encode(),
                    ("Bearer " + self.media_ticket).encode())
                or tier not in ("0", "1", "2", "3") or self.paused):
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(max_msg_size=32, compress=False, timeout=1.0)
        await ws.prepare(req)
        if self.connection is not control or control.closed or self.active is not target or self.paused:
            await ws.close()
            return ws
        previous = self.media_owner
        self.media_owner = ws
        if previous is not None:
            await previous.close()

        def alive():
            return (self.media_owner is ws and not ws.closed and self.connection is control
                    and not control.closed and not self.done.is_set() and not self.paused
                    and self.active is target and target.id in self.windows)

        stats = dict(frames=0, bytes=0)

        async def start(config):
            stats.update(config)
            await ws.send_json(config)

        def feedback(delay):
            if alive():
                self.media_delay = delay

        try:
            self.media_delay = 0
            await video.stream(ws, target, int(tier), alive, start, stats, feedback)
        except ConnectionError:
            pass
        except (OSError, EOFError, RuntimeError) as error:
            if alive():
                await ws.close(code=1011, message=b"Video unavailable")
                video.LOG.info("Video fallback: %s", error)
        finally:
            if self.media_owner is ws:
                self.media_owner = None
            if not self.media_stats.full():
                self.media_stats.put_nowait(stats)
            await ws.close()
        return ws

    async def retire(self, window):
        if not self.windows.pop(window.id, None):
            return
        if self.active is window:
            self.active = None
        self.events.put_nowait("窗口已停止共享：" + window.title)
        if not self.windows:
            self.done.set()
        if self.connection and not self.connection.closed:
            with contextlib.suppress(ConnectionError):
                await self.catalog(self.connection)
        async with window.lock:
            await window.stop()

    async def check_window(self, window):
        try:
            async with window.lock:
                if window.listed and window.proc is None:
                    return False
                await window.pipe("check", 2)
                if window.hwnd < 0:
                    return False
                return window.refresh_title()
        except (OSError, EOFError, RuntimeError):
            await self.retire(window)
        return False

    async def refresh_targets(self):
        if self.discover is None:
            return False
        found = self.discover()
        changed = False
        listed = {w.hwnd: w for w in self.windows.values() if w.listed}
        for hwnd, w in listed.items():
            if hwnd not in found or found[hwnd][0] != w.pid:
                await self.retire(w)
                changed = True
        for hwnd, (pid, title, app, width, height, *desktop) in found.items():
            w = listed.get(hwnd)
            if not w or w.pid != pid:
                w = Window(hwnd, pid, title, app)
                w.listed = True
                self.windows[w.id] = w
                changed = True
            label = desktop[0] if desktop else ""
            minimized = len(desktop) > 1 and desktop[1]
            if (w.title, w.desktop_label, w.minimized) != (title, label, minimized):
                w.title, w.desktop_label, w.minimized = title, label, minimized
                changed = True
            if w.proc is None:
                w.w, w.h = width, height
        return changed

    async def watch(self):
        try:
            while not self.done.is_set() and (self.expires is None or time.monotonic() < self.expires):
                await asyncio.sleep(1)
                catalog_changed = await self.refresh_targets()
                changed = await asyncio.gather(*(self.check_window(w) for w in list(self.windows.values())))
                if (catalog_changed or any(changed)) and not self.paused and self.connection and not self.connection.closed:
                    with contextlib.suppress(ConnectionError):
                        await self.catalog(self.connection)
        except Exception:
            logging.exception("Window monitoring stopped")
        finally:
            self.done.set()

    @web.middleware
    async def guard(self, request, handler):
        extra = request.remote != self.peer
        if (self.done.is_set() or request.host != self.authority
                or (extra and (self.trusted is None or request.remote not in self.trusted.entries
                               or request.path.startswith(("/video/","/preview/","/files"))))
                or request.headers.get("Origin", self.origin) != self.origin):
            raise web.HTTPForbidden()
        response = await handler(request)
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                 "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                                 "Content-Security-Policy": "default-src 'self'; connect-src 'self' " +
                                  ("wss://" if self.lan else "ws://") +
                                  self.authority + "; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"})
        return response

    async def preview(self, request):
        if self.paused or not self.bearer(request):
            raise web.HTTPForbidden()
        async with self.preview_slots:
            window = self.windows.get(request.match_info["id"])
            if not window or window.desktop_label or window.minimized or self.paused or self.done.is_set():
                raise web.HTTPNotFound()
            try:
                jpeg = await window.thumbnail()
            except (OSError, EOFError, RuntimeError):
                if not window.listed:
                    await self.retire(window)
                raise web.HTTPGone()
            if self.paused or self.done.is_set() or window.id not in self.windows:
                raise web.HTTPForbidden()
            return web.Response(body=jpeg, content_type="image/jpeg")

    async def stream_cursor(self, ws):
        last = None
        refresh = 0
        while self.connection is ws and not ws.closed and not self.done.is_set():
            target = self.active
            overlay = getattr(target, "cursor_overlay", False)
            sample = getattr(target, "cursor_sample", None)
            if (not self.paused and (overlay or sample)
                    and self.windows.get(target.id) is target):
                state = dict(id=target.id)
                if sample:
                    point, state["cursorShape"] = sample()
                else:
                    point = target.cursor_position()
                if overlay:
                    state["cursor"] = point
                now = time.monotonic()
                if last != state or now >= refresh:
                    await ws.send_json(state)
                    last = state
                    refresh = now + 2
                await asyncio.sleep(1/30)
            else:
                last = None
                await asyncio.sleep(.1)

    async def desktop_access(self, req):
        return await self.trusted.issue(self, req)

    async def session(self, req):
        if req.headers.get("Origin") != self.origin:
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(heartbeat=6, timeout=1, max_msg_size=8192)
        await ws.prepare(req)
        return await self.serve_session(ws, req.headers.get("X-WindowLink-Cursor") == "1",req.remote)

    async def serve_session(self, ws, cursor=False, remote=None):
        try:
            hello = await ws.receive(timeout=8)
        except asyncio.TimeoutError:
            await ws.close(code=4003)
            return ws
        if hello.type != web.WSMsgType.TEXT or self.done.is_set():
            await ws.close()
            return ws
        token = hello.data
        video_requested = token.startswith("app-avc:")
        native = token.startswith("app:")
        if native or video_requested:
            token = token.split(":", 1)[1]
        remote = remote or self.peer
        using_ticket = remote != self.peer or (self.trusted is not None and
                                               self.trusted.accepts(self,remote,token))
        if using_ticket:
            if (native or video_requested or self.trusted is None or not self.trusted.accepts(self,remote,token)
                    or not await self.trusted.verify(remote) or not self.trusted.accepts(self,remote,token)):
                await ws.close(code=4003)
                return ws
        elif not self.accepts(token):
            await ws.close(code=4003)
            return ws
        if self.connection is not None:
            await ws.close(code=4009)
            return ws
        self.connection = ws
        self.controller = remote
        self.media_ticket = secrets.token_urlsafe(24) if video_requested else None
        cursor_task = None
        frame_task = None
        self.events.put_nowait("已连接 " + remote)
        try:
            if not self.lan and (native or video_requested) and self.remember and token == self.token:
                paired = secrets.token_urlsafe(24)
                self.pair_path.parent.mkdir(parents=True, exist_ok=True)
                self.pair_path.write_bytes(hashlib.sha256(paired.encode()).digest())
                await ws.send_json(dict(paired=paired))
            await self.catalog(ws)
            desktops = [w for w in self.windows.values() if hasattr(w, "cursor_position")]
            if desktops and ((native or video_requested) and cursor or
                             any(hasattr(w, "cursor_sample") for w in desktops)):
                for desktop in desktops:
                    desktop.cursor_overlay = (native or video_requested) and cursor
                cursor_task = asyncio.create_task(self.stream_cursor(ws))
            async for msg in ws:
                if (msg.type != web.WSMsgType.TEXT or self.done.is_set()
                        or (using_ticket and remote not in self.trusted.entries)):
                    break
                data = json.loads(msg.data)
                op = data["op"]
                if op == "route" and getattr(self,"rtc",False):
                    if data.get("path") in ("direct","relay"):
                        self.route=data["path"]
                elif op == "ping":
                    await ws.send_json(dict(pong=data["t"], mediaDelay=self.media_delay, protected=bool(self.active and
                                            self.protected(self.active)), paused=self.paused))
                elif op == "videoStats" and self.media_ticket and not self.video_reports.full():
                    self.video_reports.put_nowait(data)
                elif op == "note":
                    self.events.put_nowait("对方：" + str(data["text"])[:256])
                elif op in ("clipGet","clipPut") and self.clipboard and not self.paused:
                    import pyperclip
                    if op=="clipGet":
                        await ws.send_json(dict(clip=pyperclip.paste()[:1024]))
                    elif self.control:
                        pyperclip.copy(str(data["text"])[:1024])
                        await ws.send_json(dict(notice="已发送到电脑剪贴板"))
                elif op == "end":
                    self.done.set()
                    break
                elif op in ("select", "frame"):
                    if frame_task:
                        await frame_task
                        frame_task = None
                    window = self.windows.get(data.get("id"))
                    if op == "select":
                        if window is None:
                            await self.catalog(ws)
                            continue
                        if window.listed and window.minimized and not self.restore_windows:
                            await ws.send_json(dict(selectionRejected=window.id, notice="窗口已最小化，请在电脑开启「最小化后恢复到后台」"))
                            continue
                        if window.listed and self.prepare_target:
                            confirmed = self.control and not self.paused and not self.protect and data.get("switchDesktop") is True
                            error = await self.prepare_target(window, confirmed)
                            if error:
                                await ws.send_json(dict(selectionRejected=window.id, notice=error))
                                await self.refresh_targets()
                                await self.catalog(ws)
                                continue
                        if window.listed and window.proc is None:
                            try:
                                async with window.lock:
                                    await window.start(self.restore_windows)
                            except (OSError, EOFError, RuntimeError, ValueError, asyncio.TimeoutError):
                                await self.retire(window)
                                await ws.send_json(dict(selectionRejected=window.id, notice="这个窗口暂时无法连接"))
                                continue
                        if self.windows.get(window.id) is not window:
                            await self.catalog(ws)
                            continue
                        previous = self.active
                        self.active = window
                        if previous and previous is not window:
                            if previous.hwnd < 0:
                                previous.release()
                            elif previous.listed:
                                if self.media_owner is not None:
                                    await self.media_owner.close()
                                async with previous.lock:
                                    await previous.stop()
                        # Native AVC clients request a JPEG only if video startup stalls.
                        video_first = (self.media_ticket is not None and getattr(window, "avc", True)
                                       and data.get("preferVideo") is True)
                        await self.catalog(ws, pushing=not video_first)
                        if video_first:
                            continue
                    elif window is None or self.active is not window:
                        continue
                    if self.paused:
                        await ws.send_json(dict(paused=True))
                        continue
                    quality = max(30, min(int(data["q"]), 94))
                    # Keep accepting input while a desktop frame encodes off-thread.
                    if op == "frame" and window.hwnd < 0:
                        edge = max(320, min(int(data.get("maxEdge", 1760)), 1760))
                        frame_task = asyncio.create_task(self.desktop_frame(ws, window, quality, edge))
                        continue
                    try:
                        edge = max(320, min(int(data.get("maxEdge", 1760)), 1760))
                        jpeg = await window.frame(quality, (edge, min(1440, edge)))
                    except (OSError, EOFError, RuntimeError, asyncio.TimeoutError):
                        await self.retire(window)
                        if op == "select":
                            await ws.send_json(dict(selectionRejected=window.id, notice="这个窗口暂时无法显示画面"))
                        continue
                    if self.active is not window:
                        continue
                    if self.done.is_set() or ws.closed:
                        break
                    if not self.paused:
                        await ws.send_bytes(jpeg)
                    else:
                        await ws.send_json(dict(paused=True))
                elif self.control and not self.paused and self.active and data.get("id")==self.active.id:
                    window = self.active
                    try:
                        async with (contextlib.nullcontext() if window.hwnd < 0 else window.lock):
                            if self.active is window and not self.paused:
                                if self.protected(window):
                                    await ws.send_json(dict(blocked=True))
                                else:
                                    await self.input(window, data)
                    except (OSError, EOFError, RuntimeError):
                        await self.retire(window)
        except ConnectionResetError:
            pass
        finally:
            self.media_ticket = None
            if frame_task:
                frame_task.cancel()
                await asyncio.gather(frame_task, return_exceptions=True)
            if cursor_task:
                cursor_task.cancel()
                await asyncio.gather(cursor_task, return_exceptions=True)
                for desktop in desktops:
                    desktop.cursor_overlay = False
            if self.media_owner is not None:
                await self.media_owner.close()
            if self.active and self.active.hwnd<0:
                self.active.release()
            if self.active and self.active.listed:
                active = self.active
                self.active = None
                async with active.lock:
                    await active.stop()
            self.connection = None
            self.controller = None
            self.events.put_nowait("连接已断开")
        return ws

    async def desktop_frame(self, ws, window, quality, edge):
        try:
            jpeg = await window.frame(quality, (edge, min(1440, edge)))
        except (OSError, EOFError, RuntimeError, asyncio.TimeoutError):
            await self.retire(window)
            return
        if self.active is window and not self.done.is_set() and not ws.closed:
            if self.paused:
                await ws.send_json(dict(paused=True))
            else:
                await ws.send_bytes(jpeg)

    async def input(self, window, data):
        if window.hwnd<0:
            window.operate(data)
            return
        op = data["op"]
        if op == "text":
            codes = " ".join(str(ord(c)) for c in str(data["text"])[:512])
            await window.pipe("text " + codes)
        elif op == "key" and data["key"] in (33, 34, 35, 36, 37, 38, 39, 40, 46):
            await window.pipe("key " + str(int(data["key"])))
        elif op in ("tap", "right", "down", "up", "move", "scroll"):
            x, y = int(data["x"]), int(data["y"])
            if not 0 <= x < window.w or not 0 <= y < window.h:
                return
            await window.pipe(f"mouse 0 {x} {y}")
            if op == "scroll":
                await window.pipe("mouse 3 0 " + ("1" if data["dy"] > 0 else "-1"))
            for mask in {"tap": (9, 10), "right": (17, 18), "down": (9,), "up": (10,)}.get(op, ()):
                await window.pipe(f"mouse {mask} 0 0")

    async def files(self, request):
        if not self.folder or self.paused or not self.bearer(request):
            raise web.HTTPForbidden()
        name = request.query.get("name")
        if request.method == "GET" and name is None:
            result = []
            for item in self.folder.iterdir():
                with contextlib.suppress(web.HTTPForbidden, OSError):
                    if file_path(self.folder, item.name).is_file() and item.stat().st_size < LIMIT:
                        result.append(dict(name=item.name, size=item.stat().st_size))
            return web.json_response(result)
        path = file_path(self.folder, name)
        if request.method == "GET":
            if not path.is_file() or path.stat().st_size >= LIMIT:
                raise web.HTTPNotFound()
            return web.Response(body=await asyncio.to_thread(path.read_bytes), content_type="application/octet-stream")
        if not self.control or path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".pdf", ".txt", ".csv", ".webp"}:
            raise web.HTTPForbidden()
        content = await request.read()
        try:
            with path.open("xb") as stream:
                stream.write(content)
        except FileExistsError as error:
            raise web.HTTPConflict() from error
        self.events.put_nowait("收到文件：" + name)
        return web.Response(status=201)
