#!/usr/bin/env python3
"""Run a whole series of adapted scripts to mp4s on two lanes: one GPU lane, N CPU lanes (personal study).

EVE The Fatal Attraction (TFA) copy of tools/eve_lo/lo_series_run.py (copied 2026-11-13; NG's runner is left as it is). Differences:

    fx        (cpu lane, before build)   a voice post-process (config `fx`) on the synthesized WAVs of some speakers
                                         (the user's decision 2026-11-13: SNAKE = "C2+", the ken-S4 clone then the
                                         machine-strong recipe of lo_snake_voice.py and ffmpeg +3 dB with a limiter),
                                         and narration in scenes of those points of view. It writes processed COPIES
                                         into <work>/epNN/tts_fx/ (the synthesis cache in tts/ stays valid), the other
                                         WAVs hard-linked (or copied), and a manifest.json there; build reads that
                                         folder. Keyed by the tts manifest, the WAVs it processes and the recipe.
                                         Recorded lines (voiceFile) are never touched; neither is any other speaker
                                         (見城 / kenjo keeps the plain clone). `fx.enabled: false` builds from tts/.
    defaults  readings/variants tools resolve to tools/eve_ng (this file lives in tools/eve_lo).

    python series_run.py --write-config run.json        # the defaults, to edit
    python series_run.py --config run.json --dry-run    # what would run, nothing written
    python series_run.py --config run.json --fake       # the whole flow without synthesis or export
    python series_run.py --config run.json              # the real thing
    python series_run.py --config run.json --only 1-3 --lanes prep    # only the stages before the GPU
    python series_run.py --config run.json --estimate   # the time table (batch 8 / 1, 2..4 CPU lanes)

Lanes (each episode goes through them in this order; every lane takes the episodes in number order):

    prep   (CPU, lanes.prep at a time)  fetch, narrator, silent, sounds, readings, edges, voices, variants, labels, styles, validate
    gpu    (one)                        speak: script.synthesize -> (the synthesizer has ended) tts_readings check
                                        (ASR) -> tts_readings apply -> synthesize again, at most `max_rounds`
    cpu    (lanes.cpu, default 2)       build (anime.run without synthesis, with its check), check, export, result

The GPU lane never waits for an export: as soon as an episode is spoken it goes on to the next one and a
CPU lane picks the spoken episode up. The prep lane runs ahead over all episodes. An episode that fails
stops there; the others go on.

Stages and what they run (subprocess; the tools are not changed):

    fetch     -                          copy of the input script (config input_dir, default screen34), relative
                                         paths made absolute; refuses a script whose title names another
                                         episode or whose line ids repeat; records its SHA-256
    narrator  -                          narration spoken with the voice of the scene's point of view: two points
                                         of view in one episode -> `narrator_<pov>` per view
    silent    -                          lines with nothing to say (punctuation only, no recording) -> `spoken: false`
                                         (config silent: captions, pause_after), never synthesized
    edges     -                          the spoken text (`reading`) without "――" / "……" at its start and "――" at its
                                         end (after readings; the text, the subtitle, is kept)
    voices    eve_burst/apply_voices     the reference clip of each speaker (config voices.pick; null = not
                                         decided -> the stage is skipped and the episode is not synthesized)
    sounds    eve_burst/onomatopoeia     sound words subtitled, not spoken
    variants  eve_ng/sprite_variants_ng  mouth pictures (config variants.tool, an argument template); while that
              (or built in)              tool does not exist: the flat sprite folder filled in here, as the
                                         preview run did (eve_burst/sprite_variants finds nothing in a flat folder)
    readings  read34 / eve_ng/readings_ng apply / eve_burst/tts_readings apply (names, digits with counters)
    labels    eve_burst/emotion_labels --skip-neutral   } only with voices.emotion = true (the emotion reference
    styles    eve_burst/voice_styles apply             } clips are not decided)
    validate  filmcraft-cli script.validate
    speak     filmcraft-cli script.synthesize (batch) + eve_burst/tts_readings check; the check's words sifted (one
              character, pieces of a dictionary word in the line, words the dictionary reads, check.drop, the
              recogniser's known mishearings check.asr_aliases) before tts_readings apply writes them; at most
              max_rounds fix rounds, fewer when a check flags no fewer lines than the one before
    build     filmcraft-cli --save-as anime.run {synthesize: false, check: true}
    check     the check step of the build (no tool; export_on_check_errors)
    export    filmcraft-cli --project export.queue.add {burnCaptions, sequences}; written to the work folder or
              (export_scratch) the RAM disk, then moved to out_dir at once
    result    <out_dir>/epNN.result.json and the series list results.json / results.md

State: <work>/epNN.state.json holds, per stage, the SHA-256 of what went in (files and parameters),
what came out, when it ran and the warnings. A stage whose inputs are unchanged and whose outputs
exist is skipped, so a stopped run goes on where it stopped and a changed input redoes only the stages
it reaches. `--force STAGE` redoes one stage, `--from-stage STAGE` that stage and all after it.
A file named STOP in the status folder lets running stages finish and starts no new one.

Progress: <status_dir>/status.json and status.md (every episode's stages, times, warnings, what is left and
when it should end), the run's log series_run.log.

Safety (docs/knowhow/eve-burst-plan.md 8-7): the CLI is a release build named in the config; a CLI built before the
sources that say what a script means (in the tree that built it, config cli_repo) is refused; a batch with a
synthesizer script that does not know --batch is refused; a script with a repeated line id is refused;
before every synthesis the GPU is looked at (load, memory, and processes that synthesize or recognise
speech: the lane waits; other people's processes are never touched); before an episode starts on a lane
the free space of the work and output folders is looked at (below the limit: wait); the RAM disk takes only
as many exports as it and the free memory have room for.

`--fake` writes short silent WAVs instead of synthesizing, flags a few lines as misread in the first
round, and stands in for validate, build, check and export (no filmcraft-cli, no GPU); its folders default
to R:/eve_ng/run_fake. The other prep stages run for real (they are quick and use no GPU). `--dry-run`
writes nothing.

Standard library only. The scripts and every report are treated as hostile (sizes and counts capped).
Nothing of the game is in this file; everything written goes outside the repository.
"""

from __future__ import annotations

import argparse
import copy
import glob
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
BURST = os.path.join(REPO, "tools", "eve_burst")
NG_TOOLS = os.path.join(REPO, "tools", "eve_ng")
EVE = "E:/filmcraft_JPN"
NG = f"{EVE}/eve_ng_out"
# the release CLI with offscreen / ambience / mouth and the synthesis batch, and the tree it was built from
INTEG_TREE = f"{REPO}/.claude/worktrees/agent-a5b80674cdae617de"
# a copy of the integration build (built in G:/Gtemp/cargo-agent-nginteg/release, the tree below)
INTEG_CLI = "G:/Gtemp/eve_ng/cli/filmcraft-cli.exe"

MAX_SCRIPT_BYTES = 64 * 1024 * 1024
BIG_FILE = 256 * 1024 * 1024  # files above this are known by size and time, not by their SHA-256
MAX_LINES = 200_000
MAX_EPISODES = 99

PREP = ("fetch", "narrator", "silent", "sounds", "readings", "edges", "voices", "variants", "labels", "styles", "validate")
GPU = ("speak",)
CPU = ("fx", "build", "check", "export", "result")
STAGES = PREP + GPU + CPU
LANE_OF = {**{s: "prep" for s in PREP}, **{s: "gpu" for s in GPU}, **{s: "cpu" for s in CPU}}
LANES = ("prep", "gpu", "cpu")

# what a script means is in these files: a filmcraft-cli built before one of them changed reads a script
# by old rules (the first series spoke 29 episodes without the voice styles that way)
CLI_SOURCES = ["crates/project/src/script.rs", "crates/engine/src/script_tools.rs", "crates/engine/src/anime.rs",
               "crates/speech/src/synth.rs", "crates/engine/src/speech_synth.rs"]
# command lines of processes that load a speech model on the GPU (matched case-insensitively); an
# anime.run without synthesis (a build) is not one
GPU_PATTERNS = [r"filmcraft_tts\.py", r"tts_readings\.py\S*\s+(check|refs)", r"script\.synthesize", r"speech\.synthesize",
                r"voice_styles\.py\S*\s+pick", r"anime\.run(?!.*synthesize\\?\"?\s*:\s*false)", r"episode_run\.py",
                r"voice_inventory\.py", r"faster_whisper", r"llama-server", r"main\.py.*--solo"]

DEFAULTS: dict = {
    "episodes": 34,
    # the script versions: adapted34 (adapted) -> screen34 (screen fields, screen_fields_ng.py) -> read34
    # (readings, readings_ng.py apply); the run starts from input_dir
    "input_dir": f"{NG}/screen34",
    "input_pattern": "eve_ng.ep{ep:02d}.fcscript.json",
    # a stage that takes its input from a folder instead of the stage before it: {"speak": "E:/.../read34"}
    "stage_input_dirs": {},
    # a copy of a stage's script into a folder when the stage is done: {"readings": "E:/.../run_read34"}
    "copy_outputs": {},
    # the episodes' work (WAVs, state, scripts): an SSD with room. Nothing that must survive goes on the RAM disk R:
    "work_root": "G:/Gtemp/eve_ng_work",
    # work folders the run was moved from: their stage keys still count (the paths inside the work folder differ)
    "moved_from": [],
    # small temporary files of the tools (TEMP / TMP of every process: jobs, ASR, frames)
    "tmp_dir": "R:/eve_ng/run",
    # null: the mp4 is written in the work folder; a folder (R:/eve_ng/run/export): written there, then moved
    "export_scratch": None,
    "out_dir": f"{NG}/mp4",
    "status_dir": None,
    "cli": INTEG_CLI,
    "cli_repo": INTEG_TREE,
    "cli_sources": CLI_SOURCES,
    "python": sys.executable,
    "tts_python": f"{REPO}/tools/qwen3-tts/.venv/Scripts/python.exe",
    # the synthesizer script FilmCraft runs: the one beside the CLI's sources (it knows --batch)
    "tts_script": f"{INTEG_TREE}/tools/qwen3-tts/filmcraft_tts.py",
    "batch": 8,
    "device": "cuda:0",
    "asr_device": "cuda",
    "whisper": f"{EVE}/models/kotoba-whisper-v2.0-faster",
    "ctc": f"{EVE}/models/japanese-hubert-base-phoneme-ctc-v4",
    "names": f"{NG}/voices/names_ng.json",
    "overrides": None,
    "sprites": f"{NG}/sprites",
    # synthesis + reading check rounds of an episode (the first check flags many easy words: 55 of 235 in episode 1)
    # fix rounds after the first synthesis: apply the sifted check -> synthesize the changed lines -> check again.
    # A round that flags no fewer lines than the one before ends them (the rest is listed in the results)
    "max_rounds": 2,
    # lines with nothing to say (no recording, no kana / kanji / letter / digit: "…………。") are not synthesized: the
    # synthesizer makes ~0.16 s of near silence of them and the reading check then hears words in it. They become
    # `spoken: false` (subtitled for their reading time, 0.8 s at the least, then the usual pause; docs/script.md);
    # pause_after (seconds) sets their pause; captions false makes them a pause of pause_without_caption, no subtitle
    # the checks of the fix rounds: "changed" (only the lines synthesized again) or "all"
    "check_fix_rounds": "changed",
    # the reading checks on a lane of their own, beside the next episode's synthesis (the GPU lane is then only
    # synthesis). The synthesizer is held to synth_vram_gb (a batch needs ~9 GB; the checker ~3-4 GB). A synthesis
    # that runs out of memory ends the overlap for the rest of the run. Off: the measured, safe way
    "overlap": {"enabled": False, "synth_vram_gb": 10.5},
    "silent": {"captions": True, "pause_after": None, "pause_without_caption": 0.8},
    # the spoken text (`reading`, the text is kept for the subtitle) without dashes / dots at its start and dashes at
    # its end: the synthesizer reads a line opening with "――" as broken off. dots_tail: the dots at the end too.
    # tilde: what a wave dash after a kana or a kanji is spoken as ("ふぅ〜" -> "ふぅー"; the synthesizer says a wave
    # dash as syllables of its own, 57 of 63 lines in the first series); "" or null leaves it
    "edges": {"dots_tail": False, "tilde": "ー"},
    # the reading check's words are sifted before they are written as readings: one-character words, pieces of a
    # dictionary word found in the line, words the dictionary already reads and the words of `drop` are not written.
    # asr_aliases {word: [kana the recogniser writes for it although it is said right]}: the recogniser mishears some
    # names the same way every time (even in the actors' recordings); such a word is not a misread when the
    # recogniser wrote one of these (or the word's own reading) and is counted apart. Names go in the run's config.
    "check": {"drop": [], "min_chars": 2, "asr_aliases": {}},
    "tools": {
        "apply_voices": f"{BURST}/apply_voices.py",
        "onomatopoeia": f"{BURST}/onomatopoeia.py",
        "emotion_labels": f"{BURST}/emotion_labels.py",
        "voice_styles": f"{BURST}/voice_styles.py",
        "tts_readings": f"{BURST}/tts_readings.py",
    },
    "variants": {
        # used when it exists ({in} {out} {outdir} {inname} {report} {sprites} are filled in; `output` is the
        # script it writes); else the built-in fill from the flat folder (as the preview run did)
        "tool": f"{NG_TOOLS}/sprite_variants_ng.py",
        "args": ["--in", "{in}", "--out", "{outdir}", "--sprites", "{sprites}", "--paths", "absolute", "--report", "{report}"],
        "output": "{outdir}/{inname}",
    },
    "readings": {
        # auto: dir when it has the episode, else ng when the tool and its dictionary exist, else burst
        "source": "auto",
        "dir": f"{NG}/read34",
        "tool": f"{NG_TOOLS}/readings_ng.py",
        "dict": f"{NG}/readings/readings_ng.json",
        "decisions": f"{NG}/readings/decisions.json",
        # readings fixed by hand for single lines ({"lines": {id: {"episode", "patches": [[surface, kana(, before)]]}}}):
        # written last in the readings stage and again after every fix round, so neither the dictionary nor a check
        # changes them (outside the repository: they hold lines of the game)
        "fixed": f"{NG}/readings/fixed_readings.json",
        "min_confidence": None,
        # after that: tts_readings apply --names (names, digits with counters; it keeps readings already there)
        "names_and_counters": True,
    },
    "voices": {
        "candidates": f"{NG}/review/refs/candidates.json",
        "wav_dirs": [f"{NG}/review/listen", f"{NG}/review/refs"],
        # speaker -> candidate id (candidates.json) or {"refAudio": path, "refText": text}; null = not decided
        "pick": {"c000": None, "c004": None},
        # labels + styles (emotion references): off until the clips are decided
        "emotion": False,
        # speaker -> {label: candidate id or {"refAudio", "refText"}}
        "styles": {"c000": {}, "c004": {}},
        # speaker -> voice prefix of the styles file (set in the run's config)
        "prefix": {},
        # emotion_labels --expressions: the first series' map ({char: {"06": label}}) does not fit this game's
        # expression names (bs + character + pose + expression); null = labels from the text only
        "expressions": None,
    },
    # anime.run options (the trial of episode 1)
    "build_options": {"spriteAlign": "bottom", "spriteScale": 241, "subCgScale": 241, "backgroundFit": "fit",
                      "width": 1920, "height": 1080, "fps": 24},
    "burn_captions": False,
    # voice post-process after synthesis (the fx stage): speakers whose synthesized lines are processed, and the
    # points of view whose narration is (narrator / narrator_<pov> in scenes of that view)
    "fx": {"enabled": False, "speakers": [], "narration_pov": [], "recipe": "machine-strong",
           "filter": "volume=3dB,alimiter=limit=0.891:level=false", "ffmpeg": "ffmpeg",
           "tool": f"{HERE}/lo_fx_batch.py"},
    "lanes": {"prep": 2, "cpu": 3},
    # a stage left out: {"enabled": false, "reason": "..."}; "unimplemented": true marks one that needs work
    "stages": {
        # onomatopoeia.py was made for the first series: in this one the converter puts the game's sound effect
        # on ordinary spoken lines, so its with-sfx rule silences real speech, and its katakana rule silences
        # names and loan words said with a question (36 lines over the 34 episodes, all of them speech).
        # It needs a rule set for this game before it is turned on.
        "sounds": {"enabled": False, "unimplemented": True,
                   "reason": "eve_burst/onomatopoeia.py marks ordinary speech of this series unspoken (sfx on dialogue, katakana names)"},
    },
    "gpu": {"busy_percent": 50, "busy_mib": 8000, "app_mib": 1000, "policy": "wait", "poll_seconds": 60,
            "max_wait_minutes": 720, "patterns": GPU_PATTERNS},
    # below the limits a lane starts no new episode and waits (wait_minutes, then it stops)
    "disk": {"min_free_gb_work": 10, "min_free_gb_out": 20, "min_free_gb_tmp": 1, "scratch_per_export_gb": 2.5,
             "min_free_ram_gb": 8, "max_scratch_exports": 3, "poll_seconds": 60, "wait_minutes": 720},
    "export_on_check_errors": True,
    "stage_timeout_minutes": 300,
    # measured 2026-11-11: synthesis on the RTX 5080 (64 lines, 8 references, CPU busy: batch 1 0.082, 8 0.422 lines/s;
    # one at a time with the CPU free 0.155; episode 1, 235 lines, 0.117), the reading check of episode 1 (235 lines,
    # 190 s with the model loads, 55 lines flagged), build + check 5-9 s, export 1080p with captions burnt in:
    # alone 699 s; 2 at once 912 s, 3 1267 s, 4 2545 s for the group
    # measured in the real run (2026-11-11, episodes 1-3, batch 8, the reading dictionary applied first): the first
    # synthesis of an episode 0.8-0.9 lines/s with its model load when the CPU is free, 0.44 when three exports run
    # (one at a time: 0.117 busy, 0.155 free, episode 1 of the trial); a fix synthesis of 2-28 lines 32-84 s (a model
    # load ~30 s); the first check of an episode 158-246 s for 202-233 lines, a check of all lines again 66-75 s, a check
    # of the changed lines only 15 s for 2 lines and 33 s for 22. Lines synthesized again: 8-14 % in the first fix
    # round, ~1 % in the second. Exports: 1080p with captions burnt in, alone 699 s; 2 at once 912 s, 3 1267 s, 4 2545 s
    # for the group (796-968 s each in the real run, 2 at once with a synthesis beside them)
    "estimate": {
        "synth_lines_per_second": {"1": 0.117, "8": 0.44},
        "profiles": {"busy": {"1": 0.117, "8": 0.44}, "free": {"1": 0.155, "8": 0.85}},
        "asr_lines_per_second": 1.2,
        "asr_recheck_lines_per_second": 3.2,
        "asr_changed_lines_per_second": 1.1,
        "asr_load_seconds": 15,
        "misread_share": [0.11, 0.012],
        "model_load_seconds": 30,
        "build_seconds": 9,
        "check_seconds": 0,
        "export_seconds": 699,
        "cpu_slowdown": {"1": 1.0, "2": 1.305, "3": 1.813, "4": 3.64},
    },
    "fake": {"synth_seconds_per_line": 0.002, "build_seconds": 0.3, "check_seconds": 0.0, "export_seconds": 2.0,
             "validate_seconds": 0.05, "misread_share": [0.05, 0.0], "fail_episodes": [], "check_gpu": False},
}
FAKE_ROOT = "R:/eve_ng/run_fake"

# written into the work folder as filmcraft_tts.py (overlap.synth_vram_gb): turns a cap in GB into the synthesizer's
# --vram-fraction (a share of the free memory) and runs the real script
TTS_WRAPPER = '''"""series_run.py: runs SERIES_TTS_TARGET with its GPU memory held to SERIES_TTS_VRAM_GB (generated; do not edit)."""
import os, runpy, sys
target = os.environ.get("SERIES_TTS_TARGET", "")
try:
    cap = float(os.environ.get("SERIES_TTS_VRAM_GB", "0") or 0)
except ValueError:
    cap = 0.0
if cap > 0 and "--jobs" in sys.argv and "--vram-fraction" not in sys.argv:
    try:
        import torch
        if torch.cuda.is_available():
            free, total = torch.cuda.mem_get_info(0)
            usable = free - 512 * 1024 * 1024
            if usable > 0:
                sys.argv += ["--vram-fraction", "%.3f" % max(0.05, min(1.0, cap * 2**30 / usable))]
    except Exception:
        pass
if not os.path.isfile(target):
    sys.stderr.write("series_run wrapper: no synthesizer at %r\\n" % target)
    sys.exit(2)
sys.path.insert(0, os.path.dirname(os.path.abspath(target)))
sys.argv[0] = target
runpy.run_path(target, run_name="__main__")
'''


# ---------------------------------------------------------------- pure helpers (tested)

def merge(base: dict, over: dict) -> dict:
    """`over` laid over `base`, dictionaries merged key by key (a copy)."""
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def parse_only(text: str | None, last: int) -> list[int]:
    """`1-3,7` -> [1, 2, 3, 7] (within 1..last, in order, once each). None or "" -> all."""
    if not text:
        return list(range(1, last + 1))
    out: list[int] = []
    for part in str(text).split(","):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d{1,3})\s*-\s*(\d{1,3})", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
        elif re.fullmatch(r"\d{1,3}", part):
            a = b = int(part)
        else:
            raise ValueError(f"--only: cannot read {part!r} (write 1-3,7)")
        if a > b:
            a, b = b, a
        for e in range(max(1, a), min(last, b) + 1):
            if e not in out:
                out.append(e)
    return sorted(out)


def iter_lines(script):
    """(scene, line) for every line of a script, capped."""
    n = 0
    for sc in (script.get("scenes") if isinstance(script, dict) and isinstance(script.get("scenes"), list) else []):
        if not isinstance(sc, dict) or not isinstance(sc.get("lines"), list):
            continue
        for l in sc["lines"]:
            n += 1
            if n > MAX_LINES:
                return
            if isinstance(l, dict):
                yield sc, l


def line_ids(script) -> list[str]:
    return [l["id"] for _, l in iter_lines(script) if isinstance(l.get("id"), str)]


def duplicate_ids(ids: list[str]) -> list[str]:
    seen, twice = set(), []
    for i in ids:
        if i in seen and i not in twice:
            twice.append(i)
        seen.add(i)
    return twice


def to_synthesize(line: dict) -> bool:
    """A line FilmCraft synthesizes: spoken text without a recording."""
    return (line.get("kind") != "direction" and not line.get("voiceFile") and line.get("spoken") is not False
            and isinstance(line.get("text"), str) and bool(line["text"].strip()))


def synth_lines(script) -> list[dict]:
    return [l for _, l in iter_lines(script) if to_synthesize(l)]


def episode_of_title(title) -> int | None:
    m = re.search(r"第\s*(\d+)\s*話", title if isinstance(title, str) else "")
    return int(m.group(1)) if m else None


def check_script(script, episode: int) -> str:
    """Why a script must not be run as `episode`, or ""."""
    if not isinstance(script, dict) or not isinstance(script.get("scenes"), list):
        return "not a script (no scenes)"
    n = episode_of_title(script.get("title"))
    if n is not None and n != episode:
        return f"the script is titled episode {n}, not {episode}"
    twice = duplicate_ids(line_ids(script))
    if twice:
        return f"{len(twice)} line ids come more than once ({', '.join(twice[:5])}): two lines would share one audio file"
    return ""


PATH_KEYS = {"voiceFile", "refAudio", "image", "openImage", "blink", "background", "bgm", "sfx", "video", "subCg",
             "vowelImages", "mouth", "ambience", "file", "a", "i", "u", "e", "o"}


def rebase(node, src_dir: str, key: str | None = None, depth: int = 0, stats: dict | None = None):
    """Relative file paths of a script made absolute (from src_dir). Only paths that exist are rewritten."""
    if depth > 40:
        return node
    if isinstance(node, dict):
        return {k: rebase(v, src_dir, k, depth + 1, stats) for k, v in node.items()}
    if isinstance(node, list):
        return [rebase(v, src_dir, key, depth + 1, stats) for v in node]
    if isinstance(node, str) and key in PATH_KEYS and node and len(node) < 4096 and not os.path.isabs(node) and not re.match(r"^[A-Za-z]:", node):
        p = os.path.normpath(os.path.join(src_dir, node))
        if os.path.exists(p):
            if stats is not None:
                stats["rebased"] = stats.get("rebased", 0) + 1
            return os.path.abspath(p).replace("\\", "/")
        if stats is not None and "." in os.path.basename(node):
            stats.setdefault("missing", [])
            if len(stats["missing"]) < 50:
                stats["missing"].append(node)
    return node


def narrator_plan(script) -> dict[str, str]:
    """{narrator speaker id -> point of view} for the narration of a script: the plain `narrator` when its
    lines are all in scenes of one point of view, else `narrator_<pov>` per view."""
    povs: list[str] = []
    for sc, l in iter_lines(script):
        if l.get("speaker") == "narrator" and isinstance(sc.get("pov"), str) and sc["pov"] not in povs:
            povs.append(sc["pov"])
    if len(povs) <= 1:
        return {"narrator": povs[0]} if povs else {}
    return {f"narrator_{p}": p for p in povs}


def split_narrator(script: dict) -> dict[str, str]:
    """Apply narrator_plan in place; returns the plan."""
    plan = narrator_plan(script)
    if len(plan) <= 1:
        return plan
    chars = script.get("characters") if isinstance(script.get("characters"), dict) else {}
    base = chars.get("narrator") if isinstance(chars.get("narrator"), dict) else {"name": "narrator"}
    for sid in plan:
        chars.setdefault(sid, copy.deepcopy(base))
    for sc, l in iter_lines(script):
        if l.get("speaker") == "narrator" and isinstance(sc.get("pov"), str):
            l["speaker"] = f"narrator_{sc['pov']}"
    script["characters"] = chars
    return plan


SAYABLE = re.compile(r"[ぁ-ゖァ-ヺ㐀-䶿一-鿿豈-﫿々〆ヵヶA-Za-z0-9Ａ-Ｚａ-ｚ０-９ｦ-ﾝ]")


def nothing_to_say(line: dict) -> bool:
    """A line that would be synthesized but says nothing: no kana, kanji, letter or digit in its reading (else its
    text), as `…………。` or `！？`."""
    if not to_synthesize(line):
        return False
    rd = line.get("reading")
    said = rd if isinstance(rd, str) and rd.strip() else line.get("text")
    return isinstance(said, str) and not SAYABLE.search(said[:4000])


SILENT_KEEP = ("id", "sfx", "bgm", "ambience", "video", "subCg", "subCgAnchor", "transition", "generated")


def mark_silent(script: dict, captions: bool = True, pause_after=None, pause_without_caption: float = 0.8) -> list[str]:
    """Lines with nothing to say made `spoken: false` (or, without captions, a direction that is a pause); in place.
    Returns their ids."""
    ids = []
    for sc in (script.get("scenes") if isinstance(script.get("scenes"), list) else [])[:MAX_LINES]:
        lines = sc.get("lines") if isinstance(sc, dict) and isinstance(sc.get("lines"), list) else []
        for i, l in enumerate(lines[:MAX_LINES]):
            if not isinstance(l, dict) or not nothing_to_say(l):
                continue
            ids.append(str(l.get("id")))
            if captions:
                l["spoken"] = False
                if isinstance(pause_after, (int, float)) and 0 <= pause_after <= 30:
                    l["pauseAfter"] = float(pause_after)
            else:
                d = {k: l[k] for k in SILENT_KEEP if k in l}
                d["kind"] = "direction"
                p = pause_after if isinstance(pause_after, (int, float)) else pause_without_caption
                d["pauseAfter"] = max(0.0, min(30.0, float(p)))
                lines[i] = d
    return ids


EDGE_HEAD = re.compile(r"^[\s　―—‐\-…‥・]+")
EDGE_DASH_TAIL = re.compile(r"[―—]+(?=[」』）)]*$)")
EDGE_DOTS_TAIL = re.compile(r"[…‥・]+(?=[。」』）)]*$)")
EDGE_RANGE = re.compile(r"(?<=[0-9０-９》])[〜～](?=｜?[0-9０-９])")
EDGE_TILDE = re.compile(r"(?<=[ぁ-ゖァ-ヺー一-鿿々》])[〜～]+")  # 》: the word before it has a reading


def trim_edges(said: str, dots_tail: bool = False, tilde: str | None = None) -> str:
    """What the synthesizer reads, without the dashes and dots at its start (`――そして` reads as a broken-off
    sentence) and the dashes at its end (`dots_tail`: the dots at the end too). The subtitle keeps the text."""
    s = EDGE_HEAD.sub("", said)
    s = EDGE_DASH_TAIL.sub("", s)
    if dots_tail:
        s = EDGE_DOTS_TAIL.sub("", s)
    if tilde and len(tilde) <= 4:
        s = EDGE_RANGE.sub("から", s)  # "１〜１４" is a range: "1 kara 14"
        # a wave dash that lengthens a sound
        s = EDGE_TILDE.sub(lambda m: "" if s[: m.start()].endswith(tilde) else tilde, s)
    return s if SAYABLE.search(s) else said


def mark_edges(script: dict, dots_tail: bool = False, tilde: str | None = None) -> list[str]:
    """trim_edges written into `reading` of the lines to synthesize whose spoken text it changes; in place."""
    ids = []
    for _, l in iter_lines(script):
        if not to_synthesize(l):
            continue
        rd = l.get("reading")
        said = rd if isinstance(rd, str) and rd.strip() else l.get("text")
        if not isinstance(said, str) or len(said) > 4000:
            continue
        new = trim_edges(said, dots_tail, tilde)
        if new != said:
            l["reading"] = new
            ids.append(str(l.get("id")))
    return ids


def kata_to_hira(s: str) -> str:
    return "".join(chr(ord(ch) - 0x60) if "ァ" <= ch <= "ヶ" else ch for ch in s)


def dictionary_names(words: dict, decisions: dict | None = None, min_rank: int = 2) -> dict[str, str]:
    """{surface: hiragana} of the reading dictionary (readings_ng.json `words`) whose confidence is high or middle
    and that hold a kanji, with the user's decisions laid over (a decision `-` removes the word)."""
    rank = {"高": 3, "中": 2, "低": 1}
    out = {}
    for k, e in (words or {}).items() if isinstance(words, dict) else []:
        if not isinstance(k, str) or not isinstance(e, dict) or not (0 < len(k) <= 40) or not re.search(r"[一-鿿々]", k):
            continue
        rd = e.get("decision") if isinstance(e.get("decision"), str) and e.get("decision") not in ("", "-") else e.get("reading")
        conf = 3 if isinstance(e.get("decision"), str) and e.get("decision") not in ("", "-") else rank.get(e.get("confidence"), 0)
        if e.get("decision") == "-":
            continue
        if isinstance(rd, str) and rd.strip() and conf >= min_rank:
            out[k] = kata_to_hira(rd.strip())
    for k, v in (decisions or {}).items():
        if not isinstance(k, str) or not isinstance(v, str):
            continue
        if v.strip() == "-":
            out.pop(k, None)
        elif v.strip() and re.search(r"[一-鿿々]", k):
            out[k] = kata_to_hira(v.strip())
    return out


def sift_report(report: dict, texts: dict[str, str], names: dict[str, str], drop=(), min_chars: int = 2) -> tuple[dict, dict]:
    """The reading check's report with the words that must not be written as readings taken out: words shorter than
    `min_chars` (a single kanji's reading out of context), the words of `drop`, words the dictionary reads itself,
    and pieces of a dictionary word that is in the line (a name or compound checked one character at a time).
    Returns (report to apply, {line id: [words taken out]})."""
    out = copy.deepcopy(report) if isinstance(report, dict) else {}
    dropped: dict[str, list[str]] = {}
    drop = set(drop or ())
    lines = out.get("lines") if isinstance(out.get("lines"), dict) else {}
    for lid, r in list(lines.items())[:MAX_LINES]:
        words = r.get("words") if isinstance(r, dict) and isinstance(r.get("words"), dict) else None
        if not words:
            continue
        text = texts.get(lid, "") if isinstance(texts.get(lid), str) else ""
        in_line = [n for n in names if n in text] if text else []
        # the line's own text (before the reading): a "word" that is not in it is a piece of a ruby's reading run
        # together with the characters after it (｜３０００万《さんぜんまん》円 -> "まん円"), not a word of the line
        plain = text.split("\n", 1)[0]
        for w in list(words)[:200]:
            why = (not isinstance(w, str) or len(w.strip()) < max(1, int(min_chars)) or w in drop or w in names
                   or any(w != n and w in n for n in in_line) or (plain and w not in plain))
            if why:
                words.pop(w, None)
                dropped.setdefault(lid, []).append(str(w))
    return out, dropped


KANA_ONLY = re.compile(r"[^ぁ-ゖー]")


def heard_kana(text) -> str:
    """The hiragana of a recogniser's transcript (kanji and punctuation dropped)."""
    return KANA_ONLY.sub("", kata_to_hira(text)) if isinstance(text, str) else ""


def alias_heard(word: str, expected, transcript, aliases: dict) -> bool:
    """True when the recogniser's transcript holds one of the forms it is known to write for `word` although the
    word is said right (asr_aliases), or the word's expected reading itself."""
    heard = heard_kana(transcript)
    if not heard:
        return False
    forms = aliases.get(word) if isinstance(aliases, dict) else None
    forms = [forms] if isinstance(forms, str) else list(forms or [])
    if isinstance(expected, str) and heard_kana(expected) and (forms or word in (aliases or {})):
        forms.append(expected)
    return any(heard_kana(f) and heard_kana(f) in heard for f in forms[:50])


def sift_check(report: dict, texts: dict[str, str], names: dict[str, str], conf: dict, protected: dict | None = None,
               judge=None) -> tuple[dict, dict]:
    """sift_report, then the words the recogniser is known to mishear taken out, the words of a line's fixed readings
    (`protected`: {line id: [surface]}: they are not the check's to change), and (`judge`) the candidate readings that
    do not fit their context (context_verdicts). Returns (report to apply, {"sifted": {id: [words]}, "aliased":
    {id: [words]}, "protected": {id: [words]}, "doubtful": {id: {word: {expected, why}}}, "left": {id: {word: reading}}})."""
    conf = conf or {}
    aliases = conf.get("asr_aliases") if isinstance(conf.get("asr_aliases"), dict) else {}
    out, sifted = sift_report(report, texts, names, conf.get("drop") or (), int(conf.get("min_chars") or 2))
    aliased: dict[str, list[str]] = {}
    kept: dict[str, list[str]] = {}
    left: dict[str, dict] = {}
    lines = out.get("lines") if isinstance(out.get("lines"), dict) else {}
    for lid, r in lines.items():
        words = r.get("words") if isinstance(r, dict) and isinstance(r.get("words"), dict) else None
        if not words:
            continue
        for w in list(words):
            if w in aliases and alias_heard(w, words.get(w), r.get("whisper"), aliases):
                words.pop(w, None)
                aliased.setdefault(lid, []).append(w)
            elif any(isinstance(p, str) and p and (w in p or p in w) for p in (protected or {}).get(lid) or []):
                words.pop(w, None)
                kept.setdefault(lid, []).append(w)
    doubtful: dict[str, dict] = {}
    if judge is not None:
        items = []
        for lid, r in lines.items():
            for w, rd in ((r.get("words") or {}).items() if isinstance(r, dict) and isinstance(r.get("words"), dict) else []):
                t = texts.get(lid, "") if isinstance(texts.get(lid), str) else ""
                items.append({"id": lid, "text": t.split("\n", 1)[0], "word": w, "expected": rd, "whisper": r.get("whisper") or ""})
        for it, v in zip(items, judge(items) if items else []):
            if isinstance(v, dict) and v.get("take") is False:
                lines[it["id"]]["words"].pop(it["word"], None)
                doubtful.setdefault(it["id"], {})[it["word"]] = {"expected": it["expected"], "why": v.get("why"), "heard": v.get("heard")}
    for lid, r in lines.items():
        words = r.get("words") if isinstance(r, dict) and isinstance(r.get("words"), dict) else None
        if words:
            left[lid] = dict(words)
    return out, {"sifted": sifted, "aliased": aliased, "protected": kept, "doubtful": doubtful, "left": left}


OKURIGANA = re.compile(r"^[一-鿿々〆ヵヶ]+([ぁ-ゖ]+)$")


def heard_span(line_kana: str, start: int, end: int, whisper_kana: str) -> str:
    """The part of `whisper_kana` that lines up with line_kana[start:end] (difflib's alignment)."""
    import difflib

    if not line_kana or not whisper_kana or end <= start:
        return ""
    sm = difflib.SequenceMatcher(None, line_kana, whisper_kana, autojunk=False)

    ops = sm.get_opcodes()

    def pos(i: int) -> int:
        if i >= len(line_kana):
            return len(whisper_kana)
        for tag, i1, i2, j1, j2 in ops:
            if i1 <= i < i2:
                if tag == "equal":
                    return j1 + (i - i1)
                return j1 + round((i - i1) * (j2 - j1) / max(1, i2 - i1))
        return len(whisper_kana)

    a, b = pos(start), pos(end)
    return whisper_kana[a:b] if a < b else ""


def reading_verdict(word: str, expected: str, whisper: str, alone: str | None, in_context: str | None, heard: str,
                    other_words: list[tuple[str, str]] | None = None) -> dict:
    """Whether a reading the check proposes for a word may be written ({"take": bool, "why": ...}). The check's expected
    reading is OpenJTalk's, which is wrong now and then (帰す=きす, 無人=ぶにん, 降り=ぶり in the first run); it is not taken
    when the recogniser wrote the word itself (the voice said it so that the word was heard), when OpenJTalk reads it
    one way alone and another way in the line (ambiguous), or, for a word with okurigana, when the recogniser wrote
    another word with the same okurigana that sounds as the voice did there (返す for 帰す, 履かせ for 吐かせ: the voice
    said a real word, the expectation was wrong). `other_words`: [(surface, kana)] of the recogniser's words in kanji
    with the word's okurigana."""
    exp = kata_to_hira(expected or "")
    if word and word in (whisper or ""):
        return {"take": False, "why": "the recogniser wrote the word itself", "heard": heard}
    if alone and in_context and kata_to_hira(alone) != kata_to_hira(in_context):
        return {"take": False, "why": f"OpenJTalk reads it {kata_to_hira(alone)} alone and {kata_to_hira(in_context)} in the line",
                "heard": heard}
    m = OKURIGANA.match(word or "")
    h = kata_to_hira(heard or "")
    if m and h and h != exp:
        for surf, kana in other_words or []:
            if surf != word and surf.endswith(m.group(1)) and kata_to_hira(kana) == h:
                return {"take": False, "why": f"the voice said {h} and the recogniser wrote {surf}, a word with the same okurigana",
                        "heard": heard}
    return {"take": True, "heard": heard}


def context_verdicts_with(items: list[dict], kana, morphs) -> list[dict]:
    """reading_verdict for each item ({id, text, word, expected, whisper}) with `kana(text)` (hiragana of a text) and
    `morphs(text)` ([(surface, hiragana)] of a text) supplied by OpenJTalk (or a stand-in in tests)."""
    out = []
    for it in items[:20_000]:
        try:
            text, word, exp = str(it.get("text") or ""), str(it.get("word") or ""), str(it.get("expected") or "")
            alone = kana(word)
            ctx = None
            i = text.find(word)
            ms = morphs(text) if i >= 0 else []
            if i >= 0 and "".join(s for s, _ in ms) == text:  # OpenJTalk kept the text as it is (else no positions)
                pos, parts, ok = 0, [], True
                for surf, rd in ms:
                    a, b = pos, pos + len(surf)
                    pos = b
                    if b <= i or a >= i + len(word):
                        continue
                    if a < i or b > i + len(word):
                        ok = False  # the word cuts a morpheme
                    parts.append(rd)
                ctx = "".join(parts) if ok and parts else None
            heard = ""
            wh = str(it.get("whisper") or "")
            if i >= 0:
                pre, post = kana(text[:i]), kana(text[i + len(word):])
                line = pre + kata_to_hira(exp) + post
                heard = heard_span(line, len(pre), len(pre) + len(kata_to_hira(exp)), kana(wh))
            others = []
            m = OKURIGANA.match(word)
            if m and wh:
                for x in re.findall(r"[一-鿿々〆ヵヶ]+" + re.escape(m.group(1)), wh)[:20]:
                    others.append((x, kana(x)))
            out.append(reading_verdict(word, exp, wh, alone, ctx, heard, others))
        except Exception as e:  # noqa: BLE001  a word that cannot be judged is not taken
            out.append({"take": False, "why": f"not judged: {type(e).__name__}"})
    return out


def context_main(inp: str, outp: str) -> int:
    """--context-check: run in the speech venv (pyopenjtalk) on a JSON list of items; writes the verdicts."""
    import pyopenjtalk  # noqa: WPS433

    def morphs(t):
        return [(w.get("string") or "", kata_to_hira(w.get("read") or "")) for w in pyopenjtalk.run_frontend(t)]

    def kana(t):
        return re.sub(r"[^ぁ-ゖー]", "", "".join(r for s, r in morphs(t) if r != "、" and s not in "、。，．！？!?…‥「」『』（）"))

    items = read_json(inp)
    write_json(outp, context_verdicts_with(items if isinstance(items, list) else [], kana, morphs))
    return 0


def suggest_asr_aliases(words: dict, max_samples: int = 5) -> dict:
    """Words of the reading dictionary whose recordings were heard right by the phoneme recogniser (evidence `ok`)
    while Whisper wrote something without the word's reading: candidates for check.asr_aliases."""
    out = {}
    for k, e in (words or {}).items() if isinstance(words, dict) else []:
        if not isinstance(e, dict) or not isinstance(k, str):
            continue
        rd = e.get("decision") if isinstance(e.get("decision"), str) and e.get("decision") not in ("", "-") else e.get("reading")
        rd = heard_kana(rd)
        if not rd:
            continue
        samples = []
        for ev in (e.get("evidence") or [])[:200] if isinstance(e.get("evidence"), list) else []:
            if not isinstance(ev, dict) or not ev.get("ok") or not isinstance(ev.get("whisper"), str):
                continue
            heard = heard_kana(ev["whisper"])
            if k in ev["whisper"] or rd in heard:
                continue
            # what Whisper wrote for the word: its kana with the kana of the line before and after the word cut off.
            # A transcript with a kanji the line does not have elsewhere wrote the word in kanji: not a sample
            text = ev.get("text") if isinstance(ev.get("text"), str) else ""
            i = text.find(k)
            if i < 0:
                continue
            pre, post = text[:i], text[i + len(k):]
            if any(re.match(r"[一-鿿々]", ch) and ch not in pre + post for ch in ev["whisper"]):
                continue
            pk, qk, part = heard_kana(pre), heard_kana(post), heard
            n = 0
            while n < min(len(pk), len(part)) and pk[n] == part[n]:
                n += 1
            part = part[n:]
            m = 0
            while m < min(len(qk), len(part)) and qk[len(qk) - 1 - m] == part[len(part) - 1 - m]:
                m += 1
            part = part[: len(part) - m] if m else part
            if not (0 < len(part) <= 3 * len(rd) + 2) or part == rd:
                continue
            samples.append({"line": ev.get("line"), "text": text, "whisper": ev["whisper"], "whisperKana": part,
                            "phonemesHeard": ev.get("heard")})
        if samples:
            out[k] = {"reading": rd, "confidence": e.get("confidence"), "samples": samples[:max_samples], "n": len(samples)}
    return out


def rounds_should_stop(rounds: list[dict], max_rounds: int) -> bool:
    """No further fix round: nothing flagged, the fix rounds used up, or the last check flagged no fewer lines than
    the one before (fixing more would not help)."""
    if not rounds:
        return False

    def n(r):
        return int(r.get("real", r.get("flagged")) or 0)

    last = rounds[-1]
    if not n(last):
        return True
    if len(rounds) > max(0, int(max_rounds)):
        return True
    if len(rounds) >= 2 and n(last) >= n(rounds[-2]):
        return True
    return False


def flatten_names(data) -> dict[str, str]:
    """{name: kana} from a names file that is either that or {"names": {...}, ...}."""
    d = data.get("names") if isinstance(data, dict) and isinstance(data.get("names"), dict) else data
    return {k: v for k, v in d.items() if isinstance(k, str) and isinstance(v, str) and k and v} if isinstance(d, dict) else {}


def resolve_ref(spec, candidates: dict, wav_dirs: list[str], base_dir: str) -> tuple[dict | None, str]:
    """A reference {refAudio (absolute), refText} from a candidate id or an explicit object; (None, why)."""
    if spec is None or spec == "":
        return None, "not decided"
    if isinstance(spec, str):
        c = candidates.get(spec)
        if not isinstance(c, dict):
            return None, f"no candidate {spec!r}"
        wav, text = c.get("wav"), c.get("refText")
    elif isinstance(spec, dict):
        wav, text = spec.get("refAudio"), spec.get("refText")
    else:
        return None, "neither a candidate id nor {refAudio, refText}"
    if not isinstance(wav, str) or not wav or not isinstance(text, str) or not text.strip():
        return None, "no audio or no text"
    tries = [wav] if os.path.isabs(wav) else [os.path.join(d, wav) for d in list(wav_dirs) + [base_dir]]
    for t in tries:
        if os.path.isfile(t):
            return {"refAudio": os.path.abspath(t).replace("\\", "/"), "refText": text}, ""
    return None, f"{wav} not found"


def speaker_refs(needed: list[str], narr: dict[str, str], picks: dict[str, dict]) -> tuple[dict, list[str]]:
    """apply_voices refs for the speakers of an episode: their own pick, a narrator its point of view's.
    Returns (refs, speakers without one)."""
    refs, missing = {}, []
    for sp in needed:
        src = narr.get(sp, sp)
        r = picks.get(src)
        if r:
            refs[sp] = dict(r)
        else:
            missing.append(sp)
    return refs, missing


def style_aliases(speakers: list[str], narr: dict[str, str], prefix: dict[str, str]) -> list[str]:
    out = []
    for sp in speakers:
        p = prefix.get(narr.get(sp, sp))
        if p:
            out.append(f"{sp}={p}")
    return out


def fill_mouths(script: dict, sprites: str) -> dict:
    """Mouth pictures from a flat folder (<base>_closed.png, _open, _a.._o, as mouth_frames.py writes them) put
    into every expression that has no openImage yet; in place. Returns counts."""
    st = {"expressions": 0, "had": 0, "filled": 0, "noVariants": [], "unnamed": []}
    chars = script.get("characters") if isinstance(script.get("characters"), dict) else {}
    for cid, c in list(chars.items())[:10_000]:
        exprs = c.get("expressions") if isinstance(c, dict) and isinstance(c.get("expressions"), dict) else {}
        for name, e in list(exprs.items())[:10_000]:
            if not isinstance(e, dict):
                continue
            st["expressions"] += 1
            if e.get("openImage"):
                st["had"] += 1
                continue
            img = e.get("image") if isinstance(e.get("image"), str) else ""
            m = re.match(r"^(.+?)(?:_closed)?\.png$", os.path.basename(img), re.I)
            if not m:
                st["unnamed"].append(f"{cid}/{name}")
                continue
            b = m.group(1)
            closed, opn = os.path.join(sprites, f"{b}_closed.png"), os.path.join(sprites, f"{b}_open.png")
            if not (os.path.isfile(closed) and os.path.isfile(opn)):
                if b not in st["noVariants"]:
                    st["noVariants"].append(b)
                continue
            e["image"] = os.path.abspath(closed).replace("\\", "/")
            e["openImage"] = os.path.abspath(opn).replace("\\", "/")
            v = {k: os.path.abspath(os.path.join(sprites, f"{b}_{k}.png")).replace("\\", "/") for k in "aiueo"
                 if os.path.isfile(os.path.join(sprites, f"{b}_{k}.png"))}
            if v:
                e["vowelImages"] = v
            st["filled"] += 1
    return st


RUBY = re.compile(r"｜([^｜《》]+)《([^《》]*)》")


def ruby_parts(s: str) -> list[tuple[str, str | None]]:
    """A reading split into (text, None) and (base, kana) for each ｜base《kana》."""
    out, pos = [], 0
    for m in RUBY.finditer(s):
        if m.start() > pos:
            out.append((s[pos:m.start()], None))
        out.append((m.group(1), m.group(2)))
        pos = m.end()
    if pos < len(s):
        out.append((s[pos:], None))
    return out


def ruby_base(s: str) -> str:
    return "".join(t for t, _ in ruby_parts(s))


def put_ruby(s: str, surface: str, kana: str, before: str = "") -> str | None:
    """`s` (a reading with ruby) with `surface` (found in its base text, after `before` when given) as one
    ｜surface《kana》; a ruby that overlaps it is taken out (the part of its base outside the surface stays as text).
    None when the surface is not there."""
    if not surface or not kana:
        return None
    base = ruby_base(s)
    i = base.find(before + surface) if before else base.find(surface)
    if i < 0:
        return None
    i += len(before)
    j = i + len(surface)
    toks: list[tuple[float, str]] = [(i + 0.5, f"｜{surface}《{kana}》")]
    pos = 0
    for t, k in ruby_parts(s):
        a, b = pos, pos + len(t)
        pos = b
        if k is not None and (b <= i or a >= j):
            toks.append((a, f"｜{t}《{k}》"))
            continue
        if a < i:
            toks.append((a, t[: min(b, i) - a]))
        if b > j:
            toks.append((max(a, j), t[max(a, j) - a:]))
    return "".join(x for _, x in sorted(toks, key=lambda z: z[0]))

def apply_fixed(script: dict, fixed: dict) -> dict:
    """Fixed readings of lines ({line id: [[surface, kana(, before)]]}) written into their `reading`, over whatever is
    there (the dictionary's and the checks' readings); in place. Returns {"applied": [ids], "missing": [id/surface]}."""
    st = {"applied": [], "missing": []}
    for _, l in iter_lines(script):
        pats = fixed.get(l.get("id")) if isinstance(l.get("id"), str) else None
        if not pats or not to_synthesize(l):
            continue
        rd = l.get("reading") if isinstance(l.get("reading"), str) and l.get("reading").strip() else str(l.get("text") or "")
        if ruby_base(rd) != str(l.get("text") or "") and not RUBY.search(rd):
            rd = str(l.get("text") or "")  # a reading written out in kana: start from the text
        for p in pats:
            if not isinstance(p, (list, tuple)) or len(p) < 2:
                continue
            new = put_ruby(rd, str(p[0]), str(p[1]), str(p[2]) if len(p) > 2 and p[2] else "")
            if new is None:
                st["missing"].append(f"{l['id']}/{p[0]}")
                continue
            rd = new
        if rd != l.get("reading"):
            l["reading"] = rd
        st["applied"].append(l["id"])
    return st


def fixed_surfaces(fixed: dict) -> dict[str, list[str]]:
    return {k: [str(p[0]) for p in v if isinstance(p, (list, tuple)) and p] for k, v in (fixed or {}).items() if isinstance(v, list)}


def merge_readings(script: dict, donor: dict) -> dict:
    """`reading` of the lines to synthesize taken from another version of the script by line id, only where the
    text is the same; in place. Returns counts."""
    by_id = {}
    for _, l in iter_lines(donor):
        if isinstance(l.get("id"), str):
            by_id[l["id"]] = l
    st = {"taken": 0, "textDiffers": 0, "notInDonor": 0}
    for _, l in iter_lines(script):
        if not to_synthesize(l) or not isinstance(l.get("id"), str):
            continue
        d = by_id.get(l["id"])
        if d is None:
            st["notInDonor"] += 1
            continue
        if d.get("text") != l.get("text"):
            st["textDiffers"] += 1
            continue
        rd = d.get("reading")
        if isinstance(rd, str) and rd.strip() and len(rd) <= 4000:
            l["reading"] = rd
            st["taken"] += 1
    return st


def fill_args(template: list, values: dict[str, str]) -> list[str]:
    out = []
    for a in template if isinstance(template, list) else []:
        a = str(a)
        for k, v in values.items():
            a = a.replace("{" + k + "}", v)
        out.append(a)
    return out


def gpu_reason(smi: str, percent: int, mib: int) -> str:
    """Why the GPU is busy from `nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader,nounits`."""
    line = (smi or "").strip().splitlines()[0] if (smi or "").strip() else ""
    parts = [x.strip() for x in line.split(",")]
    try:
        util, used = int(float(parts[0])), int(float(parts[1]))
    except (ValueError, IndexError):
        return ""
    if util >= percent or used >= mib:
        return f"the GPU is in use ({util} %, {used} MiB)"
    return ""


def gpu_apps_reason(apps: str, own: set[int], mib: int) -> str:
    """Why from `nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv,noheader,nounits`:
    another process holding at least `mib` MiB."""
    for line in (apps or "").strip().splitlines()[:200]:
        parts = [x.strip() for x in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            pid, used = int(parts[0]), int(float(parts[2]))
        except ValueError:
            continue
        if pid not in own and used >= mib:
            return f"{os.path.basename(parts[1])} (pid {pid}) holds {used} MiB of the GPU"
    return ""


def speech_processes(procs: list[dict], patterns: list[str], own: set[int]) -> list[str]:
    """Processes (not ours) whose command line synthesizes or recognises speech: "pid: command"."""
    rx = []
    for p in patterns:
        try:
            rx.append(re.compile(p, re.I))
        except re.error:
            continue
    out = []
    for p in procs[:20_000]:
        if not isinstance(p, dict):
            continue
        pid, cmd = p.get("ProcessId"), p.get("CommandLine")
        if not isinstance(cmd, str) or not isinstance(pid, int) or pid in own or "series_run" in cmd:
            continue
        if any(r.search(cmd) for r in rx):
            out.append(f"{pid}: {cmd[:160]}")
    return out


def scratch_slots(disk_free: int, ram_free: int | None, per_gb: float, reserve_disk_gb: float, reserve_ram_gb: float,
                  in_use: int, cap: int) -> int:
    """How many more exports the RAM disk takes now: its free space and the free memory (a RAM disk fills the
    memory as it is written), less what the exports already on it will still write, at most `cap` in all."""
    per = max(0.1, float(per_gb)) * 2**30
    by_disk = int((disk_free - float(reserve_disk_gb) * 2**30) // per)
    by_ram = int((ram_free - float(reserve_ram_gb) * 2**30) // per) if isinstance(ram_free, int) else by_disk
    return max(0, min(by_disk - in_use, by_ram - in_use, int(cap) - in_use))


def simulate(gpu: list[float], cpu: list[float], lanes: int) -> tuple[float, list[float]]:
    """End time of a run: the GPU lane takes the episodes one after the other, `lanes` CPU lanes start an
    episode when it is spoken and a lane is free. Returns (end, end of each episode)."""
    t, spoken = 0.0, []
    for g in gpu:
        t += max(0.0, g)
        spoken.append(t)
    free = [0.0] * max(1, lanes)
    ends = []
    for i, c in enumerate(cpu):
        k = min(range(len(free)), key=lambda j: free[j])
        start = max(free[k], spoken[i] if i < len(spoken) else t)
        free[k] = start + max(0.0, c)
        ends.append(free[k])
    return (max(ends) if ends else t), ends


def rate_for(rates: dict, batch) -> float:
    """Synthesized lines a second for a batch size (the nearest measured one below it)."""
    known = []
    for k, v in (rates or {}).items():
        try:
            if str(k).isdigit() and float(v) > 0:
                known.append((int(k), float(v)))
        except (TypeError, ValueError):
            continue
    known.sort()
    b = int(batch) if isinstance(batch, int) and batch > 0 else 1
    best = known[0][1] if known else 0.1
    for k, v in known:
        if k <= b:
            best = v
    return best


def estimate_episode(synth: int, est: dict, batch, rates: dict | None = None, rounds: int = 2) -> tuple[float, float]:
    """(GPU seconds, CPU seconds at one lane) of an episode with `synth` lines to synthesize."""
    rates = rates if rates is not None else est.get("synth_lines_per_second", {})
    b = int(batch) if isinstance(batch, int) and batch > 0 else 1
    shares = est.get("misread_share", [0.34, 0.064])
    asr = max(0.01, float(est.get("asr_lines_per_second", 1.2)))
    load = float(est.get("model_load_seconds", 140))
    # the measured rates of a whole synthesis include its model load; a fix round of a few lines is mostly load
    g = synth / rate_for(rates, b) + synth / asr
    for sh in list(shares)[: max(0, int(rounds))]:  # each fix round: the changed lines again (a smaller batch), all checked again
        try:
            left = synth * float(sh)
        except (TypeError, ValueError):
            break
        if left < 0.5:
            break
        g += load + left / rate_for(rates, max(1, min(b, int(left)))) + synth / asr
    c = float(est.get("build_seconds", 9)) + float(est.get("check_seconds", 0)) + float(est.get("export_seconds", 699))
    return g, c


def fmt_secs(s) -> str:
    try:
        s = int(s)
    except (TypeError, ValueError):
        return "-"
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def stage_key(files: dict[str, str | None], params) -> str:
    h = hashlib.sha256(json.dumps({"files": files, "params": params}, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8"))
    return h.hexdigest()


class Hasher:
    """SHA-256 of files, remembered by (size, mtime)."""

    def __init__(self):
        self.memo: dict[str, tuple[int, int, str]] = {}
        self.lock = threading.Lock()

    def sha(self, path: str | None) -> str | None:
        if not path:
            return None
        try:
            st = os.stat(path)
        except OSError:
            return None
        if not os.path.isfile(path):
            return "dir"
        if st.st_size > BIG_FILE:
            # an mp4 of 1-2 GB on a busy hard disk: its size and time say enough (reading it would take minutes)
            return f"size {st.st_size} mtime {st.st_mtime_ns}"
        key = os.path.abspath(path)
        with self.lock:
            m = self.memo.get(key)
            if m and m[0] == st.st_size and m[1] == st.st_mtime_ns:
                return m[2]
        h = hashlib.sha256()
        try:
            with open(path, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
        except OSError:
            return None
        d = h.hexdigest()
        with self.lock:
            self.memo[key] = (st.st_size, st.st_mtime_ns, d)
        return d


def read_json(path: str, cap: int = MAX_SCRIPT_BYTES):
    if os.path.getsize(path) > cap:
        raise ValueError(f"{path}: larger than {cap} bytes")
    with io.open(path, encoding="utf-8-sig") as f:  # a config saved by Notepad / PowerShell starts with a BOM
        return json.load(f)


def try_json(path: str | None):
    try:
        return read_json(path) if path else None
    except (OSError, ValueError):
        return None


def write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=1))
    for i in range(5):  # a reader (a viewer of status.json) may hold the file for a moment on Windows
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.2 * (i + 1))
    os.replace(tmp, path)


def cli_result(text: str) -> dict:
    """The result object of `filmcraft-cli exec` (its stdout)."""
    try:
        r = json.loads(text)
    except ValueError:
        # the JSON may follow other output: take the last object that parses
        for line in reversed((text or "").strip().splitlines()):
            try:
                r = json.loads(line)
                break
            except ValueError:
                continue
        else:
            return {}
    if isinstance(r, dict) and isinstance(r.get("result"), dict):
        return r["result"]
    return r if isinstance(r, dict) else {}


def last_json_line(text: str) -> dict:
    for line in reversed((text or "").strip().splitlines()):
        try:
            v = json.loads(line)
        except ValueError:
            continue
        if isinstance(v, dict):
            return v
    return {}


def build_steps(r: dict) -> dict[str, dict]:
    """The steps of an anime.run result by name."""
    out = {}
    for s in (r.get("steps") if isinstance(r, dict) and isinstance(r.get("steps"), list) else [])[:50]:
        if isinstance(s, dict) and isinstance(s.get("step"), str):
            out[s["step"]] = s
    return out


def labels_to_review(rows: list[list[str]]) -> int:
    """Label lines worth a second look (as episode_run.labels_to_review: punctuation-only labels on
    sarcastic words). Only counted here; the words are the first series'."""
    rx = re.compile(r"ほぉ|へぇ|ふーん|ふぅん|ほう、|やれやれ|ったく|なんだと|いい性格|大したもん|結構なこと|ご苦労")
    n = 0
    for r in rows[:MAX_LINES]:
        if len(r) >= 6 and r[4] == "text" and r[2] in ("問い", "静か", "普通") and rx.search(r[5]):
            n += 1
    return n


# ---------------------------------------------------------------- errors

class StageError(Exception):
    """The stage failed for this episode; the other episodes go on."""


class LaneStop(Exception):
    """Nothing more can run on this lane (a full disk or a GPU that stays busy past the wait)."""


class Blocked(Exception):
    """An earlier stage belongs to a lane that is not running in this run."""


class Stopped(Exception):
    """The STOP file is there."""


# ---------------------------------------------------------------- the run

class Episode:
    def __init__(self, run: "Series", ep: int):
        self.run = run
        self.ep = ep
        self.tag = f"ep{ep:02d}"
        self.work = os.path.join(run.c["work_root"], self.tag)
        self.tts = os.path.join(self.work, "tts")
        self.state_path = os.path.join(self.work, f"{self.tag}.state.json")
        self.lock = threading.Lock()
        loaded = try_json(self.state_path)
        self.state = loaded if isinstance(loaded, dict) and isinstance(loaded.get("stages"), dict) else {"episode": ep, "stages": {}}
        self.current: str | None = None
        self.lane: str | None = None
        self.outcome: str | None = None  # done / failed / blocked / stopped
        self.error: str | None = None
        self.forced: set[str] = set()  # stages already redone for --force in this run
        self.legacy_keys: dict[str, list[str]] = {}  # stage -> keys its inputs had before (key_of)
        self.prev_stage: dict[str, dict] = {}  # stage -> its record before it was run again in this run
        self.slot = {"prep": 0, "cpu": 0}

    def f(self, name: str, ext: str = "fcscript.json") -> str:
        return os.path.join(self.work, f"{self.tag}.{name}.{ext}")

    def st(self, stage: str) -> dict:
        s = self.state["stages"].get(stage)
        return s if isinstance(s, dict) else {}

    def info(self, stage: str) -> dict:
        i = self.st(stage).get("info")
        return i if isinstance(i, dict) else {}

    def save(self):
        if self.run.dry:
            return
        with self.lock:
            write_json(self.state_path, self.state)

    def log(self, msg: str):
        self.run.log(f"{self.tag} {msg}", self if not self.run.dry else None)


class Series:
    def __init__(self, config: dict, *, fake: bool = False, dry: bool = False, only=None, lanes=None, force=(), from_stage=None,
                 allow_stale_cli=False, ignore_gpu=False, stages: dict | None = None, out=None, probe=None):
        self.c = config
        self.fake = fake
        self.dry = dry
        self.eps = [Episode(self, e) for e in (only or list(range(1, int(config.get("episodes", 34)) + 1)))]
        self.lanes = list(lanes or LANES)
        self.force = set(force or ())
        if from_stage:
            self.force |= set(STAGES[STAGES.index(from_stage):])
        self.allow_stale_cli = allow_stale_cli
        self.ignore_gpu = ignore_gpu
        self.impl = dict(DEFAULT_STAGES)
        self.impl.update(stages or {})
        self.hasher = Hasher()
        self.status_dir = config.get("status_dir") or config["out_dir"]
        self.lock = threading.RLock()
        self.own: set[int] = set()
        self.t0 = time.time()
        self.out = out or sys.stdout
        self.probe = probe or SystemProbe()
        self.scratch_users = 0
        self.lane_state: dict[str, dict] = {}
        self.events: list[str] = []
        self.stop_reason: str | None = None
        self.names_flat = os.path.join(config["work_root"], "names.flat.json")
        self.picks: dict = {}
        self.pick_problems: dict = {}
        self.styles_resolved: dict = {}
        self.style_problems: dict = {}
        self.styles_path = os.path.join(config["work_root"], "styles.resolved.json")
        # the names the reading check and its fixes use: the names file and the reading dictionary (high / middle)
        self.check_names_path = os.path.join(config["work_root"], "check_names.json")
        self.dict_names: dict[str, str] = {}
        # the reading checks on a lane of their own, beside the next synthesis (config overlap)
        ov = config.get("overlap") if isinstance(config.get("overlap"), dict) else {}
        self.overlap = bool(ov.get("enabled")) and "gpu" in self.lanes
        self.overlap_hold = False  # a synthesis ran out of memory: no check beside a synthesis from then on
        self.gpu_jobs = 0  # our own synthesis and checks running now
        self.synth_running = 0

    # ------------------------------------------------------------ logging and status

    def log(self, msg: str, ep: Episode | None = None):
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        with self.lock:
            try:
                self.out.write(line + "\n")
                self.out.flush()
            except (OSError, ValueError):
                pass
            if self.dry:
                return
            for p in ([os.path.join(ep.work, f"{ep.tag}.log")] if ep else []) + [os.path.join(self.status_dir, "series_run.log")]:
                try:
                    os.makedirs(os.path.dirname(p), exist_ok=True)
                    with io.open(p, "a", encoding="utf-8") as f:
                        f.write(line + "\n")
                except OSError:
                    pass

    def event(self, msg: str):
        with self.lock:
            self.events = (self.events + [f"{time.strftime('%H:%M:%S')} {msg}"])[-40:]
        self.log(msg)

    def stopped(self) -> bool:
        return os.path.isfile(os.path.join(self.status_dir, "STOP"))

    # ------------------------------------------------------------ subprocesses

    def env(self) -> dict:
        e = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        tmp = self.c.get("tmp_dir")
        if tmp:
            try:
                os.makedirs(os.path.join(tmp, "tmp"), exist_ok=True)
                e["TEMP"] = e["TMP"] = os.path.join(tmp, "tmp")
            except OSError:
                pass
        return e

    def call(self, ep: Episode, args: list[str], out: str | None = None, env: dict | None = None) -> str:
        """Run a tool in the episode's folder; its stdout to `out` (and the return value), stderr to `out`.err.
        Raises StageError."""
        e = self.env()
        e.update(env or {})
        timeout = max(60.0, float(self.c.get("stage_timeout_minutes", 300)) * 60)
        os.makedirs(ep.work, exist_ok=True)
        try:
            p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=e, cwd=ep.work)
        except OSError as x:
            raise StageError(f"cannot start {os.path.basename(args[0])}: {x}") from x
        with self.lock:
            self.own.add(p.pid)
        try:
            so, se = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as x:
            p.kill()  # our own child only
            so, se = p.communicate()
            raise StageError(f"{os.path.basename(args[0])} ran longer than {timeout / 60:.0f} min") from x
        finally:
            with self.lock:
                self.own.discard(p.pid)
        so_t = so.decode("utf-8", errors="replace")
        se_t = se.decode("utf-8", errors="replace")
        if out:
            with io.open(out, "w", encoding="utf-8", newline="\n") as f:
                f.write(so_t)
            with io.open(out + ".err", "w", encoding="utf-8", newline="\n") as f:
                f.write(se_t[-200_000:])
        if p.returncode != 0:
            name = os.path.basename(args[3] if len(args) > 3 and args[1:3] == ["-X", "utf8"] else args[0])
            raise StageError(f"{name}: exit {p.returncode}: {se_t.strip()[-600:] or so_t.strip()[-300:]}")
        return so_t

    def tool(self, name: str) -> str:
        return str((self.c.get("tools") or {}).get(name) or os.path.join(BURST, f"{name}.py"))

    def py(self, ep: Episode, tool: str, *args: str, out: str | None = None, python: str | None = None) -> str:
        return self.call(ep, [python or self.c["python"], "-X", "utf8", tool, *args], out)

    def cli(self, ep: Episode, cmd: str, params: dict, out: str, pre: list[str] | None = None, env: dict | None = None) -> dict:
        o = self.call(ep, [self.c["cli"], "--compact", *(pre or []), "exec", cmd, json.dumps(params, ensure_ascii=False)], out, env)
        return cli_result(o)

    # ------------------------------------------------------------ checks

    def check_cli(self) -> str:
        """Why the CLI cannot be used, or ""."""
        cli = self.c.get("cli") or ""
        if not os.path.isfile(cli):
            return f"no filmcraft-cli at {cli}"
        try:
            built = os.path.getmtime(cli)
        except OSError:
            return ""
        newer, seen = [], 0
        repo = self.c.get("cli_repo") or REPO
        for rel in self.c.get("cli_sources") or []:
            try:
                m = os.path.getmtime(os.path.join(repo, rel))
            except OSError:
                continue
            seen += 1
            if m > built:
                newer.append(rel)
        if newer:
            return (f"{cli} was built {time.strftime('%Y-%m-%d %H:%M', time.localtime(built))}, before {', '.join(newer)} "
                    f"changed in {repo}: it would read the scripts by old rules (build it again, or --allow-stale-cli)")
        if not seen:
            self.event(f"note: none of the CLI's sources found in {repo}: its age is not checked")
        return ""

    def check_tts(self) -> str:
        """Why the synthesizer script cannot take the batch, or ""."""
        b = self.c.get("batch")
        if not isinstance(b, int) or b <= 1:
            return ""
        ts = self.c.get("tts_script")
        if not ts:
            return f"batch {b} needs tts_script (the filmcraft_tts.py that knows --batch)"
        try:
            with io.open(ts, encoding="utf-8", errors="replace") as f:
                text = f.read(2_000_000)
        except OSError as e:
            return f"cannot read tts_script {ts}: {e}"
        if '"--batch"' not in text and "'--batch'" not in text:
            return f"{ts} does not know --batch: batch {b} would be ignored (point tts_script at the CLI's tree, or --batch 1)"
        return ""

    def free_gb(self, path: str) -> float | None:
        p = path
        while p and not os.path.exists(p):
            q = os.path.dirname(p)
            if q == p:
                break
            p = q
        v = self.probe.free(p or path)
        return None if v is None else v / 2**30

    def room(self, *which: str) -> str:
        """Why there is no room to start an episode now, or ""."""
        d = self.c.get("disk", {})
        for w in which:
            if w == "work":
                path, need, what = self.c["work_root"], float(d.get("min_free_gb_work", 10)), "work"
            elif w == "out":
                path, need, what = self.c["out_dir"], float(d.get("min_free_gb_out", 20)), "output"
            elif w == "tmp" and self.c.get("tmp_dir"):
                path, need, what = self.c["tmp_dir"], float(d.get("min_free_gb_tmp", 1)), "temporary"
            else:
                continue
            free = self.free_gb(path)
            if free is not None and free < need:
                return f"the {what} folder {path} has {free:.1f} GB free, less than {need:g} GB"
        return ""

    def wait_room(self, ep: Episode, lane: str, *which: str):
        """Wait until the folders have room (a lane starts no new episode without it)."""
        d = self.c.get("disk", {})
        deadline = time.time() + float(d.get("wait_minutes", 720)) * 60
        said = False
        while True:
            why = self.room(*which)
            if not why:
                if said:
                    ep.log("room again: going on")
                return
            if self.stopped():
                raise Stopped()
            if time.time() >= deadline:
                raise LaneStop(f"{why}: still so after {d.get('wait_minutes', 720)} min")
            self.set_lane(lane, ep, None, f"waiting for room: {why}")
            if not said:
                self.event(f"{ep.tag} {lane}: waiting for room ({why})")
                said = True
            time.sleep(max(0.01, float(d.get("poll_seconds", 60))))

    def load_fixed(self) -> dict:
        """The fixed readings file (readings.fixed): {"lines": {line id: {"episode": n, "patches": [[surface, kana(, before)]]}}}."""
        p = (self.c.get("readings") or {}).get("fixed")
        d = try_json(p) if isinstance(p, str) and p else None
        lines = d.get("lines") if isinstance(d, dict) and isinstance(d.get("lines"), dict) else {}
        return {k: v for k, v in lines.items() if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("patches"), list)}

    def fixed_for(self, ep: Episode) -> dict:
        """{line id: patches} of the fixed readings of this episode."""
        if not hasattr(self, "_fixed"):
            self._fixed = self.load_fixed()
        return {k: v["patches"] for k, v in self._fixed.items() if v.get("episode") == ep.ep}

    def context_judge(self, ep: Episode):
        """A judge for sift_check that runs context_main in the speech venv (OpenJTalk), or None (fake runs, check_guard
        off)."""
        if self.fake or not self.c.get("check_guard", True):
            return None

        def judge(items):
            d = os.path.join(ep.work, "ctx")
            os.makedirs(d, exist_ok=True)
            i, o = os.path.join(d, "items.json"), os.path.join(d, "verdicts.json")
            write_json(i, items)
            self.call(ep, [self.c["tts_python"], "-I", "-X", "utf8", os.path.abspath(__file__), "--context-check", i, o], ep.f("ctx", "stdout.txt"))
            v = try_json(o)
            return v if isinstance(v, list) and len(v) == len(items) else [{"take": False, "why": "no verdict"} for _ in items]

        return judge

    def synth_vram_cap(self) -> float:
        """GB the synthesizer may hold while checks run beside it (0: no cap)."""
        ov = self.c.get("overlap") if isinstance(self.c.get("overlap"), dict) else {}
        b = self.c.get("batch")
        try:
            cap = float(ov.get("synth_vram_gb") or 0)
        except (TypeError, ValueError):
            cap = 0.0
        return cap if self.overlap and isinstance(b, int) and b > 1 and cap > 0 else 0.0

    def tts_wrapper(self) -> str:
        """A filmcraft_tts.py that caps the GPU memory of the real one (SERIES_TTS_TARGET) at SERIES_TTS_VRAM_GB and runs
        it. Same file name: the CLI's cache keys hold the synthesizer's file name, not its folder."""
        path = os.path.join(self.c["work_root"], "tts_cap", "filmcraft_tts.py")
        text = TTS_WRAPPER
        try:
            with io.open(path, encoding="utf-8") as f:
                if f.read() == text:
                    return path
        except OSError:
            pass
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with io.open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return path

    def note_oom(self, ep: Episode, out: str):
        """A synthesis whose batches ran out of memory and were split: checks no longer run beside a synthesis."""
        text = ""
        for p in (out, out + ".err"):
            try:
                with io.open(p, encoding="utf-8", errors="replace") as f:
                    text += f.read(2_000_000)
            except OSError:
                pass
        if re.search(r"out of memory|split and retried|OutOfMemory", text, re.I) and not self.overlap_hold:
            self.overlap_hold = True
            self.event(f"{ep.tag}: the synthesis ran out of GPU memory (batches split): from now on no check runs beside a synthesis")

    def own_tree(self, procs: list[dict]) -> set[int]:
        """Our process and every process started under it or under our children (the synthesizer the CLI starts)."""
        with self.lock:
            roots = set(self.own) | {os.getpid()}
        kids: dict[int, list[int]] = {}
        for p in procs[:20_000]:
            if isinstance(p, dict) and isinstance(p.get("ProcessId"), int) and isinstance(p.get("ParentProcessId"), int):
                kids.setdefault(p["ParentProcessId"], []).append(p["ProcessId"])
        out, todo = set(roots), list(roots)
        while todo and len(out) < 10_000:
            for k in kids.get(todo.pop(), []):
                if k not in out:
                    out.add(k)
                    todo.append(k)
        return out

    def gpu_busy(self) -> str:
        g = self.c.get("gpu", {})
        procs = self.probe.processes()
        own = self.own_tree(procs)
        why = ""
        with self.lock:
            ours = self.gpu_jobs
        if not ours:  # the load and memory are ours while our own synthesis or check runs
            why = gpu_reason(self.probe.smi(), int(g.get("busy_percent", 50)), int(g.get("busy_mib", 8000)))
        if not why:
            why = gpu_apps_reason(self.probe.apps(), own, int(g.get("app_mib", 1000)))
        procs = speech_processes(procs, list(g.get("patterns") or GPU_PATTERNS), own)
        if procs:
            why = (why + "; " if why else "") + "speech processes running: " + " | ".join(procs[:3])
        return why

    def wait_gpu(self, ep: Episode, what: str = "synthesis"):
        if self.ignore_gpu or (self.fake and not (self.c.get("fake") or {}).get("check_gpu")):
            return
        g = self.c.get("gpu", {})
        deadline = time.time() + float(g.get("max_wait_minutes", 720)) * 60
        said = False
        while True:
            why = self.gpu_busy()
            if not why:
                return
            if g.get("policy") != "wait":
                raise LaneStop(f"{why}: {what} would be many times slower. The other job is not stopped by this tool; "
                               "wait for it, or pass --ignore-gpu")
            if time.time() >= deadline:
                raise LaneStop(f"{why}: still busy after {g.get('max_wait_minutes')} min")
            if self.stopped():
                raise Stopped()
            self.set_lane("gpu", ep, "speak", f"waiting for the GPU: {why}")
            if not said:
                ep.log(f"speak: waiting for the GPU before {what} ({why})")
                said = True
            time.sleep(max(0.01, float(g.get("poll_seconds", 60))))

    # ------------------------------------------------------------ stages

    def source(self, ep: Episode) -> str:
        """The script the episode starts from."""
        return os.path.join(self.c["input_dir"], self.c["input_pattern"].format(ep=ep.ep))

    def synth_count(self, ep: Episode) -> int:
        """Lines to synthesize: from the fetch stage, else counted in the source once."""
        n = ep.info("fetch").get("synthLines")
        if isinstance(n, int):
            return n
        n = getattr(ep, "_synth", None)
        if n is None:
            try:
                n = len(synth_lines(read_json(self.source(ep))))
            except (OSError, ValueError):
                n = 217
            ep._synth = n
        return n

    def stage_conf(self, name: str) -> dict:
        s = (self.c.get("stages") or {}).get(name)
        return s if isinstance(s, dict) else {}

    def input_of(self, ep: Episode, name: str) -> str:
        """The script a stage starts from."""
        d = (self.c.get("stage_input_dirs") or {}).get(name)
        if d or name == STAGES[0]:
            return os.path.join(d or self.c["input_dir"], self.c["input_pattern"].format(ep=ep.ep))
        prev = STAGES[STAGES.index(name) - 1]
        p = ep.st(prev).get("script")
        if not p:
            raise StageError(f"{name}: the stage before it ({prev}) has no output")
        return p

    def fresh(self, ep: Episode, name: str, key: str) -> bool:
        s = ep.st(name)
        if name in self.force and name not in ep.forced:
            return False  # a forced stage is redone once in a run, not every time it is looked at
        if s.get("status") not in ("done", "skipped"):
            return False
        if s.get("key") != key:
            # a key made before the work folder moved (config moved_from) is the same key: it is brought up to date
            if s.get("key") not in (ep.legacy_keys.get(name) or []):
                return False
            s["key"] = key
        return all(os.path.exists(o) for o in (s.get("outputs") or []))

    def work_rel(self, path: str) -> str:
        """A path for a stage key: inside the work folder as `<work>/…` (so a moved work folder keeps its keys),
        else absolute with forward slashes."""
        a = os.path.abspath(path).replace("\\", "/")
        root = os.path.abspath(self.c["work_root"]).replace("\\", "/").rstrip("/")
        if a.lower().startswith(root.lower() + "/"):
            return "<work>" + a[len(root):]
        return a

    def key_of(self, ep: Episode, name: str) -> tuple[str, str, str]:
        """(input script, key, reason to skip) of a stage as things are now."""
        inp = self.input_of(ep, name)
        if not os.path.isfile(inp) and not self.dry:
            raise StageError(f"{name}: no input {inp}")
        conf = self.stage_conf(name)
        skip = ""
        if conf.get("enabled") is False:
            skip = ("unimplemented (needs work): " if conf.get("unimplemented") else "left out: ") + str(conf.get("reason") or "")
        files, params, pend = self.impl[name].inputs(self, ep, inp) if not skip else ({}, {}, "")
        skip = skip or pend
        files = dict(files)
        files[inp] = self.hasher.sha(inp)
        rel = {self.work_rel(k): v for k, v in files.items()}
        extra = {"params": params, "skip": skip, "fake": self.fake}
        key = stage_key(rel, extra)
        # the keys the same inputs had in a work folder the run was moved from (absolute paths then)
        legacy = []
        for old in self.c.get("moved_from") or []:
            if isinstance(old, str) and old:
                o = os.path.abspath(old).replace("\\", "/").rstrip("/")
                legacy.append(stage_key({(o + k[len("<work>"):]) if k.startswith("<work>") else k: v for k, v in rel.items()}, extra))
        legacy.append(stage_key({os.path.abspath(k).replace("\\", "/"): v for k, v in files.items()}, extra))  # keys before <work>
        ep.legacy_keys[name] = legacy
        return inp, key, skip

    def ensure(self, ep: Episode, upto: str, lane: str):
        """Bring every stage of `ep` up to `upto` up to date, running those of `lane`."""
        for name in STAGES[: STAGES.index(upto) + 1]:
            if self.stopped():
                raise Stopped()
            inp, key, skip = self.key_of(ep, name)
            if self.fresh(ep, name, key):
                continue
            if LANE_OF[name] != lane:
                # an input of a prep stage changed after the prep lane passed (a reading folder written meanwhile):
                # the later lane redoes it itself (quick, no GPU); a GPU stage is never run on another lane
                if not (LANE_OF[name] == "prep" and "prep" in self.lanes):
                    raise Blocked(f"{name} is not up to date and the {LANE_OF[name]} lane is not running it")
                ep.log(f"{name}: its input changed after the prep lane; redone on the {lane} lane")
            if name in self.force:
                ep.forced.add(name)
                if name == "speak":
                    ep.state.pop("speakProgress", None)
            self.run_stage(ep, name, inp, key, skip, lane)

    def run_stage(self, ep: Episode, name: str, inp: str, key: str, skip: str, lane: str | None = None):
        ep.current = name
        lane = lane or LANE_OF[name]
        self.set_lane(lane, ep, name, "running")
        os.makedirs(ep.work, exist_ok=True)
        t = time.time()
        if ep.st(name).get("status") == "done":
            ep.prev_stage[name] = dict(ep.st(name))
        ep.state["stages"][name] = {"status": "running", "key": key, "started": time.strftime("%Y-%m-%d %H:%M:%S"), "t0": round(t, 3),
                                    "lane": self.lane_name(lane, ep)}
        ep.save()
        self.write_status()
        try:
            if skip:
                res = {"script": inp, "outputs": [], "warnings": 1 if skip.startswith(("pending", "unimplemented")) else 0, "note": skip}
                ep.log(f"{name}: skipped ({skip})")
            else:
                ep.log(f"{name}: running")
                res = self.impl[name].run(self, ep, inp) or {}
        except (StageError, LaneStop, Stopped, Blocked) as e:
            ep.state["stages"][name] = {"status": "failed", "key": key, "error": str(e), "seconds": round(time.time() - t, 1),
                                        "t0": round(t, 3), "t1": round(time.time(), 3)}
            ep.save()
            raise
        except Exception as e:  # noqa: BLE001  a bug in a stage fails this episode, not the run
            ep.state["stages"][name] = {"status": "failed", "key": key, "error": f"{type(e).__name__}: {e}", "seconds": round(time.time() - t, 1),
                                        "t0": round(t, 3), "t1": round(time.time(), 3)}
            ep.save()
            raise StageError(f"{name}: {type(e).__name__}: {e}") from e
        script = res.get("script") or inp
        outputs = [o for o in [script] + list(res.get("outputs") or []) if o]
        t1 = time.time()
        rec = {"status": "skipped" if skip else "done", "key": key, "script": script, "outputs": outputs,
               "outputSha256": self.hasher.sha(script), "seconds": round(t1 - t, 1), "warnings": int(res.get("warnings") or 0),
               "started": ep.st(name).get("started"), "ended": time.strftime("%Y-%m-%d %H:%M:%S"), "t0": round(t, 3), "t1": round(t1, 3),
               "lane": self.lane_name(lane, ep)}
        for k in ("note", "info"):
            if res.get(k):
                rec[k] = res[k]
        ep.state["stages"][name] = rec
        ep.save()
        dest = (self.c.get("copy_outputs") or {}).get(name)
        if dest and not skip and os.path.isfile(script):
            os.makedirs(dest, exist_ok=True)
            shutil.copyfile(script, os.path.join(dest, self.c["input_pattern"].format(ep=ep.ep)))
        ep.log(f"{name}: {rec['status']} in {rec['seconds']} s, warnings {rec['warnings']}")
        self.write_status()

    # ------------------------------------------------------------ lanes

    def lane_name(self, lane: str, ep: Episode | None, slot: int | None = None) -> str:
        if slot is None:
            slot = ep.slot.get(lane, 0) if ep else 0
        return lane if lane in ("gpu", "check") else f"{lane}{slot}"

    def set_lane(self, lane: str, ep: Episode | None, stage: str | None, what: str, slot: int | None = None):
        with self.lock:
            if ep:
                ep.lane = lane
            self.lane_state[self.lane_name(lane, ep, slot)] = {"episode": ep.ep if ep else None, "stage": stage, "what": what,
                                                                "since": time.strftime("%H:%M:%S")}

    def lane_job(self, ep: Episode, lane: str, upto: str, room: tuple[str, ...] = ("work",)) -> bool:
        """Run one lane's stages for one episode; True when they are all up to date afterwards.
        LaneStop goes up to the lane."""
        if ep.outcome is not None:
            return False
        try:
            self.wait_room(ep, lane, *room, "tmp")
            self.ensure(ep, upto, lane)
            return True
        except Blocked as e:
            ep.outcome, ep.error = "blocked", str(e)
            ep.log(f"blocked: {e}")
        except StageError as e:
            ep.outcome, ep.error = "failed", str(e)
            self.event(f"{ep.tag} failed: {e}")
        except Stopped:
            ep.outcome, ep.error = "stopped", "STOP"
        finally:
            ep.current = None
            self.set_lane(lane, None, None, "idle", ep.slot.get(lane, 0) if lane != "gpu" else None)
            self.write_status()
        return False

    def run(self) -> int:
        if not self.dry:
            for d in (self.status_dir, self.c["work_root"]):
                os.makedirs(d, exist_ok=True)
            try:
                os.remove(os.path.join(self.status_dir, "STOP.seen"))
            except OSError:
                pass
        uses_cli = not self.fake and any(l in self.lanes for l in LANES)
        if uses_cli:
            why = self.check_cli()
            if why and not self.allow_stale_cli:
                self.event(f"refused: {why}")
                return 2
            if why:
                self.event(f"note: run with --allow-stale-cli although {why}")
                self.stale_cli_note = why
        if not self.fake and "gpu" in self.lanes:
            why = self.check_tts()
            if why:
                self.event(f"refused: {why}")
                return 2
        if "/debug/" in (self.c.get("cli") or "").replace("\\", "/") and uses_cli:
            self.event(f"note: the CLI is a debug build ({self.c['cli']}); exports are several times slower")
        try:
            self.prepare_shared()
        except (OSError, ValueError) as e:
            self.log(f"cannot prepare: {e}")
            return 2
        self.event(f"start: episodes {self.eps[0].ep}..{self.eps[-1].ep} ({len(self.eps)}), lanes {','.join(self.lanes)}, "
                   f"{'fake' if self.fake else 'real'}, cli {self.c.get('cli')}, batch {self.c.get('batch')}, "
                   f"CPU lanes {self.c.get('lanes', {}).get('cpu')}, work {self.c['work_root']}")
        self.write_status()
        prep_done = {e.ep: threading.Event() for e in self.eps}
        gpu_done = {e.ep: threading.Event() for e in self.eps}
        threads: list[threading.Thread] = []
        lock = threading.Lock()
        prep_q = list(self.eps)
        cpu_q = list(self.eps)

        def bug(lane: str, e: BaseException):
            self.stop_reason = f"{lane} lane: {type(e).__name__}: {e}"
            self.event(f"{lane} lane ended by an error of this tool: {type(e).__name__}: {e}")

        def lane_stopped(lane: str, e: LaneStop, rest: list[Episode]):
            self.stop_reason = f"{lane} lane: {e}"
            self.event(f"{lane} lane stopped: {e}")
            for r in rest:
                if r.outcome is None:
                    r.outcome, r.error = "blocked", f"{lane} lane stopped: {e}"

        def prep_worker(slot: int):
            while True:
                with lock:
                    if not prep_q:
                        self.set_lane("prep", None, None, "done", slot)
                        return
                    ep = prep_q.pop(0)
                try:
                    ep.slot["prep"] = slot
                    self.lane_job(ep, "prep", PREP[-1])
                except LaneStop as e:
                    with lock:
                        rest = [ep] + prep_q[:]
                        prep_q.clear()
                    lane_stopped("prep", e, rest)
                    for r in rest:
                        prep_done[r.ep].set()
                except Exception as e:  # noqa: BLE001
                    ep.outcome, ep.error = "failed", f"{type(e).__name__}: {e}"
                    bug("prep", e)
                finally:
                    prep_done[ep.ep].set()

        def gpu_worker():
            try:
                for i, ep in enumerate(self.eps):
                    if "prep" in self.lanes:
                        while not prep_done[ep.ep].wait(1):
                            pass
                    try:
                        self.lane_job(ep, "gpu", GPU[-1])
                    except LaneStop as e:
                        lane_stopped("gpu", e, self.eps[i:])
                        return
                    finally:
                        gpu_done[ep.ep].set()
                self.set_lane("gpu", None, None, "done")
            except Exception as e:  # noqa: BLE001
                bug("gpu", e)
            finally:
                for ev in gpu_done.values():
                    ev.set()

        # ---- overlap: synthesis on the GPU lane, reading checks on the check lane beside it
        cond = threading.Condition()
        fix_q: list[Episode] = []
        check_q: list[Episode] = []
        pending: set[int] = set()
        synth_over = threading.Event()

        def speak_fail(ep: Episode, e: BaseException, outcome: str = "failed"):
            job = getattr(ep, "job", None) or {}
            if job or outcome == "failed":
                # a STOP before the episode's speaking began leaves its last record as it was (a remade stage
                # carries the readings over from it)
                ep.state["stages"]["speak"] = {"status": "failed" if outcome == "failed" else "stopped", "key": job.get("key"),
                                               "error": str(e), "t0": job.get("t0"), "t1": round(time.time(), 3), "lane": "gpu"}
                ep.save()
            ep.outcome, ep.error = outcome, str(e) if outcome == "failed" else "STOP"
            if outcome == "failed":
                self.event(f"{ep.tag} failed: {e}")
            with cond:
                pending.discard(ep.ep)
                cond.notify_all()
            gpu_done[ep.ep].set()

        def speak_finish(ep: Episode):
            job = ep.job
            res = speak_result(self, ep, job)
            t1 = time.time()
            script = res["script"]
            ep.state["stages"]["speak"] = {"status": "done", "key": job["key"], "script": script, "outputs": [script] + res["outputs"],
                                           "outputSha256": self.hasher.sha(script), "seconds": round(t1 - job["t0"], 1), "warnings": res["warnings"],
                                           "started": job.get("started"), "ended": time.strftime("%Y-%m-%d %H:%M:%S"), "t0": round(job["t0"], 3),
                                           "t1": round(t1, 3), "lane": "gpu", "info": res["info"]}
            ep.save()
            ep.log(f"speak: done in {round(t1 - job['t0'], 1)} s, warnings {res['warnings']}")
            with cond:
                pending.discard(ep.ep)
                cond.notify_all()
            gpu_done[ep.ep].set()
            self.write_status()

        def synth_one(ep: Episode):
            self.synth_running = 1
            try:
                speak_synth(self, ep, ep.job)
            finally:
                self.synth_running = 0
            with cond:
                check_q.append(ep)
                cond.notify_all()

        def start_speak(ep: Episode) -> bool:
            """Prepare an episode for the overlap lanes; True when a synthesis is to be made now."""
            self.wait_room(ep, "gpu", "work", "tmp")
            self.ensure(ep, PREP[-1], "gpu")
            inp, key, skip = self.key_of(ep, "speak")
            if self.fresh(ep, "speak", key):
                return False
            if "speak" in self.force and "speak" not in ep.forced:
                ep.forced.add("speak")
                ep.state.pop("speakProgress", None)
            if skip:
                self.run_stage(ep, "speak", inp, key, skip, "gpu")
                return False
            ep.current = "speak"
            if ep.st("speak").get("status") == "done":
                ep.prev_stage["speak"] = dict(ep.st("speak"))
            ep.state["stages"]["speak"] = {"status": "running", "key": key, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
                                           "t0": round(time.time(), 3), "lane": "gpu"}
            ep.save()
            ep.job = speak_start(self, ep, inp, key)
            ep.job["started"] = ep.state["stages"]["speak"]["started"]
            ep.log("speak: running (checks on the check lane)")
            with cond:
                pending.add(ep.ep)
            if not speak_more(ep.job):
                speak_finish(ep)
                return False
            return True

        def synth_worker():
            i = 0
            try:
                while True:
                    with cond:
                        while not fix_q and i >= len(self.eps) and pending:
                            cond.wait(1)
                        if fix_q:
                            ep, new = fix_q.pop(0), False
                        elif i < len(self.eps):
                            ep, new = self.eps[i], True
                            i += 1
                        else:
                            break
                    if new and "prep" in self.lanes:
                        while not prep_done[ep.ep].wait(1):
                            pass
                    if new and ep.outcome is not None:
                        gpu_done[ep.ep].set()
                        continue
                    try:
                        if new and not start_speak(ep):
                            gpu_done[ep.ep].set()
                            continue
                        synth_one(ep)
                    except Blocked as e:
                        ep.outcome, ep.error = "blocked", str(e)
                        gpu_done[ep.ep].set()
                    except StageError as e:
                        speak_fail(ep, e)
                    except Stopped as e:
                        speak_fail(ep, e, "stopped")
                    except LaneStop as e:
                        speak_fail(ep, e)
                        lane_stopped("gpu", e, self.eps)
                        with cond:
                            fix_q.clear()
                        break
                    finally:
                        ep.current = None if ep.ep not in pending else ep.current
                self.set_lane("gpu", None, None, "done")
            except Exception as e:  # noqa: BLE001
                bug("gpu", e)
            finally:
                synth_over.set()
                with cond:
                    cond.notify_all()

        def check_worker():
            try:
                while True:
                    with cond:
                        while not check_q and not (synth_over.is_set() and not fix_q):
                            cond.wait(1)
                        if not check_q:
                            break
                        ep = check_q.pop(0)
                    while self.overlap_hold and self.synth_running:
                        time.sleep(1)
                    try:
                        speak_check(self, ep, ep.job)
                        if speak_more(ep.job) and not synth_over.is_set():
                            with cond:
                                fix_q.append(ep)
                                cond.notify_all()
                        elif speak_more(ep.job):
                            speak_fail(ep, StageError("speak: the GPU lane ended before the fix rounds"))
                        else:
                            speak_finish(ep)
                    except StageError as e:
                        speak_fail(ep, e)
                    except Stopped as e:
                        speak_fail(ep, e, "stopped")
                    except LaneStop as e:
                        speak_fail(ep, e)
                    self.set_lane("check", None, None, "idle")
                self.set_lane("check", None, None, "done")
            except Exception as e:  # noqa: BLE001
                bug("check", e)
            finally:
                for ev in gpu_done.values():
                    ev.set()

        def cpu_worker(slot: int):
            while True:
                with lock:
                    if not cpu_q:
                        self.set_lane("cpu", None, None, "done", slot)
                        return
                    ep = cpu_q.pop(0)
                try:
                    wait_for = gpu_done if "gpu" in self.lanes else prep_done if "prep" in self.lanes else None
                    if wait_for:
                        self.set_lane("cpu", None, None, f"waiting for ep{ep.ep:02d}", slot)
                        while not wait_for[ep.ep].wait(1):
                            pass
                    ep.slot["cpu"] = slot
                    if self.lane_job(ep, "cpu", CPU[-1], ("work", "out")):
                        ep.outcome = "done"
                except LaneStop as e:
                    with lock:
                        rest = [ep] + cpu_q[:]
                        cpu_q.clear()
                    lane_stopped(f"cpu{slot}", e, rest)
                    return
                except Exception as e:  # noqa: BLE001
                    ep.outcome, ep.error = "failed", f"{type(e).__name__}: {e}"
                    bug("cpu", e)

        if "prep" in self.lanes:
            for i in range(max(1, int(self.c.get("lanes", {}).get("prep", 2)))):
                self.lane_state[f"prep{i}"] = {"what": "idle"}
                threads.append(threading.Thread(target=prep_worker, args=(i,), daemon=True, name=f"prep{i}"))
        if "gpu" in self.lanes and self.overlap:
            self.lane_state["gpu"] = {"what": "idle"}
            self.lane_state["check"] = {"what": "idle"}
            self.event(f"overlap: the reading checks run beside the synthesis (synthesizer held to {self.synth_vram_cap() or '-'} GB)")
            threads.append(threading.Thread(target=synth_worker, daemon=True, name="gpu"))
            threads.append(threading.Thread(target=check_worker, daemon=True, name="check"))
        elif "gpu" in self.lanes:
            self.lane_state["gpu"] = {"what": "idle"}
            threads.append(threading.Thread(target=gpu_worker, daemon=True, name="gpu"))
        if "cpu" in self.lanes:
            for i in range(max(1, int(self.c.get("lanes", {}).get("cpu", 2)))):
                self.lane_state[f"cpu{i}"] = {"what": "idle"}
                threads.append(threading.Thread(target=cpu_worker, args=(i,), daemon=True, name=f"cpu{i}"))
        for t in threads:
            t.start()
        try:
            last = 0.0
            while any(t.is_alive() for t in threads):
                for t in threads:
                    t.join(timeout=1)
                if time.time() - last > 5:
                    self.write_status()
                    last = time.time()
        except KeyboardInterrupt:
            self.event("interrupted (Ctrl+C): the stage that was running is redone next time")
            self.write_status()
            return 130
        for ep in self.eps:
            if ep.outcome is None:
                lastst = {"prep": PREP[-1], "gpu": GPU[-1], "cpu": CPU[-1]}[self.lanes[-1]]
                ep.outcome = f"{self.lanes[-1]} done" if ep.st(lastst).get("status") in ("done", "skipped") else "not reached"
        self.write_results()
        self.write_status(final=True)
        failed = [e.tag for e in self.eps if e.outcome == "failed"]
        self.event(f"end: {sum(1 for e in self.eps if e.outcome in ('done', 'prep done', 'gpu done'))} of {len(self.eps)} through, "
                   f"failed {failed or 'none'}, blocked {[e.tag for e in self.eps if e.outcome == 'blocked'] or 'none'}, "
                   f"stopped {[e.tag for e in self.eps if e.outcome == 'stopped'] or 'none'}")
        self.write_status(final=True)
        return 1 if failed or self.stop_reason else 0

    # ------------------------------------------------------------ shared inputs

    def prepare_shared(self):
        """Files every episode uses, made once per run in the work root: the names flattened, the
        reference clips resolved."""
        names = {}
        if self.c.get("names") and os.path.isfile(self.c["names"]):
            names = flatten_names(read_json(self.c["names"]))
        v = self.c.get("voices") or {}
        cands = {}
        cpath = v.get("candidates")
        if cpath and os.path.isfile(cpath):
            data = read_json(cpath)
            for c in data if isinstance(data, list) else []:
                if isinstance(c, dict) and isinstance(c.get("id"), str):
                    cands[c["id"]] = c
        base = os.path.dirname(os.path.abspath(cpath)) if cpath else HERE
        self.picks, self.pick_problems = {}, {}
        for sp, spec in (v.get("pick") or {}).items():
            r, why = resolve_ref(spec, cands, list(v.get("wav_dirs") or []), base)
            if r:
                self.picks[sp] = r
            else:
                self.pick_problems[sp] = why
        styles, self.style_problems = {}, {}
        prefix = v.get("prefix") or {}
        for sp, labels in (v.get("styles") or {}).items():
            for lab, spec in (labels or {}).items() if isinstance(labels, dict) else []:
                r, why = resolve_ref(spec, cands, list(v.get("wav_dirs") or []), base)
                if r and prefix.get(sp):
                    styles.setdefault(prefix[sp], {})[lab] = r
                elif spec:
                    self.style_problems[f"{sp}/{lab}"] = why or "no prefix"
        self.styles_resolved = styles
        r = self.c.get("readings") or {}
        words, decisions = {}, {}
        if isinstance(r.get("dict"), str) and os.path.isfile(r["dict"]):
            d = read_json(r["dict"])
            words = d.get("words") if isinstance(d, dict) and isinstance(d.get("words"), dict) else {}
        if isinstance(r.get("decisions"), str) and os.path.isfile(r["decisions"]):
            d = read_json(r["decisions"])
            d = d.get("decisions") if isinstance(d, dict) and isinstance(d.get("decisions"), dict) else d
            decisions = {k: v for k, v in d.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(d, dict) else {}
        self.dict_names = dictionary_names(words, decisions)
        check_names = dict(names)
        check_names.update(self.dict_names)
        if not self.dry:
            if try_json(self.check_names_path) != check_names:
                write_json(self.check_names_path, check_names)
            if try_json(self.names_flat) != names:
                write_json(self.names_flat, names)
            if try_json(self.styles_path) != styles:
                write_json(self.styles_path, styles)
        for sp, why in self.pick_problems.items():
            self.event(f"voices: {sp}: {why}")
        for sp, why in self.style_problems.items():
            self.event(f"styles: {sp}: {why}")

    # ------------------------------------------------------------ status

    def estimates(self) -> dict:
        est = self.c.get("estimate", {})
        gpu, cpu, done_g, done_c = [], [], [], []
        for ep in self.eps:
            n = self.synth_count(ep)
            g, c = estimate_episode(n, est, self.c.get("batch"), rounds=int(self.c.get("max_rounds") or 2))
            sp = ep.st("speak")
            if sp.get("status") in ("done", "skipped"):
                if sp.get("status") == "done":
                    done_g.append((n, float(sp.get("seconds") or 0)))
                g = 0.0
            finished = all(ep.st(s).get("status") in ("done", "skipped") for s in CPU)
            if finished or ep.outcome in ("failed", "blocked", "stopped"):
                if finished and ep.outcome not in ("failed", "blocked"):
                    done_c.append(sum(float(ep.st(s).get("seconds") or 0) for s in CPU))
                c = 0.0
                g = 0.0 if ep.outcome in ("failed", "blocked", "stopped") else g
            gpu.append(g)
            cpu.append(c)
        # once episodes have been done, their measured times are better than the constants
        if done_g and not self.fake:
            per_line = sum(s for _, s in done_g) / max(1, sum(n for n, _ in done_g))
            gpu = [per_line * self.synth_count(ep) if g else 0.0 for ep, g in zip(self.eps, gpu)]
        lanes = max(1, int(self.c.get("lanes", {}).get("cpu", 2)))
        if done_c and not self.fake:
            avg = sum(done_c) / len(done_c)
            cpu = [avg if c else 0.0 for c in cpu]
        else:
            slow = float((est.get("cpu_slowdown") or {}).get(str(lanes), 1.0 + 0.5 * (lanes - 1)))
            cpu = [c * slow for c in cpu]
        end, _ = simulate(gpu, cpu, lanes)
        return {"gpuLeftSeconds": round(sum(gpu)), "cpuLeftSeconds": round(sum(cpu)), "leftSeconds": round(end),
                "endsAt": time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + end)), "measured": bool(done_g or done_c) and not self.fake}

    def write_status(self, final: bool = False):
        if self.dry:
            return
        with self.lock:
            rows = []
            for ep in self.eps:
                stages = {}
                for s in STAGES:
                    x = ep.st(s)
                    if x:
                        stages[s] = {k: x.get(k) for k in ("status", "seconds", "warnings", "note", "error", "lane", "started", "ended")
                                     if x.get(k) not in (None, "")}
                info = ep.info("fetch")
                rows.append({"episode": ep.ep, "outcome": ep.outcome or ("running" if ep.current else "waiting"), "current": ep.current,
                             "lane": ep.lane, "error": ep.error, "synthLines": info.get("synthLines"), "lines": info.get("lines"),
                             "sourceSha256": info.get("sourceSha256"),
                             "warnings": sum(int(v.get("warnings") or 0) for v in stages.values()),
                             "seconds": round(sum(float(v.get("seconds") or 0) for v in stages.values()), 1), "stages": stages})
            st = {"updated": time.strftime("%Y-%m-%d %H:%M:%S"), "final": final, "mode": "fake" if self.fake else "real",
                  "elapsedSeconds": round(time.time() - self.t0), "lanes": self.lane_state, "lanesRunning": self.lanes,
                  "cli": self.c.get("cli"), "batch": self.c.get("batch"), "cpuLanes": self.c.get("lanes", {}).get("cpu"),
                  "workRoot": self.c.get("work_root"), "outDir": self.c.get("out_dir"), "exportScratch": self.c.get("export_scratch"),
                  "estimate": self.estimates(), "stopReason": self.stop_reason, "staleCliNote": getattr(self, "stale_cli_note", None), "events": self.events, "episodes": rows}
            try:
                write_json(os.path.join(self.status_dir, "status.json"), st)
                with io.open(os.path.join(self.status_dir, "status.md"), "w", encoding="utf-8", newline="\n") as f:
                    f.write(status_md(st))
            except OSError:
                pass

    def write_results(self):
        if self.dry:
            return
        with self.lock:
            rows = []
            for ep in self.eps:
                r = try_json(os.path.join(self.c["out_dir"], f"{ep.tag}.result.json"))
                if isinstance(r, dict) and ep.st("result").get("status") == "done":
                    rows.append(r)
                else:
                    failed = next((s for s in STAGES if ep.st(s).get("status") == "failed"), None)
                    rows.append({"episode": ep.ep, "ok": False, "outcome": ep.outcome, "failedStage": failed, "error": ep.error,
                                 "synthLines": ep.info("fetch").get("synthLines")})
            try:
                write_json(os.path.join(self.c["out_dir"], "results.json"), rows)
                with io.open(os.path.join(self.c["out_dir"], "results.md"), "w", encoding="utf-8", newline="\n") as f:
                    f.write(results_md(rows))
            except OSError:
                pass


SHORT = {"fetch": "fet", "narrator": "nar", "silent": "sil", "edges": "edg", "voices": "voi", "sounds": "snd", "variants": "var", "readings": "rd", "labels": "lab",
         "styles": "sty", "validate": "val", "speak": "speak", "fx": "fx", "build": "bld", "check": "chk", "export": "exp", "result": "res"}


def status_md(st: dict) -> str:
    e = st.get("estimate") or {}
    out = [f"# series_run status ({st.get('mode')}{', final' if st.get('final') else ''})", "",
           f"updated {st.get('updated')}, running for {fmt_secs(st.get('elapsedSeconds'))}; cli `{st.get('cli')}`, batch {st.get('batch')}, "
           f"CPU lanes {st.get('cpuLanes')}, work `{st.get('workRoot')}`, mp4 `{st.get('outDir')}`", "",
           f"left: GPU {fmt_secs(e.get('gpuLeftSeconds'))}, CPU {fmt_secs(e.get('cpuLeftSeconds'))}, all {fmt_secs(e.get('leftSeconds'))} "
           f"(ends about {e.get('endsAt')}, {'measured' if e.get('measured') else 'from the constants'})", ""]
    if st.get("staleCliNote"):
        out += [f"note: run with --allow-stale-cli: {st['staleCliNote']}", ""]
    if st.get("stopReason"):
        out += [f"**stopped**: {st['stopReason']}", ""]
    out += ["| lane | episode | stage | what | since |", "|---|---|---|---|---|"]
    for k, v in sorted((st.get("lanes") or {}).items()):
        out.append(f"| {k} | {v.get('episode') or ''} | {v.get('stage') or ''} | {str(v.get('what') or '')[:120]} | {v.get('since') or ''} |")
    out += ["", "| ep | outcome | now | " + " | ".join(SHORT[s] for s in STAGES) + " | warnings | time |", "|---" * (len(STAGES) + 5) + "|"]
    mark = {"done": "✓", "skipped": "–", "failed": "✗", "running": "…"}
    for r in st.get("episodes") or []:
        cells = []
        for s in STAGES:
            x = (r.get("stages") or {}).get(s) or {}
            sec = x.get("seconds") or 0
            cells.append(mark.get(x.get("status"), "") + (f" {int(sec)}s" if x.get("status") == "done" and sec >= 1 else ""))
        out.append(f"| {r['episode']:02d} | {r['outcome']} | {r.get('current') or ''} | " + " | ".join(cells) + f" | {r['warnings']} | {fmt_secs(r['seconds'])} |")
    errs = [r for r in st.get("episodes") or [] if r.get("error")]
    if errs:
        out += ["", "## errors", ""] + [f"- ep{r['episode']:02d}: {str(r['error'])[:400]}" for r in errs]
    notes: dict[str, list[int]] = {}
    for r in st.get("episodes") or []:
        for s, x in (r.get("stages") or {}).items():
            if x.get("note"):
                notes.setdefault(f"{s}: {x['note']}", []).append(r["episode"])
    if notes:
        out += ["", "## stages skipped", ""] + [f"- {n} ({len(v)} episodes: {','.join(str(i) for i in v[:40])})" for n, v in notes.items()]
    if st.get("events"):
        out += ["", "## events", ""] + [f"- {x}" for x in st["events"][-20:]]
    return "\n".join(out) + "\n"


def results_md(rows: list[dict]) -> str:
    out = ["# results", "", "| ep | ok | length | lines to synth | silent lines | check errors | check warnings | misreads left | misheard names "
           "| passes | sprites without mouth | synth failed | mp4 |", "|---" * 13 + "|"]
    tot = 0.0
    for r in rows:
        sec = r.get("seconds")
        tot += float(sec) if isinstance(sec, (int, float)) else 0.0
        bad = "✗ " + str(r.get("failedStage") or r.get("outcome") or "")
        out.append(f"| {int(r.get('episode') or 0):02d} | {'✓' if r.get('ok') else bad} | {fmt_secs(sec) if sec else '-'} | {r.get('synthLines', '-')} | "
                   f"{r.get('silentLines', '-')} | {r.get('checkErrors', '-')} | {r.get('checkWarnings', '-')} | {len(r.get('misreadsLeft') or {})} | "
                   f"{len(r.get('misheardByRecogniser') or {})} | {r.get('rounds', '-')} | "
                   f"{len(r.get('spritesWithoutMouth') or [])} | {r.get('synthFailed', '-')} | {r.get('mp4') or ''} |")
    out += ["", f"total length {fmt_secs(tot)}, {sum(1 for r in rows if r.get('ok'))} of {len(rows)} ok"]
    errs = [r for r in rows if not r.get("ok") and r.get("error")]
    if errs:
        out += ["", "## not done", ""] + [f"- ep{int(r.get('episode') or 0):02d}: {str(r['error'])[:300]}" for r in errs]
    left = [(r, lid, w) for r in rows for lid, w in (r.get("misreadsLeft") or {}).items() if isinstance(r.get("misreadsLeft"), dict)]
    if left:
        out += ["", "## misreads left after the last check (line id: word → expected reading; listen to them)", ""]
        for r, lid, w in left[:2000]:
            words = ", ".join(f"{k} → {v}" for k, v in (w.items() if isinstance(w, dict) else []))
            out.append(f"- ep{int(r.get('episode') or 0):02d} {lid}: {words}")
    mis = [(r, lid, w) for r in rows for lid, w in (r.get("misheardByRecogniser") or {}).items() if isinstance(r.get("misheardByRecogniser"), dict)]
    if mis:
        out += ["", "## not counted: the recogniser's known mishearing (check.asr_aliases)", ""]
        out += [f"- ep{int(r.get('episode') or 0):02d} {lid}: {', '.join(map(str, w))}" for r, lid, w in mis[:2000]]
    return "\n".join(out) + "\n"

# ---------------------------------------------------------------- probes (replaced in tests)

class SystemProbe:
    def _run(self, args: list[str]) -> str:
        try:
            r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        except (OSError, subprocess.SubprocessError):
            return ""
        return r.stdout if r.returncode == 0 else ""

    def smi(self) -> str:
        return self._run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"])

    def apps(self) -> str:
        return self._run(["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader,nounits"])

    def processes(self) -> list[dict]:
        if os.name != "nt":
            out = self._run(["ps", "-eo", "pid=,ppid=,args="])
            rows = []
            for line in out.splitlines():
                parts = line.strip().split(None, 2)
                if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
                    rows.append({"ProcessId": int(parts[0]), "ParentProcessId": int(parts[1]), "CommandLine": parts[2]})
            return rows
        out = self._run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                         "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CommandLine | ConvertTo-Json -Compress"])
        try:
            v = json.loads(out) if out.strip() else []
        except ValueError:
            return []
        return v if isinstance(v, list) else [v] if isinstance(v, dict) else []

    def free(self, path: str) -> int | None:
        try:
            return shutil.disk_usage(path).free
        except OSError:
            return None

    def ram_free(self) -> int | None:
        """Available physical memory in bytes (None when it cannot be read)."""
        if os.name == "nt":
            try:
                import ctypes

                class MS(ctypes.Structure):
                    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                                ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                                ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                                ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

                m = MS()
                m.dwLength = ctypes.sizeof(MS)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                    return int(m.ullAvailPhys)
            except (OSError, AttributeError, ValueError):
                return None
            return None
        try:
            with io.open("/proc/meminfo", encoding="ascii") as f:
                for line in f:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) * 1024
        except (OSError, ValueError, IndexError):
            return None
        return None


# ---------------------------------------------------------------- stage implementations

class Stage:
    def __init__(self, run, inputs=None):
        self._run = run
        self._inputs = inputs

    def inputs(self, s: Series, ep: Episode, inp: str):
        """(files, params, pending reason) that decide the stage's output."""
        return self._inputs(s, ep, inp) if self._inputs else ({}, {}, "")

    def run(self, s: Series, ep: Episode, inp: str) -> dict:
        return self._run(s, ep, inp)


def out_path(ep: Episode, name: str) -> str:
    return ep.f(f"{STAGES.index(name) + 1:02d}-{name}")


def load_script(path: str) -> dict:
    try:
        s = read_json(path)
    except (OSError, ValueError) as e:
        raise StageError(f"cannot read {path}: {e}") from e
    if not isinstance(s, dict):
        raise StageError(f"{path}: not a JSON object")
    return s


def save_script(path: str, s: dict):
    write_json(path, s)


def tool_inputs(s: Series, *names: str) -> dict:
    """The tools a stage runs, by their SHA-256 (a changed tool redoes the stage)."""
    return {s.tool(n): s.hasher.sha(s.tool(n)) for n in names}


def st_fetch(s: Series, ep: Episode, inp: str) -> dict:
    sc = load_script(inp)
    why = check_script(sc, ep.ep)
    if why:
        raise StageError(f"{inp}: {why}")
    stats: dict = {}
    sc = rebase(sc, os.path.dirname(os.path.abspath(inp)), stats=stats)
    out = out_path(ep, "fetch")
    save_script(out, sc)
    return {"script": out, "warnings": len(stats.get("missing") or []),
            "info": {"lines": len(line_ids(sc)), "synthLines": len(synth_lines(sc)), "source": os.path.abspath(inp).replace("\\", "/"),
                     "sourceSha256": s.hasher.sha(inp), "sourceMtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(os.path.getmtime(inp))),
                     "rebased": stats.get("rebased", 0), "missingPaths": (stats.get("missing") or [])[:20]}}


def st_narrator(s: Series, ep: Episode, inp: str) -> dict:
    sc = load_script(inp)
    plan = split_narrator(sc)
    out = out_path(ep, "narrator")
    save_script(out, sc)
    return {"script": out, "info": {"narrators": plan}}


def in_silent(s: Series, ep: Episode, inp: str):
    return {}, {"silent": s.c.get("silent")}, ""


def st_silent(s: Series, ep: Episode, inp: str) -> dict:
    conf = s.c.get("silent") or {}
    sc = load_script(inp)
    ids = mark_silent(sc, bool(conf.get("captions", True)), conf.get("pause_after"), float(conf.get("pause_without_caption") or 0.8))
    out = out_path(ep, "silent")
    save_script(out, sc)
    return {"script": out, "info": {"lines": len(ids), "ids": ids[:500], "captions": bool(conf.get("captions", True)),
                                    "synthLinesAfter": len(synth_lines(sc))}}


def in_edges(s: Series, ep: Episode, inp: str):
    return {}, {"edges": s.c.get("edges")}, ""


def st_edges(s: Series, ep: Episode, inp: str) -> dict:
    conf = s.c.get("edges") or {}
    sc = load_script(inp)
    tilde = conf.get("tilde")
    ids = mark_edges(sc, bool(conf.get("dots_tail", False)), tilde if isinstance(tilde, str) else None)
    out = out_path(ep, "edges")
    save_script(out, sc)
    return {"script": out, "info": {"lines": len(ids), "ids": ids[:500]}}


def narrators_of(ep: Episode) -> dict[str, str]:
    """The narrator plan of the narrator stage (worked out from the source when it has not run yet)."""
    n = ep.info("narrator").get("narrators")
    if isinstance(n, dict):
        return n
    try:
        return narrator_plan(read_json(ep.run.source(ep)))
    except (OSError, ValueError):
        return {}


def voiced_speakers(path: str, ep: Episode | None = None) -> list[str]:
    """The speakers of the lines to synthesize (from the episode's source script with the narrator split
    when `path` is not written yet, as in a dry run)."""
    try:
        sc = read_json(path)
    except (OSError, ValueError):
        if ep is None:
            return []
        try:
            sc = read_json(ep.run.source(ep))
        except (OSError, ValueError):
            return []
        split_narrator(sc)
    out = []
    for l in synth_lines(sc):
        sp = l.get("speaker")
        if isinstance(sp, str) and sp not in out:
            out.append(sp)
    return out


def in_voices(s: Series, ep: Episode, inp: str):
    need = voiced_speakers(inp, ep)
    refs, missing = speaker_refs(need, narrators_of(ep), s.picks)
    if missing:
        return {}, {}, f"pending: no reference clip decided for {', '.join(missing)} (voices.pick)"
    files = {r["refAudio"]: s.hasher.sha(r["refAudio"]) for r in refs.values()}
    files.update(tool_inputs(s, "apply_voices"))
    return files, {"refs": refs}, ""


def st_voices(s: Series, ep: Episode, inp: str) -> dict:
    _, params, _ = in_voices(s, ep, inp)
    refs_path = ep.f("voices", "refs.json")
    write_json(refs_path, params["refs"])
    out = out_path(ep, "voices")
    o = s.py(ep, s.tool("apply_voices"), "--script", inp, "--refs", refs_path, "--root", ep.work, "--out", out, "--fallback", "",
             out=ep.f("voices", "report.json"))
    rep = last_json_line(o)
    if rep.get("missingFile"):
        raise StageError(f"voices: reference clips not found for {rep['missingFile']}")
    return {"script": out, "outputs": [refs_path], "info": {k: rep.get(k) for k in ("cloned", "kept", "missingFile")}}


def in_sounds(s: Series, ep: Episode, inp: str):
    return tool_inputs(s, "onomatopoeia"), {}, ""


def st_sounds(s: Series, ep: Episode, inp: str) -> dict:
    out = out_path(ep, "sounds")
    rep_path = ep.f("sounds", "report.json")
    s.py(ep, s.tool("onomatopoeia"), inp, out, "--json", out=rep_path)
    rep = try_json(rep_path) or {}
    marked = rep.get("marked") if isinstance(rep, dict) else None
    reported = rep.get("reported") if isinstance(rep, dict) else None
    return {"script": out, "outputs": [rep_path], "info": {"marked": len(marked) if isinstance(marked, list) else marked,
                                                           "reported": len(reported) if isinstance(reported, list) else reported,
                                                           "synthLinesAfter": len(synth_lines(load_script(out)))}}


def variants_tool(s: Series) -> str:
    v = s.c.get("variants") or {}
    t = v.get("tool")
    return t if isinstance(t, str) and t and os.path.isfile(t) else ""


def in_variants(s: Series, ep: Episode, inp: str):
    d = s.c.get("sprites") or ""
    man = os.path.join(d, "mouth_frames.json")
    files = {man: s.hasher.sha(man)} if os.path.isfile(man) else {}
    t = variants_tool(s)
    if t:
        files[t] = s.hasher.sha(t)
    pend = "" if os.path.isdir(d) else f"pending: no sprite folder {d}"
    return files, {"sprites": d, "tool": t or "built-in", "args": (s.c.get("variants") or {}).get("args") if t else None}, pend


def st_variants(s: Series, ep: Episode, inp: str) -> dict:
    out = out_path(ep, "variants")
    rep = ep.f("variants", "report.json")
    d = s.c["sprites"]
    t = variants_tool(s)
    if t:
        v = s.c.get("variants") or {}
        outdir = os.path.join(ep.work, "variants_ng")
        shutil.rmtree(outdir, ignore_errors=True)
        os.makedirs(outdir, exist_ok=True)
        vals = {"in": inp, "out": out, "outdir": outdir, "inname": os.path.basename(inp), "report": rep, "sprites": d}
        args = fill_args(v.get("args") or [], vals)
        s.py(ep, t, *args, out=ep.f("variants", "stdout.txt"))
        made = fill_args([v.get("output") or "{out}"], vals)[0]
        if not os.path.isfile(made):
            raise StageError(f"variants: {os.path.basename(t)} wrote no {made}")
        sc = load_script(made)
        save_script(out, sc)
        # what the tool left without a mouth is counted, not filled behind its back
        st = fill_mouths(copy.deepcopy(sc), os.path.join(ep.work, "no-such-folder"))
        st["filled"] = 0
        how = os.path.basename(t)
    else:
        sc = load_script(inp)
        st = fill_mouths(sc, d)
        save_script(out, sc)
        write_json(rep, st)
        how = "built-in (flat folder)"
    no_mouth = st["noVariants"] + st["unnamed"]
    return {"script": out, "outputs": [rep] if os.path.isfile(rep) else [], "warnings": len(no_mouth),
            "info": {"how": how, "expressions": st["expressions"], "had": st["had"], "filled": st["filled"],
                     "spritesWithoutMouth": no_mouth[:200]}}


def readings_source(s: Series, ep: Episode) -> tuple[str, str]:
    """(source, path) of the readings: dir (a file of the read folder), ng (readings_ng.py and its dictionary),
    burst (tts_readings.py only)."""
    r = s.c.get("readings") or {}
    want = r.get("source") or "auto"
    f = os.path.join(r.get("dir") or "", s.c["input_pattern"].format(ep=ep.ep)) if r.get("dir") else ""
    if want == "tfa":
        return "tfa", str(r.get("tfa_tool") or "")
    if want in ("auto", "dir") and f and os.path.isfile(f):
        return "dir", f
    if want == "dir":
        return "missing", f
    tool, dic = r.get("tool"), r.get("dict")
    if want in ("auto", "ng") and isinstance(tool, str) and os.path.isfile(tool) and isinstance(dic, str) and os.path.isfile(dic):
        return "ng", tool
    if want == "ng":
        return "missing", str(tool)
    return "burst", s.tool("tts_readings")


def in_readings(s: Series, ep: Episode, inp: str):
    r = s.c.get("readings") or {}
    src, path = readings_source(s, ep)
    if src == "missing":
        return {}, {}, f"pending: readings.source={r.get('source')} but {path} is not there"
    files = {path: s.hasher.sha(path), s.names_flat: s.hasher.sha(s.names_flat)}
    if src == "tfa":
        files[r["dict"]] = s.hasher.sha(r["dict"])
    if src == "ng":
        files[r["dict"]] = s.hasher.sha(r["dict"])
        if r.get("decisions"):
            files[r["decisions"]] = s.hasher.sha(r["decisions"])
    if r.get("names_and_counters", True):
        files.update(tool_inputs(s, "tts_readings"))
    params = {"source": src, "minConfidence": r.get("min_confidence"), "namesAndCounters": r.get("names_and_counters", True)}
    fixed = s.fixed_for(ep)
    if fixed:  # only an episode with fixed readings gets a new key
        params["fixed"] = fixed
    return files, params, ""


def st_readings_orig(s: Series, ep: Episode, inp: str) -> dict:
    r = s.c.get("readings") or {}
    src, path = readings_source(s, ep)
    out = out_path(ep, "readings")
    info: dict = {"source": src}
    cur = inp
    if src == "dir":
        sc = load_script(inp)
        info["merged"] = merge_readings(sc, load_script(path))
        cur = ep.f("readings-dir")
        save_script(cur, sc)
    elif src == "ng":
        d_in, d_out = os.path.join(ep.work, "readings_ng", "in"), os.path.join(ep.work, "readings_ng", "out")
        for d in (d_in, d_out):
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d, exist_ok=True)
        name = s.c["input_pattern"].format(ep=ep.ep)
        shutil.copyfile(inp, os.path.join(d_in, name))
        args = ["apply", "--dict", r["dict"], "--in", d_in, "--out", d_out, "--report", ep.f("readings_ng", "report.json")]
        if r.get("decisions"):
            args += ["--decisions", r["decisions"]]
        if r.get("min_confidence"):
            args += ["--min-confidence", str(r["min_confidence"])]
        o = s.py(ep, path, *args, out=ep.f("readings_ng", "stdout.json"))
        cur = os.path.join(d_out, name)
        if not os.path.isfile(cur):
            raise StageError(f"readings: {os.path.basename(path)} wrote no {cur}")
        info["ng"] = last_json_line(o).get("total")
    if r.get("names_and_counters", True) or src == "burst":
        o = s.py(ep, s.tool("tts_readings"), "apply", "--script", cur, "--names", s.names_flat, "--out", out,
                 out=ep.f("readings", "stdout.json"))
        info["namesAndCounters"] = last_json_line(o)
    else:
        shutil.copyfile(cur, out)
    sc = load_script(out)
    fixed = s.fixed_for(ep)
    if fixed:
        # the readings fixed by hand for single lines win over the dictionary's and the names' ones
        info["fixed"] = apply_fixed(sc, fixed)
        save_script(out, sc)
        if info["fixed"]["missing"]:
            ep.log(f"readings: fixed readings not found in their line: {info['fixed']['missing']}")
    info["withReading"] = sum(1 for l in synth_lines(sc) if l.get("reading"))
    return {"script": out, "info": info, "warnings": len((info.get("fixed") or {}).get("missing") or [])}


def emotion_off(s: Series) -> str:
    return "" if (s.c.get("voices") or {}).get("emotion") else "left out: voices.emotion is false (the emotion reference clips are not decided)"


def in_labels(s: Series, ep: Episode, inp: str):
    off = emotion_off(s)
    if off:
        return {}, {}, off
    x = (s.c.get("voices") or {}).get("expressions")
    files = tool_inputs(s, "emotion_labels")
    if x:
        files[x] = s.hasher.sha(x)
    return files, {"expressions": bool(x)}, ""


def st_labels(s: Series, ep: Episode, inp: str) -> dict:
    out = out_path(ep, "labels")
    tsv = ep.f("labels", "tsv")
    args = ["--script", inp, "--skip-neutral", "--report", tsv, "--out", out]
    x = (s.c.get("voices") or {}).get("expressions")
    if x:
        args += ["--expressions", x]
    o = s.py(ep, s.tool("emotion_labels"), *args, out=ep.f("labels", "stdout.json"))
    rows = []
    try:
        with io.open(tsv, encoding="utf-8") as f:
            rows = [line.rstrip("\n").split("\t") for line in f][:MAX_LINES]
    except OSError:
        pass
    review = labels_to_review(rows)
    return {"script": out, "outputs": [tsv], "warnings": review, "info": {"labels": last_json_line(o).get("labels"), "labelsToReview": review}}


def in_styles(s: Series, ep: Episode, inp: str):
    off = emotion_off(s)
    if off:
        return {}, {}, off
    if not s.styles_resolved:
        return {}, {}, "pending: no emotion references decided (voices.styles)"
    sp = voiced_speakers(inp, ep)
    aliases = style_aliases(sp, narrators_of(ep), (s.c.get("voices") or {}).get("prefix") or {})
    files = {r["refAudio"]: s.hasher.sha(r["refAudio"]) for labs in s.styles_resolved.values() for r in labs.values()}
    files.update(tool_inputs(s, "voice_styles"))
    return files, {"styles": s.styles_resolved, "aliases": aliases}, ""


def st_styles(s: Series, ep: Episode, inp: str) -> dict:
    _, params, _ = in_styles(s, ep, inp)
    out = out_path(ep, "styles")
    args = ["apply", "--styles", s.styles_path, "--script", inp, "--out", out]
    for a in params["aliases"]:
        args += ["--alias", a]
    o = s.py(ep, s.tool("voice_styles"), *args, out=ep.f("styles", "stdout.json"))
    return {"script": out, "info": last_json_line(o)}


def in_cli(s: Series, ep: Episode, inp: str):
    cli = s.c.get("cli") or ""
    return {}, {"cli": cli, "cliSha256": None if s.fake else s.hasher.sha(cli)}, ""


def st_validate(s: Series, ep: Episode, inp: str) -> dict:
    out = ep.f("validate", "json")
    if s.fake:
        time.sleep(float((s.c.get("fake") or {}).get("validate_seconds", 0.05)))
        sc = load_script(inp)
        why = check_script(sc, ep.ep)
        r = {"fake": True, "ok": not why, "errors": 1 if why else 0, "warnings": 0,
             "stats": {"lines": len(line_ids(sc)), "toSynthesize": len(synth_lines(sc))}}
        write_json(out, r)
    else:
        r = s.cli(ep, "script.validate", {"path": inp}, out)
    errors = int(r.get("errors") or 0)
    stats = r.get("stats") if isinstance(r.get("stats"), dict) else {}
    if errors or r.get("ok") is False:
        raise StageError(f"validate: {errors} errors (see {out})")
    return {"script": inp, "outputs": [out], "warnings": 0,
            "info": {"ok": r.get("ok"), "warnings": r.get("warnings"), "stats": stats}}


def in_speak(s: Series, ep: Episode, inp: str):
    # the batch size is left out: it changes how fast, not what is said
    c = s.c
    files = {s.names_flat: s.hasher.sha(s.names_flat), s.check_names_path: s.hasher.sha(s.check_names_path)}
    if c.get("overrides"):
        files[c["overrides"]] = s.hasher.sha(c["overrides"])
    if not s.fake:
        files.update(tool_inputs(s, "tts_readings"))
    # the CLI is left out: a rebuilt or copied CLI says the same lines the same way (its cache keys hold no path),
    # so changing it must not redo the synthesis and its checks
    return files, {"maxRounds": c.get("max_rounds"), "tts_script": c.get("tts_script"), "check": c.get("check")}, ""


def speak_progress(ep: Episode, key: str) -> dict:
    p = ep.state.get("speakProgress")
    if isinstance(p, dict) and (p.get("key") == key or p.get("key") in (ep.legacy_keys.get("speak") or [])):
        return dict(p, key=key)
    return {"key": key, "rounds": []}


def line_texts(script: dict) -> dict[str, str]:
    """{line id: what the synthesizer reads (its reading, else its text) and its text}, for the sifting."""
    out = {}
    for _, l in iter_lines(script):
        if isinstance(l.get("id"), str):
            out[l["id"]] = f"{l.get('text') or ''}\n{l.get('reading') or ''}"
    return out


def spoken_texts(script: dict) -> dict[str, str]:
    """{line id: what the synthesizer reads} of the lines to synthesize."""
    out = {}
    for l in synth_lines(script):
        if isinstance(l.get("id"), str):
            rd = l.get("reading")
            out[l["id"]] = rd if isinstance(rd, str) and rd.strip() else str(l.get("text"))
    return out


def sub_script(script: dict, ids: set) -> dict:
    """A copy of the script with only the lines of `ids` (scenes without one dropped), for checking them alone."""
    out = {k: v for k, v in script.items() if k != "scenes"}
    scenes = []
    for sc in script.get("scenes") if isinstance(script.get("scenes"), list) else []:
        if not isinstance(sc, dict) or not isinstance(sc.get("lines"), list):
            continue
        keep = [l for l in sc["lines"] if isinstance(l, dict) and l.get("id") in ids]
        if keep:
            scenes.append(dict(sc, lines=keep))
    out["scenes"] = scenes
    return out


def merge_reports(full: dict, part: dict, checked: set) -> dict:
    """The check report of all lines: `full` with the lines of `checked` replaced by what `part` says of them (a line
    checked again and no longer in `part` is dropped: its file was not found)."""
    lines = dict(full.get("lines") or {}) if isinstance(full, dict) and isinstance(full.get("lines"), dict) else {}
    plines = part.get("lines") if isinstance(part, dict) and isinstance(part.get("lines"), dict) else {}
    for lid in checked:
        lines.pop(lid, None)
    lines.update(plines)
    return {"version": 1, "lines": lines}


def changed_lines(before: dict, after: dict, synthesized=()) -> set:
    """Ids of the lines whose spoken text changed between two versions of a script, and those synthesized again."""
    a, b = spoken_texts(before), spoken_texts(after)
    return {i for i, t in b.items() if a.get(i) != t} | {i for i in synthesized if isinstance(i, str) and i in b}


def speak_start(s: Series, ep: Episode, inp: str, key: str) -> dict:
    """The state of an episode's speaking, picked up where a stopped run left it."""
    c = s.c
    sc = load_script(inp)
    why = check_script(sc, ep.ep)
    if why:
        raise StageError(f"{inp}: {why}")
    if not s.fake and ep.st("voices").get("status") != "done":
        raise StageError("speak: the voices stage was not done (no reference clips decided): nothing is synthesized without them")
    old = ep.state.get("speakProgress") if isinstance(ep.state.get("speakProgress"), dict) else {}
    prog = speak_progress(ep, key)
    os.makedirs(ep.tts, exist_ok=True)
    names = try_json(s.check_names_path) or {}
    job = {"key": key, "inp": inp, "script": prog.get("script") or inp, "rounds": list(prog.get("rounds") or []), "t0": time.time(),
           "maxRounds": max(0, min(10, int(c.get("max_rounds") if c.get("max_rounds") is not None else 2))),
           "names": names if isinstance(names, dict) else {}}
    if prog.get("carried"):
        job["carried"] = prog["carried"]
    elif not job["rounds"]:
        carry_over(s, ep, job, old if old.get("key") != key else {})
    return job


def ruby_spans(s: str) -> tuple[str, set]:
    """The base text of a reading and its readings as {(offset in the base, base, kana)}."""
    pos, out = 0, set()
    for t, k in ruby_parts(s):
        if k is not None:
            out.add((pos, t, k))
        pos += len(t)
    return ruby_base(s), out


def reading_extends(old: str, new: str, loose: bool = False) -> bool:
    """`old` says the same text as `new` and has every reading `new` has (`loose`: the same text is enough)."""
    ob, orb = ruby_spans(old)
    nb, nrb = ruby_spans(new)
    return ob == nb and (loose or nrb <= orb)


def carry_over(s: Series, ep: Episode, job: dict, old_progress: dict | None = None):
    """A speak stage made again (its input changed) starts from what the last one ended with: a line whose input is
    as it was keeps the reading its fix rounds gave it (so it is not synthesized and checked all over again), a
    changed line takes the new one. The first check then hears only the lines synthesized again; the report of the
    others is the last one's."""
    prev = (getattr(ep, "prev_stage", {}) or {}).get("speak") or {}
    if prev.get("status") != "done" and ep.st("speak").get("status") == "done":
        prev = ep.st("speak")
    if prev.get("status") != "done" and isinstance(old_progress, dict) and old_progress.get("rounds") and old_progress.get("script"):
        # the last run's record was overwritten (a run stopped while this stage was starting): its progress has it all
        prev = {"status": "done", "script": old_progress["script"], "info": {"rounds": old_progress["rounds"]}}
    info = prev.get("info") if isinstance(prev.get("info"), dict) else {}
    rounds = info.get("rounds") if isinstance(info.get("rounds"), list) else []
    final, first = prev.get("script"), (rounds[0].get("script") if rounds and isinstance(rounds[0], dict) else None)
    report = rounds[-1].get("check") if rounds and isinstance(rounds[-1], dict) else None
    if prev.get("status") != "done" or not all(isinstance(p, str) and os.path.isfile(p) for p in (final, first, report)):
        # no usable record (the last run failed in this stage): the newest script and report earlier speak stages
        # left in the work folder, so the readings their fix rounds found are not all found again
        n = STAGES.index("speak") + 1
        scripts = sorted(glob.glob(ep.f(f"{n:02d}-*")), key=os.path.getmtime, reverse=True)
        reports = sorted((p for p in glob.glob(os.path.join(os.path.dirname(ep.f("x")), f"ep{ep.ep:02d}.speak-p*.check.json"))), key=os.path.getmtime, reverse=True)
        if not scripts or not reports:
            return
        final, report = scripts[0], reports[0]
    new = load_script(job["inp"])
    # the scripts earlier speak stages of this episode ended with, the last one first: a reading a fix round once
    # gave a line is kept even when a run in between lost it
    olds = [final] + sorted((p for p in glob.glob(os.path.join(os.path.dirname(final), f"ep{ep.ep:02d}.{STAGES.index('speak') + 1:02d}-*.fcscript.json"))
                             if os.path.abspath(p) != os.path.abspath(final)), key=os.path.getmtime, reverse=True)[:8]
    was_out = []
    for p in olds:
        try:
            was_out.append({l["id"]: l for _, l in iter_lines(load_script(p)) if isinstance(l.get("id"), str)})
        except (OSError, ValueError):
            continue
    now = spoken_texts(new)
    fixed = s.fixed_for(ep)
    kept = 0
    for _, l in iter_lines(new):
        lid = l.get("id")
        if not isinstance(lid, str) or lid not in now:
            continue
        best, most = None, -1
        for d in was_out:
            o = d.get(lid)
            if o is None or o.get("text") != l.get("text"):
                continue
            rd = str(o.get("reading") or o.get("text") or "")
            # the old reading must be this line's spoken text as the stages before write it now, with readings added
            # and nothing else ("〜" -> "ー", a trimmed edge, a reading the dictionary now gives: the new one wins);
            # a line fixed by hand keeps the rest of its last readings (the fixed words are written over them below)
            if not reading_extends(rd, now[lid], loose=lid in fixed):
                continue
            n = sum(1 for _, k in ruby_parts(rd) if k is not None)
            if n > most:
                best, most = o, n
        if best is None:
            continue
        if best.get("reading"):
            l["reading"] = best["reading"]
        else:
            l.pop("reading", None)
        kept += 1
    apply_fixed(new, fixed)
    if new == load_script(final):
        path = final  # nothing changed: the same file, so the stages after it stay up to date
    else:
        path = ep.f(f"{STAGES.index('speak') + 1:02d}-carried")
        save_script(path, new)
    job["script"] = path
    job["carried"] = {"from": final, "report": report, "kept": kept}
    ep.log(f"speak: carried over the readings of {kept} lines from the last run ({final})")


def speak_more(job: dict) -> bool:
    """Another pass is to be made (one synthesis + check, then at most max_rounds fix rounds)."""
    return not rounds_should_stop(job["rounds"], job["maxRounds"])


def speak_synth(s: Series, ep: Episode, job: dict):
    """The synthesis of the next pass: in a fix round the sifted words of the last check are written as readings
    first, so only the lines that changed are synthesized (the others are in the cache)."""
    c = s.c
    rnd = len(job["rounds"])
    job["before"] = job["script"] if job["rounds"] or not job.get("carried") else job["carried"]["from"]
    if job["rounds"]:
        last = job["rounds"][-1]
        nxt = ep.f(f"{STAGES.index('speak') + 1:02d}-read-r{rnd}")
        s.py(ep, s.tool("tts_readings"), "apply", "--script", job["script"], "--report", last["sifted"], "--names", s.check_names_path,
             "--out", nxt, out=ep.f(f"speak-r{rnd}", "apply.json"))
        fixed = s.fixed_for(ep)
        if fixed:  # a check never overrides a reading fixed by hand
            sc = load_script(nxt)
            apply_fixed(sc, fixed)
            save_script(nxt, sc)
        job["script"] = nxt
    s.wait_gpu(ep, "synthesis")
    s.set_lane("gpu", ep, "speak", f"pass {rnd + 1}: synthesizing")
    t = time.time()
    job["synthT0"] = round(t, 3)
    job["redone"] = []
    with s.lock:
        s.gpu_jobs += 1
    try:
        if s.fake:
            job["synthesized"], job["failed"] = fake_synthesize(s, ep, job["script"])
        else:
            params = {"path": job["script"], "out": ep.tts, "python": c["tts_python"], "device": c.get("device")}
            b = c.get("batch")
            if isinstance(b, int) and b > 0:
                params["batch"] = b
            env = {"FILMCRAFT_TTS_BATCH": str(b)} if isinstance(b, int) and b > 0 else {}
            if c.get("tts_script"):
                params["script"] = c["tts_script"]
            cap = s.synth_vram_cap()
            if cap and c.get("tts_script"):
                # the synthesizer is held to `cap` GB so that the check of the episode before fits beside it; the
                # wrapper has the synthesizer's file name, so the cache keys (they hold the name) stay the same
                params["script"] = s.tts_wrapper()
                env.update(SERIES_TTS_TARGET=os.path.abspath(c["tts_script"]), SERIES_TTS_VRAM_GB=str(cap))
            out = ep.f(f"speak-p{rnd + 1}", "synth.json")
            r = s.cli(ep, "script.synthesize", params, out, env=env or None)
            job["synthesized"] = len(r["synthesized"]) if isinstance(r.get("synthesized"), list) else r.get("synthesized")
            job["failed"] = len(r["failed"]) if isinstance(r.get("failed"), list) else int(r.get("failed") or 0)
            job["redone"] = [x.get("id") for x in (r.get("lines") or [])[:MAX_LINES] if isinstance(x, dict) and x.get("status") == "synthesized"]
            s.note_oom(ep, out)
    finally:
        with s.lock:
            s.gpu_jobs -= 1
    job["tSynth"] = time.time() - t


def speak_check(s: Series, ep: Episode, job: dict) -> dict:
    """The reading check of the pass just synthesized (a fix round: only the lines synthesized again), sifted.
    Returns the round's record (also appended to the job and saved)."""
    c = s.c
    rnd = len(job["rounds"])
    rounds = job["rounds"]
    s.wait_gpu(ep, "the reading check")
    chk = ep.f(f"speak-p{rnd + 1}", "check.json")
    prev_full = try_json(rounds[-1].get("check")) if rounds else (try_json(job["carried"]["report"]) if job.get("carried") else None)
    check_path, only = job["script"], None
    if (rounds or job.get("carried")) and str(c.get("check_fix_rounds") or "changed") != "all" and isinstance(prev_full, dict):
        only = changed_lines(load_script(job["before"]), load_script(job["script"]), job.get("redone") or ())
        check_path = ep.f(f"speak-p{rnd + 1}", "changed.fcscript.json")
        write_json(check_path, sub_script(load_script(job["script"]), only))
    s.set_lane("check" if s.overlap else "gpu", ep, "speak", f"pass {rnd + 1}: listening (ASR){'' if only is None else f', {len(only)} lines'}")
    t = time.time()
    part = chk if only is None else ep.f(f"speak-p{rnd + 1}", "check.part.json")
    with s.lock:
        s.gpu_jobs += 1
    try:
        if only is not None and not only:
            write_json(part, {"version": 1, "lines": {}})
        elif s.fake:
            fake_check(s, ep, check_path, part, rnd)
        else:
            args = ["check", "--script", check_path, "--tts-dir", ep.tts, "--names", s.check_names_path, "--whisper", c["whisper"],
                    "--ctc", c["ctc"], "--device", c.get("asr_device") or "cuda", "--report", part]
            if c.get("overrides"):
                args += ["--overrides", c["overrides"]]
            s.py(ep, s.tool("tts_readings"), *args, python=c["tts_python"], out=ep.f(f"speak-p{rnd + 1}", "check.stdout.json"))
    finally:
        with s.lock:
            s.gpu_jobs -= 1
    if only is not None:
        write_json(chk, merge_reports(prev_full, try_json(part) or {}, only))
    rep = try_json(chk) or {}
    flagged = sum(1 for v in (rep.get("lines") or {}).values() if isinstance(v, dict) and v.get("words")) if isinstance(rep.get("lines"), dict) else 0
    sifted_rep, sift = sift_check(rep, line_texts(load_script(job["script"])), job["names"], c.get("check") or {},
                                  protected=fixed_surfaces(s.fixed_for(ep)), judge=s.context_judge(ep))
    sifted_path = ep.f(f"speak-p{rnd + 1}", "check.sifted.json")
    write_json(sifted_path, sifted_rep)
    write_json(ep.f(f"speak-p{rnd + 1}", "sift.json"), sift)
    rec = {"round": rnd + 1, "script": job["script"], "synthesized": job.get("synthesized"), "failed": job.get("failed"), "flagged": flagged,
           "real": len(sift["left"]), "aliasedLines": len(sift["aliased"]), "siftedWords": sum(len(v) for v in sift["sifted"].values()),
           "synthSeconds": round(job.get("tSynth") or 0, 1), "checkSeconds": round(time.time() - t, 1),
           "checkedLines": len(only) if only is not None else None, "synthT0": job.get("synthT0"), "checkT0": round(t, 3),
           "checkT1": round(time.time(), 3), "check": chk, "sifted": sifted_path, "doubtful": sum(len(v) for v in sift["doubtful"].values()),
           "carried": bool(job.get("carried")) and not rounds, "sift": ep.f(f"speak-p{rnd + 1}", "sift.json")}
    rounds.append(rec)
    ep.log(f"speak pass {rnd + 1}: synthesized {rec['synthesized']}, failed {rec['failed']}, flagged {flagged} lines, after sifting {rec['real']} "
           f"(misheard names {rec['aliasedLines']} lines, words taken out {rec['siftedWords']}"
           f"{'' if only is None else f', checked {len(only)} lines'})")
    ep.state["speakProgress"] = {"key": job["key"], "script": job["script"], "rounds": rounds, "carried": job.get("carried")}
    ep.save()
    return rec


def speak_result(s: Series, ep: Episode, job: dict) -> dict:
    rounds = job["rounds"]
    last = rounds[-1] if rounds else {}
    sift = try_json(last.get("sift")) or {}
    manifest = os.path.join(ep.tts, "manifest.json")
    return {"script": job["script"], "outputs": [manifest] if os.path.isfile(manifest) else [],
            "warnings": int(last.get("real") or 0) + int(last.get("failed") or 0),
            "info": {"rounds": rounds, "misreadLines": last.get("real"), "flaggedLines": last.get("flagged"), "failed": last.get("failed"),
                     "check": last.get("check"), "misreadsLeft": sift.get("left") or {}, "misheard": sift.get("aliased") or {},
                     "doubtful": sift.get("doubtful") or {}, "carried": job.get("carried"),
                     "manifestSha256": s.hasher.sha(manifest)}}


def st_speak(s: Series, ep: Episode, inp: str) -> dict:
    """Synthesis and checks one after the other (the GPU lane alone)."""
    job = speak_start(s, ep, inp, ep.st("speak").get("key"))
    while speak_more(job):
        speak_synth(s, ep, job)
        speak_check(s, ep, job)
    return speak_result(s, ep, job)


def fake_synthesize(s: Series, ep: Episode, script: str) -> tuple[int, int]:
    """A silent 0.3 s WAV for every line to synthesize that has none for its text (the cache)."""
    sc = load_script(script)
    man_path = os.path.join(ep.tts, "manifest.json")
    man = try_json(man_path) or {}
    lines = man.get("lines") if isinstance(man.get("lines"), dict) else {}
    made = 0
    per = float((s.c.get("fake") or {}).get("synth_seconds_per_line", 0.002))
    for l in synth_lines(sc):
        lid = l.get("id")
        if not isinstance(lid, str):
            continue
        name = re.sub(r"[^0-9A-Za-z_\-]", "_", lid)[:120] + ".wav"
        p = os.path.join(ep.tts, name)
        sig = hashlib.sha256((str(l.get("reading") or l.get("text"))).encode("utf-8")).hexdigest()[:16]
        if os.path.isfile(p) and isinstance(lines.get(lid), dict) and lines[lid].get("text") == sig:
            continue
        with wave.open(p, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(b"\x00\x00" * 7200)
        lines[lid] = {"file": name, "text": sig}
        made += 1
        if per > 0:
            time.sleep(per)
    write_json(man_path, {"fake": True, "lines": lines})
    return made, 0


def fake_check(s: Series, ep: Episode, script: str, report: str, rnd: int) -> int:
    """Each pass flags a share of the lines (fake.misread_share, one share per pass; chosen by their id), each with a
    two-character word of its text."""
    shares = (s.c.get("fake") or {}).get("misread_share", [0.05, 0.0])
    shares = shares if isinstance(shares, list) else [shares]
    try:
        share = float(shares[rnd]) if rnd < len(shares) else 0.0
    except (TypeError, ValueError):
        share = 0.0
    out = {}
    for l in synth_lines(load_script(script)):
        lid = l.get("id")
        if isinstance(lid, str) and int(hashlib.sha256(lid.encode("utf-8")).hexdigest()[:4], 16) < share * 65536:
            core = re.sub(r"[^ぁ-ヺ一-鿿々]", "", str(l.get("text") or ""))
            out[lid] = {"spoken": l.get("text"), "whisper": "", "words": {core[:2]: "ふぇいく"} if len(core) >= 2 else {}}
        elif isinstance(lid, str):
            out[lid] = {"spoken": l.get("text"), "whisper": "", "words": {}}  # as the real check: every line it heard
    asr = float((s.c.get("fake") or {}).get("check_seconds_per_pass", 0) or 0)
    if asr > 0:
        time.sleep(min(60.0, asr))
    write_json(report, {"version": 1, "fake": True, "lines": out})
    return sum(1 for v in out.values() if v["words"])


def fx_conf(s: Series) -> dict:
    f = s.c.get("fx")
    return f if isinstance(f, dict) else {}


def fx_dir(ep: Episode) -> str:
    return os.path.join(ep.work, "tts_fx")


def fx_targets(script: dict, conf: dict) -> list[str]:
    """Ids of the synthesized lines the fx recipe is for: a speaker of `fx.speakers`, or narration (narrator,
    narrator_<pov>) in a scene whose point of view is in `fx.narration_pov`. Recorded lines never."""
    speakers = {x for x in (conf.get("speakers") or []) if isinstance(x, str)}
    povs = {x for x in (conf.get("narration_pov") or []) if isinstance(x, str)}
    out = []
    for sc, l in iter_lines(script):
        if not to_synthesize(l) or not isinstance(l.get("id"), str):
            continue
        sp = l.get("speaker") if isinstance(l.get("speaker"), str) else ""
        narr = sp == "narrator" or sp.startswith("narrator_")
        if sp in speakers or (narr and sc.get("pov") in povs):
            out.append(l["id"])
    return out


def fx_jobs(s: Series, ep: Episode, inp: str) -> tuple[dict, list[tuple[str, str]], str]:
    """(tts manifest lines, [(line id, synthesized wav)] to process, why it cannot run or "")."""
    man = try_json(os.path.join(ep.tts, "manifest.json")) or {}
    lines = man.get("lines") if isinstance(man, dict) and isinstance(man.get("lines"), dict) else {}
    try:
        sc = load_script(inp)
    except (OSError, ValueError) as e:
        return lines, [], f"cannot read {inp}: {e}"
    jobs = []
    for lid in fx_targets(sc, fx_conf(s)):
        e = lines.get(lid)
        f = e.get("file") if isinstance(e, dict) else None
        if isinstance(f, str) and f and os.path.basename(f) == f:
            jobs.append((lid, os.path.join(ep.tts, f)))
    return lines, jobs, ""


def in_fx(s: Series, ep: Episode, inp: str):
    c = fx_conf(s)
    if not c.get("enabled"):
        return {}, {}, "left out: fx.enabled is false (build reads tts/)"
    m = os.path.join(ep.tts, "manifest.json")
    files = {m: s.hasher.sha(m)}
    tool = c.get("tool") or ""
    if isinstance(tool, str) and os.path.isfile(tool):
        files[tool] = s.hasher.sha(tool)
        sv = os.path.join(os.path.dirname(tool), "lo_snake_voice.py")  # the recipes live there
        if os.path.isfile(sv):
            files[sv] = s.hasher.sha(sv)
    _, jobs, _ = fx_jobs(s, ep, inp)
    for _, w in jobs:
        files[w] = s.hasher.sha(w)
    params = {k: c.get(k) for k in ("speakers", "narration_pov", "recipe", "filter")}
    return files, params, ""


def st_fx(s: Series, ep: Episode, inp: str) -> dict:
    c = fx_conf(s)
    tool = c.get("tool") or ""
    if not (isinstance(tool, str) and os.path.isfile(tool)):
        raise StageError(f"fx: no tool {tool}")
    lines, jobs, why = fx_jobs(s, ep, inp)
    if why:
        raise StageError(f"fx: {why}")
    d = fx_dir(ep)
    part = d + ".part"
    shutil.rmtree(part, ignore_errors=True)
    os.makedirs(part, exist_ok=True)
    targets = {lid for lid, _ in jobs}
    linked = 0
    for lid, e in list(lines.items())[:MAX_LINES]:
        f = e.get("file") if isinstance(e, dict) else None
        if lid in targets or not isinstance(f, str) or os.path.basename(f) != f:
            continue
        src = os.path.join(ep.tts, f)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(part, f)
        try:
            os.link(src, dst)
        except OSError:
            shutil.copyfile(src, dst)
        linked += 1
    job_path = ep.f("fx", "jobs.json")
    write_json(job_path, [{"in": w, "out": os.path.join(part, os.path.basename(w))} for _, w in jobs])
    failed = []
    if jobs:
        args = ["--jobs", job_path, "--fx", str(c.get("recipe") or "machine-strong"), "--ffmpeg", str(c.get("ffmpeg") or "ffmpeg")]
        if c.get("filter"):
            args += ["--filter", str(c["filter"])]
        try:
            o = s.py(ep, tool, *args, out=ep.f("fx", "stdout.json"), python=s.c.get("tts_python"))
            failed = last_json_line(o).get("failed") or []
        except StageError as e:
            rep = try_json(ep.f("fx", "stdout.json")) or {}
            failed = rep.get("failed") if isinstance(rep, dict) and rep.get("failed") else [{"in": "*", "error": str(e)}]
    if failed:
        raise StageError(f"fx: {len(failed)} WAVs not processed (first: {failed[0]})")
    write_json(os.path.join(part, "manifest.json"), {"version": 1, "lines": lines, "fx": {
        "recipe": c.get("recipe"), "filter": c.get("filter"), "lines": sorted(targets)}})
    shutil.rmtree(d, ignore_errors=True)
    os.replace(part, d)
    man = os.path.join(d, "manifest.json")
    return {"script": inp, "outputs": [man], "info": {"processed": len(jobs), "linked": linked, "dir": d.replace("\\", "/"),
                                                      "ids": sorted(targets)[:500], "manifestSha256": s.hasher.sha(man)}}


def build_audio_dir(s: Series, ep: Episode) -> str:
    """The folder anime.run takes the synthesized audio from: tts_fx/ when the fx stage made it, else tts/."""
    if fx_conf(s).get("enabled") and ep.st("fx").get("status") == "done" and os.path.isfile(os.path.join(fx_dir(ep), "manifest.json")):
        return fx_dir(ep)
    return ep.tts


def in_after_speak(s: Series, ep: Episode, inp: str):
    m = os.path.join(build_audio_dir(s, ep), "manifest.json")
    # a rebuilt CLI builds again (it may lay out the pictures differently)
    cli = s.c.get("cli") or ""
    return {m: s.hasher.sha(m)}, {"build": s.c.get("build_options"), "cli": cli, "cliSha256": None if s.fake else s.hasher.sha(cli),
                                  "fake": s.fake}, ""


def in_export(s: Series, ep: Episode, inp: str):
    files, params, pend = in_after_speak(s, ep, inp)
    proj = project_path(ep)
    files[proj] = s.hasher.sha(proj)
    params = dict(params, burn=bool(s.c.get("burn_captions", True)), outDir=s.c.get("out_dir"))
    return files, params, pend


def project_path(ep: Episode) -> str:
    return os.path.join(ep.work, f"{ep.tag}.fcproj")


def st_build(s: Series, ep: Episode, inp: str) -> dict:
    out = ep.f("build", "json")
    proj = project_path(ep)
    if s.fake:
        time.sleep(float((s.c.get("fake") or {}).get("build_seconds", 0.3)))
        if ep.ep in ((s.c.get("fake") or {}).get("fail_episodes") or []):
            raise StageError("build: a failure asked for by fake.fail_episodes")
        n = len(line_ids(load_script(inp)))
        r = {"fake": True, "ok": True, "sequence": 1, "steps": [
            {"step": "validate", "ok": True, "errors": 0, "warnings": 0},
            {"step": "build", "ok": True, "sequence": 1, "seconds": round(n * 3.9, 1), "lines": n, "warnings": [], "withoutAudio": []},
            {"step": "check", "ok": True, "errors": 0, "warnings": 0, "problems": [], "stats": {"seconds": round(n * 3.9, 1)}}]}
        write_json(out, r)
        with io.open(proj, "w", encoding="utf-8") as f:
            f.write("fake project\n")
    else:
        params = dict(s.c.get("build_options") or {}, path=inp, out=build_audio_dir(s, ep), name=f"EVE TFA {ep.tag}", synthesize=False, check=True)
        r = s.cli(ep, "anime.run", params, out, pre=["--save-as", proj])
    steps = build_steps(r)
    b = steps.get("build") or {}
    if not b.get("ok") or not os.path.isfile(proj):
        why = r.get("failedStep") or ("no project saved" if b.get("ok") else "build")
        raise StageError(f"build: anime.run failed at {why} (see {out})")
    warn = b.get("warnings")
    wo = b.get("withoutAudio")
    nw = (len(warn) if isinstance(warn, list) else int(warn or 0)) + (len(wo) if isinstance(wo, list) else int(wo or 0))
    return {"script": inp, "outputs": [out, proj], "warnings": nw,
            "info": {"seconds": b.get("seconds"), "sequence": b.get("sequence", r.get("sequence")), "clips": b.get("clips"),
                     "withoutAudio": len(wo) if isinstance(wo, list) else wo}}


def st_check(s: Series, ep: Episode, inp: str) -> dict:
    """The check step of the build (anime.run ran it on the sequence it built)."""
    if s.fake:
        time.sleep(float((s.c.get("fake") or {}).get("check_seconds", 0.0)))
    out = ep.f("build", "json")
    r = {}
    if os.path.isfile(out):
        with io.open(out, encoding="utf-8", errors="replace") as f:
            r = cli_result(f.read(MAX_SCRIPT_BYTES))
    chk = build_steps(r).get("check")
    if not isinstance(chk, dict):
        raise StageError(f"check: the build ran no check (see {out})")
    errors = int(chk.get("errors") or 0)
    if errors and not s.c.get("export_on_check_errors", True):
        raise StageError(f"check: {errors} errors (export_on_check_errors is false)")
    codes: dict[str, int] = {}
    for p in (chk.get("problems") or [])[:100_000] if isinstance(chk.get("problems"), list) else []:
        if isinstance(p, dict):
            k = str(p.get("code") or p.get("kind") or "?")
            codes[k] = codes.get(k, 0) + 1
    stats = chk.get("stats") if isinstance(chk.get("stats"), dict) else {}
    return {"script": inp, "outputs": [out], "warnings": int(chk.get("warnings") or 0) + errors,
            "info": {"ok": chk.get("ok") is not False and not errors, "errors": errors, "warnings": chk.get("warnings"), "codes": codes,
                     "seconds": stats.get("seconds"), "linesWithoutAudio": stats.get("linesWithoutAudio")}}


def take_scratch(s: Series) -> str:
    """A place on the RAM disk for one export, or "" (no room: the work folder is used)."""
    d = s.c.get("export_scratch")
    if not d:
        return ""
    dk = s.c.get("disk", {})
    with s.lock:
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            return ""
        free = s.probe.free(d) or 0
        n = scratch_slots(free, s.probe.ram_free(), float(dk.get("scratch_per_export_gb", 2.5)), float(dk.get("min_free_gb_tmp", 1)),
                          float(dk.get("min_free_ram_gb", 8)), s.scratch_users, int(dk.get("max_scratch_exports", 3)))
        if n <= 0:
            return ""
        s.scratch_users += 1
        return d


def st_export(s: Series, ep: Episode, inp: str) -> dict:
    dest = os.path.join(s.c["out_dir"], f"tfa.{ep.tag}.mp4")
    scratch = take_scratch(s)
    tmp = os.path.join(scratch or ep.work, f"{ep.tag}.export.mp4")
    try:
        if s.c.get("export_scratch") and not scratch:
            ep.log(f"export: no room on {s.c['export_scratch']} (disk or memory), written in the work folder")
        for p in (tmp, tmp + ".part"):
            if os.path.isfile(p):
                os.remove(p)
        if s.fake:
            time.sleep(float((s.c.get("fake") or {}).get("export_seconds", 2.0)))
            with open(tmp, "wb") as f:
                f.write(b"FAKE MP4 " + ep.tag.encode())
            r = {"fake": True}
        else:
            q = {"path": tmp, "start": True, "wait": True, "burnCaptions": bool(s.c.get("burn_captions", True))}
            seq = ep.info("build").get("sequence")
            if isinstance(seq, int):
                q["sequences"] = [seq]
            r = s.cli(ep, "export.queue.add", q, ep.f("export", "json"), pre=["--project", project_path(ep)])
            ids = r.get("added") if isinstance(r.get("added"), list) else []
            items = r.get("items") if isinstance(r.get("items"), list) else []
            item = next((i for i in items if isinstance(i, dict) and ids and i.get("id") == ids[0]), None)
            status = item.get("status") if isinstance(item, dict) else "unknown"
            if status != "done":
                raise StageError(f"export ended as {status}: {(item or {}).get('error') or ''}")
        if not os.path.isfile(tmp):
            raise StageError(f"export: no file {tmp}")
        os.makedirs(s.c["out_dir"], exist_ok=True)
        part = dest + ".part"
        shutil.move(tmp, part)  # off the work / RAM disk at once (the work drive has little room)
        os.replace(part, dest)
    finally:
        if scratch:
            with s.lock:
                s.scratch_users -= 1
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except OSError:
            pass
    return {"script": inp, "outputs": [dest], "info": {"mp4": dest.replace("\\", "/"), "bytes": os.path.getsize(dest), "viaScratch": bool(scratch),
                                                       "burnCaptions": bool(s.c.get("burn_captions", True))}}


def st_result(s: Series, ep: Episode, inp: str) -> dict:
    sp, chk, fe = ep.info("speak"), ep.info("check"), ep.info("fetch")
    misreads = sp.get("misreadsLeft") if isinstance(sp.get("misreadsLeft"), dict) else {}
    misheard = sp.get("misheard") if isinstance(sp.get("misheard"), dict) else {}
    left_out = {st: ep.st(st).get("note") for st in STAGES if ep.st(st).get("status") == "skipped"}
    mp4 = ep.info("export").get("mp4") or ""
    r = {"episode": ep.ep, "ok": bool(chk.get("ok")) and os.path.isfile(mp4), "mp4": mp4,
         "seconds": chk.get("seconds") or ep.info("build").get("seconds"), "checkErrors": chk.get("errors"), "checkWarnings": chk.get("warnings"),
         "checkCodes": chk.get("codes"), "misreadsLeft": misreads, "misreadLines": sp.get("misreadLines"),
         "misheardByRecogniser": misheard, "silentLines": ep.info("silent").get("lines"), "synthFailed": sp.get("failed"),
         "rounds": len(sp.get("rounds") or []), "labelsToReview": ep.info("labels").get("labelsToReview"),
         "spritesWithoutMouth": ep.info("variants").get("spritesWithoutMouth"), "withoutAudio": ep.info("build").get("withoutAudio"),
         "readings": ep.info("readings").get("source"), "stagesLeftOut": left_out, "source": fe.get("source"),
         "sourceSha256": fe.get("sourceSha256"), "sourceLines": fe.get("lines"), "synthLines": ep.info("sounds").get("synthLinesAfter") or ep.info("silent").get("synthLinesAfter") or fe.get("synthLines"),
         "script": inp.replace("\\", "/"), "tts": ep.tts.replace("\\", "/"), "cli": s.c.get("cli"), "batch": s.c.get("batch"), "fake": s.fake,
         "stageSeconds": {st: ep.st(st).get("seconds") for st in STAGES if ep.st(st).get("seconds") is not None}}
    out = os.path.join(s.c["out_dir"], f"{ep.tag}.result.json")
    write_json(out, r)
    write_json(ep.f("result", "json"), r)
    # the series list is brought up to date as each episode ends (this episode's record is not saved yet)
    ep.state["stages"]["result"] = dict(ep.st("result"), status="done")
    s.write_results()
    return {"script": inp, "outputs": [out], "warnings": len(misreads)}


def in_result(s: Series, ep: Episode, inp: str):
    files = {}
    for st in ("check", "export"):
        for o in ep.st(st).get("outputs") or []:
            files[o] = s.hasher.sha(o)
    return files, {}, ""


# ---------------------------------------------------------------- TFA specific stages
SIDE_HERO = {"k": "kojiro", "m": "marina"}


def st_readings(s: Series, ep: Episode, inp: str) -> dict:
    r = s.c.get("readings") or {}
    if (r.get("source") or "") != "tfa":
        return st_readings_orig(s, ep, inp)
    sys.path.insert(0, HERE)
    sys.dont_write_bytecode = True
    import tfa_readings as TRD
    d = read_json(r["dict"])
    words = TRD.Words(d.get("words", d) if isinstance(d, dict) else {})
    sc = load_script(inp)
    out = out_path(ep, "readings")
    n = {"reading": 0, "symbol": 0, "english": 0, "speakerFilled": 0}
    for scn, l in iter_lines(sc):
        if l.get("kind") != "direction" and isinstance(l.get("text"), str) and l["text"].strip() and not l.get("speaker"):
            side = (scn.get("source") or {}).get("side") if isinstance(scn.get("source"), dict) else None
            l["speaker"] = SIDE_HERO.get(side, "kojiro")
            n["speakerFilled"] += 1
        if not to_synthesize(l):
            continue
        p = TRD.prepare(l["text"], words)
        if p["synth"] is None:
            l["spoken"] = False
            n["symbol"] += 1
        elif p["kind"] == "english":
            l["spoken"] = False
            n["english"] += 1
        else:
            if p["synth"] != l["text"]:
                l["reading"] = p["synth"]
                n["reading"] += 1
    save_script(out, sc)
    return {"script": out, "info": dict(n, source="tfa", withReading=sum(1 for l in synth_lines(sc) if l.get("reading")))}


def screen_conf(s: Series) -> dict:
    c = dict(s.c.get("screen") or {})
    c.setdefault("bg_dir", os.path.join(s.c["work_root"], "bg"))
    c.setdefault("face_dir", os.path.join(s.c["work_root"], "faces"))
    c.setdefault("face_style", "cutout")
    c.setdefault("face_scale", 2.5)
    c.setdefault("canvas", [1280, 720])
    c.setdefault("picture", [960, 720])
    c.setdefault("speaker_abbr", {})
    c.setdefault("assets", "")
    return c


_FACE_INDEX: dict = {}


def face_items(c: dict) -> dict:
    """{abbr: {face name: large PNG path}} from the asset index."""
    key = c.get("assets") or ""
    if key not in _FACE_INDEX:
        out = {}
        d = try_json(key) if key else None
        for ab, v in ((d or {}).get("faces") or {}).items():
            out[ab] = {n: (it.get("large") or {}).get("path") for n, it in (v.get("items") or {}).items() if isinstance(it, dict)}
        _FACE_INDEX[key] = out
    return _FACE_INDEX[key]


VOICE_DIR = re.compile(r"/([a-z]{3})_[^/]*/[^/]*$")


def line_abbr(line: dict, speaker_abbr: dict) -> str | None:
    """The voice (and so the face) of a line: the folder of its recording, else the speaker's decided voice."""
    vf = line.get("voiceFile")
    if isinstance(vf, str):
        m = VOICE_DIR.search(vf.replace("\\", "/"))
        if m:
            return m.group(1)
    sp = line.get("speaker")
    return speaker_abbr.get(sp) if isinstance(sp, str) else None


def face_of_line(line: dict, c: dict) -> str | None:
    """The face picture of the character whose voice the line is, or None (no window). `face` of the line counts only
    when it is that character's own."""
    ab = line_abbr(line, c["speaker_abbr"])
    items = face_items(c).get(ab or "")
    if not items:
        return None
    f = line.get("face")
    name = f if isinstance(f, str) and f.startswith(ab + "_") and f in items else f"{ab}_01"
    return items.get(name) if isinstance(items.get(name), str) and os.path.isfile(items[name]) else None


def portrait_for(path: str, c: dict) -> tuple[str, tuple]:
    sys.path.insert(0, HERE)
    sys.dont_write_bytecode = True
    import tfa_faces as TF
    st = os.stat(path)
    key = hashlib.sha1(f"{os.path.abspath(path)}|{st.st_size}|{st.st_mtime_ns}|{c['face_style']}|{c['face_scale']}|v2".encode()).hexdigest()[:16]
    dst = os.path.join(c["face_dir"], key + ".png")
    if not os.path.isfile(dst):
        TF.render(path, dst, c["face_style"], float(c["face_scale"]))
    from PIL import Image
    with Image.open(dst) as im:
        return dst, im.size


def compose_bg(path: str, outdir: str, canvas, picture) -> str:
    """The 512x240 picture stretched into the 4:3 picture area (960x720) on a black canvas (layout A); other sizes
    keep their aspect. Cached by path, size and time."""
    from PIL import Image
    st = os.stat(path)
    key = hashlib.sha1(f"{os.path.abspath(path)}|{st.st_size}|{st.st_mtime_ns}|{canvas}|{picture}|v1".encode()).hexdigest()[:16]
    dst = os.path.join(outdir, key + ".png")
    if os.path.isfile(dst):
        return dst
    os.makedirs(outdir, exist_ok=True)
    im = Image.open(path).convert("RGB")
    w, h = im.size
    pw, ph = picture
    if abs(w / max(1, h) - 512 / 240) < 0.05:
        size = (pw, ph)
    else:
        k = min(pw / w, ph / h)
        size = (max(1, round(w * k)), max(1, round(h * k)))
    im = im.resize(size, Image.LANCZOS)
    cv = Image.new("RGB", tuple(canvas), (0, 0, 0))
    cv.paste(im, ((canvas[0] - size[0]) // 2, (canvas[1] - size[1]) // 2))
    tmp = f"{dst}.{os.getpid()}.{threading.get_ident()}.tmp"
    cv.save(tmp, "PNG")
    os.replace(tmp, dst)
    return dst


def in_variants(s: Series, ep: Episode, inp: str):
    files = {os.path.abspath(__file__): s.hasher.sha(os.path.abspath(__file__)), os.path.join(HERE, "tfa_faces.py"): s.hasher.sha(os.path.join(HERE, "tfa_faces.py"))}
    return files, {"screen": screen_conf(s)}, ""


def st_variants(s: Series, ep: Episode, inp: str) -> dict:
    """Layout A (picture 960x720 centred, black bars) and the face window of the line's voice as its subCg: a portrait
    standing on the picture's bottom edge at its left. A line without a face for its voice shows none (the window of
    the line before never stays)."""
    c = screen_conf(s)
    sc = load_script(inp)
    out = out_path(ep, "variants")
    nb = nf = nmiss = 0
    mismatch = 0
    for scn in sc.get("scenes") or []:
        if not isinstance(scn, dict):
            continue
        bg = scn.get("background")
        if isinstance(bg, str) and os.path.isfile(bg):
            scn["background"] = compose_bg(bg, c["bg_dir"], c["canvas"], c["picture"])
            nb += 1
        elif isinstance(bg, str):
            nmiss += 1
        shown = False
        for l in scn.get("lines") if isinstance(scn.get("lines"), list) else []:
            if not isinstance(l, dict):
                continue
            img = None if l.get("video") or l.get("kind") == "direction" else face_of_line(l, c)
            if img:
                dst, (w, h) = portrait_for(img, c)
                l["subCg"] = dst
                l["subCgAnchor"] = [round((c["canvas"][0] / 2 - c["picture"][0] / 2 + 8 + w / 2) / c["canvas"][0], 4), round((c["canvas"][1] - h / 2) / c["canvas"][1], 4)]
                shown = True
                nf += 1
            elif shown:
                l["subCg"] = ""
                shown = False
    save_script(out, sc)
    return {"script": out, "warnings": nmiss, "info": {"backgrounds": nb, "faceLines": nf, "backgroundsMissing": nmiss}}


DEFAULT_STAGES = {
    "fetch": Stage(st_fetch),
    "narrator": Stage(st_narrator),
    "silent": Stage(st_silent, in_silent),
    "edges": Stage(st_edges, in_edges),
    "voices": Stage(st_voices, in_voices),
    "sounds": Stage(st_sounds, in_sounds),
    "variants": Stage(st_variants, in_variants),
    "readings": Stage(st_readings, in_readings),
    "labels": Stage(st_labels, in_labels),
    "styles": Stage(st_styles, in_styles),
    "validate": Stage(st_validate, in_cli),
    "speak": Stage(st_speak, in_speak),
    "fx": Stage(st_fx, in_fx),
    "build": Stage(st_build, in_after_speak),
    "check": Stage(st_check, in_after_speak),
    "export": Stage(st_export, in_export),
    "result": Stage(st_result, in_result),
}


# ---------------------------------------------------------------- dry run and estimates

def dry_run(s: Series) -> int:
    """What would run for each episode, without running or writing anything (a stage after one that would
    run is shown as `after` since its key depends on that stage's output)."""
    s.prepare_shared()
    why = s.check_cli() if not s.fake else ""
    if why:
        s.log(f"note: a real run would be refused: {why}")
    why = s.check_tts() if not s.fake else ""
    if why:
        s.log(f"note: a real run would be refused: {why}")
    for ep in s.eps:
        plan = []
        for name in STAGES:
            if LANE_OF[name] not in s.lanes:
                continue
            try:
                inp, key, skip = s.key_of(ep, name)
            except StageError as e:
                plan.append(f"{name}: after")
                continue
            if s.fresh(ep, name, key):
                plan.append(f"{name}: up to date")
                continue
            plan.append(f"{name}: {'skip (' + skip + ')' if skip else 'run'}")
            # the stages after it read what it would write; nothing is written, so they show as `after`
            ep.state["stages"][name] = {"status": "planned", "key": key, "script": None}
        s.log(f"{ep.tag}: " + "; ".join(plan))
    e = s.estimates()
    s.log(f"estimate: GPU {fmt_secs(e['gpuLeftSeconds'])}, CPU {fmt_secs(e['cpuLeftSeconds'])}, all {fmt_secs(e['leftSeconds'])} (ends about {e['endsAt']})")
    return 0


def speak_jobs(n: int, est: dict, batch: int, rates: dict, rounds: int, narrow: bool, combine: bool) -> list[tuple[str, float]]:
    """The synthesis (S) and check (C) jobs of one episode in order, with their seconds."""
    load = float(est.get("model_load_seconds", 140))
    aload = float(est.get("asr_load_seconds", 30))
    asr = max(0.01, float(est.get("asr_lines_per_second", 1.2)))
    shares = list(est.get("misread_share", [0.34, 0.064]))[: max(0, int(rounds))]
    # the measured rate of a whole synthesis includes its model load; combined runs (several episodes in one process,
    # 400 lines a load) share the loads
    first = n / rate_for(rates, batch) - (load * 0.45 if combine else 0.0)
    jobs = [("S", max(1.0, first)), ("C", aload + n / asr)]
    for sh in shares:
        left = n * float(sh)
        if left < 0.5:
            break
        jobs.append(("S", (load * (0.25 if combine else 1.0)) + left / rate_for(rates, max(1, min(batch, int(left))))))
        if narrow:
            jobs.append(("C", aload + left / max(0.01, float(est.get("asr_changed_lines_per_second", asr)))))
        else:
            jobs.append(("C", aload + n / max(0.01, float(est.get("asr_recheck_lines_per_second", asr)))))
    return jobs


def simulate_speak(eps: list[list[tuple[str, float]]], overlap: bool) -> tuple[float, list[float]]:
    """End of the GPU work and when each episode is spoken: one lane in order, or (overlap) synthesis on one lane
    and checks on another, a fix synthesis before a new episode."""
    if not overlap:
        t, ends = 0.0, []
        for jobs in eps:
            t += sum(d for _, d in jobs)
            ends.append(t)
        return t, ends
    gpu_free = chk_free = 0.0
    nxt = [0] * len(eps)  # next job index per episode
    ready = [0.0] * len(eps)  # when the episode's next job may start
    ends = [0.0] * len(eps)
    started = 0
    while True:
        # the check lane: every episode whose next job is a check, earliest first
        progressed = False
        for i in sorted(range(len(eps)), key=lambda k: ready[k]):
            if nxt[i] < len(eps[i]) and eps[i][nxt[i]][0] == "C" and i < started:
                st = max(chk_free, ready[i])
                chk_free = ready[i] = st + eps[i][nxt[i]][1]
                nxt[i] += 1
                ends[i] = ready[i]
                progressed = True
        # the GPU lane: a fix synthesis that is ready by the time the lane is free, else the next new episode
        fix = [i for i in range(started) if nxt[i] < len(eps[i]) and eps[i][nxt[i]][0] == "S" and nxt[i] > 0]
        fix_now = [i for i in fix if ready[i] <= gpu_free]
        if fix_now or (fix and started >= len(eps)):
            i = min(fix_now or fix, key=lambda k: ready[k])
        elif started < len(eps):
            i = started
            started += 1
        elif not progressed:
            break
        else:
            continue
        st = max(gpu_free, ready[i])
        gpu_free = ready[i] = st + eps[i][nxt[i]][1]
        nxt[i] += 1
        ends[i] = ready[i]
    return max([gpu_free, chk_free] + ends), ends


def option_table(c: dict, synth: list[int]) -> list[dict]:
    """GPU time and end of the run for the ways of running the checks (batch 8, CPU lanes 3, each rate profile)."""
    est = c.get("estimate", {})
    profiles = est.get("profiles") or {"config": est.get("synth_lines_per_second", {})}
    rounds = int(c.get("max_rounds") or 2)
    lanes = 3
    slow = float((est.get("cpu_slowdown") or {}).get(str(lanes), 1.0))
    cpu = float(est.get("build_seconds", 9)) + float(est.get("export_seconds", 699))
    rows = []
    for prof, rates in profiles.items():
        for name, narrow, overlap, combine in (("now: every check of all lines, one lane", False, False, False),
                                               ("+ fix rounds check only the changed lines", True, False, False),
                                               ("+ checks beside the next synthesis (overlap)", True, True, False),
                                               ("+ several episodes in one synthesis (not built)", True, True, True)):
            eps = [speak_jobs(n, est, 8, rates, rounds, narrow, combine) for n in synth]
            gpu_end, spoken = simulate_speak(eps, overlap)
            free = [0.0] * lanes
            end = gpu_end
            for t in spoken:
                k = min(range(lanes), key=lambda j: free[j])
                free[k] = max(free[k], t) + cpu * slow
                end = max(end, free[k])
            rows.append({"profile": prof, "mode": name, "gpu": fmt_secs(gpu_end), "end": fmt_secs(end), "endSeconds": round(end)})
    return rows


def estimate_table(c: dict, synth: list[int]) -> list[dict]:
    """End times for batch 8 / 1, 2..4 CPU lanes and each rate profile, from the constants."""
    est = c.get("estimate", {})
    profiles = est.get("profiles") or {"config": est.get("synth_lines_per_second", {})}
    rows = []
    for prof, rates in profiles.items():
        for batch in (8, 1):
            for lanes in (2, 3, 4):
                pairs = [estimate_episode(n, est, batch, rates, int(c.get("max_rounds") or 2)) for n in synth]
                g = [p[0] for p in pairs]
                cp = [p[1] for p in pairs]
                slow = float((est.get("cpu_slowdown") or {}).get(str(lanes), 1.0))
                end, _ = simulate(g, [x * slow for x in cp], lanes)
                rows.append({"profile": prof, "batch": batch, "cpuLanes": lanes, "gpuSeconds": round(sum(g)), "gpu": fmt_secs(sum(g)),
                             "cpuSecondsEach": round(cp[0] * slow) if cp else 0, "endSeconds": round(end), "end": fmt_secs(end)})
    return rows


# ---------------------------------------------------------------- main

def suggest_main(a) -> int:
    c = copy.deepcopy(DEFAULTS)
    if a.config:
        try:
            c = merge(c, read_json(a.config))
        except (OSError, ValueError) as e:
            print(f"cannot read the config: {e}", file=sys.stderr)
            return 2
    out = os.path.abspath(a.suggest_asr_aliases)
    if os.path.normcase(out).startswith(os.path.normcase(os.path.abspath(REPO)) + os.sep):
        print(f"{out}: inside the repository; the words are the game's", file=sys.stderr)
        return 2
    dic = (c.get("readings") or {}).get("dict")
    try:
        d = read_json(dic)
    except (OSError, ValueError, TypeError) as e:
        print(f"cannot read the reading dictionary {dic}: {e}", file=sys.stderr)
        return 2
    words = d.get("words") if isinstance(d, dict) and isinstance(d.get("words"), dict) else {}
    sug = suggest_asr_aliases(words)
    have = (c.get("check") or {}).get("asr_aliases") or {}
    rows = {k: dict(v, alreadyInConfig=k in have,
                    proposed=sorted({x["whisperKana"] for x in v["samples"] if x.get("whisperKana")})[:5]) for k, v in sug.items()}
    write_json(out, {"from": dic, "words": len(rows), "note": "proposed = what Whisper wrote (kana) for a recording heard right; "
                     "cut it down to the word's part before putting it in check.asr_aliases", "candidates": rows})
    print(json.dumps({"candidates": len(rows), "out": out}, ensure_ascii=False))
    return 0


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="JSON laid over the defaults (--write-config writes them)")
    ap.add_argument("--write-config", metavar="PATH", help="write the defaults and stop")
    ap.add_argument("--only", help="episodes, e.g. 1-3,7 (default: all)")
    ap.add_argument("--lanes", default="prep,gpu,cpu", help="lanes to run: prep, gpu, cpu (comma separated)")
    ap.add_argument("--cpu-lanes", type=int, help="CPU lanes (default: config lanes.cpu)")
    ap.add_argument("--prep-jobs", type=int, help="prep lanes (default: config lanes.prep)")
    ap.add_argument("--batch", type=int, help="lines a synthesis batch (1: one at a time; default: config batch)")
    ap.add_argument("--cli", help="filmcraft-cli (default: config cli)")
    ap.add_argument("--cli-repo", help="the source tree the CLI was built from (its age is checked against it)")
    ap.add_argument("--tts-script", help="the filmcraft_tts.py FilmCraft runs (default: config tts_script)")
    ap.add_argument("--work-root", help="the episodes' work folders (default G:/Gtemp/eve_ng_work)")
    ap.add_argument("--out-dir")
    ap.add_argument("--status-dir")
    ap.add_argument("--tmp-dir")
    ap.add_argument("--export-scratch", nargs="?", const="R:/eve_ng/run/export", metavar="DIR",
                    help="write the mp4 in this folder first (R:/eve_ng/run/export when given without a folder: the RAM disk, when it and the memory have room), then move it to --out-dir")
    ap.add_argument("--no-burn", action="store_true", help="export without the captions burnt in")
    ap.add_argument("--input-dir")
    ap.add_argument("--force", action="append", default=[], help="redo a stage (repeatable; 'all' for every stage)")
    ap.add_argument("--from-stage", choices=STAGES, help="redo this stage and every one after it")
    ap.add_argument("--allow-stale-cli", action="store_true")
    ap.add_argument("--ignore-gpu", action="store_true", help="synthesize even when the GPU looks busy")
    ap.add_argument("--fake", action="store_true", help="no synthesis, no export: silent WAVs and sleeps (folders under R:/eve_ng/run_fake)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--estimate", action="store_true", help="print the time table for batch 8/1 and 2..4 CPU lanes and stop")
    ap.add_argument("--suggest-asr-aliases", metavar="OUT.json",
                    help="from the reading dictionary's evidence (recordings heard right, Whisper wrote otherwise), write "
                         "candidates for check.asr_aliases to OUT.json (outside the repository) and stop")
    ap.add_argument("--context-check", nargs=2, metavar=("ITEMS.json", "OUT.json"), help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.context_check:
        return context_main(*a.context_check)
    if a.suggest_asr_aliases:
        return suggest_main(a)
    if a.write_config:
        write_json(a.write_config, DEFAULTS)
        print(a.write_config)
        return 0
    c = copy.deepcopy(DEFAULTS)
    if a.config:
        try:
            over = read_json(a.config)
            if not isinstance(over, dict):
                raise ValueError("the config is not a JSON object")
            c = merge(c, over)
            if isinstance(over.get("build_options"), dict):
                # handed to anime.run as it is (new options of the builder need no change here)
                c["build_options"] = copy.deepcopy(over["build_options"])
        except (OSError, ValueError) as e:
            print(f"cannot read the config: {e}", file=sys.stderr)
            return 2
    if a.fake:
        # a fake run never writes where the real one keeps its work: everything under fake_root
        root = c.get("fake_root") or FAKE_ROOT
        c.update(work_root=f"{root}/work", out_dir=f"{root}/mp4", tmp_dir=f"{root}/tmp", status_dir=None, copy_outputs={},
                 export_scratch=f"{root}/scratch" if c.get("export_scratch") else None)
    for k, v in (("cli", a.cli), ("cli_repo", a.cli_repo), ("tts_script", a.tts_script), ("work_root", a.work_root), ("out_dir", a.out_dir),
                 ("status_dir", a.status_dir), ("tmp_dir", a.tmp_dir), ("input_dir", a.input_dir), ("export_scratch", a.export_scratch)):
        if v:
            c[k] = v
    if a.no_burn:
        c["burn_captions"] = False
    if a.batch is not None:
        c["batch"] = max(1, min(64, a.batch))
    if a.cpu_lanes:
        c["lanes"]["cpu"] = max(1, min(8, a.cpu_lanes))
    if a.prep_jobs:
        c["lanes"]["prep"] = max(1, min(16, a.prep_jobs))
    try:
        n = int(c.get("episodes", 34))
        if not 1 <= n <= MAX_EPISODES:
            raise ValueError("episodes must be 1..99")
        only = parse_only(a.only, n)
    except (ValueError, TypeError) as e:
        print(str(e), file=sys.stderr)
        return 2
    if not only:
        print("no episode selected", file=sys.stderr)
        return 2
    lanes = [x.strip() for x in a.lanes.split(",") if x.strip()]
    if any(x not in LANES for x in lanes) or not lanes:
        print(f"--lanes: one or more of {', '.join(LANES)}", file=sys.stderr)
        return 2
    lanes = [x for x in LANES if x in lanes]
    force = set()
    for f in a.force:
        for x in f.split(","):
            x = x.strip()
            if x == "all":
                force |= set(STAGES)
            elif x in STAGES:
                force.add(x)
            elif x:
                print(f"--force: no stage {x!r} ({', '.join(STAGES)})", file=sys.stderr)
                return 2
    if a.estimate:
        synth = []
        for e in only:
            p = os.path.join(c["input_dir"], c["input_pattern"].format(ep=e))
            try:
                synth.append(len(synth_lines(read_json(p))))
            except (OSError, ValueError):
                synth.append(217)
        print(f"{len(synth)} episodes, {sum(synth)} lines to synthesize")
        for r in estimate_table(c, synth):
            print(json.dumps(r, ensure_ascii=False))
        print("ways of running the checks (batch 8, 3 CPU lanes):")
        for r in option_table(c, synth):
            print(json.dumps(r, ensure_ascii=False))
        return 0
    s = Series(c, fake=a.fake, dry=a.dry_run, only=only, lanes=lanes, force=force, from_stage=a.from_stage,
               allow_stale_cli=a.allow_stale_cli, ignore_gpu=a.ignore_gpu)
    if a.dry_run:
        return dry_run(s)
    return s.run()


if __name__ == "__main__":
    sys.exit(main())
