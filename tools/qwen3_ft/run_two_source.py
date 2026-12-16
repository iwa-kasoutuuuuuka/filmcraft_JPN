#!/usr/bin/env python3
"""Two-source (Burst + TFA) data stage and CPU training for the EVE v2 voices, one script, resumable. Personal study.

Stages (each is skipped when its output exists, so a second run continues where the first stopped):
  1 wait    the CPU ASR check of the TFA meta (lo_train_data.py asr, started by hand) is complete
  2 merge   lo_train_data.py rejudge  (the cached ASR results -> meta.jsonl)
  3 build   build_dataset.py (--require-asr, 1..15 s) for the TFA rows
  4 prepare finetune_cpu.py prepare (audio -> codes, CPU)
  5 styles  design_styles.py (Burst rows reused from the finished KOJB/MARB runs, read only)
  6 train   finetune_cpu.py train (recipe D, CPU, --resume when a resume.pt exists), koj then mar
Progress goes to STATUS (a Markdown file) and the log. Nothing is written inside the repository.

    python -I -X utf8 tools/qwen3_ft/run_two_source.py --codes koj,mar [--stages wait,merge,build,prepare,styles,train]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time

REPO = os.path.normcase(os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
PY = os.path.join(REPO, "tools", "qwen3-tts", ".venv", "Scripts", "python.exe")
T = os.path.join(REPO, "tools", "qwen3_ft")
QB = "D:/Gtemp/qwen_ft"
CFG = {
    "koj": {"up": "KOJ", "burst": f"{QB}/KOJB", "tfa": f"{QB}/tfa_koj", "data": f"{QB}/ft2_data/KOJ_tfa", "out": f"{QB}/KOJC", "name": "koj"},
    "mar": {"up": "MAR", "burst": f"{QB}/MARB", "tfa": f"{QB}/tfa_mar", "data": f"{QB}/ft2_data/MAR_tfa", "out": f"{QB}/MARC", "name": "mar"},
}
STATUS = "E:/filmcraft_JPN/eve_out_v2/ft2/STATUS.md"
LOG = "E:/filmcraft_JPN/eve_out_v2/ft2/pipeline.log"
RUN = "run_E"
EPOCHS = 4


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def log(msg: str) -> None:
    line = f"[{now()}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def set_status(stage: str, detail: str = "") -> None:
    """Rewrite the head of STATUS.md between the markers; the rest of the file is kept."""
    head = f"<!--auto-->\n現在の工程: {stage}\n最終更新: {now()}(PC の時計)\n{detail}\n<!--/auto-->"
    try:
        s = open(STATUS, encoding="utf-8").read()
    except OSError:
        s = ""
    if "<!--auto-->" in s:
        s = re.sub(r"<!--auto-->.*?<!--/auto-->", lambda m: head, s, flags=re.S)
    else:
        s = head + "\n\n" + s
    with open(STATUS, "w", encoding="utf-8") as f:
        f.write(s)


def run(args: list[str], what: str, env_extra: dict | None = None) -> int:
    log("run: " + what)
    env = dict(os.environ, PYTHONUTF8="1", CUDA_VISIBLE_DEVICES="")
    env.update(env_extra or {})
    with open(LOG, "a", encoding="utf-8") as lf:
        p = subprocess.run([PY] + args, cwd=REPO, env=env, stdout=lf, stderr=subprocess.STDOUT)
    log(f"exit {p.returncode}: {what}")
    return p.returncode


def count_lines(path: str) -> int:
    try:
        with open(path, encoding="utf-8") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


def n_jobs(c: dict) -> int:
    n = 0
    try:
        for line in open(f"{c['tfa']}/dataset/meta.jsonl", encoding="utf-8"):
            d = json.loads(line)
            if not d.get("exclude") and d.get("wav"):
                n += 1
    except (OSError, ValueError):
        pass
    return n


def stage_wait(code: str, c: dict, max_h: float = 12.0) -> bool:
    cache = f"{c['tfa']}/asr_cache/asr_{c['up']}.jsonl"
    # other shards (asr_<CODE>_*.jsonl) count too
    need = n_jobs(c)
    t0 = time.time()
    while time.time() - t0 < max_h * 3600:
        done = set()
        d = f"{c['tfa']}/asr_cache"
        for fn in os.listdir(d) if os.path.isdir(d) else ():
            if fn.startswith(f"asr_{c['up']}") and fn.endswith(".jsonl"):
                for line in open(os.path.join(d, fn), encoding="utf-8"):
                    try:
                        done.add(json.loads(line)["id"])
                    except (ValueError, KeyError):
                        pass
        set_status(f"1 TFA の ASR 照合を待機({code}: {len(done)}/{need})", "CPU の ASR 照合(別プロセス)の完了を待っています。")
        if need and len(done) >= need:
            time.sleep(120)   # let the ASR parent finish its own merge
            return True
        time.sleep(120)
    return False


def train_progress(c: dict, code: str, total_hint: int) -> str:
    p = f"{c['out']}/{RUN}/train_log.jsonl"
    last = None
    try:
        for line in open(p, encoding="utf-8"):
            last = line
    except OSError:
        return "学習開始前"
    try:
        d = json.loads(last)
    except (TypeError, ValueError):
        return "学習開始前"
    return f"{code}: ステップ {d['step']}/{d['of']}(エポック {d['epoch'] + 1}/{EPOCHS})、損失 {d['loss']}、経過 {d['s'] // 60} 分"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--codes", default="koj,mar")
    ap.add_argument("--stages", default="wait,merge,build,prepare,styles,train")
    ap.add_argument("--threads", type=int, default=16)
    ap.add_argument("--min-rows", type=int, default=600, help="stop before training when a speaker has fewer rows")
    a = ap.parse_args()
    stages = a.stages.split(",")
    codes = [x for x in a.codes.split(",") if x in CFG]
    for code in codes:
        c = CFG[code]
        os.makedirs(c["data"], exist_ok=True)
        os.makedirs(c["out"], exist_ok=True)
    # data stages for every speaker first, then training one speaker after the other
    for code in codes:
        c = CFG[code]
        if "wait" in stages and not os.path.exists(f"{c['data']}/raw.jsonl"):
            if not stage_wait(code, c):
                set_status("停止: ASR 照合が 12 時間たっても終わらない", code)
                return 3
        if "merge" in stages and not os.path.exists(f"{c['data']}/raw.jsonl"):
            if run(["-X", "utf8", "tools/eve_lo/lo_train_data.py", "rejudge", "--out", c["tfa"]], f"{code} rejudge") != 0:
                set_status("停止: ASR 結果の統合に失敗", code)
                return 4
        if "build" in stages and not os.path.exists(f"{c['data']}/raw.jsonl"):
            set_status(f"2 学習セット作り({code})")
            if run(["-X", "utf8", f"{T}/build_dataset.py", "--meta", f"{c['tfa']}/dataset/meta.jsonl", "--wavs", f"{c['tfa']}/dataset/wavs",
                    "--code", c["up"], "--out", c["data"], "--require-asr", "--min-s", "1.0", "--max-s", "15.0"], f"{code} build_dataset") != 0:
                set_status("停止: build_dataset が失敗", code)
                return 5
        if "prepare" in stages and not os.path.exists(f"{c['data']}/train.jsonl"):
            set_status(f"2 音声のコード化({code}、CPU)")
            if run(["-I", "-X", "utf8", f"{T}/finetune_cpu.py", "prepare", "--data", f"{c['data']}/raw.jsonl", "--out", f"{c['data']}/train.jsonl",
                    "--device", "cpu"], f"{code} prepare", {"OMP_NUM_THREADS": str(a.threads)}) != 0:
                set_status("停止: prepare が失敗", code)
                return 6
        if "styles" in stages and not os.path.exists(f"{c['out']}/train.jsonl"):
            set_status(f"2 スタイル設計({code})")
            if run(["-X", "utf8", f"{T}/design_styles.py", "--raw", f"{c['burst']}/raw.jsonl.neutral.jsonl", f"{c['data']}/raw.jsonl",
                    "--train", f"{c['burst']}/train.jsonl.neutral.jsonl", f"{c['data']}/train.jsonl", "--src", "burst", "tfa",
                    "--out", c["out"], "--k", "4"], f"{code} design_styles") != 0:
                set_status("停止: design_styles が失敗", code)
                return 7
    if "train" not in stages:
        set_status("データ準備まで完了(学習は未実行)")
        return 0
    for code in codes:
        c = CFG[code]
        rows = count_lines(f"{c['out']}/train.jsonl")
        if rows < a.min_rows:
            set_status(f"停止: {code} の学習行が {rows} 本(下限 {a.min_rows})。利用者の確認待ち")
            return 8
        if os.path.exists(f"{c['out']}/{RUN}/checkpoint-epoch-{EPOCHS - 1}/model.safetensors"):
            log(f"{code}: training already finished")
            continue
        out = f"{c['out']}/{RUN}"
        os.makedirs(out, exist_ok=True)
        args = ["-I", "-X", "utf8", f"{T}/finetune_cpu.py", "train", "--data", f"{c['out']}/train.jsonl", "--out", out, "--name", c["name"],
                "--epochs", str(EPOCHS), "--ref-mode", "style", "--style-gain", "3", "--learn-styles", "--style-lr", "1e-3",
                "--threads", str(a.threads), "--save-full-epochs", str(EPOCHS - 1), "--save-lora-epochs", "1,2", "--save-every", "5"]
        if os.path.exists(f"{out}/resume.pt"):
            args.append("--resume")
        set_status(f"3 学習中({code})", train_progress(c, code, 0))
        log(f"train {code}: {rows} rows")
        with open(LOG, "a", encoding="utf-8") as lf:
            env = dict(os.environ, PYTHONUTF8="1", CUDA_VISIBLE_DEVICES="", OMP_NUM_THREADS=str(a.threads))
            p = subprocess.Popen([PY] + args, cwd=REPO, env=env, stdout=lf, stderr=subprocess.STDOUT)
            while p.poll() is None:
                set_status(f"3 学習中({code})", train_progress(c, code, 0))
                time.sleep(120)
        log(f"train {code} exit {p.returncode}")
        if p.returncode != 0:
            set_status(f"停止: {code} の学習が異常終了(コード {p.returncode})。pipeline.log を見る。再実行で resume から続く", train_progress(c, code, 0))
            return 9
    set_status("学習完了(小次郎 KOJC・まりな MARC)。次: 聞き比べ(GPU が空いてから合成)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
