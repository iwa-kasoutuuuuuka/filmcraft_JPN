#!/usr/bin/env python3
"""Fix the readings of the synthesized lines of the adapted *EVE new generation* series before they are synthesized.

Qwen3-TTS reads kanji by itself, so a name nobody told it about (a family name, a place of the story), a number
with its counter (４年前, ３階, ２０分) and a few rare words come out wrong now and then, and a wrong reading found
after synthesis costs a re-synthesis of the episode (the first series: ``docs/knowhow/eve-burst-tts-quality.md``). This tool
settles the readings first, on the lines *without* a recording, and writes them as ruby in the line's ``reading``
(``｜鐘本《しょうもと》``; the text itself is never touched, the subtitle keeps it; ``docs/script.md``).

    build     collect the names and the hard words of the lines to be synthesized and write the dictionary
              ``{word: reading, source, confidence, ...}`` (character table, name files, the adapters' ``reading``,
              a seed of hand-written entries, and the previous dictionary's evidence and decisions);
    verify    listen to the recordings of the actors for the words whose reading is guessed or unknown: pick
              one to three recorded lines that contain the word, run the CPU speech recogniser
              (``asr_cpu.py``: a HuBERT phoneme recogniser plus Whisper, no GPU), cut the word out of the sounds
              by the text before and after it and compare it with the readings the dictionary has;
    apply     write ``reading`` into a copy of the scripts: names and hard words from the dictionary, digits with a
              counter (the first series' rules in ``tts_readings.py`` plus more: 分 階 匹 本 歳 年 回 級 ..., big
              numbers, letters), nothing on a line that has a recording, and the input is never changed;
    confirm   a page (``confirm.html``, opens from file://) that lists what a person has to decide, with the
              recordings to listen to, and writes ``decisions.json``;
    decide    put the decisions of that page into the dictionary (``apply --decisions`` does it on the fly).

    python readings_ng.py build   --seed seed_ng.json
    python readings_ng.py verify  --max-clips 300
    python readings_ng.py apply   --in adapted34 --out read34
    python readings_ng.py confirm
    python readings_ng.py decide  --decisions decisions.json

The dictionary holds names of the story, so it lives outside the repository (the tool refuses to write there);
no name of the game is in this file. Input is treated as hostile: sizes and counts are capped, a bad file is
reported and skipped. Standard library only (``asr_cpu.py`` needs the Qwen3-TTS venv and is run as a process).
Tests: tools/eve_ng/tests/test_readings_ng.py (invented scripts and words).
"""

from __future__ import annotations

import argparse
import collections
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "eve_burst"))
sys.dont_write_bytecode = True
import series_check as SC  # noqa: E402
import tts_readings as TR  # noqa: E402

DEFAULT_ADAPTED = r"E:\filmcraft_JPN\eve_ng_out\adapted34"
DEFAULT_READ = r"E:\filmcraft_JPN\eve_ng_out\read34"
DEFAULT_DIR = r"E:\filmcraft_JPN\eve_ng_out\readings"
DEFAULT_DICT = os.path.join(DEFAULT_DIR, "readings_ng.json")
DEFAULT_SEED = os.path.join(DEFAULT_DIR, "seed_ng.json")
DEFAULT_WORK = r"R:\eve_ng\readings"
DEFAULT_BURST_NAMES = os.path.join(HERE, "..", "eve_burst", "eve_names.json")
DEFAULT_WHISPER = r"E:\filmcraft_JPN\models\kotoba-whisper-v2.0-faster"
DEFAULT_CTC = r"E:\filmcraft_JPN\models\japanese-hubert-base-phoneme-ctc-v4"
DEFAULT_TRIAL = r"G:\Gtemp\eve_ng\trial\ep01"
DEFAULT_PY = r"E:\Zfilmcraft_JPN\tools\qwen3-tts\.venv\Scripts\python.exe"
_REPO = os.path.normcase(os.path.abspath(os.path.join(HERE, "..", "..")))

MAX_FILE = 256 * 1024 * 1024
MAX_TEXT = TR.MAX_TEXT
MAX_WORD = 40
MAX_ALIGN = 4_000_000
MAX_EVIDENCE = 8

# where a reading comes from
SRC_TABLE = "登場人物表"
SRC_TABLE_GUESS = "登場人物表(推定)"
SRC_DRAFT = "下書き(names_ng)"
SRC_DRAFT_GUESS = "下書き(推測)"
SRC_ADAPT = "脚色のreading"
SRC_REC = "録音で確認"
SRC_HEARD = "録音(聴取)"
SRC_GUESS = "推測"
SRC_SURE = "推測(確実な語)"
SRC_RULE = "規則"
SRC_BURST = "前作の辞書"
SRC_OJT = "OpenJTalk辞書"
SRC_TRIAL = "第1話の試作"
SRC_USER = "利用者の決定"
HIGH, MID, LOW, NONE = "高", "中", "低", "不明"
CONF_RANK = {HIGH: 3, MID: 2, LOW: 1, NONE: 0}
# the more a source is trusted, the earlier
SRC_PRIORITY = [SRC_USER, SRC_REC, SRC_TABLE, SRC_DRAFT, SRC_RULE, SRC_SURE, SRC_TRIAL, SRC_ADAPT, SRC_OJT, SRC_GUESS, SRC_TABLE_GUESS, SRC_DRAFT_GUESS,
                SRC_BURST, SRC_HEARD]
SRC_CONF = {SRC_OJT: MID, SRC_TRIAL: MID, SRC_USER: HIGH, SRC_REC: HIGH, SRC_TABLE: HIGH, SRC_DRAFT: MID, SRC_RULE: MID, SRC_SURE: MID, SRC_ADAPT: MID, SRC_GUESS: LOW,
            SRC_TABLE_GUESS: LOW, SRC_DRAFT_GUESS: LOW, SRC_BURST: MID, SRC_HEARD: LOW}
NAME_KINDS = ("person", "place", "org", "item", "term")
OTHER_KINDS = ("hard", "acronym")
CLS_OF = {"hard": "general", "acronym": "acronym"}          # names are class "name": a separate section of the dictionary
KINDS = NAME_KINDS + OTHER_KINDS

HAS_KANJI = re.compile(r"[一-鿿々]")
KANA_READING = re.compile(r"^[ぁ-ゖー]+$")
LATIN_RUN = re.compile(r"[Ａ-Ｚ]{2,}|[A-Z]{2,}")
KANJI_CLASS = "一-鿿々"


def warn(msg):
    print(msg, file=sys.stderr)


# ---------------------------------------------------------------------------------------------------- files
def inside_repo(path: str) -> bool:
    p = os.path.normcase(os.path.abspath(path))
    return p == _REPO or p.startswith(_REPO + os.sep)


def load_json(path: str):
    try:
        if os.path.getsize(path) > MAX_FILE:
            return None, "too large"
        with io.open(path, encoding="utf-8-sig") as f:
            return json.load(f), None
    except (OSError, ValueError, UnicodeDecodeError, RecursionError) as e:
        return None, f"{type(e).__name__}: {e}"


def write_text(path: str, text: str, newline: str = "\n"):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline=newline) as f:
        f.write(text)
    os.replace(tmp, path)


def write_private(path: str, text: str, newline: str = "\n"):
    """Write a file that holds the story's names or lines: never into the repository."""
    if inside_repo(path):
        raise ValueError(f"{path}: inside the repository; it holds names and lines of the game and must stay outside")
    write_text(path, text, newline)


def dump_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1) + "\n"


# ---------------------------------------------------------------------------------------------------- kana and sounds
def to_hira(s: str) -> str:
    return TR.kata2hira(s)


def clean_reading(s) -> str:
    """A reading as hiragana without blanks, or "" when it is not a kana string."""
    if not isinstance(s, str):
        return ""
    s = to_hira(unicodedata.normalize("NFKC", s))
    s = re.sub(r"[\s　・＝=]+", "", s)
    return s if s and len(s) <= 80 and KANA_READING.match(s) else ""


_ROWS = {"": "あいうえお", "k": "かきくけこ", "g": "がぎぐげご", "s": "さしすせそ", "z": "ざじずぜぞ", "t": "たちつてと",
         "d": "だぢづでど", "n": "なにぬねの", "h": "はひふへほ", "b": "ばびぶべぼ", "p": "ぱぴぷぺぽ", "m": "まみむめも",
         "r": "らりるれろ"}
_OVERRIDE = {"し": ("sh", "i"), "ち": ("ch", "i"), "つ": ("ts", "u"), "ふ": ("f", "u"), "じ": ("j", "i"), "ぢ": ("j", "i"),
             "づ": ("z", "u"), "ず": ("z", "u")}
K2P: dict[str, tuple] = {}
for _c, _kana in _ROWS.items():
    for _v, _k in zip("aiueo", _kana):
        K2P[_k] = (_c, _v) if _c else (_v,)
K2P.update(_OVERRIDE)
K2P.update({"や": ("y", "a"), "ゆ": ("y", "u"), "よ": ("y", "o"), "わ": ("w", "a"), "を": ("o",), "ゔ": ("v", "u"),
            "ぁ": ("a",), "ぃ": ("i",), "ぅ": ("u",), "ぇ": ("e",), "ぉ": ("o",)})
for _base, _tok in (("き", "ky"), ("ぎ", "gy"), ("に", "ny"), ("ひ", "hy"), ("び", "by"), ("ぴ", "py"), ("み", "my"),
                    ("り", "ry"), ("し", "sh"), ("じ", "j"), ("ち", "ch")):
    for _small, _v in (("ゃ", "a"), ("ゅ", "u"), ("ぇ", "e"), ("ょ", "o")):
        K2P[_base + _small] = (_tok, _v)
for _base, _tok in (("ふ", "f"), ("つ", "ts")):
    for _small, _v in (("ぁ", "a"), ("ぃ", "i"), ("ぇ", "e"), ("ぉ", "o")):
        K2P[_base + _small] = (_tok, _v)
K2P.update({"てぃ": ("t", "i"), "とぅ": ("t", "u"), "でぃ": ("d", "i"), "どぅ": ("d", "u"), "てゅ": ("ty", "u"),
            "でゅ": ("dy", "u"), "うぃ": ("w", "i"), "うぇ": ("w", "e"), "うぉ": ("w", "o"), "くゎ": ("kw", "a"),
            "ぐゎ": ("gw", "a"), "ゔぁ": ("v", "a"), "ゔぃ": ("v", "i"), "ゔぇ": ("v", "e"), "ゔぉ": ("v", "o")})
P2K: dict[tuple, str] = {}
for _k, _t in K2P.items():
    P2K.setdefault(_t, _k)
P2K.update({("o",): "お", ("j", "i"): "じ", ("z", "u"): "ず", ("w", "a"): "わ", ("a",): "あ", ("i",): "い", ("u",): "う",
            ("e",): "え"})
SILENT = {"pau", "sil", "", "unk", "pad", "sos", "eos"}
VOWEL_TOKENS = set("aiueo")
PH_ALIAS = {"I": "i", "U": "u", "v": "b"}


def kana_to_phonemes(s: str) -> list[str] | None:
    """open_jtalk-style phonemes of a hiragana reading (long vowels written as a vowel again), None when it has a
    character it cannot place."""
    s = to_hira(s)
    out: list[str] = []
    i = 0
    while i < len(s):
        two = s[i:i + 2]
        if len(two) == 2 and two in K2P:
            out.extend(K2P[two])
            i += 2
            continue
        c = s[i]
        if c == "っ":
            out.append("cl")
        elif c == "ん":
            out.append("N")
        elif c == "ー":
            last = next((t for t in reversed(out) if t in VOWEL_TOKENS), None)
            if last is None:
                return None
            out.append(last)
        elif c in K2P:
            out.extend(K2P[c])
        else:
            return None
        i += 1
    return out


def phonemes_to_kana(tokens: list[str]) -> tuple[str, bool]:
    """Hiragana for heard phonemes and whether a long vowel (おお / おう, ええ / えい) had to be guessed."""
    toks = [PH_ALIAS.get(t, t) for t in tokens if t not in SILENT]
    out: list[str] = []
    ambiguous = False
    prev_v = None
    i = 0
    while i < len(toks):
        t = toks[i]
        if t in VOWEL_TOKENS:
            if prev_v == t:
                if t == "o":
                    out.append("う")
                    ambiguous = True
                elif t == "e":
                    out.append("い")
                    ambiguous = True
                elif t == "i":
                    out.append("い")
                elif t == "u":
                    out.append("う")
                else:
                    out.append("あ")
                prev_v = None
                i += 1
                continue
            out.append(P2K.get((t,), t))
            prev_v = t
        elif t == "N":
            out.append("ん")
            prev_v = None
        elif t == "cl":
            out.append("っ")
            prev_v = None
        else:
            nxt = toks[i + 1] if i + 1 < len(toks) else None
            if nxt in VOWEL_TOKENS and (t, nxt) in P2K:
                out.append(P2K[(t, nxt)])
                prev_v = nxt
                i += 2
                continue
            out.append(t)
            prev_v = None
        i += 1
    return "".join(out), ambiguous


def norm_ph(tokens: list[str]) -> list[str]:
    """Phonemes with devoiced vowels written plain and long vowels spelt one way (ou → oo, ei → ee)."""
    out: list[str] = []
    for t in tokens:
        t = PH_ALIAS.get(t, t)
        if t in SILENT:
            continue
        if out and ((out[-1] == "o" and t == "u") or (out[-1] == "e" and t == "i")):
            t = out[-1]
        if out and t in VOWEL_TOKENS and out[-1] == t:
            continue                 # the recogniser is poor at length: a long vowel is one vowel
        out.append(t)
    # "でぃ" is heard as "で" + "い" as often as not
    return ["e" if (k > 0 and t == "i" and out[k - 1] == "d") else t for k, t in enumerate(out)]


def edit_row(a: list, b: list) -> list[int]:
    """Edit distances between all of ``a`` and each prefix of ``b`` (the last row of the table)."""
    if (len(a) + 1) * (len(b) + 1) > MAX_ALIGN:
        return [max(len(a), j) for j in range(len(b) + 1)]
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
        prev = cur
    return prev


def edit_distance(a: list, b: list) -> int:
    return edit_row(a, b)[len(b)]


def phoneme_distance(a: list[str], b: list[str]) -> float:
    a, b = norm_ph(a), norm_ph(b)
    return edit_distance(a, b) / max(1, len(a), len(b))


def locate(pre: list[str], post: list[str], heard: list[str], expect: int = 0):
    """Cut the word out of what was heard: the text before the word is the start of ``heard``, the text after it is
    the end, and what lies between is the word. Returns (start, end, quality) with quality the share of the
    context that was not heard (0 = perfect), or None."""
    if len(heard) > 600 or len(pre) > 600 or len(post) > 600:
        return None
    pre, post, heard = norm_ph(pre), norm_ph(post), norm_ph(heard)
    m = len(heard)
    if not heard:
        return None
    a_cost = edit_row(pre, heard)
    b_rev = edit_row(post[::-1], heard[::-1])
    best = None
    for i in range(m + 1):
        for j in range(i + 1, m + 1):
            cost = a_cost[i] + b_rev[m - j] + 0.01 * (j - i) + (0.001 * abs((j - i) - expect) if expect else 0)
            if best is None or cost < best[0]:
                best = (cost, i, j)
    if best is None:
        return None
    _, i, j = best
    ctx = len(pre) + len(post)
    quality = (a_cost[i] + b_rev[m - j]) / max(1, ctx)
    return i, j, quality, heard


# ---------------------------------------------------------------------------------------------------- numbers
D = TR.D
SOKUON_TENS = {10: "じゅっ"}


def int_kana(n: int) -> str:
    """A whole number as hiragana, 1 .. 99 999 999 (百 千 万 億 with their sound changes), "" outside."""
    if not 0 < n < 10 ** 12:
        return ""
    out = []
    for unit, name in ((10 ** 8, "おく"), (10 ** 4, "まん")):
        if n >= unit:
            q, n = divmod(n, unit)
            if q >= 10 ** 4:
                return ""
            out.append(int_kana(q) + name)
    if n:
        th, n = divmod(n, 1000)
        hu, n = divmod(n, 100)
        if th:
            out.append({1: "", 3: "さん", 8: "はっ"}.get(th, TR.ONES[th]) + {3: "ぜん", 8: "せん"}.get(th, "せん"))
        if hu:
            out.append({1: "", 3: "さん", 6: "ろっ", 8: "はっ"}.get(hu, TR.ONES[hu]) + {3: "びゃく", 6: "ぴゃく", 8: "ぴゃく"}.get(hu, "ひゃく"))
        if n:
            out.append(TR.number_kana(n))
    return "".join(out)


# counter -> (reading, numbers that double the first sound (いっ ろっ はっ; 10 20 .. always do), what 3 does)
COUNTER_SPEC = {"階": ("かい", {1, 6, 8}, "voiced"), "回": ("かい", {1, 6, 8}, ""), "個": ("こ", {1, 6, 8}, ""),
                "級": ("きゅう", {1, 6, 8}, ""), "匹": ("ひき", {1, 6, 8}, "b"), "本": ("ほん", {1, 6, 8}, "b"),
                "杯": ("はい", {1, 6, 8}, "b"), "発": ("はつ", {1, 6, 8}, "p"), "歳": ("さい", {1, 8}, ""),
                "冊": ("さつ", {1, 8}, "")}
HALF_VOICED = {"は": "ぱ", "ひ": "ぴ", "ほ": "ぽ"}
VOICED = {"は": "ば", "ひ": "び", "ほ": "ぼ", "か": "が"}


def counter_reading(n: int, c: str) -> str:
    """The reading of ``n`` + counter where it differs from the plain number, "" when the synthesizer is left alone."""
    if n <= 0:
        return ""
    if c == "分":
        last = n % 10
        if last == 0:
            return TR.number_kana(n).replace("じゅう", "じゅっ") + "ぷん" if n < 100 else ""
        head = TR.number_kana(n - last) if n >= 10 else ""
        return head + {1: "いっぷん", 2: "にふん", 3: "さんぷん", 4: "よんぷん", 5: "ごふん", 6: "ろっぷん", 7: "ななふん",
                       8: "はっぷん", 9: "きゅうふん"}[last] if n < 100 else ""
    if c == "年":
        last = n % 10
        if last not in (4, 7, 9) or n >= 100:
            return ""
        return (TR.number_kana(n - last) if n >= 10 else "") + {4: "よ", 7: "しち", 9: "く"}[last] + "ねん"
    if c == "歳" and n == 20:
        return "はたち"
    spec = COUNTER_SPEC.get(c)
    if spec is None or n >= 100:
        return ""
    base, doubled, third = spec
    last = n % 10
    first, rest = base[0], base[1:]
    if last == 0 or last in doubled:
        if last == 0:
            stem = TR.number_kana(n)
            stem = stem[:-1] + "っ" if stem.endswith("じゅう") else ""
        else:
            stem = (TR.number_kana(n - last) if n >= 10 else "") + {1: "いっ", 6: "ろっ", 8: "はっ"}[last]
        return stem + HALF_VOICED.get(first, first) + rest if stem else ""
    if last == 3 and third:
        table = {"voiced": VOICED, "b": VOICED, "p": HALF_VOICED}[third]
        return (TR.number_kana(n - 3) if n >= 10 else "") + "さん" + table.get(first, first) + rest
    return ""


COUNTED = re.compile(
    rf"(?<![{D}.．,，])(?:(?P<m>[{D}]{{1,2}})月(?P<md>[{D}]{{1,2}})日"
    rf"|(?P<a>[{D}])[～〜、・,，](?P<b>[{D}])人(?![前称])"
    rf"|(?P<big>[{D}]{{1,4}})(?P<u>[万億])"
    rf"|(?P<n>[{D}]{{1,2}})(?P<c>人(?![前称])|日(?![中本])|時|つ|分(?!の[{D}])|階|匹|本|歳|年|回|級|個|杯|冊|発)"
    rf"|(?P<g>[{D}]{{3,4}})(?=円|ドル|号室))(?![{D}])")


def counted_ruby(text: str) -> str:
    """Digits with a counter whose reading is not the plain number, as ruby (outside existing ruby)."""
    def one(m):
        if m.group("m"):
            month, day = TR.digits_value(m.group("m")), TR.digits_value(m.group("md"))
            mr, dr = TR.MONTHS.get(month, ""), TR.counted_reading(day, "日", dated=True)
            head = f"｜{m.group('m')}月《{mr}》" if mr else f"{m.group('m')}月"
            return head + (f"｜{m.group('md')}日《{dr}》" if dr else f"{m.group('md')}日")
        if m.group("a"):
            a, b = TR.digits_value(m.group("a")), TR.digits_value(m.group("b"))
            return f"｜{m.group(0)}《{TR.ONES[a]}{TR.ONES[b]}にん》" if 0 < a < b < 10 else m.group(0)
        if m.group("big"):
            n = TR.digits_value(m.group("big"))
            r = int_kana(n)
            return f"｜{m.group(0)}《{r}{'まん' if m.group('u') == '万' else 'おく'}》" if r else m.group(0)
        if m.group("g"):
            r = int_kana(TR.digits_value(m.group("g")))
            return f"｜{m.group(0)}《{r}》" if r else m.group(0)
        n, c = TR.digits_value(m.group("n")), m.group("c")
        r = TR.counted_reading(n, c) if c in "人日時つ" else counter_reading(n, c)
        return f"｜{m.group(0)}《{r}》" if r else m.group(0)
    return "".join(seg if is_ruby else COUNTED.sub(one, seg) for is_ruby, seg in TR.split_ruby(text[:MAX_TEXT])) + text[MAX_TEXT:]


LETTER_KANA = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ",
                       "えー びー しー でぃー いー えふ じー えいち あい じぇー けー える えむ えぬ おー ぴー きゅー あーる えす てぃー ゆー ぶい "
                       "だぶりゅー えっくす わい ぜっと".split()))


def letters_reading(s: str) -> str:
    """A run of capital letters read letter by letter (ＭＲＩ → えむあーるあい); "" if it is not only capitals."""
    s = unicodedata.normalize("NFKC", s)
    return "".join(LETTER_KANA[c] for c in s) if s and all(c in LETTER_KANA for c in s) else ""


# ---------------------------------------------------------------------------------------------------- the dictionary
def new_entry(kind: str) -> dict:
    return {"kind": kind, "reading": "", "source": "", "confidence": NONE, "status": "none", "candidates": [],
            "burst": "", "cls": CLS_OF.get(kind, "name"), "lines": 0, "recorded": 0, "episodes": [], "evidence": [], "decision": None, "reasons": [],
            "note": ""}


def add_candidate(e: dict, reading, source: str):
    r = clean_reading(reading)
    if r and not any(c["reading"] == r and c["source"] == source for c in e["candidates"]):
        e["candidates"].append({"reading": r, "source": source})


def best_candidate(e: dict):
    """The most trusted candidate (by source), or None."""
    for src in SRC_PRIORITY:
        for c in e["candidates"]:
            if c["source"] == src:
                return c
    return None


def sound_key(reading: str) -> tuple:
    ph = kana_to_phonemes(reading)
    return tuple(norm_ph(ph)) if ph is not None else (reading,)


def ev_good(e: dict) -> list:
    return [c for c in e["evidence"] if c.get("ok")]


def assess_clips(e: dict) -> dict:
    """What the evidence (located words in recorded lines) says about the dictionary's candidates."""
    good = [c for c in e["evidence"] if c.get("ok")]
    cands = [(c, kana_to_phonemes(c["reading"])) for c in e["candidates"] if c["source"] != SRC_HEARD]
    out = {"good": len(good), "match": None, "heard": None, "heard_n": 0, "groups": [], "ambiguous": False}
    if not good:
        return out
    # the candidate that agrees with the most clips
    votes = []
    for c, ph in cands:
        if ph is None:
            continue
        n = sum(1 for cl in good if phoneme_distance(cl["heard_ph"], ph) <= 0.2)
        if n:
            votes.append((n, -SRC_PRIORITY.index(c["source"]) if c["source"] in SRC_PRIORITY else -99, c))
    if votes:
        votes.sort(key=lambda v: (v[0], v[1]), reverse=True)
        out["match"] = votes[0][2]
        out["match_n"] = votes[0][0]
    groups: list[list[dict]] = []
    for cl in good:
        for g in groups:
            if phoneme_distance(cl["heard_ph"], g[0]["heard_ph"]) <= 0.2:
                g.append(cl)
                break
        else:
            groups.append([cl])
    groups.sort(key=lambda g: (-len(g), min(c["quality"] for c in g)))
    out["groups"] = [{"reading": g[0]["heard"], "n": len(g), "ambiguous": g[0].get("long_vowel", False)} for g in groups]
    top = groups[0]
    out["heard"] = min(top, key=lambda c: c["quality"])
    out["heard_n"] = len(top)
    return out


def resolve(e: dict) -> dict:
    """Recompute reading / source / confidence / status / reasons of an entry from its candidates, its evidence and a
    decision, in this order of trust: decision, recording, character table, name file, rule, adapters, guess."""
    reasons = []
    dec = e.get("decision")
    cand = best_candidate(e)
    static = cand["reading"] if cand else ""
    static_src = cand["source"] if cand else ""
    reading, source, conf, status = static, static_src, SRC_CONF.get(static_src, NONE) if cand else NONE, "none" if not cand else "static"
    distinct = {sound_key(c["reading"]) for c in e["candidates"] if c["source"] not in (SRC_HEARD, SRC_BURST)}
    if len(distinct) > 1:
        reasons.append("two-ways")
    ev = assess_clips(e)
    e["heardGroups"] = ev["groups"]
    if e["evidence"] and not ev["good"]:
        status = "unverified" if cand else "none"
        reasons.append("not-verified")
    elif ev["good"]:
        m = ev["match"]
        if m is not None:
            reading, source, conf, status = m["reading"], SRC_REC, HIGH, "ok-recording"
            reasons = [r for r in reasons if r != "two-ways"]
            mph = kana_to_phonemes(m["reading"]) or []
            if e.get("kind") in NAME_KINDS and any(phoneme_distance(cl["heard_ph"], mph) > 0.2 for cl in ev_good(e)):
                reasons.append("recording-varies")
        else:
            h = ev["heard"]
            solid = ev["heard_n"] >= 2 or h["quality"] <= 0.15
            weak_static = (not cand) or static_src in (SRC_GUESS, SRC_TABLE_GUESS, SRC_DRAFT_GUESS, SRC_BURST) or (
                e.get("kind") == "acronym" and static_src in (SRC_SURE, SRC_RULE))      # the actors may say the Japanese word
            if len(ev["groups"]) > 1 and ev["groups"][1]["n"] >= ev["groups"][0]["n"] and not cand:
                status, conf, reading, source = "two-ways", NONE, "", ""
                reasons.append("two-ways")
            elif weak_static and solid and clean_reading(h["heard"]):
                reading, source = clean_reading(h["heard"]), SRC_REC
                conf = HIGH if ev["heard_n"] >= 2 and not ev["groups"][0]["ambiguous"] else MID
                status = "heard"
                if cand:
                    reasons.append("recording-differs")
            elif cand:
                status = "conflict"
                reasons.append("recording-differs")
            else:
                status = "unclear"
                reading, source, conf = "", "", NONE
        if status == "heard":
            reasons.append("heard-only")         # no candidate in the dictionary: the reading is what the recogniser heard
        if ev["groups"] and ev["groups"][0]["ambiguous"] and status == "heard":
            reasons.append("long-vowel")
    if "two-ways" in reasons and source in (SRC_OJT, SRC_GUESS, SRC_TRIAL, SRC_ADAPT):
        conf = LOW                            # two ways and nothing better than a guess behind either: a person decides
    if not reading:
        reasons.append("no-reading")
    elif conf in (LOW, NONE):
        reasons.append("low-confidence")
    elif status == "heard" and conf == MID:
        reasons.append("one-clip")
    if e["burst"] and reading and sound_key(e["burst"]) != sound_key(reading):
        reasons.append("burst-differs")
    if e["candidates"] and any(c["source"] == SRC_TABLE_GUESS for c in e["candidates"]) and source != SRC_REC:
        reasons.append("table-guess")
    if isinstance(dec, str):
        if dec == "-":
            reading, source, conf, status = "", SRC_USER, HIGH, "decided-skip"
        elif clean_reading(dec):
            reading, source, conf, status = clean_reading(dec), SRC_USER, HIGH, "decided"
        reasons = [r for r in reasons if r not in ("two-ways", "no-reading", "low-confidence", "not-verified", "one-clip",
                                                   "recording-differs", "burst-differs", "long-vowel", "table-guess", "recording-varies", "heard-only")]
    seen = []
    for r in reasons:
        if r not in seen:
            seen.append(r)
    e["cls"] = CLS_OF.get(e.get("kind"), "name")
    e["reading"], e["source"], e["confidence"], e["status"], e["reasons"] = reading, source, conf, status, seen
    return e


def collect_lines(adapted_dir: str):
    errs: list[str] = []
    eps = SC.load_series(adapted_dir, errs)
    for m in errs:
        warn(m)
    return eps


def count_surface(recs, surface: str):
    syn = rec = 0
    eps = set()
    for r in recs:
        if surface in r.text:
            if r.kind in ("synth", "sound"):
                syn += 1
                eps.add(r.ep)
            elif r.kind == "rec":
                rec += 1
    return syn, rec, sorted(eps)


def read_names_file(path) -> dict[str, str]:
    d, err = load_json(path)
    if err or not isinstance(d, dict):
        return {}
    names = d.get("names") if isinstance(d.get("names"), dict) else d
    return {k: v for k, v in names.items() if isinstance(k, str) and isinstance(v, str) and k and v}


def read_guessed(path) -> set[str]:
    d, err = load_json(path)
    g = d.get("guessed") if isinstance(d, dict) else None
    return {x for x in g if isinstance(x, str)} if isinstance(g, list) else set()


def build_dictionary(adapted_dir, table_path, name_paths, burst_path, seed_path, old=None) -> dict:
    eps = collect_lines(adapted_dir)
    recs = SC.flat(eps)
    synth = [r for r in recs if r.kind in ("synth", "sound")]
    table = SC.load_table(table_path) if table_path else []
    tsurf = SC.table_surfaces(table) if table else {}
    seed_data, err = load_json(seed_path) if seed_path and os.path.isfile(seed_path) else ({}, None)
    seed_data = seed_data if isinstance(seed_data, dict) else {}
    seed = seed_data.get("include") if isinstance(seed_data.get("include"), dict) else {}
    exclude = {x for x in (seed_data.get("exclude") or []) if isinstance(x, str)}
    burst = {k: clean_reading(v) for k, v in read_names_file(burst_path).items()} if burst_path else {}
    draft: dict[str, str] = {}
    guessed: set[str] = set()
    for p in name_paths or []:
        for k, v in read_names_file(p).items():
            draft.setdefault(k, v)
        guessed |= read_guessed(p)
    guessed_full = {t["full"] for t in table if t.get("guessed")}
    index = SC.NameIndex(synth, tsurf)
    words: dict[str, dict] = {}

    def entry(surface: str, kind: str) -> dict:
        e = words.get(surface)
        if e is None:
            e = words[surface] = new_entry(kind)
        return e

    # 1. the character table and the name files
    for s, (r, src) in tsurf.items():
        e = entry(s, "person")
        add_candidate(e, r, SRC_TABLE_GUESS if (s in guessed_full or src == "table-guess") else SRC_TABLE)
    for s, r in draft.items():
        e = entry(s, "person")
        add_candidate(e, r, SRC_DRAFT_GUESS if s in guessed else SRC_DRAFT)
    # 2. names the lines themselves show (persons and places the extractor finds), minus the excluded
    for s, typ in index.types.items():
        if typ in ("person", "place") and HAS_KANJI.search(s) and s not in exclude and s not in words:
            entry(s, typ)
        elif typ == "latin" and s not in words and s not in exclude:
            rd = letters_reading(s)
            if rd:
                e = entry(s, "acronym")
                add_candidate(e, rd, SRC_RULE)
    # 3. the seed: hand-written entries (kind, optional reading, sure)
    for s, v in seed.items():
        if not isinstance(s, str) or not s or len(s) > MAX_WORD or s in exclude:
            continue
        v = v if isinstance(v, dict) else {"reading": v}
        kind = v.get("kind") if v.get("kind") in KINDS else "term"
        e = entry(s, kind)
        e["kind"] = kind
        rd = clean_reading(v.get("reading"))
        if rd:
            if v.get("source") == "table-guess":
                add_candidate(e, rd, SRC_TABLE_GUESS)
            elif v.get("sure"):
                e["candidates"] = [c for c in e["candidates"] if c["source"] != SRC_RULE]
                add_candidate(e, rd, SRC_SURE)
            else:
                add_candidate(e, rd, SRC_GUESS)
        if isinstance(v.get("note"), str):
            e["note"] = v["note"][:200]
    # 4. the previous dictionary's evidence and decisions, then the counts and the first series' readings
    old_words = old.get("words") if isinstance(old, dict) and isinstance(old.get("words"), dict) else {}
    out: dict[str, dict] = {}
    for s, e in words.items():
        syn, rec, ep_list = count_surface(recs, s)
        if syn == 0 or s in exclude:
            continue
        e["lines"], e["recorded"], e["episodes"] = syn, rec, ep_list
        if s in burst and burst[s]:
            e["burst"] = burst[s]
        o = old_words.get(s)
        if isinstance(o, dict):
            if isinstance(o.get("evidence"), list):
                e["evidence"] = [c for c in o["evidence"] if isinstance(c, dict)][:12]
            if isinstance(o.get("decision"), str):
                e["decision"] = o["decision"]
        out[s] = resolve(e)
    for s, o in old_words.items():
        if isinstance(o, dict) and o.get("origin") == "ojt" and s not in out:
            syn, rec, ep_list = count_surface(recs, s)
            if syn:
                o["lines"], o["recorded"], o["episodes"] = syn, rec, ep_list
                out[s] = resolve(o)
    ordered = dict(sorted(out.items(), key=lambda kv: (-kv[1]["lines"], kv[0])))
    res = {"version": 1, "note": "names and readings of the adapted series (outside the repository)", "words": ordered}
    if isinstance(old, dict) and isinstance(old.get("context"), dict):
        res["context"] = old["context"]
    return res


# ---------------------------------------------------------------------------------------------------- listening
def pick_clips(recs, surface: str, limit: int = 3, max_seconds: float = 12.0, max_chars: int = 80) -> list[dict]:
    """Recorded lines that contain ``surface``: short ones, once in the line, different episodes first."""
    needle = f"『{surface}』" if len(surface) == 1 and HAS_KANJI.search(surface) else surface   # a single kanji: only quoted
    cut = 1 if needle != surface else 0
    cands = []
    for r in recs:
        if r.kind != "rec" or needle not in r.text or len(r.text) > max_chars:
            continue
        v = r.ln.get("voiceFile") if isinstance(r.ln.get("voiceFile"), str) else ""
        if not v or not os.path.isfile(v):
            continue
        sec = SC.wav_seconds(v)
        if sec is None or sec > max_seconds or sec < 0.3:
            continue
        cands.append((r.text.count(needle) != 1, len(r.text), r, v))
    cands.sort(key=lambda c: (c[0], c[1]))
    chosen: list = []
    used_eps: set = set()
    for c in cands:
        if len(chosen) < limit and c[2].ep not in used_eps:
            chosen.append(c)
            used_eps.add(c[2].ep)
    for c in cands:
        if len(chosen) < limit and not any(x[2] is c[2] for x in chosen):
            chosen.append(c)
    out = []
    for _, _, r, v in chosen:
        pos = r.text.find(needle) + cut
        out.append({"id": f"{r.ep}:{r.id}", "ep": r.ep, "line": r.id, "wav": v, "text": r.text,
                    "pre": r.text[:pos], "post": r.text[pos + len(surface):], "word": surface})
    return out


def needs_listening(e: dict, surface: str) -> bool:
    if e["kind"] == "acronym" and e["status"] in ("static", "unverified", "conflict") and e["source"] != SRC_REC and e["recorded"]:
        return True                  # letters read one by one: an actor may say the English or the Japanese word
    return bool(HAS_KANJI.search(surface)) and (
        e["confidence"] in (LOW, NONE) or e["status"] in ("unverified", "none", "conflict", "two-ways", "unclear")
        or (e["status"] == "static" and e["source"] in (SRC_DRAFT, SRC_SURE, SRC_GUESS, SRC_TABLE_GUESS, SRC_DRAFT_GUESS, SRC_OJT, SRC_TRIAL)))


def plan_clips(d: dict, eps, max_clips: int, per_word: int, also_known: int) -> tuple[list[dict], dict]:
    """Jobs for the recogniser (at most ``max_clips``) and the clips per word (also for words past the budget:
    the confirmation page plays them)."""
    recs = SC.flat(eps)
    todo = [(s, e) for s, e in d["words"].items() if needs_listening(e, s)]
    todo.sort(key=lambda se: (se[1]["confidence"] != NONE, -se[1]["lines"]))
    per: dict[str, list[dict]] = {}
    for s, e in todo:
        if e["recorded"]:
            per[s] = pick_clips(recs, s, 1 if e.get("origin") == "ojt" and e["status"] == "static" else per_word)
    listed = {s for s, _ in todo}
    known = [(s, e) for s, e in d["words"].items() if s not in listed and HAS_KANJI.search(s) and e["kind"] in NAME_KINDS
             and e["confidence"] == HIGH and e["lines"] >= 5 and e["recorded"]]
    known.sort(key=lambda se: -se[1]["lines"])
    for s, e in known[:max(0, also_known)]:
        per[s] = pick_clips(recs, s, 1)
    jobs, rank = [], 0
    order = list(per)
    while len(jobs) < max_clips and any(len(per[s]) > rank for s in order):
        for s in order:
            if len(per[s]) > rank and len(jobs) < max_clips:
                c = per[s][rank]
                jobs.append({**c, "id": f"{s}|{c['id']}"})
        rank += 1
    return jobs, per


def run_asr(jobs_path: str, out_path: str, args) -> int:
    cmd = [args.python, "-X", "utf8", os.path.join(HERE, "asr_cpu.py"), "--jobs", jobs_path, "--out", out_path,
           "--whisper", args.whisper, "--ctc", args.ctc, "--threads", str(min(8, args.threads))]
    env = dict(os.environ, CUDA_VISIBLE_DEVICES="", PYTHONUTF8="1")
    try:
        return subprocess.call(cmd, env=env)
    except OSError as e:
        warn(f"cannot run {cmd[0]}: {e}")
        return 127


def read_results(path: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    try:
        with io.open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and isinstance(r.get("id"), str):
                    out[r["id"]] = r
    except OSError:
        pass
    return out


def ph_list(x) -> list[str]:
    return [t for t in x if isinstance(t, str)][:800] if isinstance(x, list) else []


def judge_clip(job: dict, res: dict, surface: str) -> dict:
    """The word cut out of one recorded line: its sounds, reading, quality, and whether to trust it."""
    clip = {"ep": job.get("ep"), "line": job.get("line"), "wav": job.get("wav"), "text": job.get("text"), "ok": False,
            "heard_ph": [], "heard": "", "quality": 1.0, "whisper": res.get("whisper", "") if isinstance(res, dict) else ""}
    if not isinstance(res, dict) or res.get("error") or not res.get("ph"):
        clip["error"] = (res or {}).get("error", "no result") if isinstance(res, dict) else "no result"
        return clip
    word_ph = ph_list(res.get("word_ph"))
    expect = len(norm_ph(word_ph))
    loc = locate(ph_list(res.get("pre_ph")), ph_list(res.get("post_ph")), ph_list(res.get("ph")), expect)
    if loc is None:
        clip["error"] = "not located"
        return clip
    i, j, quality, heard = loc
    seg = heard[i:j]
    kana, amb = phonemes_to_kana(seg)
    clip.update({"heard_ph": seg, "heard": kana, "quality": round(quality, 3), "long_vowel": amb,
                 "segment_len": len(seg), "word_ph_len": expect})
    limit = max(3 * max(expect, len(surface)) + 4, 8)
    clip["ok"] = quality <= 0.3 and 1 <= len(seg) <= limit and bool(kana)
    wh = clip["whisper"]
    clip["whisper_has_word"] = bool(wh) and surface in wh
    return clip


def cmd_build(a) -> int:
    old, _ = load_json(a.dict) if os.path.isfile(a.dict) else (None, None)
    d = build_dictionary(a.adapted, a.table, a.names, a.burst_names, a.seed, old)
    write_private(a.dict, dump_json(d))
    print(json.dumps({"words": len(d["words"]), "dict": a.dict, "summary": summarize(d)}, ensure_ascii=False, indent=1))
    return 0


def summarize(d: dict) -> dict:
    w = d["words"]
    return {"bySource": dict(collections.Counter(e["source"] or "(none)" for e in w.values())),
            "byConfidence": dict(collections.Counter(e["confidence"] for e in w.values())),
            "byKind": dict(collections.Counter(e["kind"] for e in w.values())),
            "byStatus": dict(collections.Counter(e["status"] for e in w.values())),
            "needConfirm": sum(1 for s, e in w.items() if confirm_item(s, e))}


def cmd_verify(a) -> int:
    d, err = load_json(a.dict)
    if err or not isinstance(d, dict) or not isinstance(d.get("words"), dict):
        warn(f"{a.dict}: {err or 'not a dictionary'}")
        return 2
    eps = collect_lines(a.adapted)
    os.makedirs(a.work, exist_ok=True)
    if a.fresh:
        for e in d["words"].values():
            if isinstance(e, dict):
                e["evidence"] = []
                resolve(e)
    jobs_path = os.path.join(a.work, "jobs.json")
    out_path = os.path.join(a.work, "results.jsonl")
    by_word: dict[str, list[dict]] = collections.defaultdict(list)
    spent: set[str] = set(read_results(out_path))        # clips listened to by earlier runs count against the budget
    for rnd in range(2):
        # round 2: a word that round 1 turned into a conflict or an unclear one gets its full set of clips
        jobs, per = plan_clips(d, eps, a.max_clips, a.per_word, a.also_known)
        kept_jobs = []
        for j in jobs:
            if j["id"] in spent or len(spent) < a.max_clips:
                spent.add(j["id"])
                kept_jobs.append(j)
        jobs = kept_jobs
        write_text(jobs_path, dump_json(jobs))
        print(json.dumps({"round": rnd + 1, "words": len(per), "clips": len(jobs)}), flush=True)
        if a.plan_only:
            return 0
        if not a.no_run:
            rc = run_asr(jobs_path, out_path, a)
            if rc != 0:
                warn(f"asr_cpu.py exited with {rc}")
        results = read_results(out_path)
        for j in jobs:
            if j["id"] in results:
                by_word[j["word"]].append(judge_clip(j, results[j["id"]], j["word"]))
        before = {s: (e["status"], len(e["evidence"])) for s, e in d["words"].items()}
        for s, clips in per.items():
            e = d["words"].get(s)
            if e is None:
                continue
            done = {c["line"]: c for c in by_word.get(s, [])}
            fresh = [done.get(c["line"]) or {"ep": c["ep"], "line": c["line"], "wav": c["wav"], "text": c["text"],
                                             "ok": False, "heard_ph": [], "heard": "", "quality": 1.0, "not_run": True}
                     for c in clips]
            # a later run adds to what the earlier one heard (a clip is told by its line)
            keys = {(c.get("ep"), c.get("line")) for c in fresh if not c.get("not_run")}
            kept = [c for c in e["evidence"] if isinstance(c, dict) and (c.get("ep"), c.get("line")) not in keys
                    and not c.get("not_run")]
            e["evidence"] = (fresh + kept)[:MAX_EVIDENCE]
            resolve(e)
        if not any(before.get(s, (None, 0))[0] != e["status"] for s, e in d["words"].items() if e["status"] in
                   ("conflict", "unverified", "unclear", "two-ways")):
            break
    write_private(a.dict, dump_json(d))
    listened = sum(1 for e in d["words"].values() if any(c.get("ok") for c in e["evidence"]))
    print(json.dumps({"listened": len(by_word), "clipsRun": sum(len(v) for v in by_word.values()),
                      "wordsWithLocatedClip": listened, "summary": summarize(d)}, ensure_ascii=False, indent=1))
    return 0


# ---------------------------------------------------------------------------------------------------- general words
# Words of ordinary Japanese that a synthesizer may read wrongly. The reading comes from the OpenJTalk dictionary (the
# same one the first series used to check), and a word goes into the dictionary only when that dictionary reads it
# one way in every line of the series. A word whose reading depends on the sentence is counted and left to the check
# after synthesis.
JUKUJIKUN = ("景色 眼鏡 果物 田舎 迷子 風邪 七夕 大人 昨夜 今朝 今夜 一昨日 明後日 土産 紅葉 吹雪 時雨 浴衣 太刀 山車 海老 流石 相応 "
             "陽炎 蜃気楼 硝子 煙草 林檎 煉瓦 薔薇 雰囲気 老舗 玄人 素人 名残 為替 五月蠅い 下手 上手 真面目 十八番 意気地 若気 "
             "胡散臭い 野良 梅雨 蚊帳 数珠 母屋 居士 明朝 大和 手伝う 相撲 太陽 眩しい 小豆 海女 硫黄 乳母 笑顔 叔父 伯父 叔母 伯母 乙女 神楽 "
             "河岸 心地 今年 早乙女 清水 時計 三味線 草履 稚児 築山 足袋 友達 真っ赤 真っ青 二十歳 二十日 波止場 日和 博士 竹刀 若人 "
             "木綿 母さん 父さん 兄さん 姉さん 息吹 凸凹 行方 悪戯 悪巧み 弄ぶ 嘲笑 躊躇い 戸惑い 仄か 仄めかす 蠢く 呟く 囁く 俯く").split()
# words whose reading changes with the sentence (more are found by the dictionary itself: a word read two ways)
CONTEXT_WORDS = ("一日 二人 一人 三人 今日 明日 昨日 方 行っ 行き 行く 行け 後 間 中 外 他 日 月 何 人気 上 下 生 角 辛い 怒り 空 "
                 "市場 家 風 木立 見物 大事 色紙 変化 工夫 人間 一方 何分 何時 今 近く 夜 夕べ 重 気 数 開く 空く 明く").split()


FREQUENT_LINES = 30
EASY_WORDS = set("入れ 待て 探偵 銀行 所長 状態 映像 小さな 恵み 実り 行こ 告げよ 汚し 離れる 五郎".split())     # everyday words


def jis1_kanji(ch: str) -> bool:
    """A kanji of JIS X 0208 level 1 (the 2965 everyday ones; the closest list at hand to a school-kanji table)."""
    try:
        b = ch.encode("cp932")
    except UnicodeError:
        return False
    return len(b) == 2 and 0x889F <= (b[0] << 8 | b[1]) <= 0x9872


def rare_kanji(surface: str) -> bool:
    return any(HAS_KANJI.match(c) and c != "々" and not jis1_kanji(c) for c in surface)


def run_tokens(texts: list, work: str, python: str, refresh: bool) -> dict:
    """OpenJTalk's words for every text (asr_cpu.py --tokens, run in the Qwen3-TTS venv)."""
    os.makedirs(work, exist_ok=True)
    inp, outp = os.path.join(work, "tokens_in.json"), os.path.join(work, "tokens.jsonl")
    if refresh or not os.path.isfile(outp):
        write_text(inp, json.dumps(texts, ensure_ascii=False))
        cmd = [python, "-X", "utf8", os.path.join(HERE, "asr_cpu.py"), "--tokens", inp, "--out", outp]
        try:
            rc = subprocess.call(cmd, env=dict(os.environ, CUDA_VISIBLE_DEVICES="", PYTHONUTF8="1"), stderr=subprocess.DEVNULL)
        except OSError as e:
            raise ValueError(f"cannot run {python}: {e}") from e
        if rc != 0:
            raise ValueError(f"asr_cpu.py --tokens exited with {rc}")
    res = read_results(outp)
    return {k: v.get("tokens") for k, v in res.items() if isinstance(v.get("tokens"), list)}


def trial_material(trial_dir: str):
    """(flagged words {word: reading}, rounds' readings {word: reading}) from the first episode's trial: the check
    reports (``readings*check*.json``: ``lines`` -> ``words``) and the fix rounds (``fix.rN.json``: ``changed`` ->
    ``added``)."""
    flagged: dict = {}
    rounds: dict = {}
    if not trial_dir or not os.path.isdir(trial_dir):
        return flagged, rounds
    for name in sorted(os.listdir(trial_dir)):
        path = os.path.join(trial_dir, name)
        if not os.path.isfile(path) or not name.endswith(".json"):
            continue
        if name.startswith("readings") and "check" in name:
            data, _ = load_json(path)
            lines = data.get("lines") if isinstance(data, dict) and isinstance(data.get("lines"), dict) else {}
            for v in lines.values():
                ws = v.get("words") if isinstance(v, dict) and isinstance(v.get("words"), dict) else {}
                for w, r in ws.items():
                    if isinstance(w, str) and isinstance(r, str) and w and clean_reading(r):
                        flagged.setdefault(w, clean_reading(r))
        elif re.match(r"fix\.r\d+\.json$", name):
            data, _ = load_json(path)
            for ch in (data.get("changed") if isinstance(data, dict) and isinstance(data.get("changed"), list) else []):
                for pair in (ch.get("added") if isinstance(ch, dict) and isinstance(ch.get("added"), list) else []):
                    if isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) for x in pair) and clean_reading(pair[1]):
                        rounds.setdefault(pair[0], clean_reading(pair[1]))
    return flagged, rounds


def general_words(d: dict, recs, tokens: dict, flagged: dict, rounds: dict, all_recs=None) -> dict:
    """Add the ordinary words to ``d`` (class "general", ``origin`` "ojt"); returns what was found."""
    words = d["words"]
    d["watch"] = {}
    all_recs = all_recs if all_recs is not None else recs
    old = {s: e for s, e in words.items() if e.get("origin") == "ojt"}
    for s in old:
        del words[s]
    readings: dict = collections.defaultdict(collections.Counter)
    where: dict = collections.defaultdict(set)
    for r in recs:
        for t in tokens.get(f"{r.ep}:{r.id}") or []:
            if not (isinstance(t, list) and len(t) == 3) or not HAS_KANJI.search(t[0]) or len(t[0]) > MAX_WORD:
                continue
            rd = clean_reading(t[1])
            if rd and "記号" not in t[2]:
                readings[t[0]][rd] += 1
                where[t[0]].add((r.ep, r.id))
    manual = set(CONTEXT_WORDS)
    context = {s: {"readings": dict(c), "lines": len(where[s])} for s, c in readings.items() if len(c) > 1}
    found = {"candidates": 0, "taken": 0, "context": 0, "name": 0, "other": 0, "fragment": 0, "frequentFlagged": 0}
    tags: dict = collections.defaultdict(list)
    jukuji = set(JUKUJIKUN)
    for s in readings:
        if s in words and words[s].get("kind") in NAME_KINDS and words[s].get("confidence") in (LOW, NONE):
            tags[s].append("名の候補")
        if s in flagged and len(s) >= 2:
            tags[s].append("検品")
        if rare_kanji(s):
            tags[s].append("表外字")
        if s in jukuji:
            tags[s].append("熟字訓")
        if s in rounds and not re.search(r"[0-9０-９]", s):
            tags[s].append("試作の周")
    names = {s for s, e in words.items() if e.get("kind") in NAME_KINDS}
    # the trial's fix rounds also read compounds the analyser splits (a word and its suffix): taken as they are written
    for s, rd in rounds.items():
        if (s in readings or s in words or len(s) < 2 or not HAS_KANJI.search(s) or re.search(r"[0-9０-９]", s) or s in EASY_WORDS
                or any(n in s for n in names) or len(s) > MAX_WORD):
            continue
        syn, rec, eps_ = count_surface(all_recs, s)
        if syn == 0:
            continue
        e = new_entry("hard")
        e["origin"] = "ojt"
        e["tags"] = ["試作の周"]
        add_candidate(e, rd, SRC_TRIAL)
        e["lines"], e["recorded"], e["episodes"] = syn, rec, eps_
        o = old.get(s)
        if o and isinstance(o.get("decision"), str):
            e["decision"] = o["decision"]
        words[s] = resolve(e)
        found["taken"] += 1
        found["fromRounds"] = found.get("fromRounds", 0) + 1
    for s, tg in tags.items():
        found["candidates"] += 1
        if s in names:
            found["name"] += 1
            e = words[s]
            if e.get("confidence") in (LOW, NONE):          # a name nobody is sure of: the analyser's reading is a choice
                for r_ in readings[s]:
                    add_candidate(e, r_, SRC_OJT)
                resolve(e)
            continue
        if s in manual or s in context:
            found["context"] += 1
            continue
        rd = next(iter(readings[s]))
        if s in words:                    # a hand-written word: OpenJTalk's reading is one more candidate
            add_candidate(words[s], rd, SRC_OJT)
            resolve(words[s])
            found["other"] += 1
            continue
        syn, rec, eps_ = count_surface(all_recs, s)
        if syn == 0:
            continue
        only_checked = set(tg) <= {"検品", "試作の周"} and not rare_kanji(s)
        if only_checked and any(s in n for n in names):
            found["fragment"] += 1              # a piece of a name: the name section reads it
            continue
        if only_checked and (syn > FREQUENT_LINES or s in EASY_WORDS):
            found["frequentFlagged"] += 1       # an everyday word the check flagged in the trial: most likely a false alarm
            d.setdefault("watch", {})[s] = {"reading": rd, "lines": syn, "note": "flagged by the trial's check; left out of the dictionary"}
            continue
        e = new_entry("hard")
        e["origin"] = "ojt"
        e["tags"] = sorted(set(tg))
        add_candidate(e, rd, SRC_OJT)
        if s in rounds and clean_reading(rounds[s]) and sound_key(rounds[s]) != sound_key(rd):
            add_candidate(e, rounds[s], SRC_TRIAL)
        e["lines"], e["recorded"], e["episodes"] = syn, rec, eps_
        o = old.get(s)
        if o:
            e["evidence"] = [c for c in o.get("evidence", []) if isinstance(c, dict)][:MAX_EVIDENCE]
            if isinstance(o.get("decision"), str):
                e["decision"] = o["decision"]
        words[s] = resolve(e)
        found["taken"] += 1
    d["context"] = {"note": "words whose reading changes with the sentence: left to the check after synthesis",
                    "auto": dict(sorted(context.items(), key=lambda kv: -kv[1]["lines"])[:300]),
                    "manual": sorted(s for s in manual if s in readings)}
    found["contextAuto"] = len(context)
    found["contextAutoLines"] = len({x for s in context for x in where[s]})
    found["contextManual"] = len(d["context"]["manual"])
    for e in words.values():
        resolve(e)
    d["words"] = dict(sorted(words.items(), key=lambda kv: (-kv[1]["lines"], kv[0])))
    return found


def cmd_general(a) -> int:
    d, err = load_json(a.dict)
    if err or not isinstance(d, dict) or not isinstance(d.get("words"), dict):
        warn(f"{a.dict}: {err or 'not a dictionary'}")
        return 2
    eps_all = collect_lines(a.adapted)
    recs = [r for r in SC.flat(eps_all) if r.kind in ("synth", "sound")]
    texts = [{"id": f"{r.ep}:{r.id}", "text": r.text} for r in recs if r.text.strip()]
    tokens = run_tokens(texts, a.work, a.python, a.refresh)
    flagged, rounds = trial_material(a.trial)
    found = general_words(d, recs, tokens, flagged, rounds, SC.flat(eps_all))
    found.update(trialFlagged=len(flagged), trialRoundReadings=len(rounds))
    write_private(a.dict, dump_json(d))
    print(json.dumps({"general": found, "summary": summarize(d)}, ensure_ascii=False, indent=1))
    return 0


# ---------------------------------------------------------------------------------------------------- decisions
def load_decisions(path) -> dict[str, str]:
    d, err = load_json(path)
    if err or not isinstance(d, dict):
        raise ValueError(f"{path}: {err or 'not an object'}")
    inner = d.get("decisions") if isinstance(d.get("decisions"), dict) else d
    out = {}
    for k, v in inner.items():
        if isinstance(k, str) and isinstance(v, str) and k and len(k) <= MAX_WORD:
            v = v.strip()
            if v == "-" or clean_reading(v):
                out[k] = v
    return out


def apply_decisions(d: dict, decisions: dict[str, str]) -> int:
    n = 0
    for s, v in decisions.items():
        e = d["words"].get(s)
        if e is None:
            continue
        e["decision"] = v
        resolve(e)
        n += 1
    return n


def cmd_decide(a) -> int:
    d, err = load_json(a.dict)
    if err or not isinstance(d, dict) or not isinstance(d.get("words"), dict):
        warn(f"{a.dict}: {err or 'not a dictionary'}")
        return 2
    try:
        dec = load_decisions(a.decisions)
    except ValueError as e:
        warn(str(e))
        return 2
    n = apply_decisions(d, dec)
    write_private(a.dict, dump_json(d))
    print(json.dumps({"decisions": len(dec), "applied": n}, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------------------------------- applying
def usable(e: dict, min_conf: str) -> bool:
    return bool(e.get("reading")) and CONF_RANK.get(e.get("confidence"), 0) >= CONF_RANK[min_conf]


def make_patterns(words: dict[str, dict], min_conf: str):
    """[(compiled alternation, {surface: (reading, kind)})] in the order they are tried: names (anywhere), hard words
    and letters (not inside a longer run), single kanji (only quoted)."""
    names, bounded, quoted = {}, {}, {}
    for s, e in words.items():
        if not usable(e, min_conf) or not s or len(s) > MAX_WORD:
            continue
        pair = (e["reading"], e["kind"])
        if len(s) == 1 and HAS_KANJI.search(s):
            quoted[s] = pair
        elif e["kind"] in ("hard", "acronym", "term", "item"):
            bounded[s] = pair
        else:
            names[s] = pair
    out = []
    for table, pre, post in ((names, "", ""), (bounded, rf"(?<![{KANJI_CLASS}Ａ-Ｚ])", rf"(?![{KANJI_CLASS}Ａ-Ｚ])"),
                             (quoted, "(?<=『)", "(?=』)")):
        if table:
            keys = sorted(table, key=len, reverse=True)
            out.append((re.compile(pre + "(?:" + "|".join(re.escape(k) for k in keys) + ")" + post), table))
    return out


def ruby_words(text: str, patterns, used: set | None = None, kinds: set | None = None) -> str:
    """Every dictionary word outside existing ruby as ｜word《reading》 (the first pattern that matches wins; the ruby
    one pattern wrote is not looked into by the next)."""
    def one(table):
        def sub(m):
            r, kind = table[m.group(0)]
            if used is not None:
                used.add(m.group(0))
            if kinds is not None:
                kinds.add(kind)
            return f"｜{m.group(0)}《{r}》"
        return sub
    for rx, table in patterns:
        text = "".join(seg if is_ruby else rx.sub(one(table), seg) for is_ruby, seg in TR.split_ruby(text))
    return text


RUBY_ONE = re.compile(r"[｜|]([^《｜|]+)《([^》]*)》|([一-鿿々]+)《([^》]*)》")


def check_existing(text: str, rd: str, words: dict[str, dict]) -> list[dict]:
    """Compare a line's own reading with the dictionary: the ruby the adapter wrote, or the kana the whole line was
    rewritten in. Returns the disagreements {word, dictionary, line, fixable}."""
    out = []
    ruby = {}
    for m in RUBY_ONE.finditer(rd):
        ruby[m.group(1) if m.group(1) is not None else m.group(3)] = m.group(2) if m.group(2) is not None else m.group(4)
    for s, e in words.items():
        if not e.get("reading") or s not in text or e["kind"] not in NAME_KINDS + OTHER_KINDS:
            continue
        want = e["reading"]
        if s in ruby:
            if sound_key(clean_reading(ruby[s])) != sound_key(want):
                out.append({"word": s, "dictionary": want, "line": ruby[s], "fixable": True})
        elif s in rd:
            continue
        elif want not in to_hira(rd):
            if not clean_reading(to_hira(rd)) and HAS_KANJI.search(rd):
                continue
            out.append({"word": s, "dictionary": want, "line": "(whole line in kana)", "fixable": False})
    return out


def line_reading(ln: dict, patterns, words, min_conf: str, stats: dict, report: list, ep: int):
    """The new ``reading`` of a line to be synthesized, or None when it needs none."""
    text = ln.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        return None
    rd = ln.get("reading") if isinstance(ln.get("reading"), str) and ln["reading"].strip() else ""
    base = rd or text
    if rd:
        for dis in check_existing(text, rd, words):
            keep = dis["fixable"] and words[dis["word"]]["source"] == SRC_REC
            report.append({"episode": ep, "line": ln.get("id"), **dis, "action": "dictionary" if keep else "kept"})
            if keep:
                base = re.sub(r"(?:[｜|]" + re.escape(dis["word"]) + r"|" + re.escape(dis["word"]) + r")《[^》]*》",
                              "｜" + dis["word"] + "《" + dis["dictionary"] + "》", base)
    used: set = set()
    kinds: set = set()
    new = ruby_words(base, patterns, used, kinds)
    counted = counted_ruby(new)
    has_counted = counted != new
    new = counted
    if new == (rd or text) or len(new) > MAX_TEXT:
        return None
    if kinds & set(NAME_KINDS):
        stats["names"] += 1
    if has_counted:
        stats["counters"] += 1
    if kinds & set(OTHER_KINDS):
        stats["other"] += 1
    stats["changed"] += 1
    return new


def synthesized(ln) -> bool:
    return (isinstance(ln, dict) and ln.get("kind") != "direction" and not ln.get("voiceFile") and ln.get("spoken") is not False
            and isinstance(ln.get("text"), str))


def apply_script(script: dict, patterns, words, min_conf: str, ep: int, report: list) -> dict:
    stats = collections.Counter()
    scenes = script.get("scenes") if isinstance(script.get("scenes"), list) else []
    digit_left = 0
    for sc in scenes:
        lines = sc.get("lines") if isinstance(sc, dict) and isinstance(sc.get("lines"), list) else []
        for ln in lines:
            if not synthesized(ln):
                continue
            stats["synth"] += 1
            new = line_reading(ln, patterns, words, min_conf, stats, report, ep)
            if new is not None:
                ln["reading"] = new
            final = ln.get("reading") if isinstance(ln.get("reading"), str) and ln["reading"].strip() else ln["text"]
            if any(not is_ruby and re.search(rf"[{D}]", seg) for is_ruby, seg in TR.split_ruby(final)):
                digit_left += 1
    stats["digit_lines_left"] = digit_left
    return dict(stats)


def cmd_apply(a) -> int:
    d, err = load_json(a.dict)
    if err or not isinstance(d, dict) or not isinstance(d.get("words"), dict):
        warn(f"{a.dict}: {err or 'not a dictionary'}")
        return 2
    if a.decisions:
        try:
            apply_decisions(d, load_decisions(a.decisions))
        except ValueError as e:
            warn(str(e))
            return 2
    src, dst = os.path.abspath(a.input), os.path.abspath(a.out)
    if os.path.normcase(src) == os.path.normcase(dst):
        warn("--in and --out are the same folder; the input is never changed")
        return 2
    if inside_repo(dst):
        warn(f"{dst}: inside the repository; the scripts hold the lines of the game")
        return 2
    patterns = make_patterns(d["words"], a.min_confidence)
    os.makedirs(dst, exist_ok=True)
    totals = collections.Counter()
    per_ep, report = {}, []
    for name in sorted(os.listdir(src)):
        m = re.search(r"\.ep(\d+)\.fcscript\.json$", name)
        if not m:
            continue
        ep = int(m.group(1))
        path = os.path.join(src, name)
        if os.path.getsize(path) > MAX_FILE:
            warn(f"{name}: too large")
            continue
        with io.open(path, encoding="utf-8", newline="") as f:
            raw = f.read()
        crlf = "\r\n" in raw
        script = json.loads(raw)
        if not isinstance(script, dict):
            warn(f"{name}: not an object")
            continue
        st = apply_script(script, patterns, d["words"], a.min_confidence, ep, report)
        per_ep[ep] = st
        totals.update(st)
        write_private(os.path.join(dst, name), dump_json(script).replace("\n", "\r\n" if crlf else "\n"), newline="")
    rep = {"perEpisode": per_ep, "total": dict(totals), "mismatches": report,
           "minConfidence": a.min_confidence}
    if a.report:
        write_private(a.report, dump_json(rep))
    print(json.dumps({"episodes": len(per_ep), "total": dict(totals), "mismatches": len(report), "out": dst},
                     ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------------------------------- confirmation page
REASON_JA = {"no-reading": "読みが無い", "low-confidence": "確度が低い(推測)", "not-verified": "録音から切り出せなかった(未確認)",
             "two-ways": "候補の読みが 2 通り", "recording-differs": "録音の聞こえ方が辞書と違う", "burst-differs": "前作と読みが違う",
             "one-clip": "録音 1 本だけの推定", "recording-varies": "録音ごとに聞こえ方が違う(辞書の読みに合う録音もある)", "long-vowel": "長音(おう/おお)は推定", "heard-only": "辞書に候補が無く、録音の聞こえ方だけで決めた読み", "table-guess": "登場人物表の読みが推定"}


def confirm_item(s: str, e: dict):
    if e["status"] in ("decided", "decided-skip"):
        return None
    if e["kind"] == "acronym" and e["confidence"] != NONE:
        return None
    rs = [r for r in e["reasons"] if r in REASON_JA]
    if not rs or not HAS_KANJI.search(s):
        return None
    if e["kind"] == "hard" and (rs == ["burst-differs"] or (e.get("origin") == "ojt" and rs == ["recording-differs"])):
        return None
    return rs


def context_of(text: str, word: str, width: int = 24) -> str:
    i = text.find(word)
    if i < 0:
        return text[: 2 * width]
    return ("…" if i > width else "") + text[max(0, i - width): i + len(word) + width] + ("…" if len(text) > i + len(word) + width else "")


def build_confirm_data(d: dict, wav_dir: str, rel_dir: str = "wav") -> tuple[list[dict], list[tuple[str, str]]]:
    items, copies = [], []
    for s, e in d["words"].items():
        reasons = confirm_item(s, e)
        if reasons is None:
            continue
        clips = []
        for n, c in enumerate(e["evidence"][:3]):
            wav = c.get("wav")
            if not isinstance(wav, str) or not os.path.isfile(wav):
                continue
            fname = f"{c.get('ep')}_{c.get('line')}.wav"
            fname = re.sub(r"[^0-9A-Za-z_.\-]", "_", fname)
            copies.append((wav, os.path.join(wav_dir, fname)))
            clips.append({"src": f"{rel_dir}/{fname}", "ep": c.get("ep"), "line": c.get("line"),
                          "context": context_of(c.get("text") or "", s), "heard": c.get("heard") or "",
                          "ok": bool(c.get("ok")), "whisper": c.get("whisper") or ""})
        cands = []
        for c in e["candidates"]:
            cands.append({"reading": c["reading"], "source": c["source"]})
        for g in e.get("heardGroups") or []:
            gr = clean_reading(g["reading"])
            if gr and not any(sound_key(gr) == sound_key(c["reading"]) for c in cands):
                cands.append({"reading": gr, "source": SRC_HEARD + (f" {g['n']}本" if g.get("n") else "")})
        items.append({"word": s, "kind": e["kind"], "reading": e["reading"], "source": e["source"],
                      "confidence": e["confidence"], "burst": e["burst"], "lines": e["lines"], "recorded": e["recorded"],
                      "episodes": SC.eps_text(e["episodes"]) if e["episodes"] else "", "reasons": [REASON_JA[r] for r in reasons],
                      "candidates": cands, "clips": clips, "note": e.get("note", "")})
    items.sort(key=lambda x: (-x["lines"], x["word"]))
    return items, copies


PAGE = """<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>読みの確認</title>
<style>
:root{--bg:#fff;--fg:#1c1c1c;--mut:#666;--line:#d8d8d8;--acc:#1a5fb4;--card:#f6f6f6;--ok:#1e7a34}
@media (prefers-color-scheme:dark){:root{--bg:#1b1b1b;--fg:#e8e8e8;--mut:#aaa;--line:#444;--acc:#7db3ff;--card:#262626;--ok:#6fd08a}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.6 "Yu Gothic UI","Meiryo",sans-serif}
header{position:sticky;top:0;background:var(--bg);border-bottom:1px solid var(--line);padding:8px 16px;z-index:2}
header h1{font-size:17px;margin:0 0 4px}
main{padding:8px 16px 80px;max-width:1000px;margin:0 auto}
.item{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 14px;margin:12px 0}
.item.done{border-color:var(--ok)}
.w{font-size:20px;font-weight:bold}
.meta{color:var(--mut);font-size:13px}
.why{color:#b3501e;font-size:13px}
.opts label{display:inline-block;margin:2px 14px 2px 0}
.clip{margin:6px 0;padding:4px 0;border-top:1px dashed var(--line)}
.clip audio{height:30px;vertical-align:middle}
input[type=text]{font:inherit;padding:2px 6px;width:11em}
button{font:inherit;padding:4px 12px;cursor:pointer}
.bar span{margin-right:14px}
</style></head><body>
<header><h1>読みの確認 <span id="count" class="meta"></span></h1>
<div class="bar"><button id="export">decisions.json を書き出す</button>
<label>決定を読み込む <input type="file" id="import" accept=".json"></label>
<label><input type="checkbox" id="hide"> 決めたものを隠す</label>
<span class="meta">語ごとに正しい読みを選ぶか、ひらがなで入力します。「ルビなし」は合成にまかせます。選んだものは書き出すまでこの画面だけに残ります。</span></div></header>
<main id="list"></main>
<script>
const ITEMS = __DATA__;
const state = {};
try { Object.assign(state, JSON.parse(localStorage.getItem('readings_ng_confirm') || '{}')); } catch (e) {}
function save(){ try { localStorage.setItem('readings_ng_confirm', JSON.stringify(state)); } catch (e) {} }
function el(tag, attrs, ...kids){ const e=document.createElement(tag); for(const k in (attrs||{})){ if(k==='class')e.className=attrs[k]; else if(k==='text')e.textContent=attrs[k]; else e.setAttribute(k,attrs[k]); } for(const c of kids){ if(c!=null) e.append(c.nodeType?c:document.createTextNode(c)); } return e; }
function render(){
  const list=document.getElementById('list'); list.replaceChildren();
  const hide=document.getElementById('hide').checked; let n=0, done=0;
  ITEMS.forEach((it,idx)=>{
    const val=state[it.word]; const has=val!==undefined&&val!=='';
    n++; if(has) done++;
    if(hide&&has) return;
    const card=el('div',{class:'item'+(has?' done':''),id:'w'+idx});
    card.append(el('div',{},el('span',{class:'w',text:it.word}),' ',el('span',{class:'meta',text:`${it.kind} / ${it.lines} 行(録音のある行 ${it.recorded})/ 話: ${it.episodes} / 辞書: ${it.reading||'なし'} (${it.source||'-'}, 確度 ${it.confidence})${it.burst?' / 前作: '+it.burst:''}`})));
    card.append(el('div',{class:'why',text:it.reasons.join(' / ')}));
    if(it.note) card.append(el('div',{class:'meta',text:it.note}));
    const opts=el('div',{class:'opts'});
    const name='r'+idx;
    const mk=(value,label)=>{ const id=name+'_'+opts.children.length; const r=el('input',{type:'radio',name:name,id:id}); r.checked=(val===value);
      r.addEventListener('change',()=>{state[it.word]=value;save();updateCount();card.classList.add('done');});
      return el('label',{},r,' '+label); };
    it.candidates.forEach(c=>opts.append(mk(c.reading,`${c.reading}(${c.source})`)));
    opts.append(mk('-','ルビなし(合成にまかせる)'));
    const inp=el('input',{type:'text',placeholder:'ひらがなで入力'});
    const known=it.candidates.some(c=>c.reading===val)||val==='-';
    if(has&&!known) inp.value=val;
    inp.addEventListener('change',()=>{ const v=inp.value.trim(); if(v){state[it.word]=v;} else {delete state[it.word];} save(); updateCount(); });
    opts.append(el('span',{},'  その他: ',inp));
    card.append(opts);
    it.clips.forEach(c=>{
      const row=el('div',{class:'clip'});
      const a=el('audio',{controls:'',preload:'none',src:c.src});
      row.append(a,' ',el('span',{class:'meta',text:`${c.ep}話 ${c.line} 「${c.context}」 聞こえた読み: ${c.heard||'(切り出せず)'}${c.ok?'':' (不確か)'}`}));
      if(c.whisper) row.append(el('div',{class:'meta',text:'Whisper: '+c.whisper}));
      card.append(row);
    });
    if(!it.clips.length) card.append(el('div',{class:'meta',text:'この語を言っている録音はありません。'}));
    list.append(card);
  });
  document.getElementById('count').textContent=`${done} / ${n} 語を決定`;
}
function updateCount(){ const n=ITEMS.length; const d=ITEMS.filter(i=>state[i.word]!==undefined&&state[i.word]!=='').length; document.getElementById('count').textContent=`${d} / ${n} 語を決定`; }
document.getElementById('hide').addEventListener('change',render);
document.getElementById('export').addEventListener('click',()=>{
  const out={}; ITEMS.forEach(i=>{ const v=state[i.word]; if(v!==undefined&&v!=='') out[i.word]=v; });
  const blob=new Blob([JSON.stringify({decisions:out},null,1)],{type:'application/json'});
  const a=document.createElement('a'); a.href=URL.createObjectURL(blob); a.download='decisions.json'; document.body.append(a); a.click(); a.remove();
});
document.getElementById('import').addEventListener('change',ev=>{
  const f=ev.target.files[0]; if(!f) return; const r=new FileReader();
  r.onload=()=>{ try{ const j=JSON.parse(r.result); const d=j.decisions||j; for(const k in d){ if(typeof d[k]==='string') state[k]=d[k]; } save(); render(); }catch(e){ alert('読み込めませんでした: '+e.message); } };
  r.readAsText(f);
});
render();
</script></body></html>
"""


def cmd_confirm(a) -> int:
    d, err = load_json(a.dict)
    if err or not isinstance(d, dict) or not isinstance(d.get("words"), dict):
        warn(f"{a.dict}: {err or 'not a dictionary'}")
        return 2
    if a.decisions:
        try:
            apply_decisions(d, load_decisions(a.decisions))
        except ValueError as e:
            warn(str(e))
            return 2
    out_dir = os.path.abspath(a.out_dir)
    wav_dir = os.path.join(out_dir, "wav")
    items, copies = build_confirm_data(d, wav_dir)
    os.makedirs(wav_dir, exist_ok=True)
    copied = 0
    for dst, src in {dst: src for src, dst in copies}.items():
        try:
            shutil.copyfile(src, dst)
            copied += 1
        except OSError as e:
            warn(f"{src}: {e}")
    data = json.dumps(items, ensure_ascii=False).replace("</", "<\\/").replace("<!--", "<\\!--")
    write_private(os.path.join(out_dir, "confirm.html"), PAGE.replace("__DATA__", data))
    print(json.dumps({"items": len(items), "wavs": copied, "page": os.path.join(out_dir, "confirm.html"),
                      "withoutRecording": sum(1 for i in items if not i["clips"])}, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------------------------------- main
def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dict", default=DEFAULT_DICT, help="the dictionary (outside the repository)")
    b = sub.add_parser("build", parents=[common], help="collect names and hard words into the dictionary")
    b.add_argument("--adapted", default=DEFAULT_ADAPTED)
    b.add_argument("--table", default=SC.DEFAULT_TABLE)
    b.add_argument("--names", nargs="*", default=[SC.DEFAULT_NAMES[0]], help="name files {name: kana} (drafts)")
    b.add_argument("--burst-names", default=DEFAULT_BURST_NAMES, help="the first series' names, for the comparison")
    b.add_argument("--seed", default=DEFAULT_SEED)
    v = sub.add_parser("verify", parents=[common], help="listen to the recordings for the uncertain words")
    v.add_argument("--adapted", default=DEFAULT_ADAPTED)
    v.add_argument("--work", default=DEFAULT_WORK)
    v.add_argument("--max-clips", type=int, default=300)
    v.add_argument("--per-word", type=int, default=3)
    v.add_argument("--also-known", type=int, default=0, help="also check this many well-known names with one clip each")
    v.add_argument("--python", default=DEFAULT_PY)
    v.add_argument("--whisper", default=DEFAULT_WHISPER)
    v.add_argument("--ctc", default=DEFAULT_CTC)
    v.add_argument("--threads", type=int, default=6)
    v.add_argument("--plan-only", action="store_true")
    v.add_argument("--fresh", action="store_true", help="forget the evidence of earlier runs first")
    v.add_argument("--no-run", action="store_true", help="do not run the recogniser; use the results already in --work")
    g = sub.add_parser("general", parents=[common], help="ordinary words that may be misread (OpenJTalk's reading, the trial's findings)")
    g.add_argument("--adapted", default=DEFAULT_ADAPTED)
    g.add_argument("--work", default=DEFAULT_WORK)
    g.add_argument("--python", default=DEFAULT_PY)
    g.add_argument("--trial", default=DEFAULT_TRIAL, help="the first episode's trial folder (read only)")
    g.add_argument("--refresh", action="store_true", help="run the analyser again")
    p = sub.add_parser("apply", parents=[common], help="write `reading` into a copy of the scripts")
    p.add_argument("--in", dest="input", default=DEFAULT_ADAPTED)
    p.add_argument("--out", default=DEFAULT_READ)
    p.add_argument("--decisions")
    p.add_argument("--min-confidence", choices=[HIGH, MID, LOW], default=MID)
    p.add_argument("--report", help="JSON report (counts per episode, disagreements with lines' own readings)")
    c = sub.add_parser("confirm", parents=[common], help="the page a person decides on")
    c.add_argument("--out-dir", default=DEFAULT_DIR)
    c.add_argument("--decisions")
    k = sub.add_parser("decide", parents=[common], help="put decisions.json into the dictionary")
    k.add_argument("--decisions", required=True)
    a = ap.parse_args(argv)
    try:
        return {"build": cmd_build, "verify": cmd_verify, "apply": cmd_apply, "confirm": cmd_confirm,
                "decide": cmd_decide, "general": cmd_general}[a.cmd](a)
    except ValueError as e:
        warn(str(e))
        return 2


if __name__ == "__main__":
    sys.exit(main())
