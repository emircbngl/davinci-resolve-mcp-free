"""Which DaVinci Resolve is installed here, read from the app bundle (macOS)."""
from __future__ import annotations

import platform
import re
import subprocess
from pathlib import Path
from typing import NamedTuple

# Blackmagic's installer puts Resolve in a folder of its own; the Mac App Store (or a user
# who moved it) puts it straight into /Applications. The installer's places come first.
MAC_RESOLVE_APPS = (
    Path("/Applications/DaVinci Resolve/DaVinci Resolve.app"),
    Path("/Applications/DaVinci Resolve Studio/DaVinci Resolve Studio.app"),
    Path("/Applications/DaVinci Resolve.app"),
    Path("/Applications/DaVinci Resolve Studio.app"),
)
_DEFAULT_MAC_APPS = MAC_RESOLVE_APPS
# Blackmagic's download, then the Mac App Store's (measured on 20.3.2 Free).
_RESOLVE_BUNDLE_IDS = ("com.blackmagic-design.DaVinciResolve",
                       "com.blackmagic-design.DaVinciResolveLite")


def _running_bundle() -> Path | None:
    """Path of the currently running DaVinci Resolve .app bundle on macOS, if any."""
    for bundle_id in _RESOLVE_BUNDLE_IDS:
        try:
            out = subprocess.run(
                ["lsappinfo", "info", "-only", "bundlepath", "-app", bundle_id],
                capture_output=True, text=True, timeout=2.0, check=False,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        m = re.search(r'(?:"LSBundlePath"|\bbundle path)\s*=\s*"([^"]+)"', out)
        if m:
            p = Path(m.group(1))
            return p if p.exists() else None
    return None


def _bundle_edition(app: Path, info: dict) -> bool:
    """Whether a macOS Resolve .app bundle is the Studio edition."""
    fields = (
        app.name,
        info.get("CFBundleName"),
        info.get("CFBundleDisplayName"),
        info.get("CFBundleIdentifier"),
        info.get("CFBundleExecutable"),
    )
    if any("studio" in str(v or "").lower() for v in fields):
        return True
    if "lite" in str(info.get("CFBundleIdentifier") or "").lower():
        return False
    # Blackmagic installs both editions to DaVinci Resolve.app; Studio ships
    # "Blackmagic Proxy Generator" inside Contents/Applications, Free ships "... Lite".
    proxy = app / "Contents" / "Applications" / "Blackmagic Proxy Generator"
    return proxy.exists() or proxy.is_symlink()


class Installed(NamedTuple):
    version: str | None
    studio: bool
    # Bought through the Mac App Store: sandboxed, its Workspace > Scripts lists only
    # scripts inside its container (measured on 20.3.2 Free).
    app_store: bool = False


def installed() -> Installed:
    """Installed Resolve version, whether it is Studio and whether it came from the App Store.

    (None, False, False) off macOS or if unknown. A running Resolve's bundle wins; otherwise
    the first of MAC_RESOLVE_APPS is reported: Blackmagic's installer before the App Store.
    """
    if platform.system() != "Darwin":
        return Installed(None, False)
    import plistlib
    candidates = list(MAC_RESOLVE_APPS)
    running = _running_bundle()
    if running is not None and (running in candidates or MAC_RESOLVE_APPS == _DEFAULT_MAC_APPS):
        candidates = [running] + [a for a in candidates if a != running]
    for app in candidates:
        try:
            with open(app / "Contents" / "Info.plist", "rb") as f:
                info = plistlib.load(f)
            found = str(info.get("CFBundleShortVersionString") or "").strip() or None
            return Installed(found, _bundle_edition(app, info),
                             (app / "Contents" / "_MASReceipt").exists())
        except (OSError, plistlib.InvalidFileException, AttributeError):
            continue
    return Installed(None, False)


def version_at_least(text: str | None, major: int, minor: int, patch: int = 0) -> bool:
    nums: list[int] = []
    for part in (text or "").split(".")[:3]:
        if not part.isdigit():
            break
        nums.append(int(part))
    if len(nums) < 2:
        return False
    return tuple(nums + [0] * (3 - len(nums))) >= (major, minor, patch)


def file_bridge_possible(version: str | None, studio: bool) -> bool:
    """Whether Lua inside this Resolve can reach files, which the bridge lives on.

    Free 21.1.2 and later cannot (measured on 21.2.0 Free; 21.1.2 from user reports).
    """
    return studio or not version_at_least(version, 21, 1, 2)
