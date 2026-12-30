"""Regression cases for paginated track reads, without a live Resolve."""
from unittest.mock import Mock

import pytest

from resolve_pilot import bridge, mcp_server as server
from resolve_pilot.studio_api import actions
from tests.conftest import needs_luajit


@needs_luajit
def test_clip_pages_use_track_indices_and_keep_subtitles(live_bridge):
    bridge.exec_lua('for i=1,309 do mock.place("subtitle",1,"Cue-"..i,72*i,60) end')
    params = dict(channel="bridge", include_clips=True, track_type="subtitle")
    first = server.get_resolve_state(**params)["current_timeline"]
    assert (first["clip_count"], first["returned"], first["next_offset"]) == (309, 200, 200)
    second = server.get_resolve_state(**params, offset=first["next_offset"])["current_timeline"]
    assert [x["index"] for x in first["clips"] + second["clips"]] == list(range(309))
    assert not second["truncated"] and "next_offset" not in second
    assert server.get_resolve_state(**params, offset=309)["current_timeline"]["returned"] == 0
    bridge.exec_lua("mock.add_transition()")
    video = server.get_resolve_state(channel="bridge", include_clips=True, offset=1, limit=1)
    assert video["current_timeline"]["clips"][0]["index"] == 1
    assert video["current_timeline"]["transition_count"] == 1


@needs_luajit
def test_track_pages_cover_boundaries_and_empty_tracks(live_bridge):
    page = server.get_resolve_state(channel="bridge", include_clips=True, limit=1)["current_timeline"]
    assert page["truncated"] and page["next_offset"] == 1 and page["clips"][0]["index"] == 0
    end = server.get_resolve_state(channel="bridge", include_clips=True, offset=1, limit=1)
    assert not end["current_timeline"]["truncated"]
    empty = server.get_resolve_state(channel="bridge", include_clips=True, track_type="audio")
    assert empty["current_timeline"]["clip_count"] == 0
    assert not empty["current_timeline"]["truncated"] and not empty["current_timeline"]["clips"]
    assert "clips" not in server.get_resolve_state(channel="bridge")["current_timeline"]


def test_studio_subtitles_without_clip_properties_are_not_transitions(monkeypatch):
    project, tl = Mock(), Mock()
    project.GetCurrentTimeline.return_value = tl
    project.GetTimelineCount.return_value = 0
    project.GetSetting.return_value = tl.GetSetting.return_value = "24"
    tl.GetStartFrame.return_value, tl.GetEndFrame.return_value = 100, 200
    tl.GetMarkers.return_value = {}
    resolve = Mock()
    resolve.GetProjectManager.return_value.GetCurrentProject.return_value = project
    monkeypatch.setattr(actions, "get_resolve", lambda: resolve)
    item = Mock()
    item.GetMediaPoolItem.return_value = None
    item.GetProperty.return_value = {}
    item.GetStart.return_value, item.GetDuration.return_value = 110, 5
    tl.GetItemListInTrack.return_value = [item] * 309
    page = actions.resolve_state(True, "subtitle", offset=200)["current_timeline"]
    assert page["returned"] == 109 and page["clips"][0]["index"] == 200
    assert not page["truncated"] and page["transition_count"] == 0


@pytest.mark.parametrize("options", [{"offset": -1}, {"limit": 0}, {"limit": 1001}])
def test_invalid_page_bounds(options):
    model = server.mcp._tool_manager.get_tool("get_resolve_state").fn_metadata.arg_model
    with pytest.raises(ValueError):
        model.model_validate(options)
