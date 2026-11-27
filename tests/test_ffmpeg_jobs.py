"""Background _jobs.run execution and <50s default waits for ffmpeg tools (#5)."""
from __future__ import annotations

import inspect
import json
import threading

import pytest

from resolve_pilot import control, mcp_server
from resolve_pilot.analyzers import Beat, SceneCut
from resolve_pilot.analyzers import quality as quality_mod
from tests.conftest import needs_ffmpeg


def test_every_default_wait_and_perform_timeout_stays_under_50_seconds():
    sig_perform = inspect.signature(control.perform)
    assert sig_perform.parameters["timeout"].default <= 45.0

    for name in (
        "setup_bridge",
        "render_preview",
        "transcribe_audio",
        "read_video",
        "scan_folder",
        "detect_scenes",
        "detect_beats",
        "analyze_quality",
        "scene_frames",
        "render_status",
    ):
        fn, _ = mcp_server._TOOLS[name]
        sig = inspect.signature(fn)
        assert "wait_seconds" in sig.parameters, f"{name} missing wait_seconds"
        default = sig.parameters["wait_seconds"].default
        assert 0.0 <= default <= 45.0, f"{name} wait_seconds default={default} exceeds 45s"


def test_detect_scenes_runs_as_background_job_and_returns_identical_result_on_poll(monkeypatch):
    gate = threading.Event()
    calls = []

    def slow_detect(path, threshold=10.0, **_kw):
        calls.append((path, threshold))
        gate.wait(timeout=5.0)
        return [SceneCut(pts_seconds=1.5, score=42.0), SceneCut(pts_seconds=4.0, score=18.5)]

    monkeypatch.setattr(mcp_server.analyzers, "detect_scenes", slow_detect)
    first = mcp_server.detect_scenes("/fake/video.mp4", threshold=12.0, limit=1, wait_seconds=0.0)
    assert first["status"] == "running"
    assert first["job_id"]
    assert "detect_scenes" in (first.get("next_step") or first.get("hint") or "")
    gate.set()
    done = mcp_server.detect_scenes("/fake/video.mp4", threshold=12.0, limit=1, wait_seconds=5.0)
    assert "status" not in done
    assert done == {"count": 2, "returned": 1, "cuts": [{"pts_seconds": 1.5, "score": 42.0}]}
    assert len(calls) == 1


def test_detect_beats_runs_as_background_job_and_polls_to_completion(monkeypatch):
    gate = threading.Event()

    def slow_beats(path, min_seconds_between=0.2, energy_threshold_db=-25.0):
        gate.wait(timeout=5.0)
        return [Beat(pts_seconds=0.5, strength=0.9), Beat(pts_seconds=1.0, strength=0.8),
                Beat(pts_seconds=1.5, strength=0.7), Beat(pts_seconds=2.0, strength=0.4)]

    monkeypatch.setattr(mcp_server.analyzers, "detect_beats", slow_beats)
    first = mcp_server.detect_beats("/fake/song.wav", min_strength=0.5, wait_seconds=0.0)
    assert first["status"] == "running" and first["job_id"]
    gate.set()
    done = mcp_server.detect_beats("/fake/song.wav", min_strength=0.5, wait_seconds=5.0)
    assert done["count"] == 3
    assert done["tempo_bpm_estimate"] == pytest.approx(120.0)
    assert done["beats"] == [[0.5, 0.9], [1.0, 0.8], [1.5, 0.7]]


def test_analyze_quality_runs_as_background_job_and_polls_to_completion(monkeypatch):
    gate = threading.Event()

    def slow_quality(path, *, window_seconds=30.0, merge_gap_seconds=0.5):
        gate.wait(timeout=5.0)
        spans = [quality_mod.Span(1.0, 3.0, "silence", 1.0), quality_mod.Span(4.0, 4.2, "black", 0.8)]
        return spans, {"duration": 10.0, "detectors_ran": ["silencedetect"], "detectors_skipped": []}

    monkeypatch.setattr(mcp_server.analyzers, "analyze_quality", slow_quality)
    first = mcp_server.analyze_quality("/fake/clip.mov", min_seconds=0.5, wait_seconds=0.0)
    assert first["status"] == "running" and first["job_id"]
    gate.set()
    done = mcp_server.analyze_quality("/fake/clip.mov", min_seconds=0.5, wait_seconds=5.0)
    assert done["counts"] == {"silence": 1}
    assert done["spans"] == [{"start": 1.0, "end": 3.0, "kind": "silence", "score": 1.0}]


@needs_ffmpeg
def test_scene_frames_and_detect_scenes_poll_and_cache_with_real_ffmpeg(media, monkeypatch):
    gate = threading.Event()
    real_detect = mcp_server.analyzers.detect_scenes
    runs = []

    def gated_detect(path, threshold=10.0, **kw):
        runs.append(str(path))
        gate.wait(timeout=5.0)
        return real_detect(path, threshold=threshold, **kw)

    monkeypatch.setattr(mcp_server.analyzers, "detect_scenes", gated_detect)
    clip = str(media["clip"])

    running = mcp_server.scene_frames(clip, wait_seconds=0.0)
    header = json.loads(running.content[0].text)
    assert header["status"] == "running" and header["job_id"]
    assert len(running.content) == 1

    gate.set()
    finished = mcp_server.scene_frames(clip, wait_seconds=30.0)
    fin_header = json.loads(finished.content[0].text)
    assert fin_header["ok"] is True and fin_header["scene_count"] == 2
    assert any(b.type == "image" for b in finished.content[1:])

    # Cached scene cuts are reused on subsequent calls without re-running scdet unless refresh=True.
    cached = mcp_server.detect_scenes(clip)
    assert any(abs(c["pts_seconds"] - 3.0) < 0.1 for c in cached["cuts"])
    assert len(runs) == 1
    mcp_server.detect_scenes(clip, refresh=True)
    assert len(runs) == 2


def test_plan_from_scenes_and_add_quality_markers_answer_running_instead_of_blocking(monkeypatch):
    gate = threading.Event()

    def slow_detect(path, threshold=10.0, **_kw):
        gate.wait(timeout=5.0)
        return [SceneCut(pts_seconds=2.0, score=30.0)]

    def slow_quality(path, *, window_seconds=30.0, merge_gap_seconds=0.5):
        gate.wait(timeout=5.0)
        return [quality_mod.Span(1.0, 3.0, "silence", 1.0)], {
            "duration": 10.0, "detectors_ran": [], "detectors_skipped": []}

    monkeypatch.setattr(mcp_server, "ANALYSIS_WAIT", 0.0)
    monkeypatch.setattr(mcp_server.analyzers, "detect_scenes", slow_detect)
    monkeypatch.setattr(mcp_server.analyzers, "analyze_quality", slow_quality)
    plan = mcp_server.plan_from_scenes("/fake/plan-source.mp4")
    assert plan["status"] == "running" and "plan_from_scenes" in plan["next_step"]
    markers = mcp_server.add_quality_markers("/fake/marker-source.mov")
    assert markers["status"] == "running" and "add_quality_markers" in markers["next_step"]
    gate.set()
    # The same background job serves detect_scenes too: it finishes there.
    done = mcp_server.detect_scenes("/fake/plan-source.mp4", wait_seconds=5.0)
    assert done["cuts"] == [{"pts_seconds": 2.0, "score": 30.0}]
    assert mcp_server.analyze_quality("/fake/marker-source.mov", wait_seconds=5.0)["counts"] == {
        "silence": 1}


def test_render_status_caps_each_call_inside_client_timeouts(monkeypatch):
    import time

    calls = []

    def always_rendering(code, studio_fn, prefer="auto", timeout=45.0):
        calls.append(1)
        return {"ok": True, "channel": "bridge", "rendering": True, "jobs": []}

    monkeypatch.setattr(mcp_server.control, "perform", always_rendering)
    monkeypatch.setattr(mcp_server, "RENDER_STATUS_MAX_WAIT", 0.3)
    began = time.monotonic()
    out = mcp_server.render_status(wait_seconds=600)
    assert time.monotonic() - began < 2.0
    assert out["done"] is False and calls
