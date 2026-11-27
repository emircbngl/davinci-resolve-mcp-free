"""Detecting the installed DaVinci Resolve version and edition (Free vs Studio) on macOS."""
from __future__ import annotations

import plistlib
from pathlib import Path

from resolve_pilot import control, mcp_server, resolve_app


def _make_bundle(
    app: Path,
    *,
    short_version: str = "21.2.0",
    bundle_name: str = "DaVinci Resolve",
    display_name: str | None = None,
    bundle_id: str = "com.blackmagic-design.DaVinciResolve",
    executable: str = "Resolve",
    proxy_generator: str | None = None,
) -> Path:
    contents = app / "Contents"
    contents.mkdir(parents=True, exist_ok=True)
    info = {
        "CFBundleShortVersionString": short_version,
        "CFBundleName": bundle_name,
        "CFBundleDisplayName": display_name or bundle_name,
        "CFBundleIdentifier": bundle_id,
        "CFBundleExecutable": executable,
    }
    with open(contents / "Info.plist", "wb") as f:
        plistlib.dump(info, f)
    if proxy_generator:
        apps_dir = contents / "Applications"
        apps_dir.mkdir(parents=True, exist_ok=True)
        (apps_dir / proxy_generator).write_text("", encoding="utf-8")
    return app


def test_studio_at_standard_bundle_path_is_detected_from_info_plist(monkeypatch, tmp_path):
    """Blackmagic installs Studio to /Applications/DaVinci Resolve/DaVinci Resolve.app."""
    app = _make_bundle(
        tmp_path / "DaVinci Resolve" / "DaVinci Resolve.app",
        short_version="21.2.0",
        bundle_name="DaVinci Resolve Studio",
    )
    monkeypatch.setattr(resolve_app.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(resolve_app, "MAC_RESOLVE_APPS", (app,))
    monkeypatch.setattr(resolve_app, "_running_bundle", lambda: None, raising=False)
    assert resolve_app.installed() == ("21.2.0", True)
    assert resolve_app.file_bridge_possible(*resolve_app.installed()) is True


def test_studio_at_standard_bundle_path_is_detected_from_bundled_proxy_generator(monkeypatch, tmp_path):
    """Studio ships Contents/Applications/Blackmagic Proxy Generator (Free ships ... Lite)."""
    app = _make_bundle(
        tmp_path / "DaVinci Resolve" / "DaVinci Resolve.app",
        short_version="21.2.0",
        bundle_name="DaVinci Resolve",
        proxy_generator="Blackmagic Proxy Generator",
    )
    monkeypatch.setattr(resolve_app.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(resolve_app, "MAC_RESOLVE_APPS", (app,))
    monkeypatch.setattr(resolve_app, "_running_bundle", lambda: None, raising=False)
    assert resolve_app.installed() == ("21.2.0", True)


def test_free_at_standard_bundle_path_stays_free(monkeypatch, tmp_path):
    app = _make_bundle(
        tmp_path / "DaVinci Resolve" / "DaVinci Resolve.app",
        short_version="21.2.0",
        bundle_name="DaVinci Resolve",
        proxy_generator="Blackmagic Proxy Generator Lite",
    )
    monkeypatch.setattr(resolve_app.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(resolve_app, "MAC_RESOLVE_APPS", (app,))
    monkeypatch.setattr(resolve_app, "_running_bundle", lambda: None, raising=False)
    assert resolve_app.installed() == ("21.2.0", False)
    assert resolve_app.file_bridge_possible(*resolve_app.installed()) is False


def test_running_resolve_bundle_wins_when_both_editions_are_installed(monkeypatch, tmp_path):
    free_app = _make_bundle(
        tmp_path / "DaVinci Resolve" / "DaVinci Resolve.app",
        short_version="20.3.0",
        bundle_name="DaVinci Resolve",
    )
    studio_app = _make_bundle(
        tmp_path / "DaVinci Resolve Studio" / "DaVinci Resolve Studio.app",
        short_version="21.2.0",
        bundle_name="DaVinci Resolve Studio",
    )
    monkeypatch.setattr(resolve_app.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(resolve_app, "MAC_RESOLVE_APPS", (free_app, studio_app))
    monkeypatch.setattr(resolve_app, "_running_bundle", lambda: studio_app, raising=False)
    assert resolve_app.installed() == ("21.2.0", True)


def test_status_and_setup_bridge_do_not_call_studio_21_2_free(monkeypatch, tmp_path):
    app = _make_bundle(
        tmp_path / "DaVinci Resolve" / "DaVinci Resolve.app",
        short_version="21.2.0",
        bundle_name="DaVinci Resolve Studio",
    )
    monkeypatch.setattr(resolve_app.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(resolve_app, "MAC_RESOLVE_APPS", (app,))
    monkeypatch.setattr(resolve_app, "_running_bundle", lambda: None, raising=False)
    monkeypatch.setattr(control, "studio_status", lambda refresh=False: (False, "External scripting off"))

    st = mcp_server.resolve_pilot_status()
    assert not any("the bridge cannot start" in s for s in st["next_steps"])
    setup = mcp_server.setup_bridge("install")
    assert "bridge_can_start" not in setup and "resolve_note" not in setup
