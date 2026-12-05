#!/usr/bin/env python3
"""Make the page where a person confirms readings (stage 2 of the v2 plan).

Input: the vote folder written by reading_vote.py (``decided.json``, ``open.json``, ``agree.json``, ``single.json``).
Items: the words the models split on (decided by two votes, or still open) and the proper names that are not in
the name dictionary (one item per surface, with the line count). At most ``--max`` items per page (a round);
``--round N`` selects the Nth page. The page has no network access: each item has the proposed reading, the lines it
appears in, and Adopt / Edit / Reject; "Export" downloads the answers as JSON
``[{"surface": ..., "reading": ..., "verdict": "adopt|edit|reject"}]``.
"""
from __future__ import annotations

import argparse
import collections
import html
import json
import os
import sys


def load(d, name):
    p = os.path.join(d, name)
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--vote", required=True)
    ap.add_argument("--lines", required=True, help="folder of the epNN.tsv line files")
    ap.add_argument("--max", type=int, default=150)
    ap.add_argument("--round", type=int, default=1)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        lines = {}
        for fn in os.listdir(a.lines):
            if fn.endswith(".tsv"):
                with open(os.path.join(a.lines, fn), encoding="utf-8") as f:
                    for row in f:
                        k, _, v = row.rstrip("\n").partition("\t")
                        lines[k] = v
        items = []
        for r in load(a.vote, "open.json"):
            items.append({"group": "未決(3票とも違う)", "surface": r["surface"], "reading": r["fable"],
                          "alts": f"Sonnet {r['sonnet']} / Opus {r['opus']} / Fable {r['fable']}", "ids": [r["id"]]})
        for r in load(a.vote, "decided.json"):
            items.append({"group": "食い違い(2票以上で採用)", "surface": r["surface"], "reading": r["reading"],
                          "alts": f"Sonnet {r['sonnet']} / Opus {r['opus']} / Fable {r['fable']}", "ids": [r["id"]]})
        names = collections.defaultdict(lambda: {"rd": collections.Counter(), "ids": []})
        for r in load(a.vote, "agree.json") + load(a.vote, "single.json"):
            if r.get("kind") == "name":
                n = names[r["surface"]]
                n["rd"][r["reading"]] += 1
                n["ids"].append(r["id"])
        for s, n in sorted(names.items(), key=lambda kv: -len(kv[1]["ids"])):
            top = n["rd"].most_common(1)[0][0]
            alts = " / ".join(f"{k}×{v}" for k, v in n["rd"].most_common(4))
            items.append({"group": "辞書に無い固有名詞", "surface": s, "reading": top, "alts": alts, "ids": n["ids"]})
        page = items[(a.round - 1) * a.max: a.round * a.max]
        rows = []
        for i, it in enumerate(page):
            ex = "<br>".join(html.escape(lines.get(x, "")[:80]) for x in it["ids"][:2])
            rows.append(f'<tr data-i="{i}"><td>{html.escape(it["group"])}</td><td class="s">{html.escape(it["surface"])}</td>'
                        f'<td><input value="{html.escape(it["reading"])}"></td><td class="a">{html.escape(it["alts"])}'
                        f'<br><small>{len(it["ids"])}行 / {ex}</small></td>'
                        f'<td><select><option value="adopt">採用</option><option value="reject">却下</option></select></td></tr>')
        data = json.dumps([{"surface": it["surface"], "proposed": it["reading"]} for it in page], ensure_ascii=False)
        doc = f"""<!doctype html><meta charset="utf-8"><title>読みの確認 第{a.round}回</title>
<style>body{{font:14px sans-serif;margin:16px}}table{{border-collapse:collapse}}td{{border:1px solid #888;padding:4px;vertical-align:top}}
.s{{font-size:18px}}.a{{max-width:420px}}input{{font-size:16px;width:220px}}</style>
<h1>読みの確認 第{a.round}回({len(page)}件 / 全{len(items)}件)</h1>
<p>読みが正しければ「採用」、直すなら欄を書き換えて「採用」、使わないなら「却下」。終わったら「書き出し」。</p>
<table>{''.join(rows)}</table><p><button onclick="ex()">書き出し(JSON)</button></p>
<script>const D={data};function ex(){{const o=[];document.querySelectorAll('tr[data-i]').forEach(tr=>{{const d=D[tr.dataset.i];
const v=tr.querySelector('select').value;const r=tr.querySelector('input').value;
o.push({{surface:d.surface,reading:r,verdict:v==='reject'?'reject':(r===d.proposed?'adopt':'edit')}});}});
const b=new Blob([JSON.stringify(o,null,1)],{{type:'application/json'}});const u=URL.createObjectURL(b);
const l=document.createElement('a');l.href=u;l.download='answers_round{a.round}.json';l.click();}}</script>"""
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(doc)
        print(json.dumps({"items": len(items), "on_page": len(page), "rounds": -(-len(items) // a.max)}))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
