#!/usr/bin/env python3
"""Write confirmed readings into the spoken lines of adapted scripts, as Aozora ruby ``｜語《よみ》`` in ``reading``.

    python -I tools/eve_burst/apply_readings.py --in-dir E:/.../adapted --out-dir E:/.../read \
        --dict-root E:/.../dict --work eve_burst [--readings flat.json] [--report report.json]

Readings come from the confirmed (確定) entries of the dictionaries in ``--dict-root`` (the work's, which wins, and the
common one) and/or a flat ``{surface: kana}`` JSON. Only lines that are synthesized are touched (no ``voiceFile``,
``spoken`` not false): a recorded line is read by the actor. ``text`` is never changed (the subtitle); ``reading`` starts
from the line's existing ``reading`` or its ``text`` and gets the ruby.

Matching: full-width letters and digits match their ASCII form; a ``context`` of ``前:x`` / ``後:y`` must match the text just
before / after; on a side with no context a kanji surface must not touch another kanji (so ``他`` is not found inside ``他国``)
and a Latin or digit surface must not touch a Latin letter or digit. Longest surface first, no overlap, nothing inside an
existing ruby. A surface with no kanji, Latin letter or digit, or with a reading equal to itself, is skipped.
Writes ``<out-dir>/<same file name>``; the inputs are not modified. Bad input is reported, never fatal (exit 2 only when
nothing can be read).
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

NEEDS = re.compile(r"[\u4e00-\u9fff\u3005A-Za-z0-9Ａ-Ｚａ-ｚ０-９]")
RUBY = re.compile(r"｜[^《》]*《[^《》]*》")
KANJI = re.compile(r"[\u4e00-\u9fff\u3005]")
ALNUM = re.compile(r"[A-Za-z0-9]")
FULL = {c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)}


def view(s: str) -> str:
    """The text with full-width ASCII turned into ASCII (same length, so positions agree)."""
    return s.translate(FULL)


def entries_from(dict_root, work, flat):
    """List of {surface, reading, context}; the work's entries win over the common ones, the flat file over both."""
    out = {}
    if dict_root:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "readdict"))
        import readdict as rd
        for w in ([""] + ([work] if work else [])):
            for e in rd.load(dict_root, w)["entries"]:
                if e.get("status") == "確定":
                    out[(e["surface"], e.get("context", ""))] = e["reading"]
    for s, r in (flat or {}).items():
        out[(s, "")] = r
    res = []
    for (s, c), r in out.items():
        if isinstance(s, str) and isinstance(r, str) and s and r and NEEDS.search(s) and view(s) != view(r):
            res.append({"surface": s, "reading": r, "context": c if isinstance(c, str) else ""})
    return res


def wrap(text: str, entries: list):
    """Return (new text, number of words wrapped)."""
    if not entries:
        return text, 0
    v = view(text)
    taken = [(m.start(), m.end()) for m in RUBY.finditer(text)]
    cands = []
    for e in entries:
        s = view(e["surface"])
        ctx = e["context"]
        start = v.find(s)
        while start >= 0:
            end = start + len(s)
            ok = True
            before_ok = after_ok = False
            if ctx.startswith("前:"):
                ok, before_ok = v[:start].endswith(view(ctx[2:])), True
            elif ctx.startswith("後:"):
                ok, after_ok = v[end:].startswith(view(ctx[2:])), True
            if ok:
                first, last = s[0], s[-1]
                pat = KANJI if KANJI.search(s) else (ALNUM if ALNUM.search(s) else None)
                if pat is not None:
                    if not before_ok and start > 0 and pat.match(v[start - 1]) and (pat.match(first) or pat is ALNUM):
                        ok = False
                    if not after_ok and end < len(v) and pat.match(v[end]) and (pat.match(last) or pat is ALNUM):
                        ok = False
            if ok:
                cands.append((end - start, 1 if ctx else 0, start, end, e["reading"]))
            start = v.find(s, start + 1)
    marks = []
    for ln, hasctx, a, b, r in sorted(cands, key=lambda c: (-c[0], -c[1], c[2])):
        if not any(a < tb and ta < b for ta, tb in taken):
            taken.append((a, b))
            marks.append((a, b, r))
    out, pos = [], 0
    for a, b, r in sorted(marks):
        out.append(text[pos:a])
        out.append(f"｜{text[a:b]}《{r}》")
        pos = b
    out.append(text[pos:])
    return "".join(out), len(marks)


def process(script: dict, entries: list) -> int:
    n = 0
    for sc in script.get("scenes") or []:
        for ln in sc.get("lines") or []:
            if not isinstance(ln, dict) or ln.get("voiceFile") or ln.get("spoken") is False:
                continue
            base = ln.get("reading") if isinstance(ln.get("reading"), str) and ln.get("reading").strip() else ln.get("text")
            if not isinstance(base, str) or not base.strip():
                continue
            new, k = wrap(base, entries)
            if k:
                ln["reading"] = new
                n += k
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--in-dir", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--readings", help="flat {surface: kana} JSON")
    ap.add_argument("--dict-root", help="dictionary folder (readdict)")
    ap.add_argument("--work", default="")
    ap.add_argument("--pattern", default="*.fcscript.json")
    ap.add_argument("--report")
    a = ap.parse_args(argv)
    try:
        flat = None
        if a.readings:
            with open(a.readings, encoding="utf-8") as f:
                flat = json.load(f)
            if not isinstance(flat, dict):
                raise ValueError("readings must be a {surface: kana} object")
        if not a.readings and not a.dict_root:
            raise ValueError("give --dict-root and/or --readings")
        entries = entries_from(a.dict_root, a.work, flat)
        files = sorted(glob.glob(os.path.join(a.in_dir, a.pattern)))
        if not files:
            print("error: no scripts found", file=sys.stderr)
            return 2
        os.makedirs(a.out_dir, exist_ok=True)
        rep, bad = {}, []
        for fp in files:
            try:
                with open(fp, encoding="utf-8") as f:
                    d = json.load(f)
                if not isinstance(d, dict):
                    raise ValueError("not a script")
            except (OSError, ValueError) as e:
                bad.append(f"{fp}: {e}")
                continue
            rep[os.path.basename(fp)] = process(d, entries)
            with open(os.path.join(a.out_dir, os.path.basename(fp)), "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
        summary = {"entries": len(entries), "wrapped_per_file": rep, "total": sum(rep.values()), "unreadable": bad}
        if a.report:
            with open(a.report, "w", encoding="utf-8") as f:
                json.dump(summary, f, ensure_ascii=False, indent=1)
        print(json.dumps({"entries": len(entries), "total": summary["total"], "files": len(rep), "unreadable": len(bad)}))
        return 0
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
