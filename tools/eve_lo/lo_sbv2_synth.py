#!/usr/bin/env python3
"""Speak EVE The Lost One script lines with a locally trained Style-Bert-VITS2 model, the style chosen from the
line's emotion tag.

Our own code: the engine (AGPL-3.0) is imported from its install directory (SBV2_ROOT, default
E:/filmcraft_JPN/sbv2) and run as a separate process; no engine source is copied. Models and outputs stay outside
the repository.

FilmCraft's TTS protocol (docs/text-to-speech.md "The protocol"): a JSON Lines job file in, one JSON object per
line out ({"progress","status"}, {"id","out","sampleRate","seconds","ok":true}, {"id","error"}, a final
{"done":true,"ok","failed"}). Extra job fields understood here:

  speaker            voice code (KYO, KEN, ...) or a script speaker id (kyoko, snake, ...); must be in the model
  emotion            neutral/calm/happy/angry/surprised/sad/question/tense/sarcastic/whisper (lo_emotion_select.py)
  emotionIntensity   1-3 -> style weight (STYLE_WEIGHT)
  emotionTone        for an inner voice (whisper): the feeling inside; the style stays Whisper when the model has it
  reading            the line with ruby (｜漢字《かな》): spoken instead of `text`
  style, styleWeight explicit override (style name of the model)
  instruct           "sbv2:style=KYO_Sad;w=4.5;split=60;centre=speaker" (written by lo_sbv2_voice_plan.py; the only
                     line field FilmCraft's CLI hands a synthesizer, and part of its cache key): style + weight,
                     long-line split threshold (characters; 0 = off), style weighting centre (see below)
  length, sdpRatio, intonation, seed

refAudio / refText are ignored (the voice is the trained model). The project user dictionary
(OUT/dict, written by lo_train_data.py) is loaded into the engine's front end before the first line.

Style weighting centre: the engine scales a style around style_vectors[0] (mean + (style - mean) * w). In the
multi-speaker P2 model index 0 is ADO_Neutral, so a weight > 1 also pushes KYO / KEN away from ADO's voice (the
pitch jumps of p2/style_stats.json, e.g. KYO whisper +8.5 semitones at 5). centre=speaker (the default here) scales
around the speaker's own <CODE>_Neutral instead; centre=engine keeps the engine's formula.

The BERT model (deberta-v2-large, a 1.3 GB pickle) takes ~170 s in transformers' from_pretrained on this machine
and 1 s built on the meta device with its state dict assigned (fast_bert; any surprise falls back to the engine).

    python lo_sbv2_synth.py --jobs jobs.jsonl --model MODEL_DIR [--dict DICT_DIR] [--rate 44100] [--device cuda]
    python lo_sbv2_synth.py --script ep.fcscript.json --speakers kyoko --out-dir DIR --model MODEL_DIR
            (writes the jobs for the script's synthesized lines of those speakers, runs them, writes manifest.json)
    python lo_sbv2_synth.py --probe --model MODEL_DIR
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True

SBV2_ROOT = os.path.normpath(os.environ.get("SBV2_ROOT", "G:/Gtemp/sbv2"))   # copy of E:/filmcraft_JPN/sbv2
DICT_DIR = "G:/Gtemp/lostone_train/dict"
BERT_DIR = "bert/deberta-v2-large-japanese-char-wwm"
MAX_JOBS = 2000
MAX_TEXT = 4000
STYLE_WEIGHT = {1: 1.0, 2: 1.6, 3: 2.2}
RUBY = re.compile(r"[｜|]([^《｜|]+)《([^》]*)》|([一-鿿々]+)《([^》]*)》")

_PROTO = None


def emit(obj):
    out = _PROTO or sys.stdout
    out.write(json.dumps(obj, ensure_ascii=False) + "\n")
    out.flush()


# ---------------------------------------------------------------------------------------------------- pure parts
def style_map():
    try:
        import lo_train_data as TD  # noqa: WPS433

        return TD.STYLE_MAP
    except Exception:  # noqa: BLE001
        return {}


def speaker_code(speaker, spk2id):
    """The model's speaker key for a job's speaker (code or script id); None when the model lacks it."""
    if isinstance(speaker, str) and speaker in spk2id:
        return speaker
    try:
        import lo_emotion_select as ES  # noqa: WPS433

        code = ES.SPEAKER_VOICE.get(speaker or "")
    except Exception:  # noqa: BLE001
        code = None
    if code in spk2id:
        return code
    if not speaker and len(spk2id) == 1:
        return next(iter(spk2id))
    return None


def resolve_style(job, code, style2id, smap=None):
    """(style, weight) for a job: explicit style > emotion tag mapped per speaker > Neutral."""
    smap = style_map() if smap is None else smap
    multi = any("_" in s for s in style2id)

    def name(st):
        return f"{code}_{st}" if multi else st

    # a multi-speaker model has one Neutral per speaker (<CODE>_Neutral): never another speaker's style
    neutral = name("Neutral") if name("Neutral") in style2id else ("Neutral" if "Neutral" in style2id else next(iter(style2id), "Neutral"))
    ins = parse_instruct(job.get("instruct"))
    if ins.get("style"):
        st = ins["style"] if ins["style"] in style2id else name(ins["style"])
        if st in style2id and (not multi or st.startswith(f"{code}_")):
            return st, (1.0 if st == neutral else clamp(ins.get("w"), 0.0, 10.0, 1.0))
        return neutral, 1.0
    if isinstance(job.get("style"), str):
        explicit = job["style"] if job["style"] in style2id else name(job["style"])
        if explicit in style2id:
            return explicit, clamp(job.get("styleWeight"), 0.0, 10.0, 1.0)
    emo = job.get("emotion") if isinstance(job.get("emotion"), str) else "neutral"
    st = (smap.get(code) or {}).get(emo)
    if st is None and emo == "whisper":
        st = "Whisper"
    if not st or name(st) not in style2id:
        return neutral, 1.0
    if st == "Neutral":
        return neutral, 1.0
    w = STYLE_WEIGHT.get(int(clamp(job.get("emotionIntensity"), 1, 3, 1)), 1.0)
    if "styleWeight" in job:
        w = clamp(job.get("styleWeight"), 0.0, 10.0, w)
    return name(st), w


def parse_instruct(s):
    """{"style", "w", "split", "centre"} of an "sbv2:k=v;k=v" instruct; {} for anything else."""
    if not isinstance(s, str) or not s.startswith("sbv2:") or len(s) > 400:
        return {}
    out = {}
    for part in s[5:].split(";")[:16]:
        k, _, v = part.partition("=")
        k, v = k.strip(), v.strip()
        if k == "style" and re.fullmatch(r"[A-Za-z0-9_]{1,64}", v):
            out["style"] = v
        elif k == "w":
            out["w"] = clamp(v, 0.0, 10.0, 1.0)
        elif k == "split":
            out["split"] = int(clamp(v, 0, 10_000, 0))
        elif k == "centre" and v in ("speaker", "engine"):
            out["centre"] = v
    return out


SENT_END = re.compile(r"[^。！？!?]*[。！？!?]+[」』）)…ー〜～]*|[^。！？!?]+$")


def split_text(text, limit):
    """`text` with newlines between sentence groups (each at most `limit` characters where the sentences allow)
    when it is longer than `limit`; else unchanged. Splits only after 。！？."""
    if not isinstance(text, str) or limit <= 0 or len(text) <= limit:
        return text
    sents = [m.group(0) for m in SENT_END.finditer(text) if m.group(0).strip()]
    if len(sents) < 2:
        return text
    chunks, cur = [], ""
    for s in sents[:500]:
        if cur and len(cur) + len(s) > limit:
            chunks.append(cur)
            cur = s
        else:
            cur += s
    if cur:
        chunks.append(cur)
    return "\n".join(c.strip() for c in chunks if c.strip()) or text


SMALL_KANA = str.maketrans("ぁぃぅぇぉァィゥェォ", "あいうえおアイウエオ")


def plain_small_kana(text):
    return text.translate(SMALL_KANA) if isinstance(text, str) else text


def centred_vector(vectors, style2id, style_id, weight):
    """The style vector scaled around the speaker's own Neutral (<CODE>_Neutral of the same <CODE>_ prefix), else
    around vectors[0] as the engine does."""
    names = {v: k for k, v in style2id.items()}
    name = names.get(style_id, "")
    code = name.split("_", 1)[0] if "_" in name else ""
    base_id = style2id.get(f"{code}_Neutral") if code else None
    base = vectors[base_id] if isinstance(base_id, int) and 0 <= base_id < len(vectors) else vectors[0]
    vec = vectors[style_id]
    return base + (vec - base) * weight


def clamp(v, lo, hi, default):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f or f < lo or f > hi:
        return default
    return f


def spoken_text(job):
    """The text handed to the engine: the reading (ruby -> kana) when there is one, marks it cannot speak removed."""
    t = job.get("reading") if isinstance(job.get("reading"), str) and job["reading"].strip() else job.get("text", "")
    t = RUBY.sub(lambda m: (m.group(2) if m.group(1) is not None else m.group(4)) or (m.group(1) or m.group(3)), str(t))
    t = re.sub(r"‥+", lambda m: "…" * len(m.group(0)), t)
    t = re.sub(r"[〜～]", "ー", t)
    t = re.sub(r"[（）()「」『』“”＜＞〈〉《》【】［］▽▼☆★♪]", "", t)
    t = re.sub(r"^[―…、。\s\u3000]+|[―\s\u3000]+$", "", t)
    t = t.replace("SNAKE", "スネーク").replace("ADONIS", "アドニス")
    return t.strip()


def jobs_from_script(script, speakers, out_dir):
    """Jobs for the script's synthesized lines (no voiceFile, spoken) of the given speaker ids."""
    jobs = []
    for sc in script.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        for ln in sc.get("lines") or []:
            if not isinstance(ln, dict) or ln.get("voiceFile") or ln.get("spoken") is False or ln.get("kind") == "direction":
                continue
            if speakers and ln.get("speaker") not in speakers:
                continue
            lid = str(ln.get("id") or len(jobs))
            if not isinstance(ln.get("text"), str) or not re.search(r"[ぁ-ゖァ-ヺ一-鿿A-Za-zＡ-Ｚ０-９0-9]", ln["text"]):
                continue
            safe = re.sub(r"[^0-9A-Za-z_\-]", "_", lid)[:80]
            j = {"id": lid, "text": ln["text"], "out": os.path.join(out_dir, safe + ".wav"), "speaker": ln.get("speaker")}
            for k in ("reading", "emotion", "emotionIntensity", "emotionTone"):
                if k in ln:
                    j[k] = ln[k]
            jobs.append(j)
            if len(jobs) >= MAX_JOBS:
                return jobs
    return jobs


def model_files(path):
    p = path if os.path.isabs(path) else os.path.join(SBV2_ROOT, path)
    d = p if os.path.isdir(p) else os.path.dirname(p)
    st = p
    if os.path.isdir(p):
        cands = [f for f in os.listdir(p) if f.endswith(".safetensors")]
        if not cands:
            raise FileNotFoundError(f"no .safetensors in {p}")

        def step(f):
            m = re.search(r"_s(\d+)\.safetensors$", f)
            return int(m.group(1)) if m else -1
        st = os.path.join(p, max(cands, key=step))
    return st, os.path.join(d, "config.json"), os.path.join(d, "style_vectors.npy")


def read_jobs(path):
    jobs = []
    with io.open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                j = json.loads(line)
            except ValueError as e:
                emit({"id": f"line{n}", "error": f"not JSON: {e}"})
                continue
            if isinstance(j, dict):
                jobs.append(j)
            if len(jobs) >= MAX_JOBS:
                break
    return jobs


# ---------------------------------------------------------------------------------------------------- engine
def fast_bert(bert_models, languages, bert_dir):
    """Load the JP BERT into the engine's cache without transformers' slow from_pretrained (see the docstring).
    Returns True when it did; False leaves it to the engine."""
    try:
        import torch
        from transformers import AutoConfig, AutoModelForMaskedLM

        cache = getattr(bert_models, "__loaded_models", None)
        if not isinstance(cache, dict):
            return False
        if languages.JP in cache:
            return True
        d = bert_dir if os.path.isabs(bert_dir) else os.path.join(SBV2_ROOT, bert_dir)
        binp = os.path.join(d, "pytorch_model.bin")
        if not os.path.isfile(binp):
            return False
        cfg = AutoConfig.from_pretrained(d)
        with torch.device("meta"):
            m = AutoModelForMaskedLM.from_config(cfg)
        sd = torch.load(binp, map_location="cpu", weights_only=True)
        m.load_state_dict(sd, strict=False, assign=True)
        m.tie_weights()
        for mod_name, mod in m.named_modules():
            for bname, buf in list(mod.named_buffers(recurse=False)):
                if buf.device.type == "meta":
                    if bname != "position_ids":
                        return False
                    n = int(getattr(cfg, "max_position_embeddings", 512))
                    mod.register_buffer(bname, torch.arange(n).expand((1, -1)), persistent=False)
        if any(p.device.type == "meta" for p in m.parameters()):
            return False
        m.eval()
        cache[languages.JP] = m
        return True
    except Exception as e:  # noqa: BLE001  the engine's own load still works
        sys.stderr.write(f"fast_bert: {type(e).__name__}: {e} (falling back to from_pretrained)\n")
        return False


class Engine:
    """The loaded engine: BERT + front end once, models by checkpoint path (at most 2 kept)."""

    def __init__(self, device="cuda", dict_dir=DICT_DIR, seed=1, sdp_ratio=0.2, rate=0, centre="speaker"):
        self.device, self.dict_dir, self.seed, self.sdp_ratio, self.rate, self.centre = device, dict_dir, seed, sdp_ratio, rate, centre
        self.models = {}
        self.loaded = False

    def load_base(self):
        os.chdir(SBV2_ROOT)
        if SBV2_ROOT not in sys.path:
            sys.path.insert(0, SBV2_ROOT)
        from style_bert_vits2.constants import Languages
        from style_bert_vits2.nlp import bert_models

        if self.dict_dir and os.path.isfile(os.path.join(self.dict_dir, "words.json")):
            import lo_train_data as TD  # noqa: WPS433

            TD.compile_dict(self.dict_dir, SBV2_ROOT)
        self.fast = fast_bert(bert_models, Languages, BERT_DIR)
        if not self.fast:
            bert_models.load_model(Languages.JP, BERT_DIR)
        bert_models.load_tokenizer(Languages.JP, BERT_DIR)
        self.loaded = True

    def model(self, path):
        """(model, spk2id, style2id, checkpoint path) for a model path (a folder: its newest checkpoint)."""
        st, cfg, sv = model_files(path)
        key = os.path.normcase(os.path.abspath(st))
        if key in self.models:
            return self.models[key]
        if not self.loaded:
            self.load_base()
        from pathlib import Path

        from style_bert_vits2.tts_model import TTSModel

        m = TTSModel(Path(st), Path(cfg), Path(sv), device=self.device)
        m.load()
        with io.open(cfg, encoding="utf-8") as f:
            data = json.load(f).get("data", {})
        spk2id = data.get("spk2id") or {}
        style2id = data.get("style2id") or {"Neutral": 0}
        if len(self.models) >= 2:
            self.models.pop(next(iter(self.models)))
        self.models[key] = (m, spk2id, style2id, st)
        return self.models[key]

    def synth(self, j, model_path, i=0):
        """One job -> the protocol result line (never raises)."""
        jid = str(j.get("id", i))
        try:
            import numpy as np
            import soundfile as sf
            import torch
            from style_bert_vits2.constants import Languages

            out = j.get("out")
            if not isinstance(out, str) or not out:
                raise ValueError("`out` is required")
            text = spoken_text(j)
            if not text or len(text) > MAX_TEXT:
                raise ValueError("`text` is empty or too long")
            model, spk2id, style2id, _ = self.model(model_path)
            code = speaker_code(j.get("speaker"), spk2id)
            if code is None:
                raise ValueError(f"unsupported: speaker {j.get('speaker')!r} is not in the model ({', '.join(spk2id)})")
            style, weight = resolve_style(j, code, style2id, style_map())
            ins = parse_instruct(j.get("instruct"))
            centre = ins.get("centre") or self.centre
            limit = int(ins.get("split") or 0)
            said = split_text(text, limit)
            seed = int(clamp(j.get("seed"), 0, 2**31 - 1, self.seed))
            torch.manual_seed(seed)
            if torch.cuda.is_available():
                torch.cuda.manual_seed_all(seed)
            t0 = time.time()
            patched = centre == "speaker" and getattr(model, "style_vectors", None) is not None and hasattr(model, "get_style_vector")
            if patched:  # an instance attribute shadows the class method for this call only
                model.get_style_vector = lambda sid, w=1.0: centred_vector(model.style_vectors, style2id, sid, w)
            def infer(t):
                return model.infer(t, language=Languages.JP, speaker_id=int(spk2id[code]), style=style, style_weight=weight,
                                   sdp_ratio=clamp(j.get("sdpRatio"), 0.0, 1.0, self.sdp_ratio), length=clamp(j.get("length"), 0.3, 3.0, 1.0),
                                   intonation_scale=clamp(j.get("intonation"), 0.0, 3.0, 1.0), line_split="\n" in t, split_interval=0.15)

            try:
                try:
                    sr, wav = infer(said)
                except Exception as e:  # noqa: BLE001
                    # the front end leaves a bare consonant for some groans ("ぐぅー" -> phone "g"): speak the small
                    # vowels full size once more
                    alt = plain_small_kana(said)
                    if "Unexpected phone" not in str(e) or alt == said:
                        raise
                    sr, wav = infer(alt)
                    said = alt
            finally:
                if patched:
                    del model.get_style_vector
            wav = np.asarray(wav)
            if self.rate and self.rate != int(sr):
                import soxr  # noqa: WPS433

                wav = soxr.resample(wav.astype(np.float32) / (32768.0 if wav.dtype == np.int16 else 1.0), int(sr), self.rate)
                sr = self.rate
            os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
            sf.write(out, wav, int(sr), subtype="PCM_16")
            return {"id": jid, "out": os.path.abspath(out), "sampleRate": int(sr), "seconds": round(len(wav) / float(sr), 3),
                    "ok": True, "style": style, "styleWeight": weight, "speaker": code, "spoken": text, "centre": centre,
                    "parts": said.count("\n") + 1, "elapsed": round(time.time() - t0, 3)}
        except Exception as e:  # noqa: BLE001  one bad line must not end the run
            return {"id": jid, "error": str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}"}


def run(jobs, a):
    t_load = time.time()
    emit({"progress": 0.0, "status": "Loading Style-Bert-VITS2"})
    eng = Engine(device=a.device, dict_dir=a.dict, seed=a.seed, sdp_ratio=a.sdp_ratio, rate=a.rate, centre=getattr(a, "centre", "speaker"))
    try:
        _, _, _, st = eng.model(a.model)
    except Exception as e:  # noqa: BLE001
        emit({"done": True, "ok": 0, "failed": len(jobs), "error": f"import/load: {type(e).__name__}: {e}"})
        return 2
    emit({"progress": 0.05, "status": f"loaded {os.path.basename(st)} in {time.time() - t_load:.1f} s"})
    ok = failed = 0
    for i, j in enumerate(jobs):
        r = eng.synth(j, a.model, i)
        emit(r)
        if r.get("ok"):
            ok += 1
        else:
            failed += 1
        emit({"progress": 0.05 + 0.95 * (i + 1) / max(1, len(jobs)), "status": f"{i + 1}/{len(jobs)}"})
    emit({"done": True, "ok": ok, "failed": failed, "loadSeconds": round(time.time() - t_load, 1)})
    return 0 if failed == 0 else 1


def main(argv=None):
    global _PROTO
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs")
    ap.add_argument("--script")
    ap.add_argument("--speakers", default="")
    ap.add_argument("--out-dir")
    ap.add_argument("--model", default="model_assets/lo_p1_kyo")
    ap.add_argument("--dict", default=DICT_DIR)
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--rate", type=int, default=0, help="resample the output (0 = the model's 44100 Hz)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--sdp-ratio", type=float, default=0.2)
    ap.add_argument("--centre", choices=["speaker", "engine"], default="speaker", help="style weighting centre (see above)")
    ap.add_argument("--language", default="", help="ignored (Japanese only); FilmCraft passes it")
    ap.add_argument("--batch", type=int, default=1, help="ignored (one line at a time); FilmCraft passes it")
    ap.add_argument("--vram-fraction", type=float, default=0.0, help="ignored here (see lo_sbv2_tts.py)")
    ap.add_argument("--probe", action="store_true")
    a = ap.parse_args(argv)
    # protocol lines go to a copy of stdout; anything a library prints goes to stderr
    _PROTO = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    if a.probe:
        try:
            st, cfg, sv = model_files(a.model)
            with io.open(cfg, encoding="utf-8") as f:
                data = json.load(f).get("data", {})
            emit({"engine": "sbv2", "model": st, "speakers": list(data.get("spk2id", {})), "styles": list(data.get("style2id", {})),
                  "sampleRate": a.rate or 44100, "error": None})
            return 0
        except (OSError, ValueError) as e:
            emit({"engine": "sbv2", "error": str(e)})
            return 2
    if a.script:
        if not a.out_dir:
            ap.error("--script needs --out-dir")
        with io.open(a.script, encoding="utf-8") as f:
            script = json.load(f)
        jobs = jobs_from_script(script, set(s for s in a.speakers.split(",") if s), a.out_dir)
    elif a.jobs:
        jobs = read_jobs(a.jobs)
    else:
        ap.error("pass --jobs, --script or --probe")
    try:
        os.chdir(SBV2_ROOT)
    except OSError:
        pass
    rc = run(jobs, a)
    if a.script:
        man = {"script": os.path.abspath(a.script), "model": a.model, "lines": [{k: j.get(k) for k in ("id", "out", "speaker", "emotion", "emotionIntensity")} for j in jobs]}
        with io.open(os.path.join(a.out_dir, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(man, f, ensure_ascii=False, indent=1)
    return rc


if __name__ == "__main__":
    sys.exit(main())
