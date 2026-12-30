"""grade_versions, color_groups, color_nodes and save_grade: the real snippets in the bridge,
against a mock written from Resolve's API documentation."""
from __future__ import annotations

from pathlib import Path

import pytest

from resolve_pilot import bridge, mcp_server
from resolve_pilot._paths import state_dir
from resolve_pilot.lua_snippets import library as lua


def execute(code):
    reply = bridge.exec_lua(code)
    assert reply.ok, reply.error
    return reply.result


@pytest.fixture
def clips(live_bridge, monkeypatch):
    """The mock's timeline: A (0-48) and B (48-120) on V1."""
    monkeypatch.setattr(mcp_server.control, "studio_status", lambda refresh=False: (False, "Free edition"))


def refuse(method):
    execute(f"mock.refuse.{method} = true")


# --- versions -----------------------------------------------------------------------

def shown(out):
    return [(c["current"], c["versions"]) for c in out["clips"]]


def test_a_version_is_added_loaded_renamed_and_deleted(clips):
    out = mcp_server.grade_versions("add", "warm")
    assert out["ok"] and shown(out) == [("warm", ["Version 1", "warm"])] * 2
    out = mcp_server.grade_versions("load", "Version 1", indices=[1])
    assert out["ok"] and [c["index"] for c in out["clips"]] == [1]
    assert [c["current"] for c in mcp_server.grade_versions()["clips"]] == ["warm", "Version 1"]
    out = mcp_server.grade_versions("rename", "warm", "sıcak")
    assert out["ok"] and shown(out) == [("sıcak", ["Version 1", "sıcak"]), ("Version 1", ["Version 1", "sıcak"])]
    out = mcp_server.grade_versions("delete", "sıcak", indices=[1])
    assert out["ok"] and shown(out) == [("Version 1", ["Version 1"])]


def test_local_and_remote_versions_are_kept_apart(clips):
    out = mcp_server.grade_versions("add", "warm", kind="remote", indices=[0])
    assert out["ok"] and out["clips"][0]["current_kind"] == "remote" and out["clips"][0]["versions"] == ["warm"]
    assert mcp_server.grade_versions("list", indices=[0])["clips"][0]["versions"] == ["Version 1"]
    assert not mcp_server.grade_versions("load", "warm", indices=[0])["ok"]


@pytest.mark.parametrize("args, says", [
    (("add", "warm"), "already has"), (("load", "warm"), "clip 1 has no local version"),
    (("rename", "Version 1", "warm"), "clip 0 already has a version 'warm'"), (("delete", "warm"), "load another version"),
    (("delete", "nope"), "clip 1 has no local version")])
def test_a_name_that_does_not_fit_one_clip_changes_none(clips, args, says):
    assert mcp_server.grade_versions("add", "warm", indices=[0])["ok"]
    before = mcp_server.grade_versions()["clips"]
    out = mcp_server.grade_versions(*args)
    assert not out["ok"] and says in out["error"] and out["clips_in_the_way"]
    assert mcp_server.grade_versions()["clips"] == before


@pytest.mark.parametrize("method, args", [
    ("AddVersion", ("add", "cold")), ("LoadVersionByName", ("load", "Version 1")),
    ("RenameVersionByName", ("rename", "warm", "x")), ("DeleteVersionByName", ("delete", "Version 1"))])
def test_a_refused_version_call_is_not_a_success(clips, method, args):
    mcp_server.grade_versions("add", "warm")
    refuse(method)
    out = mcp_server.grade_versions(*args)
    assert not out["ok"] and "2 of 2" in out["error"] and all(c["failed"] for c in out["clips"])


def test_transitions_do_not_shift_the_indices(clips):
    execute("mock.add_transition()")
    out = mcp_server.grade_versions("add", "warm", indices=[1])
    assert out["ok"] and out["clips"][0]["name"] == "B"
    assert "no clip 2" in mcp_server.grade_versions(indices=[2])["error"]


# --- groups -------------------------------------------------------------------------

def test_clips_go_into_a_group_and_out_again(clips):
    out = mcp_server.color_groups("assign", "Night")
    assert out["ok"] and out["created"] and [c["group"] for c in out["clips"]] == ["Night", "Night"]
    out = mcp_server.color_groups("assign", "Day", indices=[1])
    assert out["ok"] and out["clips"][0]["was"] == "Night"
    assert mcp_server.color_groups()["groups"] == [
        {"group": "Night", "clips_here": [{"track": 1, "index": 0, "name": "A"}]},
        {"group": "Day", "clips_here": [{"track": 1, "index": 1, "name": "B"}]}]
    again = mcp_server.color_groups("assign", "Day", indices=[1])
    assert again["ok"] and "created" not in again and "was" not in again["clips"][0]
    out = mcp_server.color_groups("unassign")
    assert out["ok"] and [c["was"] for c in out["clips"]] == ["Night", "Day"]


def test_groups_are_renamed_and_deleted(clips):
    mcp_server.color_groups("assign", "Night", indices=[0])
    mcp_server.color_groups("assign", "Day", indices=[1])
    assert not mcp_server.color_groups("rename", "Night", "Day")["ok"]
    assert mcp_server.color_groups("rename", "Night", "Gece")["groups"] == ["Gece", "Day"]
    missing = mcp_server.color_groups("delete", "Night")
    assert not missing["ok"] and missing["groups"] == ["Gece", "Day"]
    assert mcp_server.color_groups("delete", "Gece")["groups"] == ["Day"]


def test_a_group_nothing_went_into_is_taken_back(clips):
    refuse("AssignToColorGroup")
    out = mcp_server.color_groups("assign", "Night")
    assert not out["ok"] and "created" not in out and mcp_server.color_groups()["groups"] == []


@pytest.mark.parametrize("method, args", [("SetName", ("rename", "Night", "x")), ("DeleteColorGroup", ("delete", "Night")),
                                          ("RemoveFromColorGroup", ("unassign",)), ("AddColorGroup", ("assign", "x"))])
def test_a_refused_group_call_is_not_a_success(clips, method, args):
    mcp_server.color_groups("assign", "Night")
    refuse(method)
    out = mcp_server.color_groups(*args)
    assert not out["ok"] and out["error"]
    assert [g["group"] for g in mcp_server.color_groups()["groups"]] == ["Night"]


# --- nodes --------------------------------------------------------------------------

@pytest.fixture
def nodes(clips):
    """"Look" is node 2 on A and node 3 on B."""
    execute("""local a, b = unpack(rp.timeline().tracks.video[1])
        mock.nodes(a, {{label = "Balance", tools = {"Primary"}}, {label = "Look", lut = "film.cube"}})
        mock.nodes(b, {{label = "Balance"}, {}, {label = "Look"}})""")


def off():
    return execute("""local r = {}
        for i, it in ipairs(rp.timeline().tracks.video[1]) do
          r[i] = "" for n, node in ipairs(it.nodes) do if node.off then r[i] = r[i] .. n end end
        end return r""")


def test_nodes_are_listed(nodes):
    a = mcp_server.color_nodes()["clips"][0]
    assert a["nodes"] == [{"node": 1, "label": "Balance", "tools": ["Primary"]},
                          {"node": 2, "label": "Look", "lut": "film.cube"}]


def test_nodes_are_switched_by_number_and_by_label(nodes):
    out = mcp_server.color_nodes("disable", label="look")
    assert out["ok"] and [c["nodes"] for c in out["clips"]] == [[2], [3]] and off() == ["2", "3"]
    assert mcp_server.color_nodes("enable", label="Look", indices=[0])["ok"] and off() == ["", "3"]
    assert mcp_server.color_nodes("disable", nodes=[2, 1])["ok"] and off() == ["12", "123"]


@pytest.mark.parametrize("args", [{"nodes": [3]}, {"nodes": [1, 3]}, {"label": "Grain"}])
def test_a_node_missing_on_one_clip_switches_none(nodes, args):
    out = mcp_server.color_nodes("disable", **args)
    assert not out["ok"] and "Nothing was changed" in out["error"] and off() == ["", ""]


def test_a_refused_switch_is_not_a_success(nodes):
    refuse("SetNodeEnabled")
    out = mcp_server.color_nodes("disable", nodes=[1])
    assert not out["ok"] and out["clips"][0]["refused"] == [1]


# --- save_grade ---------------------------------------------------------------------

def place():
    return execute("return {resolve:GetCurrentPage(), rp.timeline():GetCurrentTimecode(), mock.album.name}")


def stills():
    return execute("""local r = {} for i, a in ipairs(mock.albums) do
        r[i] = {a.name} for _, s in ipairs(a.stills) do table.insert(r[i], s.of .. " " .. (s.label or "-")) end end return r""")


def test_a_still_lands_in_the_album_and_the_view_is_put_back(clips):
    execute('resolve:OpenPage("cut") rp.timeline():SetCurrentTimecode("01:00:00:05")')
    out = mcp_server.save_grade(index=1, album="Looks", label="sıcak")
    assert out["ok"] and out["album"] == "Looks" and out["album_created"]
    assert stills() == [["Stills 1"], ["Looks", "B sıcak"]]
    assert execute("return mock.albums[2].stills[1].at") == "01:00:03:12"   # the middle of B
    assert mcp_server.save_grade(index=0, album="Looks")["ok"]
    assert stills()[1] == ["Looks", "B sıcak", "A -"] and len(stills()) == 2
    assert place() == ["cut", "01:00:00:05", "Stills 1"]


def test_a_drx_is_a_file_and_leaves_no_still(clips, tmp_path):
    out = mcp_server.save_grade(index=0, to="drx", out_path=str(tmp_path / "new" / "look"))
    assert out["ok"] and Path(out["path"]) == tmp_path / "new" / "look.drx"
    assert Path(out["path"]).read_text() == "grade of A" and stills() == [["Stills 1"]]
    assert "still_left" not in out


@pytest.mark.parametrize("fmt, kind, suffix", [("cube17", 30, ".cube"), ("cube33", 31, ".cube"),
                                               ("cube65", 32, ".cube"), ("vlt", 33, ".vlt")])
def test_a_lut_is_written_in_the_format_asked_for(clips, fmt, kind, suffix):
    out = mcp_server.save_grade(index=1, to="lut", lut_format=fmt)
    path = Path(out["path"])
    assert out["ok"] and path.parent == state_dir("exports") and path.name == "B_grade" + suffix
    assert path.read_text() == f"LUT {kind} of B" and out["size_bytes"] == path.stat().st_size
    second = mcp_server.save_grade(index=1, to="lut", lut_format=fmt)
    assert second["path"] != out["path"]
    assert not [f for f in state_dir("exports").iterdir() if f.is_dir()]


def test_an_existing_file_is_kept_unless_told(clips, tmp_path):
    mine = tmp_path / "look.cube"
    mine.write_text("mine")
    with pytest.raises(Exception, match="already exists"):
        mcp_server.save_grade(index=0, to="lut", out_path=str(mine))
    refuse("ExportLUT")
    assert not mcp_server.save_grade(index=0, to="lut", out_path=str(mine), overwrite=True)["ok"]
    assert mine.read_text() == "mine"
    execute("mock.refuse.ExportLUT = nil")
    assert mcp_server.save_grade(index=0, to="lut", out_path=str(mine), overwrite=True)["ok"]
    assert mine.read_text().startswith("LUT")


@pytest.mark.parametrize("to", ["lut", "drx"])
def test_success_without_a_file_is_a_failure(clips, to):
    execute("mock.export_lies = true")
    out = mcp_server.save_grade(index=0, to=to)
    assert not out["ok"] and "wrote no" in out["error"] and "path" not in out


@pytest.mark.parametrize("setup, says", [
    ('mock.place("video", 2, "title", 0, 48)', "that is 'title'"),
    ("rp.timeline().tracks.video[1][1].enabled = false", "covered, disabled"),
    ("mock.refuse.GrabStill = true", "did not grab"),
    ("mock.refuse.SetLabel = true", "did not take its label"),
    ("rp.timeline().GrabStill = function() error('boom') end", "boom")])
def test_a_still_that_fails_says_why_and_puts_the_view_back(clips, setup, says):
    execute(setup)
    before = place()
    out = mcp_server.save_grade(index=0, album="Looks", label="x")
    assert not out["ok"] and says in out["error"] and place() == before


def test_a_refused_drx_leaves_no_still(clips):
    refuse("ExportStills")
    out = mcp_server.save_grade(index=0, to="drx")
    assert not out["ok"] and "refused to write the .drx" in out["error"] and stills() == [["Stills 1"]]


def test_the_manual_channel_says_where_the_file_will_be():
    out = mcp_server.save_grade(index=0, to="lut", channel="manual")
    assert Path(out["written_to"]).is_dir() and lua.lua_string(str(Path(out["written_to"]) / "grade.cube")) in out["lua_code"]


@pytest.mark.parametrize("call", [
    lambda: lua.snippet_grade_versions("add"), lambda: lua.snippet_grade_versions("rename", "a"),
    lambda: lua.snippet_grade_versions("list", kind="global"), lambda: lua.snippet_grade_versions(indices=[]),
    lambda: lua.snippet_color_groups("assign", " "), lambda: lua.snippet_color_groups("rename", "a"),
    lambda: lua.snippet_color_nodes("disable"), lambda: lua.snippet_color_nodes("disable", [1], "a"),
    lambda: lua.snippet_color_nodes("disable", [0]), lambda: lua.snippet_save_grade(-1),
    lambda: lua.snippet_save_grade(0, to="lut"), lambda: lua.snippet_save_grade(0, to="drx", out_path="/x", label="a"),
    lambda: mcp_server.save_grade(index=0, out_path="/x.drx")])
def test_bad_arguments(call):
    with pytest.raises(ValueError):
        call()
