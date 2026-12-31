-- A second copy of a title, at another time. A compound title (add_title) is laid down again
-- from its media pool item. A native title or generator has none, so what follows this file,
-- insert_fusion_template.lua, copies the timeline, keeps only the title in the copy and brings
-- it over the way it brings a new template: whole, with its animation and Inspector settings.
do
  local track, index = args.source[1], args.source[2]
  local first = timeline:GetStartFrame()
  local function refuse(message, more)
    local out = more or {}
    out.ok, out.error, out.timeline = false, message, timeline:GetName()
    print("[resolve-pilot] " .. message)
    return out
  end
  local items = clip_items(timeline, "video", track)
  local it = items[index + 1]
  if not it then return refuse("V" .. track .. " has no clip " .. index .. " (it has " .. #items .. ")") end
  local name, mpi = it:GetName(), it:GetMediaPoolItem()
  local path = mpi and mpi:GetClipProperty("File Path")
  if path and path ~= "" then
    return refuse("'" .. name .. "' is a clip with a file, not a title: append_clips lays a file down again")
  end
  if not mpi and (it:GetFusionCompCount() or 0) ~= 1 then
    return refuse("'" .. name .. "' is not a Fusion title with one composition")
  end
  if mpi then
    local rec, len = first + math.floor(args.start * fps + 0.5), it:GetDuration()
    local function free(t)
      if timeline:GetIsTrackLocked("video", t) then return false end
      for k, other in pairs(timeline:GetItemListInTrack("video", t) or {}) do
        if k ~= "__flags" and other:GetStart() < rec + len and other:GetEnd() > rec then return false end
      end
      return true
    end
    local count, to = timeline:GetTrackCount("video"), args.track
    if to and to <= count and not free(to) then
      return refuse("V" .. to .. " is locked or already has a clip there; pick another track or time")
    end
    for t = 2, count do if not to and free(t) then to = t end end
    to = to or math.max(2, count + 1)
    local page = resolve:GetCurrentPage()
    if page ~= "edit" and page ~= "cut" then resolve:OpenPage("edit") end
    while timeline:GetTrackCount("video") < to and timeline:AddTrack("video") do end
    local from, own_fps = it:GetLeftOffset() or 0, tonumber(mpi:GetClipProperty("FPS")) or fps
    project:GetMediaPool():AppendToTimeline({{mediaPoolItem = mpi, mediaType = 1, trackIndex = to, recordFrame = rec,
      startFrame = from, endFrame = from + math.max(1, math.floor(len / fps * own_fps + 0.5))}})
    local placed, at
    for i, new in ipairs(clip_items(timeline, "video", to)) do
      if new:GetStart() == rec then placed, at = new, i - 1 end
    end
    local out
    if not placed then
      for t = timeline:GetTrackCount("video"), count + 1, -1 do timeline:DeleteTrack("video", t) end
      out = refuse("Resolve did not place the title on V" .. to)
    else
      -- The new item starts with the Inspector's defaults. ZoomGang first: it ties X to Y.
      local want, left = it:GetProperty() or {}, {}
      if want.ZoomGang ~= nil then placed:SetProperty("ZoomGang", want.ZoomGang) end
      local function differs(key, value)
        local got = placed:GetProperty(key)
        if type(value) == "number" and type(got) == "number" then return math.abs(value - got) > 1e-4 end
        return value ~= got
      end
      for key, value in pairs(want) do
        if key ~= "__flags" and differs(key, value) then placed:SetProperty(key, value) end
      end
      for key, value in pairs(want) do
        if key ~= "__flags" and differs(key, value) then left[#left + 1] = key end
      end
      table.sort(left)
      out = {ok = placed:GetEnd() == rec + len, timeline = timeline:GetName(), name = name, track = to, index = at,
        native = false, shared = true, start_seconds = (rec - first) / fps, end_seconds = (placed:GetEnd() - first) / fps,
        not_copied = #left > 0 and left or nil}
      if not out.ok then
        out.error = "The copy is " .. placed:GetDuration() .. " frames long, the title " .. len
      end
      print("[resolve-pilot] " .. (out.error or ("Placed '" .. name .. "' on V" .. to)))
    end
    if page and resolve:GetCurrentPage() ~= page then resolve:OpenPage(page) end
    return out
  end
end
