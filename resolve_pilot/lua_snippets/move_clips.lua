-- Move clips in time and between tracks. Resolve overwrites whatever is in the way without a
-- word (measured on 21.2.2), so every destination is checked before anything moves.
-- With args.from (ripple_shift) it is everything from there on, on args.tracks or all tracks.
local kind, track = args.track_type, args.track
local letter = {video = "V", audio = "A", subtitle = "S"}
local first = timeline:GetStartFrame()
local out = {ok = false, timeline = timeline:GetName()}
local function say(message)
  out.error = message .. ". Nothing was moved"
  print("[resolve-pilot] " .. out.error)
  return out
end
if type(timeline.MoveItems) ~= "function" then return say("Moving clips needs Resolve 21.1.2 or later") end

local chosen, lead, shift = {}, nil, 0
if args.from then
  local from = first + math.floor(args.from * fps + 0.5)
  shift = math.floor(args.by * fps + 0.5)
  if shift == 0 then return say("by_seconds is less than half a frame at " .. fps .. " fps") end
  local tracks = args.tracks
  if not tracks then
    tracks = {}
    for _, k in ipairs({"video", "audio"}) do
      for t = 1, timeline:GetTrackCount(k) do tracks[#tracks + 1] = {k, t} end
    end
  end
  for _, place in ipairs(tracks) do
    if place[2] > timeline:GetTrackCount(place[1]) then return say("There is no " .. letter[place[1]] .. place[2]) end
    for _, it in ipairs(clip_items(timeline, place[1], place[2])) do
      if it:GetStart() >= from then chosen[#chosen + 1] = {it, place[1], place[2]} end
    end
  end
  if #chosen == 0 then return say("No clip starts at or after " .. args.from .. " s") end
else
  local items = clip_items(timeline, kind, track)
  for i, index in ipairs(args.indices) do
    local it = items[index + 1]
    if not it then return say(letter[kind] .. track .. " has no clip " .. index .. " (it has " .. #items .. ")") end
    chosen[i] = {it, kind, track}
    if not lead or it:GetStart() < lead:GetStart() then lead = it end
  end
  if args.start then shift = first + math.floor(args.start * fps + 0.5) - lead:GetStart() end
end
local step = args.to_track and args.to_track - track or 0

-- What moves: the clips and, with them, what they are linked to. Linked items change tracks by
-- the same step (a clip going from V1 to V2 takes its sound from A1 to A2).
local group, moving = {}, {}
local function take(it, k, t)
  local id = it:GetUniqueId()
  if moving[id] then return end
  moving[id] = true
  group[#group + 1] = {item = it, id = id, kind = k, track = t, from = it:GetStart(), to = it:GetEnd()}
end
for _, c in ipairs(chosen) do take(c[1], c[2], c[3]) end
if args.linked then
  for _, c in ipairs(chosen) do
    for k, l in pairs(c[1]:GetLinkedItems() or {}) do
      if k ~= "__flags" then
        local place = l:GetTrackTypeAndIndex()
        take(l, place[1], place[2])
      end
    end
  end
end
if shift == 0 and step == 0 then
  out.ok, out.already_there = true, true
  return out
end

-- What stays on a track, read once per track.
local standing = {}
local function staying(k, t)
  local key = k .. t
  if not standing[key] then
    standing[key] = {}
    for _, it in ipairs(clip_items(timeline, k, t)) do
      if not moving[it:GetUniqueId()] then
        table.insert(standing[key], {name = it:GetName(), from = it:GetStart(), to = it:GetEnd()})
      end
    end
  end
  return standing[key]
end

local blocked = {}
for _, m in ipairs(group) do
  local t = m.track + step
  if timeline:GetIsTrackLocked(m.kind, m.track) then return say(letter[m.kind] .. m.track .. " is locked") end
  if t < 1 then
    return say("The linked " .. m.kind .. " on " .. letter[m.kind] .. m.track .. " has no track to go to. "
      .. "Pass linked=false to move the clips without it")
  end
  if m.from + shift < first then return say("'" .. m.item:GetName() .. "' would start before the timeline") end
  if t <= timeline:GetTrackCount(m.kind) then
    if timeline:GetIsTrackLocked(m.kind, t) then return say(letter[m.kind] .. t .. " is locked") end
    for _, other in ipairs(staying(m.kind, t)) do
      if other.from < m.to + shift and other.to > m.from + shift then
        blocked[#blocked + 1] = {track = letter[m.kind] .. t, name = other.name,
          start_seconds = (other.from - first) / fps, end_seconds = (other.to - first) / fps}
      end
    end
  end
end
if #blocked > 0 then
  out.occupied_by = blocked
  return say("There is already a clip there, and Resolve would cut it away")
end

local function survey()
  local rest, transitions = {}, 0
  for _, k in ipairs({"video", "audio", "subtitle"}) do
    for t = 1, timeline:GetTrackCount(k) do
      local clips, passes = clip_items(timeline, k, t)
      transitions = transitions + passes
      for _, it in ipairs(clips) do
        local id = it:GetUniqueId()
        if not moving[id] then rest[id] = {it:GetName(), it:GetStart(), it:GetEnd(), k .. t} end
      end
    end
  end
  return rest, transitions
end
local rest, transitions = survey()
local fine, said
if args.from then
  -- One call takes one place to go to, so each track moves by itself, its links left out: the
  -- linked clips are in the group and move with their own track.
  local lanes, by_place = {}, {}
  for _, m in ipairs(group) do
    local lane = by_place[m.kind .. m.track]
    if not lane then
      lane = {items = {}, track = m.track, name = letter[m.kind] .. m.track, from = m.from}
      by_place[m.kind .. m.track], lanes[#lanes + 1] = lane, lane
    end
    table.insert(lane.items, m.item)
    lane.from = math.min(lane.from, m.from)
  end
  local function move(lane, to)
    return pcall(function()
      return timeline:MoveItems(lane.items, {trackIndex = lane.track, startFrame = to}, false, false)
    end)
  end
  for i, lane in ipairs(lanes) do
    fine, said = move(lane, lane.from + shift)
    if not (fine and said) then
      -- Half a shift puts the edit out of sync: the tracks that did move go back.
      for j = i - 1, 1, -1 do move(lanes[j], lanes[j].from) end
      out.put_back = true
      for _, m in ipairs(group) do
        if m.item:GetStart() ~= m.from or m.item:GetEnd() ~= m.to then out.put_back = false end
      end
      out.error = "Resolve refused to move " .. lane.name .. (fine and "" or " (" .. tostring(said) .. ")")
        .. (out.put_back and ". Every clip is back where it was"
            or ". Some clips are not back where they were: read the timeline before going on")
      local _, left = survey()
      if left < transitions then out.transitions_lost = transitions - left end
      print("[resolve-pilot] " .. out.error)
      return out
    end
  end
else
  local items = {}
  for i, c in ipairs(chosen) do items[i] = c[1] end
  fine, said = pcall(function()
    return timeline:MoveItems(items, {trackIndex = track + step, startFrame = lead:GetStart() + shift},
                              args.linked, false)
  end)
end
out.moved, out.ok = {}, fine and said and true or false
for i, m in ipairs(group) do
  local place = m.item:GetTrackTypeAndIndex()
  out.moved[i] = {name = m.item:GetName(), track = letter[m.kind] .. place[2],
    start_seconds = (m.item:GetStart() - first) / fps, end_seconds = (m.item:GetEnd() - first) / fps}
  if m.item:GetStart() ~= m.from + shift or m.item:GetEnd() ~= m.to + shift or place[2] ~= m.track + step then
    out.ok, out.moved[i].misplaced = false, true
  end
end
local now, left = survey()
local changed = {}
for id, was in pairs(rest) do
  local is = now[id]
  if not is or is[2] ~= was[2] or is[3] ~= was[3] or is[4] ~= was[4] then
    changed[#changed + 1] = was[1]
    out.ok, out.others_changed = false, changed
  end
end
if left < transitions then out.transitions_lost = transitions - left end
if args.from then
  -- A long list says little here: how many on which track, and what is out of place.
  local count, wrong = {}, {}
  for _, m in ipairs(out.moved) do
    count[m.track] = (count[m.track] or 0) + 1
    if m.misplaced then wrong[#wrong + 1] = m end
  end
  out.moved, out.moved_by_track, out.shift_seconds = #group, count, shift / fps
  if #wrong > 0 then out.misplaced = wrong end
  local captions = 0
  for t = 1, timeline:GetTrackCount("subtitle") do
    for _, it in ipairs(clip_items(timeline, "subtitle", t)) do
      if it:GetEnd() > first + math.floor(args.from * fps + 0.5) then captions = captions + 1 end
    end
  end
  if captions > 0 then out.captions_left = captions end
end
if not out.ok then
  out.error = fine and said and "The clips are not where they should be, or others changed: see "
    .. (args.from and "misplaced" or "moved") .. " and others_changed"
    or "Resolve refused the move" .. (fine and "" or ": " .. tostring(said))
end
print("[resolve-pilot] " .. (out.ok and "Moved " .. #group .. " item(s)" or out.error))
return out
