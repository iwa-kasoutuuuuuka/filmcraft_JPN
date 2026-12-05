#!/usr/bin/env python3
"""Reading dictionary for TTS scripts: one JSON file per scope (common, or one per work), with versions and a history.

Independent of any work: the dictionary lives outside the repository (a shared folder) and every project reads it.

Layout of a dictionary folder::

    common.json          words that do not depend on a work (abbreviations, numbers, multi-reading words)
    works/<work>.json    names and terms of one work
    CHANGELOG.jsonl      one line per write: time, file, version, what changed

File format (UTF-8 JSON)::

    {"schema": 1, "version": 3, "entries": [
      {"surface": "代理母", "reading": "だいりはは", "kind": "多音字", "context": "",
       "source": "モデルの多数決", "confidence": "mid", "status": "仮", "work": "", "note": ""}]}

``kind``: 名前 / 略語 / 多音字 / 数字 / その他.  ``source``: 録音で確認 / 利用者の決定 / モデルの多数決 / 聞き直し / 取り込み.
``status``: 確定 / 仮 / 未決.  ``context``: a condition for words that split (e.g. "前:代理" text just before, "後:出産").
An empty ``work`` means common.

Commands: ``validate``, ``lookup``, ``import-flat`` (a ``{surface: kana}`` JSON), ``export-flat``, ``stats``.
Never crashes on bad input: a message and exit code 2.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

SCHEMA = 1
KINDS = {"名前", "略語", "多音字", "数字", "その他"}
SOURCES = {"録音で確認", "利用者の決定", "モデルの多数決", "聞き直し", "取り込み"}
STATUSES = {"確定", "仮", "未決"}
CONFIDENCE = {"high", "mid", "low"}
MAX_ENTRIES = 200_000
MAX_TEXT = 4096


class DictError(Exception):
    pass


def _path(root: str, work: str) -> str:
    if not work:
        return os.path.join(root, "common.json")
    if any(c in work for c in '/\\:*?"<>|') or work.startswith("."):
        raise DictError(f"bad work name: {work!r}")
    return os.path.join(root, "works", work + ".json")


def load(root: str, work: str = "") -> dict:
    p = _path(root, work)
    if not os.path.exists(p):
        return {"schema": SCHEMA, "version": 0, "entries": []}
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        raise DictError(f"{p}: {e}") from e
    if not isinstance(d, dict) or not isinstance(d.get("entries"), list):
        raise DictError(f"{p}: not a dictionary file")
    if d.get("schema") != SCHEMA:
        raise DictError(f"{p}: schema {d.get('schema')!r}, expected {SCHEMA}")
    return d


def check_entry(e) -> list:
    errs = []
    if not isinstance(e, dict):
        return ["entry is not an object"]
    for k in ("surface", "reading"):
        v = e.get(k)
        if not isinstance(v, str) or not v.strip() or len(v) > MAX_TEXT:
            errs.append(f"{k} missing or bad")
    if e.get("kind") not in KINDS:
        errs.append(f"kind {e.get('kind')!r}")
    if e.get("source") not in SOURCES:
        errs.append(f"source {e.get('source')!r}")
    if e.get("status") not in STATUSES:
        errs.append(f"status {e.get('status')!r}")
    if e.get("confidence") not in CONFIDENCE:
        errs.append(f"confidence {e.get('confidence')!r}")
    for k in ("context", "work", "note"):
        if not isinstance(e.get(k, ""), str):
            errs.append(f"{k} is not text")
    return errs


def validate(d: dict) -> list:
    out = []
    ents = d.get("entries") or []
    if len(ents) > MAX_ENTRIES:
        out.append(f"too many entries ({len(ents)})")
        return out
    seen = {}
    for i, e in enumerate(ents):
        for m in check_entry(e):
            out.append(f"#{i}: {m}")
        if isinstance(e, dict):
            key = (e.get("surface"), e.get("context", ""))
            if key in seen and seen[key] != e.get("reading"):
                out.append(f"#{i}: {key[0]!r} has two readings in the same context")
            seen[key] = e.get("reading")
    return out


def save(root: str, work: str, d: dict, what: str) -> int:
    errs = validate(d)
    if errs:
        raise DictError("; ".join(errs[:5]))
    d["version"] = int(d.get("version", 0)) + 1
    p = _path(root, work)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    with open(os.path.join(root, "CHANGELOG.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "file": os.path.relpath(p, root),
                            "version": d["version"], "change": what}, ensure_ascii=False) + "\n")
    return d["version"]


def lookup(root: str, work: str, text: str) -> list:
    """Entries (work first, then common) whose surface occurs in ``text``; a context ``前:x`` / ``後:y`` must match."""
    found = []
    for w in ([work] if work else []) + [""]:
        for e in load(root, w)["entries"]:
            s = e.get("surface")
            if not isinstance(s, str) or not s:
                continue
            start = text.find(s)
            while start >= 0:
                ctx = e.get("context", "")
                ok = True
                if ctx.startswith("前:"):
                    ok = text[:start].endswith(ctx[2:])
                elif ctx.startswith("後:"):
                    ok = text[start + len(s):].startswith(ctx[2:])
                if ok:
                    found.append({**e, "at": start})
                    break
                start = text.find(s, start + 1)
    return found


def apply_corrections(root: str, work: str, path: str) -> dict:
    """TSV (UTF-8, header allowed): surface <TAB> context <TAB> reading <TAB> action.

    action ``修正`` (or empty): set the reading (adds the entry when it does not exist); ``確定``: keep the reading and
    confirm it; ``削除``: remove the entry. Corrected entries become source 利用者の決定, status 確定, confidence high.
    """
    d = load(root, work)
    index = {(e.get("surface"), e.get("context", "")): e for e in d["entries"]}
    n = {"fixed": 0, "confirmed": 0, "deleted": 0, "added": 0, "skipped": 0}
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            cols = line.rstrip("\r\n").split("\t")
            if len(cols) < 3 or not cols[0].strip() or cols[0].strip() == "表記":
                continue
            s, ctx, reading = cols[0].strip(), cols[1].strip(), "".join(cols[2].split())
            act = cols[3].strip() if len(cols) > 3 else "修正"
            key = (s, ctx)
            e = index.get(key)
            if act == "削除":
                if e:
                    d["entries"].remove(e)
                    n["deleted"] += 1
                else:
                    n["skipped"] += 1
            elif act == "確定":
                if e:
                    e.update(source="利用者の決定", status="確定", confidence="high")
                    n["confirmed"] += 1
                else:
                    n["skipped"] += 1
            elif reading:
                if e:
                    e.update(reading=reading, source="利用者の決定", status="確定", confidence="high")
                    n["fixed"] += 1
                else:
                    d["entries"].append({"surface": s, "reading": reading, "kind": "その他", "context": ctx,
                                         "source": "利用者の決定", "confidence": "high", "status": "確定",
                                         "work": work, "note": "人が追加"})
                    n["added"] += 1
            else:
                n["skipped"] += 1
    n["version"] = save(root, work, d, f"corrections {os.path.basename(path)}: {n}")
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True, help="dictionary folder")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate")
    v.add_argument("--work", default="")
    lk = sub.add_parser("lookup")
    lk.add_argument("--work", default="")
    lk.add_argument("--text", required=True)
    im = sub.add_parser("import-flat", help="add a flat {surface: kana} JSON (existing entries are kept)")
    im.add_argument("--in", dest="inp", required=True)
    im.add_argument("--work", default="")
    im.add_argument("--kind", default="名前", choices=sorted(KINDS))
    im.add_argument("--source", default="取り込み", choices=sorted(SOURCES))
    im.add_argument("--status", default="確定", choices=sorted(STATUSES))
    im.add_argument("--confidence", default="high", choices=sorted(CONFIDENCE))
    im.add_argument("--note", default="")
    ex = sub.add_parser("export-flat", help="write {surface: kana} of the confirmed entries (for tts_readings --names)")
    ex.add_argument("--work", default="")
    ex.add_argument("--out", required=True)
    st = sub.add_parser("stats")
    st.add_argument("--work", default="")
    co = sub.add_parser("apply-corrections", help="apply a TSV of human corrections (表記, 条件, 読み, 操作)")
    co.add_argument("--in", dest="inp", required=True)
    co.add_argument("--work", default="")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "apply-corrections":
            try:
                print(json.dumps(apply_corrections(a.root, a.work, a.inp), ensure_ascii=False))
            except OSError as e:
                raise DictError(f"{a.inp}: {e}") from e
            return 0
        if a.cmd == "validate":
            errs = validate(load(a.root, a.work))
            print(json.dumps({"ok": not errs, "errors": errs[:50]}, ensure_ascii=False))
            return 0 if not errs else 1
        if a.cmd == "lookup":
            print(json.dumps(lookup(a.root, a.work, a.text), ensure_ascii=False, indent=1))
            return 0
        if a.cmd == "stats":
            d = load(a.root, a.work)
            by = {}
            for e in d["entries"]:
                k = (e.get("kind"), e.get("status"))
                by[f"{k[0]}/{k[1]}"] = by.get(f"{k[0]}/{k[1]}", 0) + 1
            print(json.dumps({"version": d["version"], "entries": len(d["entries"]), "by": by}, ensure_ascii=False))
            return 0
        if a.cmd == "export-flat":
            d = load(a.root, a.work)
            flat = {e["surface"]: e["reading"] for e in d["entries"]
                    if e.get("status") == "確定" and not e.get("context")}
            with open(a.out, "w", encoding="utf-8") as f:
                json.dump(flat, f, ensure_ascii=False, indent=1)
            print(json.dumps({"written": len(flat)}))
            return 0
        # import-flat
        try:
            with open(a.inp, encoding="utf-8") as f:
                flat = json.load(f)
        except (OSError, ValueError) as e:
            raise DictError(f"{a.inp}: {e}") from e
        if not isinstance(flat, dict):
            raise DictError("input must be a {surface: kana} object")
        d = load(a.root, a.work)
        have = {(e.get("surface"), e.get("context", "")) for e in d["entries"]}
        added = 0
        for s, r in flat.items():
            if not isinstance(s, str) or not isinstance(r, str) or (s, "") in have:
                continue
            d["entries"].append({"surface": s, "reading": r, "kind": a.kind, "context": "", "source": a.source,
                                 "confidence": a.confidence, "status": a.status, "work": a.work, "note": a.note})
            added += 1
        ver = save(a.root, a.work, d, f"import-flat {os.path.basename(a.inp)}: {added} added")
        print(json.dumps({"added": added, "version": ver}))
        return 0
    except DictError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
