"""Single-process, authenticated WebRTC rendezvous. No media or SDP storage."""
import asyncio
import base64
from collections import deque
from dataclasses import dataclass, field
import hmac
import json
import os
import re
import secrets
import time

from aiohttp import web, WSMsgType

TOKEN = re.compile("[0-9a-f]{64}")
MAX_SDP = 96 * 1024
MAX_ROOMS = 128
TURN_SECONDS = 600


def secret(value, name):
    if not isinstance(value, str) or not re.fullmatch("[A-Za-z0-9_=-]{32,256}", value):
        raise ValueError(f"{name} must contain 32 to 256 URL-safe ASCII characters")
    return value.encode("ascii")


def ice_urls(values, kind):
    pattern = rf"{kind}s?:(?:[\w.-]+|\[[a-fA-F0-9:]+\])(?::([0-9]{{1,5}}))?"
    if kind == "turn":
        pattern += r"(?:\?transport=(?:udp|tcp))?"
    result = []
    for value in values:
        match = re.fullmatch(pattern, value, re.ASCII)
        if not match or (match[1] and not 1 <= int(match[1]) <= 65535):
            raise ValueError(f"Invalid {kind.upper()} URL")
        result.append(value)
    return result


def parse(message):
    if message.type == WSMsgType.TEXT:
        try:
            data = json.loads(message.data)
            if isinstance(data, dict):
                return data
        except (ValueError, RecursionError):
            pass
    return {}


def throttle(times, limit):
    now = time.monotonic()
    while times and times[0] <= now - 60:
        times.popleft()
    if len(times) >= limit:
        return True
    times.append(now)
    return False


@dataclass
class Room:
    host: web.WebSocketResponse
    auth: str = field(repr=False)
    viewer: web.WebSocketResponse | None = None
    joins: deque = field(default_factory=deque)
    awaiting_answer: bool = False


def create_app(*, server_key, stun_urls=(), turn_urls=(), turn_secret=None, room_seconds=86400):
    key = secret(server_key, "WINDOWLINK_SIGNAL_KEY")
    stun = ice_urls(stun_urls, "stun")
    turn = ice_urls(turn_urls, "turn")
    shared = secret(turn_secret, "WINDOWLINK_TURN_SECRET") if turn else None
    if shared == key:
        raise ValueError("Signal and TURN secrets must be different")
    if room_seconds <= 0:
        raise ValueError("Invalid room lifetime")
    rooms = {}
    sockets = set()
    attempts = deque()

    def servers():
        entries = [{"urls": url} for url in stun]
        if turn:
            # coturn REST credentials are short-lived and unrelated to the room ID.
            user = f"{int(time.time()) + TURN_SECONDS}:{secrets.token_hex(12)}"
            password = base64.b64encode(hmac.digest(shared, user.encode(), "sha1")).decode()
            entries.extend(dict(urls=url, username=user, credential=password) for url in turn)
        return entries

    async def relay(ws, room, host):
        messages = deque()
        async for msg in ws:
            if throttle(messages, 30):
                return await ws.close(code=4008)
            data = parse(msg)
            kind = "answer" if host else "offer"
            sdp, mac = data.get("sdp"), data.get("mac")
            if (data.get("type") != kind or not isinstance(sdp, str) or not 0 < len(sdp) <= MAX_SDP
                    or not isinstance(mac, str) or not TOKEN.fullmatch(mac)):
                return await ws.close(code=4003)
            peer = room.viewer if host else room.host
            if not peer or peer.closed or (host and not room.awaiting_answer):
                continue
            if not host and room.awaiting_answer:
                return await ws.close(code=4009)
            room.awaiting_answer = not host
            await asyncio.wait_for(peer.send_json(dict(type=kind, sdp=sdp, mac=mac)), 5)

    async def authenticate(ws, name, host):
        data = parse(await asyncio.wait_for(ws.receive(), 5))
        auth = data.get("auth")
        if not isinstance(auth, str) or not TOKEN.fullmatch(auth):
            return await ws.close(code=4003)
        room = rooms.get(name)
        if host:
            candidate = data.get("server")
            if not isinstance(candidate, str) or not candidate.isascii() or not hmac.compare_digest(candidate.encode(), key):
                return await ws.close(code=4003)
            if room is not None or len(rooms) >= MAX_ROOMS:
                return await ws.close(code=4009)
            room = rooms[name] = Room(ws, auth)
        else:
            if room is None or room.host.closed:
                return await ws.close(code=4001)
            if not hmac.compare_digest(room.auth, auth):
                return await ws.close(code=4003)
            if room.viewer is not None:
                return await ws.close(code=4009)
            if throttle(room.joins, 30):
                return await ws.close(code=4008)
            room.viewer = ws
        try:
            await ws.send_json(dict(type="ready", iceServers=servers()))
            if not host:
                await room.host.send_json(dict(type="joined", iceServers=servers()))
            await asyncio.wait_for(relay(ws, room, host), room_seconds)
        finally:
            if host:
                rooms.pop(name, None)
                if room.viewer is not None:
                    await room.viewer.close(code=4001)
            else:
                room.awaiting_answer = False
                room.viewer = None
                if not room.host.closed and rooms.get(name) is room:
                    await room.host.send_json(dict(type="left"))

    async def handler(request):
        name = request.match_info["room"]
        if not re.fullmatch("[0-9a-f]{32}", name) or request.query:
            raise web.HTTPBadRequest()
        if len(sockets) >= MAX_ROOMS * 2 + 32 or throttle(attempts, MAX_ROOMS * 4):
            raise web.HTTPTooManyRequests()
        ws = web.WebSocketResponse(heartbeat=20, timeout=1, compress=False, max_msg_size=128 * 1024)
        sockets.add(ws)
        try:
            await ws.prepare(request)
            try:
                await authenticate(ws, name, request.match_info["role"] == "host")
            except asyncio.TimeoutError:
                await ws.close(code=4008)
            except ConnectionError:
                await ws.close()
            return ws
        finally:
            sockets.discard(ws)

    async def stop(_):
        await asyncio.gather(*(s.close(code=1001) for s in tuple(sockets) if s.prepared))

    app = web.Application()
    app.router.add_get("/v1/{room}/{role:host|viewer}", handler, allow_head=False)
    app.on_shutdown.append(stop)
    return app


def main():
    def urls(name):
        return [part.strip() for part in os.getenv(name, "").split(",") if part.strip()]

    app = create_app(server_key=os.getenv("WINDOWLINK_SIGNAL_KEY"),
                     stun_urls=urls("WINDOWLINK_STUN_URLS"),
                     turn_urls=urls("WINDOWLINK_TURN_URLS"),
                     turn_secret=os.getenv("WINDOWLINK_TURN_SECRET"))
    web.run_app(app, host="127.0.0.1", port=int(os.getenv("WINDOWLINK_SIGNAL_PORT", "21139")),
                access_log=None, print=None)


if __name__ == "__main__":
    main()
