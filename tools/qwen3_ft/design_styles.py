#!/usr/bin/env python3
"""Style design for a character trained on two sources (Burst Error + TFA): short / inner / prosody clusters.

Unlike cluster_styles.py (one source, `short` set aside by build_dataset), the groups here are decided from the
merged rows (each row has `src`: burst or tfa):
  short   clips shorter than --short-s (default 2.0 s), any source: interjections and very short lines
  inner   clips with emotion "inner" (inner voice / off-screen monologue) of --short-s or more
  <name>  the remaining (conversation) clips of --short-s or more, k-means on the measured prosody (as cluster_styles)
So the conversation styles never see a clip under 2 s. Small groups are merged (inner -> nearest cluster; clusters
under --min-group -> nearest big one). Writes the merged OUT/raw.jsonl and OUT/train.jsonl (needs audio_codes in the
train rows), OUT/styles.json (centres, counts, minutes per source) and OUT/styles_table.md. Personal study; outside the repo.

    $PY -X utf8 tools/qwen3_ft/design_styles.py --raw A/raw.jsonl B/raw.jsonl --train A/train.jsonl B/train.jsonl \
        --out OUT --k 4
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys
from multiprocessing import Pool

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import cluster_styles as C  # noqa: E402

WORDS = {"pitch": ("high", "low"), "range": ("wide", "flat"), "loud": ("loud", "soft"), "spread": ("dynamic", "even"),
         "rate": ("fast", "slow"), "end": ("rising", "falling")}


def feat(args):
    path, text = args
    try:
        f = C.features(path, text)
    except Exception:  # noqa: BLE001  an unreadable clip is dropped, not fatal
        return None
    return f if f is not None and np.all(np.isfinite(f)) else None


def read(path):
    return [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--raw", nargs="+", required=True)
    ap.add_argument("--train", nargs="+", required=True)
    ap.add_argument("--src", nargs="+", default=None, help="source label per --raw file (default burst, tfa, ...)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--k", type=int, default=4)
    ap.add_argument("--short-s", type=float, default=2.0)
    ap.add_argument("--min-group", type=int, default=25)
    ap.add_argument("--min-inner", type=int, default=40)
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()
    srcs = a.src or [f"s{i}" for i in range(len(a.raw))]
    raw, train = {}, {}
    for p, s in zip(a.raw, srcs):
        for r in read(p):
            r["src"] = s
            raw[r["id"]] = r
    for p in a.train:
        for r in read(p):
            if r.get("audio_codes"):
                train[r["id"]] = r
    rows = [r for i, r in raw.items() if i in train]
    print(json.dumps({"rows": len(rows), "without_codes": len(raw) - len(rows)}), flush=True)

    grp = {}
    for r in rows:
        if r["dur_s"] < a.short_s:
            grp[r["id"]] = "short"
    inner = [r for r in rows if r["id"] not in grp and r.get("emotion") == "inner"]
    use_inner = len(inner) >= a.min_inner
    if use_inner:
        for r in inner:
            grp[r["id"]] = "inner"
    conv = [r for r in rows if r["id"] not in grp]
    with Pool(a.workers) as pool:
        fs = pool.map(feat, [(r["audio"], r["text"]) for r in conv], chunksize=8)
    ok = [(r, f) for r, f in zip(conv, fs) if f is not None]
    for r, f in zip(conv, fs):
        if f is None:
            grp[r["id"]] = "short" if r["dur_s"] < 3 else "neutral"   # unmeasurable: put somewhere harmless
    x = np.array([f for _, f in ok])
    mu, sd = x.mean(0), x.std(0) + 1e-6
    lab, c = C.kmeans((x - mu) / sd, a.k)
    names, used = {}, set()
    for i in range(a.k):
        order = np.argsort(-np.abs(c[i]))[:2]
        n = "_".join(WORDS[C.NAMES[j]][0 if c[i][j] > 0 else 1] for j in order)
        while n in used:
            n += "2"
        used.add(n)
        names[i] = n
    cnt = np.bincount(lab, minlength=a.k)
    for i in range(a.k):
        if cnt[i] < a.min_group:
            d = [((c[i] - c[j]) ** 2).sum() if j != i and cnt[j] >= a.min_group else 1e9 for j in range(a.k)]
            lab[lab == i] = int(np.argmin(d))
    for (r, _), l in zip(ok, lab):
        grp[r["id"]] = names[int(l)]
    if not use_inner and inner:
        for r in inner:
            grp[r["id"]] = "neutral"
    os.makedirs(a.out, exist_ok=True)
    for name, data in (("raw.jsonl", raw), ("train.jsonl", train)):
        with open(os.path.join(a.out, name), "w", encoding="utf-8") as f:
            for r in rows:
                d = dict(data[r["id"]])
                d["group"] = grp[r["id"]]
                d["src"] = raw[r["id"]]["src"]
                f.write(json.dumps(d, ensure_ascii=False) + "\n")
    # tables
    tab = collections.defaultdict(lambda: collections.defaultdict(lambda: [0, 0.0]))
    for r in rows:
        t = tab[grp[r["id"]]][r["src"]]
        t[0] += 1
        t[1] += r["dur_s"]
    rep = {}
    lines = ["| スタイル | " + " | ".join(f"{s} 本 / 分" for s in srcs) + " | 合計 本 / 分 | 録音の長さ(中央、秒) |", "|---|" + "---:|" * (len(srcs) + 2)]
    for g in sorted(tab, key=lambda g: -sum(v[0] for v in tab[g].values())):
        n = sum(v[0] for v in tab[g].values())
        m = sum(v[1] for v in tab[g].values()) / 60
        med = float(np.median([r["dur_s"] for r in rows if grp[r["id"]] == g]))
        lines.append(f"| {g} | " + " | ".join(f"{tab[g][s][0]} / {tab[g][s][1] / 60:.1f}" for s in srcs) + f" | {n} / {m:.1f} | {med:.1f} |")
        cen = None
        for i in range(a.k):
            if names[i] == g:
                cen = dict(zip(C.NAMES, [round(v, 2) for v in (c[i] * sd + mu).tolist()]))
        rep[g] = {"count": n, "minutes": round(m, 1), "by_src": {s: {"n": tab[g][s][0], "min": round(tab[g][s][1] / 60, 1)} for s in srcs},
                  "centre": cen, "examples": [r["id"] for r in rows if grp[r["id"]] == g][:5]}
    tot = [sum(tab[g][s][0] for g in tab) for s in srcs], [sum(tab[g][s][1] for g in tab) / 60 for s in srcs]
    lines.append("| 全体 | " + " | ".join(f"{n} / {m:.1f}" for n, m in zip(*tot)) + f" | {sum(tot[0])} / {sum(tot[1]):.1f} | |")
    with open(os.path.join(a.out, "styles.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    with open(os.path.join(a.out, "styles_table.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
