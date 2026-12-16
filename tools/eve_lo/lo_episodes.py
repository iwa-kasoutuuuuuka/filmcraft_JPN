"""Split the Lost One replay-order script into episodes (draft scripts for adaptation).

Usage:
  python -B lo_episodes.py --script <lostone.fcscript.json> --index <assets/index.json>
         --episodes 25 --out <dir> [--cut 0.08]

Model of the length of one line (knowhow docs/knowhow/text-to-video.md 3.4, 10):
  recorded line   = WAV duration + 0.2 s
  synthesized     = max(0.8, chars / 5.0) + 0.35 s   (5 characters per second measured)
  not spoken      = 0.8 + 0.35 s
  movie           = its duration
Cuts may only fall on scene boundaries; a cut between two "runs" (a change of game
scene file) is preferred, a cut where the protagonist changes (disc switch) more so.
The partition minimises the squared distance of each episode from the target length
(total * (1 - cut) / episodes after the expected light adaptation), by dynamic programming.
Writes epNN.fcscript.json drafts (same schema, own route) plus plan.json / plan.md.
"""

from __future__ import annotations

import argparse
import json
import re
import wave
from pathlib import Path

PUNCT = re.compile(r"[\s　、。，．・…‥―ー－〜～！？!?「」『』（）()【】［］\[\]／/▽＄]")


def wav_seconds(path: str, cache: dict) -> float:
    if path in cache:
        return cache[path]
    try:
        with wave.open(path, "rb") as w:
            rate = w.getframerate() or 1
            sec = w.getnframes() / rate
    except (OSError, wave.Error, EOFError):
        sec = 3.0
    cache[path] = sec
    return sec


def line_seconds(line: dict, movies: dict, wcache: dict) -> float:
    if line.get("video"):
        key = Path(line["video"]).name
        return movies.get(key, 10.0)
    if line.get("voiceFile"):
        return wav_seconds(line["voiceFile"], wcache) + 0.2 + float(line.get("pauseAfter") or 0)
    if "text" not in line:
        return float(line.get("pauseAfter") or 0.5)
    if line.get("spoken") is False:
        return 0.8 + 0.35
    chars = len(PUNCT.sub("", line.get("reading") or line.get("text") or ""))
    return max(0.8, chars / 5.0) + 0.35 + float(line.get("pauseAfter") or 0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--script", required=True)
    ap.add_argument("--index", required=True)
    ap.add_argument("--episodes", type=int, default=25)
    ap.add_argument("--cut", type=float, default=0.08, help="expected share removed by adaptation")
    ap.add_argument("--target-minutes", type=float, default=None,
                    help="episode length after adaptation; sets the number of episodes")
    ap.add_argument("--final-minutes", type=float, default=None,
                    help="length of the last episode after adaptation (a longer finale)")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    src = json.loads(Path(a.script).read_text(encoding="utf-8"))
    idx = json.loads(Path(a.index).read_text(encoding="utf-8"))
    movies = {}
    for rel, m in idx.get("movies", {}).get("files", {}).items():
        movies[Path(rel).name] = float(m.get("duration_sec") or 10.0)

    scenes = {s["id"]: s for s in src["scenes"]}
    order = [sid for sid in src["route"] if sid in scenes]
    wcache: dict = {}
    units = []  # one per scene in route order
    for sid in order:
        s = scenes[sid]
        sec = sum(line_seconds(l, movies, wcache) for l in s.get("lines", []))
        srcinfo = s.get("source", {})
        units.append({"id": sid, "sec": sec, "run": srcinfo.get("scene"), "side": srcinfo.get("side"),
                      "lines": len(s.get("lines", [])),
                      "recorded": sum(1 for l in s.get("lines", []) if l.get("voiceFile"))})

    all_units = units
    total_all = sum(u["sec"] for u in units)
    final_part = None
    if a.final_minutes:
        # last episode: the tail whose length after adaptation is closest to final_minutes,
        # starting on a protagonist change or run change if one is within ±12 min
        want = a.final_minutes * 60 / (1 - a.cut)
        best_i, best_c, tail = None, None, 0.0
        for i in range(len(units) - 1, 0, -1):
            tail += units[i]["sec"]
            if tail > want + 12 * 60 / (1 - a.cut):
                break
            p, q = units[i - 1], units[i]
            bonus = 0 if p["side"] != q["side"] else (120 if p["run"] != q["run"] else 600)
            c = abs(tail - want) + bonus
            if best_c is None or c < best_c:
                best_i, best_c = i, c
        if best_i is None:
            raise SystemExit("no boundary for the final episode")
        final_part = (best_i, len(units))
        units = units[:best_i]
    n = len(units)
    total = sum(u["sec"] for u in units)
    if a.target_minutes:
        k = max(1, round(total * (1 - a.cut) / (a.target_minutes * 60)))
    else:
        k = max(1, a.episodes - (1 if final_part else 0))
    target = total / k
    # boundary bonus before unit i (cut between i-1 and i), in "seconds of error" units squared
    def penalty(i: int) -> float:
        if i in (0, n):
            return 0.0
        p, q = units[i - 1], units[i]
        if p["side"] != q["side"]:
            return 0.0
        if p["run"] != q["run"]:
            return (60.0) ** 2
        return (240.0) ** 2

    pre = [0.0]
    for u in units:
        pre.append(pre[-1] + u["sec"])
    lo_sec, hi_sec = target * 0.6, target * 1.45
    INF = float("inf")
    best = [[INF] * (n + 1) for _ in range(k + 1)]
    back = [[-1] * (n + 1) for _ in range(k + 1)]
    best[0][0] = 0.0
    for e in range(1, k + 1):
        for j in range(1, n + 1):
            pj = penalty(j)
            bj, bi = INF, -1
            # walk i downwards while the episode stays under hi_sec
            i = j - 1
            while i >= 0:
                d = pre[j] - pre[i]
                if d > hi_sec and i < j - 1:
                    break
                if best[e - 1][i] < INF and d >= lo_sec or (best[e - 1][i] < INF and e == 1 and i == 0):
                    c = best[e - 1][i] + (d - target) ** 2 + pj
                    if c < bj:
                        bj, bi = c, i
                i -= 1
            best[e][j], back[e][j] = bj, bi
    if best[k][n] == INF:
        raise SystemExit("no partition within bounds; change --episodes")
    cuts = []
    j = n
    for e in range(k, 0, -1):
        i = back[e][j]
        cuts.append((i, j))
        j = i
    cuts.reverse()
    if final_part:
        cuts.append(final_part)
        units = all_units
        n = len(units)
        k = len(cuts)
        total = total_all

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    plan = []
    for e, (i, j) in enumerate(cuts, 1):
        part = units[i:j]
        sids = [u["id"] for u in part]
        sec = sum(u["sec"] for u in part)
        runs = []
        for u in part:
            if not runs or runs[-1] != u["run"]:
                runs.append(u["run"])
        sides = sorted({u["side"] for u in part})
        chars_used = set()
        sc_list = []
        for sid in sids:
            s = scenes[sid]
            sc_list.append(s)
            for l in s.get("lines", []):
                if l.get("speaker"):
                    chars_used.add(l["speaker"])
        chars_used |= {s.get("pov") for s in sc_list if s.get("pov")}
        chars_used.add("narrator")  # editors may add narration even where the draft has none
        doc = {
            "version": src.get("version", 1),
            "title": f"第{e}話",
            "language": src.get("language", "Japanese"),
            "characters": {c: v for c, v in src["characters"].items() if c in chars_used},
            "scenes": sc_list,
            "route": sids,
        }
        name = f"lostone.ep{e:02d}.fcscript.json"
        (out / name).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        plan.append({"episode": e, "file": name, "scenes": len(sids), "first": sids[0], "last": sids[-1],
                     "runs": runs, "sides": sides, "lines": sum(u["lines"] for u in part),
                     "recorded": sum(u["recorded"] for u in part), "seconds": round(sec, 1),
                     "after_cut_minutes": round(sec * (1 - a.cut) / 60, 1),
                     "cut_type": ("start" if i == 0 else "side" if units[i - 1]["side"] != units[i]["side"]
                                  else "run" if units[i - 1]["run"] != units[i]["run"] else "scene")})
    (out / "plan.json").write_text(json.dumps({"total_seconds": round(total, 1), "target_seconds": round(target, 1),
                                               "cut": a.cut, "episodes": plan}, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
    rows = ["# Lost One 話数の割り振り(草案)", "",
            f"全体 {total/3600:.2f} 時間(推定)、{k} 話、1話の目安 {target/60:.1f} 分(脚色前)。"
            f"脚色で約 {a.cut*100:.0f}% 削る見込みの長さも出す。", "",
            "| 話 | 編 | 場面のラン | 行 | 録音 | 脚色前(分) | 脚色後の見込み(分) | 頭の切れ目 |",
            "|---:|---|---|---:|---:|---:|---:|---|"]
    for p in plan:
        rows.append(f"| {p['episode']} | {'・'.join(p['sides'])} | {' → '.join(p['runs'])} | {p['lines']} | "
                    f"{p['recorded']} | {p['seconds']/60:.1f} | {p['after_cut_minutes']} | {p['cut_type']} |")
    (out / "plan.md").write_text("\n".join(rows) + "\n", encoding="utf-8")
    print(f"total {total/3600:.2f} h, target {target/60:.1f} min")
    for p in plan:
        print(p["episode"], p["sides"], p["lines"], p["recorded"], round(p["seconds"] / 60, 1), p["cut_type"],
              p["runs"][0], "->", p["runs"][-1])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
