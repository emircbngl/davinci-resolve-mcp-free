"""make_shorts: from a talk to finished vertical files, measured on the files."""
import subprocess
from pathlib import Path

import pytest

from resolve_pilot import mcp_server
from resolve_pilot.analyzers.media import probe_media
from resolve_pilot.editorial import store
from resolve_pilot.exporters import shorts_video
from tests.conftest import FFMPEG, needs_ffmpeg
from tests.test_smart_editing import TID, store_talk

LINES = ["Neden herkes ışığı yanlış kurar?", "Önce pencereyi kapatın.", "Sonra tek lamba yakın.", "Hepsi bu kadar."]
Short = mcp_server.ShortIn


def film(path, seconds, size="640x360", left="red", right="blue", audio=True):
    """Left half one colour, right half another, with a quiet tone."""
    w, h = map(int, size.split("x"))
    sound = ["-f", "lavfi", "-i", f"sine=frequency=300:sample_rate=48000:duration={seconds},volume=0.1"] if audio else []
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"color={left}:s={size}:r=25:d={seconds},drawbox=x={w // 2}:y=0:w={w // 2}:h={h}:color={right}:t=fill",
                    *sound, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)], check=True)


@pytest.fixture
def talk(tmp_path):
    src = tmp_path / "söyleşi.mp4"
    film(src, store_talk(src, LINES, language="tr"))
    return src


def picture(path, at):
    from PIL import Image
    raw = subprocess.run([FFMPEG, "-v", "error", "-ss", str(at), "-i", str(path), "-frames:v", "1", "-vf", "scale=108:192",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    return Image.frombytes("RGB", (108, 192), raw)


def yellow(img):
    return sum(n * (r > 180 and g > 150 and b < 90) for n, (r, g, b) in img.getcolors(maxcolors=1 << 16))


@needs_ffmpeg
def test_a_talk_becomes_vertical_captioned_files_at_the_right_level(talk):
    make = [Short(from_word="0", to_word="1", title="Işık"), Short(from_word="2", to_word="3")]
    out = mcp_server.make_shorts(transcript_id=TID, make=make, wait_seconds=120)
    assert out["status"] == "done" and out["ok"] and out["made"] == 2
    first, second = out["shorts"]
    assert first["path"] == str(talk.parent / "Shorts" / "Işık.mp4") and second["title"].startswith("Sonra tek")
    for s in out["shorts"]:
        info = probe_media(s["path"])
        plan = store.load_plan(s["plan_id"])
        assert (info.width, info.height, info.fps, info.video_codec) == (1080, 1920, 25.0, "h264")
        assert info.duration_seconds == pytest.approx(plan.total_seconds, abs=0.09)
        assert s["ready"] is True and s["warnings"] == [] and s["loudness_lufs"] == pytest.approx(-14, abs=1)
    img = picture(first["path"], 0.5)
    assert img.getpixel((20, 96))[0] > 180 and img.getpixel((88, 96))[2] > 180     # the whole picture is there
    assert yellow(img) > 20                                                         # and a lit word
    assert sorted(p.name for p in (talk.parent / "Shorts").iterdir()) == sorted(
        [Path(first["path"]).name, Path(second["path"]).name])        # nothing half done beside them
    assert mcp_server.make_shorts(transcript_id=TID, make=make)["shorts"] == out["shorts"]    # a repeat makes nothing


@needs_ffmpeg
def test_an_edited_plan_can_be_cropped_to_one_side_without_captions(talk):
    pid = mcp_server.find_shorts(TID, make=[Short(from_word="1", to_word="1", title="Pencere")])["shorts"][0]["plan_id"]
    out = mcp_server.make_shorts(plan_ids=[pid], mode="crop", position=1, captions_style="none", wait_seconds=120)
    row = out["shorts"][0]
    assert row["plan_id"] == pid and row["captions"] == 0
    img = picture(row["path"], 0.3)
    assert img.getpixel((5, 20))[2] > 180 and img.getpixel((100, 170))[2] > 180 and yellow(img) == 0


@needs_ffmpeg
def test_one_short_that_fails_does_not_stop_the_other(talk, monkeypatch):
    real = shorts_video.render

    def render(plan, out, *a, **k):
        if plan.title == "Bozuk":
            raise RuntimeError("disk full")
        return real(plan, out, *a, **k)
    monkeypatch.setattr(shorts_video, "render", render)
    out = mcp_server.make_shorts(transcript_id=TID, wait_seconds=120, make=[
        Short(from_word="0", to_word="0", title="Bozuk"), Short(from_word="1", to_word="1", title="Sağlam")])
    bad, good = out["shorts"]
    assert out["ok"] is False and out["made"] == 1 and "disk full" in bad["error"] and good["ready"]
    assert [p.name for p in (talk.parent / "Shorts").iterdir()] == ["Sağlam.mp4"]
    with pytest.raises(RuntimeError, match="disk full"):
        mcp_server.make_shorts(transcript_id=TID, make=[Short(from_word="0", to_word="0", title="Bozuk")])


@needs_ffmpeg
def test_what_cannot_work_is_said_before_rendering(tmp_path):
    src = tmp_path / "mute.mp4"
    film(src, store_talk(src, LINES), audio=False)
    before = list(store.plans_dir().glob("*.json"))
    with pytest.raises(ValueError, match="no sound"):
        mcp_server.make_shorts(transcript_id=TID, make=[Short(from_word="0", to_word="1")])
    with pytest.raises(ValueError, match="Pass transcript_id with make"):
        mcp_server.make_shorts(transcript_id=TID)
    assert list(store.plans_dir().glob("*.json")) == before and not (tmp_path / "Shorts").exists()


@pytest.mark.parametrize("size, rotation, mode, frame", [
    ((3840, 2160), 0, "crop", (3414, 1920)), ((3840, 2160), 0, "blur", (1080, 608)),
    ((1920, 1080), 90, "blur", (1080, 1920)), ((640, 360), 0, "crop", (640, 360))])
def test_the_cut_is_joined_at_the_size_the_vertical_picture_needs(monkeypatch, size, rotation, mode, frame):
    from resolve_pilot.analyzers import MediaInfo
    from resolve_pilot.editorial.roughcut import RoughCutClip, RoughCutPlan
    info = MediaInfo(path="a", duration_seconds=9, width=size[0], height=size[1], fps=25.0, video_codec="h264",
                     audio_codec="aac", sample_rate=48000, channels=2, bit_rate=None, container="mov", rotation=rotation)
    monkeypatch.setattr(shorts_video, "probe_media_cached", lambda p: info)
    plan = RoughCutPlan(title="x", fps=25, width=1080, height=1920, clips=[RoughCutClip("a", 0, 1)])
    cut = shorts_video.source_frame(plan, mode)
    assert (cut.width, cut.height) == frame and (plan.width, plan.height) == (1080, 1920)
