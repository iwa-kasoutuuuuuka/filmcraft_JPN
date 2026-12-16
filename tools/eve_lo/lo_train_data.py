#!/usr/bin/env python3
"""Style-Bert-VITS2 (JP-Extra) training data from the voice recordings of the PS1 "EVE The Lost One" dump.

The dump (the user's own extraction, read only) and everything written here (game text, audio, lists, models)
stay OUTSIDE this repository: --out must not be inside it. Personal study only; nothing is published.

    build   every recorded line with one person's voice -> cleaned transcript, trimmed 44.1 kHz mono 16-bit WAV
            (soxr), metadata (speaker code, line key, emotion label, durations, reasons for dropping) in
            OUT/dataset/meta.jsonl. Drops: silent / several utterances / shared clips / extras codes / non-speech
            / unread Latin or digits / clips outside 2-14 s.
    asr     checks the kept clips against their transcript on the CPU (../eve_ng/asr_cpu.py: Whisper + HuBERT
            phoneme CTC), KYO and KEN first, then the other codes by volume; resumable, cached in OUT/asr_cache/
    g2p     (Style-Bert-VITS2 venv, CPU) the engine's own front end with the project user dictionary on every kept
            transcript: phones/tones/word2ph, compared with the phonemes heard by the CTC model
    lists   esd.list / train.list / val.list / config.json / styles.json for the pilots (p1_kyo, p2_all)
    styles  (after style_gen) style_vectors.npy + style2id from the per-clip style embeddings and styles.json
    dict    the project user dictionary (OUT/dict/user_dict.json + user.dic) from readings_lo.json
    report  counts per speaker / style / drop reason as JSON

Readings: kanji names (person/place/org/term/hard words of confidence 高/中) go to the user dictionary and stay
in the transcript; Latin and digit words of confidence 高/中 are replaced by their katakana reading in the
transcript (the engine's normaliser reads digits by itself, often wrongly). Input is treated as hostile: sizes
are capped, unreadable clips are skipped and reported.
"""

from __future__ import annotations

import argparse
import collections
import io
import json
import math
import os
import random
import re
import subprocess
import sys
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "eve_burst"))
sys.path.insert(0, os.path.join(HERE, "..", "eve_ng"))
sys.dont_write_bytecode = True

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

_REPO = os.path.normcase(os.path.abspath(os.path.join(HERE, "..", "..")))
ROOT = "G:/PS_EVE_LostOne解析データ"
LO = "E:/filmcraft_JPN/lostone_out"
OUT = "G:/Gtemp/lostone_train"      # work root (dataset, ASR cache, dictionary): E: was too slow to write (5 s/file)
PUBLISH = f"{LO}/train"              # reports, meta.jsonl copy, PLAN.md
TMP = "R:/lostone/train"
SBV2_ROOT = os.environ.get("SBV2_ROOT", "G:/Gtemp/sbv2")   # copy of E:/filmcraft_JPN/sbv2 (E: was saturated)
QWEN_PY = r"E:\Zfilmcraft_JPN\tools\qwen3-tts\.venv\Scripts\python.exe"
WHISPER = "G:/Gtemp/models/kotoba-whisper-v2.0-faster"            # copies of E:/filmcraft_JPN/models
CTC = "G:/Gtemp/models/japanese-hubert-base-phoneme-ctc-v4"
RATE = 44100
MIN_S, MAX_S = 1.0, 14.0      # brief said 2 s; 2 s dropped 66 of 143 KYO clips (see PLAN.md)
PAD_S = 0.12             # silence kept before / after the speech
SIL_DB = -48.0           # frame level (dBFS) below which a frame is silence (XA floor is about -65 dB)
GAP_S = 2.0              # inner pause (frames below SIL_DB) that marks a second utterance; 1 s cut real "……" pauses
PEAK_DB = -3.0           # peak after gain (gain is capped, never above +12 dB)
MAX_GAIN_DB = 12.0
MAX_SRC_S = 60.0
EXTRAS = {"ETM", "ETW"}  # codes shared by several unnamed extras: not one voice
MIN_SPK_CLIPS = 20       # a speaker with fewer clean clips is left out of the multi-speaker pilot
MIN_STYLE = 8            # a style with fewer clips is merged
ASR_BATCH = 1500
DICT_PRIORITY = 10       # highest: the plain dictionary has 杏子 = アンズ and wins at the default priority 5
FIRST = ("KYO", "KEN")

# emotion label (emotion/TAXONOMY.md) -> style per speaker; labels missing from a map fall back to Neutral
STYLE_MAP = {
    "KYO": {"neutral": "Neutral", "calm": "Neutral", "happy": "Neutral", "tense": "Tense", "angry": "Tense",
            "surprised": "Surprised", "sad": "Sad", "whisper": "Whisper", "question": "Question",
            "sarcastic": "Neutral"},
    "KEN": {"neutral": "Neutral", "calm": "Neutral", "happy": "Happy", "tense": "Tense", "angry": "Tense",
            "surprised": "Surprised", "sad": "Sad", "whisper": "Whisper", "question": "Question",
            "sarcastic": "Neutral"},
}
PILOTS = {
    "p1_kyo": {"codes": ["KYO"], "epochs": 200, "batch": 4, "val": 2},
    "p1_ken": {"codes": ["KEN"], "epochs": 200, "batch": 2, "val": 2},   # batch 2: shares the GPU with another job (~5 GB)
    # P2: ~6k clips -> ~1.5k steps/epoch at batch 4; 20 epochs ~ 30k steps. KYO/KEN lines repeated 3x in train.list
    "p2_all": {"codes": None, "epochs": 20, "batch": 4, "val": 12, "oversample": {"KYO": 3, "KEN": 3}},
}

LAUGH = re.compile(r"(ははは|あはは|うふふ|ふふふ|くくく|ククク|ひひひ|へへへ|ハハハ|フフフ|ぎゃあ|ギャア|きゃあ|キャア"
                   r"|うわあ+|ぐあ+|ぬお+|あああ|ひいい|ぐっ|ぐぅ|うぐ)")
RUBY = re.compile(r"[｜|]([^《｜|]+)《([^》]*)》|([一-鿿々]+)《([^》]*)》")
KEEP_PUNCT = "。、？！…"
WORD_CHARS = re.compile(r"[ぁ-ゖァ-ヺ一-鿿々〆ヵヶ]")
LATIN_DIGIT = re.compile(r"[0-9A-Za-z０-９Ａ-Ｚａ-ｚ]")


def warn(m):
    print(m, file=sys.stderr, flush=True)


def inside_repo(path):
    p = os.path.normcase(os.path.abspath(path))
    return p == _REPO or p.startswith(_REPO + os.sep)


def guard(path):
    if inside_repo(path):
        raise ValueError(f"{path}: inside the repository; game data must stay outside")
    return path


def write_text(path, text):
    guard(path)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def load_json(path, default=None):
    try:
        with io.open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def read_jsonl(path):
    out = []
    try:
        with io.open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if isinstance(o, dict):
                    out.append(o)
    except OSError:
        pass
    return out


def write_jsonl(path, rows):
    write_text(path, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


# ---------------------------------------------------------------------------------------------------- readings
def to_kata(s):
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


def load_readings(path):
    """(replace, dictionary): replace = [(surface, katakana)] longest first for Latin/digit words;
    dictionary = {surface: katakana} for the other words. Only confidence 高/中 with a reading."""
    d = (load_json(path, {}) or {}).get("words", {})
    rep, dic = [], {}
    if not isinstance(d, dict):
        return rep, dic
    for surf, e in d.items():
        if not isinstance(e, dict) or not isinstance(surf, str) or not surf.strip():
            continue
        rd = str(e.get("reading") or "").strip()
        if e.get("confidence") not in ("高", "中") or not rd or not re.fullmatch(r"[ぁ-ゖァ-ヺー]+", rd):
            continue
        if LATIN_DIGIT.search(surf):
            rep.append((surf, to_kata(rd)))
        elif not re.fullmatch(r"[ぁ-ゖァ-ヺー]+", surf):
            dic[surf] = to_kata(rd)
    rep.sort(key=lambda x: -len(x[0]))
    return rep, dic


def apply_replace(text, rep):
    used = []
    for s, k in rep:
        if s in text:
            text = text.replace(s, k)
            used.append(s)
    return text, used


# ---------------------------------------------------------------------------------------------------- text
def clean_text(raw, rep=()):
    """(transcript for training, flags). Keeps 。、？！… (prosody); drops brackets, quotes and markers."""
    flags = []
    t = str(raw or "")[:400]
    t = RUBY.sub(lambda m: (m.group(2) if m.group(1) is not None else m.group(4)) or (m.group(1) or m.group(3)), t)
    if re.search(r"[（(].*[）)]", t):
        flags.append("inner_voice")
    t = t.replace("SNAKE", "ＳＮＡＫＥ").replace("ADONIS", "ＡＤＯＮＩＳ")   # the two gaiji names decode as ASCII
    t, used = apply_replace(t, list(rep) + [("ＳＮＡＫＥ", "スネーク"), ("ＡＤＯＮＩＳ", "アドニス")])
    t = re.sub(r"[‥]+", lambda m: "…" * len(m.group(0)), t)
    t = re.sub(r"[〜～]", "ー", t)
    t = re.sub(r"[（）()「」『』“”\"＜＞<>〈〉《》【】［］\[\]▽▼△▲☆★♪♡・]", "", t)
    t = re.sub(r"[―─━‐－]{1,}", "…", t)
    t = t.replace("／", "、").replace("!", "！").replace("?", "？").replace(",", "、").replace("．", "。")
    t = re.sub(r"(?<=[。、？！…])[\s\u3000]+", "", t)
    t = re.sub(r"[\s\u3000]+", "、", t.strip())
    t = re.sub(r"…{3,}", "……", t)
    t = re.sub(r"、{2,}", "、", t)
    t = re.sub(r"^[、。…]+", "", t)                 # an opening pause is not spoken
    t = re.sub(r"[、]+$", "", t)
    if used:
        flags.append("reading:" + "/".join(used))
    if LATIN_DIGIT.search(t):
        flags.append("latin_or_digit")
    if not WORD_CHARS.search(t):
        flags.append("no_words")
    if LAUGH.search(t):
        flags.append("nonspeech")
    return t, flags


def asr_text(text, dic):
    """The transcript as the CPU recogniser's front end should read it: dictionary words as katakana."""
    for s in sorted(dic, key=len, reverse=True):
        text = text.replace(s, dic[s])
    return text


# ---------------------------------------------------------------------------------------------------- audio
def read_wav(path):
    with wave.open(path, "rb") as w:
        ch, sw, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        if sw != 2 or ch < 1 or rate < 8000 or rate > 192000 or n <= 0:
            raise ValueError("unsupported WAV")
        n = min(n, int(rate * MAX_SRC_S))
        raw = w.readframes(n)
    a = np.frombuffer(raw[: len(raw) // (2 * ch) * 2 * ch], dtype="<i2").astype(np.float64) / 32768.0
    if ch > 1:
        a = a.reshape(-1, ch).mean(axis=1)
    return rate, a


def frame_db(x, rate, hop_s=0.01):
    hop = max(1, int(rate * hop_s))
    n = len(x) // hop
    if n <= 0:
        return np.zeros(0), hop
    f = x[: n * hop].reshape(n, hop)
    rms = np.sqrt(np.mean(f * f, axis=1))
    return 20 * np.log10(np.maximum(rms, 1e-9)), hop


def analyse(x, rate):
    """speech bounds (samples), longest inner silence (s), peak dB, rms dB of the speech, all_zero."""
    if len(x) == 0 or not np.any(x):
        return {"all_zero": True}
    db, hop = frame_db(x, rate)
    on = np.nonzero(db > SIL_DB)[0]
    if len(on) == 0:
        return {"all_zero": False, "no_speech": True}
    a, b = int(on[0]), int(on[-1]) + 1
    inner = db[a:b] <= SIL_DB
    longest = run = 0
    for v in inner:
        run = run + 1 if v else 0
        longest = max(longest, run)
    s0, s1 = max(0, a * hop - int(PAD_S * rate)), min(len(x), b * hop + int(PAD_S * rate))
    seg = x[a * hop:b * hop]
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    return {"all_zero": False, "start": s0, "end": s1, "speech_s": round((b - a) * hop / rate, 3),
            "gap_s": round(longest * hop / rate, 3), "peak_db": round(20 * math.log10(max(peak, 1e-9)), 2),
            "rms_db": round(10 * math.log10(max(float(np.mean(seg * seg)) if len(seg) else 0.0, 1e-12)), 2)}


def write_clip(x, rate, path):
    import soxr  # noqa: WPS433

    y = soxr.resample(x.astype(np.float64), rate, RATE, quality="HQ")
    peak = float(np.max(np.abs(y))) if len(y) else 0.0
    gain_db = 0.0
    if peak > 0:
        gain_db = min(MAX_GAIN_DB, PEAK_DB - 20 * math.log10(peak))
    y = np.clip(y * (10 ** (gain_db / 20)), -1.0, 1.0)
    guard(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with wave.open(tmp, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((y * 32767).astype("<i2").tobytes())
    os.replace(tmp, path)
    return round(gain_db, 2), round(len(y) / RATE, 3)


# ---------------------------------------------------------------------------------------------------- build
def collect(root):
    """[{stem, code, path, row-derived fields, exclude}] for every clip used by exactly one person line."""
    import lo_voices as LV  # noqa: WPS433

    d = LV.Data(root)
    clips = LV.clip_index(d)
    multi = {m.upper() for m in d.multi if m}
    seen, out = set(), []
    for r in d.rows:
        person = [(n, s) for n, s in d.voices_of(r) if d.code_of(n)]
        if not person:
            continue
        code = d.code_of(person[0][0])
        stem = person[0][1]
        c = clips.get(stem) or {}
        path = c.get("path")
        if not stem or not path or stem in seen:
            continue
        seen.add(stem)
        ex = []
        if len(person) != 1:
            ex.append("several_clips")
        if stem.upper() in multi:          # lo_voices.Data.multi spells "_chNN" in lower case: compare upper
            ex.append("multi_utterance")
        if len(c.get("texts", ())) > 1 or len(c.get("codes", ())) > 1:
            ex.append("clip_shared")
        if code in EXTRAS:
            ex.append("extras_code")
        out.append({"id": stem.upper(), "code": code, "src": path, "key": f"lo-{r.get('シーン名', '')}-{r.get('番地', '')}",
                    "scene": r.get("場面", ""), "character": d.character_of(r), "speaker_name": d.speaker_of(r),
                    "raw": r.get("台詞", "").strip(), "exclude": ex})
    return out


def cmd_build(a):
    if np is None:
        warn("numpy is needed")
        return 2
    ds = guard(os.path.join(a.out, "dataset"))
    rep, dic = load_readings(a.readings)
    labels = (load_json(a.labels, {}) or {}).get("lines", {})
    old = {m["id"]: m for m in read_jsonl(os.path.join(ds, "meta.jsonl")) if "id" in m}
    items = collect(a.root)
    if a.codes:
        want = set(a.codes.split(","))
        keep_old = [m for i, m in old.items() if m.get("code") not in want]
        items = [it for it in items if it["code"] in want]
    else:
        keep_old = []
    rows = []
    for n, it in enumerate(items, 1):
        text, flags = clean_text(it["raw"], rep)
        ex = list(it["exclude"]) + [f for f in flags if f in ("latin_or_digit", "no_words", "nonspeech")]
        m = dict(it, text=text, flags=[f for f in flags if f not in ex], asr_text=asr_text(text, dic))
        lab = labels.get(it["id"]) if isinstance(labels, dict) else None
        if isinstance(lab, dict):
            m.update(emotion=lab.get("label"), intensity=lab.get("intensity"), emotion_conf=lab.get("confidence"))
        prev = old.get(it["id"]) or {}
        for k in ("asr", "g2p"):
            if k in prev and prev.get("text") == text:
                m[k] = prev[k]
        try:
            rate, x = read_wav(it["src"])
            an = analyse(x, rate)
            m["src_s"] = round(len(x) / rate, 3)
            if an.get("all_zero"):
                ex.append("silent")
            elif an.get("no_speech"):
                ex.append("no_speech")
            else:
                m.update(speech_s=an["speech_s"], gap_s=an["gap_s"], peak_db=an["peak_db"], rms_db=an["rms_db"])
                dur = (an["end"] - an["start"]) / rate
                if an["gap_s"] >= GAP_S:
                    ex.append("inner_gap")
                if dur < MIN_S:
                    ex.append("too_short")
                if dur > MAX_S:
                    ex.append("too_long")
                if not ex:
                    rel = f"{it['code']}/{it['id']}.wav"
                    path = os.path.join(ds, "wavs", it["code"], it["id"] + ".wav")
                    if not (os.path.isfile(path) and prev.get("dur_s") and not a.force):
                        m["gain_db"], m["dur_s"] = write_clip(x[an["start"]:an["end"]], rate, path)
                    else:
                        m["gain_db"], m["dur_s"] = prev.get("gain_db"), prev.get("dur_s")
                    m["wav"] = rel
        except (OSError, ValueError, wave.Error, EOFError) as e:
            ex.append(f"unreadable:{type(e).__name__}")
        m["exclude"] = ex
        rows.append(m)
        if n % 500 == 0:
            warn(json.dumps({"build": n, "of": len(items)}))
    rows = keep_old + rows
    rows.sort(key=lambda r: (r.get("code", ""), r.get("id", "")))
    write_jsonl(os.path.join(ds, "meta.jsonl"), rows)
    write_dict_json(os.path.join(a.out, "dict"), dic)
    print(json.dumps(summary(rows), ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------------------------------- user dict
def write_dict_json(dict_dir, dic):
    """Our word list in the user-dictionary input format of the engine (surface, katakana, accent unknown = -1).
    `dict --compile` (engine venv) turns it into the engine's user_dict.json + user.dic in the same folder."""
    words = [{"surface": s, "pronunciation": k} for s, k in sorted(dic.items())]
    write_text(os.path.join(dict_dir, "words.json"), json.dumps(words, ensure_ascii=False, indent=1) + "\n")


def compile_dict(dict_dir, sbv2_root=SBV2_ROOT):
    """Engine venv only: words.json -> user_dict.json (accent from the engine's own estimate of the reading)
    -> user.dic, and loads it into this process's front end. Never touches the engine's dict_data/."""
    sys.path.insert(0, sbv2_root)
    from pathlib import Path  # noqa: WPS433

    from style_bert_vits2.nlp.japanese import pyopenjtalk_worker as pw  # noqa: WPS433
    from style_bert_vits2.nlp.japanese import user_dict as ud  # noqa: WPS433

    pw.initialize_worker()
    words = load_json(os.path.join(dict_dir, "words.json"), []) or []
    entries = {}
    import uuid  # noqa: WPS433

    for w in words[:5000]:
        s, k = str(w.get("surface", "")), str(w.get("pronunciation", ""))
        if not s or not k:
            continue
        acc = accent_of(pw, k)
        try:
            entries[str(uuid.uuid5(uuid.NAMESPACE_URL, "lo:" + s))] = ud._create_word(surface=s, pronunciation=k, accent_type=acc, priority=DICT_PRIORITY)
        except Exception as e:  # noqa: BLE001  one bad word must not stop the others
            warn(f"dict {s}: {e}")
    uj, dic = Path(dict_dir) / "user_dict.json", Path(dict_dir) / "user.dic"
    ud._write_to_json(entries, uj)
    ud.update_dict(default_dict_path=Path(sbv2_root) / "dict_data" / "default.csv", user_dict_path=uj, compiled_dict_path=dic)
    return len(entries)


def accent_of(pw, kata):
    """Accent nucleus (mora index, 0 = flat) the front end gives the reading written in katakana."""
    try:
        njd = pw.run_frontend(kata)
        acc = int(njd[0].get("acc", 0)) if njd else 0
        nm = sum(int(w.get("mora_size", 0)) for w in njd) if njd else 0
        return acc if 0 <= acc <= max(1, nm) else 0
    except Exception:  # noqa: BLE001
        return 0


def cmd_dict(a):
    n = compile_dict(os.path.join(a.out, "dict"))
    print(json.dumps({"words": n}))
    return 0


# ---------------------------------------------------------------------------------------------------- asr
def judge(text_ph, heard, whisper, text):
    import readings_ng as RN  # noqa: WPS433

    ph, wp = RN.ph_list(heard), RN.ph_list(text_ph)
    dist = RN.phoneme_distance(ph, wp) if ph and wp else 1.0
    a = re.sub(r"[\W_ー〜～…‥]+", "", text)
    b = re.sub(r"[\W_ー〜～…‥]+", "", whisper or "")
    sim = 1 - RN.edit_distance(list(a), list(b)) / max(1, len(a), len(b))
    run = max_error_run(RN.norm_ph(ph), RN.norm_ph(wp)) if ph and wp else 99
    return {"ph_dist": round(dist, 3), "whisper_sim": round(sim, 3), "err_run": run, "whisper": (whisper or "")[:200],
            "ok": bool(((dist <= 0.15 or (dist <= 0.22 and sim >= 0.8)) and run < MAX_ERR_RUN)
                       or (sim >= 0.95 and dist <= 0.35))}   # Whisper word for word: CTC noise on a short line


MAX_ERR_RUN = 4   # this many wrong phonemes within ERR_WINDOW steps = a misread word (記憶 read メモリー), not noise
ERR_WINDOW = 6


def max_error_run(a, b, cap=600, window=ERR_WINDOW):
    """Most edit operations (substitution/insertion/deletion) inside any `window` consecutive steps of an optimal
    alignment: a misread word gives a dense cluster, recogniser noise gives scattered single errors."""
    a, b = list(a)[:cap], list(b)[:cap]
    n, m = len(a), len(b)
    d = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        d[i][0] = i
    for j in range(m + 1):
        d[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
    ops, i, j = [], n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and d[i][j] == d[i - 1][j - 1] + (a[i - 1] != b[j - 1]):
            ops.append(int(a[i - 1] != b[j - 1]))
            i, j = i - 1, j - 1
        elif i > 0 and d[i][j] == d[i - 1][j] + 1:
            ops.append(1)
            i -= 1
        else:
            ops.append(1)
            j -= 1
    best = 0
    for k in range(len(ops)):
        best = max(best, sum(ops[k:k + window]))
    return best


def code_order(rows):
    n = collections.Counter(r["code"] for r in rows if not r.get("exclude"))
    rest = sorted((c for c in n if c not in FIRST), key=lambda c: (-n[c], c))
    return [c for c in FIRST if c in n] + rest


def cmd_asr(a):
    ds = os.path.join(a.out, "dataset")
    mp = os.path.join(ds, "meta.jsonl")
    rows = read_jsonl(mp)
    cache = guard(os.path.join(a.out, "asr_cache"))
    os.makedirs(cache, exist_ok=True)
    order = [c for c in (a.codes.split(",") if a.codes else code_order(rows))]
    for code in order:
        todo = [r for r in rows if r.get("code") == code and not r.get("exclude") and r.get("wav") and "asr" not in r]
        if not todo:
            continue
        res_path = os.path.join(cache, f"asr_{code}.jsonl")
        for i in range(0, len(todo), ASR_BATCH):
            part = todo[i:i + ASR_BATCH]
            jobs = [{"id": r["id"], "wav": os.path.join(ds, "wavs", r["wav"]).replace("\\", "/"),
                     "word": r.get("asr_text") or r["text"], "pre": "", "post": ""} for r in part]
            jp = os.path.join(TMP, f"asr_jobs_{code}.json")
            os.makedirs(TMP, exist_ok=True)
            with io.open(jp, "w", encoding="utf-8") as f:
                json.dump(jobs, f, ensure_ascii=False)
            cmd = [a.python, "-X", "utf8", os.path.join(HERE, "..", "eve_ng", "asr_cpu.py"), "--jobs", jp, "--out", res_path,
                   "--whisper", a.whisper, "--ctc", a.ctc, "--threads", str(max(1, min(4, a.threads)))]
            warn(json.dumps({"asr": code, "clips": len(part)}))
            subprocess.call(cmd, env=dict(os.environ, CUDA_VISIBLE_DEVICES="", PYTHONUTF8="1", OMP_NUM_THREADS="4"))
        merge_asr(rows, cache)
        write_jsonl(mp, rows)
        if a.one:
            break
    merge_asr(rows, cache)
    write_jsonl(mp, rows)
    print(json.dumps(summary(rows), ensure_ascii=False))
    return 0


def cmd_rejudge(a):
    """Judge the cached ASR results again (after a change of the rules); no recognition is run."""
    mp = os.path.join(a.out, "dataset", "meta.jsonl")
    rows = read_jsonl(mp)
    for r in rows:
        r.pop("asr", None)
    merge_asr(rows, os.path.join(a.out, "asr_cache"))
    write_jsonl(mp, rows)
    print(json.dumps(summary(rows), ensure_ascii=False))
    return 0


def merge_asr(rows, cache):
    res = {}
    for fn in os.listdir(cache) if os.path.isdir(cache) else ():
        if fn.startswith("asr_") and fn.endswith(".jsonl"):
            for o in read_jsonl(os.path.join(cache, fn)):
                if isinstance(o.get("id"), str):
                    res[o["id"]] = o
    for r in rows:
        o = res.get(r.get("id"))
        if o and "asr" not in r and not r.get("exclude"):
            if o.get("error"):
                r["asr"] = {"ok": False, "error": str(o["error"])[:200]}
            else:
                r["asr"] = judge(o.get("word_ph"), o.get("ph"), o.get("whisper"), r.get("asr_text") or r["text"])
                r["asr"]["heard_ph"] = o.get("ph")


# ---------------------------------------------------------------------------------------------------- g2p
SBV2_TO_OJT = {"q": "cl", "a:": "a", "i:": "i", "u:": "u", "e:": "e", "o:": "o"}


def sbv2_to_ojt(phones):
    out = []
    for p in phones:
        if p in ("_", "SP", "UNK") or p in "!?…,.'-":
            continue
        out.append(SBV2_TO_OJT.get(p, p))
    return out


def cmd_g2p(a):
    """Engine venv: engine front end + project dictionary on every kept transcript (CPU)."""
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    ds = os.path.join(a.out, "dataset")
    mp = os.path.join(ds, "meta.jsonl")
    rows = read_jsonl(mp)
    os.chdir(SBV2_ROOT)
    compile_dict(os.path.join(a.out, "dict"))
    from style_bert_vits2.nlp import clean_text as sb_clean  # noqa: WPS433

    import readings_ng as RN  # noqa: WPS433

    n = 0
    for r in rows:
        if r.get("exclude") or not r.get("wav"):
            continue
        if r.get("g2p", {}).get("text") == r["text"] and not a.force:
            continue
        try:
            norm, phones, tones, w2p = sb_clean(text=r["text"], language="JP", use_jp_extra=True, raise_yomi_error=True)
            g = {"text": r["text"], "norm": norm, "phones": " ".join(phones), "tones": " ".join(str(t) for t in tones),
                 "word2ph": " ".join(str(t) for t in w2p)}
            heard = (r.get("asr") or {}).get("heard_ph")
            if heard:
                h, e = RN.ph_list(heard), RN.ph_list(sbv2_to_ojt(phones))
                g["ph_dist"] = round(RN.phoneme_distance(h, e), 3)
                g["err_run"] = max_error_run(RN.norm_ph(h), RN.norm_ph(e))
        except Exception as e:  # noqa: BLE001  a text the front end cannot read is dropped, not fatal
            g = {"text": r["text"], "error": f"{type(e).__name__}: {str(e)[:160]}"}
        r["g2p"] = g
        n += 1
        if n % 500 == 0:
            warn(json.dumps({"g2p": n}))
    write_jsonl(mp, rows)
    print(json.dumps({"g2p_done": n, **summary(rows)}, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------------------------------- selection
def usable(r, require_asr=True, max_g2p_dist=0.25):
    """(ok, reason) for training."""
    if r.get("exclude"):
        return False, r["exclude"][0].split(":")[0]
    if not r.get("wav"):
        return False, "no_wav"
    asr = r.get("asr")
    if require_asr:
        if not asr:
            return False, "asr_pending"
        if not asr.get("ok"):
            return False, "asr_mismatch"
    g = r.get("g2p") or {}
    if not g.get("phones"):
        return False, "g2p_pending" if not g.get("error") else "g2p_error"
    if g.get("ph_dist") is not None and (g["ph_dist"] > max_g2p_dist or g.get("err_run", 0) >= MAX_ERR_RUN):
        return False, "g2p_vs_heard"
    return True, ""


def style_of(r):
    m = STYLE_MAP.get(r.get("code"))
    if not m:
        return "Neutral"
    return m.get(r.get("emotion") or "neutral", "Neutral")


def merge_rare(counts_by_style, minimum=MIN_STYLE):
    """style -> style after merging the ones with fewer than `minimum` clips into Neutral."""
    return {s: (s if (s == "Neutral" or n >= minimum) else "Neutral") for s, n in counts_by_style.items()}


def train_line(ds, r, spk):
    g = r["g2p"]
    wav = os.path.join(ds, "wavs", r["wav"]).replace("\\", "/")
    return f"{wav}|{spk}|JP|{g['norm']}|{g['phones']}|{g['tones']}|{g['word2ph']}\n"


def cmd_lists(a):
    ds = os.path.join(a.out, "dataset")
    rows = read_jsonl(os.path.join(ds, "meta.jsonl"))
    base = load_json(os.path.join(SBV2_ROOT, "configs", "config_jp_extra.json"), None)
    if not base:
        warn("configs/config_jp_extra.json of the engine not found")
        return 2
    ok_rows = [r for r in rows if usable(r, require_asr=not a.no_asr)[0]]
    per_code = collections.Counter(r["code"] for r in ok_rows)
    rng = random.Random(42)
    report = {}
    for name, p in PILOTS.items():
        if a.pilot and name not in a.pilot.split(","):
            continue
        p = dict(p)
        if a.batch:
            p["batch"] = max(1, min(16, a.batch))
        if a.epochs:
            p["epochs"] = max(1, min(1000, a.epochs))
        codes = p["codes"] or sorted(c for c, n in per_code.items() if n >= MIN_SPK_CLIPS)
        sel = [r for r in ok_rows if r["code"] in codes]
        if not sel:
            warn(f"{name}: no usable clips yet")
            continue
        pdir = guard(os.path.join(ds, name))
        os.makedirs(os.path.join(pdir, "models"), exist_ok=True)
        by_spk = collections.defaultdict(list)
        for r in sel:
            by_spk[r["code"]].append(r)
        train, val = [], []
        nval = p["val"] if len(by_spk) == 1 else 1      # multi-speaker: one per speaker, the big ones first
        for spk in sorted(by_spk, key=lambda s: -len(by_spk[s])):
            rs = sorted(by_spk[spk], key=lambda r: r["id"])
            k = max(0, min(nval, p["val"] - len(val), len(rs) - 10))
            idx = set(rng.sample(range(len(rs)), k)) if k else set()
            rep = int((p.get("oversample") or {}).get(spk, 1))
            for i, r in enumerate(rs):
                if i in idx:
                    val.append(train_line(ds, r, spk))
                else:
                    train.extend([train_line(ds, r, spk)] * max(1, min(5, rep)))
        write_text(os.path.join(pdir, "esd.list"), "".join(f"{r['wav']}|{r['code']}|JP|{r['text']}\n" for r in sel))
        write_text(os.path.join(pdir, "train.list"), "".join(train))
        write_text(os.path.join(pdir, "val.list"), "".join(val))
        cfg = json.loads(json.dumps(base))
        cfg["model_name"] = f"lo_{name}"
        spk2id = {s: i for i, s in enumerate(sorted(by_spk))}
        cfg["data"].update(training_files=os.path.join(pdir, "train.list").replace("\\", "/"),
                           validation_files=os.path.join(pdir, "val.list").replace("\\", "/"),
                           spk2id=spk2id, n_speakers=len(spk2id))
        steps_per_epoch = max(1, math.ceil(len(train) / p["batch"]))
        cfg["train"].update(batch_size=p["batch"], epochs=p["epochs"], eval_interval=1000, log_interval=50,
                            bf16_run=False, fp16_run=False)
        # styles: per speaker; in a multi-speaker model a style is named <SPK>_<Style>
        cnt = collections.Counter((r["code"], style_of(r)) for r in sel)
        styles = collections.defaultdict(list)
        for spk in sorted(by_spk):
            merge = merge_rare({s: n for (c, s), n in cnt.items() if c == spk})
            for r in by_spk[spk]:
                st = merge.get(style_of(r), "Neutral")
                key = st if len(by_spk) == 1 else f"{spk}_{st}"
                styles[key].append(r["wav"])
        names = (["Neutral"] if "Neutral" in styles else []) + sorted(s for s in styles if s != "Neutral")
        cfg["data"]["num_styles"] = len(names)
        cfg["data"]["style2id"] = {s: i for i, s in enumerate(names)}
        write_text(os.path.join(pdir, "config.json"), json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
        write_text(os.path.join(pdir, "styles.json"), json.dumps(
            {"note": "style -> clips (relative to dataset/wavs). Styles do not change training (each clip trains with "
                     "its own style embedding); they are means used at inference. Rebuild with `styles` after style_gen.",
             "map": STYLE_MAP, "min_style": MIN_STYLE, "styles": {s: styles[s] for s in names}},
            ensure_ascii=False, indent=1) + "\n")
        secs = sum(float(r.get("dur_s") or 0) for r in sel)
        report[name] = {"speakers": len(spk2id), "clips": len(sel), "train": len(train), "val": len(val),
                        "minutes": round(secs / 60, 1), "steps_per_epoch": steps_per_epoch,
                        "steps": steps_per_epoch * p["epochs"], "epochs": p["epochs"],
                        "styles": {s: len(styles[s]) for s in names}}
    write_text(os.path.join(a.out, "lists_report.json"), json.dumps(report, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps(report, ensure_ascii=False))
    return 0


def cmd_styles(a):
    """After style_gen: style_vectors.npy (Neutral = mean of the Neutral clips, or of all) + config style2id."""
    pdir = os.path.join(a.out, "dataset", a.pilot)
    st = load_json(os.path.join(pdir, "styles.json"), {}) or {}
    wavs = os.path.join(a.out, "dataset", "wavs")
    names, vecs, counts = [], [], {}
    for s, files in (st.get("styles") or {}).items():
        v = []
        for f in files:
            p = os.path.join(wavs, f + ".npy")
            if os.path.isfile(p):
                try:
                    x = np.load(p)
                    if np.all(np.isfinite(x)):
                        v.append(x)
                except (OSError, ValueError):
                    pass
        if v:
            names.append(s)
            vecs.append(np.mean(v, axis=0))
            counts[s] = len(v)
    if not names:
        warn("no style embeddings found: run style_gen first")
        return 2
    target = a.model_dir or pdir
    np.save(os.path.join(target, "style_vectors.npy"), np.stack(vecs).astype(np.float32))
    for cfgp in {os.path.join(pdir, "config.json"), os.path.join(target, "config.json")}:
        cfg = load_json(cfgp)
        if cfg:
            cfg["data"]["num_styles"] = len(names)
            cfg["data"]["style2id"] = {s: i for i, s in enumerate(names)}
            write_text(cfgp, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"styles": counts, "out": target}, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------------------------------- report
def summary(rows):
    out = {"clips": len(rows)}
    per = collections.defaultdict(lambda: collections.Counter())
    secs = collections.Counter()
    for r in rows:
        ok, why = usable(r)
        c = r.get("code", "?")
        per[c]["total"] += 1
        per[c]["ok" if ok else why] += 1
        if ok:
            secs[c] += float(r.get("dur_s") or 0)
    out["per_code"] = {c: dict(v, minutes=round(secs[c] / 60, 2)) for c, v in sorted(per.items())}
    tot = collections.Counter()
    for v in per.values():
        tot.update(v)
    out["all"] = dict(tot, minutes=round(sum(secs.values()) / 60, 1))
    return out


def cmd_report(a):
    """Counts as JSON in the work root, published (with meta.jsonl and lists_report.json) to --publish."""
    import shutil  # noqa: WPS433

    rows = read_jsonl(os.path.join(a.out, "dataset", "meta.jsonl"))
    s = summary(rows)
    s["drops"] = dict(collections.Counter(usable(r)[1] for r in rows if not usable(r)[0]).most_common())
    text = json.dumps(s, ensure_ascii=False, indent=1) + "\n"
    write_text(os.path.join(a.out, "report.json"), text)
    if a.publish:
        write_text(os.path.join(a.publish, "report.json"), text)
        for src, dst in ((os.path.join(a.out, "dataset", "meta.jsonl"), "meta.jsonl"),
                         (os.path.join(a.out, "lists_report.json"), "lists_report.json")):
            if os.path.isfile(src):
                shutil.copyfile(src, guard(os.path.join(a.publish, dst)))
    print(json.dumps(s, ensure_ascii=False))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["build", "asr", "rejudge", "g2p", "lists", "styles", "dict", "report"])
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--out", default=OUT, help="work root (dataset, ASR cache, dictionary)")
    ap.add_argument("--publish", default=PUBLISH, help="report: where report.json / meta.jsonl copies go")
    ap.add_argument("--readings", default=f"{LO}/readings/readings_lo.json")
    ap.add_argument("--labels", default=f"{LO}/emotion/labels_recorded.json")
    ap.add_argument("--codes", default="")
    ap.add_argument("--pilot", default="")
    ap.add_argument("--model-dir", default="")
    ap.add_argument("--python", default=QWEN_PY)
    ap.add_argument("--whisper", default=WHISPER)
    ap.add_argument("--ctc", default=CTC)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--one", action="store_true", help="asr: stop after one speaker code")
    ap.add_argument("--no-asr", action="store_true", help="lists: do not require the ASR check (testing only)")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--batch", type=int, default=0, help="lists: batch size instead of the pilot's")
    ap.add_argument("--epochs", type=int, default=0, help="lists: epochs instead of the pilot's")
    a = ap.parse_args(argv)
    guard(a.out)
    return {"build": cmd_build, "asr": cmd_asr, "rejudge": cmd_rejudge, "g2p": cmd_g2p, "lists": cmd_lists, "styles": cmd_styles,
            "dict": cmd_dict, "report": cmd_report}[a.cmd](a)


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    sys.exit(main())
