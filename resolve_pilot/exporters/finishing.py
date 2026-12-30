"""New files from old ones with ffmpeg: sound lined up or cleaned, shaky pictures steadied,
wide pictures fitted to a vertical frame, small copies to edit with. Sources are only read."""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from resolve_pilot import _ffmpeg
from resolve_pilot.analyzers.media import MediaInfo, probe_media
from resolve_pilot.analyzers.speech import voice_levels
from resolve_pilot.analyzers.sync import Sync

FRAMES = {"9:16": (1080, 1920), "4:5": (1080, 1350), "1:1": (1080, 1080), "16:9": (1920, 1080)}
# dB taken off the noise, and the floor afftdn assumes until it has tracked the real one
CLEANING = {"light": 8, "normal": 14, "strong": 24}
SMOOTHING_SECONDS = {"light": 0.35, "normal": 0.8, "strong": 1.6}

_KEEP_VIDEO = ("-map", "0:v:0", "-c:v", "copy", "-map_metadata", "0")
# Below this over the whole take nobody sees it: under half a frame at 24 fps.
DRIFT_SECONDS = 0.02


def _sound_codec(target: Path) -> tuple[str, ...]:
    """PCM where the container holds it, AAC in an .mp4."""
    if target.suffix.lower() in (".mp4", ".m4v"):
        return ("-c:a", "aac", "-b:a", "320k", "-movflags", "+faststart")
    return ("-c:a", "pcm_s24le")


def sync_filter(s: Sync, seconds: float) -> tuple[str, bool]:
    """The filter that puts the sound file on the video's clock, and whether it changes speed."""
    stretch = s.drift_checked and abs(s.speed - 1) * s.overlap_seconds > DRIFT_SECONDS
    chain = ["aresample=48000"]
    chain.append(f"atrim=start={s.offset_seconds:.6f},asetpts=PTS-STARTPTS" if s.offset_seconds >= 0
                 else f"adelay={-s.offset_seconds * 1000:.3f}:all=1")
    if stretch:
        # 192 kHz so that a whole-number rate is fine enough (5 parts per million)
        chain.append(f"aresample=192000,asetrate={round(192000 * s.speed)},aresample=48000")
    chain.append(f"apad,atrim=end={seconds:.6f}")
    return ",".join(chain), stretch


def write_synced(video: Path, audio: Path, s: Sync, out: Path, with_video: bool) -> dict[str, Any]:
    info = probe_media(video)
    chain, stretched = sync_filter(s, info.duration_seconds)
    keep = _KEEP_VIDEO if with_video else ()
    _ffmpeg.run(["-i", video, "-i", audio, "-filter_complex", f"[1:a:0]{chain}[a]", *keep, "-map", "[a]",
                 *(_sound_codec(out) if with_video else ("-c:a", "pcm_s24le")), "-y", out],
                "write the lined-up sound")
    return {"path": str(out), "drift_corrected": stretched}


def noise_floor(path: Path, before: str = "highpass=f=75") -> float | None:
    """The level of the quietest tenth below 4 kHz, in dBFS (digital silence left out)."""
    heard = sorted(v for v in voice_levels(path, band=before) if v > -99)
    part = heard[:max(1, len(heard) // 10)]
    return round(sum(part) / len(part), 1) if part else None


def _tone_filter(hum_hz: int | None) -> str:
    chain = ["highpass=f=75"]
    if hum_hz:
        chain += [f"bandreject=f={hum_hz * k}:width_type=q:w={8 if k < 3 else 30}" for k in range(1, 7)]
    return ",".join(chain)


def clean_filter(strength: str, hum_hz: int | None, deess: bool, floor_db: float) -> str:
    # afftdn only takes off what lies under the floor it is told, and its own tracking missed
    # most of a -40 dB noise (measured, ffmpeg 6.1). The margin covers what is above 4 kHz.
    floor = min(-20.0, max(-80.0, floor_db + 12))
    chain = ["aresample=48000", _tone_filter(hum_hz), f"afftdn=nr={CLEANING[strength]}:nf={floor:g}"]
    if deess:
        chain.append("deesser=i=0.4")
    return ",".join(chain)


def clean(src: Path, out: Path, strength: str, hum_hz: int | None, deess: bool, with_video: bool) -> dict[str, Any]:
    keep = _KEEP_VIDEO if with_video else ("-vn",)
    left = noise_floor(src, _tone_filter(hum_hz))    # what the denoiser will meet
    if left is None:
        raise ValueError(f"{src.name} is silent; there is nothing to clean.")
    _ffmpeg.run(["-i", src, *keep, "-map", "0:a:0", "-af", clean_filter(strength, hum_hz, deess, left),
                 *(_sound_codec(out) if with_video else ("-c:a", "pcm_s24le")), "-y", out], "clean the sound")
    return {"path": str(out), "noise_floor_before_db": noise_floor(src, "anull"),
            "noise_floor_after_db": noise_floor(out, "anull"), "strength": strength}


def _range(start: float, end: float | None, info: MediaInfo) -> tuple[list[str], float]:
    stop = info.duration_seconds if end is None else min(end, info.duration_seconds)
    if start < 0 or stop - start < 0.1:
        raise ValueError(f"The range is empty: start {start:g} s, end {stop:g} s "
                         f"(the file lasts {info.duration_seconds:.2f} s).")
    return ["-ss", f"{start:.6f}", "-t", f"{stop - start:.6f}"], stop - start


def _picture(src: Path) -> MediaInfo:
    info = probe_media(src)
    if not info.video_codec or not info.width or not info.height:
        raise ValueError(f"{src.name} has no picture.")
    return info


def stabilize(src: Path, out: Path, strength: str, start: float, end: float | None) -> dict[str, Any]:
    info = _picture(src)
    if info.hdr:
        raise ValueError(f"{src.name} is {info.hdr.upper()} HDR. ffmpeg's stabilizer works in 8 bits, which shows "
                         "banding there; use the Stabilization section of Resolve's Inspector instead.")
    cut, seconds = _range(start, end, info)
    sound = ("-map", "0:a:0?", "-c:a", "pcm_s24le")
    smoothing = max(3, round(SMOOTHING_SECONDS[strength] * (info.fps or 30)))
    if {"vidstabdetect", "vidstabtransform"} <= _ffmpeg.filters():
        # The motion file is named without a folder: a Windows path cannot be written in a filter.
        with tempfile.TemporaryDirectory(prefix="stabilize-") as tmp:
            _ffmpeg.run([*cut, "-i", src, "-map", "0:v:0", "-vf",
                         "vidstabdetect=shakiness=6:accuracy=15:result=motion.trf", "-f", "null", "-"],
                        "measure the shake", cwd=tmp)
            _ffmpeg.run([*cut, "-i", src, "-map", "0:v:0", *sound, "-vf",
                         f"vidstabtransform=input=motion.trf:smoothing={smoothing}:optzoom=1:interpol=bicubic,"
                         "unsharp=5:5:0.4:3:3:0", *_ffmpeg.PRORES_HQ, "-y", out.resolve()],
                        "steady the picture", cwd=tmp)
        method = "vidstab"
    else:
        _ffmpeg.run([*cut, "-i", src, "-map", "0:v:0", *sound, "-vf", "deshake=edge=mirror",
                     *_ffmpeg.PRORES_HQ, "-y", out], "steady the picture")
        method = "deshake"
    return {"path": str(out), "method": method, "source_in_seconds": start,
            "duration_seconds": round(seconds, 3), "codec": "ProRes 422 HQ"}


def fill_graph(aspect: str, mode: str, position: float) -> str:
    w, h = FRAMES[aspect]
    cover = f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos"
    if mode == "crop":
        return f"[0:v:0]{cover},crop={w}:{h}:(iw-{w})*{position:g}:(ih-{h})/2,setsar=1[v]"
    # Blurred small and scaled up: the same look as a wide blur, many times faster.
    return (f"[0:v:0]split=2[a][b];"
            f"[a]scale={w // 4}:{h // 4}:force_original_aspect_ratio=increase,crop={w // 4}:{h // 4},"
            f"gblur=sigma=12,eq=brightness=-0.08:saturation=1.1,scale={w}:{h}:flags=bicubic,setsar=1[bg];"
            f"[b]scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos,setsar=1[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2[v]")


def fill_frame(src: Path, out: Path, aspect: str, mode: str, position: float, start: float,
               end: float | None) -> dict[str, Any]:
    info = _picture(src)
    if info.hdr:
        raise ValueError(f"{src.name} is {info.hdr.upper()} HDR and would come out pale. Convert it first, or use "
                         "make_format_version in Resolve after apply_lut('hlg-to-rec709').")
    cut, seconds = _range(start, end, info)
    _ffmpeg.run([*cut, "-i", src, "-filter_complex", fill_graph(aspect, mode, position), "-map", "[v]",
                 "-map", "0:a:0?", *_ffmpeg.H264, "-c:a", "aac", "-b:a", "256k", "-ar", "48000",
                 "-movflags", "+faststart", "-y", out], "fill the frame")
    w, h = FRAMES[aspect]
    return {"path": str(out), "width": w, "height": h, "mode": mode, "duration_seconds": round(seconds, 3)}


def proxy(src: Path, out: Path, height: int, codec: str) -> None:
    """A small copy with the same length, frame rate and timecode."""
    info = _picture(src)
    # The source's own height when it is smaller; never scaled up.
    shown = info.width if abs(info.rotation) % 180 == 90 else info.height
    h = min(height, shown) // 2 * 2
    video = (("-c:v", "prores_ks", "-profile:v", "0", "-pix_fmt", "yuv422p10le", "-vendor", "apl0")
             if codec == "prores" else
             ("-c:v", "libx264", "-crf", "23", "-preset", "veryfast", "-g", "12", "-pix_fmt", "yuv420p"))
    _ffmpeg.run(["-i", src, "-map", "0:v:0", "-map", "0:a?", "-map_metadata", "0",
                 "-vf", f"scale=-2:{h}", *video, "-c:a", "pcm_s16le", "-f", "mov", "-y", out],
                f"make a proxy of {src.name}")
