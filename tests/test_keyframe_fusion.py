"""keyframe_fusion: keys on a Fusion tool's input in a title on the timeline, read back,
through the real snippet in the bridge against tests/lua/mock_resolve.lua."""
from __future__ import annotations

import pytest

from resolve_pilot import bridge, control, mcp_server
from resolve_pilot.lua_snippets import library as lua

K = mcp_server.FusionKey


@pytest.fixture
def title(live_bridge, monkeypatch):
    """A Text+ straight on V1 (as one added from the Effects library), and its clip index."""
    monkeypatch.setattr(control, "studio_status", lambda refresh=False: (False, "Free edition"))
    bridge.exec_lua('local tl = rp.timeline() tl:SetCurrentTimecode("01:00:00:00") '
                    'tl:InsertFusionTitleIntoTimeline("Text+")')
    clips = bridge.exec_lua(lua.snippet_get_state(include_clips=True)).result["current_timeline"]["clips"]
    return next(c["index"] for c in clips if c["name"] == "Text+")


def _spline(index: int, input_name: str, axis: str | None = None):
    pick = f'.{axis}:GetConnectedOutput():GetTool()' if axis else ""
    return bridge.exec_lua(
        f'local it = rp.timeline():GetItemListInTrack("video", 1)[{index + 1}] '
        f'local t = it:GetFusionCompByIndex(1).tool return t["{input_name}"]{pick}:GetKeyFrames()').result


def test_number_keys_land_eased_and_come_back(title):
    fps = bridge.exec_lua("return rp.fps()").result
    out = mcp_server.keyframe_fusion(index=title, input="Size", keys=[K(seconds=1, value=0.2), K(seconds=0, value=0.05)])
    assert out["ok"] and out["tool"] == "Template" and out["type"] == "Number" and out["mismatched"] == []
    assert [(k["seconds"], k["value"]) for k in out["keys"]] == [(0, 0.05), (1, 0.2)]   # sorted by time
    keys = _spline(title, "Size")
    span = fps
    assert keys["0"]["RH"] == [span / 3, 0] and keys[str(fps)]["LH"] == [-span / 3, 0]   # ease in-out
    out = mcp_server.keyframe_fusion(index=title, input="Size", easing="linear",
                                     keys=[K(seconds=0, value=0.05), K(seconds=1, value=0.2)])
    assert out["ok"] and len(out["keys"]) == 2 and out["mismatched"] == []   # keyed again: every key is there
    assert _spline(title, "Size")["0"]["RH"] == [span / 3, pytest.approx(0.05)]   # a third of the rise


def test_point_keys_go_through_an_xy_path(title):
    out = mcp_server.keyframe_fusion(index=title, input="Center",
                                     keys=[K(seconds=0, point=[0.2, 0.5]), K(seconds=2, point=[0.8, 0.5])])
    assert out["ok"] and out["type"] == "Point"
    assert [k["value"] for k in out["keys"]] == [[0.2, 0.5], [0.8, 0.5]]
    assert _spline(title, "Center", "X")["0"]["1"] == 0.2   # {value, RH = ..} comes back as {"1": ..}


def test_wrong_names_and_kinds_are_refused_with_what_there_is(title):
    out = mcp_server.keyframe_fusion(index=title, input="size", keys=[K(seconds=0, value=1)])
    assert out["ok"] is False and out["similar"] == ["Size"] and "Center" in out["inputs"]
    assert "StyledText" not in out["inputs"]   # text inputs take no keys
    out = mcp_server.keyframe_fusion(index=title, input="Size", fusion_tool="Transform1", keys=[K(seconds=0, value=1)])
    assert out["ok"] is False and out["tools"] == ["MediaOut1 (MediaOut)", "Template (TextPlus)"]
    out = mcp_server.keyframe_fusion(index=title, input="StyledText", keys=[K(seconds=0, value=1)])
    assert out["ok"] is False and "Text input" in out["error"]
    out = mcp_server.keyframe_fusion(index=title, input="Center", keys=[K(seconds=0, value=1)])
    assert out["ok"] is False and "[x, y]" in out["error"]
    out = mcp_server.keyframe_fusion(index=title, input="Size", keys=[K(seconds=60, value=1)])
    assert out["ok"] is False and "past the end" in out["error"]
    with pytest.raises(ValueError, match="exactly one"):
        mcp_server.keyframe_fusion(index=title, input="Size", keys=[K(seconds=0)])


def test_the_composition_can_be_chosen(title):
    """The same rule as inspect_fusion, so both tools look at the same composition."""
    pick = f'rp.timeline():GetItemListInTrack("video", 1)[{title + 1}]'
    bridge.exec_lua(f"""local it = {pick}
        local first, asked = it.comp, {{}}
        mock.asked = asked
        it.GetFusionCompCount = function() return 2 end
        it.GetFusionCompNameList = function() return {{"One", "Two"}} end
        it.GetFusionCompByIndex = function(_, i) asked[#asked + 1] = i; return first end""")
    keys = [K(seconds=0, value=.1)]
    out = mcp_server.keyframe_fusion(index=title, input="Size", keys=keys)
    assert out["ok"] is False and out["compositions"][1] == {"comp_index": 2, "name": "Two"}
    assert mcp_server.keyframe_fusion(index=title, input="Size", keys=keys, comp_index=3)["ok"] is False
    assert mcp_server.keyframe_fusion(index=title, input="Size", keys=keys, comp_index=2)["ok"]
    assert bridge.exec_lua("return mock.asked").result == [2]


def test_video_clips_are_refused_and_clear_removes_the_animation(title):
    clips = bridge.exec_lua(lua.snippet_get_state(include_clips=True)).result["current_timeline"]["clips"]
    video = next(c["index"] for c in clips if c["name"] != "Text+")
    out = mcp_server.keyframe_fusion(index=video, input="Size", keys=[K(seconds=0, value=1)])
    assert out["ok"] is False and "video clip" in out["error"] and "animate_clip" in out["error"]
    mcp_server.keyframe_fusion(index=title, input="Size", keys=[K(seconds=0, value=0.1), K(seconds=1, value=0.2)])
    out = mcp_server.keyframe_fusion(index=title, input="Size", clear=True)
    assert out["ok"] and out["cleared"]
    assert bridge.exec_lua(f'return rp.timeline():GetItemListInTrack("video", 1)[{title + 1}]'
                           ':GetFusionCompByIndex(1).tool.Size == nil').result is True
