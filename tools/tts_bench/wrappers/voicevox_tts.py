#!/usr/bin/env python3
r"""tts_bench wrapper for the VOICEVOX ENGINE (HTTP server on localhost), JSON Lines protocol.

Same protocol as tools/qwen3-tts/filmcraft_tts.py (see CONTRACT.md). Only the standard library is
used, so any Python 3.8+ runs it. The engine is started on a free port bound to 127.0.0.1 for the
duration of the run and the process this script started (and only that one) is stopped at the end.

    python voicevox_tts.py --probe
    python voicevox_tts.py --list-speakers
    python voicevox_tts.py --jobs jobs.jsonl [--device cuda:0|cpu] [--seed 1]
    python voicevox_tts.py --dump-terms terms_raw.json       raw /speakers + /speaker_info (policy) dump

Job fields beyond the common ones:
  speaker   id (7, "7"), "name" (first style, "ノーマル" preferred), "name/style", "name（style）",
            or the aliases "female" / "male" (the defaults below). Absent: the default female voice.
  kana      true: `text` is AquesTalk-style kana with accent marks (「コンニチワ'」, `/` and `、` split
            accent phrases, `_` devoices, `？` for a question) and goes through
            accent_phrases?is_kana=true. Default off (the engine's own text front end reads `text`).
  userDict  list of words applied through the engine API for this job only and removed afterwards:
            {"surface": "...", "pronunciation": "カタカナ", "accentType": 1, "wordType"?: "PROPER_NOUN",
             "priority"?: 10 (default 10; the API default 5 often loses to the built-in dictionary)}. Default off. CAVEAT: the engine always writes its user
            dictionary to %LOCALAPPDATA%\voicevox-engine\voicevox-engine\user_dict.json (hard-coded, cannot
            be moved). The wrapper therefore only uses it when that file is absent or has no words, removes
            every word it added, and restores the file to its original state (deleted if it did not exist).
  refAudio/refText  VOICEVOX cannot clone: the default female voice is used and a `note` is added to
            the result line (not an error).
  instruct  ignored, with a note. language other than ja/Japanese/Auto: error "unsupported".
  queryParams  object of audio_query overrides (numbers within the engine's sane range): speedScale, pitchScale,
            intonationScale, volumeScale, prePhonemeLength, postPhonemeLength, pauseLengthScale. Default: the
            engine's audio_query defaults.
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import wave

ENGINE_NAME = "voicevox"
ROOT = os.environ.get("VOICEVOX_ENGINE_DIR", r"G:\Gtemp\tts_bench\engines\voicevox\engine")
INSTALL_DIR = os.path.dirname(ROOT.rstrip("\\/"))
# The engine hard-codes its save dir (platformdirs user_data_dir("voicevox-engine") = the real profile);
# no flag or env var moves it (tried LOCALAPPDATA: ignored). See the guard in DictGuard.
PROFILE_DICT = os.path.join(os.environ.get("LOCALAPPDATA", ""), "voicevox-engine", "voicevox-engine", "user_dict.json")
DEFAULT_FEMALE = ("四国めたん", "ノーマル")
DEFAULT_MALE = ("玄野武宏", "ノーマル")
MAX_TEXT_CHARS = 4000
MAX_JOBS = 2000
QUERY_BOUNDS = {"speedScale": (0.5, 2.0), "pitchScale": (-0.15, 0.15), "intonationScale": (0.0, 2.0),
                "volumeScale": (0.1, 2.0), "prePhonemeLength": (0.0, 1.5), "postPhonemeLength": (0.0, 1.5),
                "pauseLengthScale": (0.0, 2.0)}  # audio_query fields a job may override (see check_job)
START_TIMEOUT = 180.0

_proc: subprocess.Popen | None = None


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def log(msg: str) -> None:
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


def exe_path() -> str:
    for name in ("run.exe", "run"):
        p = os.path.join(ROOT, name)
        if os.path.isfile(p):
            return p
    raise FileNotFoundError(f"run.exe not found in {ROOT}")


def manifest() -> dict:
    try:
        with open(os.path.join(ROOT, "engine_manifest.json"), encoding="utf-8") as f:
            m = json.load(f)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def read_meta() -> dict:
    """Facts written next to the install by the installer step (checksums, build, commit)."""
    try:
        with open(os.path.join(os.path.dirname(ROOT.rstrip("\\/")), "install.json"), encoding="utf-8") as f:
            m = json.load(f)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


# --- HTTP helpers (localhost only) ------------------------------------------------------------

class Engine:
    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method: str, path: str, params: dict | None = None, body=None, raw: bool = False, timeout: float = 120.0):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                payload = r.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:400]
            raise RuntimeError(f"HTTP {e.code} on {method} {path}: {detail}") from None
        if raw:
            return payload
        if not payload:
            return None
        return json.loads(payload.decode("utf-8"))


def start_engine(use_gpu: bool) -> tuple[Engine, dict]:
    """Start run.exe on a free 127.0.0.1 port; wait until /version answers."""
    global _proc
    port = free_port()
    cmd = [exe_path(), "--host", "127.0.0.1", "--port", str(port)]
    if use_gpu:
        cmd.append("--use_gpu")
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    t0 = time.time()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # stdout/stderr of the engine go to a log file inside the engine folder, never to our stdout.
    logf = open(os.path.join(INSTALL_DIR, "engine.log"), "ab")
    _proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, creationflags=flags)
    atexit.register(stop_engine)
    atexit.register(GUARD.restore)
    eng = Engine(port)
    deadline = t0 + START_TIMEOUT
    last = ""
    while time.time() < deadline:
        if _proc.poll() is not None:
            raise RuntimeError(f"engine exited early with code {_proc.returncode} (see engine.log)")
        try:
            ver = eng.call("GET", "/version", timeout=3.0)
            return eng, {"version": ver, "port": port, "startSeconds": round(time.time() - t0, 2), "cmd": cmd[1:]}
        except Exception as e:  # noqa: BLE001
            last = str(e)
            time.sleep(0.4)
    raise RuntimeError(f"engine did not answer within {START_TIMEOUT:.0f}s: {last}")


def stop_engine() -> None:
    """Stop the process we started, and its children, nothing else."""
    global _proc
    p, _proc = _proc, None
    if p is None or p.poll() is not None:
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


# --- speakers ----------------------------------------------------------------------------------

def style_table(speakers: list) -> list[tuple[str, str, int]]:
    rows = []
    for sp in speakers:
        if not isinstance(sp, dict):
            continue
        for st in sp.get("styles", []) or []:
            if isinstance(st, dict) and isinstance(st.get("id"), int):
                rows.append((str(sp.get("name", "")), str(st.get("name", "")), st["id"]))
    return rows


def resolve_speaker(spec, rows: list[tuple[str, str, int]]) -> tuple[int, str] | None:
    """Style id and a label for `spec`; None when it names nothing."""
    if spec is None:
        spec = "female"
    if isinstance(spec, bool):
        return None
    if isinstance(spec, int):
        for n, s, i in rows:
            if i == spec:
                return i, f"{n}（{s}）"
        return None
    spec = str(spec).strip()
    if spec.lstrip("-").isdigit():
        return resolve_speaker(int(spec), rows)
    if spec.lower() in ("female", "male"):
        n, s = DEFAULT_FEMALE if spec.lower() == "female" else DEFAULT_MALE
        return resolve_speaker(f"{n}/{s}", rows)
    for sep in ("/", "（", "(", ":", "・", "|"):
        if sep in spec:
            name, style = spec.split(sep, 1)
            name, style = name.strip(), style.strip().rstrip(")）")
            for n, s, i in rows:
                if n == name and s == style:
                    return i, f"{n}（{s}）"
            return None
    named = [(n, s, i) for n, s, i in rows if n == spec]
    if not named:
        return None
    for n, s, i in named:
        if s == "ノーマル":
            return i, f"{n}（{s}）"
    n, s, i = named[0]
    return i, f"{n}（{s}）"


# --- commands ------------------------------------------------------------------------------------

def gpu_name() -> str | None:
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True,
                           text=True, timeout=15)
        return r.stdout.strip().splitlines()[0] if r.returncode == 0 and r.stdout.strip() else None
    except Exception:  # noqa: BLE001
        return None


def probe() -> int:
    out: dict = {"engine": ENGINE_NAME, "version": None, "commit": None, "torch": None, "cuda": False,
                 "gpu": None, "sampleRate": 24000, "capabilities": {
                     "clone": False, "presets": True, "design": False, "instruct": False, "accentControl": True,
                     "frontEnd": "dictionary", "languages": ["ja"], "kana": True, "userDict": True},
                 "error": None}
    try:
        exe_path()
        m, meta = manifest(), read_meta()
        out["version"] = m.get("version") or meta.get("version")
        out["commit"] = meta.get("commit")
        out["build"] = meta.get("build")
        if meta.get("build") in ("directml", "nvidia"):
            out["gpu"] = gpu_name()
        out["defaultDevice"] = meta.get("defaultDevice")
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    emit(out)
    return 0 if out["error"] is None else 2


def list_speakers(use_gpu: bool) -> int:
    try:
        eng, _ = start_engine(use_gpu)
        rows = style_table(eng.call("GET", "/speakers") or [])
    except Exception as e:  # noqa: BLE001
        emit({"error": str(e)})
        return 2
    finally:
        stop_engine()
    for n, s, i in rows:
        emit({"id": i, "name": n, "style": s, "speaker": f"{n}/{s}"})
    return 0


def dump_terms(path: str, use_gpu: bool) -> int:
    try:
        eng, info = start_engine(use_gpu)
        speakers = eng.call("GET", "/speakers") or []
        out = []
        for sp in speakers:
            uuid = sp.get("speaker_uuid")
            si = eng.call("GET", "/speaker_info", {"speaker_uuid": uuid, "resource_format": "url"}) if uuid else {}
            out.append({"name": sp.get("name"), "speaker_uuid": uuid, "version": sp.get("version"),
                        "styles": [{"id": s.get("id"), "name": s.get("name"), "type": s.get("type")} for s in sp.get("styles", [])],
                        "policy": (si or {}).get("policy")})
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"engineVersion": info["version"], "speakers": out}, f, ensure_ascii=False, indent=1)
        emit({"ok": True, "speakers": len(out), "path": path})
        return 0
    except Exception as e:  # noqa: BLE001
        emit({"error": str(e)})
        return 2
    finally:
        stop_engine()


def read_jobs(path: str) -> list[dict]:
    jobs: list[dict] = []
    with open(path, encoding="utf-8") as f:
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


def check_job(j: dict, i: int) -> dict | None:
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
        return {"id": jid, "error": f"unsupported: language {lang!r} (VOICEVOX speaks Japanese only)"}
    ud = j.get("userDict")
    if ud is not None:
        if not isinstance(ud, list) or not all(isinstance(w, dict) and w.get("surface") and w.get("pronunciation") for w in ud):
            return {"id": jid, "error": "`userDict` must be a list of {surface, pronunciation, accentType?}"}
    qp = j.get("queryParams")
    if qp is not None:
        if not isinstance(qp, dict):
            return {"id": jid, "error": "`queryParams` must be an object"}
        for k, v in qp.items():
            if k not in QUERY_BOUNDS:
                return {"id": jid, "error": f"`queryParams.{k}` is not one of {sorted(QUERY_BOUNDS)}"}
            lo, hi = QUERY_BOUNDS[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not (lo <= float(v) <= hi):
                return {"id": jid, "error": f"`queryParams.{k}` must be a number in [{lo}, {hi}]"}
    return None


class DictGuard:
    """The engine keeps its user dictionary in the real profile (see PROFILE_DICT). Use it only when it
    holds no words, and put the file back exactly as found when the run ends."""

    def __init__(self) -> None:
        self.checked = False
        self.usable = False
        self.reason = ""
        self.original: bytes | None = None

    def check(self) -> bool:
        if self.checked:
            return self.usable
        self.checked = True
        try:
            if not os.environ.get("LOCALAPPDATA"):
                self.reason = "LOCALAPPDATA is not set"
            elif not os.path.exists(PROFILE_DICT):
                self.original, self.usable = None, True
            else:
                with open(PROFILE_DICT, "rb") as f:
                    self.original = f.read()
                words = json.loads(self.original.decode("utf-8") or "{}")
                if isinstance(words, dict) and not words:
                    self.usable = True
                else:
                    self.reason = f"{PROFILE_DICT} already holds a user dictionary; not touching it"
        except Exception as e:  # noqa: BLE001
            self.reason = f"cannot inspect {PROFILE_DICT}: {e}"
        return self.usable

    def restore(self) -> None:
        if not (self.checked and self.usable):
            return
        try:
            if self.original is None:
                if os.path.exists(PROFILE_DICT):
                    os.remove(PROFILE_DICT)
            else:
                with open(PROFILE_DICT, "wb") as f:
                    f.write(self.original)
        except OSError as e:
            log(f"could not restore {PROFILE_DICT}: {e}")


GUARD = DictGuard()


def add_words(eng: Engine, words: list[dict]) -> list[str]:
    uuids = []
    for w in words:
        params = {"surface": str(w["surface"]), "pronunciation": str(w["pronunciation"]),
                  "accent_type": int(w.get("accentType", 0))}
        if w.get("wordType"):
            params["word_type"] = str(w["wordType"])
        params["priority"] = int(w["priority"]) if w.get("priority") is not None else 10  # 5 (the API default) loses to the system dictionary
        u = eng.call("POST", "/user_dict_word", params)
        uuids.append(str(u))
    return uuids


def remove_words(eng: Engine, uuids: list[str]) -> None:
    for u in uuids:
        try:
            eng.call("DELETE", "/user_dict_word/" + urllib.parse.quote(u, safe=""))
        except Exception as e:  # noqa: BLE001
            log(f"could not delete user dict word {u}: {e}")


def write_wav(path: str, data: bytes) -> tuple[int, float, int]:
    """Check the engine's WAV, write it as given; returns (rate, seconds, channels)."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    with wave.open(path, "rb") as w:
        rate, frames, ch, width = w.getframerate(), w.getnframes(), w.getnchannels(), w.getsampwidth()
    if rate <= 0 or frames <= 0 or width != 2:
        raise RuntimeError(f"unexpected WAV from the engine (rate {rate}, frames {frames}, width {width})")
    return rate, frames / rate, ch


def synth_job(eng: Engine, j: dict, rows: list, notes: list[str]) -> tuple[bytes, str]:
    text = j["text"]
    spec = j.get("speaker")
    if j.get("refAudio"):
        notes.append("refAudio ignored: VOICEVOX cannot clone, default female voice used")
        if spec is None:
            spec = "female"
    if j.get("instruct"):
        notes.append("instruct ignored: VOICEVOX has no free-text direction")
    res = resolve_speaker(spec, rows)
    if res is None:
        raise ValueError(f"unsupported: unknown speaker {spec!r} (see --list-speakers)")
    sid, label = res
    if j.get("kana"):
        base = eng.call("POST", "/audio_query", {"text": "あ", "speaker": sid})
        base["accent_phrases"] = eng.call("POST", "/accent_phrases", {"text": text, "speaker": sid, "is_kana": "true"})
        query = base
    else:
        query = eng.call("POST", "/audio_query", {"text": text, "speaker": sid})
    for k, v in (j.get("queryParams") or {}).items():  # validated in check_job
        query[k] = float(v)
    wav = eng.call("POST", "/synthesis", {"speaker": sid}, body=query, raw=True)
    return wav, label


def run_jobs(path: str, use_gpu: bool, seed: int) -> int:
    jobs = read_jobs(path)
    emit({"progress": 0.0, "status": "Starting VOICEVOX engine"})
    t0 = time.time()
    try:
        eng, info = start_engine(use_gpu)
        rows = style_table(eng.call("GET", "/speakers") or [])
        if not rows:
            raise RuntimeError("the engine reports no speakers")
        # Warm one style so that the first measured job does not include the model load.
        res = resolve_speaker("female", rows)
        if res:
            try:
                eng.call("POST", "/initialize_speaker", {"speaker": res[0]})
            except Exception as e:  # noqa: BLE001
                log(f"initialize_speaker: {e}")
    except Exception as e:  # noqa: BLE001
        emit({"error": f"cannot start the engine: {e}"})
        emit({"done": True, "ok": 0, "failed": len(jobs), "loadSeconds": round(time.time() - t0, 2)})
        return 2
    load = round(time.time() - t0, 2)
    log(f"engine {info['version']} on port {info['port']} up in {info['startSeconds']}s (gpu={use_gpu})")
    ok = failed = 0
    try:
        for i, j in enumerate(jobs):
            emit({"progress": 0.05 + 0.95 * i / max(len(jobs), 1), "status": f"Synthesising {i + 1}/{len(jobs)}"})
            bad = check_job(j, i)
            if bad:
                emit(bad)
                failed += 1
                continue
            jid = str(j.get("id", i))
            uuids: list[str] = []
            notes: list[str] = []
            try:
                t1 = time.time()
                if j.get("userDict"):
                    if not GUARD.check():
                        raise ValueError("unsupported: userDict not applied, " + GUARD.reason)
                    uuids = add_words(eng, j["userDict"])
                wav, label = synth_job(eng, j, rows, notes)
                elapsed = time.time() - t1
                rate, secs, ch = write_wav(j["out"], wav)
                r = {"id": jid, "out": os.path.abspath(j["out"]), "sampleRate": rate, "seconds": round(secs, 3),
                     "ok": True, "elapsed": round(elapsed, 3), "speaker": label}
                if ch != 1:
                    r["note"] = f"{ch} channels from the engine"
                if notes:
                    r["note"] = "; ".join(notes)
                    for n in notes:
                        emit({"progress": 0.05 + 0.95 * (i + 1) / max(len(jobs), 1), "status": f"{jid}: {n}"})
                emit(r)
                ok += 1
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                emit({"id": jid, "error": msg if msg.startswith("unsupported") else f"{type(e).__name__}: {msg}"})
                failed += 1
            finally:
                if uuids:
                    remove_words(eng, uuids)
    finally:
        stop_engine()
        GUARD.restore()
    emit({"done": True, "ok": ok, "failed": failed, "loadSeconds": load})
    return 0 if failed == 0 else 1


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # JSON Lines are UTF-8, not the console code page
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description="VOICEVOX ENGINE wrapper (tts_bench)")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--list-speakers", action="store_true")
    ap.add_argument("--dump-terms", metavar="PATH")
    ap.add_argument("--jobs")
    ap.add_argument("--seed", type=int, default=1, help="accepted for the protocol; synthesis is deterministic")
    ap.add_argument("--device", default="cuda:0", help="cpu, or cuda:N for the GPU if this install has a GPU build")
    ap.add_argument("--language", default="Japanese")
    a = ap.parse_args()
    if a.probe:
        return probe()
    meta = read_meta()
    gpu_build = meta.get("build") in ("directml", "nvidia")
    use_gpu = gpu_build and not a.device.lower().startswith("cpu")
    if a.list_speakers:
        return list_speakers(use_gpu)
    if a.dump_terms:
        return dump_terms(a.dump_terms, use_gpu)
    if not a.jobs:
        ap.error("--jobs, --probe, --list-speakers or --dump-terms")
    return run_jobs(a.jobs, use_gpu, a.seed)


if __name__ == "__main__":
    sys.exit(main())
