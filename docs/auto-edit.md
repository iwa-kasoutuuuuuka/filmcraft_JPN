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
| `sequence.makeHighlights` | Sequence ▸ Make Several Shorts… | the `count` (1–10) liveliest parts that do not overlap, each a sequence (and short) of its own, numbered in video order |
| `sequence.addHook` | Sequence ▸ Add Opening Hook… | a copy of the liveliest `seconds` (2–15, not from the first tenth) at the very start; everything else moves later |
| `sequence.addBroll` | Sequence ▸ Add B-roll Automatically… | cutaways (`items`, `media` or a `folder`) on a free video track: where the file name is said, the rest about `every` seconds |
| `sequence.addReactions` | Sequence ▸ Add Reaction Effects… | at each shout / laugh / exclamation: a sound effect on an audio track, a Motion scale punch-in on the V1 clip and an emphasized caption (`sfx`, `zoom`, `zoomScale`, `emphasis`, `minGapSeconds`, `max`, `words`, `sfxFolder`, `dir`, `sfxDb`) |
| `sequence.makeThumbnails` | Sequence ▸ Make Thumbnail Candidates… | the `count` (1–6) most striking frames that are not near each other, as PNGs with an optional big `title` |
| `captions.styleBySpeaker` | Sequence ▸ Transcript ▸ Caption Colours by Speaker… | each speaker's captions in their own colour (`colors`) and, with two speakers, left and right (`sides`) |
| `captions.translate` | Sequence ▸ Transcript ▸ Translate Captions… | a caption track (`track`) translated into `language` as a new track named after the language ("English", "中文", "한국어"), same timings and style, no word timings; one undo step ("Translate Captions") |
| `captions.translationSource` | — | the blocks of a track (`index`, `start`, `end`, `text`) for an agent to translate |
| `captions.exportAll` | Sequence ▸ Transcript ▸ Export All Captions… | one `<sequence>.<lang>.srt` (or `.vtt`) per caption track in `dir` |
| `export.forPlatforms` | File ▸ Export ▸ Export for Platforms… | one MP4 per `targets` entry (`youtube`, `shorts`, `tiktok`, `instagramReels`, `instagramFeed`, `x`; default YouTube and Shorts), named `<name> - <Platform>.mp4` in `dir` (beside the project, else beside the first clip), queued as jobs (`wait: true` runs them now) |
| `sequence.writeDescription` | Sequence ▸ Write Video Description… | a UTF-8 text file (`path`; default `<sequence> description.txt`) with the title, a summary, the chapters, the music credits and hashtags |
| `sequence.addEndScreen` | Sequence ▸ Add End Screen | an end screen: `seconds` (5–20, default 10) after the end (or the last `seconds` with `extend: false`) with a blurred freeze of the last frame (`background` `blur`, `dark` or `color` + `color`), rounded placeholder boxes "次の動画" / "再生リスト" (`layout` `twoVideos`, `oneVideo`, `videoAndPlaylist`), a "チャンネル登録" circle (`subscribe`), the `title` on top, all fading in over 0.5 s; the music is lengthened under it; one undo step ("Add End Screen") |
| `autoEdit.presets.list` / `.save` / `.delete` / `.rename` / `.export` / `.import` | (the Auto Edit dialog) | your saved Auto Edit settings ("my settings"): `save {name, params}`, `delete {name}`, `rename {name, newName}`, `export {path, names?}`, `import {path}` |

`crates/engine/src/highlights.rs` holds the jump-cut zoom, chapters, highlights and the hook;
`crates/engine/src/finishing.rs` the B-roll, thumbnails and captions by speaker;
`crates/engine/src/reactions.rs` (and `reactions_sfx.rs`, the generated sounds) the reaction effects.
`crates/engine/src/publish.rs` the export per platform and the description;
`crates/engine/src/end_screen.rs` the end screen; `crates/engine/src/auto_edit_presets.rs` the saved settings.

### Export for Platforms

| target | shape | size | preset | loudness |
|---|---|---|---|---|
| `youtube` | 16:9 | 1920×1080 | YouTube 1080p Full HD | −14 LUFS, −1 dBTP (`streaming`) |
| `shorts` | 9:16 | 1080×1920 | YouTube Shorts 1080×1920 | −14 LUFS |
| `tiktok` | 9:16 | 1080×1920 | TikTok 1080×1920 | −14 LUFS |
| `instagramReels` | 9:16 | 1080×1920 | Instagram Reels 1080×1920 | −14 LUFS |
| `instagramFeed` | 4:5 | 1080×1350 | Instagram Feed Portrait 1080×1350 | −14 LUFS |
| `x` | 16:9 | 1920×1080 | X (Twitter) 1920×1080 | −14 LUFS |

Parameters: `targets`, `sequence` (default: the open one; exported for the 16:9 targets),
`shortSequence` (exported for the 9:16 targets; without it one vertical version is made from
`sequence` with `sequence.makeShort`, `removeSilence: false`, once for all vertical targets, and
one 4:5 version for the Instagram feed; they are ordinary sequences, one undo step), `dir`, `name`,
`thumbnails` (default true: three candidates for the YouTube target), `wait`, and `scale`
(0.05–1, default 1: smaller files for a quick check). The result lists `files` (target, path, size,
job, resolved settings, `error`), `jobs`, the `sequences` made and `thumbnails`.

### Video description

`sequence.writeDescription` `{path?, title?, chapters=true, credits=true, summary=true,
hashtags=true, maxSummary=5}` writes, in this order: the title (default the sequence name); a
summary of up to `maxSummary` lines; the chapters as `0:00 Title` lines (the chapter markers
there are; made with `sequence.autoChapters` when there are none); the music credits; hashtags.

- The summary is an extractive selection, not generated text: sentences of the transcript (ended
  by `。！？.!?`, a pause of a second or 40 words) score the occurrences of each distinct content
  word they have that occurs more than once, over the square root of their length; the best are
  listed in the order they are said. Content words come from a small tokenizer: runs of letters
  (3+, lower case), kanji (2+) and katakana (2+); hiragana (particles, endings) and punctuation
  separate them; Japanese and English stop-word lists apply.
- Credits: audio-only files on the audio tracks whose name looks like music (`bgm`, `music`,
  `曲`…) or that have an attribution beside them, and clips typed Music in Essential Sound: the
  file name, then the text of `<file>.attribution` (or `<file stem>.attribution` / `.txt`).
- Hashtags: the 3–5 most frequent content words (of the title and chapters without a transcript).
- Headings are Japanese (チャプター, 使用音源) when the transcript is mostly Japanese.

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
   **Retakes** (`retakes`; on for the talk, gaming, variety and unboxing styles, off for cooking
   and travel) — right after transcription `transcript.removeRepeats` cuts abandoned takes: a
   phrase said again ("the the plan"), a sentence started, dropped and restarted ("今日は、えーと、
   今日は京都に…"), and a fragment that is the start of the next phrase ("今日は" then
   "今日は京都に"; Japanese has no spaces, so words are compared by normalised spelling). The last
   take stays. Without a transcript it is listed in `skipped`.
   **Several cameras** (`multicam: true`) — the media are simultaneous angles of ONE recording
   (the order given is the camera order, camera 1 first): they are synced by audio, else by
   timecode (`multicamSync`: `auto`, `audio`, `timecode` or `in`), made into one multi-camera clip
   (`clip.createMulticam`) in a new sequence, and the first camera with audio is transcribed for
   it. `multicam.autoSwitch` then cuts the angles: `multicamBy: "audio"` by each camera's own
   microphone, `"speaker"` by the transcript's speakers for cameras that share one microphone
   (the first speaker is camera 1, and so on; `speakers: {"name": camera}` overrides;
   `wideCamera` shows when both talk or nobody does), `"auto"` (default) by speaker when the
   transcript has two or more speakers, else by audio. The rest of the pipeline (retakes, pauses,
   captions, …) runs on that clip. `multicam.autoSwitch {by: "speaker"}` also works on its own on
   a multi-camera clip whose cameras have a transcript.
3. **Cut pauses** (`removeSilence`, `thresholdDb`, `minSeconds`, `keepSeconds`) —
   `sequence.removeSilence` with the style's values: jump cuts on frame boundaries. Clips without
   sound (footage shot muted, stills, titles) are picture, not pauses, and stay whole.
4. **Captions** (`captions`) — from the words that are left (`transcript.createCaptions`), styled
   for the style (size scales with the frame). **Karaoke** (`karaoke`; on for the gaming, variety
   and unboxing styles): each caption keeps when its words are spoken, and the word being spoken
   is drawn in the highlight colour (`captions.setStyle {karaoke, highlightColor}`). With two or
   more speakers in the transcript (`speakerCaptions`, default on), each speaker's captions get
   their own colour and the first two their own side (`captions.styleBySpeaker`).
   **Translated captions** (`translate`: a language code or a list, `"en"` or `["en", "ko"]`,
   at most 8) — `captions.translate` for each language right after the captions: a new caption
   track per language with the captions' timings and style, lines re-broken for the language.
   The engine is the one chosen in Settings ▸ Media Analysis ▸ Caption translation (or
   `translateEngine`, `translateUrl`, `translateModel`); for an agent that translates itself,
   `translateLines: {"en": ["line per caption block", …]}` (the blocks are
   `captions.translationSource`). With no engine, or a server that cannot be reached, the language
   is listed in `skipped` and the rest still happens.
5. **Transitions** (`transitions`) — the style's transition only where one source clip meets the
   next, never on the jump cuts inside a clip.
   **Jump-cut zoom** (`zoomCuts`: `true`, `false` or a scale in %) — the talk (110 %), gaming
   (115 %), variety (120 %) and unboxing (108 %) styles push every other piece of a run of jump
   cuts in, towards a point a little above the centre, so the cut reads as a change of framing.
   Animated scales are left alone; travel and cooking keep the framing.
   **Opening hook** (`hook`: `true` for 5 s, or 2–15 seconds) — `sequence.addHook`: the liveliest
   stretch after the first tenth, its ends on cuts, is copied (picture, sound, captions) to the very
   start and everything else moves later; a chapter marker at 0:00 stays there.
   **B-roll** (`broll`: a folder, a file or a list of files) — `sequence.addBroll`: cutaways of
   3 s from the middle of each clip, picture only, on the lowest empty video track above V1 (a new
   one when needed). A clip whose file name has a word that is said in the transcript goes where it
   is first said (`sunset.mov` at "sunset", `東京タワー.mov` at "東京 / タワー"); camera prefixes
   and numbers in names (`DJI_0042`, `IMG_`) are ignored. The others fill free places about every
   15 s, never in the first 2 s or the last second.
   **Reactions** (`reactions`: `true`, `false` or an object of the `sequence.addReactions`
   parameters; on by default in the game and variety styles; `sfxFolder`) — runs after the
   captions exist and before the music: *moments* are found where the mix jumps well above its
   running median (a shout, a laugh: at least 2.5 times it and about −26 dBFS) and where the
   transcript has an exclamation or laughter (笑, www, ｗ, すごい, やばい, えっ, まじ, うそ, おお,
   やった, wow, what, no way, lol, haha, yes, or any word ending in `!` / `！`; the lists are the
   consts `LAUGH_WORDS`, `SURPRISE_WORDS`, `CHEER_WORDS`, and `words` adds more). A word and a
   burst within a second are one, stronger moment; moments are at least `minGapSeconds` (4) apart
   and at most `max` (one per 20 s, up to 100), the strongest kept. For each moment: **`sfx`** a
   short sound on its own audio track, 12 dB down (`sfxDb`): from `sfxFolder` the file whose name
   has a keyword of the kind (laugh / 笑, pop, whoosh, ding, boing, drum), else round-robin;
   without a folder, original sounds (pop, whoosh, ding, boing, bass drop) made in code, written
   as 48 kHz WAVE files into `dir`, else `reaction_sfx` beside the project, else the temp folder,
   and reused from there; **`zoom`** Motion scale keyframes up to `zoomScale` % (115) in about
   0.15 s, held 0.45 s, back in 0.15 s (clips with an animated scale are skipped); **`emphasis`**
   the caption showing at the moment is flagged (`Caption.emphasis`) and drawn 1.25 times bigger in
   the track's highlight colour, popping in. The result lists the moments (seconds, kind, word)
   and what was added. One undo step, "Add Reaction Effects".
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
   **Several shorts** (`shorts`: `true` for 3, or 1–10) — `sequence.makeHighlights`: the same
   scoring, the best windows that do not overlap (of the `highlight` length, else 45 s), each a
   short of its own; `shorts` in the result lists them.
9. **Short video** (`vertical`: `"9:16"`, `"1:1"`, `"4:5"`) — `sequence.makeShort` without removing
   silence again: a nested, subject-following vertical version with its own captions. It is the
   open sequence afterwards (`output` in the result).
10. **Cover** (`cover`: `true` or a PNG path; `coverTitle`) — `sequence.makeCover` on the open
    sequence. With `true` the PNG goes beside the project (`project`), else beside the first clip,
    named after the sequence (`… cover.png`).
11. **Thumbnail candidates** (`thumbnails`: `true` for 3, or 1–6) — `sequence.makeThumbnails`:
    24 frames over the middle 90 % are scored like the cover; the best that are at least
    1 / (3 × `count`) of the length apart are exported as `… thumbnail 1.png`, `… 2.png`… in the cover's
    folder, with `coverTitle` in big yellow outlined letters (`titleColor`).

12. **Description** (`description`: `true` or a text path) — `sequence.writeDescription` on the
    main sequence; `true` writes `<name> description.txt` beside the project, else the first clip.
13. **Export** (`export`: `true` = `["youtube","shorts"]`, or a list of targets) —
    `export.forPlatforms` at the very end, after the cover and thumbnails, from the main
    sequence; with `vertical: "9:16"` the vertical version made in step 9 is the one exported for
    the 9:16 targets. The files are queued as jobs (see `export` in the result).

`project: "path.fcproj"` saves the project afterwards.

### End screen

`endScreen: true` (or an object with the `sequence.addEndScreen` parameters, e.g. `{"seconds": 12,
"layout": "oneVideo"}`) adds the end screen after the edit, after the colour look (so the
graphics are not graded) and before the music, so the music covers it. The boxes are placeholders
where the platform puts its end-screen elements: they are drawn as graphic layers (no pictures),
sized and placed relative to the frame (elements in the lower two thirds and away from the
edges; a 9:16 frame stacks them), so 4K and HD look the same. The dialog has a check box "終了画面を追加".

### Saved settings ("my settings")

The Auto Edit dialog has a drop-down of saved settings at the top: choosing one loads its values
into the fields; "Save Settings…" (設定を保存…) stores the current fields under the name in the
"Setting name" box; "Delete" (削除) removes the chosen one. Through the commands:
`autoEdit.presets.save {name, params}` keeps only the known Auto Edit parameters (not `media`,
`items`, `project` or `preset`: those belong to one video), at most 64 KiB each, 200 settings,
names of 1–80 characters; a setting of the same name is replaced. `sequence.autoEdit {preset: "name", …}`
takes the setting as its defaults and the parameters given with it win; an unknown name is an error.
They persist in `<data dir>/auto-edit-presets.json`
(`{"format": "filmcraft.auto-edit-presets", "version": 1, "presets": [{"name", "params"}]}`), and
`.export` / `.import` move them between machines.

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
outlined text graphic (white, or `titleColor`) is put over the frame only for the picture; the
sequence is left as it was.

## Translated captions

`captions.translate {track?, language, engine?, lines?, url?, model?, source?, name?, wrap?, maxChars?}`
makes a new caption track from an existing one (the first when `track` is not given):

| `engine` | translations come from |
|---|---|
| `agent` (the default when `lines` is given) | `lines`: one string per caption block, in order. `captions.translationSource` lists the blocks; a different count is an error |
| `libretranslate` | a LibreTranslate server, `POST {url}/translate {q, source, target, format:"text"}` (default `http://127.0.0.1:5000`) |
| `ollama`, `openai` | an OpenAI-compatible chat endpoint, `POST {url}/v1/chat/completions` (Ollama `http://127.0.0.1:11434`, others such as LM Studio `http://127.0.0.1:1234`), with `model` |
| `http` | whichever of the three Settings ▸ Media Analysis ▸ Caption translation chose |
| `speech` | the speech model's own audio-to-English translation (`language: "en"` only) |

The servers are plain `http://` ones on this computer or network. Several blocks go in one request
(at most 20 lines, 4000 characters) as numbered lines; the numbered answer is parsed back, an extra
line is ignored and a line the model left out is asked for once more. If a server cannot be
reached, answers an error or leaves lines untranslated, the command fails with a message that
names the server and the project is not changed.

The new track is called after the language (`en` English, `zh-Hans` 中文, `zh-Hant` 繁體中文, `ko`
한국어, `es`, `fr`, `de`, `pt`, `id`, `th`, `vi`; any other BCP-47 tag works), carries it as its
`language`, has the source's timings, speakers and style, and no word timings (so it is never
karaoke). `wrap: true` re-breaks each caption's lines for the language at `maxChars` columns
(default 42; a Japanese, Chinese or Korean character is two). The engine reaches servers through
`Session::http_json` (`translate::HttpJson`), which tests and hosts can replace.

`captions.exportAll {dir, format: "srt" | "vtt"}` writes `<sequence>.<language>.srt` for every
caption track that has captions (a second track of the same language gets `-2`), for uploading
subtitles in several languages.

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
- Captions need a transcript (a local Whisper model, or `transcript.set` from an agent); karaoke
  needs word timings, so captions imported from SRT/VTT files or typed by hand are not lit, and a
  caption whose text is edited afterwards stops lighting up rather than lighting the wrong word.
- Highlights, shorts and the hook are picked from loudness, talk and picture change, not from what
  is being said; check them, and move the in and out points if the moment is elsewhere.
- Reaction moments come from loudness and from the words in the transcript; a laugh without a
  word for it is only found when it is loud. Without a transcript only loud bursts count.
- B-roll matching is by file name only; nothing looks at what is in the pictures.
- Narration needs a running TTS engine (see [text-to-speech.md](text-to-speech.md)).
- The styles are this project's own settings, not copies of any other product's presets.
