"""Known traps: Resolve behaviour that surprises scripts, and what resolve-pilot does about it.

One source of truth, served three ways: the ``resolve://traps`` MCP resource,
``get_workflow_guide("traps")``, and one-line ``known_trap`` hints pushed into
results where the trap is certain to apply (bridge timeouts, run_lua code that
calls an affected API method).

``source`` says how we know: ``measured`` means resolve-pilot reproduced it on a
real Resolve (the version is in ``measured_on``); ``reported`` means other Resolve
scripting projects describe it and resolve-pilot has not reproduced it yet.
Add a trap only after measuring it, or mark it ``reported``.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Literal


@dataclass(frozen=True)
class Trap:
    id: str
    title: str
    symptom: str
    cause: str
    handling: str  # what resolve-pilot does about it
    source: Literal["measured", "reported"]
    measured_on: str  # Resolve version / edition, or "" when only reported
    tools: tuple[str, ...] = ()
    lua_methods: tuple[str, ...] = field(default=(), repr=False)  # run_lua code calling these gets the hint

    def hint(self) -> str:
        return f"Known trap ({self.id}): {self.title}. {self.handling}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["tools"] = list(self.tools)
        d.pop("lua_methods")
        return d


TRAPS: tuple[Trap, ...] = (
    Trap(
        id="modal-dialog-blocks-api",
        title="A modal dialog in Resolve blocks the scripting API",
        symptom="Bridge requests time out or the bridge heartbeat goes stale while Resolve "
                "looks idle.",
        cause="While a modal dialog (an upgrade prompt for a Studio-only feature, a save or "
              "import prompt, an error box) is open, Resolve does not run script calls.",
        handling="Bridge timeouts say a modal dialog may be blocking the scripting API: check "
                 "screenshot_resolve (macOS) or ask the user to close any open dialog in Resolve.",
        source="reported",
        measured_on="",
        tools=("run_lua", "get_resolve_state", "setup_bridge"),
    ),
    Trap(
        id="subtitle-append-frame-range-crash",
        title="Appending a subtitle item with a frame range crashes Resolve",
        symptom="Resolve quits while appending an .srt item to the timeline.",
        cause="AppendToTimeline with a subtitle media pool item plus startFrame / endFrame (or a "
              "mediaType) crashes Resolve.",
        handling="add_subtitles appends subtitle items without a range; append_clips refuses "
                 "subtitle files. In run_lua, append subtitle items as a bare item only.",
        source="measured",
        measured_on="Resolve 20.3 Free (macOS), reproduced twice",
        tools=("add_subtitles", "append_clips", "run_lua"),
        lua_methods=("AppendToTimeline",),
    ),
    Trap(
        id="subtitles-land-at-playhead",
        title="Subtitles are appended at the playhead, not at the timeline start",
        symptom="Captions land seconds late (by wherever the playhead was).",
        cause="Appending a subtitle item places it at the current playhead position.",
        handling="add_subtitles parks the playhead on the first frame for the append, puts it "
                 "back afterwards, and reads the captions back to check their times.",
        source="measured",
        measured_on="Resolve 20.3 Free (macOS)",
        tools=("add_subtitles", "run_lua"),
    ),
    Trap(
        id="setlut-needs-lut-folder",
        title="SetLUT only accepts LUTs inside Resolve's LUT folder",
        symptom="SetLUT returns false and nothing changes.",
        cause="Resolve rejects LUT paths outside its LUT folder.",
        handling="apply_lut copies the LUT into <LUT folder>/resolve-pilot/, refreshes the LUT "
                 "list, and returns ok: false if Resolve still rejects every clip.",
        source="measured",
        measured_on="Resolve 20.3 Free (macOS)",
        tools=("apply_lut", "run_lua"),
        lua_methods=("SetLUT",),
    ),
    Trap(
        id="transitions-listed-as-items",
        title="GetItemListInTrack returns transitions as timeline items",
        symptom="Clip counts include dissolves; clip colors or LUTs are applied to transitions.",
        cause="Transitions (e.g. Cross Dissolves from an FCPXML) come back as items without a "
              "media pool item.",
        handling="Every resolve-pilot action filters transitions out; get_resolve_state reports "
                 "them as transition_count.",
        source="measured",
        measured_on="Resolve 20.3 Free (macOS)",
        tools=("get_resolve_state", "set_clip_color", "apply_lut", "set_clip_properties",
               "remove_clips", "run_lua"),
        lua_methods=("GetItemListInTrack",),
    ),
    Trap(
        id="api-tables-carry-flags",
        title='Tables from the Resolve API carry a "__flags" key',
        symptom='Lists arrive as {"1": ..., "__flags": ...} objects instead of arrays.',
        cause="Resolve tags the tables it returns with an internal __flags entry.",
        handling="The bridge skips __flags and encodes such lists as JSON arrays.",
        source="measured",
        measured_on="Resolve 20.3 Free (macOS)",
        tools=("run_lua",),
    ),
    Trap(
        id="script-env-vs-loadstring-globals",
        title="Resolve runs scripts in their own environment; loadstring compiles against the "
              "real globals",
        symptom="Code run by the bridge could not see the rp helpers and its print() output was "
                "lost.",
        cause="Script-environment globals are invisible to chunks compiled with loadstring.",
        handling="Each run_lua request gets an environment with rp and a capturing print; "
                 "globals it sets still persist between requests, in the bridge's own table "
                 "rather than Resolve's real globals.",
        source="measured",
        measured_on="Resolve 20.3 Free (macOS)",
        tools=("run_lua",),
    ),
    Trap(
        id="bridge-started-from-project-manager",
        title="A bridge started from the Project Manager has no usable Resolve object",
        symptom="Every API call fails with a cryptic error.",
        cause="Started while no project is open, the script gets a Resolve object that cannot "
              "do anything.",
        handling="Bridge errors then say to open a project and start the bridge again.",
        source="measured",
        measured_on="Resolve 20.3 Free (macOS)",
        tools=("setup_bridge", "run_lua"),
    ),
    Trap(
        id="dissolve-into-silent-clip-makes-compound",
        title="A dissolve into a clip without audio makes Resolve wrap it in a compound clip",
        symptom="After an FCPXML import, a clip shows up as a compound clip.",
        cause="Resolve's FCPXML import wraps a silent clip that has a dissolve leading into it.",
        handling="Plan validation warns about it; set transition_out_seconds=0 on the clip "
                 "before it for a plain clip.",
        source="measured",
        measured_on="Resolve 20.3 Free (macOS)",
        tools=("create_plan", "edit_plan", "export_fcpxml", "import_timeline"),
    ),
    Trap(
        id="resolve-21-1-free-lua-sandbox",
        title="Resolve 21.1 Free restricts Console Lua; from 21.1.2 the bridge cannot start "
              "and the Console window takes its place (macOS)",
        symptom="On 21.1 Free, scripts that read or write files or require modules fail and "
                "Workspace > Scripts entries do nothing. On 21.1.2 Free, dofile is nil too and "
                "the pasted bridge stops with \"this Lua has neither io nor ffi\". On 21.2.0 Free "
                "clicking the bridge in Workspace > Scripts starts no script process at all.",
        cause="Resolve 21 takes file access away from scripting in the Free edition, step by "
              "step: io, os.execute, package and debug from 21.1; dofile and ffi from 21.1.2 "
              "(reported on 21.1.1 and 21.1.2 Free, macOS). Measured in the Console of 21.2.0 "
              "Free (macOS): io, ffi, dofile, require, package, os.execute, os.remove, os.rename "
              "and bmd.readfile / writefile / readdir / createdir / getclipboard / setclipboard / "
              "executebg are nil; resolve, fusion, loadstring, os.getenv, bmd.wait, "
              "bmd.fileexists, bmd.readstring and bmd.writestring are there. That is a removal "
              "on purpose, so resolve-pilot does not look for a way around it. Probed again in "
              "the 21.2.0 Free Console: print(type(io), type(ffi), type(bmd), "
              "bmd and type(bmd.readfile), bmd and type(bmd.writefile), type(fusion), "
              "type(require), type(load), type(loadstring), type(os), os and type(os.getenv), "
              "type(bmd and bmd.getusing)) printed, tab-separated, nil, nil, table, nil, nil, "
              "userdata, nil, function, function, table, function, function. fusion:LoadComp "
              "read a .comp (a Text+ StyledText came back) and there is no comp:Save, "
              "bmd.writefile or io to write one. copyfile calls io.open and fails; ZipFile "
              "needs ffi; fusion:Execute, RunScript and the action strings for writefile and "
              "createdir returned nil and created no file. fusion:MapPath and bmd.fileexists "
              "do not read or write a file. No read-and-write primitive was found.",
        handling="The bridge falls back to LuaJIT's ffi for its files when io is missing, and "
                 "setup_bridge returns a console_command (dofile) to paste into the Console; that "
                 "is reported working on 21.1.1. On 21.1.2+ Free resolve_pilot_status and "
                 "setup_bridge say the bridge cannot start. Lua typed at the Console prompt "
                 "still runs with the full Resolve API there, and that is all the console channel "
                 "uses: on macOS the server puts a tool's Lua into the Console's input through "
                 "Accessibility, presses Return and reads the printed answer (measured on 21.2.0 "
                 "Free: a 198-clip import checked against its plan, LUT, markers, subtitles, "
                 "stills). Nothing is written or read by Lua inside Resolve. The Console keeps "
                 "its last 131,072 characters and drops a longer line whole, so answers come in "
                 "parts of 60,000. Resolve stays in the background: System Events does not list "
                 "the Console then (the panel hides), but Accessibility hands it out as Resolve's "
                 "focused window and a Return sent to Resolve's process runs the line (AXConfirm "
                 "and trailing newlines on the Console input do nothing; AXRaise is its only "
                 "action). Opening a closed Workspace > Console activates Resolve for ~0.23 s "
                 "before focus is returned immediately to the user's app. Because the Console is "
                 "an AXFloatingWindow (Quartz layer 3 above the layer-0 project window) that "
                 "cannot be ordered behind Resolve, AXMinimized refuses input focus without "
                 "unminimizing (~0.6-1.3 s Dock animation), and macOS clamps off-screen "
                 "AXPosition values to a display edge (~40x24 px at minimum AXSize 66x25), a "
                 "server-opened Console can be shrunk and parked at the bottom-right display "
                 "corner and kept open across bursts (RESOLVE_PILOT_CONSOLE_WINDOW=hide; restored "
                 "and closed on server exit). Off by default: a server killed while it was parked "
                 "left the Console 66x25 at the screen's edge. A Console the user already had open is restored in place. "
                 "Resolve otherwise comes to the front only when the Console cannot be reached "
                 "quietly (a modal dialog or Project Manager open; RESOLVE_PILOT_CONSOLE=front "
                 "asks for it always) and then stays there for RESOLVE_PILOT_CONSOLE_HOLD seconds "
                 "after a call (default 4). On Windows and Linux the manual channel is left: give "
                 "the user lua_code and the instructions. The 21.2.0 measurement found no other "
                 "file primitive, so none was added beside io, and ffi where io is missing.",
        source="measured",
        measured_on="21.2.0 Free, macOS (21.1.x: reported)",
        tools=("setup_bridge", "run_lua", "resolve_pilot_status"),
    ),
    Trap(
        id="claude-desktop-python-app-permissions",
        title="Python.app may be the app that needs macOS permissions",
        symptom="Screenshots or UI automation stay blocked after allowing the host app in "
                "System Settings.",
        cause="Some MCP hosts start servers through a helper that makes the Python "
              "interpreter responsible for its own privacy permissions.",
        handling="Permission hints name the app macOS actually checks (often Python.app).",
        source="measured",
        measured_on="macOS with Claude Desktop",
        tools=("screenshot_resolve", "send_keystroke", "menu_pick", "open_ai_feature", "open_page"),
    ),
    Trap(
        id="duplicate-timeline-becomes-current",
        title="DuplicateTimeline makes the copy the current timeline",
        symptom="After duplicating as a backup, later edits land on the copy.",
        cause="DuplicateTimeline silently switches the current timeline to the duplicate.",
        handling="checkpoint(action='save') switches back to the original after copying. In "
                 "run_lua, remember the original and restore it with "
                 "project:SetCurrentTimeline(original).",
        source="measured",
        measured_on="Resolve 20.3 Free (macOS)",
        tools=("checkpoint", "run_lua"),
        lua_methods=("DuplicateTimeline",),
    ),
    Trap(
        id="fusion-title-insert-edit",
        title="InsertFusionTitleIntoTimeline is an insert edit on V1 at the playhead",
        symptom="Adding a title splits the clip under the playhead and ripples everything after "
                "it to the right; with V1 locked nothing is inserted.",
        cause="The call always inserts on V1 at the playhead; locking or disabling V1 does not "
              "redirect it to another track.",
        handling="add_title builds the title on a scratch timeline, wraps it as a compound clip "
                 "and appends it on a free track above V1. For an installed template, "
                 "insert_fusion_template decomposes a temporary nest on Resolve 21.2.1+.",
        source="measured",
        measured_on="Resolve 20.3 Free (macOS)",
        tools=("add_title", "insert_fusion_template", "run_lua"),
        lua_methods=("InsertFusionTitleIntoTimeline",),
    ),
    Trap(
        id="textplus-font-keeps-style",
        title="Text+ keeps its Style when only Font changes",
        symptom="A title with a new font looks fine in the timeline, but every render fails with "
                "\"The Fusion composition ... could not be processed\"; ResolveDebug.txt says "
                "\"Font Not Found: Heiti TC Semibold\".",
        cause="Text+ starts as Open Sans Semibold. Setting Font alone leaves Style at Semibold, and "
              "a family without that style (Heiti TC has only Light and Medium) cannot be loaded. "
              "The default font has no CJK glyphs, so Chinese / Japanese / Korean titles need a "
              "font. Some system fonts (PingFang on macOS) are not visible to Fusion at all.",
        handling="add_title checks font and style against Fusion's FontManager:GetFontList() "
                 "before building anything, picks a style the family has when none is given, and "
                 "refuses an unknown family (with similar_fonts) or style (with the family's styles).",
        source="measured",
        measured_on="Resolve 21.1.1 Free (macOS)",
        tools=("add_title", "run_lua"),
    ),
    Trap(
        id="deleteclips-needs-edit-page",
        title="DeleteClips only works on the Edit page",
        symptom="DeleteClips returns false or deletes nothing on other pages.",
        cause="The call is page-gated.",
        handling="remove_clips switches to the Edit page for the delete, switches back, and "
                 "counts the clips that are actually gone.",
        source="measured",
        measured_on="Resolve 21.0.4 Free (Python)",
        tools=("remove_clips", "run_lua"),
        lua_methods=("DeleteClips",),
    ),
    Trap(
        id="append-endframe-exclusive",
        title="AppendToTimeline endFrame is exclusive and counts source frames",
        symptom="Clips come out one frame short or long, or the wrong length with mixed frame "
                "rates.",
        cause="startFrame / endFrame are frames of the source clip at its own frame rate, and "
              "endFrame is not included.",
        handling="append_clips converts source seconds with the clip's own fps, treats the out "
                 "point as exclusive, and warns when the landed length differs.",
        source="measured",
        measured_on="Resolve 21.0.4 Free (Python) and Resolve 20.3 Free (bridge)",
        tools=("append_clips", "run_lua"),
        lua_methods=("AppendToTimeline",),
    ),
    Trap(
        id="mac-app-store-scripts-in-container",
        title="Resolve from the Mac App Store does not list the bridge in Workspace > Scripts",
        symptom="After setup_bridge install, Workspace > Scripts says No Scripts (or lists "
                "nothing of resolve-pilot's), and a click on ResolvePilotBridge never "
                "lands.",
        cause="The App Store build (com.blackmagic-design.DaVinciResolveLite, in "
              "/Applications/DaVinci Resolve.app) runs sandboxed: its Lua HOME is "
              "~/Library/Containers/com.blackmagic-design.DaVinciResolveLite/Data, and "
              "Workspace > Scripts lists only the scripts inside that container. Its Lua could "
              "still read and write ~/.resolve-pilot/bridge, so the bridge runs once started.",
        handling="resolve_pilot_status reports resolve_app_store and says to start the bridge "
                 "from Workspace > Console with setup_bridge's console_command (a dofile of "
                 "the installed script); setup_bridge start does not click the menu there and "
                 "hands back that line instead. If the bridge cannot write its folder, use "
                 "channel='console'.",
        source="measured",
        measured_on="Resolve 20.3.2 Free (Mac App Store), macOS",
        tools=("setup_bridge", "resolve_pilot_status"),
    ),
    Trap(
        id="menus-in-resolves-language",
        title="Resolve's menus are in the language of its interface",
        symptom="Menu clicks by English name fail on a Resolve set to another language; with "
                "the Console closed, the console channel used to end with \"the windows kept "
                "changing\".",
        cause="Menu titles follow Resolve's interface language: in Spanish Workspace > Scripts "
              "> Console is Área de trabajo > Secuencias de comandos > Consola de comandos.",
        handling="menu_pick and the console channel try the Spanish titles of Workspace, "
                 "Scripts and Console after the English ones, choosing by the titles Resolve's "
                 "menu bar shows. Other menus and languages are clicked by the names given: "
                 "pass them in Resolve's language.",
        source="measured",
        measured_on="Resolve 20.3.2 Free (Mac App Store) in Spanish, macOS",
        tools=("menu_pick", "setup_bridge"),
    ),
    Trap(
        id="timeline-fps-fractional-refused",
        title="Resolve 21.2 Free will not set a fractional timeline frame rate",
        symptom="A new timeline asked for at 23.976 or 29.97 stays at the project rate, and a "
                "clip appended afterwards is the wrong length for the rate that was asked for.",
        cause="On 21.2.0 Free, SetSetting and SetSettings of timelineFrameRate accept the "
              "whole-number strings \"24\", \"25\" and \"30\" only after useCustomSettings is "
              "\"1\", and only as strings (the number 25 does not stick). \"23.976\", "
              "\"23.98\", \"29.97\", \"29.97 DF\", \"59.94\", \"59.94 DF\", \"47.952\", comma "
              "decimals and \"24000/1001\" / \"30000/1001\" all return false and leave the rate "
              "unchanged. Drop frame stays off on a 24 or 30 fps timeline. A fractional rate "
              "does exist after an FCPXML import (frameDuration 1001/24000s or 1001/30000s); "
              "tcFormat DF comes in as timelineDropFrameTimecode \"1\" with a semicolon "
              "timecode. SetSettings of \"29.97 DF\" on that timeline still returns false.",
        handling="append_clips reads the rate back. If SetSetting returns false, or the number "
                 "read back is not the one asked for, the call returns ok false, names both "
                 "rates, and appends nothing. The empty timeline is left in place. Import an "
                 "FCPXML timeline for 23.976 or 29.97.",
        source="measured",
        measured_on="21.2.0 Free, macOS",
        tools=("append_clips", "run_lua"),
        lua_methods=("SetSetting",),
    ),
    Trap(
        id="ripple-delete-silence-deletes-clip",
        title="RippleDeleteSilence deletes the whole clip",
        symptom="The call returns true and the clip is gone, speech included.",
        cause="On Resolve Free it takes the first clip away whole, at every threshold and with "
              "the default options, for real speech too. AnalyzeAudioLevels returns nothing.",
        handling="There is no tool for it. Cut silence before the timeline is built: scan_speech, "
                 "then plan_from_transcript with max_pause_seconds.",
        source="measured",
        measured_on="Resolve 21.2.2 Free (macOS)",
        tools=("run_lua",),
        lua_methods=("RippleDeleteSilence",),
    ),
    Trap(
        id="moving-clips-overwrites",
        title="SetPosition and MoveItems overwrite what is in the way",
        symptom="A clip that was moved onto another one cuts it short or removes it, without an error.",
        cause="Both calls are overwrite edits. Linked sound changes tracks by the same number as the "
              "picture, so V1 to V2 also moves A1 to A2.",
        handling="move_clips checks every destination first, the linked sound's too, and refuses with "
                 "`occupied_by`.",
        source="measured",
        measured_on="Resolve 21.2.2 Free (macOS)",
        tools=("move_clips", "ripple_shift", "run_lua"),
        lua_methods=("SetPosition", "MoveItems"),
    ),
    Trap(
        id="ripple-speed-cuts-spanning-clips",
        title="SetSpeed with RippleTimeline cuts clips on other tracks",
        symptom="After a speed change a music bed or title lying across the clip is shorter or in two.",
        cause="The ripple closes or opens the gap on every unlocked track. Without ripple a faster "
              "clip runs on into source material that was trimmed away.",
        handling="set_clip_properties leaves the rest alone unless ripple=true, trims a faster clip to "
                 "the part it showed, and counts the clips a ripple cut in `others_cut`. Lock the "
                 "music's track first.",
        source="measured",
        measured_on="Resolve 21.2.2 Free (macOS)",
        tools=("set_clip_properties", "run_lua"),
        lua_methods=("SetSpeed",),
    ),
    Trap(
        id="transition-without-handles-goes-black",
        title="A transition without spare material dips to black",
        symptom="A dissolve between two clips darkens at the cut, or AddTransition returns nil.",
        cause="Both clips play during a transition. With no source left beyond the cut, alignment "
              "'center' is refused and 'left' is accepted but goes through black.",
        handling="set_transition looks at both sides, moves or shortens the transition to what there "
                 "is, and refuses when there is nothing.",
        source="measured",
        measured_on="Resolve 21.2.2 Free (macOS)",
        tools=("set_transition", "run_lua"),
        lua_methods=("AddTransition",),
    ),
    Trap(
        id="fusion-on-video-clips-needs-21-2-2",
        title="Fusion changes by script on a video clip render only from 21.2.2 on",
        symptom="Keys on a video clip's composition read back correctly, but the picture never moves.",
        cause="Resolve Free 21.2.0 stores them and does not render them; 21.2.2 does, on the "
              "timeline and in Deliver.",
        handling="animate_clip(mode='fusion'), keyframe_fusion and set_fusion_inputs refuse video clips "
                 "before 21.2.2; mode='render' works on every version.",
        source="measured",
        measured_on="Resolve 21.2.0 and 21.2.2 Free (macOS)",
        tools=("animate_clip", "keyframe_fusion", "set_fusion_inputs", "run_lua"),
        lua_methods=("AddFusionComp",),
    ),
    Trap(
        id="second-curve-loses-first-key",
        title="Keying an input a second time loses its first key",
        symptom="After animating an animated Fusion input again, the first keyframe is missing.",
        cause="A new BezierSpline put in the place of a connected one drops its first key at the "
              "first SetKeyFrames.",
        handling="keyframe_fusion and animate_clip take the old curve off first (tool.Input = nil).",
        source="measured",
        measured_on="Resolve 21.2.2 Free (macOS)",
        tools=("keyframe_fusion", "animate_clip", "run_lua"),
        lua_methods=("BezierSpline",),
    ),
    Trap(
        id="title-left-offset-missing",
        title="GetLeftOffset returns nothing for Fusion titles",
        symptom="tostring(item:GetLeftOffset()) raises an error on a title or template.",
        cause="On 21.2.2 titles have no left offset. Their composition starts at the trimmed "
              "frame instead (COMPN_RenderStart).",
        handling="The Fusion tools count seconds from the title's visible start either way.",
        source="measured",
        measured_on="Resolve 21.2.2 Free (macOS)",
        tools=("keyframe_fusion", "inspect_fusion", "run_lua"),
        lua_methods=("GetLeftOffset",),
    ),
)

_BY_ID = {t.id: t for t in TRAPS}


def get(trap_id: str) -> Trap:
    return _BY_ID[trap_id]


def hint(trap_id: str) -> str:
    return _BY_ID[trap_id].hint()


def hints_for_lua(code: str) -> list[str]:
    """One-line hints for the traps whose API methods ``code`` calls."""
    out = []
    for t in TRAPS:
        if any(re.search(rf"[:.]\s*{m}\s*\(", code) for m in t.lua_methods):
            out.append(t.hint())
    return out


def to_markdown() -> str:
    lines = [
        "# Known traps",
        "",
        "Resolve behaviour that surprises scripts, and what resolve-pilot does about it. "
        "Read this before risky edits and before writing run_lua code. *measured*: "
        "reproduced by resolve-pilot on a real Resolve; *reported*: described by other "
        "Resolve scripting projects, not yet reproduced here.",
    ]
    for t in TRAPS:
        where = f"measured on {t.measured_on}" if t.source == "measured" else "reported, not yet measured here"
        lines += [
            "",
            f"## {t.title}",
            f"`{t.id}` · {where}",
            "",
            f"- **Symptom:** {t.symptom}",
            f"- **Cause:** {t.cause}",
            f"- **resolve-pilot:** {t.handling}",
        ]
        if t.tools:
            lines.append("- **Tools:** " + ", ".join(f"`{n}`" for n in t.tools))
    return "\n".join(lines) + "\n"
