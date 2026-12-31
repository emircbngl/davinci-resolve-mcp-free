"""The tools that make files with ffmpeg alone: run on generated media and measured."""
from __future__ import annotations

import json
import math
import random
import shutil
import struct
import subprocess
import wave

import pytest

from resolve_pilot import mcp_server
from resolve_pilot.analyzers import color_match, delivery, probe_media, sync
from resolve_pilot.editorial import subtitles
from resolve_pilot.exporters import finishing
from resolve_pilot.exporters.srt import SrtCue
from tests.conftest import FFMPEG, needs_ffmpeg

RATE = 16000


def _wav(path, samples, rate=RATE):
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(b"".join(struct.pack("<h", max(-32767, min(32767, round(s * 32767)))) for s in samples))
    return path


def _read(path):
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    return struct.unpack(f"<{len(raw) // 4}f", raw)


def _speech(seconds, seed=1):
    """Syllables of uneven length and loudness with pauses, in the voice band."""
    rng, out = random.Random(seed), []
    while len(out) < seconds * RATE:
        n, loud = int(rng.uniform(0.06, 0.3) * RATE), rng.uniform(0.1, 0.6)
        f, g = rng.uniform(300, 900), rng.uniform(1000, 2500)
        out += [loud * math.sin(math.pi * i / n) * (math.sin(2 * math.pi * f * i / RATE)
                + 0.5 * math.sin(2 * math.pi * g * i / RATE)) / 1.5 for i in range(n)]
        out += [0.0] * int(rng.choice([0.02, 0.05, 0.12, 0.6]) * RATE)
    return out[:int(seconds * RATE)]


def _far(samples, seed=9):
    """The same sound at a camera: quieter, duller, with noise."""
    rng, last, out = random.Random(seed), 0.0, []
    for s in samples:
        last += 0.5 * (0.35 * s - last)
        out.append(last + rng.gauss(0, 0.004))
    return out


def _video(path, wav, seconds, size="320x180", extra=()):
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25:duration={seconds}",
                    "-i", str(wav), *extra, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", str(path)],
                   check=True)
    return path


def _ffmpeg(*args):
    subprocess.run([FFMPEG, "-v", "error", "-y", *map(str, args)], check=True)


def _done(call):
    out = call()
    for _ in range(20):
        if out["status"] == "done":
            return out
        out = call()
    raise AssertionError(out)


# ── sync_audio ───────────────────────────────────────────────────────────────

@needs_ffmpeg
@pytest.mark.parametrize("offset", [3.217, -2.483])
def test_sync_finds_the_offset_whichever_started_first(tmp_path, offset):
    talk = _speech(26)
    at = round(3 * RATE)                       # the camera runs from 3 s to 18 s of the talk
    camera = _video(tmp_path / "cam.mov", _wav(tmp_path / "cam.wav", _far(talk[at:at + 15 * RATE])), 15)
    begin = at - round(offset * RATE)
    recorder = _wav(tmp_path / "rec.wav", talk[max(0, begin):] if begin >= 0 else [0.0] * -begin + talk)
    s = sync.find(camera, recorder)
    assert s.offset_seconds == pytest.approx(offset, abs=0.001) and s.confidence > 0.5
    assert not s.drift_checked and s.speed == 1.0          # too short to tell


@needs_ffmpeg
def test_sync_audio_writes_the_video_with_the_good_sound_in_place(tmp_path):
    talk = _speech(20)
    camera = _video(tmp_path / "cam.mov", _wav(tmp_path / "cam.wav", _far(talk[4 * RATE:14 * RATE])), 10)
    recorder = _wav(tmp_path / "rec.wav", talk)
    before = camera.read_bytes()
    out = _done(lambda: mcp_server.sync_audio(str(camera), str(recorder)))
    assert out["offset_seconds"] == pytest.approx(4.0, abs=0.001) and out["drift_ms"] is None
    assert "warning" not in out and camera.read_bytes() == before
    got, want = _read(out["path"]), talk[4 * RATE:14 * RATE]
    assert len(got) == pytest.approx(10 * RATE, abs=RATE / 25)
    n = min(len(got), len(want))
    # sample for sample the recorder's sound (48 kHz and back), not the camera's
    error = math.sqrt(sum((a - b) ** 2 for a, b in zip(got[:n], want[:n])) / sum(b * b for b in want[:n]))
    assert error < 0.25
    assert probe_media(out["path"]).video_codec == "h264"
    assert mcp_server.sync_audio(str(camera), str(recorder))["path"] == out["path"]     # no second file


@needs_ffmpeg
def test_sync_measures_and_takes_out_clock_drift(tmp_path):
    talk = _speech(64)
    camera = _wav(tmp_path / "cam.wav", _far(talk[:60 * RATE]))
    # a recorder whose clock runs 0.1 % fast: its file is longer than the talk was
    recorder = _wav(tmp_path / "rec.wav", talk, rate=RATE)
    slow = tmp_path / "slow.wav"
    _ffmpeg("-i", recorder, "-af", f"asetrate={round(RATE / 1.001)},aresample={RATE}", slow)
    s = sync.find(camera, slow)
    assert s.drift_checked and (s.speed - 1) * 1e6 == pytest.approx(1000, abs=60)
    out = tmp_path / "out.wav"
    assert finishing.write_synced(camera, slow, s, out, with_video=False)["drift_corrected"]
    again = sync.find(camera, out)
    assert abs(again.speed - 1) * 1e6 < 60 and abs(again.offset_seconds) < 0.002


@needs_ffmpeg
def test_sync_refuses_two_different_recordings(tmp_path):
    a, b = _wav(tmp_path / "a.wav", _speech(15, 1)), _wav(tmp_path / "b.wav", _speech(15, 2))
    with pytest.raises(ValueError, match="do not match"):
        mcp_server.sync_audio(str(a), str(b), with_video=False)
    assert sorted(p.name for p in tmp_path.glob("*.wav")) == ["a.wav", "b.wav"]     # nothing left behind


@needs_ffmpeg
def test_sync_says_which_part_the_recorder_missed(tmp_path):
    talk = _speech(16)
    camera = _wav(tmp_path / "cam.wav", _far(talk))
    recorder = _wav(tmp_path / "rec.wav", talk[2 * RATE:12 * RATE])
    out = _done(lambda: mcp_server.sync_audio(str(camera), str(recorder), with_video=False))
    assert out["offset_seconds"] == pytest.approx(-2, abs=0.001) and "6.0 s" in out["warning"]
    got = _read(out["path"])
    assert max(map(abs, got[:int(1.9 * RATE)])) < 0.001 and len(got) == pytest.approx(16 * RATE, abs=20)


# ── clean_audio ──────────────────────────────────────────────────────────────

def _level(samples, start, end):
    part = samples[int(start * RATE):int(end * RATE)]
    return 10 * math.log10(sum(x * x for x in part) / len(part) + 1e-12)


@needs_ffmpeg
def test_clean_audio_lowers_noise_and_hum_and_keeps_the_voice(tmp_path):
    rng = random.Random(3)
    voice = [0.0] * (2 * RATE) + _speech(8) + [0.0] * (2 * RATE)
    noisy = [v + rng.gauss(0, 0.01) + 0.05 * math.sin(2 * math.pi * 50 * i / RATE) for i, v in enumerate(voice)]
    src = _wav(tmp_path / "noisy.wav", noisy)
    out = _done(lambda: mcp_server.clean_audio(str(src), hum_hz=50))
    got = _read(out["path"])
    assert _level(got, 10.5, 11.5) < _level(noisy, 10.5, 11.5) - 15        # the pause, hum included
    assert abs(_level(got, 2, 10) - _level(voice, 2, 10)) < 2
    assert out["noise_floor_after_db"] < out["noise_floor_before_db"] - 6
    assert probe_media(out["path"]).duration_seconds == pytest.approx(12, abs=0.05)


# ── stabilize_clip, fill_frame, make_proxies ─────────────────────────────────

def _gray(path, n, w, h):
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-vf", f"select=eq(n\\,{n}),scale={w}:{h}",
                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, check=True)
    assert len(raw.stdout) == w * h
    return raw.stdout


@needs_ffmpeg
def test_stabilize_takes_out_most_of_the_shake(tmp_path):
    # A textured still scene, seen by a camera that sways and trembles as a hand does. (With
    # jolts of 12-25 pixels every frame, Ubuntu's ffmpeg 8.0.1 loses the scene now and then.)
    from PIL import Image, ImageChops
    rng, scene = random.Random(2), Image.new("L", (720, 420))
    for cells, amount in ((6, 0.4), (24, 0.3), (90, 0.2), (240, 0.1)):
        noise = Image.new("L", (cells, cells * 7 // 12))
        noise.putdata([rng.randrange(256) for _ in range(noise.width * noise.height)])
        noise = noise.resize(scene.size, Image.Resampling.BICUBIC).point(lambda v, k=amount: round(v * k))
        scene = ImageChops.add(scene, noise)
    scene.convert("RGB").save(tmp_path / "scene.png")
    src = tmp_path / "shaky.mp4"
    _ffmpeg("-loop", "1", "-framerate", "25", "-i", tmp_path / "scene.png", "-t", "3", "-vf",
            "crop=640:360:40+9*sin(n*0.7)+3*sin(n*1.9):30+7*cos(n*0.9)", "-pix_fmt", "yuv420p", src)
    out = _done(lambda: mcp_server.stabilize_clip(str(src), start_seconds=0.4, end_seconds=2.8))
    assert probe_media(out["path"]).video_codec == "prores"
    assert out["duration_seconds"] == pytest.approx(2.4)

    def moved(path):
        """Pixels the picture moves sideways from frame to frame, on average. (Pixel differences
        would also count the sharpening and scaling, which vary with the ffmpeg version.)"""
        columns = []
        for n in range(15, 35):
            f = _gray(path, n, 640, 36)
            columns.append([sum(f[x::640]) / 36 for x in range(640)])
        steps = []
        for a, b in zip(columns, columns[1:]):
            steps.append(abs(min(range(-30, 31), key=lambda d: sum(
                abs(a[x] - b[x + d]) for x in range(30, 610)))))
        return sum(steps) / len(steps)
    before, after = moved(src), moved(out["path"])
    assert before > 3 and after < before * 0.25


@needs_ffmpeg
def test_fill_frame_blur_keeps_the_whole_picture_and_crop_fills(tmp_path):
    src = tmp_path / "wide.mp4"
    _ffmpeg("-f", "lavfi", "-i", "color=c=black:size=640x360:rate=25:duration=1", "-vf",
            "drawbox=x=0:w=40:h=360:color=white:t=fill", "-pix_fmt", "yuv420p", src)
    blur = _done(lambda: mcp_server.fill_frame(str(src)))
    info = probe_media(blur["path"])
    assert (info.width, info.height) == (1080, 1920) and info.audio_codec is None
    w, h = 108, 192
    middle = _gray(blur["path"], 5, w, h)[96 * w:97 * w]
    assert middle[2] > 200 and middle[20] < 40                 # the white edge is still there, sharp
    left = _done(lambda: mcp_server.fill_frame(str(src), mode="crop", position=0))
    right = _done(lambda: mcp_server.fill_frame(str(src), mode="crop", position=1))
    assert _gray(left["path"], 5, w, h)[10 * w + 5] > 200       # fills to the top
    assert max(_gray(right["path"], 5, w, h)) < 40


@needs_ffmpeg
def test_a_failed_job_leaves_no_file(tmp_path):
    src = tmp_path / "wide.mp4"
    _ffmpeg("-f", "lavfi", "-i", "color=c=black:size=64x36:rate=25:duration=1", src)
    keep = tmp_path / "keep.mp4"
    keep.write_bytes(b"mine")
    with pytest.raises(ValueError, match="range is empty"):
        mcp_server.fill_frame(str(src), start_seconds=5)
    with pytest.raises(ValueError, match="range is empty"):
        mcp_server.fill_frame(str(src), start_seconds=5, out_path=str(keep), overwrite=True)
    with pytest.raises(ValueError, match="one of the sources"):
        mcp_server.fill_frame(str(src), out_path=str(src), overwrite=True)
    assert keep.read_bytes() == b"mine"
    assert sorted(p.name for p in tmp_path.iterdir() if p.is_file()) == ["keep.mp4", "wide.mp4"]


@needs_ffmpeg
def test_proxies_match_their_originals_and_are_made_once(tmp_path):
    shoot = tmp_path / "shoot"
    shoot.mkdir()
    a = _video(shoot / "A001.mov", _wav(tmp_path / "s.wav", _speech(2)), 2, "1280x720", ("-timecode", "10:20:30:05"))
    (shoot / "broken.mp4").write_bytes(b"no video")
    out = _done(lambda: mcp_server.make_proxies([str(shoot), str(a)], height=360))
    assert out["made"] == [str(shoot / "Proxy" / "A001.mov")]
    assert [f["path"] for f in out["failed"]] == [str(shoot / "broken.mp4")] and out["ok"] is False
    orig, small = probe_media(a), probe_media(out["made"][0])
    assert small.height == 360 and small.fps == orig.fps
    assert small.duration_seconds == pytest.approx(orig.duration_seconds, abs=0.01)
    tags = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", out["made"][0]],
                                     capture_output=True, text=True, check=True).stdout)["streams"]
    assert any((s.get("tags") or {}).get("timecode") == "10:20:30:05" for s in tags)
    again = _done(lambda: mcp_server.make_proxies([str(a)], height=360))
    assert again["made"] == [] and again["already_there"] == out["made"]


# ── match_color ──────────────────────────────────────────────────────────────

@needs_ffmpeg
def test_match_color_brings_a_cast_shot_back(tmp_path):
    from PIL import Image
    good = Image.new("RGB", (160, 90))
    good.putdata([(60 + x // 2, 50 + y, 90 + (x + y) // 4) for y in range(90) for x in range(160)])
    good.save(tmp_path / "good.png")
    cast = good.point([min(255, round(v * k + o)) for k, o in ((0.8, 10), (1.0, 0), (1.2, -5)) for v in range(256)])
    cast.save(tmp_path / "cast.png")
    m = color_match.match(tmp_path / "cast.png", tmp_path / "good.png")
    assert m.slope == pytest.approx([1.25, 1.0, 1 / 1.2], abs=0.02) and m.offset[0] < 0 < m.offset[2]
    assert m.distance_after < 1 < m.distance_before and not m.limited

    out = mcp_server.match_color(str(tmp_path / "cast.png"), str(tmp_path / "good.png"), make_lut=True)
    header = json.loads(out.content[0].text)
    assert header["slope"] == m.slope and out.content[-1].type == "image"
    # the LUT does what the numbers say, as ffmpeg applies it
    # (named without a folder: a Windows path cannot be written in a filter)
    shutil.copy(header["lut_path"], tmp_path / "match.cube")
    subprocess.run([FFMPEG, "-v", "error", "-y", "-i", "cast.png", "-vf", "lut3d=match.cube", "fixed.png"],
                   check=True, cwd=tmp_path)
    after = color_match.match(tmp_path / "fixed.png", tmp_path / "good.png")
    assert after.distance_before < 1.5


def test_match_color_says_when_the_shots_are_too_far_apart(tmp_path):
    from PIL import Image
    Image.new("RGB", (20, 20), (10, 10, 10)).save(tmp_path / "dark.png")
    Image.new("RGB", (20, 20), (240, 240, 240)).save(tmp_path / "bright.png")
    m = color_match.match(tmp_path / "dark.png", tmp_path / "bright.png")
    assert m.limited and m.offset == [0.3, 0.3, 0.3]


# ── check_delivery ───────────────────────────────────────────────────────────

@needs_ffmpeg
def test_check_delivery_passes_a_good_short_and_names_what_is_wrong(tmp_path):
    good, bad = tmp_path / "good.mp4", tmp_path / "bad.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1080x1920:rate=25:duration=4", "-f", "lavfi", "-i",
            "sine=frequency=1000:duration=4", "-af", "loudnorm=I=-14:TP=-1.5,aresample=48000", "-c:v", "libx264",
            "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", good)
    out = mcp_server.check_delivery(str(good), "shorts")
    assert out["ready"] and out["problems"] == [] and out["warnings"] == []
    assert out["measured"]["loudness_lufs"] == pytest.approx(-14, abs=1)

    _ffmpeg("-f", "lavfi", "-i", "color=c=black:size=640x360:rate=25:duration=1", "-f", "lavfi", "-i",
            "testsrc2=size=640x360:rate=25:duration=3", "-f", "lavfi", "-i", "sine=frequency=1000:duration=2",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v];[2:a]volume=-20dB[a]", "-map", "[v]", "-map", "[a]",
            "-pix_fmt", "yuv420p", bad)
    out = mcp_server.check_delivery(str(bad), "shorts")
    assert not out["ready"] and [p["check"] for p in out["problems"]] == ["shape"]
    assert {w["check"] for w in out["warnings"]} == {"size", "black start", "loudness", "picture and sound", "index"}


@needs_ffmpeg
def test_check_delivery_calls_a_silent_render_a_problem(tmp_path):
    f = tmp_path / "mute.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=25:duration=1", "-f", "lavfi", "-i",
            "anullsrc=r=48000:cl=stereo", "-shortest", "-pix_fmt", "yuv420p", "-preset", "ultrafast", f)
    assert [p["check"] for p in delivery.check(f, "youtube")["problems"]] == ["sound"]


# ── convert_subtitles ────────────────────────────────────────────────────────

SRT = "\ufeff1\r\n00:00:01,000 --> 00:00:03,500\r\nGünaydın İstanbul!\r\n\r\n2\r\n00:00:03,000 --> 00:00:03,900\r\n" \
      "<i>Bu cümle dokuz yüz milisaniyede okunmaz</i>\r\n\r\n3\r\n01:00:00,000 --> 01:00:02,000\r\nSon\r\n"


def test_subtitles_shift_untangle_and_flag_what_cannot_be_read(tmp_path):
    src = tmp_path / "talk.srt"
    src.write_bytes(SRT.encode())
    out = mcp_server.convert_subtitles(str(src), to="vtt", shift_seconds=-0.5)
    text = (tmp_path / "talk.vtt").read_text(encoding="utf-8")
    assert out["path"] == str(tmp_path / "talk.vtt") and out["overlaps_fixed"] == 1 and out["too_fast"] == [2]
    assert text.startswith("WEBVTT\n\n1\n00:00:00.500 --> 00:00:02.500\nGünaydın İstanbul!\n")
    assert "00:59:59.500 --> 01:00:01.500" in text
    assert subtitles.read(out["path"])[2].start == 3599.5                # and it reads back
    back = mcp_server.convert_subtitles(str(src))
    assert back["path"].endswith("talk (2).srt") and src.read_bytes() == SRT.encode()


def test_subtitles_follow_a_change_of_frame_rate_and_drop_what_falls_off(tmp_path):
    cues, dropped = subtitles.retime([SrtCue(1, 2, "a"), SrtCue(24, 48, "b")], 0, 25 / 24)
    assert (cues[1].start, cues[1].end, dropped) == (25, 50, 0)
    cues, dropped = subtitles.retime(cues, -10, 1)
    assert dropped == 1 and [c.text for c in cues] == ["b"]
    src = tmp_path / "a.srt"
    src.write_text(SRT, encoding="utf-8")
    with pytest.raises(ValueError, match="both"):
        mcp_server.convert_subtitles(str(src), from_fps=25)


def test_subtitles_in_another_encoding_are_not_guessed(tmp_path):
    src = tmp_path / "old.srt"
    src.write_bytes("1\n00:00:01,000 --> 00:00:02,000\nŞimdi\n".encode("cp1254"))
    with pytest.raises(ValueError, match="UTF-8"):
        subtitles.read(src)


def test_short_webvtt_times_are_read(tmp_path):
    src = tmp_path / "a.vtt"
    src.write_text("WEBVTT\n\n00:01.500 --> 00:03.000 align:start\nHi\n", encoding="utf-8")
    assert subtitles.read(src) == [SrtCue(1.5, 3.0, "Hi")]


@needs_ffmpeg
@pytest.mark.parametrize("noise", [0.002, 0.03])
def test_clean_audio_works_on_faint_and_on_loud_noise(tmp_path, noise):
    rng = random.Random(4)
    voice = _speech(5) + [0.0] * (2 * RATE)
    src = _wav(tmp_path / "n.wav", [v + rng.gauss(0, noise) for v in voice])
    before = _read(src)
    finishing.clean(src, tmp_path / "out.wav", "normal", None, False, False)
    got = _read(tmp_path / "out.wav")
    assert _level(got, 5.8, 6.8) < _level(before, 5.8, 6.8) - 8
    assert abs(_level(got, 0, 5) - _level(voice, 0, 5)) < 1
