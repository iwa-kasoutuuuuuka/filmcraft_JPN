#!/usr/bin/env python3
"""Apply a voice post-processing recipe to many WAVs in one process (the `fx` stage of lo_series_run.py).

    python lo_fx_batch.py --jobs jobs.json --fx machine-strong --filter "volume=3dB,alimiter=limit=0.891:level=false"

jobs.json: [{"in": "<synthesized wav>", "out": "<processed wav>"}, ...]. Each line: the "machine voice" recipe of
lo_snake_voice.py (`FX[name]`, numpy/scipy, deterministic), then, when --filter is given, that ffmpeg audio filter
chain (the user's C2+ recipe: +3 dB and a limiter; voices/snake_design/variants.json, variant C2up). The input is
never written; the output goes to a temporary name first and is renamed when complete. Prints one JSON line
{"done": n, "failed": [{"in", "error"}]}. Needs the Qwen3-TTS venv (numpy, scipy, soundfile) and ffmpeg on PATH (an
external tool of this personal pipeline, not part of the product).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import lo_snake_voice as SV  # noqa: E402

MAX_JOBS = 20_000
MAX_WAV = 256 * 1024 * 1024


def one(src: str, dst: str, fx: str, filt: str | None, ffmpeg: str) -> str:
    """'' or why it failed."""
    if not os.path.isfile(src) or os.path.getsize(src) > MAX_WAV:
        return "no input (or too large)"
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    stage1 = dst + ".fx.wav"
    part = dst + ".part.wav"
    try:
        x, sr = SV.read_wav(src)
        if not len(x) or not sr:
            return "empty input"
        SV.write_wav(stage1, SV.apply_fx(x, sr, fx), sr)
        if filt:
            p = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", stage1, "-af", filt,
                                "-c:a", "pcm_s16le", part], capture_output=True, timeout=300)
            if p.returncode != 0 or not os.path.isfile(part):
                return "ffmpeg: " + p.stderr.decode("utf-8", errors="replace")[-300:]
            os.replace(part, dst)
        else:
            os.replace(stage1, dst)
        return ""
    except Exception as e:  # noqa: BLE001  one bad file fails that file, not the batch
        return f"{type(e).__name__}: {e}"
    finally:
        for t in (stage1, part):
            try:
                if os.path.isfile(t):
                    os.remove(t)
            except OSError:
                pass


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--jobs", required=True)
    ap.add_argument("--fx", required=True, choices=sorted(SV.FX))
    ap.add_argument("--filter", default=None)
    ap.add_argument("--ffmpeg", default="ffmpeg")
    a = ap.parse_args(argv)
    try:
        with io.open(a.jobs, encoding="utf-8") as f:
            jobs = json.load(f)
    except (OSError, ValueError) as e:
        print(f"{a.jobs}: {e}", file=sys.stderr)
        return 2
    jobs = [j for j in (jobs if isinstance(jobs, list) else [])[:MAX_JOBS]
            if isinstance(j, dict) and isinstance(j.get("in"), str) and isinstance(j.get("out"), str)]
    done, failed = 0, []
    for j in jobs:
        why = one(j["in"], j["out"], a.fx, a.filter, a.ffmpeg)
        if why:
            failed.append({"in": j["in"], "error": why})
        else:
            done += 1
    print(json.dumps({"done": done, "failed": failed}, ensure_ascii=False))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
