#!/usr/bin/env python3
"""Put one episode of the second EVE series together: script -> voices -> pictures -> mp4
(personal study; docs/knowhow/eve-burst-v2.md, docs/knowhow/eve-burst-episode-run.md).

    python v2_episode.py --episode 1                 # E:/filmcraft_JPN/eve_out_v2/ep01/ep01.mp4
    python v2_episode.py --episode 3 --dry-run       # what would run, nothing done
    python v2_episode.py --episode 3 --no-export     # everything but the encode (build and check only)

The first series spoke its lines with FilmCraft's `script.synthesize`. Here the lines are already spoken
(v2_synth.py: `<tts>/eve2.epNN/<line id>.wav`, one file a line, in voices FilmCraft's synthesizer does not
know: fine-tuned checkpoints), so the `voices` stage writes each of those files into the script as the
line's `voiceFile` ("an existing recording of the line", docs/script.md) and nothing is synthesized at the
build. The other way, a `manifest.json` beside the files as `script.synthesize` would have left it, means
forging the hashes of a private cache format and writing into tts/; a `voiceFile` is the documented field.

Stages (each leaves `epNN.<n>-<stage>.fcscript.json` in the work folder; a stage whose file is newer than
its inputs is skipped, so the same command run again goes on where the last run stopped):

    fetch      <read>/eve2.epNN.fcscript.json copied, its relative paths rebased to the work folder
    sprites    protagonist_sprites.py --fill-default (a protagonist without pictures gets the game's)
    sounds     onomatopoeia.py (sound words: `spoken: false`, subtitled, their sound on the effects track)
    variants   sprite_variants.py with the cut-out set (mouths and blinks that exist; the rest stay still);
               with --extra-variants, a second folder fills what the cut-out set lacks (never replaces it): only
               pictures its paste_report.json marks `ok`, of the size of the sprite they go over
    voices     the synthesized WAVs bound as `voiceFile`; every file is opened and measured first
    screen     screen_fields.py: movies, insets, sides of a two-shot, fades, scenes without sprites, by id
               from the first series' conversions made with --screen (eve_out/routes_screen/, read only)
    validate   script.validate (stops on an error)
    build      anime.run without synthesis: build, check, export (1080p, 24 fps, 4:3 pictures fitted with
               bars, lines 0.2 s apart), the project saved as epNN.fcproj
    result     epNN.result.json: validation and check counts, warnings by kind, the mp4's length and
               loudness, the voices bound, how often each screen feature is used and which are never used,
               sprites without mouth or blink pictures

Nothing is written outside the work folder; `read/`, `tts/`, `adapted/`, the first series' `eve_out/` and
the dump are only read (a work folder inside one of them is refused). One build at a time: a lock file in
`<out>` makes a second run wait. Standard library only (ffmpeg, when found, only measures the finished mp4).
Everything read (scripts, reports, WAV headers, the mp4) is treated as hostile: sizes and counts are capped
and a bad value is an error message, not a traceback.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
EVE = "E:/filmcraft_JPN"
sys.path.insert(0, HERE)

from episode_run import duplicate_ids, fresh, line_ids, missing_variants, rebase, sha256_of, stale_cli  # noqa: E402
from screen_fields import parse_donor  # noqa: E402

STAGES = ("fetch", "sprites", "sounds", "variants", "voices", "screen", "validate", "build", "result")
# 241 %: the game's 448 lines on 1080 (pictures stay 4:3, bars at the sides). Recordings carry about
# 0.28 s of silence of their own, so lines are 0.2 s apart (docs/knowhow/text-to-video.md chapter 10).
BUILD = {"width": 1920, "height": 1080, "fps": 24, "backgroundFit": "fit", "spriteAlign": "bottom", "spriteScale": 241,
         "subCgScale": 241, "pause": 0.2, "check": True, "synthesize": False}
MAX_JSON_BYTES = 64 * 1024 * 1024
MAX_LINES = 200_000
MAX_WAV_SECONDS = 3600.0
MAX_BOXES = 10_000
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}$")
LOCK_STALE_SECONDS = 300
FEATURES = ("videos", "fades", "hidden", "insets", "slots")
KINDS = ("open", "a", "i", "u", "e", "o", "blink")
SAFE_BASE = re.compile(r"^[A-Za-z0-9]{1,40}$")
MAX_EXTRAS = 5000


def default_cli(repo: str = REPO) -> str:
    """filmcraft-cli: the release build of target/agent-main, else its debug build, else target/debug."""
    for rel in ("target/agent-main/release", "target/agent-main/debug", "target/debug"):
        p = f"{repo}/{rel}/filmcraft-cli.exe"
        if os.path.isfile(p):
            return p
    return f"{repo}/target/agent-main/release/filmcraft-cli.exe"


# ---------------------------------------------------------------- pure helpers (tested)

def load_json(path: str):
    """A JSON file, or a ValueError that says why not (too big, unreadable, not JSON)."""
    try:
        if os.path.getsize(path) > MAX_JSON_BYTES:
            raise ValueError(f"{path} is larger than {MAX_JSON_BYTES} bytes")
        with io.open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, RecursionError) as e:
        raise ValueError(f"cannot read {path}: {e}") from e


def lines_of(script) -> list[dict]:
    """Every line of a script in file order (nothing for anything that is not a script), capped."""
    scenes = script.get("scenes") if isinstance(script, dict) else None
    out: list[dict] = []
    for sc in scenes if isinstance(scenes, list) else []:
        for ln in (sc.get("lines") if isinstance(sc, dict) and isinstance(sc.get("lines"), list) else []):
            if isinstance(ln, dict):
                out.append(ln)
                if len(out) >= MAX_LINES:
                    return out
    return out


def needs_voice(line: dict) -> bool:
    """A line FilmCraft would synthesize: spoken, no recording, something to say (docs/script.md)."""
    if not isinstance(line, dict) or line.get("kind") == "direction" or line.get("voiceFile") or line.get("spoken") is False:
        return False
    said = line.get("reading") if isinstance(line.get("reading"), str) and line.get("reading") else line.get("text")
    return isinstance(said, str) and any(c.isalnum() for c in said)


def wav_seconds(path: str) -> float | None:
    """The length of a PCM WAV file, or None when it cannot be used (unreadable, empty, over an hour)."""
    try:
        with wave.open(path, "rb") as w:
            rate, frames = w.getframerate(), w.getnframes()
    except (OSError, wave.Error, EOFError, struct.error, ValueError):
        return None
    if rate <= 0 or frames <= 0:
        return None
    s = frames / rate
    return s if s <= MAX_WAV_SECONDS else None


def relative_to(path: str, folder: str) -> str:
    """`path` as a script in `folder` writes it: relative, with /, or absolute on another drive."""
    try:
        return os.path.relpath(path, folder).replace("\\", "/")
    except ValueError:
        return os.path.abspath(path).replace("\\", "/")


def bind_voices(script: dict, wav_dir: str, script_dir: str, synth=None, measure=wav_seconds) -> dict:
    """Write `<wav_dir>/<id>.wav` into every line of `script` that needs a voice, as its `voiceFile`
    (relative to `script_dir`). The script is changed in place. Returns the report:

    bound (count), seconds (their total), missing (ids that need a voice and have no file), bad (ids whose
    file cannot be used), unsafe (ids that cannot name a file), recorded, silent (lines not spoken),
    failed / capped (ids the synthesis marked so in `synth`, its .synth.json), byVoice (lines per voice)."""
    rep = {"bound": 0, "seconds": 0.0, "missing": [], "bad": [], "unsafe": [], "recorded": 0, "silent": 0,
           "failed": [], "capped": [], "byVoice": {}}
    made = {}
    for e in (synth.get("lines") if isinstance(synth, dict) and isinstance(synth.get("lines"), list) else [])[:MAX_LINES]:
        if isinstance(e, dict) and isinstance(e.get("id"), str):
            made[e["id"]] = e
    for ln in lines_of(script):
        lid = ln.get("id")
        if ln.get("voiceFile"):
            rep["recorded"] += 1
            continue
        if not needs_voice(ln):
            rep["silent"] += 1
            continue
        if not isinstance(lid, str) or not SAFE_ID.match(lid):
            rep["unsafe"].append(str(lid)[:100])
            continue
        e = made.get(lid, {})
        if e.get("error") or e.get("failed"):
            rep["failed"].append(lid)
        if e.get("capped"):
            rep["capped"].append(lid)
        wav = os.path.join(wav_dir, lid + ".wav")
        if not os.path.isfile(wav):
            rep["missing"].append(lid)
            continue
        secs = measure(wav)
        if secs is None:
            rep["bad"].append(lid)
            continue
        ln["voiceFile"] = relative_to(wav, script_dir)
        rep["bound"] += 1
        rep["seconds"] += secs
        v = e.get("voice") if isinstance(e.get("voice"), dict) else {}
        name = str(v.get("speaker") or v.get("method") or "unknown")[:60]
        rep["byVoice"][name] = rep["byVoice"].get(name, 0) + 1
    rep["seconds"] = round(rep["seconds"], 2)
    return rep


def screen_usage(script) -> dict:
    """How often a script uses what the game puts on screen: movies, fades, scenes without sprites,
    insets and sides of a two-shot. A feature that stays 0 in every episode was never written."""
    use = dict.fromkeys(FEATURES, 0)
    scenes = script.get("scenes") if isinstance(script, dict) else None
    for sc in scenes if isinstance(scenes, list) else []:
        if not isinstance(sc, dict):
            continue
        use["fades"] += sc.get("transition") == "fade"
        use["hidden"] += sc.get("hideCharacters") is True
    for ln in lines_of(script):
        use["videos"] += bool(isinstance(ln.get("video"), str) and ln["video"])
        use["insets"] += bool(isinstance(ln.get("subCg"), str) and ln["subCg"])
        use["slots"] += ln.get("slot") in (1, 2, 3)
    return {k: int(v) for k, v in use.items()}


def unused_features(use: dict) -> list[str]:
    return [k for k in FEATURES if not use.get(k)]


def title_episode(script) -> int | None:
    """The episode number a script's title names (第 3 話), or None."""
    m = re.search(r"第\s*(\d{1,4})\s*話", str(script.get("title", ""))[:200] if isinstance(script, dict) else "")
    return int(m.group(1)) if m else None


def mp4_seconds(path: str) -> float | None:
    """The length an mp4 says it has (moov/mvhd), or None. Reads box headers only."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            pos, end = 0, size
            for want in (b"moov", b"mvhd"):
                found = None
                for _ in range(MAX_BOXES):
                    if pos + 8 > end:
                        break
                    f.seek(pos)
                    head = f.read(8)
                    if len(head) < 8:
                        break
                    n, kind = struct.unpack(">I4s", head)
                    hdr = 8
                    if n == 1:
                        big = f.read(8)
                        if len(big) < 8:
                            break
                        n, hdr = struct.unpack(">Q", big)[0], 16
                    elif n == 0:
                        n = end - pos
                    if n < hdr or pos + n > end:
                        break
                    if kind == want:
                        found = (pos + hdr, pos + n)
                        break
                    pos += n
                if not found:
                    return None
                pos, end = found
            f.seek(pos)
            body = f.read(32)
        if len(body) < 20:
            return None
        if body[0] == 1:
            if len(body) < 32:
                return None
            scale, dur = struct.unpack(">IQ", body[20:32])
        else:
            scale, dur = struct.unpack(">II", body[12:20])
        if scale <= 0 or dur in (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
            return None
        return dur / scale
    except (OSError, struct.error, ValueError):
        return None


def integrated_lufs(text: str) -> float | None:
    """The integrated loudness in ffmpeg's ebur128 summary (the last `I: -14.2 LUFS`), or None."""
    found = re.findall(r"\bI:\s*(-?\d{1,3}(?:\.\d+)?)\s*LUFS", (text or "")[-20_000:])
    try:
        return float(found[-1]) if found else None
    except ValueError:
        return None


def warnings_by_kind(problems) -> dict:
    out: dict[str, int] = {}
    for p in (problems if isinstance(problems, list) else [])[:100_000]:
        if isinstance(p, dict) and p.get("severity") != "error":
            k = str(p.get("kind", "?"))[:40]
            out[k] = out.get(k, 0) + 1
    return out


def png_size(path: str) -> tuple[int, int] | None:
    """Width and height of a PNG file from its header, or None for anything else."""
    try:
        with open(path, "rb") as f:
            head = f.read(24)
    except OSError:
        return None
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        return None
    w, h = struct.unpack(">II", head[16:24])
    return (w, h) if 0 < w <= 20_000 and 0 < h <= 20_000 else None


def ok_extras(report) -> tuple[set, dict]:
    """(base, kind) pairs a paste_report.json marks `ok`, and the others with their status."""
    ok, other = set(), {}
    pics = report.get("pictures") if isinstance(report, dict) else None
    for base, pic in list(pics.items())[:MAX_EXTRAS] if isinstance(pics, dict) else []:
        kinds = pic.get("kinds") if isinstance(pic, dict) else None
        if not (isinstance(base, str) and SAFE_BASE.match(base) and isinstance(kinds, dict)):
            continue
        for kind, row in list(kinds.items())[:20]:
            if kind not in KINDS:
                continue
            status = row.get("status") if isinstance(row, dict) else None
            if status == "ok":
                ok.add((base.lower(), kind))
            else:
                other[f"{base}_{kind}"] = f"status {str(status)[:60]}"
    return ok, other


def sprites_of(script) -> dict:
    """{(character, expression): sprite dict} of a script, anything odd left out."""
    out = {}
    chars = script.get("characters") if isinstance(script, dict) else None
    for cid, c in list(chars.items())[:1000] if isinstance(chars, dict) else []:
        exps = c.get("expressions") if isinstance(c, dict) else None
        for name, sp in list(exps.items())[:1000] if isinstance(exps, dict) else []:
            if isinstance(sp, dict):
                out[(cid, name)] = sp
    return out


def sprite_base(image) -> str | None:
    """`koj00ad` of `.../koj00ad.png` or `.../koj00ad_closed.png` (the name the variants are filed under)."""
    if not isinstance(image, str) or not image:
        return None
    name = os.path.splitext(os.path.basename(image.replace("\\", "/")))[0]
    if name.lower().endswith("_closed"):
        name = name[:-7]
    return name.lower() if SAFE_BASE.match(name) else None


def stage_extras(script, script_dir: str, extra_dir: str, report, dest: str, size=png_size, copy=shutil.copyfile) -> dict:
    """Copy into `dest` the pictures of `extra_dir` that the script's sprites can use: marked ok in `report`
    (its paste_report.json), a PNG, and as large as the sprite they go over. Returns what was staged and what
    was left out and why. Nothing else of `extra_dir` is read."""
    ok, left = ok_extras(report)
    rep = {"staged": [], "leftOut": left, "overClosed": []}
    try:        # the copies of an earlier run go first: a picture that is no longer ok must not stay
        for name in os.listdir(dest)[:MAX_EXTRAS]:
            if name.lower().endswith(".png"):
                os.remove(os.path.join(dest, name))
    except OSError:
        pass
    seen = set()
    for (_cid, _name), sp in sprites_of(script).items():
        base = sprite_base(sp.get("image"))
        if not base or base in seen:
            continue
        seen.add(base)
        want = size(os.path.normpath(os.path.join(script_dir, sp["image"])))
        for kind in KINDS:
            if (base, kind) not in ok:
                continue
            name = f"{base}_{kind}.png"
            src = os.path.join(extra_dir, name)
            got = size(src)
            if got is None:
                left[name[:-4]] = "no such PNG file"
            elif want is None or got != want:
                left[name[:-4]] = f"{got[0]}x{got[1]}, the sprite is {'unreadable' if want is None else f'{want[0]}x{want[1]}'}"
            else:
                try:
                    os.makedirs(dest, exist_ok=True)
                    copy(src, os.path.join(dest, name))
                except OSError as e:
                    left[name[:-4]] = f"cannot copy: {e}"
                    continue
                rep["staged"].append(name[:-4])
                # a blink drawn from the game's picture over a sprite whose closed mouth is a made one
                if kind == "blink" and str(sp.get("image", "")).lower().endswith("_closed.png"):
                    rep["overClosed"].append(name[:-4])
    for base, kind in sorted(ok):
        if base not in seen:
            left.setdefault(f"{base}_{kind}", "not a sprite of this episode")
    return rep


def variant_files(script) -> set:
    """The mouth and blink picture files a script names (by file name, lower case)."""
    out = set()
    for sp in sprites_of(script).values():
        vals = [sp.get("openImage"), sp.get("blink")] + (list(sp["vowelImages"].values())[:10] if isinstance(sp.get("vowelImages"), dict) else [])
        out.update(os.path.basename(v.replace("\\", "/")).lower() for v in vals if isinstance(v, str) and v)
    return out


def moving(script) -> set:
    """(character, expression) whose mouth can move: an open-mouth picture or vowel pictures."""
    return {k for k, sp in sprites_of(script).items() if sp.get("openImage") or (isinstance(sp.get("vowelImages"), dict) and sp["vowelImages"])}


def shown_expression(char, line: dict) -> str | None:
    """The expression FilmCraft shows for a line: its own, the default, `normal`, the first by name."""
    exps = char.get("expressions") if isinstance(char, dict) else None
    if not isinstance(exps, dict) or not exps:
        return None
    for want in (line.get("expression"), char.get("defaultExpression"), "normal"):
        if isinstance(want, str) and want in exps:
            return want
    return sorted(k for k in exps if isinstance(k, str))[0] if any(isinstance(k, str) for k in exps) else None


def blinking(script) -> set:
    """(character, expression) with a blink picture (its own, or the older `<name>_blink` expression)."""
    sprites = sprites_of(script)
    return {(c, n) for (c, n), sp in sprites.items() if sp.get("blink") or (isinstance(n, str) and (c, n + "_blink") in sprites)}


def mouth_stats(script, can_move: set) -> dict:
    """Of the voiced lines whose speaker is on screen (a picture, not a scene without sprites), how many are
    in a picture whose mouth can move; and the pictures that cannot, with their lines."""
    chars = script.get("characters") if isinstance(script, dict) and isinstance(script.get("characters"), dict) else {}
    scenes = script.get("scenes") if isinstance(script, dict) and isinstance(script.get("scenes"), list) else []
    shown = moves = 0
    still: dict[str, int] = {}
    for sc in scenes:
        if not isinstance(sc, dict) or sc.get("hideCharacters") is True:
            continue
        for ln in (sc.get("lines") if isinstance(sc.get("lines"), list) else [])[:MAX_LINES]:
            if not isinstance(ln, dict) or not ln.get("voiceFile") or ln.get("spoken") is False or ln.get("kind") == "direction":
                continue
            cid = ln.get("speaker")
            if not isinstance(cid, str):
                continue
            exp = shown_expression(chars.get(cid), ln)
            if exp is None:
                continue
            shown += 1
            if (cid, exp) in can_move:
                moves += 1
            else:
                sp = chars[cid]["expressions"].get(exp)
                name = sprite_base(sp.get("image") if isinstance(sp, dict) else None) or f"{cid}/{exp}"
                still[name] = still.get(name, 0) + 1
    return {"voicedLinesOnScreen": shown, "mouthMoves": moves, "percent": round(100.0 * moves / shown, 1) if shown else None,
            "stillSprites": dict(sorted(still.items(), key=lambda kv: -kv[1]))}


def same_path(a, b) -> bool:
    return isinstance(a, str) and isinstance(b, str) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def inside(path: str, folder: str) -> bool:
    try:
        a, b = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(folder))
        return os.path.commonpath([a, b]) == b
    except ValueError:
        return False


def summarize(build: dict, validate: dict, voices: dict, use: dict, missing: dict, mp4: str, exported: bool) -> dict:
    steps = {s.get("step"): s for s in build.get("steps", []) if isinstance(s, dict)} if isinstance(build.get("steps"), list) else {}
    bld, chk, exp = steps.get("build", {}), steps.get("check", {}), steps.get("export", {})
    stats = chk.get("stats") if isinstance(chk.get("stats"), dict) else {}
    kinds = warnings_by_kind(chk.get("problems"))
    have = os.path.isfile(mp4)
    return {
        "ok": bool(build.get("ok")) and validate.get("errors") == 0 and chk.get("errors") == 0 and (bool(exp.get("ok")) and have or not exported),
        "failedStep": build.get("failedStep"),
        "mp4": mp4.replace("\\", "/") if have and exported else None,
        "seconds": bld.get("seconds"),
        "mp4Seconds": mp4_seconds(mp4) if have and exported else None,
        "validateErrors": validate.get("errors"), "validateWarnings": validate.get("warnings"), "validateStats": validate.get("stats"),
        "checkErrors": chk.get("errors"), "checkWarnings": chk.get("warnings"), "warningsByKind": kinds,
        "problems": chk.get("problems"),
        "loudness": {"medianVoiceLufs": stats.get("medianVoiceLufs"), "medianEffectLufs": stats.get("medianEffectLufs"),
                     "leveledVoices": bld.get("leveledVoices"), "voicesOffMedian": kinds.get("loudness", 0)},
        "clips": bld.get("clips"), "withoutAudio": bld.get("withoutAudio"), "buildWarnings": bld.get("warnings"),
        "voices": {k: (len(v) if k in ("missing", "bad", "unsafe") and len(v) > 50 else v) for k, v in voices.items()} if voices else None,
        "screen": use, "unusedFeatures": unused_features(use),
        "spritesWithoutMouth": missing.get("noMouth", []), "spritesWithoutBlink": missing.get("noBlink", []),
    }


# ---------------------------------------------------------------- one build at a time

class BuildLock:
    """A lock file that a second run waits for. The holder touches it twice a minute; one that has not been
    touched for LOCK_STALE_SECONDS belonged to a run that died and is taken over."""

    def __init__(self, path: str, log, poll: float = 20.0):
        self.path, self.log, self.poll = path, log, poll
        self._stop = threading.Event()
        self._thread = None

    def __enter__(self):
        told = False
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()} {time.strftime('%Y-%m-%d %H:%M:%S')}\n".encode())
                os.close(fd)
                break
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.path) > LOCK_STALE_SECONDS:
                        os.remove(self.path)
                        continue
                except OSError:
                    continue
                if not told:
                    self.log(f"build: another build holds {self.path}, waiting")
                    told = True
                time.sleep(self.poll)
        self._thread = threading.Thread(target=self._beat, daemon=True)
        self._thread.start()
        return self

    def _beat(self):
        while not self._stop.wait(30):
            try:
                os.utime(self.path, None)
            except OSError:
                pass

    def __exit__(self, *exc):
        self._stop.set()
        try:
            os.remove(self.path)
        except OSError:
            pass
        return False


# ---------------------------------------------------------------- the run

class Run:
    def __init__(self, a):
        self.a = a
        self.ep = a.episode
        self.tag = f"ep{self.ep:02d}"
        self.stem = f"eve2.{self.tag}"
        self.work = a.work_dir or os.path.join(a.out, self.tag)
        self.done: list[str] = []
        self.took: dict[str, float] = {}

    def f(self, stage: str, ext: str = "fcscript.json") -> str:
        return os.path.join(self.work, f"{self.tag}.{stage}.{ext}")

    def log(self, msg: str):
        line = f"{time.strftime('%H:%M:%S')} {self.tag} {msg}"
        try:
            print(line, flush=True)
        except (OSError, ValueError):     # the one who started this run is gone: the log file is still written
            pass
        if not self.a.dry_run:
            try:
                os.makedirs(self.work, exist_ok=True)
                with io.open(os.path.join(self.work, f"{self.tag}.log"), "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass

    def call(self, args: list[str], out: str | None = None, ok_codes=(0,)) -> tuple[int, str]:
        try:
            r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
        except (OSError, subprocess.SubprocessError) as e:
            raise RuntimeError(f"cannot run {os.path.basename(args[0])}: {e}") from e
        if out:
            with io.open(out, "w", encoding="utf-8") as f:
                f.write(r.stdout)
            with io.open(out + ".err", "w", encoding="utf-8") as f:
                f.write(r.stderr[-50_000:])
        if r.returncode not in ok_codes:
            name = os.path.basename(args[3]) if len(args) > 3 and args[1] == "-X" else os.path.basename(args[0])
            raise RuntimeError(f"{name}: exit {r.returncode}: {r.stderr[-600:]}")
        return r.returncode, r.stdout

    def py(self, tool: str, *args: str, out: str | None = None, ok_codes=(0,)) -> tuple[int, str]:
        return self.call([self.a.python, "-X", "utf8", os.path.join(HERE, tool), *args], out, ok_codes)

    def cli(self, cmd: str, params: dict, out: str | None = None, extra: list[str] | None = None) -> dict:
        _, o = self.call([self.a.cli, *(extra or []), "exec", cmd, json.dumps(params, ensure_ascii=False)], out)
        try:
            r = json.loads(o)
        except ValueError:
            return {}
        r = r.get("result", r) if isinstance(r, dict) else {}
        return r if isinstance(r, dict) else {}

    def read(self, p: str) -> dict:
        try:
            v = load_json(p)
        except ValueError:
            return {}
        v = v.get("result", v) if isinstance(v, dict) else {}
        return v if isinstance(v, dict) else {}

    def write(self, p: str, v):
        tmp = p + ".tmp"
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(v, ensure_ascii=False, indent=1))
        os.replace(tmp, p)

    def stage(self, name: str, out: str, inputs: list[str], fn) -> str:
        forced = bool(self.a.force) and name in self.a.force
        if not forced and fresh(out, inputs):
            self.log(f"{name}: up to date, skipped")
            return out
        if self.a.dry_run:
            self.log(f"{name}: would run")
            return out
        self.log(f"{name}: running")
        t = time.time()
        fn(out)
        if not os.path.isfile(out):
            raise RuntimeError(f"{name}: produced no {out}")
        self.took[name] = round(time.time() - t, 1)
        self.done.append(name)
        return out

    def run(self) -> dict:
        a = self.a
        src = a.script or os.path.join(a.read, f"{self.stem}.fcscript.json")
        wav_dir = a.wav_dir or os.path.join(a.tts, self.stem)
        synth_json = a.synth or os.path.join(a.tts, f"{self.stem}.synth.json")
        for keep in (a.read, a.tts, os.path.join(a.out, "adapted"), a.first, a.root, a.sprites, a.extra_variants):
            if keep and inside(self.work, keep):
                raise ValueError(f"the work folder {self.work} is inside {keep}, which is only read")
            if keep and a.mp4 and inside(a.mp4, keep):
                raise ValueError(f"the mp4 {a.mp4} would be inside {keep}, which is only read")
        if a.mp4 and not a.mp4.lower().endswith(".mp4"):
            raise ValueError(f"--mp4 must name an .mp4 file, not {a.mp4}")
        if a.extra_variants and not os.path.isdir(a.extra_variants):
            raise FileNotFoundError(f"no folder {a.extra_variants}")
        if not os.path.isfile(src):
            raise FileNotFoundError(f"no script {src}")
        s = load_json(src)
        if not isinstance(s, dict):
            raise ValueError(f"{src} is not a script")
        named = title_episode(s)
        if named is not None and named != self.ep and not a.script:
            raise ValueError(f"{src} is titled episode {named}, not {self.ep}")
        ids = line_ids(s)
        if not ids:
            raise ValueError(f"{src} has no lines")
        twice = duplicate_ids(ids)
        if twice:
            raise ValueError(f"{src}: {len(twice)} line ids come more than once ({', '.join(twice[:5])}): two lines would share one audio file")
        old = "" if (a.allow_stale_cli or a.dry_run) else stale_cli(a.cli)
        if old:
            raise RuntimeError(f"{old}: it would read the script by the old rules. Build it again or pass --allow-stale-cli")
        if not a.dry_run and not os.path.isfile(a.cli):
            raise FileNotFoundError(f"no filmcraft-cli at {a.cli}")
        src_sha = sha256_of(src)
        self.log(f"source {src} ({len(ids)} lines); voices {wav_dir}; cli {a.cli}")

        # a work folder made from another script (the first pass, then the listened-back copy) starts again:
        # the files of the stages are compared by time only, and the other script may be the older one
        state_path, state = self.f("source", "json"), {"source": os.path.abspath(src).replace("\\", "/"), "sha256": src_sha, "wavDir": os.path.abspath(wav_dir).replace("\\", "/")}
        if os.path.isfile(self.f("1-fetch")) and self.read(state_path) != state:
            self.log("fetch: the work folder was made from another script or other voices, starting again from the first stage")
            a.force = list(a.force or []) + ["fetch", "voices"]

        def fetch(out):
            self.write(out, rebase(s, os.path.dirname(os.path.abspath(src)), os.path.abspath(self.work)))
            self.write(state_path, state)
        s1 = self.stage("fetch", self.f("1-fetch"), [src], fetch)
        s2 = self.stage("sprites", self.f("2-sprites"), [s1], lambda out: self.py(
            "protagonist_sprites.py", "--scripts", s1, "--root", a.root, "--fill-default", "--out", out, out=self.f("sprites", "report.txt")))
        marks = (["--mark", *a.sound_mark] if a.sound_mark else []) + (["--keep", *a.sound_keep] if a.sound_keep else [])
        s3 = self.stage("sounds", self.f("3-sounds"), [s2], lambda out: self.py("onomatopoeia.py", s2, out, "--json", *marks, out=self.f("sounds", "report.json")))
        extra_report = (a.extra_report or os.path.join(a.extra_variants, "paste_report.json")) if a.extra_variants else None
        cut_script = self.f("4a-variants-cut")

        def variants(out):
            if not a.extra_variants:
                self.py("sprite_variants.py", "--script", s3, "--root", a.root, "--variants", a.sprites, "--out", out,
                        "--report", self.f("variants", "report.json"), out=self.f("variants", "report.txt"))
                return
            # the cut-out set first; the second folder only fills what is still empty (sprite_variants keeps set fields)
            self.py("sprite_variants.py", "--script", s3, "--root", a.root, "--variants", a.sprites, "--out", cut_script,
                    "--report", self.f("variants-cut", "report.json"), out=self.f("variants-cut", "report.txt"))
            staged_dir = os.path.join(self.work, "variants_extra")
            rep = stage_extras(load_json(cut_script), os.path.abspath(self.work), a.extra_variants, self.read(extra_report), staged_dir)
            rep["folder"], rep["report"] = a.extra_variants.replace("\\", "/"), extra_report.replace("\\", "/")
            self.write(self.f("variants-extra", "report.json"), rep)
            self.log(f"variants: {len(rep['staged'])} pictures of {a.extra_variants} can be used, {len(rep['leftOut'])} left out")
            os.makedirs(staged_dir, exist_ok=True)
            self.py("sprite_variants.py", "--script", cut_script, "--variants", staged_dir, "--out", out,
                    "--report", self.f("variants", "report.json"), out=self.f("variants", "report.txt"))
        s4 = self.stage("variants", self.f("4-variants"), [s3] + ([extra_report] if extra_report else []), variants)

        voices_report = self.f("voices", "report.json")

        def voices(out):
            script = load_json(s4)
            synth = self.read(synth_json)
            rep = bind_voices(script, wav_dir, os.path.abspath(self.work), synth)
            rep["wavDir"], rep["synth"] = wav_dir.replace("\\", "/"), synth_json.replace("\\", "/")
            # the synthesis names the script it spoke: another one means lines spoken from other words
            rep["synthMatchesScript"] = (synth.get("scriptSha256") == src_sha) if synth.get("scriptSha256") else None
            self.write(voices_report, rep)
            self.log(f"voices: bound {rep['bound']} ({rep['seconds']} s), recorded {rep['recorded']}, not spoken {rep['silent']}, "
                     f"missing {len(rep['missing'])}, unusable {len(rep['bad']) + len(rep['unsafe'])}")
            if rep["synthMatchesScript"] is False and not a.allow_stale_synth:
                raise RuntimeError(f"{synth_json} was made from another version of the script (its scriptSha256 differs): "
                                   "synthesize again (v2_synth.py) or pass --allow-stale-synth")
            lost = rep["missing"] + rep["bad"] + rep["unsafe"]
            if lost and not a.allow_missing_voices:
                raise RuntimeError(f"{len(lost)} lines have no usable voice file under {wav_dir} ({', '.join(lost[:5])}): "
                                   "finish the synthesis (v2_synth.py) or pass --allow-missing-voices (those lines are built silent)")
            self.write(out, script)
        s5 = self.stage("voices", self.f("5-voices"), [s4, synth_json], voices)

        script = s5
        donors = [d for d in (a.screen_donor or [f"{p}={a.first}/routes_screen/{n}.fcscript.json" for p, n in (("k", "kojirou"), ("m", "marina"))])
                  if os.path.isfile(parse_donor(d)[1])]
        if a.no_screen:
            self.log("screen: --no-screen, skipped")
        elif not donors:
            self.log("screen: no conversion made with --screen, skipped (movies, fades, insets and sides stay unused)")
        else:
            def screen(out):
                args = ["--script", s5]
                for d in donors:
                    args += ["--donor", d]
                args += ["--siblings", a.siblings or os.path.join(a.read, "eve2.ep*.fcscript.json").replace("\\", "/"), "--out", out,
                         "--report", self.f("screen", "report.json")]
                code, _ = self.py("screen_fields.py", *args, out=self.f("screen", "report.txt"), ok_codes=(0, 1))
                if code == 1:
                    self.log("screen: no line of the script is in the conversions (other ids): built without the screen fields")
                    shutil.copyfile(s5, out)
            script = self.stage("screen", self.f("6-screen"), [s5] + [parse_donor(d)[1] for d in donors], screen)

        val_out = self.f("validate", "json")
        self.stage("validate", val_out, [script], lambda out: self.cli("script.validate", {"path": script}, out))
        validate = self.read(val_out)
        if not a.dry_run:
            self.log(f"validate: errors {validate.get('errors')}, warnings {validate.get('warnings')}")
            if validate.get("errors") != 0:
                raise RuntimeError(f"script.validate: {validate.get('errors')} errors in {script} (see {val_out})")

        mp4 = a.mp4 or os.path.join(self.work, f"{self.tag}.mp4")
        if a.mp4 and not a.dry_run:
            # an mp4 outside the work folder is written over only when this work folder made it
            mine = self.f("mp4target", "json")
            if os.path.exists(mp4) and not same_path(self.read(mine).get("mp4"), mp4):
                raise ValueError(f"{mp4} is there and was not made from {self.work}: it is not written over (give another --mp4)")
            self.write(mine, {"mp4": os.path.abspath(mp4).replace("\\", "/")})
        build_out = self.f("build", "json")
        export = not a.no_export
        built = self.read(build_out)
        exported_before = any(isinstance(x, dict) and x.get("step") == "export" and x.get("ok") for x in built.get("steps") or []) and os.path.isfile(mp4)
        if fresh(build_out, [script]) and built.get("ok") and (exported_before or not export) and not (a.force and "build" in a.force):
            self.log("build: up to date, skipped")
            export = exported_before
        elif a.dry_run:
            self.log(f"build: would run anime.run {json.dumps(BUILD)}{' and export ' + mp4 if export else ''}")
        else:
            params = dict(BUILD, path=script, out=os.path.join(self.work, "tts"), name=f"EVE2 {self.tag}", pause=a.pause)
            if export:
                params["export"] = mp4
            t = time.time()
            with BuildLock(os.path.join(a.out, "v2_episode.lock"), self.log):
                self.log(f"build: running ({'build, check, export' if export else 'build, check'})")
                self.cli("anime.run", params, build_out, ["--save-as", os.path.join(self.work, f"{self.tag}.fcproj")])
            self.took["build"] = round(time.time() - t, 1)
            self.done.append("build")
        if a.dry_run:
            return {"ok": True, "dryRun": True}

        final = self.read(script)
        use = screen_usage(final)
        result = summarize(self.read(build_out), validate, self.read(voices_report), use, missing_variants(self.read(self.f("variants", "report.json"))), mp4, export)
        scr = self.read(self.f("screen", "report.json"))
        sounds = self.read(self.f("sounds", "report.json"))
        after = self.read(s4)
        before = self.read(cut_script) if a.extra_variants and os.path.isfile(cut_script) else after
        ext = self.read(self.f("variants-extra", "report.json")) if a.extra_variants else {}
        added = sorted(variant_files(after) - variant_files(before))
        stats = mouth_stats(final, moving(after))
        result["variants"] = {
            "files": len(variant_files(after)), "fromCutOutSet": len(variant_files(before)), "fromExtra": len(added), "extraFiles": added,
            "extraFolder": ext.get("folder"), "extraLeftOut": ext.get("leftOut"), "blinkOverMadeClosedMouth": ext.get("overClosed"),
            "mouthLinesBefore": {k: v for k, v in mouth_stats(final, moving(before)).items() if k != "stillSprites"},
            "mouthLinesAfter": {k: v for k, v in stats.items() if k != "stillSprites"},
            "stillWithoutMouth": stats["stillSprites"]}
        if a.extra_variants:   # the second sprite_variants report knows the second folder only: say it from the script
            result["spritesWithoutMouth"] = sorted(stats["stillSprites"])
            result["spritesWithoutBlink"] = sorted(mouth_stats(final, blinking(after))["stillSprites"])
        result.update(
            episode=self.ep, sourceKind=a.source_kind, script=script.replace("\\", "/"), source=src.replace("\\", "/"), sourceSha256=src_sha, sourceLines=len(ids), cli=a.cli,
            soundWords=sum(1 for ln in lines_of(final) if ln.get("spoken") is False),
            soundsReport={k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in list(sounds.items())[:40]},
            screenReport={k: scr.get(k) for k in ("matched", "videos", "videosLeftOut", "videosElsewhere", "fades", "hidden", "slots", "freeSide", "insetsOn")} if scr else None,
            stagesRun=self.done, stageSeconds=self.took)
        if result["mp4"] and a.ffmpeg and not a.no_loudness:
            try:
                r = subprocess.run([a.ffmpeg, "-hide_banner", "-nostats", "-i", mp4, "-vn", "-af", "ebur128", "-f", "null", "-"],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
                result["loudness"]["mp4IntegratedLufs"] = integrated_lufs(r.stderr)
            except (OSError, subprocess.SubprocessError):
                result["loudness"]["mp4IntegratedLufs"] = None
        self.write(self.f("result", "json"), result)
        self.log(f"result: ok={result['ok']} seconds={result['seconds']} mp4Seconds={result['mp4Seconds']} checkErrors={result['checkErrors']} "
                 f"checkWarnings={result['checkWarnings']} unused={result['unusedFeatures']} mp4={result['mp4']}")
        return result


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--episode", type=int, required=True, help="episode number (names the work folder and files)")
    ap.add_argument("--out", default=f"{EVE}/eve_out_v2", help="the second series' folder (work folders epNN/ go here)")
    ap.add_argument("--read", help="the scripts with their readings (default <out>/read)")
    ap.add_argument("--tts", help="the synthesized voices (default <out>/tts; read only)")
    ap.add_argument("--script", help="the script to start from instead of <read>/eve2.epNN.fcscript.json")
    ap.add_argument("--wav-dir", help="the folder of <line id>.wav (default <tts>/eve2.epNN)")
    ap.add_argument("--synth", help="v2_synth.py's per-line result (default <tts>/eve2.epNN.synth.json)")
    ap.add_argument("--work-dir")
    ap.add_argument("--source-kind", help="a word for the result's `sourceKind` (v2_run_all.py: fixed / unfixed)")
    ap.add_argument("--first", default=f"{EVE}/eve_out", help="the first series' folder (read only; routes_screen/ is taken from it)")
    ap.add_argument("--root", default=f"{EVE}/PS2_EVE_Bursterror解析データ", help="the dump (read only)")
    ap.add_argument("--sprites", default=f"{EVE}/eve_sprites", help="mouth/blink variants (the cut-out set)")
    ap.add_argument("--extra-variants", help="a second folder of variants (<base>_<kind>.png) that fills what --sprites lacks")
    ap.add_argument("--extra-report", help="its paste_report.json: only pictures marked ok are used (default <extra-variants>/paste_report.json)")
    ap.add_argument("--mp4", help="write the mp4 here instead of <work>/epNN.mp4 (a file made from another work folder is not written over)")
    ap.add_argument("--python", default=sys.executable, help="the python that runs the other tools (standard library only)")
    ap.add_argument("--cli", default=default_cli())
    ap.add_argument("--ffmpeg", default=shutil.which("ffmpeg"), help="measures the loudness of the finished mp4 (not needed)")
    ap.add_argument("--pause", type=float, default=BUILD["pause"], help="seconds between lines (0.2)")
    ap.add_argument("--sound-mark", nargs="*", default=[], help="line ids that are sound words whatever the rules say (subtitled, not voiced; with --force sounds)")
    ap.add_argument("--sound-keep", nargs="*", default=[], help="line ids that are never sound words")
    ap.add_argument("--screen-donor", action="append", help="a conversion made with eve_to_script.py --screen, PREFIX=path")
    ap.add_argument("--siblings", help="the other episodes of the series, a glob (default <read>/eve2.ep*.fcscript.json)")
    ap.add_argument("--no-screen", action="store_true", help="leave the screen stage out")
    ap.add_argument("--no-export", action="store_true", help="build and check, no mp4")
    ap.add_argument("--no-loudness", action="store_true", help="do not measure the mp4 with ffmpeg")
    ap.add_argument("--allow-missing-voices", action="store_true", help="build even when lines have no voice file (they are silent)")
    ap.add_argument("--allow-stale-synth", action="store_true", help="use voices synthesized from another version of the script")
    ap.add_argument("--allow-stale-cli", action="store_true", help="run even when filmcraft-cli is older than the sources that define a script")
    ap.add_argument("--force", action="append", choices=STAGES, help="redo a stage even if its file is up to date")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if not 1 <= a.episode <= 99:
        print("episode must be 1..99", file=sys.stderr)
        return 2
    if not (a.pause == a.pause and 0.0 <= a.pause <= 10.0):
        print("pause must be 0..10 seconds", file=sys.stderr)
        return 2
    a.read = a.read or os.path.join(a.out, "read")
    a.tts = a.tts or os.path.join(a.out, "tts")
    try:
        r = Run(a).run()
    except (OSError, RuntimeError, ValueError) as e:
        print(f"v2_episode: {e}", file=sys.stderr)
        return 1
    print(json.dumps({k: r.get(k) for k in ("ok", "mp4", "seconds", "mp4Seconds", "validateErrors", "checkErrors", "checkWarnings", "warningsByKind",
                                           "screen", "unusedFeatures")}, ensure_ascii=False))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
