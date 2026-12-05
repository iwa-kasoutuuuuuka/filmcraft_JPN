"""Kana to phonemes, without a parser.

The suites carry the expected reading in kana written by hand, so scoring does not depend on a
morphological analyser. This module turns that kana into the phoneme set of open_jtalk (the one the
phoneme recogniser `japanese-hubert-base-phoneme-ctc-v4` emits): a i u e o N cl k s sh ch ts ky ...

Readings are written as pronounced: the particles は / へ are written わ / え (を is read o anyway),
long vowels as the sounds (とうきょう or トーキョー both work: ou / ei and ー are folded the same way
on both sides when comparing). Spaces and punctuation are ignored.
"""

from __future__ import annotations

import re
import unicodedata

MAX_READING = 4000

_SINGLE = {
    "ア": "a", "イ": "i", "ウ": "u", "エ": "e", "オ": "o",
    "カ": "k a", "キ": "k i", "ク": "k u", "ケ": "k e", "コ": "k o",
    "ガ": "g a", "ギ": "g i", "グ": "g u", "ゲ": "g e", "ゴ": "g o",
    "サ": "s a", "シ": "sh i", "ス": "s u", "セ": "s e", "ソ": "s o",
    "ザ": "z a", "ジ": "j i", "ズ": "z u", "ゼ": "z e", "ゾ": "z o",
    "タ": "t a", "チ": "ch i", "ツ": "ts u", "テ": "t e", "ト": "t o",
    "ダ": "d a", "ヂ": "j i", "ヅ": "z u", "デ": "d e", "ド": "d o",
    "ナ": "n a", "ニ": "n i", "ヌ": "n u", "ネ": "n e", "ノ": "n o",
    "ハ": "h a", "ヒ": "h i", "フ": "f u", "ヘ": "h e", "ホ": "h o",
    "バ": "b a", "ビ": "b i", "ブ": "b u", "ベ": "b e", "ボ": "b o",
    "パ": "p a", "ピ": "p i", "プ": "p u", "ペ": "p e", "ポ": "p o",
    "マ": "m a", "ミ": "m i", "ム": "m u", "メ": "m e", "モ": "m o",
    "ヤ": "y a", "ユ": "y u", "ヨ": "y o",
    "ラ": "r a", "リ": "r i", "ル": "r u", "レ": "r e", "ロ": "r o",
    "ワ": "w a", "ヰ": "i", "ヱ": "e", "ヲ": "o", "ン": "N", "ッ": "cl", "ヴ": "v u",
    # small kana on their own
    "ァ": "a", "ィ": "i", "ゥ": "u", "ェ": "e", "ォ": "o", "ャ": "y a", "ュ": "y u", "ョ": "y o", "ヮ": "w a",
    "ヵ": "k a", "ヶ": "k e",
}

_PAIRS: dict[str, str] = {}
for _head, _c in (("キ", "ky"), ("ギ", "gy"), ("ニ", "ny"), ("ヒ", "hy"), ("ビ", "by"), ("ピ", "py"), ("ミ", "my"), ("リ", "ry")):
    _PAIRS.update({_head + "ャ": _c + " a", _head + "ュ": _c + " u", _head + "ョ": _c + " o", _head + "ェ": _c + " e"})
for _head, _c in (("シ", "sh"), ("ジ", "j"), ("チ", "ch"), ("ヂ", "j")):
    _PAIRS.update({_head + "ャ": _c + " a", _head + "ュ": _c + " u", _head + "ョ": _c + " o", _head + "ェ": _c + " e"})
_PAIRS.update({
    "ティ": "t i", "ディ": "d i", "トゥ": "t u", "ドゥ": "d u", "テュ": "ty u", "デュ": "dy u",
    "ファ": "f a", "フィ": "f i", "フェ": "f e", "フォ": "f o", "フュ": "fy u",
    "ウィ": "w i", "ウェ": "w e", "ウォ": "w o",
    "ヴァ": "v a", "ヴィ": "v i", "ヴェ": "v e", "ヴォ": "v o", "ヴュ": "by u",
    "ツァ": "ts a", "ツィ": "ts i", "ツェ": "ts e", "ツォ": "ts o",
    "クァ": "kw a", "クヮ": "kw a", "グァ": "gw a", "グヮ": "gw a",
    "イェ": "y e", "スィ": "s i", "ズィ": "z i",
})

SMALL = set("ァィゥェォャュョヮ")
VOWELS = {"a", "i", "u", "e", "o"}
IGNORED = re.compile(r"[\s　、。，．,.!！?？…‥・「」『』（）()［］\[\]〈〉《》｜|〜～―‐\-~♪☆“”\"'’：:；;]")


def to_katakana(s: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


def to_hiragana(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in s)


def normalize_reading(s: str) -> str:
    """NFKC (half-width katakana to full width), katakana, nothing ignorable left."""
    if not isinstance(s, str):
        return ""
    s = unicodedata.normalize("NFKC", s[:MAX_READING])
    return IGNORED.sub("", to_katakana(s))


def phonemes(reading: str) -> tuple[list[str], list[int], list[str]]:
    """(phonemes, index of the source character in `reading` for each phoneme, characters not understood).

    Indices refer to the reading as given (before anything is removed), so a word found in the
    reading can be mapped to its phonemes."""
    out: list[str] = []
    own: list[int] = []
    bad: list[str] = []
    if not isinstance(reading, str):
        return out, own, ["<not a string>"]
    text = unicodedata.normalize("NFKC", reading[:MAX_READING])
    kata = to_katakana(text)
    i, n = 0, len(kata)
    while i < n:
        c = kata[i]
        pair = kata[i:i + 2]
        if pair in _PAIRS:
            for p in _PAIRS[pair].split():
                out.append(p)
                own.append(i)
            i += 2
            continue
        if c in _SINGLE:
            for p in _SINGLE[c].split():
                out.append(p)
                own.append(i)
        elif c == "ー":
            prev = next((p for p in reversed(out) if p in VOWELS), None)
            if prev is not None and out and out[-1] in VOWELS:
                out.append(prev)
                own.append(i)
            elif out and out[-1] == "N":
                out.append("N")
                own.append(i)
        elif IGNORED.match(c):
            pass
        else:
            bad.append(c)
        i += 1
    return out, own, bad


def morae(reading: str) -> int:
    """Number of morae (っ, ん and ー count; small ゃゅょぁぃぅぇぉ do not)."""
    n = 0
    for c in normalize_reading(reading):
        if c in SMALL:
            continue
        if c in _SINGLE or c == "ー":
            n += 1
    return n


def is_kana_reading(s: str) -> bool:
    """True when `s` has only kana (and ignorable marks), at least one kana."""
    ph, _, bad = phonemes(s)
    return bool(ph) and not bad


def find_words(reading: str, words: list[str]) -> list[tuple[int, int] | None]:
    """Character span of each word reading in `reading`, searched in order (each after the previous
    one), comparing katakana with ignorable marks removed. None when a word is not found."""
    kata = to_katakana(unicodedata.normalize("NFKC", reading[:MAX_READING]))
    # positions of the characters that count, so spans map back to the original string
    keep = [i for i, c in enumerate(kata) if not IGNORED.match(c)]
    flat = "".join(kata[i] for i in keep)
    spans: list[tuple[int, int] | None] = []
    pos = 0
    for w in words:
        key = normalize_reading(w)
        if not key:
            spans.append(None)
            continue
        at = flat.find(key, pos)
        if at < 0:
            spans.append(None)
            continue
        spans.append((keep[at], keep[at + len(key) - 1] + 1))
        pos = at + len(key)
    return spans
