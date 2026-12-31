"""Is a finished file ready to upload? What is measured here is the file itself; the limits
are the platforms' as known in 2026-10 and are given as warnings, because they change."""
from __future__ import annotations

import json
import re
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from resolve_pilot import _ffmpeg
from resolve_pilot.analyzers.media import _ffprobe_bin, probe_media


@dataclass(frozen=True)
class Target:
    vertical: bool
    max_seconds: float | None
    lufs: float = -14.0


TARGETS = {
    "youtube": Target(False, 12 * 3600),
    "shorts": Target(True, 180),
    "reels": Target(True, 180),
    "tiktok": Target(True, 600),
}


def index_first(path: Path) -> bool | None:
    """Whether an MP4 / MOV starts with its index (moov before mdat); None for other files."""
    if path.suffix.lower() not in (".mp4", ".m4v", ".mov"):
        return None
    size = path.stat().st_size
    with open(path, "rb") as f:
        at = 0
        while at + 8 <= size:
            f.seek(at)
            length, name = struct.unpack(">I4s", f.read(8))
            if length == 1:
                length = struct.unpack(">Q", f.read(8))[0]
            if name in (b"moov", b"mdat"):
                return name == b"moov"
            if length < 8:
                return None
            at += length
    return None


def _measure(path: Path, has_audio: bool, has_video: bool) -> dict[str, Any]:
    """Loudness, true peak and black stretches, in one pass over the file."""
    args = ["-i", str(path)]
    if has_video:
        args += ["-map", "0:v:0", "-vf", "scale=320:-2,blackdetect=d=0.4:pix_th=0.08"]
    if has_audio:
        args += ["-map", "0:a:0", "-af", "ebur128=peak=true"]
    log = _ffmpeg.run([*args, "-f", "null", "-"], "measure the file", loglevel="info")
    out: dict[str, Any] = {"lufs": None, "peak": None, "black": [
        (float(a), float(b)) for a, b in re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", log)]}
    summary = log[log.rfind("Summary:"):] if "Summary:" in log else ""
    for key, pattern in (("lufs", r"I:\s+(-?[\d.]+) LUFS"), ("peak", r"Peak:\s+(-?[\d.]+) dBFS")):
        m = re.search(pattern, summary)
        out[key] = float(m.group(1)) if m else None
    return out


def _streams(path: Path) -> list[dict[str, Any]]:
    out = subprocess.run([_ffprobe_bin(), "-v", "error", "-show_streams", "-of", "json", str(path)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, timeout=60)
    return json.loads(out.stdout).get("streams", [])


def check(path: str | Path, target: str) -> dict[str, Any]:
    p = Path(path).expanduser().resolve()
    want = TARGETS[target]
    info = probe_media(p)
    streams = _streams(p)
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    m = _measure(p, bool(info.audio_codec), bool(info.video_codec))
    problems: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    def add(to: list[dict[str, str]], what: str, found: str, fix: str) -> None:
        to.append({"check": what, "found": found, "fix": fix})

    w, h = info.width or 0, info.height or 0
    if abs(info.rotation) % 180 == 90:
        w, h = h, w
    if not info.video_codec:
        add(problems, "picture", "no video stream", "render with video")
    else:
        if info.video_codec not in ("h264", "hevc", "av1", "vp9", "prores", "dnxhd"):
            add(problems, "codec", info.video_codec, "render as H.264 or H.265")
        if want.vertical and w >= h:
            add(problems, "shape", f"{w}x{h}", "make it vertical: fill_frame(aspect='9:16') or make_format_version")
        elif want.vertical and abs(w / h - 9 / 16) > 0.01:
            add(warnings, "shape", f"{w}x{h} is not 9:16", "bars or a crop may be added")
        elif not want.vertical and w < h:
            add(warnings, "shape", f"{w}x{h} is vertical", "use target='shorts' if that is meant")
        if min(w, h) < 1080:
            add(warnings, "size", f"{w}x{h}", "1080 pixels on the short side looks clearly better")
        if info.hdr:
            add(warnings, "HDR", info.hdr.upper(), "phones and browsers without HDR show a converted picture; "
                                                   "render in Rec.709 unless HDR is meant")
        if info.video_codec == "h264" and video.get("pix_fmt") not in ("yuv420p", "yuvj420p"):
            add(warnings, "pixel format", str(video.get("pix_fmt")), "many players only decode 8-bit 4:2:0 H.264")
        for a, b in m["black"]:
            if a <= 0.05:
                add(warnings, "black start", f"{b - a:.1f} s", "start on a picture: the first frame is the preview")
            elif b >= info.duration_seconds - 0.1:
                add(warnings, "black end", f"{b - a:.1f} s", "shorten the timeline's end")
    if want.max_seconds and info.duration_seconds > want.max_seconds:
        add(warnings, "length", f"{info.duration_seconds:.0f} s", f"{target} takes up to {want.max_seconds:.0f} s "
                                                                 "(known 2026-10; check if it changed)")
    if not info.audio_codec:
        add(warnings, "sound", "no audio stream", "render with audio unless it is meant to be silent")
    elif m["lufs"] is None or m["lufs"] <= -69:
        add(problems, "sound", "silent", "check muted tracks and the render's audio settings")
    else:
        if abs(m["lufs"] - want.lufs) > 2:
            quiet = m["lufs"] < want.lufs
            add(warnings, "loudness", f"{m['lufs']:.1f} LUFS",
                ("quieter than other videos" if quiet else "it will be turned down") + "; mix_audio brings it to "
                f"{want.lufs:g}")
        if m["peak"] is not None and m["peak"] > -0.5:
            add(warnings, "true peak", f"{m['peak']:.1f} dBTP", "may distort once compressed; mix_audio keeps it at -1")
        lengths = [float(s["duration"]) for s in (video, audio) if s.get("duration")]
        if len(lengths) == 2 and abs(lengths[0] - lengths[1]) > 0.5:
            add(warnings, "picture and sound", f"{lengths[0]:.1f} s and {lengths[1]:.1f} s long",
                "one runs on after the other ends")
    if index_first(p) is False:
        add(warnings, "index", "at the end of the file", "upload works; web playback starts late "
                                                        "(ffmpeg -c copy -movflags +faststart)")
    return {
        "path": str(p), "target": target, "ready": not problems, "problems": problems, "warnings": warnings,
        "measured": {"width": w, "height": h, "fps": info.fps, "duration_seconds": round(info.duration_seconds, 2),
                     "video_codec": info.video_codec, "audio_codec": info.audio_codec,
                     "loudness_lufs": m["lufs"], "true_peak_dbtp": m["peak"],
                     "size_mb": round(p.stat().st_size / 1e6, 1)},
    }
