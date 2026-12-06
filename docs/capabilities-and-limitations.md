# Resolve 21.2.1 Free: capabilities and limitations

The live measurements below were made on macOS with Resolve 21.2.1.7 Free, through its Console. Tests on earlier versions do not establish that every feature works on this version. Accessibility permission is needed for the console channel, and Screen Recording permission for screenshots.

## Works (tested)

- Console connection, version, project listing and state of an empty scratch project.
- Importing locally generated dialogue and ducked music WAVs and blurred PNG and MP4 backgrounds into a scratch media pool.
- A synthetic video with a scripted Fusion Blur, animated from sharp to blurred, appeared correctly in a short H.264 render; a static Blur also appeared in a still export. This does not establish that every Fusion composition, image, effect or keyframe renders correctly.
- Local ffmpeg tools measure loudness and prepare dialogue, ducked music and blurred backgrounds without Resolve. Review the outputs before using them.

## Available but not tested on 21.2.1 Free

Most Resolve editing tools were tested on 21.2.0 Free but have not been individually rerun on 21.2.1: clip append and removal, titles and subtitles, markers, tracks, clip properties, grades, timeline import and export, checkpoints and format versions. Transcription, scene and beat detection, planning, and offline preview are available locally; their use in a complete 21.2.1 workflow is not verified. The per-tool live ledger in `resolve://capabilities` lists the precise scope.

## Limitations and workarounds

- **Resolve API limit — file bridge:** 21.2.1 Free's Console lacks the file access used by the bridge. On macOS use the console channel; on other systems paste the generated Lua manually.
- **Resolve API limit — audio volume and Fairlight processing:** clip Volume read and write returned false; track faders and dynamics are not exposed by the tested API. Adjust them in Fairlight or the Inspector, or prepare a local WAV with ffmpeg. Whole-file dialogue processing does not distinguish speakers.
- **Resolve API limit — moving clips (`move_clips`, `ripple_shift`):** moving existing timeline clips in place is not supported by the API. `move_clips` and `ripple_shift` re-lay media-backed clips (delete + append at the new position) after saving a checkpoint timeline, carrying over readable properties (zoom, pan, crop, opacity, clip colour, enabled), while grades, OFX, transitions, volume and keyframes are lost. They return a dry-run report by default (acting only when `confirm=true`) and refuse tracks holding titles or generators unless `skip_titles_and_generators=true`. Both are covered by mock-Resolve tests and still need a live 21.2.1 timeline test.
- **Partial — duplicate titles and generators (`duplicate_title`):** `duplicate_title` duplicates an existing Text+ title (building a compound clip on a scratch timeline like `add_title`) or reuses an existing compound-clip title onto a free track above V1. It is covered by mock-Resolve tests and still needs a live 21.2.1 timeline test. Solid Color and other generators still cannot be duplicated by script.
- **Not built — overlay transitions:** `add_transitions` was not built because live testing whether Resolve 21.2.1 Free keeps a Cross Dissolve on imported FCPXML overlay clips was blocked in this environment (`osascript` `-1743` System Events authorization). Until verified by a hand test in Resolve, add dissolves manually (e.g. `Cmd+T`).
- **Not built — Power Bin access:** import file-backed assets into an ordinary bin or drag Power Bin items manually.
- **Console access:** the console must be reachable and may need Resolve brought to the front. If it stops responding, use `reset_console` to reopen and clear it, or reopen Workspace > Console manually and check Accessibility and Automation permissions. A failed read-only request can be retried once after a reset; an edit is never retried automatically because it may already have run. The reset action is covered by tests but still needs a live permission-enabled check on 21.2.1.
- **Resolve API limit — Deliver settings:** the API exposes no `GetRenderSettings`. In a scratch 21.2.1 project, saving and reloading a temporary preset did not restore the 1920×1080 size after changing it to 640×360. `queue_render` resets size and frame rate to the timeline and restores the previous format and codec when Resolve makes those readable; its result reports what happened, and this is not a restoration of all prior Deliver settings. Inspect Deliver before a final export. A normal queued job stays in the queue; `cleanup_after_render=true` waits for the started job and removes only that job after it completes. `render_preview` in this repository is an offline ffmpeg preview and does not alter Deliver.
- **Not built — speaker-specific levelling:** whole-file loudness normalisation and compression cannot separate voices in a mixed recording; adjust sections manually in Fairlight.
- **Permissions:** if screenshots fail, grant Screen Recording access to the process hosting resolve-pilot and restart it; Accessibility is required for console and UI automation.

## Fixed in 0.4.0

Local audio preparation and loudness measurement, local blurred backgrounds, and track-aware append with an optional adjacent-clip gap adjustment are available. These additions have automated tests; the append changes require a live 21.2.1 timeline test before relying on them for an edit. Console reset and read-only retry are available, with live permission-enabled verification still needed. Render cleanup can reset to timeline dimensions, but cannot restore all prior Deliver settings.
