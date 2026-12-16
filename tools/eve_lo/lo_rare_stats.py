#!/usr/bin/env python3
"""Rare-emotion gap statistics for the P2 model (EVE The Lost One): per speaker (KYO / KEN) and emotion, how many
recorded clips (labelled / usable in training / in a style vector) and how many synthesized lines of the 29 episodes.

    G:/Gtemp/sbv2/.venv/Scripts/python.exe -X utf8 lo_rare_stats.py --out E:/filmcraft_JPN/lostone_out/train/p2_rare

Writes stats.json and stats.md (game text is not included, only ids and counts). Read-only on every input.
"""
from __future__ import annotations

import argparse
import collections
import glob
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import lo_train_data as TD  # noqa: E402

LO = "E:/filmcraft_JPN/lostone_out"
WORK = "G:/Gtemp/lostone_work_p2_engine"
EMOS = ["neutral", "calm", "happy", "angry", "surprised", "sad", "question", "tense", "sarcastic", "whisper"]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=f"{LO}/train/p2_rare")
    a = ap.parse_args(argv)
    rec = TD.load_json(f"{LO}/emotion/labels_recorded.json", {})["lines"]
    meta = {r["id"]: r for r in TD.read_jsonl("G:/Gtemp/lostone_train/dataset/meta.jsonl")}
    stat = {"recorded": {}, "synth": {}}
    for code in ("KYO", "KEN"):
        d = collections.defaultdict(lambda: {"labelled": 0, "usable": 0, "conf_lt_0.7": 0, "dur_s": 0.0})
        for k, v in rec.items():
            if v.get("speaker") != code:
                continue
            g = d[v["label"]]
            g["labelled"] += 1
            if (v.get("confidence") or 1) < 0.7:
                g["conf_lt_0.7"] += 1
            m = meta.get(k.upper()) or meta.get(k)
            if m and TD.usable(m)[0]:
                g["usable"] += 1
                g["dur_s"] += float(m.get("dur_s") or 0)
        stat["recorded"][code] = {e: dict(d[e], dur_s=round(d[e]["dur_s"], 1)) for e in EMOS if e in d}
    # styles actually trained / styled
    st = TD.load_json("G:/Gtemp/lostone_train/dataset/p2_all/styles.json", {})
    stat["style_clips"] = {s: len(f) for s, f in (st.get("styles") or {}).items() if s.startswith(("KYO_", "KEN_"))}
    # synthesized lines
    rows = []
    for p in sorted(glob.glob(f"{WORK}/ep*/ep*.07-voices.fcscript.json")):
        ep = int(os.path.basename(p)[2:4])
        sc = TD.load_json(p, {})
        for s in sc.get("scenes") or []:
            for l in s.get("lines") or []:
                ins = l.get("instruct") or ""
                if not ins.startswith("sbv2:"):
                    continue
                kv = dict(x.split("=", 1) for x in ins[5:].split(";") if "=" in x)
                code = kv.get("style", "_").split("_", 1)[0]
                rows.append({"ep": ep, "id": l.get("id"), "code": code, "emotion": l.get("emotion"),
                             "int": l.get("emotionIntensity"), "style": kv.get("style"), "w": kv.get("w"),
                             "speaker": l.get("speaker"), "chars": len(l.get("text") or "")})
    labs = TD.load_json(f"{LO}/emotion/labels_synth.json", {})["lines"]
    for r in rows:
        r["source"] = (labs.get(r["id"]) or {}).get("source")
        r["conf"] = (labs.get(r["id"]) or {}).get("confidence")
    for code in ("KYO", "KEN"):
        d = collections.defaultdict(lambda: collections.Counter())
        for r in rows:
            if r["code"] != code:
                continue
            g = d[r["emotion"]]
            g["n"] += 1
            g["src_" + str(r["source"])] += 1
            if r["conf"] is not None and r["conf"] < 0.7:
                g["conf_lt_0.7"] += 1
            g["chars"] += r["chars"]
            g["int" + str(r["int"])] += 1
            if r["speaker"].startswith("narrator"):
                g["narration"] += 1
        stat["synth"][code] = {e: dict(d[e]) for e in EMOS if e in d}
    stat["synth_other_codes"] = dict(collections.Counter(r["code"] for r in rows if r["code"] not in ("KYO", "KEN")))
    stat["synth_total"] = len(rows)
    os.makedirs(a.out, exist_ok=True)
    with io.open(os.path.join(a.out, "stats.json"), "w", encoding="utf-8") as f:
        json.dump(stat, f, ensure_ascii=False, indent=1)
    with io.open(os.path.join(a.out, "synth_lines.json"), "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False)
    # markdown
    out = []
    for code in ("KYO", "KEN"):
        out.append(f"\n## {code}\n\n| 感情 | 録音(ラベル) | 学習に使えた | 低確信 | 合成行(29話) | うち分類器 | うち narration |\n|---|---:|---:|---:|---:|---:|---:|")
        for e in EMOS:
            r = stat["recorded"][code].get(e, {})
            s = stat["synth"][code].get(e, {})
            out.append(f"| {e} | {r.get('labelled', 0)} | {r.get('usable', 0)} | {r.get('conf_lt_0.7', 0)} | {s.get('n', 0)} | {s.get('src_clf', 0)} | {s.get('narration', 0)} |")
    out.append("\nstyle clips: " + json.dumps(stat["style_clips"]))
    print("\n".join(out))
    print("other codes:", stat["synth_other_codes"], "total", stat["synth_total"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
