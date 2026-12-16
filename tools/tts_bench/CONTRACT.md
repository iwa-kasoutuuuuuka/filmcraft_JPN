# tts_bench: shared contract

A bench for comparing Japanese TTS engines on one PC (RTX 5080, 16 GB VRAM, driver 610.88, Windows 11).
Several agents build it in parallel. Everyone follows this file. If something here cannot work, say so in your
status file and report it; do not silently do something else.

## Places

| What | Where | Notes |
|---|---|---|
| Our own code (harness, wrappers, descriptors, suites) | `E:\Zfilmcraft_JPN\tools\tts_bench\` | In the repository, untracked. **Our code only**: no third-party source, no weights, no audio, no game text. Do not commit. |
| Engines (clones, venvs) | `G:\Gtemp\tts_bench\engines\<engine>\` | One folder per engine, its own venv inside. |
| Model caches | `G:\Gtemp\tts_bench\hf\` (`HF_HOME`), `G:\Gtemp\tts_bench\models\<engine>\` | Never the default cache on C:. |
| uv / pip caches, extra Pythons | `G:\Gtemp\tts_bench\uv-cache\`, `G:\Gtemp\tts_bench\pip-cache\`, `G:\Gtemp\tts_bench\python\` | Set `UV_CACHE_DIR`, `PIP_CACHE_DIR`, `UV_PYTHON_INSTALL_DIR`. |
| Reference voices | `G:\Gtemp\tts_bench\refs\` | `<name>.wav` + `<name>.txt` (exact transcript) + `refs.json`. |
| Outputs | `G:\Gtemp\tts_bench\out\<run>\<engine>\<id>.wav` | |
| Per-engine status | `G:\Gtemp\tts_bench\STATUS\<engine>.md` | Written by the engine's agent, kept current. |
| Throwaway temp | `R:\tts_bench\` | RAM disk. Nothing that must survive. |

Never use `F:`. Do not write to `C:` except where a tool gives no choice (then say so in the status file).
Keep each engine under about 30 GB.

## Rules

- Sources: the engine's **official** repository and the **official** model pages only (the author's GitHub and
  Hugging Face / ModelScope). No community fine-tunes, re-uploads or installers from elsewhere. Record the commit
  hash and the model revision you used.
- No admin rights, no system-wide installs, no changes to PATH, the registry, global Python packages or system
  settings. Everything lives in the engine's folder and venv. `uv` is at
  `C:\Users\Gisa_M3\AppData\Local\Programs\Python\Python310\Scripts\uv.exe`; the only system Python is 3.10
  (`py -3.10`). Use `uv venv --python 3.xx` when an engine needs another version.
- RTX 50 series needs a recent CUDA build of torch (cu128, torch 2.7 or newer). An engine's pinned older torch
  will not see the GPU: replace it and note what you changed.
- Do not stop, kill or reconfigure processes you did not start. Another job on this PC may be exporting video
  (CPU heavy) and another session may use the GPU.
- Read licence terms; do not accept anything on the user's behalf beyond downloading openly licensed files. A
  gated model that asks for a login, an agreement or contact details: stop and report it.
- Text you write into repository files must be your own. No lines from any game, book or other work.
- Reports to the coordinator in Japanese, short, facts first: what works, what does not, exact errors.

## GPU lock

One GPU job at a time. Before anything that loads a model on the GPU:

1. `nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits` must be under 3000.
2. Create `G:\Gtemp\tts_bench\gpu.lock` **exclusively** (fail if it exists) with your engine name and the time.
3. Run. Keep it short (a smoke test is a minute or two).
4. Delete the lock, also when the run failed.

If the lock exists or the GPU is busy, do other work (downloads, wrapper code) and try again later. A lock older
than 30 minutes whose owner is not running may be reported, not removed.

## Wrapper: `tools\tts_bench\wrappers\<engine>_tts.py`

Run with the engine's own venv Python. Speaks the same JSON Lines protocol as
`tools\qwen3-tts\filmcraft_tts.py` (read it, `docs\text-to-speech.md` "The protocol", and
`tools\qwen3-tts\tests\fake_tts.py` for the smallest example), so the bench and FilmCraft can call any engine
the same way.

- `--jobs <file.jsonl>`: one job per line: `{"id", "text", "out", "refAudio"?, "refText"?, "speaker"?,
  "instruct"?, "language"?}`. stdout: one JSON object per line: `{"progress", "status"}`,
  `{"id", "out", "sampleRate", "seconds", "ok": true, "elapsed": <synthesis seconds>}`, `{"id", "error"}`, and a
  final `{"done": true, "ok": n, "failed": n, "loadSeconds": x}`. Nothing else on stdout; logs go to stderr.
- `--probe`: one JSON object: `{"engine", "version", "commit", "torch", "cuda", "gpu", "sampleRate",
  "capabilities", "error"}`.
- `--seed <n>` (default 1), `--device` (default `cuda:0`), `--list-speakers` when the engine has presets.
- Loads the model once per run. A failing line is reported and the run goes on. Output: mono 16-bit PCM WAV at
  the engine's native rate. `text` is passed as written (kanji-kana mix). If the engine has its own text
  front end, use it as the engine's documentation says; do not add your own reading fixes.
- A job without `refAudio` uses `speaker`, else the engine's default Japanese voice. An engine that cannot do
  what a job asks reports `{"id", "error": "unsupported: ..."}`.

## Descriptor: `tools\tts_bench\engines\<engine>.json`

```json
{
  "name": "gpt-sovits",
  "title": "GPT-SoVITS v2ProPlus",
  "python": "G:/Gtemp/tts_bench/engines/gpt-sovits/.venv/Scripts/python.exe",
  "script": "E:/Zfilmcraft_JPN/tools/tts_bench/wrappers/gpt_sovits_tts.py",
  "cwd": "G:/Gtemp/tts_bench/engines/gpt-sovits/repo",
  "env": {"HF_HOME": "G:/Gtemp/tts_bench/hf"},
  "capabilities": {"clone": true, "presets": [], "design": false, "instruct": false,
                   "accentControl": false, "frontEnd": "dictionary | model", "languages": ["ja"]},
  "sampleRate": 32000,
  "measured": {"loadSeconds": 0, "vramGb": 0, "secondsPerChar": 0},
  "source": {"code": "<url>@<commit>", "weights": "<url>@<revision>"},
  "licence": {"code": "", "weights": "", "seenAt": ["<url of the LICENSE / model card you read>"]},
  "watermark": "none | <method>",
  "changes": ["what you changed from the upstream install, e.g. torch 2.7.1+cu128"],
  "notes": ""
}
```

`measured` comes from your smoke test (VRAM: peak `memory.used` during the run minus before).

## Smoke test (every engine)

These three lines, with the reference `G:\Gtemp\tts_bench\refs\ref_f1.wav` / `ref_f1.txt` when the engine clones
(the harness agent makes it early; if it is not there when you are ready, use the engine's bundled example voice
and say so), else the engine's default Japanese voice. Outputs to `G:\Gtemp\tts_bench\out\smoke\<engine>\`.

- `smoke-1`: 今日は朝から雨が降っていて、駅までの道が少し滑りやすくなっています。
- `smoke-2`: 会議は午後3時から、4階の第2会議室で行います。資料は20部用意してください。
- `smoke-3`: え、本当に? それは知らなかった……。もう一度、最初から説明してくれる?

Done means: `--probe` is ok, the three WAVs exist and are not silence (check duration and peak level), the
descriptor and the status file are written. Listening is the user's job; say what you could not verify.

## Status file: `G:\Gtemp\tts_bench\STATUS\<engine>.md`

State (working / partly / blocked), what was installed from where (commit, revision, sizes), what you changed,
how to run the wrapper (one command), smoke test numbers, licence as read (with URLs), open problems.
