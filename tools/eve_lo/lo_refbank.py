#!/usr/bin/env python3
"""Reference bank v2 for the cloned voices of 杏子 (KYO) and 見城 (KEN) in *EVE The Lost One* (user's own dump), and
the choice of a reference per line by emotion AND measured prosody.

Why: the Qwen3-TTS clone copies its reference (E:/filmcraft_JPN/lostone_out/prosody/DIAGNOSIS.md 1.2). One fast,
flat reference made every line fast and flat; the emotion references were chosen by punctuation, not by how they
sound. The bank holds many clips per emotion with their measured features, and `select` picks per line the clip
whose emotion, text type and prosody are closest to what the recordings of that speaker do for that emotion.

    build   recorded lines (prosody/features.json, use=1) that are one utterance (not in the 125 multi-utterance
            channels, not shared by several lines), whose transcript the recognisers confirm (the ASR cache of
            lo_train_data.py asr, Whisper + phoneme CTC), labelled in context (emotion/labels_recorded.json) ->
            singles of 4-12 s and joins of 2-3 short clips of the same speaker AND emotion (same acoustic cluster
            first, never across emotions), written as 24 kHz WAVs (each part at -20 dB RMS, 0.25 s apart), measured
            with lo_prosody.analyse -> OUT/bank_kyo.json, bank_ken.json, OUT/refs/*.wav. Needs numpy/scipy/librosa
            (the Qwen3-TTS venv) and parselmouth (lo_prosody's side folder).
    select  per line of a script: emotion/intensity/tone (labels_synth.json) + text type + length -> bank entry
            -> TSV report.
    apply   drop-in for the `styles` stage of lo_series_run.py (`tools.voice_styles` = this file; it is called as
            `apply --styles X --script IN --out OUT [--alias a=b]`, --styles is ignored): every synthesized line of a
            KYO/KEN voice gets `refId` = the chosen entry and `instruct` = the same id, and the character's
            `voice.styles` gets {id: {refAudio, refText}} for the entries its lines use (at most 64, the CLI's cap).
            FilmCraft clones a line whose `instruct` starts with a style label from that style (docs/script.md,
            "Voice styles"), so the id in `instruct` is what picks the reference.
    listen  OUT/listen.html from a JSON list of rows (text, recording, old single/emotion, bank v2).

    python lo_refbank.py build [--out E:/filmcraft_JPN/lostone_out/refbank]
    python lo_refbank.py select --script ep01.fcscript.json [--labels labels_synth.json] --report ep01.tsv
    python lo_refbank.py apply --styles ignored.json --script IN --out OUT

`select`/`apply`/`listen` use the standard library only. Everything written holds the game's text or audio and must
be outside the repository. Inputs are treated as hostile (sizes, counts and values capped; a bad clip is skipped).
"""

from __future__ import annotations

import argparse
import hashlib
import html
import io
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import lo_emotion_select as ES  # noqa: E402

_REPO = os.path.normcase(os.path.abspath(os.path.join(HERE, "..", "..")))
DEFAULT_OUT = "E:/filmcraft_JPN/lostone_out/refbank"
DEFAULT_FEATURES = "E:/filmcraft_JPN/lostone_out/prosody/features.json"
DEFAULT_CLUSTERS = "E:/filmcraft_JPN/lostone_out/prosody/clusters.json"
DEFAULT_RECORDED = "E:/filmcraft_JPN/lostone_out/emotion/labels_recorded.json"
DEFAULT_SYNTH_LABELS = "E:/filmcraft_JPN/lostone_out/emotion/labels_synth.json"
DEFAULT_ASR = "G:/Gtemp/lostone_train/asr_cache"
DEFAULT_ROOT = "G:/PS_EVE_LostOne解析データ"
MAX_BYTES = 64 * 1024 * 1024
MAX_ROWS = 50_000
MAX_STYLES = 64
GAP_S = 0.25
SINGLE_MIN, SINGLE_MAX = 4.0, 12.0
PART_MIN = 1.0               # a join part shorter than this is mostly breath
JOIN_TARGET = 5.5            # stop adding parts once a join is this long
JOIN_MAX_PARTS = 3
ROTATE_MARGIN = 0.5          # candidates within this cost of the best are rotated by line id
SHRINK_K = 8                 # pseudo-lines of the speaker's overall median added to an emotion's target
GENDER = {"KYO": "female", "KEN": "male"}
CODE_NAME = {"KYO": "杏子", "KEN": "見城"}

# selection weights (cost units; FALLBACK_COST = 2 for one step along lo_emotion_select.FALLBACK)
W_INTENSITY = 0.6
W_TYPE = 1.0                 # a question/exclamation line without a reference of that type
W_DIR = 1.0                  # a question reference of the other final direction
W_NONQ = 0.3                 # a non-rising question line cloned from a (high) non-question reference
W_PROSODY = 0.5              # per recorded standard deviation of rate / loudness range
W_DURATION = 0.08            # per second from target_seconds(text length)
W_OUTSIDE_BEST = 0.3         # outside 5.5-9.5 s (knowhow tts.md 8)
W_EXCLAIM_LOW = 0.5          # an exclamation reference below 420 Hz, or one that falls at the end
W_FLAG = 1.0                 # an entry the build marked doubtful (mixed clusters, few morae)
QUESTION_RISE_SHARE = 0.4    # 杏子's recorded questions rise in ~40 % of cases (DIAGNOSIS.md 1.1-6)
QUESTION_MIN_HZ = {"KYO": 330.0, "KEN": 0.0}
EXCLAIM_MIN_HZ = {"KYO": 420.0, "KEN": 0.0}

BRACKETS = re.compile(r"[（）()「」『』\s\u3000]")
INNER = re.compile(r"^\s*[（(]")


def inside_repo(path: str) -> bool:
    p = os.path.normcase(os.path.abspath(path))
    return p == _REPO or p.startswith(_REPO + os.sep)


def finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def num(v, default=float("nan")) -> float:
    return float(v) if finite(v) else default


def load_json(path: str):
    if not os.path.isfile(path) or os.path.getsize(path) > MAX_BYTES:
        raise ValueError(f"{path}: missing or too large")
    with io.open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def write_json(path: str, obj) -> None:
    if inside_repo(path):
        raise ValueError(f"{path}: inside the repository (the bank holds the game's text)")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def h(s: str) -> int:
    return int(hashlib.sha1(s.encode("utf-8")).hexdigest()[:8], 16)


def text_type(text: str) -> str:
    """statement / question / exclaim / surprise / trailing / inner (（…）), as lo_prosody.text_type plus inner voice."""
    if INNER.match(text or ""):
        return "inner"
    t = re.sub(r"[」』）)\s　]+$", "", (text or "").strip())
    if not t:
        return "other"
    if re.search(r"[！!][？?]|[？?][！!]", t[-3:]):
        return "surprise"
    if t.endswith(("？", "?")):
        return "question"
    if t.endswith(("！", "!")) or "！" in t:
        return "exclaim"
    if t.endswith(("……", "…", "‥")):
        return "trailing"
    return "statement"


def ref_text(text: str) -> str:
    """The transcript handed to the cloner: what is spoken, without brackets or spaces; ‥ -> …."""
    t = re.sub(r"‥+", lambda m: "…" * len(m.group(0)), text or "")
    return BRACKETS.sub("", t).strip()


def join_texts(texts: list[str]) -> str:
    out = []
    for i, t in enumerate(texts):
        if i < len(texts) - 1 and t and t[-1] not in "。？！?!…、":
            t += "。"
        out.append(t)
    return "".join(out)


# ---------------------------------------------------------------------------------------------------- pool
def asr_ok(r: dict | None, dist_fn, ed_fn, text: str) -> tuple[bool | None, dict]:
    """The rule of lo_voices.asr_check: phoneme distance <= 0.15, or <= 0.22 with Whisper similarity >= 0.8."""
    if not isinstance(r, dict):
        return None, {}
    ph, wp = r.get("ph"), r.get("word_ph")
    ph = [str(x) for x in ph] if isinstance(ph, list) else []
    wp = [str(x) for x in wp] if isinstance(wp, list) else []
    dist = dist_fn(ph, wp) if ph and wp else 1.0
    wh = str(r.get("whisper", ""))[:400]
    a = re.sub(r"[\W_ー〜～…‥]+", "", text)
    b = re.sub(r"[\W_ー〜～…‥]+", "", wh)
    sim = 1 - ed_fn(list(a), list(b)) / max(1, len(a), len(b))
    return bool(dist <= 0.15 or (dist <= 0.22 and sim >= 0.8)), {"whisper": wh, "ph_dist": round(dist, 3), "whisper_sim": round(sim, 3)}


def build_pool(features: list, recorded: dict, clusters: dict, asr: dict, multi: set, dist_fn, ed_fn) -> tuple[list, dict]:
    """Usable recorded clips of KYO/KEN and the reasons the others were left out."""
    by_line = {}
    for stem, v in (recorded or {}).items():
        if isinstance(v, dict) and isinstance(v.get("lineId"), str):
            by_line[v["lineId"]] = (stem, v)
    pool, why = [], {}
    for r in features[:MAX_ROWS]:
        if not isinstance(r, dict) or r.get("code") not in ("KYO", "KEN"):
            continue
        code = r["code"]
        wav = r.get("wav") if isinstance(r.get("wav"), str) else ""
        stem = os.path.basename(wav.replace("\\", "/"))[:-4].upper() if wav.lower().endswith(".wav") else ""
        reason = ""
        if r.get("use") != 1 or (r.get("exclude") or "").strip():
            reason = "unusable"
        elif stem in multi:
            reason = "multi_utterance"
        elif r.get("key") not in by_line:
            reason = "no_label"
        if not reason:
            ok, chk = asr_ok(asr.get(stem), dist_fn, ed_fn, ref_text(str(r.get("text", ""))))
            if ok is None:
                reason = "no_asr"
            elif not ok:
                reason = "asr_mismatch"
        if not reason and num(r.get("dur_s"), 0) < PART_MIN:
            reason = "too_short"
        if not reason and not ref_text(str(r.get("text", ""))):
            reason = "no_text"
        if reason:
            why.setdefault(code, {}).setdefault(reason, 0)
            why[code][reason] += 1
            continue
        _, lab = by_line[r["key"]]
        label = lab.get("label") if lab.get("label") in ES.LABELS else "neutral"
        pool.append({"key": r["key"], "stem": stem, "code": code, "wav": wav, "text": str(r.get("text", "")),
                     "scene": str(r.get("scene", "")), "no": ES.clamp_int(r.get("no"), 0, 10 ** 7, 0),
                     "label": label, "intensity": ES.clamp_int(lab.get("intensity"), 1, 3, 1),
                     "tone": lab.get("tone") if lab.get("tone") in ES.LABELS else None,
                     "cluster": clusters.get(r["key"]), "dur_s": num(r.get("dur_s"), 0.0),
                     "text_type": text_type(str(r.get("text", ""))), "asr": chk,
                     **{c: num(r.get(c)) for c in ("mora_rate", "dyn_db", "f0_med_hz", "range_st", "voiced_ratio")},
                     "final_dir": r.get("final_dir")})
    return pool, why


def tclass(t: str) -> str:
    return {"surprise": "exclaim", "trailing": "statement", "other": "statement"}.get(t, t)


def entry_id(code: str, label: str, stems: list[str]) -> str:
    return f"{code.lower()}2-{label}-{hashlib.sha1('+'.join(stems).encode('utf-8')).hexdigest()[:5]}"


def plan_entries(pool: list) -> list[dict]:
    """Singles (4-12 s) and joins (2-3 clips < 4 s of the same speaker and emotion; same cluster first, then the
    leftovers of that emotion across clusters, flagged). Never across emotions or speakers. Each short clip is used
    in one join at most; a join reaches JOIN_TARGET s or at least SINGLE_MIN s."""
    out = []
    for c in pool:
        if SINGLE_MIN <= c["dur_s"] <= SINGLE_MAX:
            out.append({"kind": "single", "parts": [c]})
    shorts = [c for c in pool if PART_MIN <= c["dur_s"] < SINGLE_MIN]
    groups = {}
    for c in shorts:
        groups.setdefault((c["code"], c["label"]), []).append(c)

    def chunk(items):
        made, left, cur = [], [], []
        for c in items:
            cur.append(c)
            total = sum(x["dur_s"] for x in cur) + GAP_S * (len(cur) - 1)
            if total >= JOIN_TARGET or len(cur) == JOIN_MAX_PARTS:
                if total >= SINGLE_MIN and total <= SINGLE_MAX:
                    made.append(cur)
                else:
                    left += cur
                cur = []
        if cur:
            total = sum(x["dur_s"] for x in cur) + GAP_S * (len(cur) - 1)
            if len(cur) >= 2 and SINGLE_MIN <= total <= SINGLE_MAX:
                made.append(cur)
            else:
                left += cur
        return made, left

    for (code, label), items in sorted(groups.items()):
        # first pass: same cluster and same sentence class (questions with questions, so the joined clip still
        # ends like a question); second pass: the leftovers of this emotion, any cluster (flagged)
        by_cl = {}
        for c in sorted(items, key=lambda x: (x["scene"], x["no"])):
            by_cl.setdefault((c["cluster"] or "", tclass(c["text_type"])), []).append(c)
        rest = []
        for k in sorted(by_cl):
            made, left = chunk(by_cl[k])
            out += [{"kind": "joined", "parts": m} for m in made]
            rest += left
        made, _ = chunk(sorted(rest, key=lambda x: (tclass(x["text_type"]), x["scene"], x["no"])))
        out += [{"kind": "joined", "parts": m, "mixedClusters": len({p["cluster"] for p in m}) > 1} for m in made]
    for e in out:
        ps = e["parts"]
        e["code"] = ps[0]["code"]
        e["label"] = ps[0]["label"]
        e["intensity"] = max(p["intensity"] for p in ps)
        e["id"] = entry_id(e["code"], e["label"], [p["stem"] for p in ps])
        e["refText"] = join_texts([ref_text(p["text"]) for p in ps])
        e["text_type"] = ps[-1]["text_type"]
        e["clusters"] = sorted({p["cluster"] or "" for p in ps})
        e["tone"] = next((p["tone"] for p in ps if p.get("tone")), None)
    return out


# ---------------------------------------------------------------------------------------------------- targets / coverage
def median(v: list[float]) -> float:
    v = sorted(x for x in v if finite(x))
    if not v:
        return float("nan")
    m = len(v) // 2
    return v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2


def sd(v: list[float]) -> float:
    v = [x for x in v if finite(x)]
    if len(v) < 2:
        return float("nan")
    mu = sum(v) / len(v)
    return math.sqrt(sum((x - mu) ** 2 for x in v) / (len(v) - 1))


def st(hz) -> float:
    """Semitones above 100 Hz (nan for no pitch)."""
    return 12 * math.log2(hz / 100.0) if finite(hz) and hz > 0 else float("nan")


def targets(pool_all: list, code: str) -> dict:
    """Recorded medians of rate and loudness range per emotion for one speaker (all usable lines, any length),
    with the speaker's own spread as the unit."""
    rs = [c for c in pool_all if c["code"] == code]
    out = {"_all": {"n": len(rs), "mora_rate": median([c["mora_rate"] for c in rs]), "dyn_db": median([c["dyn_db"] for c in rs]),
                    "f0_st": median([st(c["f0_med_hz"]) for c in rs]),
                    "sd_rate": sd([c["mora_rate"] for c in rs]) or 1.0, "sd_dyn": sd([c["dyn_db"] for c in rs]) or 1.0,
                    "sd_st": sd([st(c["f0_med_hz"]) for c in rs]) or 1.0}}
    a = out["_all"]

    def shrink(v, n, k):
        # a label with few lines is pulled toward the speaker's overall median (k pseudo-lines of it): 杏子 has only
        # 6 neutral recordings, all fast explanations, which alone would ask for 8.5 morae/s
        return (n * v + SHRINK_K * k) / (n + SHRINK_K) if finite(v) and finite(k) else v

    for lab in ES.LABELS:
        sub = [c for c in rs if c["label"] == lab]
        if len(sub) >= 3:
            raw = {"mora_rate": median([c["mora_rate"] for c in sub]), "dyn_db": median([c["dyn_db"] for c in sub]),
                   "f0_st": median([st(c["f0_med_hz"]) for c in sub])}
            out[lab] = {"n": len(sub), **{k: shrink(v, len(sub), a[k]) for k, v in raw.items()},
                        "raw": {k: round(v, 3) if finite(v) else None for k, v in raw.items()}}
    for t in ("question", "exclaim"):
        sub = [c for c in rs if tclass(c["text_type"]) == t]
        if len(sub) >= 3:
            out["_type_" + t] = {"n": len(sub), "f0_st": median([st(c["f0_med_hz"]) for c in sub])}
    return {k: {kk: (round(vv, 3) if isinstance(vv, float) and finite(vv) else vv) for kk, vv in v.items()} for k, v in out.items()}


COVERAGE_KYO = [
    ("ゆっくりの普通・静かな言い切り(5〜6 モーラ/秒、強弱 24〜27 dB)",
     lambda e: e["label"] in ("neutral", "calm") and e["text_type"] in ("statement", "trailing") and 5.0 <= num(e.get("mora_rate"), 0) <= 6.5 and 23.5 <= num(e.get("dyn_db"), 0) <= 27.5),
    ("焦り・緊張(tense)", lambda e: e["label"] == "tense"),
    ("驚き(surprised)", lambda e: e["label"] == "surprised"),
    ("悲しみ(sad)", lambda e: e["label"] == "sad"),
    ("ささやき・心の声(whisper)", lambda e: e["label"] == "whisper"),
    ("問い・語尾が上がる(330 Hz 以上)", lambda e: e["text_type"] == "question" and e.get("final_dir") == "rise" and num(e.get("f0_med_hz"), 0) >= 330),
    ("問い・語尾が上がらない(330 Hz 以上)", lambda e: e["text_type"] == "question" and e.get("final_dir") in ("flat", "fall") and num(e.get("f0_med_hz"), 0) >= 330),
    ("「！」・450 Hz 前後で語尾が平ら", lambda e: e["text_type"] in ("exclaim", "surprise") and num(e.get("f0_med_hz"), 0) >= 420 and e.get("final_dir") == "flat"),
    ("喜び(happy)", lambda e: e["label"] == "happy"),
    ("怒り(angry)", lambda e: e["label"] == "angry"),
]
COVERAGE_KEN = [
    ("普通・静かな言い切り", lambda e: e["label"] in ("neutral", "calm") and e["text_type"] in ("statement", "trailing")),
    ("焦り・緊張(tense)", lambda e: e["label"] == "tense"),
    ("驚き(surprised)", lambda e: e["label"] == "surprised"),
    ("悲しみ(sad)", lambda e: e["label"] == "sad"),
    ("ささやき・独白(whisper)", lambda e: e["label"] == "whisper"),
    ("問い", lambda e: e["text_type"] == "question" or e["label"] == "question"),
    ("「！」", lambda e: e["text_type"] in ("exclaim", "surprise")),
    ("喜び(happy)", lambda e: e["label"] == "happy"),
    ("怒り(angry)", lambda e: e["label"] == "angry"),
    ("皮肉(sarcastic)", lambda e: e["label"] == "sarcastic"),
]


def coverage(entries: list, code: str) -> list[dict]:
    rules = COVERAGE_KYO if code == "KYO" else COVERAGE_KEN
    out = []
    for name, fn in rules:
        hit = [e for e in entries if fn(e)]
        singles = [e for e in hit if e.get("kind") == "single"]
        out.append({"want": name, "n": len(hit), "singles": len(singles), "ids": [e["id"] for e in hit][:12]})
    return out


# ---------------------------------------------------------------------------------------------------- select
def line_type(text: str) -> str:
    t = text_type(text)
    return {"surprise": "exclaim", "trailing": "statement", "other": "statement"}.get(t, t)


def select(line_id: str, voice: str, label: str, intensity: int, tone: str | None, text: str, bank: dict) -> dict | None:
    """The bank entry for one line. `bank` is {"entries": [...], "targets": {...}} of one speaker (bank_kyo.json).

    Cost = emotion (the label, else along lo_emotion_select.FALLBACK; an inner-voice whisper line tries its tone
    second) + intensity + text type (question lines: a question reference, rising for ~40 % of the lines chosen by a
    hash of the line id, as 杏子's recordings do; exclamations: a high reference that does not fall at the end) +
    prosody (rate and loudness range of the entry vs the recorded median of that emotion, in recorded sd) +
    length. Entries within ROTATE_MARGIN of the best are rotated by a hash of the line id, so a scene does not
    repeat one take. Returns a copy of the entry with `cost`, `wanted`, `fallback`, `alternatives`."""
    entries = bank.get("entries") if isinstance(bank, dict) and isinstance(bank.get("entries"), list) else []
    tg = bank.get("targets") if isinstance(bank, dict) and isinstance(bank.get("targets"), dict) else {}
    label = label if label in ES.LABELS else "neutral"
    intensity = ES.clamp_int(intensity, 1, 3, 1)
    chain = [label]
    if label == "whisper" and tone in ES.LABELS and tone != "whisper":
        chain.append(tone)
    for x in ES.FALLBACK.get(label, ()):
        if x not in chain:
            chain.append(x)
    rank = {lab: i for i, lab in enumerate(chain)}
    lt = line_type(text or "")
    want_rise = (h("q|" + line_id) % 100) < QUESTION_RISE_SHARE * 100
    if label == "question" and lt == "question" and not want_rise:
        # "question" is a text type more than a feeling: a question that should not rise may take a plain
        # (neutral/calm) reference at no emotion cost
        rank.update({"neutral": 0, "calm": 0})
    allt = tg.get("_all") or {}
    t_lab = tg.get(label) or tg.get(chain[1] if len(chain) > 1 else label) or allt
    sd_rate = num(allt.get("sd_rate"), 1.0) or 1.0
    sd_dyn = num(allt.get("sd_dyn"), 1.0) or 1.0
    sd_st = num(allt.get("sd_st"), 1.0) or 1.0
    tsec = ES.target_seconds(len(text or ""))
    scored = []
    for e in entries[:ES.MAX_BANK]:
        if not isinstance(e, dict) or e.get("code") != voice or e.get("label") not in rank or not isinstance(e.get("id"), str):
            continue
        cost = rank[e["label"]] * ES.FALLBACK_COST
        cost += abs(ES.clamp_int(e.get("intensity"), 1, 3, 1) - intensity) * W_INTENSITY
        et, fd, hz = e.get("text_type"), e.get("final_dir"), num(e.get("f0_med_hz"), 0.0)
        if lt == "question":
            low = hz < QUESTION_MIN_HZ.get(voice, 0.0)
            if want_rise:
                cost += W_TYPE if (et != "question" or low) else (0.0 if fd == "rise" else W_DIR)
            elif et == "question":
                # a question that should not rise: a high question reference that does not rise, else a high
                # statement reference (the single-reference run rose in 21 % of the questions, the rising
                # question reference in 69 %; the recordings 39 %)
                cost += W_TYPE if low else (W_DIR if fd == "rise" else 0.0)
            else:
                cost += W_TYPE if low else W_NONQ
        elif lt == "exclaim":
            if et not in ("exclaim", "surprise"):
                cost += W_TYPE * 0.5
            if hz < EXCLAIM_MIN_HZ.get(voice, 0.0) or fd == "fall":
                cost += W_EXCLAIM_LOW
        elif lt == "inner":
            if e["label"] != "whisper" and et != "inner":
                cost += W_TYPE * 0.5
        else:
            if et == "question":
                cost += W_TYPE * 0.5     # a statement cloned from a question rises at the end
        if finite(t_lab.get("mora_rate")) and finite(e.get("mora_rate")):
            cost += W_PROSODY * abs(e["mora_rate"] - t_lab["mora_rate"]) / sd_rate
        if finite(t_lab.get("dyn_db")) and finite(e.get("dyn_db")):
            cost += W_PROSODY * abs(e["dyn_db"] - t_lab["dyn_db"]) / sd_dyn
        t_st = num((tg.get("_type_" + lt) or {}).get("f0_st"), num(t_lab.get("f0_st")))   # a question/"！" line: the pitch of that type
        if finite(t_st) and finite(st(e.get("f0_med_hz"))):
            cost += W_PROSODY * abs(st(e["f0_med_hz"]) - t_st) / sd_st
        secs = num(e.get("seconds"), 0.0)
        cost += abs(secs - tsec) * W_DURATION
        cost += 0.0 if 5.5 <= secs <= 9.5 else W_OUTSIDE_BEST
        cost += W_FLAG if e.get("flags") else 0.0
        scored.append((round(cost, 6), e["id"], e))
    if not scored:
        return None
    scored.sort(key=lambda x: (x[0], x[1]))
    best = scored[0][0]
    near = [x for x in scored if x[0] <= best + ROTATE_MARGIN]
    near.sort(key=lambda x: x[1])
    pick = near[h("r|" + line_id) % len(near)]
    out = dict(pick[2])
    out.update({"cost": pick[0], "wanted": label, "fallback": pick[2]["label"] != label, "lineType": lt,
                "wantRise": want_rise if lt == "question" else None, "alternatives": len(near)})
    return out


def line_label(l: dict, labels: dict) -> tuple[str, int, str | None]:
    """(emotion, intensity, tone) of a script line: labels_synth.json, else the line's own fields, else its
    punctuation instruct (問い（中）...), else neutral."""
    e = labels.get(l.get("id")) if isinstance(l.get("id"), str) else None
    if isinstance(e, dict) and e.get("label") in ES.LABELS:
        return e["label"], ES.clamp_int(e.get("intensity"), 1, 3, 1), e.get("tone") if e.get("tone") in ES.LABELS else None
    if l.get("emotion") in ES.LABELS:
        return l["emotion"], ES.clamp_int(l.get("emotionIntensity"), 1, 3, 1), l.get("emotionTone")
    ins = l.get("instruct") if isinstance(l.get("instruct"), str) else ""
    base = ins.split("（")[0]
    if base in ES.JP_LABEL:
        inten = {"弱": 1, "中": 2, "強": 3}.get(ins[len(base) + 1:len(base) + 2], 1)
        return ES.JP_LABEL[base], inten, None
    return "neutral", 1, None


def choose_all(script: dict, labels: dict, banks: dict) -> list[dict]:
    """[{line, scene, voice, choice}] for every synthesized line of a KYO/KEN voice (narration: the scene's pov)."""
    rows = []
    for sc, l in ES.iter_lines(script):
        if l.get("kind") == "direction" or l.get("voiceFile") or not isinstance(l.get("text"), str) or l.get("spoken") is False:
            continue
        pov = sc.get("pov") if isinstance(sc.get("pov"), str) else None
        voice = ES.voice_of(l.get("speaker"), pov)
        if voice not in banks:
            continue
        lab, inten, tone = line_label(l, labels)
        c = select(str(l.get("id", "")), voice, lab, inten, tone, l["text"], banks[voice])
        rows.append({"line": l, "scene": sc, "voice": voice, "emotion": lab, "intensity": inten, "tone": tone, "choice": c})
    return rows


def cap_styles(rows: list[dict], banks: dict, cap: int = MAX_STYLES) -> int:
    """Keep at most `cap` entries per voice (the CLI's limit of styles per character): the most used stay, lines of
    a dropped entry are chosen again among the kept ones. Returns the number of re-chosen lines."""
    n = 0
    for voice in banks:
        use = {}
        for r in rows:
            if r["voice"] == voice and r["choice"]:
                use[r["choice"]["id"]] = use.get(r["choice"]["id"], 0) + 1
        if len(use) <= cap:
            continue
        keep = {i for i, _ in sorted(use.items(), key=lambda x: (-x[1], x[0]))[:cap]}
        sub = {"entries": [e for e in banks[voice].get("entries", []) if e.get("id") in keep], "targets": banks[voice].get("targets", {})}
        for r in rows:
            if r["voice"] == voice and r["choice"] and r["choice"]["id"] not in keep:
                r["choice"] = select(str(r["line"].get("id", "")), voice, r["emotion"], r["intensity"], r["tone"], r["line"]["text"], sub)
                n += 1
    return n


def apply_bank(script: dict, labels: dict, banks: dict) -> dict:
    """Write refId/instruct/emotion fields into the lines and voice.styles into the characters. In place."""
    rows = choose_all(script, labels, banks)
    recapped = cap_styles(rows, banks)
    chars = script.get("characters") if isinstance(script.get("characters"), dict) else {}
    used_by_char = {}
    for r in rows:
        l, c = r["line"], r["choice"]
        l["emotion"], l["emotionIntensity"] = r["emotion"], r["intensity"]
        if r["tone"]:
            l["emotionTone"] = r["tone"]
        if not c:
            continue
        l["refId"] = c["id"]
        l["instruct"] = c["id"]
        sp = l.get("speaker") if isinstance(l.get("speaker"), str) else "narrator"
        used_by_char.setdefault(sp, {})[c["id"]] = c
    styled, missing = {}, []
    for cid, used in used_by_char.items():
        ch = chars.get(cid)
        v = ch.get("voice") if isinstance(ch, dict) else None
        if not isinstance(v, dict) or not (v.get("refAudio") or v.get("speaker")):
            missing.append(cid)      # no base voice yet (the `voices` stage sets it): styles alone are not written
            continue
        st = {}
        for i, e in sorted(used.items())[:MAX_STYLES]:
            st[i] = {"refAudio": e["wav"], "refText": e["refText"]}
        v["styles"] = st
        styled[cid] = len(st)
    refs = {}
    for r in rows:
        k = r["choice"]["id"] if r["choice"] else ""
        refs[k] = refs.get(k, 0) + 1
    return {"lines": len(rows), "styled": styled, "noVoice": missing, "recapped": recapped,
            "fallbacks": sum(1 for r in rows if r["choice"] and r["choice"]["fallback"]),
            "distinctRefs": len([k for k in refs if k]), "topRefs": sorted(refs.items(), key=lambda x: -x[1])[:8]}


def load_banks(out_dir: str) -> dict:
    banks = {}
    for code in ("KYO", "KEN"):
        p = os.path.join(out_dir, f"bank_{code.lower()}.json")
        if os.path.isfile(p):
            b = load_json(p)
            if isinstance(b, dict):
                banks[code] = b
    return banks


def load_labels(path: str) -> dict:
    if not path or not os.path.isfile(path):
        return {}
    d = load_json(path)
    return d.get("lines", {}) if isinstance(d, dict) and isinstance(d.get("lines"), dict) else {}


# ---------------------------------------------------------------------------------------------------- build (venv)
TRIM_DB = 35.0               # a part's lead/trail below its 98th-percentile frame level minus this is cut
TRIM_KEEP_S = 0.06


def render(paths: list[str], out_path: str, LV, VR) -> list[float]:
    """Join clips like lo_voices.to_24k (each at -20 dB RMS of its speech, 24 kHz, 0.25 s apart), but with each
    part's leading/trailing silence cut first, so a join is not slower than its parts only because of the silence
    the game's clips carry. A single clip keeps its own silence trimmed the same way. Returns the gains."""
    import numpy as np  # noqa: WPS433
    from scipy.signal import resample_poly  # noqa: WPS433
    rate_out = LV.RATE_OUT
    parts, gains = [], []
    for p in paths[:JOIN_MAX_PARTS]:
        rate, x = LV.read_wave(p)
        m = VR.analyse(*VR.read_samples(p))
        g = max(-12.0, min(12.0, LV.LEVEL_DB - m["rms_db"]))
        gains.append(round(g, 1))
        x = np.asarray(x, dtype=np.float64) * (10 ** (g / 20))
        hop = max(1, rate // 100)
        n = len(x) // hop
        if n >= 3:
            db = np.array([10 * math.log10(float(np.mean(x[i * hop:(i + 1) * hop] ** 2)) + 1e-12) for i in range(n)])
            act = np.flatnonzero(db > float(np.percentile(db, 98)) - TRIM_DB)
            if len(act):
                keep = int(TRIM_KEEP_S * rate)
                x = x[max(0, act[0] * hop - keep):min(len(x), (act[-1] + 1) * hop + keep)]
        g_ = math.gcd(rate_out, rate)
        parts.append(resample_poly(x, rate_out // g_, rate // g_))
        parts.append(np.zeros(int(rate_out * GAP_S)))
    y = np.concatenate(parts[:-1]) if parts else np.zeros(1)
    peak = float(np.max(np.abs(y))) if len(y) else 0.0
    if peak > 0.97:
        y = y * (0.97 / peak)
    import wave  # noqa: WPS433
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with wave.open(out_path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate_out)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
    return gains


def cmd_build(a) -> int:
    if inside_repo(a.out):
        print("--out must be outside the repository", file=sys.stderr)
        return 2
    sys.path.insert(0, os.path.join(HERE, "..", "eve_ng"))
    import lo_prosody as LP  # noqa: WPS433
    import lo_voices as LV  # noqa: WPS433
    import readings_ng as RN  # noqa: WPS433
    import voice_refs as VR  # noqa: WPS433  (on the path through lo_voices)

    feats = load_json(a.features).get("rows", [])
    rec = load_json(a.recorded).get("lines", {})
    cl = {}
    for code, sp in (load_json(a.clusters).get("speakers") or {}).items():
        for c in sp.get("clusters", []):
            for m in c.get("members", []):
                cl[m.get("key")] = c.get("id")
    asr = {}
    for code in ("KYO", "KEN"):
        asr.update(RN.read_results(os.path.join(a.asr, f"asr_{code}.jsonl")))
    for extra in a.asr_extra or []:
        if os.path.isfile(extra):
            asr.update(RN.read_results(extra))
    d = LV.Data(a.root)
    pool, why = build_pool(feats, rec, cl, asr, d.multi, RN.phoneme_distance, RN.edit_distance)
    plan = plan_entries(pool)
    refs_dir = os.path.join(a.out, "refs")
    os.makedirs(refs_dir, exist_ok=True)
    entries = {"KYO": [], "KEN": []}
    for e in plan:
        wav = os.path.join(refs_dir, e["id"] + ".wav")
        try:
            gains = render([p["wav"] for p in e["parts"]], wav, LV, VR) if a.force or not os.path.isfile(wav) else None
            m = LP.measure({"id": e["id"], "wav": wav, "text": e["refText"], "gender": GENDER[e["code"]]})
        except Exception as ex:  # noqa: BLE001  one bad clip is reported, not fatal
            print(f"warning: {e['id']}: {ex}", file=sys.stderr)
            continue
        flags = []
        if e.get("mixedClusters"):
            flags.append("mixed_clusters")
        if num(m.get("morae"), 0) < 8:
            flags.append("few_morae")
        ent = {"id": e["id"], "code": e["code"], "speaker": e["code"], "kind": e["kind"], "label": e["label"],
               "intensity": e["intensity"], "tone": e.get("tone"), "clusters": e["clusters"], "text_type": e["text_type"],
               "refText": e["refText"], "wav": wav.replace("\\", "/"), "seconds": LP.rnd(m.get("dur_s"), 2),
               "flags": flags, "gains_db": gains,
               "parts": [{"key": p["key"], "stem": p["stem"], "src": p["wav"], "text": p["text"], "label": p["label"],
                          "intensity": p["intensity"], "cluster": p["cluster"], "dur_s": round(p["dur_s"], 2), "asr": p["asr"]}
                         for p in e["parts"]]}
        for c in ("mora_rate", "artic_rate", "dyn_db", "f0_med_hz", "range_st", "final_delta_st", "voiced_ratio",
                  "pause_ratio", "speech_s", "morae"):
            ent[c] = LP.rnd(m.get(c), 3)
        ent["final_dir"] = m.get("final_dir")
        entries[e["code"]].append(ent)
    keep = {e["id"] + ".wav" for es in entries.values() for e in es}
    for f in os.listdir(refs_dir):
        if f.endswith(".wav") and re.match(r"^(kyo|ken)2-", f) and f not in keep:
            os.remove(os.path.join(refs_dir, f))      # a clip of an earlier plan (this tool's own output)
    for code in ("KYO", "KEN"):
        es = sorted(entries[code], key=lambda x: (x["label"], x["id"]))
        tg = targets(pool, code)
        cov = coverage(es, code)
        b = {"_note": f"{CODE_NAME[code]}の参照の束 v2(lo_refbank.py build)。特徴は束の WAV そのもの(つなぎは 0.25 秒の間を含む)を lo_prosody.analyse で測ったもの。"
                      "targets は録音(1 秒以上の使える行)の感情ごとの中央値。",
             "code": code, "n": len(es), "singles": sum(e["kind"] == "single" for e in es),
             "joined": sum(e["kind"] == "joined" for e in es), "excluded": why.get(code, {}),
             "pool": sum(1 for p in pool if p["code"] == code), "targets": tg, "coverage": cov, "entries": es}
        write_json(os.path.join(a.out, f"bank_{code.lower()}.json"), b)
        print(json.dumps({"code": code, "entries": len(es), "singles": b["singles"], "joined": b["joined"], "pool": b["pool"],
                          "excluded": b["excluded"], "coverage": [(c["want"], c["n"]) for c in cov]}, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------------------------------- select / apply CLI
def cmd_select(a) -> int:
    try:
        script = load_json(a.script)
        labels = load_labels(a.labels)
        banks = load_banks(a.bank_dir)
    except (OSError, ValueError) as e:
        print(f"cannot read input: {e}", file=sys.stderr)
        return 2
    rows = choose_all(script, labels, banks)
    if a.report:
        if inside_repo(a.report):
            print("--report must be outside the repository", file=sys.stderr)
            return 2
        with io.open(a.report, "w", encoding="utf-8", newline="\n") as f:
            f.write("id\tvoice\temotion\tintensity\ttone\tlineType\trefId\trefLabel\trefType\trefHz\trefRate\trefDyn\trefFinal\tcost\talternatives\ttext\n")
            for r in rows:
                c = r["choice"] or {}
                f.write("\t".join(str(x) for x in (
                    r["line"].get("id"), r["voice"], r["emotion"], r["intensity"], r["tone"] or "", c.get("lineType", ""),
                    c.get("id", ""), c.get("label", ""), c.get("text_type", ""), c.get("f0_med_hz", ""), c.get("mora_rate", ""),
                    c.get("dyn_db", ""), c.get("final_dir", ""), c.get("cost", ""), c.get("alternatives", ""),
                    r["line"]["text"].replace("\t", " ").replace("\n", " "))) + "\n")
    use = {}
    for r in rows:
        k = (r["choice"] or {}).get("id", "")
        use[k] = use.get(k, 0) + 1
    print(json.dumps({"lines": len(rows), "distinctRefs": len(use), "top": sorted(use.items(), key=lambda x: -x[1])[:10]}, ensure_ascii=False))
    return 0


def cmd_apply(a) -> int:
    try:
        script = load_json(a.script)
        labels = load_labels(a.labels)
        banks = load_banks(a.bank_dir)
    except (OSError, ValueError) as e:
        print(f"cannot read input: {e}", file=sys.stderr)
        return 2
    if not isinstance(script, dict) or not banks:
        print("bad input: no script object or no bank", file=sys.stderr)
        return 2
    st = apply_bank(script, labels, banks)
    with io.open(a.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(script, ensure_ascii=False, indent=1))
    print(json.dumps(dict(st, out=a.out, styledFrom="lo_refbank v2"), ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------------------------------- listen
def rel(path: str, base: str) -> str:
    try:
        r = os.path.relpath(path, base)
    except ValueError:  # another drive
        return "file:///" + path.replace("\\", "/")
    return r.replace("\\", "/")


def cmd_listen(a) -> int:
    """rows: [{"group", "key", "text", "type", "emotion", "columns": [{"name", "wav", "note", "numbers"}]}]."""
    rows = load_json(a.rows)
    base = os.path.dirname(os.path.abspath(a.out))
    e = html.escape
    L = ["<!doctype html><html lang='ja'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>",
         "<title>参照の束 v2 聞き比べ</title><style>body{font-family:'Yu Gothic UI',sans-serif;max-width:1400px;margin:16px auto;padding:0 16px;"
         "background:#fafafa;color:#222}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:4px 6px;font-size:13px;"
         "vertical-align:top}th{background:#eee}audio{width:210px;height:30px}small{color:#555}.t{font-size:15px}h2{margin-top:28px}</style>",
         "<h1>杏子の参照の束 v2: 聞き比べ</h1>",
         "<p>同じ文を、録音(ある行だけ)・旧 single(参照 kyo-J4 の1本)・旧 emotion(記号のラベルで参照)・"
         "束 v2(感情と測った韻律で参照を選ぶ)で並べています。数値は 話速(モーラ/秒)・強弱の幅(dB)・高さの中央値(Hz)・語尾の向き。"
         "<b>「感情が合うか」「自然か」は数値では測れません。耳で決めてください。</b></p>"]
    groups = {}
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict):
            groups.setdefault(str(r.get("group", "")), []).append(r)
    for g, rs in groups.items():
        L.append(f"<h2>{e(g)}</h2><table><tr><th>文</th>" + "".join(f"<th>{e(c.get('name', ''))}</th>" for c in rs[0].get("columns", [])) + "</tr>")
        for r in rs:
            L.append(f"<tr><td class=t>{e(str(r.get('text', '')))}<br><small>{e(str(r.get('key', '')))}・{e(str(r.get('type', '')))}・"
                     f"{e(str(r.get('emotion', '')))}</small></td>")
            for c in r.get("columns", []):
                w = c.get("wav")
                au = f"<audio controls preload=none src='{e(rel(w, base))}'></audio>" if isinstance(w, str) and w else "—"
                L.append(f"<td>{au}<br><small>{e(str(c.get('note', '')))}<br>{e(str(c.get('numbers', '')))}</small></td>")
            L.append("</tr>")
        L.append("</table>")
    with io.open(a.out, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L) + "\n")
    print(json.dumps({"out": a.out, "rows": sum(len(v) for v in groups.values())}))
    return 0


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--out", default=DEFAULT_OUT)
    b.add_argument("--features", default=DEFAULT_FEATURES)
    b.add_argument("--clusters", default=DEFAULT_CLUSTERS)
    b.add_argument("--recorded", default=DEFAULT_RECORDED)
    b.add_argument("--asr", default=DEFAULT_ASR, help="folder with asr_KYO.jsonl / asr_KEN.jsonl (asr_cpu.py results)")
    b.add_argument("--asr-extra", action="append", help="more asr_cpu.py result files (clips the cache lacks)")
    b.add_argument("--root", default=DEFAULT_ROOT)
    b.add_argument("--force", action="store_true", help="rewrite WAVs that exist")
    for name in ("select", "apply"):
        p = sub.add_parser(name)
        p.add_argument("--script", required=True)
        p.add_argument("--labels", default=DEFAULT_SYNTH_LABELS)
        p.add_argument("--bank-dir", default=DEFAULT_OUT)
        if name == "select":
            p.add_argument("--report")
        else:
            p.add_argument("--out", required=True)
            p.add_argument("--styles", help="ignored (lo_series_run passes the resolved voices.styles)")
            p.add_argument("--alias", action="append", help="ignored (the voice comes from the speaker / scene pov)")
    li = sub.add_parser("listen")
    li.add_argument("--rows", required=True)
    li.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        return {"build": cmd_build, "select": cmd_select, "apply": cmd_apply, "listen": cmd_listen}[a.cmd](a)
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
