"""Stretches of a long talk that could stand on their own as a Short, and plans for them.

What makes a good Short is what is said, and that is for the agent to judge. This module
does the part that needs no judgement: it only offers stretches that start and end with a
sentence and have the right length, and orders them by signals that can be read off the
words and the sound (a question or a number up front, no "but" or "it" pointing at
something the viewer never saw, a pause after the last word). Every signal that moved a
score is named, so the order can be argued with.

Words are addressed as in `wordcut`: "12.3" is word 3 of segment 12.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from statistics import median

from resolve_pilot.editorial import wordcut
from resolve_pilot.editorial.wordcut import Ref, Sound
from resolve_pilot.transcribe.whisper import Segment

_CLOSING = "\"'”’»)]"
_SENTENCE_END = (".", "?", "!", "…", "。", "？", "！", "؟", "।")
_QUESTION = ("?", "？", "؟")
_UNIT_PAUSE_SECONDS = 0.8    # a pause this long ends a sentence Whisper did not punctuate
_UNIT_MAX_SECONDS = 12.0     # after this an unpunctuated run also ends with its segment
_THOUGHT_PAUSE_SECONDS = 0.5  # a pause that sounds like a finished thought
_DEAD_AIR_SECONDS = 0.7

# First words that need what came before. Only for languages listed; others are judged on
# punctuation, numbers, pace and pauses.
_CONTINUES = {
    "en": {"and", "but", "so", "because", "or", "also", "then", "which", "anyway", "plus", "though"},
    "tr": {"ve", "ama", "fakat", "çünkü", "yani", "ancak", "ayrıca", "sonra", "veya", "hem", "üstelik"},
}
_REFERS_BACK = {
    "en": {"it", "it's", "this", "that", "that's", "they", "he", "she", "these", "those", "them"},
    "tr": {"o", "bu", "bunu", "onu", "onlar", "bunlar", "bunun", "onun", "şu", "öyle", "böyle"},
}
_HOOKS = {
    "en": {"why", "how", "never", "secret", "mistake", "mistakes", "worst", "best", "biggest",
           "nobody", "everyone", "stop", "wrong", "truth", "imagine"},
    "tr": {"neden", "niye", "nasıl", "asla", "sır", "sırrı", "hata", "hatası", "hatayı", "en",
           "kimse", "herkes", "yanlış", "gerçek", "düşünün", "hayal"},
}
_GREETINGS = {
    "en": {"hello", "hi", "hey", "welcome"},
    "tr": {"merhaba", "merhabalar", "selam", "selamlar", "hoşgeldiniz"},
}
_ADDRESS = re.compile(r"\s*(\d+)(?:\.(\d+))?\s*")


@dataclass
class Unit:
    """A sentence, or what a pause makes one."""
    refs: list[Ref]
    pause_after: float = 0.0
    credit: bool = False
    words: list[str] = field(default_factory=list)  # normalized, without empty ones

    @property
    def start(self) -> float:
        return self.refs[0].word.start

    @property
    def end(self) -> float:
        return self.refs[-1].word.end

    @property
    def text(self) -> str:
        return " ".join(r.word.text.strip() for r in self.refs)

    @property
    def complete(self) -> bool:
        return self.text.rstrip(_CLOSING).endswith(_SENTENCE_END)


def sentences(segments: list[Segment], levels: list[float] | None = None,
              language: str | None = None) -> list[Unit]:
    """The talk as sentences, whatever segments Whisper cut it into."""
    refs = [r for r in wordcut.flatten(segments) if r.word.text.strip()]
    credits = {c["segment"] for c in wordcut.credit_lines(segments)}
    sound = Sound(levels)
    units: list[Unit] = []
    cur: list[Ref] = []
    for i, r in enumerate(refs):
        cur.append(r)
        nxt = refs[i + 1] if i + 1 < len(refs) else None
        if nxt is None:
            pause = 0.0
        elif sound.measured:
            valley = sound.gap(r.word, nxt.word)
            pause = valley.seconds if valley else 0.0
        else:
            pause = max(0.0, nxt.word.start - r.word.end)
        ended = r.word.text.strip().rstrip(_CLOSING).endswith(_SENTENCE_END)
        new_segment = nxt is not None and nxt.seg != r.seg
        too_long = r.word.end - cur[0].word.start >= _UNIT_MAX_SECONDS and new_segment
        # An invented credit line must not share a sentence with real speech.
        credit_edge = new_segment and ((r.seg in credits) != (nxt.seg in credits))
        if nxt is None or ended or pause >= _UNIT_PAUSE_SECONDS or too_long or credit_edge:
            words = [w for x in cur for t in x.word.text.split()
                     if (w := wordcut.normalize(t, language))]
            units.append(Unit(cur, pause, r.seg in credits, words))
            cur = []
    return units


def _judge(units: list[Unit], i: int, j: int, lang: str, usual_pace: float,
           fillers: set[tuple[int, int]]) -> tuple[int, list[str], list[str]]:
    """(score 0-100, what speaks for it, what speaks against it) for sentences i..j."""
    first, last = units[i], units[j]
    good: list[tuple[int, str]] = []
    bad: list[tuple[int, str]] = []
    opener = first.words[0] if first.words else ""
    if first.text.rstrip(_CLOSING).endswith(_QUESTION):
        good.append((15, "opens with a question"))
    if any(ch.isdigit() for ch in first.text):
        good.append((8, "a number in the first sentence"))
    if hooks := sorted(set(first.words[:12]) & _HOOKS.get(lang, set())):
        good.append((8, f"hook word up front: {', '.join(hooks)}"))
    if opener in _CONTINUES.get(lang, set()):
        bad.append((20, f"starts with '{opener}', so it continues an earlier thought"))
    elif opener in _REFERS_BACK.get(lang, set()):
        bad.append((8, f"starts with '{opener}': check that it is clear what that means"))
    elif opener in _GREETINGS.get(lang, set()):
        bad.append((10, "starts with a greeting"))
    if i > 0 and not units[i - 1].complete and units[i - 1].pause_after < _UNIT_PAUSE_SECONDS:
        bad.append((10, "may start in the middle of a sentence"))
    if last.complete:
        good.append((10, "ends with a finished sentence"))
    elif last.pause_after < _UNIT_PAUSE_SECONDS and j + 1 < len(units):
        bad.append((15, "may end in the middle of a sentence"))
    if last.pause_after >= _THOUGHT_PAUSE_SECONDS or j + 1 == len(units):
        good.append((8, "a pause after the last word"))
    if j + 1 < len(units) and units[j + 1].words[:1] and \
            units[j + 1].words[0] in _CONTINUES.get(lang, set()):
        bad.append((6, f"the next sentence goes on with '{units[j + 1].words[0]}'"))

    seconds = max(0.1, last.end - first.start)
    count = sum(len(u.words) for u in units[i:j + 1])
    pace = count / seconds
    if usual_pace > 0 and pace >= 1.1 * usual_pace:
        good.append((6, "spoken faster than the rest of the talk"))
    elif usual_pace > 0 and pace <= 0.7 * usual_pace:
        bad.append((8, "slower than the rest of the talk"))
    dead = sum(u.pause_after for u in units[i:j] if u.pause_after >= _DEAD_AIR_SECONDS)
    if dead / seconds > 0.15:
        bad.append((6, f"{dead:.0f} s of pauses between sentences (max_pause_seconds shortens them)"))
    if fillers and count:
        said = sum((r.seg, r.idx) in fillers for u in units[i:j + 1] for r in u.refs)
        if said / count > 0.05:
            bad.append((5, f"{said} filler words"))
    score = 50 + sum(p for p, _ in good) - sum(p for p, _ in bad)
    return max(0, min(100, score)), [t for _, t in good], [t for _, t in bad]


def find(segments: list[Segment], levels: list[float] | None = None, language: str | None = None,
         min_seconds: float = 15.0, max_seconds: float = 60.0, count: int = 8) -> list[dict]:
    """The best stretches of whole sentences, best first, none overlapping another."""
    if max_seconds < min_seconds:
        raise ValueError(f"max_seconds ({max_seconds:g}) must not be below min_seconds ({min_seconds:g})")
    lang = (language or "").lower()[:2]
    units = sentences(segments, levels, language)
    paces = [len(u.words) / (u.end - u.start) for u in units if u.end - u.start >= 1.0]
    usual = median(paces) if paces else 0.0
    scan = wordcut.scan(segments, None, language=language, limit=len(segments) * 100)
    fillers = {tuple(int(n) for n in f["drop"].split(".")) for f in scan["fillers"]
               if f["kind"] == "hesitation"}
    middle = (min_seconds + max_seconds) / 2
    best: list[tuple[tuple[float, float], int, int, tuple[int, list[str], list[str]]]] = []
    for i, first in enumerate(units):
        top = None
        for j in range(i, len(units)):
            seconds = units[j].end - first.start
            if units[j].credit or seconds > max_seconds:
                break
            if seconds < min_seconds:
                continue
            judged = _judge(units, i, j, lang, usual, fillers)
            key = (-judged[0], abs(seconds - middle))
            if top is None or key < top[0]:
                top = (key, i, j, judged)
        if top:
            best.append(top)
    best.sort(key=lambda t: (t[0], t[1]))
    taken: list[tuple[int, int]] = []
    out = []
    for _, i, j, (score, good, bad) in best:
        if len(out) >= count:
            break
        if any(i <= b and a <= j for a, b in taken):
            continue
        taken.append((i, j))
        a, b = units[i].refs[0], units[j].refs[-1]
        out.append({
            "from_word": a.address, "to_word": b.address,
            "start": round(a.word.start, 2), "end": round(b.word.end, 2),
            "seconds": round(b.word.end - a.word.start, 1), "score": score,
            "for": good, "against": bad,
            "text": " ".join(u.text for u in units[i:j + 1]),
        })
    return out


def _address(value: str, segments: list[Segment], last: bool) -> tuple[int, int]:
    m = _ADDRESS.fullmatch(str(value))
    if not m:
        raise ValueError(f"{value!r} is not a word: write 'segment.word' (e.g. '12.3'), or 'segment'")
    seg = int(m[1])
    if seg >= len(segments):
        raise ValueError(f"{value!r}: the transcript has segments 0-{len(segments) - 1}")
    count = max(1, len(segments[seg].words))
    idx = int(m[2]) if m[2] is not None else (count - 1 if last else 0)
    if idx >= count:
        raise ValueError(f"{value!r}: segment {seg} has words 0-{count - 1}")
    return seg, idx


def word_range(segments: list[Segment], from_word: str, to_word: str) -> tuple[list[int], list[str]]:
    """(segment_indices, drop_words) that leave exactly from_word..to_word, for transcript_cut."""
    (a, i), (b, j) = _address(from_word, segments, False), _address(to_word, segments, True)
    if (b, j) < (a, i):
        raise ValueError(f"to_word {to_word!r} comes before from_word {from_word!r}")
    drop = []
    if i > 0:
        drop.append(f"{a}.0-{i - 1}")
    count = len(segments[b].words)
    if j < count - 1:
        drop.append(f"{b}.{j + 1}-{count - 1}")
    # Segments in which nothing is said would fail the cut only when they are all there is.
    return list(range(a, b + 1)), drop
