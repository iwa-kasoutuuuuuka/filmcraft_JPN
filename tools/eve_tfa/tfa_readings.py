#!/usr/bin/env python3
"""Settle the readings of the lines of "EVE The Fatal Attraction" that have no recording, before they are synthesized.

Qwen3-TTS reads kanji by itself, so a name nobody told it about, a number with its counter, a run of capital letters
and a few rare words come out wrong now and then, and a wrong reading found after synthesis costs a re-synthesis
(docs/knowhow/tts.md). This tool settles them first. The text of the game is never changed: the subtitle keeps it, and
``prepare`` produces a second string, the *synthesis text*, with the readings written as ruby (``｜小次郎《コジロウ》``,
the notation of docs/script.md) and the rules of docs/knowhow/tts.md applied:

    - a leading ――/……/‥‥ and a trailing ―― are dropped; a line with no word left is not synthesized (subtitle only);
    - an outer （ ） (a thought) is dropped; ‥ becomes … (at most three); ～ and ─ runs after a sound become ー,
      ～ between numbers becomes から; spaces between Japanese characters go;
    - names, places, terms and letter words from the dictionary are written as ruby, the whole word at once, and not
      inside a longer kanji compound; other runs of capital letters are spelt letter by letter;
    - numbers with counters are written as ruby with the counter inside it (４階, ２４時間, １週間, ４、５台, ６０年代, ...);
    - what is left of full-width digits and symbols (＆ ＋ ＝ ％ ㎝ ...) is made plain.

    words     list the words of the unvoiced lines (OpenJTalk tokens) that may be read wrongly -> word_candidates.tsv
    verify    listen to the actors for the dictionary's words (CPU recogniser, no GPU) -> verify.json / verify.tsv
    build     merge seed + listening into readings_tfa.json and write undecided.md
    apply     write synth_text.tsv (number, scene, speaker, kind, subtitle, synthesis text) for the lines to synthesize
    selftest  the rules on invented sentences

The dictionary holds names of the story, so it lives outside the repository (seed_tfa.json in --dir); no name of
the game is in this file. Input is treated as hostile: sizes are capped, a bad file is reported and skipped.
numpy is not needed; the listening step runs ../eve_ng/asr_cpu.py in the Qwen3-TTS venv (nothing is installed).
"""

from __future__ import annotations

import argparse
import collections
import io
import json
import os
import re
import subprocess
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "eve_ng"))
sys.path.insert(0, os.path.join(HERE, "..", "eve_burst"))
sys.dont_write_bytecode = True
import readings_ng as RN  # noqa: E402
import tts_readings as TR  # noqa: E402
import tfa_voices as TV  # noqa: E402

DEFAULT_DIR = r"E:\filmcraft_JPN\tfa_out\readings"
DEFAULT_ROOT = TV.DEFAULT_ROOT
DEFAULT_PY = RN.DEFAULT_PY
DEFAULT_WHISPER = RN.DEFAULT_WHISPER
DEFAULT_CTC = RN.DEFAULT_CTC
DEFAULT_WORK = r"R:\tfa"
MAX_TEXT = 600
KANJI = "一-鿿々"
HAS_KANJI = re.compile(f"[{KANJI}]")
D = "0-9０-９"
RUBY = re.compile(r"[｜|]([^《｜|]+)《([^》]*)》")
HIRA = re.compile(r"^[ぁ-ゖー]+$")
KATA = re.compile(r"^[ァ-ヺー]+$")
WORDCH = re.compile(r"[ぁ-んァ-ヶ一-鿿Ａ-Ｚａ-ｚA-Za-z0-9０-９]")
THOUGHT = re.compile(r"^[（(](.*)[）)]$", re.S)
ASCII_WORDS = re.compile(r"[A-Za-z]{3,}")

# symbols that are spoken
SYMBOLS = {"ｃｃ": "シーシー", "＆": "アンド", "＋": "プラス", "＝": "イコール", "％": "パーセント", "㎝": "センチ", "㎏": "キログラム", "㎞": "キロ",
           "℃": "ど", "↓": "", "☆": "", "♪": "", "①": "1", "②": "2", "③": "3", "Ⅱ": "2"}
HIRA_NUM = {1: "いち", 2: "に", 3: "さん", 4: "よん", 5: "ご", 6: "ろく", 7: "なな", 8: "はち", 9: "きゅう"}


def warn(msg):
    print(msg, file=sys.stderr)


def to_kata(s: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


def to_hira(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


# ---------------------------------------------------------------------------------------------------- plain-segment helper
def split_ruby(text: str):
    """[(is_ruby, segment)] over a text with ｜word《reading》 or 漢字《かな》 ruby."""
    return TR.split_ruby(text)


def on_plain(text: str, fn) -> str:
    return "".join(seg if is_ruby else fn(seg) for is_ruby, seg in split_ruby(text))


# ---------------------------------------------------------------------------------------------------- counters
def _k(n: int) -> str:
    return RN.int_kana(n) if n > 99 else TR.number_kana(n)


def small_counter(n: int, unit: str):
    """Reading of n + a counter word that RN.counted_ruby does not know; "" when it is the plain reading."""
    if n <= 0 or n > 9999:
        return ""
    last = n % 10
    head = _k(n - last) if n - last else ""
    if unit == "時間":
        return head + {4: "よ", 7: "なな", 9: "く"}.get(last, HIRA_NUM.get(last, "")) + "じかん" if last else _k(n) + "じかん"
    if unit == "週間":
        if last == 0:
            return (_k(n)[:-3] + "じゅっ" if _k(n).endswith("じゅう") else _k(n)) + "しゅうかん"
        return head + {1: "いっ", 8: "はっ"}.get(last, HIRA_NUM[last]) + "しゅうかん"
    if unit in ("カ所", "ヶ所", "ケ所", "箇所"):
        if last == 0:
            return (_k(n)[:-3] + "じゅっ" if _k(n).endswith("じゅう") else _k(n)) + "かしょ"
        return head + {1: "いっ", 6: "ろっ", 8: "はっ"}.get(last, HIRA_NUM[last]) + "かしょ"
    if unit in ("カ月", "ヶ月", "ケ月"):
        if last == 0:
            return (_k(n)[:-3] + "じゅっ" if _k(n).endswith("じゅう") else _k(n)) + "かげつ"
        return head + {1: "いっ", 6: "ろっ", 8: "はっ"}.get(last, HIRA_NUM[last]) + "かげつ"
    if unit == "点":
        if last == 0:
            return (_k(n)[:-3] + "じゅっ" if _k(n).endswith("じゅう") else _k(n)) + "てん"
        return head + {1: "いっ", 8: "はっ"}.get(last, HIRA_NUM[last]) + "てん"
    if unit == "センチ":
        if last == 0:
            return (_k(n)[:-3] + "じゅっ" if _k(n).endswith("じゅう") else _k(n)) + "センチ"
        return head + {1: "いっ", 6: "ろっ", 8: "はっ"}.get(last, HIRA_NUM[last]) + "センチ"
    if unit == "畳":
        return _k(n) + "じょう"
    if unit == "台":
        return _k(n) + "だい"
    if unit == "面":
        return _k(n) + "めん"
    if unit == "年代":
        return _k(n) + "ねんだい"
    if unit == "代":
        return _k(n) + "だい"
    if unit == "人目":
        return {1: "ひとり", 2: "ふたり"}.get(n, "") + "め" if n in (1, 2) else _k(n).replace("よん", "よ") + "にんめ" if last == 4 else _k(n) + "にんめ"
    if unit == "Ｆ" or unit == "F":
        r = RN.counter_reading(n, "階")
        return r or _k(n) + "かい"
    return ""


EXTRA = re.compile(
    rf"(?<![{D}.．,，])(?P<n>[{D}]{{1,3}})(?P<u>時間|週間|カ所|ヶ所|ケ所|箇所|カ月|ヶ月|ケ月|点|畳|台|面|年代|代|人目|センチ|[ＦF](?![A-Za-zＡ-Ｚ]))")
LIST_COUNT = re.compile(rf"(?<![{D}.．])(?<![{D}][、，,])(?P<a>[{D}]{{1,2}})(?:、|，|,)(?P<b>[{D}]{{1,2}})(?P<u>台|本|人|匹|個|階|つ)")
ONE_DAY = re.compile(rf"(?<![{D}月])(?P<n>[1１])日(?![{D}間目中本])")
CLOCK = re.compile(rf"(?<![{D}])(?P<ap>[ＡＰAP][ＭM])?(?P<h>[{D}]{{1,2}})[：:](?P<m>[{D}]{{2}})(?![{D}])")


def clock_reading(m) -> str:
    h, mi = digits(m.group("h")), digits(m.group("m"))
    ap = "" if not m.group("ap") else "ごぜん" if m.group("ap") in ("ＡＭ", "AM") else "ごご"
    last = h % 10
    hr = "" if not 0 < h < 25 else (_k(h) + "じ") if last == 0 else (_k(h - last) if h - last else "") + {4: "よ", 7: "しち", 9: "く"}.get(last, HIRA_NUM[last]) + "じ"
    if not hr or not 0 <= mi < 60:
        return ""
    mr = "" if mi == 0 else RN.counter_reading(mi, "分") or (_k(mi) + "ふん")
    return ap + hr + mr


def digits(s: str) -> int:
    return int(unicodedata.normalize("NFKC", s))


def extra_counters(text: str) -> str:
    def one(m):
        n, u = digits(m.group("n")), m.group("u")
        r = small_counter(n, u)
        # a day count after a plain number of this kind needs no help: leave plain numbers to the synthesizer
        return f"｜{m.group(0)}《{r}》" if r else m.group(0)

    def lst(m):
        a, b, u = digits(m.group("a")), digits(m.group("b")), m.group("u")
        if not (0 < a < b < 10) or u == "つ":
            return m.group(0)
        tail = {"台": "だい", "本": "ほん", "人": "にん", "匹": "ひき", "個": "こ", "階": "かい"}[u]
        if u == "本" and b in (3, 6, 8):
            tail = {3: "ぼん", 6: "ぽん", 8: "ぽん"}[b]
        if u == "人":
            return f"｜{m.group(0)}《{HIRA_NUM[a]}{HIRA_NUM[b]}にん》"
        bb = {"本": {6: "ろっ", 8: "はっ"}, "匹": {6: "ろっ", 8: "はっ"}, "個": {6: "ろっ", 8: "はっ"}}.get(u, {}).get(b)
        base = (bb + {"本": "ぽん", "匹": "ぴき", "個": "こ"}[u]) if bb else HIRA_NUM[b] + tail
        return f"｜{m.group(0)}《{HIRA_NUM[a]}{base}》"
    def clock(m):
        r = clock_reading(m)
        return f"｜{m.group(0)}《{r}》" if r else m.group(0)

    t = on_plain(text, lambda s: CLOCK.sub(clock, s))
    t = on_plain(t, lambda s: ONE_DAY.sub(lambda m: f"｜{m.group(0)}《いちにち》", s))
    return on_plain(on_plain(t, lambda s: LIST_COUNT.sub(lst, s)), lambda s: EXTRA.sub(one, s))


# ---------------------------------------------------------------------------------------------------- the dictionary
def load_json(path):
    try:
        if os.path.getsize(path) > 64 * 1024 * 1024:
            warn(f"{path}: too large")
            return None
        with io.open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        warn(f"{path}: {e}")
        return None


class Words:
    """Dictionary words as a longest-first matcher. entry = {"reading", "kind", ...}; names are written in katakana."""

    def __init__(self, entries: dict):
        self.entries = {}
        for w, e in (entries or {}).items():
            if not isinstance(w, str) or not isinstance(e, dict) or not w or len(w) > 40:
                continue
            r = e.get("reading")
            if not isinstance(r, str) or not r or e.get("skip"):
                continue
            self.entries[w] = e
        keys = sorted(self.entries, key=lambda k: (-len(k), k))
        self.rx = re.compile("|".join(re.escape(k) for k in keys)) if keys else None

    def ruby(self, text: str) -> str:
        if self.rx is None:
            return text

        def seg(s: str) -> str:
            out, pos = [], 0
            for m in self.rx.finditer(s):
                w = m.group(0)
                e = self.entries[w]
                a, b = m.start(), m.end()
                prev, nxt = s[a - 1] if a else "", s[b] if b < len(s) else ""
                if HAS_KANJI.search(w):
                    if (prev and HAS_KANJI.match(prev) and not e.get("inside_kanji")) or \
                            (nxt and HAS_KANJI.match(nxt) and not e.get("inside_kanji")):
                        continue
                if re.fullmatch(r"[Ａ-Ｚ０-９／＆]+", w) and ((prev and re.match(r"[Ａ-Ｚａ-ｚ]", prev)) or (nxt and re.match(r"[Ａ-Ｚａ-ｚ]", nxt))):
                    continue
                if a < pos:
                    continue
                r = e["reading"]
                if e.get("kind") in ("person", "place", "org", "term") and HIRA.match(r):
                    r = to_kata(r)
                out.append(s[pos:a])
                out.append(f"｜{w}《{r}》")
                pos = b
            out.append(s[pos:])
            return "".join(out)
        return on_plain(text, seg)


# ---------------------------------------------------------------------------------------------------- the synthesis text
class Prepared(dict):
    pass


def letters_ruby(text: str) -> str:
    """Runs of capital letters (and digits among them) not yet in ruby: spelt letter by letter."""
    def one(m):
        s = m.group(0)
        n = unicodedata.normalize("NFKC", s)
        if not re.search(r"[A-Z]", n):
            return s
        rd = ""
        for c in re.findall(r"\d{2,3}|.", n):
            if c.isdigit() and len(c) > 1 and not c.startswith("0"):
                rd += _k(int(c))                                   # Ｖ１２ -> ぶいじゅうに
            elif c.isdigit():
                rd += "".join(HIRA_NUM.get(int(d), "ぜろ") for d in c)
            elif c in RN.LETTER_KANA:
                rd += RN.LETTER_KANA[c]
            elif c == "-":
                rd += ""
            elif c == ".":
                rd += "てん"
            else:
                return s
        return f"｜{s}《{rd}》" if rd else s
    return on_plain(text, lambda t: re.sub(r"[Ａ-Ｚ][Ａ-Ｚ０-９－．]*|[０-９]+[Ａ-Ｚ][Ａ-Ｚ０-９]*", one, t))


def tilde_dash(t: str) -> str:
    t = re.sub(rf"(?<=[{D}])[～〜~]+(?=[{D}])", "から", t)
    t = re.sub(r"[～〜~]+", "ー", t)                       # う～ん, くそ～
    t = re.sub(r"[─―━—]{4,}", "ーー", t)
    t = re.sub(r"[─―━—]{1,3}", "ー", t)
    return re.sub(r"ー{3,}", "ーー", t)


def prepare(text: str, words: Words | None = None) -> Prepared:
    """The synthesis text of one subtitle line, with what was done. ``synth`` is None for a line not to be synthesized."""
    raw = text if isinstance(text, str) else ""
    t = raw[:MAX_TEXT].strip()
    notes = []
    m = THOUGHT.match(t)
    if m:
        t, _ = m.group(1), notes.append("thought")
    t = re.sub(r"^[\s\u3000―─━‥…・－]+", "", t)
    t = re.sub(r"[\s\u3000―─━]+$", "", t)
    if not WORDCH.search(t):
        return Prepared(synth=None, kind="symbol", notes=["symbols only: subtitle only"])
    letters = re.findall(r"[A-Za-z]", t)
    kana = re.findall(r"[ぁ-んァ-ヶ一-鿿]", t)
    if len(letters) >= 6 and len(letters) > 2 * len(kana):
        t = re.sub(r"\s+", " ", t).strip()
        return Prepared(synth=t, kind="english", notes=["english line: left as is (decision needed)"])
    t = re.sub(r"[【】]", "", t)
    t = re.sub(r"(?<=[^\x00-\x7f])[ 　]+(?=[^\x00-\x7f])", "", t)            # between Japanese characters
    t = re.sub(r"[ 　]+(?=[。、！？…‥])", "", t)
    t = re.sub(r"(?<=[。、！？…‥])[ 　]+", "", t)
    t = re.sub(rf"(?<=[{D}])[～〜~]+(?=[{D}])", "から", t)
    if words is not None:
        t = words.ruby(t)
    t = extra_counters(t)
    t = on_plain(t, RN.counted_ruby)
    t = letters_ruby(t)

    def plain(s: str) -> str:
        s = tilde_dash(s)
        s = re.sub(r"‥+", lambda m_: "…" * min(3, len(m_.group(0))), s)
        s = re.sub(r"…{4,}", "………", s)
        for k, v in SYMBOLS.items():
            s = s.replace(k, v)
        s = re.sub(r"／", "、", s)
        s = re.sub(rf"[{D}]+(?:[．.][{D}]+)?", lambda m_: unicodedata.normalize("NFKC", m_.group(0)), s)
        return s
    t = on_plain(t, plain)
    if not WORDCH.search(re.sub(r"[｜《》]", "", t)):
        return Prepared(synth=None, kind="symbol", notes=notes + ["nothing left"])
    return Prepared(synth=t, kind="speech", notes=notes)


# ---------------------------------------------------------------------------------------------------- words
def read_tokens(path):
    out = []
    if not os.path.isfile(path):
        return out
    with io.open(path, encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and isinstance(r.get("tokens"), list):
                out.append(r)
    return out


def cmd_words(a):
    recs = read_tokens(a.tokens)
    seed = load_json(a.seed) or {}
    known = set((seed.get("words") or seed).keys()) if isinstance(seed, dict) else set()
    agg = {}
    for r in recs:
        n = int(r.get("u", 1))
        for tok in r["tokens"]:
            if not (isinstance(tok, list) and len(tok) >= 3):
                continue
            s, rd, pos = str(tok[0]), str(tok[1]), str(tok[2])
            if not HAS_KANJI.search(s):
                continue
            e = agg.setdefault(s, {"n": 0, "reads": collections.Counter(), "pos": collections.Counter(), "ex": r["text"][:60]})
            e["n"] += n
            e["reads"][rd] += n
            e["pos"][pos] += n
    rows = []
    ctx = set(RN.CONTEXT_WORDS)
    juku = set(RN.JUKUJIKUN)
    for s, e in agg.items():
        flags = []
        if any("固有名詞" in p or "未知" in p for p in e["pos"]):
            flags.append("固有名詞/未知")
        if len(e["reads"]) > 1:
            flags.append("読み二通り")
        if s in ctx:
            flags.append("文脈で読みが変わる")
        if s in juku:
            flags.append("熟字訓")
        if RN.rare_kanji(s):
            flags.append("難字")
        if len(re.findall(f"[{KANJI}]", s)) >= 3:
            flags.append("長い熟語")
        if s in known:
            flags.append("辞書にある")
        rd = e["reads"].most_common(1)[0][0]
        rows.append((s, rd, e["n"], ",".join(flags), "/".join(f"{k}:{v}" for k, v in e["reads"].most_common(3)), e["ex"]))
    rows.sort(key=lambda r: (not r[3] or r[3] == "辞書にある", -r[2]))
    os.makedirs(a.dir, exist_ok=True)
    TV.write_private(os.path.join(a.dir, "word_candidates.tsv"),
                     "語\tOpenJTalkの読み\t合成する行の数\t印\t読みの内訳\t例\n" +
                     "\n".join("\t".join(map(str, r)) for r in rows) + "\n")
    print(f"{len(rows)} words with kanji -> word_candidates.tsv")
    return 0


# ---------------------------------------------------------------------------------------------------- listening
def pick_lines(d, surface, limit=2, max_seconds=12.0, max_chars=70):
    cands = []
    for r in d.rows:
        if not r["voice"] or surface not in r["text"] or len(r["text"]) > max_chars:
            continue
        w = d.wavs.get(r["voice"].lower())
        if not w:
            continue
        sec = TV.wav_seconds(w)
        if sec is None or sec > max_seconds or sec < 0.3:
            continue
        cands.append((r["text"].count(surface) != 1, len(r["text"]), r, w))
    cands.sort(key=lambda c: (c[0], c[1], c[2]["no"]))
    out, used = [], set()
    for c in cands:
        if len(out) >= limit:
            break
        if c[2]["text"] in used:
            continue
        used.add(c[2]["text"])
        r = c[2]
        pos = r["text"].find(surface)
        out.append({"id": f"{r['no']}", "wav": c[3], "text": r["text"], "pre": r["text"][:pos], "post": r["text"][pos + len(surface):],
                    "word": surface, "line": r["no"], "ep": r["scene"]})
    return out


def cmd_verify(a):
    d = TV.Data(a.root)
    seed = load_json(a.seed) or {}
    words = seed.get("words", seed)
    extra = [w for w in (a.extra or "").split(",") if w]
    todo = [w for w, e in words.items() if isinstance(e, dict) and not e.get("skip_verify")] + extra
    if a.only:
        todo = [w for w in todo if w in a.only.split(",")]
    jobs, meta = [], {}
    for w in todo:
        for j in pick_lines(d, w, a.per_word):
            j["id"] = f"{w}@{j['id']}"
            jobs.append(j)
            meta[j["id"]] = (w, j)
    os.makedirs(a.work, exist_ok=True)
    jp, op = os.path.join(a.work, "tfa_word_jobs.json"), os.path.join(a.work, "tfa_word_results.jsonl")
    with io.open(jp, "w", encoding="utf-8") as f:
        json.dump(jobs, f, ensure_ascii=False)
    print(f"{len(todo)} words, {len(jobs)} clips to listen to", flush=True)
    cmd = [a.python, "-X", "utf8", os.path.join(HERE, "..", "eve_ng", "asr_cpu.py"), "--jobs", jp, "--out", op,
           "--whisper", a.whisper, "--ctc", a.ctc, "--threads", str(min(8, a.threads))] + ([] if a.whisper_too else ["--no-whisper"])
    if not a.skip_asr:
        rc = subprocess.call(cmd, env=dict(os.environ, CUDA_VISIBLE_DEVICES="", PYTHONUTF8="1"))
        if rc:
            warn(f"asr_cpu exited with {rc}")
    res = RN.read_results(op)
    out = collections.defaultdict(list)
    for jid, (w, j) in meta.items():
        clip = RN.judge_clip(j, res.get(jid) or {}, w)
        out[w].append({"line": j["line"], "scene": j["ep"], "ok": clip["ok"], "heard": clip["heard"], "quality": clip["quality"],
                       "text": j["text"], "whisper": clip.get("whisper", ""), "error": clip.get("error"),
                       "heard_ph": clip["heard_ph"]})
    old = load_json(os.path.join(a.dir, "verify.json")) or {}
    old.update(out)
    out = old
    TV.write_private(os.path.join(a.dir, "verify.json"), TV.dump(out))
    lines = ["語\t辞書の読み\t録音で聞こえた読み(質)\t一致\t行"]
    for w in todo:
        exp = (words.get(w) or {}).get("reading", "") if isinstance(words.get(w), dict) else ""
        ph = RN.kana_to_phonemes(exp) if exp else None
        for c in out.get(w, []):
            if not c["ok"]:
                lines.append(f"{w}\t{exp}\t(聞き取れず:{c.get('error') or c['quality']})\t-\t{c['text'][:40]}")
                continue
            dist = RN.phoneme_distance(c["heard_ph"], ph) if ph else 1.0
            lines.append(f"{w}\t{exp}\t{c['heard']} ({c['quality']})\t{'○' if dist <= 0.2 else '×'} {dist:.2f}\t{c['text'][:40]}")
        if w not in out:
            lines.append(f"{w}\t{exp}\t(録音の行なし)\t-\t")
    TV.write_private(os.path.join(a.dir, "verify.tsv"), "\n".join(lines) + "\n")
    return 0


# ---------------------------------------------------------------------------------------------------- build
def cmd_build(a):
    seed = load_json(a.seed) or {}
    words = seed.get("words", seed)
    ver = load_json(os.path.join(a.dir, "verify.json")) or {}
    final, undecided = {}, []
    for w, e in words.items():
        if not isinstance(e, dict):
            continue
        e = dict(e)
        e.setdefault("source", "seed")
        clips = [c for c in ver.get(w, []) if c.get("ok")]
        ph = RN.kana_to_phonemes(e.get("reading", "")) if e.get("reading") else None
        agree = [c for c in clips if ph and RN.phoneme_distance(c["heard_ph"], ph) <= 0.2]
        e["listened"] = len(clips)
        e["agree"] = len(agree)
        if clips:
            e["heard"] = sorted({c["heard"] for c in clips})
        if agree:
            e["confidence"] = "高"
            e["source"] = "録音で確認"
        elif clips:
            e["confidence"] = "要確認"
            e["status"] = "録音と食い違う"
            undecided.append((w, e, "録音で聞こえた読みが辞書と違う: " + " / ".join(e.get("heard", []))))
        elif e.get("confidence") in (None, "", "低", "不明"):
            e.setdefault("confidence", "低")
            if not e.get("decided"):
                undecided.append((w, e, e.get("why", "録音が無く、読みは推測"))) if e["confidence"] == "低" else None
        final[w] = e
    TV.write_private(os.path.join(a.dir, "readings_tfa.json"), TV.dump({"words": final}))
    print(f"{len(final)} words, {len(undecided)} to decide")
    return 0


# ---------------------------------------------------------------------------------------------------- apply
def cmd_apply(a):
    d = TV.Data(a.root)
    d.assign_codes()
    dic = load_json(os.path.join(a.dir, "readings_tfa.json")) or load_json(a.seed) or {}
    words = Words(dic.get("words", dic))
    out = ["通し番号\tシーン\t話者\t声の略号\t種別\t字幕\t合成用の文"]
    cnt = collections.Counter()
    for r in d.rows:
        if r["voice"]:
            continue
        p = prepare(r["text"], words)
        cnt[p["kind"]] += 1
        out.append("\t".join([str(r["no"]), r["scene"], r["speaker"], r["code"], p["kind"], r["text"].replace("\t", " "), p["synth"] or ""]))
    TV.write_private(os.path.join(a.dir, "synth_text.tsv"), "\n".join(out) + "\n")
    print(dict(cnt))
    return 0


def cmd_selftest(a):
    w = Words({"山田": {"reading": "やまだ", "kind": "person"}, "ＸＹＺ": {"reading": "えっくすわいぜっと", "kind": "acronym"}})
    cases = [
        ("‥‥‥‥‥‥", None), ("――山田だ。", "｜山田《ヤマダ》だ。"), ("（山田か？）", "｜山田《ヤマダ》か？"),
        ("う～ん", "うーん"), ("３階に行く", "｜３階《さんがい》に行く"), ("２００～３００万", None),
        ("山田山", None), ("ＸＹＺだ", "｜ＸＹＺ《えっくすわいぜっと》だ"), ("２４時間", "｜２４時間《にじゅうよじかん》"),
    ]
    bad = 0
    for t, exp in cases:
        got = prepare(t, w)["synth"]
        if exp is not None and got != exp:
            bad += 1
            print("NG", t, got, exp)
    print("selftest", "ok" if not bad else f"{bad} failed")
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("words", "verify", "build", "apply", "selftest"):
        p = sub.add_parser(name)
        p.add_argument("--dir", default=DEFAULT_DIR)
        p.add_argument("--root", default=DEFAULT_ROOT)
        p.add_argument("--seed", default=None)
        p.add_argument("--tokens", default=os.path.join(DEFAULT_WORK, "tokens_un.jsonl"))
        p.add_argument("--work", default=DEFAULT_WORK)
        p.add_argument("--python", default=DEFAULT_PY)
        p.add_argument("--whisper", default=DEFAULT_WHISPER)
        p.add_argument("--ctc", default=DEFAULT_CTC)
        p.add_argument("--threads", type=int, default=6)
        p.add_argument("--per-word", type=int, default=2)
        p.add_argument("--extra", default="")
        p.add_argument("--only", default="")
        p.add_argument("--whisper-too", action="store_true")
        p.add_argument("--skip-asr", action="store_true")
    a = ap.parse_args(argv)
    if a.seed is None:
        a.seed = os.path.join(a.dir, "seed_tfa.json")
    return {"words": cmd_words, "verify": cmd_verify, "build": cmd_build, "apply": cmd_apply, "selftest": cmd_selftest}[a.cmd](a)


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    sys.exit(main())
