#!/usr/bin/env python3
"""tts_bench wrapper for Qwen3-TTS: a thin adapter over tools/qwen3-tts/filmcraft_tts.py.

Run with the Qwen3-TTS venv's Python. The helper already speaks the FilmCraft JSON Lines protocol; this
file adds what tts_bench/CONTRACT.md asks on top of it, without touching the helper:

  --mode base | base-0.6b | custom | design   which of the three models answers (one engine per mode)
  --probe                                      engine / version / torch / cuda / gpu / capabilities, no model load
  --seed N                                     torch.manual_seed(N) once at the start (see below)
  --helper PATH                                use another copy of filmcraft_tts.py (e.g. the newer --batch one)
  elapsed / loadSeconds                        added to the result lines and to the final line

Modes and jobs:
  base       needs refAudio (+ refText); a job without refAudio -> "unsupported"
  base-0.6b  same, with Qwen/Qwen3-TTS-12Hz-0.6B-Base (downloaded on first use into HF_HOME)
  custom     preset voice by `speaker` (default Ono_Anna), optional `instruct`; refAudio -> "unsupported"
  design     the voice is described by `design` (or `instruct`) text; refAudio -> "unsupported"

Seeds: the helper has no seed option and samples with torch's global random state. This wrapper seeds that state
once before the first job, so the same job file run in the same order gives the same audio on the same machine,
but a line is not reproducible on its own, and a different order or a different batch size changes it. Per-job
seeds are not controllable (the helper is not patched).

Timing: `elapsed` is the wall time from the helper's "Synthesising i/n" message (or the previous result) to the
result, minus any model load that happened inside that interval. With the helper's --batch (several lines in one
call) it is the time since the previous result and is not a per-line cost.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import tempfile
import time

REAL_STDOUT = sys.stdout
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_HELPER = os.path.normpath(os.path.join(HERE, "..", "..", "qwen3-tts", "filmcraft_tts.py"))
SAMPLE_RATE = 24000
DEFAULT_DESIGN = "20代後半の女性、落ち着いた明るい声、はっきりと話す"
MODES = {
    "base": {"engine": "qwen3-base", "model": "Qwen/Qwen3-TTS-12Hz-1.7B-Base"},
    "base-0.6b": {"engine": "qwen3-base-0.6b", "model": "Qwen/Qwen3-TTS-12Hz-0.6B-Base"},
    "custom": {"engine": "qwen3-custom", "model": "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"},
    "design": {"engine": "qwen3-design", "model": "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign"},
}
LANGS = {"ja": "Japanese", "en": "English", "zh": "Chinese", "ko": "Korean"}


def emit(obj: dict) -> None:
    REAL_STDOUT.write(json.dumps(obj, ensure_ascii=False) + "\n")
    REAL_STDOUT.flush()


def capabilities(mode: str) -> dict:
    return {
        "clone": mode in ("base", "base-0.6b"),
        "presets": ["Ono_Anna"] if mode == "custom" else [],
        "design": mode == "design",
        "instruct": mode in ("custom", "design"),
        "accentControl": False,
        "frontEnd": "model",
        "languages": ["ja", "en", "zh", "ko"],
        "seedControl": "global-once",
    }


def probe(mode: str, helper_path: str) -> int:
    out: dict = {"engine": MODES[mode]["engine"], "model": MODES[mode]["model"], "helper": helper_path,
                 "python": sys.version.split()[0], "sampleRate": SAMPLE_RATE, "capabilities": capabilities(mode),
                 "error": None, "commit": None}
    errs = []
    try:
        import torch

        out["torch"] = torch.__version__
        out["cuda"] = bool(torch.cuda.is_available())
        out["gpu"] = torch.cuda.get_device_name(0) if out["cuda"] else None
    except Exception as e:  # noqa: BLE001
        out["torch"] = out["cuda"] = out["gpu"] = None
        errs.append(f"torch: {e}")
    try:
        from importlib import metadata

        out["version"] = metadata.version("qwen-tts")
        try:  # a pip install from git records the commit here
            direct = json.loads(metadata.distribution("qwen-tts").read_text("direct_url.json") or "{}")
            out["commit"] = (direct.get("vcs_info") or {}).get("commit_id")
        except Exception:  # noqa: BLE001
            pass
    except Exception as e:  # noqa: BLE001
        out["version"] = None
        errs.append(f"qwen-tts: {e}")
    if not os.path.isfile(helper_path):
        errs.append(f"helper not found: {helper_path}")
    out["error"] = "; ".join(errs) or None
    emit(out)
    return 0 if not errs else 2


def load_helper(path: str):
    spec = importlib.util.spec_from_file_location("filmcraft_tts_helper", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load helper {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read_jobs(path: str) -> list[dict]:
    jobs = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                j = json.loads(line)
            except json.JSONDecodeError as e:
                raise SystemExit(f"{path}:{n}: not JSON: {e}") from e
            if isinstance(j, dict):
                jobs.append(j)
    return jobs


def adapt(mode: str, jobs: list[dict]) -> tuple[list[dict], list[dict]]:
    """Jobs the mode can do (mapped to the helper's fields) and error objects for the rest."""
    good, bad = [], []
    for i, j in enumerate(jobs):
        jid = str(j.get("id", i))
        j = dict(j)
        j["id"] = jid
        lang = j.get("language")
        if isinstance(lang, str):
            j["language"] = LANGS.get(lang.lower(), lang)
        has_ref = bool(j.get("refAudio"))
        if mode in ("base", "base-0.6b"):
            if not has_ref:
                bad.append({"id": jid, "error": f"unsupported: {MODES[mode]['engine']} clones a voice and needs refAudio"})
                continue
            for k in ("speaker", "instruct", "design"):
                j.pop(k, None)
        elif mode == "custom":
            if has_ref:
                bad.append({"id": jid, "error": "unsupported: qwen3-custom has preset voices only (refAudio: use qwen3-base)"})
                continue
            j.pop("design", None)
        else:  # design
            if has_ref:
                bad.append({"id": jid, "error": "unsupported: qwen3-design makes a voice from a description (refAudio: use qwen3-base)"})
                continue
            j["design"] = j.get("design") or j.get("instruct") or DEFAULT_DESIGN
            j.pop("instruct", None)
            j.pop("speaker", None)
        good.append(j)
    return good, bad


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=sorted(MODES), required=True)
    ap.add_argument("--jobs")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--list-speakers", action="store_true")
    ap.add_argument("--helper", default=os.environ.get("QWEN3_TTS_HELPER", DEFAULT_HELPER))
    ap.add_argument("--batch", type=int, default=None, help="passed to the helper when it supports --batch")
    ap.add_argument("--model", help="override the model id / directory of this mode")
    a = ap.parse_args()
    mode = a.mode
    model_id = a.model or MODES[mode]["model"]
    if a.probe:
        return probe(mode, a.helper)

    sys.stdout = sys.stderr  # nothing but protocol lines on the real stdout
    try:
        helper = load_helper(a.helper)
    except Exception as e:  # noqa: BLE001
        emit({"done": True, "ok": 0, "failed": 0, "loadSeconds": 0, "error": f"helper: {e}"})
        return 2

    if a.list_speakers:
        if mode != "custom":
            emit({"speakers": [], "note": "only qwen3-custom has preset voices"})
            return 0
        helper.emit = emit
        return helper.main(["--list-speakers", "--custom-model", model_id, "--device", a.device])

    if not a.jobs:
        ap.error("pass --probe, --jobs or --list-speakers")
    jobs, bad = adapt(mode, read_jobs(a.jobs))
    for b in bad:
        emit(b)
    if not jobs:
        emit({"done": True, "ok": 0, "failed": len(bad), "loadSeconds": 0.0})
        return 1 if bad else 0

    try:
        import torch

        torch.manual_seed(a.seed)
        if torch.cuda.is_available():
            torch.cuda.manual_seed_all(a.seed)
    except Exception as e:  # noqa: BLE001
        print(f"seed not set: {e}", file=sys.stderr)

    state = {"load": 0.0, "load_in_job": 0.0, "t": time.time()}

    # Time the model load inside the helper (in memory only; the helper file is not changed).
    orig_get = helper.Models.get

    def timed_get(self, kind):
        fresh = kind not in self.loaded and kind not in self.failed
        t0 = time.time()
        try:
            return orig_get(self, kind)
        finally:
            if fresh:
                dt = time.time() - t0
                state["load"] += dt
                state["load_in_job"] += dt

    helper.Models.get = timed_get

    def wrapped_emit(obj: dict) -> None:
        now = time.time()
        if "id" in obj and obj.get("ok"):
            obj = dict(obj)
            obj["elapsed"] = round(max(now - state["t"] - state["load_in_job"], 0.0), 3)
            state["t"], state["load_in_job"] = now, 0.0
        elif "id" in obj:  # an error
            state["t"], state["load_in_job"] = now, 0.0
        elif obj.get("done"):
            obj = dict(obj)
            obj["failed"] = int(obj.get("failed", 0)) + len(bad)
            obj["loadSeconds"] = round(state["load"], 3)
        elif "status" in obj and str(obj["status"]).startswith("Synthesising"):
            state["t"], state["load_in_job"] = now, 0.0
        emit(obj)

    helper.emit = wrapped_emit

    tmp_root = "R:\\tts_bench" if os.path.isdir("R:\\") else None
    if tmp_root:
        os.makedirs(tmp_root, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".jsonl", prefix=f"{MODES[mode]['engine']}_", dir=tmp_root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for j in jobs:
                f.write(json.dumps(j, ensure_ascii=False) + "\n")
        argv = ["--jobs", tmp, "--device", a.device, "--language", "Japanese"]
        if mode in ("base", "base-0.6b"):
            argv += ["--model", model_id]
        elif mode == "custom":
            argv += ["--custom-model", model_id]
        else:
            argv += ["--design-model", model_id]
        if a.batch and a.batch > 1 and "--batch" in open(a.helper, encoding="utf-8").read():
            argv += ["--batch", str(a.batch)]
        return helper.main(argv)
    except SystemExit as e:
        wrapped_emit({"done": True, "ok": 0, "failed": len(jobs), "error": str(e.code)})
        return 2
    except Exception as e:  # noqa: BLE001
        wrapped_emit({"done": True, "ok": 0, "failed": len(jobs), "error": f"{type(e).__name__}: {e}"})
        return 2
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
