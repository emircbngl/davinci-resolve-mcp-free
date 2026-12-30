-- The media pool's clips: read them, or change the chosen ones. Everything that is changed is
-- read back from Resolve. A clip is "<bin path>" plus its id; the root bin's path is "".
local out = {ok = false, action = args.action}
local function say(message)
  out.error = message
  print("[resolve-pilot] " .. message)
  return out
end

local clips, by_id, bins = {}, {}, {[""] = mp:GetRootFolder()}
local function walk(folder, path)
  for _, item in ipairs(try(folder, "GetClipList") or {}) do
    local clip = {item = item, bin = path, id = try(item, "GetUniqueId")}
    clips[#clips + 1] = clip
    if clip.id then by_id[clip.id] = clip end
  end
  for _, sub in ipairs(try(folder, "GetSubFolderList") or {}) do
    local below = (path == "" and "" or path .. "/") .. tostring(try(sub, "GetName"))
    bins[below] = bins[below] or sub
    walk(sub, below)
  end
end
walk(mp:GetRootFolder(), "")

local function prop(item, key)
  local v = try(item, "GetClipProperty", key)
  return v ~= "" and v or nil
end

-- The clips asked for: by id, or everything in a bin and the bins below it, or all.
local chosen = {}
if args.ids then
  local missing = {}
  for _, id in ipairs(args.ids) do
    if by_id[id] then chosen[#chosen + 1] = by_id[id] else missing[#missing + 1] = id end
  end
  if #missing > 0 then
    out.unknown_ids = missing
    return say(#missing .. " id(s) are not in this project's media pool. Nothing was changed")
  end
else
  local bin = args.bin or ""
  if not bins[bin] then return say("The media pool has no bin '" .. bin .. "'. Nothing was changed") end
  for _, clip in ipairs(clips) do
    if bin == "" or clip.bin == bin or clip.bin:sub(1, #bin + 1) == bin .. "/" then
      chosen[#chosen + 1] = clip
    end
  end
end

if args.action == "read" then
  -- Which clips lie on a timeline. What sits inside a compound or multicam clip cannot be
  -- seen from outside, so those containers are counted.
  local used, sealed, timelines = {}, {}, {}
  local count = args.usage and project:GetTimelineCount() or 0
  for t = 1, count do
    local id = try(try(project:GetTimelineByIndex(t), "GetMediaPoolItem"), "GetUniqueId")
    if id then timelines[id] = true end
  end
  for t = 1, count do
    local tl = project:GetTimelineByIndex(t)
    for _, kind in ipairs({"video", "audio", "subtitle"}) do
      for i = 1, tl:GetTrackCount(kind) do
        for _, it in ipairs(tl:GetItemListInTrack(kind, i) or {}) do
          local item = try(it, "GetMediaPoolItem")
          local id = try(item, "GetUniqueId")
          if id then
            used[id] = true
            if not timelines[id] and not prop(item, "File Path") then sealed[id] = true end
          end
        end
      end
    end
  end
  out.clips = {}
  for i, clip in ipairs(chosen) do
    local item = clip.item
    local row = {id = clip.id, name = try(item, "GetName"), bin = clip.bin, path = prop(item, "File Path"),
      type = prop(item, "Type"), fps = num(prop(item, "FPS")), frames = num(prop(item, "Frames")),
      status = prop(item, "Online Status")}
    if args.usage then
      -- Resolve's own count also sees into compound clips, where it has one.
      row.used = used[clip.id] or (num(prop(item, "Usage")) or 0) > 0
    end
    if args.metadata then
      row.metadata, row.flags = {}, {}
      for _, key in ipairs(args.metadata) do
        local v = try(item, "GetMetadata", key)
        if v ~= nil and v ~= "" then row.metadata[#row.metadata + 1] = {field = key, value = v} end
      end
      if #args.metadata == 0 then
        for key, v in pairs(try(item, "GetMetadata") or {}) do
          if key ~= "__flags" and v ~= "" then row.metadata[#row.metadata + 1] = {field = key, value = v} end
        end
        table.sort(row.metadata, function(a, b) return tostring(a.field) < tostring(b.field) end)
      end
      for k, flag in ipairs(try(item, "GetFlagList") or {}) do row.flags[k] = flag end
      row.proxy = prop(item, "Proxy Media Path")
    end
    out.clips[i] = row
    if args.print and i <= 200 then
      print(table.concat({tostring(row.id), tostring(row.name), "bin: " .. row.bin,
        row.used == nil and "" or row.used and "used" or "UNUSED", row.status or "", row.path or ""}, " | "))
    end
  end
  out.sealed = 0
  for _ in pairs(sealed) do out.sealed = out.sealed + 1 end
  out.timelines, out.ok = count, true
  print("[resolve-pilot] " .. #chosen .. " clip(s) in the media pool")
  return out
end

out.clips, out.changed, out.failed = {}, 0, 0
local function done(clip, row, problem)
  row.id, row.name, row.ok, row.error = clip.id, try(clip.item, "GetName"), not problem, problem
  if problem then out.failed = out.failed + 1 else out.changed = out.changed + 1 end
  out.clips[#out.clips + 1] = row
end
local function finish(what)
  out.ok = out.failed == 0
  if out.ok then
    print("[resolve-pilot] " .. what .. ": " .. out.changed .. " clip(s)")
    return out
  end
  return say(what .. ": " .. out.failed .. " of " .. #out.clips .. " clip(s) did not change as asked, see clips[].error")
end

if args.action == "set" then
  for _, clip in ipairs(chosen) do
    local item, wrong, before = clip.item, {}, {}
    for _, m in ipairs(args.metadata) do
      local was = try(item, "GetMetadata", m.field)
      if was ~= nil and tostring(was) ~= m.value then
        before[#before + 1] = {field = m.field, value = tostring(was)}
      end
      try(item, "SetMetadata", m.field, m.value)
      local now = try(item, "GetMetadata", m.field)
      if tostring(now == nil and "" or now) ~= m.value then wrong[#wrong + 1] = m.field end
    end
    if args.clear_flags then try(item, "ClearFlags", "All") end
    local function flags()
      local has, list = {}, {}
      for i, f in ipairs(try(item, "GetFlagList") or {}) do has[f], list[i] = true, f end
      return has, list
    end
    local has = flags()
    for _, color in ipairs(args.flags) do
      if not has[color] then try(item, "AddFlag", color) end
    end
    local list
    has, list = flags()
    for _, color in ipairs(args.flags) do if not has[color] then wrong[#wrong + 1] = color .. " flag" end end
    if args.clear_flags and #list > #args.flags then wrong[#wrong + 1] = "clear_flags" end
    done(clip, {before = before, flags = list},
      #wrong > 0 and "Resolve did not keep: " .. table.concat(wrong, ", ") or nil)
  end
  return finish("Set")
end

if args.action == "move" then
  -- args.moves = {{bin = "Day 1/A", ids = {...}}, ...}. Nothing moves if an id is gone.
  local gone = {}
  for _, move in ipairs(args.moves) do
    for _, id in ipairs(move.ids) do if not by_id[id] then gone[#gone + 1] = id end end
  end
  if #gone > 0 then
    out.unknown_ids = gone
    return say(#gone .. " id(s) are not in this project's media pool. Nothing was moved")
  end
  local before = mp:GetCurrentFolder()
  out.bins_created = {}
  for _, move in ipairs(args.moves) do
    local folder, problem, created = open_bin(move.bin)
    for _, name in ipairs(created or {}) do out.bins_created[#out.bins_created + 1] = name end
    local items = {}
    for _, id in ipairs(move.ids) do
      if by_id[id].bin ~= move.bin then items[#items + 1] = by_id[id].item end
    end
    if folder and #items > 0 then try(mp, "MoveClips", items, folder) end
    local there = {}
    for _, item in ipairs(try(folder, "GetClipList") or {}) do there[try(item, "GetUniqueId") or 0] = true end
    for _, id in ipairs(move.ids) do
      done(by_id[id], {from = by_id[id].bin, to = move.bin},
        not there[id] and (problem or "Resolve did not move it") or nil)
    end
  end
  if before then mp:SetCurrentFolder(before) end   -- AddSubFolder may have changed it
  return finish("Moved")
end

-- link_proxy: args.links = {{id = .., path = ..}, ...}; unlink_proxy: the chosen clips.
if args.action == "link_proxy" then
  for _, link in ipairs(args.links) do
    local clip = by_id[link.id]
    if not clip then return say("No clip with the id " .. link.id .. " in this project's media pool") end
  end
  for _, link in ipairs(args.links) do
    local clip = by_id[link.id]
    local said = try(clip.item, "LinkProxyMedia", link.path)
    local now = prop(clip.item, "Proxy Media Path")
    done(clip, {proxy = now or link.path, read_back = now ~= nil},
      (not said or now and not same_path(now, link.path))
        and "Resolve did not link it (it wants the same length and start timecode as the clip)" or nil)
  end
  return finish("Linked proxies")
end
for _, clip in ipairs(chosen) do
  local was = prop(clip.item, "Proxy Media Path")
  local said = try(clip.item, "UnlinkProxyMedia")
  done(clip, {was = was}, (prop(clip.item, "Proxy Media Path") or was and not said)
    and "Resolve did not unlink it" or nil)
end
return finish("Unlinked proxies")
