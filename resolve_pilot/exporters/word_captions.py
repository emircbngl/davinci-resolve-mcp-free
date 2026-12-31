"""Captions that light up the word being said, as a ProRes 4444 .mov with alpha.

Resolve's subtitle track styles a whole caption, not one word of it, so these are drawn
here like the other overlays (see overlays.py) and laid over the edit on V2+. A caption
only changes when the voice reaches the next word, so each look is drawn once and its
frame repeated.
"""
from __future__ import annotations

import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from resolve_pilot.editorial.captions import Piece, WordCue, word_cues
from resolve_pilot.exporters.overlays import _image_lib, _rgb, encode, font

STYLES = ("color", "box")
_WIDTH_SHARE = 0.86      # of the frame's width a line may take
_LINE_HEIGHT = 1.2       # of the font's own ascent + descent


@dataclass(frozen=True)
class Style:
    width: int = 1920
    height: int = 1080
    fps: float = 30.0
    style: str = "color"
    color: tuple[float, float, float] = (1.0, 1.0, 1.0)
    highlight: tuple[float, float, float] = (1.0, 0.85, 0.0)
    size: float | None = None                       # font size / the frame's shorter side
    position: tuple[float, float] | None = None     # middle of the block, origin bottom-left
    max_words: int = 5
    max_lines: int = 2
    uppercase: bool = False
    language: str | None = None
    font_path: str | None = None

    def check(self) -> None:
        if self.style not in STYLES:
            raise ValueError(f"style must be one of {', '.join(STYLES)}")
        if not (16 <= self.width <= 7680 and 16 <= self.height <= 4320) or self.width % 2 or self.height % 2:
            raise ValueError("width and height must be even and 16-7680 x 16-4320")
        if not 1 <= self.fps <= 120:
            raise ValueError("fps must be 1-120")
        if self.size is not None and not 0 < self.size <= 0.5:
            raise ValueError("size is a fraction of the frame's shorter side, 0-0.5")
        if self.position is not None and any(not 0 <= v <= 1 for v in self.position):
            raise ValueError("position is [x, y] in 0-1, origin bottom-left")
        if self.max_words < 1 or self.max_lines < 1:
            raise ValueError("max_words and max_lines must be at least 1")

    @property
    def px(self) -> int:
        return max(8, round((self.size or 0.075) * min(self.width, self.height)))

    @property
    def center(self) -> tuple[float, float]:
        # Upright video: above the buttons and texts the apps lay over the bottom fifth.
        return self.position or (0.5, 0.30 if self.height > self.width else 0.14)


def upper(text: str, language: str | None) -> str:
    """Capitals; Turkish and Azerbaijani keep the dot of i (İ) and have none on ı (I)."""
    if (language or "").lower()[:2] in ("tr", "az"):
        text = text.replace("i", "İ")
    return text.upper()


def _check_text(pieces: list[Piece], f, font_path: str | None) -> None:
    chars = sorted({c for p in pieces for c in p.text if not c.isspace()})
    if any(unicodedata.bidirectional(c) in ("R", "AL") for c in chars):
        raise ValueError("Right-to-left text (Arabic, Hebrew...) cannot be laid out word by word here; "
                         "use export_srt / add_subtitles for it.")

    def look(c: str):
        mask = f.getmask(c)
        return mask.size, bytes(mask)

    missing_box = look("\U0010fffe")   # never a character: what the font draws for one it lacks
    missing = [c for c in chars if unicodedata.category(c)[0] in "LNS" and look(c) == missing_box]
    if missing:
        raise ValueError(f"The font has no {' '.join(missing[:10])}; pass font_path, a .ttf/.otf file "
                         f"that has them{' (not ' + font_path + ')' if font_path else ''}.")


def _wrap(words: list[str], width_of: Callable[[str], float], room: float) -> list[list[int]]:
    """Word indices per line."""
    lines: list[list[int]] = []
    for i, word in enumerate(words):
        if lines and width_of(" ".join([*(words[k] for k in lines[-1]), word])) <= room:
            lines[-1].append(i)
        else:
            lines.append([i])
    return lines


def make_cues(pieces: list[Piece], s: Style, end: float | None = None) -> list[WordCue]:
    """The words grouped into captions that fit the frame in this style."""
    s.check()
    if s.uppercase:
        pieces = [Piece(p.start, p.end, upper(p.text, s.language)) for p in pieces]
    f = font(s.font_path, s.px)
    _check_text(pieces, f, s.font_path)
    room = s.width * _WIDTH_SHARE
    return word_cues(pieces, s.max_words,
                     lambda words: len(_wrap(words, f.getlength, room)) <= s.max_lines, end)


def onsets(cue: WordCue, fps: float) -> list[int]:
    """The frame each word lights up on, from the cue's first frame to before its last.
    Words Whisper stacked on one moment share the time until the next one."""
    first, end = round(cue.start * fps), round(cue.end * fps)
    at = [first]
    for p in cue.words[1:]:
        at.append(min(end, max(at[-1], round(p.start * fps))))
    i = 0
    while i < len(at):
        j = i + 1
        while j < len(at) and at[j] == at[i]:
            j += 1
        until = at[j] if j < len(at) else end
        for k in range(i + 1, j):
            at[k] = at[i] + (until - at[i]) * (k - i) // (j - i)
        i = j
    return at


def draw(cue: WordCue, active: int, s: Style):
    """The frame with word ``active`` of the caption lit."""
    image, image_draw, _ = _image_lib()
    words = [p.text for p in cue.words]
    room, px = s.width * _WIDTH_SHARE, s.px
    f = font(s.font_path, px)
    widest = max(f.getlength(w) for w in words)
    if widest > room:   # one word longer than the line: this caption is set smaller
        px = max(8, int(px * room / widest))
        f = font(s.font_path, px)
    lines = _wrap(words, f.getlength, room)
    for share in (0.5, 0.6, 0.7, 0.8, 0.9):   # the narrowest block with as many lines: even ones
        even = _wrap(words, f.getlength, max(room * share, f.getlength(max(words, key=f.getlength))))
        if len(even) == len(lines):
            lines = even
            break
    ascent, descent = f.getmetrics()
    step = (ascent + descent) * _LINE_HEIGHT
    cx, cy = s.center
    block = step * len(lines)
    top = min(max((1 - cy) * s.height - block / 2, 0), max(0, s.height - block))
    placed = []
    for n, line in enumerate(lines):
        text = " ".join(words[i] for i in line)
        wide = f.getlength(text)
        left = min(max(cx * s.width - wide / 2, (s.width - room) / 2), (s.width + room) / 2 - wide)
        for k, i in enumerate(line):
            before = "".join(words[j] + " " for j in line[:k])
            placed.append((i, left + f.getlength(before), top + step * n + ascent))

    frame = image.new("RGBA", (s.width, s.height), (0, 0, 0, 0))
    pen = image_draw.Draw(frame)
    outline = max(1, round(px * 0.08))
    for i, x, y in placed:   # all outlines first, so none covers a neighbour's letters
        pen.text((x, y), words[i], font=f, anchor="ls", fill=_rgb((0, 0, 0)),
                 stroke_width=outline, stroke_fill=_rgb((0, 0, 0)))
    if s.style == "box":
        i, x, y = next(p for p in placed if p[0] == active)
        pad = px * 0.14
        head = min(-ascent, f.getbbox("ĞİÅ", anchor="ls")[1])   # marks on capitals rise above the ascent
        shape = image.new("L", frame.size, 0)
        image_draw.Draw(shape).rounded_rectangle(
            [x - pad, y + head - outline, x + f.getlength(words[i]) + pad, y + descent + outline], radius=px * 0.18, fill=255)
        frame.paste(image.new("RGBA", frame.size, _rgb(s.highlight)), (0, 0), shape)
    for i, x, y in placed:
        lit = i == active and s.style == "color"
        pen.text((x, y), words[i], font=f, anchor="ls", fill=_rgb(s.highlight if lit else s.color))
    return frame


def _frames(cues: list[WordCue], s: Style, total: int) -> Iterator[bytes]:
    blank = bytes(s.width * s.height * 4)
    at = 0
    for cue in cues:
        end = min(total, round(cue.end * s.fps))
        starts = onsets(cue, s.fps)
        for i, start in enumerate(starts):
            until = min(end, starts[i + 1]) if i + 1 < len(starts) else end
            if until <= max(at, start):
                continue
            while at < start:
                yield blank
                at += 1
            look = draw(cue, i, s).tobytes()
            while at < until:
                yield look
                at += 1
    while at < total:
        yield blank
        at += 1


def render(cues: list[WordCue], s: Style, seconds: float, out: Path, ffmpeg: str = "ffmpeg") -> dict:
    """Write the captions to ``out``, ``seconds`` long from the timeline's start."""
    s.check()
    total = max(1, round(seconds * s.fps))
    encode(_frames(cues, s, total), s.width, s.height, s.fps, out, ffmpeg)
    return {"path": str(out), "captions": len(cues), "words": sum(len(c.words) for c in cues),
            "width": s.width, "height": s.height, "fps": s.fps, "frames": total,
            "duration_seconds": round(total / s.fps, 3), "size_mb": round(out.stat().st_size / 1e6, 1),
            "codec": "ProRes 4444 with alpha"}
