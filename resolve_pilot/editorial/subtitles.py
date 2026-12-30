"""Subtitle files that already exist: read SRT or WebVTT, move, stretch, check, write."""
from __future__ import annotations

import re
from pathlib import Path

from resolve_pilot.exporters.srt import SrtCue, build_srt

_TIMES = re.compile(r"((?:\d+:)?\d{1,2}:\d{1,2}[,.]\d{1,3})\s*-->\s*((?:\d+:)?\d{1,2}:\d{1,2}[,.]\d{1,3})")
FORMATS = ("srt", "vtt", "txt")
FAST_READING = 21     # characters a second; above it most viewers do not finish the line


def _seconds(text: str) -> float:
    clock, _, fraction = text.replace(",", ".").rpartition(".")
    total = 0
    for part in clock.split(":"):
        total = total * 60 + int(part)
    return total + int(fraction.ljust(3, "0")) / 1000


def read(path: str | Path) -> list[SrtCue]:
    """The cues of an .srt or .vtt file, in time order."""
    raw = Path(path).expanduser().read_bytes()
    for encoding in ("utf-8-sig", "utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"{Path(path).name} is not UTF-8. Save it as UTF-8 first: guessing the encoding "
                         "would damage letters such as ş, ğ or é.")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cues: list[SrtCue] = []
    i = 0
    while i < len(lines):
        m = _TIMES.search(lines[i])
        i += 1
        if not m:
            continue
        body = []
        while i < len(lines) and lines[i].strip():
            body.append(lines[i].strip())
            i += 1
        if body:
            cues.append(SrtCue(_seconds(m.group(1)), _seconds(m.group(2)), "\n".join(body)))
    if not cues:
        raise ValueError(f"No subtitles found in {Path(path).name} (SRT and WebVTT are read).")
    return sorted(cues, key=lambda c: c.start)


def retime(cues: list[SrtCue], shift: float, speed: float) -> tuple[list[SrtCue], int]:
    """Times multiplied by ``speed``, then moved; cues that end up before 0 are dropped."""
    out, dropped = [], 0
    for c in cues:
        start, end = c.start * speed + shift, c.end * speed + shift
        if end <= 0:
            dropped += 1
        else:
            out.append(SrtCue(max(0.0, start), end, c.text))
    return out, dropped


def untangle(cues: list[SrtCue]) -> tuple[list[SrtCue], int]:
    """End each cue where the next one starts, if it ran over it."""
    out, fixed = [], 0
    for c, following in zip(cues, [*cues[1:], None]):
        if following and c.start < following.start < c.end:
            c, fixed = SrtCue(c.start, following.start, c.text), fixed + 1
        out.append(c)
    return out, fixed


def too_fast(cues: list[SrtCue]) -> list[int]:
    """Numbers (from 1) of the cues that are shown too briefly to be read."""
    return [n for n, c in enumerate(cues, 1)
            if len(re.sub(r"<[^>]+>|\s+", " ", c.text).strip()) > FAST_READING * max(0.001, c.end - c.start)]


def write(cues: list[SrtCue], fmt: str) -> str:
    if fmt == "srt":
        return build_srt(cues)
    if fmt == "vtt":
        body = re.sub(r"(\d\d:\d\d:\d\d),(\d{3})(?= -->|$)", r"\1.\2", build_srt(cues), flags=re.M)
        return "WEBVTT\n\n" + body
    return "\n".join(re.sub(r"<[^>]+>", "", " ".join(c.text.split())) for c in cues) + "\n"
