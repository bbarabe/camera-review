"""Exercise real input decoding, tile replacement and continuous output locally."""
import asyncio
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components/camera_review"))
from activity import ActivityTiles
from mosaic import Mosaic, ffmpeg

BINARY = os.environ.get("FFMPEG_BINARY") or shutil.which("ffmpeg")


class SelectionTest(unittest.TestCase):
    def test_recency_and_stable_slots(self):
        selection = ActivityTiles()
        for stamp, camera in enumerate("abcd", 1):
            selection.record(camera, stamp)
        selection.record("a", 8)
        selection.record("e", 9)
        self.assertEqual(selection.tiles, ["a", "e", "c", "d"])
        self.assertFalse(selection.record("b", 1))
        self.assertFalse(selection.record("f", 2))
        self.assertEqual(selection.tiles, ["a", "e", "c", "d"])


@unittest.skipUnless(BINARY, "Set FFMPEG_BINARY to run the media test")
class StreamTest(unittest.IsolatedAsyncioTestCase):
    async def test_replace_tile_in_one_playing_stream(self):
        colors = {"a": "red", "b": "blue", "c": "lime", "d": "white", "e": "yellow"}
        sources = {}
        with TemporaryDirectory() as directory:
            for camera, color in colors.items():
                path = Path(directory) / (camera + ".ts")
                subprocess.run([BINARY, "-loglevel", "error", "-f", "lavfi", "-i",
                    f"color={color}:s=160x90:r=8", "-t", "45", "-c:v", "mpeg2video",
                    "-g", "8", "-muxrate", "180k", "-f", "mpegts", str(path)], check=True)
                sources[camera] = path.read_bytes()

        async def fixture(request):
            data = sources[request.match_info["camera"]]
            response = web.StreamResponse(headers={"Content-Type": "video/mp2t"})
            await response.prepare(request)
            try:
                for offset in range(0, len(data), 1880):
                    await response.write(data[offset:offset + 1880])
                    await asyncio.sleep(.065)
            except ConnectionError:
                pass
            return response

        app = web.Application()
        app.router.add_get("/{camera}", fixture)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        self.addAsyncCleanup(runner.cleanup)
        async def source(camera):
            return f"http://127.0.0.1:{runner.addresses[0][1]}/{camera}"

        selection = ActivityTiles()
        for stamp, camera in enumerate("abcd", 1):
            selection.record(camera, stamp)
        mosaic = Mosaic(BINARY, selection, colors, source)
        await mosaic.start()
        self.addAsyncCleanup(mosaic.close)
        async with ffmpeg(BINARY, ["-analyzeduration", "300000", "-probesize", "50000",
                "-i", mosaic.url, "-an", "-vf", "scale=16:8", "-vcodec", "rawvideo",
                "-threads", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]) as viewer:
            async def wait_colors(palette):
                async with asyncio.timeout(32):
                    while True:
                        frame = await viewer.stdout.readexactly(16 * 8 * 3)
                        samples = [frame[(y * 16 + x) * 3:(y * 16 + x) * 3 + 3]
                                   for x, y in ((4, 2), (12, 2), (4, 6), (12, 6))]
                        if all(max(abs(actual - want) for actual, want in zip(rgb, target)) < 45
                               for rgb, target in zip(samples, palette)):
                            return
            fixed = [(0, 0, 255), (0, 255, 0), (255, 255, 255)]
            await wait_colors([(255, 0, 0), *fixed])
            selection.record("e", 5)
            await wait_colors([(255, 255, 0), *fixed])


if __name__ == "__main__":
    unittest.main()
