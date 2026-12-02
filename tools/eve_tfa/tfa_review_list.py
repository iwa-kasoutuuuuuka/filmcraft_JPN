#!/usr/bin/env python3
"""List the readings (ruby) the speak stage added automatically for an episode: word, kana, line id, line text.
usage: tfa_review_list.py EP [--work G:/Gtemp/tfa_work] [--out E:/filmcraft_JPN/tfa_out/mp4]"""
import glob, io, json, os, re, sys
ep = int(sys.argv[1]); work = "G:/Gtemp/tfa_work"; out = "E:/filmcraft_JPN/tfa_out/mp4"
d = f"{work}/ep{ep:02d}"
st = json.load(io.open(f"{d}/ep{ep:02d}.state.json", encoding="utf-8"))
final = st["stages"]["speak"]["script"]; base = st["stages"]["edges"]["script"]
R = re.compile(r"[｜|]([^《｜|]+)《([^》]*)》")
def lines(p):
    s = json.load(io.open(p, encoding="utf-8")); m = {}
    for sc in s["scenes"]:
        for l in sc["lines"]:
            m[l["id"]] = l
    return m
a, b = lines(base), lines(final); rows = []
for i, l in b.items():
    old = set(R.findall(a.get(i, {}).get("reading") or "")); 
    for w, k in R.findall(l.get("reading") or ""):
        if (w, k) not in old:
            rows.append((i, w, k, l.get("text", "")))
with io.open(f"{out}/ep{ep:02d}.readings_review.md", "w", encoding="utf-8") as f:
    f.write(f"# ep{ep:02d}: readings added automatically by the reading check ({len(rows)})\nCheck each against the context (docs/knowhow/tts.md 5.5).\n\n| line | word | reading | text |\n|---|---|---|---|\n")
    for i, w, k, t in rows:
        f.write(f"| {i} | {w} | {k} | {t[:60]} |\n")
print(len(rows))
