"""In / out marks, takes, links, compound clips, render versions and the render queue: the real
snippets in the bridge. The mock follows Blackmagic's scripting README for these calls; what
Resolve itself does with them is not measured (see verified.NOT_YET)."""
from __future__ import annotations

import pytest

from resolve_pilot import mcp_server as server
from resolve_pilot.lua_snippets import library as lua
from tests.test_edit_tools import BOTH, cut, execute, layout, no_studio  # noqa: F401 (fixtures)

pytestmark = pytest.mark.usefixtures("cut")


# --- marks --------------------------------------------------------------------------

@pytest.mark.parametrize("from_zero", [False, True])
def test_marks_are_set_read_back_and_cleared(from_zero):
    execute(f"mock.marks_from_zero = {str(from_zero).lower()}")
    assert server.mark_in_out()["marks"] == []
    out = server.mark_in_out("set", start_seconds=1, end_seconds=3)
    assert out["ok"] and [(m["kind"], m["in_seconds"], m["out_seconds"]) for m in out["marks"]] == [
        ("video", 1, 3), ("audio", 1, 3)]
    assert out["marks"][0]["in_frame"] == 24 + (0 if from_zero else 86400)
    kept = server.mark_in_out("set", end_seconds=5)["marks"][0]      # the in mark stays
    assert (kept["in_seconds"], kept["out_seconds"]) == (1, 5)
    left = server.mark_in_out("clear", kind="audio")
    assert left["ok"] and [m["kind"] for m in server.mark_in_out()["marks"]] == ["video"]
    assert server.mark_in_out("clear")["ok"] and server.mark_in_out()["marks"] == []


def test_a_side_left_out_is_the_timelines_own_end():
    mark = server.mark_in_out("set", start_seconds=2)["marks"][0]
    assert (mark["in_seconds"], mark["out_seconds"]) == (2, 8)


def test_marks_outside_the_timeline_or_refused_leave_the_old_ones():
    server.mark_in_out("set", start_seconds=1, end_seconds=3)
    assert "only 8.000 s long" in server.mark_in_out("set", end_seconds=9)["error"]
    assert "before the out mark" in server.mark_in_out("set", start_seconds=4)["error"]
    # Resolve says yes and stores something else: the old marks are put back
    execute("""
        local real = rp.timeline().SetMarkInOut
        rp.timeline().SetMarkInOut = function(tl, a, b, k) return real(tl, a == 86424 and a or a + 1, b, k) end
    """)
    out = server.mark_in_out("set", start_seconds=2)
    assert not out["ok"] and [(m["in_seconds"], m["out_seconds"]) for m in out["marks"]] == [(1, 3)] * 2


# --- links and compound clips ---------------------------------------------------------

def test_unlink_takes_the_whole_link_apart_and_link_puts_it_back():
    out = server.group_clips("unlink", ["V1:0"])
    assert out["ok"] and [c["track"] for c in out["clips"]] == ["V1", "A1"]
    assert "not linked" in server.group_clips("unlink", ["V1:0"])["error"]
    assert "two clips" in server.group_clips("link", ["V1:0"])["error"]
    assert server.group_clips("link", ["v1:0", "a1:0"])["ok"]
    assert execute("return #rp.timeline().tracks.video[1][1]:GetLinkedItems()") == 1
    execute("mock.refuse_links = true")
    assert not server.group_clips("unlink", ["V1:1"])["ok"]


def test_a_link_resolve_only_claims_is_an_error():
    execute("rp.timeline().SetClipsLinked = function() return true end")
    assert "did not unlink" in server.group_clips("unlink", ["V1:0"])["error"]


def test_compound_takes_the_linked_sound_along():
    out = server.group_clips("compound", ["V1:0", "V1:1"], name="Intro")
    assert out["ok"] and len(out["clips"]) == 4
    assert out["compound"] == {"name": "Intro", "track": "V1", "start_seconds": 0, "end_seconds": 8}
    assert layout() == ["v1 Intro 0-192"]


def test_compound_without_sound_leaves_it():
    assert server.group_clips("compound", ["V1:0"], linked=False)["ok"]
    assert layout() == ["v1 Compound Clip 0-96", "v1 b 96-192", "a1 a 0-96", "a1 b 96-192"]


def test_compound_refuses_clips_in_between_locked_tracks_and_wrong_names():
    execute('mock.place("video", 1, "c", 192, 48)')
    out = server.group_clips("compound", ["V1:0", "V1:2"])
    assert not out["ok"] and [b["clip"] for b in out["in_between"]] == ["V1:1", "A1:1"]
    assert "V1 has no clip 7" in server.group_clips("compound", ["V1:7"])["error"]
    execute('rp.timeline():SetTrackLock("audio", 1, true)')
    assert "A1 is locked" in server.group_clips("compound", ["V1:0"])["error"]
    assert layout() == ["v1 a 0-96", "v1 b 96-192", "v1 c 192-240", "a1 a 0-96", "a1 b 96-192"]
    with pytest.raises(ValueError, match="V1:0"):
        server.group_clips("link", ["S1:0"])


def test_compound_says_when_another_clip_moved():
    execute("""
        local tl = rp.timeline()
        local real = tl.CreateCompoundClip
        tl.CreateCompoundClip = function(t, items, o)
          tl.tracks.video[1][2].start = tl.tracks.video[1][2].start + 5
          return real(t, items, o)
        end""")
    out = server.group_clips("compound", ["V1:0"])
    assert not out["ok"] and out["others_changed"] == ["b"]


# --- takes ----------------------------------------------------------------------------

@pytest.fixture
def second(tmp_path):
    path = tmp_path / "çekim 2.mov"     # the mock: 25 fps, 250 frames
    path.write_bytes(b"x")
    return str(path)


def test_takes_are_added_selected_deleted_and_finalized(second):
    assert server.clip_takes(0)["takes"] == []
    out = server.clip_takes(0, action="add", source=second, in_seconds=2)
    assert out["ok"] and out["imported"] and out["selected_take"] == 1
    assert out["takes"][1] == {"take": 2, "selected": False, "name": "çekim 2.mov", "path": second,
                               "source_start_frame": 50, "source_end_frame": 150}   # 4 s, as the clip
    again = server.clip_takes(0, action="add", source=second, in_seconds=8)
    assert again["cut_at_source_end"] and "imported" not in again and len(again["takes"]) == 3
    assert "select another first" in server.clip_takes(0, action="delete", take=1)["error"]
    assert server.clip_takes(0, action="select", take=3)["selected_take"] == 3
    gone = server.clip_takes(0, action="delete", take=2)
    assert gone["ok"] and gone["selected_take"] == 2 and len(gone["takes"]) == 2
    assert "no take 5" in server.clip_takes(0, action="select", take=5)["error"]
    done = server.clip_takes(0, action="finalize")
    assert done["ok"] and done["takes"] == [] and layout() == BOTH


def test_takes_say_what_went_wrong(second):
    assert "no takes" in server.clip_takes(0, action="finalize")["error"]
    assert "outside the source" in server.clip_takes(0, action="add", source=second, in_seconds=60)["error"]
    assert "No media pool item" in server.clip_takes(0, action="add", media_pool_id="nope")["error"]
    server.clip_takes(0, action="add", source=second)
    execute("mock.take_pushes = true")
    out = server.clip_takes(0, action="select", take=2)
    assert not out["ok"] and out["others_changed"] == ["b"] and out["was"]["end_seconds"] == 4
    execute("mock.refuse_takes = true")
    assert "did not add" in server.clip_takes(0, action="add", source=second)["error"]
    execute('rp.timeline():SetTrackLock("video", 1, true)')
    assert "locked" in server.clip_takes(0, action="select", take=1)["error"]


# --- render versions --------------------------------------------------------------------

def current():
    return execute("return {rp.timeline():GetName(), resolve:GetCurrentPage(), rp.project():GetTimelineCount()}")


def test_one_call_queues_three_shapes(tmp_path):
    (tmp_path / "Main_1x1.mp4").write_bytes(b"x")
    execute('resolve:OpenPage("color")')
    out = server.render_versions(target_dir=str(tmp_path), start=True)
    assert out["ok"] and out["started"] and out["rendering"]
    rows = [(v["aspect"], v["timeline"], v["width"], v["height"], v["output"].rsplit("/", 1)[1])
            for v in out["versions"]]
    assert rows == [("16:9", "Main", 1920, 1080, "Main_16x9.mp4"),
                    ("9:16", "Main 9x16", 1080, 1920, "Main_9x16.mp4"),
                    ("1:1", "Main 1x1", 1080, 1080, "Main_1x1_2.mp4")]   # the file there is kept
    assert "created" not in out["versions"][0] and out["versions"][1]["created"]
    assert execute("return mock.project.started_with") == [v["job_id"] for v in out["versions"]]
    assert current() == ["Main", "color", 3]
    assert "is rendering" in server.render_versions(target_dir=str(tmp_path))["error"]


def test_a_second_call_uses_the_copies_and_new_names(tmp_path):
    server.render_versions(["9:16"], target_dir=str(tmp_path))
    out = server.render_versions(["9:16"], "web-4k", str(tmp_path), name="a/b")
    row = out["versions"][0]
    assert row["reused"] and (row["width"], row["height"]) == (2160, 3840) and row["output"].endswith("/a-b_9x16.mp4")
    twice = server.render_versions(["9:16"], target_dir=str(tmp_path))["versions"][0]
    assert twice["output"].endswith("/Main_9x16_2.mp4") and current()[2] == 2
    execute("""for i = 1, 2 do local t = rp.project():GetTimelineByIndex(i)
        if t:GetName() == "Main 9x16" then t:SetSetting("timelineResolutionWidth", "1920") end end""")
    assert "rename it" in server.render_versions(["9:16"], target_dir=str(tmp_path))["versions"][0]["error"]


def test_own_shape_master_and_a_custom_size(tmp_path):
    execute("""rp.timeline():SetSetting("timelineResolutionWidth", "4096")
               rp.timeline():SetSetting("timelineResolutionHeight", "2160")""")
    row = server.render_versions(["timeline"], "master", str(tmp_path))["versions"][0]
    assert (row["width"], row["height"], row["codec"]) == (4096, 2160, "ProRes422HQ")
    assert row["output"].endswith("/Main.mov")
    row = server.render_versions(["timeline"], "review", str(tmp_path))["versions"][0]
    assert (row["width"], row["height"]) == (1366, 720)


def test_a_missing_codec_makes_no_copies(tmp_path):
    execute('mock.project.GetRenderCodecs = function() return {["DNxHR HQ"] = "DNxHRHQ"} end')
    out = server.render_versions(recipe="master", target_dir=str(tmp_path))
    assert not out["ok"] and out["available_codecs"] == ["DNxHRHQ"] and current()[2] == 1


def test_a_refused_size_takes_its_copy_back_and_the_rest_goes_on(tmp_path):
    execute("""
        local real = getmetatable(rp.timeline()).SetSetting
        getmetatable(rp.timeline()).SetSetting = function(tl, k, v)
          if v == "1920" and k:find("Height") then return false end
          return real(tl, k, v)
        end""")
    out = server.render_versions(target_dir=str(tmp_path), start=True)
    assert not out["ok"] and [v["ok"] for v in out["versions"]] == [True, False, True]
    assert "1080x1920" in out["versions"][1]["error"] and out["started"]
    assert current() == ["Main", "edit", 2]


# --- the queue --------------------------------------------------------------------------

def test_clear_takes_only_finished_jobs_unless_told(tmp_path):
    for _ in range(4):
        server.queue_render(target_dir=str(tmp_path))
    execute('mock.job_states = {["job-1"] = "Complete", ["job-2"] = "Failed", ["job-3"] = "Cancelled"}')
    out = server.manage_renders("clear")
    assert out["ok"] and out["removed"] == 3 and [j["job_id"] for j in out["jobs"]] == ["job-4"]
    assert "Nothing was removed" in server.manage_renders("delete", job_ids=["job-4", "gone"])["error"]
    assert server.manage_renders("delete", job_ids=["job-4"])["removed"] == 1
    server.queue_render(target_dir=str(tmp_path), start=True)
    assert "is rendering" in server.manage_renders("clear", which="all")["error"]
    stopped = server.manage_renders("stop")
    assert stopped["ok"] and not stopped["rendering"]
    assert server.manage_renders("clear", which="all")["jobs"] == []
    server.queue_render(target_dir=str(tmp_path))
    execute("mock.project.DeleteRenderJob = function() return false end")
    assert "kept some" in server.manage_renders("clear", which="all")["error"]


def test_presets_are_listed_and_saved_once():
    out = server.manage_renders()
    assert out["presets"] == ["H.264 Master", "YouTube - 1080p"] and set(out["recipes"]) == set(lua.RENDER_RECIPES)
    assert "already" in server.manage_renders("save_preset", name="h.264 master")["error"]
    assert server.manage_renders("save_preset", name="Müşteri")["ok"]
    assert "Müşteri" in server.manage_renders()["presets"]


@pytest.mark.parametrize("call", [
    lambda: lua.snippet_mark_in_out("set"), lambda: lua.snippet_mark_in_out("set", 3, 2),
    lambda: lua.snippet_group_clips("link", []), lambda: lua.snippet_group_clips("link", ["V0:0"]),
    lambda: lua.snippet_clip_takes(0, action="add"), lambda: lua.snippet_clip_takes(0, action="select"),
    lambda: lua.snippet_clip_takes(0, action="add", source="/x", in_seconds=3, out_seconds=2),
    lambda: lua.snippet_render_versions([]), lambda: lua.snippet_render_versions(["2:1"]),
    lambda: lua.snippet_manage_renders("delete"), lambda: lua.snippet_manage_renders("save_preset")])
def test_wrong_arguments_are_refused_before_resolve(call):
    with pytest.raises(ValueError):
        call()
