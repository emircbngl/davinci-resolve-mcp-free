-- Colour groups: list, put clips in (making the group if needed), take clips out, rename, delete.
local out = {ok = false, action = args.action, timeline = timeline:GetName()}
if type(project.GetColorGroupsList) ~= "function" then
  return failed(out, "This Resolve has no colour group calls in its API")
end
local function groups()
  local list = {}
  for i, g in ipairs(project:GetColorGroupsList() or {}) do list[i] = g end
  return list
end
local function find(name)
  for _, g in ipairs(groups()) do if g:GetName() == name then return g end end
end
local function group_of(it)
  local g = it:GetColorGroup()
  return g and g:GetName() or nil
end
local function names()
  local list = {}
  for i, g in ipairs(groups()) do list[i] = g:GetName() end
  return list
end

if args.action == "list" then
  local place = {}
  for t = 1, timeline:GetTrackCount("video") do
    for i, it in ipairs((clip_items(timeline, "video", t))) do
      local g = group_of(it)
      if g then
        place[g] = place[g] or {}
        table.insert(place[g], {track = t, index = i - 1, name = it:GetName()})
      end
    end
  end
  out.groups = {}
  for i, n in ipairs(names()) do out.groups[i] = {group = n, clips_here = place[n] or {}} end
  out.ok = true
  print("[resolve-pilot] " .. #out.groups .. " colour group(s): " .. table.concat(names(), ", "))
  return out
end

if args.action == "rename" or args.action == "delete" then
  local g = find(args.group)
  if not g then
    out.groups = names()
    return failed(out, "There is no colour group '" .. args.group .. "'")
  end
  if args.action == "rename" then
    if find(args.new_name) then return failed(out, "There already is a colour group '" .. args.new_name .. "'") end
    g:SetName(args.new_name)
    out.ok = find(args.new_name) ~= nil and find(args.group) == nil
  else
    project:DeleteColorGroup(g)
    out.ok = find(args.group) == nil
  end
  out.groups = names()
  if not out.ok then return failed(out, "Resolve did not " .. args.action .. " the group") end
  print("[resolve-pilot] " .. args.action .. ": " .. args.group)
  return out
end

local targets, problem = target_clips(args.track, args.indices)
if not targets then return failed(out, problem) end
local group
if args.action == "assign" then
  group = find(args.group)
  if not group then
    group = project:AddColorGroup(args.group) or find(args.group)
    if not group then return failed(out, "Resolve did not make the colour group '" .. args.group .. "'") end
    out.created = true
  end
end
out.track, out.clips = args.track, {}
local bad = 0
for i, t in ipairs(targets) do
  local was = group_of(t.item)
  if was ~= args.group then
    if group then t.item:AssignToColorGroup(group) else t.item:RemoveFromColorGroup() end
  end
  local now = group_of(t.item)
  local row = {index = t.index, name = t.item:GetName(), group = now}
  if was ~= now then row.was = was end
  if now ~= args.group then row.failed = true; bad = bad + 1 end
  out.clips[i] = row
end
if bad > 0 then
  if out.created and bad == #targets then
    project:DeleteColorGroup(group)
    out.created = nil
  end
  return failed(out, "Resolve did not " .. args.action .. " " .. bad .. " of " .. #targets
    .. " clips: see failed in clips")
end
out.ok = true
print("[resolve-pilot] " .. args.action .. ": " .. #targets .. " clip(s)")
return out
