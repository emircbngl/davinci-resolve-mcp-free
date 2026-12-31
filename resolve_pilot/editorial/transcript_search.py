"""Find where something is said, across every transcript stored on this machine.

The words are compared without case, accents and punctuation ("ışık" finds "Işık" and
"isik"), and a query word of four letters or more also finds longer words that begin with
it: "kamera" finds "kamerayı", "render" finds "rendering". Meaning is the agent's part: it
passes synonyms as further queries.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from resolve_pilot.editorial import wordcut
from resolve_pilot.transcribe import store as transcripts
from resolve_pilot.transcribe.whisper import Segment

# Written without spaces: every character is a token of its own.
_UNSPACED = "\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff"
_TOKEN = re.compile(rf"[{_UNSPACED}]|[^\W{_UNSPACED}]+")
_PREFIX_MIN = 4
_NEAR_TOKENS = 20


@dataclass
class Hit:
    kind: str   # "phrase": the words in a row; "near": all of them within _NEAR_TOKENS
    first: int
    last: int


def tokens(text: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", text.replace("ı", "i").replace("İ", "i"))
    plain = "".join(c for c in plain if not unicodedata.combining(c)).casefold()
    return _TOKEN.findall(plain)


def _same(word: str, wanted: str, whole_words: bool) -> bool:
    return word == wanted or (not whole_words and len(wanted) >= _PREFIX_MIN and word.startswith(wanted))


def match(words: list[str], wanted: list[str], whole_words: bool = False) -> list[Hit]:
    """Where ``wanted`` occurs in ``words``: in a row, else close together."""
    n = len(wanted)
    hits: list[Hit] = []
    i = 0
    while n and i <= len(words) - n:
        if all(_same(words[i + k], wanted[k], whole_words) for k in range(n)):
            hits.append(Hit("phrase", i, i + n - 1))
            i += n
        else:
            i += 1
    if n < 2:
        return hits
    in_phrase = {k for h in hits for k in range(h.first, h.last + 1)}
    i = 0
    while i < len(words):
        missing, last = set(wanted), i
        if i not in in_phrase and any(_same(words[i], w, whole_words) for w in missing):
            for k in range(i, min(len(words), i + _NEAR_TOKENS)):
                if k in in_phrase:
                    break
                found = {w for w in missing if _same(words[k], w, whole_words)}
                if found:
                    missing -= found
                    last = k
                if not missing:
                    break
            if not missing:
                first, rest = last, set(wanted)  # the closest they come: back from the last one
                for k in range(last, i - 1, -1):
                    rest -= {w for w in rest if _same(words[k], w, whole_words)}
                    first = k
                    if not rest:
                        break
                hits.append(Hit("near", first, last))
                i = last
        i += 1
    return hits


def stored(folder: Path | None = None) -> list[dict[str, Any]]:
    """The newest transcript of each source file, optionally only of files under a folder."""
    newest: dict[str, dict[str, Any]] = {}
    for path in sorted(transcripts.transcripts_dir().glob("t-*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            source, _ = str(data["source_path"]), data["segments"]
        except (OSError, ValueError, KeyError, TypeError):
            continue  # half-written or foreign file: not a transcript
        if folder is not None and not Path(source).is_relative_to(folder):
            continue
        # One with word times wins over one without: its hits are exact.
        rank = (any(s.get("words") for s in data["segments"]), str(data.get("created", "")))
        if source not in newest or rank > newest[source]["rank"]:
            newest[source] = {"rank": rank, "data": data}
    return [newest[s]["data"] for s in sorted(newest)]


def _specs(segments: list[Segment], a: wordcut.Ref, b: wordcut.Ref) -> str | None:
    if not segments[a.seg].words or not segments[b.seg].words:
        return None
    return a.address if a.pos == b.pos else f"{a.address} to {b.address}"


def search(data: dict[str, Any], queries: list[str], whole_words: bool = False) -> list[dict[str, Any]]:
    """Every place in one transcript where one of the queries is said, in order."""
    segments = transcripts.transcript_segments(data)
    refs = wordcut.flatten(segments)
    said = [(t, r) for r in refs for t in tokens(r.word.text)]
    words = [t for t, _ in said]
    out: list[dict[str, Any]] = []
    for query in queries:
        for hit in match(words, tokens(query), whole_words):
            a, b = said[hit.first][1], said[hit.last][1]
            text = " ".join(s.text.strip() for s in segments[a.seg:b.seg + 1])
            row: dict[str, Any] = {
                "query": query, "match": hit.kind, "start": round(a.word.start, 2),
                "end": round(b.word.end, 2),
                "segments": [a.seg] if a.seg == b.seg else [a.seg, b.seg], "text": text}
            if (spec := _specs(segments, a, b)) is not None:
                row["words"] = spec
            out.append(row)
    out.sort(key=lambda r: r["start"])
    return out
