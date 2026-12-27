"""Isolated text motion fixture. Only aggregate metrics, never a desktop or invitation."""
import argparse
import asyncio
import json
from pathlib import Path
import subprocess
import time

from PIL import Image, ImageDraw, ImageFont
import video
from host import Window, Share


class Fixture(Window):
    def __init__(self, single=False):
        super().__init__(42 if single else -1, 0, "WindowLink • Scroll test", "Fixture")
        self.w, self.h = 1280, 720
        self.native_jpeg = False
        self.index = 0
        self.base = Image.new("RGB", (1280, 720), "#1d1e22")
        self.page = Image.new("RGB", (680, 5500), "#27282c")
        font = ImageFont.truetype("consola.ttf", 15)
        for img in (self.base, self.page):
            draw = ImageDraw.Draw(img)
            for i in range(img.height // 20):
                draw.text((14, i*20), f"{i:03d}  {i**5:013d}    async fn render(frame: u32) -> usize {{",
                          font=font, fill=("#dde1e6", "#71dab6", "#ffcc91")[i % 3])

    async def start(self, restore):
        pass

    def release(self):
        pass

    def refresh_title(self):
        return False

    async def pipe(self, cmd, n=0):
        assert cmd == "check"

    def video_sources(self):
        return ("raw",)

    def sample(self):
        i = self.index % 180
        self.index += 1
        offset = 43*i if i < 100 else (i * 1579 % 4700 if i < 148 else 0)
        self.base.paste(self.page.crop((0, offset, 680, offset+720)), (600, 0))
        return self.base.tobytes("raw", "BGRX")

    async def raw_frame(self):
        return self.sample()


def report(**data):
    line = json.dumps(data)
    print(line, flush=True)
    with args.log.open("a", encoding="utf-8") as file:
        print(line, file=file)


async def phone():
    share = Share(args.local, args.peer, False, lan=True, lifetime=args.seconds + 60)
    lags = []

    async def watchdog():
        while True:
            before = time.monotonic()
            await asyncio.sleep(.05)
            lags.append(round(1000 * (time.monotonic() - before) - 50))

    async def path_probe():
        while True:
            before = time.monotonic()
            ping = await asyncio.create_subprocess_exec("ping", "-n", "1", "-w", "950", args.peer,
                stdout=asyncio.subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
            output, _ = await ping.communicate()
            report(probe=round(time.monotonic()-start, 2), ok=b"TTL=" in output,
                   probeMs=round(1000*(time.monotonic()-before)))
            await asyncio.sleep(1)

    probes = []
    try:
        await share.start_many([Fixture(args.single)])
        result = subprocess.run([args.adb, "-s", args.serial, "shell", "am", "start", "-n",
            "io.windowlink.mobile/.MainActivity", "--es", "invitation", share.link],
            capture_output=True, timeout=12)
        if result.returncode:
            raise RuntimeError("Could not start Android fixture")
        start = time.monotonic()
        probes = [asyncio.create_task(watchdog()), asyncio.create_task(path_probe())]
        fault = 0
        while not share.done.is_set():
            r = await asyncio.wait_for(share.video_reports.get(), 20)
            elapsed = round(time.monotonic()-start, 2)
            r.pop("id", None)
            report(seconds=elapsed, ack=share.media_delay, loopMax=max(lags, default=0), **r)
            lags.clear()
            while not share.media_stats.empty():
                report(host=share.media_stats.get_nowait())
            if elapsed >= args.seconds:
                break
            if args.faults and elapsed >= args.seconds * (fault + 1) / 3 and fault < 2:
                if not fault:
                    await share.media_owner.close()
                else:
                    site, = share.runner.sites
                    await site.stop()
                    await share.connection.close()
                    await asyncio.sleep(50)
                    await site.start()
                fault += 1
    finally:
        for task in probes:
            task.cancel()
        await asyncio.gather(*probes, return_exceptions=True)
        await share.stop()
        while not share.media_stats.empty():
            report(host=share.media_stats.get_nowait())


def compare():
    import numpy as np
    source = Fixture(args.single)
    path = video.executable()
    n = args.seconds * 30
    candidates = [
            ("current", None, None), ("gop60", 60, "scenecut=0:ipratio=1.0"),
            ("gop120", 120, "scenecut=0:ipratio=1.0"),
            ("crf", 120, "scenecut=0:ipratio=1.0:crf=21"),
            ("refresh", 120, "intra-refresh=1:scenecut=0:ipratio=1.0")]
    if args.tune:
        candidates = [("q"+str(q), 60, "scenecut=0:ipratio=1.0:qp="+str(q)) for q in (24,27,30,32,34)]
        candidates.extend([("cap"+str(q), 60, "scenecut=0:ipratio=1.0:qpmax="+str(q)+":aq-mode=0:ref=2")
                           for q in (29,31,33)])
    if args.current:
        candidates = candidates[:1]
    if args.legacy:
        candidates = [("single-amf-053",None,None),("desktop-053",15,"qpmax=30:ipratio=1.0"),
                      ("balanced-dev",None,None)]
    for name, gop, params in candidates:
        source.index = 0
        encoder = "h264_amf" if name=="single-amf-053" else "libx264"
        cmd = video.command(path, source, "raw", encoder, *video.profile(1280,720,1))
        if gop:
            if name.startswith("q") and "-b:v" in cmd:
                del cmd[cmd.index("-b:v"):cmd.index("-flush_packets")]
            elif not name.startswith("q") and "-b:v" not in cmd:
                i = cmd.index("-flush_packets")
                cmd[i:i] = ["-b:v","2500k","-maxrate","2500k","-bufsize","1250k"]
            cmd[cmd.index("-g")+1] = str(gop)
            if "-x264-params" in cmd:
                cmd[cmd.index("-x264-params")+1] = params
            else:
                cmd[-1:-1] = ["-x264-params", params]
        # A temporary file prevents writing and draining the same pipe serially.
        from tempfile import TemporaryFile
        with TemporaryFile() as buf:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=buf)
            for _ in range(n):
                proc.stdin.write(source.sample())
            proc.stdin.close()
            assert proc.wait(timeout=12) == 0
            size = buf.tell()
            buf.seek(0)
            with subprocess.Popen([path, "-v", "error", "-xerror", "-i", "pipe:0",
                    "-vf", "crop=512:200:24:40,extractplanes=y", "-fps_mode","passthrough",
                    "-f", "rawvideo", "-"], stdin=buf, stdout=subprocess.PIPE) as decoder:
                metrics, errors = [], []
                target = np.asarray(source.base.crop((24,40,536,240)).convert("L")).flatten()*0.859 + 16
                previous = None
                for i in range(n):
                    plane = np.frombuffer(decoder.stdout.read(512*200), dtype=np.uint8).astype(np.int16)
                    assert plane.size == 512*200
                    errors.append(float(np.abs(plane-target).mean()))
                    if previous is not None:
                        metrics.append(float(np.abs(plane-previous).mean()))
                    previous = plane
                assert decoder.wait(timeout=10) == 0
        report(name=name, frames=n, mae=round(float(np.mean(errors)),3), mbps=round(size*8/args.seconds/1e6, 3),
               changes=sum(m > 1 for m in metrics), p99=round(float(np.percentile(metrics,99)),3),
               peak=round(max(metrics),3), largest=(np.argsort(metrics)[-10:]+1).tolist())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--single", action="store_true")
    parser.add_argument("--faults", action="store_true")
    parser.add_argument("--tune", action="store_true")
    parser.add_argument("--current", action="store_true")
    parser.add_argument("--legacy", action="store_true")
    for name in ("adb", "serial", "local", "peer"):
        parser.add_argument("--"+name)
    args = parser.parse_args()
    if args.serial:
        asyncio.run(phone())
    else:
        compare()
