#!/usr/bin/env python3
"""Majority vote on reading candidates (stage 2-4 of docs/knowhow/tts-reading-candidates.md).

Reads the candidate files of two models (``<dir>/sonnet/*.json``, ``<dir>/opus/*.json``; the file stem is a
two-digit number, optionally with an ``ep`` prefix) and, with ``--third``, the third model's answers for the split
words, and writes under ``--out``:

* ``dict.json``   words found in the name dictionary (``--names``, flat JSON): the dictionary reading is used, no vote
* ``agree.json``  both models gave the same reading (provisional reading, goes to the listening check)
* ``single.json`` only one model listed the word (its reading is provisional)
* ``split.json``  the models disagree: input for stage 4 (id, text of the line, surface only: no readings shown)
* ``decided.json`` after ``--third``: two or more votes agree; ``open.json``: all three differ (undecided)

Readings are compared after unifying hiragana/katakana and long vowels. Never crashes on bad input: exit code 2.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

LONG_O = "おこそとのほもよろをごぞどぼぽょ"
LONG_E = "えけせてねへめれげぜでべぺ"


class VoteError(Exception):
    pass


def norm(s: str) -> str:
    out = []
    for ch in s:
        o = ord(ch)
        out.append(chr(o - 0x60) if 0x30A1 <= o <= 0x30F6 else ch)
    s = "".join(out)
    s = re.sub(r"[\s・、。,.\-\[\]（）()「」]", "", s)
    s = re.sub(f"([{LONG_O}])[うお]", r"\1", s)
    s = re.sub(f"([{LONG_E}])[いえ]", r"\1", s)
    return s.replace("ー", "")


def load_model(d: str) -> dict:
    items = {}
    files = sorted(glob.glob(os.path.join(d, "*.json")))
    if not files:
        raise VoteError(f"no candidate files in {d}")
    for fp in files:
        try:
            with open(fp, encoding="utf-8") as f:
                rows = json.load(f)
        except (OSError, ValueError) as e:
            raise VoteError(f"{fp}: {e}") from e
        if not isinstance(rows, list):
            raise VoteError(f"{fp}: not a list")
        for r in rows:
            if not isinstance(r, dict):
                continue
            i, s, rd = r.get("id"), r.get("surface"), r.get("reading")
            if not (isinstance(i, str) and isinstance(s, str) and isinstance(rd, str)) or not s or not norm(rd):
                continue
            items.setdefault((i, s), r)
    return items


def load_lines(d: str) -> dict:
    lines = {}
    for fp in glob.glob(os.path.join(d, "*.tsv")):
        with open(fp, encoding="utf-8") as f:
            for row in f:
                a, _, b = row.rstrip("\n").partition("\t")
                if a:
                    lines[a] = b
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", required=True, help="readings folder with sonnet/ and opus/")
    ap.add_argument("--lines", required=True, help="folder of the NN.tsv inputs (for the line text)")
    ap.add_argument("--names", help="flat {surface: kana} JSON of the name dictionary")
    ap.add_argument("--third", help="JSON list of stage-4 answers [{id, surface, reading}]")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        s_items, o_items = load_model(os.path.join(a.dir, "sonnet")), load_model(os.path.join(a.dir, "opus"))
        names = {}
        if a.names:
            with open(a.names, encoding="utf-8") as f:
                names = json.load(f)
        lines = load_lines(a.lines)
        third = {}
        if a.third:
            with open(a.third, encoding="utf-8") as f:
                for r in json.load(f):
                    third[(r["id"], r["surface"])] = r
        res = {k: [] for k in ("dict", "agree", "single", "split", "decided", "open")}
        for key in sorted(set(s_items) | set(o_items)):
            i, surf = key
            s, o = s_items.get(key), o_items.get(key)
            if surf in names:
                res["dict"].append({"id": i, "surface": surf, "reading": names[surf]})
                continue
            if s and o:
                if norm(s["reading"]) == norm(o["reading"]):
                    res["agree"].append({"id": i, "surface": surf, "reading": o["reading"], "kind": o.get("kind")})
                    continue
                t = third.get(key)
                entry = {"id": i, "surface": surf, "sonnet": s["reading"], "opus": o["reading"],
                         "kind": o.get("kind"), "line": lines.get(i, "")}
                if not t:
                    res["split"].append(entry)
                    continue
                entry["fable"] = t["reading"]
                votes = {}
                for who in ("sonnet", "opus", "fable"):
                    votes.setdefault(norm(entry[who]), []).append(who)
                best = max(votes.values(), key=len)
                if len(best) >= 2:
                    entry["reading"] = entry[best[0]]
                    entry["voters"] = best
                    res["decided"].append(entry)
                else:
                    res["open"].append(entry)
            else:
                m = s or o
                res["single"].append({"id": i, "surface": surf, "reading": m["reading"], "kind": m.get("kind"),
                                      "by": "sonnet" if s else "opus", "confidence": m.get("confidence")})
        os.makedirs(a.out, exist_ok=True)
        for k, v in res.items():
            if v or k in ("dict", "agree", "single", "split"):
                with open(os.path.join(a.out, k + ".json"), "w", encoding="utf-8") as f:
                    json.dump(v, f, ensure_ascii=False, indent=1)
        print(json.dumps({k: len(v) for k, v in res.items()}, ensure_ascii=False))
        return 0
    except (VoteError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
