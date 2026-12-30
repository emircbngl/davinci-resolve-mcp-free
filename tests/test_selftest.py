"""resolve-pilot selftest: the whole command, through the real bridge, against the mock."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from resolve_pilot import bridge, control, mcp_server, selftest
from resolve_pilot.lua_snippets.library import lua_string, to_lua
from tests.conftest import needs_ffmpeg, needs_luajit

PICTURE = Path(__file__).parent / "lua" / "mock_picture.lua"


def execute(code):
    reply = bridge.exec_lua(code)
    assert reply.ok, reply.error
    return reply.result


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    return selftest.make_media(tmp_path_factory.mktemp("clips"))


@pytest.fixture
def resolve(live_bridge, clips, monkeypatch):
    """The mock as Resolve 21.2.2, drawing its timelines, that knows how long the test clips are."""
    monkeypatch.setattr(control, "studio_status", lambda refresh=False: (False, "Free edition"))
    execute(f"mock.resolve_21_2_2() dofile({lua_string(str(PICTURE))})")

    def with_lengths(folder):
        media = {name: shutil.copy(path, folder) for name, path in clips.items()}
        for name, path in media.items():
            fps = 25 if name == "pal" else 24
            execute(f"mock.media_info[{lua_string(path)}] = {to_lua({'fps': fps, 'frames': 8 * fps})}")
        return media
    monkeypatch.setattr(selftest, "make_media", with_lengths)


def report(capsys) -> tuple[str, str]:
    out = capsys.readouterr().out
    return out, Path(re.search(r"Report: (.+)", out)[1]).read_text(encoding="utf-8")


def there() -> dict:
    return mcp_server.manage_projects()


@needs_luajit
@needs_ffmpeg
def test_everything_passes_and_nothing_is_left_behind(resolve, capsys, isolated_home):
    before = execute("return {#mock.project.timelines, mock.project.current:GetName()}")
    code = selftest.main(["--yes"])
    out, text = report(capsys)
    assert code == 0, out
    assert " 0 failed" in text and "Resolve 21.2.2" in text and "channel: bridge" in text
    assert there() == {"channel": "bridge", "ok": True, "current": "Test Project", "projects": ["Test Project"]}
    assert execute("return {#mock.project.timelines, mock.project.current:GetName()}") == before
    assert [p.suffix for p in (isolated_home / "selftest").iterdir()] == [".md"]


@needs_luajit
@needs_ffmpeg
def test_a_tool_that_lies_is_caught_and_the_scratch_project_kept(resolve, capsys, isolated_home):
    # MoveItems says yes and moves nothing.
    execute("local T = getmetatable(mock.project.current) T.MoveItems = function() return true end")
    assert selftest.main(["--yes", "--only", "move_clips,run_lua"]) == 1
    out, text = report(capsys)
    assert "1 passed, 1 failed" in text and "FAIL **move_clips**: move_clips: The clips are not where" in text
    assert there()["current"] == "Test Project"
    scratch = there()["projects"][1]
    assert scratch.startswith("resolve-pilot selftest ") and f"'{scratch}' was kept" in text
    assert (isolated_home / "selftest" / scratch.split()[-1] / "rp-red.mov").is_file()    # it plays these


@needs_luajit
@needs_ffmpeg
@pytest.mark.parametrize("broken, name", [
    ("Item.SetProperty = function() return true end", "set_clip_properties"),
    ("Item.SetCDL = function() return true end", "grade_clips"),
    ("Item.AddFusionComp = nil", "animate_clip fusion"),
    ("Item.GetNodeGraph = function() return {GetNumNodes = function() return 1 end, GetNodeLabel = function() return '' end, "
     "GetLUT = function() return '' end, GetToolsInNode = function() end, SetNodeEnabled = function() return true end} end",
     "color_nodes"),
    ("getmetatable(mock.project.current).DuplicateTimeline = function() return nil end", "Shorts in Resolve")])
def test_changes_that_do_not_reach_the_picture_fail(resolve, capsys, broken, name):
    execute(f"local Item = getmetatable(mock.project.current.tracks.video[1][1]) {broken}")
    assert selftest.main(["--yes", "--only", name]) == 1
    assert f"FAIL **{name}**" in report(capsys)[1]


@needs_luajit
@needs_ffmpeg
def test_another_project_opened_meanwhile_is_not_touched(resolve, capsys, monkeypatch):
    def interrupted(r):
        r.fresh()
        execute('resolve:GetProjectManager():LoadProject("Test Project")')
        r.do("remove_clips", indices=[0])
    rest = next(s for s in selftest.STEPS if s.name == "remove_clips")
    monkeypatch.setattr(selftest, "STEPS", [selftest.Step("interrupted", interrupted, ("remove_clips",)), rest])
    assert selftest.main(["--yes"]) == 1
    _, text = report(capsys)
    assert "another project was opened" in text and "SKIP **remove_clips**: not run" in text
    assert "nothing was switched" in text
    assert there()["current"] == "Test Project" and len(there()["projects"]) == 2
    assert execute("return #mock.project.current.tracks.video[1]") == 2


@needs_luajit
@needs_ffmpeg
def test_a_project_that_could_not_be_opened_again_is_not_left(resolve, capsys):
    execute('mock.project.name = "Never saved" resolve:GetProjectManager().GetProjectListInCurrentFolder = '
            "function() return {} end")
    assert selftest.main(["--yes"]) == 2
    assert "Save it" in capsys.readouterr().out
    assert execute("return mock.project:GetName()") == "Never saved" and execute("return mock.project.saved or 0") == 0


@needs_luajit
@needs_ffmpeg
def test_steps_an_older_resolve_lacks_are_skipped(resolve, capsys):
    execute('mock.version = "20.3.2.9"')
    assert selftest.main(["--yes", "--only", "move_clips,run_lua,speed and fades"]) == 0
    _, text = report(capsys)
    assert "1 passed, 0 failed, 2 skipped" in text
    assert "**move_clips**: needs Resolve 21.1.2" in text and "**speed and fades**: needs Resolve 21.2\n" in text


@needs_ffmpeg
def test_it_asks_first_and_names_what_it_does_not_know(monkeypatch, capsys):
    monkeypatch.setattr(selftest, "connect", lambda *a: pytest.fail("went on without an answer"))
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    assert selftest.main([]) == 2
    assert selftest.main(["--yes", "--only", "move_clips,nonsense"]) == 2
    assert "no step or tool named 'nonsense'" in capsys.readouterr().out


@needs_ffmpeg
def test_without_a_connection_it_says_what_to_do(monkeypatch, capsys):
    monkeypatch.setattr(control, "choose_channel", lambda *a, **k: "manual")
    monkeypatch.setattr(mcp_server, "setup_bridge", lambda **k: {"left_for_user": ["Click the menu."]})
    assert selftest.main(["--yes", "--wait", "0"]) == 2
    assert "Click the menu." in capsys.readouterr().out


def test_the_report_names_no_one():
    r = selftest.Report({"product": "DaVinci Resolve", "version": "21.2"}, "bridge", private=[
        ("/Users/ayse", "~"), ("ayse", "<user>"), ("Düğün", "<your project>")])
    r.outcomes.append(selftest.Outcome("x", ("x",), "FAIL", 1, "no /Users/ayse/a.mov for ayse in 'Düğün', Düğünler"))
    assert "**x**: no ~/a.mov for <user> in '<your project>', Düğünler" in r.markdown()
    assert "ayse" not in r.issue_url() and r.issue_url().startswith(selftest.ISSUES)
    r.outcomes[0].detail = "long " * 3000
    assert len(r.issue_url()) < 500


def test_the_command_is_reached_from_the_servers_entry_point():
    done = subprocess.run([sys.executable, "-m", "resolve_pilot.mcp_server", "selftest", "--list"],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "move_clips" in done.stdout
