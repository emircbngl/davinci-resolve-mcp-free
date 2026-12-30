-- Alternative takes of one clip on the timeline (Resolve's take selector).
local items = clip_items(timeline, "video", args.track)
local it = items[args.index + 1]
local start = timeline:GetStartFrame()
local out = {ok = false, timeline = timeline:GetName(), track = args.track, index = args.index}
local function say(message)
  out.error = message
  print("[resolve-pilot] " .. message)
  return out
end
if not it then return say("V" .. args.track .. " has no clip " .. args.index .. " (it has " .. #items .. ")") end
out.clip = it:GetName()
if type(it.GetTakesCount) ~= "function" then return say("This Resolve version has no script calls for takes") end
local function takes()
  local rows, n = {}, it:GetTakesCount() or 0
  local chosen = n > 0 and it:GetSelectedTakeIndex() or nil
  for i = 1, n do
    local t = it:GetTakeByIndex(i) or {}
    rows[i] = {take = i, selected = i == chosen, name = try(t.mediaPoolItem, "GetName"),
      path = clip_path(t.mediaPoolItem), source_start_frame = t.startFrame, source_end_frame = t.endFrame}
  end
  return rows, chosen
end
local list, chosen = takes()
if args.action == "list" then
  out.ok, out.takes = true, list
  return out
end
if timeline:GetIsTrackLocked("video", args.track) then return say("V" .. args.track .. " is locked") end
if args.action ~= "add" then
  if #list == 0 then return say("'" .. out.clip .. "' has no takes; action='add' gives it some") end
  if args.take and args.take > #list then
    out.takes = list
    return say("There is no take " .. args.take .. " (the clip has " .. #list .. ")")
  end
  if args.action == "delete" and args.take == chosen then
    out.takes = list
    return say("Take " .. args.take .. " is the one in the edit: select another first")
  end
end

local id, from, to = it:GetUniqueId(), it:GetStart(), it:GetEnd()
local rest = survey({[id] = true})
if args.action == "add" then
  local mpi, e
  if args.media_pool_id then
    mpi = find_item(mp:GetRootFolder(), function(m) return try(m, "GetUniqueId") == args.media_pool_id end, true)
    if not mpi then return say("No media pool item with id " .. args.media_pool_id) end
  else
    mpi = find_item(mp:GetRootFolder(), function(m) return same_path(clip_path(m), args.path) end, true)
    if not mpi then
      mpi, out.imported, e = import_into(args.path, mp:GetCurrentFolder())
      if not mpi then return say(e) end
      out.imported = true
    end
  end
  local src = describe_mpi(mpi)
  local sfps = src.fps and src.fps > 0 and src.fps or fps
  local s = math.floor(args.from * sfps + 0.5)
  -- Without an end the take is as long as the clip it stands in for.
  local stop = args.to and math.floor(args.to * sfps + 0.5) or s + math.floor((to - from) / fps * sfps + 0.5)
  if src.frames and stop > src.frames then stop, out.cut_at_source_end = src.frames, true end
  if stop <= s then return say("That range lies outside the source") end
  out.requested = {source_start_frame = s, source_end_frame = stop, source_fps = sfps}
  local said = it:AddTake(mpi, s, stop)
  local now = takes()
  if not said or #now <= #list then return say("Resolve did not add the take") end
elseif args.action == "select" then
  it:SelectTakeByIndex(args.take)
elseif args.action == "delete" then
  it:DeleteTakeByIndex(args.take)
else
  it:FinalizeTake()
end

it = clip_items(timeline, "video", args.track)[args.index + 1] or it
local now, current = takes()
out.takes, out.selected_take = now, current
out.start_seconds, out.end_seconds = (it:GetStart() - start) / fps, (it:GetEnd() - start) / fps
if it:GetStart() ~= from or it:GetEnd() ~= to then
  out.was = {start_seconds = (from - start) / fps, end_seconds = (to - start) / fps}
end
out.others_changed = moved_since(rest, survey({[id] = true, [it:GetUniqueId()] = true}))
if args.action == "select" and current ~= args.take then return say("Resolve did not switch to take " .. args.take) end
if args.action == "delete" and #now ~= #list - 1 then return say("Resolve did not delete the take") end
if args.action == "finalize" and #now > 1 then return say("Resolve kept the take selector") end
if out.others_changed then return say("Other clips moved or changed: see others_changed") end
out.ok = true
print("[resolve-pilot] " .. args.action .. " take: '" .. out.clip .. "' has " .. #now)
return out
