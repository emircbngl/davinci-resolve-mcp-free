from resolve_pilot.studio_api import actions


class Timeline:
    def GetName(self):
        return "scratch"

    def GetSetting(self, key):
        return {"timelineResolutionWidth": "1920", "timelineResolutionHeight": "1080",
                "timelineFrameRate": "24"}.get(key, "")


class Project:
    def __init__(self):
        self.jobs = ["unrelated"]
        self.changes = []

    def GetCurrentRenderFormatAndCodec(self):
        return {"format": "mov", "codec": "H264"}

    def LoadRenderPreset(self, name):
        return True

    def GetSetting(self, key):
        return None

    def SetRenderSettings(self, settings):
        self.changes.append(settings)
        return True

    def SetCurrentRenderFormatAndCodec(self, fmt, codec):
        self.restored_format = (fmt, codec)
        return True

    def AddRenderJob(self):
        self.jobs.append("mine")
        return "mine"

    def StartRendering(self, job):
        return True

    def GetRenderJobStatus(self, job):
        return {"JobStatus": "Complete"}

    def DeleteRenderJob(self, job):
        self.jobs.remove(job)
        return True


def test_studio_render_resets_dimensions_and_removes_only_own_job(monkeypatch):
    p = Project()
    monkeypatch.setattr(actions, "_current_project", lambda: p)
    monkeypatch.setattr(actions, "_current_timeline", Timeline)
    result = actions.render_current_timeline(start=True, cleanup_after_render=True)
    assert result["ok"] and result["job_deleted"]
    assert result["reset"]["width"] == 1920 and result["reset"]["height"] == 1080
    assert p.changes[-1] == {"FormatWidth": 1920, "FormatHeight": 1080, "FrameRate": 24}
    assert p.restored_format == ("mov", "H264") and p.jobs == ["unrelated"]
