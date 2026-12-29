"""Exercise a disposable trusted-device grant without sharing the real desktop."""
import asyncio
from pathlib import Path
import sys
import tempfile

from check_soak import Fixture
from console_bridge import capture
from host import Share
from trusted import Trusted


async def main(local, original, controller):
    with tempfile.TemporaryDirectory() as temp:
        trusted=Trusted(capture,Path(temp)/"test.json")
        binding=await trusted.lookup(controller)
        share=Share(local,original,True,lifetime=100)
        share.trusted=trusted
        target=Fixture(True)
        try:
            await share.start_many([target],port=21141)
            print("Listening",flush=True)
            while not share.done.is_set():
                action=await asyncio.to_thread(sys.stdin.readline)
                if action.strip()=="allow":
                    trusted.update(controller,binding)
                    assert await trusted.verify(controller)
                elif action.strip()=="revoke":
                    trusted.update(controller,None)
                    assert not await trusted.verify(controller)
                else:
                    break
                print("Applied",flush=True)
        finally:
            await share.stop()


if __name__=="__main__":
    asyncio.run(main(*sys.argv[1:]))
