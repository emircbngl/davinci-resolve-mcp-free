# Contributor Guide (`resolve-pilot`)

Agent-neutral contributor instructions for `davinci-resolve-mcp-free` (`resolve-pilot`), an MCP stdio server for DaVinci Resolve Free and Studio.

## Environment Setup

Use Python 3.11+ (3.13 recommended locally) in `.venv`:

```bash
uv venv -p 3.13 .venv
uv pip install -p .venv/bin/python -e ".[dev]"
```

External CLI tools expected by the full test suite:
- `ffmpeg` and `ffprobe` — media probing, scene/beat/quality analysis, frame extraction, and preview rendering tests.
- `luajit` — runs the real `resolve_pilot/bridge/bridge.lua` (both file-bridge and Console modes) against `tests/lua/mock_resolve.lua`.

## Running Tests Safely

Always disable the macOS Console UI channel when running tests so nothing ever types into or activates an open DaVinci Resolve window on the developer's machine:

```bash
RESOLVE_PILOT_CONSOLE=off .venv/bin/pytest -q
```

- **Never touch a live DaVinci Resolve instance** during automated tests or CI.
- Tests isolate state via `RESOLVE_PILOT_HOME`, `RESOLVE_PILOT_BRIDGE_DIR`, and `RESOLVE_PILOT_SCRIPTS_DIR` fixtures (`tests/conftest.py`).
- CI (`.github/workflows/ci.yml`) runs on Linux (Python 3.11 and 3.13, each with both `mcp` SDK majors: `mcp>=1.27,<2` and `mcp>=2,<3`), macOS and Windows, with no live DaVinci Resolve installed. Windows has no `luajit` there, so the bridge tests are skipped on it; transcription tests run against a mock engine.

## Trying Tools in a Real Resolve

`.venv/bin/resolve-pilot selftest` runs the tools in the DaVinci Resolve on this machine, in a scratch project. It is for a person to start, never for automated tests or CI. To try a pull request before merging it (19 stands for its number):

```bash
git fetch origin refs/pull/19/merge && git checkout FETCH_HEAD
.venv/bin/resolve-pilot selftest --only ripple_shift
```

A new tool that changes the timeline gets a step in `resolve_pilot/selftest.py`. A step for a tool or parameter this version lacks is skipped, so it can be merged before the tool. `tests/test_selftest.py` runs all steps against the mock, which draws its timelines with `tests/lua/mock_picture.lua`; a pass there is not a live check.

## Linting and Packaging Checks

Run Ruff before committing (configured in `pyproject.toml`: `target-version = "py311"`, `line-length = 100`, correctness rules `E4`, `E7`, `E9`, `F`):

```bash
.venv/bin/ruff check .
```

Verify that wheel and sdist builds succeed and `pyproject.toml`'s `[tool.hatch.build.targets.sdist]` `include` list stays valid:

```bash
uv build
```

Version numbers must match across `pyproject.toml`, `resolve_pilot/__init__.py`, `server.json`, and the top entry of `CHANGELOG.md` (`tests/test_packaging.py` enforces this, along with the `<!-- mcp-name: ... -->` ownership comment in `README.md`).

## Verified-Matrix Rule

The live-verification table in `README.md` between `<!-- verified-matrix:start -->` and `<!-- verified-matrix:end -->` is generated from `resolve_pilot/verified.py` and checked by `tests/test_resources.py::test_readme_matrix_is_up_to_date`.

- **Never hand-edit** the lines between `<!-- verified-matrix:start -->` and `<!-- verified-matrix:end -->`.
- Record a tool in `resolve_pilot/verified.py` (or mark a trap `measured` in `resolve_pilot/traps.py`) **only** after actually running it against a real DaVinci Resolve installation; unverified external reports belong under `reported`.
- After updating `resolve_pilot/verified.py`, regenerate the README block with:

```bash
.venv/bin/python -m resolve_pilot.verified README.md
```

## Codebase Conventions

- **Agent-neutral design:** Keep server instructions, tool descriptions, error hints, and documentation neutral across MCP clients (Claude, Codex, Gemini CLI, Antigravity, Cursor, VS Code, Windsurf, Grok CLI).
- **MCP SDK 1.x & 2.x compatibility:** Keep tool annotations, content blocks, and exception wrapping (`ToolError` in `resolve_pilot/mcp_server.py`) working on both `FastMCP` (1.x) and `MCPServer` (2.x), and avoid `from __future__ import annotations` in `resolve_pilot/mcp_server.py` where runtime type annotations drive tool schema generation.
- **Cross-platform paths & timeouts:** Expand `~`, handle Windows path separators and non-ASCII profile paths carefully, and keep long-running work behind `_jobs.run` or clear timeout guidance so clients with 60-second tool timeouts do not drop requests.
