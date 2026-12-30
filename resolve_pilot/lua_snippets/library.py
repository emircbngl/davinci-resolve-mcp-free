"""Curated Lua snippets for the DaVinci Resolve Console.

All snippets:
- Use only Resolve's built-in globals (resolve, fusion, bmd, app).
- Print a clear status line so the user can see they worked.
- ``return`` a table describing what happened, so the same code gives the
  agent structured results when it runs through the live bridge.
- Embed every caller-supplied value through :func:`to_lua`, so paths or names
  containing quotes, brackets or backslashes cannot break (or inject into) the Lua.
- Work in Free edition (Console is available) and Studio.

Every ``snippet_<name>`` function below is registered automatically; its
signature is what ``list_snippets`` advertises and ``render_snippet`` validates.
"""
from __future__ import annotations

import inspect
import math
import os
import re
from pathlib import Path
from typing import Any, Callable

# ────────────────────────────────────────────────────────────────────────────
# Python → Lua value encoding
# ────────────────────────────────────────────────────────────────────────────

_LUA_KEYWORDS = {
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function", "goto",
    "if", "in", "local", "nil", "not", "or", "repeat", "return", "then", "true",
    "until", "while",
}
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def lua_string(s: str) -> str:
    """Quote ``s`` as a Lua string literal (UTF-8 passes through untouched)."""
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif o < 32 or o == 127:
            out.append(f"\\{o:03d}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def to_lua(value: Any) -> str:
    """Encode a JSON-like Python value as a Lua expression."""
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Cannot encode non-finite number {value!r} for Lua")
        return repr(value)
    if isinstance(value, (str, Path)):
        return lua_string(str(value))
    if isinstance(value, (list, tuple)):
        return "{" + ", ".join(to_lua(v) for v in value) + "}"
    if isinstance(value, dict):
        parts = []
        for k, v in value.items():
            if v is None:
                continue
            key = str(k)
            if _IDENT_RE.match(key) and key not in _LUA_KEYWORDS:
                parts.append(f"{key} = {to_lua(v)}")
            else:
                parts.append(f"[{lua_string(key)}] = {to_lua(v)}")
        return "{" + ", ".join(parts) + "}"
    raise TypeError(f"Cannot encode {type(value).__name__} for Lua")


# ────────────────────────────────────────────────────────────────────────────
# Colors / names Resolve accepts
# ────────────────────────────────────────────────────────────────────────────

MARKER_COLORS = (
    "Blue", "Cyan", "Green", "Yellow", "Red", "Pink", "Purple", "Fuchsia",
    "Rose", "Lavender", "Sky", "Mint", "Lemon", "Sand", "Cocoa", "Cream",
)
CLIP_COLORS = (
    "Orange", "Apricot", "Yellow", "Lime", "Olive", "Green", "Teal", "Navy",
    "Blue", "Purple", "Violet", "Pink", "Tan", "Beige", "Brown", "Chocolate",
)
PAGES = ("media", "cut", "edit", "fusion", "color", "fairlight", "deliver")

# Kept for backwards compatibility with code that imported the old set.
_MARKER_COLORS = {c.lower() for c in MARKER_COLORS}


def _pick(value: str, allowed: tuple[str, ...], what: str) -> str:
    v = value.strip().lower()
    for a in allowed:
        if a.lower() == v:
            return a
    raise ValueError(f"Unknown {what}: {value!r}. Use one of: {', '.join(allowed)}")


def _validate_color(color: str) -> str:
    """Normalize a marker color name (case-insensitive)."""
    return _pick(color, MARKER_COLORS, "marker color")


def validate_clip_color(color: str) -> str:
    return _pick(color, CLIP_COLORS, "clip color")


# ────────────────────────────────────────────────────────────────────────────
# Registry
# ────────────────────────────────────────────────────────────────────────────

_SNIPPETS: dict[str, Callable[..., str]] = {}


def _snippet(fn: Callable[..., str]) -> Callable[..., str]:
    assert fn.__name__.startswith("snippet_")
    _SNIPPETS[fn.__name__[len("snippet_"):]] = fn
    return fn


_TIMELINE_PREAMBLE = """\
local project = resolve:GetProjectManager():GetCurrentProject()
local timeline = project and project:GetCurrentTimeline()
if not timeline then
  print("[resolve-pilot] No active timeline - open one on the Edit page first.")
  return {ok = false, error = "No active timeline. Open a timeline on the Edit page first."}
end
"""

_PROJECT_PREAMBLE = """\
local project = resolve:GetProjectManager():GetCurrentProject()
if not project then
  print("[resolve-pilot] No project is open.")
  return {ok = false, error = "No project is open in Resolve."}
end
"""

# GetItemListInTrack also returns transitions (e.g. Cross Dissolves from an FCPXML) as
# items. They have no media pool item and none of the transform properties that clips,
# titles and generators carry, so `clip_items` drops them. Measured on Resolve 20.3.
_CLIP_ITEMS = """\
local function is_transition(it)
  if it:GetMediaPoolItem() then return false end
  local props = it:GetProperty()
  return type(props) ~= "table" or props.Opacity == nil
end
local function clip_items(tl, kind, index)
  local out, transitions = {}, 0
  for _, it in ipairs(tl:GetItemListInTrack(kind, index) or {}) do
    if is_transition(it) then transitions = transitions + 1 else out[#out + 1] = it end
  end
  return out, transitions
end
"""

# For the colour tools, after _CLIP_ITEMS: the clips a call is about (every clip of the track
# without indices), or nil and what is wrong; and the one way they report a failure.
_TARGET_CLIPS = """\
local function target_clips(track, indices)
  local items, list = clip_items(timeline, "video", track), {}
  if #items == 0 then return nil, "V" .. track .. " has no clips" end
  if not indices then
    for i, it in ipairs(items) do list[i] = {index = i - 1, item = it} end
    return list
  end
  for i, index in ipairs(indices) do
    if not items[index + 1] then
      return nil, "V" .. track .. " has no clip " .. index .. " (it has " .. #items .. "). Nothing was changed"
    end
    list[i] = {index = index, item = items[index + 1]}
  end
  return list
end
local function failed(out, message)
  out.error = message
  print("[resolve-pilot] " .. message)
  return out
end
"""

# since(21, 2, 2): is this Resolve that version or later?
_SINCE = """\
local function since(...)
  local parts = {}
  for n in (resolve:GetVersionString() or ""):gmatch("%d+") do parts[#parts + 1] = tonumber(n) end
  for i, want in ipairs({...}) do
    local have = parts[i] or 0
    if have ~= want then return have > want end
  end
  return true
end
"""

# The composition frame under a clip's first frame. For titles and Fusion clips GetLeftOffset
# gives it up to 21.2.0 and returns nothing since 21.2.1, where the composition starts at the
# trimmed frame itself (RenderStart 24 after a trim of 24). On a video clip the left offset
# counts in the source instead: 24 while its new composition starts at 0 (21.2.2 Free).
_COMP_OFFSET = """\
local function comp_offset(it, comp)
  if not it:GetMediaPoolItem() then
    local ok, left = pcall(function() return (it:GetLeftOffset()) end)
    if ok and type(left) == "number" then return left end
  end
  local fine, attrs = pcall(function() return comp:GetAttrs() end)
  return fine and type(attrs) == "table" and tonumber(attrs.COMPN_RenderStart) or 0
end
-- The one title inside a compound clip and how many of its frames lie before the clip's
-- first frame; or nil and the number of pieces.
local function compound_piece(it)
  if type(it.GetCompoundClip) ~= "function" then return nil, 0 end
  local compound = it:GetCompoundClip()
  local inner = compound and compound:GetItemListInTrack("video", 1) or {}
  if #inner ~= 1 then return nil, #inner end
  return inner[1], (it:GetLeftOffset() or 0) - (inner[1]:GetStart() - compound:GetStartFrame())
end
"""

# A tool in the Fusion composition of a clip on the timeline: `target` is {item, comp, tool},
# plus the clip's `duration` and the composition frame under its first frame (`offset`),
# or nil with a result that says what there is to choose from. Without a tool name the first
# type list in `prefer` with exactly one match decides, among the tools that sit in no group:
# a template's group holds dozens of tools, further groups included.
# Video clips are refused before 21.2.2: Resolve Free 21.2.0 stores script-made Fusion changes
# on them but never renders them, 21.2.2 does. A title that add_title wrapped in a compound clip
# can be reached since 21.2.2 (GetCompoundClip); longer ones are made of several pieces there.
_FUSION_TARGET = _SINCE + _COMP_OFFSET + """\
local curve_types = {BezierSpline = true, XYPath = true, PolyPath = true}
local function fusion_target(track, index, comp_index, want_tool, prefer)
  local items = clip_items(timeline, "video", track)
  local it = items[index + 1]
  if not it then
    return nil, {ok = false, error = "V" .. track .. " has no clip " .. index .. " (it has " .. #items .. ")"}
  end
  local name = it:GetName()
  local mpi = it:GetMediaPoolItem()
  local path = mpi and mpi:GetClipProperty("File Path")
  if path and path ~= "" and not since(21, 2, 2) then
    return nil, {ok = false, error = "'" .. name .. "' is a video clip: Resolve Free before 21.2.2 does not render "
      .. "Fusion changes made by script on video clips. animate_clip moves a clip; this is for titles and Fusion clips."}
  end
  local count, duration, before = it:GetFusionCompCount() or 0, it:GetDuration(), 0
  if count == 0 and mpi then
    local inner, more = compound_piece(it)
    if inner then
      it, before = inner, more
      count = it:GetFusionCompCount() or 0
    elseif more > 1 then
      return nil, {ok = false, error = "'" .. name .. "' is a compound clip made of " .. more .. " pieces: "
        .. "place it again with add_title(editable=true) to change it as one title"}
    end
  end
  if count == 0 and path and path ~= "" then
    return nil, {ok = false, error = "'" .. name .. "' is a video clip without a Fusion composition: "
      .. "animate_clip(mode='fusion') moves it."}
  end
  if count == 0 then
    return nil, {ok = false, error = "'" .. name .. "' has no Fusion composition the API can reach. Titles of "
      .. "add_title are compound clips, which open up from Resolve 21.2.2 on; insert_fusion_template places an editable one."}
  end
  if (count > 1 and not comp_index) or (comp_index or 1) > count then
    local names, list = it:GetFusionCompNameList() or {}, {}
    for i = 1, count do list[i] = {comp_index = i, name = names[i]} end
    return nil, {ok = false, error = "'" .. name .. "' has " .. count .. " composition(s): choose comp_index",
      compositions = list}
  end
  local comp = it:GetFusionCompByIndex(comp_index or 1)
  if not comp then return nil, {ok = false, error = "Cannot open the composition of '" .. name .. "'"} end
  local target = {item = it, name = name, comp = comp, duration = duration, offset = comp_offset(it, comp) + before}
  local outer, inside, by_type = {}, {}, {}
  for key, t in pairs(comp:GetToolList(false) or {}) do
    if key ~= "__flags" then
      local list = t.ParentTool and inside or outer
      if not curve_types[t.ID] then list[#list + 1] = t.Name .. " (" .. t.ID .. ")" end
      if not t.ParentTool then
        by_type[t.ID] = by_type[t.ID] or {}
        table.insert(by_type[t.ID], t)
      end
      if want_tool and t.Name == want_tool then target.tool = t end
    end
  end
  table.sort(outer); table.sort(inside)
  local tools = {}   -- the first 40, those in no group first
  for _, list in ipairs({outer, inside}) do
    for _, n in ipairs(list) do if #tools < 40 then tools[#tools + 1] = n end end
  end
  if want_tool then
    if target.tool then return target end
    return nil, {ok = false, error = "no tool '" .. want_tool .. "' in the composition", tools = tools,
      tool_count = #outer + #inside}
  end
  for _, types in ipairs(prefer) do
    local found = {}
    for _, id in ipairs(types) do
      for _, t in ipairs(by_type[id] or {}) do found[#found + 1] = t end
    end
    if #found == 1 then target.tool = found[1] return target end
    if #found > 1 then break end
  end
  return nil, {ok = false, error = "name the tool with fusion_tool: the composition has no single one to pick",
    tools = tools, tool_count = #outer + #inside}
end
"""

# survey(skip): where every clip on the timeline is, by id, without those in `skip`, and how many
# transitions there are; moved_since(before, after): the names of those that moved or are gone.
_SURVEY = """\
local function survey(skip)
  local places, transitions = {}, 0
  for _, k in ipairs({"video", "audio", "subtitle"}) do
    for t = 1, timeline:GetTrackCount(k) do
      local clips, passes = clip_items(timeline, k, t)
      transitions = transitions + passes
      for _, it in ipairs(clips) do
        local id = it:GetUniqueId()
        if not skip[id] then places[id] = {it:GetName(), it:GetStart(), it:GetEnd(), k .. t} end
      end
    end
  end
  return places, transitions
end
local function moved_since(before, after)
  local names = {}
  for id, was in pairs(before) do
    local is = after[id]
    if not is or is[2] ~= was[2] or is[3] ~= was[3] or is[4] ~= was[4] then names[#names + 1] = was[1] end
  end
  return #names > 0 and names or nil
end
"""

# set_format(fmt, codec): choose the render format; nil, or a result that says what there is.
_SET_FORMAT = """\
local function set_format(fmt, codec)
  local function known(list)
    local names = {}
    for name, v in pairs(list or {}) do if name ~= "__flags" then names[#names + 1] = v end end
    table.sort(names)
    return names
  end
  -- accept the extension ("mp4") or Resolve's name ("MP4", "QuickTime")
  local formats, ext, code = project:GetRenderFormats() or {}, nil, nil
  for name, e in pairs(formats) do
    if name ~= "__flags" and (e:lower() == fmt:lower() or name:lower() == fmt:lower()) then ext = e end
  end
  if not ext then return {ok = false, error = "Unknown render format: " .. fmt, available_formats = known(formats)} end
  local codecs = project:GetRenderCodecs(ext) or {}
  for name, c in pairs(codecs) do
    if name ~= "__flags" and (c:lower() == codec:lower() or name:lower() == codec:lower()) then code = c end
  end
  if not (code and project:SetCurrentRenderFormatAndCodec(ext, code)) then
    return {ok = false, error = "Codec " .. codec .. " is not available for " .. ext, available_codecs = known(codecs)}
  end
end
"""

# Timeline fps as a number. Timeline:GetSetting returns "" when the timeline
# follows the project settings, hence the fallback chain.
_TIMELINE_FPS = (
    'local fps = tonumber(timeline:GetSetting("timelineFrameRate"))'
    ' or tonumber(project:GetSetting("timelineFrameRate")) or 24\n'
)


# ────────────────────────────────────────────────────────────────────────────
# Snippets
# ────────────────────────────────────────────────────────────────────────────

# Markers resolve-pilot may delete again carry customData starting with this.
OWNED_MARKER_PREFIX = "resolve-pilot:"


def validate_owned_prefix(prefix: str) -> str:
    """Only a specific resolve-pilot namespace may be replaced, never the user's markers."""
    if not prefix.startswith(OWNED_MARKER_PREFIX) or len(prefix) <= len(OWNED_MARKER_PREFIX):
        raise ValueError(f"replace prefix must start with {OWNED_MARKER_PREFIX!r} and name a namespace")
    return prefix


def normalize_markers(markers: list[dict]) -> list[dict]:
    """Validate marker dicts and fill defaults; shared by the Lua and Studio paths.

    Optional keys: ``duration_seconds`` (converted with the timeline fps inside Resolve,
    overrides ``duration``) and ``custom_data`` (Resolve's per-marker customData).
    """
    if not markers:
        raise ValueError("markers is empty")
    rows = []
    for i, m in enumerate(markers):
        if m.get("frame") is None and m.get("seconds") is None:
            raise ValueError(f"marker #{i} needs 'frame' or 'seconds'")
        row: dict[str, Any] = {
            "color": _validate_color(m.get("color") or "Blue"),
            "name": str(m.get("name") or f"Marker {i + 1}"),
            "note": str(m.get("note") or ""),
            "duration": max(1, int(m.get("duration") or 1)),
        }
        if m.get("frame") is not None:
            row["frame"] = int(m["frame"])
        else:
            row["seconds"] = float(m["seconds"])
            if not math.isfinite(row["seconds"]) or row["seconds"] < 0:
                raise ValueError(f"marker #{i} has an invalid time {m['seconds']!r}")
        if m.get("duration_seconds") is not None:
            ds = float(m["duration_seconds"])
            if not math.isfinite(ds) or ds <= 0:
                raise ValueError(f"marker #{i} has an invalid duration_seconds {ds!r}")
            row["duration_seconds"] = ds
        if m.get("custom_data"):
            row["custom_data"] = str(m["custom_data"])
        rows.append(row)
    return rows


# Frame index -> timecode string, drop-frame aware (29.97 / 59.94 DF skip frame numbers
# 0-1 / 0-3 at every minute except each tenth).
_TIMECODE_FN = """\
local function frames_to_tc(total, fps, df)
  local base = math.floor(fps + 0.5)
  if df then
    local drop = math.floor(base / 15)
    local per10, per1 = base * 600 - drop * 9, base * 60 - drop
    local tens, rem = math.floor(total / per10), total % per10
    total = total + drop * 9 * tens
    if rem > drop then total = total + drop * math.floor((rem - drop) / per1) end
  end
  local s = math.floor(total / base)
  return string.format("%02d:%02d:%02d%s%02d", math.floor(s / 3600), math.floor(s / 60) % 60,
    s % 60, df and ";" or ":", total % base)
end
"""

# Pages a still can be exported from. Not Deliver: ExportCurrentFrameAsStill fails there
# (measured on 21.2.0 Free), so the snippet goes to Edit for the stills and comes back.
_PLAYHEAD_PAGES = ("cut", "edit", "color", "fairlight")


@_snippet
def snippet_export_timeline_stills(positions: list[dict], out_dir: str) -> str:
    """Export the current timeline's frames (as rendered: grades, titles, effects) as PNGs.

    positions: [{"seconds": 1.5} or {"frame": 36}, ...], offsets from the timeline start.
    Moves the playhead for each still, then puts the playhead and page back.
    """
    rows = []
    for p in positions:
        if p.get("frame") is not None:
            rows.append({"frame": int(p["frame"])})
        elif p.get("seconds") is not None and math.isfinite(float(p["seconds"])):
            rows.append({"seconds": float(p["seconds"])})
        else:
            raise ValueError("each position needs a finite seconds or frame value")
    out_dir = os.path.expanduser(out_dir)
    return f"""-- resolve-pilot: export_timeline_stills
{_TIMELINE_PREAMBLE}{_TIMELINE_FPS}{_TIMECODE_FN}local positions, out_dir, sep = {to_lua(rows)}, {to_lua(out_dir)}, {to_lua(os.sep)}
local df = tostring(timeline:GetSetting("timelineDropFrameTimecode")) == "1"
local start, last = timeline:GetStartFrame(), timeline:GetEndFrame() - 1
local page = resolve:GetCurrentPage()
local playhead_pages = {to_lua(list(_PLAYHEAD_PAGES))}
local on_playhead_page = false
for _, p in ipairs(playhead_pages) do if p == page then on_playhead_page = true end end
if not on_playhead_page then resolve:OpenPage("edit") end
local before = timeline:GetCurrentTimecode()
local stills = {{}}
for i, pos in ipairs(positions) do
  local offset = pos.frame or math.floor(pos.seconds * fps + 0.5)
  local row = {{index = i - 1, frame = offset, seconds = offset / fps}}
  if offset < 0 or start + offset > last then
    row.ok = false
    row.error = "outside the timeline (0-" .. (last - start) .. " frames)"
  else
    row.timecode = frames_to_tc(start + offset, fps, df)
    if not timeline:SetCurrentTimecode(row.timecode) then
      row.ok = false
      row.error = "Resolve refused to move the playhead to " .. row.timecode
    else
      row.path = out_dir .. sep .. string.format("still_%03d.png", i - 1)
      row.ok = project:ExportCurrentFrameAsStill(row.path) and true or false
      if not row.ok then row.error = "ExportCurrentFrameAsStill failed" end
    end
  end
  stills[#stills + 1] = row
end
if before then timeline:SetCurrentTimecode(before) end
if not on_playhead_page and page then resolve:OpenPage(page) end
return {{ok = true, timeline = timeline:GetName(), fps = fps, drop_frame = df, stills = stills}}
"""


@_snippet
def snippet_render_status(job_id: str | None = None) -> str:
    """List render jobs with status and progress, and whether Resolve is rendering."""
    return f"""-- resolve-pilot: render_status
{_PROJECT_PREAMBLE}local jobs, wanted = {{}}, {to_lua(job_id)}
for _, job in ipairs(project:GetRenderJobList() or {{}}) do
  if not wanted or job.JobId == wanted then
    local st = project:GetRenderJobStatus(job.JobId) or {{}}
    local ms = st.EstimatedTimeRemainingInMs
    jobs[#jobs + 1] = {{job_id = job.JobId, name = job.RenderJobName, timeline = job.TimelineName,
      output = (job.TargetDir or "") .. {to_lua(os.sep)} .. (job.OutputFilename or ""),
      status = st.JobStatus, percent = st.CompletionPercentage,
      seconds_left = (ms and ms > 0) and ms / 1000 or nil, error = st.Error}}
  end
end
return {{ok = true, rendering = project:IsRenderingInProgress() and true or false, jobs = jobs}}
"""


@_snippet
def snippet_add_subtitles(srt_path: str, replace: bool = False) -> str:
    """Put an SRT on subtitle track 1 of the current timeline, at the SRT's own times."""
    srt_path = os.path.expanduser(srt_path)
    return f"""-- resolve-pilot: add_subtitles
{_TIMELINE_PREAMBLE}{_TIMELINE_FPS}local path, replace = {to_lua(srt_path)}, {to_lua(bool(replace))}
local mp = project:GetMediaPool()
local item
{_same_path_fn()}local function scan(folder)
  for _, c in ipairs(folder:GetClipList() or {{}}) do
    if not item and same_path(c:GetClipProperty("File Path"), path) then item = c end
  end
  for _, f in ipairs(folder:GetSubFolderList() or {{}}) do if not item then scan(f) end end
end
scan(mp:GetRootFolder())
local imported = false
if not item then
  local got = mp:ImportMedia({{path}})
  item = got and got[1]
  imported = item ~= nil
end
if not item then return {{ok = false, error = "Resolve could not import " .. path}} end
local kind = item:GetClipProperty("Type")
if kind ~= "Subtitle" then
  return {{ok = false, error = "Resolve did not read " .. path .. " as subtitles (Type: " .. tostring(kind) .. ")"}}
end
-- Without a subtitle track, AppendToTimeline silently adds nothing.
if (timeline:GetTrackCount("subtitle") or 0) == 0 then timeline:AddTrack("subtitle") end
local existing = timeline:GetItemListInTrack("subtitle", 1) or {{}}
local removed = 0
if #existing > 0 then
  if not replace then
    return {{ok = false, error = "Subtitle track 1 already has " .. #existing .. " captions. Pass " ..
      "replace=true to swap them for this file."}}
  end
  local before = #existing
  local page = resolve:GetCurrentPage()
  if page ~= "edit" then resolve:OpenPage("edit") end
  local deleted_ok = timeline:DeleteClips(existing, false)
  if page and page ~= "edit" then resolve:OpenPage(page) end
  local left = timeline:GetItemListInTrack("subtitle", 1) or {{}}
  removed = before - #left
  if #left > 0 then
    return {{ok = false, error = "Subtitle track 1 could not be cleared (DeleteClips returned " ..
      tostring(deleted_ok) .. "); " .. #left .. " captions are still there. Nothing was added.",
      removed = removed, timeline = timeline:GetName()}}
  end
end
-- Subtitles are appended at the PLAYHEAD (measured on 20.3), so park it on the first
-- frame and put it back afterwards. Only mediaPoolItem: adding startFrame/endFrame/
-- mediaType for a subtitle item crashes Resolve 20.3 (measured twice).
local playhead = timeline:GetCurrentTimecode()
timeline:SetCurrentTimecode(timeline:GetStartTimecode())
mp:AppendToTimeline({{{{mediaPoolItem = item}}}})
if playhead then timeline:SetCurrentTimecode(playhead) end
local start = timeline:GetStartFrame()
local cues = {{}}
for _, it in ipairs(timeline:GetItemListInTrack("subtitle", 1) or {{}}) do
  cues[#cues + 1] = {{start_seconds = (it:GetStart() - start) / fps, end_seconds = (it:GetEnd() - start) / fps,
    text = it:GetName()}}
end
return {{ok = #cues > 0, timeline = timeline:GetName(), fps = fps, imported = imported,
  media_pool_item = item:GetName(), removed = removed, cues = cues}}
"""


@_snippet
def snippet_insert_fusion_template(
    template_name: str,
    kind: str,
    start_seconds: float,
    duration_seconds: float | None = None,
    track: int | None = None,
) -> str:
    """Place an installed Fusion title or generator as a native item above V1.

    The current edit is never the destination of Resolve's ripple insert. Build
    one item on a temporary timeline, append its video at the requested frame,
    then decompose just that nest and check the resulting timeline item.
    """
    if (not isinstance(template_name, str) or not template_name.strip()
            or not template_name.isprintable()):
        raise ValueError("template_name must be a non-empty Effects Library name")
    if kind not in ("title", "generator"):
        raise ValueError("kind must be title or generator")
    if track is not None and (type(track) is not int or track < 2):
        raise ValueError("track must be an integer above V1")
    if (type(start_seconds) not in (float, int) or not math.isfinite(start_seconds)
            or start_seconds < 0):
        raise ValueError("start_seconds must be finite and non-negative")
    if duration_seconds is not None and (type(duration_seconds) not in (float, int)
                                         or not math.isfinite(duration_seconds)
                                         or duration_seconds <= 0):
        raise ValueError("duration_seconds must be finite and positive")
    return _template_script("insert_fusion_template", template_name, kind, start_seconds,
                            duration_seconds, track, "local prepare\n")


@_snippet
def snippet_duplicate_title(track: int, index: int, start_seconds: float, to_track: int | None = None) -> str:
    """Lay a copy of a title down at another time, on to_track or the lowest free track above V1."""
    if int(track) < 1 or int(index) < 0:
        raise ValueError("track is 1 or higher, index 0 or higher")
    if not (math.isfinite(start_seconds) and start_seconds >= 0):
        raise ValueError("start_seconds must be 0 or higher")
    if to_track is not None and int(to_track) < 2:
        raise ValueError("to_track must be 2 or higher; V1 holds the edit")
    args = dict(source=[int(track), int(index)], start=float(start_seconds),
                track=None if to_track is None else int(to_track), name="The title", kind="title")
    copy = _script("duplicate_title", args, "-- resolve-pilot: duplicate_title\n", _TIMELINE_PREAMBLE,
                   _TIMELINE_FPS, _CLIP_ITEMS)
    return copy + "local prepare\n" + _lua_file("insert_fusion_template")


def _lua_file(name: str) -> str:
    return Path(__file__).with_name(f"{name}.lua").read_text(encoding="utf-8")


def _script(name: str, args: dict[str, Any], *parts: str) -> str:
    """`<name>.lua` next to this file, after the shared parts it uses and its `args`."""
    return "".join(parts) + f"local args = {to_lua(args)}\n" + _lua_file(name)


def _template_script(title: str, name: str, kind: str, start: float, duration: float | None,
                     track: int | None, prepare: str) -> str:
    """insert_fusion_template.lua; `prepare` declares what is done to the new item (or nil)
    before it goes to the edit."""
    return _script("insert_fusion_template",
                   dict(name=name, kind=kind, start=start, duration=duration, track=track),
                   f"-- resolve-pilot: {title}\n", _TIMELINE_PREAMBLE, _TIMELINE_FPS, _CLIP_ITEMS, prepare)


# add_title's Lua for the look of a title: check_font, style_title, animate_title. They read the
# locals text's caller sets: inputs, center, want_font, want_style, anim, anim_s.
_TITLE_FN = """\
-- check font + style against what Fusion can load before building anything
local font_style, font_unchecked
local function check_font()
  if want_font then
    local fu = fusion or resolve:Fusion()
    local fm = fu and fu.FontManager
    local ok, fl = false, nil
    if fm then ok, fl = pcall(function() return fm:GetFontList() end) end
    if ok and type(fl) == "table" then
      local styles = fl[want_font]
      if not styles then
        local lower, last, near = want_font:lower(), want_font:match("(%S+)$"), {}
        for fam in pairs(fl) do
          local f = fam:lower()
          if f:find(lower, 1, true) or lower:find(f, 1, true) then near[#near + 1] = fam end
        end
        if #near == 0 and last then
          for fam in pairs(fl) do if fam:match("(%S+)$") == last then near[#near + 1] = fam end end
        end
        table.sort(near)
        return {ok = false, error = "Fusion has no font family '" .. want_font .. "'", similar_fonts = near}
      end
      local names = {}
      for s in pairs(styles) do names[#names + 1] = s end
      table.sort(names)
      if want_style then
        if not styles[want_style] then
          return {ok = false, error = "font '" .. want_font .. "' has no style '" .. want_style .. "'",
            styles = names}
        end
        font_style = want_style
      else
        for _, s in ipairs({"Regular", "Medium", "Book", "Normal", "W3", "W4", "Semibold", "Demibold",
            "Bold", "Light"}) do
          if not font_style and styles[s] then font_style = s end
        end
        font_style = font_style or names[1]
      end
    else
      font_style, font_unchecked = want_style, true -- no FontManager to ask: trust the caller
    end
  end
end
-- words and look of one Text+; the first one's values are read back into set_inputs
local set_inputs = {}
local function style_title(it, is_first)
  local comp = it:GetFusionCompByIndex(1)
  local tool = comp and (comp:FindTool("Template") or comp:FindToolByID("TextPlus"))
  if tool then
    for k, v in pairs(inputs) do tool:SetInput(k, v) end
    if center then tool:SetInput("Center", center) end
    -- Font first: Style is read within the current family
    if want_font then tool:SetInput("Font", want_font) end
    if font_style then tool:SetInput("Style", font_style) end
    if is_first then
      for k in pairs(inputs) do set_inputs[k] = tool:GetInput(k) end
      if want_font then set_inputs.Font, set_inputs.Style = tool:GetInput("Font"), tool:GetInput("Style") end
      if center then
        local c = tool:GetInput("Center")
        set_inputs.Center = type(c) == "table" and {c[1], c[2]} or c
      end
    end
  end
end
-- keys over the whole title, `need` frames long, that `items` (one or more Text+) make up
local function animate_title(items, need, sfps)
  if not anim then return nil end
  -- frames are title frames from 0; each piece gets the keys shifted to its own start
  local last = need - 1
  local a = math.max(1, math.min(math.floor(anim_s * sfps + 0.5), math.floor(last / 2)))
  local first_tool = items[1]:GetFusionCompByIndex(1):FindTool("Template")
  local size0 = tonumber(first_tool:GetInput("Size")) or 0.08
  local c0 = first_tool:GetInput("Center")
  local cx, cy = 0.5, 0.5
  if type(c0) == "table" then cx, cy = c0[1] or 0.5, c0[2] or 0.5 end
  local out_keys = {{last - a, 1}, {last, 0}}
  local plan = {}  -- input -> list of {frame, value, RH, LH}
  if anim == "fade" or anim == "slide_up" then
    plan.Opacity1 = {{0, 0, {a / 3, 1}}, {a, 1}, out_keys[1], out_keys[2]}
  elseif anim == "pop" then
    plan.Opacity1 = {{0, 0}, {math.max(1, math.floor(a / 2)), 1}, out_keys[1], out_keys[2]}
    plan.Size = {{0, 0, {a / 3, 1.8 * size0}}, {a, size0, nil, {-a / 3, 0}}}
  else  -- typewriter
    plan.Opacity1 = {{0, 1}, out_keys[1], out_keys[2]}
    plan.End = {{0, 0}, {a, 1}}
  end
  if anim == "slide_up" then plan.CenterY = {{0, cy - 0.08, {a / 3, 0.08}}, {a, cy}} end
  local read, animated = {}, 0
  local offset = 0
  for _, it in ipairs(items) do
    local d = it:GetDuration()
    if offset <= a or offset + d - 1 >= last - a then
      animated = animated + 1
      local comp = it:GetFusionCompByIndex(1)
      local tool = comp:FindTool("Template") or comp:FindToolByID("TextPlus")
      local splines = {}
      for input, keys in pairs(plan) do
        local t = {}
        for _, k in ipairs(keys) do t[k[1] - offset] = {k[2], RH = k[3], LH = k[4]} end
        local spline
        if input == "CenterY" then
          local path = comp:XYPath()
          tool.Center = path
          local xs = path.X:GetConnectedOutput():GetTool()
          spline = path.Y:GetConnectedOutput():GetTool()
          xs:SetKeyFrames({[0] = {cx}}, true)
        else
          spline = comp:BezierSpline()
          tool[input] = spline
        end
        spline:SetKeyFrames(t, true)
        splines[input == "CenterY" and "Center.Y" or input] = spline
      end
      for input, spline in pairs(splines) do
        local rows = read[input] or {}
        for f, k in pairs(spline:GetKeyFrames() or {}) do
          local g = f + offset
          if g >= 0 and g <= last then rows[g] = k[1] end
        end
        read[input] = rows
      end
    end
    offset = offset + d
  end
  local keys = {}
  for input, rows in pairs(read) do
    local list = {}
    for g, v in pairs(rows) do list[#list + 1] = {seconds = g / sfps, value = v} end
    table.sort(list, function(x, y) return x.seconds < y.seconds end)
    keys[input] = list
  end
  return {kind = anim, in_seconds = a / sfps, out_seconds = a / sfps, pieces_animated = animated, keys = keys}
end
local function font_warnings()
  if not font_unchecked then return nil end
  -- the title is built, but the Semibold trap may still be open: say so
  return {"Fusion's FontManager could not be asked, so font '" .. want_font .. "' with style '"
    .. tostring(set_inputs.Style) .. "' was not checked. If renders fail with \\"Font Not Found\\", "
    .. "call add_title again with a style this font has."}
end
"""


# add_title's animations: the way in on the first piece, a fade out on the last.
TITLE_ANIMATIONS = ("fade", "slide_up", "pop", "typewriter")


@_snippet
def snippet_add_title(
    text: str,
    start_seconds: float,
    duration_seconds: float,
    track: int | None = None,
    size: float | None = None,
    position: tuple[float, float] | None = None,
    color: tuple[float, float, float] | None = None,
    font: str | None = None,
    style: str | None = None,
    animation: str | None = None,
    animation_seconds: float = 0.5,
    editable: bool = False,
) -> str:
    """Overlay a Text+ title on the current timeline without touching other clips.

    InsertFusionTitleIntoTimeline is an INSERT edit on V1 (it splits and ripples the
    edit, measured on 20.3), so the title is built on a scratch timeline, wrapped in a
    compound clip and appended onto a free upper video track at start_seconds.

    Text+ keeps its Style (default "Semibold") when only Font changes, and a family
    without that style makes every render of the title fail ("Font Not Found: Heiti TC
    Semibold", measured on 21.1.1 free). So font and style are checked against
    Fusion's FontManager first, and a style the family really has is picked when none
    is given.

    `animation` keys the way in on the first Text+ piece and a fade out on the last (a
    title longer than one Text+ is several pieces): fade, slide_up, pop (grows with an
    overshoot) or typewriter (Text+ Write On). Keys are written with comp:BezierSpline()
    and SetKeyFrames(keys, true): AddModifier also keys the comp's current time
    (measured on 21.2.0 Free). Text+ keyframes reach the picture there; read back with
    GetKeyFrames.

    `editable` (Resolve 21.2.1+) places one Text+ of the full length straight on the track,
    the way insert_fusion_template does, instead of a compound clip.
    """
    if not text:
        raise ValueError("text must not be empty")
    if animation is not None and animation not in TITLE_ANIMATIONS:
        raise ValueError(f"animation must be one of {', '.join(TITLE_ANIMATIONS)}")
    if not (math.isfinite(animation_seconds) and 0.04 <= animation_seconds <= 5):
        raise ValueError("animation_seconds must be 0.04-5")
    if not (math.isfinite(start_seconds) and start_seconds >= 0):
        raise ValueError("start_seconds must be >= 0")
    if not (math.isfinite(duration_seconds) and 0 < duration_seconds <= 600):
        raise ValueError("duration_seconds must be > 0 and at most 600")
    if track is not None and int(track) < 2:
        raise ValueError("track must be 2 or higher; V1 holds the edit")
    inputs: dict[str, Any] = {"StyledText": text}
    if size is not None:
        if not 0 < size <= 1:
            raise ValueError("size is a fraction of the frame height, 0-1 (Text+ default 0.08)")
        inputs["Size"] = float(size)
    if color is not None:
        if len(color) != 3 or any(not 0 <= c <= 1 for c in color):
            raise ValueError("color is [r, g, b], each 0-1")
        inputs.update(Red1=float(color[0]), Green1=float(color[1]), Blue1=float(color[2]))
    if style and not font:
        raise ValueError("style needs font (the family the style belongs to)")
    center = None
    if position is not None:
        if len(position) != 2 or any(not 0 <= v <= 1 for v in position):
            raise ValueError("position is [x, y] in 0-1, origin bottom-left (0.5, 0.5 = centre)")
        center = [float(position[0]), float(position[1])]
    look = f"""local inputs, center = {to_lua(inputs)}, {to_lua(center)}
local want_font, want_style = {to_lua(font)}, {to_lua(style)}
local anim, anim_s = {to_lua(animation)}, {to_lua(float(animation_seconds))}
{_TITLE_FN}"""
    if editable:
        return _template_script("add_title", "Text+", "title", start_seconds, duration_seconds, track, look + """\
local refused = check_font()
if refused then return refused end
local function prepare(source, length)
  style_title(source, true)
  return {inputs = set_inputs, animation = animate_title({source}, length, fps), text_pieces = 1,
          editable = true, warnings = font_warnings()}
end
""")
    return f"""-- resolve-pilot: add_title
{_TIMELINE_PREAMBLE}{_TIMELINE_FPS}{_TIMECODE_FN}local text, start_s, dur_s = {to_lua(text)}, {to_lua(float(start_seconds))}, {to_lua(float(duration_seconds))}
local want_track = {to_lua(int(track) if track else None)}
{look}local refused = check_font()
if refused then return refused end
local mp = project:GetMediaPool()
local target = timeline
local tstart = target:GetStartFrame()
local rec = tstart + math.floor(start_s * fps + 0.5)
local page = resolve:GetCurrentPage()
if page ~= "edit" and page ~= "cut" then resolve:OpenPage("edit") end
local function finish(result)
  project:SetCurrentTimeline(target)
  if page and page ~= "edit" and page ~= "cut" then resolve:OpenPage(page) end
  return result
end
local name = "Title: " .. text:gsub("%s+", " "):sub(1, 40)
local scratch = mp:CreateEmptyTimeline("resolve-pilot title " .. tostring({{}}):match("0x(%x+)"))
if not scratch then return finish({{ok = false, error = "Resolve could not create a scratch timeline"}}) end
project:SetCurrentTimeline(scratch)
local sfps = tonumber(scratch:GetSetting("timelineFrameRate")) or fps
local sdf = tostring(scratch:GetSetting("timelineDropFrameTimecode")) == "1"
local need = math.max(1, math.floor(dur_s * sfps + 0.5))
local items, total = {{}}, 0
scratch:SetCurrentTimecode(scratch:GetStartTimecode())
while total < need and #items < 120 do
  local it = scratch:InsertFusionTitleIntoTimeline("Text+")
  if not it then break end
  style_title(it, #items == 0)
  items[#items + 1] = it
  total = total + it:GetDuration()
  scratch:SetCurrentTimecode(frames_to_tc(scratch:GetEndFrame(), sfps, sdf))
end
if #items == 0 then
  mp:DeleteTimelines({{scratch}})
  return finish({{ok = false, error = "Resolve did not insert a Text+ title (is the Fusion title available?)"}})
end
local anim_info = animate_title(items, need, sfps)
local cc = scratch:CreateCompoundClip(items, {{name = name}})
local cmpi = cc and cc:GetMediaPoolItem()
project:SetCurrentTimeline(target)
if not cmpi then
  mp:DeleteTimelines({{scratch}})
  return finish({{ok = false, error = "Resolve could not wrap the title in a compound clip"}})
end
-- keep the editable title in a "Titles" bin
local root, bin = mp:GetRootFolder(), nil
for _, f in ipairs(root:GetSubFolderList() or {{}}) do if f:GetName() == "Titles" then bin = f end end
bin = bin or mp:AddSubFolder(root, "Titles")
if bin then mp:MoveClips({{cmpi}}, bin) end
-- a free video track above V1 over [rec, rec + length)
local len = math.floor(need / sfps * fps + 0.5)
local function free(t)
  for _, it in ipairs(target:GetItemListInTrack("video", t) or {{}}) do
    if it:GetStart() < rec + len and it:GetEnd() > rec then return false end
  end
  return true
end
local track = want_track
if track then
  while target:GetTrackCount("video") < track do target:AddTrack("video") end
  if not free(track) then
    mp:DeleteTimelines({{scratch}})
    return finish({{ok = false, error = "V" .. track .. " already has a clip there; pick another track or time"}})
  end
else
  for t = 2, target:GetTrackCount("video") do if not track and free(t) then track = t end end
  if not track then target:AddTrack("video"); track = target:GetTrackCount("video") end
end
local got = mp:AppendToTimeline({{{{mediaPoolItem = cmpi, startFrame = 0, endFrame = need, trackIndex = track,
  recordFrame = rec}}}})
mp:DeleteTimelines({{scratch}})
local placed
for _, it in ipairs(target:GetItemListInTrack("video", track) or {{}}) do
  if it:GetStart() == rec then placed = it end
end
if not placed then
  return finish({{ok = false, error = "Resolve did not place the title on V" .. track, appended = got and #got or 0}})
end
local res = {{ok = true, timeline = target:GetName(), track = track, name = placed:GetName(),
  start_seconds = (placed:GetStart() - tstart) / fps, end_seconds = (placed:GetEnd() - tstart) / fps,
  media_pool_item = cmpi:GetName(), text_pieces = #items, inputs = set_inputs, animation = anim_info}}
res.warnings = font_warnings()
return finish(res)
"""


# Inspector settings a rendered move does not carry over (the file starts from the source).
_MOVE_PROPS = ("ZoomX", "ZoomY", "Pan", "Tilt", "RotationAngle", "FlipX", "FlipY", "CropLeft",
               "CropRight", "CropTop", "CropBottom", "DynamicZoomEnabled")


def snippet_clip_move(track: int, index: int, dynamic_zoom: bool | None = None) -> str:
    """One video clip as animate_clip needs it: its source file and range, the timeline's
    size and fps, and the Inspector settings a rendered move would leave out. With
    dynamic_zoom, Resolve's own Dynamic Zoom is switched on or off first and read back
    (its rectangles and its ease are not scriptable: DynamicZoomEase is stored, but the
    picture moved alike for 0-3, measured on 21.2.0 Free)."""
    if int(track) < 1 or int(index) < 0:
        raise ValueError("track is 1 or higher, index 0 or higher")
    return f"""-- resolve-pilot: clip_move
{_TIMELINE_PREAMBLE}{_TIMELINE_FPS}{_CLIP_ITEMS}local track, index, dz = {int(track)}, {int(index)}, {to_lua(dynamic_zoom)}
local items = clip_items(timeline, "video", track)
local it = items[index + 1]
if not it then
  return {{ok = false, error = "V" .. track .. " has no clip " .. index .. " (it has " .. #items .. ")"}}
end
if dz ~= nil then it:SetProperty("DynamicZoomEnabled", dz) end
local mpi = it:GetMediaPoolItem()
local props = {{}}
for _, k in ipairs({to_lua(list(_MOVE_PROPS))}) do props[k] = it:GetProperty(k) end
local function setting(k) return tonumber(timeline:GetSetting(k)) or tonumber(project:GetSetting(k)) end
local tstart = timeline:GetStartFrame()
return {{ok = true, timeline = timeline:GetName(), fps = fps, track = track, index = index,
  width = setting("timelineResolutionWidth"), height = setting("timelineResolutionHeight"),
  name = it:GetName(), start_seconds = (it:GetStart() - tstart) / fps,
  duration_seconds = (it:GetEnd() - it:GetStart()) / fps, left_offset = it:GetLeftOffset(),
  path = mpi and mpi:GetClipProperty("File Path") or nil,
  source_fps = mpi and tonumber(mpi:GetClipProperty("FPS") or "") or nil, properties = props}}
"""


FUSION_EASINGS = ("linear", "ease_in_out")


def _check_comp_index(comp_index: int | None) -> None:
    if comp_index is not None and (type(comp_index) is not int or comp_index < 1):
        raise ValueError("comp_index is 1 or higher")


def snippet_keyframe_fusion(track: int, index: int, input_name: str,
                            keys: list[tuple[float, Any]] | None = None, tool: str | None = None,
                            easing: str = "ease_in_out", clear: bool = False,
                            comp_index: int | None = None) -> str:
    """Keyframe one input of a Fusion tool in a title / Fusion clip on the timeline, and read
    the keys back. Numbers and points ([x, y]) only.

    Measured on 21.2.0 Free: keys on a Text+ title's comp reach the picture; on a video
    clip's comp they read back but never render, so video clips are refused. add_title's
    titles are compound clips, whose Text+ the API cannot reach (use add_title's
    animation). Keys are written with comp:BezierSpline() / comp:XYPath() and
    SetKeyFrames(keys, true) (AddModifier also keys the comp's current time); handles
    are relative {dt, dvalue}. `tool.Input = nil` removes the animation (clear), leaving
    the value at the comp's current time.
    """
    if int(track) < 1 or int(index) < 0:
        raise ValueError("track is 1 or higher, index 0 or higher")
    if not input_name:
        raise ValueError("input must not be empty")
    if easing not in FUSION_EASINGS:
        raise ValueError(f"easing must be one of {', '.join(FUSION_EASINGS)}")
    _check_comp_index(comp_index)
    rows: list[list[Any]] = []
    if not clear:
        if not keys:
            raise ValueError("keys must not be empty (or pass clear)")
        for sec, val in keys:
            if not (math.isfinite(float(sec)) and float(sec) >= 0):
                raise ValueError("key seconds must be >= 0")
            if isinstance(val, (list, tuple)):
                if len(val) != 2 or not all(math.isfinite(float(v)) for v in val):
                    raise ValueError("a point value is [x, y]")
                val = [float(val[0]), float(val[1])]
            elif not math.isfinite(float(val)):
                raise ValueError("a key value is a number or [x, y]")
            else:
                val = float(val)
            rows.append([float(sec), val])
    return f"""-- resolve-pilot: keyframe_fusion
{_TIMELINE_PREAMBLE}{_TIMELINE_FPS}{_CLIP_ITEMS}{_FUSION_TARGET}local input = {to_lua(input_name)}
local rows, ease, clear = {to_lua(rows)}, {to_lua(easing == "ease_in_out")}, {to_lua(bool(clear))}
local target, refused = fusion_target({int(track)}, {int(index)}, {to_lua(comp_index)}, {to_lua(tool)}, {{{{"TextPlus"}}}})
if not target then return refused end
local comp, tool = target.comp, target.tool
local found, names, similar = nil, {{}}, {{}}
for _, inp in pairs(tool:GetInputList() or {{}}) do
  local a = inp:GetAttrs()
  if a.INPS_ID == input then found = a end
  if a.INPS_DataType == "Number" or a.INPS_DataType == "Point" then
    names[#names + 1] = a.INPS_ID
    if a.INPS_ID:lower():find(input:lower(), 1, true) then similar[#similar + 1] = a.INPS_ID end
  end
end
table.sort(names); table.sort(similar)
if not found then
  return {{ok = false, error = tool.Name .. " has no input '" .. input .. "'", similar = similar, inputs = names}}
end
local dtype = found.INPS_DataType
if dtype ~= "Number" and dtype ~= "Point" then
  return {{ok = false, error = "'" .. input .. "' is a " .. tostring(dtype) .. " input; only Number and Point inputs take keys"}}
end
local base = {{ok = true, item = target.name, tool = tool.Name, input = input, type = dtype}}
if clear then
  tool[input] = nil
  base.cleared, base.value = true, tool:GetInput(input)
  return base
end
local left, dur = target.offset, target.duration
local frames = {{}}
for i, r in ipairs(rows) do
  local f = math.floor(r[1] * fps + 0.5)
  if f >= dur then
    return {{ok = false, error = "key at " .. r[1] .. " s is past the end of '" .. target.name .. "' ("
      .. (dur / fps) .. " s)"}}
  end
  if (dtype == "Point") ~= (type(r[2]) == "table") then
    return {{ok = false, error = "'" .. input .. "' is a " .. dtype .. " input: give " .. (dtype == "Point" and "[x, y]" or "a number")
      .. " values"}}
  end
  frames[#frames + 1] = {{f = left + f, v = r[2]}}
end
table.sort(frames, function(a, b) return a.f < b.f end)
local function spline_keys(pick)
  local t = {{}}
  for i, k in ipairs(frames) do t[k.f] = {{pick(k.v)}} end
  for i = 1, #frames - 1 do
    local a, b = frames[i], frames[i + 1]
    local span, dv = b.f - a.f, ease and 0 or (pick(b.v) - pick(a.v)) / 3
    t[a.f].RH = {{span / 3, dv}}
    t[b.f].LH = {{-span / 3, -dv}}
  end
  return t
end
local splines = {{}}
tool[input] = nil   -- a curve put in the place of another one loses its first key
if dtype == "Point" then
  local p = comp:XYPath()
  tool[input] = p
  splines.x = p.X:GetConnectedOutput():GetTool()
  splines.y = p.Y:GetConnectedOutput():GetTool()
  splines.x:SetKeyFrames(spline_keys(function(v) return v[1] end), true)
  splines.y:SetKeyFrames(spline_keys(function(v) return v[2] end), true)
else
  splines.v = comp:BezierSpline()
  tool[input] = splines.v
  splines.v:SetKeyFrames(spline_keys(function(v) return v end), true)
end
local got, mismatched = {{}}, {{}}
local kx = (splines.x or splines.v):GetKeyFrames() or {{}}
local ky = splines.y and (splines.y:GetKeyFrames() or {{}}) or nil
for _, k in ipairs(frames) do
  local vx = kx[k.f] and kx[k.f][1]
  local value = ky and {{vx, ky[k.f] and ky[k.f][1]}} or vx
  local want = k.v
  local off = ky and (vx == nil or value[2] == nil or math.abs(vx - want[1]) > 1e-6 or math.abs(value[2] - want[2]) > 1e-6)
    or (not ky and (vx == nil or math.abs(vx - want) > 1e-6))
  local row = {{seconds = (k.f - left) / fps, value = value}}
  got[#got + 1] = row
  if off then mismatched[#mismatched + 1] = {{seconds = row.seconds, requested = want, actual = value}} end
end
base.keys, base.mismatched, base.ok = got, mismatched, #mismatched == 0
return base
"""


def snippet_set_fusion_inputs(track: int, index: int, values: list[tuple[str, Any]],
                              tool: str | None = None, comp_index: int | None = None) -> str:
    """Set the text, numbers and points of a title or Fusion template on the timeline, and
    read them back. All or nothing: one refused input and none is written.

    Text goes only to inputs that hold a caption (Text+'s StyledText, a template group's
    published text box), never to scripts, comments or file paths. Some templates animate
    their text letter by letter through a modifier that holds the words (StyledTextFollower)
    or shares them (PublishText); the words are then written there, which keeps the
    animation. Any other driven input (keys, connections, expressions) is refused.
    """
    if int(track) < 1 or int(index) < 0:
        raise ValueError("track is 1 or higher, index 0 or higher")
    _check_comp_index(comp_index)
    if not values:
        raise ValueError("inputs must not be empty")
    rows: list[dict[str, Any]] = []
    for name, val in values:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("input must not be empty")
        if any(r["input"] == name for r in rows):
            raise ValueError(f"input {name!r} is given twice")
        if isinstance(val, str):
            if len(val) > 5000 or any(ord(c) < 32 and c not in "\n\t" for c in val):
                raise ValueError("text is at most 5000 printable characters (line breaks allowed)")
            kind = "Text"
        elif isinstance(val, (list, tuple)):
            if len(val) != 2 or not all(math.isfinite(float(v)) for v in val):
                raise ValueError("a point value is [x, y]")
            kind, val = "Point", [float(val[0]), float(val[1])]
        elif isinstance(val, bool) or not math.isfinite(float(val)):
            raise ValueError("a value is text, a finite number or a point [x, y]")
        else:
            kind, val = "Number", float(val)
        rows.append({"input": name, "kind": kind, "value": val})
    args = dict(track=int(track), index=int(index), comp_index=comp_index, tool=tool, rows=rows)
    return _script("set_fusion_inputs", args, "-- resolve-pilot: set_fusion_inputs\n",
                   _TIMELINE_PREAMBLE, _CLIP_ITEMS, _FUSION_TARGET)


def snippet_fusion_move(track: int, index: int, zoom: tuple[float, float] = (1.0, 1.3),
                        center_from: tuple[float, float] = (0.5, 0.5),
                        center_to: tuple[float, float] = (0.5, 0.5),
                        easing: str = "ease_in_out", remove: bool = False) -> str:
    """animate_clip(mode="fusion"): a zoom / pan as a keyed Transform in a video clip's own
    Fusion composition. Reaches the picture from Resolve Free 21.2.2 on (measured there in
    exported frames and in a rendered file; on 21.2.0 it was stored and never rendered)."""
    size, xs, ys = [], [], []
    for z, center in zip(zoom, (center_from, center_to), strict=True):
        # `center` is the point kept mid-frame, held so that the picture still fills the frame
        x, y = (0.5 + z * (0.5 - min(max(c, 0.5 / z), 1 - 0.5 / z)) for c in center)
        size.append(float(z))
        xs.append(x)
        ys.append(y)
    args = dict(track=int(track), index=int(index), size=size, x=xs, y=ys, easing=easing, remove=bool(remove))
    return _script("fusion_move", args, "-- resolve-pilot: animate_clip (fusion)\n", _TIMELINE_PREAMBLE,
                   _TIMELINE_FPS, _CLIP_ITEMS, _SINCE, _COMP_OFFSET)


# Resolve has no call that lists its transitions. These names were taken by AddTransition on
# 21.2.2 Free; Fusion ones are in list_fusion_templates(kind="transition").
SIMPLE_TRANSITIONS = (
    "Cross Dissolve", "Additive Dissolve", "Blur Dissolve", "Dip To Color Dissolve",
    "Non-Additive Dissolve", "Smooth Cut", "Edge Wipe", "Clock Wipe", "Center Wipe", "Radial Wipe",
    "Band Wipe", "Spiral Wipe", "Venetian Blind Wipe", "X Wipe", "Push", "Slide", "Split", "Barn Door",
    "Arrow Iris", "Cross Iris", "Diamond Iris", "Eye Iris", "Hexagon Iris", "Oval Iris",
    "Pentagon Iris", "Square Iris", "Triangle Iris")
AUDIO_TRANSITIONS = ("Cross Fade +3 dB", "Cross Fade 0 dB", "Cross Fade -3 dB")


@_snippet
def snippet_set_transition(index: int, track: int = 1, track_type: str = "video", at: str = "end",
                           name: str | None = None, category: str | None = None,
                           seconds: float = 1.0, remove: bool = False) -> str:
    """Add a transition to the start or end of a clip, or take it off, with read-back.

    Between two clips it is centred on the cut when both have enough spare material, else put
    on the side that has; it is shortened rather than refused, and refused with the reason
    when neither clip has any. category: simple, fusion, ofx or audio; None tries them.
    """
    track_type = _pick(track_type, ("video", "audio"), "track type")
    at = _pick(at, ("start", "end"), "at")
    if int(track) < 1 or int(index) < 0:
        raise ValueError("track is 1 or higher, index 0 or higher")
    if not (math.isfinite(seconds) and 0 < seconds <= 60):
        raise ValueError("seconds must be above 0 and at most 60")
    names = SIMPLE_TRANSITIONS if track_type == "video" else AUDIO_TRANSITIONS
    name = (name or names[0]).strip()
    listed = next((n for n in names if n.casefold() == name.casefold()), None)
    if category is not None:
        categories = [_pick(category, ("simple", "fusion", "ofx", "audio"), "category")]
    elif track_type == "audio":
        categories = ["audio"]
    else:
        categories = ["simple"] if listed else ["fusion", "ofx"]
    args = dict(index=int(index), track=int(track), track_type=track_type, at=at, name=listed or name,
                categories=categories, known=bool(listed or category), seconds=float(seconds),
                remove=bool(remove))
    return _script("set_transition", args, "-- resolve-pilot: set_transition\n", _TIMELINE_PREAMBLE,
                   _TIMELINE_FPS, _CLIP_ITEMS)


@_snippet
def snippet_clip_effects(action: str = "list", effect: str | None = None, track_type: str = "video",
                         track: int = 1, indices: list[int] | None = None) -> str:
    """Effects Library effects on clips (Resolve 21.1.2+). action: available (what there is;
    effect = words to look for), list (what the clips have), add, remove (effect = "all": every one).
    indices: 0-based clip indices; None = every clip on the track."""
    action = _pick(action, ("available", "list", "add", "remove"), "action")
    track_type = _pick(track_type, ("video", "audio"), "track type")
    if action in ("add", "remove") and not (effect or "").strip():
        raise ValueError(f"{action} needs effect")
    if int(track) < 1 or (indices is not None and (not indices or min(int(i) for i in indices) < 0)):
        raise ValueError("track is 1 or higher; indices are 0 or higher, or None for every clip")
    args = dict(action=action, effect=(effect or "").strip() or None, track_type=track_type, track=int(track),
                indices=None if indices is None else sorted({int(i) for i in indices}))
    return _script("clip_effects", args, "-- resolve-pilot: clip_effects\n", _TIMELINE_PREAMBLE, _CLIP_ITEMS)


@_snippet
def snippet_move_clips(indices: list[int], track: int = 1, track_type: str = "video",
                       start_seconds: float | None = None, to_track: int | None = None,
                       linked: bool = True) -> str:
    """Move clips in time and / or to another track; the first one starts at start_seconds and
    the others keep their distance. Refuses instead of overwriting (Resolve 21.1.2+)."""
    track_type = _pick(track_type, ("video", "audio"), "track type")
    chosen = sorted({int(i) for i in indices})
    if not chosen or chosen[0] < 0 or int(track) < 1 or (to_track is not None and int(to_track) < 1):
        raise ValueError("indices are 0 or higher, tracks 1 or higher")
    if start_seconds is None and to_track is None:
        raise ValueError("Say where to: start_seconds, to_track or both")
    if start_seconds is not None and not (math.isfinite(start_seconds) and start_seconds >= 0):
        raise ValueError("start_seconds must be 0 or higher")
    args = dict(indices=chosen, track=int(track), track_type=track_type, linked=bool(linked),
                start=None if start_seconds is None else float(start_seconds),
                to_track=None if to_track is None else int(to_track))
    return _script("move_clips", args, "-- resolve-pilot: move_clips\n", _TIMELINE_PREAMBLE, _TIMELINE_FPS,
                   _CLIP_ITEMS)


@_snippet
def snippet_ripple_shift(from_seconds: float, by_seconds: float, tracks: list[str] | None = None,
                         linked: bool = True) -> str:
    """Move every clip that starts at or after from_seconds by by_seconds, on all video and audio
    tracks or on the given ones ("V1", "A2"). Refuses instead of overwriting (Resolve 21.1.2+)."""
    if not (math.isfinite(from_seconds) and from_seconds >= 0):
        raise ValueError("from_seconds must be 0 or higher")
    if not (math.isfinite(by_seconds) and by_seconds != 0):
        raise ValueError("by_seconds must be a number other than 0 (negative = earlier)")
    places = None
    if tracks is not None:
        found = [re.fullmatch(r"([VA])([1-9]\d*)", str(t).strip().upper()) for t in tracks]
        if not found or None in found:
            raise ValueError('tracks are named like "V1" or "A2"; omit tracks for all of them')
        places = [list(p) for p in dict.fromkeys(
            ("video" if m[1] == "V" else "audio", int(m[2])) for m in found)]
    args = {"from": float(from_seconds), "by": float(by_seconds), "tracks": places, "linked": bool(linked)}
    return _script("move_clips", args, "-- resolve-pilot: ripple_shift\n", _TIMELINE_PREAMBLE, _TIMELINE_FPS,
                   _CLIP_ITEMS)


@_snippet
def snippet_mark_in_out(action: str = "get", start_seconds: float | None = None,
                        end_seconds: float | None = None, kind: str = "all") -> str:
    """Read, set or clear the timeline's in and out marks. A side left out keeps its mark, or
    the timeline's own start / end."""
    action = _pick(action, ("get", "set", "clear"), "action")
    kind = _pick(kind, ("all", "video", "audio"), "kind")
    if action == "set" and start_seconds is None and end_seconds is None:
        raise ValueError("set needs start_seconds, end_seconds or both")
    for name, v in (("start_seconds", start_seconds), ("end_seconds", end_seconds)):
        if v is not None and not (math.isfinite(v) and v >= 0):
            raise ValueError(f"{name} must be 0 or higher")
    if start_seconds is not None and end_seconds is not None and end_seconds <= start_seconds:
        raise ValueError("end_seconds must come after start_seconds")
    args = {"action": action, "kind": kind, "from": None if start_seconds is None else float(start_seconds),
            "to": None if end_seconds is None else float(end_seconds)}
    return _script("mark_in_out", args, "-- resolve-pilot: mark_in_out\n", _TIMELINE_PREAMBLE, _TIMELINE_FPS)


@_snippet
def snippet_clip_takes(index: int, track: int = 1, action: str = "list", source: str | None = None,
                       media_pool_id: str | None = None, in_seconds: float = 0.0,
                       out_seconds: float | None = None, take: int | None = None) -> str:
    """Alternative takes of a clip: list, add (from a file or media pool item), select or delete
    one by its 1-based number, or finalize (keep the selected one, drop the others)."""
    action = _pick(action, ("list", "add", "select", "delete", "finalize"), "action")
    if int(track) < 1 or int(index) < 0:
        raise ValueError("track is 1 or higher, index 0 or higher")
    if action == "add" and bool(source) == bool(media_pool_id):
        raise ValueError("add needs exactly one of source or media_pool_id")
    if action in ("select", "delete") and (take is None or int(take) < 1):
        raise ValueError(f"{action} needs take (1 or higher, see action='list')")
    if not (math.isfinite(in_seconds) and in_seconds >= 0) or (
            out_seconds is not None and not (math.isfinite(out_seconds) and out_seconds > in_seconds)):
        raise ValueError("the source range needs 0 <= in_seconds < out_seconds")
    args = {"action": action, "track": int(track), "index": int(index), "media_pool_id": media_pool_id,
            "path": os.path.expanduser(source) if source else None, "from": float(in_seconds),
            "to": None if out_seconds is None else float(out_seconds), "take": None if take is None else int(take)}
    return _script("clip_takes", args, "-- resolve-pilot: clip_takes\n", _TIMELINE_PREAMBLE, _TIMELINE_FPS,
                   _CLIP_ITEMS, _SURVEY, _media_pool_fns())


_CLIP_REF = re.compile(r"([VA])([1-9]\d*):(\d+)", re.I)


@_snippet
def snippet_group_clips(action: str, clips: list[str], name: str | None = None, linked: bool = True) -> str:
    """Link clips, unlink them, or make one compound clip of them. clips: track and 0-based
    index, e.g. ["V1:0", "A1:0"]."""
    action = _pick(action, ("link", "unlink", "compound"), "action")
    rows = []
    for ref in clips:
        m = _CLIP_REF.fullmatch(str(ref).strip())
        if not m:
            raise ValueError(f"{ref!r} is not a clip: write track and 0-based index, e.g. 'V1:0' or 'A2:3'")
        rows.append({"letter": m[1].upper(), "track": int(m[2]), "index": int(m[3])})
    if not rows:
        raise ValueError("clips is empty")
    args = dict(action=action, clips=rows, name=(name or "").strip() or "Compound Clip", linked=bool(linked))
    return _script("group_clips", args, "-- resolve-pilot: group_clips\n", _TIMELINE_PREAMBLE, _TIMELINE_FPS,
                   _CLIP_ITEMS, _SURVEY)


def snippet_overlay_target(start_seconds: float, duration_seconds: float, track: int | None = None) -> str:
    """Where make_overlay's file goes: the current timeline's size and fps, and a video track
    above V1 that is free over [start, start + duration) (the given one, checked)."""
    if not (math.isfinite(start_seconds) and start_seconds >= 0):
        raise ValueError("start_seconds must be >= 0")
    if not (math.isfinite(duration_seconds) and duration_seconds > 0):
        raise ValueError("duration_seconds must be > 0")
    if track is not None and int(track) < 2:
        raise ValueError("track must be 2 or higher; V1 holds the edit")
    return f"""-- resolve-pilot: overlay_target
{_TIMELINE_PREAMBLE}{_TIMELINE_FPS}local start_s, dur_s, want = {to_lua(float(start_seconds))}, {to_lua(float(duration_seconds))}, {to_lua(int(track) if track else None)}
local rec = timeline:GetStartFrame() + math.floor(start_s * fps + 0.5)
local len = math.max(1, math.floor(dur_s * fps + 0.5))
local count = timeline:GetTrackCount("video")
local function free(t)
  for _, it in ipairs(timeline:GetItemListInTrack("video", t) or {{}}) do
    if it:GetStart() < rec + len and it:GetEnd() > rec then return false end
  end
  return true
end
local track = want
if track then
  if track <= count and not free(track) then
    return {{ok = false, error = "V" .. track .. " already has a clip there; pick another track or time"}}
  end
else
  for t = 2, count do if not track and free(t) then track = t end end
  track = track or count + 1
end
local function setting(k) return tonumber(timeline:GetSetting(k)) or tonumber(project:GetSetting(k)) end
return {{ok = true, timeline = timeline:GetName(), fps = fps, track = track,
  width = setting("timelineResolutionWidth"), height = setting("timelineResolutionHeight")}}
"""


CHECKPOINT_MARK = " · checkpoint "


@_snippet
def snippet_checkpoint(action: str, label: str | None = None, name: str | None = None,
                       backup_path: str | None = None) -> str:
    """Timeline checkpoints (duplicate / list / restore) and .drp project backups."""
    action = _pick(action, ("save", "list", "restore", "export_project"), "action")
    if action == "save" and not label:
        raise ValueError("save needs a label")
    if action == "restore" and not name:
        raise ValueError("restore needs the checkpoint name (see action='list')")
    if action == "export_project" and not backup_path:
        raise ValueError("export_project needs backup_path")
    return f"""-- resolve-pilot: checkpoint
{_PROJECT_PREAMBLE}local action, label, name, backup = {to_lua(action)}, {to_lua(label)}, {to_lua(name)}, {to_lua(backup_path)}
local MARK = {to_lua(CHECKPOINT_MARK)}
local pm, mp = resolve:GetProjectManager(), project:GetMediaPool()
local function timelines()
  local out = {{}}
  for i = 1, project:GetTimelineCount() do out[#out + 1] = project:GetTimelineByIndex(i) end
  return out
end
local function find(n) for _, t in ipairs(timelines()) do if t:GetName() == n then return t end end end
local function bin()
  local root = mp:GetRootFolder()
  for _, f in ipairs(root:GetSubFolderList() or {{}}) do if f:GetName() == "Checkpoints" then return f end end
  return mp:AddSubFolder(root, "Checkpoints")
end
if action == "export_project" then
  pm:SaveProject()
  local ok = pm:ExportProject(project:GetName(), backup, false)
  return {{ok = ok and true or false, project = project:GetName(), path = backup}}
end
if action == "list" then
  local list = {{}}
  for _, t in ipairs(timelines()) do
    local n = t:GetName()
    local s, e = n:find(MARK, 1, true)
    if s then list[#list + 1] = {{name = n, of = n:sub(1, s - 1), label = n:sub(e + 1)}} end
  end
  local cur = project:GetCurrentTimeline()
  return {{ok = true, current = cur and cur:GetName(), checkpoints = list}}
end
local tl = project:GetCurrentTimeline()
if action == "save" then
  if not tl then return {{ok = false, error = "No active timeline to checkpoint."}} end
  pm:SaveProject()
  local base = tl:GetName():gsub(MARK:gsub("%p", "%%%0") .. ".*$", "")
  local copy_name = base .. MARK .. label
  if find(copy_name) then return {{ok = false, error = "A checkpoint named '" .. copy_name .. "' exists; use another label."}} end
  local copy = tl:DuplicateTimeline(copy_name)
  -- DuplicateTimeline makes the copy current (measured on 20.3): go back to the work.
  project:SetCurrentTimeline(tl)
  if not copy then return {{ok = false, error = "Resolve could not duplicate the timeline."}} end
  local item = copy.GetMediaPoolItem and copy:GetMediaPoolItem()
  local b = item and bin()
  if b then mp:MoveClips({{item}}, b) end
  return {{ok = true, checkpoint = copy:GetName(), current = project:GetCurrentTimeline():GetName(),
    in_bin = b and "Checkpoints" or nil}}
end
-- restore: work on a fresh copy of the checkpoint so the checkpoint itself stays intact
local cp = find(name)
if not cp then return {{ok = false, error = "No timeline named '" .. name .. "'. See action='list'."}} end
local s = name:find(MARK, 1, true)
local base = s and name:sub(1, s - 1) or name
local n, work_name = 1, base .. " (restored)"
while find(work_name) do n = n + 1; work_name = base .. " (restored " .. n .. ")" end
local work = cp:DuplicateTimeline(work_name)
if not work then return {{ok = false, error = "Resolve could not copy the checkpoint."}} end
project:SetCurrentTimeline(work)
return {{ok = true, restored_from = name, current = project:GetCurrentTimeline():GetName(),
  note = "The edit before the restore is still there as '" .. (tl and tl:GetName() or "?") .. "'."}}
"""


def _triple(name: str, v: Any, lo: float, hi: float) -> str:
    if v is None:
        return ""
    vals = [float(v)] * 3 if isinstance(v, (int, float)) else [float(x) for x in v]
    if len(vals) != 3 or any(not (math.isfinite(x) and lo <= x <= hi) for x in vals):
        raise ValueError(f"{name} must be one number or [r, g, b], each {lo}..{hi}")
    return " ".join(f"{x:.6g}" for x in vals)


@_snippet
def snippet_grade_clips(
    track: int = 1,
    indices: list[int] | None = None,
    slope: Any = None,
    offset: Any = None,
    power: Any = None,
    saturation: float | None = None,
    node: int = 1,
    copy_from: int | None = None,
    still_dir: str | None = None,
) -> str:
    """Primary grade by numbers (ASC CDL) or copy one clip's grade, with before/after stills.

    Resolve has no GetCDL, so when still_dir is given the clip's middle frame is exported
    before and after and the caller compares them.
    """
    cdl = None
    if copy_from is None:
        cdl = {"NodeIndex": str(int(node)),
               "Slope": _triple("slope", slope, 0, 4) or "1 1 1",
               "Offset": _triple("offset", offset, -1, 1) or "0 0 0",
               "Power": _triple("power", power, 0.1, 4) or "1 1 1"}
        if saturation is not None:
            if not (math.isfinite(saturation) and 0 <= saturation <= 4):
                raise ValueError("saturation must be 0..4 (1 = unchanged)")
            cdl["Saturation"] = f"{float(saturation):.6g}"
        else:
            cdl["Saturation"] = "1"
    idx = None if indices is None else [int(i) for i in indices]
    return f"""-- resolve-pilot: grade_clips
{_TIMELINE_PREAMBLE}{_TIMELINE_FPS}{_TIMECODE_FN}{_CLIP_ITEMS}local cdl, indices, copy_from, still_dir = {to_lua(cdl)}, {to_lua(idx)}, {to_lua(copy_from)}, {to_lua(os.path.expanduser(still_dir) if still_dir else None)}
local items = clip_items(timeline, "video", {int(track)})
local df = tostring(timeline:GetSetting("timelineDropFrameTimecode")) == "1"
local targets = {{}}
if indices then
  for _, i in ipairs(indices) do
    if not items[i + 1] then return {{ok = false, error = "V{int(track)} has " .. #items .. " clips; no index " .. i}} end
    targets[#targets + 1] = i
  end
else
  for i = 1, #items do targets[#targets + 1] = i - 1 end
end
local page, playhead = resolve:GetCurrentPage(), timeline:GetCurrentTimecode()
local playhead_pages = {to_lua(list(_PLAYHEAD_PAGES))}
local on_page = false
for _, p in ipairs(playhead_pages) do if p == page then on_page = true end end
if not on_page then resolve:OpenPage("edit") end
local function still(it, tag, i)
  if not still_dir then return nil end
  local mid = math.floor((it:GetStart() + it:GetEnd()) / 2)
  if not timeline:SetCurrentTimecode(frames_to_tc(mid, fps, df)) then return nil end
  local path = still_dir .. {to_lua(os.sep)} .. string.format("%s_%03d.png", tag, i)
  return project:ExportCurrentFrameAsStill(path) and path or nil
end
local rows = {{}}
local source = copy_from and items[copy_from + 1]
if copy_from and not source then return {{ok = false, error = "no clip " .. copy_from .. " to copy from"}} end
for _, i in ipairs(targets) do
  local it = items[i + 1]
  local row = {{index = i, name = it:GetName(), before = still(it, "before", i)}}
  if source then
    row.applied = (it ~= source) and (source:CopyGrades({{it}}) and true or false) or true
  else
    row.applied = it:SetCDL(cdl) and true or false
  end
  row.after = still(it, "after", i)
  rows[#rows + 1] = row
end
if playhead then timeline:SetCurrentTimecode(playhead) end
if not on_page and page then resolve:OpenPage(page) end
return {{ok = true, timeline = timeline:GetName(), track = {int(track)}, cdl = cdl, copied_from = copy_from, clips = rows}}
"""


# make_version(src, name, w, h, behavior): a copy of a timeline at another frame size, made current.
_MAKE_VERSION = """\
local function make_version(src, name, w, h, behavior)
  for i = 1, project:GetTimelineCount() do
    if project:GetTimelineByIndex(i):GetName() == name then
      return {ok = false, error = "A timeline named '" .. name .. "' already exists; pass another name."}
    end
  end
  local v = src:DuplicateTimeline(name)
  if not v then return {ok = false, error = "Resolve could not duplicate the timeline."} end
  project:SetCurrentTimeline(v) -- DuplicateTimeline usually does this already; be explicit
  local set = {
    custom = v:SetSetting("useCustomSettings", "1"),
    width = v:SetSetting("timelineResolutionWidth", tostring(w)),
    height = v:SetSetting("timelineResolutionHeight", tostring(h)),
    behavior = v:SetSetting("timelineInputResMismatchBehavior", behavior),
  }
  local got = {width = tonumber(v:GetSetting("timelineResolutionWidth")),
    height = tonumber(v:GetSetting("timelineResolutionHeight")),
    behavior = v:GetSetting("timelineInputResMismatchBehavior")}
  -- graphics laid out for the old frame (titles, compounds, generators) get cropped too
  local check = {}
  local start = v:GetStartFrame()
  local fps = tonumber(v:GetSetting("timelineFrameRate")) or tonumber(project:GetSetting("timelineFrameRate")) or 24
  for t = 1, v:GetTrackCount("video") do
    for _, it in ipairs(v:GetItemListInTrack("video", t) or {}) do
      local m = it:GetMediaPoolItem()
      local kind = m and m:GetClipProperty("Type")
      if not m or kind == "Compound" or kind == "Generator" or kind == "Fusion Title" then
        if m or (it:GetProperty() or {}).Opacity ~= nil then
          check[#check + 1] = {track = t, name = it:GetName(), start_seconds = (it:GetStart() - start) / fps}
        end
      end
    end
  end
  return {ok = got.width == w and got.height == h, timeline = v:GetName(), source = src:GetName(),
    current = project:GetCurrentTimeline():GetName(), requested = {width = w, height = h, behavior = behavior},
    actual = got, setters = set, recheck_graphics = check}
end
"""



def _clip_choice(track: int, indices: list[int] | None) -> dict[str, Any]:
    if int(track) < 1 or (indices is not None and (not indices or min(int(i) for i in indices) < 0)):
        raise ValueError("track is 1 or higher; indices are 0 or higher, or None for every clip")
    return dict(track=int(track), indices=None if indices is None else sorted({int(i) for i in indices}))


def _named(action: str, **names: str | None) -> dict[str, str]:
    """The names an action needs, stripped; a missing one is an error that says which."""
    out = {k: (v or "").strip() for k, v in names.items()}
    missing = [k for k, v in out.items() if not v]
    if missing:
        raise ValueError(f"{action} needs {' and '.join(missing)}")
    return out


@_snippet
def snippet_grade_versions(action: str = "list", name: str | None = None, new_name: str | None = None,
                           kind: str = "local", track: int = 1, indices: list[int] | None = None) -> str:
    """Grade versions of clips: list, add, load, rename, delete. kind: local (the clip's own) or
    remote (shared by every clip of the same source). indices: 0-based; None = every clip."""
    action = _pick(action, ("list", "add", "load", "rename", "delete"), "action")
    names = {} if action == "list" else _named(action, name=name)
    if action == "rename":
        names |= _named(action, new_name=new_name)
    args = dict(action=action, kind=_pick(kind, ("local", "remote"), "kind"), **names,
                **_clip_choice(track, indices))
    return _script("grade_versions", args, "-- resolve-pilot: grade_versions\n", _TIMELINE_PREAMBLE,
                   _CLIP_ITEMS, _TARGET_CLIPS)


@_snippet
def snippet_color_groups(action: str = "list", group: str | None = None, new_name: str | None = None,
                         track: int = 1, indices: list[int] | None = None) -> str:
    """Colour groups: list, assign clips (makes the group if needed), unassign, rename, delete.
    indices: 0-based clip indices; None = every clip on the track."""
    action = _pick(action, ("list", "assign", "unassign", "rename", "delete"), "action")
    names = {} if action in ("list", "unassign") else _named(action, group=group)
    if action == "rename":
        names |= _named(action, new_name=new_name)
    args = dict(action=action, **names, **_clip_choice(track, indices))
    return _script("color_groups", args, "-- resolve-pilot: color_groups\n", _TIMELINE_PREAMBLE,
                   _CLIP_ITEMS, _TARGET_CLIPS)


@_snippet
def snippet_color_nodes(action: str = "list", nodes: list[int] | None = None, label: str | None = None,
                        track: int = 1, indices: list[int] | None = None) -> str:
    """The colour nodes of clips: list, or enable / disable them by number or by label.
    indices: 0-based clip indices; None = every clip on the track."""
    action = _pick(action, ("list", "enable", "disable"), "action")
    label = (label or "").strip() or None
    if action != "list" and bool(nodes) == bool(label):
        raise ValueError(f"{action} needs nodes or label (one of them)")
    if nodes and min(int(n) for n in nodes) < 1:
        raise ValueError("nodes are 1 or higher")
    args = dict(action=action, nodes=sorted({int(n) for n in nodes}) if nodes else None, label=label,
                **_clip_choice(track, indices))
    return _script("color_nodes", args, "-- resolve-pilot: color_nodes\n", _TIMELINE_PREAMBLE,
                   _CLIP_ITEMS, _TARGET_CLIPS)


LUT_TYPES = {"cube17": "EXPORT_LUT_17PTCUBE", "cube33": "EXPORT_LUT_33PTCUBE",
             "cube65": "EXPORT_LUT_65PTCUBE", "vlt": "EXPORT_LUT_PANASONICVLUT"}


@_snippet
def snippet_save_grade(index: int, track: int = 1, to: str = "still", out_path: str | None = None,
                       lut_format: str = "cube33", album: str | None = None, label: str | None = None) -> str:
    """Keep a clip's grade: a still in the gallery (album, label), a .drx or a LUT.
    out_path: the LUT's file, or for a .drx the folder Resolve writes it into."""
    to = _pick(to, ("still", "drx", "lut"), "to")
    lut_format = _pick(lut_format, tuple(LUT_TYPES), "lut_format")
    if to != "still" and not out_path:
        raise ValueError(f"{to} needs out_path")
    if to != "still" and (album or label):
        raise ValueError("album and label are for to='still'")
    if int(track) < 1 or int(index) < 0:
        raise ValueError("track is 1 or higher, index 0 or higher")
    path = os.path.expanduser(out_path) if out_path else None
    args = {"as": to, "track": int(track), "index": int(index), "lut_type": LUT_TYPES[lut_format],
            "path": path if to == "lut" else None, "dir": path if to == "drx" else None,
            "album": (album or "").strip() or None, "label": (label or "").strip() or None}
    return _script("save_grade", args, "-- resolve-pilot: save_grade\n", _TIMELINE_PREAMBLE, _TIMELINE_FPS,
                   _TIMECODE_FN, _CLIP_ITEMS, _TARGET_CLIPS)


ASPECTS = {"9:16": (1080, 1920), "4:5": (1080, 1350), "1:1": (1080, 1080), "16:9": (1920, 1080)}


@_snippet
def snippet_make_format_version(aspect: str = "9:16", name: str | None = None, fill: bool = True,
                                width: int | None = None, height: int | None = None) -> str:
    """Duplicate the current timeline at another frame size (e.g. 9:16 for Shorts/Reels)."""
    aspect = _pick(aspect, tuple(ASPECTS), "aspect")
    w, h = ASPECTS[aspect]
    if width or height:
        if not (width and height and 16 <= width <= 16384 and 16 <= height <= 16384):
            raise ValueError("give both width and height, 16..16384")
        w, h = int(width), int(height)
    return f"""-- resolve-pilot: make_format_version
{_TIMELINE_PREAMBLE}{_MAKE_VERSION}local name = {to_lua(name)} or (timeline:GetName() .. " " .. {to_lua(aspect.replace(":", "x"))})
return make_version(timeline, name, {w}, {h}, {to_lua("scaleToCrop" if fill else "scaleToFit")})
"""


@_snippet
def snippet_manage_projects(action: str = "list", name: str | None = None) -> str:
    """List the projects in Resolve's current project folder, open one or create an empty one.

    Opening or creating replaces the open project, so the open one is saved first; if that
    save fails while it has timelines, nothing is switched.
    """
    action = _pick(action, ("list", "open", "create"), "action")
    if action != "list" and not (name or "").strip():
        raise ValueError(f"{action} needs the project name (see action='list')")
    return f"""-- resolve-pilot: manage_projects
local pm = resolve:GetProjectManager()
local action, name = {to_lua(action)}, {to_lua(name)}
local function names()
  local out = {{}}
  for _, n in ipairs(pm:GetProjectListInCurrentFolder() or {{}}) do out[#out + 1] = n end
  return out
end
local function current() local p = pm:GetCurrentProject(); return p and p:GetName() or nil end
if action == "list" then return {{ok = true, current = current(), projects = names()}} end
local known = false
for _, n in ipairs(names()) do if n == name then known = true end end
local before = pm:GetCurrentProject()
local previous = before and before:GetName() or nil
if action == "open" and previous == name then
  return {{ok = true, project = name, already_open = true, timeline_count = before:GetTimelineCount()}}
end
if action == "open" and not known then
  return {{ok = false, error = "There is no project named '" .. name .. "' in Resolve's current project folder.",
    projects = names(), current = previous}}
end
if action == "create" and known then
  return {{ok = false, error = "A project named '" .. name .. "' already exists; open it, or pick another name.",
    projects = names(), current = previous}}
end
-- The open project is replaced: save it, and do not go on if that fails while it holds work.
local saved = before ~= nil and pm:SaveProject() == true
if before and not saved and (before:GetTimelineCount() or 0) > 0 then
  return {{ok = false, current = previous, error = "The open project '" .. previous .. "' could not be saved, and " ..
    "switching would discard its unsaved changes. Save it in Resolve (File > Save Project), then call again."}}
end
local project = action == "open" and pm:LoadProject(name) or (action == "create" and pm:CreateProject(name)) or nil
if not project or current() ~= name then
  return {{ok = false, current = current(), previous = previous, saved_previous = saved,
    error = "Resolve did not " .. action .. " the project '" .. name .. "'."}}
end
-- A new project is not in the project list (and not on disk) until it is saved once.
if action == "create" then pm:SaveProject() end
local tl = project:GetCurrentTimeline()
print(string.format("[resolve-pilot] %s project '%s'", action == "open" and "Opened" or "Created", name))
return {{ok = true, project = name, created = action == "create" or nil, previous = previous, saved_previous = saved,
  timeline_count = project:GetTimelineCount(), current_timeline = tl and tl:GetName() or nil}}
"""


@_snippet
def snippet_manage_timelines(action: str = "list", name: str | None = None,
                             new_name: str | None = None) -> str:
    """List, open (make current), rename or duplicate timelines in the open project."""
    action = _pick(action, ("list", "open", "rename", "duplicate"), "action")
    if action != "list" and not name:
        raise ValueError(f"{action} needs the timeline name (see action='list')")
    if action in ("rename", "duplicate") and not new_name:
        raise ValueError(f"{action} needs new_name")
    return f"""-- resolve-pilot: manage_timelines
{_PROJECT_PREAMBLE}local action, name, new_name = {to_lua(action)}, {to_lua(name)}, {to_lua(new_name)}
local function all()
  local out = {{}}
  for i = 1, project:GetTimelineCount() do out[#out + 1] = project:GetTimelineByIndex(i) end
  return out
end
local function find(n) for _, t in ipairs(all()) do if t:GetName() == n then return t end end end
local cur = project:GetCurrentTimeline()
if action == "list" then
  local rows = {{}}
  for _, t in ipairs(all()) do
    local fps = tonumber(t:GetSetting("timelineFrameRate")) or tonumber(project:GetSetting("timelineFrameRate")) or 24
    local clips = 0
    for i = 1, t:GetTrackCount("video") do clips = clips + #(t:GetItemListInTrack("video", i) or {{}}) end
    rows[#rows + 1] = {{name = t:GetName(), current = cur ~= nil and t:GetName() == cur:GetName(),
      duration_seconds = (t:GetEndFrame() - t:GetStartFrame()) / fps, fps = fps,
      width = tonumber(t:GetSetting("timelineResolutionWidth")) or tonumber(project:GetSetting("timelineResolutionWidth")),
      height = tonumber(t:GetSetting("timelineResolutionHeight")) or tonumber(project:GetSetting("timelineResolutionHeight")),
      video_tracks = t:GetTrackCount("video"), video_items = clips}}
  end
  return {{ok = true, project = project:GetName(), count = #rows, timelines = rows}}
end
local t = find(name)
if not t then return {{ok = false, error = "No timeline named '" .. name .. "'. See action='list'."}} end
if action == "open" then
  project:SetCurrentTimeline(t)
  local now = project:GetCurrentTimeline()
  return {{ok = now ~= nil and now:GetName() == name, current = now and now:GetName()}}
end
if find(new_name) then return {{ok = false, error = "A timeline named '" .. new_name .. "' already exists."}} end
if action == "rename" then
  t:SetName(new_name)
  return {{ok = t:GetName() == new_name, name = t:GetName(), current = cur and cur:GetName()}}
end
local copy = t:DuplicateTimeline(new_name)
-- DuplicateTimeline makes the copy current (measured on 20.3); keep the user where they were
if cur then project:SetCurrentTimeline(cur) end
return {{ok = copy ~= nil, name = copy and copy:GetName(), current = project:GetCurrentTimeline():GetName()}}
"""


@_snippet
def snippet_edit_markers(action: str = "list", frames: list[int] | None = None,
                         seconds: list[float] | None = None, color: str | None = None,
                         custom_data_prefix: str | None = None, name: str | None = None,
                         note: str | None = None, new_color: str | None = None) -> str:
    """List, delete or update markers on the current timeline.

    Select markers by frames / seconds (offsets from the timeline start), color, or a
    customData prefix; with no selector, list shows all and delete refuses.
    """
    action = _pick(action, ("list", "delete", "update"), "action")
    c = _validate_color(color) if color else None
    nc = _validate_color(new_color) if new_color else None
    if action == "delete" and not (frames or seconds or color or custom_data_prefix):
        raise ValueError("delete needs frames, seconds, color or custom_data_prefix (no 'delete everything')")
    if action == "update" and not (frames or seconds):
        raise ValueError("update needs frames or seconds")
    if action == "update" and name is None and note is None and nc is None:
        raise ValueError("update needs name, note or new_color")
    sel_frames = [int(f) for f in frames or []]
    sel_secs = [float(x) for x in seconds or []]
    return f"""-- resolve-pilot: edit_markers
{_TIMELINE_PREAMBLE}{_TIMELINE_FPS}local action, frames, secs, color, prefix = {to_lua(action)}, {to_lua(sel_frames)}, {to_lua(sel_secs)}, {to_lua(c)}, {to_lua(custom_data_prefix)}
local new_name, new_note, new_color = {to_lua(name)}, {to_lua(note)}, {to_lua(nc)}
local wanted = {{}}
for _, f in ipairs(frames) do wanted[f] = true end
for _, x in ipairs(secs) do wanted[math.floor(x * fps + 0.5)] = true end
local any_frame = next(wanted) ~= nil
local function picked(f, m)
  if any_frame and not wanted[f] then return false end
  if color and m.color ~= color then return false end
  if prefix and (m.customData or ""):sub(1, #prefix) ~= prefix then return false end
  return true
end
local rows = {{}}
for f, m in pairs(timeline:GetMarkers() or {{}}) do
  if f ~= "__flags" and picked(f, m) then
    rows[#rows + 1] = {{frame = f, seconds = f / fps, color = m.color, name = m.name, note = m.note,
      duration = m.duration, custom_data = m.customData}}
  end
end
table.sort(rows, function(a, b) return a.frame < b.frame end)
if action == "list" then return {{ok = true, timeline = timeline:GetName(), count = #rows, markers = rows}} end
local changed = 0
for _, r in ipairs(rows) do
  if timeline:DeleteMarkerAtFrame(r.frame) then
    if action == "update" then
      local ok = timeline:AddMarker(r.frame, new_color or r.color, new_name or r.name, new_note or r.note,
        r.duration or 1, r.custom_data or "")
      if ok then changed = changed + 1 end
    else
      changed = changed + 1
    end
  end
end
local left = 0
for f in pairs(timeline:GetMarkers() or {{}}) do if f ~= "__flags" then left = left + 1 end end
return {{ok = changed == #rows, action = action, matched = #rows, changed = changed, markers_left = left,
  markers = rows}}
"""


@_snippet
def snippet_add_markers(markers: list[dict], replace_owned_prefix: str | None = None) -> str:
    """Add markers to the current timeline; positions in frames or seconds.

    markers: list of {frame | seconds, color="Blue", name="", note="", duration=1,
    duration_seconds?, custom_data?}. `frame` is an offset from the timeline start;
    `seconds` and `duration_seconds` are converted inside Resolve using the timeline's
    real frame rate. `duration` is in frames.
    replace_owned_prefix: first delete the markers whose customData starts with this
    (a "resolve-pilot:..." namespace), so re-running a tool replaces its own markers.
    """
    rows = normalize_markers(markers)
    prefix = validate_owned_prefix(replace_owned_prefix) if replace_owned_prefix else None
    body = ",\n  ".join(to_lua(r) for r in rows)
    return f"""-- resolve-pilot: add_markers
{_TIMELINE_PREAMBLE}{_TIMELINE_FPS}local markers = {{
  {body}
}}
local replace_prefix = {to_lua(prefix)}
local removed = 0
if replace_prefix then
  local owned = {{}}
  for _, m in pairs(timeline:GetMarkers() or {{}}) do
    local data = m.customData
    if type(data) == "string" and data:sub(1, #replace_prefix) == replace_prefix then
      owned[#owned + 1] = data
    end
  end
  for _, data in ipairs(owned) do
    if timeline:DeleteMarkerByCustomData(data) then removed = removed + 1 end
  end
end
local added, skipped = 0, {{}}
for _, m in ipairs(markers) do
  local frame = m.frame or math.floor(m.seconds * fps + 0.5)
  local duration = m.duration
  if m.duration_seconds then duration = math.max(1, math.floor(m.duration_seconds * fps + 0.5)) end
  if timeline:AddMarker(frame, m.color, m.name, m.note, duration, m.custom_data or "") then
    added = added + 1
  else
    skipped[#skipped + 1] = frame
  end
end
print(string.format("[resolve-pilot] Added %d / %d markers on '%s'", added, #markers, timeline:GetName()))
if removed > 0 then
  print(string.format("[resolve-pilot] Replaced %d earlier resolve-pilot markers", removed))
end
if #skipped > 0 then
  print("[resolve-pilot] Skipped frames (marker already there or out of range): " .. table.concat(skipped, ", "))
end
return {{ok = true, added = added, requested = #markers, skipped_frames = skipped,
  removed_previous = removed, timeline = timeline:GetName(), timeline_fps = fps}}
"""


@_snippet
def snippet_batch_markers(
    frames: list[int],
    color: str = "Blue",
    name_prefix: str = "Cue",
    note: str = "",
) -> str:
    """Add same-colored markers at a list of frame offsets on the current timeline."""
    return snippet_add_markers([
        {"frame": int(f), "color": color, "name": f"{name_prefix} {i}", "note": note}
        for i, f in enumerate(frames, start=1)
    ])


@_snippet
def snippet_inspect_fusion(
    index: int,
    track: int = 1,
    comp_index: int | None = None,
    fusion_tool: str | None = None,
    input: str | None = None,
    include_values: bool = False,
    offset: int = 0,
    limit: int = 20,
) -> str:
    """List a clip's Fusion nodes or inspect one node's inputs without changing Resolve.

    Clip indices match get_resolve_state. Composition indices follow Resolve (one-based).
    The same offset and limit page either list. Values are opt-in on a named node.
    """
    for name, n, minimum in (("index", index, 0), ("track", track, 1),
                             ("comp_index", 1 if comp_index is None else comp_index, 1),
                             ("offset", offset, 0), ("limit", limit, 1)):
        if type(n) is not int or n < minimum:
            raise ValueError(f"{name} must be an integer >= {minimum}")
    if limit > 50:
        raise ValueError("limit must be 1 to 50")
    for field, value in (("fusion_tool", fusion_tool), ("input", input)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"{field} must be a non-empty string")
    if type(include_values) is not bool:
        raise ValueError("include_values must be a boolean")
    if not fusion_tool and (input is not None or include_values):
        raise ValueError("specify fusion_tool with input or include_values")
    if input and offset:
        raise ValueError("omit offset when selecting an exact input")
    args = dict(index=index, track=track, comp_index=comp_index, fusion_tool=fusion_tool,
                input=input, include_values=include_values, offset=offset, limit=limit)
    return _script("inspect_fusion", args, "-- resolve-pilot: inspect_fusion\n", _TIMELINE_PREAMBLE,
                   _TIMELINE_FPS, _CLIP_ITEMS, _COMP_OFFSET)


@_snippet
def snippet_get_state(
    include_clips: bool = False,
    track_type: str = "video",
    track_index: int = 1,
    include_markers: bool = False,
    max_clips: int = 200,
    offset: int = 0,
) -> str:
    """Return project / timeline state as a table (pretty-printed in the Console)."""
    track_type = _pick(track_type, ("video", "audio", "subtitle"), "track type")
    return f"""-- resolve-pilot: get_state
local include_clips, track_type, track_index = {to_lua(bool(include_clips))}, {to_lua(track_type)}, {int(track_index)}
local include_markers, max_clips, offset = {to_lua(bool(include_markers))}, {int(max_clips)}, {int(offset)}
{_CLIP_ITEMS}local function try(f, ...)
  if type(f) ~= "function" then return nil end
  local ok, v = pcall(f, ...)
  if ok then return v end
  return nil
end
local r = resolve
local state = {{ok = true, product = try(r.GetProductName, r), version = try(r.GetVersionString, r),
  page = try(r.GetCurrentPage, r)}}
local project = r:GetProjectManager():GetCurrentProject()
if not project then
  print("[resolve-pilot] No project open.")
  state.project = "(none)"
  return state
end
state.project = project:GetName()
state.project_fps = tonumber(project:GetSetting("timelineFrameRate"))
state.resolution = {{tonumber(project:GetSetting("timelineResolutionWidth")),
  tonumber(project:GetSetting("timelineResolutionHeight"))}}
state.timelines = {{}}
for i = 1, (project:GetTimelineCount() or 0) do
  local t = project:GetTimelineByIndex(i)
  if t then state.timelines[#state.timelines + 1] = t:GetName() end
end
local tl = project:GetCurrentTimeline()
if tl then
  local fps = tonumber(try(tl.GetSetting, tl, "timelineFrameRate")) or state.project_fps or 24
  local start_frame = tl:GetStartFrame()
  local markers = try(tl.GetMarkers, tl) or {{}}
  local marker_count = 0
  for _ in pairs(markers) do marker_count = marker_count + 1 end
  local cur = {{name = tl:GetName(), fps = fps, start_frame = start_frame, end_frame = tl:GetEndFrame(),
    duration_seconds = (tl:GetEndFrame() - start_frame) / fps,
    start_timecode = try(tl.GetStartTimecode, tl), playhead_timecode = try(tl.GetCurrentTimecode, tl),
    video_tracks = tl:GetTrackCount("video"), audio_tracks = tl:GetTrackCount("audio"),
    subtitle_tracks = try(tl.GetTrackCount, tl, "subtitle"), marker_count = marker_count}}
  if include_markers then
    local list = {{}}
    for frame, m in pairs(markers) do
      list[#list + 1] = {{frame = frame, seconds = frame / fps, color = m.color, name = m.name,
        note = m.note, duration = m.duration}}
    end
    table.sort(list, function(a, b) return a.frame < b.frame end)
    cur.markers = list
  end
  if include_clips then
    local items, transitions
    if track_type == "subtitle" then
      items, transitions = tl:GetItemListInTrack(track_type, track_index) or {{}}, 0
    else
      items, transitions = clip_items(tl, track_type, track_index)
    end
    local clips = {{}}
    for i = offset + 1, math.min(#items, offset + max_clips) do
      local it = items[i]
      local mpi = try(it.GetMediaPoolItem, it)
      clips[#clips + 1] = {{index = i - 1, name = it:GetName(),
        start_seconds = (it:GetStart() - start_frame) / fps, duration_seconds = it:GetDuration() / fps,
        start_frame = it:GetStart(), end_frame = it:GetEnd(), source_in_frame = try(it.GetLeftOffset, it),
        clip_color = try(it.GetClipColor, it),
        source_path = mpi and try(mpi.GetClipProperty, mpi, "File Path") or nil}}
    end
    cur.track = track_type .. " " .. track_index
    cur.clip_count, cur.offset, cur.returned = #items, offset, #clips
    cur.truncated = offset + #clips < #items
    if cur.truncated then cur.next_offset = offset + #clips end
    cur.transition_count = transitions
    cur.clips = clips
  end
  state.current_timeline = cur
end
print(string.format("[resolve-pilot] Project '%s', %d timeline(s), current: %s", state.project,
  #state.timelines, tl and tl:GetName() or "(none)"))
return state
"""


@_snippet
def snippet_import_timeline(
    path: str,
    timeline_name: str | None = None,
    import_source_clips: bool = True,
    read_clips: bool = False,
) -> str:
    """Import an FCPXML / EDL / AAF / DRT / OTIO file as a new timeline and open it.

    With `read_clips` the result also carries `fps` and `clips`: every clip on video track 1
    as [start, end, source in (frames from the timeline start / into the source), file path,
    RotationAngle, ZoomX, ZoomY], for comparing the timeline with the plan it came from.
    """
    opts: dict[str, Any] = {"importSourceClips": bool(import_source_clips)}
    if timeline_name:
        opts["timelineName"] = timeline_name
    path = os.path.expanduser(path)
    return f"""-- resolve-pilot: import_timeline
{_PROJECT_PREAMBLE}{_CLIP_ITEMS}local path = {to_lua(path)}
local tl = project:GetMediaPool():ImportTimelineFromFile(path, {to_lua(opts)})
if not tl then
  print("[resolve-pilot] Import failed: " .. path)
  return {{ok = false, error = "Resolve could not import " .. path .. ". Check the file exists, is valid, " ..
    "and that no timeline with the same name already exists."}}
end
project:SetCurrentTimeline(tl)
local n = 0
for t = 1, tl:GetTrackCount("video") do n = n + #clip_items(tl, "video", t) end
print(string.format("[resolve-pilot] Imported '%s' (%d video clips)", tl:GetName(), n))
local out = {{ok = true, timeline = tl:GetName(), video_clip_count = n,
  start_frame = tl:GetStartFrame(), end_frame = tl:GetEndFrame()}}
if {to_lua(bool(read_clips))} then
  local first, rows = tl:GetStartFrame(), {{}}
  for _, it in ipairs(clip_items(tl, "video", 1)) do
    local mpi = it:GetMediaPoolItem()
    rows[#rows + 1] = {{it:GetStart() - first, it:GetEnd() - first, it:GetLeftOffset() or 0,
      mpi and mpi:GetClipProperty("File Path") or "", it:GetProperty("RotationAngle") or 0,
      it:GetProperty("ZoomX") or 1, it:GetProperty("ZoomY") or 1}}
  end
  out.clips = rows
  out.fps = tonumber(tl:GetSetting("timelineFrameRate")) or tonumber(project:GetSetting("timelineFrameRate")) or 24
end
return out
"""


EXPORT_SUBTYPES = ("NONE", "AAF_NEW", "AAF_EXISTING", "CDL", "SDL", "MISSING_CLIPS")

# export_timeline formats -> (resolve.EXPORT_<type>, resolve.EXPORT_<subtype> or None, extension).
# Types and subtypes from Resolve's scripting README; AAF and EDL require a subtype.
EXPORT_FORMATS: dict[str, tuple[str, str | None, str]] = {
    "fcpxml": ("FCPXML_1_10", None, ".fcpxml"),
    "fcpxml_1_10": ("FCPXML_1_10", None, ".fcpxml"),
    "fcpxml_1_9": ("FCPXML_1_9", None, ".fcpxml"),
    "fcpxml_1_8": ("FCPXML_1_8", None, ".fcpxml"),
    "fcp7_xml": ("FCP_7_XML", None, ".xml"),
    "edl": ("EDL", "NONE", ".edl"),
    "edl_cdl": ("EDL", "CDL", ".edl"),
    "edl_sdl": ("EDL", "SDL", ".edl"),
    "edl_missing_clips": ("EDL", "MISSING_CLIPS", ".edl"),
    "aaf": ("AAF", "AAF_NEW", ".aaf"),
    "aaf_existing": ("AAF", "AAF_EXISTING", ".aaf"),
    "otio": ("OTIO", None, ".otio"),
    "drt": ("DRT", None, ".drt"),
    "csv": ("TEXT_CSV", None, ".csv"),
    "tab": ("TEXT_TAB", None, ".txt"),
    "ale": ("ALE", None, ".ale"),
    "ale_cdl": ("ALE_CDL", None, ".ale"),
}


@_snippet
def snippet_export_timeline(
    out_path: str | None = None,
    export_type: str = "FCPXML_1_10",
    export_subtype: str | None = None,
    timeline_name: str | None = None,
    out_dir: str | None = None,
    stamp: str | None = None,
) -> str:
    """Export a timeline (FCPXML_1_10, FCPXML_1_9, AAF, EDL, OTIO, DRT, TEXT_CSV, ...).

    export_type is the suffix of Resolve's `resolve.EXPORT_*` constant. AAF and EDL
    also need export_subtype (AAF: AAF_NEW / AAF_EXISTING; EDL: NONE / CDL / SDL /
    MISSING_CLIPS); it defaults to AAF_NEW and NONE.
    timeline_name: export that timeline instead of the current one.
    Without out_path the file goes to out_dir as <timeline name>_<stamp><extension>.
    """
    if not re.fullmatch(r"[A-Z0-9_]+", export_type):
        raise ValueError(f"export_type must look like FCPXML_1_10, got {export_type!r}")
    if export_subtype is None:
        export_subtype = {"AAF": "AAF_NEW", "EDL": "NONE"}.get(export_type)
    if export_subtype is not None and export_subtype not in EXPORT_SUBTYPES:
        raise ValueError(f"export_subtype must be one of {', '.join(EXPORT_SUBTYPES)}")
    if out_path is None and out_dir is None:
        raise ValueError("Pass out_path, or out_dir for an automatic file name.")
    ext = next((e for t, _, e in EXPORT_FORMATS.values() if t == export_type), ".txt")
    out_path = os.path.expanduser(out_path) if out_path else None
    out_dir = os.path.expanduser(out_dir) if out_dir else None
    sub = f", resolve.EXPORT_{export_subtype}" if export_subtype else ""
    sub_check = (f'\nif resolve.EXPORT_{export_subtype} == nil then\n  return {{ok = false, error = '
                 f'"This Resolve has no resolve.EXPORT_{export_subtype}"}}\nend' if export_subtype else "")
    return f"""-- resolve-pilot: export_timeline
{_PROJECT_PREAMBLE}if resolve.EXPORT_{export_type} == nil then
  return {{ok = false, error = "Unknown export_type {export_type} in this Resolve version"}}
end{sub_check}
local wanted, out = {to_lua(timeline_name)}, {to_lua(out_path)}
local current = project:GetCurrentTimeline()
local timeline = current
if wanted then
  timeline = nil
  local names = {{}}
  for i = 1, (project:GetTimelineCount() or 0) do
    local t = project:GetTimelineByIndex(i)
    if t and t:GetName() == wanted then timeline = t end
    if t then names[#names + 1] = t:GetName() end
  end
  if not timeline then
    return {{ok = false, error = "No timeline named '" .. wanted .. "'.", timelines = names}}
  end
end
if not timeline then
  return {{ok = false, error = "No active timeline. Open a timeline on the Edit page first."}}
end
local name = timeline:GetName()
if not out then
  local slug = name:gsub("[^%w%-]+", "_"):gsub("^_+", ""):gsub("_+$", "")
  if slug == "" then slug = "timeline" end
  out = {to_lua(out_dir)} .. {to_lua(os.sep)} .. slug .. "_" .. {to_lua(stamp or "export")} .. {to_lua(ext)}
end
local function export() return timeline:Export(out, resolve.EXPORT_{export_type}{sub}) end
local done, ok = pcall(export)
local switched = false
-- Export may only work on the current timeline; retry with it current, then switch back.
if not (done and ok) and current and name ~= current:GetName() then
  switched = project:SetCurrentTimeline(timeline) and true or false
  if switched then
    done, ok = pcall(export)
    project:SetCurrentTimeline(current)
  end
end
print(string.format("[resolve-pilot] Export %s -> %s", tostring(done and ok), out))
local result = {{ok = (done and ok) and true or false, path = out, timeline = name,
  export_type = {to_lua(export_type)}, export_subtype = {to_lua(export_subtype)}, switched_timeline = switched}}
if not done then result.error = tostring(ok)
elseif not ok then result.error = "Resolve's Timeline:Export returned " .. tostring(ok) end
return result
"""


@_snippet
def snippet_set_clip_color(clip_color: str = "Orange", track: int = 1) -> str:
    """Color-code every clip on a video track. Useful for sectioning a long timeline."""
    c = validate_clip_color(clip_color)
    return f"""-- resolve-pilot: set_clip_color
{_TIMELINE_PREAMBLE}{_CLIP_ITEMS}local items = clip_items(timeline, "video", {int(track)})
local n = 0
for _, item in ipairs(items or {{}}) do
  if item:SetClipColor({to_lua(c)}) then n = n + 1 end
end
print(string.format("[resolve-pilot] Colored %d clips on V%d", n, {int(track)}))
return {{ok = true, colored = n, track = {int(track)}, color = {to_lua(c)}}}
"""


# ────────────────────────────────────────────────────────────────────────────
# Inspector properties (TimelineItem:SetProperty) and tracks
# ────────────────────────────────────────────────────────────────────────────

# Keys TimelineItem:SetProperty accepts, from Resolve's scripting README, in the order they
# are written (Scaling before zoom, ZoomGang before ZoomX/ZoomY). Value kinds:
#   ("number", min, max)  min/max None = only finite; Pan/Tilt/AnchorPoint are documented
#                         as +-4x the timeline width/height, crops as 0..width/height
#   ("bool",)
#   ("enum", prefix, names)  a name resolves to the resolve.<prefix><NAME> constant inside
#                         Resolve (its integer value is not assumed); an int is passed as is
CLIP_PROPERTIES: dict[str, tuple] = {
    "Scaling": ("enum", "SCALE_", ("USE_PROJECT", "CROP", "FIT", "FILL", "STRETCH")),
    "ResizeFilter": ("enum", "RESIZE_FILTER_", (
        "USE_PROJECT", "SHARPER", "SMOOTHER", "BICUBIC", "BILINEAR", "BESSEL", "BOX",
        "CATMULL_ROM", "CUBIC", "GAUSSIAN", "LANCZOS", "MITCHELL", "NEAREST_NEIGHBOR",
        "QUADRATIC", "SINC", "LINEAR")),
    "ZoomGang": ("bool",),
    "ZoomX": ("number", 0.0, 100.0),
    "ZoomY": ("number", 0.0, 100.0),
    "Pan": ("number", None, None),
    "Tilt": ("number", None, None),
    "RotationAngle": ("number", -360.0, 360.0),
    "AnchorPointX": ("number", None, None),
    "AnchorPointY": ("number", None, None),
    "Pitch": ("number", -1.5, 1.5),
    "Yaw": ("number", -1.5, 1.5),
    "FlipX": ("bool",),
    "FlipY": ("bool",),
    "CropLeft": ("number", 0.0, None),
    "CropRight": ("number", 0.0, None),
    "CropTop": ("number", 0.0, None),
    "CropBottom": ("number", 0.0, None),
    "CropSoftness": ("number", -100.0, 100.0),
    "CropRetain": ("bool",),
    "Distortion": ("number", -1.0, 1.0),
    "Opacity": ("number", 0.0, 100.0),
    "CompositeMode": ("enum", "COMPOSITE_", (
        "NORMAL", "ADD", "SUBTRACT", "DIFF", "MULTIPLY", "SCREEN", "OVERLAY", "HARDLIGHT",
        "SOFTLIGHT", "DARKEN", "LIGHTEN", "COLOR_DODGE", "COLOR_BURN", "EXCLUSION", "HUE",
        "SATURATE", "COLORIZE", "LUMA_MASK", "DIVIDE", "LINEAR_DODGE", "LINEAR_BURN",
        "LINEAR_LIGHT", "VIVID_LIGHT", "PIN_LIGHT", "HARD_MIX", "LIGHTER_COLOR",
        "DARKER_COLOR", "FOREGROUND", "ALPHA", "INVERTED_ALPHA", "LUM", "INVERTED_LUM")),
    "DynamicZoomEase": ("enum", "DYNAMIC_ZOOM_EASE_", ("LINEAR", "IN", "OUT", "IN_AND_OUT")),
    "RetimeProcess": ("enum", "RETIME_", ("USE_PROJECT", "NEAREST", "FRAME_BLEND", "OPTICAL_FLOW")),
    "MotionEstimation": ("enum", "MOTION_EST_", (
        "USE_PROJECT", "STANDARD_FASTER", "STANDARD_BETTER", "ENHANCED_FASTER",
        "ENHANCED_BETTER", "SPEED_WARP_BETTER", "SPEED_WARP_FASTER")),
}
TRACK_TYPES = ("video", "audio", "subtitle")
# Timeline:AddTrack(trackType, subTrackType): audio channel layouts from the scripting README.
AUDIO_TRACK_SUBTYPES = ("mono", "stereo", "5.1", "5.1film", "7.1", "7.1film",
                        *(f"adaptive{n}" for n in range(1, 25)))


def normalize_clip_properties(properties: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Validate Inspector properties against CLIP_PROPERTIES; shared by Lua and Studio.

    Returns rows in write order: {key, kind, requested, value | const}. ``const`` is the
    name of a resolve.* enum constant to look up inside Resolve.
    """
    by_lower = {k.lower(): k for k in CLIP_PROPERTIES}
    picked: dict[str, Any] = {}
    for raw_key, v in (properties or {}).items():
        key = by_lower.get(str(raw_key).lower())
        if key is None:
            raise ValueError(f"Unknown or unsupported clip property {raw_key!r}. "
                             f"Use one of: {', '.join(CLIP_PROPERTIES)}")
        picked[key] = v
    rows = []
    for key, spec in CLIP_PROPERTIES.items():
        if key not in picked:
            continue
        v = picked[key]
        row: dict[str, Any] = {"key": key, "kind": spec[0], "requested": v}
        if spec[0] == "bool":
            if not isinstance(v, bool):
                raise ValueError(f"{key} takes true or false, got {v!r}")
            row["value"] = v
        elif spec[0] == "number":
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError(f"{key} takes a number, got {v!r}")
            lo, hi = spec[1], spec[2]
            if (lo is not None and v < lo) or (hi is not None and v > hi):
                raise ValueError(f"{key} must be between {lo if lo is not None else '-inf'} "
                                 f"and {hi if hi is not None else 'inf'}, got {v!r}")
            row["value"] = float(v)
        else:
            prefix, names = spec[1], spec[2]
            if isinstance(v, int) and not isinstance(v, bool):
                row["value"] = v
            elif isinstance(v, str):
                name = v.strip().upper().replace(" ", "_").replace("-", "_")
                name = name.removeprefix(prefix)
                if name not in names:
                    raise ValueError(f"{key} takes one of {', '.join(n.lower() for n in names)} "
                                     f"(or the integer value), got {v!r}")
                row["const"] = prefix + name
            else:
                raise ValueError(f"{key} takes a name or an integer, got {v!r}")
        rows.append(row)
    return rows


# Read-back comparison, the same rule as values_match() in Python: Resolve can report
# booleans as 0/1 and stores numbers as floats, so allow a small relative tolerance.
_SAME_VALUE_FN = """\
local function same_value(kind, want, got)
  if got == nil then return false end
  if kind == "bool" then
    if type(got) == "number" then got = got ~= 0 end
    if type(got) == "string" then got = (got == "true" or got == "1") end
    return got == want
  end
  local g, w = tonumber(got), tonumber(want)
  return g ~= nil and w ~= nil and math.abs(g - w) <= 1e-3 * math.max(1, math.abs(w))
end
"""


def check_retime(speed_percent: float | None, ripple: bool, fade_in: float | None,
                 fade_out: float | None) -> dict[str, Any]:
    """set_clip_properties' speed and fades as the Lua gets them; {} when none is given."""
    if speed_percent is not None and not (math.isfinite(speed_percent) and
                                          (speed_percent == 0 or 1 <= abs(speed_percent) <= 5000)):
        raise ValueError("speed_percent is 1-5000 (100 = normal), negative for backwards, 0 for a freeze frame")
    for v in (fade_in, fade_out):
        if v is not None and not (math.isfinite(v) and 0 <= v <= 600):
            raise ValueError("a fade is 0-600 seconds")
    if ripple and speed_percent is None:
        raise ValueError("ripple goes with speed_percent")
    given = dict(speed=speed_percent, fade_in=fade_in, fade_out=fade_out)
    out: dict[str, Any] = {k: float(v) for k, v in given.items() if v is not None}
    return {**out, "ripple": True} if out and ripple else out


# Speed and fades of one clip, as measured on 21.2.2 Free. Without ripple a faster clip runs on
# past its old out point, up to its old length or the end of the file: it is cut back to the
# part it had. A slower one keeps its length. With ripple Resolve keeps the part and moves what
# comes after on every unlocked track, cutting into or splitting clips that lie across (music).
_RETIME_FN = """\
local function set_retime(it, row, want)
  local function call(method, ...)
    if type(it[method]) ~= "function" then return nil, method .. " needs a newer Resolve (21.2)" end
    local ok, v = pcall(it[method], it, ...)
    if ok then return v end
    return nil, tostring(v)
  end
  local function miss(key, why)
    row.ok = false
    row.mismatched[#row.mismatched + 1] = key
    row.error = why or row.error
  end
  if want.speed then
    local function lengths()   -- of every clip on the timeline
      local seen = {}
      for _, kind in ipairs({"video", "audio", "subtitle"}) do
        for t = 1, timeline:GetTrackCount(kind) do
          for _, c in ipairs(clip_items(timeline, kind, t)) do seen[c:GetUniqueId()] = c:GetDuration() end
        end
      end
      return seen
    end
    row.requested.speed_percent = want.speed
    local was = (call("GetSpeed") or {}).Percentage or 100
    local length, own = it:GetDuration(), {[it:GetUniqueId()] = true}
    for k, l in pairs(call("GetLinkedItems") or {}) do if k ~= "__flags" then own[l:GetUniqueId()] = true end end
    local before = want.ripple and lengths()
    local _, why = call("SetSpeed", {Percentage = want.speed, RippleTimeline = want.ripple or false})
    local got = (call("GetSpeed") or {}).Percentage
    row.actual.speed_percent = got
    if not same_value("number", want.speed, got) then
      miss("speed_percent", why or "Resolve kept the speed (is the track locked?)")
    else
      if not want.ripple and want.speed ~= 0 and math.abs(want.speed) > math.abs(was) and was ~= 0 then
        local part = math.max(1, math.floor(length * math.abs(was / want.speed) + 0.5))
        if it:GetDuration() > part then call("SetEnd", it:GetStart() + part) end
      end
      row.seconds_before, row.seconds = length / fps, it:GetDuration() / fps
      if want.ripple then
        local after, cut = lengths(), 0
        for id, d in pairs(before) do if not own[id] and after[id] ~= d then cut = cut + 1 end end
        if cut > 0 then row.others_cut = cut end
      end
    end
  end
  if want.fade_in or want.fade_out then
    local is, why = call("GetFades")
    is = is or {}
    local fades = {FadeIn = want.fade_in and math.floor(want.fade_in * fps + 0.5) or is.FadeIn or 0,
                   FadeOut = want.fade_out and math.floor(want.fade_out * fps + 0.5) or is.FadeOut or 0}
    if fades.FadeIn + fades.FadeOut > it:GetDuration() then
      why = "The fades are longer than the clip (" .. it:GetDuration() / fps .. " s)"
    else
      local _, failed = call("SetFades", fades)
      why = failed or why
    end
    is = call("GetFades") or {}
    for key, side in pairs({fade_in_seconds = "FadeIn", fade_out_seconds = "FadeOut"}) do
      local asked = want[side == "FadeIn" and "fade_in" or "fade_out"]
      if asked then
        row.requested[key], row.actual[key] = asked, is[side] and is[side] / fps
        if is[side] ~= fades[side] then miss(key, why) end
      end
    end
  end
end
"""


def values_match(kind: str, want: Any, got: Any) -> bool:
    """Python twin of the Lua ``same_value`` read-back check."""
    if got is None:
        return False
    if kind == "bool":
        if isinstance(got, (int, float)) and not isinstance(got, bool):
            got = got != 0
        elif isinstance(got, str):
            got = got in ("true", "1")
        return got is want or got == want
    try:
        g, w = float(got), float(want)
    except (TypeError, ValueError):
        return False
    return abs(g - w) <= 1e-3 * max(1.0, abs(w))


@_snippet
def snippet_set_clip_properties(
    track_type: str = "video",
    track: int = 1,
    indices: list[int] | None = None,
    properties: dict[str, Any] | None = None,
    enabled: bool | None = None,
    speed_percent: float | None = None,
    ripple: bool = False,
    fade_in_seconds: float | None = None,
    fade_out_seconds: float | None = None,
) -> str:
    """Set Inspector properties (zoom, pan, crop, opacity, ...), speed and fades, and enable/disable
    clips, with read-back.

    indices: 0-based clip indices as get_state(include_clips=true) lists them (transitions
    skipped); None = every clip on the track. Every write is read back with GetProperty /
    GetClipEnabled, and `ok` comes from the read-back, not from the setter's return value.
    speed_percent and the fades need Resolve 21.2; a clip made faster keeps its part of the
    source and gets shorter, one made slower keeps its length (ripple=True: its part).
    """
    track_type = _pick(track_type, ("video", "audio"), "track type")
    rows = normalize_clip_properties(properties)
    retime = check_retime(speed_percent, ripple, fade_in_seconds, fade_out_seconds)
    if not rows and enabled is None and not retime:
        raise ValueError("Nothing to change: pass properties, enabled, speed_percent or a fade.")
    idx = None if indices is None else [int(i) for i in indices]
    if idx is not None and (not idx or min(idx) < 0):
        raise ValueError("indices must be a non-empty list of 0-based clip indices (or None for all)")
    return f"""-- resolve-pilot: set_clip_properties
{_TIMELINE_PREAMBLE}{_CLIP_ITEMS}{_SAME_VALUE_FN}{(_TIMELINE_FPS + _RETIME_FN) if retime else ""}\
local track_type, track = {to_lua(track_type)}, {int(track)}
local indices, enabled, retime = {to_lua(idx)}, {to_lua(enabled)}, {to_lua(retime or None)}
local props = {to_lua(rows)}
local resolved = {{}}
for _, p in ipairs(props) do
  if p.const then
    p.value = resolve[p.const]
    if p.value == nil then
      return {{ok = false, error = "This Resolve has no resolve." .. p.const ..
        " constant; pass the integer value for " .. p.key .. " instead."}}
    end
    resolved[p.key] = p.value
  end
end
local items = clip_items(timeline, track_type, track)
local targets, missing = {{}}, {{}}
if indices then
  for _, i in ipairs(indices) do
    if items[i + 1] then targets[#targets + 1] = {{i, items[i + 1]}} else missing[#missing + 1] = i end
  end
else
  for i, it in ipairs(items) do targets[#targets + 1] = {{i - 1, it}} end
end
local function call(it, method, ...)
  if type(it[method]) ~= "function" then return false, method .. " is not available" end
  return pcall(it[method], it, ...)
end
local clips, changed = {{}}, 0
for _, t in ipairs(targets) do
  local index, it = t[1], t[2]
  local row = {{index = index, name = it:GetName(), requested = {{}}, actual = {{}}, mismatched = {{}},
    contradicted = {{}}, ok = true}}
  for _, p in ipairs(props) do
    row.requested[p.key] = p.requested
    local done, said = call(it, "SetProperty", p.key, p.value)
    local read, got = call(it, "GetProperty", p.key)
    if read then row.actual[p.key] = got end
    if not (done and read and same_value(p.kind, p.value, got)) then
      row.ok = false
      row.mismatched[#row.mismatched + 1] = p.key
      if not done then row.error = tostring(said)
      elseif said == true then row.contradicted[#row.contradicted + 1] = p.key end
    end
  end
  if enabled ~= nil then
    row.requested.enabled = enabled
    local done, said = call(it, "SetClipEnabled", enabled)
    local read, got = call(it, "GetClipEnabled")
    if read then row.actual.enabled = got end
    if not (done and read and same_value("bool", enabled, got)) then
      row.ok = false
      row.mismatched[#row.mismatched + 1] = "enabled"
      if not done then row.error = tostring(said)
      elseif said == true then row.contradicted[#row.contradicted + 1] = "enabled" end
    end
  end
  if retime then set_retime(it, row, retime) end
  if row.ok then changed = changed + 1 end
  clips[#clips + 1] = row
end
local out = {{ok = #targets > 0 and changed == #targets and #missing == 0, track_type = track_type,
  track = track, clip_count = #items, changed = changed, clips = clips, missing_indices = missing,
  resolved_values = resolved, timeline = timeline:GetName()}}
if #targets == 0 then
  out.error = "No clips to change on " .. track_type .. " track " .. track .. " (" .. #items .. " clips there)."
elseif not out.ok then
  out.error = "Some values did not stick: Resolve's read-back differs from what was requested " ..
    "(see clips[].mismatched), or indices are missing."
end
print(string.format("[resolve-pilot] Changed %d / %d clips on %s %d", changed, #targets, track_type, track))
return out
"""


def normalize_track_changes(changes: list[dict] | None, add: list[dict] | None
                            ) -> tuple[list[dict], list[dict]]:
    """Validate set_tracks input; shared by the Lua and Studio paths."""
    out_changes, out_add = [], []
    for i, a in enumerate(add or []):
        kind = _pick(str(a.get("track_type") or ""), TRACK_TYPES, "track type")
        row: dict[str, Any] = {"track_type": kind}
        if a.get("sub_type"):
            if kind != "audio":
                raise ValueError(f"add #{i}: sub_type is only for audio tracks")
            row["sub_type"] = _pick(str(a["sub_type"]), AUDIO_TRACK_SUBTYPES, "audio track sub_type")
        out_add.append(row)
    for i, c in enumerate(changes or []):
        kind = _pick(str(c.get("track_type") or ""), TRACK_TYPES, "track type")
        index = c.get("index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 1:
            raise ValueError(f"change #{i}: index must be a track number >= 1")
        row = {"track_type": kind, "index": index}
        if c.get("name") is not None:
            row["name"] = str(c["name"])
        for key in ("enabled", "locked"):
            if c.get(key) is not None:
                if not isinstance(c[key], bool):
                    raise ValueError(f"change #{i}: {key} must be true or false")
                row[key] = c[key]
        if len(row) == 2:
            raise ValueError(f"change #{i}: give name, enabled and/or locked")
        out_changes.append(row)
    if not out_changes and not out_add:
        raise ValueError("Nothing to do: pass changes and/or add.")
    return out_changes, out_add


@_snippet
def snippet_set_tracks(changes: list[dict] | None = None, add: list[dict] | None = None) -> str:
    """Add tracks, and rename / enable / disable / lock / unlock tracks, with read-back.

    add: [{track_type, sub_type?}] runs first (audio sub_type: mono, stereo, 5.1, ...).
    changes: [{track_type, index, name?, enabled?, locked?}]; each reports
    {requested, actual, ok} read back with GetTrackName / GetIsTrackEnabled / GetIsTrackLocked.
    """
    rows, adds = normalize_track_changes(changes, add)
    return f"""-- resolve-pilot: set_tracks
{_TIMELINE_PREAMBLE}{_SAME_VALUE_FN}local adds, changes = {to_lua(adds)}, {to_lua(rows)}
local function call(method, ...)
  if type(timeline[method]) ~= "function" then return false, method .. " is not available" end
  return pcall(timeline[method], timeline, ...)
end
local function count(kind)
  local done, n = call("GetTrackCount", kind)
  return done and tonumber(n) or 0
end
local added, all_ok = {{}}, true
for _, a in ipairs(adds) do
  local before = count(a.track_type)
  local done, said
  if a.sub_type then done, said = call("AddTrack", a.track_type, a.sub_type)
  else done, said = call("AddTrack", a.track_type) end
  local after = count(a.track_type)
  local row = {{track_type = a.track_type, sub_type = a.sub_type, before = before, after = after,
    ok = after == before + 1}}
  if row.ok then row.index = after end
  if not done then row.error = tostring(said)
  elseif not row.ok then row.error = "AddTrack returned " .. tostring(said) .. " but the track count did not grow" end
  all_ok = all_ok and row.ok
  added[#added + 1] = row
end
local fields = {{
  {{"name", "SetTrackName", "GetTrackName", "string"}},
  {{"enabled", "SetTrackEnable", "GetIsTrackEnabled", "bool"}},
  {{"locked", "SetTrackLock", "GetIsTrackLocked", "bool"}},
}}
local results = {{}}
for _, c in ipairs(changes) do
  local row = {{track_type = c.track_type, index = c.index, requested = {{}}, actual = {{}},
    mismatched = {{}}, contradicted = {{}}, ok = true}}
  local n = count(c.track_type)
  if c.index > n then
    row.ok = false
    row.error = "There is no " .. c.track_type .. " track " .. c.index .. " (" .. n .. " tracks)."
  else
    for _, f in ipairs(fields) do
      local key, setter, getter, kind = f[1], f[2], f[3], f[4]
      if c[key] ~= nil then
        row.requested[key] = c[key]
        local done, said = call(setter, c.track_type, c.index, c[key])
        local read, got = call(getter, c.track_type, c.index)
        if read then row.actual[key] = got end
        local same = read and (kind == "string" and got == c[key] or kind == "bool" and same_value("bool", c[key], got))
        if not (done and same) then
          row.ok = false
          row.mismatched[#row.mismatched + 1] = key
          if not done then row.error = tostring(said)
          elseif said == true then row.contradicted[#row.contradicted + 1] = key end
        end
      end
    end
  end
  all_ok = all_ok and row.ok
  results[#results + 1] = row
end
local out = {{ok = all_ok, added = added, changes = results, timeline = timeline:GetName(),
  track_counts = {{video = count("video"), audio = count("audio"), subtitle = count("subtitle")}}}}
if not all_ok then
  out.error = "Some track changes did not stick (see added[].error and changes[].mismatched)."
end
print(string.format("[resolve-pilot] Tracks: %d added, %d changed, ok=%s", #added, #results, tostring(all_ok)))
return out
"""


@_snippet
def snippet_create_compound_from_selection(name: str = "Compound") -> str:
    """Wrap the timeline's current video item into a compound clip."""
    return f"""-- resolve-pilot: create_compound
{_TIMELINE_PREAMBLE}local items = timeline:GetCurrentVideoItem() and {{ timeline:GetCurrentVideoItem() }} or {{}}
local ok = timeline:CreateCompoundClip(items, {{startTimecode = "01:00:00:00", name = {to_lua(name)}}})
print("[resolve-pilot] Compound created: " .. tostring(ok))
return {{ok = ok and true or false}}
"""


@_snippet
def snippet_render_current_timeline(
    preset: str | None = "H.264 Master",
    target_dir: str = "~/Desktop/Renders",
    custom_name: str | None = None,
    start: bool = False,
    format: str | None = None,
    codec: str | None = None,
    width: int | None = None,
    height: int | None = None,
    start_seconds: float | None = None,
    end_seconds: float | None = None,
    export_audio: bool | None = None,
) -> str:
    """Queue the current timeline (or a range of it) for render; optionally start rendering.

    A preset is loaded first, then format/codec, size, range and audio override it. The
    job's real settings are read back from the render queue.
    """
    settings: dict[str, Any] = {"TargetDir": os.path.expanduser(target_dir)}
    if custom_name:
        settings["CustomName"] = custom_name
    for name, v in (("width", width), ("height", height)):
        if v is not None and not 16 <= int(v) <= 16384:
            raise ValueError(f"{name} must be 16..16384 pixels")
    if width is not None:
        settings["FormatWidth"] = int(width)
    if height is not None:
        settings["FormatHeight"] = int(height)
    if export_audio is not None:
        settings["ExportAudio"] = bool(export_audio)
    if (format is None) != (codec is None):
        raise ValueError("give format and codec together (e.g. mp4 + H264, mov + H264, mov + ProRes422HQ)")
    rng = None
    if start_seconds is not None or end_seconds is not None:
        a = float(start_seconds or 0.0)
        if a < 0 or (end_seconds is not None and float(end_seconds) <= a):
            raise ValueError("the render range needs 0 <= start_seconds < end_seconds")
        rng = [a, None if end_seconds is None else float(end_seconds)]
    return f"""-- resolve-pilot: render_current_timeline
{_TIMELINE_PREAMBLE}{_TIMELINE_FPS}{_SET_FORMAT}local preset, fmt, codec, rng = {to_lua(preset)}, {to_lua(format)}, {to_lua(codec)}, {to_lua(rng)}
local settings = {to_lua(settings)}
local page = resolve:GetCurrentPage()
local function finish(r)
  if page and resolve:GetCurrentPage() ~= page then resolve:OpenPage(page) end
  return r
end
if preset and not project:LoadRenderPreset(preset) then
  return finish({{ok = false, error = "Unknown render preset: " .. preset,
    available_presets = project:GetRenderPresetList()}})
end
local wrong = fmt and set_format(fmt, codec)
if wrong then return finish(wrong) end
local start = timeline:GetStartFrame()
if rng then
  settings.SelectAllFrames = false
  settings.MarkIn = start + math.floor(rng[1] * fps + 0.5)
  settings.MarkOut = rng[2] and (start + math.floor(rng[2] * fps + 0.5) - 1) or (timeline:GetEndFrame() - 1)
else
  settings.SelectAllFrames = true
end
if not project:SetRenderSettings(settings) then
  return finish({{ok = false, error = "Resolve refused these render settings (check the size for this codec)."}})
end
local job = project:AddRenderJob()
if not job then
  return finish({{ok = false, error = "AddRenderJob failed. Check the Deliver page (the Free edition limits some formats)."}})
end
local got
for _, j in ipairs(project:GetRenderJobList() or {{}}) do if j.JobId == job then got = j end end
local go = {to_lua(bool(start))}
local r = {{ok = true, job_id = job, timeline = timeline:GetName(), preset = preset, rendering = false}}
if go then
  r.started = project:StartRendering(job) == true
  r.status = (project:GetRenderJobStatus(job) or {{}}).JobStatus
  r.rendering = r.started and r.status == "Rendering"
  if not r.started then r.ok, r.error = false, "StartRendering refused the queued job" end
  if r.status == "Failed" or r.status == "Cancelled" or r.status == "Canceled" then r.ok = false end
end
if got then
  r.settings = {{format = got.VideoFormat, codec = got.VideoCodec, width = got.FormatWidth,
    height = got.FormatHeight, frame_rate = got.FrameRate, audio = got.IsExportAudio,
    start_seconds = (got.MarkIn - start) / fps, end_seconds = (got.MarkOut + 1 - start) / fps,
    output = (got.TargetDir or "") .. {to_lua(os.sep)} .. (got.OutputFilename or "")}}
end
return finish(r)
"""


# format, codec and the picture's short side in pixels (None: as large as the timeline).
RENDER_RECIPES: dict[str, dict[str, Any]] = {
    "web": {"format": "mp4", "codec": "H264", "short_side": 1080},
    "web-4k": {"format": "mp4", "codec": "H264", "short_side": 2160},
    "review": {"format": "mp4", "codec": "H264", "short_side": 720},
    "master": {"format": "mov", "codec": "ProRes422HQ", "short_side": None},
}


@_snippet
def snippet_render_versions(aspects: list[str] | None = None, recipe: str = "web",
                            target_dir: str = "~/Desktop/Renders", name: str | None = None,
                            fill: bool = True, start: bool = False, taken: list[str] | None = None) -> str:
    """Queue the current timeline once per aspect (default 16:9, 9:16 and 1:1; "timeline" is its
    own shape). recipe: web, web-4k, review or master. taken: file names (without extension)
    in target_dir that must not be written over."""
    recipe = _pick(recipe, tuple(RENDER_RECIPES), "recipe")
    rows: list[dict[str, Any]] = []
    for a in ["16:9", "9:16", "1:1"] if aspects is None else aspects:
        a = _pick(a, (*ASPECTS, "timeline"), "aspect")
        if any(r["aspect"] == a for r in rows):
            continue
        w, h = ASPECTS.get(a, (None, None))
        rows.append({"aspect": a, "w": w, "h": h})
    if not rows:
        raise ValueError("aspects is empty")
    r = RENDER_RECIPES[recipe]
    args = dict(aspects=rows, recipe=recipe, format=r["format"], codec=r["codec"], short=r["short_side"],
                target_dir=os.path.expanduser(target_dir), name=(name or "").strip() or None, sep=os.sep,
                behavior="scaleToCrop" if fill else "scaleToFit", start=bool(start), taken=taken or [])
    return _script("render_versions", args, "-- resolve-pilot: render_versions\n", _TIMELINE_PREAMBLE,
                   _SET_FORMAT, _MAKE_VERSION)


@_snippet
def snippet_manage_renders(action: str = "presets", job_ids: list[str] | None = None,
                           which: str = "finished", name: str | None = None) -> str:
    """Render presets and the queue: presets, save_preset (the current Deliver settings), delete
    (job_ids), clear (finished jobs, or all with which="all"), stop."""
    action = _pick(action, ("presets", "save_preset", "delete", "clear", "stop"), "action")
    which = _pick(which, ("finished", "all"), "which")
    if action == "delete" and not job_ids:
        raise ValueError("delete needs job_ids (see render_status)")
    if action == "save_preset" and not (name or "").strip():
        raise ValueError("save_preset needs name")
    args = dict(action=action, job_ids=list(job_ids or []), every=which == "all", name=(name or "").strip(),
                recipes=RENDER_RECIPES if action == "presets" else None)
    return _script("manage_renders", args, "-- resolve-pilot: manage_renders\n", _PROJECT_PREAMBLE)


@_snippet
def snippet_render_all_timelines(preset: str = "H.264 Master", out_dir: str = "~/Desktop/Renders") -> str:
    """Queue every timeline in the project for render with the given preset, then start."""
    out_dir = os.path.expanduser(out_dir)
    return f"""-- resolve-pilot: render_all_timelines
{_PROJECT_PREAMBLE}local preset = {to_lua(preset)}
local n_tl = project:GetTimelineCount()
local queued, failed = 0, {{}}
for i = 1, n_tl do
  local tl = project:GetTimelineByIndex(i)
  project:SetCurrentTimeline(tl)
  local name = tl:GetName()
  if not project:LoadRenderPreset(preset) then
    failed[#failed + 1] = {{timeline = name, error = "Unknown render preset: " .. tostring(preset)}}
  elseif not project:SetRenderSettings({{TargetDir = {to_lua(out_dir)}, CustomName = name}}) then
    failed[#failed + 1] = {{timeline = name, error = "Resolve refused these render settings."}}
  else
    local jid = project:AddRenderJob()
    if jid then queued = queued + 1
    else failed[#failed + 1] = {{timeline = name, error = "AddRenderJob failed."}} end
  end
end
print(string.format("[resolve-pilot] Queued %d render jobs.", queued))
if queued > 0 then project:StartRendering() end
return {{ok = queued > 0 and #failed == 0, queued = queued, failed = failed}}
"""


@_snippet
def snippet_dump_project_info() -> str:
    """Print a readable summary of the open project: name, FPS, resolution, timelines."""
    return """-- resolve-pilot: dump_project_info
local pm = resolve:GetProjectManager()
local p = pm:GetCurrentProject()
if not p then
  print("[resolve-pilot] No project open.")
  return {ok = false, error = "No project open."}
end
print("Project: " .. p:GetName())
print("Timeline count: " .. p:GetTimelineCount())
print("FPS: " .. tostring(p:GetSetting("timelineFrameRate")))
print("Resolution: " .. tostring(p:GetSetting("timelineResolutionWidth")) .. "x" .. tostring(p:GetSetting("timelineResolutionHeight")))
local tl = p:GetCurrentTimeline()
if tl then
  print("Current timeline: " .. tl:GetName())
  print("  Video tracks: " .. tl:GetTrackCount("video"))
  print("  Audio tracks: " .. tl:GetTrackCount("audio"))
  print("  Duration: " .. tl:GetEndFrame() - tl:GetStartFrame() .. " frames")
end
"""


@_snippet
def snippet_apply_lut_to_clips(lut_path: str, track: int = 1, node_index: int = 1,
                               only_color_space: str | None = None) -> str:
    """Apply a LUT to the clips on a video track at a specific color node index.

    With `only_color_space` (e.g. "Rec.2100 HLG") only clips whose media pool item reports
    that "Input Color Space" get it; the others are counted as `skipped`.
    """
    lut_path = os.path.expanduser(lut_path)
    return f"""-- resolve-pilot: apply_lut
{_TIMELINE_PREAMBLE}{_CLIP_ITEMS}local items = clip_items(timeline, "video", {int(track)})
-- Resolve only sees LUTs added to its LUT folder after a refresh.
if type(project.RefreshLUTList) == "function" then project:RefreshLUTList() end
local only = {to_lua(only_color_space)}
local applied, skipped = 0, 0
for _, item in ipairs(items) do
  local mpi = item:GetMediaPoolItem()
  if only and not (mpi and mpi:GetClipProperty("Input Color Space") == only) then
    skipped = skipped + 1
  elseif item:SetLUT({int(node_index)}, {to_lua(lut_path)}) then
    applied = applied + 1
  end
end
print(string.format("[resolve-pilot] Applied LUT to %d / %d clips at node %d", applied, #items, {int(node_index)}))
local out = {{ok = true, applied = applied, total = #items, node_index = {int(node_index)}}}
if only then out.skipped = skipped end
if applied == 0 and #items > skipped then
  out.ok = false
  out.error = "Resolve rejected the LUT for every clip. It must sit inside Resolve's LUT folder, " ..
    "and the node index must exist on each clip."
end
return out
"""


@_snippet
def snippet_relink_media(folder: str) -> str:
    """Relink offline media in the current project by pointing Resolve at a folder.

    Walks the media pool recursively and re-points every clip at
    `<folder>/<bin-relative-path>/<clip-name>`. Assumes the filesystem layout
    under `folder` mirrors the bin/sub-bin structure.
    """
    folder = os.path.expanduser(folder)
    if os.sep == "\\":
        folder = folder.replace("/", "\\")
    folder = folder.rstrip(os.sep)  # the walk adds the separator itself
    return f"""-- resolve-pilot: relink_media
{_PROJECT_PREAMBLE}local mp = project:GetMediaPool()
local root_path, sep = {to_lua(folder)}, {to_lua(os.sep)}
local relinked, attempted = 0, 0
local function walk(bin, rel)
  for _, clip in ipairs(bin:GetClipList() or {{}}) do
    if clip:GetClipProperty("Type") ~= "Folder" then
      attempted = attempted + 1
      local target = root_path .. rel .. sep .. clip:GetName()
      if clip:ReplaceClip(target) then relinked = relinked + 1 end
    end
  end
  for _, sub in ipairs(bin:GetSubFolderList() or {{}}) do
    walk(sub, rel .. sep .. sub:GetName())
  end
end
walk(mp:GetRootFolder(), "")
print(string.format("[resolve-pilot] Relinked %d / %d clips from %s",
  relinked, attempted, root_path))
return {{ok = true, relinked = relinked, attempted = attempted}}
"""


@_snippet
def snippet_proxy_generate(track: int = 1) -> str:
    """Touch media-pool items on a video track for proxy management."""
    return f"""-- resolve-pilot: proxy_generate
{_TIMELINE_PREAMBLE}{_CLIP_ITEMS}local items = clip_items(timeline, "video", {int(track)})
local q = 0
for _, item in ipairs(items or {{}}) do
  local pi = item:GetMediaPoolItem()
  if pi then pi:LinkProxyMedia(""); q = q + 1 end
end
print(string.format("[resolve-pilot] Touched %d media-pool items for proxy management on V%d", q, {int(track)}))
return {{ok = true, touched = q}}
"""


@_snippet
def snippet_grade_from_drx(drx_path: str, track: int = 1, mode: int = 0) -> str:
    """Apply a saved grade (.drx) to all clips on a video track.

    mode: 0 = no keyframes, 1 = source timecode aligned, 2 = start frames aligned.
    """
    if int(mode) not in (0, 1, 2):
        raise ValueError("mode must be 0 (no keyframes), 1 (source timecode aligned) "
                         "or 2 (start frames aligned)")
    drx_path = os.path.expanduser(drx_path)
    return f"""-- resolve-pilot: grade_from_drx
{_TIMELINE_PREAMBLE}{_CLIP_ITEMS}local items = clip_items(timeline, "video", {int(track)})
local ok = timeline:ApplyGradeFromDRX({to_lua(drx_path)}, {int(mode)}, items)
print("[resolve-pilot] Grade-from-DRX applied: " .. tostring(ok))
return {{ok = ok and true or false}}
"""


# ────────────────────────────────────────────────────────────────────────────
# Live timeline building: media pool imports, appends, deletes
# ────────────────────────────────────────────────────────────────────────────
#
# Behaviour these rely on was measured by another project with Python on Resolve
# 21.0.4 Free and is not yet confirmed from Lua: ImportMedia wants plain path strings
# (a {FilePath = ...} table returns an empty list), AppendToTimeline's endFrame is
# exclusive and counts frames of the source clip at its own fps. Every snippet reads
# back what actually landed and reports a mismatch instead of trusting the call.

MEDIA_KINDS = ("both", "video", "audio")


def _same_path_fn() -> str:
    """Lua ``same_path(a, b)``: one file whatever its slashes, and on Windows (where the
    path separator is a backslash) whatever its case, as the file system sees it."""
    fold = "  a, b = a:lower(), b:lower()\n" if os.sep == "\\" else ""
    return (
        "local function same_path(a, b)\n"
        '  if type(a) ~= "string" or type(b) ~= "string" or a == "" then return false end\n'
        "  if a == b then return true end\n"
        '  a, b = (a:gsub("\\\\", "/")), (b:gsub("\\\\", "/"))\n'
        + fold
        + "  return a == b\n"
        "end\n"
    )


def _media_pool_fns() -> str:
    """Needs `project`. Defines mp, try, clip_path, same_path, find_item, open_bin,
    describe_mpi, import_into."""
    return _MEDIA_POOL_FNS.replace("__SAME_PATH__", _same_path_fn())


_MEDIA_POOL_FNS = """\
local mp = project:GetMediaPool()
local function try(obj, method, ...)
  local f = obj and obj[method]
  if type(f) ~= "function" then return nil end
  local ok, v = pcall(f, obj, ...)
  if ok then return v end
  return nil
end
local function clip_path(mpi) return try(mpi, "GetClipProperty", "File Path") end
__SAME_PATH__local function find_item(folder, pred, recursive)
  for _, mpi in ipairs(try(folder, "GetClipList") or {}) do
    if pred(mpi) then return mpi end
  end
  if recursive then
    for _, sub in ipairs(try(folder, "GetSubFolderList") or {}) do
      local hit = find_item(sub, pred, true)
      if hit then return hit end
    end
  end
  return nil
end
-- "B-roll/Day 1" below the root bin; missing bins are created.
local function open_bin(path)
  local folder, created = mp:GetRootFolder(), {}
  for name in path:gmatch("[^/]+") do
    local nxt
    for _, sub in ipairs(try(folder, "GetSubFolderList") or {}) do
      if try(sub, "GetName") == name then nxt = sub; break end
    end
    if not nxt then
      nxt = mp:AddSubFolder(folder, name)
      if not nxt then return nil, "Resolve could not create the bin '" .. name .. "'", created end
      created[#created + 1] = name
    end
    folder = nxt
  end
  return folder, nil, created
end
local function num(v) return tonumber(type(v) == "string" and v:match("[%d%.]+") or v) end
local function describe_mpi(mpi)
  return {name = try(mpi, "GetName"), media_pool_id = try(mpi, "GetUniqueId"), path = clip_path(mpi),
    fps = num(try(mpi, "GetClipProperty", "FPS")), frames = num(try(mpi, "GetClipProperty", "Frames"))}
end
-- Import `path` into `folder` (made current for the import) unless it is already there.
local function import_into(path, folder)
  local hit = find_item(folder, function(m) return same_path(clip_path(m), path) end, false)
  if hit then return hit, true end
  if folder then mp:SetCurrentFolder(folder) end
  local got = mp:ImportMedia({path})
  if type(got) ~= "table" or not got[1] then
    return nil, false, "Resolve imported nothing from " .. path .. " (unsupported or unreadable file?)"
  end
  return got[1], false
end
"""

# Needs `try`, `fps` (timeline) and `start` (timeline start frame).
_DESCRIBE_ITEM = """\
local function describe_item(it)
  local tt = try(it, "GetTrackTypeAndIndex")
  local s, e = it:GetStart(), it:GetEnd()
  local out = {name = try(it, "GetName"), start_frame = s, end_frame = e, duration_frames = e - s,
    start_seconds = (s - start) / fps, end_seconds = (e - start) / fps, duration_seconds = (e - s) / fps,
    source_in_frame = try(it, "GetLeftOffset")}
  if type(tt) == "table" and tt[1] then
    out.track_type, out.track_index = tt[1], tt[2]
    out.track = tostring(tt[1]) .. " " .. tostring(tt[2])
  end
  return out
end
"""


def normalize_bin(bin_path: str | None) -> str | None:
    """'B-roll/Day 1' -> validated bin path below the root bin, or None."""
    if bin_path is None:
        return None
    parts = [p.strip() for p in str(bin_path).replace("\\", "/").split("/") if p.strip()]
    if not parts:
        raise ValueError("bin must name a bin, e.g. 'B-roll' or 'B-roll/Day 1'")
    return "/".join(parts)


def normalize_clips(clips: list[dict]) -> list[dict]:
    """Validate clip specs for append_clips; shared by the Lua and Studio paths.

    Each clip: ``path`` (absolute) or ``media_pool_id``; ``in_seconds`` (default 0);
    ``out_seconds`` or ``duration_seconds`` (source seconds; omit both for "to the end");
    ``track`` (1-based); ``media`` both|video|audio; ``record_seconds`` (timeline offset).
    """
    rows = []
    for i, c in enumerate(clips):
        path, mid = c.get("path"), c.get("media_pool_id")
        if bool(path) == bool(mid):
            raise ValueError(f"clip #{i} needs exactly one of path or media_pool_id")
        row: dict[str, Any] = {"index": i, "media": _pick(c.get("media") or "both", MEDIA_KINDS, "media")}
        if path:
            row["path"] = os.path.expanduser(str(path))
            if row["path"].lower().endswith((".srt", ".vtt", ".scc", ".stl", ".ttml")):
                raise ValueError(f"clip #{i} is a subtitle file; use add_subtitles for captions "
                                 "(appending subtitles with a range can crash Resolve)")
        else:
            row["media_pool_id"] = str(mid)
        start = float(c.get("in_seconds") or 0.0)
        if not math.isfinite(start) or start < 0:
            raise ValueError(f"clip #{i} has an invalid in_seconds {c.get('in_seconds')!r}")
        row["in_seconds"] = start
        out, dur = c.get("out_seconds"), c.get("duration_seconds")
        if out is not None and dur is not None:
            raise ValueError(f"clip #{i}: give out_seconds or duration_seconds, not both")
        if dur is not None:
            out = start + float(dur)
        if out is not None:
            out = float(out)
            if not math.isfinite(out) or out <= start:
                raise ValueError(f"clip #{i}: the out point must be after in_seconds ({start})")
            row["out_seconds"] = out
        if c.get("track") is not None:
            if int(c["track"]) < 1:
                raise ValueError(f"clip #{i}: track numbers start at 1")
            row["track"] = int(c["track"])
        if c.get("record_seconds") is not None:
            rec = float(c["record_seconds"])
            if not math.isfinite(rec) or rec < 0:
                raise ValueError(f"clip #{i} has an invalid record_seconds {rec!r}")
            row["record_seconds"] = rec
        rows.append(row)
    return rows


@_snippet
def snippet_import_media(paths: list[str], bin: str | None = None) -> str:
    """Import media files into the media pool (optionally into a bin), skipping files already there.

    paths: absolute file paths. bin: "B-roll" or "B-roll/Day 1" below the root bin, created
    when missing; omit for the current bin. Files whose File Path is already in that bin
    are reused, not imported twice.
    """
    if not paths:
        raise ValueError("paths is empty")
    full = [os.path.expanduser(str(p)) for p in paths]
    return f"""-- resolve-pilot: import_media
{_PROJECT_PREAMBLE}{_media_pool_fns()}local paths, bin_path = {to_lua(full)}, {to_lua(normalize_bin(bin))}
local before = mp:GetCurrentFolder()
local folder, err, created = before, nil, {{}}
if bin_path then
  folder, err, created = open_bin(bin_path)
  if not folder then return {{ok = false, error = err, bins_created = created}} end
end
local items, imported, reused, failed = {{}}, 0, 0, 0
for i, path in ipairs(paths) do
  local mpi, already, e = import_into(path, folder)
  local row = {{index = i - 1, path = path, ok = mpi ~= nil}}
  if mpi then
    for k, v in pairs(describe_mpi(mpi)) do row[k] = v end
    row.path = path
    row.pool_path = clip_path(mpi)
    row.already_in_pool = already
    row.in_bin = find_item(folder, function(m) return try(m, "GetUniqueId") == row.media_pool_id
      and same_path(clip_path(m), row.pool_path) end, false) ~= nil
    if already then reused = reused + 1 else imported = imported + 1 end
  else
    row.error = e
    failed = failed + 1
  end
  items[#items + 1] = row
end
if before and folder ~= before then mp:SetCurrentFolder(before) end
print(string.format("[resolve-pilot] Imported %d, reused %d, failed %d into bin '%s'", imported, reused,
  failed, tostring(try(folder, "GetName"))))
return {{ok = failed == 0, bin = try(folder, "GetName"), bins_created = created, imported = imported,
  reused = reused, failed = failed, items = items}}
"""


MEDIA_POOL_ACTIONS = ("read", "set", "move", "link_proxy", "unlink_proxy")


@_snippet
def snippet_media_pool(
    action: str = "read",
    ids: list[str] | None = None,
    bin: str | None = None,
    usage: bool = True,
    metadata: list | None = None,
    flags: list[str] | None = None,
    clear_flags: bool = False,
    moves: list[dict] | None = None,
    links: list[dict] | None = None,
    print_rows: bool = False,
) -> str:
    """Media pool clips: read them, or change the chosen ones (ids, or a bin with its sub-bins).

    action: read (metadata = field names to add, [] = all of them), set (metadata =
    [{field, value}], flags, clear_flags), move (moves = [{bin, ids}]), link_proxy
    (links = [{id, path}]), unlink_proxy.
    """
    action = _pick(action, MEDIA_POOL_ACTIONS, "action")
    if ids is not None and bin is not None:
        raise ValueError("Choose clips by ids or by bin, not both")
    if ids is not None and not ids:
        raise ValueError("ids is empty")
    if action in ("set", "unlink_proxy") and ids is None and bin is None:
        raise ValueError(f"{action} needs to know which clips: ids or a bin")
    args: dict[str, Any] = dict(
        action=action, bin=normalize_bin(bin),
        ids=None if ids is None else list(dict.fromkeys(str(i) for i in ids)))
    if action == "read":
        args.update(usage=bool(usage), print=bool(print_rows),
                    metadata=None if metadata is None else [str(m) for m in metadata])
    elif action == "set":
        rows = [{"field": str(m["field"]).strip(), "value": str(m["value"])} for m in metadata or []]
        if not all(r["field"] for r in rows):
            raise ValueError("every metadata entry needs a field name")
        args.update(metadata=rows, clear_flags=bool(clear_flags),
                    flags=list(dict.fromkeys(_pick(f, MARKER_COLORS, "flag color") for f in flags or [])))
        if not (rows or args["flags"] or clear_flags):
            raise ValueError("Nothing to set: pass metadata, add_flags or clear_flags")
    elif action == "move":
        args["moves"] = [{"bin": normalize_bin(m["bin"]), "ids": [str(i) for i in m["ids"]]} for m in moves or []]
        if not any(m["bin"] and m["ids"] for m in args["moves"]):
            raise ValueError("move needs a bin and clips")
    elif action == "link_proxy":
        args["links"] = [{"id": str(x["id"]), "path": str(x["path"])} for x in links or []]
        if not args["links"]:
            raise ValueError("link_proxy needs links")
    return _script("media_pool", args, f"-- resolve-pilot: media_pool {action}\n", _PROJECT_PREAMBLE,
                   _media_pool_fns())


@_snippet
def snippet_append_clips(
    clips: list[dict],
    timeline: str | None = None,
    new_timeline: str | None = None,
    new_timeline_fps: float | None = None,
    close_gaps: bool = False,
) -> str:
    """Append source ranges to a timeline (the current one, a named one, or a new empty one).

    clips: [{path | media_pool_id, in_seconds=0, out_seconds | duration_seconds,
    track?, media="both"|"video"|"audio", record_seconds?}, ...]. Source seconds are
    converted with the source clip's own fps; record_seconds (offset from the timeline
    start) with the timeline fps. Files not in the media pool are imported into the
    current bin. Returns the timeline items that actually landed.

    close_gaps: a clip asked to start where the one before it on that track was asked to end
    starts where that one really ended. A 30 fps range rarely fills whole frames of a 24 fps
    timeline, so clips placed by seconds can otherwise lie a frame apart or cut each other.
    """
    rows = normalize_clips(clips)
    if timeline and new_timeline:
        raise ValueError("give timeline (an existing one) or new_timeline, not both")
    if not rows and not new_timeline:
        raise ValueError("clips is empty")
    if new_timeline_fps is not None and not new_timeline:
        raise ValueError("new_timeline_fps only applies with new_timeline")
    return f"""-- resolve-pilot: append_clips
{_PROJECT_PREAMBLE}{_media_pool_fns()}local clips = {to_lua(rows)}
local want_name, new_name, new_fps = {to_lua(timeline)}, {to_lua(new_timeline)}, {to_lua(new_timeline_fps)}
local function round(x) return math.floor(x + 0.5) end
local function find_timeline(name)
  for i = 1, (project:GetTimelineCount() or 0) do
    local t = project:GetTimelineByIndex(i)
    if t and t:GetName() == name then return t end
  end
  return nil
end
local timeline, created, fps_applied
if new_name then
  if find_timeline(new_name) then
    return {{ok = false, error = "A timeline named '" .. new_name .. "' already exists. Pick another name, " ..
      "or append to it with timeline='" .. new_name .. "'."}}
  end
  timeline = mp:CreateEmptyTimeline(new_name)
  if not timeline then
    return {{ok = false, error = "Resolve did not create the timeline '" .. new_name .. "' (CreateEmptyTimeline returned nil)."}}
  end
  created = true
  if new_fps then
    -- Own frame rate only while empty. 21.2.0 Free keeps whole-number strings
    -- ("24", "25", "30") after useCustomSettings "1" and refuses 23.976 / 29.97.
    try(timeline, "SetSetting", "useCustomSettings", "1")
    local set_ok = try(timeline, "SetSetting", "timelineFrameRate", tostring(new_fps))
    set_ok = set_ok and true or false
    local got = tonumber(timeline:GetSetting("timelineFrameRate"))
    local kept = got or tonumber(project:GetSetting("timelineFrameRate")) or 24
    if not set_ok or (got and math.abs(got - new_fps) > 0.01) then
      return {{ok = false, appended = 0, failed = 0, clips = {{}},
        error = string.format("Resolve kept timeline '%s' at %s fps; it refused the requested %s. Nothing was appended.",
          timeline:GetName(), tostring(kept), tostring(new_fps)),
        timeline = {{name = timeline:GetName(), created = true, fps = kept,
          fps_applied = false, requested_fps = new_fps}}}}
    end
    fps_applied = true
  end
elseif want_name then
  timeline = find_timeline(want_name)
  if not timeline then return {{ok = false, error = "No timeline named '" .. want_name .. "' in this project."}} end
else
  timeline = project:GetCurrentTimeline()
  if not timeline then return {{ok = false, error = "No active timeline. Pass timeline or new_timeline."}} end
end
-- AppendToTimeline always targets the current timeline.
project:SetCurrentTimeline(timeline)
local cur = project:GetCurrentTimeline()
if not cur or cur:GetName() ~= timeline:GetName() then
  return {{ok = false, error = "Resolve did not switch to timeline '" .. timeline:GetName() .. "'; nothing was appended."}}
end
local fps = tonumber(timeline:GetSetting("timelineFrameRate")) or tonumber(project:GetSetting("timelineFrameRate")) or 24
local start = timeline:GetStartFrame()
{_DESCRIBE_ITEM}local root = mp:GetRootFolder()
local results, appended, failed, tracks_added = {{}}, 0, 0, {{}}
local close_gaps, last = {to_lua(bool(close_gaps))}, {{}}   -- last: per track, the clip put there before this one
local function ensure_track(kind, index)
  local n = timeline:GetTrackCount(kind) or 0
  while n < index do
    if not timeline:AddTrack(kind) then return false end
    local m = timeline:GetTrackCount(kind) or 0
    if m <= n then return false end
    n = m
    tracks_added[#tracks_added + 1] = kind .. " " .. n
  end
  return true
end
for _, c in ipairs(clips) do
  local row, warnings = {{index = c.index, ok = false}}, {{}}
  local mpi, e
  if c.media_pool_id then
    mpi = find_item(root, function(m) return try(m, "GetUniqueId") == c.media_pool_id end, true)
    if not mpi then e = "No media pool item with id " .. c.media_pool_id end
  else
    mpi = find_item(root, function(m) return same_path(clip_path(m), c.path) end, true)
    if not mpi then
      local imported
      mpi, imported, e = import_into(c.path, mp:GetCurrentFolder())
      row.imported = mpi ~= nil and not imported
    end
  end
  if mpi then
    local src = describe_mpi(mpi)
    row.source = src
    if mpi:GetClipProperty("Type") == "Subtitle" then
      -- A subtitle item with a frame range crashes Resolve 20.3 (measured twice).
      e = "this is a subtitle file; use add_subtitles for captions (appending it here can crash Resolve)"
    end
    local sfps = src.fps
    if not sfps or sfps <= 0 then
      sfps = fps
      warnings[#warnings + 1] = "Resolve reported no FPS for the source; used the timeline fps " .. fps
    end
    local s = round(c.in_seconds * sfps)
    local en = c.out_seconds and round(c.out_seconds * sfps) or src.frames
    if not en then
      e = "Resolve did not report the clip length; give out_seconds or duration_seconds"
    elseif src.frames and en > src.frames then
      warnings[#warnings + 1] = string.format("out point %d is past the end of the source (%d frames); used the end", en, src.frames)
      en = src.frames
    end
    if not e and en <= s then e = string.format("empty range: source frames %d-%d", s, en) end
    local kinds = c.media == "video" and {{"video"}} or c.media == "audio" and {{"audio"}} or {{"video", "audio"}}
    if not e and c.track then
      for _, k in ipairs(kinds) do
        if not ensure_track(k, c.track) then e = "Resolve could not add " .. k .. " track " .. c.track end
      end
    end
    if not e then
      local info = {{mediaPoolItem = mpi, startFrame = s, endFrame = en}}
      if c.media == "video" then info.mediaType = 1 elseif c.media == "audio" then info.mediaType = 2 end
      if c.track then info.trackIndex = c.track end
      if c.record_seconds then info.recordFrame = start + round(c.record_seconds * fps) end
      if close_gaps and c.record_seconds then
        local meets, real_end = true, nil
        for _, k in ipairs(kinds) do
          local before = last[k .. (c.track or 1)]
          if before then
            meets = meets and math.abs(c.record_seconds - before.asked_end) * fps < 0.5
            real_end = math.max(real_end or before.real_end, before.real_end)
          end
        end
        if meets and real_end and real_end ~= info.recordFrame then
          row.moved_frames = real_end - info.recordFrame
          info.recordFrame = real_end
        end
      end
      local expected = round((en - s) / sfps * fps)
      row.requested = {{source_start_frame = s, source_end_frame = en, source_fps = sfps, track = c.track,
        media = c.media, record_frame = info.recordFrame, expected_duration_frames = expected}}
      local got = mp:AppendToTimeline({{info}})
      if type(got) ~= "table" or not got[1] then
        e = "Resolve appended nothing (AppendToTimeline returned " .. tostring(got) .. ")"
      else
        row.items = {{}}
        for _, it in ipairs(got) do
          local d = describe_item(it)
          row.items[#row.items + 1] = d
          local where = d.track or "item"
          if d.duration_frames ~= expected then
            warnings[#warnings + 1] = string.format("%s landed with %d frames, expected %d", where, d.duration_frames, expected)
          end
          if info.recordFrame and d.start_frame ~= info.recordFrame then
            warnings[#warnings + 1] = string.format("%s starts at frame %d, asked for %d", where, d.start_frame, info.recordFrame)
          end
          if c.track and d.track_index and d.track_index ~= c.track then
            warnings[#warnings + 1] = string.format("%s landed on track %d, asked for %d", where, d.track_index, c.track)
          end
        end
        row.ok = true
        local asked = c.out_seconds and en == round(c.out_seconds * sfps) and c.out_seconds - c.in_seconds
          or (en - s) / sfps
        for _, d in ipairs(row.items) do
          if d.track_type then
            last[d.track_type .. d.track_index] = c.record_seconds
              and {{asked_end = c.record_seconds + asked, real_end = d.end_frame}} or nil
          end
        end
      end
    end
  end
  if e then row.error = e end
  if #warnings > 0 then row.warnings = warnings end
  if row.ok then appended = appended + 1 else failed = failed + 1 end
  results[#results + 1] = row
end
local tl_info = {{name = timeline:GetName(), created = created or false, fps = fps, start_frame = start,
  end_frame = timeline:GetEndFrame(), duration_seconds = (timeline:GetEndFrame() - start) / fps,
  video_tracks = timeline:GetTrackCount("video"), audio_tracks = timeline:GetTrackCount("audio")}}
if new_fps then tl_info.requested_fps, tl_info.fps_applied = new_fps, fps_applied end
print(string.format("[resolve-pilot] Appended %d / %d clips to '%s'", appended, #clips, timeline:GetName()))
return {{ok = failed == 0, timeline = tl_info, appended = appended, failed = failed,
  tracks_added = tracks_added, clips = results}}
"""


@_snippet
def snippet_remove_clips(
    indices: list[int],
    track_type: str = "video",
    track_index: int = 1,
    names: list[str] | None = None,
    ripple: bool = False,
) -> str:
    """Delete clips from a track of the current timeline by index (as get_state lists them).

    indices are 0-based positions among the track's clips (transitions not counted).
    names, when given, must match the clips at those indices or nothing is deleted.
    ripple closes the gaps. Destructive.
    """
    track_type = _pick(track_type, ("video", "audio"), "track type")
    idx = [int(i) for i in indices]
    if not idx:
        raise ValueError("indices is empty")
    if len(set(idx)) != len(idx) or min(idx) < 0:
        raise ValueError("indices must be distinct and >= 0")
    if names is not None and len(names) != len(idx):
        raise ValueError("names must have one entry per index")
    return f"""-- resolve-pilot: remove_clips
{_TIMELINE_PREAMBLE}{_CLIP_ITEMS}{_TIMELINE_FPS}local indices, names = {to_lua(idx)}, {to_lua(names)}
local track_type, track_index, ripple = {to_lua(track_type)}, {int(track_index)}, {to_lua(bool(ripple))}
local start = timeline:GetStartFrame()
local function try(obj, method, ...)
  local f = obj and obj[method]
  if type(f) ~= "function" then return nil end
  local ok, v = pcall(f, obj, ...)
  if ok then return v end
  return nil
end
local items = clip_items(timeline, track_type, track_index)
local targets, removed = {{}}, {{}}
for n, i in ipairs(indices) do
  local it = items[i + 1]
  if not it then
    return {{ok = false, error = string.format("%s %d has %d clips (indices 0-%d); index %d does not exist. " ..
      "Nothing was deleted.", track_type, track_index, #items, #items - 1, i)}}
  end
  if names and names[n] ~= it:GetName() then
    return {{ok = false, error = string.format("clip %d is '%s', not '%s'; the timeline changed. Read it again " ..
      "with get_resolve_state. Nothing was deleted.", i, tostring(it:GetName()), names[n])}}
  end
  targets[#targets + 1] = it
  removed[#removed + 1] = {{index = i, name = it:GetName(), start_seconds = (it:GetStart() - start) / fps,
    end_seconds = (it:GetEnd() - start) / fps}}
end
-- DeleteClips only works on the Edit page (measured on 21.0.4).
local page = try(resolve, "GetCurrentPage")
if page ~= "edit" then resolve:OpenPage("edit") end
local ok = timeline:DeleteClips(targets, ripple)
if page and page ~= "edit" then resolve:OpenPage(page) end
local after = clip_items(timeline, track_type, track_index)
local deleted = #items - #after
print(string.format("[resolve-pilot] Deleted %d / %d clips from %s %d", deleted, #targets, track_type, track_index))
local out = {{ok = (ok and deleted == #targets) and true or false, deleted = deleted, requested = #targets,
  removed = removed, ripple = ripple, track = track_type .. " " .. track_index, clips_before = #items,
  clips_after = #after, timeline = timeline:GetName(),
  timeline_duration_seconds = (timeline:GetEndFrame() - start) / fps}}
if not out.ok then
  out.error = "DeleteClips returned " .. tostring(ok) .. " and " .. deleted .. " of " .. #targets ..
    " clips are gone. Check the timeline with get_resolve_state."
end
return out
"""


@_snippet
def snippet_open_page(page: str) -> str:
    """Switch Resolve to a page: media, cut, edit, fusion, color, fairlight, deliver."""
    p = _pick(page, PAGES, "page")
    return f"""-- resolve-pilot: open_page
local ok = resolve:OpenPage({to_lua(p)})
print("[resolve-pilot] OpenPage {p}: " .. tostring(ok))
return {{ok = ok and true or false, page = {to_lua(p)}}}
"""


# ────────────────────────────────────────────────────────────────────────────
# Introspection
# ────────────────────────────────────────────────────────────────────────────

def _describe(fn: Callable[..., str]) -> str:
    doc = inspect.getdoc(fn) or ""
    return doc.split("\n", 1)[0].strip()


def list_snippets() -> list[dict]:
    """Return name, description and parameters of every snippet."""
    out = []
    for name, fn in _SNIPPETS.items():
        params = []
        for p in inspect.signature(fn).parameters.values():
            entry: dict[str, Any] = {"name": p.name, "required": p.default is inspect.Parameter.empty}
            if p.default is not inspect.Parameter.empty:
                entry["default"] = p.default
            params.append(entry)
        out.append({"name": name, "description": _describe(fn), "params": params})
    return out


def render_snippet(name: str, args: dict[str, Any] | None = None) -> str:
    """Render snippet ``name`` with ``args``; raises ValueError with guidance on misuse."""
    key = name.strip()
    if key.startswith("snippet_"):
        key = key[len("snippet_"):]
    fn = _SNIPPETS.get(key)
    if fn is None:
        raise ValueError(f"Unknown snippet {name!r}. Available: {', '.join(_SNIPPETS)}")
    sig = inspect.signature(fn)
    try:
        bound = sig.bind(**(args or {}))
    except TypeError as e:
        raise ValueError(f"Bad arguments for snippet {key!r}: {e}. Signature: {key}{sig}") from e
    return fn(*bound.args, **bound.kwargs)
