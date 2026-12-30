"""Where in a talk other footage would help, from what is said and where it is cut.

Two things call for B-roll and can be measured: a jump cut (the same shot continues at a
later moment, so the speaker's head hops), and a long time on the same face. A third can
only be guessed at from the words: something that could be shown. Those moments are
offered with the words spoken there; what to show is the agent's choice.

Every slot begins and ends with a word, so the picture changes on speech and not across it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from resolve_pilot.editorial.captions import Piece
from resolve_pilot.editorial.roughcut import RoughCutPlan, plan_to_timeline_spec
from resolve_pilot.exporters.fcpxml import layout

_SENTENCE_END = (".", "?", "!", "…")
_PHRASE_PAUSE_SECONDS = 0.3
_LEAD_SECONDS = 0.6     # the B-roll is on before the jump cut...
_TAIL_SECONDS = 0.8     # ...and stays after it
_JUMP_MIN_SECONDS = 0.04  # less left out than a frame: the join is seamless
_POINTS_AT = re.compile(
    r"\b(look at|as you can see|you can see|here you see|this is what|for example|for instance|imagine"
    r"|bakın|görüyorsunuz|gördüğünüz|göreceğiniz|mesela|örneğin|hayal edin|şöyle bir)\b", re.IGNORECASE)


@dataclass
class Slot:
    start: float
    end: float
    text: str
    score: int
    reasons: list[str]


def jump_cuts(plan: RoughCutPlan) -> list[float]:
    """Timeline times where one shot is cut to a later or earlier moment of the same file.
    A dissolve there already softens the jump."""
    if not plan.clips or plan.fps <= 0:
        return []
    lay = layout(plan_to_timeline_spec(plan))
    out = []
    for i, (a, b) in enumerate(zip(plan.clips, plan.clips[1:])):
        if (a.source_path == b.source_path and lay.edges[i + 1] == 0
                and abs(b.in_seconds - a.out_seconds) >= _JUMP_MIN_SECONDS):
            out.append(lay.bounds[i + 1] / plan.fps)
    return out


def clip_ranges(plan: RoughCutPlan, indices: list[int]) -> list[tuple[float, float]]:
    """Where these clips play on the timeline."""
    if not indices:
        return []
    bounds = layout(plan_to_timeline_spec(plan)).bounds
    return [(bounds[i] / plan.fps, bounds[i + 1] / plan.fps) for i in indices]


def _phrases(pieces: list[Piece]) -> list[tuple[int, int]]:
    out, first = [], 0
    for i, p in enumerate(pieces):
        last = i + 1 == len(pieces)
        if last or p.text.endswith(_SENTENCE_END) or pieces[i + 1].start - p.end >= _PHRASE_PAUSE_SECONDS:
            out.append((first, i))
            first = i + 1
    return out


def _stretch(pieces: list[Piece], first: int, min_seconds: float, max_seconds: float,
             until: float = 0.0) -> int | None:
    """The last word of a slot from word ``first``: past ``until``, at least min_seconds and,
    where a phrase ends within max_seconds, up to there."""
    start, enough = pieces[first].start, None
    for k in range(first, len(pieces)):
        if pieces[k].end - start > max_seconds:
            break
        if pieces[k].end >= until and pieces[k].end - start >= min_seconds:
            enough = k
            if pieces[k].text.endswith(_SENTENCE_END):
                break
    return enough


def _shows(text: str) -> list[tuple[int, str]]:
    found = []
    if m := _POINTS_AT.search(text):
        found.append((15, f"points at something: '{m[0].lower()}'"))
    if any(c.isdigit() for c in text):
        found.append((8, "a number that could be shown"))
    names = [w.strip(".,;:!?…\"'()") for w in text.split()[1:]]
    names = [w for a, w in zip(text.split(), names)
             if len(w) > 2 and w[0].isupper() and not a.endswith(_SENTENCE_END)]
    if names:
        found.append((8, f"names {', '.join(dict.fromkeys(names[:3]))}"))
    return found


def suggest(pieces: list[Piece], jumps: list[float] = (), keep_clear: list[tuple[float, float]] = (),
            per_minute: float = 4.0, min_seconds: float = 2.0, max_seconds: float = 5.0,
            intro_seconds: float = 3.0, min_gap_seconds: float = 4.0,
            language: str | None = None) -> list[Slot]:
    """Slots in timeline order. ``keep_clear`` are ranges that already show something else."""
    if max_seconds < min_seconds:
        raise ValueError(f"max_seconds ({max_seconds:g}) must not be below min_seconds ({min_seconds:g})")
    if not pieces:
        return []
    german = (language or "").lower().startswith("de")  # every noun has a capital there
    options: list[Slot] = []

    def offer(first: int, last: int, score: int, reasons: list[str]) -> None:
        a, b = pieces[first].start, pieces[last].end
        if a < intro_seconds or any(a < y and x < b for x, y in keep_clear):
            return
        text = " ".join(p.text for p in pieces[first:last + 1])
        covered = [j for j in jumps if a < j < b]
        if covered:
            score += 40 + 5 * (len(covered) - 1)
            reasons = [f"covers the jump cut{'s' if len(covered) > 1 else ''} at "
                       + ", ".join(f"{j:.2f}" for j in covered)] + reasons
        for points, why in _shows(text):
            if not (german and why.startswith("names")):
                score += points
                reasons = [*reasons, why]
        options.append(Slot(a, b, text, score, reasons))

    for first, _ in _phrases(pieces):
        last = _stretch(pieces, first, min_seconds, max_seconds)
        if last is not None:
            offer(first, last, 0, [])
    for jump in jumps:
        before = [i for i, p in enumerate(pieces) if p.start <= jump - _LEAD_SECONDS]
        if not before:
            continue
        last = _stretch(pieces, before[-1], min_seconds, max_seconds, jump + _TAIL_SECONDS)
        if last is not None:
            offer(before[-1], last, 5, [])

    span = pieces[-1].end - pieces[0].start
    wanted = max(1, round(span / 60.0 * per_minute))
    chosen: list[Slot] = []
    pool = sorted(options, key=lambda s: (-s.score, s.start))

    def room(s: Slot) -> bool:
        return all(s.start >= c.end + min_gap_seconds or s.end + min_gap_seconds <= c.start
                   for c in chosen)

    for s in pool:
        if len(chosen) >= wanted:
            break
        if s.score > 0 and room(s):
            chosen.append(s)
    # What is left goes where the same picture stands longest.
    while len(chosen) < wanted:
        free = [s for s in pool if s.score == 0 and room(s)]
        if not free:
            break
        marks = [0.0, *(t for c in chosen for t in (c.start, c.end)), pieces[-1].end]

        def alone(s: Slot) -> float:
            return min(abs((s.start + s.end) / 2 - m) for m in marks)

        s = max(free, key=lambda s: (alone(s), -s.start))
        s.reasons = [f"breaks up {_since(s, chosen, pieces[-1].end):.0f} s of the same shot"]
        s.score = 1
        chosen.append(s)
    return sorted(chosen, key=lambda s: s.start)


def _since(slot: Slot, chosen: list[Slot], end: float) -> float:
    before = max((c.end for c in chosen if c.end <= slot.start), default=0.0)
    after = min((c.start for c in chosen if c.start >= slot.end), default=end)
    return after - before
