"""The primary correction that brings one shot's colour to another's.

Per channel, a gain and an offset move the shot's average and spread onto the reference's.
That is what an ASC CDL's slope and offset do, so the numbers go straight to grade_clips,
or into a .cube LUT. It compares whole frames: two shots of the same place match well, two
different subjects do not have the same averages to begin with.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

SLOPE_RANGE = (0.5, 2.0)
OFFSET_RANGE = (-0.3, 0.3)


@dataclass(frozen=True)
class Match:
    slope: list[float]
    offset: list[float]
    distance_before: float    # mean difference of the channel averages and spreads, 0-255
    distance_after: float
    limited: bool             # a value ran into its limit: the shots are far apart

    def apply(self, v: float, channel: int) -> float:
        return min(1.0, max(0.0, v * self.slope[channel] + self.offset[channel]))


def _open(path: str | Path):
    from PIL import Image
    with Image.open(path) as img:
        return img.convert("RGB")


def _stats(img) -> tuple[list[float], list[float]]:
    from PIL import ImageStat
    s = ImageStat.Stat(img)
    return list(s.mean), list(s.stddev)


def _distance(a, b) -> float:
    return sum(abs(x - y) for pa, pb in zip(a, b) for x, y in zip(pa, pb)) / 6


def corrected(img, m: Match):
    table = [round(255 * m.apply(i / 255, c)) for c in range(3) for i in range(256)]
    return img.point(table)


def match(shot: str | Path, reference: str | Path, strength: float = 1.0) -> Match:
    a, b = _open(shot), _open(reference)
    sa, sb = _stats(a), _stats(b)
    slope, offset, limited = [], [], False
    for c in range(3):
        k = sb[1][c] / sa[1][c] if sa[1][c] > 1 else 1.0
        held = min(SLOPE_RANGE[1], max(SLOPE_RANGE[0], k))
        o = (sb[0][c] - held * sa[0][c]) / 255
        kept = min(OFFSET_RANGE[1], max(OFFSET_RANGE[0], o))
        limited = limited or held != k or kept != o
        slope.append(round(1 + (held - 1) * strength, 4))
        offset.append(round(kept * strength, 4))
    m = Match(slope, offset, round(_distance(sa, sb), 1), 0.0, limited)
    return Match(slope, offset, m.distance_before, round(_distance(_stats(corrected(a, m)), sb), 1), limited)


def cube(m: Match, title: str, size: int = 33) -> str:
    """The correction as a .cube 3D LUT (red changes fastest)."""
    steps = [i / (size - 1) for i in range(size)]
    r, g, b = ([m.apply(v, c) for v in steps] for c in range(3))
    name = title.replace('"', "'").replace("\n", " ")
    lines = [f'TITLE "{name}"', f"LUT_3D_SIZE {size}"]
    lines += [f"{x:.6f} {y:.6f} {z:.6f}" for z in b for y in g for x in r]
    return "\n".join(lines) + "\n"


def comparison(shot: str | Path, reference: str | Path, m: Match, out: Path, height: int = 360) -> Path:
    """Reference, shot and corrected shot side by side."""
    from PIL import Image
    a, b = _open(shot), _open(reference)
    parts = [img.resize((max(1, round(img.width * height / img.height)), height)) for img in (b, a, corrected(a, m))]
    sheet = Image.new("RGB", (sum(p.width for p in parts) + 16, height), (0, 0, 0))
    x = 0
    for part in parts:
        sheet.paste(part, (x, 0))
        x += part.width + 8
    sheet.save(out, quality=88)
    return out
