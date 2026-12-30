"""Translated captions: the agent translates, this keeps the times and the order.

A draft freezes the captions being translated (numbered, with their times) and collects
the translations, in as many batches as the agent needs. Line numbers therefore always
mean the caption the agent read, even if the plan is edited in between. Drafts live as
JSON under ``~/.resolve-pilot/translations``.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from resolve_pilot._filelock import LockTimeout, file_lock
from resolve_pilot._paths import state_dir
from resolve_pilot.editorial import captions
from resolve_pilot.exporters.srt import SrtCue, wrap_cues
from resolve_pilot.transcribe.whisper import Segment

_ID = re.compile(r"^tr-[0-9a-f]{12}$")
_LANGUAGE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")
COMFORTABLE_CPS = 17.0  # characters a second a viewer reads without hurry
FAST_CPS = 21.0         # beyond this most viewers do not finish the line


def transcript_cues(segments: list[Segment]) -> list[SrtCue]:
    """Captions on the source's own times, broken at sentences and pauses."""
    pieces = [captions.Piece(u.start, u.end, u.text.strip())
              for s in segments for u in (s.words or [s]) if u.text.strip()]
    return captions.cues_from_pieces(pieces)


def _path(draft_id: str) -> Path:
    if not _ID.match(draft_id or ""):
        raise ValueError(f"Invalid draft_id {draft_id!r}: use the one translate_captions returned.")
    return state_dir("translations") / f"{draft_id}.json"


def check_language(language: str) -> str:
    if not _LANGUAGE.match(language or ""):
        raise ValueError(f"language must be a code like 'en', 'tr' or 'pt-BR', got {language!r}")
    return language


def _draft_id(source: dict[str, Any], language: str, rows: list[list[Any]]) -> str:
    key = json.dumps([source, language, rows], ensure_ascii=False, sort_keys=True)
    return "tr-" + hashlib.sha1(key.encode()).hexdigest()[:12]


def _rows(cues: list[SrtCue]) -> list[list[Any]]:
    return [[round(c.start, 3), round(c.end, 3), " ".join(c.text.split())] for c in cues]


def _save(draft: dict[str, Any]) -> None:
    path = _path(draft["draft_id"])
    tmp = path.with_name(f"{path.stem}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


@contextmanager
def _lock(draft_id: str) -> Iterator[None]:
    try:
        with file_lock(_path(draft_id).with_suffix(".lock"), timeout=30.0):
            yield
    except LockTimeout:
        raise ValueError(f"Draft {draft_id!r} is being changed by another call; retry shortly.") from None


def load(draft_id: str) -> dict[str, Any]:
    try:
        return json.loads(_path(draft_id).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"Unknown draft_id {draft_id!r}. Start with translate_captions(language=..., "
                         "transcript_id=... or plan_id=...).") from None


def start(source: dict[str, Any], language: str, cues: list[SrtCue]) -> dict[str, Any]:
    """The draft for these captions in this language: a new one, or the one already begun."""
    rows = _rows(cues)
    draft_id = _draft_id(source, language, rows)
    with _lock(draft_id):
        if _path(draft_id).exists():
            return load(draft_id)
        draft = {"draft_id": draft_id, "source": source, "language": language, "cues": rows, "lines": {}}
        _save(draft)
        return draft


def same_captions(draft: dict[str, Any], cues: list[SrtCue]) -> bool:
    return draft["cues"] == _rows(cues)


def add_lines(draft_id: str, lines: list[tuple[int, str]]) -> dict[str, Any]:
    """Store translations by caption number; a repeated number replaces the earlier text."""
    with _lock(draft_id):
        draft = load(draft_id)
        count = len(draft["cues"])
        bad = [i for i, _ in lines if not 0 <= i < count]
        if bad:
            raise ValueError(f"captions {bad[:10]} do not exist: this draft has 0-{count - 1}. "
                             "Nothing was stored.")
        numbers = [i for i, _ in lines]
        if len(set(numbers)) < len(numbers):
            twice = sorted({i for i in numbers if numbers.count(i) > 1})
            raise ValueError(f"captions {twice[:10]} are in the list twice. Nothing was stored.")
        draft["lines"].update({str(i): " ".join(text.split()) for i, text in lines})
        _save(draft)
        return draft


def missing(draft: dict[str, Any]) -> list[int]:
    return [i for i in range(len(draft["cues"])) if str(i) not in draft["lines"]]


def ranges(numbers: list[int]) -> str:
    """[1, 2, 3, 7] as "1-3, 7"."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and runs[-1][1] == n - 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def numbered(draft: dict[str, Any], offset: int, limit: int) -> list[str]:
    """``[i] start-end (max N) text``: N characters can be read while the caption stands."""
    rows = list(enumerate(draft["cues"]))[offset:offset + limit]
    return [f"[{i}] {a:.2f}-{b:.2f} (max {max(1, int((b - a) * COMFORTABLE_CPS))}) {text}"
            for i, (a, b, text) in rows]


def translated_cues(draft: dict[str, Any], max_chars_per_line: int,
                    max_lines: int) -> tuple[list[SrtCue], list[dict[str, Any]]]:
    """(captions in the new language on the old times, those too long to read in their time).
    An empty translation leaves its caption out."""
    cues, fast = [], []
    for i, (a, b, _) in enumerate(draft["cues"]):
        text = draft["lines"][str(i)]
        if not text:
            continue
        cues.append(SrtCue(a, b, text))
        cps = len(text) / max(0.001, b - a)
        if cps > FAST_CPS:
            fast.append({"index": i, "characters": len(text), "max": int((b - a) * COMFORTABLE_CPS)})
    return wrap_cues(cues, max_chars_per_line, max_lines), fast
