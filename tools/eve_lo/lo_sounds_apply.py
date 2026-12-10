#!/usr/bin/env python3
"""The sound words of *EVE The Lost One* made subtitle-only (`spoken: false`) in one episode script.

A drop-in for the `sounds` stage of tools/eve_ng/series_run.py (`tools.onomatopoeia` in run.json), which calls

    python lo_sounds_apply.py IN OUT --json

Reads the candidates of `tools/eve_lo/lo_sound_words.py` (`script/sound_words.json`, outside the repository) and
marks only the lines whose id is a candidate of the wanted confidence (default: high) AND whose text is still the
candidate's text (an editor may have rewritten the line) AND that would be synthesized. Nothing else changes; the
input is never written. There are no sound-effect files in the dump, so the line stays a caption only.

Prints {"marked": [ids], "reported": [ids of lower-confidence candidates in the script, left as they are]} on stdout.
Standard library only; input treated as hostile (sizes capped, bad entries skipped).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys

DEFAULT_WORDS = "E:/filmcraft_JPN/lostone_out/script/sound_words.json"
MAX_BYTES = 64 * 1024 * 1024
MAX_LINES = 200_000
RANK = {"low": 0, "medium": 1, "high": 2}


def read_json(path: str):
    if os.path.getsize(path) > MAX_BYTES:
        raise ValueError(f"{path}: too large")
    with io.open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def to_synthesize(line: dict) -> bool:
    return (line.get("kind") != "direction" and not line.get("voiceFile") and line.get("spoken") is not False
            and isinstance(line.get("text"), str) and bool(line["text"].strip()))


def candidates(words) -> dict[str, tuple[str, int]]:
    """{line id: (text, rank)}"""
    out: dict[str, tuple[str, int]] = {}
    items = words.get("candidates") if isinstance(words, dict) else None
    for c in (items if isinstance(items, list) else [])[:MAX_LINES]:
        if not isinstance(c, dict):
            continue
        i, t = c.get("id"), c.get("text")
        r = RANK.get(c.get("confidence") if isinstance(c.get("confidence"), str) else "", -1)
        if isinstance(i, str) and isinstance(t, str) and r >= 0:
            out[i] = (t, r)
    return out


def mark(script: dict, cands: dict[str, tuple[str, int]], min_rank: int) -> tuple[list[str], list[str]]:
    marked, reported = [], []
    n = 0
    scenes = script.get("scenes") if isinstance(script.get("scenes"), list) else []
    for sc in scenes:
        lines = sc.get("lines") if isinstance(sc, dict) and isinstance(sc.get("lines"), list) else []
        for l in lines:
            n += 1
            if n > MAX_LINES:
                return marked, reported
            if not isinstance(l, dict) or not isinstance(l.get("id"), str):
                continue
            c = cands.get(l["id"])
            if c is None or not to_synthesize(l):
                continue
            if c[1] >= min_rank and l.get("text") == c[0]:
                l["spoken"] = False
                marked.append(l["id"])
            else:
                reported.append(l["id"])
    return marked, reported


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("inp")
    ap.add_argument("out")
    ap.add_argument("--json", action="store_true", help="print the report as JSON (always on)")
    ap.add_argument("--words", default=DEFAULT_WORDS)
    ap.add_argument("--min", choices=sorted(RANK), default="high")
    a = ap.parse_args(argv)
    if os.path.normcase(os.path.abspath(a.inp)) == os.path.normcase(os.path.abspath(a.out)):
        print("IN and OUT are the same file; the input is never changed", file=sys.stderr)
        return 2
    try:
        script = read_json(a.inp)
        words = read_json(a.words) if os.path.isfile(a.words) else {}
    except (OSError, ValueError) as e:
        print(str(e), file=sys.stderr)
        return 2
    if not isinstance(script, dict):
        print(f"{a.inp}: not a script", file=sys.stderr)
        return 2
    marked, reported = mark(script, candidates(words), RANK[a.min])
    try:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with io.open(a.out, "w", encoding="utf-8", newline="\n") as f:
            json.dump(script, f, ensure_ascii=False, indent=1)
    except OSError as e:
        print(str(e), file=sys.stderr)
        return 2
    print(json.dumps({"marked": marked, "reported": reported, "words": a.words, "min": a.min}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
