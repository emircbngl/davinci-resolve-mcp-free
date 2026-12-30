"""Running ffmpeg for the tools that write files: one place for flags, errors and encoders."""
from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path


def binary() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("ffmpeg not found on PATH. Install with: brew install ffmpeg")
    return path


def run(args: Sequence[str], doing: str, timeout: float = 7200.0, loglevel: str = "error",
        cwd: str | Path | None = None) -> str:
    """Run ffmpeg and return its stderr; a failure says what it was doing and why."""
    done = subprocess.run(
        [binary(), "-hide_banner", "-nostdin", "-nostats", "-loglevel", loglevel, *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, cwd=cwd)
    if done.returncode != 0:
        raise RuntimeError(f"ffmpeg could not {doing}: {done.stderr.strip()[-500:] or 'no output'}")
    return done.stderr


@lru_cache(maxsize=1)
def filters() -> frozenset[str]:
    """Names of the filters this ffmpeg build has (many builds leave some out)."""
    out = subprocess.run([binary(), "-hide_banner", "-filters"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=30).stdout
    return frozenset(parts[1] for parts in (line.split() for line in out.splitlines()) if len(parts) > 2)


# What Resolve edits smoothly, with room for grading.
PRORES_HQ = ("-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le", "-vendor", "apl0")
# What the platforms take as it is.
H264 = ("-c:v", "libx264", "-crf", "16", "-preset", "medium", "-pix_fmt", "yuv420p")
