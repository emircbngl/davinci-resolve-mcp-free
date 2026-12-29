"""Regression cases for render receipts, without a live Resolve."""
from unittest.mock import Mock

import pytest

from resolve_pilot import bridge, control, mcp_server as server
from resolve_pilot.studio_api import actions
from tests.conftest import needs_luajit


@pytest.mark.parametrize("states", [[], ["Ready"], ["Complete", "Ready"], ["Failed"], ["Cancelled"]])
def test_legacy_call_still_reports_an_idle_queue(monkeypatch, states):
    jobs = [{"job_id": str(i), "status": status} for i, status in enumerate(states)]
    reply = dict(channel="bridge", ok=True, rendering=False, jobs=jobs)
    monkeypatch.setattr(control, "perform", lambda *args: dict(reply))
    assert server.render_status() == dict(reply, done=True)


def test_legacy_wait_keeps_polling_while_busy(monkeypatch):
    replies = iter([True, False])
    monkeypatch.setattr(control, "perform", lambda *args: {
        "channel": "bridge", "ok": True, "rendering": next(replies), "jobs": []})
    monkeypatch.setattr(server.time, "sleep", lambda _: None)
    assert server.render_status(1, "bridge")["done"] is True


def test_manual_receipt_never_claims_completion():
    result = server.render_status(channel="manual")
    assert "lua_code" in result and "done" not in result


def test_missing_job_id_does_not_fall_back_to_queue():
    with pytest.raises(ValueError):
        server.render_status(job_id="  ")


@needs_luajit
def test_rejected_start_keeps_the_job_and_other_jobs_do_not_mask_it(live_bridge):
    bridge.exec_lua("function mock.project:StartRendering() return false end")
    job = server.queue_render(channel="bridge", start=True)
    assert job["job_id"] and job["status"] == "Ready"
    assert not job["ok"] and not job["started"] and not job["rendering"]
    server.queue_render(channel="bridge", custom_name="other")
    result = server.render_status(job_id=job["job_id"], channel="bridge")
    assert result["queue_idle"] and not result["done"] and result["succeeded"] is None
    assert [j["job_id"] for j in result["jobs"]] == [job["job_id"]]
    missing = server.render_status(job_id="absent", channel="bridge")
    assert not missing["ok"] and missing["status"] == "missing" and not missing["done"]


@pytest.mark.parametrize("state,success", [("Complete", True), ("Failed", False), ("Cancelled", False)])
def test_terminal_job_ignores_other_work(monkeypatch, state, success):
    monkeypatch.setattr(control, "perform", lambda *args: {
        "channel": "bridge", "ok": True, "rendering": True,
        "jobs": [{"job_id": "selected", "status": state}]})
    result = server.render_status(job_id="selected", wait_seconds=1)
    assert result["done"] and result["succeeded"] is success and result["ok"] is success


def test_studio_refused_start_and_selected_status(monkeypatch):
    p = Mock()
    p.AddRenderJob.return_value = "mine"
    p.StartRendering.return_value = False
    p.GetRenderJobStatus.return_value = {"JobStatus": "Ready"}
    p.GetRenderJobList.return_value = [{"JobId": "other"}, {"JobId": "mine"}]
    p.IsRenderingInProgress.return_value = False
    monkeypatch.setattr(actions, "_current_project", lambda: p)
    monkeypatch.setattr(actions, "_current_timeline", Mock)
    result = actions.render_current_timeline(start=True)
    assert result["job_id"] == "mine" and not result["rendering"] and not result["ok"]
    p.StartRendering.assert_called_once_with("mine")
    p.GetRenderJobStatus.reset_mock()
    assert len(actions.render_jobs_status("mine")["jobs"]) == 1
    p.GetRenderJobStatus.assert_called_once_with("mine")


@needs_luajit
def test_render_can_finish_before_the_first_poll(live_bridge):
    bridge.exec_lua('function mock.project:GetRenderJobStatus() return {JobStatus="Complete"} end')
    job = server.queue_render(channel="bridge", start=True)
    assert job["ok"] and job["started"] and not job["rendering"]
    assert server.render_status(channel="bridge", job_id=job["job_id"])["succeeded"]
