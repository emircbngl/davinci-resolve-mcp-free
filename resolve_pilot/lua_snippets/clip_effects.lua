-- Effects of the Effects Library on clips: what there is, what a clip has, add, take off.
-- Every list comes from Resolve after the change.
local kinds = args.track_type == "audio" and {"audio"} or {"fusion", "ofx"}
local out = {ok = false, action = args.action, timeline = timeline:GetName()}
local function say(message)
  out.error = message
  print("[resolve-pilot] " .. message)
  return out
end
if type(resolve.GetEffectsList) ~= "function" then return say("Effects need Resolve 21.1.2 or later") end

local library
local function catalogue()
  if not library then
    library = {}
    for _, e in ipairs(resolve:GetEffectsList(args.track_type) or {}) do
      library[#library + 1] = {name = e.name, id = e.id, category = e.category,
                               group = e.id:match("^.*/([^/]+)/[^/]+$") or e.category}
    end
  end
  return library
end

if args.action == "available" then
  local want, groups, order = (args.effect or ""):lower(), {}, {}
  out.total = 0
  for _, e in ipairs(catalogue()) do
    if (e.group .. "/" .. e.name):lower():find(want, 1, true) then
      if not groups[e.group] then groups[e.group] = {}; order[#order + 1] = e.group end
      table.insert(groups[e.group], e.name)
      out.total = out.total + 1
    end
  end
  out.groups = {}
  for i, g in ipairs(order) do
    table.sort(groups[g])
    out.groups[i] = {group = g, effects = groups[g]}
    print("[resolve-pilot] " .. g .. ": " .. table.concat(groups[g], ", "))
  end
  out.ok = true
  return out
end

local items = clip_items(timeline, args.track_type, args.track)
local where = (args.track_type == "video" and "V" or "A") .. args.track
out.track_type, out.track, out.clips = args.track_type, args.track, {}
local targets = {}
if args.indices then
  for _, i in ipairs(args.indices) do
    if not items[i + 1] then
      return say(where .. " has no clip " .. i .. " (it has " .. #items .. "). Nothing was changed")
    end
    targets[#targets + 1] = {i, items[i + 1]}
  end
else
  for i, it in ipairs(items) do targets[i] = {i - 1, it} end
end
if #targets == 0 then return say(where .. " has no clips") end

local function effects_of(it)
  local list = {}
  for _, category in ipairs(kinds) do
    for _, e in ipairs(it:GetEffects(category) or {}) do
      local info = e:GetInfo() or {}
      list[#list + 1] = {effect = e, id = info.id, name = info.name, category = category, enabled = e:GetIsEnabled()}
    end
  end
  return list
end

local chosen
if args.action == "add" then
  if timeline:GetIsTrackLocked(args.track_type, args.track) then return say(where .. " is locked") end
  local want, found, similar = args.effect:lower(), {}, {}
  for _, e in ipairs(catalogue()) do
    local name = e.name:lower()
    if name == want or e.id:lower() == want then found[#found + 1] = e
    elseif name:find(want, 1, true) or want:find(name, 1, true) then similar[#similar + 1] = e.name end
  end
  if #found ~= 1 then
    if #found > 1 then
      out.ids = {}
      for i, e in ipairs(found) do out.ids[i] = e.id end
      return say("Several effects are called '" .. args.effect .. "': pass one of the ids")
    end
    table.sort(similar)
    out.similar = similar
    return say("Resolve has no " .. args.track_type .. " effect named '" .. args.effect .. "'")
  end
  chosen = found[1]
end

out.ok = true
for _, target in ipairs(targets) do
  local index, it = target[1], target[2]
  local row = {index = index, name = it:GetName()}
  local wrong
  if args.action == "add" then
    local there = false
    for _, e in ipairs(effects_of(it)) do there = there or e.id == chosen.id end
    if there then
      row.already_there = true
    else
      local fine, said = pcall(function() it:AddEffect(chosen.category, chosen.id) end)
      wrong = not fine and tostring(said) or nil
    end
  elseif args.action == "remove" then
    local want, gone = args.effect:lower(), {}
    for _, e in ipairs(effects_of(it)) do
      if want == "all" or e.id:lower() == want or (e.name or ""):lower() == want then gone[#gone + 1] = e end
    end
    row.removed = #gone
    for _, e in ipairs(gone) do it:DeleteEffects({e.effect}) end
  end
  row.effects = {}
  local has = 0
  for i, e in ipairs(effects_of(it)) do
    row.effects[i] = {name = e.name, category = e.category, enabled = e.enabled}
    if args.action == "add" and e.id == chosen.id then has = has + 1 end
    if args.action == "remove" and (args.effect:lower() == "all" or e.id:lower() == args.effect:lower()
        or (e.name or ""):lower() == args.effect:lower()) then has = has + 1 end
  end
  if (args.action == "add" and has == 0) or (args.action == "remove" and has > 0) then
    row.error = wrong or "Resolve did not " .. args.action .. " it"
    out.ok, out.error = false, "Not every clip changed: see clips[].error"
  end
  out.clips[#out.clips + 1] = row
end
if args.action == "add" then out.effect = {name = chosen.name, category = chosen.category, id = chosen.id} end
print("[resolve-pilot] " .. args.action .. " " .. (args.effect or "") .. ": " .. #targets .. " clip(s) on " .. where)
return out
