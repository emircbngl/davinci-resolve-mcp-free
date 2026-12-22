-- Inspect the current video item without selecting a node, changing pages or
-- opening a compound. Resolve objects must never reach the JSON encoder.
local result = {ok = false, timeline = timeline:GetName(), track = args.track, index = args.index}
local function fail(message)
  result.error = message
  print("[resolve-pilot] " .. message)
  return result
end

-- Some host versions do not expose all of these getters. A failed getter
-- differs from a successful GetExpression() returning nil.
local function read(obj, method, ...)
  local ok, value = pcall(function(...) return obj[method](obj, ...) end, ...)
  if ok then return value, true end
  return nil, false
end

local items = clip_items(timeline, "video", args.track)
local item = items[args.index + 1]
if not item then return fail("No clip " .. args.index .. " on V" .. args.track) end
result.item = item:GetName()
result.clip_id = read(item, "GetUniqueId")
result.start_frame, result.duration_frames = item:GetStart(), item:GetDuration()
local count, before = read(item, "GetFusionCompCount"), 0
if count == 0 then
  local ok, inner, more = pcall(compound_piece, item)
  if ok and inner then
    item, before, result.compound = inner, more, true
    count = read(item, "GetFusionCompCount")
  end
end
result.comp_count = count
if not count then return fail("Resolve could not list this clip's Fusion compositions") end
if count == 0 then
  return fail("No accessible Fusion composition. A compound title opens up from Resolve 21.2.2 on, if it is one piece.")
end
if (count > 1 and not args.comp_index) or (args.comp_index or 1) > count then
  local names = read(item, "GetFusionCompNameList") or {}
  result.compositions = {}
  for i = 1, count do
    result.compositions[i] = {comp_index = i, name = names[i]}
    print("[resolve-pilot] " .. i .. " " .. (names[i] or ""))
  end
  return fail("Choose comp_index from 1 to " .. count)
end
result.comp_index = args.comp_index or 1
local comp = read(item, "GetFusionCompByIndex", result.comp_index)
if not comp then return fail("Cannot access the requested Fusion composition") end
local attrs = read(comp, "GetAttrs") or {}
result.render_start, result.render_end = attrs.COMPN_RenderStart, attrs.COMPN_RenderEnd

local function describe(tool)
  local a = read(tool, "GetAttrs") or {}
  local parent = tool.ParentTool
  return {name = a.TOOLS_Name or tool.Name, reg_id = a.TOOLS_RegID or tool.ID,
          inside = parent and parent.Name or nil}
end

local priority = {GroupOperator = 1, MacroOperator = 1, TextPlus = 2}
-- Every keyed input has a curve that Fusion lists as a node of its own. They only bury the
-- nodes that matter, and the input itself reports its keys. Exact names still reach them.
local curves = {BezierSpline = true, XYPath = true, PolyPath = true}
local tools = read(comp, "GetToolList", false)
if type(tools) ~= "table" then return fail("Cannot read the Fusion node list") end
local nodes, selected = {}, nil
for key, tool in pairs(tools) do
  if key ~= "__flags" then
    local row = describe(tool)
    if not row.name then return fail("Fusion returned an unnamed node") end
    if not curves[row.reg_id] then nodes[#nodes + 1] = row end
    if row.name == args.fusion_tool then
      if selected then return fail("Ambiguous fusion_tool name") end
      selected, result.fusion_tool, result.reg_id = tool, row.name, row.reg_id
    end
  end
end

-- In a manually pasted snippet the printed lines are the only result the
-- operator sees. Keep the bridge response structured and free of duplicate text.
local function show(row)
  local label = row.label and (" / " .. row.label) or ""
  local line = (row.name or row.id) .. label .. " (" .. (row.reg_id or row.type or "?")
  if row.driver then line = line .. ", " .. row.driver end
  if row.source then line = line .. " <- " .. (row.source.name or "?") end
  if row.first_key then line = line .. ", keys " .. row.first_key .. ".." .. row.last_key end
  line = line .. ")"
  local v = row.value
  if type(v) == "table" then v = "[" .. v[1] .. ", " .. v[2] .. "]" end
  if v ~= nil then line = line .. " = " .. tostring(v) end
  print("[resolve-pilot] " .. line)
end

local function page(rows, field, make)
  result.total, result[field] = #rows, {}
  local last = math.min(#rows, args.offset + args.limit)
  for i = args.offset + 1, last do
    local row = make(rows[i])
    table.insert(result[field], row)
    if not rp then show(row) end
  end
  if last < #rows then
    result.next_offset = last
    if not rp then print("[resolve-pilot] next_offset = " .. last) end
  end
  result.ok = true
  return result
end

if not args.fusion_tool then
  table.sort(nodes, function(a, b)
    local x, y = priority[a.reg_id] or 3, priority[b.reg_id] or 3
    if x ~= y then return x < y end
    -- A template's own group before the groups inside it.
    if (a.inside == nil) ~= (b.inside == nil) then return a.inside == nil end
    return a.name < b.name
  end)
  return page(nodes, "tools", function(row) return row end)
end
if not selected then return fail("Unknown fusion_tool. Omit it to list node names.") end

-- Do not read arbitrary Text controls (scripts, comments, file paths, etc.).
-- Localized labels are hints. The exact input ID identifies each control.
local text_labels = {text = true, ["styled text"] = true, title = true, subtitle = true,
                     caption = true, ["文本"] = true, ["样式文本"] = true, ["标题"] = true}
local function caption(a)
  if a.INPS_DataType ~= "Text" then return false end
  if result.reg_id == "TextPlus" then return a.INPS_ID == "StyledText" end
  return priority[result.reg_id] == 1 and a.INPID_InputControl == "TextEditControl"
      and (a.INPS_ID:match("^Input%d+$") or a.INPS_ID == "StyledText" or a.INPS_ID == "Text")
      and text_labels[string.lower(a.INPS_Name or "")]
end

local pins = read(selected, "GetInputList")
if type(pins) ~= "table" then return fail("Cannot read the node's inputs") end
local inputs, seen = {}, {}
for key, pin in pairs(pins) do
  if key ~= "__flags" then
    local a = read(pin, "GetAttrs")
    if not a or not a.INPS_ID then return fail("Fusion returned an unidentified input") end
    if not args.input or args.input == a.INPS_ID then
      if seen[a.INPS_ID] then return fail("Ambiguous input ID: " .. a.INPS_ID) end
      seen[a.INPS_ID] = true
      inputs[#inputs + 1] = {pin = pin, attrs = a, caption = caption(a) or false}
    end
  end
end
if args.input and #inputs == 0 then return fail("Unknown input ID. Omit input to list controls.") end
table.sort(inputs, function(a, b)
  if a.caption ~= b.caption then return a.caption end
  return a.attrs.INPS_ID < b.attrs.INPS_ID
end)

local function finite(n)
  return type(n) == "number" and n == n and math.abs(n) < math.huge
end

-- Key frames count in the composition; keyframe_fusion takes seconds from the clip's start.
local left = comp_offset(item, comp) + before
local function seconds(frame)
  return finite(frame) and (frame - left) / fps or nil
end

local function inspect(entry)
  local pin, a = entry.pin, entry.attrs
  local row = {id = a.INPS_ID, label = a.INPS_Name, type = a.INPS_DataType,
               control = a.INPID_InputControl}
  local output, checked_output = read(pin, "GetConnectedOutput")
  local expr, checked_expression = read(pin, "GetExpression")
  local keys = read(pin, "GetKeyFrames")
  if type(keys) == "table" then
    row.key_count = 0
    -- Input:GetKeyFrames() lists frame numbers as values. The numeric keys
    -- are just list indices (unlike BezierSpline:GetKeyFrames()).
    for k, frame in pairs(keys) do
      if k ~= "__flags" then
        if not finite(frame) then
          row.key_count, row.first_key, row.last_key = nil, nil, nil
          break
        end
        row.key_count = row.key_count + 1
        row.first_key = math.min(row.first_key or frame, frame)
        row.last_key = math.max(row.last_key or frame, frame)
      end
    end
    row.first_key_seconds, row.last_key_seconds = seconds(row.first_key), seconds(row.last_key)
  end
  if output then
    local tool = read(output, "GetTool")
    if tool then
      row.source = describe(tool)
      row.source.output = (read(output, "GetAttrs") or {}).OUTS_ID
    end
  end
  if expr ~= nil then row.driver = "expression"
  elseif output or (a.INPB_Connected and a.INPB_Connected ~= 0) then row.driver = "connected"
  elseif row.key_count and row.key_count > 0 then row.driver = "keyed"
  elseif checked_expression and checked_output and row.key_count == 0 then row.driver = "static"
  else row.driver = "unknown" end
  if args.include_values and row.driver == "static" and row.control ~= "ButtonControl"
      and (row.type == "Number" or row.type == "Point" or entry.caption) then
    local v = read(selected, "GetInput", row.id)
    if row.type == "Number" and finite(v) then row.value = v
    elseif row.type == "Point" and type(v) == "table" and finite(v[1]) and finite(v[2])
        and (v[3] == nil or v[3] == 0) then
      row.value = {v[1], v[2]}
    elseif entry.caption and type(v) == "string" then
      if #v <= 512 then row.value = v else row.value_omitted = true end
    end
  end
  return row
end

return page(inputs, "inputs", inspect)
