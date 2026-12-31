"""Which DaVinci Resolve is installed here: from the app bundle (macOS) or Resolve.exe (Windows)."""
from __future__ import annotations

import os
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


# ── Windows ──────────────────────────────────────────────────────────────────

def windows_resolve_exe() -> Path:
    """Resolve.exe where Blackmagic's installer puts it, for Free and Studio alike."""
    root = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or r"C:\Program Files"
    return Path(root) / "Blackmagic Design" / "DaVinci Resolve" / "Resolve.exe"


def _exe_details(path: Path) -> tuple[str | None, str]:
    """(file version as "a.b.c.d", its product name and description) of a Windows program."""
    import ctypes
    from ctypes import wintypes
    api = ctypes.WinDLL("version")
    api.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, wintypes.LPVOID]
    api.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    api.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                        wintypes.LPVOID]
    api.GetFileVersionInfoW.restype = wintypes.BOOL
    api.VerQueryValueW.argtypes = [wintypes.LPCVOID, wintypes.LPCWSTR,
                                   ctypes.POINTER(wintypes.LPVOID), ctypes.POINTER(wintypes.UINT)]
    api.VerQueryValueW.restype = wintypes.BOOL
    size = api.GetFileVersionInfoSizeW(str(path), None)
    data = ctypes.create_string_buffer(size or 1)
    if not size or not api.GetFileVersionInfoW(str(path), 0, size, data):
        return None, ""

    def value(key: str) -> tuple[int, int]:
        at, length = wintypes.LPVOID(), wintypes.UINT()
        found = api.VerQueryValueW(data, key, ctypes.byref(at), ctypes.byref(length))
        return (at.value or 0, length.value) if found else (0, 0)

    version = None
    at, length = value("\\")
    if at and length >= 16:     # VS_FIXEDFILEINFO: signature, struct version, file version
        high, low = (ctypes.c_uint32 * 4).from_address(at)[2:4]
        version = f"{high >> 16}.{high & 0xFFFF}.{low >> 16}.{low & 0xFFFF}"
    names = []
    at, length = value("\\VarFileInfo\\Translation")
    if at and length >= 4:
        language, codepage = (ctypes.c_uint16 * 2).from_address(at)
        for field in ("ProductName", "FileDescription"):
            text, chars = value(f"\\StringFileInfo\\{language:04x}{codepage:04x}\\{field}")
            if text and chars:
                names.append(ctypes.wstring_at(text, chars).rstrip("\0"))
    return version, " ".join(names)


def _uninstall_entry() -> tuple[str | None, str]:
    """(version, name) of Resolve in Windows' list of installed programs."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall") as programs:
        for i in range(winreg.QueryInfoKey(programs)[0]):
            try:
                with winreg.OpenKey(programs, winreg.EnumKey(programs, i)) as entry:
                    name = str(winreg.QueryValueEx(entry, "DisplayName")[0]).strip()
                    if name in ("DaVinci Resolve", "DaVinci Resolve Studio"):
                        return str(winreg.QueryValueEx(entry, "DisplayVersion")[0]), name
            except OSError:
                continue
    return None, ""


def _windows_version(text: str | None) -> str | None:
    """"21.1.2" from a Windows version number; None for what cannot be a Resolve version.

    Windows Installer has three fields only, so patch and build can share the third
    ("21.1.20007" is 21.1.2 build 7, "21.1.00014" is 21.1.0 build 14).
    """
    m = re.match(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if not m or int(m[1]) < 15:
        return None
    third = int(m[3] or 0)
    return f"{int(m[1])}.{int(m[2])}.{third if third < 10 else third // 10000}"


def _installed_on_windows() -> Installed:
    """Both editions install to one path. Only the word Studio is taken as proof of Studio;
    without it the edition stays unknown, as no Windows install was there to measure."""
    exe = windows_resolve_exe()
    for look in (lambda: _exe_details(exe) if exe.exists() else (None, ""), _uninstall_entry):
        try:
            raw, name = look()
        except (OSError, ImportError, AttributeError, ValueError):
            continue
        version = _windows_version(raw)
        if version:
            return Installed(version, True if "studio" in name.lower() else None)
    return Installed(None, None)


class Installed(NamedTuple):
    version: str | None
    studio: bool | None      # None: could not be told (Windows, Linux)
    # Bought through the Mac App Store: sandboxed, its Workspace > Scripts lists only
    # scripts inside its container (measured on 20.3.2 Free).
    app_store: bool = False


def installed() -> Installed:
    """Installed Resolve version, whether it is Studio and whether it came from the App Store.

    On Windows the version is known and the edition mostly not (studio None); on Linux neither.
    On macOS (None, False, False) if unknown. A running Resolve's bundle wins; otherwise
    the first of MAC_RESOLVE_APPS is reported: Blackmagic's installer before the App Store.
    """
    if platform.system() == "Windows":
        return _installed_on_windows()
    if platform.system() != "Darwin":
        return Installed(None, None)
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


def file_bridge_possible(version: str | None, studio: bool | None) -> bool | None:
    """Whether Lua inside this Resolve can reach files, which the bridge lives on.

    Free 21.1.2 and later cannot (measured on 21.2.0 Free; 21.1.2 from user reports).
    None: it is 21.1.2 or later and nobody knows whether it is Free.
    """
    if studio or not version_at_least(version, 21, 1, 2):
        return True
    return None if studio is None else False
