#!/usr/bin/env python3
"""Voices of an EVE The Lost One script for the Style-Bert-VITS2 model (personal study): the voices stage of
lo_series_run.py when its config has `sbv2.enabled`.

1. Emotion tags from labels_synth.json into the lines to synthesize (lo_emotion_select.apply_labels: `emotion`,
   `emotionIntensity`, `emotionTone`; recorded lines and every other field untouched; lines without a label stay
   untagged and are spoken Neutral).
2. Every speaker of a line to synthesize gets `voice: {"speaker": CODE}` (the model's voice code). Narration
   (`narrator`, `narrator_<pov>`) takes the code of the scene's point-of-view character. Recorded lines are never
   synthesized, so their speakers need no code.
3. Every line to synthesize gets `instruct` = "sbv2:style=<CODE>_<Style>;w=<weight>;split=<n>;centre=<c>": the
   style from the line's emotion through lo_train_data.STYLE_MAP (KYO / KEN; every other voice Neutral; a style the
   model lacks -> Neutral), the weight from `strength` ({emotion: weight, "default": w}; Neutral styles weight 1),
   moved by `intensity_step` per intensity step away from 2 and held to [min, max]. FilmCraft hashes `instruct`
   and the voice's `speaker` into its synthesis cache key, so a changed style or weight redoes only that line.

    python lo_sbv2_voice_plan.py --script IN --out OUT --labels labels_synth.json --model-config config.json \
        --codes '{"kyoko": "KYO", ...}' --narrators '{"narrator": "kyoko"}' --strength '{"default": 4}' \
        [--split 0] [--centre speaker] [--intensity-step 0.5] [--min 3] [--max 5] [--report REPORT.json]

Prints one JSON line (counts; `missing`: speakers of lines to synthesize without a code -> exit 3).
Standard library only; inputs treated as hostile.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
sys.dont_write_bytecode = True

import lo_emotion_select as ES  # noqa: E402

MAX_BYTES = 64 * 1024 * 1024
MAX_LINES = 200_000
# lo_train_data.STYLE_MAP is the truth; this copy is used only when that module cannot be imported
STYLE_MAP_FALLBACK = {
    "KYO": {"tense": "Tense", "angry": "Tense", "surprised": "Surprised", "sad": "Sad", "whisper": "Whisper", "question": "Question"},
    "KEN": {"happy": "Happy", "tense": "Tense", "angry": "Tense", "surprised": "Surprised", "sad": "Sad", "whisper": "Whisper",
            "question": "Question"},
}


def style_map() -> dict:
    try:
        import lo_train_data as TD  # noqa: WPS433

        return TD.STYLE_MAP
    except Exception:  # noqa: BLE001
        return STYLE_MAP_FALLBACK


def load_json(path: str):
    if not os.path.isfile(path) or os.path.getsize(path) > MAX_BYTES:
        raise ValueError(f"{path}: missing or too large")
    with io.open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def to_synthesize(l: dict) -> bool:
    """A line FilmCraft would synthesize: spoken, not a direction, text with something to say, no recording."""
    if not isinstance(l, dict) or l.get("kind") == "direction" or l.get("spoken") is False or l.get("voiceFile"):
        return False
    t = l.get("text")
    return isinstance(t, str) and bool(t.strip())


def narration(sp) -> bool:
    return isinstance(sp, str) and (sp == "narrator" or sp.startswith("narrator_"))


def code_for(sp, pov, codes: dict, narrators: dict):
    """The model voice code of a line's speaker (narration: the point of view's)."""
    if narration(sp):
        who = narrators.get(sp) or pov
        return codes.get(who) if isinstance(who, str) else None
    return codes.get(sp) if isinstance(sp, str) else None


def weight_for(emotion: str, intensity, strength: dict, step: float, lo: float, hi: float) -> float:
    try:
        base = float(strength.get(emotion, strength.get("default", 4.0)))
    except (TypeError, ValueError):
        base = 4.0
    i = ES.clamp_int(intensity, 1, 3, 2)
    w = base + step * (i - 2)
    return round(max(lo, min(hi, w)), 2)


def plan_line(l: dict, code: str, styles: set, smap: dict, strength: dict, step: float, lo: float, hi: float) -> tuple[str, float]:
    emo = l.get("emotion") if l.get("emotion") in ES.LABELS else "neutral"
    st = (smap.get(code) or {}).get(emo) or "Neutral"
    name = f"{code}_{st}"
    if st == "Neutral" or name not in styles:
        return f"{code}_Neutral", 1.0
    return name, weight_for(emo, l.get("emotionIntensity"), strength, step, lo, hi)


def instruct(style: str, w: float, split: int, centre: str) -> str:
    return f"sbv2:style={style};w={w:g};split={int(split)};centre={centre}"


def apply(script: dict, labels: dict, styles: set, codes: dict, narrators: dict, strength: dict, split: int = 0,
          centre: str = "speaker", step: float = 0.5, lo: float = 3.0, hi: float = 5.0) -> dict:
    st = ES.apply_labels(script, labels)
    smap = style_map()
    used, missing, per_style, n = {}, {}, {}, 0
    for sc in script.get("scenes") if isinstance(script.get("scenes"), list) else []:
        if not isinstance(sc, dict):
            continue
        pov = sc.get("pov") if isinstance(sc.get("pov"), str) else None
        for l in sc.get("lines") if isinstance(sc.get("lines"), list) else []:
            n += 1
            if n > MAX_LINES:
                break
            if not to_synthesize(l):
                continue
            sp = l.get("speaker")
            code = code_for(sp, pov, codes, narrators)
            if not code or f"{code}_Neutral" not in styles:
                missing[str(sp)] = missing.get(str(sp), 0) + 1
                continue
            key = sp if not narration(sp) else sp
            if key in used and used[key] != code:
                # one narrator speaker in scenes of two points of view: the narrator stage splits it; refuse to guess
                missing[f"{sp} (two points of view: {used[key]}, {code})"] = 1
                continue
            used[key] = code
            style, w = plan_line(l, code, styles, smap, strength, step, lo, hi)
            l["instruct"] = instruct(style, w, split, centre)
            k = f"{style}@{w:g}"
            per_style[k] = per_style.get(k, 0) + 1
    chars = script.get("characters")
    if not isinstance(chars, dict):
        chars = script["characters"] = {}
    for sp, code in used.items():
        c = chars.get(sp)
        if not isinstance(c, dict):
            c = chars[sp] = {"name": sp}
        c["voice"] = {"speaker": code}
    return {"labels": st, "voices": used, "styles": dict(sorted(per_style.items())), "missing": missing,
            "lines": sum(per_style.values())}


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--script", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--labels", required=True)
    ap.add_argument("--model-config", required=True, help="the model's config.json (its style2id)")
    ap.add_argument("--codes", required=True, help="JSON {script speaker: voice code}")
    ap.add_argument("--narrators", default="{}", help="JSON {narrator speaker: point-of-view speaker}")
    ap.add_argument("--strength", default='{"default": 4}')
    ap.add_argument("--split", type=int, default=0)
    ap.add_argument("--centre", choices=["speaker", "engine"], default="speaker")
    ap.add_argument("--intensity-step", type=float, default=0.5)
    ap.add_argument("--min", type=float, default=3.0)
    ap.add_argument("--max", type=float, default=5.0)
    ap.add_argument("--report")
    a = ap.parse_args(argv)
    try:
        script = load_json(a.script)
        labels = load_json(a.labels)
        labels = labels.get("lines", {}) if isinstance(labels, dict) else {}
        cfg = load_json(a.model_config)
        styles = set((cfg.get("data") or {}).get("style2id") or {})
        codes, narrators, strength = json.loads(a.codes), json.loads(a.narrators), json.loads(a.strength)
    except (OSError, ValueError, AttributeError) as e:
        print(json.dumps({"error": f"cannot read input: {e}"}))
        return 2
    if not all(isinstance(x, dict) for x in (script, labels, codes, narrators, strength)):
        print(json.dumps({"error": "bad input"}))
        return 2
    rep = apply(script, labels, styles, codes, narrators, strength, max(0, min(10_000, a.split)), a.centre,
                max(0.0, min(5.0, a.intensity_step)), max(0.0, min(10.0, a.min)), max(0.0, min(10.0, a.max)))
    with io.open(a.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(script, ensure_ascii=False, indent=1))
    if a.report:
        with io.open(a.report, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rep, ensure_ascii=False, indent=1))
    print(json.dumps(rep, ensure_ascii=False))
    return 3 if rep["missing"] else 0


if __name__ == "__main__":
    sys.exit(main())
