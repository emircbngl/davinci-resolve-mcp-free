"""Server-level behavior that does not need a client round trip."""
from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from resolve_pilot import mcp_server
from resolve_pilot.transcribe import store as transcripts


def _annotations() -> dict[str, dict]:
    tools = asyncio.run(mcp_server.mcp.list_tools())
    return {t.name: t.annotations.model_dump(by_alias=True) for t in tools}


def test_tool_hints_match_what_the_tools_do():
    ann = _annotations()
    for name in ("edit_plan", "create_plan", "plan_from_transcript", "plan_from_scenes",
                 "export_fcpxml", "export_srt"):
        assert ann[name]["idempotentHint"] is False, name
        assert ann[name]["readOnlyHint"] is False, name
    for name in ("run_lua", "send_keystroke", "menu_pick", "apply_lut", "remove_clips",
                 "export_fcpxml", "export_srt", "export_timeline",
                 "grade_versions", "color_groups", "save_grade"):
        assert ann[name]["destructiveHint"] is True, name
    for name in ("probe_media", "get_plan", "get_resolve_state", "list_lua_snippets", "scan_speech"):
        assert ann[name]["readOnlyHint"] is True, name


# The exact tool surface. An exact set, not a count: a tool that silently fails to
# register (or a stray one) must fail here, not in an agent session.
EXPECTED_TOOLS = {
    # session
    "resolve_pilot_status", "get_workflow_guide", "setup_bridge", "reset_console",
    # analyze
    "probe_media", "detect_scenes", "detect_beats", "transcribe_audio", "analyze_quality",
    "scan_speech", "scan_folder",
    # see
    "grab_frames", "scene_frames", "read_video", "screenshot_resolve", "timeline_frames",
    "thumbnail_candidates",
    # plan
    "plan_from_transcript", "plan_from_scenes", "create_plan", "get_plan", "edit_plan",
    # smart editing
    "find_shorts", "search_transcripts", "translate_captions", "suggest_broll",
    # export
    "export_fcpxml", "export_srt", "render_preview", "export_chapters", "mix_audio", "make_overlay", "animate_clip", "keyframe_fusion",
    # files made with ffmpeg alone
    "sync_audio", "clean_audio", "stabilize_clip", "fill_frame", "match_color", "make_proxies",
    "convert_subtitles", "check_delivery", "make_shorts",
    # resolve
    "duplicate_title",
    "get_resolve_state", "import_timeline", "add_markers", "add_quality_markers", "set_clip_color",
    "apply_lut", "queue_render", "render_status", "add_subtitles", "add_title", "checkpoint", "grade_clips", "make_format_version", "manage_timelines", "manage_projects", "edit_markers", "open_page", "run_lua", "list_lua_snippets", "render_lua_snippet",
    # live timeline building
    "import_media", "append_clips", "remove_clips", "insert_fusion_template",
    "list_fusion_templates", "set_fusion_inputs", "set_transition", "clip_effects", "move_clips",
    "ripple_shift",
    "group_clips", "clip_takes", "mark_in_out", "render_versions", "manage_renders",
    # colour
    "grade_versions", "color_groups", "color_nodes", "save_grade",
    # media pool
    "media_pool", "edit_media_pool",
    # macOS UI
    "send_keystroke", "menu_pick", "open_ai_feature",
    # inspector / tracks
    "set_clip_properties", "set_tracks", "export_timeline", "inspect_fusion",
    "make_word_captions",
}


def test_server_registers_exactly_the_expected_tools():
    names = set(_annotations())
    assert names == EXPECTED_TOOLS, (sorted(EXPECTED_TOOLS - names), sorted(names - EXPECTED_TOOLS))


def test_vision_tools_are_read_only_and_markers_are_not():
    ann = _annotations()
    for name in ("inspect_fusion", "list_fusion_templates", "grab_frames", "scene_frames", "read_video",
                 "screenshot_resolve", "analyze_quality"):
        assert ann[name]["readOnlyHint"] is True, name
    assert ann["add_quality_markers"]["readOnlyHint"] is False


def test_timeline_building_hints():
    ann = _annotations()
    assert ann["import_media"]["idempotentHint"] is True and ann["import_media"]["destructiveHint"] is False
    assert ann["append_clips"]["idempotentHint"] is False and ann["append_clips"]["destructiveHint"] is False
    assert ann["remove_clips"]["destructiveHint"] is True


def test_inverted_segments_are_rejected_but_zero_length_ones_are_dropped(tmp_path):
    with pytest.raises(ValidationError, match="must not be before start"):
        mcp_server.SegmentIn(start=2, end=1, text="x")
    out = mcp_server.export_srt(
        segments=[mcp_server.SegmentIn(start=1.5, end=1.5, text="zero"),
                  mcp_server.SegmentIn(start=2, end=3, text="real")],
        out_path=str(tmp_path / "x.srt"))
    assert out["cue_count"] == 1 and out["dropped_zero_length_cues"] == 1


def test_default_exports_never_overwrite_user_files(tmp_path, monkeypatch):
    src = tmp_path / "interview.mp4"
    src.write_bytes(b"x")
    mine = tmp_path / "interview.en.srt"
    mine.write_text("1\n00:00:00,000 --> 00:00:01,000\nhand-made\n")
    tid = "t-0123456789ab"
    monkeypatch.setattr(transcripts, "require_transcript", lambda _tid: {
        "source_path": str(src), "language": "en",
        "segments": [{"start": 0.0, "end": 1.0, "text": "whisper"}]})
    out = mcp_server.export_srt(transcript_id=tid)
    assert out["path"] == str(tmp_path / "interview.en (2).srt")
    assert "hand-made" in mine.read_text()
    again = mcp_server.export_srt(transcript_id=tid)
    assert again["path"] == str(tmp_path / "interview.en (3).srt")


def test_studio_only_ui_failures_get_a_studio_hint():
    from resolve_pilot.ui_automation.applescript import StudioOnlyFeature, UIAutomationError

    def studio_only():
        raise StudioOnlyFeature("'Timeline > Detect Scene Cuts' is a Studio-only feature")

    def no_permission():
        raise UIAutomationError("osascript failed (exit 1): not allowed assistive access")

    assert "Studio" in mcp_server._ui_call(studio_only)["hint"]
    assert "Accessibility" in mcp_server._ui_call(no_permission)["hint"]
    for code in ("-25211", "-1719"):
        denied = mcp_server._ui_call(lambda code=code: (_ for _ in ()).throw(
            UIAutomationError(f"osascript failed (exit 1): {code}")))
        assert "Accessibility" in denied["hint"]


def test_ui_errors_that_are_not_permissions_have_no_hint():
    from resolve_pilot.ui_automation.applescript import UIAutomationError

    for message in ("Unknown key 'nope'", "menu item not found: Timeline > AI Tools"):
        out = mcp_server._ui_call(lambda message=message: (_ for _ in ()).throw(
            UIAutomationError(message)))
        assert out == {"ok": False, "error": message}


def test_version_compare_for_the_21_1_note():
    from resolve_pilot import mcp_server
    assert mcp_server._version_at_least("21.1.0", 21, 1)
    assert mcp_server._version_at_least("22.0", 21, 1)
    assert not mcp_server._version_at_least("20.3.0", 21, 1)
    assert not mcp_server._version_at_least(None, 21, 1)
    assert mcp_server._version_at_least("21.1.2", 21, 1, 2)
    assert mcp_server._version_at_least("21.2", 21, 1, 2)
    assert not mcp_server._version_at_least("21.1.1", 21, 1, 2)
    assert not mcp_server._version_at_least("21.1", 21, 1, 2)


def test_the_bridge_note_follows_the_reported_21_1_patch_releases(monkeypatch):
    # Issue #4: on 21.1.2 Free the Console has no dofile, io or ffi, so the bridge cannot
    # start; on 21.1.1 Free pasting console_command was reported to work.
    from resolve_pilot import bridge, control, mcp_server
    monkeypatch.setattr(control, "studio_status", lambda refresh=False: (False, "Free edition"))
    assert not bridge.status().running  # the autouse fixture gives an empty bridge folder

    def steps(version, studio=False):
        monkeypatch.setattr(mcp_server, "_resolve_app", lambda: (version, studio))
        return mcp_server.resolve_pilot_status()["next_steps"], mcp_server.setup_bridge("install")

    told, setup = steps("21.1.2")
    assert not any("setup_bridge(action='install')" in s for s in told)
    assert any("cannot start" in s and "20.3" in s for s in told)
    assert setup["bridge_can_start"] is False and "20.3" in setup["resolve_note"]

    told, setup = steps("21.1.1")
    assert any("setup_bridge(action='install')" in s for s in told)
    assert any("console_command" in s and "cannot" not in s for s in told)
    assert setup["bridge_can_start"] is True and "console_command" in setup["resolve_note"]

    for version, studio in (("20.3.3", False), ("21.1.2", True), (None, False)):
        told, setup = steps(version, studio)
        assert any("setup_bridge(action='install')" in s for s in told)
        assert not any("21.1" in s for s in told)
        assert "resolve_note" not in setup and "bridge_can_start" not in setup


def test_where_the_edition_is_unknown_the_bridge_is_not_pushed(monkeypatch):
    # Windows and Linux: 21.2.0 used to be told to install a bridge that starts nothing.
    from resolve_pilot import bridge, control, mcp_server, resolve_app
    monkeypatch.setattr(control, "studio_status", lambda refresh=False: (False, "not reachable"))

    def answers(version):
        found = resolve_app.Installed(version, None)
        monkeypatch.setattr(mcp_server, "_resolve_app", lambda: found)
        monkeypatch.setattr(resolve_app, "installed", lambda: found)
        return (mcp_server.resolve_pilot_status(), mcp_server.setup_bridge("install"),
                mcp_server.setup_bridge("status"), control.perform("return 1", None))

    status, install, bridge_status, action = answers("21.2.0")
    assert not any("For hands-free control" in s for s in status["next_steps"])
    assert any("If it is Free, the bridge cannot start" in s and "If it is Studio" in s
               for s in status["next_steps"])
    assert bridge.START_HINT not in status["bridge"]["detail"] + bridge_status["detail"]
    assert install["bridge_can_start"] is None
    assert install["instructions"].startswith("First ask the user whether this is Free or Studio")
    assert "offer setup_bridge" not in action["note"]

    status, install, bridge_status, action = answers("21.1.1")
    assert install["bridge_can_start"] is True and "console_command" in install["resolve_note"]

    status, install, bridge_status, action = answers("20.3.2")
    assert any("For hands-free control" in s for s in status["next_steps"])
    assert "resolve_note" not in install and bridge.START_HINT in bridge_status["detail"]
    assert "offer setup_bridge" in action["note"]

    status, install, bridge_status, action = answers(None)     # no version: ask for it first
    assert any("version could not be read" in s for s in status["next_steps"])


def test_resolve_from_the_app_store_starts_the_bridge_from_its_console(monkeypatch):
    # Measured on 20.3.2 Free from the Mac App Store: its Workspace > Scripts lists only
    # scripts inside its container, and dofile(...) in its Console starts the bridge.
    from resolve_pilot import bridge, control, mcp_server
    monkeypatch.setattr(control, "studio_status", lambda refresh=False: (False, "Free edition"))
    assert not bridge.status().running
    monkeypatch.setattr(mcp_server, "_resolve_app", lambda: ("20.3.2", False, True))

    status = mcp_server.resolve_pilot_status()
    told = status["next_steps"]
    assert status["resolve_version"] == "20.3.2" and status["resolve_app_store"] is True
    assert not any("click Workspace > Scripts" in s for s in told)
    assert any("Mac App Store" in s and "console_command" in s for s in told)

    setup = mcp_server.setup_bridge("install")
    assert setup["bridge_can_start"] is True
    assert "Mac App Store" in setup["resolve_note"] and setup["console_command"].startswith("dofile(")

    # Blackmagic's download of the same version: the menu as before, no note.
    monkeypatch.setattr(mcp_server, "_resolve_app", lambda: ("20.3.2", False, False))
    status = mcp_server.resolve_pilot_status()
    assert status["resolve_app_store"] is False
    assert any("click Workspace > Scripts" in s for s in status["next_steps"])
    assert "resolve_note" not in mcp_server.setup_bridge("install")


def test_explicit_paths_are_not_overwritten_without_consent(tmp_path):
    mine = tmp_path / "talk.en.srt"
    mine.write_text("hand-made")
    seg = [mcp_server.SegmentIn(start=0, end=1, text="machine")]
    with pytest.raises(ValueError, match="overwrite=true"):
        mcp_server.export_srt(segments=seg, out_path=str(mine))
    assert mine.read_text() == "hand-made"
    mcp_server.export_srt(segments=seg, out_path=str(mine), overwrite=True)
    assert "machine" in mine.read_text()


def test_parallel_default_exports_get_distinct_files(tmp_path):
    import threading
    target = tmp_path / "Scene_Roughcut.fcpxml"
    got = []
    barrier = threading.Barrier(6)

    def worker():
        barrier.wait()
        got.append(mcp_server._reserve(target))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(got)) == 6 and all(p.exists() for p in got)


def test_studio_only_dict_results_get_the_hint_too():
    out = mcp_server._ui_call(lambda: {"ok": False, "error": "'Timeline > Detect Scene Cuts' is a Studio-only feature"})
    assert out["studio_only"] is True and "Studio" in out["hint"]
    assert "hint" not in mcp_server._ui_call(lambda: {"ok": True})


def test_paging_does_not_rerun_a_refresh(monkeypatch):
    seen = []

    def fake(path, **kw):
        seen.append(kw["refresh"])
        return {"status": "done", "cached": True, "transcript_id": "t-0123456789ab", "source_path": path,
                "language": "en", "engine": "mlx", "model": "m",
                "segments": [{"start": i, "end": i + 1, "text": "x"} for i in range(5)]}

    monkeypatch.setattr(transcripts, "get_or_start", fake)
    mcp_server.transcribe_audio("/a.mp4", refresh=True, limit=2)
    mcp_server.transcribe_audio("/a.mp4", refresh=True, offset=2, limit=2)
    assert seen == [True, False]


def test_optional_parameters_are_advertised_as_their_plain_type():
    import asyncio

    listed = {t.name: t.model_dump(by_alias=True)["inputSchema"] for t in asyncio.run(mcp_server.mcp.list_tools())}
    srt = listed["export_srt"]
    assert srt["properties"]["plan_id"] == {
        "type": "string", "description": srt["properties"]["plan_id"]["description"]}
    assert srt["properties"]["transcript_ids"]["type"] == "array"
    assert "plan_id" not in srt.get("required", [])
    assert srt["properties"]["max_lines"]["default"] == 2          # real defaults stay
    # audio_bed=null still removes the bed. The advertised field is a plain object;
    # pydantic, not the advertised schema, decides that null is valid.
    bed = listed["edit_plan"]["properties"]["operations"]["items"]["properties"]["audio_bed"]
    assert bed["type"] == "object" and "anyOf" not in bed
    from resolve_pilot.editorial.ops import SetOp
    assert SetOp.model_validate({"op": "set", "audio_bed": None}).audio_bed is None
    # The function itself still takes None for an omitted parameter.
    assert mcp_server.get_workflow_guide(name=None)["guides"]


def test_run_lua_that_fails_to_run_is_a_tool_error(monkeypatch):
    from resolve_pilot.bridge.client import BridgeResult

    monkeypatch.setattr(mcp_server.control, "choose_channel", lambda *args, **kwargs: "bridge")

    def failed(*args, **kwargs):
        return BridgeResult(ok=False, result=None, error="Lua syntax error near 'end'",
                            output="", elapsed_seconds=0.01)

    monkeypatch.setattr(mcp_server.control, "exec_live", failed)
    with pytest.raises(mcp_server.ToolError, match="Lua syntax error"):
        mcp_server.run_lua(code="return (")

    def ran(*args, **kwargs):
        return BridgeResult(ok=True, result={"ok": False, "error": "no project"},
                            output="", elapsed_seconds=0.01, error=None)

    monkeypatch.setattr(mcp_server.control, "exec_live", ran)
    out = mcp_server.run_lua(code="return {ok = false}")
    assert out["ok"] is True and out["result"]["ok"] is False


def test_explicit_null_on_an_optional_uses_the_default():
    """Clients send null for unused optionals. The advertised type stays plain.

    A field typed ``X | None`` keeps None. A field with a real default treats
    null as omission. A required field still rejects null.
    """
    import json

    listed = {t.name: t.model_dump(by_alias=True)["inputSchema"]
              for t in asyncio.run(mcp_server.mcp.list_tools())}
    replace = listed["add_subtitles"]["properties"]["replace"]
    assert replace["type"] == "boolean"
    assert "null" not in json.dumps(replace)
    assert "anyOf" not in replace

    subs = mcp_server.mcp._tool_manager.get_tool("add_subtitles").fn_metadata
    # mcp 1.x validates through pre_parse_json. mcp 2.x validate_arguments does too.
    cleaned = subs.pre_parse_json({
        "srt_path": "/tmp/a.srt", "replace": None, "max_lines": None, "channel": None,
    })
    assert cleaned["srt_path"] == "/tmp/a.srt"
    assert "replace" not in cleaned and "max_lines" not in cleaned and "channel" not in cleaned
    omitted = subs.validate_arguments({"srt_path": "/tmp/a.srt"})
    explicit = subs.validate_arguments({
        "srt_path": "/tmp/a.srt", "replace": None, "max_lines": None, "channel": None,
    })
    assert omitted["replace"] is False and explicit["replace"] is False
    assert explicit["max_lines"] == 2 and explicit["channel"] == "auto"

    guide = mcp_server.mcp._tool_manager.get_tool("get_workflow_guide").fn_metadata
    assert guide.validate_arguments({})["name"] is None
    assert guide.validate_arguments({"name": None})["name"] is None

    with pytest.raises(ValidationError):
        mcp_server.mcp._tool_manager.get_tool("get_plan").fn_metadata.validate_arguments(
            {"plan_id": None})


def test_advertised_schemas_carry_no_generated_titles():
    import asyncio
    import json as _json

    # model_dump(by_alias=True): 1.x and 2.x name the attributes differently.
    listed = {t.name: t.model_dump(by_alias=True) for t in asyncio.run(mcp_server.mcp.list_tools())}

    def titles(node, parent=None):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "title" and isinstance(v, str) and parent != "properties":
                    yield v
                yield from titles(v, k)
        elif isinstance(node, list):
            for v in node:
                yield from titles(v)

    for name, t in listed.items():
        assert not list(titles(t["inputSchema"])), name
        assert "\n    " not in (t["description"] or ""), name  # docstring indentation removed
    # A parameter that is itself called "title" survives.
    assert "title" in listed["create_plan"]["inputSchema"]["properties"]
    # A guard against bloat (generated titles, long descriptions), not a fixed size: 52 tools
    # came to 48.9k; 0.5.0's YouTube and audio tools raised it to 55k, 0.6.0's animation
    # tools (make_overlay, animate_clip, keyframe_fusion, add_title's animation) to 62k, 0.7.0's
    # template tools (list / insert / inspect / set) and edit tools (set_transition, clip_effects,
    # move_clips, speed and fades) to 68k,
    # the eight ffmpeg file tools (sync_audio to check_delivery) to 72k, and the media pool, colour,
    # render, Shorts and caption tools after them to 90k.
    assert len(_json.dumps([t["inputSchema"] for t in listed.values()])) < 92_000
