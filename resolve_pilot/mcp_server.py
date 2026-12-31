"""resolve-pilot MCP server.

Exposes the editing toolkit over Model Context Protocol so an MCP agent can
drive a video editing session end-to-end without an API key.

Tool groups:
- session:  resolve_pilot_status, get_workflow_guide, setup_bridge
- analyze:  scan_folder, probe_media, detect_scenes, detect_beats, transcribe_audio, analyze_quality
- see:      grab_frames, scene_frames, read_video, screenshot_resolve (macOS)
- plan:     plan_from_transcript, plan_from_scenes, create_plan, get_plan, edit_plan
- smart:    find_shorts, search_transcripts, translate_captions, suggest_broll
- export:   export_fcpxml, export_srt, render_preview, make_word_captions
- files:    sync_audio, clean_audio, stabilize_clip, fill_frame, match_color, make_proxies,
            convert_subtitles, make_shorts, check_delivery (ffmpeg only, no Resolve)
- resolve:  get_resolve_state, import_timeline, add_markers, add_quality_markers,
            set_clip_color, apply_lut, queue_render, render_status, open_page, run_lua,
            list_lua_snippets, render_lua_snippet
- timeline: import_media, append_clips, remove_clips (live building, no FCPXML)
- pool:     media_pool, edit_media_pool
- inspector / tracks: set_clip_properties, set_tracks, export_timeline
- macOS UI: send_keystroke, menu_pick, open_ai_feature

Resources: resolve://traps, resolve://capabilities, resolve://state and
resolve://guide/{name} (read-only context that costs the agent no tool call).

Run as:
    python -m resolve_pilot.mcp_server
or via the client's MCP config (see README).
"""
# No `from __future__ import annotations`: the MCP SDK builds tool schemas
# from these signatures, so keep the annotations as real objects.
import base64
import difflib
import functools
import hashlib
import inspect
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unicodedata
import uuid
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

try:  # mcp >= 2.0 renamed FastMCP to MCPServer
    from mcp.server.mcpserver import MCPServer as _Server
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server
    from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations

from resolve_pilot import (
    __version__, _jobs, analyzers, bridge, control, fusion_templates, luts, media_pool as pool, resolve_app,
    traps, verified,
)
from resolve_pilot.bridge import console
from resolve_pilot.analyzers import color_match, delivery
from resolve_pilot.analyzers import frames as frame_grab
from resolve_pilot.analyzers import speech as speech_levels
from resolve_pilot.analyzers import sync as sound_sync
from resolve_pilot.analyzers import thumbnails as thumbs
from resolve_pilot._paths import find_mac_tools, state_dir
from resolve_pilot.editorial import ops as plan_ops
from resolve_pilot.editorial import broll, captions, review, shorts, transcript_search, translation, wordcut
from resolve_pilot.editorial import chapters as chapters_lib
from resolve_pilot.editorial import roughcut, store, subtitles
from resolve_pilot.exporters import audio_mix, clip_move, finishing, overlays, shorts_video, word_captions
from resolve_pilot.exporters import fcpxml as fcpxml_export
from resolve_pilot.editorial import timeline_check
from resolve_pilot.exporters import preview as preview_export
from resolve_pilot.exporters import srt as srt_export
from resolve_pilot.lua_snippets import library as lua_lib
from resolve_pilot.schema_portable import portable_schema
from resolve_pilot.transcribe import store as transcripts
from resolve_pilot.transcribe import Segment, available_engines
from resolve_pilot.workflows import get_workflow, list_workflows, guide_section

INSTRUCTIONS = """\
DaVinci Resolve Free / Studio. For live work check resolve_pilot_status once and verify the target.
Manual returns unexecuted Lua. Paths are absolute, times in seconds unless marked frames.
Confirm destructive edits, keep a backup and read back changes. After a timeout check before retrying.
get_workflow_guide accepts task or tool names and sections. See resolve://traps for pitfalls.
RESOLVE_PILOT_TOOLSET can be full, core or timeline.
"""

mcp = _Server("resolve-pilot", instructions=INSTRUCTIONS)


# ────────────────────────────────────────────────────────────────────────────
# Tool registration
# ────────────────────────────────────────────────────────────────────────────

def _hints(read_only: bool, destructive: bool = False, idempotent: bool = False) -> ToolAnnotations:
    # Alias names are accepted by both mcp 1.x (camelCase fields) and 2.x (snake_case).
    return ToolAnnotations.model_validate({
        "readOnlyHint": read_only,
        "destructiveHint": destructive,
        "idempotentHint": idempotent or read_only,
        "openWorldHint": False,
    })


READ = _hints(read_only=True)
WRITE_FILES = _hints(read_only=False)  # creates plans / files; repeating a call repeats its effect
EDIT_RESOLVE = _hints(read_only=False)
DESTRUCTIVE = _hints(read_only=False, destructive=True)


def _explain(e: BaseException) -> str:
    """Turn an exception into a message the agent can act on."""
    if isinstance(e, FileNotFoundError):
        return (f"File not found: {e.filename or e}. Use an absolute path that exists on the "
                "machine running resolve-pilot (~ is expanded).")
    if isinstance(e, subprocess.CalledProcessError):
        err = e.stderr.decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        tail = " | ".join(err.strip().splitlines()[-3:])
        return f"{Path(str(e.cmd[0])).name} failed (exit {e.returncode}): {tail or 'no output'}"
    if isinstance(e, ValidationError):
        return f"Invalid input: {e}"
    return str(e) or type(e).__name__


def _inspector_properties_schema(description: str) -> dict[str, Any]:
    """The closed set of TimelineItem properties, as explicit fields.

    ``dict[str, Any]`` would advertise ``additionalProperties``, which strict
    clients reject. Names are lowercase; the server still accepts the integer
    enum values and any casing.
    """
    properties: dict[str, Any] = {}
    for key, spec in lua_lib.CLIP_PROPERTIES.items():
        kind = spec[0]
        if kind == "bool":
            properties[key] = {"type": "boolean"}
        elif kind == "number":
            entry: dict[str, Any] = {"type": "number"}
            if spec[1] is not None:
                entry["minimum"] = spec[1]
            if spec[2] is not None:
                entry["maximum"] = spec[2]
            properties[key] = entry
        else:
            properties[key] = {"type": "string", "enum": [name.lower() for name in spec[2]]}
    out: dict[str, Any] = {"type": "object", "properties": properties}
    if description:
        out["description"] = description
    return out


def _annotation_allows_none(annotation: Any) -> bool:
    """True when a tool parameter's annotation accepts JSON null."""
    if annotation is Any:
        return True
    origin = get_origin(annotation)
    if origin is Union or origin is types.UnionType:
        return any(_annotation_allows_none(arg) for arg in get_args(annotation))
    if origin is Annotated:
        args = get_args(annotation)
        return bool(args) and _annotation_allows_none(args[0])
    return annotation is type(None)


def _null_as_omitted_keys(model: Any) -> set[str]:
    """Optional fields whose type rejects null, named as the client sends them."""
    fields = getattr(model, "model_fields", None) or {}
    keys: set[str] = set()
    for name, field in fields.items():
        if field.is_required() or _annotation_allows_none(field.annotation):
            continue
        keys.add(name)
        for alias in (getattr(field, "alias", None), getattr(field, "validation_alias", None)):
            if isinstance(alias, str):
                keys.add(alias)
    return keys


def _without_null_optionals(arguments: dict[str, Any], drop: set[str]) -> dict[str, Any]:
    return {
        key: value for key, value in arguments.items()
        if not (key in drop and value is None)
    }


def _accept_explicit_null(meta: Any) -> None:
    """Let an unused optional arrive as null. The published schema stays plain.

    Portable schemas drop ``null`` from ``X | None`` and from fields that only
    have a default, so a strict client never sees a null type. Models still
    send ``null``. A field annotated to take None keeps it. Any other optional
    treats null as "leave the key out" and uses its default. Required fields
    still fail validation.

    mcp 2.x checks arguments in ``validate_arguments``. mcp 1.x checks them in
    ``pre_parse_json`` and has no ``validate_arguments``, so both are covered.
    """
    model = getattr(meta, "arg_model", None)
    if model is None:
        return
    drop = _null_as_omitted_keys(model)
    pre_parse = getattr(meta, "pre_parse_json", None)
    if drop and callable(pre_parse):
        def pre_parse_json(data: dict[str, Any]) -> dict[str, Any]:
            if isinstance(data, dict):
                data = _without_null_optionals(data, drop)
            return pre_parse(data)
        object.__setattr__(meta, "pre_parse_json", pre_parse_json)

    validate = getattr(meta, "validate_arguments", None)
    if callable(validate):
        if not drop:
            return

        def validate_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
            if isinstance(arguments, dict):
                arguments = _without_null_optionals(arguments, drop)
            return validate(arguments)
        object.__setattr__(meta, "validate_arguments", validate_arguments)
        return

    # mcp 1.x has no validate_arguments. The tool call uses pre_parse_json.
    def validate_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
        parsed = meta.pre_parse_json(arguments)
        return model.model_validate(parsed).model_dump_one_level()
    object.__setattr__(meta, "validate_arguments", validate_arguments)


def _compact_registered(name: str) -> None:
    """Publish a portable schema. Validation still uses the pydantic model.

    Both SDKs keep registered tools on a private ``_tool_manager``. A missing
    manager leaves the tool on its original schema; a bug in the rewrite raises
    so a broken schema cannot ship quietly.
    """
    try:
        registered = mcp._tool_manager.get_tool(name)
    except Exception as exc:
        print(f"resolve-pilot: schema compaction failed for {name}: {exc}", file=sys.stderr)
        return
    if registered is None:
        return
    raw = registered.parameters
    description = ""
    if name == "set_clip_properties" and isinstance(raw, dict):
        prop = (raw.get("properties") or {}).get("properties")
        if isinstance(prop, dict):
            description = prop.get("description") or ""
    schema = portable_schema(raw)
    if name == "set_clip_properties" and "properties" in schema.get("properties", {}):
        schema["properties"]["properties"] = _inspector_properties_schema(description)
    registered.parameters = schema
    # Clients may attach server instructions to every tool. Keep the catalogue
    # to the lead paragraph. get_workflow_guide also accepts an exact tool name.
    doc = inspect.cleandoc(registered.description or "")
    registered.description = " ".join(doc.partition("\n\n")[0].splitlines())
    _accept_explicit_null(getattr(registered, "fn_metadata", None))


# Every tool registered through @tool, in order: name -> (function, annotations).
# resolve://capabilities is built from this, so it cannot drift from the server.
_TOOLS: dict[str, tuple[Any, ToolAnnotations]] = {}

# The talking-footage loop (one-prompt edit, rough cut, subtitles). Music-video
# and scene tools, and the secondary live tools, stay on the full list.
CORE_TOOLS: tuple[str, ...] = (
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


TIMELINE_TOOLS = (
    "resolve_pilot_status", "get_workflow_guide", "get_resolve_state",
    "manage_projects", "manage_timelines", "checkpoint", "import_media", "append_clips",
    "set_tracks", "set_clip_properties", "add_markers", "add_subtitles", "timeline_frames",
    "probe_media", "grab_frames", "queue_render", "render_status", "export_timeline",
)
_TOOLSETS = {"core": CORE_TOOLS, "timeline": TIMELINE_TOOLS}


def toolset_name() -> str:
    """Choose the advertised tools at request time."""
    raw = os.environ.get("RESOLVE_PILOT_TOOLSET", "full").strip().lower() or "full"
    if raw == "full" or raw in _TOOLSETS:
        return raw
    raise ValueError(f"RESOLVE_PILOT_TOOLSET={raw!r} is not valid. Use full, core or timeline.")


def _visible_tool_names() -> tuple[str, ...] | None:
    return _TOOLSETS.get(toolset_name())


def _install_toolset_filter() -> None:
    """Filter list_tools by profile. Calls still resolve by name.

    The protocol handler and ``mcp.list_tools`` both go through the manager,
    on mcp 1.x and 2.x. Read the env when the list is requested so a test can
    switch it without re-importing the server.
    """
    manager = mcp._tool_manager
    original = manager.list_tools

    def list_tools(*args, **kwargs):
        def pick(listed):
            allowed = _visible_tool_names()
            if allowed is None:
                return listed
            by_name = {item.name: item for item in listed}
            return [by_name[name] for name in allowed if name in by_name]

        tools = original(*args, **kwargs)
        if inspect.isawaitable(tools):
            async def filtered():
                return pick(await tools)
            return filtered()
        return pick(tools)

    manager.list_tools = list_tools


def tool(annotations: ToolAnnotations, title: str | None = None):
    """Register a tool whose exceptions reach the agent as readable ToolErrors.

    mcp 2.x hides the message of unexpected exceptions from the client, which
    leaves the agent guessing; here every failure carries its explanation.
    """
    def decorator(fn):
        _TOOLS[fn.__name__] = (fn, annotations)

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except ToolError:
                raise
            except Exception as e:
                raise ToolError(_explain(e)) from e

        mcp.tool(title=title, annotations=annotations)(wrapper)
        _compact_registered(fn.__name__)
        return fn
    return decorator


def _r(x: float | None, nd: int = 3) -> float | None:
    return None if x is None else round(float(x), nd)


_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


def _content(header: dict[str, Any], *items: "str | Path") -> CallToolResult:
    """A tool result the model can look at: a JSON header, then text labels and images.

    Images are read into the result right away, so their temp files can be deleted
    when the tool returns. Built from plain content blocks, which mcp 1.x and 2.x
    both pass through unchanged (their Image helpers differ).
    """
    blocks: list[Any] = [TextContent(type="text", text=json.dumps(header, ensure_ascii=False, indent=2))]
    for item in items:
        if isinstance(item, Path):
            mime = _MIME.get(item.suffix.lower())
            if mime is None:
                raise ValueError(f"Unsupported image type: {item.name}")
            data = base64.b64encode(item.read_bytes()).decode("ascii")
            # Alias field names validate on both SDKs (mimeType in 1.x, mime_type in 2.x).
            blocks.append(ImageContent.model_validate({"type": "image", "data": data, "mimeType": mime}))
        else:
            blocks.append(TextContent(type="text", text=str(item)))
    return CallToolResult.model_validate({"content": blocks})


def _platform_supports_ui() -> bool:
    return platform.system() == "Darwin"


# ────────────────────────────────────────────────────────────────────────────
# Session
# ────────────────────────────────────────────────────────────────────────────

_ACCESSIBILITY_ERRORS = ("assistive access", "-25211", "-1719")
_AUTOMATION_ERRORS = ("-1743", "not authorised to send apple events", "not authorized to send apple events")
_last_running_error: str | None = None


def _tcc_permission_message(error: str) -> str | None:
    low = error.lower()
    if any(mark in low for mark in _ACCESSIBILITY_ERRORS):
        from resolve_pilot.ui_automation.permissions import permission_hint
        return "this server may not click in other apps: " + permission_hint("Accessibility")
    if any(mark in low for mark in _AUTOMATION_ERRORS):
        from resolve_pilot.ui_automation.permissions import responsible_app
        return (
            f"macOS denied Apple Events (-1743). Allow '{responsible_app()}' to control "
            "System Events (and DaVinci Resolve) in System Settings > Privacy & Security > Automation."
        )
    return None


def _resolve_running() -> bool | None:
    global _last_running_error
    _last_running_error = None
    try:
        sysname = platform.system()
        if sysname == "Darwin":
            from resolve_pilot.ui_automation import is_resolve_running
            return is_resolve_running()
        if sysname == "Windows":
            proc = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Resolve.exe", "/NH"],
                                  capture_output=True, text=True, timeout=5, check=True)
            return "Resolve.exe" in proc.stdout
        proc = subprocess.run(["pgrep", "-x", "resolve"], capture_output=True, text=True, timeout=5)
        if proc.returncode in (0, 1):
            return proc.returncode == 0
        raise RuntimeError(proc.stderr.strip() or f"pgrep exited with {proc.returncode}")
    except Exception as e:
        _last_running_error = str(e)
        return None


def _has_quartz() -> bool:
    import importlib.util
    try:
        return importlib.util.find_spec("Quartz") is not None
    except (ImportError, ValueError):
        return False


_MAC_RESOLVE_APPS = resolve_app.MAC_RESOLVE_APPS
_resolve_app = resolve_app.installed
_version_at_least = resolve_app.version_at_least


def _app_store_note(resolve_version: str | None) -> str:
    return (
        f"DaVinci Resolve {resolve_version or ''} from the Mac App Store: it runs sandboxed, and its "
        "Workspace > Scripts lists only scripts inside its own container, so the bridge that "
        "setup_bridge installs is not listed there. Have the user open Workspace > Console, pick "
        "the Lua tab, paste setup_bridge's console_command (dofile) and press Enter; the bridge "
        "then runs as usual (measured on 20.3.2 Free from the App Store, whose Lua could read and "
        "write the bridge folder). If the bridge says it cannot write its folder, pass "
        "channel='console' to the tools instead.")


def _bridge_on_this_resolve(resolve_version: str | None, studio: bool | None,
                            app_store: bool = False) -> tuple[bool | None, str | None]:
    """(whether the bridge can start, what to tell the user) for the installed Resolve.
    None instead of a yes or no: only if it is Studio, which could not be told.

    Free 21.1 restricts Console Lua, and each patch release so far took more away. 21.1.x
    is from user reports; 21.2.0 Free was measured by the maintainer (resolve://traps).
    The Mac App Store build does not list the installed bridge in Workspace > Scripts; it is
    started from the Console there (measured on 20.3.2 Free).
    """
    if studio is None:
        return _bridge_on_unknown_edition(resolve_version)
    if studio or not _version_at_least(resolve_version, 21, 1):
        return True, (_app_store_note(resolve_version) if app_store else None)
    if not resolve_app.file_bridge_possible(resolve_version, studio):
        return False, (
            f"Resolve {resolve_version} Free: the bridge cannot start. Workspace > Scripts entries "
            "start nothing, and the Console's Lua cannot reach files: io, ffi, dofile, require and "
            "the bmd file, clipboard and process functions are gone (measured on 21.2.0 Free; "
            "reported on 21.1.2). On macOS the tools reach Resolve through its Console window "
            "instead (channel 'console', measured on 21.2.0 Free): the server types the Lua into "
            "Workspace > Console and reads the answer, with Resolve left in the background. "
            "That needs Accessibility permission. On Windows and Linux: paste a tool's "
            "lua_code into Workspace > Console, or use export_fcpxml with File > Import > "
            "Timeline. Resolve 20.3.x Free still runs the bridge.")
    return True, (
        f"Resolve {resolve_version} Free: Workspace > Scripts entries do nothing from 21.1. Have "
        "the user paste setup_bridge's console_command into Workspace > Console and press Enter "
        "(reported working on 21.1.1).")


def _bridge_on_unknown_edition(resolve_version: str | None) -> tuple[bool | None, str | None]:
    """The same for Windows and Linux, where Free and Studio look alike from outside. What
    21.1 took away was measured and reported on macOS only, and the note says so."""
    if resolve_app.file_bridge_possible(resolve_version, None) is None:
        return None, (
            f"Resolve {resolve_version}, Free or Studio could not be told. If it is Free, the bridge "
            "cannot start: from 21.1.2 Free, Workspace > Scripts entries start nothing and the "
            "Console's Lua cannot reach files (measured on macOS), so do not have the user install "
            "or start it. What works there: paste a tool's lua_code into Workspace > Console, or "
            "use export_fcpxml with File > Import > Timeline. Driving the Console for the user is "
            "macOS only. Resolve 20.3.x Free still runs the bridge. If it is Studio, set "
            "Preferences > System > General > External scripting using to Local; "
            "setup_bridge(action='install') works there too.")
    if _version_at_least(resolve_version, 21, 1):
        return True, (
            f"Resolve {resolve_version}: if it is Free, Workspace > Scripts entries do nothing from "
            "21.1. Have the user paste setup_bridge's console_command into Workspace > Console and "
            "press Enter (reported working on 21.1.1).")
    if resolve_version is None:
        return True, (
            "The installed Resolve's version could not be read. Ask the user for it before setting "
            "up the bridge (DaVinci Resolve > About): on Free 21.1.2 and later the bridge cannot "
            "start, and pasting lua_code into Workspace > Console or importing export_fcpxml's "
            "file is what is left.")
    return True, None


def _bridge_info(br: bridge.BridgeStatus) -> dict[str, Any]:
    """The bridge's status, without "start it" where it cannot start."""
    info = br.to_dict()
    if not br.running:
        can_start, note = _bridge_on_this_resolve(*_resolve_app())
        if not can_start:
            info["detail"] = f"Bridge is not running. {note}"
    return info


@tool(READ, title="Status and capabilities")
def resolve_pilot_status() -> dict[str, Any]:
    """Report what resolve-pilot can do on this machine and how it reaches Resolve. On channel
    "manual" nothing has run: give the user the returned `lua_code` and `instructions`.

    Call once at the start of a session. `channel` is studio / bridge / console / manual (see
    get_workflow_guide('live-control')); `next_steps` says what to set up for missing capabilities.
    """
    studio_ok, studio_detail = control.studio_status(refresh=True)
    br = bridge.status()
    cs = console.status(refresh=True)
    channel = ("studio" if studio_ok else "bridge" if br.running
               else "console" if cs.usable and cs.automatic else "manual")
    engines = available_engines()
    has_ffmpeg = bool(shutil.which("ffmpeg")) and bool(shutil.which("ffprobe"))
    try:
        sdk = version("mcp")
    except PackageNotFoundError:
        sdk = None

    resolve_version, studio_app, *more = _resolve_app()
    app_store = bool(more and more[0])
    next_steps: list[str] = []
    if not has_ffmpeg:
        next_steps.append("Install ffmpeg (macOS: brew install ffmpeg, Windows: winget install ffmpeg, "
                          "Linux: apt install ffmpeg); media analysis and frames need it.")
    if channel == "manual":
        can_start, note = _bridge_on_this_resolve(resolve_version, studio_app, app_store)
        if can_start:
            start_it = ("start it from Workspace > Console as the next step says" if app_store else
                        "ask the user to click Workspace > Scripts > ResolvePilotBridge in Resolve")
            next_steps.append(
                "No live connection to Resolve. For hands-free control (works in Resolve Free): call "
                f"setup_bridge(action='install'), then {start_it}. Until then Resolve actions "
                "return Lua for the user to paste.")
        if note:
            next_steps.append(note)
        if cs.automatic and not cs.usable:
            next_steps.append("The Console channel is not usable yet: " + cs.detail)
    else:
        if channel == "console":
            next_steps.append(
                "Resolve is reached through its Console window, with Resolve left in the "
                "background; it brings Resolve to the front only when the Console cannot be "
                "reached otherwise. Tell the user the Console is in use, and not to type "
                "into it.")
        next_steps.append("Call get_resolve_state to see the open project and timeline.")
    if not engines:
        next_steps.append("Transcription is not installed. Installed with uv: uv tool install --force -p 3.12 "
                          "'davinci-resolve-mcp-free[ui,transcribe]' on Apple Silicon, "
                          "[ui,transcribe-cpu] elsewhere. With pip, install the same extras into "
                          "this environment (in a checkout: pip install -e '.[transcribe]'). "
                          "Then restart the MCP client.")

    running = _resolve_running()
    running_err = _last_running_error if running is None else None
    result: dict[str, Any] = {
        "version": __version__,
        "platform": platform.system(),
        "arch": platform.machine(),
        "python": sys.version.split()[0],
        "mcp_sdk": sdk,
        "ffmpeg": has_ffmpeg,
        "resolve_running": running,
        "resolve_version": resolve_version,
        "resolve_app_store": app_store,
        "channel": channel,
        "studio_api": {"available": studio_ok, "detail": studio_detail},
        "bridge": _bridge_info(br),
        "console": cs.to_dict(),
        "transcription_engines": engines,
        "capabilities": {
            "media_analysis": has_ffmpeg,
            "transcription": bool(engines),
            "fcpxml_srt_export": True,
            "live_resolve_control": channel != "manual",
            "lua_for_manual_paste": True,
            "see_footage": has_ffmpeg,
            "macos_ui_automation": _platform_supports_ui(),
            "resolve_screenshots": _platform_supports_ui() and _has_quartz(),
        },
        "next_steps": next_steps,
    }
    if running_err:
        result["resolve_running_error"] = _tcc_permission_message(running_err) or running_err
    return result


@tool(READ, title="Workflow guides")
def get_workflow_guide(
    name: str | None = None,
    section: str | None = None,
) -> dict[str, Any]:
    """List guides or read a tool or guide. Use section="index", a heading or a trap ID."""
    if not name:
        if section is not None:
            raise ValueError("Specify a guide name when asking for a section")
        return {"guides": list_workflows()}
    doc = inspect.getdoc(_TOOLS[name][0]) if name in _TOOLS else get_workflow(name)
    if section is None:
        return {"name": name, "guide": doc}
    return {"name": name, **guide_section(doc or "", section)}


@tool(WRITE_FILES, title="Set up the live bridge")
def setup_bridge(
    action: Annotated[
        Literal["install", "show_script", "status", "stop", "start"],
        Field(description="install: put the bridge in Resolve's Workspace > Scripts menu. "
                          "show_script: return Lua to paste into the Console. "
                          "status: is a bridge running. stop: ask the running bridge to exit. "
                          "start: start Resolve if it is closed, then the bridge."),
    ] = "install",
    idle_minutes: Annotated[int, Field(ge=1, le=24 * 60,
                                       description="Bridge exits after this long without requests.")] = 60,
    wait_seconds: Annotated[int, Field(ge=0, le=300, description=(
        "start: how long to wait for Resolve and the bridge to come up."))] = 45,
) -> dict[str, Any]:
    """Manage the Lua bridge. Check status before installing or starting it.

    The bridge is a small Lua loop the USER starts inside Resolve once per session; it then
    runs your requests (get_resolve_state, import_timeline, run_lua, ...). Prefer
    action='install' and tell the user: "In Resolve choose Workspace > Scripts >
    ResolvePilotBridge (restart Resolve if it is not listed yet)". Then check with
    action='status'.
    action='start' does it for the user as far as the machine allows: starts Resolve when it
    is closed, clicks the menu entry (macOS, with Accessibility permission) and waits for
    the bridge. `bridge_running` says whether it worked; `left_for_user` is what to pass on
    when a step could not be done. Resolve starts with an untitled project: open the one
    you need with manage_projects.
    Where the bridge cannot run (Resolve Free 21.1.2+), 'start' makes sure Resolve's Console
    answers instead (macOS): `console_ready` says whether it does. No bridge is needed then.
    """
    if action == "status":
        return {**_bridge_info(bridge.status()), "console": console.status(refresh=True).to_dict()}
    if action == "start":
        return _start_bridge(idle_minutes, wait_seconds)
    if action == "stop":
        return {"was_running": bridge.stop()}
    if action == "show_script":
        return {
            "lua_code": bridge.render_script(idle_minutes),
            "instructions": (
                "In DaVinci Resolve: Workspace > Console, choose the Lua tab (21.1 opens straight "
                "at a Lua> prompt), paste the whole script and press Enter. It prints '[bridge] ... ready' and keeps running in "
                "the background. Keep Resolve open."
            ),
        }
    path = bridge.install_script(idle_minutes)
    out: dict[str, Any] = {
        "installed": str(path),
        "console_command": f"dofile({lua_lib.lua_string(str(path))})",
        "instructions": (
            "In DaVinci Resolve choose Workspace > Scripts > ResolvePilotBridge (it may sit under "
            "a 'Utility' submenu; restart Resolve if it is not listed yet). If the menu entry does "
            "nothing (Resolve 21.1+ Free limits scripts run from that menu), open Workspace > "
            "Console, pick the Lua tab (21.1 opens straight at a Lua> prompt), paste "
            "console_command and press Enter. Then call setup_bridge(action='status') to confirm "
            "it is running."
        ),
    }
    can_start, note = _bridge_on_this_resolve(*_resolve_app())
    if note:
        out["bridge_can_start"] = can_start
        out["resolve_note"] = note
    if can_start is False:
        out["instructions"] = note
    elif can_start is None:
        out["instructions"] = (f"First ask the user whether this is Free or Studio. {note} "
                               f"Only if it is Studio: {out['instructions']}")
    others = sorted(p.name for p in path.parent.glob("*.lua")
                    if p != path and "bridge" in p.name.lower() and "pilot" in p.name.lower())
    if others:
        out["other_bridge_scripts"] = others
        out["note"] = (f"{', '.join(others)} in {path.parent} look like older resolve-pilot bridges. "
                       "Tell the user to start ResolvePilotBridge, not those; they can delete them.")
    return out


_RESOLVE_PROGRAMS = {
    "Darwin": [str(app) for app in _MAC_RESOLVE_APPS],
    "Windows": [str(resolve_app.windows_resolve_exe())],
    "Linux": ["/opt/resolve/bin/resolve"],
}
_BRIDGE_MENU = ["Workspace", "Scripts", "ResolvePilotBridge"]
_CLICK_IT = "In DaVinci Resolve choose Workspace > Scripts > ResolvePilotBridge."


def _launch_resolve() -> str | None:
    """Start the installed Resolve and return what was started; None when it is not in
    its usual place."""
    system = platform.system()
    for program in _RESOLVE_PROGRAMS.get(system, []):
        if not Path(program).exists():
            continue
        if system == "Darwin":
            subprocess.run(["open", "-a", program], check=True, capture_output=True, timeout=30)
        elif system == "Windows":
            os.startfile(program)
        else:
            subprocess.Popen([program], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        return program
    return None


def _start_bridge(idle_minutes: int, wait_seconds: float) -> dict[str, Any]:
    """Resolve up, bridge installed, its menu entry clicked, heartbeat seen: as many of
    these as this machine lets us do, and plain words for the rest."""
    if bridge.status().running:
        return {"bridge_running": True, "already_running": True}
    out: dict[str, Any] = {"bridge_running": False, "installed": str(bridge.install_script(idle_minutes))}
    deadline = time.monotonic() + wait_seconds

    def wait_for(done) -> bool:
        while not done():
            if time.monotonic() >= deadline:
                return False
            time.sleep(1.0)
        return True

    running = _resolve_running()
    if running is None:
        raw_err = _last_running_error or "process check returned no answer"
        why = _tcc_permission_message(raw_err) or raw_err
        out["error"] = f"Could not check whether DaVinci Resolve is running: {why}"
        out["left_for_user"] = [
            f"Could not check whether DaVinci Resolve is running ({why}). "
            f"Open DaVinci Resolve if needed, then: {_CLICK_IT}"
        ]
        return out
    if not running:
        try:
            out["resolve_started"] = _launch_resolve()
        except (OSError, subprocess.SubprocessError) as e:
            out["resolve_started"] = None
            out["error"] = f"Resolve could not be started: {e}"
        if not out["resolve_started"]:
            out["left_for_user"] = ["Start DaVinci Resolve (it was not found where it is usually "
                                    "installed), then call setup_bridge(action='start') again."]
            return out
        while True:
            cur = _resolve_running()
            if cur is True:
                break
            if cur is None:
                raw_err = _last_running_error or "process check returned no answer"
                why = _tcc_permission_message(raw_err) or raw_err
                out["error"] = f"Could not check whether DaVinci Resolve is running: {why}"
                out["left_for_user"] = [
                    f"Resolve was started, but checking whether it is up failed ({why}). {_CLICK_IT}"
                ]
                return out
            if time.monotonic() >= deadline:
                out["left_for_user"] = ["Resolve was started but is not up yet. Call "
                                        "setup_bridge(action='start') again in a moment."]
                return out
            time.sleep(1.0)
    installed = _resolve_app()
    can_start, note = _bridge_on_this_resolve(*installed)
    if note:
        out["resolve_note"] = note
    if not can_start:
        out["bridge_can_start"] = can_start
        return _start_console(out, deadline)
    if len(installed) > 2 and installed[2]:   # App Store: the bridge is not in its Scripts menu
        out["left_for_user"] = [
            "In Resolve open Workspace > Console (Área de trabajo > Consola de comandos in Spanish), "
            f"pick the Lua tab, paste dofile({lua_lib.lua_string(out['installed'])}) and press "
            "Enter. Resolve from the Mac App Store does not list the bridge in Workspace > Scripts."]
        return out
    if not _platform_supports_ui():
        out["left_for_user"] = [_CLICK_IT + " (Clicking it for the user is macOS only.)"]
        return out
    from resolve_pilot.ui_automation import menu_pick as click_menu
    from resolve_pilot.ui_automation.applescript import UIAutomationError
    clicked, error, tcc_reason = False, "", None
    while not clicked:   # the menu is there only once Resolve has finished loading
        try:
            click_menu(_BRIDGE_MENU)
            clicked = True
        except UIAutomationError as e:
            error = str(e)
            tcc_reason = _tcc_permission_message(error)
            if tcc_reason is not None or time.monotonic() >= deadline:
                break    # no permission: trying again changes nothing
            time.sleep(2.0)
    out["menu_clicked"] = clicked
    if not clicked:
        why = tcc_reason if tcc_reason is not None else f"the click failed ({error})"
        out["left_for_user"] = [f"{_CLICK_IT} It could not be clicked for you because {why}"]
        return out
    out["bridge_running"] = wait_for(lambda: bridge.status().running)
    if out["bridge_running"]:
        out["next_step"] = "manage_projects() shows the projects; open the one to work in."
    else:
        out["left_for_user"] = [
            "The menu entry was clicked but the bridge did not answer. Open Workspace > Console, "
            f"pick the Lua tab, paste dofile({lua_lib.lua_string(out['installed'])}) and press Enter."]
    return out


def _start_console(out: dict[str, Any], deadline: float) -> dict[str, Any]:
    """Where the bridge cannot run: see that Resolve's Console answers a request."""
    cs = console.status(refresh=True)
    out["console_ready"] = False
    if not cs.usable:
        out["left_for_user"] = [out["resolve_note"], cs.detail]
        return out
    while True:   # the Console is there only once Resolve has finished loading
        try:
            answer = console.exec_lua("return resolve:GetVersionString()", timeout=15.0)
            error = answer.error or "no version came back"
            if answer.ok and answer.result:
                out.update(console_ready=True, channel="console", resolve_answered=answer.result,
                           next_step="manage_projects() shows the projects; open the one to work in.")
                return out
        except console.ConsoleUnavailable as e:
            out["left_for_user"] = [str(e)]
            return out
        except bridge.BridgeError as e:
            error = str(e)
        if time.monotonic() >= deadline:
            break
        time.sleep(2.0)
    out["left_for_user"] = [f"Resolve's Console did not answer: {error}"]
    return out


@tool(EDIT_RESOLVE, title="Reset Resolve's Console")
def reset_console() -> dict[str, Any]:
    """Close Resolve's Console window, open it again and check that Lua answers (macOS).
    For a Console that keeps failing although Resolve is not busy. Its output and a line typed
    but not run are lost, and code that is still running is not stopped.

    Check get_resolve_state first. The project is not touched. Resolve may come to the front for a moment.
    """
    reply = console.reset()
    return {"ok": reply.ok and reply.result == 1, "channel": "console",
            "answered_in_seconds": reply.elapsed_seconds}


# ────────────────────────────────────────────────────────────────────────────
# Media analysis
# ────────────────────────────────────────────────────────────────────────────

@tool(READ, title="Probe media")
def probe_media(path: str) -> dict[str, Any]:
    """Container, codecs, fps, resolution, duration and audio layout of a media file.

    Use this first whenever you need to know what you're working with.
    """
    return analyzers.probe_media(path).to_dict()


JobWait = Annotated[float, Field(ge=0, le=600, description=(
    "If running, poll with the same arguments."))]
# How long tools that run an analysis on the side (plan_from_scenes, add_quality_markers)
# wait for it before answering status='running'; inside 60 s client tool timeouts.
ANALYSIS_WAIT = 45.0


def _analysis_job(
    kind: str,
    path: str,
    params: list[Any],
    compute,
    encode,
    decode,
    wait_seconds: float,
    refresh: bool = False,
) -> dict[str, Any]:
    """Run an ffmpeg analysis through ``_jobs.run`` and cache results on disk per file."""
    p = Path(path).expanduser()
    try:
        resolved = p.resolve()
        st = resolved.stat()
        file_id: list[Any] = [str(resolved), st.st_size, st.st_mtime_ns]
        cacheable = True
    except OSError:
        file_id = [str(p), None, None]
        cacheable = False
    digest = hashlib.sha1(json.dumps([kind, file_id, params], sort_keys=True).encode()).hexdigest()[:14]
    job_key = f"{kind}-{digest}"
    cache_path = state_dir("analysis") / f"{job_key}.json" if cacheable else None
    if cache_path is not None and not refresh and not _jobs.is_running(job_key) and cache_path.is_file():
        try:
            saved = json.loads(cache_path.read_text(encoding="utf-8"))
            return {"status": "done", "result": decode(saved)}
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def work(_report):
        raw = compute()
        if cache_path is not None:
            tmp = cache_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(encode(raw), ensure_ascii=False), encoding="utf-8")
            tmp.replace(cache_path)
        return raw

    return _jobs.run(job_key, work, wait_seconds)


def _scenes_job(path: str, threshold: float, wait_seconds: float, refresh: bool = False) -> dict[str, Any]:
    return _analysis_job(
        "scenes",
        path,
        [round(float(threshold), 4)],
        lambda: analyzers.detect_scenes(path, threshold=threshold),
        lambda cuts: [c.to_dict() for c in cuts],
        lambda rows: [analyzers.SceneCut(pts_seconds=float(r["pts_seconds"]), score=float(r["score"])) for r in rows],
        wait_seconds,
        refresh,
    )


def _beats_job(path: str, min_seconds_between: float, energy_threshold_db: float,
               wait_seconds: float, refresh: bool = False) -> dict[str, Any]:
    return _analysis_job(
        "beats",
        path,
        [round(float(min_seconds_between), 6), round(float(energy_threshold_db), 4)],
        lambda: analyzers.detect_beats(path, min_seconds_between=min_seconds_between,
                                       energy_threshold_db=energy_threshold_db),
        lambda beats: [b.to_dict() for b in beats],
        lambda rows: [analyzers.Beat(pts_seconds=float(r["pts_seconds"]), strength=float(r["strength"])) for r in rows],
        wait_seconds,
        refresh,
    )


def _quality_job(path: str, window_seconds: float, merge_gap_seconds: float,
                 wait_seconds: float, refresh: bool = False) -> dict[str, Any]:
    return _analysis_job(
        "quality",
        path,
        [round(float(window_seconds), 4), round(float(merge_gap_seconds), 4)],
        lambda: analyzers.analyze_quality(path, window_seconds=window_seconds,
                                          merge_gap_seconds=merge_gap_seconds),
        lambda pair: {"spans": [s.to_dict() for s in pair[0]], "meta": pair[1]},
        lambda data: ([analyzers.quality.Span(**s) for s in data["spans"]], data["meta"]),
        wait_seconds,
        refresh,
    )


def _job_running(job: dict[str, Any], doing: str, tool_name: str) -> dict[str, Any]:
    """The answer for a background analysis that has not finished within wait_seconds."""
    return {
        "status": "running",
        "job_id": job["job_id"],
        "elapsed_seconds": job["elapsed_seconds"],
        "next_step": f"Still {doing} in the background. Call {tool_name} again with the same arguments.",
    }


@tool(READ, title="Detect scene cuts")
def detect_scenes(
    path: str,
    threshold: Annotated[float, Field(ge=0, le=100, description=(
        "Lower = more sensitive (8 catches lighting changes); 30+ returns only hard cuts."))] = 10.0,
    limit: Annotated[int, Field(ge=1, description="Return at most this many cuts (the strongest).")] = 500,
    wait_seconds: JobWait = 45.0,
    refresh: bool = False,
) -> dict[str, Any]:
    """Detect scene cuts in a video with ffmpeg's scdet filter.

    Returns cut times in seconds with a 0-100 score. Long files keep running in the
    background: if `status` is "running", call detect_scenes again with the same arguments.
    """
    job = _scenes_job(path, threshold, wait_seconds, refresh=refresh)
    if job["status"] == "running":
        return _job_running(job, "detecting scenes", "detect_scenes")
    cuts = job["result"]
    kept = sorted(sorted(cuts, key=lambda c: -c.score)[:limit], key=lambda c: c.pts_seconds)
    return {
        "count": len(cuts),
        "returned": len(kept),
        "cuts": [{"pts_seconds": _r(c.pts_seconds), "score": _r(c.score, 2)} for c in kept],
    }


@tool(READ, title="Detect beats")
def detect_beats(
    path: str,
    min_seconds_between: Annotated[float, Field(gt=0, description="Smallest gap between beats (0.2 caps at 300 BPM).")] = 0.20,
    energy_threshold_db: Annotated[float, Field(description="Relative to the loudest onset; higher (less negative) keeps fewer, stronger beats.")] = -25.0,
    min_strength: Annotated[float, Field(ge=0, le=1, description="Drop beats weaker than this (0-1).")] = 0.0,
    wait_seconds: JobWait = 45.0,
    refresh: bool = False,
) -> dict[str, Any]:
    """Detect beats / onsets in a song (energy based) for cutting to music.

    `beats` is a list of [seconds, strength 0-1]. `tempo_bpm_estimate` is a rough guide only.
    Long files return `status: "running"`; call detect_beats again with the same arguments.
    """
    job = _beats_job(path, min_seconds_between, energy_threshold_db, wait_seconds, refresh=refresh)
    if job["status"] == "running":
        return _job_running(job, "detecting beats", "detect_beats")
    beats = job["result"]
    kept = [b for b in beats if b.strength >= min_strength]
    return {
        "count": len(kept),
        "tempo_bpm_estimate": analyzers.estimate_tempo(beats),
        "beat_format": "[seconds, strength]",
        "beats": [[_r(b.pts_seconds), _r(b.strength, 2)] for b in kept],
    }


# ────────────────────────────────────────────────────────────────────────────
# Seeing footage: frames returned as images the model can look at
# ────────────────────────────────────────────────────────────────────────────

FrameWidth = Annotated[int, Field(ge=64, le=1920, description="Pixels per frame.")]
Layout = Annotated[Literal["separate", "grid"], Field(description="Grid packs frames in reading order.")]
KeepFiles = Annotated[bool, Field(description="Keep images on disk and return paths.")]


def _persist_frames(paths: list[Path], tool: str) -> list[str]:
    """Copy images out of a temp directory into the server's frames folder."""
    dest = state_dir("frames") / f"{tool}-{uuid.uuid4().hex[:12]}"
    dest.mkdir(parents=True, exist_ok=True)
    kept: list[str] = []
    for path in paths:
        target = dest / path.name
        if target.exists():
            target = dest / f"{path.stem}-{len(kept)}{path.suffix}"
        shutil.copy2(path, target)
        kept.append(str(target))
    return kept


def _remember_frames(header: dict[str, Any], paths: list[Path], tool: str, keep_files: bool) -> None:
    """Record saved paths when the caller asked to keep the images."""
    if not keep_files:
        return
    header["files"] = _persist_frames(paths, tool) if paths else []


def _frames_result(header: dict[str, Any], frames: list, labels: list[str], layout: str,
                   folder: Path, keep_files: bool = False, tool: str = "frames") -> CallToolResult:
    """Header + labelled frames, separately or as one contact sheet."""
    header["returned"] = len(frames)
    if not frames:
        header["ok"] = False
        header["hint"] = "No frame could be extracted; see `dropped` for each timestamp's reason."
        _remember_frames(header, [], tool, keep_files)
        return _content(header)
    if layout == "grid":
        sheet = folder / "contact_sheet.jpg"
        cols, rows = frame_grab.contact_sheet(frames, sheet)
        header["grid"] = {"cols": cols, "rows": rows}
        order = "; ".join(f"cell {i + 1}: {label}" for i, label in enumerate(labels))
        _remember_frames(header, [sheet], tool, keep_files)
        return _content(header, f"Contact sheet {cols}x{rows}, reading order - {order}", sheet)
    paths = [Path(frame.path) for frame in frames]
    _remember_frames(header, paths, tool, keep_files)
    items: list[Any] = []
    for label, path in zip(labels, paths):
        items.extend([label, path])
    return _content(header, *items)


@tool(READ, title="Grab frames")
def grab_frames(
    path: str,
    at_seconds: Annotated[list[float], Field(min_length=1, description="Timestamps in seconds from the start of the file.")],
    layout: Layout = "separate",
    width: FrameWidth = 480,
    max_frames: Annotated[int, Field(ge=1, le=48, description="Extra timestamps are reported in `dropped`.")] = 12,
    keep_files: KeepFiles = False,
) -> CallToolResult:
    """Look at a video: return the frames at the given times as images.

    Use it to check a shot before choosing it, verify a cut point, or read on-screen
    text. Timestamps that cannot be served (past the end, over max_frames) are listed in
    `dropped` with a reason instead of failing the call.
    """
    with tempfile.TemporaryDirectory(prefix="resolve-pilot-frames-") as tmp:
        frames, dropped, folder = frame_grab.extract_frames(path, at_seconds, width, max_frames, tmp)
        header = {"ok": True, "path": str(Path(path).expanduser().resolve()), "layout": layout,
                  "requested": len(at_seconds), "dropped": dropped}
        labels = [f"t={f.pts_seconds:.2f}s" for f in frames]
        return _frames_result(header, frames, labels, layout, folder, keep_files, "grab_frames")


@tool(READ, title="Scene frames")
def scene_frames(
    path: str,
    threshold: Annotated[float, Field(ge=0, le=100, description="As in detect_scenes: lower = more cuts.")] = 10.0,
    layout: Layout = "grid",
    width: FrameWidth = 320,
    max_frames: Annotated[int, Field(ge=1, le=48, description=(
        "At most this many scenes are shown, spread evenly over the video."))] = 16,
    offset_seconds: Annotated[float, Field(ge=0, description=(
        "Sample this long after each cut (capped at the scene's middle), past transitions."))] = 0.4,
    wait_seconds: JobWait = 45.0,
    refresh: bool = False,
    keep_files: KeepFiles = False,
) -> CallToolResult:
    """See what is in a video: detect its scenes and return one representative frame per scene.

    The fastest way to get a visual overview of unfamiliar footage. `scenes` lists every
    scene's start/end; the frames show a sample of them (all when they fit max_frames).
    Long files return `status: "running"`; call scene_frames again with the same arguments.
    """
    info = analyzers.probe_media(path)
    if not info.video_codec:
        raise ValueError(f"{Path(path).name} has no video stream.")
    job = _scenes_job(path, threshold, wait_seconds, refresh=refresh)
    if job["status"] == "running":
        return _content(_job_running(job, "detecting scenes", "scene_frames"))
    cuts = job["result"]
    starts = [0.0] + [c.pts_seconds for c in cuts if 0.0 < c.pts_seconds < info.duration_seconds]
    ends = starts[1:] + [info.duration_seconds]
    points = frame_grab.sample_points(starts, offset_seconds, info.duration_seconds)
    shown = frame_grab.pick_evenly(len(starts), max_frames)
    scenes = [{"scene": i, "start": _r(starts[i]), "end": _r(ends[i])} for i in range(len(starts))]
    with tempfile.TemporaryDirectory(prefix="resolve-pilot-scenes-") as tmp:
        frames, dropped, folder = frame_grab.extract_frames(
            path, [points[i] for i in shown], width, len(shown), tmp)
        for d in dropped:
            d["scene"] = shown[d.pop("index")]
        header = {
            "ok": True, "path": str(Path(path).expanduser().resolve()), "layout": layout,
            "scene_count": len(starts), "threshold": threshold, "scenes": scenes,
            "shown_scenes": [shown[f.index] for f in frames], "dropped": dropped,
        }
        labels = [f"scene {shown[f.index]}: {starts[shown[f.index]]:.2f}-{ends[shown[f.index]]:.2f}s "
                  f"(frame at {f.pts_seconds:.2f}s)" for f in frames]
        return _frames_result(header, frames, labels, layout, folder, keep_files, "scene_frames")


def _thumbs_job(path: str, wait_seconds: float, refresh: bool = False) -> dict[str, Any]:
    return _analysis_job(
        "thumbs", path, [2.0, "8-bit"],   # a new measurement gets a new cache key
        lambda: thumbs.score_frames(path, 2.0),
        lambda rows: [[f.t, f.luma, f.detail] for f in rows],
        lambda rows: [thumbs.FrameScore(float(t), float(y), float(d)) for t, y, d in rows],
        wait_seconds, refresh)


@tool(READ, title="Thumbnail candidates")
def thumbnail_candidates(
    path: str,
    count: Annotated[int, Field(ge=1, le=24, description="How many candidates, best first.")] = 6,
    threshold: Annotated[float, Field(ge=0, le=100, description="As in detect_scenes.")] = 10.0,
    layout: Layout = "grid",
    width: FrameWidth = 480,
    wait_seconds: JobWait = 45.0,
    refresh: bool = False,
    keep_files: KeepFiles = False,
) -> CallToolResult:
    """Frames worth a YouTube thumbnail: the sharpest, best-exposed frame of each scene.

    Sampled twice a second; motion blur, soft focus, transitions and black frames score
    low. `candidates` lists scene, seconds and score (0-1), best first; look at them and
    pick. grab_frames(path, at_seconds=[...], width=1920) gives a chosen one full size.
    Long files return `status: "running"`; call again with the same arguments.
    """
    info = analyzers.probe_media(path)
    if not info.video_codec:
        raise ValueError(f"{Path(path).name} has no video stream.")
    job = _scenes_job(path, threshold, wait_seconds, refresh=refresh)
    if job["status"] == "running":
        return _content(_job_running(job, "detecting scenes", "thumbnail_candidates"))
    cuts = job["result"]
    scored = _thumbs_job(path, wait_seconds, refresh=refresh)
    if scored["status"] == "running":
        return _content(_job_running(scored, "measuring frames", "thumbnail_candidates"))
    starts = [0.0] + [c.pts_seconds for c in cuts if 0.0 < c.pts_seconds < info.duration_seconds]
    ends = starts[1:] + [info.duration_seconds]
    picks = thumbs.rank(scored["result"], starts, ends, count)
    if not picks:
        raise ValueError(f"No frame of {Path(path).name} has visible detail (black or a flat colour?).")
    with tempfile.TemporaryDirectory(prefix="resolve-pilot-thumbs-") as tmp:
        frames, dropped, folder = frame_grab.extract_frames(path, [p["seconds"] for p in picks], width,
                                                            len(picks), tmp)
        header = {"ok": True, "path": str(Path(path).expanduser().resolve()), "layout": layout,
                  "scene_count": len(starts), "candidates": [picks[f.index] for f in frames],
                  "dropped": dropped}
        labels = [f"#{n + 1} scene {picks[f.index]['scene']} at {f.pts_seconds:.2f}s "
                  f"(score {picks[f.index]['score']:.2f})" for n, f in enumerate(frames)]
        return _frames_result(header, frames, labels, layout, folder, keep_files, "thumbnail_candidates")


QualityKind = Literal["silence", "black", "freeze", "loud", "quiet"]


def _filter_quality_spans(spans: list, kinds: list[str] | None, min_seconds: float) -> list:
    wanted = set(kinds or analyzers.quality.KINDS)
    return [s for s in spans if s.kind in wanted and s.end - s.start >= min_seconds]


@tool(READ, title="Analyze quality")
def analyze_quality(
    path: str,
    kinds: Annotated[list[QualityKind] | None, Field(description="Only these kinds; omit for all.")] = None,
    min_seconds: Annotated[float, Field(ge=0, description="Drop spans shorter than this.")] = 0.0,
    window_seconds: Annotated[float, Field(gt=0, le=600, description=(
        "loud/quiet are judged against the median level of this window around each moment."))] = 30.0,
    merge_gap_seconds: Annotated[float, Field(ge=0, le=10, description="Join same-kind spans closer than this.")] = 0.5,
    limit: Annotated[int, Field(ge=1, description="Return at most this many spans (the strongest and longest).")] = 200,
    wait_seconds: JobWait = 45.0,
    refresh: bool = False,
) -> dict[str, Any]:
    """Find questionable or notable stretches: silence, black frames, frozen picture,
    and audio that is unusually loud or quiet for its surroundings.

    Times are seconds in the media file. Use it to skip dead air and black/frozen
    footage when planning a cut, or turn the spans into timeline markers with
    add_quality_markers. Detectors missing from this ffmpeg build are listed in
    `detectors_skipped`. Long files return `status: "running"`; call analyze_quality again
    with the same arguments.
    """
    job = _quality_job(path, window_seconds, merge_gap_seconds, wait_seconds, refresh=refresh)
    if job["status"] == "running":
        return _job_running(job, "analyzing quality", "analyze_quality")
    all_spans, meta = job["result"]
    spans = _filter_quality_spans(all_spans, kinds, min_seconds)
    kept = sorted(spans, key=lambda s: -(s.score * (s.end - s.start)))[:limit]
    kept.sort(key=lambda s: (s.start, s.kind))
    counts: dict[str, int] = {}
    for s in spans:
        counts[s.kind] = counts.get(s.kind, 0) + 1
    return {
        "duration_seconds": _r(meta["duration"]),
        "detectors_ran": meta["detectors_ran"],
        "detectors_skipped": meta["detectors_skipped"],
        "counts": counts,
        "returned": len(kept),
        "spans": [{"start": _r(s.start), "end": _r(s.end), "kind": s.kind, "score": _r(s.score, 2)}
                  for s in kept],
    }


@tool(READ, title="Transcribe audio")
def transcribe_audio(
    path: str,
    language: Annotated[str | None, Field(description="ISO code like 'en' or 'tr'; omit to auto-detect.")] = None,
    model: Annotated[str | None, Field(description="large-v3-turbo (default), large-v3, medium, small, base, tiny.")] = None,
    engine: Literal["auto", "mlx", "faster-whisper"] = "auto",
    word_timestamps: Annotated[bool, Field(description=(
        "Record each word's time (needed for word-level cuts). false is a little faster."))] = True,
    detail: Annotated[Literal["segments", "words"], Field(description=(
        "'words' lists every word with its index, '[12] 31.20-35.90 0:So 1:today (0.8s) 2:we', "
        "where (0.8s) is a measured pause; address a word as '12.1' in drop_words."))] = "segments",
    offset: Annotated[int, Field(ge=0, description="First segment to return (for paging).")] = 0,
    limit: Annotated[int, Field(ge=0, description="Segments to return; 0 = all.")] = 300,
    wait_seconds: Annotated[float, Field(ge=0, le=600, description="How long to wait before returning status='running'.")] = 45.0,
    refresh: bool = False,
) -> dict[str, Any]:
    """Transcribe speech locally with Whisper; results are cached per file/model/language.

    Returns `transcript_id` and numbered segments as "[i] start-end text". Long files keep
    transcribing in the background: if `status` is "running", call again with the same
    arguments a little later. Page through long transcripts with offset/limit (cached
    calls are instant). Pass `transcript_id` + `segment_indices` to plan_from_transcript;
    scan_speech lists pauses, fillers, repeats and retakes worth cutting.
    """
    res = transcripts.get_or_start(path, model=model, language=language,
                                   word_timestamps=word_timestamps, engine=engine,
                                   wait_seconds=wait_seconds,
                                   # Paging reads the cache; only the first page may re-run.
                                   refresh=refresh and offset == 0)
    if res["status"] != "done":
        res["hint"] = ("Still transcribing in the background. Call transcribe_audio again with the "
                       "same arguments to collect the result (refresh will not restart a job that "
                       "is running).")
        return res
    segs = res["segments"]
    has_words = any(s.get("words") for s in segs)
    levels = transcripts.transcript_levels(res)
    if detail == "words":
        shown = wordcut.format_words(transcripts.transcript_segments(res), levels, offset, limit)
    else:
        shown = transcripts.format_segments(segs, offset, limit)
    out = {
        "status": "done",
        "cached": res["cached"],
        "transcript_id": res["transcript_id"],
        "source_path": res["source_path"],
        "language": res["language"],
        "engine": res["engine"],
        "model": res["model"],
        "segment_count": len(segs),
        "word_timings": has_words,
        "pauses_measured": levels is not None,
        "segments": shown,
    }
    if levels is None and res.get("levels_error"):
        out["pauses_error"] = res["levels_error"]
    nxt = offset + len(shown)
    if nxt < len(segs):
        out["next_offset"] = nxt
    return out


def _segment_groups(n: int, k: int) -> list[tuple[int, int]]:
    """Split segments 0..n-1 into at most ``k`` contiguous (first, last) groups."""
    k = max(1, min(k, n))
    return [(i * n // k, (i + 1) * n // k - 1) for i in range(k)]


def _clip_text(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:max(1, limit - 1)].rstrip() + "…"


@tool(READ, title="Read video")
def read_video(
    path: Annotated[str | None, Field(description="Media file; transcribed (cached) if needed.")] = None,
    transcript_id: Annotated[str | None, Field(description="Reuse a transcript from transcribe_audio instead.")] = None,
    language: Annotated[str | None, Field(description="As in transcribe_audio.")] = None,
    model: Annotated[str | None, Field(description="As in transcribe_audio.")] = None,
    engine: Literal["auto", "mlx", "faster-whisper"] = "auto",
    max_frames: Annotated[int, Field(ge=1, le=48, description=(
        "One frame per segment; with more segments than this, neighbours are grouped."))] = 12,
    width: FrameWidth = 320,
    layout: Layout = "separate",
    max_chars_per_label: Annotated[int, Field(ge=40, le=4000)] = 400,
    wait_seconds: Annotated[float, Field(ge=0, le=600, description="As in transcribe_audio.")] = 45.0,
    keep_files: KeepFiles = False,
) -> CallToolResult:
    """Watch and listen at once: what is said, next to what is on screen while it is said.

    Each label carries the transcript segment indices ([first-last], usable as
    plan_from_transcript segment_indices), the time range and the speech; the image is a
    frame from the middle of that range. Transcripts come from the same cache as
    transcribe_audio. A range whose frame cannot be extracted is still listed, with the
    reason, in `missing_frames`.
    """
    if transcript_id:
        data = transcripts.require_transcript(transcript_id)
    elif path:
        data = transcripts.get_or_start(path, model=model, language=language, engine=engine,
                                        wait_seconds=wait_seconds)
        if data["status"] != "done":
            return _content({**data, "hint": (
                "Still transcribing in the background. Call read_video again with the same "
                "arguments in a little while.")})
    else:
        raise ValueError("Pass path (or transcript_id from transcribe_audio).")
    source = data["source_path"]
    segs = data["segments"]
    header: dict[str, Any] = {
        "ok": True, "transcript_id": data["transcript_id"], "source_path": source,
        "language": data.get("language"), "segment_count": len(segs), "layout": layout,
    }
    if not segs:
        header["hint"] = "No speech was found; use scene_frames for a visual overview."
        return _content(header)

    info = analyzers.probe_media_cached(source)
    if info is not None and not info.video_codec:
        header["hint"] = "The source has no video stream, so there are no frames; this is the speech only."
        header["segments"] = [f"[{i}] {float(s['start']):.2f}-{float(s['end']):.2f} {s['text']}"
                              for i, s in enumerate(segs)]
        return _content(header)

    groups = _segment_groups(len(segs), max_frames)
    spans = [(float(segs[a]["start"]), float(segs[b]["end"])) for a, b in groups]
    texts = [_clip_text(" ".join(str(segs[i]["text"]) for i in range(a, b + 1)), max_chars_per_label)
             for a, b in groups]
    labels = [f"[{a}-{b}] {t0:.1f}-{t1:.1f}s | speech: {txt}" if a != b
              else f"[{a}] {t0:.1f}-{t1:.1f}s | speech: {txt}"
              for (a, b), (t0, t1), txt in zip(groups, spans, texts)]
    with tempfile.TemporaryDirectory(prefix="resolve-pilot-read-") as tmp:
        frames, dropped, folder = frame_grab.extract_frames(
            source, [(t0 + t1) / 2 for t0, t1 in spans], width, len(groups), tmp)
        # Pair by request index: a dropped frame must never shift or hide a segment.
        header["missing_frames"] = [
            {"segments": list(groups[d["index"]]), "start": _r(spans[d["index"]][0]),
             "end": _r(spans[d["index"]][1]), "speech": texts[d["index"]], "reason": d["reason"]}
            for d in dropped
        ]
        header["grouped"] = len(groups) < len(segs)
        if layout == "grid" or not frames:
            return _frames_result(header, frames, [labels[f.index] for f in frames], layout, folder,
                                  keep_files, "read_video")
        by_index = {f.index: f for f in frames}
        items: list[Any] = []
        kept_paths: list[Path] = []
        for i, label in enumerate(labels):
            if i in by_index:
                path = Path(by_index[i].path)
                items.extend([label, path])
                kept_paths.append(path)
            else:
                items.append(f"{label} (no frame: {_dropped_reason(dropped, i)})")
        header["returned"] = len(frames)
        _remember_frames(header, kept_paths, "read_video", keep_files)
        return _content(header, *items)


def _dropped_reason(dropped: list[dict[str, Any]], index: int) -> str:
    return next((d["reason"] for d in dropped if d["index"] == index), "unknown")


# ────────────────────────────────────────────────────────────────────────────
# Plans
# ────────────────────────────────────────────────────────────────────────────

class SegmentIn(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    text: str = ""

    @model_validator(mode="after")
    def _ordered(self) -> "SegmentIn":
        if self.end < self.start:
            raise ValueError(f"segment end ({self.end}) must not be before start ({self.start})")
        return self


def _store_and_summarize(plan: roughcut.RoughCutPlan, include_clips: bool | None = None,
                         plan_id: str | None = None) -> dict[str, Any]:
    pid = store.save_plan(plan, plan_id)
    return store.plan_summary(pid, plan, include_clips=include_clips)


@tool(WRITE_FILES, title="Plan from transcript")
def plan_from_transcript(
    transcript_id: Annotated[str | None, Field(description="From transcribe_audio (preferred).")] = None,
    segment_indices: Annotated[list[int] | None, Field(description=(
        "Segments to keep, in cut order. Omit to use every segment in source order."))] = None,
    source_path: Annotated[str | None, Field(description="Defaults to the transcript's file.")] = None,
    segments: Annotated[list[SegmentIn] | None, Field(description="Inline {start, end, text} segments instead of transcript_id.")] = None,
    title: str = "Transcript Roughcut",
    pad_seconds: Annotated[float, Field(ge=0, le=2, description=(
        "Pause kept on each side of a cut (0.2 natural, 0.05 punchy); never reaches into "
        "a neighbouring word."))] = 0.2,
    fps: Annotated[float | None, Field(gt=0, description="Timeline fps; defaults to the source's.")] = None,
    drop_words: Annotated[list[str] | None, Field(description=(
        "Words to cut out of the kept segments: 'segment.word' or 'segment.first-last', "
        "e.g. ['12.0', '14.3-5']. Indices from transcribe_audio(detail='words') or scan_speech."))] = None,
    max_pause_seconds: Annotated[float | None, Field(ge=0, le=10, description=(
        "Shorten longer pauses inside kept speech to this (0.4 = tight jump cuts). "
        "Default: leave them."))] = None,
    append_to: Annotated[str | None, Field(description=(
        "plan_id to add these clips to the end of (a cut from several files) instead of "
        "making a new plan; title and fps are that plan's."))] = None,
) -> dict[str, Any]:
    """Draft a rough cut from transcript segments: one clip per kept segment.

    Choose the segments editorially (best takes, complete thoughts, no false starts) and
    pass their indices in the order they should play; drop_words removes fillers, repeats
    and false starts inside them. Cuts are placed in the real pause next to each word
    (measured in the audio), never inside a word. `cut_report` counts the cuts that had
    no pause to sit in (`tight`): look at or listen to those. Returns the stored plan
    (plan_id, clips, warnings). The plan remembers its transcript: captions for the cut
    come from export_srt(plan_id=...) or add_subtitles(plan_id=...). For a cut from several
    files call it once per file in playing order, from the second on with append_to.
    """
    levels = None
    if transcript_id:
        data = transcripts.require_transcript(transcript_id)
        segs = transcripts.transcript_segments(data)
        levels = transcripts.transcript_levels(data)
        source_path = source_path or data["source_path"]
    elif segments:
        segs = [Segment(s.start, s.end, s.text) for s in segments]
    else:
        raise ValueError("Pass transcript_id (from transcribe_audio) or segments.")
    if not source_path:
        raise ValueError("source_path is required when passing inline segments.")
    plan, report = roughcut.transcript_cut(
        source_path, segs, title=title, pad_seconds=pad_seconds, fps=fps,
        segment_indices=segment_indices, levels=levels, drop_words=drop_words,
        max_pause_seconds=max_pause_seconds)
    if transcript_id and plan.clips:  # export_srt(plan_id=...) retimes the captions from it
        plan.transcript_ids[plan.clips[0].source_path] = transcript_id
    if not append_to:
        out = _store_and_summarize(plan)
        out["cut_report"] = report
        return out
    with store.plan_lock(append_to):
        whole = store.load_plan(append_to)
        first = len(whole.clips)
        whole.clips.extend(plan.clips)
        whole.transcript_ids.update(plan.transcript_ids)
        out = _store_and_summarize(whole, plan_id=append_to)
    for row in report.get("tight_clips", []):  # the report speaks of the plan's clip numbers
        row["clip"] += first
    out["cut_report"] = report
    out["appended"] = {"first_clip": first, "clips": len(plan.clips),
                       "seconds": _r(sum(c.duration_seconds for c in plan.clips))}
    return out


_MEDIA_SUFFIXES = {".mov", ".mp4", ".m4v", ".mkv", ".avi", ".mts", ".m2ts", ".mxf", ".webm",
                   ".wav", ".mp3", ".m4a", ".aac", ".flac", ".aif", ".aiff"}


@tool(READ, title="Scan a folder of footage")
def scan_folder(
    folder: Annotated[str, Field(description="Absolute path of a folder with media files (not searched deeper).")],
    transcribe: Annotated[bool, Field(description=(
        "Also transcribe every file that has sound, in the background; call again with the "
        "same arguments to follow it."))] = False,
    language: Annotated[str | None, Field(description="Spoken language (e.g. 'tr'), as for transcribe_audio.")] = None,
    wait_seconds: Annotated[float, Field(ge=0, le=600, description="With transcribe: how long to wait before answering.")] = 30.0,
) -> dict[str, Any]:
    """The footage of a shoot at a glance: every media file in a folder in recording
    order (the camera's own time, else the file's), with length, frame, rotation tag
    and whether it has sound.

    With transcribe=true each file with sound also gets its transcript (the same cached
    ones transcribe_audio returns): `transcript_id`, word count and how it starts, or
    `status: running`. Start here when the user points at a folder; then read the
    transcripts, cut each file with plan_from_transcript (append_to for the second file
    on) and watch the result with render_preview.
    """
    root = Path(folder).expanduser()
    if not root.is_dir():
        raise FileNotFoundError(f"Not a folder: {root}")
    found, unreadable = [], []
    for p in sorted(root.iterdir()):
        if p.name.startswith(".") or p.suffix.lower() not in _MEDIA_SUFFIXES or not p.is_file():
            continue
        info = analyzers.probe_media_cached(p)
        if info is None or not (info.video_codec or info.audio_codec):
            unreadable.append(p.name)
            continue
        found.append((info.recorded or "", p.stat().st_mtime, p, info))
    # Camera time where every file has one; a folder of copies keeps only that order.
    found.sort(key=(lambda f: (f[0], f[2].name)) if all(f[0] for f in found) else (lambda f: (f[1], f[2].name)))
    files: list[dict[str, Any]] = []
    for recorded, _, p, info in found:
        row: dict[str, Any] = {"path": str(p), "seconds": _r(info.duration_seconds, 1),
                               "has_sound": info.audio_codec is not None}
        if info.video_codec:
            row.update(frame=f"{info.width}x{info.height}", fps=_r(info.fps, 2))
            if info.rotation % 360:
                row["rotation"] = info.rotation
            if info.hdr:
                row["hdr"] = info.hdr
        if recorded:
            row["recorded"] = recorded
        files.append(row)
    out: dict[str, Any] = {"folder": str(root), "file_count": len(files),
                           "total_seconds": _r(sum(f["seconds"] for f in files), 1), "files": files}
    if unreadable:
        out["unreadable"] = unreadable
    if not transcribe:
        return out

    import time as _time
    deadline = _time.monotonic() + wait_seconds
    with_sound = [f for f in files if f["has_sound"]]
    # Start them all (they run one after another), then wait for as many as the time allows.
    for wait in (False, True):
        for f in with_sound:
            if f.get("transcript", {}).get("status") in ("done", "failed"):
                continue
            try:
                res = transcripts.get_or_start(
                    f["path"], language=language,
                    wait_seconds=max(0.0, deadline - _time.monotonic()) if wait else 0.0)
            except Exception as e:  # one bad file must not hide the others
                f["transcript"] = {"status": "failed", "error": _explain(e)}
                continue
            if res["status"] != "done":
                f["transcript"] = {"status": "running"}
                continue
            words = sum(len(s.get("words") or s["text"].split()) for s in res["segments"])
            text = " ".join(s["text"].strip() for s in res["segments"])
            f["transcript"] = {"status": "done", "transcript_id": res["transcript_id"],
                               "language": res["language"], "segments": len(res["segments"]),
                               "words": words, "starts": text[:120]}
    done = sum(f["transcript"]["status"] == "done" for f in with_sound)
    failed = sum(f["transcript"]["status"] == "failed" for f in with_sound)
    out["transcripts"] = {"done": done, "running": len(with_sound) - done - failed, "failed": failed}
    if done + failed < len(with_sound):
        out["next_step"] = "Still transcribing: call scan_folder again with the same arguments."
    else:
        out["next_step"] = ("Read each transcript (transcribe_audio(path) returns the cached one, "
                            "scan_speech(transcript_id) the cut candidates), then plan_from_transcript "
                            "per file in playing order, with append_to from the second file on.")
    return out


@tool(READ, title="Scan speech for cuts")
def scan_speech(
    transcript_id: Annotated[str, Field(description="From transcribe_audio.")],
    min_pause_seconds: Annotated[float, Field(ge=0.2, le=30, description="Report pauses at least this long.")] = 0.7,
    extra_fillers: Annotated[list[str] | None, Field(description=(
        "More filler words to flag, e.g. the speaker's habit words."))] = None,
) -> dict[str, Any]:
    """List what an editor would consider cutting from a talk: long pauses, filler words,
    immediate repeats ("the the", "so we, so we") and retakes (a line started twice).

    Candidates, not decisions: read them against the transcript. `drop` values go into
    plan_from_transcript(drop_words=[...]); for a retake leave one of the two segments
    out of segment_indices (usually the earlier); long pauses inside a segment shrink
    with max_pause_seconds. Whisper often leaves "um" / "uh" out of the text, so a
    missing filler here does not mean it was not said. `likely_invented` are segments
    that read like the credits and sign-offs Whisper writes over music or silence
    ("Subtitles by…", "Thanks for watching"): leave them out of segment_indices unless
    the speaker really says it.
    """
    data = transcripts.require_transcript(transcript_id)
    out = wordcut.scan(transcripts.transcript_segments(data), transcripts.transcript_levels(data),
                       language=data.get("language"), min_pause_seconds=min_pause_seconds,
                       extra_fillers=extra_fillers)
    out["transcript_id"] = transcript_id
    if not out["word_timings"]:
        out["note"] = ("This transcript has no word timings, so fillers and repeats cannot be "
                       "found: run transcribe_audio again with word_timestamps=true.")
    elif not out["pauses_measured"]:
        out["note"] = ("Pauses could not be measured in the audio"
                       + (f" ({data['levels_error']})" if data.get("levels_error") else "")
                       + ", so long_pauses is empty.")
    return out


@tool(WRITE_FILES, title="Plan from scenes")
def plan_from_scenes(
    source_path: str,
    cuts: Annotated[list[float] | None, Field(description=(
        "Cut times in seconds (pts_seconds from detect_scenes). Omit to detect them now."))] = None,
    threshold: Annotated[float, Field(ge=0, le=100, description="Used only when cuts are omitted.")] = 10.0,
    title: str = "Scene Roughcut",
    min_duration: Annotated[float, Field(ge=0, description="Skip scenes shorter than this.")] = 1.0,
    fps: Annotated[float | None, Field(gt=0)] = None,
) -> dict[str, Any]:
    """Draft a rough cut with one clip per scene; refine it with edit_plan.

    Without `cuts`, scenes are detected first (in the background on long files: on
    `status: "running"` call plan_from_scenes again with the same arguments).
    """
    if cuts is None:
        job = _scenes_job(source_path, threshold, wait_seconds=ANALYSIS_WAIT)
        if job["status"] == "running":
            return _job_running(job, "detecting scenes", "plan_from_scenes")
        scene_cuts = job["result"]
    else:
        scene_cuts = [analyzers.SceneCut(pts_seconds=float(t), score=0.0) for t in cuts]
    plan = roughcut.plan_from_scenes(source_path, scene_cuts, title=title,
                                     min_duration=min_duration, fps=fps)
    return _store_and_summarize(plan)


@tool(WRITE_FILES, title="Create plan")
def create_plan(
    title: str,
    clips: Annotated[list[plan_ops.ClipSpec], Field(min_length=1, description="Clips in playback order.")],
    fps: Annotated[float | None, Field(gt=0, description="Defaults to the first clip's source fps.")] = None,
    width: Annotated[int | None, Field(gt=0)] = None,
    height: Annotated[int | None, Field(gt=0)] = None,
    default_transition_seconds: Annotated[float, Field(ge=0, description="Cross dissolve at every cut; 0 = hard cuts.")] = 0.0,
    fade_in_seconds: Annotated[float, Field(ge=0)] = 0.0,
    fade_out_seconds: Annotated[float, Field(ge=0)] = 0.0,
    audio_bed: Annotated[plan_ops.AudioBedSpec | None, Field(description="Music under the whole cut (e.g. a music video's song).")] = None,
    notes: str = "",
) -> dict[str, Any]:
    """Build a plan from any clips — several sources, B-roll, music videos with a music bed.

    Each clip is a source range (in_seconds + duration_seconds or out_seconds). Returns the
    stored plan with a plan_id and validation warnings.
    """
    info = analyzers.probe_media_cached(clips[0].source_path)
    plan = roughcut.RoughCutPlan(
        title=title,
        fps=fps or (info.fps if info and info.fps else 24.0),
        width=width or (info.width if info and info.width else 1920),
        height=height or (info.height if info and info.height else 1080),
        clips=[c.to_clip() for c in clips],
        notes=notes,
        default_transition_seconds=default_transition_seconds,
        fade_in_seconds=fade_in_seconds,
        fade_out_seconds=fade_out_seconds,
        audio_bed=audio_bed.to_bed() if audio_bed else None,
    )
    return _store_and_summarize(plan)


@tool(READ, title="Get plan")
def get_plan(plan_id: str, include_clips: bool = True) -> dict[str, Any]:
    """Show a stored plan: clips (sources listed once in `sources`), totals, errors, warnings."""
    return store.plan_summary(plan_id, store.load_plan(plan_id), include_clips=include_clips)


@tool(WRITE_FILES, title="Edit plan")
def edit_plan(
    plan_id: str,
    operations: Annotated[list[plan_ops.PlanOp], Field(min_length=1, description=(
        "Applied in order; indices refer to the plan as it is at that step. All-or-nothing."))],
    include_clips: Annotated[bool | None, Field(description=(
        "List the clips in the reply. Default: only for plans of up to 60 clips."))] = None,
) -> dict[str, Any]:
    """Change a stored plan with small operations instead of re-sending it.

    Operations (field `op`):
    - keep {indices}: keep only these clips, in this order (select + reorder)
    - remove {indices} · move {index, to}
    - trim {index, head_seconds, tail_seconds}: positive shortens, negative extends
    - update {index, in_seconds?, duration_seconds? | out_seconds?, name?, rationale?,
      transition_out_seconds?, source_path?}
    - insert {clip, index?}: index omitted = append
    - turn {source, degrees}: turn every clip of one source (index into `sources`) by 90 /
      180 / 270 degrees clockwise, for footage that plays on its side (a phone held
      sideways but tagged upright). render_preview shows it and export_fcpxml carries it
    - set {title?, fps?, width?, height?, default_transition_seconds?, fade_in_seconds?,
      fade_out_seconds?, audio_bed?, notes?}: audio_bed=null removes the music bed
    """
    with store.plan_lock(plan_id):
        plan, log = plan_ops.apply_ops(store.load_plan(plan_id), operations)
        out = _store_and_summarize(plan, include_clips=include_clips, plan_id=plan_id)
    out["changes"] = log
    return out


# ────────────────────────────────────────────────────────────────────────────
# Smart editing: Shorts, transcript search, translated captions, B-roll
# ────────────────────────────────────────────────────────────────────────────

Overwrite = Annotated[bool, Field(description="Replace out_path if it already exists.")]


class ShortIn(BaseModel):
    from_word: str = Field(description="First word: 'segment.word' ('12.3'), or 'segment' for its start.")
    to_word: str = Field(description="Last word, included.")
    title: str | None = Field(None, description="Default: the first words said.")
    drop_words: list[str] = Field(default_factory=list, description=(
        "Words to leave out inside it, as in plan_from_transcript."))


def _cut_shorts(data: dict[str, Any], make: list[ShortIn], max_pause_seconds: float | None,
                aspect: str = "source") -> list[tuple[roughcut.RoughCutPlan, dict[str, Any]]]:
    """A plan and its cut report for each chosen Short; nothing is stored yet."""
    segs, levels = transcripts.transcript_segments(data), transcripts.transcript_levels(data)
    # Every range is checked before the first cut.
    ranges = [shorts.word_range(segs, s.from_word, s.to_word) for s in make]
    plans = []
    for pick, (indices, drop) in zip(make, ranges):
        plan, report = roughcut.transcript_cut(
            data["source_path"], segs, title=pick.title or "Short", segment_indices=indices,
            levels=levels, drop_words=drop + pick.drop_words, max_pause_seconds=max_pause_seconds)
        if not plan.clips:
            raise ValueError(f"Nothing is left of {pick.from_word}-{pick.to_word} to cut.")
        if not pick.title:
            plan.title = _clip_text(" ".join(c.rationale.partition(": ")[2] for c in plan.clips), 40)
        if aspect != "source":
            plan.width, plan.height = lua_lib.ASPECTS[aspect]
        plan.transcript_ids[plan.clips[0].source_path] = data["transcript_id"]
        plans.append((plan, report))
    return plans


@tool(WRITE_FILES, title="Find and cut Shorts")
def find_shorts(
    transcript_id: Annotated[str, Field(description="From transcribe_audio, with word timings.")],
    make: Annotated[list[ShortIn] | None, Field(min_length=1, max_length=20, description=(
        "Omit to list candidates. Then pass the ones to cut, with your own first and last "
        "words where a better hook or ending is near."))] = None,
    min_seconds: Annotated[float, Field(ge=3, le=600, description="Shortest candidate.")] = 15.0,
    max_seconds: Annotated[float, Field(ge=5, le=600, description="Longest candidate.")] = 60.0,
    count: Annotated[int, Field(ge=1, le=30, description="Candidates to list.")] = 8,
    max_pause_seconds: Annotated[float | None, Field(ge=0, le=10, description=(
        "With make: shorten longer pauses to this. null leaves them."))] = 0.5,
    aspect: Annotated[Literal["source", "9:16", "4:5", "1:1"], Field(description=(
        "With make: the plan's frame. 'source' suits make_format_version, which crops to fill; "
        "the others show the whole picture inside the new frame, with bars."))] = "source",
) -> dict[str, Any]:
    """Turn a long talk into Shorts: list stretches that stand on their own, then cut the chosen
    ones into plans. Candidates are ranked by wording and pauses, so read the text and decide.

    First call: `candidates`, best first, each with whole sentences, `from_word` / `to_word`,
    the full `text`, and what speaks `for` and `against` it. The score knows the shape of the
    speech, not its meaning. Choose what is surprising, useful or moving without the rest of
    the talk, and move the edges if the hook comes a sentence later.

    Second call with `make`: one plan per Short (`plan_id`), cut like plan_from_transcript,
    with its transcript remembered. Watch each with render_preview. Then make_shorts(plan_ids)
    makes finished files with captions, or the resolve-shorts guide leads through Resolve.
    """
    data = transcripts.require_transcript(transcript_id)
    segs = transcripts.transcript_segments(data)
    levels = transcripts.transcript_levels(data)
    if not make:
        found = shorts.find(segs, levels, data.get("language"), min_seconds, max_seconds, count)
        out: dict[str, Any] = {"transcript_id": transcript_id, "source_path": data["source_path"],
                               "candidate_count": len(found), "candidates": found}
        notes = []
        if not any(s.words for s in segs):
            notes.append("No word timings: candidates start and end with whole segments. Run "
                         "transcribe_audio with word_timestamps=true for exact ones.")
        if not found:
            notes.append(f"No run of whole sentences is {min_seconds:g}-{max_seconds:g} s long. "
                         "Try other lengths, or pass your own from_word / to_word in make.")
        if notes:
            out["note"] = " ".join(notes)
        if found:
            out["next_step"] = ("Read the texts, choose, and call find_shorts again with make="
                                "[{from_word, to_word, title}].")
        return out

    plans = _cut_shorts(data, make, max_pause_seconds, aspect)
    made = []
    for plan, report in plans:
        pid = store.save_plan(plan)
        row = {"plan_id": pid, "title": plan.title, "seconds": _r(plan.total_seconds, 1),
               "start": _r(plan.clips[0].in_seconds), "end": _r(plan.clips[-1].out_seconds),
               "clips": len(plan.clips), "cut_report": report}
        checked = roughcut.validate_plan(plan)
        row.update({k: v for k, v in checked.items() if v})
        made.append(row)
    return {"transcript_id": transcript_id, "shorts": made, "next_step": (
        "render_preview(plan_id) to watch each one. make_shorts(plan_ids=[...]) makes finished files. "
        "Or in Resolve, per Short: export_fcpxml, "
        "import_timeline(plan_id=...), make_format_version('9:16') if the frame is still wide, "
        "add_subtitles(plan_id=..., max_chars_per_line=32), queue_render.")}


@tool(READ, title="Search what was said")
def search_transcripts(
    queries: Annotated[list[str], Field(min_length=1, max_length=20, description=(
        "Words or phrases. Add synonyms, other forms and other languages as further entries."))],
    folder: Annotated[str | None, Field(description=(
        "Only files in this folder, subfolders included. Default: everything transcribed here."))] = None,
    whole_words: Annotated[bool, Field(description=(
        "Default: 'camera' also finds 'cameras' (from four letters on)."))] = False,
    limit: Annotated[int, Field(ge=1, le=500)] = 50,
) -> dict[str, Any]:
    """Find where something is said, in every stored transcript or a folder's: file, time and words.

    Case, accents and punctuation do not matter. `match: "phrase"` has the words in a row,
    "near" has all of them close together. `words` ('12.3 to 12.5') and `segments` go into
    plan_from_transcript, `start` / `end` into append_clips or grab_frames. Only files that
    transcribe_audio or scan_folder(transcribe=true) has read can be searched:
    `not_transcribed` names the others directly in `folder`.
    """
    unusable = [q for q in queries if not transcript_search.tokens(q)]
    if unusable:
        raise ValueError(f"Nothing to search for in {unusable}: a query needs letters or digits.")
    root = None
    if folder:
        root = Path(folder).expanduser().resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"Not a folder: {root}")
    stored = transcript_search.stored(root)
    hits: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    for data in stored:
        found = transcript_search.search(data, queries, whole_words)
        if not found:
            continue
        row = {"path": data["source_path"], "transcript_id": data["transcript_id"], "hits": len(found)}
        if not Path(data["source_path"]).exists():
            row["file_missing"] = True
        hits += [{"file": len(files), **h, "text": _clip_text(h["text"], 300)} for h in found]
        files.append(row)
    hits.sort(key=lambda h: h["match"] != "phrase")  # stable: file and time order stay
    out: dict[str, Any] = {"searched_files": len(stored), "hit_count": len(hits), "files": files,
                           "hits": hits[:limit]}
    if len(hits) > limit:
        out["more_hits"] = len(hits) - limit
    quiet = [q for q in queries if not any(h["query"] == q for h in hits)]
    if quiet:
        out["queries_without_hits"] = quiet
    if root is not None:
        known = {d["source_path"] for d in stored}
        out["not_transcribed"] = [p.name for p in sorted(root.iterdir())
                                  if p.suffix.lower() in _MEDIA_SUFFIXES and not p.name.startswith(".")
                                  and p.is_file() and str(p.resolve()) not in known]
    if not stored:
        out["note"] = ("No transcripts" + (" for this folder" if root else "") + " yet: run "
                       "scan_folder(folder, transcribe=true) or transcribe_audio(path) first.")
    return out


class TranslatedLine(BaseModel):
    index: int = Field(ge=0, description="The caption's number.")
    text: str = Field(description="Its translation; empty leaves the caption out.")


@tool(WRITE_FILES, title="Translate captions")
def translate_captions(
    language: Annotated[str | None, Field(description="To start: the language to translate into, e.g. 'en', 'tr', 'pt-BR'.")] = None,
    transcript_id: Annotated[str | None, Field(description="To start: captions on the source's own times.")] = None,
    plan_id: Annotated[str | None, Field(description="To start, instead: captions that follow this plan's cut.")] = None,
    draft_id: Annotated[str | None, Field(description="To go on: from the first call.")] = None,
    lines: Annotated[list[TranslatedLine] | None, Field(description=(
        "With draft_id: your translations, in as many calls as you like."))] = None,
    offset: Annotated[int, Field(ge=0, description="First caption to list.")] = 0,
    limit: Annotated[int, Field(ge=1, le=500, description="Captions to list.")] = 150,
    out_path: Annotated[str | None, Field(description=(
        "The SRT. Default: next to the source, with the language in its name, numbered so it "
        "never replaces a file."))] = None,
    overwrite: Overwrite = False,
    max_chars_per_line: Annotated[int, Field(ge=0, description="0 = no wrapping; about 32 for vertical video.")] = 42,
    max_lines: Annotated[int, Field(ge=1, le=3)] = 2,
) -> dict[str, Any]:
    """Subtitles in another language: this lists numbered captions, you translate them, and it writes
    the SRT on the original times once none is missing.

    1. language with transcript_id or plan_id returns `draft_id` and `captions` as
       "[i] start-end (max N) text"; N is how many characters can be read in that time. Page
       with draft_id and offset.
    2. draft_id with lines=[{index, text}, ...]. A sentence can run over several captions:
       translate the sentence, then divide it over the same numbers. A number sent again
       replaces the earlier text.
    When every caption has a translation the file is written: `path` goes into
    add_subtitles(srt_path=...). `too_fast` lists lines nobody can read in time: shorten
    them and send them again (with out_path and overwrite=true to replace the file).
    """
    if draft_id:
        if transcript_id or plan_id or language:
            raise ValueError("draft_id already knows its captions and language: leave out language, "
                             "transcript_id and plan_id.")
        draft = translation.add_lines(draft_id, [(x.index, x.text) for x in lines]) if lines \
            else translation.load(draft_id)
    else:
        if lines:
            raise ValueError("lines need the draft_id of the captions they translate: call once "
                             "without lines first.")
        if (transcript_id is None) == (plan_id is None):
            raise ValueError("Pass transcript_id or plan_id (one of them), or a draft_id.")
        if not language:
            raise ValueError("Pass language: the one to translate into, e.g. 'en'.")
        translation.check_language(language)
        warnings: list[str] = []
        if plan_id:
            plan = store.load_plan(plan_id)
            cues, _, warnings = _plan_cues(plan, [])
            source = {"plan_id": plan_id, "title": plan.title,
                      "path": plan.clips[0].source_path if plan.clips else None}
        else:
            data = transcripts.require_transcript(transcript_id)
            cues = translation.transcript_cues(transcripts.transcript_segments(data))
            source = {"transcript_id": transcript_id, "title": Path(data["source_path"]).stem,
                      "path": data["source_path"]}
        if not cues:
            raise ValueError("There are no captions to translate. " + " ".join(warnings))
        draft = translation.start(source, language, cues)
        if warnings:
            draft = {**draft, "warnings": warnings}

    left = translation.missing(draft)
    total = len(draft["cues"])
    out: dict[str, Any] = {"draft_id": draft["draft_id"], "language": draft["language"],
                           "caption_count": total, "translated": total - len(left)}
    warnings = list(draft.get("warnings", []))
    if (pid := draft["source"].get("plan_id")) and draft_id:
        try:
            now, _, _ = _plan_cues(store.load_plan(pid), [])
            if not translation.same_captions(draft, now):
                warnings.append("The plan has changed since this translation was started, so its times "
                                "are the old ones. Start again with plan_id.")
        except ValueError as e:
            warnings.append(str(e))
    if warnings:
        out["warnings"] = warnings
    if not lines and (left or not draft_id):
        out["captions"] = translation.numbered(draft, offset, limit)
        if offset + limit < total:
            out["next_offset"] = offset + limit
    if left:
        out["missing"] = translation.ranges(left)
        return out
    if not lines and not draft_id:
        return {**out, "note": "Already translated: call with draft_id to write the file."}
    cues, fast = translation.translated_cues(draft, max_chars_per_line, max_lines)
    if not cues:
        raise ValueError("Every translation is empty, so there is nothing to write.")
    if out_path:
        target, reserved = _explicit_output(out_path, overwrite), False
    else:
        source = draft["source"]
        target = _default_output(source["path"], source["title"], f".{draft['language']}.srt")
        reserved = True
    out.update(_srt_result(cues, target, reserved))
    if fast:
        out["too_fast"] = fast[:30]
        if len(fast) > 30:
            out["more_too_fast"] = len(fast) - 30
    out["next_step"] = "add_subtitles(srt_path=path) puts them on the current timeline."
    return out


@tool(READ, title="Suggest B-roll places")
def suggest_broll(
    plan_id: Annotated[str | None, Field(description="A rough cut: places in timeline seconds, jump cuts covered first.")] = None,
    transcript_id: Annotated[str | None, Field(description="Or an uncut talk: places in the file's own seconds.")] = None,
    per_minute: Annotated[float, Field(gt=0, le=20, description="How many places a minute.")] = 4.0,
    min_seconds: Annotated[float, Field(ge=0.5, le=30)] = 2.0,
    max_seconds: Annotated[float, Field(ge=1, le=60)] = 5.0,
    intro_seconds: Annotated[float, Field(ge=0, le=60, description="Keep the speaker on screen this long at the start.")] = 3.0,
) -> dict[str, Any]:
    """Where other footage would help in a talk: over jump cuts, where something is named that
    could be shown, and where one shot stands too long. You choose what to show there.

    Each place has `start`, `end`, the `text` spoken under it and the `reasons`. Pick footage
    that shows what is said: scan_folder lists files, scene_frames shows them,
    search_transcripts finds what was said in them. Lay it over the speech with `place_with`:
    append_clips, video only, on track 2, so the voice goes on underneath. Clips of the plan
    whose source has no transcript count as B-roll already and are left alone.
    """
    if (plan_id is None) == (transcript_id is None):
        raise ValueError("Pass plan_id or transcript_id (one of them).")
    warnings: list[str] = []
    jumps: list[float] = []
    clear: list[tuple[float, float]] = []
    if plan_id:
        plan = store.load_plan(plan_id)
        errors = roughcut.validate_plan(plan)["errors"]
        if errors:
            raise ValueError("Fix these plan errors first (edit_plan): " + "; ".join(errors))
        by_source, language = {}, None
        for path, tid in plan.transcript_ids.items():
            data = transcripts.load_transcript(tid)
            if data is None:
                warnings.append(f"transcript {tid} of {Path(path).name} is no longer stored; "
                                "run transcribe_audio on it again")
                continue
            by_source[path] = transcripts.transcript_segments(data)
            language = language or data.get("language")
        pieces, silent = captions.timeline_pieces(plan, by_source)
        clear = broll.clip_ranges(plan, silent)
        jumps = [j for j in broll.jump_cuts(plan) if not any(a <= j <= b for a, b in clear)]
        times = "timeline"
    else:
        data = transcripts.require_transcript(transcript_id)
        language = data.get("language")
        pieces = [captions.Piece(u.start, u.end, u.text.strip())
                  for s in transcripts.transcript_segments(data) for u in (s.words or [s])
                  if u.text.strip()]
        times = "source"
    if not pieces:
        raise ValueError("Nothing is said here that a transcript knows of. "
                         + ("Use a plan from plan_from_transcript. " if plan_id else "")
                         + " ".join(warnings))
    slots = broll.suggest(pieces, jumps, clear, per_minute, min_seconds, max_seconds, intro_seconds,
                          language=language)
    out: dict[str, Any] = {
        "times": times, "place_count": len(slots),
        "places": [{"start": _r(s.start), "end": _r(s.end), "seconds": _r(s.end - s.start, 2),
                    "text": s.text, "reasons": s.reasons} for s in slots]}
    if plan_id:
        out["jump_cuts"] = [_r(j) for j in jumps]
        bare = [_r(j) for j in jumps if not any(s.start < j < s.end for s in slots)]
        if bare:
            out["jump_cuts_not_covered"] = bare
    if slots and plan_id:
        out["place_with"] = {"tool": "append_clips", "clips": [
            {"source": "<file>", "in_seconds": 0, "duration_seconds": _r(slots[0].end - slots[0].start),
             "track": 2, "media": "video", "record_seconds": _r(slots[0].start)}]}
    elif slots:
        out["note"] = ("These are the file's own seconds. Cut first (plan_from_transcript) and ask "
                       "again with plan_id for places on the timeline.")
    if warnings:
        out["warnings"] = warnings
    return out


# ────────────────────────────────────────────────────────────────────────────
# Export
# ────────────────────────────────────────────────────────────────────────────

def _reserve(p: Path) -> Path:
    """Claim ``p``, or ``name (2).ext``, ``name (3).ext``..., by creating it empty.

    Creating the file (O_EXCL) is what reserves the name, so parallel exports on
    mcp 2.x can't pick the same one and overwrite each other.
    """
    p.parent.mkdir(parents=True, exist_ok=True)
    n = 2
    candidate = p
    while True:
        try:
            with open(candidate, "x"):
                return candidate
        except FileExistsError:
            candidate = p.with_name(f"{p.stem} ({n}){p.suffix}")
            n += 1


def _default_output(stem_source: str | None, title: str, suffix: str) -> Path:
    """Default export location (reserved); never an existing file (the user's own subtitles, say)."""
    slug = re.sub(r"[^\w\-]+", "_", title).strip("_") or "resolve_pilot"
    target = state_dir("exports") / f"{slug}{suffix}"
    if stem_source:
        d = Path(stem_source).expanduser().parent
        if d.is_dir() and os.access(d, os.W_OK):
            target = d / f"{slug}{suffix}"
    return _reserve(target)


def _explicit_output(out_path: str, overwrite: bool) -> Path:
    p = Path(out_path).expanduser()
    if p.exists() and not overwrite:
        raise ValueError(f"{p} already exists. Pass overwrite=true to replace it, or another out_path.")
    return p


def _write_reserved(target: Path, reserved: bool, write) -> Path:
    try:
        return write(target)
    except BaseException:
        if reserved:
            target.unlink(missing_ok=True)
        raise


OutPath = Annotated[str | None, Field(description=(
    "Where to write. Omit for a default next to the source, numbered so it never replaces "
    "an existing file."))]


_MIXES: dict[str, dict[str, Any]] = {}   # finished mix_audio jobs, so a repeated call is not a new file


@tool(WRITE_FILES, title="Mix audio")
def mix_audio(
    path: Annotated[str, Field(description="The video or audio with the speech.")],
    music_path: Annotated[str | None, Field(description="A song to put under it (looped if short).")] = None,
    out_path: OutPath = None,
    overwrite: Overwrite = False,
    target_lufs: Annotated[float, Field(ge=-30, le=-5, description="-14 YouTube / Spotify, -16 podcasts.")] = -14.0,
    music_level_db: Annotated[float, Field(ge=-40, le=0, description="Music loudness against the speech.")] = -10.0,
    ducking: Annotated[Literal["off", "light", "normal", "strong"], Field(description=(
        "How far the music goes down while someone speaks."))] = "normal",
    with_video: Annotated[bool, Field(description=(
        "Write the video with the new sound (picture copied, not re-encoded) instead of a WAV."))] = False,
    wait_seconds: JobWait = 45.0,
) -> dict[str, Any]:
    """Finished sound: speech evened out to a loudness target, music ducked under it.

    Two-pass loudness (EBU R128, true peak -1 dB), so `loudness_lufs` is the target.
    Writes a new 48 kHz WAV (or, with_video, the video with this sound) and never touches
    the sources. Import it in Resolve with import_media. Long files return
    `status: "running"`; call again with the same arguments.
    """
    src = Path(path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(path)
    info = analyzers.probe_media(str(src))
    if not info.audio_codec:
        raise ValueError(f"{src.name} has no audio stream.")
    if with_video and not info.video_codec:
        raise ValueError(f"{src.name} has no video stream; leave with_video false.")
    song = Path(music_path).expanduser().resolve() if music_path else None
    if song is not None and not song.is_file():
        raise FileNotFoundError(music_path)
    key = "mix-" + hashlib.sha1(json.dumps(
        [str(src), str(song), out_path, target_lufs, music_level_db, ducking, with_video]).encode()).hexdigest()[:14]
    done = _MIXES.get(key)
    if done is not None and Path(done["path"]).is_file() and not _jobs.is_running(key):
        return {"status": "done", **done}
    if not _jobs.is_running(key):
        suffix = src.suffix if with_video else ".wav"
        if out_path:
            target, reserved = _explicit_output(out_path, overwrite), False
        else:
            target, reserved = _default_output(str(src), f"{src.stem} mix", suffix), True
        if target.resolve() in {src, song}:
            if reserved:
                target.unlink(missing_ok=True)
            raise ValueError("out_path is one of the sources; mix_audio never writes over them.")
    else:
        target, reserved = Path(), False   # the running job already has its file

    def work(_report):
        try:
            result = audio_mix.mix(src, target, song, target_lufs, music_level_db, ducking, with_video)
        except BaseException:
            if reserved:
                target.unlink(missing_ok=True)
            raise
        result["next_step"] = f"import_media(paths=[{result['path']!r}]) puts it in Resolve's media pool."
        _MIXES[key] = result
        return result

    job = _jobs.run(key, work, wait_seconds)
    if job["status"] == "running":
        return _job_running(job, "mixing", "mix_audio")
    return {"status": "done", **job["result"]}


_MADE: dict[str, dict[str, Any]] = {}   # finished file jobs, so a repeated call is not a new file


def _source(path: str) -> Path:
    src = Path(path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(path)
    return src


def _file_job(tool_name: str, doing: str, sources: list[Path], settings: list[Any], title: str, suffix: str,
              out_path: str | None, overwrite: bool, wait_seconds: float, make) -> dict[str, Any]:
    """Run ``make(target)`` in the background and return its result once the file is there.

    The same call finds the running job, or the finished file while its sources are
    unchanged. A failed job leaves no half-written file, and no source is ever written over.
    """
    stamp = [[str(s), s.stat().st_size, s.stat().st_mtime_ns] for s in sources]
    key = f"{tool_name}-" + hashlib.sha1(json.dumps([stamp, settings, out_path]).encode()).hexdigest()[:14]
    running = _jobs.is_running(key)
    done = _MADE.get(key)
    if done is not None and not running and Path(done["path"]).is_file():
        return {"status": "done", **done}
    target, final = Path(), Path()
    if not running:
        if out_path:
            final = _explicit_output(out_path, overwrite)
            if final.resolve() in sources:
                raise ValueError(f"out_path is one of the sources; {tool_name} never writes over them.")
            final.parent.mkdir(parents=True, exist_ok=True)
        else:
            final = _default_output(str(sources[0]), title, suffix)
        # Written beside its place and moved there when whole: a failure keeps what was there.
        target = final.with_name(f".{final.stem}.{uuid.uuid4().hex[:6]}{final.suffix}")

    def work(_report):
        try:
            result = make(target)
            target.replace(final)
        except BaseException:
            target.unlink(missing_ok=True)
            if not out_path:
                final.unlink(missing_ok=True)   # the empty file that reserved the name
            raise
        result["path"] = str(final)
        result["next_step"] = f"import_media(paths=[{result['path']!r}]) puts it in Resolve's media pool."
        _MADE[key] = result
        return result

    job = _jobs.run(key, work, wait_seconds)
    if job["status"] == "running":
        return _job_running(job, doing, tool_name)
    return {"status": "done", **job["result"]}


def _need_audio(src: Path, with_video: bool = False) -> None:
    info = analyzers.probe_media(str(src))
    if not info.audio_codec:
        raise ValueError(f"{src.name} has no audio stream.")
    if with_video and not info.video_codec:
        raise ValueError(f"{src.name} has no video stream; set with_video false.")


def _video_suffix(src: Path) -> str:
    return src.suffix.lower() if src.suffix.lower() in (".mp4", ".m4v", ".mov", ".mkv") else ".mov"


Strength = Literal["light", "normal", "strong"]
Start = Annotated[float, Field(ge=0, description="Start in the source, seconds.")]
End = Annotated[float | None, Field(description="End in the source, seconds. Omit for the end of the file.")]


@tool(WRITE_FILES, title="Sync separate audio")
def sync_audio(
    video_path: Annotated[str, Field(description="The camera file, with its own sound.")],
    audio_path: Annotated[str, Field(description="The recorder or phone file with the good sound.")],
    with_video: Annotated[bool, Field(description=(
        "Write the video with the good sound (picture copied). False: a WAV as long as the video."))] = True,
    out_path: OutPath = None,
    overwrite: Overwrite = False,
    wait_seconds: JobWait = 45.0,
) -> dict[str, Any]:
    """Replace a camera's sound with a separately recorded one, lined up by listening to both.

    No clap or timecode needed, only the same sound in both files. `offset_seconds` is the
    time in audio_path at the video's first frame. On takes of 30 s or more it also measures
    whether the two clocks drift apart and corrects that. Files that do not match are
    refused. The sources are never changed.
    """
    video, audio = _source(video_path), _source(audio_path)
    _need_audio(video, with_video)
    _need_audio(audio)

    def make(target: Path) -> dict[str, Any]:
        s = sound_sync.find(video, audio)
        out = finishing.write_synced(video, audio, s, target, with_video)
        length = analyzers.probe_media(str(video)).duration_seconds
        have = analyzers.probe_media(str(audio)).duration_seconds
        silent = max(0.0, -s.offset_seconds) + max(0.0, length - (have - s.offset_seconds))
        out.update(offset_seconds=round(s.offset_seconds, 4), confidence=round(s.confidence, 2),
                   drift_ms=round((s.speed - 1) * s.overlap_seconds * 1000, 1) if s.drift_checked else None)
        if silent > 0.1:
            out["warning"] = (f"The recorder did not run for {silent:.1f} s of the video; that part is silent.")
        return out

    return _file_job("sync_audio", "lining the sound up", [video, audio], [with_video], f"{video.stem} synced",
                     _video_suffix(video) if with_video else ".wav", out_path, overwrite, wait_seconds, make)


@tool(WRITE_FILES, title="Clean noisy audio")
def clean_audio(
    path: Annotated[str, Field(description="The video or audio with the noisy speech.")],
    strength: Annotated[Strength, Field(description="strong can make voices sound hollow.")] = "normal",
    hum_hz: Annotated[Literal[0, 50, 60], Field(description=(
        "Mains hum to take out: 50 (Europe, Türkiye), 60 (the Americas), 0 none."))] = 0,
    deess: Annotated[bool, Field(description="Soften sharp s sounds.")] = False,
    with_video: Annotated[bool, Field(description="Write the video with the clean sound instead of a WAV.")] = False,
    out_path: OutPath = None,
    overwrite: Overwrite = False,
    wait_seconds: JobWait = 45.0,
) -> dict[str, Any]:
    """Take steady noise (hiss, fan, traffic, hum) and rumble out of a recording.

    Works in Resolve Free, whose Voice Isolation is Studio-only. It removes steady noise, not
    echo or other voices. The loudness stays: run mix_audio on the result for the final level.
    Compare noise_floor_before_db and noise_floor_after_db, and have the user listen.
    """
    src = _source(path)
    _need_audio(src, with_video)
    return _file_job("clean_audio", "cleaning the sound", [src], [strength, hum_hz, deess, with_video],
                     f"{src.stem} clean", _video_suffix(src) if with_video else ".wav", out_path, overwrite,
                     wait_seconds,
                     lambda target: finishing.clean(src, target, strength, hum_hz or None, deess, with_video))


@tool(WRITE_FILES, title="Stabilize a shaky clip")
def stabilize_clip(
    path: str,
    strength: Annotated[Strength, Field(description="How long a movement must last to be kept as meant.")] = "normal",
    start_seconds: Start = 0.0,
    end_seconds: End = None,
    out_path: OutPath = None,
    overwrite: Overwrite = False,
    wait_seconds: JobWait = 45.0,
) -> dict[str, Any]:
    """Steady a handheld shot: a new ProRes 422 HQ .mov with its sound.

    Zooms in slightly to hide the moving edges. Give the range that is used: long files take
    minutes. Rolling-shutter wobble stays, and hard jolts can leave a
    jump: look at the result. HDR clips are refused (8-bit filter).
    """
    src = _source(path)
    return _file_job("stabilize_clip", "steadying the picture", [src], [strength, start_seconds, end_seconds],
                     f"{src.stem} steady", ".mov", out_path, overwrite, wait_seconds,
                     lambda target: finishing.stabilize(src, target, strength, start_seconds, end_seconds))


@tool(WRITE_FILES, title="Fill a vertical or square frame")
def fill_frame(
    path: str,
    aspect: Literal["9:16", "4:5", "1:1", "16:9"] = "9:16",
    mode: Annotated[Literal["blur", "crop"], Field(description=(
        "blur: the whole picture over a blurred copy of itself. crop: cut to fill the frame."))] = "blur",
    position: Annotated[float, Field(ge=0, le=1, description=(
        "crop: which part to keep, 0 left, 0.5 middle, 1 right."))] = 0.5,
    start_seconds: Start = 0.0,
    end_seconds: End = None,
    out_path: OutPath = None,
    overwrite: Overwrite = False,
    wait_seconds: JobWait = 45.0,
) -> dict[str, Any]:
    """Turn a wide video into a vertical (Shorts, Reels, TikTok) or square one, or the other way
    round: an H.264 .mp4, 1080 pixels on the short side, ready to upload or import.

    For crop, look at the shot with grab_frames first and set position so the person stays
    in. To reframe the open timeline instead, use make_format_version.
    """
    src = _source(path)
    return _file_job("fill_frame", "filling the frame", [src], [aspect, mode, position, start_seconds, end_seconds],
                     f"{src.stem} {aspect.replace(':', 'x')}", ".mp4", out_path, overwrite, wait_seconds,
                     lambda target: finishing.fill_frame(src, target, aspect, mode, position, start_seconds,
                                                         end_seconds))


@tool(WRITE_FILES, title="Match one shot's colour to another")
def match_color(
    path: Annotated[str, Field(description="The shot to change.")],
    reference_path: Annotated[str, Field(description="The shot (or a still) that looks right.")],
    at_seconds: Annotated[float, Field(ge=0, description="Frame of path to compare.")] = 0.0,
    reference_at_seconds: Annotated[float, Field(ge=0)] = 0.0,
    strength: Annotated[float, Field(gt=0, le=1, description="1 = all the way.")] = 1.0,
    make_lut: Annotated[bool, Field(description="Also write the correction as a .cube file for apply_lut.")] = False,
) -> CallToolResult:
    """Work out the colour correction that makes two shots look alike, and show it: reference,
    shot and corrected shot side by side.

    Pass `slope` and `offset` to grade_clips, or lut_path to apply_lut. Nothing in Resolve
    changes here. It compares whole frames, so pick two that show the same place or light;
    look at the picture before using the numbers.
    """
    shot, reference = _source(path), _source(reference_path)

    def still(src: Path, at: float, folder: str) -> Path:
        if src.suffix.lower() in (".jpg", ".jpeg", ".png"):
            return src
        frames, dropped, _ = frame_grab.extract_frames(str(src), [at], 640, 1, folder)
        if not frames:
            raise ValueError(f"No frame at {at:g} s in {src.name}: {_dropped_reason(dropped, 0)}")
        return Path(frames[0].path)

    with tempfile.TemporaryDirectory(prefix="resolve-pilot-match-") as tmp:
        folders = [Path(tmp) / "shot", Path(tmp) / "reference"]
        for folder in folders:
            folder.mkdir()
        a, b = still(shot, at_seconds, str(folders[0])), still(reference, reference_at_seconds, str(folders[1]))
        m = color_match.match(a, b, strength)
        header: dict[str, Any] = {
            "ok": True, "slope": m.slope, "offset": m.offset,
            "difference_before": m.distance_before, "difference_after": m.distance_after}
        if m.limited:
            header["warning"] = ("The shots are too far apart for a primary correction, so it was limited. "
                                 "Compare two frames of the same place, or grade by eye.")
        if make_lut:
            target = _reserve(state_dir("luts") / f"{re.sub(r'[^A-Za-z0-9_-]+', '_', shot.stem) or 'shot'}_match.cube")
            target.write_text(color_match.cube(m, f"{shot.stem} matched to {reference.stem}"), encoding="utf-8")
            header["lut_path"] = str(target)
        sheet = color_match.comparison(a, b, m, Path(tmp) / "comparison.jpg")
        return _content(header, "reference | shot | corrected", sheet)


@tool(WRITE_FILES, title="Make proxies")
def make_proxies(
    paths: Annotated[list[str], Field(min_length=1, max_length=500, description="Video files, or folders of them.")],
    height: Annotated[int, Field(ge=240, le=2160)] = 720,
    codec: Annotated[Literal["prores", "h264"], Field(description=(
        "prores plays most smoothly; h264 is smaller."))] = "prores",
    wait_seconds: JobWait = 45.0,
) -> dict[str, Any]:
    """Small copies of heavy footage (4K, H.265) for smooth editing, in a `Proxy` folder beside it.

    Same name, length, frame rate and timecode as the originals. In Resolve: select the clips
    in the media pool, right-click > Link Proxy Media. Proxies that are already there
    are kept. Renders still use the originals.
    """
    files: list[Path] = []
    for raw in paths:
        p = Path(raw).expanduser().resolve()
        if p.is_dir():
            files += sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in _MEDIA_SUFFIXES
                            and not f.name.startswith("."))
        else:
            files.append(_source(raw))
    files = list(dict.fromkeys(files))
    if not files:
        raise ValueError("No video files there.")
    key = "proxies-" + hashlib.sha1(json.dumps([[str(f) for f in files], height, codec]).encode()).hexdigest()[:14]

    def work(report):
        made, kept, failed = [], [], []
        taken: set[Path] = set()
        for n, src in enumerate(files):
            report(n, len(files))
            out = src.parent / "Proxy" / f"{src.stem}.mov"
            if out in taken:   # clip.mp4 and clip.mov in one folder
                failed.append({"path": str(src), "error": "another file with this name already has the proxy"})
                continue
            taken.add(out)
            if out.is_file() and out.stat().st_mtime >= src.stat().st_mtime:
                kept.append(str(out))
                continue
            tmp = out.with_name(f".{out.stem}.{uuid.uuid4().hex[:6]}.mov")
            try:
                out.parent.mkdir(exist_ok=True)
                finishing.proxy(src, tmp, height, codec)
                tmp.replace(out)
                made.append(str(out))
            except Exception as e:   # one unreadable file does not stop the rest
                tmp.unlink(missing_ok=True)
                failed.append({"path": str(src), "error": _explain(e)})
        return {"ok": not failed, "made": made, "already_there": kept, "failed": failed}

    job = _jobs.run(key, work, wait_seconds)
    if job["status"] == "running":
        return {**_job_running(job, "making proxies", "make_proxies"), "progress": job["progress"]}
    return {"status": "done", **job["result"]}


@tool(WRITE_FILES, title="Convert or shift subtitles")
def convert_subtitles(
    path: Annotated[str, Field(description="An .srt or .vtt file.")],
    to: Annotated[Literal["srt", "vtt", "txt"], Field(description="txt: the text alone.")] = "srt",
    shift_seconds: Annotated[float, Field(description="Move every subtitle; negative is earlier.")] = 0.0,
    from_fps: Annotated[float | None, Field(gt=0, description=(
        "With to_fps: subtitles made for a video at this rate, now played at to_fps."))] = None,
    to_fps: Annotated[float | None, Field(gt=0)] = None,
    max_chars_per_line: Annotated[int, Field(ge=0, description="Wrap lines; 0 keeps them.")] = 0,
    out_path: OutPath = None,
    overwrite: Overwrite = False,
) -> dict[str, Any]:
    """Convert a finished subtitle file between SRT and WebVTT, move it, or fit it to another
    frame rate. Overlapping subtitles are cut to the next one's start.

    `too_fast` numbers the ones shown too briefly to read. add_subtitles puts an SRT on the
    timeline.
    """
    if (from_fps is None) != (to_fps is None):
        raise ValueError("Give both from_fps and to_fps, or neither.")
    src = _source(path)
    cues, dropped = subtitles.retime(subtitles.read(src), shift_seconds, from_fps / to_fps if from_fps else 1.0)
    if not cues:
        raise ValueError("shift_seconds moves every subtitle before the start.")
    cues, fixed = subtitles.untangle(cues)
    if max_chars_per_line:
        cues = srt_export.wrap_cues(cues, max_chars_per_line)
    if out_path:
        target, reserved = _explicit_output(out_path, overwrite), False
        if target.resolve() == src:
            raise ValueError("out_path is the source; convert_subtitles never writes over it.")
        target.parent.mkdir(parents=True, exist_ok=True)
    else:
        target, reserved = _default_output(str(src), src.stem, f".{to}"), True

    def save(where: Path) -> Path:
        where.write_text(subtitles.write(cues, to), encoding="utf-8")
        return where

    _write_reserved(target, reserved, save)
    return {"ok": True, "path": str(target), "subtitles": len(cues), "dropped_before_start": dropped,
            "overlaps_fixed": fixed, "too_fast": subtitles.too_fast(cues)[:50],
            "first": round(cues[0].start, 3), "last": round(cues[-1].end, 3)}


_SHORTS: dict[str, dict[str, Any]] = {}   # finished make_shorts jobs, so a repeat is not a new file


@tool(WRITE_FILES, title="Make finished Shorts")
def make_shorts(
    transcript_id: Annotated[str | None, Field(description="From transcribe_audio, with make.")] = None,
    make: Annotated[list[ShortIn] | None, Field(min_length=1, max_length=20, description=(
        "The stretches to make, as in find_shorts."))] = None,
    plan_ids: Annotated[list[str] | None, Field(min_length=1, max_length=20, description=(
        "Instead: plans from find_shorts or plan_from_transcript, e.g. after edit_plan."))] = None,
    mode: Annotated[Literal["blur", "crop"], Field(description=(
        "As in fill_frame. blur: the whole picture over a blurred copy. crop: cut to fill."))] = "blur",
    position: Annotated[float, Field(ge=0, le=1, description=(
        "crop: which part to keep, 0 left, 0.5 middle, 1 right."))] = 0.5,
    captions_style: Annotated[Literal["color", "box", "none"], Field(description=(
        "How the spoken word is lit, as in make_word_captions."))] = "color",
    max_words: Annotated[int, Field(ge=1, le=12, description="Words on screen at once.")] = 4,
    uppercase: bool = False,
    music_path: Annotated[str | None, Field(description="Music to lay under it, quieter while someone speaks.")] = None,
    max_pause_seconds: Annotated[float | None, Field(ge=0, le=10, description=(
        "With make: shorten longer pauses to this. null leaves them."))] = 0.5,
    target: Literal["shorts", "reels", "tiktok"] = "shorts",
    out_dir: Annotated[str | None, Field(description="Default: a Shorts folder beside the source.")] = None,
    wait_seconds: JobWait = 45.0,
) -> dict[str, Any]:
    """Finished vertical videos from a long talk in one call: cut, 1080x1920, word-by-word captions,
    -14 LUFS, checked for upload. Needs no Resolve. Choose the stretches with find_shorts first.

    Each Short comes with `path`, `plan_id` and what check_delivery found; one that fails
    does not stop the others (`error`). Takes a few times as long as the Shorts play: on
    status='running' call again with the same arguments. Look at each with read_video
    or grab_frames before calling it done. For crop, set position so the speaker stays in;
    Shorts that need another position go in a call of their own. To change a cut, edit_plan
    its plan_id and pass plan_ids. To finish one in Resolve instead, see the
    resolve-shorts guide.
    """
    if (make is None) == (plan_ids is None) or (make is None) != (transcript_id is None):
        raise ValueError("Pass transcript_id with make, or plan_ids alone.")
    music = _source(music_path) if music_path else None
    if music:
        _need_audio(music)
    if plan_ids:
        chosen = [(pid, store.load_plan(pid)) for pid in dict.fromkeys(plan_ids)]
        for pid, plan in chosen:
            if errors := roughcut.validate_plan(plan)["errors"]:
                raise ValueError(f"Fix the errors of {pid} first (edit_plan): " + "; ".join(errors))
    else:
        data = transcripts.require_transcript(transcript_id)
        chosen = [(None, plan) for plan, _ in _cut_shorts(data, make, max_pause_seconds)]
    for _, plan in chosen:
        shorts_video.refuse(plan)
    key = "shorts-" + hashlib.sha1(repr([
        [(pid, plan.to_dict()) for pid, plan in chosen], mode, position, captions_style, max_words, uppercase,
        str(music), target, out_dir]).encode()).hexdigest()[:14]
    done = _SHORTS.get(key)
    if done is not None and not _jobs.is_running(key) and all(Path(s["path"]).is_file() for s in done["shorts"]):
        return {"status": "done", **done}

    def one(pid: str, plan: roughcut.RoughCutPlan) -> dict[str, Any]:
        said, style = None, None
        if captions_style != "none":
            said = _spoken_words(pid, None, [])
            w, h = finishing.FRAMES[shorts_video.ASPECT]
            style = word_captions.Style(
                width=w, height=h, fps=plan.fps, style=captions_style, max_words=max_words, uppercase=uppercase,
                highlight=(1.0, 0.85, 0.0) if captions_style == "color" else (0.95, 0.35, 0.2),
                language=said["language"])
        folder = Path(out_dir).expanduser() if out_dir else Path(plan.clips[0].source_path).parent / "Shorts"
        if not out_dir and not os.access(folder if folder.is_dir() else folder.parent, os.W_OK):
            folder = state_dir("exports")
        slug = re.sub(r"[^\w\-]+", "_", plan.title).strip("_") or "short"
        final = _write_reserved(_reserve(folder / f"{slug}.mp4"), True, lambda p: shorts_video.render(
            plan, p, said and said["pieces"], said["until"] if said else 0.0, style, mode, position, music, target))
        if said and said["warnings"]:
            final["caption_warnings"] = said["warnings"]
        return final

    def work(report) -> dict[str, Any]:
        rows, failure = [], None
        for n, (pid, plan) in enumerate(chosen):
            report(n, len(chosen))
            pid = pid or store.save_plan(plan)
            row: dict[str, Any] = {"title": plan.title, "plan_id": pid}
            try:
                row.update(one(pid, plan))
            except Exception as e:   # one bad Short does not take the others with it
                failure, row["error"] = e, _explain(e)
            rows.append(row)
        made = sum("path" in r for r in rows)
        if not made:
            raise failure
        result = {"ok": made == len(rows), "made": made, "shorts": rows, "next_step": (
            "Look at each with read_video(path) or grab_frames(path), then show the user the files.")}
        if result["ok"]:
            _SHORTS[key] = result
        return result

    job = _jobs.run(key, work, wait_seconds)
    if job["status"] == "running":
        finished, total = job["progress"] or [0, len(chosen)]
        return {**_job_running(job, "making the Shorts", "make_shorts"), "finished": finished, "shorts": total}
    return {"status": "done", **job["result"]}


@tool(READ, title="Check a finished video before upload")
def check_delivery(
    path: Annotated[str, Field(description="The rendered file.")],
    target: Literal["youtube", "shorts", "reels", "tiktok"] = "youtube",
    wait_seconds: JobWait = 45.0,
) -> dict[str, Any]:
    """Check a rendered video before it is uploaded: shape, size, codec, length, loudness, true
    peak, silence, black at the start or end, sound and picture of different lengths.

    `ready` is false only for real problems; `warnings` are worth a look. Each entry says
    what was found and how to fix it. Platform limits are as known in 2026-10.
    """
    src = _source(path)
    job = _analysis_job("delivery", str(src), [target], lambda: delivery.check(src, target),
                        lambda r: r, lambda r: r, wait_seconds)
    if job["status"] == "running":
        return _job_running(job, "checking", "check_delivery")
    return {"status": "done", **job["result"]}


def _hdr_sources(plan: roughcut.RoughCutPlan) -> dict[str, int]:
    """How many of the plan's source files are HDR, by kind ("hlg" / "pq")."""
    kinds: dict[str, int] = {}
    for path in dict.fromkeys(c.source_path for c in plan.clips):
        info = analyzers.probe_media_cached(path)
        if info and info.hdr:
            kinds[info.hdr] = kinds.get(info.hdr, 0) + 1
    return kinds


@tool(DESTRUCTIVE, title="Export FCPXML")
def export_fcpxml(plan_id: str, out_path: OutPath = None, overwrite: Overwrite = False) -> dict[str, Any]:
    """Write a stored plan as FCPXML 1.10 (Resolve Free & Studio: File > Import > Timeline).

    Refuses plans with errors. Afterwards call import_timeline(path) to load it into Resolve
    directly when the bridge or Studio API is available. Sources turned in the plan arrive
    turned and zoomed to fit (`turned_clips`).
    """
    plan = store.load_plan(plan_id)
    report = roughcut.validate_plan(plan)
    if report["errors"]:
        raise ValueError("Fix these plan errors first (edit_plan): " + "; ".join(report["errors"]))
    spec = roughcut.plan_to_timeline_spec(plan)
    if out_path:
        target, reserved = _explicit_output(out_path, overwrite), False
    else:
        target, reserved = _default_output(plan.clips[0].source_path, plan.title, ".fcpxml"), True
    final = _write_reserved(target, reserved, lambda t: fcpxml_export.write_fcpxml(spec, t))
    warnings = list(report["warnings"])
    turned = sum(1 for c in plan.clips if plan.source_turns.get(c.source_path))
    hdr = _hdr_sources(plan)
    next_step = (f"import_timeline(path={str(final)!r}, plan_id={plan_id!r}) or, without a live "
                 "channel, tell the user: File > Import > Timeline.")
    if hdr.get("hlg"):
        next_step += (f" {hdr['hlg']} source(s) are phone HDR (HLG) and look pale in a project without "
                      "colour management: after the import, apply_lut(lut_path='hlg-to-rec709').")
    if hdr.get("pq"):
        warnings.append(f"{hdr['pq']} source(s) are HDR10 (PQ); there is no built-in conversion for "
                        "them, so they need Resolve's colour management or a grade")
    return {
        "path": str(final),
        "clip_count": len(plan.clips),
        "total_seconds": _r(plan.total_seconds),
        "warnings": warnings,
        **({"turned_clips": turned} if turned else {}),
        **({"hdr_sources": hdr} if hdr else {}),
        "next_step": next_step,
    }


def _srt_result(cues: list[srt_export.SrtCue], target: Path, reserved: bool) -> dict[str, Any]:
    final = _write_reserved(target, reserved, lambda t: srt_export.write_srt(cues, t))
    durations = [c.end - c.start for c in cues] or [0.0]
    return {
        "path": str(final),
        "cue_count": len(cues),
        "average_cue_seconds": _r(sum(durations) / len(durations), 2),
        "longest_cue_seconds": _r(max(durations), 2),
    }


def _export_plan_srt(plan_id: str, transcript_ids: list[str], out_path: str | None, overwrite: bool,
                     max_chars_per_line: int, max_lines: int) -> dict[str, Any]:
    """Captions for a plan's timeline: every clip's words, moved to where the clip plays."""
    plan = store.load_plan(plan_id)
    errors = roughcut.validate_plan(plan)["errors"]
    if errors:
        raise ValueError("Fix these plan errors first (edit_plan): " + "; ".join(errors))
    cues, report, warnings = _plan_cues(plan, transcript_ids, max_chars_per_line, max_lines)
    missing = report["clips_without_transcript"]
    if len(missing) == len(plan.clips):
        raise ValueError(
            "No clip of this plan has a transcript. Run transcribe_audio on the sources and pass "
            "transcript_ids. " + " ".join(warnings))
    if not cues:
        raise ValueError("Nothing is said in the kept ranges of this plan; there are no captions to write.")
    if out_path:
        target, reserved = _explicit_output(out_path, overwrite), False
    else:
        target, reserved = _default_output(plan.clips[0].source_path, plan.title, ".srt"), True
    out = _srt_result(cues, target, reserved)
    out.update(timed_to_plan=plan_id, timeline_seconds=_r(plan.total_seconds), warnings=warnings)
    if missing:
        out["clips_without_transcript"] = missing
    return out


def _plan_transcripts(plan: roughcut.RoughCutPlan,
                      transcript_ids: list[str]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """(stored transcript per source of the plan, warnings)."""
    warnings: list[str] = []
    by_source: dict[str, dict[str, Any]] = {}
    for path, tid in plan.transcript_ids.items():
        data = transcripts.load_transcript(tid)
        if data is None:
            warnings.append(f"transcript {tid} of {Path(path).name} is no longer stored; "
                            "run transcribe_audio on it again")
        else:
            by_source[captions.source_key(path)] = data
    for tid in transcript_ids:  # explicit ones win over what the plan remembers
        data = transcripts.require_transcript(tid)
        by_source[captions.source_key(data["source_path"])] = data
    return by_source, warnings


def _no_transcript_warning(plan: roughcut.RoughCutPlan, missing: list[int]) -> str:
    names = sorted({Path(plan.clips[i].source_path).name for i in missing})
    return (f"{len(missing)} clip(s) have no transcript and get no captions "
            f"({', '.join(names)}); transcribe_audio them and pass transcript_ids")


def _plan_cues(plan: roughcut.RoughCutPlan, transcript_ids: list[str], max_chars_per_line: int = 42,
               max_lines: int = 2) -> tuple[list[srt_export.SrtCue], dict[str, Any], list[str]]:
    """(captions on the plan's timeline, captions.plan_captions report, warnings)."""
    by_source, warnings = _plan_transcripts(plan, transcript_ids)
    cues, report = captions.plan_captions(
        plan, {k: transcripts.transcript_segments(d) for k, d in by_source.items()},
        max_chars_per_line=max_chars_per_line, max_lines=max_lines)
    missing = report["clips_without_transcript"]
    if 0 < len(missing) < len(plan.clips):
        warnings.append(_no_transcript_warning(plan, missing))
    if cues and not report["word_level"]:
        warnings.append("a transcript has no word timings, so its captions move per segment "
                        "and cuts inside a segment are not followed; transcribe_audio again "
                        "(word_timestamps=true)")
    return cues, report, warnings


@tool(DESTRUCTIVE, title="Export SRT")
def export_srt(
    transcript_id: Annotated[str | None, Field(description="From transcribe_audio.")] = None,
    segments: Annotated[list[SegmentIn] | None, Field(description="Inline cues instead, e.g. a translation you wrote.")] = None,
    out_path: Annotated[str | None, Field(description=(
        "Where to write. Default: next to the source as <source>.<language>.srt (<plan title>.srt "
        "with plan_id), numbered so it never replaces a file. Required with inline segments."))] = None,
    overwrite: Overwrite = False,
    max_chars_per_line: Annotated[int, Field(ge=0, description="Wrap lines; 0 disables. 42 broadcast, ~32 vertical video.")] = 42,
    max_lines: Annotated[int, Field(ge=1, le=3)] = 2,
    plan_id: Annotated[str | None, Field(description=(
        "Captions timed to this plan's timeline: they follow its cut."))] = None,
    transcript_ids: Annotated[list[str] | None, Field(description=(
        "With plan_id: transcripts of its sources, for plans not made by plan_from_transcript."))] = None,
) -> dict[str, Any]:
    """Write subtitles as SRT; long cues are wrapped and split into readable chunks.

    After a rough cut pass plan_id: each caption moves with the clip it is spoken in, on
    the same frame positions export_fcpxml writes, and edit_plan changes are followed (export
    again after editing). Without plan_id the captions keep the source's own times. Read
    `warnings`. Zero-length cues are dropped. Import in Resolve with add_subtitles, by
    dragging the .srt onto the timeline or File > Import > Subtitle.
    """
    if plan_id:
        if segments:
            raise ValueError("plan_id works from transcripts; pass transcript_ids, not inline segments.")
        ids = list(transcript_ids or []) + ([transcript_id] if transcript_id else [])
        return _export_plan_srt(plan_id, ids, out_path, overwrite, max_chars_per_line, max_lines)
    if transcript_ids:
        raise ValueError("transcript_ids goes with plan_id; without a plan pass one transcript_id.")
    target: Path | None = None
    reserved = False
    if transcript_id:
        data = transcripts.require_transcript(transcript_id)
        raw = [srt_export.SrtCue(float(s["start"]), float(s["end"]), str(s["text"]))
               for s in data["segments"]]
        if not out_path:
            src = Path(data["source_path"])
            lang = f".{data['language']}" if data.get("language") else ""
            target, reserved = _reserve(src.with_name(f"{src.stem}{lang}.srt")), True
    elif segments:
        raw = [srt_export.SrtCue(s.start, s.end, s.text) for s in segments]
        if not out_path:
            raise ValueError("out_path is required with inline segments.")
    else:
        raise ValueError("Pass transcript_id or segments.")
    if target is None:
        target = _explicit_output(out_path, overwrite)
    kept = [c for c in raw if c.end > c.start]
    cues = srt_export.wrap_cues(kept, max_chars_per_line=max_chars_per_line, max_lines=max_lines)
    out = _srt_result(cues, target, reserved)
    if len(kept) < len(raw):
        out["dropped_zero_length_cues"] = len(raw) - len(kept)
    return out


def _preview_key(plan: roughcut.RoughCutPlan, height: int, cues: list[srt_export.SrtCue]) -> str:
    """Changes when the plan, its captions or a source file does."""
    files = []
    for path in sorted({c.source_path for c in plan.clips} | ({plan.audio_bed.source_path} if plan.audio_bed else set())):
        try:
            st = Path(path).expanduser().stat()
            files.append([path, st.st_size, int(st.st_mtime)])
        except OSError:
            files.append([path, None, None])
    blob = json.dumps([preview_export.RENDER_VERSION, plan.to_dict(), height,
                       [[c.start, c.end, c.text] for c in cues], files], sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def _render_and_review(plan: roughcut.RoughCutPlan, target: Path, height: int,
                       cues: list[srt_export.SrtCue], report) -> dict[str, Any]:
    out = preview_export.render(plan, target, height=height, cues=cues, on_progress=report)
    lay = fcpxml_export.layout(roughcut.plan_to_timeline_spec(plan))
    starts = [b * out["seconds"] / out["frames"] for b in lay.bounds]
    infos = {c.source_path: analyzers.probe_media_cached(c.source_path) for c in plan.clips}
    issues = review.plan_issues(plan, starts, infos) + review.caption_issues(cues, starts)
    not_checked = []
    try:
        spans, meta = analyzers.analyze_quality(out["path"])
        issues += review.quality_issues(spans, starts, out["seconds"])
        if meta["detectors_skipped"]:
            not_checked.append("this ffmpeg lacks: " + ", ".join(map(str, meta["detectors_skipped"])))
    except Exception as e:  # the preview exists; say what could not be looked at
        not_checked.append(f"silence / black / frozen picture: {e}")
    try:
        issues += review.cut_issues(plan, starts, speech_levels.voice_levels(out["path"]))
    except Exception as e:
        not_checked.append(f"sound at the cuts: {e}")
    out.update(review.summarize(issues), not_checked=not_checked, cuts=len(review.real_cuts(plan)))
    return out


@tool(WRITE_FILES, title="Render and check a preview")
def render_preview(
    plan_id: str,
    height: Annotated[int, Field(ge=90, le=1080, description="Preview height in pixels (never above the plan's).")] = 540,
    transcript_ids: Annotated[list[str] | None, Field(description=(
        "Transcripts of the plan's sources for captions, when the plan does not know them (see export_srt)."))] = None,
    wait_seconds: Annotated[float, Field(ge=0, le=600, description=(
        "How long to wait; on `status: running` call again with the same arguments."))] = 45.0,
    refresh: Annotated[bool, Field(description="Render again even if this plan's preview is up to date.")] = False,
) -> dict[str, Any]:
    """Watch a plan without Resolve: render it to a small MP4 and check it automatically.

    The preview has exactly the timeline's frames, so its times are timeline times:
    look at any moment with grab_frames(path, at_seconds=[...]) or read_video(path), and
    give `path` to the user to watch. Captions ride along as a subtitle track when the
    plan's transcripts are known. `issues` lists what to look at or listen to, each with
    its clip and timeline second: flash_clip, cut_in_sound (no dip to cut in: a clipped
    syllable or a click), level_jump, silence, black_picture, frozen_picture,
    fast_caption, rotated_source. They are candidates, not verdicts: check them, fix the
    plan with edit_plan and render again (one file per plan, replaced). `not_shown` says
    what the preview leaves out (dissolves, fades); `not_checked` what could not be
    measured.
    """
    plan = store.load_plan(plan_id)
    validation = roughcut.validate_plan(plan)
    if validation["errors"]:
        raise ValueError("Fix these plan errors first (edit_plan): " + "; ".join(validation["errors"]))
    cues, _, caption_warnings = _plan_cues(plan, list(transcript_ids or []))
    key = _preview_key(plan, height, cues)
    target = state_dir("previews") / f"{plan_id}.mp4"
    note = target.with_suffix(".json")

    def finish(result: dict[str, Any], cached: bool) -> dict[str, Any]:
        return {"status": "done", "cached": cached, **result,
                "seconds": _r(result["seconds"]), "plan_warnings": validation["warnings"],
                "caption_warnings": caption_warnings,
                "next_step": "Look at the issues with grab_frames(path, at_seconds=[...]) or "
                             "read_video(path); fix with edit_plan and render again. When it is "
                             "right: export_fcpxml(plan_id)."}

    if not refresh and target.is_file():
        try:
            saved = json.loads(note.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        if saved.get("key") == key:
            return finish(saved["result"], cached=True)

    def work(report) -> dict[str, Any]:
        result = _render_and_review(plan, target, height, cues, report)
        tmp = note.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"key": key, "result": result}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(note)
        return result

    job = _jobs.run(f"preview-{plan_id}-{key}-{refresh}", work, wait_seconds)
    if job["status"] == "running":
        done, total = job["progress"] or [0, len(plan.clips)]
        return {"status": "running", "job_id": job["job_id"], "elapsed_seconds": job["elapsed_seconds"],
                "pieces_done": done, "pieces": total,
                "next_step": "Call render_preview again with the same arguments."}
    return finish(job["result"], cached=False)


# ────────────────────────────────────────────────────────────────────────────
# Acting on Resolve (auto-routed: Studio API → live bridge → Console window → paste-able Lua)
# ────────────────────────────────────────────────────────────────────────────

Channel = Literal["auto", "studio", "bridge", "console", "manual"]


def _studio():
    from resolve_pilot.studio_api import actions
    return actions


@tool(READ, title="Inspect a Fusion composition")
def inspect_fusion(
    index: Annotated[int, Field(ge=0, description="Zero-based clip index from get_resolve_state.")],
    track: Annotated[int, Field(ge=1, description="Video track (V1 = 1).")] = 1,
    comp_index: Annotated[int | None, Field(ge=1, description="One-based if several.")] = None,
    fusion_tool: Annotated[str | None, Field(min_length=1, description="Exact node name.")] = None,
    input: Annotated[str | None, Field(min_length=1, description="Exact input ID.")] = None,
    include_values: bool = False,
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=50)] = 20,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Read Fusion nodes on a timeline clip, then pass fusion_tool for inputs and drivers.

    Follow next_offset to page. Set include_values on a node for static numbers, points and
    short captions. Treat connected, keyed, expression and unknown inputs as already in use.
    """
    return control.perform(
        lua_lib.snippet_inspect_fusion(index, track, comp_index, fusion_tool, input,
                                       include_values, offset, limit),
        None, channel)


@tool(READ, title="Get Resolve state")
def get_resolve_state(
    include_clips: bool = False,
    track_type: Literal["video", "audio", "subtitle"] = "video",
    track_index: Annotated[int, Field(ge=1)] = 1,
    include_markers: bool = False,
    channel: Channel = "auto",
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=1000)] = 200,
) -> dict[str, Any]:
    """Read project and timeline. For clips on one track follow next_offset until truncated is false.

    Use it to read the timeline fps before frame math and to verify every change you make.
    """
    args = dict(include_clips=include_clips, track_type=track_type, track_index=track_index,
                include_markers=include_markers, offset=offset, max_clips=limit)
    if control.choose_channel(channel) == "manual":
        return {
            "channel": "manual",
            "connected": False,
            "lua_code": lua_lib.snippet_dump_project_info(),
            "instructions": control.PASTE_INSTRUCTIONS,
            "note": "Not connected to Resolve. Ask the user to paste this and read you the Console "
                    "output, or set up the live bridge with setup_bridge.",
        }
    return control.perform(lua_lib.snippet_get_state(**args),
                           lambda: _studio().resolve_state(**args), channel)


@tool(EDIT_RESOLVE, title="Import timeline")
def import_timeline(
    path: Annotated[str, Field(description="FCPXML (e.g. from export_fcpxml), EDL, AAF, DRT or OTIO file.")],
    timeline_name: Annotated[str | None, Field(description="Must not clash with an existing timeline.")] = None,
    import_source_clips: Annotated[bool, Field(description="Also add the source media to the media pool.")] = True,
    channel: Channel = "auto",
    plan_id: Annotated[str | None, Field(description=(
        "The plan the file was exported from: the imported timeline is compared with it."))] = None,
) -> dict[str, Any]:
    """Import a timeline file into the open project and make it the current timeline. With
    plan_id, stop if `plan_check.ok` is false: the timeline is not the plan.

    With plan_id the clips are read back and compared with the plan (`plan_check`): the
    count, every clip's frames, its source file and in-point, and the turns. `ok: false`
    there lists what differs (`positions_off`, `sources_off`, `turns_off`, `frame_rate`);
    do not go on as if the timeline were the plan. Needs a live channel.
    """
    full = str(Path(path).expanduser().resolve())
    if not Path(full).exists():
        raise FileNotFoundError(full)
    plan = store.load_plan(plan_id) if plan_id else None   # a wrong id fails before anything is imported
    check = plan is not None
    out = control.perform(
        lua_lib.snippet_import_timeline(full, timeline_name, import_source_clips, check),
        lambda: _studio().import_timeline(full, timeline_name, import_source_clips, check),
        channel,
        timeout=180.0,
    )
    if plan is not None:
        if out.get("channel") == "manual":
            out["plan_check"] = None
            out["note"] += (" The timeline cannot be compared with the plan without a live "
                            "connection; verify it with get_resolve_state(include_clips=true).")
        elif out.get("ok"):
            out["plan_check"] = timeline_check.check(plan, out.pop("clips", None), out.pop("fps", None))
    return out


def _existing_file(path: str) -> str:
    full = Path(path).expanduser().resolve()
    if not full.is_file():
        raise FileNotFoundError(str(full))
    return str(full)


@tool(_hints(read_only=False, idempotent=True), title="Import media")
def import_media(
    paths: Annotated[list[str], Field(min_length=1, max_length=200, description="Absolute media file paths.")],
    bin: Annotated[str | None, Field(description=(
        "Bin to import into, e.g. 'B-roll' or 'B-roll/Day 1' below the root bin; created when "
        "missing. Omit for the current bin."))] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Add media files to the open project's media pool, without a timeline.

    Files already in that bin (same File Path) are reused, not imported twice. Each item
    comes back with its media pool name and `media_pool_id` (use it in append_clips) and
    `already_in_pool`. append_clips imports by itself, so call this only to organize
    bins or check what Resolve accepts.
    """
    full = [_existing_file(p) for p in paths]
    rows_bin = lua_lib.normalize_bin(bin)
    return control.perform(lua_lib.snippet_import_media(full, rows_bin),
                           lambda: _studio().import_media(full, rows_bin),
                           channel, timeout=45.0 + 5.0 * len(full))


MediaPoolIds = Annotated[list[str] | None, Field(min_length=1, max_length=1000, description=(
    "media_pool_id of the clips, from media_pool."))]


def _pool_rows(channel: str, **args: Any) -> dict[str, Any]:
    """The media pool's clips as media_pool.lua reads them, over a live channel."""
    out = control.perform(lua_lib.snippet_media_pool("read", **args), None, channel, timeout=55.0)
    if not out.get("ok"):
        raise ValueError(out.get("error") or "Resolve did not list the media pool")
    return out


def _pool_row(r: dict[str, Any]) -> dict[str, Any]:
    row = {"media_pool_id": r.get("id"), "name": r.get("name"), "bin": r.get("bin")}
    for key in ("path", "type", "used", "why", "metadata", "flags", "proxy"):
        if r.get(key) not in (None, []):
            row[key] = r[key]
    if r.get("frames") and r.get("fps"):
        row["seconds"] = _r(r["frames"] / r["fps"], 1)
    return row


@tool(READ, title="Media pool clips")
def media_pool(
    find: Annotated[Literal["all", "unused", "missing", "duplicates"], Field(description=(
        "unused: on no timeline. missing: the file is gone. duplicates: the same file twice, or "
        "a copy of it from another folder."))] = "all",
    bin: Annotated[str | None, Field(description="Only this bin and those below it, e.g. 'B-roll/Day 1'.")] = None,
    media_pool_ids: MediaPoolIds = None,
    query: Annotated[str | None, Field(description="Only names that contain this.")] = None,
    include_metadata: Annotated[bool, Field(description="Also metadata, flags and the linked proxy.")] = False,
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=500)] = 100,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """List the media pool's clips with bin, file and whether a timeline uses them, or find unused,
    missing and duplicate ones. Follow next_offset. Read `note` before calling a clip unused.

    Unused means on none of the project's timelines. Clips inside compound or multicam clips
    cannot be seen from outside; `note` says when there are any. Sound synced to a picture may
    also show as unused. Missing is checked on this machine's disks, so an unplugged drive
    counts; `missing_folders` shows which folders the files were in. Duplicates come in groups:
    "same file" is one file in the pool more than once, "copy" the same name, length and size
    in bytes from another place. Nothing is changed: edit_media_pool(action="move") puts what
    was found into a bin of its own.
    """
    if media_pool_ids is not None and bin is not None:
        raise ValueError("Choose clips by media_pool_ids or by bin, not both")
    if control.choose_channel(channel, studio_supported=False) == "manual":
        out = control.perform(lua_lib.snippet_media_pool("read", media_pool_ids, bin, print_rows=True),
                              None, "manual")
        out["note"] += (" It prints one line per clip (id | name | bin | use | status | file), up to 200. "
                        "find, query and include_metadata need a live connection.")
        return out
    # Without metadata first: it is read for the clips of the answer only.
    read = _pool_rows(channel, ids=media_pool_ids, bin=bin)
    rows = [r for r in read["clips"] if not query or query.casefold() in (r.get("name") or "").casefold()]
    out: dict[str, Any] = {"channel": read["channel"], "ok": True, "find": find, "in_scope": len(rows)}
    if find == "duplicates":
        found: list[Any] = pool.duplicates(rows)
    elif find == "missing":
        found = pool.missing(rows)
        folders: dict[str, int] = {}
        for r in found:
            folder = re.sub(r"[\\/][^\\/]*$", "", r["path"])
            folders[folder] = folders.get(folder, 0) + 1
        out["missing_folders"] = [{"folder": f, "clips": n} for f, n in sorted(folders.items())[:50]]
    elif find == "unused":
        # Timelines, compound clips and titles have no file; they are not footage.
        found = [r for r in rows if r.get("path") and not r.get("used")]
        notes = [f"{read['timelines']} timeline(s) were looked through."]
        if read.get("sealed"):
            notes.append(f"{read['sealed']} compound, multicam or Fusion clip(s) lie on them whose "
                         "contents cannot be seen: a clip used only inside one may be listed here.")
        out["note"] = " ".join(notes)
    else:
        found = rows
    page = found[offset:offset + limit]
    out["total"] = len(found)
    if offset + limit < len(found):
        out["next_offset"] = offset + limit
    shown = [r for g in page for r in g["clips"]] if find == "duplicates" else page
    if include_metadata and shown:
        ids = [r["id"] for r in shown if r.get("id")]
        more = {r["id"]: r for r in _pool_rows(channel, ids=ids, usage=False, metadata=[])["clips"]}
        for r in shown:
            r.update({k: more[r["id"]].get(k) for k in ("metadata", "flags", "proxy") if r.get("id") in more})
    if find == "duplicates":
        out["groups"] = [{"kind": g["kind"], "clips": [_pool_row(r) for r in g["clips"]]} for g in page]
    else:
        out["clips"] = [_pool_row(r) for r in page]
    return out


class MetadataValue(BaseModel):
    field: str = Field(min_length=1, description=(
        "Resolve's own field name, in English: Scene, Shot, Take, Keywords, Description, Comments, Camera #."))
    value: str = Field(description="Empty clears the field.")


@tool(EDIT_RESOLVE, title="Organize the media pool")
def edit_media_pool(
    action: Annotated[Literal["set", "move", "sort", "link_proxy", "unlink_proxy"], Field(description=(
        "set: metadata and flags. move: into bin. sort: into bins by date or camera. "
        "link_proxy: from proxy_path."))],
    media_pool_ids: MediaPoolIds = None,
    from_bin: Annotated[str | None, Field(description=(
        "Instead of ids: every clip in this bin and those below it. sort and link_proxy take the "
        "whole pool without either."))] = None,
    metadata: Annotated[list[MetadataValue] | None, Field(description="set: fields to write.")] = None,
    add_flags: Annotated[list[str] | None, Field(description="set: flag colors, e.g. ['Green'].")] = None,
    clear_flags: Annotated[bool, Field(description="set: take all flags off first.")] = False,
    bin: Annotated[str | None, Field(description=(
        "move: the target, e.g. 'Unused'. sort: the bin to make the new ones in (default: the root). "
        "Created when missing."))] = None,
    by: Annotated[list[Literal["date", "camera"]] | None, Field(max_length=2, description=(
        "sort: ['date'], ['camera'], or both for bins in bins, in that order."))] = None,
    proxy_path: Annotated[str | None, Field(description=(
        "link_proxy: a folder whose files carry the clips' names, or for one clip the proxy file."))] = None,
    preview: Annotated[bool, Field(description=(
        "sort, and link_proxy from a folder: only show what would happen. Pass false to do it."))] = True,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Write clip metadata and flags, put clips into bins, sort them by date or camera, link or
    unlink proxies. sort and folder proxies only show the plan until preview=false. No clip or
    file is deleted.

    Every clip is read back and comes with `ok`; set also returns what a field held `before`,
    move and sort the bin a clip came `from`, so a change can be taken back.

    sort uses the recording time and camera model in each file. A camera number or type set in
    Resolve ("Camera #", "Camera Type") goes before the model. Without a recording time
    the file's own date counts (`dated_by_file_time`): on copied files that is often the day of
    the copy, so check those. Timelines and compound clips stay where they are.

    link_proxy looks through the folder and those below it for files with the clip's name, also
    with "_proxy" at the end. A clip is left out and named under `unclear` when several fit or
    the length differs. It does not make proxy files.
    """
    if media_pool_ids is not None and from_bin is not None:
        raise ValueError("Choose clips by media_pool_ids or by from_bin, not both")
    chosen: dict[str, Any] = {"ids": media_pool_ids, "bin": from_bin}
    if action == "set":
        return control.perform(lua_lib.snippet_media_pool(
            "set", **chosen, metadata=[m.model_dump() for m in metadata or []], flags=add_flags,
            clear_flags=clear_flags), None, channel, timeout=55.0)
    if action == "unlink_proxy":
        return control.perform(lua_lib.snippet_media_pool("unlink_proxy", **chosen), None, channel, timeout=55.0)
    if action == "move":
        if not bin or (media_pool_ids is None and from_bin is None):
            raise ValueError("move needs bin, and media_pool_ids or from_bin")
        ids = media_pool_ids
        if ids is None:
            _needs_live(channel, "move with from_bin")
            ids = [r["id"] for r in _pool_rows(channel, **chosen, usage=False)["clips"]]
            if not ids:
                raise ValueError(f"The bin '{from_bin}' has no clips")
        return control.perform(lua_lib.snippet_media_pool("move", moves=[{"bin": bin, "ids": ids}]),
                               None, channel, timeout=55.0)

    if action == "link_proxy":
        if not proxy_path:
            raise ValueError("link_proxy needs proxy_path: a folder, or the proxy file of one clip")
        source = Path(proxy_path).expanduser().resolve()
        if not source.exists():
            raise FileNotFoundError(str(source))
        if source.is_file():
            if not media_pool_ids or len(media_pool_ids) != 1:
                raise ValueError("A single proxy file needs exactly one id in media_pool_ids")
            return control.perform(lua_lib.snippet_media_pool(
                "link_proxy", links=[{"id": media_pool_ids[0], "path": str(source)}]), None, channel)
        _needs_live(channel, "link_proxy from a folder")
        rows = _pool_rows(channel, **chosen, usage=False)["clips"]
        found = _pool_job(["proxy", str(source), preview], rows,
                          lambda report: pool.match_proxies(rows, source, lambda ps: pool.probe_all(ps, report)))
        if found.get("status") == "running":
            return found
        plan = {"unclear": found["unclear"][:50], "unclear_count": len(found["unclear"]),
                "unmatched": found["unmatched"][:50], "unmatched_count": len(found["unmatched"])}
        if preview or not found["links"]:
            return {"ok": True, "preview": True, "would_link": len(found["links"]), "links": found["links"][:50],
                    **plan, "next_step": "Call again with preview=false to link them." if found["links"]
                    else "No file fits a clip by name: nothing to link."}
        return {**control.perform(lua_lib.snippet_media_pool("link_proxy", links=found["links"]),
                                  None, channel, timeout=55.0), **plan}

    if not by:
        raise ValueError("sort needs by: ['date'], ['camera'] or both")
    _needs_live(channel, "sort")
    order, under = list(dict.fromkeys(by)), lua_lib.normalize_bin(bin)
    rows = _pool_rows(channel, **chosen, usage=False,
                      metadata=[*pool.CAMERA_FIELDS, *pool.DATE_FIELDS])["clips"]
    found = _pool_job(["sort", order, under, preview], rows, lambda report: pool.sort_plan(
        rows, order, under, pool.probe_all([r["path"] for r in rows if r.get("path")], report)))
    if found.get("status") == "running":
        return found
    moves, unsure = found["moves"], found["dated_by_file_time"]
    plan = {"bins": pool.bin_summary(moves), "already_there": found["already_there"],
            "without_file": found["without_file"], "dated_by_file_time": unsure[:20],
            "dated_by_file_time_count": len(unsure)}
    if preview or not moves:
        return {"ok": True, "preview": True, "would_move": sum(map(len, moves.values())), **plan,
                "next_step": "Show the user the bins, then call again with preview=false." if moves
                else "Every clip is already in its bin."}
    done = control.perform(lua_lib.snippet_media_pool(
        "move", moves=[{"bin": b, "ids": [r["id"] for r in rs]} for b, rs in moves.items()]),
        None, channel, timeout=55.0)
    return {**done, **plan}


def _needs_live(channel: str, what: str) -> None:
    if control.choose_channel(channel, studio_supported=False) == "manual":
        raise ValueError(f"{what} reads the media pool first, so it needs a live connection to "
                         "Resolve: see setup_bridge.")


def _pool_job(kind: list[Any], rows: list[dict[str, Any]], work) -> dict[str, Any]:
    """Looking into hundreds of files can take longer than a client waits for one call."""
    key = hashlib.sha1(json.dumps([kind, rows], sort_keys=True).encode()).hexdigest()[:14]
    job = _jobs.run(f"media-pool-{key}", work, 40.0)
    if job["status"] == "done":
        return job["result"]
    done, total = job["progress"] or [0, len(rows)]
    return {"status": "running", "files_done": done, "files": total, "elapsed_seconds": job["elapsed_seconds"],
            "next_step": "Still reading the files. Call edit_media_pool again with the same arguments."}


class ClipIn(BaseModel):
    source: str | None = Field(None, description=(
        "Absolute media file path. Imported into the current bin if it is not in the media pool yet."))
    media_pool_id: str | None = Field(None, description="media_pool_id from import_media, instead of source.")
    in_seconds: float = Field(0.0, ge=0, description="Source in point, seconds into the file.")
    out_seconds: float | None = Field(None, gt=0, description="Source out point (exclusive), seconds into the file.")
    duration_seconds: float | None = Field(None, gt=0, description="Instead of out_seconds. Omit both for 'to the end'.")
    track: int | None = Field(None, ge=1, description=(
        "Track number (V2/A2 = 2); missing tracks are added. Default: track 1."))
    media: Literal["both", "video", "audio"] = Field("both", description="Which part of the clip to use.")
    record_seconds: float | None = Field(None, ge=0, description=(
        "Timeline position (from the timeline start). Omit to append after the track's last clip."))

    @model_validator(mode="after")
    def _check(self) -> "ClipIn":
        if (self.source is None) == (self.media_pool_id is None):
            raise ValueError("give exactly one of source or media_pool_id")
        if self.out_seconds is not None and self.duration_seconds is not None:
            raise ValueError("give out_seconds or duration_seconds, not both")
        if self.out_seconds is not None and self.out_seconds <= self.in_seconds:
            raise ValueError("out_seconds must be after in_seconds")
        return self


@tool(EDIT_RESOLVE, title="Append clips / new timeline")
def append_clips(
    clips: Annotated[list[ClipIn] | None, Field(max_length=200, description=(
        "Source ranges in playback order, in SOURCE seconds."))] = None,
    timeline: Annotated[str | None, Field(description=(
        "Existing timeline to append to (made current). Default: the current timeline."))] = None,
    new_timeline: Annotated[str | None, Field(description=(
        "Create an empty timeline with this name first (refused if the name exists), make it "
        "current and append there. clips may be empty."))] = None,
    new_timeline_fps: Annotated[float | None, Field(gt=0, le=120, description=(
        "Frame rate for the new timeline; default: the project's. Read back in timeline.fps. "
        "If Resolve does not keep that rate, the call fails and nothing is appended."))] = None,
    close_gaps: Annotated[bool, Field(description=(
        "Clips placed with record_seconds one right after the other touch, whatever the frame "
        "rates round to; `moved_frames` counts from the asked place and can add up over many."))] = False,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Append source ranges to a timeline. Check placement warnings. Use add_subtitles for SRT files.

    Seconds are converted with the source clip's own fps (source range) and the timeline's
    fps (record position) inside Resolve. Returns the timeline items that actually landed
    (track, start/end seconds) plus `warnings` wherever Resolve did something other than
    asked; check them. Verify with get_resolve_state(include_clips=true) or timeline_frames.
    """
    rows = lua_lib.normalize_clips([
        {"path": _existing_file(c.source) if c.source else None, "media_pool_id": c.media_pool_id,
         "in_seconds": c.in_seconds, "out_seconds": c.out_seconds, "duration_seconds": c.duration_seconds,
         "track": c.track, "media": c.media, "record_seconds": c.record_seconds}
        for c in clips or []])
    code = lua_lib.snippet_append_clips(rows, timeline, new_timeline, new_timeline_fps, close_gaps)
    return control.perform(
        code, lambda: _studio().append_clips(rows, timeline, new_timeline, new_timeline_fps, close_gaps),
        channel, timeout=45.0 + 10.0 * len(rows))


@tool(DESTRUCTIVE, title="Remove clips")
def remove_clips(
    indices: Annotated[list[int], Field(min_length=1, description=(
        "0-based clip indices on the track, exactly as get_resolve_state(include_clips=true) lists "
        "them for the same track (transitions are not counted)."))],
    track_type: Literal["video", "audio"] = "video",
    track_index: Annotated[int, Field(ge=1)] = 1,
    names: Annotated[list[str] | None, Field(description=(
        "The clip names get_resolve_state showed at those indices. If any differs (the timeline "
        "changed), nothing is deleted. Strongly recommended."))] = None,
    ripple: Annotated[bool, Field(description="Close the gaps by moving later clips left.")] = False,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Delete clips from one track of the current timeline. Destructive: confirm with the
    user first. Read the track with get_resolve_state(include_clips=true) right before and
    pass `names` so a changed timeline cannot delete the wrong clips. Only this track is
    read back: whether Resolve also removes linked audio is not verified, so check the
    audio track afterwards.
    """
    code = lua_lib.snippet_remove_clips(indices, track_type, track_index, names, ripple)
    return control.perform(
        code, lambda: _studio().remove_clips(indices, track_type, track_index, names, ripple), channel)


class MarkerSpec(BaseModel):
    frame: int | None = Field(None, ge=0, description="Frame offset from the timeline start.")
    seconds: float | None = Field(None, ge=0, description=(
        "Time from the timeline start; converted with the timeline's real fps inside Resolve."))
    color: Literal[lua_lib.MARKER_COLORS] = "Blue"  # type: ignore[valid-type]
    name: str = ""
    note: str = ""
    duration: int = Field(1, ge=1, description="Length in frames.")

    @field_validator("color", mode="before")
    @classmethod
    def _color(cls, v: Any) -> Any:
        return lua_lib._validate_color(v) if isinstance(v, str) else v

    @model_validator(mode="after")
    def _position(self) -> "MarkerSpec":
        if (self.frame is None) == (self.seconds is None):
            raise ValueError("give exactly one of frame or seconds")
        return self


@tool(EDIT_RESOLVE, title="Add markers")
def add_markers(
    markers: Annotated[list[MarkerSpec], Field(min_length=1)],
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Add markers to the current timeline (beats, scene changes, review notes, chapters).

    Positions are offsets from the timeline start, in seconds or frames. A position that
    already has a marker is reported in `skipped_frames`.
    """
    rows = lua_lib.normalize_markers([m.model_dump() for m in markers])
    return control.perform(lua_lib.snippet_add_markers(rows),
                           lambda: _studio().add_markers_batch(rows), channel)


QUALITY_MARKER_COLORS = {"silence": "Blue", "black": "Cocoa", "freeze": "Lavender",
                         "loud": "Red", "quiet": "Sky"}


class QualitySpanIn(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    kind: QualityKind
    score: float = Field(1.0, ge=0, le=1)

    @model_validator(mode="after")
    def _ordered(self) -> "QualitySpanIn":
        if self.end < self.start:
            raise ValueError(f"span end ({self.end}) is before start ({self.start})")
        return self


def quality_markers(
    spans: list[Any], source_path: str, timeline_start_seconds: float = 0.0,
    source_in_seconds: float = 0.0, source_out_seconds: float | None = None,
) -> tuple[list[dict[str, Any]], int, str]:
    """Map media-relative spans onto the timeline as marker dicts.

    Returns (markers, spans outside the clip, owned customData prefix for this source).
    Each marker's customData is stable for the same source and span, and every marker
    for one source shares a prefix, so a re-run replaces exactly its own markers.
    """
    source = str(Path(source_path).expanduser().resolve())
    prefix = f"resolve-pilot:quality:{hashlib.sha1(source.encode()).hexdigest()[:8]}:"
    out_point = math.inf if source_out_seconds is None else source_out_seconds
    markers, outside = [], 0
    for s in spans:
        start, end = max(s.start, source_in_seconds), min(s.end, out_point)
        if end < start or (end == start and s.end > s.start):
            outside += 1
            continue
        digest = hashlib.sha1(json.dumps([s.kind, round(s.start, 3), round(s.end, 3)]).encode()).hexdigest()[:12]
        markers.append({
            "seconds": round(timeline_start_seconds + start - source_in_seconds, 3),
            "duration_seconds": max(end - start, 0.001),
            "color": QUALITY_MARKER_COLORS[s.kind],
            "name": s.kind.capitalize(),
            "note": f"{s.kind} {s.start:.2f}-{s.end:.2f}s in {Path(source).name} (score {s.score:.2f})",
            "custom_data": f"{prefix}{s.kind}:{digest}",
        })
    return _combine_same_frame(markers), outside, prefix


# Resolve keeps one marker per frame; spans that start within a frame of each other
# (at 24 fps or faster) become one marker instead of the second being skipped.
_SAME_FRAME_SECONDS = 0.04


def _combine_same_frame(markers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in sorted(markers, key=lambda m: m["seconds"]):
        if out and m["seconds"] - out[-1]["seconds"] < _SAME_FRAME_SECONDS:
            first = out[-1]
            first["name"] = f"{first['name']} + {m['name']}"
            first["note"] = f"{first['note']}; {m['note']}"
            first["duration_seconds"] = max(first["duration_seconds"], m["duration_seconds"])
        else:
            out.append(dict(m))
    return out


@tool(EDIT_RESOLVE, title="Add quality markers")
def add_quality_markers(
    path: Annotated[str, Field(description="The media file the spans come from.")],
    spans: Annotated[list[QualitySpanIn] | None, Field(description=(
        "Spans from analyze_quality (start, end, kind, score). Omit to analyze path now "
        "(long files answer status 'running': call again with the same arguments)."))] = None,
    kinds: Annotated[list[QualityKind] | None, Field(description="Only these kinds; omit for all.")] = None,
    min_seconds: Annotated[float, Field(ge=0, description="Skip spans shorter than this.")] = 0.5,
    timeline_start_seconds: Annotated[float, Field(ge=0, description=(
        "Where the clip starts on the timeline (start_seconds from get_resolve_state); "
        "0 when the timeline is just this file."))] = 0.0,
    source_in_seconds: Annotated[float, Field(ge=0, description=(
        "The clip's in-point inside the file (source_in_frame / fps)."))] = 0.0,
    source_out_seconds: Annotated[float | None, Field(gt=0, description=(
        "The clip's out-point inside the file; spans past it are skipped."))] = None,
    replace_previous: Annotated[bool, Field(description=(
        "Delete the quality markers this tool added earlier for the same file first, "
        "so re-running does not pile up duplicates. Never touches other markers."))] = True,
    max_markers: Annotated[int, Field(ge=1, le=500)] = 100,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Mark silence, black, frozen and loud/quiet stretches on the current timeline.

    Spans are media times; they are placed relative to where the clip sits on the
    timeline (timeline_start_seconds / source_in_seconds / source_out_seconds; read them
    with get_resolve_state(include_clips=true)). Colors: silence Blue, black Cocoa,
    freeze Lavender, loud Red, quiet Sky.
    """
    if spans is None:
        job = _quality_job(path, 30.0, 0.5, wait_seconds=ANALYSIS_WAIT)
        if job["status"] == "running":
            return _job_running(job, "analyzing quality", "add_quality_markers")
        found = _filter_quality_spans(job["result"][0], kinds, min_seconds)
    else:
        wanted = set(kinds or QUALITY_MARKER_COLORS)
        found = [s for s in spans if s.kind in wanted and s.end - s.start >= min_seconds]
    if source_out_seconds is not None and source_out_seconds <= source_in_seconds:
        raise ValueError("source_out_seconds must be after source_in_seconds.")
    found = sorted(found, key=lambda s: -(s.score * (s.end - s.start)))[:max_markers]
    found.sort(key=lambda s: s.start)
    markers, outside, prefix = quality_markers(found, path, timeline_start_seconds,
                                               source_in_seconds, source_out_seconds)
    if not markers:
        return {"ok": True, "added": 0, "spans_outside_clip": outside,
                "note": "No quality spans to mark (after kinds / min_seconds / clip range)."}
    rows = lua_lib.normalize_markers(markers)
    owned = prefix if replace_previous else None
    out = control.perform(lua_lib.snippet_add_markers(rows, owned),
                          lambda: _studio().add_markers_batch(rows, owned), channel)
    out["spans_outside_clip"] = outside
    return out


@tool(_hints(read_only=False, idempotent=True), title="Set clip color")
def set_clip_color(
    color: Literal[lua_lib.CLIP_COLORS],  # type: ignore[valid-type]
    track: Annotated[int, Field(ge=1, description="Video track number (V1 = 1).")] = 1,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Color-code every clip on a video track of the current timeline."""
    def studio():
        return {"ok": True, "colored": _studio().set_clip_color(track=track, color=color),
                "track": track, "color": color}
    return control.perform(lua_lib.snippet_set_clip_color(color, track), studio, channel)


_PROPERTY_HELP = (
    "Inspector values by key. Numbers: ZoomX, ZoomY (0-100, 1 = 100%), Pan, Tilt (pixels, "
    "documented range +-4x the timeline width/height), RotationAngle (-360..360), AnchorPointX, "
    "AnchorPointY, Pitch, Yaw (-1.5..1.5), CropLeft, CropRight, CropTop, CropBottom (pixels, >= 0), "
    "CropSoftness (-100..100), Distortion (-1..1), Opacity (0-100). Booleans: ZoomGang, FlipX, "
    "FlipY, CropRetain. Names (or the integer value): Scaling (use_project, crop, fit, fill, "
    "stretch), CompositeMode (normal, screen, multiply, add, overlay, ...), DynamicZoomEase "
    "(linear, in, out, in_and_out), RetimeProcess (use_project, nearest, frame_blend, "
    "optical_flow), MotionEstimation (use_project, standard_faster, ..., speed_warp_better), "
    "ResizeFilter (use_project, sharper, smoother, lanczos, ...).")


@tool(_hints(read_only=False, idempotent=True), title="Set clip properties")
def set_clip_properties(
    track_type: Literal["video", "audio"] = "video",
    track: Annotated[int, Field(ge=1, description="Track number (V1 = 1).")] = 1,
    indices: Annotated[list[Annotated[int, Field(ge=0)]] | None, Field(min_length=1, description=(
        "0-based clip indices as get_resolve_state(include_clips=true) lists them "
        "(transitions skipped). Omit for every clip on the track."))] = None,
    properties: Annotated[dict[str, Any] | None, Field(description=_PROPERTY_HELP)] = None,
    enabled: Annotated[bool | None, Field(description="Enable (true) or disable (false) the clips.")] = None,
    speed_percent: Annotated[float | None, Field(ge=-5000, le=5000, description=(
        "Clip speed, 100 = normal, negative = backwards, 0 = freeze frame. Faster makes the clip "
        "shorter (a gap follows); slower keeps its length and shows less of the source."))] = None,
    ripple: Annotated[bool, Field(description=(
        "With speed_percent: keep the whole part of the source and move everything after it, on "
        "every unlocked track. It cuts into music lying across: lock that track first (set_tracks)."))] = False,
    fade_in_seconds: Annotated[float | None, Field(ge=0, le=600, description=(
        "Fade from black (video) or silence (audio); 0 takes it off."))] = None,
    fade_out_seconds: Annotated[float | None, Field(ge=0, le=600)] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Change Inspector properties of timeline clips (zoom, position, rotation, crop, flip,
    opacity, composite mode, scaling), their speed and fades (Resolve 21.2+), and enable or
    disable them, with read-back: trust `ok` and `mismatched`, not the request.

    Each clip comes back as {index, name, requested, actual, ok, mismatched}: `ok` is what
    Resolve reports *after* the write (GetProperty / GetClipEnabled), not the setter's
    return value, which can be true for a value that did not stick (`contradicted`).
    9:16 reframe of 16:9 footage on a 1080x1920 timeline: properties={"Scaling": "fill"}
    fills the frame (crops the sides); then move the subject into view with Pan, or
    ZoomX/ZoomY above 1 to punch in. Pan's unit and sign are not verified yet: check the
    picture with timeline_frames and adjust. See get_workflow_guide('rough-cut').
    """
    args = dict(track_type=track_type, track=track, indices=indices, properties=properties,
                enabled=enabled)
    retime = dict(speed_percent=speed_percent, ripple=ripple, fade_in_seconds=fade_in_seconds,
                  fade_out_seconds=fade_out_seconds)
    plain = speed_percent is None and fade_in_seconds is None and fade_out_seconds is None
    return control.perform(lua_lib.snippet_set_clip_properties(**args, **retime),
                           (lambda: _studio().set_clip_properties(**args)) if plain else None, channel)


@tool(EDIT_RESOLVE, title="Set a transition")
def set_transition(
    index: Annotated[int, Field(ge=0, description=(
        "0-based clip index on the track, as get_resolve_state(include_clips=true) lists it."))],
    track: Annotated[int, Field(ge=1)] = 1,
    track_type: Literal["video", "audio"] = "video",
    at: Annotated[Literal["start", "end"], Field(description="Which edge of the clip.")] = "end",
    name: Annotated[str | None, Field(description=(
        "Default Cross Dissolve; audio: Cross Fade +3 dB. Also Dip To Color Dissolve, Smooth Cut, Push, "
        "Slide, the wipes and irises, or a name from list_fusion_templates(kind='transition')."))] = None,
    seconds: Annotated[float, Field(gt=0, le=60)] = 1.0,
    remove: Annotated[bool, Field(description="Take the transition off this edge instead.")] = False,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Put a transition on a cut, or at the open start or end of a clip, or take it off
    (Resolve 21.1+). The clips stay where they are; sound needs its own call.

    Both clips play during it, so they need spare source beyond the cut: `spare_seconds` says
    how much there is, `shortened_from` that it did not reach. Check with timeline_frames.
    """
    category = None
    if name and track_type == "video" and not remove:
        plain = {n.casefold() for n in lua_lib.SIMPLE_TRANSITIONS}
        found = next((t["name"] for t in fusion_templates.templates("transition")
                      if t["name"].casefold() == name.strip().casefold()), None)
        if found and name.strip().casefold() not in plain:
            name, category = found, "fusion"
    out = control.perform(
        lua_lib.snippet_set_transition(index, track, track_type, at, name, category, seconds, remove),
        None, channel)
    if out.pop("unknown", None):
        near = difflib.get_close_matches(name or "", (
            lua_lib.SIMPLE_TRANSITIONS if track_type == "video" else lua_lib.AUDIO_TRANSITIONS), cutoff=0.5)
        if track_type == "video":
            near += [n for n in fusion_templates.similar(name or "", "transition") if n not in near]
        out["similar"] = near or list(lua_lib.AUDIO_TRANSITIONS if track_type == "audio"
                                      else lua_lib.SIMPLE_TRANSITIONS)
    return out


@tool(EDIT_RESOLVE, title="Clip effects")
def clip_effects(
    action: Annotated[Literal["available", "list", "add", "remove"], Field(description=(
        "available: the effects Resolve has (narrow with effect). list: what the clips have."))] = "list",
    effect: Annotated[str | None, Field(description=(
        "Name or id from available, e.g. 'Gaussian Blur'. remove: also 'all'."))] = None,
    indices: Annotated[list[Annotated[int, Field(ge=0)]] | None, Field(min_length=1, description=(
        "0-based clip indices; omit for every clip on the track."))] = None,
    track: Annotated[int, Field(ge=1)] = 1,
    track_type: Literal["video", "audio"] = "video",
    channel: Channel = "auto",
) -> dict[str, Any]:
    """List, add or take off Effects Library effects on clips: blur, glow, film looks, Fairlight
    audio effects (Resolve 21.1.2+).

    They land with their default settings, which Resolve's API cannot change. One already on a
    clip is not added twice. Studio-only ones may draw a watermark in Resolve Free: check with
    timeline_frames.
    """
    return control.perform(lua_lib.snippet_clip_effects(action, effect, track_type, track, indices),
                           None, channel)


@tool(EDIT_RESOLVE, title="Move clips")
def move_clips(
    indices: Annotated[list[Annotated[int, Field(ge=0)]], Field(min_length=1, description=(
        "0-based clip indices on the track, as get_resolve_state(include_clips=true) lists them."))],
    start_seconds: Annotated[float | None, Field(ge=0, description=(
        "Where the first of them starts, from the timeline start; the others keep their distance. "
        "Omit to change only the track."))] = None,
    to_track: Annotated[int | None, Field(ge=1, description="Track to move to; added if missing.")] = None,
    track: Annotated[int, Field(ge=1)] = 1,
    track_type: Literal["video", "audio"] = "video",
    linked: Annotated[bool, Field(description=(
        "Take the linked sound / picture along; it changes tracks by the same step (V1 to V2: A1 to A2)."))] = True,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Move clips on the timeline, in time and between tracks, without cutting anything else
    (Resolve 21.1.2+). Transitions on the cuts they leave are lost and indices may change:
    read the timeline again before the next edit.

    Resolve itself overwrites what is in the way; here the move is refused with `occupied_by`.
    The place they leave stays empty, and a transition on a cut they leave is gone
    (`transitions_lost`). Indices may change: read the timeline again before the next edit.
    """
    return control.perform(
        lua_lib.snippet_move_clips(indices, track, track_type, start_seconds, to_track, linked), None, channel)


@tool(EDIT_RESOLVE, title="Shift the rest of the timeline")
def ripple_shift(
    from_seconds: Annotated[float, Field(ge=0, description=(
        "Clips that start here or later move, from the timeline start."))],
    by_seconds: Annotated[float, Field(description="How far: positive = later, negative = earlier.")],
    tracks: Annotated[list[str] | None, Field(description=(
        'Only these tracks, e.g. ["V1", "A1"]. Default: all video and audio tracks.'))] = None,
    linked: Annotated[bool, Field(description=(
        "Take linked sound / picture along, also from other tracks or from before from_seconds."))] = True,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Make room in the edit, or close a gap: every clip from a point on moves by the same time,
    grades, effects and titles included (Resolve 21.1.2+). Markers and captions stay behind, and
    transitions can be lost: read `captions_left` and `transitions_lost`.

    A clip that starts earlier and runs across the point stays. Nothing is overwritten: when a
    clip that stays is in the way, or a track is locked, nothing moves (`occupied_by`). Markers
    and captions stay (`captions_left`). `transitions_lost` counts transitions that went.
    """
    return control.perform(
        lua_lib.snippet_ripple_shift(from_seconds, by_seconds, tracks, linked), None, channel, timeout=55.0)


@tool(DESTRUCTIVE, title="Group clips: link, unlink, compound")
def group_clips(
    action: Literal["link", "unlink", "compound"],
    clips: Annotated[list[str], Field(min_length=1, description=(
        "Track and 0-based index as get_resolve_state(include_clips=true) lists them, e.g. "
        "['V1:0', 'A1:0']."))],
    name: Annotated[str | None, Field(description="compound: its name.")] = None,
    linked: Annotated[bool, Field(description="compound: take the linked sound / picture along.")] = True,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Link clips so they are edited together, take links apart, or wrap clips in one compound
    clip. No call here undoes a compound: checkpoint first. Indices change afterwards.

    unlink takes a clip's whole link apart, so naming its picture is enough. compound refuses
    when other clips lie between the chosen ones on their tracks (`in_between`).
    """
    return control.perform(lua_lib.snippet_group_clips(action, clips, name, linked), None, channel)


@tool(DESTRUCTIVE, title="Alternative takes of a clip")
def clip_takes(
    index: Annotated[int, Field(ge=0, description="0-based clip index on the track.")],
    track: Annotated[int, Field(ge=1)] = 1,
    action: Literal["list", "add", "select", "delete", "finalize"] = "list",
    source: Annotated[str | None, Field(description="add: absolute path of the other take.")] = None,
    media_pool_id: Annotated[str | None, Field(description="add: instead of source.")] = None,
    in_seconds: Annotated[float, Field(ge=0, description="add: where the take starts in its file.")] = 0.0,
    out_seconds: Annotated[float | None, Field(gt=0, description="add: default as long as the clip.")] = None,
    take: Annotated[int | None, Field(ge=1, description="select / delete: number from list, from 1.")] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Keep several takes of one shot in the same place of the edit and switch between them.
    finalize drops all but the selected take: confirm with the user first.

    `selected_take` says which one is in the edit after the call, `was` that the clip's length
    changed, `others_changed` that other clips did. Look at it with timeline_frames.
    """
    full = _existing_file(source) if source else None
    return control.perform(
        lua_lib.snippet_clip_takes(index, track, action, full, media_pool_id, in_seconds, out_seconds, take),
        None, channel)


@tool(EDIT_RESOLVE, title="In and out marks")
def mark_in_out(
    action: Literal["get", "set", "clear"] = "get",
    start_seconds: Annotated[float | None, Field(ge=0, description="In mark, from the timeline start.")] = None,
    end_seconds: Annotated[float | None, Field(gt=0, description="Out mark; the range ends here.")] = None,
    kind: Literal["all", "video", "audio"] = "all",
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Read, set or clear the timeline's in and out marks, e.g. a range the user marked in
    Resolve. To render it, pass its in_seconds / out_seconds to queue_render.

    A side left out of set keeps its mark, or the timeline's own start / end.
    """
    return control.perform(lua_lib.snippet_mark_in_out(action, start_seconds, end_seconds, kind), None, channel)


class TrackChange(BaseModel):
    track_type: Literal["video", "audio", "subtitle"]
    index: int = Field(ge=1, description="Track number (V1 / A1 = 1).")
    name: str | None = None
    enabled: bool | None = Field(None, description="false hides a video track / mutes an audio track.")
    locked: bool | None = None


class TrackAdd(BaseModel):
    track_type: Literal["video", "audio", "subtitle"]
    sub_type: str | None = Field(None, description=(
        "Audio only: mono, stereo, 5.1, 5.1film, 7.1, 7.1film, adaptive1-adaptive24."))


@tool(EDIT_RESOLVE, title="Set tracks")
def set_tracks(
    changes: Annotated[list[TrackChange] | None, Field(description=(
        "Rename, enable/disable or lock/unlock existing tracks."))] = None,
    add: Annotated[list[TrackAdd] | None, Field(description=(
        "Tracks to append (done before `changes`, so a change can name a track added here)."))] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Add tracks and rename, enable/disable (mute a B-roll or music track) or lock tracks of
    the current timeline.

    Every change is read back from Resolve: each comes back as {requested, actual, ok,
    mismatched}, and added tracks report the track count before and after.
    """
    args = dict(changes=[c.model_dump(exclude_none=True) for c in changes or []],
                add=[a.model_dump(exclude_none=True) for a in add or []])
    lua_lib.normalize_track_changes(**args)  # fail fast, before any channel
    return control.perform(lua_lib.snippet_set_tracks(**args),
                           lambda: _studio().set_tracks(**args), channel)


def _export_candidates(path: Path) -> list[Path]:
    """Where an export can land: the path itself, or a bundle folder next to it (Resolve
    has been reported to write FCPXML 1.10 as a .fcpxmld bundle)."""
    out = [path]
    if path.suffix.lower() == ".fcpxml":
        out += [path.with_suffix(".fcpxmld"), Path(str(path) + "d")]
    return list(dict.fromkeys(out))


def _snapshot(path: Path) -> tuple[int, int] | None:
    try:
        if path.is_dir():
            files = [f for f in path.rglob("*") if f.is_file()]
            return sum(f.stat().st_size for f in files), max((f.stat().st_mtime_ns for f in files), default=0)
        st = path.stat()
        return st.st_size, st.st_mtime_ns
    except OSError:
        return None


def _verify_export(path: Path, before: dict[Path, tuple[int, int] | None]) -> dict[str, Any]:
    """Check on disk that Resolve really wrote the export (non-empty, new or rewritten)."""
    for cand in _export_candidates(path):
        snap = _snapshot(cand)
        if snap is None:
            continue
        size, _ = snap
        out: dict[str, Any] = {"path": str(cand), "size_bytes": size, "is_bundle": cand.is_dir()}
        if cand.is_dir():
            out["bundle_files"] = sorted(str(f.relative_to(cand)) for f in cand.rglob("*") if f.is_file())[:20]
        if size == 0:
            out.update(verified=False, error=f"Resolve wrote {cand}, but it is empty.")
        elif before.get(cand) == snap:
            out.update(verified=False, error=f"{cand} already existed and was not rewritten.")
        else:
            out["verified"] = True
        return out
    return {"verified": False, "error": f"Nothing was written at {path}."}


@tool(DESTRUCTIVE, title="Export timeline")
def export_timeline(
    format: Annotated[Literal[tuple(lua_lib.EXPORT_FORMATS)], Field(description=(  # type: ignore[valid-type]
        "fcpxml (= 1.10, Final Cut / Premiere via FCPXML), fcpxml_1_9, fcpxml_1_8, fcp7_xml, "
        "edl (+ edl_cdl, edl_sdl, edl_missing_clips), aaf (new) / aaf_existing (Pro Tools, Avid), "
        "otio (OpenTimelineIO), drt (Resolve's own timeline file, the best backup), "
        "csv / tab (edit list as text), ale / ale_cdl."))] = "fcpxml",
    out_path: Annotated[str | None, Field(description=(
        "Defaults to <timeline name>_<date-time>.<ext> in resolve-pilot's exports folder."))] = None,
    timeline: Annotated[str | None, Field(description="Timeline name; defaults to the current one.")] = None,
    overwrite: Overwrite = False,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Export a Resolve timeline as FCPXML, EDL, AAF, OTIO, DRT, CSV and more.

    Use it to hand a cut to another NLE or a sound editor, to read back the real cut, or to
    back up a timeline (drt) before large edits; import_timeline loads it back. The file is
    checked on disk afterwards: `ok` needs a non-empty file (or bundle folder) that Resolve
    actually wrote, and `size_bytes` says how big it is.
    """
    import time
    export_type, subtype, _ext = lua_lib.EXPORT_FORMATS[format]
    if out_path:
        target: Path | None = Path(out_path).expanduser().resolve()
        existing = [c for c in _export_candidates(target) if c.exists()]
        if existing and not overwrite:
            raise ValueError(f"{existing[0]} already exists. Pass overwrite=true to replace it, "
                             "or another out_path.")
        target.parent.mkdir(parents=True, exist_ok=True)
        args = dict(out_path=str(target), export_type=export_type, export_subtype=subtype,
                    timeline_name=timeline)
    else:
        target = None
        args = dict(export_type=export_type, export_subtype=subtype, timeline_name=timeline,
                    out_dir=str(state_dir("exports")),
                    # Unique per call: two exports in the same second (parallel calls,
                    # edl + edl_cdl) must not land on, and overwrite, the same file.
                    stamp=f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}")
    before = {c: _snapshot(c) for c in _export_candidates(target)} if target else {}
    out = control.perform(lua_lib.snippet_export_timeline(**args),
                          lambda: _studio().export_timeline(**args), channel, timeout=180.0)
    out["format"] = format
    if out.get("channel") == "manual" or not out.get("path"):
        return out
    check = _verify_export(Path(out["path"]), before)
    resolve_said, resolve_error = bool(out.get("ok")), out.pop("error", None)
    out.update(check)
    out["ok"] = bool(check["verified"])
    if out["ok"] and not resolve_said:
        out["note"] = "Resolve reported failure, but a fresh non-empty file is there."
    elif not out["ok"] and resolve_said:
        out["error"] = "Resolve reported success, but: " + check["error"]
    elif not out["ok"]:
        out["error"] = resolve_error or check["error"]
    if out["ok"]:
        out["next_step"] = f"import_timeline(path={out['path']!r}) loads it back into Resolve."
    return out


@tool(DESTRUCTIVE, title="Apply LUT")
def apply_lut(
    lut_path: Annotated[str, Field(description=(
        "Absolute path of a .cube / .dat LUT, or the built-in 'hlg-to-rec709'."))],
    track: Annotated[int, Field(ge=1)] = 1,
    node_index: Annotated[int, Field(ge=1, description="Color node that receives the LUT (replaces its LUT).")] = 1,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Apply a LUT to every clip on a video track, at one color node. Replaces the LUT already
    on that node: confirm with the user first.

    LUTs outside Resolve's LUT folder are copied into <LUT folder>/resolve-pilot first;
    Resolve silently refuses LUTs anywhere else.
    lut_path='hlg-to-rec709': phone HDR clips (iPhone HLG) look pale and grey in a project
    without colour management. This built-in LUT converts them to Rec.709, fitted to
    Apple's own SDR conversion, and only touches clips Resolve tags Rec.2100 HLG (the
    others are `skipped`). Look with timeline_frames. See get_workflow_guide('phone-hdr').
    """
    builtin = lut_path in luts.BUILTIN_LUTS
    full, copied = luts.stage_lut(luts.builtin_lut(lut_path) if builtin else lut_path)
    only = luts.HLG_COLOR_SPACE if builtin else None
    out = control.perform(lua_lib.snippet_apply_lut_to_clips(full, track, node_index, only),
                          lambda: _studio().apply_lut_report(full, track, node_index, only), channel)
    if copied and isinstance(out, dict):
        out["staged_lut"] = full
    if builtin and isinstance(out, dict) and out.get("ok") and out.get("applied") == 0:
        out["note"] = (f"No clip on video track {track} is tagged {luts.HLG_COLOR_SPACE} in Resolve, "
                       "so nothing was changed.")
    return out


@tool(EDIT_RESOLVE, title="Queue render")
def queue_render(
    preset: Annotated[str | None, Field(description=(
        "Render preset loaded first; a wrong name returns available_presets. None keeps the "
        "current Deliver settings."))] = "H.264 Master",
    target_dir: str = "~/Desktop/Renders",
    custom_name: Annotated[str | None, Field(description="Output file name without extension.")] = None,
    start: Annotated[bool, Field(description="Start rendering right away (then render_status).")] = False,
    format: Annotated[str | None, Field(description="Container, e.g. mp4, mov (with codec).")] = None,
    codec: Annotated[str | None, Field(description="e.g. H264, H265, ProRes422HQ; a wrong one returns available_codecs.")] = None,
    width: Annotated[int | None, Field(ge=16, le=16384, description="Output width, e.g. 1080 for 9:16.")] = None,
    height: Annotated[int | None, Field(ge=16, le=16384, description="Output height, e.g. 1920 for 9:16.")] = None,
    start_seconds: Annotated[float | None, Field(ge=0, description="Render only from here (timeline seconds).")] = None,
    end_seconds: Annotated[float | None, Field(gt=0, description="...to here.")] = None,
    export_audio: bool | None = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Add the current timeline (or a part of it) to the render queue, optionally starting it.
    Every call adds a job: after an error or timeout check render_status before retrying.

    Social delivery: make_format_version(aspect='9:16') first, then queue_render(format='mp4',
    codec='H264', width=1080, height=1920). A 16:9 timeline rendered at 9:16 is letterboxed,
    not cropped. The job's real settings come back in `settings`.
    """
    args = (preset, target_dir, custom_name, start, format, codec, width, height,
            start_seconds, end_seconds, export_audio)
    simple = all(v is None for v in args[4:])
    return control.perform(
        lua_lib.snippet_render_current_timeline(*args),
        (lambda: _studio().render_current_timeline(preset, target_dir, custom_name, start)) if simple else None,
        channel,
    )


_VERSION_FILE = re.compile(r"_(16x9|9x16|4x5|1x1)(_\d+)?$", re.I)


def _rendered_stems(target_dir: str, recipe: str, own: bool) -> list[str]:
    """Names in target_dir a new render could write over. Without the timeline's own shape in
    the request only names ending like a version (cut_9x16) matter: Lua text stays short."""
    ext = "." + lua_lib.RENDER_RECIPES[recipe]["format"]
    folder = Path(target_dir).expanduser()
    files = folder.iterdir() if folder.is_dir() else ()
    # macOS can hand names back decomposed; the timeline's name comes composed.
    stems = (unicodedata.normalize("NFC", f.stem) for f in files if f.suffix.lower() == ext)
    return sorted(x for x in stems if own or _VERSION_FILE.search(x))


@tool(EDIT_RESOLVE, title="Render versions (16:9, 9:16, 1:1)")
def render_versions(
    aspects: Annotated[list[Literal[(*lua_lib.ASPECTS, "timeline")]] | None, Field(  # type: ignore[valid-type]
        min_length=1, description="Default 16:9, 9:16 and 1:1. timeline = its own shape.")] = None,
    recipe: Annotated[Literal[tuple(lua_lib.RENDER_RECIPES)], Field(description=(  # type: ignore[valid-type]
        "web: H.264, 1080 short side. web-4k: 2160. review: 720. master: ProRes 422 HQ, timeline size."))] = "web",
    target_dir: str = "~/Desktop/Renders",
    name: Annotated[str | None, Field(description="File name start; default the timeline's name.")] = None,
    fill: Annotated[bool, Field(description="Centre-crop into the new shape; false = black bars.")] = True,
    start: Annotated[bool, Field(description="Start rendering right away (then render_status).")] = False,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Queue the current timeline in several picture shapes with one call. A shape it does not have
    gets a copy of the timeline ('Cut 9x16'); an existing copy is used as it is (`reused`), so
    later edits are missing there. Every call adds jobs: check render_status before retrying.

    Crops are centred. For care, call it with start=false, look at each copy with
    timeline_frames, reframe with set_clip_properties, redo the titles in `recheck_graphics`,
    then render those jobs. To renew a copy, rename or delete it first. Files that exist
    are not written over: the new name gets a number. The open timeline stays the current one.
    """
    taken = _rendered_stems(target_dir, recipe, "timeline" in (aspects or []))
    return control.perform(
        lua_lib.snippet_render_versions(aspects, recipe, target_dir, name, fill, start, taken),
        None, channel, timeout=55.0)


@tool(DESTRUCTIVE, title="Render queue and presets")
def manage_renders(
    action: Annotated[Literal["presets", "save_preset", "delete", "clear", "stop"], Field(description=(
        "presets: Resolve's own and the recipes of render_versions. save_preset: keep the current "
        "Deliver settings as name."))] = "presets",
    job_ids: Annotated[list[str] | None, Field(description="delete: ids from render_status.")] = None,
    which: Annotated[Literal["finished", "all"], Field(description=(
        "clear: only done, failed and cancelled jobs, or every one."))] = "finished",
    name: Annotated[str | None, Field(description="save_preset: a new name.")] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """List or save render presets, take jobs out of the render queue, or stop rendering. The
    queue may hold the user's own jobs: confirm before delete, which='all' or stop.

    Rendered files stay on disk. Nothing is removed while Resolve renders.
    """
    return control.perform(lua_lib.snippet_manage_renders(action, job_ids, which, name), None, channel)


@tool(_hints(read_only=False, idempotent=True), title="Open page")
def open_page(
    page: Literal[lua_lib.PAGES],  # type: ignore[valid-type]
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Switch Resolve to a page: media, cut, edit, fusion, color, fairlight, deliver.

    Uses the scripting API / bridge when live, otherwise a keyboard shortcut on macOS.
    """
    chosen = control.choose_channel(channel)
    if chosen == "manual" and _platform_supports_ui() and channel == "auto":
        from resolve_pilot.ui_automation import open_page as ui_open_page
        from resolve_pilot.ui_automation.applescript import UIAutomationError
        try:
            ui_open_page(page)
        except UIAutomationError as e:
            return {"channel": "macos_ui", "ok": False, "error": str(e)}
        return {"channel": "macos_ui", "ok": True, "page": page}
    return control.perform(lua_lib.snippet_open_page(page), lambda: _studio().open_page(page), chosen)


@tool(DESTRUCTIVE, title="Run Lua in Resolve")
def run_lua(
    code: Annotated[str | None, Field(description=(
        "Lua to run inside Resolve. `resolve` is available, plus helpers rp.project(), "
        "rp.timeline(), rp.media_pool(), rp.fps(). `return` a value (tables become JSON); "
        "print() output is captured."))] = None,
    snippet: Annotated[str | None, Field(description="Run a library snippet instead of code (see list_lua_snippets).")] = None,
    args: Annotated[dict[str, Any] | None, Field(description="Arguments for the snippet.")] = None,
    timeout_seconds: Annotated[float, Field(gt=0, le=600)] = 30.0,
) -> dict[str, Any]:
    """Run Lua inside the live project via bridge or Console. It can change or delete anything:
    prefer dedicated tools, read state first, confirm destructive steps with the user, and
    check result.ok.

    The escape hatch for anything the dedicated tools don't cover. It can change or delete
    anything in the project, so read state first, keep scripts small, and confirm
    destructive steps with the user. See get_workflow_guide('live-control') for the API.

    A script that fails to run is a tool error. A script that runs and returns a table
    comes back in `result`, including a table whose own `ok` is false.
    """
    if (code is None) == (snippet is None):
        raise ValueError("Pass exactly one of code or snippet.")
    lua = code if code is not None else lua_lib.render_snippet(snippet, args or {})
    channel = control.choose_channel("auto", studio_supported=False)
    if channel == "manual":
        cs = console.status()
        raise bridge.BridgeNotRunning(bridge.status().detail + (
            f" Resolve's Console cannot be used either: {cs.detail}" if cs.automatic else ""))
    result = control.exec_live(channel, lua, timeout_seconds)
    if not result.ok:
        raise ToolError(result.error or "Lua failed inside Resolve.")
    out = {"channel": channel, **result.to_dict()}
    hints = traps.hints_for_lua(lua) if code is not None else []
    if hints:
        out["known_traps"] = hints
    return out


@tool(READ, title="List Lua snippets")
def list_lua_snippets() -> list[dict]:
    """Ready-made Lua snippets (name, description, params) for Resolve's Console.

    Run one live with run_lua(snippet=..., args=...), or render it for the user to paste.
    """
    return lua_lib.list_snippets()


@tool(READ, title="Render Lua snippet")
def render_lua_snippet(
    snippet: str,
    args: Annotated[dict[str, Any] | None, Field(description="Snippet parameters (see list_lua_snippets).")] = None,
) -> dict[str, Any]:
    """Return a snippet's Lua for the user to paste into Workspace > Console (Free & Studio)."""
    return {"snippet": snippet, "code": lua_lib.render_snippet(snippet, args or {}),
            "instructions": control.PASTE_INSTRUCTIONS}


# ────────────────────────────────────────────────────────────────────────────
# macOS UI automation — for what no scripting API reaches
# ────────────────────────────────────────────────────────────────────────────

def _require_macos(what: str) -> None:
    if not _platform_supports_ui():
        raise RuntimeError(f"{what} uses macOS UI automation and is not available on "
                           f"{platform.system()}. With the live bridge, use open_page or run_lua.")


def _ui_call(fn, *args) -> dict[str, Any]:
    from resolve_pilot.ui_automation.applescript import StudioOnlyFeature, UIAutomationError
    try:
        out = fn(*args)
    except StudioOnlyFeature as e:
        return {"ok": False, "error": str(e),
                "hint": "This needs DaVinci Resolve Studio. Tell the user, or do it another way."}
    except UIAutomationError as e:
        msg = str(e)
        out: dict[str, Any] = {"ok": False, "error": msg}
        # TCC denial only. A missing menu or a bad key is not an Accessibility problem.
        if any(token in msg for token in ("assistive access", "-25211", "-1719")):
            from resolve_pilot.ui_automation.permissions import permission_hint
            out["hint"] = "If this is a permission error: " + permission_hint("Accessibility")
        return out
    if not isinstance(out, dict):
        return {"ok": True}
    if out.get("ok") is False and "Studio" in str(out.get("error", "")):
        out = {**out, "studio_only": True,
               "hint": "This needs DaVinci Resolve Studio. Tell the user, or do it another way."}
    return out


@tool(DESTRUCTIVE, title="Send keystroke (macOS)")
def send_keystroke(
    key: Annotated[str, Field(description="One character, or return/tab/space/delete/escape/left/right/up/down/f1-f12.")],
    modifiers: Annotated[str, Field(description=(
        "'+'-joined: command/cmd, shift, option/opt/alt, control/ctrl/ctl; e.g. 'shift+command'."))] = "",
) -> dict[str, Any]:
    """Send a keyboard shortcut to Resolve (brought to the front first). macOS only. It acts on
    whatever is selected there: confirm delete or overwrite shortcuts with the user.

    Nothing is typed if Resolve cannot be brought to the front (ok=false), so the
    keystroke never lands in another app.

    Examples: key='s' + 'command' saves; 'space' plays/pauses; 't' + 'command' applies the
    default transition to selected edits on the Edit page.
    """
    _require_macos("send_keystroke")
    from resolve_pilot.ui_automation import send_keystroke as ui_send
    res = _ui_call(ui_send, key, modifiers)
    return {**res, "key": key, "modifiers": modifiers}


@tool(DESTRUCTIVE, title="Click menu item (macOS)")
def menu_pick(
    menu_path: Annotated[list[str], Field(min_length=2, description='e.g. ["File", "Import", "Timeline…"].')],
) -> dict[str, Any]:
    """Click a Resolve menu item by its path. macOS only; needs Accessibility permission. Confirm
    items that delete or overwrite with the user."""
    _require_macos("menu_pick")
    from resolve_pilot.ui_automation import menu_pick as ui_menu_pick
    res = _ui_call(ui_menu_pick, menu_path)
    return {**res, "path": menu_path}


def _screen_error(error: str, hint: str, **extra: Any) -> CallToolResult:
    return _content({"ok": False, "error": error, "hint": hint, **extra})


_SRT_TIME = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{1,3})\s*-->\s*(\d+):(\d\d):(\d\d)[,.](\d{1,3})")


def _srt_times(path: str) -> list[tuple[float, float]]:
    def sec(h, m, s, ms):
        return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000
    text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    return [(sec(*m.groups()[:4]), sec(*m.groups()[4:])) for m in _SRT_TIME.finditer(text)]


@tool(EDIT_RESOLVE, title="Add subtitles to the timeline")
def add_subtitles(
    srt_path: Annotated[str | None, Field(description="An .srt file (e.g. from export_srt).")] = None,
    transcript_id: Annotated[str | None, Field(description=(
        "Or a transcript from transcribe_audio: written as SRT next to its source first."))] = None,
    replace: Annotated[bool, Field(description=(
        "Swap out captions already on subtitle track 1; otherwise that is refused."))] = False,
    max_chars_per_line: Annotated[int, Field(ge=0, description="With transcript_id / plan_id: wrap width (0 = off).")] = 42,
    max_lines: Annotated[int, Field(ge=1, le=3)] = 2,
    channel: Channel = "auto",
    plan_id: Annotated[str | None, Field(description=(
        "Or the plan this timeline was imported from: captions follow its cut (see export_srt)."))] = None,
) -> dict[str, Any]:
    """Put subtitles on the current timeline's subtitle track, timed from the timeline start.
    After a rough cut pass plan_id, or the captions keep the source's times and miss the cut.

    With transcript_id alone the captions keep the source's own times: right only when
    the timeline plays the transcribed file from its start. After a rough cut pass plan_id,
    and the captions land where each line is spoken in the cut (a plan that does not know
    its transcript: add transcript_id, or export_srt(plan_id, transcript_ids) and pass the
    file). Reads the captions back and warns when they do not match the file.
    """
    written: dict[str, Any] = {}
    if plan_id or transcript_id:
        if srt_path:
            raise ValueError("Pass srt_path, or plan_id / transcript_id to have the file written; not both.")
        written = export_srt(transcript_id=transcript_id, plan_id=plan_id,
                             max_chars_per_line=max_chars_per_line, max_lines=max_lines)
        srt_path = written["path"]
    if not srt_path:
        raise ValueError("Pass srt_path, transcript_id or plan_id.")
    full = str(Path(srt_path).expanduser().resolve())
    if not Path(full).is_file():
        raise FileNotFoundError(full)
    expected = _srt_times(full)
    if not expected:
        raise ValueError(f"No SRT cues found in {full}.")
    out = control.perform(lua_lib.snippet_add_subtitles(full, replace),
                          lambda: _studio().add_subtitles(full, replace), channel)
    out["srt_path"] = full
    caption_warnings = list(written.get("warnings") or [])
    if out.get("channel") == "manual" or not out.get("ok"):
        if caption_warnings:
            out["warnings"] = caption_warnings + list(out.get("warnings") or [])
        return out
    cues = out.pop("cues")
    fps = out.get("fps") or 24
    warnings = caption_warnings
    if len(cues) != len(expected):
        warnings.append(f"the file has {len(expected)} cues but {len(cues)} landed on the track")
    elif abs(cues[0]["start_seconds"] - expected[0][0]) > 1.5 / fps:
        warnings.append(f"captions start at {cues[0]['start_seconds']:.2f}s, the file says "
                        f"{expected[0][0]:.2f}s; check with get_resolve_state or timeline_frames")
    out.update(cue_count=len(cues), first=cues[0], last=cues[-1], warnings=warnings)
    return out


@tool(EDIT_RESOLVE, title="Insert a native Fusion template")
def insert_fusion_template(
    template_name: Annotated[str, Field(
        min_length=1, description="Exact installed Effects Library name.")],
    kind: Literal["title", "generator"],
    start_seconds: Annotated[float, Field(ge=0)],
    duration_seconds: Annotated[float | None, Field(
        gt=0, description="Omit for the template's default length.")] = None,
    track: Annotated[int | None, Field(
        ge=2, description="Default: lowest free video track above V1.")] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Place an editable Fusion title or generator within the current edit (Resolve 21.2.1+).
    If `check_before_retry` is set, inspect that track and frame before trying again.

    list_fusion_templates has the names. The template comes with its sample text: pass the
    returned `text_inputs` to set_fusion_inputs, then look with timeline_frames. A failed
    insert is taken back; if `check_before_retry` is set, inspect that track and frame first.
    """
    out = control.perform(
        lua_lib.snippet_insert_fusion_template(template_name, kind, start_seconds,
                                               duration_seconds, track),
        None, channel)
    if out.get("ok"):
        known = next((t for t in fusion_templates.templates(kind) if t["name"] == template_name), {})
        out.update({k: known[k] for k in ("fusion_tool", "text_inputs") if k in known})
    elif out.get("template_missing"):
        out["similar"] = fusion_templates.similar(template_name, kind)
    return out


@tool(READ, title="List installed Fusion templates")
def list_fusion_templates(
    kind: Literal["title", "generator", "transition", "effect"] = "title",
    query: Annotated[str | None, Field(description="Words in the name or category, e.g. 'lower third'.")] = None,
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=200)] = 40,
) -> dict[str, Any]:
    """The templates in Resolve's Effects Library (its own and the user's), read from disk, so
    Resolve need not run. Titles and generators go to insert_fusion_template by `name`.

    `text_inputs` are the inputs holding the words, for set_fusion_inputs: `input` with the
    row's `fusion_tool`, `default` the sample text. Plain "Text+" is built in and not listed.
    """
    words = (query or "").casefold().split()
    rows = [t for t in fusion_templates.templates(kind)
            if all(w in f"{t['name']} {t.get('category', '')}".casefold() for w in words)]
    out: dict[str, Any] = {"kind": kind, "total": len(rows), "templates": [
        {k: v for k, v in t.items() if k not in ("kind", "tool_type") and not (k == "source" and v == "resolve")}
        for t in rows[offset:offset + limit]]}
    if offset + limit < len(rows):
        out["next_offset"] = offset + limit
    if not rows and query:
        out["similar"] = fusion_templates.similar(query, kind)
    if not fusion_templates.template_roots():
        out["note"] = "No template folder was found on this computer: is DaVinci Resolve installed here?"
    return out


class FusionInput(BaseModel):
    input: str = Field(min_length=1, description="Exact input ID, e.g. StyledText, Input1, Size, Center.")
    text: str | None = Field(None, max_length=5000, description="For a caption; line breaks allowed.")
    value: float | None = Field(None, description="For a number input (Size, Red1...).")
    point: list[float] | None = Field(None, min_length=2, max_length=2, description="For a point input: [x, y].")


@tool(EDIT_RESOLVE, title="Set text and values of a title")
def set_fusion_inputs(
    index: Annotated[int, Field(ge=0, description="0-based clip index on the track, as insert_fusion_template returns it.")],
    inputs: Annotated[list[FusionInput], Field(min_length=1, max_length=50)],
    track: Annotated[int, Field(ge=1, description="Video track (V1 = 1).")] = 1,
    fusion_tool: Annotated[str | None, Field(description=(
        "Default: the template's group, or its Text+."))] = None,
    comp_index: Annotated[int | None, Field(ge=1, description="One-based if several.")] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Change the words, numbers or points of a title or Fusion template on the timeline. Trust
    `ok` and `mismatched`, not the request.

    All or nothing: `refused` says why an input cannot be written (animated, driven by another
    tool, not a caption) and then nothing changes. Values are read back: trust `ok` and
    `mismatched`; `previous` undoes it. add_title's compound titles open up from Resolve 21.2.2 on.
    """
    values: list[tuple[str, Any]] = []
    for row in inputs:
        given = [v for v in (row.text, row.value, row.point) if v is not None]
        if len(given) != 1:
            raise ValueError(f"{row.input}: give exactly one of text, value or point")
        values.append((row.input, given[0]))
    return control.perform(
        lua_lib.snippet_set_fusion_inputs(track, index, values, fusion_tool, comp_index), None, channel)


@tool(EDIT_RESOLVE, title="Add a title")
def add_title(
    text: Annotated[str, Field(min_length=1, description="Title text (any language; line breaks allowed).")],
    start_seconds: Annotated[float, Field(ge=0, description="Where it starts, from the timeline start.")],
    duration_seconds: Annotated[float, Field(gt=0, le=600)] = 3.0,
    track: Annotated[int | None, Field(ge=2, description=(
        "Video track for the title; omit to use the lowest free track above V1 (added if needed)."))] = None,
    size: Annotated[float | None, Field(gt=0, le=1, description="Text height as a fraction of the frame (Text+ default 0.08).")] = None,
    position: Annotated[list[float] | None, Field(min_length=2, max_length=2, description=(
        "[x, y] in 0-1, origin bottom-left; [0.5, 0.15] = lower third. Default centre."))] = None,
    color: Annotated[list[float] | None, Field(min_length=3, max_length=3, description="[r, g, b], each 0-1.")] = None,
    font: Annotated[str | None, Field(description=(
        "Font family name as Fusion lists it, e.g. 'Heiti TC' for Traditional Chinese on macOS. "
        "The default font has no CJK glyphs, so set one for Chinese/Japanese/Korean text. "
        "An unknown family is refused with similar_fonts."))] = None,
    style: Annotated[str | None, Field(description=(
        "Style of that family, e.g. 'Medium' or 'W3'. Default: one the family has "
        "(Regular, Medium, ... in that order). An unknown style is refused with the family's styles."))] = None,
    animation: Annotated[Literal["fade", "slide_up", "pop", "typewriter"] | None, Field(description=(
        "How it comes in: fade, slide_up (rises into place), pop (grows with a little overshoot), "
        "typewriter (letter by letter). It always leaves with a fade. Default: no animation."))] = None,
    animation_seconds: Annotated[float | None, Field(ge=0.04, le=5, description=(
        "Length of the way in and the fade out. Default 0.5 s; typewriter: by the text's length."))] = None,
    editable: Annotated[bool, Field(description=(
        "Place a plain Text+ item instead of a compound clip: the user can change it in the Inspector, "
        "and set_fusion_inputs / keyframe_fusion reach it at any length. Needs Resolve 21.2.1+."))] = False,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Overlay a Text+ title on the current timeline without moving or cutting anything else.

    Resolve's own InsertFusionTitleIntoTimeline is an insert edit on V1 (it splits and
    ripples the edit), so the title is built aside and placed on a free track above V1.
    It lands in the media pool's "Titles" bin as a compound clip the user can open to
    restyle. Check it with timeline_frames. Needs the bridge (or paste-able Lua).
    With `animation`, `animation.keys` are the keyframes read back from Resolve.
    """
    if animation_seconds is None:
        animation_seconds = min(3.0, max(0.5, 0.06 * len(text))) if animation == "typewriter" else 0.5
    return control.perform(
        lua_lib.snippet_add_title(text, start_seconds, duration_seconds, track, size,
                                  tuple(position) if position else None,
                                  tuple(color) if color else None, font, style,
                                  animation, animation_seconds, editable),
        None, channel, timeout=45.0)


@tool(EDIT_RESOLVE, title="Duplicate a title")
def duplicate_title(
    index: Annotated[int, Field(ge=0, description=(
        "0-based clip index on the track, as get_resolve_state(include_clips=true) lists it."))],
    start_seconds: Annotated[float, Field(ge=0, description="Where the copy starts, from the timeline start.")],
    track: Annotated[int, Field(ge=1, description="Video track the title is on.")] = 2,
    to_track: Annotated[int | None, Field(ge=2, description=(
        "Video track for the copy; omit for the lowest free one above V1 (added if needed)."))] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Lay a copy of a title that is on the timeline down at another time, without moving or
    cutting anything else. If `shared` is set (add_title's compounds), changing the words of one
    changes both. If `check_before_retry` is set, inspect that track before trying again.

    A native title, template or generator (`native`) comes with its animation and Inspector
    settings, and the copy is changed by itself with set_fusion_inputs (Resolve 21.2.1+; it
    has to end within the timeline). A compound title of add_title is laid down again from the
    media pool (`shared`): changing the words of one changes both. `not_copied` names Inspector
    settings that did not come along. Check with timeline_frames.
    """
    return control.perform(
        lua_lib.snippet_duplicate_title(track, index, start_seconds, to_track), None, channel, timeout=55.0)


class OverlayPlace(BaseModel):
    start_seconds: float = Field(ge=0, description="Where it starts, from the timeline start.")
    track: int | None = Field(None, ge=2, description="Video track; default the lowest free one above V1.")


_OVERLAYS: dict[str, dict[str, Any]] = {}   # finished make_overlay jobs, so a repeat is not a new file


@tool(WRITE_FILES, title="Make an animated overlay")
def make_overlay(
    kind: Annotated[Literal["lower_third", "counter", "progress_bar", "text_pop"], Field(description=(
        "lower_third: name band sliding in from the left (text + subtitle). counter: a number "
        "counting from start_value to end_value. progress_bar: a bar filling along the bottom. "
        "text_pop: text growing in with a little overshoot."))],
    text: Annotated[str, Field(description="lower_third / text_pop: the text.")] = "",
    subtitle: Annotated[str, Field(description="lower_third: second, smaller line.")] = "",
    duration_seconds: Annotated[float, Field(ge=0.2, le=600)] = 4.0,
    start_value: float = 0.0,
    end_value: float = 100.0,
    decimals: Annotated[int, Field(ge=0, le=4)] = 0,
    prefix: Annotated[str, Field(description="counter: before the number, e.g. '€'.")] = "",
    suffix: Annotated[str, Field(description="counter: after the number, e.g. ' km'.")] = "",
    color: Annotated[list[float] | None, Field(min_length=3, max_length=3, description=(
        "Text [r, g, b], each 0-1. Default white."))] = None,
    accent: Annotated[list[float] | None, Field(min_length=3, max_length=3, description=(
        "lower_third strip / progress_bar fill [r, g, b]. Default orange."))] = None,
    size: Annotated[float | None, Field(gt=0, le=1, description="Text (or bar) height as a fraction of the frame.")] = None,
    position: Annotated[list[float] | None, Field(min_length=2, max_length=2, description=(
        "[x, y] in 0-1, origin bottom-left, as in add_title."))] = None,
    animation_seconds: Annotated[float, Field(ge=0, le=5, description="Length of the way in and out.")] = 0.5,
    width: Annotated[int | None, Field(ge=16, le=7680)] = None,
    height: Annotated[int | None, Field(ge=16, le=4320)] = None,
    fps: Annotated[float | None, Field(ge=1, le=120)] = None,
    font_path: Annotated[str | None, Field(description="A .ttf/.otf file; default a bold system font.")] = None,
    place: Annotated[OverlayPlace | None, Field(description=(
        "Also lay it on the current timeline here (live Resolve); size and fps then follow the timeline."))] = None,
    out_path: OutPath = None,
    overwrite: Overwrite = False,
    wait_seconds: JobWait = 45.0,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """An animated graphic made outside Resolve: a ProRes 4444 .mov with alpha.

    Size and fps default to the current timeline's with `place`, else 1920x1080 at 30.
    With `place` it is also laid on a free track above the edit; check it with
    timeline_frames. Without, import it yourself (append_clips with track and
    record_seconds). Long ones return status='running'; call again with the same arguments.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("make_overlay needs ffmpeg on PATH.")
    target_info: dict[str, Any] = {}
    if place is not None:
        target_info = control.perform(
            lua_lib.snippet_overlay_target(place.start_seconds, duration_seconds, place.track), None, channel)
        if not target_info.get("ok"):
            return target_info   # failed, or manual (lua_code to paste): nothing rendered yet
    spec = overlays.Spec(
        kind=kind, width=width or int(target_info.get("width") or 1920),
        height=height or int(target_info.get("height") or 1080), fps=fps or float(target_info.get("fps") or 30),
        duration=duration_seconds, text=text, subtitle=subtitle, start_value=start_value, end_value=end_value,
        decimals=decimals, prefix=prefix, suffix=suffix, color=tuple(color) if color else (1.0, 1.0, 1.0),
        accent=tuple(accent) if accent else (0.95, 0.35, 0.2), size=size,
        position=tuple(position) if position else None, animation_seconds=animation_seconds, font_path=font_path)
    spec.check()
    key = "overlay-" + hashlib.sha1(json.dumps(
        [repr(spec), out_path, place.model_dump() if place else None, target_info.get("timeline")]).encode()).hexdigest()[:14]
    done = _OVERLAYS.get(key)
    if done is not None and Path(done["path"]).is_file() and not _jobs.is_running(key):
        return {"status": "done", **done}
    if not _jobs.is_running(key):
        if out_path:
            out, reserved = _explicit_output(out_path, overwrite), False
        else:
            out, reserved = _default_output(None, f"{kind} {text}"[:60], ".mov"), True
    else:
        out, reserved = Path(), False   # the running job already has its file

    def work(_report):
        result = _write_reserved(out, reserved, lambda p: overlays.render(spec, p, ffmpeg))
        if place is not None:
            result["placed"] = _place_overlay(result["path"], spec.frames / spec.fps,
                                              target_info["track"], place, channel)
            result["next_step"] = "Look at it with timeline_frames over the overlay's time."
        else:
            result["next_step"] = ("Lay it over the edit with append_clips(clips=[{source: path, track: 2, "
                                   "media: 'video', record_seconds: ...}]).")
        _OVERLAYS[key] = result
        return result

    job = _jobs.run(key, work, wait_seconds)
    if job["status"] == "running":
        return _job_running(job, "drawing the overlay", "make_overlay")
    return {"status": "done", **job["result"]}


def _place_overlay(path: str, seconds: float, track: int, place: OverlayPlace, channel: str) -> dict[str, Any]:
    return control.perform(lua_lib.snippet_append_clips([{
        "path": path, "in_seconds": 0.0, "duration_seconds": seconds,
        "track": track, "media": "video", "record_seconds": place.start_seconds}]),
        None, channel, timeout=60.0)


def _spoken_words(plan_id: str | None, transcript_id: str | None, transcript_ids: list[str]) -> dict[str, Any]:
    """What make_word_captions shows: the words at their timeline times, and the frame."""
    plan, warnings = None, []
    if plan_id:
        plan = store.load_plan(plan_id)
        errors = roughcut.validate_plan(plan)["errors"]
        if errors:
            raise ValueError("Fix these plan errors first (edit_plan): " + "; ".join(errors))
        by_source, warnings = _plan_transcripts(plan, transcript_ids)
        used = {captions.source_key(c.source_path) for c in plan.clips}
        data = [d for path, d in by_source.items() if path in used]
        if not data:
            raise ValueError("No clip of this plan has a transcript. Run transcribe_audio on the sources "
                             "and pass transcript_ids. " + " ".join(warnings))
    else:
        data = [transcripts.require_transcript(transcript_id)]
    heard = {}
    for d in data:
        segments = transcripts.transcript_segments(d)
        if any(s.text.strip() and not s.words for s in segments):
            raise ValueError(f"The transcript of {Path(d['source_path']).name} has no word timings; run "
                             "transcribe_audio on it again with word_timestamps=true.")
        # Whisper starts the word after a pause too early: light it when the voice is back.
        heard[d["source_path"]] = wordcut.heard(segments, transcripts.transcript_levels(d))
    out: dict[str, Any] = {"warnings": warnings, "language": data[0].get("language")}
    if plan:
        pieces, missing = captions.timeline_pieces(plan, heard)
        if missing:
            warnings.append(_no_transcript_warning(plan, missing))
        lay = fcpxml_export.layout(roughcut.plan_to_timeline_spec(plan))
        out.update(pieces=pieces, seconds=lay.total_frames / plan.fps, until=lay.bounds[-1] / plan.fps,
                   width=plan.width, height=plan.height, fps=plan.fps,
                   source=plan.clips[0].source_path, title=plan.title)
    else:
        source = data[0]["source_path"]
        info = analyzers.probe_media_cached(source)
        w, h = (info.width or 0) // 2 * 2, (info.height or 0) // 2 * 2
        if info.rotation % 180:   # an upright phone clip, stored lying down
            w, h = h, w
        out.update(pieces=[captions.Piece(w.start, w.end, w.text.strip())
                           for s in heard[source] for w in s.words if w.text.strip()],
                   seconds=info.duration_seconds, until=info.duration_seconds, width=w,
                   height=h, fps=info.fps, source=source, title=Path(source).stem)
    if not out["pieces"]:
        raise ValueError("Nothing is said there; there are no captions to make.")
    return out


_WORD_CAPTIONS: dict[str, dict[str, Any]] = {}   # finished make_word_captions jobs, as _OVERLAYS


@tool(WRITE_FILES, title="Make word-by-word captions")
def make_word_captions(
    plan_id: Annotated[str | None, Field(description="Captions for this plan's timeline; they follow its cut.")] = None,
    transcript_id: Annotated[str | None, Field(description=(
        "Instead of plan_id: a whole source file, at its own times."))] = None,
    transcript_ids: Annotated[list[str] | None, Field(description="With plan_id, as in export_srt.")] = None,
    style: Annotated[Literal["color", "box"], Field(description=(
        "The spoken word: in the highlight color, or on a box of it."))] = "color",
    color: Annotated[list[float] | None, Field(min_length=3, max_length=3, description=(
        "Text [r, g, b], each 0-1. Default white."))] = None,
    highlight: Annotated[list[float] | None, Field(min_length=3, max_length=3, description=(
        "[r, g, b]. Default yellow; orange for the box."))] = None,
    max_words: Annotated[int, Field(ge=1, le=12, description="Words on screen at once; 1 = one at a time.")] = 5,
    max_lines: Annotated[int, Field(ge=1, le=3)] = 2,
    uppercase: bool = False,
    size: Annotated[float | None, Field(gt=0, le=0.5, description=(
        "Font size as a fraction of the frame's shorter side. Default 0.075."))] = None,
    position: Annotated[list[float] | None, Field(min_length=2, max_length=2, description=(
        "Middle of the text, [x, y] in 0-1, origin bottom-left."))] = None,
    font_path: Annotated[str | None, Field(description="A .ttf/.otf file; default a bold system font.")] = None,
    width: Annotated[int | None, Field(ge=16, le=7680)] = None,
    height: Annotated[int | None, Field(ge=16, le=4320)] = None,
    fps: Annotated[float | None, Field(ge=1, le=120)] = None,
    place: Annotated[OverlayPlace | None, Field(description=(
        "Also lay it on the current timeline (live Resolve), where the plan or source starts; "
        "size and fps then follow the timeline."))] = None,
    out_path: OutPath = None,
    overwrite: Overwrite = False,
    wait_seconds: JobWait = 45.0,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Captions that highlight each word as it is spoken (Shorts / Reels style): a ProRes 4444 .mov with alpha.

    Resolve's subtitle track cannot style one word, so this is a picture to lay over the
    edit; for plain captions use add_subtitles, and not both at once. Needs word timings
    (transcribe_audio records them). The file is as long as the plan or source and starts
    with it. Drawing takes about as long as the video plays and 200 MB a minute at
    1080p: on status='running' call again with the same arguments. The text cannot be
    edited afterwards; after edit_plan make it again. Check the look with timeline_frames,
    or with grab_frames on the file.
    """
    if (plan_id is None) == (transcript_id is None):
        raise ValueError("Pass plan_id or transcript_id, one of them.")
    if transcript_ids and not plan_id:
        raise ValueError("transcript_ids goes with plan_id.")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("make_word_captions needs ffmpeg on PATH.")
    said = _spoken_words(plan_id, transcript_id, list(transcript_ids or []))
    # Known before asking Resolve: once a running job has placed its file, that track is taken.
    key = "word-captions-" + hashlib.sha1(repr(
        [said, style, color, highlight, max_words, max_lines, uppercase, size, position, font_path, width,
         height, fps, place, out_path]).encode()).hexdigest()[:14]

    def answer(job: dict[str, Any]) -> dict[str, Any]:
        if job["status"] == "running":
            return _job_running(job, "drawing the captions", "make_word_captions")
        return {"status": "done", **job["result"]}

    if _jobs.is_running(key):
        return answer(_jobs.run(key, lambda _report: None, wait_seconds))
    target_info: dict[str, Any] = {}
    if place is not None:
        target_info = control.perform(
            lua_lib.snippet_overlay_target(place.start_seconds, said["seconds"], place.track), None, channel)
        if not target_info.get("ok"):
            return target_info   # failed, or manual (lua_code to paste): nothing rendered yet
    spec = word_captions.Style(
        width=width or int(target_info.get("width") or said["width"] or 1920),
        height=height or int(target_info.get("height") or said["height"] or 1080),
        fps=fps or float(target_info.get("fps") or said["fps"] or 30),
        style=style, color=tuple(color) if color else (1.0, 1.0, 1.0),
        highlight=tuple(highlight) if highlight else ((1.0, 0.85, 0.0) if style == "color" else (0.95, 0.35, 0.2)),
        size=size, position=tuple(position) if position else None, max_words=max_words,
        max_lines=max_lines, uppercase=uppercase, language=said["language"], font_path=font_path)
    done_key = f"{key} {target_info.get('timeline')}"
    done = _WORD_CAPTIONS.get(done_key)
    if done is not None and Path(done["path"]).is_file():
        return {"status": "done", **done}
    cues = word_captions.make_cues(said["pieces"], spec, said["until"])
    if out_path:
        out, reserved = _explicit_output(out_path, overwrite), False
    else:
        out, reserved = _default_output(said["source"], f"{said['title']} word captions", ".mov"), True

    def work(_report):
        result = _write_reserved(out, reserved, lambda p: word_captions.render(
            cues, spec, said["seconds"], p, ffmpeg))
        result["warnings"] = said["warnings"]
        if place is not None:
            result["placed"] = _place_overlay(result["path"], result["frames"] / spec.fps,
                                              target_info["track"], place, channel)
            result["next_step"] = "Look at it with timeline_frames at a few spoken moments."
        else:
            result["next_step"] = ("Lay it over the edit with append_clips(clips=[{source: path, track: 2, "
                                   "media: 'video', record_seconds: 0}]) (0: where the plan or source starts).")
        _WORD_CAPTIONS[done_key] = result
        return result

    return answer(_jobs.run(key, work, wait_seconds))


class FusionKey(BaseModel):
    seconds: float = Field(ge=0, description="From the start of the title / Fusion clip.")
    value: float | None = Field(None, description="For a number input (Size, Opacity1, Angle...).")
    point: list[float] | None = Field(None, min_length=2, max_length=2, description=(
        "For a point input such as Center: [x, y], 0-1, origin bottom-left."))


@tool(EDIT_RESOLVE, title="Keyframe a Fusion input")
def keyframe_fusion(
    index: Annotated[int, Field(ge=0, description=(
        "0-based clip index on the track, as get_resolve_state(include_clips=true) lists it."))],
    input: Annotated[str, Field(min_length=1, description=(
        "Input ID, e.g. Size, Center, Opacity1, End (Text+ Write On), Angle. A wrong one is refused "
        "with similar names and the tool's keyable inputs."))],
    keys: Annotated[list[FusionKey] | None, Field(max_length=200, description=(
        "The keys; omit with clear=true."))] = None,
    track: Annotated[int, Field(ge=1, description="Video track (V1 = 1).")] = 1,
    fusion_tool: Annotated[str | None, Field(description=(
        "Tool name in the composition, e.g. Template or Transform1. Default: its Text+."))] = None,
    easing: Literal["linear", "ease_in_out"] = "ease_in_out",
    clear: Annotated[bool, Field(description="Remove the input's animation instead.")] = False,
    comp_index: Annotated[int | None, Field(ge=1, description="One-based if several.")] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Animate any number or point input of a Fusion tool in a title or Fusion clip that sits
    on the timeline (a Text+ added from the Effects library, a Fusion Composition), and
    read the keys back: trust `ok` and `mismatched`, then look with timeline_frames.

    A video clip needs a composition of its own and Resolve 21.2.2+ (earlier Free versions do
    not render script-made keys there): animate_clip(mode="fusion") makes one. add_title's
    compound titles open up from 21.2.2 on too.
    """
    for k in keys or []:
        if (k.value is None) == (k.point is None):
            raise ValueError("each key needs exactly one of value (a number) or point ([x, y])")
    return control.perform(
        lua_lib.snippet_keyframe_fusion(track, index, input,
                                        [(k.seconds, k.point if k.point is not None else k.value)
                                         for k in keys or []], fusion_tool, easing, clear, comp_index),
        None, channel)


_MOVES: dict[str, dict[str, Any]] = {}   # finished animate_clip renders


@tool(EDIT_RESOLVE, title="Animate a clip (zoom / pan)")
def animate_clip(
    index: Annotated[int, Field(ge=0, description=(
        "0-based clip index on the track, as get_resolve_state(include_clips=true) lists it."))],
    track: Annotated[int, Field(ge=1, description="Video track of the clip (V1 = 1).")] = 1,
    mode: Annotated[Literal["render", "fusion", "dynamic_zoom"], Field(description=(
        "render: the move below, drawn with ffmpeg from the clip's source and laid over the clip "
        "on a free track (the clip itself stays). fusion: the same move as keyframes on the clip "
        "itself, at once and without a file; needs Resolve 21.2.2+ and stays within the clip's own "
        "frame (a vertical clip keeps its side bars). dynamic_zoom: Resolve's own Dynamic Zoom on the "
        "clip, a fixed slow move from 1.25x out to the full frame; zoom, center and easing do not "
        "apply."))] = "render",
    zoom_from: Annotated[float, Field(ge=1, le=8, description="1 = the clip as it sits in the frame.")] = 1.0,
    zoom_to: Annotated[float, Field(ge=1, le=8)] = 1.3,
    center_from: Annotated[list[float] | None, Field(min_length=2, max_length=2, description=(
        "[x, y] 0-1, origin bottom-left: the point of the picture kept mid-frame. Default the middle."))] = None,
    center_to: Annotated[list[float] | None, Field(min_length=2, max_length=2)] = None,
    easing: Literal["linear", "ease_in", "ease_out", "ease_in_out"] = "ease_in_out",
    remove: Annotated[bool, Field(description="fusion, dynamic_zoom: take it off again.")] = False,
    out_path: OutPath = None,
    overwrite: Overwrite = False,
    wait_seconds: JobWait = 45.0,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """A zoom or pan over a clip's length (Ken Burns, a slow push in, a move across).

    Resolve Free before 21.2.2 does not render Fusion moves made by script on video clips
    (measured on 21.2.0), so mode='render' draws the move outside: the clip's own source range, fitted
    to the timeline frame as Resolve fits it, as ProRes 422 HQ (10-bit, HLG / PQ tags
    kept), placed on a free track over the clip. Undo with remove_clips on that track.
    The clip's Inspector zoom / position / crop are not in the file (`warnings` says so).
    Check with timeline_frames. Long clips return status='running'; call again.
    """
    if mode == "dynamic_zoom":
        got = control.perform(lua_lib.snippet_clip_move(track, index, not remove), None, channel)
        if got.get("ok"):
            got = {"ok": got["properties"].get("DynamicZoomEnabled") is (not remove), "channel": got.get("channel"),
                   "clip": got["name"], "track": track, "index": index,
                   "dynamic_zoom": got["properties"].get("DynamicZoomEnabled"),
                   "next_step": "Look at the start and end of the clip with timeline_frames."}
        return got
    if mode == "fusion":
        got = control.perform(lua_lib.snippet_fusion_move(
            track, index, (zoom_from, zoom_to), tuple(center_from or (0.5, 0.5)),
            tuple(center_to or (0.5, 0.5)), easing, remove), None, channel)
        if got.get("ok") and not remove:
            got["next_step"] = "Look at the start and end of the clip with timeline_frames."
        return got
    if remove:
        raise ValueError("remove is for fusion and dynamic_zoom; a rendered move is removed with remove_clips.")
    clip = control.perform(lua_lib.snippet_clip_move(track, index), None, channel)
    if not clip.get("ok"):
        return clip
    if not clip.get("path") or not Path(clip["path"]).is_file():
        return {"ok": False, "error": f"Clip {index} on V{track} has no source file this server can read "
                                      f"({clip.get('path') or 'a title, generator or compound clip'})."}
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not (ffmpeg and ffprobe):
        raise RuntimeError("animate_clip(mode='render') needs ffmpeg and ffprobe on PATH.")
    fps = float(clip["fps"])
    # GetLeftOffset counts timeline frames, also for a 30 fps source on a 24 fps
    # timeline (measured on 21.2.0 Free against the source's own frames).
    move = clip_move.Move(
        source=clip["path"], in_seconds=float(clip["left_offset"] or 0) / fps,
        duration=float(clip["duration_seconds"]), fps=fps, width=int(clip["width"]), height=int(clip["height"]),
        zoom_from=zoom_from, zoom_to=zoom_to, center_from=tuple(center_from or (0.5, 0.5)),
        center_to=tuple(center_to or (0.5, 0.5)), easing=easing)
    move.check()
    warnings = []
    p = clip.get("properties") or {}
    changed = [k for k, v in p.items() if k != "DynamicZoomEnabled" and v is not None
               and v != (1 if k in ("ZoomX", "ZoomY") else 0)]   # False == 0 for the flips
    if changed:
        warnings.append("The clip's Inspector settings " + ", ".join(sorted(set(changed)))
                        + " are not in the rendered move, which starts from the source.")
    if p.get("DynamicZoomEnabled"):
        warnings.append("The clip has Dynamic Zoom on; the rendered move covers it (the clip stays underneath).")
    key = "move-" + hashlib.sha1(json.dumps(
        [repr(move), out_path, clip["timeline"], track, index, clip["start_seconds"]]).encode()).hexdigest()[:14]
    done = _MOVES.get(key)
    if done is not None and Path(done["path"]).is_file() and not _jobs.is_running(key):
        return {"status": "done", **done}
    if not _jobs.is_running(key):
        if out_path:
            out, reserved = _explicit_output(out_path, overwrite), False
        else:
            out, reserved = _default_output(clip["path"], f"{Path(clip['path']).stem} move", ".mov"), True
            if Path(out).resolve() == Path(clip["path"]).resolve():
                raise ValueError("refusing to write over the source")
    else:
        out, reserved = Path(), False

    def work(_report):
        result = _write_reserved(out, reserved, lambda dest: clip_move.render(move, dest, ffmpeg, ffprobe))
        target = control.perform(lua_lib.snippet_overlay_target(clip["start_seconds"], move.frames / fps),
                                 None, channel)
        if target.get("ok"):
            result["placed"] = control.perform(lua_lib.snippet_append_clips([{
                "path": result["path"], "in_seconds": 0.0, "duration_seconds": move.frames / fps,
                "track": target["track"], "media": "video", "record_seconds": clip["start_seconds"]}]),
                None, channel, timeout=60.0)
        else:
            result["placed"] = target
        result.update(clip=clip["name"], track=track, index=index, warnings=warnings,
                      next_step="Look at the start and end of the move with timeline_frames; undo it with "
                                "remove_clips on the track it was placed on.")
        _MOVES[key] = result
        return result

    job = _jobs.run(key, work, wait_seconds)
    if job["status"] == "running":
        return _job_running(job, "rendering the move", "animate_clip")
    return {"status": "done", **job["result"]}


@tool(EDIT_RESOLVE, title="Checkpoints and project backup")
def checkpoint(
    action: Annotated[Literal["save", "list", "restore", "export_project"], Field(description=(
        "save: copy the current timeline as a checkpoint (before risky edits). list: the "
        "checkpoints. restore: continue on a fresh copy of a checkpoint. export_project: write "
        "the whole project as a .drp backup file."))] = "save",
    label: Annotated[str | None, Field(description="save: checkpoint label; default date and time.")] = None,
    name: Annotated[str | None, Field(description="restore: the checkpoint's timeline name from list.")] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Undo for agents: Resolve's scripting API has no undo, so checkpoint before big changes.

    Checkpoints are timeline copies named "<timeline> · checkpoint <label>" in a
    "Checkpoints" bin; your current timeline stays current. restore never overwrites:
    it makes a "(restored)" copy of the checkpoint and switches to it.
    """
    import datetime as _dt
    stamp = _dt.datetime.now()
    backup = None
    if action == "save" and not label:
        label = stamp.strftime("%Y-%m-%d %H:%M:%S")
    if action == "export_project":
        backup = str(state_dir("backups") / f"project_{stamp.strftime('%Y%m%d-%H%M%S')}.drp")
    out = control.perform(lua_lib.snippet_checkpoint(action, label, name, backup), None, channel,
                          timeout=120.0)
    if action == "export_project" and out.get("channel") != "manual":
        f = Path(backup)
        out["size_bytes"] = f.stat().st_size if f.is_file() else 0
        out["ok"] = bool(out.get("ok")) and out["size_bytes"] > 0
        if not out["ok"]:
            out["error"] = out.get("error") or "Resolve reported success but no backup file was written."
    return out


def _mean_rgb(path: str) -> list[float] | None:
    """Average colour of an image, 0-255 per channel (ffmpeg area downscale to 1x1)."""
    try:
        proc = subprocess.run([frame_grab._ffmpeg_bin(), "-loglevel", "error", "-i", path, "-vf",
                               "scale=1:1:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                              capture_output=True, timeout=60)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return None
    return [float(b) for b in proc.stdout[:3]] if proc.returncode == 0 and len(proc.stdout) >= 3 else None


RGB = Annotated[list[float] | float | None, Field(description="One number for all channels, or [r, g, b].")]


@tool(EDIT_RESOLVE, title="Grade clips (CDL)")
def grade_clips(
    track: Annotated[int, Field(ge=1)] = 1,
    indices: Annotated[list[int] | None, Field(description=(
        "Clips as get_resolve_state(include_clips=true) lists them; omit for every clip."))] = None,
    slope: RGB = None,
    offset: RGB = None,
    power: RGB = None,
    saturation: Annotated[float | None, Field(ge=0, le=4, description="1 = unchanged.")] = None,
    node: Annotated[int, Field(ge=1, description="Color node that receives the CDL.")] = 1,
    copy_from: Annotated[int | None, Field(ge=0, description=(
        "Instead of numbers: copy this clip's grade (same track) onto the others."))] = None,
    verify: Annotated[bool, Field(description=(
        "Export each clip's middle frame before and after and report the colour change."))] = True,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Primary colour by numbers (ASC CDL: slope = gain, offset = lift, power = gamma,
    saturation) on one colour node, or copy one clip's grade to others ("match these").
    It replaces what is there and the old values cannot be read back: checkpoint first.

    Warmer: slope [1.06, 1, 0.94]; more contrast: power 1.1; punchier: saturation 1.15;
    a little brighter: offset 0.02. Resolve cannot read a CDL back, so `verify` compares
    the actual frames: `visible_change` false means nothing happened on screen.
    """
    if copy_from is None and all(v is None for v in (slope, offset, power, saturation)):
        raise ValueError("Give slope / offset / power / saturation, or copy_from.")
    with tempfile.TemporaryDirectory(prefix="grade-", dir=state_dir("stills")) as tmp:
        out = control.perform(
            lua_lib.snippet_grade_clips(track, indices, slope, offset, power, saturation, node,
                                        copy_from, tmp if verify else None),
            None, channel, timeout=45.0)
        if out.get("channel") == "manual" or not out.get("ok"):
            return out
        for row in out.get("clips", []):
            b = _mean_rgb(row.pop("before")) if row.get("before") else None
            a = _mean_rgb(row.pop("after")) if row.get("after") else None
            if b and a:
                row["mean_rgb_before"], row["mean_rgb_after"] = [round(x, 1) for x in b], [round(x, 1) for x in a]
                row["visible_change"] = max(abs(x - y) for x, y in zip(a, b)) >= 0.5
            elif verify:
                row["visible_change"] = None
                row["note"] = "could not export frames to verify; check with timeline_frames"
    rows = out.get("clips", [])
    out["applied"] = sum(1 for r in rows if r.get("applied"))
    if verify and rows and not any(r.get("visible_change") for r in rows):
        out["warning"] = ("No clip looks different after the grade: it may already have had these "
                          "values, or the node index is wrong. Check with timeline_frames.")
    return out


ClipIndices = Annotated[list[Annotated[int, Field(ge=0)]] | None, Field(min_length=1, description=(
    "0-based clip indices; omit for every clip on the track."))]


@tool(DESTRUCTIVE, title="Grade versions")
def grade_versions(
    action: Literal["list", "add", "load", "rename", "delete"] = "list",
    name: Annotated[str | None, Field(description="The version, e.g. 'warm'.")] = None,
    new_name: Annotated[str | None, Field(description="rename only.")] = None,
    kind: Annotated[Literal["local", "remote"], Field(description=(
        "local: the clip's own. remote: shared by every clip of the same source."))] = "local",
    indices: ClipIndices = None,
    track: Annotated[int, Field(ge=1)] = 1,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Keep several grades on a clip and switch between them. `delete` cannot be undone:
    confirm with the user first.

    To try a look without losing the grade: add a version (`current` says which one each clip
    shows then), grade_clips or apply_lut, look with timeline_frames, load another version to
    go back. Names are checked on every clip before anything changes, and the version a clip
    is showing is not deleted. Version 1 is Resolve's name for the first one.
    """
    return control.perform(lua_lib.snippet_grade_versions(action, name, new_name, kind, track, indices),
                           None, channel)


@tool(DESTRUCTIVE, title="Colour groups")
def color_groups(
    action: Annotated[Literal["list", "assign", "unassign", "rename", "delete"], Field(description=(
        "assign makes the group if there is none by that name."))] = "list",
    group: Annotated[str | None, Field(description="Exact name; not for list and unassign.")] = None,
    new_name: Annotated[str | None, Field(description="rename only.")] = None,
    indices: ClipIndices = None,
    track: Annotated[int, Field(ge=1)] = 1,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Colour groups: clips of one scene or camera that share a pre-clip and post-clip grade.
    `delete` takes the group's shared grade with it: confirm with the user first.

    A clip is in one group at most: `was` names the one it left. The shared grade itself is
    made by the user on the Color page (node editor set to Group Pre-Clip or Post-Clip).
    """
    return control.perform(lua_lib.snippet_color_groups(action, group, new_name, track, indices),
                           None, channel)


@tool(EDIT_RESOLVE, title="Colour nodes")
def color_nodes(
    action: Literal["list", "enable", "disable"] = "list",
    nodes: Annotated[list[Annotated[int, Field(ge=1)]] | None, Field(description="Node numbers, from 1.")] = None,
    label: Annotated[str | None, Field(description=(
        "Instead of nodes: every node with this label, whatever its number on each clip."))] = None,
    indices: ClipIndices = None,
    track: Annotated[int, Field(ge=1)] = 1,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """List the colour nodes of clips (label, tools, LUT), or switch nodes on and off, e.g. to
    compare with and without a look. Resolve cannot read a node's switch back: check with
    timeline_frames.

    A node missing on one clip changes nothing on any.
    """
    return control.perform(lua_lib.snippet_color_nodes(action, nodes, label, track, indices), None, channel)


@tool(DESTRUCTIVE, title="Save a clip's grade")
def save_grade(
    index: Annotated[int, Field(ge=0, description="0-based clip index on the track.")],
    to: Annotated[Literal["still", "drx", "lut"], Field(description=(
        "still: in Resolve's gallery. drx: the whole grade as a file. lut: its colour as a LUT file."))] = "still",
    track: Annotated[int, Field(ge=1)] = 1,
    out_path: Annotated[str | None, Field(description=(
        "drx / lut: the file; defaults to resolve-pilot's exports folder."))] = None,
    lut_format: Annotated[Literal[tuple(lua_lib.LUT_TYPES)], Field(description=(  # type: ignore[valid-type]
        "Cube size, or Panasonic vlt."))] = "cube33",
    album: Annotated[str | None, Field(description="still: album, made if missing; default the current one.")] = None,
    label: Annotated[str | None, Field(description="still: its label.")] = None,
    overwrite: Overwrite = False,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Save one clip's grade: a still in the gallery, a .drx file, or a LUT for other clips,
    projects and programs.

    A LUT holds colour only: windows, keys, blur, grain and keyframes are lost, so use drx to
    keep the grade whole. Put a LUT on clips with apply_lut, a .drx with
    run_lua(snippet='grade_from_drx'). A still or .drx is taken at the clip's middle on the
    Color page, so nothing may cover the clip there; page and playhead are put back.
    """
    if to == "still":
        if out_path:
            raise ValueError("A still goes to the gallery; out_path is for to='drx' or 'lut'.")
        return control.perform(
            lua_lib.snippet_save_grade(index, track, to, None, lut_format, album, label), None, channel)
    suffix = ".drx" if to == "drx" else ".vlt" if lut_format == "vlt" else ".cube"
    target = None
    if out_path:
        target = Path(out_path).expanduser().absolute()
        if target.suffix.lower() != suffix:
            target = target.with_name(target.name + suffix)
        if target.exists() and not overwrite:
            raise ValueError(f"{target} already exists. Pass overwrite=true to replace it, or another out_path.")
    # Resolve writes into a folder of ours and names a .drx itself; the file is moved from there.
    folder = Path(tempfile.mkdtemp(prefix="grade-", dir=state_dir("exports")))
    keep = False
    try:
        out = control.perform(
            lua_lib.snippet_save_grade(index, track, to, str(folder if to == "drx" else folder / f"grade{suffix}"),
                                       lut_format, album, label), None, channel)
        if out.get("channel") == "manual":
            keep, out["written_to"] = True, str(folder)
            return out
        made = [f for f in sorted(folder.iterdir()) if f.suffix.lower() == suffix and f.stat().st_size]
        if not out.get("ok"):
            return out
        if not made:
            return {**out, "ok": False, "error": f"Resolve reported success, but wrote no {suffix} file."}
        if target:
            target.parent.mkdir(parents=True, exist_ok=True)
        else:
            target = _default_output(None, f"{out.get('name') or 'clip'} grade", suffix)
        shutil.move(str(made[0]), str(target))
        return {**out, "path": str(target), "size_bytes": target.stat().st_size}
    finally:
        if not keep:
            shutil.rmtree(folder, ignore_errors=True)


@tool(EDIT_RESOLVE, title="Make a format version (9:16, 1:1, 4:5)")
def make_format_version(
    aspect: Annotated[Literal[tuple(lua_lib.ASPECTS)], Field(description=(  # type: ignore[valid-type]
        "9:16 Shorts/Reels/TikTok (1080x1920), 4:5 feed (1080x1350), 1:1 (1080x1080), 16:9."))] = "9:16",
    name: Annotated[str | None, Field(description="New timeline name; default '<timeline> 9x16'.")] = None,
    fill: Annotated[bool, Field(description=(
        "True: scale clips to fill the frame (centre crop). False: fit (letterbox)."))] = True,
    width: Annotated[int | None, Field(ge=16, le=16384, description="Custom size instead of the aspect preset.")] = None,
    height: Annotated[int | None, Field(ge=16, le=16384)] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Copy the current timeline at another frame size and switch to the copy; the original
    is untouched.

    Clips are centre-cropped to fill (fill=True). Then: look with timeline_frames, move
    subjects into frame per clip with set_clip_properties (Pan / ZoomX / ZoomY), redo titles
    listed in `recheck_graphics` with add_title (they were laid out for the old frame), and
    render with queue_render(format='mp4', codec='H264', width=..., height=...).
    """
    return control.perform(lua_lib.snippet_make_format_version(aspect, name, fill, width, height),
                           None, channel, timeout=45.0)


@tool(EDIT_RESOLVE, title="Projects: list, open, create")
def manage_projects(
    action: Literal["list", "open", "create"] = "list",
    name: Annotated[str | None, Field(description="open / create: the project's name.")] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """List projects. Opening or creating saves and replaces the current project, so confirm the switch.

    Opening or creating replaces the open project: it is saved first (`saved_previous`),
    and if that fails while it has timelines nothing is switched. Ask before leaving a
    project the user is working in. Right after Resolve starts, an untitled project is
    open; open the one you need.
    """
    return control.perform(lua_lib.snippet_manage_projects(action, name), None, channel)


@tool(EDIT_RESOLVE, title="Timelines: list, open, rename, duplicate")
def manage_timelines(
    action: Literal["list", "open", "rename", "duplicate"] = "list",
    name: Annotated[str | None, Field(description="The timeline to act on (from list).")] = None,
    new_name: Annotated[str | None, Field(description="rename / duplicate: the new name.")] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Every timeline in the open project (duration, fps, size, which is current), and
    switching to, renaming or duplicating one. duplicate keeps you on the current timeline."""
    return control.perform(lua_lib.snippet_manage_timelines(action, name, new_name), None, channel)


@tool(EDIT_RESOLVE, title="Markers: list, delete, update")
def edit_markers(
    action: Literal["list", "delete", "update"] = "list",
    frames: Annotated[list[int] | None, Field(description="Marker positions, frames from the timeline start.")] = None,
    seconds: Annotated[list[float] | None, Field(description="...or seconds from the timeline start.")] = None,
    color: Annotated[str | None, Field(description="Only markers of this color.")] = None,
    custom_data_prefix: Annotated[str | None, Field(description="Only markers whose customData starts with this.")] = None,
    name: Annotated[str | None, Field(description="update: new name.")] = None,
    note: Annotated[str | None, Field(description="update: new note.")] = None,
    new_color: Annotated[str | None, Field(description="update: new color.")] = None,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """Read and tidy the current timeline's markers (add them with add_markers). delete and
    update cannot be undone: confirm with the user first.

    Selectors combine (frames/seconds AND color AND prefix). delete needs a selector, so
    it never clears everything by accident. update rewrites name / note / color in place.
    """
    return control.perform(lua_lib.snippet_edit_markers(action, frames, seconds, color, custom_data_prefix,
                                                        name, note, new_color), None, channel)


class ChapterIn(BaseModel):
    seconds: float = Field(ge=0)
    title: str


def _plan_chapters(plan_id: str) -> tuple[list[chapters_lib.Chapter], float]:
    """A chapter at every named clip of the plan, where export_fcpxml puts that clip."""
    plan = store.load_plan(plan_id)
    spec = roughcut.plan_to_timeline_spec(plan)
    lay = fcpxml_export.layout(spec)
    found = [chapters_lib.Chapter(lay.bounds[i] / spec.fps, c.name.strip())
             for i, c in enumerate(plan.clips) if c.name and c.name.strip()]
    return found, lay.total_frames / spec.fps


@tool(WRITE_FILES, title="Export YouTube chapters")
def export_chapters(
    plan_id: Annotated[str | None, Field(description="A chapter at each named clip of this plan.")] = None,
    chapters: Annotated[list[ChapterIn] | None, Field(description="Or the chapters themselves.")] = None,
    marker_color: Annotated[str | None, Field(description="Timeline markers (the default): only this color.")] = None,
    custom_data_prefix: Annotated[str | None, Field(description="...or only these customData.")] = None,
    duration_seconds: Annotated[float | None, Field(ge=0, description=(
        "Video length, to check the last chapter (from the plan with plan_id)."))] = None,
    intro_title: Annotated[str, Field(description="Put at 0:00 when nothing starts there.")] = "Intro",
    out_path: Annotated[str | None, Field(description="Also write the text here.")] = None,
    overwrite: Overwrite = False,
    channel: Channel = "auto",
) -> dict[str, Any]:
    """YouTube chapters for the video description: `0:00 Intro`, `1:24 The climb`, ...

    From timeline markers (a marker's name, else its note, is the title), a plan's named
    clips, or a list. YouTube shows chapters only if the first is at 0:00, there are at
    least 3 and each lasts at least 10 s: what breaks this is repaired and listed in
    `changes`; what cannot be is in `problems` (`valid` false). Paste `text` as it is.
    """
    if plan_id is not None and chapters is not None:
        raise ValueError("Pass plan_id or chapters, not both.")
    source: dict[str, Any]
    duration = duration_seconds
    if chapters is not None:
        found = [chapters_lib.Chapter(c.seconds, c.title) for c in chapters]
        source = {"source": "chapters"}
    elif plan_id:
        found, plan_duration = _plan_chapters(plan_id)
        duration = plan_duration if duration is None else duration
        source = {"source": "plan", "plan_id": plan_id}
    else:
        out = control.perform(lua_lib.snippet_edit_markers("list", color=marker_color,
                                                           custom_data_prefix=custom_data_prefix),
                              None, channel)
        if out.get("channel") == "manual" or not out.get("ok"):
            return out
        found = [chapters_lib.Chapter(float(m["seconds"]), str(m.get("name") or m.get("note") or ""))
                 for m in out.get("markers") or []]
        source = {"source": "timeline markers", "channel": out["channel"], "timeline": out.get("timeline")}
    result = {**source, **chapters_lib.youtube_chapters(found, duration, intro_title)}
    if duration is None:
        result["note"] = "The last chapter's length was not checked: pass duration_seconds."
    if out_path:
        target = _explicit_output(out_path, overwrite)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(result["text"] + "\n", encoding="utf-8")
        result["path"] = str(target)
    return result


class TimelinePosition(BaseModel):
    seconds: float | None = Field(None, ge=0, description="Offset from the timeline start.")
    frame: int | None = Field(None, ge=0, description="Frame offset from the timeline start.")

    @model_validator(mode="after")
    def _one(self) -> "TimelinePosition":
        if (self.seconds is None) == (self.frame is None):
            raise ValueError("give exactly one of seconds or frame")
        return self


@tool(_hints(read_only=False, idempotent=True), title="Timeline frames")
def timeline_frames(
    positions: Annotated[list[TimelinePosition], Field(min_length=1, max_length=24, description=(
        'Where to look, from the timeline start: [{"seconds": 12.5}, {"frame": 300}].'))],
    layout: Layout = "separate",
    width: FrameWidth = 640,
    channel: Channel = "auto",
    keep_files: KeepFiles = False,
) -> CallToolResult:
    """See the edit the way Resolve renders it: grades, LUTs, titles, effects, transitions.

    Use it to verify what you changed (a LUT, a title, a cut point). Unlike grab_frames,
    which reads source files, this exports frames of the current timeline from inside
    Resolve, on any OS. The playhead and page are put back afterwards. Needs a live
    channel (Studio, bridge or console). `same_picture` lists positions that came back as
    the very same picture: right for a still stretch, otherwise ask for them again.
    """
    rows = [p.model_dump(exclude_none=True) for p in positions]
    with tempfile.TemporaryDirectory(prefix="stills-", dir=state_dir("stills")) as tmp:
        folder = Path(tmp)
        out = control.perform(lua_lib.snippet_export_timeline_stills(rows, tmp),
                              lambda: _studio().export_timeline_stills(rows, tmp),
                              channel, timeout=30.0 + 5.0 * len(rows))
        if out.get("channel") == "manual":
            out["note"] = ("timeline_frames needs a live connection to Resolve; set up the bridge "
                           "with setup_bridge, or use grab_frames on the source files instead.")
            out.pop("lua_code", None)
            out["ok"] = False
            return _content(out)
        frames, labels, dropped = [], [], []
        first_with: dict[str, int] = {}
        same: list[list[int]] = []
        for row in out.get("stills", []):
            png = Path(row["path"]) if row.get("path") else None
            if not row.get("ok") or png is None or not png.is_file():
                dropped.append({"index": row["index"], "seconds": _r(row["seconds"]),
                                "reason": row.get("error") or "no still was written"})
                continue
            digest = hashlib.sha1(png.read_bytes()).hexdigest()
            if first_with.setdefault(digest, row["index"]) != row["index"]:
                same.append([first_with[digest], row["index"]])
            jpg = folder / f"frame_{row['index']:03d}.jpg"
            proc = subprocess.run(frame_grab._frame_cmd(png, 0.0, jpg, width),
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
            if proc.returncode != 0 or not jpg.is_file():
                dropped.append({"index": row["index"], "seconds": _r(row["seconds"]),
                                "reason": "could not convert the still: " + proc.stderr.strip()[:200]})
                continue
            frames.append(frame_grab.Frame(index=row["index"], pts_seconds=row["seconds"], path=str(jpg)))
            labels.append(f"{row['timecode']} (t={row['seconds']:.2f}s, frame {row['frame']})")
        header = {"ok": True, "channel": out["channel"], "timeline": out.get("timeline"),
                  "fps": out.get("fps"), "drop_frame": out.get("drop_frame"), "layout": layout,
                  "requested": len(rows), "dropped": dropped}
        if same:
            # Seen once on 21.2.0 Free: two positions, the first one's picture twice.
            header["same_picture"] = same
            header["note"] = ("Resolve wrote the very same picture for these pairs of positions "
                              "(indexes). That is right where the picture stands still; if it should "
                              "differ, Resolve had not drawn the new frame yet: ask for them again.")
        return _frames_result(header, frames, labels, layout, folder, keep_files, "timeline_frames")


RENDER_STATUS_MAX_WAIT = 45.0   # per call, inside the 60 s tool timeout many MCP clients use


@tool(READ, title="Render status")
def render_status(
    wait_seconds: Annotated[float, Field(ge=0, le=3600)] = 0.0,
    channel: Channel = "auto",
    job_id: Annotated[str | None, Field(min_length=1)] = None,
) -> dict[str, Any]:
    """Poll up to 45s. Without job_id, done means queue idle. For one job check succeeded.

    With job_id, done means terminal (including failure and cancellation). A missing
    job or an idle queue with a Ready job does not establish successful completion.
    """
    if job_id is not None and not job_id.strip():
        raise ValueError("A non-empty job_id is required")
    deadline = time.monotonic() + min(wait_seconds, RENDER_STATUS_MAX_WAIT)
    code = lua_lib.snippet_render_status(job_id)
    while True:
        out = control.perform(code, lambda: _studio().render_jobs_status(job_id), channel)
        if out.get("channel") == "manual":
            return out
        busy = bool(out.get("rendering"))
        if job_id is None:
            # Existing clients use done to wait for the queue to become idle.
            out["done"] = not busy
        else:
            if not out.get("ok"):
                return out
            jobs = out.get("jobs") or []
            if not jobs:
                return dict(out, ok=False, job_id=job_id, status="missing", done=False, succeeded=None)
            status = jobs[0].get("status") or "unknown"
            state = status.lower()
            success = state in ("complete", "completed")
            failure = state in ("failed", "cancelled", "canceled", "error")
            out.update(status=status, queue_idle=not busy, done=success or failure,
                       succeeded=success if success or failure else None, ok=not failure)
        if out["done"] or not busy or time.monotonic() >= deadline:
            return out
        time.sleep(min(2.0, max(0.1, deadline - time.monotonic())))


@tool(READ, title="Screenshot Resolve (macOS)")
def screenshot_resolve(
    width: Annotated[int, Field(ge=320, le=3840, description="Downscale to this pixel width (never upscaled).")] = 1280,
    focus_first: Annotated[bool, Field(description=(
        "Bring Resolve to the front if none of its windows is on screen."))] = True,
    keep_files: KeepFiles = False,
) -> CallToolResult:
    """See Resolve's UI: capture its main window as an image. macOS only.

    Use it to check what the user sees (page, dialogs, timeline, viewer) after acting
    through the UI tools. Needs Screen Recording permission for the app running this
    server; without it (or with Resolve minimized) you get ok=false and what to do,
    never a blank or old image.
    """
    if not _platform_supports_ui():
        return _screen_error(f"screenshot_resolve is macOS only (this is {platform.system()}).",
                             "Use get_resolve_state to inspect Resolve instead.")
    from resolve_pilot.ui_automation import screen
    if screen._quartz() is None:
        return _screen_error("pyobjc's Quartz module is not installed.",
                             "Install the UI extra: pip install 'davinci-resolve-mcp-free[ui]' "
                             "(or pip install -e '.[ui]' in a checkout), then restart the server.")
    if not screen.screen_recording_available():
        from resolve_pilot.ui_automation.permissions import permission_hint
        return _screen_error(
            "Screen Recording permission is not granted to the app running resolve-pilot.",
            permission_hint("Screen Recording"))
    onscreen, every = screen.find_resolve_windows()
    if not every:
        return _screen_error("No DaVinci Resolve window found.", "Is Resolve running? Ask the user to open it.")
    if not onscreen and focus_first:
        from resolve_pilot.ui_automation import applescript
        applescript.focus_resolve()
        onscreen, every = screen.find_resolve_windows()
    if not onscreen:
        return _screen_error("DaVinci Resolve's windows are minimized or on another Space.",
                             "Ask the user to bring Resolve onto the current screen, then retry.",
                             windows=len(every))
    window = max(onscreen, key=lambda w: float(w["bounds"].get("Width", 0)) * float(w["bounds"].get("Height", 0)))
    with tempfile.TemporaryDirectory(prefix="resolve-pilot-screen-") as tmp:
        captured = Path(tmp) / "capture.png"
        if not screen.capture_window(window["id"], captured):
            return _screen_error("Capturing the Resolve window failed.",
                                 "Check Screen Recording permission and that Resolve is visible, then retry.")
        native = screen.png_size(captured)
        if native is None:
            return _screen_error("The capture is not a readable PNG.", "Retry; if it persists, restart Resolve.")
        final = captured
        if native[0] > width:
            final = Path(tmp) / "resolve.png"
            proc = subprocess.run(["sips", "--resampleWidth", str(width), str(captured), "--out", str(final)],
                                  capture_output=True, text=True, timeout=30.0, check=False)
            if proc.returncode != 0 or screen.png_size(final) is None:
                return _screen_error("Downscaling the screenshot failed.", "Retry with a larger width.")
        returned = screen.png_size(final)
        bounds = window["bounds"]
        header = {
            "ok": True, "window_id": window["id"], "window_name": window["name"], "bounds": bounds,
            "native_px": {"width": native[0], "height": native[1]},
            "returned_px": {"width": returned[0], "height": returned[1]},
            # Screen points per returned pixel: x_screen = bounds.X + x_image * this.
            "points_per_pixel": round(float(bounds.get("Width", 0)) / returned[0], 4),
        }
        _remember_frames(header, [final], "screenshot_resolve", keep_files)
        return _content(header, f"Resolve window '{window['name']}' ({returned[0]}x{returned[1]})", final)


@tool(EDIT_RESOLVE, title="Open an AI feature (macOS)")
def open_ai_feature(
    feature: Literal["magic_mask", "smart_reframe", "voice_isolation", "scene_cut_detection", "auto_subtitle"],
    target_aspect: Annotated[Literal["1:1", "9:16", "4:5", "16:9"], Field(description="smart_reframe only.")] = "9:16",
    intensity: Annotated[int, Field(ge=0, le=100, description="voice_isolation only.")] = 60,
    language: Annotated[str, Field(description="auto_subtitle only.")] = "en",
) -> dict[str, Any]:
    """Open one of Resolve's AI tools for the user to finish (they need a GUI click).

    Several are Studio-only or Inspector-only depending on the Resolve version; then the
    result is ok=false with manual steps to relay. macOS only.
    """
    _require_macos("open_ai_feature")
    from resolve_pilot.ui_automation import ai_features as ai
    calls = {
        "magic_mask": (ai.trigger_magic_mask_person,),
        "smart_reframe": (ai.trigger_smart_reframe, target_aspect),
        "voice_isolation": (ai.trigger_voice_isolation, intensity),
        "scene_cut_detection": (ai.trigger_scene_cut_detection,),
        "auto_subtitle": (ai.trigger_auto_subtitle, language),
    }
    fn, *args = calls[feature]
    return {"feature": feature, **_ui_call(fn, *args)}


# ────────────────────────────────────────────────────────────────────────────
# Resources: read-only context an agent can load without a tool call
# ────────────────────────────────────────────────────────────────────────────

_LIVE = ["studio", "bridge", "console", "manual"]
_LUA_ONLY = ["bridge", "console", "manual"]  # no Studio Python path
# How each tool reaches Resolve, where the `channel` parameter does not say it all.
# Tools with a `channel` parameter default to _LIVE; tools without one need no Resolve.
_TOOL_CHANNELS: dict[str, list[str]] = {
    "run_lua": ["bridge", "console"],
    "reset_console": ["console"],
    "timeline_frames": ["studio", "bridge", "console"],
    "add_title": _LUA_ONLY,
    "insert_fusion_template": _LUA_ONLY,
    "duplicate_title": _LUA_ONLY,
    "set_fusion_inputs": _LUA_ONLY,
    "inspect_fusion": _LUA_ONLY,
    "checkpoint": _LUA_ONLY,
    "grade_clips": _LUA_ONLY,
    "grade_versions": _LUA_ONLY,
    "color_groups": _LUA_ONLY,
    "color_nodes": _LUA_ONLY,
    "save_grade": _LUA_ONLY,
    "make_format_version": _LUA_ONLY,
    "manage_timelines": _LUA_ONLY,
    "edit_markers": _LUA_ONLY,
    "export_chapters": _LUA_ONLY,
    "animate_clip": _LUA_ONLY,
    "keyframe_fusion": _LUA_ONLY,
    "set_transition": _LUA_ONLY,
    "clip_effects": _LUA_ONLY,
    "move_clips": _LUA_ONLY,
    "ripple_shift": _LUA_ONLY,
    "group_clips": _LUA_ONLY,
    "clip_takes": _LUA_ONLY,
    "mark_in_out": _LUA_ONLY,
    "render_versions": _LUA_ONLY,
    "manage_renders": _LUA_ONLY,
    "media_pool": _LUA_ONLY,
    "edit_media_pool": _LUA_ONLY,
    "make_word_captions": _LUA_ONLY,   # only with place, like make_overlay
    "make_overlay": _LUA_ONLY,   # only with place; the file itself needs no Resolve
    "open_page": _LIVE + ["macos_ui"],
    "screenshot_resolve": ["macos_ui"],
    "send_keystroke": ["macos_ui"],
    "menu_pick": ["macos_ui"],
    "open_ai_feature": ["macos_ui"],
}
_MACOS_ONLY = {"reset_console", "screenshot_resolve", "send_keystroke", "menu_pick", "open_ai_feature"}

_CHANNEL_NOTES = {
    "studio": "Resolve Studio's Python scripting API: direct control. Studio only.",
    "bridge": "The resolve-pilot Lua bridge running inside Resolve (Free and Studio). The user "
              "starts it once per session (setup_bridge installs it into Workspace > Scripts).",
    "console": "The server types the tool's Lua into Resolve's own Console window and reads the "
               "printed answer (macOS, Accessibility permission). For Resolve Free 21.1.2+, where "
               "the bridge cannot run; 'auto' picks it only there. Resolve stays in the "
               "background. Measured on 21.2.0 Free.",
    "manual": "Nothing live: the tool returns lua_code + instructions for the user to paste into "
              "Workspace > Console. Nothing changes until they do.",
    "macos_ui": "macOS Accessibility / screen capture of the Resolve window. macOS only; needs "
                "the permissions below.",
}

_EDITION_NOTES = {
    "free": "No external scripting API. resolve-pilot reaches Free through the Lua bridge "
            "(bridge channel) or paste-able Lua (manual channel). Studio-only features (some AI "
            "tools) may answer with an upgrade dialog, which blocks script calls until closed.",
    "studio": "The Python scripting API (studio channel) is used first; run_lua still needs the "
              "bridge.",
    "resolve_21_1_free": "From Resolve 21.1, Python scripting (and Resolve's own MCP server) are "
                         "Studio-only, Free's Console Lua loses io, os.execute, package and debug, "
                         "and Workspace > Scripts entries do nothing. Reported per patch release: "
                         "on 21.1.1 Free the bridge starts when setup_bridge's console_command "
                         "(dofile) is pasted into Workspace > Console; on 21.1.2 Free dofile, io "
                         "and ffi are gone too and the bridge cannot start. There the console "
                         "channel takes its place on macOS (measured on 21.2.0 Free); on Windows "
                         "and Linux only pasting by hand is left. Resolve 20.3.x Free still runs "
                         "the bridge; FCPXML export and the analysis tools work on any version.",
    "verified": "Bridge tools verified live on Resolve 20.3 Free (macOS); see resolve://traps for "
                "what each measurement turned up.",
}

_PLATFORM_NOTES = {
    "macos_only_tools": sorted(_MACOS_ONLY),
    "windows_linux": "No UI automation and no console channel: live control is the bridge (or "
                     "Studio's API). Resolve Free 21.1.2+ cannot run the bridge, so only pasting "
                     "lua_code and importing timeline files are left there. On Windows the "
                     "version is read from Resolve.exe; Free or Studio usually cannot be told.",
    "macos_permissions": "Accessibility (send_keystroke, menu_pick, open_ai_feature, page "
                         "shortcuts) and Screen Recording (screenshot_resolve). macOS checks them "
                         "against the app responsible for this server: the Python interpreter "
                         "(Python.app) that launched it, not the client app. The tools' errors "
                         "name the app to allow.",
}


def capabilities() -> dict[str, Any]:
    """Which tool works on which channel, plus edition and OS notes (resolve://capabilities)."""

    tools: dict[str, Any] = {}
    visible = _visible_tool_names()
    for name, (fn, ann) in _TOOLS.items():
        if visible is not None and name not in visible:
            continue
        hints = ann.model_dump(by_alias=True)
        if name in _TOOL_CHANNELS:
            channels = _TOOL_CHANNELS[name]
        else:
            channels = list(_LIVE) if "channel" in inspect.signature(fn).parameters else []
        tools[name] = {
            "channels": channels,
            "needs_resolve": bool(channels),
            "macos_only": name in _MACOS_ONLY,
            "read_only": bool(hints.get("readOnlyHint")),
            "destructive": bool(hints.get("destructiveHint")),
            "verified_live": verified.entry(name),
        }
    return {
        "server_version": __version__,
        "platform": platform.system(),
        "channel_order": "studio, then bridge, then console (only where the bridge cannot run), "
                         "then manual (channel='auto'); "
                         "resolve_pilot_status says which one is live",
        "channels": _CHANNEL_NOTES,
        "editions": _EDITION_NOTES,
        "platforms": _PLATFORM_NOTES,
        "tools": tools,
        "verification": "verified_live says where a tool was run in a real Resolve (version, "
                        "edition, OS, channel) and what that covered; null means not yet. "
                        + verified.UNTESTED,
        "known_traps": "resolve://traps",
    }


STATE_TIMEOUT_SECONDS = 5.0  # the bridge / Studio call itself
STATE_DEADLINE_SECONDS = 8.0  # the whole read, channel probing included


def _state_snapshot(timeout: float = STATE_TIMEOUT_SECONDS) -> dict[str, Any]:
    """get_resolve_state() without clips, or why there is nothing live; bounded by `timeout`."""
    not_connected = {
        "connected": False,
        "next_steps": [
            "Call resolve_pilot_status for the full picture.",
            "For live control (works in Resolve Free up to 21.1.1): setup_bridge(action='install'), "
            "then ask the user to click Workspace > Scripts > ResolvePilotBridge in Resolve.",
            "Without it, Resolve tools return Lua for the user to paste into Workspace > Console.",
        ],
    }
    try:
        channel = control.choose_channel("auto")
        if channel == "manual":
            return {**not_connected, "channel": "manual", "bridge": bridge.status().detail}
        # A resource read must not bring Resolve to the front. A quiet Console read
        # does not, so query once that path is ready; otherwise leave Resolve alone.
        if channel == "console" and not console._quiet.ready():
            return {"connected": True, "channel": "console",
                    "next_steps": ["Call get_resolve_state: a quiet Console read is not ready "
                                   "yet, so this resource does not query Resolve."]}
        args = dict(include_clips=False, track_type="video", track_index=1, include_markers=False)
        out = control.perform(lua_lib.snippet_get_state(**args),
                              lambda: _studio().resolve_state(**args), channel, timeout=timeout)
        return {"connected": True, **out}
    except Exception as e:
        return {**not_connected, "error": _explain(e)}


async def _bounded_state() -> str:
    import asyncio

    try:
        data = await asyncio.wait_for(asyncio.to_thread(_state_snapshot), STATE_DEADLINE_SECONDS)
    except asyncio.TimeoutError:
        data = {"connected": False,
                "error": f"Resolve did not answer within {STATE_DEADLINE_SECONDS:g}s. "
                         + bridge.MODAL_HINT,
                "next_steps": ["Call resolve_pilot_status."]}
    return json.dumps(data, ensure_ascii=False, indent=2)


def _register_resources() -> None:
    mcp.resource("resolve://traps", name="known-traps", title="Known Resolve traps",
                 description="Resolve behaviour that surprises scripts (measured or reported) and "
                             "what resolve-pilot does about each. Read before risky edits.",
                 mime_type="text/markdown")(traps.to_markdown)
    mcp.resource("resolve://capabilities", name="capabilities", title="Capability matrix",
                 description="Which tools work on which channel (studio / bridge / console / manual / "
                             "macos_ui), Free vs Studio and Resolve 21.1+ notes, OS and "
                             "permission notes.",
                 mime_type="application/json")(
        lambda: json.dumps(capabilities(), ensure_ascii=False, indent=2))
    mcp.resource("resolve://state", name="resolve-state", title="Resolve state (live)",
                 description="The open project and current timeline (get_resolve_state without "
                             "clips) when a channel is live; otherwise how to connect. Answers "
                             "within a few seconds.",
                 mime_type="application/json")(_bounded_state)

    for wf in list_workflows():
        if wf["name"] == "traps":  # already resolve://traps
            continue

        short = wf["name"].removeprefix("resolve-")

        def make(name: str):
            return lambda: get_workflow(name)
        mcp.resource(f"resolve://guide/{short}", name=f"guide-{short}",
                     title=f"Guide: {short}", description=wf["description"],
                     mime_type="text/markdown")(make(wf["name"]))

    def guide(name: str) -> str:
        return get_workflow(name)
    mcp.resource("resolve://guide/{name}", name="guide",
                 title="Workflow guide",
                 description="A workflow guide by name (short names work: rough-cut, subtitle, "
                             "live-control, traps, ...).",
                 mime_type="text/markdown")(guide)


_install_toolset_filter()
_register_resources()


# ────────────────────────────────────────────────────────────────────────────
# Prompts: each workflow guide as a ready-to-use prompt
# ────────────────────────────────────────────────────────────────────────────

def _register_prompts() -> None:
    for wf in list_workflows():
        if wf["name"] == "traps":  # reference, not a workflow; served as resolve://traps
            continue
        def make(name: str):
            def prompt(task: str = "") -> str:
                body = f"Follow this resolve-pilot workflow.\n\n{get_workflow(name)}"
                return body + (f"\n\n## The task\n{task}" if task else "")
            return prompt
        mcp.prompt(name=wf["name"], description=wf["description"])(make(wf["name"]))


_register_prompts()


def main() -> None:
    """Entry point for `python -m resolve_pilot.mcp_server` and the console script.

    `resolve-pilot selftest` tries the tools in the real Resolve instead of serving them.
    """
    find_mac_tools()
    if sys.argv[1:2] == ["selftest"]:
        from resolve_pilot import selftest
        sys.exit(selftest.main(sys.argv[2:]))
    mcp.run()


if __name__ == "__main__":
    main()
