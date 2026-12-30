---
name: resolve-shorts
description: Turn a long video into vertical Shorts / Reels / TikToks with captions — find the stretches that stand on their own, cut each into a plan, watch it, then finish it 9:16 in DaVinci Resolve Free or Studio. Use for "make Shorts from this", "clips for Reels", "highlights for TikTok" requests.
---

# resolve-shorts

One long talk, podcast or stream in; several captioned vertical videos out.

## Workflow

1. **`transcribe_audio(path, language=...)`**: on `status: "running"` call again with the same arguments. Keep word timings on (the default). `read_video(transcript_id=...)` shows speech next to the picture when what is on screen matters.
2. **`find_shorts(transcript_id)`** lists candidates: whole sentences, 15 to 60 s, none overlapping. Set `min_seconds` / `max_seconds` for other lengths.
3. **Judge the texts yourself.** The score reads only the shape of the speech (a question or number up front, a pause at the end, no "but" or "it" at the start). It does not know what is interesting. For each one ask:
   - Does the first sentence make a stranger stay? If the hook comes a sentence later, start there.
   - Is it clear without the rest of the talk? Who is "he", what is "that"?
   - Does it end on the point, and not on the way to the next one?
   A stretch the list does not have is fine: find it in the transcript and pass its words.
4. **`find_shorts(transcript_id, make=[{"from_word": "12.0", "to_word": "15.7", "title": "Why screws fail"}])`**: one plan per Short. Pauses over half a second are shortened (`max_pause_seconds`). `scan_speech(transcript_id)` gives fillers and repeats for `drop_words`.
5. **`render_preview(plan_id)`** and read `issues`. `cut_report.tight` cuts had no pause to sit in. Change details with `edit_plan`. Show the user the previews before going on.
6. **Finish them**, one of two ways.

### Finished files, without Resolve

`make_shorts(plan_ids=[...])` makes all of them in one call: 1080x1920, captions that light up word by word, -14 LUFS, and `check_delivery` on each. Use it when nobody needs to edit the Shorts by hand. It works in every edition and on every system.

- `mode="blur"` (default) keeps the whole picture. For `mode="crop"`, look with `grab_frames` first and set `position` so the speaker stays in; Shorts that need another position go in a call of their own.
- `music_path` lays a song under them, quieter while someone speaks.
- Look at each file with `read_video(path)` before calling it done: is the speaker in, do the captions cover a face?

When the user is in a hurry, `make_shorts(transcript_id=..., make=[...])` skips steps 4 and 5.

### In Resolve, to edit further

One Short at a time:

1. `export_fcpxml(plan_id)`, then `import_timeline(path, plan_id=...)`; stop if `plan_check.ok` is false.
2. `make_format_version(aspect="9:16")`: a vertical copy, cropped to the middle. Look with `timeline_frames`; if the speaker is not in the middle, move the picture with `set_clip_properties` (Pan).
3. Captions, on the vertical copy: `make_word_captions(plan_id=..., place={"start_seconds": 0})` lights up each word. For captions the user can edit in Resolve, `add_subtitles(plan_id=..., max_chars_per_line=32)`. Not both.
4. `render_versions(aspects=["timeline"], start=true)` renders the open timeline as it is. Then `render_status(job_id=...)` and `check_delivery(path, target="shorts")`.

To keep the whole picture and not crop it, make the plan with `aspect="9:16"` and leave out `make_format_version`: the picture then sits inside the vertical frame, with bars above and below.

## More from the same talk

- **Another language**: `translate_captions(language="en", plan_id=...)`, translate the numbered lines, send them back with the `draft_id`, then `add_subtitles(srt_path=...)`.
- **B-roll**: `suggest_broll(plan_id)` names the places, jump cuts first. Choose footage by looking at it (`scene_frames`), or by what is said in it (`search_transcripts`), and lay it over with `append_clips` on track 2, `media="video"`.
- **Several recordings**: `scan_folder(folder, transcribe=true)`, then `search_transcripts(["topic", "synonym"], folder=...)` finds every place a topic comes up; `plan_from_transcript` with `append_to` joins them into one Short.
