"""A finished mix with ffmpeg: speech at a loudness target, music ducked under it.

Two passes, as loudnorm is meant to be used: the first measures the whole mix, the
second applies one gain to it (``linear=true``), so the result lands on the target
without the pumping single-pass loudnorm adds. Before that the speech is evened out
(dynamic loudnorm, so far and near voices sit closer) and the music is set below it and
pressed down whenever someone speaks (``sidechaincompress`` keyed by the speech).

The idea comes from #6 (arewehuman), which prepared dialogue and music as two files;
here they come out as one mix, optionally put back into the video without re-encoding
the picture.
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any

# ratio, threshold (linear) of the sidechain compressor; "off" leaves the music level.
DUCKING = {"light": (3.0, 0.05), "normal": (8.0, 0.03), "strong": (20.0, 0.02)}
_TRUE_PEAK = -1.0
_LRA = 11.0


def _ffmpeg() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("ffmpeg not found on PATH. Install with: brew install ffmpeg")
    return path


def _loudnorm_json(stderr: str) -> dict[str, Any]:
    """loudnorm's report: numbers as floats (non-finite left out), words as they are."""
    start, end = stderr.rfind("{"), stderr.rfind("}")
    if start < 0 or end < start:
        raise RuntimeError("ffmpeg gave no loudness measurement: " + stderr.strip()[-300:])
    out: dict[str, Any] = {}
    for k, v in json.loads(stderr[start:end + 1]).items():
        try:
            f = float(v)
        except (TypeError, ValueError):
            out[k] = v
            continue
        if math.isfinite(f):
            out[k] = f
    return out


def graph(has_music: bool, target_lufs: float, music_level_db: float, ducking: str) -> str:
    """The filter graph up to the label [pre]: the mix before the final loudness pass."""
    # Dynamic loudnorm puts out 192 kHz. Fed that, ffmpeg 6's sidechaincompress lost seconds
    # of music, so both branches go back to 48 kHz before they meet.
    speech = (f"[0:a:0]aresample=48000,loudnorm=I={target_lufs:g}:TP={_TRUE_PEAK:g}:LRA={_LRA:g},"
              "aresample=48000")
    if not has_music:
        return speech + "[pre]"
    music = (f"[1:a:0]aresample=48000,loudnorm=I={target_lufs + music_level_db:g}:"
             f"TP={_TRUE_PEAK:g}:LRA={_LRA:g},aresample=48000")
    if ducking == "off":
        return f"{speech}[v];{music}[m];[v][m]amix=inputs=2:duration=first:normalize=0[pre]"
    ratio, threshold = DUCKING[ducking]
    return (f"{speech},asplit=2[v][key];{music}[m];"
            f"[m][key]sidechaincompress=threshold={threshold:g}:ratio={ratio:g}:attack=20:release=400[d];"
            "[v][d]amix=inputs=2:duration=first:normalize=0[pre]")


def mix(speech: str | Path, out: Path, music: str | Path | None = None, target_lufs: float = -14.0,
        music_level_db: float = -10.0, ducking: str = "normal", with_video: bool = False,
        timeout: float = 3600.0) -> dict:
    """Write the mix to `out` (WAV, or the video with the new sound when with_video)."""
    if ducking != "off" and ducking not in DUCKING:
        raise ValueError(f"ducking is one of off, {', '.join(DUCKING)}")
    src = Path(speech).expanduser().resolve()
    inputs = ["-i", str(src)]
    if music is not None:
        # Looped, so a song shorter than the talk keeps playing; amix stops with the speech.
        inputs += ["-stream_loop", "-1", "-i", str(Path(music).expanduser().resolve())]
    pre = graph(music is not None, target_lufs, music_level_db, ducking)
    common = [_ffmpeg(), "-hide_banner", "-nostdin", "-nostats", *inputs]
    first = subprocess.run(
        [*common, "-filter_complex",
         f"{pre};[pre]loudnorm=I={target_lufs:g}:TP={_TRUE_PEAK:g}:LRA={_LRA:g}:print_format=json[o]",
         "-map", "[o]", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if first.returncode != 0:
        raise RuntimeError("ffmpeg could not measure the mix: " + first.stderr.strip()[-400:])
    m = _loudnorm_json(first.stderr)
    final = (f"{pre};[pre]loudnorm=I={target_lufs:g}:TP={_TRUE_PEAK:g}:LRA={_LRA:g}:"
             f"measured_I={m['input_i']:g}:measured_TP={m['input_tp']:g}:measured_LRA={m['input_lra']:g}:"
             f"measured_thresh={m['input_thresh']:g}:offset={m.get('target_offset', 0.0):g}:"
             "linear=true:print_format=json,aresample=48000[o]")
    if with_video:
        streams = ["-map", "0:v:0", "-map", "[o]", "-c:v", "copy", "-c:a", "aac", "-b:a", "256k",
                   "-map_metadata", "0", "-movflags", "+faststart"]
    else:
        streams = ["-map", "[o]", "-c:a", "pcm_s24le"]
    second = subprocess.run([*common, "-filter_complex", final, *streams, "-y", str(out)],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if second.returncode != 0:
        raise RuntimeError("ffmpeg could not write the mix: " + second.stderr.strip()[-400:])
    done = _loudnorm_json(second.stderr)
    return {
        "path": str(out),
        "loudness_lufs": round(done.get("output_i", float("nan")), 1),
        "true_peak_dbtp": round(done.get("output_tp", float("nan")), 1),
        "before_lufs": round(m["input_i"], 1),
        # "linear": one gain for the whole mix, as asked. "dynamic": loudnorm could not reach
        # the target that way without passing the true peak, and pumped it there instead.
        "normalization": done.get("normalization_type"),
        "target_lufs": target_lufs,
        "music": str(Path(music).expanduser().resolve()) if music is not None else None,
        "ducking": ducking if music is not None else None,
    }
