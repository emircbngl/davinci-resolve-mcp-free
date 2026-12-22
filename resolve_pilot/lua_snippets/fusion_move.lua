-- A zoom / pan on a video clip as one keyed Transform in the clip's own Fusion composition.
local NAME = "ResolvePilotMove"
local items = clip_items(timeline, "video", args.track)
local clip = items[args.index + 1]
local out = {ok = false, timeline = timeline:GetName(), track = args.track, index = args.index}
local function say(message)
  out.error = message
  print("[resolve-pilot] " .. message)
  return out
end
if not clip then return say("V" .. args.track .. " has no clip " .. args.index .. " (it has " .. #items .. ")") end
out.clip = clip:GetName()
if not since(21, 2, 2) then
  return say("Resolve Free before 21.2.2 keeps Fusion moves made by script but does not render them: use mode='render'")
end
local media = clip:GetMediaPoolItem()
if (media and media:GetClipProperty("File Path") or "") == "" then
  return say("'" .. out.clip .. "' is not a video clip; keyframe_fusion animates titles")
end
if timeline:GetIsTrackLocked("video", args.track) then return say("V" .. args.track .. " is locked") end
local count = clip:GetFusionCompCount() or 0
if count > 1 then return say("'" .. out.clip .. "' has " .. count .. " Fusion compositions; leave it one") end
local comp = count == 1 and clip:GetFusionCompByIndex(1) or nil
local move = comp and comp:FindTool(NAME)

if args.remove then
  if not move then return say("There is no move of ours on this clip") end
  local before = move.Input:GetConnectedOutput()
  local after = comp:FindToolByID("MediaOut")
  move:Delete()
  after.Input = before
  local others = 0
  for key, t in pairs(comp:GetToolList(false) or {}) do
    if key ~= "__flags" and t.ID ~= "MediaIn" and t.ID ~= "MediaOut" and t.ID ~= "BezierSpline"
        and t.ID ~= "XYPath" then others = others + 1 end
  end
  if others == 0 then clip:DeleteFusionCompByName((clip:GetFusionCompNameList() or {})[1]) end
  out.ok = clip:GetFusionCompCount() == 0 or not comp:FindTool(NAME)
  out.removed = out.ok
  if not out.ok then return say("Resolve kept the move") end
  print("[resolve-pilot] Removed the move from " .. out.clip)
  return out
end

if not comp then
  comp = clip:AddFusionComp()
  if not comp then return say("Resolve did not open a Fusion composition on this clip") end
end
if not move then
  local last = comp:FindToolByID("MediaOut")
  local input = comp:FindToolByID("MediaIn")
  local source = last and (last.Input:GetConnectedOutput() or input and input.Output)
  if not source then return say("The clip's composition has no MediaIn and MediaOut to work between") end
  move = comp:AddTool("Transform")
  move:SetAttrs({TOOLS_Name = NAME})
  move.Input = source
  last.Input = move.Output
end

local from = comp_offset(clip, comp)
local to = from + clip:GetDuration() - 1
local third = (to - from) / 3
local flat_in = args.easing == "ease_in" or args.easing == "ease_in_out"
local flat_out = args.easing == "ease_out" or args.easing == "ease_in_out"
local function key(spline, a, b)
  spline:SetKeyFrames({[from] = {a, RH = {third, flat_in and 0 or (b - a) / 3}},
                       [to] = {b, LH = {-third, flat_out and 0 or (a - b) / 3}}}, true)
  local rows = {}
  for f, k in pairs(spline:GetKeyFrames() or {}) do
    if type(f) == "number" then rows[#rows + 1] = {seconds = (f - from) / fps, value = k[1]} end
  end
  table.sort(rows, function(x, y) return x.seconds < y.seconds end)
  return rows, #rows == 2 and math.abs(rows[1].value - a) < 1e-4 and math.abs(rows[2].value - b) < 1e-4
end
move.Size, move.Center = nil, nil   -- a curve put in the place of another one loses its first key
local size = comp:BezierSpline()
move.Size = size
local path = comp:XYPath()
move.Center = path
local fine = {}
out.keys = {}
out.keys.Size, fine[1] = key(size, args.size[1], args.size[2])
out.keys["Center.X"], fine[2] = key(path.X:GetConnectedOutput():GetTool(), args.x[1], args.x[2])
out.keys["Center.Y"], fine[3] = key(path.Y:GetConnectedOutput():GetTool(), args.y[1], args.y[2])
out.ok = fine[1] and fine[2] and fine[3] and true or false
if not out.ok then return say("The keyframes read back differ from what was asked") end
out.fusion_tool = NAME
print("[resolve-pilot] Move keyed on " .. out.clip)
return out
