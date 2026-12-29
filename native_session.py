"""Manage independent Rust remote windows. Credentials travel only on stdin."""
import asyncio
import contextlib
import json
import os
import subprocess

from host import ROOT
from invite import validate


def binary():
    name = "windowlink.exe" if os.name == "nt" else "windowlink"
    paths = (ROOT / "target" / "console" / p / name for p in ("release", "debug"))
    return next((p for p in paths if p.is_file()), None)


class _Pipe:
    def __init__(self, proc, link):
        self.proc = proc
        self.link = link
        self.client = None
        self.session = None

    def write(self, data):
        if isinstance(data, str):
            data = data.encode()
        stream = self.proc.stdin
        if stream.is_closing() or stream.transport.get_write_buffer_size() > 4 * 1024 * 1024:
            raise ConnectionError("原生窗口无响应")
        stream.write(len(data).to_bytes(4, "big") + data)

    async def listen(self, reconnect=False):
        client = None
        try:
            from rtc_client import connect
            try:
                client = await connect(self.link, self.write)
            except ConnectionError:
                if not reconnect:
                    raise
                # The host may still be registering the room after ICE closed.
                await asyncio.sleep(.8)
                client = await connect(self.link, self.write)
            self.client = client
            self.write(json.dumps({"route": client.path}))
            await client.closed.wait()
        except Exception:
            # Neither an invitation nor SDP is suitable for display or logs.
            pass
        finally:
            self.client = None
            if client:
                await client.close()
        self.write(json.dumps({"transportError": "连接已断开，请检查邀请或网络后重试"}))

    async def disconnect(self):
        if self.session:
            self.session.cancel()
            await asyncio.gather(self.session, return_exceptions=True)
            self.session = None

    async def run(self):
        self.session = asyncio.create_task(self.listen())
        try:
            while line := await self.proc.stdout.readline():
                msg = json.loads(line)
                if msg.get("op") == "reconnect":
                    await self.disconnect()
                    self.session = asyncio.create_task(self.listen(reconnect=True))
                elif self.client and not self.client.closed.is_set():
                    try:
                        await self.client.send(line.decode().rstrip("\r\n"))
                    except (OSError, ValueError):
                        await self.client.close()
        finally:
            await self.disconnect()


async def _stop(proc):
    proc.stdin.close()
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()


class Sessions:
    def __init__(self):
        self.windows = {}
        self.closing = False

    async def open(self, text, name=None):
        link, default_name = validate(text)
        executable = binary()
        if self.closing or not executable:
            raise RuntimeError("未安装原生会话窗口")
        pipe = link.startswith("wlrtc:")
        config = {"name": name or default_name}
        config.update({"pipe": True} if pipe else {"link": link})
        proc = await asyncio.create_subprocess_exec(
            str(executable), "--remote", stdin=subprocess.PIPE,
            stdout=subprocess.PIPE if pipe else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            proc.stdin.write((json.dumps(config, ensure_ascii=False)+"\n").encode())
            await proc.stdin.drain()
            if not pipe:
                proc.stdin.close()
            if self.closing:
                raise RuntimeError("正在退出")
            self.windows[proc] = asyncio.create_task(self._monitor(proc, link if pipe else None))
        except BaseException:
            await _stop(proc)
            raise

    async def _monitor(self, proc, link):
        try:
            if link:
                await _Pipe(proc, link).run()
            else:
                await proc.wait()
        except (OSError, ValueError):
            pass
        finally:
            await _stop(proc)
            self.windows.pop(proc, None)

    async def close(self):
        self.closing = True
        tasks = list(self.windows.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # A task cancelled before its first poll never entered _monitor.
        await asyncio.gather(*(_stop(p) for p in self.windows), return_exceptions=True)
        self.windows.clear()


sessions = Sessions()
