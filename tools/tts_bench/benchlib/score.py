"""Scoring one clip from what the recognisers heard, and summing clips up.

Input per clip: the suite line (expected reading in kana, key words), the analyser's record (what
kotoba-whisper and the phoneme CTC recogniser heard, acoustics) and the manifest record (timing).

* phoneme error rate (PER) per recogniser: edit distance between the expected phonemes and the heard
  ones over the expected length (after folding long vowels: ou → oo, ei → ee, silences dropped);
* a key word is **misread** only when BOTH recognisers miss part of its phonemes (one recogniser
  alone is wrong too often). Alternative readings (``alt`` of a word, ``readingAlt`` of a line) count
  as right;
* skipped tail (long lines): both recognisers hear less than half of the last 20 % of the phonemes.

Alignment and folding come from ``tools/eve_burst/tts_readings.py`` (imported, not copied).
Human recordings measured this way get about 10 % of lines falsely flagged: that is the noise floor.
"""

from __future__ import annotations

import math
import os
import re
import statistics
import sys

from . import kana

_TOOLS = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(_TOOLS, "eve_burst"))
from tts_readings import align_ok, norm_tokens  # noqa: E402

TAIL_FRACTION = 0.2
LONG_PHONEMES = 150  # lines at least this long get the skipped-tail check (and every "long" line)
CHARS = re.compile(r"[\s　、。，．,.!！?？…‥・「」『』（）()「」\-―~〜～]")


def finite(x, nd: int = 3):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, nd) if math.isfinite(x) else None


def _clean_tokens(v) -> list[str]:
    return [t for t in v if isinstance(t, str) and t][:20000] if isinstance(v, list) else []


def _word_phonemes(reading: str, words: list[dict]) -> tuple[list[str], list[set[int]]]:
    """Expected phonemes of `reading` and, per word, the indices of its phonemes."""
    ph, own, _ = kana.phonemes(reading)
    spans = kana.find_words(reading, [w.get("reading") or "" for w in words])
    sets = []
    for sp in spans:
        if sp is None:
            sets.append(set())
        else:
            sets.append({i for i, o in enumerate(own) if sp[0] <= o < sp[1]})
    return ph, sets


def _judge(reading: str, words: list[dict], heard_c: list[str], heard_w: list[str], tail_check: bool) -> dict:
    ph, wsets = _word_phonemes(reading, words)
    exp, idx = norm_tokens(ph, list(range(len(ph))))
    out = {"phonemes": len(exp)}
    bad = {}
    for name, heard in (("ctc", heard_c), ("whisper", heard_w)):
        got, _ = norm_tokens(heard)
        dist, ok = align_ok(exp, got)
        out["per_" + name] = dist / max(1, len(exp))
        out["heardRatio_" + name] = len(got) / max(1, len(exp))
        bad[name] = {idx[k] for k, good in enumerate(ok) if not good}
        if tail_check and exp:
            start = int(len(exp) * (1 - TAIL_FRACTION))
            tail = ok[start:]
            out["tailOk_" + name] = sum(tail) / max(1, len(tail))
    out["wordBad"] = [(bool(s & bad["ctc"]), bool(s & bad["whisper"])) if s else (False, False) for s in wsets]
    out["wordFound"] = [bool(s) for s in wsets]
    return out


def _replace_span(reading: str, word_reading: str, nth_words: list[dict], k: int, alt: str) -> str | None:
    spans = kana.find_words(reading, [w.get("reading") or "" for w in nth_words])
    sp = spans[k] if k < len(spans) else None
    if sp is None:
        return None
    return reading[:sp[0]] + alt + reading[sp[1]:]


def score_clip(line: dict, raw: dict | None, clip: dict | None) -> dict:
    """The scores of one clip. Never raises on bad input: problems end up in "status"/"error"."""
    clip = clip or {}
    out = {"key": clip.get("key"), "status": "ok"}
    if not clip.get("ok"):
        out.update({"status": "failed", "error": str(clip.get("error") or "not synthesised")[:500]})
        return out
    if not isinstance(raw, dict):
        out.update({"status": "unanalysed"})
        return out
    if raw.get("error"):
        out.update({"status": "error", "error": str(raw["error"])[:500]})
        return out
    seconds = finite(raw.get("seconds"))
    out.update({k: finite(raw.get(k), 2) for k in ("seconds", "peakDb", "rmsDb", "activeSeconds", "leadSilence", "tailSilence",
                                                    "f0Median", "rangeSemitones", "voicedSeconds", "lufs", "rmsAllDb", "speechSeconds",
                                                    "normGainDb", "normLufs")})
    sr = raw.get("sampleRate")
    out["sampleRate"] = sr if isinstance(sr, int) and 0 < sr < 1_000_000 else None
    cl = raw.get("clippedSamples")
    out["clippedSamples"] = cl if isinstance(cl, int) and cl >= 0 else None
    out["normLimited"] = bool(raw.get("normLimited")) if "normLimited" in raw else None
    out["norm"] = raw.get("norm") if isinstance(raw.get("norm"), str) else None
    if raw.get("silent") or not seconds:
        out["status"] = "silent"
        return out
    reading = line.get("reading") or ""
    words = list(line.get("words") or [])
    if line.get("readingSource") == "parser":
        reading = raw.get("expectedKana") if isinstance(raw.get("expectedKana"), str) else ""
        wr = raw.get("expectedWords") if isinstance(raw.get("expectedWords"), dict) else {}
        words = [{"surface": w["surface"], "reading": wr.get(w["surface"], "") if isinstance(wr.get(w["surface"]), str) else "", "alt": []} for w in words]
        out["readingSource"] = "parser"
    exp_ph, _, exp_bad = kana.phonemes(reading)
    if not exp_ph or (exp_bad and out.get("readingSource") != "parser"):
        out.update({"status": "noreading", "error": "no usable expected reading (empty, or not kana)"})
        return out
    heard_c, heard_w = _clean_tokens(raw.get("ctcPh")), _clean_tokens(raw.get("whisperPh"))
    tail_check = line.get("category") == "long" or len(kana.phonemes(reading)[0]) >= LONG_PHONEMES
    cands = [reading] + [r for r in (line.get("readingAlt") or []) if isinstance(r, str) and kana.phonemes(r)[0]]
    best = None
    for r in cands:
        j = _judge(r, words, heard_c, heard_w, tail_check)
        j["reading"] = r
        if best is None or j["per_ctc"] + j["per_whisper"] < best["per_ctc"] + best["per_whisper"]:
            best = j
    flagged = []
    checked = 0
    for k, w in enumerate(words):
        if not best["wordFound"][k]:
            continue
        checked += 1
        c_bad, w_bad = best["wordBad"][k]
        if not (c_bad and w_bad):
            continue
        rescued = False
        for alt in w.get("alt") or []:
            variant = _replace_span(best["reading"], w["reading"], words, k, alt)
            if variant is None:
                continue
            alt_words = [dict(x) for x in words]
            alt_words[k]["reading"] = alt
            j = _judge(variant, alt_words, heard_c, heard_w, False)
            if j["wordFound"][k] and not all(j["wordBad"][k]):
                rescued = True
                break
        if not rescued:
            flagged.append({"surface": w["surface"], "reading": w["reading"]})
    morae = kana.morae(best["reading"])
    # speaking time without the silence before and after (pauses inside the line count as speaking time);
    # older analyses without speechSeconds fall back to the active (voiced-energy) frames
    active = finite(raw.get("speechSeconds")) or finite(raw.get("activeSeconds")) or 0
    chars = len(CHARS.sub("", line.get("text") or ""))
    el = finite(clip.get("elapsed"))
    out.update({
        "perCtc": finite(best["per_ctc"]), "perWhisper": finite(best["per_whisper"]),
        "per": finite((best["per_ctc"] + best["per_whisper"]) / 2),
        "heardRatioCtc": finite(best["heardRatio_ctc"]), "heardRatioWhisper": finite(best["heardRatio_whisper"]),
        "wordsChecked": checked, "misreadWords": flagged, "misread": bool(flagged),
        "moraePerSec": finite(morae / active, 2) if active > 0 else None,
        "phonemesPerSec": finite(best["phonemes"] / active, 2) if active > 0 else None,
        "secondsPerChar": finite(seconds / chars, 3) if chars else None,
        "rtf": finite(el / seconds, 3) if el is not None and seconds else None,
        "elapsed": el, "whisper": str(raw.get("whisper") or "")[:2000], "ctc": " ".join(heard_c)[:4000],
        "usedReading": best["reading"] if best["reading"] != reading else None,
    })
    if tail_check:
        tc, tw = best.get("tailOk_ctc"), best.get("tailOk_whisper")
        out["tailOkCtc"], out["tailOkWhisper"] = finite(tc), finite(tw)
        out["skippedTail"] = bool(tc is not None and tw is not None and tc < 0.5 and tw < 0.5)
    return out


# ---------------------------------------------------------------- summing up

def _med(v):
    v = [x for x in v if isinstance(x, (int, float)) and math.isfinite(x)]
    return round(statistics.median(v), 3) if v else None


def _mean(v):
    v = [x for x in v if isinstance(x, (int, float)) and math.isfinite(x)]
    return round(sum(v) / len(v), 4) if v else None


def summarize(rows: list[dict]) -> dict:
    """rows: clip score dicts (with "line" and "seed"). The numbers of one group."""
    ok = [r for r in rows if r.get("status") == "ok"]
    words = sum(r.get("wordsChecked") or 0 for r in ok)
    bad_words = sum(len(r.get("misreadWords") or []) for r in ok)
    by_line: dict[str, set] = {}
    for r in ok:
        by_line.setdefault(r.get("line"), set()).add(bool(r.get("misread")))
    tails = [r for r in ok if "skippedTail" in r]
    return {
        "clips": len(rows), "ok": len(ok),
        "failed": sum(1 for r in rows if r.get("status") in ("failed", "error")),
        "silent": sum(1 for r in rows if r.get("status") == "silent"),
        "unanalysed": sum(1 for r in rows if r.get("status") in ("unanalysed", "noreading")),
        "perCtc": _mean([r.get("perCtc") for r in ok]), "perWhisper": _mean([r.get("perWhisper") for r in ok]),
        "misreadClips": sum(1 for r in ok if r.get("misread")),
        "misreadClipRate": round(sum(1 for r in ok if r.get("misread")) / len(ok), 4) if ok else None,
        "wordsChecked": words, "misreadWords": bad_words,
        "misreadWordRate": round(bad_words / words, 4) if words else None,
        "unstableLines": sum(1 for s in by_line.values() if len(s) > 1),
        "rangeSemitones": _med([r.get("rangeSemitones") for r in ok]), "f0Median": _med([r.get("f0Median") for r in ok]),
        "rmsDb": _med([r.get("rmsDb") for r in ok]), "peakDb": _med([r.get("peakDb") for r in ok]),
        "peakMaxDb": max([r["peakDb"] for r in ok if isinstance(r.get("peakDb"), (int, float))], default=None),
        "lufs": _med([r.get("lufs") for r in ok]),
        "clippedSamples": sum(r.get("clippedSamples") or 0 for r in ok),
        "clippedClips": sum(1 for r in ok if (r.get("clippedSamples") or 0) > 0),
        "leadSilence": _med([r.get("leadSilence") for r in ok]), "tailSilence": _med([r.get("tailSilence") for r in ok]),
        "seconds": _med([r.get("seconds") for r in ok]),
        "sampleRates": sorted({r["sampleRate"] for r in rows if isinstance(r.get("sampleRate"), int)}),
        "normLimited": sum(1 for r in ok if r.get("normLimited")),
        "moraePerSec": _med([r.get("moraePerSec") for r in ok]), "phonemesPerSec": _med([r.get("phonemesPerSec") for r in ok]),
        "secondsPerChar": _med([r.get("secondsPerChar") for r in ok]), "rtf": _med([r.get("rtf") for r in ok]),
        "skippedTail": sum(1 for r in tails if r.get("skippedTail")), "tailChecked": len(tails),
    }
