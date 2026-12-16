#!/usr/bin/env python3
"""Wait for a free GPU, AI-upscale (4x-UltraSharp) every Lost One scene picture + variant, check, then swap in.

    python tools/eve_lo/lo_ai_run.py            # waits (polls every 4 min) until no series_run / filmcraft_tts process
                                                # and the GPU memory in use is low, then does everything in one process

Steps: build into <assets>_ai_stage (variants: AI base once, each variant AI-upscaled, only its part box pasted onto the AI
base, feathered), run `check` against the stage, and only if it passes (the one known uncalled movie aside) rename
scenes -> scenes_lanczos, stage/scenes -> scenes, and replace index.json / check.json / overlay samples. Log: ai_run.log.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = "E:/filmcraft_JPN/lostone_out/assets"
STAGE = "E:/filmcraft_JPN/lostone_out/assets_ai_stage"
LOG = os.path.join(ASSETS, "ai_run.log")


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    try:
        print(line, flush=True)
    except UnicodeEncodeError:  # stdout redirected with a legacy code page
        print(line.encode("ascii", "replace").decode("ascii"), flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def gpu_busy() -> bool:
    ps = subprocess.run(["powershell", "-NoProfile", "-Command",
                         "@(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object "
                         "{ $_.CommandLine -match 'filmcraft_tts|tts_readings.py check|asr_cpu' }).Count"],
                        # only GPU users count: a series_run that is only exporting (CPU) must not block us
                        capture_output=True).stdout.decode("utf-8", "replace").strip()
    if ps and ps != "0":
        return True
    try:
        used = int(subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                                  capture_output=True).stdout.decode().split()[0])
        return used > 6000
    except Exception:  # noqa: BLE001
        return True


def run(args, env_extra):
    env = dict(os.environ, **env_extra, PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, "-I", os.path.join(HERE, "lo_assets.py")] + args, env=env,
                          capture_output=True).stdout.decode("utf-8", "replace")


def main():
    env = {"LO_OUT": STAGE, "LO_DEVICE": "cuda"}
    if "--check-only" in sys.argv and os.path.isdir(os.path.join(STAGE, "scenes")):
        # the stage was built by an earlier run that stopped before the check
        t_build = 786.0
        os.makedirs(os.path.join(STAGE, "samples"), exist_ok=True)
        log("check-only: reusing the built stage")
    else:
        t_wait = time.time()
        while gpu_busy():
            time.sleep(240)
        log(f"GPU free after {time.time() - t_wait:.0f} s of waiting")
        shutil.rmtree(STAGE, ignore_errors=True)
        shutil.rmtree("R:/lostone/assets/scenes_ai", ignore_errors=True)
        os.makedirs(os.path.join(STAGE, "samples"), exist_ok=True)
        t0 = time.time()
        out = run(["variants", "--upscale", "esrgan"], env)
        t_build = time.time() - t0
        log(f"build {t_build:.0f} s\n" + out[-1500:])
    t0 = time.time()
    out = run(["check"], env)
    log(f"check {time.time() - t0:.0f} s\n" + out[-2500:])
    with open(os.path.join(STAGE, "check.json"), encoding="utf-8") as f:
        chk = json.load(f)
    only_known = all(p.get("kind") == "movie" and p.get("file") == "None" for p in chk["reference_problems"])
    if chk["variant_problems"] or not only_known or chk["variant_stats"]["outside_ok"] != chk["variant_stats"]["variants_checked"]:
        log("CHECK FAILED - nothing swapped; stage kept at " + STAGE)
        return 1
    # sample crops: Lanczos vs AI (before the swap, the Lanczos set is still ASSETS/scenes)
    from PIL import Image, ImageDraw
    for n, (name, box) in enumerate([("SCEN000_0034", (40, 30, 360, 230)), ("SCEN000_0034_a", (140, 60, 460, 260))], 1):
        a = Image.open(os.path.join(ASSETS, "scenes", name + ".png")).convert("RGB").crop(box)
        b = Image.open(os.path.join(STAGE, "scenes", name + ".png")).convert("RGB").crop(box)
        w, h = a.size
        s = Image.new("RGB", (w * 2 + 6, h + 16), (30, 30, 30))
        s.paste(a, (0, 16))
        s.paste(b, (w + 6, 16))
        d = ImageDraw.Draw(s)
        d.text((4, 2), "Lanczos x4 (old)", fill=(255, 255, 255))
        d.text((w + 10, 2), "4x-UltraSharp (new)", fill=(255, 255, 255))
        s.save(os.path.join(STAGE, "samples", f"ai_{n}_{name}.png"))
    # swap
    os.replace(os.path.join(ASSETS, "scenes"), os.path.join(ASSETS, "scenes_lanczos"))
    os.replace(os.path.join(STAGE, "scenes"), os.path.join(ASSETS, "scenes"))
    shutil.copyfile(os.path.join(ASSETS, "index.json"), os.path.join(ASSETS, "index_lanczos.json"))
    shutil.copyfile(os.path.join(STAGE, "index.json"), os.path.join(ASSETS, "index.json"))
    shutil.copyfile(os.path.join(STAGE, "check.json"), os.path.join(ASSETS, "check.json"))
    for n in os.listdir(os.path.join(STAGE, "samples")):
        shutil.copyfile(os.path.join(STAGE, "samples", n), os.path.join(ASSETS, "samples", n))
    patch_readme(t_build)
    shutil.rmtree(STAGE, ignore_errors=True)
    log("SWAPPED: scenes = AI set, scenes_lanczos = fallback")
    return 0


def patch_readme(t_build):
    p = os.path.join(ASSETS, "README.md")
    s = open(p, encoding="utf-8").read()
    a, b = s.index("## アップスケールの決定"), s.index("## ゲームの窓の枠")
    new = f"""## アップスケールの決定(2026-11-13、ユーザー決定: AI)

- **全場面の絵と変種を 4x-UltraSharp(AI)で 4 倍(1,024×544)にした**(`C:\\Users\\Gisa_M3\\ComfyUI\\models\\upscale_models\\4x-UltraSharp.pth`、spandrel、GPU 1 プロセス、{t_build / 60:.0f} 分)。出力動画は 1280×720(絵は 1280×680)なので 4 倍の途中経過をそのまま使う。
- **ちらつき対策**: 基本の絵は 1 回だけ AI にかける。変種(口・まばたき)は変種ごとに AI にかけ、**部品の枠(+4 元画素 ×4 の余白、端 6 px をぼかす)だけ**を AI の基本に貼る。枠の外は基本と画素が完全に同じ(`check` が全変種で確認: 枠 +5 元画素の外の差 0)。
- Plain の場面・システムの絵(`variants_png`、PRG の画面と枠。枠は使わない)も AI。同じ入力は画素のハッシュで 1 回だけ計算。
- 旧 Lanczos ×4 の一式は `scenes_lanczos\\`(`index_lanczos.json` はその索引)に残してある(戻すときはフォルダ名を入れ替える)。
- AI は人物の線・目が圧倒的にきれい。背景はノイズ(JPEG 風の粒)が出ることがある: 例は `samples\\upscale_2_SCEN005_0126.png`、`upscale_4_SCEN000_0001.png`。判断はしない。比較: `samples\\upscale_*.png`(5 方式)、`samples\\ai_*.png`(旧 Lanczos と新 AI の実物の切り出し)。
- 変種はそのまま 1280 幅に合う(上下に約 20 px の黒帯)。

"""
    s = s[:a] + new + s[b:]
    s = s.replace('"upscale": {"mode": "lanczos", "factor": 4}', '"upscale": {"mode": "esrgan", "factor": 4}')
    s = s.replace("アップスケール済みの全面画像(`scenes/SCENnnn_mmmm.png`)", "AI アップスケール済みの全面画像(`scenes/SCENnnn_mmmm.png`、4 倍)")
    s = s.replace("口・目の絵は 1,024×544(基本と同じ)。", "口・目の絵は 1,024×544(基本と同じ)。`system` / `frame` の鍵には `variants_png`(各 PNG の 4 倍、AI)がある。")
    open(p, "w", encoding="utf-8").write(s)


if __name__ == "__main__":
    sys.exit(main())
