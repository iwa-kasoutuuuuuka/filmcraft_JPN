#!/usr/bin/env python3
"""Mix the training sets of several titles (games) of one character into one set for Qwen3-TTS, and keep the titles apart as styles.

Personal study only; the recordings and lines are the user's own extraction and never go into the repository. Every output path
must be OUTSIDE this repository (the tool refuses otherwise). Run with the Qwen3-TTS venv:

  1. combine  - the raw.jsonl files that build_dataset.py wrote (one per title) -> one raw.jsonl + wavs/
       python -I -X utf8 tools/qwen3_ft/combine_titles.py combine \
           --in E:/Gtemp/qwen_ft/BEKOJ/raw.jsonl --title BE --in E:/Gtemp/qwen_ft/TFAKOJ/raw.jsonl --title TFA \
           --out E:/Gtemp/qwen_ft/COMBKOJ
     Rows get ``title``; ids of every title but the first become ``<title lower>_<id>`` (the original stays in ``src_id``), so ids
     never collide; the WAVs are copied to OUT/wavs/<new id>.wav (``audio`` is rewritten). ``group`` is kept as it was.
  2. (run finetune.py prepare and cluster_styles.py on OUT as usual; cluster_styles re-assigns ``group`` and keeps ``short``)
  3. relabel  - after cluster_styles: the groups of one title get a prefix, so that its voice quality / manner of speaking is its own
       style and the other title's styles stay selectable:
       python -I -X utf8 tools/qwen3_ft/combine_titles.py relabel --raw OUT/raw.jsonl --train OUT/train.jsonl --prefix-title TFA
     ``group`` of the rows of title TFA becomes ``tfa_<group>`` (``--prefix`` changes the text; running it twice does nothing more).
     train.jsonl rows are matched to their title by id through raw.jsonl.

Input is treated as hostile: row, byte and path limits; unreadable rows / missing audio are counted and skipped; nothing is fatal.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import shutil
import sys

REPO = os.path.normcase(os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
MAX_ROWS = 100_000          # rows per input file and in total
MAX_LINE = 1_000_000
MAX_WAV_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 24 * 1024 ** 3
MAX_TITLES = 8


def inside_repo(path: str) -> bool:
    p = os.path.normcase(os.path.abspath(path))
    return p == REPO or p.startswith(REPO + os.sep)


def read_jsonl(path: str) -> list[dict]:
    rows: list[dict] = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f):
            if n >= MAX_ROWS:
                break
            if len(line) > MAX_LINE:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                rows.append(d)
    return rows


def write_jsonl(path: str, rows: list[dict]) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def safe_id(s: str) -> str:
    return "".join(c if (c.isalnum() or c in "-_") else "_" for c in str(s))[:80]


def cmd_combine(a) -> int:
    ins, titles = a.inputs or [], a.titles or []
    if not ins or len(ins) != len(titles) or len(ins) > MAX_TITLES:
        print("need the same number (1..%d) of --in and --title" % MAX_TITLES, file=sys.stderr)
        return 2
    if len(set(titles)) != len(titles):
        print("--title names must differ", file=sys.stderr)
        return 2
    if inside_repo(a.out):
        print("refusing to write inside the repository", file=sys.stderr)
        return 2
    os.makedirs(os.path.join(a.out, "wavs"), exist_ok=True)
    out_rows: list[dict] = []
    seen: set[str] = set()
    why: collections.Counter = collections.Counter()
    per_title: dict = {}
    total_bytes = 0
    for path, title in zip(ins, titles):
        try:
            rows = read_jsonl(path)
        except OSError as e:
            print(f"cannot read {path}: {e}", file=sys.stderr)
            return 2
        first = title == titles[0]
        st = per_title.setdefault(title, {"rows_in": len(rows), "rows_out": 0, "minutes": 0.0})
        for r in rows:
            if len(out_rows) >= MAX_ROWS:
                why["row_cap"] += 1
                continue
            src_id = str(r.get("id") or "")
            src_wav = r.get("audio")
            if not src_id or not isinstance(src_wav, str) or not os.path.isfile(src_wav):
                why["no_audio"] += 1
                continue
            new_id = safe_id(src_id) if first else safe_id(f"{title.lower()}_{src_id}")
            if new_id in seen:
                why["id_collision"] += 1
                continue
            try:
                size = os.path.getsize(src_wav)
                if size > MAX_WAV_BYTES or total_bytes + size > MAX_TOTAL_BYTES:
                    why["size_cap"] += 1
                    continue
                dst = os.path.join(a.out, "wavs", new_id + ".wav")
                shutil.copyfile(src_wav, dst)
            except OSError:
                why["copy_failed"] += 1
                continue
            total_bytes += size
            seen.add(new_id)
            d = dict(r)
            d.update(id=new_id, src_id=src_id, title=title, audio=dst.replace("\\", "/"))
            out_rows.append(d)
            st["rows_out"] += 1
            st["minutes"] += float(r.get("dur_s") or 0) / 60
    write_jsonl(os.path.join(a.out, "raw.jsonl"), out_rows)
    for st in per_title.values():
        st["minutes"] = round(st["minutes"], 1)
    rep = {"titles": per_title, "rows_out": len(out_rows), "minutes": round(sum(s["minutes"] for s in per_title.values()), 1),
           "dropped": dict(why), "groups": dict(collections.Counter(f"{r['title']}:{r.get('group')}" for r in out_rows))}
    with open(os.path.join(a.out, "report.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    print(json.dumps(rep, ensure_ascii=False))
    return 0


def cmd_relabel(a) -> int:
    for p in (a.raw, a.train):
        if p and inside_repo(p):
            print("refusing to touch files inside the repository", file=sys.stderr)
            return 2
    prefix = a.prefix if a.prefix is not None else a.prefix_title.lower() + "_"
    try:
        raw = read_jsonl(a.raw)
        ids = {str(r.get("id")) for r in raw if r.get("title") == a.prefix_title}
        n_raw = n_train = 0
        for r in raw:
            if r.get("title") == a.prefix_title:
                g = str(r.get("group") or "neutral")
                if not g.startswith(prefix):
                    r["group"] = prefix + g
                    n_raw += 1
        write_jsonl(a.raw, raw)
        if a.train and os.path.isfile(a.train):
            tr = read_jsonl(a.train)
            for r in tr:
                if str(r.get("id")) in ids or r.get("title") == a.prefix_title:
                    g = str(r.get("group") or "neutral")
                    if not g.startswith(prefix):
                        r["group"] = prefix + g
                        n_train += 1
            write_jsonl(a.train, tr)
        cnt = collections.Counter((r.get("title"), r.get("group")) for r in raw)
        rep = {"relabelled_raw": n_raw, "relabelled_train": n_train,
               "groups": {f"{t}:{g}": n for (t, g), n in sorted(cnt.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1])))}}
        print(json.dumps(rep, ensure_ascii=False))
        return 0
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("combine")
    c.add_argument("--in", dest="inputs", action="append", help="raw.jsonl of one title (repeat)")
    c.add_argument("--title", dest="titles", action="append", help="its title name, e.g. BE / TFA (repeat, same order)")
    c.add_argument("--out", required=True)
    r = sub.add_parser("relabel")
    r.add_argument("--raw", required=True)
    r.add_argument("--train", default="")
    r.add_argument("--prefix-title", required=True, help="title whose groups get the prefix")
    r.add_argument("--prefix", default=None, help="default: <title lower>_")
    a = ap.parse_args(argv)
    try:
        return cmd_combine(a) if a.cmd == "combine" else cmd_relabel(a)
    except Exception as e:  # noqa: BLE001  (never crash: report and exit 1)
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    sys.exit(main())
