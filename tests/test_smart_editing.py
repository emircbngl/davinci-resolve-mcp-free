"""Shorts, transcript search, translated captions and B-roll places."""
import json
import re

import pytest

from resolve_pilot import mcp_server
from resolve_pilot.analyzers import MediaInfo
from resolve_pilot.analyzers.speech import pack_levels
from resolve_pilot.editorial import broll, roughcut, shorts, store, transcript_search, translation
from resolve_pilot.editorial.captions import Piece
from resolve_pilot.editorial.roughcut import RoughCutClip, RoughCutPlan
from resolve_pilot.transcribe import store as transcripts
from resolve_pilot.transcribe.whisper import Segment, Word
from tests.conftest import FFMPEG, needs_ffmpeg

TALK_EN = [
    "Hello everyone and welcome back to the channel.",
    "Today is a normal day in the workshop.",
    "Why do 90 percent of new channels fail?",
    "Nobody plans the second video before the first one is out.",
    "I made that mistake for two whole years.",
    "Plan three videos and film them on one day.",
    "But it depends on the camera you own.",
    "It needs a good light and a quiet room.",
    "And so we bought a lamp from Berlin.",
    "Thanks for watching.",
]


def talk(lines, word_seconds=0.4, pause=0.6, per_segment=1):
    """A transcript of these sentences, one word every 0.4 s, and its level curve."""
    segments, quiet, t = [], [], 0.0
    for i in range(0, len(lines), per_segment):
        words = []
        for line in lines[i:i + per_segment]:
            for w in line.split():
                words.append(Word(round(t, 3), round(t + word_seconds, 3), w, 1.0))
                t += word_seconds
            quiet.append((t, t + pause))
            t += pause
        segments.append(Segment(words[0].start, words[-1].end, " ".join(lines[i:i + per_segment]), words))
    levels = [-90.0 if any(a <= k * 0.01 < b for a, b in quiet) else -20.0 for k in range(round(t * 100))]
    return segments, levels, t


def store_talk(path, lines=TALK_EN, tid="t-0123456789ab", language="en", words=True, created="2026-01-01", **kw):
    segments, levels, duration = talk(lines, **kw)
    rows = [s.to_dict() for s in segments]
    if not words:
        rows = [{k: v for k, v in r.items() if k != "words"} for r in rows]
    data = {"transcript_id": tid, "source_path": str(path), "engine": "mlx", "model": "tiny",
            "language": language, "created": created, "segments": rows, "text": " ".join(lines),
            "levels": pack_levels(levels)}
    (transcripts.transcripts_dir() / f"{tid}.json").write_text(json.dumps(data), encoding="utf-8")
    return duration


@pytest.fixture
def stored(tmp_path, monkeypatch):
    src = tmp_path / "talk.mp4"
    src.write_bytes(b"x")
    duration = store_talk(src)
    info = MediaInfo(path=str(src), duration_seconds=duration, width=1920, height=1080, fps=25.0,
                     video_codec="h264", audio_codec="aac", sample_rate=48000, channels=2,
                     bit_rate=None, container="mov")
    monkeypatch.setattr(roughcut, "probe_media", lambda p: info)
    monkeypatch.setattr(roughcut, "probe_media_cached", lambda p: info)
    return src


TID = "t-0123456789ab"


# ── Shorts ──────────────────────────────────────────────────────────────────

def test_the_strongest_short_opens_on_the_question_and_ends_a_thought():
    segments, levels, _ = talk(TALK_EN)
    found = shorts.find(segments, levels, "en", min_seconds=10, max_seconds=20, count=5)
    top = found[0]
    assert top["text"].startswith("Why do 90 percent") and top["from_word"] == "2.0"
    assert top["text"].endswith("two whole years.")     # "...on one day." goes on with "But it depends"
    assert "opens with a question" in top["for"] and "ends with a finished sentence" in top["for"]
    assert [c["score"] for c in found] == sorted((c["score"] for c in found), reverse=True)
    for c in found:
        assert 10 <= c["seconds"] <= 20 and "Thanks for watching" not in c["text"]
    spans = sorted((c["start"], c["end"]) for c in found)
    assert all(b <= c for (_, b), (c, _) in zip(spans, spans[1:]))


def test_an_opening_that_needs_what_came_before_is_marked_down():
    segments, levels, _ = talk(["But that is late.", *["We cut wood in the morning."] * 4])
    units = shorts.sentences(segments, levels, "en")
    but = shorts._judge(units, 0, 2, "en", 0, set())
    plain = shorts._judge(units, 1, 3, "en", 0, set())
    assert but[0] <= plain[0] - 20 and "'but'" in but[2][0]
    # The same in Turkish, where capital İ and I are letters of their own.
    segments, levels, _ = talk(["Çünkü hava soğuktu.", "Sabah erkenden kalktık."])
    units = shorts.sentences(segments, levels, "tr")
    assert "'çünkü'" in shorts._judge(units, 0, 0, "tr", 0, set())[2][0]


def test_sentences_do_not_follow_whispers_segments():
    # Two sentences in one segment, and one without a full stop but with a real pause.
    segments, levels, _ = talk(["One two three.", "Four five six", "Seven eight."], pause=1.0, per_segment=3)
    units = shorts.sentences(segments, levels)
    assert [u.text for u in units] == ["One two three.", "Four five six", "Seven eight."]
    assert [u.refs[0].address for u in units] == ["0.0", "0.3", "0.6"]


def test_a_talk_too_short_gives_no_candidates_but_says_so(stored):
    out = mcp_server.find_shorts(TID, min_seconds=100, max_seconds=200)
    assert out["candidates"] == [] and "100-200 s" in out["note"]
    with pytest.raises(ValueError, match="must not be below"):
        mcp_server.find_shorts(TID, min_seconds=50, max_seconds=20)


def test_chosen_shorts_become_plans_with_exactly_those_words(stored):
    out = mcp_server.find_shorts(TID, make=[
        mcp_server.ShortIn(from_word="2.3", to_word="3.5", title="Fail"),
        mcp_server.ShortIn(from_word="5", to_word="5", drop_words=["5.0"])], aspect="9:16")
    first, second = out["shorts"]
    plan = store.load_plan(first["plan_id"])
    assert plan.title == "Fail" and (plan.width, plan.height) == (1080, 1920)
    assert plan.transcript_ids == {str(stored.resolve()): TID}
    said = mcp_server.export_srt(plan_id=first["plan_id"])
    text = " ".join(re.findall(r"(?m)^(?!\d+$)(?!.*-->)(.+)$", open(said["path"], encoding="utf-8").read()))
    assert text == "percent of new channels fail? Nobody plans the second video before"
    assert second["title"] == "three videos and film them on one day."
    assert store.load_plan(second["plan_id"]).clips[0].in_seconds > 0
    with pytest.raises(ValueError, match="comes before"):
        mcp_server.find_shorts(TID, make=[mcp_server.ShortIn(from_word="3", to_word="2")])
    before = len(list(store.plans_dir().glob("*.json")))
    with pytest.raises(ValueError, match="segments 0-9"):   # nothing half done
        mcp_server.find_shorts(TID, make=[mcp_server.ShortIn(from_word="1", to_word="1"),
                                          mcp_server.ShortIn(from_word="99", to_word="99")])
    assert len(list(store.plans_dir().glob("*.json"))) == before


def test_without_word_timings_shorts_are_whole_segments(tmp_path):
    store_talk(tmp_path / "a.mp4", words=False)
    out = mcp_server.find_shorts(TID, min_seconds=10, max_seconds=20)
    assert out["candidates"] and "word_timestamps" in out["note"]
    assert all(c["from_word"].endswith(".0") for c in out["candidates"])


# ── Search ──────────────────────────────────────────────────────────────────

def test_search_ignores_case_accents_and_endings():
    t = transcript_search.tokens
    assert t("IŞIK Işık ışık isik") == ["isik"] * 4
    m = transcript_search.match
    assert [h.first for h in m(t("Bu kamerayı aldık, kamera iyi."), t("kamera"))] == [1, 3]
    assert [h.first for h in m(t("Bu kamerayı aldık, kamera iyi."), t("kamera"), True)] == [3]
    assert m(t("Bir eve gittik"), t("ev")) == []            # short words only as they are
    assert [(h.kind, h.first, h.last) for h in m(t("so good and a good cheap light"), t("good light"))] == [
        ("near", 4, 6)]
    assert [(h.kind, h.first) for h in m(t("我们今天去北京"), t("北京"))] == [("phrase", 5)]


def test_search_over_files_gives_time_words_and_what_is_missing(tmp_path):
    day = tmp_path / "day 1"
    (day / "b").mkdir(parents=True)
    for p in (day / "a.mp4", day / "b" / "c.mp4", day / "new.mov"):
        p.write_bytes(b"x")
    store_talk(day / "a.mp4")
    # An older transcript of the same file is not searched a second time.
    store_talk(day / "a.mp4", tid="t-00000000000a", created="2025-01-01")
    store_talk(day / "b" / "c.mp4", ["The lamp is here."], tid="t-00000000000b")
    store_talk(tmp_path / "gone.mp4", ["A lamp in Berlin."], tid="t-00000000000c")
    out = mcp_server.search_transcripts(["lamp from berlin", "drone"], folder=str(day))
    assert out["searched_files"] == 2 and out["queries_without_hits"] == ["drone"]
    assert out["not_transcribed"] == ["new.mov"]
    (hit,) = out["hits"]
    assert hit["words"] == "8.5 to 8.7" and hit["segments"] == [8] and hit["match"] == "phrase"
    seg = transcripts.transcript_segments(transcripts.require_transcript(TID))[8]
    assert (hit["start"], hit["end"]) == (round(seg.words[5].start, 2), round(seg.words[7].end, 2))
    everywhere = mcp_server.search_transcripts(["lamp"], limit=2)
    assert everywhere["hit_count"] == 3 and everywhere["more_hits"] == 1
    assert [f.get("file_missing", False) for f in everywhere["files"]] == [False, False, True]
    with pytest.raises(ValueError, match="needs letters"):
        mcp_server.search_transcripts(["?!"])


def test_search_without_transcripts_says_what_to_do(tmp_path):
    assert "scan_folder" in mcp_server.search_transcripts(["x"], folder=str(tmp_path))["note"]


# ── Translated captions ─────────────────────────────────────────────────────

def _line(i, text):
    return mcp_server.TranslatedLine(index=i, text=text)


def test_translation_in_batches_keeps_the_times(stored):
    start = mcp_server.translate_captions(language="tr", transcript_id=TID, limit=4)
    n = start["caption_count"]
    assert len(start["captions"]) == 4 and start["next_offset"] == 4 and start["missing"] == f"0-{n - 1}"
    assert start["captions"][2].startswith("[2] ") and "Why do 90" in start["captions"][2]
    did = start["draft_id"]
    part = mcp_server.translate_captions(draft_id=did, lines=[_line(i, f"Satır {i}") for i in range(n) if i != 5])
    assert part["missing"] == "5" and "path" not in part and "captions" not in part
    assert not list(stored.parent.glob("*.srt"))
    # Asking again from the start finds the work already done.
    assert mcp_server.translate_captions(language="tr", transcript_id=TID)["translated"] == n - 1
    done = mcp_server.translate_captions(draft_id=did, lines=[_line(5, "Işık şart."), _line(n - 1, "")])
    assert done["path"] == str(stored.parent / "talk.tr.srt") and done["cue_count"] == n - 1
    srt = open(done["path"], encoding="utf-8").read()
    assert "Işık şart." in srt and "Satır 0" in srt and f"Satır {n - 1}" not in srt
    draft = translation.load(did)
    from resolve_pilot.exporters.srt import _fmt_timestamp
    a, b, _ = draft["cues"][5]
    assert f"{_fmt_timestamp(a)} --> {_fmt_timestamp(b)}\nIşık şart." in srt


def test_translation_refuses_numbers_it_never_gave(stored):
    did = mcp_server.translate_captions(language="tr", transcript_id=TID)["draft_id"]
    for lines, why in (([_line(0, "a"), _line(500, "b")], "do not exist"),
                       ([_line(0, "a"), _line(0, "b")], "twice")):
        with pytest.raises(ValueError, match=why):
            mcp_server.translate_captions(draft_id=did, lines=lines)
    assert translation.load(did)["lines"] == {}
    for kw, why in (({"language": "../x", "transcript_id": TID}, "code like"),
                    ({"language": "tr"}, "one of them"), ({"draft_id": "../x"}, "Invalid"),
                    ({"language": "tr", "lines": [_line(0, "a")]}, "draft_id"),
                    ({"draft_id": did, "language": "de"}, "already knows")):
        with pytest.raises(ValueError, match=why):
            mcp_server.translate_captions(**kw)


def test_a_translation_nobody_can_read_in_time_is_named(stored):
    start = mcp_server.translate_captions(language="de", transcript_id=TID)
    lines = [_line(i, "Kurz.") for i in range(start["caption_count"])]
    lines[1] = _line(1, "Ein sehr langer Satz " * 8)
    out = mcp_server.translate_captions(draft_id=start["draft_id"], lines=lines)
    assert [f["index"] for f in out["too_fast"]] == [1]


def test_a_translated_cut_follows_the_plan_and_notices_when_it_changed(stored):
    pid = mcp_server.find_shorts(TID, make=[mcp_server.ShortIn(from_word="2", to_word="4", title="Fail")])[
        "shorts"][0]["plan_id"]
    start = mcp_server.translate_captions(language="tr", plan_id=pid)
    assert "0.0" in start["captions"][0] or "0.1" in start["captions"][0] or "0.2" in start["captions"][0]
    lines = [_line(i, "Evet.") for i in range(start["caption_count"])]
    done = mcp_server.translate_captions(draft_id=start["draft_id"], lines=lines)
    assert done["path"].endswith("Fail.tr.srt") and "warnings" not in done
    plan = store.load_plan(pid)
    plan.clips.pop(0)
    store.save_plan(plan, pid)
    late = mcp_server.translate_captions(draft_id=start["draft_id"], lines=lines)
    assert "has changed" in late["warnings"][0]


# ── B-roll ──────────────────────────────────────────────────────────────────

def _pieces(segments):
    return [Piece(w.start, w.end, w.text) for s in segments for w in s.words]


def test_jump_cuts_are_only_real_jumps_in_one_source():
    def plan(*clips, **kw):
        return RoughCutPlan("x", 25.0, clips=[RoughCutClip(p, a, d) for p, a, d in clips], **kw)
    # seamless, jump, other source, back again, reordered
    p = plan(("a", 0, 2), ("a", 2, 2), ("a", 6, 2), ("b", 0, 2), ("a", 9, 2), ("a", 1, 2))
    assert broll.jump_cuts(p) == [4.0, 10.0]
    assert broll.jump_cuts(plan(("a", 0, 2), ("a", 6, 2), default_transition_seconds=0.4)) == []


def test_a_place_covers_the_jump_cut_from_both_sides():
    segments, _, _ = talk(["We cut wood in the morning and then we clean the room."] * 4, pause=0.4)
    jump = 12.0
    slots = broll.suggest(_pieces(segments), [jump], per_minute=4)
    hit = next(s for s in slots if s.start < jump < s.end)
    assert hit.start <= jump - 0.6 and hit.end >= jump + 0.8 and 2 <= hit.end - hit.start <= 5
    assert hit.reasons[0] == "covers the jump cut at 12.00"
    starts, ends = {p.start for p in _pieces(segments)}, {p.end for p in _pieces(segments)}
    assert all(s.start in starts and s.end in ends and s.start >= 3.0 for s in slots)
    assert all(b.start - a.end >= 4.0 for a, b in zip(slots, slots[1:]))


def test_what_is_named_is_a_reason_and_other_footage_is_left_alone():
    segments, _, duration = talk([*["We cut wood in the morning."] * 5, "Then we drove to Berlin in March.",
                                  *["We cut wood in the morning."] * 5])
    slots = broll.suggest(_pieces(segments), per_minute=1.5)
    assert any("names Berlin, March" in r for s in slots for r in s.reasons)
    assert broll.suggest(_pieces(segments), keep_clear=[(0, duration)]) == []
    assert not any("names" in r for s in broll.suggest(_pieces(segments), language="de") for r in s.reasons)


def test_broll_tool_on_a_plan_and_on_a_file(stored):
    plan = mcp_server.plan_from_transcript(transcript_id=TID, segment_indices=[2, 3, 5, 8])
    out = mcp_server.suggest_broll(plan_id=plan["plan_id"], per_minute=10)
    assert out["times"] == "timeline" and out["jump_cuts"]
    assert out["places"] and out["places"][-1]["end"] <= plan["total_seconds"]
    covered = [j for j in out["jump_cuts"] if any(p["start"] < j < p["end"] for p in out["places"])]
    assert sorted(covered + out.get("jump_cuts_not_covered", [])) == out["jump_cuts"] and covered
    clip = out["place_with"]["clips"][0]
    mcp_server.ClipIn(**clip)                                   # append_clips takes it as it is
    assert clip["record_seconds"] == out["places"][0]["start"]
    raw = mcp_server.suggest_broll(transcript_id=TID)
    assert raw["times"] == "source" and "place_with" not in raw
    with pytest.raises(ValueError, match="one of them"):
        mcp_server.suggest_broll()


# ── The whole way, on a real file ───────────────────────────────────────────

@needs_ffmpeg
def test_a_short_renders_with_its_translated_captions(tmp_path):
    import subprocess
    src = tmp_path / "long talk.mp4"
    duration = store_talk(src)
    subprocess.run([FFMPEG, "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc=size=320x180:rate=25:duration={duration}", "-f", "lavfi", "-i",
                    f"sine=frequency=300:duration={duration}", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", str(src)], check=True)
    best = mcp_server.find_shorts(TID, min_seconds=10, max_seconds=20)["candidates"][0]
    short = mcp_server.find_shorts(TID, make=[mcp_server.ShortIn(
        from_word=best["from_word"], to_word=best["to_word"], title="Why")])["shorts"][0]
    assert "errors" not in short and short["seconds"] <= best["seconds"] + 0.5
    shown = mcp_server.render_preview(short["plan_id"], wait_seconds=120)
    info = mcp_server.probe_media(shown["path"])
    assert info["duration_seconds"] == pytest.approx(short["seconds"], abs=0.15)
    start = mcp_server.translate_captions(language="tr", plan_id=short["plan_id"])
    done = mcp_server.translate_captions(draft_id=start["draft_id"], lines=[
        _line(i, "Bir satır.") for i in range(start["caption_count"])])
    last = re.findall(r"--> (\d+):(\d+):(\d+),(\d+)", open(done["path"], encoding="utf-8").read())[-1]
    assert int(last[1]) * 60 + int(last[2]) + int(last[3]) / 1000 <= info["duration_seconds"] + 0.1
    assert mcp_server.export_fcpxml(short["plan_id"])["path"].endswith(".fcpxml")
