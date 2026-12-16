#!/usr/bin/env python3
"""Speaker similarity of synthesized voices against the real recordings of one character (TFA).

External test tool only (run with the Seed-VC venv python, which has torch, torchaudio, librosa, transformers).
It answers one narrow question: how close is the VOICE QUALITY (speaker embedding) of a synthesized set to the real
recordings of 小次郎, compared with real other speakers. It does NOT measure intonation or emotion.

Models: CAM++ (3D-Speaker, Apache-2.0; the weights Seed-VC already downloaded) and WavLM-base-plus-sv (MIT, optional
download). Embeddings are cosine-compared. Runs on the CPU (no GPU lock needed). Input is hostile: unreadable or
very short/long clips are skipped and counted; nothing is written inside the repository.

  python tfa_speaker_sim.py --out G:/Gtemp/tfa_work/speaker_sim \
      --set A=G:/Gtemp/tfa_work/ep01/tts --set B1=G:/Gtemp/tfa_work/ep01_refB1/ep01/tts \
      --set VC=G:/Gtemp/tfa_work/vc_ep01/wav --set VV=G:/Gtemp/tfa_work/vc_ep01/src
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import random
import sys

sys.dont_write_bytecode = True

DATA = "G:/PS_EVE_TFA解析データ/03_音声/ボイス"
CAMPPLUS_REPO = "G:/Gtemp/tts_bench/engines/seedvc/repo"
CAMPPLUS_BIN = CAMPPLUS_REPO + "/checkpoints/models--funasr--campplus/snapshots/e4b6ede7ce16997aff4ae69fbca1f0175e2afede/campplus_cn_common.bin"
HF_HOME = "G:/Gtemp/tts_bench/hf"
MALE_CODES = {"and", "hon", "edo", "pri", "pre", "pro", "hir", "jon", "wor", "bla", "gen", "mim", "mor", "bar",
              "doc", "eld"}  # male adult voices: the hard negatives for the target (male) voice
MIN_S, MAX_S = 3.0, 9.0         # real recordings used: statements of a usable length
SYN_MIN_S, SYN_MAX_S = 1.5, 15.0  # synthesized lines: very short ones give unstable embeddings
MAX_SAMPLES = 16000 * 30


def load16k(path):
    import numpy as np
    import soundfile as sf
    import torch
    import torchaudio

    try:
        wav, sr = sf.read(path, dtype="float32", always_2d=True)
    except Exception:
        return None
    if wav.shape[0] < 2 or sr <= 0:
        return None
    mono = wav.mean(axis=1)
    sec = len(mono) / float(sr)
    t = torch.from_numpy(np.ascontiguousarray(mono))
    if sr != 16000:
        t = torchaudio.functional.resample(t, sr, 16000)
    if t.numel() > MAX_SAMPLES:
        t = t[:MAX_SAMPLES]
    return t, sec


class Camp:
    name = "campplus"

    def __init__(self):
        import torch

        sys.path.insert(0, CAMPPLUS_REPO)
        from modules.campplus.DTDNN import CAMPPlus  # noqa: E402

        self.m = CAMPPlus(feat_dim=80, embedding_size=192)
        self.m.load_state_dict(torch.load(CAMPPLUS_BIN, map_location="cpu"))
        self.m.eval()

    def embed(self, wav):
        import torch
        import torchaudio

        with torch.no_grad():
            feat = torchaudio.compliance.kaldi.fbank(wav.unsqueeze(0) * 32768.0, num_mel_bins=80, dither=0,
                                                     sample_frequency=16000)
            feat = feat - feat.mean(dim=0, keepdim=True)
            e = self.m(feat.unsqueeze(0))[0]
        return torch.nn.functional.normalize(e, dim=0).numpy()


class Wavlm:
    name = "wavlm_sv"

    def __init__(self):
        os.environ.setdefault("HF_HOME", HF_HOME)
        from transformers import AutoFeatureExtractor, WavLMForXVector

        self.fe = AutoFeatureExtractor.from_pretrained("microsoft/wavlm-base-plus-sv")
        self.m = WavLMForXVector.from_pretrained("microsoft/wavlm-base-plus-sv").eval()

    def embed(self, wav):
        import torch

        with torch.no_grad():
            inp = self.fe(wav.numpy(), sampling_rate=16000, return_tensors="pt")
            e = self.m(**inp).embeddings[0]
        return torch.nn.functional.normalize(e, dim=0).numpy()


def pick_real(code_dir, n, rng, lo=MIN_S, hi=MAX_S, exclude=()):
    import soundfile as sf

    files = sorted(glob.glob(os.path.join(code_dir, "*.wav")))
    rng.shuffle(files)
    out = []
    for f in files:
        if os.path.splitext(os.path.basename(f))[0] in exclude:
            continue
        try:
            info = sf.info(f)
        except Exception:
            continue
        sec = info.frames / float(info.samplerate or 1)
        if lo <= sec <= hi:
            out.append(f)
        if len(out) >= n:
            break
    return out


def embed_all(models, files, lo, hi):
    """-> {model: [vec]} for the files that load and fit the length window; second value: skipped count."""
    res = {m.name: [] for m in models}
    kept, skipped = [], 0
    for f in files:
        r = load16k(f)
        if r is None or not (lo <= r[1] <= hi):
            skipped += 1
            continue
        try:
            vs = {m.name: m.embed(r[0]) for m in models}
        except Exception:
            skipped += 1
            continue
        for k, v in vs.items():
            res[k].append(v)
        kept.append(f)
    return res, kept, skipped


def stats(xs):
    import numpy as np

    if not xs:
        return {"n": 0}
    a = np.asarray(xs, dtype=float)
    return {"n": int(a.size), "mean": round(float(a.mean()), 3), "median": round(float(np.median(a)), 3),
            "p10": round(float(np.percentile(a, 10)), 3), "p90": round(float(np.percentile(a, 90)), 3)}


def main():
    import numpy as np

    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--set", action="append", default=[], help="NAME=dir of wavs (synthesized lines)")
    ap.add_argument("--target", default="koj_小次郎")
    ap.add_argument("--n-enroll", type=int, default=30)
    ap.add_argument("--n-test", type=int, default=30)
    ap.add_argument("--n-other", type=int, default=15)
    ap.add_argument("--n-synth", type=int, default=100)
    ap.add_argument("--exclude", default="koj12041,koj54026,koj52056,koj_single2",
                    help="stems of the recordings used as cloning references (left out of the real sets)")
    ap.add_argument("--no-wavlm", action="store_true")
    a = ap.parse_args()

    out = os.path.abspath(a.out)
    repo = os.path.normcase(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
    if os.path.normcase(out).startswith(repo):
        sys.exit("refusing to write inside the repository")
    os.makedirs(out, exist_ok=True)
    rng = random.Random(20261115)
    models = [Camp()]
    if not a.no_wavlm:
        try:
            models.append(Wavlm())
        except Exception as e:  # download or load failure: carry on with CAM++ only
            print("WavLM-sv unavailable:", repr(e)[:200])
    exclude = set(s for s in a.exclude.split(",") if s)

    target_dir = os.path.join(DATA, a.target)
    real = pick_real(target_dir, a.n_enroll + a.n_test, rng, exclude=exclude)
    enroll_f, test_f = real[: a.n_enroll], real[a.n_enroll:]
    codes = sorted(d for d in os.listdir(DATA) if os.path.isdir(os.path.join(DATA, d)) and not d.startswith("se_")
                   and d != a.target)
    results = {"models": [m.name for m in models], "sets": {}, "skipped": {}}

    e_enr, kept, sk = embed_all(models, enroll_f, MIN_S, MAX_S)
    e_tst, kept_t, sk2 = embed_all(models, test_f, MIN_S, MAX_S)
    others = {}
    for c in codes:
        fs = pick_real(os.path.join(DATA, c), a.n_other, rng)
        if len(fs) < 5:
            continue
        others[c], _, _ = embed_all(models, fs, MIN_S, MAX_S)
    synth = {}
    for spec in a.set:
        name, _, d = spec.partition("=")
        fs = sorted(glob.glob(os.path.join(d, "*.wav")))
        rng.shuffle(fs)
        fs = fs[: a.n_synth * 2]
        emb, kept_s, sk3 = embed_all(models, fs, SYN_MIN_S, SYN_MAX_S)
        keep = list(range(min(a.n_synth, len(kept_s))))
        synth[name] = ({k: [v[i] for i in keep] for k, v in emb.items()}, [os.path.basename(kept_s[i]) for i in keep])
        results["skipped"][name] = sk3

    for m in models:
        k = m.name
        cen = np.mean(np.stack(e_enr[k]), axis=0)
        cen /= np.linalg.norm(cen) + 1e-9
        cents = {a.target: cen}
        for c, ev in others.items():  # per-character centroids from their real recordings (half used for enrolment)
            v = np.stack(ev[k])
            cents[c] = v.mean(axis=0) / (np.linalg.norm(v.mean(axis=0)) + 1e-9)
        sims = {"real_target_test": [float(cen @ v) for v in e_tst[k]]}
        for c, ev in others.items():
            sims["real_other:" + c] = [float(cen @ v) for v in ev[k]]
        for name, (emb, ids) in synth.items():
            sims["synth:" + name] = [float(cen @ v) for v in emb[k]]
        # threshold at the equal error rate between real target test and real MALE others
        male = [float(cen @ v) for c, ev in others.items() if c.split("_")[0] in MALE_CODES for v in ev[k]]
        pos = sims["real_target_test"]
        best = (9, 0.0)
        for th in np.linspace(-0.2, 1.0, 241):
            fr = sum(p < th for p in pos) / max(1, len(pos))
            fa = sum(n >= th for n in male) / max(1, len(male))
            if abs(fr - fa) < best[0]:
                best = (abs(fr - fa), float(th))
        th = best[1]
        ident = {}
        for name, (emb, ids) in synth.items():
            hits, top = 0, {}
            for v in emb[k]:
                scores = {c: float(cv @ v) for c, cv in cents.items()}
                w = max(scores, key=scores.get)
                top[w] = top.get(w, 0) + 1
                hits += w == a.target
            n = max(1, len(emb[k]))
            ident[name] = {"asTarget": round(hits / n, 3), "top": dict(sorted(top.items(), key=lambda kv: -kv[1])[:3])}
        results["sets"][k] = {
            "threshold_eer": round(th, 3),
            "stats": {s: stats(x) for s, x in sims.items()},
            "aboveThreshold": {s: round(sum(x >= th for x in v) / max(1, len(v)), 3) for s, v in sims.items()
                               if s.startswith("synth:") or s == "real_target_test"},
            "identification": ident,
        }
        # per-line scores for the synthesized sets (so weak lines can be listened to)
        results["sets"][k]["lines"] = {name: dict(zip(synth[name][1], [round(x, 3) for x in sims["synth:" + name]]))
                                       for name in synth}
    results["counts"] = {"enrol": len(e_enr[models[0].name]), "test": len(e_tst[models[0].name]),
                         "others": {c: len(v[models[0].name]) for c, v in others.items()}}
    with open(os.path.join(out, "speaker_sim.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: {"thr": v["threshold_eer"], "above": v["aboveThreshold"], "ident": {n: i["asTarget"] for n, i in v["identification"].items()}} for k, v in results["sets"].items()}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
