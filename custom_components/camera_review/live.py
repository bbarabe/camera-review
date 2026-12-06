"""Serve the activity stream as continuous or independently playable MP4."""
import asyncio
from collections import deque
from contextlib import suppress
import logging
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

from aiohttp import web

from .mosaic import ffmpeg

_LOGGER = logging.getLogger(__name__)
SEGMENT_SECONDS = 3
KEEP = 8
IDLE_SECONDS = 30


class LiveSegments:
    def __init__(self, binary, source, entity_id):
        self.binary = binary
        self.source = source
        self.entity_id = entity_id
        self.worker = None
        self.expiry = None
        self.closed = False
        self.viewers = set()
        self.changed = asyncio.Event()
        self.reset()

    def reset(self):
        self.generation = secrets.token_hex(8)
        self.next_number = 0
        self.clips = deque(maxlen=KEEP)
        self.notify()

    def notify(self):
        self.changed.set()
        self.changed = asyncio.Event()

    def start_position(self, previous=None):
        latest = max(0, self.next_number - 1)
        if previous and previous[0] == self.generation and latest <= previous[1] <= self.next_number:
            return self.generation, previous[1]
        return self.generation, latest

    def contains_position(self, generation, number):
        return (not self.closed and generation == self.generation and
                self.next_number - len(self.clips) <= number <= self.next_number + KEEP)

    async def get(self, generation, number):
        if not self.contains_position(generation, number):
            raise web.HTTPGone()
        if self.worker is None:
            self.worker = asyncio.create_task(self.produce())
        if self.expiry:
            self.expiry.cancel()
        self.expiry = asyncio.get_running_loop().call_later(IDLE_SECONDS, self.worker.cancel)
        async with asyncio.timeout((KEEP + 2) * SEGMENT_SECONDS + 8):
            while self.contains_position(generation, number):
                if number < self.next_number:
                    return self.clips[number - (self.next_number - len(self.clips))]
                await self.changed.wait()
        raise web.HTTPGone()

    async def produce(self):
        try:
            directory = await asyncio.to_thread(TemporaryDirectory, prefix="camera-review-live-")
            try:
                root = Path(directory.name)
                async with ffmpeg(self.binary, [
                    "-analyzeduration", "2500000", "-probesize", "1500000",
                    "-i", self.source, "-map", "0:v:0", "-map", "0:a:0",
                    "-c", "copy", "-bsf:a", "aac_adtstoasc", "-f", "segment",
                    "-segment_time", str(SEGMENT_SECONDS), "-reset_timestamps", "1",
                    "-segment_format", "mp4", "-segment_format_options", "movflags=+faststart",
                    "-segment_list_type", "flat", "-segment_list", "pipe:1", str(root / "%d.mp4")
                ]) as proc:
                    while await proc.stdout.readline():
                        # The muxer emits one list entry after closing each output file.
                        path = root / f"{self.next_number}.mp4"
                        block = await asyncio.to_thread(path.read_bytes)
                        await asyncio.to_thread(path.unlink)
                        self.clips.append(block)
                        self.next_number += 1
                        self.notify()
                    raise RuntimeError("Segmenter stopped")
            finally:
                await asyncio.to_thread(directory.cleanup)
        except (OSError, RuntimeError) as err:
            _LOGGER.warning("Activity Monitor MP4 output stopped (%s)", type(err).__name__)
        finally:
            if self.expiry:
                self.expiry.cancel()
                self.expiry = None
            self.worker = None
            self.reset()

    async def stream(self, request):
        """Send one MP4 header and a continuous sequence of keyframe fragments."""
        headers = {"Content-Type": "video/mp4", "Cache-Control": "private, no-store",
                   "Accept-Ranges": "none", "X-Accel-Buffering": "no"}
        if self.closed:
            raise web.HTTPGone()
        if request.method == "HEAD":
            return web.StreamResponse(headers=headers)
        if len(self.viewers) >= 4:
            raise web.HTTPServiceUnavailable(headers={"Retry-After": "3"})
        task = asyncio.current_task()
        self.viewers.add(task)
        response = web.StreamResponse(headers=headers)
        try:
            async with ffmpeg(self.binary, [
                "-analyzeduration", "2500000", "-probesize", "1500000", "-i", self.source,
                "-map", "0:v:0", "-map", "0:a:0", "-c", "copy", "-bsf:a", "aac_adtstoasc",
                "-f", "mp4", "-movflags", "+frag_keyframe+delay_moov+default_base_moof",
                "-flush_packets", "1", "pipe:1"
            ]) as proc:
                chunk = await asyncio.wait_for(proc.stdout.read(65536), 15)
                if not chunk:
                    raise web.HTTPBadGateway(reason="Live video did not start")
                await response.prepare(request)
                while chunk:
                    await asyncio.wait_for(response.write(chunk), 10)
                    chunk = await asyncio.wait_for(proc.stdout.read(65536), 12)
        except (TimeoutError, ConnectionError, OSError) as err:
            if not response.prepared:
                raise web.HTTPBadGateway(reason="Live video unavailable") from err
        finally:
            self.viewers.discard(task)
        return response

    async def close(self):
        self.closed = True
        self.notify()
        viewers = list(self.viewers)
        for task in viewers:
            task.cancel()
        if viewers:
            await asyncio.gather(*viewers, return_exceptions=True)
        if self.worker:
            self.worker.cancel()
            with suppress(asyncio.CancelledError):
                await self.worker


def mp4_response(request, block):
    headers = {"Cache-Control": "private, no-store", "Accept-Ranges": "bytes"}
    if "Range" not in request.headers:
        return web.Response(body=block, content_type="video/mp4", headers=headers)
    try:
        start, end, _ = request.http_range.indices(len(block))
        if end <= start or request.headers["Range"].strip() == "bytes=-0":
            raise ValueError
    except ValueError as err:
        raise web.HTTPRequestRangeNotSatisfiable(
            headers={"Content-Range": f"bytes */{len(block)}"}) from err
    headers["Content-Range"] = f"bytes {start}-{end - 1}/{len(block)}"
    return web.Response(status=206, body=block[start:end], content_type="video/mp4", headers=headers)
