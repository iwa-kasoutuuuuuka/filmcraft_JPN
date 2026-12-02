#!/usr/bin/env python3
"""Entrance of the fine-tuning data for the voices of "EVE The Fatal Attraction" (TFA): the voice table -> the meta.jsonl
that tools/eve_lo/lo_train_data.py (asr) and build_dataset.py read. Same shape as burst_meta.py.

The dump is the user's own extraction (read only). Everything written here stays OUTSIDE the repository (refused otherwise).
Personal study only; nothing of the work (lines, audio) is published or stored in the repository.

    python -I tools/qwen3_ft/tfa_meta.py --root "G:/PS_EVE_TFA解析データ" --out D:/Gtemp/qwen_ft/tfa_koj --codes koj

Reads ``00_目録/ボイスと台詞の対応表.tsv`` (voice file, speaker, line, scene, address) and the WAVs of
``03_音声/ボイス/<code>_*``. Copies the WAVs whose length is within --min-s..--max-s to ``OUT/dataset/wavs/<CODE>/`` and
writes ``OUT/dataset/meta.jsonl``. The text is cleaned exactly as burst_meta.clean does (so Burst and TFA rows train alike).
``emotion``: scenes whose name ends in "off" are the off-screen (inner) voice -> "inner"; otherwise from the punctuation.
Input is treated as hostile: sizes are capped and bad rows are counted, not fatal.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import burst_meta as B  # noqa: E402  (clean, has_words, for_asr, emotion_of, wav_seconds, inside_repo)

MAX_ROWS = 100_000


def is_inner(scene: str) -> bool:
    s = scene.strip().lower()
    return bool(s) and (s.endswith("off") or s.endswith("off2"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--codes", default="koj")
    ap.add_argument("--min-s", type=float, default=1.0)
    ap.add_argument("--max-s", type=float, default=15.0)
    a = ap.parse_args(argv)
    if B.inside_repo(a.out):
        print("refusing to write inside the repository", file=sys.stderr)
        return 2
    try:
        tsv = os.path.join(a.root, "00_目録", "ボイスと台詞の対応表.tsv")
        with open(tsv, encoding="utf-8-sig") as f:
            table = list(csv.reader(f, delimiter="\t"))[1:MAX_ROWS]
        voice_dir = os.path.join(a.root, "03_音声", "ボイス")
        folders = {n.split("_")[0]: os.path.join(voice_dir, n) for n in os.listdir(voice_dir) if "_" in n}
        ds = os.path.join(a.out, "dataset")
        rows, stats = [], {}
        for code in [c.strip() for c in a.codes.split(",") if c.strip()]:
            up = B.CODES.get(code, code.upper())
            src_dir = folders.get(code)
            st = stats.setdefault(up, {"rows": 0, "excluded": 0, "reasons": {}})
            if not src_dir:
                st["reasons"]["no_folder"] = 1
                continue
            seen = set()
            for r in table:
                if len(r) < 4 or not r[0].startswith(code):
                    continue
                stem = os.path.splitext(r[0])[0]
                if stem in seen:
                    continue
                seen.add(stem)
                raw = r[2]
                text = B.clean(raw)
                emo = "inner" if is_inner(r[3]) else B.emotion_of(raw, text)
                row = {"id": stem, "code": up, "text": text, "asr_text": B.for_asr(text), "emotion": emo,
                       "scene": r[3], "src": "tfa"}
                why = None
                if not B.has_words(text):
                    why = "no_words"
                src = os.path.join(src_dir, stem + ".wav")
                dur = B.wav_seconds(src) if os.path.exists(src) else None
                if dur is None:
                    why = why or "unreadable_wav"
                else:
                    row["dur_s"] = round(dur, 3)
                    if not (a.min_s <= dur <= a.max_s):
                        why = why or "length"
                    elif not why:
                        dst = os.path.join(ds, "wavs", up, stem + ".wav")
                        os.makedirs(os.path.dirname(dst), exist_ok=True)
                        shutil.copyfile(src, dst)
                        row["wav"] = f"{up}/{stem}.wav"
                if why:
                    row["exclude"] = [why]
                    st["excluded"] += 1
                    st["reasons"][why] = st["reasons"].get(why, 0) + 1
                st["rows"] += 1
                rows.append(row)
        os.makedirs(ds, exist_ok=True)
        with open(os.path.join(ds, "meta.jsonl"), "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        print(json.dumps(stats, ensure_ascii=False))
        return 0
    except (OSError, ValueError, csv.Error) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
