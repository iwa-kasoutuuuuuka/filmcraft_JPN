#!/usr/bin/env python3
"""Voice variants for a protagonist who is cloned from another role's recordings, and a listening page.

A variants file (JSON, outside the repository: it holds reference transcripts) lists the sentences to read (written for
the test, not taken from the game) and the variants:

    {"sentences": [{"id": "s1", "kind": "calm", "text": "..."}],
     "variants": [{"id": "D", "title": "...", "ref": "refs/x.wav", "refText": "...", "seed": 11,
                   "post": [{"pitch": -1.5}] | [{"fx": "machine-light"}] | [], "from": "D"}]}

``from`` reuses the clones of another variant (then only ``post`` differs). ``post`` steps:

* ``{"pitch": semitones}``  ffmpeg ``rubberband=pitch=2^(st/12):formant=preserved`` (formant-preserving pitch shift)
* ``{"fx": name}``          the "machine voice" recipes in ``FX`` (numpy/scipy, deterministic; seed fixed)
* ``{"ffmpeg": "filters"}`` any ffmpeg audio filter chain (e.g. ``volume=3dB,alimiter=limit=0.891:level=false``)

    python lo_snake_voice.py --spec variants.json [--device cpu|cuda:0] [--seed-base 0] [--no-synth]
    python lo_snake_voice.py --fx machine-light --in a.wav --out b.wav       # apply one recipe to any line

Cloning runs Qwen3-TTS Base through tools/tts_bench/wrappers/qwen3_tts.py (``--seed``: torch.manual_seed once per
process; one process per variant, sentences in file order, so a variant is reproducible with its seed). Outputs:
<spec dir>/<variant>_<sentence>.wav and listen.html. Needs the Qwen3-TTS venv (numpy, scipy, soundfile) and ffmpeg
for the pitch step. Never writes into the repository.
"""

from __future__ import annotations

import argparse
import html
import io
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import lo_voices as LV  # noqa: E402

WRAPPER = os.path.join(HERE, "..", "tts_bench", "wrappers", "qwen3_tts.py")
HELPER = r"E:\Zfilmcraft_JPN\.claude\worktrees\agent-a5b80674cdae617de\tools\qwen3-tts\filmcraft_tts.py"

# "machine voice" recipes: band limit, ring modulation (carrier Hz, wet share), bit reduction (bits, wet share),
# sample-and-hold to a lower rate (aliasing), steady digital noise (dBFS), output level (dB RMS of speech)
FX = {
    "machine-light": {"band": [180, 6500], "ring_hz": 45.0, "ring_mix": 0.18, "bits": 10, "bits_mix": 0.25,
                      "hold_rate": 0, "noise_dbfs": -48.0, "level_db": -20.0, "seed": 7},
    "machine-strong": {"band": [280, 4800], "ring_hz": 70.0, "ring_mix": 0.35, "bits": 8, "bits_mix": 0.45,
                       "hold_rate": 11025, "noise_dbfs": -38.0, "level_db": -20.0, "seed": 7},
}


def read_wav(path):
    import soundfile as sf  # noqa: WPS433
    x, sr = sf.read(path, always_2d=True)
    return x.mean(axis=1), sr


def write_wav(path, x, sr):
    import numpy as np  # noqa: WPS433
    import soundfile as sf  # noqa: WPS433
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    if peak > 0.97:
        x = x * (0.97 / peak)
    sf.write(path, x, sr, subtype="PCM_16")


def apply_fx(x, sr, name):
    import numpy as np  # noqa: WPS433
    from scipy.signal import butter, sosfiltfilt  # noqa: WPS433
    p = FX[name]
    lo, hi = p["band"]
    hi = min(hi, sr / 2 * 0.95)
    y = sosfiltfilt(butter(4, [lo, hi], btype="band", fs=sr, output="sos"), x)
    t = np.arange(len(y)) / sr
    y = (1 - p["ring_mix"]) * y + p["ring_mix"] * y * np.sin(2 * np.pi * p["ring_hz"] * t) * 2.0
    q = 2 ** (p["bits"] - 1)
    y = (1 - p["bits_mix"]) * y + p["bits_mix"] * (np.round(y * q) / q)
    if p["hold_rate"] and p["hold_rate"] < sr:
        step = sr / p["hold_rate"]
        idx = (np.floor(np.arange(len(y)) / step) * step).astype(int)
        y = y[np.clip(idx, 0, len(y) - 1)]
    rms = float(np.sqrt(np.mean(y[np.abs(y) > 0.01] ** 2))) if np.any(np.abs(y) > 0.01) else 0.0
    if rms > 0:
        y = y * (10 ** (p["level_db"] / 20) / rms)
    rng = np.random.default_rng(p["seed"])
    y = y + rng.standard_normal(len(y)) * (10 ** (p["noise_dbfs"] / 20))
    return y


def pitch_shift(src, dst, semitones):
    ratio = 2 ** (semitones / 12)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-af",
           f"rubberband=pitch={ratio:.6f}:formant=preserved", dst]
    return subprocess.call(cmd), " ".join(cmd[6:8])


def synth(variant, sentences, out_dir, work, python, device):
    os.makedirs(work, exist_ok=True)
    jp = os.path.join(work, f"jobs_{variant['id']}.jsonl")
    with io.open(jp, "w", encoding="utf-8") as f:
        for s in sentences:
            f.write(json.dumps({"id": f"{variant['id']}_{s['id']}", "text": s["text"],
                                "out": os.path.join(out_dir, f"raw_{variant['id']}_{s['id']}.wav"),
                                "refAudio": variant["refAbs"], "refText": variant["refText"], "language": "ja"},
                               ensure_ascii=False) + "\n")
    cmd = [python, "-X", "utf8", WRAPPER, "--mode", "base", "--jobs", jp, "--seed", str(variant["seed"]),
           "--device", device, "--helper", HELPER]
    with io.open(os.path.join(work, f"out_{variant['id']}.jsonl"), "w", encoding="utf-8") as o, \
            io.open(os.path.join(work, f"err_{variant['id']}.log"), "w", encoding="utf-8") as e:
        return subprocess.call(cmd, stdout=o, stderr=e)


def run(a):
    with io.open(a.spec, encoding="utf-8") as f:
        spec = json.load(f)
    base = os.path.dirname(os.path.abspath(a.spec))
    if LV.inside_repo(base):
        print("the spec must be outside the repository", file=sys.stderr)
        return 2
    sents = spec["sentences"]
    for v in spec["variants"]:
        v["refAbs"] = os.path.normpath(os.path.join(base, v["ref"])) if v.get("ref") else ""
    byid = {v["id"]: v for v in spec["variants"]}
    for v in spec["variants"]:
        if not v.get("from") and not a.no_synth:
            rc = synth(v, sents, base, a.work, a.python, a.device)
            v["synthExit"] = rc
    for v in spec["variants"]:
        src_id = v.get("from") or v["id"]
        v["results"] = []
        for s in sents:
            raw = os.path.join(base, f"raw_{src_id}_{s['id']}.wav")
            out = os.path.join(base, f"{v['id']}_{s['id']}.wav")
            if not os.path.isfile(raw):
                v["results"].append({"sentence": s["id"], "error": "not synthesized"})
                continue
            cur = raw
            for step in v.get("post", []):
                if "pitch" in step:
                    rc, _ = pitch_shift(cur, out, float(step["pitch"]))
                    if rc != 0:
                        v["results"].append({"sentence": s["id"], "error": "ffmpeg rubberband failed"})
                        cur = None
                        break
                    cur = out
                elif "ffmpeg" in step:
                    tmp = out + ".in.wav"
                    os.replace(cur, tmp) if cur == out else None
                    src = tmp if os.path.isfile(tmp) else cur
                    rc = subprocess.call(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-af",
                                          str(step["ffmpeg"]), out])
                    if os.path.isfile(tmp):
                        os.remove(tmp)
                    if rc != 0:
                        v["results"].append({"sentence": s["id"], "error": "ffmpeg filter failed"})
                        cur = None
                        break
                    cur = out
                elif "fx" in step:
                    x, sr = read_wav(cur)
                    write_wav(out, apply_fx(x, sr, step["fx"]), sr)
                    cur = out
            if cur is None:
                continue
            if cur == raw:
                x, sr = read_wav(raw)
                write_wav(out, x, sr)
            m = LV.measure(out)
            v["results"].append({"sentence": s["id"], "wav": os.path.basename(out), "seconds": round(m["seconds"], 2),
                                 "f0": m["f0"], "f0_p10": m["f0_p10"], "f0_p90": m["f0_p90"]})
        if v.get("ref"):
            try:
                m = LV.measure(v["refAbs"])
                v["refMeasure"] = {"seconds": round(m["seconds"], 2), "f0": m["f0"], "f0_p10": m["f0_p10"], "f0_p90": m["f0_p90"]}
            except ValueError:
                pass
        elif byid.get(src_id, {}).get("refMeasure"):
            v["refMeasure"] = byid[src_id]["refMeasure"]
    spec["fxRecipes"] = FX
    spec["pitchCommand"] = "ffmpeg -i IN -af rubberband=pitch=2^(semitones/12):formant=preserved OUT"
    LV.write_private(os.path.join(base, "variants.result.json"), LV.dump(spec))
    LV.write_private(os.path.join(base, "listen.html"), page(spec))
    return 0


def page(spec):
    sents = spec["sentences"]
    rows = []
    for v in spec["variants"]:
        rm = v.get("refMeasure") or {}
        post = "、".join((f"ピッチ {s['pitch']:+} 半音(rubberband・フォルマント保持)" if "pitch" in s else
                         f"ffmpeg -af {s['ffmpeg']}" if "ffmpeg" in s else
                         f"機械音声の加工 {s['fx']}: {json.dumps(FX.get(s['fx'], {}), ensure_ascii=False)}") for s in v.get("post", [])) or "なし"
        ref_wav = v.get("ref") or (spec_ref(spec, v.get("from")) or "")
        cells = "".join(
            (f"<td><audio controls preload=none src=\"{html.escape(r['wav'])}\"></audio><br><small>{r['seconds']} 秒 / "
             f"{r['f0']} Hz ({r['f0_p10']}–{r['f0_p90']})</small></td>" if "wav" in r else f"<td>{html.escape(r.get('error', ''))}</td>")
            for r in v.get("results", []))
        rows.append(
            f"<tr><td><b>{html.escape(v['id'])}</b><br>{html.escape(v.get('title', ''))}</td>"
            f"<td><audio controls preload=none src=\"{html.escape(ref_wav)}\"></audio><br><small>{html.escape(v.get('refId', ''))} "
            f"{rm.get('seconds', '')} 秒 / {rm.get('f0', '')} Hz</small><br><small>{html.escape(v.get('refText', '') or '(' + str(v.get('from')) + ' と同じ)')}</small></td>"
            f"<td><small>種 {v.get('seed', '(' + str(v.get('from')) + ' の音声)')}<br>後処理: {html.escape(post)}</small></td>{cells}</tr>")
    head = "".join(f"<th>{html.escape(s['id'])}({html.escape(s['kind'])})<br><small>{html.escape(s['text'])}</small></th>" for s in sents)
    return ("<!doctype html><meta charset=utf-8><title>スネークの声の候補</title><style>body{font-family:sans-serif;margin:16px}"
            "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:6px;vertical-align:top;font-size:14px}"
            "audio{width:210px}</style><h1>スネーク(見城)の声の候補</h1>"
            f"<p>{html.escape(spec.get('note', ''))}</p><table><tr><th>案</th><th>参照(見城 KEN の録音、24 kHz の写し)</th>"
            f"<th>再現の条件</th>{head}</tr>{''.join(rows)}</table>")


def spec_ref(spec, vid):
    for v in spec["variants"]:
        if v["id"] == vid:
            return v.get("ref")
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--spec")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--python", default=LV.DEFAULT_PY)
    ap.add_argument("--work", default=r"R:\lostone\voices\snake")
    ap.add_argument("--no-synth", action="store_true")
    ap.add_argument("--fx", choices=sorted(FX))
    ap.add_argument("--in", dest="inp")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    if a.fx:
        if not (a.inp and a.out):
            ap.error("--fx needs --in and --out")
        x, sr = read_wav(a.inp)
        write_wav(a.out, apply_fx(x, sr, a.fx), sr)
        return 0
    if not a.spec:
        ap.error("--spec or --fx")
    return run(a)


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    sys.exit(main())
