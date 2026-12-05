#!/usr/bin/env python3
"""Listening test for the Style-Bert-VITS2 pilots: the same Kyoko lines spoken by the current Qwen3-TTS clone and
by a trained model (Neutral, and with the style of the line's emotion tag), measured and put on one HTML page.

    pick     20 synthesized Kyoko lines of an episode's script (mix of statements, questions, exclamations and
             inner voice; emotions from labels_synth.json) -> DIR/lines.json (+ the clone's WAV path)
    jobs     DIR/jobs_<tag>.jsonl for lo_sbv2_synth.py: <tag>_neutral (style Neutral) and <tag>_emo (emotion tag)
    measure  (Qwen3-TTS venv: parselmouth, faster-whisper; CPU only) duration, pitch range (semitones, p10-p90),
             CPU recogniser check (Whisper + phoneme CTC against the line's reading) -> DIR/measure.json
    html     DIR/listen.html (relative links to the WAVs copied next to it)

Everything written holds game text and stays outside the repository (DIR is refused inside it).
"""

from __future__ import annotations

import argparse
import html
import io
import math
import json
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "eve_ng"))
sys.dont_write_bytecode = True
import lo_train_data as TD  # noqa: E402

SCRIPT = "G:/Gtemp/lostone_work/ep01/ep01.08-variants.fcscript.json"
CLONE_DIR = "G:/Gtemp/lostone_work/ep01/tts"
LABELS = "E:/filmcraft_JPN/lostone_out/emotion/labels_synth.json"
RUBY = re.compile(r"[｜|]([^《｜|]+)《([^》]*)》")


def kind_of(text):
    t = text.strip()
    if t.startswith(("（", "(")):
        return "inner"
    if t.rstrip("…。").endswith(("？", "?")):
        return "question"
    if "！" in t or "!" in t:
        return "exclaim"
    return "statement"


def pick(script, labels, clone_dir, n=20, speaker="kyoko", need_clone=True, pool=None):
    """n lines: a quarter of each kind when there are enough, emotions as varied as possible, 8-70 characters.
    `script` may be a list of scripts, `speaker` a set of speaker ids; without `need_clone` lines lacking the
    clone's WAV are taken too (make it with the `clone` command)."""
    pool = list(pool or [])
    speakers = {speaker} if isinstance(speaker, str) else set(speaker)
    for one in (script if isinstance(script, list) else [script]):
        _collect(one, labels, clone_dir, speakers, pool)
    return _choose(pool, n, need_clone)


def _collect(script, labels, clone_dir, speakers, pool):
    for sc in script.get("scenes") or []:
        for ln in (sc.get("lines") or []) if isinstance(sc, dict) else []:
            if not isinstance(ln, dict) or ln.get("speaker") not in speakers or ln.get("voiceFile"):
                continue
            t = ln.get("text")
            if not isinstance(t, str) or not (8 <= len(t) <= 70) or not re.search(r"[ぁ-ゖァ-ヺ一-鿿]", t):
                continue
            lab = labels.get(ln.get("id")) or {}
            wav = os.path.join(clone_dir, f"{ln.get('id')}.wav")
            pool.append({"id": ln["id"], "text": t, "reading": ln.get("reading") or "", "kind": kind_of(t),
                         "emotion": lab.get("label", "neutral"), "emotionIntensity": int(lab.get("intensity", 1) or 1),
                         "clone": wav if os.path.isfile(wav) else "", "speaker": ln.get("speaker")})


def _choose(pool, n, need_clone):
    out, used = [], set()
    kinds = ["inner", "question", "exclaim", "statement"]
    seen_emo = {}
    for round_ in range(n):
        k = kinds[round_ % 4]
        ok = (lambda p: bool(p["clone"])) if need_clone else (lambda p: True)
        cands = [p for p in pool if p["kind"] == k and p["id"] not in used and ok(p)] or \
                [p for p in pool if p["id"] not in used and ok(p)]
        if not cands:
            break
        cands.sort(key=lambda p: (seen_emo.get(p["emotion"], 0), -p["emotionIntensity"], p["id"]))
        c = cands[0]
        used.add(c["id"])
        seen_emo[c["emotion"]] = seen_emo.get(c["emotion"], 0) + 1
        out.append(c)
    return out


def recorded_lines(code, n):
    """n recorded clips of a voice code (usable for training, varied emotions): same text, the recording as `clone`."""
    rows = [r for r in TD.read_jsonl(os.path.join(TD.OUT, "dataset", "meta.jsonl")) if r.get("code") == code and TD.usable(r)[0]]
    rows.sort(key=lambda r: (r.get("emotion") in (None, "neutral", "calm"), -(r.get("intensity") or 0), r["id"]))
    out, seen = [], {}
    for r in rows:
        if len(out) >= n:
            break
        e = r.get("emotion") or "neutral"
        if seen.get(e, 0) >= 2 or not (6 <= len(r["text"]) <= 60):
            continue
        seen[e] = seen.get(e, 0) + 1
        out.append({"id": "rec-" + r["id"], "text": r["raw"], "reading": "", "kind": "recorded", "emotion": e,
                    "emotionIntensity": int(r.get("intensity") or 1), "clone": r["src"], "speaker": code})
    return out


def cmd_pick(a):
    scripts = []
    for sp in [x for x in a.script.split(",") if x]:
        with io.open(sp, encoding="utf-8") as f:
            scripts.append(json.load(f))
    labels = (TD.load_json(a.labels, {}) or {}).get("lines", {})
    speakers = {x for x in a.speakers.split(",") if x}
    rec = []
    if a.recorded:
        code, _, k = a.recorded.partition(":")
        rec = recorded_lines(code, int(k or 5))
    lines = pick(scripts, labels, a.clone_dir, a.n - len(rec), speakers, need_clone=not a.any_clone) + rec
    TD.write_text(os.path.join(a.dir, "lines.json"), json.dumps(lines, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps({"lines": len(lines), "kinds": sorted({l["kind"] for l in lines}),
                      "emotions": sorted({l["emotion"] for l in lines})}, ensure_ascii=False))
    return 0


def cmd_clone(a):
    """The current Qwen3-TTS clone for the lines that have none: one job file for tools/qwen3-tts/filmcraft_tts.py
    (refAudio / refText of the character's chosen reference), run with --device (cpu by default)."""
    lines = TD.load_json(os.path.join(a.dir, "lines.json"), []) or []
    todo = [l for l in lines if not l.get("clone") or not os.path.isfile(l["clone"])]
    if not todo:
        print("nothing to clone")
        return 0
    wd = os.path.join(a.dir, "wav")
    os.makedirs(wd, exist_ok=True)
    jp = os.path.join(a.dir, "jobs_clone.jsonl")
    with io.open(TD.guard(jp), "w", encoding="utf-8", newline="\n") as f:
        for l in todo:
            l["clone"] = os.path.join(wd, f"clone_{l['id']}.wav")
            f.write(json.dumps({"id": l["id"], "text": TD.clean_text(plain_reading(l))[0], "out": l["clone"],
                                "refAudio": a.ref_audio, "refText": a.ref_text, "language": "Japanese"}, ensure_ascii=False) + "\n")
    rc = subprocess.call([a.qwen_python, "-X", "utf8", a.qwen_script, "--jobs", jp, "--device", a.device],
                         env=dict(os.environ, PYTHONUTF8="1"))
    TD.write_text(os.path.join(a.dir, "lines.json"), json.dumps(lines, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps({"cloned": len(todo), "rc": rc}))
    return 0 if rc == 0 else 1


def cmd_fx(a):
    """Snake's final chain on a variant: lo_snake_voice.py --fx <name>, then ffmpeg volume=3dB + limiter (C2+)."""
    lines = TD.load_json(os.path.join(a.dir, "lines.json"), []) or []
    wd = os.path.join(a.dir, "wav")
    n = 0
    for l in lines:
        src = os.path.join(wd, f"{a.fx_from}_{l['id']}.wav")
        dst = os.path.join(wd, f"{a.fx_from}_fx_{l['id']}.wav")
        if not os.path.isfile(src):
            continue
        mid = os.path.join(TD.TMP, f"fx_{l['id']}.wav")
        os.makedirs(TD.TMP, exist_ok=True)
        if subprocess.call([sys.executable, "-X", "utf8", os.path.join(HERE, "lo_snake_voice.py"), "--fx", a.fx, "--in", src, "--out", mid]) != 0:
            continue
        if subprocess.call(["ffmpeg", "-y", "-loglevel", "error", "-i", mid, "-af", "volume=3dB,alimiter=limit=0.891:level=false", dst]) == 0:
            n += 1
    print(json.dumps({"fx": a.fx, "from": a.fx_from, "written": n}))
    return 0


def cmd_jobs(a):
    lines = TD.load_json(os.path.join(a.dir, "lines.json"), []) or []
    wd = os.path.join(a.dir, "wav")
    with io.open(TD.guard(os.path.join(a.dir, f"jobs_{a.tag}.jsonl")), "w", encoding="utf-8", newline="\n") as f:
        for l in lines:
            base = {"text": l["text"], "reading": l["reading"], "speaker": a.speaker, "seed": 1}
            f.write(json.dumps(dict(base, id=f"{a.tag}_neutral/{l['id']}", style="Neutral",
                                    out=os.path.join(wd, f"{a.tag}_neutral_{l['id']}.wav")), ensure_ascii=False) + "\n")
            f.write(json.dumps(dict(base, id=f"{a.tag}_emo/{l['id']}", emotion=l["emotion"], emotionIntensity=l["emotionIntensity"],
                                    out=os.path.join(wd, f"{a.tag}_emo_{l['id']}.wav")), ensure_ascii=False) + "\n")
            for w in [x.strip() for x in a.weights.split(",") if x.strip()]:
                f.write(json.dumps(dict(base, id=f"{a.tag}_emo_w{w}/{l['id']}", emotion=l["emotion"],
                                        emotionIntensity=l["emotionIntensity"], styleWeight=float(w),
                                        out=os.path.join(wd, f"{a.tag}_emo_w{w}_{l['id']}.wav")), ensure_ascii=False) + "\n")
    print(os.path.join(a.dir, f"jobs_{a.tag}.jsonl"))
    return 0


def variants(a, l):
    out = [("clone", l.get("clone"))]
    for t in a.tags.split(","):
        if t:
            out += [(f"{t}_neutral", os.path.join(a.dir, "wav", f"{t}_neutral_{l['id']}.wav")),
                    (f"{t}_emo", os.path.join(a.dir, "wav", f"{t}_emo_{l['id']}.wav"))]
    for k in [x for x in a.extra.split(",") if x]:
        if k in a.extra_dirs:              # a column made elsewhere: <dir>/<line id>.wav
            out.append((k, os.path.join(a.extra_dirs[k], f"{l['id']}.wav")))
        else:
            out.append((k, os.path.join(a.dir, "wav", f"{k}_{l['id']}.wav")))
    return [(k, p) for k, p in out if p and os.path.isfile(p)]


_READINGS = None


def readings():
    global _READINGS
    if _READINGS is None:
        _READINGS = TD.load_readings("E:/filmcraft_JPN/lostone_out/readings/readings_lo.json")
    return _READINGS


def plain_reading(l):
    t = l.get("reading") or l["text"]
    return RUBY.sub(lambda m: m.group(2), t)


def cmd_measure(a):
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    import lo_prosody as LP  # noqa: WPS433

    lines = TD.load_json(os.path.join(a.dir, "lines.json"), []) or []
    res = TD.load_json(os.path.join(a.dir, "measure.json"), {}) or {}
    jobs = []
    for l in lines:
        for k, p in variants(a, l):
            key = f"{k}/{l['id']}"
            r = res.get(key) or {}
            if not r.get("dur_s") or "rms_db" not in r:
                try:
                    x = LP.load(p)
                    m = LP.analyse(x, a.fmin, 650.0)
                    r.update({"dur_s": round(m.get("dur_s", 0), 2), "range_st": round(m.get("range_st", float("nan")), 1),
                              "f0_med_hz": round(m.get("f0_med_hz", float("nan")), 0), "rms_db": round(m.get("rms_db", float("nan")), 1)})
                except Exception as e:  # noqa: BLE001
                    r = {"error": f"{type(e).__name__}: {e}"}
            res[key] = r
            if "asr" not in r:
                rep, dic = readings()
                word = TD.asr_text(TD.clean_text(plain_reading(l), rep)[0], dic)   # names as the dictionary reads them
                jobs.append({"id": key, "wav": p, "word": word, "pre": "", "post": ""})
    if jobs:
        tag = re.sub(r"[^0-9A-Za-z_]", "_", os.path.basename(os.path.normpath(a.dir)))
        jp = os.path.join(TD.TMP, f"eval_asr_jobs_{tag}.json")
        op = os.path.join(TD.TMP, f"eval_asr_{tag}.jsonl")
        os.makedirs(TD.TMP, exist_ok=True)
        with io.open(jp, "w", encoding="utf-8") as f:
            json.dump(jobs, f, ensure_ascii=False)
        subprocess.call([sys.executable, "-X", "utf8", os.path.join(HERE, "..", "eve_ng", "asr_cpu.py"), "--jobs", jp, "--out", op,
                         "--whisper", TD.WHISPER, "--ctc", TD.CTC, "--threads", "4"], env=dict(os.environ, CUDA_VISIBLE_DEVICES=""))
        got = {o["id"]: o for o in TD.read_jsonl(op) if "id" in o}
        for j in jobs:
            o = got.get(j["id"])
            if o and not o.get("error"):
                res[j["id"]]["asr"] = TD.judge(o.get("word_ph"), o.get("ph"), o.get("whisper"), j["word"])
    TD.write_text(os.path.join(a.dir, "measure.json"), json.dumps(res, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps(summarize(res), ensure_ascii=False))
    return 0


def deltas(r, n):
    """Pitch / range / level of a rendering against the Neutral rendering of the same line, as text."""
    try:
        f = 12 * math.log2(float(r["f0_med_hz"]) / float(n["f0_med_hz"]))
        g = float(r["range_st"]) - float(n["range_st"])
        e = float(r.get("rms_db", float("nan"))) - float(n.get("rms_db", float("nan")))
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return ""
    if f != f or g != g:
        return ""
    return f"Δ高さ {f:+.1f} 半音 · Δ音域 {g:+.1f} · Δ音量 {e:+.1f} dB" if e == e else f"Δ高さ {f:+.1f} 半音 · Δ音域 {g:+.1f}"


def _median(v):
    v = sorted(x for x in v if x == x)
    return round(v[len(v) // 2], 2) if v else None


def summarize(res, neutral=None):
    agg = {}
    for key, r in res.items():
        k = key.split("/")[0]
        g = agg.setdefault(k, {"n": 0, "range": [], "dur": [], "misread": 0})
        g["n"] += 1
        if isinstance(r.get("range_st"), (int, float)) and r["range_st"] == r["range_st"]:
            g["range"].append(r["range_st"])
        if r.get("dur_s"):
            g["dur"].append(r["dur_s"])
        if r.get("asr") and not r["asr"].get("ok"):
            g["misread"] += 1
    out = {}
    for k, g in agg.items():
        rg = sorted(g["range"])
        out[k] = {"n": g["n"], "range_st_median": rg[len(rg) // 2] if rg else None, "misread": g["misread"],
                  "seconds": round(sum(g["dur"]), 1)}
        if neutral and k not in (neutral, "clone"):
            df, dr, de = [], [], []
            for key, r in res.items():
                if key.split("/")[0] != k:
                    continue
                n = res.get(f"{neutral}/{key.split('/', 1)[1]}", {})
                try:
                    df.append(abs(12 * math.log2(float(r["f0_med_hz"]) / float(n["f0_med_hz"]))))
                    dr.append(abs(float(r["range_st"]) - float(n["range_st"])))
                    de.append(abs(float(r["rms_db"]) - float(n["rms_db"])))
                except (KeyError, TypeError, ValueError, ZeroDivisionError):
                    pass
            out[k].update(d_f0_st=_median(df), d_range_st=_median(dr), d_rms_db=_median(de))
    return out


def cmd_html(a):
    lines = TD.load_json(os.path.join(a.dir, "lines.json"), []) or []
    res = TD.load_json(os.path.join(a.dir, "measure.json"), {}) or {}
    adir = os.path.join(a.dir, "audio")
    os.makedirs(TD.guard(adir), exist_ok=True)
    extra = [x for x in a.extra.split(",") if x]
    cols = ["clone"] + [f"{t}_{s}" for t in a.tags.split(",") if t for s in ("neutral", "emo")] + extra
    names = {"clone": a.clone_name}
    for t in a.tags.split(","):
        names[f"{t}_neutral"] = f"{t.upper()} Neutral"
        names[f"{t}_emo"] = f"{t.upper()} 感情スタイル(強さ 1/1.6/2.2)"
    for k in extra:
        m = re.search(r"_emo_w([0-9.]+)$", k)
        names[k] = f"感情スタイル 強さ {m.group(1)}" if m else (a.extra_names.get(k) or
                                                             ("感情スタイル + C2+ の FX" if k.endswith("_fx") else k))
    neutral = next((c for c in cols if c.endswith("_neutral")), None)
    rows = []
    for l in lines:
        cells = []
        for k in cols:
            p = dict(variants(a, l)).get(k)
            if not p:
                cells.append("<td>—</td>")
                continue
            dst = os.path.join(adir, f"{k}_{l['id']}.wav")
            if not os.path.isfile(dst):
                shutil.copyfile(p, dst)
            r = res.get(f"{k}/{l['id']}", {})
            asr = r.get("asr") or {}
            mark = "" if not asr else ("✓" if asr.get("ok") else "✗ 誤読の疑い")
            d = deltas(r, res.get(f"{neutral}/{l['id']}", {})) if neutral and k not in (neutral, "clone") else ""
            cells.append(f"<td><audio controls preload=none src='audio/{html.escape(os.path.basename(dst))}'></audio>"
                         f"<div class=m>{r.get('dur_s', '?')} 秒 · 音域 {r.get('range_st', '?')} 半音 · {mark}</div>"
                         + (f"<div class=d>{d}</div>" if d else "") +
                         f"<div class=w>{html.escape(asr.get('whisper', ''))}</div></td>")
        rows.append(f"<tr><td><b>{html.escape(l['text'])}</b><div class=m>{l['kind']} · {l['emotion']} {l['emotionIntensity']}</div></td>"
                    + "".join(cells) + "</tr>")
    summ = summarize(res, neutral)
    srows = "".join(f"<tr><td>{html.escape(names.get(k, k))}</td><td>{v['n']}</td><td>{v['range_st_median']}</td><td>{v['misread']}</td>"
                    f"<td>{v['seconds']}</td><td>{v.get('d_f0_st', '')}</td><td>{v.get('d_range_st', '')}</td><td>{v.get('d_rms_db', '')}</td></tr>"
                    for k, v in sorted(summ.items(), key=lambda kv: cols.index(kv[0]) if kv[0] in cols else 99) if k in cols)
    page = f"""<!doctype html><meta charset=utf-8><title>{html.escape(a.who)} 聞き比べ</title>
<style>body{{font-family:sans-serif;margin:16px}}table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:6px;vertical-align:top}}
.m{{color:#555;font-size:12px}}.d{{color:#06c;font-size:12px}}.w{{color:#999;font-size:11px}}audio{{width:220px}}</style>
<h1>{html.escape(a.who)}の声 聞き比べ({html.escape(a.title)})</h1>
<p>同じ {len(lines)} 行。音域 = 声の高さの 10〜90 % の幅(半音)。誤読 = Whisper と音素認識(CTC)が読みと合わない行(自動判定、耳で確かめる)。</p>
<table><tr><th>声</th><th>行</th><th>音域の中央値(半音)</th><th>誤読の疑い</th><th>合計秒</th><th>Neutral との差: 高さ(半音)</th><th>音域(半音)</th><th>音量(dB)</th></tr>{srows}</table>
<p class=m>差の列: 同じ行の Neutral との差の絶対値の中央値。大きいほど声色が変わっている(良し悪しは耳で)。</p>{a.note}<br>
<table><tr><th>台詞</th>{''.join(f'<th>{html.escape(names.get(k, k))}</th>' for k in cols)}</tr>{''.join(rows)}</table>
"""
    TD.write_text(os.path.join(a.dir, "listen.html"), page)
    print(os.path.join(a.dir, "listen.html"))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["pick", "clone", "jobs", "fx", "measure", "html"])
    ap.add_argument("--dir", required=True)
    ap.add_argument("--script", default=SCRIPT)
    ap.add_argument("--clone-dir", default=CLONE_DIR)
    ap.add_argument("--labels", default=LABELS)
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--tag", default="p1")
    ap.add_argument("--tags", default="p1")
    ap.add_argument("--title", default="P1")
    ap.add_argument("--speaker", default="KYO")
    ap.add_argument("--speakers", default="kyoko", help="pick: script speaker ids")
    ap.add_argument("--any-clone", action="store_true", help="pick: also lines without a clone WAV (see `clone`)")
    ap.add_argument("--recorded", default="", help="pick: CODE:N recorded clips (same text as the recording)")
    ap.add_argument("--ref-audio", default="E:/filmcraft_JPN/lostone_out/voices/refs/ken-S4.wav")
    ap.add_argument("--ref-text", default="")
    ap.add_argument("--qwen-python", default=TD.QWEN_PY)
    ap.add_argument("--qwen-script", default="E:/Zfilmcraft_JPN/tools/qwen3-tts/filmcraft_tts.py")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--fx", default="machine-strong")
    ap.add_argument("--fx-from", default="p1ken_emo")
    ap.add_argument("--who", default="杏子")
    ap.add_argument("--weights", default="", help="jobs: extra emotion-style weights, e.g. 3,5,8")
    ap.add_argument("--extra", default="", help="measure/html: extra variant columns (wav/<name>_<id>.wav)")
    ap.add_argument("--extra-names", default="{}", help="html: JSON {variant: column title}")
    ap.add_argument("--extra-dirs", default="{}", help="measure/html: JSON {variant: folder with <line id>.wav}")
    ap.add_argument("--clone-name", default="Qwen3 複製(いまの第1話)")
    ap.add_argument("--note", default="", help="html: extra HTML under the summary")
    ap.add_argument("--fmin", type=float, default=120.0, help="measure: lowest pitch (Hz); 60 for a male voice")
    a = ap.parse_args(argv)
    TD.guard(a.dir)
    try:
        a.extra_names = json.loads(a.extra_names)
    except ValueError:
        a.extra_names = {}
    if not isinstance(a.extra_names, dict):
        a.extra_names = {}
    try:
        a.extra_dirs = json.loads(a.extra_dirs)
    except ValueError:
        a.extra_dirs = {}
    if not isinstance(a.extra_dirs, dict):
        a.extra_dirs = {}
    return {"pick": cmd_pick, "clone": cmd_clone, "jobs": cmd_jobs, "fx": cmd_fx, "measure": cmd_measure,
            "html": cmd_html}[a.cmd](a)


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    sys.exit(main())
