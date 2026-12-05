#!/usr/bin/env python3
"""Voice inventory and cloning-reference candidates for the extracted PS1 "EVE The Lost One" data.

The data folder (the user's own extraction; never part of this repository, read only here) holds every line of the
scenario (01_シナリオ/全台詞.tsv: speaker, voice name, XA file:channel, text), the voice codes and the people they belong
to (00_目録/声の略号と人物.tsv), the cast notes (01_シナリオ/解析/03_登場人物.tsv), the scene list with the estimated
protagonist (01_シナリオ/シーン一覧.tsv), the channels that hold several utterances (00_目録/03_ボイス_区切り候補.tsv)
and the voice WAVs (03_音声/ボイス/<part>/<XA>/<XA>_<ext>_chNN.wav, 18 900 Hz mono).

    inventory   per speaker and per character: lines, recorded lines, lines without a recording (to synthesize),
                seconds of the recordings, median pitch; narration per point of view
    refs        cloning-reference candidates per voice code (single clips 4-12 s, calm statements; joined pairs of
                neighbouring clips when singles are scarce), measured, optionally checked with the CPU recogniser
                (../eve_ng/asr_cpu.py: Whisper + HuBERT phoneme CTC), written as 24 kHz WAVs, candidates.json in the
                schema of the previous title, and a listening page

    python lo_voices.py inventory --root DATA --out OUT/voices
    python lo_voices.py refs --root DATA --out OUT/voices --codes KYO,KEN [--asr] [--per-code 8] [--emotions KYO]

A character is a cast-table row: its name, and every speaker name quoted after 話者名 in its notes, plus a speaker equal
to the name before its bracket. A speaker "Xの声" counts as X. Everything written holds the game's text and goes to
--out, which must be outside the repository. numpy and scipy are needed for pitch and resampling (the Qwen3-TTS venv
has them). Input is treated as hostile: sizes are capped, unreadable clips are skipped and reported.
"""

from __future__ import annotations

import argparse
import collections
import csv
import html
import io
import json
import math
import os
import re
import subprocess
import sys
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "eve_burst"))
sys.path.insert(0, os.path.join(HERE, "..", "eve_ng"))
sys.dont_write_bytecode = True
import voice_refs as VR  # noqa: E402

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

_REPO = os.path.normcase(os.path.abspath(os.path.join(HERE, "..", "..")))
LINES_TSV = os.path.join("01_シナリオ", "全台詞.tsv")
CODES_TSV = os.path.join("00_目録", "声の略号と人物.tsv")
CAST_TSV = os.path.join("01_シナリオ", "解析", "03_登場人物.tsv")
SCENES_TSV = os.path.join("01_シナリオ", "シーン一覧.tsv")
MULTI_TSV = os.path.join("00_目録", "03_ボイス_区切り候補.tsv")
VOICE_DIR = os.path.join("03_音声", "ボイス")
NARRATION = "（地の文）"
MAX_ROWS = 500_000
MAX_WAV_S = 60.0
SILENT_DB = -50.0
RATE_OUT = 24000
LEVEL_DB = -20.0
LABELS = ("普通", "怒り", "驚き", "問い", "静か", "喜び")
DEFAULT_PY = r"E:\Zfilmcraft_JPN\tools\qwen3-tts\.venv\Scripts\python.exe"
DEFAULT_WHISPER = r"E:\filmcraft_JPN\models\kotoba-whisper-v2.0-faster"
DEFAULT_CTC = r"E:\filmcraft_JPN\models\japanese-hubert-base-phoneme-ctc-v4"


def warn(m):
    print(m, file=sys.stderr)


def inside_repo(path):
    p = os.path.normcase(os.path.abspath(path))
    return p == _REPO or p.startswith(_REPO + os.sep)


def write_private(path, text):
    if inside_repo(path):
        raise ValueError(f"{path}: inside the repository; it holds the game's text and must stay outside")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1) + "\n"


def read_tsv(path):
    try:
        with io.open(path, encoding="utf-8-sig", newline="") as f:
            out = []
            for i, r in enumerate(csv.DictReader(f, delimiter="\t")):
                if i >= MAX_ROWS:
                    break
                out.append({k: (v or "") for k, v in r.items() if k is not None})
            return out
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        warn(f"{path}: {e}")
        return []


# ---------------------------------------------------------------------------------------------------- the data
class Data:
    def __init__(self, root):
        self.root = root
        self.rows = read_tsv(os.path.join(root, LINES_TSV))
        self.codes = {}          # code -> {"main": speaker, "count": n, "breakdown": text}
        for r in read_tsv(os.path.join(root, CODES_TSV)):
            vals = list(r.values())
            if len(vals) >= 3 and vals[0]:
                self.codes[vals[0]] = {"main": vals[1], "count": int(vals[2]) if vals[2].isdigit() else 0,
                                       "breakdown": vals[3] if len(vals) > 3 else ""}
        self.speakers = {r.get("話者", "") for r in self.rows}
        self.alias = {}          # speaker -> character
        for r in read_tsv(os.path.join(root, CAST_TSV)):
            vals = list(r.values())
            if len(vals) < 2 or not vals[0]:
                continue
            name, notes = vals[0], vals[1]
            base = re.split(r"[（(]", name)[0]
            if base in self.speakers:
                self.alias.setdefault(base, name)
            for m in re.finditer(r"話者名((?:「[^」]{1,20}」)+)", notes):
                for s in re.findall(r"「([^」]+)」", m.group(1)):
                    self.alias.setdefault(s, name)
        self.pov = {}
        for r in read_tsv(os.path.join(root, SCENES_TSV)):
            self.pov[r.get("場面", "")] = r.get("主人公（推定）", "")
        self.multi = set()
        for r in read_tsv(os.path.join(root, MULTI_TSV)):
            vals = list(r.values())
            if len(vals) >= 3:
                if vals[2].isdigit():
                    # upper case: every comparison uses stem.upper() (the channel files are ..._chNN.wav)
                    self.multi.add(f"{vals[0]}_{vals[1]}_ch{int(vals[2]):02d}".upper())
        self.wavs = {}
        vd = os.path.join(root, VOICE_DIR)
        for dp, _, fs in os.walk(vd):
            for f in fs:
                if f.lower().endswith(".wav"):
                    self.wavs[f[:-4].upper()] = os.path.join(dp, f)

    def speaker_of(self, r):
        s = r.get("話者", "").strip()
        if not s:
            return NARRATION
        if s.endswith("の声") and s[:-2] in self.speakers:
            s = s[:-2]
        return s

    def character_of(self, r):
        s = self.speaker_of(r)
        if s == NARRATION:
            p = self.pov.get(r.get("場面", ""), "")
            return f"{NARRATION}{p}" if p else NARRATION
        return self.alias.get(s, s)

    @staticmethod
    def voices_of(r):
        names = [v for v in r.get("ボイス（声の名前）", "").split(";") if v]
        xas = [x for x in r.get("ボイスの XA（ファイル:チャンネル）", "").split(";") if x]
        out = []
        for i, n in enumerate(names):
            x = xas[i] if i < len(xas) else ""
            m = re.match(r"([A-Za-z0-9]+)\.([0-9]+):ch([0-9]+)$", x)
            stem = f"{m.group(1).upper()}_{m.group(2)}_CH{int(m.group(3)):02d}" if m else ""
            out.append((n, stem))
        return out

    def code_of(self, voice_name):
        c = voice_name[:3].upper()
        return c if c in self.codes else ""


# ---------------------------------------------------------------------------------------------------- audio
def read_wave(path):
    """(rate, float samples -1..1) or raises ValueError."""
    rate, s = VR.read_samples(path)
    if np is None:
        raise ValueError("numpy is needed")
    x = np.asarray(s, dtype=np.float64)[: int(rate * MAX_WAV_S)] / 32768.0
    return rate, x


def f0_track(rate, x):
    """Voiced-frame F0 values (Hz) by normalised autocorrelation, 40 ms frames every 20 ms, 60-500 Hz."""
    if rate <= 0 or len(x) < rate * 0.1:
        return []
    f = max(1, int(rate // 8000))
    if f > 1:
        n = len(x) // f * f
        x = x[:n].reshape(-1, f).mean(axis=1)
    r = rate / f
    frame, hop = max(16, int(r * 0.04)), max(1, int(r * 0.02))
    lo, hi = max(2, int(r / 500)), min(frame - 1, int(r / 60))
    out = []
    for i in range(0, len(x) - frame, hop):
        s = x[i:i + frame] - x[i:i + frame].mean()
        e = float(np.dot(s, s))
        if e <= 0 or math.sqrt(e / frame) < 0.02:
            continue
        c = np.array([np.dot(s[:-k], s[k:]) for k in range(lo, hi + 1)]) / e
        k = int(np.argmax(c))
        if c[k] > 0.5:
            out.append(r / (k + lo))
    return out


def pct(vals, p):
    v = sorted(vals)
    return v[min(len(v) - 1, max(0, int(round(p / 100 * (len(v) - 1)))))] if v else 0.0


def measure(path):
    """Seconds, level measures (voice_refs.analyse) and pitch of one clip; raises ValueError."""
    rate, s = VR.read_samples(path)
    m = VR.analyse(rate, s)
    _, x = read_wave(path)
    f0 = f0_track(rate, x)
    m.update({"f0": round(pct(f0, 50), 1), "f0_p10": round(pct(f0, 10), 1), "f0_p90": round(pct(f0, 90), 1),
              "voiced_frames": len(f0)})
    return m


def to_24k(paths, out_path, gap_s=0.25):
    """Join clips (each brought to LEVEL_DB RMS of its speech), resample to 24 kHz, write 16-bit WAV. Returns gains."""
    from scipy.signal import resample_poly  # noqa: WPS433
    parts, gains = [], []
    for p in paths:
        rate, x = read_wave(p)
        m = VR.analyse(*VR.read_samples(p))
        g = LEVEL_DB - m["rms_db"]
        g = max(-12.0, min(12.0, g))
        gains.append(round(g, 1))
        x = x * (10 ** (g / 20))
        g_ = math.gcd(RATE_OUT, rate)
        y = resample_poly(x, RATE_OUT // g_, rate // g_)
        parts.append(y)
        parts.append(np.zeros(int(RATE_OUT * gap_s)))
    y = np.concatenate(parts[:-1]) if parts else np.zeros(1)
    peak = float(np.max(np.abs(y))) if len(y) else 0.0
    if peak > 0.97:
        y = y * (0.97 / peak)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with wave.open(out_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE_OUT)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
    return gains


# ---------------------------------------------------------------------------------------------------- inventory
def clip_index(d):
    """stem -> {"path", "rows": [row...], "codes": set, "texts": set, "chars": set}"""
    clips = {}
    for r in d.rows:
        for name, stem in d.voices_of(r):
            if not stem:
                continue
            c = clips.setdefault(stem, {"path": d.wavs.get(stem), "rows": [], "codes": set(), "texts": set(),
                                        "chars": set(), "names": set()})
            c["rows"].append(r)
            c["codes"].add(d.code_of(name))
            c["names"].add(name)
            c["texts"].add(r.get("台詞", "").strip())
            c["chars"].add(d.character_of(r))
    return clips


def inventory(d, f0_per=24):
    clips = clip_index(d)
    secs, silent = {}, set()
    for stem, c in clips.items():
        p = c["path"]
        if not p:
            continue
        try:
            with wave.open(p, "rb") as w:
                secs[stem] = w.getnframes() / max(1, w.getframerate())
        except (wave.Error, EOFError, OSError):
            continue
    by_char = collections.OrderedDict()
    by_spk = collections.Counter(), collections.Counter()
    for r in d.rows:
        ch, sp = d.character_of(r), d.speaker_of(r)
        vs = d.voices_of(r)
        person = [v for v in vs if d.code_of(v[0])]
        e = by_char.setdefault(ch, {"character": ch, "speakers": collections.Counter(), "lines": 0, "voiced": 0,
                                    "sfx_only": 0, "unvoiced": 0, "codes": collections.Counter(), "stems": set()})
        e["lines"] += 1
        e["speakers"][sp] += 1
        by_spk[0][sp] += 1
        if person:
            e["voiced"] += 1
            by_spk[1][sp] += 1
            for n, st in person:
                e["codes"][d.code_of(n)] += 1
                if st:
                    e["stems"].add(st)
        elif vs:
            e["sfx_only"] += 1
        else:
            e["unvoiced"] += 1
    out = []
    for ch, e in by_char.items():
        stems = sorted(e["stems"])
        sec = sum(secs.get(s, 0.0) for s in stems)
        f0s = []
        sample = [s for s in stems if 1.5 <= secs.get(s, 0) <= 10 and s.upper() not in d.multi]
        step = max(1, len(sample) // f0_per)
        for s in sample[::step][:f0_per]:
            try:
                rate, x = read_wave(clips[s]["path"])
                if VR.analyse(*VR.read_samples(clips[s]["path"]))["speech_db"] < SILENT_DB:
                    silent.add(s)
                    continue
                t = f0_track(rate, x)
                if len(t) >= 10:
                    f0s.append(pct(t, 50))
            except (ValueError, OSError):
                continue
        f0 = round(pct(f0s, 50), 1) if f0s else None
        out.append({"character": ch, "codes": dict(e["codes"].most_common()), "speakers": dict(e["speakers"].most_common()),
                    "lines": e["lines"], "voiced": e["voiced"], "sfx_only": e["sfx_only"], "unvoiced": e["unvoiced"],
                    "clips": len(stems), "seconds": round(sec, 1), "f0_median": f0, "f0_clips": len(f0s),
                    "gender_by_f0": (None if f0 is None else "male" if f0 < 160 else "female" if f0 >= 165 else "?")})
    out.sort(key=lambda e: (-e["unvoiced"], -e["lines"]))
    spk = [{"speaker": s, "lines": n, "voiced": by_spk[1][s], "unvoiced_or_sfx": n - by_spk[1][s],
            "character": d.alias.get(s, s)} for s, n in by_spk[0].most_common()]
    referenced = {s for s in clips if clips[s]["path"]}
    total = {"lines": len(d.rows), "voiced_person": sum(e["voiced"] for e in out),
             "unvoiced": sum(e["unvoiced"] for e in out), "sfx_only": sum(e["sfx_only"] for e in out),
             "wav_files": len(d.wavs), "referenced_clips": len(referenced),
             "multi_utterance_channels": len(d.multi)}
    return {"total": total, "characters": out, "speakers": spk, "codes": d.codes, "aliases": d.alias}


def inventory_md(inv):
    t = inv["total"]
    L = ["# 声の棚卸し(EVE The Lost One)", "",
         f"台詞 {t['lines']} 行(全台本・コードの順。分岐を含み、再生順の1本道ではない)。声優の録音つき {t['voiced_person']} 行、"
         f"効果音だけの声 {t['sfx_only']} 行、**録音なし {t['unvoiced']} 行**。WAV {t['wav_files']} 本、台本から使われる {t['referenced_clips']} 本、"
         f"複数の発話を含むチャンネル {t['multi_utterance_channels']} 本(参照に使わない)。", "",
         "人物 = 03_登場人物.tsv の行(「話者名「…」」の別名をまとめる)。語りは場面の主人公(シーン一覧の推定)ごと。", "",
         "| 人物 | 声の略号 | 台詞 | 録音あり | 録音なし(合成) | 効果音のみ | 録音の本数 | 録音の秒 | 声の高さ中央値 Hz | 話者名の内訳 |",
         "|---|---|---:|---:|---:|---:|---:|---:|---:|---|"]
    for e in inv["characters"]:
        codes = "、".join(f"{k}({v})" for k, v in e["codes"].items()) or "-"
        spk = "、".join(f"{k}({v})" for k, v in list(e["speakers"].items())[:5])
        L.append(f"| {e['character']} | {codes} | {e['lines']} | {e['voiced']} | {e['unvoiced']} | {e['sfx_only']} | {e['clips']} | "
                 f"{e['seconds']} | {e['f0_median'] if e['f0_median'] is not None else '-'} | {spk} |")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------------------------------- references
def emotion_label(text):
    t = text.strip()
    if re.search(r"！.*！|！！|！？|!\?", t):
        return "怒り" if not re.search(r"えっ|まさか|なに|何|嘘|うそ|！？", t) else "驚き"
    if re.search(r"えっ|まさか|！？", t):
        return "驚き"
    if t.endswith(("？", "?")) or re.search(r"[？?]」?$", t):
        return "問い"
    if "！" in t:
        return "喜び" if re.search(r"よかった|嬉し|うれし|ありがと|やった|楽し", t) else "怒り"
    if t.startswith(("……", "‥")) or t.count("……") >= 2:
        return "静か"
    return "普通"


def pool_for(d, clips, code):
    main = d.alias.get(d.codes.get(code, {}).get("main", ""), d.codes.get(code, {}).get("main", ""))
    pool = []
    for stem, c in clips.items():
        if c["codes"] != {code} or not c["path"] or len(c["texts"]) != 1:
            continue
        if stem.upper() in d.multi:
            continue
        if main and c["chars"] != {main}:
            continue
        r0 = c["rows"][0]
        pool.append({"stem": stem, "path": c["path"], "text": next(iter(c["texts"])), "row": r0,
                     "no": int(r0.get("通し番号") or 0), "scene": r0.get("場面", ""), "voice": sorted(c["names"])[0]})
    return main, sorted(pool, key=lambda p: p["no"])


def score_clip(p, relaxed=False):
    ts, trej, notes = VR.text_check(p["text"], relaxed)
    try:
        m = measure(p["path"])
    except ValueError as e:
        return None, [str(e)]
    if m["speech_db"] < SILENT_DB:
        return None, ["silent"]
    as_, arej, rate = VR.audio_check(m, VR.clean_ref_text(p["text"]), relaxed)
    m["mora_per_s"] = round(rate, 2)
    return {"score": round(ts + as_, 1), "text_score": ts, "audio": m, "notes": notes}, trej + arej


def build_refs(d, codes, per_code=8, joined_max=4, emotions=()):
    clips = clip_index(d)
    out = {}
    for code in codes:
        main, pool = pool_for(d, clips, code)
        singles, near = [], []
        pre = []
        for p in pool:
            ts, rej, _ = VR.text_check(p["text"])
            try:
                with wave.open(p["path"], "rb") as w:
                    sec = w.getnframes() / max(1, w.getframerate())
            except (wave.Error, EOFError, OSError):
                continue
            p["seconds"] = round(sec, 2)
            pre.append((p, ts, rej, sec))
        cand = sorted([x for x in pre if not x[2] and 4.0 <= x[3] <= 12.0], key=lambda x: (-(x[1] - abs(x[3] - 7)), x[0]["no"]))
        for p, ts, rej, sec in cand[:80]:
            s, rj = score_clip(p)
            if s and not rj:
                singles.append({**p, **s, "label": emotion_label(p["text"])})
        singles.sort(key=lambda c: (-c["score"], c["no"]))
        # joined pairs: neighbouring lines of the same scene, both clean, 2-6.5 s each
        byno = {p["no"]: (p, ts, rej, sec) for p, ts, rej, sec in pre}
        pairs = []
        for p, ts, rej, sec in pre:
            q = byno.get(p["no"] + 1)
            if not q or q[0]["scene"] != p["scene"] or rej or q[2]:
                continue
            if not (2.0 <= sec <= 6.5 and 2.0 <= q[3] <= 6.5 and 5.0 <= sec + q[3] <= 10.5):
                continue
            pairs.append((ts + q[1] - abs(sec + q[3] + 0.25 - 7.5), p, q[0]))
        pairs.sort(key=lambda x: (-x[0], x[1]["no"]))
        joined = []
        for _, a, b in pairs[:20]:
            sa, ra = score_clip(a, relaxed=True)
            sb, rb = score_clip(b, relaxed=True)
            if not sa or not sb:
                continue
            ra = [x for x in ra if "outside" not in x]
            rb = [x for x in rb if "outside" not in x]
            if ra or rb:
                continue
            fa, fb = sa["audio"]["f0"], sb["audio"]["f0"]
            if fa and fb and abs(fa - fb) / max(fa, fb) > 0.15:
                continue
            joined.append({"parts": [{**a, **sa}, {**b, **sb}], "score": round((sa["score"] + sb["score"]) / 2, 1)})
            if len(joined) >= joined_max:
                break
        emo = {}
        if code in emotions:
            for p, ts, rej, sec in pre:
                if 3.0 <= sec <= 12.0 and not [x for x in rej if x != "digits or letters"]:
                    lab = emotion_label(p["text"])
                    if lab == "普通":
                        continue
                    s, rj = score_clip(p, relaxed=True)
                    if s and not [x for x in rj if "speaking rate" in x or "silent" in x or "clipping" in x]:
                        emo.setdefault(lab, []).append({**p, **s, "label": lab})
            for lab in emo:
                emo[lab].sort(key=lambda c: (-c["score"] - (3 if 4 <= c["seconds"] <= 10 else 0), c["no"]))
                emo[lab] = emo[lab][:3]
        out[code] = {"character": main, "pool": len(pool), "singles": singles[:per_code], "joined": joined, "emotion": emo}
    return out


def asr_check(items, work, python, whisper, ctc, threads=6):
    """Run asr_cpu.py on [{id, wav, text}]; returns id -> {"whisper", "ph_dist", "ok"}."""
    import readings_ng as RN  # noqa: WPS433
    os.makedirs(work, exist_ok=True)
    jobs = [{"id": it["id"], "wav": it["wav"], "word": VR.clean_ref_text(it["text"]), "pre": "", "post": ""} for it in items]
    jp, op = os.path.join(work, "asr_jobs.json"), os.path.join(work, "asr_results.jsonl")
    with io.open(jp, "w", encoding="utf-8") as f:
        json.dump(jobs, f, ensure_ascii=False)
    cmd = [python, "-X", "utf8", os.path.join(HERE, "..", "eve_ng", "asr_cpu.py"), "--jobs", jp, "--out", op,
           "--whisper", whisper, "--ctc", ctc, "--threads", str(threads)]
    subprocess.call(cmd, env=dict(os.environ, CUDA_VISIBLE_DEVICES="", PYTHONUTF8="1"))
    res = RN.read_results(op)
    out = {}
    for it in items:
        r = res.get(it["id"]) or {}
        ph, wp = RN.ph_list(r.get("ph")), RN.ph_list(r.get("word_ph"))
        dist = RN.phoneme_distance(ph, wp) if ph and wp else 1.0
        wh = str(r.get("whisper", ""))
        a = re.sub(r"[\W_ー〜～…‥]+", "", VR.clean_ref_text(it["text"]))
        b = re.sub(r"[\W_ー〜～…‥]+", "", wh)
        sim = 1 - RN.edit_distance(list(a), list(b)) / max(1, len(a), len(b))
        out[it["id"]] = {"whisper": wh, "ph_dist": round(dist, 3), "whisper_sim": round(sim, 3),
                         "ok": dist <= 0.15 or (dist <= 0.22 and sim >= 0.8), "error": r.get("error")}
    return out


def join_texts(texts):
    """Transcripts of joined clips: a part that does not end a sentence gets "。" (the clips are 0.25 s apart)."""
    out = []
    for i, t in enumerate(texts):
        if i < len(texts) - 1 and t and t[-1] not in "。？！?!…、":
            t += "。"
        out.append(t)
    return "".join(out)


def cand_entry(cid, speaker, kind, label, title, parts, wav_rel, basis, m, gains, gap, check=None):
    return {"id": cid, "speaker": speaker, "kind": kind, "label": label, "title": title, "wav": wav_rel,
            "refText": join_texts([VR.clean_ref_text(p["text"]) for p in parts]),
            "parts": [{"id": p["stem"], "scene": p["scene"], "line": int(p["row"].get("台詞番号") or 0), "table_no": p["no"],
                       "seconds": p["seconds"], "text": p["text"], "clean": VR.clean_ref_text(p["text"]),
                       "label": emotion_label(p["text"]), "src": p["path"], "voice": p["voice"], "score": p.get("score"),
                       "check": (check or {}).get(p["stem"])} for p in parts],
            "basis": basis, "rank_note": "", "gains_db": gains, "level_db": LEVEL_DB, "join_gap_s": gap if len(parts) > 1 else 0,
            "seconds": round(m["seconds"], 2), "rate": RATE_OUT, "f0": m["f0"], "f0_p10": m["f0_p10"], "f0_p90": m["f0_p90"],
            "peak_db": round(m["peak_db"], 1), "rms_db": round(m["rms_db"], 1), "silence_pct": round(100 * m["silence_ratio"]),
            "max_gap_s": round(m["max_gap_s"], 2), "flags": [], "score": None, "recommended": False,
            "approval": "要試聴(利用者の耳で承認)"}


def cmd_refs(a):
    d = Data(a.root)
    codes = [c.strip().upper() for c in a.codes.split(",") if c.strip()]
    emotions = {c.strip().upper() for c in (a.emotions or "").split(",") if c.strip()}
    refs = build_refs(d, codes, a.per_code, a.joined, emotions)
    check = {}
    if a.asr:
        items = []
        for code, r in refs.items():
            for c in r["singles"]:
                items.append({"id": c["stem"], "wav": c["path"], "text": c["text"]})
            for j in r["joined"]:
                for p in j["parts"]:
                    items.append({"id": p["stem"], "wav": p["path"], "text": p["text"]})
            for lab, cs in r["emotion"].items():
                for c in cs:
                    items.append({"id": c["stem"], "wav": c["path"], "text": c["text"]})
        seen, uniq = set(), []
        for it in items:
            if it["id"] not in seen:
                seen.add(it["id"])
                uniq.append(it)
        check = asr_check(uniq, a.work, a.python, a.whisper, a.ctc)
    wav_dir = os.path.join(a.out, "refs")
    cands = []
    old = []
    cp = os.path.join(a.out, "candidates.json")
    if os.path.isfile(cp):
        try:
            with io.open(cp, encoding="utf-8") as f:
                old = [c for c in json.load(f) if c.get("speaker_code") not in codes]
        except (OSError, ValueError):
            old = []
    for code, r in refs.items():
        spk = r["character"]
        lst = []
        for i, c in enumerate(r["singles"], 1):
            ok = check.get(c["stem"], {}).get("ok", None)
            lst.append(("single", f"{code.lower()}-S{i}", [c], c["score"], ok, c["label"]))
        for i, j in enumerate(r["joined"], 1):
            oks = [check.get(p["stem"], {}).get("ok", None) for p in j["parts"]]
            ok = None if None in oks else all(oks)
            lst.append(("joined", f"{code.lower()}-J{i}", j["parts"], j["score"], ok, "普通"))
        for lab, cs in r["emotion"].items():
            for i, c in enumerate(cs, 1):
                lst.append(("emotion", f"{code.lower()}-E{LABELS.index(lab) if lab in LABELS else 9}{i}", [c], c["score"],
                            check.get(c["stem"], {}).get("ok", None), lab))
        for kind, cid, parts, score, ok, lab in lst:
            rel = f"refs/{cid}.wav"
            path = os.path.join(a.out, rel)
            gains = to_24k([p["path"] for p in parts], path)
            m = measure(path)
            title = f"{spk} {'単体' if kind == 'single' else 'つなぎ' if kind == 'joined' else lab} ({' + '.join(p['stem'] for p in parts)})"
            e = cand_entry(cid, spk, kind, lab if kind == "emotion" else "", title, parts, rel,
                           f"lo_voices.py 点 {score}", m, gains, 0.25, check)
            e["speaker_code"] = code
            e["score"] = score
            e["asr_ok"] = ok
            if ok is False:
                e["flags"].append("ASR: 書き起こしと録音が合わない疑い")
            cands.append(e)
        plain = [e for e in cands if e["speaker_code"] == code and e["kind"] != "emotion" and e["asr_ok"] is not False]
        if plain:
            best = max(plain, key=lambda e: (e["asr_ok"] is True, e["score"] - (0 if 5.5 <= e["seconds"] <= 9.5 else 5)))
            best["recommended"] = True
            best["rank_note"] = "推奨の第1候補(要試聴)"
    allc = old + cands
    write_private(cp, dump(allc))
    write_private(os.path.join(a.out, "listen.html"), listen_html(allc))
    print(json.dumps({c: {"pool": r["pool"], "singles": len(r["singles"]), "joined": len(r["joined"]),
                          "emotion": {k: len(v) for k, v in r["emotion"].items()}} for c, r in refs.items()}, ensure_ascii=False))
    return 0


def listen_html(cands):
    rows = []
    by = collections.OrderedDict()
    for c in cands:
        by.setdefault(c.get("speaker", ""), []).append(c)
    for spk, cs in by.items():
        rows.append(f"<h2>{html.escape(spk)}</h2><table><tr><th>id</th><th>音声</th><th>書き起こし(refText)</th><th>秒</th>"
                    f"<th>高さ Hz (10-90%)</th><th>点</th><th>ASR</th><th>備考</th></tr>")
        for c in cs:
            asr = c.get("asr_ok")
            wh = " / ".join(html.escape(str((p.get("check") or {}).get("whisper", ""))) for p in c.get("parts", []))
            note = ("★推奨(要試聴) " if c.get("recommended") else "") + html.escape(c.get("label") or c.get("kind", "")) + \
                (" " + html.escape("; ".join(c.get("flags", []))) if c.get("flags") else "")
            rows.append(f"<tr><td>{html.escape(c['id'])}</td><td><audio controls preload=none src=\"{html.escape(c['wav'])}\"></audio></td>"
                        f"<td>{html.escape(c['refText'])}<br><small>Whisper: {wh}</small></td><td>{c['seconds']}</td>"
                        f"<td>{c['f0']} ({c['f0_p10']}-{c['f0_p90']})</td><td>{c.get('score')}</td>"
                        f"<td>{'一致' if asr else '不一致の疑い' if asr is False else '未'}</td><td>{note}</td></tr>")
        rows.append("</table>")
    return ("<!doctype html><meta charset=utf-8><title>参照音声の候補</title><style>body{font-family:sans-serif;margin:16px}"
            "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:4px;font-size:14px;vertical-align:top}"
            "audio{width:220px}</style><h1>参照音声の候補(EVE The Lost One)</h1>"
            "<p>24 kHz・音量 -20 dB RMS にそろえた写し。★は自動の第1候補で、<b>利用者が聞いて承認するまで仮</b>です。"
            "ASR = Whisper と音素認識で書き起こしと録音を照合した結果。</p>" + "".join(rows))


def cmd_pick(a):
    """Set the recommended candidate of some codes by hand (``KYO=kyo-J4:why``) and rewrite the listening page."""
    cp = os.path.join(a.out, "candidates.json")
    with io.open(cp, encoding="utf-8") as f:
        cands = json.load(f)
    for item in a.set:
        code, _, rest = item.partition("=")
        cid, _, why = rest.partition(":")
        code = code.strip().upper()
        if not any(c.get("id") == cid and c.get("speaker_code") == code for c in cands):
            warn(f"{cid}: no such candidate of {code}")
            continue
        for c in cands:
            if c.get("speaker_code") == code:
                c["recommended"] = c.get("id") == cid
                c["rank_note"] = ("推奨の第1候補(要試聴): " + why) if c["recommended"] else ""
    write_private(cp, dump(cands))
    write_private(os.path.join(a.out, "listen.html"), listen_html(cands))
    return 0


def cmd_inventory(a):
    d = Data(a.root)
    inv = inventory(d)
    write_private(os.path.join(a.out, "inventory.json"), dump(inv))
    write_private(os.path.join(a.out, "inventory.md"), inventory_md(inv))
    print(json.dumps(inv["total"], ensure_ascii=False))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("inventory", "refs"):
        p = sub.add_parser(name)
        p.add_argument("--root", required=True)
        p.add_argument("--out", required=True)
    p = sub.choices["refs"]
    p.add_argument("--codes", required=True)
    p.add_argument("--per-code", type=int, default=8)
    p.add_argument("--joined", type=int, default=4)
    p.add_argument("--emotions", default="")
    p.add_argument("--asr", action="store_true")
    p.add_argument("--work", default=r"R:\lostone\voices\asr")
    p.add_argument("--python", default=DEFAULT_PY)
    p.add_argument("--whisper", default=DEFAULT_WHISPER)
    p.add_argument("--ctc", default=DEFAULT_CTC)
    p = sub.add_parser("pick")
    p.add_argument("--out", required=True)
    p.add_argument("set", nargs="+", help="CODE=candidate-id[:why]")
    a = ap.parse_args(argv)
    if inside_repo(a.out):
        warn("--out must be outside the repository")
        return 2
    return {"inventory": cmd_inventory, "refs": cmd_refs, "pick": cmd_pick}[a.cmd](a)


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    sys.exit(main())
