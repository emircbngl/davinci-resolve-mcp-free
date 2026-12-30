---
name: resolve-subtitle
description: Generate subtitles for a video — transcribe locally with Whisper, write a properly wrapped SRT (optionally translated), and get it onto a Resolve subtitle track. Use for any "add captions" / "burn subtitles" / "subtitle this in Turkish" / "highlight each word" request.
---

# resolve-subtitle

Transcribes a video and produces an SRT ready for Resolve's subtitle track.

## When to use

- "Add subtitles / captions to this video"
- "Burn-in subtitles for social media"
- "I need an SRT for my talk"
- "Translate this video to English subtitles"

## Workflow

1. **`probe_media`** — confirm the duration and that `audio_codec` is not null.
2. **Pick a model** (`model` parameter): `large-v3-turbo` (default, best speed/quality), `large-v3` (slightly better, slower), `small` / `tiny` (quick preview).
3. **`transcribe_audio(path, language=...)`** — pass `language` when the user names it ("Turkish subtitles" → `"tr"`). On `status: "running"`, call again with the same arguments.
4. **Write the SRT** with `export_srt(transcript_id=..., max_chars_per_line=42, max_lines=2)`.
   - Vertical / social video: `max_chars_per_line=32`.
   - Default output: next to the source as `<name>.<language>.srt`.
5. **Translation**: `translate_captions(language="en", transcript_id=...)` lists numbered captions with the characters that can be read in their time. Translate them (whole sentences, divided over the same numbers) and send them with `translate_captions(draft_id=..., lines=[{index, text}, ...])`, in several calls for a long video. The SRT is written on the original times once none is missing; `too_fast` names lines to shorten. An existing file is never replaced unless you pass `overwrite=true`: ask the user first, it may be their own subtitles.
6. **Into Resolve**: `add_subtitles(srt_path=...)` (or `transcript_id=...`) puts the captions on the current timeline's subtitle track at the SRT's own times and reads them back; it refuses to stack on existing captions unless `replace=true`. The SRT times count from the timeline start, so a transcript's own times are right only when the timeline plays the transcribed source from its start. Without the bridge or Studio: tell the user to drag the `.srt` onto the timeline, or File › Import › Subtitle. Styling: Inspector › Captions.
7. **Captions for a rough cut**: pass the plan, `export_srt(plan_id=...)` or `add_subtitles(plan_id=...)`. Every caption moves with the clip it is spoken in (kept segments, new order, dropped words, fades), on the frame positions `export_fcpxml` writes. A plan from `plan_from_transcript` knows its transcript; for a plan from `create_plan` / `plan_from_scenes` add `transcript_ids=[...]` (one per transcribed source). After `edit_plan`, export again. Read `warnings`: clips whose source has no transcript get no captions, and a transcript without word timings can only move whole segments. The captions describe the plan: if you changed the timeline in Resolve afterwards (`append_clips`, `remove_clips`), bring the plan in step first.
   - Translating a cut: `translate_captions(language=..., plan_id=...)` in the same way. If the plan is edited afterwards, start again.

## Word-by-word captions (Shorts / Reels style)

`make_word_captions(plan_id=...)` (or `transcript_id=...` for an uncut source) draws captions whose spoken word is highlighted, as a video with alpha. Resolve's subtitle track cannot style a single word, so use this only when the user wants that look, and leave the subtitle track empty.

1. The transcript needs word timings (`transcribe_audio` records them unless `word_timestamps=false`).
2. Fix the text first: the words are drawn into the picture and cannot be edited in Resolve.
3. Try the look on a short plan. `style="box"` puts the word on a box, `max_words=1` shows one word at a time, `uppercase=true` for capitals, `position` and `size` for the place. Look with `grab_frames(path, at_seconds=[...])`.
4. `place={"start_seconds": 0}` lays it on the current timeline at the point where the plan starts, on a free track above V1. Then check a few spoken moments with `timeline_frames`.
5. It takes about as long as the video plays and about 200 MB a minute at 1080p. On `status: "running"` call again with the same arguments. After `edit_plan`, make it again and remove the old one.

## Quality rules

- At most 2 lines per cue; `export_srt` wraps lines and splits long cues, giving each part time proportional to its text.
- Cues between ~1 and 7 s read best; the result reports `average_cue_seconds` and `longest_cue_seconds` — if the longest is over 7 s, pass a smaller `max_chars_per_line`.
- Whisper sometimes drops end punctuation; fix it when translating or tidying.

## Example

User: *"Add Turkish subtitles to `~/Footage/talk.mp4`."*

1. `probe_media` → 22 min, has audio.
2. `transcribe_audio(path, language="tr")` → `status: running` → call again → 318 segments.
3. `export_srt(transcript_id, max_chars_per_line=42)` → `~/Footage/talk.tr.srt`, 401 cues, average 3.1 s.
4. `add_subtitles(srt_path="~/Footage/talk.tr.srt")` → 401 captions on the subtitle track, read back OK.

User: *"Cut the best four minutes of the interview and caption it."* After the rough cut is imported (see the rough cut guide): `add_subtitles(plan_id="p-…")` → captions timed to the cut, read back OK.

## Burning in

- In Resolve: put the SRT on a subtitle track, style it, and in Deliver › Subtitle Settings choose "Burn into video".
- Without Resolve: `ffmpeg -i talk.mp4 -vf subtitles=talk.tr.srt out.mp4`.

## Failure modes

- `audio_codec: null` → there is nothing to transcribe; tell the user.
- "No Whisper engine installed" → in the resolve-pilot checkout: `pip install -e '.[transcribe]'` on Apple Silicon, `pip install -e '.[transcribe-cpu]'` on Windows/Linux/Intel.
- Over an hour of audio → ask before starting and quote the expected time.
