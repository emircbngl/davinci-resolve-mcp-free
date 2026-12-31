"""Which tools have been run against a real DaVinci Resolve, where, and how.

The test suite runs the bridge against a mock Resolve, so a green suite says
nothing about how Resolve itself behaves. This ledger records what the
maintainers ran live (from their test notes; the changelog has the highlights):
the Resolve version and edition, the OS, the channel that reached Resolve, and
what the run covered. ``resolve://capabilities`` and the matrix in README.md are
built from it. Add a tool to ``LIVE`` only after running it in Resolve, and put
every other tool that needs Resolve in ``NOT_YET`` (a test enforces this, so a
new tool cannot slip into the matrix as silently "unknown").

Regenerate the README matrix with ``python -m resolve_pilot.verified README.md``.
"""
from __future__ import annotations

import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class LiveCheck:
    resolve: str   # version and edition, e.g. "20.3 Free"
    os: str
    channel: str   # what reached Resolve: "bridge", "macos_ui", or "file import"
    scope: str = ""  # what the run covered, or what it left out


def _r20(channel: str, scope: str = "") -> LiveCheck:
    return LiveCheck(resolve="20.3 Free", os="macOS", channel=channel, scope=scope)


LIVE: dict[str, LiveCheck] = {
    "resolve_pilot_status": _r20("bridge", "channel switches from manual to bridge; 20.3.2 from the "
                                           "Mac App Store found as such"),
    "setup_bridge": _r20("bridge", "install into Workspace › Scripts, status; start with the bridge "
                                   "already running and from a closed Resolve (the menu click: tests only); "
                                   "on 20.3.2 from the Mac App Store, start hands back the Console's "
                                   "dofile line, and that line starts the bridge"),
    "run_lua": _r20("bridge", "results and errors; `return _G` does not hang. print capture and "
                              "request globals were re-checked on 21.2.0 console, not on 20.3"),
    "get_resolve_state": _r20("bridge"),
    "inspect_fusion": LiveCheck("21.2.2 Free", "macOS", "console",
                                "a lower third template (its group first, then what is inside), a "
                                "title of add_title, a clip with a zoom of animate_clip"),
    "insert_fusion_template": LiveCheck("21.2.2 Free", "macOS", "console",
                                        "Digital Glitch, Drop In, Rise Fade, Outline Offset, Simple "
                                        "Two Lines, Text+, the generator 3DLogo Left Right; on a 24 and a 29.97 fps "
                                        "timeline, frame for frame; a wrong name leaves nothing behind"),
    "set_fusion_inputs": LiveCheck("21.2.2 Free", "macOS", "console",
                                   "Turkish names in five templates (letter-by-letter animation "
                                   "kept), in a Text+ and in a title of add_title, seen in frames "
                                   "and in a Deliver render"),
    "set_transition": LiveCheck("21.2.2 Free", "macOS", "console",
                                "Cross Dissolve and Push across a cut, Dip To Color at the start, "
                                "Glitch (Fusion) at the end, all seen in Deliver renders; an audio "
                                "cross fade; shortened, occupied, no material, unknown name, removed"),
    "clip_effects": LiveCheck("21.2.2 Free", "macOS", "console",
                              "list; Gaussian Blur added to two clips and taken off one. Studio-only "
                              "effects were not tried"),
    "move_clips": LiveCheck("21.2.2 Free", "macOS", "console",
                            "later, to V2 with its sound to A2, back, two clips together; an "
                            "occupied place refused"),
    "import_timeline": _r20("bridge", "FCPXML from export_fcpxml; paths with spaces, # and non-ASCII; "
                                      "with plan_id a 198-clip cut passes, a wrong frame rate is named"),
    "add_markers": _r20("bridge", "seconds and frames on a 24 fps timeline; a second marker on "
                                  "the same frame is skipped. 23.976 / 29.97 DF not re-run on 20.3"),
    "add_quality_markers": _r20("bridge", "re-runs replace only their own markers"),
    "set_clip_color": _r20("bridge", "that run found transitions being colored too; re-checked "
                                      "on 21.2.0 console, not on 20.3"),
    "apply_lut": _r20("bridge", "a LUT from outside Resolve's LUT folder, copied in; the built-in "
                            "hlg-to-rec709 on 198 phone HDR clips (37-41 dB against Apple's "
                            "own conversion), an SDR timeline left alone"),
    "grade_clips": _r20("bridge", "CDL grade, copy, reset; change measured on exported frames"),
    "queue_render": _r20("bridge", "known preset queued, an unknown one lists the presets; "
                                   "format / codec / size / range: a 3 s 1080×1920 H.264 MP4"),
    "make_format_version": _r20("bridge", "9:16 copy of a 16:9 edit, rendered filled edge to edge"),
    "manage_timelines": _r20("bridge"),
    "manage_projects": _r20("bridge", "list; create a scratch project (listed once saved); open the "
                                      "test project again with its current timeline; wrong names"),
    "edit_markers": _r20("bridge"),
    "export_chapters": LiveCheck("21.2.0 Free", "macOS", "console",
                                 "five Turkish-named markers of one color: one 5 s after another and "
                                 "one 5 s before the end dropped and said; background run with "
                                 "Finder frontmost"),
    "animate_clip": LiveCheck("21.2.0 Free", "macOS", "console",
                              "render: a 1.0x to 1.6x push in on an iPhone HLG clip (tagged "
                              "-180) laid on V2 over it, upright, HLG kept, from the clip's own "
                              "range; dynamic_zoom on a test clip: 1.25x to full frame"),
    "keyframe_fusion": LiveCheck("21.2.0 Free", "macOS", "console",
                                 "Size and Center (an XY path) keyed on a Text+ from Resolve, "
                                 "read back and seen growing and moving; a video clip refused"),
    "make_overlay": LiveCheck("21.2.0 Free", "macOS", "console",
                              "a Turkish lower third placed at 1 s on a 3840x2160 24 fps "
                              "timeline: size and fps taken from it, V2 added, the band "
                              "sliding in over the picture with its alpha kept, gone by 4.9 s"),
    "render_status": _r20("bridge"),
    "open_page": _r20("bridge", "all seven pages"),
    "timeline_frames": _r20("bridge", "playhead and page put back"),
    "add_subtitles": _r20("bridge", "timelines starting at 0 and at 01:00:00:00; a plan's 176 "
                                    "captions, each within a frame of the file"),
    "add_title": _r20("bridge", "overlay above V1, the edit left alone"),
    "checkpoint": _r20("bridge", "save, list, restore, .drp backup"),
    "import_media": _r20("bridge", "bins, files already in the bin reused"),
    "append_clips": _r20("bridge", "new timeline, exact source ranges, 23.976 into 24, audio on "
                                   "A2 at a record time"),
    "remove_clips": _r20("bridge", "ripple delete"),
    "set_clip_properties": _r20("bridge", "zoom, pan, opacity, flip, scaling, clip enable; read "
                                          "back and checked with timeline_frames"),
    "set_tracks": _r20("bridge", "rename, lock, add"),
    "export_timeline": _r20("bridge", "FCPXML, EDL, OTIO, DRT, AAF, CSV"),
    "screenshot_resolve": _r20("macos_ui"),
    "menu_pick": _r20("macos_ui", "Workspace › Scripts › ResolvePilotBridge; Workspace › Console on "
                                  "20.3.2 from the Mac App Store in Spanish (clicked as Área de "
                                  "trabajo › Consola de comandos)"),
    "export_fcpxml": _r20("file import", "imported with import_timeline: clips, dissolves, the "
                                         "music bed on its own audio track; a 198-clip cut of 10 "
                                         "phone clips frame for frame, turned sources arriving "
                                         "turned and zoomed to fit"),
    "export_srt": _r20("file import", "non-ASCII captions"),
}

# The same tools on Resolve 21.2.0 Free (macOS), where the bridge cannot run: through the
# console channel (the server types into Workspace > Console and reads the answer).
LIVE_CONSOLE: dict[str, str] = {
    "resolve_pilot_status": "channel is console",
    "setup_bridge": "start with Resolve open: the Console answers, no bridge",
    "run_lua": "values, print output, Lua errors; a 370 KB answer in seven parts; two print "
               "lines captured and a request global still there on the next call; background run "
               "with Finder frontmost and parked Console",
    "get_resolve_state": "198 clips with their sources; markers; background run with Finder "
                         "frontmost and parked Console",
    "import_timeline": "the 198-clip cut with plan_id: every clip on the plan's frames",
    "manage_projects": "list; create an empty project; open the first one again; a wrong name",
    "manage_timelines": "list, open",
    "import_media": "two files into a new bin",
    "append_clips": "a new timeline from three source ranges; a requested 23.976 or 29.97 is "
                    "refused and nothing is appended (whole-number 25 still applies)",
    "remove_clips": "ripple delete of one clip",
    "set_clip_color": "two clips colored; the cross dissolve between them left uncolored",
    "set_clip_properties": "zoom and opacity, read back and seen in a frame",
    "set_tracks": "rename, add a video track",
    "add_title": "Turkish letters, seen in a frame; animation slide_up, pop and typewriter keyed "
                 "in and faded out, seen frame by frame",
    "grade_clips": "saturation 0, measured on exported frames and seen",
    "edit_markers": "list, update, delete; background run with Finder frontmost",
    "add_quality_markers": "markers from a file's silent stretch",
    "export_timeline": "FCPXML, EDL",
    "make_format_version": "9:16 copy",
    "queue_render": "a 2 s H.264 MP4, rendered and probed",
    "open_page": "color, edit, deliver, media",
    "apply_lut": "the built-in hlg-to-rec709 on 198 clips, looked at with timeline_frames",
    "add_markers": "seconds and a Turkish note on a 23.976 timeline from FCPXML (frame 1439 "
                   "is 00:00:59:23) and a 29.97 DF timeline (frame 1798 is 00:00:59;28); "
                   "background run with Finder frontmost and parked Console",
    "add_subtitles": "a plan's 176 captions, then replaced",
    "timeline_frames": "three positions from four pages; from Deliver the stills are taken on Edit",
    "checkpoint": "save, list, restore, .drp backup",
    "render_status": "an empty queue; a job until it is complete",
}

# And on 21.2.2 Free (macOS), the same way.
LIVE_21_2_2: dict[str, str] = {
    "run_lua": "values, tables, errors",
    "manage_timelines": "list, open",
    "append_clips": "new timelines from source ranges, a phone clip among them",
    "import_timeline": "a 29.97 fps timeline from FCPXML",
    "timeline_frames": "titles, templates, transitions, effects, fades and moves",
    "queue_render": "seven timelines rendered to H.264 MP4 and looked at",
    "add_title": "editable=true: 7 s with slide_up, 15 s with pop, 3 s with fade at 29.97 fps, its words changed "
                 "afterwards, seen in frames and in a Deliver render",
    "keyframe_fusion": "Size and Center of a title of add_title, keyed twice",
    "animate_clip": "fusion: a zoom on a test clip and on a sideways-tagged phone clip, seen in frames "
                    "and in a Deliver render; changed twice, removed",
    "set_clip_properties": "speed 200, 50 and -100 %, with and without ripple; fades on picture and "
                           "sound, one longer than its clip refused",
}

LATER = (("21.2.0 Free", LIVE_CONSOLE), ("21.2.2 Free", LIVE_21_2_2))

# Tools that need Resolve but have not been run in it yet, with what to check.
NOT_YET: dict[str, str] = {
    "ripple_shift": "tested against the mock only; it makes the MoveItems call move_clips makes, "
                    "once per track",
    "group_clips": "tested against the mock only: SetClipsLinked, and CreateCompoundClip on an edit "
                   "(add_title uses it on a scratch timeline). To check: where the compound and its sound land",
    "clip_takes": "tested against the mock only: AddTake, SelectTakeByIndex, DeleteTakeByIndex, "
                  "FinalizeTake on Free. To check: whether a take's end frame is exclusive, and whether "
                  "adding one selects it",
    "mark_in_out": "tested against the mock only: Get / Set / ClearMarkInOut on Free. To check: whether "
                   "marks count from 0 or from the start frame, and whether the out frame is inside the range",
    "render_versions": "tested against the mock only; it does what make_format_version and queue_render "
                       "do. To check: StartRendering with a list of jobs, ProRes, and 2160x3840 on Free",
    "manage_renders": "tested against the mock only: DeleteRenderJob, StopRendering, SaveAsNewRenderPreset",
    "grade_versions": "tested against the mock only, written from Resolve's API documentation; to check: "
                      "whether a new version starts from the grade shown, and remote versions",
    "color_groups": "tested against the mock only, written from Resolve's API documentation",
    "color_nodes": "tested against the mock only, written from Resolve's API documentation; to check: "
                   "the switch seen in a frame",
    "save_grade": "tested against the mock only, written from Resolve's API documentation; to check: "
                  "whether the gallery has to be open for a .drx, and the LUT put back with apply_lut",
    "media_pool": "tested against the mock only. To check in Free's Lua: whether GetClipProperty "
                  "gives Usage, Online Status and Proxy Media Path, and GetMetadata without a "
                  "field all of them; a compound clip and synced sound with find=unused",
    "edit_media_pool": "tested against the mock only. To check in Free's Lua: SetMetadata, AddFlag, "
                       "ClearFlags, MoveClips over many clips, LinkProxyMedia and "
                       "UnlinkProxyMedia",
    "send_keystroke": "not run on 21.2.0: System Events Apple events are denied (-1743), "
                      "so no key was sent",
    "reset_console": "tested against a stand-in for the Console only",
    "open_ai_feature": "smart reframe and voice isolation return ok false and open no dialog "
                       "(Studio-only); scene cut detection was not opened (-1743)",
    "duplicate_title": "tested against the mock only; a native title goes the way of "
                       "insert_fusion_template, from a copy of the timeline",
    "make_word_captions": "the file is checked frame by frame outside Resolve; it is the same kind "
                          "make_overlay lays on the timeline",
}

UNTESTED = ("No tool has been run by the maintainers through Resolve Studio's Python API (the "
            "studio channel) or on Windows or Linux (some API behaviour in resolve://traps was "
            "measured with Python on 21.0.4). On Resolve 21.2.0 Free (macOS) the maintainers "
            "measured that the bridge cannot start (the Scripts menu starts nothing; the "
            "Console's Lua has no file access); the tools marked \"Console window\" were run "
            "there or on 21.2.2 Free through the console channel, the others not yet. Users report the bridge "
            "starting from the Console on 21.1.1 Free and not on 21.1.2 Free. On Windows and "
            "Linux, Resolve Free 21.1.2+ is left with pasting Lua by hand. A Console probe on "
            "21.2.0 Free printed, tab-separated, `nil	nil	table	nil	nil	userdata	nil	"
            "function	function	table	function	function` for type(io), type(ffi), type(bmd), "
            "type(bmd.readfile), type(bmd.writefile), type(fusion), type(require), type(load), "
            "type(loadstring), type(os), type(os.getenv) and type(bmd.getusing). "
            "fusion:LoadComp can read a .comp and nothing there can write a file, so the bridge "
            "still has no file transport on 21.1.2+ Free.")


def entry(name: str) -> dict[str, Any] | None:
    """The live check for a tool as plain data, or None."""
    check = LIVE.get(name)
    if not check:
        return None
    out = asdict(check)
    also = [asdict(LiveCheck(version, "macOS", "console", runs[name])) for version, runs in LATER if name in runs]
    if also:
        out["also"] = also
    return out


_CHANNEL_LABEL = {"studio": "Studio API", "bridge": "bridge", "console": "Console window",
                  "manual": "paste Lua", "macos_ui": "macOS UI"}

# For tools that reach Resolve some other way than a channel.
_VIA = {"resolve_pilot_status": "bridge heartbeat, Resolve's process",
        "setup_bridge": "Resolve's Scripts folder",
        "export_fcpxml": "a file you import", "export_srt": "a file you import"}

START, END = "<!-- verified-matrix:start -->", "<!-- verified-matrix:end -->"


def markdown_table(tools: dict[str, dict[str, Any]]) -> str:
    """The README matrix, from resolve://capabilities' per-tool entries."""
    rows = ["| Tool | Reaches Resolve through | Run in real Resolve | Covered |",
            "|---|---|---|---|"]
    for name, info in tools.items():
        if not info.get("needs_resolve") and name not in LIVE:
            continue
        via = " · ".join(_CHANNEL_LABEL.get(c, c) for c in info.get("channels", [])) or _VIA.get(name, "")
        check = LIVE.get(name)
        if check:
            ran = f"✅ {check.resolve}, {check.os} ({_CHANNEL_LABEL.get(check.channel, check.channel)})"
            covered = check.scope
            for version, runs in LATER:
                if name in runs:
                    ran += f"<br>✅ {version}, macOS (Console window)"
                    covered += f"<br>{version.split()[0]}: {runs[name]}"
        else:
            ran, covered = "not yet", NOT_YET.get(name, "")
        rows.append(f"| `{name}` | {via} | {ran} | {covered} |")
    return "\n".join(rows)


def readme_block(tools: dict[str, dict[str, Any]]) -> str:
    return f"{START}\n{markdown_table(tools)}\n\n{UNTESTED}\n{END}"


def update_readme(path: Path, tools: dict[str, dict[str, Any]]) -> bool:
    """Rewrite the matrix between the markers; returns whether the file changed."""
    text = path.read_text(encoding="utf-8")
    start, end = text.index(START), text.index(END) + len(END)
    new = text[:start] + readme_block(tools) + text[end:]
    if new != text:
        path.write_text(new, encoding="utf-8")
    return new != text


if __name__ == "__main__":
    from resolve_pilot import mcp_server

    target = Path(sys.argv[1] if len(sys.argv) > 1 else "README.md")
    changed = update_readme(target, mcp_server.capabilities()["tools"])
    print(f"{target}: {'updated' if changed else 'already up to date'}")
