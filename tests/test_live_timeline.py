"""Live timeline building: import_media, append_clips, remove_clips.

The real snippets run inside the real bridge (LuaJIT) against tests/lua/mock_resolve.lua,
whose media pool models the measured quirks: ImportMedia takes plain path strings,
AppendToTimeline's endFrame is exclusive and counts source frames at the source's fps.
The Studio twins run against a small Python fake and must answer in the same shape.
"""
from __future__ import annotations

import pytest

from resolve_pilot import bridge, control, mcp_server
from resolve_pilot.lua_snippets import library as lua
from resolve_pilot.studio_api import actions
from tests.conftest import needs_luajit


@pytest.fixture
def no_studio(monkeypatch):
    monkeypatch.setattr(control, "studio_status", lambda refresh=False: (False, "Free edition"))


@pytest.fixture
def files(tmp_path):
    out = {}
    for name in ("a.mov", "b.mov", "music.wav", "c d [x].mov"):
        p = tmp_path / name
        p.write_bytes(b"x")
        out[name] = str(p.resolve())
    return out


def _mock_media(info: dict[str, dict]) -> None:
    rows = ", ".join(f"[{lua.lua_string(k)}] = {lua.to_lua(v)}" for k, v in info.items())
    bridge.exec_lua(f"mock.media_info = {{{rows}}}")


def test_clip_specs_are_validated():
    with pytest.raises(ValueError, match="exactly one"):
        lua.normalize_clips([{"in_seconds": 1}])
    with pytest.raises(ValueError, match="not both"):
        lua.normalize_clips([{"path": "/a", "out_seconds": 2, "duration_seconds": 1}])
    with pytest.raises(ValueError, match="after in_seconds"):
        lua.normalize_clips([{"path": "/a", "in_seconds": 3, "duration_seconds": 0}])
    row = lua.normalize_clips([{"path": "/a", "in_seconds": 1, "duration_seconds": 2, "media": "Video"}])[0]
    assert row == {"index": 0, "media": "video", "path": "/a", "in_seconds": 1.0, "out_seconds": 3.0}
    assert lua.normalize_bin(" B-roll / Day 1/ ") == "B-roll/Day 1"
    with pytest.raises(ValueError):
        lua.normalize_bin("//")
    with pytest.raises(ValueError, match="not both"):
        lua.snippet_append_clips([], timeline="A", new_timeline="B")
    with pytest.raises(ValueError, match="empty"):
        lua.snippet_append_clips([])


def test_tools_reject_missing_files_before_touching_resolve(tmp_path, no_studio):
    with pytest.raises(FileNotFoundError):
        mcp_server.import_media([str(tmp_path / "nope.mov")])
    with pytest.raises(FileNotFoundError):
        mcp_server.append_clips([mcp_server.ClipIn(source=str(tmp_path / "nope.mov"))])


def test_manual_channel_hands_back_lua(files, no_studio):
    out = mcp_server.append_clips([mcp_server.ClipIn(source=files["a.mov"], duration_seconds=2)],
                                  new_timeline="Cut 2")
    assert out["channel"] == "manual" and "AppendToTimeline" in out["lua_code"]


@needs_luajit
def test_import_media_into_a_new_bin_reuses_files_already_there(live_bridge, files, no_studio):
    out = mcp_server.import_media([files["a.mov"], files["c d [x].mov"]], bin="B-roll/Day 1")
    assert out["ok"] and out["channel"] == "bridge"
    assert out["bin"] == "Day 1" and out["bins_created"] == ["B-roll", "Day 1"]
    assert out["imported"] == 2 and out["reused"] == 0
    a = out["items"][0]
    assert a["name"] == "a.mov" and a["media_pool_id"] and a["already_in_pool"] is False
    assert a["in_bin"] is True and a["fps"] == 25 and a["frames"] == 250

    again = mcp_server.import_media([files["a.mov"], files["b.mov"]], bin="B-roll/Day 1")
    assert again["bins_created"] == [] and again["imported"] == 1 and again["reused"] == 1
    assert again["items"][0]["already_in_pool"] is True
    assert again["items"][0]["media_pool_id"] == a["media_pool_id"]
    seen = bridge.exec_lua("local mp = mock.project.pool return {imports = mock.project.imports, "
                           "current = mp:GetCurrentFolder():GetName(), bins = #mp:GetRootFolder().subs}").result
    assert seen == {"imports": 3, "current": "Master", "bins": 1}  # current bin restored, no duplicate bin


@needs_luajit
def test_import_media_reports_files_resolve_rejects(live_bridge, files, no_studio):
    # The file exists for the server but Resolve cannot read it.
    bridge.exec_lua("local orig = mock.project.pool.ImportMedia "
                    "mock.project.pool.ImportMedia = function(self, l) "
                    "  if l[1]:find('b.mov', 1, true) then return {} end return orig(self, l) end")
    out = mcp_server.import_media([files["a.mov"], files["b.mov"]])
    assert out["ok"] is False and out["failed"] == 1 and out["imported"] == 1
    assert out["items"][1]["ok"] is False and "imported nothing" in out["items"][1]["error"]


@needs_luajit
def test_append_converts_source_seconds_with_the_source_fps(live_bridge, files, no_studio):
    _mock_media({files["a.mov"]: {"fps": 50, "frames": 500}})
    clip = mcp_server.ClipIn
    out = mcp_server.append_clips([
        clip(source=files["a.mov"], in_seconds=1, duration_seconds=2),
        clip(source=files["b.mov"], in_seconds=0.5, out_seconds=1.5, media="video"),
    ])
    assert out["ok"] and out["appended"] == 2, out
    assert out["timeline"]["name"] == "Main" and out["timeline"]["created"] is False
    first = out["clips"][0]
    # 50 fps source: 1 s -> frame 50, 3 s -> frame 150 (exclusive).
    assert first["requested"]["source_start_frame"] == 50 and first["requested"]["source_end_frame"] == 150
    assert first["imported"] is True and "warnings" not in first
    tracks = sorted(i["track"] for i in first["items"])
    assert tracks == ["audio 1", "video 1"]
    video = next(i for i in first["items"] if i["track"] == "video 1")
    # Appended after A (2 s) and B (3 s) on V1; 2 s at 24 fps = 48 frames.
    assert video["start_seconds"] == 5 and video["duration_frames"] == 48 and video["source_in_frame"] == 50
    second = out["clips"][1]
    assert [i["track"] for i in second["items"]] == ["video 1"]  # video only
    assert second["requested"]["source_start_frame"] == 13 and second["items"][0]["duration_seconds"] == 1
    # Read back through get_resolve_state as the agent would.
    state = bridge.exec_lua(lua.snippet_get_state(include_clips=True)).result["current_timeline"]
    assert [c["name"] for c in state["clips"]] == ["A", "B", "a.mov", "b.mov"]


@needs_luajit
def test_append_to_a_new_timeline_on_v2_at_a_record_position(live_bridge, files, no_studio):
    clip = mcp_server.ClipIn
    out = mcp_server.append_clips(
        [clip(source=files["a.mov"], duration_seconds=1, track=2, media="video", record_seconds=3)],
        new_timeline="Cut 2", new_timeline_fps=25)
    assert out["ok"], out
    tl = out["timeline"]
    assert tl["name"] == "Cut 2" and tl["created"] is True and tl["fps"] == 25 and tl["fps_applied"] is True
    assert out["tracks_added"] == ["video 2"]
    item = out["clips"][0]["items"][0]
    assert item["track"] == "video 2" and item["start_seconds"] == 3 and item["duration_frames"] == 25
    current = bridge.exec_lua("return mock.project:GetCurrentTimeline():GetName()").result
    assert current == "Cut 2"  # made current even though the mock's CreateEmptyTimeline does not

    # Resolve 21.2.0 Free refuses a fractional timelineFrameRate and leaves the project
    # rate. Reporting success and appending anyway puts the clip on the wrong rate.
    bridge.exec_lua("mock.reject_fractional_frame_rate = true")
    refused = mcp_server.append_clips(
        [clip(source=files["a.mov"], duration_seconds=1, media="video")],
        new_timeline="NTSC", new_timeline_fps=23.976)
    assert refused["ok"] is False, refused
    assert refused["appended"] == 0 and "Nothing was appended" in refused["error"]
    assert "23.976" in refused["error"] and "24" in refused["error"]
    assert refused["timeline"]["created"] is True and refused["timeline"]["fps_applied"] is False
    assert refused["timeline"]["requested_fps"] == pytest.approx(23.976)
    assert refused["timeline"]["fps"] == 24
    left = bridge.exec_lua(
        "local t for i = 1, mock.project:GetTimelineCount() do "
        "local x = mock.project:GetTimelineByIndex(i) "
        "if x:GetName() == 'NTSC' then t = x end end "
        "return {endf = t:GetEndFrame(), start = t:GetStartFrame(), "
        "current = mock.project:GetCurrentTimeline():GetName()}").result
    assert left["endf"] == left["start"] and left["current"] == "Cut 2"
    bridge.exec_lua("mock.reject_fractional_frame_rate = false")

    clash = mcp_server.append_clips(new_timeline="Cut 2")
    assert clash["ok"] is False and "already exists" in clash["error"]
    empty = mcp_server.append_clips(new_timeline="Empty")
    assert empty["ok"] and empty["appended"] == 0 and empty["timeline"]["created"] is True

    # By name, and by media pool id (no second import).
    pool_id = out["clips"][0]["source"]["media_pool_id"]
    more = mcp_server.append_clips([clip(media_pool_id=pool_id, duration_seconds=0.4, media="video")],
                                   timeline="Cut 2")
    assert more["ok"] and more["clips"][0]["items"][0]["start_seconds"] == 0  # V1 of Cut 2 was empty
    assert "imported" not in more["clips"][0]
    assert bridge.exec_lua("return mock.project.imports").result == 1


@needs_luajit
def test_append_reports_what_resolve_did_differently(live_bridge, files, no_studio):
    _mock_media({files["a.mov"]: {"fps": 24, "frames": 48}})
    # A Resolve that treats endFrame as inclusive: one frame longer than asked.
    bridge.exec_lua("local orig = mock.project.pool.AppendToTimeline "
                    "mock.project.pool.AppendToTimeline = function(self, infos) "
                    "  local out = orig(self, infos) for _, it in ipairs(out) do it.dur = it.dur + 1 end "
                    "  return out end")
    out = mcp_server.append_clips([mcp_server.ClipIn(source=files["a.mov"], in_seconds=1, out_seconds=9,
                                                     media="video")])
    row = out["clips"][0]
    assert out["ok"] and row["requested"]["source_end_frame"] == 48
    assert any("past the end of the source" in w for w in row["warnings"])
    assert any("landed with 25 frames, expected 24" in w for w in row["warnings"])


@needs_luajit
def test_append_failures_are_per_clip(live_bridge, files, no_studio):
    out = mcp_server.append_clips([
        mcp_server.ClipIn(media_pool_id="nope"),
        mcp_server.ClipIn(source=files["a.mov"], in_seconds=20, duration_seconds=1),  # past the end
        mcp_server.ClipIn(source=files["b.mov"], duration_seconds=1),
    ])
    assert out["ok"] is False and out["appended"] == 1 and out["failed"] == 2
    assert "No media pool item" in out["clips"][0]["error"]
    assert "empty range" in out["clips"][1]["error"]
    assert out["clips"][2]["ok"] is True
    missing = mcp_server.append_clips([mcp_server.ClipIn(source=files["a.mov"])], timeline="Nope")
    assert missing["ok"] is False and "No timeline named" in missing["error"]


@needs_luajit
def test_remove_clips_checks_names_and_ripples(live_bridge, no_studio):
    bridge.exec_lua("resolve.page = 'color'")
    stale = mcp_server.remove_clips([0], names=["B"])
    assert stale["ok"] is False and "Nothing was deleted" in stale["error"]
    with_gap = mcp_server.remove_clips([5])
    assert with_gap["ok"] is False and "does not exist" in with_gap["error"]

    out = mcp_server.remove_clips([0], names=["A"], ripple=True)
    assert out["ok"] and out["deleted"] == 1 and out["clips_after"] == 1
    assert out["removed"] == [{"index": 0, "name": "A", "start_seconds": 0, "end_seconds": 2}]
    assert out["timeline_duration_seconds"] == 3  # B moved to the start
    assert bridge.exec_lua("return resolve.page").result == "color"  # page restored


@needs_luajit
def test_remove_clips_reports_a_refused_delete(live_bridge, no_studio):
    bridge.exec_lua("mock.project:GetCurrentTimeline().DeleteClips = function() return false end")
    out = mcp_server.remove_clips([1])
    assert out["ok"] is False and out["deleted"] == 0 and "DeleteClips returned false" in out["error"]


@needs_luajit
@pytest.mark.parametrize("live_bridge", ["21.1"], indirect=True)
def test_live_timeline_in_the_21_1_sandbox(live_bridge, files, no_studio):
    imp = mcp_server.import_media([files["music.wav"]], bin="Music")
    assert imp["ok"] and imp["items"][0]["name"] == "music.wav"
    out = mcp_server.append_clips([mcp_server.ClipIn(media_pool_id=imp["items"][0]["media_pool_id"],
                                                     duration_seconds=2, media="audio", track=2)])
    assert out["ok"], out
    assert out["tracks_added"] == ["audio 2"] and out["clips"][0]["items"][0]["track"] == "audio 2"
    assert mcp_server.remove_clips([0], track_type="audio", track_index=2, names=["music.wav"])["ok"]


# ── Studio twins: same shapes against a Python fake ───────────────────────────


class _Mpi:
    def __init__(self, path, n):
        self.path, self.id = path, f"id-{n}"

    def GetName(self):
        return self.path.rsplit("/", 1)[-1]

    def GetUniqueId(self):
        return self.id

    def GetClipProperty(self, key):
        return {"File Path": self.path, "FPS": "25", "Frames": "250"}.get(key)


class _Folder:
    def __init__(self, name):
        self.name, self.clips, self.subs = name, [], []

    def GetName(self):
        return self.name

    def GetClipList(self):
        return list(self.clips)

    def GetSubFolderList(self):
        return list(self.subs)


class _Item:
    def __init__(self, name, start, dur, kind, index, left=0):
        self.name, self.start, self.dur, self.kind, self.index, self.left = name, start, dur, kind, index, left

    def GetName(self):
        return self.name

    def GetStart(self):
        return self.start

    def GetEnd(self):
        return self.start + self.dur

    def GetLeftOffset(self):
        return self.left

    def GetTrackTypeAndIndex(self):
        return [self.kind, self.index]

    def GetMediaPoolItem(self):
        return object()


class _Timeline:
    def __init__(self, name):
        self.name, self.tracks = name, {"video": [[]], "audio": [[]]}

    def GetName(self):
        return self.name

    def GetStartFrame(self):
        return 86400

    def GetEndFrame(self):
        return max([86400] + [it.GetEnd() for t in self.tracks.values() for tr in t for it in tr])

    def GetSetting(self, key):
        return ""

    def SetSetting(self, key, value):
        return True

    def GetTrackCount(self, kind):
        return len(self.tracks[kind])

    def AddTrack(self, kind):
        self.tracks[kind].append([])
        return True

    def GetItemListInTrack(self, kind, index):
        return self.tracks[kind][index - 1]

    def DeleteClips(self, items, ripple):
        for tr in self.tracks["video"]:
            tr[:] = [it for it in tr if it not in items]
        return True


class _Pool:
    def __init__(self, project):
        self.project, self.root = project, _Folder("Master")
        self.current, self.n = self.root, 0

    def GetRootFolder(self):
        return self.root

    def GetCurrentFolder(self):
        return self.current

    def SetCurrentFolder(self, f):
        self.current = f
        return True

    def AddSubFolder(self, parent, name):
        parent.subs.append(_Folder(name))
        return parent.subs[-1]

    def ImportMedia(self, paths):
        self.n += 1
        mpi = _Mpi(paths[0], self.n)
        self.current.clips.append(mpi)
        return [mpi]

    def CreateEmptyTimeline(self, name):
        tl = _Timeline(name)
        self.project.timelines.append(tl)
        return tl

    def AppendToTimeline(self, infos):
        info = infos[0]
        tl, idx = self.project.current, info.get("trackIndex", 1)
        kinds = {1: ["video"], 2: ["audio"]}.get(info.get("mediaType"), ["video", "audio"])
        dur = round((info["endFrame"] - info["startFrame"]) / 25 * 24)
        out = []
        for k in kinds:
            track = tl.tracks[k][idx - 1]
            rec = info.get("recordFrame") or max([86400] + [it.GetEnd() for it in track])
            track.append(_Item(info["mediaPoolItem"].GetName(), rec, dur, k, idx, info["startFrame"]))
            out.append(track[-1])
        return out


class _Project:
    def __init__(self):
        self.timelines = [_Timeline("Main")]
        self.current = self.timelines[0]
        self.pool = _Pool(self)

    def GetMediaPool(self):
        return self.pool

    def GetTimelineCount(self):
        return len(self.timelines)

    def GetTimelineByIndex(self, i):
        return self.timelines[i - 1]

    def GetCurrentTimeline(self):
        return self.current

    def SetCurrentTimeline(self, tl):
        self.current = tl
        return True

    def GetSetting(self, key):
        return "24"


def _shape(value):
    """Keys (recursively) without values: what both channels must agree on."""
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in value.items() if k != "channel"}
    if isinstance(value, list):
        return [_shape(v) for v in value[:1]]
    return type(value).__name__ if isinstance(value, (bool, str)) else "num"


@needs_luajit
def test_studio_append_trusts_a_true_set_when_the_rate_is_not_echoed(monkeypatch):
    """The Python fake's GetSetting stays "". A true SetSetting is still success."""
    project = _Project()
    monkeypatch.setattr(actions, "_current_project", lambda: project)
    out = actions.append_clips([], new_timeline="Cut 2", new_timeline_fps=25)
    assert out["ok"] is True, out
    assert out["timeline"]["fps_applied"] is True and out["appended"] == 0


def test_studio_append_refuses_a_rate_resolve_does_not_keep(monkeypatch):
    project = _Project()

    class _Rated(_Timeline):
        def __init__(self, name):
            super().__init__(name)
            self.settings: dict[str, str] = {}

        def GetSetting(self, key):
            return self.settings.get(key, "")

        def SetSetting(self, key, value):
            if key == "timelineFrameRate" and "." in str(value):
                return False
            self.settings[key] = str(value)
            return True

    def create(name):
        tl = _Rated(name)
        project.timelines.append(tl)
        return tl

    project.pool.CreateEmptyTimeline = create  # type: ignore[method-assign]
    monkeypatch.setattr(actions, "_current_project", lambda: project)
    refused = actions.append_clips([], new_timeline="NTSC", new_timeline_fps=23.976)
    assert refused["ok"] is False and refused["appended"] == 0
    assert "23.976" in refused["error"] and "24" in refused["error"]
    assert "Nothing was appended" in refused["error"]
    assert project.timelines[-1].GetName() == "NTSC"
    assert project.timelines[-1].GetItemListInTrack("video", 1) == []
    assert project.current.GetName() == "Main"
    kept = actions.append_clips([], new_timeline="PAL", new_timeline_fps=25)
    assert kept["ok"] is True and kept["timeline"]["fps"] == 25
    assert kept["timeline"]["fps_applied"] is True


def test_studio_twins_answer_in_the_same_shape(live_bridge, files, no_studio, monkeypatch):
    clip = {"path": files["a.mov"], "in_seconds": 1, "duration_seconds": 2, "track": 2}
    rows = lua.normalize_clips([clip])
    lua_imp = mcp_server.import_media([files["b.mov"]], bin="Day")
    lua_app = bridge.exec_lua(lua.snippet_append_clips(rows, new_timeline="T")).result
    lua_rm = bridge.exec_lua(lua.snippet_remove_clips([0], "video", 2, ["a.mov"])).result

    project = _Project()

    class _Resolve:
        page = "edit"

        def GetCurrentPage(self):
            return self.page

        def OpenPage(self, p):
            self.page = p
            return True

    monkeypatch.setattr(actions, "_current_project", lambda: project)
    monkeypatch.setattr(actions, "_current_timeline", lambda: project.current)
    monkeypatch.setattr(actions, "get_resolve", lambda: _Resolve())
    st_imp = actions.import_media([files["b.mov"]], "Day")
    st_app = actions.append_clips(rows, new_timeline="T")
    st_rm = actions.remove_clips([0], "video", 2, ["a.mov"])
    assert st_app["ok"] and st_app["clips"][0]["items"][0]["track"] == "video 2"
    assert st_rm["ok"] and st_rm["deleted"] == 1
    assert _shape(st_imp) == _shape(lua_imp)
    assert _shape(st_app) == _shape(lua_app)
    assert _shape(st_rm) == _shape(lua_rm)


def _in_a_row(path, seconds, count, **more):
    """`count` clips of `seconds`, each asked to start where the one before it was asked to end."""
    return lua.normalize_clips([{"path": path, "in_seconds": 1, "duration_seconds": seconds,
                                 "record_seconds": round(i * seconds, 6), **more} for i in range(count)])


def _append(channel, monkeypatch, rows, **options):
    if channel == "lua":
        return bridge.exec_lua(lua.snippet_append_clips(rows, new_timeline="Row", **options)).result
    project = _Project()
    monkeypatch.setattr(actions, "_current_project", lambda: project)
    return actions.append_clips(rows, new_timeline="Row", **options)


def _frames(out, item=0):
    return [(c["items"][item]["start_frame"] - 86400, c["items"][item]["end_frame"] - 86400) for c in out["clips"]]


# 25 fps footage on a 24 fps timeline. 0.28 s is 6.72 frames and lands as 7, 0.36 s is 8.64 and
# lands as 9: by the clock the next one starts inside it. 0.44 s is 10.56, 0.52 s is 12.48 and
# lands as 12: by the clock a frame stays empty.
@needs_luajit
@pytest.mark.parametrize("channel", ["lua", "studio"])
@pytest.mark.parametrize("seconds, by_the_clock, moved", [
    (0.28, [(0, 7), (7, 14), (13, 20)], [None, None, 1]),
    (0.52, [(0, 12), (12, 24), (25, 37)], [None, None, -1])])
def test_close_gaps_makes_clips_in_a_row_touch(live_bridge, files, no_studio, monkeypatch, channel,
                                               seconds, by_the_clock, moved):
    rows = _in_a_row(files["a.mov"], seconds, 3, media="video", track=2)
    if channel == "studio":   # the fake overwrites nothing, so its frames show what was asked for
        assert _frames(_append(channel, monkeypatch, rows)) == by_the_clock
    out = _append(channel, monkeypatch, rows, close_gaps=True)
    placed = _frames(out)
    assert out["ok"] and [a[1] for a in placed[:-1]] == [b[0] for b in placed[1:]]
    assert [c.get("moved_frames") for c in out["clips"]] == moved
    assert not any("asked for" in w for c in out["clips"] for w in c.get("warnings", []))


@needs_luajit
@pytest.mark.parametrize("channel", ["lua", "studio"])
def test_close_gaps_leaves_wanted_gaps_and_other_tracks_alone(live_bridge, files, no_studio, monkeypatch, channel):
    def clip(at, track=1, media="video", seconds=0.52):
        return {"path": files["a.mov"], "duration_seconds": seconds, "record_seconds": at, "track": track, "media": media}
    rows = lua.normalize_clips([
        clip(0), clip(0.52), clip(1.04, track=2),     # V2 has nothing before it
        clip(1.08),                                    # one frame later than the end asked for: wanted
        clip(0.52, media="audio"), clip(1.04, media="audio"),   # A1 has a row of its own: this one moves
        clip(1.6, media="both")])                      # meets the picture's end, not the sound's
    out = _append(channel, monkeypatch, rows, close_gaps=True)
    assert out["ok"] and [c.get("moved_frames") for c in out["clips"]] == [None] * 5 + [-1, None]


def test_studio_render_does_not_queue_when_resolve_refuses(monkeypatch):
    class Project:
        def __init__(self, preset_ok=True, settings_ok=True):
            self.preset_ok, self.settings_ok, self.jobs = preset_ok, settings_ok, []

        def LoadRenderPreset(self, name):
            return self.preset_ok

        def GetRenderPresetList(self):
            return ["H.264 Master"]

        def SetRenderSettings(self, settings):
            return self.settings_ok

        def AddRenderJob(self):
            self.jobs.append("job-1")
            return "job-1"

        def GetCurrentTimeline(self):
            return Timeline()

        def GetSetting(self, key):
            return "24"

    class Timeline:
        def GetName(self):
            return "Main"

    refused = Project(preset_ok=False)
    monkeypatch.setattr(actions, "_current_project", lambda: refused)
    monkeypatch.setattr(actions, "_current_timeline", lambda: Timeline())
    assert actions.queue_render_job(preset="Nope") is None and refused.jobs == []
    preset = actions.render_current_timeline(preset="Nope")
    assert preset["ok"] is False and "preset" in preset["error"].lower() and refused.jobs == []

    blocked = Project(settings_ok=False)
    monkeypatch.setattr(actions, "_current_project", lambda: blocked)
    assert actions.queue_render_job() is None and blocked.jobs == []
    settings = actions.render_current_timeline()
    assert settings["ok"] is False and "settings" in settings["error"].lower() and blocked.jobs == []


def test_studio_add_subtitles_on_windows_finds_the_pool_item_whatever_its_case(monkeypatch):
    class Item:
        def GetClipProperty(self, key):
            return "Subtitle" if key == "Type" else "C:\\Footage\\Subs.srt"

    class Folder:
        def GetClipList(self):
            return [Item()]

        def GetSubFolderList(self):
            return []

    class Pool:
        def GetRootFolder(self):
            return Folder()

        def ImportMedia(self, paths):
            return []  # what Resolve answers for a file already in the pool

    class Timeline:
        def GetTrackCount(self, kind):
            return 1

        def GetItemListInTrack(self, kind, index):
            return ["caption"]

    class Project:
        def GetMediaPool(self):
            return Pool()

    monkeypatch.setattr("os.sep", "\\")
    monkeypatch.setattr(actions, "get_resolve", lambda: None)
    monkeypatch.setattr(actions, "_current_project", lambda: Project())
    monkeypatch.setattr(actions, "_current_timeline", lambda: Timeline())
    monkeypatch.setattr(actions, "_timeline_fps", lambda project, tl: 24.0)
    out = actions.add_subtitles("c:/footage/subs.srt")
    # Found in the pool: it gets as far as the captions already on the track.
    assert out["ok"] is False and "already has 1 captions" in out["error"]


def test_studio_replace_does_not_append_when_captions_stay(monkeypatch, tmp_path):
    srt = tmp_path / "a.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n", encoding="utf-8")

    class Caption:
        def __init__(self, name):
            self.name = name

        def GetName(self):
            return self.name

        def GetStart(self):
            return 86400

        def GetEnd(self):
            return 86500

    class Timeline:
        def __init__(self):
            self.subs = [Caption("old")]
            self.appended = 0

        def GetSetting(self, key):
            return ""

        def GetName(self):
            return "Main"

        def GetTrackCount(self, kind):
            return 1

        def GetItemListInTrack(self, kind, index):
            return list(self.subs)

        def DeleteClips(self, items, ripple):
            return False

        def GetCurrentTimecode(self):
            return "01:00:00:00"

        def GetStartTimecode(self):
            return "01:00:00:00"

        def SetCurrentTimecode(self, timecode):
            return True

        def GetStartFrame(self):
            return 86400

    class PoolItem:
        def GetClipProperty(self, key):
            return "Subtitle" if key == "Type" else str(srt)

        def GetName(self):
            return "a.srt"

    timeline = Timeline()

    class Pool:
        def GetRootFolder(self):
            return Folder()

        def ImportMedia(self, paths):
            return [PoolItem()]

        def AppendToTimeline(self, clips):
            timeline.appended += 1
            timeline.subs.append(Caption("new"))
            return clips

    class Folder:
        def GetClipList(self):
            return []

        def GetSubFolderList(self):
            return []

    class Project:
        def GetMediaPool(self):
            return Pool()

        def GetSetting(self, key):
            return "24"

        def GetCurrentTimeline(self):
            return timeline

    class Resolve:
        def GetCurrentPage(self):
            return "edit"

        def OpenPage(self, page):
            return True

    monkeypatch.setattr(actions, "_current_project", lambda: Project())
    monkeypatch.setattr(actions, "_current_timeline", lambda: timeline)
    monkeypatch.setattr(actions, "get_resolve", lambda: Resolve())
    out = actions.add_subtitles(str(srt.resolve()), replace=True)
    assert out["ok"] is False and "could not be cleared" in out["error"]
    assert timeline.appended == 0 and len(timeline.subs) == 1
