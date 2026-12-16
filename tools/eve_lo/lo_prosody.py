#!/usr/bin/env python3
"""Acoustic prosody features of the recorded and the synthesized lines of "EVE The Lost One" (user's own dump).

Phase 0/1 of the clone-TTS quality work: measure how the original actors speak (pitch level and range, final
contour, speed, loudness and its dynamics, spectral tilt, voicing, pauses), compare the synthesized lines with them,
and group a speaker's recordings into prosody clusters a person can listen to and name.

    features  every recorded line (one voice clip, one text) -> OUT/features.tsv + features.json
    synth     synthesized lines: --script X.fcscript.json --tts DIR (manifest.json) or --list jobs.json -> OUT/synth_<label>.*
    cluster   per-speaker z-scores, k-means clusters of --codes (KYO,KEN), OUT/clusters.json + clusters.html
    diagnose  synthesized vs recorded (distributions, final contour by text type, nearest-recording distance,
              single vs emotion reference) -> OUT/diagnosis.json + diagnosis_numbers.md
    accent    pitch-accent check: OpenJTalk accent phrases vs the F0 fall after CTC forced alignment
              (japanese-hubert phoneme CTC, CPU) -> OUT/accent.json

    python lo_prosody.py features --root DATA --out OUT [--jobs 4]
    python lo_prosody.py synth --script S --tts DIR --label single --speakers kyoko --out OUT
    python lo_prosody.py cluster --out OUT --codes KYO,KEN
    python lo_prosody.py diagnose --out OUT --code KYO --synth single,emotion
    python lo_prosody.py accent --out OUT --code KYO --synth single,emotion --n 20 --ctc MODEL
    python lo_prosody.py accent --out OUT --code KYO --synth same_single,same_emotion --same   (same texts)

CPU only (CUDA_VISIBLE_DEVICES is cleared). Needs numpy, scipy, librosa, soundfile, scikit-learn, pyopenjtalk (the
Qwen3-TTS venv has them; `accent` also needs torch + transformers). F0 is Praat's autocorrelation pitch through
praat-parselmouth (pip install --target G:/Gtemp/lostone_work/venv_prosody/site praat-parselmouth, or LO_PROSODY_SITE);
without it pYIN is used, which under-counts voicing on the XA recordings. Everything written holds the game's text and goes
to --out, which must be outside the repository. Input is treated as hostile: sizes are capped, unreadable clips are
skipped and reported, no crash on a bad file.
"""

from __future__ import annotations

import argparse
import html
import io
import json
import math
import os
import re
import sys
import urllib.parse

os.environ["CUDA_VISIBLE_DEVICES"] = ""
for _v in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True

import numpy as np  # noqa: E402

_REPO = os.path.normcase(os.path.abspath(os.path.join(HERE, "..", "..")))
DEFAULT_OUT = "E:/filmcraft_JPN/lostone_out/prosody"
DEFAULT_TMP = "R:/lostone/prosody"
DEFAULT_CTC = r"E:\filmcraft_JPN\models\japanese-hubert-base-phoneme-ctc-v4"
EXTRA_SITE = "G:/Gtemp/lostone_work/venv_prosody/site"     # pip install --target ... praat-parselmouth
SR = 16000
HOP = 160                      # 10 ms
FRAME = 1024                   # pyin window (64 ms)
MAX_SECONDS = 30.0
MAX_JOBS = 20000
F0_RANGE = {"male": (60.0, 400.0), "female": (100.0, 650.0), "?": (60.0, 650.0)}
PAUSE_MIN_S = 0.15
FINAL_S = 0.35
FINAL_TAIL_S = 0.12
DIR_ST = 1.5
SMALL_KANA = set("ャュョァィゥェォヮぁぃぅぇぉゃゅょゎ")
RUBY = re.compile(r"[｜|]([^《｜|]+)《([^》]*)》|([一-鿿々]+)《([^》]*)》")
NOT_SPOKEN = re.compile(r"[。、，．！？!?…‥・「」『』（）()［］\[\]〈〉《》｜\s　〜～―‐\-~☆♪“”\"'’：:；;]+")

NUM_COLS = ["dur_s", "speech_s", "morae", "mora_rate", "artic_rate", "voiced_ratio", "voicing_prob",
            "f0_med_hz", "f0_mean_hz", "f0_p10_hz", "f0_p90_hz", "f0_med_st", "range_st", "range_full_st",
            "f0_sd_st", "slope_st_s", "final_delta_st", "final_slope_st_s", "peak_pos", "rms_db", "peak_db",
            "dyn_db", "energy_sd_db", "centroid_hz", "tilt_db_oct", "bright_db", "flatness", "f0_microvar_st",
            "pauses", "pause_s", "pause_max_s", "pause_ratio", "lead_s", "trail_s"]
TXT_COLS = ["key", "no", "scene", "addr", "code", "character", "speaker_name", "label", "text", "text_type",
            "final_dir", "wav", "use", "exclude"]
# features used for clusters and distances (prosody, not voice identity or recording level)
PROS = ["f0_med_st", "range_st", "f0_sd_st", "final_delta_st", "mora_rate", "rms_db", "dyn_db", "voiced_ratio",
        "tilt_db_oct", "pause_ratio"]
DIST = ["f0_med_st", "range_st", "f0_sd_st", "final_delta_st", "mora_rate", "artic_rate", "dyn_db", "voiced_ratio",
        "pause_ratio"]
WORDS = {"f0_med_st": ("高めの声", "低めの声"), "range_st": ("抑揚が大きい", "抑揚が小さい"),
         "f0_sd_st": ("高さの揺れが大きい", "高さが平ら"), "final_delta_st": ("語尾が上がる", "語尾が下がる"),
         "mora_rate": ("速い", "ゆっくり"), "rms_db": ("大きい声", "小さい声"), "dyn_db": ("強弱の差が大きい", "強さが平ら"),
         "voiced_ratio": ("有声が多い(はっきり)", "息・ささやき気味"), "tilt_db_oct": ("張った明るい音色", "柔らかい・こもった音色"),
         "pause_ratio": ("間が多い", "間が少ない"), "artic_rate": ("区切り内が速い", "区切り内がゆっくり")}
JA_COL = {"f0_med_st": "高さ(100Hzからの半音)", "range_st": "抑揚の幅(半音、p10〜p90)", "f0_sd_st": "高さの標準偏差(半音)",
          "final_delta_st": "語尾の上下(半音)", "mora_rate": "話速(モーラ/秒)", "artic_rate": "区切り内の話速(モーラ/秒)",
          "rms_db": "大きさ(dB)", "dyn_db": "強弱の幅(dB、p10〜p90)", "voiced_ratio": "有声の割合", "tilt_db_oct": "スペクトルの傾き(dB/オクターブ)",
          "pause_ratio": "間の割合", "bright_db": "2kHz以上と以下の比(dB)", "f0_med_hz": "高さの中央値(Hz)", "speech_s": "発話の秒"}


def warn(msg: str) -> None:
    print(f"warning: {msg}", file=sys.stderr, flush=True)


def inside_repo(path: str) -> bool:
    p = os.path.normcase(os.path.abspath(path))
    return p == _REPO or p.startswith(_REPO + os.sep)


def finite(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def rnd(v, n=3):
    return round(float(v), n) if finite(v) else None


# ---------------------------------------------------------------------------------------------------- text
def plain(text: str) -> str:
    """Ruby markup ｜base《reading》 -> reading (what is spoken)."""
    return RUBY.sub(lambda m: m.group(2) if m.group(1) is not None else m.group(4), text or "")


def text_type(text: str) -> str:
    t = re.sub(r"[」』）)\s　]+$", "", (text or "").strip())
    if not t:
        return "other"
    if re.search(r"[！!][？?]|[？?][！!]", t[-3:]):
        return "surprise"
    if t.endswith(("？", "?")):
        return "question"
    if t.endswith(("！", "!")) or "！" in t:
        return "exclaim"
    if t.endswith(("……", "…", "‥")):
        return "trailing"
    return "statement"


_JT = None


def count_morae(text: str) -> tuple[int, str]:
    """(morae, method). pyopenjtalk kana reading when available, else spoken characters."""
    global _JT
    t = NOT_SPOKEN.sub("", plain(text))[:400]
    if not t:
        return 0, "empty"
    if _JT is None:
        try:
            import pyopenjtalk  # noqa: WPS433
            _JT = pyopenjtalk
        except ImportError:
            _JT = False
    if _JT:
        try:
            kana = _JT.g2p(t, kana=True)
            n = sum(1 for c in kana if ("ァ" <= c <= "ヶ" or c == "ー") and c not in SMALL_KANA)
            if n > 0:
                return n, "openjtalk"
        except Exception:  # noqa: BLE001  an unreadable text is no reason to stop
            pass
    return len(t), "chars"


# ---------------------------------------------------------------------------------------------------- audio
def load(path: str):
    """Mono float64 at 16 kHz (capped at MAX_SECONDS); raises ValueError/OSError."""
    import soundfile as sf  # noqa: WPS433
    from scipy.signal import resample_poly  # noqa: WPS433

    info = sf.info(path)
    if info.samplerate <= 0 or info.samplerate > 384000:
        raise ValueError(f"bad rate {info.samplerate}")
    x, sr = sf.read(path, frames=int(info.samplerate * MAX_SECONDS), always_2d=True, dtype="float64")
    x = x.mean(axis=1)
    if sr != SR:
        g = math.gcd(int(sr), SR)
        x = resample_poly(x, SR // g, int(sr) // g)
    return x


def guard_octaves(st, win=25, max_dev=7.0):
    """Semitone track (nan = unvoiced) with octave errors folded back or dropped.

    A voiced value further than max_dev semitones from the median of its voiced neighbours (±win voiced frames)
    is moved by ±12 if that brings it within range, else set to nan."""
    st = np.array(st, dtype=np.float64)
    idx = np.flatnonzero(np.isfinite(st))
    if len(idx) < 3:
        return st
    v = st[idx]
    gmed = float(np.median(v))
    out = v.copy()
    for j in range(len(v)):
        lo, hi = max(0, j - win), min(len(v), j + win + 1)
        med = float(np.median(v[lo:hi]))
        d = v[j] - med
        if abs(d) <= max_dev:
            continue
        for s in (-12.0, 12.0, -24.0, 24.0):
            if abs(d + s) <= max_dev:
                out[j] = v[j] + s
                break
        else:
            out[j] = np.nan
    out[np.abs(out - gmed) > 18] = np.nan
    st[idx] = out
    return st


def _runs(mask):
    """[(start, end_exclusive)] of True runs."""
    m = np.concatenate([[False], np.asarray(mask, bool), [False]])
    d = np.diff(m.astype(np.int8))
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)))


def _slope(t, y):
    if len(t) < 3 or float(np.ptp(t)) <= 0:
        return float("nan")
    return float(np.polyfit(t, y, 1)[0])


_PM = None


def _parselmouth():
    """praat-parselmouth if importable (also from LO_PROSODY_SITE, default the side folder of the work venv)."""
    global _PM
    if _PM is None:
        site = os.environ.get("LO_PROSODY_SITE", EXTRA_SITE)
        if site and os.path.isdir(site) and site not in sys.path:
            sys.path.append(site)          # appended: the venv's own numpy stays first
        try:
            import parselmouth  # noqa: WPS433
            _PM = parselmouth
        except ImportError:
            _PM = False
    return _PM


def f0_track(x, fmin, fmax, method=None):
    """(f0 Hz with nan, voicing strength 0..1) per 10 ms frame centred at i*10 ms.

    Praat's autocorrelation pitch (parselmouth) when available: pYIN's voicing decision proved far too strict on
    the 18.9 kHz XA recordings (it dropped clear voiced stretches, e.g. a question's final rise), which biased the
    recorded range and voicing down. pYIN is the fallback (method="pyin" forces it)."""
    n = 1 + len(x) // HOP
    pm = _parselmouth() if method != "pyin" else False
    if pm:
        snd = pm.Sound(np.asarray(x, dtype=np.float64), SR)
        p = snd.to_pitch_ac(time_step=HOP / SR, pitch_floor=fmin, pitch_ceiling=fmax)
        sel = p.selected_array
        f, s, ts = sel["frequency"], sel["strength"], p.xs()
        out, st = np.full(n, np.nan), np.zeros(n)
        if len(ts):
            # Praat's frames sit at k*10 ms + 5 ms: floor(t/10ms + 0.5) maps them one-to-one (np.round would
            # round half to even and pile two frames onto one)
            idx = np.clip(np.floor(ts * SR / HOP + 0.5 + 1e-6).astype(int), 0, n - 1)
            ok = f > 0
            out[idx[ok]] = f[ok]
            st[idx] = np.clip(s, 0, 1)
        return out, st
    import librosa  # noqa: WPS433

    f0, flag, prob = librosa.pyin(x, fmin=fmin, fmax=fmax, sr=SR, frame_length=FRAME, hop_length=HOP,
                                  fill_na=np.nan, center=True)
    f0 = np.where(flag, f0, np.nan)
    return f0[:n], np.nan_to_num(prob)[:n]


def analyse(x, fmin=60.0, fmax=650.0, morae=0):
    """Feature dict of one mono 16 kHz utterance (numpy array). Never raises on odd audio; returns {} if too short."""
    x = np.nan_to_num(np.asarray(x, dtype=np.float64))
    if len(x) < SR * 0.1:
        return {}
    dur = len(x) / SR
    f0, prob = f0_track(x, fmin, fmax)
    n = len(f0)
    # frame energy (25 ms window centred like pyin)
    pad = np.pad(x, (200, 200))
    rms = np.array([math.sqrt(float(np.mean(pad[i * HOP:i * HOP + 400] ** 2)) + 1e-12) for i in range(n)])
    db = 20 * np.log10(rms + 1e-10)
    top = float(np.percentile(db, 98))
    active = (db > top - 35) & (db > -65)
    if not active.any():
        return {"dur_s": rnd(dur)}
    first, last = int(np.flatnonzero(active)[0]), int(np.flatnonzero(active)[-1])
    span = slice(first, last + 1)
    speech_s = (last - first + 1) * HOP / SR
    # pauses: inactive runs >= PAUSE_MIN_S inside the speech span
    pauses = [(a, b) for a, b in _runs(~active[span]) if (b - a) * HOP / SR >= PAUSE_MIN_S]
    pause_s = sum((b - a) for a, b in pauses) * HOP / SR
    voiced = np.isfinite(f0) & active
    st = np.where(voiced, 12 * np.log2(np.where(voiced, f0, 100.0) / 100.0), np.nan)
    st = guard_octaves(st)
    voiced = np.isfinite(st)
    vst = st[voiced]
    t = np.arange(n) * HOP / SR
    r = {"dur_s": dur, "speech_s": speech_s, "lead_s": first * HOP / SR, "trail_s": (n - 1 - last) * HOP / SR,
         "pauses": len(pauses), "pause_s": pause_s,
         "pause_max_s": max(((b - a) * HOP / SR for a, b in pauses), default=0.0),
         "pause_ratio": pause_s / speech_s if speech_s > 0 else float("nan"),
         "voiced_ratio": float(voiced[span].sum()) / max(1, int(active[span].sum())),
         "voicing_prob": float(np.mean(prob[active])) if active.any() else float("nan")}
    adb = db[active]
    r.update({"rms_db": 10 * math.log10(float(np.mean(rms[active] ** 2)) + 1e-12), "peak_db": 20 * math.log10(float(np.max(np.abs(x))) + 1e-10),
              "dyn_db": float(np.percentile(adb, 90) - np.percentile(adb, 10)), "energy_sd_db": float(np.std(adb))})
    if morae > 0 and speech_s > 0:
        r["morae"] = morae
        r["mora_rate"] = morae / speech_s
        art = speech_s - pause_s
        r["artic_rate"] = morae / art if art > 0.05 else float("nan")
    if len(vst) >= 5:
        hz = 100 * 2 ** (vst / 12)
        p5, p10, p50, p90, p95 = np.percentile(vst, [5, 10, 50, 90, 95])
        r.update({"f0_med_hz": float(100 * 2 ** (p50 / 12)), "f0_mean_hz": float(np.mean(hz)),
                  "f0_p10_hz": float(100 * 2 ** (p10 / 12)), "f0_p90_hz": float(100 * 2 ** (p90 / 12)),
                  "f0_med_st": float(p50), "range_st": float(p90 - p10), "range_full_st": float(p95 - p5),
                  "f0_sd_st": float(np.std(vst)), "slope_st_s": _slope(t[voiced], vst)})
        # final contour: voiced frames in the last FINAL_S s before the last voiced frame
        vi = np.flatnonzero(voiced)
        tend = t[vi[-1]]
        fin = vi[t[vi] >= tend - FINAL_S]
        tail = fin[t[fin] >= tend - FINAL_TAIL_S]
        head = fin[t[fin] < tend - FINAL_TAIL_S]
        if len(tail) >= 3 and len(head) >= 3:
            fd = float(np.median(st[tail]) - np.median(st[head]))
            r["final_delta_st"] = fd
            r["final_dir"] = "rise" if fd >= DIR_ST else "fall" if fd <= -DIR_ST else "flat"
        r["final_slope_st_s"] = _slope(t[fin], st[fin])
        sm = np.convolve(np.nan_to_num(st, nan=np.nanmin(vst)), np.ones(5) / 5, mode="same")
        sm[~voiced] = -1e9
        r["peak_pos"] = (int(np.argmax(sm)) - first) / max(1, last - first)
        # frame-to-frame F0 change inside voiced runs (a coarse jitter / roughness hint, not true jitter)
        diffs = [np.abs(np.diff(st[a:b])) for a, b in _runs(voiced) if b - a >= 3]
        if diffs:
            r["f0_microvar_st"] = float(np.median(np.concatenate(diffs)))
    # spectrum of active frames
    try:
        import librosa  # noqa: WPS433
        S = np.abs(librosa.stft(x, n_fft=512, hop_length=HOP, center=True)) ** 2
        m = min(S.shape[1], n)
        A = S[:, :m][:, active[:m]]
        if A.shape[1] >= 3:
            fr = np.linspace(0, SR / 2, S.shape[0])
            ltas = A.mean(axis=1) + 1e-14
            r["centroid_hz"] = float(np.sum(fr * ltas) / np.sum(ltas))
            band = (fr >= 200) & (fr <= 6000)
            r["tilt_db_oct"] = float(np.polyfit(np.log2(fr[band]), 10 * np.log10(ltas[band]), 1)[0])
            hi_, lo_ = ltas[(fr >= 2000) & (fr <= 7500)].sum(), ltas[(fr >= 80) & (fr < 2000)].sum()
            r["bright_db"] = float(10 * math.log10(hi_ / lo_)) if lo_ > 0 and hi_ > 0 else float("nan")
            vm = voiced[:m][active[:m]]
            V = A[:, vm] if vm.sum() >= 3 else A
            gm = np.exp(np.mean(np.log(V + 1e-14), axis=0))
            r["flatness"] = float(np.mean(gm / (np.mean(V, axis=0) + 1e-14)))
    except Exception as e:  # noqa: BLE001  a spectral failure must not lose the pitch features
        warn(f"spectrum: {e}")
    return r


def measure(job):
    """Worker: job dict {id, wav, text, gender} -> row dict (always returns)."""
    out = dict(job)
    try:
        lo, hi = F0_RANGE.get(job.get("gender") or "?", F0_RANGE["?"])
        x = load(job["wav"])
        mor, how = count_morae(job.get("reading") or job.get("text") or "")
        f = analyse(x, lo, hi, mor)
        if how == "chars":
            f["morae_method"] = "chars"
        f["f0_method"] = "praat" if _parselmouth() else "pyin"
        out.update(f)
        if not f.get("speech_s"):
            out["exclude"] = (out.get("exclude") or "") + " silent"
    except Exception as e:  # noqa: BLE001  one bad clip is reported, not fatal
        out["exclude"] = (out.get("exclude") or "") + f" error:{type(e).__name__}"
        warn(f"{job.get('wav')}: {e}")
    return out


def run_jobs(jobs, cache_path, procs):
    """Measure jobs (cached by wav path+size+mtime in a JSON-lines file); returns rows in job order."""
    cache = {}
    if cache_path and os.path.isfile(cache_path):
        with io.open(cache_path, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    cache[r["_sig"]] = r
                except (ValueError, KeyError, TypeError):
                    continue

    def sig(j):
        try:
            st = os.stat(j["wav"])
            return (f"{j['wav']}|{st.st_size}|{int(st.st_mtime)}|{j.get('gender')}|{j.get('reading') or j.get('text')}"
                    f"|{'praat' if _parselmouth() else 'pyin'}")
        except OSError:
            return f"{j['wav']}|missing"

    todo = [j for j in jobs if sig(j) not in cache]
    print(json.dumps({"jobs": len(jobs), "todo": len(todo)}), file=sys.stderr, flush=True)
    if todo:
        if cache_path:
            os.makedirs(os.path.dirname(os.path.abspath(cache_path)), exist_ok=True)
        fh = io.open(cache_path, "a", encoding="utf-8", newline="\n") if cache_path else None
        try:
            if procs > 1:
                import multiprocessing as mp  # noqa: WPS433
                with mp.get_context("spawn").Pool(procs) as pool:
                    it = pool.imap(measure, todo, chunksize=8)
                    results = []
                    for k, r in enumerate(it, 1):
                        results.append(r)
                        if k % 200 == 0:
                            print(f"  {k}/{len(todo)}", file=sys.stderr, flush=True)
            else:
                results = [measure(j) for j in todo]
            for j, r in zip(todo, results):
                r["_sig"] = sig(j)
                cache[r["_sig"]] = r
                if fh:
                    fh.write(json.dumps({k: (rnd(v, 4) if isinstance(v, float) else v) for k, v in r.items()},
                                        ensure_ascii=False) + "\n")
        finally:
            if fh:
                fh.close()
    rows = []
    for j in jobs:
        r = dict(cache.get(sig(j), j))
        r.update({k: v for k, v in j.items()})   # job fields (labels, keys) win over the cached copy
        rows.append(r)
    return rows


def write_table(rows, out_dir, stem):
    os.makedirs(out_dir, exist_ok=True)
    cols = TXT_COLS + NUM_COLS
    with io.open(os.path.join(out_dir, stem + ".tsv"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\t".join(cols) + "\n")
        for r in rows:
            vals = []
            for c in cols:
                v = r.get(c)
                v = "" if v is None else (f"{v:.4g}" if isinstance(v, float) and math.isfinite(v) else "" if isinstance(v, float) else str(v))
                vals.append(v.replace("\t", " ").replace("\n", " "))
            f.write("\t".join(vals) + "\n")
    clean = [{k: (rnd(v, 4) if isinstance(v, float) else v) for k, v in r.items() if not k.startswith("_")} for r in rows]
    with io.open(os.path.join(out_dir, stem + ".json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"columns": cols, "rows": clean}, f, ensure_ascii=False, indent=0)


def read_table(out_dir, stem):
    p = os.path.join(out_dir, stem + ".json")
    try:
        with io.open(p, encoding="utf-8") as f:
            d = json.load(f)
        return [r for r in d.get("rows", []) if isinstance(r, dict)][:MAX_JOBS * 2]
    except (OSError, ValueError) as e:
        warn(f"{p}: {e}")
        return []


# ---------------------------------------------------------------------------------------------------- features
def gender_by_code(inv_path):
    out = {}
    try:
        with io.open(inv_path, encoding="utf-8") as f:
            inv = json.load(f)
        best = {}
        for c in inv.get("characters", []):
            for code, n in (c.get("codes") or {}).items():
                if isinstance(n, int) and n > best.get(code, 0) and c.get("gender_by_f0") in ("male", "female"):
                    best[code] = n
                    out[code] = c["gender_by_f0"]
    except (OSError, ValueError, AttributeError) as e:
        warn(f"{inv_path}: {e}")
    # by ear / by the cast table (median F0 of a few clips misjudges these)
    out.update({"YUJ": "male", "ADO": "female"})
    return out


def cmd_features(a):
    sys.path.insert(0, HERE)
    import lo_voices as LV  # noqa: WPS433

    d = LV.Data(a.root)
    clips = LV.clip_index(d)
    gender = gender_by_code(a.inventory)
    jobs = []
    for r in d.rows:
        person = [(n, s) for n, s in d.voices_of(r) if d.code_of(n)]
        if not person:
            continue
        code = d.code_of(person[0][0])
        if a.codes and code not in a.codes:
            continue
        ex = []
        if len(person) != 1:
            ex.append("several_clips")
        stem = person[0][1]
        c = clips.get(stem) or {}
        path = c.get("path")
        if not path:
            continue
        if stem.upper() in d.multi:
            ex.append("multi_utterance")
        if len(c.get("texts", ())) > 1:
            ex.append("clip_shared")
        text = r.get("台詞", "").strip()
        jobs.append({"id": f"lo-{r.get('シーン名', '')}-{r.get('番地', '')}", "key": f"lo-{r.get('シーン名', '')}-{r.get('番地', '')}",
                     "no": r.get("通し番号", ""), "scene": r.get("場面", ""), "addr": r.get("番地", ""), "code": code,
                     "character": d.character_of(r), "speaker_name": d.speaker_of(r), "label": "recorded",
                     "text": text, "text_type": text_type(text), "wav": path, "gender": gender.get(code, "?"),
                     "exclude": " ".join(ex)})
    jobs = jobs[:MAX_JOBS]
    rows = run_jobs(jobs, os.path.join(a.tmp, "cache_recorded.jsonl"), max(1, min(6, a.jobs)))
    for r in rows:
        r["use"] = 0 if (r.get("exclude") or "").strip() or not finite(r.get("f0_med_st")) else 1
    write_table(rows, a.out, "features")
    n_use = sum(r["use"] for r in rows)
    print(json.dumps({"rows": len(rows), "use": n_use, "out": os.path.join(a.out, "features.tsv")}))
    return 0


def cmd_synth(a):
    jobs = []
    gender = {"kyoko": "female", "narrator": "female", "snake": "male", "kenjo": "male"}
    if a.list:
        with io.open(a.list, encoding="utf-8") as f:
            items = json.load(f)
        for it in items[:MAX_JOBS] if isinstance(items, list) else []:
            if isinstance(it, dict) and isinstance(it.get("wav"), str) and os.path.isfile(it["wav"]):
                j = {"id": str(it.get("id", it["wav"])), "key": str(it.get("id", it["wav"])), "label": a.label,
                     "code": str(it.get("code", "")), "text": str(it.get("text", "")), "wav": it["wav"],
                     "gender": str(it.get("gender", "?")), "speaker_name": str(it.get("speaker", ""))}
                j["text_type"] = text_type(j["text"])
                if it.get("emotion"):
                    j["emotion"] = str(it["emotion"])
                jobs.append(j)
    else:
        with io.open(a.script, encoding="utf-8") as f:
            s = json.load(f)
        with io.open(os.path.join(a.tts, "manifest.json"), encoding="utf-8") as f:
            man = json.load(f).get("lines", {})
        for sc in s.get("scenes", []) if isinstance(s.get("scenes"), list) else []:
            for ln in sc.get("lines", []) if isinstance(sc, dict) else []:
                if not isinstance(ln, dict) or ln.get("speaker") not in a.speakers or ln.get("voiceFile"):
                    continue
                m = man.get(ln.get("id"))
                if not isinstance(m, dict):
                    continue
                wav = os.path.join(a.tts, str(m.get("file", "")))
                if not os.path.isfile(wav):
                    continue
                text = str(ln.get("text", ""))
                jobs.append({"id": ln["id"], "key": ln["id"], "label": a.label, "code": a.code,
                             "speaker_name": ln["speaker"], "text": text, "reading": ln.get("reading") or "",
                             "text_type": text_type(text), "wav": wav, "gender": gender.get(ln["speaker"], "?"),
                             "emotion": str(ln.get("instruct") or "")})
    rows = run_jobs(jobs, os.path.join(a.tmp, f"cache_synth_{a.label}.jsonl"), max(1, min(6, a.jobs)))
    for r in rows:
        r["use"] = 0 if (r.get("exclude") or "").strip() or not finite(r.get("f0_med_st")) else 1
    write_table(rows, a.out, f"synth_{a.label}")
    print(json.dumps({"label": a.label, "rows": len(rows), "use": sum(r["use"] for r in rows)}))
    return 0


# ---------------------------------------------------------------------------------------------------- cluster
def zstats(rows, cols):
    st = {}
    for c in cols:
        v = np.array([r[c] for r in rows if finite(r.get(c))], dtype=np.float64)
        if len(v) >= 3:
            st[c] = (float(np.mean(v)), float(np.std(v)) or 1.0, float(np.median(v)))
    return st


def zvec(r, st, cols):
    return np.array([((r[c] - st[c][0]) / st[c][1]) if finite(r.get(c)) and c in st else 0.0 for c in cols])


def describe(center, cols, k=3):
    order = sorted(range(len(cols)), key=lambda i: -abs(center[i]))
    out = []
    for i in order[:k]:
        if abs(center[i]) < 0.35:
            break
        w = WORDS.get(cols[i], (cols[i] + "+", cols[i] + "-"))
        out.append(f"{w[0] if center[i] > 0 else w[1]}({center[i]:+.1f}σ)")
    return "、".join(out) or "平均的(どの特徴も ±0.35σ 以内)"


def file_url(p: str) -> str:
    return "file:///" + urllib.parse.quote(os.path.abspath(p).replace("\\", "/"), safe="/:")


def cmd_cluster(a):
    from sklearn.cluster import KMeans  # noqa: WPS433
    from sklearn.metrics import silhouette_score  # noqa: WPS433

    rows = read_table(a.out, "features")
    res = {"note": "話者ごとの z 値(平均0・標準偏差1)で k-means。特徴: " + ", ".join(PROS), "speakers": {}}
    # z-scores per code for every code (written back as z_* columns for the other worker)
    by_code = {}
    for r in rows:
        if r.get("use") == 1:
            by_code.setdefault(r.get("code"), []).append(r)
    zcols = PROS + ["artic_rate", "bright_db", "speech_s"]
    for code, rs in by_code.items():
        st = zstats(rs, zcols)
        for r in rs:
            for c in zcols:
                if c in st and finite(r.get(c)):
                    r["z_" + c] = round((r[c] - st[c][0]) / st[c][1], 3)
    with io.open(os.path.join(a.out, "features_z.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"note": "use=1 の行だけ。z_* は声の略号ごとの z 値", "rows": [
            {k: v for k, v in r.items() if k in ("key", "no", "code", "text", "text_type", "wav") or k.startswith("z_")}
            for rs in by_code.values() for r in rs]}, f, ensure_ascii=False, indent=0)
    for code in a.codes:
        rs = [r for r in by_code.get(code, []) if finite(r.get("final_delta_st")) and finite(r.get("mora_rate"))]
        if len(rs) < 20:
            warn(f"{code}: only {len(rs)} usable lines")
            continue
        st = zstats(rs, PROS)
        X = np.array([zvec(r, st, PROS) for r in rs])
        X = np.clip(X, -3, 3)
        best = None
        scores = {}
        for k in range(a.kmin, a.kmax + 1):
            km = KMeans(n_clusters=k, n_init=30, random_state=0).fit(X)
            s = float(silhouette_score(X, km.labels_))
            scores[k] = round(s, 3)
            if best is None or s > best[0] + 0.005:
                best = (s, k, km)
        _, k, km = best
        if a.k:
            k = a.k
            km = KMeans(n_clusters=k, n_init=30, random_state=0).fit(X)
        clusters = []
        order = np.argsort([-np.sum(km.labels_ == i) for i in range(k)])
        for rank, ci in enumerate(order, 1):
            mem = [i for i in range(len(rs)) if km.labels_[i] == ci]
            cen = km.cluster_centers_[ci]
            dist = sorted(mem, key=lambda i: float(np.sum((X[i] - cen) ** 2)))
            tt = {}
            for i in mem:
                tt[rs[i]["text_type"]] = tt.get(rs[i]["text_type"], 0) + 1
            raw = {c: rnd(float(np.median([rs[i][c] for i in mem if finite(rs[i].get(c))] or [float("nan")])), 2)
                   for c in PROS + ["f0_med_hz", "speech_s", "artic_rate"]}
            clusters.append({"id": f"{code}-c{rank}", "n": len(mem), "profile": describe(cen, PROS),
                             "center_z": {c: round(float(v), 2) for c, v in zip(PROS, cen)}, "median": raw,
                             "text_types": tt,
                             "examples": [{"key": rs[i]["key"], "no": rs[i].get("no"), "text": rs[i]["text"],
                                           "dur_s": rnd(rs[i].get("dur_s"), 2), "wav": rs[i]["wav"]} for i in dist[:3]],
                             "members": [{"key": rs[i]["key"], "no": rs[i].get("no"), "text": rs[i]["text"],
                                          "text_type": rs[i]["text_type"], "dur_s": rnd(rs[i].get("dur_s"), 2),
                                          "wav": rs[i]["wav"], "d": round(float(np.sqrt(np.sum((X[i] - cen) ** 2))), 2),
                                          **{c: rnd(rs[i].get(c), 2) for c in PROS + ["f0_med_hz"]}} for i in dist]})
        res["speakers"][code] = {"n": len(rs), "k": k, "silhouette": scores, "stats": {c: [round(v, 3) for v in s] for c, s in st.items()},
                                 "clusters": clusters}
    with io.open(os.path.join(a.out, "clusters.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    write_cluster_html(res, os.path.join(a.out, "clusters.html"))
    for code, sp in res["speakers"].items():
        print(code, sp["k"], sp["silhouette"], [(c["id"], c["n"], c["profile"]) for c in sp["clusters"]])
    return 0


TT_JA = {"question": "問い(？)", "exclaim": "！", "surprise": "！？", "trailing": "……で終わる", "statement": "言い切り", "other": "その他"}
NAME = {"KYO": "杏子", "KEN": "見城(スネーク)"}


def write_cluster_html(res, path):
    e = html.escape
    L = ["<!doctype html><html lang='ja'><meta charset='utf-8'><title>韻律クラスタ</title>",
         "<style>body{font-family:'Yu Gothic UI',sans-serif;max-width:1100px;margin:16px auto;padding:0 16px;background:#fafafa;color:#222}"
         "table{border-collapse:collapse;margin:8px 0}td,th{border:1px solid #ccc;padding:3px 6px;font-size:13px;vertical-align:top}"
         "th{background:#eee}audio{height:28px;width:220px}.c{background:#fff;border:1px solid #ddd;padding:8px 12px;margin:14px 0;border-radius:6px}"
         "h3{margin:4px 0}.p{color:#035;font-weight:bold}.n{text-align:right}details{margin:6px 0}</style>",
         "<h1>韻律クラスタ(録音の聞き比べ)</h1>",
         "<p>話者ごとに z 値(その人の平均からの差 ÷ 標準偏差)にしてから k-means で分けました。「高めの声 +1σ」は"
         "<b>その人にしては</b>高い、という意味です。名前は聞いて付けてください。特徴: " + e(", ".join(JA_COL.get(c, c) for c in PROS)) +
         "。複数の発話を含むチャンネル・複数の台詞が共有するクリップは除いています。</p>"]
    for code, sp in res.get("speakers", {}).items():
        L.append(f"<h2>{e(NAME.get(code, code))}({e(code)}、{sp['n']} 本、k={sp['k']})</h2>")
        L.append("<p>シルエット係数(1に近いほどはっきり分かれる): " + e(json.dumps(sp["silhouette"])) + "</p>")
        types = sorted({t for c in sp["clusters"] for t in c["text_types"]})
        L.append("<table><tr><th>クラスタ</th><th>本数</th><th>特徴</th>" + "".join(f"<th>{e(TT_JA.get(t, t))}</th>" for t in types) + "</tr>")
        for c in sp["clusters"]:
            L.append(f"<tr><td><a href='#{e(c['id'])}'>{e(c['id'])}</a></td><td class=n>{c['n']}</td><td class=p>{e(c['profile'])}</td>" +
                     "".join(f"<td class=n>{c['text_types'].get(t, 0)}</td>" for t in types) + "</tr>")
        L.append("</table>")
        for c in sp["clusters"]:
            L.append(f"<div class=c id='{e(c['id'])}'><h3>{e(c['id'])}({c['n']} 本): <span class=p>{e(c['profile'])}</span></h3>")
            L.append("<p>中央値: " + e("、".join(f"{JA_COL.get(k, k)} {v}" for k, v in c["median"].items() if v is not None)) + "</p>")
            L.append("<b>代表 3 本(中心に近い順)</b><table><tr><th>音</th><th>行</th><th>台詞</th><th>秒</th></tr>")
            for x in c["examples"]:
                L.append(f"<tr><td><audio controls preload=none src='{e(file_url(x['wav']))}'></audio></td><td>{e(x['key'])}<br>#{e(str(x['no']))}</td>"
                         f"<td>{e(x['text'])}</td><td class=n>{x['dur_s']}</td></tr>")
            L.append("</table><details><summary>全員(中心からの距離順)</summary><table><tr><th>音</th><th>台詞</th><th>型</th><th>秒</th>"
                     "<th>Hz</th><th>幅</th><th>語尾</th><th>話速</th><th>強弱</th><th>距離</th></tr>")
            for x in c["members"]:
                L.append(f"<tr><td><audio controls preload=none src='{e(file_url(x['wav']))}'></audio></td><td>{e(x['text'])}<br><small>{e(x['key'])}</small></td>"
                         f"<td>{e(TT_JA.get(x['text_type'], x['text_type']))}</td><td class=n>{x['dur_s']}</td><td class=n>{x.get('f0_med_hz')}</td>"
                         f"<td class=n>{x.get('range_st')}</td><td class=n>{x.get('final_delta_st')}</td><td class=n>{x.get('mora_rate')}</td>"
                         f"<td class=n>{x.get('dyn_db')}</td><td class=n>{x['d']}</td></tr>")
            L.append("</table></details></div>")
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L) + "\n")


# ---------------------------------------------------------------------------------------------------- diagnose
def q(vals, p):
    v = [x for x in vals if finite(x)]
    return float(np.percentile(v, p)) if v else float("nan")


def summary(rows, cols):
    out = {"n": len(rows)}
    for c in cols:
        v = [r.get(c) for r in rows]
        out[c] = [rnd(q(v, 25), 2), rnd(q(v, 50), 2), rnd(q(v, 75), 2)]
    return out


def dir_share(rows, tt):
    rs = [r for r in rows if r.get("text_type") in tt and r.get("final_dir")]
    if not rs:
        return {"n": 0}
    n = len(rs)
    return {"n": n, **{d: round(sum(r["final_dir"] == d for r in rs) / n, 2) for d in ("rise", "flat", "fall")},
            "delta_med": rnd(q([r.get("final_delta_st") for r in rs], 50), 2)}


def cmd_diagnose(a):
    rec = [r for r in read_table(a.out, "features") if r.get("use") == 1 and r.get("code") == a.code]
    groups = {"recorded": rec}
    for lab in a.synth:
        groups[lab] = [r for r in read_table(a.out, f"synth_{lab}") if r.get("use") == 1]
    cols = ["f0_med_hz", "f0_med_st", "range_st", "range_full_st", "f0_sd_st", "slope_st_s", "final_delta_st", "mora_rate",
            "artic_rate", "dyn_db", "energy_sd_db", "voiced_ratio", "pause_ratio", "tilt_db_oct", "bright_db", "speech_s"]
    res = {"code": a.code, "summary": {}, "final": {}, "by_type": {}}
    for g, rs in groups.items():
        res["summary"][g] = summary(rs, cols)
        res["final"][g] = {"question": dir_share(rs, ("question",)), "exclaim": dir_share(rs, ("exclaim", "surprise")),
                           "statement": dir_share(rs, ("statement",)), "trailing": dir_share(rs, ("trailing",))}
        res["by_type"][g] = {t: summary([r for r in rs if r.get("text_type") == t], ["range_st", "dyn_db", "mora_rate", "f0_med_hz"])
                             for t in ("statement", "question", "exclaim", "trailing")}
    # nearest recorded line of the same text type, in recorded-standardised units
    st = zstats(rec, DIST)

    def nn(r, pool, skip=None):
        v = zvec(r, st, DIST)
        best = (float("inf"), None)
        for p in pool:
            if p is skip:
                continue
            d = float(np.sqrt(np.mean((zvec(p, st, DIST) - v) ** 2)))
            if d < best[0]:
                best = (d, p)
        return best

    def pool_of(r):
        p = [x for x in rec if x.get("text_type") == r.get("text_type")]
        return p if len(p) >= 5 else rec

    res["nearest"] = {}
    base = [nn(r, pool_of(r), skip=r)[0] for r in rec]
    res["nearest"]["recorded_loo"] = {"median": rnd(q(base, 50), 3), "p90": rnd(q(base, 90), 3)}
    thr = q(base, 90)
    for lab in a.synth:
        ds, far, signed = [], [], {c: [] for c in DIST}
        for r in groups[lab]:
            d, p = nn(r, pool_of(r))
            ds.append(d)
            if d > thr:
                far.append({"key": r["key"], "text": r["text"], "d": round(d, 2), "nearest": p["key"] if p else None})
            for c in DIST:
                if finite(r.get(c)) and c in st:
                    signed[c].append((r[c] - st[c][2]) / st[c][1])   # vs the recorded median, in recorded sd
        res["nearest"][lab] = {"median": rnd(q(ds, 50), 3), "p90": rnd(q(ds, 90), 3),
                               "share_beyond_recorded_p90": round(len(far) / max(1, len(ds)), 2),
                               "signed_z_median": {c: rnd(q(v, 50), 2) for c, v in signed.items()}, "far": far[:15]}
    # same text: synthesized lines whose key is a recorded line (lines re-synthesized for the comparison)
    ir = {r["key"]: r for r in rec}
    res["same_text"] = {}
    for lab in a.synth:
        pairs = [(ir[r["key"]], r) for r in groups[lab] if r["key"] in ir]
        if not pairs:
            continue
        cols_ = ["f0_med_hz", "range_st", "f0_sd_st", "final_delta_st", "mora_rate", "artic_rate", "dyn_db", "voiced_ratio", "pause_ratio"]
        lines = []
        for x, y in pairs:
            d = float(np.sqrt(np.mean((zvec(y, st, DIST) - zvec(x, st, DIST)) ** 2)))
            lines.append({"key": x["key"], "text": x["text"], "type": x.get("text_type"), "d": round(d, 2),
                          "final": [x.get("final_dir"), y.get("final_dir")],
                          **{c: [rnd(x.get(c), 2), rnd(y.get(c), 2)] for c in ("range_st", "final_delta_st", "mora_rate", "f0_med_hz")}})
        res["same_text"][lab] = {"n": len(pairs),
                                 "diff_median": {c: rnd(q([y[c] - x[c] for x, y in pairs if finite(x.get(c)) and finite(y.get(c))], 50), 2) for c in cols_},
                                 "final_dir_agree": round(sum(x.get("final_dir") == y.get("final_dir") for x, y in pairs) / len(pairs), 2),
                                 "d_median": rnd(q([l["d"] for l in lines], 50), 2), "lines": lines}
    # paired: same line, two synth runs
    if len(a.synth) >= 2:
        A, B = a.synth[0], a.synth[1]
        ia = {r["key"]: r for r in groups[A]}
        pairs = [(ia[r["key"]], r) for r in groups[B] if r["key"] in ia]
        pr = {"n": len(pairs), "labelled": 0, "diff_median": {}, "labelled_diff_median": {}}
        lab_pairs = [(x, y) for x, y in pairs if (y.get("emotion") or x.get("emotion"))]
        pr["labelled"] = len(lab_pairs)
        for c in ["range_st", "f0_sd_st", "f0_med_hz", "dyn_db", "mora_rate", "final_delta_st", "voiced_ratio"]:
            pr["diff_median"][c] = rnd(q([y[c] - x[c] for x, y in pairs if finite(x.get(c)) and finite(y.get(c))], 50), 2)
            pr["labelled_diff_median"][c] = rnd(q([y[c] - x[c] for x, y in lab_pairs if finite(x.get(c)) and finite(y.get(c))], 50), 2)
        by_emo = {}
        for x, y in lab_pairs:
            e = (y.get("emotion") or "").split("（")[0]
            by_emo.setdefault(e, []).append((x, y))
        pr["by_emotion"] = {e: {"n": len(v), **{c: rnd(q([y[c] - x[c] for x, y in v if finite(x.get(c)) and finite(y.get(c))], 50), 2)
                                                  for c in ("range_st", "f0_med_hz", "dyn_db", "mora_rate")}} for e, v in by_emo.items()}
        res["paired"] = {"a": A, "b": B, **pr}
    with io.open(os.path.join(a.out, f"diagnosis_{a.code}.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    write_numbers_md(res, os.path.join(a.out, f"diagnosis_numbers_{a.code}.md"))
    print(json.dumps({g: {c: res["summary"][g][c] for c in ("f0_med_hz", "range_st", "mora_rate", "dyn_db")} for g in groups}, ensure_ascii=False))
    return 0


def write_numbers_md(res, path):
    g = list(res["summary"])
    L = [f"# 数値(自動生成、{res['code']})", "", "四分位 [p25, 中央値, p75]。", "",
         "| 特徴 | " + " | ".join(f"{x}(n={res['summary'][x]['n']})" for x in g) + " |", "|---|" + "---|" * len(g)]
    for c in res["summary"][g[0]]:
        if c == "n":
            continue
        L.append(f"| {JA_COL.get(c, c)} | " + " | ".join(str(res["summary"][x][c]) for x in g) + " |")
    L += ["", "## 語尾の向き(最後 0.35 秒、±1.5 半音)", "", "| 群 | 文の型 | n | 上がる | 平ら | 下がる | 中央値(半音) |", "|---|---|---:|---:|---:|---:|---:|"]
    for x in g:
        for t, d in res["final"][x].items():
            if d.get("n"):
                L.append(f"| {x} | {TT_JA.get(t, t)} | {d['n']} | {d['rise']} | {d['flat']} | {d['fall']} | {d['delta_med']} |")
    L += ["", "## 同じ型のいちばん近い録音までの距離(録音の標準偏差単位の RMS)", "", "```", json.dumps(res["nearest"], ensure_ascii=False, indent=1), "```"]
    if "paired" in res:
        L += ["", "## 同じ行の合成2通り(b − a)", "", "```", json.dumps(res["paired"], ensure_ascii=False, indent=1), "```"]
    for lab, s in res.get("same_text", {}).items():
        L += ["", f"## 同じ文: 録音と合成 {lab}(合成 − 録音、n={s['n']})", "",
              f"差の中央値: {json.dumps(s['diff_median'], ensure_ascii=False)}。語尾の向きの一致 {s['final_dir_agree']}、距離の中央値 {s['d_median']}", "",
              "| 行 | 型 | 距離 | 語尾(録音/合成) | 幅 st | 語尾 st | 話速 | Hz | 台詞 |", "|---|---|---:|---|---|---|---|---|---|"]
        for l in s["lines"]:
            L.append(f"| {l['key']} | {TT_JA.get(l['type'], l['type'])} | {l['d']} | {l['final'][0]}/{l['final'][1]} | {l['range_st']} | "
                     f"{l['final_delta_st']} | {l['mora_rate']} | {l['f0_med_hz']} | {l['text']} |")
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L) + "\n")


# ---------------------------------------------------------------------------------------------------- accent
LAB_RE = re.compile(r"-([^+]+)\+.*?/A:([\-\dxX]+)\+(\d+|xx)\+(\d+|xx)/.*?/F:(\d+|xx)_(\d+|xx)#\d+_\d+@(\d+|xx)_\d+\|.*?/I:\d+-\d+@(\d+|xx)\+")


def accent_phrases(text):
    """[{"moras": n, "type": t, "phonemes": [(phoneme, mora_index)]}] from OpenJTalk full-context labels."""
    import pyopenjtalk  # noqa: WPS433

    t = re.sub(r"[「」『』（）()]", "", plain(text))
    labs = pyopenjtalk.extract_fullcontext(t)
    aps, cur, key = [], None, None
    for lab in labs:
        m = LAB_RE.search(lab)
        if not m:
            continue
        ph, a1, a2, a3, f1, f2, f5, i3 = m.groups()
        if ph in ("sil", "pau") or "xx" in (a2, f1, f2, f5, i3):
            continue
        k = (i3, f5)
        if k != key:
            cur = {"moras": int(f1), "type": int(f2), "phonemes": []}
            aps.append(cur)
            key = k
        cur["phonemes"].append((ph, int(a2)))
    return aps


def ctc_align(logp, targets, blank=0):
    """Viterbi CTC forced alignment. logp [T, V] log-probs, targets list of ids -> [(start, end_excl)] per target."""
    T, S = logp.shape[0], 2 * len(targets) + 1
    if not targets or T < len(targets):
        return []
    ext = [blank if i % 2 == 0 else targets[i // 2] for i in range(S)]
    NEG = -1e30
    dp = np.full((T, S), NEG)
    bp = np.zeros((T, S), dtype=np.int8)
    dp[0, 0] = logp[0, ext[0]]
    dp[0, 1] = logp[0, ext[1]]
    for t in range(1, T):
        for s in range(S):
            cands = [dp[t - 1, s]]
            if s >= 1:
                cands.append(dp[t - 1, s - 1])
            if s >= 2 and ext[s] != blank and ext[s] != ext[s - 2]:
                cands.append(dp[t - 1, s - 2])
            j = int(np.argmax(cands))
            dp[t, s] = cands[j] + logp[t, ext[s]]
            bp[t, s] = j
    s = S - 1 if dp[T - 1, S - 1] >= dp[T - 1, S - 2] else S - 2
    path = [0] * T
    for t in range(T - 1, -1, -1):
        path[t] = s
        s -= int(bp[t, s])
    spans = [[None, None] for _ in targets]
    for t, s in enumerate(path):
        if s % 2 == 1:
            i = s // 2
            if spans[i][0] is None:
                spans[i][0] = t
            spans[i][1] = t + 1
    # blank frames before a target's first frame are left unassigned; fill gaps forward
    prev = 0
    for sp in spans:
        if sp[0] is None:
            sp[0], sp[1] = prev, prev + 1
        prev = sp[1]
    return [tuple(sp) for sp in spans]


def detect_nucleus(mora_st, thr=1.5):
    """Largest fall between successive moras (1-based index of the mora before it) if > thr semitones, else 0."""
    best, at = 0.0, 0
    for m in range(len(mora_st) - 1):
        a, b = mora_st[m], mora_st[m + 1]
        if finite(a) and finite(b) and a - b > best:
            best, at = a - b, m + 1
    return (at if best >= thr else 0), best


def cmd_accent(a):
    import torch  # noqa: WPS433
    from transformers import AutoModelForCTC, AutoProcessor  # noqa: WPS433

    torch.set_num_threads(max(1, min(6, a.threads)))
    proc = AutoProcessor.from_pretrained(a.ctc)
    model = AutoModelForCTC.from_pretrained(a.ctc).to("cpu").eval()
    vocab = proc.tokenizer.get_vocab()
    blank = proc.tokenizer.pad_token_id or 0
    sets = {}
    if a.same:
        # same texts: the recorded lines that were re-synthesized (keys present in every synth set)
        keys = None
        for lab in a.synth:
            ks = {r["key"] for r in read_table(a.out, f"synth_{lab}") if r.get("use") == 1}
            keys = ks if keys is None else keys & ks
        keys = keys or set()
        allrec = [r for r in read_table(a.out, "features") if r.get("use") == 1 and r.get("key") in keys]
        sets["recorded"] = sorted(allrec, key=lambda r: r["key"])
        for lab in a.synth:
            idx = {r["key"]: r for r in read_table(a.out, f"synth_{lab}") if r.get("use") == 1}
            sets[lab] = [idx[r["key"]] for r in sets["recorded"]]
        return accent_run(a, sets, proc, model, vocab, blank, torch, suffix="_same")
    rec = [r for r in read_table(a.out, "features") if r.get("use") == 1 and r.get("code") == a.code
           and r.get("text_type") == "statement" and 2.0 <= (r.get("speech_s") or 0) <= 7.0]
    rec.sort(key=lambda r: r.get("key"))
    step = max(1, len(rec) // a.n)
    sets["recorded"] = rec[::step][:a.n]
    first = None
    for lab in a.synth:
        rs = [r for r in read_table(a.out, f"synth_{lab}") if r.get("use") == 1 and r.get("text_type") == "statement"
              and 2.0 <= (r.get("speech_s") or 0) <= 9.0]
        rs.sort(key=lambda r: r.get("key"))
        if first is None:
            st_ = max(1, len(rs) // a.n)
            first = [r["key"] for r in rs[::st_][:a.n]]
        idx = {r["key"]: r for r in rs}
        sets[lab] = [idx[k] for k in first if k in idx]
    return accent_run(a, sets, proc, model, vocab, blank, torch)


def accent_run(a, sets, proc, model, vocab, blank, torch, suffix=""):
    out = {"note": "OpenJTalk のアクセント型と、CTC で揃えたモーラごとの F0 の最大の下がり目の比較。", "sets": {}, "lines": []}
    for name, rs in sets.items():
        stats = {"phrases": 0, "exact": 0, "near": 0, "typed": 0, "typed_exact": 0, "flat": 0, "flat_ok": 0, "drop_at_nucleus": []}
        for r in rs:
            try:
                aps = accent_phrases(r.get("reading") or r["text"])
                phs = [p for ap in aps for p, _ in ap["phonemes"]]
                ids = [vocab.get(p) for p in phs]
                if not phs or any(i is None for i in ids):
                    continue
                x = load(r["wav"])
                sil = np.zeros(6400)
                xin = np.concatenate([sil, x, sil])
                iv = proc(xin, sampling_rate=SR, return_tensors="pt").input_values
                with torch.no_grad():
                    logp = torch.log_softmax(model(iv).logits[0], dim=-1).numpy()
                spans = ctc_align(logp, ids, blank)
                if not spans:
                    continue
                fps = logp.shape[0] / (len(xin) / SR)
                lo, hi = F0_RANGE.get(r.get("gender") or ("female" if a.code == "KYO" else "male"), F0_RANGE["?"])
                f0, _ = f0_track(xin, lo, hi)
                st = guard_octaves(np.where(np.isfinite(f0), 12 * np.log2(np.nan_to_num(f0, nan=100.0) / 100.0), np.nan))
                k = 0
                line = {"set": name, "key": r["key"], "text": r["text"], "phrases": []}
                for ap in aps:
                    mor = {}
                    for p, mi in ap["phonemes"]:
                        s0, s1 = spans[k]
                        k += 1
                        t0, t1 = s0 / fps, s1 / fps
                        mor.setdefault(mi, [t0, t1])
                        mor[mi][1] = t1
                    mst = []
                    for mi in range(1, ap["moras"] + 1):
                        if mi not in mor:
                            mst.append(float("nan"))
                            continue
                        f0a, f0b = int(mor[mi][0] * SR / HOP), int(math.ceil(mor[mi][1] * SR / HOP))
                        seg = st[f0a:max(f0a + 1, f0b)]
                        seg = seg[np.isfinite(seg)]
                        mst.append(float(np.median(seg)) if len(seg) else float("nan"))
                    have = sum(finite(v) for v in mst)
                    # OpenJTalk labels write heiban (type 0) as f2 == f1, like odaka: both have no fall inside the
                    # phrase, so both are "expected flat" here
                    exp = 0 if ap["type"] >= ap["moras"] else ap["type"]
                    if ap["moras"] < 2 or have < 0.7 * ap["moras"]:
                        continue          # too short / mostly unvoiced
                    det, drop = detect_nucleus(mst)
                    stats["phrases"] += 1
                    stats["exact"] += det == exp
                    stats["near"] += abs(det - exp) <= 1 and (det == 0) == (exp == 0)
                    if exp == 0:
                        stats["flat"] += 1
                        stats["flat_ok"] += det == 0
                    else:
                        stats["typed"] += 1
                        stats["typed_exact"] += det == exp
                        a_, b_ = mst[exp - 1], mst[exp]
                        if finite(a_) and finite(b_):
                            stats["drop_at_nucleus"].append(a_ - b_)
                    line["phrases"].append({"moras": ap["moras"], "type": exp, "detected": det, "max_drop": round(drop, 2),
                                            "mora_st": [rnd(v, 1) for v in mst]})
                out["lines"].append(line)
            except Exception as e:  # noqa: BLE001  one bad line is reported, not fatal
                warn(f"accent {r.get('key')}: {type(e).__name__}: {e}")
        d = stats.pop("drop_at_nucleus")
        n = max(1, stats["phrases"])
        stats.update({"lines": len(rs), "exact_rate": round(stats["exact"] / n, 2), "near_rate": round(stats["near"] / n, 2),
                      "typed_exact_rate": round(stats["typed_exact"] / max(1, stats["typed"]), 2),
                      "flat_ok_rate": round(stats["flat_ok"] / max(1, stats["flat"]), 2),
                      "drop_at_nucleus_median_st": rnd(q(d, 50), 2)})
        out["sets"][name] = stats
        print(name, json.dumps(stats, ensure_ascii=False), flush=True)
    with io.open(os.path.join(a.out, f"accent_{a.code}{suffix}.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return 0


# ---------------------------------------------------------------------------------------------------- main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("features", "synth", "cluster", "diagnose", "accent"):
        p = sub.add_parser(name)
        p.add_argument("--out", default=DEFAULT_OUT)
        p.add_argument("--tmp", default=DEFAULT_TMP)
        p.add_argument("--jobs", type=int, default=4)
        if name == "features":
            p.add_argument("--root", default="G:/PS_EVE_LostOne解析データ")
            p.add_argument("--inventory", default="E:/filmcraft_JPN/lostone_out/voices/inventory.json")
            p.add_argument("--codes", default="")
        if name == "synth":
            p.add_argument("--script")
            p.add_argument("--tts")
            p.add_argument("--list")
            p.add_argument("--label", required=True)
            p.add_argument("--speakers", default="kyoko")
            p.add_argument("--code", default="KYO")
        if name == "cluster":
            p.add_argument("--codes", default="KYO,KEN")
            p.add_argument("--kmin", type=int, default=4)
            p.add_argument("--kmax", type=int, default=7)
            p.add_argument("--k", type=int, default=0)
        if name in ("diagnose", "accent"):
            p.add_argument("--code", default="KYO")
            p.add_argument("--synth", default="single,emotion")
        if name == "accent":
            p.add_argument("--n", type=int, default=20)
            p.add_argument("--ctc", default=DEFAULT_CTC)
            p.add_argument("--threads", type=int, default=4)
            p.add_argument("--same", action="store_true", help="compare the same texts (re-synthesized recorded lines)")
    a = ap.parse_args(argv)
    if inside_repo(a.out):
        print("--out must be outside the repository (it holds the game's text)", file=sys.stderr)
        return 2
    os.makedirs(a.out, exist_ok=True)
    if hasattr(a, "codes"):
        a.codes = [c.strip().upper() for c in a.codes.split(",") if c.strip()]
    if hasattr(a, "speakers"):
        a.speakers = {s.strip() for s in a.speakers.split(",") if s.strip()}
    if hasattr(a, "synth"):
        a.synth = [s.strip() for s in a.synth.split(",") if s.strip()]
    if a.cmd == "synth" and not (a.list or (a.script and a.tts)):
        print("--list or --script with --tts is needed", file=sys.stderr)
        return 2
    return {"features": cmd_features, "synth": cmd_synth, "cluster": cmd_cluster, "diagnose": cmd_diagnose,
            "accent": cmd_accent}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
