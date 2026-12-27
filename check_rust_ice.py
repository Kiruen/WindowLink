"""End-to-end test using the Rust binary, a local test window and two Edge pages."""
import asyncio
import json
import multiprocessing as mp
import os
import secrets
import sys
import time
import tkinter as tk
from pathlib import Path

from aiohttp import web
from playwright.async_api import async_playwright
from rtc_host import viewer_site
from signal_server import create_app


def fixture(title,ready):
    root=tk.Tk()
    root.title(title)
    root.geometry("410x222+24+70")
    root.configure(bg="#229977")
    tk.Label(root,text="WindowLink test 0123456789",font=("Segoe UI",18)).pack()
    root.update()
    ready.set()
    root.mainloop()


async def run(title):
    key=secrets.token_hex(32)
    relay="--turn" in sys.argv
    turn=None
    options={}
    if relay:
        secret=secrets.token_hex(32)
        turn=await asyncio.create_subprocess_exec("target/wlturn.exe",stdin=-1,stdout=-1,
            env={**os.environ,"WINDOWLINK_TURN_SECRET":secret})
        options=dict(turn_secret=secret,turn_urls=[(await turn.stdout.readline()).decode().strip()])
    server=web.AppRunner(create_app(server_key=key,**options),access_log=None)
    await server.setup()
    await web.TCPSite(server,"127.0.0.1",0).start()
    url="ws://127.0.0.1:"+str(server.addresses[0][1])
    viewer,prefix=await viewer_site()
    exe=max(Path("target/console/debug").rglob("windowlink-*.exe"),key=lambda f:f.stat().st_mtime)
    env={**os.environ,"WINDOWLINK_SIGNAL_URL":url,"WINDOWLINK_SIGNAL_KEY":key,"WL_FIXTURE_TITLE":title}
    if relay:
        env["WL_FIXTURE_RELAY"]="1"
    proc=await asyncio.create_subprocess_exec(str(exe),"fixture_session","--ignored","--nocapture",
        env=env,stdout=-1)

    async def value(kind):
        while line:=await proc.stdout.readline():
            if b"WL_PIPE:" in line:
                return json.loads(line.split(b"WL_PIPE:",1)[1])[kind]
        raise AssertionError("Local agent exited early")

    try:
        async with async_playwright() as pw:
            browser=await pw.chromium.launch(channel="msedge",args=["--no-proxy-server"])
            try:
                sender=await browser.new_page()
                sender.on("response",lambda r:print("resource",r.status))
                sender.on("websocket",lambda ws:print("websocket requested"))
                sender.on("pageerror",lambda e:print("script failure",type(e).__name__))
                await sender.goto(await asyncio.wait_for(value("test_page"),12))
                await asyncio.sleep(.55)
                print("Agent state:",await sender.evaluate("document.querySelector('output')?.textContent"))
                link=await asyncio.wait_for(value("clipboard"),12)
                print("Local Rust endpoint ready",flush=True)
                receiver=await browser.new_page()
                start=time.monotonic()
                await receiver.goto(prefix+link)
                for _ in range(200):
                    if await receiver.evaluate("frames>0 && !info.control && ws.path"):
                        break
                    await asyncio.sleep(.1)
                else:
                    print("Viewer:", await receiver.evaluate("document.getElementById('state').textContent"))
                    raise AssertionError("No frames")
                path=await receiver.evaluate("ws.path")
                assert path==("relay" if relay else "direct")
                print("Rust window / Edge",path,"first sample ms",round((time.monotonic()-start)*1000),flush=True)
                await sender.close()
                assert await asyncio.wait_for(proc.wait(),8)==0
                print("Sender close revokes session",flush=True)
            finally:
                await browser.close()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        if turn:
            turn.stdin.close()
            await turn.wait()
        await server.cleanup()
        await viewer.cleanup()


if __name__=="__main__":
    title="WindowLink test "+secrets.token_hex(8)
    ready=mp.Event()
    fixture_proc=mp.Process(target=fixture,args=(title,ready),daemon=True)
    fixture_proc.start()
    try:
        assert ready.wait(10)
        asyncio.run(run(title))
    finally:
        fixture_proc.terminate()
        fixture_proc.join(4)
