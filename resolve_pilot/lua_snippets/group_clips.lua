-- Link clips, take links apart, or wrap clips in one compound clip.
local letter, kinds = {video = "V", audio = "A", subtitle = "S"}, {V = "video", A = "audio"}
local first = timeline:GetStartFrame()
local out = {ok = false, timeline = timeline:GetName(), action = args.action}
local function say(message)
  out.error = message
  print("[resolve-pilot] " .. message)
  return out
end
local function links(it)
  if type(it.GetLinkedItems) ~= "function" then return nil end
  local list = {}
  for k, l in pairs(it:GetLinkedItems() or {}) do if k ~= "__flags" then list[#list + 1] = l end end
  return list
end

local group, own = {}, {}
local function take(it, kind, track)
  local id = it:GetUniqueId()
  if own[id] then return end
  own[id] = true
  group[#group + 1] = {item = it, id = id, kind = kind, track = track, from = it:GetStart(), to = it:GetEnd()}
end
for _, c in ipairs(args.clips) do
  local kind = kinds[c.letter]
  local items = clip_items(timeline, kind, c.track)
  local it = items[c.index + 1]
  if not it then return say(c.letter .. c.track .. " has no clip " .. c.index .. " (it has " .. #items .. ")") end
  take(it, kind, c.track)
end
-- A link is taken apart as a whole, and a compound clip takes its sound along.
if args.action == "unlink" or (args.action == "compound" and args.linked) then
  for i = 1, #group do
    for _, l in ipairs(links(group[i].item) or {}) do
      local place = l:GetTrackTypeAndIndex()
      take(l, place[1], place[2])
    end
  end
end
local from, to = math.huge, 0
out.clips = {}
for i, g in ipairs(group) do
  if timeline:GetIsTrackLocked(g.kind, g.track) then return say(letter[g.kind] .. g.track .. " is locked") end
  from, to = math.min(from, g.from), math.max(to, g.to)
  out.clips[i] = {name = g.item:GetName(), track = letter[g.kind] .. g.track,
    start_seconds = (g.from - first) / fps, end_seconds = (g.to - first) / fps}
end

if args.action ~= "compound" then
  local want = args.action == "link"
  if #group < 2 then
    return say(want and "Linking needs two clips or more" or "This clip is not linked to anything")
  end
  local items = {}
  for i, g in ipairs(group) do items[i] = g.item end
  local said = timeline:SetClipsLinked(items, want)
  local right, known = true, true
  for _, g in ipairs(group) do
    local list, n = links(g.item), 0
    if not list then known = false else
      for _, l in ipairs(list) do if own[l:GetUniqueId()] then n = n + 1 end end
      if want and n < #group - 1 or not want and n > 0 then right = false end
    end
  end
  if not known then out.read_back = false end   -- GetLinkedItems is missing: only Resolve's word
  if not said or not right then return say("Resolve did not " .. args.action .. " these clips") end
  out.ok = true
  print("[resolve-pilot] " .. args.action .. ": " .. #group .. " clips")
  return out
end

-- What stands between the chosen clips on their own tracks would be in the compound's way.
local between = {}
for _, g in ipairs(group) do
  if not between[g.kind .. g.track] then
    between[g.kind .. g.track] = true
    for i, it in ipairs(clip_items(timeline, g.kind, g.track)) do
      if not own[it:GetUniqueId()] and it:GetStart() < to and it:GetEnd() > from then
        between[#between + 1] = {clip = letter[g.kind] .. g.track .. ":" .. (i - 1), name = it:GetName()}
      end
    end
  end
end
if #between > 0 then
  out.in_between = {unpack(between)}
  return say("Other clips lie between these on the same tracks: add them, or choose clips next to each other")
end
local rest, transitions = survey(own)
local items = {}
for i, g in ipairs(group) do items[i] = g.item end
local cc = timeline:CreateCompoundClip(items, {name = args.name})
if not cc then return say("Resolve did not make the compound clip") end
local place = cc:GetTrackTypeAndIndex()
out.compound = {name = cc:GetName(), track = place and letter[place[1]] .. place[2],
  start_seconds = (cc:GetStart() - first) / fps, end_seconds = (cc:GetEnd() - first) / fps}
-- New items (the compound and its sound) are not in `rest`, so only clips that were there count.
local now, left = survey({})
out.others_changed = moved_since(rest, now)
if left < transitions then out.transitions_gone = transitions - left end   -- those inside it included
for _, g in ipairs(group) do
  if now[g.id] then return say("Not every clip went into the compound clip") end
end
if cc:GetStart() ~= from or cc:GetEnd() ~= to then return say("The compound clip does not cover the clips' range") end
if out.others_changed then return say("Other clips moved or changed: see others_changed") end
out.ok = true
print("[resolve-pilot] Compound clip '" .. out.compound.name .. "' from " .. #group .. " clips")
return out
