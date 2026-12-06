"""Unit tests for move_clips and ripple_shift (validation, dry-run, re-lay, checkpoint, title guard)."""
from __future__ import annotations

import pytest

from resolve_pilot import bridge, mcp_server
from resolve_pilot.lua_snippets import library as lua
from tests.conftest import needs_luajit


def test_move_and_ripple_validation():
    with pytest.raises(ValueError, match="exactly one"):
        lua.snippet_move_clips([0])
    with pytest.raises(ValueError, match="exactly one"):
        lua.snippet_move_clips([0], by_seconds=1.0, to_seconds=2.0)
    with pytest.raises(ValueError, match="distinct"):
        lua.snippet_move_clips([0, 0], by_seconds=1.0)
    with pytest.raises(ValueError, match="non-zero"):
        lua.snippet_ripple_shift(0.0, 0.0)
    with pytest.raises(ValueError, match="Invalid track spec"):
        lua.normalize_track_specs(["subtitle:1"])
    assert lua.normalize_track_specs(["V1", "audio:2", "v1"]) == [("video", 1), ("audio", 2)]


@needs_luajit
def test_move_clips_dry_run_then_confirm_preserves_properties_and_checkpoints(live_bridge, tmp_path):
    a = tmp_path / "a.mov"
    b = tmp_path / "b.mov"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    # Attach real Mpi objects to the mock timeline items and set properties on clip 1
    bridge.exec_lua(f"""
      local mp = mock.project:GetMediaPool()
      local mpis = mp:ImportMedia({{{lua.to_lua(str(a))}, {lua.to_lua(str(b))}}})
      local tl = mock.project:GetCurrentTimeline()
      tl.tracks.video[1][1].mpi = mpis[1]
      local it = tl.tracks.video[1][2]
      it.mpi = mpis[2]
      it:SetProperty("ZoomX", 1.5)
      it:SetProperty("Pan", 120.0)
      it:SetProperty("Opacity", 75.0)
      it:SetProperty("CropLeft", 10.0)
      it:SetClipColor("Teal")
      it:SetClipEnabled(false)
    """)
    # Dry run by default
    dry = bridge.exec_lua(lua.snippet_move_clips([1], by_seconds=5.0)).result
    assert dry["ok"] is True and dry["dry_run"] is True and dry["clip_count"] == 1
    assert set(dry["will_be_lost"]) == {"grades", "OFX", "transitions", "volume", "keyframes"}
    c0 = dry["clips"][0]
    assert c0["carry_over"]["zoom"]["x"] == pytest.approx(1.5)
    assert c0["carry_over"]["pan"]["pan"] == pytest.approx(120.0)
    assert c0["carry_over"]["opacity"] == pytest.approx(75.0)
    assert c0["carry_over"]["crop"]["left"] == pytest.approx(10.0)
    assert c0["carry_over"]["clip_color"] == "Teal"
    assert c0["carry_over"]["enabled"] is False
    # Timeline unchanged after dry run
    pos = bridge.exec_lua("return mock.project:GetCurrentTimeline().tracks.video[1][2]:GetStart()").result
    assert pos == 86448

    # Confirm=True: creates checkpoint, deletes, re-appends, restores properties
    res = bridge.exec_lua(lua.snippet_move_clips([1], by_seconds=5.0, confirm=True)).result
    assert res["ok"] is True, res
    assert res["dry_run"] is False and res["moved"] == 1
    assert "checkpoint" in res["checkpoint"]
    after = bridge.exec_lua("""
      local tl = mock.project:GetCurrentTimeline()
      local it = tl.tracks.video[1][2]
      return {
        start = it:GetStart(),
        zoom = it:GetProperty("ZoomX"),
        pan = it:GetProperty("Pan"),
        opacity = it:GetProperty("Opacity"),
        crop_left = it:GetProperty("CropLeft"),
        color = it:GetClipColor(),
        enabled = it:GetClipEnabled(),
        tl_name = tl:GetName(),
      }
    """).result
    assert after["start"] == 86448 + 120  # +5s at 24fps
    assert after["zoom"] == pytest.approx(1.5)
    assert after["pan"] == pytest.approx(120.0)
    assert after["opacity"] == pytest.approx(75.0)
    assert after["crop_left"] == pytest.approx(10.0)
    assert after["color"] == "Teal"
    assert after["enabled"] is False
    assert "checkpoint" not in after["tl_name"]


@needs_luajit
def test_move_clips_refuses_overlap_and_titles(live_bridge):
    # Overlap check: moving clip 0 (+1s) overlaps clip 1
    ov = bridge.exec_lua(lua.snippet_move_clips([0], by_seconds=1.0)).result
    assert ov["ok"] is False and "overlap" in ov["error"]

    # Insert a Fusion title on V1 (mock creates a title item with no MediaPoolItem)
    bridge.exec_lua("mock.project:GetCurrentTimeline():InsertFusionTitleIntoTimeline('Text+')")
    refused = bridge.exec_lua(lua.snippet_move_clips([0], by_seconds=10.0)).result
    assert refused["ok"] is False and "title/generator" in refused["error"]


@needs_luajit
def test_ripple_shift_multi_track_and_title_guard(live_bridge, tmp_path):
    a = tmp_path / "a.mov"
    b = tmp_path / "b.mov"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    # Add a title on V2 at 12s (after from_seconds=5s) and attach Mpi to V1 clips
    bridge.exec_lua(f"""
      local mp = mock.project:GetMediaPool()
      local mpis = mp:ImportMedia({{{lua.to_lua(str(a))}, {lua.to_lua(str(b))}}})
      local tl = mock.project:GetCurrentTimeline()
      tl.tracks.video[1][1].mpi = mpis[1]
      tl.tracks.video[1][2].mpi = mpis[2]
      tl:AddTrack("video")
      local title = tl:InsertFusionTitleIntoTimeline("Text+")
      -- Move title to V2 manually in mock and restore V1 positions
      table.remove(tl.tracks.video[1], 1)
      tl.tracks.video[1][1].start = 86400
      tl.tracks.video[1][2].start = 86448
      title.track_index = 2
      title.start = 86400 + 288
      table.insert(tl.tracks.video[2], title)
    """)
    # Refused by default when all tracks targeted and V2 has a title >= 1.5s
    refused = bridge.exec_lua(lua.snippet_ripple_shift(1.5, 2.0)).result
    assert refused["ok"] is False and "title/generator" in refused["error"]

    # Allowed with skip_titles_and_generators=True
    res = bridge.exec_lua(lua.snippet_ripple_shift(
        1.5, 2.0, skip_titles_and_generators=True, confirm=True)).result
    assert res["ok"] is True, res
    assert res["moved"] >= 1
    assert len(res["skipped_non_media"]) == 1
    assert any("Skipped 1 title/generator" in w for w in res["warnings"])
    # Clip 1 on V1 (was at 10s = 86640) shifted by +2s (+48 frames)
    starts = bridge.exec_lua("""
      local out = {}
      for _, it in ipairs(mock.project:GetCurrentTimeline().tracks.video[1]) do
        out[#out + 1] = it:GetStart()
      end
      return out
    """).result
    assert starts == [86400, 86448 + 48]


def test_mcp_move_clips_manual_channel():
    out = mcp_server.move_clips([0], by_seconds=2.0, channel="manual")
    assert out["channel"] == "manual" and "snippet" not in out
    assert "resolve-pilot: move_clips" in out["lua_code"]
    out2 = mcp_server.ripple_shift(5.0, 2.0, channel="manual")
    assert out2["channel"] == "manual"
    assert "resolve-pilot: ripple_shift" in out2["lua_code"]
