-- One render job per picture shape. A shape the timeline does not have gets a copy of the
-- timeline at that size (make_version); the open timeline is current again afterwards.
local src, page = timeline, resolve:GetCurrentPage()
local out = {ok = false, timeline = src:GetName(), recipe = args.recipe, versions = {}, rendering = false}
local function finish(r)
  local now = project:GetCurrentTimeline()
  if not now or now:GetUniqueId() ~= src:GetUniqueId() then project:SetCurrentTimeline(src) end
  if page and resolve:GetCurrentPage() ~= page then resolve:OpenPage(page) end
  if r.error then print("[resolve-pilot] " .. r.error) end
  return r
end
if project:IsRenderingInProgress() then
  out.error = "Resolve is rendering. Wait for it (render_status), then call again"
  return finish(out)
end
local bad = set_format(args.format, args.codec)
if bad then return finish(bad) end

local function size_of(tl)
  local function get(k) return tonumber(tl:GetSetting(k)) or tonumber(project:GetSetting(k)) or 0 end
  return get("timelineResolutionWidth"), get("timelineResolutionHeight")
end
local function same_shape(w, h, x, y) return h > 0 and y > 0 and math.abs((w / h) / (x / y) - 1) < 0.01 end
local function even(x) return 2 * math.floor(x / 2 + 0.5) end
local sw, sh = size_of(src)
if sw <= 0 or sh <= 0 then
  out.error = "Resolve did not tell the timeline's frame size"
  return finish(out)
end

local taken = {}
for _, stem in ipairs(args.taken) do taken[stem:lower()] = true end
for _, j in ipairs(project:GetRenderJobList() or {}) do
  if j.OutputFilename then taken[(j.OutputFilename:gsub("%.[^.]*$", "")):lower()] = true end
end
local function free_name(stem)
  local name, n = stem, 1
  while taken[name:lower()] do n = n + 1; name = stem .. "_" .. n end
  taken[name:lower()] = true
  return name
end
local base = (args.name or src:GetName()):gsub('[/\\:*?"<>|%c]', "-")

local function find(name)
  for i = 1, project:GetTimelineCount() do
    local t = project:GetTimelineByIndex(i)
    if t:GetName() == name then return t end
  end
end
local function queue(row, x, y)
  local short = args.short or math.min(sw, sh)
  local w, h = even(short * x / math.min(x, y)), even(short * y / math.min(x, y))
  local tl, tag = src, (row.aspect:gsub(":", "x"))
  if not same_shape(sw, sh, x, y) then
    local name = src:GetName() .. " " .. tag
    tl = find(name)
    if tl then
      if not same_shape(x, y, size_of(tl)) then
        return "The timeline '" .. name .. "' exists and is not " .. row.aspect .. ": rename it"
      end
      row.reused = true
    else
      local made = make_version(src, name, w, h, args.behavior)
      tl = find(name)
      if not made.ok then
        project:SetCurrentTimeline(src)
        if tl then project:GetMediaPool():DeleteTimelines({tl}) end
        return made.error or "Resolve did not take the frame size " .. w .. "x" .. h
      end
      row.created, row.recheck_graphics = true, made.recheck_graphics
    end
  end
  row.timeline = tl:GetName()
  project:SetCurrentTimeline(tl)
  if project:GetCurrentTimeline():GetUniqueId() ~= tl:GetUniqueId() then return "Resolve did not open the timeline" end
  local wrong = set_format(args.format, args.codec)   -- again: it is set for the open timeline
  if wrong then return wrong.error end
  local file = free_name(tag == "timeline" and base or base .. "_" .. tag)
  if not project:SetRenderSettings({SelectAllFrames = true, TargetDir = args.target_dir, CustomName = file,
      FormatWidth = w, FormatHeight = h, ExportVideo = true, ExportAudio = true}) then
    return "Resolve refused these render settings (" .. w .. "x" .. h .. ")"
  end
  local job = project:AddRenderJob()
  if not job then return "AddRenderJob failed. Check the Deliver page (the Free edition limits some formats)" end
  row.job_id = job
  for _, j in ipairs(project:GetRenderJobList() or {}) do
    if j.JobId == job then
      row.width, row.height, row.format, row.codec = j.FormatWidth, j.FormatHeight, j.VideoFormat, j.VideoCodec
      row.output = (j.TargetDir or "") .. args.sep .. (j.OutputFilename or "")
    end
  end
  if tonumber(row.width) ~= w or tonumber(row.height) ~= h then
    return "The job has another frame size than the " .. w .. "x" .. h .. " asked for; it is in the queue"
  end
end

local jobs = {}
out.ok = true
for i, a in ipairs(args.aspects) do
  local row = {aspect = a.aspect}
  row.error = queue(row, a.w or sw, a.h or sh)
  row.ok = row.error == nil
  if row.ok then jobs[#jobs + 1] = row.job_id else out.ok = false end
  out.versions[i] = row
end
project:SetCurrentTimeline(src)
if not out.ok then out.error = "Not every version was queued: see versions[].error" end
if args.start and #jobs > 0 then
  out.started = project:StartRendering(jobs) == true
  out.rendering = project:IsRenderingInProgress() and true or false
  if not out.started then out.ok, out.error = false, "The jobs are queued, but Resolve did not start rendering" end
end
print("[resolve-pilot] Queued " .. #jobs .. " of " .. #args.aspects .. " versions")
return finish(out)
