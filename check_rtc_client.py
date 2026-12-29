"""Headless native viewer integration, synthetic fixture only. Optional local TURN."""
import asyncio
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

from aiohttp import web
from PIL import Image

from check_soak import Fixture
from rtc_client import connect
from rtc_host import IceShare
from signal_server import create_app


async def independent_session(url, key, first):
    other = IceShare(False, 90, url=url, key=key)
    messages = asyncio.Queue()
    client = None
    try:
        await other.start_many([Fixture(True)])
        client = await connect(other.link, messages.put_nowait)
        catalog = json.loads(await asyncio.wait_for(messages.get(), 5))
        assert catalog["active"] != first["active"]
        await client.send(json.dumps(dict(op="ping", t=73)))
        assert json.loads(await asyncio.wait_for(messages.get(), 5))["pong"] == 73
    finally:
        if client:
            await client.close()
        await other.stop()


async def check(turn=None, secret=None):
    key = secrets.token_hex(32)
    runner = web.AppRunner(create_app(server_key=key, turn_urls=[turn] if turn else (),
                                      turn_secret=secret), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    url = f"ws://127.0.0.1:{runner.addresses[0][1]}"
    host = IceShare(False, 90, relay=bool(turn), url=url, key=key)
    incoming = asyncio.Queue()
    client = None
    try:
        await host.start_many([Fixture(True)])
        client = await connect(host.link, incoming.put_nowait)
        catalog = json.loads(await asyncio.wait_for(incoming.get(), 5))
        assert not catalog["control"] and catalog["active"]
        request = json.dumps(dict(op="frame", id=catalog["active"], q=80))
        await client.send(request)
        frame = await asyncio.wait_for(incoming.get(), 8)
        assert isinstance(frame, bytes) and len(frame)>16384
        with Image.open(io.BytesIO(frame)) as image:
            assert image.size == (1280, 720) and image.format=="JPEG"
            image.load()
        assert client.path == host.route == ("relay" if turn else "direct")
        if not turn:
            await independent_session(url, key, catalog)
            assert not client.closed.is_set()
            print("Second independent session closed; checking the first remains connected")
        await client.send(json.dumps(dict(op="ping", t=37)))
        assert json.loads(await asyncio.wait_for(incoming.get(), 5))["pong"] == 37
        host.paused = True
        await client.send(request)
        assert json.loads(await asyncio.wait_for(incoming.get(), 5))["paused"]
        await host.stop()
        await asyncio.wait_for(client.closed.wait(), 5)
        await client.close()
        print("Native", client.path, "JPEG bytes:", len(frame), "ping/pause/revoke passed")
    finally:
        if client:
            await client.close()
        if not host.done.is_set():
            await host.stop()
        await runner.cleanup()


if __name__=="__main__":
    proc = turn = secret = None
    try:
        if "--turn" in sys.argv:
            secret = secrets.token_hex(32)
            binary = Path("target") / ("wlturn.exe" if os.name=="nt" else "wlturn")
            proc = subprocess.Popen([str(binary)] + (["--tcp"] if "--tcp" in sys.argv else []),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                env={**os.environ, "WINDOWLINK_TURN_SECRET": secret})
            turn = proc.stdout.readline().decode().strip()
            assert turn.startswith("turn:")
        asyncio.run(asyncio.wait_for(check(turn, secret), 55))
    finally:
        if proc:
            proc.stdin.close()
            proc.wait(timeout=5)
