#!/usr/bin/env python3
r"""tts_bench wrapper for the installed commercial product VOICEPEAK (command line mode), JSON Lines protocol.

Same protocol as tools/qwen3-tts/filmcraft_tts.py (see CONTRACT.md). Standard library only (Python 3.8+;
audioop is used only if the product ever returns a non-mono / non-16-bit file).

    python voicepeak_tts.py --probe
    python voicepeak_tts.py --list-speakers
    python voicepeak_tts.py --jobs jobs.jsonl [--map-instruct] [--seed 1] [--device cpu]

READ-ONLY use of the licensed product: this script only runs `voicepeak.exe` with --list-narrator,
--list-emotion and -t/-o. It never installs, activates, signs in, or touches settings, dictionary,
presets or files of the product. If a call hangs (a dialog, an activation prompt) the per-call timeout
kills the one process this script started, and the job fails with the exact reason.

Facts found by trial (v1.2.23): at most 140 characters per call (the product refuses more with rc 1), only
one command line instance at a time (a second one exits with rc 1 and no file), CPU only, output is
48 kHz mono 16-bit PCM WAV, about 3.5 s start-up per call (no persistent server).

Job fields beyond the common ones:
  speaker   a narrator by its listed name ("Japanese Female 1", also "Female 1", "female 1", "Female Child"),
            or "female" / "male" = the defaults below. Absent: the default female narrator.
  emotion   dict of the narrator's emotion names (happy, fun, angry, sad) to 0..100. Default off.
  speed     50..200 (product's --speed). Default off (product default).
  pitch     -300..300 (product's --pitch). Default off.
  refAudio/refText  VOICEPEAK cannot clone: the default female narrator (or `speaker`) is used and a `note`
            is added to the result line (not an error).
  instruct  ignored with a note, unless --map-instruct is given: then the bench labels 怒り and 喜び (with
            optional 弱/中/強 in brackets) become emotion angry / happy at 30 / 60 / 90 (no bracket = 60).
            Other labels (驚き, 問い, 呆れ, 甘え, 動揺, 静か, ...) have no obvious match and are ignored with a
            note. An explicit `emotion` in the job wins over the mapping.
  language  other than ja/Japanese/Auto: error "unsupported".
Text longer than 140 characters is split at sentence ends (。！？!?… and line breaks; then at 、, then hard)
into pieces of at most 140 characters, each piece is synthesised on its own and the WAVs are joined with no gap
added (the product's own leading/trailing silence of each piece remains). A `note` says so.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
import wave

ENGINE_NAME = "voicepeak"
EXE = os.environ.get("VOICEPEAK_EXE", r"C:\Program Files\VOICEPEAK\voicepeak.exe")
TMP = os.environ.get("VOICEPEAK_TMP", r"G:\Gtemp\tts_bench\tmp_voicepeak")
DEFAULT_FEMALE = "Japanese Female 1"
DEFAULT_MALE = "Japanese Male 1"
MAX_CHUNK = 140
MAX_TEXT_CHARS = 20000
MAX_JOBS = 2000
CALL_TIMEOUT = 120.0
TRIES = 4
SAMPLE_RATE = 48000
KNOWN_EMOTIONS = ("happy", "fun", "angry", "sad")
STRENGTH = {"弱": 30, "中": 60, "強": 90}
INSTRUCT_MAP = {"怒り": "angry", "喜び": "happy"}

_current: subprocess.Popen | None = None


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def log(msg: str) -> None:
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


def kill_tree(p: subprocess.Popen) -> None:
    """Kill only the process this script started (and its children)."""
    if p.poll() is not None:
        return
    try:
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=20)
    except Exception:  # noqa: BLE001
        try:
            p.kill()
        except Exception:  # noqa: BLE001
            pass
    try:
        p.wait(timeout=10)
    except Exception:  # noqa: BLE001
        pass


def run_exe(args: list[str], timeout: float = CALL_TIMEOUT) -> tuple[int, str, str]:
    global _current
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.Popen([EXE] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         creationflags=flags)
    _current = p
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(p)
        raise TimeoutError(f"voicepeak.exe did not finish within {timeout:.0f}s (killed; a dialog or activation prompt?)") from None
    finally:
        _current = None
    return p.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def version() -> str | None:
    try:
        with open(os.path.join(os.path.dirname(EXE), "release.json"), encoding="utf-8") as f:
            return json.load(f).get("version_string")
    except (OSError, ValueError, AttributeError):
        return None


_narrators: list[str] | None = None
_emotions: dict[str, list[str]] = {}


def narrators() -> list[str]:
    global _narrators
    if _narrators is None:
        rc, out, err = run_exe(["--list-narrator"], 60)
        if rc != 0:
            raise RuntimeError(f"--list-narrator failed (rc {rc}): {(err or out).strip()[:300]}")
        _narrators = [l.strip() for l in out.splitlines() if l.strip()]
    return _narrators


def emotions_of(narrator: str) -> list[str]:
    if narrator not in _emotions:
        rc, out, err = run_exe(["--list-emotion", narrator], 60)
        if rc != 0:
            raise RuntimeError(f"--list-emotion failed (rc {rc}): {(err or out).strip()[:300]}")
        _emotions[narrator] = [l.strip() for l in out.splitlines() if l.strip()]
    return _emotions[narrator]


def resolve_narrator(spec) -> str | None:
    if spec is None or spec == "":
        spec = "female"
    if not isinstance(spec, str):
        return None
    s = spec.strip()
    low = s.lower()
    if low == "female":
        s = DEFAULT_FEMALE
    elif low == "male":
        s = DEFAULT_MALE
    names = narrators()
    for n in names:
        if n.lower() == s.lower():
            return n
    for n in names:  # "Female 1", "female child"
        if n.lower() == ("japanese " + s).lower():
            return n
    return None


# --- text splitting ------------------------------------------------------------------------------

def split_text(text: str, limit: int = MAX_CHUNK) -> list[str]:
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) <= limit:
        return [text]
    # sentences: end at 。！？!? … (with trailing closing marks) or a line break
    sents = [s for s in re.findall(r"[^。！？!?…\n]*(?:[。！？!?…]+[」』）)\"']*|\n|$)", text) if s.strip()]
    pieces: list[str] = []
    for s in sents:
        s = s.strip()
        while len(s) > limit:
            cut = max(s.rfind("、", 0, limit), s.rfind(",", 0, limit), s.rfind("，", 0, limit))
            cut = cut + 1 if cut > 0 else limit
            pieces.append(s[:cut])
            s = s[cut:].strip()
        if s:
            pieces.append(s)
    chunks: list[str] = []
    cur = ""
    for p in pieces:  # pack sentences up to the limit so there are as few calls as possible
        if cur and len(cur) + len(p) <= limit:
            cur += p
        else:
            if cur:
                chunks.append(cur)
            cur = p
    if cur:
        chunks.append(cur)
    return chunks


# --- WAV -------------------------------------------------------------------------------------------

def read_pcm(path: str) -> tuple[int, bytes]:
    """Mono 16-bit PCM frames and the rate of a WAV written by the product (converted if needed)."""
    with wave.open(path, "rb") as w:
        rate, ch, width, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        data = w.readframes(n)
    if rate <= 0 or n <= 0:
        raise RuntimeError(f"empty WAV from the product (rate {rate}, frames {n})")
    if width != 2 or ch != 1:
        import audioop  # only reached if the product changes its output format
        if width != 2:
            data = audioop.lin2lin(data, width, 2)
        if ch == 2:
            data = audioop.tomono(data, 2, 0.5, 0.5)
        elif ch != 1:
            raise RuntimeError(f"unexpected channel count {ch}")
    return rate, data


def write_pcm(path: str, rate: int, data: bytes) -> float:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data)
    return len(data) / 2 / rate


# --- synthesis ---------------------------------------------------------------------------------------

def synth_piece(text: str, narrator: str, emotion: str | None, speed, pitch) -> tuple[int, bytes]:
    os.makedirs(TMP, exist_ok=True)
    tag = uuid.uuid4().hex[:12]
    tf, wf = os.path.join(TMP, f"{tag}.txt"), os.path.join(TMP, f"{tag}.wav")
    with open(tf, "w", encoding="utf-8", newline="") as f:  # UTF-8 without BOM, text exactly as given
        f.write(text)
    args = ["-t", tf, "-o", wf, "-n", narrator]
    if emotion:
        args += ["-e", emotion]
    if speed is not None:
        args += ["--speed", str(speed)]
    if pitch is not None:
        args += ["--pitch", str(pitch)]
    last = ""
    try:
        for attempt in range(1, TRIES + 1):
            if os.path.exists(wf):
                os.remove(wf)
            try:
                rc, out, err = run_exe(args)
            except TimeoutError as e:
                last = str(e)
                if attempt >= 2:
                    break  # a hanging product will not heal by retrying more than once
                continue
            msg = (err or out).strip()
            if rc == 0 and os.path.isfile(wf) and os.path.getsize(wf) > 44:
                try:
                    return read_pcm(wf)
                except (wave.Error, EOFError, RuntimeError) as e:
                    last = f"bad WAV: {e}"
            else:
                last = f"rc {rc}, file={'yes' if os.path.isfile(wf) else 'no'}: {msg[:300]}"
                if "character limit" in msg or "narrator" in msg.lower() and "not" in msg.lower():
                    break  # not transient
            if attempt < TRIES:
                time.sleep(2.0 * attempt)  # e.g. "up to 1 command line instance" while another one runs
        raise RuntimeError(f"voicepeak.exe failed after retries: {last}")
    finally:
        for p in (tf, wf):
            try:
                os.remove(p)
            except OSError:
                pass


def parse_instruct(instruct: str) -> tuple[str, int] | None:
    m = re.match(r"^\s*([^\s（(\[［【]+)\s*(?:[（(\[［【]\s*([弱中強])\s*[）)\]］】])?\s*$", instruct)
    if not m:
        return None
    emo = INSTRUCT_MAP.get(m.group(1))
    if emo is None:
        return None
    return emo, STRENGTH.get(m.group(2) or "中", 60)


def build_emotion(j: dict, narrator: str, map_instruct: bool, notes: list[str]) -> str | None:
    emo: dict[str, float] = {}
    inst = j.get("instruct")
    if inst:
        if map_instruct and isinstance(inst, str):
            r = parse_instruct(inst)
            if r:
                emo[r[0]] = r[1]
                notes.append(f"instruct {inst!r} mapped to emotion {r[0]}={r[1]}")
            else:
                notes.append(f"instruct {inst!r} has no obvious VOICEPEAK emotion, ignored")
        else:
            notes.append("instruct ignored: VOICEPEAK has no free-text direction (use --map-instruct for 怒り/喜び)")
    given = j.get("emotion")
    if given is not None:
        if not isinstance(given, dict):
            raise ValueError("unsupported: `emotion` must be an object like {\"happy\": 40}")
        valid = emotions_of(narrator)
        for k, v in given.items():
            if k not in valid:
                raise ValueError(f"unsupported: emotion {k!r} for {narrator} (has: {', '.join(valid)})")
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 100:
                raise ValueError(f"unsupported: emotion {k}={v!r} must be a number 0..100")
            emo[k] = v
    if not emo:
        return None
    return ",".join(f"{k}={int(round(v))}" for k, v in emo.items())


def num_option(j: dict, key: str, lo: int, hi: int):
    v = j.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise ValueError(f"unsupported: {key}={v!r} must be a number {lo}..{hi}")
    return int(round(v))


def run_job(j: dict, i: int, map_instruct: bool) -> dict:
    jid = str(j.get("id", i))
    text = j.get("text")
    if not isinstance(text, str) or not text.strip():
        return {"id": jid, "error": "`text` is required"}
    if len(text) > MAX_TEXT_CHARS:
        return {"id": jid, "error": f"`text` is longer than {MAX_TEXT_CHARS} characters"}
    if not isinstance(j.get("out"), str) or not j["out"]:
        return {"id": jid, "error": "`out` (the WAV path to write) is required"}
    lang = j.get("language")
    if lang is not None and str(lang).lower() not in ("ja", "jp", "japanese", "auto", "日本語"):
        return {"id": jid, "error": f"unsupported: language {lang!r} (VOICEPEAK narrators here are Japanese)"}
    notes: list[str] = []
    try:
        spec = j.get("speaker")
        if j.get("refAudio"):
            notes.append("refAudio ignored: VOICEPEAK cannot clone")
        narrator = resolve_narrator(spec)
        if narrator is None:
            raise ValueError(f"unsupported: unknown narrator {spec!r} (see --list-speakers)")
        emotion = build_emotion(j, narrator, map_instruct, notes)
        speed, pitch = num_option(j, "speed", 50, 200), num_option(j, "pitch", -300, 300)
        chunks = split_text(text)
        if len(chunks) > 1:
            notes.append(f"text split at sentence ends into {len(chunks)} calls (140 characters per call); WAVs joined with no gap added")
        t0 = time.time()
        rate, parts = None, []
        for c in chunks:
            r, data = synth_piece(c, narrator, emotion, speed, pitch)
            if rate is None:
                rate = r
            elif r != rate:
                raise RuntimeError(f"sample rate changed between pieces ({rate} vs {r})")
            parts.append(data)
        elapsed = time.time() - t0
        secs = write_pcm(j["out"], rate or SAMPLE_RATE, b"".join(parts))
        res = {"id": jid, "out": os.path.abspath(j["out"]), "sampleRate": rate, "seconds": round(secs, 3),
               "ok": True, "elapsed": round(elapsed, 3), "speaker": narrator}
        if emotion:
            res["emotion"] = emotion
        if notes:
            res["note"] = "; ".join(notes)
        return res
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        return {"id": jid, "error": msg if msg.startswith("unsupported") else f"{type(e).__name__}: {msg}"}


# --- commands -----------------------------------------------------------------------------------------

def probe() -> int:
    out: dict = {"engine": ENGINE_NAME, "version": None, "commit": None, "torch": None, "cuda": False,
                 "gpu": None, "sampleRate": SAMPLE_RATE,
                 "capabilities": {"clone": False, "presets": [], "design": False, "instruct": False,
                                  "accentControl": False, "frontEnd": "model", "languages": ["ja"],
                                  "emotion": True, "speed": True, "pitch": True},
                 "gpuUse": "none (CPU only; no gpu.lock needed)", "error": None}
    try:
        if not os.path.isfile(EXE):
            raise FileNotFoundError(EXE)
        out["version"] = version()
        out["capabilities"]["presets"] = narrators()
        out["limits"] = {"charsPerCall": MAX_CHUNK, "concurrentInstances": 1}
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    emit(out)
    return 0 if out["error"] is None else 2


def list_speakers() -> int:
    try:
        for n in narrators():
            emit({"speaker": n, "emotions": emotions_of(n),
                  "default": "female" if n == DEFAULT_FEMALE else ("male" if n == DEFAULT_MALE else None)})
    except Exception as e:  # noqa: BLE001
        emit({"error": str(e)})
        return 2
    return 0


def read_jobs(path: str) -> list[dict]:
    jobs: list[dict] = []
    with open(path, encoding="utf-8-sig") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                j = json.loads(line)
            except json.JSONDecodeError as e:
                raise SystemExit(f"{path}:{n}: not JSON: {e}") from e
            if not isinstance(j, dict):
                raise SystemExit(f"{path}:{n}: each line must be an object")
            jobs.append(j)
            if len(jobs) > MAX_JOBS:
                raise SystemExit(f"{path}: more than {MAX_JOBS} jobs")
    return jobs


def run_jobs(path: str, map_instruct: bool) -> int:
    jobs = read_jobs(path)
    emit({"progress": 0.0, "status": "Checking VOICEPEAK"})
    t0 = time.time()
    try:
        if not os.path.isfile(EXE):
            raise FileNotFoundError(EXE)
        narrators()
    except Exception as e:  # noqa: BLE001
        emit({"error": f"cannot use VOICEPEAK: {e}"})
        emit({"done": True, "ok": 0, "failed": len(jobs), "loadSeconds": round(time.time() - t0, 2)})
        return 2
    load = round(time.time() - t0, 2)
    ok = failed = 0
    for i, j in enumerate(jobs):
        emit({"progress": 0.05 + 0.95 * i / max(len(jobs), 1), "status": f"Synthesising {i + 1}/{len(jobs)}"})
        r = run_job(j, i, map_instruct)
        emit(r)
        if r.get("ok"):
            ok += 1
        else:
            failed += 1
    emit({"done": True, "ok": ok, "failed": failed, "loadSeconds": load})
    return 0 if failed == 0 else 1


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description="VOICEPEAK wrapper (tts_bench)")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--list-speakers", action="store_true")
    ap.add_argument("--jobs")
    ap.add_argument("--map-instruct", action="store_true", help="map 怒り/喜び (+弱/中/強) instruct labels to emotions")
    ap.add_argument("--seed", type=int, default=1, help="accepted for the protocol; unused")
    ap.add_argument("--device", default="cuda:0", help="accepted for the protocol; VOICEPEAK is CPU only")
    ap.add_argument("--language", default="Japanese")
    a = ap.parse_args()
    try:
        if a.probe:
            return probe()
        if a.list_speakers:
            return list_speakers()
        if not a.jobs:
            ap.error("--jobs, --probe or --list-speakers")
        return run_jobs(a.jobs, a.map_instruct)
    finally:
        if _current is not None:
            kill_tree(_current)


if __name__ == "__main__":
    sys.exit(main())
