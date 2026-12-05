#!/usr/bin/env python3
"""tts_bench wrapper for Style-Bert-VITS2 (JP-Extra), JSON Lines protocol of tts_bench/CONTRACT.md.

Run with the Style-Bert-VITS2 install's own venv Python. This file is our own code: the engine (AGPL-3.0) is
imported from its install directory (`SBV2_ROOT`, default E:/filmcraft_JPN/sbv2) and no engine source is copied.

The engine does not clone a voice from a reference: it speaks with trained models, picked by `speaker`.

  speaker      jvnv-F1-jp (default), jvnv-F2-jp: the officially distributed JP-Extra models (CC BY-SA 4.0).
               A private voice (a model trained locally for the user's own tests) is available only when the
               run is started with --private AND the speaker is the neutral label defined in the config file
               G:/Gtemp/tts_bench/refs/private_voices.json (env SBV2_PRIVATE_VOICES). Off by default.
  refAudio     not supported by the engine: the job is spoken with the default voice and the result carries a
               "note" (no error).

Optional job fields (all default to the engine's own behaviour when absent):
  phonemes + tones   accent from outside: phoneme symbols (list, or one space-separated string) and one tone
                     (0/1) per phoneme. Both or neither. The text is still given (it feeds the BERT features).
  style, styleWeight style name of the model (Neutral, Happy, ...) and its strength (default Neutral, 1.0)
  length             duration scale (default 1.0; larger = slower)
  sdpRatio           stochastic duration predictor share (default 0.2)
  noise, noiseW      sampling noise (defaults 0.6, 0.8)
  intonation, pitch  intonation scale / pitch scale (default 1.0)
  seed               per-job seed (default: the --seed of the run)

`text` is passed to the engine as written; its own front end (pyopenjtalk dictionary + normaliser) reads it.
Lines are synthesised as one piece (line_split off), which is also what `phonemes` needs.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

# Protocol lines go to a duplicate of the original stdout; fd 1 is pointed at stderr so that nothing a library
# (or a C extension) prints can end up between the JSON lines.
_PROTO = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
os.dup2(2, 1)
sys.stdout = sys.stderr

ROOT = os.path.normpath(os.environ.get("SBV2_ROOT", "E:/filmcraft_JPN/sbv2"))
PRIVATE_CONFIG = os.environ.get("SBV2_PRIVATE_VOICES", "G:/Gtemp/tts_bench/refs/private_voices.json")
BERT_DIR = "bert/deberta-v2-large-japanese-char-wwm"
DEFAULT_SPEAKER = "jvnv-F1-jp"
PUBLIC_VOICES = {
    "jvnv-F1-jp": "model_assets/jvnv-F1-jp",
    "jvnv-F2-jp": "model_assets/jvnv-F2-jp",
}
MAX_TEXT = 4000
MAX_PHONES = 4000


def emit(obj: dict) -> None:
    _PROTO.write(json.dumps(obj, ensure_ascii=False) + "\n")
    _PROTO.flush()


def private_voices() -> dict[str, str]:
    """label -> model directory or .safetensors file, from the config outside the repository."""
    try:
        with open(PRIVATE_CONFIG, encoding="utf-8") as f:
            data = json.load(f)
        return {str(v["label"]): str(v["path"]) for v in data.get("voices", []) if v.get("label") and v.get("path")}
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def model_files(path: str) -> tuple[str, str, str]:
    """(safetensors, config.json, style_vectors.npy) for a model directory or a .safetensors file."""
    p = path if os.path.isabs(path) else os.path.join(ROOT, path)
    d = p if os.path.isdir(p) else os.path.dirname(p)
    st = p
    if os.path.isdir(p):
        cands = sorted(f for f in os.listdir(p) if f.endswith(".safetensors"))
        if not cands:
            raise FileNotFoundError(f"no .safetensors in {p}")
        st = os.path.join(p, cands[-1])
    return st, os.path.join(d, "config.json"), os.path.join(d, "style_vectors.npy")


def git_commit() -> str | None:
    try:
        r = subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def capabilities() -> dict:
    return {
        "clone": False,
        "presets": list(PUBLIC_VOICES),
        "design": False,
        "instruct": False,
        "accentControl": True,
        "frontEnd": "dictionary",
        "languages": ["ja"],
        "styles": True,
        "durationControl": True,
        "seedControl": "per-job",
    }


def probe() -> int:
    out: dict = {"engine": "sbv2", "version": None, "commit": git_commit(), "sampleRate": 44100,
                 "capabilities": capabilities(), "error": None, "root": ROOT, "python": sys.version.split()[0]}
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
        sys.path.insert(0, ROOT)
        from style_bert_vits2.constants import VERSION

        out["version"] = VERSION
    except Exception as e:  # noqa: BLE001
        errs.append(f"style_bert_vits2: {e}")
    for name, rel in PUBLIC_VOICES.items():
        try:
            model_files(rel)
        except OSError as e:
            errs.append(f"{name}: {e}")
    out["error"] = "; ".join(errs) or None
    emit(out)
    return 0 if not errs else 2


def num(j: dict, key: str, default: float, lo: float, hi: float) -> float:
    v = j.get(key)
    if v is None:
        return default
    f = float(v)
    if not (lo <= f <= hi) or f != f:
        raise ValueError(f"`{key}` must be between {lo} and {hi}")
    return f


def phones_and_tones(j: dict):
    ph, tn = j.get("phonemes"), j.get("tones")
    if ph is None and tn is None:
        return None, None
    if ph is None or tn is None:
        raise ValueError("`phonemes` and `tones` go together")
    if isinstance(ph, str):
        ph = ph.split()
    if isinstance(tn, str):
        tn = tn.split()
    if not isinstance(ph, list) or not isinstance(tn, list) or not ph:
        raise ValueError("`phonemes` and `tones` must be lists")
    if len(ph) != len(tn) or len(ph) > MAX_PHONES:
        raise ValueError(f"`phonemes` ({len(ph)}) and `tones` ({len(tn)}) must be equal in length, at most {MAX_PHONES}")
    return [str(p) for p in ph], [int(t) for t in tn]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--list-speakers", action="store_true")
    ap.add_argument("--private", action="store_true", help="allow the private voice labels of the config file")
    a = ap.parse_args()

    private = private_voices() if a.private else {}
    if a.probe:
        return probe()
    if a.list_speakers:
        emit({"speakers": list(PUBLIC_VOICES) + list(private), "default": DEFAULT_SPEAKER})
        return 0
    if not a.jobs:
        ap.error("pass --probe, --jobs or --list-speakers")

    jobs = []
    with open(a.jobs, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                j = json.loads(line)
            except ValueError as e:
                emit({"id": f"line{n}", "error": f"not JSON: {e}"})
                continue
            if isinstance(j, dict):
                jobs.append(j)

    os.chdir(ROOT)
    sys.path.insert(0, ROOT)
    t_load = time.time()
    emit({"progress": 0.0, "status": "Loading Style-Bert-VITS2"})
    try:
        import numpy as np  # noqa: F401
        import soundfile as sf
        import torch
        from pathlib import Path

        from style_bert_vits2.constants import Languages
        from style_bert_vits2.nlp import bert_models
        from style_bert_vits2.tts_model import TTSModel

        bert_models.load_model(Languages.JP, BERT_DIR)
        bert_models.load_tokenizer(Languages.JP, BERT_DIR)
    except Exception as e:  # noqa: BLE001
        emit({"done": True, "ok": 0, "failed": len(jobs), "loadSeconds": 0.0, "error": f"import/load: {type(e).__name__}: {e}"})
        return 2

    models: dict[str, object] = {}

    def get_model(speaker: str):
        if speaker not in models:
            rel = PUBLIC_VOICES.get(speaker) or private.get(speaker)
            if rel is None:
                raise KeyError(speaker)
            st, cfg, sv = model_files(rel)
            m = TTSModel(Path(st), Path(cfg), Path(sv), device=a.device)
            m.load()
            models[speaker] = m
        return models[speaker]

    # Load the voices the jobs ask for now, so `elapsed` is synthesis only.
    wanted = []
    for j in jobs:
        s = j.get("speaker") or DEFAULT_SPEAKER
        if isinstance(s, str) and s not in wanted and (s in PUBLIC_VOICES or s in private):
            wanted.append(s)
    for s in wanted or [DEFAULT_SPEAKER]:
        try:
            get_model(s)
        except Exception as e:  # noqa: BLE001
            print(f"voice {s} did not load: {type(e).__name__}: {e}", file=sys.stderr)
    load_seconds = time.time() - t_load
    emit({"progress": 0.05, "status": f"loaded in {load_seconds:.1f} s"})

    ok = failed = 0
    for i, j in enumerate(jobs):
        jid = str(j.get("id", i))
        try:
            text, out = j.get("text"), j.get("out")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("`text` is required")
            if len(text) > MAX_TEXT:
                raise ValueError(f"`text` is longer than {MAX_TEXT} characters")
            if not isinstance(out, str) or not out:
                raise ValueError("`out` is required")
            speaker = j.get("speaker") or DEFAULT_SPEAKER
            if speaker not in PUBLIC_VOICES and speaker not in private:
                if isinstance(speaker, str) and speaker in private_voices():
                    raise ValueError("unsupported: a private voice needs the --private flag")
                raise ValueError(f"unsupported: unknown speaker {speaker!r} (voices: {', '.join(PUBLIC_VOICES)})")
            language = str(j.get("language") or "ja").lower()
            if not language.startswith(("ja", "japanese")):
                raise ValueError("unsupported: only Japanese is set up")
            note = None
            if j.get("refAudio"):
                note = "refAudio ignored: sbv2 does not clone; spoken with " + speaker
            given_phone, given_tone = phones_and_tones(j)
            kw = dict(
                sdp_ratio=num(j, "sdpRatio", 0.2, 0.0, 1.0),
                noise=num(j, "noise", 0.6, 0.0, 2.0),
                noise_w=num(j, "noiseW", 0.8, 0.0, 2.0),
                length=num(j, "length", 1.0, 0.3, 3.0),
                style=str(j.get("style") or "Neutral"),
                style_weight=num(j, "styleWeight", 1.0, 0.0, 20.0),
                intonation_scale=num(j, "intonation", 1.0, 0.0, 3.0),
                pitch_scale=num(j, "pitch", 1.0, 0.3, 3.0),
                given_phone=given_phone,
                given_tone=given_tone,
            )
            seed = int(j.get("seed", a.seed))
            torch.manual_seed(seed)
            if torch.cuda.is_available():
                torch.cuda.manual_seed_all(seed)
            emit({"progress": 0.05 + 0.95 * i / max(len(jobs), 1), "status": f"Synthesising {i + 1}/{len(jobs)}"})
            model = get_model(speaker)
            t0 = time.time()
            sr, wav = model.infer(text, language=Languages.JP, line_split=False, **kw)
            elapsed = time.time() - t0
            os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
            sf.write(out, wav, int(sr), subtype="PCM_16")
            res = {"id": jid, "out": os.path.abspath(out), "sampleRate": int(sr), "seconds": len(wav) / float(sr),
                   "ok": True, "elapsed": round(elapsed, 3)}
            if note:
                res["note"] = note
            emit(res)
            ok += 1
        except Exception as e:  # noqa: BLE001
            msg = str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}"
            emit({"id": jid, "error": msg})
            failed += 1
    emit({"done": True, "ok": ok, "failed": failed, "loadSeconds": round(load_seconds, 3)})
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
