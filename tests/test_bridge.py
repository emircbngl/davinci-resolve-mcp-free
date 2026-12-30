"""Live bridge: the real bridge.lua under LuaJIT, driven through the Python client."""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

import pytest

from resolve_pilot import bridge
from resolve_pilot.lua_snippets import library as lua
from tests.conftest import LUAJIT, needs_luajit, start_bridge, stop_bridge


def test_status_without_bridge_explains_how_to_start():
    st = bridge.status()
    assert st.running is False
    assert "Workspace > Scripts" in st.detail


def test_exec_without_bridge_raises_not_running():
    with pytest.raises(bridge.BridgeNotRunning):
        bridge.exec_lua("return 1")


def _shell_quote(tmp_path: Path, sep: str, raw: str) -> str:
    text = Path("resolve_pilot/bridge/bridge.lua").read_text(encoding="utf-8")
    match = re.search(r"local function shell_quote\(s\)\n.*?\nend", text, re.S)
    assert match, "bridge.lua has no shell_quote"
    # luajit -e treats the next argument as a script path, so the chunk is a file.
    script = tmp_path / "shell_quote.lua"
    script.write_text(match.group(0) + "\nSEP = arg[1]\nio.write(shell_quote(arg[2]))", encoding="utf-8")
    done = subprocess.run([LUAJIT, str(script), sep, raw], capture_output=True, text=True, check=True)
    return done.stdout


def test_bridge_quotes_its_folder_and_does_not_name_a_client(tmp_path):
    text = Path("resolve_pilot/bridge/bridge.lua").read_text(encoding="utf-8")
    assert "talk to Claude" not in text
    assert "your MCP agent" in text
    doc = Path("resolve_pilot/mcp_server.py").read_text(encoding="utf-8").split('"""', 2)[1]
    assert "Claude" not in doc
    assert "shell_quote(DIR)" in text


@needs_luajit
def test_bridge_shell_quotes_its_folder(tmp_path):
    assert _shell_quote(tmp_path, "/", "/tmp/bridge") == "'/tmp/bridge'"
    assert _shell_quote(tmp_path, "/", "/tmp/o'brien") == "'/tmp/o'\\''brien'"
    assert _shell_quote(tmp_path, "/", "/tmp/$(touch pwned)") == "'/tmp/$(touch pwned)'"
    assert _shell_quote(tmp_path, "\\", 'C:\\a%b"c') == '"C:\\a%%b""c"'


def test_render_script_bakes_in_folder_and_escapes_it(tmp_path):
    weird = tmp_path / 'we"ird \\ dir'
    code = bridge.render_script(idle_minutes=5, directory=weird)
    assert lua.lua_string(str(weird)) in code
    assert "__RP_" not in code
    assert "local IDLE_LIMIT = 300" in code


def test_scripts_menu_dir_is_utility_folder(monkeypatch):
    monkeypatch.delenv("RESOLVE_PILOT_SCRIPTS_DIR")
    assert bridge.scripts_menu_dir().name == "Utility"
    with pytest.raises(ValueError):
        bridge.scripts_menu_dir("everyone")


@needs_luajit
def test_rendered_bridge_compiles(tmp_path):
    f = tmp_path / "b.lua"
    f.write_text(bridge.render_script())
    subprocess.run([LUAJIT, "-b", str(f), str(tmp_path / "b.out")], check=True)


@needs_luajit
def test_roundtrip_values_and_print_capture(live_bridge):
    r = bridge.exec_lua(
        'print("hi", 2, {a = 1})\n'
        'return {n = 1.5, i = 3, list = {1, 2, 3}, s = "q\\"\\n\\t\\1", t = true, empty = {}}'
    )
    assert r.ok, r.error
    assert r.output == 'hi\t2\t{"a":1}'
    assert r.result == {"n": 1.5, "i": 3, "list": [1, 2, 3], "s": 'q"\n\t\x01', "t": True, "empty": []}


@needs_luajit
def test_syntax_and_runtime_errors_are_reported(live_bridge):
    r = bridge.exec_lua("return 1 +")
    assert not r.ok and r.error.startswith("Lua syntax error")
    r = bridge.exec_lua('print("before") error("boom")')
    assert not r.ok and "boom" in r.error and "stack traceback" in r.error
    assert r.output == "before"
    # The bridge keeps serving after errors.
    assert bridge.exec_lua("return 42").result == 42


@needs_luajit
def test_rp_helpers(live_bridge):
    r = bridge.exec_lua("return {rp.project():GetName(), rp.timeline():GetName(), rp.fps()}")
    assert r.result == ["Test Project", "Main", 24]


@needs_luajit
def test_snippets_run_against_mock_resolve(live_bridge, tmp_path):
    state = bridge.exec_lua(lua.snippet_get_state(include_clips=True, include_markers=True)).result
    assert state["project"] == "Test Project"
    tl = state["current_timeline"]
    assert tl["fps"] == 24 and tl["clip_count"] == 2
    assert tl["clips"][1]["start_seconds"] == 2 and tl["clips"][1]["source_path"] == "/media/b.mov"

    res = bridge.exec_lua(lua.snippet_add_markers([
        {"seconds": 1.5, "color": "red", "name": 'Say "hi"'},
        {"frame": 10},
        {"frame": 10},
    ])).result
    assert res["added"] == 2 and res["skipped_frames"] == [10]
    markers = bridge.exec_lua(lua.snippet_get_state(include_markers=True)).result
    assert [m["frame"] for m in markers["current_timeline"]["markers"]] == [10, 36]
    assert markers["current_timeline"]["markers"][1]["name"] == 'Say "hi"'

    assert bridge.exec_lua(lua.snippet_set_clip_color("teal", 1)).result["colored"] == 2
    assert bridge.exec_lua(lua.snippet_apply_lut_to_clips("/luts/a.cube")).result["applied"] == 2

    bad = bridge.exec_lua(lua.snippet_render_current_timeline(preset="Nope")).result
    assert bad["ok"] is False
    assert bad["available_presets"] == ["H.264 Master", "YouTube - 1080p"]  # a list, no "__flags"
    job = bridge.exec_lua(lua.snippet_render_current_timeline(start=True)).result
    assert job["ok"] and job["job_id"] == "job-1" and job["rendering"] is True

    fcpxml = tmp_path / "cut [v2].fcpxml"
    fcpxml.write_text("<fcpxml/>")
    imp = bridge.exec_lua(lua.snippet_import_timeline(str(fcpxml), "My Cut")).result
    assert imp == {"ok": True, "timeline": "My Cut", "video_clip_count": 1,
                   "start_frame": 86400, "end_frame": 86448}
    missing = bridge.exec_lua(lua.snippet_import_timeline(str(tmp_path / "nope.fcpxml"))).result
    assert missing["ok"] is False

    assert bridge.exec_lua(lua.snippet_open_page("color")).result == {"ok": True, "page": "color"}


_SNIPPET_SAMPLES = {
    "inspect_fusion": {"index": 0},
    "add_markers": {"markers": [{"frame": 1}]},
    "batch_markers": {"frames": [1, 2]},
    "import_timeline": {"path": "/x.fcpxml"},
    "export_timeline": {"out_path": "/x.fcpxml"},
    "apply_lut_to_clips": {"lut_path": "/x.cube"},
    "relink_media": {"folder": "/x"},
    "grade_from_drx": {"drx_path": "/x.drx"},
    "open_page": {"page": "edit"},
    "export_timeline_stills": {"positions": [{"seconds": 1}, {"frame": 3}], "out_dir": "/x"},
    "add_subtitles": {"srt_path": "/x.srt"},
    "checkpoint": {"action": "save", "label": "before cut"},
    "make_format_version": {"aspect": "4:5", "name": "Feed"},
    "manage_timelines": {"action": "rename", "name": "A", "new_name": "B"},
    "edit_markers": {"action": "update", "seconds": [1.5], "color": "red", "note": "n", "new_color": "green"},
    "grade_clips": {"indices": [0], "slope": [1.1, 1, 0.9], "saturation": 1.2, "still_dir": "/x"},
    "insert_fusion_template": {"template_name": "Text+", "kind": "title", "start_seconds": 0},
    "add_title": {"text": "Hi", "start_seconds": 1, "duration_seconds": 7, "position": (0.5, 0.2),
                  "color": (1, 1, 0), "size": 0.1, "font": "Open Sans"},
    "duplicate_title": {"track": 2, "index": 0, "start_seconds": 9, "to_track": 3},
    "import_media": {"paths": ["/x.mov"], "bin": "B-roll/Day 1"},
    "append_clips": {"clips": [{"path": "/x.mov", "duration_seconds": 2, "track": 2, "record_seconds": 1},
                               {"media_pool_id": "id", "media": "audio"}],
                     "new_timeline": "Cut", "new_timeline_fps": 25},
    "remove_clips": {"indices": [0, 2], "names": ["a", "b"], "ripple": True},
    "set_clip_properties": {"indices": [0], "properties": {"Scaling": "fill", "Pan": -200.0,
                                                           "FlipX": True}, "enabled": False,
                            "speed_percent": 50, "ripple": True, "fade_in_seconds": 1},
    "set_transition": {"index": 0, "name": "Push"},
    "clip_effects": {"action": "add", "effect": "Gaussian Blur"},
    "move_clips": {"indices": [0], "start_seconds": 4, "to_track": 2},
    "ripple_shift": {"from_seconds": 4, "by_seconds": -1, "tracks": ["V1", "a2"]},
    "group_clips": {"action": "compound", "clips": ["V1:0", "A1:0"]},
    "clip_takes": {"index": 0, "action": "add", "source": "/x.mov"},
    "mark_in_out": {"action": "set", "start_seconds": 1},
    "manage_renders": {"action": "clear"},
    "grade_versions": {"action": "rename", "name": "a", "new_name": "b"},
    "color_groups": {"action": "assign", "group": "Night"},
    "color_nodes": {"action": "disable", "nodes": [2]},
    "save_grade": {"index": 0, "to": "drx", "out_path": "/x"},
    "set_tracks": {"changes": [{"track_type": "video", "index": 1, "name": "A", "locked": True}],
                   "add": [{"track_type": "audio", "sub_type": "stereo"}]},
}


@needs_luajit
def test_transitions_are_not_counted_or_touched_as_clips(live_bridge):
    assert bridge.exec_lua("return mock.add_transition()").result == 3
    tl = bridge.exec_lua(lua.snippet_get_state(include_clips=True)).result["current_timeline"]
    assert tl["clip_count"] == 2 and tl["transition_count"] == 1
    assert [c["name"] for c in tl["clips"]] == ["A", "B"]
    assert bridge.exec_lua(lua.snippet_set_clip_color("teal", 1)).result["colored"] == 2
    lut = bridge.exec_lua(lua.snippet_apply_lut_to_clips("/luts/a.cube")).result
    assert lut == {"ok": True, "applied": 2, "total": 2, "node_index": 1}
    assert bridge.exec_lua("return mock.project.luts_refreshed").result is True


@needs_luajit
def test_apply_lut_reports_failure_when_resolve_rejects_every_clip(live_bridge):
    bridge.exec_lua("for _, it in ipairs(mock.project:GetCurrentTimeline().tracks.video[1]) do "
                    "it.SetLUT = function() return false end end")
    res = bridge.exec_lua(lua.snippet_apply_lut_to_clips("/elsewhere/a.cube")).result
    assert res["ok"] is False and res["applied"] == 0 and "LUT folder" in res["error"]


@needs_luajit
def test_every_snippet_compiles(tmp_path):
    for s in lua.list_snippets():
        code = lua.render_snippet(s["name"], _SNIPPET_SAMPLES.get(s["name"], {}))
        f = tmp_path / f"{s['name']}.lua"
        f.write_text(code)
        subprocess.run([LUAJIT, "-b", str(f), str(tmp_path / "out")], check=True)


# Globals Resolve's LuaJIT provides; anything else a script reads is a typo or a
# variable that was deleted while a reference to it survived (a bridge once died
# on startup reading a removed MAX_TICKS), which only fails at runtime.
_LUA_BUILTINS = {
    "assert", "collectgarbage", "debug", "dofile", "error", "getmetatable", "io", "ipairs",
    "load", "loadstring", "math", "next", "os", "package", "pairs", "pcall", "print", "rawget",
    "rawset", "require", "select", "setmetatable", "string", "table", "tonumber", "tostring",
    "type", "unpack", "xpcall", "_G", "getfenv", "setfenv",
}
_RESOLVE_GLOBALS = {"resolve", "Resolve", "fusion", "bmd", "app", "rp", "ffi"}


def _globals(luajit_listing: str) -> tuple[set[str], set[str]]:
    reads = set(re.findall(r'\bGGET\b.*?"([^"]+)"', luajit_listing))
    writes = set(re.findall(r'\bGSET\b.*?"([^"]+)"', luajit_listing))
    return reads, writes


def _listing(tmp_path, name: str, code: str) -> str:
    f = tmp_path / f"{name}.lua"
    f.write_text(code)
    return subprocess.run([LUAJIT, "-bl", str(f)], check=True, capture_output=True, text=True).stdout


@needs_luajit
def test_bridge_reads_no_undefined_globals(tmp_path):
    reads, writes = _globals(_listing(tmp_path, "bridge", bridge.render_script()))
    assert reads, "luajit -bl output format changed; the check would pass vacuously"
    assert reads - _LUA_BUILTINS - _RESOLVE_GLOBALS == set()
    # It deliberately sets only these: `print` is swapped while capturing output, and
    # `__rp_console` is what the Console calls in Console mode.
    assert writes <= {"print", "resolve", "rp", "__rp_console"}


@needs_luajit
def test_snippets_read_no_undefined_globals_and_leak_none(tmp_path):
    for s in lua.list_snippets():
        code = lua.render_snippet(s["name"], _SNIPPET_SAMPLES.get(s["name"], {}))
        reads, writes = _globals(_listing(tmp_path, s["name"], code))
        assert reads - _LUA_BUILTINS - _RESOLVE_GLOBALS == set(), s["name"]
        assert writes == set(), s["name"]


@needs_luajit
def test_stale_stop_file_does_not_kill_a_fresh_bridge(tmp_path):
    # A stop request left behind (the previous bridge exited before reading it)
    # must not end the next bridge on its first stop check (every 10 ticks).
    (bridge.bridge_dir() / "stop").write_text("stop", encoding="utf-8")
    proc = start_bridge(tmp_path)
    try:
        time.sleep(3.0)
        assert proc.poll() is None, proc.stdout.read()
        assert bridge.exec_lua("return 7", timeout=10).result == 7
    finally:
        out = stop_bridge(proc)
    assert "stopped (stop requested)" in out


@needs_luajit
def test_newest_bridge_wins(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first = start_bridge(tmp_path / "a")
    second = start_bridge(tmp_path / "b")
    try:
        first.wait(timeout=10)
        assert "another bridge started" in first.stdout.read()
        assert bridge.exec_lua("return 7").result == 7
    finally:
        if first.poll() is None:
            first.kill()
        stop_bridge(second)


@needs_luajit
def test_stop_request_ends_bridge(live_bridge):
    out = stop_bridge(live_bridge)
    assert "stopped (stop requested)" in out
    assert bridge.status().running is False


# ── Regressions from review ────────────────────────────────────────────────


@needs_luajit
def test_cyclic_and_huge_results_do_not_hang_the_bridge(live_bridge):
    r = bridge.exec_lua("local t = {} t.a = t t.b = t return t", timeout=10)
    assert r.ok and r.result == {"a": "<cycle>", "b": "<cycle>"}
    r = bridge.exec_lua("return _G", timeout=10)
    assert r.ok and r.result["_G"] == "<cycle>"
    r = bridge.exec_lua("print(_G) return 1", timeout=10)
    assert r.ok and r.result == 1 and '"_G":"<cycle>"' in r.output
    assert bridge.exec_lua("return 'still alive'").result == "still alive"


@needs_luajit
def test_a_key_whose_tostring_fails_still_encodes(live_bridge):
    r = bridge.exec_lua(
        'local k = setmetatable({}, {__tostring = function() error("bad") end}) return {[k] = 1}')
    assert r.ok and r.result == {"<table>": 1}
    assert bridge.exec_lua("return 2").result == 2


@needs_luajit
def test_error_line_numbers_match_the_callers_code(live_bridge):
    r = bridge.exec_lua("local a = 1\nlocal b = nil\nreturn b.x")
    assert "request:3:" in r.error
    r = bridge.exec_lua("local a = 1\nreturn a +")
    assert "request:2:" in r.error


@needs_luajit
def test_output_is_capped(live_bridge):
    r = bridge.exec_lua('for i = 1, 30000 do print(i, "some clip name here") end return 1')
    assert r.ok and r.result == 1 and r.output_truncated
    assert len(r.output) <= 256 * 1024 + 64 and r.output.endswith("...<output truncated>")
    assert r.output.startswith("1\tsome clip name here\n2\t")
    assert "output_truncated" not in bridge.exec_lua("print(1)").to_dict()


@needs_luajit
def test_long_request_reports_busy_instead_of_not_running(live_bridge):
    with pytest.raises(bridge.BridgeError, match="still running"):
        bridge.exec_lua('os.execute("sleep 14") return 1', timeout=1)
    import time
    time.sleep(9)  # past the normal heartbeat staleness window, request still running
    st = bridge.status()
    assert st.running and st.busy and st.busy_seconds >= 8
    with pytest.raises(bridge.BridgeBusy):
        bridge.exec_lua("return 1", timeout=2)  # its turn does not come in time
    deadline = time.monotonic() + 15
    while bridge.status().busy and time.monotonic() < deadline:
        time.sleep(0.2)
    assert bridge.exec_lua("return 3").result == 3


@needs_luajit
def test_a_busy_older_bridge_does_not_evict_a_newer_one(tmp_path):
    import time
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    old = start_bridge(tmp_path / "a")
    try:
        with pytest.raises(bridge.BridgeError):
            bridge.exec_lua('os.execute("sleep 3") return 1', timeout=0.5)
        new = start_bridge(tmp_path / "b")
        old.wait(timeout=15)
        assert "another bridge started" in old.stdout.read()
        time.sleep(2.5)
        assert new.poll() is None
        assert bridge.exec_lua("return 'new'").result == "new"
    finally:
        if old.poll() is None:
            old.kill()
    stop_bridge(new)


@needs_luajit
def test_two_server_processes_share_one_bridge(live_bridge, tmp_path):
    import os
    import sys
    worker = tmp_path / "worker.py"
    worker.write_text(
        "from resolve_pilot import bridge\n"
        "ok = sum(bridge.exec_lua(f'return {i}', timeout=20).result == i for i in range(10))\n"
        "print(ok)\n"
    )
    procs = [subprocess.Popen([sys.executable, str(worker)], stdout=subprocess.PIPE, text=True,
                              env=os.environ.copy()) for _ in range(2)]
    outs = [p.communicate(timeout=120)[0].strip() for p in procs]
    assert outs == ["10", "10"]


def test_windows_non_ascii_profile_uses_the_short_path(monkeypatch, tmp_path):
    from resolve_pilot import _paths
    from resolve_pilot.bridge import client
    monkeypatch.setattr(client.platform, "system", lambda: "Windows")
    monkeypatch.setattr(client, "home", lambda: tmp_path / "José" / ".resolve-pilot")
    short = tmp_path / "JOSE~1" / "bridge"
    monkeypatch.setattr(_paths, "_windows_short_path", lambda p: short)
    assert client.bridge_dir() == short  # still inside the user's own profile


def test_windows_non_ascii_state_folders_reach_resolve_by_their_short_path(monkeypatch, tmp_path):
    # Stills, exports and .drp backups are written by Resolve itself into state_dir().
    from resolve_pilot import _paths
    monkeypatch.setattr(_paths.platform, "system", lambda: "Windows")
    monkeypatch.setenv("RESOLVE_PILOT_HOME", str(tmp_path / "José" / ".resolve-pilot"))
    monkeypatch.setattr(_paths, "_windows_short_path", lambda p: tmp_path / "JOSE~1" / p.name)
    for name in ("stills", "exports", "backups"):
        assert _paths.state_dir(name) == tmp_path / "JOSE~1" / name


def test_heartbeat_read_mid_replace_on_windows_is_retried(monkeypatch):
    # Windows refuses to open a file while the bridge renames over it (WinError 5).
    from resolve_pilot.bridge import client
    beat = client.bridge_dir() / "heartbeat"
    beat.write_text(f"{time.time():.0f} {client.__version__} tok", encoding="utf-8")
    real, refused = Path.read_text, []

    def read_text(self, *args, **kwargs):
        if self == beat and len(refused) < 2:
            refused.append(self)
            raise PermissionError(13, "Access is denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    st = client.status()
    assert len(refused) == 2 and st.running is True and st.detail.startswith("Bridge is running")


def test_relative_folder_overrides_are_made_absolute(monkeypatch, tmp_path):
    # A workspace MCP config may say ".resolve-pilot"; Resolve would read that against
    # its own working directory.
    from resolve_pilot import _paths, luts
    from resolve_pilot.bridge import client
    monkeypatch.chdir(tmp_path)
    for var in ("RESOLVE_PILOT_HOME", "RESOLVE_PILOT_BRIDGE_DIR", "RESOLVE_PILOT_SCRIPTS_DIR",
                "RESOLVE_PILOT_LUT_DIR"):
        monkeypatch.setenv(var, var.lower())
    cwd = Path.cwd()
    assert _paths.home() == cwd / "resolve_pilot_home"
    assert _paths.state_dir("exports") == cwd / "resolve_pilot_home" / "exports"
    assert client.bridge_dir() == cwd / "resolve_pilot_bridge_dir"
    assert client.scripts_menu_dir() == cwd / "resolve_pilot_scripts_dir"
    assert luts.lut_dirs() == [cwd / "resolve_pilot_lut_dir"]


@needs_luajit
def test_requests_see_rp_and_have_print_captured_in_a_script_environment(live_bridge):
    # Resolve runs the bridge script in its own environment; request chunks must still
    # see the rp helpers and have print() captured (measured on Resolve 20.3).
    r = bridge.exec_lua('print("hi")\nreturn rp.timeline():GetName()')
    assert r.result == "Main" and r.output == "hi"


@needs_luajit
@pytest.mark.parametrize("live_bridge", ["21.1"], indirect=True)
def test_bridge_works_without_io_os_execute_package_or_debug(live_bridge, tmp_path):
    """Resolve 21.1+ Free sandbox: file access falls back to ffi, errors still report."""
    r = bridge.exec_lua('print("hi ş")\nreturn {access = rp.file_access, tl = rp.timeline():GetName()}')
    assert r.result == {"access": "ffi", "tl": "Main"} and r.output == "hi ş"
    state = bridge.exec_lua(lua.snippet_get_state(include_clips=True)).result
    assert state["current_timeline"]["clip_count"] == 2
    r = bridge.exec_lua('error("boom")')
    assert not r.ok and "boom" in r.error  # no debug.traceback here, the message still comes back
    assert bridge.exec_lua("return 42").result == 42


def test_install_gives_a_console_line_and_flags_older_bridge_scripts(tmp_path, monkeypatch):
    from resolve_pilot import mcp_server
    folder = bridge.scripts_menu_dir()
    assert str(folder).startswith(str(tmp_path))  # the autouse fixture keeps tests out of Resolve
    folder.mkdir(parents=True)
    (folder / "resolve_pilot_bridge.lua").write_text("-- old")
    (folder / "AutoCut.lua").write_text("-- unrelated")
    out = mcp_server.setup_bridge("install")
    assert out["installed"] == str(folder / "ResolvePilotBridge.lua")
    assert out["console_command"].startswith("dofile(") and "ResolvePilotBridge.lua" in out["console_command"]
    assert out["other_bridge_scripts"] == ["resolve_pilot_bridge.lua"]


@needs_luajit
def test_timeline_frames_export_stills_and_restore_the_playhead(live_bridge, tmp_path):
    from tests.conftest import FFMPEG
    if not FFMPEG:
        pytest.skip("ffmpeg not installed")
    import json as _json
    from resolve_pilot import mcp_server
    png = tmp_path / "still.png"
    subprocess.run([FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "color=red:s=64x36",
                    "-frames:v", "1", "-y", str(png)], check=True)
    bridge.exec_lua(f"mock.png_path = {lua.lua_string(str(png))}; resolve.page = 'media'")
    pos = mcp_server.TimelinePosition
    result = mcp_server.timeline_frames([pos(seconds=1), pos(frame=30), pos(seconds=99)])
    header = _json.loads(result.content[0].text)
    assert header["channel"] == "bridge" and header["returned"] == 2
    assert [d["index"] for d in header["dropped"]] == [2] and "outside" in header["dropped"][0]["reason"]
    labels = [c.text for c in result.content[1:] if c.type == "text"]
    assert labels[0].startswith("01:00:01:00") and labels[1].startswith("01:00:01:06")
    assert sum(c.type == "image" for c in result.content) == 2
    seen = bridge.exec_lua("return {mock.project.stills, mock.project.current:GetCurrentTimecode(), "
                           "resolve.page}").result
    assert seen == [["01:00:01:00", "01:00:01:06"], "01:00:00:00", "media"]  # restored
    # The mock hands out one picture for every position: said, not passed over.
    assert header["same_picture"] == [[0, 1]] and "very same picture" in header["note"]
    # Resolve exports no still from the Deliver page: the stills are taken on Edit.
    bridge.exec_lua("resolve.page = 'deliver'; mock.project.still_pages = {}")
    assert _json.loads(mcp_server.timeline_frames([pos(seconds=1)]).content[0].text)["returned"] == 1
    assert bridge.exec_lua("return {mock.project.still_pages, resolve.page}").result == [["edit"], "deliver"]


@needs_luajit
def test_render_status_reports_jobs_and_progress(live_bridge):
    from resolve_pilot import mcp_server
    assert mcp_server.render_status()["jobs"] == []
    bridge.exec_lua(lua.snippet_render_current_timeline(start=True))
    out = mcp_server.render_status()
    assert out["rendering"] is True and out["done"] is False
    assert out["jobs"][0]["status"] == "Rendering" and out["jobs"][0]["percent"] == 40
    assert out["jobs"][0]["seconds_left"] == 12


@needs_luajit
def test_failures_explain_a_bridge_started_without_a_project(live_bridge):
    bridge.exec_lua("mock_saved = resolve.GetProjectManager; resolve.GetProjectManager = nil")
    r = bridge.exec_lua(lua.snippet_get_state())
    assert not r.ok and "started while no project was open" in r.error
    bridge.exec_lua("resolve.GetProjectManager = mock_saved")
    assert bridge.exec_lua(lua.snippet_get_state()).ok


_SRT = ("1\n00:00:00,500 --> 00:00:02,000\nMerhaba dünya\n\n"
        "2\n00:00:02,500 --> 00:00:04,000\nİkinci satır\n\n")


@needs_luajit
@pytest.mark.parametrize("live_bridge", [None, "21.1"], indirect=True)
def test_add_subtitles_lands_captions_at_srt_times(live_bridge, tmp_path):
    from resolve_pilot import mcp_server
    srt = tmp_path / "konuşma.srt"
    srt.write_text(_SRT, encoding="utf-8")
    out = mcp_server.add_subtitles(srt_path=str(srt))
    assert out["ok"] and out["channel"] == "bridge" and out["imported"] is True
    assert out["cue_count"] == 2 and out["warnings"] == []
    assert out["first"] == {"start_seconds": 0.5, "end_seconds": 2.0, "text": "Merhaba dünya"}
    # Track 1 now has captions: a second run is refused unless replace=true, and the same
    # file is reused from the media pool instead of being imported again.
    refused = mcp_server.add_subtitles(srt_path=str(srt))
    assert refused["ok"] is False and "already has 2 captions" in refused["error"]
    again = mcp_server.add_subtitles(srt_path=str(srt), replace=True)
    assert again["removed"] == 2 and again["cue_count"] == 2 and again["imported"] is False


@needs_luajit
def test_add_subtitles_on_windows_finds_the_pool_item_whatever_its_case(live_bridge, tmp_path,
                                                                        monkeypatch):
    # Resolve's ImportMedia returns nothing for a file already in the pool, so a missed
    # match used to end in "Resolve could not import".
    from resolve_pilot import mcp_server
    srt = tmp_path / "a.srt"
    srt.write_text(_SRT, encoding="utf-8")
    assert mcp_server.add_subtitles(srt_path=str(srt))["imported"] is True
    with monkeypatch.context() as m:
        m.setattr("os.sep", "\\")
        code = lua.snippet_add_subtitles(str(srt).upper().replace("/", "\\"), replace=True)
    out = bridge.exec_lua(code).result
    assert out["ok"] is True and out["imported"] is False and out["removed"] == 2


@needs_luajit
def test_replace_does_not_append_when_captions_stay(live_bridge, tmp_path):
    from resolve_pilot import mcp_server
    srt = tmp_path / "a.srt"
    srt.write_text(_SRT, encoding="utf-8")
    assert mcp_server.add_subtitles(srt_path=str(srt))["cue_count"] == 2
    bridge.exec_lua("mock.project:GetCurrentTimeline().DeleteClips = function() return false end")
    out = mcp_server.add_subtitles(srt_path=str(srt), replace=True)
    left = bridge.exec_lua("return #(rp.timeline():GetItemListInTrack('subtitle', 1) or {})").result
    assert out["ok"] is False and "could not be cleared" in out["error"]
    assert left == 2


@needs_luajit
def test_render_all_timelines_does_not_queue_a_refused_setup(live_bridge):
    bad_preset = bridge.exec_lua(lua.snippet_render_all_timelines(preset="Nope")).result
    assert bad_preset["ok"] is False and bad_preset["queued"] == 0
    assert "preset" in bad_preset["failed"][0]["error"].lower()
    assert bridge.exec_lua("return #mock.project.render_jobs").result == 0
    assert bridge.exec_lua("return mock.project.rendering == true").result is False

    bridge.exec_lua("mock.project.SetRenderSettings = function() return false end")
    bad_settings = bridge.exec_lua(lua.snippet_render_all_timelines()).result
    assert bad_settings["ok"] is False and bad_settings["queued"] == 0
    assert bridge.exec_lua("return #mock.project.render_jobs").result == 0
    assert bridge.exec_lua("return mock.project.rendering == true").result is False

    bridge.exec_lua("mock.project.SetRenderSettings = nil")
    good = bridge.exec_lua(lua.snippet_render_all_timelines()).result
    assert good["ok"] is True and good["queued"] == 1 and good["failed"] == []
    assert bridge.exec_lua("return mock.project.rendering == true").result is True


@needs_luajit
def test_dump_project_info_reports_no_open_project(live_bridge):
    bridge.exec_lua(
        "resolve.GetProjectManager = function() return { GetCurrentProject = function() return nil end } end"
    )
    result = bridge.exec_lua(lua.snippet_dump_project_info())
    assert result.ok is True
    assert result.result["ok"] is False and "project" in result.result["error"].lower()


@needs_luajit
def test_mock_crashes_like_resolve_on_ranged_subtitle_append(live_bridge, tmp_path):
    # Guards the guard: the mock reproduces the crash, so a snippet that passes a range
    # for a subtitle item fails the tests instead of crashing a user's Resolve.
    srt = tmp_path / "a.srt"
    srt.write_text(_SRT, encoding="utf-8")
    r = bridge.exec_lua(f"local mp = rp.media_pool(); rp.timeline():AddTrack('subtitle'); "
                        f"local it = mp:ImportMedia({{{lua.lua_string(str(srt))}}})[1]; "
                        f"return mp:AppendToTimeline({{{{mediaPoolItem = it, startFrame = 0, endFrame = 10}}}})")
    assert not r.ok and "would crash" in r.error


def test_append_clips_refuses_subtitle_files_before_reaching_resolve():
    with pytest.raises(ValueError, match="use add_subtitles"):
        lua.snippet_append_clips([{"path": "/x/captions.SRT", "in_seconds": 0, "duration_seconds": 2}])


@needs_luajit
def test_add_subtitles_ignores_where_the_playhead_is(live_bridge, tmp_path):
    # Resolve appends subtitles at the playhead; the tool parks it on frame 0 and back.
    from resolve_pilot import mcp_server
    srt = tmp_path / "a.srt"
    srt.write_text(_SRT, encoding="utf-8")
    bridge.exec_lua('rp.timeline():SetCurrentTimecode("01:00:05:00")')
    out = mcp_server.add_subtitles(srt_path=str(srt))
    assert out["first"]["start_seconds"] == 0.5 and out["warnings"] == []
    assert bridge.exec_lua("return rp.timeline():GetCurrentTimecode()").result == "01:00:05:00"


@needs_luajit
@pytest.mark.parametrize("live_bridge", [None, "21.1"], indirect=True)
def test_add_title_overlays_without_touching_the_edit(live_bridge):
    from resolve_pilot import mcp_server
    before = bridge.exec_lua(lua.snippet_get_state(include_clips=True)).result["current_timeline"]["clips"]
    bridge.exec_lua('rp.timeline():SetCurrentTimecode("01:00:02:00")')
    out = mcp_server.add_title("Gün 1", start_seconds=0.5, duration_seconds=7, position=[0.5, 0.15],
                               color=[1, 0.8, 0], size=0.07)
    assert out["ok"] and out["track"] == 2 and out["text_pieces"] == 2  # 7 s > one 5 s Text+
    assert out["start_seconds"] == 0.5 and out["end_seconds"] == 7.5
    assert out["inputs"]["StyledText"] == "Gün 1" and out["inputs"]["Center"] == [0.5, 0.15]
    after = bridge.exec_lua(lua.snippet_get_state(include_clips=True)).result["current_timeline"]["clips"]
    assert after == before  # V1 untouched, though Resolve's own insert would split and ripple it
    state = bridge.exec_lua("local p = rp.project(); local names = {} "
                            "for i = 1, p:GetTimelineCount() do names[i] = p:GetTimelineByIndex(i):GetName() end "
                            "local titles = {} for _, f in ipairs(rp.media_pool():GetRootFolder():GetSubFolderList()) do "
                            "if f:GetName() == 'Titles' then for _, c in ipairs(f:GetClipList()) do "
                            "titles[#titles + 1] = c:GetName() end end end "
                            "return {timelines = names, titles = titles, current = rp.timeline():GetName()}").result
    assert state == {"timelines": ["Main"], "titles": ["Title: Gün 1"], "current": "Main"}  # scratch deleted
    # A second title over the same time goes to the next free track.
    assert mcp_server.add_title("İkinci", start_seconds=1, duration_seconds=2)["track"] == 3


def test_add_title_animations_are_keyed_in_and_faded_out(live_bridge):
    from resolve_pilot import mcp_server
    fps = bridge.exec_lua("return rp.fps()").result

    def keys(out, name):
        return [(round(k["seconds"] * fps), round(k["value"], 4)) for k in out["animation"]["keys"][name]]

    # 7 s is two Text+ pieces: the first carries the way in, the last the fade out.
    out = mcp_server.add_title("Merhaba", start_seconds=0.5, duration_seconds=7, animation="fade")
    last, a = round(7 * fps) - 1, round(0.5 * fps)
    assert out["ok"] and out["animation"]["pieces_animated"] == 2
    assert out["animation"]["in_seconds"] == out["animation"]["out_seconds"] == a / fps
    assert keys(out, "Opacity1") == [(0, 0), (a, 1), (last - a, 1), (last, 0)]
    # slide_up rises 8 % of the frame into the asked position.
    out = mcp_server.add_title("Yukarı", start_seconds=0.5, duration_seconds=2, position=[0.5, 0.15],
                               animation="slide_up")
    assert keys(out, "Center.Y") == [(0, 0.07), (a, 0.15)]
    assert keys(out, "Opacity1")[:2] == [(0, 0), (a, 1)]
    # pop grows from nothing to the asked size.
    out = mcp_server.add_title("Pop", start_seconds=3, duration_seconds=2, size=0.07, animation="pop")
    assert keys(out, "Size") == [(0, 0), (a, 0.07)]
    # typewriter writes on over a time that follows the text's length (0.06 s a letter).
    out = mcp_server.add_title("Yazı makinesi", start_seconds=3, duration_seconds=3, animation="typewriter")
    w = round(0.06 * len("Yazı makinesi") * fps)
    assert keys(out, "End") == [(0, 0), (w, 1)] and keys(out, "Opacity1")[0] == (0, 1)
    # Too short for the asked length: way in and fade out share it, never cross.
    out = mcp_server.add_title("Kısa", start_seconds=6, duration_seconds=0.5, animation="fade",
                               animation_seconds=2)
    short_last = round(0.5 * fps) - 1
    half = short_last // 2
    assert keys(out, "Opacity1") == [(0, 0), (half, 1), (short_last - half, 1), (short_last, 0)]
    # A middle piece is left alone; no animation, no keys.
    out = mcp_server.add_title("Uzun", start_seconds=8, duration_seconds=12, animation="fade")
    assert out["text_pieces"] == 3 and out["animation"]["pieces_animated"] == 2
    assert "animation" not in mcp_server.add_title("Düz", start_seconds=0.5, duration_seconds=1)


def test_add_title_rejects_v1_and_bad_values():
    for kwargs, msg in (({"track": 1}, "track must be 2"), ({"position": (2, 0)}, "position"),
                        ({"color": (1, 1)}, "color"), ({"size": 2}, "size"),
                        ({"style": "Medium"}, "style needs font"), ({"animation": "spin"}, "animation must be"),
                        ({"animation": "fade", "animation_seconds": 9}, "animation_seconds")):
        with pytest.raises(ValueError, match=msg):
            lua.snippet_add_title("x", 0, 1, **kwargs)


@needs_luajit
@pytest.mark.parametrize("live_bridge", [None, "21.1"], indirect=True)
def test_add_title_font_gets_a_style_the_family_has(live_bridge):
    # Text+ keeps its "Semibold" style when only Font changes. Heiti TC has no Semibold,
    # so every render of such a title failed: "Font Not Found: Heiti TC Semibold" (21.1.1).
    from resolve_pilot import mcp_server
    out = mcp_server.add_title("第一天 雪梨", start_seconds=0.5, duration_seconds=2, font="Heiti TC")
    assert out["ok"] and out["inputs"]["StyledText"] == "第一天 雪梨"
    assert out["inputs"]["Font"] == "Heiti TC" and out["inputs"]["Style"] == "Medium"
    out = mcp_server.add_title("W6", start_seconds=3, duration_seconds=1, font="Hiragino Sans", style="W6")
    assert out["ok"] and out["inputs"]["Style"] == "W6"
    # Refused before anything is built: no scratch timeline, no title left behind.
    before = bridge.exec_lua("return rp.project():GetTimelineCount()").result
    out = mcp_server.add_title("x", start_seconds=5, duration_seconds=1, font="Heiti TC", style="Semibold")
    assert out["ok"] is False and out["styles"] == ["Light", "Medium"]
    out = mcp_server.add_title("x", start_seconds=5, duration_seconds=1, font="PingFang TC")
    assert out["ok"] is False and "PingFang TC" in out["error"]
    assert out["similar_fonts"] == ["Heiti TC", "Lantinghei TC"]
    assert bridge.exec_lua("return rp.project():GetTimelineCount()").result == before


@needs_luajit
@pytest.mark.parametrize("live_bridge", [None, "21.1"], indirect=True)
def test_add_title_says_when_the_font_could_not_be_checked(live_bridge):
    # Without a FontManager the font is set as given and Text+ keeps "Semibold": the
    # trap above may still be open, so the title is built but the caller hears it.
    from resolve_pilot import mcp_server
    bridge.exec_lua("fusion.FontManager = nil")
    out = mcp_server.add_title("x", start_seconds=0.5, duration_seconds=1, font="Heiti TC")
    assert out["ok"] and out["inputs"]["Font"] == "Heiti TC" and out["inputs"]["Style"] == "Semibold"
    assert len(out["warnings"]) == 1
    assert "not checked" in out["warnings"][0] and "'Semibold'" in out["warnings"][0]
    out = mcp_server.add_title("y", start_seconds=2, duration_seconds=1)  # no font, nothing to check
    assert out["ok"] and "warnings" not in out


@needs_luajit
@pytest.mark.parametrize("live_bridge", [None, "21.1"], indirect=True)
def test_checkpoint_save_list_restore_and_backup(live_bridge):
    from resolve_pilot import mcp_server
    saved = mcp_server.checkpoint("save", label="before cut")
    assert saved["ok"] and saved["checkpoint"] == "Main · checkpoint before cut"
    assert saved["current"] == "Main" and saved["in_bin"] == "Checkpoints"  # copy did not stay current
    assert mcp_server.checkpoint("save", label="before cut")["ok"] is False  # no silent duplicates
    listed = mcp_server.checkpoint("list")
    assert listed["checkpoints"] == [{"name": "Main · checkpoint before cut", "of": "Main", "label": "before cut"}]
    # Damage the edit, then restore: a fresh copy of the checkpoint becomes current.
    bridge.exec_lua("table.remove(rp.timeline().tracks.video[1], 1)")
    restored = mcp_server.checkpoint("restore", name="Main · checkpoint before cut")
    assert restored["ok"] and restored["current"] == "Main (restored)"
    clips = bridge.exec_lua(lua.snippet_get_state(include_clips=True)).result["current_timeline"]["clips"]
    assert [c["name"] for c in clips] == ["A", "B"]
    # A checkpoint of the restored copy is named after the original timeline, not nested.
    assert mcp_server.checkpoint("save", label="v2")["checkpoint"] == "Main (restored) · checkpoint v2"
    backup = mcp_server.checkpoint("export_project")
    assert backup["ok"] and backup["size_bytes"] > 0 and backup["path"].endswith(".drp")


@needs_luajit
def test_grade_clips_sets_cdl_copies_grades_and_reports_no_visible_change(live_bridge, tmp_path):
    from tests.conftest import FFMPEG
    if not FFMPEG:
        pytest.skip("ffmpeg not installed")
    from resolve_pilot import mcp_server
    png = tmp_path / "s.png"
    subprocess.run([FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "color=gray:s=16x16",
                    "-frames:v", "1", "-y", str(png)], check=True)
    bridge.exec_lua(f"mock.png_path = {lua.lua_string(str(png))}")
    out = mcp_server.grade_clips(indices=[0], slope=[1.1, 1, 0.9], saturation=1.2)
    assert out["ok"] and out["applied"] == 1
    assert out["cdl"] == {"NodeIndex": "1", "Slope": "1.1 1 0.9", "Offset": "0 0 0", "Power": "1 1 1",
                          "Saturation": "1.2"}
    row = out["clips"][0]
    # The mock exports the same still before and after, like a grade that changed nothing.
    assert row["visible_change"] is False and "warning" in out and "before" not in row
    assert mcp_server.grade_clips(indices=[1], copy_from=0, verify=False)["applied"] == 1
    cdls = bridge.exec_lua("local v = rp.timeline().tracks.video[1] return {v[1].cdl.Slope, v[2].cdl.Slope}").result
    assert cdls == ["1.1 1 0.9", "1.1 1 0.9"]
    with pytest.raises(ValueError, match="slope"):
        lua.snippet_grade_clips(slope=[9, 1, 1])


@needs_luajit
def test_grade_clips_verify_and_studio_stills_switch_off_deliver_page(live_bridge, tmp_path, monkeypatch):
    from tests.conftest import FFMPEG
    if not FFMPEG:
        pytest.skip("ffmpeg not installed")
    from pathlib import Path
    from resolve_pilot import mcp_server
    from resolve_pilot.studio_api import actions

    png = tmp_path / "s.png"
    subprocess.run([FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "color=gray:s=16x16",
                    "-frames:v", "1", "-y", str(png)], check=True)
    bridge.exec_lua(f"mock.png_path = {lua.lua_string(str(png))}; resolve.page = 'deliver'; mock.project.still_pages = {{}}")
    out = mcp_server.grade_clips(indices=[0], slope=[1.1, 1, 0.9], verify=True)
    assert out["ok"] and out["clips"][0]["visible_change"] is False
    seen = bridge.exec_lua("return {mock.project.still_pages, resolve.page}").result
    assert seen == [["edit", "edit"], "deliver"]

    class _FakeResolve:
        page = "deliver"

        def GetCurrentPage(self):
            return self.page

        def OpenPage(self, p):
            self.page = p
            return True

    class _FakeTimeline:
        def GetName(self): return "Main"
        def GetSetting(self, k): return "24" if k == "timelineFrameRate" else "0"
        def GetStartFrame(self): return 0
        def GetEndFrame(self): return 48
        def GetCurrentTimecode(self): return "00:00:00:00"
        def SetCurrentTimecode(self, tc): return True

    fake_resolve = _FakeResolve()
    fake_tl = _FakeTimeline()

    class _FakeProject:
        def GetSetting(self, k): return "24"
        def ExportCurrentFrameAsStill(self, p):
            if fake_resolve.page == "deliver":
                return False
            Path(p).write_bytes(png.read_bytes())
            return True

    monkeypatch.setattr(actions, "get_resolve", lambda: fake_resolve)
    monkeypatch.setattr(actions, "_current_project", lambda: _FakeProject())
    monkeypatch.setattr(actions, "_current_timeline", lambda: fake_tl)
    st = actions.export_timeline_stills([{"seconds": 0.5}], str(tmp_path))
    assert st["stills"][0]["ok"] is True
    assert fake_resolve.page == "deliver"


@needs_luajit
@pytest.mark.parametrize("live_bridge", [None, "21.1"], indirect=True)
def test_vertical_version_and_custom_render(live_bridge):
    from resolve_pilot import mcp_server
    v = mcp_server.make_format_version("9:16")
    assert v["ok"] and v["timeline"] == "Main 9x16" and v["current"] == "Main 9x16"
    assert v["actual"] == {"width": 1080, "height": 1920, "behavior": "scaleToCrop"}
    assert mcp_server.make_format_version("9:16", name="Main 9x16")["ok"] is False  # name clash
    job = mcp_server.queue_render(preset=None, format="MP4", codec="H.264", width=1080, height=1920,
                                  start_seconds=1, end_seconds=3, custom_name="short")
    assert job["ok"] and job["settings"]["width"] == 1080 and job["settings"]["height"] == 1920
    assert job["settings"]["start_seconds"] == 1 and job["settings"]["end_seconds"] == 3
    assert job["settings"]["format"] == "MP4" and job["settings"]["output"].endswith("short.mp4")
    bad = mcp_server.queue_render(preset=None, format="mp4", codec="Nope")
    assert bad["ok"] is False and bad["available_codecs"] == ["H264", "H265"]
    with pytest.raises(ValueError, match="together"):
        lua.snippet_render_current_timeline(format="mp4")


@needs_luajit
def test_manage_timelines_and_edit_markers(live_bridge):
    from resolve_pilot import mcp_server
    listed = mcp_server.manage_timelines("list")
    assert [t["name"] for t in listed["timelines"]] == ["Main"] and listed["timelines"][0]["current"] is True
    dup = mcp_server.manage_timelines("duplicate", name="Main", new_name="Alt")
    assert dup["ok"] and dup["current"] == "Main"  # DuplicateTimeline switched; we switched back
    assert mcp_server.manage_timelines("rename", name="Alt", new_name="Main")["ok"] is False  # clash
    assert mcp_server.manage_timelines("rename", name="Alt", new_name="Alt 2")["name"] == "Alt 2"
    assert mcp_server.manage_timelines("open", name="Alt 2")["current"] == "Alt 2"
    mcp_server.manage_timelines("open", name="Main")

    lua_rows = [{"seconds": 1, "color": "Red", "name": "a"}, {"seconds": 2, "color": "Blue", "name": "b"},
                {"seconds": 3, "color": "Red", "name": "c"}]
    bridge.exec_lua(lua.snippet_add_markers(lua.normalize_markers(lua_rows)))
    assert mcp_server.edit_markers("list", color="Red")["count"] == 2
    upd = mcp_server.edit_markers("update", seconds=[2], note="check audio", new_color="Green")
    assert upd["ok"] and upd["changed"] == 1
    after = mcp_server.edit_markers("list", seconds=[2])["markers"][0]
    assert after["color"] == "Green" and after["note"] == "check audio" and after["name"] == "b"
    gone = mcp_server.edit_markers("delete", color="Red")
    assert gone["changed"] == 2 and gone["markers_left"] == 1
    with pytest.raises(ValueError, match="needs frames"):
        mcp_server.edit_markers("delete")


@needs_luajit
def test_back_to_back_requests_never_see_a_stale_busy_flag(live_bridge):
    # The bridge used to write the reply before clearing "busy", so a client sending its
    # next request right away could get BridgeBusy for a finished request.
    for i in range(40):
        assert bridge.exec_lua(f"return {i}").result == i


def test_windows_without_short_names_refuses_instead_of_sharing(monkeypatch, tmp_path):
    from resolve_pilot import _paths
    from resolve_pilot.bridge import client
    monkeypatch.setattr(client.platform, "system", lambda: "Windows")
    monkeypatch.setattr(client, "home", lambda: tmp_path / "José" / ".resolve-pilot")
    monkeypatch.setattr(_paths, "_windows_short_path", lambda p: None)
    with pytest.raises(bridge.BridgeError, match="RESOLVE_PILOT_BRIDGE_DIR"):
        client.render_script()


@needs_luajit
@pytest.mark.parametrize("code", [
    'type = "Video" return {a = 1}',
    "table = {} return {a = 1}",
    "tostring = nil return {a = 1}",
    "pairs, ipairs = nil, nil return {a = 1}",
    "os = nil string = nil return {a = 1}",
])
def test_request_globals_cannot_break_the_bridge(live_bridge, code):
    r = bridge.exec_lua(code)
    assert r.ok and r.result == {"a": 1}
    assert bridge.exec_lua("return {b = 2}").result == {"b": 2}
    assert bridge.status().running


@needs_luajit
def test_request_globals_persist_without_touching_resolves_globals(live_bridge):
    bridge.exec_lua('clip_kind = "Video" type = "Video"')
    assert bridge.exec_lua("return clip_kind").result == "Video"
    # The real globals (shared with Resolve's other scripts) are untouched.
    real = bridge.exec_lua('return {leaked = rawget(_G, "clip_kind") ~= nil, t = _G.type(1)}').result
    assert real == {"leaked": False, "t": "number"}
    bridge.exec_lua("type = nil")
    assert bridge.exec_lua("return type(1)").result == "number"


@needs_luajit
def test_error_object_with_a_failing_tostring(live_bridge):
    r = bridge.exec_lua(
        "local bad; bad = setmetatable({}, {__tostring = function() error(bad) end}) error(bad)")
    assert r.ok is False
    st = bridge.status()
    assert st.running and not st.busy
    assert bridge.exec_lua("return 1").result == 1


@needs_luajit
def test_output_stays_a_prefix(live_bridge):
    r = bridge.exec_lua('print("a") print(string.rep("x", 300000)) print("b") return 1')
    assert r.output.startswith("a\nxxx") and r.output.endswith("...<output truncated>")
    assert "\nb" not in r.output


@needs_luajit
def test_result_size_is_capped(live_bridge):
    r = bridge.exec_lua(
        'local s = string.rep("x", 1024 * 1024) local t = {} for i = 1, 300 do t[i] = s end return t',
        timeout=20)
    assert r.ok and r.result_truncated and r.elapsed_seconds < 10
    assert len(json.dumps(r.result)) < 6 * 1024 * 1024


@needs_luajit
def test_waiting_behind_another_request_reports_busy(live_bridge):
    import threading
    first = {}
    t = threading.Thread(target=lambda: first.setdefault(
        "r", bridge.exec_lua('os.execute("sleep 3") return 1', timeout=20)))
    t.start()
    time.sleep(0.3)
    began = time.monotonic()
    with pytest.raises(bridge.BridgeBusy):
        bridge.exec_lua("return 2", timeout=1.5)
    assert time.monotonic() - began < 2.5
    assert bridge.exec_lua("return 3", timeout=30).result == 3  # waits its turn, then runs
    t.join()
    assert first["r"].result == 1


@needs_luajit
def test_waiting_for_a_turn_and_running_share_one_deadline(live_bridge):
    # The wait for the turn used to be followed by a fresh, full timeout to run, so a
    # call could take twice its timeout and outlive a 60 s client tool timeout.
    import threading
    t = threading.Thread(target=lambda: bridge.exec_lua('os.execute("sleep 1") return 1', timeout=20))
    t.start()
    time.sleep(0.2)
    began = time.monotonic()
    with pytest.raises(bridge.BridgeError):
        bridge.exec_lua('os.execute("sleep 3") return 2', timeout=2.4)
    assert time.monotonic() - began < 2.9
    t.join()
    deadline = time.monotonic() + 10
    while bridge.status().busy and time.monotonic() < deadline:
        time.sleep(0.2)


@needs_luajit
def test_a_bridge_that_dies_mid_request_is_reported_gone(tmp_path):
    proc = start_bridge(tmp_path)
    with pytest.raises(bridge.BridgeError):
        bridge.exec_lua('os.execute("sleep 30") return 1', timeout=1)
    assert bridge.status().busy
    proc.kill()
    proc.wait()
    st = bridge.status()
    assert not st.running and "gone" in st.detail
    with pytest.raises(bridge.BridgeNotRunning):
        bridge.exec_lua("return 1")


def _heartbeat(text: str) -> None:
    d = bridge.bridge_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "heartbeat").write_text(text, encoding="utf-8")


def test_heartbeat_formats_and_a_pid_this_server_cannot_see(monkeypatch):
    from resolve_pilot.bridge import client
    now = int(time.time())
    _heartbeat(f"{now} 0.2.0 tok-old busy {now - 5}")  # 0.2.0 bridges: no pid
    st = bridge.status()
    assert st.running and st.busy
    # A pid this server has seen alive and now looks dead: Resolve is gone.
    monkeypatch.setattr(client, "_pid_alive", lambda pid: True)
    _heartbeat(f"{now} 0.2.0 tok-crash busy {now - 5} pid=4242")
    assert bridge.status().running
    monkeypatch.setattr(client, "_pid_alive", lambda pid: False)
    st = bridge.status()
    assert not st.running and "gone" in st.detail
    with pytest.raises(bridge.BridgeNotRunning):
        bridge.exec_lua("return 1", timeout=0.3)
    # Resolve in another PID namespace (Flatpak, container): its pid always looks dead.
    # A server that first sees it mid-request (another client's) must not call it gone ...
    _heartbeat(f"{now} 0.2.0 tok-ns busy {now - 5} pid=4242")
    st = bridge.status()
    assert st.running and st.busy
    # ... nor once it is idle again: the fresh heartbeat counts.
    _heartbeat(f"{now} 0.2.0 tok-ns pid=4242")
    assert bridge.status().running


def test_a_request_running_past_the_ceiling_is_reported_as_possibly_stuck(monkeypatch):
    from resolve_pilot.bridge import client
    now = int(time.time())
    monkeypatch.setattr(client, "_pid_alive", lambda pid: True)
    _heartbeat(f"{now} 0.2.0 tok-loop busy {now - 1000} pid=1")
    st = bridge.status()
    assert st.running and st.busy and "stuck" in st.detail and "Workspace > Scripts" in st.detail
    with pytest.raises(bridge.BridgeBusy, match="takes over"):
        bridge.exec_lua("return 1", timeout=0.3)
    _heartbeat(f"{now} 0.2.0 tok-nopid busy {now - 1000}")  # no pid: presumed dead, as before
    st = bridge.status()
    assert not st.running and "died" in st.detail


@needs_luajit
def test_busy_heartbeat_keeps_the_old_layout_and_ends_with_the_pid(live_bridge):
    import threading
    t = threading.Thread(target=lambda: bridge.exec_lua('os.execute("sleep 1.5") return 1', timeout=10))
    t.start()
    time.sleep(0.7)
    fields = (bridge.bridge_dir() / "heartbeat").read_text(encoding="utf-8").split()
    t.join()
    # Readers before the pid field look for "busy" right after the token.
    assert fields[3] == "busy" and fields[-1] == f"pid={live_bridge.pid}"


@needs_luajit
def test_a_request_that_waited_its_turn_still_gets_at_least_half_its_timeout(live_bridge):
    import threading
    first = {}
    t = threading.Thread(target=lambda: first.setdefault(
        "r", bridge.exec_lua('os.execute("sleep 1.5") return 1', timeout=20)))
    t.start()
    time.sleep(0.3)
    # Waits ~1.2 s for its turn (at most half of its 4.5 s), then has the rest (>= 2.25 s) to run.
    r = bridge.exec_lua('os.execute("sleep 2") return 2', timeout=4.5)
    t.join()
    assert r.result == 2 and first["r"].result == 1



@needs_luajit
@pytest.mark.parametrize("gone", [
    "resolve.GetProjectManager = nil",                                             # as measured on 20.3
    'resolve.GetProjectManager = nil setmetatable(resolve, {__index = function() error("dead object") end})',
])
def test_the_bridge_stops_when_resolve_is_gone(live_bridge, gone):
    # What a bridge sees after Resolve quits (measured on 20.3): the object is still there,
    # its methods are not. It used to go on beating, and the server called it running.
    assert bridge.status().running is True
    bridge.exec_lua(gone)
    out = live_bridge.communicate(timeout=20)[0]
    assert "[bridge] stopped (Resolve quit)." in out
    status = bridge.status()
    assert status.running is False and status.heartbeat_age_seconds is None    # the heartbeat is taken away


@needs_luajit
def test_a_bridge_started_without_a_working_resolve_keeps_waiting(tmp_path):
    # Started from the Project Manager the object can be useless at first (measured on 20.3);
    # that is a bridge waiting for a project, not one whose Resolve quit.
    from tests.conftest import MOCK_RESOLVE
    script, runner = tmp_path / "bridge.lua", tmp_path / "runner.lua"
    script.write_text(bridge.render_script(idle_minutes=1), encoding="utf-8")
    runner.write_text(f"dofile({lua.lua_string(str(MOCK_RESOLVE))})\nresolve.GetProjectManager = nil\n"
                      f"local chunk = assert(loadfile({lua.lua_string(str(script))}))\n"
                      "setfenv(chunk, setmetatable({}, {__index = _G}))\nchunk()\n", encoding="utf-8")
    proc = subprocess.Popen([LUAJIT, str(runner)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + 30
        while not bridge.status().running and time.monotonic() < deadline:
            time.sleep(0.05)
        # The check runs with every heartbeat: wait for two more beats (or the bridge's end).
        beat, seen = bridge.bridge_dir() / "heartbeat", set()
        while len(seen) < 3 and proc.poll() is None and time.monotonic() < deadline:
            try:
                seen.add(beat.read_text())
            except OSError:
                pass
            time.sleep(0.1)
        assert len(seen) == 3 and proc.poll() is None and bridge.status().running is True
    finally:
        out = stop_bridge(proc)
    assert "stopped (stop requested)" in out and "Resolve quit" not in out


@needs_luajit
def test_a_reply_windows_will_not_let_the_bridge_rename_still_arrives(tmp_path):
    # On Windows the rename onto response.json fails while the host or antivirus holds
    # the file open. The bridge has already reported idle by then, so a dropped reply left
    # the host waiting out its whole timeout and the agent re-running a finished edit.
    from tests.conftest import MOCK_RESOLVE
    script, runner = tmp_path / "bridge.lua", tmp_path / "runner.lua"
    script.write_text(bridge.render_script(idle_minutes=1), encoding="utf-8")
    runner.write_text(
        f"dofile({lua.lua_string(str(MOCK_RESOLVE))})\n"
        "local real, refused = os.rename, 0\n"
        "os.rename = function(a, b)\n"
        "  if b:match('response%.json$') and refused < 12 then\n"
        "    refused = refused + 1\n"
        "    return nil, b .. ': Permission denied', 13\n"
        "  end\n"
        "  return real(a, b)\n"
        "end\n"
        f"local chunk = assert(loadfile({lua.lua_string(str(script))}))\n"
        "setfenv(chunk, setmetatable({}, {__index = _G}))\nchunk()\n", encoding="utf-8")
    proc = subprocess.Popen([LUAJIT, str(runner)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.monotonic() + 10
        while not bridge.status().running and time.monotonic() < deadline:
            time.sleep(0.05)
        assert bridge.exec_lua("return 7", timeout=10).result == 7
        assert bridge.exec_lua("return 8", timeout=10).result == 8
        assert not (bridge.bridge_dir() / "response.json.tmp").exists()
    finally:
        stop_bridge(proc)
