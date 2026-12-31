"""ffmpeg from Homebrew, for a server started by an app opened from the Dock."""
import os
import shutil

import pytest

from resolve_pilot import _paths


@pytest.fixture
def mac(tmp_path, monkeypatch):
    system, brew = tmp_path / "system", tmp_path / "brew"
    for folder in (system, brew):
        folder.mkdir()
    monkeypatch.setattr(_paths.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(_paths, "_MAC_TOOL_DIRS", (str(brew), str(tmp_path / "missing")))
    monkeypatch.setenv("PATH", str(system))
    return system, brew


def _tools(folder):
    for name in ("ffmpeg", "ffprobe"):
        exe = folder / (name + (".exe" if os.name == "nt" else ""))
        exe.write_text("")
        exe.chmod(0o755)


def test_homebrews_ffmpeg_is_found_with_a_short_path(mac):
    system, brew = mac
    _tools(brew)
    assert shutil.which("ffmpeg") is None
    _paths.find_mac_tools()
    assert os.path.dirname(shutil.which("ffmpeg")) == str(brew)
    assert os.environ["PATH"].split(os.pathsep) == [str(system), str(brew)]


def test_a_path_that_finds_ffmpeg_is_left_alone(mac):
    system, brew = mac
    _tools(system)
    _tools(brew)
    _paths.find_mac_tools()
    assert os.environ["PATH"] == str(system)


def test_other_systems_are_left_alone(mac, monkeypatch):
    system, brew = mac
    _tools(brew)
    monkeypatch.setattr(_paths.platform, "system", lambda: "Linux")
    _paths.find_mac_tools()
    assert os.environ["PATH"] == str(system)
