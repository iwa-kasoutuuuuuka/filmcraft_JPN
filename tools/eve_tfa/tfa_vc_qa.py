#!/usr/bin/env python3
"""Quality scores for voice-converted lines: speaker closeness and intonation kept (external test tool).

Run with the Seed-VC venv python (torch, torchaudio, librosa, soundfile; CAM++ weights already downloaded there).

  python tfa_vc_qa.py --jobs qa_jobs.jsonl --out qa.jsonl [--enrol-dir G:/PS_EVE_TFA解析データ/03_音声/ボイス/koj_小次郎]
  job line: {"id": "...", "vc": "<converted wav>", "src": "<VOICEVOX source wav, optional>", "real": "<real recording, optional>"}
  result line: {"id", "spk": cosine to the target's real-recording centroid (CAM++),
                "corrSrc": pitch-contour correlation with the source, "corrReal": same with a real recording,
                "f0Median", "f0RangeSt": 10-90 percentile range in semitones, "seconds"}

spk: below ~0.56 the voice is no longer closer to the target than to other men (equal-error point of the first
measurement, tfa_speaker_sim.py). corrSrc: Pearson correlation of the two semitone contours after both are
resampled to 100 points over the voiced parts; negative = the intonation was turned around. Nothing about
naturalness is measured. CPU only; input is hostile: unreadable/too short clips give {"id", "error"}.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import random
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

ENROL_DIR = "G:/PS_EVE_TFA解析データ/03_音声/ボイス/koj_小次郎"
EXCLUDE = {"koj12041", "koj54026", "koj52056", "koj_single2"}
MIN_SEC = 0.5
CENTROID_CACHE = "enrol_centroid.npy"


def contour(path, sr=22050):
    """Semitone contour (re 100 Hz) of the voiced frames of a wav, or None; plus median and 10-90 range."""
    import librosa
    import numpy as np
    import soundfile as sf

    try:
        w, fs = sf.read(path, dtype="float32", always_2d=True)
    except Exception:
        return None
    if w.shape[0] < int(0.3 * fs):
        return None
    y = w.mean(axis=1)
    if fs != sr:
        y = librosa.resample(y, orig_sr=fs, target_sr=sr)
    f0, vf, _ = librosa.pyin(y, fmin=60, fmax=400, sr=sr, frame_length=2048, hop_length=256)
    f = f0[vf & np.isfinite(f0)] if f0 is not None else np.array([])
    if f.size < 8:
        return None
    st = 12 * np.log2(f / 100.0)
    return st, float(np.median(f)), float(np.percentile(st, 90) - np.percentile(st, 10)), len(y) / float(sr)


def corr(a, b, n=100):
    import numpy as np

    if a is None or b is None:
        return None
    xa = np.interp(np.linspace(0, 1, n), np.linspace(0, 1, len(a)), a)
    xb = np.interp(np.linspace(0, 1, n), np.linspace(0, 1, len(b)), b)
    if xa.std() < 1e-6 or xb.std() < 1e-6:
        return None
    return float(np.corrcoef(xa, xb)[0, 1])


def enrol_centroid(camp, out_dir, enrol_dir, n=30):
    import numpy as np

    cache = os.path.join(out_dir, CENTROID_CACHE)
    if os.path.isfile(cache):
        try:
            return np.load(cache)
        except Exception:
            pass
    import soundfile as sf
    from tfa_speaker_sim import load16k

    files = sorted(glob.glob(os.path.join(enrol_dir, "*.wav")))
    random.Random(20261115).shuffle(files)
    embs = []
    for f in files:
        if os.path.splitext(os.path.basename(f))[0] in EXCLUDE:
            continue
        try:
            sec = sf.info(f).duration
        except Exception:
            continue
        if not 3.0 <= sec <= 9.0:
            continue
        r = load16k(f)
        if r is not None:
            embs.append(camp.embed(r[0]))
        if len(embs) >= n:
            break
    if not embs:
        raise SystemExit("no enrolment recordings found in " + enrol_dir)
    c = np.mean(np.stack(embs), axis=0)
    c = c / (np.linalg.norm(c) + 1e-9)
    os.makedirs(out_dir, exist_ok=True)
    np.save(cache, c)
    return c


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--enrol-dir", default=ENROL_DIR)
    ap.add_argument("--max-jobs", type=int, default=20000)
    a = ap.parse_args(argv)
    from tfa_speaker_sim import Camp, load16k

    camp = Camp()
    cen = enrol_centroid(camp, os.path.dirname(os.path.abspath(a.out)), a.enrol_dir)
    jobs = []
    with open(a.jobs, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if ln.startswith("{"):
                try:
                    jobs.append(json.loads(ln))
                except ValueError:
                    pass
            if len(jobs) >= a.max_jobs:
                break
    with open(a.out, "w", encoding="utf-8", newline="\n") as out:
        for j in jobs:
            jid = j.get("id")
            try:
                r = load16k(j["vc"])
                if r is None or r[1] < MIN_SEC:
                    raise ValueError("unreadable or shorter than %.1f s" % MIN_SEC)
                spk = float(camp.embed(r[0]) @ cen)
                c = contour(j["vc"])
                rec = {"id": jid, "spk": round(spk, 4), "seconds": round(r[1], 3)}
                if c:
                    rec.update({"f0Median": round(c[1], 1), "f0RangeSt": round(c[2], 2)})
                    for key, tag in (("src", "corrSrc"), ("real", "corrReal")):
                        p = j.get(key)
                        if p and os.path.isfile(p):
                            cc = corr(c[0], (contour(p) or (None,))[0])
                            rec[tag] = None if cc is None else round(cc, 3)
            except Exception as e:  # noqa: BLE001
                rec = {"id": jid, "error": str(e)[:200]}
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
