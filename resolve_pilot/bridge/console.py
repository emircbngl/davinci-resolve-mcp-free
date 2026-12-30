"""The bridge's requests through Resolve's own Console window (macOS).

Resolve Free 21.1.2 and later starts no script from its menu, and its Console Lua cannot
reach files, so the file bridge cannot exist there. The Console itself is still offered to
every user: type Lua at the prompt, read what it prints. This module does that for the user
through macOS Accessibility: it puts the Lua into the Console's input, presses Return and
reads the output text back. No file inside Resolve, no clipboard, no screenshot.

Measured on Resolve 21.2.0 Free:
- the Console window has two text areas, a one-line input and the output;
- globals set in one entry are still there in the next, so the helper (``bridge.lua`` in
  Console mode) is typed once per Resolve session;
- the output keeps its last 131,072 characters and loses a longer line entirely, so the
  helper prints an answer in parts of 60,000 characters;
- the Console is a panel that hides while Resolve is in the background, and System Events
  no longer lists it then. Accessibility itself still gives it out (as Resolve's focused
  window, or through an element found earlier), takes text for its input and reads its
  output, and a Return sent to Resolve's process runs the line. So a request is made with
  Resolve where it is (``_Quiet``), in about 0.04 s;
- only when the Console cannot be reached that way (closed, a dialog in front of it) is
  Resolve brought forward and the Console driven through System Events, as every request
  was before; the app that was in front gets its place back (``_Front``).
"""
from __future__ import annotations

import atexit
import json
import os
import platform
import re
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass

from resolve_pilot import __version__, resolve_app
from resolve_pilot._filelock import LockTimeout, file_lock
from resolve_pilot.bridge.client import (
    MODAL_HINT,
    BridgeBusy,
    BridgeError,
    BridgeResult,
    bridge_dir,
    render_console_script,
)
from resolve_pilot.lua_snippets.library import lua_string
from resolve_pilot.ui_automation import applescript, ax, keys
from resolve_pilot.ui_automation.applescript import (
    RESOLVE_BUNDLE_ID,
    RESOLVE_BUNDLE_IDS,
    UIAutomationError,
    is_resolve,
)
from resolve_pilot.ui_automation.permissions import permission_hint

OFF_VALUES = ("0", "off", "false", "no")
FRONT_VALUE = "front"          # RESOLVE_PILOT_CONSOLE=front: always bring Resolve forward
HOLD_ENV = "RESOLVE_PILOT_CONSOLE_HOLD"
HOLD_DEFAULT_SECONDS = 4.0
WINDOW_ENV = "RESOLVE_PILOT_CONSOLE_WINDOW"
WINDOW_HIDE = "hide"
WINDOW_KEEP = "keep"
WINDOW_IDLE_SECONDS = 6.0
_PARKED_SIZE = (66.0, 25.0)
_PARKED_POS = (100000.0, 100000.0)
# Where a parked Console goes back to when its own place is not known: inside a 1024x768
# screen (1400,449 did not fit a 1710-point-wide MacBook display, measured).
_DEFAULT_POS = (200.0, 200.0)
_DEFAULT_SIZE = (640.0, 508.0)
_HOLD_MAX_SECONDS = 60.0
_STATUS_RECHECK_SECONDS = 10.0
_lock = threading.Lock()
_Timer = threading.Timer


class ConsoleError(BridgeError):
    """The Console could not be driven, or did not answer."""


class ConsoleUnavailable(ConsoleError):
    """This machine cannot type into Resolve's Console right now."""


@dataclass
class ConsoleStatus:
    usable: bool
    automatic: bool   # channel="auto" may pick it: the file bridge cannot run on this Resolve
    detail: str

    def to_dict(self) -> dict:
        return {"usable": self.usable, "automatic": self.automatic, "detail": self.detail}


# ── AppleScript ──────────────────────────────────────────────────────────────

# The Console as Resolve names it: its menu item's title in each language of MENU_TITLES.
# On 21.2.0 Free the Console window has no title in English or in Spanish (measured
# 2026-12-14: an untitled AXFloatingWindow either way), so _is_console_window finds it by
# that; these names cover builds that do title it, and follow the menu item.
_CONSOLE_TITLES = tuple(dict.fromkeys(
    path[-1] for path in applescript.menu_paths(["Workspace", "Console"])))

_FIND = '''
on consoleWindow()
	tell application "System Events" to tell process "Resolve"
		repeat with i from 1 to (count of windows)
			set w to window i
			if (count of text areas of w) is 2 then
				set winTitle to ""
				try
					set rawTitle to name of w
					if rawTitle is not missing value then set winTitle to rawTitle as text
				end try
				set winSubrole to ""
				try
					set rawSubrole to subrole of w
					if rawSubrole is not missing value then set winSubrole to rawSubrole as text
				end try
				if (winTitle is in __CONSOLE_TITLES__ and winSubrole is not in {"AXDialog", "AXSystemDialog"}) or (winTitle is "" and winSubrole is in {"", "AXFloatingWindow"}) then return i
			end if
		end repeat
	end tell
	return 0
end consoleWindow

on consoleAreas(w)
	-- {input, output}: the input is the lower of the two
	tell application "System Events" to tell process "Resolve"
		set a to text area 1 of window w
		set b to text area 2 of window w
		if (item 2 of (get size of a)) > (item 2 of (get size of b)) then return {b, a}
		return {a, b}
	end tell
end consoleAreas
'''.replace("__CONSOLE_TITLES__",
             "{" + ", ".join(applescript._as_quoted(t) for t in _CONSOLE_TITLES) + "}")


def _menu_list(paths: list[list[str]]) -> str:
    """Menu paths as an AppleScript list of lists of strings."""
    return "{" + ", ".join("{" + ", ".join(applescript._as_quoted(t) for t in p) + "}"
                           for p in paths) + "}"


# Workspace > Console, in whichever language Resolve shows its menus (MENU_TITLES). A menu
# that is not there is reported, not clicked: the error would read like windows changing.
_OPEN = '''
on openConsole()
	tell application "System Events" to tell process "Resolve"
		repeat with t in __CONSOLE_MENUS__
			if exists menu item (item 2 of t) of menu 1 of menu bar item (item 1 of t) of menu bar 1 then
				click menu item (item 2 of t) of menu 1 of menu bar item (item 1 of t) of menu bar 1
				return true
			end if
		end repeat
	end tell
	return false
end openConsole
'''.replace("__CONSOLE_MENUS__", _menu_list(applescript.menu_paths(["Workspace", "Console"])))

_PROBE = '''
tell application "System Events"
	if not (exists process "Resolve") then return "NOTRUNNING"
	tell process "Resolve" to count windows
	return "OK"
end tell
'''

# Return is pressed only while Resolve is the front app and the Console's input has the
# keyboard focus; otherwise it would go to whatever else is focused (a dialog's default
# button, another app).
# Two things move under this script (both seen on 21.2.0 Free):
# - System Events knows windows by their position in the stack, so a number found a moment
#   ago can mean another window by now: raising the Console renumbers them, and so does any
#   window that comes or goes ("Can't get text area 1 of window 1").
# - Bringing Resolve forward does not always hold: right after another app was given the
#   front (the previous request handing it back), that app's activation can land after
#   ours, and Resolve's windows are gone again.
# So one attempt is: bring Resolve forward, wait until it stays in front, find the Console
# (again after raising it), type. An attempt that loses its footing is made again from
# the start. Nothing has been typed at that point: Return is the last thing an attempt does.
# Return itself is pressed from here, for Resolve's process alone (``keys.press_return``):
# the script hands back READY and the process id. A key press of System Events goes to
# whichever app is in front at that instant, so it is only the second choice.
_TYPE = _FIND + _OPEN + '''
on run
	set state to "NOTFRONT"
	set failure to ""
	set failureNumber to 0
	repeat 4 times
		try
			set state to my attempt(__TEXT__)
		on error msg number n
			-- no Accessibility permission, or no permission to control System Events
			-- (-1743), will not get better by trying again: say so
			if msg contains "assistive access" or n is -25211 or n is -1743 then error msg number n
			set state to "UNSTEADY"
			set failure to msg
			set failureNumber to n
		end try
		if state starts with "SENT" or state starts with "READY" then exit repeat
		delay 0.2
	end repeat
	-- Resolve busy for a moment is worth another attempt; -25204 to the last one is not
	-- windows changing, so it is said as what it is.
	if state is "UNSTEADY" and failureNumber is -25204 then error failure number failureNumber
	return state
end run

on attempt(theText)
	-- Asked again every few looks: an activation of another app that was still on its
	-- way takes the front back once, not every time.
	set steady to 0
	repeat 5 times
		tell application "DaVinci Resolve" to activate
		tell application "System Events" to tell process "Resolve"
			repeat 8 times
				if frontmost and (count of windows) > 0 then
					set steady to steady + 1
					if steady is 3 then exit repeat
				else
					set steady to 0
				end if
				delay 0.05
			end repeat
		end tell
		if steady is 3 then exit repeat
	end repeat
	tell application "System Events" to tell process "Resolve"
		if steady < 3 then return "NOTFRONT"
		set wasState to linefeed & "CLOSED"
		set w0 to my consoleWindow()
		if w0 is not 0 then
			set p0 to position of window w0
			set s0 to size of window w0
			set wasState to linefeed & "OPEN " & (item 1 of p0) & "," & (item 2 of p0) & " " & (item 1 of s0) & "," & (item 2 of s0)
		else
			if not (my openConsole()) then return "NOCONSOLE"
			repeat 30 times
				delay 0.1
				if (my consoleWindow()) is not 0 then exit repeat
			end repeat
		end if
		set w to my consoleWindow()
		if w is 0 then return "NOCONSOLE"
		-- After Resolve changed page or opened a timeline the Console is no longer the
		-- window that takes keys, and its input refuses the focus until it is raised.
		perform action "AXRaise" of window w
		set w to my consoleWindow()
		if w is 0 then return "NOCONSOLE"
		set input to item 1 of my consoleAreas(w)
		set value of input to theText
		set focused of input to true
		if not ((focused of input) and frontmost) then
			set value of input to ""
			return "NOFOCUS"
		end if
		if __OWN_KEY__ then
			key code 36
			return "SENT" & wasState
		end if
		return "READY " & (unix id as text) & wasState
	end tell
end attempt
'''

_READ = _FIND + '''
on run
	tell application "System Events" to tell process "Resolve"
		if not frontmost then return "NOTFRONT"
		set w to my consoleWindow()
		if w is 0 then return "NOCONSOLE"
		set areas to my consoleAreas(w)
		-- HELD: the line of this request is still in the input, so it has not been run.
		set mark to "OK"
		if __RID__ is not "" and ((value of item 1 of areas) as text) contains __RID__ then set mark to "HELD"
		return mark & linefeed & ((value of item 2 of areas) as text)
	end tell
end run
'''

_WIPE = _FIND + '''
on run
	tell application "System Events" to tell process "Resolve"
		if not frontmost then return "NOTFRONT"
		set w to my consoleWindow()
		if w is 0 then return "NOCONSOLE"
		set input to item 1 of my consoleAreas(w)
		if ((value of input) as text) contains __RID__ then set value of input to ""
		return "OK"
	end tell
end run
'''

_CLOSE = _FIND + '''
on run
	tell application "System Events" to tell process "Resolve"
		if not frontmost then return "NOTFRONT"
		set w to my consoleWindow()
		if w is 0 then return "OK"
		click (first button of window w whose subrole is "AXCloseButton")
		return "OK"
	end tell
end run
'''

_RESTORE = _FIND + '''
on run
	tell application "System Events" to tell process "Resolve"
		if not frontmost then return "NOTFRONT"
		set w to my consoleWindow()
		if w is 0 then return "NOCONSOLE"
		__POS__
		__SIZE__
		return "OK"
	end tell
end run
'''

_NO_PERMISSION = ("assistive access", "-25211")
_NO_AUTOMATION = ("-1743", "not authorised to send apple events", "not authorized to send apple events")


def _no_permission(error: str) -> bool:
    return any(mark in error for mark in _NO_PERMISSION)


def _no_automation(error: str) -> bool:
    low = error.lower()
    return any(mark in low for mark in _NO_AUTOMATION)


def _cannot_complete(error: str) -> bool:
    """macOS's kAXErrorCannotComplete: Resolve is busy, or this process may not reach it."""
    return str(ax.CANNOT_COMPLETE) in error


@dataclass
class _WindowState:
    open: bool
    position: tuple[float, float] | None = None
    size: tuple[float, float] | None = None
    minimized: bool = False


def _note_was_state(meta: str) -> None:
    line = meta.strip()
    if line == "CLOSED":
        _window.note(False)
    elif line.startswith("OPEN "):
        parts = line[5:].split()
        if len(parts) == 2 and "," in parts[0] and "," in parts[1]:
            try:
                px, py = (float(v) for v in parts[0].split(",", 1))
                sw, sh = (float(v) for v in parts[1].split(",", 1))
                _window.note(True, (px, py), (sw, sh), False)
                return
            except ValueError:
                pass
        _window.note(True)


def _type(text: str, own_key: bool = False) -> str:
    """Put `text` into the Console's input and press Return: SENT, or why not
    (NOTFRONT, NOCONSOLE, NOFOCUS). Return is pressed for Resolve's process alone;
    `own_key` has System Events press it instead (it goes to the app in front)."""
    def script(press: bool) -> str:
        return (_TYPE.replace("__TEXT__", applescript._as_quoted(text))
                .replace("__OWN_KEY__", "true" if press else "false"))
    raw = applescript.osascript(script(own_key), timeout=30.0, on_stdin=True)
    state, _, meta = raw.partition("\n")
    if meta:
        _note_was_state(meta)
    if not state.startswith("READY"):
        return state
    pid = state[5:].strip()
    if pid.isdigit() and keys.press_return(int(pid)):
        return "SENT"
    raw2 = applescript.osascript(script(True), timeout=30.0, on_stdin=True)
    state2, _, meta2 = raw2.partition("\n")
    if meta2:
        _note_was_state(meta2)
    return state2


@dataclass
class _Look:
    output: str
    held: bool = False   # the request's line is still in the input: it has not been run


def _read(rid: str = "") -> _Look | None:
    """What the Console shows, or None while it cannot be read (Resolve busy or not in
    front, the window gone)."""
    try:
        out = applescript.osascript(_READ.replace("__RID__", applescript._as_quoted(rid)), timeout=20.0)
    except UIAutomationError as e:
        if _no_permission(str(e)):
            raise
        return None
    mark, _, output = out.partition("\n")
    if mark not in ("OK", "HELD"):
        return None
    return _Look(output, mark == "HELD")


def _wipe(rid: str) -> None:
    """Take the request's line out of the input again: a line left there runs when the
    user next presses Return in the Console."""
    if _quiet.wipe(rid):
        return
    try:
        applescript.osascript(_WIPE.replace("__RID__", applescript._as_quoted(rid)), timeout=10.0)
    except UIAutomationError:
        pass   # Resolve is busy or gone; there is nothing more to do from here


def _close_window() -> bool:
    try:
        return applescript.osascript(_CLOSE, timeout=10.0) == "OK"
    except UIAutomationError:
        return False


def _restore_window(state: _WindowState) -> bool:
    pos_cmd = (
        f"set position of window w to {{{int(round(state.position[0]))}, {int(round(state.position[1]))}}}"
        if state.position is not None else ""
    )
    size_cmd = (
        f"set size of window w to {{{int(round(state.size[0]))}, {int(round(state.size[1]))}}}"
        if state.size is not None else ""
    )
    script = _RESTORE.replace("__POS__", pos_cmd).replace("__SIZE__", size_cmd)
    try:
        return applescript.osascript(script, timeout=10.0) == "OK"
    except UIAutomationError:
        return False


def _frontmost() -> str | None:
    return applescript.frontmost_bundle_id()


def _activate(bundle_id: str, settle_seconds: float = 1.5) -> None:
    """Bring an app to the front and wait until it is there. Returning earlier lets the
    next request bring Resolve forward while this activation is still on its way, and the
    two then take the front from each other."""
    try:
        applescript.osascript(f"tell application id {applescript._as_quoted(bundle_id)} to activate")
    except UIAutomationError:
        return   # the app quit meanwhile: nothing to give the front back to
    deadline = time.monotonic() + settle_seconds
    while _frontmost() != bundle_id and time.monotonic() < deadline:
        time.sleep(0.05)


def hold_seconds() -> float:
    """How long Resolve stays in front after a request before the app that was there gets
    its place back: RESOLVE_PILOT_CONSOLE_HOLD in seconds, 0 to hand it back at once."""
    raw = os.environ.get(HOLD_ENV, "").strip()
    try:
        value = float(raw) if raw else HOLD_DEFAULT_SECONDS
    except ValueError:
        return HOLD_DEFAULT_SECONDS
    if value != value:   # nan
        return HOLD_DEFAULT_SECONDS
    return min(max(value, 0.0), _HOLD_MAX_SECONDS)


def _hide_window() -> bool:
    """Whether a Console the server opened is parked out of sight (RESOLVE_PILOT_CONSOLE_WINDOW=hide).

    Off by default. Measured on 21.2.0 Free: with Resolve in the background the Console is not
    seen either way, and a server killed while it was parked left it 66x25 at the screen's
    edge, where the user could not use it and the next session's first call timed out."""
    return os.environ.get(WINDOW_ENV, "").strip().lower() == WINDOW_HIDE


def window_idle_seconds() -> float:
    """How long an opened or moved Console waits for the next request before settling."""
    raw = os.environ.get(HOLD_ENV, "").strip()
    return hold_seconds() if raw else WINDOW_IDLE_SECONDS


def _is_parked(size: tuple[float, float] | None) -> bool:
    return size is not None and size[0] <= 80.0 and size[1] <= 35.0


class _Front:
    """The app that was in front before Resolve had to come forward, and when it gets its
    place back.

    Most requests leave Resolve where it is (``_Quiet``). Where one cannot, bringing Resolve
    forward and handing the front back is about half of what the request costs (measured on
    21.2.0 Free: 1.5 s back to back, 0.8 s with Resolve already in front), and the user sees
    two app switches per request. So while the next request would need Resolve in front
    again, Resolve stays there for a few seconds: a request that comes in that time starts
    at once and takes the debt over, and the app is brought back once, after the last one.
    When the next request can be made in the background, the front is given back at once."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._owed: str | None = None
        self._timer: threading.Timer | None = None
        self._back: str | None = None     # of the request that is running; under _lock
        self._forward = False

    def take(self) -> str | None:
        """A request starts: the app still owed the front, if any. Its hand-back is off."""
        with self._guard:
            owed, self._owed = self._owed, None
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            return owed

    def begin(self) -> bool:
        had_timer = self._timer is not None
        self._back, self._forward = self.take(), False
        return had_timer

    def forward(self) -> None:
        """Resolve is about to be brought forward: whose place does it take?"""
        self._forward = True
        now = _frontmost()
        if now and not is_resolve(now):
            self._back = now   # also when another app was owed: the user is here now

    def end(self) -> bool:
        """The request is over: give the front back, now or after the hold. Returns True
        when a hold timer was started so Resolve stays in front until `_due`."""
        back, self._back = self._back, None
        if not back:
            return False
        if not _quiet.ready():
            hold = hold_seconds()
            if hold > 0:
                self.owe(back, hold)
                return True
            if _window._needs_settle():
                _window.apply_locked()
        # Given back at once. An app owed from an earlier request only gets the front if
        # Resolve still has it: otherwise the user went somewhere else, and stays there.
        if self._forward or is_resolve(_frontmost()):
            _activate(back)
        return False

    def owe(self, app: str, hold: float) -> None:
        """`app` gets the front back in `hold` seconds unless another request comes first."""
        with self._guard:
            self._owed = app
            self._timer = _Timer(hold, self._due)
            self._timer.daemon = True
            self._timer.start()

    def _due(self) -> None:
        if not _lock.acquire(blocking=False):
            return   # a request of this session has started: it takes the debt over
        try:
            app = self.take()
            if not app:
                return
            try:
                with file_lock(bridge_dir() / "console.lock", 0.0):
                    if _window._needs_settle():
                        _window.apply_locked()
                    # In another app by now: the user went there, and stays there.
                    if is_resolve(_frontmost()):
                        _activate(app)
            except LockTimeout:
                # Another resolve-pilot session is typing: Resolve has to stay in front for
                # it. That session found Resolve in front and owes nobody, so look again.
                self.owe(app, max(hold_seconds(), 1.0))
            except (UIAutomationError, OSError):
                pass   # nothing to hand the front back with; Resolve stays where it is
        finally:
            _lock.release()

    def settle(self) -> None:
        """The server is going away: hand the front back now."""
        app = self.take()
        try:
            if app and is_resolve(_frontmost()):
                _activate(app, settle_seconds=0.0)
        except (UIAutomationError, OSError):
            pass


def _running_resolve() -> tuple[str, int] | None:
    """The running Resolve's bundle id and process id, or None when it is not running."""
    for bundle in RESOLVE_BUNDLE_IDS:
        try:
            out = subprocess.run(["lsappinfo", "info", "-only", "pid", "-app", bundle],
                                 capture_output=True, text=True, timeout=2.0, check=False).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        found = re.search(r'(?:"pid"|\bpid)\s*=\s*(\d+)', out)
        if found:
            return bundle, int(found.group(1))
    return None


def _resolve_pid() -> int | None:
    """Resolve's process id, or None when it is not running."""
    running = _running_resolve()
    return running[1] if running else None


_NOT_HERE = object()   # the Console cannot be reached in the background: use the other way
_BUSY = "BUSY"
_QUIET_TIMEOUT = 1.5    # seconds a look waits for a Resolve that is running code
_FOCUS_SECONDS = 0.5
_LOST_RETURNS = 2       # so many Returns in a row that did not arrive: stop sending them so


def _is_console_window(window: ax.Element) -> bool:
    """Whether `window` is Resolve's Console rather than a dialog or tool window with two text areas.

    On Resolve 21.2.0 Free (macOS), the Console is an untitled AXFloatingWindow (AXTitle == "")
    while dialogs and floating tools carry their own title ("Edit Marker", "Dialog", "Message",
    ...); also accept the Console's own name (``_CONSOLE_TITLES``) on non-dialog windows.
    """
    if window.get("AXModal") is True:
        return False
    title = (window.get("AXTitle") or "").strip()
    subrole = window.get("AXSubrole") or ""
    if title in _CONSOLE_TITLES:
        return subrole not in ("AXDialog", "AXSystemDialog")
    if title != "":
        return False
    return subrole in ("", "AXFloatingWindow")


class _Quiet:
    """Resolve's Console with Resolve left where it is.

    The Console is found as Resolve's focused window, or in its window list while Resolve
    is in front, and its input and output are kept: they answer for as long as the window
    exists, also while it is hidden. A request sets the input's text, makes sure the input
    has Resolve's keyboard focus (raising the Console inside Resolve when it has not: that
    shows nothing while Resolve is in the background) and sends Return to Resolve's process.
    Nothing here changes which app is in front, and no key goes to another app."""

    def __init__(self) -> None:
        self.pid: int | None = None
        self.found: tuple | None = None     # (window, input, output)
        self.keys = True                    # Return for one process has been arriving
        self.reached = False                # Resolve answered, whatever AXIsProcessTrusted says
        self._lost = 0
        self._timeout_set = False
        self._opened_pos: tuple[float, float] | None = None
        self._opened_size: tuple[float, float] | None = None

    def _wanted(self) -> bool:
        return (os.environ.get("RESOLVE_PILOT_CONSOLE", "").strip().lower() != FRONT_VALUE
                and self.keys)

    def enabled(self) -> bool:
        return self._wanted() and (self.reached or ax.available())

    def reach(self) -> str | None:
        """Read from Resolve itself, without typing or raising anything: None when it
        answers, else why not.

        AXIsProcessTrusted is not asked first: it speaks for all apps at once, and a
        permission for Resolve alone may leave it false (#11; not measured)."""
        self.reached = False
        if not self._wanted():
            return "that way is switched off"
        pid = _resolve_pid()
        if not pid:
            return "Resolve is not running"
        try:
            self._limit_wait()
            if ax.application(pid).get("AXRole") is None:
                return "no answer about Resolve"
            self._console()     # open or not: its windows can be read
        except ax.AXError as e:
            self.forget()
            return str(e)
        self.reached = True
        return None

    def _limit_wait(self) -> None:
        if not self._timeout_set:
            ax.set_timeout(_QUIET_TIMEOUT)
            self._timeout_set = True

    def ready(self) -> bool:
        """The next request can be made without Resolve in front."""
        return self.found is not None and self.enabled()

    def forget(self) -> None:
        self.pid, self.found = None, None

    def open_window(self, park: bool = False) -> bool:
        """Open Workspace > Console through Accessibility. When `park` is True, shrink and
        park it at the display corner right away and return focus to the previous app."""
        if not self.enabled():
            return False
        pid = _resolve_pid()
        if not pid:
            return False
        try:
            found = self._console()
            if found:
                if park:
                    self.park_window()
                return True
            prev_front = _frontmost()
            app = ax.application(pid)
            bar = app.get("AXMenuBar")
            titles = {tuple(path) for path in applescript.menu_paths(["Workspace", "Console"])}
            for bar_item in (bar.get("AXChildren") or []) if isinstance(bar, ax.Element) else []:
                if not isinstance(bar_item, ax.Element):
                    continue
                bar_title = bar_item.get("AXTitle")
                if not any(bar_title == t[0] for t in titles):
                    continue
                menus = bar_item.get("AXChildren") or []
                menu = menus[0] if menus and isinstance(menus[0], ax.Element) else None
                for item in (menu.get("AXChildren") or []) if menu else []:
                    if isinstance(item, ax.Element) and (bar_title, item.get("AXTitle")) in titles:
                        if item.get("AXEnabled") is False:
                            return False
                        item.perform("AXPress")
                        deadline = time.monotonic() + 3.0
                        while time.monotonic() < deadline:
                            time.sleep(0.01)
                            found = self._console()
                            if found:
                                w = found[0]
                                pos = w.get("AXPosition")
                                sz = w.get("AXSize")
                                if self._opened_pos is None and isinstance(pos, tuple) and not _is_parked(sz):
                                    self._opened_pos = pos
                                if self._opened_size is None and isinstance(sz, tuple) and not _is_parked(sz):
                                    self._opened_size = sz
                                if park:
                                    self.park_window()
                                elif self._opened_size is not None and sz != self._opened_size:
                                    try:
                                        w.set("AXSize", self._opened_size)
                                    except ax.AXError:
                                        pass
                                if (prev_front and not is_resolve(prev_front)
                                        and is_resolve(_frontmost())):
                                    _activate(prev_front)
                                return True
                        return False
        except ax.AXError:
            self.forget()
        return False

    def park_window(self) -> bool:
        """Shrink and park a server-opened Console window at the bottom-right display corner."""
        if not self.enabled():
            return False
        try:
            found = self._console()
            if not found:
                return False
            window = found[0]
            sz = window.get("AXSize")
            pos = window.get("AXPosition")
            if self._opened_pos is None and isinstance(pos, tuple) and not _is_parked(sz):
                self._opened_pos = pos
            if self._opened_size is None and isinstance(sz, tuple) and not _is_parked(sz):
                self._opened_size = sz
            if not _is_parked(sz):
                window.set("AXSize", _PARKED_SIZE)
            window.set("AXPosition", _PARKED_POS)
            return True
        except ax.AXError:
            self.forget()
            return False

    def state(self) -> _WindowState | None:
        """Current Console window state via Accessibility, or None when it cannot be read."""
        if not self.enabled() or not _resolve_pid():
            return None
        try:
            found = self._console()
            if not found:
                return _WindowState(False)
            window = found[0]
            pos = window.get("AXPosition")
            size = window.get("AXSize")
            minimized = bool(window.get("AXMinimized"))
            return _WindowState(
                True,
                pos if isinstance(pos, tuple) else None,
                size if isinstance(size, tuple) else None,
                minimized,
            )
        except ax.AXError:
            self.forget()
            return None

    def close_window(self) -> bool:
        """Restore geometry if parked and close the Console through its Accessibility close button."""
        if not self.enabled():
            return False
        try:
            found = self._console()
            if not found:
                self.forget()
                return True
            window = found[0]
            sz = window.get("AXSize")
            if _is_parked(sz) or (self._opened_size is not None and sz != self._opened_size):
                try:
                    window.set("AXPosition", self._opened_pos or _DEFAULT_POS)
                    window.set("AXSize", self._opened_size or _DEFAULT_SIZE)
                except ax.AXError:
                     pass
            button = window.get("AXCloseButton")
            if not isinstance(button, ax.Element):
                for child in window.get("AXChildren") or []:
                    if isinstance(child, ax.Element) and child.get("AXSubrole") == "AXCloseButton":
                        button = child
                        break
            if not isinstance(button, ax.Element):
                return False
            button.perform("AXPress")
            self.forget()
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline:
                if self._console() is None:
                    break
                self.forget()
                time.sleep(0.01)
            self.forget()
            return True
        except ax.AXError:
            self.forget()
            return False

    def restore_window(self, state: _WindowState) -> bool:
        """Put a user-opened Console window back to `state` without closing it."""
        if not self.enabled():
            return False
        try:
            found = self._console()
            if not found:
                if not self.open_window():
                    return False
                found = self._console()
                if not found:
                    return False
            window = found[0]
            if state.position is not None and window.get("AXPosition") != state.position:
                window.set("AXPosition", state.position)
            if state.size is not None and window.get("AXSize") != state.size:
                window.set("AXSize", state.size)
            if state.minimized and window.get("AXMinimized") is not True:
                window.set("AXMinimized", True)
            return True
        except ax.AXError:
            self.forget()
            return False

    def _console(self):
        """(window, input, output), looked up again when what was kept no longer answers.
        AXError (busy) while Resolve is running and does not answer."""
        if self.found:
            try:
                if self.found[1].get("AXRole") == "AXTextArea":
                    return self.found
            except ax.AXError as e:
                if e.busy and _resolve_pid() == self.pid:
                    raise
            self.forget()
        pid = _resolve_pid()
        if not pid:
            return None
        self._limit_wait()
        app = ax.application(pid)
        windows = []
        for attribute in ("AXFocusedWindow", "AXWindows"):
            got = app.get(attribute)
            windows += got if isinstance(got, list) else [got]
        for window in windows:
            if not isinstance(window, ax.Element) or not _is_console_window(window):
                continue
            areas = [k for k in window.get("AXChildren") or []
                     if isinstance(k, ax.Element) and k.get("AXRole") == "AXTextArea"]
            if len(areas) == 2:
                areas.sort(key=lambda area: (area.get("AXSize") or (0, 0))[1])   # the input is the lower
                self.pid, self.found = pid, (window, areas[0], areas[1])
                return self.found
        return None

    def type(self, text: str):
        """Put `text` into the input and press Return for Resolve alone. True when sent,
        False when it cannot be done this way (nothing is left typed), _BUSY while Resolve
        does not answer."""
        if not self.enabled():
            return False
        entry = None
        try:
            found = self._console()
            if not found:
                return False
            window, entry, _ = found
            entry.set("AXValue", text)
            if entry.get("AXValue") != text:
                raise ax.AXError(0, "the input did not take the text")
            if window.get("AXMinimized") is True or entry.get("AXFocused") is not True:
                window.perform("AXRaise")
                entry.set("AXFocused", True)
                deadline = time.monotonic() + _FOCUS_SECONDS
                while entry.get("AXFocused") is not True:
                    if time.monotonic() >= deadline:   # a dialog has the keyboard
                        raise ax.AXError(0, "the input did not take the focus")
                    time.sleep(0.02)
            if not keys.press_return(self.pid):
                self.keys = False
                raise ax.AXError(0, "Return could not be sent")
            return True
        except ax.AXError as e:
            if e.busy:
                return _BUSY
            try:
                if entry is not None:
                    entry.set("AXValue", "")
            except ax.AXError:
                pass
            self.forget()
            return False

    def read(self, rid: str = ""):
        """What the Console shows (_Look); None while Resolve does not answer; _NOT_HERE
        when the Console cannot be reached this way."""
        if not self.enabled():
            return _NOT_HERE
        try:
            found = self._console()
            if not found:
                return _NOT_HERE
            _, entry, shown = found
            output = shown.get("AXValue") or ""
            return _Look(output, bool(rid) and rid in (entry.get("AXValue") or ""))
        except ax.AXError as e:
            if e.busy:
                return None
            self.forget()
            return _NOT_HERE

    def wipe(self, rid: str) -> bool:
        """Take the request's line out of the input; False when that has to be done the
        other way."""
        try:
            if not (self.enabled() and self.found):
                return False
            entry = self.found[1]
            if rid in (entry.get("AXValue") or ""):
                entry.set("AXValue", "")
            return True
        except ax.AXError:
            return False

    def arrived(self, did: bool) -> None:
        """Whether the Return this sent ran the line. Twice in a row not: keys for one
        process do not reach Resolve here, and the requests go the other way from now on."""
        self._lost = 0 if did else self._lost + 1
        if self._lost >= _LOST_RETURNS:
            self.keys = False


class _Window:
    """The Console window's state before the server touched it, and keeping it out of sight.

    When the server itself opens Workspace > Console, it shrinks and parks the floating
    panel at the display corner right away and keeps it parked across bursts so later
    requests never have to reopen it or bring Resolve forward; on server exit (or on the
    System Events fallback path after idle) it closes the Console again. When the user
    already had the Console open before the server touched it, it is never parked or
    closed, and its position, size and minimized state are restored if a burst changed
    them. Only with RESOLVE_PILOT_CONSOLE_WINDOW=hide; by default (keep) the window is left
    untouched."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._snapshot: _WindowState | None = None
        self._timer: threading.Timer | None = None
        self._until: float = 0.0

    def cancel_timer(self) -> None:
        with self._guard:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

    def server_opened(self) -> bool:
        return self._snapshot is None or not self._snapshot.open

    def begin(self, continuing: bool = False) -> None:
        had_timer = self._timer is not None or continuing
        self.cancel_timer()
        if not _hide_window():
            self._snapshot = None
            self._until = 0.0
        elif (self._snapshot is not None and self._snapshot.open
              and not had_timer and time.monotonic() >= self._until):
            self._snapshot = None

    def before_touch(self) -> None:
        if not _hide_window() or self._snapshot is not None:
            return
        st = _quiet.state()
        if st is not None:
            if st.open and _is_parked(st.size):
                self._snapshot = _WindowState(False)
            else:
                self._snapshot = st

    def note(
        self,
        was_open: bool,
        position: tuple[float, float] | None = None,
        size: tuple[float, float] | None = None,
        minimized: bool = False,
    ) -> None:
        if not _hide_window() or self._snapshot is not None:
            return
        if was_open and _is_parked(size):
            self._snapshot = _WindowState(False)
        else:
            self._snapshot = _WindowState(was_open, position, size, minimized)

    def _needs_settle(self) -> bool:
        snap = self._snapshot
        if snap is None or not _hide_window():
            return False
        cur = _quiet.state()
        if not snap.open:
            if cur is None:
                return True     # System Events path: close after hold while Resolve is in front
            return cur.open and not _is_parked(cur.size)
        if cur is None:
            return False
        if not cur.open:
            return True
        if snap.position is not None and cur.position is not None and cur.position != snap.position:
            return True
        if snap.size is not None and cur.size is not None and cur.size != snap.size:
            return True
        if snap.minimized != cur.minimized:
            return True
        return False

    def end(self, front_holding: bool = False) -> None:
        if not _hide_window():
            self._snapshot = None
            self._until = 0.0
            return
        idle = window_idle_seconds()
        if not self._needs_settle():
            if self._snapshot is not None and self._snapshot.open and idle > 0:
                self._until = time.monotonic() + idle
            elif self._snapshot is not None and not self._snapshot.open:
                cur = _quiet.state()
                if cur is not None and not cur.open:
                    self._snapshot = None
                self._until = 0.0
            else:
                self._snapshot = None
                self._until = 0.0
            return
        if front_holding:
            return
        if idle <= 0:
            self.apply_locked()
            return
        self.owe(idle)

    def owe(self, delay: float) -> None:
        with self._guard:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = _Timer(delay, self._due)
            self._timer.daemon = True
            self._timer.start()

    def apply_locked(self, closing_exit: bool = False) -> None:
        self.cancel_timer()
        snap = self._snapshot
        if snap is None or not _hide_window():
            self._snapshot = None
            self._until = 0.0
            return
        if not snap.open:
            if closing_exit:
                if not _quiet.close_window():
                    _close_window()
                self._snapshot = None
            elif not _quiet.park_window():
                _close_window()
                self._snapshot = None
        else:
            if not _quiet.restore_window(snap):
                _restore_window(snap)
            self._snapshot = None
        self._until = 0.0

    def _due(self) -> None:
        if not _lock.acquire(blocking=False):
            return
        try:
            with self._guard:
                self._timer = None
            if self._snapshot is None or not _hide_window():
                self._snapshot = None
                return
            try:
                with file_lock(bridge_dir() / "console.lock", 0.0):
                    self.apply_locked()
            except LockTimeout:
                self.owe(max(window_idle_seconds(), 1.0))
            except (UIAutomationError, OSError):
                self._snapshot = None
        finally:
            _lock.release()

    def settle(self) -> None:
        self.cancel_timer()
        if self._snapshot is None or not _hide_window():
            self._snapshot = None
            return
        try:
            with file_lock(bridge_dir() / "console.lock", 0.0):
                self.apply_locked(closing_exit=True)
        except (LockTimeout, UIAutomationError, OSError):
            self._snapshot = None


_quiet = _Quiet()
_front = _Front()
_window = _Window()


def _settle_at_exit() -> None:
    _window.settle()
    _front.settle()


atexit.register(_settle_at_exit)


def _probe() -> str:
    return applescript.osascript(_PROBE, timeout=10.0)


# ── Status ───────────────────────────────────────────────────────────────────

_status_cache: tuple[float, ConsoleStatus] | None = None


def status(refresh: bool = False) -> ConsoleStatus:
    """Whether this server can type into Resolve's Console, checked without touching it."""
    global _status_cache
    now = time.monotonic()
    if not refresh and _status_cache and now - _status_cache[0] < _STATUS_RECHECK_SECONDS:
        return _status_cache[1]
    st = _check()
    _status_cache = (now, st)
    return st


def _unanswered(direct: str) -> str:
    """What to say when System Events got -25204; `direct`: what the direct way said."""
    return ("Resolve is running, but its windows could not be read: System Events got no answer "
            f"from it (-25204), and neither did Accessibility called directly ({direct}). Either "
            "Resolve is busy (starting, importing, rendering): wait, then try again. Or macOS does "
            "not let this server reach Resolve; reported on macOS 27.3 with permission given for "
            "single apps only. " + permission_hint("Accessibility"))


def _check() -> ConsoleStatus:
    if os.environ.get("RESOLVE_PILOT_CONSOLE", "").strip().lower() in OFF_VALUES:
        return ConsoleStatus(False, False, "Turned off with RESOLVE_PILOT_CONSOLE.")
    if platform.system() != "Darwin":
        return ConsoleStatus(False, False, "Typing into Resolve's Console for the user is macOS only.")
    # version and studio; whether it came from the App Store does not change Lua's file access
    automatic = not resolve_app.file_bridge_possible(*resolve_app.installed()[:2])
    try:
        found = _probe()
    except UIAutomationError as e:
        if _no_permission(str(e)):
            return ConsoleStatus(False, automatic, "This server may not use other apps' windows yet. "
                                 + permission_hint("Accessibility"))
        if _no_automation(str(e)) and _quiet.enabled():
            found = "OK" if _resolve_pid() else "NOTRUNNING"
        elif _cannot_complete(str(e)):
            # System Events got no answer from Resolve. Accessibility called directly is
            # another way in, with a permission check of its own: ask it before giving up.
            if not _resolve_pid():
                found = "NOTRUNNING"
            elif (why := _quiet.reach()) is None:
                found = "OK"
            else:
                return ConsoleStatus(False, automatic, _unanswered(why))
        else:
            return ConsoleStatus(False, automatic, f"Resolve's windows could not be read: {e}")
    if found != "OK":
        return ConsoleStatus(False, automatic, "DaVinci Resolve is not running. "
                             "setup_bridge(action='start') starts it.")
    return ConsoleStatus(True, automatic, "Resolve's Console window can be used: a request types "
                         "into Workspace > Console and reads the answer, with Resolve left in "
                         "the background. Resolve comes to the front only when its Console "
                         "cannot be reached otherwise (closed, or a dialog is open).")


# ── Requests ─────────────────────────────────────────────────────────────────

def _lua_ascii(code: str) -> str:
    """`code` as a Lua string literal in plain ASCII (UTF-8 bytes as \\ddd escapes), so that
    what is typed does not depend on how any layer in between treats other characters."""
    quoted = lua_string(code)
    if quoted.isascii():
        return quoted
    return "".join(ch if ord(ch) < 128 else "".join(f"\\{b:03d}" for b in ch.encode("utf-8"))
                   for ch in quoted)


@dataclass
class _Reply:
    kind: str            # "need", "gone" or "part"
    n: int = 0
    parts: int = 0
    text: str = ""


def _parse(output: str, rid: str) -> _Reply | None:
    """The last answer to request `rid` in the Console's output, if it is complete."""
    found = None
    for found in re.finditer(rf"(?:^|\n)@@rp:{rid}:(need@@|gone@@|(\d+)/(\d+):(\d+):)", output):
        pass
    if found is None:
        return None
    if found.group(1) in ("need@@", "gone@@"):
        return _Reply(found.group(1)[:4])
    length = int(found.group(4))
    text = output[found.end():found.end() + length]
    # The length is the helper's own count: a part the window cut or changed does not pass.
    if len(text) != length or output[found.end() + length:found.end() + length + 2] != "@@":
        return None
    return _Reply("part", int(found.group(2)), int(found.group(3)), text)


_TYPE_ERRORS = {
    "NOTFRONT": "DaVinci Resolve did not stay in front, so nothing was typed. This channel needs "
                "Resolve in front for about a second: if the user is working in another app, ask "
                "them to pause, then try again. (Or Resolve is hidden behind a full-screen app.)",
    "NOCONSOLE": "Resolve's Console window could not be opened (Workspace > Console; in Spanish "
                 "Área de trabajo > Consola de comandos). Open a project in Resolve first; with "
                 "Resolve's menus in another language, open the Console by hand once and leave "
                 "it open.",
    "NOFOCUS": "The Console's input did not take the keyboard focus, so Return was not pressed "
               "and nothing ran. " + MODAL_HINT,
    "PROJECTMANAGER": "Resolve is showing its Project Manager, so there is no project window to "
                      "open the Console on, and nothing was typed. Open a project there (double-click "
                      "it), then try again: Resolve's scripting starts inside a project, so this server "
                      "cannot open one from the Project Manager.",
    "UNSTEADY": "Resolve's windows kept changing while the Console was looked up, so nothing was "
                "typed. Is another app taking the front, or Resolve opening or closing windows? "
                "Try again.",
    "NORETURN": "Return did not reach Resolve's Console: the line stayed in its input, so nothing "
                "ran, and it was taken out again. If the user is typing or clicking, ask them to "
                "pause, then try again. " + MODAL_HINT,
    "NOAUTOMATION": "Resolve's Console could not be reached with Resolve in the background (it is "
                    "closed, or the Project Manager or a dialog is in front of it), and macOS does "
                    "not let this server control System Events, the other way to reach it (-1743). "
                    "Close the Project Manager or the dialog and open Workspace > Console in "
                    "Resolve, then try again; or allow the app that runs this server to control "
                    "System Events in System Settings > Privacy & Security > Automation.",
    "NOANSWER": "Resolve's Console could not be reached: it is closed, or the Project Manager or "
                "a dialog is in front of it, and System Events, the other way to reach it, got no "
                "answer from Resolve (-25204: Resolve is busy, or macOS does not let this server "
                "reach it that way). Close the Project Manager or the dialog and open "
                "Workspace > Console in Resolve, then try again.",
}
# A line still in the input this long after Return, in this many looks in a row, was not
# run: the Console empties its input before it runs a line (measured on 21.2.0 Free).
_HELD_LOOKS = 3
_HELD_SECONDS = 0.6


_BUSY_SECONDS = 10.0


def _press(text: str, own_key: bool = False) -> bool:
    """Type `text` and press Return; True when it was done with Resolve left where it is."""
    deadline = time.monotonic() + _BUSY_SECONDS
    while not own_key:
        sent = _quiet.type(text)
        if sent is True:
            return True
        if sent is not _BUSY:
            break
        if time.monotonic() >= deadline:
            raise ConsoleError(
                f"DaVinci Resolve did not react for {_BUSY_SECONDS:.0f} seconds, so nothing was "
                "typed. It is busy: a long import or render, or the request before this one "
                "is still running. Wait, then check get_resolve_state.")
        time.sleep(0.2)
    _front.forward()
    if not own_key and _quiet.enabled():
        park = _hide_window() and _window.server_opened()
        if _quiet.open_window(park=park) and _quiet.type(text) is True:
            return False
    try:
        state = _type(text, own_key)
    except UIAutomationError as e:
        if _no_permission(str(e)):
            raise ConsoleUnavailable("This server may not use other apps' windows. "
                                     + permission_hint("Accessibility")) from None
        unanswered = _cannot_complete(str(e))
        if (unanswered or _no_automation(str(e))) and _quiet.enabled():
            running = _running_resolve()
            _activate(running[0] if running else RESOLVE_BUNDLE_ID)
            park = _hide_window() and _window.server_opened()
            if _quiet.open_window(park=park) and _quiet.type(text) is True:
                return False
            raise ConsoleError(_TYPE_ERRORS["NOANSWER" if unanswered else "NOAUTOMATION"]) from None
        if unanswered:
            raise ConsoleError(_TYPE_ERRORS["NOANSWER"]) from None
        if "timed out" in str(e):
            raise ConsoleError(_TYPE_ERRORS["NOTFRONT"] + " (Resolve did not react for 30 seconds.)") from None
        raise ConsoleError(f"Resolve's Console could not be typed into: {e}") from None
    if state != "SENT":
        if state in ("UNSTEADY", "NOCONSOLE") and _project_manager_in_front():
            raise ConsoleError(_TYPE_ERRORS["PROJECTMANAGER"])
        raise ConsoleError(_TYPE_ERRORS.get(state, f"Resolve's Console could not be typed into ({state})."))
    if _hide_window() and _window.server_opened():
        _quiet.park_window()
    return False


# The Project Manager's window title, measured on 21.2.0 Free (macOS) in English and Spanish.
_PROJECT_MANAGER_TITLES = ("Project Manager", "Organizador de proyectos")


def _project_manager_in_front() -> bool:
    """Resolve is showing its Project Manager: no project window, so no Console to open."""
    pid = _resolve_pid()
    if not pid or not ax.available():
        return False
    try:
        window = ax.application(pid).get("AXFocusedWindow")
        return isinstance(window, ax.Element) and (window.get("AXTitle") or "").strip() in _PROJECT_MANAGER_TITLES
    except Exception:
        return False


def _send(rid: str, text: str, timeout: float, want_part: int = 1, ignore: str = "") -> _Reply:
    quietly = _press(text)
    pressed = time.monotonic()
    deadline = pressed + timeout
    seen = ""
    held = 0
    again = False
    while True:
        look = _quiet.read(rid)
        if look is _NOT_HERE:
            look = _read(rid)
            # Not readable that way either: the code is still running, or Resolve is not
            # in front (the user went to another app).
            if look is None and not is_resolve(_frontmost()):
                _front.forward()
                running = _running_resolve()
                _activate(running[0] if running else RESOLVE_BUNDLE_ID)
        if look is None:
            held = 0
        else:
            seen = look.output
            reply = _parse(seen, rid)
            if reply and reply.kind != ignore and (reply.kind != "part" or reply.n == want_part):
                if quietly:
                    _quiet.arrived(True)
                return reply
            held = held + 1 if look.held else 0
            if held >= _HELD_LOOKS and time.monotonic() - pressed >= _HELD_SECONDS:
                # Return did not arrive (seen on 21.2.0 Free with the user at the keyboard).
                # Nothing ran, so the line can be typed again; the second time Resolve comes
                # forward and System Events presses Return, in case keys for one process do
                # not arrive here.
                if quietly:
                    _quiet.arrived(False)
                if again:
                    _wipe(rid)
                    raise ConsoleError(_TYPE_ERRORS["NORETURN"])
                again, held, quietly = True, 0, False
                _press(text, own_key=True)
                pressed = time.monotonic()
        if time.monotonic() >= deadline:
            tail = " | ".join(line for line in seen.strip().splitlines()[-3:])[-400:]
            raise ConsoleError(
                "Resolve's Console did not answer in time. The code may still be running (long "
                "imports or renders): wait, then check get_resolve_state. " + MODAL_HINT
                + (f" Last lines in the Console: {tail}" if tail else ""))
        time.sleep(0.01 if quietly else 0.05)


def _ask(rid: str, code: str, timeout: float) -> str:
    call = f'__rp_console.run("{rid}", {_lua_ascii(code)})'
    reply = _send(rid, f"if __rp_console and __rp_console.version == {lua_string(__version__)} "
                       f'then {call} else print("@@" .. "rp:{rid}:need@@") end', timeout)
    if reply.kind == "need":   # first request of this Resolve session, or another server version
        reply = _send(rid, "(function()\n" + render_console_script() + "\nend)()\n" + call,
                      timeout, ignore="need")
    if reply.kind != "part":
        raise ConsoleError("Resolve's Console lost the answer to this request; try it again.")
    texts = [reply.text]
    for n in range(2, reply.parts + 1):
        more = _send(rid, f'__rp_console.part("{rid}", {n})', 30.0, want_part=n)
        if more.kind != "part" or more.parts != reply.parts:
            raise ConsoleError("Resolve's Console lost the rest of a long answer (another request "
                               "ran in between); try it again.")
        texts.append(more.text)
    return "".join(texts)


def exec_lua(code: str, timeout: float = 30.0) -> BridgeResult:
    """Run ``code`` inside Resolve through its Console window; same result as the bridge's
    ``exec_lua``. Raises ConsoleUnavailable when this machine cannot do it and ConsoleError
    when the Console could not be driven or did not answer."""
    st = status()
    if not st.usable:
        raise ConsoleUnavailable(st.detail)
    start = time.monotonic()
    if not _lock.acquire(timeout=timeout):
        raise BridgeBusy("Another request from this session is still running; retry shortly.")
    continuing = _front.begin()   # takes over what the request before this one still owes
    _window.begin(continuing=continuing)
    try:
        try:
            # One typist at a time, also across resolve-pilot sessions on this machine.
            with file_lock(bridge_dir() / "console.lock", timeout):
                _window.before_touch()
                rid = uuid.uuid4().hex[:12]
                text = _ask(rid, code, timeout)
        except LockTimeout:
            raise BridgeBusy(
                "Another resolve-pilot session is typing into the Console right now; retry shortly."
            ) from None
    finally:
        try:
            holding = _front.end()
            _window.end(front_holding=holding)
        finally:
            _lock.release()
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or payload.get("id") != rid:
        raise ConsoleError("Resolve's Console answered with something that is not this request's "
                           "result; try it again.")
    return BridgeResult(
        ok=bool(payload.get("ok")),
        result=payload.get("result"),
        error=payload.get("error"),
        output=payload.get("output") or "",
        elapsed_seconds=round(time.monotonic() - start, 3),
        output_truncated=bool(payload.get("output_truncated")),
        result_truncated=bool(payload.get("result_truncated")),
    )
