"""Exercise mouse and touch on synthetic frames; never send input to the OS."""
import asyncio
import io
from pathlib import Path

from aiohttp import web
from PIL import Image
from playwright.async_api import async_playwright


async def check():
    root = Path(__file__).resolve().parent
    raw = io.BytesIO()
    Image.new("RGB", (320, 240), "#28bc72").save(raw, "JPEG")
    controls, sockets = [], []
    errors = []
    targets = [dict(id=name, key=name, app="Fixture", title=name, w=320, h=240, preview=False)
               for name in ("one", "two")]
    targets[0]["desktop"]=True

    async def session(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        assert (await ws.receive()).data == "fixture"
        sockets.append(ws)
        await ws.send_json(dict(windows=targets, control=True, active="one"))
        async for packet in ws:
            data = packet.json()
            if data["op"] == "ping":
                await ws.send_json(dict(pong=data["t"], paused=False, protected=False))
            elif data["op"] == "frame":
                await ws.send_bytes(raw.getvalue())
            elif data["op"] == "select":
                await ws.send_json(dict(windows=targets, control=True, active=data["id"]))
            else:
                controls.append(data)
        return ws

    app = web.Application()
    for url, path in [("/", "index.html"), ("/icons.js", "node_modules/lucide/dist/umd/lucide.min.js"),
                      *((f"/{name}",name) for name in ["app.js","app.css","manager.js","manager.css","rtc.js"])]:
        async def file(request, source=path):
            return web.FileResponse(root/source)
        app.router.add_get(url, file)
    app.router.add_get("/session", session)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel="msedge",headless=True,args=["--no-proxy-server"])
            page = await browser.new_page(viewport={"width":1100,"height":750}, has_touch=True,accept_downloads=True)
            page.on("pageerror",lambda err:errors.append(str(err)))
            page.set_default_timeout(4000)
            await page.goto(f"http://127.0.0.1:{runner.addresses[0][1]}/#fixture")
            await page.wait_for_function("frames>0")
            assert await page.evaluate("image.getContext('2d').getImageData(10,10,1,1).data[1]>155")
            rect = await page.locator("#surface").bounding_box()
            x, y = rect["x"]+100, rect["y"]+120
            ws = sockets[-1]
            def button(name):
                return page.get_by_title(name,exact=True)

            async def range_input(name, value):
                await page.get_by_label(name,exact=True).evaluate(
                    "(e,n)=>{e.value=n;e.dispatchEvent(new Event('input'))}",value)
            async def drain():
                await page.evaluate("()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r())))")
                await asyncio.sleep(.025)
                result = controls[:]
                controls.clear()
                return [packet["op"] for packet in result]

            await page.mouse.move(x,y)
            assert await drain() == ["move"]
            for shape in ("text","pointer","ew-resize","crosshair","default","text"):
                await ws.send_json(dict(id="one",cursorShape=shape))
                await page.wait_for_function("shape=>getComputedStyle(ink).cursor===shape",arg=shape)
            await ws.send_json(dict(id="two",cursorShape="default"))
            await ws.send_json(dict(id="one",cursorShape="none"))
            await drain()
            assert await page.evaluate("getComputedStyle(ink).cursor") == "text"
            await page.mouse.down()
            await page.mouse.move(x+155,y+97,steps=8)
            await page.mouse.up()
            ops = await drain()
            assert ops[0]=="down" and ops[-1]=="up" and set(ops[1:-1])=={"move"}, ops
            await page.mouse.click(x,y,button="right")
            assert await drain() == ["right"]
            await page.mouse.wheel(0,130)
            assert await drain() == ["scroll"]
            await page.keyboard.press("Control+a")
            await asyncio.sleep(.08)
            assert controls==[dict(op="shortcut",id="one",key="a")],controls
            controls.clear()
            await page.keyboard.down("Control")
            await page.mouse.wheel(0,-400)
            await page.keyboard.up("Control")
            await page.wait_for_function("zoom>2")
            assert await drain()==[]
            assert await page.evaluate("""([x,width])=>{
                const r=surface.getBoundingClientRect();
                return Math.abs((x-r.left)*320/r.width - 100*320/width)<1
            }""",[x,rect["width"]])
            before=await page.evaluate("dx")
            await page.mouse.down(button="middle")
            await page.mouse.move(x-48,y)
            await page.mouse.up(button="middle")
            assert await drain()==[]
            assert abs(await page.evaluate("dx")-before+48)<2
            await button("显示").click()
            await range_input("缩放比例",175)
            assert await page.evaluate("zoom===1.75")
            await button("适应窗口").click()
            await button("键盘").click()
            assert await button("发送").is_disabled()
            await page.locator("textarea").fill("测试")
            assert await page.locator(".count").text_content()=="2 / 512"
            await page.keyboard.press("Escape")
            await button("键盘").click()
            assert await page.locator("textarea").input_value()=="测试"
            await page.keyboard.press("Control+Enter")
            assert await drain()==["text"]
            await page.keyboard.press("Escape")
            await page.mouse.move(x,y)
            await drain()
            for event in ("blur","pointercancel","lostpointercapture"):
                await page.mouse.down()
                await page.evaluate("""type=>{
                    if(type==='blur')window.dispatchEvent(new Event(type));
                    else surface.dispatchEvent(new PointerEvent(type,{pointerId:[...points.keys()][0]}));
                }""",event)
                await page.mouse.up()
                ops = await drain()
                assert ops==["down","up"],(event,ops)
            await page.mouse.down()
            await page.keyboard.press("Alt+ArrowRight")
            await page.mouse.up()
            await page.wait_for_function("info.id==='two' && !surface.style.pointerEvents")
            assert await drain()==["down","up"]
            assert await page.evaluate("getComputedStyle(ink).cursor")=="default"
            await button("更多").click()
            await button("冻结").click()
            await page.wait_for_function("paused&&!pendingFrame")
            red=io.BytesIO()
            Image.new("RGB",(320,240),"#ed4422").save(red,"JPEG")
            await ws.send_bytes(red.getvalue())
            await page.mouse.click(x,y)
            assert await drain()==[]
            assert await page.evaluate("image.getContext('2d').getImageData(10,10,1,1).data[1]>155")
            await page.locator("#resume").click()
            await page.wait_for_function("!paused&&state.textContent==='控制中'")
            await button("更多").click()
            await button("录制").click()
            await page.wait_for_function("document.querySelector('#stopRecord time').textContent!=='00:00'")
            await page.evaluate("""()=>{
              window.captureEvents=[];
              for(const kind of ["error","dataavailable","stop"]){
                recording.addEventListener(kind,e=>captureEvents.push([kind,e.data?.size,e.error?.name]));
              }
            }""")
            await page.locator("#stopRecord").click()
            await page.wait_for_function("recording===null")
            assert await page.evaluate("captureEvents.some(e=>e[0]==='dataavailable'&&e[1]>64)")
            assert await page.locator("#stopRecord").is_hidden()
            await button("显示").click()
            await page.screenshot(path=root/"target/ux-desktop.png")
            await button("收起").click()
            print("Desktop: anchored zoom, temporary pan, slider, shortcuts, drafts, freeze, recording OK")
            await page.set_viewport_size({"width":390,"height":844})
            await page.wait_for_function("surface.clientWidth<=390")
            await drain()
            await page.touchscreen.tap(180,390)
            assert await drain()==["tap"]
            cdp = await page.context.new_cdp_session(page)
            for op,points in [("touchStart",[dict(x=180,y=390)]),("touchMove",[dict(x=180,y=450)]),("touchEnd",[])]:
                await cdp.send("Input.dispatchTouchEvent",{"type":op,"touchPoints":points})
            assert await drain()==["scroll"]
            for op,pair in [("touchStart",[110,210]),("touchMove",[60,260]),("touchEnd",[])]:
                await cdp.send("Input.dispatchTouchEvent",{"type":op,"touchPoints":[dict(x=i,y=420) for i in pair]})
            await page.wait_for_function("zoom>1.9")
            assert abs(await page.evaluate("dx")-35)<3
            assert await drain()==[]
            await button("显示").tap()
            await button("适应窗口").tap()
            await button("更多").tap()
            await range_input("笔宽",9)
            await page.screenshot(path=root/"target/ux-mobile.png")
            assert await page.evaluate("document.body.scrollWidth<=innerWidth && panel.scrollWidth<=panel.clientWidth")
            await button("本地标注").tap()
            await page.touchscreen.tap(180,390)
            assert await drain()==[]
            painted="""(()=>{const p=pos({clientX:180,clientY:390});return pen.getImageData(p.x,p.y,1,1).data[3]>200})()"""
            assert await page.evaluate(painted)
            assert await page.evaluate("sketches.get(info.id)[0].width===9")
            await button("更多").tap()
            await button("撤销标注").tap()
            assert not await page.evaluate(painted)
            await button("重做标注").tap()
            assert await page.evaluate(painted)
            await button("清除标注").tap()
            assert not await page.evaluate(painted)
            await button("重做标注").tap()
            assert await page.evaluate(painted)
            await button("收起").tap()
            await button("触控").tap()
            print("Mobile: two-finger focus, pen point and width, undo, redo and clear recovery OK")
            await page.evaluate("info.control=false")
            await page.mouse.click(180,390)
            await page.mouse.wheel(0,100)
            await page.touchscreen.tap(180,390)
            assert await drain()==[]
            assert not errors,errors
            await browser.close()
            print("Mouse hover, cursor feedback, drag, right-click, wheel, cancel/blur, switch, touch, read-only OK")
    finally:
        await runner.cleanup()


if __name__=="__main__":
    asyncio.run(check())
