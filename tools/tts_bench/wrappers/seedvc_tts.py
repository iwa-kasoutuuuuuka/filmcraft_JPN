#!/usr/bin/env python3
r"""tts_bench wrapper for Seed-VC (zero-shot voice conversion), JSON Lines protocol.

EXTERNAL TEST TOOL ONLY. Seed-VC is GPL-3.0; it is imported from its own clone under
G:\Gtemp\tts_bench\engines\seedvc\repo and never copied into the FilmCraft repository.
Run with the engine venv Python (see engines/seedvc.json). This file is our own code.

    python seedvc_tts.py --probe
    python seedvc_tts.py --jobs jobs.jsonl [--device cuda:0] [--seed 1]

This is a voice CONVERTER, not a TTS: there is no `text`. Job fields:
  id, out                       as in CONTRACT.md
  source        wav to convert (e.g. a VOICEVOX output)              required
  refAudio      wav with the target voice (alias: target)            required
  diffusionSteps  int, default 25
  f0Condition     bool, default false (true = the 44.1 kHz singing model, F0 conditioned)
  lengthAdjust    float, default 1.0
  cfgRate         float, default 0.7
  autoF0Adjust    bool, default false (only with f0Condition)
  pitchShift      int semitones, default 0
  subtype         PCM_16 (default) | PCM_24 | FLOAT, the WAV sample format
Result line adds: sourceSeconds, rtf (elapsed / seconds of output), f0Condition.
The GPU lock (CONTRACT.md) is the caller's job.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import wave

ENGINE_NAME = "seedvc"
REPO = os.environ.get("SEEDVC_REPO", r"G:\Gtemp\tts_bench\engines\seedvc\repo")
MAX_JOBS = 2000
MAX_SECONDS = 600.0


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def log(msg: str) -> None:
    sys.stderr.write(str(msg) + "\n")
    sys.stderr.flush()


def _ffmpeg_candidates() -> list:
    """Known install places on this PC (checked in order, after PATH)."""
    import glob
    pats = []
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        pats.append(os.path.join(local, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "ffmpeg-*", "bin", "ffmpeg.exe"))
        pats.append(os.path.join(local, "Microsoft", "WinGet", "Links", "ffmpeg.exe"))
    pats += [r"C:fmpeginfmpeg.exe", r"C:\Program Filesfmpeginfmpeg.exe",
             r"E:fmpeginfmpeg.exe", r"G:\Gtempfmpeginfmpeg.exe"]
    found = []
    for pat in pats:
        found += sorted(glob.glob(pat), reverse=True)
    return found


def find_ffmpeg(candidates=None):
    """Directory holding ffmpeg: shutil.which first, then known places. None when not found."""
    import shutil
    w = shutil.which("ffmpeg")
    if w:
        return os.path.dirname(w)
    for c in (candidates if candidates is not None else _ffmpeg_candidates()):
        if os.path.isfile(c):
            return os.path.dirname(c)
    return None


def ensure_ffmpeg_on_path(candidates=None):
    """Prepend ffmpeg's directory to PATH of THIS process only (children inherit it). Never touches
    the user or system environment. Returns the directory or None."""
    import shutil
    if shutil.which("ffmpeg"):
        return os.path.dirname(shutil.which("ffmpeg"))
    d = find_ffmpeg(candidates)
    if d:
        os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
    return d


def setup_env() -> None:
    ensure_ffmpeg_on_path()
    os.environ.setdefault("HF_HOME", r"G:\Gtemp\tts_bench\hf")
    os.environ.setdefault("PYTHONUTF8", "1")
    os.chdir(REPO)  # hf_utils caches into ./checkpoints (inside the engine folder)
    if REPO not in sys.path:
        sys.path.insert(0, REPO)


def git_commit() -> str | None:
    try:
        import subprocess
        return subprocess.run(["git", "-C", REPO, "rev-parse", "HEAD"], capture_output=True, text=True,
                              timeout=10).stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def probe() -> int:
    out = {"engine": ENGINE_NAME, "version": "v1 (archived 2025-11-21)", "commit": git_commit(), "torch": None,
           "cuda": False, "gpu": None, "sampleRate": 22050,
           "capabilities": {"kind": "voice-conversion", "clone": True, "presets": [], "design": False,
                            "instruct": False, "accentControl": False, "frontEnd": "none (audio in)",
                            "languages": ["any"], "f0Condition": True, "sampleRates": {"f0Off": 22050, "f0On": 44100}},
           "error": None}
    try:
        import torch
        out["torch"] = torch.__version__
        out["cuda"] = bool(torch.cuda.is_available())
        if out["cuda"]:
            out["gpu"] = torch.cuda.get_device_name(0)
        if not os.path.isdir(REPO):
            out["error"] = f"repo not found: {REPO}"
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    emit(out)
    return 0 if out["error"] is None else 2


def wav_seconds(path: str) -> float:
    import soundfile as sf
    info = sf.info(path)
    return float(info.frames) / float(info.samplerate) if info.samplerate else 0.0


def as_bool(v, default=False) -> bool:
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def run_jobs(path: str, device: str, seed: int) -> int:
    t_load = time.time()
    try:
        with open(path, encoding="utf-8") as f:
            jobs = [json.loads(l) for l in f if l.strip()][:MAX_JOBS]
    except Exception as e:  # noqa: BLE001
        emit({"done": True, "ok": 0, "failed": 0, "error": f"cannot read jobs: {e}"})
        return 2
    setup_env()
    emit({"progress": 0.0, "status": "loading models"})
    try:
        import random
        import numpy as np
        import torch
        import soundfile as sf
        random.seed(seed)
        np.random.seed(seed)
        torch.manual_seed(seed)
        from seed_vc_wrapper import SeedVCWrapper
        vc = SeedVCWrapper(device=torch.device(device))
    except Exception as e:  # noqa: BLE001
        emit({"done": True, "ok": 0, "failed": len(jobs), "error": f"load failed: {e}"})
        return 2
    load_s = time.time() - t_load
    ok = failed = 0
    for i, job in enumerate(jobs):
        jid = str(job.get("id", i)) if isinstance(job, dict) else str(i)
        try:
            if not isinstance(job, dict):
                raise ValueError("job is not an object")
            src = job.get("source")
            ref = job.get("refAudio") or job.get("target")
            out = job.get("out")
            if not src or not os.path.isfile(src):
                raise ValueError(f"unsupported: source wav missing: {src}")
            if not ref or not os.path.isfile(ref):
                raise ValueError(f"unsupported: refAudio missing: {ref}")
            if not out:
                raise ValueError("no out path")
            if wav_seconds(src) > MAX_SECONDS:
                raise ValueError("source too long")
            f0 = as_bool(job.get("f0Condition"))
            steps = max(1, min(200, int(job.get("diffusionSteps", 25))))
            sr = 44100 if f0 else 22050
            if device.startswith("cuda"):
                torch.cuda.synchronize()
            t0 = time.time()
            gen = vc.convert_voice(
                source=src, target=ref, diffusion_steps=steps,
                length_adjust=float(job.get("lengthAdjust", 1.0)),
                inference_cfg_rate=float(job.get("cfgRate", 0.7)),
                f0_condition=f0, auto_f0_adjust=as_bool(job.get("autoF0Adjust")),
                pitch_shift=int(job.get("pitchShift", 0)), stream_output=True)
            audio = None
            for _mp3, full in gen:  # stream: the last chunk carries (sr, full audio); earlier ones None
                if full is not None:
                    audio = full
            if audio is not None and isinstance(audio, tuple):
                sr = int(audio[0])
                audio = audio[1]
            if audio is None or len(audio) == 0:
                raise RuntimeError("no audio produced")
            if device.startswith("cuda"):
                torch.cuda.synchronize()
            elapsed = time.time() - t0
            audio = np.asarray(audio, dtype=np.float32)
            if audio.ndim > 1:
                audio = audio.mean(axis=0 if audio.shape[0] < audio.shape[-1] else 1)
            audio = np.nan_to_num(audio)
            os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
            sub = job.get("subtype") if job.get("subtype") in ("PCM_16", "PCM_24", "FLOAT") else "PCM_16"
            sf.write(out, audio, sr, subtype=sub)
            secs = len(audio) / sr
            ok += 1
            emit({"id": jid, "out": out, "sampleRate": sr, "seconds": round(secs, 3), "ok": True,
                  "elapsed": round(elapsed, 3), "rtf": round(elapsed / secs, 3) if secs else None,
                  "f0Condition": f0, "diffusionSteps": steps,
                  "vramPeakGb": round(torch.cuda.max_memory_allocated() / 2**30, 2) if device.startswith("cuda") else None})
        except Exception as e:  # noqa: BLE001
            failed += 1
            emit({"id": jid, "error": str(e)})
        emit({"progress": round((i + 1) / max(1, len(jobs)), 3), "status": f"{i + 1}/{len(jobs)}"})
    emit({"done": True, "ok": ok, "failed": failed, "loadSeconds": round(load_s, 2)})
    return 0 if failed == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Seed-VC voice conversion wrapper (tts_bench)")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--jobs")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--device", default="cuda:0")
    a = ap.parse_args()
    if a.probe:
        return probe()
    if a.jobs:
        return run_jobs(a.jobs, a.device, a.seed)
    ap.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
