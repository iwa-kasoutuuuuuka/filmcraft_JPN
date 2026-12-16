#!/usr/bin/env python3
"""Voice-conversion batch for the TFA synthesized lines: VOICEVOX (dictionary accent) -> Seed-VC (character timbre).

Run with the Qwen3-TTS venv Python (soundfile, pyopenjtalk, the recognisers):
  E:\\Zfilmcraft_JPN\\tools\\qwen3-tts\\.venv\\Scripts\\python.exe -X utf8 tfa_vc_batch.py --script <episode script.json> --out G:\\Gtemp\\tfa_work\\vc_ep01

What it does (nothing here touches the production runner, run.json or the episode scripts):
  1. lines to do: those the runner would synthesize (no recorded voiceFile, not `spoken: false`, not a direction, with text),
     or --ids-from <tts manifest.json>.
  2. text: the line's `reading` (the readings stage output = tfa_readings.prepare) else prepare(text) else text; ruby
     (｜word《reading》) is resolved to the reading for VOICEVOX, which then uses its own reading for the rest.
  3. VOICEVOX ENGINE via tts_bench/wrappers/voicevox_tts.py (CPU: no GPU lock needed) -> <out>/src/<id>.wav (24 kHz).
  4. Seed-VC (EXTERNAL, GPL-3.0, tts_bench/wrappers/seedvc_tts.py in its own venv) with f0 conditioning + auto F0 adjust,
     25 steps, cfg 0.7, the reference of the speaker -> <out>/wav/<id>.wav, 44.1 kHz mono 24-bit, NOT normalised
     (the runner levels it later). Takes the tts_bench GPU lock (waits for it and for a free GPU).
  5. the same two-recogniser check as the intonation bench (tts_bench/analyze.py) on the VC output and on the VOICEVOX
     source: suspect = both recognisers' phoneme error above 0.2 (min of the two), as in the bench.
  6. <out>/manifest.json: {"version", "settings", "credit", "lines": {id: {file, text, sourceEngine, seconds, ...}}, "suspects"}.
A voice map per speaker (--voice-map file.json) gives {"speaker id": {"voicevox": "玄野武宏/ノーマル", "ref": "<wav>", "refText": ""}}.
Steps are resumable: finished wavs are kept unless --force.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True

BENCH = r"E:\Zfilmcraft_JPN\tools\tts_bench"
VOICEVOX_PY = r"C:\Users\Gisa_M3\AppData\Local\Programs\Python\Python310\python.exe"
VOICEVOX_WRAP = os.path.join(BENCH, "wrappers", "voicevox_tts.py")
SEEDVC_PY = r"G:\Gtemp\tts_bench\engines\seedvc\.venv\Scripts\python.exe"
SEEDVC_WRAP = os.path.join(BENCH, "wrappers", "seedvc_tts.py")
SEEDVC_CWD = r"G:\Gtemp\tts_bench\engines\seedvc\repo"
ANALYZE = os.path.join(BENCH, "analyze.py")
ASR_PY = r"E:\Zfilmcraft_JPN\tools\qwen3-tts\.venv\Scripts\python.exe"
LOCK = r"G:\Gtemp\tts_bench\gpu.lock"
READINGS = r"E:\filmcraft_JPN\tfa_out\readings\readings_tfa.json"
B1_REF = r"G:\Gtemp\tfa_work\intonation\refs\B1_koj12041.wav"
LONG_REF = r"E:\filmcraft_JPN\tfa_out\voices\refs\koj\koj_long.wav"


def _ref_text(wav):
    """The transcript of a reference, from the .txt beside it (the game's text stays out of the repository)."""
    try:
        with open(os.path.splitext(wav)[0] + ".txt", encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


B1_TEXT = _ref_text(B1_REF)
DEFAULT_MAP = {
    # the 21 s reference (three calm recordings joined, tfa_vc_tune.py) raised the CAM++ closeness from 0.82 to 0.87
    "kojiro": {"voicevox": "玄野武宏/ノーマル", "ref": LONG_REF if os.path.isfile(LONG_REF) else B1_REF, "refText": B1_TEXT},
    # to be decided: a female VOICEVOX voice and a reference for the women (no reference -> the line is reported, not converted)
    "marina": {"voicevox": "四国めたん/ノーマル", "ref": None, "refText": None, "tbd": True},
}
SETTINGS = {"diffusionSteps": 25, "cfgRate": 0.7, "f0Condition": True, "autoF0Adjust": True, "lengthAdjust": 1.0,
            "output": "wav mono 44100 Hz 24-bit, not normalised"}
QA_PY = os.path.join(HERE, "tfa_vc_qa.py")
# Everything tunable lives in a profile (--profile file.json overrides keys, merged one level deep).
DEFAULT_PROFILE = {
    # VOICEVOX audio_query overrides (a wider intonation keeps the dictionary accent but not its flat reading) and the
    # style of the 玄野武宏 voice per emotion label (emotion_labels.py; only labels listed here change the style).
    "voicevox": {"queryParams": {"intonationScale": 1.5, "pauseLengthScale": 1.2}, "emotion": True,
                 "emotionStyles": {"怒り": "ツンギレ", "喜び": "喜び"}, "styleVoices": ["玄野武宏"]},
    "seedvc": {"steps": 25, "cfg": 0.7},
    # quality gate: a converted line is flagged when its voice is no closer to the target than to other men (CAM++ cosine
    # below minSpk) or its pitch contour is turned against the VOICEVOX source (correlation below minCorr)
    "qa": {"enabled": True, "minSpk": 0.56, "minCorr": 0.2},
    # attempts for flagged lines only; the best-scoring attempt is kept (no attempt is a 'fallback': the line stays flagged)
    "retry": [{"queryParams": {"intonationScale": 1.25, "pauseLengthScale": 1.0}, "steps": 50, "cfg": 0.7}],
    # finishing: low-pass to the game recordings' band, level to a target loudness (a copy in final/, wav/ stays raw)
    "post": {"enabled": True, "lowpassHz": 9400, "targetLufs": -23.0, "ceilingDb": -1.0},
}
RUBY = re.compile(r"｜([^｜《》]+)《([^《》]*)》")
SUSPECT_PER = 0.2
MAX_LINES = 5000


def log(msg):
    sys.stderr.write(f"[vc_batch] {msg}\n")
    sys.stderr.flush()


def read_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def write_json(p, o):
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(o, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def resolve_ruby(s: str) -> str:
    """｜漢字《かんじ》 -> かんじ (the reading replaces the base)."""
    return RUBY.sub(lambda m: m.group(2), s)


def iter_lines(script: dict):
    for sc in script.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        for l in sc.get("lines") or []:
            if isinstance(l, dict):
                yield sc, l


def to_do(l: dict) -> bool:
    t = l.get("text")
    return (isinstance(t, str) and t.strip() != "" and not l.get("voiceFile") and l.get("spoken") is not False
            and l.get("kind") != "direction" and isinstance(l.get("id"), str))


def synth_text(l: dict, words) -> str:
    r = l.get("reading")
    if isinstance(r, str) and r.strip():
        return r
    try:
        import tfa_readings as TR
        p = TR.prepare(l["text"], words)
        if p.get("synth"):
            return p["synth"]
    except Exception as e:  # noqa: BLE001
        log(f"prepare failed for {l.get('id')}: {e}")
    return l["text"]


def pick_lines(script: dict, ids=None, limit=MAX_LINES):
    out = []
    for _sc, l in iter_lines(script):
        if (ids is not None and l.get("id") in ids) or (ids is None and to_do(l)):
            out.append(l)
    return out[:limit]


def suspect(per_ctc, per_whisper) -> bool:
    return per_ctc is not None and per_whisper is not None and min(per_ctc, per_whisper) > SUSPECT_PER


# ------------------------------------------------------------------ GPU lock
def gpu_used() -> int:
    r = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True)
    return int(r.stdout.split()[0])


class GpuLock:
    """tts_bench lock: memory.used under max_used and gpu.lock created exclusively. Waits up to wait_minutes."""

    def __init__(self, who, max_used=3000, wait_minutes=720):
        self.who, self.max_used, self.wait = who, max_used, wait_minutes
        self.held = False

    def __enter__(self):
        t0 = time.time()
        while True:
            try:
                if gpu_used() < self.max_used:
                    fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    os.write(fd, f"{self.who} {time.ctime()}".encode())
                    os.close(fd)
                    self.held = True
                    return self
            except FileExistsError:
                pass
            except Exception as e:  # noqa: BLE001
                log(f"gpu check failed: {e}")
            if time.time() - t0 > self.wait * 60:
                raise TimeoutError("GPU busy: waited %d minutes" % self.wait)
            log("waiting for the GPU / gpu.lock ...")
            time.sleep(30)

    def __exit__(self, *a):
        if self.held and os.path.exists(LOCK):
            os.remove(LOCK)
        self.held = False


# ------------------------------------------------------------------ steps
def run_jsonl(cmd, cwd=None, env=None):
    e = dict(os.environ)
    e.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
    if env:
        e.update(env)
    p = subprocess.run(cmd, cwd=cwd, env=e, capture_output=True, text=True, encoding="utf-8", errors="replace")
    res = []
    for x in p.stdout.splitlines():
        if x.startswith("{"):
            try:
                res.append(json.loads(x))
            except ValueError:
                pass
    return res, p


def merge_profile(base: dict, over: dict) -> dict:
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    return out


def emotion_style(line: dict, voice: str, prof: dict) -> str:
    """'玄野武宏/ノーマル' -> '玄野武宏/ツンギレ' for an angry line, when the profile allows it for that voice."""
    vv = prof.get("voicevox") or {}
    name, _, _style = voice.partition("/")
    if not vv.get("emotion") or name not in (vv.get("styleVoices") or []):
        return voice
    try:
        sys.path.insert(0, os.path.join(HERE, "..", "eve_burst"))
        import emotion_labels as EL
        label, _strength, _src = EL.label_line(line, {})
    except Exception as e:  # noqa: BLE001
        log(f"emotion label failed for {line.get('id')}: {e}")
        return voice
    style = (vv.get("emotionStyles") or {}).get(label)
    return f"{name}/{style}" if style else voice


def step_voicevox(items, srcdir, force, query_params=None):
    """items: [(id, text, voicevox speaker)] -> wav in srcdir. Returns {id: error or None}."""
    os.makedirs(srcdir, exist_ok=True)
    jobs = []
    for i, t, spk in items:
        if not (force or not os.path.isfile(os.path.join(srcdir, i + ".wav"))):
            continue
        j = {"id": i, "text": t, "out": os.path.join(srcdir, i + ".wav"), "speaker": spk, "language": "ja"}
        if query_params:
            j["queryParams"] = query_params
        jobs.append(j)
    err = {}
    if jobs:
        jp = os.path.join(os.path.dirname(srcdir), "voicevox_jobs.jsonl")
        with open(jp, "w", encoding="utf-8", newline="\n") as f:
            for j in jobs:
                f.write(json.dumps(j, ensure_ascii=False) + "\n")
        res, p = run_jsonl([VOICEVOX_PY, "-X", "utf8", VOICEVOX_WRAP, "--jobs", jp, "--device", "cpu"])
        for r in res:
            if "error" in r and "id" in r:
                err[r["id"]] = r["error"]
        if not any(r.get("done") for r in res):
            log("voicevox wrapper did not finish: " + p.stderr[-600:])
    return err


def step_seedvc(items, srcdir, wavdir, force, steps=None, cfg=None, tag=""):
    """items: [(id, ref wav)] -> 24-bit 44.1 kHz wavs. Returns {id: result line or error}."""
    os.makedirs(wavdir, exist_ok=True)
    jobs = []
    for i, ref in items:
        out = os.path.join(wavdir, i + ".wav")
        if os.path.isfile(out) and not force:
            continue
        jobs.append({"id": i, "source": os.path.join(srcdir, i + ".wav"), "refAudio": ref, "out": out, "f0Condition": True,
                     "autoF0Adjust": True, "diffusionSteps": steps or SETTINGS["diffusionSteps"],
                     "cfgRate": cfg if cfg is not None else SETTINGS["cfgRate"],
                     "lengthAdjust": SETTINGS["lengthAdjust"], "subtype": "PCM_24"})
    out = {}
    if not jobs:
        return out
    jp = os.path.join(os.path.dirname(wavdir), "seedvc_jobs" + tag + ".jsonl")
    with open(jp, "w", encoding="utf-8", newline="\n") as f:
        for j in jobs:
            f.write(json.dumps(j, ensure_ascii=False) + "\n")
    with GpuLock("tfa_vc_batch seedvc"):
        res, p = run_jsonl([SEEDVC_PY, SEEDVC_WRAP, "--jobs", jp], cwd=SEEDVC_CWD)
    for r in res:
        if "id" in r:
            out[r["id"]] = r
    if not any(r.get("done") for r in res):
        log("seedvc wrapper did not finish: " + p.stderr[-800:])
    return out


def step_asr(files: dict, workdir):
    """files: {key: wav} -> {key: raw record} from tts_bench/analyze.py (GPU, lock)."""
    jp, raw = os.path.join(workdir, "analyze_jobs.jsonl"), os.path.join(workdir, "raw.jsonl")
    with open(jp, "w", encoding="utf-8", newline="\n") as f:
        for k, w in files.items():
            f.write(json.dumps({"key": k, "wav": w}, ensure_ascii=False) + "\n")
    with GpuLock("tfa_vc_batch analyze"):
        p = subprocess.run([ASR_PY, "-X", "utf8", ANALYZE, "--jobs", jp, "--out", raw, "--device", "cuda:0"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode not in (0, 1):
        log("analyze: " + p.stderr[-600:])
    out = {}
    if os.path.isfile(raw):
        with open(raw, encoding="utf-8") as f:
            for x in f:
                try:
                    r = json.loads(x)
                    out[r["key"]] = r
                except (ValueError, KeyError):
                    pass
    return out


def per(ref, hyp):
    if not ref:
        return None
    prev = list(range(len(hyp) + 1))
    for i, rc in enumerate(ref, 1):
        cur = [i]
        for j, hc in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rc != hc)))
        prev = cur
    return prev[-1] / len(ref)


def expected_phonemes(text):
    import pyopenjtalk
    sys.path.insert(0, BENCH)
    from benchlib.kana import phonemes as kana_ph
    ph, _, _ = kana_ph(pyopenjtalk.g2p(text, kana=True))
    return ph


def step_qa(rows, workdir, tag=""):
    """rows: [(id, vc wav, src wav)] -> {id: {spk, corrSrc, f0Median, f0RangeSt, seconds} or {error}} (CPU, SeedVC venv)."""
    jp, op = os.path.join(workdir, "qa_jobs%s.jsonl" % tag), os.path.join(workdir, "qa%s.jsonl" % tag)
    with open(jp, "w", encoding="utf-8", newline="\n") as f:
        for i, vc, src in rows:
            f.write(json.dumps({"id": i, "vc": vc, "src": src}, ensure_ascii=False) + "\n")
    p = subprocess.run([SEEDVC_PY, "-X", "utf8", QA_PY, "--jobs", jp, "--out", op],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=dict(os.environ, PYTHONUTF8="1"))
    if p.returncode != 0:
        log("qa: " + p.stderr[-600:])
    out = {}
    if os.path.isfile(op):
        with open(op, encoding="utf-8") as f:
            for x in f:
                try:
                    r = json.loads(x)
                    out[r["id"]] = r
                except (ValueError, KeyError):
                    pass
    return out


def qa_flags(rec, qa):
    """Reasons a converted line fails the gate (empty list = passes)."""
    if not rec:
        return ["no qa result"]
    if "error" in rec:
        return ["qa: " + rec["error"]]
    out = []
    if rec.get("spk") is not None and rec["spk"] < qa.get("minSpk", 0.56):
        out.append("voice far from the character (spk %.2f)" % rec["spk"])
    c = rec.get("corrSrc")
    if c is not None and c < qa.get("minCorr", 0.2):
        out.append("intonation turned against the source (corr %.2f)" % c)
    return out


def qa_score(rec):
    """Higher is better; used only to choose between attempts of the same line."""
    if not rec or "error" in rec:
        return -9.0
    return float(rec.get("spk") or 0.0) + 0.2 * float(rec.get("corrSrc") or 0.0)


def post_process(wavdir, finaldir, ids, post):
    """Low-pass to the game band and level to a target loudness: copies in finaldir (24-bit mono, raw wavs untouched)."""
    import numpy as np
    import soundfile as sf
    from scipy.signal import butter, sosfiltfilt
    sys.path.insert(0, BENCH)
    import analyze as AN
    os.makedirs(finaldir, exist_ok=True)
    done = {}
    for i in ids:
        src = os.path.join(wavdir, i + ".wav")
        if not os.path.isfile(src):
            continue
        try:
            w, sr = sf.read(src, dtype="float64", always_2d=True)
            y = w.mean(axis=1)
            hz = float(post.get("lowpassHz") or 0)
            if hz and hz < sr / 2 - 100 and y.size > 64:
                y = sosfiltfilt(butter(6, hz / (sr / 2), output="sos"), y)
            lufs = AN.loudness_lufs(np, y, sr)
            peak = float(np.max(np.abs(y))) if y.size else 0.0
            if lufs is None or peak <= 0:
                sf.write(os.path.join(finaldir, i + ".wav"), y, sr, subtype="PCM_24")
                done[i] = {"level": "silent: copied"}
                continue
            gain = float(post.get("targetLufs", -23.0)) - lufs
            gain = min(gain, float(post.get("ceilingDb", -1.0)) - 20 * np.log10(peak))
            sf.write(os.path.join(finaldir, i + ".wav"), np.clip(y * 10 ** (gain / 20), -1.0, 1.0), sr, subtype="PCM_24")
            done[i] = {"gainDb": round(float(gain), 2), "lufsIn": round(float(lufs), 2)}
        except Exception as e:  # noqa: BLE001
            done[i] = {"error": str(e)[:200]}
    return done


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--script", required=True, help="episode script (fcscript.json) the lines are taken from")
    ap.add_argument("--out", required=True)
    ap.add_argument("--ids-from", help="tts manifest.json: take exactly these line ids")
    ap.add_argument("--voice-map", help="JSON: speaker id -> {voicevox, ref, refText}")
    ap.add_argument("--limit", type=int, default=0, help="only the first N lines (trial)")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--skip-asr", action="store_true")
    ap.add_argument("--list", action="store_true", help="only write the texts (texts.json) and stop")
    ap.add_argument("--profile", help="JSON merged over DEFAULT_PROFILE (voicevox, seedvc, qa, retry, post)")
    ap.add_argument("--no-qa", action="store_true", help="skip the quality gate and the retries")
    ap.add_argument("--no-post", action="store_true", help="skip the finishing copies in final/")
    a = ap.parse_args(argv)
    prof = merge_profile(DEFAULT_PROFILE, read_json(a.profile) if a.profile else {})
    out = a.out
    srcdir, wavdir = os.path.join(out, "src"), os.path.join(out, "wav")
    os.makedirs(out, exist_ok=True)
    vmap = dict(DEFAULT_MAP)
    if a.voice_map:
        vmap.update(read_json(a.voice_map))
    script = read_json(a.script)
    ids = None
    if a.ids_from:
        ids = set((read_json(a.ids_from).get("lines") or {}).keys())
    import tfa_readings as TR
    d = read_json(READINGS)
    words = TR.Words(d.get("words", d) if isinstance(d, dict) else {})
    lines = pick_lines(script, ids)
    if a.limit:
        lines = lines[: a.limit]
    plan = {}
    for l in lines:
        spk = l.get("speaker") or "kojiro"
        t = synth_text(l, words)
        m0 = vmap.get(spk)
        voice = emotion_style(l, m0["voicevox"], prof) if m0 and m0.get("voicevox") else None
        plan[l["id"]] = {"speaker": spk, "subtitle": l["text"], "text": resolve_ruby(t), "synthText": t,
                         "map": m0, "voice": voice}
    write_json(os.path.join(out, "texts.json"), plan)
    log(f"{len(plan)} lines")
    if a.list:
        return 0
    flags = {i: [] for i in plan}
    todo_vv = []
    for i, p in plan.items():
        m = p["map"]
        if not m or not m.get("voicevox"):
            flags[i].append("no voice map for speaker " + str(p["speaker"]))
        else:
            todo_vv.append((i, p["text"], p["voice"]))
    vqp = (prof.get("voicevox") or {}).get("queryParams") or None
    vv_err = step_voicevox(todo_vv, srcdir, a.force, vqp)
    for i, e in vv_err.items():
        flags[i].append("voicevox: " + e)
    todo_vc = []
    for i, _t, _s in todo_vv:
        m = plan[i]["map"]
        if i in vv_err or not os.path.isfile(os.path.join(srcdir, i + ".wav")):
            continue
        if not m.get("ref") or not os.path.isfile(m["ref"]):
            flags[i].append("no reference for speaker " + str(plan[i]["speaker"]))
            continue
        todo_vc.append((i, m["ref"]))
    svc = prof.get("seedvc") or {}
    vc = step_seedvc(todo_vc, srcdir, wavdir, a.force, steps=svc.get("steps"), cfg=svc.get("cfg"))
    for i, r in vc.items():
        if "error" in r:
            flags[i].append("seedvc: " + r["error"])
    qa_res, attempts = {}, {}
    qa_cfg = prof.get("qa") or {}
    if qa_cfg.get("enabled") and not a.no_qa and todo_vc:
        ids_ok = [i for i, _r in todo_vc if os.path.isfile(os.path.join(wavdir, i + ".wav"))]
        qa_res = step_qa([(i, os.path.join(wavdir, i + ".wav"), os.path.join(srcdir, i + ".wav")) for i in ids_ok], out)
        for n, att in enumerate(prof.get("retry") or [], 1):
            bad = [i for i in ids_ok if qa_flags(qa_res.get(i), qa_cfg)]
            if not bad:
                break
            log(f"retry {n}: {len(bad)} flagged lines")
            sd, wd = os.path.join(out, f"src_try{n}"), os.path.join(out, f"wav_try{n}")
            qp = dict(vqp or {}, **(att.get("queryParams") or {}))
            e2 = step_voicevox([(i, plan[i]["text"], plan[i]["voice"]) for i in bad], sd, True, qp)
            todo2 = [(i, plan[i]["map"]["ref"]) for i in bad if i not in e2 and os.path.isfile(os.path.join(sd, i + ".wav"))]
            step_seedvc(todo2, sd, wd, True, steps=att.get("steps") or svc.get("steps"),
                        cfg=att.get("cfg") if att.get("cfg") is not None else svc.get("cfg"), tag=f"_try{n}")
            q2 = step_qa([(i, os.path.join(wd, i + ".wav"), os.path.join(sd, i + ".wav")) for i, _r in todo2
                          if os.path.isfile(os.path.join(wd, i + ".wav"))], out, tag=f"_try{n}")
            import shutil
            for i, r in q2.items():
                attempts.setdefault(i, []).append({"try": n, "score": round(qa_score(r), 3), "kept": False, "qa": r})
                if qa_score(r) > qa_score(qa_res.get(i)):
                    shutil.copyfile(os.path.join(wd, i + ".wav"), os.path.join(wavdir, i + ".wav"))
                    shutil.copyfile(os.path.join(sd, i + ".wav"), os.path.join(srcdir, i + ".wav"))
                    qa_res[i] = r
                    attempts[i][-1]["kept"] = True
        for i in ids_ok:
            flags[i].extend(qa_flags(qa_res.get(i), qa_cfg))
    post_res = {}
    if (prof.get("post") or {}).get("enabled") and not a.no_post:
        post_res = post_process(wavdir, os.path.join(out, "final"), [i for i, _r in todo_vc], prof["post"])
    asr = {}
    files = {}
    for i in plan:
        w = os.path.join(wavdir, i + ".wav")
        if os.path.isfile(w):
            files["vc/" + i] = w
        s = os.path.join(srcdir, i + ".wav")
        if os.path.isfile(s):
            files["src/" + i] = s
    if files and not a.skip_asr:
        asr = step_asr(files, out)
    lines_out, suspects = {}, []
    import soundfile as sf
    credit = set()
    for i, p in plan.items():
        w = os.path.join(wavdir, i + ".wav")
        rec = {"file": f"{i}.wav" if os.path.isfile(w) else None, "text": p["text"], "synthText": p["synthText"],
               "subtitle": p["subtitle"], "speaker": p["speaker"], "flags": flags[i]}
        m = p["map"] or {}
        if m.get("voicevox"):
            rec["sourceEngine"] = "voicevox 0.26.1 " + (p.get("voice") or m["voicevox"])
            credit.add("VOICEVOX:" + m["voicevox"].split("/")[0])
        if i in qa_res:
            rec["qa"] = qa_res[i]
        if i in attempts:
            rec["retries"] = attempts[i]
        if i in post_res and "error" not in post_res[i]:
            rec["finalFile"] = f"final/{i}.wav"
            rec["post"] = post_res[i]
        if os.path.isfile(w):
            try:
                info = sf.info(w)
                rec.update({"seconds": round(info.duration, 3), "sampleRate": info.samplerate, "subtype": info.subtype})
            except Exception as e:  # noqa: BLE001
                rec["flags"].append("unreadable wav: " + str(e))
        exp = None
        try:
            exp = expected_phonemes(p["text"])
        except Exception as e:  # noqa: BLE001
            rec["flags"].append("expected reading failed: " + str(e))
        for tag, key in (("vc", "vc/" + i), ("src", "src/" + i)):
            r = asr.get(key)
            if r and "error" not in r and exp:
                pc, pw = per(exp, r.get("ctcPh") or []), per(exp, r.get("whisperPh") or [])
                rec[tag + "Asr"] = {"perCtc": None if pc is None else round(pc, 3), "perWhisper": None if pw is None else round(pw, 3),
                                    "heard": r.get("whisper"), "suspect": suspect(pc, pw), "peakDb": r.get("peakDb"),
                                    "f0Median": r.get("f0Median")}
        pk = (rec.get("vcAsr") or {}).get("peakDb")
        if isinstance(pk, (int, float)) and pk >= -0.1:
            rec["flags"].append("peak at full scale (level it before mixing)")
        if rec.get("seconds") is not None and rec["seconds"] < 0.6:
            rec["flags"].append("shorter than 0.6 s: the recognisers are unreliable")
        rec["suspect"] = bool(rec.get("vcAsr", {}).get("suspect"))
        rec["sourceSuspect"] = bool(rec.get("srcAsr", {}).get("suspect"))
        if rec["suspect"]:
            suspects.append(i)
        lines_out[i] = rec
    manifest = {"version": 1, "episode": os.path.basename(a.script), "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                "settings": dict(SETTINGS, steps="VOICEVOX (cpu) -> Seed-VC v1 f0 model, seed 1"), "profile": prof,
                "qaFlagged": [i for i, r in lines_out.items() if any(f.startswith(("voice far", "intonation turned"))
                                                                     for f in r["flags"])],
                "credit": sorted(credit), "creditNote": "VOICEVOX credit required wherever the audio is published; "
                "青山龍星 needs prior confirmation for company involvement (voicevox_terms.json).",
                "suspects": suspects, "sourceSuspects": [i for i, r in lines_out.items() if r["sourceSuspect"]],
                "failed": [i for i, r in lines_out.items() if not r["file"]], "lines": lines_out}
    write_json(os.path.join(out, "manifest.json"), manifest)
    log(f"done: {sum(1 for r in lines_out.values() if r['file'])}/{len(lines_out)} wavs, {len(suspects)} suspects, "
        f"{len(manifest['failed'])} failed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
