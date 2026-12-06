"""Rewrite a tool's JSON Schema so every MCP client can send it.

Pydantic's schemas are what the server validates. What a client sees is a
second copy with the constructs Gemini function calling and OpenAI strict
mode reject or mangle taken out:

- ``$ref`` / ``$defs`` are inlined
- ``anyOf`` / ``oneOf`` / ``allOf`` collapse to one schema. ``X | None`` becomes
  ``X`` (a null default is omitted; leaving the field out is how it is
  omitted, and the server still accepts null). A real union becomes the
  widest single type
- a discriminated union (``edit_plan`` operations) becomes one object with an
  ``op`` enum and the fields of every variant, only ``op`` required
- ``const`` becomes a one-value ``enum``
- a free-form object (``additionalProperties`` without declared properties)
  becomes a string described as a JSON object. The tool's own annotation is
  still a dict; the MCP SDK parses a JSON string into that dict
- ``format`` other than ``enum`` and ``date-time`` is dropped into the
  description
- every object has ``type: object`` and ``properties``

Generated ``title`` strings are dropped. A property that is named ``title``
is kept.
"""
from __future__ import annotations

from typing import Any

_JSON_OBJECT = 'Pass a JSON object as a string, for example {"key": "value"}.'
_FORMATS = {"enum", "date-time"}
_NUMERIC = {"integer", "number"}


def portable_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Return a client-safe copy of ``schema``."""
    if not isinstance(schema, dict):
        return schema
    defs = schema.get("$defs") or schema.get("definitions") or {}
    return _walk(_inline(schema, defs, ()), None)


def _inline(node: Any, defs: dict[str, Any], stack: tuple[str, ...]) -> Any:
    if isinstance(node, list):
        return [_inline(item, defs, stack) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        ref = str(node["$ref"])
        name = ref.rsplit("/", 1)[-1]
        target = defs.get(name)
        if not isinstance(target, dict):
            raise ValueError(f"Unresolved $ref {ref}")
        if name in stack:
            return {"type": "object", "properties": {}, "description": f"{name} (recursive)."}
        inlined = _inline(target, defs, stack + (name,))
        extra = {
            key: _inline(value, defs, stack)
            for key, value in node.items()
            if key != "$ref"
        }
        if not isinstance(inlined, dict):
            return inlined
        description = _join(inlined.get("description"), extra.get("description"))
        merged = {**inlined, **extra}
        if description:
            merged["description"] = description
        return merged
    out = {}
    for key, value in node.items():
        if key in ("$defs", "definitions", "$schema"):
            continue
        out[key] = _inline(value, defs, stack)
    return out


def _walk(node: Any, parent: str | None) -> Any:
    if isinstance(node, list):
        return [_walk(item, None) for item in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key == "title" and isinstance(value, str) and parent != "properties":
            continue
        if key == "properties" and isinstance(value, dict):
            out[key] = {name: _walk(sub, name) for name, sub in value.items()}
        else:
            out[key] = _walk(value, key)
    out = _collapse(out)
    out = _apply_const(out)
    out = _apply_type_list(out)
    out = _apply_format(out)
    return _apply_object(out)


def _collapse(node: dict[str, Any]) -> dict[str, Any]:
    if "allOf" in node:
        branches = [b for b in node.pop("allOf") if isinstance(b, dict)]
        merged: dict[str, Any] = {}
        for branch in branches:
            merged = _overlay(merged, branch)
        node = _overlay(merged, node)
    if "oneOf" not in node and "anyOf" not in node:
        return node
    key = "oneOf" if "oneOf" in node else "anyOf"
    options = [o for o in node.pop(key) if isinstance(o, dict)]
    node.pop("oneOf", None)
    node.pop("anyOf", None)
    # The mapping points at the variants we just merged. Leaving it would
    # advertise a discriminator the flattened object no longer has.
    node.pop("discriminator", None)
    return _collapse_union(options, node)


def _collapse_union(options: list[dict[str, Any]], rest: dict[str, Any]) -> dict[str, Any]:
    non_null = [o for o in options if o.get("type") != "null"]
    nullable = len(non_null) != len(options)
    if not non_null:
        body: dict[str, Any] = {"type": "string"}
    elif len(non_null) == 1:
        body = dict(non_null[0])
    else:
        body = _widen(non_null)
    extra = dict(rest)
    if nullable and extra.get("default", 0) is None:
        extra.pop("default", None)
    description = _join(body.get("description"), extra.pop("description", None))
    merged = {**body, **extra}
    if description:
        merged["description"] = description
    return merged


def _widen(options: list[dict[str, Any]]) -> dict[str, Any]:
    disc = _discriminator(options)
    if disc:
        return _merge_discriminated(options, disc)
    if all(_is_object(o) for o in options):
        return _merge_objects(options)
    types = {o.get("type") for o in options}
    if types <= _NUMERIC:
        return _merge_numeric(options)
    if all(isinstance(o.get("enum"), list) for o in options) and types <= _NUMERIC | {"string"}:
        values: list[Any] = []
        for option in options:
            for value in option["enum"]:
                if value not in values:
                    values.append(value)
        if types == {"integer"}:
            kind = "integer"
        elif types <= _NUMERIC:
            kind = "number"
        else:
            kind = "string"
        return {"type": kind, "enum": values, "description": _join(*(o.get("description") for o in options))}
    arrays = [o for o in options if o.get("type") == "array"]
    scalars = [o for o in options if o.get("type") in _NUMERIC | {"string", "boolean"}]
    if len(arrays) == 1 and len(arrays) + len(scalars) == len(options) and all(
        _array_covers(arrays[0], scalar) for scalar in scalars
    ):
        out = dict(arrays[0])
        note = "A single " + " or ".join(sorted({s["type"] for s in scalars})) + " is also accepted."
        description = out.get("description") or ""
        if note not in description:
            out["description"] = (description + " " + note).strip()
        return out
    return {
        "type": "string",
        "description": _join(
            *(o.get("description") for o in options),
            "JSON value. The server checks the shape and reports an error if it does not fit.",
        ),
    }


def _discriminator(options: list[dict[str, Any]]) -> str | None:
    if len(options) < 2:
        return None
    names: list[str] = []
    for option in options:
        if not _is_object(option):
            return None
        singles = [
            name for name, schema in (option.get("properties") or {}).items()
            if isinstance(schema, dict) and isinstance(schema.get("enum"), list) and len(schema["enum"]) == 1
        ]
        if len(singles) != 1:
            return None
        names.append(singles[0])
    if len(set(names)) == 1:
        return names[0]
    return None


def _merge_discriminated(options: list[dict[str, Any]], disc: str) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    values: list[Any] = []
    for option in options:
        schema = option.get("properties", {}).get(disc, {})
        for value in schema.get("enum") or []:
            if value not in values:
                values.append(value)
        for name, prop in (option.get("properties") or {}).items():
            if name == disc:
                continue
            properties[name] = _merge_prop(properties[name], prop) if name in properties else prop
    properties = {
        disc: {
            "type": "string",
            "enum": values,
            "description": "Which operation. Send only the fields that operation uses.",
        },
        **properties,
    }
    return {
        "type": "object",
        "properties": properties,
        "required": [disc],
        "description": (
            "One operation. Set op and only the fields it uses; "
            "the server rejects a bad combination."
        ),
    }


def _merge_objects(options: list[dict[str, Any]]) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    required_sets = []
    for option in options:
        required_sets.append(set(option.get("required") or []))
        for name, prop in (option.get("properties") or {}).items():
            properties[name] = _merge_prop(properties[name], prop) if name in properties else prop
    shared = set.intersection(*required_sets) if required_sets else set()
    out: dict[str, Any] = {"type": "object", "properties": properties}
    required = [name for name in properties if name in shared]
    if required:
        out["required"] = required
    description = _join(*(o.get("description") for o in options))
    if description:
        out["description"] = description
    return out


def _merge_numeric(options: list[dict[str, Any]]) -> dict[str, Any]:
    types = {o.get("type") for o in options}
    out: dict[str, Any] = {"type": "number" if "number" in types else "integer"}
    for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
        vals = [o[key] for o in options if key in o]
        if len(vals) == len(options) and all(v == vals[0] for v in vals):
            out[key] = vals[0]
    description = _join(*(o.get("description") for o in options))
    if description:
        out["description"] = description
    return out


def _merge_prop(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    if left == right:
        return dict(left)
    if not isinstance(left, dict) or not isinstance(right, dict):
        return left
    left_body = {k: v for k, v in left.items() if k != "description"}
    right_body = {k: v for k, v in right.items() if k != "description"}
    if left_body == right_body:
        out = dict(left)
        description = _join(left.get("description"), right.get("description"))
        if description:
            out["description"] = description
        return out
    if isinstance(left.get("enum"), list) and isinstance(right.get("enum"), list) and left.get("type") == right.get("type"):
        values = list(left["enum"])
        for value in right["enum"]:
            if value not in values:
                values.append(value)
        out = dict(left)
        out["enum"] = values
        description = _join(left.get("description"), right.get("description"))
        if description:
            out["description"] = description
        return out
    return _widen([left, right])


def _overlay(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in extra.items():
        if key == "description":
            description = _join(out.get("description"), value)
            if description:
                out["description"] = description
        elif key == "properties" and isinstance(out.get("properties"), dict) and isinstance(value, dict):
            props = dict(out["properties"])
            for name, schema in value.items():
                props[name] = _merge_prop(props[name], schema) if name in props else schema
            out["properties"] = props
        elif key == "required" and isinstance(out.get("required"), list) and isinstance(value, list):
            out["required"] = list(dict.fromkeys([*out["required"], *value]))
        else:
            out[key] = value
    return out


def _apply_const(node: dict[str, Any]) -> dict[str, Any]:
    if "const" not in node:
        return node
    value = node.pop("const")
    enum = list(node.get("enum") or [])
    if value not in enum:
        enum.insert(0, value)
    node["enum"] = enum
    node.setdefault("type", _json_type(value))
    return node


def _apply_type_list(node: dict[str, Any]) -> dict[str, Any]:
    kind = node.get("type")
    if not isinstance(kind, list):
        return node
    rest = [t for t in kind if t != "null"]
    if "null" in kind and node.get("default", 0) is None:
        node.pop("default", None)
    if not rest:
        node["type"] = "string"
    elif len(rest) == 1:
        node["type"] = rest[0]
    else:
        rank = ["boolean", "integer", "number", "string", "array", "object"]
        node["type"] = max(rest, key=lambda t: rank.index(t) if t in rank else -1)
    return node


def _apply_format(node: dict[str, Any]) -> dict[str, Any]:
    fmt = node.get("format")
    if isinstance(fmt, str) and fmt not in _FORMATS:
        node.pop("format")
        description = node.get("description") or ""
        note = f"Format: {fmt}."
        if note not in description:
            node["description"] = (description + " " + note).strip()
    return node


def _apply_object(node: dict[str, Any]) -> dict[str, Any]:
    additional = node.get("additionalProperties", None)
    free = additional is True or isinstance(additional, dict)
    has_properties = isinstance(node.get("properties"), dict)
    if not (node.get("type") == "object" or has_properties or free):
        return node
    if free and not has_properties:
        description = node.get("description") or ""
        if "JSON object" not in description:
            description = (description + " " + _JSON_OBJECT).strip()
        return {"type": "string", "description": description}
    out = dict(node)
    out["type"] = "object"
    out["properties"] = dict(out.get("properties") or {})
    out.pop("additionalProperties", None)
    return out


def _is_object(node: dict[str, Any]) -> bool:
    return node.get("type") == "object" or isinstance(node.get("properties"), dict)


def _array_covers(array: dict[str, Any], scalar: dict[str, Any]) -> bool:
    item = array.get("items") if isinstance(array.get("items"), dict) else {}
    item_type = item.get("type")
    scalar_type = scalar.get("type")
    return item_type == scalar_type or (item_type == "number" and scalar_type == "integer")


def _json_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "string"


def _join(*parts: str | None) -> str:
    seen: list[str] = []
    for part in parts:
        text = (part or "").strip()
        if text and text not in seen:
            seen.append(text)
    return " ".join(seen)
