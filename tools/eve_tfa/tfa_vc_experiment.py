#!/usr/bin/env python3
"""Seed-VC experiment for the TFA lines: VOICEVOX male voices -> character references, blind page.
Reuses tfa_intonation_bench (module attributes OUT/SECTIONS/PAGE are swapped, nothing of the old
experiment is overwritten). Workspace G:\Gtemp\tfa_work\intonation_vc, results copied to ..\intonation.
Seed-VC is GPL-3.0 and only runs as an external process (tools/tts_bench/wrappers/seedvc_tts.py).
Commands: jobs | convert | analyze | page   (run with the Qwen3 venv Python, -X utf8)
"""
import json, os, shutil, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import tfa_intonation_bench as B

OLD = r"G:\Gtemp\tfa_work\intonation"
WS = r"G:\Gtemp\tfa_work\intonation_vc"
SRCS = {"gen": "vv_genno", "ao": "vv_aoyama"}
REFS = ["A", "B1", "C"]
SEEDVC_PY = r"G:\Gtemp\tts_bench\engines\seedvc\.venv\Scripts\python.exe"
WRAP = r"E:\Zfilmcraft_JPN\tools\tts_bench\wrappers\seedvc_tts.py"
QWEN = ["q_A_s1", "q_B1_s1", "q_C_s1"]
B.OUT = WS
AUTO = os.environ.get("VC_AUTO") == "1"
ONLY = os.environ.get("VC_ONLY")  # only variants whose name ends with this
B.PROD_TTS = os.path.join(WS, "_none")


def vname(s, r, f):
    return f"vc_{s}_{r}_{f}"


def cmd_jobs():
    lines = B.read_json(os.path.join(OLD, "lines.json"))
    refs = B.read_json(os.path.join(OLD, "refs.json"))
    for f in ("lines.json", "refs.json", "recorded_ranges.json"):
        shutil.copyfile(os.path.join(OLD, f), os.path.join(WS, f))
    for v in QWEN + list(SRCS.values()):
        d = os.path.join(WS, "wav", v)
        if not os.path.isdir(d):
            shutil.copytree(os.path.join(OLD, "wav", v), d)
    specs = {}
    jobs = []
    for s, sv in SRCS.items():
        for r in REFS:
            for f in ("off", "on", "onauto"):
                if f == "onauto" and not AUTO:
                    continue
                n = vname(s, r, f)
                specs[n] = {"engine": "seedvc", "text": "F", "ref": r, "source": sv, "f0": f != "off", "auto": f == "onauto"}
                for l in lines:
                    src = os.path.join(OLD, "wav", sv, l["id"] + ".wav")
                    if os.path.isfile(src) and (not ONLY or n.endswith(ONLY)):
                        jobs.append({"id": f"{n}/{l['id']}", "source": src, "refAudio": refs[r]["wav"],
                                     "out": os.path.join(WS, "wav", n, l["id"] + ".wav"), "f0Condition": f != "off",
                                     "diffusionSteps": 25, "lengthAdjust": 1.0, "cfgRate": 0.7, "autoF0Adjust": f == "onauto"})
    B.write_json(os.path.join(WS, "variants.json"), specs)
    with open(os.path.join(WS, "vc_jobs" + (ONLY or "") + ".jsonl"), "w", encoding="utf-8", newline="\n") as fh:
        for j in jobs:
            fh.write(json.dumps(j, ensure_ascii=False) + "\n")
    print(len(jobs), "jobs")


def cmd_convert():
    if B.gpu_used() > 3000:
        print("GPU busy"); return 3
    try:
        fd = os.open(B.LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, b"tfa_vc_experiment seedvc"); os.close(fd)
    except FileExistsError:
        print("gpu.lock exists"); return 3
    peak = [0]
    import threading
    stop = threading.Event()
    base = B.gpu_used()
    def mon():
        while not stop.is_set():
            try: peak[0] = max(peak[0], B.gpu_used())
            except Exception: pass
            time.sleep(0.5)
    th = threading.Thread(target=mon); th.start()
    env = dict(os.environ); env["PYTHONUTF8"] = "1"
    t0 = time.time()
    try:
        p = subprocess.run([SEEDVC_PY, WRAP, "--jobs", os.path.join(WS, "vc_jobs" + (ONLY or "") + ".jsonl")], cwd=r"G:\Gtemp\tts_bench\engines\seedvc\repo",
                           env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    finally:
        stop.set(); th.join()
        if os.path.exists(B.LOCK): os.remove(B.LOCK)
    res = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
    B.write_json(os.path.join(WS, "vc_result" + (ONLY or "") + ".json"), {"wall": round(time.time() - t0, 1), "gpuBefore": base, "gpuPeak": peak[0], "results": res})
    ok = [r for r in res if r.get("ok")]
    print(len(ok), "ok;", len([r for r in res if 'error' in r]), "errors; wall", round(time.time() - t0), "peak", peak[0], "before", base)
    for r in res:
        if "error" in r: print(r)


def cmd_analyze():
    return B.cmd_analyze(type("A", (), {"skip_asr": False})())


NOTE = """<div class="note">この聞き比べは「標準アクセントの VOICEVOX 男声(玄野武宏・青山龍星)の音声を、Seed-VC で小次郎の参照の声に変換したもの」と、
Qwen3-TTS の素の合成を並べたものです。節ごとに参照(A=現行、B1、C)が違います。見る点: (1) アクセント・抑揚が自然か (2) 声が小次郎に似ているか (3) 誤読・音のにごり。
変換の元の VOICEVOX も列に入っています(声は別人で、アクセントの基準になります)。</div>"""


def cmd_page():
    sec = {}
    for i, r in enumerate(REFS, 1):
        q = {"A": "q_A_s1", "B1": "q_B1_s1", "C": "q_C_s1"}[r]
        sec[f"s{i}"] = {"title": f"{i}. 参照 {r}(Qwen3 素の合成・VOICEVOX 元・VC 変換)",
                        "cols": [q] + [SRCS[s] for s in SRCS] + [vname(s, r, f) for s in SRCS for f in (("off", "on", "onauto") if AUTO else ("off", "on"))]}
    B.SECTIONS = sec
    B.PAGE = B.PAGE.replace("小次郎の抑揚 聞き比べ(目隠し)", "小次郎の声質変換 聞き比べ(目隠し)").replace("tfa_into", "tfa_vc2").replace("聞き比べ(目隠し)</h1>", "聞き比べ(目隠し、第2版: 自動ピッチ調整つきの列を追加。第1版と列の文字が違う)</h1>").replace("listen_key.json", "listen_vc_key.json")
    open(os.path.join(WS, "page_note.html"), "w", encoding="utf-8").write(NOTE)
    B.cmd_page(None)
    html = open(os.path.join(WS, "listen.html"), encoding="utf-8").read().replace('"audio/', '"audio_vc/')
    open(os.path.join(OLD, "listen_vc.html"), "w", encoding="utf-8", newline="\n").write(html)
    shutil.rmtree(os.path.join(OLD, "audio_vc"), ignore_errors=True)
    shutil.copytree(os.path.join(WS, "audio"), os.path.join(OLD, "audio_vc"))
    k = B.read_json(os.path.join(WS, "listen_key.json"))
    B.write_json(os.path.join(OLD, "listen_vc_key.json"), k)
    print("listen_vc.html written")


if __name__ == "__main__":
    sys.exit({"jobs": cmd_jobs, "convert": cmd_convert, "analyze": cmd_analyze, "page": cmd_page}[sys.argv[1]]() or 0)
