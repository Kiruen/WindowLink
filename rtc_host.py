"""Data-channel transport for one explicitly authorized WindowLink session."""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from types import SimpleNamespace
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web
from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
try:
    from aiortc.rtcconfiguration import RTCIceTransportPolicy
except ImportError:  # Ubuntu 22.04 / Python 3.10 / aiortc 1.15
    RTCIceTransportPolicy=None

try:
    from asyncio import timeout
except ImportError:
    from async_timeout import timeout

from host import ROOT, Share


def validate_url(url):
    parts = urlsplit(url)
    if not (parts.hostname and parts.port != 0 and not parts.path and not parts.query
            and not parts.fragment and parts.username is None and
            (parts.scheme == "wss" or (parts.scheme == "ws" and parts.hostname == "127.0.0.1"))):
        raise ValueError("需要 wss:// 信令地址")
    return url


def decode_link(link):
    if not re.fullmatch("wlrtc:[A-Za-z0-9_-]{1,2048}",link):
        raise ValueError("邀请格式无效")
    data = json.loads(base64.urlsafe_b64decode(link[6:]+"==="))
    if (not isinstance(data,dict) or set(data)!={"url","room","token","relay"} or
            not re.fullmatch("[0-9a-f]{32}",data["room"]) or
            not re.fullmatch("[A-Za-z0-9_-]{32}",data["token"]) or type(data["relay"])!=bool):
        raise ValueError("无效邀请")
    validate_url(data["url"])
    return data


async def viewer_site():
    # Only public client files are served. The invite lives in the fragment
    # and no local host control endpoints are registered here.
    app = web.Application()
    assets = {"/"+n:n for n in ("index.html","manager.js","manager.css","rtc.js","app.js","app.css")}
    assets["/"] = "index.html"
    assets["/icons.js"] = "node_modules/lucide/dist/umd/lucide.min.js"

    async def get(req):
        if req.host != req.app["authority"] or req.path not in assets:
            raise web.HTTPNotFound()
        return web.FileResponse(ROOT/assets[req.path], headers={
            "Cache-Control":"no-store", "Referrer-Policy":"no-referrer", "X-Content-Type-Options":"nosniff",
            "Content-Security-Policy":"default-src 'self'; frame-ancestors 'none'; object-src 'none'; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; connect-src wss: ws://127.0.0.1:*"})

    import socket
    sock=socket.socket()
    sock.bind(("127.0.0.1",0))
    app["authority"]="127.0.0.1:"+str(sock.getsockname()[1])
    app.router.add_get("/{name:.*}",get)
    runner=web.AppRunner(app,access_log=None)
    await runner.setup()
    await web.SockSite(runner,sock).start()
    return runner,"http://"+app["authority"]+"/#"


class Channel:
    """Small subset of aiohttp WebSocket used by Share. Bound both directions."""
    def __init__(self, dc):
        self.dc=dc
        self.queue=asyncio.Queue(maxsize=64)
        self.closed=False
        dc.on("message",self.message)
        dc.on("close",self.ended)

    def message(self,data):
        if self.closed:
            return
        if not isinstance(data,str) or len(data.encode())>8192 or self.queue.full():
            self.ended()
            self.dc.close()
            return
        self.queue.put_nowait(SimpleNamespace(type=web.WSMsgType.TEXT,data=data))

    def ended(self):
        self.closed=True
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(None)

    async def close(self,**kwargs):
        if not self.closed:
            self.ended()
            self.dc.close()

    async def receive(self,timeout):
        msg=await asyncio.wait_for(self.queue.get(),timeout)
        return msg or SimpleNamespace(type=web.WSMsgType.CLOSED)

    def __aiter__(self):
        return self

    async def __anext__(self):
        msg = await self.queue.get()
        if msg is None or self.closed:
            raise StopAsyncIteration
        return msg

    async def write(self,data):
        async with timeout(6):
            while not self.closed and self.dc.bufferedAmount>256*1024:
                await asyncio.sleep(.01)
        if self.closed or self.dc.readyState!="open":
            raise ConnectionResetError()
        self.dc.send(data)

    async def send_json(self,data):
        await self.write(json.dumps(data,ensure_ascii=False))

    async def send_bytes(self,data):
        size=16*1024-1
        for i in range(0,len(data),size):
            await self.write(bytes([int(i+size>=len(data))])+data[i:i+size])


class IceShare(Share):
    rtc=True
    route=""

    def __init__(self,control,lifetime,*,relay=False,url=None,key=None):
        super().__init__("127.0.0.1","127.0.0.1",control,lifetime=lifetime)
        self.url=validate_url(url or os.getenv("WINDOWLINK_SIGNAL_URL","").rstrip("/"))
        self.key=key or os.getenv("WINDOWLINK_SIGNAL_KEY","")
        if len(self.key)<32:
            raise ValueError("未配置 WINDOWLINK_SIGNAL_KEY")
        self.room=secrets.token_hex(16)
        if relay and RTCIceTransportPolicy is None:
            raise ValueError("强制中继需要 Python 3.11 和 aiortc 1.18")
        self.relay=relay
        self.peer="WebRTC"
        self.pc=self.signal_task=self.client_task=None
        self.ready=asyncio.Event()

    def mac(self,kind,sdp):
        return hmac.digest(self.token.encode(),f"{kind}:{self.room}:{sdp}".encode(),"sha256").hex()

    async def listen(self,port):
        self.remember=False
        self.signal_task=asyncio.create_task(self.maintain())
        await asyncio.wait_for(self.ready.wait(),15)
        if self.done.is_set():
            raise RuntimeError("信令认证失败或 TURN 不可用")
        payload=dict(url=self.url,room=self.room,token=self.token,relay=self.relay)
        self.link="wlrtc:"+base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")

    async def stop(self):
        self.done.set()
        if self.signal_task:
            self.signal_task.cancel()
            await asyncio.gather(self.signal_task,return_exceptions=True)
        await self.disconnect_peer()
        await super().stop()

    async def disconnect_peer(self):
        pc,self.pc=self.pc,None
        if self.connection is not None:
            await self.connection.close()
        if self.client_task:
            self.client_task.cancel()
            await asyncio.gather(self.client_task,return_exceptions=True)
            self.client_task=None
        if pc:
            # Cancelling the signal reader must not cancel aiortc's shared
            # close future while its connection-state callback is finishing.
            await asyncio.shield(pc.close())
        self.route=""

    async def answer(self,ws,msg,servers):
        sdp=msg["sdp"]
        if not hmac.compare_digest(msg["mac"], self.mac("offer",sdp)):
            raise ValueError("Invalid session description")
        await self.disconnect_peer()
        ice=[RTCIceServer(urls=s["urls"],username=s.get("username"),credential=s.get("credential"))
             for s in servers]
        config=RTCConfiguration(iceServers=ice)
        if self.relay:
            config.iceTransportPolicy=RTCIceTransportPolicy.RELAY
        pc=self.pc=RTCPeerConnection(config)

        @pc.on("datachannel")
        def connected(dc):
            if pc is not self.pc or self.client_task or dc.label!="session" or self.done.is_set():
                dc.close()
                return
            self.client_task=asyncio.create_task(self.serve_session(Channel(dc)))

        @pc.on("connectionstatechange")
        async def changed():
            if self.pc is pc and pc.connectionState in ("closed","failed"):
                await ws.close()

        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp,type="offer"))
        await pc.setLocalDescription(await pc.createAnswer())
        answer=pc.localDescription.sdp
        await ws.send_json(dict(type="answer",sdp=answer,mac=self.mac("answer",answer)))

    async def maintain(self):
        retry=.4
        auth=hashlib.sha256(("windowlink:"+self.token).encode()).hexdigest()
        async with aiohttp.ClientSession() as session:
            while not self.done.is_set():
                try:
                    url=f"{self.url}/v1/{self.room}/host"
                    async with session.ws_connect(url,heartbeat=12,max_msg_size=256*1024) as ws:
                        await ws.send_json(dict(server=self.key,auth=auth))
                        servers=[]
                        async for packet in ws:
                            if packet.type!=web.WSMsgType.TEXT:
                                break
                            data=packet.json()
                            kind=data["type"]
                            if kind in ("ready","joined"):
                                servers=data.get("iceServers",servers)
                                if self.relay and not any("turn:" in str(s["urls"]) or "turns:" in str(s["urls"]) for s in servers):
                                    self.done.set()
                                    self.ready.set()
                                    return
                                self.ready.set()
                                retry=.4
                            elif kind=="offer":
                                async with timeout(15):
                                    await self.answer(ws,data,servers)
                            elif kind=="left":
                                await self.disconnect_peer()
                        if ws.close_code==4003:
                            self.done.set()
                            self.ready.set()
                            return
                except (OSError,aiohttp.ClientError,KeyError,TypeError,ValueError,RuntimeError):
                    pass
                finally:
                    await self.disconnect_peer()
                if not self.done.is_set():
                    self.events.put_nowait("正在重连信令")
                    await asyncio.sleep(retry)
                    retry=min(8,retry*2)
