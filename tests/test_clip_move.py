"""animate_clip: a zoom / pan move rendered outside Resolve (exporters/clip_move.py), and the
tool that reads the clip from Resolve and lays the move over it (through the Lua mock)."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from PIL import Image

from resolve_pilot import bridge, control, mcp_server
from resolve_pilot.exporters import clip_move as cm
from resolve_pilot.lua_snippets import library as lua
from tests.conftest import FFMPEG, needs_ffmpeg

W, H = 640, 360


def _make(path: Path, vf: str, extra: list[str] | None = None, size: str = f"{W}x{H}") -> str:
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=black:s={size}:r=24:d=3",
                    "-vf", vf, *(extra or ["-c:v", "libx264", "-pix_fmt", "yuv420p"]), str(path)], check=True)
    return str(path)


@pytest.fixture(scope="module")
def square(tmp_path_factory):
    """A white 64x64 square in the middle of black, 3 s at 24 fps."""
    d = tmp_path_factory.mktemp("move")
    return _make(d / "square.mp4", f"drawbox=x={W // 2 - 32}:y={H // 2 - 32}:w=64:h=64:color=white:t=fill")


def _frames(path: str, w: int = W, h: int = H) -> list[tuple[int, int, int, int] | None]:
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                         capture_output=True, check=True).stdout
    n = w * h
    return [Image.frombytes("L", (w, h), raw[i:i + n]).point(lambda v: 255 if v > 128 else 0).getbbox()
            for i in range(0, len(raw), n)]


def _mid(box) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


@needs_ffmpeg
def test_a_zoom_grows_the_middle_and_keeps_it_there(square, tmp_path):
    out = cm.render(cm.Move(square, 0.5, 2.0, 24, W, H, 1.0, 2.0), tmp_path / "zoom.mov")
    assert out["frames"] == 48 and out["codec"] == "ProRes 422 HQ"
    boxes = _frames(out["path"])
    assert len(boxes) == 48
    widths = [b[2] - b[0] for b in boxes]
    assert abs(widths[0] - 64) <= 2 and abs(widths[-1] - 128) <= 2
    assert widths == sorted(widths)            # only ever closer
    assert all(abs(_mid(b)[0] - W / 2) <= 1 and abs(_mid(b)[1] - H / 2) <= 1 for b in boxes)


@needs_ffmpeg
def test_a_pan_follows_the_asked_points_to_a_pixel_from_the_first_frame(square, tmp_path):
    # At 2x, the picture's middle sits (0.5 - c) * 2 * W right of the frame's middle.
    out = cm.render(cm.Move(square, 0, 2.0, 24, W, H, 2.0, 2.0, (0.4, 0.5), (0.6, 0.5), "linear"),
                    tmp_path / "pan.mov")
    boxes = _frames(out["path"])
    for n, b in enumerate(boxes):
        c = 0.4 + 0.2 * n / 47
        assert abs(_mid(b)[0] - (W / 2 + (0.5 - c) * 2 * W)) <= 1, n


@needs_ffmpeg
def test_easings_differ_where_they_should(square, tmp_path):
    def widths(easing):
        out = cm.render(cm.Move(square, 0, 2.0, 24, W, H, 1.0, 3.0, easing=easing), tmp_path / f"{easing}.mov")
        boxes = _frames(out["path"])
        return [boxes[n][2] - boxes[n][0] for n in (12, 24, 36)]
    linear, ease_in, ease_out, both = (widths(e) for e in ("linear", "ease_in", "ease_out", "ease_in_out"))
    assert ease_in[1] < linear[1] < ease_out[1]
    assert both[0] < linear[0] and both[2] > linear[2]   # slow out of the start, slow into the end


@needs_ffmpeg
def test_sideways_tagged_and_hlg_sources_come_out_upright_with_their_tags(tmp_path):
    # A tall box in a clip tagged 90°: ffmpeg (and Resolve, measured) show it turned, so
    # the box is wide in the frame. 10-bit and the HLG tags are kept.
    tall = _make(tmp_path / "tall.mov", "drawbox=x=300:y=100:w=40:h=160:color=white:t=fill,"
                 "setparams=color_trc=arib-std-b67:color_primaries=bt2020:colorspace=bt2020nc",
                 ["-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le"])
    turned = tmp_path / "turned.mov"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-display_rotation", "90", "-i", tall, "-c", "copy",
                    str(turned)], check=True)
    assert cm.probe(str(turned))["width"] == H
    out = cm.render(cm.Move(str(turned), 0, 0.5, 24, W, H, 1.0, 1.0), tmp_path / "upright.mov")
    b = _frames(out["path"])[0]
    assert (b[2] - b[0]) > 2 * (b[3] - b[1])
    tags = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=pix_fmt,color_transfer,color_primaries", "-of", "csv=p=0", out["path"]],
                          capture_output=True, text=True, check=True).stdout.strip()
    assert tags == "yuv422p10le,arib-std-b67,bt2020"


def test_bad_moves_are_refused():
    for kwargs, msg in (({"zoom_to": 0.5}, "zoom"), ({"center_to": (2, 0)}, "center"),
                        ({"easing": "bounce"}, "easing"), ({"width": 641}, "even")):
        with pytest.raises(ValueError, match=msg):
            cm.Move(**{"source": "x", "in_seconds": 0, "duration": 1, "fps": 24, "width": W,
                       "height": H, **kwargs}).check()


# ── the tool, through the Lua mock ───────────────────────────────────────────

@pytest.fixture
def no_studio(monkeypatch):
    monkeypatch.setattr(control, "studio_status", lambda refresh=False: (False, "Free edition"))


def _clip_on_new_timeline(path: str, in_seconds: float) -> None:
    bridge.exec_lua(f"mock.media_info = {{[{lua.lua_string(path)}] = {{fps = 24, frames = 72}}}}")
    got = bridge.exec_lua(lua.snippet_append_clips(
        [{"path": path, "in_seconds": in_seconds, "duration_seconds": 1.5, "media": "video"}],
        new_timeline="Move")).result
    assert got["ok"], got


@needs_ffmpeg
def test_animate_clip_lays_the_move_over_the_clip_from_its_own_range(live_bridge, square, tmp_path,
                                                                     no_studio):
    _clip_on_new_timeline(square, 0.5)
    out = mcp_server.animate_clip(index=0, zoom_to=2.0, out_path=str(tmp_path / "m.mov"), wait_seconds=60)
    assert out["status"] == "done" and out["warnings"] == []
    placed = out["placed"]["clips"][0]["items"][0]
    assert placed["track_index"] == 2 and placed["start_seconds"] == 0 and placed["duration_seconds"] == 1.5
    assert out["frames"] == 36 and out["width"] == 1920 and out["height"] == 1080
    assert out["source_in_seconds"] == 0.5   # the clip's own range, from GetLeftOffset
    # The same call again is the same file, not a second render.
    assert mcp_server.animate_clip(index=0, zoom_to=2.0, out_path=str(tmp_path / "m.mov"))["path"] == out["path"]


@needs_ffmpeg
def test_animate_clip_says_what_the_file_leaves_out(live_bridge, square, tmp_path, no_studio):
    _clip_on_new_timeline(square, 0)
    bridge.exec_lua('local it = rp.timeline():GetItemListInTrack("video", 1)[1] '
                    'it:SetProperty("ZoomX", 1.5) it:SetProperty("FlipX", true)')
    out = mcp_server.animate_clip(index=0, out_path=str(tmp_path / "w.mov"), wait_seconds=60)
    assert len(out["warnings"]) == 1
    assert "FlipX, ZoomX" in out["warnings"][0]


def test_animate_clip_dynamic_zoom_on_and_off(live_bridge, no_studio):
    on = mcp_server.animate_clip(index=0, mode="dynamic_zoom")
    assert on["ok"] and on["dynamic_zoom"] is True
    off = mcp_server.animate_clip(index=0, mode="dynamic_zoom", remove=True)
    assert off["ok"] and off["dynamic_zoom"] is False
    assert mcp_server.animate_clip(index=99, mode="dynamic_zoom")["ok"] is False


def test_animate_clip_refuses_a_clip_without_a_readable_file(live_bridge, no_studio, monkeypatch):
    # Said before asking for ffmpeg: a title or a missing file is not cured by installing it
    # (and CI's macOS runner has no ffmpeg).
    monkeypatch.setattr(mcp_server.shutil, "which", lambda name: None)
    out = mcp_server.animate_clip(index=0)   # the mock's clips point at files that are not there
    assert out["ok"] is False and "no source file" in out["error"]
    with pytest.raises(ValueError, match="remove_clips"):
        mcp_server.animate_clip(index=0, remove=True)
