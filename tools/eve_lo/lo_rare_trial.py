#!/usr/bin/env python3
"""Rare-emotion trial for the P2 model (EVE The Lost One): candidate fixes that need no retraining, compared with what
the series uses now, on the same lines, with objective prosody numbers and a listening page.

Steps (each reads / writes under WORK = G:/Gtemp/lostone_work_p2_rare and OUT = E:/filmcraft_JPN/lostone_out/train/p2_rare):

    pick      choose the evaluation lines (KYO happy/question/surprised/angry, KEN the same) from the 29 episodes' scripts
    styles    model_rare/: P2 checkpoint + config + style_vectors.npy extended with extra styles built from recorded
              clips (also the clips the training dropped), see lo_rare_vectors.py
    jobs      jobs_<cand>.jsonl for every candidate x line
    synth     (GPU, sbv2 venv) one process, one job at a time; skips existing WAVs
    embed     (sbv2 venv, CPU) speaker embedding of every synthesized WAV -> timbre drift
    measure   (Qwen3 venv, CPU) pitch/range/level/final contour/duration and the Whisper+CTC misreading check
    report    results.json / results.md (candidate vs the real recordings of that emotion)
    page      listen.html with relative links

Game text and audio stay under OUT / WORK (outside the repository). The engine (AGPL) is only imported from its install.
"""
from __future__ import annotations

import argparse
import collections
import glob
import io
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import lo_train_data as TD  # noqa: E402

LO = "E:/filmcraft_JPN/lostone_out"
OUT = f"{LO}/train/p2_rare"
WORK = "G:/Gtemp/lostone_work_p2_rare"
EPWORK = "G:/Gtemp/lostone_work_p2_engine"
P2 = "G:/Gtemp/sbv2/model_assets/lo_p2_all"
CKPT = "lo_p2_all_e20_s23100.safetensors"
MODEL = f"{WORK}/model_rare"
PY_SBV2 = "G:/Gtemp/sbv2/.venv/Scripts/python.exe"
PY_QWEN = "E:/Zfilmcraft_JPN/tools/qwen3-tts/.venv/Scripts/python.exe"
EVAL = {"KYO": ["happy", "question", "surprised", "angry"], "KEN": ["happy", "question", "surprised", "angry"]}
N_LINES = {"KYO": 12, "KEN": 8}
STYLE_NAME = {"happy": "Happy", "question": "Question", "surprised": "Surprised", "angry": "Angry"}
# inference-side prosody knobs (engine: pitch_scale multiplies the mean F0, intonation_scale the deviation from it,
# length the duration; the first two re-synthesise with WORLD and cost a little quality)
KNOB1 = {"happy": dict(pitch=1.10, intonation=1.20, length=0.96), "surprised": dict(pitch=1.12, intonation=1.20, length=0.94),
         "angry": dict(pitch=1.05, intonation=1.15, length=0.95), "question": dict(pitch=1.0, intonation=1.25, length=0.97)}
KNOB2 = {"happy": dict(pitch=1.22, intonation=1.40, length=0.92), "surprised": dict(pitch=1.25, intonation=1.40, length=0.90),
         "angry": dict(pitch=1.10, intonation=1.30, length=0.92), "question": dict(pitch=1.05, intonation=1.50, length=0.95)}
CANDS = ["N0", "CUR", "CURSPK", "AUG3", "AUG5", "DEB5", "EXE1", "TENSE5", "KNOB1", "KNOB2", "AUGKNOB1", "RISE", "RISE5", "BOR1", "BOR2"]
POST = {"RISE": 3.0, "RISE5": 5.0}          # made from the N0 WAV by `post`, not synthesized
FMIN = {"KYO": 120.0, "KEN": 60.0}


def jload(p, d=None):
    return TD.load_json(p, d)


def jsave(p, o, indent=1):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with io.open(p, "w", encoding="utf-8") as f:
        json.dump(o, f, ensure_ascii=False, indent=indent)


def cos(a, b):
    import numpy as np

    return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-12))


# ------------------------------------------------------------------------------------------------------------ pick
def all_lines():
    p = f"{WORK}/all_lines.json"
    if os.path.isfile(p):
        return jload(p)
    labs = jload(f"{LO}/emotion/labels_synth.json", {})["lines"]
    rows = []
    for sp in sorted(glob.glob(f"{EPWORK}/ep*/ep*.07-voices.fcscript.json")):
        ep = int(os.path.basename(sp)[2:4])
        sc = jload(sp, {})
        for s in sc.get("scenes") or []:
            for l in s.get("lines") or []:
                ins = l.get("instruct") or ""
                if not ins.startswith("sbv2:"):
                    continue
                kv = dict(x.split("=", 1) for x in ins[5:].split(";") if "=" in x)
                lb = labs.get(l["id"], {})
                rows.append({"ep": ep, "id": l["id"], "code": kv["style"].split("_")[0], "speaker": l["speaker"],
                             "emotion": l.get("emotion"), "int": l.get("emotionIntensity"), "source": lb.get("source"),
                             "conf": lb.get("confidence"), "text": l["text"], "reading": l.get("reading") or l["text"],
                             "instruct": ins})
    jsave(p, rows, 0)
    return rows


def cmd_pick(a):
    rows = all_lines()
    rng = random.Random(7)
    chosen = []
    for code, emos in EVAL.items():
        for e in emos:
            pool = [r for r in rows if r["code"] == code and r["emotion"] == e and not r["speaker"].startswith("narrator")
                    and 6 <= len(r["text"]) <= 45]
            good = [r for r in pool if r["source"] in ("llm", "rule")]
            rng.shuffle(good)
            rest = [r for r in pool if r not in good]
            rng.shuffle(rest)
            n = N_LINES[code]
            sel = (good + rest)[:n]
            sel.sort(key=lambda r: (r["ep"], r["id"]))
            chosen += sel
    jsave(f"{WORK}/lines.json", chosen)
    print(collections.Counter((r["code"], r["emotion"], r["source"]) for r in chosen))
    return 0


# ---------------------------------------------------------------------------------------------------------- styles
def length_direction(rows, X, code):
    import numpy as np

    idx = [i for i, r in enumerate(rows) if r["code"] == code and r["emotion"] in ("neutral", "calm")]
    sp = np.array([rows[i]["speech_s"] for i in idx])
    med = np.median(sp)
    short = [i for i, s in zip(idx, sp) if s < med]
    long_ = [i for i, s in zip(idx, sp) if s >= med]
    d = X[short].mean(0) - X[long_].mean(0)
    return d / (np.linalg.norm(d) + 1e-9)


def cmd_styles(a):
    import numpy as np

    os.makedirs(MODEL, exist_ok=True)
    dst = os.path.join(MODEL, CKPT)
    if not os.path.isfile(dst):
        shutil.copyfile(os.path.join(P2, CKPT), dst)
    cfg = jload(os.path.join(P2, "config.json"))
    sv = np.load(os.path.join(P2, "style_vectors.npy"))
    s2i = dict(cfg["data"]["style2id"])
    emb = np.load(f"{WORK}/emb_labelled.npz")
    info = jload(f"{WORK}/emb_labelled.json")
    X = np.stack([emb[r["id"]] for r in info])
    new, meta = [], {}
    for code in ("KYO", "KEN"):
        base = sv[s2i[f"{code}_Neutral"]]
        u = length_direction(info, X, code)
        for e, E in STYLE_NAME.items():
            ids = [i for i, r in enumerate(info) if r["code"] == code and r["emotion"] == e]
            if len(ids) < 3:
                continue
            mean = X[ids].mean(0)
            delta = mean - base
            deb = base + delta - float(delta @ u) * u
            sims = [cos(X[i] - X[ids].mean(0) * 0, mean) for i in ids]
            ex = X[ids[int(np.argmax(sims))]]
            for suffix, vec in (("X", mean), ("D", deb), ("E", ex)):
                name = f"{code}_{E}{suffix}"
                new.append((name, vec))
            meta[f"{code}_{e}"] = {"n_clips": len(ids), "n_usable": sum(1 for i in ids if info[i]["usable"]),
                                   "len_component_of_delta": round(float(delta @ u), 3), "delta_norm": round(float(np.linalg.norm(delta)), 3),
                                   "debiased_delta_norm": round(float(np.linalg.norm(delta - (delta @ u) * u)), 3)}
    # borrowed from the other speakers: the shift of their clips ending in ？ / containing ！ from their own mean (weak
    # labels by punctuation), pooled over the speakers with enough clips, KYO and KEN left out
    cv = np.load(f"{WORK}/clipvec.npy")
    ci = jload(f"{WORK}/clipinfo.json")
    pooled = {}
    for kname, test in (("q", lambda t: t.strip().rstrip("…。").endswith(("？", "?"))), ("ex", lambda t: ("！" in t or "!" in t) and not t.strip().rstrip("…。").endswith(("？", "?")))):
        ds = []
        for code in sorted({c["code"] for c in ci} - {"KYO", "KEN"}):
            idx = [i for i, c in enumerate(ci) if c["code"] == code]
            hit = [i for i in idx if test(ci[i]["text"])]
            if len(idx) >= 40 and len(hit) >= 8:
                ds.append(cv[hit].mean(0) - cv[idx].mean(0))
        if ds:
            pooled[kname] = np.mean(ds, axis=0)
            meta[f"pooled_{kname}"] = {"speakers": len(ds), "delta_norm": round(float(np.linalg.norm(pooled[kname])), 3)}
    for code in ("KYO", "KEN"):
        base = sv[s2i[f"{code}_Neutral"]]
        for lvl, (sx, sq) in {"1": (2.0, 4.0), "2": (4.0, 8.0)}.items():
            if "ex" in pooled:
                new.append((f"{code}_Bor{lvl}X", base + sx * pooled["ex"]))
            if "q" in pooled:
                new.append((f"{code}_Bor{lvl}Q", base + sq * pooled["q"]))
    for name, vec in new:
        s2i[name] = len(sv)
        sv = np.vstack([sv, vec[None, :].astype(np.float32)])
    cfg["data"]["style2id"] = s2i
    cfg["data"]["num_styles"] = len(s2i)
    jsave(os.path.join(MODEL, "config.json"), cfg, 2)
    np.save(os.path.join(MODEL, "style_vectors.npy"), sv.astype(np.float32))
    jsave(f"{WORK}/styles_meta.json", meta)
    print(json.dumps(meta, ensure_ascii=False))
    return 0


# ------------------------------------------------------------------------------------------------------- candidates
def cand_job(c, line):
    """(style, w, centre, knobs) of candidate c for a line."""
    code, e = line["code"], line["emotion"]
    E = STYLE_NAME[e]
    kv = dict(x.split("=", 1) for x in line["instruct"][5:].split(";") if "=" in x)
    cur_style, cur_w = kv["style"], float(kv["w"])
    w5 = 5.0 if line.get("int", 2) != 1 else 4.5
    if c == "N0":
        return f"{code}_Neutral", 1.0, "engine", {}
    if c == "CUR":
        return cur_style, cur_w, kv.get("centre", "engine"), {}
    if c == "CURSPK":
        return cur_style, cur_w, "speaker", {}
    if c == "AUG3":
        return f"{code}_{E}X", 3.0, "engine", {}
    if c == "AUG5":
        return f"{code}_{E}X", w5, "engine", {}
    if c == "DEB5":
        return f"{code}_{E}D", w5, "engine", {}
    if c == "EXE1":
        return f"{code}_{E}E", 1.0, "engine", {}
    if c == "TENSE5":
        return f"{code}_Tense", w5, "engine", {}
    if c in ("BOR1", "BOR2"):
        return f"{code}_{c.title()}{'Q' if e == 'question' else 'X'}", 1.0, "speaker", {}
    if c == "KNOB1":
        return f"{code}_Neutral", 1.0, "engine", KNOB1[e]
    if c == "KNOB2":
        return f"{code}_Neutral", 1.0, "engine", KNOB2[e]
    if c == "AUGKNOB1":
        return f"{code}_{E}X", 3.0, "engine", KNOB1[e]
    raise ValueError(c)


def wav_path(c, line):
    return f"{OUT}/wav/{c}/{re.sub(r'[^0-9A-Za-z_-]', '_', line['id'])}.wav"


def cmd_jobs(a):
    lines = jload(f"{WORK}/lines.json")
    jobs = []
    for c in CANDS:
        for l in lines:
            if c == "TENSE5" and l["emotion"] not in ("surprised",):
                continue
            if c in POST:
                continue
            style, w, centre, kn = cand_job(c, l)
            j = {"id": f"{c}/{l['id']}", "text": l["text"], "reading": l["reading"], "speaker": l["code"], "out": wav_path(c, l),
                 "instruct": f"sbv2:style={style};w={w:g};split=0;centre={centre}"}
            j.update({k: v for k, v in kn.items()})
            jobs.append(j)
    with io.open(f"{WORK}/jobs.jsonl", "w", encoding="utf-8") as f:
        for j in jobs:
            f.write(json.dumps(j, ensure_ascii=False) + "\n")
    print(len(jobs), "jobs")
    return 0


# --------------------------------------------------------------------------------------------------------- synth
def gpu_used_mib():
    try:
        o = subprocess.check_output(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], text=True)
        return int(o.strip().splitlines()[0])
    except Exception:  # noqa: BLE001
        return 0


def rise(wave, fs, st=3.0, tail_s=0.45):
    """The last `tail_s` s of the voiced part rise by up to `st` semitones (WORLD analysis / resynthesis)."""
    import numpy as np
    import pyworld

    x = np.asarray(wave, dtype=np.float64)
    f0, t = pyworld.harvest(x, fs)
    sp = pyworld.cheaptrick(x, f0, t, fs)
    ap = pyworld.d4c(x, f0, t, fs)
    vi = np.flatnonzero(f0 > 0)
    if len(vi) < 10:
        return x
    t_end = t[vi[-1]]
    t0 = t_end - tail_s
    k = np.clip((t - t0) / tail_s, 0.0, 1.0)
    f0 = np.where(f0 > 0, f0 * 2 ** (st * k / 12.0), 0.0)
    return pyworld.synthesize(f0, sp, ap, fs)


def cmd_post(a):
    import numpy as np
    import soundfile as sf

    n = 0
    for l in jload(f"{WORK}/lines.json"):
        if l["emotion"] != "question":
            continue
        for name, st in POST.items():
            src, dst = wav_path("N0", l), wav_path(name, l)
            if not os.path.isfile(src) or (os.path.isfile(dst) and not a.force):
                continue
            x, sr = sf.read(src, dtype="float64")
            y = rise(x, sr, st=st)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            sf.write(dst, np.clip(y, -1, 1), sr, subtype="PCM_16")
            n += 1
    print(n, "RISE files")
    return 0


def cmd_synth(a):
    import time

    import lo_sbv2_synth as S

    used = gpu_used_mib()
    if used > 9000:
        print(f"GPU has {used} MiB in use (> 9000): wait")
        return 3
    jobs = S.read_jobs(f"{WORK}/jobs.jsonl")
    eng = S.Engine(device="cuda", centre="engine")
    model, spk2id, style2id, st = eng.model(MODEL)
    import numpy as np
    import soundfile as sf
    import torch
    from style_bert_vits2.constants import Languages

    done = 0
    t0 = time.time()
    for j in jobs:
        out = j["out"]
        if os.path.isfile(out) and not a.force:
            continue
        try:
            code = j["speaker"]
            text = S.spoken_text(j)
            style, w = S.resolve_style(j, code, style2id, S.style_map())
            ins = S.parse_instruct(j["instruct"])
            torch.manual_seed(1)
            torch.cuda.manual_seed_all(1)
            patched = ins.get("centre") == "speaker"
            if patched:
                model.get_style_vector = lambda sid, w_=1.0: S.centred_vector(model.style_vectors, style2id, sid, w_)
            try:
                sr, wav = model.infer(text, language=Languages.JP, speaker_id=int(spk2id[code]), style=style, style_weight=w,
                                      sdp_ratio=0.2, length=float(j.get("length", 1.0)), intonation_scale=float(j.get("intonation", 1.0)),
                                      pitch_scale=float(j.get("pitch", 1.0)), line_split=False, split_interval=0.15)
            finally:
                if patched:
                    del model.get_style_vector
            os.makedirs(os.path.dirname(out), exist_ok=True)
            sf.write(out, np.asarray(wav), int(sr), subtype="PCM_16")
            done += 1
        except Exception as e:  # noqa: BLE001
            print("FAIL", j["id"], type(e).__name__, str(e)[:200])
    print(f"synthesized {done} in {time.time() - t0:.0f} s, peak GPU {gpu_used_mib()} MiB")
    return 0


# ------------------------------------------------------------------------------------------------------ embed
def cmd_embed(a):
    import numpy as np
    import soundfile as sf
    import lo_rare_vectors as RV

    inf, torch = RV.extractor()
    res = jload(f"{WORK}/embed.json", {}) or {}
    lines = jload(f"{WORK}/lines.json")
    for c in CANDS:
        for l in lines:
            p = wav_path(c, l)
            key = f"{c}/{l['id']}"
            if key in res or not os.path.isfile(p):
                continue
            x, sr = sf.read(p, dtype="float32")
            if x.ndim > 1:
                x = x.mean(1)
            res[key] = RV.embed_array(inf, torch, x, sr).tolist()
    jsave(f"{WORK}/embed.json", res, 0)
    print(len(res), "embeddings")
    return 0


# ----------------------------------------------------------------------------------------------------- measure
def cmd_measure(a):
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    import lo_prosody as LP
    import lo_sbv2_eval as EV

    lines = jload(f"{WORK}/lines.json")
    res = jload(f"{WORK}/measure.json", {}) or {}
    jobs = []
    for c in CANDS:
        for l in lines:
            p = wav_path(c, l)
            key = f"{c}/{l['id']}"
            if not os.path.isfile(p):
                continue
            r = res.get(key) or {}
            if "range_st" not in r:
                try:
                    m = LP.analyse(LP.load(p), FMIN[l["code"]], 650.0)
                    r.update({k: (round(float(m[k]), 3) if k in m else None) for k in
                              ("dur_s", "speech_s", "f0_med_st", "range_st", "rms_db", "final_delta_st", "dyn_db", "f0_med_hz")})
                    if "range_st" not in r or r["range_st"] is None:
                        r["range_st"] = float("nan")
                except Exception as e:  # noqa: BLE001
                    r = {"error": f"{type(e).__name__}: {e}", "range_st": float("nan")}
            res[key] = r
            if "asr" not in r:
                rep, dic = EV.readings()
                word = TD.asr_text(TD.clean_text(EV.plain_reading(l), rep)[0], dic)
                jobs.append({"id": key, "wav": p, "word": word, "pre": "", "post": ""})
    if jobs and not a.no_asr:
        jp, op = f"{WORK}/asr_jobs.json", f"{WORK}/asr_out.jsonl"
        jsave(jp, jobs, 0)
        subprocess.call([sys.executable, "-X", "utf8", os.path.join(HERE, "..", "eve_ng", "asr_cpu.py"), "--jobs", jp, "--out", op,
                         "--whisper", TD.WHISPER, "--ctc", TD.CTC, "--threads", "8"] + (["--no-whisper"] if a.ctc_only else []),
                        env=dict(os.environ, CUDA_VISIBLE_DEVICES=""))
        got = {o["id"]: o for o in TD.read_jsonl(op) if "id" in o}
        for j in jobs:
            o = got.get(j["id"])
            if o and not o.get("error"):
                res[j["id"]]["asr"] = TD.judge(o.get("word_ph"), o.get("ph"), o.get("whisper"), j["word"])
                if a.ctc_only:
                    res[j["id"]]["asr"]["ok"] = res[j["id"]]["asr"]["ph_dist"] <= 0.22 and res[j["id"]]["asr"]["err_run"] < TD.MAX_ERR_RUN
    jsave(f"{WORK}/measure.json", res, 0)
    print(len(res), "measured")
    return 0


# ------------------------------------------------------------------------------------------------------ report
def real_deltas():
    """Median feature of the recordings of an emotion minus that of neutral+calm, per speaker (features.tsv)."""
    import csv

    import numpy as np

    rec = jload(f"{LO}/emotion/labels_recorded.json", {})["lines"]
    byline = {v["lineId"]: v for v in rec.values()}
    got = collections.defaultdict(list)
    for r in csv.DictReader(io.open(f"{LO}/prosody/features.tsv", encoding="utf-8"), delimiter="\t"):
        v = byline.get(r["key"])
        if v:
            got[(v["speaker"], "neutral" if v["label"] in ("neutral", "calm") else v["label"])].append(r)

    def f(r, c):
        try:
            return float(r[c])
        except (KeyError, ValueError):
            return float("nan")

    cols = ["f0_med_st", "range_st", "rms_db", "final_delta_st", "mora_rate", "dur_s"]
    out = {}
    for code in ("KYO", "KEN"):
        nb = {c: float(np.nanmedian([f(r, c) for r in got[(code, "neutral")]])) for c in cols}
        out[code] = {"neutral": dict(nb, n=len(got[(code, "neutral")]))}
        for e in ("happy", "question", "surprised", "angry", "tense", "sad", "whisper"):
            rs = got.get((code, e), [])
            if rs:
                out[code][e] = {c: round(float(np.nanmedian([f(r, c) for r in rs])) - nb[c], 3) for c in cols}
                out[code][e]["n"] = len(rs)
                out[code][e]["rate_pct"] = round(100 * out[code][e]["mora_rate"] / nb["mora_rate"], 1)
    return out


SCALE = {"f0_med_st": 2.0, "range_st": 1.5, "rms_db": 1.5, "final_delta_st": 2.0, "speed_pct": 15.0}


def cmd_report(a):
    import numpy as np

    lines = jload(f"{WORK}/lines.json")
    meas = jload(f"{WORK}/measure.json", {})
    emb = jload(f"{WORK}/embed.json", {}) or {}
    clips = np.load(f"{WORK}/emb_labelled.npz")
    cinfo = jload(f"{WORK}/emb_labelled.json")
    real = real_deltas()
    centroid = {c: np.mean([clips[r["id"]] for r in cinfo if r["code"] == c and r["emotion"] in ("neutral", "calm")], axis=0) for c in ("KYO", "KEN")}
    out = {"real": real, "cand": {}}

    def dl(r, n):
        d = {}
        for k in ("f0_med_st", "range_st", "rms_db", "final_delta_st"):
            try:
                d[k] = float(r[k]) - float(n[k])
            except (TypeError, ValueError, KeyError):
                pass
        try:
            d["speed_pct"] = 100 * (float(n["speech_s"]) / float(r["speech_s"]) - 1)
        except (TypeError, ValueError, KeyError, ZeroDivisionError):
            pass
        return d

    for code in ("KYO", "KEN"):
        for e in EVAL[code]:
            ls = [l for l in lines if l["code"] == code and l["emotion"] == e]
            tgt = real[code].get(e)
            for c in CANDS:
                acc = collections.defaultdict(list)
                bad = 0
                n = 0
                for l in ls:
                    r, nn = meas.get(f"{c}/{l['id']}"), meas.get(f"N0/{l['id']}")
                    if not r or not nn or "dur_s" not in r or "dur_s" not in nn:
                        continue
                    n += 1
                    for k, v in dl(r, nn).items():
                        if v == v:
                            acc[k].append(v)
                    if r.get("asr") and not r["asr"].get("ok"):
                        bad += 1
                    em = emb.get(f"{c}/{l['id']}")
                    if em:
                        acc["timbre_cos"].append(cos(np.array(em), centroid[code]))
                if not n:
                    continue
                med = {k: round(float(np.median(v)), 2) for k, v in acc.items()}
                row = {"n": n, "median_delta_vs_N0": med, "misread": bad}
                if tgt:
                    treal = {"f0_med_st": tgt["f0_med_st"], "range_st": tgt["range_st"], "rms_db": tgt["rms_db"],
                             "final_delta_st": tgt["final_delta_st"], "speed_pct": tgt["rate_pct"]}
                    keys = [k for k in SCALE if k in med]
                    row["distance_to_real"] = round(math.sqrt(sum(((med[k] - treal[k]) / SCALE[k]) ** 2 for k in keys) / max(1, len(keys))), 2)
                out["cand"][f"{code}/{e}/{c}"] = row
    jsave(f"{OUT}/results.json", out)
    md = ["| 話者/感情 | 候補 | n | Δ高さ st | Δ音域 | Δ音量 dB | Δ語尾 st | Δ速さ % | 声質cos | 誤読 | 実録音との距離 |", "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for code in ("KYO", "KEN"):
        for e in EVAL[code]:
            t = real[code].get(e)
            if t:
                md.append(f"| {code}/{e} | **実録音(n={t['n']})** | | {t['f0_med_st']:+.1f} | {t['range_st']:+.1f} | {t['rms_db']:+.1f} | {t['final_delta_st']:+.1f} | {t['rate_pct']:+.0f} | | | |")
            for c in CANDS:
                r = out["cand"].get(f"{code}/{e}/{c}")
                if not r:
                    continue
                m = r["median_delta_vs_N0"]
                md.append(f"| {code}/{e} | {c} | {r['n']} | {m.get('f0_med_st', 0):+.1f} | {m.get('range_st', 0):+.1f} | {m.get('rms_db', 0):+.1f} | {m.get('final_delta_st', 0):+.1f} | {m.get('speed_pct', 0):+.0f} | {m.get('timbre_cos', 0):.3f} | {r['misread']} | {r.get('distance_to_real', '')} |")
    with io.open(f"{OUT}/results.md", "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")
    print("\n".join(md))
    return 0


# -------------------------------------------------------------------------------------------------------- page
PAGE_COLS = {
    ("KYO", "happy"): ["CUR", "AUG3", "BOR1", "KNOB1", "AUGKNOB1"],
    ("KYO", "question"): ["CUR", "N0", "AUG5", "RISE", "RISE5"],
    ("KYO", "surprised"): ["CUR", "DEB5", "BOR1", "KNOB2", "AUGKNOB1"],
    ("KYO", "angry"): ["CUR", "AUG3", "BOR1", "KNOB2"],
    ("KEN", "happy"): ["CUR", "BOR1", "KNOB1"],
    ("KEN", "question"): ["CUR", "RISE5", "AUG3"],
    ("KEN", "surprised"): ["CUR", "BOR1", "KNOB2", "AUGKNOB1"],
}
CAND_NOTE = {
    "CUR": "いまの全話版(CUR)", "N0": "Neutral(N0)", "AUG3": "拡張スタイル w3", "AUG5": "拡張スタイル w5", "DEB5": "拡張+長さ成分除去 w5",
    "KNOB1": "Neutral+高さ・抑揚(弱)", "KNOB2": "Neutral+高さ・抑揚(強)", "AUGKNOB1": "拡張 w3+高さ・抑揚(弱)",
    "TENSE5": "Tense w5 へ寄せる", "BOR1": "他話者の「！」「？」方向を借用(弱)", "BOR2": "同(強)", "RISE": "N0+語尾上げ 3st", "RISE5": "N0+語尾上げ 5st", "EXE1": "単独クリップ", "CURSPK": "CUR centre=speaker",
}


def pick_real(code, emo, n=2):
    """Recorded clips (dataset WAVs) of the emotion, the ones nearest the median length; copied to OUT/real."""
    import numpy as np

    info = [r for r in jload(f"{WORK}/emb_labelled.json") if r["code"] == code and r["emotion"] == emo and r["usable"]]
    if not info:
        return []
    meta = {r["id"]: r for r in TD.read_jsonl("G:/Gtemp/lostone_train/dataset/meta.jsonl")}
    med = float(np.median([r["speech_s"] for r in info]))
    info.sort(key=lambda r: abs(r["speech_s"] - med))
    out = []
    for r in info[:n]:
        src = "G:/Gtemp/lostone_train/dataset/wavs/" + meta[r["id"]]["wav"]
        dst = f"{OUT}/real/{code}_{emo}_{r['id']}.wav"
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if not os.path.isfile(dst):
            shutil.copyfile(src, dst)
        out.append((os.path.relpath(dst, OUT).replace("\\", "/"), r["text"], r["speech_s"]))
    return out


def cmd_page(a):
    import html as H

    lines = jload(f"{WORK}/lines.json")
    meas = jload(f"{WORK}/measure.json", {})
    res = jload(f"{OUT}/results.json", {})
    h = ["<!doctype html><meta charset=utf-8><title>P2 の弱い感情: 聞き比べ</title>",
         "<style>body{font:14px/1.5 sans-serif;margin:1.5em;max-width:1500px}table{border-collapse:collapse;margin:.5em 0 2em}td,th{border:1px solid #bbb;padding:4px 6px;vertical-align:top}",
         "th{background:#eee}.t{max-width:22em}.n{color:#555;font-size:12px}.bad{color:#b00}audio{width:210px;height:30px}h2{margin-top:1.8em}.real{background:#eef7ee}</style>",
         "<h1>P2 の弱い感情: いまの合成と候補の聞き比べ</h1>",
         "<p>同じ行・同じ乱数。各セルの数字は同じ行の Neutral(N0)との差(高さ st / 音域 st / 音量 dB / 語尾 st)。赤い「誤読?」は音素 CTC が読みと合わないと判定した行。"
         "WORLD で再合成するもの(KNOB / RISE)は音量が約 +1〜2 dB 上がる(再合成の癖で、感情の効果ではない)。緑の行は実際の録音(同じ感情の本物)。"
         "説明と結論は README.md。</p>"]
    for (code, emo), cols in PAGE_COLS.items():
        ls = [l for l in lines if l["code"] == code and l["emotion"] == emo]
        k = 4 if code == "KYO" else 2
        step = max(1, len(ls) // k)
        sel = ls[::step][:k]
        t = res.get("real", {}).get(code, {}).get(emo, {})
        h.append(f"<h2>{'杏子 KYO' if code == 'KYO' else '見城/スネーク KEN'} / {emo}</h2>")
        if t:
            h.append(f"<p class=n>本物の録音 n={t['n']}(同じ話者の普通の録音との差の中央値): 高さ {t['f0_med_st']:+.1f} st、音域 {t['range_st']:+.1f}、音量 {t['rms_db']:+.1f} dB、語尾 {t['final_delta_st']:+.1f} st、速さ {t['rate_pct']:+.0f} %</p>")
        h.append("<table><tr><th>行(話・出所)</th>" + "".join(f"<th>{H.escape(CAND_NOTE.get(c, c))}</th>" for c in cols) + "</tr>")
        for l in sel:
            h.append(f"<tr><td class=t>{H.escape(l['text'])}<div class=n>第{l['ep']}話 · {l['source']} · 強さ{l['int']}</div></td>")
            n0 = meas.get(f"N0/{l['id']}", {})
            for c in cols:
                p = wav_path(c, l)
                if not os.path.isfile(p):
                    h.append("<td>-</td>")
                    continue
                r = meas.get(f"{c}/{l['id']}", {})
                try:
                    d = f"{r['f0_med_st'] - n0['f0_med_st']:+.1f} / {r['range_st'] - n0['range_st']:+.1f} / {r['rms_db'] - n0['rms_db']:+.1f} / {r['final_delta_st'] - n0['final_delta_st']:+.1f}"
                except (KeyError, TypeError):
                    d = ""
                bad = " <span class=bad>誤読?</span>" if r.get("asr") and not r["asr"].get("ok") else ""
                h.append(f"<td><audio controls preload=none src=\"{os.path.relpath(p, OUT).replace(chr(92), '/')}\"></audio><div class=n>{d}{bad}</div></td>")
            h.append("</tr>")
        for src, text, sp in pick_real(code, emo, 2):
            h.append(f"<tr class=real><td class=t>本物: {H.escape(text)}<div class=n>録音 {sp:.1f} s</div></td><td colspan=2><audio controls preload=none src=\"{src}\"></audio></td>"
                     f"<td colspan={max(1, len(cols) - 2)}></td></tr>")
        h.append("</table>")
    with io.open(f"{OUT}/listen.html", "w", encoding="utf-8") as f:
        f.write("\n".join(h))
    print("listen.html written")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["pick", "styles", "jobs", "synth", "post", "embed", "measure", "report", "page"])
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-asr", action="store_true")
    ap.add_argument("--ctc-only", action="store_true", help="measure: phoneme CTC only (no Whisper), much faster on CPU")
    a = ap.parse_args(argv)
    return {"pick": cmd_pick, "styles": cmd_styles, "jobs": cmd_jobs, "synth": cmd_synth, "post": cmd_post, "embed": cmd_embed,
            "measure": cmd_measure, "report": cmd_report, "page": cmd_page}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
