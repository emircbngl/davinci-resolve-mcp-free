-- Minimal stand-in for DaVinci Resolve's Lua scripting API, used by the tests to
-- run the real bridge and the real snippets under LuaJIT (Resolve embeds LuaJIT).
-- Only the calls resolve-pilot makes are modelled.

local function basename(path)
  return (path:match("([^/\\]+)$") or path):gsub("%.[^.]*$", "")
end

-- MediaPoolItem ----------------------------------------------------------------
-- Clip properties come back as strings, like the real API. Files listed in
-- mock.media_info get that fps / length; anything else is a 25 fps, 250-frame clip
-- (deliberately not the 24 fps timeline rate, so source-vs-timeline fps mix-ups show).
local Mpi = {}
Mpi.__index = Mpi
local next_id = 0

function Mpi.new(path)
  next_id = next_id + 1
  local info = (mock and mock.media_info or {})[path] or {}
  local m = setmetatable({ id = string.format("mpi-%04d", next_id), path = path, name = (path:match("([^/\\]+)$") or path),
    fps = info.fps or 25, frames = info.frames or 250, audio = info.audio ~= false,
    video = info.video ~= false }, Mpi)
  if path:lower():match("%.srt$") then
    -- Subtitle items: the cues come from the file, like Resolve reads them.
    m.subtitle, m.audio, m.video, m.cues = true, false, false, {}
    local f = io.open(path, "rb")
    local text = f and f:read("*a") or ""
    if f then f:close() end
    local function sec(h, mi, s, ms) return h * 3600 + mi * 60 + s + ms / 1000 end
    for a1, a2, a3, a4, b1, b2, b3, b4, body in text:gmatch(
        "(%d+):(%d+):(%d+),(%d+)%s*%-%->%s*(%d+):(%d+):(%d+),(%d+)\r?\n(.-)\r?\n\r?\n") do
      m.cues[#m.cues + 1] = { sec(a1, a2, a3, a4), sec(b1, b2, b3, b4), body }
    end
  end
  return m
end
function Mpi:GetName() return self.name end
function Mpi:GetUniqueId() return self.id end
function Mpi:GetClipProperty(key)
  if key == "File Path" then return self.path end
  if key == "Type" then
    if self.compound then return "Compound" end
    return self.subtitle and "Subtitle" or (self.video and self.audio and "Video + Audio")
      or (self.video and "Video" or "Audio")
  end
  if key == "FPS" then return self.video and tostring(self.fps) or nil end
  if key == "Frames" then return tostring(self.frames) end
  -- What Resolve reads from the file: "Project" for ordinary footage, "Rec.2100 HLG" for iPhone HDR.
  if key == "Input Color Space" then return self.color_space or "Project" end
  -- Media pool columns (names from other projects' dumps, not measured here).
  if key == "Online Status" then return self.offline and "Offline" or "Online" end
  if key == "Usage" then return tostring(self.usage or 0) end
  if key == "Proxy Media Path" then return self.proxy or "" end
  if key == nil then return { ["File Path"] = self.path, FPS = tostring(self.fps), Frames = tostring(self.frames) } end
  return nil
end

-- Metadata, flags and proxies. A field Resolve does not know is refused; so is a proxy of
-- another length (mock.refuse_proxy).
local METADATA = { Scene = true, Shot = true, Take = true, Keywords = true, Comments = true,
  Description = true, ["Camera #"] = true, ["Camera Type"] = true, ["Date Recorded"] = true }
function Mpi:GetMetadata(key)
  self.metadata = self.metadata or {}
  if key then return self.metadata[key] or "" end
  local out = { __flags = 1 }
  for k, v in pairs(self.metadata) do out[k] = v end
  return out
end
function Mpi:SetMetadata(key, value)
  if not METADATA[key] or type(value) ~= "string" then return false end
  self:GetMetadata()
  self.metadata[key] = value
  return true
end
function Mpi:AddFlag(color) self.flags = self.flags or {}; table.insert(self.flags, color); return true end
function Mpi:GetFlagList() return { unpack(self.flags or {}) } end
function Mpi:ClearFlags(color) if color ~= "All" then return false end self.flags = {}; return true end
function Mpi:LinkProxyMedia(path) if mock.refuse_proxy then return false end self.proxy = path; return true end
function Mpi:UnlinkProxyMedia() self.proxy = nil; return true end

-- TimelineItem ---------------------------------------------------------------
local Item = {}
Item.__index = Item

-- Inspector defaults as a fresh clip reports them. Enum values are the resolve.*
-- constants below, deliberately not 0..n, so a snippet that assumes ordinals fails.
local function default_props()
  return { Pan = 0, Tilt = 0, ZoomX = 1, ZoomY = 1, ZoomGang = true, RotationAngle = 0,
    AnchorPointX = 0, AnchorPointY = 0, Pitch = 0, Yaw = 0, FlipX = false, FlipY = false,
    CropLeft = 0, CropRight = 0, CropTop = 0, CropBottom = 0, CropSoftness = 0, CropRetain = false,
    Distortion = 0, Opacity = 100, CompositeMode = 100, DynamicZoomEase = 200, RetimeProcess = 300,
    MotionEstimation = 400, Scaling = 500, ResizeFilter = 600, DynamicZoomEnabled = false }
end

function Item.new(name, start, dur, path, mpi)
  return setmetatable({ name = name, start = start, dur = dur, path = path, color = "", mpi = mpi,
    left = 0, props = default_props(), enabled = true }, Item)
end
function Item:GetName() return self.name end
function Item:GetUniqueId() return tostring(self) end
function Item:GetStart() return self.start end
function Item:GetEnd() return self.start + self.dur end
function Item:GetDuration() return self.dur end
function Item:GetLeftOffset() return self.left end
function Item:GetClipColor() return self.color end
function Item:SetClipColor(c) self.color = c; return true end
function Item:SetLUT(node, path) self.lut = { node = node, path = path }; return true end
function Item:GetTrackTypeAndIndex() return { self.track_type, self.track_index } end
function Item:GetMediaPoolItem()
  if self.mpi then return self.mpi end
  if self.comp and not self.path then return nil end
  local item = self
  return { GetUniqueId = function() return "media of " .. tostring(item.path or item.name) end,
    GetClipProperty = function(_, key)
    if key == "File Path" then return item.path end
    if key == "Input Color Space" then return item.color_space or "Project" end
  end }
end
-- GetProperty() returns every property; GetProperty(key) one value (nil if unknown).
function Item:GetProperty(key)
  if key == nil then
    local copy = {}
    for k, v in pairs(self.props) do copy[k] = v end
    return copy
  end
  return self.props[key]
end
-- Unknown keys and wrong value types are refused, like Resolve does (it returns false).
-- Fractions come back slightly off, as float storage does, so read-back needs a tolerance.
function Item:SetProperty(key, value)
  local cur = self.props[key]
  if cur == nil or type(cur) ~= type(value) then return false end
  if type(value) == "number" and value ~= math.floor(value) then value = value + 1e-7 end
  self.props[key] = value
  return true
end
function Item:GetClipEnabled() return self.enabled end
function Item:SetClipEnabled(on)
  if type(on) ~= "boolean" then return false end
  self.enabled = on
  return true
end

-- Transitions come back from GetItemListInTrack too (Resolve 20.3): no media pool
-- item and no transform properties.
local Transition = setmetatable({}, { __index = Item })
Transition.__index = Transition
function Transition.new(start, dur)
  return setmetatable({ name = "Cross Dissolve", start = start, dur = dur, color = "" }, Transition)
end
function Transition:GetMediaPoolItem() return nil end
function Transition:GetProperty() return {} end

-- Timeline -------------------------------------------------------------------
local Timeline = {}
Timeline.__index = Timeline

function Timeline.new(name, clips)
  local tl = setmetatable({ name = name, start = 86400, markers = {}, settings = {},
    tracks = { video = { {} }, audio = { {} }, subtitle = {} } }, Timeline)
  local pos = tl.start
  for _, c in ipairs(clips or {}) do
    local it = Item.new(c[1], pos, c[2], c[3])
    it.track_type, it.track_index = "video", 1
    table.insert(tl.tracks.video[1], it)
    pos = pos + c[2]
  end
  return tl
end
function Timeline:GetName() return self.name end
function Timeline:GetUniqueId() return tostring(self) end
function Timeline:GetStartFrame() return self.start end
function Timeline:GetEndFrame()
  local last = self.start
  for _, kind in ipairs({ "video", "audio", "subtitle" }) do
    for _, track in ipairs(self.tracks[kind]) do
      for _, it in ipairs(track) do last = math.max(last, it:GetEnd()) end
    end
  end
  return last
end
-- "" = follows the project settings. The frame rate can only change while empty.
-- mock.reject_fractional_frame_rate: a dotted rate ("23.976") is refused and not
-- stored, which is what Resolve 21.2.0 Free does for a fractional timelineFrameRate.
function Timeline:GetSetting(key) return self.settings[key] or "" end
function Timeline:SetSetting(key, value)
  if key == "timelineFrameRate" and self:GetEndFrame() > self.start then return false end
  if key == "timelineFrameRate" and mock.reject_fractional_frame_rate
      and tostring(value):find(".", 1, true) then
    return false
  end
  self.settings[key] = value
  return true
end
function Timeline:AddTrack(kind)
  if not self.tracks[kind] then return false end
  table.insert(self.tracks[kind], {})
  return true
end
-- Deletes the given items; ripple pulls later items on the same track left.
function Timeline:DeleteClips(items, ripple)
  if resolve.page ~= "edit" then return false end -- Edit page only (measured on 21.0.4)
  local doomed = {}
  for _, it in ipairs(items or {}) do doomed[it] = true end
  for _, kind in ipairs({ "video", "audio", "subtitle" }) do
    for _, track in ipairs(self.tracks[kind]) do
      local i = 1
      while i <= #track do
        local it = track[i]
        if doomed[it] then
          table.remove(track, i)
          if ripple then
            for j = i, #track do track[j].start = track[j].start - it.dur end
          end
        else
          i = i + 1
        end
      end
    end
  end
  return true
end
function Timeline:GetTrackCount(kind) return #self.tracks[kind] end
-- Track name / enable / lock, kept per track; out-of-range indices are refused.
local TRACK_PREFIX = { video = "Video", audio = "Audio", subtitle = "Subtitle" }
function Timeline:_track(kind, i)
  if not (self.tracks[kind] and self.tracks[kind][i]) then return nil end
  self.track_meta = self.track_meta or {}
  local key = kind .. i
  self.track_meta[key] = self.track_meta[key] or { name = TRACK_PREFIX[kind] .. " " .. i,
    enabled = true, locked = false }
  return self.track_meta[key]
end
function Timeline:GetTrackName(kind, i) local t = self:_track(kind, i); return t and t.name end
function Timeline:GetIsTrackEnabled(kind, i) local t = self:_track(kind, i); return t and t.enabled end
function Timeline:GetIsTrackLocked(kind, i) local t = self:_track(kind, i); return t and t.locked end
function Timeline:SetTrackName(kind, i, name)
  local t = self:_track(kind, i)
  if not t or type(name) ~= "string" then return false end
  t.name = name
  return true
end
function Timeline:SetTrackEnable(kind, i, on)
  local t = self:_track(kind, i)
  if not t or type(on) ~= "boolean" then return false end
  t.enabled = on
  return true
end
function Timeline:SetTrackLock(kind, i, on)
  local t = self:_track(kind, i)
  if not t or type(on) ~= "boolean" then return false end
  t.locked = on
  return true
end
local AUDIO_SUBTYPES = { mono = true, stereo = true, ["5.1"] = true, ["7.1"] = true }
function Timeline:AddTrack(kind, sub)
  if not self.tracks[kind] then return false end
  if kind == "audio" and sub ~= nil and not AUDIO_SUBTYPES[sub] then return false end
  table.insert(self.tracks[kind], {})
  return true
end
function Timeline:DeleteTrack(kind, i)
  if not (self.tracks[kind] and self.tracks[kind][i]) then return false end
  table.remove(self.tracks[kind], i)
  return true
end
function Timeline:GetItemListInTrack(kind, index) return (self.tracks[kind] or {})[index] or {} end
function Timeline:AddMarker(frame, color, name, note, duration, data)
  if self.markers[frame] then return false end
  self.markers[frame] = { color = color, name = name, note = note, duration = duration, customData = data }
  return true
end
function Timeline:GetMarkers() return self.markers end
function Timeline:DeleteMarkerByCustomData(data)
  for frame, m in pairs(self.markers) do
    if m.customData == data then self.markers[frame] = nil; return true end
  end
  return false
end
function Timeline:GetStartTimecode() return "01:00:00:00" end
-- Writes a small file naming the format. AAF and EDL need a subtype, as in Resolve.
-- mock.export_lies: return true and write nothing; mock.export_needs_current: only the
-- current timeline exports.
function Timeline:Export(path, kind, sub)
  if type(kind) ~= "number" then return false end
  if (kind == resolve.EXPORT_AAF or kind == resolve.EXPORT_EDL) and sub == nil then return false end
  if mock.export_lies then return true end
  if mock.export_needs_current and mock.project:GetCurrentTimeline() ~= self then return false end
  local f = io.open(path, "wb")
  if not f then return false end
  f:write("timeline ", self.name, " kind ", tostring(kind), " sub ", tostring(sub), "\n")
  f:close()
  self.exported = (self.exported or 0) + 1
  return true
end
function Timeline:GetCurrentVideoItem() return self.tracks.video[1][1] end
function Timeline:GetCurrentTimecode() return self.playhead or "01:00:00:00" end
function Timeline:SetCurrentTimecode(tc) self.playhead = tc; return true end

-- MediaPool / Project ------------------------------------------------------------
local Project = {}
Project.__index = Project

local MediaPool = {}
MediaPool.__index = MediaPool

-- Reads what resolve-pilot's exporter writes: the spine's clips (lane 0) with their
-- frames, source files and transforms. Anything else imports as one 48-frame clip.
local function fcpxml_clips(text)
  local den, num = text:match('frameDuration="(%d+)/(%d+)s"')
  if not den then return nil end
  local function frames(value)
    local n, d = value:match("^(%d+)/(%d+)s$")
    return math.floor(tonumber(n) * tonumber(num) / (tonumber(d) * tonumber(den)) + 0.5)
  end
  local assets, clips = {}, {}
  for attrs in text:gmatch("<asset ([^>]*)>") do
    local src = attrs:match('src="file://([^"]*)"') or ""
    assets[attrs:match('id="([^"]*)"')] = src:gsub("%%(%x%x)", function(h) return string.char(tonumber(h, 16)) end)
  end
  for tag, attrs in text:gmatch("<([%w%-]+) ([^>]*)>") do
    if tag == "asset-clip" and attrs:match('lane="0"') then
      clips[#clips + 1] = { name = attrs:match('name="([^"]*)"'), path = assets[attrs:match('ref="([^"]*)"')],
        offset = frames(attrs:match('offset="([^"]*)"')), left = frames(attrs:match('start="([^"]*)"')),
        dur = frames(attrs:match('duration="([^"]*)"')) }
    elseif tag == "adjust-transform" and #clips > 0 then
      clips[#clips].rotation = tonumber(attrs:match('rotation="([^"]*)"'))
      clips[#clips].zoom = tonumber(attrs:match('scale="([%d%.]+)'))
    end
  end
  return #clips > 0 and clips or nil
end

function MediaPool:ImportTimelineFromFile(path, opts)
  local f = io.open(path, "r")
  if not f then return nil end
  local clips = fcpxml_clips(f:read("*a"))
  f:close()
  local name = (opts or {}).timelineName or basename(path)
  local tl
  if clips then
    tl = Timeline.new(name, {})
    for _, c in ipairs(clips) do
      local it = Item.new(c.name, tl.start + c.offset, c.dur, c.path)
      it.track_type, it.track_index, it.left = "video", 1, c.left
      if c.rotation then it.props.RotationAngle = c.rotation end
      if c.zoom then it.props.ZoomX, it.props.ZoomY = c.zoom, c.zoom end
      table.insert(tl.tracks.video[1], it)
    end
  else
    tl = Timeline.new(name, { { "imported", 48, path } })
  end
  table.insert(self.project.timelines, tl)
  return tl
end

-- Folders ------------------------------------------------------------------------
local Folder = {}
Folder.__index = Folder
function Folder.new(name) return setmetatable({ name = name, clips = {}, subs = {} }, Folder) end
function Folder:GetName() return self.name end
function Folder:GetClipList() local out = {} for i, c in ipairs(self.clips) do out[i] = c end return out end
function Folder:GetSubFolderList() local out = {} for i, f in ipairs(self.subs) do out[i] = f end return out end

function MediaPool:GetRootFolder() return self.root end
function MediaPool:GetCurrentFolder() return self.current end
function MediaPool:SetCurrentFolder(f) if not f then return false end self.current = f; return true end
function MediaPool:AddSubFolder(parent, name)
  local f = Folder.new(name)
  table.insert(parent.subs, f)
  return f
end
-- Plain path strings only: a {FilePath = ...} table imports nothing (measured on 21.0.4).
-- Missing files are skipped. Always imports into the current folder.
function MediaPool:ImportMedia(list)
  local out = {}
  for _, path in ipairs(list or {}) do
    if type(path) == "string" then
      local f = io.open(path, "rb")
      if f then
        f:close()
        local mpi = Mpi.new(path)
        table.insert(self.current.clips, mpi)
        out[#out + 1] = mpi
      end
    end
  end
  self.project.imports = (self.project.imports or 0) + #out
  return out
end
function MediaPool:CreateEmptyTimeline(name)
  for _, t in ipairs(self.project.timelines) do if t.name == name then return nil end end
  local tl = Timeline.new(name)
  table.insert(self.project.timelines, tl)
  return tl -- does not make it current: callers must not rely on that
end
-- clipInfo: startFrame / endFrame are source frames, endFrame EXCLUSIVE (measured on
-- 21.0.4); recordFrame is an absolute timeline frame; omitted = after the track's last
-- item. Items land at the timeline fps, keeping their real-time length.
function MediaPool:AppendToTimeline(infos)
  local tl = self.project.current
  if not tl then return {} end
  local fps = tonumber(tl:GetSetting("timelineFrameRate")) or tonumber(self.project.settings.timelineFrameRate)
  local out = {}
  for _, info in ipairs(infos or {}) do
    local mpi = info.mediaPoolItem
    if type(mpi) ~= "table" or getmetatable(mpi) ~= Mpi then return {} end
    if mpi.subtitle then
      -- Resolve 20.3 crashes when a subtitle item comes with a frame range or media type.
      if info.startFrame or info.endFrame or info.mediaType or info.recordFrame then
        error("MOCK: Resolve would crash here (subtitle item with a range)")
      end
      local track = tl.tracks.subtitle[1]
      if not track then return {} end -- no subtitle track: nothing is added
      -- Captions land at the playhead (measured on 20.3), not at the timeline start.
      local at = tl.start
      local h, mi, sec, ff = (tl.playhead or ""):match("^(%d+):(%d+):(%d+)[:;](%d+)$")
      if h then at = ((h * 60 + mi) * 60 + sec) * math.floor(fps + 0.5) + ff end
      for _, cue in ipairs(mpi.cues) do
        local it = Item.new(cue[3], at + math.floor(cue[1] * fps + 0.5),
          math.floor((cue[2] - cue[1]) * fps + 0.5), mpi.path, mpi)
        it.track_type, it.track_index = "subtitle", 1
        table.insert(track, it)
      end
      out[#out + 1] = mpi
      goto continue
    end
    local s, e = info.startFrame or 0, info.endFrame or mpi.frames
    if s < 0 or e > mpi.frames or e <= s then return {} end
    local dur = math.floor((e - s) / mpi.fps * fps + 0.5)
    local kinds = {}
    if info.mediaType ~= 2 and mpi.video then kinds[#kinds + 1] = "video" end
    if info.mediaType ~= 1 and mpi.audio then kinds[#kinds + 1] = "audio" end
    local index = info.trackIndex or 1
    local pair = {}
    for _, kind in ipairs(kinds) do
      local track = tl.tracks[kind][index]
      if not track then return out end
      local rec = info.recordFrame
      if not rec then
        rec = tl.start
        for _, it in ipairs(track) do rec = math.max(rec, it:GetEnd()) end
      end
      local it = Item.new(mpi.name, rec, dur, mpi.path, mpi)
      it.left, it.track_type, it.track_index = s, kind, index
      it.right = math.floor((mpi.frames - e) / mpi.fps * fps + 0.5)
      pair[#pair + 1] = it
      table.insert(track, it)
      table.sort(track, function(a, b) return a.start < b.start end)
      out[#out + 1] = it
    end
    if pair[2] then pair[1].links, pair[2].links = { pair[2] }, { pair[1] } end
    ::continue::
  end
  return out
end

function Project.new(name)
  local p = setmetatable({ name = name, page = "edit", render_jobs = {},
    settings = { timelineFrameRate = "24", timelineResolutionWidth = "1920",
      timelineResolutionHeight = "1080" } }, Project)
  p.timelines = { Timeline.new("Main", { { "A", 48, "/media/a.mov" }, { "B", 72, "/media/b.mov" } }) }
  p.current = p.timelines[1]
  p.pool = setmetatable({ project = p, root = Folder.new("Master") }, MediaPool)
  p.pool.current = p.pool.root
  return p
end
function Project:GetName() return self.name end
function Project:GetSetting(key) return self.settings[key] end
function Project:GetTimelineCount() return #self.timelines end
function Project:GetTimelineByIndex(i) return self.timelines[i] end
function Project:GetCurrentTimeline() return self.current end
function Project:SetCurrentTimeline(tl) self.current = tl; return true end
function Project:GetMediaPool() return self.pool end
-- Tables from the real API carry an internal "__flags" key next to the list items.
function Project:GetRenderPresetList()
  return { "H.264 Master", "YouTube - 1080p", (self.saved_presets or {})[1], __flags = 4194304 }
end
function Project:RefreshLUTList() self.luts_refreshed = true; return true end
function Project:LoadRenderPreset(name)
  for _, p in ipairs(self:GetRenderPresetList()) do
    if p == name then self.preset = name; return true end
  end
  return false
end
function Project:SetRenderSettings(s)
  self.render_settings = self.render_settings or {}
  for k, v in pairs(s) do self.render_settings[k] = v end
  return true
end
-- Render formats map display name -> extension; codecs map name -> code (Resolve 20.3).
function Project:GetRenderFormats() return { MP4 = "mp4", QuickTime = "mov", __flags = 1 } end
function Project:GetRenderCodecs(ext)
  if ext == "mp4" then return { ["H.264"] = "H264", ["H.265"] = "H265", __flags = 1 } end
  if ext == "mov" then return { ["H.264"] = "H264", ["Apple ProRes 422 HQ"] = "ProRes422HQ" } end
  return {}
end
function Project:SetCurrentRenderFormatAndCodec(f, c)
  local ok = false
  for _, code in pairs(self:GetRenderCodecs(f)) do if code == c then ok = true end end
  if ok then self.render_fc = { format = f, codec = c } end
  return ok
end
function Project:AddRenderJob()
  local id = "job-" .. (#self.render_jobs + 1)
  table.insert(self.render_jobs, id)
  local s = self.render_settings or {}
  local fc = self.render_fc or { format = "mov", codec = "H264" }
  local tl = self.current
  self.job_info = self.job_info or {}
  self.job_info[id] = { VideoFormat = fc.format:upper(), VideoCodec = fc.codec, FormatWidth = s.FormatWidth or 1920,
    FormatHeight = s.FormatHeight or 1080, FrameRate = "24", IsExportAudio = s.ExportAudio ~= false,
    MarkIn = s.SelectAllFrames == false and s.MarkIn or tl.start, MarkOut = s.SelectAllFrames == false and s.MarkOut or tl:GetEndFrame() - 1,
    TargetDir = s.TargetDir or "/out", OutputFilename = (s.CustomName or id) .. "." .. fc.format }
  return id
end
function Project:StartRendering(jobs) self.rendering, self.started_with = true, jobs; return true end
function Project:StopRendering() self.rendering = false end
function Project:DeleteRenderJob(id)
  for i, j in ipairs(self.render_jobs) do if j == id then table.remove(self.render_jobs, i); return true end end
  return false
end
function Project:SaveAsNewRenderPreset(name) self.saved_presets = { name }; return true end
function Project:IsRenderingInProgress() return self.rendering == true end
function Project:GetRenderJobList()
  local out = {}
  for _, id in ipairs(self.render_jobs) do
    local j = { JobId = id, RenderJobName = id, TimelineName = "Main" }
    for k, v in pairs((self.job_info or {})[id] or { TargetDir = "/out", OutputFilename = id .. ".mov" }) do j[k] = v end
    out[#out + 1] = j
  end
  return out
end
function Project:GetRenderJobStatus(id)
  if (mock.job_states or {})[id] then return { JobStatus = mock.job_states[id] } end
  return { JobStatus = self.rendering and "Rendering" or "Ready", CompletionPercentage = self.rendering and 40 or 0,
    EstimatedTimeRemainingInMs = self.rendering and 12000 or nil }
end
-- Copies mock.png_path (a real PNG set by the test) and records the playhead it saw.
function Project:ExportCurrentFrameAsStill(path)
  if resolve.page == "deliver" then return false end -- fails on Deliver (measured on 21.2.0 Free)
  local src = mock.png_path and io.open(mock.png_path, "rb")
  local f = io.open(path, "wb")
  if not (src and f) then return false end
  f:write(src:read("*a"))
  src:close()
  f:close()
  self.stills = self.stills or {}
  table.insert(self.stills, self.current:GetCurrentTimecode())
  self.still_pages = self.still_pages or {}
  table.insert(self.still_pages, resolve.page)
  return true
end

-- Resolve ------------------------------------------------------------------------
local project = Project.new("Test Project")
local pm = { GetCurrentProject = function() return project end }

resolve = {
  page = "edit",
  SCALE_USE_PROJECT = 500, SCALE_CROP = 501, SCALE_FIT = 502, SCALE_FILL = 503, SCALE_STRETCH = 504,
  COMPOSITE_NORMAL = 100, COMPOSITE_SCREEN = 105, COMPOSITE_MULTIPLY = 104,
  DYNAMIC_ZOOM_EASE_LINEAR = 200, DYNAMIC_ZOOM_EASE_IN_AND_OUT = 203,
  RETIME_USE_PROJECT = 300, RETIME_NEAREST = 301, RETIME_FRAME_BLEND = 302, RETIME_OPTICAL_FLOW = 303,
  EXPORT_AAF = 1, EXPORT_DRT = 2, EXPORT_EDL = 3, EXPORT_FCP_7_XML = 4, EXPORT_FCPXML_1_8 = 5,
  EXPORT_FCPXML_1_9 = 6, EXPORT_FCPXML_1_10 = 7, EXPORT_TEXT_CSV = 8, EXPORT_TEXT_TAB = 9,
  EXPORT_OTIO = 10, EXPORT_ALE = 11, EXPORT_ALE_CDL = 12,
  EXPORT_NONE = 20, EXPORT_AAF_NEW = 21, EXPORT_AAF_EXISTING = 22, EXPORT_CDL = 23, EXPORT_SDL = 24,
  EXPORT_MISSING_CLIPS = 25,
  MOTION_EST_USE_PROJECT = 400, RESIZE_FILTER_USE_PROJECT = 600, RESIZE_FILTER_LANCZOS = 610,
  GetProjectManager = function() return pm end,
  GetProductName = function() return "DaVinci Resolve" end,
  GetVersionString = function() return mock.version end,
  GetCurrentPage = function(self) return self.page end,
  OpenPage = function(self, page) self.page = page; return true end,
}

-- Fusion's FontManager: family -> {style -> file}, as measured on 21.1.1 free (macOS).
fusion = {
  FontManager = {
    GetFontList = function()
      return {
        ["Open Sans"] = { Regular = "", Semibold = "", Bold = "" },
        ["Heiti TC"] = { Light = "/System/Library/Fonts/STHeiti Light.ttc",
          Medium = "/System/Library/Fonts/STHeiti Medium.ttc" },
        ["Heiti SC"] = { Light = "/System/Library/Fonts/STHeiti Light.ttc",
          Medium = "/System/Library/Fonts/STHeiti Medium.ttc" },
        ["Lantinghei TC"] = { Demibold = "/x/Lantinghei.ttc", Heavy = "/x/Lantinghei.ttc" },
        ["Hiragino Sans"] = { W3 = "/x/W3.ttc", W6 = "/x/W6.ttc" },
      }
    end,
  },
}

-- Test hook: lets tests reach the mock's internals through the bridge.
mock = {
  project = project,
  version = "21.1.1", -- mock.resolve_21_2_2() switches to that version and its new methods
  media_info = {}, -- [path] = {fps = 30, frames = 90, audio = false, video = false}
  -- Put a dissolve across the cut between the first two clips of the current timeline.
  add_transition = function()
    local tl = project:GetCurrentTimeline()
    local v1 = tl.tracks.video[1]
    table.insert(v1, 2, Transition.new(v1[1]:GetEnd() - 6, 12))
    return #v1
  end,
}

-- Fusion titles ------------------------------------------------------------------
-- InsertFusionTitleIntoTimeline is an INSERT edit on V1 at the playhead (measured on
-- 20.3): it splits the clip under the playhead and pushes everything after it right.
-- A locked V1 gets nothing.
local TITLE_SECONDS = 5

local function playhead_frame(tl)
  local fps = tonumber(tl:GetSetting("timelineFrameRate")) or tonumber(project.settings.timelineFrameRate)
  -- The mock uses a fixed start frame even when the scratch rate changes.
  if tl.playhead == tl:GetStartTimecode() then return tl:GetStartFrame(), fps end
  local h, mi, s, ff = (tl.playhead or ""):match("^(%d+):(%d+):(%d+)[:;](%d+)$")
  if not h then return tl.start, fps end
  return ((h * 60 + mi) * 60 + s) * math.floor(fps + 0.5) + ff, fps
end

-- Splines as measured on 21.2.0 Free: SetKeyFrames(keys, true) replaces the keys with
-- exactly these; GetKeyFrames returns {[frame] = {value, RH = .., LH = ..}}. A spline plugged
-- in where another one sits loses its first key to the first SetKeyFrames (21.2.2 Free).
local function spline()
  local s = { ID = "BezierSpline", keys = {} }
  function s:SetKeyFrames(k, replace)
    if replace then self.keys = {} end
    for f, v in pairs(k) do self.keys[f] = { v[1], RH = v.RH, LH = v.LH } end
    if self.replaced then
      local first = math.huge
      for f in pairs(self.keys) do first = math.min(first, f) end
      self.keys[first], self.replaced = nil, nil
    end
    return true
  end
  function s:GetKeyFrames() return self.keys end
  return s
end
local function plug(wires, key, value)
  if wires[key] and type(value) == "table" and value.ID == "BezierSpline" then value.replaced = true end
  wires[key] = value
end
local function connected(s)
  return { GetConnectedOutput = function() return { GetTool = function() return s end } end }
end

function Timeline:InsertFusionTitleIntoTimeline(name)
  if name == mock.missing_template then return nil end
  local self_timeline = self
  local v1 = self.tracks.video[1]
  if not v1 or self:GetIsTrackLocked("video", 1) then return nil end
  local at, fps = playhead_frame(self)
  local len = TITLE_SECONDS * math.floor(fps + 0.5)
  local out = {}
  for _, it in ipairs(v1) do
    if it.start < at and it:GetEnd() > at then -- split
      local tail = Item.new(it.name, at, it:GetEnd() - at, it.path, it.mpi)
      tail.left = it.left + (at - it.start)
      it.dur = at - it.start
      out[#out + 1] = it
      out[#out + 1] = tail
    else
      out[#out + 1] = it
    end
  end
  for _, it in ipairs(out) do if it.start >= at then it.start = it.start + len end end
  local tool = { inputs = { StyledText = "Title", Size = 0.08, Center = { 0.5, 0.5 },
    Font = "Open Sans", Style = "Semibold" } }
  function tool:SetInput(k, v) self.inputs[k] = v; return true end
  function tool:GetInput(k) return self.inputs[k] end
  tool.Name, tool.ID = "Template", "TextPlus"
  -- A few of Text+'s 309 inputs, with the data types Resolve reports (21.2.0 Free).
  local input_types = { Size = "Number", Opacity1 = "Number", End = "Number", Center = "Point",
    StyledText = "Text", Font = "Text" }
  function tool:GetInputList()
    local list = {}
    for id, kind in pairs(input_types) do
      list[#list + 1] = { GetAttrs = function() return { INPS_ID = id, INPS_DataType = kind } end }
    end
    return list
  end
  local wires = {}
  setmetatable(tool, { __index = wires, __newindex = function(_, k, v) plug(wires, k, v) end })
  local comp = { FindTool = function(_, n) if n == "Template" then return tool end end,
    FindToolByID = function() return nil end, tool = tool }
  local media_out = { Name = "MediaOut1", ID = "MediaOut" }
  -- the animation splines are tools too (named after their input), as in Resolve
  function comp:GetToolList() return { tool, media_out, { Name = "TemplateSize", ID = "BezierSpline" } } end
  function comp:BezierSpline() return spline() end
  function comp:XYPath() return { ID = "XYPath", X = connected(spline()), Y = connected(spline()) } end
  -- For a copied timeline: a composition of its own, with the values and the curves of this one.
  function comp:copy()
    local home = setmetatable({ start = 0, tracks = { video = { {} } } }, { __index = self_timeline })
    local twin = home:InsertFusionTitleIntoTimeline(name).comp
    for k, v in pairs(tool.inputs) do twin.tool.inputs[k] = v end
    for k, v in pairs(wires) do twin.tool[k] = v end
    return twin
  end
  local title = Item.new(name, at, len)
  title.comp, title.track_type, title.track_index = comp, "video", 1
  out[#out + 1] = title
  table.sort(out, function(a, b) return a.start < b.start end)
  for i = #v1, 1, -1 do v1[i] = nil end
  for i, it in ipairs(out) do v1[i] = it end
  return title
end
function Timeline:InsertFusionGeneratorIntoTimeline(name)
  local it = self:InsertFusionTitleIntoTimeline(name)
  if it then it.generator = true end
  return it
end
function Item:GetFusionCompByIndex(i) return i == 1 and self.comp or nil end
function Item:GetFusionCompCount() return self.comp and 1 or 0 end
function Item:SetEnd(frame)
  if mock.reject_template_length or frame <= self.start then return false end
  self.dur = frame - self.start
  return true
end

-- The new item's identity changes when the temporary video nest is unpacked.
function Item:DecomposeInPlace()
  if not self.mpi or not self.mpi.source_timeline then return false end
  if mock.fail_decompose then return false end
  if mock.ignore_decompose then return true end
  local source = self.mpi.source_timeline.tracks.video[1][1]
  local track = project.current.tracks.video[self.track_index]
  for i, it in ipairs(track) do
    if it == self then
      local copy = Item.new(source.name, self.start, source.dur)
      copy.track_type, copy.track_index = self.track_type, self.track_index
      copy.comp, copy.generator, copy.props = source.comp, source.generator, source.props
      track[i] = copy
      return true
    end
  end
  return false
end

-- Wraps items into one compound clip item (and media pool item) in place.
function Timeline:CreateCompoundClip(items, opts)
  if not items or #items == 0 then return nil end
  local first, last = items[1].start, items[1]:GetEnd()
  for _, it in ipairs(items) do first = math.min(first, it.start); last = math.max(last, it:GetEnd()) end
  local fps = tonumber(self:GetSetting("timelineFrameRate")) or tonumber(project.settings.timelineFrameRate)
  local mpi = Mpi.new((opts or {}).name or "Compound Clip")
  mpi.name, mpi.compound, mpi.audio, mpi.video, mpi.fps, mpi.frames = (opts or {}).name or "Compound Clip",
    true, false, true, fps, last - first
  mpi.path = ""   -- a compound clip has no file
  mpi.pieces, mpi.pieces_start = items, first
  table.insert(project.pool.current.clips, mpi)
  local doomed = {}
  for _, it in ipairs(items) do doomed[it] = true end
  local home = items[1].track_index or 1   -- the lowest video track among them
  for _, it in ipairs(items) do
    if it.track_type == "video" then home = math.min(home, it.track_index) end
  end
  for _, tracks in pairs(self.tracks) do
    for _, track in ipairs(tracks) do
      for i = #track, 1, -1 do if doomed[track[i]] then table.remove(track, i) end end
    end
  end
  local cc = Item.new(mpi.name, first, last - first, nil, mpi)
  cc.track_type, cc.track_index = "video", home
  table.insert(self.tracks.video[home], cc)
  table.sort(self.tracks.video[home], function(a, b) return a.start < b.start end)
  return cc
end

function MediaPool:DeleteTimelines(list)
  local doomed = {}
  for _, t in ipairs(list or {}) do doomed[t] = true end
  local tls = self.project.timelines
  for i = #tls, 1, -1 do if doomed[tls[i]] then table.remove(tls, i) end end
  return true
end

function MediaPool:MoveClips(clips, folder)
  local moving = {}
  for _, c in ipairs(clips or {}) do moving[c] = true end
  local function strip(f)
    for i = #f.clips, 1, -1 do if moving[f.clips[i]] then table.remove(f.clips, i) end end
    for _, s in ipairs(f.subs) do strip(s) end
  end
  strip(self.root)
  for _, c in ipairs(clips or {}) do table.insert(folder.clips, c) end
  return true
end

-- Checkpoints ------------------------------------------------------------------------
-- DuplicateTimeline makes the copy current (measured on 20.3).
function Timeline:DuplicateTimeline(name)
  local copy = Timeline.new(name)
  copy.start, copy.settings = self.start, {}
  for k, v in pairs(self.settings) do copy.settings[k] = v end
  for kind, tracks in pairs(self.tracks) do
    copy.tracks[kind] = {}
    for i, track in ipairs(tracks) do
      copy.tracks[kind][i] = {}
      for j, it in ipairs(track) do
        local c = Item.new(it.name, it.start, it.dur, it.path, it.mpi)
        c.left, c.track_type, c.track_index = it.left, it.track_type, it.track_index
        c.generator, c.enabled, c.comp = it.generator, it.enabled, it.comp and it.comp.copy and it.comp:copy()
        for k, v in pairs(it.props or {}) do c.props[k] = v end
        copy.tracks[kind][i][j] = c
      end
    end
  end
  table.insert(project.timelines, copy)
  project.current = copy
  return copy
end
function Timeline:GetMediaPoolItem()
  if not self.pool_item then
    self.pool_item = Mpi.new(self.name)
    self.pool_item.timeline, self.pool_item.source_timeline = true, self
    self.pool_item.path = ""
  end
  self.pool_item.fps = tonumber(self:GetSetting("timelineFrameRate")) or tonumber(project.settings.timelineFrameRate)
  self.pool_item.frames = self:GetEndFrame() - self.start
  return self.pool_item
end
pm.SaveProject = function()
  if mock.save_fails then return false end
  project.saved = (project.saved or 0) + 1
  return true
end
-- The project "database": opening or creating one replaces the open project.
local projects = { project }
local function switch(p) project = p; mock.project = p; return p end
pm.GetProjectListInCurrentFolder = function()
  local out = { __flags = 1 }
  for i, p in ipairs(projects) do out[i] = p.name end
  return out
end
pm.LoadProject = function(_, name)
  for _, p in ipairs(projects) do if p.name == name then return switch(p) end end
  return nil
end
pm.CreateProject = function(_, name)
  for _, p in ipairs(projects) do if p.name == name then return nil end end
  local p = Project.new(name)
  p.timelines, p.current = {}, nil
  table.insert(projects, p)
  return switch(p)
end
-- Resolve's scripting README: not while the project is loaded.
pm.DeleteProject = function(_, name)
  for i, p in ipairs(projects) do
    if p.name == name and p ~= project then table.remove(projects, i); return true end
  end
  return false
end
pm.ExportProject = function(_, name, path, with_stills)
  local f = io.open(path, "wb")
  if not f then return false end
  f:write("DRP " .. name)
  f:close()
  return true
end

-- Grading: SetCDL has no getter in Resolve; the mock records it so tests can look.
function Item:SetCDL(cdl)
  if type(cdl) ~= "table" or not cdl.NodeIndex then return false end
  self.cdl = cdl
  return true
end
function Item:CopyGrades(targets)
  for _, t in ipairs(targets or {}) do t.cdl = self.cdl end
  return true
end

-- Versions, groups, nodes and the gallery follow Resolve's API documentation, not a
-- measurement. mock.refuse[method] = true makes that call do nothing and return false.
mock.refuse = {}
local function refusable(class, method, fn)
  class[method] = function(...)
    if mock.refuse[method] then return false end
    return fn(...)
  end
end
local function versions(it, kind)
  it.versions = it.versions or { [0] = { "Version 1" }, [1] = {} }
  it.version = it.version or { "Version 1", 0 }
  return it.versions[kind]
end
local function position(list, name) for i, n in ipairs(list) do if n == name then return i end end end
function Item:GetVersionNameList(kind) return { __flags = 1, unpack(versions(self, kind)) } end
function Item:GetCurrentVersion()
  versions(self, 0)
  return { versionName = self.version[1], versionType = self.version[2] }
end
refusable(Item, "AddVersion", function(self, name, kind)
  if position(versions(self, kind), name) then return false end
  table.insert(versions(self, kind), name)
  self.version = { name, kind }
  return true
end)
refusable(Item, "LoadVersionByName", function(self, name, kind)
  if not position(versions(self, kind), name) then return false end
  self.version = { name, kind }
  return true
end)
refusable(Item, "RenameVersionByName", function(self, old, new, kind)
  local i = position(versions(self, kind), old)
  if not i then return false end
  self.versions[kind][i] = new
  if self.version[1] == old and self.version[2] == kind then self.version[1] = new end
  return true
end)
refusable(Item, "DeleteVersionByName", function(self, name, kind)
  local i = position(versions(self, kind), name)
  if not i or (self.version[1] == name and self.version[2] == kind) then return false end
  table.remove(self.versions[kind], i)
  return true
end)

local Group = {}
Group.__index = Group
function Group:GetName() return self.name end
refusable(Group, "SetName", function(self, name) self.name = name; return true end)
local function group_list() project.groups = project.groups or { __flags = 1 }; return project.groups end
function Project:GetColorGroupsList() return group_list() end
refusable(Project, "AddColorGroup", function(_, name)
  local g = setmetatable({ name = name }, Group)
  table.insert(group_list(), g)
  return g
end)
refusable(Project, "DeleteColorGroup", function(_, g)
  for i, x in ipairs(group_list()) do if x == g then table.remove(group_list(), i); g.gone = true; return true end end
  return false
end)
function Item:GetColorGroup() return self.group and not self.group.gone and self.group or nil end
refusable(Item, "AssignToColorGroup", function(self, g) self.group = g; return true end)
refusable(Item, "RemoveFromColorGroup", function(self) self.group = nil; return true end)

-- mock.nodes(item, {{label = "Balance", lut = "", tools = {"Primary"}}, ...}); no SetNodeEnabled getter.
function mock.nodes(it, nodes) it.nodes = nodes end
function Item:GetNodeGraph()
  local nodes = self.nodes or { {} }
  return { GetNumNodes = function() return #nodes end,
    GetNodeLabel = function(_, n) return nodes[n].label or "" end,
    GetLUT = function(_, n) return nodes[n].lut or "" end,
    GetToolsInNode = function(_, n) return nodes[n].tools end,
    SetNodeEnabled = function(_, n, on)
      if mock.refuse.SetNodeEnabled or not nodes[n] or type(on) ~= "boolean" then return false end
      nodes[n].off = not on
      return true
    end }
end

resolve.EXPORT_LUT_17PTCUBE, resolve.EXPORT_LUT_33PTCUBE = 30, 31
resolve.EXPORT_LUT_65PTCUBE, resolve.EXPORT_LUT_PANASONICVLUT = 32, 33
local function write(path, text)
  local f = io.open(path, "wb")
  if not f then return false end
  f:write(text)
  f:close()
  return true
end
refusable(Item, "ExportLUT", function(self, kind, path)
  if mock.export_lies then return true end
  return write(path, "LUT " .. kind .. " of " .. self.name)
end)

-- The topmost enabled clip under the playhead.
function Timeline:GetCurrentVideoItem()
  local at = playhead_frame(self)
  for t = #self.tracks.video, 1, -1 do
    for _, it in ipairs(self.tracks.video[t]) do
      if it.enabled and it.start <= at and it:GetEnd() > at then return it end
    end
  end
end
local Album = {}
Album.__index = Album
function Album:GetStills() return { __flags = 1, unpack(self.stills) } end
function Album:GetLabel(still) return still.label end
refusable(Album, "SetLabel", function(_, still, label) still.label = label; return true end)
refusable(Album, "ExportStills", function(_, stills, folder, prefix, format)
  if mock.export_lies then return true end
  for i, still in ipairs(stills) do
    if not write(folder .. "/" .. prefix .. "_1.1." .. i .. "." .. format, "grade of " .. still.of) then return false end
  end
  return true
end)
function Album:DeleteStills(stills)
  for _, gone in ipairs(stills) do
    for i, s in ipairs(self.stills) do if s == gone then table.remove(self.stills, i) end end
  end
  return true
end
local function album(name) return setmetatable({ name = name, stills = {} }, Album) end
mock.albums = { album("Stills 1") }
mock.album = mock.albums[1]
local gallery = {
  GetCurrentStillAlbum = function() return mock.album end,
  SetCurrentStillAlbum = function(_, a) mock.album = a; return true end,
  GetGalleryStillAlbums = function() return { __flags = 1, unpack(mock.albums) } end,
  CreateGalleryStillAlbum = function() mock.albums[#mock.albums + 1] = album("Stills"); return mock.albums[#mock.albums] end,
  GetAlbumName = function(_, a) return a.name end,
  SetAlbumName = function(_, a, name) a.name = name; return true end,
}
function Project:GetGallery() return gallery end
refusable(Timeline, "GrabStill", function(self)
  if resolve.page ~= "color" then return nil end
  local still = { of = self:GetCurrentVideoItem():GetName(), at = self:GetCurrentTimecode() }
  table.insert(mock.album.stills, still)
  return still
end)

function Timeline:SetName(n) self.name = n; return true end
function Timeline:DeleteMarkerAtFrame(f)
  if not self.markers[f] then return false end
  self.markers[f] = nil
  return true
end

-- Marks, takes and links -------------------------------------------------------------
-- From Blackmagic's scripting README, not measured: these show that the snippets read back
-- what they did, not how Resolve behaves. mock.marks_from_zero: marks count from 0.
function Timeline:GetMarkInOut()
  local out = {}
  for k, m in pairs(self.marks or {}) do out[k] = { ["in"] = m[1], out = m[2] } end
  return out
end
function Timeline:SetMarkInOut(a, b, kind)
  if mock.marks_from_zero and a >= self.start then return false end
  self.marks = self.marks or {}
  for _, k in ipairs(kind == "all" and { "video", "audio" } or { kind }) do self.marks[k] = { a, b } end
  return true
end
function Timeline:ClearMarkInOut(kind)
  for _, k in ipairs(kind == "all" and { "video", "audio" } or { kind }) do (self.marks or {})[k] = nil end
  return true
end
function Timeline:SetClipsLinked(items, on)
  if mock.refuse_links then return false end
  for _, a in ipairs(items) do
    a.links = {}
    for _, b in ipairs(items) do if on and b ~= a then table.insert(a.links, b) end end
  end
  return true
end
function Item:GetTakesCount() return #(self.takes or {}) end
function Item:GetSelectedTakeIndex() return self.take or 0 end
function Item:GetTakeByIndex(i) return self.takes[i] end
function Item:AddTake(mpi, a, b)
  if mock.refuse_takes then return false end
  self.takes = self.takes or { { mediaPoolItem = self:GetMediaPoolItem(), startFrame = self.left, endFrame = self.left + self.dur } }
  table.insert(self.takes, { mediaPoolItem = mpi, startFrame = a, endFrame = b })
  self.take = self.take or 1
  return true
end
function Item:SelectTakeByIndex(i)
  self.take = i
  if mock.take_pushes then   -- a take that changes the clip's length and moves the next one
    self.dur = self.dur + 10
    local t = project.current.tracks[self.track_type][self.track_index]
    for _, it in ipairs(t) do if it.start > self.start then it.start = it.start + 10 end end
  end
  return true
end
function Item:DeleteTakeByIndex(i)
  table.remove(self.takes, i)
  if self.take > i then self.take = self.take - 1 end
  return true
end
function Item:FinalizeTake() self.takes, self.take = nil, nil return true end

-- Resolve 21.2.2 Free --------------------------------------------------------------
-- What 21.1 to 21.2.2 added and changed, as measured on 21.2.2 Free. A test that needs it
-- calls mock.resolve_21_2_2(); without that the mock stays the older Resolve.
mock.transitions = { simple = { ["Cross Dissolve"] = true, Push = true }, fusion = { Glitch = true },
  ofx = { ["Burn Away"] = true }, audio = { ["Cross Fade +3 dB"] = true } }
mock.effects = { video = { { category = "ofx", id = "Resolve FX/Resolve FX Blur/Gaussian Blur", name = "Gaussian Blur" },
    { category = "ofx", id = "Resolve FX/Resolve FX Light/Glow", name = "Glow" },
    { category = "fusion", id = "Fusion/Fusion Effects/Glow", name = "Glow" },
    { category = "fusion", id = "Fusion/Fusion Effects/CCTV", name = "CCTV" } },
  audio = { { category = "audio", id = "Audio FX/Fairlight FX/Chorus", name = "Chorus" } } }

local function each_track(tl, fn)
  for _, kind in ipairs({ "video", "audio", "subtitle" }) do
    for i, track in ipairs(tl.tracks[kind]) do fn(track, kind, i) end
  end
end
local function in_order(track) table.sort(track, function(a, b) return a.start < b.start end) end
-- A piece [from, to) of a track is overwritten: clips lose it, are split by it or go.
local function carve(track, from, to, keep)
  for i = #track, 1, -1 do
    local it = track[i]
    if not keep[it] and it.start < to and it:GetEnd() > from then
      if it.start < from and it:GetEnd() > to then
        local tail = Item.new(it.name, to, it:GetEnd() - to, it.path, it.mpi)
        tail.track_type, tail.track_index = it.track_type, it.track_index
        table.insert(track, i + 1, tail)
        it.dur = from - it.start
      elseif it.start < from then it.dur = from - it.start
      elseif it:GetEnd() > to then it.dur = it:GetEnd() - to; it.start = to
      else table.remove(track, i) end
    end
  end
end
-- Lays a clip on the current timeline: mock.place("video", 1, "a", 0, 96, 24, 24), where the last
-- two are the frames of source left before and after it.
function mock.place(kind, index, name, at, dur, left, right)
  local tl = project.current
  while #tl.tracks[kind] < index do tl:AddTrack(kind) end
  local it = Item.new(name, tl.start + at, dur, "/m/" .. name .. ".mov")
  it.track_type, it.track_index, it.left, it.right = kind, index, left or 0, right or 0
  table.insert(tl.tracks[kind][index], it)
  in_order(tl.tracks[kind][index])
  return it
end
-- Links two items, as a clip's picture and sound are.
function mock.link(a, b) a.links, b.links = { b }, { a } end

-- A Fusion tool whose inputs can be connected: tool.Size = spline, tool.Input = other.Output.
local function fusion_tool(comp, name, id)
  local t = { Name = name, ID = id, wires = {} }
  t.Output = { GetTool = function() return t end }
  function t:SetAttrs(a) self.Name = a.TOOLS_Name or self.Name end
  function t:Delete()
    for i, x in ipairs(comp.tools) do if x == t then table.remove(comp.tools, i) end end
    for _, x in ipairs(comp.tools) do
      for k, w in pairs(x.wires) do if w == t.Output then x.wires[k] = nil end end
    end
  end
  comp.tools[#comp.tools + 1] = t
  return setmetatable(t, {
    __index = function(_, key)
      if key == "ParentTool" then return nil end
      return { GetConnectedOutput = function() return t.wires[key] end }
    end,
    __newindex = function(_, key, value) plug(t.wires, key, value) end,
  })
end

function mock.resolve_21_2_2()
  mock.version = "21.2.2.9"
  -- Fusion titles have no offsets any more; the composition starts at the trimmed frame.
  function Item:GetLeftOffset() if self.path or self.mpi then return self.left end end
  function Item:GetRightOffset() if self.path or self.mpi then return self.right or 0 end end
  function Item:GetLinkedItems() return self.links or {} end
  function Item:GetCompoundClip()
    if not (self.mpi and self.mpi.pieces) then return nil end
    local mpi = self.mpi
    return { GetStartFrame = function() return mpi.pieces_start end,
      GetItemListInTrack = function(_, kind, i) return kind == "video" and i == 1 and mpi.pieces or {} end }
  end
  function Item:SetEnd(frame)
    if mock.reject_template_length or frame <= self.start then return false end
    for _, it in ipairs({ self, unpack(self.links or {}) }) do
      it.right = (it.right or 0) + it:GetEnd() - frame
      it.dur = frame - it.start
    end
    return true
  end

  -- Transitions: one per cut; centred it needs material on both sides and is shortened to it;
  -- before the cut it is taken without any (and goes through black).
  function Item:AddTransition(o)
    local track = project.current.tracks[self.track_type][self.track_index]
    if not (mock.transitions[o.category] or {})[o.type] or not o.alignment then return nil end
    local edit, before, after = o.position == "start" and self.start or self:GetEnd(), nil, nil
    for _, it in ipairs(track) do
      if it.transition then
        if it.start <= edit and it:GetEnd() >= edit then return nil end
      elseif it:GetEnd() == edit then before = it
      elseif it.start == edit then after = it end
    end
    local from, n = edit, o.duration
    if o.alignment == "center" then
      if not before then return nil end
      n = math.min(n, 2 * math.min(before.right or 0, after and after.left or math.huge))
      from = edit - math.floor(n / 2)
    elseif o.alignment == "right" then
      if before then n = math.min(n, before.right or 0) end
    else
      if not before then return nil end
      from = edit - n
    end
    if n < 1 then return nil end
    local t = Transition.new(from, n)
    t.name, t.transition, t.track_type, t.track_index = o.type, true, self.track_type, self.track_index
    t.about = { TransitionAlignment = o.alignment, TransitionCategory = o.category,
      TransitionType = o.type, TransitionDuration = n }
    track[#track + 1] = t
    in_order(track)
    return t
  end
  function Transition:GetProperty(key) local a = self.about or {}; if key then return a[key] end return a end

  -- Speed. Offsets count in the clip's own (retimed) frames.
  function Item:GetSpeed() return { Percentage = self.speed or 100, PitchCorrection = true } end
  function Item:SetSpeed(o)
    local tl = project.current
    if tl:GetIsTrackLocked(self.track_type, self.track_index) then return false end
    local f, stop = math.abs(o.Percentage) / math.abs(self.speed or 100), self:GetEnd()
    local own = { [self] = true }
    for _, l in ipairs(self.links or {}) do own[l] = true end
    for it in pairs(own) do
      it.speed = o.Percentage
      if f > 0 then
        local rest = (it.dur + (it.right or 0)) / f
        local dur = o.RippleTimeline and it.dur / f or math.min(it.dur, rest)
        it.left, it.dur, it.right = it.left / f, dur, rest - dur
      end
    end
    local shift = self:GetEnd() - stop
    if o.RippleTimeline and shift ~= 0 then
      each_track(tl, function(track, kind, i)
        if tl:GetIsTrackLocked(kind, i) then return end
        if shift < 0 then carve(track, stop + shift, stop, own) else carve(track, stop, stop, own) end
        for _, it in ipairs(track) do
          if not own[it] then
            if shift > 0 and it.start < stop and it:GetEnd() > stop then it.dur = stop - it.start -- split
            elseif it.start >= stop then it.start = it.start + shift end
          end
        end
        in_order(track)
      end)
    end
    return true
  end
  function Item:GetFades() return { FadeIn = (self.fades or {}).FadeIn or 0, FadeOut = (self.fades or {}).FadeOut or 0 } end
  function Item:SetFades(f)
    if (f.FadeIn or 0) + (f.FadeOut or 0) > self.dur then return false end
    self.fades = f
    return true
  end

  -- Effects. An unknown id raises nothing and adds nothing.
  resolve.GetEffectsList = function(_, kind) return mock.effects[kind] end
  function Item:AddEffect(category, id)
    if mock.refuse_effects then return nil end
    for _, e in ipairs(mock.effects[self.track_type]) do
      if e.category == category and e.id == id then
        self.effects = self.effects or {}
        table.insert(self.effects, { info = e, GetInfo = function() return e end, GetIsEnabled = function() return true end })
        return self.effects[#self.effects]
      end
    end
  end
  function Item:GetEffects(category)
    local out = {}
    for _, e in ipairs(self.effects or {}) do if e.info.category == category then out[#out + 1] = e end end
    return out
  end
  function Item:DeleteEffects(list)
    for _, gone in ipairs(list) do
      for i, e in ipairs(self.effects or {}) do if e == gone then table.remove(self.effects, i) end end
    end
    return true
  end

  -- Moving overwrites what is in the way, adds missing tracks, takes linked items along by the
  -- same number of tracks, and drops a transition on a cut that is left.
  function Timeline:MoveItems(items, to, linked)
    mock.moves = (mock.moves or 0) + 1
    local lead, group, seen = items[1], {}, {}
    for _, it in ipairs(items) do
      if it.start < lead.start then lead = it end
      for _, x in ipairs({ it, unpack(linked and it.links or {}) }) do
        if not seen[x] then seen[x] = true; group[#group + 1] = x end
      end
    end
    local shift, step = (to.startFrame or lead.start) - lead.start, (to.trackIndex or lead.track_index) - lead.track_index
    for _, it in ipairs(group) do
      if it.track_index + step < 1 or it.start + shift < self.start
          or self:GetIsTrackLocked(it.track_type, it.track_index) then return false end
    end
    for _, it in ipairs(group) do
      local track = self.tracks[it.track_type][it.track_index]
      for i = #track, 1, -1 do
        local t = track[i]
        if t == it or (t.transition and t.start < it:GetEnd() and t:GetEnd() > it:GetEnd()) then table.remove(track, i) end
      end
    end
    for _, it in ipairs(group) do
      it.start, it.track_index = it.start + shift, it.track_index + step
      while #self.tracks[it.track_type] < it.track_index do self:AddTrack(it.track_type) end
      local track = self.tracks[it.track_type][it.track_index]
      carve(track, it.start, it:GetEnd(), seen)
      track[#track + 1] = it
      in_order(track)
    end
    return true
  end

  -- A video clip's own composition: it starts at 0 whatever the clip's place in its source.
  function Item:AddFusionComp()
    local comp = { tools = {}, start = 0 }
    local input, output = fusion_tool(comp, "MediaIn1", "MediaIn"), fusion_tool(comp, "MediaOut1", "MediaOut")
    output.Input = input.Output
    function comp:GetToolList() return { __flags = 1, unpack(self.tools) } end
    function comp:FindTool(name) for _, t in ipairs(self.tools) do if t.Name == name then return t end end end
    function comp:FindToolByID(id) for _, t in ipairs(self.tools) do if t.ID == id then return t end end end
    function comp:AddTool(id) return fusion_tool(self, id .. "1", id) end
    function comp:BezierSpline() return spline() end
    function comp:XYPath() return { ID = "XYPath", X = connected(spline()), Y = connected(spline()) } end
    function comp:GetAttrs() return { COMPN_RenderStart = self.start } end
    self.comp = comp
    return comp
  end
  function Item:GetFusionCompNameList() return self.comp and { "Composition 1" } or {} end
  function Item:DeleteFusionCompByName(name) if name == "Composition 1" then self.comp = nil end return true end
end
