"""media_pool and edit_media_pool: the real Lua against the mock Resolve through the live
bridge, and what is worked out from the files on this machine."""
from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone

import pytest

from resolve_pilot import bridge, control, mcp_server
from resolve_pilot import media_pool as pool
from resolve_pilot.analyzers.media import MediaInfo, probe_media
from resolve_pilot.lua_snippets import library as lua
from tests.conftest import FFMPEG, needs_ffmpeg, needs_luajit


@pytest.fixture(autouse=True)
def no_studio(monkeypatch):
    monkeypatch.setattr(control, "studio_status", lambda refresh=False: (False, "Free edition"))


def _info(path="", seconds=10.0, recorded=None, camera=None) -> MediaInfo:
    return MediaInfo(path=path, duration_seconds=seconds, width=1920, height=1080, fps=25.0,
                     video_codec="h264", audio_codec=None, sample_rate=None, channels=None,
                     bit_rate=None, container="mov", recorded=recorded, camera=camera)


@pytest.fixture
def footage(live_bridge, tmp_path, monkeypatch):
    """a.mov and b.mov in Day 1, a.mov again plus a copy of b.mov in Day 1/Card 2; a.mov is cut
    into the timeline. Returns {short name: media_pool_id}, the folder and the probe results."""
    one, two = tmp_path / "çekim", tmp_path / "card 2"
    one.mkdir()
    two.mkdir()
    (one / "a.mov").write_bytes(b"aaaa")
    (one / "b.mov").write_bytes(b"bbbbbb")
    (two / "b.mov").write_bytes(b"bbbbbb")
    first = mcp_server.import_media([str(one / "a.mov"), str(one / "b.mov")], bin="Day 1")
    second = mcp_server.import_media([str(one / "a.mov"), str(two / "b.mov")], bin="Day 1/Card 2")
    ids = dict(zip(("a", "b", "a2", "b2"),
                   [i["media_pool_id"] for i in first["items"] + second["items"]]))
    assert mcp_server.append_clips([mcp_server.ClipIn(media_pool_id=ids["a"], out_seconds=2)])["ok"]
    probes: dict[str, MediaInfo | None] = {}
    monkeypatch.setattr(pool, "probe_media_cached", lambda p: probes.get(str(p)))
    return ids, tmp_path, probes


def _bins() -> dict[str, str]:
    return {r["media_pool_id"]: r["bin"] for r in mcp_server.media_pool()["clips"]}


def _pool_lua(ids: str, body: str):
    """Runs `body` with `c` = the pool item with this id."""
    return bridge.exec_lua(
        "local c local function walk(f) for _, x in ipairs(f.clips) do if x.id == '" + ids + "' then c = x end end "
        "for _, s in ipairs(f.subs) do walk(s) end end walk(mock.project.pool.root) " + body).result


# ── Reading ──────────────────────────────────────────────────────────────────


@needs_luajit
@pytest.mark.parametrize("live_bridge", [None, "21.1"], indirect=True)
def test_list_pages_and_narrows(footage):
    ids, root, _ = footage
    out = mcp_server.media_pool(limit=3)
    assert out["channel"] == "bridge" and out["total"] == 4 and out["next_offset"] == 3
    assert out["clips"][0] == {"media_pool_id": ids["a"], "name": "a.mov", "bin": "Day 1",
                               "path": str(root / "çekim" / "a.mov"), "type": "Video + Audio",
                               "used": True, "seconds": 10.0}
    rest = mcp_server.media_pool(limit=3, offset=3)
    assert [c["media_pool_id"] for c in rest["clips"]] == [ids["b2"]] and "next_offset" not in rest
    assert {c["media_pool_id"] for c in mcp_server.media_pool(bin="Day 1/Card 2")["clips"]} == {ids["a2"], ids["b2"]}
    assert mcp_server.media_pool(query="B.MOV")["total"] == 2
    with pytest.raises(ValueError, match="no bin 'Day 9'"):
        mcp_server.media_pool(bin="Day 9")
    with pytest.raises(ValueError, match="not in this project"):
        mcp_server.media_pool(media_pool_ids=["nope"])


@needs_luajit
def test_unused_looks_through_every_timeline_and_names_what_it_cannot_see(footage):
    ids, _, _ = footage
    out = mcp_server.media_pool(find="unused")
    assert {c["media_pool_id"] for c in out["clips"]} == {ids["b"], ids["a2"], ids["b2"]}
    assert out["note"] == "1 timeline(s) were looked through."
    # b on a second timeline that is not the current one
    assert mcp_server.append_clips([mcp_server.ClipIn(media_pool_id=ids["b"])], new_timeline="Other")["ok"]
    mcp_server.manage_timelines("open", "Main")
    # b2 only inside a compound clip: Resolve's own count knows
    _pool_lua(ids["b2"], "c.usage = 1")
    # a timeline in the pool, and a compound clip on the timeline
    bridge.exec_lua("local p = mock.project table.insert(p.pool.root.clips, p.current:GetMediaPoolItem()) "
                    "local it = mock.place('video', 3, 'cc', 0, 24) local mpi = p.current:GetMediaPoolItem() "
                    "it.mpi = {GetUniqueId = function() return 'cc' end, GetClipProperty = function() return '' end}")
    out = mcp_server.media_pool(find="unused")
    assert [c["media_pool_id"] for c in out["clips"]] == [ids["a2"]]
    assert "2 timeline(s)" in out["note"] and "1 compound" in out["note"]


@needs_luajit
def test_missing_looks_on_the_disk_and_asks_resolve(footage):
    ids, root, _ = footage
    assert mcp_server.media_pool(find="missing")["total"] == 0
    (root / "card 2" / "b.mov").unlink()
    _pool_lua(ids["b"], "c.offline = true")
    out = mcp_server.media_pool(find="missing")
    assert {c["media_pool_id"]: c["why"] for c in out["clips"]} == {
        ids["b"]: "offline in Resolve, though the file is there", ids["b2"]: "not on disk"}
    assert {"folder": str(root / "card 2"), "clips": 1} in out["missing_folders"]


@needs_luajit
def test_duplicates_and_metadata_for_what_is_shown(footage):
    ids, _, _ = footage
    _pool_lua(ids["a2"], "c.metadata = {Scene = '3'}; c.flags = {'Red'}")
    out = mcp_server.media_pool(find="duplicates", include_metadata=True)
    groups = {g["kind"]: g["clips"] for g in out["groups"]}
    assert [c["media_pool_id"] for c in groups["same file"]] == [ids["a"], ids["a2"]]
    assert [c["media_pool_id"] for c in groups["copy"]] == [ids["b"], ids["b2"]]
    assert groups["same file"][1]["metadata"] == [{"field": "Scene", "value": "3"}]
    assert groups["same file"][1]["flags"] == ["Red"] and "metadata" not in groups["same file"][0]


def test_a_reused_camera_name_is_not_a_copy(tmp_path):
    for folder, data in (("1", b"x"), ("2", b"yy")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "C0001.MP4").write_bytes(data)
    rows = [{"path": str(tmp_path / f / "C0001.MP4"), "frames": 250, "fps": 25} for f in ("1", "2")]
    assert pool.duplicates(rows) == []
    assert pool.duplicates([{**r, "path": "/gone/" + str(i) + "/a.mov"} for i, r in enumerate(rows)]) == []


def test_file_state_knows_sequences_and_folders_it_may_not_read(tmp_path, monkeypatch):
    (tmp_path / "shot_0001.exr").write_bytes(b"x")
    assert pool.file_state(str(tmp_path / "shot_[0001-0240].exr")) == "there"
    assert pool.file_state(str(tmp_path / "other_[0001-0240].exr")) == "missing"

    def denied(path):
        raise PermissionError(path)
    monkeypatch.setattr(pool.os, "stat", denied)
    assert pool.file_state("/private/a.mov") == "unknown"
    assert pool.missing([{"path": "/private/a.mov", "status": "Online"}, {"path": None}]) == []


# ── Changing ─────────────────────────────────────────────────────────────────


@needs_luajit
@pytest.mark.parametrize("live_bridge", [None, "21.1"], indirect=True)
def test_set_writes_reads_back_and_says_what_was_there(footage):
    ids, _, _ = footage
    M = mcp_server.MetadataValue
    out = mcp_server.edit_media_pool("set", media_pool_ids=[ids["a"], ids["b"]],
                                     metadata=[M(field="Scene", value="Açılış")], add_flags=["green"])
    assert out["ok"] is True and out["changed"] == 2 and out["clips"][0]["flags"] == ["Green"]
    out = mcp_server.edit_media_pool("set", media_pool_ids=[ids["a"]], metadata=[M(field="Scene", value="2")],
                                     add_flags=["Red"], clear_flags=True)
    assert out["clips"][0]["before"] == [{"field": "Scene", "value": "Açılış"}]
    assert out["clips"][0]["flags"] == ["Red"]
    seen = mcp_server.media_pool(media_pool_ids=[ids["b"]], include_metadata=True)["clips"][0]
    assert seen["metadata"] == [{"field": "Scene", "value": "Açılış"}] and seen["flags"] == ["Green"]
    bad = mcp_server.edit_media_pool("set", from_bin="Day 1", metadata=[M(field="Sahne", value="1")])
    assert bad["ok"] is False and bad["failed"] == 4 and "Sahne" in bad["clips"][0]["error"]


@needs_luajit
def test_a_wrong_id_changes_nothing(footage):
    ids, _, _ = footage
    before = _bins()
    for call in (dict(action="set", add_flags=["Red"]), dict(action="move", bin="X"), dict(action="unlink_proxy")):
        out = mcp_server.edit_media_pool(media_pool_ids=[ids["a"], "nope"], **call)
        assert out["ok"] is False and out["unknown_ids"] == ["nope"], call
    assert _bins() == before and _pool_lua(ids["a"], "return #c:GetFlagList()") == 0


@needs_luajit
def test_move_puts_clips_in_a_bin_and_keeps_the_open_one(footage):
    ids, _, _ = footage
    bridge.exec_lua("local p = mock.project.pool local add = p.AddSubFolder "
                    "p.AddSubFolder = function(s, f, n) local x = add(s, f, n) s.current = x return x end")
    out = mcp_server.edit_media_pool("move", media_pool_ids=[ids["b"], ids["b2"]], bin="Kullanılmayan")
    assert out["ok"] is True and out["bins_created"] == ["Kullanılmayan"]
    assert [c["from"] for c in out["clips"]] == ["Day 1", "Day 1/Card 2"]
    assert _bins() == {ids["a"]: "Day 1", ids["a2"]: "Day 1/Card 2", ids["b"]: "Kullanılmayan",
                       ids["b2"]: "Kullanılmayan"}
    assert bridge.exec_lua("return mock.project.pool.current:GetName()").result == "Master"
    bridge.exec_lua("mock.project.pool.MoveClips = function() return true end")   # says yes, does nothing
    out = mcp_server.edit_media_pool("move", from_bin="Day 1", bin="Else")
    assert out["ok"] is False and out["failed"] == 2


@needs_luajit
def test_sort_shows_the_plan_then_moves(footage):
    ids, root, probes = footage
    a, b, b2 = (str(root / p) for p in ("çekim/a.mov", "çekim/b.mov", "card 2/b.mov"))
    probes[a] = _info(a, recorded="2026-05-02T23:30:00+0300", camera="iPhone 15 Pro")
    probes[b] = _info(b, recorded="2026-05-03T09:00:00+0300", camera="A/B cam")
    os.utime(b2, (datetime(2026, 5, 9, 12).timestamp(),) * 2)   # no recording time in it
    _pool_lua(ids["b2"], "c.metadata = {['Camera #'] = 'B'}")
    before = _bins()
    plan = mcp_server.edit_media_pool("sort", by=["date", "camera"], bin="Footage")
    assert plan["preview"] is True and plan["would_move"] == 4 and _bins() == before
    assert plan["dated_by_file_time"] == ["b.mov"]
    assert [b["bin"] for b in plan["bins"]] == [
        "Footage/2026-05-02/iPhone 15 Pro", "Footage/2026-05-03/A-B cam", "Footage/2026-05-09/B"]
    done = mcp_server.edit_media_pool("sort", by=["date", "camera"], bin="Footage", preview=False)
    assert done["ok"] is True and done["changed"] == 4
    assert _bins() == {ids["a"]: "Footage/2026-05-02/iPhone 15 Pro", ids["a2"]: "Footage/2026-05-02/iPhone 15 Pro",
                       ids["b"]: "Footage/2026-05-03/A-B cam", ids["b2"]: "Footage/2026-05-09/B"}
    again = mcp_server.edit_media_pool("sort", by=["date", "camera"], bin="Footage", preview=False)
    assert again["would_move"] == 0 and again["already_there"] == 4


def test_recording_days(monkeypatch):
    late = datetime(2026, 5, 2, 22, 30, tzinfo=timezone.utc)
    assert pool._day("2026-05-02T22:30:00.000000Z") == late.astimezone().date().isoformat()
    assert pool._day("2026-05-02T23:30:00+0300") == "2026-05-02"
    assert pool._day("2026:05:02 10:00:00") == "2026-05-02"
    assert pool._day("1904-01-01T00:00:00Z") is None and pool._day("soon") is None
    assert pool._day("2026-99-99") is None


@needs_ffmpeg
def test_the_camera_model_is_read_from_the_file(tmp_path):
    clip = tmp_path / "phone.mov"
    subprocess.run([FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "color=size=64x64:rate=24:duration=0.2",
                    "-movflags", "use_metadata_tags", "-metadata", "com.apple.quicktime.model=iPhone 15 Pro",
                    str(clip)], check=True)
    assert probe_media(clip).camera == "iPhone 15 Pro"


def test_sort_leaves_what_has_no_file():
    rows = [{"id": "t", "name": "Cut 1", "bin": "", "path": None},
            {"id": "x", "name": "x.mov", "bin": "", "path": "/gone/x.mov"}]
    plan = pool.sort_plan(rows, ["date", "camera"], None, {})
    assert list(plan["moves"]) == ["No date/Unknown camera"] and plan["without_file"] == 1


@needs_luajit
def test_proxies_from_a_folder_then_unlinked(footage, monkeypatch):
    ids, root, probes = footage
    monkeypatch.setattr(pool.shutil, "which", lambda name: "/bin/" + name)
    folder = root / "proxies"
    (folder / "deep").mkdir(parents=True)
    good = folder / "deep" / "A_Proxy.mov"
    good.write_bytes(b"p")
    (folder / "a.xml").write_bytes(b"sidecar")
    (folder / "b.mov").write_bytes(b"p")
    probes[str(good)] = _info(seconds=10.0)
    call = dict(action="link_proxy", proxy_path=str(folder))
    plan = mcp_server.edit_media_pool(**call)
    assert plan["preview"] is True and {x["id"] for x in plan["links"]} == {ids["a"], ids["a2"]}
    # two different clips are called b.mov: not guessed
    assert {u["id"]: u["why"] for u in plan["unclear"]} == dict.fromkeys(
        (ids["b"], ids["b2"]), "several clips have this name")
    assert _pool_lua(ids["a"], "return c.proxy") is None
    done = mcp_server.edit_media_pool(**call, preview=False)
    assert done["ok"] is True and done["changed"] == 2 and done["unclear_count"] == 2
    assert _pool_lua(ids["a"], "return c.proxy") == str(good)
    off = mcp_server.edit_media_pool("unlink_proxy", media_pool_ids=[ids["a"]])
    assert off["ok"] is True and off["clips"][0]["was"] == str(good)
    assert _pool_lua(ids["a"], "return c.proxy") is None
    bridge.exec_lua("mock.refuse_proxy = true")
    out = mcp_server.edit_media_pool("link_proxy", media_pool_ids=[ids["a"]], proxy_path=str(good))
    assert out["ok"] is False and "did not link" in out["clips"][0]["error"]


def test_proxy_of_another_length_or_the_clip_itself_is_not_linked(tmp_path, monkeypatch):
    monkeypatch.setattr(pool.shutil, "which", lambda name: "/bin/" + name)
    (tmp_path / "a.mov").write_bytes(b"x")
    (tmp_path / "b_proxy.mov").write_bytes(b"x")
    rows = [{"id": "1", "name": "a.mov", "path": str(tmp_path / "a.mov"), "frames": 250, "fps": 25},
            {"id": "2", "name": "b.mov", "path": "/cards/b.mov", "frames": 250, "fps": 25}]
    out = pool.match_proxies(rows, tmp_path, lambda ps: {p: _info(seconds=4.0) for p in ps})
    assert out["links"] == [] and out["unmatched"] == ["a.mov"]
    assert out["unclear"][0]["id"] == "2" and "4.00 s" in out["unclear"][0]["why"]


# ── Input and the paste channel ──────────────────────────────────────────────


def test_paste_channel_and_what_needs_a_connection(tmp_path):
    out = mcp_server.media_pool(find="unused", channel="manual")
    assert out["channel"] == "manual" and "print = true" in out["lua_code"]
    out = mcp_server.edit_media_pool("set", media_pool_ids=["1"], add_flags=["Red"], channel="manual")
    assert "AddFlag" in out["lua_code"]
    for call in (dict(action="sort", by=["date"]), dict(action="move", from_bin="A", bin="B"),
                 dict(action="link_proxy", proxy_path=str(tmp_path))):
        with pytest.raises(ValueError, match="live connection"):
            mcp_server.edit_media_pool(**call, channel="manual")


@pytest.mark.parametrize("call, match", [
    (dict(action="set", media_pool_ids=["1"]), "Nothing to set"),
    (dict(action="set", add_flags=["Red"]), "which clips"),
    (dict(action="set", media_pool_ids=["1"], add_flags=["Octarine"]), "flag color"),
    (dict(action="unlink_proxy"), "which clips"),
    (dict(action="move", media_pool_ids=["1"]), "needs bin"),
    (dict(action="move", bin="B"), "needs bin"),
    (dict(action="sort"), "needs by"),
    (dict(action="link_proxy"), "needs proxy_path"),
    (dict(action="set", media_pool_ids=["1"], from_bin="A", add_flags=["Red"]), "not both"),
])
def test_bad_input_is_refused_before_resolve(call, match):
    with pytest.raises(ValueError, match=match):
        mcp_server.edit_media_pool(**call, channel="manual")


def test_snippet_input():
    with pytest.raises(ValueError, match="ids is empty"):
        lua.snippet_media_pool("read", ids=[])
    assert '{"Scene"}' in lua.snippet_media_pool("read", metadata=["Scene"])
