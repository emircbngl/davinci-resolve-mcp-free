"""Unit tests for duplicate_title (raw Text+ via scratch compound clip, compound reuse, validation)."""
from __future__ import annotations

import pytest

from resolve_pilot import bridge, mcp_server
from resolve_pilot.lua_snippets import library as lua
from tests.conftest import needs_luajit


def test_duplicate_title_validation():
    with pytest.raises(ValueError, match="track must be >= 1"):
        lua.snippet_duplicate_title(0, 0, 1.0)
    with pytest.raises(ValueError, match="index must be >= 0"):
        lua.snippet_duplicate_title(1, -1, 1.0)
    with pytest.raises(ValueError, match="at_seconds"):
        lua.snippet_duplicate_title(1, 0, -2.0)
    with pytest.raises(ValueError, match="to_track must be 2 or higher"):
        lua.snippet_duplicate_title(2, 0, 1.0, to_track=1)


@needs_luajit
def test_duplicate_raw_textplus_title_builds_compound_and_appends(live_bridge):
    # Insert a raw Text+ title on V1 and customize its Fusion inputs
    bridge.exec_lua("""
      local tl = mock.project:GetCurrentTimeline()
      local it = tl:InsertFusionTitleIntoTimeline("Text+")
      local tool = it:GetFusionCompByIndex(1):FindTool("Template")
      tool:SetInput("StyledText", "Lower Third Text")
      tool:SetInput("Size", 0.06)
      tool:SetInput("Center", {0.5, 0.15})
    """)
    res = bridge.exec_lua(lua.snippet_duplicate_title(1, 0, 12.0)).result
    assert res["ok"] is True, res
    assert res["reused_compound"] is False
    assert res["track"] == 2
    assert res["start_seconds"] == pytest.approx(12.0)
    assert res["end_seconds"] == pytest.approx(17.0)
    assert "Lower Third Text" in res["media_pool_item"]


@needs_luajit
def test_duplicate_compound_title_reuses_media_pool_item(live_bridge):
    # First create a compound-clip title with add_title
    added = bridge.exec_lua(lua.snippet_add_title(
        "Intro Title", 1.0, 3.0, track=2)).result
    assert added["ok"] is True
    # Duplicate it from V2 index 0 onto at_seconds=10.0
    dup = bridge.exec_lua(lua.snippet_duplicate_title(2, 0, 10.0)).result
    assert dup["ok"] is True, dup
    assert dup["reused_compound"] is True
    assert dup["track"] == 2  # free at 10..13s on V2
    assert dup["start_seconds"] == pytest.approx(10.0)
    assert dup["end_seconds"] == pytest.approx(13.0)

    # Trying to duplicate onto an occupied slot on V2 (at 1.0s) is refused
    busy = bridge.exec_lua(lua.snippet_duplicate_title(2, 0, 1.0, to_track=2)).result
    assert busy["ok"] is False and "already has a clip" in busy["error"]


@needs_luajit
def test_duplicate_title_refuses_missing_or_media_clip(live_bridge):
    bad_idx = bridge.exec_lua(lua.snippet_duplicate_title(1, 99, 5.0)).result
    assert bad_idx["ok"] is False and "does not exist" in bad_idx["error"]


def test_mcp_duplicate_title_manual_channel():
    out = mcp_server.duplicate_title(2, 0, 10.0, to_track=3, channel="manual")
    assert out["channel"] == "manual"
    assert "resolve-pilot: duplicate_title" in out["lua_code"]
