"""One native WindowLink viewer transport; the calling window owns reconnection."""
import asyncio
import hashlib
import hmac
import json

import aiohttp
from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription

from rtc_host import RTCIceTransportPolicy, decode_link, timeout


async def _route(pc):
    stats = await pc.getStats()
    for item in stats.values():
        pair = stats.get(getattr(item, "selectedCandidatePairId", None))
        if pair:
            kinds = (stats[pair.localCandidateId].candidateType,
                     stats[pair.remoteCandidateId].candidateType)
            return "relay" if "relay" in kinds else "direct"
    # aiortc 1.15 does not expose ICE pair statistics for SCTP-only sessions.
    ice = pc.sctp.transport.transport
    pair = getattr(getattr(ice, "_connection", None), "_nominated", {}).get(1)
    if pair:
        return "relay" if "relay" in (pair.local_candidate.type, pair.remote_candidate.type) else "direct"
    return ""


class Viewer:
    def __init__(self, incoming):
        self.closed = asyncio.Event()
        self._ready = asyncio.Event()
        self._incoming = incoming
        self._frame = bytearray()
        self._http = aiohttp.ClientSession()
        self._pc = self._ws = self._reader = self._dc = self._cleanup = None
        self.path = ""

    def _lost(self):
        if self._cleanup is None:
            self.closed.set()
            self._ready.set()
            self._cleanup = asyncio.create_task(self._release())

    async def _release(self):
        self._frame.clear()
        if self._reader:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
        # Close SCTP before releasing the signalling room for a new viewer.
        try:
            if self._pc:
                await self._pc.close()
        finally:
            try:
                if self._ws:
                    await self._ws.close()
            finally:
                await self._http.close()

    async def close(self):
        self._lost()
        await asyncio.shield(self._cleanup)

    async def send(self, text):
        if not isinstance(text, str) or len(text.encode()) > 8192:
            raise ValueError("Invalid control message")
        try:
            async with timeout(5):
                while not self.closed.is_set() and self._dc.bufferedAmount > 256 * 1024:
                    await asyncio.sleep(.01)
            if self.closed.is_set() or self._dc.readyState != "open":
                raise ConnectionResetError()
            self._dc.send(text)
        except Exception:
            self._lost()
            raise ConnectionResetError("WebRTC transport closed") from None

    def _receive(self, packet):
        if self.closed.is_set():
            return
        try:
            if isinstance(packet, str):
                self._incoming(packet)
                return
            if (len(packet) < 2 or packet[0] not in (0, 1)
                    or len(self._frame) + len(packet) - 1 > 32 * 1024 * 1024):
                self._lost()
                return
            self._frame.extend(packet[1:])
            if packet[0]:
                data = bytes(self._frame)
                self._frame.clear()
                self._incoming(data)
        except Exception:
            self._lost()

    async def _watch(self):
        try:
            # Non-trickle: after the answer any other message is terminal.
            await self._ws.receive()
        except (aiohttp.ClientError, OSError):
            pass
        finally:
            self._lost()

    async def _start(self, url, room, token, relay):
        def signature(kind, sdp):
            return hmac.digest(token.encode(), f"{kind}:{room}:{sdp}".encode(), "sha256").hex()

        ws = self._ws = await self._http.ws_connect(
            f"{url}/v1/{room}/viewer", heartbeat=12, max_msg_size=256*1024)
        await ws.send_json({"auth": hashlib.sha256(("windowlink:"+token).encode()).hexdigest()})
        ready = await ws.receive_json()
        if ready["type"] != "ready":
            raise ConnectionError()
        servers = [RTCIceServer(urls=s["urls"], username=s.get("username"),
                                credential=s.get("credential")) for s in ready["iceServers"]]
        config = RTCConfiguration(iceServers=servers)
        if relay:
            config.iceTransportPolicy = RTCIceTransportPolicy.RELAY
        pc = self._pc = RTCPeerConnection(config)
        dc = self._dc = pc.createDataChannel("session", ordered=True)
        dc.on("message", self._receive)
        dc.on("close", self._lost)
        dc.on("open", self._ready.set)

        @pc.on("connectionstatechange")
        def changed():
            if pc.connectionState in ("failed", "closed"):
                self._lost()

        await pc.setLocalDescription(await pc.createOffer())
        sdp = pc.localDescription.sdp
        await ws.send_json(dict(type="offer", sdp=sdp, mac=signature("offer", sdp)))
        reply = await ws.receive_json()
        if reply["type"] != "answer" or not hmac.compare_digest(
                signature("answer", reply["sdp"]), reply["mac"]):
            raise ConnectionError()
        await pc.setRemoteDescription(RTCSessionDescription(sdp=reply["sdp"], type="answer"))
        self._reader = asyncio.create_task(self._watch())
        await self._ready.wait()
        if self.closed.is_set():
            raise ConnectionError()
        self.path = await _route(pc)
        if relay and self.path != "relay":
            raise ConnectionError()
        await self.send(token)
        if self.path:
            await self.send(json.dumps({"op": "route", "path": self.path}))


async def connect(link, incoming):
    """Authenticate, negotiate a data channel and deliver JSON text or full JPEG bytes."""
    try:
        invite = decode_link(link)
    except Exception:
        raise ValueError("无效邀请") from None
    if invite["relay"] and RTCIceTransportPolicy is None:
        raise ValueError("强制中继需要 aiortc 1.18")
    viewer = Viewer(incoming)
    try:
        async with timeout(40):
            await viewer._start(**invite)
        return viewer
    except asyncio.CancelledError:
        await viewer.close()
        raise
    except Exception:
        await viewer.close()
        raise ConnectionError("连接失败，请检查邀请与网络") from None
