"""WindowLink desktop launcher for Ubuntu X11."""
import asyncio
import json
import sys

import gi
gi.require_version("Gtk","3.0")
from gi.repository import Gtk, Gdk
from Xlib import display, X
from invite import open_invite
from share_window import Share, target_for


class Panel(Gtk.Window):
    def __init__(self):
        super().__init__(title="WindowLink")
        self.set_default_size(490,320)
        self.set_border_width(20)
        self.closed = False
        self.active = self.task = None
        self.connect("delete-event",self.close_panel)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=11)
        self.add(box)
        def add(widget):
            box.pack_start(widget,False,False,0)
            return widget
        def button(label, action):
            b = Gtk.Button(label=label)
            b.connect("clicked",lambda *_: action())
            return b
        add(Gtk.Label(label="连接电脑",xalign=0))
        row = add(Gtk.Box(spacing=8))
        self.link = Gtk.Entry(placeholder_text="Tailscale 邀请链接",visibility=False)
        row.pack_start(self.link,True,True,0)
        row.add(button("连接",self.join))
        self.link.connect("activate",lambda *_:self.join())
        add(Gtk.Separator())
        add(Gtk.Label(label="共享本机窗口",xalign=0))
        self.windows = add(Gtk.ComboBoxText())
        self.peers = add(Gtk.ComboBoxText())
        self.control = add(Gtk.CheckButton(label="允许远程鼠标操作"))
        row = add(Gtk.Box(spacing=8))
        self.refresh_btn = button("刷新",self.refresh)
        row.add(self.refresh_btn)
        self.start_btn = button("开始共享",self.toggle)
        row.add(self.start_btn)
        self.copy_btn = button("复制邀请链接",self.copy)
        row.add(self.copy_btn)
        self.copy_btn.set_sensitive(False)
        self.status = add(Gtk.Label(label="",xalign=0,wrap=True))
        self.show_all()
        self.refresh()

    def close_panel(self,*_):
        self.closed = True
        if self.active:
            self.active.done.set()
        return True

    def join(self):
        try:
            open_invite(self.link.get_text())
            self.link.set_text("")
        except (ValueError,RuntimeError,OSError):
            self.status.set_text("无法打开邀请，请检查链接及默认浏览器")

    def copy(self):
        if self.active and hasattr(self.active,"link"):
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(self.active.link,-1)
            self.status.set_text("已复制邀请链接")

    def refresh(self):
        self.windows.remove_all()
        self.peers.remove_all()
        self.start_btn.set_sensitive(False)
        try:
            d = display.Display()
            try:
                prop = d.screen().root.get_full_property(d.intern_atom("_NET_CLIENT_LIST"),X.AnyPropertyType)
                for xid in prop.value if prop else []:
                    win = d.create_resource_object("window",int(xid))
                    if win.get_attributes().map_state != X.IsViewable:
                        continue
                    title = win.get_full_property(d.intern_atom("_NET_WM_NAME"),X.AnyPropertyType)
                    name = title.value.decode(errors="replace") if title else win.get_wm_name()
                    if name and name != "WindowLink":
                        self.windows.append(str(xid),name[:50])
            finally:
                d.close()
        except Exception:
            self.status.set_text("无法读取 X11 窗口")
        self.windows.set_active(0)
        self.refresh_btn.set_sensitive(False)
        asyncio.create_task(self.network())

    async def network(self):
        try:
            proc = await asyncio.create_subprocess_exec("tailscale","status","--json",stdout=asyncio.subprocess.PIPE)
            data = json.loads((await proc.communicate())[0])
            self.local = data["Self"]["TailscaleIPs"][0]
            for p in data["Peer"].values():
                if p["Online"] and p.get("TailscaleIPs"):
                    ip = p["TailscaleIPs"][0]
                    self.peers.append(ip,p["HostName"]+"  "+ip)
            self.peers.set_active(0)
            self.status.set_text("Tailscale  "+self.local)
            self.start_btn.set_sensitive(bool(self.windows.get_active_id() and self.peers.get_active_id()))
        except (KeyError,OSError,ValueError,TypeError,IndexError):
            self.status.set_text("请先连接 Tailscale")
        finally:
            self.refresh_btn.set_sensitive(True)

    def toggle(self):
        if self.active:
            self.active.done.set()
        elif self.task is None:
            self.task = asyncio.create_task(self.serve())

    async def serve(self):
        controls = (self.windows,self.peers,self.control,self.refresh_btn)
        for c in controls:
            c.set_sensitive(False)
        try:
            self.active = Share(self.local,self.peers.get_active_id(),self.control.get_active())
            await self.active.start_many([target_for(int(self.windows.get_active_id()))],restore=False)
            self.start_btn.set_label("结束共享")
            self.copy_btn.set_sensitive(True)
            self.status.set_text("共享中")
            while not self.active.done.is_set():
                while not self.active.events.empty():
                    self.status.set_text(self.active.events.get_nowait())
                await asyncio.sleep(.1)
            self.status.set_text("共享已结束")
        except Exception as exc:
            self.status.set_text("无法共享："+str(exc)[:90])
        finally:
            if self.active:
                await self.active.stop()
            self.active = self.task = None
            self.start_btn.set_label("开始共享")
            self.copy_btn.set_sensitive(False)
            for c in controls:
                c.set_sensitive(True)


async def main():
    panel = Panel()
    while not panel.closed:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        await asyncio.sleep(.02)
        if "--check" in sys.argv and panel.refresh_btn.get_sensitive():
            print("GTK OK; windows",len(panel.windows.get_model()),"peers",len(panel.peers.get_model()))
            panel.close_panel()
    if panel.task:
        await panel.task
    panel.destroy()


if __name__=="__main__":
    asyncio.run(main())
