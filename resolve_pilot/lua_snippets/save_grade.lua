-- One clip's grade, kept: as a still in the gallery, as a .drx file, or as a LUT.
local out = {ok = false, as = args.as, timeline = timeline:GetName(), track = args.track, index = args.index}
local targets, problem = target_clips(args.track, {args.index})
if not targets then return failed(out, problem) end
local it = targets[1].item
out.name = it:GetName()

if args.as == "lut" then
  local kind = resolve[args.lut_type]
  if type(it.ExportLUT) ~= "function" or kind == nil then
    return failed(out, "This Resolve cannot write a LUT from its API")
  end
  if not it:ExportLUT(kind, args.path) then return failed(out, "Resolve refused to write the LUT") end
  out.ok = true
  print("[resolve-pilot] LUT written: " .. args.path)
  return out
end

-- A still is of the clip under the playhead, taken on the Color page.
local page, playhead = resolve:GetCurrentPage(), timeline:GetCurrentTimecode()
local gallery = project:GetGallery()
if not gallery then return failed(out, "Resolve gives no gallery") end
local album_before = gallery:GetCurrentStillAlbum()

local function grab()
  if page ~= "color" and not resolve:OpenPage("color") then return "Resolve did not open the Color page" end
  local df = tostring(timeline:GetSetting("timelineDropFrameTimecode")) == "1"
  local mid = math.floor((it:GetStart() + it:GetEnd()) / 2)
  if not timeline:SetCurrentTimecode(frames_to_tc(mid, fps, df)) then return "The playhead did not move to the clip" end
  local shown = timeline:GetCurrentVideoItem()
  if not shown or shown:GetUniqueId() ~= it:GetUniqueId() then
    return "The middle of clip " .. args.index .. " is not what the Color page shows there"
      .. (shown and " (that is '" .. shown:GetName() .. "')" or "") .. ": it is covered, disabled or on a hidden track"
  end
  local album = album_before
  if args.album then
    album = nil
    for _, a in ipairs(gallery:GetGalleryStillAlbums() or {}) do
      if gallery:GetAlbumName(a) == args.album then album = a break end
    end
    if not album then
      album = gallery:CreateGalleryStillAlbum()
      if not album then return "Resolve did not make the album '" .. args.album .. "'" end
      gallery:SetAlbumName(album, args.album)
      out.album_created = true
    end
    gallery:SetCurrentStillAlbum(album)
  end
  if not album then return "The gallery has no current still album" end
  local count = #(album:GetStills() or {})
  local still = timeline:GrabStill()
  if not still then return "Resolve did not grab a still" end
  if args.as == "drx" then
    local written = album:ExportStills({still}, args.dir, "grade", "drx")
    album:DeleteStills({still})   -- it was only the way to the file
    if #(album:GetStills() or {}) > count then out.still_left = true end
    if not written then return "Resolve refused to write the .drx" end
    return nil
  end
  if #(album:GetStills() or {}) <= count then return "Resolve grabbed a still, but the album has no new one" end
  out.album = gallery:GetAlbumName(album)
  if args.label then
    album:SetLabel(still, args.label)
    out.label = album:GetLabel(still)
    if out.label ~= args.label then return "The still is in the gallery, but Resolve did not take its label" end
  end
end

local fine, trouble = pcall(grab)
if album_before and args.album then pcall(function() gallery:SetCurrentStillAlbum(album_before) end) end
if playhead then timeline:SetCurrentTimecode(playhead) end
if page and resolve:GetCurrentPage() ~= page then resolve:OpenPage(page) end
if not fine or trouble then return failed(out, tostring(trouble)) end
out.ok = true
print("[resolve-pilot] Grade of '" .. out.name .. "' saved (" .. args.as .. ")")
return out
