"""The Fusion templates Resolve shows in its Effects Library, read from disk.

Resolve has no API that lists them, and insert_fusion_template needs the exact name. They
are ``.setting`` files (Lua tables as text) in ``Fusion/Templates/Edit/<kind>/``, either
loose or inside a ``.drfx`` bundle, which is a zip. Resolve ships its own in
``Templates.drfx``. Nothing is unpacked to disk, and no template code is run.

A template is one tool (Text+ or MultiText, called "Template") or a group that publishes
the controls of the tools inside it under IDs such as ``Input1``. Which of those hold the
text is written in the file, so it does not have to be guessed from labels.
"""
from __future__ import annotations

import os
import platform
import re
import zipfile
from collections.abc import Iterator
from difflib import get_close_matches
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

from resolve_pilot import resolve_app

KINDS = {"title": "Titles", "generator": "Generators", "transition": "Transitions", "effect": "Effects"}
# Resolve's largest template is 1 MB; its bundle holds 417 of them (21.2.0).
_MAX_SETTING, _MAX_ENTRIES = 8_000_000, 20_000
_BLACKMAGIC = "Blackmagic Design/DaVinci Resolve"

_STRING = r'"((?:[^"\\]|\\.)*)"'
_KEY = rf"(?:\[{_STRING}\]|(\w+))"
_TOP_TOOL = re.compile(rf"Tools = (?:ordered\(\) )?\{{\s*{_KEY} = (\w+) \{{")
_PUBLISHED = re.compile(rf"{_KEY} = InstanceInput \{{")
_INPUT = re.compile(rf"{_KEY} = Input \{{")
# Plain text, or text with per-letter styling: Value = StyledText { ..., Value = "..." }
_TEXT_VALUE = re.compile(rf"\bValue = {_STRING}")
_TOKEN = re.compile(rf"{_STRING}|[{{}}]")


def template_roots() -> list[tuple[Path, str]]:
    """(folder, "resolve" | "user") for every place Resolve reads templates from.

    The macOS ones were seen on 21.2.0 Free; Windows and Linux follow Resolve's documented
    Fusion folders and have not been checked on a machine.
    """
    home, system = Path.home(), platform.system()
    if system == "Darwin":
        roots = [(app / "Contents/Resources/Fusion/Templates", "resolve") for app in resolve_app.MAC_RESOLVE_APPS]
        support = "Library/Application Support"
        store = home / "Library/Containers/com.blackmagic-design.DaVinciResolveLite/Data"
        roots += [(base / support / _BLACKMAGIC / "Fusion/Templates", "user") for base in (Path("/"), home)]
        roots.append((store / support / "Fusion/Templates", "user"))
    elif system == "Windows":
        files = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        data = Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
        appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
        roots = [(files / _BLACKMAGIC / "Fusion/Templates", "resolve"),
                 (data / _BLACKMAGIC / "Fusion/Templates", "user"),
                 (appdata / _BLACKMAGIC / "Support/Fusion/Templates", "user")]
    else:
        roots = [(Path("/opt/resolve/Fusion/Templates"), "resolve"),
                 (home / ".local/share/DaVinciResolve/Fusion/Templates", "user")]
    return [(p, who) for p, who in roots if p.is_dir()]


def _block(text: str, start: int) -> str:
    """The text from `start` (just after an opening brace) to its closing brace; braces
    inside strings do not count."""
    depth = 1
    for m in _TOKEN.finditer(text, start):
        if m[0] == "{":
            depth += 1
        elif m[0] == "}":
            depth -= 1
            if not depth:
                return text[start:m.start()]
    return text[start:]


def _tool(body: str, name: str) -> tuple[str, str] | None:
    """(type, block) of the tool `name`; a published input may carry the same name."""
    m = re.search(rf"(?<![\w.]){re.escape(name)} = (?!InstanceInput\b|InstanceOutput\b|Input\b)(\w+) \{{", body)
    return (m[1], _block(body, m.end())) if m else None


def _unescape(s: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), s, flags=re.S)


def _is_text(input_id: str) -> bool:
    return input_id == "StyledText" or input_id.endswith(".StyledText")


def _text_of(tool: str, input_id: str, body: str) -> dict[str, str]:
    """{"default", "driven_by"} of a text input: what it says, and the modifier it hangs on
    (a Follower animates a title letter by letter and holds the text itself)."""
    for m in _INPUT.finditer(tool):
        if (m[1] or m[2]) != input_id:
            continue
        pin = _block(tool, m.end())
        value = _TEXT_VALUE.search(pin)
        if value:
            return {"default": _unescape(value[1])[:120]}
        source = re.search(rf"\bSourceOp = {_STRING}", pin)
        driver = _tool(body, source[1]) if source else None
        if driver:
            held = _text_of(driver[1], "Text", "") or _text_of(driver[1], "Value", "")
            return {**held, "driven_by": driver[0]}
    return {}


def text_inputs(setting: str) -> dict[str, Any] | None:
    """{"fusion_tool", "tool_type", "text_inputs": [{"input", "of", "default"}]} of one template.

    `of` is the tool inside the group that shows the text ("LargeText"), `default` what it
    says until it is changed: together they tell the two lines of a lower third apart.
    """
    top = _TOP_TOOL.search(setting)
    if not top:
        return None
    name, kind, body = top[1] or top[2], top[3], _block(setting, top.end())
    rows: list[dict[str, Any]] = []
    if kind in ("GroupOperator", "MacroOperator"):
        for m in _PUBLISHED.finditer(body):
            pin = _block(body, m.end())
            source = re.search(rf"\bSource = {_STRING}", pin)
            of = re.search(rf"\bSourceOp = {_STRING}", pin)
            if source and of and _is_text(source[1]):
                inner = _tool(body, of[1])
                rows.append({"input": m[1] or m[2], "of": of[1],
                             **(_text_of(inner[1], source[1], body) if inner else {})})
    else:
        ids = list(dict.fromkeys(m[1] or m[2] for m in _INPUT.finditer(body) if _is_text(m[1] or m[2])))
        if kind == "TextPlus" and "StyledText" not in ids:
            ids.insert(0, "StyledText")   # empty until it is written
        rows = [{"input": i, **_text_of(body, i, setting)} for i in ids]
    return {"fusion_tool": name, "tool_type": kind, "text_inputs": rows}


def _entry(path: PurePosixPath) -> tuple[str, str, str] | None:
    """(kind, name, category) of a path such as Edit/Titles/Subtitles/Simple White.setting."""
    parts = path.parts
    if path.suffix.lower() != ".setting" or path.name.startswith("._") or "Edit" not in parts:
        return None
    rest = parts[parts.index("Edit") + 1:]
    kind = next((k for k, folder in KINDS.items() if rest and rest[0] == folder), None)
    return (kind, path.stem, "/".join(rest[1:-1])) if kind and len(rest) > 1 else None


def _read_bundle(bundle: Path) -> Iterator[tuple[PurePosixPath, str]]:
    try:
        with zipfile.ZipFile(bundle) as z:
            for info in z.infolist()[:_MAX_ENTRIES]:
                path = PurePosixPath(info.filename)
                if _entry(path) and info.file_size <= _MAX_SETTING:
                    yield path, z.read(info).decode("utf-8", "replace")
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError):
        return   # damaged, or encrypted by its maker: Resolve reads those, we cannot


def _row(path: PurePosixPath, text: str, source: str) -> dict[str, Any] | None:
    entry = _entry(path)
    if not entry:
        return None
    kind, name, category = entry
    row: dict[str, Any] = {"name": name, "kind": kind}
    if category:
        row["category"] = category
    return {**row, "source": source, **(text_inputs(text) or {})}


@lru_cache(maxsize=16)
def _bundle_rows(bundle: Path, source: str, _mtime: int, _size: int) -> tuple[dict[str, Any], ...]:
    return tuple(r for r in (_row(p, t, source) for p, t in _read_bundle(bundle)) if r)


def templates(kind: str | None = None) -> list[dict[str, Any]]:
    """Every installed Edit-page template, by kind and name."""
    rows: list[dict[str, Any]] = []
    for root, source in template_roots():
        for file in sorted(root.rglob("*")):
            try:
                suffix = file.suffix.lower()
                if suffix == ".drfx":
                    stat = file.stat()   # its own Edit/... tree counts, wherever the bundle lies
                    rows += _bundle_rows(file, source, stat.st_mtime_ns, stat.st_size)
                elif suffix == ".setting" and file.stat().st_size <= _MAX_SETTING:
                    row = _row(PurePosixPath(file.relative_to(root).as_posix()),
                               file.read_text(encoding="utf-8", errors="replace"), source)
                    if row:
                        rows.append(row)
            except OSError:
                continue
    order = {k: i for i, k in enumerate(KINDS)}
    return sorted((r for r in rows if kind in (None, r["kind"])),
                  key=lambda r: (order[r["kind"]], r["name"].casefold(), r["source"]))


def similar(name: str, kind: str, limit: int = 5) -> list[str]:
    """Installed names close to `name`: the same words in any order first, then spelling."""
    names = list(dict.fromkeys(r["name"] for r in templates(kind)))
    folded = {n.casefold(): n for n in names}
    words = set(name.casefold().split())
    hits = [n for n in names if words and words <= set(n.casefold().split())]
    hits += [folded[m] for m in get_close_matches(name.casefold(), list(folded), n=limit, cutoff=0.6)]
    return list(dict.fromkeys(hits))[:limit]
