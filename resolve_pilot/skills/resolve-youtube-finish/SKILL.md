---
name: resolve-youtube-finish
description: Finish an edited video for YouTube or Shorts — clean and even the sound, duck the music, write the chapter list, pick thumbnail frames, make a vertical version, render and check the file. Use for "make it ready for YouTube", "add chapters", "fix the audio levels", "remove the noise", "find a thumbnail", "make a Short".
---

# resolve-youtube-finish

The last steps after the cut: sound, chapters, thumbnail, render, check.

## When to use

- "Make this ready for YouTube"
- "The voice is too quiet / the music drowns it out"
- "Write the chapters for the description"
- "Find me a good thumbnail frame"

## Workflow

1. **Sound** — `mix_audio(path, music_path=..., out_path=...)`.
   - Sound recorded on a separate device? `sync_audio(video_path, audio_path)` first, before the cut. Noise or hum? `clean_audio(path, hum_hz=50)`, then mix the result. Have the user listen to it.
   - Speech goes to -14 LUFS (YouTube's level; `target_lufs=-16` for podcasts). With a song, the music sits `music_level_db` below the speech and is pressed down while someone speaks (`ducking`: light / normal / strong / off). A song shorter than the talk is looped.
   - The result is a new 48 kHz WAV. With `with_video=true` you get the video back with the new sound and the picture copied as it was. The sources are never written over.
   - Read `loudness_lufs` and `normalization`. `dynamic` means one gain could not reach the target without passing the -1 dB true peak, so the result was evened out dynamically. That is fine for speech; say so if the user asked for an untouched dynamic range.
   - On `status: "running"`, call again with the same arguments.
   - In Resolve: `import_media(paths=[...])`. Then put the WAV on its own track and mute the original sound (`set_tracks`), or edit with the remuxed video.
2. **Chapters** — mark the chapter starts on the timeline with `add_markers` (the marker's name is the title). Then call `export_chapters(marker_color=..., duration_seconds=...)`.
   - Take `duration_seconds` from `get_resolve_state` so the last chapter is checked too.
   - From a plan: name the clips that start a chapter (`edit_plan` update `name=`), then `export_chapters(plan_id=...)`.
   - YouTube shows chapters only if the first is at 0:00, there are at least 3 and each lasts 10 s or more. `changes` lists what was repaired (an Intro added at 0:00, chapters too close together dropped). `problems` lists what the user has to decide (`valid: false`). Give the user `text` to paste as it is.
3. **Thumbnail** — `thumbnail_candidates(path, count=6)` returns each scene's sharpest, best-exposed frame, best first, as a contact sheet.
   - The score measures the whole frame. A sharp face behind a blurred hand can still rank high, so look at the candidates before recommending one.
   - Get the chosen frame at full size with `grab_frames(path, at_seconds=[t], width=1920, keep_files=true)`.
4. **Render** — Use `queue_render(preset="YouTube - 1080p", start=true)`. Keep the returned `job_id` even if starting fails. Poll `render_status(job_id=...)` and check `succeeded`. Without an ID, `done` only indicates that the queue is idle. For Shorts and Instagram too: `render_versions(start=true)` queues 16:9, 9:16 and 1:1 in one call; the crops are centred, so look at them first when the subject is off-centre.
5. **Check** — `check_delivery(path, target="youtube")` on the rendered file. `problems` have to be fixed before uploading; tell the user about `warnings` and let them decide.
6. **A Short from it** — `fill_frame(path, start_seconds=..., end_seconds=...)` gives a 1080x1920 MP4 with the whole picture over a blurred copy. For `mode="crop"`, look with `grab_frames` first and set `position` so the person stays in. Then `check_delivery(..., target="shorts")`. For several, with captions, follow the resolve-shorts guide.

## Example

User: *"My vlog is cut. Make the sound right with this song under it, and give me chapters."*

1. `mix_audio("~/Vlog/cut.mov", music_path="~/Music/bed.mp3", with_video=true, out_path="~/Vlog/cut_mix.mov")` → `loudness_lufs: -14.0`.
2. `get_resolve_state()` → the timeline lasts 612 s. Then `export_chapters(duration_seconds=612)` → `0:00 Intro`, `1:05 Market`, `4:40 Dinner`.
3. `thumbnail_candidates("~/Vlog/cut_mix.mov")` → look at the contact sheet, and offer frames #1 and #3.
