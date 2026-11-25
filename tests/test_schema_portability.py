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
