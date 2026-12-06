"""Local ffmpeg audio preparation; never overwrite input or existing output files."""
from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path


def _input(path: str) -> Path:
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(p)
    return p


def _ffmpeg() -> str:
    binary = shutil.which("ffmpeg")
    if not binary:
        raise RuntimeError("ffmpeg not found on PATH")
    return binary


def measure(path: str) -> dict:
    p = _input(path)
    cmd = [_ffmpeg(), "-hide_banner", "-nostats", "-i", str(p), "-map", "0:a:0",
           "-af", "loudnorm=I=-16:TP=-1:LRA=11:print_format=json", "-f", "null", "-"]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=3600)
    start, end = result.stderr.rfind("{"), result.stderr.rfind("}")
    if start < 0 or end < start:
        raise RuntimeError("ffmpeg did not return loudness measurements")
    data = json.loads(result.stderr[start:end + 1])
    def number(key: str) -> float | None:
        value = float(data[key])
        return value if math.isfinite(value) else None
    return {"path": str(p), "integrated_lufs": number("input_i"),
            "true_peak_dbfs": number("input_tp"), "loudness_range_lu": number("input_lra"),
            "threshold_lufs": number("input_thresh")}


def prepare(source: str, output: str, mode: str, dialogue: str | None = None,
            gain_db: float = -18.0) -> dict:
    src = _input(source)
    target = Path(output).expanduser().resolve()
    if target.exists() or target == src:
        raise FileExistsError(f"Output already exists: {target}")
    if target.suffix.lower() != ".wav":
        raise ValueError("Output must be a .wav file")
    if not math.isfinite(gain_db) or not -60 <= gain_db <= 12:
        raise ValueError("gain_db must be between -60 and 12")
    cmd = [_ffmpeg(), "-hide_banner", "-nostdin", "-n", "-i", str(src)]
    if mode == "dialogue":
        cmd += ["-map", "0:a:0", "-af",
                "acompressor=threshold=0.063:ratio=3:attack=20:release=250,loudnorm=I=-16:TP=-1:LRA=11"]
    elif mode == "music":
        if dialogue:
            side = _input(dialogue)
            if target == side:
                raise ValueError("Output cannot be the dialogue input")
            cmd += ["-i", str(side), "-filter_complex",
                    f"[0:a:0]volume={gain_db}dB[m];[m][1:a:0]sidechaincompress=threshold=0.05:ratio=4:attack=20:release=500[out]",
                    "-map", "[out]"]
        else:
            cmd += ["-map", "0:a:0", "-af", f"volume={gain_db}dB"]
    else:
        raise ValueError("Unknown audio preparation mode")
    cmd += ["-c:a", "pcm_s24le", str(target)]
    subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=3600)
    return {"path": str(target), "mode": mode, "source": str(src),
            "note": "Import the WAV into Resolve and align it with the original audio."}
