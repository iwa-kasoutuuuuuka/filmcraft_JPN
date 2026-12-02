#!/usr/bin/env python3
"""Synthesize the lines of a v2 episode script that have no recording, each in its decided voice
(personal study; docs/knowhow/eve-burst-episode-run.md, docs/knowhow/text-to-video.md chapter 5).

    python v2_synth.py --script E:/filmcraft_JPN/eve_out_v2/read/eve2.ep02.fcscript.json \
        --out E:/filmcraft_JPN/eve_out_v2/tts [--limit 8] [--dry-run]
    python v2_synth.py --script "E:/filmcraft_JPN/eve_out_v2/read/eve2.ep*.fcscript.json" --out ...   # one after the other

Which voice (`--voice-choice`, eve_out_v2/voice_choice.json):

    koj, mar     the fine-tuned checkpoint (a CustomVoice model), the speaker picked by the kind of line:
                 monologue (kind "monologue", or the text opens with （) -> style_by_line.monologue;
                 else short (7 letters or fewer, punctuation not counted) -> style_by_line.short_line;
                 else style_by_line.dialogue
    narrator     koj's checkpoint, `narrator.style` of the file if given, else koj's dialogue style (kind "narration")
    extras       the designed voices of the first series (extras_roles.json + extras/extras_refs.json, handed
                 out by extras_voices.apply_script over a copy of the script), cloned with the Base model
    others       (kat, dep ...: a line or two without a recording) the reference clone of voice_refs.json
    --clone-lines ids   lines of koj / mar / narrator that go to the reference clone instead (the lines that
                 a listener threw out); the reference is `<id>.clone` of the voice file, else voice_refs.json
    --take N     another draw of the same lines (1..99; 0, the default, is the usual one): the take is part of
                 the cache key and the random seed of the generation comes from the key, so a line misread by
                 chance is made again without touching its text (docs/knowhow/tts.md: a new draw fixes most)

Not synthesized: directions, lines with a recording, `spoken: false`, lines with no letter in them
(‥‥。 ！？), sound words (onomatopoeia.classify: ガチャッ。 ピンポーン。).

What the synthesizer is given: the `reading` if there is one, else the text; ruby read out; 〜 as ー;
――, …… dropped at the head and ―― at the end (the subtitle keeps them).

Output under --out:
    cache/<ab>/<sha256>.wav      one file per (text, voice): the same line is never synthesized twice
    <script stem>/<line id>.wav  a copy per line
    <script stem>.synth.json     per line: speaker, kind of line, voice, text given, seconds, cached / error

One GPU job at a time: a lock file keeps two of these apart, and before a model is loaded the GPU is looked
at (nvidia-smi); while something else is working on it or too little memory is free, this waits. The model's
memory is capped (--vram-gb), 8 lines are generated at once (--batch), a batch that runs out of memory is
split, and generation is capped at 3 s + letters / 3 per line (a line that does not end would otherwise run
the whole batch to the model's limit). A line that reaches its cap is made once more alone and marked `capped`.

The tool itself is standard library only; `worker` (run with the Qwen3-TTS venv's python) loads the model.
"""

from __future__ import annotations

import argparse
import copy
import glob
import hashlib
import io
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
EVE = "E:/filmcraft_JPN"
sys.path.insert(0, HERE)

import extras_voices  # noqa: E402
import onomatopoeia  # noqa: E402

BASE_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
DEFAULTS = {
    "voice_choice": f"{EVE}/eve_out_v2/voice_choice.json",
    "refs": os.path.join(HERE, "voice_refs.json"),
    "root": f"{EVE}/PS2_EVE_Bursterror解析データ",
    "voices_dir": f"{EVE}/eve_out/voices",
    "python": f"{REPO}/tools/qwen3-tts/.venv/Scripts/python.exe",
}
MAX_SCRIPT_BYTES = 64 * 1024 * 1024
MAX_LINES = 200_000
MAX_TEXT = 1000          # letters given to the synthesizer in one line
MAX_SCRIPTS = 200
SHORT_LETTERS = 7
TOKENS_PER_SECOND = 12.5  # the 12Hz tokenizer
MAX_TOKENS = 2048
MAX_BATCH = 16
MAX_TAKE = 99
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
RUBY = re.compile(r"｜([^《｜]+)《([^》]+)》|([一-鿿々]+)《([^》]+)》")
HEAD = re.compile(r"^[\s　]*(?:[―—─]+|[…‥]+|[\s　]+)+")
TAIL = re.compile(r"[\s　]*[―—─]+[\s　]*$")
OPEN, CLOSE = "（(", "）)"
NARRATOR = "narrator"
FINETUNED = ("koj", "mar")
SOUND_OPTS = types.SimpleNamespace(mark=set(), keep=set(), max_kana=8, table={})


# ---------------------------------------------------------------- pure helpers (tested)

def speech_text(line: dict) -> str:
    """What the synthesizer is given for a line ("" when there is nothing to say)."""
    rd, text = line.get("reading"), line.get("text")
    raw = rd if isinstance(rd, str) and rd.strip() else text
    if not isinstance(raw, str):
        return ""
    s = RUBY.sub(lambda m: m.group(2) or m.group(4) or "", raw).strip()
    s = s.replace("〜", "ー").replace("～", "ー")
    head, tail = "", ""
    if s[:1] in OPEN and s[-1:] in CLOSE and len(s) >= 2:   # a thought in brackets: the same inside them
        head, tail, s = s[:1], s[-1:], s[1:-1]
    s = TAIL.sub("", HEAD.sub("", s))
    return (head + s + tail).strip() if s else ""


def letters(text: str) -> int:
    """Letters and digits of a text (punctuation, brackets and spaces are not counted)."""
    return sum(1 for c in text if c.isalnum())


def line_type(line: dict, speech: str) -> str:
    """monologue / short_line / dialogue (a monologue is one however short)."""
    text = line.get("text") if isinstance(line.get("text"), str) else ""
    if line.get("kind") == "monologue" or text.strip()[:1] in OPEN or speech[:1] in OPEN:
        return "monologue"
    return "short_line" if letters(speech) <= SHORT_LETTERS else "dialogue"


def skip_reason(line: dict, chars: dict, names: set) -> str:
    """Why a line is not synthesized, or ""."""
    if line.get("kind") == "direction":
        return "direction"
    vf = line.get("voiceFile")
    if isinstance(vf, str) and vf.strip():
        return "recorded"
    if line.get("spoken") is False:
        return "not spoken"
    said = line.get("reading") if isinstance(line.get("reading"), str) and line["reading"].strip() else line.get("text")
    if not isinstance(said, str) or not any(c.isalnum() for c in said):
        return "symbols only"
    try:
        c = onomatopoeia.classify(line, chars, SOUND_OPTS, names)
    except Exception:  # noqa: BLE001  a line the classifier cannot read is spoken
        c = None
    if c and c[0]:
        return f"sound word ({c[0]})"
    return ""


def cap_seconds(speech: str) -> float:
    """The longest a line may be generated: 3 s + letters / 3."""
    return min(3.0 + len(speech) / 3.0, MAX_TOKENS / TOKENS_PER_SECOND)


def cap_tokens(speech: str) -> int:
    return max(50, min(MAX_TOKENS, int(math.ceil(cap_seconds(speech) * TOKENS_PER_SECOND))))


def cache_key(speech: str, voice: dict, language: str, take: int = 0) -> str:
    """SHA-256 of the text and the voice (and the take, when not 0): the name of the line's audio in the cache.
    Take 0 gives the keys made before takes existed."""
    ident = {k: voice.get(k) for k in ("method", "model", "modelSize", "speaker", "refSha256", "refText")}
    obj = {"v": 1, "text": speech, "language": language, "voice": ident}
    if take:
        obj["take"] = int(take)
    blob = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def take_seed(key: str, take: int) -> int | None:
    """The random seed of a take (None for take 0: the generator is left as it is)."""
    if not take:
        return None
    try:
        return int(key[:8], 16)
    except ValueError:
        return int(take)


def cache_path(out: str, key: str) -> str:
    return os.path.join(out, "cache", key[:2], key + ".wav")


def wav_seconds(path: str) -> float:
    """The length of a WAV file, 0.0 when it cannot be read or is empty."""
    try:
        with wave.open(path, "rb") as w:
            rate, n = w.getframerate(), w.getnframes()
        return n / rate if rate > 0 and n > 0 else 0.0
    except (OSError, wave.Error, EOFError, ValueError):
        return 0.0


def plan_batches(costs: list[int], size: int, budget: int) -> list[list[int]]:
    """Indices grouped into batches of lines of similar length: shortest first, at most `size` lines
    and (longest line × lines) within `budget`. Every index comes exactly once."""
    size = max(1, min(int(size), MAX_BATCH))
    out: list[list[int]] = []
    cur: list[int] = []
    for i in sorted(range(len(costs)), key=lambda k: (costs[k], k)):
        if cur and (len(cur) >= size or max(1, costs[i]) * (len(cur) + 1) > budget):
            out.append(cur)
            cur = []
        cur.append(i)
    if cur:
        out.append(cur)
    return out


def gpu_state(text: str) -> tuple[int, int, int] | None:
    """(utilization %, used MiB, total MiB) of the first GPU from `nvidia-smi --query-gpu=utilization.gpu,
    memory.used,memory.total --format=csv,noheader,nounits`, or None."""
    rows = (text or "").strip().splitlines()
    parts = [x.strip() for x in rows[0].split(",")] if rows else []
    try:
        util, used, total = (int(float(parts[i])) for i in range(3))
    except (ValueError, IndexError):
        return None
    return (util, used, total) if util >= 0 and used >= 0 and total > 0 else None


def gpu_wait_reason(states: list, need_mib: int, busy_percent: int) -> str:
    """Why to wait for the GPU ("" = go): something is working on it, or too little memory is free.
    `states` are a few samples; a GPU that cannot be asked is taken as free."""
    ok = [s for s in states if s]
    if not ok:
        return ""
    util = sum(s[0] for s in ok) / len(ok)
    free = min(s[2] - s[1] for s in ok)
    if free < need_mib:
        return f"{free} MiB free, {need_mib} needed"
    if util >= busy_percent:
        return f"in use ({util:.0f} %)"
    return ""


def read_json(path: str, limit: int = MAX_SCRIPT_BYTES):
    if os.path.getsize(path) > limit:
        raise ValueError(f"{path}: larger than {limit} bytes")
    with io.open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


def sha256_of(path: str) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest()
    except OSError:
        return None


def stem_of(path: str) -> str:
    name = os.path.basename(path)
    for suffix in (".fcscript.json", ".json"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:80]
    return name or "script"


# ---------------------------------------------------------------- the voices

class Voices:
    """The decided voices: fine-tuned checkpoints by kind of line, clones for everyone else."""

    def __init__(self, choice, clone_lines=None):
        self.choice = choice if isinstance(choice, dict) else {}
        self.clone_lines = set(clone_lines or [])
        self._ckpt: dict = {}
        self._ref_sha: dict = {}

    def checkpoint(self, cid: str) -> dict:
        """{model, modelSize, speakers} of a character's checkpoint, or {error}."""
        if cid in self._ckpt:
            return self._ckpt[cid]
        c = self.choice.get(cid)
        path = c.get("checkpoint") if isinstance(c, dict) else None
        r: dict
        if not isinstance(c, dict) or c.get("method") != "finetune" or not isinstance(path, str) or not path:
            r = {"error": f"the voice file has no fine-tuned checkpoint for {cid}"}
        else:
            try:
                cfg = read_json(os.path.join(path, "config.json"), 16 * 1024 * 1024)
                size = os.path.getsize(os.path.join(path, "model.safetensors"))
                talker = cfg.get("talker_config") if isinstance(cfg, dict) else None
                spk = talker.get("spk_id") if isinstance(talker, dict) else None
                if not isinstance(cfg, dict) or cfg.get("tts_model_type") != "custom_voice" or not isinstance(spk, dict) or not spk:
                    r = {"error": f"{path} is not a CustomVoice checkpoint with speakers"}
                else:
                    r = {"model": os.path.abspath(path).replace("\\", "/"), "modelSize": size, "speakers": sorted(str(k) for k in spk)}
            except (OSError, ValueError) as e:
                r = {"error": f"cannot read the checkpoint of {cid}: {e}"}
        self._ckpt[cid] = r
        return r

    def finetuned(self, cid: str, kind: str) -> dict:
        """The voice of a fine-tuned character for a kind of line (dialogue / monologue / short_line)."""
        ck = self.checkpoint(cid)
        if "error" in ck:
            return ck
        styles = self.choice[cid].get("style_by_line")
        speaker = styles.get(kind) if isinstance(styles, dict) else None
        if not isinstance(speaker, str) or speaker not in ck["speakers"]:
            return {"error": f"style_by_line.{kind} of {cid} ({speaker!r}) is not a speaker of {ck['model']} ({', '.join(ck['speakers'])})"}
        return {"method": "finetune", "model": ck["model"], "modelSize": ck["modelSize"], "speaker": speaker}

    def narrator(self) -> dict:
        ck = self.checkpoint("koj")
        if "error" in ck:
            return ck
        n = self.choice.get(NARRATOR)
        speaker = n.get("style") if isinstance(n, dict) and isinstance(n.get("style"), str) else None
        if speaker is None:
            styles = self.choice["koj"].get("style_by_line")
            speaker = styles.get("dialogue") if isinstance(styles, dict) else None
        if not isinstance(speaker, str) or speaker not in ck["speakers"]:
            return {"error": f"the narrator's style ({speaker!r}) is not a speaker of {ck['model']}"}
        return {"method": "finetune", "model": ck["model"], "modelSize": ck["modelSize"], "speaker": speaker}

    def clone(self, cid: str, chars: dict, script_dir: str) -> dict:
        """The reference clone of a character: `<cid>.clone` of the voice file, else the voice that
        extras_voices put on the character (voice_refs.json, the narrator's point of view, a designed voice)."""
        own = self.choice.get(cid.split("-")[0] if cid.startswith(NARRATOR) else cid)
        v = own.get("clone") if isinstance(own, dict) and isinstance(own.get("clone"), dict) else None
        if v is None:
            c = chars.get(cid)
            v = c.get("voice") if isinstance(c, dict) and isinstance(c.get("voice"), dict) else None
        ref, text = (v.get("refAudio"), v.get("refText")) if v else (None, None)
        if not isinstance(ref, str) or not ref or not isinstance(text, str) or not text.strip():
            return {"error": f"no voice for {cid}"}
        full = os.path.abspath(ref if os.path.isabs(ref) else os.path.join(script_dir, ref)).replace("\\", "/")
        if full not in self._ref_sha:
            self._ref_sha[full] = sha256_of(full) if os.path.isfile(full) else None
        if not self._ref_sha[full]:
            return {"error": f"the reference of {cid} is not a file: {full}"}
        return {"method": "clone", "model": BASE_MODEL, "refAudio": full, "refText": text[:MAX_TEXT], "refSha256": self._ref_sha[full]}

    def for_line(self, line: dict, kind: str, chars: dict, script_dir: str) -> dict:
        sp = line.get("speaker")
        if not isinstance(sp, str) or not sp:
            return {"error": "the line has no speaker"}
        is_narrator = sp == NARRATOR or sp.startswith(NARRATOR + "-")
        if (sp in FINETUNED or is_narrator) and line.get("id") not in self.clone_lines:
            return self.narrator() if is_narrator else self.finetuned(sp, kind)
        return self.clone(sp, chars, script_dir)


def with_extras(script: dict, script_dir: str, a, priority: dict | None) -> tuple[dict, dict]:
    """A copy of the script whose characters have the clone voices of the first series (the script
    itself is not changed), and extras_voices' report."""
    work = copy.deepcopy(script)
    try:
        refs = read_json(a.refs)
    except (OSError, ValueError):
        refs = {}
    try:
        table = extras_voices.normalize_table(read_json(os.path.join(a.voices_dir, "extras_roles.json")))
    except (OSError, ValueError):
        table = extras_voices.normalize_table(None)
    try:
        xrefs = read_json(os.path.join(a.voices_dir, "extras", "extras_refs.json"))
    except (OSError, ValueError):
        xrefs = {}
    rep = extras_voices.apply_script(work, refs if isinstance(refs, dict) else {}, a.root, table, xrefs if isinstance(xrefs, dict) else {},
                                     script_dir, script_dir, priority)
    return work, rep


def series_priority(paths: list[str]) -> dict:
    """Display name -> lines over the whole series, so an extra keeps one voice from episode to episode."""
    out: dict = {}
    for p in paths[:MAX_SCRIPTS]:
        try:
            s = read_json(p)
        except (OSError, ValueError):
            continue
        if not isinstance(s, dict):
            continue
        use = extras_voices.char_usage(s)
        for cid, c in extras_voices.chars_of(s).items():
            name = extras_voices.display_name(cid, c)
            out[name] = out.get(name, 0) + int(use.get(cid, {}).get("lines", 0))
    return out


def build_plan(script, script_dir: str, voices: Voices, language: str = "Japanese", take: int = 0) -> dict:
    """{items, skipped, errors}: the lines to synthesize with their voice and text, in script order.
    `script` is the copy from with_extras (characters carry their clone voices)."""
    plan: dict = {"items": [], "skipped": {}, "errors": []}
    if not isinstance(script, dict) or not isinstance(script.get("scenes"), list):
        plan["errors"].append({"id": None, "error": "not a script (no scenes)"})
        return plan
    chars = script.get("characters") if isinstance(script.get("characters"), dict) else {}
    try:
        names = onomatopoeia.names_in_katakana(script)
    except Exception:  # noqa: BLE001
        names = set()
    seen: set = set()
    n = 0
    for sc in script["scenes"]:
        lines = sc.get("lines") if isinstance(sc, dict) else None
        for line in lines if isinstance(lines, list) else []:
            n += 1
            if n > MAX_LINES:
                plan["errors"].append({"id": None, "error": f"more than {MAX_LINES} lines: the rest is left out"})
                return plan
            if not isinstance(line, dict):
                continue
            why = skip_reason(line, chars, names)
            if why:
                plan["skipped"][why.split(" (")[0]] = plan["skipped"].get(why.split(" (")[0], 0) + 1
                continue
            lid = line.get("id")
            if not isinstance(lid, str) or not ID_RE.match(lid):
                plan["errors"].append({"id": str(lid)[:100], "error": "a line id that cannot name a file"})
                continue
            if lid in seen:
                plan["errors"].append({"id": lid, "error": "the line id comes twice: two lines would share one file"})
                continue
            seen.add(lid)
            speech = speech_text(line)
            if not speech or len(speech) > MAX_TEXT:
                plan["errors"].append({"id": lid, "error": "nothing to say" if not speech else f"longer than {MAX_TEXT} letters"})
                continue
            sp = line.get("speaker")
            kind = "narration" if isinstance(sp, str) and (sp == NARRATOR or sp.startswith(NARRATOR + "-")) else line_type(line, speech)
            voice = voices.for_line(line, kind, chars, script_dir)
            if "error" in voice:
                plan["errors"].append({"id": lid, "speaker": line.get("speaker"), "error": voice["error"]})
                continue
            plan["items"].append({"id": lid, "speaker": line.get("speaker"), "kind": line.get("kind"), "type": kind, "voice": voice,
                                  "text": str(line.get("text"))[:MAX_TEXT], "speech": speech, "capSeconds": round(cap_seconds(speech), 2),
                                  "key": cache_key(speech, voice, language, take)})
            if take:
                plan["items"][-1]["take"] = int(take)
    return plan


# ---------------------------------------------------------------- the GPU: one job at a time

class Lock:
    """A lock file two runs cannot both hold. The holder touches it while it works; a file not
    touched for `stale` seconds was left by a run that died and is taken over."""

    def __init__(self, path: str, stale: float = 900.0):
        self.path, self.stale, self.held = path, stale, False

    def acquire(self, wait_seconds: float, say=lambda m: None) -> bool:
        deadline = time.time() + max(0.0, wait_seconds)
        told = False
        while True:
            try:
                os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()} {time.strftime('%Y-%m-%d %H:%M:%S')}\n".encode())
                os.close(fd)
                self.held = True
                return True
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.path) > self.stale:
                        os.remove(self.path)
                        continue
                except OSError:
                    pass
            except OSError as e:
                raise RuntimeError(f"cannot write the lock {self.path}: {e}") from e
            if time.time() >= deadline:
                return False
            if not told:
                say(f"another v2_synth holds {self.path}: waiting")
                told = True
            time.sleep(min(10.0, max(0.05, deadline - time.time())))

    def beat(self) -> None:
        if self.held:
            try:
                os.utime(self.path)
            except OSError:
                pass

    def release(self) -> None:
        if self.held:
            self.held = False
            try:
                os.remove(self.path)
            except OSError:
                pass


def gpu_sample() -> tuple[int, int, int] | None:
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return gpu_state(r.stdout) if r.returncode == 0 else None


def wait_for_gpu(a, lock: Lock, say) -> None:
    """Returns when the GPU is free enough; raises RuntimeError after --wait-minutes."""
    if a.ignore_gpu:
        return
    deadline = time.time() + max(0.0, a.wait_minutes) * 60
    told = ""
    while True:
        states = []
        for _ in range(5):
            states.append(gpu_sample())
            time.sleep(1.0)
        why = gpu_wait_reason(states, a.need_mib, a.busy_percent)
        if not why:
            return
        if time.time() >= deadline:
            raise RuntimeError(f"the GPU did not get free in {a.wait_minutes:g} minutes ({why}); nothing was stopped. Run again later, or pass --ignore-gpu")
        if why != told:
            say(f"waiting for the GPU: {why}")
            told = why
        lock.beat()
        time.sleep(30.0)


def run_worker(a, model: str, mode: str, jobs: list[dict], log_path: str, lock: Lock, say) -> dict:
    """One synthesizer process for the lines of one model. Returns {key: result line}."""
    results: dict = {}
    fd, jobs_path = tempfile.mkstemp(prefix="v2_synth_", suffix=".jsonl")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            for j in jobs:
                f.write(json.dumps(j, ensure_ascii=False) + "\n")
        cmd = [a.python, "-X", "utf8", os.path.abspath(__file__), "worker", "--jobs", jobs_path, "--model", model, "--mode", mode,
               "--batch", str(a.batch), "--batch-chars", str(a.batch_chars), "--vram-gb", str(a.vram_gb), "--device", a.device]
        if a.fake:
            cmd.append("--fake")
        with io.open(log_path, "a", encoding="utf-8") as err:
            err.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {mode} {model} ({len(jobs)} lines)\n")
            err.flush()
            try:
                p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True, encoding="utf-8", errors="replace")
            except OSError as e:
                raise RuntimeError(f"cannot start {a.python}: {e}") from e
            q: queue.Queue = queue.Queue()

            def pump():
                try:
                    for line in p.stdout or []:
                        q.put(line)
                except Exception:  # noqa: BLE001  a broken pipe ends the reading, not the run
                    pass
                q.put(None)

            threading.Thread(target=pump, daemon=True).start()
            last = time.time()
            while True:
                try:
                    line = q.get(timeout=20.0)
                except queue.Empty:
                    lock.beat()
                    if time.time() - last > max(1.0, a.stall_minutes) * 60:
                        p.kill()
                        say(f"the synthesizer said nothing for {a.stall_minutes:g} minutes: stopped")
                        break
                    continue
                if line is None:
                    break
                last = time.time()
                lock.beat()
                err.write(line)
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if isinstance(o, dict) and isinstance(o.get("key"), str):
                    results[o["key"]] = o
                elif isinstance(o, dict) and isinstance(o.get("status"), str):
                    say(o["status"][:300])
            try:
                p.wait(timeout=120)
            except subprocess.SubprocessError:
                p.kill()
    finally:
        try:
            os.remove(jobs_path)
        except OSError:
            pass
    return results


def synthesize(a, plan: dict, out: str, tag: str, lock: Lock, say) -> list[dict]:
    """Fills the cache for the plan's items (one worker per model, one after the other), copies each
    line's file and returns the rows of the result."""
    todo: dict = {}
    for it in plan["items"]:
        it["cache"] = cache_path(out, it["key"])
        it["cached"] = wav_seconds(it["cache"]) > 0.0
        if not it["cached"]:
            v = it["voice"]
            g = todo.setdefault((v["model"], "custom" if v["method"] == "finetune" else "clone"), {})
            g.setdefault(it["key"], {"key": it["key"], "text": it["speech"], "out": it["cache"], "speaker": v.get("speaker"), "refAudio": v.get("refAudio"),
                                     "refText": v.get("refText"), "language": a.language, "maxTokens": cap_tokens(it["speech"]), "capSeconds": it["capSeconds"],
                                     "seed": take_seed(it["key"], it.get("take", 0))})
    answers: dict = {}
    os.makedirs(out, exist_ok=True)
    for (model, mode), jobs in todo.items():
        wait_for_gpu(a, lock, say)
        say(f"{mode} {model}: {len(jobs)} lines")
        t0 = time.time()
        answers.update(run_worker(a, model, mode, list(jobs.values()), os.path.join(out, f"{tag}.synth.log"), lock, say))
        say(f"{mode}: done in {time.time() - t0:.0f} s")
    rows = []
    line_dir = os.path.join(out, tag)
    for it in plan["items"]:
        row = {k: it[k] for k in ("id", "speaker", "kind", "type", "voice", "text", "speech", "capSeconds", "key", "cached")}
        if it.get("take"):
            row["take"] = it["take"]
        ans = answers.get(it["key"], {})
        secs = wav_seconds(it["cache"])
        if secs <= 0.0:
            row["error"] = str(ans.get("error") or "the synthesizer made no audio for the line")[:500]
        else:
            dst = os.path.join(line_dir, it["id"] + ".wav")
            try:
                os.makedirs(line_dir, exist_ok=True)
                shutil.copyfile(it["cache"], dst)
                row.update(wav=dst.replace("\\", "/"), seconds=round(secs, 2))
                if ans.get("capped") or secs >= it["capSeconds"] - 0.3:
                    row["capped"] = True
            except OSError as e:
                row["error"] = f"cannot write {dst}: {e}"
        rows.append(row)
    return rows


def voice_name(v: dict) -> str:
    if v.get("method") == "finetune":
        return f"FT {os.path.basename(os.path.dirname(os.path.dirname(v['model'])))}/{v['speaker']}"
    return f"clone {os.path.basename(v.get('refAudio', ''))}"


def run_script(a, path: str, voices: Voices, priority: dict | None, lock: Lock) -> dict:
    tag = stem_of(path)

    def say(msg: str) -> None:
        print(f"{time.strftime('%H:%M:%S')} {tag} {msg}", flush=True)

    script = read_json(path)
    script_dir = os.path.dirname(os.path.abspath(path))
    work, rep = with_extras(script, script_dir, a, priority)
    language = script.get("language") if isinstance(script, dict) and isinstance(script.get("language"), str) else a.language
    plan = build_plan(work, script_dir, voices, language, a.take)
    if a.only:
        plan["items"] = [it for it in plan["items"] if it["id"] in a.only]
    if a.limit is not None:
        plan["items"] = plan["items"][: max(0, a.limit)]
    t0 = time.time()
    if a.dry_run:
        rows = [dict({k: it[k] for k in ("id", "speaker", "kind", "type", "voice", "text", "speech", "capSeconds", "key")},
                     cached=wav_seconds(cache_path(a.out, it["key"])) > 0.0) for it in plan["items"]]
    else:
        rows = synthesize(a, plan, a.out, tag, lock, say)
    made = [r for r in rows if "seconds" in r and not r["cached"]]
    result = {
        "script": os.path.abspath(path).replace("\\", "/"), "scriptSha256": sha256_of(path), "out": os.path.abspath(a.out).replace("\\", "/"),
        "dryRun": bool(a.dry_run), "limit": a.limit, "take": a.take, "elapsedSeconds": round(time.time() - t0, 1),
        "counts": {"lines": len(rows), "cached": sum(1 for r in rows if r["cached"]), "synthesized": len(made),
                   "failed": sum(1 for r in rows if "error" in r), "capped": sum(1 for r in rows if r.get("capped")),
                   "seconds": round(sum(r.get("seconds", 0.0) for r in rows), 1), "skipped": plan["skipped"], "planErrors": len(plan["errors"])},
        "extras": rep.get("extras"), "extrasMoved": rep.get("moved"), "extrasClash": rep.get("clash"),
        "planErrors": plan["errors"][:1000], "lines": rows,
    }
    for r in rows:
        state = r.get("error") or (f"{r['seconds']:.2f} s" + (" (cached)" if r["cached"] else "") + (" CAPPED" if r.get("capped") else "") if "seconds" in r
                                   else ("cached" if r["cached"] else "to do"))
        say(f"{r['id']} {r['speaker']} {r['type']} -> {voice_name(r['voice'])}: {state}")
    for e in plan["errors"][:20]:
        say(f"not planned: {e.get('id')}: {e.get('error')}")
    if not a.dry_run:
        write_json(os.path.join(a.out, f"{tag}.synth.json"), result)
    return result


# ---------------------------------------------------------------- the worker (the venv's python; loads the model)

def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def write_wav_atomic(path: str, write) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".part"
    write(tmp)
    os.replace(tmp, path)


def fake_wav(path: str, seconds: float) -> None:
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\0\0" * max(1, int(24000 * max(0.05, min(seconds, 60.0)))))


def read_jobs(path: str) -> list[dict]:
    jobs = []
    with io.open(path, encoding="utf-8") as f:
        for line in f:
            try:
                j = json.loads(line)
            except ValueError:
                continue
            if (isinstance(j, dict) and isinstance(j.get("key"), str) and isinstance(j.get("text"), str) and j["text"].strip()
                    and len(j["text"]) <= MAX_TEXT and isinstance(j.get("out"), str) and j["out"]):
                jobs.append(j)
            if len(jobs) >= MAX_LINES:
                break
    return jobs


def worker(a) -> int:
    for k, v in (("HF_HUB_DISABLE_PROGRESS_BARS", "1"), ("TQDM_DISABLE", "1"), ("TRANSFORMERS_VERBOSITY", "error"), ("TOKENIZERS_PARALLELISM", "false")):
        os.environ.setdefault(k, v)
    jobs = read_jobs(a.jobs)
    if a.fake:   # no model: silence of a plausible length (tests, and trying the plumbing without a GPU)
        for j in jobs:
            write_wav_atomic(j["out"], lambda p, j=j: fake_wav(p, len(j["text"]) / 8.0))
            emit({"key": j["key"], "ok": True, "seconds": wav_seconds(j["out"])})
        emit({"done": True})
        return 0
    import soundfile as sf  # noqa: WPS433
    import torch  # noqa: WPS433
    from qwen_tts import Qwen3TTSModel  # noqa: WPS433

    cuda = a.device.startswith("cuda") and torch.cuda.is_available()
    if cuda and a.vram_gb > 0:
        try:
            free, total = torch.cuda.mem_get_info(0)
            share = max(0.05, min(0.98, min(a.vram_gb * 2**30, free - 512 * 2**20) / total)) if total > 0 else 0.0
            if share:
                torch.cuda.set_per_process_memory_fraction(share, 0)
                emit({"status": f"GPU memory limit {share * total / 2**30:.1f} of {total / 2**30:.1f} GiB ({free / 2**30:.1f} free)"})
        except Exception as e:  # noqa: BLE001
            emit({"status": f"GPU memory limit not set ({type(e).__name__})"})
    t0 = time.time()
    kwargs = {"device_map": a.device if cuda else "cpu", "dtype": torch.bfloat16 if cuda else torch.float32}
    if a.mode == "custom":
        kwargs["attn_implementation"] = "sdpa"
    try:
        model = Qwen3TTSModel.from_pretrained(a.model, **kwargs)
    except Exception as e:  # noqa: BLE001
        for j in jobs:
            emit({"key": j["key"], "error": f"the model did not load: {type(e).__name__}: {e}"[:500]})
        emit({"done": True})
        return 1
    emit({"status": f"{a.model} loaded in {time.time() - t0:.1f} s"})
    prompts: dict = {}

    def prompt_of(j: dict):
        k = (j.get("refAudio"), j.get("refText"))
        if k not in prompts:
            p = model.create_voice_clone_prompt(ref_audio=j["refAudio"], ref_text=j.get("refText") or "", x_vector_only_mode=not j.get("refText"))
            prompts[k] = p[0] if isinstance(p, list) and p else p
        return prompts[k]

    def generate(items: list[dict]):
        seeds = [j.get("seed") for j in items if isinstance(j.get("seed"), int)]
        if seeds:   # a take: the draw follows from the key (a batch takes its first line's seed)
            torch.manual_seed(seeds[0] % (2**63))
            if cuda:
                torch.cuda.manual_seed_all(seeds[0] % (2**63))
        tokens = max(50, min(MAX_TOKENS, max(int(j.get("maxTokens") or MAX_TOKENS) for j in items)))
        texts, langs = [j["text"] for j in items], [j.get("language") or "Japanese" for j in items]
        if a.mode == "custom":
            return model.generate_custom_voice(text=texts, speaker=[j["speaker"] for j in items], language=langs, non_streaming_mode=True, max_new_tokens=tokens)
        return model.generate_voice_clone(text=texts, language=langs, voice_clone_prompt=[prompt_of(j) for j in items], max_new_tokens=tokens)

    def free() -> None:
        import gc  # noqa: WPS433

        gc.collect()
        if cuda:
            try:
                torch.cuda.empty_cache()
            except Exception:  # noqa: BLE001
                pass

    counts = {"ok": 0, "failed": 0, "split": 0}

    def attempt(items: list[dict], depth: int = 0) -> None:
        try:
            wavs, sr = generate(items)
            if len(wavs) != len(items) or not sr:
                raise RuntimeError(f"{len(wavs)} results for {len(items)} lines")
        except Exception as e:  # noqa: BLE001  out of memory included: halves, down to single lines
            free()
            if len(items) > 1 and depth < 8:
                counts["split"] += 1
                mid = len(items) // 2
                attempt(items[:mid], depth + 1)
                attempt(items[mid:], depth + 1)
            else:
                for j in items:
                    emit({"key": j["key"], "error": f"{type(e).__name__}: {e}"[:500]})
                    counts["failed"] += 1
            return
        for j, wav in zip(items, wavs):
            try:
                secs, capped = len(wav) / float(sr), False
                cap = float(j.get("capSeconds") or 0.0)
                if cap > 0 and secs >= cap - 0.3:      # did not end by itself: once more, alone
                    try:
                        again, sr2 = generate([j])
                        if len(again) == 1 and sr2 and len(again[0]) / float(sr2) < secs:
                            wav, sr, secs = again[0], sr2, len(again[0]) / float(sr2)
                    except Exception:  # noqa: BLE001
                        free()
                    capped = secs >= cap - 0.3
                write_wav_atomic(j["out"], lambda p, wav=wav, sr=sr: sf.write(p, wav, sr, subtype="PCM_16", format="WAV"))
                emit({"key": j["key"], "ok": True, "seconds": round(secs, 3), "sampleRate": int(sr), "capped": capped})
                counts["ok"] += 1
            except Exception as e:  # noqa: BLE001
                emit({"key": j["key"], "error": f"{type(e).__name__}: {e}"[:500]})
                counts["failed"] += 1

    batches = plan_batches([len(j["text"]) for j in jobs], a.batch, a.batch_chars)
    for n, idxs in enumerate(batches):
        t1 = time.time()
        attempt([jobs[i] for i in idxs])
        emit({"status": f"batch {n + 1}/{len(batches)} ({len(idxs)} lines) in {time.time() - t1:.1f} s"})
    peak = torch.cuda.max_memory_allocated() / 2**30 if cuda else 0.0
    emit({"done": True, "ok": counts["ok"], "failed": counts["failed"], "split": counts["split"], "peakGiB": round(peak, 1), "seconds": round(time.time() - t0, 1)})
    return 0 if counts["failed"] == 0 else 1


# ---------------------------------------------------------------- command line

def expand(patterns: list[str]) -> list[str]:
    out: list[str] = []
    for p in patterns:
        hits = sorted(glob.glob(p)) if any(c in p for c in "*?[") else [p]
        for h in hits:
            if h not in out and len(out) < MAX_SCRIPTS:
                out.append(h)
    return out


def id_list(values) -> set:
    """Line ids from the command line: ids, comma lists, or a JSON file holding a list of ids."""
    out: set = set()
    for v in values or []:
        if os.path.isfile(v):
            try:
                data = read_json(v)
            except (OSError, ValueError):
                data = []
            out.update(x for x in (data if isinstance(data, list) else []) if isinstance(x, str))
        else:
            out.update(x.strip() for x in v.split(",") if x.strip())
    return out


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["worker"]:
        wp = argparse.ArgumentParser(prog="v2_synth.py worker")
        wp.add_argument("--jobs", required=True)
        wp.add_argument("--model", required=True)
        wp.add_argument("--mode", choices=("custom", "clone"), required=True)
        wp.add_argument("--batch", type=int, default=8)
        wp.add_argument("--batch-chars", type=int, default=640)
        wp.add_argument("--vram-gb", type=float, default=10.0)
        wp.add_argument("--device", default="cuda:0")
        wp.add_argument("--fake", action="store_true")
        try:
            return worker(wp.parse_args(argv[1:]))
        except Exception as e:  # noqa: BLE001
            emit({"status": f"worker stopped: {type(e).__name__}: {e}"[:500]})
            return 1
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--script", action="append", required=True, help="a script or a glob of scripts (may be given more than once)")
    ap.add_argument("--out", required=True, help="the folder for the cache, the lines' WAVs and the result")
    ap.add_argument("--voice-choice", default=DEFAULTS["voice_choice"])
    ap.add_argument("--refs", default=DEFAULTS["refs"], help="voice_refs.json (the reference clones)")
    ap.add_argument("--root", default=DEFAULTS["root"], help="the dump the references are relative to (read only)")
    ap.add_argument("--voices-dir", default=DEFAULTS["voices_dir"], help="the first series' voices (extras_roles.json, extras/extras_refs.json; read only)")
    ap.add_argument("--siblings", help="the scripts of the whole series, a glob (default: every *.fcscript.json beside the script)")
    ap.add_argument("--clone-lines", action="append", help="line ids of koj / mar / narrator spoken by the reference clone instead (ids, a,b,c or a JSON list file)")
    ap.add_argument("--only", action="append", help="only these line ids")
    ap.add_argument("--take", type=int, default=0, help="another draw of the lines (1..99): a cache key and a random seed of its own; 0 = the usual one")
    ap.add_argument("--limit", type=int, help="only the first N lines to synthesize of each script")
    ap.add_argument("--python", default=DEFAULTS["python"], help="the Qwen3-TTS venv's python")
    ap.add_argument("--language", default="Japanese")
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--batch-chars", type=int, default=640, help="cap on a batch's longest line (letters) × lines")
    ap.add_argument("--vram-gb", type=float, default=10.0, help="GPU memory the synthesizer may take (0 = no limit)")
    ap.add_argument("--need-mib", type=int, default=9000, help="free GPU memory needed before a model is loaded")
    ap.add_argument("--busy-percent", type=int, default=60, help="GPU utilization from which something else is taken to be working on it")
    ap.add_argument("--wait-minutes", type=float, default=180.0, help="how long to wait for the GPU and the lock")
    ap.add_argument("--stall-minutes", type=float, default=20.0, help="a synthesizer silent for this long is stopped")
    ap.add_argument("--ignore-gpu", action="store_true", help="do not look at the GPU before loading a model")
    ap.add_argument("--lock", default=os.path.join(tempfile.gettempdir(), "filmcraft_v2_synth.lock"))
    ap.add_argument("--dry-run", action="store_true", help="the plan only (who speaks what in which voice); nothing is synthesized or written")
    ap.add_argument("--fake", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    a.batch = max(1, min(a.batch, MAX_BATCH))
    a.batch_chars = max(1, min(a.batch_chars, 100_000))
    if not 0 <= a.take <= MAX_TAKE:
        print(f"v2_synth: --take is 0..{MAX_TAKE}", file=sys.stderr)
        return 2
    if not math.isfinite(a.vram_gb) or not math.isfinite(a.wait_minutes) or not math.isfinite(a.stall_minutes):
        print("v2_synth: a number is not finite", file=sys.stderr)
        return 2
    a.only = id_list(a.only)
    paths = expand(a.script)
    if not paths:
        print("v2_synth: no script", file=sys.stderr)
        return 2
    lock = Lock(a.lock)
    rc = 0
    try:
        choice = read_json(a.voice_choice, 16 * 1024 * 1024)
        voices = Voices(choice, id_list(a.clone_lines))
        sib = expand([a.siblings]) if a.siblings else None
        if not a.dry_run and not lock.acquire(a.wait_minutes * 60, lambda m: print(m, flush=True)):
            print(f"v2_synth: another run still holds {a.lock} after {a.wait_minutes:g} minutes", file=sys.stderr)
            return 3
        for p in paths:
            try:
                pri = series_priority(sib if sib is not None else expand([os.path.join(glob.escape(os.path.dirname(os.path.abspath(p))), "*.fcscript.json")]))
                r = run_script(a, p, voices, pri, lock)
            except (OSError, ValueError, RuntimeError) as e:
                print(f"v2_synth: {p}: {e}", file=sys.stderr)
                rc = 1
                if "GPU did not get free" in str(e):
                    return 3
                continue
            c = r["counts"]
            print(json.dumps({"script": os.path.basename(p), **{k: c[k] for k in ("lines", "cached", "synthesized", "failed", "capped", "seconds", "planErrors")},
                              "elapsedSeconds": r["elapsedSeconds"]}, ensure_ascii=False), flush=True)
            if c["failed"] or c["planErrors"]:
                rc = 1
    except Exception as e:  # noqa: BLE001  no traceback for the user: what went wrong, and a code
        print(f"v2_synth: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    finally:
        lock.release()
    return rc


if __name__ == "__main__":
    sys.exit(main())
