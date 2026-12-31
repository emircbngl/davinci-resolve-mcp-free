-- The render queue and the render presets.
local out = {ok = false}
local function say(message)
  out.error = message
  print("[resolve-pilot] " .. message)
  return out
end
local function presets()
  local names = {}
  for _, n in ipairs(project:GetRenderPresetList() or {}) do names[#names + 1] = n end
  return names
end
local function jobs()
  local rows = {}
  for _, j in ipairs(project:GetRenderJobList() or {}) do
    local st = project:GetRenderJobStatus(j.JobId) or {}
    rows[#rows + 1] = {job_id = j.JobId, name = j.RenderJobName, timeline = j.TimelineName, status = st.JobStatus,
      percent = st.CompletionPercentage}
  end
  return rows
end
if args.action == "presets" then
  out.ok, out.presets, out.recipes = true, presets(), args.recipes
  return out
end
if args.action == "save_preset" then
  for _, n in ipairs(presets()) do
    if n:lower() == args.name:lower() then return say("There is already a render preset named '" .. n .. "'") end
  end
  project:SaveAsNewRenderPreset(args.name)
  for _, n in ipairs(presets()) do if n == args.name then out.ok = true end end
  if not out.ok then return say("Resolve did not save the preset") end
  out.preset = args.name
  print("[resolve-pilot] Saved the render preset '" .. args.name .. "'")
  return out
end
if args.action == "stop" then
  if not project:IsRenderingInProgress() then
    out.ok, out.rendering = true, false
    return out
  end
  project:StopRendering()
  out.rendering = project:IsRenderingInProgress() and true or false
  out.ok, out.jobs = true, jobs()
  if out.rendering then out.note = "Resolve is still winding down: check render_status" end
  print("[resolve-pilot] Asked Resolve to stop rendering")
  return out
end

if project:IsRenderingInProgress() then return say("Resolve is rendering: wait or stop it first. Nothing was removed") end
local before, wanted = jobs(), {}
if args.action == "delete" then
  local known = {}
  for _, j in ipairs(before) do known[j.job_id] = true end
  for _, id in ipairs(args.job_ids) do
    if not known[id] then
      out.jobs = before
      return say("There is no job " .. id .. " in the queue. Nothing was removed")
    end
    wanted[id] = true
  end
else
  local over = {complete = true, completed = true, failed = true, cancelled = true, canceled = true, error = true}
  for _, j in ipairs(before) do
    if args.every or over[(j.status or ""):lower()] or tonumber(j.percent) == 100 then wanted[j.job_id] = true end
  end
end
for _, j in ipairs(before) do if wanted[j.job_id] then project:DeleteRenderJob(j.job_id) end end
out.jobs = jobs()
out.removed, out.ok = #before - #out.jobs, true
for _, j in ipairs(out.jobs) do if wanted[j.job_id] then out.ok = false end end
if not out.ok then return say("Resolve kept some of the jobs: see jobs") end
print("[resolve-pilot] Removed " .. out.removed .. " render job(s), " .. #out.jobs .. " left")
return out
