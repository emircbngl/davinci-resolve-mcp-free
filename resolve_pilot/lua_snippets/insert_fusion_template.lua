-- Resolve inserts Fusion templates on V1 at the playhead. Only ever do that
-- on our own empty timeline. The target receives a video-only append.
-- With args.source (duplicate_title) the item is not inserted: a copy of the edit is emptied
-- but for that title.
local mp = project:GetMediaPool()
local page, tc = resolve:GetCurrentPage(), timeline:GetCurrentTimecode()
local first, last = timeline:GetStartFrame(), timeline:GetEndFrame()
local start = first + math.floor(args.start * fps + 0.5)
local length = args.duration and math.floor(args.duration * fps + 0.5)
local tracks_before = timeline:GetTrackCount("video")
local scratch, scratch_name, media_id, attempted
local result = {ok = false, timeline = timeline:GetName(), kind = args.kind,
                start_frame = start, start_seconds = (start - first) / fps, fps = fps}

local function available(track)
  if track > timeline:GetTrackCount("video") then return true end
  if timeline:GetIsTrackLocked("video", track) ~= false
      or not timeline:GetIsTrackEnabled("video", track) then return false end
  -- Include transitions in the occupancy check, even though clip indices skip them.
  local items = assert(timeline:GetItemListInTrack("video", track), "Could not read target track")
  for k, it in pairs(items) do
    if k ~= "__flags" and it:GetStart() < start + length and it:GetEnd() > start then return false end
  end
  return true
end

local function pick_track()
  assert(length > 0 and start + length <= last, "Template must fit within the timeline")
  if args.track then
    assert(available(args.track), "V" .. args.track .. " is locked, disabled or occupied")
    return args.track
  end
  local n = timeline:GetTrackCount("video")
  for i = 2, n do if available(i) then return i end end
  return math.max(2, n + 1)
end

local function current(tl)
  local cur = project:GetCurrentTimeline()
  return cur and cur:GetUniqueId() == tl:GetUniqueId() and tl:GetUniqueId() ~= nil
end

local function setting(tl, key)
  return tonumber(tl:GetSetting(key)) or tonumber(project:GetSetting(key))
end

local function place()
  assert(not project:IsRenderingInProgress(), "Stop rendering before inserting a template")
  assert(start < last, "Start must be inside the timeline")
  if length then result.track = pick_track() end
  if page ~= "edit" then
    assert(resolve:OpenPage("edit") and resolve:GetCurrentPage() == "edit", "Open the Edit page")
  end
  local name = "resolve-pilot template " .. tostring({}):match("%x+$")
  -- SetSetting refuses a fractional frame rate, so there an emptied copy of the edit is used.
  local copy = args.source or fps ~= math.floor(fps)
  local created
  if copy then
    created = assert(timeline:DuplicateTimeline(name), "Could not copy the timeline for its frame rate")
  else
    created = assert(mp:CreateEmptyTimeline(name), "Could not create a scratch timeline")
  end
  scratch_name = name
  -- Only a timeline that is surely not the edit may be deleted later.
  assert(created:GetUniqueId() and created:GetUniqueId() ~= timeline:GetUniqueId(),
         "Could not identify scratch timeline")
  scratch = created
  assert(project:SetCurrentTimeline(scratch) and current(scratch) and not current(timeline),
         "Could not switch to a separate scratch timeline")
  local source
  if copy then
    if args.source then
      source = assert(clip_items(scratch, "video", args.source[1])[args.source[2] + 1], "The copy lacks the title")
    end
    local all, keep = {}, source and source:GetUniqueId()
    for _, kind in ipairs({"video", "audio", "subtitle"}) do
      for t = 1, scratch:GetTrackCount(kind) do
        scratch:SetTrackLock(kind, t, false)
        for k, it in pairs(scratch:GetItemListInTrack(kind, t) or {}) do
          if k ~= "__flags" and not (keep and it:GetUniqueId() == keep) then all[#all + 1] = it end
        end
      end
    end
    if #all > 0 then assert(scratch:DeleteClips(all, false), "Could not empty the copied timeline") end
    if source then   -- alone on V1, where a new template would be
      for t = scratch:GetTrackCount("video"), 1, -1 do
        if #clip_items(scratch, "video", t) == 0 then scratch:DeleteTrack("video", t) end
      end
      source = clip_items(scratch, "video", 1)[1]
      assert(source and scratch:GetTrackCount("video") == 1, "Could not single out the title in the copy")
      source:SetClipEnabled(true)
    end
    scratch:SetTrackEnable("video", 1, true)
  end
  for _, key in ipairs({"timelineFrameRate", "timelineResolutionWidth", "timelineResolutionHeight"}) do
    local want = assert(setting(timeline, key), "Missing " .. key)
    if setting(scratch, key) ~= want then
      scratch:SetSetting("useCustomSettings", "1")
      scratch:SetSetting(key, tostring(want))
    end
    assert(setting(scratch, key) == want, "Could not match " .. key)
  end
  local origin = scratch:GetStartFrame()
  local from = source and source:GetStart() - origin or 0
  assert(source or scratch:GetEndFrame() == origin, "Scratch timeline is not empty")
  scratch:SetCurrentTimecode(scratch:GetStartTimecode())
  if source then
    result.kind = nil
  elseif args.kind == "title" then
    source = scratch:InsertFusionTitleIntoTimeline(args.name)
  else
    source = scratch:InsertFusionGeneratorIntoTimeline(args.name)
  end
  if not source then
    result.template_missing = true
    error("Resolve has no Fusion " .. args.kind .. " named '" .. args.name .. "'", 0)
  end
  assert(source:GetStart() == origin + from and source:GetFusionCompCount() == 1
         and not source:GetMediaPoolItem(), "'" .. args.name .. "' did not insert as one Fusion " .. args.kind)
  assert(type(source.DecomposeInPlace) == "function",
         "Native placement requires DecomposeInPlace (Resolve 21.2.1+)")
  length = length or source:GetDuration()
  result.track = pick_track()
  local track = result.track
  if source:GetDuration() ~= length then
    assert(type(source.SetEnd) == "function" and source:SetEnd(origin + length)
           and source:GetDuration() == length, "Could not set template duration on scratch timeline")
  end
  assert(scratch:GetEndFrame() == origin + from + length, "Unexpected scratch length")
  local more = prepare and prepare(source, length) or {}
  local template = assert(source:GetName(), "Missing template name")
  local media = assert(scratch:GetMediaPoolItem(), "Could not read the scratch timeline media")
  media_id = assert(media:GetUniqueId(), "Missing scratch media ID")
  assert(project:SetCurrentTimeline(timeline) and current(timeline), "Could not restore target timeline")
  local count = timeline:GetTrackCount("video")
  while count < track do
    assert(timeline:AddTrack("video") and timeline:GetTrackCount("video") > count,
           "Could not add video track")
    count = timeline:GetTrackCount("video")
  end
  assert(available(track) and current(timeline) and timeline:GetStartFrame() == first
         and timeline:GetEndFrame() == last and not project:IsRenderingInProgress(),
         "Target changed before placement")
  attempted = true
  local added = mp:AppendToTimeline({{mediaPoolItem = media, mediaType = 1, trackIndex = track,
                                     startFrame = from, endFrame = from + length, recordFrame = start}})
  assert(added and #added == 1, "Expected one video-only append")
  local nest = added[1]
  local id = assert(nest:GetUniqueId(), "Missing nested item ID")
  local function at_position()
    local found, index
    for i, item in ipairs(clip_items(timeline, "video", track)) do
      if item:GetStart() < start + length and item:GetEnd() > start then
        assert(not found and item:GetStart() == start and item:GetEnd() == start + length,
               "Unexpected item at target position")
        found, index = item, i - 1
      end
    end
    assert(found and found:GetClipEnabled(), "Missing or disabled item at target position")
    return found, index
  end
  local placed = at_position()
  assert(placed:GetUniqueId() == id and placed:GetMediaPoolItem():GetUniqueId() == media_id
         and placed:GetLeftOffset() == from and current(timeline), "Unexpected nested item")
  assert(placed:DecomposeInPlace(), "Could not decompose the new nested item")
  -- Decomposition invalidates the nested handle. Resolve must now expose a
  -- different item at exactly the same range, with its own Fusion comp.
  local item, index = at_position()
  assert(item:GetUniqueId() and item:GetUniqueId() ~= id and item:GetName() == template
         and not item:GetMediaPoolItem() and item:GetFusionCompCount() == 1
         and item:GetFusionCompByIndex(1) and timeline:GetEndFrame() == last,
         "Could not verify the native Fusion item")
  result.name, result.index, result.clip_id = template, index, item:GetUniqueId()
  result.end_frame, result.duration_frames = item:GetEnd(), item:GetDuration()
  result.end_seconds, result.duration_seconds = (item:GetEnd() - first) / fps, item:GetDuration() / fps
  for k, v in pairs(more) do result[k] = v end
  result.native, result.ok = true, true
end

-- What a failed insert left on the edit is ours to take back: the nest, known by its media,
-- and the empty tracks we added. True only when nothing of ours is there any more.
local function take_back()
  local function nests()
    local found = {}
    for t = 1, timeline:GetTrackCount("video") do
      local items = assert(timeline:GetItemListInTrack("video", t))
      for k, it in pairs(items) do
        local media = k ~= "__flags" and it:GetMediaPoolItem()
        if media and media:GetUniqueId() == media_id then found[#found + 1] = it end
      end
    end
    return found
  end
  local left = media_id and nests() or {}
  if #left > 0 then
    timeline:DeleteClips(left, false)
    left = nests()
  end
  for t = timeline:GetTrackCount("video"), tracks_before + 1, -1 do
    if #assert(timeline:GetItemListInTrack("video", t)) > 0 then break end
    timeline:DeleteTrack("video", t)
  end
  return #left == 0 and (not result.track or available(result.track))
end

local ok, err = pcall(place)
if not ok then result.error = tostring(err):gsub("^[^\n]-:%d+: ", "") end
local restored = pcall(function()
  if not current(timeline) then assert(project:SetCurrentTimeline(timeline) and current(timeline)) end
end)
local undone = result.ok or not attempted
if not result.ok and restored and (attempted or timeline:GetTrackCount("video") > tracks_before) then
  local fine, clean = pcall(take_back)
  undone = fine and clean
end
restored = pcall(function()
  assert(restored)
  if tc and timeline:GetCurrentTimecode() ~= tc then assert(timeline:SetCurrentTimecode(tc)) end
  if page and resolve:GetCurrentPage() ~= page then assert(resolve:OpenPage(page)) end
end) and restored
if not restored then result.restore_failed = true end
-- An append can succeed even when its response is missing. While a nest may still play the
-- scratch timeline, keep it: deleting it would break the nest.
if scratch_name then
  local retained = scratch_name
  if scratch and restored and undone then
    local clean, removed = pcall(function() return mp:DeleteTimelines({scratch}) end)
    if clean and removed then retained = nil end
  end
  result.scratch_timeline = retained
end
if not undone then
  result.check_before_retry = true
  result.error = result.error .. ". Inspect V" .. result.track .. " at frame " .. start .. " before retrying."
end
print("[resolve-pilot] " .. (result.ok and ("Placed " .. result.name .. " on V" .. result.track)
                             or result.error))
return result
