#!/usr/bin/env python3
"""Emotion labels for *EVE The Lost One*: tools/eve_burst/emotion_labels.py, then the labels a person (or an LLM
pass) fixed by reading the lines, which the punctuation rules cannot see (teasing, sarcasm, a cheerful "!" that is
not anger).

A drop-in for the `labels` stage of tools/eve_ng/series_run.py (`tools.emotion_labels` in run.json): every argument
is passed to emotion_labels.py unchanged; afterwards the `--out` script gets the overrides of `--overrides` (default
E:/filmcraft_JPN/lostone_out/voices/emotion_overrides.json, outside the repository):

    {"lines": {"<line id>": "驚き（中）" | "普通", ...}}

"普通" removes the label (the line is cloned from the character's main reference). Only lines that the labeller
labelled or left neutral are touched; recorded lines never are. The JSON line printed by emotion_labels.py gets an
`overridden` count. Standard library only; input treated as hostile.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LABELLER = os.path.join(HERE, "..", "eve_burst", "emotion_labels.py")
DEFAULT_OVERRIDES = "E:/filmcraft_JPN/lostone_out/voices/emotion_overrides.json"
MAX_BYTES = 64 * 1024 * 1024
LABELS = ("怒り", "驚き", "問い", "呆れ", "喜び", "甘え", "動揺", "静か")


def take(argv: list[str], flag: str) -> tuple[str | None, list[str]]:
    out, val, i = [], None, 0
    while i < len(argv):
        if argv[i] == flag and i + 1 < len(argv):
            val = argv[i + 1]
            i += 2
            continue
        out.append(argv[i])
        i += 1
    return val, out


def arg(argv: list[str], flag: str) -> str | None:
    for i, a in enumerate(argv[:-1]):
        if a == flag:
            return argv[i + 1]
    return None


def valid(label) -> bool:
    if label == "普通":
        return True
    return isinstance(label, str) and any(label.startswith(f"{l}（") for l in LABELS) and label.endswith("）") and len(label) <= 8


def apply(script: dict, overrides: dict) -> int:
    n = 0
    for sc in script.get("scenes") if isinstance(script.get("scenes"), list) else []:
        for l in sc.get("lines") if isinstance(sc, dict) and isinstance(sc.get("lines"), list) else []:
            if not isinstance(l, dict) or l.get("voiceFile") or not isinstance(l.get("id"), str):
                continue
            lab = overrides.get(l["id"])
            if not valid(lab):
                continue
            if lab == "普通":
                if "instruct" in l:
                    del l["instruct"]
                    n += 1
            elif l.get("instruct") != lab:
                l["instruct"] = lab
                n += 1
    return n


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    path, rest = take(argv, "--overrides")
    path = path or DEFAULT_OVERRIDES
    p = subprocess.run([sys.executable, "-X", "utf8", LABELLER, *rest], capture_output=True)
    sys.stderr.write(p.stderr.decode("utf-8", errors="replace"))
    out_text = p.stdout.decode("utf-8", errors="replace")
    if p.returncode != 0:
        sys.stdout.write(out_text)
        return p.returncode
    out = arg(rest, "--out")
    over = {}
    try:
        if os.path.isfile(path) and os.path.getsize(path) <= MAX_BYTES:
            with io.open(path, encoding="utf-8-sig") as f:
                d = json.load(f)
            over = d.get("lines") if isinstance(d, dict) and isinstance(d.get("lines"), dict) else {}
        n = 0
        if out and over and os.path.isfile(out) and os.path.getsize(out) <= MAX_BYTES:
            with io.open(out, encoding="utf-8") as f:
                script = json.load(f)
            if isinstance(script, dict):
                n = apply(script, over)
                with io.open(out, "w", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(script, ensure_ascii=False, indent=1))
    except (OSError, ValueError) as e:
        print(f"overrides: {e}", file=sys.stderr)
        return 2
    lines = out_text.rstrip("\n").split("\n")
    try:
        last = json.loads(lines[-1]) if lines and lines[-1].strip() else {}
    except ValueError:
        last = {}
    if isinstance(last, dict):
        last["overridden"] = n
        lines[-1] = json.dumps(last, ensure_ascii=False)
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
