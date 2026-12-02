#!/usr/bin/env python3
"""Intonation experiment for the TFA synthesized lines (episode 1): same lines, many settings, blind listening page.

Run with the Qwen3-TTS venv Python (librosa, pyopenjtalk, soundfile are there):
  E:\\Zfilmcraft_JPN\\tools\\qwen3-tts\\.venv\\Scripts\\python.exe -X utf8 tfa_intonation_bench.py <command> ...

Commands
  prep                      lines.json (13 lines x text variants F/E/G/H), refs (A current, B1, B2, C) + their own pitch numbers
  render --variant NAME     synthesize one variant from variants.json (one GPU process; takes the tts_bench GPU lock)
  analyze                   two recognisers + acoustics for every wav (tts_bench/analyze.py), contours, seed correlation
  page                      listen.html + listen_key.json (names hidden) + metrics.json
Everything lives under G:\\Gtemp\\tfa_work\\intonation\\ (scratch R:\\tfa). Nothing here touches the production runner.
Game text and audio stay on G:/E: and are never copied into the repository.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
OUT = r"G:\Gtemp\tfa_work\intonation"
BENCH = r"E:\Zfilmcraft_JPN\tools\tts_bench"
HELPER = r"E:\Zfilmcraft_JPN\.claude\worktrees\agent-a5b80674cdae617de\tools\qwen3-tts\filmcraft_tts.py"
SRC_LINES = os.path.join(OUT, "ep01_synth_lines.json")
READINGS = r"E:\filmcraft_JPN\tfa_out\readings\readings_tfa.json"
LOCK = r"G:\Gtemp\tts_bench\gpu.lock"
RUBY = re.compile(r"｜([^｜《》]+)《([^《》]*)》")
# the 12 lines of episode 1 + the line the user named (from the g_start scene)
PICK = ["tfa-k_start-007c", "tfa-k_start-00da", "tfa-k_start-023a", "tfa-k_start-02b0", "tfa-k_start-0567",
        "tfa-k_01off-0062", "tfa-k_01off-05a8", "tfa-k_01off-060f", "tfa-k_01off-0aab", "tfa-k_01off-0d00",
        "tfa-k_01off-0ebb", "tfa-k_01off-0fd6"]
# The game's text never goes in the repository: the extra line and its rewrite live in OUT/local_lines.json
# ({"extra": {id: text}, "gManual": {id: text}}); without that file the bench runs on PICK only.
def _local_lines():
    try:
        with open(os.path.join(OUT, "local_lines.json"), encoding="utf-8") as f:
            d = json.load(f)
        return dict(d.get("extra") or {}), dict(d.get("gManual") or {})
    except (OSError, ValueError, AttributeError):
        return {}, {}


EXTRA, G_MANUAL = _local_lines()  # G: a fragment rewritten (synthesis text only) into a complete sentence
# references from 小次郎's recordings (role -> stem in the data folder)
REFS = {"A": None, "B1": "koj12041", "B2": "koj54026", "C": "koj52056"}


def resolve_ruby(s, keep=lambda base: False):
    return RUBY.sub(lambda m: m.group(1) if keep(m.group(1)) else m.group(2), s)


def numeric_base(b):
    return bool(re.search(r"[0-9０-９A-Za-zＡ-Ｚａ-ｚ]", b))


def variants_for(lid, text, reading, words):
    import tfa_readings as TR
    base = reading if reading else (TR.prepare(text, words).get("synth") or "")
    F = resolve_ruby(base)                        # as now: every ruby of the production text
    E = resolve_ruby(base, lambda b: not numeric_base(b))          # kanji kept; kana only for digit / letter readings
    G = G_MANUAL.get(lid) or re.sub(r"…+$", "", re.sub(r"…+(?=.)", "、", F))
    G = re.sub(r"、+", "、", G).rstrip("、")
    H = F.replace("、", " ")                       # half-width space instead of 、
    out = {"F": F}
    for k, v in (("E", E), ("G", G), ("H", H)):
        if v != F:
            out[k] = v
    return out


def read_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def write_json(p, o):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump(o, f, ensure_ascii=False, indent=1)


def contour(path, n=100):
    """Pitch contour (semitones from the median, n points over the voiced span) and summary numbers."""
    import librosa
    import numpy as np
    import soundfile as sf
    w, sr = sf.read(path, dtype="float64", always_2d=True)
    w = np.nan_to_num(w.mean(axis=1))
    if sr != 16000:
        w = librosa.resample(w, orig_sr=sr, target_sr=16000)
    f0, vf, _ = librosa.pyin(w, fmin=60.0, fmax=400.0, sr=16000, frame_length=1024, hop_length=160)
    f0 = np.asarray(f0, dtype="float64")
    ok = np.isfinite(f0) & np.asarray(vf, dtype=bool)
    if ok.sum() < 10:
        return None
    med = float(np.median(f0[ok]))
    st = np.where(ok, 12 * np.log2(np.where(ok, f0, 1.0) / med), np.nan)
    idx = np.flatnonzero(ok)
    st = st[idx[0]: idx[-1] + 1]
    x = np.arange(st.size)
    good = np.isfinite(st)
    full = np.interp(x, x[good], st[good])
    k = 10
    sm = np.convolve(np.pad(full, (k // 2, k - k // 2 - 1), mode="edge"), np.ones(k) / k, mode="valid")
    res = np.interp(np.linspace(0, sm.size - 1, n), np.arange(sm.size), sm)
    v = f0[ok]
    p5, p95 = float(np.percentile(v, 5)), float(np.percentile(v, 95))
    return {"median": med, "p5": p5, "p95": p95, "range": float(12 * math.log2(p95 / p5)),
            "curve": res.tolist(), "std_st": float(np.std(12 * np.log2(v / med)))}


def corr(a, b):
    """Pearson correlation of two contours (None when one is flat)."""
    import numpy as np
    a, b = np.asarray(a), np.asarray(b)
    if a.std() < 1e-6 or b.std() < 1e-6:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def cmd_prep(a):
    import numpy as np
    import librosa
    import soundfile as sf
    import tfa_readings as TR
    import tfa_voices as T
    allw = read_json(READINGS)
    words = TR.Words(allw.get("words", allw) if isinstance(allw, dict) else {})
    src = {x["id"]: x for x in read_json(SRC_LINES)}
    lines = []
    for lid in PICK:
        x = src[lid]
        lines.append({"id": lid, "text": x["text"], "variants": variants_for(lid, x["text"], x.get("reading"), words),
                      "recordedSeconds": x["sec"]})
    for lid, t in EXTRA.items():
        lines.append({"id": lid, "text": t, "variants": variants_for(lid, t, None, words), "recordedSeconds": None})
    write_json(os.path.join(OUT, "lines.json"), lines)
    d = T.Data(T.DEFAULT_ROOT)
    d.assign_codes()
    cur = read_json(r"E:\filmcraft_JPN\tfa_out\voices\voice_refs.json")["koj"]
    os.makedirs(os.path.join(OUT, "refs"), exist_ok=True)
    cur_w, _ = sf.read(cur["refAudio"], dtype="float64")
    target_rms = float(np.sqrt(np.mean(cur_w ** 2)))
    refs = {}
    for role, stem in REFS.items():
        if stem is None:
            wav, text, how = cur["refAudio"], cur["refText"], "production reference koj_single2"
        else:
            rows = [x for x in d.rows if x["voice"].lower() == stem]
            r = rows[0]
            text = T.strip_parens(r["text"])
            if T.norm_text(text) not in d.pairs.get(stem, {T.norm_text(text)}):
                raise SystemExit(f"{stem}: the two tables disagree")
            w, sr = sf.read(d.wavs[stem], dtype="float64", always_2d=True)
            w = w.mean(axis=1)
            if sr != 24000:
                w = librosa.resample(w, orig_sr=sr, target_sr=24000)
            w = np.clip(w * (target_rms / max(1e-9, float(np.sqrt(np.mean(w ** 2))))), -0.99, 0.99)
            wav = os.path.join(OUT, "refs", f"{role}_{stem}.wav")
            sf.write(wav, w, 24000, subtype="PCM_16")
            how = f"recording {stem} ({r['scene']})"
        c = contour(wav)
        refs[role] = {"wav": wav, "text": text, "seconds": round(sf.info(wav).duration, 2), "how": how,
                      "f0Median": round(c["median"], 1), "rangeSemitones": round(c["range"], 1),
                      "stdSemitones": round(c["std_st"], 2), "endsWith": text[-1],
                      "isQuestion": bool(re.search(r"[？?]", text)), "hasEllipsis": bool(re.search(r"[…‥]", text))}
    write_json(os.path.join(OUT, "refs.json"), refs)
    print(json.dumps(refs, ensure_ascii=False, indent=1))
    print(len(lines), "lines;", sum(len(l["variants"]) for l in lines), "texts")


def gpu_used():
    r = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True)
    return int(r.stdout.split()[0])


def load_variants():
    p = os.path.join(OUT, "variants.json")
    return read_json(p) if os.path.isfile(p) else {}


def cmd_render(a):
    """variants.json: name -> {engine, ref?, text (F/E/G/H), seed?, speaker?, instruct?, gpu?}"""
    spec = load_variants()[a.variant]
    lines = read_json(os.path.join(OUT, "lines.json"))
    refs = read_json(os.path.join(OUT, "refs.json"))
    odir = os.path.join(OUT, "wav", a.variant)
    os.makedirs(odir, exist_ok=True)
    jobs = []
    for l in lines:
        t = l["variants"].get(spec.get("text", "F"))
        if not t:
            continue
        j = {"id": l["id"], "text": t, "out": os.path.join(odir, l["id"] + ".wav"), "language": "ja"}
        if spec.get("ref"):
            r = refs[spec["ref"]]
            j["refAudio"] = r["wav"]
            if not spec.get("noText"):          # no transcript: the helper uses the speaker embedding alone (x-vector only)
                j["refText"] = r["text"]
        for k in ("speaker", "instruct"):
            if spec.get(k):
                j[k] = spec[k]
        jobs.append(j)
    jp = os.path.join(OUT, "jobs", a.variant + ".jsonl")
    os.makedirs(os.path.dirname(jp), exist_ok=True)
    with open(jp, "w", encoding="utf-8", newline="\n") as f:
        for j in jobs:
            f.write(json.dumps(j, ensure_ascii=False) + "\n")
    desc = read_json(os.path.join(BENCH, "engines", spec["engine"] + ".json"))
    cmd = [desc["python"], "-X", "utf8", desc["script"], "--jobs", jp, "--seed", str(spec.get("seed", 1))] + desc.get("args", [])
    if spec["engine"].startswith("qwen3"):
        cmd += ["--helper", HELPER]
    env = dict(os.environ)
    env.update(desc.get("env", {}))
    env["PYTHONIOENCODING"] = "utf-8"
    gpu = spec.get("gpu", True)
    if gpu:
        if gpu_used() > 3000 + (a.slack or 0):
            print("GPU busy:", gpu_used(), "MiB")
            return 3
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"tfa_intonation_bench {a.variant} {time.ctime()}".encode())
            os.close(fd)
        except FileExistsError:
            print("gpu.lock exists")
            return 3
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=desc.get("cwd") or None, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    finally:
        if gpu and os.path.exists(LOCK):
            os.remove(LOCK)
    res = []
    for x in p.stdout.splitlines():
        if x.startswith("{"):
            try:
                res.append(json.loads(x))
            except ValueError:
                pass
    ok = [r for r in res if r.get("ok") is True and "id" in r]
    done = [r for r in res if r.get("done")]
    meta = {"variant": a.variant, "spec": spec, "lines": len(jobs), "ok": len(ok),
            "failed": [r for r in res if "error" in r], "wallSeconds": round(time.time() - t0, 1),
            "loadSeconds": done[0].get("loadSeconds") if done else None,
            "synthSeconds": round(sum(r.get("elapsed", 0) for r in ok), 1),
            "audioSeconds": round(sum(r.get("seconds", 0) for r in ok), 1)}
    write_json(os.path.join(OUT, "jobs", a.variant + ".result.json"), meta)
    print(json.dumps(meta, ensure_ascii=False))
    if not ok:
        print(p.stderr[-1500:])
    return 0


# ---------------------------------------------------------------------------------------------- analysis
PY_QWEN = r"E:\Zfilmcraft_JPN\tools\qwen3-tts\.venv\Scripts\python.exe"
ANALYZE = os.path.join(BENCH, "analyze.py")
PROD_TTS = r"G:\Gtemp\tfa_work\ep01\tts"
SECTIONS = {
    "s1": {"title": "1. 参照音声と書き起こし", "cols": ["prod", "q_A_s1", "q_B1_s1", "q_B2_s1", "q_C_s1", "q_xvecA", "q_xvecC"]},
    "s2": {"title": "2. 文の書き方(同じ参照、同じ乱数)", "cols": ["q_A_s1", "q_A_E", "q_A_G", "q_A_H"]},
    "s3": {"title": "3. 別のエンジン(アクセント辞書つきを含む)", "cols": ["q_A_s1", "q_C_s1", "iro_A", "iro_C", "gsv_B1", "gsv_C", "vv_genno", "vv_aoyama", "q_custom"]},
    "s4": {"title": "4. 乱数の違い(同じ設定、乱数だけ変える)", "cols": ["q_A_s1", "q_A_s2", "q_A_s3", "q_C_s1", "q_C_s2", "q_B1_s1", "q_B1_s2"]},
}


def wav_dirs():
    """variant -> {line id -> wav}; the production wavs of episode 1 count as variant prod."""
    out = {}
    base = os.path.join(OUT, "wav")
    for v in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        d = os.path.join(base, v)
        out[v] = {f[:-4]: os.path.join(d, f) for f in os.listdir(d) if f.endswith(".wav")}
    ids = [l["id"] for l in read_json(os.path.join(OUT, "lines.json"))]
    out["prod"] = {i: os.path.join(PROD_TTS, i + ".wav") for i in ids if os.path.isfile(os.path.join(PROD_TTS, i + ".wav"))}
    return out


def cmd_analyze(a):
    """recognisers (GPU, one process) -> raw.jsonl; then PER against the pyopenjtalk reading of the text sent."""
    lines = {l["id"]: l for l in read_json(os.path.join(OUT, "lines.json"))}
    specs = load_variants()
    jobs = []
    for v, m in wav_dirs().items():
        for lid, w in m.items():
            jobs.append({"key": f"{v}/{lid}", "wav": w, "norm": os.path.join(OUT, "norm", v, lid + ".wav")})
    for role, r in read_json(os.path.join(OUT, "refs.json")).items():
        jobs.append({"key": f"REF/{role}", "wav": r["wav"]})
    jp = os.path.join(OUT, "analyze_jobs.jsonl")
    with open(jp, "w", encoding="utf-8", newline="\n") as f:
        for j in jobs:
            f.write(json.dumps(j, ensure_ascii=False) + "\n")
    raw = os.path.join(OUT, "raw.jsonl")
    if not a.skip_asr:
        if gpu_used() > 3000:
            print("GPU busy")
            return 3
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, b"tfa_intonation_bench analyze")
            os.close(fd)
        except FileExistsError:
            print("gpu.lock exists")
            return 3
        try:
            p = subprocess.run([PY_QWEN, "-X", "utf8", ANALYZE, "--jobs", jp, "--out", raw, "--device", "cuda:0"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
        finally:
            if os.path.exists(LOCK):
                os.remove(LOCK)
        print(p.stdout[-300:], p.stderr[-300:])
    rawd = {}
    with open(raw, encoding="utf-8") as f:
        for x in f:
            try:
                r = json.loads(x)
                rawd[r["key"]] = r
            except ValueError:
                pass
    import pyopenjtalk
    sys.path.insert(0, BENCH)
    from benchlib.kana import phonemes as kana_ph, morae

    def per(ref, hyp):
        if not ref:
            return None
        prev = list(range(len(hyp) + 1))
        for i, rc in enumerate(ref, 1):
            cur = [i]
            for j, hc in enumerate(hyp, 1):
                cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rc != hc)))
            prev = cur
        return prev[-1] / len(ref)
    refsd = read_json(os.path.join(OUT, "refs.json"))
    rows = []
    for key, r in rawd.items():
        v, lid = key.split("/", 1)
        if v == "REF":
            text = refsd[lid]["text"]
        elif v == "prod":
            text = lines[lid]["variants"]["F"]
        else:
            t = specs.get(v, {}).get("text", "F")
            text = lines[lid]["variants"].get(t) or lines[lid]["variants"]["F"]
        exp_kana = pyopenjtalk.g2p(text, kana=True)
        exp_ph, _, _ = kana_ph(exp_kana)
        row = {"variant": v, "id": lid, "error": r.get("error")}
        if "error" not in r:
            row.update({"perCtc": per(exp_ph, r.get("ctcPh") or []), "perWhisper": per(exp_ph, r.get("whisperPh") or []),
                        "seconds": r.get("seconds"), "speechSeconds": r.get("speechSeconds"),
                        "f0Median": r.get("f0Median"), "lufs": r.get("lufs"), "morae": morae(exp_kana),
                        "whisper": r.get("whisper"), "text": text})
            if row["speechSeconds"]:
                row["moraPerSec"] = row["morae"] / row["speechSeconds"]
        rows.append(row)
    curves = {}
    for v, m in wav_dirs().items():
        for lid, w in m.items():
            try:
                c = contour(w)
            except Exception:  # noqa: BLE001
                c = None
            if c:
                curves[f"{v}/{lid}"] = c
    for row in rows:
        c = curves.get(f"{row['variant']}/{row['id']}")
        if c:
            row["stdSemitones"] = c["std_st"]
            row["rangeP5P95"] = c["range"]

    def med(xs):
        xs = sorted(x for x in xs if x is not None)
        return round(xs[len(xs) // 2], 2) if xs else None

    def mean(xs):
        xs = [x for x in xs if x is not None]
        return round(sum(xs) / len(xs), 3) if xs else None
    summ = {}
    for v in sorted({r["variant"] for r in rows if r["variant"] != "REF"}):
        rs = [r for r in rows if r["variant"] == v and not r.get("error")]
        summ[v] = {"n": len(rs), "rangeMedian": med([r.get("rangeP5P95") for r in rs]), "stdMedian": med([r.get("stdSemitones") for r in rs]),
                   "moraPerSec": med([r.get("moraPerSec") for r in rs]), "perCtc": mean([r.get("perCtc") for r in rs]),
                   "perWhisper": mean([r.get("perWhisper") for r in rs]),
                   "suspect": sum(1 for r in rs if r.get("perCtc") is not None and r.get("perWhisper") is not None
                                  and min(r["perCtc"], r["perWhisper"]) > 0.2),
                   "f0Median": med([r.get("f0Median") for r in rs])}

    def pair_corr(v1, v2):
        cs = []
        for lid in {r["id"] for r in rows}:
            c1, c2 = curves.get(f"{v1}/{lid}"), curves.get(f"{v2}/{lid}")
            if c1 and c2:
                x = corr(c1["curve"], c2["curve"])
                if x is not None:
                    cs.append(x)
        return {"n": len(cs), "median": med(cs), "min": round(min(cs), 2) if cs else None}
    pairs = {}
    for g in (["q_A_s1", "q_A_s2", "q_A_s3"], ["q_C_s1", "q_C_s2"], ["q_B1_s1", "q_B1_s2"]):
        for i in range(len(g)):
            for j in range(i + 1, len(g)):
                pairs[f"{g[i]} vs {g[j]}"] = pair_corr(g[i], g[j])
    for x, y in (("q_A_s1", "q_C_s1"), ("q_A_s1", "q_B1_s1"), ("q_A_s1", "prod"), ("q_A_s1", "q_xvecA"), ("q_A_s1", "q_A_E"), ("q_A_s1", "q_A_H")):
        pairs[f"{x} vs {y}"] = pair_corr(x, y)
    rec = os.path.join(OUT, "recorded_ranges.json")
    if not os.path.isfile(rec):
        import tfa_voices as T
        d = T.Data(T.DEFAULT_ROOT)
        d.assign_codes()
        st = T.stems_of(d)
        pool = [p for p in T.code_pool(d, st, "koj") if 3 <= (T.wav_seconds(p["path"]) or 0) <= 9][::12][:40]
        rs = []
        for p in pool:
            try:
                c = contour(p["path"])
            except Exception:  # noqa: BLE001
                c = None
            if c:
                rs.append(round(c["range"], 1))
        write_json(rec, {"n": len(rs), "ranges": rs})
    recd = read_json(rec)
    metrics = {"variants": summ, "pairs": pairs, "rows": rows, "recordedRanges": recd,
               "recordedRangeMedian": med(recd["ranges"]), "refs": refsd}
    write_json(os.path.join(OUT, "metrics.json"), metrics)
    print(json.dumps({"variants": summ, "pairs": pairs, "recordedRangeMedian": metrics["recordedRangeMedian"]}, ensure_ascii=False, indent=1))
    return 0


def cmd_page(a):
    import random
    import shutil
    lines = read_json(os.path.join(OUT, "lines.json"))
    wd = wav_dirs()
    rng = random.Random(20261113)
    key = {}
    shutil.rmtree(os.path.join(OUT, "audio"), ignore_errors=True)
    sections = []
    for sid, sec in SECTIONS.items():
        cols = [c for c in sec["cols"] if c in wd and wd[c]]
        order = cols[:]
        rng.shuffle(order)
        letters = {c: chr(65 + i) for i, c in enumerate(order)}
        key[sid] = {letters[c]: c for c in order}
        rows = []
        for n, l in enumerate(lines, 1):
            cells = []
            for c in sorted(cols, key=lambda c: letters[c]):
                src = os.path.join(OUT, "norm", c, l["id"] + ".wav")
                if not os.path.isfile(src):
                    src = wd[c].get(l["id"])
                if not src or not os.path.isfile(src):
                    cells.append({"label": letters[c], "audio": None})
                    continue
                rel = f"audio/{sid}/{letters[c]}_{n:02d}.wav"
                os.makedirs(os.path.join(OUT, "audio", sid), exist_ok=True)
                shutil.copyfile(src, os.path.join(OUT, rel))
                cells.append({"label": letters[c], "audio": rel})
            rows.append({"n": n, "text": l["text"], "cells": cells})
        sections.append({"id": sid, "title": sec["title"], "labels": sorted(letters.values()), "rows": rows})
    write_json(os.path.join(OUT, "listen_key.json"), {"note": "Do not open before listening. Letters differ per section.",
                                                      "key": key, "variants": load_variants()})
    pn = os.path.join(OUT, "page_note.html")
    note = open(pn, encoding="utf-8").read() if os.path.isfile(pn) else ""
    html = PAGE.replace("__DATA__", json.dumps(sections, ensure_ascii=False)).replace("__NOTE__", note)
    with open(os.path.join(OUT, "listen.html"), "w", encoding="utf-8", newline="\n") as f:
        f.write(html)
    print("listen.html written;", sum(len(s["rows"]) for s in sections), "rows")
    return 0


PAGE = """<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>小次郎の抑揚 聞き比べ(目隠し)</title>
<style>:root{--bg:#fff;--fg:#1d2430;--mut:#667;--line:#d8dde6;--acc:#2456c8;--card:#f5f7fb}
@media(prefers-color-scheme:dark){:root{--bg:#14171c;--fg:#e6e9ef;--mut:#9aa3b2;--line:#2c323c;--acc:#7aa2ff;--card:#1c2027}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.6 system-ui,"Yu Gothic",sans-serif}
main{max-width:1180px;margin:0 auto;padding:16px}h1{font-size:20px}h2{font-size:17px;margin:28px 0 6px;border-bottom:1px solid var(--line);padding-bottom:4px}
.note{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 14px;margin:10px 0;color:var(--mut)}
.row{border:1px solid var(--line);border-radius:8px;padding:8px 12px;margin:10px 0}.txt{font-weight:600;margin-bottom:6px}
.cells{display:flex;flex-wrap:wrap;gap:8px}.cell{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:6px 8px;min-width:210px;flex:1 1 210px}
.cell b{color:var(--acc)}audio{width:100%;height:32px}select,label{font-size:13px}button{font:inherit;padding:4px 10px;border-radius:6px;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer}
</style></head><body><main>
<h1>小次郎の抑揚 聞き比べ(目隠し)</h1>
<div class="note">どの列がどの設定かは伏せてあります(対応は listen_key.json。聞き終わるまで開かないこと)。音量は -23 LUFS にそろえた写しです。
各セルで「自然さ(1 悪い〜5 良い)」と「方言っぽい」を付けると、このブラウザに保存されます。最後の「採点を書き出す」で JSON が出ます。
列の文字は節ごとに別です(節1の B と節2の B は別物)。自動では測れない部分を、耳で決めるための表です。</div>
__NOTE__
<div id="app"></div><p><button id="exp">採点を書き出す</button> <button id="clr">採点を消す</button></p><pre id="out"></pre>
<script>
const S=__DATA__;let st={};try{st=JSON.parse(localStorage.getItem('tfa_into')||'{}')}catch(e){}
function save(){try{localStorage.setItem('tfa_into',JSON.stringify(st))}catch(e){}}
const app=document.getElementById('app');
for(const s of S){const h=document.createElement('h2');h.textContent=s.title+'(列 '+s.labels.join(' ')+')';app.append(h);
 for(const r of s.rows){const d=document.createElement('div');d.className='row';
  d.innerHTML='<div class="txt">'+r.n+'. '+r.text.replace(/&/g,'&amp;').replace(/</g,'&lt;')+'</div>';
  const c=document.createElement('div');c.className='cells';
  for(const x of r.cells){const k=s.id+'|'+r.n+'|'+x.label;const v=st[k]||{};const e=document.createElement('div');e.className='cell';
   e.innerHTML='<b>'+x.label+'</b> '+(x.audio?'<audio controls preload="none" src="'+x.audio+'"></audio>':'(なし: 同じ文)')+
   '<br><select><option value="">自然さ</option>'+[1,2,3,4,5].map(n=>'<option'+(v.s==n?' selected':'')+'>'+n+'</option>').join('')+'</select> <label><input type="checkbox"'+(v.d?' checked':'')+'> 方言っぽい</label>';
   const sel=e.querySelector('select'),cb=e.querySelector('input');
   sel.onchange=()=>{st[k]=Object.assign(st[k]||{},{s:sel.value});save()};cb.onchange=()=>{st[k]=Object.assign(st[k]||{},{d:cb.checked});save()};
   c.append(e)}
  d.append(c);app.append(d)}}
document.getElementById('exp').onclick=()=>{document.getElementById('out').textContent=JSON.stringify(st,null,1)};
document.getElementById('clr').onclick=()=>{if(confirm('採点を消しますか')){st={};save();location.reload()}};
</script></main></body></html>"""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("prep")
    r = sp.add_parser("render")
    r.add_argument("--variant", required=True)
    r.add_argument("--slack", type=int, default=0, help="extra MiB of GPU use tolerated")
    an = sp.add_parser("analyze")
    an.add_argument("--skip-asr", action="store_true")
    sp.add_parser("page")
    a = ap.parse_args(argv)
    fn = {"prep": cmd_prep, "render": cmd_render}.get(a.cmd) or globals().get("cmd_" + a.cmd)
    if fn is None:
        print("not written yet")
        return 2
    return fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
