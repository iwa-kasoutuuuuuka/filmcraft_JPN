#!/usr/bin/env python3
"""Cut the 30 adapted episodes of the first series into a shorter series (v2), one viewpoint per episode.

Input: the adapted episodes ``eve.epNN.fcscript.json`` (read only). Their scenes are grouped by story day and side
(``pov`` koj / mar); the last adapted episode (the meeting part and the ending) stays one unit. Each (day, side) is cut
between scenes into the number of episodes given in ``--counts``; the episodes of a day then alternate between the
sides, starting with the side the previous episode did not have. The output drafts are meant to be adapted again
(``adapt.py view`` / ``apply``) down to the target length.

Never crashes on bad input: errors print a message and exit with 2.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from episode_plan import Estimator, PlanError, cut_even  # noqa: E402
from merge_routes import rebase_all  # noqa: E402

# (day, side) -> number of episodes. Day 2 is Marina only; the last unit is the finale.
DEFAULT_COUNTS = {
    (2, "mar"): 1,
    (3, "koj"): 3, (3, "mar"): 2,
    (4, "koj"): 3, (4, "mar"): 3,
    (5, "koj"): 2, (5, "mar"): 2,
    (6, "koj"): 3, (6, "mar"): 2,
    (7, "koj"): 2, (7, "mar"): 1,
}
WHEN_RE = re.compile(r"^D(\d{2})")
LABEL = {"koj": "小次郎", "mar": "まりな"}


def day_of(sc: dict) -> int | None:
    m = WHEN_RE.match(sc.get("when") if isinstance(sc.get("when"), str) else "")
    return int(m.group(1)) if m else None


def load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        raise PlanError(f"{path}: {e}") from e
    if not isinstance(d, dict) or not isinstance(d.get("scenes"), list):
        raise PlanError(f"{path}: not a script")
    return d


def order_sequence(groups: dict) -> list:
    """Episode order: by day, alternating sides, starting with the side the previous episode did not have."""
    seq, prev = [], None
    for day in sorted({d for d, _ in groups}):
        left = {s: list(groups[(day, s)]) for s in ("koj", "mar") if (day, s) in groups}
        want = "mar" if prev == "koj" else "koj" if prev == "mar" else None
        while any(left.values()):
            avail = [s for s in left if left[s]]
            side = want if want in avail else max(avail, key=lambda s: len(left[s]))
            seq.append((day, side, left[side].pop(0)))
            prev = side
            want = "mar" if side == "koj" else "koj"
    return seq


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--adapted", required=True, help="glob of the adapted episodes, in order")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--stem", default="eve2")
    a = ap.parse_args(argv)
    try:
        files = sorted(glob.glob(a.adapted))
        if len(files) < 2:
            raise PlanError("need at least two adapted episodes")
        src_dir = os.path.dirname(os.path.abspath(files[0]))
        est = Estimator(src_dir)
        chars, body, finale = {}, {}, None
        for i, fp in enumerate(files):
            d = load(fp)
            for k, v in (d.get("characters") or {}).items():
                chars.setdefault(k, v)
            if i == len(files) - 1:
                finale = d
                continue
            for sc in d["scenes"]:
                day, side = day_of(sc), sc.get("pov")
                if day is None or side not in ("koj", "mar"):
                    raise PlanError(f"{fp}: scene {sc.get('id')} has no day or side")
                body.setdefault((day, side), []).append(sc)
        groups = {}
        for key, scenes in sorted(body.items()):
            n = DEFAULT_COUNTS.get(key)
            if n is None:
                raise PlanError(f"no episode count for {key}")
            groups[key] = cut_even(scenes, [est.scene(s) for s in scenes], n)
        seq = order_sequence(groups)
        total = len(seq) + 1
        os.makedirs(a.out_dir, exist_ok=True)
        rows, prev_side = [], None
        for n, (day, side, scenes) in enumerate(seq + [(9, "finale", finale["scenes"])], 1):
            sc_list = json.loads(json.dumps(scenes, ensure_ascii=False))
            for sc in sc_list:
                rebase_all(sc, src_dir, a.out_dir)
            used = {sc.get("pov") for sc in sc_list} | {ln.get("speaker") for sc in sc_list for ln in sc.get("lines") or []}
            cs = {k: json.loads(json.dumps(v, ensure_ascii=False)) for k, v in chars.items() if k in used}
            for c in cs.values():
                rebase_all(c, src_dir, a.out_dir)
            if side == "finale":
                title = f"第 {n} 話 12月7日〜9日"
            else:
                title = f"第 {n} 話 12月{day}日（{LABEL[side]}）"
            ep = {"version": 1, "title": title, "language": "Japanese", "characters": cs,
                  "scenes": sc_list, "route": [s["id"] for s in sc_list]}
            fn = os.path.join(a.out_dir, f"{a.stem}.ep{n:02d}.fcscript.json")
            with open(fn, "w", encoding="utf-8") as f:
                json.dump(ep, f, ensure_ascii=False, indent=1)
            mins = sum(est.scene(s) for s in scenes) / 60
            rows.append({"ep": n, "title": title, "side": side, "day": day, "scenes": len(sc_list),
                         "lines": sum(len(s.get("lines") or []) for s in sc_list), "draftMinutes": round(mins, 1),
                         "sameSideAsPrevious": side == prev_side})
            prev_side = side
        with open(os.path.join(a.out_dir, f"{a.stem}.plan.json"), "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)
        for r in rows:
            print(r["ep"], r["title"], r["lines"], "lines", r["draftMinutes"], "min", "(same side)" if r["sameSideAsPrevious"] else "")
        print("episodes", total)
        return 0
    except PlanError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
