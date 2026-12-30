"""Where a separately recorded sound file lines up with a camera's own sound.

Both microphones hear the same talk, but differently, so the files are compared by when
the voice band gets louder, not by their samples. That finds the place to about 10 ms
anywhere in the recording. Then short stretches near the start and the end of the overlap
are compared sample by sample, which gives the exact offset and shows whether the two
clocks run at different speeds (cameras and recorders drift apart on long takes).
"""
from __future__ import annotations

import cmath
import math
import operator
import subprocess
import sys
from array import array
from dataclasses import dataclass
from pathlib import Path

from resolve_pilot import _ffmpeg
from resolve_pilot.analyzers.speech import HOP_SECONDS, voice_levels

_COARSE = 5                 # 10 ms blocks per coarse step: 20 a second
_FLOOR_DB = -60.0
_RATE = 8000
_FINE_SECONDS = 1.5
_FINE_REACH = 0.03
MIN_OVERLAP_SECONDS = 3.0
MIN_CONFIDENCE = 0.3


@dataclass(frozen=True)
class Sync:
    offset_seconds: float    # time in the sound file at the video's first frame (< 0: it started later)
    confidence: float        # correlation of the two loudness curves, 0-1
    speed: float             # seconds of the sound file per second of video
    drift_checked: bool      # whether two places far enough apart could be compared
    overlap_seconds: float


def _fft(x: list[complex]) -> list[complex]:
    n = len(x)
    if n == 1:
        return x
    even, odd = _fft(x[0::2]), _fft(x[1::2])
    step = -2j * math.pi / n
    turned = [cmath.exp(step * k) * o for k, o in enumerate(odd)]
    return [e + t for e, t in zip(even, turned)] + [e - t for e, t in zip(even, turned)]


def _rises(levels: list[float], step: int) -> list[float]:
    """How much louder each step is than the one before (dB), around zero."""
    v = [max(_FLOOR_DB, sum(levels[i:i + step]) / step) for i in range(0, len(levels) - step + 1, step)]
    d = [b - a for a, b in zip(v, v[1:])]
    mean = sum(d) / len(d) if d else 0.0
    return [x - mean for x in d]


def _similarity(a: list[float], b: list[float], lag: int) -> tuple[float, int]:
    """Normalised correlation of a[i] with b[i + lag], and how many points overlap."""
    start, end = max(0, -lag), min(len(a), len(b) - lag)
    if end <= start:
        return 0.0, 0
    x, y = a[start:end], b[start + lag:end + lag]
    power = math.sqrt(sum(map(operator.mul, x, x)) * sum(map(operator.mul, y, y)))
    return (sum(map(operator.mul, x, y)) / power if power > 0 else 0.0), end - start


def _coarse_lags(a: list[float], b: list[float], keep: int = 8) -> list[int]:
    """The likeliest lags, best first, from one FFT cross-correlation."""
    size = 1
    while size < len(a) + len(b):
        size *= 2
    fa = _fft([complex(v) for v in a] + [0j] * (size - len(a)))
    fb = _fft([complex(v) for v in b] + [0j] * (size - len(b)))
    # inverse transform of conj(A) * B, through the forward one
    product = [(p.conjugate() * q).conjugate() for p, q in zip(fa, fb)]
    c = [v.real for v in _fft(product)]
    lags = sorted(range(-(len(a) - 1), len(b)), key=lambda k: c[k % size], reverse=True)
    out: list[int] = []
    for k in lags[:400]:
        if all(abs(k - other) > 2 for other in out):
            out.append(k)
            if len(out) == keep:
                break
    return out


def _samples(path: Path, start: float, seconds: float) -> array:
    raw = subprocess.run(
        [_ffmpeg.binary(), "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", f"{max(0.0, start):.6f}",
         "-t", f"{seconds:.6f}", "-i", str(path), "-vn", "-map", "0:a:0", "-af", "highpass=f=250,lowpass=f=3400",
         "-ac", "1", "-ar", str(_RATE), "-f", "s16le", "-"],
        capture_output=True, timeout=300, check=True).stdout
    out = array("h")
    out.frombytes(raw[:len(raw) // 2 * 2])
    if sys.byteorder == "big":
        out.byteswap()
    return out


def _fine(video: Path, audio: Path, at: float, offset: float, speed: float = 1.0) -> float | None:
    """The offset at video time ``at``, sample by sample; None if the place is not telling.

    ``speed`` is how much longer the sound file is for the same moment, as far as known:
    without it a clock that is 0.1 % off (29.97 against 30) blurs the comparison."""
    reach = min(_FINE_REACH, at + offset)   # nothing to read before the file starts
    a = _samples(video, at, _FINE_SECONDS)
    b = _samples(audio, at + offset - reach, _FINE_SECONDS + 2 * reach)
    if speed != 1:
        b = array("h", (b[round(i * speed)] for i in range(int((len(b) - 1) / speed))))
        reach /= speed
    span = len(b) - len(a)
    if len(a) < _RATE or span <= 0:
        return None
    best, best_lag = 0.0, 0
    ea = sum(map(operator.mul, a, a))
    if not ea:
        return None
    for lag in range(span + 1):
        part = b[lag:lag + len(a)]
        dot = sum(map(operator.mul, a, part))
        if abs(dot) > best:          # a microphone can be wired the other way round
            best, best_lag = abs(dot), lag
    part = b[best_lag:best_lag + len(a)]
    eb = sum(map(operator.mul, part, part))
    if not eb or best / math.sqrt(ea * eb) < 0.3 or best_lag in (0, span):
        return None
    return offset - reach + best_lag / _RATE


def _near(a: list[float], b: list[float], at: float, offset: float, reach: int) -> tuple[float, float]:
    """(similarity, offset) of the best lag around ``offset``, from the 20 s after ``at``."""
    i = round(at / HOP_SECONDS)
    a = a[i:i + round(20 / HOP_SECONDS)]
    middle = i + round(offset / HOP_SECONDS)
    score, lag = max((_similarity(a, b, k)[0], k) for k in range(middle - reach, middle + reach + 1))
    return score, (lag - i) * HOP_SECONDS


def _loudest(levels: list[float], start: float, end: float) -> float:
    """Start of the loudest stretch of _FINE_SECONDS between two times."""
    n, hop = round(_FINE_SECONDS / HOP_SECONDS), 50
    lo, hi = round(start / HOP_SECONDS), round(end / HOP_SECONDS) - n
    if hi <= lo:
        return max(0.0, start)
    return max(range(lo, hi + 1, hop), key=lambda i: sum(levels[i:i + n])) * HOP_SECONDS


def find(video: str | Path, audio: str | Path) -> Sync:
    """Line ``audio`` up with the sound of ``video``. Raises ValueError if nothing matches."""
    v, a = Path(video).expanduser().resolve(), Path(audio).expanduser().resolve()
    lv, la = voice_levels(v), voice_levels(a)
    coarse_v, coarse_a = _rises(lv, _COARSE), _rises(la, _COARSE)
    need = MIN_OVERLAP_SECONDS / (HOP_SECONDS * _COARSE)
    if min(len(coarse_v), len(coarse_a)) < need:
        raise ValueError(f"Both files need at least {MIN_OVERLAP_SECONDS:g} s of sound to be compared.")
    scored = [(s * math.sqrt(n), k) for k in _coarse_lags(coarse_v, coarse_a)
              for s, n in [_similarity(coarse_v, coarse_a, k)] if n >= need]
    if not scored:
        raise ValueError("The two recordings do not overlap.")
    offset = max(scored)[1] * _COARSE * HOP_SECONDS

    start = max(0.0, -offset)
    end = min(len(lv) * HOP_SECONDS, len(la) * HOP_SECONDS - offset)
    overlap = end - start
    fine_v, fine_a = _rises(lv, 1), _rises(la, 1)
    part = min(overlap / 3, 60.0)
    t0 = _loudest(lv, start, start + part)
    # Over a long take the clocks can be apart by some 100 ppm, so each end is looked at by itself.
    reach = round(6 + 0.0003 * overlap / HOP_SECONDS)
    confidence, at_start = _near(fine_v, fine_a, t0, offset, reach)
    if confidence < MIN_CONFIDENCE:
        raise ValueError(f"The sound of {v.name} and {a.name} do not match (confidence {confidence:.2f}, "
                         f"{MIN_CONFIDENCE:g} needed). Are they from the same take?")
    first = _fine(v, a, t0, at_start)
    if overlap >= 30:
        t1 = _loudest(lv, end - part, end)
        sure, at_end = _near(fine_v, fine_a, t1, offset, reach)
        if sure >= MIN_CONFIDENCE and t1 - t0 >= 15:
            speed = 1 + (at_end - at_start) / (t1 - t0)      # to about 10 ms over the distance
            for _ in range(2):                               # and again with the better guess
                begin, last = _fine(v, a, t0, at_start, speed), _fine(v, a, t1, at_end, speed)
                if begin is None or last is None:
                    break
                speed = 1 + (last - begin) / (t1 - t0)
            else:
                return Sync(begin - (speed - 1) * t0, confidence, speed, True, overlap)
    return Sync(at_start if first is None else first, confidence, 1.0, False, overlap)
