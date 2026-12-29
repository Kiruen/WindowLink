"""Window Link: Windows session picker and Android controls."""
import asyncio
import errno
import contextlib
import ctypes as c
from _ctypes import COMError
import json
import logging
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import shutil
import socket
import subprocess
import sys
from threading import Thread
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
import time

from host import ROOT, Share, Window
from desktop import Desktop, displays
from invite import open_invite
from PIL import Image, ImageDraw
import pystray

USER = c.windll.user32
USER.SetProcessDpiAwarenessContext(c.c_void_p(-4))
DWM = c.windll.dwmapi
DWM_CLOAKED = 14
DWM_CLOAKED_SHELL = 2
SCR = Path(shutil.which("scrcpy") or ROOT / "target/scrcpy-win64-v5.2/scrcpy.exe")
ADB = os.environ.get("ADB") or shutil.which("adb") or str(Path(os.environ.get("ANDROID_HOME",".")) / "platform-tools/adb.exe")
if not Path(ADB).exists():
    ADB = str(SCR.with_name("adb.exe"))


def app_name(pid):
    kernel = c.windll.kernel32
    kernel.OpenProcess.restype = c.c_void_p
    proc = c.c_void_p(kernel.OpenProcess(0x1000, False, pid))
    if proc:
        try:
            path = c.create_unicode_buffer(1024)
            length = c.c_ulong(len(path))
            if kernel.QueryFullProcessImageNameW(proc, 0, path, c.byref(length)):
                return Path(path.value).stem
        finally:
            kernel.CloseHandle(proc)
    return "Windows"


def cloak(hwnd):
    flags = c.c_ulong()
    DWM.DwmGetWindowAttribute(hwnd, DWM_CLOAKED, c.byref(flags), c.sizeof(flags))
    return flags.value


def virtual_desktop(handle):
    from pyvda import AppView

    view = AppView(hwnd=handle)
    return None if view.is_on_current_desktop() else view.desktop


async def prepare_target(window, confirmed):
    hwnd = c.c_void_p(window.hwnd)
    pid = c.c_ulong()
    USER.GetWindowThreadProcessId(hwnd, c.byref(pid))
    if pid.value != window.pid:
        return "窗口已关闭"
    flags = cloak(hwnd)
    if not flags:
        return None
    if flags != DWM_CLOAKED_SHELL:
        return "窗口暂时无法连接"
    try:
        desktop = virtual_desktop(window.hwnd)
        if desktop is None:
            return "窗口正在切换，请重试"
        if not confirmed:
            return "此窗口需要切换电脑的虚拟桌面，请重新选择"
        desktop.go(allow_set_foreground=False)
    except (COMError, ImportError, OSError, RuntimeError, ValueError):
        return "无法切换电脑虚拟桌面"
    for _ in range(20):
        if not cloak(hwnd):
            return None
        await asyncio.sleep(.05)
    return "电脑虚拟桌面切换超时"


def application_windows(*, sizes=False):
    from ctypes.wintypes import RECT

    result = {}

    @c.WINFUNCTYPE(c.c_int, c.c_void_p, c.c_void_p)
    def visit(handle, _):
        hwnd = c.c_void_p(handle)
        pid = c.c_ulong()
        USER.GetWindowThreadProcessId(hwnd, c.byref(pid))
        if USER.IsWindowVisible(hwnd) and pid.value != os.getpid():
            text = c.create_unicode_buffer(512)
            USER.GetWindowTextW(hwnd, text, len(text))
            if text.value and text.value not in ("Program Manager", "WeaselPanel"):
                desktop_label = ""
                if sizes:
                    minimized = bool(USER.IsIconic(hwnd))
                    flags = cloak(hwnd)
                    if flags:
                        if flags != DWM_CLOAKED_SHELL:
                            return True
                        try:
                            desktop = virtual_desktop(handle)
                            if desktop is None:
                                return True
                            desktop_label = desktop.name or f"桌面 {desktop.number}"
                        except (COMError, ImportError, OSError, RuntimeError, ValueError, AttributeError, KeyError, IndexError):
                            return True
                    rect = RECT()
                    if minimized:
                        rect.right, rect.bottom = 0, 0
                    elif not USER.GetClientRect(hwnd, c.byref(rect)) or not (
                            32 <= rect.right <= 4096 and 32 <= rect.bottom <= 4096):
                        return True
                item = (pid.value, text.value, app_name(pid.value))
                result[handle] = (*item, rect.right, rect.bottom, desktop_label, minimized) if sizes else item
        return True

    USER.EnumWindows(visit, None)
    return result


def windows():
    return displays() | application_windows()


async def capture(*args, timeout=12):
    process = await asyncio.create_subprocess_exec(
        *args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode:
        raise RuntimeError(f"{Path(args[0]).name} 返回 {process.returncode}")
    return out.decode("utf-8", "replace").strip()


class Panel:
    def __init__(self):
        self.root = root = tk.Tk()
        root.title("WindowLink  /  原生客户端与多窗口控制")
        root.geometry("780x770")
        root.minsize(645,610)
        root.protocol("WM_DELETE_WINDOW", self.hide)
        self.closed = False
        self.waiting_for_network = False
        self.tray_ready = False
        self.tray_actions = SimpleQueue()
        self.tray = self.make_tray()
        self.running = set()
        self.active = None
        self.stopping = False
        self.local = ""
        self.peers = {}
        self.selected = {}
        self.folder = None
        self.mirror = None
        style = ttk.Style()
        style.theme_use("vista")
        root.option_add("*Font", ("Microsoft YaHei UI",10))
        head = ttk.Frame(root, padding=(20,16,20,10))
        head.pack(fill="x")
        ttk.Label(head,text="Window Link",font=("Segoe UI",17,"bold")).pack(side="left")
        self.identity = ttk.Label(head,text="Tailscale",foreground="#087365")
        self.identity.pack(side="right")
        pages = ttk.Notebook(root)
        pages.pack(fill="both",expand=True,padx=18)
        share = ttk.Frame(pages,padding=16)
        phone = ttk.Frame(pages,padding=16)
        pages.add(share,text="   共享窗口   ")
        pages.add(phone,text="   Android 控制   ")
        picker_row = self.row(share)
        self.pick = self.action(picker_row,"选择桌面或窗口",self.pick_windows)
        self.target = ttk.Label(picker_row,text="尚未选择",foreground="#087365")
        self.target.pack(side="left",fill="x",expand=True)
        self.peer = self.combo(share,"允许连接的设备")
        row = self.row(share)
        self.control = self.toggle(row,"允许操作")
        self.protect = self.toggle(row,"电脑前台保护")
        self.protect.trace_add("write", self.set_protection)
        self.restore = self.toggle(row,"最小化后恢复到后台")
        row = self.row(share)
        ttk.Label(row,text="共享期限").pack(side="left",padx=(0,8))
        self.durations = {"直到手动结束":None, "15 分钟":900, "30 分钟":1800, "60 分钟":3600, "120 分钟":7200}
        self.lifetime = ttk.Combobox(row,width=14,state="readonly",values=list(self.durations))
        self.lifetime.current(0)
        self.lifetime.pack(side="left")
        row = self.row(share)
        self.action(row,"选择共享目录",self.choose_folder)
        self.action(row,"取消目录共享",lambda:self.choose_folder(True))
        self.folder_name = ttk.Label(row,text="未共享",foreground="#5a6462")
        self.folder_name.pack(side="left")
        row = self.row(share)
        self.remember = self.toggle(row,"允许 App 配对及已配对设备重连",True)
        self.clipboard = self.toggle(row,"共享文本剪贴板")
        self.action(row,"撤销配对",self.revoke)
        row = self.row(share)
        self.lan = self.toggle(row,"局域网直连（Android）")
        self.full_access = self.toggle(row,"完整桌面 + 应用窗口")
        self.options = {widget: str(widget.cget("state")) for frame in share.winfo_children() for widget in [frame, *frame.winfo_children()] if isinstance(widget, (ttk.Checkbutton,ttk.Combobox))}
        self.options[self.pick] = "normal"
        for widget in list(self.options):
            if isinstance(widget,ttk.Checkbutton) and str(widget.cget("variable"))==str(self.protect):
                self.options.pop(widget)
        row = self.row(share)
        self.start = self.action(row,"开始共享",lambda:self.task(self.share()))
        self.action(row,"暂停 / 继续",self.pause)
        self.action(row,"结束共享",self.end)
        self.action(row,"检测线路",lambda:self.task(self.ping()))
        row = self.row(share)
        self.action(row,"复制邀请链接",self.copy)
        self.action(row,"连接电脑",self.join)
        self.action(row,"手机 App 打开",lambda:self.task(self.open_phone()))
        self.action(row,"手机浏览器",lambda:self.task(self.open_phone(False)))
        self.action(row,"刷新窗口和设备",lambda:self.task(self.refresh()))
        row = self.row(share)
        self.message = ttk.Entry(row)
        self.message.pack(side="left",fill="x",expand=True)
        self.action(row,"发送消息",lambda:self.task(self.send_message()))
        self.device = self.combo(phone,"已授权的 ADB 设备")
        row = self.row(phone)
        self.action(row,"刷新设备",lambda:self.task(self.devices()))
        self.action(row,"设备信息",lambda:self.task(self.details()))
        self.action(row,"保存手机截图",lambda:self.task(self.screenshot()))
        self.action(row,"发送文件到下载目录",lambda:self.task(self.push()))
        row = self.row(phone)
        self.readonly = self.toggle(row,"只读投屏",True)
        self.sound = self.toggle(row,"传输声音")
        self.awake = self.toggle(row,"保持唤醒")
        self.record = self.toggle(row,"录制到本机")
        row = self.row(phone)
        self.profile = ttk.Combobox(row,width=18,state="readonly",
                                    values=["均衡 1280 / 30 fps","流畅 1920 / 60 fps","省流 800 / 20 fps"])
        self.profile.current(0)
        self.profile.pack(side="left",padx=(0,10))
        self.action(row,"开始投屏",self.mirror_start)
        self.action(row,"停止投屏",self.mirror_end)
        row = self.row(phone)
        for label, code in [("返回",4),("主页",3),("最近任务",187),("音量减",25),("音量加",24)]:
            self.action(row,label,lambda k=code:self.task(self.key(k)))
        self.logbox = tk.Text(root,height=6,wrap="word",borderwidth=0,bg="#edf4f3",
                              state="disabled",padx=8,pady=6)
        self.logbox.pack(fill="x",padx=18,pady=14)

    def row(self,parent):
        row = ttk.Frame(parent)
        row.pack(fill="x",pady=7)
        return row

    def combo(self,parent,label):
        ttk.Label(parent,text=label).pack(anchor="w")
        box = ttk.Combobox(parent,state="readonly")
        box.pack(fill="x",pady=(3,12))
        return box

    def action(self,row,label,fn):
        button = ttk.Button(row,text=label,command=fn,padding=5)
        button.pack(side="left",padx=(0,8))
        return button

    def toggle(self,row,name,initial=False):
        var = tk.BooleanVar(value=initial)
        ttk.Checkbutton(row,text=name,variable=var).pack(side="left",padx=(0,14))
        return var

    def log(self,message):
        if getattr(self,"console",None):
            self.console.note = message
        self.logbox.configure(state="normal")
        self.logbox.insert("end",time.strftime("%H:%M:%S  ")+message+"\n")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def task(self, operation):
        async def protect():
            try:
                await operation
            except Exception as e:
                logging.exception("Panel action failed")
                self.log(f"未完成：{e!s}" if str(e) else type(e).__name__)
        job = asyncio.create_task(protect())
        self.running.add(job)
        job.add_done_callback(self.running.discard)

    async def devices(self):
        rows = (await capture(ADB,"devices")).splitlines()
        devices = [r.split()[0] for r in rows if r.endswith("\tdevice")]
        self.device.configure(values=devices)
        self.device.set(devices[0] if len(devices)==1 else "")
        self.log(f"已授权手机：{len(devices)}")

    def pick_windows(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("选择共享窗口")
        dialog.geometry("660x540")
        dialog.minsize(460,370)
        dialog.transient(self.root)
        dialog.grab_set()
        outer = ttk.Frame(dialog,padding=16)
        outer.pack(fill="both",expand=True)
        query = tk.StringVar()
        top = self.row(outer)
        ttk.Label(top,text="应用或标题  ").pack(side="left")
        search = ttk.Entry(top,textvariable=query)
        search.pack(side="left",fill="x",expand=True)
        listing = tk.Canvas(outer,highlightthickness=0,bg="white")
        body = ttk.Frame(listing)
        inner = listing.create_window(0,0,anchor="nw",window=body)
        listing.bind("<Configure>",lambda e:listing.itemconfigure(inner,width=e.width))
        body.bind("<Configure>",lambda e:listing.configure(scrollregion=listing.bbox("all")))
        dialog.bind("<MouseWheel>",lambda e:listing.yview_scroll(-int(e.delta/120),"units"))
        bottom = self.row(outer)
        bottom.pack(side="bottom",fill="x")
        summary = ttk.Label(bottom)
        selection = {}
        candidates = {}

        def count():
            summary.configure(text=f"已选 {sum(v.get() for v in selection.values())} 个")

        def render(*_):
            for child in body.winfo_children():
                child.destroy()
            words = query.get().casefold().split()
            for handle,(_,title,app) in candidates.items():
                label = f"{app}    ·    {title}"
                def match(word):
                    chars = iter(label.casefold())
                    return all(ch in chars for ch in word)
                if all(match(word) for word in words):
                    ttk.Checkbutton(body,text=label,variable=selection[handle],command=count,
                                    padding=7).pack(fill="x")
            if not body.winfo_children():
                ttk.Label(body,text="没有匹配的窗口",padding=12).pack()
            listing.yview_moveto(0)
            count()

        def reload():
            keep = {h: candidates[h] for h,v in selection.items() if v.get()} if candidates else self.selected
            candidates.clear()
            candidates.update(windows())
            selection.clear()
            selection.update({h:tk.BooleanVar(value=keep.get(h)==item) for h,item in candidates.items()})
            render()

        def clear():
            for var in selection.values():
                var.set(False)
            count()

        def apply():
            self.selected = {h:candidates[h] for h,var in selection.items() if var.get()}
            names = "、".join(dict.fromkeys(v[2] for v in self.selected.values()))
            self.target.configure(text=f"已选 {len(self.selected)} 项   {names[:40]}" if names else "尚未选择")
            dialog.destroy()

        self.action(bottom,"确定",apply)
        self.action(bottom,"清空",clear)
        self.action(bottom,"刷新",reload)
        summary.pack(side="right")
        scroll = ttk.Scrollbar(outer,orient="vertical",command=listing.yview)
        scroll.pack(side="right",fill="y")
        listing.configure(yscrollcommand=scroll.set)
        listing.pack(fill="both",expand=True)
        query.trace_add("write",render)
        dialog.bind("<Escape>",lambda e:dialog.destroy())
        reload()
        search.focus_set()

    async def refresh(self):
        if not self.active:
            previous = self.peer.get()
            info = json.loads(await capture("tailscale","status","--json"))
            self.local = info["Self"]["TailscaleIPs"][0]
            self.identity.configure(text="Tailscale   "+self.local)
            self.peers = {f"{p['HostName']}   {p['TailscaleIPs'][0]}":p['TailscaleIPs'][0]
                          for p in info.get("Peer",{}).values() if p["Online"] and p.get("TailscaleIPs")}
            self.peer.configure(values=list(self.peers))
            self.peer.set(previous if previous in self.peers else "")
            self.log(f"在线设备：{len(self.peers)}")
        await self.devices()

    def choose_folder(self, clear=False):
        if self.active:
            return self.log("先结束当前共享才能修改目录")
        picked = None if clear else filedialog.askdirectory()
        self.folder = picked or None
        self.folder_name.configure(text=Path(picked).name if picked else "未共享")

    async def ping(self):
        ip = self.peers.get(self.peer.get())
        if ip:
            self.log(await capture("tailscale","ping","--c","2","--timeout","3s",ip))

    async def send_message(self):
        if not self.active or not self.active.connection:
            return self.log("没有已连接的设备")
        msg=self.message.get().strip()[:256]
        if msg:
            await self.active.connection.send_json(dict(chat=msg))
            self.log("我："+msg)
            self.message.delete(0,"end")

    async def share(self):
        self.waiting_for_network = False
        if self.active:
            return
        full = self.full_access.get()
        if (not full and not self.selected) or (not self.lan.get() and self.peer.get() not in self.peers):
            return self.log("请选择窗口与设备")
        is_lan = self.lan.get()
        local, peer = self.local, self.peers.get(self.peer.get())
        if is_lan:
            local = simpledialog.askstring("局域网直连","这台电脑的局域网 IPv4",parent=self.root)
            if not local:
                return
            peer = simpledialog.askstring("局域网直连","手机的局域网 IPv4",parent=self.root)
            if not peer:
                return
        chosen = displays() if full else self.selected
        grants = [(Desktop if hwnd<0 else Window)(hwnd,*item) for hwnd,item in chosen.items()]
        mode = "可操作" if self.control.get() else "只读"
        scope = "完整桌面 + 应用窗口" if full else f"{len(grants)} 个目标"
        details = [f"局域网 · {peer}" if is_lan else self.peer.get(),f"{scope} · {mode}"]
        details.append("共享期限：" + self.lifetime.get())
        if any(h<0 for h in chosen):
            details.append("共享完整显示器，包括通知和其他窗口。桌面控制将使用电脑全局鼠标和键盘。")
        if self.clipboard.get():
            details.append("允许读取文本剪贴板，控制模式也可写入。")
        if self.remember.get() and not is_lan:
            details.append("允许此设备的 App 配对及重连")
        details.extend(f"{w.app} · {w.title[:64]}" for w in grants)
        if self.folder:
            details.append("文件目录："+self.folder)
        if not messagebox.askokcancel("确认共享", "\n".join(details)):
            return
        if full:
            details.append("会话期间，新开启的应用窗口也会出现在对方列表。")
        current = windows()
        if any(current.get(h)!=item for h,item in chosen.items()):
            return self.log("窗口已改变，请重新选择")
        await self.serve(local, peer, grants, full, details[1], lan=is_lan)

    async def serve(self, local, peer, grants, full, label, *, lan=False, session=None):
        share = self.active = session or Share(local,peer,self.control.get(),
                                     self.folder,self.durations[self.lifetime.get()],lan=lan)
        share.protect = self.protect.get()
        share.clipboard = self.clipboard.get()
        share.remember = self.remember.get()
        if (full and getattr(self,"console",None) and not lan and not session and share.control
                and not share.folder and not share.clipboard and share.expires is None):
            share.trusted = self.console.trusted
        if full:
            share.discover = lambda: application_windows(sizes=True)
            share.prepare_target = prepare_target
        self.start.configure(state="disabled")
        for widget in self.options:
            widget.configure(state="disabled")
        try:
            await share.start_many(grants,self.restore.get())
            self.log("正在共享："+label)
            while not share.done.is_set():
                while not share.events.empty():
                    self.log(share.events.get_nowait())
                await asyncio.sleep(.1)
        finally:
            await share.stop()
            self.active = None
            self.start.configure(state="normal")
            for widget,state in self.options.items():
                widget.configure(state=state)
            self.log("共享已结束")

    def set_protection(self,*_):
        if self.active:
            self.active.protect = self.protect.get()
            self.log("电脑前台保护已开启" if self.active.protect else "电脑前台保护已关闭")

    def pause(self):
        if self.active:
            self.active.paused = not self.active.paused
            self.log("已暂停" if self.active.paused else "已继续")

    def end(self):
        if self.waiting_for_network:
            self.waiting_for_network = False
            self.log("已取消等待网络")
        if self.active:
            self.active.done.set()

    def copy(self):
        if self.active and hasattr(self.active,"link"):
            self.root.clipboard_clear()
            self.root.clipboard_append(self.active.link)
            self.log("邀请已复制，仅限选定设备")

    def serial(self):
        if not self.device.get():
            raise ValueError("请先在 Android 控制页选择设备")
        return self.device.get()

    def revoke(self):
        if self.active:
            return self.log("先结束共享，再撤销配对")
        if self.peer.get() not in self.peers:
            return self.log("先选择设备")
        if messagebox.askokcancel("撤销配对",self.peer.get()):
            Share(self.local,self.peers[self.peer.get()],False).pair_path.unlink(missing_ok=True)
            self.log("已撤销此设备配对")

    def join(self):
        link = simpledialog.askstring("连接电脑","粘贴 Tailscale 邀请链接",parent=self.root,show="*")
        if link:
            try:
                open_invite(link)
            except (ValueError,RuntimeError,OSError):
                messagebox.showerror("连接电脑","无法打开邀请，请检查链接及默认浏览器",parent=self.root)

    async def open_phone(self,native=True):
        if not self.active or not hasattr(self.active,"link"):
            return self.log("请先开始共享")
        if self.active.lan and not native:
            return self.log("局域网邀请请用 WindowLink App 打开")
        device = self.serial()
        ips = await capture(ADB,"-s",device,"shell","ip","-o","-4","addr","show")
        if self.active.peer not in re.findall(r"inet ([0-9.]+)/", ips):
            return self.log("手机与所选设备不匹配，或未连接 Tailscale")
        if native:
            await capture(ADB,"-s",device,"shell","am","start","-n","io.windowlink.mobile/.MainActivity",
                          "--es","invitation",self.active.link)
            self.log("已发送到手机 App")
        else:
            await capture(ADB,"-s",device,"shell","am","start","-a","android.intent.action.VIEW",
                          "-d",self.active.link)
            self.log("已发送到手机浏览器")

    async def details(self):
        args = [ADB,"-s",self.serial(),"shell"]
        self.log(await capture(*args,"getprop","ro.product.marketname")+" · Android "+
                 await capture(*args,"getprop","ro.build.version.release")+" · "+
                 await capture(*args,"wm","size"))

    async def key(self,code):
        if self.readonly.get():
            return self.log("手机处于只读模式")
        await capture(ADB,"-s",self.serial(),"shell","input","keyevent",str(code))

    async def screenshot(self):
        device = self.serial()
        path = filedialog.asksaveasfilename(defaultextension=".png",filetypes=[("PNG","*.png")])
        if path:
            result = await asyncio.to_thread(subprocess.check_output,
                [ADB,"-s",device,"exec-out","screencap","-p"],timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
            if not result.startswith(b"\x89PNG"):
                raise ValueError("手机未返回 PNG")
            Path(path).write_bytes(result)
            self.log("截图已保存")

    async def push(self):
        if self.readonly.get():
            return self.log("手机处于只读模式")
        device = self.serial()
        path = filedialog.askopenfilename()
        if path:
            dest = "/sdcard/Download/"+time.strftime("%Y%m%d-%H%M%S-")+Path(path).name
            await capture(ADB,"-s",device,"push",path,dest,timeout=120)
            self.log("已发送："+dest)

    def mirror_start(self):
        if self.mirror and self.mirror.poll() is None:
            return
        if not self.device.get() or not SCR.exists():
            return self.log("请选择已授权设备并确认 scrcpy 5.2 可用")
        width,fps = [(1280,30),(1920,60),(800,20)][self.profile.current()]
        cmd = [str(SCR),"-s",self.serial(),"-m",str(width),"--max-fps",str(fps),
               "--no-clipboard-autosync","--window-title=Window Link / Android"]
        if self.readonly.get():
            cmd.append("--no-control")
        elif self.awake.get():
            cmd.append("--stay-awake")
        if not self.sound.get():
            cmd.append("--no-audio")
        if self.record.get():
            name = filedialog.asksaveasfilename(defaultextension=".mp4",filetypes=[("MP4","*.mp4")])
            if not name:
                return
            cmd.extend(["--record",name])
        self.mirror = subprocess.Popen(cmd,env=dict(os.environ,ADB=ADB),creationflags=subprocess.CREATE_NO_WINDOW)
        self.log("投屏已启动："+("只读" if self.readonly.get() else "可控制"))

    def mirror_end(self):
        if self.mirror and self.mirror.poll() is None:
            @c.WINFUNCTYPE(c.c_int,c.c_void_p,c.c_void_p)
            def close(hwnd,_):
                pid = c.c_ulong()
                USER.GetWindowThreadProcessId(hwnd,c.byref(pid))
                if pid.value == self.mirror.pid:
                    USER.PostMessageW(hwnd,16,0,0)
                return True
            USER.EnumWindows(close,None)

    def quit(self):
        self.closed=True
        self.end()
        self.mirror_end()

    def make_tray(self):
        image = Image.new("RGBA", (64, 64))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((2, 2, 61, 61), radius=13, fill="#106e60")
        draw.rectangle((15, 17, 48, 46), outline="white", width=4)
        draw.line((16, 26, 47, 26), fill="white", width=4)
        draw.line((29, 27, 29, 45), fill="white", width=4)
        items = pystray.Menu(
            pystray.MenuItem("打开 WindowLink", lambda: self.tray_actions.put(self.show), default=True),
            pystray.MenuItem("结束共享", lambda: self.tray_actions.put(self.end),
                             enabled=lambda _: self.active is not None),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出 WindowLink", lambda: self.tray_actions.put(self.quit)),
        )
        return pystray.Icon("WindowLink", image, "WindowLink", items)

    def hide(self):
        if self.tray_ready:
            self.root.withdraw()
        else:
            self.quit()

    def show(self):
        if getattr(self,"console",None):
            self.console.show()
        else:
            self.show_classic()

    def show_classic(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def start_tray(self):
        def ready(icon):
            icon.visible = True
            self.tray_actions.put(self.mark_tray_ready)
        self.tray.run(setup=ready)

    def mark_tray_ready(self):
        self.tray_ready = True

    async def start_paired(self, local, peer):
        self.full_access.set(True)
        self.control.set(True)
        self.remember.set(True)
        self.local = local
        self.identity.configure(text="Tailscale   " + local)
        self.peers = {peer: peer}
        self.peer.set(peer)
        # The Tailscale adapter can become available after Windows logon.
        self.waiting_for_network = True
        notified = False
        while self.waiting_for_network and not self.closed and not self.active:
            try:
                with socket.socket() as probe:
                    probe.bind((local, 0))
                break
            except OSError as error:
                if error.errno not in (errno.EADDRNOTAVAIL, 10049):
                    self.waiting_for_network = False
                    raise
                if not notified:
                    self.log("正在等待 Tailscale 网络，可点结束共享取消")
                    notified = True
                await asyncio.sleep(2)
        else:
            return
        self.waiting_for_network = False
        grants = [Desktop(hwnd, *item) for hwnd, item in displays().items()]
        await self.serve(local, peer, grants, True, "完整桌面 + 应用窗口 · 可操作")

    async def run(self, share_with=None):
        from console_bridge import Console, binary
        self.console = None
        if binary() and "--classic" not in sys.argv:
            self.root.withdraw()
            self.console = Console(self, sys.modules[__name__])
            if not share_with or "--show" in sys.argv:
                self.console.show()
        tray_thread = Thread(target=self.start_tray, name="WindowLink tray", daemon=True)
        tray_thread.start()
        if share_with:
            self.task(self.start_paired(*share_with))
            if Path(ADB).exists():
                self.task(self.devices())
        elif not self.console:
            self.task(self.refresh())
        try:
            while not self.closed:
                while not self.closed:
                    try:
                        action = self.tray_actions.get_nowait()
                    except Empty:
                        break
                    action()
                self.root.update()
                if wake and kernel.WaitForSingleObject(wake, 0) == 0:
                    self.show()
                await asyncio.sleep(.025)
            if self.console:
                await self.console.shutdown()
            await asyncio.gather(*self.running,return_exceptions=True)
        finally:
            self.tray.stop()
            tray_thread.join(timeout=2)
            self.root.destroy()


if __name__ == "__main__":
    import argparse
    from logging.handlers import RotatingFileHandler

    log_dir = Path(os.getenv("LOCALAPPDATA", Path.home())) / "WindowLink"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.WARNING, handlers=[
        RotatingFileHandler(log_dir / "host.log", maxBytes=512000, backupCount=2, encoding="utf-8")
    ], format="%(asctime)s %(levelname)s %(message)s")

    parser = argparse.ArgumentParser()
    parser.add_argument("--classic",action="store_true")
    parser.add_argument("--dev-console",action="store_true")
    parser.add_argument("--show",action="store_true",help="Open the console even when starting a paired share")
    parser.add_argument("--share-with", nargs=2, metavar=("TAILSCALE_IP", "PEER_IP"),
                        help="Start an unlimited desktop and window share with this trusted Tailscale peer")
    args = parser.parse_args()
    kernel = c.windll.kernel32
    kernel.CreateEventW.restype = c.c_void_p
    event_name = "Local\\WindowLink.ShowPanel" + (".Dev" if args.dev_console else "")
    handle = kernel.CreateEventW(None, False, False, event_name)
    exists = kernel.GetLastError() == 183
    wake = c.c_void_p(handle)
    if handle and exists:
        kernel.SetEvent(wake)
    else:
        asyncio.run(Panel().run(args.share_with))
