#!/usr/bin/env python3
"""tts_bench wrapper for GPT-SoVITS (zero-shot voice cloning, Japanese through the engine's own front end).

Same JSON Lines protocol as tools/qwen3-tts/filmcraft_tts.py (see tools/tts_bench/CONTRACT.md):

    python gpt_sovits_tts.py --probe
    python gpt_sovits_tts.py --jobs jobs.jsonl [--version v2ProPlus|v4|v2Pro|v2|v3] [--seed 1] [--device cuda:0]

Run it with the engine's own venv Python, with the repository as the working directory
(G:/Gtemp/tts_bench/engines/gpt-sovits/repo). Jobs: {"id","text","out","refAudio","refText","language"?}.
GPT-SoVITS has no preset voices, so a job without `refAudio` is reported as unsupported.
The reference must be 3 to 10 s long (the engine refuses anything else); by default such a job fails with a
clear message. `--trim-ref` (off by default) instead uses the first 9.5 s of a longer reference, cut at the
quietest point, and drops the refText (v2Pro/v2ProPlus then run without a prompt text; other versions fail).

Nothing but protocol lines goes to stdout: the engine's own prints are routed to stderr.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import time

ENGINE_ROOT = os.environ.get("GPT_SOVITS_ROOT", "G:/Gtemp/tts_bench/engines/gpt-sovits/repo")
DEFAULT_VERSION = "v2ProPlus"
VERSIONS = ("v2ProPlus", "v2Pro", "v4", "v3", "v2")
# Weights of each version, relative to the repository (all from huggingface.co/lj1995/GPT-SoVITS).
GPT_V3 = "GPT_SoVITS/pretrained_models/s1v3.ckpt"
WEIGHTS = {
    "v2ProPlus": (GPT_V3, "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth"),
    "v2Pro": (GPT_V3, "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2Pro.pth"),
    "v4": (GPT_V3, "GPT_SoVITS/pretrained_models/gsv-v4-pretrained/s2Gv4.pth"),
    "v3": (GPT_V3, "GPT_SoVITS/pretrained_models/s2Gv3.pth"),
    "v2": (
        "GPT_SoVITS/pretrained_models/gsv-v2final-pretrained/s1bert25hz-5kh-longer-epoch=12-step=369668.ckpt",
        "GPT_SoVITS/pretrained_models/gsv-v2final-pretrained/s2G2333k.pth",
    ),
}
NATIVE_RATE = {"v2ProPlus": 32000, "v2Pro": 32000, "v2": 32000, "v3": 24000, "v4": 48000}
MAX_TEXT_CHARS = 4000
MAX_JOBS = 2000
REF_MIN_S, REF_MAX_S = 3.0, 10.0
REAL_STDOUT = sys.stdout


def emit(obj: dict) -> None:
    REAL_STDOUT.write(json.dumps(obj, ensure_ascii=False) + "\n")
    REAL_STDOUT.flush()


def where(e: BaseException) -> str:
    import traceback

    frames = traceback.extract_tb(e.__traceback__)
    if not frames:
        return "?"
    f = frames[-1]
    return f"{os.path.basename(f.filename)}:{f.lineno} in {f.name}"


def git_commit() -> str | None:
    try:
        r = subprocess.run(["git", "-C", ENGINE_ROOT, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def probe(version: str) -> int:
    out: dict = {"engine": "gpt-sovits", "version": version, "commit": git_commit(), "sampleRate": NATIVE_RATE.get(version)}
    out["capabilities"] = {
        "clone": True, "presets": [], "design": False, "instruct": False, "accentControl": False,
        "frontEnd": "dictionary", "languages": ["ja"],
    }
    try:
        import torch

        out["torch"] = torch.__version__
        out["cuda"] = bool(torch.cuda.is_available())
        out["gpu"] = torch.cuda.get_device_name(0) if out["cuda"] else None
    except Exception as e:  # noqa: BLE001
        out["torch"] = None
        out["error"] = f"torch is not importable: {e}"
    gpt, sovits = WEIGHTS[version]
    missing = [p for p in (gpt, sovits, "GPT_SoVITS/pretrained_models/chinese-hubert-base/pytorch_model.bin",
                           "GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large/pytorch_model.bin",
                           "GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt")
               if not os.path.isfile(os.path.join(ENGINE_ROOT, p))]
    if missing:
        out["error"] = f"missing weights: {missing}"
    try:
        import pyopenjtalk  # noqa: F401
    except Exception as e:  # noqa: BLE001
        out["error"] = f"pyopenjtalk is not importable: {e}"
    emit(out)
    return 0 if "error" not in out else 2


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
    j["id"] = jid
    text, out = j.get("text"), j.get("out")
    if not isinstance(text, str) or not text.strip():
        return {"id": jid, "error": "`text` is required"}
    if len(text) > MAX_TEXT_CHARS:
        return {"id": jid, "error": f"`text` is longer than {MAX_TEXT_CHARS} characters"}
    if not isinstance(out, str) or not out:
        return {"id": jid, "error": "`out` (the WAV path to write) is required"}
    ref, ref_text = j.get("refAudio"), j.get("refText")
    if ref is None:
        return {"id": jid, "error": "unsupported: GPT-SoVITS has no preset voice; give refAudio (and refText)"}
    if not isinstance(ref, str) or not os.path.isfile(ref):
        return {"id": jid, "error": f"`refAudio` is not a file: {ref}"}
    if ref_text is not None and not isinstance(ref_text, str):
        return {"id": jid, "error": "`refText` must be a string"}
    for k in ("speaker", "instruct"):
        if j.get(k):
            # not an error for the bench: the engine simply has no such control
            sys.stderr.write(f"[gpt-sovits] job {jid}: `{k}` is ignored (no such control)\n")
    lang = str(j.get("language") or "ja").lower()
    if lang not in ("ja", "japanese", "auto"):
        return {"id": jid, "error": f"unsupported: language {lang!r} (this wrapper is set up for Japanese)"}
    return None


def ref_prepare(path: str, ref_text: str | None, trim: bool, tmpdir: str, jid: str) -> tuple[str, str | None]:
    """Check the 3..10 s limit. Returns (path, text) to use, or raises ValueError."""
    import numpy as np
    import soundfile as sf

    info = sf.info(path)
    dur = info.frames / float(info.samplerate) if info.samplerate else 0.0
    if REF_MIN_S <= dur <= REF_MAX_S:
        return path, ref_text
    if dur < REF_MIN_S or not trim:
        raise ValueError(
            f"refAudio is {dur:.2f} s; GPT-SoVITS needs {REF_MIN_S:.0f} to {REF_MAX_S:.0f} s "
            "(pass --trim-ref to use the first 9.5 s without refText)"
        )
    data, sr = sf.read(path, dtype="float32", always_2d=True)
    mono = data.mean(axis=1)
    end = int(9.5 * sr)
    # cut at the quietest 20 ms window in the last second before 9.5 s
    win = max(1, int(0.02 * sr))
    lo = max(0, end - sr)
    seg = np.abs(mono[lo:end])
    if len(seg) > win:
        energy = np.convolve(seg, np.ones(win, dtype="float32") / win, mode="valid")
        end = lo + int(energy.argmin()) + win // 2
    os.makedirs(tmpdir, exist_ok=True)
    out = os.path.join(tmpdir, f"ref_{jid}.wav")
    sf.write(out, mono[:end], sr, subtype="PCM_16")
    return out, None


def build_pipeline(version: str, device: str):
    os.chdir(ENGINE_ROOT)
    for p in (ENGINE_ROOT, os.path.join(ENGINE_ROOT, "GPT_SoVITS")):
        if p not in sys.path:
            sys.path.insert(0, p)
    # The engine's language splitter (split-lang -> fast-langdetect) asks for the full fastText model
    # (detect(..., model="full")), downloaded from dl.fbaipublicfiles.com, whose TLS certificate is expired
    # (2026-11). Use the "lite" model shipped inside the fast-langdetect package instead (its documented
    # `model` option), and make sure the cache folder the engine names exists.
    os.makedirs(os.path.join(ENGINE_ROOT, "GPT_SoVITS", "pretrained_models", "fast_langdetect"), exist_ok=True)
    import fast_langdetect.infer as fli  # noqa: WPS433

    _orig_detect = fli.LangDetector.detect

    def _detect_lite(self, text, *args, **kwargs):
        kwargs["model"] = "lite"
        return _orig_detect(self, text, *args, **kwargs)

    fli.LangDetector.detect = _detect_lite
    from TTS_infer_pack.TTS import TTS, TTS_Config  # noqa: WPS433

    gpt, sovits = WEIGHTS[version]
    is_cuda = device.startswith("cuda")
    cfg = {
        "custom": {
            "device": device,
            "is_half": bool(is_cuda),
            "version": version,
            "t2s_weights_path": gpt,
            "vits_weights_path": sovits,
            "cnhuhbert_base_path": "GPT_SoVITS/pretrained_models/chinese-hubert-base",
            "bert_base_path": "GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large",
        }
    }
    return TTS(TTS_Config(cfg))


def run_jobs(jobs: list[dict], version: str, seed: int, device: str, trim: bool) -> int:
    import numpy as np
    import soundfile as sf

    ok = failed = 0
    emit({"progress": 0.0, "status": f"Loading GPT-SoVITS {version}"})
    t0 = time.time()
    pipeline = None
    load_err: BaseException | None = None
    with contextlib.redirect_stdout(sys.stderr):
        try:
            pipeline = build_pipeline(version, device)
        except Exception as e:  # noqa: BLE001
            load_err = e
    load_s = time.time() - t0
    if pipeline is None:
        msg = f"{type(load_err).__name__}: {load_err} (at {where(load_err)})" if load_err else "load failed"
        for i, j in enumerate(jobs):
            emit({"id": str(j.get("id", i)), "error": f"model load failed: {msg}"})
            failed += 1
        emit({"done": True, "ok": 0, "failed": failed, "loadSeconds": round(load_s, 2)})
        return 1
    emit({"progress": 0.05, "status": f"loaded on {device} in {load_s:.1f} s"})

    tmpdir = os.path.join(os.path.dirname(ENGINE_ROOT), "tmp")  # inside the engine folder, never C:
    total = max(len(jobs), 1)
    for i, j in enumerate(jobs):
        err = check_job(j, i)
        if err:
            emit(err)
            failed += 1
            continue
        emit({"progress": 0.05 + 0.95 * i / total, "status": f"Synthesising {i + 1}/{len(jobs)}"})
        try:
            ref, ref_text = ref_prepare(j["refAudio"], j.get("refText"), trim, tmpdir, j["id"])
            inputs = {
                "text": j["text"],
                "text_lang": "ja",
                "ref_audio_path": ref,
                "prompt_text": ref_text or "",
                "prompt_lang": "ja",
                "text_split_method": "cut5",
                "top_k": 15, "top_p": 1, "temperature": 1,
                "batch_size": 1,
                "speed_factor": 1.0,
                "fragment_interval": 0.3,
                "seed": seed,
                "parallel_infer": False,
                "repetition_penalty": 1.35,
                "return_fragment": False,
            }
            t1 = time.time()
            with contextlib.redirect_stdout(sys.stderr):
                results = list(pipeline.run(inputs))
            elapsed = time.time() - t1
            if not results:
                raise RuntimeError("the engine returned no audio")
            sr, audio = results[-1]
            audio = np.asarray(audio)
            if audio.dtype != np.int16:
                audio = np.clip(audio, -1.0, 1.0)
                audio = (audio * 32767.0).astype(np.int16)
            if audio.ndim > 1:
                audio = audio.reshape(-1)
            os.makedirs(os.path.dirname(os.path.abspath(j["out"])) or ".", exist_ok=True)
            sf.write(j["out"], audio, int(sr), subtype="PCM_16")
            emit({"id": j["id"], "out": os.path.abspath(j["out"]), "sampleRate": int(sr),
                  "seconds": round(len(audio) / float(sr), 3), "ok": True, "elapsed": round(elapsed, 3)})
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
    ap.add_argument("--version", default=DEFAULT_VERSION, choices=VERSIONS)
    ap.add_argument("--trim-ref", action="store_true", help="use the first 9.5 s of a reference longer than 10 s (drops refText)")
    ap.add_argument("--list-speakers", action="store_true")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    if a.list_speakers:
        emit({"speakers": [], "note": "GPT-SoVITS has no preset voices; zero-shot from refAudio + refText"})
        return 0
    if a.probe:
        return probe(a.version)
    if not a.jobs:
        ap.error("pass --probe or --jobs")
        return 2
    jobs = read_jobs(a.jobs)
    if not jobs:
        emit({"done": True, "ok": 0, "failed": 0, "loadSeconds": 0})
        return 0
    return run_jobs(jobs, a.version, a.seed, a.device, a.trim_ref)


if __name__ == "__main__":
    sys.exit(main())
