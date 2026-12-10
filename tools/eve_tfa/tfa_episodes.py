"""Split the TFA play-through script into episodes (draft scripts, ids unchanged, no new lines).

Usage:
  python -B tfa_episodes.py [--script-dir E:/filmcraft_JPN/tfa_out/script]
         [--index E:/filmcraft_JPN/tfa_out/assets/index.json]
         [--out E:/filmcraft_JPN/tfa_out/series] [--target 27] [--cli <filmcraft-cli>]

Length of one line (docs/knowhow/text-to-video.md 3.4), the same model as lo_episodes.py:
  recorded line = WAV duration + 0.2 s (+ pauseAfter)
  synthesized   = max(0.8, chars / 5.0) + 0.35 s (+ pauseAfter)
  not spoken    = 0.8 + 0.35 s;  movie = its duration
Units are the scenes of the script in route order.  Rules for a cut between two units:
  * never between the two sides (k_ Kojiro / m_ Marina): a side change is a forced cut;
  * never inside a g_ run (g_start, g_end) or inside one c_01 interlude piece;
  * a day boundary costs nothing (the interlude n belongs to the end of day n, so the
    next day's DAYS movie opens the next episode); a run boundary inside a day costs a
    little; a scene boundary inside a run costs a lot (only when nothing else fits).
Each side is partitioned by dynamic programming: sum over episodes of
(minutes - target)^2 + boundary cost, with a heavy cost outside 24-30 minutes and a hard
cap of 34 minutes (45 for the very last episode).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import wave
from pathlib import Path

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

PUNCT = re.compile(r"[\s　、。，．・…‥―ー－〜～！？!?「」『』（）()【】［］\[\]／/▽＄]")
DEFAULT_CLI = "G:/Gtemp/eve_ng/cli/filmcraft-cli.exe"

DAY_COST = 0.0
RUN_COST = 36.0      # 6 min^2
SCENE_COST = 900.0   # 30 min^2
OUT_OF_WINDOW = 12.0  # weight on squared minutes outside [lo, hi]
HARD_HI = 34.0
LAST_HI = 45.0
HARD_LO = 10.0


def wav_seconds(path: str, cache: dict, missing: list) -> float:
    if path in cache:
        return cache[path]
    try:
        with wave.open(path, "rb") as w:
            rate = w.getframerate() or 1
            sec = w.getnframes() / rate
    except (OSError, wave.Error, EOFError):
        sec = 3.0
        missing.append(path)
    cache[path] = sec
    return sec


def line_seconds(line: dict, movies: dict, wcache: dict, missing: list) -> float:
    pause = float(line.get("pauseAfter") or 0)
    if line.get("video"):
        return movies.get(Path(line["video"]).name, 10.0)
    if line.get("voiceFile"):
        return wav_seconds(line["voiceFile"], wcache, missing) + 0.2 + pause
    if "text" not in line:
        return pause or 0.5
    if line.get("spoken") is False:
        return 0.8 + 0.35
    chars = len(PUNCT.sub("", line.get("reading") or line.get("text") or ""))
    return max(0.8, chars / 5.0) + 0.35 + pause


def boundary_cost(p: dict, q: dict) -> float | None:
    """Cost of cutting between units p and q; None = the cut is forbidden."""
    if p["side"] != q["side"]:
        return DAY_COST
    if p["run"] == q["run"] and (p["scene"].startswith("g_") or p["interlude"]):
        return None
    if p["run"] == q["run"]:
        return SCENE_COST
    if p["day"] != q["day"]:
        return DAY_COST
    return RUN_COST


def partition(units: list[dict], target: float, lo: float, hi: float, last_hi: float = LAST_HI):
    """Cut `units` (seconds in u['sec']) into episodes; returns list of (i, j) index pairs.

    Works block by block: a side change is a forced cut."""
    n = len(units)
    pre = [0.0]
    for u in units:
        pre.append(pre[-1] + u["sec"] / 60.0)
    bc = [None] * (n + 1)  # bc[i] = cost of a cut before unit i
    forced = set()
    for i in range(1, n):
        bc[i] = boundary_cost(units[i - 1], units[i])
        if units[i - 1]["side"] != units[i]["side"]:
            forced.add(i)
    bc[0] = 0.0
    bc[n] = 0.0
    INF = float("inf")
    # state: (j, e) = best cost of the first j units in e episodes
    best: list[dict] = [dict() for _ in range(n + 1)]
    back: list[dict] = [dict() for _ in range(n + 1)]
    best[0][0] = 0.0
    for j in range(1, n + 1):
        if bc[j] is None:
            continue
        i = j - 1
        while i >= 0:
            d = pre[j] - pre[i]
            cap = last_hi if j == n else HARD_HI
            if d > cap:
                break
            if bc[i] is not None and best[i]:
                # a forced cut inside (i, j) is not allowed
                if any(k in forced for k in range(i + 1, j)):
                    i -= 1
                    continue
                short_ok = (j == n) or (j in forced)  # last episode of a side may be short
                if d < HARD_LO or (d < lo and not short_ok and d < lo - 6):
                    i -= 1
                    continue
                # an episode must end on a forced cut or at the end; ends mid-way are fine
                pen = (d - target) ** 2 / 9.0
                if d < lo:
                    pen += OUT_OF_WINDOW * (lo - d) ** 2 if not short_ok else 0.2 * (lo - d) ** 2
                elif d > hi:
                    pen += OUT_OF_WINDOW * (d - hi) ** 2 if j != n else 0.5 * (d - hi) ** 2
                pen += (bc[j] if bc[j] is not None else 0.0)
                for e, c in best[i].items():
                    cand = c + pen
                    if e + 1 not in best[j] or cand < best[j][e + 1]:
                        best[j][e + 1] = cand
                        back[j][e + 1] = (i, e)
            i -= 1
    if not best[n]:
        raise SystemExit("no partition within bounds")
    # total cost is a plain sum; the episode count is free (the sum of squares is the objective)
    e = min(best[n], key=lambda k: best[n][k])
    cuts = []
    j = n
    while j > 0:
        i, pe = back[j][e]
        cuts.append((i, j))
        j, e = i, pe
    cuts.reverse()
    return cuts


def build_units(script: dict, movies: dict, runs_meta: dict | None = None):
    scenes = {s["id"]: s for s in script["scenes"]}
    wcache: dict = {}
    missing: list = []
    units = []
    for sid in script["route"]:
        s = scenes[sid]
        src = s.get("source", {})
        lines = s.get("lines", [])
        sec = sum(line_seconds(l, movies, wcache, missing) for l in lines)
        interlude = src.get("interlude")
        day = interlude if interlude else src.get("day", 0)
        units.append({
            "id": sid, "sec": sec, "scene": src.get("scene", ""), "side": src.get("side", "k"),
            "day": day, "interlude": interlude, "lines": len(lines),
            "recorded": sum(1 for l in lines if l.get("voiceFile")),
            "notSpoken": sum(1 for l in lines if "text" in l and not l.get("voiceFile") and l.get("spoken") is False),
            "synth": sum(1 for l in lines if "text" in l and not l.get("voiceFile") and l.get("spoken") is not False),
            "movies": sum(1 for l in lines if l.get("video")),
            "movieNames": [l.get("movieName") for l in lines if l.get("video")],
        })
    # runs: consecutive scenes of one game scene file on one side/day/interlude (as runs.json)
    run_no = 0
    prev = None
    for u in units:
        key = (u["scene"], u["side"], u["day"], u["interlude"])
        if key != prev:
            run_no += 1
            prev = key
        u["run"] = run_no
    if runs_meta:
        # use runs.json numbering when its scene lists tile the route (keeps run ids comparable)
        order = {sid: r["run"] for r in runs_meta.get("runs", []) for sid in r.get("scenes", [])}
        if all(u["id"] in order for u in units):
            for u in units:
                u["run"] = order[u["id"]]
    return units, wcache, missing


def make_script(script: dict, scenes_by_id: dict, sids: list[str], title: str) -> dict:
    used = set()
    sc_list = [scenes_by_id[s] for s in sids]
    for s in sc_list:
        for l in s.get("lines", []):
            if l.get("speaker"):
                used.add(l["speaker"])
        if s.get("pov"):
            used.add(s["pov"])
    used.add("narrator")
    return {
        "version": script.get("version", 1),
        "title": title,
        "language": script.get("language", "Japanese"),
        "characters": {c: v for c, v in script["characters"].items() if c in used},
        "scenes": sc_list,
        "route": list(sids),
    }


def cut_kind(units: list[dict], i: int) -> str:
    if i == 0:
        return "start"
    p, q = units[i - 1], units[i]
    if p["side"] != q["side"]:
        return "side"
    if p["run"] == q["run"]:
        return "scene"
    if p["day"] != q["day"]:
        return "day"
    return "run"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--script-dir", default="E:/filmcraft_JPN/tfa_out/script")
    ap.add_argument("--index", default="E:/filmcraft_JPN/tfa_out/assets/index.json")
    ap.add_argument("--out", default="E:/filmcraft_JPN/tfa_out/series")
    ap.add_argument("--target", type=float, default=27.0)
    ap.add_argument("--lo", type=float, default=24.0)
    ap.add_argument("--hi", type=float, default=30.0)
    ap.add_argument("--cli", default=DEFAULT_CLI, help="filmcraft-cli for script.validate ('' = skip)")
    a = ap.parse_args(argv)

    sd = Path(a.script_dir)
    script = json.loads((sd / "tfa.fcscript.json").read_text(encoding="utf-8"))
    runs_meta = None
    if (sd / "runs.json").exists():
        runs_meta = json.loads((sd / "runs.json").read_text(encoding="utf-8"))
    idx = json.loads(Path(a.index).read_text(encoding="utf-8")) if os.path.exists(a.index) else {}
    movies = {Path(rel).name: float(m.get("duration_sec") or 10.0)
              for rel, m in idx.get("movies", {}).get("files", {}).items()}

    units, wcache, missing = build_units(script, movies, runs_meta)
    # partition: sides are separate (forced cut), handled in one DP
    cuts = partition(units, a.target, a.lo, a.hi)

    out = Path(a.out)
    (out / "script").mkdir(parents=True, exist_ok=True)
    for old in (out / "script").glob("tfa.ep*.fcscript.json"):
        old.unlink()
    scenes_by_id = {s["id"]: s for s in script["scenes"]}
    plan = []
    for e, (i, j) in enumerate(cuts, 1):
        part = units[i:j]
        sids = [u["id"] for u in part]
        sec = sum(u["sec"] for u in part)
        doc = make_script(script, scenes_by_id, sids, f"第{e}話")
        name = f"tfa.ep{e:02d}.fcscript.json"
        (out / "script" / name).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        days = []
        for u in part:
            tag = (u["side"], u["day"])
            if not days or days[-1] != tag:
                days.append(tag)
        scs = []
        for u in part:
            if not scs or scs[-1] != u["scene"]:
                scs.append(u["scene"])
        plan.append({
            "episode": e, "file": f"script/{name}", "side": part[0]["side"],
            "days": [f"{s}{d}" for s, d in days],
            "scenes": len(sids), "first": sids[0], "last": sids[-1],
            "gameScenes": scs, "lines": sum(u["lines"] for u in part),
            "recorded": sum(u["recorded"] for u in part), "synth": sum(u["synth"] for u in part),
            "notSpoken": sum(u["notSpoken"] for u in part), "movies": sum(u["movies"] for u in part),
            "seconds": round(sec, 1), "minutes": round(sec / 60, 1), "cutBefore": cut_kind(units, i),
            "interludes": sorted({u["interlude"] for u in part if u["interlude"]}),
        })

    total = sum(u["sec"] for u in units)
    problems = []
    validated = {"ran": False}
    if a.cli and os.path.isfile(a.cli):
        from tfa_to_script import cli_validate, structural_check
        errs = 0
        validated = {"ran": True, "errors": 0, "files": 0, "warnings": 0, "firstErrors": []}
        for p in plan:
            path = str(out / p["file"])
            v = cli_validate(a.cli, path)
            validated["files"] += 1
            if not v.get("ran") or v.get("errors"):
                errs += int(v.get("errors") or 1)
                validated["firstErrors"].append({"file": p["file"], **{k: v.get(k) for k in ("errors", "firstErrors", "error")}})
            p["validateErrors"] = v.get("errors")
        validated["errors"] = errs
    # line coverage: every line of the whole script appears exactly once, in order
    got = [s for p in plan for s in json.loads((out / p["file"]).read_text(encoding="utf-8"))["route"]]
    if got != script["route"]:
        problems.append("episode routes do not tile the whole route")
    (out / "plan.json").write_text(json.dumps({
        "totalSeconds": round(total, 1), "targetMinutes": a.target, "wavMissing": len(missing),
        "validate": validated, "problems": problems, "episodes": plan}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    rows = ["# TFA 話数の割り振り(草案)", "",
            f"全体 {total/3600:.2f} 時間(WAV実長+合成の推定)、{len(plan)} 話、目安 {a.target:.0f} 分(脚色前)。"
            "切れ目は場面の境、日の境を優先。", "",
            "| 話 | 編 | 日 | ゲーム場面 | 場面数 | 行 | 録音 | 合成 | 分 | 頭の切れ目 |",
            "|---:|---|---|---|---:|---:|---:|---:|---:|---|"]
    for p in plan:
        sc = " → ".join(p["gameScenes"][:1] + (["…"] if len(p["gameScenes"]) > 2 else []) + p["gameScenes"][-1:]
                        if len(p["gameScenes"]) > 1 else p["gameScenes"])
        rows.append(f"| {p['episode']} | {p['side']} | {','.join(p['days'])} | {sc} | {p['scenes']} | {p['lines']} | "
                    f"{p['recorded']} | {p['synth']} | {p['minutes']} | {p['cutBefore']} |")
    (out / "plan.md").write_text("\n".join(rows) + "\n", encoding="utf-8")
    mins = [p["minutes"] for p in plan]
    print(f"episodes {len(plan)}  min {min(mins)} max {max(mins)} total {sum(mins):.1f} min  wavMissing {len(missing)}")
    print("validate:", json.dumps(validated, ensure_ascii=False)[:600], "problems:", problems)
    return 1 if problems or validated.get("errors") else 0


if __name__ == "__main__":
    sys.exit(main())
