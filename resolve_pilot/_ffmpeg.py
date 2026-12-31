"""Running ffmpeg for the tools that write files: one place for flags, errors and encoders."""
from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence


def binary() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("ffmpeg not found on PATH. Install with: brew install ffmpeg")
    return path


def run(args: Sequence[str], doing: str, timeout: float = 7200.0, loglevel: str = "error") -> str:
    """Run ffmpeg and return its stderr; a failure says what it was doing and why."""
    done = subprocess.run(
        [binary(), "-hide_banner", "-nostdin", "-nostats", "-loglevel", loglevel, *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if done.returncode != 0:
        raise RuntimeError(f"ffmpeg could not {doing}: {done.stderr.strip()[-500:] or 'no output'}")
    return done.stderr


# What the platforms take as it is.
H264 = ("-c:v", "libx264", "-crf", "16", "-preset", "medium", "-pix_fmt", "yuv420p")
