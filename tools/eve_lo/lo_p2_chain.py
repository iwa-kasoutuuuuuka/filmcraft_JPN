#!/usr/bin/env python3
"""Detached chain for the Style-Bert-VITS2 pilots of EVE The Lost One: finishes P1-KEN's listening page, prepares
and trains P2 (all speakers), then builds P2's listening pages. Nothing waits for an interactive session.

    start (detached):  powershell Start-Process <python> -ArgumentList "-X utf8 lo_p2_chain.py" -WindowStyle Hidden

Steps (each skipped when its result is already there, so the chain can be started again):
  1. wait until no other `lo_train_data.py asr` runs; `asr` again (clips that failed, e.g. YUJ's out-of-memory),
     `g2p`, `report`
  2. wait until P1-KEN's training has ended; P1-KEN listening set: synthesis (GPU), C2+ FX, measure, page
  3. `lists --pilot p2_all` (batch 4, or 2 when another job holds more than 3 GB of VRAM), train P2
     (lo_sbv2_train.ps1 -AllowShared)
  4. P2 listening pages for the 20 Kyoko lines and the 20 Snake/Kenjo lines + per-style statistics -> p2\\listen.html
Log: G:/Gtemp/lostone_train/chain.log; short state: E:/filmcraft_JPN/lostone_out/train/p2/chain.md.
Never kills a process; GPU steps start only when the VRAM used by others is below the limit.
"""

from __future__ import annotations

import io
import json
import math
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import lo_train_data as TD  # noqa: E402

SBV2_PY = "G:/Gtemp/sbv2/.venv/Scripts/python.exe"
QWEN_PY = TD.QWEN_PY
WORK = TD.OUT
PUB = TD.PUBLISH
LOG = os.path.join(WORK, "chain.log")
STATE = os.path.join(PUB, "p2", "chain.md")
EVAL = os.path.join(HERE, "lo_sbv2_eval.py")
SYNTH = os.path.join(HERE, "lo_sbv2_synth.py")
TRAIN_PS1 = os.path.join(HERE, "lo_sbv2_train.ps1")
FOREIGN_LIMIT_MIB = 6500
REFBANK = "R:/lostone/refbank/synth/ep01"
_steps = []


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    with io.open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    _steps.append(line)
    try:
        TD.write_text(STATE, "# P2 の連鎖の状況\n\n" + "\n".join(f"- {s}" for s in _steps[-40:]) + "\n")
    except OSError:
        pass


def run(cmd, env=None, cwd=None):
    log("run: " + " ".join(str(c) for c in cmd)[:300])
    e = dict(os.environ, PYTHONUTF8="1", **(env or {}))
    r = subprocess.call([str(c) for c in cmd], env=e, cwd=cwd)
    log(f"exit {r}")
    return r


def procs(pattern):
    """Command lines of running processes that contain `pattern` (PowerShell CIM; empty on error)."""
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*" + pattern.replace("'", "") +
          "*' -and $_.ProcessId -ne $PID } | ForEach-Object { $_.ProcessId }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=60)
        return [x for x in r.stdout.split() if x.strip().isdigit() and int(x) != os.getpid()]
    except (OSError, subprocess.SubprocessError):
        return []


def wait_gone(pattern, what):
    first = True
    while True:
        p = [x for x in procs(pattern) if x]
        # the PowerShell query itself and this chain contain the pattern in their command lines only when quoted
        if not p:
            return
        if first:
            log(f"waiting for {what} ({len(p)} processes)")
            first = False
        time.sleep(60)


def vram_used():
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=30)
        return int(r.stdout.strip().splitlines()[0])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return 99999


def wait_gpu(limit=FOREIGN_LIMIT_MIB):
    first = True
    while vram_used() > limit:
        if first:
            log(f"waiting for the GPU (used {vram_used()} MiB > {limit})")
            first = False
        time.sleep(60)


def eval_cmd(*args, py=QWEN_PY):
    return [py, "-X", "utf8", EVAL] + list(args)


def step_data():
    wait_gone("lo_train_data.py asr", "the running ASR check")
    run([SBV2_PY, "-X", "utf8", os.path.join(HERE, "lo_train_data.py"), "asr", "--threads", "4"],
        env={"CUDA_VISIBLE_DEVICES": ""})
    run([SBV2_PY, "-X", "utf8", os.path.join(HERE, "lo_train_data.py"), "g2p"], env={"CUDA_VISIBLE_DEVICES": ""})
    run([sys.executable, "-X", "utf8", os.path.join(HERE, "lo_train_data.py"), "report"])


def step_ken():
    d = os.path.join(PUB, "p1_ken")
    wait_gone("p1_ken\\config.json", "P1-KEN training")
    if not os.path.isfile(os.path.join(d, "listen.html")):
        wait_gpu()
        run([SBV2_PY, "-X", "utf8", SYNTH, "--jobs", os.path.join(d, "jobs_p1ken.jsonl"),
             "--model", "G:/Gtemp/sbv2/model_assets/lo_p1_ken", "--device", "cuda"])
    # CPU part in the background: FX (C2+), measure, page
    cpu = (f'"{QWEN_PY}" -X utf8 "{EVAL}" fx --dir "{d}" --fx machine-strong --fx-from p1ken_emo && '
           f'"{QWEN_PY}" -X utf8 "{EVAL}" measure --dir "{d}" --tags p1ken --extra p1ken_emo_w5,p1ken_emo_fx --fmin 60 && '
           f'"{QWEN_PY}" -X utf8 "{EVAL}" html --dir "{d}" --tags p1ken --extra p1ken_emo_w5,p1ken_emo_fx --who "見城(スネーク)" '
           f'--clone-name "Qwen3 複製 ken-S4(録音の行は本物の録音)" --title "P1-KEN = 見城だけ 107 本 5.8 分、200 エポック"')
    log("P1-KEN page (CPU, background): " + cpu[:200])
    return subprocess.Popen(cpu, shell=True, env=dict(os.environ, CUDA_VISIBLE_DEVICES="", OMP_NUM_THREADS="2", PYTHONUTF8="1"))


def step_p2():
    ds = os.path.join(WORK, "dataset", "p2_all")
    assets = "G:/Gtemp/sbv2/model_assets/lo_p2_all"
    done = os.path.isdir(assets) and any(f.endswith(".safetensors") for f in os.listdir(assets)) and \
        os.path.isfile(os.path.join(assets, "style_vectors.npy"))
    if done:
        log("P2 already trained")
        return 0
    wait_gpu()
    batch = 2 if vram_used() > 3000 else 4
    run([sys.executable, "-X", "utf8", os.path.join(HERE, "lo_train_data.py"), "lists", "--pilot", "p2_all",
         "--batch", str(batch), "--epochs", "20"])
    rep = TD.load_json(os.path.join(WORK, "lists_report.json"), {}) or {}
    log("P2 lists: " + json.dumps(rep.get("p2_all", {}), ensure_ascii=False)[:600])
    rc = run(["powershell", "-ExecutionPolicy", "Bypass", "-File", TRAIN_PS1, "-Pilot", "p2_all", "-AllowShared",
              "-MaxForeignMiB", str(FOREIGN_LIMIT_MIB)])
    return rc


def copy_set(src, dst, keep):
    os.makedirs(os.path.join(dst, "wav"), exist_ok=True)
    for f in ("lines.json",):
        shutil.copyfile(os.path.join(src, f), os.path.join(dst, f))
    m = TD.load_json(os.path.join(src, "measure.json"), {}) or {}
    TD.write_text(os.path.join(dst, "measure.json"),
                  json.dumps({k: v for k, v in m.items() if k.split("/")[0] in keep or k.startswith("clone/")},
                             ensure_ascii=False, indent=1) + "\n")
    for f in os.listdir(os.path.join(src, "wav")):
        if any(f.startswith(k + "_") for k in keep):
            t = os.path.join(dst, "wav", f)
            if not os.path.isfile(t):
                shutil.copyfile(os.path.join(src, "wav", f), t)


def style_stats(d, tags):
    """Per emotion label: median |Δpitch| (semitones) of the emotion style against its own model's Neutral."""
    m = TD.load_json(os.path.join(d, "measure.json"), {}) or {}
    lines = {l["id"]: l for l in TD.load_json(os.path.join(d, "lines.json"), []) or []}
    out = {}
    for neutral, emo in tags:
        per = {}
        for key, r in m.items():
            k, i = key.split("/", 1)
            if k != emo or i not in lines:
                continue
            n = m.get(f"{neutral}/{i}", {})
            try:
                df = 12 * math.log2(float(r["f0_med_hz"]) / float(n["f0_med_hz"]))
                dr = float(r["range_st"]) - float(n["range_st"])
            except (KeyError, TypeError, ValueError, ZeroDivisionError):
                continue
            per.setdefault(lines[i]["emotion"], []).append((df, dr))
        out[emo] = {e: {"n": len(v), "d_f0_st": round(sorted(abs(a) for a, _ in v)[len(v) // 2], 2),
                        "d_range_st": round(sorted(abs(b) for _, b in v)[len(v) // 2], 2)} for e, v in per.items()}
    return out


def step_p2_eval():
    p2 = os.path.join(PUB, "p2")
    sets = [("kyo", os.path.join(PUB, "p1"), "KYO", "杏子", ["p1_neutral", "p1_emo"], "p1_neutral",
             {"refbank": REFBANK}, "Qwen3 複製(いまの第1話)", 120),
            ("ken", os.path.join(PUB, "p1_ken"), "KEN", "見城(スネーク)", ["p1ken_neutral", "p1ken_emo"], "p1ken_neutral",
             {}, "Qwen3 複製 ken-S4(録音の行は本物の録音)", 60)]
    stats = {}
    for name, src, spk, who, keep, own_neutral, dirs, clone_name, fmin in sets:
        d = os.path.join(p2, name)
        copy_set(src, d, keep)
        run(eval_cmd("jobs", "--dir", d, "--tag", "p2", "--speaker", spk, "--weights", "5", py=sys.executable))
        wait_gpu()
        run([SBV2_PY, "-X", "utf8", SYNTH, "--jobs", os.path.join(d, "jobs_p2.jsonl"),
             "--model", "G:/Gtemp/sbv2/model_assets/lo_p2_all", "--device", "cuda"])
        extra = ",".join(keep + ["p2_emo_w5"] + list(dirs))
        names = json.dumps({"refbank": "Qwen3 refbank v2(感情ごとの参照)", keep[0]: keep[0].split("_")[0].upper() + " Neutral",
                            keep[1]: keep[1].split("_")[0].upper() + " 感情スタイル"}, ensure_ascii=False)
        common = ["--dir", d, "--tags", "p2", "--extra", extra, "--extra-dirs", json.dumps(dirs)]
        run(eval_cmd("measure", *common, "--fmin", str(fmin)), env={"CUDA_VISIBLE_DEVICES": "", "OMP_NUM_THREADS": "2"})
        st = style_stats(d, [(own_neutral, keep[1]), ("p2_neutral", "p2_emo"), ("p2_neutral", "p2_emo_w5")])
        stats[name] = st
        rows = "".join(f"<tr><td>{emo}</td><td>{e}</td><td>{v['n']}</td><td>{v['d_f0_st']}</td><td>{v['d_range_st']}</td></tr>"
                       for emo, per in st.items() for e, v in sorted(per.items()))
        note = ("<h2>スタイルごとの差(自分のモデルの Neutral と比べた差の絶対値の中央値)</h2><table><tr><th>列</th><th>感情</th>"
                "<th>行</th><th>高さ(半音)</th><th>音域(半音)</th></tr>" + rows + "</table>")
        run(eval_cmd("html", *common, "--who", who, "--clone-name", clone_name, "--extra-names", names,
                     "--title", "P2 = 全員の多話者モデル", "--note", note))
    TD.write_text(os.path.join(p2, "style_stats.json"), json.dumps(stats, ensure_ascii=False, indent=1) + "\n")
    TD.write_text(os.path.join(p2, "listen.html"),
                  "<!doctype html><meta charset=utf-8><title>P2 聞き比べ</title><style>body{font-family:sans-serif;margin:16px}</style>"
                  "<h1>P2(全員の多話者モデル)の聞き比べ</h1><ul><li><a href='kyo/listen.html'>杏子 20 行</a></li>"
                  "<li><a href='ken/listen.html'>見城(スネーク)20 行</a></li></ul>"
                  "<p>スタイルごとの数字: style_stats.json(P1 / P1-KEN の感情スタイルと、P2 の強さ 1.6 前後・5 を比べる)</p>\n")
    log("P2 pages written: " + os.path.join(p2, "listen.html"))


def main():
    os.makedirs(os.path.join(PUB, "p2"), exist_ok=True)
    log("chain started")
    step_data()
    ken = step_ken()
    rc = step_p2()
    if ken is not None:
        ken.wait()
        log(f"P1-KEN page done (exit {ken.returncode})")
    if rc == 0:
        step_p2_eval()
    log("chain finished" + ("" if rc == 0 else f" (P2 training exit {rc})"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
