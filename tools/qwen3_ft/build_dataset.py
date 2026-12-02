#!/usr/bin/env python3
"""Per-character training set for Qwen3-TTS fine-tuning, from the dataset that tools/eve_lo/lo_train_data.py built.

The recordings are the user's own extraction of game audio; personal study only, nothing is published.
--out must be OUTSIDE this repository (the tool refuses otherwise). Run with the Qwen3-TTS venv:

    tools/qwen3-tts/.venv/Scripts/python.exe tools/qwen3_ft/build_dataset.py \
        --meta G:/Gtemp/lostone_train/dataset/meta.jsonl --wavs G:/Gtemp/lostone_train/dataset/wavs \
        --code KYO --out G:/Gtemp/qwen_ft/KYO [--require-asr] [--min-s 2 --max-s 15]

Writes OUT/wavs/<id>.wav (24 kHz mono 16-bit, what the 12Hz codec and the speaker encoder want) and OUT/raw.jsonl:
    {"id", "audio", "text", "group", "dur_s", "emotion"}
`group` is the style group (emotion label; groups with fewer than --min-group clips are merged into "neutral").
Rows are dropped when: excluded upstream, outside the length range, ASR-checked and not ok (when --require-asr:
also when not ASR-checked), text empty. The reasons are counted in OUT/report.json. Input is treated as hostile.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import sys

REPO = os.path.normcase(os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
RATE = 24000
MAX_ROWS = 200000


def inside_repo(path: str) -> bool:
    p = os.path.normcase(os.path.abspath(path))
    return p == REPO or p.startswith(REPO + os.sep)


def load_meta(path: str):
    rows = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f):
            if n >= MAX_ROWS:
                break
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                rows.append(d)
    return rows


def to_24k(src: str, dst: str) -> float | None:
    """44.1 kHz (any rate) -> 24 kHz mono 16-bit. Returns the seconds, or None when unreadable."""
    import numpy as np
    import soundfile as sf
    from math import gcd
    from scipy.signal import resample_poly

    try:
        x, sr = sf.read(src, dtype="float32", always_2d=True)
    except Exception:
        return None
    if x.size == 0 or sr <= 0:
        return None
    x = x.mean(axis=1)
    if sr != RATE:
        g = gcd(RATE, int(sr))
        x = resample_poly(x, RATE // g, int(sr) // g).astype(np.float32)
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    if not np.isfinite(peak) or peak <= 0:
        return None
    if peak > 0.99:
        x = x * (0.99 / peak)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    sf.write(dst, x, RATE, subtype="PCM_16")
    return len(x) / RATE


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--meta", required=True)
    ap.add_argument("--wavs", required=True, help="folder with <code>/<id>.wav (the 'wav' field is relative to it)")
    ap.add_argument("--code", required=True, help="speaker code, e.g. KYO")
    ap.add_argument("--out", required=True)
    ap.add_argument("--min-s", type=float, default=2.0)
    ap.add_argument("--max-s", type=float, default=15.0)
    ap.add_argument("--require-asr", action="store_true", help="keep only rows the CPU recogniser confirmed")
    ap.add_argument("--short-s", type=float, default=0.0,
                    help="clips shorter than this (but >= --min-s) form their own group 'short' (interjections: ああ, なに？); 0 = off")
    ap.add_argument("--min-group", type=int, default=20)
    ap.add_argument("--limit", type=int, default=0, help="keep at most N rows (0 = all), for a smoke run")
    a = ap.parse_args()

    if inside_repo(a.out):
        print("refusing to write inside the repository", file=sys.stderr)
        return 2
    rows = [r for r in load_meta(a.meta) if r.get("code") == a.code]
    why = collections.Counter()
    keep = []
    for r in rows:
        text = str(r.get("text") or "").strip()
        dur = r.get("dur_s")
        if r.get("exclude"):
            why["excluded:" + str(r["exclude"][0])] += 1
        elif not text:
            why["empty_text"] += 1
        elif not isinstance(dur, (int, float)) or not (a.min_s <= dur <= a.max_s):
            why["length"] += 1
        elif isinstance(r.get("asr"), dict) and r["asr"].get("ok") is False:
            why["asr_mismatch"] += 1
        elif a.require_asr and not isinstance(r.get("asr"), dict):
            why["not_asr_checked"] += 1
        else:
            keep.append(r)
    if a.limit > 0:
        keep = keep[: a.limit]

    counts = collections.Counter((r.get("emotion") or "neutral") for r in keep)
    big = {k for k, v in counts.items() if v >= a.min_group}
    out_rows, secs = [], 0.0
    for r in keep:
        rel = r.get("wav")
        if not isinstance(rel, str) or ".." in rel.replace("\\", "/").split("/"):
            why["bad_path"] += 1
            continue
        src = os.path.join(a.wavs, rel)
        dst = os.path.join(a.out, "wavs", str(r["id"]) + ".wav")
        s = to_24k(src, dst)
        if s is None:
            why["unreadable"] += 1
            continue
        emo = r.get("emotion") or "neutral"
        secs += s
        group = emo if emo in big else "neutral"
        if a.short_s > 0 and s < a.short_s:
            group = "short"
        out_rows.append({"id": r["id"], "audio": dst.replace("\\", "/"), "text": str(r["text"]).strip(),
                         "group": group, "dur_s": round(s, 3), "emotion": emo})
    # a 'short' group with too few clips has no style of its own: back to the ordinary group
    if sum(1 for o in out_rows if o["group"] == "short") < a.min_group:
        for o in out_rows:
            if o["group"] == "short":
                o["group"] = o["emotion"] if o["emotion"] in big else "neutral"

    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "raw.jsonl"), "w", encoding="utf-8") as f:
        for o in out_rows:
            f.write(json.dumps(o, ensure_ascii=False) + "\n")
    report = {"code": a.code, "rows_in": len(rows), "rows_out": len(out_rows), "minutes": round(secs / 60, 1),
              "dropped": dict(why), "groups": dict(collections.Counter(o["group"] for o in out_rows))}
    with open(os.path.join(a.out, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
