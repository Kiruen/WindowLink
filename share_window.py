"""Share one explicitly selected desktop window with one Tailscale peer."""
import argparse
import asyncio
import sys

from host import Share, Window


def target_for(handle, pid=None):
    if sys.platform == "win32":
        if not pid:
            raise ValueError("Windows requires the owning --pid")
        return Window(handle, pid, "WindowLink", "Windows")
    if sys.platform.startswith("linux"):
        from x11_window import X11Window
        return X11Window(handle)
    raise RuntimeError("Supported hosts: Windows and Linux X11")


async def run(args):
    share = Share(args.local, args.peer, args.control)
    try:
        await share.start_many([target_for(args.window, args.pid)], restore=False)
        print(share.link, flush=True)
        await share.done.wait()
    finally:
        await share.stop()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("local")
    p.add_argument("peer")
    p.add_argument("window", type=lambda value: int(value, 0))
    p.add_argument("--pid", type=int)
    p.add_argument("--control", action="store_true")
    asyncio.run(run(p.parse_args()))
