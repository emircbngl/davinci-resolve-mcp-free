"""YouTube chapters: the list pasted into a video's description.

YouTube shows chapters only when the list follows its rules: the first timestamp is 0:00,
there are at least three, and each chapter lasts at least ten seconds. A list that breaks
one of them is silently ignored on the watch page, so this module repairs what it can
(a missing 0:00, a chapter too short) and says what it changed and what is still wrong.
"""
from __future__ import annotations

from dataclasses import dataclass

MIN_CHAPTERS = 3
MIN_CHAPTER_SECONDS = 10.0


@dataclass(frozen=True)
class Chapter:
    start: float    # seconds from the start of the video
    title: str


def timestamp(seconds: float, hours: bool) -> str:
    """0:00 / 12:34, or 0:00:00 / 1:02:03 for videos an hour or longer."""
    s = int(seconds)          # YouTube counts whole seconds; a chapter never starts late
    h, rest = divmod(s, 3600)
    m, sec = divmod(rest, 60)
    return f"{h}:{m:02d}:{sec:02d}" if hours else f"{m}:{sec:02d}"


def youtube_chapters(chapters: list[Chapter], duration: float | None = None,
                     intro_title: str = "Intro") -> dict:
    """The description text and what had to change for YouTube to show it.

    `duration` (seconds) lets the last chapter be checked too; without it only the others
    are. Chapters closer than ten seconds to the one before are dropped (the earlier one
    keeps the time), and a list that does not start at 0:00 gets `intro_title` there.
    """
    if any(c.start < 0 for c in chapters):
        raise ValueError("A chapter cannot start before the video does.")
    changes: list[str] = []
    ordered = sorted(chapters, key=lambda c: c.start)
    titled = [Chapter(c.start, c.title.strip() or f"Chapter {i + 1}") for i, c in enumerate(ordered)]
    if not titled or int(titled[0].start) > 0:
        titled.insert(0, Chapter(0.0, intro_title))
        changes.append(f"Added '{intro_title}' at 0:00: YouTube needs the first chapter there.")
    elif titled[0].start > 0:
        titled[0] = Chapter(0.0, titled[0].title)
    kept: list[Chapter] = [titled[0]]
    for c in titled[1:]:
        gap = c.start - kept[-1].start
        if gap < MIN_CHAPTER_SECONDS:
            changes.append(f"Dropped '{c.title}' at {c.start:.1f}s: only {gap:.1f}s after "
                           f"'{kept[-1].title}' (YouTube needs {MIN_CHAPTER_SECONDS:.0f}s).")
            continue
        kept.append(c)
    problems: list[str] = []
    if duration is not None:
        if duration < MIN_CHAPTER_SECONDS * MIN_CHAPTERS:
            problems.append(f"The video is {duration:.0f}s; YouTube chapters need at least "
                            f"{MIN_CHAPTER_SECONDS * MIN_CHAPTERS:.0f}s.")
        while len(kept) > 1 and duration - kept[-1].start < MIN_CHAPTER_SECONDS:
            last = kept.pop()
            changes.append(f"Dropped '{last.title}' at {last.start:.1f}s: it would last "
                           f"{max(0.0, duration - last.start):.1f}s, under {MIN_CHAPTER_SECONDS:.0f}s.")
    if len(kept) < MIN_CHAPTERS:
        problems.append(f"{len(kept)} chapter(s); YouTube shows chapters only from {MIN_CHAPTERS} on. "
                        "Add markers (or name more plan clips) at least 10 s apart.")
    hours = max([duration or 0.0] + [c.start for c in kept]) >= 3600
    rows = [{"start": round(c.start, 3), "timestamp": timestamp(c.start, hours), "title": c.title}
            for c in kept]
    return {
        "valid": not problems,
        "text": "\n".join(f"{r['timestamp']} {r['title']}" for r in rows),
        "chapters": rows,
        "changes": changes,
        "problems": problems,
    }
