"""A plan as a finished vertical video, with ffmpeg alone: cut, 9:16, captions, loudness.

The same parts the single tools use, in one go and with one lossy step fewer: the cut is
joined at the size the vertical picture needs, the captions are laid over it in the pass that
fills the frame, together with the sound at the platforms' level.
"""
from __future__ import annotations

import copy
import math
import tempfile
from pathlib import Path
from typing import Any

from resolve_pilot import _ffmpeg
from resolve_pilot.analyzers import delivery
from resolve_pilot.analyzers.media import probe_media_cached
from resolve_pilot.editorial.captions import Piece
from resolve_pilot.editorial.roughcut import RoughCutPlan
from resolve_pilot.exporters import audio_mix, finishing, preview, word_captions

ASPECT = "9:16"


def refuse(plan: RoughCutPlan) -> None:
    """Raise for sources that would come out wrong, before anything is rendered."""
    for path in dict.fromkeys(c.source_path for c in plan.clips):
        info = probe_media_cached(path)
        name = Path(path).name
        if info is None:
            raise ValueError(f"{name} cannot be read; is it still at {path}?")
        if not info.video_codec:
            raise ValueError(f"{name} has no picture.")
        if not info.audio_codec:
            raise ValueError(f"{name} has no sound.")
        if info.hdr == "pq" or (info.hdr and not preview.converts_hlg(_ffmpeg.binary())):
            raise ValueError(f"{name} is {info.hdr.upper()} HDR and would come out pale. Cut this one in Resolve "
                             "(see the resolve-shorts guide).")


def source_frame(plan: RoughCutPlan, mode: str) -> RoughCutPlan:
    """The plan in its first source's own shape, no larger than the vertical picture needs.

    The plan's frame may be wide with an upright phone clip in it, or already vertical with
    bars; filling the frame has to start from the picture itself.
    """
    first = plan.clips[0].source_path
    info = probe_media_cached(first)
    w, h = info.width, info.height
    if (info.rotation + plan.source_turns.get(first, 0)) % 180:
        w, h = h, w
    wide, tall = finishing.FRAMES[ASPECT]
    scale = min(1.0, (max if mode == "crop" else min)(wide / w, tall / h))
    out = copy.copy(plan)
    out.width, out.height = (max(2, math.ceil(v * scale / 2) * 2) for v in (w, h))
    return out


def render(plan: RoughCutPlan, out: Path, pieces: list[Piece] | None, until: float,
           style: word_captions.Style | None, mode: str = "blur", position: float = 0.5,
           music: Path | None = None, target: str = "shorts") -> dict[str, Any]:
    """Write the plan to ``out`` (.mp4). ``pieces`` are its words at their timeline times."""
    cut = source_frame(plan, mode)
    cues = word_captions.make_cues(pieces, style, until) if pieces and style else []
    with tempfile.TemporaryDirectory(prefix="short-", dir=out.parent) as tmp:
        work = Path(tmp)
        joined = preview.render(cut, work / "cut.mp4", height=cut.height, quality="master")
        sound = audio_mix.mix(work / "cut.mp4", work / "sound.wav", music)
        inputs: list[Any] = ["-i", work / "cut.mp4", "-i", work / "sound.wav"]
        graph, shown = finishing.fill_graph(ASPECT, mode, position), "[v]"
        if cues:
            word_captions.render(cues, style, joined["seconds"], work / "captions.mov", _ffmpeg.binary())
            inputs += ["-i", work / "captions.mov"]
            graph, shown = graph + ";[v][2:v:0]overlay=eof_action=pass[o]", "[o]"
        # The mix comes out up to 0.1 s longer than the picture: the file ends with the picture.
        _ffmpeg.run([*inputs, "-filter_complex", graph, "-map", shown, "-map", "1:a:0", *_ffmpeg.H264,
                     "-c:a", "aac", "-b:a", "256k", "-t", f"{joined['seconds']:.6f}", "-movflags", "+faststart",
                     "-y", out], "make the vertical video")
    checked = delivery.check(out, target)
    return {"path": str(out), "seconds": round(joined["seconds"], 2), "captions": len(cues),
            "ready": checked["ready"], "problems": checked["problems"], "warnings": checked["warnings"],
            "loudness_lufs": sound["loudness_lufs"], "size_mb": checked["measured"]["size_mb"],
            **({"not_shown": joined["not_shown"]} if joined["not_shown"] else {})}
