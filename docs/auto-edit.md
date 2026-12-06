# Auto Edit (自動編集)

Sequence ▸ Auto Edit… turns your own footage into an edited sequence: the clips go in shooting
order, the pauses are cut, captions, a colour look, transitions and background music are added,
and a vertical short and a cover image can be made in the same step. It is not generative video:
nothing is invented, and the result is ordinary timeline data (clips, effects, keyframes, caption
tracks) that you can keep editing by hand, or that an agent keeps editing over MCP. One undo
removes it all.

Engine: `crates/engine/src/auto_edit.rs`. Dialog: `crates/ui-egui/src/panels/menu_dialogs.rs`.

## Commands

| command | menu | what it does |
|---|---|---|
| `sequence.autoEdit` | Sequence ▸ Auto Edit… | the whole pipeline, one undo step ("Auto Edit") |
| `sequence.autoEditStyles` | — | the styles and their settings |
| `media.captureTimes` | — | when each clip was shot |
| `sequence.makeCover` | Sequence ▸ Make Cover Image… | the most striking frame (or `time`) with an optional `title`, as a PNG |
| `sequence.zoomJumpCuts` | Sequence ▸ Zoom Jump Cuts… | every other piece of a jump-cut run pushed in (`zoom`, default 110 %) |
| `sequence.autoChapters` | Markers ▸ Add Chapters Automatically… | chapter markers where the footage changes, with the YouTube chapter list |
| `sequence.makeHighlight` | Sequence ▸ Make Highlight Short… | the liveliest `seconds` (15–180) as a sequence of its own, vertical by default |

`crates/engine/src/highlights.rs` holds the last three.

## Pipeline

`sequence.autoEdit {media?, items?, order, style, …}`; every step can be turned off, and a step
that cannot run is listed in `skipped` while the rest still happens.

1. **Assemble** — `media` (file paths, imported) and/or `items` (project items), in `order`:
   `captured` (default), `name` or `given`. Shooting time comes from the file: the QuickTime
   `com.apple.quicktime.creationdate` key (phones), `©day`, the `mvhd` creation time, Matroska
   `DateUTC` (`filmcraft_codecs::capture`), else the file's modified date. Clips go one after the
   other on V1/A1 of a new sequence sized like the first clip.
2. **Transcribe** (`transcribe`, `language`) — `transcript.generate` when a speech model is
   installed and the clips have no transcript yet. Styles that cut tightly also drop filler words.
3. **Cut pauses** (`removeSilence`, `thresholdDb`, `minSeconds`, `keepSeconds`) —
   `sequence.removeSilence` with the style's values: jump cuts on frame boundaries. Clips without
   sound (footage shot muted, stills, titles) are picture, not pauses, and stay whole.
4. **Captions** (`captions`) — from the words that are left (`transcript.createCaptions`), styled
   for the style (size scales with the frame).
5. **Transitions** (`transitions`) — the style's transition only where one source clip meets the
   next, never on the jump cuts inside a clip.
   **Jump-cut zoom** (`zoomCuts`: `true`, `false` or a scale in %) — the talk (110 %), gaming
   (115 %), variety (120 %) and unboxing (108 %) styles push every other piece of a run of jump
   cuts in, towards a point a little above the centre, so the cut reads as a change of framing.
   Animated scales are left alone; travel and cooking keep the framing.
6. **Look** (`look`: `true`, `false` or a Lumetri preset name) — the style's Lumetri preset on every
   video clip.
7. **Music** (`music`: a file or a folder; `musicLufs`, `duck`, `beatSync`) — from a folder, the first
   file whose name holds one of the style's keywords (else the first). On its own audio track for
   the whole sequence: remixed to the length (Clip ▸ Remix) when possible, else trimmed or looped;
   faded out over 1.5 s. The voice clips become Essential Sound *Dialogue* at −16 LUFS, the music
   *Music* at the style's level, ducked under the voice. The travel style moves the cuts between
   clips onto the beat.
8. **Narration** (`narration`, `voice`) — text read by the TTS engine (`tts.synthesize`) at the start.
   **Chapters** (`chapters`: `true` or a text file path) — `sequence.autoChapters`: chapter
   markers where one source clip ends and the next begins, at least 10 s apart; one long take gets
   about one chapter per two minutes at the nearest cut. Titles are the first words heard there,
   else the clip name. The YouTube list ("0:00 …") is in the result and in the file.
   **Highlight short** (`highlight`: `true` for 45 s, or 15–180 seconds) — `sequence.makeHighlight`:
   each half second is scored for loudness, words spoken and how much the picture changes; the best
   stretch, its ends moved to the nearest cut, becomes a copy of the edit with the rest
   ripple-deleted, then a vertical short of it (the `vertical` shape, else 9:16). `highlight` in the
   result names it; the full edit is open again afterwards.
9. **Short video** (`vertical`: `"9:16"`, `"1:1"`, `"4:5"`) — `sequence.makeShort` without removing
   silence again: a nested, subject-following vertical version with its own captions. It is the
   open sequence afterwards (`output` in the result).
10. **Cover** (`cover`: `true` or a PNG path; `coverTitle`) — `sequence.makeCover` on the open
    sequence. With `true` the PNG goes beside the project (`project`), else beside the first clip,
    named after the sequence (`… cover.png`).

`project: "path.fcproj"` saves the project afterwards.

## Styles

| id | name | cuts | captions | transition | look | music |
|---|---|---|---|---|---|---|
| `talk` | Talk / Vlog (default) | pauses ≥ 0.5 s | white, outline | Cross Dissolve 8 f | — | −30 LUFS |
| `game` | Gaming | ≥ 0.35 s, tight | big yellow | Glitch 8 f | Boost Vibrance | −32 LUFS |
| `variety` | Variety | ≥ 0.3 s, tightest | largest, pink outline | Dip to White 6 f | Boost Vibrance | −28 LUFS |
| `cooking` | Cooking | ≥ 0.8 s, keeps cooking sounds | on a box | Cross Dissolve 12 f | Golden Dusk | −30 LUFS |
| `travel` | Travel | ≥ 1.2 s only | white, thin outline | Film Dissolve 18 f | Teal Shadows, Warm Skin | −22 LUFS, cuts on the beat |
| `unboxing` | Unboxing / Review | ≥ 0.5 s | white, outline | Blur Dissolve 10 f | Protect Highlights | −30 LUFS |

`sequence.autoEditStyles` returns the exact values.

## Cover image

`sequence.makeCover {path?, time?|seconds?, title?, titleSize=120, candidates=12}` looks at
`candidates` frames spread over the middle 80 % of the sequence and keeps the one with the most
contrast, colour and detail (dark, washed-out and flat frames score low). With `title`, a bold
white outlined text graphic is put over the frame only for the picture; the sequence is left as it
was.

## Driving it from an agent

The MCP servers (`filmcraft` bridge, `filmcraft-headless`) expose every command, so an agent
(Claude Code, Codex…) can say for example:

```json
{"command": "sequence.autoEdit", "params": {
  "media": ["D:/trip/IMG_0412.MOV", "D:/trip/IMG_0415.MOV"],
  "style": "travel", "music": "D:/music", "vertical": "9:16",
  "cover": "D:/trip/cover.png", "coverTitle": "京都 2 日目", "project": "D:/trip/trip.fcproj"
}}
```

then inspect the result (`sequence.inspect`, `render_frame`) and refine it with ordinary commands
(trim a clip, change a caption, swap the look). Headless exports also save the project next to
the video ([agent_project](../crates/engine/src/agent_project.rs)), so the user can open it in the
desktop app and fine-tune it.

## Limits

- The pipeline runs synchronously; transcription of long footage takes a while.
- Shooting order needs a date in the file or a meaningful file date; copies that lost both sort by name.
- Captions need a transcript (a local Whisper model, or `transcript.set` from an agent).
- Narration needs a running TTS engine (see [text-to-speech.md](text-to-speech.md)).
- The styles are this project's own settings, not copies of any other product's presets.
