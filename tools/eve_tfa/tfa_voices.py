#!/usr/bin/env python3
"""Voice inventory and cloning-reference candidates for the extracted PS1 "EVE The Fatal Attraction" (TFA) data.

The data folder (the user's own extraction; never part of this repository, read only here) holds every line of the
scenario (01_シナリオ/全台詞.tsv: scene, speaker, voice name, text), the voice codes (00_目録/登場人物表.tsv), the
voice/line table (00_目録/ボイスと台詞の対応表.tsv) and the voice WAVs (03_音声/ボイス/<code>_<name>/<stem>.wav, mono
44.1 kHz). A line whose "ボイス" column is empty has no recording: those are the lines that must be synthesized.
In this title the player characters speak most of them (小次郎編 = 小次郎 thinking/talking aloud, まりな編 = まりな),
and both have ~1 450 recordings, so every voice that has to be synthesized can be cloned from the game itself.

    inventory   per voice code and per speaker: lines, recorded lines, lines to synthesize, recordings, seconds,
                median pitch; which lines belong to which voice (unvoiced_map.tsv); the narrator rule
    refs        cloning-reference candidates (4-12 s, calm statements) per code that needs synthesis, narrator
                candidates, emotion references for the big roles; measured, optionally verified against the
                recording with the CPU recogniser (../eve_ng/asr_cpu.py), written as 24 kHz WAVs

    python tfa_voices.py inventory --root DATA --out OUT/voices
    python tfa_voices.py refs      --root DATA --out OUT/voices [--codes koj,mar] [--asr] [--emotions koj,mar]

Everything written holds the game's text and goes to --out, which must be outside the repository (the tool refuses
to write inside it). No GPU is used. numpy and scipy are needed for pitch and resampling. Input is treated as
hostile: sizes are capped, unreadable clips are skipped and reported. Nothing of the game is in this file.
"""

from __future__ import annotations

import argparse
import collections
import csv
import io
import json
import os
import re
import sys
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "eve_burst"))
sys.path.insert(0, os.path.join(HERE, "..", "eve_ng"))
sys.path.insert(0, os.path.join(HERE, "..", "eve_lo"))
sys.dont_write_bytecode = True
import voice_refs as VR  # noqa: E402
import lo_voices as LV  # noqa: E402

DEFAULT_ROOT = "G:/PS_EVE_TFA解析データ" if os.path.isdir("G:/PS_EVE_TFA解析データ") else "E:/temp/PS_EVE_TFA解析データ"
DEFAULT_OUT = r"E:\filmcraft_JPN\tfa_out\voices"
_REPO = os.path.normcase(os.path.abspath(os.path.join(HERE, "..", "..")))
LINES_TSV = os.path.join("01_シナリオ", "全台詞.tsv")
CAST_TSV = os.path.join("00_目録", "登場人物表.tsv")
PAIRS_TSV = os.path.join("00_目録", "ボイスと台詞の対応表.tsv")
VOICE_DIR = os.path.join("03_音声", "ボイス")
MAX_ROWS = 500_000
MAX_FIELD = 4000

# Gender / pitch window of each voice code (Hz): male 60-160, female 165-300, child 200-450.
MALE, FEMALE, CHILD = (60, 160), (165, 300), (200, 450)
WINDOW = {"koj": MALE, "mar": FEMALE, "ami": FEMALE, "and": MALE, "mki": CHILD, "mka": CHILD, "him": FEMALE,
          "yay": FEMALE, "hon": MALE, "yuk": FEMALE, "kyo": FEMALE, "ado": FEMALE, "edo": MALE, "pri": MALE,
          "pre": MALE, "pro": MALE, "naz": FEMALE, "hir": MALE, "jon": MALE, "wor": MALE, "bla": MALE,
          "ito": FEMALE, "kai": CHILD, "gen": MALE, "mim": MALE, "sae": FEMALE, "pur": FEMALE, "bar": MALE,
          "uke": FEMALE, "doc": MALE, "eld": MALE, "boo": FEMALE, "pol": MALE, "nur": FEMALE, "kao": FEMALE,
          "nao": FEMALE, "mor": MALE}
# speaker names that name no one (the code comes from the neighbouring voiced lines of the same scene)
GENERIC = {"", "男", "女", "少年", "男の子", "女の子", "男の声", "女の声", "？？？", "案内", "声",
           "緑の服の女の子", "赤い服の女の子"}
# a character speaks under these names whatever the voice code says
FORCED = {"小次郎": "koj", "まりな": "mar"}
THOUGHT = re.compile(r"^[（(].*[）)]$")
WORD = re.compile(r"[ぁ-んァ-ヶ一-鿿A-Za-zＡ-Ｚａ-ｚ0-9０-９]")


def warn(m):
    print(m, file=sys.stderr)


def inside_repo(path):
    p = os.path.normcase(os.path.abspath(path))
    return p == _REPO or p.startswith(_REPO + os.sep)


def write_private(path, text):
    if inside_repo(path):
        raise SystemExit(f"refusing to write game text inside the repository: {path}")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True)


def read_tsv(path):
    out = []
    with io.open(path, encoding="utf-8-sig", newline="") as f:
        for i, r in enumerate(csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)):
            if i > MAX_ROWS:
                warn(f"{path}: more than {MAX_ROWS} rows, cut")
                break
            out.append([c[:MAX_FIELD] for c in r])
    return out[1:] if out else []


def norm_text(t):
    t = re.sub(r"‥+", lambda m: "…" * len(m.group(0)), t)
    return re.sub(r"[\s\u3000]+", "", t)


class Data:
    """The tables of one data folder, cross-linked."""

    def __init__(self, root):
        self.root = root
        self.rows = []
        for r in read_tsv(os.path.join(root, LINES_TSV)):
            if len(r) < 7:
                continue
            try:
                no = int(r[0])
            except ValueError:
                continue
            self.rows.append({"no": no, "scene": r[1], "idx": r[2], "addr": r[3], "speaker": r[4], "voice": r[5],
                              "text": r[6]})
        self.cast = {}
        for r in read_tsv(os.path.join(root, CAST_TSV)):
            if len(r) >= 3 and r[0]:
                self.cast[r[0]] = {"name": r[1], "voiced": int(r[2] or 0), "raw": int(r[3] or 0) if len(r) > 3 and r[3].isdigit() else 0,
                                   "others": r[4] if len(r) > 4 else ""}
        self.pairs = collections.defaultdict(set)         # stem -> texts in the voice/line table
        for r in read_tsv(os.path.join(root, PAIRS_TSV)):
            if len(r) >= 3 and r[0]:
                self.pairs[r[0].lower()].add(norm_text(r[2]))
        self.wavs = {}                                    # stem -> path
        base = os.path.join(root, VOICE_DIR)
        for d in sorted(os.listdir(base)) if os.path.isdir(base) else []:
            dp = os.path.join(base, d)
            if not os.path.isdir(dp):
                continue
            for f in os.listdir(dp):
                if f.lower().endswith(".wav"):
                    self.wavs[f[:-4].lower()] = os.path.join(dp, f)

    @staticmethod
    def code_of(stem):
        return stem[:3].lower() if stem else ""

    def assign_codes(self):
        """voice code of every row: the recording's prefix, else by speaker (dominant code), else by scene."""
        by_spk = collections.defaultdict(collections.Counter)
        by_scene = collections.defaultdict(lambda: collections.defaultdict(list))   # scene -> speaker -> [(no, code)]
        for r in self.rows:
            if r["voice"]:
                c = self.code_of(r["voice"])
                by_spk[r["speaker"]][c] += 1
                by_scene[r["scene"]][r["speaker"]].append((r["no"], c))
        for r in self.rows:
            if r["voice"]:
                r["code"], r["how"] = self.code_of(r["voice"]), "recording"
                continue
            s = r["speaker"]
            if s in FORCED:
                r["code"], r["how"] = FORCED[s], "forced"
                continue
            if s not in GENERIC and by_spk.get(s):
                c, n = by_spk[s].most_common(1)[0]
                r["code"], r["how"] = c, ("speaker" if n >= 0.8 * sum(by_spk[s].values()) else "speaker-majority")
                continue
            near = by_scene[r["scene"]].get(s, [])
            cs = {c for _, c in near}
            if len(cs) == 1:
                r["code"], r["how"] = next(iter(cs)), "scene"
            elif cs:
                _, c = min(near, key=lambda t: abs(t[0] - r["no"]))
                r["code"], r["how"] = c, "nearest"
            else:
                r["code"], r["how"] = "", "unknown"

    @staticmethod
    def kind(text):
        t = text.strip()
        if not WORD.search(t):
            return "symbol"                 # ……、！？ only: subtitle only, never synthesized
        return "thought" if THOUGHT.match(t) else "speech"


# ---------------------------------------------------------------------------------------------------- inventory
def wav_seconds(path):
    try:
        with wave.open(path, "rb") as w:
            return w.getnframes() / max(1, w.getframerate())
    except (wave.Error, EOFError, OSError):
        return None


def stems_of(d):
    """stem -> {"rows", "texts", "speakers"} for the recorded lines."""
    out = {}
    for r in d.rows:
        if r["voice"]:
            c = out.setdefault(r["voice"].lower(), {"rows": [], "texts": set(), "speakers": set()})
            c["rows"].append(r)
            c["texts"].add(norm_text(r["text"]))
            c["speakers"].add(r["speaker"])
    return out


def inventory(d, f0_per=20):
    d.assign_codes()
    stems = stems_of(d)
    codes = collections.defaultdict(lambda: {"lines": 0, "recorded": 0, "synth": 0, "synth_speech": 0, "synth_thought": 0,
                                             "synth_symbol": 0, "recordings": 0, "seconds": 0.0, "win_4_12": 0,
                                             "eligible": 0, "speakers": collections.Counter(), "bad": 0})
    by_code_stems = collections.defaultdict(list)
    for st, p in d.wavs.items():
        by_code_stems[d.code_of(st)].append(st)
    missing = [s for s in stems if s not in d.wavs]
    for r in d.rows:
        c = codes[r["code"]]
        c["lines"] += 1
        c["speakers"][r["speaker"]] += 1
        if r["voice"]:
            c["recorded"] += 1
        else:
            k = d.kind(r["text"])
            c["synth"] += 1
            c["synth_" + k] += 1
    secs = {}
    for code, sts in by_code_stems.items():
        c = codes[code]
        for st in sts:
            s = wav_seconds(d.wavs[st])
            if s is None:
                c["bad"] += 1
                continue
            secs[st] = s
            c["recordings"] += 1
            c["seconds"] += s
            if 4.0 <= s <= 12.0:
                c["win_4_12"] += 1
                info = stems.get(st)
                if info and len(info["texts"]) == 1 and not VR.text_check(next(iter(info["texts"])))[1]:
                    c["eligible"] += 1
    mism = [s for s, i in stems.items() if s in d.pairs and i["texts"] != d.pairs[s]]
    # median pitch from a deterministic sample of clips per code
    for code, sts in by_code_stems.items():
        sts = sorted(s for s in sts if s in secs and 1.0 <= secs[s] <= 12.0)
        step = max(1, len(sts) // f0_per)
        vals = []
        for st in sts[::step][:f0_per]:
            try:
                m = LV.measure(d.wavs[st])
                if m["f0"]:
                    vals.append(m["f0"])
            except (ValueError, OSError):
                pass
        vals.sort()
        codes[code]["f0_median"] = vals[len(vals) // 2] if vals else 0.0
    out = {}
    for code, c in codes.items():
        cast = d.cast.get(code, {})
        win = WINDOW.get(code)
        n = c["recordings"]
        lvl = ("十分" if c["eligible"] >= 8 and n >= 60 else "可(少なめ)" if c["eligible"] >= 3 and n >= 20
               else "不足" if n else "録音なし")
        out[code or "(unknown)"] = {
            "name": cast.get("name", ""), "lines": c["lines"], "recorded_lines": c["recorded"], "recordings": n,
            "seconds": round(c["seconds"], 1), "win_4_12": c["win_4_12"], "ref_eligible": c["eligible"],
            "f0_median": c.get("f0_median", 0.0), "window": list(win) if win else None,
            "window_ok": (win[0] <= c.get("f0_median", 0) <= win[1]) if win and c.get("f0_median") else None,
            "to_synthesize": c["synth"], "synth_speech": c["synth_speech"], "synth_thought": c["synth_thought"],
            "synth_symbol_only": c["synth_symbol"], "enough_for_reference": lvl,
            "speakers": dict(c["speakers"].most_common(8))}
    return {"codes": out, "missing_wavs": missing, "text_mismatch_with_pairs": mism, "wav_total": len(d.wavs),
            "rows": len(d.rows), "recorded_rows": sum(1 for r in d.rows if r["voice"]),
            "unreadable": sum(c["bad"] for c in codes.values())}


def narrator_rule(d):
    """Lines to synthesize by scene family and code: the narrator is the player character of the route."""
    cnt = collections.Counter()
    for r in d.rows:
        if not r["voice"]:
            cnt[(r["scene"].split("_")[0], r["code"] or "?", r["speaker"] or "(blank)", d.kind(r["text"]))] += 1
    return cnt


def inventory_md(inv, d):
    L = ["# TFA voice inventory", "",
         f"lines {inv['rows']}, recorded {inv['recorded_rows']}, to synthesize {inv['rows'] - inv['recorded_rows']}; "
         f"WAVs {inv['wav_total']} (missing for a referenced stem: {len(inv['missing_wavs'])}, "
         f"text differs from the pair table: {len(inv['text_mismatch_with_pairs'])}, unreadable: {inv['unreadable']})", "",
         "| code | person | lines | recorded | recordings | seconds | 4-12 s | ref-eligible | F0 Hz | window | to synthesize "
         "(speech / thought / symbol) | reference |", "|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|---|"]
    for code, c in sorted(inv["codes"].items(), key=lambda t: -t[1]["to_synthesize"] - t[1]["recordings"] / 1e4):
        w = c["window"]
        ok = "" if c["window_ok"] is None else (" ok" if c["window_ok"] else " **OUT**")
        L.append(f"| {code} | {c['name']} | {c['lines']} | {c['recorded_lines']} | {c['recordings']} | {c['seconds']} | "
                 f"{c['win_4_12']} | {c['ref_eligible']} | {c['f0_median']} | {w[0] if w else '-'}-{w[1] if w else '-'}{ok} | "
                 f"{c['to_synthesize']} ({c['synth_speech']} / {c['synth_thought']} / {c['synth_symbol_only']}) | "
                 f"{c['enough_for_reference']} |")
    L += ["", "## Lines to synthesize by scene family (k = 小次郎編, m = まりな編, c = common, g = start/end)", "",
          "| family | code | speaker | kind | lines |", "|---|---|---|---|---:|"]
    for (fam, code, spk, kind), n in sorted(narrator_rule(d).items(), key=lambda t: -t[1])[:60]:
        L.append(f"| {fam} | {code} | {spk} | {kind} | {n} |")
    return "\n".join(L) + "\n"


def cmd_inventory(a):
    d = Data(a.root)
    inv = inventory(d)
    od = a.out
    write_private(os.path.join(od, "inventory.json"), dump(inv))
    write_private(os.path.join(od, "inventory.md"), inventory_md(inv, d))
    lines = ["通し番号\tシーン\t話者\t声の略号\t割当の根拠\t種別"]
    for r in d.rows:
        if not r["voice"]:
            lines.append(f"{r['no']}\t{r['scene']}\t{r['speaker']}\t{r['code']}\t{r['how']}\t{d.kind(r['text'])}")
    write_private(os.path.join(od, "unvoiced_map.tsv"), "\n".join(lines) + "\n")
    print(f"{inv['rows'] - inv['recorded_rows']} lines to synthesize, {len(d.wavs)} wavs -> {od}")
    return 0


# ---------------------------------------------------------------------------------------------------- references
def strip_parens(t):
    return t.strip()[1:-1] if THOUGHT.match(t.strip()) else t


def code_pool(d, stems, code, allow_thought=False):
    """Recorded single-text clips of one voice code spoken by the character itself."""
    spk_count = collections.Counter()
    for st, i in stems.items():
        if d.code_of(st) == code:
            for r in i["rows"]:
                spk_count[r["speaker"]] += 1
    tot = sum(spk_count.values())
    ok_spk = {s for s, n in spk_count.items() if s not in GENERIC and n / max(1, tot) >= 0.05}
    pool = []
    for st, i in stems.items():
        if d.code_of(st) != code or st not in d.wavs or len(i["texts"]) != 1:
            continue
        if i["speakers"] - ok_spk:
            continue
        if st in d.pairs and i["texts"] != d.pairs[st]:
            continue                                   # the two tables disagree: not a safe transcript
        text = i["rows"][0]["text"]
        thought = bool(THOUGHT.match(text.strip()))
        if thought and not allow_thought:
            continue
        pool.append({"stem": st, "path": d.wavs[st], "text": strip_parens(text), "thought": thought,
                     "no": i["rows"][0]["no"], "scene": i["rows"][0]["scene"], "speaker": sorted(i["speakers"])[0]})
    return sorted(pool, key=lambda p: p["no"])


def score_pool(pool, window, pre=70, relaxed=False):
    pre_l = []
    for p in pool:
        ts, rej, _ = VR.text_check(p["text"], relaxed)
        s = wav_seconds(p["path"])
        if s is None:
            continue
        p["seconds"] = round(s, 2)
        if not rej and 4.0 <= s <= 12.0:
            pre_l.append((ts - abs(s - 7), p, ts))
    pre_l.sort(key=lambda t: (-t[0], t[1]["no"]))
    out = []
    for _, p, ts in pre_l[:pre]:
        s, rej = LV.score_clip(p, relaxed)
        if not s or rej:
            continue
        f0 = s["audio"]["f0"]
        if window and f0 and not window[0] <= f0 <= window[1]:
            continue
        out.append({**p, **s, "label": LV.emotion_label(p["text"])})
    out.sort(key=lambda c: (-c["score"], c["no"]))
    return out


def emotion_pool(pool, window, labels, per=3):
    """Calm-enough clips with a given emotion label (relaxed limits: shouts and questions are what is wanted)."""
    by = collections.defaultdict(list)
    for p in pool:
        s = wav_seconds(p["path"])
        if s is None or not 3.0 <= s <= 12.0:
            continue
        p["seconds"] = round(s, 2)
        lab = LV.emotion_label(p["text"])
        if lab not in labels:
            continue
        ts, rej, _ = VR.text_check(p["text"], True)
        if [x for x in rej if x not in ("digits or letters", "too short")] or len(VR.core_chars(p["text"])) < 4:
            continue
        by[lab].append((ts, p))
    out = {}
    for lab, items in by.items():
        items.sort(key=lambda t: (-t[0] + abs(t[1]["seconds"] - 6.5), t[1]["no"]))
        got = []
        for ts, p in items[:25]:
            s, rej = LV.score_clip(p, True)
            if not s or [x for x in rej if "speaking rate" in x or "silent" in x or "clipping" in x or "noisy" in x]:
                continue
            f0 = s["audio"]["f0"]
            if window and f0 and not (window[0] * 0.9 <= f0 <= window[1] * 1.2):
                continue
            got.append({**p, **s, "label": lab})
            if len(got) >= per:
                break
        if got:
            out[lab] = got
    return out


def asr_check(items, work, python, whisper, ctc, threads, with_whisper=False):
    """CPU check of [{id, wav, text}] against the recording: phoneme distance (HuBERT CTC) and, optionally, Whisper.

    The phoneme recogniser alone is quick; Whisper on a busy CPU is not. ok = phoneme distance <= 0.15 (or <= 0.22 with
    a similar Whisper text)."""
    import subprocess
    import readings_ng as RN  # noqa: WPS433
    os.makedirs(work, exist_ok=True)
    jobs = [{"id": it["id"], "wav": it["wav"], "word": VR.clean_ref_text(it["text"]), "pre": "", "post": ""} for it in items]
    jp, op = os.path.join(work, "asr_jobs.json"), os.path.join(work, "asr_results.jsonl")
    with io.open(jp, "w", encoding="utf-8") as f:
        json.dump(jobs, f, ensure_ascii=False)
    cmd = [python, "-X", "utf8", os.path.join(HERE, "..", "eve_ng", "asr_cpu.py"), "--jobs", jp, "--out", op,
           "--whisper", whisper, "--ctc", ctc, "--threads", str(threads)] + ([] if with_whisper else ["--no-whisper"])
    subprocess.call(cmd, env=dict(os.environ, CUDA_VISIBLE_DEVICES="", PYTHONUTF8="1"))
    res = RN.read_results(op)
    out = {}
    for it in items:
        r = res.get(it["id"]) or {}
        ph, wp = RN.ph_list(r.get("ph")), RN.ph_list(r.get("word_ph"))
        dist = RN.phoneme_distance(ph, wp) if ph and wp else 1.0
        wh = str(r.get("whisper", ""))
        a_ = re.sub(r"[\W_ー〜～…‥]+", "", VR.clean_ref_text(it["text"]))
        b_ = re.sub(r"[\W_ー〜～…‥]+", "", wh)
        sim = 1 - RN.edit_distance(list(a_), list(b_)) / max(1, len(a_), len(b_)) if wh else None
        ok = dist <= 0.15 or (sim is not None and dist <= 0.22 and sim >= 0.8)
        out[it["id"]] = {"whisper": wh, "ph_dist": round(dist, 3), "whisper_sim": None if sim is None else round(sim, 3),
                         "ok": ok, "error": r.get("error")}
    return out


def cmd_refs(a):
    d = Data(a.root)
    d.assign_codes()
    stems = stems_of(d)
    inv_path = os.path.join(a.out, "inventory.json")
    need = collections.Counter()
    for r in d.rows:
        if not r["voice"] and d.kind(r["text"]) != "symbol":
            need[r["code"]] += 1
    codes = [c for c in a.codes.split(",") if c] if a.codes else [c for c, n in need.most_common() if c]
    emo_codes = set(a.emotions.split(",")) if a.emotions else {"koj", "mar"}
    result = {}
    for code in codes:
        win = WINDOW.get(code)
        pool = code_pool(d, stems, code)
        singles = score_pool(pool, win)
        win_relaxed = False
        if len(singles) < 3 and pool:
            # the pitch tracker can be an octave off for high or breathy voices: look again without the window, flag it
            singles = score_pool(pool, None)
            win_relaxed = True
            for c in singles:
                c["out_of_window"] = bool(win and c["audio"]["f0"] and not win[0] <= c["audio"]["f0"] <= win[1])
        entry = {"name": d.cast.get(code, {}).get("name", ""), "to_synthesize": need.get(code, 0), "pool": len(pool),
                 "singles": singles[: a.per_code], "emotion": {}, "thought": []}
        entry["window_relaxed"] = win_relaxed
        if code == "ami":
            c01 = [p for p in pool if p["scene"] == "c_01"]
            entry["c01"] = score_pool(c01, win, pre=40, relaxed=True)[:3]
        if code in emo_codes:
            entry["emotion"] = emotion_pool(pool, win, ("怒り", "驚き", "問い", "静か", "喜び"))
            tp = [p for p in code_pool(d, stems, code, allow_thought=True) if p["thought"]]
            entry["thought_pool"] = len(tp)
            entry["thought"] = score_pool(tp, win, pre=40, relaxed=True)[:3]
        if len(singles) < 3 and pool:
            entry["relaxed"] = score_pool(pool, win, relaxed=True)[:3]
        result[code] = entry
        print(f"{code}: pool {len(pool)}, singles {len(singles)}, need {entry['to_synthesize']}", flush=True)
    # write 24 kHz wavs and the candidate table
    rd = os.path.join(a.out, "refs")
    flat = []
    for code, e in result.items():
        groups = [("single", e["singles"]), ("relaxed", e.get("relaxed", [])), ("thought", e["thought"]), ("c01", e.get("c01", []))]
        groups += [("emo:" + lab, v) for lab, v in e["emotion"].items()]
        for kind, items in groups:
            for k, c in enumerate(items):
                cid = f"{code}_{kind.replace(':', '-')}{k + 1}"
                out_wav = os.path.join(rd, code, cid + ".wav")
                try:
                    LV.to_24k([c["path"]], out_wav, 0)
                except (ValueError, OSError, ImportError) as ex:
                    warn(f"{cid}: {ex}")
                    continue
                c["id"], c["kind"], c["wav"] = cid, kind, out_wav
                flat.append(c)
    if a.asr and flat:
        items = [{"id": c["id"], "wav": c["wav"], "text": c["text"]} for c in flat]
        chk = asr_check(items, os.path.join(a.work, "tfa_asr"), a.python, a.whisper, a.ctc, a.threads, a.whisper_too)
        for c in flat:
            c["asr"] = chk.get(c["id"])
    keep = ("id", "kind", "stem", "wav", "path", "text", "seconds", "score", "label", "scene", "speaker", "thought", "asr")
    slim = {code: {"name": e["name"], "to_synthesize": e["to_synthesize"], "pool": e["pool"],
                   "candidates": [{**{k: c.get(k) for k in keep}, "f0": c["audio"]["f0"], "snr_db": c["audio"]["snr_db"],
                                   "rms_db": c["audio"]["rms_db"], "out_of_window": c.get("out_of_window", False)}
                                  for c in flat if c["id"].startswith(code + "_")], "window_relaxed": e.get("window_relaxed")} for code, e in result.items()}
    write_private(os.path.join(a.out, "ref_candidates.json"), dump(slim))
    # voice_refs.json: first single (or relaxed) of each code, in the shape of the previous titles
    vr = {}
    for code, e in slim.items():
        cs = [c for c in e["candidates"] if c["kind"] in ("single", "relaxed") and (not c.get("asr") or c["asr"].get("ok"))]
        if not cs:
            continue
        b = cs[0]
        vr[code] = {"name": e["name"], "refAudio": b["wav"], "refText": VR.clean_ref_text(b["text"]), "seconds": b["seconds"],
                    "why": f"score {b['score']}, F0 {b['f0']} Hz" + (", ASR ok" if b.get("asr") else ", ASR not run"),
                    "alternatives": [{"refAudio": c["wav"], "refText": VR.clean_ref_text(c["text"]), "seconds": c["seconds"]}
                                     for c in cs[1:3]]}
    write_private(os.path.join(a.out, "voice_refs.json"), dump(vr))
    write_private(os.path.join(a.out, "ref_candidates.md"), refs_md(slim))
    print(f"{len(flat)} candidate wavs under {rd}")
    return 0


def cmd_pick(a):
    """voice_refs.json from ref_candidates.json: the best ASR-checked single whose text has no word of the dictionary
    (a name in the reference text is one more thing to read wrongly), else the best single."""
    cand = json.load(io.open(os.path.join(a.out, "ref_candidates.json"), encoding="utf-8"))
    avoid = []
    if a.seed and os.path.isfile(a.seed):
        try:
            seed = json.load(io.open(a.seed, encoding="utf-8"))
            avoid = [w for w in (seed.get("words") or seed) if len(w) >= 2]
        except (OSError, ValueError):
            warn(f"cannot read {a.seed}")
    vr = {}
    for code, e in cand.items():
        cs = [c for c in e["candidates"] if c["kind"] in ("single", "relaxed") and (not c.get("asr") or c["asr"].get("ok"))]
        cs.sort(key=lambda c: (any(w in c["text"] for w in avoid), bool(c.get("out_of_window")), -c["score"]))
        if not cs:
            continue
        b = cs[0]
        vr[code] = {"name": e["name"], "refAudio": b["wav"], "refText": VR.clean_ref_text(b["text"]), "seconds": b["seconds"],
                    "f0": b["f0"], "why": f"score {b['score']}, F0 {b['f0']} Hz, no dictionary word in the text: "
                    f"{not any(w in b['text'] for w in avoid)}",
                    "alternatives": [{"refAudio": c["wav"], "refText": VR.clean_ref_text(c["text"]), "seconds": c["seconds"]}
                                     for c in cs[1:3]],
                    "emotion": {c["kind"][4:]: {"refAudio": c["wav"], "refText": VR.clean_ref_text(c["text"]), "seconds": c["seconds"]}
                                for c in reversed(e["candidates"]) if c["kind"].startswith("emo:") and c.get("asr", {}).get("ok")}}
    write_private(os.path.join(a.out, "voice_refs.json"), dump(vr))
    print(f"{len(vr)} voices -> voice_refs.json")
    return 0


def refs_md(slim):
    L = ["# TFA reference candidates (transcripts are the recorded lines, checked against two tables)", ""]
    for code, e in slim.items():
        L += [f"## {code} {e['name']} (to synthesize {e['to_synthesize']}, pool {e['pool']})", "",
              "| id | kind | s | F0 | score | ASR | text |", "|---|---|---:|---:|---:|---|---|"]
        for c in e["candidates"]:
            asr = c.get("asr") or {}
            a_ = "-" if not asr else f"{'ok' if asr.get('ok') else 'NG'} d={asr.get('ph_dist')} sim={asr.get('whisper_sim')}"
            L.append(f"| {c['id']} | {c['kind']} | {c['seconds']} | {c['f0']} | {c['score']} | {a_} | "
                     f"{VR.clean_ref_text(c['text'])} |")
        L.append("")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("inventory", "refs", "pick"):
        p = sub.add_parser(name)
        p.add_argument("--root", default=DEFAULT_ROOT)
        p.add_argument("--out", default=DEFAULT_OUT)
        if name == "pick":
            p.add_argument("--seed", default="E:/filmcraft_JPN/tfa_out/readings/seed_tfa.json")
        if name == "refs":
            p.add_argument("--codes", default="")
            p.add_argument("--emotions", default="")
            p.add_argument("--per-code", type=int, default=6)
            p.add_argument("--asr", action="store_true")
            p.add_argument("--whisper-too", action="store_true")
            p.add_argument("--work", default=r"R:\tfa")
            p.add_argument("--python", default=LV.DEFAULT_PY)
            p.add_argument("--whisper", default=LV.DEFAULT_WHISPER)
            p.add_argument("--ctc", default=LV.DEFAULT_CTC)
            p.add_argument("--threads", type=int, default=6)
    a = ap.parse_args(argv)
    return {"inventory": cmd_inventory, "refs": cmd_refs, "pick": cmd_pick}[a.cmd](a)


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    sys.exit(main())
