#!/usr/bin/env python3
"""Measure fine-tuned checkpoints on held-out sentences: reading (Whisper similarity), pitch, pitch range, end movement, speed.
Personal study; outputs go outside the repository. Run with the Qwen3-TTS venv, -I.

    $PY -I tools/qwen3_ft/evaluate.py --text tools/qwen3_ft/eval_ja.txt --out G:/Gtemp/qwen_ft/eval \
        --model run3=G:/.../checkpoint-epoch-4 --model run4=G:/.../checkpoint-epoch-4 [--speakers all]

For each --model label=path, every speaker in its config (or --speakers a,b) reads every sentence once; WAVs go to OUT/<label>/<speaker>/NNN.wav,
the table to OUT/results.json and stdout. Whisper runs on the CPU.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os

import numpy as np


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--text", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", action="append", required=True, help="label=checkpoint dir")
    ap.add_argument("--speakers", default="all")
    ap.add_argument("--whisper", default="G:/Gtemp/models/kotoba-whisper-v2.0-faster")
    ap.add_argument("--language", default="Japanese")
    a = ap.parse_args()
    import librosa
    import soundfile as sf
    import torch
    from faster_whisper import WhisperModel
    from qwen_tts import Qwen3TTSModel

    texts = [l.strip() for l in open(a.text, encoding="utf-8") if l.strip()]
    asr = WhisperModel(a.whisper, device="cpu", compute_type="int8")
    norm = lambda z: "".join(c for c in z if c not in "、。？！ …,.?! ")
    results = {}
    for spec in a.model:
        label, path = spec.split("=", 1)
        cfg = json.load(open(os.path.join(path, "config.json"), encoding="utf-8"))
        spk = list(cfg["talker_config"]["spk_id"]) if a.speakers == "all" else a.speakers.split(",")
        tts = Qwen3TTSModel.from_pretrained(path, device_map="cuda:0", dtype=torch.bfloat16, attn_implementation="sdpa")
        for sp in spk:
            d = os.path.join(a.out, label, sp)
            os.makedirs(d, exist_ok=True)
            sims, P, R, E, V = [], [], [], [], []
            for i, t in enumerate(texts):
                wavs, sr = tts.generate_custom_voice(text=t, speaker=sp, language=a.language, non_streaming_mode=True)
                y = wavs[0].astype("float32")
                sf.write(os.path.join(d, f"{i:03d}.wav"), y, sr)
                segs, _ = asr.transcribe(y, language="ja")
                h = "".join(s.text for s in segs)
                sims.append(difflib.SequenceMatcher(None, norm(t), norm(h)).ratio())
                f0, _, _ = librosa.pyin(y, fmin=60, fmax=450, sr=sr)
                f = f0[~np.isnan(f0)]
                if len(f) > 12:
                    P.append(12 * np.log2(np.median(f) / 100))
                    R.append(12 * np.log2(np.percentile(f, 95) / np.percentile(f, 5)))
                    E.append(12 * np.log2(np.median(f[-max(4, len(f) // 6):]) / np.median(f)))
                V.append(len(y) / sr / max(1, len(norm(t))))
            r = {"sim": round(float(np.mean(sims)), 3), "bad": int(sum(s < 0.9 for s in sims)), "pitch": round(float(np.mean(P)), 1),
                 "range": round(float(np.mean(R)), 1), "end": round(float(np.mean(E)), 1), "s_per_char": round(float(np.mean(V)), 3),
                 "range_sd": round(float(np.std(R)), 1)}
            results[f"{label}/{sp}"] = r
            print(f"{label}/{sp}", json.dumps(r), flush=True)
        del tts
        torch.cuda.empty_cache()
    with open(os.path.join(a.out, "results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
