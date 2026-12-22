"""A zoom / pan move on a clip, rendered outside Resolve.

Fusion edits made by script on a video clip do not reach the picture in Resolve 21.2.0
Free (measured: AddFusionComp, CreateFusionClip, and edits on the Fusion page all read
back but render untouched; 21.2.2 renders them, see animate_clip's mode "fusion"), so
animate_clip's mode "render" draws the move with ffmpeg instead, on any version: the
clip's source range, fitted to the timeline frame as Resolve fits it, then scaled and
cropped frame by frame. 10-bit and the colour tags (HLG / PQ included) are kept, as
ProRes 422 HQ.
"""

from __future__ import annotations

import json
import math
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EASINGS = ("linear", "ease_in", "ease_out", "ease_in_out")


@dataclass(frozen=True)
class Move:
    source: str
    in_seconds: float          # source time of the clip's first frame
    duration: float            # seconds on the timeline
    fps: float                 # the timeline's
    width: int                 # the timeline's
    height: int
    zoom_from: float = 1.0
    zoom_to: float = 1.3
    center_from: tuple[float, float] = (0.5, 0.5)   # point of the picture kept mid-frame,
    center_to: tuple[float, float] = (0.5, 0.5)     # 0-1, origin bottom-left
    easing: str = "ease_in_out"

    def check(self) -> None:
        if self.easing not in EASINGS:
            raise ValueError(f"easing must be one of {', '.join(EASINGS)}")
        for z in (self.zoom_from, self.zoom_to):
            if not (math.isfinite(z) and 1 <= z <= 8):
                raise ValueError("zoom is 1-8 (1 = the clip as it sits in the frame)")
        for c in (self.center_from, self.center_to):
            if len(c) != 2 or any(not (math.isfinite(v) and 0 <= v <= 1) for v in c):
                raise ValueError("center is [x, y] in 0-1, origin bottom-left")
        if not (self.width >= 16 and self.height >= 16 and self.width % 2 == 0 and self.height % 2 == 0):
            raise ValueError("timeline size must be even and at least 16x16")
        if not (math.isfinite(self.fps) and 1 <= self.fps <= 120):
            raise ValueError("fps must be 1-120")
        if not (math.isfinite(self.duration) and self.duration > 0):
            raise ValueError("duration must be > 0")
        if not (math.isfinite(self.in_seconds) and self.in_seconds >= 0):
            raise ValueError("in_seconds must be >= 0")

    @property
    def frames(self) -> int:
        return max(1, round(self.duration * self.fps))


def _eased(easing: str, p: str) -> str:
    return {"linear": p, "ease_in": f"({p})*({p})", "ease_out": f"(1-(1-{p})*(1-{p}))",
            "ease_in_out": f"({p})*({p})*(3-2*({p}))"}[easing]


def filter_graph(m: Move, src_w: int, src_h: int) -> str:
    """fps -> fit into the frame (as Resolve fits it) -> a per-frame window, in ffmpeg's language.

    The window is a `perspective` warp of the frame onto itself: a constant frame size and
    sub-pixel positions, so the move does not wobble. (scale with eval=frame changes the
    frame size mid-stream, and the crop after it went on with the first frame's size.)
    """
    n_last = max(1, m.frames - 1)
    # `in` counts the frames already in, so it is 1 on the first one
    e = _eased(m.easing, f"clip((in-1)/{n_last},0,1)")

    def lerp(a: float, b: float) -> str:
        return f"({a!r}+({b - a!r})*{e})"

    fit = min(m.width / src_w, m.height / src_h)
    fw, fh = src_w * fit, src_h * fit
    ox, oy = (m.width - fw) / 2, (m.height - fh) / 2
    hw = f"({m.width / 2!r}/{lerp(m.zoom_from, m.zoom_to)})"
    hh = f"({m.height / 2!r}/{lerp(m.zoom_from, m.zoom_to)})"
    # the point kept mid-frame, held so the window never leaves the frame
    px = f"clip({ox!r}+{lerp(m.center_from[0], m.center_to[0])}*{fw!r},{hw},{m.width}-{hw})"
    py = f"clip({oy!r}+{lerp(1 - m.center_from[1], 1 - m.center_to[1])}*{fh!r},{hh},{m.height}-{hh})"
    left, right, top, bottom = f"{px}-{hw}", f"{px}+{hw}", f"{py}-{hh}", f"{py}+{hh}"
    corners = {"x0": left, "y0": top, "x1": right, "y1": top,
               "x2": left, "y2": bottom, "x3": right, "y3": bottom}
    warp = ":".join(f"{k}='{v}'" for k, v in corners.items())
    return (f"fps={m.fps!r},"
            f"scale={m.width}:{m.height}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={m.width}:{m.height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv444p16le,"
            f"perspective={warp}:interpolation=cubic:eval=frame")


def probe(path: str, ffprobe: str = "ffprobe") -> dict[str, Any]:
    """The picture as ffmpeg will hand it over: display size (rotation applied) and colour tags."""
    out = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_streams", "-of", "json", path],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    streams = (json.loads(out.stdout or "{}").get("streams") or []) if out.returncode == 0 else []
    if not streams:
        raise ValueError(f"no video stream in {path}")
    s = streams[0]
    w, h = int(s["width"]), int(s["height"])
    rotation = 0
    for side in s.get("side_data_list") or []:
        if "rotation" in side:
            rotation = int(side["rotation"])
    if rotation % 180:
        w, h = h, w   # ffmpeg turns the picture upright when decoding
    return {"width": w, "height": h, "color_transfer": s.get("color_transfer"),
            "color_primaries": s.get("color_primaries"), "color_space": s.get("color_space"),
            "color_range": s.get("color_range")}


def render(m: Move, out: Path, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe",
           timeout: float = 1800) -> dict[str, Any]:
    m.check()
    info = probe(m.source, ffprobe)   # the colour tags ride along with the frames
    cmd = [ffmpeg, "-v", "error", "-y", "-ss", f"{m.in_seconds:.6f}", "-i", m.source,
           "-map", "0:v:0", "-an", "-vf", filter_graph(m, info["width"], info["height"]),
           "-frames:v", str(m.frames), "-c:v", "prores_ks", "-profile:v", "3",
           "-pix_fmt", "yuv422p10le", "-vendor", "apl0", "-f", "mov", str(out)]
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)
    if done.returncode != 0:
        raise RuntimeError("ffmpeg could not render the move: " + (done.stderr or "").strip()[-600:])
    return {"path": str(out), "source_in_seconds": m.in_seconds, "frames": m.frames,
            "duration_seconds": m.frames / m.fps,
            "width": m.width, "height": m.height, "fps": m.fps, "codec": "ProRes 422 HQ",
            "zoom": [m.zoom_from, m.zoom_to], "center": [list(m.center_from), list(m.center_to)],
            "easing": m.easing, "color_transfer": info.get("color_transfer")}
