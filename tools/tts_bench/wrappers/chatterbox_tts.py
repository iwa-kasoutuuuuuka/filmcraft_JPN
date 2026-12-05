#!/usr/bin/env python3
"""tts_bench wrapper for Chatterbox Multilingual (Resemble AI, MIT), JSON Lines protocol.

Same protocol as tools/qwen3-tts/filmcraft_tts.py (see tools/tts_bench/CONTRACT.md):

    python chatterbox_tts.py --probe
    python chatterbox_tts.py --jobs jobs.jsonl [--seed 1] [--device cuda:0]

Job: {"id", "text", "out", "refAudio"?, "refText"?, "language"?, "exaggeration"?, "cfgWeight"?, ...}
Japanese is language_id "ja". The text is passed unchanged to the upstream `generate()`; the
engine's own front end (punc_norm, then pykakasi kanji-to-hiragana for "ja") does the rest.
`refText` is not used by the model (zero-shot cloning from audio only). The upstream watermark
(Resemble PerTh) is left on.

Options (upstream defaults): --exaggeration 0.5, --cfg-weight 0.5, --temperature 0.8,
--repetition-penalty 1.2, --min-p 0.05, --top-p 1.0, --t3-model v3 (v2 is upstream's default
checkpoint name, v3 is the newest official multilingual one). Each can be overridden per job
with the camelCase key (exaggeration, cfgWeight, temperature, repetitionPenalty, minP, topP).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

# stdout is reserved for protocol lines: keep the real handle, send everything else to stderr.
_REAL_STDOUT = sys.stdout
sys.stdout = sys.stderr

ROOT = "G:/Gtemp/tts_bench"
os.environ.setdefault("HF_HOME", f"{ROOT}/hf")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TQDM_DISABLE", "1")
os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

REPO_DIR = f"{ROOT}/engines/chatterbox/repo"
MODEL_DIR = f"{ROOT}/models/chatterbox"
HF_REPO = "ResembleAI/chatterbox"
MAX_TEXT_CHARS = 1000
MAX_JOBS = 5000
SAMPLE_RATE = 24000
LANGS = ["ar", "da", "de", "el", "en", "es", "fi", "fr", "he", "hi", "it", "ja", "ko", "ms", "nl", "no", "pl", "pt", "ru", "sv", "sw", "tr", "zh"]
T3_FILES = {"v2": "t3_mtl23ls_v2.safetensors", "v3": "t3_mtl23ls_v3.safetensors"}
# per-job key -> (generate() kwarg, option attribute)
TUNABLE = {"exaggeration": "exaggeration", "cfgWeight": "cfg_weight", "temperature": "temperature",
           "repetitionPenalty": "repetition_penalty", "minP": "min_p", "topP": "top_p"}


def emit(obj: dict) -> None:
    _REAL_STDOUT.write(json.dumps(obj, ensure_ascii=False) + "\n")
    _REAL_STDOUT.flush()


def where(e: BaseException) -> str:
    import traceback

    frames = traceback.extract_tb(e.__traceback__)
    if not frames:
        return "?"
    f = frames[-1]
    return f"{os.path.basename(f.filename)}:{f.lineno} in {f.name}"


def git_commit() -> str | None:
    try:
        r = subprocess.run(["git", "-C", REPO_DIR, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def probe() -> int:
    out: dict = {"engine": "chatterbox", "version": None, "commit": git_commit(), "torch": None, "cuda": False,
                 "gpu": None, "sampleRate": SAMPLE_RATE, "error": None,
                 "capabilities": {"clone": True, "presets": [], "design": False, "instruct": False, "accentControl": True,
                                  "frontEnd": "dictionary", "languages": ["ja"], "watermark": "PerTh"}}
    try:
        import torch

        out["torch"] = torch.__version__
        out["cuda"] = bool(torch.cuda.is_available())
        if out["cuda"]:
            out["gpu"] = torch.cuda.get_device_name(0)
        else:
            out["error"] = "torch cannot see a CUDA device"
    except Exception as e:  # noqa: BLE001
        out["error"] = f"torch is not usable: {e}"
    try:
        from importlib import metadata

        out["version"] = metadata.version("chatterbox-tts")
        from chatterbox.mtl_tts import ChatterboxMultilingualTTS  # noqa: F401
    except Exception as e:  # noqa: BLE001
        out["error"] = (out["error"] + "; " if out["error"] else "") + f"chatterbox is not usable: {e}"
    emit(out)
    return 0 if out["error"] is None else 2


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


def check_job(j: dict, i: int, a) -> tuple[dict | None, dict | None]:
    """Returns (normalised job, None) or (None, error object)."""
    jid = str(j.get("id", i))
    text, out = j.get("text"), j.get("out")
    if not isinstance(text, str) or not text.strip():
        return None, {"id": jid, "error": "`text` is required"}
    if len(text) > MAX_TEXT_CHARS:
        return None, {"id": jid, "error": f"`text` is longer than {MAX_TEXT_CHARS} characters"}
    if not isinstance(out, str) or not out:
        return None, {"id": jid, "error": "`out` (the WAV path to write) is required"}
    ref = j.get("refAudio")
    if ref is not None and (not isinstance(ref, str) or not os.path.isfile(ref)):
        return None, {"id": jid, "error": f"`refAudio` is not a file: {ref}"}
    if j.get("speaker"):
        return None, {"id": jid, "error": "unsupported: no preset speakers (clone with refAudio, or omit for the bundled default voice)"}
    if j.get("instruct"):
        return None, {"id": jid, "error": "unsupported: no free-text instruct (use exaggeration / cfgWeight)"}
    lang = j.get("language") or a.language
    lid = {"japanese": "ja", "english": "en", "chinese": "zh", "korean": "ko"}.get(str(lang).lower(), str(lang).lower())
    if lid not in LANGS:
        return None, {"id": jid, "error": f"unsupported: language {lang}"}
    opts = {}
    for key, attr in TUNABLE.items():
        v = j.get(key, getattr(a, attr))
        try:
            opts[attr] = float(v)
        except (TypeError, ValueError):
            return None, {"id": jid, "error": f"`{key}` must be a number"}
    return {"id": jid, "text": text, "out": out, "ref": ref, "lid": lid, "opts": opts}, None


def load_model(a):
    import torch
    from huggingface_hub import snapshot_download

    from chatterbox.mtl_tts import ChatterboxMultilingualTTS

    t3_file = T3_FILES.get(a.t3_model, a.t3_model)
    patterns = ["ve.pt", t3_file, "s3gen.pt", "grapheme_mtl_merged_expanded_v1.json", "conds.pt", "Cangjie5_TC.json"]
    try:
        ckpt = snapshot_download(repo_id=HF_REPO, repo_type="model", revision=a.revision, local_dir=MODEL_DIR, allow_patterns=patterns)
    except Exception as e:  # noqa: BLE001  offline: use the files already downloaded
        if not all(os.path.isfile(f"{MODEL_DIR}/{n}") for n in patterns[:5]):
            raise
        print(f"snapshot_download failed ({type(e).__name__}); using the local copy", file=sys.stderr)
        ckpt = MODEL_DIR
    model = ChatterboxMultilingualTTS.from_local(ckpt, a.device, t3_model=t3_file)
    return model, torch


def run_jobs(jobs: list[dict], a) -> int:
    import numpy as np
    import soundfile as sf

    emit({"progress": 0.0, "status": f"Loading Chatterbox Multilingual ({a.t3_model})"})
    t0 = time.time()
    try:
        model, torch = load_model(a)
    except Exception as e:  # noqa: BLE001
        msg = f"model load failed: {type(e).__name__}: {e} (at {where(e)})"
        for i, j in enumerate(jobs):
            emit({"id": str(j.get("id", i)), "error": msg})
        emit({"done": True, "ok": 0, "failed": len(jobs), "loadSeconds": round(time.time() - t0, 2)})
        return 1
    load_s = time.time() - t0
    emit({"progress": 0.05, "status": f"loaded on {a.device} in {load_s:.1f} s"})
    ok = failed = 0
    total = max(len(jobs), 1)
    for i, j0 in enumerate(jobs):
        j, err = check_job(j0, i, a)
        if err:
            emit(err)
            failed += 1
            continue
        emit({"progress": 0.05 + 0.95 * i / total, "status": f"Synthesising {i + 1}/{len(jobs)}"})
        try:
            torch.manual_seed(a.seed)
            if torch.cuda.is_available():
                torch.cuda.manual_seed_all(a.seed)
            t1 = time.time()
            wav = model.generate(j["text"], language_id=j["lid"], audio_prompt_path=j["ref"], **j["opts"])
            if torch.cuda.is_available():
                torch.cuda.synchronize()
            elapsed = time.time() - t1
            arr = wav.squeeze().detach().cpu().numpy().astype(np.float32)
            os.makedirs(os.path.dirname(os.path.abspath(j["out"])) or ".", exist_ok=True)
            sf.write(j["out"], arr, model.sr, subtype="PCM_16")
            emit({"id": j["id"], "out": os.path.abspath(j["out"]), "sampleRate": int(model.sr),
                  "seconds": len(arr) / float(model.sr), "ok": True, "elapsed": round(elapsed, 3)})
            ok += 1
        except Exception as e:  # noqa: BLE001
            emit({"id": j["id"], "error": f"{type(e).__name__}: {e} (at {where(e)})"})
            failed += 1
    emit({"done": True, "ok": ok, "failed": failed, "loadSeconds": round(load_s, 2)})
    return 0 if failed == 0 else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--jobs")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--language", default="ja", help="default language_id (default ja)")
    ap.add_argument("--t3-model", default="v3", help="v3 (default here) | v2 | a .safetensors name in the repo")
    ap.add_argument("--revision", default="5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18", help="Hugging Face revision of ResembleAI/chatterbox")
    ap.add_argument("--exaggeration", type=float, default=0.5)
    ap.add_argument("--cfg-weight", type=float, default=0.5, help="upstream default 0.5; model card suggests 0 against accent carry-over")
    ap.add_argument("--temperature", type=float, default=0.8)
    ap.add_argument("--repetition-penalty", type=float, default=1.2)
    ap.add_argument("--min-p", type=float, default=0.05)
    ap.add_argument("--top-p", type=float, default=1.0)
    a = ap.parse_args(argv)
    for stream in (sys.stderr, _REAL_STDOUT):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    if a.probe:
        return probe()
    if not a.jobs:
        ap.error("pass --probe or --jobs")
    jobs = read_jobs(a.jobs)
    if not jobs:
        emit({"done": True, "ok": 0, "failed": 0, "loadSeconds": 0})
        return 0
    return run_jobs(jobs, a)


if __name__ == "__main__":
    sys.exit(main())
