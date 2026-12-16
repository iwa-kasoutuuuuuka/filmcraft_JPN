#!/usr/bin/env python3
"""Listen to WAV files with two recognisers and measure them (run with the Qwen3-TTS venv).

Called by ``bench.py evaluate`` and ``bench.py refs``; it can also be run by hand:

    python -X utf8 analyze.py --jobs jobs.jsonl --out raw.jsonl [--device cuda:0|cpu] [--no-asr]

``jobs.jsonl``: one ``{"key", "wav"}`` per line. For every job one JSON line is appended to ``--out``:

* ``whisper``     the text kotoba-whisper-v2.0 (faster-whisper) hears,
* ``whisperKana`` that text read by pyopenjtalk-plus (katakana) and ``whisperPh`` its phonemes,
* ``ctcPh``       the phonemes the HuBERT phoneme CTC recogniser hears (0.4 s of silence padded at both ends),
* acoustics: ``seconds``, ``peakDb``, ``rmsDb`` (active speech), ``activeSeconds``, ``leadSilence``, ``tailSilence``,
  ``f0Median``, ``f0P5``, ``f0P95``, ``rangeSemitones`` (12·log2(p95/p5) of voiced frames, pyin), ``voicedSeconds``.

* volume: ``lufs`` (ITU-R BS.1770 integrated loudness), ``rmsAllDb``, ``clippedSamples`` (samples at 16-bit full
  scale), ``speechSeconds`` (from the first to the last active frame);
* a job with ``norm`` (a path) also gets a listening copy there: same sample rate, 16-bit mono, at
  ``--target-lufs`` (default -23) with the sample peak at or below ``--ceiling`` (default -1 dBFS); ``normGainDb``,
  ``normLufs``, ``normLimited`` (true when the peak ceiling, not the target, set the gain). The original is never
  changed and every measurement above is made on the original.

Jobs already in ``--out`` with the same file size and mtime are skipped, so a stopped run resumes.
The recognisers come from ``tools/eve_burst/tts_readings.py`` (class ``Ears``), imported, not copied.
Input is hostile: a missing, empty or broken file gives ``{"key", "error"}`` and the run goes on.
Exit 0 when the run finished (even with per-file errors), 2 on bad arguments.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_TOOLS = os.path.dirname(HERE)
MAX_JOBS = 100_000
MAX_SECONDS = 120.0
DEFAULT_WHISPER = "E:/filmcraft_JPN/models/kotoba-whisper-v2.0-faster"
DEFAULT_CTC = "E:/filmcraft_JPN/models/japanese-hubert-base-phoneme-ctc-v4"


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def finite(x, nd: int = 3):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, nd) if math.isfinite(x) else None


def read_jobs(path: str) -> list[dict]:
    jobs = []
    with io.open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if len(jobs) >= MAX_JOBS:
                break
            line = line.strip()
            if not line:
                continue
            try:
                j = json.loads(line)
            except ValueError:
                continue
            if isinstance(j, dict) and isinstance(j.get("key"), str) and isinstance(j.get("wav"), str):
                jobs.append(j)
    return jobs


def done_keys(path: str) -> dict[str, tuple]:
    out: dict[str, tuple] = {}
    if not os.path.isfile(path):
        return out
    with io.open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and isinstance(r.get("key"), str):
                out[r["key"]] = (r.get("size"), r.get("mtime"), bool(r.get("asr")), "lufs" in r or "error" in r)
    return out


def file_sig(p: str) -> tuple:
    st = os.stat(p)
    return st.st_size, int(st.st_mtime)


def _biquad(kind: str, f0: float, q: float, gain_db: float, fs: float):
    """Coefficients of the BS.1770 K-weighting stages for any sample rate (the analog prototypes of the
    standard's 48 kHz filters, bilinear transform; at 48 kHz they give the coefficients of the standard)."""
    k = math.tan(math.pi * f0 / fs)
    a0 = 1 + k / q + k * k
    den = [1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0]
    if kind == "shelf":
        vh = 10 ** (gain_db / 20)
        vb = vh ** 0.4996667741545416
        b = [(vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0]
    else:
        b = [1.0, -2.0, 1.0]
    return b, den


def loudness_lufs(np, w, sr: int):
    """Integrated loudness (ITU-R BS.1770, K-weighting, 400 ms blocks, absolute and relative gates) of a
    mono signal; None for silence."""
    from scipy.signal import lfilter

    if sr < 8000 or w.size == 0:
        return None
    b1, a1 = _biquad("shelf", 1681.974450955533, 0.7071752369554196, 3.999843853973347, sr)
    b2, a2 = _biquad("hp", 38.13547087602444, 0.5003270373238773, 0.0, sr)
    y = lfilter(b2, a2, lfilter(b1, a1, w))
    blk, step = int(0.4 * sr), int(0.1 * sr)
    if y.size < blk:
        z = np.array([float(np.mean(y * y))])
    else:
        idx = np.arange(0, y.size - blk + 1, step)
        c = np.concatenate([[0.0], np.cumsum(y * y)])
        z = (c[idx + blk] - c[idx]) / blk
    lk = -0.691 + 10 * np.log10(z + 1e-20)
    z1 = z[lk > -70]
    if z1.size == 0:
        return None
    rel = -0.691 + 10 * math.log10(float(np.mean(z1))) - 10
    z2 = z[(lk > -70) & (lk > rel)]
    if z2.size == 0:
        return None
    return -0.691 + 10 * math.log10(float(np.mean(z2)))


def write_normalized(np, sf, w, sr: int, lufs, peak: float, out_path: str, target: float, ceiling: float) -> dict:
    """A copy at `target` LUFS with the sample peak at or below `ceiling` dBFS, same sample rate, 16-bit mono."""
    if lufs is None or peak <= 0:
        return {"normError": "silent: not normalised"}
    peak_db = 20 * math.log10(peak)
    gain = target - lufs
    limited = gain > ceiling - peak_db
    if limited:
        gain = ceiling - peak_db
    y = np.clip(w * (10 ** (gain / 20)), -1.0, 1.0)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    tmp = out_path + ".tmp.wav"
    sf.write(tmp, y, sr, subtype="PCM_16")
    os.replace(tmp, out_path)
    return {"norm": out_path, "normGainDb": finite(gain, 2), "normLufs": finite(lufs + gain, 2), "normLimited": bool(limited)}


def acoustics(np, librosa, sf, path: str) -> dict:
    info = sf.info(path)
    if info.frames <= 0 or info.samplerate <= 0:
        return {"error": "empty audio"}
    frames = int(min(info.frames, info.samplerate * MAX_SECONDS))
    w2, sr = sf.read(path, frames=frames, always_2d=True, dtype="float64")
    w2 = np.nan_to_num(w2, nan=0.0, posinf=0.0, neginf=0.0)
    w = w2.mean(axis=1)
    out = {"seconds": finite(info.frames / info.samplerate), "sampleRate": int(info.samplerate), "channels": int(info.channels),
           "subtype": str(info.subtype)}
    if w.size == 0:
        return {**out, "error": "empty audio"}
    peak = float(np.max(np.abs(w)))
    out["peakDb"] = finite(20 * math.log10(peak), 2) if peak > 0 else -120.0
    # samples stuck at full scale (16-bit: 32767 / -32768), counted per sample frame
    out["clippedSamples"] = int(np.count_nonzero(np.max(np.abs(w2), axis=1) >= 32766.5 / 32768))
    out["rmsAllDb"] = finite(10 * math.log10(float(np.mean(w * w)) + 1e-12), 2)
    lufs = loudness_lufs(np, w, sr)
    out["lufs"] = finite(lufs, 2) if lufs is not None else None
    out["_signal"] = (w, sr, lufs, peak)
    hop = max(1, int(sr * 0.02))
    nfr = w.size // hop
    if nfr == 0:
        return {**out, "activeSeconds": 0.0, "silent": True}
    fr = w[: nfr * hop].reshape(nfr, hop)
    rms = np.sqrt(np.mean(fr * fr, axis=1) + 1e-12)
    db = 20 * np.log10(rms)
    thr = max(float(db.max()) - 40.0, -55.0)
    act = db > thr
    idx = np.flatnonzero(act)
    if idx.size == 0 or out["peakDb"] < -50:
        return {**out, "activeSeconds": 0.0, "silent": True}
    out["activeSeconds"] = finite(idx.size * hop / sr)
    out["leadSilence"] = finite(idx[0] * hop / sr)
    out["tailSilence"] = finite((nfr - 1 - idx[-1]) * hop / sr)
    out["rmsDb"] = finite(10 * math.log10(float(np.mean(rms[act] ** 2)) + 1e-12), 2)
    out["silent"] = False
    out["speechSeconds"] = finite(max(0.0, (idx[-1] - idx[0] + 1) * hop / sr))
    y = librosa.resample(w, orig_sr=sr, target_sr=16000) if sr != 16000 else w
    f0, vflag, _ = librosa.pyin(y, fmin=60.0, fmax=700.0, sr=16000, frame_length=1024, hop_length=160)
    f0 = np.asarray(f0, dtype="float64")
    v = f0[np.isfinite(f0) & np.asarray(vflag, dtype=bool)]
    out["voicedSeconds"] = finite(v.size * 160 / 16000)
    if v.size >= 10:
        p5, p50, p95 = (float(np.percentile(v, q)) for q in (5, 50, 95))
        out.update({"f0Median": finite(p50, 1), "f0P5": finite(p5, 1), "f0P95": finite(p95, 1),
                    "rangeSemitones": finite(12 * math.log2(p95 / p5), 2) if p5 > 0 else None})
    return out


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--device", default="cuda:0", help="cuda:0 or cpu")
    ap.add_argument("--whisper", default=os.environ.get("TTS_BENCH_WHISPER", DEFAULT_WHISPER))
    ap.add_argument("--ctc", default=os.environ.get("TTS_BENCH_CTC", DEFAULT_CTC))
    ap.add_argument("--no-asr", action="store_true", help="acoustics only (no recogniser, no GPU)")
    ap.add_argument("--force", action="store_true", help="redo jobs already in --out")
    ap.add_argument("--target-lufs", type=float, default=-23.0, help="loudness of the listening copies (job field `norm`)")
    ap.add_argument("--ceiling", type=float, default=-1.0, help="highest sample peak of the listening copies, dBFS")
    a = ap.parse_args(argv)
    if a.device == "cpu" or a.no_asr:
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
    try:
        jobs = read_jobs(a.jobs)
    except OSError as e:
        print(f"cannot read jobs: {e}", file=sys.stderr)
        return 2
    sys.path.insert(0, HERE)
    sys.path.insert(0, os.path.join(REPO_TOOLS, "eve_burst"))
    from benchlib.kana import phonemes as kana_phonemes  # noqa: E402
    import librosa  # noqa: E402
    import numpy as np  # noqa: E402
    import soundfile as sf  # noqa: E402

    done = {} if a.force else done_keys(a.out)
    todo = []
    for j in jobs:
        try:
            sig = file_sig(j["wav"])
        except OSError:
            sig = (None, None)
        d = done.get(j["key"])
        norm_ok = not j.get("norm") or os.path.isfile(j["norm"])
        if d and d[0] == sig[0] and d[1] == sig[1] and (d[2] or a.no_asr) and d[3] and norm_ok:
            continue
        todo.append(j)
    emit({"progress": 0.0, "status": f"{len(todo)} of {len(jobs)} files to analyse"})
    if not todo:
        emit({"done": True, "analysed": 0, "failed": 0})
        return 0
    ears = jt = None
    t0 = time.time()
    if not a.no_asr:
        from tts_readings import Ears  # noqa: E402
        import pyopenjtalk  # noqa: E402

        jt = pyopenjtalk
        ears = Ears(a.whisper, a.ctc, a.device)
        emit({"progress": 0.0, "status": f"recognisers loaded on {a.device} in {time.time() - t0:.1f} s"})
    n_ok = n_bad = 0
    os.makedirs(os.path.dirname(os.path.abspath(a.out)) or ".", exist_ok=True)
    with io.open(a.out, "a", encoding="utf-8", newline="\n") as out:
        for i, j in enumerate(todo):
            rec: dict = {"key": j["key"], "wav": j["wav"]}
            try:
                if not os.path.isfile(j["wav"]):
                    raise FileNotFoundError("missing file")
                rec["size"], rec["mtime"] = file_sig(j["wav"])
                if rec["size"] <= 44:
                    raise ValueError("empty WAV")
                rec.update(acoustics(np, librosa, sf, j["wav"]))
                sig_ = rec.pop("_signal", None)
                if sig_ is not None and isinstance(j.get("norm"), str) and j["norm"]:
                    # a loudness-matched copy for listening; the original is never changed
                    w_, sr_, lufs_, peak_ = sig_
                    rec.update(write_normalized(np, sf, w_, sr_, lufs_, peak_, j["norm"], a.target_lufs, a.ceiling))
                if ears is not None and "error" not in rec:
                    if rec.get("silent"):
                        rec.update({"whisper": "", "whisperKana": "", "whisperPh": [], "ctcPh": []})
                    else:
                        heard = ears.text(j["wav"])
                        kana = ""
                        if heard.strip():
                            try:
                                kana = jt.g2p(heard, kana=True)
                            except Exception:  # noqa: BLE001  a text the analyser cannot read is no reason to stop
                                kana = ""
                        rec.update({"whisper": heard, "whisperKana": kana, "whisperPh": kana_phonemes(kana)[0],
                                    "ctcPh": [p for p in ears.phonemes(j["wav"]) if p]})
                    rec["asr"] = True
                if jt is not None and isinstance(j.get("readingOf"), str) and j["readingOf"].strip():
                    # a private line without a hand-written reading: the analyser's reading, marked as such
                    rec["expectedKana"] = jt.g2p(j["readingOf"][:2000], kana=True)
                    rec["expectedWords"] = {w: jt.g2p(w, kana=True) for w in (j.get("words") or [])[:50] if isinstance(w, str) and w}
            except Exception as e:  # noqa: BLE001  one bad file must not end the run
                rec["error"] = f"{type(e).__name__}: {e}"[:500]
            if "error" in rec:
                n_bad += 1
            else:
                n_ok += 1
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            out.flush()
            if (i + 1) % 10 == 0 or i + 1 == len(todo):
                emit({"progress": round((i + 1) / len(todo), 3), "status": f"analysed {i + 1}/{len(todo)}"})
    emit({"done": True, "analysed": n_ok, "failed": n_bad, "seconds": round(time.time() - t0, 1)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
