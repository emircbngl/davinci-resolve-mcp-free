-- The colour nodes of clips: what there is, and switching nodes on and off. The API has a
-- setter for a node's switch but no getter, so the result cannot say what the switch was.
local out = {ok = false, action = args.action, timeline = timeline:GetName(), track = args.track}
local targets, problem = target_clips(args.track, args.indices)
if not targets then return failed(out, problem) end

for _, t in ipairs(targets) do
  t.graph = type(t.item.GetNodeGraph) == "function" and t.item:GetNodeGraph() or nil
  if not t.graph then
    return failed(out, "Resolve gives no node graph for clip " .. t.index .. " ('" .. t.item:GetName()
      .. "'). Nothing was changed")
  end
  t.count, t.nodes = t.graph:GetNumNodes() or 0, {}
end

if args.action == "list" then
  out.clips = {}
  for i, t in ipairs(targets) do
    local row = {index = t.index, name = t.item:GetName(), nodes = {}}
    for n = 1, t.count do
      local label, lut, tools = t.graph:GetNodeLabel(n), t.graph:GetLUT(n), {}
      for k, tool in ipairs(t.graph:GetToolsInNode(n) or {}) do tools[k] = tool end
      row.nodes[n] = {node = n, label = label ~= "" and label or nil, lut = lut ~= "" and lut or nil,
                      tools = #tools > 0 and tools or nil}
    end
    out.clips[i] = row
    print("[resolve-pilot] clip " .. t.index .. ": " .. t.count .. " node(s)")
  end
  out.ok = true
  return out
end

-- Which nodes on which clip, before anything is switched.
for _, t in ipairs(targets) do
  if args.label then
    for n = 1, t.count do
      if (t.graph:GetNodeLabel(n) or ""):lower() == args.label:lower() then t.nodes[#t.nodes + 1] = n end
    end
    if #t.nodes == 0 then
      return failed(out, "Clip " .. t.index .. " has no node labelled '" .. args.label .. "'. Nothing was changed")
    end
  else
    for i, n in ipairs(args.nodes) do
      if n > t.count then
        return failed(out, "Clip " .. t.index .. " has " .. t.count .. " node(s), no node " .. n
          .. ". Nothing was changed")
      end
      t.nodes[i] = n
    end
  end
end
if type(targets[1].graph.SetNodeEnabled) ~= "function" then
  return failed(out, "This Resolve cannot switch nodes from its API")
end

out.clips = {}
local bad = 0
for i, t in ipairs(targets) do
  local row = {index = t.index, name = t.item:GetName(), nodes = t.nodes}
  for _, n in ipairs(t.nodes) do
    if not t.graph:SetNodeEnabled(n, args.action == "enable") then
      row.refused = row.refused or {}
      table.insert(row.refused, n)
    end
  end
  if row.refused then bad = bad + 1 end
  out.clips[i] = row
end
if bad > 0 then
  return failed(out, "Resolve refused nodes on " .. bad .. " of " .. #targets .. " clips: see refused in clips")
end
out.ok = true
print("[resolve-pilot] " .. args.action .. "d nodes on " .. #targets .. " clip(s)")
return out
