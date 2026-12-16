# Text-to-speech and voice cloning

`speech.synthesize` turns lines of text into WAV files and media items, in a cloned voice when
given a reference recording. The built-in route is [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS)
(Apache-2.0, ten languages including Japanese), run as an **external Python process** by the
helper in [`tools/qwen3-tts/`](../tools/qwen3-tts/README.md). FilmCraft stays pure Rust: nothing
of it is linked or shipped, and without Python the command fails with the path it looked at while
everything else keeps working. The companion of [transcripts](transcripts.md) (speech-to-text): a
spoken line transcribed with Whisper gets word times for captions and lip sync.

The use it was built for is the novel / game-script-to-anime pipeline in
[novel-to-anime.md](novel-to-anime.md): lines that have no recording are spoken in the voice of
the lines that do.

## Which route

The same commands also speak through a local **AivisSpeech** or **VOICEVOX** app (the engines
[narration](narration.md) uses), picked with `engine`:

| | Qwen3-TTS (`engine: "qwen3"`, the default) | AivisSpeech / VOICEVOX (`engine: "aivisspeech"` / `"voicevox"`) |
|---|---|---|
| Voice | a clone of a reference recording (`refAudio` + `refText`), or a preset `speaker` with an `instruct` direction | an installed voice by name: `speaker` = `"Speaker/Style"` (or a style id); none: Settings ▸ Narration ▸ Default voice, else the engine's first voice |
| What runs | the helper script in an external Python (`tools/qwen3-tts/`; a GPU helps) | the app's own engine over HTTP on this machine (start the app first) |
| Address | `python` / `script` params | `url`, else Settings ▸ Narration (`narration.aivisspeechUrl`, `narration.voicevoxUrl`; 127.0.0.1:10101 / :50021) |
| Languages | ten, Japanese and English among them | Japanese |
| Credits | none recorded (the model's licence asks for none; a cloned voice needs its speaker's consent) | every item made remembers its voice's credit (`Narration Credit` / `Narration Voice`), so `tts.credits`, `tts.addCreditRoll` and `tts.exportCredits` cover it ([voice-terms.md](voice-terms.md)) |
| Commands | `speech.synthesize`, `script.synthesize`, `anime.run` | the same with `engine`, plus `tts.synthesize` (narration placed on the timeline with captions, levels and ducking; [narration.md](narration.md)) |

In a [script](script.md) each character's `voice` can name its own `engine`, so one story can mix
a cloned voice with an AivisSpeech or VOICEVOX character; characters without one (and the
narrator) use the command's `engine`.

## Commands

| Command | What it does |
|---|---|
| `speech.synthesize` | `engine` (`qwen3` default, `aivisspeech`, `voicevox`) and `url` pick the route (above). Speak `lines` (`[{id?, text, refAudio?, refText?, speaker?, instruct?, language?}]`) or one `text`. Each line becomes `<out>/<id>.wav` (`out` defaults to `<data dir>/tts`; ids are reduced to file-name-safe characters) and, unless `import: false`, a media item (in `bin`). `refAudio` / `refText` / `speaker` / `instruct` / `language` on the call are the defaults for every line. `model`, `device` (`cuda:0`, `cpu`), `python`, `script` pick the model and the interpreter. With a local engine, `speaker` (or `voice`) is `"Speaker/Style"`, and `speed` / `pitch` / `intonation` / `volume` shape every line. With Qwen3-TTS, `seed` (an integer) makes a take repeatable; `takes` (1–8) makes that many takes of each line with the seeds `seed`, `seed + 1`, … and keeps the one that looks least broken: its length nearest the takes' median (a runaway loop or a line cut short is far from it) and the least long silence inside. The choice uses no model, so it catches broken takes, not a wrong reading or a flat delivery; listen, or run a reading check, for those. Returns `engine`, `lines` (`id`, `path`, `seconds`, `sampleRate`, `item`, and a local engine's `credit`), `failed` (`id`, `error`), `credits` and `creditText`; one undo step. The call blocks until the script is done, like `transcript.generate`. |
| `speech.synthesizer` | What would speak: `installed` (a host-provided synthesizer), else the `python` and `script` found, `scriptFound`, `out`, and the script's `--probe` report (`torch`, `cuda`, `gpu`, `qwenTts`, `error`), summarised as `ok`. With `engine: "aivisspeech"` / `"voicevox"`: its `url`, `ok`, and `version` or the `error` ("AivisSpeech is not running at … — start the AivisSpeech app"). |

Example (CLI, control channel or MCP):

```json
{"command": "speech.synthesize", "params": {
  "lines": [
    {"id": "s03-012", "text": "そんなはずはない。", "refAudio": "C:/game/voice/marina_0007.wav", "refText": "待って、まだ話は終わってない。"},
    {"id": "s03-013", "text": "……わかった。", "refAudio": "C:/game/voice/kojiro_0031.wav", "refText": "俺に任せろ。"}
  ],
  "language": "Japanese", "out": "C:/anime/tts"
}}
```

## Voices

A voice is a reference recording and its transcript:

- `refAudio`: a few seconds of clean speech by the speaker (no music, no other voices; a game's
  voice files are ideal). Voice prompts are computed once per file, so a long batch in one voice
  costs one prompt.
- `refText`: what is said in the recording. Without it only the speaker embedding is used
  (`x_vector_only_mode`), which clones less well.
- `speaker` (without a recording): one of the CustomVoice model's preset voices. `Ono_Anna` is
  the Japanese one; `Ryan` / `Aiden` English, `Vivian` / `Serena` / `Uncle_Fu` / `Dylan` / `Eric`
  Chinese, `Sohee` Korean (`python filmcraft_tts.py --list-speakers` asks the model). `instruct`
  is a free-text direction for a preset voice ("怒った声で", "whispering, tired").
- Nothing: the preset for the line's language (Ono_Anna for Japanese).
- `design` (script only, for now): a description of a voice that does not exist ("40代の男性警備員、
  低く落ち着いた声"), spoken by the VoiceDesign model. There is no Japanese male preset, so this is
  how a male extra gets a voice. A designed voice drifts a little from line to line, so make it
  **once** and clone it: speak one calm sentence with `--design`, then give that WAV and its text
  as the character's `refAudio` / `refText` ("design, then clone"; the Qwen3-TTS README's own
  recipe). The script stays on the Base model for every other line, and nothing in FilmCraft has
  to know the voice was made up.

Cloning uses the Base model (`Qwen/Qwen3-TTS-12Hz-1.7B-Base`), presets the CustomVoice model
(`Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice`, `--custom-model`), designed voices the VoiceDesign model
(`Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign`, `--design-model`); each loads once, on first use, so a
batch that mixes them costs one model load each (about 3.4 GB each on disk).

Emotion follows the reference: a calm reference gives calm lines. For a scene with shouting or
crying, pick a reference line in that register. A script can do this per line: a character's
`voice.styles` holds a reference per label (`怒り`, `静か`, …) and a line whose `instruct` starts with
a label is cloned from that reference ([script.md](script.md), "Voice styles"). Measured on 20 lines
of the EVE trial, per-label references made angry and quiet lines differ 1.5–2 times more in pitch and
loudness than one calm reference, with no loss in reading accuracy ([eve-burst-tts-quality.md](knowhow/eve-burst-tts-quality.md) §10).

Cloning reproduces a real person's voice. Use reference audio only with the consent of the
speaker and the rights holder of the recording, and keep what you make within what that consent
covers; the model's licence grants no rights in the voices you feed it.

## Finding the script

In order: the command's `python` / `script` params; the `FILMCRAFT_TTS_PYTHON` /
`FILMCRAFT_TTS_SCRIPT` environment variables; `tools/qwen3-tts/filmcraft_tts.py` next to the
executable (and up to three directories above it, so a `target/<profile>/` build finds the source
tree), in the current directory, and in the source tree the engine was built from. The interpreter
defaults to `python` on the PATH; a virtual environment's `python.exe` is the usual value. The
script runs as `python -X utf8 -I script.py`: UTF-8 mode is asked for on the command line because
`-I` (isolated: no site customisation, no current-directory imports, no user site-packages, so a
`pip install --user` is invisible; install into the interpreter or a venv) makes Python ignore
`PYTHONUTF8`, and a Japanese Windows console would otherwise garble ids and paths. A script that
prints nothing for an hour is stopped (a stalled download, a hung GPU); a line the script never
reports counts as failed.

## The protocol

The script reads a JSON Lines job file (`--jobs`) and writes one JSON object per line on stdout:
`{"progress", "status"}`, `{"id", "out", "sampleRate", "seconds", "ok": true}`, `{"id", "error"}`
and a final `{"done": true, "ok", "failed"}`. The Rust side (`filmcraft_speech::synth`) treats every
value as hostile: line counts and text lengths are capped (2 000 lines, 4 000 characters), sample
rates and durations are range-checked, results for unknown ids are dropped, stderr is drained on
its own thread, and a script that exits without its final line is an error carrying the tail of
its stderr. Cancelling from the progress callback kills the process. Any program that speaks this
protocol can stand in for the Qwen3-TTS script (`tools/qwen3-tts/tests/fake_tts.py` is the one
the tests use), so another model is a new script, not a new build.

## Verified

On Windows 11 with an RTX 5080 (torch 2.12 + CUDA 12.8, qwen-tts 0.1.1): Japanese lines in the
Ono_Anna preset, with an `instruct` ("怒った声で、強く", "小声で、ささやくように"), an English line,
a clone of a 3.8 s Japanese reference with and without its transcript, and the same through
`filmcraft-cli exec speech.synthesize` with the lines imported and the project saved. Each model
loads in 10–20 s; a line of a few seconds takes about a second. Two things the first runs taught:
the Hugging Face cache can fail once on Windows while linking freshly downloaded weights
(WinError 1314), so the script retries a model load once; and tqdm's progress bars raised EINVAL
on a piped stderr, so the script turns them off before importing the libraries.

## Tests

- `crates/speech/src/synth.rs`: event parsing (including implausible sample rates and durations),
  the fixed synthesizer, input checks and cancellation, and the external runner against the fake
  script (skipped when no `python` is on the PATH): results, failures, progress, probe, a
  simulated crash, a missing script and a missing interpreter.
- `crates/speech/src/tts.rs` and `crates/engine/src/speech_route_tests.rs`: the local engines
  behind the same `Synthesizer` trait (`EngineSynthesizer`) against a fake engine: credits on
  the items `speech.synthesize` imports, the "not running" error, a script spoken by AivisSpeech
  (cached on a second run, spoken again after a voice change, kept while the engine is closed),
  a script mixing Qwen3 and both local engines through `anime.run` with the credits on the
  anime's items, and the real engines when they are running on their default ports.
- `crates/engine/src/speech_synth_tests.rs`: lines to WAV files and media items in one undo
  step, `import: false`, odd ids (`../evil/名前 ?` becomes `..evil名前.wav` inside `out`),
  duplicate ids, empty input, every line failing, and the errors when the script or Python is
  missing.
