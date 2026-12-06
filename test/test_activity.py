"""Exercise real input decoding, tile replacement and continuous output locally."""
import asyncio
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import ModuleType
from tempfile import TemporaryDirectory
import unittest

from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components/camera_review"))
from activity import ActivityTiles
from mosaic import Mosaic, ffmpeg

# Load the media modules as a package without booting Home Assistant's integration.
media_package = ModuleType("review_media_fixture")
media_package.__path__ = [sys.path[0]]
sys.modules[media_package.__name__] = media_package
from review_media_fixture.live import LiveSegments, mp4_response
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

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
        live = LiveSegments(BINARY, mosaic.url, "camera.example_monitor")
        self.addAsyncCleanup(live.close)
        app = web.Application()
        app.router.add_get("/monitor.mp4", live.stream)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        async with client.head("/monitor.mp4") as head:
            self.assertEqual(head.status, 200)
            self.assertEqual(head.content_type, "video/mp4")
            self.assertFalse(live.viewers)
        # One HTTP connection and one decoder span both tile arrangements.
        async with ffmpeg(BINARY, ["-analyzeduration", "300000", "-probesize", "50000",
                "-i", str(client.make_url("/monitor.mp4")), "-an", "-vf", "scale=16:8", "-vcodec", "rawvideo",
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
            generation, number = live.start_position()
            first, duplicate = await asyncio.gather(live.get(generation, number), live.get(generation, number))
            self.assertEqual(first, duplicate)
            self.assertLess(first.index(b"moov"), first.index(b"mdat"))
            partial = mp4_response(make_mocked_request("GET", "/", headers={"Range": "bytes=0-7"}), first)
            self.assertEqual(partial.status, 206)
            self.assertEqual(partial.body, first[:8])
            with self.assertRaises(web.HTTPRequestRangeNotSatisfiable):
                mp4_response(make_mocked_request("GET", "/", headers={"Range": f"bytes={len(first)}-"}), first)
            selection.record("e", 5)
            await wait_colors([(255, 255, 0), *fixed])
            self.assertEqual(len(live.viewers), 1)
            # Decode closed MP4s through the same path a viewer uses and verify
            # that the replacement appears in the first tile while the others stay put.
            for offset in range(1, 5):
                block = await live.get(generation, number + offset)
                frame = await asyncio.to_thread(subprocess.run, [
                    BINARY, "-loglevel", "error", "-i", "pipe:0", "-frames:v", "1",
                    "-vf", "scale=16:8", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"
                ], input=block, capture_output=True, check=True)
                pixels = frame.stdout
                samples = [pixels[(y * 16 + x) * 3:(y * 16 + x) * 3 + 3]
                           for x, y in ((4, 2), (12, 2), (4, 6), (12, 6))]
                if all(max(abs(a - b) for a, b in zip(rgb, target)) < 45
                       for rgb, target in zip(samples, [(255, 255, 0), *fixed])):
                    break
            else:
                self.fail("The new camera did not appear in a standalone MP4")
            await live.close()
            with self.assertRaises(web.HTTPGone):
                await live.get(generation, number)


if __name__ == "__main__":
    unittest.main()
