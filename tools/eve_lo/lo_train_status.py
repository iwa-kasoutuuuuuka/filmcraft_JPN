#!/usr/bin/env python3
"""Status file for a Style-Bert-VITS2 training run (no TensorBoard UI needed).

Every --every seconds it reads the run's TensorBoard event files (scalars the engine writes: loss/g/mel,
loss/g/total, loss/d/total, ...), the saved checkpoints and nvidia-smi, and rewrites a small Markdown file:
step, epoch, steps/s, ETA, last losses, last checkpoint, VRAM. It stops when the training process is gone
(--pid) or after the last step. Read-only towards the run.

    python lo_train_status.py --models DATASET/p1_kyo/models --assets SBV2/model_assets/lo_p1_kyo
        --steps-per-epoch 28 --epochs 200 --out OUT/p1/status.md [--pid 1234] [--every 60] [--once]
"""

from __future__ import annotations

import argparse
import glob
import io
import os
import re
import subprocess
import sys
import time

TAGS = ("loss/g/mel", "loss/g/total", "loss/d/total", "loss/g/dur", "loss/g/kl", "loss/g/fm")


def scalars(models_dir):
    """tag -> [(step, value)] from the newest event file of the run (empty when tensorboard is missing)."""
    try:
        from tensorboard.backend.event_processing.event_accumulator import EventAccumulator  # noqa: WPS433
    except Exception:  # noqa: BLE001
        return {}
    files = sorted(glob.glob(os.path.join(models_dir, "events.out.tfevents.*")), key=os.path.getmtime)
    out = {}
    for f in files[-1:]:
        try:
            ea = EventAccumulator(f, size_guidance={"scalars": 0})
            ea.Reload()
            for t in TAGS:
                if t in ea.Tags().get("scalars", []):
                    out[t] = [(e.step, float(e.value)) for e in ea.Scalars(t)]
        except Exception:  # noqa: BLE001  a half-written event file is read next time
            pass
    return out


def vram():
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=20)
        u, t, g = [x.strip() for x in r.stdout.strip().splitlines()[0].split(",")]
        return f"{u} / {t} MiB, GPU {g} %"
    except Exception:  # noqa: BLE001
        return "?"


def alive(pid):
    if not pid:
        return True
    try:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True, timeout=20)
        return any(len(f) > 1 and f[1].strip('"') == str(pid) for f in (ln.split(",") for ln in r.stdout.splitlines()))
    except Exception:  # noqa: BLE001
        return True


def fmt_s(s):
    s = max(0, int(s))
    return f"{s // 3600} h {s % 3600 // 60:02d} min"


def render(a, sc, t0, first):
    mel = sc.get("loss/g/mel", [])
    step = mel[-1][0] if mel else 0
    # the engine's bucket sampler pads batches, so its epochs are longer than lines/batch: learn the real
    # steps per epoch from the newest checkpoint name (<model>_e<epoch>_s<step>.safetensors)
    for f in sorted(glob.glob(os.path.join(a.assets, "*.safetensors")), key=os.path.getmtime)[-1:]:
        m = re.search(r"_e(\d+)_s(\d+)\.safetensors$", f)
        if m and int(m.group(1)) > 0:
            a.steps_per_epoch = max(a.steps_per_epoch, round(int(m.group(2)) / int(m.group(1))))
    total = a.steps_per_epoch * a.epochs
    now = time.time()
    rate = None
    if first and step > first[0]:
        rate = (step - first[0]) / max(1.0, now - first[1])
    ckpts = sorted(glob.glob(os.path.join(a.assets, "*.safetensors")), key=os.path.getmtime)
    run = os.path.basename(os.path.dirname(os.path.normpath(a.models)))
    lines = [f"# 学習の状況 ({run})", "",
             f"- 更新: {time.strftime('%Y-%m-%d %H:%M:%S')}",
             f"- 歩数: {step} / {total} (epoch {step // max(1, a.steps_per_epoch)} / {a.epochs})",
             f"- 速さ: {rate:.2f} 歩/秒" if rate else "- 速さ: (計測中)",
             f"- 残り(推定): {fmt_s((total - step) / rate)}" if rate else "- 残り(推定): ?",
             f"- 経過: {fmt_s(now - t0)}",
             f"- VRAM: {vram()}",
             f"- 最後のチェックポイント: {os.path.basename(ckpts[-1]) if ckpts else '(まだ無い)'} ({len(ckpts)} 個)", "",
             "| 歩数 | mel | g total | d total | dur | kl |", "|---:|---:|---:|---:|---:|---:|"]
    by = {t: dict(v) for t, v in sc.items()}
    steps = sorted({s for s, _ in mel})[-10:]
    for s in steps:
        def g(t):
            v = by.get(t, {}).get(s)
            return f"{v:.3f}" if v is not None else ""
        lines.append(f"| {s} | {g('loss/g/mel')} | {g('loss/g/total')} | {g('loss/d/total')} | {g('loss/g/dur')} | {g('loss/g/kl')} |")
    if len(mel) >= 4:
        k = max(1, len(mel) // 10)
        a0 = sum(v for _, v in mel[:k]) / k
        a1 = sum(v for _, v in mel[-k:]) / k
        lines += ["", f"mel 損失: 始め {a0:.2f} → いま {a1:.2f}"]
    return "\n".join(lines) + "\n", step, total


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", required=True)
    ap.add_argument("--assets", required=True)
    ap.add_argument("--steps-per-epoch", type=int, required=True)
    ap.add_argument("--epochs", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--every", type=int, default=60)
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args(argv)
    t0, first = time.time(), None
    while True:
        sc = scalars(a.models)
        mel = sc.get("loss/g/mel", [])
        if mel and first is None:
            first = (mel[-1][0], time.time())
        text, step, total = render(a, sc, t0, first)
        done = step >= total or not alive(a.pid)
        if done:
            text += "\n**終了** (" + ("最後の歩数に到達" if step >= total else "学習のプロセスが終わった") + ")\n"
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        tmp = a.out + ".tmp"
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, a.out)
        if done or a.once:
            return 0
        time.sleep(max(10, a.every))


if __name__ == "__main__":
    sys.exit(main())
