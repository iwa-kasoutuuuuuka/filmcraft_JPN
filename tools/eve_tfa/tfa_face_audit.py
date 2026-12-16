#!/usr/bin/env python3
"""Count, over all episode scripts, the lines whose face window is of another character than the line's voice:
before (the first version: `face` of the line, else the speaker's usual or default expression) and after (face_of_line)."""
import glob, io, json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); sys.dont_write_bytecode = True
import tfa_series_run as R
cfg = json.load(io.open("E:/filmcraft_JPN/tfa_out/run.json", encoding="utf-8"))
c = dict(R.DEFAULTS["build_options"]); c = {"speaker_abbr": cfg["screen"]["speaker_abbr"], "assets": cfg["screen"]["assets"]}
tot = before = after = noface = 0; per = {}
for f in sorted(glob.glob("E:/filmcraft_JPN/tfa_out/series/script/tfa.ep*.fcscript.json")):
    s = json.load(io.open(f, encoding="utf-8")); chars = s.get("characters") or {}; b = a = n = 0
    for sc in s["scenes"]:
        lines = sc.get("lines") or []; pref = {}
        for l in lines:
            if isinstance(l.get("face"), str) and l.get("speaker") and "_" in l["face"]:
                pref.setdefault(l["speaker"], l["face"].rsplit("_", 1)[0])
        for l in lines:
            if l.get("kind") == "direction" or not l.get("speaker") or not isinstance(l.get("text"), str):
                continue
            n += 1
            ab = R.line_abbr(l, c["speaker_abbr"])
            ex = (chars.get(l["speaker"]) or {}).get("expressions") or {}
            name = l.get("face") if l.get("face") in ex else None
            if not name:
                pf = pref.get(l["speaker"]) or ((chars.get(l["speaker"]) or {}).get("defaultExpression") or "").rsplit("_", 1)[0]
                name = f"{pf}_01" if f"{pf}_01" in ex else None
            if name and ab and not name.startswith(ab + "_"):
                b += 1
            img = R.face_of_line(l, c)
            if img and ab and not os.path.basename(img).startswith(ab + "_"):
                a += 1
            if not img:
                noface += 1
    per[os.path.basename(f)[6:8]] = (n, b, a); tot += n; before += b; after += a
print("lines", tot, "mismatch before", before, "after", after, "lines without face window", noface)
print("worst episodes before:", sorted(((v[1], k) for k, v in per.items()), reverse=True)[:6])
