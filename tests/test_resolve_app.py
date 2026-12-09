"""Which Resolve is installed: read from the app bundle, wherever macOS keeps it."""
from __future__ import annotations

import plistlib

import pytest

from resolve_pilot import resolve_app


def _bundle(root, relative: str, version: str, app_store: bool = False):
    app = root / relative
    (app / "Contents").mkdir(parents=True)
    with open(app / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleShortVersionString": version}, f)
    if app_store:
        (app / "Contents" / "_MASReceipt").mkdir()
    return app


@pytest.fixture
def a_mac(monkeypatch, tmp_path):
    monkeypatch.setattr(resolve_app.platform, "system", lambda: "Darwin")
    places = [tmp_path / p.relative_to("/") for p in resolve_app.MAC_RESOLVE_APPS]
    monkeypatch.setattr(resolve_app, "MAC_RESOLVE_APPS", tuple(places))
    return tmp_path / "Applications"


def test_blackmagics_installer_puts_resolve_in_a_folder_of_its_own(a_mac):
    _bundle(a_mac, "DaVinci Resolve/DaVinci Resolve.app", "20.3.2")
    assert resolve_app.installed() == ("20.3.2", False, False)


def test_the_app_store_puts_resolve_straight_into_applications(a_mac):
    # Measured on 20.3.2 Free: version null and no App Store note before this was looked for.
    _bundle(a_mac, "DaVinci Resolve.app", "20.3.2", app_store=True)
    found = resolve_app.installed()
    assert found == ("20.3.2", False, True) and found.app_store


def test_a_studio_from_the_app_store_is_studio(a_mac):
    _bundle(a_mac, "DaVinci Resolve Studio.app", "21.2.0", app_store=True)
    assert resolve_app.installed() == ("21.2.0", True, True)


def test_with_both_installed_blackmagics_download_is_reported(a_mac):
    _bundle(a_mac, "DaVinci Resolve.app", "20.3.2", app_store=True)
    _bundle(a_mac, "DaVinci Resolve/DaVinci Resolve.app", "21.2.0")
    assert resolve_app.installed() == ("21.2.0", False, False)


def test_nothing_installed_or_another_os(a_mac, monkeypatch):
    assert resolve_app.installed() == (None, False, False)
    _bundle(a_mac, "DaVinci Resolve.app", "20.3.2", app_store=True)
    monkeypatch.setattr(resolve_app.platform, "system", lambda: "Windows")
    assert resolve_app.installed() == (None, False, False)


def test_the_bridge_rule_reads_version_and_studio_only():
    # 20.3.2 from the App Store ran the bridge from its Console (measured), so the App Store
    # changes where it is started from, not whether Lua can reach files.
    assert resolve_app.file_bridge_possible(*resolve_app.Installed("20.3.2", False, True)[:2])
    assert not resolve_app.file_bridge_possible(*resolve_app.Installed("21.2.0", False, True)[:2])
