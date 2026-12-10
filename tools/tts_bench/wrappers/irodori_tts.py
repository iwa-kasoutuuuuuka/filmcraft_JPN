#!/usr/bin/env python3
"""tts_bench wrapper for Irodori-TTS (Aratako/Irodori-TTS, MIT code; v4.1-Small weights, MIT).

Same JSON Lines protocol as tools/qwen3-tts/filmcraft_tts.py; see tools/tts_bench/CONTRACT.md.
Run it with the engine's own venv Python (G:/Gtemp/tts_bench/engines/irodori/.venv).

    python irodori_tts.py --probe
    python irodori_tts.py --jobs jobs.jsonl [--variant small|mf] [--seed 1] [--device cuda:0]

Job mapping: refAudio -> zero-shot clone (refText is not used: the model takes no transcript);
instruct -> caption (voice design / style; combined with refAudio it is style-controlled cloning);
neither refAudio nor speaker -> no reference, the model invents a voice from the seed.
speaker -> "unsupported" (the model has no preset voices). Text goes to the engine as written; its
own front end (Unicode NFKC and a small replace table, then a SentencePiece-style tokenizer) runs.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TQDM_DISABLE", "1")
os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("HF_HOME", "G:/Gtemp/tts_bench/hf")

# The real stdout is kept for the protocol; anything a library prints goes to stderr.
_OUT = sys.stdout
sys.stdout = sys.stderr

ENGINE = "irodori"
REPO_DIR = os.environ.get("IRODORI_REPO", "G:/Gtemp/tts_bench/engines/irodori/repo")
VARIANTS = {
    "small": {"hf": "Aratako/Irodori-TTS-v4.1-Small", "title": "Irodori-TTS v4.1-Small (MIT)"},
    "mf": {"hf": "Aratako/Irodori-TTS-v4.1-Small-MF", "title": "Irodori-TTS v4.1-Small-MF (MIT, 4-step MeanFlow)"},
}
MAX_TEXT_CHARS = 4000
MAX_JOBS = 2000


def emit(obj: dict) -> None:
    _OUT.write(json.dumps(obj, ensure_ascii=False) + "\n")
    _OUT.flush()


def err(msg: str) -> None:
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


def where(e: BaseException) -> str:
    import traceback

    frames = traceback.extract_tb(e.__traceback__)
    if not frames:
        return "?"
    f = frames[-1]
    return f"{os.path.basename(f.filename)}:{f.lineno} in {f.name}"


def git_commit() -> str:
    try:
        import subprocess

        return subprocess.run(
            ["git", "-C", REPO_DIR, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10
        ).stdout.strip()
    except Exception:
        return ""


def probe(variant: str) -> int:
    info = {"engine": ENGINE, "variant": variant, "version": "", "commit": git_commit(), "torch": "",
            "cuda": False, "gpu": "", "sampleRate": 48000, "capabilities": {}, "error": ""}
    try:
        if REPO_DIR not in sys.path:
            sys.path.insert(0, REPO_DIR)
        import torch

        info["torch"] = torch.__version__
        info["cuda"] = bool(torch.cuda.is_available())
        if info["cuda"]:
            info["gpu"] = torch.cuda.get_device_name(0)
        import irodori_tts  # noqa: F401
        import dacvae  # noqa: F401
        import importlib.metadata as md

        info["version"] = VARIANTS[variant]["hf"]
        try:
            info["silentcipherInstalled"] = bool(md.version("silentcipher"))
        except Exception:
            info["silentcipherInstalled"] = False
        info["capabilities"] = {"clone": True, "presets": [], "design": True, "instruct": True,
                                "accentControl": False, "frontEnd": "model", "languages": ["ja"]}
        if not info["cuda"]:
            info["error"] = "torch cannot see a CUDA device"
    except Exception as e:  # noqa: BLE001
        info["error"] = f"{type(e).__name__}: {e} ({where(e)})"
    emit(info)
    return 0 if not info["error"] else 1


def read_jobs(path: str) -> list[dict]:
    jobs = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                jobs.append(json.loads(line))
            if len(jobs) >= MAX_JOBS:
                break
    return jobs


def write_wav(path: str, audio, sample_rate: int) -> float:
    import numpy as np
    import soundfile as sf

    a = audio.detach().float().cpu().numpy() if hasattr(audio, "detach") else np.asarray(audio, dtype="float32")
    a = np.squeeze(a)
    if a.ndim > 1:  # (channels, samples) -> mono
        a = a.mean(axis=0)
    a = np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0)
    a = np.clip(a, -1.0, 1.0)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    sf.write(path, a, int(sample_rate), subtype="PCM_16", format="WAV")
    return float(len(a)) / float(sample_rate)


def run(args) -> int:
    if REPO_DIR not in sys.path:
        sys.path.insert(0, REPO_DIR)
    jobs = read_jobs(args.jobs)
    emit({"progress": 0.0, "status": "Loading model"})
    t0 = time.time()
    try:
        import torch
        from irodori_tts.inference_runtime import (
            InferenceRuntime, RuntimeKey, SamplingRequest, download_hf_checkpoint, resolve_cfg_scales)

        ckpt = download_hf_checkpoint(VARIANTS[args.variant]["hf"])
        runtime = InferenceRuntime.from_key(RuntimeKey(
            checkpoint=ckpt, model_device=args.device, codec_device=args.device))
        if torch.cuda.is_available():
            torch.cuda.synchronize()
    except Exception as e:  # noqa: BLE001
        err(f"load failed: {type(e).__name__}: {e} ({where(e)})")
        for j in jobs:
            emit({"id": j.get("id", ""), "error": f"model load failed: {type(e).__name__}: {e} ({where(e)})"})
        emit({"done": True, "ok": 0, "failed": len(jobs), "loadSeconds": round(time.time() - t0, 2)})
        return 0
    load_seconds = round(time.time() - t0, 2)
    ok = failed = 0
    cap = runtime.model_cfg.use_caption_condition
    for i, j in enumerate(jobs):
        jid = j.get("id", "")
        emit({"progress": 0.05 + 0.95 * i / max(len(jobs), 1), "status": f"Synthesising {i + 1}/{len(jobs)}"})
        try:
            text = j.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("empty text")
            if len(text) > MAX_TEXT_CHARS:
                raise ValueError(f"text longer than {MAX_TEXT_CHARS} characters")
            out = j.get("out")
            if not out:
                raise ValueError("no out path")
            if j.get("speaker") and not j.get("refAudio"):
                emit({"id": jid, "error": "unsupported: Irodori-TTS has no preset speakers (use refAudio, or nothing for a seed-random voice)"})
                failed += 1
                continue
            ref = j.get("refAudio")
            caption = j.get("instruct") or None
            if caption and not cap:
                emit({"id": jid, "error": "unsupported: this checkpoint has no caption encoder"})
                failed += 1
                continue
            if ref and not os.path.isfile(ref):
                raise FileNotFoundError(f"refAudio not found: {ref}")
            use_spk = bool(runtime.model_cfg.use_speaker_condition_resolved and ref)
            cfg_t, cfg_c, cfg_s, _ = resolve_cfg_scales(
                cfg_guidance_mode="independent", cfg_scale_text=3.0, cfg_scale_caption=3.0,
                cfg_scale_speaker=5.0, cfg_scale=None,
                use_caption_condition=bool(cap and caption), use_speaker_condition=use_spk)
            req = SamplingRequest(
                text=text, caption=caption, ref_wav=ref if ref else None, no_ref=not ref,
                cfg_scale_text=cfg_t, cfg_scale_caption=cfg_c, cfg_scale_speaker=cfg_s,
                seed=int(args.seed))
            if torch.cuda.is_available():
                torch.cuda.reset_peak_memory_stats()
            t1 = time.time()
            res = runtime.synthesize(req)
            if torch.cuda.is_available():
                torch.cuda.synchronize()
            elapsed = time.time() - t1
            secs = write_wav(out, res.audio, res.sample_rate)
            if torch.cuda.is_available():
                err(f"[{jid}] torch peak alloc {torch.cuda.max_memory_allocated() / 1e9:.2f} GB")
            emit({"id": jid, "out": os.path.abspath(out), "sampleRate": int(res.sample_rate),
                  "seconds": round(secs, 3), "ok": True, "elapsed": round(elapsed, 3)})
            ok += 1
        except Exception as e:  # noqa: BLE001
            err(f"job {jid} failed: {type(e).__name__}: {e} ({where(e)})")
            emit({"id": jid, "error": f"{type(e).__name__}: {e} ({where(e)})"})
            failed += 1
    emit({"done": True, "ok": ok, "failed": failed, "loadSeconds": load_seconds})
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--jobs")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--variant", choices=sorted(VARIANTS), default="small")
    ap.add_argument("--list-speakers", action="store_true")
    a = ap.parse_args()
    if a.list_speakers:
        emit({"speakers": []})
        return 0
    if a.probe:
        return probe(a.variant)
    if not a.jobs:
        ap.error("--jobs or --probe")
    return run(a)


if __name__ == "__main__":
    sys.exit(main())
