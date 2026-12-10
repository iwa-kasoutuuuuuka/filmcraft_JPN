#!/usr/bin/env python3
"""A blind listening page: the same sentences read by several methods; the listener picks the best per sentence.

    $PY -I tools/qwen3_ft/make_compare_page.py --sentences sentences.txt --out OUT_DIR \
        --method ft_even=D:/.../listen/ft/koj_even_slow --method base=D:/.../listen/base ...

Each ``--method label=folder`` holds ``NNN.wav`` (NNN = line number from 0 in ``--sentences``). The page shows, for every
sentence, the clips under random letters (A, B, ...) so that the method is not known while listening; all clips are brought to
the same loudness (RMS) and written to OUT_DIR/audio. "Export" downloads ``{sentence, picked_method, ...}`` as JSON, with the
hidden labels resolved. The page needs no network. Run with the Qwen3-TTS venv (numpy, soundfile). Personal study; outside the repo.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import random
import sys

REPO = os.path.normcase(os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))


def level(src: str, dst: str, target_db: float = -22.0):
    import numpy as np
    import soundfile as sf
    x, sr = sf.read(src, dtype="float32", always_2d=True)
    x = x.mean(axis=1)
    if x.size == 0:
        return False
    rms = float(np.sqrt(np.mean(x ** 2))) or 1e-9
    y = x * (10 ** (target_db / 20) / rms)
    peak = float(np.max(np.abs(y)))
    if peak > 0.97:
        y = y * (0.97 / peak)
    sf.write(dst, y, sr, subtype="PCM_16")
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sentences", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--method", action="append", required=True, metavar="LABEL=DIR")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--title", default="聞き比べ")
    a = ap.parse_args(argv)
    if os.path.normcase(os.path.abspath(a.out)).startswith(REPO):
        print("refusing to write inside the repository", file=sys.stderr)
        return 2
    try:
        with open(a.sentences, encoding="utf-8") as f:
            sents = [l.rstrip("\n") for l in f if l.strip()]
        methods = []
        for spec in a.method:
            label, _, d = spec.partition("=")
            if not label or not d:
                raise ValueError(f"bad --method {spec!r}")
            methods.append((label, d))
        os.makedirs(os.path.join(a.out, "audio"), exist_ok=True)
        rnd = random.Random(a.seed)
        items = []
        for i, s in enumerate(sents):
            clips = []
            for label, d in methods:
                src = os.path.join(d, f"{i:03d}.wav")
                if os.path.exists(src):
                    dst = os.path.join(a.out, "audio", f"{label}_{i:03d}.wav")
                    if level(src, dst):
                        clips.append((label, f"audio/{label}_{i:03d}.wav"))
            rnd.shuffle(clips)
            items.append({"text": s, "clips": clips})
        rows = []
        for i, it in enumerate(items):
            cells = []
            for k, (label, rel) in enumerate(it["clips"]):
                letter = "ABCDEFGH"[k]
                cells.append(f'<label class="c"><input type="radio" name="q{i}" value="{k}"> <b>{letter}</b>'
                             f'<audio controls preload="none" src="{html.escape(rel)}"></audio></label>')
            rows.append(f'<div class="q"><div class="t">{i + 1}. {html.escape(it["text"])}</div>{"".join(cells)}'
                        f'<label>メモ <input class="m" id="m{i}" size="40"></label></div>')
        data = json.dumps([{"text": it["text"], "labels": [c[0] for c in it["clips"]]} for it in items], ensure_ascii=False)
        doc = f"""<!doctype html><meta charset="utf-8"><title>{html.escape(a.title)}</title>
<style>body{{font:15px sans-serif;margin:16px;max-width:900px}}.q{{border-bottom:1px solid #aaa;padding:8px 0}}
.t{{font-size:17px;margin-bottom:4px}}.c{{display:inline-block;margin:2px 10px 2px 0}}audio{{vertical-align:middle;width:230px}}</style>
<h1>{html.escape(a.title)}</h1><p>文ごとに A〜 のうち最も良い(自然・その人物らしい)ものを選びます。どれの声かは隠してあります。終わったら下の「書き出し」。</p>
{''.join(rows)}<p><button onclick="ex()">書き出し(JSON)</button></p>
<script>const D={data};function ex(){{const o=D.map((d,i)=>{{const r=document.querySelector('input[name=q'+i+']:checked');
return {{sentence:d.text,picked:r?d.labels[+r.value]:null,order:d.labels,memo:document.getElementById('m'+i).value}};}});
const b=new Blob([JSON.stringify(o,null,1)],{{type:'application/json'}});const l=document.createElement('a');
l.href=URL.createObjectURL(b);l.download='listen_answers.json';l.click();}}</script>"""
        with open(os.path.join(a.out, "index.html"), "w", encoding="utf-8") as f:
            f.write(doc)
        print(json.dumps({"sentences": len(items), "methods": [m[0] for m in methods], "page": os.path.join(a.out, "index.html")}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, ImportError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
