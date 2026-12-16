#!/usr/bin/env python3
"""Readings dictionary for the synthesized lines of "EVE The Lost One", settled *before* synthesis.

Same schema and the same trust rules as ``tools/eve_ng/readings_ng.py`` (whose functions it reuses), but it works on
the game's line table directly (01_シナリオ/全台詞.tsv), because the scripts do not exist yet:

1. words: a hand-written seed (names, places, organisations, terms, letters; ``sure`` false = a guess), the
   OpenJTalk dictionary's proper nouns and rare-kanji words in the lines without a recording, runs of capital letters;
2. numbers with their counter (３日, 二ヶ月, １９９５年): one fixed reading for the whole word, counter included
   (docs/knowhow/text-to-video.md 6.4); a number whose reading depends on the sentence (一日, 十分, 一時) is ``低``;
3. words the dictionary reads more than one way across the lines (homographs) and the known context words:
   listed with example lines for a person, never given a reading here;
4. evidence: the recorded lines that contain a word are run through the CPU recogniser (../eve_ng/asr_cpu.py:
   HuBERT phoneme CTC + Whisper); the word is cut out by the text around it and compared with the candidates
   (readings_ng.judge_clip / resolve). Names first, then terms, then the rest, up to ``--max-clips``.

    python lo_readings.py build --root DATA --seed seed_lo.json --out OUT/readings [--max-clips 300] [--no-asr]

Writes readings_lo.json, review.md (what a person must decide) and asr_aliases.json (names the recogniser writes in
another way although the actor says them as the dictionary does). Everything holds the game's words and goes to --out,
never into the repository. Input is treated as hostile (sizes capped, bad rows skipped).
"""

from __future__ import annotations

import argparse
import collections
import difflib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import unicodedata
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "eve_ng"))
sys.path.insert(0, os.path.join(HERE, "..", "eve_burst"))
sys.dont_write_bytecode = True
import lo_voices as LV  # noqa: E402
import readings_ng as RN  # noqa: E402
import tts_readings as TR  # noqa: E402

MAX_LINE = 400
KANJI = RN.HAS_KANJI
LATIN = re.compile(r"[Ａ-Ｚａ-ｚA-Za-z]{2,}(?:[ 　][Ａ-Ｚａ-ｚA-Za-z]{2,})?")
KNUM = "〇一二三四五六七八九十百千万"
DIG = "0-9０-９"
COUNTERS = ["ヶ月", "か月", "カ月", "ヵ月", "週間", "時間", "年間", "日間", "分間", "秒間", "年前", "年後", "人", "日", "時", "分",
            "秒", "年", "歳", "才", "階", "回", "本", "個", "件", "枚", "台", "度", "杯", "番", "号", "月", "倍", "円", "％", "%",
            "代", "名", "発", "冊", "匹", "週"]
NUMWORD = re.compile(rf"(?<![{KNUM}{DIG}一-鿿々])(?P<n>[{DIG}]+|[{KNUM}]+)(?P<c>{'|'.join(map(re.escape, COUNTERS))})")
SMALL_K = {"〇": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
# everyday words that start with a kanji numeral and a counter-like kanji: vocabulary, not counted numbers
VOCAB = set("一度 一番 一回 一人 一本 一応 一緒 一生 一歩 一言 一気 一瞬 一部 一刻 一見 一晩 一般 一斉 一発 一着 一泊 一文 一因 一切 一身 "
            "一理 一式 一点 一体 一件 一帯 一面 一念 一個 一名 一台 一枚 一杯 二度 二人 一日 十分 一時 二手 十字 百戦 百面 万能 万年 "
            "三角 四苦 八苦 十代 三世".split())
VOCAB_COUNTED = {"一人": ("ひとり", "中"), "二人": ("ふたり", "中"), "一度": ("いちど", "中"), "二度": ("にど", "中"),
                 "一日": ("", "低"), "十分": ("", "低"), "一時": ("", "低"), "一回": ("いっかい", "中"), "一本": ("いっぽん", "中"),
                 "一個": ("いっこ", "中"), "一枚": ("いちまい", "中"), "一台": ("いちだい", "中"), "一杯": ("", "低"),
                 "一件": ("いっけん", "中"), "一名": ("いちめい", "中")}
AMBIG_NUM = {("1", "日"): "いちにち / ついたち", ("10", "分"): "じゅっぷん / じゅうぶん", ("1", "時"): "いちじ / いっとき",
             ("1", "杯"): "いっぱい(1杯 / 精一杯)"}


def warn(m):
    print(m, file=sys.stderr)


# ---------------------------------------------------------------------------------------------------- numbers
def kanji_value(s):
    """A kanji numeral (〇一二…十百千万) as an int, -1 if it is not one."""
    if not s:
        return -1
    if all(c in SMALL_K for c in s) and len(s) > 1:
        return int("".join(str(SMALL_K[c]) for c in s))
    total, cur, sec = 0, 0, 0
    for c in s:
        if c in SMALL_K:
            cur = SMALL_K[c]
        elif c in "十百千":
            sec += (cur or 1) * {"十": 10, "百": 100, "千": 1000}[c]
            cur = 0
        elif c == "万":
            total += (sec + cur or 1) * 10000
            sec, cur = 0, 0
        else:
            return -1
    return total + sec + cur


def value_of(s):
    v = TR.digits_value(s) if re.match(rf"^[{DIG}]+$", s) else kanji_value(s)
    return v


def number_full(n):
    return RN.int_kana(n) if n > 0 else ("ぜろ" if n == 0 else "")


def year_kana(n):
    """1995 → せんきゅうひゃくきゅうじゅうご (int_kana handles it)."""
    return RN.int_kana(n)


def counter_full(n, c):
    """The whole reading of number + counter (always one; "" when not settled by rule)."""
    if n < 0:
        return ""
    if c in ("ヶ月", "か月", "カ月", "ヵ月"):
        last = n % 10
        if n == 10:
            return "じゅっかげつ"
        head = number_full(n - last) if n >= 10 else ""
        tail = {1: "いっ", 6: "ろっ", 8: "はっ"}.get(last, TR.ONES[last] if last else "")
        return (head + tail + "かげつ") if (head or tail) else ""
    if c == "月":
        return TR.MONTHS.get(n, "")
    if c in ("人", "日", "時"):
        r = TR.counted_reading(n, c, dated=False)
        if r:
            return r
        if c == "人" and n > 2:
            return number_full(n) + "にん"
        if c == "日" and n > 31:
            return number_full(n) + "にち"
        if c == "時" and 0 <= n <= 24:
            return number_full(n) + "じ" if n else "れいじ"
        return ""
    if c == "年" and n >= 1000:
        return year_kana(n) + "ねん"
    if c in ("分", "年", "階", "回", "本", "個", "歳", "杯", "発", "冊", "匹", "級"):
        r = RN.counter_reading(n, c)
        if r:
            return r
        if c == "歳" and n == 20:
            return "はたち"
        base = {"分": "ふん", "年": "ねん", "階": "かい", "回": "かい", "本": "ほん", "個": "こ", "歳": "さい", "杯": "はい",
                "発": "はつ", "冊": "さつ", "匹": "ひき", "級": "きゅう"}[c]
        return number_full(n) + base
    simple = {"秒": "びょう", "才": "さい", "件": "けん", "枚": "まい", "台": "だい", "度": "ど", "番": "ばん", "号": "ごう",
              "倍": "ばい", "円": "えん", "％": "ぱーせんと", "%": "ぱーせんと", "代": "だい", "名": "めい", "週": "しゅう",
              "週間": "しゅうかん", "時間": "じかん", "年間": "ねんかん", "日間": "にちかん", "分間": "ふんかん", "秒間": "びょうかん"}
    if c in ("年前", "年後"):
        y = counter_full(n, "年")
        return y + ("まえ" if c == "年前" else "ご") if y else ""
    if c in simple:
        head = number_full(n)
        if c == "件" and n % 10 in (1, 6, 8) and n < 100:
            head = (number_full(n - n % 10) if n >= 10 else "") + {1: "いっ", 6: "ろっ", 8: "はっ"}[n % 10]
        if c == "週間" and n % 10 in (1, 8) and n < 100:
            head = (number_full(n - n % 10) if n >= 10 else "") + {1: "いっ", 8: "はっ"}[n % 10]
        if c in ("日間",):
            d = TR.counted_reading(n, "日", dated=True)
            return d + "かん" if d else head + "にちかん"
        return head + simple[c] if head else ""
    return ""


def number_words(lines):
    """{surface: {"reading", "confidence", "lines", "examples", "note"}} of every number + counter in the lines."""
    out = {}
    for ln in lines:
        t = ln["text"]
        for m in NUMWORD.finditer(t):
            s = m.group(0)
            n_s, c = m.group("n"), m.group("c")
            if re.match(rf"^[{KNUM}]+$", n_s) and s in VOCAB and s not in VOCAB_COUNTED:
                continue
            e = out.setdefault(s, {"lines": 0, "synth": 0, "examples": []})
            e["lines"] += 1
            e["synth"] += 0 if ln["voiced"] else 1
            if len(e["examples"]) < 3:
                e["examples"].append(context(t, s))
    res = {}
    for s, e in out.items():
        m = NUMWORD.fullmatch(s)
        if not m:
            continue
        n = value_of(m.group("n"))
        c = m.group("c")
        if s in VOCAB_COUNTED:
            r, conf = VOCAB_COUNTED[s]
        else:
            r, conf = counter_full(n, c), "中"
        note = ""
        key = (str(n), c)
        if key in AMBIG_NUM:
            r, conf, note = "", "低", AMBIG_NUM[key]
        if c == "日" and n == 1 and s not in VOCAB_COUNTED:
            conf = "低"
        if not r and conf != "低":
            conf, note = "低", note or "規則で決められない"
        res[s] = {"reading": r, "confidence": conf, "note": note, **e}
    return res


def n_s_is_kanji(s):
    return bool(re.match(rf"^[{KNUM}]+$", s))


def context(text, word, width=22):
    i = text.find(word)
    if i < 0:
        return text[: width * 2]
    return ("…" if i > width else "") + text[max(0, i - width): i + len(word) + width] + ("…" if i + len(word) + width < len(text) else "")


# ---------------------------------------------------------------------------------------------------- lines and tokens
def load_lines(root):
    d = LV.Data(root)
    lines = []
    for r in d.rows:
        t = unicodedata.normalize("NFC", r.get("台詞", "").strip())[:MAX_LINE]
        if not t:
            continue
        vs = [(n, st) for n, st in d.voices_of(r) if d.code_of(n)]
        wav = d.wavs.get(vs[0][1]) if len(vs) == 1 and vs[0][1] else None
        lines.append({"id": r.get("通し番号", ""), "text": t, "voiced": bool(vs), "wav": wav, "speaker": d.speaker_of(r),
                      "multi": bool(vs and vs[0][1].upper() in d.multi)})
    return d, lines


def run_tokens(texts, work, python):
    os.makedirs(work, exist_ok=True)
    inp, outp = os.path.join(work, "tokens_in.json"), os.path.join(work, "tokens.jsonl")
    key = json.dumps(texts, ensure_ascii=False)
    stamp = os.path.join(work, "tokens.key")
    old = io.open(stamp, encoding="utf-8").read() if os.path.isfile(stamp) else ""
    if old != hashlib.sha256(key.encode("utf-8")).hexdigest() or not os.path.isfile(outp):
        with io.open(inp, "w", encoding="utf-8") as f:
            f.write(key)
        if os.path.isfile(outp):
            os.remove(outp)
        rc = subprocess.call([python, "-X", "utf8", os.path.join(HERE, "..", "eve_ng", "asr_cpu.py"), "--tokens", inp, "--out", outp],
                             env=dict(os.environ, CUDA_VISIBLE_DEVICES="", PYTHONUTF8="1"))
        if rc != 0:
            raise ValueError(f"asr_cpu.py --tokens exited with {rc}")
        with io.open(stamp, "w", encoding="utf-8") as f:
            f.write(hashlib.sha256(key.encode("utf-8")).hexdigest())
    return {k: v.get("tokens") for k, v in RN.read_results(outp).items() if isinstance(v.get("tokens"), list)}


def ojt_reading(tokens):
    rd = "".join(RN.clean_reading(t[1]) for t in tokens if isinstance(t, list) and len(t) == 3)
    return RN.clean_reading(rd)


# ---------------------------------------------------------------------------------------------------- build
def build(a):
    d, lines = load_lines(a.root)
    seed = {}
    if a.seed:
        js, err = RN.load_json(a.seed)
        if err:
            warn(f"{a.seed}: {err}")
        seed = (js or {}).get("words", {}) if isinstance(js, dict) else {}
    synth = [ln for ln in lines if not ln["voiced"]]
    toks = run_tokens([{"id": ln["id"], "text": ln["text"]} for ln in lines], a.work, a.python)
    words = {}
    # 1. seed
    for s, v in seed.items():
        if not isinstance(v, dict) or not isinstance(s, str) or not s or len(s) > RN.MAX_WORD:
            continue
        e = RN.new_entry(v.get("kind", "term") if v.get("kind") in RN.KINDS else "term")
        RN.add_candidate(e, v.get("reading", ""), RN.SRC_SURE if v.get("sure", True) else RN.SRC_GUESS)
        e["note"] = str(v.get("note", ""))[:200]
        words[s] = e
    # 2. proper nouns, rare kanji and jukujikun from the dictionary, on the lines to synthesize
    readings = collections.defaultdict(collections.Counter)
    where = collections.defaultdict(set)
    proper = collections.Counter()
    for ln in lines:
        for t in toks.get(ln["id"]) or []:
            if not (isinstance(t, list) and len(t) == 3) or not KANJI.search(t[0]) or len(t[0]) > RN.MAX_WORD:
                continue
            rd = RN.clean_reading(t[1])
            if rd and "記号" not in t[2]:
                readings[t[0]][rd] += 1
                where[t[0]].add(ln["id"])
            if "固有名詞" in t[2] and not ln["voiced"]:
                proper[t[0]] += 1
    jukuji = set(RN.JUKUJIKUN)
    for s in list(proper) + [s for s in readings if RN.rare_kanji(s) or s in jukuji]:
        if s in words or any(s != w and s in w and KANJI.search(w) for w in seed):
            continue
        e = RN.new_entry("person" if s in proper else "hard")
        e["origin"] = "ojt"
        for r_ in readings.get(s, {}):
            RN.add_candidate(e, r_, RN.SRC_OJT)
        e["tags"] = sorted({"固有名詞" if s in proper else "", "表外字" if RN.rare_kanji(s) else "", "熟字訓" if s in jukuji else ""} - {""})
        words[s] = e
    # 3. letters
    for ln in lines:
        for m in LATIN.finditer(ln["text"]):
            s = m.group(0)
            if s not in words and not any(s in w for w in seed if LATIN.fullmatch(w or "")):
                e = RN.new_entry("acronym")
                r = RN.letters_reading(s.replace(" ", "").replace("　", ""))
                if r:
                    RN.add_candidate(e, r, RN.SRC_RULE)
                words[s] = e
    # OpenJTalk's reading of every seeded word (one more candidate, mid trust)
    wt = run_tokens([{"id": f"w:{s}", "text": s} for s in words], os.path.join(a.work, "w"), a.python)
    for s, e in words.items():
        r = ojt_reading(wt.get(f"w:{s}") or [])
        if r and KANJI.search(s) and e.get("origin") != "ojt":
            RN.add_candidate(e, r, RN.SRC_OJT)
    # counts
    for s, e in words.items():
        e["lines"] = sum(1 for ln in lines if s in ln["text"])
        e["synth"] = sum(1 for ln in synth if s in ln["text"])
        e["recorded"] = sum(1 for ln in lines if ln["voiced"] and s in ln["text"])
        e["examples"] = [context(ln["text"], s) for ln in synth if s in ln["text"]][:3]
    words = {s: e for s, e in words.items() if e["lines"] > 0}
    # 4. evidence from the recordings
    jobs = plan_jobs(words, lines, a.max_clips, a.per_word)
    if jobs and not a.no_asr:
        jp, op = os.path.join(a.work, "asr_jobs.json"), os.path.join(a.work, "asr_results.jsonl")
        with io.open(jp, "w", encoding="utf-8") as f:
            json.dump(jobs, f, ensure_ascii=False)
        subprocess.call([a.python, "-X", "utf8", os.path.join(HERE, "..", "eve_ng", "asr_cpu.py"), "--jobs", jp, "--out", op,
                         "--whisper", a.whisper, "--ctc", a.ctc, "--threads", str(a.threads)],
                        env=dict(os.environ, CUDA_VISIBLE_DEVICES="", PYTHONUTF8="1"))
        res = RN.read_results(op)
        for j in jobs:
            if j["id"] in res:
                clip = RN.judge_clip(j, res[j["id"]], j["word"])
                clip["speaker"] = j.get("speaker", "")
                words[j["word"]]["evidence"].append(clip)
    for s, e in words.items():
        e["evidence"] = e["evidence"][: RN.MAX_EVIDENCE]
        RN.resolve(e)
        groups = e.get("heardGroups") or []
        static = RN.best_candidate(e)
        if e["kind"] == "acronym" and e["status"] == "heard" and static:
            # letters: the recogniser drops long vowels (えーでぃーでぃー → えでで); keep the written reading, a person listens
            e["reading"], e["source"], e["confidence"], e["status"] = static["reading"], static["source"], RN.LOW, "conflict"
            e["reasons"] = [r for r in e["reasons"] if r not in ("heard-only", "one-clip")] + ["low-confidence"]
            e["note"] = (e.get("note", "") + f" 録音で聞こえた形: {groups[0]['reading'] if groups else ''}").strip()
        elif e.get("origin") == "ojt" and e["status"] == "conflict" and groups and groups[0]["n"] >= 2 and RN.clean_reading(groups[0]["reading"]):
            # the general dictionary misparsed the word (一歩 as a name): two recordings agree on another reading
            e["reading"], e["source"], e["confidence"], e["status"] = RN.clean_reading(groups[0]["reading"]), RN.SRC_REC, RN.MID, "heard"
        if e["kind"] in RN.NAME_KINDS and len(groups) > 1 and groups[1]["n"] >= groups[0]["n"] and e["status"] == "ok-recording":
            e["confidence"] = RN.LOW          # the recordings disagree (one clip each): a person listens
            e["reasons"] = list(dict.fromkeys(e["reasons"] + ["recording-varies", "low-confidence"]))
            # a tie between clips: the hand-written reading wins over the general dictionary when a clip says it
            for c in e["candidates"]:
                ph = RN.kana_to_phonemes(c["reading"]) or []
                if c["source"] in (RN.SRC_GUESS, RN.SRC_SURE) and ph and any(
                        RN.phoneme_distance(cl["heard_ph"], ph) <= 0.2 for cl in RN.ev_good(e)):
                    e["reading"] = c["reading"]
                    break
        guess = next((c for c in e["candidates"] if c["source"] == RN.SRC_GUESS), None)
        if guess and e["status"] in ("static", "unverified", "none"):
            # the hand-written guess stays the reading (the general dictionary knows no names), but a person decides
            e["reading"], e["source"], e["confidence"] = guess["reading"], RN.SRC_GUESS, RN.LOW
            if "low-confidence" not in e["reasons"]:
                e["reasons"].append("low-confidence")
    # 5. numbers and context words
    nums = number_words(lines)
    for s, n in nums.items():
        e = RN.new_entry("term")
        e["kind"], e["cls"] = "number", "number"
        e["reading"], e["confidence"] = n["reading"], {"中": RN.MID, "低": RN.LOW}[n["confidence"]]
        e["source"], e["status"] = RN.SRC_RULE if n["reading"] else "", "rule" if n["reading"] else "context"
        e["lines"], e["synth"], e["examples"], e["note"] = n["lines"], n["synth"], n["examples"], n["note"]
        e["reasons"] = ["low-confidence"] if n["confidence"] == "低" else []
        words.setdefault(s, e)
    ctx = {s: {"readings": dict(c), "lines": len(where[s]), "synth": sum(1 for ln in synth if s in ln["text"]),
               "examples": [context(ln["text"], s) for ln in synth if s in ln["text"]][:3]}
           for s, c in readings.items() if len(c) > 1 and s not in words}
    manual = sorted(s for s in RN.CONTEXT_WORDS if s in readings and s not in words)
    out = {"version": 1, "note": "names and readings of EVE The Lost One (outside the repository); schema of readings_ng.json; "
                                 "kind number = number + counter read as one word",
           "words": dict(sorted(words.items(), key=lambda kv: (kv[1]["kind"] == "number", -kv[1]["lines"], kv[0]))),
           "context": {"note": "words whose reading changes with the sentence: no reading here; decide per line or leave to the check",
                       "auto": dict(sorted(ctx.items(), key=lambda kv: -kv[1]["lines"])[:300]), "manual": manual},
           "watch": {}}
    LV.write_private(os.path.join(a.out, "readings_lo.json"), RN.dump_json(out))
    aliases = suggest_aliases(words)
    LV.write_private(os.path.join(a.out, "asr_aliases.json"), RN.dump_json(aliases))
    LV.write_private(os.path.join(a.out, "review.md"), review_md(out, aliases))
    summ = {"words": len(words), "byKind": dict(collections.Counter(e["kind"] for e in words.values())),
            "byConfidence": dict(collections.Counter(e["confidence"] for e in words.values())),
            "byStatus": dict(collections.Counter(e["status"] for e in words.values())),
            "context": len(ctx), "clips": len(jobs)}
    print(json.dumps(summ, ensure_ascii=False))
    return 0


def plan_jobs(words, lines, max_clips, per_word):
    order = {"person": 0, "place": 1, "org": 1, "acronym": 2, "term": 3, "hard": 4}
    todo = [(s, e) for s, e in words.items() if e["recorded"] and (KANJI.search(s) or e["kind"] == "acronym")]
    todo.sort(key=lambda se: (order.get(se[1]["kind"], 5), se[1].get("origin") == "ojt", -se[1]["synth"]))
    per = {}
    for s, e in todo:
        cands = []
        for ln in lines:
            if not ln["voiced"] or not ln["wav"] or ln["multi"] or s not in ln["text"] or len(ln["text"]) > 80:
                continue
            try:
                with wave.open(ln["wav"], "rb") as w:
                    sec = w.getnframes() / max(1, w.getframerate())
            except (wave.Error, EOFError, OSError):
                continue
            if 0.3 <= sec <= 12:
                cands.append((ln["text"].count(s) != 1, len(ln["text"]), ln))
        cands.sort(key=lambda c: (c[0], c[1]))
        chosen, spk = [], set()
        for c in cands:                       # different speakers first
            if len(chosen) < per_word and c[2]["speaker"] not in spk:
                chosen.append(c[2])
                spk.add(c[2]["speaker"])
        for c in cands:
            if len(chosen) < per_word and c[2] not in chosen:
                chosen.append(c[2])
        per[s] = chosen
    jobs, rank = [], 0
    while len(jobs) < max_clips and any(len(v) > rank for v in per.values()):
        for s, v in per.items():
            if len(v) > rank and len(jobs) < max_clips:
                ln = v[rank]
                pos = ln["text"].find(s)
                jobs.append({"id": f"{s}|{ln['id']}", "ep": 0, "line": ln["id"], "wav": ln["wav"], "text": ln["text"],
                             "pre": ln["text"][:pos], "post": ln["text"][pos + len(s):], "word": s, "speaker": ln["speaker"]})
        rank += 1
    return jobs


def suggest_aliases(words):
    """Words the actors say as the dictionary has them, but Whisper writes otherwise: {word: [what Whisper wrote]}."""
    out = {}
    for s, e in words.items():
        if e["status"] != "ok-recording" or not KANJI.search(s) and e["kind"] != "acronym":
            continue
        heard = []
        for c in e["evidence"]:
            wh = c.get("whisper") or ""
            if not c.get("ok") or not wh or s in wh:
                continue
            text = re.sub(r"[、。！？…‥「」『』　\s]", "", c.get("text") or "")
            whn = re.sub(r"[、。！？…‥「」『』　\s]", "", wh)
            i = text.find(s)
            sm = difflib.SequenceMatcher(None, text, whn)
            seg = []
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag != "equal" and i1 < i + len(s) and i2 > i:
                    seg.append(whn[j1:j2])
            got = "".join(seg)
            if got and got not in heard:
                heard.append(got)
        if heard:
            out[s] = {"reading": e["reading"], "whisperWrote": heard[:4]}
    return out


def review_md(d, aliases):
    w = d["words"]
    low = [(s, e) for s, e in w.items() if e["confidence"] in (RN.LOW, RN.NONE) or "recording-differs" in e["reasons"]
           or e["status"] in ("conflict", "two-ways", "unclear", "heard")]
    L = ["# 読みの確認の一覧(EVE The Lost One)", "",
         "`readings_lo.json` の語のうち、**人が決める必要がある語**です。合成の前に決めます(RULES.md「読み」3・6)。",
         "決めた読みは `decisions.json`(`{\"decisions\": {\"語\": \"よみ\"}}`、読まない語は \"-\")に書きます。", "",
         f"辞書 {len(w)} 語、うち確度 低/不明・録音と食い違い {len(low)} 語。文脈で読みが変わる語(読みを付けていない){len(d['context']['auto'])} 語。", "",
         "## 1. 確度の低い語・録音と食い違う語", "",
         "| 語 | 種類 | 今の読み | 出所 | 候補 | 録音で聞こえた読み | 合成する行 | 文脈(合成する行) | 理由 |", "|---|---|---|---|---|---|---:|---|---|"]
    for s, e in sorted(low, key=lambda se: (se[1]["kind"] == "number", -se[1].get("synth", 0))):
        cands = "、".join(sorted({c["reading"] for c in e["candidates"]})) or "-"
        heard = "、".join(f"{g['reading']}×{g['n']}" for g in e.get("heardGroups", [])) or "-"
        ex = " / ".join(e.get("examples", [])[:2]).replace("|", "｜")
        L.append(f"| {s} | {e['kind']} | {e['reading'] or '-'} | {e['source'] or '-'} | {cands} | {heard} | {e.get('synth', 0)} | {ex} | "
                 f"{'、'.join(e['reasons'])}{(' ' + e['note']) if e.get('note') else ''} |")
    L += ["", "## 2. 文脈で読みが変わる語(OpenJTalk が行によって別の読みをした語)", "",
          "読みは付けていません。合成後の確認に任せるか、行ごとに `reading` を書きます(合成する行の多い順、上位 60)。", "",
          "| 語 | 読みの内訳 | 合成する行 | 例 |", "|---|---|---:|---|"]
    for s, c in sorted(d["context"]["auto"].items(), key=lambda kv: -kv[1]["synth"])[:60]:
        L.append(f"| {s} | {'、'.join(f'{k}×{v}' for k, v in c['readings'].items())} | {c['synth']} | {' / '.join(c['examples'][:2]).replace('|', '｜')} |")
    L += ["", f"手で足した注意語(ノウハウの CONTEXT_WORDS のうち台本にあるもの): {'、'.join(d['context']['manual'])}", "",
          "## 3. 認識器の聞き違い(asr_aliases の候補)", "",
          "声優は辞書どおりに読んでいるのに、Whisper が別の字で書いた語です。合成後の確認で誤読に数えないよう `check.asr_aliases` に入れる候補です。", "",
          "| 語 | 読み | Whisper の書き方 |", "|---|---|---|"]
    for s, v in aliases.items():
        L.append(f"| {s} | {v['reading']} | {'、'.join(v['whisperWrote'])} |")
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("build")
    p.add_argument("--root", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--seed")
    p.add_argument("--work", default=r"R:\lostone\readings")
    p.add_argument("--python", default=LV.DEFAULT_PY)
    p.add_argument("--whisper", default=LV.DEFAULT_WHISPER)
    p.add_argument("--ctc", default=LV.DEFAULT_CTC)
    p.add_argument("--threads", type=int, default=6)
    p.add_argument("--max-clips", type=int, default=300)
    p.add_argument("--per-word", type=int, default=2)
    p.add_argument("--no-asr", action="store_true")
    a = ap.parse_args(argv)
    if LV.inside_repo(a.out):
        warn("--out must be outside the repository")
        return 2
    return build(a)


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    sys.exit(main())
