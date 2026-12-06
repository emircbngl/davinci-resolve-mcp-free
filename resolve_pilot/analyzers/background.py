"""Make a blurred, full-frame background locally with ffmpeg."""
from __future__ import annotations

import subprocess
from pathlib import Path

from resolve_pilot.analyzers.audio_mix import _ffmpeg, _input


def make_background(source: str, output: str, width: int, height: int, blur: int) -> dict:
    src = _input(source)
    target = Path(output).expanduser().resolve()
    if target.exists():
        raise FileExistsError(f"Output already exists: {target}")
    if not (16 <= width <= 7680 and 16 <= height <= 7680 and width % 2 == height % 2 == 0):
        raise ValueError("width and height must be even numbers between 16 and 7680")
    if not 1 <= blur <= min(width, height) // 2:
        raise ValueError("blur must be positive and no more than half the smaller dimension")
    suffix = target.suffix.lower()
    if suffix not in (".png", ".mp4"):
        raise ValueError("Output must be .png for a still or .mp4 for video")
    filters = (f"scale={width}:{height}:force_original_aspect_ratio=increase,"
               f"crop={width}:{height},boxblur={blur}:1")
    cmd = [_ffmpeg(), "-hide_banner", "-nostdin", "-n", "-i", str(src),
           "-map", "0:v:0", "-vf", filters, "-an"]
    if suffix == ".png":
        cmd += ["-frames:v", "1", "-update", "1"]
    else:
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    cmd.append(str(target))
    subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=3600)
    return {"path": str(target), "source": str(src), "width": width, "height": height,
            "note": "Import into Resolve and place on a track below the original."}
