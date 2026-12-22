"""Native overlays on a non-zero-start timeline, through the real Lua bridge."""
from __future__ import annotations

import pytest

from resolve_pilot import bridge, mcp_server
from resolve_pilot.lua_snippets import library as lua


def execute(code):
    reply = bridge.exec_lua(code)
    assert reply.ok, reply.error
    return reply.result


def insert(name="Text+", kind="title", start=0, duration=None, track=None):
    return mcp_server.insert_fusion_template(name, kind, start, duration, track, channel="bridge")


@pytest.mark.parametrize("change", [
    {"kind": "transition"}, {"template_name": "  "}, {"template_name": "foo\nbar"},
    {"track": 1}, {"track": 2.5}, {"start_seconds": -1}, {"duration_seconds": 0},
    {"start_seconds": float("nan")}, {"duration_seconds": float("inf")},
])
def test_bad_arguments(change):
    args = dict(template_name="Text+", kind="title", start_seconds=0)
    with pytest.raises(ValueError):
        lua.snippet_insert_fusion_template(**{**args, **change})


def test_manual_does_not_claim_placement():
    out = mcp_server.insert_fusion_template("Text+", "title", 0, channel="manual")
    assert out["ok"] is None and out["channel"] == "manual"
    assert "DecomposeInPlace" in out["lua_code"]


@pytest.mark.parametrize("live_bridge", [None, "21.1"], indirect=True)
def test_native_title_and_generator_leave_edit_alone(live_bridge):
    original = execute(lua.snippet_get_state(include_clips=True))["current_timeline"]
    execute('resolve:OpenPage("cut"); rp.timeline():SetCurrentTimecode("01:00:01:00")')
    name = '笔刷 "09" ]] ; error("must stay text")'
    title = insert(name, track=3)
    assert title["ok"] and title["native"] and title["name"] == name
    assert (title["track"], title["index"], title["duration_frames"]) == (3, 0, 120)
    gen = insert("Circles", "generator", 1.5, 2.25, 4)
    assert gen["ok"] and gen["native"] and gen["clip_id"] != title["clip_id"]
    assert (gen["track"], gen["start_frame"], gen["end_frame"]) == (4, 86436, 86490)
    assert execute('return rp.timeline().tracks.video[4][1].generator')
    assert execute('return {resolve:GetCurrentPage(), rp.timeline():GetCurrentTimecode(), '
                   'rp.project():GetTimelineCount(), #rp.timeline().tracks.audio[1]}') == [
                       "cut", "01:00:01:00", 1, 0]
    after = execute(lua.snippet_get_state(include_clips=True))["current_timeline"]
    assert after["clips"] == original["clips"] and after["end_frame"] == original["end_frame"]
    keys = mcp_server.keyframe_fusion(index=0, track=3, input="Size", channel="bridge",
                                     keys=[mcp_server.FusionKey(seconds=0, value=.08)])
    assert keys["ok"]


def test_track_selection_and_boundaries(live_bridge):
    assert insert(duration=2)["track"] == 2
    assert not insert(start=1, duration=2, track=2)["ok"]
    assert insert(start=2, duration=3, track=2)["index"] == 1
    assert insert()["track"] == 3
    execute('local t=rp.timeline(); t:AddTrack("video"); t:SetTrackLock("video",4,true); '
            't:AddTrack("video"); t:SetTrackEnable("video",5,false)')
    assert not insert(track=4)["ok"]
    assert not insert(track=5)["ok"]
    assert insert()["track"] == 6
    assert not insert(start=4, duration=2)["ok"]
    assert not insert(duration=.001)["ok"]
    assert execute("return rp.project():GetTimelineCount()") == 1


def test_missing_template_duration_and_track_failures(live_bridge):
    execute('resolve:OpenPage("color"); mock.missing_template="Missing"')
    assert not insert("Missing", "generator")["ok"]
    execute("mock.reject_template_length=true")
    assert not insert(duration=2)["ok"]
    execute("rp.timeline().AddTrack=function() return true end")
    assert not insert(track=3)["ok"]
    assert execute("return {rp.timeline():GetName(), rp.project():GetTimelineCount(), "
                   'resolve:GetCurrentPage(), rp.timeline():GetTrackCount("video")}') == [
                       "Main", 1, "color", 1]


def test_unsupported_host_never_appends(live_bridge):
    execute("local mt=getmetatable(rp.timeline().tracks.video[1][1]); mt.DecomposeInPlace=nil")
    result = insert()
    assert result["ok"] is False and "DecomposeInPlace" in result["error"]
    assert execute('return {rp.project():GetTimelineCount(),rp.timeline():GetTrackCount("video")}') == [1, 1]


@pytest.mark.parametrize("failure", ["fail_decompose", "ignore_decompose"])
def test_failed_decomposition_is_taken_back(live_bridge, failure):
    execute("mock." + failure + "=true; rp.timeline():AddTrack('video')")
    out = insert(track=4)
    assert not out["ok"] and out["start_frame"] == 86400
    assert "check_before_retry" not in out and "scratch_timeline" not in out
    # V2 was there before and stays; V3 and V4 were ours.
    assert execute("return {rp.timeline():GetName(), rp.timeline():GetTrackCount('video'), "
                   "rp.project():GetTimelineCount(), #rp.timeline().tracks.video[1]}") == ["Main", 2, 1, 2]


@pytest.mark.parametrize("failure", ["fail_decompose", "ignore_decompose"])
def test_an_insert_that_cannot_be_taken_back_keeps_its_source(live_bridge, failure):
    execute("mock." + failure + "=true; getmetatable(rp.timeline()).DeleteClips=function() return false end")
    out = insert(track=2)
    assert not out["ok"] and out["check_before_retry"] and "Inspect V2 at frame 86400" in out["error"]
    assert out["scratch_timeline"] == execute("return rp.project().timelines[2]:GetName()")
    assert not insert(track=2)["ok"]
    assert execute("return {rp.timeline():GetName(),#rp.timeline().tracks.video[2]}") == ["Main", 1]


def test_an_unidentified_scratch_is_named_and_never_deleted(live_bridge):
    """A pool that hands back the edit itself must not get the edit deleted."""
    execute("getmetatable(rp.project():GetMediaPool()).CreateEmptyTimeline=function() return rp.timeline() end")
    out = insert()
    assert not out["ok"] and "identify" in out["error"] and out["scratch_timeline"]
    assert execute("return {rp.project():GetTimelineCount(), rp.timeline():GetEndFrame()}") == [1, 86520]


def test_tracks_added_before_a_failure_are_removed(live_bridge):
    execute("""
        local mt, added = getmetatable(rp.timeline()), 0
        local add = mt.AddTrack
        mt.AddTrack = function(self, kind) added = added + 1; return added < 3 and add(self, kind) end
    """)
    out = insert(track=4)
    assert not out["ok"] and "add video track" in out["error"]
    assert execute("return {rp.timeline():GetTrackCount('video'), rp.project():GetTimelineCount()}") == [1, 1]


def test_wrong_template_name_offers_close_ones(live_bridge, monkeypatch):
    rows = [{"name": n, "kind": "title"} for n in ("Lift Lower Third", "Digital Glitch Lower Third", "Glass")]
    monkeypatch.setattr(mcp_server.fusion_templates, "templates", lambda kind=None: rows)
    execute('mock.missing_template="Glitch Lower Third"')
    out = insert("Glitch Lower Third")
    assert not out["ok"] and out["similar"][0] == "Digital Glitch Lower Third"


def test_a_placed_template_says_where_its_text_is(live_bridge, monkeypatch):
    text = [{"input": "Input1", "of": "LargeText", "default": "SAMPLE"}]
    monkeypatch.setattr(mcp_server.fusion_templates, "templates", lambda kind=None: [
        {"name": "Glass", "kind": "title", "fusion_tool": "GlassGroup", "text_inputs": text}])
    out = insert("Glass")
    assert out["ok"] and out["fusion_tool"] == "GlassGroup" and out["text_inputs"] == text


def test_never_inserts_on_main_when_the_scratch_switch_fails(live_bridge):
    execute("rp.project().SetCurrentTimeline = function() return true end")
    result = insert()
    assert not result["ok"] and "switch" in result["error"]
    assert execute("return {rp.project():GetTimelineCount(), rp.timeline():GetEndFrame(), "
                   "#rp.timeline().tracks.video[1]}") == [1, 86520, 2]


def test_wrong_append_is_never_decomposed(live_bridge):
    execute("""
        local pool=rp.project():GetMediaPool()
        local append=pool.AppendToTimeline
        pool.AppendToTimeline=function(self,rows)
          rows[1].recordFrame=rows[1].recordFrame+1
          return append(self,rows)
        end
    """)
    execute("getmetatable(rp.timeline().tracks.video[1][1]).DecomposeInPlace=function() mock.decomposed=true end")
    result = insert(duration=2)
    assert not result["ok"] and execute("return mock.decomposed == nil")
    assert execute("return {rp.timeline():GetTrackCount('video'), rp.project():GetTimelineCount()}") == [1, 1]


def test_rounds_once_at_the_timeline_rate(live_bridge):
    execute('rp.timeline().settings.timelineFrameRate="29.97"')
    result = insert(start=.5, duration=1.2)
    assert result["ok"], result
    assert result["native"] and result["duration_frames"] == 36
    assert (result["start_frame"], result["end_frame"]) == (86415, 86451)


def test_lua_error_restores_previous_page_and_timeline(live_bridge):
    execute("""
        resolve:OpenPage("deliver")
        local mt=getmetatable(rp.timeline())
        mt.InsertFusionGeneratorIntoTimeline=function() error("no generator") end
    """)
    result = insert("Missing", "generator")
    assert not result["ok"] and "no generator" in result["error"]
    assert execute("return {rp.timeline():GetName(), resolve:GetCurrentPage(), "
                   "rp.project():GetTimelineCount()}") == ["Main", "deliver", 1]
