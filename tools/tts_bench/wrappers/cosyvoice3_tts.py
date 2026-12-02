#!/usr/bin/env python3
"""tts_bench wrapper for CosyVoice 3 (Fun-CosyVoice3-0.5B-2512). Run with the engine's own venv Python.

Same JSON Lines protocol as tools/qwen3-tts/filmcraft_tts.py (see tools/tts_bench/CONTRACT.md).

    python cosyvoice3_tts.py --probe
    python cosyvoice3_tts.py --jobs jobs.jsonl [--seed 1] [--device cuda:0]

Modes (chosen per job):
  refAudio + refText, no instruct : zero-shot clone  (inference_zero_shot)
  refAudio + instruct             : instruct mode with the reference voice (inference_instruct2)
  refAudio without refText        : cross-lingual clone from the voice alone (inference_cross_lingual)
  no refAudio                     : unsupported (CosyVoice 3 has no preset speakers)

The text is passed as written to the engine's own text front end (text_frontend=True). Streaming is off.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("TQDM_DISABLE", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("HF_HOME", "G:/Gtemp/tts_bench/hf")
os.environ.setdefault("MODELSCOPE_CACHE", "G:/Gtemp/tts_bench/models/cosyvoice3/modelscope")

ENGINE_ROOT = os.environ.get("COSYVOICE3_ROOT", "G:/Gtemp/tts_bench/engines/cosyvoice3")
REPO = os.path.join(ENGINE_ROOT, "repo")
MODEL_DIR = os.environ.get("COSYVOICE3_MODEL", "G:/Gtemp/tts_bench/models/cosyvoice3/Fun-CosyVoice3-0.5B-2512")
# The CosyVoice 3 prompt format: the text of the prompt starts with a system line and <|endofprompt|>.
SYSTEM = "You are a helpful assistant."
MAX_TEXT_CHARS = 4000
MAX_JOBS = 2000
MAX_REF_SECONDS = 30.0  # the speech tokenizer asserts <= 30 s


_OUT = sys.stdout  # the real stdout; anything a library prints goes to stderr instead
sys.stdout = sys.stderr


def emit(obj: dict) -> None:
    _OUT.write(json.dumps(obj, ensure_ascii=False) + "\n")
    _OUT.flush()


def log(msg: str) -> None:
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


def setup_path() -> None:
    for p in (REPO, os.path.join(REPO, "third_party", "Matcha-TTS")):
        if p not in sys.path:
            sys.path.insert(0, p)


def use_local_wetext() -> str | None:
    """wetext (the repository's fallback text front end, pure Python + OpenFst runtime, no pynini) fetches its rule
    files with modelscope.snapshot_download('pengzhendong/wetext') on every start, and that server rate-limits
    (HTTP 403). When the Chinese and English rules are already in our cache, point wetext at them: same files, no
    network. Returns the directory used, else None (wetext then behaves as upstream)."""
    d = os.path.join(os.environ["MODELSCOPE_CACHE"], "hub", "pengzhendong", "wetext")
    need = [os.path.join(d, lang, "tn", f) for lang in ("zh", "en") for f in ("tagger.fst", "verbalizer.fst")]
    if not all(os.path.isfile(p) for p in need):
        return None
    try:
        import wetext.wetext as w

        w.snapshot_download = lambda *a, **k: d
        return d
    except Exception as e:  # noqa: BLE001
        log(f"local wetext rules not used: {e}")
        return None


def git_commit() -> str | None:
    try:
        head = open(os.path.join(REPO, ".git", "HEAD"), encoding="utf-8").read().strip()
        if head.startswith("ref:"):
            return open(os.path.join(REPO, ".git", head[5:]), encoding="utf-8").read().strip()
        return head
    except Exception:  # noqa: BLE001
        return None


def probe() -> int:
    out: dict = {"engine": "cosyvoice3", "version": "Fun-CosyVoice3-0.5B-2512", "commit": git_commit(), "sampleRate": 24000,
                 "capabilities": {"clone": True, "presets": [], "design": False, "instruct": True, "languages": ["ja"]}}
    try:
        import torch

        out["torch"] = torch.__version__
        out["cuda"] = bool(torch.cuda.is_available())
        out["gpu"] = torch.cuda.get_device_name(0) if out["cuda"] else None
        if not out["cuda"]:
            out["error"] = "torch cannot see a CUDA device"
    except Exception as e:  # noqa: BLE001
        out["torch"] = None
        out["error"] = f"torch is not installed: {e}"
    if "error" not in out:
        try:
            setup_path()
            import cosyvoice.cli.cosyvoice  # noqa: F401
        except Exception as e:  # noqa: BLE001
            out["error"] = f"cosyvoice import failed: {type(e).__name__}: {e}"
    if "error" not in out and not os.path.isfile(os.path.join(MODEL_DIR, "cosyvoice3.yaml")):
        out["error"] = f"weights missing: {MODEL_DIR}"
    if "error" not in out:
        out["error"] = None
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


def check_job(j: dict, i: int) -> dict | None:
    jid = str(j.get("id", i))
    j["id"] = jid
    text, out = j.get("text"), j.get("out")
    if not isinstance(text, str) or not text.strip():
        return {"id": jid, "error": "`text` is required"}
    if len(text) > MAX_TEXT_CHARS:
        return {"id": jid, "error": f"`text` is longer than {MAX_TEXT_CHARS} characters"}
    if "<|" in text:
        return {"id": jid, "error": "unsupported: `<|` in text would switch the engine's text front end off and be read as a control tag"}
    if not isinstance(out, str) or not out:
        return {"id": jid, "error": "`out` (the WAV path to write) is required"}
    for k in ("refAudio", "refText", "instruct", "speaker"):
        if j.get(k) is not None and not isinstance(j[k], str):
            return {"id": jid, "error": f"`{k}` must be a string"}
    ref = j.get("refAudio")
    if not ref:
        why = "no refAudio: CosyVoice 3 has no preset or default voice"
        if j.get("speaker"):
            why = f"speaker presets ({j['speaker']!r}) do not exist in CosyVoice 3; give refAudio"
        return {"id": jid, "error": "unsupported: " + why}
    if not os.path.isfile(ref):
        return {"id": jid, "error": f"`refAudio` is not a file: {ref}"}
    if j.get("instruct") and "<|" in j["instruct"]:
        return {"id": jid, "error": "`instruct` must not contain `<|`"}
    return None


def ref_seconds(path: str) -> float:
    import soundfile as sf

    info = sf.info(path)
    return info.frames / float(info.samplerate)


def run_jobs(jobs: list[dict], seed: int, device: str) -> int:
    t_load = time.time()
    emit({"progress": 0.0, "status": "Loading CosyVoice3"})
    import numpy as np
    import soundfile as sf
    import torch

    setup_path()
    if device.startswith("cuda") and not torch.cuda.is_available():
        emit({"error": "CUDA is not available", "id": "load"})
        emit({"done": True, "ok": 0, "failed": len(jobs), "loadSeconds": 0.0})
        return 2
    if device != "cuda:0" and device.startswith("cuda"):
        torch.cuda.set_device(torch.device(device))
    log(f"wetext rules: {use_local_wetext() or 'downloaded by wetext itself'}")
    from cosyvoice.cli.cosyvoice import AutoModel

    model = AutoModel(model_dir=MODEL_DIR, load_trt=False, load_vllm=False, fp16=False)
    load_seconds = time.time() - t_load
    frontend = getattr(model.frontend, "text_frontend", "")
    log(f"cosyvoice3 loaded in {load_seconds:.1f}s, sample rate {model.sample_rate}, text front end: {frontend or 'none'}")
    emit({"progress": 0.05, "status": f"Loaded in {load_seconds:.1f} s (text front end: {frontend or 'none'})"})

    ok = failed = 0
    total = max(len(jobs), 1)
    for i, j in enumerate(jobs):
        err = check_job(j, i)
        if err:
            emit(err)
            failed += 1
            continue
        emit({"progress": 0.05 + 0.95 * i / total, "status": f"Synthesising {i + 1}/{len(jobs)}"})
        try:
            secs = ref_seconds(j["refAudio"])
            if secs > MAX_REF_SECONDS:
                raise ValueError(f"refAudio is {secs:.1f} s; CosyVoice 3 accepts at most {MAX_REF_SECONDS:.0f} s")
            torch.manual_seed(seed)
            if device.startswith("cuda"):
                torch.cuda.manual_seed_all(seed)
            np.random.seed(seed)
            t0 = time.time()
            ref_text = (j.get("refText") or "").strip()
            instruct = (j.get("instruct") or "").strip()
            if instruct:
                gen = model.inference_instruct2(j["text"], f"{SYSTEM} {instruct}<|endofprompt|>", j["refAudio"], stream=False)
            elif ref_text:
                gen = model.inference_zero_shot(j["text"], f"{SYSTEM}<|endofprompt|>{ref_text}", j["refAudio"], stream=False)
            else:
                gen = model.inference_cross_lingual(f"{SYSTEM}<|endofprompt|>{j['text']}", j["refAudio"], stream=False)
            parts = [c["tts_speech"].detach().cpu().numpy().reshape(-1) for c in gen]
            if not parts:
                raise RuntimeError("the engine returned no audio")
            wav = np.concatenate(parts).astype(np.float32)
            elapsed = time.time() - t0
            wav = np.clip(wav, -1.0, 1.0)
            os.makedirs(os.path.dirname(os.path.abspath(j["out"])) or ".", exist_ok=True)
            sr = int(model.sample_rate)
            sf.write(j["out"], wav, sr, subtype="PCM_16")
            emit({"id": j["id"], "out": os.path.abspath(j["out"]), "sampleRate": sr, "seconds": len(wav) / float(sr), "ok": True,
                  "elapsed": round(elapsed, 3)})
            ok += 1
        except Exception as e:  # noqa: BLE001
            import traceback

            fr = traceback.extract_tb(e.__traceback__)
            at = f"{os.path.basename(fr[-1].filename)}:{fr[-1].lineno} in {fr[-1].name}" if fr else "?"
            emit({"id": j["id"], "error": f"{type(e).__name__}: {e} (at {at})"})
            failed += 1
    emit({"done": True, "ok": ok, "failed": failed, "loadSeconds": round(load_seconds, 2)})
    return 0 if failed == 0 else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--jobs")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--list-speakers", action="store_true", help="CosyVoice 3 has no presets; prints an empty list")
    a = ap.parse_args(argv)
    for stream in (_OUT, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    if a.probe:
        return probe()
    if a.list_speakers:
        emit({"speakers": []})
        return 0
    if not a.jobs:
        ap.error("pass --probe or --jobs")
        return 2
    jobs = read_jobs(a.jobs)
    if not jobs:
        emit({"done": True, "ok": 0, "failed": 0, "loadSeconds": 0.0})
        return 0
    try:
        return run_jobs(jobs, a.seed, a.device)
    except Exception as e:  # noqa: BLE001
        emit({"id": "load", "error": f"{type(e).__name__}: {e}"})
        emit({"done": True, "ok": 0, "failed": len(jobs), "loadSeconds": 0.0})
        return 2


if __name__ == "__main__":
    sys.exit(main())
