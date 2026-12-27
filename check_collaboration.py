import asyncio
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aiohttp import ClientSession

from check_pairing import TestShare, Fixture


async def run():
    with TemporaryDirectory() as folder, patch("pyperclip.paste", return_value="test") as read, patch("pyperclip.copy") as write:
        share = TestShare("127.0.0.1", "127.0.0.1", True, folder)
        async with ClientSession() as client:
            try:
                await share.start_many([Fixture()], port=21149)
                async with client.ws_connect(share.origin+"/session", origin=share.origin) as ws:
                    await ws.send_str("app:"+share.token)
                    catalog=await ws.receive_json()
                    assert catalog["files"] and not catalog["clipboard"]
                    await share.events.get()
                    await ws.send_json(dict(op="clipGet"))
                    await ws.send_json(dict(op="clipPut",text="blocked"))
                    await ws.send_json(dict(op="note",text="test note"))
                    assert "test note" in await share.events.get()
                    read.assert_not_called()
                    write.assert_not_called()
                    share.clipboard=True
                    await ws.send_json(dict(op="clipGet"))
                    assert (await ws.receive_json())["clip"]=="test"
                    await ws.send_json(dict(op="clipPut",text="accepted"))
                    assert (await ws.receive_json())["notice"]
                    write.assert_called_once_with("accepted")
                    await share.connection.send_json(dict(chat="test reply"))
                    assert (await ws.receive_json())["chat"]=="test reply"
                    headers={"Authorization":"Bearer "+share.token}
                    url=share.origin+"/files?name=sample.txt"
                    assert (await client.put(url,headers=headers,data=b"ok")).status==201
                    assert await (await client.get(url,headers=headers)).read()==b"ok"
                    share.control=False
                    assert (await client.put(url,headers=headers,data=b"no")).status==403
                    await ws.send_json(dict(op="clipPut",text="rejected"))
                    await ws.send_json(dict(op="ping",t=4))
                    assert (await ws.receive_json())["pong"]==4
                    write.assert_called_once()
                print("chat, clipboard opt-in, read-only, upload and download passed")
            finally:
                await share.stop()


if __name__=="__main__":
    asyncio.run(run())
