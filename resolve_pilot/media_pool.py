"""What the media pool tools work out on this machine, from the rows ``media_pool.lua`` reads.

Resolve's Console Lua cannot look at files (no ``io``), and the names of its clip properties
are not all measured, so whether a file exists, when it was recorded and which proxy belongs to
it are decided here, from the files themselves.
"""
from __future__ import annotations

import os
import re
import shutil
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from typing import Any

from resolve_pilot.analyzers.media import MediaInfo, probe_media_cached

Row = dict[str, Any]

NO_DATE = "No date"
NO_CAMERA = "Unknown camera"
# What Resolve may know about a clip, for formats ffprobe cannot read.
CAMERA_FIELDS = ("Camera #", "Camera Type")
DATE_FIELDS = ("Date Recorded",)

_SEQUENCE = re.compile(r"\[(\d+)-\d+\]")   # shot_[0001-0240].exr, an image sequence
_PROXY_FILES = {".mov", ".mp4", ".m4v", ".mxf", ".mkv", ".avi", ".braw", ".mts", ".m2ts"}
_PROXY_SUFFIX = re.compile(r"[ ._-]?proxy$", re.I)


def file_state(path: str) -> str:
    """"there", "missing", or "unknown" when the system does not let us look."""
    for candidate in dict.fromkeys((path, _SEQUENCE.sub(r"\1", path))):
        try:
            os.stat(candidate)
            return "there"
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ValueError):
            return "unknown"
    return "missing"


def missing(rows: Iterable[Row]) -> list[Row]:
    """Clips whose file is gone, or that Resolve itself calls offline. ``why`` says which."""
    out = []
    for r in rows:
        if not r.get("path"):
            continue
        if file_state(r["path"]) == "missing":
            out.append({**r, "why": "not on disk"})
        elif str(r.get("status") or "").strip().lower() == "offline":
            out.append({**r, "why": "offline in Resolve, though the file is there"})
    return out


def _path_key(path: str) -> str:
    path = path.replace("\\", "/")
    return path.lower() if os.sep == "\\" else path


def _name(path: str) -> str:
    return re.split(r"[\\/]", path)[-1]


def duplicates(rows: Iterable[Row]) -> list[dict[str, Any]]:
    """Groups of clips that are the same file twice (``same file``) or copies of it elsewhere
    (``copy``: same name, length, frame rate and size in bytes)."""
    by_path: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        if r.get("path"):
            by_path[_path_key(r["path"])].append(r)
    groups = [{"kind": "same file", "clips": g} for g in by_path.values() if len(g) > 1]

    alike: dict[tuple, list[Row]] = defaultdict(list)
    for g in by_path.values():
        r = g[0]
        alike[(_name(r["path"]).lower(), r.get("frames"), r.get("fps"))].append(r)
    for g in alike.values():
        if len(g) < 2:
            continue
        # Cameras reuse names (C0001.MP4): only the same number of bytes makes it a copy.
        sizes: dict[int, list[Row]] = defaultdict(list)
        for r in g:
            try:
                sizes[os.stat(r["path"]).st_size].append(r)
            except (OSError, ValueError):
                continue   # a file that cannot be looked at is not called a copy
        groups += [{"kind": "copy", "clips": same} for same in sizes.values() if len(same) > 1]
    return groups


def probe_all(paths: Iterable[str], report: Callable[[int, int], None] | None = None) -> dict[str, MediaInfo | None]:
    todo = list(dict.fromkeys(paths))
    out: dict[str, MediaInfo | None] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for i, (path, info) in enumerate(zip(todo, pool.map(probe_media_cached, todo)), 1):
            out[path] = info
            if report:
                report(i, len(todo))
    return out


def _metadata(row: Row, fields: tuple[str, ...]) -> str | None:
    held = {m["field"]: str(m["value"]).strip() for m in row.get("metadata") or []}
    return next((held[f] for f in fields if held.get(f)), None)


def _day(text: str | None) -> str | None:
    """The calendar day of a recording time. One given in UTC counts in this machine's zone:
    an evening shoot must not fall on the next day."""
    if not text:
        return None
    try:
        when = datetime.fromisoformat(text.strip())
    except ValueError:
        m = re.match(r"(\d{4})[-:/.](\d{1,2})[-:/.](\d{1,2})", text.strip())
        try:
            return date(*map(int, m.groups())).isoformat() if m else None
        except ValueError:
            return None
    if when.year < 1980:   # a camera whose clock was never set (1904, 1970)
        return None
    if text.strip().upper().endswith("Z"):
        when = when.astimezone()
    return when.date().isoformat()


def bin_name(text: str) -> str:
    """One bin's name: "/" would make two of it."""
    return re.sub(r"\s*[/\\]\s*", "-", text).strip() or "-"


def sort_plan(rows: Iterable[Row], by: list[str], under: str | None,
              infos: dict[str, MediaInfo | None]) -> dict[str, Any]:
    """Which bin each clip with a file goes to, by "date" and / or "camera" in that order."""
    moves: dict[str, list[Row]] = defaultdict(list)
    by_file_time, no_file, stay = [], 0, 0
    for r in rows:
        if not r.get("path"):   # timelines, compound clips, titles
            no_file += 1
            continue
        info = infos.get(r["path"])
        parts = [under] if under else []
        for key in by:
            if key == "camera":
                parts.append(bin_name(_metadata(r, CAMERA_FIELDS) or (info and info.camera) or NO_CAMERA))
                continue
            day = _day(info.recorded if info else None) or _day(_metadata(r, DATE_FIELDS))
            if not day:
                try:
                    day = datetime.fromtimestamp(os.stat(r["path"]).st_mtime).date().isoformat()
                    by_file_time.append(r["name"])
                except (OSError, ValueError, OverflowError):
                    day = NO_DATE
            parts.append(day)
        target = "/".join(parts)
        if r["bin"] == target:
            stay += 1
        else:
            moves[target].append(r)
    return {"moves": dict(sorted(moves.items())), "dated_by_file_time": by_file_time,
            "already_there": stay, "without_file": no_file}


def bin_summary(moves: dict[str, list[Row]], names: int = 5) -> list[dict[str, Any]]:
    return [{"bin": b, "clips": len(rs), "from": dict(Counter(r["bin"] or "(root)" for r in rs)),
             "names": [r["name"] for r in rs[:names]]} for b, rs in moves.items()]


def _stem(path: str) -> str:
    return _name(path).rpartition(".")[0].casefold()


def match_proxies(rows: Iterable[Row], folder: Path,
                  probe: Callable[[Iterable[str]], dict[str, MediaInfo | None]] = probe_all) -> dict[str, Any]:
    """Pairs clips with the files of `folder` (searched all the way down) that carry their name,
    with or without "_proxy" at the end. Unclear pairs are named, never guessed."""
    files: dict[str, list[str]] = defaultdict(list)
    for root, dirs, names in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for n in sorted(names):
            if not n.startswith(".") and Path(n).suffix.lower() in _PROXY_FILES:
                stem = _stem(n)
                for key in {stem, _PROXY_SUFFIX.sub("", stem)}:
                    files[key].append(os.path.join(root, n))
    rows = [r for r in rows if r.get("path")]
    sources: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        sources[_stem(r["path"])].add(_path_key(r["path"]))
    originals = {p for group in sources.values() for p in group}

    pairs, unclear, unmatched = [], [], []
    for r in rows:
        stem = _stem(r["path"])
        found = [f for f in files.get(stem, []) if _path_key(f) not in originals]
        if not found:
            unmatched.append(r["name"])
        elif len(found) > 1 or len(sources[stem]) > 1:
            unclear.append({"id": r["id"], "name": r["name"], "files": found[:5],
                            "why": "several files fit" if len(found) > 1 else "several clips have this name"})
        else:
            pairs.append((r, found[0]))

    can_look = shutil.which("ffprobe") is not None
    infos, links = probe([f for _, f in pairs]) if can_look else {}, []
    for r, f in pairs:
        info = infos.get(f)
        if info is None and can_look:
            unclear.append({"id": r["id"], "name": r["name"], "files": [f], "why": "not a readable media file"})
            continue
        want = r["frames"] / r["fps"] if r.get("frames") and r.get("fps") else None
        if info and want and abs(info.duration_seconds - want) > max(0.2, 2 / r["fps"]):
            unclear.append({"id": r["id"], "name": r["name"], "files": [f], "why": (
                f"the file is {info.duration_seconds:.2f} s long, the clip {want:.2f} s")})
        else:
            links.append({"id": r["id"], "name": r["name"], "path": f})
    return {"links": links, "unclear": unclear, "unmatched": unmatched}
