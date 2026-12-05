"""Publish one continuous local MPEG-TS feed while its camera tiles change."""
import asyncio
from contextlib import asynccontextmanager, suppress
from functools import lru_cache
from io import BytesIO
import logging
import secrets
from time import monotonic, time
from urllib.parse import urlsplit

from aiohttp import web
from PIL import Image, ImageDraw, ImageFont

_LOGGER = logging.getLogger(__name__)
WIDTH, HEIGHT, FPS = 640, 360, 8
FRAME_BYTES = WIDTH * HEIGHT * 3


@asynccontextmanager
async def ffmpeg(binary, args, *, writable=False):
    proc = await asyncio.create_subprocess_exec(
        binary, "-hide_banner", "-loglevel", "error", "-nostdin", *args,
        stdin=asyncio.subprocess.PIPE if writable else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        yield proc
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
        # A StreamReader can pause its transport with a full frame pending.
        # Drain the pipe after killing the producer before waiting for exit.
        await proc.communicate()


@lru_cache(maxsize=1)
def label_font():
    return ImageFont.load_default(size=22)


def draw_frame(tiles, names, frames, times):
    now = monotonic()
    clock = time()
    canvas = Image.new("RGB", (WIDTH * 2, HEIGHT * 2), "#101820")
    draw = ImageDraw.Draw(canvas)
    font = label_font()
    for i, entity in enumerate(tiles):
        x, y = (i % 2) * WIDTH, (i // 2) * HEIGHT
        sample = frames.get(entity)
        if sample and now - sample[0] < 4:
            canvas.paste(Image.frombytes("RGB", (WIDTH, HEIGHT), sample[1]), (x, y))
        else:
            label = "Connecting to camera" if entity else "Waiting for activity"
            draw.text((x + WIDTH // 2, y + HEIGHT // 2), label, font=font, fill="white", anchor="mm")
        if entity:
            name = names.get(entity, entity)
            draw.rectangle((x, y + HEIGHT - 32, x + WIDTH - 1, y + HEIGHT - 1), fill="#14222a")
            draw.text((x + 10, y + HEIGHT - 29), name, font=font, fill="white")
            if clock - times.get(entity, 0) < 12:
                draw.rectangle((x, y, x + WIDTH - 1, y + HEIGHT - 1), outline="#56e0b4", width=4)
    return canvas


class Mosaic:
    def __init__(self, binary, selection, names, source):
        self.binary = binary
        self.selection = selection
        self.names = names
        self.source = source
        self.frames = {}
        self.readers = {}
        self.clients = set()
        self.producer = None
        self.runner = None
        self.url = None
        self.closing = False

    async def start(self):
        path = "/" + secrets.token_urlsafe(32) + "/activity.ts"
        app = web.Application()
        app.router.add_get(path, self.serve, allow_head=False)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", 0).start()
        port = self.runner.addresses[0][1]
        self.url = f"http://127.0.0.1:{port}{path}"

    async def read_camera(self, entity):
        while True:
            try:
                source = await self.source(entity)
                scheme = urlsplit(source or "").scheme
                if scheme not in {"rtsp", "rtsps", "http", "https"}:
                    raise ValueError("Live source unavailable")
                transport = ["-rtsp_transport", "tcp"] if scheme.startswith("rtsp") else []
                scale = (f"fps={FPS},scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
                         f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2")
                async with ffmpeg(self.binary, [
                    *transport, "-analyzeduration", "500000", "-probesize", "100000",
                    "-threads", "1", "-i", source, "-an", "-sn", "-dn",
                    "-filter_threads", "1", "-vf", scale, "-pix_fmt", "rgb24",
                    "-threads", "1", "-f", "rawvideo", "pipe:1"
                ]) as proc:
                    while True:
                        frame = await asyncio.wait_for(proc.stdout.readexactly(FRAME_BYTES), 15)
                        self.frames[entity] = (monotonic(), frame)
            except Exception as err:
                # FFmpeg source URLs can contain recorder credentials.
                _LOGGER.debug("Retrying tile %s (%s)", entity, type(err).__name__)
            self.frames.pop(entity, None)
            await asyncio.sleep(2)

    async def sync_tiles(self):
        active = set(self.selection.tiles) - {None}
        removed = [self.readers.pop(entity) for entity in self.readers.keys() - active]
        for task in removed:
            task.cancel()
        if removed:
            await asyncio.gather(*removed, return_exceptions=True)
        for entity in self.frames.keys() - active:
            self.frames.pop(entity)
        for entity in active - self.readers.keys():
            self.readers[entity] = asyncio.create_task(self.read_camera(entity))

    def snapshot_args(self):
        return tuple(self.selection.tiles), self.names, self.frames.copy(), self.selection.times.copy()

    async def image(self):
        args = self.snapshot_args()
        def jpeg():
            buf = BytesIO()
            draw_frame(*args).save(buf, "JPEG", quality=78)
            return buf.getvalue()
        return await asyncio.to_thread(jpeg)

    async def write_frames(self, proc):
        deadline = monotonic()
        while True:
            await self.sync_tiles()
            args = self.snapshot_args()
            frame = await asyncio.to_thread(lambda: draw_frame(*args).tobytes())
            proc.stdin.write(frame)
            await proc.stdin.drain()
            deadline = max(deadline + 1 / FPS, monotonic())
            await asyncio.sleep(max(0, deadline - monotonic()))

    @staticmethod
    def finish_client(queue):
        while not queue.empty():
            queue.get_nowait()
        queue.put_nowait(None)

    async def broadcast(self, proc):
        while data := await proc.stdout.read(32768):
            for queue in tuple(self.clients):
                if queue.full():
                    self.clients.discard(queue)
                    self.finish_client(queue)
                else:
                    queue.put_nowait(data)
        raise RuntimeError("Activity stream encoder stopped")

    async def produce(self):
        try:
            async with ffmpeg(self.binary, [
                "-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{WIDTH * 2}x{HEIGHT * 2}",
                "-framerate", str(FPS), "-i", "pipe:0", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
                "-map", "0:v", "-map", "1:a", "-filter_threads", "1", "-c:v", "libx264",
                "-threads", "2", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p",
                "-g", str(FPS), "-keyint_min", str(FPS), "-sc_threshold", "0", "-b:v", "1900k",
                "-maxrate", "2400k", "-bufsize", "2400k", "-c:a", "aac", "-b:a", "48k",
                "-shortest", "-muxdelay", "0", "-flush_packets", "1", "-f", "mpegts", "pipe:1"
            ], writable=True) as proc:
                async with asyncio.TaskGroup() as group:
                    group.create_task(self.write_frames(proc))
                    group.create_task(self.broadcast(proc))
        except Exception as err:
            _LOGGER.warning("Activity stream stopped (%s)", type(err).__name__)
        finally:
            for task in self.readers.values():
                task.cancel()
            await asyncio.gather(*self.readers.values(), return_exceptions=True)
            self.readers.clear()
            self.frames.clear()
            for queue in self.clients:
                self.finish_client(queue)

    async def serve(self, request):
        if self.closing:
            raise web.HTTPServiceUnavailable()
        response = web.StreamResponse(headers={"Content-Type": "video/mp2t", "Cache-Control": "no-store"})
        await response.prepare(request)
        queue = asyncio.Queue(maxsize=64)
        # A previous viewer may still be unwinding its FFmpeg pipes.
        if self.producer and self.producer.cancelling():
            await asyncio.gather(self.producer, return_exceptions=True)
        if self.closing:
            return response
        self.clients.add(queue)
        if self.producer is None or self.producer.done():
            self.producer = asyncio.create_task(self.produce())
        try:
            while (chunk := await queue.get()) is not None:
                await asyncio.wait_for(response.write(chunk), 5)
        except (ConnectionError, TimeoutError):
            pass
        finally:
            self.clients.discard(queue)
            if not self.clients and not self.producer.done() and not self.producer.cancelling():
                self.producer.cancel()
        return response

    async def close(self):
        self.closing = True
        if self.producer:
            if not self.producer.cancelling():
                self.producer.cancel()
            await asyncio.gather(self.producer, return_exceptions=True)
        if self.runner:
            await self.runner.cleanup()
