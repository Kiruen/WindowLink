"""Private line-delimited IPC for the native Rust window, never a network API."""
import asyncio
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import webbrowser

from host import ROOT, Share, Window
from invite import open_invite


def binary():
    name = "windowlink.exe" if os.name == "nt" else "windowlink"
    paths = [ROOT/"target"/"console"/p/name for p in ("release","debug")]
    return next((p for p in paths if p.is_file()), None)


async def capture(*args):
    p = await asyncio.create_subprocess_exec(*args, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    try:
        out, _ = await asyncio.wait_for(p.communicate(), 9)
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()
    if p.returncode:
        raise RuntimeError(Path(args[0]).name + " 操作失败")
    return out.decode(errors="replace").strip()


class Console:
    def __init__(self, panel=None, win=None):
        self.panel, self.win = panel, win
        self.adb = win.ADB if win else shutil.which("adb")
        self.scr = str(win.SCR) if win else shutil.which("scrcpy")
        self.mirror = self.proc = self.job = self.linux_share = None
        self.assist = None
        self.viewer = None
        self.local = ""
        self.peers, self.devices, self.catalog = {}, [], {}
        self.note = "就绪"
        self.opening = False

    @property
    def active(self):
        return self.panel.active if self.panel else self.linux_share

    def emit(self, **obj):
        if self.proc and self.proc.returncode is None:
            self.proc.stdin.write((json.dumps(obj,ensure_ascii=False)+"\n").encode())

    def show(self):
        if self.proc and self.proc.returncode is None:
            self.emit(focus=True)
        elif not self.opening:
            self.opening = True
            self.panel.task(self.run())

    def targets(self):
        if self.win:
            return self.win.windows()
        from x11_window import available
        return available()

    async def refresh(self):
        self.local, self.peers, self.devices = "", {}, []
        try:
            data = json.loads(await capture("tailscale","status","--json"))
            self.local = data["Self"]["TailscaleIPs"][0]
            for p in (data.get("Peer") or {}).values():
                if p.get("Online") and p.get("TailscaleIPs"):
                    self.peers[p["TailscaleIPs"][0]] = p["HostName"]
        except (OSError, RuntimeError, ValueError, IndexError, KeyError, TypeError):
            self.note = "Tailscale 未连接"
        if self.adb and Path(self.adb).is_file():
            try:
                rows = (await capture(self.adb,"devices")).splitlines()
                self.devices = [r.split()[0] for r in rows if r.endswith("\tdevice")]
            except (OSError,RuntimeError):
                self.note = "ADB 暂不可用"
        self.emit(info=dict(name=socket.gethostname(), local=self.local, peers=self.peers,
                            devices=self.devices, windows=bool(self.win)))

    async def share(self, msg):
        rtc = msg.get("rtc",False)
        lan = msg["lan"] and not rtc
        local = msg["local"] if lan else self.local
        peer = msg["peer"]
        if not rtc and not lan and peer not in self.peers:
            raise ValueError("请重新选择在线设备")
        handles = msg["targets"]
        full = bool(self.win and msg["full"])
        if not full:
            current = self.targets()
            if not handles or any(h not in self.catalog or self.catalog[h]!=current.get(h) for h in handles):
                raise ValueError("窗口已改变，请重新选择")
        minutes = msg["minutes"]
        if minutes not in (15,30,60,120,0):
            raise ValueError("共享期限无效")
        if rtc:
            from rtc_host import IceShare
            session = IceShare(msg["control"],minutes*60 or None,relay=msg["relay"])
        if self.win:
            p = self.panel
            grants = self.win.displays() if full else {h:self.catalog[h] for h in handles}
            targets = [(self.win.Desktop if h<0 else Window)(h,*v) for h,v in grants.items()]
            p.control.set(msg["control"])
            p.restore.set(msg["restore"])
            p.remember.set(not lan and not rtc and msg["remember"])
            p.clipboard.set(msg["clip"])
            p.protect.set(msg["protect"])
            p.lifetime.set(next(k for k,v in p.durations.items() if v==(minutes*60 or None)))
            await p.serve(local,peer,targets,full,"完整桌面" if full else "所选窗口",lan=lan,
                          session=session if rtc else None)
        else:
            from x11_window import X11Window
            s = self.linux_share = session if rtc else Share(local,peer,msg["control"],lifetime=minutes*60 or None,lan=lan)
            s.clipboard = msg["clip"]
            try:
                await s.start_many([X11Window(h) for h in handles],restore=False)
                await s.done.wait()
            finally:
                await s.stop()
                self.linux_share = None

    async def supervise(self, serial, args, control, sound):
        # The phone owns the lifetime of this grant. Remove the temporary
        # forward once connected; it is not needed by the live socket.
        writer = None
        try:
            prefix = (self.adb,"-s",serial,"forward")
            self.note = "等待手机确认本次协助"
            port = int(await capture(*prefix,"tcp:0","localabstract:io.windowlink.mobile.assist"))
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1",port),3)
            finally:
                await capture(*prefix,"--remove","tcp:"+str(port))
            writer.write(bytes([int(control) | int(sound)<<1]))
            if await asyncio.wait_for(reader.read(1),32)!=b"\x01":
                self.note = "未获授权，请在手机上开启「接受电脑协助」"
                return
            self.mirror = subprocess.Popen(args,env=dict(os.environ,ADB=self.adb),
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            self.control_serial = serial if control else None
            self.note = "投屏中 · " + ("可操作" if control else "只读")
            while self.mirror.poll() is None:
                writer.write(b"\x00")
                if await asyncio.wait_for(reader.read(1),4)!=b"\x00":
                    break
                await asyncio.sleep(.5)
            self.note = "投屏失败，请检查 scrcpy 版本" if self.mirror.returncode else "协助已结束"
        except (RuntimeError,ValueError,OSError):
            self.note = "协助请求未完成，请检查手机授权和 ADB 连接"
        finally:
            if writer:
                writer.close()
            if self.mirror and self.mirror.poll() is None:
                self.mirror.terminate()
                await asyncio.to_thread(self.mirror.wait)
            self.mirror = None
            self.assist = None

    async def stop_assist(self):
        if self.assist:
            task=self.assist
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            self.assist=None
            self.note="协助已结束"

    async def dispatch(self, msg):
        op, s = msg["op"], self.active
        if op=="refresh":
            await self.refresh()
        elif op=="join":
            try:
                link=msg["link"].strip()
                if link.startswith("wlrtc:"):
                    from rtc_host import decode_link, viewer_site
                    decode_link(link)
                    if self.viewer is None:
                        self.viewer=await viewer_site()
                    if not await asyncio.to_thread(webbrowser.open,self.viewer[1]+link):
                        raise RuntimeError()
                else:
                    await asyncio.to_thread(open_invite,link)
                self.note = "已打开远程会话"
            except (OSError,ValueError,RuntimeError,TypeError,ImportError):
                self.note = "请检查邀请、组件和默认浏览器"
        elif op=="targets":
            self.catalog = self.targets()
            self.emit(targets=[[h,v[1]] for h,v in self.catalog.items()])
        elif op=="start" and not s and not self.job and not getattr(self.panel,"waiting_for_network",False):
            self.job = asyncio.create_task(self.share(msg))
        elif op=="stop":
            if self.panel:
                self.panel.end()
            elif s:
                s.done.set()
        elif op=="pause" and s:
            s.paused = not s.paused
        elif op=="protect" and s and self.win:
            s.protect = msg["enabled"]
        elif op=="copy" and s and hasattr(s,"link") and not s.done.is_set():
            self.emit(clipboard=s.link)
        elif op=="chat" and s and s.connection and not s.connection.closed:
            await s.connection.send_json(dict(chat=msg["text"][:256]))
        elif op=="revoke" and not s and msg["peer"] in self.peers:
            Share(self.local,msg["peer"],False).pair_path.unlink(missing_ok=True)
            self.note = "已撤销配对"
        elif op=="mirror_stop":
            await self.stop_assist()
        elif op in ("mirror","send","key"):
            serial = msg["serial"]
            if serial not in self.devices:
                raise ValueError("请选择已授权设备")
            if op=="mirror" and not self.assist:
                if not self.scr or not Path(self.scr).is_file():
                    raise ValueError("未安装 scrcpy")
                size, fps = [(1280,30),(1920,60),(800,20)][msg["quality"]]
                args = [self.scr,"-s",serial,"-m",str(size),"--max-fps",str(fps),
                        "--no-clipboard-autosync","--window-title=WindowLink / Android"]
                if not msg["control"]:
                    args.append("--no-control")
                elif msg["awake"]:
                    args.append("--stay-awake")
                if not msg["sound"]:
                    args.append("--no-audio")
                self.assist = asyncio.create_task(self.supervise(serial,args,msg["control"],msg["sound"]))
            elif op=="send" and s and hasattr(s,"link"):
                ips = await capture(self.adb,"-s",serial,"shell","ip","-o","-4","addr","show")
                if s.peer not in re.findall(r"inet ([0-9.]+)/",ips):
                    raise ValueError("所选手机与受邀设备不匹配")
                await capture(self.adb,"-s",serial,"shell","am","start","-n",
                              "io.windowlink.mobile/.MainActivity","--es","invitation",s.link)
                self.note = "已发送到手机 App"
            elif op=="key" and self.mirror and serial==self.control_serial and msg["code"] in (4,3,187,24,25):
                await capture(self.adb,"-s",serial,"shell","input","keyevent",str(msg["code"]))
        elif op=="folder" and self.panel and not s:
            self.panel.choose_folder(msg["clear"])
        elif op=="classic" and self.panel:
            self.panel.show_classic()

    async def state(self):
        last = None
        while True:
            if self.job and self.job.done():
                task, self.job = self.job, None
                try:
                    task.result()
                    self.note = "共享已结束"
                except Exception as exc:
                    self.note = "共享启动失败：" + (str(exc)[:80] or type(exc).__name__)
            s = self.active
            if s and not self.panel:
                while not s.events.empty():
                    self.note = s.events.get_nowait()
            state = dict(active=bool(s), ready=hasattr(s,"link"), paused=bool(s and s.paused),
                         signal=os.getenv("WINDOWLINK_SIGNAL_URL",""),
                         route=getattr(s,"route","lan" if s and s.lan else "tail"),
                         connected=bool(s and s.connection is not None and not s.connection.closed),
                         peer=s.peer if s else "", control=bool(s and s.control), mirror=bool(self.assist),
                         protect=bool(s and s.protect), note=self.note,
                         waiting=getattr(self.panel,"waiting_for_network",False),
                         folder=getattr(self.panel,"folder",None) or "")
            if state!=last:
                self.emit(state=state)
                last=state
            await asyncio.sleep(.2)

    async def shutdown(self):
        if self.viewer:
            await self.viewer[0].cleanup()
            self.viewer=None
        await self.stop_assist()
        if self.proc and self.proc.returncode is None:
            proc = self.proc
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except asyncio.TimeoutError:
                proc.terminate()
                await proc.wait()
        if self.job:
            await asyncio.gather(self.job,return_exceptions=True)

    async def run(self):
        try:
            self.proc = await asyncio.create_subprocess_exec(str(binary()), "--pipe", stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except OSError:
            if self.panel:
                self.panel.show_classic()
            raise
        finally:
            self.opening = False
        state = asyncio.create_task(self.state())
        try:
            while line := await self.proc.stdout.readline():
                try:
                    await self.dispatch(json.loads(line))
                except (KeyError,ValueError,RuntimeError,OSError,TypeError) as exc:
                    self.note = str(exc)[:90] or "操作失败"
        finally:
            state.cancel()
            await asyncio.gather(state,return_exceptions=True)
            self.proc.stdin.close()
            code = await self.proc.wait()
            self.proc = None
            await self.stop_assist()
            if self.panel and not self.panel.closed and (code or not self.panel.tray_ready):
                self.panel.show_classic()
            if not self.panel:
                if self.viewer:
                    await self.viewer[0].cleanup()
                if self.active:
                    self.active.done.set()
                if self.job:
                    await self.job


if __name__=="__main__":
    asyncio.run(Console().run())
