# DaVinci Resolve MCP — Works in DaVinci Resolve Free

<!-- mcp-name: io.github.emircbngl/davinci-resolve-mcp-free -->

[![PyPI](https://img.shields.io/pypi/v/davinci-resolve-mcp-free)](https://pypi.org/project/davinci-resolve-mcp-free/)
[![CI](https://github.com/emircbngl/davinci-resolve-mcp-free/actions/workflows/ci.yml/badge.svg)](https://github.com/emircbngl/davinci-resolve-mcp-free/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/emircbngl/davinci-resolve-mcp-free/blob/main/LICENSE)

![Illustration: a request to an AI agent becomes a timeline with clips, titles and sound](https://raw.githubusercontent.com/emircbngl/davinci-resolve-mcp-free/main/docs/images/hero.png)

**An MCP server that lets your AI agent edit video in [DaVinci Resolve](https://www.blackmagicdesign.com/products/davinciresolve), including the free edition.** Ask for a cut in plain words. The agent watches and transcribes the footage, plans the edit, builds the timeline and checks what landed. It works with Claude, Codex, Gemini CLI, Antigravity, Cursor, VS Code, Windsurf, Grok CLI and any other stdio MCP client. You need no Studio license and no extra API key; transcription and media analysis run on your machine.

[Quick start](#quick-start) · [What you can ask](#what-you-can-ask) · [Which Resolve works](#which-resolve-works) · [Tools](#tools) · [Verified in real Resolve](#status)

## Quick start

**1. Install** [uv](https://docs.astral.sh/uv/getting-started/installation/) and ffmpeg, then the server. uv gets the Python it needs by itself.

```bash
# macOS, Apple Silicon
brew install uv ffmpeg
uv tool install -p 3.12 "davinci-resolve-mcp-free[ui,transcribe]"
```

```bash
# macOS, Intel
brew install uv ffmpeg
uv tool install -p 3.12 "davinci-resolve-mcp-free[ui,transcribe-cpu]"
```

```powershell
# Windows (open a new terminal after the first two lines)
winget install astral-sh.uv
winget install ffmpeg
uv tool install -p 3.12 "davinci-resolve-mcp-free[transcribe-cpu]"
```

On Linux, install uv and ffmpeg your usual way, then run the last Windows line.

**2. Connect your agent.** One line for the command-line clients:

```bash
claude mcp add resolve-pilot -s user -- ~/.local/bin/resolve-pilot   # Claude Code
codex mcp add resolve-pilot -- ~/.local/bin/resolve-pilot            # Codex CLI
```

In Windows PowerShell, write `$HOME\.local\bin\resolve-pilot.exe` for the path.

Cursor and VS Code have a button. It needs only uv and ffmpeg, and the first start downloads the server, so give it a minute:

[![Install in Cursor](https://img.shields.io/badge/Cursor-Install_server-000000)](https://cursor.com/en/install-mcp?name=resolve-pilot&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyItcCIsIjMuMTIiLCItLWZyb20iLCJkYXZpbmNpLXJlc29sdmUtbWNwLWZyZWVbdWksdHJhbnNjcmliZS1jcHVdIiwicmVzb2x2ZS1waWxvdCJdfQ%3D%3D)
[![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_server-0098FF)](https://insiders.vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522resolve-pilot%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522-p%2522%252C%25223.12%2522%252C%2522--from%2522%252C%2522davinci-resolve-mcp-free%255Bui%252Ctranscribe-cpu%255D%2522%252C%2522resolve-pilot%2522%255D%257D)

Claude Desktop, Gemini CLI and the others: [copy a config](#connecting-your-agent).

**3. Open Resolve and ask:** *"Check the resolve-pilot status and help me connect to Resolve."* The agent tells you the one thing left to do on your version.

## What you can ask

- *"Probe this video and tell me its codec, fps, and how many scene cuts it has."*
- *"Transcribe `~/Footage/interview.mp4` and give me a 4-minute cut of her best answers — put it straight into Resolve."*
- *"Add Turkish subtitles to this talk."*
- *"Cut these clips to the beat of `song.mp3`, with the song underneath, and drop a marker on every beat."*
- *"Color-code V2 orange and apply `Kodak2383.cube` to V1."*
- *"What's on my current timeline? Give every source file its own clip color."*
- *"Make five Shorts out of this one-hour podcast, vertical, with captions."*
- *"Where in this folder of interviews does anyone talk about the price?"*
- *"Give this video English subtitles, and tell me where B-roll would help."*
- *"Make a vertical 9:16 rough cut from this 30-min talk."*
- *"Show me what's in this B-roll folder before we pick shots."* (the agent looks at a frame per scene)
- *"I recorded the sound on my phone. Put it on the camera video and take the fan noise out."*
- *"Make a vertical version of 2:10 to 2:50 for Shorts and check that it is ready to upload."*
- *"Find the dead air and black frames in this recording and mark them on the timeline."*
- *"Sort the media pool by day and camera, and put what no timeline uses into its own bin."*
- *"Drop the drone shot from 0:12 to 0:17 on V2 at the 30-second mark."* (straight into the open timeline)

It can also draw animated graphics and lay them over the edit. These four came out of `make_overlay`; the landscapes behind them are drawings:

![Four animated overlays: a lower third with a name, a counter, a title popping in and a progress bar](https://raw.githubusercontent.com/emircbngl/davinci-resolve-mcp-free/main/docs/images/overlays.gif)

## Which Resolve works

| Your Resolve | macOS | Windows / Linux |
|---|---|---|
| **Free, up to 21.1.1** | Live control through the Lua bridge | Live control through the Lua bridge |
| **Free, 21.1.2 and later** | Live control through Resolve's Console window | No live control: import the FCPXML the agent writes, or paste its Lua |
| **Studio** | Live control through the Python API or the bridge | Live control through the Python API or the bridge |

The maintainers ran it on Resolve Free on macOS (20.3, 21.2.0 and 21.2.2). Windows, Linux and Studio have not been run by us in a real Resolve yet, so [a report](https://github.com/emircbngl/davinci-resolve-mcp-free/issues) from one of them helps a lot. [Status](#status) lists every tool and what was tried.

> ℹ️ **What "free" means here:** DaVinci Resolve ships in two editions — **Free** (no cost) and **Studio** (~$295 one-time license). Studio exposes a Python scripting API for automation; Free does not — and since **Resolve 21.1, Python scripting (and Resolve's own MCP server) are Studio-only**, so MCP servers that drive Free through Python stop working there. This project gets agent-driven editing working in **Resolve Free too**, through a Lua bridge that runs inside Resolve (verified on 20.3 Free; reported working from the Console on 21.1.1 Free). **On 21.1.2+ Free the bridge cannot start**: its Console Lua has no file access any more (measured on 21.2.0 Free). There, on macOS, the server uses Resolve's own Console window instead: it types each tool's Lua at the prompt and reads the printed answer (the `console` channel, measured on 21.2.0 Free; needs Accessibility permission; Resolve stays in the background while tools run, and comes to the front only when its Console cannot be reached otherwise). Plus FCPXML and UI automation:

| Channel | What it does | Free | Studio |
|---|---|:---:|:---:|
| **Live Lua bridge** | Your agent reads and changes the open project directly: import media, build and change timelines clip by clip, import timelines, add markers, color clips, apply LUTs, queue renders, run any Lua | ✅ | ✅ |
| **FCPXML export** | Build a rough cut outside Resolve, import via `File > Import > Timeline` (or automatically through the bridge) | ✅ | ✅ |
| **Lua snippets** | Ready-to-paste Console snippets when nothing live is connected | ✅ | ✅ |
| **UI automation** (macOS) | Page switching, menu items, Magic Mask & other AI tools via the Accessibility API; screenshots of the Resolve window | ✅ | ✅ |
| **Python scripting API** | Direct DaVinciResolveScript control | ❌ | ✅ |

Every Resolve action picks the best channel by itself — Studio API, then the live bridge, then paste-able Lua — and tells the agent which one it used.

## Other ways to install

With pip, into a virtual environment of its own:

```bash
python3 -m venv ~/resolve-pilot     # Windows: py -m venv %USERPROFILE%\resolve-pilot, then its Scripts\pip
~/resolve-pilot/bin/pip install "davinci-resolve-mcp-free[transcribe,ui]"   # Apple Silicon
# ~/resolve-pilot/bin/pip install "davinci-resolve-mcp-free[transcribe-cpu]"   # Windows / Linux / Intel Mac (faster-whisper)
```

Or from source, to change the code:

```bash
git clone https://github.com/emircbngl/davinci-resolve-mcp-free.git
cd davinci-resolve-mcp-free
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[transcribe,ui]"  # Apple Silicon
# pip install -e ".[transcribe-cpu]"   # Windows / Linux / Intel Mac (faster-whisper)
```

To update an install made with uv: `uv tool upgrade davinci-resolve-mcp-free`.

What the machine needs:
- Python 3.11 to 3.13 (uv gets its own). On 3.14 the install stops: a dependency, opentimelineio, has no ready-made build for it.
- `ffmpeg` + `ffprobe`, on the PATH your MCP client sees (`brew install ffmpeg` · `winget install ffmpeg` · `apt install ffmpeg`)
- DaVinci Resolve (Free or Studio). The download from blackmagicdesign.com is what most of this was measured on. The Mac App Store build (20.3.2 Free measured) runs the bridge too, but sandboxed: its Workspace > Scripts lists only scripts inside its own container, so start the bridge from Workspace > Console with the `dofile(...)` line `setup_bridge` gives (`console_command`).
- macOS 12+ for the UI-automation tools; everything else also runs on Windows and Linux.

## Connecting your agent

Point your MCP client at the absolute path of `resolve-pilot`. Config files do not expand `~`, so write your home folder out.

| Installed with | Path |
|---|---|
| uv | `/Users/you/.local/bin/resolve-pilot` (Linux: `/home/you/.local/bin/resolve-pilot`, Windows: `C:\Users\you\.local\bin\resolve-pilot.exe`) |
| pip | `resolve-pilot/bin/resolve-pilot` in your home folder (Windows: `resolve-pilot\Scripts\resolve-pilot.exe`) |
| a checkout | `.venv/bin/resolve-pilot` inside it (Windows: `.venv\Scripts\resolve-pilot.exe`) |

`uv tool dir --bin` prints uv's folder if yours is elsewhere. The same configs are files in [`examples/`](https://github.com/emircbngl/davinci-resolve-mcp-free/tree/main/examples).

<details>
<summary><b>Claude Desktop</b></summary>

Merge into `~/Library/Application Support/Claude/claude_desktop_config.json` (Windows: `%APPDATA%\Claude\claude_desktop_config.json`, Linux: `~/.config/Claude/claude_desktop_config.json`; see [`examples/claude_desktop_config.json`](https://github.com/emircbngl/davinci-resolve-mcp-free/blob/main/examples/claude_desktop_config.json)):

```json
{
  "mcpServers": {
    "resolve-pilot": {
      "command": "/Users/you/.local/bin/resolve-pilot",
      "env": {}
    }
  }
}
```

`env` is optional. To list 15 tools instead of all of them, set `RESOLVE_PILOT_TOOLSET` to `core` (omit it, or set `full`, for every tool). Claude Desktop's JSON has no comments, so add the key only if you want it.

</details>

<details>
<summary><b>Claude Code</b></summary>

Register via the CLI (or put [`examples/claude_code_mcp.json`](https://github.com/emircbngl/davinci-resolve-mcp-free/blob/main/examples/claude_code_mcp.json) at `.mcp.json` in a project):

```bash
claude mcp add resolve-pilot -s user -- ~/.local/bin/resolve-pilot
```

`.mcp.json` accepts `env`. Optional: `"RESOLVE_PILOT_TOOLSET": "core"` (15 tools). Omit it for `full` (every tool). The JSON file has no comments, so add the key only if you want it.

</details>

<details>
<summary><b>Codex CLI</b></summary>

Register via `codex mcp add`:

```bash
codex mcp add resolve-pilot -- ~/.local/bin/resolve-pilot
```

or add to `~/.codex/config.toml` (or project `.codex/config.toml`; see [`examples/codex_config.toml`](https://github.com/emircbngl/davinci-resolve-mcp-free/blob/main/examples/codex_config.toml)):

```toml
[mcp_servers.resolve-pilot]
command = "/Users/you/.local/bin/resolve-pilot"
startup_timeout_sec = 30
tool_timeout_sec = 300

[mcp_servers.resolve-pilot.env]
# Optional. Uncomment for the 15-tool talking-footage list; omit for full (every tool).
# RESOLVE_PILOT_TOOLSET = "core"
```

</details>

<details>
<summary><b>Gemini CLI</b></summary>

Merge into `~/.gemini/settings.json` (or project `.gemini/settings.json`; see [`examples/gemini_settings.json`](https://github.com/emircbngl/davinci-resolve-mcp-free/blob/main/examples/gemini_settings.json)):

```json
{
  "mcpServers": {
    "resolve-pilot": {
      "command": "/Users/you/.local/bin/resolve-pilot",
      "timeout": 300000,
      "env": {}
    }
  }
}
```

`env` is optional. Gemini's settings file is strict JSON: add `"RESOLVE_PILOT_TOOLSET": "core"` only if you want the 15-tool list. Omit it for `full` (every tool).

</details>

<details>
<summary><b>Antigravity</b></summary>

Register via `agy mcp add`:

```bash
agy mcp add resolve-pilot ~/.local/bin/resolve-pilot
```

or merge into `~/.gemini/config/mcp_config.json` (global) or `<workspace>/.agents/mcp_config.json` (workspace; see [`examples/antigravity_mcp_config.json`](https://github.com/emircbngl/davinci-resolve-mcp-free/blob/main/examples/antigravity_mcp_config.json)):

```json
{
  "mcpServers": {
    "resolve-pilot": {
      "command": "/Users/you/.local/bin/resolve-pilot",
      "timeoutSeconds": 300,
      "env": {}
    }
  }
}
```

`env` is optional. Add `"RESOLVE_PILOT_TOOLSET": "core"` for the 15-tool list; omit it for `full` (every tool). The config is strict JSON, so there is no comment to uncomment.

</details>

<details>
<summary><b>Cursor</b></summary>

Merge into `~/.cursor/mcp.json` (global) or `<workspace>/.cursor/mcp.json` (project; see [`examples/cursor_mcp.json`](https://github.com/emircbngl/davinci-resolve-mcp-free/blob/main/examples/cursor_mcp.json)):

```json
{
  "mcpServers": {
    "resolve-pilot": {
      "command": "/Users/you/.local/bin/resolve-pilot",
      "env": {}
    }
  }
}
```

`env` is optional. Add `"RESOLVE_PILOT_TOOLSET": "core"` for the 15-tool list; omit it for `full` (every tool).

</details>

<details>
<summary><b>VS Code (GitHub Copilot agent mode)</b></summary>

Add `.vscode/mcp.json` to your workspace (see [`examples/vscode_mcp.json`](https://github.com/emircbngl/davinci-resolve-mcp-free/blob/main/examples/vscode_mcp.json), or register globally with `code --add-mcp`):

```jsonc
{
  "servers": {
    "resolve-pilot": {
      "type": "stdio",
      "command": "/Users/you/.local/bin/resolve-pilot",
      "env": {
        // Optional. Uncomment for the 15-tool talking-footage list; omit for full (every tool).
        // "RESOLVE_PILOT_TOOLSET": "core"
      }
    }
  }
}
```

</details>

<details>
<summary><b>Windsurf</b></summary>

Merge into `~/.codeium/windsurf/mcp_config.json` (Windows: `%USERPROFILE%\.codeium\windsurf\mcp_config.json`; see [`examples/windsurf_mcp_config.json`](https://github.com/emircbngl/davinci-resolve-mcp-free/blob/main/examples/windsurf_mcp_config.json)):

```json
{
  "mcpServers": {
    "resolve-pilot": {
      "command": "/Users/you/.local/bin/resolve-pilot",
      "env": {}
    }
  }
}
```

`env` is optional. Add `"RESOLVE_PILOT_TOOLSET": "core"` for the 15-tool list; omit it for `full` (every tool).

</details>

<details>
<summary><b>Grok CLI</b></summary>

Register via `grok mcp add` (check connectivity with `grok mcp doctor resolve-pilot`):

```bash
grok mcp add resolve-pilot -- ~/.local/bin/resolve-pilot
```

or add to `~/.grok/config.toml` (global) or `./.grok/config.toml` (project; see [`examples/grok_config.toml`](https://github.com/emircbngl/davinci-resolve-mcp-free/blob/main/examples/grok_config.toml)):

```toml
[mcp_servers.resolve-pilot]
command = "/Users/you/.local/bin/resolve-pilot"
args = []
enabled = true

[mcp_servers.resolve-pilot.env]
# Optional. Uncomment for the 15-tool talking-footage list; omit for full (every tool).
# RESOLVE_PILOT_TOOLSET = "core"
```

</details>

Restart or reload your client after editing its config file; `resolve-pilot` should appear in the MCP tool list.

### Following a render job

Keep the `job_id` returned by `queue_render`. When `start=true`, `started` reports whether Resolve accepted the request. A refused start returns `ok=false` and the queued ID so you can inspect it without submitting a duplicate.

Use `render_status(job_id=..., wait_seconds=20)` to follow one job. Check `succeeded` for success. Failure and cancellation are terminal too. A missing ID returns `status="missing"`. Without a job ID the tool still lists every job and `done` means the queue is idle, including an empty queue.

### Tool timeouts

Local Whisper transcription, preview rendering, scene/quality analysis on long recordings, and large timeline or media imports can run for several minutes, whereas many MCP clients default to a **60-second** per-tool timeout:

- **Codex CLI** (`~/.codex/config.toml`): set `tool_timeout_sec = 300` (default `60`) and `startup_timeout_sec = 30` under `[mcp_servers.resolve-pilot]`.
- **Claude Code**: set `MCP_TOOL_TIMEOUT=300000` (milliseconds; default `60000`) and optionally `MCP_TIMEOUT=30000` in your shell or under `"env"` in `~/.claude/settings.json`.
- **Gemini CLI** (`~/.gemini/settings.json`): set `"timeout": 300000` (milliseconds) inside `"mcpServers.resolve-pilot"`.
- **Antigravity** (`mcp_config.json`): set `"timeoutSeconds": 300` (default `180` s per tool call, `300` s to connect; `-1` disables timeouts).
- **Clients without a per-server timeout key** (such as VS Code `.vscode/mcp.json`, Cursor, Windsurf, Claude Desktop, and Grok CLI): long tools answer within about 45 s by default. `transcribe_audio`, `scan_folder(transcribe=true)`, `render_preview`, `detect_scenes`, `scene_frames`, `detect_beats`, `analyze_quality`, `plan_from_scenes`, `add_quality_markers`, `thumbnail_candidates`, `mix_audio`, `make_overlay`, `make_word_captions`, `animate_clip`, `sync_audio`, `clean_audio`, `stabilize_clip`, `fill_frame`, `make_proxies`, `make_shorts`, and `check_delivery` keep working in the background and return `status: "running"` with a `job_id`; call again with the same arguments to collect the result (finished ffmpeg analyses are cached per file; `refresh=true` runs them again). `render_status` polls at most 45 s per call. Pass a shorter `wait_seconds` (e.g. `25`–`30`) if your client cuts off earlier.

## Live control in Resolve Free (one click per session)

Ask your agent to *"set up the Resolve bridge"*. It installs a small Lua script into Resolve's Scripts menu. Then, in Resolve:

**Workspace › Scripts › ResolvePilotBridge**

(Restart Resolve once if it isn't listed yet.) From now on your agent can see the open project and act on it — import the cut it just built, check that every clip landed, add markers, and so on. The bridge stops by itself after an hour without requests. No install wanted? The agent can also hand you the script to paste into **Workspace › Console** (Lua tab).

> 🔒 While the bridge runs, anything that can write to `~/.resolve-pilot/bridge` can run Lua inside Resolve — the same trust level as your user account. `run_lua` is marked destructive, so clients ask before using it; save your project before letting an agent make large changes.

### Which Resolve runs live control

| | macOS | Windows and Linux |
|---|---|---|
| Studio | Python API, or the bridge | Python API, or the bridge |
| Free up to 21.1.1 | bridge (on 21.1.x, started by pasting one line into the Console) | bridge (same) |
| Free 21.1.2 and later | Console channel (below) | no live control: paste the Lua a tool returns into **Workspace › Console**, or import the timeline from `export_fcpxml` |

To keep hands-free control in Free on Windows or Linux, stay on Resolve 20.3.x. `resolve_pilot_status` reads the installed version on Windows and says which row applies. The limits of 21.1 and later were measured or reported on macOS; reports from Windows and Linux are welcome.

### Resolve Free 21.1.2+ on macOS (Console channel)

On Resolve 21.1.2+ Free, `Workspace › Scripts` does not start scripts and Console Lua cannot read or write files, so the file bridge cannot run. Instead, `resolve-pilot` uses Resolve's own `Workspace › Console` window automatically via macOS Accessibility (grant Accessibility permission to the app `resolve_pilot_status` names).

What to expect (measured on Resolve 21.2.0 Free, macOS):
- **You can keep working in other apps:** once the Console panel is open, requests (`get_resolve_state`, `add_markers`, `run_lua`, …) run completely in the background (~9–175 ms per call). Your frontmost app keeps keyboard focus and Resolve's floating Console panel stays hidden (`onscreen = false`) while you are in another app.
- **One brief flash when opening a closed Console:** if `Workspace › Console` is closed when the first request arrives, clicking that menu item makes Resolve itself come to the front for ~0.2–0.3 s before focus is immediately returned to your previous app (Resolve also comes forward if a modal dialog or the Project Manager blocks the Console, or if macOS drops background Return key events). The panel is kept open across later requests so Resolve does not flash forward again on subsequent turns.
- **Console window kept out of your way:** when the server opens `Workspace › Console` itself, it immediately shrinks the floating panel to its minimum size (`66×25` px) and parks it at the bottom-right display corner (macOS clamps off-screen positions to a ~`40×24` px corner sliver when you switch into Resolve, because a layer-3 floating panel cannot be ordered behind Resolve's layer-0 main window and a minimized panel refuses input focus), then restores its normal size and closes it when the server exits. If you already had `Workspace › Console` open yourself, it is left open where you placed it and restored if a request changed its position, size, or minimized state.
- **Configuration:** `RESOLVE_PILOT_CONSOLE_WINDOW=keep` (default) leaves a server-opened Console at full size where Resolve opened it; `RESOLVE_PILOT_CONSOLE_WINDOW=hide` shrinks and parks it out of sight (a server killed meanwhile leaves it tiny at the screen's edge: reopen Workspace › Console and resize it).

## Tools

| Group | Tools |
|---|---|
| Session | `resolve_pilot_status` · `get_workflow_guide` · `setup_bridge` (install, or `start`: Resolve and the bridge up as far as the machine allows) · `reset_console` (macOS: reopens a Console that no longer answers) · `manage_projects` (list / open / create) |
| Analyze | `scan_folder` (a shoot's files in recording order, transcribed in the background) · `probe_media` · `detect_scenes` · `detect_beats` · `transcribe_audio` (cached, background jobs, word timings) · `scan_speech` (pauses, fillers, repeats, retakes to cut) · `analyze_quality` (silence, black, freeze, loud/quiet) |
| See | `grab_frames` · `scene_frames` · `read_video` (speech + frames) · `screenshot_resolve` (macOS) · `timeline_frames` (the edit as Resolve renders it, any OS) · `thumbnail_candidates` (each scene's sharpest, best-exposed frame) — images the agent looks at; `keep_files=true` keeps the images and returns their paths |
| Plan | `plan_from_transcript` (cuts placed in the real pauses between words; `drop_words`, `max_pause_seconds`; `append_to` cuts several files into one plan) · `plan_from_scenes` · `create_plan` · `get_plan` · `edit_plan` |
| Smart editing | `find_shorts` (stretches of a long talk that stand on their own, then a plan for each one you choose) · `search_transcripts` (where something is said, across every transcribed file) · `translate_captions` (your agent translates, the times stay) · `suggest_broll` (where other footage helps: over jump cuts, on things named, in long shots) |
| Export | `export_fcpxml` · `export_srt` (a transcript's own times, or with `plan_id` captions that follow the rough cut) · `render_preview` (the plan as a small MP4 without Resolve, checked automatically: cuts in sound, level jumps, flash clips, dead stretches) · `export_chapters` (YouTube chapters from markers or a plan, kept to YouTube's rules) · `mix_audio` (speech at -14 LUFS, music ducked under it; a WAV or the video with the new sound) · `make_overlay` (an animated lower third, counter, progress bar or popping title as a ProRes 4444 .mov with alpha, laid over the edit if asked) · `make_word_captions` (Shorts-style captions that light up each word as it is spoken, following the cut; the same kind of file) |
| Files (ffmpeg, no Resolve needed) | `sync_audio` (a separate recorder's sound lined up with the camera's by listening to both, clock drift corrected) · `clean_audio` (hiss, fan, hum, rumble) · `stabilize_clip` · `fill_frame` (wide to 9:16, 4:5 or 1:1, over a blurred copy or cropped) · `match_color` (the correction that makes two shots alike, as CDL numbers or a LUT, shown side by side) · `make_proxies` · `make_shorts` (chosen stretches of a talk as finished vertical videos: cut, captions word by word, loudness, upload check) · `convert_subtitles` (SRT and WebVTT: convert, shift, fit to another frame rate) · `check_delivery` (is the render ready for YouTube, Shorts, Reels or TikTok?) |
| Resolve (auto-routed) | `get_resolve_state` · `import_timeline` (with `plan_id`: the timeline is compared with the plan) · `add_markers` · `edit_markers` (list / delete / update) · `manage_timelines` (list / open / rename / duplicate) · `add_quality_markers` · `set_clip_color` · `apply_lut` (a LUT file, or the built-in `hlg-to-rec709` for pale phone HDR clips) · `grade_clips` (CDL by numbers or copy a grade, verified on the frames) · `grade_versions` (several grades per clip: add, load, rename, delete) · `color_groups` (assign clips, rename, delete) · `color_nodes` (list; switch on and off by number or label) · `save_grade` (gallery still, .drx or LUT) · `queue_render` (preset, or format / codec / size / range) · `make_format_version` (9:16, 4:5, 1:1 copy, centre-cropped) · `render_versions` (16:9, 9:16 and 1:1 queued with one call, for the web, 4K, review or as a ProRes master) · `render_status` · `manage_renders` (presets, clear the queue, stop) · `add_subtitles` · `add_title` (animated Text+, as a compound or with `editable=true` as one item) · `list_fusion_templates` (the title and generator templates installed with Resolve, and which inputs hold their text) · `insert_fusion_template` (puts one on a free track as a native, editable item, Resolve 21.2.1+) · `set_fusion_inputs` (its words, size, colour or position, read back) · `duplicate_title` (the same title again at another time) · `animate_clip` (zoom / pan over a clip: rendered from its source and laid over it, keyed on the clip itself from Resolve 21.2.2 on, or Resolve's own Dynamic Zoom) · `keyframe_fusion` (keys on any number or point input of a title or Fusion clip, read back) · `checkpoint` (save / restore / .drp backup) · `open_page` |
| Build timelines (auto-routed) | `import_media` (into bins, no duplicates) · `append_clips` (source ranges onto the current, a named or a new timeline, any track) · `remove_clips` (by index, name-checked) |
| Media pool (auto-routed) | `media_pool` (list clips with bin, use and metadata; find unused, missing and duplicate ones) · `edit_media_pool` (write metadata and flags, move into bins, sort by date or camera, link / unlink proxies; read back, nothing deleted) |
| Inspector & tracks (auto-routed) | `inspect_fusion` (read nodes, inputs, connections and key ranges) · `set_clip_properties` (zoom, pan, crop, opacity, scaling, speed, fades, enable; read back) · `set_transition` (dissolves, wipes, Fusion transitions, audio cross fades; checks for spare material) · `clip_effects` (list, add, take off) · `move_clips` (in time and between tracks; refuses to overwrite) · `ripple_shift` (everything from a point on, to make room or close a gap) · `group_clips` (link, unlink, compound clip) · `clip_takes` (several takes in one place of the edit) · `mark_in_out` (in and out marks) · `set_tracks` (add, rename, mute/hide, lock) · `export_timeline` (FCPXML, EDL, AAF, OTIO, DRT, CSV) |
| Lua | `run_lua` (live) · `list_lua_snippets` · `render_lua_snippet` (paste) |
| macOS UI | `send_keystroke` · `menu_pick` · `open_ai_feature` |

### Native Fusion templates

Three calls turn one of Resolve's own title designs into your title. `list_fusion_templates(query="lower third")` reads the installed templates (134 titles in 21.2) with the inputs that hold their text; Resolve need not be running. `insert_fusion_template` places one on a free video track above V1 (Resolve 21.2.1+), by its exact name:

```json
{"template_name": "Digital Glitch Lower Third", "kind": "title", "track": 3, "start_seconds": 2, "duration_seconds": 3}
```

Its result names the `index`, `fusion_tool` and `text_inputs`, which go to `set_fusion_inputs`:

```json
{"track": 3, "index": 0, "inputs": [{"input": "Input1", "text": "Ayşe Yılmaz"}, {"input": "Input21", "text": "Guide"}]}
```

Nothing is written if one of the inputs is animated, driven by another tool or not a caption, and `previous` holds the old values.

Use `kind="generator"` for a Fusion generator. Omit `track` for the lowest free enabled, unlocked track and `duration_seconds` for the template's own length. The whole range must fit within the edit. The tool inserts on a temporary timeline, appends its video and decomposes the new nest. Check `native` and the returned track and index, then look at `timeline_frames`. A failed insert is taken back: the edit, its tracks and the media pool are as before. Only if that fails too is `check_before_retry` set; then inspect the destination first, and keep the `scratch_timeline` it names.

### Read one track in pages

Call `get_resolve_state(include_clips=true, track_type="subtitle", track_index=1, limit=50)`. The default is still 200 clips. If `current_timeline.truncated` is true, repeat the call with `offset` set to `next_offset`. Keep the project, timeline and track unchanged while paging. The zero-based clip index stays relative to the complete track. `clip_count` is the total and `returned` is the page size.

### Inspect a Fusion title or composition

First look up the video clip with `get_resolve_state(include_clips=true)`. Run `inspect_fusion` with the same one-based track and zero-based clip index. For the first clip on V3:

```json
{"track": 3, "index": 0}
```

Groups and macros come first. Pass an exact `fusion_tool` name from the result to list its inputs. To narrow the result to one control, add its exact `input` ID. For example, if a group named `LowerThird` exposes `Input7`:

```json
{"track": 3, "index": 0, "fusion_tool": "LowerThird", "input": "Input7", "include_values": true}
```

- Use `next_offset` as the next `offset` with the same query. If the clip has multiple compositions, choose a one-based `comp_index` from the returned list.
- Each input reports its driver. Connected inputs can include their upstream node and output. Key ranges are in the composition's frames and, as `first_key_seconds` / `last_key_seconds`, in seconds from the clip's start, which is what `keyframe_fusion` takes. A missing key count means the host did not give a usable list.
- Values are off by default. Opt in on a named node for static numbers, points and recognized short captions. Expressions and arbitrary text fields such as file paths and scripts are omitted. A static input is not necessarily editable.

### Tool schemas and toolsets

The catalogue shows each tool's lead paragraph. Use `get_workflow_guide(name="queue_render")` for the full tool notes. For a long workflow, use `get_workflow_guide(name="live-control", section="index")` and request one of the headings. For `name="traps"` you can also pass a trap ID as `section`. Omitting `section` still returns the full guide.

For timeline editing and delivery, `RESOLVE_PILOT_TOOLSET=timeline` lists 18 tools. This only filters discovery. Calling a registered tool by name still works.

Schemas are portable (no `$ref`, `oneOf`, `anyOf`, or `const`), so Claude, Codex, Gemini, Cursor, and other MCP clients can call every tool. Optional fields are plain types. `edit_plan` operations are one object with `op` (`keep`, `remove`, `move`, `trim`, `update`, `insert`, `turn`, `set`). `RESOLVE_PILOT_TOOLSET=core` lists these 15 tools: `resolve_pilot_status`, `get_workflow_guide`, `scan_folder`, `transcribe_audio`, `scan_speech`, `grab_frames`, `plan_from_transcript`, `edit_plan`, `render_preview`, `export_fcpxml`, `export_srt`, `import_timeline`, `add_subtitles`, `setup_bridge`, `get_resolve_state`. The default `full` lists every tool. `run_lua` and `render_lua_snippet` take `args` as a JSON-object string. Set `RESOLVE_PILOT_TOOLSET` in a client's `env` where the client has one; leave it unset for `full`.

Designed for agents:
- **Plans live on the server.** The agent gets a `plan_id` and refines the cut with small operations (`keep`, `trim`, `move`, `insert`, `set`, …) instead of re-sending a whole timeline as JSON.
- **Every plan is validated** — clips past the end of their source, dissolves without handles, reused footage, fps mismatches, a music bed that ends early — and the warnings come back with each response.
- **Transcripts are cached** and numbered; the agent picks segments by index. Long transcriptions keep running in the background instead of timing out.
- **Edit the open timeline live.** `append_clips` adds a shot or B-roll where it belongs instead of re-importing a whole FCPXML as a new timeline, and returns the items that actually landed, with a warning wherever Resolve did something other than asked.
- **Read → act → verify.** `get_resolve_state` shows what actually landed in Resolve; `timeline_frames` shows the edit as rendered (grades, titles, transitions); on macOS `screenshot_resolve` shows what the user sees.
- **Your agent can look at footage.** Frames come back as images (one per timestamp, or a single contact sheet to save tokens), so shot choices are made on what is actually in the picture.
- **Errors explain themselves** — what failed and what to do next.
- **Workflow guides** (rough cut, Shorts, subtitles, music video, color grade, markers, live control + a Resolve Lua API cheat sheet) are served over MCP, as a tool and as prompts.
- **Known traps, written down.** Every Resolve quirk we hit (subtitles landing at the playhead, `SetLUT` refusing LUTs outside Resolve's folder, transitions listed as clips, a modal dialog blocking the API, ...) is in one ledger with what resolve-pilot does about it, and results point at the trap when it applies.

### Resources

Read-only context a client can load without a tool call: `resolve://traps` (the known-traps ledger), `resolve://capabilities` (which tool works on which channel — studio, bridge, Console window, paste-Lua, macOS UI — plus Free / Studio / Resolve 21.1+ and permission notes), `resolve://state` (the open project and timeline when live, else how to connect; answers within seconds) and `resolve://guide/{name}` (the workflow guides).

## Try it on your Resolve

One command runs the tools in the DaVinci Resolve on your computer and says which of them work there:

```bash
/path/to/resolve-pilot selftest     # the same program your MCP client starts
```

It asks before it starts, and takes a few minutes. It saves the project you have open, works in a scratch project with small clips it makes itself (needs ffmpeg), opens your project again and deletes the scratch one. If a step fails, the scratch project is kept so you can look at it. Leave Resolve alone while it runs: if another project is opened meanwhile, the test stops rather than touch it.

Each result is checked twice: the timeline is read back, and the picture is looked at in exported frames. The report has your Resolve version, your system and what passed or failed, without your folders, user name or project name. The last line is a link that opens a GitHub issue with the report filled in; nothing is sent unless you submit it. Reports from Studio, Windows, Linux and other Resolve versions help the most.

`--only move_clips,add_title` runs just those, `--list` shows all steps. On Windows and Linux, Resolve Free 21.1.2+ cannot be reached live, so the test cannot run there.

## Architecture

```
resolve_pilot/
├── analyzers/        ffprobe, scene + beat detection, frames + contact sheets, quality spans
├── transcribe/       Whisper (mlx / faster-whisper) + transcript cache
├── editorial/        rough-cut plans, edit operations, validation, plan store
├── exporters/        FCPXML 1.10 + SRT writers
├── bridge/           live Lua bridge: bridge.lua (runs in Resolve) + Python client
├── lua_snippets/     parameterized Lua for the Resolve Console
├── studio_api/       Resolve Studio's Python API
├── ui_automation/    osascript + macOS Accessibility, Resolve window capture
├── selftest.py       `resolve-pilot selftest`: the tools in a real Resolve
├── control.py        channel routing: Studio API → bridge → paste-able Lua
├── skills/           workflow guides (served over MCP)
└── mcp_server.py     MCP entry point (mcp SDK 1.x and 2.x)
```

The `console` channel works with Resolve in the background. A Console the server opens is left where Resolve opened it; `RESOLVE_PILOT_CONSOLE_WINDOW=hide` shrinks and parks it at the display corner instead, closes it on server exit, and puts a Console you already had open back where it was. `RESOLVE_PILOT_CONSOLE=front` makes it bring Resolve forward for every call instead (it then stays in front for `RESOLVE_PILOT_CONSOLE_HOLD` seconds after a call, 4 by default, so that a run of calls switches apps once), and `RESOLVE_PILOT_CONSOLE=off` turns the channel off.

State (plans, transcripts, bridge files) lives in `~/.resolve-pilot`; set `RESOLVE_PILOT_HOME` to move it, or `RESOLVE_PILOT_BRIDGE_DIR` to move only the bridge folder (re-run the bridge setup afterwards). On Windows, if your user folder has non-ASCII characters, the bridge reaches its folder through the folder's short (8.3) name, because Lua inside Resolve cannot open such paths; where short names are turned off, setup asks you to set `RESOLVE_PILOT_BRIDGE_DIR` to an ASCII folder of your own.

## Development

```bash
pip install -e ".[dev]"
ruff check . && RESOLVE_PILOT_CONSOLE=off pytest
```

See [`AGENTS.md`](https://github.com/emircbngl/davinci-resolve-mcp-free/blob/main/AGENTS.md) for contributor guidelines. The bridge tests run the real `bridge.lua` under LuaJIT (the Lua inside Resolve) against a mock Resolve API (`tests/lua/mock_resolve.lua`); install `luajit` to run them. `tests/test_server_e2e.py` drives the server through a real MCP client. CI runs on Linux (mcp SDK 1.x and 2.x), macOS and Windows (without `luajit`, so the bridge tests are skipped there).

## Status

The test suite runs against a mock of Resolve's API, so this table records what has been run in a real Resolve, and what that covered. Agents read the same data from `resolve://capabilities` (`verified_live`).

<!-- verified-matrix:start -->
| Tool | Reaches Resolve through | Run in real Resolve | Covered |
|---|---|---|---|
| `resolve_pilot_status` | bridge heartbeat, Resolve's process | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | channel switches from manual to bridge; 20.3.2 from the Mac App Store found as such<br>21.2.0: channel is console |
| `setup_bridge` | Resolve's Scripts folder | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | install into Workspace › Scripts, status; start with the bridge already running and from a closed Resolve (the menu click: tests only); on 20.3.2 from the Mac App Store, start hands back the Console's dofile line, and that line starts the bridge<br>21.2.0: start with Resolve open: the Console answers, no bridge |
| `reset_console` | Console window | not yet | tested against a stand-in for the Console only |
| `export_fcpxml` | a file you import | ✅ 20.3 Free, macOS (file import) | imported with import_timeline: clips, dissolves, the music bed on its own audio track; a 198-clip cut of 10 phone clips frame for frame, turned sources arriving turned and zoomed to fit |
| `export_srt` | a file you import | ✅ 20.3 Free, macOS (file import) | non-ASCII captions |
| `inspect_fusion` | bridge · Console window · paste Lua | ✅ 21.2.2 Free, macOS (Console window) | a lower third template (its group first, then what is inside), a title of add_title, a clip with a zoom of animate_clip |
| `get_resolve_state` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | <br>21.2.0: 198 clips with their sources; markers; background run with Finder frontmost and parked Console |
| `import_timeline` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window)<br>✅ 21.2.2 Free, macOS (Console window) | FCPXML from export_fcpxml; paths with spaces, # and non-ASCII; with plan_id a 198-clip cut passes, a wrong frame rate is named<br>21.2.0: the 198-clip cut with plan_id: every clip on the plan's frames<br>21.2.2: a 29.97 fps timeline from FCPXML |
| `import_media` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | bins, files already in the bin reused<br>21.2.0: two files into a new bin |
| `media_pool` | bridge · Console window · paste Lua | not yet | tested against the mock only. To check in Free's Lua: whether GetClipProperty gives Usage, Online Status and Proxy Media Path, and GetMetadata without a field all of them; a compound clip and synced sound with find=unused |
| `edit_media_pool` | bridge · Console window · paste Lua | not yet | tested against the mock only. To check in Free's Lua: SetMetadata, AddFlag, ClearFlags, MoveClips over many clips, LinkProxyMedia and UnlinkProxyMedia |
| `append_clips` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window)<br>✅ 21.2.2 Free, macOS (Console window) | new timeline, exact source ranges, 23.976 into 24, audio on A2 at a record time<br>21.2.0: a new timeline from three source ranges; a requested 23.976 or 29.97 is refused and nothing is appended (whole-number 25 still applies)<br>21.2.2: new timelines from source ranges, a phone clip among them |
| `remove_clips` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | ripple delete<br>21.2.0: ripple delete of one clip |
| `add_markers` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | seconds and frames on a 24 fps timeline; a second marker on the same frame is skipped. 23.976 / 29.97 DF not re-run on 20.3<br>21.2.0: seconds and a Turkish note on a 23.976 timeline from FCPXML (frame 1439 is 00:00:59:23) and a 29.97 DF timeline (frame 1798 is 00:00:59;28); background run with Finder frontmost and parked Console |
| `add_quality_markers` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | re-runs replace only their own markers<br>21.2.0: markers from a file's silent stretch |
| `set_clip_color` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | that run found transitions being colored too; re-checked on 21.2.0 console, not on 20.3<br>21.2.0: two clips colored; the cross dissolve between them left uncolored |
| `set_clip_properties` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window)<br>✅ 21.2.2 Free, macOS (Console window) | zoom, pan, opacity, flip, scaling, clip enable; read back and checked with timeline_frames<br>21.2.0: zoom and opacity, read back and seen in a frame<br>21.2.2: speed 200, 50 and -100 %, with and without ripple; fades on picture and sound, one longer than its clip refused |
| `set_transition` | bridge · Console window · paste Lua | ✅ 21.2.2 Free, macOS (Console window) | Cross Dissolve and Push across a cut, Dip To Color at the start, Glitch (Fusion) at the end, all seen in Deliver renders; an audio cross fade; shortened, occupied, no material, unknown name, removed |
| `clip_effects` | bridge · Console window · paste Lua | ✅ 21.2.2 Free, macOS (Console window) | list; Gaussian Blur added to two clips and taken off one. Studio-only effects were not tried |
| `move_clips` | bridge · Console window · paste Lua | ✅ 21.2.2 Free, macOS (Console window) | later, to V2 with its sound to A2, back, two clips together; an occupied place refused |
| `ripple_shift` | bridge · Console window · paste Lua | not yet | tested against the mock only; it makes the MoveItems call move_clips makes, once per track |
| `group_clips` | bridge · Console window · paste Lua | not yet | tested against the mock only: SetClipsLinked, and CreateCompoundClip on an edit (add_title uses it on a scratch timeline). To check: where the compound and its sound land |
| `clip_takes` | bridge · Console window · paste Lua | not yet | tested against the mock only: AddTake, SelectTakeByIndex, DeleteTakeByIndex, FinalizeTake on Free. To check: whether a take's end frame is exclusive, and whether adding one selects it |
| `mark_in_out` | bridge · Console window · paste Lua | not yet | tested against the mock only: Get / Set / ClearMarkInOut on Free. To check: whether marks count from 0 or from the start frame, and whether the out frame is inside the range |
| `set_tracks` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | rename, lock, add<br>21.2.0: rename, add a video track |
| `export_timeline` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | FCPXML, EDL, OTIO, DRT, AAF, CSV<br>21.2.0: FCPXML, EDL |
| `apply_lut` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | a LUT from outside Resolve's LUT folder, copied in; the built-in hlg-to-rec709 on 198 phone HDR clips (37-41 dB against Apple's own conversion), an SDR timeline left alone<br>21.2.0: the built-in hlg-to-rec709 on 198 clips, looked at with timeline_frames |
| `queue_render` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window)<br>✅ 21.2.2 Free, macOS (Console window) | known preset queued, an unknown one lists the presets; format / codec / size / range: a 3 s 1080×1920 H.264 MP4<br>21.2.0: a 2 s H.264 MP4, rendered and probed<br>21.2.2: seven timelines rendered to H.264 MP4 and looked at |
| `render_versions` | bridge · Console window · paste Lua | not yet | tested against the mock only; it does what make_format_version and queue_render do. To check: StartRendering with a list of jobs, ProRes, and 2160x3840 on Free |
| `manage_renders` | bridge · Console window · paste Lua | not yet | tested against the mock only: DeleteRenderJob, StopRendering, SaveAsNewRenderPreset |
| `open_page` | Studio API · bridge · Console window · paste Lua · macOS UI | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | all seven pages<br>21.2.0: color, edit, deliver, media |
| `run_lua` | bridge · Console window | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window)<br>✅ 21.2.2 Free, macOS (Console window) | results and errors; `return _G` does not hang. print capture and request globals were re-checked on 21.2.0 console, not on 20.3<br>21.2.0: values, print output, Lua errors; a 370 KB answer in seven parts; two print lines captured and a request global still there on the next call; background run with Finder frontmost and parked Console<br>21.2.2: values, tables, errors |
| `send_keystroke` | macOS UI | not yet | not run on 21.2.0: System Events Apple events are denied (-1743), so no key was sent |
| `menu_pick` | macOS UI | ✅ 20.3 Free, macOS (macOS UI) | Workspace › Scripts › ResolvePilotBridge; Workspace › Console on 20.3.2 from the Mac App Store in Spanish (clicked as Área de trabajo › Consola de comandos) |
| `add_subtitles` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | timelines starting at 0 and at 01:00:00:00; a plan's 176 captions, each within a frame of the file<br>21.2.0: a plan's 176 captions, then replaced |
| `insert_fusion_template` | bridge · Console window · paste Lua | ✅ 21.2.2 Free, macOS (Console window) | Digital Glitch, Drop In, Rise Fade, Outline Offset, Simple Two Lines, Text+, the generator 3DLogo Left Right; on a 24 and a 29.97 fps timeline, frame for frame; a wrong name leaves nothing behind |
| `set_fusion_inputs` | bridge · Console window · paste Lua | ✅ 21.2.2 Free, macOS (Console window) | Turkish names in five templates (letter-by-letter animation kept), in a Text+ and in a title of add_title, seen in frames and in a Deliver render |
| `add_title` | bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window)<br>✅ 21.2.2 Free, macOS (Console window) | overlay above V1, the edit left alone<br>21.2.0: Turkish letters, seen in a frame; animation slide_up, pop and typewriter keyed in and faded out, seen frame by frame<br>21.2.2: editable=true: 7 s with slide_up, 15 s with pop, 3 s with fade at 29.97 fps, its words changed afterwards, seen in frames and in a Deliver render |
| `duplicate_title` | bridge · Console window · paste Lua | not yet | tested against the mock only; a native title goes the way of insert_fusion_template, from a copy of the timeline |
| `make_overlay` | bridge · Console window · paste Lua | ✅ 21.2.0 Free, macOS (Console window) | a Turkish lower third placed at 1 s on a 3840x2160 24 fps timeline: size and fps taken from it, V2 added, the band sliding in over the picture with its alpha kept, gone by 4.9 s |
| `make_word_captions` | bridge · Console window · paste Lua | not yet | the file is checked frame by frame outside Resolve; it is the same kind make_overlay lays on the timeline |
| `keyframe_fusion` | bridge · Console window · paste Lua | ✅ 21.2.0 Free, macOS (Console window)<br>✅ 21.2.2 Free, macOS (Console window) | Size and Center (an XY path) keyed on a Text+ from Resolve, read back and seen growing and moving; a video clip refused<br>21.2.2: Size and Center of a title of add_title, keyed twice |
| `animate_clip` | bridge · Console window · paste Lua | ✅ 21.2.0 Free, macOS (Console window)<br>✅ 21.2.2 Free, macOS (Console window) | render: a 1.0x to 1.6x push in on an iPhone HLG clip (tagged -180) laid on V2 over it, upright, HLG kept, from the clip's own range; dynamic_zoom on a test clip: 1.25x to full frame<br>21.2.2: fusion: a zoom on a test clip and on a sideways-tagged phone clip, seen in frames and in a Deliver render; changed twice, removed |
| `checkpoint` | bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | save, list, restore, .drp backup<br>21.2.0: save, list, restore, .drp backup |
| `grade_clips` | bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | CDL grade, copy, reset; change measured on exported frames<br>21.2.0: saturation 0, measured on exported frames and seen |
| `grade_versions` | bridge · Console window · paste Lua | not yet | tested against the mock only, written from Resolve's API documentation; to check: whether a new version starts from the grade shown, and remote versions |
| `color_groups` | bridge · Console window · paste Lua | not yet | tested against the mock only, written from Resolve's API documentation |
| `color_nodes` | bridge · Console window · paste Lua | not yet | tested against the mock only, written from Resolve's API documentation; to check: the switch seen in a frame |
| `save_grade` | bridge · Console window · paste Lua | not yet | tested against the mock only, written from Resolve's API documentation; to check: whether the gallery has to be open for a .drx, and the LUT put back with apply_lut |
| `make_format_version` | bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | 9:16 copy of a 16:9 edit, rendered filled edge to edge<br>21.2.0: 9:16 copy |
| `manage_projects` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | list; create a scratch project (listed once saved); open the test project again with its current timeline; wrong names<br>21.2.0: list; create an empty project; open the first one again; a wrong name |
| `manage_timelines` | bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window)<br>✅ 21.2.2 Free, macOS (Console window) | <br>21.2.0: list, open<br>21.2.2: list, open |
| `edit_markers` | bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | <br>21.2.0: list, update, delete; background run with Finder frontmost |
| `export_chapters` | bridge · Console window · paste Lua | ✅ 21.2.0 Free, macOS (Console window) | five Turkish-named markers of one color: one 5 s after another and one 5 s before the end dropped and said; background run with Finder frontmost |
| `timeline_frames` | Studio API · bridge · Console window | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window)<br>✅ 21.2.2 Free, macOS (Console window) | playhead and page put back<br>21.2.0: three positions from four pages; from Deliver the stills are taken on Edit<br>21.2.2: titles, templates, transitions, effects, fades and moves |
| `render_status` | Studio API · bridge · Console window · paste Lua | ✅ 20.3 Free, macOS (bridge)<br>✅ 21.2.0 Free, macOS (Console window) | <br>21.2.0: an empty queue; a job until it is complete |
| `screenshot_resolve` | macOS UI | ✅ 20.3 Free, macOS (macOS UI) |  |
| `open_ai_feature` | macOS UI | not yet | smart reframe and voice isolation return ok false and open no dialog (Studio-only); scene cut detection was not opened (-1743) |

No tool has been run by the maintainers through Resolve Studio's Python API (the studio channel) or on Windows or Linux (some API behaviour in resolve://traps was measured with Python on 21.0.4). On Resolve 21.2.0 Free (macOS) the maintainers measured that the bridge cannot start (the Scripts menu starts nothing; the Console's Lua has no file access); the tools marked "Console window" were run there or on 21.2.2 Free through the console channel, the others not yet. Users report the bridge starting from the Console on 21.1.1 Free and not on 21.1.2 Free. On Windows and Linux, Resolve Free 21.1.2+ is left with pasting Lua by hand. A Console probe on 21.2.0 Free printed, tab-separated, `nil	nil	table	nil	nil	userdata	nil	function	function	table	function	function` for type(io), type(ffi), type(bmd), type(bmd.readfile), type(bmd.writefile), type(fusion), type(require), type(load), type(loadstring), type(os), type(os.getenv) and type(bmd.getusing). fusion:LoadComp can read a .comp and nothing there can write a file, so the bridge still has no file transport on 21.1.2+ Free.
<!-- verified-matrix:end -->

Tools that don't touch Resolve (analysis, frames from files, plans) run in CI on Linux, macOS and Windows; transcription runs there only against a stand-in engine (mlx-whisper and faster-whisper are not exercised in CI). Reports from other Resolve versions, Studio, Windows and Linux are very welcome: `resolve-pilot selftest` writes one. There is no UI automation on Windows or Linux: the live bridge covers them, except on Resolve Free 21.1.2+.

## License

MIT.
