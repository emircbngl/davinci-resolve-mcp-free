"""Finding the app macOS checks privacy permissions for."""
from __future__ import annotations

from resolve_pilot.ui_automation import permissions

PY = "/Library/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/Python"


def _tree(monkeypatch, rows):
    table = {pid: (ppid, cmd) for pid, ppid, cmd in rows}
    monkeypatch.setattr(permissions, "_parent_and_command", lambda pid: table.get(pid))


def test_claude_desktop_disclaimer_makes_python_responsible(monkeypatch):
    # Measured: Claude Desktop -> disclaimer -> Python (the MCP server).
    _tree(monkeypatch, [(10, 9, PY), (9, 8, "/Applications/Claude.app/Contents/Helpers/disclaimer"),
                        (8, 1, "/Applications/Claude.app/Contents/MacOS/Claude")])
    assert permissions.responsible_app(10) == PY.split("/Contents/")[0]


def test_without_disclaimer_the_outer_app_is_responsible(monkeypatch):
    _tree(monkeypatch, [(10, 9, PY), (9, 8, "/bin/zsh"),
                        (8, 1, "/Applications/iTerm.app/Contents/MacOS/iTerm2")])
    assert permissions.responsible_app(10) == "/Applications/iTerm.app"


def test_disclaimer_skips_a_wrapper_and_keeps_the_app(monkeypatch):
    # uv or a shell between Python.app and disclaimer is not the responsible app.
    _tree(monkeypatch, [
        (12, 11, PY),
        (11, 10, "/bin/sh"),
        (10, 9, "/Applications/Host.app/Contents/Helpers/disclaimer"),
        (9, 1, "/Applications/Host.app/Contents/MacOS/Host"),
    ])
    assert permissions.responsible_app(12) == PY.split("/Contents/")[0]
    _tree(monkeypatch, [
        (11, 10, "/opt/homebrew/bin/uv"),
        (10, 9, "/Applications/Host.app/Contents/Helpers/disclaimer"),
        (9, 1, "/Applications/Host.app/Contents/MacOS/Host"),
    ])
    assert permissions.responsible_app(11) == "/opt/homebrew/bin/uv"


def test_hint_names_the_app_and_explains_python(monkeypatch):
    monkeypatch.setattr(permissions, "responsible_app", lambda: PY.split("/Contents/")[0])
    hint = permissions.permission_hint("Screen Recording")
    assert "Screen Recording" in hint and "Python.app" in hint and "interpreter" in hint
    assert "claude" not in hint.lower()


def test_permission_trap_does_not_tell_the_user_to_allow_a_client():
    from resolve_pilot import traps
    trap = next(t for t in traps.TRAPS if t.id == "claude-desktop-python-app-permissions")
    text = " ".join((trap.title, trap.symptom, trap.cause, trap.handling)).lower()
    assert "claude" not in text
    assert "python" in text


def test_unknown_tree_gives_generic_hint(monkeypatch):
    monkeypatch.setattr(permissions, "responsible_app", lambda: None)
    assert "enable the app that runs this MCP server" in permissions.permission_hint("Accessibility")
