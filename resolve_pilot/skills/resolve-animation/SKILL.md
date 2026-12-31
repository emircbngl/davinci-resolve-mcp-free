---
name: resolve-animation
description: Add motion to an edit — Resolve's own title templates with your text, titles that fade, rise, pop or type on, a slow zoom or pan across a clip, animated lower thirds, counters and progress bars, keyframes on a title's size or position. Use for "animate this title", "Ken Burns", "zoom in slowly", "add a lower third", "make the number count up".
---

# resolve-animation

Motion made inside Resolve (titles, Fusion keyframes) and made outside it and laid over the edit (graphics with alpha, rendered zoom / pan moves). Every tool reads back what Resolve stored. Always look at the result with `timeline_frames` at the start, middle and end of the move.

## When to use

- "Animate the title", "make it type on", "let it pop in"
- "Slowly zoom in on this shot", "Ken Burns on the photos", "pan across"
- "Put a name strap / lower third on the speaker"
- "Count up to 2,500 km", "show a progress bar"
- "Make this title grow / move from here to there"

## What works in Resolve Free (measured on 21.2.0 and 21.2.2)

- Text+ keyframes reach the picture: `add_title(animation=...)` and `keyframe_fusion` use them.
- Fusion keyframes made by script on a **video clip** render from 21.2.2 on (`animate_clip`, mode `fusion`). Before that they read back but never reach the picture: use mode `render` (drawn outside, any version) or Resolve's own Dynamic Zoom (mode `dynamic_zoom`, a fixed move).
- The words of a title can be changed afterwards when it is one item: a template, a Text+, or `add_title(editable=true)` (21.2.1+). `add_title`'s usual compound titles open up from 21.2.2 on.

## Installed Fusion templates (Resolve 21.2.1+)

Resolve ships over a hundred animated title designs. Pick, place, then put your words in:

1. `list_fusion_templates(query="lower third")` → names, and for each the inputs that hold its text (`text_inputs`, with the sample text). `kind="generator"` for backgrounds. Works while Resolve is closed.
2. `insert_fusion_template(template_name="Digital Glitch Lower Third", kind="title", start_seconds=2, duration_seconds=4)` → `track`, `index`, `fusion_tool`, `text_inputs`. Confirm `ok` and `native`. A wrong name comes back with `similar`.
3. `set_fusion_inputs(track=2, index=0, inputs=[{"input": "Input1", "text": "Ayşe Yılmaz"}, {"input": "Input21", "text": "Rehber"}])`. Sizes and colours are numbers (`value`), positions are `point`. `refused` means nothing was written; `previous` holds the old values.
4. `timeline_frames` at the start, middle and end: many designs are cut for short words, so check that the text fits, and look for a missing font.

A failed insert takes itself back. Only when `check_before_retry` is set, inspect that track first and keep the scratch timeline it names.

## Workflow

1. **Animated title** — `add_title(text, start_seconds, duration_seconds, animation=...)`.
   - `fade`, `slide_up` (rises 8 % of the frame into `position`), `pop` (grows to `size` with a little overshoot), `typewriter` (letter by letter; its length follows the text).
   - It always leaves with a fade. `animation_seconds` sets both lengths (default 0.5 s); on a short title the way in and the way out share the length.
   - `animation.keys` lists the keys Resolve stored, in seconds from the title's start.
   - `editable=true` (21.2.1+) makes it one item of any length instead of a compound clip, so `set_fusion_inputs` and `keyframe_fusion` reach it later.
2. **Graphic made outside** — `make_overlay(kind=..., place={"start_seconds": t})`.
   - `lower_third` (text + subtitle, slides in from the left), `counter` (`start_value` → `end_value`, `prefix`, `suffix`, `decimals`), `progress_bar`, `text_pop`.
   - It is a ProRes 4444 .mov with alpha; with `place` its size and fps follow the timeline and it lands on a free track above V1. Without `place` you get the file only: `append_clips` with `track` and `record_seconds`.
   - Text is drawn with a bold system font, Turkish and other Latin letters included; for CJK pass `font_path`.
   - Captions that light up each spoken word: `make_word_captions`, see the subtitle guide.
3. **Zoom / pan on a clip** — `animate_clip(index, track=1, zoom_from=1, zoom_to=1.3, center_from=[x, y], center_to=[x, y], easing="ease_in_out")`.
   - `center` is the point of the picture kept mid-frame, origin bottom-left. The window never leaves the frame, so a centre near the edge is held back.
   - `mode="fusion"` (21.2.2+) keys the move on the clip itself: no extra file or track, nothing to render first, sharp at the clip's own resolution. A second call changes the move, `remove=true` takes it off. Prefer it when the version allows.
   - `mode="render"` (the default) works on every version. It renders the clip's own source range (10-bit, HLG / PQ tags kept, sideways-tagged phone clips upright) and lays it on a free track over the clip. The clip stays underneath; undo with `remove_clips` on that track. Sound stays on the original clip.
   - `warnings` names Inspector settings of the clip (zoom, position, crop, flip) that the file leaves out.
   - `mode="dynamic_zoom"` switches Resolve's Dynamic Zoom on (`remove=true` switches it off): a fixed slow move from 1.25x out to the full frame. Its direction and ease cannot be set by script.
4. **Keyframes on any title input** — `keyframe_fusion(index, input, keys=[{"seconds": 0, "value": 0.05}, {"seconds": 2, "value": 0.2}])`.
   - First call `inspect_fusion(index=0, track=2)` on the actual clip. Pass its exact `fusion_tool` name to inspect the inputs, using `next_offset` to page. Inspect groups before their internal Text+ nodes. Select by ID when labels repeat.
   - Confirm the same clip and one composition. Use `include_values=true` only when you need the existing value. Preserve connected, expression-driven, keyed or unknown inputs. A static control still needs the right type and range.
   - For a Text+, a template, an `add_title(editable=true)` title or a Fusion Composition on the timeline. Point inputs such as `Center` take `point: [x, y]`.
   - Useful inputs: `Size`, `Center`, `Opacity1`, `End` (Write On), `Angle`. A wrong name comes back with `similar` and the keyable `inputs`.
   - From 21.2.2 on also for `add_title`'s compound titles made of one piece, and for a video clip that has a composition. Before that both are refused.

## Example

User: *"Put a name strap on Ayşe at 0:12, zoom in slowly on the market shot, and let the title at the start type on."*

1. `add_title("Kapadokya'da bir gün", start_seconds=0, duration_seconds=4, animation="typewriter")` → `animation.keys.End` from 0 to 1.
2. `make_overlay(kind="lower_third", text="Ayşe Yılmaz", subtitle="Rehber", duration_seconds=5, place={"start_seconds": 12})` → placed on V2.
3. `get_resolve_state(include_clips=true)` → the market shot is clip 7 on V1. `animate_clip(index=7, zoom_to=1.25, center_to=[0.6, 0.55])` → placed on V3 over it.
4. `timeline_frames(positions=[{"seconds": 0.5}, {"seconds": 3}, {"seconds": 12.3}, {"seconds": 14}])` → look before telling the user it is done.
