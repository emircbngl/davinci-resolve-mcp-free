"""Which Resolve is installed: read from the app bundle, wherever macOS keeps it."""
from __future__ import annotations

import plistlib
import sys
from pathlib import Path

import pytest

from resolve_pilot import control, mcp_server, resolve_app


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
    monkeypatch.setattr(resolve_app, "_running_bundle", lambda: None)   # not this machine's Resolve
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
    monkeypatch.setattr(resolve_app.platform, "system", lambda: "Linux")
    assert resolve_app.installed() == (None, None, False)      # the edition is not known there


def test_the_bridge_rule_reads_version_and_studio_only():
    # 20.3.2 from the App Store ran the bridge from its Console (measured), so the App Store
    # changes where it is started from, not whether Lua can reach files.
    assert resolve_app.file_bridge_possible(*resolve_app.Installed("20.3.2", False, True)[:2])
    assert not resolve_app.file_bridge_possible(*resolve_app.Installed("21.2.0", False, True)[:2])


# ── the edition, read from the bundle (Studio installs to the same path as Free) ──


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
    assert resolve_app.installed() == ("21.2.0", True, False)
    assert resolve_app.file_bridge_possible(*resolve_app.installed()[:2]) is True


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
    assert resolve_app.installed() == ("21.2.0", True, False)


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
    assert resolve_app.installed() == ("21.2.0", False, False)
    assert resolve_app.file_bridge_possible(*resolve_app.installed()[:2]) is False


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
    assert resolve_app.installed() == ("21.2.0", True, False)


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


# ── Windows: the version from Resolve.exe, else from the list of installed programs ──


@pytest.fixture
def a_pc(monkeypatch, tmp_path):
    monkeypatch.setattr(resolve_app.platform, "system", lambda: "Windows")
    monkeypatch.setenv("ProgramW6432", str(tmp_path))
    monkeypatch.setattr(resolve_app, "_uninstall_entry", lambda: (None, ""))
    exe = resolve_app.windows_resolve_exe()
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ")
    return monkeypatch


def test_windows_reads_the_version_and_leaves_the_edition_open(a_pc):
    a_pc.setattr(resolve_app, "_exe_details", lambda path: ("21.2.0.6", "DaVinci Resolve"))
    assert resolve_app.installed() == ("21.2.0", None, False)
    assert resolve_app.file_bridge_possible("21.2.0", None) is None
    assert resolve_app.file_bridge_possible("20.3.2", None) is True
    a_pc.setattr(resolve_app, "_exe_details", lambda path: ("21.2.0.6", "DaVinci Resolve Studio"))
    assert resolve_app.installed() == ("21.2.0", True, False)


def test_windows_falls_back_to_the_list_of_installed_programs(a_pc):
    a_pc.setattr(resolve_app, "_uninstall_entry", lambda: ("21.1.20007", "DaVinci Resolve"))
    for useless in ((None, ""), ("1.0.0.0", "")):
        a_pc.setattr(resolve_app, "_exe_details", lambda path, found=useless: found)
        assert resolve_app.installed() == ("21.1.2", None, False)

    def unreadable(path):
        raise OSError("access denied")
    a_pc.setattr(resolve_app, "_exe_details", unreadable)
    assert resolve_app.installed().version == "21.1.2"
    resolve_app.windows_resolve_exe().unlink()
    a_pc.setattr(resolve_app, "_uninstall_entry", lambda: (None, ""))
    assert resolve_app.installed() == (None, None, False)


@pytest.mark.parametrize("raw, version", [
    ("21.1.2.7", "21.1.2"), ("21.1.20007", "21.1.2"), ("21.1.00014", "21.1.0"),
    ("21.2", "21.2.0"), ("1.0.0.0", None), ("", None), (None, None)])
def test_windows_version_numbers(raw, version):
    assert resolve_app._windows_version(raw) == version


@pytest.mark.skipif(sys.platform != "win32", reason="reads a real program's version resource")
def test_a_real_programs_version_resource_is_read():
    version, name = resolve_app._exe_details(Path(sys.base_prefix) / "python.exe")
    assert version.startswith(f"{sys.version_info.major}.{sys.version_info.minor}.")
    assert "Python" in name
    resolve_app._uninstall_entry()      # the real registry, with no Resolve in it, does not raise
