#!/usr/bin/env python3
"""EVE burst error PLUS: the voice table -> meta.jsonl in the layout of the Lost One dataset (what build_dataset.py reads).

The dump is the user's own extraction (read only); personal study only, nothing is published. --out must be OUTSIDE this
repository (refused otherwise). Nothing about the game's lines or recordings is stored in the repository: this tool only
reads them from --root and writes under --out.

    python -X utf8 tools/qwen3_ft/burst_dataset.py --root "E:/filmcraft_JPN/PS2_EVE_Bursterror解析データ" \
        --out G:/Gtemp/burst_train [--names tools/eve_burst/eve_names.json] [--codes koj,mar]

Reads ``00_目録/ボイスと台詞の対応表.tsv`` (voice file, ..., speaker, line, kind) and the WAVs of ``03_音声/ボイス/<code>_*``.
Per recording writes ``OUT/dataset/wavs/<CODE>/<stem>.wav`` (a plain copy) and one row of ``OUT/dataset/meta.jsonl``::

    {"id", "code": "KOJ", "wav": "KOJ/koj0003.wav", "raw", "text", "sbv2_text", "asr_text", "speaker_name", "scenario",
     "dur_s", "exclude": [reasons]}

``text`` is what the Qwen3-TTS fine-tune is trained on (the line as written: brackets of inner voices removed, ‥ as …,
game readings 茜（あかね） resolved to the kana). ``sbv2_text`` is the same with the names of the dictionary
(``eve_names.json``) written as katakana, for Style-Bert-VITS2; ``asr_text`` (= ``sbv2_text``) is what the CPU
recogniser (``tools/eve_lo/lo_train_data.py asr``) compares the recording with. No emotion label is written.

Rows are excluded (``exclude`` non-empty, no WAV copied) for: a line that is only a sound effect or empty
(``no_line``), a line without any word (``no_words``), a line that is only a name tag (``name_label``), a line of several speakers (``mixed_speakers``), a file with
different lines or speakers in the table (``ambiguous``), a WAV that is not readable PCM (``unreadable_wav``) or too big
(``too_big``), a recording without a table row (``no_table_row``). Input is treated as hostile: file and row counts and
sizes are capped, bad rows are counted, and nothing is fatal.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import sys
import wave

REPO = os.path.normcase(os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
MAX_ROWS = 100_000          # rows of the voice table
MAX_TSV_BYTES = 64 * 1024 * 1024
MAX_FILES = 5_000           # WAVs per speaker folder
MAX_WAV_BYTES = 64 * 1024 * 1024
MAX_WAV_S = 120.0
MAX_TEXT = 400
MAX_NAMES = 2_000
FOLDERS = {"koj": "KOJ", "mar": "MAR"}   # folder prefix (03_音声/ボイス/<prefix>_*) -> speaker code
CODE_TO_PREFIX = {v: k for k, v in FOLDERS.items()}

RUBY = re.compile(r"｜([^《｜]+)《([^》]+)》|([一-鿿々]+)《([^》]+)》")
PAREN_READING = re.compile(r"([一-鿿々]+)（([ぁ-んァ-ヶー]+)）")
WORD_CHARS = re.compile(r"[ぁ-ゖァ-ヺ一-鿿々〆ヵヶA-Za-z0-9]")
KANJI = re.compile(r"[一-鿿々]")


FULLWIDTH = {c: c - 0xFEE0 for c in list(range(0xFF10, 0xFF1A)) + list(range(0xFF21, 0xFF3B)) + list(range(0xFF41, 0xFF5B))}


def inside_repo(path: str) -> bool:
    p = os.path.normcase(os.path.abspath(path))
    return p == REPO or p.startswith(REPO + os.sep)


def to_kata(s: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


def clean_text(raw: str) -> str:
    """The line as the model is trained on it: readings resolved, brackets and markers dropped, pauses as …."""
    t = str(raw or "")[:MAX_TEXT].translate(FULLWIDTH)
    t = PAREN_READING.sub(lambda m: m.group(2), t)
    t = RUBY.sub(lambda m: m.group(2) or m.group(4), t)
    t = re.sub(r"[‥]+", lambda m: "…" * len(m.group(0)), t)
    t = re.sub(r"[〜～]", "ー", t)
    t = re.sub(r"[（）()「」『』“”\"＜＞<>〈〉《》【】［］\[\]▽▼△▲☆★♪♡・]", "", t)
    t = re.sub(r"[―─━‐－]+", "…", t)
    t = re.sub(r"(?<=[。、？！…!?])[\s\u3000]+", "", t)
    t = re.sub(r"[\s\u3000]+", "、", t.strip())
    t = re.sub(r"…{3,}", "……", t)
    t = re.sub(r"、{2,}", "、", t)
    t = re.sub(r"[、]+$", "", t)
    return t.strip()


def load_names(path: str | None) -> list[tuple[str, str]]:
    """[(surface, katakana)] longest surface first, from {surface: hiragana-or-katakana reading}."""
    if not path:
        return []
    try:
        if os.path.getsize(path) > 1_000_000:
            return []
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    out = []
    if isinstance(d, dict):
        for k, v in list(d.items())[:MAX_NAMES]:
            if isinstance(k, str) and isinstance(v, str) and k and re.fullmatch(r"[ぁ-ゖァ-ヺー]+", v):
                out.append((k, to_kata(v)))
    out.sort(key=lambda kv: -len(kv[0]))
    return out


def apply_names(text: str, names: list[tuple[str, str]]) -> str:
    for k, v in names:
        text = text.replace(k, v)
    return text


def wav_info(path: str):
    """(seconds, None) or (None, reason)."""
    try:
        if os.path.getsize(path) > MAX_WAV_BYTES:
            return None, "too_big"
        with wave.open(path, "rb") as w:
            n, r, sw = w.getnframes(), w.getframerate(), w.getsampwidth()
        if r < 8000 or r > 192000 or n <= 0 or sw != 2:
            return None, "unreadable_wav"
        s = n / r
        return (s, None) if s <= MAX_WAV_S else (None, "too_big")
    except (OSError, EOFError, wave.Error):
        return None, "unreadable_wav"


def read_table(root: str):
    path = os.path.join(root, "00_目録", "ボイスと台詞の対応表.tsv")
    if os.path.getsize(path) > MAX_TSV_BYTES:
        raise ValueError("voice table too big")
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = []
        for n, r in enumerate(csv.reader(f, delimiter="\t")):
            if n == 0:
                continue
            if n > MAX_ROWS:
                break
            if len(r) >= 6:
                rows.append(r)
    return rows


def build_code(root: str, ds: str, table, prefix: str, up: str, names, stats: dict) -> list[dict]:
    voice_dir = os.path.join(root, "03_音声", "ボイス")
    folder = None
    for n in sorted(os.listdir(voice_dir)):
        if n.startswith(prefix + "_") and os.path.isdir(os.path.join(voice_dir, n)):
            folder = os.path.join(voice_dir, n)
            break
    st = stats.setdefault(up, {"wavs": 0, "rows": 0, "excluded": {}, "kept": 0, "kept_s": 0.0})
    if folder is None:
        st["excluded"]["no_folder"] = 1
        return []
    wavs = sorted(f for f in os.listdir(folder) if f.lower().endswith(".wav"))[:MAX_FILES]
    st["wavs"] = len(wavs)
    by: dict[str, list] = {}
    for r in table:
        if r[0].startswith(prefix):
            by.setdefault(os.path.splitext(r[0])[0], []).append(r)
    rows = []
    for fn in wavs:
        stem = os.path.splitext(fn)[0]
        ex: list[str] = []
        ents = by.get(stem, [])
        row = {"id": stem, "code": up}
        if not ents:
            ex.append("no_table_row")
            raw, speaker, scen = "", "", ""
        else:
            variants = {(e[4].strip(), e[5].strip()) for e in ents}
            first = ents[0]
            raw, speaker, scen = first[5].strip(), first[4].strip(), first[2]
            if len(variants) > 1:
                ex.append("ambiguous")
            if not raw or raw.startswith("（効果音"):
                ex.append("no_line")
            if not speaker and len(raw) <= 6 and any(raw in k for k, _ in names):
                ex.append("name_label")   # the table's line is only a name tag (c02: 63 recordings of mar): not the spoken words
            if "＆" in speaker or "&" in speaker:
                ex.append("mixed_speakers")
        text = clean_text(raw)
        if raw and "no_line" not in ex and len(WORD_CHARS.findall(text)) < 1:
            ex.append("no_words")
        src = os.path.join(folder, fn)
        dur, why = wav_info(src)
        if why:
            ex.append(why)
        sb = apply_names(text, names)
        row.update(raw=raw[:MAX_TEXT], text=text, sbv2_text=sb, asr_text=sb, speaker_name=speaker, scenario=scen)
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
        st["rows"] += 1
        rows.append(row)
    st["kept_s"] = round(st["kept_s"], 1)
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--names", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "eve_burst", "eve_names.json"))
    ap.add_argument("--codes", default="koj,mar")
    a = ap.parse_args(argv)
    if inside_repo(a.out):
        print("refusing to write inside the repository", file=sys.stderr)
        return 2
    try:
        table = read_table(a.root)
        names = load_names(a.names)
        ds = os.path.join(a.out, "dataset")
        rows, stats = [], {}
        for c in [c.strip() for c in a.codes.split(",") if c.strip()]:
            prefix = c.lower()
            rows += build_code(a.root, ds, table, prefix, FOLDERS.get(prefix, prefix.upper()), names, stats)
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
