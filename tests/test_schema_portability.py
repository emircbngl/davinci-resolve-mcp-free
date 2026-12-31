"""Advertised MCP tool schemas must load in every agent client.

Gemini function calling and OpenAI strict mode reject `$ref` / `$defs`, `oneOf`,
`const`, `anyOf` (including `X | None`), free-form `additionalProperties`, and
`format` values other than `enum` and `date-time`. Claude accepts those, so the
suite lists tools the way a client does and checks the schema it would be given.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import ValidationError

from resolve_pilot import mcp_server

# JSON Schema `format` values Gemini's function-calling subset accepts.
_FORMATS = {"enum", "date-time"}
_BANNED = ("$ref", "$defs", "definitions", "oneOf", "anyOf", "allOf", "const")


def _listed() -> dict[str, dict]:
    tools = asyncio.run(mcp_server.mcp.list_tools())
    return {t.name: t.model_dump(by_alias=True)["inputSchema"] for t in tools}


def _problems(node, path="$") -> list[str]:
    """Schema problems. ``properties`` is a map of schemas, not itself a schema."""
    found: list[str] = []
    if isinstance(node, list):
        for i, value in enumerate(node):
            found.extend(_problems(value, f"{path}[{i}]"))
        return found
    if not isinstance(node, dict):
        return found
    for key in _BANNED:
        if key in node:
            found.append(f"{key} at {path}")
    fmt = node.get("format")
    if isinstance(fmt, str) and fmt not in _FORMATS:
        found.append(f"format={fmt!r} at {path}")
    addl = node.get("additionalProperties", False)
    if addl is True or isinstance(addl, dict):
        found.append(f"additionalProperties at {path}")
    props = node.get("properties")
    if isinstance(props, dict):
        if node.get("type") != "object":
            found.append(f"properties without type=object at {path}")
        for name, sub in props.items():
            found.extend(_problems(sub, f"{path}.properties.{name}"))
    if node.get("type") == "object" and not isinstance(props, dict):
        found.append(f"object without properties at {path}")
    for key, value in node.items():
        if key == "properties":
            continue
        found.extend(_problems(value, f"{path}.{key}"))
    return found


def test_every_advertised_schema_is_portable():
    bad = {name: problems for name, schema in _listed().items() if (problems := _problems(schema))}
    assert bad == {}, json.dumps(bad, indent=2)[:4000]


def test_edit_plan_is_one_object_and_bad_ops_still_fail():
    """The discriminated union is advertised as `op` plus optional fields.

    Pydantic still parses each op and rejects one that is not a real operation.
    `audio_bed: null` stays valid: it removes the music bed.
    """
    op = _listed()["edit_plan"]["properties"]["operations"]["items"]
    assert op["type"] == "object"
    assert op["required"] == ["op"]
    assert op["properties"]["op"]["enum"] == [
        "keep", "remove", "move", "trim", "update", "insert", "turn", "set"]
    assert "oneOf" not in json.dumps(op)

    model = mcp_server.mcp._tool_manager.get_tool("edit_plan").fn_metadata.arg_model
    with pytest.raises(ValidationError, match="op|tag|discriminator"):
        model.model_validate({"plan_id": "p", "operations": [{"op": "explode"}]})
    parsed = model.model_validate({
        "plan_id": "p",
        "operations": [{"op": "set", "audio_bed": None}, {"op": "trim", "index": 0, "tail_seconds": 0.5}],
    })
    assert parsed.operations[0].audio_bed is None
    assert parsed.operations[1].op == "trim"


def test_freeform_objects_are_closed_or_json_strings():
    listed = _listed()
    args = listed["run_lua"]["properties"]["args"]
    assert args["type"] == "string" and "JSON" in args["description"]
    snippet = listed["render_lua_snippet"]["properties"]["args"]
    assert snippet["type"] == "string"
    props = listed["set_clip_properties"]["properties"]["properties"]
    assert props["type"] == "object"
    assert "ZoomX" in props["properties"] and "Scaling" in props["properties"]
    assert "additionalProperties" not in props

    # The function still takes a dict. A client that followed the string schema
    # is parsed back into that dict before validation (Claude Desktop sends
    # nested objects as JSON strings; the same path serves a strict client).
    meta = mcp_server.mcp._tool_manager.get_tool("run_lua").fn_metadata
    direct = meta.arg_model.model_validate({"snippet": "set_clip_color", "args": {"clip_color": "Teal"}})
    assert direct.args == {"clip_color": "Teal"}
    raw = {"snippet": "set_clip_color", "args": '{"clip_color": "Teal"}'}
    if hasattr(meta, "pre_parse_json"):
        raw = meta.pre_parse_json(raw)
    parsed = meta.arg_model.model_validate(raw)
    assert parsed.args == {"clip_color": "Teal"}


def test_nullable_unions_collapse_to_the_plain_type():
    preset = _listed()["queue_render"]["properties"]["preset"]
    assert preset["type"] == "string" and preset["default"] == "H.264 Master"
    slope = _listed()["grade_clips"]["properties"]["slope"]
    assert slope["type"] == "array" and slope["items"]["type"] == "number"


# Talking-footage loop, in the order the guides use them. Kept in the test as a
# literal so a quiet edit to CORE_TOOLS cannot shrink the set unnoticed.
_CORE = (
    "resolve_pilot_status",
    "get_workflow_guide",
    "scan_folder",
    "transcribe_audio",
    "scan_speech",
    "grab_frames",
    "plan_from_transcript",
    "edit_plan",
    "render_preview",
    "export_fcpxml",
    "export_srt",
    "import_timeline",
    "add_subtitles",
    "setup_bridge",
    "get_resolve_state",
)


def _names() -> list[str]:
    return [t.name for t in asyncio.run(mcp_server.mcp.list_tools())]


def test_core_toolset_lists_the_talking_footage_loop(monkeypatch):
    monkeypatch.setenv("RESOLVE_PILOT_TOOLSET", "Core")
    assert _names() == list(_CORE)
    assert mcp_server.CORE_TOOLS == _CORE
    assert set(mcp_server.capabilities()["tools"]) == set(_CORE)


def test_full_toolset_is_the_default_and_matches_capabilities(monkeypatch):
    monkeypatch.delenv("RESOLVE_PILOT_TOOLSET", raising=False)
    full = _names()
    assert len(full) > len(_CORE)
    assert set(mcp_server.capabilities()["tools"]) == set(full)
    monkeypatch.setenv("RESOLVE_PILOT_TOOLSET", "full")
    assert _names() == full
    monkeypatch.setenv("RESOLVE_PILOT_TOOLSET", "")
    assert _names() == full


def test_timeline_toolset_is_complete_and_smaller(monkeypatch):
    original_size = len(json.dumps(_listed()))
    monkeypatch.setenv("RESOLVE_PILOT_TOOLSET", "timeline")
    assert _names() == list(mcp_server.TIMELINE_TOOLS)
    assert set(_names()) == set(mcp_server.capabilities()["tools"])
    assert len(json.dumps(_listed())) < original_size // 2
    assert {"append_clips", "timeline_frames", "queue_render", "render_status"} <= set(_names())


def test_unknown_toolset_names_the_variable(monkeypatch):
    monkeypatch.setenv("RESOLVE_PILOT_TOOLSET", "tiny")
    with pytest.raises(ValueError, match="RESOLVE_PILOT_TOOLSET"):
        _names()
    with pytest.raises(ValueError, match="core"):
        mcp_server.capabilities()


def test_unlisted_tools_stay_callable(monkeypatch):
    """core only changes the advertised list. A call by name still finds the tool."""
    monkeypatch.setenv("RESOLVE_PILOT_TOOLSET", "core")
    assert "probe_media" not in _names()
    assert mcp_server.mcp._tool_manager.get_tool("probe_media") is not None
    assert callable(mcp_server.probe_media)


def test_server_instructions_do_not_name_a_client():
    assert "claude" not in mcp_server.INSTRUCTIONS.lower()
    assert "claude" not in json.dumps(mcp_server._PLATFORM_NOTES).lower()
    assert "RESOLVE_PILOT_TOOLSET" in mcp_server.INSTRUCTIONS


def test_tool_details_are_available_on_demand():
    tools = asyncio.run(mcp_server.mcp.list_tools())
    assert len(mcp_server.INSTRUCTIONS) < 600
    assert sum(len(t.description or "") for t in tools) < 12_500   # 92 tools
    for tool in tools:
        doc = mcp_server.get_workflow_guide(name=tool.name)["guide"]
        assert doc and tool.description == " ".join(doc.partition("\n\n")[0].splitlines())
    short = next(t.description for t in tools if t.name == "setup_bridge")
    assert len(mcp_server.get_workflow_guide("setup_bridge")["guide"]) > len(short)


def test_short_descriptions_keep_the_warnings_that_prevent_damage():
    """A client that never opens the guide still has to see these."""
    short = {t.name: t.description for t in asyncio.run(mcp_server.mcp.list_tools())}
    for name, *phrases in (
        ("run_lua", "change or delete anything", "confirm destructive steps", "result.ok"),
        ("reset_console", "are lost", "not stopped"),
        ("remove_clips", "confirm with the user", "pass `names`"),
        ("resolve_pilot_status", "nothing has run", "lua_code"),
        ("import_timeline", "plan_check.ok"),
        ("move_clips", "Transitions", "read the timeline again"),
        ("ripple_shift", "captions_left", "transitions_lost"),
        ("group_clips", "checkpoint first", "Indices change"),
        ("clip_takes", "confirm with the user"),
        ("render_versions", "later edits are missing", "before retrying"),
        ("manage_renders", "user's own jobs", "confirm before"),
        ("apply_lut", "Replaces the LUT", "confirm with the user"),
        ("grade_clips", "checkpoint first"),
        ("grade_versions", "cannot be undone", "confirm with the user"),
        ("color_groups", "shared grade", "confirm with the user"),
        ("color_nodes", "timeline_frames"),
        ("edit_markers", "cannot be undone", "confirm with the user"),
        ("send_keystroke", "confirm delete or overwrite"),
        ("menu_pick", "delete or overwrite"),
        ("set_clip_properties", "mismatched"),
        ("set_fusion_inputs", "mismatched"),
        ("insert_fusion_template", "check_before_retry"),
        ("duplicate_title", "shared", "check_before_retry"),
        ("add_subtitles", "plan_id"),
        ("queue_render", "before retrying"),
        ("manage_projects", "confirm the switch"),
    ):
        for phrase in phrases:
            assert phrase in short[name], (name, phrase)


def test_schema_compaction_failures_are_logged(capsys, monkeypatch):
    def boom(name):
        raise RuntimeError("manager broke")

    monkeypatch.setattr(mcp_server.mcp._tool_manager, "get_tool", boom)
    mcp_server._compact_registered("grab_frames")
    err = capsys.readouterr().err
    assert "grab_frames" in err and "manager broke" in err
