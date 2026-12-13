"""thumbnail_candidates: each scene's sharpest, best-exposed frame; blur and black lose."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from resolve_pilot import mcp_server
from resolve_pilot.analyzers import thumbnails as thumbs
from resolve_pilot.analyzers.thumbnails import FrameScore

FFMPEG = shutil.which("ffmpeg")


def test_parse_pairs_each_samples_brightness_with_its_detail():
    luma = "frame:0 pts:0 pts_time:0\nlavfi.signalstats.YAVG=120.5\nframe:1 pts:1 pts_time:0.5\nlavfi.signalstats.YAVG=30\n"
    edge = "frame:0 pts:0 pts_time:0\nlavfi.signalstats.YMIN=0\nlavfi.signalstats.YAVG=5.5\n"
    assert thumbs.parse(luma, edge) == [FrameScore(0.0, 120.5, 5.5)]   # 0.5 s has no detail value


def test_the_sharp_frame_of_a_scene_wins_and_the_transition_is_skipped():
    scores = [FrameScore(0.1, 118, 9.0),     # sharpest, but inside the cut's transition
              FrameScore(1.0, 118, 2.0), FrameScore(2.0, 118, 6.0)]
    assert thumbs.rank(scores, [0.0], [3.0], 3)[0]["seconds"] == 2.0


def test_exposure_counts_when_detail_is_equal_and_black_scenes_are_left_out():
    scores = [FrameScore(1, 30, 5.0), FrameScore(2, 118, 5.0),      # scene 0: dark vs well exposed
              FrameScore(5, 0, 0.0), FrameScore(6, 0, 0.0)]         # scene 1: black
    picks = thumbs.rank(scores, [0.0, 4.0], [4.0, 8.0], 5)
    assert [(p["scene"], p["seconds"]) for p in picks] == [(0, 2)]


def test_best_scenes_come_first_and_count_is_kept():
    scores = [FrameScore(1, 118, 2.0), FrameScore(5, 118, 8.0), FrameScore(9, 118, 4.0)]
    picks = thumbs.rank(scores, [0, 4, 8], [4, 8, 12], 2)
    assert [p["scene"] for p in picks] == [1, 2]


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
def test_a_real_video_picks_the_sharp_scene_over_the_blurred_and_the_black(tmp_path):
    clip = tmp_path / "three scenes.mp4"
    subprocess.run([
        FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=24:duration=3",
        "-f", "lavfi", "-i", "color=c=black:size=320x240:rate=24:duration=3",
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=24:duration=3,boxblur=10",
        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]", "-map", "[v]",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip)], check=True)
    out = mcp_server.thumbnail_candidates(str(clip), count=3, layout="separate", width=160)
    header = json.loads(out.content[0].text)
    picks = header["candidates"]
    assert picks[0]["scene"] == 0 and 0.3 <= picks[0]["seconds"] <= 2.7
    assert all(p["scene"] != 1 for p in picks)              # the black scene is no candidate
    assert [b.type for b in out.content].count("image") == len(picks)


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
def test_a_10_bit_clip_is_measured_on_the_8_bit_scale(tmp_path):
    # Found on a real iPhone HLG clip: brightness came out 2.39 (of 1) and exposure counted 0.
    clip = tmp_path / "ten bit.mov"
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=gray:size=320x240:rate=24:duration=1", "-pix_fmt", "yuv420p10le",
                    "-c:v", "prores_ks", str(clip)], check=True)
    lumas = [f.luma for f in thumbs.score_frames(clip)]
    assert lumas and all(100 < y < 150 for y in lumas)


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
def test_media_with_letters_outside_the_windows_code_page_is_read(tmp_path, monkeypatch):
    # Windows decodes a child's output as cp1252 unless told otherwise; ffprobe repeats the
    # file name in its JSON, so a name with Ł or č raised UnicodeDecodeError there.
    import subprocess as sp

    from resolve_pilot import analyzers

    monkeypatch.setattr(sp, "_text_encoding", lambda: "cp1252")
    clip = tmp_path / "Łódź ćwiczenie ō.mp4"
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc=size=160x120:rate=24:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(clip)], check=True)
    info = analyzers.probe_media(str(clip))
    assert info.video_codec == "h264" and info.duration_seconds > 0.5
    assert thumbs.score_frames(clip)
