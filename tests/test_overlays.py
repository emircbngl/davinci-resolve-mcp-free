import json
import shutil
import subprocess

import pytest

from resolve_pilot.exporters import overlays as o
from tests.conftest import FFMPEG

needs_ffmpeg = pytest.mark.skipif(not (FFMPEG and shutil.which("ffprobe")), reason="ffmpeg not installed")
W, H = 320, 180


def _render(tmp_path, kind, **kw):
    out = tmp_path / f"{kind}.mov"
    o.render(o.Spec(kind=kind, width=W, height=H, fps=10, duration=kw.pop("duration", 3.0), **kw), out, FFMPEG)
    return out


def _frame(path, n):
    """Frame n as rows of (r, g, b, a)."""
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-vf", f"select=eq(n\\,{n})", "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "rgba", "-"], capture_output=True, check=True).stdout
    assert len(raw) == W * H * 4
    return [[tuple(raw[(y * W + x) * 4:(y * W + x) * 4 + 4]) for x in range(W)] for y in range(H)]


def _alpha(rows, x0=0, y0=0, x1=W, y1=H):
    return sum(rows[y][x][3] for y in range(y0, y1) for x in range(x0, x1))


def _opaque_xs(rows, above=128):
    return [x for y in range(H) for x in range(W) if rows[y][x][3] > above]


@needs_ffmpeg
def test_overlays_are_prores_4444_with_alpha(tmp_path):
    out = _render(tmp_path, "progress_bar", duration=1.0)
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                                      "stream=codec_name,pix_fmt,width,height", "-of", "json", str(out)],
                                     capture_output=True, text=True, check=True).stdout)["streams"][0]
    assert info["codec_name"] == "prores" and info["pix_fmt"].startswith("yuva")
    assert (info["width"], info["height"]) == (W, H)


@needs_ffmpeg
def test_lower_third_slides_in_from_the_left_and_leaves(tmp_path):
    out = _render(tmp_path, "lower_third", text="Emir Cebeci", subtitle="Kapadokya · Gün 1")
    first, held, last = _frame(out, 0), _frame(out, 15), _frame(out, 29)
    assert _alpha(first) == 0                                     # still off screen
    bottom_left, top_right = _alpha(held, 0, H // 2, W // 2, H), _alpha(held, W // 2, 0, W, H // 2)
    assert bottom_left > 0 and top_right == 0                     # in place, bottom left, nothing elsewhere
    assert _alpha(last) < _alpha(held) / 4                        # almost gone again
    # the accent strip is the band's left edge, at the 6 % mark once in place
    row = held[H - round(0.14 * H) - 3]
    first_opaque = next(x for x in range(W) if row[x][3] > 200)
    assert abs(first_opaque - round(0.06 * W)) <= 1 and row[first_opaque][0] > 200


@needs_ffmpeg
def test_text_pop_grows_from_nothing_in_the_middle(tmp_path):
    out = _render(tmp_path, "text_pop", text="Günaydın İstanbul!")
    assert _alpha(_frame(out, 0)) == 0
    # 0.1 s in: faint (alpha 0.2) and smaller; it overshoots past full size before settling
    early, held = _opaque_xs(_frame(out, 1), above=0), _opaque_xs(_frame(out, 15), above=0)
    assert 0 < max(early) - min(early) < (max(held) - min(held)) * 0.9
    assert abs((max(held) + min(held)) / 2 - W / 2) <= 3          # centred by default


@needs_ffmpeg
def test_progress_bar_fills_with_time(tmp_path):
    out = _render(tmp_path, "progress_bar", duration=2.0)   # 20 frames
    for n in (4, 9, 19):
        row = _frame(out, n)[H - 1]
        filled = sum(1 for px in row if px[3] > 200 and px[0] > 200 and px[2] < 100)
        assert abs(filled - W * (n + 1) / 20) <= 2


def test_counter_counts_from_start_to_end_and_settles():
    s = o.Spec(kind="counter", start_value=0, end_value=2500, duration=4.0, suffix=" km")
    values = [o.counter_value(s, t / 10) for t in range(41)]
    assert values[0] == 0 and values == sorted(values) and values[20] < 2500
    assert o.counter_value(s, s.duration - s.anim) == 2500 and values[-1] == 2500   # settled before it leaves
    assert o.counter_text(s, 1250.4) == "1,250 km"
    assert o.counter_text(o.Spec(kind="counter", decimals=1, prefix="€"), 3.14) == "€3.1"


def test_bad_specs_are_refused(tmp_path):
    with pytest.raises(ValueError, match="needs text"):
        o.Spec(kind="lower_third").check()
    with pytest.raises(ValueError, match="even"):
        o.Spec(kind="counter", width=321).check()
    with pytest.raises(ValueError, match="kind"):
        o.Spec(kind="spinner").check()
    with pytest.raises(FileNotFoundError):
        o.font(str(tmp_path / "missing.ttf"), 20)
