"""mix_audio: speech on the loudness target, music down while someone speaks, sources untouched."""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from resolve_pilot import mcp_server

FFMPEG = shutil.which("ffmpeg")
pytestmark = pytest.mark.skipif(not (FFMPEG and shutil.which("ffprobe")), reason="ffmpeg not installed")


def _make(tmp_path):
    voice = tmp_path / "talk.wav"     # 3 kHz bursts: speaking 1 s, silent 1 s, for 12 s
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "aevalsrc='if(lt(mod(t,2),1),0.3*sin(2*PI*3000*t),0)':d=12:s=48000", str(voice)], check=True)
    song = tmp_path / "song.wav"      # a 200 Hz bed, 5 s: shorter than the talk, so it loops
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=200:duration=5:sample_rate=48000", str(song)], check=True)
    return voice, song


def _rms(path, start, dur, band=None) -> float:
    af = (f"bandpass=f={band}:width_type=q:w=4," if band else "") + "astats"
    err = subprocess.run([FFMPEG, "-hide_banner", "-nostats", "-ss", str(start), "-t", str(dur), "-i", str(path),
                          "-af", af, "-f", "null", "-"], capture_output=True, text=True).stderr
    return float(re.findall(r"RMS level dB: (-?[\d.]+|-inf)", err)[-1])


def _loudness(path) -> float:
    err = subprocess.run([FFMPEG, "-hide_banner", "-nostats", "-i", str(path), "-af",
                          "loudnorm=print_format=json", "-f", "null", "-"], capture_output=True, text=True).stderr
    return float(json.loads(err[err.rfind("{"):err.rfind("}") + 1])["input_i"])


def test_the_mix_lands_on_the_target_and_the_music_ducks_under_speech(tmp_path):
    voice, song = _make(tmp_path)
    out = mcp_server.mix_audio(str(voice), music_path=str(song), out_path=str(tmp_path / "mix.wav"))
    assert out["status"] == "done" and abs(out["loudness_lufs"] + 14) <= 1.0
    assert out["normalization"] == "linear"     # one gain from the first pass's measurement
    assert abs(_loudness(tmp_path / "mix.wav") + 14) <= 1.0
    # The music (200 Hz) in a speaking second against a silent one, away from the edges.
    speaking, silent = _rms(out["path"], 4.3, 0.5, 200), _rms(out["path"], 5.5, 0.4, 200)
    assert silent - speaking >= 6.0, (speaking, silent)
    # The song was 5 s and looped: the music is still there at 11 s.
    assert _rms(out["path"], 11.3, 0.4, 200) > -40
    # And it comes back in every pause: ffmpeg 6 dropped it for seconds at a time.
    pauses = [_rms(out["path"], t + 0.5, 0.4, 200) for t in range(1, 12, 2)]
    assert max(pauses) - min(pauses) < 3.0, pauses


def test_ducking_off_keeps_the_music_level(tmp_path):
    voice, song = _make(tmp_path)
    out = mcp_server.mix_audio(str(voice), music_path=str(song), out_path=str(tmp_path / "flat.wav"), ducking="off")
    assert abs(_rms(out["path"], 4.3, 0.5, 200) - _rms(out["path"], 5.5, 0.4, 200)) < 2.0


def test_speech_alone_is_brought_to_the_target(tmp_path):
    voice, _ = _make(tmp_path)
    out = mcp_server.mix_audio(str(voice), out_path=str(tmp_path / "voice.wav"), target_lufs=-16)
    assert abs(_loudness(out["path"]) + 16) <= 1.0 and out["music"] is None


def test_the_sources_are_never_written_over_and_a_repeat_is_not_a_new_file(tmp_path):
    voice, song = _make(tmp_path)
    before = voice.read_bytes()
    with pytest.raises(ValueError, match="sources"):
        mcp_server.mix_audio(str(voice), music_path=str(song), out_path=str(song), overwrite=True)
    assert voice.read_bytes() == before
    first = mcp_server.mix_audio(str(voice))                       # default name next to the source
    again = mcp_server.mix_audio(str(voice))
    assert first["path"] == again["path"]
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".wav") == ["song.wav", "talk.wav", "talk_mix.wav"]


def test_with_video_copies_the_picture_and_replaces_the_sound(tmp_path, media):
    out = mcp_server.mix_audio(str(media["clip"]), with_video=True, out_path=str(tmp_path / "clip.mp4"))
    probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", out["path"]],
                                      capture_output=True, text=True).stdout)["streams"]
    kinds = {s["codec_type"]: s["codec_name"] for s in probe}
    assert kinds == {"video": "h264", "audio": "aac"}
