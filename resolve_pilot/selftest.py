"""``resolve-pilot selftest``: run the tools in the DaVinci Resolve on this computer.

The test suite uses a mock, so it cannot say how Resolve itself behaves. This command
can, and anyone can run it: it makes a scratch project and small test clips, calls the
tools as an agent would, checks each result by reading the timeline back and by looking at
exported frames, and writes a report to paste into a GitHub issue.

The user's own work stays out of it. The open project is saved and opened again
afterwards, and before every call that changes something the open project has to be the
scratch one; if it is not (someone opened another project meanwhile), the run stops.
"""
from __future__ import annotations

import argparse
import base64
import inspect
import json
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pydantic import validate_call

from resolve_pilot import __version__, _ffmpeg, control, mcp_server
from resolve_pilot._paths import state_dir
from resolve_pilot.editorial import store, translation
from resolve_pilot.resolve_app import version_at_least
from resolve_pilot.transcribe import store as transcripts

ISSUES = "https://github.com/emircbngl/davinci-resolve-mcp-free/issues/new"
MAX_URL = 7000            # GitHub refuses much longer ones
COLORS = ("red", "green", "blue")
WHITE_BOX = "box"         # black with a white box in the middle: a zoom changes its brightness
NOT_COVERED = ("apply_lut (copies a file into Resolve's LUT folder), screenshot_resolve, send_keystroke, "
               "menu_pick and open_ai_feature (they act on the screen), transcribe_audio (loads a speech model), "
               "manage_renders save_preset (the preset would stay), export_chapters")


class Failed(Exception):
    """A check of this step did not hold."""


class Skipped(Exception):
    """This step cannot run here."""


class Stopped(Exception):
    """Nothing more can be run safely."""


@dataclass
class Step:
    name: str
    fn: Callable[["Run"], None]
    tools: tuple[str, ...]
    needs: tuple[int, int, int] | None = None
    parameter: tuple[str, str] | None = None   # (tool, parameter) that has to exist


@dataclass
class Outcome:
    step: str
    tools: tuple[str, ...]
    status: str            # PASS, FAIL, SKIP
    seconds: float = 0.0
    detail: str = ""


STEPS: list[Step] = []


def step(name: str, *tools: str, needs: tuple[int, int, int] | None = None,
         parameter: tuple[str, str] | None = None):
    def register(fn):
        STEPS.append(Step(name, fn, tools or (name,), needs, parameter))
        return fn
    return register


def why_not(s: Step, version: str | None) -> str | None:
    """Why a step cannot run with this resolve-pilot and this Resolve, or None."""
    for name in s.tools:
        if name not in mcp_server._TOOLS:
            return f"this resolve-pilot has no {name}"
    if s.parameter:
        tool, parameter = s.parameter
        if parameter not in inspect.signature(mcp_server._TOOLS[tool][0]).parameters:
            return f"{tool} has no {parameter} in this resolve-pilot"
    if s.needs and not version_at_least(version, *s.needs):
        return "needs Resolve " + ".".join(map(str, s.needs)).removesuffix(".0")
    return None


def _short(value: Any, limit: int = 500) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str) if not isinstance(value, str) else value
    return text if len(text) <= limit else text[:limit] + "..."


class Run:
    """One run: the scratch project, the test clips and the calls."""

    def __init__(self, folder: Path, project: str, channel: str = "auto") -> None:
        self.folder, self.project, self.channel = folder, project, channel
        self.notes: list[str] = []
        self.media: dict[str, str] = {}
        self.fps = 24.0
        self._timelines = 0

    # Calls ------------------------------------------------------------------------

    def open_project(self) -> str | None:
        """The project Resolve has open right now."""
        out = control.perform(
            "local p = resolve:GetProjectManager():GetCurrentProject()\n"
            "return {ok = true, project = p and p:GetName() or nil}", None, self.channel, timeout=30.0)
        if out.get("channel") == "manual":
            raise Stopped("the connection to Resolve was lost")
        return out.get("project")

    def guard(self) -> None:
        try:
            current = self.open_project()
        except Stopped:
            raise
        except Exception as e:
            raise Stopped(f"Resolve no longer answers: {mcp_server._explain(e)}") from e
        if current != self.project:
            raise Stopped("another project was opened in Resolve while the test ran, so nothing more was changed")

    def ask(self, name: str, /, **args: Any) -> Any:
        """Call a tool with the argument checks an agent's call gets, and return its result as it is."""
        fn, hints = mcp_server._TOOLS[name]
        if not hints.model_dump(by_alias=True).get("readOnlyHint"):
            self.guard()
        if "channel" in inspect.signature(fn).parameters:
            args.setdefault("channel", self.channel)
        out = validate_call(fn)(**args)
        if isinstance(out, dict) and out.get("channel") == "manual":
            raise Stopped("the connection to Resolve was lost")
        return out

    def do(self, name: str, /, **args: Any) -> dict[str, Any]:
        """Call a tool that has to succeed."""
        out = self.ask(name, **args)
        deadline = time.monotonic() + 300
        while out.get("status") == "running" and time.monotonic() < deadline:
            out = self.ask(name, **args)
        if out.get("ok") is False or out.get("status") == "running":
            rest = {k: v for k, v in out.items() if k not in ("ok", "error", "lua_code", "projects", "channel")}
            raise Failed(f"{name}: {out.get('error') or 'ok is false'} {_short(rest)}")
        return out

    # What is there ------------------------------------------------------------------

    def state(self, **args: Any) -> dict[str, Any]:
        out = self.do("get_resolve_state", **args)
        if not out.get("current_timeline"):
            raise Failed("get_resolve_state shows no current timeline")
        return out["current_timeline"]

    def clips(self, place: str = "V1") -> list[dict[str, Any]]:
        kind = {"V": "video", "A": "audio", "S": "subtitle"}[place[0]]
        tl = self.state(include_clips=True, track_type=kind, track_index=int(place[1:]))
        return tl["clips"]

    def look(self, *seconds: float) -> list[tuple[float, float, float]]:
        """The average colour of the timeline's picture at these times."""
        out = self.ask("timeline_frames", positions=[{"seconds": s} for s in seconds], width=320)
        header = json.loads(out.content[0].text)
        pictures = [block for block in out.content if block.type == "image"]
        if len(pictures) != len(seconds):
            raise Failed(f"timeline_frames returned {len(pictures)} of {len(seconds)} pictures: "
                         f"{_short(header.get('dropped') or header.get('error') or header)}")
        found = []
        with tempfile.TemporaryDirectory() as tmp:
            for i, block in enumerate(pictures):
                path = Path(tmp) / f"{i}.jpg"
                path.write_bytes(base64.b64decode(block.data))
                rgb = mcp_server._mean_rgb(str(path))
                if rgb is None:
                    raise Failed("ffmpeg could not read a frame from timeline_frames")
                found.append(tuple(rgb))
        return found

    # Checks ---------------------------------------------------------------------------

    def check(self, holds: Any, message: str) -> None:
        if not holds:
            raise Failed(message)

    def near(self, a: float | None, b: float, frames: float = 1.01) -> bool:
        return a is not None and abs(a - b) <= frames / self.fps

    def layout(self, place: str, *expected: tuple[str, float, float]) -> None:
        """The clips of a track: (name, start, end) in seconds, each within a frame."""
        found = [(c["name"], c["start_seconds"], c["start_seconds"] + c["duration_seconds"])
                 for c in self.clips(place)]
        same = len(found) == len(expected) and all(
            want[0] in got[0] and self.near(got[1], want[1]) and self.near(got[2], want[2])
            for got, want in zip(found, expected))
        shown = [(n, round(a, 3), round(b, 3)) for n, a, b in found]
        self.check(same, f"{place} should be {list(expected)}, Resolve has {shown}")

    def colors(self, *expected: tuple[float, str]) -> None:
        """The picture at each time is mostly this colour."""
        for (at, name), rgb in zip(expected, self.look(*(at for at, _ in expected))):
            i = COLORS.index(name)
            others = max(rgb[:i] + rgb[i + 1:])
            self.check(rgb[i] > 60 and rgb[i] > 2 * others,
                       f"the picture at {at} s should be {name}, its average colour is {_rgb(rgb)}")

    def grey(self, at: float) -> bool:
        """Whether the picture there has no colour left (a graded test clip)."""
        rgb = self.look(at)[0]
        return max(rgb) - min(rgb) < 12

    # Building blocks --------------------------------------------------------------------

    def fresh(self, *names: str) -> str:
        """A new timeline with 3 s of each clip, from 2 s into its 8 s: by default red, green, blue."""
        self._timelines += 1
        title = f"test {self._timelines}"
        out = self.do("append_clips", new_timeline=title, clips=[
            {"source": self.media[n], "in_seconds": 2, "duration_seconds": 3} for n in names or COLORS])
        self.fps = float(out["timeline"]["fps"])
        return title

    def rendered(self, job: str) -> dict[str, Any]:
        """Wait for a render job that was started; its row in the queue."""
        deadline = time.monotonic() + 180
        status: dict[str, Any] = {}
        try:
            while not status.get("done") and time.monotonic() < deadline:
                status = self.ask("render_status", job_id=job, wait_seconds=20)
                if not status.get("done"):
                    time.sleep(1)
        finally:
            if not status.get("done"):
                self.ask("run_lua", code="rp.project():StopRendering()")
        self.check(status.get("succeeded"), f"the render ended as {_short(status)}")
        return status["jobs"][0]

    def versions(self, *aspects: str) -> list[dict[str, Any]]:
        """render_versions, started, as H.264; as ProRes where this Resolve has no H.264."""
        args = dict(aspects=list(aspects), target_dir=str(self.folder), name=f"version-{time.monotonic_ns()}", start=True)
        out = self.ask("render_versions", recipe="web", **args)
        if not out.get("ok") and not any(v.get("job_id") for v in out.get("versions") or []):
            self.notes.append(f"no H.264: {out.get('error')}")
            return self.do("render_versions", recipe="master", **args)["versions"]
        self.check(out.get("ok"), f"render_versions: {out.get('error')} {_short(out.get('versions'))}")
        return out["versions"]


def _rgb(rgb: tuple[float, ...]) -> str:
    return "(" + ", ".join(str(round(v)) for v in rgb) + ")"


def _differ(a: tuple[float, ...], b: tuple[float, ...], by: float = 3.0) -> bool:
    return max(abs(x - y) for x, y in zip(a, b)) >= by


def make_media(folder: Path) -> dict[str, str]:
    """8 s clips with a tone, in ProRes: every edition of Resolve reads it on every system."""
    sources = {"red": "color=c=0xE00000", "green": "color=c=0x00C000", "blue": "color=c=0x0000E0",
               WHITE_BOX: "color=c=black", "pal": "color=c=0xE00000"}
    out = {}
    for name, source in sources.items():
        path = folder / f"rp-{name}.mov"
        box = ",drawbox=x=iw/3:y=ih/3:w=iw/3:h=ih/3:color=white:t=fill" if name == WHITE_BOX else ""
        rate = 25 if name == "pal" else 24
        subprocess.run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"{source}:size=640x360:rate={rate}:duration=8{box}",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=8",
            "-c:v", "prores_ks", "-profile:v", "0", "-pix_fmt", "yuv422p10le",
            "-c:a", "pcm_s16le", "-ac", "2", str(path)], check=True, capture_output=True, timeout=120)
        out[name] = str(path)
    return out


# The steps. Each builds its own timeline, so one that fails does not take others with it and
# --only can run any of them alone.

@step("run_lua")
def _(r: Run) -> None:
    out = r.do("run_lua", code='print("Ayşe") return {sum = 1 + 1, name = "Çağrı"}')
    r.check(out["result"] == {"sum": 2, "name": "Çağrı"}, f"returned {_short(out['result'])}")
    r.check("Ayşe" in out["output"], f"print() gave {_short(out['output'])}")


@step("import_media")
def _(r: Run) -> None:
    paths = [r.media[c] for c in COLORS]
    first = r.do("import_media", paths=paths, bin="Selftest/Clips")
    again = r.do("import_media", paths=paths, bin="Selftest/Clips")
    r.check(len(first["items"]) == 3 and again["reused"] == 3 and again["imported"] == 0,
            f"a second import should reuse all three files: {_short(again)}")


@step("append_clips", "append_clips", "get_resolve_state", "timeline_frames")
def _(r: Run) -> None:
    r.fresh()
    cut = (("red", 0, 3), ("green", 3, 6), ("blue", 6, 9))
    r.layout("V1", *cut)
    r.layout("A1", *cut)
    r.colors((1.5, "red"), (4.5, "green"), (7.5, "blue"))
    r.do("append_clips", clips=[{"source": r.media["blue"], "duration_seconds": 1, "track": 2,
                                 "media": "video", "record_seconds": 1}])
    r.layout("V1", *cut)
    r.layout("V2", ("blue", 1, 2))
    r.colors((0.5, "red"), (1.5, "blue"), (2.5, "red"))


@step("append_clips close_gaps", "append_clips", parameter=("append_clips", "close_gaps"))
def _(r: Run) -> None:
    for length in (0.28, 0.52):
        r.fresh("red")
        r.do("append_clips", close_gaps=True, clips=[
            {"source": r.media["pal"], "duration_seconds": length, "track": 2, "media": "video",
             "record_seconds": i * length} for i in range(3)])
        found = r.clips("V2")
        r.check(len(found) == 3 and all(a["end_frame"] == b["start_frame"] for a, b in zip(found, found[1:])),
                f"pieces of {length} s do not touch: {[(c['start_frame'], c['end_frame']) for c in found]}")


@step("remove_clips")
def _(r: Run) -> None:
    r.fresh()
    r.do("remove_clips", indices=[1], names=[r.clips()[1]["name"]], ripple=True)
    r.layout("V1", ("red", 0, 3), ("blue", 3, 6))


@step("set_clip_color")
def _(r: Run) -> None:
    r.fresh()
    r.do("set_clip_color", color="Orange")
    colors = [c.get("clip_color") for c in r.clips()]
    r.check(colors == ["Orange"] * 3, f"the clips are {colors}")


@step("set_clip_properties")
def _(r: Run) -> None:
    r.fresh(WHITE_BOX, "red")
    before = r.look(1.5, 4.5)
    r.do("set_clip_properties", indices=[0], properties={"ZoomX": 2, "ZoomY": 2})
    r.do("set_clip_properties", indices=[1], properties={"Opacity": 30})
    after = r.look(1.5, 4.5)
    r.check(after[0][0] > 1.5 * before[0][0], f"zoom 2 went from {_rgb(before[0])} to {_rgb(after[0])}")
    r.check(after[1][0] < 0.8 * before[1][0], f"opacity 30 went from {_rgb(before[1])} to {_rgb(after[1])}")


@step("speed and fades", "set_clip_properties", needs=(21, 2, 0))
def _(r: Run) -> None:
    r.fresh()
    r.do("set_clip_properties", indices=[0], speed_percent=200, ripple=True)
    r.layout("V1", ("red", 0, 1.5), ("green", 1.5, 4.5), ("blue", 4.5, 7.5))
    r.do("set_clip_properties", indices=[1], fade_in_seconds=1)
    start, middle = r.look(1.5, 3.5)
    r.check(start[1] < 0.5 * middle[1], f"the fade in starts at {_rgb(start)}, the clip is {_rgb(middle)}")


@step("set_tracks")
def _(r: Run) -> None:
    r.fresh()
    r.do("set_tracks", add=[{"track_type": "video"}],
         changes=[{"track_type": "video", "index": 2, "name": "B-roll"},
                  {"track_type": "audio", "index": 1, "enabled": False}])
    r.check(r.state()["video_tracks"] == 2, "no second video track was added")


@step("markers", "add_markers", "add_quality_markers", "edit_markers")
def _(r: Run) -> None:
    r.fresh()
    r.do("add_markers", markers=[{"seconds": 1, "color": "Green", "name": "Giriş"}, {"seconds": 4, "color": "Red"}])
    r.do("add_quality_markers", path=r.media["red"], spans=[{"start": 2.5, "end": 3.5, "kind": "silence"}],
         source_in_seconds=2)
    r.do("edit_markers", action="update", seconds=[4], name="Şarkı")
    r.do("edit_markers", action="delete", color="Green")
    left = r.do("edit_markers", action="list")["markers"]
    r.check([m["name"] for m in left] == ["Silence", "Şarkı"] and r.near(left[0]["seconds"], 0.5),
            f"the markers left are {_short(left)}")


@step("set_transition", needs=(21, 1, 0))
def _(r: Run) -> None:
    r.fresh()
    r.do("set_transition", index=0, seconds=1)
    red, green, _blue = r.look(3)[0]
    r.check(red > 25 and green > 25, f"mid-dissolve the picture is {_rgb((red, green, _blue))}, not red and green")
    r.do("set_transition", index=0, remove=True)
    left = r.state(include_clips=True)["transition_count"]
    r.check(left == 0, f"{left} transitions are left after removing the only one")


@step("clip_effects", needs=(21, 1, 2))
def _(r: Run) -> None:
    r.fresh()
    r.do("clip_effects", action="add", effect="Gaussian Blur", indices=[1])
    has = [len(c["effects"]) for c in r.do("clip_effects", action="list")["clips"]]
    r.check(has == [0, 1, 0], f"effects per clip: {has}")
    r.do("clip_effects", action="remove", effect="all")
    has = [len(c["effects"]) for c in r.do("clip_effects", action="list")["clips"]]
    r.check(has == [0, 0, 0], f"effects per clip after removing: {has}")


@step("move_clips", needs=(21, 1, 2))
def _(r: Run) -> None:
    r.fresh()
    refused = r.ask("move_clips", indices=[0], start_seconds=4)
    r.check(refused["ok"] is False and refused.get("occupied_by"), "a move onto another clip was not refused")
    r.do("move_clips", indices=[2], start_seconds=8)
    cut = (("red", 0, 3), ("green", 3, 6), ("blue", 8, 11))
    r.layout("V1", *cut)
    r.layout("A1", *cut)
    r.colors((4.5, "green"), (9.5, "blue"))


@step("ripple_shift", needs=(21, 1, 2))
def _(r: Run) -> None:
    r.fresh()
    cut, moved = (("red", 0, 3), ("green", 3, 6), ("blue", 6, 9)), (("red", 0, 3), ("green", 5, 8), ("blue", 8, 11))
    r.do("ripple_shift", from_seconds=3, by_seconds=2)
    r.layout("V1", *moved)
    r.layout("A1", *moved)
    r.colors((1.5, "red"), (6.5, "green"), (9.5, "blue"))
    r.do("ripple_shift", from_seconds=5, by_seconds=-2)
    r.layout("V1", *cut)
    r.layout("A1", *cut)


@step("ripple_shift with a transition", "ripple_shift", "set_transition", needs=(21, 1, 2))
def _(r: Run) -> None:
    # Between two clips that both move. Losing it is allowed, saying nothing about it is not.
    r.fresh()
    r.do("set_transition", index=1, seconds=1)
    out = r.do("ripple_shift", from_seconds=3, by_seconds=2)
    r.layout("V1", ("red", 0, 3), ("green", 5, 8), ("blue", 8, 11))
    left, lost = r.state(include_clips=True)["transition_count"], out.get("transitions_lost", 0)
    r.check(left + lost == 1, f"{left} transitions are left, the tool says {lost} went")
    r.notes.append("the transition between two moved clips " + ("stayed" if left else "was lost, and reported"))


@step("add_title")
def _(r: Run) -> None:
    r.fresh()
    plain = r.look(1.5, 4.5)
    out = r.do("add_title", text="ŞĞİ", start_seconds=1, duration_seconds=2, size=0.3)
    r.layout("V1", ("red", 0, 3), ("green", 3, 6), ("blue", 6, 9))
    r.check(sits(r, out, 1, 3), f"the title sits at {out.get('start_seconds')}-{out.get('end_seconds')} s")
    titled = r.look(1.5, 4.5)
    r.check(_differ(plain[0], titled[0]), "the title is not in the picture")
    r.check(not _differ(plain[1], titled[1]), "the picture changed where there is no title")


def sits(r: Run, out: dict[str, Any], start: float, end: float) -> bool:
    return r.near(out.get("start_seconds"), start) and r.near(out.get("end_seconds"), end)


@step("editable title", "add_title", "set_fusion_inputs", "inspect_fusion", "keyframe_fusion", needs=(21, 2, 1))
def _(r: Run) -> None:
    r.fresh()
    plain = r.look(1.5)[0]
    r.do("add_title", text="I", start_seconds=1, duration_seconds=2, size=0.1, editable=True)
    small = r.look(1.5)[0]
    r.do("set_fusion_inputs", track=2, index=0, inputs=[{"input": "StyledText", "text": "MMM"},
                                                       {"input": "Size", "value": 0.3}])
    big = r.look(1.5)[0]
    r.check(_differ(small, big), f"new words three times the size changed nothing: {_rgb(small)}, {_rgb(big)}")
    nodes = r.do("inspect_fusion", track=2, index=0)["tools"]
    r.check(any(n.get("reg_id") == "TextPlus" for n in nodes), f"no Text+ among {_short(nodes)}")
    r.do("keyframe_fusion", track=2, index=0, input="Size", keys=[{"seconds": 0, "value": 0.001},
                                                                 {"seconds": 1.5, "value": 0.3}])
    first, last = r.look(1, 2.8)
    r.check(not _differ(plain, first) and _differ(plain, last),
            f"the keyed size should grow from nothing: {_rgb(first)}, then {_rgb(last)}")


@step("insert_fusion_template", needs=(21, 2, 1))
def _(r: Run) -> None:
    r.fresh()
    out = r.do("insert_fusion_template", template_name="Text+", kind="title", start_seconds=4, duration_seconds=2)
    r.check(out.get("native") and sits(r, out, 4, 6), f"placed: {_short(out)}")
    r.layout("V1", ("red", 0, 3), ("green", 3, 6), ("blue", 6, 9))


@step("duplicate_title native", "duplicate_title", "add_title", "set_fusion_inputs", needs=(21, 2, 1))
def _(r: Run) -> None:
    # The title does not start at the first frame: the case PR 21 asked to look at first.
    r.fresh()
    plain = r.look(1.5, 4.5, 7.5)
    r.do("add_title", text="MMM", start_seconds=1, duration_seconds=2, size=0.3, editable=True)
    out = r.do("duplicate_title", track=2, index=0, start_seconds=4)
    r.check(sits(r, out, 4, 6), f"the copy sits at {out.get('start_seconds')}-{out.get('end_seconds')} s")
    r.layout("V1", ("red", 0, 3), ("green", 3, 6), ("blue", 6, 9))
    seen = r.look(1.5, 4.5, 7.5)
    r.check([_differ(a, b) for a, b in zip(plain, seen)] == [True, True, False],
            f"title, copy and the rest should be {[True, True, False]} against the bare cut: {list(map(_rgb, seen))}")
    r.do("set_fusion_inputs", track=out["track"], index=out["index"], inputs=[{"input": "Size", "value": 0.05}])
    after = r.look(1.5, 4.5)
    r.check(not _differ(seen[0], after[0]) and _differ(seen[1], after[1]),
            "changing the copy should leave the first title alone")


@step("duplicate_title compound", "duplicate_title", "add_title")
def _(r: Run) -> None:
    r.fresh()
    plain = r.look(4.5)[0]
    first = r.do("add_title", text="MMM", start_seconds=1, duration_seconds=2, size=0.3)
    out = r.do("duplicate_title", track=first["track"], index=0, start_seconds=4)
    r.check(out.get("shared") and sits(r, out, 4, 6), f"placed: {_short(out)}")
    r.check(_differ(plain, r.look(4.5)[0]), "the copy is not in the picture")


@step("animate_clip render", "animate_clip")
def _(r: Run) -> None:
    r.fresh(WHITE_BOX, "red")
    out = r.do("animate_clip", index=0, zoom_from=1, zoom_to=2, easing="linear",
               out_path=str(r.folder / f"move-{time.monotonic_ns()}.mov"))
    r.check(out["placed"].get("ok"), f"the move was not placed: {_short(out['placed'])}")
    first, last = r.look(0.1, 2.8)
    r.check(last[0] > 1.5 * first[0], f"the zoom goes from {_rgb(first)} to {_rgb(last)}")


@step("animate_clip fusion", "animate_clip", needs=(21, 2, 2))
def _(r: Run) -> None:
    r.fresh(WHITE_BOX, "red")
    r.do("animate_clip", index=0, mode="fusion", zoom_from=1, zoom_to=2, easing="linear")
    first, last = r.look(0.1, 2.8)
    r.check(last[0] > 1.5 * first[0], f"the zoom goes from {_rgb(first)} to {_rgb(last)}")
    r.do("animate_clip", index=0, mode="fusion", remove=True)


@step("make_overlay")
def _(r: Run) -> None:
    r.fresh()
    plain = r.look(2, 7.5)
    out = r.do("make_overlay", kind="lower_third", text="Ayşe Yılmaz", subtitle="Rehber", size=0.12,
               duration_seconds=2, place={"start_seconds": 1}, out_path=str(r.folder / f"overlay-{time.monotonic_ns()}.mov"))
    r.check(out["placed"].get("ok"), f"the overlay was not placed: {_short(out['placed'])}")
    seen = r.look(2, 7.5)
    r.check(_differ(plain[0], seen[0]) and not _differ(plain[1], seen[1]),
            f"with the overlay {_rgb(seen[0])}, without {_rgb(plain[0])}")


@step("grade_clips")
def _(r: Run) -> None:
    r.fresh()
    r.do("grade_clips", indices=[0], saturation=0)
    grey, green = r.look(1.5, 4.5)
    r.check(max(grey) - min(grey) < 12, f"without saturation the red clip is {_rgb(grey)}")
    r.check(green[1] > 2 * green[0], f"the clip that was not graded is {_rgb(green)}")


@step("add_subtitles")
def _(r: Run) -> None:
    r.fresh()
    srt = r.folder / "captions.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nMerhaba\n\n2\n00:00:04,000 --> 00:00:05,500\nGüle güle\n\n",
                   encoding="utf-8")
    out = r.do("add_subtitles", srt_path=str(srt))
    r.check(not out["warnings"], "; ".join(out["warnings"]))
    r.layout("S1", ("", 1, 2), ("", 4, 5.5))


@step("timelines", "manage_timelines", "make_format_version", "checkpoint")
def _(r: Run) -> None:
    title = r.fresh()
    r.do("checkpoint", action="save", label="selftest")
    r.do("remove_clips", indices=[1, 2])
    name = r.do("checkpoint", action="list")["checkpoints"][-1]["name"]
    r.do("checkpoint", action="restore", name=name)
    r.layout("V1", ("red", 0, 3), ("green", 3, 6), ("blue", 6, 9))
    r.do("manage_timelines", action="open", name=title)
    r.layout("V1", ("red", 0, 3))
    r.do("manage_timelines", action="duplicate", name=title, new_name=title + " copy")
    r.do("manage_timelines", action="rename", name=title + " copy", new_name=title + " renamed")
    names = [t["name"] for t in r.do("manage_timelines")["timelines"]]
    r.check(title + " renamed" in names and title + " copy" not in names, f"the timelines are {names}")
    tall = r.do("make_format_version", aspect="9:16")["actual"]
    r.check((tall["width"], tall["height"]) == (1080, 1920), f"the 9:16 version is {_short(tall)}")


@step("export and import", "export_timeline", "import_timeline")
def _(r: Run) -> None:
    title = r.fresh()
    out = r.do("export_timeline", format="fcpxml", out_path=str(r.folder / f"{title}.fcpxml"))
    r.do("import_timeline", path=out["path"], timeline_name=title + " back")
    r.layout("V1", ("red", 0, 3), ("green", 3, 6), ("blue", 6, 9))


@step("plan to timeline", "create_plan", "export_fcpxml", "import_timeline")
def _(r: Run) -> None:
    plan = r.do("create_plan", title="Selftest plan", fps=24, clips=[
        {"source_path": r.media[c], "in_seconds": 1 + i, "duration_seconds": 2} for i, c in enumerate(COLORS)])
    file = r.do("export_fcpxml", plan_id=plan["plan_id"], out_path=str(r.folder / f"plan-{time.monotonic_ns()}.fcpxml"))
    r._timelines += 1
    out = r.do("import_timeline", path=file["path"], timeline_name=f"plan {r._timelines}", plan_id=plan["plan_id"])
    r.check(out["plan_check"]["ok"], f"the timeline is not the plan: {_short(out['plan_check'])}")
    r.colors((1, "red"), (3, "green"), (5, "blue"))
    store._path(plan["plan_id"]).unlink(missing_ok=True)


@step("queue_render", "queue_render", "render_status")
def _(r: Run) -> None:
    r.fresh()
    wanted = dict(preset=None, target_dir=str(r.folder), custom_name=f"render-{time.monotonic_ns()}",
                  start_seconds=3, end_seconds=5, start=True)
    out = r.ask("queue_render", format="mp4", codec="H264", **wanted)
    if not out.get("ok") and not out.get("job_id"):    # Resolve Free on Linux has no H.264
        r.notes.append(f"no H.264: {out.get('error')}")
        choice = r.ask("queue_render", format="mov", codec="?", **wanted).get("available_codecs") or []
        codec = next((c for c in choice if c.lower().startswith("dnx")), None)
        if not codec:
            raise Failed(f"queue_render: {out.get('error')}; codecs for mov: {choice}")
        out = r.do("queue_render", format="mov", codec=codec, **wanted)
    r.check(out.get("ok"), f"queue_render: {out.get('error')}")
    output = r.rendered(out["job_id"])["output"]
    info = r.do("probe_media", path=output)
    r.check(abs(info["duration_seconds"] - 2) < 0.2, f"2 s were asked for, the file has {info['duration_seconds']} s")
    seen = mcp_server._mean_rgb(output)
    r.check(seen and seen[1] > 2 * seen[0], f"the first rendered frame should be green, it is {seen and _rgb(tuple(seen))}")


@step("mark_in_out")
def _(r: Run) -> None:
    r.fresh()
    marks = r.do("mark_in_out", action="set", start_seconds=3, end_seconds=6)["marks"]
    r.check(marks and all(r.near(m["in_seconds"], 3) and r.near(m["out_seconds"], 6) for m in marks),
            f"3-6 s were marked, Resolve has {_short(marks)}")
    r.notes.append(f"the in mark at 3 s is frame {marks[0]['in_frame']}")
    left = r.do("mark_in_out", action="clear")["marks"]
    r.check(not left, f"marks left after clearing: {_short(left)}")


@step("clip_takes")
def _(r: Run) -> None:
    r.fresh("red", "green")
    out = r.do("clip_takes", index=0, action="add", source=r.media["blue"], in_seconds=1)
    number = {c: next((t["take"] for t in out["takes"] if c in (t["name"] or "")), None) for c in ("red", "blue")}
    r.check(all(number.values()), f"the takes are {_short(out['takes'])}")
    r.notes.append(f"after adding, take {out.get('selected_take')} of {len(out['takes'])} is selected")
    r.do("clip_takes", index=0, action="select", take=number["blue"])
    r.colors((0.1, "blue"), (2.9, "blue"), (3.1, "green"))
    r.do("clip_takes", index=0, action="select", take=number["red"])
    r.colors((1.5, "red"), (4.5, "green"))
    r.do("clip_takes", index=0, action="finalize")
    r.colors((1.5, "red"), (4.5, "green"))


@step("group_clips")
def _(r: Run) -> None:
    r.fresh()
    r.do("group_clips", action="unlink", clips=["V1:0"])
    r.do("group_clips", action="link", clips=["V1:0", "A1:0"])
    r.do("group_clips", action="compound", clips=["V1:0", "V1:1"], name="Grup")
    r.layout("V1", ("Grup", 0, 6), ("blue", 6, 9))
    r.colors((1.5, "red"), (4.5, "green"), (7.5, "blue"))
    r.notes.append("sound after the compound: " + ", ".join(
        f"{c['name']} {c['start_seconds']:g}+{c['duration_seconds']:g} s" for c in r.clips("A1")))


@step("render_versions", "render_versions", "manage_renders", "render_status")
def _(r: Run) -> None:
    title = r.fresh()
    r.check(r.do("manage_renders")["presets"], "Resolve lists no render presets")
    made = r.versions("9:16", "1:1")
    for v in made:
        info = r.do("probe_media", path=r.rendered(v["job_id"])["output"])
        w, h = map(int, v["aspect"].split(":"))
        r.check(abs(info["width"] / info["height"] - w / h) < 0.01, f"{v['aspect']} came out {info['width']}x{info['height']}")
        r.check(abs(info["duration_seconds"] - 9) < 0.2, f"{v['aspect']} lasts {info['duration_seconds']} s, not 9")
    r.check(r.state()["name"] == title, "the timeline that was open is not the current one any more")
    r.do("manage_renders", action="clear")
    left = {j.get("job_id") for j in r.do("render_status").get("jobs") or []} & {v["job_id"] for v in made}
    r.check(not left, f"{len(left)} finished jobs are still in the queue")


@step("media pool", "media_pool", "edit_media_pool", "import_media")
def _(r: Run) -> None:
    items = r.do("import_media", paths=[r.media["green"], r.media["pal"]], bin="Selftest/Pool")["items"]
    ids = [i["media_pool_id"] for i in items]
    r.do("edit_media_pool", action="set", media_pool_ids=ids[:1], add_flags=["Green"],
         metadata=[{"field": "Comments", "value": "Şarkı"}])
    seen = r.do("media_pool", media_pool_ids=ids[:1], include_metadata=True)["clips"][0]
    r.check("Green" in (seen.get("flags") or []) and "Şarkı" in _short(seen.get("metadata")), f"written, but read as {_short(seen)}")
    r.do("edit_media_pool", action="move", media_pool_ids=ids, bin="Selftest/Moved")
    found = {c["media_pool_id"] for c in r.do("media_pool", bin="Selftest/Moved")["clips"]}
    r.check(found == set(ids), f"{len(found)} of 2 clips are in the new bin")
    unused = {c["media_pool_id"] for c in r.do("media_pool", find="unused", bin="Selftest/Moved")["clips"]}
    r.check(unused == set(ids), f"{len(unused)} of 2 clips that are on no timeline were called unused")
    plan = r.do("edit_media_pool", action="sort", from_bin="Selftest/Moved", by=["date"], bin="Selftest/Sorted")
    r.check(plan["would_move"] == 2, f"sort should want to move both clips: {_short(plan)}")
    r.do("edit_media_pool", action="sort", from_bin="Selftest/Moved", by=["date"], bin="Selftest/Sorted", preview=False)
    left = r.do("media_pool", bin="Selftest/Sorted")["clips"]
    r.check({c["media_pool_id"] for c in left} == set(ids), f"after sorting, {len(left)} of 2 clips are in the sorted bins")


@step("proxies", "make_proxies", "edit_media_pool", "media_pool")
def _(r: Run) -> None:
    clip = r.do("import_media", paths=[r.media["blue"]], bin="Selftest/Proxies")["items"][0]["media_pool_id"]
    made = r.do("make_proxies", paths=[r.media["blue"]], height=240)
    file = (made["made"] + made["already_there"])[0]
    r.do("edit_media_pool", action="link_proxy", media_pool_ids=[clip], proxy_path=str(Path(file).parent), preview=False)
    proxy = r.do("media_pool", media_pool_ids=[clip], include_metadata=True)["clips"][0].get("proxy")
    r.check(proxy, "Resolve shows no proxy on the clip after linking one")
    r.do("edit_media_pool", action="unlink_proxy", media_pool_ids=[clip])


@step("grade_versions", "grade_versions", "grade_clips")
def _(r: Run) -> None:
    r.fresh()
    first = r.do("grade_versions", indices=[0])["clips"][0]["current"]
    r.do("grade_versions", action="add", name="gri", indices=[0])
    r.do("grade_clips", indices=[0], saturation=0)
    r.check(r.grey(1.5), "the grade on the new version is not in the picture")
    r.do("grade_versions", action="load", name=first, indices=[0])
    r.colors((1.5, "red"))
    r.do("grade_versions", action="load", name="gri", indices=[0])
    r.check(r.grey(1.5), "loading the version again did not bring its grade back")
    r.do("grade_versions", action="load", name=first, indices=[0])
    r.do("grade_versions", action="rename", name="gri", new_name="soluk", indices=[0])
    left = r.do("grade_versions", action="delete", name="soluk", indices=[0])["clips"][0]["versions"]
    r.check(left == [first], f"the versions left are {left}")


@step("color_groups")
def _(r: Run) -> None:
    r.fresh()
    name = f"Selftest {time.monotonic_ns()}"
    r.do("color_groups", action="assign", group=name, indices=[0, 2])
    r.do("color_groups", action="unassign", indices=[2])
    groups = {g["group"]: [c["index"] for c in g["clips_here"]] for g in r.do("color_groups")["groups"]}
    r.check(groups.get(name) == [0], f"clip 0 alone should be in the group: {_short(groups)}")
    r.do("color_groups", action="delete", group=name)


@step("color_nodes", "color_nodes", "grade_clips")
def _(r: Run) -> None:
    r.fresh()
    r.do("grade_clips", indices=[0], saturation=0)
    r.check(r.do("color_nodes", indices=[0])["clips"][0]["nodes"], "the graded clip lists no nodes")
    r.do("color_nodes", action="disable", nodes=[1], indices=[0])
    r.colors((1.5, "red"))
    r.do("color_nodes", action="enable", nodes=[1], indices=[0])
    r.check(r.grey(1.5), "switching the node on again did not bring the grade back")


@step("save_grade", "save_grade", "grade_clips")
def _(r: Run) -> None:
    r.fresh()
    r.do("grade_clips", indices=[1], saturation=0)
    for to in ("lut", "drx"):
        path = Path(r.do("save_grade", index=1, to=to, out_path=str(r.folder / f"grade-{time.monotonic_ns()}"))["path"])
        r.check(path.is_file() and path.stat().st_size, f"no {to} file was written")
    r.do("save_grade", index=1, to="still", album="Selftest", label="gri")


@contextmanager
def spoken(r: Run) -> Iterator[str]:
    """A transcript of the red clip as Whisper would store it; it and what is made from it go afterwards."""
    said = (("Why do most people film in the dark?", 0.0), ("Open the window and wait.", 3.7), ("That is all.", 6.2))
    rows = []
    for text, start in said:
        words = [{"start": round(start + i * 0.4, 2), "end": round(start + i * 0.4 + 0.4, 2), "text": w}
                 for i, w in enumerate(text.split())]
        rows.append({"start": start, "end": words[-1]["end"], "text": text, "words": words})
    tid = f"t-{time.monotonic_ns() % 16 ** 12:012x}"
    source = str(Path(r.media["red"]).resolve())
    file = transcripts.transcripts_dir() / f"{tid}.json"
    file.write_text(json.dumps({
        "transcript_id": tid, "source_path": source, "engine": "selftest", "model": "none", "language": "en",
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "segments": rows, "text": " ".join(t for t, _ in said)}),
        encoding="utf-8")
    plans = set(store.plans_dir().glob("*.json"))
    try:
        yield tid
    finally:
        file.unlink(missing_ok=True)
        for plan in set(store.plans_dir().glob("*.json")) - plans:
            if tid in plan.read_text(encoding="utf-8"):
                plan.unlink(missing_ok=True)


@step("Shorts in Resolve", "find_shorts", "export_fcpxml", "import_timeline", "make_format_version",
      "make_word_captions", "render_versions", "render_status", "check_delivery")
def _(r: Run) -> None:
    # The whole way of the resolve-shorts guide, from a transcript to a file that is ready to upload.
    with spoken(r) as tid:
        best = r.do("find_shorts", transcript_id=tid, min_seconds=3, max_seconds=8)["candidates"][0]
        short = r.do("find_shorts", transcript_id=tid, make=[
            {"from_word": best["from_word"], "to_word": best["to_word"], "title": "Selftest Short"}])["shorts"][0]
        file = r.do("export_fcpxml", plan_id=short["plan_id"], out_path=str(r.folder / f"short-{time.monotonic_ns()}.fcpxml"))
        r._timelines += 1
        name = f"short {r._timelines}"
        landed = r.do("import_timeline", path=file["path"], timeline_name=name, plan_id=short["plan_id"])
        r.check(landed["plan_check"]["ok"], f"the timeline is not the plan: {_short(landed['plan_check'])}")
        r.do("make_format_version", aspect="9:16")
        plain = r.look(0.6)[0]
        out = r.do("make_word_captions", plan_id=short["plan_id"], size=0.14, max_words=3, place={"start_seconds": 0},
                   out_path=str(r.folder / f"overlay-words-{time.monotonic_ns()}.mov"))
        r.check(out["placed"].get("ok"), f"the captions were not placed: {_short(out['placed'])}")
        r.check(_differ(plain, r.look(0.6)[0]), "the captions are not in the picture")
        path = r.rendered(r.versions("timeline")[0]["job_id"])["output"]
        checked = r.do("check_delivery", path=path, target="shorts")
        r.check(checked["ready"], f"not ready to upload: {_short(checked['problems'])}")
        r.check(abs(checked["measured"]["duration_seconds"] - short["seconds"]) < 0.2,
                f"the Short should last {short['seconds']} s, the file has {checked['measured']['duration_seconds']}")


# These need no Resolve; they show whether this computer's ffmpeg does what the tools expect of it.

@step("Shorts without Resolve", "make_shorts", "search_transcripts", "suggest_broll", "translate_captions")
def _(r: Run) -> None:
    with spoken(r) as tid:
        r.check(r.do("search_transcripts", queries=["windows", "window"], folder=str(r.folder))["hit_count"] >= 1,
                "the word 'window' was not found")
        r.do("suggest_broll", transcript_id=tid)
        draft = r.do("translate_captions", transcript_id=tid, language="tr")
        srt = r.folder / f"tr-{time.monotonic_ns()}.srt"
        try:
            r.do("translate_captions", draft_id=draft["draft_id"], out_path=str(srt),
                 lines=[{"index": i, "text": f"Satır {i}"} for i in range(draft["caption_count"])])
        finally:
            translation._path(draft["draft_id"]).unlink(missing_ok=True)
        r.check(srt.read_text(encoding="utf-8").count("Satır") == draft["caption_count"], "translated lines are missing")
        made = r.do("make_shorts", transcript_id=tid, make=[{"from_word": "0", "to_word": "1"}],
                    out_dir=str(r.folder / "Shorts"))["shorts"][0]
        r.check(made["ready"] and made["captions"], f"the Short came out as {_short(made)}")


@step("sound tools", "sync_audio", "clean_audio")
def _(r: Run) -> None:
    # Bursts of noise nobody could line up by accident; the camera started 2 s after the recorder.
    talk, camera = r.folder / "recorder.wav", r.folder / "camera.mov"
    _ffmpeg.run(["-f", "lavfi", "-i", "anoisesrc=r=48000:d=14:seed=7:a=0.4", "-af",
                 "bandpass=f=900:width_type=h:w=1200,volume='0.05+0.95*gt(sin(t*t*1.7),0.2)':eval=frame", "-y", talk],
                "make a test sound")
    _ffmpeg.run(["-f", "lavfi", "-i", "color=c=gray:s=320x180:r=24:d=10", "-ss", "2", "-i", talk, "-filter_complex",
                 "[1:a]volume=0.3[a];anoisesrc=r=48000:d=10:seed=3:a=0.01[n];[a][n]amix=duration=first[s]",
                 "-map", "0:v", "-map", "[s]", "-t", "10", "-c:v", "prores_ks", "-c:a", "pcm_s16le", "-y", camera],
                "make a test video")
    out = r.do("sync_audio", video_path=str(camera), audio_path=str(talk), out_path=str(r.folder / "synced.mov"), overwrite=True)
    r.check(abs(out["offset_seconds"] - 2) < 0.01, f"the recorder started 2 s earlier, found: {out['offset_seconds']} s")
    clean = r.do("clean_audio", path=str(camera), out_path=str(r.folder / "clean.wav"), overwrite=True)
    r.check(clean["noise_floor_after_db"] < clean["noise_floor_before_db"] - 3, f"the noise stayed: {_short(clean)}")


@step("picture tools", "stabilize_clip", "fill_frame", "match_color", "convert_subtitles")
def _(r: Run) -> None:
    steady = r.do("stabilize_clip", path=r.media[WHITE_BOX], end_seconds=2, out_path=str(r.folder / "steady.mov"), overwrite=True)
    r.notes.append(f"steadied with {steady['method']}")
    tall = r.do("fill_frame", path=r.media["red"], end_seconds=2, out_path=str(r.folder / "tall.mp4"), overwrite=True)
    info = r.do("probe_media", path=tall["path"])
    r.check((info["width"], info["height"]) == (1080, 1920), f"fill_frame made {info['width']}x{info['height']}")
    match = json.loads(r.ask("match_color", path=r.media["red"], reference_path=r.media["pal"]).content[0].text)
    r.check(match["ok"] and match["difference_after"] <= match["difference_before"] + 0.01, f"match_color: {_short(match)}")
    srt = r.folder / "convert.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nGüle güle\n\n", encoding="utf-8")
    vtt = r.do("convert_subtitles", path=str(srt), to="vtt", shift_seconds=1, out_path=str(r.folder / "convert.vtt"), overwrite=True)
    text = Path(vtt["path"]).read_text(encoding="utf-8")
    r.check("00:02.000" in text and "Güle güle" in text, f"the converted file holds {_short(text)}")


@step("open_page")
def _(r: Run) -> None:
    for page in ("color", "edit"):
        r.do("open_page", page=page)
        now = r.do("get_resolve_state")["page"]
        r.check(now == page, f"Resolve is on {now}, not on {page}")


@step("project backup", "checkpoint")
def _(r: Run) -> None:
    out = r.do("checkpoint", action="export_project")
    Path(out["path"]).unlink(missing_ok=True)


@step("reset_console")
def _(r: Run) -> None:
    if control.choose_channel(r.channel, studio_supported=False) != "console":
        raise Skipped("Resolve is not reached through its Console here")
    r.do("reset_console")
    r.guard()


# Running them ---------------------------------------------------------------------------

@dataclass
class Report:
    resolve: dict[str, Any]
    channel: str
    outcomes: list[Outcome] = field(default_factory=list)
    remarks: list[str] = field(default_factory=list)
    private: list[tuple[str, str]] = field(default_factory=list)   # what must not be in it -> what stands there

    def count(self, status: str) -> int:
        return sum(o.status == status for o in self.outcomes)

    def clean(self, text: str) -> str:
        """Without the user's folders, user name and project name."""
        for secret, instead in self.private:
            for form in {secret, secret.replace("\\", "\\\\"), secret.replace("\\", "/")}:
                text = re.sub(rf"(?<!\w){re.escape(form)}(?!\w)", lambda _m: instead, text)
        return text

    def summary(self) -> str:
        return f"{self.count('PASS')} passed, {self.count('FAIL')} failed, {self.count('SKIP')} skipped"

    def title(self) -> str:
        return (f"Selftest: {self.count('FAIL')} failed on Resolve {self.resolve.get('version')} "
                f"({platform.system()}, {self.channel})")

    def markdown(self) -> str:
        """Short enough to fit into a link: names for what passed, reasons for the rest."""
        def rows(status: str) -> list[str]:
            return [f"- {status} **{o.step}**: {' '.join(o.detail.split())}"
                    for o in self.outcomes if o.status == status]
        passed = [o for o in self.outcomes if o.status == "PASS"]
        lines = [
            f"**{self.summary()}** in {sum(o.seconds for o in self.outcomes):.0f} s", "",
            f"- resolve-pilot {__version__}, Python {platform.python_version()}",
            f"- {self.resolve.get('product')} {self.resolve.get('version')}, channel: {self.channel}",
            f"- {platform.system()} {platform.release()} ({platform.machine()})", "",
            *rows("FAIL"), *rows("SKIP"),
            "- PASS " + (", ".join(o.step for o in passed) or "nothing"),
            *(f"- Note on {o.step}: {o.detail}" for o in passed if o.detail), "",
            *self.remarks, f"Not covered: {NOT_COVERED}."]
        return self.clean("\n".join(lines)) + "\n"

    def issue_url(self) -> str:
        """A new issue with the report in it, or with only its title where that gets too long."""
        def url(body: str) -> str:
            return ISSUES + "?" + urllib.parse.urlencode({"title": self.title(), "body": body},
                                                         quote_via=urllib.parse.quote)
        full = url(self.markdown())
        return full if len(full) <= MAX_URL else url("Paste the report here.")


def run_steps(r: Run, report: Report, steps: list[Step], say: Callable[[str], None]) -> None:
    stopped = None
    for s in steps:
        started, r.notes = time.monotonic(), []
        status, detail = "SKIP", stopped or why_not(s, report.resolve.get("version")) or ""
        if not detail:
            try:
                s.fn(r)
                status = "PASS"
            except Skipped as e:
                detail = str(e)
            except Stopped as e:
                status, detail = "FAIL", str(e)
                stopped = "not run: the test had to stop"
            except Failed as e:
                status, detail = "FAIL", str(e)
            except Exception as e:
                status, detail = "FAIL", f"{type(e).__name__}: {mcp_server._explain(e)}"
        detail = "; ".join(x for x in [detail, *r.notes] if x)
        report.outcomes.append(Outcome(s.name, s.tools, status, time.monotonic() - started, detail))
        say(f"{status}  {s.name}" + (f": {detail}" if detail else ""))


def connect(channel: str, wait_seconds: float, say: Callable[[str], None]) -> bool:
    """A channel that runs Lua in Resolve, started as far as this machine allows."""
    def live() -> bool:
        try:
            return control.choose_channel(channel, studio_supported=False) != "manual"
        except (control.ChannelUnavailable, control.BridgeError):
            return False
    if live():
        return True
    say("Connecting to DaVinci Resolve...")
    out = mcp_server.setup_bridge(action="start", wait_seconds=60)
    if live():
        return True
    for line in out.get("left_for_user") or [out.get("error") or "Resolve could not be reached."]:
        say(line)
    if out.get("bridge_can_start") is False:
        return False
    say(f"Waiting up to {wait_seconds:.0f} s for that...")
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if live():
            return True
        time.sleep(1)
    say("Still no connection. Run the command again once the step above is done.")
    return False


def finish(r: Run, previous: str | None, can_reopen: bool, keep: bool) -> list[str]:
    """Back to the user's project, and the scratch one deleted unless it is worth a look."""
    kept = f"The scratch project '{r.project}' was kept."
    try:
        if r.open_project() != r.project:
            return [kept + " Another project is open, so nothing was switched."]
        if not can_reopen:
            return [kept + " It is still open: the project before it had never been saved and was empty."]
        back = mcp_server.manage_projects("open", previous, channel=r.channel)
        if not back.get("ok"):
            return [kept + f" The project from before could not be opened again: {back.get('error')}"]
        if keep:
            return [kept + " Your project is open again."]
        # The name is this run's own, and Resolve does not delete a project that is open.
        gone = control.perform(
            "return {ok = resolve:GetProjectManager():DeleteProject("
            f"{mcp_server.lua_lib.lua_string(r.project)}) == true}}", None, r.channel, timeout=30.0)
        return [] if gone.get("ok") else [kept + " Resolve did not delete it; you can."]
    except Exception as e:
        return [kept + f" Cleaning up failed: {mcp_server._explain(e)}"]


def _arguments(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="resolve-pilot selftest",
        description="Run the tools in the DaVinci Resolve on this computer, in a scratch project, and "
                    "write a report.")
    p.add_argument("--yes", "-y", action="store_true", help="do not ask before starting")
    p.add_argument("--only", metavar="STEP,...", help="only these steps, by step or tool name (see --list)")
    p.add_argument("--list", action="store_true", help="show the steps and exit")
    p.add_argument("--keep", action="store_true", help="keep the scratch project (it is also kept when a step fails)")
    p.add_argument("--channel", choices=("auto", "bridge", "console"), default="auto")
    p.add_argument("--wait", type=float, default=180, metavar="SECONDS",
                   help="how long to wait for you to start the bridge, where that is needed (default 180)")
    return p.parse_args(argv)


def pick(only: str | None) -> list[Step]:
    if not only:
        return list(STEPS)
    wanted = [w.strip() for w in only.split(",") if w.strip()]
    unknown = [w for w in wanted if not any(w == s.name or w in s.tools for s in STEPS)]
    if unknown or not wanted:
        raise ValueError(f"no step or tool named {', '.join(map(repr, unknown)) or repr(only)}; see --list")
    return [s for s in STEPS if s.name in wanted or set(s.tools) & set(wanted)]


def main(argv: list[str]) -> int:
    """0: everything passed. 1: something failed. 2: the test could not run."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")      # a Windows console may lack a letter

    def say(text: str) -> None:
        print(text, flush=True)

    args = _arguments(argv)
    if args.list:
        for s in STEPS:
            say(f"{s.name}  ({', '.join(s.tools)})")
        return 0
    try:
        steps = pick(args.only)
    except ValueError as e:
        say(str(e))
        return 2
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        say("The test needs ffmpeg and ffprobe (macOS: brew install ffmpeg, Windows: winget install ffmpeg).")
        return 2
    if not args.yes:
        say("This tests resolve-pilot in DaVinci Resolve, for a few minutes. It saves the project you have\n"
            "open, works in a scratch project of its own, and opens yours again. Leave Resolve alone meanwhile.")
        try:
            if input("Start? [y/N] ").strip().lower() not in ("y", "yes"):
                return 2
        except EOFError:
            say("Nobody is here to answer; pass --yes to start without asking.")
            return 2
    if not connect(args.channel, args.wait, say):
        return 2

    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = state_dir("selftest")
    work = folder / stamp
    work.mkdir()
    r = Run(work, f"resolve-pilot selftest {stamp}", args.channel)
    created, failed = False, True
    try:
        before = mcp_server.get_resolve_state(channel=args.channel)
        projects = mcp_server.manage_projects(channel=args.channel)
        previous = projects.get("current")
        can_reopen = previous in (projects.get("projects") or [])
        if before.get("timelines") and not can_reopen:
            say("The open project is not in Resolve's current project folder, so it could not be opened again\n"
                "afterwards. Save it, or go to its folder in the Project Manager, and run this again.")
            return 2
        report = Report(before, control.choose_channel(args.channel, studio_supported=False))
        report.private = [(str(work), "<test folder>"), (str(Path.home()), "~"), (Path.home().name, "<user>")]
        if previous:
            report.private.append((previous, "<your project>"))
        r.media = make_media(work)
        made = mcp_server.manage_projects("create", r.project, channel=args.channel)
        if not made.get("ok"):
            say(f"The scratch project could not be created: {made.get('error')}")
            return 2
        created = True
        say(f"{before.get('product')} {before.get('version')}, channel {report.channel}")
        try:
            run_steps(r, report, steps, say)
            failed = report.count("FAIL") > 0
        finally:
            remarks = finish(r, previous, can_reopen, args.keep or failed)
            for remark in remarks:
                say(remark)
            report.remarks += remarks
    except KeyboardInterrupt:
        say("Stopped.")
        return 2
    except Exception as e:
        say(f"The test could not run: {mcp_server._explain(e)}")
        return 2
    finally:
        # A project that was kept still plays these files.
        if not created or not (failed or args.keep):
            shutil.rmtree(work, ignore_errors=True)

    path = folder / f"report-{stamp}.md"
    path.write_text(report.markdown(), encoding="utf-8")
    say(f"\n{report.summary()}\nReport: {path}\nIt holds no file or project names of yours. To send it, open:\n"
        f"{report.issue_url()}")
    return 1 if failed else 0
