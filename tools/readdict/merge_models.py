#!/usr/bin/env python3
"""Merge the candidate lists of several models into a dictionary scope (default: common) by majority vote.

    python -I tools/readdict/merge_models.py --root E:/.../dict --in opus=a.json --in sonnet=b.json --in gemini=c.json

Each file is a list of ``{surface, reading, kind, context, why}``. For each (surface, context) the readings of the models
are compared (hiragana/katakana and long vowels unified):
  two or more models give the same reading, and it is the most common one -> source モデルの多数決, status 仮, confidence mid
      (high when every model that listed the word agrees and there are three or more of them)
  the models are split with no majority                                    -> status 未決 (first reading, all readings in ``note``)
  one model only                                                           -> status 仮, confidence low, note "1モデルのみ"
Entries a person confirmed or corrected (status 確定, or a source other than モデルの多数決) are never changed. The other
entries of the scope are derived again from the files, so running it with one more model updates the earlier result.
Writes through readdict (version, changelog).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import readdict as rd  # noqa: E402

LONG_O = "おこそとのほもよろをごぞどぼぽょ"
LONG_E = "えけせてねへめれげぜでべぺ"
KINDS = {"略語", "数字", "多音字", "その他", "名前"}


def norm(s: str) -> str:
    s = "".join(chr(ord(c) - 0x60) if 0x30A1 <= ord(c) <= 0x30F6 else c for c in s)
    s = re.sub(r"[\s・、。]", "", s)
    s = re.sub(f"([{LONG_O}])[うお]", r"\1", s)
    s = re.sub(f"([{LONG_E}])[いえ]", r"\1", s)
    return s.replace("ー", "")


def load(path):
    with open(path, encoding="utf-8") as f:
        rows = json.load(f)
    out = {}
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        s, r_, c = r.get("surface"), r.get("reading"), r.get("context", "") or ""
        if isinstance(s, str) and isinstance(r_, str) and s.strip() and r_.strip() and isinstance(c, str):
            reading = re.sub(r"[\s\u3000]+", "", r_)
            if reading:
                out[(s.strip(), c.strip())] = {"reading": reading, "kind": r.get("kind") if r.get("kind") in KINDS else "その他"}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True)
    ap.add_argument("--in", dest="inputs", action="append", required=True, metavar="NAME=FILE")
    ap.add_argument("--work", default="")
    a = ap.parse_args(argv)
    try:
        models = []
        for spec in a.inputs:
            name, _, path = spec.partition("=")
            if not name or not path:
                raise ValueError(f"bad --in {spec!r}")
            models.append((name, load(path)))
        d = rd.load(a.root, a.work)
        fixed = [e for e in d["entries"] if e.get("status") == "確定" or e.get("source") != "モデルの多数決"]
        keep = {(e["surface"], e.get("context", "")) for e in fixed}
        d["entries"] = fixed
        cnt = {"majority": 0, "split": 0, "single": 0, "kept_human": len(fixed)}
        keys = sorted(set().union(*[set(m) for _, m in models]) - keep)
        for key in keys:
            votes = [(n, m[key]) for n, m in models if key in m]
            groups = {}
            for n, v in votes:
                groups.setdefault(norm(v["reading"]), []).append((n, v))
            best = max(groups.values(), key=len)
            kind = votes[0][1]["kind"]
            e = {"surface": key[0], "kind": kind, "context": key[1], "source": "モデルの多数決", "work": a.work}
            if len(votes) == 1:
                e.update(reading=votes[0][1]["reading"], confidence="low", status="仮", note=f"1モデルのみ({votes[0][0]})")
                cnt["single"] += 1
            elif len(best) >= 2 and sum(1 for g in groups.values() if len(g) == len(best)) == 1:
                names = "・".join(n for n, _ in best)
                allsame = len(groups) == 1 and len(votes) >= 3
                note = f"{names}が一致" + ("" if len(groups) == 1 else "(他: " + " / ".join(f"{n}: {v['reading']}" for n, v in votes if norm(v['reading']) != norm(best[0][1]['reading'])) + ")")
                e.update(reading=best[0][1]["reading"], confidence="high" if allsame else "mid", status="仮", note=note)
                cnt["majority"] += 1
            else:
                e.update(reading=votes[0][1]["reading"], confidence="low", status="未決",
                         note=" / ".join(f"{n}: {v['reading']}" for n, v in votes))
                cnt["split"] += 1
            d["entries"].append(e)
        ver = rd.save(a.root, a.work, d, f"merge_models {'+'.join(n for n, _ in models)}: {cnt}")
        print(json.dumps({**cnt, "version": ver}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, rd.DictError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
