-- The timeline's in and out marks: read, set (with read-back) or clear them.
-- The out mark is the last frame inside the range, as in render settings. Whether Resolve counts
-- marks from 0 or from the timeline's start frame (01:00:00:00) has not been measured, so set
-- tries the start frame first and takes what Resolve reads back.
local first, stop = timeline:GetStartFrame(), timeline:GetEndFrame()
local out = {ok = false, timeline = timeline:GetName(), fps = fps, duration_seconds = (stop - first) / fps}
local function say(message)
  out.error = message
  print("[resolve-pilot] " .. message)
  return out
end
if type(timeline.GetMarkInOut) ~= "function" or type(timeline.SetMarkInOut) ~= "function" then
  return say("This Resolve version has no script calls for in and out marks")
end
local kinds = args.kind == "all" and {"video", "audio"} or {args.kind}
local function read()
  local got, marks = timeline:GetMarkInOut(), {}
  for _, k in ipairs(kinds) do
    local m = type(got) == "table" and got[k]
    if type(m) == "table" and (tonumber(m["in"]) or tonumber(m.out)) then
      marks[k] = {a = tonumber(m["in"]), b = tonumber(m.out)}
    end
  end
  return marks
end
local function base_of(m) return (m.a or m.b) >= first and first or 0 end
local function describe(marks)
  local rows = {}
  for _, k in ipairs(kinds) do
    local m = marks[k]
    if m then
      local base = base_of(m)
      rows[#rows + 1] = {kind = k, in_frame = m.a, out_frame = m.b,
        in_seconds = m.a and (m.a - base) / fps, out_seconds = m.b and (m.b + 1 - base) / fps}
    end
  end
  return rows
end

local before = read()
if args.action == "clear" then
  if type(timeline.ClearMarkInOut) ~= "function" then return say("This Resolve version cannot clear marks by script") end
  timeline:ClearMarkInOut(args.kind)
  out.marks = describe(read())
  if #out.marks > 0 then return say("Resolve kept the marks") end
elseif args.action == "set" then
  local old = before[kinds[1]] or before[kinds[2]]
  local base = old and base_of(old)
  local a = args.from and math.floor(args.from * fps + 0.5) or old and old.a and old.a - base or 0
  local b = args.to and math.floor(args.to * fps + 0.5) - 1 or old and old.b and old.b - base or stop - first - 1
  if a > b then return say("The in mark must come before the out mark") end
  if b >= stop - first then
    return say(string.format("The timeline is only %.3f s long", (stop - first) / fps))
  end
  local function took(from, to)
    timeline:SetMarkInOut(from, to, args.kind)
    local now, any = read(), false
    for _, m in pairs(now) do
      if m.a ~= from or m.b ~= to then return false end
      any = true
    end
    return any
  end
  local set = took(first + a, first + b) or (first > 0 and took(a, b))
  if not set then
    if type(timeline.ClearMarkInOut) == "function" then timeline:ClearMarkInOut(args.kind) end
    for k, m in pairs(before) do if m.a and m.b then timeline:SetMarkInOut(m.a, m.b, k) end end
    out.marks = describe(read())
    return say("Resolve did not take these marks; marks shows what is there now")
  end
end
out.ok, out.marks = true, describe(read())
print("[resolve-pilot] In / out marks: " .. #out.marks)
return out
