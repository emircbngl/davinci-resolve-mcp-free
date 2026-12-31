# v0.2.0 — make the agent work better inside Resolve

Goal: an agent connected to resolve-pilot should be able to *see* Resolve, act on it,
verify the result and iterate — in the Free edition too — while spending fewer tokens
and making fewer blind guesses.

Reference projects studied: samuelgursky/davinci-resolve-mcp (compound tools, tool
annotations, agent docs served over MCP), ahujasid/blender-mcp (in-app bridge +
`get_scene_info` + `execute_code` loop).

## Plan

- [x] **Install is broken today**: `mcp>=1.27` resolves to mcp 2.x, which removed
      `mcp.server.fastmcp` → server crashes on import. Support both 1.x and 2.x.
- [x] mcp 2.x hides plain exception messages from the agent → wrap every tool so
      errors surface as actionable `ToolError` text.
- [x] Live Lua bridge for the Free edition (the existing `bridge.lua` was never wired up):
  - [x] protocol v2: request ids, JSON results, cross-platform file ops, idle timeout,
        stop file, "newest bridge wins", `rp.*` helpers
  - [x] Python client (`resolve_pilot/bridge`) + install into Workspace › Scripts
  - [x] end-to-end tests running the real bridge in LuaJIT against a mock Resolve
- [x] One tool per action with automatic routing Studio API → bridge → paste-able Lua
      (`get_resolve_state`, `import_timeline`, `add_markers`, `set_clip_color`,
      `apply_lut`, `queue_render`, `open_page`) + `run_lua` escape hatch
- [x] Server-side plan store: `plan_id` + `edit_plan` ops instead of resending whole
      plan JSON; `validate` on every response (warnings the agent can fix)
- [x] Transcript cache + numbered compact segments + background job (no client timeout
      loss); `plan_from_transcript(segment_indices=…)`; faster-whisper fallback for
      Windows/Linux/Intel
- [x] Music bed support in plans/FCPXML (the music-video playbook needed it but the
      tooling could not express it); `Path.as_uri()` for asset URIs
- [x] SRT line wrapping / cue splitting (playbook rule, previously manual)
- [x] Server `instructions`, tool annotations, typed params (no `*_json` strings),
      workflow guides exposed via `get_workflow_guide` + MCP prompts
- [x] Lua snippets: safe value escaping (paths/names with quotes broke the Lua),
      parameters listed automatically, structured `return` values
- [x] Playbooks updated to the new tools + new `resolve-live-control` guide with a
      Resolve Lua API cheat sheet
- [x] CI (ruff + pytest, mcp 1.x and 2.x), README, CHANGELOG

Coordinate with open PR #1 (Resolve 21 menu fixes): do not touch `ui_automation/*`;
new UI tools catch `UIAutomationError`, so its `StudioOnlyFeature` lands as `ok: false`.

## Review

Done; 93 tests pass on Python 3.11/3.12 with mcp 1.30 and 2.3 (ruff clean).

Verified:
- Fresh `pip install -e .` pulls mcp 2.x; the server now starts and lists 27 tools + 5 prompts
  on both SDK majors (`tests/test_server_e2e.py` drives it through a real stdio MCP client).
- The bridge runs for real under LuaJIT against `tests/lua/mock_resolve.lua`: JSON results,
  print capture, syntax/runtime errors with tracebacks, stop file, newest-bridge-wins, and every
  snippet (compiled and, for the routed actions, executed).
- Full agent loop over MCP: probe → scenes → beats → create_plan (music bed) → edit_plan →
  export_fcpxml → import_timeline (bridge) → get_resolve_state → add_markers → run_lua.

Bugs found along the way (pre-existing): `detect_beats` failed on every file (piped WAV header);
`detect_scenes` turned ffmpeg failures into "0 cuts"; transcript plans repeated words where
padded segments overlapped; FCPXML per-clip rounding left 1-frame gaps; Lua snippets embedded
unescaped paths. A bug in my own first bridge version (two bridges started in the same second
got the same token) was caught by the newest-bridge-wins test.

Not verified here (no Resolve in this environment): behavior inside a real Resolve —
`bmd.wait` availability and UI responsiveness while the bridge loop runs, Workspace › Scripts
discovery of the installed script on each OS, Resolve's import of the connected-clip music bed.
These need a manual check on a real install (Free and Studio). The faster-whisper engine was
installed and reached model loading, but the model download is blocked in this sandbox, so its
transcription output is untested.

# Merge the pending `claude/nifty-curie-hiir2l` work (5 commits on top of 64ec2f2)

The branch was pushed on 2026-10-15 without a PR: bridge hardening (locks, PID-aware heartbeat,
sandboxed request globals, result caps), plan/export safety (file locks, no silent overwrite),
detect_beats fixes, the verified-live ledger (`verified.py`) and trimmed tool schemas.

- [x] Fast-forward this worktree onto the branch (no conflicts: it sits on main)
- [x] Review the diff: bridge/locking independently, the rest here
- [x] pytest + ruff on the merged tree (mcp 2.x locally; CI covers 1.x)
- [x] Fix what the review confirms, each fix with a test that fails without it
- [x] Fast-forward local main; nothing pushed (pushing waits for Emir and `github-push`)

## Review

Merged tree: 316 passed (284 before the branch), ruff clean; Python 3.13, mcp 2.3. mcp 1.x was
not run locally.

Fixed (reproduced first):
- A bridge in another PID namespace (Flatpak, container) was reported "gone" when this server
  first saw it mid-request: its pid always looks dead from here, and the server only learned to
  ignore it from an idle heartbeat. Now a dead-looking pid counts only for a bridge whose pid
  this server has seen alive. The updated heartbeat test fails on the branch's code
  (`running=False`) and passes with the fix. Trade-off: if Resolve crashes mid-request and the
  server starts only afterwards, the dead bridge reads as busy for up to 15 minutes, as before
  the branch.
- Windows `_pid_alive` read `GetLastError()` without `use_last_error`, so the access-denied
  answer could be lost. Not run on Windows.

Not fixed, recorded:
- PID reuse: if Resolve dies mid-request and an unrelated process later gets its pid, the bridge
  reads as "busy, possibly stuck" instead of gone; only a new bridge clears it.
- Windows: a heartbeat rename that collides with the server reading the file can drop the
  "busy" marker (older behaviour; the new 10 Hz polling makes it more likely).

# PR #3: add_title picks a font style the family has (dennisiver, 6bcac28)

Text+ keeps "Semibold" when only Font changes; a family without it fails every render. The PR
checks font and style against Fusion's FontManager before building anything.

- [x] Merge the PR head as is (`--no-ff`, so GitHub sees the contributor's commit as merged)
      and resolve conflicts with the bridge/export work merged above
- [x] Full pytest + ruff on the merged tree
- [x] Follow-up: when FontManager cannot be asked, say so in `warnings` instead of leaving
      the Semibold trap silently open; test red without it
- [x] Fast-forward local main; draft the PR reply for Emir (nothing posted or pushed here)

## Review

The merge had no textual conflicts. The PR's tests pass on top of the reworked bridge,
including the 21.1-style sandbox, where request globals live in a bridge-owned table: 318
passed. With the warning follow-up: 320 passed, ruff clean (Python 3.13, mcp 2.3). The new
test fails with `KeyError: 'warnings'` in both bridge modes without the follow-up.

Not run here: the contributor's live check on Resolve 21.1.1 Free. On Emir's 20.3 Free, a CJK
title still needs a live render to confirm.

# Word-level cuts (one-prompt video, step 1)

Goal: cuts that never clip a word, and a way to remove pauses, fillers and repeats inside a
kept line. Today `word_timestamps=true` returns nothing (words are not even cached) and
`plan_from_transcript` cuts at Whisper segment times ± a fixed pad.

Measured first (Turkish TTS with known pauses, mlx large-v3-turbo vs ffmpeg silencedetect):
Whisper word edges are off by up to 460 ms (a word after a pause "starts" inside the pause; a
word before one "ends" up to 290 ms early). Cutting on word times alone would clip words, so
cut points are snapped into the real pause next to the word, and fall back to the word-gap
midpoint only where speech is continuous (reported as a tight cut).

- [x] Words: `Word` on `Segment`, filled by both engines, stored with the transcript; pauses
      (real silences, threshold from the file's own noise floor) stored next to them.
      `transcribe_audio` records words by default and `detail="words"` shows them with
      `segment.word` addresses and pause marks
- [x] `plan_from_transcript`: with words, snap every cut into the neighbouring pause;
      `drop_words` removes word ranges inside kept segments; `max_pause_seconds` tightens long
      pauses inside kept speech. Reports snapped vs tight cuts. Without words: as before
- [x] `scan_speech`: candidates only — long pauses, filler words, immediate repeats, retakes —
      each with the `drop_words` / segment index that would remove it
- [x] Tests: pure snapping and scan logic; words through the store; pause detection on real
      ffmpeg audio; the tools over the server. Red without the change
- [x] Rough-cut guide, README, CHANGELOG; full pytest + ruff; try on speech; local main

## Review

337 passed (321 before), ruff clean; Python 3.13, mcp 2.3. With the pause lookup switched off,
8 of the new tests fail (cuts leave the pauses, the clipped-word case comes back).

Run for real (mlx large-v3-turbo + ffmpeg, a 17.6 s Turkish TTS recording with planted fillers,
repeats and a retake): scan_speech found the retake, both repeats and both fillers; the cleaned
cut is 10.9 s; the 6 cuts in a pause measure -87 to -90 dB at the cut point, the 2 tight ones
(a word dropped in continuous speech) sit in sound at about -15 dB and are reported as tight.

Design notes:
- Segments without words count as one word, so transcripts without word timings and inline
  segments take the same path; the old numbers are unchanged (existing tests untouched).
- (Dropped, see Review 2) Pause threshold = noise floor + 6 dB, tuned on pink noise under a
  tone. It held up on synthetic audio and found nothing on real vlog footage.

## Review 2: real speech (Emir's vlog footage) changed the design

Run on 12 clips from the Fethiye vlog (17 min; 10 with enough speech, 1,221 words), read only.

- The first design (ffmpeg silencedetect, threshold = noise floor + 6 dB) found **0 pauses** in
  the vlog clips: every cut fell back to Whisper's times. Outdoors the gap between two words is
  only 8-12 dB below the words. Replaced by the voice-band level curve (250-3400 Hz, 10 ms) and
  a valley search between the two words, relative to how loud those words are. In that band a
  real gap is a median 240 ms wide, a dip inside continuous speech 90 ms.
- A valley search across a long gap kept everything in it (a 17 s cut became 35.6 s: waves and
  music between sentences). Words more than 0.65 s apart now get a cut point each, next to the
  word.
- A wide search window (0.5 s into the next word) made one clip worse on the transcribe-again
  check (133 vs 101 words changed). The window is now Whisper's own gap, widened only while the
  sound is still quiet where the word is said to start. Same clip after: 101 vs 101.
- cut_report counted seamless joins between consecutive segments as tight cuts (420 of 626 on
  the vlog). Joins where nothing is cut out are no longer counted.

Final numbers, cleaned cut (retakes, hesitations and repeats from scan_speech dropped,
max_pause 0.5 s) vs the same cut on Whisper's word times:
- cut points in sound (less than 3 dB below the words): 26 of 264 (10%) vs 89 of 288 (31%)
- words lost or changed when the cut audio is transcribed again: 307 of 1,221 (25.1%) vs 342
  (28.0%). Noisy measure: per clip it goes both ways (35 vs 63, 13 vs 17, but 22 vs 15).

My own harness was wrong once: the first "transcribe the cut again" run compared two renders
that were both the whole file (aselect did not shorten the audio), so both methods scored
exactly the same. Caught by the identical numbers; the render now checks its length against
the plan.

1 new test per rule, each red without it (far-apart words, shallow dips, tight cut point,
seamless joins).

Not verified / known limits:
- Nobody has listened to these cuts. The numbers say they land in quieter places than before,
  not that they sound right; the first real edit still needs ears.
- The vlog clips auto-detected as Arabic / Russian in two cases (music, short speech): pass
  `language` when it is known.
- faster-whisper words are covered by a unit test of the conversion only, not a real run.
- Whisper tends to leave "um" / "uh" out of the text, so those cannot be found from the
  transcript (said in the tool description). Untranscribed sound between words was left out on
  purpose: with edges this far off, it would flag ordinary speech.

# One request, a folder of clips (one-prompt video, step 5; done before step 4)

Emir went to bed with "handle whatever there is until morning". Step 4 (audio) writes things
into the FCPXML that only a try in Resolve can confirm, and Resolve is his open project, so
this night takes what can be proven here: a vlog is many files, and today every tool takes one.

- [x] `scan_folder(folder)`: the media files in recording order with what an editor needs
      (length, frame, rotation, sound), and with `transcribe=true` their transcripts started in
      the background and followed by calling again. A client with only MCP tools cannot list a
      folder at all
- [x] `plan_from_transcript(append_to=plan_id)`: add a file's cleaned cut to an existing plan,
      which remembers every source's transcript (captions and the preview already take several)
- [x] Guide `resolve-one-prompt-edit`: the whole run, from the folder to the preview the user
      watches, with what to decide and what to report
- [x] Tests; red without the protection
- [x] Real run through the tools only: all vlog clips -> one plan -> preview with captions
- [x] Instructions, README, CHANGELOG; full pytest + ruff
- [x] Added on the way: `edit_plan` `turn` (see the review)

## Review

- Real run (`scan_folder` -> `scan_speech` / `plan_from_transcript(append_to)` per file ->
  `edit_plan turn` -> `render_preview` -> `export_srt`), sources read only: 11 files, 787 s;
  10 used (one has 6 words), 201 clips, 382.6 s, 177 captions, 78 real cuts; rendered in 184 s.
  Issues listed: 10 `cut_in_sound`, 19 `level_jump`, 5 `flash_clip`, 6 `fast_caption`. The run
  made only the mechanical choices and did not work through the issues: an agent would.
- Looking at one frame per file showed that six of the eleven clips play on their side (tagged
  90 / -90, phone held sideways), two tagged -90 are true vertical shots and two tagged -180 are
  fine. Nothing could put that right, so `turn` was added: a property of the source file, kept
  in the plan, shown by the preview. My first guess for one file's direction was wrong
  (upside down) and the next preview showed it, which is the loop working. FCPXML does not
  carry the turn; `export_fcpxml` lists the clips to turn in Resolve. That half is not tried.
- `rotated_source` was listed for the 180-degree tags too, three false alarms in this run; it
  is now for quarter turns only.
- Whisper called one 28-word clip Russian and the recitation Arabic (language left to it in
  this run). The guide tells the agent to pass the language when the user names it.
- The first full run kept six lines nobody says ("Altyazı M.K." and the like), captions
  included. Measured on the 350 real segments: their word probability (0.87-0.94) and the level
  under them look like speech, so neither can flag them, and a mean word probability under 0.5 would flag
  56 segments, one of them invented. `scan_speech` now lists them by wording (`likely_invented`): 6 of 350, all six
  the invented ones.
- Second full run with the invented lines left out: 198 clips, 380.0 s, 176 captions, none of
  the six lines in them. Rendering the same length took 184 s, 331 s (tests running beside
  it) and 400 s on three runs: say "3 to 7 minutes", not "3".
- 14 mutations over the new code: 13 red at once; "camera time although one file has none"
  stayed green because the test's two orders agreed. The test now uses orders that differ.
- Not done: step 4 (audio: fades at cuts, loudness per clip, ducked bed) and the Resolve side of
  `turn`. Both write things only a try in Resolve confirms, which needs Emir and a test project.

# A preview without Resolve, checked automatically (one-prompt video, step 3)

Today nobody sees a plan until it is imported into Resolve, and nothing looks at the result. An
agent working from one prompt needs to watch its own cut and be told what is wrong with it.

- [x] Room in the tool list: the advertised schemas are 105 characters under their 50,000
      budget. Optional top-level parameters are advertised as `anyOf [type, null]` + `default
      null`; advertise the plain type (pydantic still accepts null). Nested models keep theirs
      (`audio_bed: null` means "remove")
- [x] `exporters/preview.py`: render a plan to a small MP4 with ffmpeg alone. Every clip gets
      exactly the frames `fcpxml.layout` gives it (so times in the preview are timeline times,
      and captions fit), PCM audio in the intermediates (AAC padding made a 45-clip preview
      1.6 s too long), fade gaps as black, the audio bed mixed in, sources shown as players show
      them (rotation tag applied) inside the plan's frame. Dissolves are shown as cuts and said
      so. Captions as a subtitle track when the plan's transcripts are known
- [x] `editorial/review.py` (pure): issues from the plan and from the rendered preview, each with
      the clip and the timeline time: plan errors / warnings, flash clips, silence / black /
      frozen stretches (analyze_quality on the preview, mapped to clips), level jumps across
      cuts, captions too fast to read, length differing from the plan, rotated sources
- [x] Tool `render_preview(plan_id, ...)`: background job like transcribe_audio (`status:
      running`, call again), a stable file per plan, result = path + issues + how to look at it
      (grab_frames / read_video take the path)
- [x] Tests: frame-exact length over many short clips, fades, bed, a source without audio, each
      issue kind found on synthetic footage; red without the protection
- [x] Real check: the vlog cuts; read the issues against what is in the footage
- [x] Guide (rough cut), instructions, README, CHANGELOG; full pytest + ruff

## Review

- The test footage says where it is: frame N is grey of brightness 20 + 4N and the sound is one
  click, so a test reads back which source frame every preview frame shows and when the click
  is heard. That is how "frame-exact" is asserted, not by counting frames alone.
- Real check through the tools (10 vlog cuts, 310 clips, 116 real cuts): 552.6 s of preview in
  199 s, all with exactly the plan's frames, captions on every one. Issues: 16 `cut_in_sound`,
  30 `level_jump`, 11 `flash_clip`, 7 `fast_caption`, 8 `rotated_source`; no silence, black or
  frozen stretch. The level jumps were read against one clip's levels and transcript: lines of
  a far speaker (-35 dB) next to the one holding the phone (-21 dB), so they are real, and they
  are what step 4 (loudness per clip) has to even out. The cuts in sound are not confirmed:
  nobody listened.
- `cut_in_sound` is stricter than step 1's `tight`: 16 of 116 cuts against 29 of 38 cut points
  tight on one clip. `tight` says "no pause here", this says "not even a 6 dB dip at the cut".
- Rotation: 8 of the 10 clips are tagged 90 degrees. On the one looked at (IMG_8139) the
  picture is stored upright, so players (and the preview) show it on its side inside a
  landscape frame. Reported, not corrected: the plan's
  frame still comes from the stored size, and what Resolve does with the tag has not been tried
  (needs a test project).
- Every protection removed in turn (27 mutations over preview, review, the tool, probe, jobs
  and the schema change): the tests went red each time.
- Not done: dissolves and fades in the preview (cuts and black gaps), burned-in captions (this
  ffmpeg has no subtitles / drawtext filter), a check that re-transcribes the preview to find
  lost words (tried in step 1 as a measure: too noisy to be a per-cut verdict).

# Captions that follow the cut (one-prompt video, step 2)

Today captions only fit a timeline that plays the transcribed file from its start:
`export_srt` / `add_subtitles` write the source's own times. After a rough cut (segments
picked, reordered, words dropped) every caption is in the wrong place, and the only way out is
to render the cut and transcribe it again.

- [x] A plan remembers the transcript it was cut from (`transcript_ids`, per source file)
- [x] `editorial/captions.py` (pure): each clip takes the transcript words whose middle lies in
      its source range and moves them to the clip's place on the timeline, on the exporter's
      own frame positions (`fcpxml.layout`), so captions match the imported timeline. Words
      become cues: break at the line limit, at sentence ends and at gaps; short cues get a
      minimum time; no overlaps. Transcripts without words fall back to whole segments
- [x] `export_srt(plan_id=...)` and `add_subtitles(plan_id=...)`; extra `transcript_ids` for
      plans built with create_plan. Clips whose source has no transcript are reported, and it
      is an error when no clip has one
- [x] Tests: reorder, drop, fade-in offset, frame positions, segment fallback, missing
      transcripts, edit_plan then export again; red without the mapping
- [x] Real check on the vlog cut: transcribe the rendered cut and compare word times with the
      captions
- [x] Guides (subtitle, rough cut), instructions, README, CHANGELOG; full pytest + ruff

## Review

- Which clip plays a word is decided by the word's middle. Checked against the words the cut
  really kept on the 10 vlog clips: 1,219 of 1,221 right; the other two were Whisper words with
  no length (start = end) stacked 5 ms before a cut. Such a word now goes with its neighbour:
  1,221 of 1,221.
- Real check (9 clips, 311 pieces, 1,217 caption words): the cut audio rendered and transcribed
  again, 940 words paired. Within 0.3 s of where the word is heard: 870 (93%), within 0.5 s: 899
  (96%), median per clip 0.01-0.03 s. At the source's own times: 45 (5%). The pairing itself depends on
  Whisper hearing the same word twice, so the unpaired 277 say nothing either way.
- The first cues were not readable everywhere, which the unit tests had not shown: one caption
  stayed up 20.5 s (slow recitation, no punctuation), 8 of 215 over 7 s, 4 under 0.7 s. Added:
  6 s maximum, a break at a pause once a line is full, a sentence that flashes by shares a cue
  with the next, and a hold for reading speed. After: 0 over 7 s, 1 under 0.7 s (a Whisper
  "subtitles by" hallucination in the last 0.3 s of a clip), cues faster than 20 characters a
  second 57 -> 31.
- Found while rendering a preview of a real cut: Whisper had closed the file with an empty
  17 ms segment, and step 1 made a clip of it (under one frame; `validate_plan` already called
  it an error, so the export would have been refused, but the plan should not contain it).
  `transcript_cut` now leaves such segments out and lists them in the cut report. Test red
  without the fix.
- Every protection removed in turn (13 mutations): the caption tests went red each time.
- Not done: tried on a timeline in Resolve (needs a test project; only the SRT is new). Caption
  starts use Whisper's word times, which are up to ~0.5 s off around pauses; they are clamped to
  their clip but not corrected with the level curve.
- The advertised schemas were 142 characters over the 50,000 budget after the new parameters;
  their descriptions were shortened (49,895 now). The budget is nearly used up: step 6 (schema
  slimming) is due before more parameters.

# Issue #4: the bridge does not run on Resolve 21.1.2 Free

Reported (Mitch, issue #4, macOS Apple Silicon): on 21.1.2 Free the Scripts-menu entry does
nothing, `dofile` is nil and the pasted script stops with "neither io nor ffi". On 21.1.1 Free
the Console `dofile` still worked (PR #3's author). Every place that says "written for 21.1, not
yet tried" now says what was reported, per patch release, and points at 20.3.x.

- [x] `resolve_pilot_status` (manual channel) and `setup_bridge(install)`: on 21.1.2+ Free say the
      bridge cannot start there and what still works; 21.1.0-21.1.1 keep the console_command
      note. Needs the edition (Free vs Studio app bundle) and a patch-level version compare
- [x] `resolve://capabilities` edition note, the `resolve-21-1-free-lua-sandbox` trap, the
      `verified.UNTESTED` note (regenerate the README matrix), README intro, CHANGELOG
- [x] Tests: version compare with patch; status / setup_bridge notes for 21.1.1 vs 21.1.2 Free
      vs 21.1.2 Studio; red without the change
- [x] Full pytest + ruff; fast-forward local main; draft the issue reply (Emir approves posting)

## Review

321 passed, ruff clean. The new status test fails when the 21.1.2 branch is removed (the
install suggestion comes back on 21.1.2 Free). Every 21.1 statement is a user report, not a
maintainer measurement: nobody here has a 21.1 install. Whether pasted Lua (the manual
channel) still works on 21.1.2 Free is unknown, so the notes do not claim it.

# Tried in Resolve: the one-request cut on a real timeline (20.3 Free, project resolve-pilot-test)

The vlog plan (198 clips, 10 phone sources, 6 of them turned) was exported, imported and read
back. What Resolve did, and what follows from it:

- The plan's fps was the first source's *average* rate, 23.9989 (phones record a variable rate).
  Resolve made a 24 fps timeline of it, put the audio on two alternating tracks (99 + 99) and
  left a one-frame hole after clip 137. The same plan at exactly 24: one audio track, 198 of 198
  clips where the plan puts them.
- Resolve shows rotation-tagged clips as players do (the six sideways ones on their side).
- `<adjust-transform rotation scale>` inside an FCPXML clip arrives as RotationAngle / ZoomX /
  ZoomY (135 of 135 clips, values read back), so the file itself can carry a plan's turns.
  Rotation is counter-clockwise; a quarter turn of 16:9 footage on a 16:9 timeline needs 16/9 zoom.
- The plan's captions: 176 of 176 cues landed, none more than a frame (worst 0.020 s) from the file.

- [x] `probe_media`: `fps` is the file's nominal rate when the average is within 5% of it
- [x] `validate_plan`: warn about a frame rate Resolve timelines do not have (older plans)
- [x] FCPXML carries the turns: `Clip.turn_degrees`, `<adjust-transform>`, zoom from the source's
      shown size and the timeline's; `export_fcpxml` no longer asks for a manual step
- [x] `timeline_frames`: the positions' shape in the description (a client dropped the item schema)
- [x] Tests for each, red without the change; a 180° turn and a turned first clip with a music
      bed and fade-in tried in Resolve
- [x] Guides, README, CHANGELOG, the verified matrix; full pytest + ruff; commit

## Review

411 passed (379 before), ruff clean. 15 mutations (the average rate used again, the tolerance, a real
average overruled, a broken rate, the plan warning, usual rates flagged, the turn's direction,
the refit, a half turn, an unknown size, the rotation tag, the bed's place and its loss, the
plan's turns not reaching the exporter): the tests went red each time; one stayed green at
first (no case had a real average next to a different nominal rate) and got its case.

In Resolve 20.3 Free, project resolve-pilot-test, through the product code after the change
(timeline "vlog otomatik 4"): 198 of 198 clips on the plan's frames and source ranges, one
audio track, 135 turned clips with the rotation and zoom read back (97 at 90 / 1.7778, 38 at
-90 / 1.7778), 176 of 176 captions within a frame. Two small timelines ("turn test 1 / 2"):
a 180° turn, dissolves, a fade-in, and a music bed on a turned first clip all arrive.

- The zoom assumes the project fits mismatched clips into the frame (`scaleToFit`, Resolve's
  default and this project's setting); a project set to centre-crop was not tried.
- Looked at one frame of each source in Resolve; nobody watched the timeline play, and
  nobody listened to the cuts there.
- Noticed, not handled: the phone clips are HDR (Rec.2100 HLG) and the project is not colour
  managed, so the picture is pale in Resolve. The preview does not tone-map either.
- `timeline_frames` does not draw the subtitle track.
- Left in the test project: "vlog otomatik 1" (the 23.9989 import with the split audio and
  the hole), "vlog otomatik 2 (24 fps)" (one clip turned by hand), "vlog otomatik 3 (donuk)"
  (the hand-edited FCPXML), "vlog otomatik 4", "turn test 1 / 2". Nothing was deleted.
- The connected MCP server still runs the old code; the new tools were driven from Python
  against the same bridge.

# Phone HDR clips look pale in Resolve: a built-in conversion

Emir's vlog clips are iPhone HDR (HLG, BT.2020). In a Resolve project without colour management
their code values are shown as Rec.709: pale, bright, grey sky. Reference for "how it should
look": Apple's own SDR conversion of the same files (`avconvert`), eight frames of three
sources, five to fit on and three held out. Measured against it (PSNR, same frames):

- as Resolve shows them: 17.3-20.2 dB
- Resolve colour managed (RCM v2, HLG input, Rec.709 out, DaVinci tone mapping): 13.1-13.7 dB,
  brighter still; "Saturation Preserving" gets the colour but not the brightness
- one CDL (slope 0.90, power 1.22, saturation 1.62), applied in Resolve: 28.7-29.7 dB
- undo HLG, BT.2020 -> BT.709, power 0.40, saturation 1.14 (what a LUT can hold): 35.4-39.3 dB

- [x] `luts.hlg_to_rec709_cube()`: the conversion as a .cube, written without numpy
- [x] `apply_lut(lut_path="hlg-to-rec709")`: the built-in LUT, only on clips Resolve itself
      tags Rec.2100 HLG; the others are counted as skipped
- [x] `probe_media` / `scan_folder` say `hdr`; `export_fcpxml` says what to do after the import
- [x] `render_preview` shows HLG sources through the same LUT (ffmpeg `lut3d`), or says it does not
- [x] Guide `resolve-phone-hdr`; one-prompt guide step; README, CHANGELOG, verified matrix
- [x] Tests red without each change; measured in Resolve against Apple's frames; full pytest + ruff

## Review

428 passed (411 before), ruff clean. 32 mutations over the probe, the LUT maths, the cube file, the Lua snippet,
the Studio path, the tool, scan_folder / export_fcpxml and the preview: the tests went red each
time. One stayed green at first (an input clamp nothing could reach); the clamp was removed.

Measured against Apple's SDR conversion of the same eight frames (five fitted, three held out):

| | PSNR |
|---|---|
| Resolve 20.3, unmanaged project, untouched | 17.3-20.2 dB |
| Resolve colour managed, DaVinci tone mapping | 13.1-13.7 dB |
| one CDL through grade_clips, in Resolve | 28.7-29.7 dB |
| the built-in LUT through apply_lut, in Resolve | 36.8-40.7 dB |
| the real preview (ffmpeg lut3d), 9,119 frames, rendered in 369 s | 34.4-37.0 dB |

In Resolve through the tool: "vlog otomatik 4" 198 applied, 0 skipped; "rp cut 1" (ordinary
H.264 clips) 0 applied, 9 skipped, with the note. The first preview chain put the LUT before the
downscale and took 623 s (with tests running beside it); after the downscale a 6 s piece takes
2.1 s instead of 5.8 s.

- One iPhone 14 Pro, daylight. Night footage, other phones and Dolby Vision trims not tried.
- A project that is colour managed would convert twice; the guide says so, the tool does not check.
- HDR10 (PQ) is recognised and reported, not converted.
- The test project's colour settings were changed while trying and put back (read back:
  davinciYRGB, Rec.709 (Scene), no DRT). Every clip of "vlog otomatik 4" now has the LUT on node 1.
- Nobody has watched the corrected preview or timeline play; eight stills were compared and
  three before / after / phone rows looked at.

# What was done by hand around the tools becomes part of the server

Emir, 2026-11-23: "mümkün olduğunca mcp içine dahil ederek onları yap ... insanlar da bizim
kullandığımız gibi kullanabilmeli." Four things in the Resolve trial were done by side routes
(a shell `open`, another tool's AppleScript, raw `run_lua`, a scratch compare script).

- [x] `import_timeline(plan_id=...)`: after the import, read the timeline back and compare it
      with the plan: clip count, every clip's frames, source file and in-point, turns
      (`plan_check`); a live channel only, and the result says so otherwise
- [x] `manage_projects` (list / open / create): open saves the current project first and reads
      the new current project back; a wrong name returns the names there are
- [x] `setup_bridge(action="start")`: start Resolve when it is not running, click the bridge's
      menu entry where the OS lets us, wait for the heartbeat, and say exactly what is left
      for the user when a step could not be done
- [x] Tried in Resolve (test project only; Resolve and the bridge are not closed)
- [x] Tests red without each change; guides, README, CHANGELOG, matrix; full pytest + ruff

## Review

457 passed (428 before), ruff clean. 36 mutations over the plan check, the import read-back, the project
snippet and the start sequence: the tests went red each time (one stayed green at first: no
case had another frame rate with everything else equal; it got one).

In Resolve 20.3 Free, project resolve-pilot-test, through the tools:

- `import_timeline(plan_id)`: the exported cut passes, 198 of 198 ("vlog otomatik 5
  (denetimli)"); the old 23.9989 file comes back `ok: false` with 57 positions and 135 turns
  off ("vlog otomatik 6 (eski kare hizi)").
- `manage_projects`: list; create "resolve-pilot-scratch" (the test project saved first; the
  new one appeared in the list only after it was saved, so create now saves it at once);
  open the test project again (34 timelines, its current timeline kept); opening it twice
  and wrong / taken names answered without switching.
- `setup_bridge(start)`: only the "already running" answer. Starting Resolve and the menu
  click are tested against a simulated machine: Resolve was open and is not closed for a test,
  and this server's Python has no Accessibility permission on this machine (the click that
  started the bridge today went through another app that has it).

- The mock's import now reads the exporter's FCPXML (clips, frames, sources, transforms), so an
  import in the tests is a stand-in for the real one; two older expectations followed (two
  clips coloured, not one).
- During the work Emir updated the installed Resolve to 21.2 (the running one is still 20.3).
  On 21.1.2+ Free the bridge is reported not to start (issue #4); nobody here has run it. The
  end-to-end test no longer depends on which Resolve is installed.
- Left in Resolve: the project "resolve-pilot-scratch" (empty) and two more timelines in the
  test project. Nothing was deleted.

# Resolve 21.2 Free: measured, and a bridge that outlived Resolve

Emir updated to 21.2 and asked to go on there ("Kapatıp aç bridge sorununu da çöz"). Until now
every 21.x statement was a user report (issue #4).

- [x] Quit 20.3 (project saved first), start 21.2 with `setup_bridge(action="start")`
- [x] Measure: does the Scripts-menu bridge start; what the Console's Lua still has
- [x] The bridge stops when its Resolve is gone (found on the way)
- [x] Status, setup_bridge, the trap, README, paste instructions say what was measured
- [x] Tests red without the bridge fix; full pytest + ruff; commit

## Review

460 passed (457 before), ruff clean. Three mutations of the bridge fix red (one test first depended on timing
and stayed green once under load; it now waits for two more heartbeats instead of three seconds).

Measured on Resolve 21.2.0 Free, macOS, a new empty project "resolve-pilot-21":

- Clicking Workspace > Scripts > ResolvePilotBridge starts no `fuscript` process and no heartbeat.
- Console: `print(12345)` runs. nil there: io, ffi, dofile, require, package, os.execute,
  os.remove, os.rename, bmd.readfile, writefile, readdir, createdir, getclipboard, setclipboard,
  executebg. Still there: resolve, fusion, loadstring, os.getenv, bmd.wait, bmd.fileexists,
  bmd.readstring, bmd.writestring.
- The server's own 15-line `dump_project_info` snippet, pasted and entered once, ran as one
  chunk and printed the project's name, frame rate and size: the manual channel works.
- The file, clipboard and process functions were taken out together, which is a decision by
  Blackmagic, not an accident. A channel built from what is left (file-exists probes for input,
  exports for output) would be a way around that decision; it was not built.

Found on the way, on 20.3: the bridge is a separate `fuscript` process. After `resolve:Quit()`
it went on refreshing its heartbeat for minutes with a dead Resolve object, so status said
running and `setup_bridge(start)` answered "already running" with Resolve closed.

- `setup_bridge(start)` for real: started Resolve 21.2 (process up in 0.8 s), then stopped with
  the "cannot start here" explanation. The menu click by the tool is still tests only.
- Opening the 20.3 test project in 21.2 asks to upgrade it for good ("can only be opened using
  DaVinci Resolve 21 or newer"); cancelled. The 20.3 projects are untouched.
- The probing was done by typing into the Console through another app's Accessibility access
  and reading screenshots; twice the user's clipboard text was replaced and put back.
- Not done: a way to run a tool's `lua_code` in the Console for the user (paste, Enter, read
  the Console from a screenshot). It would need Accessibility and Screen Recording for the
  server's Python, takes the keyboard focus, and cannot read results back as data.

---

# Resolve 21.2 Free: live control through the Console window (2026-11-23)

Emir: "sen 21.2'nin bridge'ini hallet" (going back to 20.3 means uninstalling and installing
by hand). The bridge itself cannot exist on 21.2 Free (measured above), and what Blackmagic took
out of the Console's Lua is not put back by a side door. What is still offered to every Free
user is the Console: type Lua at the prompt, read what it prints. The server can do exactly
that for the user.

Measured on 21.2.0 Free before planning (macOS, through Accessibility, no screenshots, no
clipboard):
- The Console window has two text areas. Setting the value of the small one and pressing
  Return runs the text (multi-line too, 150 KB tried); the value of the large one is the
  printed output, read back as text.
- Globals set in one entry are still there in the next, also after the window was closed and
  opened again from Workspace > Console.
- The output keeps the last 131,072 characters; older text goes, and one line longer than
  that is lost entirely. A 130,000 character line came back whole. Text is not interpreted
  (`<b>`, `&amp;`, double spaces, Turkish letters and an emoji came back unchanged).
- Resolve's windows are only visible to Accessibility while Resolve is the front app
  (0 windows in the background), so every exchange brings Resolve to the front.
- `setfenv`, `getfenv`, `loadstring`, `xpcall` exist; `debug` does not.

## Plan

- [x] `bridge.lua` gets a Console mode: the same request handling (print capture, JSON,
      `rp` helpers), answered with `print` instead of a file: `@@rp:<id>:<n>/<parts>:<len>:<chunk>@@`,
      ASCII only, 60,000 characters a part, further parts on request.
- [x] `resolve_pilot/bridge/console.py`: `status()` (macOS, Resolve running, Accessibility) and
      `exec_lua()` with the bridge's result shape: bring Resolve forward, open the Console if
      it is closed, type, press Return only while the Console's input has the focus in the
      front app, read, put the earlier front app back. The helper script is pasted once per
      Resolve session, when the Console answers that it does not know it.
- [x] `control`: a fourth channel `console`, after the bridge and before `manual`; picked by
      `auto` only where the bridge cannot start (Free 21.1.2+), because that is where it was
      measured. `run_lua`, `resolve_pilot_status`, `setup_bridge(start / status)` know it.
- [x] Tests with a simulated Console running the real script under LuaJIT without `io`, `ffi`
      and `debug`; each guard shown red when removed.
- [x] Tried for real on 21.2.0 Free: state, a project and a timeline made by the tools, a
      large answer in parts.
- [x] Docs: README, CHANGELOG, trap, verified ledger, live-control guide, server instructions.

## Review

What a client with only the MCP tools can now do on Resolve 21.2.0 Free (macOS): everything
it could do through the bridge on 20.3, with Resolve coming to the front for about a second
per call. Run for real, through the tools, in the scratch project `resolve-pilot-21`:

| Step | Result |
|---|---|
| `resolve_pilot_status` | `channel: console` |
| `setup_bridge(start)` | `console_ready: true` in 3.4 s, no bridge |
| `import_timeline(plan_id=...)`, the 198-clip cut | 198 of 198 on the plan's frames, 22 s |
| `get_resolve_state(include_clips)` | 198 clips with sources, 1.0 s |
| `apply_lut("hlg-to-rec709")` | 198 applied; the frame from Resolve has normal colours |
| `add_markers`, `add_subtitles` | 2 markers read back (Turkish note intact), 176 captions |
| `timeline_frames` | 3 positions, the same three pictures from Cut, Edit, Color, Media |
| `checkpoint`, `manage_timelines`, `manage_projects`, `open_page`, `run_lua`, `render_status` | ok |

Speed: first call 1.3 s (the helper is typed once), later calls about 0.7 s, a 370 KB answer
3.8 s in seven parts.

Found while trying it for real, and fixed:
- After Resolve changed page, the Console's input refused the focus, so the tool (rightly)
  typed nothing. The window is now raised before the focus is asked for.
- `timeline_frames` from the Deliver page failed for every position on 21.2. The stills are
  taken on Edit now.
- Once, two positions came back as the same picture (the first one's). Not reproduced in 27
  further stills; `timeline_frames` now names such pairs instead of passing them on silently.
- The end-to-end tests start a real server with a hand-made environment. Without
  `RESOLVE_PILOT_CONSOLE=off` in it they would have typed into the maintainer's open Resolve.

Tests: 29 for the Console (the real script under LuaJIT without io, ffi, debug, behind a
window that keeps 131,072 characters and shows output one look late), 4 for `start`; 24
guards removed one at a time, 24 red.

Second pass (Emir: push only when nothing is left). Every other tool that needs Resolve was
run on 21.2.0 Free through the Console, on a small timeline of two generated clips: 24 of 24
steps ok (media import, a timeline from source ranges, clip colour, zoom and opacity read
back, tracks, a title with Turkish letters, a grade, marker list / update / delete, quality
markers, FCPXML and EDL export, a 9:16 copy, ripple delete, checkpoint save / list / restore,
a .drp backup, a 2 s render to 100%, creating a project and opening the first one again).
Looked at: the zoomed and dimmed clip with its title, the desaturated bars, the untouched
clip. Then the server as a process, driven by a real MCP client over stdio: 52 tools, the
channel list with `console`, status, state, `run_lua`, a marker, two frames as images, a
timeline switch, and `resolve://state` answering without touching the Console.

Not done, not verified:
- The Claude app on the maintainer's Mac starts resolve-pilot from a separate install (a
  copy made on 2026-10-15), not from this repository, so the app's own sessions keep the
  old tools until that install is updated. It was left as
  it is: replacing it changes the tools of every open session, which is Emir's call.
- Starting from a closed Resolve on 21.2 (`setup_bridge(start)` launching it and waiting
  for the Console): simulated machine only; Resolve was open and was not closed for it.
- Windows and Linux: no console channel. Another interface language with the Console closed.
- 20.x and Studio: `channel="console"` can be asked for but was never tried there.
- Typing while a tool runs: a key the user presses in Resolve in that second could land in
  the Console's input. The tool cannot prevent it; the guide tells the agent to say so.
- Blackmagic has narrowed Free's scripting with every 21.x release. If a later release takes
  the Console away or closes it to Accessibility, this channel ends with it.

# Console channel in the background, and publishing without tokens (0.3.2)

Emir, after 0.3.1: "do those too" (keeping Resolve in front over a run of calls; PyPI and the
MCP Registry). Then, seeing the hold at work: "it is not nice that it brings the Console to
the front every time, I cannot use the computer meanwhile. Something that works from behind
is enough."

## Plan
- [x] Keep Resolve in front for a few seconds after a call that needed it there; the next
      call starts at once and the app that was in front comes back once
      (`RESOLVE_PILOT_CONSOLE_HOLD`, default 4 s).
- [x] Found while measuring: a Return that never reached the Console. Send Return to
      Resolve's process alone; notice a line that was typed but not run.
- [x] Emir's correction: no front at all. Measure what of the Console can be reached while
      Resolve is in the background, then build on what was measured.
- [x] Talk to Accessibility directly (ctypes, no dependency), keep the Console's input and
      output once found, type and read with Resolve where it is. The old way stays as the
      fallback, and the hold applies only to it.
- [x] Tests, each guard removed once to see the tests go red. Tests can never reach a real
      Resolve through the new way.
- [x] `server.json`, a publish workflow (PyPI Trusted Publishing, MCP Registry through
      GitHub's own proof of the repository), the registry's ownership line in the README, a
      script named like the package, package metadata. Build and check the archives.
- [ ] PyPI: the account owner adds this repository's workflow as a pending publisher (cannot
      be done from here). Then run the workflow on the tag.

## Review

In the background. The summary of 0.3.0 said Resolve's windows are visible to Accessibility
only while Resolve is in front. That was true of System Events' window list and wrong as a
statement about Accessibility. Measured on 21.2.0 Free with another app in front:
- the window list holds the main window only; the Console is a panel that hides while its
  app is in the background;
- Resolve's focused window is still handed out, and it is the Console when the Console was
  used last; its input takes text and its output is read;
- an input and output found once keep answering while the window is hidden;
- when the user last clicked elsewhere in Resolve, raising the Console (an Accessibility
  action on the kept window) gives its input the keyboard focus inside Resolve; setting the
  focus alone does not. The window server lists no Resolve window on screen afterwards;
- a Return sent to Resolve's process id runs the line; the app in front does not change.
Built on that: 30 calls with a median of 0.026 s (first call 0.44 s with the helper), a
6,000-row answer in 0.17 s, three seconds of Lua answered after 2.9 s, a Lua error reported,
no activation and no System Events call, the app in front the same before and after.

The hold (now only for calls that need Resolve in front). Measured before the background way
existed, with the Claude app in front (medians of 8 calls): back to back 1.5 s without the
hold, 0.82 s with it; 2.5 s apart 0.85 s; 6 s apart 1.1 s; 30 calls with mixed pauses 30 of
30, the front changed 10 times instead of 60.

The lost Return. In one of four measured runs of the old way a call waited 30 s and failed
with "did not answer in time". The Console's own text showed why: that request's line was
never run, though the script had reported Return as pressed. The user was at the keyboard
at that moment. What took the key was not found; holding a modifier key was tried and is
not it (Return with Shift, Command, Option or Control all run the line). Two things were
changed instead of guessing further: Return is a key event for Resolve's process id, with no
modifiers; and a line still in the input after three looks and 0.6 s has not run (the
Console empties its input first: checked), so it is typed again once, then the call fails
within seconds, says that nothing ran and takes the line out. Tried with a Return that was
deliberately not sent: answered in 2.3 s, run once.

Publishing. The wheel and the source archive build, pass `twine check --strict`, and the
wheel installed into a clean environment starts under the package's own name (52 tools,
0.3.2). `server.json` validates against the registry's schema (2025-12-11). The workflow has
not run: it cannot before PyPI knows the publisher.

Not done, not verified:
- Nothing is on PyPI or in the MCP Registry yet. The workflow itself is untested.
- The background way was measured on one Mac (macOS 26, Resolve 21.2.0 Free), with Resolve
  on another desktop than the app in front. Not tried: Resolve visible behind another
  window on the same desktop (whether raising the Console inside Resolve shows it there).
- While a call runs the Console has Resolve's keyboard focus. A user editing in Resolve at
  that moment types into the Console; the guide tells the agent to say so.
- A server killed with a signal does not give the front back (only a normal exit does).

# Unreleased — Resolve from the Mac App Store, menus in Spanish

Found while installing the bridge on 20.3.2 Free from the Mac App Store, interface in
Spanish: no version reported, the bridge missing from Workspace > Scripts, and every menu
click by English name failing.

## Plan

- [x] Detection: look in `/Applications/DaVinci Resolve.app` (and Studio) after the
      installer's folder; `installed()` returns `(version, studio, app_store)`, App Store =
      `Contents/_MASReceipt`.
- [x] Status and `setup_bridge`: on the App Store build, say to start the bridge from
      Workspace > Console with `console_command`; `start` does not click the menu there.
- [x] Bundle id `com.blackmagic-design.DaVinciResolveLite` counts as Resolve in front
      (found while implementing: every click stopped at "did not become frontmost").
- [x] Menus in Spanish: `localize_menu_path` for `menu_pick`; the console channel opens
      the Console with either title and says NOCONSOLE when it cannot.
- [x] Tests: installed(), status, start, localization, console opening.
- [x] Docs: traps `mac-app-store-scripts-in-container` and `menus-in-resolves-language`,
      README requirement line, CHANGELOG.
- [x] ruff + pytest.
- [x] Live, on the user's Resolve, without touching clips.

## Review

Version 0.3.3, not "Unreleased": `test_every_place_names_the_same_version` wants the first
CHANGELOG heading to be the package version, as every earlier fix set did.

ruff clean; pytest 425 passed, 133 skipped (the LuaJIT ones: no `luajit` here).

Live on 20.3.2 Free from the Mac App Store, in Spanish, no clip touched:
- `installed()` gives `('20.3.2', False, True)`; `resolve_pilot_status` the version,
  `resolve_app_store: true` and the Console note, no "click Workspace > Scripts".
- `localize_menu_path` against Resolve's real menu bar: Workspace > Console gives
  Área de trabajo > Consola de comandos, and the bridge's menu path is translated too.
- `setup_bridge start` with the bridge stopped: 0.25 s, no click, the `dofile` line in
  `left_for_user` (it used to try a menu item that is not there for 90 s). The bridge
  script was rewritten as 0.3.3.

First try with the screen locked (loginwindow in front, System Events saw no Resolve
window): the console request ended "did not stay in front" after 30 s with nothing typed, as
it would with any version. Unlocked, the same day:
- `menu_pick(["Workspace", "Console"])` with the Console closed opened it (2.3 s).
- Console closed again, then `console.exec_lua`: Resolve came forward, the Console was
  opened through Área de trabajo > Consola de comandos, the answer came in 1.9 s (project,
  timeline, 20.3.2.9); the next call took 0.02 s in the background; Claude back in front.
- The bridge's `dofile` typed through the console channel with Resolve in the background
  started the bridge (0.3.3, heartbeat after 1 s); `resolve_pilot_status` says channel
  bridge, and a read through it answered in 0.17 s. Left running.

Left as it was: the bridge's not-running hint (client.py) still names Workspace > Scripts
first; its second way, the Console, is the one that works on the App Store build.

# 0.4.0 — contributions #8 and #5, Console parking opt-in

Emir (13 Dec): look at what came in, take what fits, push and release; semver.

## Plan

- [x] Read #5, #6, #8 for harm (another session too); nothing harmful: no new dependency,
      no network, no CI change; subprocesses ffmpeg / pgrep / tasklist / lsappinfo only.
- [x] #8 taken whole (fast-forward, author kept).
- [x] #5 merged (authors kept); 10 conflicting files resolved keeping both sides.
      Not taken: claude.md replaced by a pointer (claude.md stays; AGENTS.md, GEMINI.md added).
- [x] #5 + #8 together: Console window title and background opening in Resolve's
      language; App Store id in #5's new code; #5's hidden -1743 reason shown.
- [x] Console parking opt-in (`RESOLVE_PILOT_CONSOLE_WINDOW=hide`), from the live check.
- [x] #6 not in this release: its ffmpeg tools wait up to an hour in the call (#5 moved
      ffmpeg work to background jobs for 60 s client timeouts); move_clips / ripple_shift
      delete and re-append clips, not run live; reset_console clicks a fixed pixel offset.
      Its author offered to rebase.
- [x] Tests, ruff, README matrix; push with github-push; release v0.4.0.

## Review

Other session's runs (each PR alone): main 545, #8 558, #6 567, #5 602 passed.
Merged here: 620 passed before the parking change; four new guards each went red with the
fix taken out (4/4); the keep default test went red with the old default.

Live on 21.2.0 Free (other session, candidate 7fc99fa, read-only, Finder in front):
- parked (then default): 3 get_resolve_state ok, 0.9 / 0.2 / 0.2 s, Finder stayed in front,
  no visible Console, nothing left after a normal exit;
- SIGKILL right after a call while parked: the Console reopened by hand was 66x25 at
  (1670,1088) on a 1710x1112 screen, and the next session's first call timed out; the
  restore to 1400,449 640x508 was cut to 310 wide by macOS;
- keep: call ok, Finder in front, the Console untouched after SIGKILL.
So parking gave nothing visible here and could leave the Console unusable: now opt-in.

Not verified: the Spanish Console's window title (taken from its menu item); #5's tools
on other MCP clients (Codex, Gemini...) beyond its author's report.

# 0.5.0 — audio, YouTube, Windows, PyPI

Emir, after 0.4.0: "3ü okay ama daha fazlası lazım" (yes to #6's good parts, the Spanish
Console check and PyPI; and more). Plan approved as written in plan mode.

## Plan
- [x] Windows: a windows-latest CI job; audit #3 (non-ASCII and relative paths), #4
      (heartbeat PermissionError), #9 (separators and case in relink / subtitles /
      same_path), #11 (bridge.lua reply write). Linux LUT dir (#8) only if documented.
- [x] `export_chapters`: YouTube chapters from timeline markers or a plan (first at 0:00,
      at least 3, each at least 10 s), pure core in editorial/, tested without Resolve.
- [x] `thumbnail_candidates`: the sharpest, best-exposed frame per scene; images or a
      contact sheet; background job for long videos.
- [x] `mix_audio` (idea from #6, arewehuman): speech to -14 LUFS, music ducked under
      speech, a new file, never over the source; a background job, not a blocking call.
- [ ] 0.5.0: full suite, ruff, README matrix, push, all CI green, tag, release.
- [ ] Then, each with Emir: the Spanish Console title (needs a Resolve restart), PyPI
      (after his pending publisher), closing issue #4 (draft first).

## Review

- Windows (a subagent, checked here): audit #3, #4, #9, #11 fixed, each with a test shown
  red without its fix; a windows-latest CI job (no LuaJIT there: bridge tests skip). No
  test was skipped on Windows: the POSIX-only ones were tests, now fixed. Not done: the
  Linux LUT folder (#8), not documented where I could check; `_wfopen` in bridge.lua's
  FFI fallback (21.1.0-21.1.1 Free only).
- ffmpeg/ffprobe output decoded as UTF-8 everywhere (found by the subagent): a test
  decoding as cp1252, the way Windows does, fails without it.
- export_chapters: 10 tests, each rule shown red without it. Live on 21.2.0 Free, Console
  window, test project: five Purple markers -> three chapters, the 5 s-apart and the
  5 s-before-the-end ones dropped and said; 0.27 s; Finder stayed in front; markers removed.
- thumbnail_candidates: on a real iPhone HLG clip (IMG_8061, 4K) brightness came out 2.39
  of 1 -- 10-bit values; fixed by measuring on 8-bit, with a test. Then 38.6 s for the
  clip, two candidates. The score is the whole frame: one candidate had a sharp face
  behind a blurred hand (said in the tool and the guide).
- mix_audio: tests measure the mix's loudness (-14 +-1 LU), the music 6 dB+ lower under
  speech, the loop, no write over a source, no second file on a repeat, the remux. On the
  real clip -16.1 -> -14.3 LUFS, true peak -1.0, `normalization: dynamic` (one gain would
  have passed the peak limit) -- why that field exists.
- Schema guard 50k -> 55k for three new tools (52 tools were 48.9k).

# Next — queued by Emir (2026-12-14)

Emir: "yapılacakların sırasına resolve içinde animasyon üretmeyi ekler misin? bir de
dışarda üretip içeri eklemeyi."

- [x] Animation made inside Resolve: add_title(animation=...) and keyframe_fusion (Text+
  keys render in Free); clip zoom / pan as animate_clip, rendered outside or Resolve's
  Dynamic Zoom, because script-made Fusion keys on video clips do not render (Emir chose
  "Both").
- [x] Animation made outside and brought in: make_overlay (ProRes 4444 with alpha, placed
  on a free track above the edit).
- [x] Console channel, from this round's Spanish check: with Resolve at the Project
  Manager (no project open), manage_projects said "Resolve's windows kept changing" instead
  of "open a project first" (fixed in c4e420f; window title measured in English too); 21.2 Free in Spanish shows Área de trabajo > Consola de
  comandos / Secuencias de comandos, same as 20.3.2.
- [x] Spanish Console on 21.2.0 Free, measured 2026-12-14 (language set in
  config.user.xml, project reopened through AutoReloadPrevProj, both put back from a
  copy afterwards): the Console window is untitled (AXFloatingWindow, two text areas),
  as in English; the console channel ran Lua in 0.78 s with Claude left in front.

## Animation: live measurements on 21.2.0 Free, console channel (2026-12-14)

Scratch timelines "anim ölçüm", "anim ölçüm 2/3/4" in resolve-pilot-21, test clip made with
ffmpeg testsrc2; delete them when the animation work is done.

- Text+ keyframes work: `AddModifier("Size", "BezierSpline")` + `SetInput("Size", v, frame)`,
  read back with the spline's `GetKeyFrames()`; timeline_frames shows the title growing.
  A Transform added inside a Text+ comp (flip, move) renders too.
- Trap: `AddModifier` also puts a key at the comp's current time (a key at 48 appeared with
  the playhead 2 s into the clip). `comp:BezierSpline()` + `spline:SetKeyFrames(keys, true)`
  writes exactly the keys given.
- Video clips: Fusion edits made by script do NOT reach the picture. Tried: `AddFusionComp()`
  on the clip, `CreateFusionClip({item})` (its comp appears only after the Fusion page was
  visited), and editing `fusion.CurrentComp` while on the Fusion page. In each the comp holds
  MediaIn -> Transform -> MediaOut with keys that read back, but timeline_frames and a real
  H.264 render show the clip untouched (a flip did not show either).
- Fusion's Loader in a Fusion Composition does not open movie files (length 0), so a
  composition cannot stand in for the clip.
- Edit page Dynamic Zoom works: `SetProperty("DynamicZoomEnabled", true)` and
  `DynamicZoomEase` (0 linear); the default move is 1.25x to 1.0x (zoom out). Its rectangles
  are not scriptable.
- make_overlay with place: ProRes 4444 arrives with its alpha (see verified.py).
- Text+ inputs measured for add_title's animation: Opacity1 (fade), Center through an XYPath
  (its X / Y splines), Size, and End (Write On End) for a typewriter; Turkish letters write
  on correctly. Spline handles are relative ({dt, dvalue}); Opacity1 clamps at 1.
- Dynamic Zoom's DynamicZoomEase takes 0-3 and reads back, but the picture moved alike for
  all four (stills at 0/25/50/75/100 %): only on / off is offered.
- GetLeftOffset counts timeline frames, also for a 30 fps source on a 24 fps timeline (the
  first frame matched the source at 2.0 s with GetLeftOffset 48). Resolve shows iPhone
  clips tagged -180 / -90 upright, as ffmpeg does, so a rendered move lines up with them.

## Review: 0.6.0 (2026-12-14)

- New tools: make_overlay, animate_clip, keyframe_fusion (58 in all); add_title gained
  animation. Schema guard raised 55k -> 62k for them.
- Every new test was shown red without the code it guards (overlays 5, add_title 4,
  clip_move 6, keyframe_fusion 5); two guards that no test could turn red were dropped or
  given a test (the colour-tag flags: tags ride along with the frames; ease_in_out).
- Live on 21.2.0 Free through the Console, seen with timeline_frames: a Turkish lower third
  with alpha on a 4K timeline; slide_up / pop / typewriter titles; a push in on an iPhone
  HLG clip tagged -180; Dynamic Zoom; Size and Center keys on a Text+.
- The scratch timelines and pool items of the measurements were deleted afterwards; the
  project is back to its 6 timelines and 20 pool items.

# 0.7.0: installed templates, their text, and newer edit calls (2026-12-22)

Approved by Emir. Resolve goes to 21.2.2 Free (he installs it); live checks run there, in
the project "resolve-pilot-21" only. Library and preferences backed up first.

- [x] Back up the project library and config.user.xml (identical copies, 2026-12-22).
- [x] Merge #9 (insert_fusion_template) and #10 (inspect_fusion), Mintimate's authorship kept.
- [x] #9: no scratch timeline or empty track left behind; similar names for a wrong name.
- [x] #9: fractional rates: an emptied copy of the edit is the temporary timeline (29.97 run live).
- [x] #10: key times in seconds too; comp_index in keyframe_fusion; no spline nodes in the
      list; a test that proves nothing in the project changed.
- [x] Both: ledger entries from our own run; tool counts in README and examples.
- [x] list_fusion_templates: offline, from Templates.drfx and the user's folders, with the
      inputs that hold the text.
- [x] set_fusion_inputs: text, numbers, points on a title / template, read back. In Resolve a
      group's Input1 takes text, and writing to a Follower keeps the letter animation.
- [x] Measure on 21.2.2: Console channel, DecomposeInPlace, SetEnd, group text inputs, Fusion
      keys on a video clip, AddTransition, SetSpeed, SetFades, AddEffect, SetPosition,
      MoveItems, RippleDeleteSilence. What Free refuses becomes a trap, not a tool.
- [x] Depending on that: set_transition, clip_effects, move_clips, speed and fades in
      set_clip_properties, add_title(editable), animate_clip(mode="fusion"). No remove_silence:
      RippleDeleteSilence deletes the whole clip on Free, so it is a trap.
- [x] Registry, guide, CHANGELOG, full suite (also without ffmpeg), ruff.
- [ ] Ask Emir before the push; then CI, tag, release, PyPI. Drafts to Mintimate and #6.

## Review
- 65 tools. 805 tests pass (728 and 77 skipped without ffmpeg); 77 guards were removed one at a
  time and each turned a test red.
- Seen in Deliver renders: templates with Turkish text, Dip To Color, Push, Glitch, Cross Dissolve,
  a zoom keyed on a clip and on a phone clip, an editable title whose words were changed.
- The live run found what the mock could not: two groups in one template, and a second set of keys
  losing its first one (in 0.6.0's keyframe_fusion too). Both fixed, and the mock now does the same.
- Not run: Studio-only effects on Free (watermark or dialog), 23.976 fps, Windows.

# mix_audio: music dropping out with ffmpeg 6 (2026-12-30)

- [x] Reproduce with ffmpeg 6.1.1: in a 12 s mix the music is gone from about 9 s on.
- [x] Resample to 48 kHz after each dynamic loudnorm that feeds the mix.
- [x] The test checks the music in every pause; a CI job runs the suite with ffmpeg 6.

## Review
- Only ducking was affected: with `ducking="off"` the music was level before the fix too.
- Checked at 12, 30 and 61 s, with looped and longer songs, 44.1 and 48 kHz, all three duckings.

# Colour tools: versions, groups, nodes, saving a grade (2026-12-30)

- [x] Four tools with an `action` instead of a dozen: grade_versions, color_groups, color_nodes,
      save_grade (gallery still, .drx, LUT).
- [x] Names and nodes are checked on every clip before the first change; results are read back.
- [x] Mock, tests, color-grade guide, README, NOT_YET entries.
- [ ] Run live on Free: does a new version start from the grade shown; does ExportStills need the
      gallery open; does a node switch show in a frame; does an exported LUT go back on.
