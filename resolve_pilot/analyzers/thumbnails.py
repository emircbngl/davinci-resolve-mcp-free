"""Thumbnail candidates: the sharpest, best-exposed frame of each scene.

One ffmpeg pass samples the video a few times a second and measures each sample twice:
its brightness (``signalstats`` YAVG) and its detail (the mean of an ``edgedetect`` image,
low for motion blur, soft focus and black frames). Each scene's best sample is a
candidate; the best scenes win. The measurements go to files in a temporary folder that
ffmpeg is started in, so no path has to be escaped inside the filter graph (a Windows
drive letter's colon would end the option).
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

_BLOCK = re.compile(r"pts_time:(?P<t>[-\d.]+)\s+(?P<body>(?:lavfi\.[^\n]*\n?)*)")
_YAVG = re.compile(r"lavfi\.signalstats\.YAVG=([-\d.]+)")
MID_GREY = 118.0      # a well-exposed frame's mean luma sits near here (8-bit)
EDGE_SECONDS = 0.3    # samples this close to a cut may still be in the transition


@dataclass(frozen=True)
class FrameScore:
    t: float
    luma: float       # mean, 0-255
    detail: float     # mean of the edge image; higher = sharper


def _ffmpeg_bin() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("ffmpeg not found on PATH. Install with: brew install ffmpeg")
    return path


def _values(text: str) -> dict[float, float]:
    out: dict[float, float] = {}
    for m in _BLOCK.finditer(text):
        y = _YAVG.search(m.group("body"))
        if y:
            out[round(float(m.group("t")), 3)] = float(y.group(1))
    return out


def parse(luma_text: str, edge_text: str) -> list[FrameScore]:
    luma, edge = _values(luma_text), _values(edge_text)
    return [FrameScore(t, luma[t], edge[t]) for t in sorted(luma) if t in edge]


def score_frames(path: str | Path, samples_per_second: float = 2.0, timeout: float = 1800.0) -> list[FrameScore]:
    src = str(Path(path).expanduser().resolve())
    # format=yuv420p first: signalstats counts in the source's bit depth, so a 10-bit phone
    # clip (HLG) read 600 where an 8-bit one reads 150, and every frame looked overexposed.
    graph = (f"fps={samples_per_second:g},scale=256:-2,format=yuv420p,signalstats,"
             "metadata=mode=print:file=luma.txt,"
             "format=gray,edgedetect,signalstats,metadata=mode=print:file=edge.txt")
    with tempfile.TemporaryDirectory(prefix="resolve-pilot-thumbs-") as tmp:
        proc = subprocess.run([_ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-i", src,
                               "-an", "-sn", "-dn", "-vf", graph, "-f", "null", "-"],
                              cwd=tmp, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg could not read {Path(src).name}: {proc.stderr.strip()[-400:]}")
        folder = Path(tmp)
        return parse((folder / "luma.txt").read_text(errors="replace") if (folder / "luma.txt").exists() else "",
                     (folder / "edge.txt").read_text(errors="replace") if (folder / "edge.txt").exists() else "")


def score(f: FrameScore, sharpest: float) -> float:
    """0-1: detail against the video's sharpest sample (60 %), exposure (40 %)."""
    detail = f.detail / sharpest if sharpest > 0 else 0.0
    exposure = max(0.0, 1.0 - abs(f.luma - MID_GREY) / MID_GREY)
    return 0.6 * detail + 0.4 * exposure


def rank(scores: list[FrameScore], starts: list[float], ends: list[float], count: int) -> list[dict]:
    """Each scene's best sample, best scenes first, at most `count`.

    Samples within EDGE_SECONDS of a cut are skipped unless the scene has no others; a
    scene whose best sample has no detail at all (black, a flat colour) is left out.
    """
    sharpest = max((f.detail for f in scores), default=0.0)
    picks: list[dict] = []
    for i, (a, b) in enumerate(zip(starts, ends)):
        inside = [f for f in scores if a <= f.t < b]
        clear = [f for f in inside if a + EDGE_SECONDS <= f.t <= b - EDGE_SECONDS] or inside
        if not clear:
            continue
        best = max(clear, key=lambda f: score(f, sharpest))
        if best.detail <= 0:
            continue
        picks.append({"scene": i, "seconds": best.t, "score": round(score(best, sharpest), 3),
                      "detail": round(best.detail / sharpest, 3) if sharpest else 0.0,
                      "brightness": round(best.luma / 255, 3)})
    picks.sort(key=lambda p: p["score"], reverse=True)
    return picks[:count]
