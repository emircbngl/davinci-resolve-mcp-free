"""export_chapters: a list YouTube actually shows (0:00 first, 3 or more, each 10 s or longer)."""
from __future__ import annotations

import pytest

from resolve_pilot import mcp_server
from resolve_pilot.editorial import store
from resolve_pilot.editorial.chapters import Chapter, timestamp, youtube_chapters
from resolve_pilot.editorial.roughcut import RoughCutClip, RoughCutPlan


def test_a_good_list_is_kept_as_it_is():
    out = youtube_chapters([Chapter(0, "Intro"), Chapter(84.6, "The climb"), Chapter(300, "Summit")], 400)
    assert out["valid"] and out["changes"] == [] and out["problems"] == []
    assert out["text"] == "0:00 Intro\n1:24 The climb\n5:00 Summit"


def test_a_list_not_starting_at_zero_gets_an_intro():
    out = youtube_chapters([Chapter(15, "Packing"), Chapter(60, "Road"), Chapter(120, "Camp")], 200)
    assert out["text"].splitlines()[0] == "0:00 Intro" and out["valid"]
    assert "0:00" in out["changes"][0]


def test_a_first_chapter_within_the_first_second_moves_to_zero_without_an_intro():
    out = youtube_chapters([Chapter(0.4, "Hello"), Chapter(30, "B"), Chapter(60, "C")], 90)
    assert out["text"].splitlines()[0] == "0:00 Hello" and out["changes"] == []


def test_chapters_closer_than_ten_seconds_are_dropped_and_said():
    out = youtube_chapters([Chapter(0, "A"), Chapter(5, "too soon"), Chapter(30, "B"), Chapter(60, "C")], 90)
    assert [r["title"] for r in out["chapters"]] == ["A", "B", "C"]
    assert "too soon" in out["changes"][0]


def test_a_last_chapter_shorter_than_ten_seconds_is_dropped_when_the_length_is_known():
    chapters = [Chapter(0, "A"), Chapter(30, "B"), Chapter(60, "C"), Chapter(95, "credits")]
    assert [r["title"] for r in youtube_chapters(chapters, 100)["chapters"]] == ["A", "B", "C"]
    assert len(youtube_chapters(chapters)["chapters"]) == 4     # unknown length: not judged


def test_fewer_than_three_is_not_valid_and_says_what_to_do():
    out = youtube_chapters([Chapter(0, "A"), Chapter(30, "B")], 90)
    assert not out["valid"] and "3" in out["problems"][0]


def test_untitled_chapters_get_a_name_and_long_videos_get_hours():
    out = youtube_chapters([Chapter(0, ""), Chapter(1800, "Mid"), Chapter(3700, "End")], 4000)
    assert out["text"] == "0:00:00 Chapter 1\n0:30:00 Mid\n1:01:40 End"
    assert timestamp(59.99, False) == "0:59"


def test_a_plan_gives_a_chapter_at_each_named_clip(tmp_path):
    clips = [RoughCutClip("/a.mov", 0, 12, name="Intro"), RoughCutClip("/a.mov", 20, 15),
             RoughCutClip("/b.mov", 0, 20, name="Beach"), RoughCutClip("/b.mov", 40, 30, name="Sunset")]
    plan_id = store.save_plan(RoughCutPlan(title="trip", fps=25, clips=clips))
    out = mcp_server.export_chapters(plan_id=plan_id, out_path=str(tmp_path / "ch.txt"))
    assert out["text"] == "0:00 Intro\n0:27 Beach\n0:47 Sunset" and out["valid"]
    assert (tmp_path / "ch.txt").read_text() == out["text"] + "\n"
    with pytest.raises(ValueError, match="already exists"):
        mcp_server.export_chapters(plan_id=plan_id, out_path=str(tmp_path / "ch.txt"))


def test_timeline_markers_become_chapters(monkeypatch):
    from resolve_pilot.bridge.client import BridgeResult

    monkeypatch.setattr(mcp_server.control, "choose_channel", lambda *a, **k: "console")
    seen = {}

    def live(channel, code, timeout):
        seen["code"] = code
        return BridgeResult(ok=True, error=None, output="", elapsed_seconds=0.01, result={
            "ok": True, "timeline": "Vlog", "count": 3, "markers": [
                {"frame": 0, "seconds": 0.0, "name": "", "note": "Morning"},
                {"frame": 1500, "seconds": 60.0, "name": "Market", "note": ""},
                {"frame": 4500, "seconds": 180.0, "name": "Dinner", "note": "x"}]})

    monkeypatch.setattr(mcp_server.control, "exec_live", live)
    out = mcp_server.export_chapters(marker_color="Blue", duration_seconds=240)
    assert out["text"] == "0:00 Morning\n1:00 Market\n3:00 Dinner" and out["timeline"] == "Vlog"
    assert '"Blue"' in seen["code"] and "note" not in out


def test_plan_and_chapters_together_are_refused():
    with pytest.raises(ValueError, match="not both"):
        mcp_server.export_chapters(plan_id="x", chapters=[mcp_server.ChapterIn(seconds=0, title="A")])
