#!/usr/bin/env python3
"""Per-line emotion tags for an adapted *EVE The Lost One* script, and the choice of the reference clip per line.

1. `apply_labels(script, labels)` writes `emotion` (neutral/calm/happy/angry/surprised/sad/question/tense/
   sarcastic/whisper, see E:/filmcraft_JPN/lostone_out/emotion/TAXONOMY.md), `emotionIntensity` (1–3) and, for an
   inner voice, `emotionTone` into the lines to be synthesized (no voiceFile). No other field is touched; recorded
   lines are never touched.
2. `select_reference(speaker, label, intensity, text_len, bank)` picks a reference clip from a *bank*: a list of
   {"id", "speaker", "label", "intensity", "seconds", "wav", "text"}. Today the bank is built from
   voices/candidates.json (kinds single/joined/emotion) with `bank_from_candidates`, whose labels are re-derived
   from the context labels of the recorded lines (`labels_recorded.json`), because the punctuation labels of the
   candidates were wrong for several clips (kyo-E11..E13 are a desperate appeal, not anger). A bigger bank (the
   acoustic clusters) plugs in as a JSON list with the same keys (`--bank`).

    python lo_emotion_select.py --script lostone.ep01.fcscript.json --labels labels_synth.json \
        --out ep01.emo.json --report ep01.emo.tsv [--candidates candidates.json --recorded labels_recorded.json]

Standard library only; inputs treated as hostile (sizes, counts and values capped).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys

LABELS = ("neutral", "calm", "happy", "angry", "surprised", "sad", "question", "tense", "sarcastic", "whisper")
MAX_BYTES = 64 * 1024 * 1024
MAX_LINES = 200_000
MAX_BANK = 100_000
DEFAULT_CANDIDATES = "E:/filmcraft_JPN/lostone_out/voices/candidates.json"
DEFAULT_RECORDED = "E:/filmcraft_JPN/lostone_out/emotion/labels_recorded.json"

# the voice a script speaker is cloned from (narration is the scene's point-of-view character)
SPEAKER_VOICE = {"kyoko": "KYO", "桐野杏子": "KYO", "杏子": "KYO", "KYO": "KYO",
                 "snake": "KEN", "kenjo": "KEN", "見城": "KEN", "見城（スネーク）": "KEN", "SNAKE": "KEN", "KEN": "KEN"}
JP_LABEL = {"普通": "neutral", "静か": "calm", "喜び": "happy", "甘え": "happy", "怒り": "angry", "驚き": "surprised",
            "問い": "question", "動揺": "tense", "呆れ": "sarcastic", "": "neutral"}
TO_JP = {"neutral": "普通", "calm": "静か", "happy": "喜び", "angry": "怒り", "surprised": "驚き", "sad": "静か",
         "question": "問い", "tense": "動揺", "sarcastic": "呆れ", "whisper": "静か"}
# where to look when the bank has no clip of a label, in order (each step costs FALLBACK_COST)
FALLBACK = {
    "neutral": ("calm",),
    "calm": ("neutral", "sad"),
    "happy": ("neutral", "calm"),
    "angry": ("tense", "surprised", "neutral"),
    "surprised": ("tense", "question", "neutral"),
    "sad": ("calm", "whisper", "neutral"),
    "question": ("neutral", "calm"),
    "tense": ("surprised", "angry", "neutral"),
    "sarcastic": ("calm", "neutral"),
    "whisper": ("calm", "sad", "neutral"),
}
FALLBACK_COST = 2.0
INTENSITY_COST = 0.6
DURATION_COST = 0.08
RECOMMENDED_BONUS = 0.3
FLAG_COST = 1.5


def voice_of(speaker, pov: str | None = None) -> str | None:
    """KYO / KEN for a script speaker; narration takes the point-of-view character (`pov` kyoko/snake)."""
    if speaker in (None, "narrator"):
        return SPEAKER_VOICE.get(pov or "", None)
    return SPEAKER_VOICE.get(speaker) if isinstance(speaker, str) else None


def clamp_int(v, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


def target_seconds(text_len: int) -> float:
    """The reference length a line of `text_len` characters wants: 4–9 s (short clips clone short lines well)."""
    return max(4.0, min(9.0, 4.0 + max(0, text_len) / 10.0))


def bank_from_candidates(candidates: list, recorded: dict | None = None) -> list[dict]:
    """Reference bank from voices/candidates.json (KYO/KEN, kinds single/joined/emotion). The label of a clip is the
    context label of its recorded part(s) when every part has one and they agree (intensity = the highest),
    else the candidate's own label mapped from Japanese."""
    rec = recorded or {}
    out = []
    for c in candidates[:MAX_BANK] if isinstance(candidates, list) else []:
        if not isinstance(c, dict) or c.get("kind") not in ("single", "joined", "emotion"):
            continue
        spk = c.get("speaker_code")
        if spk not in ("KYO", "KEN") or not isinstance(c.get("id"), str) or not isinstance(c.get("wav"), str):
            continue
        parts = c.get("parts") if isinstance(c.get("parts"), list) else []
        labs = [rec.get(p.get("id")) for p in parts if isinstance(p, dict)]
        if labs and all(isinstance(x, dict) and x.get("label") in LABELS for x in labs) and len({x["label"] for x in labs}) == 1:
            label = labs[0]["label"]
            inten = max(clamp_int(x.get("intensity"), 1, 3, 1) for x in labs)
            src = "recorded"
        else:
            label = JP_LABEL.get(c.get("label") or "", "neutral")
            inten = 2 if label not in ("neutral", "calm") else 1
            src = "candidate"
        try:
            secs = float(c.get("seconds") or 0.0)
        except (TypeError, ValueError):
            secs = 0.0
        out.append({"id": c["id"], "speaker": spk, "label": label, "intensity": inten, "seconds": max(0.0, min(secs, 60.0)),
                    "wav": c["wav"], "text": c.get("refText") if isinstance(c.get("refText"), str) else "",
                    "recommended": bool(c.get("recommended")), "flagged": bool(c.get("flags")), "labelSource": src})
    return out


def select_reference(speaker, label: str, intensity: int, text_len: int, bank: list[dict], pov: str | None = None) -> dict | None:
    """The best clip of `bank` for a line: same voice; the label itself, else along FALLBACK; nearest intensity;
    a length near target_seconds(text_len); recommended clips slightly preferred, ASR-flagged ones avoided.
    Returns a copy of the clip with `cost`, `fallback` (the label actually used differs) and `wanted`."""
    voice = voice_of(speaker, pov)
    if voice is None or not isinstance(bank, list):
        return None
    label = label if label in LABELS else "neutral"
    intensity = clamp_int(intensity, 1, 3, 1)
    chain = (label,) + FALLBACK.get(label, ())
    rank = {lab: i for i, lab in enumerate(chain)}
    tgt = target_seconds(clamp_int(text_len, 0, 10_000, 0))
    best, best_key = None, None
    for r in bank[:MAX_BANK]:
        if not isinstance(r, dict) or r.get("speaker") != voice or r.get("label") not in rank:
            continue
        try:
            secs = float(r.get("seconds") or 0.0)
        except (TypeError, ValueError):
            continue
        cost = rank[r["label"]] * FALLBACK_COST
        cost += abs(clamp_int(r.get("intensity"), 1, 3, 1) - intensity) * INTENSITY_COST
        cost += abs(secs - tgt) * DURATION_COST
        cost -= RECOMMENDED_BONUS if r.get("recommended") else 0.0
        cost += FLAG_COST if r.get("flagged") else 0.0
        key = (round(cost, 6), str(r.get("id")))
        if best_key is None or key < best_key:
            best, best_key = r, key
    if best is None:
        return None
    out = dict(best)
    out.update({"cost": best_key[0], "fallback": best["label"] != label, "wanted": label})
    return out


def iter_lines(script: dict):
    n = 0
    for sc in script.get("scenes") if isinstance(script.get("scenes"), list) else []:
        for l in sc.get("lines") if isinstance(sc, dict) and isinstance(sc.get("lines"), list) else []:
            n += 1
            if n > MAX_LINES:
                return
            if isinstance(l, dict):
                yield sc, l


def apply_labels(script: dict, labels: dict, overwrite: bool = True) -> dict:
    """Write emotion / emotionIntensity (/ emotionTone) into the synthesized lines that have a label."""
    st = {"tagged": 0, "skipped_recorded": 0, "unlabelled": 0, "kept": 0}
    for _, l in iter_lines(script):
        if l.get("kind") == "direction" or not isinstance(l.get("text"), str):
            continue
        if l.get("voiceFile"):
            st["skipped_recorded"] += 1
            continue
        e = labels.get(l.get("id")) if isinstance(l.get("id"), str) else None
        if not isinstance(e, dict) or e.get("label") not in LABELS:
            st["unlabelled"] += 1
            continue
        if not overwrite and "emotion" in l:
            st["kept"] += 1
            continue
        l["emotion"] = e["label"]
        l["emotionIntensity"] = clamp_int(e.get("intensity"), 1, 3, 1)
        if e["label"] == "whisper" and e.get("tone") in LABELS:
            l["emotionTone"] = e["tone"]
        elif "emotionTone" in l:
            del l["emotionTone"]
        st["tagged"] += 1
    return st


def load_json(path: str):
    if not os.path.isfile(path) or os.path.getsize(path) > MAX_BYTES:
        raise ValueError(f"{path}: missing or too large")
    with io.open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--script", required=True)
    ap.add_argument("--labels", required=True, help="labels_synth.json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--report", help="TSV: id, speaker, emotion, intensity, source, reference, fallback, text")
    ap.add_argument("--candidates", default=DEFAULT_CANDIDATES)
    ap.add_argument("--recorded", default=DEFAULT_RECORDED)
    ap.add_argument("--bank", help="JSON list of reference clips (replaces the bank built from candidates)")
    ap.add_argument("--keep", action="store_true", help="keep an emotion already in a line")
    a = ap.parse_args(argv)
    try:
        script = load_json(a.script)
        labels = load_json(a.labels)
        labels = labels.get("lines", {}) if isinstance(labels, dict) else {}
        if a.bank:
            bank = load_json(a.bank)
        else:
            rec = load_json(a.recorded).get("lines", {}) if os.path.isfile(a.recorded) else {}
            bank = bank_from_candidates(load_json(a.candidates), rec) if os.path.isfile(a.candidates) else []
    except (OSError, ValueError, AttributeError) as e:
        print(f"cannot read input: {e}", file=sys.stderr)
        return 2
    if not isinstance(script, dict) or not isinstance(labels, dict) or not isinstance(bank, list):
        print("bad input", file=sys.stderr)
        return 2
    st = apply_labels(script, labels, overwrite=not a.keep)
    rows, refs, falls = [], {}, 0
    for sc, l in iter_lines(script):
        if "emotion" not in l or l.get("voiceFile"):
            continue
        pov = sc.get("pov") if isinstance(sc.get("pov"), str) else None
        r = select_reference(l.get("speaker"), l["emotion"], l.get("emotionIntensity", 1), len(l.get("text", "")), bank, pov)
        rid = r["id"] if r else ""
        refs[rid] = refs.get(rid, 0) + 1
        falls += 1 if r and r["fallback"] else 0
        e = labels.get(l.get("id"), {})
        rows.append((l.get("id"), l.get("speaker"), l["emotion"], l.get("emotionIntensity"), e.get("source", ""), rid,
                     "fallback" if r and r["fallback"] else "", l.get("text", "").replace("\t", " ")))
    with io.open(a.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(script, ensure_ascii=False, indent=1))
    if a.report:
        with io.open(a.report, "w", encoding="utf-8", newline="\n") as f:
            f.write("id\tspeaker\temotion\tintensity\tsource\treference\tfallback\ttext\n")
            for r in rows:
                f.write("\t".join("" if x is None else str(x) for x in r) + "\n")
    counts = {}
    for r in rows:
        counts[r[2]] = counts.get(r[2], 0) + 1
    print(json.dumps(dict(st, emotions=counts, references=refs, fallbacks=falls, out=a.out), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
