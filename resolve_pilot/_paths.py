"""Where resolve-pilot keeps its state: plans, transcripts, bridge files.

Everything lives under ``~/.resolve-pilot`` unless ``RESOLVE_PILOT_HOME`` points
somewhere else (tests use that to stay out of the real home directory).
"""
from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path


def env_path(name: str) -> Path | None:
    """The folder an environment variable names, made absolute.

    Paths from here are handed to Resolve, which would read a relative one against its
    own working directory (e.g. a workspace MCP config setting ``.resolve-pilot``).
    """
    value = os.environ.get(name)
    return Path(os.path.abspath(Path(value).expanduser())) if value else None


def _windows_short_path(p: Path) -> Path | None:
    """The ASCII 8.3 alias of an existing folder, if the volume has one."""
    try:
        import ctypes
        from ctypes import wintypes

        fn = ctypes.windll.kernel32.GetShortPathNameW
        fn.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        buf = ctypes.create_unicode_buffer(1024)
        n = fn(str(p), buf, len(buf))
        return Path(buf.value) if 0 < n < len(buf) else None
    except Exception:
        return None


def ascii_on_windows(p: Path) -> Path:
    """An existing folder as Resolve can open it.

    On Windows, Lua inside Resolve opens files through the ANSI code page, so a profile
    path like C:\\Users\\José would be unreachable; the folder's 8.3 short name (pure
    ASCII, still the same folder) is used instead when the volume has one.
    """
    if platform.system() == "Windows" and not str(p).isascii():
        short = _windows_short_path(p)
        if short is not None and str(short).isascii():
            return short
    return p


def home() -> Path:
    return env_path("RESOLVE_PILOT_HOME") or Path.home() / ".resolve-pilot"


def state_dir(name: str) -> Path:
    """Return ``<home>/<name>``, creating it on first use.

    Stills, exports and backups go from here straight to Resolve, hence the Windows
    short name.
    """
    p = home() / name
    p.mkdir(parents=True, exist_ok=True)
    return ascii_on_windows(p)


# Where Homebrew (Apple Silicon, Intel) and MacPorts put ffmpeg.
_MAC_TOOL_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin")


def find_mac_tools() -> None:
    """Put the package managers' folders on PATH when ffmpeg is not found without them.

    An app opened from the Dock hands its MCP servers launchd's short PATH, not the
    shell's, so an ffmpeg from Homebrew would look missing. The folders go last: whatever
    PATH already finds stays the one used.
    """
    if platform.system() != "Darwin" or (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        return
    path = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    path += [d for d in _MAC_TOOL_DIRS if d not in path and os.path.isdir(d)]
    os.environ["PATH"] = os.pathsep.join(path)
