#!/usr/bin/env python3
"""Tuning experiment for the VOICEVOX -> Seed-VC chain on the 13 intonation-test lines of 小次郎.

Runs tfa_vc_batch.py once per profile (VOICEVOX intonation/pause, reference, diffusion steps) on the same 13 lines and
scores every result with tfa_vc_qa.py: speaker closeness (CAM++), pitch-contour correlation with the VOICEVOX source and
with the REAL recording of the same line, pitch range. The Qwen3 outputs of the earlier experiment are scored the same
way. Nothing measures naturalness: it narrows what is worth listening to.

  python tfa_vc_tune.py all        (run with the Qwen3 venv python; GPU through the tts_bench lock)
  python tfa_vc_tune.py score      (only re-score what exists)
Workspace: G:\\Gtemp\\tfa_work\\vc_tune ; report: report.md / results.json there.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
OLD = r"G:\Gtemp\tfa_work\intonation"
WS = r"G:\Gtemp\tfa_work\vc_tune"
SEEDVC_PY = r"G:\Gtemp\tts_bench\engines\seedvc\.venv\Scripts\python.exe"
REF_B1 = os.path.join(OLD, "refs", "B1_koj12041.wav")
REF_C = os.path.join(OLD, "refs", "C_koj52056.wav")
EXTRA = r"E:\filmcraft_JPN\tfa_out\voices\refs\koj\koj_single3.wav"

# name: (voicevox queryParams, ref key, steps, cfg)
PROFILES = {
    "p0_base": ({}, "B1", 25, 0.7),                                   # what the first-episode VC build used
    "p1_int125": ({"intonationScale": 1.25}, "B1", 25, 0.7),
    "p2_int125_long": ({"intonationScale": 1.25}, "LONG", 25, 0.7),
    "p3_int125_long_s50": ({"intonationScale": 1.25}, "LONG", 50, 0.7),
    "p4_int150_long": ({"intonationScale": 1.5, "pauseLengthScale": 1.2}, "LONG", 25, 0.7),
}


def read_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def write_json(p, o):
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump(o, f, ensure_ascii=False, indent=1)


def make_long_ref():
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly

    parts = []
    for p in (REF_B1, REF_C, EXTRA):
        if not os.path.isfile(p):
            continue
        w, sr = sf.read(p, dtype="float32", always_2d=True)
        y = w.mean(axis=1)
        if sr != 24000:
            from math import gcd
            g = gcd(24000, sr)
            y = resample_poly(y, 24000 // g, sr // g)
        parts += [y.astype("float32"), np.zeros(int(0.25 * 24000), dtype="float32")]
    out = os.path.join(WS, "refs", "koj_long.wav")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    sf.write(out, np.concatenate(parts), 24000, subtype="PCM_16")
    return out, sum(len(p) for p in parts) / 24000.0


def make_script():
    lines = read_json(os.path.join(OLD, "lines.json"))
    sc = {"scenes": [{"lines": [{"id": l["id"], "speaker": "kojiro", "text": l["text"], "reading": l["variants"]["F"]}
                                for l in lines]}]}
    p = os.path.join(WS, "tune_script.json")
    write_json(p, sc)
    return p, [l["id"] for l in lines]


def run_profile(name, spec, script, longref):
    qp, ref, steps, cfg = spec
    out = os.path.join(WS, name)
    if os.path.isfile(os.path.join(out, "manifest.json")):
        return out
    prof = {"voicevox": {"queryParams": qp, "emotion": True}, "seedvc": {"steps": steps, "cfg": cfg},
            "qa": {"enabled": False}, "retry": [], "post": {"enabled": False}}
    pp, mp = os.path.join(WS, name + ".profile.json"), os.path.join(WS, name + ".map.json")
    write_json(pp, prof)
    write_json(mp, {"kojiro": {"voicevox": "玄野武宏/ノーマル", "ref": longref if ref == "LONG" else REF_B1, "refText": ""}})
    r = subprocess.run([sys.executable, "-X", "utf8", os.path.join(HERE, "tfa_vc_batch.py"), "--script", script, "--out", out,
                        "--voice-map", mp, "--profile", pp, "--skip-asr"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    sys.stderr.write(r.stderr[-400:])
    return out


def score(sets, ids):
    """sets: {name: dir of wavs}; scores each with the real recording of the same line as the intonation reference."""
    jobs = []
    for name, d in sets.items():
        for i in ids:
            vc = os.path.join(d, i + ".wav")
            if os.path.isfile(vc):
                real = os.path.join(OLD, "norm", "prod", i + ".wav")
                jobs.append({"id": f"{name}/{i}", "vc": vc, "real": real if os.path.isfile(real) else None})
    jp, op = os.path.join(WS, "tune_qa_jobs.jsonl"), os.path.join(WS, "tune_qa.jsonl")
    with open(jp, "w", encoding="utf-8", newline="\n") as f:
        for j in jobs:
            f.write(json.dumps(j, ensure_ascii=False) + "\n")
    r = subprocess.run([SEEDVC_PY, "-X", "utf8", os.path.join(HERE, "tfa_vc_qa.py"), "--jobs", jp, "--out", op],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        sys.stderr.write(r.stderr[-600:])
    res = {}
    with open(op, encoding="utf-8") as f:
        for ln in f:
            x = json.loads(ln)
            n, _, i = x["id"].partition("/")
            res.setdefault(n, {})[i] = x
    return res


def med(xs):
    xs = sorted(x for x in xs if x is not None)
    return round(xs[len(xs) // 2], 3) if xs else None


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    os.makedirs(WS, exist_ok=True)
    script, ids = make_script()
    longref, long_s = make_long_ref()
    if cmd == "all":
        for n, spec in PROFILES.items():
            run_profile(n, spec, script, longref)
    sets = {"real": os.path.join(OLD, "norm", "prod"), "qwen_A": os.path.join(OLD, "wav", "q_A_s1"),
            "qwen_B1": os.path.join(OLD, "wav", "q_B1_s1"), "voicevox": os.path.join(OLD, "wav", "vv_genno")}
    for n in PROFILES:
        sets[n] = os.path.join(WS, n, "wav")
        sets[n + "_src"] = os.path.join(WS, n, "src")
    res = score(sets, ids)
    rows = {}
    for n, d in res.items():
        v = list(d.values())
        rows[n] = {"n": len(v), "spk": med([x.get("spk") for x in v]), "corrSrc": med([x.get("corrSrc") for x in v]),
                   "corrReal": med([x.get("corrReal") for x in v]), "f0RangeSt": med([x.get("f0RangeSt") for x in v]),
                   "seconds": round(sum(x.get("seconds") or 0 for x in v), 1)}
    write_json(os.path.join(WS, "results.json"), {"longRefSeconds": round(long_s, 1), "rows": rows, "lines": res})
    md = ["# VC tuning (13 lines of 小次郎, medians)", "", f"long reference: {long_s:.1f} s", "",
          "| set | n | spk | corr src | corr real | range (st) | total s |", "|---|---:|---:|---:|---:|---:|---:|"]
    for n, r in rows.items():
        md.append(f"| {n} | {r['n']} | {r['spk']} | {r['corrSrc']} | {r['corrReal']} | {r['f0RangeSt']} | {r['seconds']} |")
    with open(os.path.join(WS, "report.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
