#!/usr/bin/env python3
"""EVE new generation (PS2, NG): the voice table -> meta.jsonl in the layout of burst_dataset.py (what build_dataset.py
and tools/eve_lo/lo_train_data.py asr read). Only 小次郎 (KOJ) and まりな (MAR) by default.

The dump is the user's own extraction (read only); personal study only, nothing is published. --out must be OUTSIDE this
repository (refused otherwise). Nothing about the game's lines or recordings is stored in the repository: this tool only
reads them from --root and writes under --out.

    python -I -X utf8 tools/qwen3_ft/ng_dataset.py --root "G:/PS2_EVE_NG解析データ" --out G:/Gtemp/ng_train \
        [--names names.json] [--drop-list G:/Gtemp/ng_train/voice_mismatch.txt]

Differences from burst_dataset.py / tfa_dataset.py: the table (ボイス, シーン, 話者, 台詞) names the speaker, and the
recordings are NOT in speaker folders (03_音声/ボイス/{小次郎編,まりな編,終章,共通,使用箇所不明}/<scene>/NNNNN.wav), so the
recordings are indexed over every folder by their number and a row is used when its speaker column is exactly the
character's name. Rows of other or vague speakers (声, 男, ...) are never used (counted in report). Extra exclusion
reasons: ``no_recording`` (table row without a WAV), ``duplicate_audio`` (byte-identical to an earlier recording),
``voice_mismatch`` (listed in --drop-list: the speaker-embedding check found a different voice).
Writes ``OUT/dataset/wavs/<CODE>/<id>.wav`` (plain copies), ``OUT/dataset/meta.jsonl`` and ``OUT/dataset/table_report.json``.
Input is treated as hostile: caps, bad rows counted, nothing is fatal.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import sys
import wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import burst_dataset as B  # noqa: E402

SPEAKER = {"KOJ": "小次郎", "MAR": "まりな"}
MAX_INDEX = 40_000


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


def index_wavs(root: str) -> dict[str, list[str]]:
    """{number: [paths]} over every folder under 03_音声/ボイス."""
    base = os.path.join(root, "03_音声", "ボイス")
    idx: dict[str, list[str]] = {}
    n = 0
    for dp, _dn, fs in os.walk(base):
        for f in fs:
            if f.lower().endswith(".wav"):
                n += 1
                if n > MAX_INDEX:
                    return idx
                idx.setdefault(os.path.splitext(f)[0], []).append(os.path.join(dp, f))
    return idx


def md5(path: str) -> str | None:
    try:
        if os.path.getsize(path) > B.MAX_WAV_BYTES:
            return None
        with open(path, "rb") as f:
            return hashlib.md5(f.read()).hexdigest()
    except OSError:
        return None


def rate_of(path: str):
    try:
        with wave.open(path, "rb") as w:
            return w.getframerate()
    except (OSError, EOFError, wave.Error):
        return None


def build_code(root, ds, table, idx, up, names, drop, stats):
    me = SPEAKER[up]
    st = stats.setdefault(up, {"table_rows": 0, "table_voice_numbers": 0, "with_recording": 0, "excluded": {}, "kept": 0,
                               "kept_s": 0.0, "folders": {}, "rates": {}, "durations": {}})
    by: dict[str, list] = {}
    for r in table:
        if r[2].strip() == me:
            st["table_rows"] += 1
            by.setdefault(r[0].strip(), []).append(r)
    st["table_voice_numbers"] = len(by)
    seen: dict[str, str] = {}
    rows = []
    for stem in sorted(by):
        ents = by[stem]
        ex: list[str] = []
        row = {"id": stem, "code": up}
        paths = idx.get(stem, [])
        variants = {e[3].strip() for e in ents}
        first = ents[0]
        raw, scen = first[3].strip(), first[1]
        if not paths:
            ex.append("no_recording")
        else:
            st["with_recording"] += 1
        if len(paths) > 1:
            ex.append("ambiguous")
        if len(variants) > 1:
            ex.append("ambiguous")
        if not raw or raw.startswith("（効果音"):
            ex.append("no_line")
        text = B.clean_text(raw)
        if raw and "no_line" not in ex and len(B.WORD_CHARS.findall(text)) < 1:
            ex.append("no_words")
        src = paths[0] if paths else ""
        dur = None
        if src:
            dur, why = B.wav_info(src)
            if why:
                ex.append(why)
            folder = os.path.relpath(src, os.path.join(root, "03_音声", "ボイス")).split(os.sep)[0]
            row["folder"] = folder
            st["folders"][folder] = st["folders"].get(folder, 0) + 1
            rt = rate_of(src)
            st["rates"][str(rt)] = st["rates"].get(str(rt), 0) + 1
            row["src_rate"] = rt
        if stem in drop:
            ex.append("voice_mismatch")
        if not ex and src:
            h = md5(src)
            if h and h in seen:
                ex.append("duplicate_audio")
            elif h:
                seen[h] = stem
        sb = B.apply_names(text, names)
        row.update(raw=raw[: B.MAX_TEXT], text=text, sbv2_text=sb, asr_text=sb, speaker_name=me, scenario=scen)
        if dur is not None:
            row["dur_s"] = round(dur, 3)
            b = "<1" if dur < 1 else "1-2" if dur < 2 else "2-4" if dur < 4 else "4-8" if dur < 8 else "8-15" if dur < 15 else ">=15"
            st["durations"][b] = st["durations"].get(b, 0) + 1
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


def other_speaker_report(table):
    out: dict[str, int] = {}
    for r in table:
        s = r[2].strip()
        if s in SPEAKER.values():
            continue
        if ("小次郎" in s or "まりな" in s or "＆" in s or "&" in s):
            out[s] = out.get(s, 0) + 1
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--names", default=os.path.join(HERE, "..", "eve_burst", "eve_names.json"))
    ap.add_argument("--codes", default="KOJ,MAR")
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
        idx = index_wavs(a.root)
        ds = os.path.join(a.out, "dataset")
        rows, stats = [], {}
        for c in [c.strip().upper() for c in a.codes.split(",") if c.strip()]:
            if c in SPEAKER:
                rows += build_code(a.root, ds, table, idx, c, names, drop, stats)
        os.makedirs(ds, exist_ok=True)
        with open(os.path.join(ds, "meta.jsonl"), "w", encoding="utf-8", newline="\n") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        stats["_vague_or_mixed_speaker_rows_not_used"] = other_speaker_report(table)
        stats["_recordings_indexed"] = sum(len(v) for v in idx.values())
        stats["_numbers_in_several_folders"] = sum(1 for v in idx.values() if len(v) > 1)
        with open(os.path.join(ds, "table_report.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(stats, f, ensure_ascii=False, indent=1)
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
