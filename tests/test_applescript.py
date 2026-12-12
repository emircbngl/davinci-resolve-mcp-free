"""Unit tests for the AppleScript helpers — focus on pure logic, not osascript calls."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from resolve_pilot.ui_automation import applescript


def test_mods_to_using_single():
    assert applescript._mods_to_using("command") == "using {command down}"


def test_mods_to_using_multi_order_preserved():
    out = applescript._mods_to_using("shift+command")
    assert out.startswith("using {")
    assert "shift down" in out
    assert "command down" in out


def test_mods_to_using_empty():
    assert applescript._mods_to_using("") == ""


def test_key_codes_table_covers_named_keys():
    # The implementation looks up named keys here — if any go missing the
    # send_keystroke fallback raises, so guard against accidental deletions.
    for k in ("return", "tab", "space", "escape", "left", "right", "up", "down", "f1"):
        assert k in applescript._KEY_CODES


def test_send_keystroke_rejects_unknown_named_key(monkeypatch):
    # Make osascript a no-op so we never hit the system; we only care about the
    # validation branch raising before that.
    monkeypatch.setattr(applescript, "focus_resolve", lambda: True)
    monkeypatch.setattr(applescript, "osascript", lambda *_a, **_k: "")
    with pytest.raises(applescript.UIAutomationError):
        applescript.send_keystroke("octarine")


def test_send_keystroke_single_char_uses_keystroke(monkeypatch):
    captured = {}
    monkeypatch.setattr(applescript, "focus_resolve", lambda: True)
    monkeypatch.setattr(applescript, "osascript", lambda script, **_k: captured.setdefault("s", script))
    applescript.send_keystroke("s", "command")
    assert 'keystroke "s"' in captured["s"]
    assert "command down" in captured["s"]


def test_send_keystroke_named_key_uses_key_code(monkeypatch):
    captured = {}
    monkeypatch.setattr(applescript, "focus_resolve", lambda: True)
    monkeypatch.setattr(applescript, "osascript", lambda script, **_k: captured.setdefault("s", script))
    applescript.send_keystroke("return")
    assert "key code 36" in captured["s"]


def test_menu_pick_normalizes_ascii_ellipsis(monkeypatch):
    captured = {}
    monkeypatch.setattr(applescript, "focus_resolve", lambda: True)
    monkeypatch.setattr(applescript, "osascript", lambda script, **_k: captured.setdefault("s", script))
    applescript.menu_pick(["File", "Import", "Timeline..."])
    assert '"Timeline…"' in captured["s"]
    assert "..." not in captured["s"]


def test_menu_pick_walks_submenus(monkeypatch):
    captured = {}
    monkeypatch.setattr(applescript, "focus_resolve", lambda: True)
    monkeypatch.setattr(applescript, "osascript", lambda script, **_k: captured.setdefault("s", script))
    applescript.menu_pick(["Timeline", "AI Tools", "Create Subtitles from Audio…"])
    assert (
        'click menu item "Create Subtitles from Audio…" of menu 1 of '
        'menu item "AI Tools" of menu 1 of menu bar item "Timeline" of menu bar 1'
    ) in captured["s"]


def test_menu_pick_raises_on_studio_upsell(monkeypatch):
    monkeypatch.setattr(applescript, "focus_resolve", lambda: True)
    monkeypatch.setattr(applescript, "osascript", lambda *_a, **_k: "STUDIO_ONLY")
    with pytest.raises(applescript.StudioOnlyFeature):
        applescript.menu_pick(["Timeline", "Detect Scene Cuts"])


def test_speed_warp_helper_is_not_part_of_the_ui_tools():
    from resolve_pilot import mcp_server
    from resolve_pilot.ui_automation import ai_features
    assert not hasattr(ai_features, "open_speed_warp")
    assert "speed_warp" not in ai_features.LABELS
    assert "speed_warp" not in mcp_server.open_ai_feature.__annotations__["feature"].__args__


def test_trigger_returns_not_ok_on_studio_upsell(monkeypatch):
    from resolve_pilot.ui_automation import ai_features
    monkeypatch.setattr(applescript, "focus_resolve", lambda: True)
    monkeypatch.setattr(applescript, "osascript", lambda *_a, **_k: "STUDIO_ONLY")
    out = ai_features.trigger_scene_cut_detection()
    assert out["ok"] is False
    assert "Studio-only" in out["error"]


def test_mods_to_using_accepts_aliases_and_rejects_unknown_modifiers():
    assert applescript._mods_to_using("opt+ctl") == "using {option down, control down}"
    with pytest.raises(applescript.UIAutomationError, match="octarine"):
        applescript._mods_to_using("command+octarine")


def test_send_keystroke_is_scoped_to_the_resolve_process(monkeypatch):
    captured = {}
    monkeypatch.setattr(applescript, "focus_resolve", lambda: True)
    monkeypatch.setattr(applescript, "osascript", lambda script, **_k: captured.setdefault("s", script))
    applescript.send_keystroke('"', "shift")
    assert 'tell process "Resolve"' in captured["s"]
    assert "set frontmost to true" in captured["s"]
    assert 'keystroke "\\""' in captured["s"]


def test_nothing_is_typed_or_clicked_when_resolve_is_not_frontmost(monkeypatch):
    scripts = []
    monkeypatch.setattr(applescript, "focus_resolve", lambda: False)
    monkeypatch.setattr(applescript, "osascript", lambda script, **_k: scripts.append(script))
    with pytest.raises(applescript.UIAutomationError, match="not sent"):
        applescript.send_keystroke("s", "command")
    with pytest.raises(applescript.UIAutomationError, match="not sent"):
        applescript.menu_pick(["File", "Save Project"])
    assert scripts == []


def test_bad_modifier_is_rejected_before_focusing(monkeypatch):
    monkeypatch.setattr(applescript, "focus_resolve", lambda: pytest.fail("must not focus"))
    with pytest.raises(applescript.UIAutomationError, match="hyper"):
        applescript.send_keystroke("s", "hyper")


def test_frontmost_bundle_id_parses_lsappinfo(monkeypatch):
    class Result:
        def __init__(self, stdout):
            self.stdout, self.returncode = stdout, 0

    responses = [Result("ASN:0x0-0x12345:\n"),
                 Result('"CFBundleIdentifier"="com.blackmagic-design.DaVinciResolve"\n')]
    argv = []

    def run(args, **_kwargs):
        argv.append(args)
        return responses.pop(0)

    monkeypatch.setattr(applescript.subprocess, "run", run)
    assert applescript.frontmost_bundle_id() == applescript.RESOLVE_BUNDLE_ID
    assert argv[1] == ["lsappinfo", "info", "-only", "bundleid", "ASN:0x0-0x12345:"]


def test_frontmost_bundle_id_parses_macos26_bundleid_format(monkeypatch):
    class Result:
        def __init__(self, stdout):
            self.stdout, self.returncode = stdout, 0

    responses = [Result("ASN:0x0-0x192192:\n"),
                 Result('[ NULL ]  ASN:0x0-0x192192: (in front)\n    bundleID="com.blackmagic-design.DaVinciResolve"\n')]
    monkeypatch.setattr(applescript.subprocess, "run", lambda *_a, **_k: responses.pop(0))
    assert applescript.frontmost_bundle_id() == applescript.RESOLVE_BUNDLE_ID


def test_is_resolve_running_falls_back_to_lsappinfo_on_appleevents_denial(monkeypatch):
    class Result:
        def __init__(self, stdout, returncode=0):
            self.stdout, self.stderr, self.returncode = stdout, "", returncode

    def denied(*_a, **_k):
        raise applescript.UIAutomationError("Not authorised to send Apple events to System Events. (-1743)")

    monkeypatch.setattr(applescript, "osascript", denied)
    monkeypatch.setattr(applescript.subprocess, "run", lambda *_a, **_k: Result("    pid = 45340 !cgsConnection\n"))
    assert applescript.is_resolve_running() is True
    monkeypatch.setattr(applescript.subprocess, "run", lambda *_a, **_k: Result(""))
    assert applescript.is_resolve_running() is False


def test_is_resolve_running_uses_lsappinfo_without_osascript_and_falls_back_to_pgrep(monkeypatch):
    class Result:
        def __init__(self, stdout="", returncode=0, stderr=""):
            self.stdout, self.stderr, self.returncode = stdout, stderr, returncode

    monkeypatch.setattr(
        applescript, "osascript",
        lambda *_a, **_k: pytest.fail("is_resolve_running must not shell out to osascript"),
    )
    calls = []

    def run_lsappinfo(argv, **_kw):
        calls.append(argv[0])
        return Result('"pid"=15267\n', 0)

    monkeypatch.setattr(applescript.subprocess, "run", run_lsappinfo)
    assert applescript.is_resolve_running() is True
    assert applescript.resolve_pid() == 15267
    assert calls == ["lsappinfo", "lsappinfo"]

    # When lsappinfo is unavailable, pgrep -x Resolve is used as fallback.
    def run_pgrep_fallback(argv, **_kw):
        if argv[0] == "lsappinfo":
            raise FileNotFoundError("lsappinfo")
        assert argv == ["pgrep", "-x", "Resolve"]
        return Result("15267\n", 0)

    monkeypatch.setattr(applescript.subprocess, "run", run_pgrep_fallback)
    assert applescript.is_resolve_running() is True

    def run_pgrep_not_running(argv, **_kw):
        if argv[0] == "lsappinfo":
            raise FileNotFoundError("lsappinfo")
        return Result("", 1)

    monkeypatch.setattr(applescript.subprocess, "run", run_pgrep_not_running)
    assert applescript.is_resolve_running() is False

    # When both lsappinfo and pgrep fail, raise UIAutomationError instead of reporting False.
    def run_both_broken(argv, **_kw):
        raise FileNotFoundError(argv[0])

    monkeypatch.setattr(applescript.subprocess, "run", run_both_broken)
    with pytest.raises(applescript.UIAutomationError, match="Could not check"):
        applescript.is_resolve_running()


def test_frontmost_bundle_id_survives_missing_lsappinfo(monkeypatch):
    def run(*_a, **_k):
        raise FileNotFoundError("lsappinfo")

    monkeypatch.setattr(applescript.subprocess, "run", run)
    assert applescript.frontmost_bundle_id() is None


def test_focus_resolve_gives_up_when_another_app_stays_in_front(monkeypatch):
    monkeypatch.setattr(applescript, "osascript", lambda *_a, **_k: "")
    monkeypatch.setattr(applescript, "frontmost_bundle_id", lambda: "com.example.Other")
    assert applescript.focus_resolve(timeout=0, poll=0) is False


def test_focus_resolve_waits_until_resolve_is_frontmost(monkeypatch):
    fronts = iter(["com.example.Other", applescript.RESOLVE_BUNDLE_ID])
    monkeypatch.setattr(applescript, "osascript", lambda *_a, **_k: "")
    monkeypatch.setattr(applescript, "frontmost_bundle_id", lambda: next(fronts))
    assert applescript.focus_resolve(timeout=5, poll=0) is True


def test_focus_resolve_returns_false_when_activation_is_denied(monkeypatch):
    def denied(*_a, **_k):
        raise applescript.UIAutomationError("not authorized")

    monkeypatch.setattr(applescript, "osascript", denied)
    assert applescript.focus_resolve() is False


def test_menu_pick_escapes_quotes_and_backslashes(monkeypatch):
    captured = {}
    monkeypatch.setattr(applescript, "focus_resolve", lambda: True)
    monkeypatch.setattr(applescript, "osascript", lambda script, **_k: captured.setdefault("s", script))
    applescript.menu_pick(["File", 'Save "As"\\Copy'])
    assert 'menu item "Save \\"As\\"\\\\Copy"' in captured["s"]


@pytest.mark.parametrize("name", ["trigger_scene_cut_detection", "trigger_auto_subtitle"])
def test_dialog_features_say_the_user_still_has_to_finish(monkeypatch, name):
    from resolve_pilot.ui_automation import ai_features
    monkeypatch.setattr(applescript, "focus_resolve", lambda: True)
    monkeypatch.setattr(applescript, "osascript", lambda *_a, **_k: "")
    monkeypatch.setattr(ai_features, "_wait", lambda _ms: None)
    out = getattr(ai_features, name)()
    assert out["ok"] is True and out["completed"] is False and out["next_step"]


# ── Resolve in another language ──────────────────────────────────────────────

# Resolve 20.3.2 Free with its menus in Spanish, as System Events read them.
SPANISH_BAR = ("Apple\nDaVinci Resolve\nArchivo\nEdición\nRecortar\nLínea de tiempo\nClip\n"
               "Marcar\nVer\nReproducir\nFusion\nColor\nFairlight\nÁrea de trabajo\nAyuda")
ENGLISH_BAR = ("Apple\nDaVinci Resolve\nFile\nEdit\nTrim\nTimeline\nClip\nMark\nView\n"
               "Playback\nFusion\nColor\nFairlight\nWorkspace\nHelp")


def _menus_in(monkeypatch, bar: str) -> list[str]:
    scripts: list[str] = []

    def run(script, **_k):
        scripts.append(script)
        return bar if "menu bar item of menu bar 1) as text" in script else ""
    monkeypatch.setattr(applescript, "focus_resolve", lambda: True)
    monkeypatch.setattr(applescript, "osascript", run)
    return scripts


def test_english_menu_titles_are_clicked_in_spanish(monkeypatch):
    scripts = _menus_in(monkeypatch, SPANISH_BAR)
    applescript.menu_pick(["Workspace", "Scripts", "ResolvePilotBridge"])
    assert ('click menu item "ResolvePilotBridge" of menu 1 of menu item "Secuencias de comandos" '
            'of menu 1 of menu bar item "Área de trabajo" of menu bar 1') in scripts[-1]
    assert applescript.localize_menu_path(["Workspace", "Console"]) == ["Área de trabajo", "Consola de comandos"]


def test_menu_titles_stay_as_given_where_resolve_shows_them(monkeypatch):
    _menus_in(monkeypatch, ENGLISH_BAR)
    assert applescript.localize_menu_path(["Workspace", "Console"]) == ["Workspace", "Console"]
    _menus_in(monkeypatch, SPANISH_BAR)
    # already in Resolve's language
    assert applescript.localize_menu_path(["Área de trabajo", "Consola de comandos"]) == [
        "Área de trabajo", "Consola de comandos"]


def test_a_path_with_no_known_title_is_not_looked_up(monkeypatch):
    scripts = _menus_in(monkeypatch, SPANISH_BAR)
    assert applescript.localize_menu_path(["File", "Import", "Timeline…"]) == ["File", "Import", "Timeline…"]
    assert scripts == []


def test_resolve_from_the_app_store_counts_as_resolve_in_front(monkeypatch):
    # Measured on 20.3.2 Free from the Mac App Store: lsappinfo calls it ...DaVinciResolveLite,
    # and every menu click used to stop at "did not become frontmost".
    monkeypatch.setattr(applescript, "osascript", lambda *_a, **_k: "")
    monkeypatch.setattr(applescript, "frontmost_bundle_id", lambda: "com.blackmagic-design.DaVinciResolveLite")
    assert applescript.focus_resolve(timeout=0, poll=0) is True
    assert not applescript.is_resolve("com.blackmagic-design.DaVinciRemotePanel") and not applescript.is_resolve(None)


def test_the_app_store_build_is_found_running(monkeypatch):
    # lsappinfo knows the App Store's Resolve only by its own id (measured on 20.3.2 Free).
    answers = {"com.blackmagic-design.DaVinciResolveLite": "    pid = 1449 !cgsConnection\n"}
    monkeypatch.setattr(applescript.subprocess, "run", lambda argv, **_k: SimpleNamespace(
        stdout=answers.get(argv[-1], ""), stderr="", returncode=0))
    assert applescript.resolve_pid() == 1449
    answers.clear()
    assert applescript.resolve_pid() is None


@pytest.mark.parametrize("pick", [lambda: applescript.menu_pick(["Workspace", "Console"]),
                                  lambda: applescript.send_keystroke("a")])
def test_why_resolve_did_not_come_forward_is_said(monkeypatch, pick):
    # focus_resolve keeps the activation error; a local of the same name used to hide it.
    def refused(*_a, **_k):
        applescript._last_activate_error = "Not authorised to send Apple events to System Events. (-1743)"
        return False
    monkeypatch.setattr(applescript, "focus_resolve", refused)
    with pytest.raises(applescript.UIAutomationError, match="-1743"):
        pick()
