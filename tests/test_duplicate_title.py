"""duplicate_title: the real snippet in the bridge, against the mock."""
from __future__ import annotations

import pytest

from resolve_pilot import bridge, mcp_server
from resolve_pilot.lua_snippets import library as lua

pytestmark = pytest.mark.usefixtures("live_bridge")


def execute(code):
    reply = bridge.exec_lua(code)
    assert reply.ok, reply.error
    return reply.result


def words(track, index):
    return execute(f"return rp.timeline().tracks.video[{track}][{index + 1}].comp.tool.inputs.StyledText")


def native(start=0, seconds=1, **more):
    out = mcp_server.add_title("Ayşe", start_seconds=start, duration_seconds=seconds, size=.1, position=[.3, .2],
                               editable=True, channel="bridge", **more)
    assert out["ok"], out
    return out


def copy(**args):
    return mcp_server.duplicate_title(channel="bridge", **args)


def edit():
    """What must not change: V1, the timelines, the page and the playhead."""
    return execute("""local v = {} for i, it in ipairs(rp.timeline().tracks.video[1]) do
        v[i] = it:GetName() .. " " .. it:GetStart() .. "-" .. it:GetEnd() end
        return {v, rp.project():GetTimelineCount(), rp.timeline():GetName(), resolve:GetCurrentPage(),
                rp.timeline():GetCurrentTimecode()}""")


@pytest.mark.parametrize("args", [(0, 0, 1), (1, -1, 1), (1, 0, -1), (1, 0, float("nan")), (2, 0, 1, 1)])
def test_bad_arguments(args):
    with pytest.raises(ValueError):
        lua.snippet_duplicate_title(*args)


def test_a_native_title_is_copied_whole_and_changed_by_itself():
    native(start=1, animation="fade")
    execute('rp.timeline().tracks.video[2][1]:SetProperty("Pan", 40) resolve:OpenPage("cut") '
            'rp.timeline():SetCurrentTimecode("01:00:01:00")')
    before = edit()
    out = copy(index=0, start_seconds=3)
    assert out["ok"] and out["native"] and "shared" not in out
    assert (out["track"], out["index"], out["start_seconds"], out["end_seconds"]) == (2, 1, 3, 4)
    assert edit() == before
    assert execute('local a, b = unpack(rp.timeline().tracks.video[2]) '
                   'return {b:GetProperty("Pan"), b.comp.tool.inputs.Size, b.comp.tool.inputs.Center, '
                   'b.comp.tool.Opacity1 ~= nil, a.comp ~= b.comp}') == [40, .1, [.3, .2], True, True]
    changed = mcp_server.set_fusion_inputs(index=1, track=2, channel="bridge",
                                           inputs=[mcp_server.FusionInput(input="StyledText", text="Mehmet")])
    assert changed["ok"] and (words(2, 0), words(2, 1)) == ("Ayşe", "Mehmet")


def test_a_title_above_other_tracks_with_sound_below(live_bridge):
    execute('mock.place("video", 2, "broll", 0, 96) mock.place("audio", 1, "music", 0, 120)')
    native(start=1, track=4)
    out = copy(index=0, track=4, start_seconds=2.5)
    assert out["ok"] and out["track"] == 3 and words(3, 0) == "Ayşe"
    assert execute("return {#rp.timeline().tracks.video[2], #rp.timeline().tracks.audio[1]}") == [1, 1]


def test_a_disabled_title_gives_a_visible_copy():
    native()
    execute("rp.timeline().tracks.video[2][1]:SetClipEnabled(false)")
    assert copy(index=0, start_seconds=2)["ok"]
    assert execute("local a, b = unpack(rp.timeline().tracks.video[2]) return {a.enabled, b.enabled}") == [False, True]


@pytest.mark.parametrize("failure", ["mock.fail_decompose = true",
                                     "getmetatable(rp.timeline()).DuplicateTimeline = function() return nil end",
                                     "getmetatable(rp.timeline()).DeleteTrack = function() return false end"])
def test_a_copy_that_fails_leaves_nothing_behind(failure):
    native(start=1)
    execute(failure)
    before = edit()
    out = copy(index=0, start_seconds=3)
    assert not out["ok"] and out["error"] and "check_before_retry" not in out and edit() == before
    assert execute("return #rp.timeline().tracks.video[2]") == 1


def test_a_compound_title_is_laid_down_again():
    assert mcp_server.add_title("Giriş", start_seconds=0, duration_seconds=1.5, channel="bridge")["ok"]
    execute('local t = rp.timeline().tracks.video[2][1] t:SetProperty("ZoomGang", false) '
            't:SetProperty("ZoomX", 1.5) t:SetProperty("Opacity", 70) resolve:OpenPage("color")')
    before = edit()
    out = copy(index=0, start_seconds=8)      # past the end of the edit is fine here
    assert out["ok"] and out["shared"] and not out["native"] and "not_copied" not in out
    assert (out["track"], out["index"], out["start_seconds"], out["end_seconds"]) == (2, 1, 8, 9.5)
    assert edit() == before
    assert execute('local a, b = unpack(rp.timeline().tracks.video[2]) return {a.mpi == b.mpi, '
                   'b:GetProperty("ZoomX"), b:GetProperty("ZoomY"), b:GetProperty("Opacity")}') == [
                       True, pytest.approx(1.5), 1, 70]


def test_a_trimmed_compound_title_keeps_its_trim():
    mcp_server.add_title("Giriş", start_seconds=0, duration_seconds=3, channel="bridge")
    execute("local t = rp.timeline().tracks.video[2][1] t.left, t.dur = 12, 30")
    assert copy(index=0, start_seconds=4)["ok"]
    assert execute("local t = rp.timeline().tracks.video[2][2] return {t.left, t.dur}") == [12, 30]


def test_settings_resolve_keeps_for_itself_are_named():
    mcp_server.add_title("Giriş", start_seconds=0, duration_seconds=1, channel="bridge")
    execute("""local t = rp.timeline().tracks.video[2][1] t:SetProperty("Pan", 9)
        local mt = getmetatable(t) local set = mt.SetProperty
        mt.SetProperty = function(it, k, v) if k == "Pan" then return false end return set(it, k, v) end""")
    out = copy(index=0, start_seconds=2)
    assert out["ok"] and out["not_copied"] == ["Pan"]


def test_occupied_missing_and_other_clips_are_refused():
    mcp_server.add_title("Giriş", start_seconds=0, duration_seconds=2, channel="bridge")
    native(start=2)
    before = execute("return #rp.timeline().tracks.video[2]")
    for index in (0, 1):
        assert not copy(index=index, start_seconds=2.5, to_track=2)["ok"]
    assert "no clip 7" in copy(index=7, start_seconds=0)["error"]
    execute('mock.place("video", 3, "drone", 0, 24)')
    assert "append_clips" in copy(index=0, track=3, start_seconds=3)["error"]
    assert execute("return #rp.timeline().tracks.video[2]") == before
