-- Write text, numbers and points to one tool of a title or Fusion clip. Every input is
-- checked before the first one is written, so a refusal leaves the title as it was.
local target, refused = fusion_target(args.track, args.index, args.comp_index, args.tool,
                                      {{"GroupOperator", "MacroOperator"}, {"TextPlus", "MultiText"}})
if not target then return refused end
local tool = target.tool
local result = {ok = false, item = target.item:GetName(), fusion_tool = tool.Name, reg_id = tool.ID}

-- Modifiers that hold a caption for the input they drive, and the input it sits in.
local carriers = {StyledTextFollower = "Text", PublishText = "Value"}
local is_group = tool.ID == "GroupOperator" or tool.ID == "MacroOperator"

local function read(obj, method, ...)
  local ok, value = pcall(function(...) return obj[method](obj, ...) end, ...)
  if ok then return value end
end

local function pins_of(t)
  local pins = {}
  for key, pin in pairs(t:GetInputList() or {}) do
    if key ~= "__flags" then
      local a = pin:GetAttrs()
      pins[a.INPS_ID] = {pin = pin, attrs = a}
    end
  end
  return pins
end

-- Text inputs also hold scripts, comments and file paths: only captions are written.
local function holds_caption(t, a)
  local id, label = a.INPS_ID, (a.INPS_Name or ""):lower()
  if id == "StyledText" or id:match("%.StyledText$") or carriers[t.ID] == id then return true end
  return is_group and a.INPID_InputControl == "TextEditControl" and id ~= "Comments"
    and not id:find("Script") and not label:find("script") and not label:find("expression")
    and not label:find("comment")
end

local pins, plan, problems = pins_of(tool), {}, {}
local function refuse(row, reason, more)
  more = more or {}
  more.input, more.reason = row.input, reason
  problems[#problems + 1] = more
end

for _, row in ipairs(args.rows) do
  local found = pins[row.input]
  local step = {input = row.input, kind = row.kind, value = row.value, tool = tool, id = row.input}
  if not found then
    local similar, want = {}, row.input:lower()
    for id, p in pairs(pins) do
      local kind = p.attrs.INPS_DataType
      if (kind == row.kind and (kind ~= "Text" or holds_caption(tool, p.attrs)))
          and (kind == "Text" or id:lower():find(want, 1, true)
               or (p.attrs.INPS_Name or ""):lower():find(want, 1, true)) then
        similar[#similar + 1] = id
      end
    end
    table.sort(similar)
    refuse(row, tool.Name .. " has no such input", {similar = similar})
  elseif found.attrs.INPS_DataType ~= row.kind then
    refuse(row, "it is a " .. tostring(found.attrs.INPS_DataType) .. " input, not " .. row.kind)
  elseif row.kind == "Text" and not holds_caption(tool, found.attrs) then
    refuse(row, "it is not a caption (scripts, comments and paths are left alone)")
  else
    step.label = found.attrs.INPS_Name
    local output = read(found.pin, "GetConnectedOutput")
    local driver = output and read(output, "GetTool")
    local connected = found.attrs.INPB_Connected
    if read(found.pin, "GetExpression") then
      refuse(row, "an expression drives it")
    elseif driver and row.kind == "Text" and carriers[driver.ID] then
      step.tool, step.id, step.through = driver, carriers[driver.ID], driver.Name
      local inner = pins_of(driver)[step.id]
      if inner and (read(inner.pin, "GetConnectedOutput") or read(inner.pin, "GetExpression")) then
        refuse(row, driver.Name .. " drives it and is itself driven")
      end
    elseif driver and curve_types[driver.ID] then
      refuse(row, "it is animated: keyframe_fusion changes its keys, or clear=true removes them")
    elseif output or (connected and connected ~= 0) then
      refuse(row, (driver and driver.Name or "another tool") .. " drives it")
    end
  end
  plan[#plan + 1] = step
end
if #problems > 0 then
  result.refused = problems
  result.error = "Nothing was written: " .. problems[1].input .. ": " .. problems[1].reason
  return result
end

local function plain(value)
  if type(value) ~= "table" then return value end
  if value.Value ~= nil then return value.Value end -- text with per-letter styling
  return {value[1], value[2]}
end
local function near(want, got)
  return type(got) == "number" and math.abs(got - want) <= 1e-6 * math.max(1, math.abs(want))
end
local function same(kind, want, got)
  if kind == "Point" then return type(got) == "table" and near(want[1], got[1]) and near(want[2], got[2]) end
  if kind == "Number" then return near(want, got) end
  return got == want
end

for _, step in ipairs(plan) do
  step.previous = plain(step.tool:GetInput(step.id))
  step.tool:SetInput(step.id, step.value)
end
result.inputs, result.mismatched = {}, {}
for _, step in ipairs(plan) do
  local got = plain(step.tool:GetInput(step.id))
  table.insert(result.inputs, {input = step.input, label = step.label, through = step.through,
                               value = got, previous = step.previous})
  if not same(step.kind, step.value, got) then
    table.insert(result.mismatched, {input = step.input, requested = step.value, actual = got})
  end
end
result.ok = #result.mismatched == 0
if not result.ok then result.error = "Resolve kept another value for " .. result.mismatched[1].input end
print("[resolve-pilot] " .. (result.ok and ("Set " .. #plan .. " input(s) of " .. tool.Name) or result.error))
return result
