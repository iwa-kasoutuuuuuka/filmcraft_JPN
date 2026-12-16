#!/usr/bin/env python3
"""Listen back to the synthesized lines of an EVE v2 episode, write the misread words as ruby in a copy of the
script and synthesize only those lines again (step 5 of the v2 plan; docs/knowhow/tts.md 3.2 and 5,
docs/knowhow/tts-reading-candidates.md 5.2 and 7).

    python v2_recheck.py check  --ep 1 --round 1     # tts_readings check (CPU) -> check/ep01.json (round 2: ep01.r2.json)
    python v2_recheck.py fix    --ep 1 --round 1     # sift the report, write read_fix/eve2.ep01.fix.fcscript.json
    python v2_recheck.py synth  --ep 1               # v2_synth.py on the copy (only the lines whose key changed are made)
    python v2_recheck.py review --ep 1               # check/review_ep01.md: what a person must hear
    python v2_recheck.py run    --ep 1 [--rounds 2]  # all of it: check, fix, synth, check, fix, synth, check, review
    python v2_recheck.py run    --ep 3 --ep 4 --wait # several, each once its synthesis is done (tts/eve2.epNN.synth.json)

Folders (under --root, default E:/filmcraft_JPN/eve_out_v2): the scripts in read/ and the audio in tts/ are only
read. The copy goes to read_fix/eve2.epNN.fix.fcscript.json (its own name, so v2_synth writes tts/eve2.epNN.fix/
and tts/eve2.epNN.fix.synth.json beside the first run's files and adds to the shared cache tts/cache/: the lines
whose text did not change are found there and not made again). Reports go to check/.

What is written as a reading: a word both recognisers disagree on (tts_readings check), with
  - the confirmed reading of the dictionaries (dict/works/eve_burst.json over dict/common.json) when the word is
    in them ("辞書"), else the reading the analyser expects ("仮": a provisional reading, never put in the dictionary);
  - a word inside a longer run of kanji is written over the whole run (docs/knowhow/tts.md 3.4);
Not written, listed for a person: one-letter words, a word Whisper itself wrote (the recognisers' noise or a reading
the text does not show), digits the counter rule does not cover, words of check/asr_aliases.json heard in a known
mishearing. Every reading written is listed in the review (the expected reading itself may be wrong, 5.3).
Intonation is not measured here.
"""

from __future__ import annotations

import argparse
import copy
import io
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "tools", "readdict"))

import tts_readings as TR  # noqa: E402

ROOT = "E:/filmcraft_JPN/eve_out_v2"
DICT = "E:/filmcraft_JPN/dict"
MODELS = "E:/filmcraft_JPN/models"
WHISPER = f"{MODELS}/kotoba-whisper-v2.0-faster"
CTC = f"{MODELS}/japanese-hubert-base-phoneme-ctc-v4"
PY = os.path.join(REPO, "tools", "qwen3-tts", ".venv", "Scripts", "python.exe")
MAX_BYTES = 64 * 1024 * 1024
KANJI_RUN = re.compile(r"[一-鿿々〆ヶ]+")
DIGIT = re.compile(r"[0-9０-９]")
WORK = "eve_burst"


# ---------------------------------------------------------------- files

def ep_tag(ep: int) -> str:
    return f"eve2.ep{ep:02d}"


def paths(root: str, ep: int) -> dict:
    t = ep_tag(ep)
    return {"read": f"{root}/read/{t}.fcscript.json", "tts": f"{root}/tts/{t}", "synth": f"{root}/tts/{t}.synth.json",
            "fix": f"{root}/read_fix/{t}.fix.fcscript.json", "tts_fix": f"{root}/tts/{t}.fix",
            "synth_fix": f"{root}/tts/{t}.fix.synth.json", "check": f"{root}/check", "names": f"{root}/check/names_flat.json",
            "aliases": f"{root}/check/asr_aliases.json"}


def report_path(root: str, ep: int, rnd: int) -> str:
    return f"{root}/check/ep{ep:02d}.json" if rnd == 1 else f"{root}/check/ep{ep:02d}.r{rnd}.json"


def fixes_path(root: str, ep: int, rnd: int) -> str:
    return f"{root}/check/ep{ep:02d}.fix{rnd}.json"


def read_json(path: str, default=None):
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return default
        with io.open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


def lines_of(script) -> dict:
    out = {}
    for sc in (script.get("scenes") or []) if isinstance(script, dict) and isinstance(script.get("scenes"), list) else []:
        for ln in (sc.get("lines") or []) if isinstance(sc, dict) and isinstance(sc.get("lines"), list) else []:
            if isinstance(ln, dict) and isinstance(ln.get("id"), str):
                out[ln["id"]] = ln
    return out


def log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


# ---------------------------------------------------------------- dictionary

def dict_entries() -> list:
    """Confirmed entries, the work's over the common ones: [{surface, reading, context}]."""
    out = {}
    for name in ("common.json", f"works/{WORK}.json"):
        d = read_json(os.path.join(DICT, name), {})
        for e in (d.get("entries") or []) if isinstance(d, dict) else []:
            if isinstance(e, dict) and e.get("status") == "確定" and isinstance(e.get("surface"), str) and isinstance(e.get("reading"), str):
                out[(e["surface"], e.get("context") or "")] = e["reading"]
    return [{"surface": s, "reading": r, "context": c} for (s, c), r in out.items()]


def dict_reading(entries: list, word: str, base: str) -> str:
    """The confirmed reading of `word` in this line ("" when the dictionaries have none that fits)."""
    best = ""
    for e in entries:
        if e["surface"] != word:
            continue
        c = e["context"]
        if not c:
            best = best or e["reading"]
        elif c.startswith("前:") and (c[2:] + word) in base:
            return e["reading"]
        elif c.startswith("後:") and (word + c[2:]) in base:
            return e["reading"]
    return best


# ---------------------------------------------------------------- check (needs the venv)

def subset_script(script: dict, ids: set) -> dict:
    s = copy.deepcopy(script)
    for sc in s.get("scenes") or []:
        if isinstance(sc, dict) and isinstance(sc.get("lines"), list):
            sc["lines"] = [ln for ln in sc["lines"] if isinstance(ln, dict) and ln.get("id") in ids]
    return s


def cmd_check(a, ep: int, rnd: int) -> int:
    p = paths(a.root, ep)
    rep = report_path(a.root, ep, rnd)
    if rnd == 1:
        script, tts = p["read"], p["tts"]
    else:
        prev = read_json(fixes_path(a.root, ep, rnd - 1), {})
        ids = set((prev.get("lines") or {}).keys()) if isinstance(prev, dict) else set()
        if not ids:
            write_json(rep, {"version": 1, "lines": {}, "note": f"no line was changed in round {rnd - 1}"})
            log(f"{ep_tag(ep)} round {rnd}: nothing to check")
            return 0
        full = read_json(p["fix"])
        if not isinstance(full, dict):
            log(f"{ep_tag(ep)}: cannot read {p['fix']}")
            return 2
        script = f"{a.root}/check/ep{ep:02d}.r{rnd}.subset.fcscript.json"
        write_json(script, subset_script(full, ids))
        tts = p["tts_fix"]
    env = dict(os.environ, OMP_NUM_THREADS=str(a.threads), MKL_NUM_THREADS=str(a.threads), PYTHONIOENCODING="utf-8")
    cmd = [PY, os.path.join(HERE, "tts_readings.py"), "check", "--device", a.device, "--whisper", WHISPER, "--ctc", CTC,
           "--names", p["names"], "--script", script, "--tts-dir", tts, "--report", rep]
    t0 = time.time()
    log(f"{ep_tag(ep)} round {rnd}: check {script}")
    r = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        log(f"{ep_tag(ep)} check failed: {r.stderr[-2000:]}")
        return r.returncode or 1
    log(f"{ep_tag(ep)} round {rnd}: {r.stdout.strip()} in {time.time() - t0:.0f} s")
    note_time(a.root, ep, f"check{rnd}", time.time() - t0)
    return 0


def note_time(root: str, ep: int, what: str, secs: float) -> None:
    path = f"{root}/check/ep{ep:02d}.times.json"
    d = read_json(path, {})
    d = d if isinstance(d, dict) else {}
    d[what] = round(secs, 1)
    write_json(path, d)


# ---------------------------------------------------------------- fix

class Kana:
    """The analyser's reading of a short run of text (pyopenjtalk; only loaded when needed)."""

    def __init__(self):
        self.jt = None

    def __call__(self, text: str) -> str:
        if not text:
            return ""
        if self.jt is None:
            import pyopenjtalk  # noqa: WPS433
            self.jt = pyopenjtalk
        try:
            return TR.kata2hira("".join((w.get("read") or "") for w in self.jt.run_frontend(text)))
        except Exception:  # noqa: BLE001
            return ""


def outside_ruby(base: str, word: str) -> list[tuple[int, int]]:
    """Spans of `word` in `base` that are not inside an existing ruby."""
    spans, pos = [], 0
    for is_ruby, seg in TR.split_ruby(base):
        if not is_ruby:
            start = seg.find(word)
            while start >= 0:
                spans.append((pos + start, pos + start + len(word)))
                start = seg.find(word, start + 1)
        pos += len(seg)
    return spans


def kanji_run(base: str, a: int, b: int) -> tuple[int, int]:
    while a > 0 and KANJI_RUN.match(base[a - 1]) and base[a - 1] not in "》":
        a -= 1
    while b < len(base) and KANJI_RUN.match(base[b]):
        b += 1
    return a, b


def write_word(base: str, word: str, reading: str, kana: Kana) -> tuple[str, list]:
    """Every occurrence of `word` outside ruby as ｜…《…》, over the whole kanji run it sits in.
    Returns (new base, [(surface written, reading written)])."""
    done = []
    spans = outside_ruby(base, word)
    if not spans:
        return base, done
    marks = []
    for a, b in spans:
        ra, rb = kanji_run(base, a, b) if TR.KANJI.search(word) else (a, b)
        if (ra, rb) != (a, b):
            whole = kana(base[ra:rb])  # the run read as one word (様 after a noun is さま, not よう)
            if whole and reading in whole:
                r = whole
            else:
                r = kana(base[ra:a]) + reading + kana(base[b:rb])
                if (ra < a and not kana(base[ra:a])) or (rb > b and not kana(base[b:rb])):
                    continue
        else:
            r = reading
        if any(ra < mb and ma < rb for ma, mb, _ in marks):
            continue
        marks.append((ra, rb, r))
    out, pos = [], 0
    for ra, rb, r in sorted(marks):
        out.append(base[pos:ra])
        out.append(f"｜{base[ra:rb]}《{r}》")
        done.append((base[ra:rb], r))
        pos = rb
    out.append(base[pos:])
    return "".join(out), done


def heard_wrote(word: str, whisper: str) -> bool:
    return bool(word) and isinstance(whisper, str) and word in whisper


def flat_kana(s: str) -> str:
    return re.sub(r"[^ぁ-ゖ]", "", TR.kata2hira(s or ""))


def heard_ok(surface: str, reading: str, whisper: str, kana) -> bool:
    """After a reading was written, did Whisper hear the word? (The checker cannot say: the word is kana now.)
    True when Whisper wrote the word itself, or its reading is in the reading of what Whisper wrote."""
    if not isinstance(whisper, str) or not whisper:
        return False
    if surface and surface in whisper:
        return True
    r = flat_kana(reading)
    return bool(r) and (r in flat_kana(whisper) or r in flat_kana(kana(whisper)))


def flip_form(reading: str) -> str:
    """Hiragana <-> katakana: the text the synthesizer gets changes, so the line is made again (tts.md 5.6)."""
    return TR.hira2kata(reading) if re.search(r"[ぁ-ゖ]", reading) else TR.kata2hira(reading)


def aliased(word: str, whisper: str, aliases: dict) -> bool:
    forms = aliases.get(word) if isinstance(aliases, dict) else None
    forms = [forms] if isinstance(forms, str) else list(forms or [])
    heard = TR.kata2hira(whisper or "")
    return any(isinstance(f, str) and f and TR.kata2hira(f) in heard for f in forms[:50])


def cmd_fix(a, ep: int, rnd: int) -> int:
    p = paths(a.root, ep)
    rep = read_json(report_path(a.root, ep, rnd))
    if not isinstance(rep, dict):
        log(f"{ep_tag(ep)}: no report for round {rnd}")
        return 2
    src = p["read"] if rnd == 1 else p["fix"]
    script = read_json(src)
    if not isinstance(script, dict):
        log(f"{ep_tag(ep)}: cannot read {src}")
        return 2
    lines = lines_of(script)
    entries = dict_entries()
    aliases = read_json(p["aliases"], {})
    kana = Kana()
    changed, held, retried = {}, {}, {}
    n_words = n_dict = 0
    prev = read_json(fixes_path(a.root, ep, rnd - 1), {}) if rnd > 1 else {}
    for lid, c in ((prev.get("lines") or {}).items() if isinstance(prev, dict) else []):
        # the readings written last round: a word Whisper still did not hear is written in the other kana form,
        # so the synthesizer gets another text and makes the line again (one more draw)
        ln, r = lines.get(lid), (rep.get("lines") or {}).get(lid)
        if ln is None or not isinstance(r, dict) or not isinstance(ln.get("reading"), str):
            continue
        new = ln["reading"]
        for w in c.get("written") or []:
            surf, rr = w.get("surface"), w.get("reading")
            if w.get("source") == "規則" or not isinstance(surf, str) or not isinstance(rr, str):
                continue
            if heard_ok(surf, rr, r.get("whisper") or "", kana):
                continue
            old = f"｜{surf}《{rr}》"
            if old in new:
                new = new.replace(old, f"｜{surf}《{flip_form(rr)}》")
                retried.setdefault(lid, []).append({"word": w.get("word"), "surface": surf, "reading": flip_form(rr), "source": "再試行(かなの形を変えた)",
                                                    "before": rr, "whisper": r.get("whisper") or ""})
        if new != ln["reading"]:
            changed[lid] = {"text": ln.get("text"), "before": ln["reading"], "after": new, "written": list(retried.get(lid, []))}
            ln["reading"] = new
    for lid, r in (rep.get("lines") or {}).items():
        words = r.get("words") if isinstance(r, dict) and isinstance(r.get("words"), dict) else {}
        ln = lines.get(lid)
        if not words or ln is None:
            continue
        base = ln.get("reading") if isinstance(ln.get("reading"), str) and ln["reading"].strip() else ln.get("text")
        if not isinstance(base, str):
            continue
        new = base
        if any(DIGIT.search(w) for w in words):
            counted = TR.counter_ruby(new)
            if counted != new:
                new = counted
        written, kept = [], {}
        for w, exp in list(words.items())[:100]:
            if not isinstance(w, str) or not isinstance(exp, str):
                continue
            n_words += 1
            whisper = r.get("whisper") or ""
            if DIGIT.search(w):
                if new != base and not outside_ruby(new, w):
                    written.append({"word": w, "reading": "(助数詞の規則)", "source": "規則"})
                else:
                    kept[w] = {"expected": exp, "why": "数字(規則で読みを決められない)"}
                continue
            if aliased(w, whisper, aliases):
                kept[w] = {"expected": exp, "why": "認識器の既知の聞き違い"}
                continue
            dr = dict_reading(entries, w, TR.spoken_of(base))
            if len(w) < 2 and not dr:
                kept[w] = {"expected": exp, "why": "1字の語(文脈の読みを人が決める)"}
                continue
            if heard_wrote(w, whisper) and not dr:
                kept[w] = {"expected": exp, "why": "Whisper は語そのものを書いた(雑音か、同じ字の読み違い)"}
                continue
            alone = kana(w) if not dr else ""
            if not dr and alone and TR.kata2hira(alone) != TR.kata2hira(exp):
                kept[w] = {"expected": exp, "why": f"解析の読みが文中({exp})と単独({alone})で違う(期待の読みが誤りの疑い)"}
                continue
            reading = dr or exp
            nxt, done = write_word(new, w, reading, kana)
            if not done:
                kept[w] = {"expected": exp, "why": "ルビの外に語が見つからない(語の区切りのずれ)"}
                continue
            new = nxt
            if dr:
                n_dict += 1
            for surf, rr in done:
                written.append({"word": w, "surface": surf, "reading": rr, "source": "辞書" if dr else "仮",
                                "whisper": whisper, "perCtc": r.get("perCtc"), "perWhisper": r.get("perWhisper")})
        if kept:
            held[lid] = {"text": ln.get("text"), "spoken": TR.spoken_of(base), "whisper": r.get("whisper"), "words": kept,
                         "perCtc": r.get("perCtc"), "perWhisper": r.get("perWhisper")}
        if new != base and len(new) <= TR.MAX_TEXT:
            ln["reading"] = new
            first = changed.get(lid) or {}
            changed[lid] = {"text": ln.get("text"), "before": first.get("before", base), "after": new, "written": (first.get("written") or []) + written}
    write_json(p["fix"], script)
    write_json(fixes_path(a.root, ep, rnd), {"round": rnd, "source": src, "lines": changed, "held": held,
                                             "counts": {"flaggedLines": sum(1 for r in (rep.get("lines") or {}).values() if isinstance(r, dict) and r.get("words")),
                                                        "flaggedWords": n_words, "changedLines": len(changed), "fromDict": n_dict,
                                                        "heldWords": sum(len(h["words"]) for h in held.values()),
                                                        "retried": sum(len(v) for v in retried.values())}})
    log(f"{ep_tag(ep)} round {rnd}: flagged words {n_words}, lines changed {len(changed)} (dictionary {n_dict}), held {sum(len(h['words']) for h in held.values())}")
    return 0


# ---------------------------------------------------------------- synth

def cmd_synth(a, ep: int) -> int:
    p = paths(a.root, ep)
    if not os.path.isfile(p["fix"]):
        log(f"{ep_tag(ep)}: no copy to synthesize")
        return 2
    base = [PY, os.path.join(HERE, "v2_synth.py"), "--script", p["fix"], "--out", f"{a.root}/tts",
            "--siblings", f"{a.root}/read/*.fcscript.json"]
    dry = subprocess.run(base + ["--dry-run"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    todo = [ln for ln in dry.stdout.splitlines() if ln.rstrip().endswith(": to do")]
    want = set()
    for rnd in (1, 2, 3):
        f = read_json(fixes_path(a.root, ep, rnd), {})
        want |= set((f.get("lines") or {}).keys()) if isinstance(f, dict) else set()
    log(f"{ep_tag(ep)}: {len(todo)} lines to synthesize (lines changed so far {len(want)})")
    if len(todo) > max(10, 2 * len(want)):
        log(f"{ep_tag(ep)}: far more lines to make than were changed: the cache keys do not match, stopped")
        return 2
    if not todo:
        return 0
    t0 = time.time()
    r = subprocess.run(base + ["--wait-minutes", str(a.wait_minutes)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    with io.open(f"{a.root}/check/ep{ep:02d}.synth.log", "a", encoding="utf-8") as f:
        f.write(r.stdout[-200000:] + r.stderr[-20000:])
    log(f"{ep_tag(ep)}: synth exit {r.returncode} in {time.time() - t0:.0f} s; {r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr[-500:]}")
    note_time(a.root, ep, f"synth@{time.strftime('%H%M%S')}", time.time() - t0)
    return r.returncode


# ---------------------------------------------------------------- proper nouns (needs the venv)

def proper_nouns(script: dict, entries: list) -> dict:
    """{surface: {count, example}} of proper nouns in synthesized lines that no dictionary has."""
    import pyopenjtalk  # noqa: WPS433
    known = {e["surface"] for e in entries}
    out: dict = {}
    for lid, base in TR.spoken_lines(script):
        spoken = TR.spoken_of(base)
        for seg in TR.PUNCT.split(spoken):
            if not seg:
                continue
            try:
                ws = pyopenjtalk.run_frontend(seg)
            except Exception:  # noqa: BLE001
                continue
            for w in ws:
                s = w.get("string") or ""
                if w.get("pos_group1") == "固有名詞" and TR.KANJI.search(s) and s not in known:
                    o = out.setdefault(s, {"count": 0, "example": lid["id"], "reading": TR.kata2hira(w.get("read") or "")})
                    o["count"] += 1
    return out


# ---------------------------------------------------------------- review

def cmd_review(a, ep: int) -> int:
    p = paths(a.root, ep)
    reps = {r: read_json(report_path(a.root, ep, r)) for r in (1, 2, 3)}
    fixes = {r: read_json(fixes_path(a.root, ep, r)) for r in (1, 2)}
    fx = read_json(p["fix"]) or read_json(p["read"]) or {}
    entries = dict_entries()
    out = [f"# {ep_tag(ep)} 聞き直しの結果(人が聞く一覧)", "",
           f"作成 {time.strftime('%Y-%m-%d %H:%M')}。道具: tools/eve_burst/v2_recheck.py(tts_readings check、CPU)。"
           "音声: 1周目は tts/" + ep_tag(ep) + "/、直した行は tts/" + ep_tag(ep) + ".fix/。台本の写し: read_fix/" + ep_tag(ep) + ".fix.fcscript.json。",
           "聞き取りの道具は録音でも約1割の行を誤読と判定する。イントネーションは測っていない。", "", "## 周ごとの件数", "",
           "| 周 | 確かめた行 | 外れた行 | 外れた語 | 読みを書いた行 | うち辞書の読み | 書かずに残した語 |", "|---|---:|---:|---:|---:|---:|---:|"]
    for r in (1, 2, 3):
        rep = reps.get(r)
        if not isinstance(rep, dict):
            continue
        ls = rep.get("lines") or {}
        flagged = [x for x in ls.values() if isinstance(x, dict) and x.get("words")]
        c = (fixes.get(r) or {}).get("counts") or {}
        out.append(f"| {r} | {len(ls)} | {len(flagged)} | {sum(len(x['words']) for x in flagged)} | {c.get('changedLines', '—')} | {c.get('fromDict', '—')} | {c.get('heldWords', '—')} |")
    out += ["", "## 1. 自動で足した読み(全件。期待の読みが誤っていても確認を通るので、必ず見る)", "",
            "「仮」は辞書に無く、形態素解析の読みをそのまま書いたもの。「辞書」は確定した読み。「後の聞き取り」は合成し直したあとの Whisper。", "",
            "| 周 | 行 | 語 | 書いた読み | 出どころ | 前の聞き取り | 後の聞き取り | 後で聞こえたか | 字幕 |", "|---|---|---|---|---|---|---|---|---|"]
    n_auto = n_miss = 0
    kana = Kana()
    for r in (1, 2):
        f = fixes.get(r)
        for lid, c in ((f.get("lines") or {}).items() if isinstance(f, dict) else []):
            nxt = reps.get(r + 1)
            after = (((nxt.get("lines") or {}).get(lid) or {}).get("whisper") if isinstance(nxt, dict) else None) or "（未確認）"
            for w in c.get("written") or []:
                n_auto += 1
                ok = "—" if after == "（未確認）" or w.get("source") == "規則" else ("○" if heard_ok(w.get("surface") or "", w.get("reading") or "", after, kana) else "×")
                n_miss += ok == "×"
                out.append(f"| {r} | {lid} | {w.get('surface', w.get('word'))} | {w.get('reading')} | {w.get('source')} | {md(w.get('whisper', ''))} | {md(after)} | {ok} | {md(c.get('text'))} |")
    if not n_auto:
        out.append("| — | — | — | — | — | — | — | — | — |")
    out += ["", f"読みを書いて合成し直したあとも Whisper に語が聞こえなかったもの(×): {n_miss} 件。"
            "1周目の×は、2周目にかなの形(ひらがな⇔カタカナ)を変えて取り直した。2周目の×は残った誤読の疑いで、人が聞く。"
            "○でも、書いた読みそのものが文脈に合うかは確かめていない。"]
    out += ["", "## 2. 残った語・疑いの語(書かなかった語と、最後の聞き直しでまだ外れた語)", "",
            "| 行 | 語 | 期待の読み | 理由 | 聞き取り | 合成に渡した文 |", "|---|---|---|---|---|---|"]
    n_left = 0
    for r in (1, 2):
        f = fixes.get(r)
        for lid, h in ((f.get("held") or {}).items() if isinstance(f, dict) else []):
            for w, v in (h.get("words") or {}).items():
                n_left += 1
                out.append(f"| {lid} | {w} | {v.get('expected')} | {v.get('why')}(周{r}) | {md(h.get('whisper'))} | {md(h.get('spoken'))} |")
    rep3 = reps.get(3)
    for lid, x in ((rep3.get("lines") or {}).items() if isinstance(rep3, dict) else []):
        for w, e in (x.get("words") or {}).items():
            n_left += 1
            out.append(f"| {lid} | {w} | {e} | 2周のあとも外れた | {md(x.get('whisper'))} | {md(x.get('spoken'))} |")
    if not n_left:
        out.append("| — | — | — | — | — | — |")
    out += ["", "## 3. 片方の聞き取りだけが大きく外れた行(上位、誤り率 0.3 以上)", "",
            "| 行 | 音素の誤り率 | Whisper の誤り率 | 聞き取り | 合成に渡した文 |", "|---|---:|---:|---|---|"]
    rows = []
    for lid, x in ((reps.get(1) or {}).get("lines") or {}).items():
        if isinstance(x, dict) and not x.get("words") and max(x.get("perCtc") or 0, x.get("perWhisper") or 0) >= 0.3:
            rows.append((max(x.get("perCtc") or 0, x.get("perWhisper") or 0), lid, x))
    for _, lid, x in sorted(rows, key=lambda t: -t[0])[:15]:
        out.append(f"| {lid} | {x.get('perCtc')} | {x.get('perWhisper')} | {md(x.get('whisper'))} | {md(TR.spoken_of(x.get('spoken') or ''))} |")
    if not rows:
        out.append("| — | — | — | — | — |")
    out += ["", "## 4. 辞書に無い固有名詞(形態素解析が固有名詞とした漢字の語。読みは解析の推定)", "",
            "| 語 | 解析の読み | 行数 | 例の行 |", "|---|---|---:|---|"]
    try:
        pn = proper_nouns(fx, entries)
    except Exception as e:  # noqa: BLE001
        pn = {}
        out.append(f"| (取り出せなかった: {type(e).__name__}) | | | |")
    for s, v in sorted(pn.items(), key=lambda kv: -kv[1]["count"]):
        out.append(f"| {s} | {v['reading']} | {v['count']} | {v['example']} |")
    if not pn:
        out.append("| — | — | — | — |")
    t = read_json(f"{a.root}/check/ep{ep:02d}.times.json", {})
    if isinstance(t, dict) and t:
        out += ["", "## 所要時間(秒)", "", ", ".join(f"{k} {v}" for k, v in t.items())]
    path = f"{a.root}/check/review_ep{ep:02d}.md"
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
    log(f"{ep_tag(ep)}: review {path} (auto readings {n_auto}, left {n_left}, proper nouns {len(pn)})")
    return 0


def cmd_summary(a, eps) -> int:
    """One row per episode: round-1 flags, lines written, retried in round 2, still not heard, review written."""
    print("ep | r1 lines/words flagged | lines written | r2 new words | retried | r3 flagged | review")
    for ep in eps:
        f1 = read_json(fixes_path(a.root, ep, 1), {}) or {}
        f2 = read_json(fixes_path(a.root, ep, 2), {}) or {}
        r3 = read_json(report_path(a.root, ep, 3), {}) or {}
        c1, c2 = f1.get("counts") or {}, f2.get("counts") or {}
        n3 = sum(len(x.get("words") or {}) for x in (r3.get("lines") or {}).values() if isinstance(x, dict))
        rv = os.path.isfile(f"{a.root}/check/review_ep{ep:02d}.md") and bool(r3)
        print(f"{ep:02d} | {c1.get('flaggedLines', '-')}/{c1.get('flaggedWords', '-')} | {c1.get('changedLines', '-')} | "
              f"{c2.get('flaggedWords', '-')} | {c2.get('retried', '-')} | {n3 if r3 else '-'} | {'done' if rv else '-'}")
    return 0


def md(s) -> str:
    return str(s or "").replace("|", "｜").replace("\n", " ")[:160]


# ---------------------------------------------------------------- run

def synth_done(a, ep: int) -> bool:
    p = paths(a.root, ep)
    s = read_json(p["synth"], {})
    return isinstance(s, dict) and not s.get("dryRun") and os.path.abspath(str(s.get("script", ""))).lower() == os.path.abspath(p["read"]).lower()


def run_one(a, ep: int) -> int:
    t0 = time.time()
    have = isinstance(read_json(report_path(a.root, ep, 1)), dict)  # a first check already made is used again
    rc = (0 if have else cmd_check(a, ep, 1)) or (0 if have and os.path.isfile(fixes_path(a.root, ep, 1)) else cmd_fix(a, ep, 1))
    if rc:
        return rc
    if a.stop_after_fix1:
        cmd_review(a, ep)
        return 0
    for rnd in range(2, a.rounds + 1):
        rc = cmd_synth(a, ep) or cmd_check(a, ep, rnd) or cmd_fix(a, ep, rnd)
        if rc:
            return rc
    rc = cmd_synth(a, ep) or cmd_check(a, ep, a.rounds + 1)
    note_time(a.root, ep, "total", time.time() - t0)
    cmd_review(a, ep)
    return rc


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("check", "fix", "synth", "review", "run", "summary"))
    ap.add_argument("--ep", type=int, action="append", required=True)
    ap.add_argument("--round", type=int, default=1)
    ap.add_argument("--rounds", type=int, default=2, help="rounds of fixing (run)")
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--wait-minutes", type=float, default=600.0)
    ap.add_argument("--wait", action="store_true", help="run: wait for each episode's synthesis to be done")
    ap.add_argument("--stop-after-fix1", action="store_true", help="run: only the first check and fix (no GPU)")
    a = ap.parse_args(argv)
    a.rounds = max(1, min(a.rounds, 3))
    if a.cmd == "summary":
        return cmd_summary(a, [e for e in a.ep if 0 < e < 100])
    rc = 0
    for ep in a.ep:
        if not 0 < ep < 100:
            continue
        try:
            if a.cmd == "run":
                while a.wait and not synth_done(a, ep):
                    time.sleep(60)
                r = run_one(a, ep)
            elif a.cmd == "check":
                r = cmd_check(a, ep, a.round)
            elif a.cmd == "fix":
                r = cmd_fix(a, ep, a.round)
            elif a.cmd == "synth":
                r = cmd_synth(a, ep)
            else:
                r = cmd_review(a, ep)
        except Exception as e:  # noqa: BLE001  one episode must not end the others
            log(f"{ep_tag(ep)}: {type(e).__name__}: {e}")
            r = 1
        rc = rc or r
    return rc


if __name__ == "__main__":
    sys.exit(main())
