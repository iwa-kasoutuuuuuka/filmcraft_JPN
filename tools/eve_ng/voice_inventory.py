#!/usr/bin/env python3
"""Voice inventory and cloning-reference candidates for the extracted PS2 "EVE new generation" data.

The data folder (never part of this repository, read only here) holds the scenario as a table of
every line (01_シナリオ/全台詞.tsv), the scenes' instruction logs (01_シナリオ/全命令/*/*.json), the
cast table (00_目録/登場人物表.tsv) and the voice WAVs (03_音声/ボイス/**/<number>.wav). This tool

  1. counts, per speaker, the lines of the whole play-through (区分 "通しプレイ"): lines, lines with a
     recording, lines without, and the seconds of the recordings (from the WAV headers). A provisional
     name ("女の子", "男") is moved to the cast member whose portrait is on screen while the line is
     spoken (the instruction log ties a line's speaker object to a portrait, and a portrait to its
     character); the evidence is written out. Lines without a speaker (narration, inner voice) are
     counted separately, as lines of the scene's point-of-view protagonist;
  2. picks, for every speaker with many unrecorded lines, up to three plain reference clips for
     voice cloning (the rules of tools/eve_burst/voice_refs.py) and, per emotion label, candidates
     for the emotion-specific references (docs/knowhow/eve-burst-tts-quality.md section 10);
  3. lists the speakers that have no recording at all;
  4. estimates how many lines/characters must be synthesized and how long the GPU needs;
  5. measures F0 and speaking rate of the same cast in the previous title's recordings, so that a
     reference or setting is only carried over when the numbers agree.

    python voice_inventory.py --root "G:/PS2_EVE_NG解析データ" --out "E:/filmcraft_JPN/eve_ng_out/voices"

Everything written contains the game's text (reference transcripts) and goes to --out, outside the
repository. Standard library only (numpy is used by tools/eve_burst/voice_refs.py when installed).
The data folder is only read. Deterministic: the same tree gives the same output.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures as cf
import csv
import glob
import json
import math
import os
import re
import sys
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
SIBLING = os.path.join(os.path.dirname(HERE), "eve_burst")

KIND_MAIN = "通しプレイ"
VOICE_DIR = os.path.join("03_音声", "ボイス")
LINES_TSV = os.path.join("01_シナリオ", "全台詞.tsv")
SCENES_TSV = os.path.join("01_シナリオ", "シーン一覧.tsv")
CAST_TSV = os.path.join("00_目録", "登場人物表.tsv")
JSON_GLOB = os.path.join("01_シナリオ", "全命令", "*", "*.json")
TEXT_DIR = os.path.join("01_シナリオ", "テキスト")
NARRATION = "地の文"
MAX_JSON_BYTES = 128 * 1024 * 1024
MAX_ROWS = 2_000_000
LABELS = ("怒り", "驚き", "問い", "静か", "呆れ", "喜び", "甘え", "動揺")
# object address argument positions of the portrait calls that name several portraits
MULTI_CHR = {
    "bg_and_two_busts_crossfade": (("args", 3), ("stack", 0)),
    "enter_characters": (("args", 1), ("args", 5)),
    "bust_and_bg_crossfade": (("args", 3),),
}
DEFAULT_COMPARE = (("小次郎", "koj_天城小次郎"), ("まりな", "mar_法条まりな"), ("弥生", "yay_桂木弥生"),
                   ("本部長", "hon_本部長"), ("氷室", "kyo_氷室恭子"))


def sibling(name):
    """Import a module of tools/eve_burst, or None when it cannot be loaded."""
    try:
        if SIBLING not in sys.path:
            sys.path.insert(0, SIBLING)
        return __import__(name)
    except Exception:  # noqa: BLE001 - optional helpers; the caller reports the gap
        return None


# ---------------------------------------------------------------- reading the tables

def read_tsv(path):
    """Rows of a UTF-8(-BOM) TSV without its header; a missing or unreadable file gives []."""
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = []
            for i, r in enumerate(csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)):
                if i > MAX_ROWS:
                    break
                rows.append(r)
    except (OSError, UnicodeError, csv.Error):
        return []
    return rows[1:]


def write_tsv(path, header, rows):
    """UTF-8 with BOM, CRLF line ends."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\r\n", quoting=csv.QUOTE_NONE, escapechar="\\")
        w.writerow(header)
        for r in rows:
            w.writerow([str(c).replace("\t", " ").replace("\r", " ").replace("\n", " ") for c in r])


def write_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")


def to_int(s, default=None):
    try:
        return int(str(s).strip())
    except (TypeError, ValueError):
        return default


def load_lines(root):
    """[{n, scene, line, speaker, text, voice, kind}] from the all-lines table."""
    out = []
    for r in read_tsv(os.path.join(root, LINES_TSV)):
        if len(r) < 7:
            continue
        out.append({"n": to_int(r[0], 0), "scene": r[1], "line": to_int(r[2], -1), "speaker": r[3],
                    "text": "\t".join(r[4:-2]), "voice": r[-2].strip(), "kind": r[-1].strip()})
    return out


def load_scenes(root):
    """{scene: protagonist name}."""
    return {r[0]: r[2] for r in read_tsv(os.path.join(root, SCENES_TSV)) if len(r) >= 3 and r[0]}


def pov_of(scene, povs):
    p = povs.get(scene)
    if p:
        return p
    return {"K": "小次郎", "M": "まりな"}.get(scene[:1], "不明")


def load_cast(root):
    """({name: row}, main names, generic names). A generic name is one the cast table marks as a
    common noun (女の子, 男, ...) or that only exists in some scenes."""
    cast, main, generic = {}, set(), set()
    for r in read_tsv(os.path.join(root, CAST_TSV)):
        if len(r) < 4 or not r[1]:
            continue
        row = {"id": r[0], "name": r[1], "full": r[2], "reading": r[3], "portrait": r[4] if len(r) > 4 else "",
               "voiced": r[5] if len(r) > 5 else "", "lines": to_int(r[7], 0) if len(r) > 7 else 0}
        cast[r[1]] = row
        if to_int(r[0]) is not None and "一般名詞" not in r[3]:
            main.add(r[1])
        else:
            generic.add(r[1])
    return cast, main, generic


# ---------------------------------------------------------------- the voice files

def wav_header(path):
    """(rate, channels, seconds) from the header only, or None."""
    try:
        with wave.open(path, "rb") as w:
            fr = w.getframerate()
            return fr, w.getnchannels(), (w.getnframes() / fr if fr else 0.0)
    except Exception:  # noqa: BLE001
        return None


def index_voices(root, jobs=16):
    """{voice stem: {path, rate, seconds}} for every WAV under 03_音声/ボイス; and the problems found."""
    paths = []
    base = os.path.join(root, VOICE_DIR)
    for dp, _dn, fn in os.walk(base):
        for f in fn:
            if f.lower().endswith(".wav"):
                paths.append(os.path.join(dp, f))
    paths.sort()
    out, problems = {}, []
    with cf.ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
        for p, info in zip(paths, ex.map(wav_header, paths)):
            stem = os.path.splitext(os.path.basename(p))[0]
            if info is None:
                problems.append({"path": p, "problem": "unreadable header"})
                continue
            if stem in out:
                problems.append({"path": p, "problem": "duplicate name, first one kept"})
                continue
            out[stem] = {"path": p, "rate": info[0], "seconds": round(info[2], 3)}
    return out, problems


# ---------------------------------------------------------------- speaker names and aliases

def name_rows(root, scene):
    """{row number: text} of the scene's .kj text (rows 0-104 are the shared speaker names)."""
    for p in glob.glob(os.path.join(root, TEXT_DIR, "*", scene + ".txt")):
        rows = {}
        try:
            with open(p, encoding="utf-8-sig") as f:
                for ln in f:
                    k, _, v = ln.rstrip("\r\n").partition("\t")
                    n = to_int(k)
                    if n is not None and v:
                        rows[n] = v
        except (OSError, UnicodeError):
            return {}
        return rows
    return {}


def portrait_slots(e):
    """[(object address, (character number, default speaker row))] of one portrait call."""
    chr_ = e.get("chr")
    if not isinstance(chr_, list) or not chr_:
        return []
    args = e.get("args") if isinstance(e.get("args"), list) else []
    if isinstance(chr_[0], list):
        spec = MULTI_CHR.get(e.get("api"))
        if not spec:
            return []
        out = []
        for (src, idx), ch in zip(spec, chr_):
            seq = e.get(src) if isinstance(e.get(src), list) else []
            if idx < len(seq) and isinstance(ch, list) and len(ch) >= 2:
                out.append((seq[idx], (ch[0], ch[1])))
        return out
    if len(chr_) >= 2 and args:
        return [(args[0], (chr_[0], chr_[1]))]
    return []


def scene_evidence(doc, names):
    """{display name: Counter({character name or None: says})} for one scene's log: each line the
    scene's characters speak is credited to the character whose portrait last went to the speaker's
    object. Both the play-through runs and the branches are read."""
    ev = collections.defaultdict(collections.Counter)
    streams = [r.get("events") for r in doc.get("runs", []) if isinstance(r, dict)]
    streams += [b.get("events") for b in doc.get("branches", []) if isinstance(b, dict)]
    for events in streams:
        if not isinstance(events, list):
            continue
        slots = {}
        for e in events:
            if not isinstance(e, dict):
                continue
            for obj, ch in portrait_slots(e):
                slots[obj] = ch
            if e.get("type") != "say":
                continue
            sid = e.get("speaker_id")
            if not isinstance(sid, int) or sid < 0 or sid not in names:
                continue
            args = e.get("args") if isinstance(e.get("args"), list) else []
            ch = slots.get(args[0]) if args else None
            ev[names[sid]][names.get(ch[1]) if ch else None] += 1
    return ev


def collect_evidence(root):
    """{(scene, display name): {character name or "": says}} over every scene log."""
    out = {}
    for p in sorted(glob.glob(os.path.join(root, JSON_GLOB))):
        try:
            if os.path.getsize(p) > MAX_JSON_BYTES:
                continue
            with open(p, encoding="utf-8-sig") as f:
                doc = json.load(f)
        except (OSError, ValueError, UnicodeError):
            continue
        if not isinstance(doc, dict) or not isinstance(doc.get("scene"), str):
            continue
        scene = doc["scene"]
        names = name_rows(root, scene)
        for disp, cnt in scene_evidence(doc, names).items():
            out[(scene, disp)] = {(k or ""): v for k, v in cnt.items()}
    return out


def decide_aliases(evidence, main, min_share=0.8, min_cover=0.5):
    """{(scene, display name): {to, says, with_portrait, total, share}} for the provisional names that
    can be moved to a cast member. A name is moved when it is not itself a cast name, at least half of
    its says in the scene happen with a portrait on its object and at least `min_share` of those
    portraits belong to one cast member."""
    out = {}
    for (scene, disp), cnt in sorted(evidence.items()):
        if disp in main:
            continue
        total = sum(cnt.values())
        shown = {k: v for k, v in cnt.items() if k}
        n_shown = sum(shown.values())
        if not shown or total <= 0:
            continue
        top, top_n = sorted(shown.items(), key=lambda kv: (-kv[1], kv[0]))[0]
        if top == disp or top not in main:
            continue
        if n_shown / total >= min_cover and top_n / n_shown >= min_share:
            out[(scene, disp)] = {"to": top, "says": top_n, "with_portrait": n_shown, "total": total,
                                  "share": round(top_n / n_shown, 3)}
    return out


def resolve(row, povs, aliases):
    """(speaker key, how) for a line row."""
    if not row["speaker"]:
        return f"{NARRATION}:{pov_of(row['scene'], povs)}", "narration"
    a = aliases.get((row["scene"], row["speaker"]))
    if a:
        return a["to"], "alias"
    return row["speaker"], "as is"


# ---------------------------------------------------------------- counting

def count_speakers(lines, kind, povs, aliases, voices):
    """{speaker key: stats} for the lines of one kind (None = every kind)."""
    st = {}
    for r in lines:
        if kind is not None and r["kind"] != kind:
            continue
        key, how = resolve(r, povs, aliases)
        s = st.setdefault(key, {"speaker": key, "lines": 0, "recorded": 0, "unrecorded": 0, "chars_unrecorded": 0,
                                "chars_all": 0, "missing_file": 0, "by_alias": 0, "names_seen": collections.Counter(),
                                "voice_ids": set(), "scenes": set()})
        n = len(re.sub(r"[\s\u3000]+", "", r["text"]))
        s["lines"] += 1
        s["chars_all"] += n
        s["scenes"].add(r["scene"])
        s["names_seen"][r["speaker"] or "(none)"] += 1
        if how == "alias":
            s["by_alias"] += 1
        if r["voice"] and r["voice"] in voices:
            s["recorded"] += 1
            s["voice_ids"].add(r["voice"])
        else:
            s["unrecorded"] += 1
            s["chars_unrecorded"] += n
            if r["voice"]:
                s["missing_file"] += 1
    for s in st.values():
        s["seconds"] = round(sum(voices[v]["seconds"] for v in s["voice_ids"]), 1)
        s["clips"] = len(s["voice_ids"])
        s["scene_count"] = len(s["scenes"])
        s["names_seen"] = dict(s["names_seen"].most_common())
        del s["voice_ids"], s["scenes"]
    return st


# ---------------------------------------------------------------- reference candidates

def clean(vr, text):
    return vr.clean_ref_text(text)


def clips_of(lines, voices, povs, aliases, speaker):
    """Recorded clips whose every line has one transcript and is spoken by `speaker`."""
    by = collections.defaultdict(list)
    for r in lines:
        if r["voice"] and r["voice"] in voices:
            by[r["voice"]].append(r)
    out = []
    for vid, rows in sorted(by.items()):
        keys = {resolve(r, povs, aliases)[0] for r in rows}
        texts = {r["text"] for r in rows}
        if keys != {speaker} or len(texts) != 1:
            continue
        v = voices[vid]
        out.append({"id": vid, "path": v["path"], "seconds": v["seconds"], "rate": v["rate"],
                    "text": rows[0]["text"], "scenes": sorted({r["scene"] for r in rows})})
    return out


def pick_refs(vr, ev, clips, per=3, pool=60, f0_top=12):
    """(picks, summary): the best clips for a plain reference, by the rules of voice_refs.py plus a
    preference for a steady pitch and for statements over questions (a question's rising end made the
    previous title's first reference raise the pitch of every cloned line)."""
    summary = {"clips": len(clips), "relaxed": False, "text_ok": 0, "scored": 0, "audio_rejects": {}}
    for relaxed in (False, True):
        lim = vr.RELAXED if relaxed else vr.STRICT
        cands = []
        for c in clips:
            if not lim["min_s"] <= c["seconds"] <= lim["max_s"]:
                continue
            text = vr.clean_ref_text(c["text"])
            score, rej, notes = vr.text_check(text, relaxed)
            rej = [r for r in rej if not (relaxed and r == "digits or letters")]
            if rej:
                continue
            cands.append({**c, "clean": text, "text_score": score, "notes": notes})
        cands.sort(key=lambda c: (-(c["text_score"] - abs(c["seconds"] - 7.0)), c["id"]))
        rejects = collections.Counter()
        scored = []
        for c in cands[:pool]:
            try:
                rate, smp = vr.read_samples(c["path"])
                m = vr.analyse(rate, smp)
            except ValueError:
                rejects["unreadable"] += 1
                continue
            a, rej, mr = vr.audio_check(m, c["clean"], relaxed)
            if rej:
                for r in rej:
                    rejects[re.sub(r"[\d.]+", "#", r)] += 1
                continue
            scored.append({"c": c, "m": m, "mr": mr, "score": c["text_score"] + a})
        summary.update(relaxed=relaxed, text_ok=len(cands), scored=len(scored), audio_rejects=dict(rejects))
        if not scored:
            continue
        scored.sort(key=lambda s: (-s["score"], s["c"]["id"]))
        for s in scored[:f0_top]:
            try:
                s["f0"] = ev.f0_stats(s["c"]["path"]) if ev else None
            except ValueError:
                s["f0"] = None
            adj = 0.0
            if s["c"]["clean"].endswith(("？", "？」")):
                adj -= 8.0
            f0 = s["f0"]
            if f0 and f0["f0"] > 0 and (f0["p90"] - f0["p10"]) > 0.45 * f0["f0"]:
                adj -= 5.0
            s["adj"] = adj
        top = sorted(scored[:f0_top], key=lambda s: (-(s["score"] + s["adj"]), s["c"]["id"]))
        picks, seen = [], set()
        best = top[0]["score"] + top[0]["adj"]
        for s in top:
            tot = s["score"] + s["adj"]
            if s["c"]["clean"] in seen or (picks and tot < best - 15.0):
                continue
            seen.add(s["c"]["clean"])
            m, c = s["m"], s["c"]
            f0 = s.get("f0") or {}
            why = (f"{m['seconds']:.1f} s, SNR {m['snr_db']:.0f} dB, peak {m['peak_db']:.1f} dBFS, silence "
                   f"{100 * m['silence_ratio']:.0f} %, {s['mr']:.1f} mora/s, score {s['score']:.1f}"
                   + (f" {s['adj']:+.0f}" if s["adj"] else "")
                   + (", RELAXED limits" if relaxed else "")
                   + (f", note: {', '.join(c['notes'])}" if c["notes"] else ""))
            picks.append({"id": c["id"], "path": c["path"], "seconds": round(m["seconds"], 2), "refText": c["clean"],
                          "score": round(tot, 1), "f0": round(f0.get("f0", 0.0), 1), "f0_p10": round(f0.get("p10", 0.0), 1),
                          "f0_p90": round(f0.get("p90", 0.0), 1), "scenes": c["scenes"], "why": why})
            if len(picks) >= per:
                break
        return picks, summary
    return [], summary


def emotion_refs(vr, el, clips, per=3, check=12):
    """{label: [candidate, ...]}: clips whose text suggests the label (emotion_labels.py rules), ranked
    like voice_styles.py (strong marks for 怒り/驚き/動揺, length near 7 s), measured, with `join`
    set when the clip is shorter than the 4 s a reference needs (voice_styles.py joins 2-3 of them)."""
    by = collections.defaultdict(list)
    for c in clips:
        if not 1.5 <= c["seconds"] <= 12.0:
            continue
        text = vr.clean_ref_text(c["text"])
        if len([ch for ch in text if ch not in vr._PUNCT]) < 3 or re.search(r"[0-9A-Za-z０-９Ａ-Ｚａ-ｚ]", text):
            continue
        lab, st, _src = el.label_line({"text": c["text"], "speaker": None}, {})
        if lab in LABELS:
            by[lab].append({**c, "clean": text, "strength": st})
    out = {}
    strong = ("怒り", "驚き", "動揺")
    for lab, cs in sorted(by.items()):
        want_strong = lab in strong
        cs.sort(key=lambda c: ((c["strength"] == "強") != want_strong, abs(c["seconds"] - 7.0), c["id"]))
        got = []
        for c in cs[:check]:
            try:
                rate, smp = vr.read_samples(c["path"])
                m = vr.analyse(rate, smp)
            except ValueError:
                continue
            _a, rej, mr = vr.audio_check(m, c["clean"], True)
            rej = [r for r in rej if "outside" not in r]
            if rej:
                continue
            got.append({"id": c["id"], "path": c["path"], "seconds": round(m["seconds"], 2), "refText": c["clean"],
                        "strength": c["strength"], "join": m["seconds"] < 4.0, "mora_per_s": round(mr, 1),
                        "snr_db": round(m["snr_db"]), "scenes": c["scenes"]})
            if len(got) >= per:
                break
        out[lab] = {"available": len(cs), "candidates": got}
    return out


# ---------------------------------------------------------------- comparison with the previous title

def measure_job(args):
    """Worker: (path, text) -> measurements of one clip (F0, level, speaking rate)."""
    path, text = args
    ev, vr = sibling("extras_voices"), sibling("voice_refs")
    try:
        f0 = ev.f0_stats(path)
        rate, smp = vr.read_samples(path)
        m = vr.analyse(rate, smp)
        speaking = max(0.5, m["seconds"] - m["lead_s"] - m["trail_s"])
        mr = vr.moras(vr.clean_ref_text(text)) / speaking if text else 0.0
        return {"path": path, "f0": f0["f0"], "p10": f0["p10"], "p90": f0["p90"], "seconds": m["seconds"],
                "speech_db": m["speech_db"], "snr_db": m["snr_db"], "mora_per_s": mr}
    except Exception as e:  # noqa: BLE001
        return {"path": path, "error": str(e)}


def evenly(items, n):
    """Up to n items spread evenly over a sorted list (deterministic)."""
    if len(items) <= n:
        return list(items)
    return [items[int(i * len(items) / n)] for i in range(n)]


def stat_block(rs):
    ok = [r for r in rs if "error" not in r and r["f0"] > 0]
    if not ok:
        return {"clips": 0}
    f = sorted(r["f0"] for r in ok)

    def med(xs):
        xs = sorted(xs)
        return xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2

    return {"clips": len(ok), "f0_median": round(med(f), 1), "f0_q1": round(f[len(f) // 4], 1),
            "f0_q3": round(f[min(len(f) - 1, (3 * len(f)) // 4)], 1), "f0_p10_median": round(med([r["p10"] for r in ok]), 1),
            "f0_p90_median": round(med([r["p90"] for r in ok]), 1), "speech_db_median": round(med([r["speech_db"] for r in ok]), 1),
            "mora_per_s_median": round(med([r["mora_per_s"] for r in ok if r["mora_per_s"] > 0] or [0]), 2),
            "seconds_median": round(med([r["seconds"] for r in ok]), 2)}


def compare_titles(vr, new_clips_by_name, prev_root, pairs, jobs, per=16, lo=3.0, hi=10.0):
    """{new name: {"new": stats, "prev": stats, "ratio": F0 new/prev, "folder": prev folder}}."""
    prev_lines = vr.load_clip_lines(prev_root) if vr else {}
    tasks, owner = [], []
    for name, folder in pairs:
        newc = sorted([c for c in new_clips_by_name.get(name, []) if lo <= c["seconds"] <= hi], key=lambda c: c["id"])
        for c in evenly(newc, per):
            tasks.append((c["path"], c["text"]))
            owner.append((name, "new"))
        fdir = os.path.join(prev_root, VOICE_DIR, folder)
        prevc = []
        if os.path.isdir(fdir):
            for f in sorted(os.listdir(fdir)):
                if f.lower().endswith(".wav"):
                    info = wav_header(os.path.join(fdir, f))
                    stem = os.path.splitext(f)[0]
                    if info and lo <= info[2] <= hi and len({t for _s, t in prev_lines.get(stem, [])}) == 1:
                        prevc.append((os.path.join(fdir, f), prev_lines[stem][0][1]))
        for p, t in evenly(prevc, per):
            tasks.append((p, t))
            owner.append((name, "prev"))
    res = {}
    if tasks:
        with cf.ProcessPoolExecutor(max_workers=max(1, jobs)) as ex:
            results = list(ex.map(measure_job, tasks, chunksize=1))
    else:
        results = []
    groups = collections.defaultdict(list)
    for (name, which), r in zip(owner, results):
        groups[(name, which)].append(r)
    for name, folder in pairs:
        n, p = stat_block(groups.get((name, "new"), [])), stat_block(groups.get((name, "prev"), []))
        ratio = round(n["f0_median"] / p["f0_median"], 3) if n.get("clips") and p.get("clips") and p["f0_median"] else None
        res[name] = {"folder": folder, "new": n, "prev": p, "f0_ratio_new_over_prev": ratio}
    return res


# ---------------------------------------------------------------- estimate

# Measured in the previous title (docs/knowhow/eve-burst-plan.md section 5 and docs/knowhow/eve-burst-episode-run.md
# section 7, docs/knowhow/eve-burst-tts-quality.md sections 10.5 and 11.4), seconds of GPU time per line.
RATE_PLAN = 1.0       # first estimate: "about 1 s a line on an RTX 5080"
RATE_SYNTH_LOW = 4.1  # episode 2: 220 lines in 15 minutes with the emotion references
RATE_SYNTH_HIGH = 6.4  # a typical episode: about 280 lines in 30 minutes
CHECK_PASS_S_PER_LINE = 180.0 / 280.0  # one reading check pass: 3 minutes per ~280 lines
CHECK_PASSES = 3
RESYNTH_SHARE = 0.165  # lines flagged by the checks over the passes (33 + 3 of 220)


def estimate(unrec_lines, unrec_chars, retention=0.39):
    def hours(rate_s, check=True):
        s = unrec_lines * rate_s
        if check:
            s += unrec_lines * CHECK_PASS_S_PER_LINE * CHECK_PASSES + unrec_lines * RESYNTH_SHARE * rate_s
        return round(s / 3600.0, 1)

    return {
        "unrecorded_lines": unrec_lines, "unrecorded_chars": unrec_chars,
        "chars_per_line": round(unrec_chars / unrec_lines, 1) if unrec_lines else 0,
        "gpu_hours_plan_1s_per_line": hours(RATE_PLAN, check=False),
        "gpu_hours_measured_4s1_synthesis_only": hours(RATE_SYNTH_LOW, check=False),
        "gpu_hours_measured_6s4_synthesis_only": hours(RATE_SYNTH_HIGH, check=False),
        "gpu_hours_measured_with_reading_checks_low": hours(RATE_SYNTH_LOW),
        "gpu_hours_measured_with_reading_checks_high": hours(RATE_SYNTH_HIGH),
        "retention_assumed": retention,
        "lines_if_adapted_like_before": round(unrec_lines * retention),
        "gpu_hours_if_adapted_low": round(hours(RATE_SYNTH_LOW) * retention, 1),
        "gpu_hours_if_adapted_high": round(hours(RATE_SYNTH_HIGH) * retention, 1),
        "basis": {"plan_s_per_line": RATE_PLAN, "synth_s_per_line": [RATE_SYNTH_LOW, RATE_SYNTH_HIGH],
                  "check_pass_s_per_line": round(CHECK_PASS_S_PER_LINE, 3), "check_passes": CHECK_PASSES,
                  "resynth_share": RESYNTH_SHARE},
    }


# ---------------------------------------------------------------- readings of the cast names

def cast_readings(cast):
    """{name: reading in kana} from the cast table; entries read off a parenthesis are guesses."""
    out, guessed = {}, []
    for name, row in cast.items():
        rd = row["reading"]
        if "一般名詞" in rd or not rd:
            continue
        m = re.match(r"^([^（(]+)(?:[（(]([^）)]+)[）)])?$", rd.strip())
        main = (m.group(1) if m else rd).strip()
        inner = (m.group(2) or "").strip() if m else ""
        parts = main.split()
        if len(parts) == 2 and row["full"] and "推定" not in row["full"]:
            full = re.sub(r"（.*?）", "", row["full"])
            out[full] = "".join(parts)
            if full.endswith(name):
                out[name] = parts[1]
            elif full.startswith(name):
                out[name] = parts[0]
            else:
                out[name] = "".join(parts)
        elif len(parts) == 1 and main and re.fullmatch(r"[ぁ-んァ-ヶー]+", main):
            out[name] = main
        elif inner and re.fullmatch(r"[ぁ-んァ-ヶー ]+", inner):
            out[name] = inner.replace(" ", "")
            guessed.append(name)
        elif parts:
            out[name] = "".join(parts)
            guessed.append(name)
    return out, guessed


# ---------------------------------------------------------------- main

def table_rows(stats, order):
    rows = []
    for s in order:
        rows.append([s["speaker"], s["lines"], s["recorded"], s["unrecorded"], s["seconds"], s["clips"],
                     s["chars_unrecorded"], s["by_alias"], s["missing_file"], s["scene_count"],
                     "; ".join(f"{k}:{v}" for k, v in list(s["names_seen"].items())[:4])])
    return rows


SPEAKER_HEADER = ["話者", "行数", "録音あり", "録音なし", "録音の総秒数", "録音の本数", "録音なしの文字数",
                  "寄せた行数", "ファイル欠け", "登場シーン数", "表記(上位)"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default="G:/PS2_EVE_NG解析データ")
    ap.add_argument("--out", default="E:/filmcraft_JPN/eve_ng_out/voices")
    ap.add_argument("--work", default="R:/eve_ng/voices", help="intermediate files (RAM disk)")
    ap.add_argument("--prev-root", default="E:/filmcraft_JPN/PS2_EVE_Bursterror解析データ")
    ap.add_argument("--jobs", type=int, default=16)
    ap.add_argument("--refs-min-unrecorded", type=int, default=10)
    ap.add_argument("--refs-for", default="", help="comma separated speakers to pick references for (adds to the automatic ones)")
    ap.add_argument("--no-refs", action="store_true")
    ap.add_argument("--no-compare", action="store_true")
    ap.add_argument("--rebuild", action="store_true", help="ignore the cached index in --work")
    a = ap.parse_args(argv)

    root, out, work = a.root, a.out, a.work
    os.makedirs(out, exist_ok=True)
    os.makedirs(work, exist_ok=True)
    lines = load_lines(root)
    if not lines:
        print(f"no lines read from {os.path.join(root, LINES_TSV)}", file=sys.stderr)
        return 2
    povs = load_scenes(root)
    cast, main_names, _generic = load_cast(root)

    cache = os.path.join(work, "wav_index.json")
    voices = None
    if not a.rebuild and os.path.isfile(cache):
        try:
            with open(cache, encoding="utf-8") as f:
                voices = json.load(f)
            problems = []
        except (OSError, ValueError):
            voices = None
    if voices is None:
        voices, problems = index_voices(root, a.jobs)
        write_json(cache, voices)
    print(f"voice files: {len(voices)} ({sum(v['seconds'] for v in voices.values()) / 3600:.2f} h), problems {len(problems)}")

    evpath = os.path.join(work, "alias_evidence.json")
    if not a.rebuild and os.path.isfile(evpath):
        with open(evpath, encoding="utf-8") as f:
            raw = json.load(f)
        evidence = {(r["scene"], r["name"]): r["to"] for r in raw}
    else:
        evidence = collect_evidence(root)
        write_json(evpath, [{"scene": k[0], "name": k[1], "to": v} for k, v in evidence.items()])
    aliases = decide_aliases(evidence, main_names)
    print(f"alias decisions: {len(aliases)} (scene, name) pairs from {len(evidence)} observed")

    main_stats = count_speakers(lines, KIND_MAIN, povs, aliases, voices)
    plain_stats = count_speakers(lines, KIND_MAIN, povs, {}, voices)
    all_stats = count_speakers(lines, None, povs, aliases, voices)
    order = sorted(main_stats.values(), key=lambda s: (-s["unrecorded"], -s["lines"], s["speaker"]))
    order_lines = sorted(main_stats.values(), key=lambda s: (-s["lines"], s["speaker"]))

    # alias table: what was moved and on what evidence
    alias_rows = []
    for (scene, disp), v in sorted(aliases.items()):
        n = sum(1 for r in lines if r["scene"] == scene and r["speaker"] == disp and r["kind"] == KIND_MAIN)
        alias_rows.append([scene, disp, v["to"], v["says"], v["with_portrait"], v["total"], v["share"], n])
    by_name = collections.defaultdict(lambda: [0, 0, set()])
    for (scene, disp), v in aliases.items():
        b = by_name[(disp, v["to"])]
        b[0] += v["says"]
        b[1] += 1
        b[2].add(scene)

    # speakers with no recording
    none_main = [s for s in order if s["recorded"] == 0 and not s["speaker"].startswith(NARRATION)]
    none_all = [s for s in all_stats.values() if s["recorded"] == 0 and not s["speaker"].startswith(NARRATION)]

    # narration/protagonist owners
    owners = collections.OrderedDict()
    for s in order:
        o = s["speaker"].split(":", 1)[1] if s["speaker"].startswith(NARRATION + ":") else s["speaker"]
        d = owners.setdefault(o, {"lines": 0, "recorded": 0, "unrecorded": 0, "chars_unrecorded": 0})
        for k in d:
            d[k] += s[k]
    unrec = sum(s["unrecorded"] for s in main_stats.values())
    unrec_chars = sum(s["chars_unrecorded"] for s in main_stats.values())
    est = estimate(unrec, unrec_chars)
    est["by_voice_owner"] = {k: v for k, v in sorted(owners.items(), key=lambda kv: -kv[1]["unrecorded"]) if v["unrecorded"]}

    result = {
        "root": root, "kind": KIND_MAIN, "voice_files": len(voices), "voice_hours": round(sum(v["seconds"] for v in voices.values()) / 3600, 2),
        "voice_problems": problems, "rates": dict(collections.Counter(v["rate"] for v in voices.values())),
        "lines_total": sum(1 for r in lines if r["kind"] == KIND_MAIN),
        "lines_recorded": sum(s["recorded"] for s in main_stats.values()), "lines_unrecorded": unrec,
        "speakers": [{k: v for k, v in s.items()} for s in order],
        "speakers_before_alias": {k: {"lines": v["lines"], "recorded": v["recorded"]} for k, v in plain_stats.items()},
        "aliases": [{"scene": r[0], "name": r[1], "to": r[2], "says": r[3], "with_portrait": r[4], "total": r[5], "share": r[6], "lines": r[7]}
                    for r in alias_rows],
        "alias_summary": [{"name": k[0], "to": k[1], "scenes": len(v[2]), "says": v[0]} for k, v in sorted(by_name.items(), key=lambda kv: -kv[1][0])],
        "no_recording_main": [{"speaker": s["speaker"], "lines": s["lines"], "chars": s["chars_all"], "scenes": s["scene_count"]} for s in none_main],
        "no_recording_any_kind": [{"speaker": s["speaker"], "lines": s["lines"], "chars": s["chars_all"], "scenes": s["scene_count"]} for s in sorted(none_all, key=lambda s: -s["lines"])],
        "estimate": est,
    }

    write_tsv(os.path.join(out, "speakers.tsv"), SPEAKER_HEADER, table_rows(main_stats, order))
    write_tsv(os.path.join(out, "speakers_all_kinds.tsv"), SPEAKER_HEADER, table_rows(all_stats, sorted(all_stats.values(), key=lambda s: (-s["lines"], s["speaker"]))))
    write_tsv(os.path.join(out, "aliases.tsv"), ["シーン", "元の表記", "寄せた先", "立ち絵と一致した発話", "立ち絵ありの発話", "発話の総数", "一致率", "通しプレイの行数"], alias_rows)
    write_tsv(os.path.join(out, "no_recording.tsv"), ["話者", "行数", "文字数", "登場シーン数", "範囲"],
              [[s["speaker"], s["lines"], s["chars_all"], s["scene_count"], "通しプレイ" if s in none_main else "他の区分のみ"] for s in sorted(none_all, key=lambda s: -s["lines"])])
    readings, guessed = cast_readings(cast)
    write_json(os.path.join(out, "names_ng.json"), {"note": "from 登場人物表.tsv; entries listed in guessed are read off a parenthesis or a joined reading", "names": readings, "guessed": guessed})

    vr, el, ev = sibling("voice_refs"), sibling("emotion_labels"), sibling("extras_voices")
    helpers_ok = bool(vr and el and ev)
    if not helpers_ok:
        print("tools/eve_burst helpers could not be imported; references and comparison skipped", file=sys.stderr)
    kind_lines = [r for r in lines if r["kind"] == KIND_MAIN]
    wanted = [s["speaker"] for s in order if s["unrecorded"] >= a.refs_min_unrecorded and not s["speaker"].startswith(NARRATION)]
    wanted += [x for x in a.refs_for.split(",") if x and x not in wanted]
    if helpers_ok and not a.no_refs:
        refs, emo = {}, {}
        for sp in wanted:
            clips = clips_of(lines, voices, povs, aliases, sp)
            picks, summ = pick_refs(vr, ev, clips)
            refs[sp] = {"summary": summ, "picks": picks}
            emo[sp] = emotion_refs(vr, el, clips)
            print(f"refs {sp}: {len(clips)} clips, {len(picks)} picks, emotions {sorted(emo[sp])}")
        result["refs"], result["emotion_refs"] = refs, emo
        write_json(os.path.join(out, "refs.json"), {"refs": refs, "emotion_refs": emo})
        write_tsv(os.path.join(out, "refs.tsv"), ["話者", "順位", "ボイス番号", "秒", "F0中央値", "F0 10%", "F0 90%", "点", "WAV", "書き起こし", "理由"],
                  [[sp, i + 1, p["id"], p["seconds"], p["f0"], p["f0_p10"], p["f0_p90"], p["score"], p["path"], p["refText"], p["why"]]
                   for sp, r in refs.items() for i, p in enumerate(r["picks"])])
        write_tsv(os.path.join(out, "emotion_refs.tsv"), ["話者", "ラベル", "順位", "ボイス番号", "秒", "強さ", "つなぎ要", "WAV", "書き起こし", "ラベル候補数"],
                  [[sp, lab, i + 1, c["id"], c["seconds"], c["strength"], "要" if c["join"] else "", c["path"], c["refText"], d["available"]]
                   for sp, labs in emo.items() for lab, d in labs.items() for i, c in enumerate(d["candidates"])])
    if helpers_ok and not a.no_compare:
        by_name_clips = {n: clips_of(lines, voices, povs, aliases, n) for n, _f in DEFAULT_COMPARE}
        cmp_ = compare_titles(vr, by_name_clips, a.prev_root, DEFAULT_COMPARE, a.jobs)
        result["compare"] = cmp_
        write_json(os.path.join(out, "compare.json"), cmp_)
        write_tsv(os.path.join(out, "compare.tsv"), ["人物", "前作フォルダ", "今作 本数", "今作 F0中央値", "今作 F0 四分位", "今作 話速", "前作 本数", "前作 F0中央値",
                                                    "前作 F0 四分位", "前作 話速", "F0比 今作/前作"],
                  [[n, v["folder"], v["new"].get("clips", 0), v["new"].get("f0_median", ""), f"{v['new'].get('f0_q1', '')}-{v['new'].get('f0_q3', '')}",
                    v["new"].get("mora_per_s_median", ""), v["prev"].get("clips", 0), v["prev"].get("f0_median", ""),
                    f"{v['prev'].get('f0_q1', '')}-{v['prev'].get('f0_q3', '')}", v["prev"].get("mora_per_s_median", ""), v["f0_ratio_new_over_prev"] or ""]
                   for n, v in cmp_.items()])
    write_json(os.path.join(out, "inventory.json"), result)
    print(f"lines {result['lines_total']}, recorded {result['lines_recorded']}, unrecorded {unrec} ({unrec_chars} chars)")
    print(f"written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
