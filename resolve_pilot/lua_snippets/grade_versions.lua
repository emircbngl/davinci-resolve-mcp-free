-- Grade versions (Color page > Local / Remote Versions) of clips: list, add, load, rename, delete.
-- Everything is checked on every clip before the first change, and read back after it.
local kind = args.kind == "remote" and 1 or 0
local out = {ok = false, action = args.action, kind = args.kind, timeline = timeline:GetName(), track = args.track}
local targets, problem = target_clips(args.track, args.indices)
if not targets then return failed(out, problem) end

local function names_of(it)
  local list = {}
  for i, n in ipairs(it:GetVersionNameList(kind) or {}) do list[i] = n end
  return list
end
local function has(list, name)
  for _, n in ipairs(list) do if n == name then return true end end
  return false
end
local function current(it)
  local v = it:GetCurrentVersion()
  if type(v) ~= "table" then return nil end
  return v.versionName, tonumber(v.versionType) == 1 and "remote" or "local"
end
local function is_current(it, name)
  local n, k = current(it)
  return n == name and k == args.kind
end

if args.action ~= "list" then
  local wrong, said = {}, {}
  for _, t in ipairs(targets) do
    local list, why = names_of(t.item), nil
    if args.action == "add" then
      if has(list, args.name) then why = "already has a version '" .. args.name .. "'" end
    elseif not has(list, args.name) then
      why = "has no " .. args.kind .. " version '" .. args.name .. "'"
    elseif args.action == "rename" and has(list, args.new_name) then
      why = "already has a version '" .. args.new_name .. "'"
    elseif args.action == "delete" and is_current(t.item, args.name) then
      why = "is showing '" .. args.name .. "' (load another version first)"
    end
    if why then
      wrong[#wrong + 1] = t.index
      if #said < 5 then said[#said + 1] = "clip " .. t.index .. " " .. why end
    end
  end
  if #wrong > 0 then
    out.clips_in_the_way = wrong
    if #wrong > #said then said[#said + 1] = "and " .. (#wrong - #said) .. " more" end
    return failed(out, "Nothing was changed: " .. table.concat(said, "; "))
  end
end

out.clips = {}
local bad = 0
for i, t in ipairs(targets) do
  local it, done = t.item, true
  if args.action == "add" then
    it:AddVersion(args.name, kind)
    done = has(names_of(it), args.name)
  elseif args.action == "load" then
    it:LoadVersionByName(args.name, kind)
    done = is_current(it, args.name)
  elseif args.action == "rename" then
    it:RenameVersionByName(args.name, args.new_name, kind)
    local list = names_of(it)
    done = has(list, args.new_name) and not has(list, args.name)
  elseif args.action == "delete" then
    it:DeleteVersionByName(args.name, kind)
    done = not has(names_of(it), args.name)
  end
  local row = {index = t.index, name = it:GetName(), versions = names_of(it)}
  row.current, row.current_kind = current(it)
  if not done then row.failed = true; bad = bad + 1 end
  out.clips[i] = row
end
if bad > 0 then
  return failed(out, "Resolve did not " .. args.action .. " the version on " .. bad .. " of " .. #targets
    .. " clips: see failed in clips")
end
out.ok = true
print("[resolve-pilot] " .. args.action .. ": " .. #targets .. " clip(s)")
return out
