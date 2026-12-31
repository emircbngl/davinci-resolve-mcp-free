-- For the selftest's own tests: the mock draws what is on the timeline, roughly. Clips are
-- one colour (by file name), titles and overlays lighten the picture, zoom enlarges the white
-- box of rp-box. Enough for the checks to tell a tool that worked from one that did not.
local SIZE = 32

local function rgb_of(name)
  if name:find("rp%-red") or name:find("rp%-pal") then return { 220, 0, 0 } end
  if name:find("rp%-green") then return { 0, 190, 0 } end
  if name:find("rp%-blue") then return { 0, 0, 220 } end
  return { 0, 0, 0 }
end

local function key_at(comp_tool, input, frame, default)
  local plugged = rawget(getmetatable(comp_tool).__index, input)
  if not (plugged and plugged.GetKeyFrames) then return default end
  local last_f, last_v, value
  local frames = {}
  for f in pairs(plugged:GetKeyFrames()) do frames[#frames + 1] = f end
  table.sort(frames)
  for _, f in ipairs(frames) do
    local v = plugged:GetKeyFrames()[f][1]
    if frame < f then
      value = last_f and last_v + (v - last_v) * (frame - last_f) / (f - last_f) or v
      break
    end
    last_f, last_v = f, v
  end
  return value or last_v or default
end

-- How far along a clip's zoom is: Inspector, a move of animate_clip rendered or keyed.
local function zoom_of(it, at)
  local z, part = it.props.ZoomX, (at - it.start) / it.dur
  if (it.name or ""):find("^move%-") then return 1 + part end
  for _, t in ipairs(it.comp and it.comp.tools or {}) do
    if t.ID == "Transform" and t.wires.Size then return 1 + part end
  end
  return z
end

local layer
function layer(it, at, under)
  local white, base = 0, nil
  local name = it.path or it.name or ""
  local pieces = it.mpi and it.mpi.pieces
  if it.takes then name = it.takes[it.take].mediaPoolItem.name end
  if pieces and not pieces[1].comp then   -- a compound of plain clips
    for _, p in ipairs(pieces) do
      local inside = at - it.start + it.mpi.pieces_start
      if p.track_type == "video" and p.start <= inside and p:GetEnd() > inside then return layer(p, inside, under) end
    end
    return under
  end
  local title = it.comp and it.comp.tool or pieces and pieces[1].comp.tool
  if title then
    base = under
    white = math.min(0.9, #title.inputs.StyledText * key_at(title, "Size", at - it.start, title.inputs.Size) ^ 2)
  elseif name:find("overlay%-") then base, white = under, 0.2
  elseif name:find("rp%-box") or name:find("move%-") then
    local z = zoom_of(it, at)
    base, white = { 0, 0, 0 }, math.min(1, z * z / 9)
  else
    base = rgb_of(name)
    local v = it:GetCurrentVersion()
    local cdl = (it.cdls or {})[v.versionName .. v.versionType] or (not it.cdls and it.cdl)
    local off = it.nodes and it.nodes[1].off
    if cdl and not off and tonumber(cdl.Saturation or 1) == 0 then
      local grey = (base[1] + base[2] + base[3]) / 3
      base = { grey, grey, grey }
    end
  end
  local fade = it.fades and it.fades.FadeIn or 0
  local strength = it.props.Opacity / 100 * (fade > 0 and math.min(1, (at - it.start) / fade) or 1)
  local out = {}
  for i = 1, 3 do
    local own = base[i] * (1 - white) + 255 * white
    out[i] = title and own or own * strength + under[i] * (1 - strength)
  end
  return out
end

local function picture()
  local tl = mock.project.current
  local fps = tonumber(tl:GetSetting("timelineFrameRate")) or tonumber(mock.project.settings.timelineFrameRate)
  local h, m, s, f = tl:GetCurrentTimecode():match("^(%d+):(%d+):(%d+)[:;](%d+)$")
  local at, rgb = ((h * 60 + m) * 60 + s) * fps + f, { 0, 0, 0 }
  for _, track in ipairs(tl.tracks.video) do
    local under, mixed = rgb, {}
    for _, it in ipairs(track) do
      if it.start <= at and it:GetEnd() > at then
        if it.transition then
          for _, c in ipairs(track) do
            if not c.transition and (c:GetEnd() == it.start + it.dur / 2 or c.start == it.start + it.dur / 2) then
              mixed[#mixed + 1] = layer(c, at, under)
            end
          end
        elseif it.enabled then rgb = layer(it, at, under) end
      end
    end
    if #mixed == 2 then
      for i = 1, 3 do rgb[i] = (mixed[1][i] + mixed[2][i]) / 2 end
    end
  end
  return rgb
end

local Project = getmetatable(mock.project).__index
function Project:ExportCurrentFrameAsStill(path)
  if resolve.page == "deliver" then return false end
  local f = io.open(path, "wb")
  if not f then return false end
  local rgb = picture()
  local pixel = string.char(math.floor(rgb[1]), math.floor(rgb[2]), math.floor(rgb[3]))
  f:write("P6\n" .. SIZE .. " " .. SIZE .. "\n255\n" .. pixel:rep(SIZE * SIZE))   -- ffmpeg goes by content
  f:close()
  return true
end

-- A grade belongs to the version that is showing, and a node keeps its switch.
local Item = getmetatable(mock.project.current.tracks.video[1][1])
local set_cdl, graph, add_version = Item.SetCDL, Item.GetNodeGraph, Item.AddVersion
function Item:SetCDL(cdl)
  if not set_cdl(self, cdl) then return false end
  local v = self:GetCurrentVersion()
  self.cdls = self.cdls or {}
  self.cdls[v.versionName .. v.versionType] = cdl
  return true
end
function Item:AddVersion(name, kind)
  local v = self:GetCurrentVersion()
  local grade = (self.cdls or {})[v.versionName .. v.versionType]
  if not add_version(self, name, kind) then return false end
  if grade then self.cdls[name .. kind] = grade end
  return true
end
function Item:GetNodeGraph()
  self.nodes = self.nodes or { {} }
  return graph(self)
end

-- A render is done at once: the range of the first clip under it, cut with ffmpeg.
local render_job = Project.AddRenderJob
function Project:AddRenderJob()
  local id = render_job(self)
  local j, tl = self.job_info[id], self.current
  for _, it in ipairs(tl.tracks.video[1]) do
    if it.start <= j.MarkIn and it:GetEnd() > j.MarkIn then j.source = it.path end
  end
  return id
end
function Project:StartRendering(jobs)
  self.done = self.done or {}
  local all = true
  for _, id in ipairs(type(jobs) == "table" and jobs or { jobs }) do
    local j = self.job_info[id]
    local command = string.format('ffmpeg -loglevel error -y -stream_loop -1 -t %f -i "%s" -vf scale=%d:%d,setsar=1 -c:v %s "%s/%s"',
      (j.MarkOut + 1 - j.MarkIn) / 24, j.source, j.FormatWidth, j.FormatHeight,
      "libx264 -preset ultrafast -pix_fmt yuv420p", j.TargetDir, j.OutputFilename)
    local said = os.execute(command)
    self.done[id] = said == 0 or said == true   -- true: a LuaJIT built with Lua 5.2 compatibility
    all = all and self.done[id]
  end
  return all
end
function Project:IsRenderingInProgress() return false end
function Project:GetRenderJobStatus(id)
  local done = (self.done or {})[id]
  if done == nil then return { JobStatus = "Ready", CompletionPercentage = 0 } end
  return { JobStatus = done and "Complete" or "Failed", CompletionPercentage = 100 }
end
function Project:StopRendering() end

-- The mock's exports hold no edit: importing one brings back the timeline it was made from.
local Timeline, exported = getmetatable(mock.project.current), {}
local write, Pool = Timeline.Export, getmetatable(mock.project.pool)
function Timeline:Export(path, ...)
  exported[path] = self
  return write(self, path, ...)
end
local read = Pool.ImportTimelineFromFile
function Pool:ImportTimelineFromFile(path, opts)
  if exported[path] then return exported[path]:DuplicateTimeline(opts.timelineName) end
  return read(self, path, opts)
end
