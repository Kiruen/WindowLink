"""Exercise the negotiated desktop pointer without moving the local mouse."""
import asyncio
import ctypes
from unittest.mock import patch

from aiohttp import ClientSession
from check_pairing import Fixture, TestShare
from desktop import Desktop
from video import command


class CursorFixture(Fixture):
    cursor_overlay = False
    position = (22, 48)

    def cursor_position(self):
        return self.position


def check_monitor_bounds():
    screen = Desktop(-1, 0, "fixture", "fixture")
    screen.monitor = {"left": -1920, "top": 120}
    screen.w, screen.h = 1920, 1080

    def sample(out):
        ci = out._obj
        ci.position.x, ci.position.y, ci.flags = point
        return True

    with patch.object(ctypes.windll.user32, "GetCursorInfo", side_effect=sample):
        for point, expected in [((-1920,120,1),(0,0)), ((-1,1199,1),(1919,1079)),
                                ((0,120,1),None), ((-1,119,1),None), ((-1,120,0),None)]:
            assert screen.cursor_position() == expected
    for enabled in (True, False):
        screen.cursor_overlay = enabled
        args = command("ffmpeg", screen, "dxgi", "libx264", 1280,720,30,2500)
        assert f"draw_mouse={int(not enabled)}" in args[args.index("-i")+1]
    screen.executor.shutdown()


async def main():
    check_monitor_bounds()
    target = CursorFixture()
    share = TestShare("127.0.0.1", "127.0.0.1", False)
    await share.start_many([target], port=21153)
    try:
        async with ClientSession() as client:
            for enabled in (True, False):
                headers = {"X-WindowLink-Cursor":"1"} if enabled else {}
                async with client.ws_connect(share.origin+"/session", origin=share.origin, headers=headers) as ws:
                    await ws.send_str("app-avc:" + share.token)
                    assert (await ws.receive_json())["active"] == target.id
                    if enabled:
                        assert (await ws.receive_json(timeout=1)) == {"id":target.id,"cursor":[22,48]}
                        share.paused = True
                        target.position = (3,4)
                        await asyncio.sleep(.15)
                        await ws.send_json(dict(op="ping", t=4))
                        assert (await ws.receive_json(timeout=1))["paused"]
                        share.paused = False
                        assert (await ws.receive_json(timeout=1))["cursor"] == [3,4]
                        target.position = None
                        assert (await ws.receive_json(timeout=1))["cursor"] is None
                    else:
                        await asyncio.sleep(.1)
                        await ws.send_json(dict(op="ping",t=5))
                        assert (await ws.receive_json(timeout=1))["pong"] == 5
                await asyncio.sleep(.1)
                assert not target.cursor_overlay
    finally:
        await share.stop()
    print("Monitor bounds, hidden cursor, DXGI, pause, resume and legacy session OK")


if __name__ == "__main__":
    asyncio.run(main())
