#!/usr/bin/env python3
"""A stand-in TTS wrapper for the bench tests: the CONTRACT.md protocol, no model.

Each job gets a WAV with a quiet tone (0.05 s per character). Words in the text change the behaviour:
FAIL → an error line; SILENT → a WAV of zeros; EMPTY → a WAV with no frames; NOISE → junk on stdout
first; SKIP → nothing said about the job; CRASH → exit 3 without the final line; HANG → sleep 60 s.
"""

import argparse
import json
import math
import os
import struct
import sys
import time
import wave


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def write_wav(path, seconds, rate=16000, silent=False):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    n = int(rate * seconds)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(struct.pack("<h", 0 if silent else int(3000 * math.sin(2 * math.pi * 220 * i / rate))) for i in range(n))
        w.writeframes(frames)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--jobs")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--device", default="cuda:0")
    a = ap.parse_args()
    if a.probe:
        emit({"engine": "fake", "version": "0", "commit": "", "torch": "", "cuda": False, "gpu": "", "sampleRate": 16000,
              "capabilities": {"clone": True}, "error": None})
        return 0
    with open(a.jobs, encoding="utf-8") as f:
        jobs = [json.loads(line) for line in f if line.strip()]
    sys.stderr.write("fake engine loading\n")
    emit({"progress": 0.0, "status": "loading"})
    ok = failed = 0
    for j in jobs:
        text = j.get("text", "")
        if "NOISE" in text:
            sys.stdout.buffer.write(b"\xff\xfe not json \x80\n")
            sys.stdout.write("plain text on stdout\n")
            sys.stdout.flush()
        if "HANG" in text:
            time.sleep(60)
        if "SKIP" in text:
            continue
        if "CRASH" in text:
            sys.stderr.write("simulated crash\n")
            sys.stderr.flush()
            os._exit(3)
        if "FAIL" in text:
            emit({"id": j["id"], "error": "fake failure"})
            failed += 1
            continue
        t0 = time.time()
        secs = 0.0 if "EMPTY" in text else max(0.2, 0.05 * len(text))
        write_wav(j["out"], secs, silent="SILENT" in text)
        emit({"id": j["id"], "out": j["out"], "sampleRate": 16000, "seconds": secs, "ok": True, "elapsed": round(time.time() - t0, 4),
              "seed": a.seed, "mode": "clone" if j.get("refAudio") else ("speaker:" + str(j.get("speaker")) if j.get("speaker") else "default")})
        ok += 1
    emit({"done": True, "ok": ok, "failed": failed, "loadSeconds": 0.01})
    return 0


if __name__ == "__main__":
    sys.exit(main())
