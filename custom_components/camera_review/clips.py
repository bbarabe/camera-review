"""Encode a private local Protect export for progressive HTTP playback."""
import asyncio
from pathlib import Path


async def encode(binary: str, source: Path, destination: Path) -> None:
    process = await asyncio.create_subprocess_exec(
        binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-protocol_whitelist", "file", "-threads", "2", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a:0?", "-map_metadata", "-1",
        "-vf", "scale=1280:720:force_original_aspect_ratio=decrease:force_divisible_by=2",
        "-r", "24", "-c:v", "libx264", "-preset", "veryfast", "-threads", "2",
        "-profile:v", "main", "-level:v", "3.1", "-pix_fmt", "yuv420p",
        "-crf", "24", "-maxrate", "1800k", "-bufsize", "3600k",
        "-c:a", "aac", "-ac", "2", "-b:a", "96k", "-movflags", "+faststart",
        str(destination), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        if await process.wait() != 0:
            raise RuntimeError("FFmpeg could not convert the Protect export")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
