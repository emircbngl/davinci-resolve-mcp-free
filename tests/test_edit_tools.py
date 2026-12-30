"""Transitions, effects, moving clips, speed, fades and zooms on the clip itself: the real
snippets in the bridge, against the mock's Resolve 21.2.2 (behaviour measured there)."""
from __future__ import annotations

import pytest

from resolve_pilot import bridge, fusion_templates, mcp_server
from resolve_pilot.lua_snippets import library as lua

FPS = 24


def execute(code):
    reply = bridge.exec_lua(code)
    assert reply.ok, reply.error
    return reply.result


@pytest.fixture
def cut(live_bridge, no_studio, monkeypatch):
    """a (0-96) and b (96-192) with linked sound and 24 spare frames on either side of each."""
    monkeypatch.setattr(fusion_templates, "templates", lambda kind=None: [{"name": "Glitch", "kind": "transition"}])
    execute("""
        mock.resolve_21_2_2()
        local tl = rp.timeline()
        tl.tracks = {video = {{}}, audio = {{}}, subtitle = {}}
        for i, name in ipairs({"a", "b"}) do
          mock.link(mock.place("video", 1, name, (i - 1) * 96, 96, 24, 24),
                    mock.place("audio", 1, name, (i - 1) * 96, 96, 24, 24))
        end
    """)


@pytest.fixture
def no_studio(monkeypatch):
    monkeypatch.setattr(mcp_server.control, "studio_status", lambda refresh=False: (False, "Free edition"))


def layout():
    return execute("""
        local r, tl = {}, rp.timeline()
        for _, kind in ipairs({"video", "audio"}) do
          for t = 1, tl:GetTrackCount(kind) do
            for _, it in ipairs(tl:GetItemListInTrack(kind, t)) do
              r[#r + 1] = kind:sub(1, 1) .. t .. " " .. it:GetName() .. " " .. (it:GetStart() - tl.start) .. "-"
                .. (it:GetEnd() - tl.start)
            end
          end
        end
        return r""")


BOTH = ["v1 a 0-96", "v1 b 96-192", "a1 a 0-96", "a1 b 96-192"]


# --- transitions --------------------------------------------------------------------

def test_a_transition_lands_across_the_cut_and_comes_off_again(cut):
    out = mcp_server.set_transition(index=0, seconds=0.5)
    assert out["ok"] and (out["transition"], out["placed"]) == ("Cross Dissolve", "across the cut")
    assert (out["start_seconds"], out["end_seconds"], out["edit_seconds"]) == (3.75, 4.25, 4)
    assert "shortened_from" not in out
    execute('resolve:OpenPage("color")')
    again = mcp_server.set_transition(index=1, at="start", name="Push")
    assert not again["ok"] and again["current"]["transition"] == "Cross Dissolve"
    off = mcp_server.set_transition(index=1, at="start", remove=True)     # the same cut from its other side
    assert off["ok"] and off["removed"]["seconds"] == 0.5 and layout() == BOTH
    assert execute("return resolve:GetCurrentPage()") == "color"
    assert not mcp_server.set_transition(index=0, remove=True)["ok"]


@pytest.mark.parametrize("tail, head, placed, seconds", [
    (24, 24, "across the cut", 2), (48, 0, "after the cut", 2), (0, 48, "before the cut", 2),
    (10, 0, "after the cut", 10 / 24), (6, 9, "across the cut", 0.5)])
def test_the_side_with_material_takes_the_transition(cut, tail, head, placed, seconds):
    execute(f"local v = rp.timeline().tracks.video[1] v[1].right, v[2].left = {tail}, {head}")
    out = mcp_server.set_transition(index=0, seconds=2)
    assert out["ok"] and out["placed"] == placed and out["seconds"] == pytest.approx(seconds)
    assert out.get("shortened_from") == (None if seconds == 2 else 2)
    assert out["spare_seconds"] == pytest.approx({"before": tail / FPS, "after": head / FPS})


def test_no_material_is_said_and_nothing_goes_through_black(cut):
    execute("local v = rp.timeline().tracks.video[1] v[1].right, v[2].left = 0, 0")
    out = mcp_server.set_transition(index=0)
    assert not out["ok"] and "no material beyond this cut" in out["error"] and layout() == BOTH


def test_open_ends_fade_inside_the_clip(cut):
    execute("rp.timeline().tracks.video[1][2].dur = 24")
    first = mcp_server.set_transition(index=0, at="start", seconds=1)
    last = mcp_server.set_transition(index=1, at="end", seconds=1)
    assert first["ok"] and last["ok"] and first["placed"] == last["placed"] == "inside the clip"
    assert (first["start_seconds"], last["start_seconds"], last["end_seconds"]) == (0, 4, 5)
    # The last one fills b and so touches the cut, but it belongs to b's other end.
    assert mcp_server.set_transition(index=0, at="end", remove=True)["error"].startswith("There is no transition")
    out = mcp_server.set_transition(index=0, at="end", seconds=.5)
    assert not out["ok"] and "leaves no room" in out["error"]
    assert execute("return #rp.timeline().tracks.video[1]") == 4


def test_names_find_their_kind_and_wrong_ones_get_suggestions(cut):
    assert mcp_server.set_transition(index=0, name="glitch")["category"] == "fusion"
    assert mcp_server.set_transition(index=0, track_type="audio")["transition"] == "Cross Fade +3 dB"
    assert mcp_server.set_transition(index=0, at="start", name="Burn Away")["category"] == "ofx"
    out = mcp_server.set_transition(index=1, name="Cros Disolve")
    assert not out["ok"] and out["similar"][0] == "Cross Dissolve" and "unknown" not in out


def test_locked_tracks_and_missing_clips_are_refused(cut):
    assert "has no clip 7" in mcp_server.set_transition(index=7)["error"]
    execute('rp.timeline():SetTrackLock("video", 1, true)')
    assert "locked" in mcp_server.set_transition(index=0)["error"]
    assert "locked" in mcp_server.clip_effects(action="add", effect="CCTV")["error"]
    assert "locked" in mcp_server.move_clips(indices=[1], start_seconds=20)["error"]
    assert "V1 is locked" in mcp_server.move_clips(indices=[1], to_track=2)["error"]
    out = mcp_server.set_clip_properties(indices=[0], speed_percent=200)
    assert not out["ok"] and out["clips"][0]["mismatched"] == ["speed_percent"] and layout() == BOTH


# --- effects ------------------------------------------------------------------------

def test_effects_are_listed_added_once_and_taken_off(cut):
    there = mcp_server.clip_effects(action="available", effect="blur")
    assert there["total"] == 1 and there["groups"] == [{"group": "Resolve FX Blur", "effects": ["Gaussian Blur"]}]
    assert mcp_server.clip_effects(action="available")["total"] == 4
    out = mcp_server.clip_effects(action="add", effect="gaussian blur", indices=[1])
    assert out["ok"] and [e["name"] for e in out["clips"][0]["effects"]] == ["Gaussian Blur"]
    out = mcp_server.clip_effects(action="add", effect="Gaussian Blur")   # every clip on the track
    assert [c.get("already_there") for c in out["clips"]] == [None, True]
    assert [len(c["effects"]) for c in mcp_server.clip_effects()["clips"]] == [1, 1]
    mcp_server.clip_effects(action="add", effect="CCTV", indices=[0])
    out = mcp_server.clip_effects(action="remove", effect="gaussian blur")
    assert out["ok"] and [[e["name"] for e in c["effects"]] for c in out["clips"]] == [["CCTV"], []]
    assert mcp_server.clip_effects(action="remove", effect="all")["clips"][0]["effects"] == []
    assert mcp_server.clip_effects(action="add", effect="Chorus", track_type="audio", indices=[0])["ok"]


def test_ambiguous_unknown_and_refused_effects(cut):
    out = mcp_server.clip_effects(action="add", effect="Glow")
    assert not out["ok"] and len(out["ids"]) == 2
    assert mcp_server.clip_effects(action="add", effect=out["ids"][1], indices=[0])["ok"]
    out = mcp_server.clip_effects(action="add", effect="Blur")
    assert not out["ok"] and out["similar"] == ["Gaussian Blur"]
    assert not mcp_server.clip_effects(action="add", effect="CCTV", indices=[0, 9])["ok"]
    assert [len(c["effects"]) for c in mcp_server.clip_effects()["clips"]] == [1, 0]   # nothing half done
    execute("mock.refuse_effects = true")
    out = mcp_server.clip_effects(action="add", effect="CCTV", indices=[1])
    assert not out["ok"] and "did not add" in out["clips"][0]["error"]


# --- moving -------------------------------------------------------------------------

def test_a_move_takes_the_sound_along_and_leaves_the_rest(cut):
    out = mcp_server.move_clips(indices=[1], start_seconds=10)
    assert out["ok"] and layout() == ["v1 a 0-96", "v1 b 240-336", "a1 a 0-96", "a1 b 240-336"]
    assert [(m["track"], m["start_seconds"]) for m in out["moved"]] == [("V1", 10), ("A1", 10)]
    out = mcp_server.move_clips(indices=[1], to_track=2)
    assert out["ok"] and layout() == ["v1 a 0-96", "v2 b 240-336", "a1 a 0-96", "a2 b 240-336"]
    assert mcp_server.move_clips(indices=[0], track=2, start_seconds=10)["already_there"]


@pytest.mark.parametrize("setup, args, who", [
    ("", dict(indices=[1], start_seconds=2), ["V1", "A1"]),
    # the way is clear for the picture, not for its sound
    ('mock.place("audio", 2, "music", 0, 400)', dict(indices=[1], to_track=2), ["A2"])])
def test_an_occupied_place_is_refused_instead_of_overwritten(cut, setup, args, who):
    execute(setup)
    before = layout()
    out = mcp_server.move_clips(**args)
    assert not out["ok"] and [b["track"] for b in out["occupied_by"]] == who
    assert layout() == before and execute("return mock.moves") is None


def test_sound_without_a_track_to_go_to(cut):
    execute('local b = rp.timeline().tracks.video[1][2] table.remove(rp.timeline().tracks.video[1]) '
            'rp.timeline():AddTrack("video") b.track_index = 2 table.insert(rp.timeline().tracks.video[2], b)')
    out = mcp_server.move_clips(indices=[0], track=2, to_track=1)
    assert not out["ok"] and "linked=false" in out["error"] and execute("return mock.moves") is None
    assert mcp_server.move_clips(indices=[0], track=2, to_track=1, linked=False)["ok"] and layout() == BOTH


def test_clips_keep_their_distance_and_may_pass_over_each_other(cut):
    out = mcp_server.move_clips(indices=[1, 0], start_seconds=1)
    assert out["ok"] and layout() == ["v1 a 24-120", "v1 b 120-216", "a1 a 24-120", "a1 b 120-216"]


def test_a_transition_left_behind_is_reported(cut):
    assert mcp_server.set_transition(index=0, seconds=0.5)["ok"]
    out = mcp_server.move_clips(indices=[0], start_seconds=20)
    assert out["ok"] and out["transitions_lost"] == 1


@pytest.mark.parametrize("harm", ["tl.tracks.video[1][1].dur = 50", "table.remove(tl.tracks.video[1], 1)"])
def test_a_move_that_hurts_others_is_not_ok(cut, harm):
    execute(f"""local move = rp.timeline().MoveItems
        rp.timeline().MoveItems = function(tl, ...) {harm} return move(tl, ...) end""")
    out = mcp_server.move_clips(indices=[1], start_seconds=10)
    assert not out["ok"] and out["others_changed"] == ["a"]


# --- shifting the rest --------------------------------------------------------------

def test_a_shift_makes_room_on_every_track_and_a_second_one_closes_it(cut):
    execute('mock.place("video", 2, "title", 120, 24) mock.place("audio", 2, "music", 0, 400)')
    before = layout()
    out = mcp_server.ripple_shift(from_seconds=4, by_seconds=2)
    assert out["ok"] and out["shift_seconds"] == 2
    assert (out["moved"], out["moved_by_track"]) == (3, {"V1": 1, "V2": 1, "A1": 1})
    # the music starts earlier and runs across the point: it stays
    assert layout() == ["v1 a 0-96", "v1 b 144-240", "v2 title 168-192", "a1 a 0-96", "a1 b 144-240", "a2 music 0-400"]
    assert mcp_server.ripple_shift(from_seconds=4, by_seconds=-2)["ok"] and layout() == before


def test_a_shift_over_what_stays_is_refused(cut):
    out = mcp_server.ripple_shift(from_seconds=4, by_seconds=-1)
    assert not out["ok"] and [(b["track"], b["name"]) for b in out["occupied_by"]] == [("V1", "a"), ("A1", "a")]
    assert "before the timeline" in mcp_server.ripple_shift(from_seconds=0, by_seconds=-1)["error"]
    assert "half a frame" in mcp_server.ripple_shift(from_seconds=0, by_seconds=0.01)["error"]
    assert "No clip" in mcp_server.ripple_shift(from_seconds=60, by_seconds=1)["error"]
    assert "no V7" in mcp_server.ripple_shift(from_seconds=0, by_seconds=1, tracks=["V7"])["error"]
    execute('rp.timeline():SetTrackLock("audio", 1, true)')
    assert "A1 is locked" in mcp_server.ripple_shift(from_seconds=4, by_seconds=1)["error"]
    assert layout() == BOTH and execute("return mock.moves") is None


def test_a_shift_of_one_track_takes_the_linked_sound_unless_told_not_to(cut):
    assert mcp_server.ripple_shift(from_seconds=4, by_seconds=1, tracks=["v1"])["moved_by_track"] == {"V1": 1, "A1": 1}
    out = mcp_server.ripple_shift(from_seconds=4, by_seconds=1, tracks=["V1"], linked=False)
    assert out["ok"] and layout() == ["v1 a 0-96", "v1 b 144-240", "a1 a 0-96", "a1 b 120-216"]


def test_a_shift_keeps_sound_that_starts_before_the_point_in_sync(cut):
    # J-cut: b's sound comes in 24 frames before its picture, a's sound ends there
    execute('local a1 = rp.timeline().tracks.audio[1] a1[1].dur = 72 a1[2].start = a1[2].start - 24')
    assert mcp_server.ripple_shift(from_seconds=4, by_seconds=1)["ok"]
    assert layout() == ["v1 a 0-96", "v1 b 120-216", "a1 a 0-72", "a1 b 96-192"]


def test_a_shift_resolve_refuses_halfway_is_put_back(cut):
    execute("""local move, n = rp.timeline().MoveItems, 0
        rp.timeline().MoveItems = function(tl, ...) n = n + 1 if n == 2 then return false end return move(tl, ...) end""")
    out = mcp_server.ripple_shift(from_seconds=4, by_seconds=2)
    assert not out["ok"] and out["put_back"] and "refused to move A1" in out["error"] and layout() == BOTH


def test_a_shift_that_cannot_be_put_back_says_so(cut):
    execute("""local move, n = rp.timeline().MoveItems, 0
        rp.timeline().MoveItems = function(tl, ...) n = n + 1 if n > 1 then return false end return move(tl, ...) end""")
    out = mcp_server.ripple_shift(from_seconds=4, by_seconds=2)
    assert not out["ok"] and out["put_back"] is False and "read the timeline" in out["error"]


def test_a_shift_counts_the_captions_it_leaves(cut):
    execute('mock.place("subtitle", 1, "early", 0, 48) mock.place("subtitle", 1, "late", 100, 48)')
    assert mcp_server.ripple_shift(from_seconds=4, by_seconds=2)["captions_left"] == 1


# --- speed and fades ----------------------------------------------------------------

def test_faster_keeps_the_part_and_moves_nothing(cut):
    out = mcp_server.set_clip_properties(indices=[0], speed_percent=200)
    row = out["clips"][0]
    assert out["ok"] and row["actual"]["speed_percent"] == 200 and (row["seconds_before"], row["seconds"]) == (4, 2)
    assert layout() == ["v1 a 0-48", "v1 b 96-192", "a1 a 0-48", "a1 b 96-192"]
    slow = mcp_server.set_clip_properties(indices=[1], speed_percent=-50)["clips"][0]
    assert slow["ok"] and slow["seconds"] == 4 and layout()[1] == "v1 b 96-192"
    # from -50 to 100 is twice as fast again
    assert mcp_server.set_clip_properties(indices=[1], speed_percent=100)["clips"][0]["seconds"] == 2


def test_ripple_moves_the_rest_and_says_what_it_cut(cut):
    execute('mock.place("audio", 2, "music", 48, 144)')
    out = mcp_server.set_clip_properties(indices=[0], speed_percent=200, ripple=True)
    assert out["ok"] and out["clips"][0]["others_cut"] == 1
    assert layout() == ["v1 a 0-48", "v1 b 48-144", "a1 a 0-48", "a1 b 48-144", "a2 music 48-144"]
    execute('rp.timeline():SetTrackLock("audio", 2, true)')
    out = mcp_server.set_clip_properties(indices=[0], speed_percent=100, ripple=True)
    assert out["ok"] and "others_cut" not in out["clips"][0] and layout()[-1] == "a2 music 48-144"


def test_fades_are_seconds_and_keep_the_other_one(cut):
    out = mcp_server.set_clip_properties(indices=[0], fade_in_seconds=0.5)
    assert out["ok"] and out["clips"][0]["actual"] == {"fade_in_seconds": 0.5}
    out = mcp_server.set_clip_properties(indices=[0], fade_out_seconds=1)
    assert out["ok"] and execute("return rp.timeline().tracks.video[1][1].fades") == {"FadeIn": 12, "FadeOut": 24}
    out = mcp_server.set_clip_properties(indices=[0], fade_in_seconds=3.5)
    assert not out["ok"] and "longer than the clip" in out["clips"][0]["error"]
    assert mcp_server.set_clip_properties(track_type="audio", indices=[1], fade_out_seconds=0.25)["ok"]


# --- a zoom on the clip itself ------------------------------------------------------

def test_fusion_zoom_is_keyed_on_the_clip_and_comes_off(cut):
    out = mcp_server.animate_clip(index=0, mode="fusion", zoom_to=2, center_to=[0.9, 0.5], easing="ease_out")
    end = pytest.approx(95 / FPS)
    assert out["ok"] and out["keys"]["Size"] == [{"seconds": 0, "value": 1}, {"seconds": end, "value": 2}]
    # 0.9 is held at 0.75: further out the picture would no longer fill the frame
    assert out["keys"]["Center.X"][1]["value"] == pytest.approx(0) and out["keys"]["Center.Y"][1]["value"] == 0.5
    wired = """local c = rp.timeline().tracks.video[1][1].comp
        local out, move = c:FindToolByID("MediaOut"), c:FindTool("ResolvePilotMove")
        return {#c.tools, out.wires.Input:GetTool().Name, move.wires.Input:GetTool().Name}"""
    assert execute(wired) == [3, "ResolvePilotMove", "MediaIn1"]
    again = mcp_server.animate_clip(index=0, mode="fusion", zoom_to=1.5)
    assert again["ok"] and [k["value"] for k in again["keys"]["Size"]] == [1, 1.5]
    assert execute(wired) == [3, "ResolvePilotMove", "MediaIn1"]   # changed, not stacked
    out = mcp_server.animate_clip(index=0, mode="fusion", remove=True)
    assert out["ok"] and execute("return rp.timeline().tracks.video[1][1]:GetFusionCompCount()") == 0
    assert not mcp_server.animate_clip(index=0, mode="fusion", remove=True)["ok"]


def test_a_composition_with_other_tools_survives_the_removal(cut):
    execute('rp.timeline().tracks.video[1][1]:AddFusionComp():AddTool("Blur")')
    assert mcp_server.animate_clip(index=0, mode="fusion")["ok"]
    assert mcp_server.animate_clip(index=0, mode="fusion", remove=True)["ok"]
    assert execute('local c = rp.timeline().tracks.video[1][1].comp '
                   'return {#c.tools, c:FindToolByID("MediaOut").wires.Input:GetTool().Name}') == [3, "MediaIn1"]


def test_keys_count_from_the_composition_not_the_source(cut):
    """The clip sits 24 frames into its source while its composition starts at 0."""
    assert mcp_server.animate_clip(index=0, mode="fusion")["keys"]["Size"][0]["seconds"] == 0
    keys = """local s = rp.timeline().tracks.video[1][1].comp:FindTool("ResolvePilotMove").wires.Size
        local r = {} for f in pairs(s:GetKeyFrames()) do r[#r + 1] = f end table.sort(r) return r"""
    assert execute(keys) == [0, 95]
    execute("rp.timeline().tracks.video[1][1].comp.start = 12")
    mcp_server.animate_clip(index=0, mode="fusion")
    assert execute(keys) == [12, 107]


@pytest.mark.parametrize("version", ["21.2.0", "21.2.1.4", "20.3.2"])
def test_older_resolve_is_told_to_render_instead(cut, version):
    execute(f'mock.version = "{version}"')
    out = mcp_server.animate_clip(index=0, mode="fusion")
    assert not out["ok"] and "mode='render'" in out["error"]
    assert execute("return rp.timeline().tracks.video[1][1]:GetFusionCompCount()") == 0


def test_a_resolve_without_the_methods_says_so(live_bridge, no_studio):
    assert "21.1 or later" in mcp_server.set_transition(index=0)["error"]
    assert "21.1.2" in mcp_server.clip_effects()["error"]
    assert "21.1.2" in mcp_server.move_clips(indices=[0], start_seconds=9)["error"]
    assert "21.1.2" in mcp_server.ripple_shift(from_seconds=0, by_seconds=9)["error"]
    out = mcp_server.set_clip_properties(indices=[0], speed_percent=50, fade_in_seconds=1)
    assert not out["ok"] and "newer Resolve" in out["clips"][0]["error"]
    assert sorted(out["clips"][0]["mismatched"]) == ["fade_in_seconds", "speed_percent"]


@pytest.mark.parametrize("call", [
    lambda: lua.snippet_set_transition(0, seconds=0), lambda: lua.snippet_set_transition(-1),
    lambda: lua.snippet_set_transition(0, at="middle"), lambda: lua.snippet_clip_effects("add"),
    lambda: lua.snippet_clip_effects("list", indices=[]), lambda: lua.snippet_ripple_shift(-1, 1),
    lambda: lua.snippet_ripple_shift(0, 0), lambda: lua.snippet_ripple_shift(0, 1, []),
    lambda: lua.snippet_ripple_shift(0, 1, ["S1"]), lambda: lua.snippet_move_clips([1]),
    lambda: lua.snippet_move_clips([], start_seconds=1), lambda: lua.snippet_move_clips([0], start_seconds=-1),
    lambda: lua.snippet_set_clip_properties(speed_percent=0.2), lambda: lua.snippet_set_clip_properties(ripple=True),
    lambda: lua.snippet_set_clip_properties(fade_in_seconds=float("nan"))])
def test_bad_arguments(call):
    with pytest.raises(ValueError):
        call()
