"""Check native app pairing and revocation on loopback, without a real desktop."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp import ClientSession, WSMsgType
from host import Share


class Fixture:
    id = "fixture"
    hwnd = 1
    listed = False

    async def start(self, restore):
        pass

    async def stop(self):
        pass

    def describe(self):
        return {"id": self.id, "title": "Test", "app": "Test", "w": 2, "h": 2}


class TestShare(Share):
    async def watch(self):
        await self.done.wait()


async def main():
    with TemporaryDirectory() as folder:
        async with ClientSession() as client:
            pair = Path(folder) / "test.pair"
            for mode in ["enroll", "reconnect", "disabled", "revoked"]:
                share = TestShare("127.0.0.1", "127.0.0.1", False, lifetime=None)
                share.remember = mode != "disabled"
                share.pair_path = pair
                if mode == "revoked":
                    pair.unlink()
                try:
                    await share.start_many([Fixture()], port=21149)
                    async with client.ws_connect(share.origin + "/session", origin=share.origin) as ws:
                        if mode == "enroll":
                            key = share.token
                        await ws.send_str("app:" + key)
                        if mode == "enroll":
                            key = (await ws.receive_json())["paired"]
                            assert key.encode() not in pair.read_bytes()
                        if mode in ("enroll", "reconnect"):
                            msg = await ws.receive_json()
                            assert msg["remaining"] is None
                            assert msg["active"] == "fixture" and not msg["control"]
                        else:
                            assert (await ws.receive()).type == WSMsgType.CLOSE
                            assert ws.close_code == 4003
                finally:
                    await share.stop()
                print(mode, "passed")


if __name__ == "__main__":
    asyncio.run(main())
