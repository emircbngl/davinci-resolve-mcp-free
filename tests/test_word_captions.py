"""Captions that light up the word being said: grouping, timing, drawing, and the tool."""
import shutil
import subprocess
import time

import pytest

from resolve_pilot.editorial import wordcut
from resolve_pilot.editorial.captions import Piece, WordCue
from resolve_pilot.exporters import word_captions as wc
from resolve_pilot.transcribe.whisper import Segment
from tests.conftest import FFMPEG
from tests.test_wordcut import LEVELS, SPEECH

needs_ffmpeg = pytest.mark.skipif(not (FFMPEG and shutil.which("ffprobe")), reason="ffmpeg not installed")
W, H, FPS = 320, 180, 10
YELLOW = (1.0, 0.85, 0.0)


def _pieces(text, each=0.3, start=0.0):
    return [Piece(start + i * each, start + (i + 1) * each, w) for i, w in enumerate(text.split())]


def _words(cues):
    return [[p.text for p in c.words] for c in cues]


def _lit(img, colour=YELLOW):
    """x positions of the opaque pixels in the highlight color."""
    want = tuple(round(v * 255) for v in colour)
    px, (w, h) = img.load(), img.size
    return [x for x in range(w) for y in range(h)
            if px[x, y][3] > 200 and all(abs(px[x, y][k] - want[k]) < 40 for k in range(3))]


def test_a_word_after_a_pause_starts_when_the_voice_comes_back():
    heard = wordcut.heard(SPEECH, LEVELS)
    assert SPEECH[3].words[0].start == 14.80                       # Whisper: inside the pause
    assert heard[3].words[0].start == pytest.approx(15.23, abs=0.02)
    assert heard[0].words[1].end == pytest.approx(1.62, abs=0.02)  # said until the pause, not to 1.30
    assert heard[0].words[4].start == SPEECH[0].words[4].start     # no pause there: left alone
    assert wordcut.heard(SPEECH, None) == SPEECH
    for seg in heard:
        assert all(w.start < w.end for w in seg.words)


def test_words_are_grouped_by_sentence_and_spread_evenly():
    cues = wc.make_cues(_pieces("bir iki üç dört beş altı. Yeni cümle burada."), wc.Style())
    # Six words at five a caption: three and three, not five and a last word alone.
    assert _words(cues) == [["bir", "iki", "üç"], ["dört", "beş", "altı."], ["Yeni", "cümle", "burada."]]
    assert all(a.end <= b.start for a, b in zip(cues, cues[1:]))
    one = wc.make_cues(_pieces("bir iki üç"), wc.Style(max_words=1))
    assert _words(one) == [["bir"], ["iki"], ["üç"]]


def test_a_caption_holds_only_what_fits_the_frame():
    wide = _pieces("görüntülenemeyenlerden bahsediyoruz arkadaşlar")
    upright = wc.make_cues(wide, wc.Style(width=1080, height=1920, max_lines=1))
    assert _words(upright) == [[w.text] for w in wide]
    assert len(wc.make_cues(wide, wc.Style(max_lines=2))) == 1


def test_words_light_up_in_turn_and_stacked_words_share_the_time():
    cue = WordCue(0.0, 2.0, [Piece(0.0, 0.5, "a"), Piece(1.0, 1.0, "b"), Piece(1.0, 1.4, "c"), Piece(1.6, 2.0, "d")])
    assert wc.onsets(cue, 10) == [0, 10, 13, 16]


def test_turkish_capitals():
    assert wc.upper("izin ılık", "tr") == "İZİN ILIK"
    assert wc.upper("izin", "en") == "IZIN" and wc.upper("straße", None) == "STRASSE"


def test_the_highlight_moves_from_word_to_word():
    s = wc.Style(width=W, height=H)
    cue = wc.make_cues(_pieces("bir iki üç"), s)[0]
    xs = [_lit(wc.draw(cue, i, s)) for i in range(3)]
    assert all(xs) and max(xs[0]) < min(xs[1]) and max(xs[1]) < min(xs[2])


def test_the_box_sits_behind_the_word_and_the_block_stays_in_the_frame():
    s = wc.Style(width=W, height=H, style="box", position=(0.0, 0.0))
    cue = wc.make_cues(_pieces("bir iki"), s)[0]
    img = wc.draw(cue, 0, s)
    box = _lit(img)
    assert len(box) > 100 and min(box) > 0
    assert img.getchannel("A").getbbox()[3] <= H


def test_a_word_wider_than_the_frame_is_set_smaller():
    s = wc.Style(width=360, height=640, size=0.2)
    cue = wc.make_cues(_pieces("çekoslovakyalılaştıramadıklarımızdan"), s)[0]
    left, _, right, _ = wc.draw(cue, 0, s).getchannel("A").getbbox()
    assert left > 0 and right < 360


def test_text_the_font_cannot_show_is_refused():
    with pytest.raises(ValueError, match="Right-to-left"):
        wc.make_cues(_pieces("مرحبا"), wc.Style())
    with pytest.raises(ValueError, match="font_path"):
        wc.make_cues(_pieces("hello \U000f1234\u0378 𒀀"), wc.Style())   # cuneiform: no text font has it
    with pytest.raises(ValueError, match="style"):
        wc.Style(style="sparkle").check()


# ── through the tool ────────────────────────────────────────────────────────

def _frame(path, n):
    from PIL import Image
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-vf", f"select=eq(n\\,{n})", "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "rgba", "-"], capture_output=True, check=True).stdout
    return Image.frombytes("RGBA", (W, H), raw)


@pytest.fixture
def plan(talk):
    from resolve_pilot import mcp_server
    tid = mcp_server.transcribe_audio(str(talk[0]), language="tr")["transcript_id"]
    out = mcp_server.plan_from_transcript(transcript_id=tid, segment_indices=[3, 0])
    return tid, out["plan_id"], out["total_seconds"]


@needs_ffmpeg
def test_captions_follow_the_plan(plan, talk):
    from resolve_pilot import mcp_server
    tid, pid, seconds = plan
    args = dict(plan_id=pid, width=W, height=H, fps=FPS, wait_seconds=60)
    out = mcp_server.make_word_captions(**args)
    assert out["status"] == "done" and out["warnings"] == [] and out["words"] == 12
    assert out["path"] == str(talk[0].parent / "Transcript_Roughcut_word_captions.mov")
    assert out["duration_seconds"] == pytest.approx(seconds, abs=1.5 / FPS)
    # Clip one starts just before "Hepsi" is heard (15.23 s in the file); clip two follows.
    clips = mcp_server.get_plan(pid)["clips"]
    said = 15.23 - clips[0]["in_seconds"]
    assert _frame(out["path"], round(said * FPS) + 1).getbbox() is not None
    if round(said * FPS) > 0:
        assert _frame(out["path"], 0).getchannel("A").getbbox() is None
    hello = _lit(_frame(out["path"], round((clips[0]["duration_seconds"] + 0.2) * FPS)))
    friends = _lit(_frame(out["path"], round((clips[0]["duration_seconds"] + 0.9) * FPS)))
    assert hello and friends and sum(hello) / len(hello) < sum(friends) / len(friends)
    # The same call again is the same file.
    assert mcp_server.make_word_captions(**args)["path"] == out["path"]


def test_what_cannot_be_captioned_is_said(plan, talk):
    from resolve_pilot import mcp_server
    tid, pid, _ = plan
    with pytest.raises(Exception, match="one of them"):
        mcp_server.make_word_captions()
    with pytest.raises(Exception, match="one of them"):
        mcp_server.make_word_captions(plan_id=pid, transcript_id=tid)
    plain = mcp_server.transcribe_audio(str(talk[0]), language="tr", word_timestamps=False)["transcript_id"]
    with pytest.raises(Exception, match="word_timestamps=true"):
        mcp_server.make_word_captions(plan_id=pid, transcript_ids=[plain])


@needs_ffmpeg
def test_place_collects_a_running_job_without_asking_resolve_again(plan, monkeypatch):
    """Once the job has placed its file, its own track is taken: asking again would refuse."""
    from resolve_pilot import mcp_server
    _, pid, seconds = plan
    calls = []

    def perform(lua, *_args, **_kw):
        calls.append(lua)
        if "overlay_target" in lua:
            assert len(calls) == 1
            return {"ok": True, "timeline": "Edit", "fps": FPS, "track": 3, "width": W, "height": H}
        time.sleep(0.2)
        return {"ok": True, "items": []}

    monkeypatch.setattr(mcp_server.control, "perform", perform)
    args = dict(plan_id=pid, place=mcp_server.OverlayPlace(start_seconds=2, track=3))
    assert mcp_server.make_word_captions(**args, wait_seconds=0)["status"] == "running"
    out = mcp_server.make_word_captions(**args, wait_seconds=60)
    assert out["status"] == "done" and out["placed"]["ok"] and (out["width"], out["fps"]) == (W, FPS)
    assert len(calls) == 2 and out["path"].split("/")[-1].split("\\")[-1] in calls[1]


@needs_ffmpeg
def test_a_whole_source_at_its_own_times(talk, monkeypatch):
    from resolve_pilot import analyzers, mcp_server
    from resolve_pilot.editorial import roughcut
    info = roughcut.probe_media("x")
    info.rotation = 90
    monkeypatch.setattr(analyzers, "probe_media_cached", lambda p: info)
    tid = mcp_server.transcribe_audio(str(talk[0]), language="tr")["transcript_id"]
    said = mcp_server._spoken_words(None, tid, [])
    assert (said["width"], said["height"]) == (1080, 1920)         # an upright phone clip
    assert said["pieces"][0].text == "Merhaba" and len(said["pieces"]) == sum(len(s.words) for s in SPEECH)
    out = mcp_server.make_word_captions(transcript_id=tid, width=W, height=H, fps=FPS, wait_seconds=60)
    assert out["duration_seconds"] == pytest.approx(info.duration_seconds, abs=0.1)


def test_segments_are_not_changed_in_place():
    seg = Segment(SPEECH[3].start, SPEECH[3].end, SPEECH[3].text, list(SPEECH[3].words))
    wordcut.heard([seg], LEVELS)
    assert seg.words[0].start == 14.80
