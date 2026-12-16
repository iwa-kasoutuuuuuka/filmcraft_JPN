#!/usr/bin/env python3
"""Helpers for adapting a draft episode of the *EVE new generation* series (``episode_plan.py``).

The first series' ``tools/eve_burst/adapt.py`` applies one list of edits and ``check_adaptation.py`` compares a
draft with its adaptation. This file adds what a long adaptation needs on top of them (it imports them and
changes neither):

    python adapt_tools.py stats   --script draft.fcscript.json [--target 27] [--scenes] [--json]
    python adapt_tools.py view    --script draft.fcscript.json --out R:/work/view.txt
    python adapt_tools.py combine --script draft.fcscript.json --out edits.json stage1.json stage2.json ...
    python adapt_tools.py check   --source draft.fcscript.json --edited adapted.fcscript.json [--min 24 --max 30]

``stats``    where the minutes of a script go: lines with a recording, lines without (spoken), directions
             (movies, sound effects, silent lines) and the gap before every scene, per scene as well. The numbers are
             those of ``check_adaptation.py`` (same estimator, same defaults). Only the *unrecorded* part can
             be shortened by rewriting and merging; merging does not shorten it (the text keeps its length,
             and an unrecorded line takes its characters / 7 per second): only deleting and summarising do.
             The part that cannot go without deleting recorded lines is recorded + directions + gaps.
``view``     one row per line: ``id speaker R|- seconds text`` under a header per scene with subtotals
             (recorded / unrecorded / direction minutes and the running total). The output holds the game's
             lines, so ``--out`` is required and must be outside the repository (``--out -`` prints it).
``combine``  stacks several edit files (stages) into the one file ``adapt.py apply`` reads; see COMBINE below.
``check``    runs ``check_adaptation.py`` and prints a table of lines, recorded lines kept, generated lines
             and minutes. The line count is shown against 550..700 for information only: the minutes
             (``--min`` / ``--max``, default 24..30) are the constraint.

COMBINE: the stages are applied in the order given; a later stage overrides an earlier one.
Every stage is an edit file of ``adapt.py`` (``deleteScenes``, ``delete`` (ids and ``a..b`` ranges), ``rewrite``,
``merge``, ``insert``, ``reading``, ``pause``, ``voiceOnly``, ``speaker``) plus these keys that only a stage may
have:

    undelete       ids / ranges taken out of the lines deleted so far (by an earlier ``delete``)
    undeleteScenes scenes taken out of ``deleteScenes``
    unmerge        first ids of merges to cancel (the lines go back to what the draft says)
    unrewrite      ids whose rewrite is cancelled
    text           {id: new text}: if ``id`` is the first line of a merge, the text of that merge is replaced,
                   otherwise it is a rewrite of that line

Inside a stage the order is: undelete, undeleteScenes, delete, deleteScenes, unmerge, unrewrite, merge, rewrite,
text, insert, reading, pause, voiceOnly, speaker. The rules:

1. ``delete`` / ``deleteScenes`` add to the deleted set; ranges are expanded at once, so ``undelete`` may
   cut a hole in a range deleted before. A line deleted by a later stage leaves ``voiceOnly`` (the later
   stage wins); ``voiceOnly`` in a later stage brings a deleted line back (as in ``adapt.py``).
2. ``merge`` with the same first id as an earlier merge *replaces* it (the new ids and text win). A merge that
   shares a line with a merge of another first id is an error.
3. ``rewrite`` replaces an earlier rewrite of the same id. A ``rewrite`` of a line that belongs to a merge is
   an error (use ``text`` for the first line, or ``unmerge`` first); so is a ``text`` on a later line of a merge.
4. A line of a merge that is deleted by a later stage while the rest of the merge is not (the first line
   included: its other lines would come back with their draft text) is an **error** naming the merge: restate
   the merge with the lines that remain (same first id, in the same stage or a later one) or ``unmerge`` it.
   When *all* lines of a merge are deleted the merge is dropped.
5. An ``insert`` anchored on a deleted line (or a line of a deleted scene) is an error; so is an insert,
   rewrite, reading or pause whose line does not exist in the draft. A rewrite, reading, pause or speaker on a
   line that ends up deleted is dropped and counted in the report.
6. The result is checked by applying it to the draft with ``adapt.apply_edits`` (nothing is written when that
   fails). The output lists explicit ids (consecutive ones as ranges) of lines not covered by ``deleteScenes``.

Everything read is treated as hostile (size caps, a bad file refused with a message). Standard library only.
The tests are in tools/eve_ng/tests/test_adapt_tools.py (invented lines only).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
BURST = os.path.join(REPO, "tools", "eve_burst")
CHECK = os.path.join(BURST, "check_adaptation.py")

MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_STAGE_BYTES = 8 * 1024 * 1024
MAX_STAGES = 64
TARGET_LINES = (550, 700)
TARGET_MINUTES = (24.0, 30.0)
STAGE_KEYS = {"deleteScenes", "delete", "rewrite", "merge", "insert", "reading", "pause", "voiceOnly", "speaker",
              "undelete", "undeleteScenes", "unmerge", "unrewrite", "text", "note", "notes"}
RANGE_MIN = 3   # consecutive deleted ids from this many on are written as a range


class ToolError(Exception):
    pass


# -- the first series' tools ---------------------------------------------------------------------------------------
_BURST: dict = {}


def burst() -> dict:
    """``adapt``, ``check_adaptation`` and the estimator of ``tools/eve_burst``, loaded without leaving that folder
    on ``sys.path`` or its ``episode_plan`` in ``sys.modules`` (this folder has an ``episode_plan`` as well)."""
    if _BURST:
        return _BURST
    saved_path = list(sys.path)
    saved_mod = sys.modules.pop("episode_plan", None)
    saved_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, BURST)
    try:
        import adapt as _adapt
        import check_adaptation as _check
        import episode_plan as _ep
        import merge_routes as _mr
        from eve_to_script import scenes_in_route as _sir
    except ImportError as e:
        raise ToolError(f"cannot load tools/eve_burst: {e}") from e
    finally:
        sys.modules.pop("episode_plan", None)
        if saved_mod is not None:
            sys.modules["episode_plan"] = saved_mod
        sys.path[:] = saved_path
        sys.dont_write_bytecode = saved_bytecode
    _BURST.update(adapt=_adapt, check=_check, Estimator=_ep.Estimator, is_spoken=_ep.is_spoken, PlanError=_ep.PlanError,
                  read_script=_mr.read_script, MergeError=_mr.MergeError, scenes_in_route=_sir)
    return _BURST


def read_script(path: str) -> dict:
    b = burst()
    try:
        return b["read_script"](path)
    except b["MergeError"] as e:
        raise ToolError(str(e)) from e


def inside_repo(path: str) -> bool:
    repo = os.path.normcase(os.path.abspath(REPO))
    p = os.path.normcase(os.path.abspath(path))
    return p == repo or p.startswith(repo + os.sep)


def write_text(path: str, text: str) -> None:
    if path == "-":
        sys.stdout.write(text)
        return
    if inside_repo(path):
        raise ToolError(f"{path}: inside the repository; the output holds the game's lines and must stay outside")
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except OSError as e:
        raise ToolError(f"{path}: {e}") from e


# -- stats ---------------------------------------------------------------------------------------------------------
def line_class(ln: dict, is_spoken) -> str:
    """``recorded``, ``unrecorded`` (spoken, no recording) or ``direction`` (anything not spoken: movie, sound, silence)."""
    if not is_spoken(ln):
        return "direction"
    return "recorded" if ln.get("voiceFile") else "unrecorded"


def scene_stats(sc: dict, est, is_spoken) -> dict:
    d = {"id": sc.get("id"), "when": sc.get("when", ""), "title": sc.get("title", ""), "lines": 0, "recordedLines": 0,
         "unrecordedLines": 0, "directionLines": 0, "generated": 0,
         "recorded": 0.0, "unrecorded": 0.0, "direction": 0.0, "gap": float(est.scene_gap)}
    for ln in sc.get("lines") or []:
        if not isinstance(ln, dict):
            continue
        c = line_class(ln, is_spoken)
        d["lines"] += 1
        d[c + "Lines"] += 1
        d[c] += est.line(ln)
        if ln.get("generated") is True:
            d["generated"] += 1
    d["total"] = d["recorded"] + d["unrecorded"] + d["direction"] + d["gap"]
    return d


def stats(script: dict, base_dir: str, cps: float = 7.0, pause: float = 0.35, scene_gap: float = 0.6) -> dict:
    """Breakdown of the estimated length of ``script`` (media paths relative to ``base_dir``), in seconds."""
    b = burst()
    try:
        est = b["Estimator"](base_dir, cps, pause, scene_gap)
    except b["PlanError"] as e:
        raise ToolError(str(e)) from e
    per = [scene_stats(sc, est, b["is_spoken"]) for sc in b["scenes_in_route"](script)]
    tot = {k: sum(s[k] for s in per) for k in ("recorded", "unrecorded", "direction", "gap", "total")}
    cnt = {k: sum(s[k] for s in per) for k in ("lines", "recordedLines", "unrecordedLines", "directionLines", "generated")}
    fixed = tot["recorded"] + tot["direction"] + tot["gap"]
    return {"scenes": len(per), **cnt, "seconds": tot, "minutes": {k: v / 60.0 for k, v in tot.items()},
            "fixedMinutes": fixed / 60.0, "perScene": per}


def unrecorded_budget(st: dict, target_minutes: float) -> float:
    """Minutes the unrecorded lines may take for the whole script to reach ``target_minutes``; negative when the
    recording, directions and gaps alone are longer (recorded lines have to be deleted, by that many minutes)."""
    return target_minutes - st["fixedMinutes"]


def stats_text(st: dict, target: float, per_scene: bool) -> str:
    m = st["minutes"]
    out = [f"lines {st['lines']} (recorded {st['recordedLines']}, unrecorded {st['unrecordedLines']}, "
           f"direction {st['directionLines']}, generated {st['generated']}), scenes {st['scenes']}",
           f"recorded    {m['recorded']:7.1f} min", f"unrecorded  {m['unrecorded']:7.1f} min",
           f"direction   {m['direction']:7.1f} min", f"scene gaps  {m['gap']:7.1f} min",
           f"total       {m['total']:7.1f} min",
           f"cannot shrink without deleting recorded lines: {st['fixedMinutes']:.1f} min (recorded + direction + gaps)"]
    room = unrecorded_budget(st, target)
    if room >= 0:
        out.append(f"for {target:g} min: unrecorded may take up to {room:.1f} min "
                   f"(now {m['unrecorded']:.1f}, so cut {max(0.0, m['unrecorded'] - room):.1f} min)")
    else:
        out.append(f"for {target:g} min: NOT reachable by cutting unrecorded lines; delete at least {-room:.1f} min of "
                   f"recorded lines/directions as well (and unrecorded would have to be 0)")
    if per_scene:
        out.append("")
        out.append(f"{'scene':<12}{'lines':>6}{'rec':>5}{'rec min':>9}{'unrec min':>10}{'dir min':>9}{'total':>7}")
        for s in st["perScene"]:
            out.append(f"{str(s['id']):<12}{s['lines']:>6}{s['recordedLines']:>5}{s['recorded'] / 60:>9.2f}"
                       f"{s['unrecorded'] / 60:>10.2f}{s['direction'] / 60:>9.2f}{s['total'] / 60:>7.2f}")
    return "\n".join(out) + "\n"


# -- view ----------------------------------------------------------------------------------------------------------
def view(script: dict, base_dir: str, cps: float = 7.0, pause: float = 0.35, scene_gap: float = 0.6) -> str:
    b = burst()
    try:
        est = b["Estimator"](base_dir, cps, pause, scene_gap)
    except b["PlanError"] as e:
        raise ToolError(str(e)) from e
    chars = script.get("characters") or {}
    out = [f"# {script.get('title', '')}",
           "characters: " + ", ".join(f"{k}={v.get('name')}" for k, v in chars.items() if isinstance(v, dict)),
           "row: id speaker R(recorded)|-  seconds(with the pause after it)  text"]
    run = 0.0
    sums = {"recorded": 0.0, "unrecorded": 0.0, "direction": 0.0, "gap": 0.0}
    for sc in b["scenes_in_route"](script):
        s = scene_stats(sc, est, b["is_spoken"])
        run += s["total"]
        for k in sums:
            sums[k] += s[k]
        out.append(f"\n## {s['id']}  {s['when']}  {s['title']}  pov={sc.get('pov', '')}  {s['lines']} lines  "
                   f"rec {s['recorded'] / 60:.2f} / unrec {s['unrecorded'] / 60:.2f} / dir {s['direction'] / 60:.2f} / "
                   f"gap {s['gap'] / 60:.2f} = {s['total'] / 60:.2f} min  (running {run / 60:.1f})")
        for ln in sc.get("lines") or []:
            if not isinstance(ln, dict):
                continue
            kind = ln.get("kind", "dialogue")
            c = line_class(ln, b["is_spoken"])
            if c == "direction":
                text = "(direction" + (" sfx" if ln.get("sfx") else "") + (" video" if ln.get("video") else "") + ")"
            else:
                text = str(ln.get("text", "")).replace("\n", " ")
                if kind == "monologue":
                    text = "[inner] " + text
            gen = "*" if ln.get("generated") is True else " "
            out.append(f"{ln.get('id')} {ln.get('speaker') or '-'} {'R' if c == 'recorded' else '-'} "
                       f"{est.line(ln):5.1f}{gen}{text}")
    out.append(f"\nrecorded {sums['recorded'] / 60:.1f} / unrecorded {sums['unrecorded'] / 60:.1f} / "
               f"direction {sums['direction'] / 60:.1f} / gaps {sums['gap'] / 60:.1f} = estimated {run / 60:.1f} min "
               f"(* = generated)")
    return "\n".join(out) + "\n"


# -- combine -------------------------------------------------------------------------------------------------------
class Draft:
    """Line order of a draft, to expand ranges and to know the scene of a line."""

    def __init__(self, script: dict):
        sir = burst()["scenes_in_route"]
        self.order: list = []
        self.scene_of: dict = {}
        self.lines: dict = {}
        self.scenes: list = []
        for sc in sir(script):
            self.scenes.append(sc.get("id"))
            for ln in sc.get("lines") or []:
                if isinstance(ln, dict) and isinstance(ln.get("id"), str) and ln["id"] not in self.scene_of:
                    self.order.append(ln["id"])
                    self.scene_of[ln["id"]] = sc.get("id")
                    self.lines[ln["id"]] = ln
        self.pos = {lid: k for k, lid in enumerate(self.order)}
        self.scene_set = set(self.scenes)

    def need(self, lid, what) -> str:
        if lid not in self.pos:
            raise ToolError(f"{what}: {lid!r} is not a line of the draft")
        return lid

    def expand(self, items, what) -> list:
        out: list = []
        for it in _list(items, what):
            if ".." in it:
                a, _, b = it.partition("..")
                a, b = self.need(a.strip(), what), self.need(b.strip(), what)
                if self.pos[a] > self.pos[b]:
                    raise ToolError(f"{what}: range {it} runs backwards")
                out.extend(self.order[self.pos[a]: self.pos[b] + 1])
            else:
                out.append(self.need(it, what))
        return out


def _list(v, what) -> list:
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ToolError(f"{what} must be a list of strings")
    return v


def _dict(v, what) -> dict:
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise ToolError(f"{what} must be an object")
    return v


def combine(draft: dict, stages: list[dict], names: list[str] | None = None) -> tuple[dict, dict]:
    """Stack ``stages`` into one edit dict for ``adapt.apply_edits``; returns (edits, report). See COMBINE in the
    module docstring for the rules. Raises ToolError (naming the stage) when the stack is not consistent, and when
    the result cannot be applied to ``draft``."""
    d = Draft(draft)
    names = names or [f"stage {k + 1}" for k in range(len(stages))]
    deleted: set = set()
    del_scenes: set = set()
    rewrite: dict = {}
    merges: dict = {}        # first id -> {"ids": [...], "text": str}
    inserts: list = []
    reading: dict = {}
    pause: dict = {}
    voice_only: set = set()
    speaker: dict = {}
    for k, st in enumerate(stages):
        nm = names[k]
        if not isinstance(st, dict):
            raise ToolError(f"{nm}: the stage must be a JSON object")
        unknown = set(st) - STAGE_KEYS
        if unknown:
            raise ToolError(f"{nm}: unknown keys {sorted(unknown)}")

        def fail(msg, nm=nm):
            raise ToolError(f"{nm}: {msg}")

        try:
            for lid in d.expand(st.get("undelete"), "undelete"):
                deleted.discard(lid)
            for sid in _list(st.get("undeleteScenes"), "undeleteScenes"):
                del_scenes.discard(sid)
            for lid in d.expand(st.get("delete"), "delete"):
                deleted.add(lid)
                voice_only.discard(lid)
            for sid in _list(st.get("deleteScenes"), "deleteScenes"):
                if sid not in d.scene_set:
                    raise ToolError(f"deleteScenes: {sid!r} is not a scene of the draft")
                del_scenes.add(sid)
            for first in _list(st.get("unmerge"), "unmerge"):
                if first not in merges:
                    raise ToolError(f"unmerge: {first!r} is not the first line of a merge so far")
                del merges[first]
            for lid in _list(st.get("unrewrite"), "unrewrite"):
                if lid not in rewrite:
                    raise ToolError(f"unrewrite: {lid!r} has no rewrite so far")
                del rewrite[lid]
            member_of = {i: f for f, m in merges.items() for i in m["ids"]}
            for m in st.get("merge") or []:
                if not isinstance(m, dict):
                    raise ToolError("merge: each item is {ids, text}")
                ids = [d.need(i, "merge") for i in _list(m.get("ids"), "merge ids")]
                if len(ids) < 2:
                    raise ToolError("merge: give at least two ids")
                for i in ids:
                    other = member_of.get(i)
                    if other is not None and other != ids[0]:
                        raise ToolError(f"merge {ids[0]}: {i} already belongs to the merge starting at {other}; "
                                        f"unmerge it first")
                    if i in rewrite:
                        raise ToolError(f"merge {ids[0]}: {i} has a rewrite; unrewrite it first")
                for i in merges.get(ids[0], {"ids": []})["ids"]:
                    member_of.pop(i, None)
                merges[ids[0]] = {"ids": ids, "text": m.get("text")}
                for i in ids:
                    member_of[i] = ids[0]
            for lid, text in _dict(st.get("rewrite"), "rewrite").items():
                d.need(lid, "rewrite")
                if lid in member_of:
                    raise ToolError(f"rewrite: {lid} belongs to the merge starting at {member_of[lid]}; "
                                    f"use \"text\" for its first line or unmerge")
                rewrite[lid] = text
            for lid, text in _dict(st.get("text"), "text").items():
                d.need(lid, "text")
                if lid in merges:
                    merges[lid]["text"] = text
                elif lid in member_of:
                    raise ToolError(f"text: {lid} is a later line of the merge starting at {member_of[lid]}")
                else:
                    rewrite[lid] = text
            for ins in st.get("insert") or []:
                if not isinstance(ins, dict):
                    raise ToolError("insert: each item is an object")
                inserts.append(dict(ins))
            for lid, v in _dict(st.get("reading"), "reading").items():
                reading[d.need(lid, "reading")] = v
            for lid, v in _dict(st.get("pause"), "pause").items():
                pause[d.need(lid, "pause")] = v
            for lid in _list(st.get("voiceOnly"), "voiceOnly"):
                voice_only.add(d.need(lid, "voiceOnly"))
                deleted.discard(lid)
            for lid, v in _dict(st.get("speaker"), "speaker").items():
                speaker[d.need(lid, "speaker")] = v
        except ToolError as e:
            fail(str(e))
        # rule 4, per stage so that the message names the stage that broke the merge
        dead = deleted | {i for i in d.order if d.scene_of[i] in del_scenes and i not in voice_only}
        for first, m in list(merges.items()):
            gone = [i for i in m["ids"] if i in dead]
            if gone and len(gone) == len(m["ids"]):
                del merges[first]
            elif gone:
                fail(f"merge starting at {first}: {', '.join(gone)} deleted but {len(m['ids']) - len(gone)} of its "
                     f"{len(m['ids'])} lines are not; restate the merge (same first id, the remaining ids) or unmerge it")
    dead = deleted | {i for i in d.order if d.scene_of[i] in del_scenes and i not in voice_only}
    report = {"droppedRewrites": 0, "droppedOther": 0, "droppedMerges": 0}
    for lid in [i for i in rewrite if i in dead]:
        del rewrite[lid]
        report["droppedRewrites"] += 1
    for table in (reading, pause, speaker):
        for lid in [i for i in table if i in dead]:
            del table[lid]
            report["droppedOther"] += 1
    kept_inserts = []
    for n, ins in enumerate(inserts):
        anchor = ins.get("after") if ins.get("after") is not None else ins.get("before")
        if anchor in dead:
            raise ToolError(f"insert {n + 1}: anchored on {anchor}, which ends up deleted; anchor it on a kept line")
        kept_inserts.append(ins)
    explicit = [i for i in d.order if i in deleted and d.scene_of[i] not in del_scenes]
    edits: dict = {}
    if del_scenes:
        edits["deleteScenes"] = [s for s in d.scenes if s in del_scenes]
    if explicit:
        edits["delete"] = _compress(explicit, d)
    if rewrite:
        edits["rewrite"] = {i: rewrite[i] for i in d.order if i in rewrite}
    if merges:
        edits["merge"] = [{"ids": m["ids"], "text": m["text"]} for _f, m in sorted(merges.items(), key=lambda kv: d.pos[kv[0]])]
    if kept_inserts:
        edits["insert"] = kept_inserts
    for key, table in (("reading", reading), ("pause", pause), ("speaker", speaker)):
        if table:
            edits[key] = {i: table[i] for i in d.order if i in table}
    if voice_only:
        edits["voiceOnly"] = [i for i in d.order if i in voice_only]
    b = burst()
    try:
        b["adapt"].apply_edits(draft, edits)
    except b["adapt"].EditError as e:
        raise ToolError(f"the combined edits cannot be applied to the draft: {e}") from e
    report.update(delete=len(explicit), deleteScenes=len(del_scenes), merge=len(merges), rewrite=len(rewrite),
                  insert=len(kept_inserts), deadLines=len(dead))
    return edits, report


def _compress(ids: list, d: Draft) -> list:
    """Consecutive ids (in draft order) of RANGE_MIN or more as ``a..b``."""
    out: list = []
    k = 0
    while k < len(ids):
        m = k
        while m + 1 < len(ids) and d.pos[ids[m + 1]] == d.pos[ids[m]] + 1:
            m += 1
        if m - k + 1 >= RANGE_MIN:
            out.append(f"{ids[k]}..{ids[m]}")
        else:
            out.extend(ids[k: m + 1])
        k = m + 1
    return out


def read_json(path: str, limit: int = MAX_STAGE_BYTES):
    try:
        if os.path.getsize(path) > limit:
            raise ToolError(f"{path}: larger than {limit // (1024 * 1024)} MB")
        with open(path, "rb") as f:
            return json.loads(f.read().decode("utf-8-sig"))
    except OSError as e:
        raise ToolError(f"{path}: {e}") from e
    except (ValueError, UnicodeDecodeError) as e:
        raise ToolError(f"{path}: not JSON ({e})") from e


# -- check ---------------------------------------------------------------------------------------------------------
def run_check_adaptation(source: str, edited: str, lo, hi, cps, pause, gap) -> tuple[int, dict, str]:
    cmd = [sys.executable, "-X", "utf8", CHECK, "--source", source, "--edited", edited,
           "--cps", str(cps), "--pause", str(pause), "--scene-gap", str(gap)]
    if lo is not None:
        cmd += ["--min", str(lo)]
    if hi is not None:
        cmd += ["--max", str(hi)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    except (OSError, subprocess.SubprocessError) as e:
        raise ToolError(f"check_adaptation.py: {e}") from e
    try:
        res = json.loads(r.stdout)
    except ValueError:
        res = {}
    return r.returncode, res, r.stderr.strip()


def check_report(source: str, edited: str, lo=TARGET_MINUTES[0], hi=TARGET_MINUTES[1], cps=7.0, pause=0.35, gap=0.6) -> tuple[int, str, dict]:
    """(exit code, table, data): check_adaptation.py plus line counts, recorded lines kept and generated lines."""
    code, res, err = run_check_adaptation(source, edited, lo, hi, cps, pause, gap)
    if not res:
        return code, f"check_adaptation.py failed (exit {code}): {err}\n", {}
    src, ed = read_script(source), read_script(edited)
    s0 = stats(src, os.path.dirname(os.path.abspath(source)), cps, pause, gap)
    s1 = stats(ed, os.path.dirname(os.path.abspath(edited)), cps, pause, gap)
    data = {"check": res, "draft": s0, "edited": s1}
    rec0 = s0["recordedLines"]
    rows = [("", "draft", "edited"),
            ("lines", s0["lines"], s1["lines"]),
            ("  recorded", rec0, f"{s1['recordedLines']} (kept {res.get('recordedKept')}, deleted {res.get('recordedDeleted')})"),
            ("  unrecorded", s0["unrecordedLines"], s1["unrecordedLines"]),
            ("  direction", s0["directionLines"], s1["directionLines"]),
            ("  generated", s0["generated"], f"{s1['generated']} (rewritten {res.get('rewritten')}, new {res.get('new')})"),
            ("scenes", s0["scenes"], f"{res.get('scenes')} (deleted {res.get('scenesDeleted')})"),
            ("minutes", f"{s0['minutes']['total']:.1f}", f"{s1['minutes']['total']:.1f} (check_adaptation: {res.get('minutes')})"),
            ("  recorded", f"{s0['minutes']['recorded']:.1f}", f"{s1['minutes']['recorded']:.1f}"),
            ("  unrecorded", f"{s0['minutes']['unrecorded']:.1f}", f"{s1['minutes']['unrecorded']:.1f}"),
            ("  direction+gaps", f"{s0['minutes']['direction'] + s0['minutes']['gap']:.1f}",
             f"{s1['minutes']['direction'] + s1['minutes']['gap']:.1f}")]
    w0 = max(len(str(r[0])) for r in rows) + 2
    w1 = max(len(str(r[1])) for r in rows) + 2
    out = ["".join([str(r[0]).ljust(w0), str(r[1]).ljust(w1), str(r[2])]) for r in rows]
    n = s1["lines"]
    note = ""
    if n < TARGET_LINES[0]:
        note = f" (below {TARGET_LINES[0]}..{TARGET_LINES[1]}: only a guide; the minutes decide)"
    elif n > TARGET_LINES[1]:
        note = f" (above {TARGET_LINES[0]}..{TARGET_LINES[1]})"
    out.append(f"lines vs guide {TARGET_LINES[0]}..{TARGET_LINES[1]}: {n}{note}")
    out.append(f"minutes vs {lo}..{hi}: {res.get('minutes')}")
    out.append(f"result: {'ok' if res.get('ok') else 'NOT ok'}, {len(res.get('errors') or [])} errors, "
               f"{len(res.get('warnings') or [])} warnings")
    for e in (res.get("errors") or [])[:30]:
        out.append(f"  error: {e}")
    for w in (res.get("warnings") or [])[:10]:
        out.append(f"  warning: {w}")
    if abs(s1["minutes"]["total"] - float(res.get("minutes") or 0)) > 0.06:
        out.append("  warning: adapt_tools and check_adaptation disagree on the minutes")
    return code, "\n".join(out) + "\n", data


# -- command line --------------------------------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def est_args(p):
        p.add_argument("--cps", type=float, default=7.0)
        p.add_argument("--pause", type=float, default=0.35)
        p.add_argument("--scene-gap", type=float, default=0.6)

    p = sub.add_parser("stats", help="where the minutes go")
    p.add_argument("--script", required=True)
    p.add_argument("--target", type=float, default=27.0, help="target minutes (default 27)")
    p.add_argument("--scenes", action="store_true", help="also the table per scene")
    p.add_argument("--json", action="store_true")
    est_args(p)
    p = sub.add_parser("view", help="one row per line with seconds and subtotals per scene")
    p.add_argument("--script", required=True)
    p.add_argument("--out", required=True, help="file to write, outside the repository ('-' = standard output)")
    est_args(p)
    p = sub.add_parser("combine", help="stack edit files into one")
    p.add_argument("--script", required=True, help="the draft the edits are for")
    p.add_argument("--out", required=True, help="the combined edit file (outside the repository)")
    p.add_argument("stages", nargs="+", help="edit files, first to last")
    p = sub.add_parser("check", help="check_adaptation.py plus a table")
    p.add_argument("--source", required=True, help="the draft")
    p.add_argument("--edited", required=True, help="the adapted episode")
    p.add_argument("--min", type=float, default=TARGET_MINUTES[0])
    p.add_argument("--max", type=float, default=TARGET_MINUTES[1])
    est_args(p)
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    try:
        if a.cmd == "stats":
            st = stats(read_script(a.script), os.path.dirname(os.path.abspath(a.script)), a.cps, a.pause, a.scene_gap)
            if a.json:
                json.dump({**st, "unrecordedBudgetMinutes": unrecorded_budget(st, a.target)}, sys.stdout, ensure_ascii=False, indent=1)
                sys.stdout.write("\n")
            else:
                sys.stdout.write(stats_text(st, a.target, a.scenes))
            return 0
        if a.cmd == "view":
            write_text(a.out, view(read_script(a.script), os.path.dirname(os.path.abspath(a.script)), a.cps, a.pause, a.scene_gap))
            return 0
        if a.cmd == "combine":
            if len(a.stages) > MAX_STAGES:
                raise ToolError(f"more than {MAX_STAGES} stage files")
            if inside_repo(a.out):
                raise ToolError(f"{a.out}: inside the repository; the edits hold the game's lines and must stay outside")
            edits, rep = combine(read_script(a.script), [read_json(s) for s in a.stages], [os.path.basename(s) for s in a.stages])
            write_text(a.out, json.dumps(edits, ensure_ascii=False, indent=1) + "\n")
            print(f"combined {len(a.stages)} stages: delete {rep['delete']} lines + {rep['deleteScenes']} scenes, "
                  f"merge {rep['merge']}, rewrite {rep['rewrite']}, insert {rep['insert']}; "
                  f"dropped {rep['droppedRewrites']} rewrites and {rep['droppedOther']} readings/pauses of deleted lines")
            return 0
        code, text, _data = check_report(a.source, a.edited, a.min, a.max, a.cps, a.pause, a.scene_gap)
        sys.stdout.write(text)
        return code
    except ToolError as e:
        print(f"adapt_tools: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
