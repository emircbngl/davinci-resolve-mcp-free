"""Workflow guides (the SKILL.md playbooks shipped in ``resolve_pilot/skills``).

They are served over MCP — as the ``get_workflow_guide`` tool and as prompts —
so any client gets them, not only clients that install Claude skills. The known-traps
ledger (``resolve_pilot.traps``) is served as one more guide, ``traps``.
"""
from __future__ import annotations

import re
from pathlib import Path

SKILLS_DIR = Path(__file__).parent / "skills"
TRAPS_GUIDE = {
    "name": "traps",
    "description": "Known Resolve traps (measured or reported) and what resolve-pilot does about "
                   "each. Read before risky edits or run_lua code.",
}
_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.S)


def _parse(path: Path) -> tuple[dict[str, str], str]:
    text = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    m = _FRONTMATTER.match(text)
    if m:
        for line in m.group(1).splitlines():
            key, sep, value = line.partition(":")
            if sep:
                meta[key.strip()] = value.strip()
        text = text[m.end():]
    return meta, text.strip()


def list_workflows() -> list[dict[str, str]]:
    out = []
    for path in sorted(SKILLS_DIR.glob("*/SKILL.md")):
        meta, _ = _parse(path)
        out.append({"name": meta.get("name", path.parent.name), "description": meta.get("description", "")})
    out.append(dict(TRAPS_GUIDE))
    return out


def get_workflow(name: str) -> str:
    key = name.strip().lower()
    if key in ("traps", "known-traps"):
        from resolve_pilot import traps
        return traps.to_markdown()
    for path in SKILLS_DIR.glob("*/SKILL.md"):
        meta, body = _parse(path)
        names = {path.parent.name, meta.get("name", ""), path.parent.name.removeprefix("resolve-")}
        if key in names:
            return body
    available = ", ".join(w["name"] for w in list_workflows())
    raise ValueError(f"Unknown workflow {name!r}. Available: {available}")


def guide_section(text: str, section: str) -> dict:
    """Keep headings inside fenced code or nested inside a section with their parent."""
    parts = []
    fence = None
    lines = text.splitlines()
    for i, line in enumerate(lines):
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            token = stripped[:3]
            if fence is None:
                fence = token
            elif token == fence:
                fence = None
        if not fence and line.startswith("## "):
            parts.append((line[3:].strip(), i))
    if not parts:
        parts = [("Overview", 0)]
    if section == "index":
        return {"sections": [title for title, _ in parts]}
    key = section.strip().casefold()
    found = []
    for (title, start), (_, end) in zip(parts, parts[1:] + [("", len(lines))]):
        # The known-traps ledger prints a stable ID just below the heading.
        label = lines[start + 1] if start + 1 < end else ""
        if key == title.casefold() or label.casefold().startswith(f"`{key}` · "):
            found.append("\n".join(lines[start:end]).strip())
    if len(found) != 1:
        raise ValueError("Unknown or ambiguous section. Use section='index' for headings.")
    return {"guide": found[0]}
