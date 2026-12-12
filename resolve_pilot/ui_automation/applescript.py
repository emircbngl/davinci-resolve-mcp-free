"""macOS UI automation for DaVinci Resolve via AppleScript / System Events.

Resolve has no native AppleScript dictionary, so we drive it through System
Events. This unlocks features the scripting API exposes weakly or not at all:
Magic Mask, Smart Reframe, Voice Isolation toggles, dialog dismissal, page
switching when scripting is disabled (Free edition).

Requires Accessibility permission for the host process (Terminal / Claude /
the MCP server). On first run macOS will prompt; user must approve.
"""
from __future__ import annotations

import re
import subprocess
import time
from typing import Literal

Page = Literal["media", "cut", "edit", "fusion", "color", "fairlight", "deliver"]
RESOLVE_BUNDLE_ID = "com.blackmagic-design.DaVinciResolve"
# Resolve Free from the Mac App Store has an id of its own (measured on 20.3.2).
RESOLVE_BUNDLE_IDS = (RESOLVE_BUNDLE_ID, "com.blackmagic-design.DaVinciResolveLite")


def is_resolve(bundle_id: str | None) -> bool:
    """Whether `bundle_id` is DaVinci Resolve (Blackmagic's download or the App Store's)."""
    return bundle_id in RESOLVE_BUNDLE_IDS


# Resolve's menus follow its own language setting (Preferences > User > UI Settings), not
# the Mac's. The titles resolve-pilot clicks, by their English name, in the other languages
# measured so far. Add a language only after reading its titles from a real Resolve.
MENU_TITLES: dict[str, dict[str, str]] = {
    # Spanish, 20.3.2 Free (Mac App Store)
    "es": {"Workspace": "Área de trabajo", "Scripts": "Secuencias de comandos",
           "Console": "Consola de comandos"},
}

_PAGE_SHORTCUTS: dict[Page, tuple[str, str]] = {
    # (key, modifiers) — Resolve default page shortcuts. User-customized keymaps
    # will need overrides; we expose them as defaults.
    "media":    ("2", "shift+command"),
    "cut":      ("3", "shift+command"),
    "edit":     ("4", "shift+command"),
    "fusion":   ("5", "shift+command"),
    "color":    ("6", "shift+command"),
    "fairlight":("7", "shift+command"),
    "deliver":  ("8", "shift+command"),
}


class UIAutomationError(RuntimeError):
    pass


class StudioOnlyFeature(UIAutomationError):
    """Resolve Free answered a menu click with its 'upgrade to Studio' dialog."""


# Resolve Free's upsell dialog, shown when a Studio-only feature is invoked.
_UPSELL_WINDOW = "Message"
_UPSELL_TEXT = "reached a limitation"
_UPSELL_DISMISS = "Not Yet"


def osascript(script: str, timeout: float = 15.0, on_stdin: bool = False) -> str:
    """Run an AppleScript and return its stdout. Raises on non-zero exit.

    `on_stdin` hands the script over on standard input instead of the command line,
    whose length the system limits; for scripts that carry a lot of text.
    """
    try:
        proc = subprocess.run(
            ["osascript", "-"] if on_stdin else ["osascript", "-e", script],
            input=script if on_stdin else None,
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise UIAutomationError(f"osascript timed out after {timeout}s") from e
    if proc.returncode != 0:
        raise UIAutomationError(
            f"osascript failed (exit {proc.returncode}): {proc.stderr.strip()}"
        )
    return proc.stdout.strip()


def resolve_pid(*, fallback_pgrep: bool = True) -> int | None:
    """PID of DaVinci Resolve on macOS without System Events TCC prompts, or None if closed."""
    try:
        err = ""
        for bundle in RESOLVE_BUNDLE_IDS:   # Blackmagic's download, then the App Store's
            proc = subprocess.run(
                ["lsappinfo", "info", "-only", "pid", "-app", bundle],
                capture_output=True, text=True, timeout=2.0, check=False,
            )
            if proc.returncode != 0:
                err = proc.stderr.strip() or f"lsappinfo exited with {proc.returncode}"
                break
            match = re.search(r'(?:"pid"|\bpid)\s*=\s*(\d+)', proc.stdout)
            if match:
                return int(match.group(1))
        else:
            return None
    except (OSError, subprocess.TimeoutExpired) as e:
        err = str(e)
    if not fallback_pgrep:
        return None
    try:
        pg = subprocess.run(
            ["pgrep", "-x", "Resolve"],
            capture_output=True, text=True, timeout=2.0, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise UIAutomationError(f"Could not check whether Resolve is running ({err}; pgrep: {e})") from e
    if pg.returncode == 0:
        for line in pg.stdout.splitlines():
            if line.strip().isdigit():
                return int(line.strip())
        return None
    if pg.returncode == 1:
        return None
    raise UIAutomationError(
        f"Could not check whether Resolve is running ({err}; pgrep exit {pg.returncode}: {pg.stderr.strip()})"
    )


def is_resolve_running() -> bool:
    return resolve_pid() is not None


def frontmost_bundle_id() -> str | None:
    """Bundle identifier of the frontmost application, or None if it cannot be read."""
    try:
        front = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True,
                               timeout=1.0, check=False)
        if front.returncode != 0:
            return None
        asn = re.search(r"(ASN:\S+)", front.stdout)
        if asn is None:
            return None
        info = subprocess.run(["lsappinfo", "info", "-only", "bundleid", asn.group(1)],
                              capture_output=True, text=True, timeout=1.0, check=False)
        if info.returncode != 0:
            return None
        bundle = re.search(r'(?:"CFBundleIdentifier"|\bbundleID)\s*=\s*"([^"]+)"', info.stdout)
        return bundle.group(1) if bundle else None
    except (OSError, subprocess.TimeoutExpired):
        return None


_last_activate_error: str | None = None


def focus_resolve(wait: bool = True, timeout: float = 3.0, poll: float = 0.1) -> bool:
    """Bring DaVinci Resolve to the front; return whether it actually is frontmost.

    Keystrokes and menu clicks go to whatever app is frontmost, so callers must not
    send them when this returns False (another app would receive them blind).
    """
    global _last_activate_error
    _last_activate_error = None
    try:
        osascript('tell application "DaVinci Resolve" to activate')
    except UIAutomationError as e:
        _last_activate_error = str(e)
        return False
    deadline = time.monotonic() + (max(0.0, timeout) if wait else 0.0)
    while True:
        if is_resolve(frontmost_bundle_id()):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(max(0.0, poll))


def _as_quoted(value: str) -> str:
    """``value`` as an AppleScript string literal (quotes and backslashes escaped)."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _mods_to_using(mods: str) -> str:
    """Convert 'shift+command' style into AppleScript 'using' clause."""
    parts = [m.strip().lower() for m in mods.split("+") if m.strip()]
    mapping = {
        "command": "command down",
        "cmd": "command down",
        "shift": "shift down",
        "option": "option down",
        "opt": "option down",
        "alt": "option down",
        "control": "control down",
        "ctrl": "control down",
        "ctl": "control down",
    }
    unknown = [p for p in parts if p not in mapping]
    if unknown:
        raise UIAutomationError(
            f"Unknown modifier(s): {', '.join(unknown)}. Use command, shift, option or control.")
    pieces = [mapping[p] for p in parts]
    if not pieces:
        return ""
    return "using {" + ", ".join(pieces) + "}"


_KEY_CODES = {
    "return": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53,
    "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}


def send_keystroke(key: str, modifiers: str = "") -> None:
    """Send a single keystroke (with optional modifiers) to Resolve.

    Raises UIAutomationError, without typing anything, if Resolve cannot be made
    frontmost or a modifier name is unknown.

    `key` is a single character or a special key name like 'tab', 'space',
    'return', 'escape', 'left'/'right'/'up'/'down', 'f1'..'f12'.
    """
    using = _mods_to_using(modifiers)
    if len(key) == 1:
        cmd = f"keystroke {_as_quoted(key)}"
    else:
        code = _KEY_CODES.get(key.lower())
        if code is None:
            raise UIAutomationError(f"Unknown key name: {key}")
        cmd = f"key code {code}"
    if not focus_resolve():
        extra = (f" ({_last_activate_error})"
                 if _last_activate_error and ("-1743" in _last_activate_error or "apple events" in _last_activate_error.lower())
                 else "")
        raise UIAutomationError("DaVinci Resolve did not become frontmost; keystroke not sent." + extra)
    # Scoped to Resolve's process so the keystroke cannot land in another app.
    script = f'''
tell application "System Events"
    tell process "Resolve"
        set frontmost to true
        {cmd} {using}
    end tell
end tell
'''
    osascript(script)


def open_page(page: Page) -> None:
    """Switch Resolve to the named page (works in Free edition)."""
    if page not in _PAGE_SHORTCUTS:
        raise UIAutomationError(f"Unknown page: {page}")
    key, mods = _PAGE_SHORTCUTS[page]
    send_keystroke(key, mods)


def _normalize_menu_label(label: str) -> str:
    """Resolve labels end in a single '…' character; accept '...' as well."""
    if label.endswith("..."):
        return label[:-3] + "…"
    return label


def menu_paths(menu_path: list[str]) -> list[list[str]]:
    """`menu_path` as Resolve shows it in each language of MENU_TITLES, English first."""
    paths = [list(menu_path)]
    for titles in MENU_TITLES.values():
        translated = [titles.get(title, title) for title in menu_path]
        if translated not in paths:
            paths.append(translated)
    return paths


def menu_bar_titles() -> list[str]:
    """The titles in Resolve's menu bar, in the language it shows them."""
    return osascript(
        'set AppleScript\'s text item delimiters to linefeed\n'
        'tell application "System Events" to tell process "Resolve"\n'
        '    return (name of every menu bar item of menu bar 1) as text\n'
        'end tell').split("\n")


def localize_menu_path(menu_path: list[str]) -> list[str]:
    """`menu_path` in the language of Resolve's menus. A path with no title in MENU_TITLES
    comes back as it is, without asking Resolve."""
    paths = menu_paths(menu_path)
    if len(paths) > 1:
        bar = set(menu_bar_titles())
        for path in paths:
            if path[0] in bar:
                return path
    return list(menu_path)


def menu_pick(menu_path: list[str]) -> None:
    """Click a menu item by path, e.g. ['File', 'Import', 'Timeline...'].

    A trailing '...' is matched against Resolve's '…'. Titles in MENU_TITLES may be given
    in English whatever language Resolve shows (['Workspace', 'Console'] also opens
    Área de trabajo > Consola de comandos). Uses System Events accessibility. Requires
    Accessibility permission.

    Raises StudioOnlyFeature (after dismissing the dialog) when Resolve Free
    responds with its upgrade-to-Studio message.
    """
    if not menu_path:
        raise UIAutomationError("Empty menu path")
    if not focus_resolve():
        extra = (f" ({_last_activate_error})"
                 if _last_activate_error and ("-1743" in _last_activate_error or "apple events" in _last_activate_error.lower())
                 else "")
        raise UIAutomationError("DaVinci Resolve did not become frontmost; menu click not sent." + extra)
    menu_path = localize_menu_path(menu_path)
    path_quoted = [_as_quoted(_normalize_menu_label(m)) for m in menu_path]
    parts = [f'click menu bar item {path_quoted[0]} of menu bar 1']
    cur = f'menu bar item {path_quoted[0]} of menu bar 1'
    last = len(path_quoted) - 1
    for i, m in enumerate(path_quoted[1:], start=1):
        parts.append(f'click menu item {m} of menu 1 of {cur}')
        if i < last:
            cur = f'menu item {m} of menu 1 of {cur}'
    body = "\n            ".join(parts)
    script = f'''
tell application "System Events"
    tell process "Resolve"
        set frontmost to true
        {body}
        repeat 8 times
            delay 0.15
            try
                set msg to (value of static texts of window "{_UPSELL_WINDOW}") as text
                if msg contains "{_UPSELL_TEXT}" then
                    click button "{_UPSELL_DISMISS}" of window "{_UPSELL_WINDOW}"
                    return "STUDIO_ONLY"
                end if
            end try
        end repeat
    end tell
end tell
'''
    if osascript(script) == "STUDIO_ONLY":
        raise StudioOnlyFeature(
            f"'{' > '.join(menu_path)}' is a Studio-only feature: Resolve Free "
            f"showed its upgrade dialog (dismissed with '{_UPSELL_DISMISS}')."
        )
