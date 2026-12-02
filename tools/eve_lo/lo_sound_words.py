#!/usr/bin/env python3
"""List the candidate sound words of a Lost One script (lines that should be a subtitle and a sound,
not spoken): `トゥルルルル……`, `ガチャ`, `バタン！`. Nothing is applied; the list is for a person.

    python tools/eve_lo/lo_sound_words.py --in E:/filmcraft_JPN/lostone_out/script/lostone.fcscript.json \
        --md E:/filmcraft_JPN/lostone_out/script/sound_words.md --json E:/filmcraft_JPN/lostone_out/script/sound_words.json

Conservative (the NG rule misfired on katakana names and questions): only narration (no speaker,
no recording), only katakana with ー ッ ～ … ！ and the like, and short. Confidence:

- `high`: at most 8 katakana, and a repeated sound (トゥルルル, ドンドン), a small ッ / ー / ～ in it,
  or an effect (`sfxName`) on the line;
- `medium`: katakana only, at most 12, none of those signs (`ガチャ`, `カチ`) — mostly sounds, a few
  could be a word;
- `low`: hiragana-only short narration with ー / っ / ～ (`ぐぅ～`), or katakana with a ？.

Lines that are already `spoken: false` (punctuation only) are not listed. Standard library only.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lo_to_script import NARRATOR, RouteError, read_json, write_json  # noqa: E402

PUNCT = "…‥。、・！？!?〜～ー―－-　 「」『』（）()♪☆★"
KATA_RE = re.compile(r"^[\u30a1-\u30fa\u30fc\u30fd\u30fe]+$")
HIRA_RE = re.compile(r"^[\u3041-\u3096\u30fc]+$")


def core(text: str) -> str:
    return "".join(ch for ch in text if ch not in PUNCT)


def repeated(s: str) -> bool:
    if re.search(r"(.)\1", s):
        return True
    for n in (2, 3):
        for i in range(0, max(0, len(s) - 2 * n + 1)):
            if s[i:i + n] == s[i + n:i + 2 * n]:
                return True
    return False


def classify(ln: dict) -> str | None:
    if ln.get("speaker") not in (NARRATOR, None) or ln.get("voiceFile") or ln.get("spoken") is False:
        return None
    if ln.get("kind") == "direction":
        return None
    text = str(ln.get("text", ""))
    c = core(text)
    if not c:
        return None
    if KATA_RE.match(c):
        if "？" in text or "?" in text:
            return "low"
        signs = "ッ" in c or "ー" in text or "～" in text or "〜" in text or repeated(c) or ln.get("sfxName")
        if len(c) <= 8 and signs:
            return "high"
        if len(c) <= 12:
            return "medium"
        return None
    if HIRA_RE.match(c) and len(c) <= 6 and ("っ" in c or "ー" in text or "～" in text or "〜" in text):
        return "low"
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--in", dest="inp", default="E:/filmcraft_JPN/lostone_out/script/lostone.fcscript.json")
    ap.add_argument("--md", default="E:/filmcraft_JPN/lostone_out/script/sound_words.md")
    ap.add_argument("--json", default="E:/filmcraft_JPN/lostone_out/script/sound_words.json")
    a = ap.parse_args(argv)
    try:
        s = read_json(a.inp)
    except RouteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    cands = []
    for sc in s.get("scenes", []):
        for ln in sc.get("lines", []):
            conf = classify(ln)
            if conf:
                cands.append({"id": ln["id"], "text": ln.get("text", ""), "confidence": conf,
                              "sfxName": ln.get("sfxName"), "scene": sc.get("id")})
    by_conf = collections.Counter(c["confidence"] for c in cands)
    texts: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for c in cands:
        texts[c["confidence"]][c["text"]] += 1
    write_json(a.json, {"version": 1, "source": a.inp, "applied": False, "counts": dict(by_conf),
                        "candidates": cands})
    narr = sum(1 for sc in s.get("scenes", []) for ln in sc.get("lines", []) if ln.get("speaker") == NARRATOR)
    o = ["# 擬音の候補(字幕+効果音にして、読ませない行)", "",
         f"作成: `tools/eve_lo/lo_sound_words.py`(入力 `{os.path.basename(a.inp)}`)。**まだ台本には入れていない**(候補だけ)。"
         "行 id の一覧は `sound_words.json`。", "",
         "選び方(控えめ): 話者の無い地の文で、録音の無い行だけ。カタカナと ー ッ ～ … ！ などだけの短い行。"
         "NG で人名のカタカナや問いかけに誤って当たったため、？の付く行は low、漢字・ひらがなを含む行は対象外。", "",
         f"- 地の文 {narr:,} 行のうち候補 {len(cands):,} 行: high {by_conf.get('high', 0)}、medium {by_conf.get('medium', 0)}、"
         f"low {by_conf.get('low', 0)}", "",
         "| 確度 | 決まり | 当てるなら |", "|---|---|---|",
         "| high | カタカナ 8 字以内で、繰り返し(トゥルルル)・ッ・ー・～ のどれか、または効果音付き | そのまま `spoken: false` |",
         "| medium | カタカナ 12 字以内、上の印なし(ガチャ、カチ) | ざっと目で見てから |",
         "| low | ひらがなだけの短い ー/っ/～ 入り、または ？付きのカタカナ | 1 行ずつ確かめる |", ""]
    for conf in ("high", "medium", "low"):
        o += [f"## {conf}(異なり {len(texts[conf])} 種、{by_conf.get(conf, 0)} 行)", "",
              "| 文 | 回数 |", "|---|---|"]
        for t, n in texts[conf].most_common(60 if conf != "low" else 200):
            o.append(f"| {t} | {n} |")
        if len(texts[conf]) > 60 and conf != "low":
            o.append(f"| …ほか {len(texts[conf]) - 60} 種 | |")
        o.append("")
    with open(a.md, "w", encoding="utf-8") as fh:
        fh.write("\n".join(o))
    print(json.dumps(dict(by_conf), ensure_ascii=False), len(cands))
    return 0


if __name__ == "__main__":
    sys.exit(main())
