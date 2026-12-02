#!/usr/bin/env python3
"""CPU-only listening for ``readings_ng.py verify``: what a voice actor really says, as sounds.

For every job (a recorded line, the word to listen for, the text before and after it) this writes one JSON
line with

* ``whisper``  the line as Whisper (kotoba-whisper-v2.0, faster-whisper, int8) writes it,
* ``ph``       the sounds heard, as open_jtalk phonemes (a Japanese HuBERT phoneme recogniser, CTC),
* ``pre_ph`` / ``post_ph`` / ``word_ph``  the phonemes the text before / after the word, and the word itself, have
               according to pyopenjtalk (the dictionary's own idea; it is the *context* that is used to cut the
               word out of ``ph``).

    python asr_cpu.py --jobs jobs.json --out results.jsonl --whisper DIR --ctc DIR [--threads 6] [--no-whisper]
    python asr_cpu.py --tokens texts.json --out tokens.jsonl      # no models: the words OpenJTalk finds in each text

``--tokens`` takes a list of ``{"id", "text"}`` and writes one line per text: ``{"id", "tokens": [[surface, reading,
part-of-speech], ...]}`` (reading in katakana, as the OpenJTalk dictionary has it). It is how ``readings_ng.py general``
learns which words a line has and how the dictionary reads them.

Needs the Qwen3-TTS venv (pyopenjtalk-plus, faster-whisper, transformers, torch, librosa, soundfile) and only
reads it: nothing is installed. **It never touches a GPU**: CUDA is hidden before torch is imported and both
models get ``device="cpu"`` (Whisper with ``compute_type="int8"``). Results are appended as they come, so a
second run with the same ``--out`` skips the jobs already done. Input is treated as hostile: at most
``MAX_JOBS`` jobs, 30 s of audio per clip, texts cut at ``MAX_TEXT`` characters.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys

os.environ["CUDA_VISIBLE_DEVICES"] = ""          # no GPU, whatever the library thinks
MAX_JOBS = 2000
MAX_TEXT = 400
MAX_SECONDS = 30
PUNCT = re.compile(r"[。、，．！？!?…‥・「」『』（）()［］\[\]〈〉《》｜\s　〜～―‐\-~☆♪“”\"'’：:；;]+")
RUBY = re.compile(r"[｜|]([^《｜|]+)《([^》]*)》|([一-鿿々]+)《([^》]*)》")


def plain(text: str) -> str:
    return RUBY.sub(lambda m: m.group(1) if m.group(1) is not None else m.group(3), text)


def g2p(jt, text: str) -> list[str]:
    t = PUNCT.sub("", plain(text))[:MAX_TEXT]
    if not t:
        return []
    try:
        return [p for p in jt.g2p(t).split() if p not in ("pau", "sil")]
    except Exception:  # noqa: BLE001  a text the analyser cannot read is no reason to stop
        return []


def tokens_mode(path: str, out_path: str) -> int:
    import pyopenjtalk  # noqa: WPS433

    with io.open(path, encoding="utf-8") as f:
        items = json.load(f)
    if not isinstance(items, list):
        print("texts must be a list", file=sys.stderr)
        return 2
    with io.open(out_path, "w", encoding="utf-8", newline="\n") as out:
        for it in items[:200_000]:
            if not isinstance(it, dict) or not isinstance(it.get("id"), str) or not isinstance(it.get("text"), str):
                continue
            toks = []
            # the analyser works best on a sentence at a time, without the marks that are not words
            for seg in re.split(r"[。！？!?…‥\s　「」『』（）()]+", it["text"][:MAX_TEXT]):
                if not seg:
                    continue
                try:
                    for w in pyopenjtalk.run_frontend(seg):
                        toks.append([str(w.get("string", "")), str(w.get("read", "")),
                                     str(w.get("pos", "")) + "/" + str(w.get("pos_group1", ""))])
                except Exception:  # noqa: BLE001  a text the analyser cannot read is no reason to stop
                    toks.append([seg, "", "error"])
            out.write(json.dumps({"id": it["id"], "tokens": toks}, ensure_ascii=False) + "\n")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs")
    ap.add_argument("--tokens")
    ap.add_argument("--out", required=True)
    ap.add_argument("--whisper")
    ap.add_argument("--ctc")
    ap.add_argument("--threads", type=int, default=6)
    ap.add_argument("--no-whisper", action="store_true")
    a = ap.parse_args(argv)
    if a.tokens:
        return tokens_mode(a.tokens, a.out)
    if not (a.jobs and a.whisper and a.ctc):
        print("--jobs, --whisper and --ctc are needed (or --tokens)", file=sys.stderr)
        return 2
    threads = max(1, min(8, a.threads))
    os.environ["OMP_NUM_THREADS"] = str(threads)
    os.environ["MKL_NUM_THREADS"] = str(threads)
    with io.open(a.jobs, encoding="utf-8") as f:
        jobs = json.load(f)
    if not isinstance(jobs, list):
        print("jobs must be a list", file=sys.stderr)
        return 2
    jobs = [j for j in jobs[:MAX_JOBS] if isinstance(j, dict) and isinstance(j.get("id"), str) and isinstance(j.get("wav"), str)]
    done = set()
    if os.path.isfile(a.out):
        with io.open(a.out, encoding="utf-8") as f:
            for line in f:
                try:
                    done.add(json.loads(line)["id"])
                except (ValueError, KeyError, TypeError):
                    pass
    todo = [j for j in jobs if j["id"] not in done]
    print(json.dumps({"jobs": len(jobs), "todo": len(todo)}), file=sys.stderr, flush=True)
    if not todo:
        return 0

    import numpy as np  # noqa: WPS433
    import pyopenjtalk  # noqa: WPS433
    import soundfile as sf  # noqa: WPS433
    import torch  # noqa: WPS433
    from transformers import AutoModelForCTC, AutoProcessor  # noqa: WPS433

    torch.set_num_threads(threads)
    proc = AutoProcessor.from_pretrained(a.ctc)
    model = AutoModelForCTC.from_pretrained(a.ctc).to("cpu").eval()
    inv = {v: k for k, v in proc.tokenizer.get_vocab().items()}
    pad = proc.tokenizer.pad_token_id
    wm = None
    if not a.no_whisper:
        from faster_whisper import WhisperModel  # noqa: WPS433

        wm = WhisperModel(a.whisper, device="cpu", compute_type="int8", cpu_threads=threads, num_workers=1)

    def phonemes(wav: str) -> list[str]:
        w, sr = sf.read(wav, always_2d=True)
        w = w.mean(axis=1)[: int(sr * MAX_SECONDS)]
        if sr != 16000:
            import librosa  # noqa: WPS433

            w = librosa.resample(w, orig_sr=sr, target_sr=16000)
        silence = np.zeros(6400)       # without silence around it the recogniser misses a clip's first sounds
        x = proc(np.concatenate([silence, w, silence]), sampling_rate=16000, return_tensors="pt").input_values
        with torch.no_grad():
            ids = model(x).logits.argmax(-1)[0].tolist()
        out, prev = [], None
        for i in ids:
            if i != prev and i != pad:
                out.append(inv.get(i, ""))
            prev = i
        return [p for p in out if p and p not in ("pau", "sil", "PAD", "UNK", "SOS", "EOS")]

    with io.open(a.out, "a", encoding="utf-8", newline="\n") as out:
        for n, j in enumerate(todo, 1):
            r = {"id": j["id"]}
            try:
                if not os.path.isfile(j["wav"]):
                    raise FileNotFoundError(j["wav"])
                r["ph"] = phonemes(j["wav"])
                r["pre_ph"] = g2p(pyopenjtalk, str(j.get("pre") or ""))
                r["post_ph"] = g2p(pyopenjtalk, str(j.get("post") or ""))
                r["word_ph"] = g2p(pyopenjtalk, str(j.get("word") or ""))
                if wm is not None:
                    segs, _ = wm.transcribe(j["wav"], language="ja", beam_size=5, condition_on_previous_text=False,
                                            without_timestamps=True)
                    r["whisper"] = "".join(s.text for s in segs)[:MAX_TEXT]
            except Exception as e:  # noqa: BLE001  one bad clip must not end the run
                r["error"] = f"{type(e).__name__}: {e}"
            out.write(json.dumps(r, ensure_ascii=False) + "\n")
            out.flush()
            if n % 10 == 0:
                print(json.dumps({"progress": n, "of": len(todo)}), file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    sys.exit(main())
