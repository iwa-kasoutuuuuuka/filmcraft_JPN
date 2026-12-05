#!/usr/bin/env python3
"""Entrance of the fine-tuning data for "EVE burst error PLUS": the voice table -> the meta.jsonl that build_dataset.py reads.

The dump is the user's own extraction (read only). Everything written here stays OUTSIDE the repository (refused otherwise).
Personal study only; nothing is published.

    python -I tools/qwen3_ft/burst_meta.py --root "E:/filmcraft_JPN/PS2_EVE_Bursterror解析データ" \
        --out D:/Gtemp/qwen_ft/burst --codes koj,mar

Reads ``00_目録/ボイスと台詞の対応表.tsv`` (voice file, scenario, speaker, line, kind) and the WAVs of
``03_音声/ボイス/<code>_*``. For each code it copies the WAVs to ``OUT/dataset/wavs/<CODE>/`` and writes
``OUT/dataset/meta.jsonl``, one row per recording::

    {"id", "code": "KOJ", "text", "asr_text", "dur_s", "wav": "KOJ/koj0001.wav", "emotion", "exclude"?}

``text`` is what the model is trained on (the game's brackets removed, the dots ‥ as …, full-width letters and digits
as ordinary ones). ``emotion`` is a rough label from the punctuation (inner = 《…》 or （…）, question, exclaim, neutral); the
styles for training come from ``cluster_styles.py``. ``exclude`` lists why a row is not used (no words, unreadable WAV).
The result goes through ``../eve_lo/lo_train_data.py asr`` (CPU Whisper + phoneme CTC; the layout is the same as the
Lost One dataset) and then ``build_dataset.py --meta OUT/dataset/meta.jsonl --wavs OUT/dataset/wavs/<CODE> --code <CODE>``.
Input is treated as hostile: sizes are capped and bad rows are counted, not fatal.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import sys
import unicodedata
import wave

REPO = os.path.normcase(os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
MAX_ROWS = 100_000
CODES = {"koj": "KOJ", "mar": "MAR"}


def inside_repo(path: str) -> bool:
    p = os.path.normcase(os.path.abspath(path))
    return p == REPO or p.startswith(REPO + os.sep)


def clean(text: str) -> str:
    t = unicodedata.normalize("NFKC", text)
    t = re.sub(r"[《》〈〉「」『』]", "", t)
    t = re.sub(r"[‥…]+", "……", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def for_asr(text: str) -> str:
    return re.sub(r"[…、。！？!?\s（）()]+", "", text)


def has_words(text: str) -> bool:
    return len(re.findall(r"[ぁ-んァ-ヶ一-龥A-Za-z0-9]", text)) >= 2


def emotion_of(raw: str, text: str) -> str:
    if raw.strip().startswith(("《", "（", "(")):
        return "inner"
    if "！" in raw or "!" in text:
        return "exclaim"
    if "？" in raw or "?" in text:
        return "question"
    return "neutral"


def wav_seconds(path: str):
    try:
        with wave.open(path, "rb") as w:
            n, r = w.getnframes(), w.getframerate()
        return n / r if r > 0 else None
    except (OSError, EOFError, wave.Error):
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--codes", default="koj,mar")
    a = ap.parse_args(argv)
    if inside_repo(a.out):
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
            up = CODES.get(code, code.upper())
            src_dir = folders.get(code)
            st = stats.setdefault(up, {"rows": 0, "excluded": 0, "reasons": {}})
            if not src_dir:
                st["reasons"]["no_folder"] = 1
                continue
            seen = set()
            for r in table:
                if len(r) < 6 or not r[0].startswith(code):
                    continue
                stem = os.path.splitext(r[0])[0]
                if stem in seen:
                    continue
                seen.add(stem)
                raw = r[5]
                text = clean(raw)
                row = {"id": stem, "code": up, "text": text, "asr_text": for_asr(text), "emotion": emotion_of(raw, text),
                       "scenario": r[2]}
                why = None
                if not has_words(text):
                    why = "no_words"
                src = os.path.join(src_dir, stem + ".wav")
                dur = wav_seconds(src) if os.path.exists(src) else None
                if dur is None:
                    why = why or "unreadable_wav"
                else:
                    row["dur_s"] = round(dur, 3)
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
