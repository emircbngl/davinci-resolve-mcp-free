-- Move clips in time and between tracks. Resolve overwrites whatever is in the way without a
-- word (measured on 21.2.2), so every destination is checked before anything moves.
local kind, track = args.track_type, args.track
local letter = {video = "V", audio = "A", subtitle = "S"}
local items = clip_items(timeline, kind, track)
local first = timeline:GetStartFrame()
local out = {ok = false, timeline = timeline:GetName()}
local function say(message)
  out.error = message .. ". Nothing was moved"
  print("[resolve-pilot] " .. out.error)
  return out
end
if type(timeline.MoveItems) ~= "function" then return say("Moving clips needs Resolve 21.1.2 or later") end

local chosen, lead = {}, nil
for i, index in ipairs(args.indices) do
  local it = items[index + 1]
  if not it then return say(letter[kind] .. track .. " has no clip " .. index .. " (it has " .. #items .. ")") end
  chosen[i] = it
  if not lead or it:GetStart() < lead:GetStart() then lead = it end
end
local shift = args.start and first + math.floor(args.start * fps + 0.5) - lead:GetStart() or 0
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
for _, it in ipairs(chosen) do take(it, kind, track) end
if args.linked then
  for _, it in ipairs(chosen) do
    for k, l in pairs(it:GetLinkedItems() or {}) do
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
    for _, other in ipairs(clip_items(timeline, m.kind, t)) do
      if not moving[other:GetUniqueId()] and other:GetStart() < m.to + shift and other:GetEnd() > m.from + shift then
        blocked[#blocked + 1] = {track = letter[m.kind] .. t, name = other:GetName(),
          start_seconds = (other:GetStart() - first) / fps, end_seconds = (other:GetEnd() - first) / fps}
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
local fine, said = pcall(function()
  return timeline:MoveItems(chosen, {trackIndex = track + step, startFrame = lead:GetStart() + shift},
                            args.linked, false)
end)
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
if not out.ok then
  out.error = fine and said and "The clips are not where they should be, or others changed: see moved and others_changed"
    or "Resolve refused the move" .. (fine and "" or ": " .. tostring(said))
end
print("[resolve-pilot] " .. (out.ok and "Moved " .. #group .. " item(s)" or out.error))
return out
