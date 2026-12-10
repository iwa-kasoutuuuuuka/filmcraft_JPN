#!/usr/bin/env python3
"""EVE The Fatal Attraction (PS1, TFA): the voice table -> meta.jsonl in the layout of burst_dataset.py (what build_dataset.py
and tools/eve_lo/lo_train_data.py asr read). Only koj (小次郎) and mar (まりな) by default.

The dump is the user's own extraction (read only); personal study only, nothing is published. --out must be OUTSIDE this
repository (refused otherwise). Nothing about the game's lines or recordings is stored in the repository.

    python -I -X utf8 tools/qwen3_ft/tfa_dataset.py --root "G:/PS_EVE_TFA解析データ" --out G:/Gtemp/tfa_train \
        [--codes koj,mar] [--drop-list G:/Gtemp/tfa_train/voice_mismatch.txt]

The TFA table has the columns ボイス, 話者, 台詞, シーン, 番地 (one row per use of a recording). Output is the same as
burst_dataset.py: ``OUT/dataset/wavs/<CODE>/<stem>.wav`` and ``OUT/dataset/meta.jsonl``. Extra exclusion reasons:
``other_speaker`` (the table names a speaker other than the character; the maybe-voice names 女の声 / 男の声 / ... are kept and
counted as ``vague_speaker_kept``), ``duplicate_audio`` (byte-identical to an earlier recording), ``voice_mismatch`` (listed in
--drop-list: the speaker-embedding check found a different voice). Input is treated as hostile: caps, bad rows counted.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import burst_dataset as B  # noqa: E402

SPEAKER = {"koj": "小次郎", "mar": "まりな"}
VAGUE = {"", "女の声", "男の声", "声", "女", "男", "目の前の男", "謎の声", "（地の文）"}
MAX_BYTES_HASH = B.MAX_WAV_BYTES


def read_table(root: str):
    path = os.path.join(root, "00_目録", "ボイスと台詞の対応表.tsv")
    if os.path.getsize(path) > B.MAX_TSV_BYTES:
        raise ValueError("voice table too big")
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for n, r in enumerate(csv.reader(f, delimiter="\t")):
            if n == 0:
                continue
            if n > B.MAX_ROWS:
                break
            if len(r) >= 4:
                rows.append(r)
    return rows


def md5(path: str) -> str | None:
    try:
        if os.path.getsize(path) > MAX_BYTES_HASH:
            return None
        with open(path, "rb") as f:
            return hashlib.md5(f.read()).hexdigest()
    except OSError:
        return None


def build_code(root, ds, table, prefix, up, names, drop, stats):
    voice_dir = os.path.join(root, "03_音声", "ボイス")
    folder = next((os.path.join(voice_dir, n) for n in sorted(os.listdir(voice_dir))
                   if n.startswith(prefix + "_") and os.path.isdir(os.path.join(voice_dir, n))), None)
    st = stats.setdefault(up, {"wavs": 0, "with_table_row": 0, "excluded": {}, "kept": 0, "kept_s": 0.0,
                               "vague_speaker_kept": {}, "other_speakers": {}})
    if folder is None:
        st["excluded"]["no_folder"] = 1
        return []
    wavs = sorted(f for f in os.listdir(folder) if f.lower().endswith(".wav"))[: B.MAX_FILES]
    st["wavs"] = len(wavs)
    by: dict[str, list] = {}
    for r in table:
        if r[0].startswith(prefix):
            by.setdefault(os.path.splitext(r[0])[0], []).append(r)
    me = SPEAKER.get(prefix, "")
    seen: dict[str, str] = {}
    rows = []
    for fn in wavs:
        stem = os.path.splitext(fn)[0]
        ex: list[str] = []
        ents = by.get(stem, [])
        row = {"id": stem, "code": up}
        raw = speaker = scen = ""
        if not ents:
            ex.append("no_table_row")
        else:
            st["with_table_row"] += 1
            variants = {(e[1].strip(), e[2].strip()) for e in ents}
            first = ents[0]
            speaker, raw, scen = first[1].strip(), first[2].strip(), first[3]
            if len(variants) > 1:
                ex.append("ambiguous")
            if not raw or raw.startswith("（効果音"):
                ex.append("no_line")
            if "＆" in speaker or "&" in speaker:
                ex.append("mixed_speakers")
            if speaker != me:
                if speaker in VAGUE:
                    st["vague_speaker_kept"][speaker or "(none)"] = st["vague_speaker_kept"].get(speaker or "(none)", 0) + 1
                else:
                    ex.append("other_speaker")
                    st["other_speakers"][speaker] = st["other_speakers"].get(speaker, 0) + 1
        text = B.clean_text(raw)
        if raw and "no_line" not in ex and len(B.WORD_CHARS.findall(text)) < 1:
            ex.append("no_words")
        src = os.path.join(folder, fn)
        dur, why = B.wav_info(src)
        if why:
            ex.append(why)
        if stem in drop:
            ex.append("voice_mismatch")
        if not ex:
            h = md5(src)
            if h and h in seen:
                ex.append("duplicate_audio")
            elif h:
                seen[h] = stem
        sb = B.apply_names(text, names)
        row.update(raw=raw[: B.MAX_TEXT], text=text, sbv2_text=sb, asr_text=sb, speaker_name=speaker, scenario=scen)
        if dur is not None:
            row["dur_s"] = round(dur, 3)
        if not ex:
            dst = os.path.join(ds, "wavs", up, stem + ".wav")
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copyfile(src, dst)
                row["wav"] = f"{up}/{stem}.wav"
            except OSError:
                ex.append("copy_failed")
        row["exclude"] = ex
        if ex:
            st["excluded"][ex[0]] = st["excluded"].get(ex[0], 0) + 1
        else:
            st["kept"] += 1
            st["kept_s"] += dur or 0.0
        rows.append(row)
    st["kept_s"] = round(st["kept_s"], 1)
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--names", default=os.path.join(HERE, "..", "eve_burst", "eve_names.json"))
    ap.add_argument("--codes", default="koj,mar")
    ap.add_argument("--drop-list", default="", help="text file: one recording id per line to exclude (voice_mismatch)")
    a = ap.parse_args(argv)
    if B.inside_repo(a.out):
        print("refusing to write inside the repository", file=sys.stderr)
        return 2
    try:
        drop: set[str] = set()
        if a.drop_list and os.path.isfile(a.drop_list) and os.path.getsize(a.drop_list) < 4_000_000:
            with open(a.drop_list, encoding="utf-8") as f:
                drop = {ln.split()[0] for ln in f.read().splitlines()[:100_000] if ln.strip()}
        table = read_table(a.root)
        names = B.load_names(a.names)
        ds = os.path.join(a.out, "dataset")
        rows, stats = [], {}
        for c in [c.strip() for c in a.codes.split(",") if c.strip()]:
            prefix = c.lower()
            rows += build_code(a.root, ds, table, prefix, B.FOLDERS.get(prefix, prefix.upper()), names, drop, stats)
        os.makedirs(ds, exist_ok=True)
        with open(os.path.join(ds, "meta.jsonl"), "w", encoding="utf-8", newline="\n") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        print(json.dumps(stats, ensure_ascii=False))
        return 0
    except (OSError, ValueError, csv.Error) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    sys.exit(main())
