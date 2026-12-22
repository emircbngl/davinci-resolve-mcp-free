-- Put one transition on an edge of a clip, or take it off, and read the track back.
local kind, track = args.track_type, args.track
local items = clip_items(timeline, kind, track)
local clip = items[args.index + 1]
local where = (kind == "video" and "V" or "A") .. track
if not clip then
  return {ok = false, error = where .. " has no clip " .. args.index .. " (it has " .. #items .. ")"}
end
if timeline:GetIsTrackLocked(kind, track) then return {ok = false, error = where .. " is locked"} end
local first = timeline:GetStartFrame()
local edit = args.at == "start" and clip:GetStart() or clip:GetEnd()

-- The transition on this very edge. One that belongs to the clip's other edge may touch it.
local function present()
  for _, t in ipairs(timeline:GetItemListInTrack(kind, track) or {}) do
    if is_transition(t) then
      local from, to, side = t:GetStart(), t:GetEnd(), t:GetProperty("TransitionAlignment")
      if (from < edit and to > edit) or (from == edit and side ~= "left")
          or (to == edit and side ~= "right") then return t end
    end
  end
end
local function describe(t)
  return {transition = t:GetName(), category = t:GetProperty("TransitionCategory"),
          start_seconds = (t:GetStart() - first) / fps, end_seconds = (t:GetEnd() - first) / fps,
          seconds = (t:GetEnd() - t:GetStart()) / fps}
end

local out = {ok = false, timeline = timeline:GetName(), track_type = kind, track = track, index = args.index,
             clip = clip:GetName(), at = args.at, edit_seconds = (edit - first) / fps}
local function say(message)
  out.error = message
  print("[resolve-pilot] " .. message)
  return out
end

local old = present()
if args.remove then
  if not old then return say("There is no transition at the " .. args.at .. " of this clip") end
  out.removed = describe(old)
  local page = resolve:GetCurrentPage()
  if page ~= "edit" then resolve:OpenPage("edit") end   -- DeleteClips works on that page only
  timeline:DeleteClips({old}, false)
  if page and page ~= "edit" then resolve:OpenPage(page) end
  if present() then return say("Resolve kept the transition") end
  out.ok = true
  print("[resolve-pilot] Removed " .. out.removed.transition)
  return out
end
if old then
  out.current = describe(old)
  return say("There is already a " .. old:GetName() .. " there; take it off first with remove=true")
end
if type(clip.AddTransition) ~= "function" then return say("Adding transitions needs Resolve 21.1 or later") end

-- Between two clips both play during the transition, so each needs material beyond the cut:
-- the first one after its end, the second one before its start. Without it Resolve refuses, or
-- goes through black. Titles and generators have as much as it takes.
local before, after
for _, c in ipairs(items) do
  if c:GetEnd() == edit then before = c end
  if c:GetStart() == edit then after = c end
end
local function spare(c, method)
  local ok, n = pcall(function() return (c[method](c)) end)
  return ok and type(n) == "number" and n or math.huge
end
local want = math.max(2, math.floor(args.seconds * fps + 0.5))
local side, length = nil, want
if before and after then
  local tail, head = spare(before, "GetRightOffset"), spare(after, "GetLeftOffset")
  out.spare_seconds = {before = tail < math.huge and tail / fps or nil, after = head < math.huge and head / fps or nil}
  local both = 2 * math.min(tail, head)
  if both >= want then side = "center"
  elseif tail >= want then side = "right"
  elseif head >= want then side = "left"
  else
    length = math.max(both, tail, head)
    if length < 2 then
      return say("The two clips have no material beyond this cut (both are used to their very end). "
        .. "Trim one of them, or fade with set_clip_properties(fade_out_seconds / fade_in_seconds)")
    end
    side = both == length and "center" or tail == length and "right" or "left"
  end
else
  side = args.at == "start" and "right" or "left"   -- alone: inside the clip, from or to black
  length = math.min(want, clip:GetDuration())
end

for _, category in ipairs(args.categories) do
  pcall(function()
    clip:AddTransition({type = args.name, category = category, position = args.at, alignment = side,
                        duration = length})
  end)
  if present() then break end
end
local new = present()
if not new then
  out.unknown = not args.known or nil
  for _, t in ipairs(timeline:GetItemListInTrack(kind, track) or {}) do
    if is_transition(t) and (t:GetStart() == edit or t:GetEnd() == edit) then
      return say("The " .. t:GetName() .. " at the clip's other end leaves no room: make that one shorter")
    end
  end
  return say(args.known and "Resolve did not take a " .. args.name .. " at this cut"
             or "Resolve has no " .. kind .. " transition named '" .. args.name .. "'")
end
for k, v in pairs(describe(new)) do out[k] = v end
out.placed = not (before and after) and "inside the clip" or side == "center" and "across the cut"
  or side == "left" and "before the cut" or "after the cut"
if out.seconds < want / fps then out.shortened_from = args.seconds end
out.ok = true
print("[resolve-pilot] " .. out.transition .. " at " .. out.start_seconds .. " s on " .. where)
return out
