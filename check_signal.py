"""Exercise authenticated signaling and optional real TURN allocation on loopback."""
import asyncio
import base64
import hmac
import os
import secrets
import sys
import time
from pathlib import Path

from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from signal_server import MAX_SDP, TURN_SECONDS, create_app


async def expect_close(ws, code):
    msg = await ws.receive(timeout=3)
    assert msg.type == WSMsgType.CLOSE and msg.data == code, (msg.type, ws.close_code)


async def signal(url, secret):
    key, room, auth = secrets.token_hex(32), secrets.token_hex(16), secrets.token_hex(32)
    for invalid in (dict(server_key=""), dict(server_key=key, turn_urls=[url]),
                    dict(server_key=key, turn_urls=[url], turn_secret=key),
                    dict(server_key=key, stun_urls=["http://not-stun"])):
        try:
            create_app(**invalid)
        except ValueError:
            continue
        raise AssertionError("invalid server settings accepted")
    app = create_app(server_key=key, stun_urls=["stun:localhost:3478"], turn_urls=[url], turn_secret=secret)
    async with TestClient(TestServer(app)) as client:
        async def connect(role="viewer", **kwargs):
            ws = await client.ws_connect(f"/v1/{room}/{role}")
            await ws.send_json({"auth": auth, **kwargs})
            return ws

        async def check_ice(ws, kind):
            msg = await ws.receive_json(timeout=3)
            assert msg["type"] == kind
            stun, turn = msg["iceServers"]
            assert stun == {"urls": "stun:localhost:3478"} and turn["urls"] == url
            u = turn["username"]
            assert 0 < int(u.split(":")[0]) - time.time() <= TURN_SECONDS
            assert base64.b64decode(turn["credential"]) == hmac.digest(secret.encode(), u.encode(), "sha1")
            return turn

        await expect_close(await connect(), 4001)
        await expect_close(await connect("host"), 4003)
        await expect_close(await connect("host", server="invalid"), 4003)
        host = await connect("host", server=key)
        host_ice = await check_ice(host, "ready")
        await expect_close(await connect("host", server=key), 4009)
        await expect_close(await connect(auth=secrets.token_hex(32)), 4003)
        viewer = await connect()
        viewer_ice = await check_ice(viewer, "ready")
        fresh = await check_ice(host, "joined")
        assert len({c["username"] for c in [host_ice, viewer_ice, fresh]}) == 3
        await expect_close(await connect(), 4009)
        for src, dst, kind in [(viewer, host, "offer"), (host, viewer, "answer")]:
            packet = {"type": kind, "sdp": "v=0\r\n", "mac": secrets.token_hex(32)}
            await src.send_json({**packet, "extra": "must not be relayed"})
            assert await dst.receive_json(timeout=3) == packet
        for invalid in [{"type":"answer", "sdp":"test", "mac":"a"*64}, {"type":"offer", "sdp":"test"},
                        {"type":"offer", "sdp":"A"*(MAX_SDP+1), "mac":"a"*64}]:
            await viewer.send_json(invalid)
            await expect_close(viewer, 4003)
            assert await host.receive_json(timeout=3) == {"type":"left"}
            viewer = await connect()
            await check_ice(viewer, "ready")
            await check_ice(host, "joined")
        mac = secrets.token_hex(32)
        for _ in range(29):
            await viewer.send_json({"type": "offer", "sdp":"v=0\r\n", "mac":mac})
            assert (await host.receive_json(timeout=3))["type"] == "offer"
            await host.send_json({"type": "answer", "sdp":"v=0\r\n", "mac":mac})
            assert (await viewer.receive_json(timeout=3))["type"] == "answer"
        await viewer.send_json({"type": "offer", "sdp":"v=0\r\n", "mac":mac})
        assert (await host.receive_json(timeout=3))["type"] == "offer"
        await host.send_json({"type":"answer", "sdp":"v=0\r\n", "mac":mac})
        await expect_close(host, 4008)
        await expect_close(viewer, 4001)
        host = await connect("host", server=key)
        await check_ice(host, "ready")
        viewer = await connect()
        await check_ice(viewer, "ready")
        await check_ice(host, "joined")
        await host.close()
        await expect_close(viewer, 4001)
        await expect_close(await connect(), 4001)
    short = create_app(server_key=key, room_seconds=.25)
    async with TestClient(TestServer(short)) as client:
        host = await connect("host", server=key)
        assert await host.receive_json(timeout=3) == {"type":"ready","iceServers":[]}
        await expect_close(host, 4008)
    print("Signal auth, exclusivity, SDP & MAC forwarding, rejoin, expiry and ICE credentials OK")
    return fresh, viewer_ice


async def relay(credentials):
    from aioice.turn import create_turn_endpoint

    class Receiver(asyncio.DatagramProtocol):
        def __init__(self):
            self.packets = asyncio.Queue()

        def datagram_received(self, data, addr):
            self.packets.put_nowait((data, addr))

    endpoints = []
    try:
        for c in credentials:
            port = int(c["urls"].split("?")[0].rsplit(":",1)[1])
            transport = c["urls"].rsplit("=",1)[1]
            endpoint = await create_turn_endpoint(Receiver, ("127.0.0.1",port), c["username"], c["credential"],
                                                  transport=transport)
            endpoints.append(endpoint)
        (left, a), (right, b) = endpoints
        one, two = left.get_extra_info("sockname"), right.get_extra_info("sockname")
        assert one != two and one[0] == two[0] == "127.0.0.1"
        # Both endpoints must first install TURN permissions for each other.
        for _ in range(6):
            left.sendto(b"left",two)
            right.sendto(b"right",one)
            await asyncio.sleep(.1)
            if not a.packets.empty() and not b.packets.empty():
                break
        assert await a.packets.get() == (b"right",two)
        assert await b.packets.get() == (b"left",one)
        print(f"Pion TURN/{transport}: two authenticated allocations and bidirectional loopback payloads OK")
    finally:
        for transport, _ in endpoints:
            transport.close()
        await asyncio.sleep(.2)


async def main():
    secret = secrets.token_hex(32)
    if "--turn" not in sys.argv:
        await signal("turn:localhost:3478?transport=udp", secret)
        return
    exe = Path(__file__).parent / "target" / ("wlturn.exe" if os.name == "nt" else "wlturn")
    args = ["--tcp"] if "--tcp" in sys.argv else []
    proc = await asyncio.create_subprocess_exec(str(exe), *args, stdin=asyncio.subprocess.PIPE,
          stdout=asyncio.subprocess.PIPE, env={**os.environ, "WINDOWLINK_TURN_SECRET":secret})
    try:
        url = (await asyncio.wait_for(proc.stdout.readline(),5)).decode().strip()
        assert url.startswith("turn:127.0.0.1:")
        assert url.endswith("transport=tcp" if args else "transport=udp")
        credentials = await signal(url, secret)
        await asyncio.wait_for(relay(credentials),10)
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(),5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()


if __name__ == "__main__":
    asyncio.run(main())
