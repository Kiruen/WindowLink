"""Ensure a stalled desktop frame never queues keyboard events behind it."""
import asyncio
from time import perf_counter

from aiohttp import ClientSession
from check_pairing import Fixture, TestShare


class Screen(Fixture):
    hwnd = -1

    def __init__(self):
        self.lock = asyncio.Lock()
        self.pending = asyncio.Event()
        self.resume = asyncio.Event()
        self.keys = []

    async def frame(self, *args):
        async with self.lock:
            self.pending.set()
            await self.resume.wait()
            return b"frame"

    def operate(self, data):
        self.keys.append(data["text"])

    def release(self):
        pass


async def main():
    screen = Screen()
    share = TestShare("127.0.0.1", "127.0.0.1", True)
    try:
        await share.start_many([screen], port=21157)
        async with ClientSession() as client:
            async with client.ws_connect(share.origin+"/session", origin=share.origin) as ws:
                await ws.send_str(share.token)
                assert (await ws.receive_json())["active"] == screen.id
                await ws.send_json(dict(op="frame", id=screen.id, q=80))
                await asyncio.wait_for(screen.pending.wait(), 2)
                start = perf_counter()
                for i in range(100):
                    await ws.send_json(dict(op="text", id=screen.id, text=str(i)))
                await ws.send_json(dict(op="ping", t=1))
                assert (await ws.receive_json(timeout=2))["pong"] == 1
                assert screen.keys == list(map(str, range(100)))
                print("100 ordered inputs before frame: %.1f ms" % ((perf_counter()-start)*1000))
                screen.resume.set()
                assert await ws.receive_bytes(timeout=2) == b"frame"
    finally:
        screen.resume.set()
        await share.stop()


if __name__ == "__main__":
    asyncio.run(main())
