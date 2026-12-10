#!/usr/bin/env python3
"""Style vectors (Style-Bert-VITS2's speaker-embedding extractor, pyannote wespeaker) of EVE The Lost One recordings
that the P2 training did not use (too short, ASR mismatch, non-speech), so rare emotions get more reference clips.

    G:/Gtemp/sbv2/.venv/Scripts/python.exe -X utf8 lo_rare_vectors.py embed --out G:/Gtemp/lostone_work_p2_rare

Reads the recordings (read-only) and the labels; writes emb_labelled.npz (id -> 256-d vector) and emb_labelled.json
(id, code, emotion, intensity, reason, dur) under --out. CPU only. Game audio never goes into the repository.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import lo_train_data as TD  # noqa: E402

LO = "E:/filmcraft_JPN/lostone_out"
SBV2 = "G:/Gtemp/sbv2"
WAVS = "G:/Gtemp/lostone_train/dataset/wavs/"
MIN_SPEECH_S = 0.4          # shorter speech gives a noisy embedding
NEVER = {"multi_utterance", "several_clips", "clip_shared", "extras_code", "latin_or_digit", "no_words", "inner_gap"}


def extractor():
    os.chdir(SBV2)
    sys.path.insert(0, SBV2)
    import torch
    import torch.torch_version as tv

    torch.serialization.add_safe_globals([tv.TorchVersion])
    try:
        from pyannote.audio.core.task import Problem, Resolution, Specifications

        torch.serialization.add_safe_globals([Specifications, Problem, Resolution])
    except Exception:  # noqa: BLE001
        pass
    from pyannote.audio import Inference, Model

    inf = Inference(Model.from_pretrained("pyannote/wespeaker-voxceleb-resnet34-LM"), window="whole")
    inf.to(torch.device("cpu"))
    return inf, torch


def clip_array(src):
    """The clip as the dataset build cuts it (speech + 0.12 s, 44.1 kHz, peak -3 dB), or None."""
    import soxr

    rate, x = TD.read_wav(src)
    an = TD.analyse(x, rate)
    if an.get("all_zero") or an.get("no_speech") or "start" not in an:
        return None, an
    seg = x[an["start"]:an["end"]]
    y = soxr.resample(seg.astype(np.float64), rate, TD.RATE, quality="HQ")
    peak = float(np.max(np.abs(y))) if len(y) else 0.0
    if peak > 0:
        y = y * (10 ** (min(TD.MAX_GAIN_DB, TD.PEAK_DB - 20 * np.log10(peak)) / 20))
    return np.clip(y, -1, 1).astype(np.float32), an


def embed_array(inf, torch, y, rate=TD.RATE):
    v = inf({"waveform": torch.from_numpy(np.asarray(y, dtype=np.float32))[None, :], "sample_rate": rate})
    return np.asarray(v, dtype=np.float32)


def cmd_embed(a):
    rec = TD.load_json(f"{LO}/emotion/labels_recorded.json", {})["lines"]
    meta = {r["id"]: r for r in TD.read_jsonl("G:/Gtemp/lostone_train/dataset/meta.jsonl")}
    inf, torch = extractor()
    vec, info, check = {}, [], []
    for k, v in rec.items():
        m = meta.get(k.upper()) or meta.get(k)
        if not m or v.get("speaker") not in ("KYO", "KEN"):
            continue
        ok, why = TD.usable(m)
        ex = {str(e).split(":")[0] for e in (m.get("exclude") or [])}
        if ex & NEVER:
            continue
        y, an = clip_array(m["src"])
        if y is None or an.get("speech_s", 0) < MIN_SPEECH_S:
            continue
        e = embed_array(inf, torch, y)
        if not np.all(np.isfinite(e)):
            continue
        vec[m["id"]] = e
        row = {"id": m["id"], "code": v["speaker"], "emotion": v["label"], "intensity": v.get("intensity"),
               "confidence": v.get("confidence"), "usable": bool(ok), "reason": why or (sorted(ex)[0] if ex else ""),
               "speech_s": an.get("speech_s"), "text": m.get("text", "")}
        info.append(row)
        p = WAVS + m["wav"] + ".npy" if m.get("wav") else ""
        if ok and os.path.isfile(p):
            t = np.load(p)
            check.append(float(e @ t / np.linalg.norm(e) / np.linalg.norm(t)))
    os.makedirs(a.out, exist_ok=True)
    np.savez(os.path.join(a.out, "emb_labelled.npz"), **vec)
    with io.open(os.path.join(a.out, "emb_labelled.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=0)
    print(json.dumps({"clips": len(vec), "recomputed_vs_trained_cos_mean": round(float(np.mean(check)), 4) if check else None,
                      "min": round(float(np.min(check)), 4) if check else None, "n_check": len(check)}))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["embed"])
    ap.add_argument("--out", default="G:/Gtemp/lostone_work_p2_rare")
    a = ap.parse_args(argv)
    return {"embed": cmd_embed}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
