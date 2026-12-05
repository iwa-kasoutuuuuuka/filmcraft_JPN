#!/usr/bin/env python3
"""Shared readers for the EVE The Lost One analysis dump (read-only). Standard library + Pillow only.

The dump (G:/PS_EVE_LostOne...) is the user's own analysis of a PS1 game; nothing of it is copied into this repo.
"""

from __future__ import annotations

import csv
import io
import os
import re
from collections import defaultdict

DUMP = "G:/PS_EVE_LostOne解析データ"
OUT = os.environ.get("LO_OUT", "E:/filmcraft_JPN/lostone_out/assets")
TMP = "R:/lostone/assets"

csv.field_size_limit(10**9)

MEMBER_RE = re.compile(r"^(disc\d):([^#]+)#(\d+)$")
IMG_PAIR_RE = re.compile(r'img="([^"]*)" idx=(\d+)(?:\((disc\d:[^)]+#\d+)\))?')
OP_RE = re.compile(r"^([0-9a-f]{4})\s+[0-9a-f]{2} [0-9a-f]{2}\s+(\w+)\s+(.*)$")


def read_tsv(path: str):
    with io.open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f, delimiter="\t"))


def find_dir(parent: str, prefix: str) -> str:
    for n in sorted(os.listdir(parent)):
        if n.startswith(prefix) and os.path.isdir(os.path.join(parent, n)):
            return os.path.join(parent, n)
    raise FileNotFoundError(prefix)


def parse_member(key: str):
    m = MEMBER_RE.match(key)
    if not m:
        return None
    return m.group(1), m.group(2), int(m.group(3))


def script_files():
    d = os.path.join(DUMP, "01_シナリオ", "全命令")
    return [os.path.join(d, n) for n in sorted(os.listdir(d)) if n.endswith(".txt")]


def parse_scripts():
    """Every IMAGE/BG_IMAGE/MOVIE/BGM_LOAD/SE use in the 53 disassembled scripts.

    Returns dict with lists of (scene, addr, ...) tuples."""
    out = {"image": [], "movie": [], "bgm": [], "se": []}
    for p in script_files():
        scene = os.path.basename(p)[:-4]
        disc = None
        with io.open(p, encoding="utf-8-sig") as f:
            for line in f:
                line = line.rstrip("\r\n")
                if disc is None and line.startswith("; ") and "元: " in line:
                    m = re.search(r"元: (disc\d):", line)
                    if m:
                        disc = m.group(1)
                m = OP_RE.match(line)
                if not m:
                    continue
                addr, op, rest = m.groups()
                if op in ("IMAGE", "BG_IMAGE"):
                    for name, idx, mem in IMG_PAIR_RE.findall(rest):
                        if name:
                            out["image"].append((scene, addr, op, name, int(idx), mem))
                elif op == "MOVIE":
                    mm = re.search(r'movie="([^"]*)" no=(\d+) file=(\S+)', rest)
                    if mm:
                        out["movie"].append((scene, addr, disc, mm.group(1), int(mm.group(2)), mm.group(3)))
                elif op == "BGM_LOAD":
                    mm = re.search(r'str="([^"]*)" \S+ (\d+)', rest)
                    if mm:
                        out["bgm"].append((scene, addr, mm.group(1), int(mm.group(2))))
                elif op == "SE":
                    mm = re.search(r'"([^"]+)"', rest)
                    if mm:
                        out["se"].append((scene, addr, mm.group(1)))
    return out
