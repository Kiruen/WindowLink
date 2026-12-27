"""Low latency AVC output using FFmpeg's Windows capture and encoders."""
import asyncio
from collections import deque
import contextlib
import logging
import os
from pathlib import Path
import shutil
import subprocess
import time
import zlib

LOG = logging.getLogger(__name__)
MAX_PACKET = 4 * 1024 * 1024
ENCODERS = {
    "h264_amf": ["-usage", "ultralowlatency", "-async_depth", "1", "-rc", "vbr_latency",
                 "-profile", "constrained_baseline", "-latency", "1", "-max_b_frames", "0", "-refs", "1"],
    "h264_nvenc": ["-preset", "p1", "-tune", "ull", "-zerolatency", "1"],
    "h264_qsv": ["-preset", "veryfast", "-async_depth", "1", "-low_delay_brc", "1"],
    "libx264": ["-preset", "ultrafast", "-tune", "zerolatency"],
}
PREFERRED = {}
INFLIGHT = 4


class CaptureStalled(RuntimeError):
    """A live encoder stopped producing frames while its output was being drained."""


def executable():
    bundled = Path(__file__).resolve().parent / "target" / "ffmpeg.exe"
    found = shutil.which(os.getenv("WINDOWLINK_FFMPEG", str(bundled) if bundled.is_file() else "ffmpeg.exe"))
    if not found:
        return None
    path = Path(found)
    install = os.getenv("ChocolateyInstall")
    if install and path.parent == Path(install) / "bin":
        # A shim can leave its encoder child holding the pipe open after termination.
        candidates = list((Path(install) / "lib/ffmpeg/tools").rglob("ffmpeg.exe"))
        if len(candidates) == 1:
            return str(candidates[0])
    return found


def profile(width, height, tier):
    limit, fps, kbps = [(768, 24, 620), (1280, 30, 2500), (1920, 45, 5600), (1080, 25, 1150)][tier]
    scale = min(1, limit / max(width, height))
    return max(2, int(width * scale) // 2 * 2), max(2, int(height * scale) // 2 * 2), fps, kbps


async def tags(reader):
    header = await reader.readexactly(9)
    if header[:3] != b"FLV":
        raise RuntimeError("Invalid encoder output")
    await reader.readexactly(4)
    while True:
        header = await reader.readexactly(11)
        size = int.from_bytes(header[1:4], "big")
        if size > MAX_PACKET:
            raise RuntimeError("Encoder packet exceeds limit")
        data = await reader.readexactly(size)
        await reader.readexactly(4)
        if header[0] == 9 and len(data) >= 5 and data[0] & 15 == 7 and data[1] in (0, 1):
            kind = 2 if data[1] == 1 and data[0] >> 4 == 1 else data[1]
            yield bytes([kind]) + data[5:]


async def feed(proc, target, fps, alive, resync):
    last = None
    sent = time.monotonic()
    warmup = fps
    while alive():
        start = time.monotonic()
        force = bool(warmup) or resync.is_set() or start - sent >= .20
        if getattr(target, "native_changes", False):
            raw = await target.changed_frame(force)
            fingerprint = None
        else:
            raw = await target.raw_frame()
            fingerprint = zlib.crc32(raw)
            if not force and fingerprint == last:
                raw = None
        if raw is not None:
            proc.stdin.write(raw)
            await proc.stdin.drain()
            last, sent = fingerprint, start
            warmup = max(0, warmup - 1)
        await asyncio.sleep(max(0, 1 / fps - (time.monotonic() - start)))


def command(path, target, capture, encoder, w, h, fps, kbps):
    if capture == "wgc":
        source = target.wgc_source(fps)
        filters = ["hwdownload", "format=bgra"]
    elif capture == "dxgi":
        source = f"ddagrab=output_idx=0:framerate={fps}:draw_mouse={int(not getattr(target, 'cursor_overlay', False))}"
        filters = ["hwdownload", "format=bgra"]
    else:
        source = None
        filters = []
    input_args = (["-f", "lavfi", "-i", source] if source else
                  ["-f", "rawvideo", "-probesize", "32", "-analyzeduration", "0", "-pix_fmt", "bgra", "-video_size",
                   f"{target.w}x{target.h}", "-framerate", str(fps), "-i", "pipe:0"])
    if source:
        filters.append(f"fps={fps}")
    filters.extend([f"scale={w}:{h}:flags=fast_bilinear", "format=nv12" if encoder != "libx264" else "format=yuv420p"])
    options = ENCODERS[encoder]
    gop = max(8, fps // 2)
    rate = ["-b:v", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{kbps//2}k"]
    if encoder == "libx264" and fps == 30:
        # A busy neighbour must not change quantization on stationary glyphs.
        # Fixed QP is a quality target, not a bitrate cap. Metered tiers keep VBV.
        options = ["-preset", "veryfast", "-tune", "zerolatency",
                   "-x264-params", "qp=30:ipratio=1.0:scenecut=0"]
        gop, rate = fps, []
    return [path, "-hide_banner", "-loglevel", "error", "-nostats", "-filter_threads", "2",
            *input_args, "-an", "-vf", ",".join(filters), "-fps_mode", "passthrough",
            "-c:v", encoder, *options, "-bf", "0", "-g", str(gop), *rate,
            "-flush_packets", "1", "-flvflags", "no_duration_filesize", "-f", "flv", "pipe:1"]


async def ack_frames(ws, credits, sent, feedback, timings):
    average = None
    async for msg in ws:
        if msg.data != "ack" or not sent:
            break
        delay = (time.monotonic() - sent.popleft()) * 1000
        timings["ack"].append(delay)
        average = delay if average is None else average * .8 + delay * .2
        feedback(round(average))
        credits.release()
    return


async def stream(ws, target, tier, alive, start, stats, feedback):
    path = executable()
    if path is None:
        raise RuntimeError("FFmpeg is unavailable")
    w, h, fps, kbps = profile(target.w, target.h, tier)
    sources = target.video_sources()
    override = os.getenv("WINDOWLINK_ENCODER")
    # Use the same stable-text profile for app tabs and whole monitors.
    codecs = list(ENCODERS)
    if tier == 1:
        codecs.remove("libx264")
        codecs.insert(0,"libx264")
    key = (path, target.hwnd < 0, tuple(sources), tier, override)
    candidates = [(source, codec) for source in sources for codec in codecs]
    if override in ENCODERS:
        candidates.sort(key=lambda candidate: candidate[1] != override)
    if key in PREFERRED:
        candidates.remove(PREFERRED[key])
        candidates.insert(0, PREFERRED[key])
    if time.monotonic() < getattr(target, "fallback_until", 0):
        candidates.sort(key=lambda candidate: candidate[0] != "raw")
    for source, codec in candidates:
        if not alive():
            return
        try:
            args = command(path, target, source, codec, w, h, fps, kbps)
        except RuntimeError:
            continue
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=subprocess.PIPE if source == "raw" else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, limit=65536,
            creationflags=subprocess.CREATE_NO_WINDOW)
        resync = asyncio.Event()
        feeder = asyncio.create_task(feed(proc, target, fps, alive, resync)) if source == "raw" else None
        errors = asyncio.create_task(proc.stderr.read())
        credits, sent = asyncio.Semaphore(INFLIGHT), deque()
        ack = None
        announced = False
        try:
            packets = tags(proc.stdout)
            config = await asyncio.wait_for(anext(packets), 5)
            first = await asyncio.wait_for(anext(packets), 3)
            if config[0] != 0 or first[0] != 2:
                raise RuntimeError("AVC startup is missing configuration or a frame")
            if not alive():
                return
            if time.monotonic() >= getattr(target, "fallback_until", 0):
                PREFERRED[key] = source, codec
            LOG.debug("Video started: %s/%s", source, codec)
            announced = True
            fixed = codec == "libx264" and tier == 1
            await start(dict(width=w, height=h, fps=fps, bitrate=0 if fixed else kbps,
                             encoder=codec, capture=source, qp=30 if fixed else None))
            await ws.send_bytes(config)
            timings = {key: deque(maxlen=2048) for key in ("ack", "queue", "output")}
            ack = asyncio.create_task(ack_frames(ws, credits, sent, feedback, timings))
            queue = asyncio.Queue(maxsize=max(5, fps // 3))
            queue.put_nowait((time.monotonic(), first))
            reader = asyncio.create_task(read_frames(packets, queue, alive, stats, timings, resync))
            sender = asyncio.create_task(send_frames(ws, queue, credits, sent, alive, stats, timings))
            try:
                completed, _ = await asyncio.wait((sender, ack, reader), return_when=asyncio.FIRST_COMPLETED)
                for task in completed:
                    task.result()
            finally:
                reader.cancel()
                sender.cancel()
                await asyncio.gather(reader, sender, return_exceptions=True)
                for name, values in timings.items():
                    if values:
                        ordered = sorted(values)
                        stats[name + "_ms"] = [round(ordered[(len(values)*p-1)//100], 1)
                                               for p in (50, 95, 100)]
            return
        except (OSError, EOFError, ValueError, RuntimeError, StopAsyncIteration) as error:
            if announced:
                PREFERRED.pop(key, None)
                if isinstance(error, CaptureStalled) and source != "raw" and alive():
                    target.fallback_until = time.monotonic() + 120
                    LOG.warning("Capture stalled on %s, selecting raw input for this target", source)
                LOG.debug("Video stopped after %s frames (%s pending): %r", stats["frames"], len(sent), error)
                raise
            LOG.debug("Video startup %s/%s: %s", source, codec, error)
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
            if ack:
                ack.cancel()
                await asyncio.gather(ack, return_exceptions=True)
            if feeder:
                proc.stdin.close()
                # The capture helper completes any in-flight window read before reuse.
                await asyncio.gather(feeder, return_exceptions=True)
            await proc.stdout.read()
            await proc.wait()
            detail = await errors
            if detail:
                LOG.debug("Encoder diagnostics: %s", detail[-1200:].decode(errors="replace").strip())
    raise RuntimeError("No compatible video encoder")


async def read_frames(packets, queue, alive, stats, timings, request=None):
    # Keep draining FFmpeg during a network stall. Only a keyframe can restart
    # the prediction chain after a discarded delta frame.
    resync = False
    stats["dropped"] = 0
    last = time.monotonic()
    while alive():
        try:
            packet = await asyncio.wait_for(anext(packets), 3)
        except asyncio.TimeoutError as exc:
            raise CaptureStalled("Encoder output timed out") from exc
        now = time.monotonic()
        timings["output"].append((now - last) * 1000)
        last = now
        if queue.full() or packet[0] == 2:
            stats["dropped"] += queue.qsize()
            while not queue.empty():
                queue.get_nowait()
            resync = packet[0] != 2
            if request is not None:
                # A static raw source normally sends 5 fps; don't wait six
                # seconds for the next decodable frame after a full queue.
                if resync:
                    request.set()
                else:
                    request.clear()
        if resync:
            stats["dropped"] += 1
        else:
            queue.put_nowait((now, packet))


async def send_frames(ws, queue, credits, sent, alive, stats, timings):
    while alive():
        await asyncio.wait_for(credits.acquire(), 2.5)
        queued, packet = await asyncio.wait_for(queue.get(), 4)
        if not alive():
            return
        sent.append(time.monotonic())
        timings["queue"].append((sent[-1] - queued) * 1000)
        await asyncio.wait_for(ws.send_bytes(packet), 1)
        stats["frames"] += 1
        stats["bytes"] += len(packet)
