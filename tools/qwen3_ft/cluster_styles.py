#!/usr/bin/env python3
"""Style groups for a character from the recordings themselves (for `finetune.py train --ref-mode style`).

The emotion labels cover only ~1 in 10 recordings, so the clips are grouped by what can be measured: median pitch,
pitch range (semitones), loudness, loudness spread, speaking rate (characters per voiced second) and the pitch
movement at the end of the line (rising = question/surprise). k-means on the standardised features. Each group is
named from its centre (e.g. "high_loud", "low_slow") so a synthesis can pick a style by name. Run with the
Qwen3-TTS venv (numpy, soundfile, librosa). Paths are outside the repository; personal study only.

    $PY tools/qwen3_ft/cluster_styles.py --raw OUT/raw.jsonl [--train OUT/train.jsonl] --k 4
Writes OUT/raw.jsonl / train.jsonl with the new `group` (the old files are kept as *.neutral.jsonl) and
OUT/styles.json (centres, counts, example ids per group).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil

import numpy as np


def features(path: str, text: str):
    import librosa
    import soundfile as sf
    y, sr = sf.read(path, dtype="float32")
    if y.ndim > 1:
        y = y.mean(axis=1)
    f0, voiced, _ = librosa.pyin(y, fmin=60, fmax=450, sr=sr, frame_length=1024)
    f = f0[~np.isnan(f0)]
    if len(f) < 12:
        return None
    rms = librosa.feature.rms(y=y, frame_length=1024, hop_length=256)[0]
    db = 20 * np.log10(np.maximum(rms, 1e-5))
    act = db[db > db.max() - 30]
    tail = f[-max(4, len(f) // 6):]
    slope = 12 * np.log2(np.median(tail) / np.median(f))
    voiced_s = max(0.3, len(f) * 256 / sr)
    return [float(12 * np.log2(np.median(f) / 100)),
            float(12 * np.log2(np.percentile(f, 95) / np.percentile(f, 5))),
            float(np.percentile(act, 90)), float(act.std()),
            float(len(text) / voiced_s), float(slope)]


def kmeans(x, k, seed=1, iters=100):
    rng = np.random.default_rng(seed)
    c = x[rng.choice(len(x), k, replace=False)]
    for _ in range(iters):
        lab = np.argmin(((x[:, None] - c[None]) ** 2).sum(-1), axis=1)
        nc = np.array([x[lab == i].mean(0) if (lab == i).any() else c[i] for i in range(k)])
        if np.allclose(nc, c):
            break
        c = nc
    return lab, c


NAMES = ["pitch", "range", "loud", "spread", "rate", "end"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--raw", required=True)
    ap.add_argument("--train")
    ap.add_argument("--k", type=int, default=4)
    ap.add_argument("--min-group", type=int, default=25)
    a = ap.parse_args()
    rows = [json.loads(l) for l in open(a.raw, encoding="utf-8") if l.strip()]
    feats, ok = [], []
    # clips of the 'short' group (build_dataset --short-s) are not clustered: they stay their own style
    short_ids = {r["id"] for r in rows if r.get("group") == "short"}
    rows = [r for r in rows if r["id"] not in short_ids]
    for r in rows:
        try:
            f = features(r["audio"], r["text"])
        except Exception:
            f = None
        if f is not None and np.all(np.isfinite(f)):
            feats.append(f)
            ok.append(r)
    x = np.array(feats)
    mu, sd = x.mean(0), x.std(0) + 1e-6
    z = (x - mu) / sd
    lab, c = kmeans(z, a.k)
    # name each group from its two most extreme features
    names, used = {}, set()
    for i in range(a.k):
        order = np.argsort(-np.abs(c[i]))[:2]
        parts = []
        for j in order:
            hi = c[i][j] > 0
            word = {"pitch": ("high", "low"), "range": ("wide", "flat"), "loud": ("loud", "soft"), "spread": ("dynamic", "even"),
                    "rate": ("fast", "slow"), "end": ("rising", "falling")}[NAMES[j]][0 if hi else 1]
            parts.append(word)
        n = "_".join(parts)
        while n in used:
            n += "2"
        used.add(n)
        names[i] = n
    # tiny groups are merged into the nearest big one
    cnt = np.bincount(lab, minlength=a.k)
    for i in range(a.k):
        if cnt[i] < a.min_group:
            d = [((c[i] - c[j]) ** 2).sum() if j != i and cnt[j] >= a.min_group else 1e9 for j in range(a.k)]
            lab[lab == i] = int(np.argmin(d))
    group = {r["id"]: names[int(l)] for r, l in zip(ok, lab)}
    default = names[int(np.bincount(lab).argmax())]
    for path in [a.raw] + ([a.train] if a.train else []):
        if not os.path.exists(path + ".neutral.jsonl"):
            shutil.copyfile(path, path + ".neutral.jsonl")
        out = []
        for l in open(path + ".neutral.jsonl", encoding="utf-8"):
            if l.strip():
                d = json.loads(l)
                d["group"] = "short" if d["id"] in short_ids else group.get(d["id"], default)
                out.append(d)
        with open(path, "w", encoding="utf-8") as f:
            for d in out:
                f.write(json.dumps(d, ensure_ascii=False) + "\n")
    rep = {}
    for i in range(a.k):
        ids = [r["id"] for r in ok if group[r["id"]] == names[i]]
        if not ids:
            continue
        cen = (c[i] * sd + mu).tolist()
        rep[names[i]] = {"count": len(ids), "centre": dict(zip(NAMES, [round(v, 2) for v in cen])), "examples": ids[:5]}
    with open(os.path.join(os.path.dirname(a.raw), "styles.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
