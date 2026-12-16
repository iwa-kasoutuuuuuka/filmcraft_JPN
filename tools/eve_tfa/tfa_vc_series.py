#!/usr/bin/env python3
"""The `vc` step for the TFA series: VOICEVOX -> Seed-VC for the lines without a recording, as voice files in the scripts.

The series runner synthesizes every line without `voiceFile` (Qwen3-TTS). This step runs BEFORE the runner: for each
episode it converts the lines the runner would synthesize (tfa_vc_batch.py: emotion style, wider intonation, long
reference, quality gate with retries, finishing copies) and writes a copy of the series script in which every line that
passed the gate has `voiceFile` set to the finished wav. Lines that failed the gate after the retries are left without a
voiceFile on purpose: the runner then synthesizes them with Qwen3-TTS (the fallback). Point the runner's input_dir at the
output folder (G:/Gtemp/tfa_work/in_vc by default, the file names stay tfa.epNN.fcscript.json).

  python tfa_vc_series.py --episodes 1-3 [--series-dir E:/filmcraft_JPN/tfa_out/series/script] [--out G:/Gtemp/tfa_work/vc]
         [--in-out G:/Gtemp/tfa_work/in_vc] [--run G:/Gtemp/tfa_work/run_vc.json] [--profile p.json] [--map-only]

Run with the Qwen3 venv Python. Everything is resumable (finished wavs are kept). VOICEVOX credit: the manifests list it.
The voice map is a first guess for everyone but 小次郎 (female -> 四国めたん, deep male -> 青山龍星, other men -> 玄野武宏,
children are not converted): listen before relying on it. A speaker with no reference clip is not converted.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True

LONG_REF = r"E:\filmcraft_JPN\tfa_out\voices\refs\koj\koj_long.wav"
DEEP = {"hon", "pri", "pre", "pro", "edo", "wor", "bla", "gen"}
FEMALE = {"mar", "ami", "ado", "kyo", "yuk", "yay", "pur", "sae", "him", "ito", "nao", "kao", "naz", "uke", "boo", "nur"}
CHILD = {"kai", "mki", "mka"}
V_MALE, V_DEEP, V_FEMALE = "玄野武宏/ノーマル", "青山龍星/ノーマル", "四国めたん/ノーマル"


def read_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def write_json(p, o):
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(o, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def parse_eps(spec: str, n: int = 99):
    out = set()
    for part in (spec or "").split(","):
        m = re.fullmatch(r"\s*(\d+)(?:\s*-\s*(\d+))?\s*", part)
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        out.update(range(max(1, a), min(n, b) + 1))
    return sorted(out)


def voice_map(run: dict) -> dict:
    """{speaker id: {voicevox, ref, refText}} from the runner config (its voice picks and speaker abbreviations)."""
    pick = (run.get("voices") or {}).get("pick") or {}
    abbr = (run.get("screen") or {}).get("speaker_abbr") or {}
    out = {}
    for spk, p in pick.items():
        ab = abbr.get(spk) or (spk[:3] if isinstance(spk, str) else "")
        if ab in CHILD or not isinstance(p, dict):
            continue
        voice = V_DEEP if ab in DEEP else V_FEMALE if ab in FEMALE else V_MALE
        out[spk] = {"voicevox": voice, "ref": p.get("refAudio"), "refText": p.get("refText")}
    if "kojiro" in out and os.path.isfile(LONG_REF):
        out["kojiro"].update({"ref": LONG_REF, "refText": ""})
    return out


def inject(src_script: dict, manifest: dict, wav_dir: str):
    """Set voiceFile on the lines that were converted and passed the gate; returns (script, n set, n left to the runner)."""
    lines = manifest.get("lines") or {}
    flagged = set(manifest.get("qaFlagged") or []) | set(manifest.get("failed") or [])
    set_n = left = 0
    for sc in src_script.get("scenes") or []:
        for l in sc.get("lines") or []:
            r = lines.get(l.get("id")) if isinstance(l, dict) else None
            if not r:
                continue
            rel = r.get("finalFile") or (r.get("file") and "wav/" + r["file"])
            p = os.path.join(wav_dir, rel.replace("/", os.sep)) if rel else None
            if l["id"] in flagged or not p or not os.path.isfile(p):
                left += 1
                continue
            l["voiceFile"] = p.replace("\\", "/")
            set_n += 1
    return src_script, set_n, left


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--episodes", required=True)
    ap.add_argument("--series-dir", default=r"E:\filmcraft_JPN\tfa_out\series\script")
    ap.add_argument("--out", default=r"G:\Gtemp\tfa_work\vc")
    ap.add_argument("--in-out", default=r"G:\Gtemp\tfa_work\in_vc")
    ap.add_argument("--run", default=r"G:\Gtemp\tfa_work\run_vc.json")
    ap.add_argument("--profile")
    ap.add_argument("--map-only", action="store_true", help="only write voice_map.json and stop")
    ap.add_argument("--no-qa", action="store_true")
    a = ap.parse_args(argv)
    vmap = voice_map(read_json(a.run))
    mp = os.path.join(a.out, "voice_map.json")
    write_json(mp, vmap)
    print(f"voice map: {len(vmap)} speakers -> {mp}", flush=True)
    if a.map_only:
        return 0
    rc = 0
    for ep in parse_eps(a.episodes):
        src = os.path.join(a.series_dir, f"tfa.ep{ep:02d}.fcscript.json")
        if not os.path.isfile(src):
            print(f"ep{ep:02d}: no script {src}", flush=True)
            rc = 1
            continue
        wd = os.path.join(a.out, f"ep{ep:02d}")
        cmd = [sys.executable, "-X", "utf8", os.path.join(HERE, "tfa_vc_batch.py"), "--script", src, "--out", wd,
               "--voice-map", mp, "--skip-asr"]
        if a.profile:
            cmd += ["--profile", a.profile]
        if a.no_qa:
            cmd.append("--no-qa")
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        mf = os.path.join(wd, "manifest.json")
        if r.returncode != 0 or not os.path.isfile(mf):
            print(f"ep{ep:02d}: batch failed ({r.returncode}): {r.stderr[-300:]}", flush=True)
            rc = 1
            continue
        script, n_set, n_left = inject(read_json(src), read_json(mf), wd)
        write_json(os.path.join(a.in_out, os.path.basename(src)), script)
        print(f"ep{ep:02d}: {n_set} lines converted, {n_left} left to the runner (Qwen3 fallback)", flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
