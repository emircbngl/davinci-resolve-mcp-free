"""Which DaVinci Resolve is installed here, read from the app bundle (macOS)."""
from __future__ import annotations

import platform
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


class Installed(NamedTuple):
    version: str | None
    studio: bool
    # Bought through the Mac App Store: sandboxed, its Workspace > Scripts lists only
    # scripts inside its container (measured on 20.3.2 Free).
    app_store: bool = False


def installed() -> Installed:
    """Installed Resolve version, whether it is Studio and whether it came from the App Store.

    (None, False, False) off macOS or if unknown. With several installed, the first of
    MAC_RESOLVE_APPS is reported: Free before Studio, Blackmagic's installer before the
    App Store.
    """
    if platform.system() != "Darwin":
        return Installed(None, False)
    import plistlib
    for app in MAC_RESOLVE_APPS:
        try:
            with open(app / "Contents" / "Info.plist", "rb") as f:
                found = str(plistlib.load(f).get("CFBundleShortVersionString") or "") or None
            return Installed(found, "Studio" in app.name, (app / "Contents" / "_MASReceipt").exists())
        except (OSError, plistlib.InvalidFileException):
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
