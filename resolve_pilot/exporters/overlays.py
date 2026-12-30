"""Animated graphics made outside Resolve: a lower third, a counter, a progress bar, a title
that pops in. Each is a ProRes 4444 .mov with alpha, ready to lay over the edit on V2+.

Frames are drawn with Pillow and encoded by ffmpeg. ffmpeg's own drawtext is not used:
the Homebrew build has no FreeType (measured on macOS, 2026-12), and many others lack it too.
Positions follow add_title: [x, y] in 0-1, origin bottom-left; sizes are fractions of the
frame height.
"""

from __future__ import annotations

import platform
import subprocess
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

KINDS = ("lower_third", "counter", "progress_bar", "text_pop")

_FONT_FILES = {
    "Darwin": ["/System/Library/Fonts/Supplemental/Arial Bold.ttf",
               "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"],
    "Windows": ["C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/segoeuib.ttf"],
    "Linux": ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"],
}


def _image_lib():
    from PIL import Image, ImageDraw, ImageFont
    return Image, ImageDraw, ImageFont


def font(path: str | None, px: int):
    """The font at ``path``, else a bold system font, else Pillow's own (all FreeType)."""
    _, _, image_font = _image_lib()
    if path:
        p = Path(path).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"font file not found: {path}")
        return image_font.truetype(str(p), px)
    for candidate in _FONT_FILES.get(platform.system(), []):
        if Path(candidate).is_file():
            return image_font.truetype(candidate, px)
    return image_font.load_default(size=px)


def ease_out(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return 1 - (1 - x) ** 3


def ease_in_out(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return 4 * x ** 3 if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2


def ease_out_back(x: float) -> float:
    x = min(1.0, max(0.0, x))
    c = 1.70158
    return 1 + (c + 1) * (x - 1) ** 3 + c * (x - 1) ** 2


@dataclass(frozen=True)
class Spec:
    kind: str
    width: int = 1920
    height: int = 1080
    fps: float = 30.0
    duration: float = 4.0
    text: str = ""
    subtitle: str = ""
    start_value: float = 0.0
    end_value: float = 100.0
    decimals: int = 0
    prefix: str = ""
    suffix: str = ""
    color: tuple[float, float, float] = (1.0, 1.0, 1.0)
    accent: tuple[float, float, float] = (0.95, 0.35, 0.2)
    size: float | None = None
    position: tuple[float, float] | None = None
    animation_seconds: float = 0.5
    font_path: str | None = None

    def check(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if self.kind in ("lower_third", "text_pop") and not self.text.strip():
            raise ValueError(f"{self.kind} needs text")
        if not (16 <= self.width <= 7680 and 16 <= self.height <= 4320):
            raise ValueError("width and height must be 16-7680 x 16-4320")
        if self.width % 2 or self.height % 2:
            raise ValueError("width and height must be even")
        if not (1 <= self.fps <= 120 and 0.2 <= self.duration <= 600):
            raise ValueError("fps must be 1-120 and duration 0.2-600 s")
        if self.size is not None and not 0 < self.size <= 1:
            raise ValueError("size is a fraction of the frame height, 0-1")
        if self.position is not None and any(not 0 <= v <= 1 for v in self.position):
            raise ValueError("position is [x, y] in 0-1, origin bottom-left")
        if not 0 <= self.decimals <= 4:
            raise ValueError("decimals must be 0-4")

    @property
    def frames(self) -> int:
        return max(1, round(self.duration * self.fps))

    @property
    def anim(self) -> float:
        return min(self.animation_seconds, self.duration / 3)


def _rgb(c: tuple[float, float, float], a: float = 1.0) -> tuple[int, int, int, int]:
    return (round(c[0] * 255), round(c[1] * 255), round(c[2] * 255), round(a * 255))


def _faded(img, alpha: float):
    if alpha >= 1:
        return img
    out = img.copy()
    out.putalpha(img.getchannel("A").point(lambda v: round(v * max(0.0, alpha))))
    return out


def _text_image(s: Spec, text: str, px: int, colour: tuple[float, float, float]):
    image, image_draw, _ = _image_lib()
    f = font(s.font_path, px)
    box = image_draw.Draw(image.new("RGBA", (1, 1))).textbbox((0, 0), text, font=f)
    img = image.new("RGBA", (max(1, box[2] - box[0]), max(1, box[3] - box[1])), (0, 0, 0, 0))
    image_draw.Draw(img).text((-box[0], -box[1]), text, font=f, fill=_rgb(colour))
    return img


def counter_value(s: Spec, t: float) -> float:
    """The number shown at ``t``: counts while the overlay holds, settled before it leaves."""
    span = max(1e-6, s.duration - s.anim)
    return s.start_value + (s.end_value - s.start_value) * ease_in_out(t / span)


def counter_text(s: Spec, value: float) -> str:
    return f"{s.prefix}{value:,.{s.decimals}f}{s.suffix}"


def _envelope(s: Spec, t: float) -> tuple[float, float]:
    """(in, out) progress 0-1 of the entrance and the exit at ``t``."""
    a = max(1e-6, s.anim)
    leave = ease_out((t - (s.duration - a)) / a) if t > s.duration - a else 0.0
    return ease_out(t / a), leave


def _frames(s: Spec) -> Iterator[bytes]:
    image, image_draw, _ = _image_lib()
    w, h = s.width, s.height
    blank = image.new("RGBA", (w, h), (0, 0, 0, 0))

    if s.kind == "lower_third":
        px = round((s.size or 0.055) * h)
        title = _text_image(s, s.text, px, s.color)
        sub = _text_image(s, s.subtitle, round(px * 0.6), s.color) if s.subtitle.strip() else None
        pad = round(px * 0.45)
        strip = max(4, round(px * 0.14))
        gap = round(pad * 0.6)
        band_w = strip + pad * 2 + max(title.width, sub.width if sub else 0)
        band_h = pad * 2 + title.height + (sub.height + gap if sub else 0)
        band = image.new("RGBA", (band_w, band_h), _rgb((0, 0, 0), 0.72))
        image_draw.Draw(band).rectangle([0, 0, strip - 1, band_h - 1], fill=_rgb(s.accent))
        texts = image.new("RGBA", (band_w, band_h), (0, 0, 0, 0))
        texts.alpha_composite(title, (strip + pad, pad))
        if sub:
            texts.alpha_composite(sub, (strip + pad, pad + title.height + gap))
        x0, y0 = s.position or (0.06, 0.14)
        left, top = round(x0 * w), round((1 - y0) * h) - band_h
        for i in range(s.frames):
            enter, leave = _envelope(s, i / s.fps)
            shift = (1 - enter) + leave            # 0 = in place, 1 = out past the left edge
            frame = blank.copy()
            x = round(left - shift * (left + band_w))
            if x + band_w > 0:
                frame.paste(band, (x, top))         # onto a blank frame: copied as is, clipped at the edge
                text_alpha = min(1.0, max(0.0, enter * 1.6 - 0.6)) * (1 - leave)
                if text_alpha > 0:
                    layer = blank.copy()
                    layer.paste(_faded(texts, text_alpha), (x, top))
                    frame.alpha_composite(layer)
            yield frame.tobytes()
    elif s.kind == "counter":
        f = font(s.font_path, round((s.size or 0.12) * h))
        cx, cy = s.position or (0.5, 0.5)
        for i in range(s.frames):
            t = i / s.fps
            enter, leave = _envelope(s, t)
            frame = blank.copy()
            image_draw.Draw(frame).text((round(cx * w), round((1 - cy) * h)),
                                        counter_text(s, counter_value(s, t)), font=f,
                                        fill=_rgb(s.color, enter * (1 - leave)), anchor="mm")
            yield frame.tobytes()
    elif s.kind == "progress_bar":
        bar_h = max(2, round((s.size or 0.012) * h))
        y = s.position[1] if s.position else 0.0
        top = min(h - bar_h, round((1 - y) * h) - bar_h)
        for i in range(s.frames):
            frame = blank.copy()
            draw = image_draw.Draw(frame)
            draw.rectangle([0, top, w - 1, top + bar_h - 1], fill=_rgb((1, 1, 1), 0.25))
            filled = round(w * (i + 1) / s.frames)
            draw.rectangle([0, top, filled - 1, top + bar_h - 1], fill=_rgb(s.accent))
            yield frame.tobytes()
    else:  # text_pop
        full = _text_image(s, s.text, round((s.size or 0.1) * h), s.color)
        cx, cy = s.position or (0.5, 0.5)
        a = max(1e-6, s.anim)
        for i in range(s.frames):
            t = i / s.fps
            enter, leave = _envelope(s, t)
            scale = max(0.01, (0.3 + 0.7 * ease_out_back(t / a)) * (1 - 0.2 * leave))
            alpha = min(1.0, t / a) * (1 - leave)
            frame = blank.copy()
            if alpha > 0:
                img = full.resize((max(1, round(full.width * scale)), max(1, round(full.height * scale))),
                                  image.Resampling.LANCZOS)
                frame.paste(_faded(img, alpha), (round(cx * w - img.width / 2), round((1 - cy) * h - img.height / 2)))
            yield frame.tobytes()


def encode(frames: Iterable[bytes], width: int, height: int, fps: float, out: Path,
           ffmpeg: str = "ffmpeg", timeout: float = 900.0) -> None:
    """Write RGBA frames to ``out`` as ProRes 4444 with alpha."""
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba",
           "-s", f"{width}x{height}", "-framerate", f"{fps:g}", "-i", "-",
           "-c:v", "prores_ks", "-profile:v", "4", "-pix_fmt", "yuva444p10le", "-vendor", "apl0",
           "-f", "mov", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        try:
            for frame in frames:
                proc.stdin.write(frame)
        except BrokenPipeError:
            pass   # ffmpeg stopped early: its error is read below
        proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        proc.wait(timeout=timeout)
    except BaseException:
        proc.kill()
        proc.wait()
        raise
    if proc.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        raise RuntimeError(f"ffmpeg could not write the overlay: {err.strip()[-400:]}")


def render(s: Spec, out: Path, ffmpeg: str = "ffmpeg", timeout: float = 900.0) -> dict:
    """Write ``s`` to ``out`` as ProRes 4444 with alpha; returns what was written."""
    s.check()
    encode(_frames(s), s.width, s.height, s.fps, out, ffmpeg, timeout)
    return {"path": str(out), "kind": s.kind, "width": s.width, "height": s.height, "fps": s.fps,
            "duration_seconds": round(s.frames / s.fps, 3), "frames": s.frames,
            "codec": "ProRes 4444 with alpha"}
