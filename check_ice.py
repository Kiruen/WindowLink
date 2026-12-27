"""Real browser to aiortc, synthetic target only. No desktop or invitations logged."""
import asyncio
import os
import secrets
import time
import subprocess
import sys
from aiohttp import web
from playwright.async_api import async_playwright

from check_soak import Fixture
from rtc_host import IceShare, viewer_site, decode_link
from signal_server import create_app


async def check(relay=False):
    key=secrets.token_hex(32)
    turn=os.getenv("WINDOWLINK_TEST_TURN")
    server=create_app(server_key=key,turn_urls=[turn] if turn else (),
                      turn_secret=os.getenv("WINDOWLINK_TEST_SECRET"))
    runner=web.AppRunner(server,access_log=None)
    await runner.setup()
    site=web.TCPSite(runner,"127.0.0.1",0)
    await site.start()
    url="ws://127.0.0.1:"+str(runner.addresses[0][1])
    viewer,prefix=await viewer_site()
    restricted="--viewer-relay" in sys.argv
    share=IceShare(False,120,relay=relay and not restricted,url=url,key=key)
    target=Fixture(True)
    try:
        await share.start_many([target])
        assert decode_link(share.link)["room"]==share.room
        assert not hasattr(share,"runner")
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(channel="msedge",headless=True,args=["--no-proxy-server"])
            page=await browser.new_page()
            if restricted:
                # Model a client whose network policy only permits TURN. Host
                # still uses default ICE selection, not forced relay mode.
                await page.add_init_script("""window.RTCPeerConnection = class extends RTCPeerConnection {
                  constructor(options){super({...options,iceTransportPolicy:"relay"})}
                };""")
            page.on("pageerror",lambda e:print("page error:",str(e).split("wlrtc:")[0][:120]))
            start=time.monotonic()
            await page.goto(prefix+share.link)
            try:
                for _ in range(240):
                    if await page.evaluate("frames>0"):
                        break
                    await asyncio.sleep(.1)
                else:
                    raise AssertionError("No browser frame")
                print("First JPEG (ms):",round((time.monotonic()-start)*1000),flush=True)
                assert await page.evaluate("ws.readyState===1 && info && !info.control")
                for _ in range(60):
                    if share.route:
                        break
                    await asyncio.sleep(.1)
                print("Path:",share.route,"samples:",target.index,flush=True)
                assert share.route==("relay" if relay else "direct")
                assert share.connection is not None
                share.paused=True
                await asyncio.sleep(.5)
                before=target.index
                await asyncio.sleep(.8)
                assert before==target.index
                share.paused=False
                old=share.connection
                print("Closing ICE transport",flush=True)
                await asyncio.wait_for(share.pc.close(),6)
                print("Waiting for fresh session",flush=True)
                for _ in range(350):
                    if share.connection is not None and old is not share.connection and target.index>before:
                        break
                    await asyncio.sleep(.1)
                else:
                    raise AssertionError("No reconnection")
                print("Pause, resume, reconnection OK",flush=True)
                await share.stop()
                assert not share.connection and not share.pc
                print("Revoked OK",flush=True)
            except Exception:
                print("State",await page.evaluate("() => [document.getElementById('state')?.textContent,ws?.readyState]"),
                      "pc",share.pc and share.pc.connectionState, "connection",share.connection is not None)
                raise
            finally:
                await browser.close()
    finally:
        await share.stop()
        await viewer.cleanup()
        await runner.cleanup()


async def watchdog():
    await asyncio.sleep(25)
    for task in asyncio.all_tasks():
        coro=task.get_coro()
        while coro and hasattr(coro,"cr_code"):
            frame=coro.cr_frame
            print(coro.cr_code.co_name,frame.f_lineno if frame else "",end=" ")
            coro=coro.cr_await
        print(flush=True)


async def run():
    task=asyncio.create_task(watchdog())
    try:
        await asyncio.wait_for(check("--turn" in sys.argv),55)
    finally:
        task.cancel()


if __name__=="__main__":
    proc=None
    try:
        if "--turn" in sys.argv:
            secret=os.environ["WINDOWLINK_TEST_SECRET"]=secrets.token_hex(32)
            proc=subprocess.Popen(["target/wlturn.exe"]+(["--tcp"] if "--tcp" in sys.argv else []),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                env={**os.environ,"WINDOWLINK_TURN_SECRET":secret})
            os.environ["WINDOWLINK_TEST_TURN"]=proc.stdout.readline().decode().strip()
        asyncio.run(run())
    finally:
        if proc:
            proc.stdin.close()
            proc.wait(timeout=5)
