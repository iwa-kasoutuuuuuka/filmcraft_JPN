#!/usr/bin/env python3
"""Cut the *EVE new generation* play-through into the drafts of the series (plan_a2) for adaptation.

The plan is ``plan_a2.tsv`` of ``runtime_estimate.py``: 29 episodes, each a range of scene runs of the
game's play-through (cut at the site changes, so the order of play is kept). This tool

1. **converts** the dump with ``ng_to_script.py`` (the play-through in order; a stretch that only
   repeats lines already shown in its scene is already left out there, so the loops of two scenes
   are shown once) and cuts the result by the run ranges of the plan;
2. **folds** what can go without reading it: three or more spoken lines in a row that were all shown
   before in the same scene of the game, in the same run (a line asked again) or in an earlier run of
   the same episode (a revisit). A scene left empty goes. Everything else stays;
3. **marks candidates** (ids only, nothing is removed): lines of the ``9xx`` detour scenes, the short
   reaction of an investigation command (two lines or fewer, six seconds or fewer, or a stock phrase),
   and unrecorded lines of dots only. They are listed in ``<stem>.epNN.candidates.json``;
4. **writes** ``<stem>.epNN.fcscript.json`` (the draft), ``<stem>.epNN.context.md`` (the end of the
   episode before and the start of the one after as read-only reference, the gap since this
   viewpoint was last seen, the scenes visited again later whose lines this episode holds, the
   characters with their recorded and unrecorded lines, the target and the present size),
   ``<stem>.plan.md`` (the rules of the adaptation for the whole series, with the table) and
   ``<stem>.plan.json``;
5. says where the minutes go (recorded / unrecorded / directions / gaps, per scene), how many minutes the
   unrecorded lines may take and which recordings an earlier episode already played (the notes), and marks
   the candidates of two more kinds (``operation``, ``narration_run``);
6. with ``--split-long`` also writes a second set (``--split-out-dir``, default ``<out-dir>_split``) in which an
   episode whose recorded lines alone are longer than ``--max-recorded-minutes`` (default 30) is cut in two or
   more at the best break between runs of the game. Nothing is split unless asked: the first set is always
   written as the plan says, and the long episodes are listed in ``<stem>.plan.md``;
7. with ``--validate`` checks every draft: ``tools/eve_burst/check_adaptation.py`` (draft against
   itself, which must say ok) and ``script.validate`` of ``filmcraft-cli``, into ``<stem>.verify.json``.

    python tools/eve_ng/episode_plan.py                      # all 29 episodes into E:/filmcraft_JPN/eve_ng_out/series
    python tools/eve_ng/episode_plan.py --only 5 --out-dir R:/eve_ng/series --validate
    python tools/eve_ng/episode_plan.py --split-long          # also E:/filmcraft_JPN/eve_ng_out/series_split

Nothing is rewritten: lines are only dropped, by the rule of step 2. The drafts and the notes hold lines of
the game, so ``--out-dir`` must be outside the repository (never commit them). The dump is only read and
everything read is treated as hostile (sizes and counts capped, a bad file refused with a message).
Standard library only. The adaptation rules: docs/knowhow/eve-burst-convert.md, "A series of episodes".
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import os
import re
import subprocess
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import ng_to_script as N  # noqa: E402
from runtime_estimate import SILENT_RE, mp4_seconds, wav_seconds  # noqa: E402

DEFAULT_ROOT = r"G:\PS2_EVE_NG解析データ"
DEFAULT_PLAN = r"E:\filmcraft_JPN\eve_ng_out\plan\plan_a2.tsv"
DEFAULT_OUT = r"E:\filmcraft_JPN\eve_ng_out\series"
DEFAULT_WORK = r"R:\eve_ng\series"
BURST_CHECK = os.path.join(REPO, "tools", "eve_burst", "check_adaptation.py")
DEFAULT_CLI = os.path.join(REPO, "target", "agent-main", "release", "filmcraft-cli.exe")

MAX_EPISODES = 99
MAX_PLAN_BYTES = 1024 * 1024
TARGET_LINES = (550, 700)       # a guide for the lines of an adapted episode; the minutes below are the constraint
TARGET_MINUTES = (24.0, 30.0)
CONTEXT_BEFORE = 25
CONTEXT_AFTER = 10
REACTION_MAX_LINES = 2
REACTION_MAX_SECONDS = 6.0
STOCK_MIN_SEGMENTS = 4          # the same short text in this many reaction segments is a stock phrase
STOCK_MAX_CHARS = 30
POV_ORDER = ("小次郎", "まりな")
HEAD_NO_RE = re.compile(r"^[A-Za-z]\d+_(\d+)")
MAX_REPLAY_GROUPS = 40          # replayed stretches listed in a note
MAX_IDS_SHOWN = 12              # ids listed in a note before "..."
RUBY_RE = re.compile(r"[｜|]?([^《｜|]*)《([^》]*)》")
DEFAULT_MAX_RECORDED_MINUTES = 30.0   # --split-long: an episode whose recorded lines alone are longer than this is cut
NARRATION_RUN_MIN = 5           # unrecorded narration lines in a row (a "narration_run" candidate)
OPERATION_CONTEXT = 2           # lines before and after a line about the controls that go with it (same stretch)
OPERATION_GAP = 2               # two hits with at most this many lines between them are one block
# words of the game's controls (general words, not the game's lines); matched after NFKC, so ＬＲ１ and L1 are the same
OPERATION_WORDS = ("ボタン", "アイコン", "十字キー", "方向キー", "スティック", "コントローラ", "カーソル")
OPERATION_RE = re.compile("|".join(map(re.escape, OPERATION_WORDS)) + r"|(?<![A-Za-z0-9])[LR][123](?![A-Za-z0-9])")


class PlanError(Exception):
    pass


# -- the plan -----------------------------------------------------------------------------------------------------
def read_plan(path: str) -> list[dict]:
    """The rows of ``plan_a2.tsv``: episode, title, run ranges, days, minutes, how it starts and ends."""
    try:
        if os.path.getsize(path) > MAX_PLAN_BYTES:
            raise PlanError(f"{path}: larger than {MAX_PLAN_BYTES} bytes")
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f, delimiter="\t"))
    except (OSError, UnicodeError, csv.Error) as e:
        raise PlanError(f"{path}: {e}") from e
    if len(rows) < 2:
        raise PlanError(f"{path}: no episodes")
    head = [h.strip() for h in rows[0]]
    need = ("話", "題", "実行の範囲")
    for h in need:
        if h not in head:
            raise PlanError(f"{path}: no column {h!r}")
    col = {h: head.index(h) for h in head}
    out = []
    for r in rows[1:]:
        if not r or not any(c.strip() for c in r):
            continue
        if len(out) >= MAX_EPISODES:
            raise PlanError(f"{path}: more than {MAX_EPISODES} episodes")

        def cell(name, r=r):
            i = col.get(name)
            return r[i].strip() if i is not None and i < len(r) else ""

        try:
            n = int(cell("話"))
            ranges = N.parse_ranges(cell("実行の範囲").replace("/", ","))
        except ValueError as e:
            raise PlanError(f"{path}: episode {cell('話')!r}: {e}") from e
        try:
            minutes = float(cell("目標の分") or 27.0)
        except ValueError:
            minutes = 27.0
        def count(name, cell=cell):
            c = cell(name)
            return int(c) if c.isdigit() and len(c) <= 9 else None

        out.append({"episode": n, "label": cell("題"), "ranges": ranges, "days": cell("日付"),
                    "rawLines": count("行数"), "rawRecorded": count("録音あり行"),
                    "minutes": minutes if 0 < minutes <= 600 else 27.0,
                    "starts": cell("始まり"), "ends": cell("終わり")})
    if [p["episode"] for p in out] != list(range(1, len(out) + 1)):
        raise PlanError(f"{path}: episodes must be numbered 1..{len(out)} in order")
    last = 0
    for p in out:
        for a, b in p["ranges"]:
            if a <= last:
                raise PlanError(f"{path}: episode {p['episode']}: run ranges must ascend without overlap")
            last = b
    return out


# -- length of a line, as anime.build lays it out ------------------------------------------------------------------
class Estimator:
    """Seconds of lines and scenes with anime.build's defaults (the same arithmetic as eve_burst's
    ``episode_plan.Estimator``, which ``check_adaptation.py`` uses): a recording, a movie or a sound by its own
    length, an unrecorded line by its characters at ``cps`` (0.8 s at least), the pause after it, a gap per scene."""

    def __init__(self, cps: float = 7.0, pause: float = 0.35, scene_gap: float = 0.6, direction: float = 1.0):
        if not (cps > 0) or pause < 0 or scene_gap < 0 or not (direction > 0):
            raise PlanError("--cps and the direction time must be positive, pauses not negative")
        self.cps, self.pause, self.scene_gap, self.direction = cps, pause, scene_gap, direction
        self.cache: dict = {}

    def media(self, p, fn):
        if not isinstance(p, str) or not p:
            return None
        key = (fn.__name__, p)
        if key not in self.cache:
            self.cache[key] = fn(p)
        return self.cache[key]

    @staticmethod
    def spoken(ln: dict) -> bool:
        return ln.get("kind", "dialogue") != "direction" and isinstance(ln.get("text"), str) and bool(ln["text"].strip())

    @staticmethod
    def speech_text(ln: dict) -> str:
        """What is spoken: ``reading``, else the text with its ruby read out (as eve_burst's estimator does)."""
        r = ln.get("reading")
        if isinstance(r, str) and r.strip():
            return r
        return RUBY_RE.sub(lambda m: m.group(2), ln["text"])

    def line(self, ln: dict) -> float:
        pa = ln.get("pauseAfter")
        pa = float(pa) if isinstance(pa, (int, float)) and not isinstance(pa, bool) and 0 <= pa <= 60 else None
        if self.spoken(ln):
            s = self.media(ln.get("voiceFile"), wav_seconds)
            if s is None:
                s = max(0.8, len(self.speech_text(ln)) / self.cps)
            return s + (self.pause if pa is None else pa)
        s = self.media(ln.get("video"), mp4_seconds) if ln.get("video") else None
        if s is None:
            s = self.media(ln.get("sfx"), wav_seconds) or self.direction
        return s + (pa or 0.0)

    def scene(self, sc: dict) -> float:
        return self.scene_gap + sum(self.line(ln) for ln in sc.get("lines") or [] if isinstance(ln, dict))


def breakdown(scenes: list[dict], est: Estimator) -> dict:
    """Where the seconds of ``scenes`` go, as ``check_adaptation.py`` counts them: a spoken line with a recording
    (``recorded``), a spoken line without (``unrecorded``), everything not spoken (``direction``: movie, sound,
    silence) and the gap before each scene (``gap``). ``perScene`` has the same per scene. Only the unrecorded
    part shrinks by rewriting; the rest shrinks only by deleting lines (``fixed`` = recorded + direction + gap)."""
    per = []
    for sc in scenes:
        d = {"id": sc.get("id"), "lines": 0, "recordedLines": 0, "unrecordedLines": 0, "directionLines": 0,
             "recorded": 0.0, "unrecorded": 0.0, "direction": 0.0, "gap": est.scene_gap}
        for ln in sc.get("lines") or []:
            if not isinstance(ln, dict):
                continue
            c = ("recorded" if ln.get("voiceFile") else "unrecorded") if Estimator.spoken(ln) else "direction"
            d["lines"] += 1
            d[c + "Lines"] += 1
            d[c] += est.line(ln)
        d["total"] = d["recorded"] + d["unrecorded"] + d["direction"] + d["gap"]
        per.append(d)
    tot = {k: sum(p[k] for p in per) for k in ("recorded", "unrecorded", "direction", "gap", "total")}
    return {"seconds": tot, "perScene": per, "fixed": tot["recorded"] + tot["direction"] + tot["gap"]}


# -- folding -------------------------------------------------------------------------------------------------------
def scene_head(sc: dict) -> str:
    t = sc.get("title")
    return t.split(" ", 1)[0] if isinstance(t, str) and t else "?"


def fold_repeats(scenes: list[dict], min_run: int = 3) -> tuple[list[dict], dict]:
    """Drop passages shown before: ``min_run`` or more spoken lines in a row (directions between do not break
    the row, a new run of the game does) whose speaker, text and recording were all shown before in the same
    scene of the game, in this run (``rerun``) or in an earlier run of these scenes (``revisit``). A scene left
    with no lines is dropped. The input is not changed. Returns (scenes, info); ``info["dropped"]`` has the
    ``(id, kind, recorded)`` of every dropped line."""
    flat = []   # (scene index, line index, line, run)
    for i, sc in enumerate(scenes):
        run = N.scene_run(sc)
        for j, ln in enumerate(sc.get("lines") or []):
            if isinstance(ln, dict):
                flat.append((i, j, ln, run))
    first_run: dict = {}
    kind: list = [None] * len(flat)
    for k, (i, _j, ln, run) in enumerate(flat):
        if not Estimator.spoken(ln):
            continue
        key = (scene_head(scenes[i]), ln.get("speaker"), ln.get("text"), ln.get("voiceFile"))
        if key in first_run:
            kind[k] = "rerun" if first_run[key] == run else "revisit"
        else:
            first_run[key] = run
    drop: set = set()
    if min_run > 0:
        k = 0
        n = len(flat)
        while k < n:
            if kind[k] is None:
                k += 1
                continue
            m, row = k, []
            while m < n and flat[m][3] == flat[k][3] and (kind[m] is not None or not Estimator.spoken(flat[m][2])):
                if kind[m] is not None:
                    row.append(m)
                m += 1
            if len(row) >= min_run:
                drop.update(row)
            k = max(m, k + 1)
    gone = {(flat[k][0], flat[k][1]): kind[k] for k in drop}
    out, dropped, scenes_dropped = [], [], []
    for i, sc in enumerate(scenes):
        lines = []
        for j, ln in enumerate(sc.get("lines") or []):
            if not isinstance(ln, dict):
                continue
            if (i, j) in gone:
                dropped.append((ln.get("id"), gone[(i, j)], bool(ln.get("voiceFile"))))
                continue
            lines.append(ln)
        if not lines:
            scenes_dropped.append(sc.get("id"))
            continue
        new = dict(sc)
        new["lines"] = lines
        out.append(new)
    return out, {"dropped": dropped, "scenesDropped": scenes_dropped}


# -- candidates ----------------------------------------------------------------------------------------------------
def stock_phrases(segments: list[dict], texts: dict) -> set:
    """Short texts that show up in many separate reaction segments of investigation commands."""
    seen = collections.defaultdict(set)
    for k, seg in enumerate(segments):
        if not seg.get("command"):
            continue
        for lid in seg.get("lines") or []:
            t = texts.get(lid)
            if t and len(t) <= STOCK_MAX_CHARS:
                seen[t].add(k)
    return {t for t, s in seen.items() if len(s) >= STOCK_MIN_SEGMENTS}


def operation_text(ln: dict) -> bool:
    t = ln.get("text")
    return isinstance(t, str) and bool(OPERATION_RE.search(unicodedata.normalize("NFKC", t)))


def candidates(scenes: list[dict], segments: list[dict], stock: set, est: Estimator) -> dict:
    """Ids of lines that may go when the draft is cut, without removing them. One class per line, in this order:
    ``detour`` (a 9xx scene), ``reaction`` (the whole reply of an investigation command when it is short or a stock
    phrase), ``dots`` (an unrecorded line with nothing but marks), ``operation`` (an unrecorded line that names the
    controls of the game, with the unrecorded lines next to it in the same stretch: ``OPERATION_CONTEXT`` before
    and after, and between two such lines at most ``OPERATION_GAP`` apart) and ``narration_run`` (five or more
    unrecorded narration lines in a row in one scene: a description of a place or a thing, an explanation; sound
    directions between them do not break the row). ``operationHits`` has the lines that name the controls
    themselves (they are inside ``operation`` unless an earlier class took them)."""
    by_id: dict = {}
    detour_scene = set()
    for sc in scenes:
        m = HEAD_NO_RE.match(scene_head(sc))
        for ln in sc.get("lines") or []:
            if isinstance(ln, dict) and isinstance(ln.get("id"), str):
                by_id[ln["id"]] = ln
        if m and int(m.group(1)) >= 900:
            detour_scene.add(sc.get("id"))
    out = {"detour": [], "reaction": [], "dots": [], "operation": [], "narration_run": [], "operationHits": [],
           "narration_runs": 0}
    taken: set = set()
    for sc in scenes:
        if sc.get("id") in detour_scene:
            for ln in sc.get("lines") or []:
                out["detour"].append(ln.get("id"))
                taken.add(ln.get("id"))
    for seg in segments:
        if not seg.get("command"):
            continue
        lines = [by_id[i] for i in seg.get("lines") or [] if i in by_id and i not in taken]
        spoken = [ln for ln in lines if Estimator.spoken(ln)]
        if not spoken or len(spoken) > REACTION_MAX_LINES:
            continue
        secs = sum(est.line(ln) for ln in spoken)
        if secs <= REACTION_MAX_SECONDS or any(ln.get("text") in stock for ln in spoken):
            for ln in spoken:
                out["reaction"].append(ln["id"])
                taken.add(ln["id"])
    for sc in scenes:
        for ln in sc.get("lines") or []:
            if (isinstance(ln, dict) and ln.get("id") not in taken and Estimator.spoken(ln)
                    and not ln.get("voiceFile") and SILENT_RE.match(ln["text"])):
                out["dots"].append(ln["id"])
                taken.add(ln["id"])
    for sc in scenes:
        lines = [ln for ln in sc.get("lines") or [] if isinstance(ln, dict)]
        # stretches of unrecorded spoken lines: a recorded line, a movie or a sound ends one
        k = 0
        while k < len(lines):
            if not (Estimator.spoken(lines[k]) and not lines[k].get("voiceFile")):
                k += 1
                continue
            m = k
            while m + 1 < len(lines) and Estimator.spoken(lines[m + 1]) and not lines[m + 1].get("voiceFile"):
                m += 1
            stretch = lines[k: m + 1]
            hits = [j for j, ln in enumerate(stretch) if operation_text(ln)]
            mark: set = set()
            for h in hits:
                mark.update(range(max(0, h - OPERATION_CONTEXT), min(len(stretch), h + OPERATION_CONTEXT + 1)))
            for a_, b_ in zip(hits, hits[1:]):
                if b_ - a_ - 1 <= OPERATION_GAP:
                    mark.update(range(a_, b_ + 1))
            for j, ln in enumerate(stretch):
                if operation_text(ln):
                    out["operationHits"].append(ln["id"])
                if j in mark and ln["id"] not in taken:
                    out["operation"].append(ln["id"])
                    taken.add(ln["id"])
            k = m + 1
    for sc in scenes:
        row: list = []

        def flush(row=row):
            if len(row) >= NARRATION_RUN_MIN:
                before = len(out["narration_run"])
                for ln in row:
                    if ln["id"] not in taken:
                        out["narration_run"].append(ln["id"])
                        taken.add(ln["id"])
                if len(out["narration_run"]) > before:
                    out["narration_runs"] += 1
            row.clear()

        for ln in sc.get("lines") or []:
            if not isinstance(ln, dict):
                continue
            if not Estimator.spoken(ln):
                if ln.get("kind") == "direction" and not ln.get("video"):
                    continue    # a sound between narration lines does not break the row
                flush()
            elif not ln.get("voiceFile") and (ln.get("kind") in ("narration", "monologue") or ln.get("speaker") == "narrator"):
                row.append(ln)
            else:
                flush()
        flush()
    return out


# -- notes ---------------------------------------------------------------------------------------------------------
def id_ranges(ids, order: dict) -> list[tuple[str, str, int]]:
    """Ids as runs of neighbours in ``order`` (id -> position): [(first id, last id, count)]."""
    pos = sorted((order[i], i) for i in set(ids) if i in order)
    out: list = []
    for p, i in pos:
        if out and out[-1][2] == p - 1:
            out[-1][1] = i
            out[-1][2] = p
            out[-1][3] += 1
        else:
            out.append([i, i, p, 1])
    return [(a, b, c) for a, b, _p, c in out]


def ranges_text(ranges, limit: int = MAX_IDS_SHOWN) -> str:
    bits = [f"`{a}`" if a == b else f"`{a}`〜`{b}`（{c} 行）" for a, b, c in ranges[:limit]]
    if len(ranges) > limit:
        bits.append(f"ほか {len(ranges) - limit} 区間")
    return "、".join(bits)


def line_text(ln: dict, names: dict) -> str:
    if ln.get("kind") == "direction":
        if ln.get("video"):
            return "(ムービー)"
        return "(効果音)" if ln.get("sfx") else "(ト書き)"
    who = names.get(ln.get("speaker"), str(ln.get("speaker")))
    rec = "録" if ln.get("voiceFile") else "　"
    return f"{rec} {who}: {ln.get('text', '')}"


def tail_lines(scenes: list[dict], n: int) -> list[dict]:
    flat = [ln for sc in scenes for ln in sc.get("lines") or [] if isinstance(ln, dict)]
    return flat[-n:] if n > 0 else []


def head_lines(scenes: list[dict], n: int) -> list[dict]:
    flat = [ln for sc in scenes for ln in sc.get("lines") or [] if isinstance(ln, dict)]
    return flat[:n] if n > 0 else []


def pov_names(scenes: list[dict], characters: dict) -> collections.Counter:
    c: collections.Counter = collections.Counter()
    for sc in scenes:
        name = (characters.get(sc.get("pov")) or {}).get("name") if sc.get("pov") else None
        if name:
            c[name] += len(sc.get("lines") or [])
    return c


def side_label(povs) -> str:
    names = [p for p in POV_ORDER if p in povs] + sorted(p for p in povs if p not in POV_ORDER)
    return "・".join(names) + "編" if names else ""


def day_text(days: str, month) -> str:
    ds = [d for d in re.split(r"[/,\s]+", days or "") if d.isdigit()]
    m = month if isinstance(month, int) and month > 0 else 8
    if not ds:
        return ""
    return f"{m}月{ds[0]}日" if len(ds) == 1 else f"{m}月{ds[0]}日〜{ds[-1]}日"


# -- the whole job -------------------------------------------------------------------------------------------------
def build(root: str, plan: list[dict], out_dir: str, a) -> dict:
    """Convert, cut, fold and mark. Returns everything the writers need."""
    if not os.path.isdir(os.path.join(root, N.SCENARIO_DIR)):
        raise PlanError(f"{root}: no {N.SCENARIO_DIR} (the dump folder)")
    try:
        assets = N.Assets(root)
        runs = N.load_runs(root)
        conv = N.Converter(assets, out_dir, trace=True)
        whole = conv.convert(runs)
    except N.DumpError as e:
        raise PlanError(str(e)) from e
    whole["title"] = "EVE new generation"
    scenes_all = whole["scenes"]
    texts = {ln["id"]: ln.get("text") for sc in scenes_all for ln in sc["lines"] if isinstance(ln.get("text"), str)}
    stock = stock_phrases(conv.trace["segments"], texts)
    est = Estimator(a.cps, a.pause, a.scene_gap)
    only = set(a.only or [])
    eps: list[dict] = []
    covered: set = set()
    for p in plan:
        sc_ep: list = []
        for lo, hi in p["ranges"]:
            sc_ep.extend(N.scenes_in_runs(scenes_all, lo, hi))
            covered.update(range(lo, hi + 1))
        # a part of a split run (--split-long): the scenes from ``fromScene`` up to, not including, ``untilScene``
        if p.get("fromScene") or p.get("untilScene"):
            at = {sc["id"]: k for k, sc in enumerate(scenes_all)}
            lo_k = at.get(p.get("fromScene"), -1)
            hi_k = at.get(p.get("untilScene"), len(scenes_all))
            sc_ep = [sc for sc in sc_ep if lo_k <= at.get(sc["id"], -1) < hi_k]
        if not sc_ep:
            raise PlanError(f"episode {p['episode']}: no scenes in runs {p['ranges']}")
        folded, finfo = fold_repeats(sc_ep, a.min_run)
        eps.append({"plan": p, "all": sc_ep, "scenes": folded, "fold": finfo,
                    "unfoldedSeconds": sum(est.scene(sc) for sc in sc_ep), "seconds": sum(est.scene(sc) for sc in folded)})
    seg_by_run = collections.defaultdict(list)
    for seg in conv.trace["segments"]:
        seg_by_run[seg["run"]].append(seg)
    runs_of_ep: dict = collections.defaultdict(list)    # run -> the episodes that hold scenes of it (two for a split run)
    for e in eps:
        in_ranges = {r for lo, hi in e["plan"]["ranges"] for r in range(lo, hi + 1)}
        for r in sorted((in_ranges | {N.scene_run(sc) for sc in e["all"]}) - {None}):
            if e not in runs_of_ep[r]:
                runs_of_ep[r].append(e)

    class _EpOfRun:
        """Episode number of a run; of a run shared by two parts, the part that holds a scene of the game scene
        ``head`` (the first one when none does)."""

        @staticmethod
        def get(run, head=None):
            es = runs_of_ep.get(run)
            if not es:
                return None
            if len(es) > 1 and head is not None:
                for e in es:
                    if any(N.scene_run(sc) == run and scene_head(sc) == head for sc in e["all"]):
                        return e["plan"]["episode"]
            return es[0]["plan"]["episode"]

    ep_of_run = _EpOfRun()
    for e in eps:
        e["converter"] = {"segments": 0, "lines": 0, "byScene": collections.Counter()}
    by_n = {e["plan"]["episode"]: e for e in eps}
    for d in conv.trace["dropped"]:
        e = by_n.get(ep_of_run.get(d["run"], d["scene"]))
        if e is not None:
            e["converter"]["segments"] += 1
            e["converter"]["lines"] += len(d["keys"])
            e["converter"]["byScene"][d["scene"]] += len(d["keys"])
    for e in eps:
        runs_here = {N.scene_run(sc) for sc in e["scenes"]}
        segs = [s for r in sorted(x for x in runs_here if x is not None) for s in seg_by_run.get(r, [])]
        e["cand"] = candidates(e["scenes"], segs, stock, est)
        e["bd"] = breakdown(e["scenes"], est)
    # recordings an earlier episode already played: a replay (a memory, a tape) whose own scene is not here
    first_seen: dict = {}
    for e in eps:
        n_here = e["plan"]["episode"]
        e["replay"] = []
        for sc in e["scenes"]:
            for ln in sc["lines"]:
                vf = ln.get("voiceFile")
                if not isinstance(vf, str) or not vf or not Estimator.spoken(ln):
                    continue
                src = first_seen.get(vf)
                if src is None:
                    first_seen[vf] = (n_here, sc["id"], ln["id"], scene_head(sc))
                elif src[0] < n_here:
                    e["replay"].append({"id": ln["id"], "scene": sc["id"], "head": scene_head(sc), "srcEpisode": src[0],
                                        "srcScene": src[1], "srcId": src[2], "srcHead": src[3]})
    # which line of which episode a later episode leans on: a repeat left out there, shown here
    line_ep: dict = {}
    for e in eps:
        for sc in e["scenes"]:
            for ln in sc["lines"]:
                line_ep[ln["id"]] = e["plan"]["episode"]
    later: dict = collections.defaultdict(lambda: collections.defaultdict(lambda: {"ids": set(), "dropped": 0, "runs": set()}))
    for d in conv.trace["dropped"]:
        here = ep_of_run.get(d["run"], d["scene"])
        if here is None:
            continue
        by_src: dict = collections.defaultdict(list)
        for k in d["keys"]:
            lid = conv.shown.get(tuple(k))
            src = line_ep.get(lid) if lid else None
            if src is not None and src < here:
                by_src[src].append(lid)
        for src, ids in by_src.items():
            slot = later[src][(here, d["scene"])]
            slot["ids"].update(ids)
            slot["runs"].add(d["run"])
            slot["dropped"] += len(ids)
    return {"conv": conv, "whole": whole, "eps": eps, "uncovered": sorted(set(r["run"] for r in runs) - covered),
            "later": later, "est": est, "ep_of_run": ep_of_run, "stock": len(stock), "only": only}


def episode_json(whole: dict, e: dict, title: str) -> dict:
    n = e["plan"]["episode"]
    return N.episode_for_runs(whole, e["scenes"], n, title)


def context_md(info: dict, k: int, stem: str, title: str, width: int) -> str:
    eps, whole = info["eps"], info["whole"]
    e = eps[k]
    names = {cid: c.get("name", cid) for cid, c in whole["characters"].items()}
    n = e["plan"]["episode"]
    lines_now = sum(len(sc["lines"]) for sc in e["scenes"])
    minutes = e["seconds"] / 60
    target = e["plan"]["minutes"]
    md = [f"# 第 {n} 話の文脈メモ（{title}）", "",
          "ゲームの台詞を含む。リポジトリに入れない。前後の話の行は**読み取り専用の参照**で、この話の台本には入れない。", "",
          "## 大きさと目標", "",
          f"- 実行 {', '.join(f'{a}-{b}' for a, b in e['plan']['ranges'])}、場面 {len(e['scenes'])}、"
          f"始まり: {e['plan']['starts'] or '?'}、終わり: {e['plan']['ends'] or '?'}",
          f"- 現在 **{lines_now} 行**（録音あり {sum(1 for sc in e['scenes'] for ln in sc['lines'] if ln.get('voiceFile'))}）、"
          f"推定 {minutes:.1f} 分",
          f"- 目標 **{target:g} 分**（拘束条件: {TARGET_MINUTES[0]:g}〜{TARGET_MINUTES[1]:g} 分）。尺で残す割合は {min(1.0, target / minutes) * 100:.0f}%。"
          f"行数 {TARGET_LINES[0]}〜{TARGET_LINES[1]} 行は**目安**で、下回ってよい（尺を優先する）",
          f"- ゲームの通しプレイのままだと {e['plan']['rawLines'] if e['plan']['rawLines'] is not None else '?'} 行。"
          f"変換の段階で同じ内容の繰り返し {e['converter']['segments']} 区間（{e['converter']['lines']} 行）を省いてある"
          + (f"（多い場面: {', '.join(f'{sc_} {c_} 行' for sc_, c_ in e['converter']['byScene'].most_common(3))}）" if e['converter']['lines'] else ""),
          f"- 下書きの時点でさらに畳んだ行: {len(e['fold']['dropped'])} 行（{len(e['fold']['scenesDropped'])} 場面が空になって消えた）"]
    if e["plan"].get("splitNote"):
        md.append(f"- **{e['plan']['splitNote']}**")
    md.append("")
    md += duration_md(e)
    # viewpoint gap
    povs = pov_names(e["scenes"], whole["characters"])
    md += ["## 視点", ""]
    for name, cnt in povs.most_common():
        prev = None
        for j in range(k - 1, -1, -1):
            if name in pov_names(eps[j]["scenes"], whole["characters"]):
                prev = j
                break
        if prev is None:
            md.append(f"- {name}（{cnt} 行）: この話が初めて")
        else:
            md.append(f"- {name}（{cnt} 行）: 前に出たのは第 {eps[prev]['plan']['episode']} 話"
                      f"（間に {k - prev - 1} 話、そこでの最後の場面 `{eps[prev]['scenes'][-1]['id']}`）")
    md.append("")
    # previous episode's end
    md += [f"## 前の話（第 {n - 1} 話）の最後の約 {CONTEXT_BEFORE} 行（参照のみ）", ""]
    if k == 0:
        md += ["（最初の話）", ""]
    else:
        md.append("```")
        md += [f"{ln['id']}  {line_text(ln, names)}" for ln in tail_lines(eps[k - 1]["scenes"], CONTEXT_BEFORE)]
        md += ["```", ""]
    md += [f"## 次の話（第 {n + 1} 話）の最初の約 {CONTEXT_AFTER} 行（参照のみ）", ""]
    if k + 1 >= len(eps):
        md += ["（最後の話）", ""]
    else:
        md.append("```")
        md += [f"{ln['id']}  {line_text(ln, names)}" for ln in head_lines(eps[k + 1]["scenes"], CONTEXT_AFTER)]
        md += ["```", ""]
    # revisits
    order = {ln["id"]: p for p, ln in enumerate(ln for sc in e["scenes"] for ln in sc["lines"])}
    md += ["## 後の話で再訪されるシーン（ここで削ると後で内容が消える行）", "",
           "後の話がこの話の場面をもう一度通る所。そこでは**前と同じ内容の繰り返しを下書きの時点で省いてある**ので、"
           "下の行を削ると、再訪した話ではその内容がどこにも出なくなる。削るなら、再訪した話の側が成り立つかを見る。", ""]
    deps = info["later"].get(n, {})
    if not deps:
        md += ["（なし）", ""]
    else:
        for (ep2, scene), slot in sorted(deps.items(), key=lambda kv: (kv[0][0], kv[0][1])):
            rr = id_ranges(slot["ids"], order)
            md.append(f"- 第 {ep2} 話の `{scene}`（実行 {', '.join(str(r) for r in sorted(slot['runs']))}、"
                      f"省かれた繰り返し {slot['dropped']} 行）が頼る行: {ranges_text(rr)}")
        md.append("")
    md += replay_md(e)
    # characters
    md += ["## 登場人物と録音あり／なしの行", "", "| 人物 | 録音あり | 録音なし |", "|---|---|---|"]
    rec: collections.Counter = collections.Counter()
    unrec: collections.Counter = collections.Counter()
    for sc in e["scenes"]:
        for ln in sc["lines"]:
            if Estimator.spoken(ln):
                (rec if ln.get("voiceFile") else unrec)[names.get(ln.get("speaker"), str(ln.get("speaker")))] += 1
    for who in sorted(set(rec) | set(unrec), key=lambda w: (-(rec[w] + unrec[w]), w)):
        md.append(f"| {who} | {rec[who]} | {unrec[who]} |")
    md += ["", f"合計: 録音あり {sum(rec.values())} 行（**削除のみ**）、録音なし {sum(unrec.values())} 行（書き換え・統合可）", ""]
    # candidates
    c = e["cand"]
    md += ["## 削る候補（印だけ。何も消していない）", "",
           f"- 9xx の寄り道: {len(c['detour'])} 行、短い反応: {len(c['reaction'])} 行、「…」だけの行: {len(c['dots'])} 行"
           f"（`{stem}.ep{n:0{width}d}.candidates.json` に行 id の一覧）",
           f"- 操作説明（`operation`、ボタン名・アイコン・L1/R1 などを含む録音なしの行とその前後の同じ区間）: "
           f"{len(c['operation'])} 行（語を含む行そのものは `operationHits` に {len(c['operationHits'])} 行）",
           f"- 録音なしの語りが {NARRATION_RUN_MIN} 行以上続く区間（`narration_run`、情景・内装・説明）: "
           f"{len(c['narration_run'])} 行、{c['narration_runs']} 区間",
           "- 印の行は削った量の一部にすぎない。尺を縮めたいなら、印のない所（録音なしの語りが続く区間、"
           "ゲームの操作説明、録音のある行そのもの）も場面ごとの表で見て削る。", ""]
    return "\n".join(md) + "\n"


def minutes(sec: float) -> str:
    return f"{sec / 60:.1f}"


def duration_md(e: dict) -> list[str]:
    """The section of the context note about where the minutes go and how far the unrecorded lines may be cut."""
    bd = e["bd"]
    s = bd["seconds"]
    target = e["plan"]["minutes"]
    fixed = bd["fixed"] / 60
    lo, hi = TARGET_MINUTES
    unrec = s["unrecorded"] / 60
    md = ["## 尺の内訳（下書きの推定、anime.build と同じ見積もり）", "",
          "| 録音あり | 録音なし | ト書き（ムービー・効果音・無音） | 場面の間 | 合計 |", "|---|---|---|---|---|",
          f"| {minutes(s['recorded'])} 分 | {minutes(s['unrecorded'])} 分 | {minutes(s['direction'])} 分 | "
          f"{minutes(s['gap'])} 分（{len(bd['perScene'])} 場面） | {minutes(s['total'])} 分 |", "",
          f"- **削れない分**（録音あり + ト書き + 場面の間。録音のある行やムービー・場面を削除しない限り縮まない）: **{fixed:.1f} 分**。"
          f"録音なしを書き換え・統合で縮めるのは、このうち録音なしの {unrec:.1f} 分だけ。統合では尺は縮まない"
          f"（文字数がそのまま尺、7 文字/秒）。縮むのは削除と、文字数を減らす要約だけ"]
    room, room_hi, room_lo = target - fixed, hi - fixed, lo - fixed
    if room >= 0:
        md.append(f"- **録音なしを {room:.1f} 分まで**（目標 {target:g} 分 − 削れない分 {fixed:.1f} 分）。今 {unrec:.1f} 分なので"
                  + (f"約 {unrec - room:.1f} 分減らす（{room / unrec * 100:.0f}% を残す）" if unrec > room
                     else "この点では削らなくても収まる")
                  + f"。許容の幅では、上限 {hi:g} 分なら {room_hi:.1f} 分まで、下限 {lo:g} 分なら {max(0.0, room_lo):.1f} 分まで")
        if room < 0.3 * unrec:
            md.append("- 録音なしを 3 割以下に絞る話。録音のある行を少し削る方が筋を保ちやすいことがある")
    else:
        need_t = -room
        md.append(f"- **録音なしの目安は負**: 録音なしをすべて削っても目標 {target:g} 分を **{need_t:.1f} 分** 超える。"
                  f"録音のある行（とムービー・効果音・場面）を**少なくとも {need_t:.1f} 分**削る必要がある"
                  + (f"。上限 {hi:g} 分で止めるなら {max(0.0, -room_hi):.1f} 分以上" if room_hi < 0
                     else f"。上限 {hi:g} 分でよければ録音なしは {room_hi:.1f} 分まで")
                  + "。録音なしを何分残すかを決めるなら、その分も録音ありをさらに削る")
    md += ["", "### 場面ごとの分数（下書き）", "",
           "| 場面 | 行数 | 録音あり行 | 録音あり分 | 録音なし分 | ト書き分 | 合計分 |", "|---|---|---|---|---|---|---|"]
    for p in bd["perScene"]:
        md.append(f"| `{p['id']}` | {p['lines']} | {p['recordedLines']} | {minutes(p['recorded'])} | "
                  f"{minutes(p['unrecorded'])} | {minutes(p['direction'])} | {minutes(p['total'])} |")
    md += [f"| 計 | {sum(p['lines'] for p in bd['perScene'])} | {sum(p['recordedLines'] for p in bd['perScene'])} | "
           f"{minutes(s['recorded'])} | {minutes(s['unrecorded'])} | {minutes(s['direction'])} | {minutes(s['total'])} |", "",
           "場面の「合計分」には場面の間（0.6 秒）を含む。録音ありの分が多い場面は、そこを削るかどうかが尺を決める。", ""]
    return md


def replay_md(e: dict) -> list[str]:
    """Recorded lines of this episode that an earlier episode already played (the same recording): a replay of
    a memory or a tape whose own scene is not in this episode, or a scene seen again."""
    md = ["## この話の回想（前の話で出た録音をもう一度流す行）", "",
          "同じ録音（`voiceFile`）が前の話に出ている行。元の場面がこの話に無いので、前振りが無いと意味が通らない。"
          "削ってよいが、残すなら**出どころ**（下の話・場面）を見て、何の回想かを前後の行で分かるようにする。"
          "`同じ場面の再訪` は、この場面自体を前の話で一度通ったもの（回想ではなく同じ場所に戻った）。", ""]
    rp = e.get("replay") or []
    if not rp:
        return md + ["（なし）", ""]
    groups: list = []
    for r in rp:
        key = (r["srcEpisode"], r["srcScene"], r["scene"])
        if groups and groups[-1]["key"] == key:
            groups[-1]["rows"].append(r)
        else:
            groups.append({"key": key, "rows": [r]})
    md.append(f"録音の再生 {len(rp)} 行、{len(groups)} 区間。")
    md.append("")
    for g in groups[:MAX_REPLAY_GROUPS]:
        rows = g["rows"]
        first, last = rows[0], rows[-1]
        kind = "同じ場面の再訪" if first["head"] == first["srcHead"] else "別の場面での再生（回想）"
        a, b = first["id"], last["id"]
        ids = f"`{a}`" if a == b else f"`{a}`〜`{b}`"
        sa, sb = first["srcId"], last["srcId"]
        sids = f"`{sa}`" if sa == sb else f"`{sa}`〜`{sb}`"
        md.append(f"- {ids}（{len(rows)} 行、場面 `{first['scene']}`）: 第 {first['srcEpisode']} 話の `{first['srcScene']}` "
                  f"の {sids} と同じ録音 — {kind}")
    if len(groups) > MAX_REPLAY_GROUPS:
        md.append(f"- ほか {len(groups) - MAX_REPLAY_GROUPS} 区間（一覧は先頭 {MAX_REPLAY_GROUPS} 区間まで）")
    md.append("")
    return md


BRIEF_RULES = """\
## 脚色の決まり

前作（`eve.plan.md`）と同じ規則を、今作の数字で。

- **録音のある行**（`voiceFile` あり）は**削除だけ**。`text`・`speaker`・`kind`・`voiceFile` を変えない
  （録音と合わなくなる）。読みを直す `reading` は足してよい。
- **録音の無い行**（主人公の台詞の大半、地の文）は、**筋に影響しない範囲で書き換え・統合してよい**:
  事実・手がかり・人物の関係・伏線・誰が何を知ったかを変えない。言い回しを詰める、続く数行を 1 行に
  まとめる、調べ物の反応を要約する、のは可。書き換えた行には `"generated": true` を付ける（id はそのまま、
  まとめた行は先頭の行の id を残して残りを消す）。
- **新しい行**（場面のつなぎ、ブリッジ）は `"generated": true` と新しい id（`<場面 id>-g01` など）。録音は付けない。
- **順序は入れ替えない**（行も場面も）。場面は消してよいが、新しい場面は作らない。
- **尺が拘束条件**: 1 話 **24〜30 分**（目標の列。推定は anime.build と同じ見積もり）。行数 550〜700 行は**目安**で、
  下回ってよい（尺を優先して 450 行台になっても構わない）。
- **最初に尺の内訳を見る**（文脈メモの「尺の内訳」）。録音あり・ト書き・場面の間は、**削除しない限り縮まない**
  （削れない分）。目標 27 分から削れない分を引いたのが、**録音なしに使える分数**。まずその分数まで録音なしを
  何分縮めるかを決め、場面ごとの表で削る場所に割り振ってから削る。削りながら尺を測り直す（削り直しが減る）。
- **統合では尺は縮まない**: 統合した行の長さは文字数そのまま（録音なしの行は 1 秒 7 文字）。尺が縮むのは
  **削除**と、**文字数を減らす要約**だけ。行数を減らすための統合は尺には効かない。
- **録音あり（とムービー・効果音・場面）が長くて目安が負または小さい話は、録音のある行も削る**（削除は可。
  `text`・`speaker`・`kind`・`voiceFile` を変えない規則は変わらない）。録音なしを全部削っても目標に届かない話がある。
  どの録音を残すかは筋で決め、後の話が頼る行（文脈メモの「後の話で再訪されるシーン」）は気をつける。
- **前振りを消したら受けを見る**: 前振りの行（問いかけ、指示、状況の説明）を消すと、受けの録音が宙に浮く
  （何に答えているか分からない）。削り終わったら、**脚色後の台本を最初から最後まで通して読む**
  （`adapt_tools.py view` の出力で十分）。
- 終わったら `python tools/eve_ng/adapt_tools.py check --source <下書き> --edited <脚色後> --min 24 --max 30`
  （`tools/eve_burst/check_adaptation.py` を呼び、行数・録音の保持数・generated の数を表にする）と
  `script.validate` がエラー 0。

### 今作で足すこと

- **視点と順序**: 話はゲームの再生順のまま、サイトチェンジの区間で切ってある。1 話の中で視点が変わる話（第 20 話）もある。
  場面の `pov` と `transition: "fade"`（視点の切り替わり）は消さない。
- **下書きで畳んだもの**: 同じ場面で前に出た行が 3 行以上続く所だけ（再訪・出し直し）。ゲームの総当たりや
  ループ（K5_005、M4_004 など）は 1 回ぶんだけ残してある（変換器の段階で）。それ以外は読まずに消していない。
- **削る候補**（`<stem>.epNN.candidates.json`）: 9xx の寄り道（`detour`）、調べ物の短い反応（`reaction`）、
  「…」だけの行（`dots`）、ゲームの操作説明（`operation`: ボタン名・アイコン・L1/R1 などを含む録音なしの行と、
  その前後の同じ区間）、録音なしの語りが 5 行以上続く区間（`narration_run`: 情景・内装・説明）。**印だけ**で、
  削るかどうかは筋を見て決める。寄り道の中にも手がかりはありうる。**印の行は削る量の一部にすぎない**
  （前作の試しでは、印は削った量の 1 割未満。本当に削ったのは操作説明のかたまりと、録音なしの語りが続く区間）。
- **文脈メモ**（`<stem>.epNN.context.md`）: 前の話の終わりと次の話の始まり（読み取り専用）、
  尺の内訳（録音あり／録音なし／ト書き／場面の間の分数、場面ごとの表、録音なしに使える分数の目安）、
  この話の視点が前に出てからの空き、後の話で再訪される場面（その繰り返しは省いてあるので、ここで削ると
  再訪した側で内容が消える行の範囲）、この話にある**前の話の録音の再生**（回想の出どころの話・場面）、
  登場人物ごとの録音あり／なし。脚色の前に読む。
- **道具**（`tools/eve_ng/adapt_tools.py`）: `stats`（尺の内訳）、`view`（1 行ごとの秒数と場面ごとの小計）、
  `combine`（何段かの指示ファイルを重ねて 1 つにする。規則はファイルの docstring）、`check`。
  指示の適用は前作の `tools/eve_burst/adapt.py apply`。
- **録音だけで長い話**: 録音のある行だけで `--max-recorded-minutes`（既定 30 分）を超える話は、下の表で
  印が付く。分けるかどうかは**利用者が決める**ので、ここでは分けていない（`--split-long` で分けた版を
  別のフォルダに作って比べられる）。
- **ムービー**（`video` の行）、章扉（日付が変わる合図）は残すのを勧める（日付と場面の頭を示す）。
- **画面の項目**（`expression`、`slot`、`subCg`、`hideCharacters`、`transition`）は元の行のものを引き継ぐ。
  統合した行は先頭の行のものを使う。
- 台詞の入った台本・メモはすべてリポジトリの外に置く。コミットしない。
"""


def plan_md(info: dict, rows: list[dict], stem: str, a, width: int) -> str:
    t = info["conv"].stats
    md = [f"# 話数の計画（{stem}、{len(rows)} 話）", "",
          "plan_a2（利用者の決定、2026-11-11）: ゲームの再生順を崩さず、サイトチェンジの区間を単位に切る。"
          f"1 話の目標は {TARGET_MINUTES[0]:g}〜{TARGET_MINUTES[1]:g} 分（拘束条件）。行数 {TARGET_LINES[0]}〜{TARGET_LINES[1]} 行は目安。", "",
          f"変換: 通しプレイ {t['runs']} 回、{t['lines']} 行（録音あり {sum(t['recordedBySpeaker'].values())}）。"
          f"繰り返しの区間は変換の段階で {t['repeats']['segments']} 区間（{t['repeats']['lines']} 行）省いてある。"
          f"下書きでさらに畳んだ行は全話で {sum(r['folded'] for r in rows)} 行。", "",
          "| 話 | ファイル | タイトル | 実行 | 視点 | 日 | 場面 | 通しの行 | 変換で省いた | 行（録音） | さらに畳んだ | 候補 | 下書き | 目標 | 尺の割合 | 録音あり分 | ト書き分 | 場面の間 | 削れない分 | 録音なし分 | 録音なしの目安 |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        room = r["unrecordedRoomMinutes"]
        md.append(f"| {r['episode']} | `{r['file']}` | {r['title']} | {r['runs']} | {r['povs']} | {r['days']} | {r['scenes']} | "
                  f"{r['rawLines'] if r['rawLines'] is not None else '?'} | {r['converterLines']} | {r['lines']}（{r['voicedLines']}） | {r['folded']} | {r['candidates']['total']} | {r['draftMinutes']} 分 | "
                  f"{r['targetMinutes']:g} 分 | {round(r['keepMinutes'] * 100)}% | {r['recordedMinutes']} | {r['directionMinutes']} | "
                  f"{r['gapMinutes']} | {r['fixedMinutes']} | {r['unrecordedMinutes']} | "
                  + (f"{room} 分" if room >= 0 else f"**負**（録音ありを {-room} 分以上削る）") + " |")
    long_eps = [r for r in rows if r["recordedMinutes"] > a.max_recorded_minutes]
    md += ["", f"### 録音のある行だけで {a.max_recorded_minutes:g} 分を超える話", ""]
    if not long_eps:
        md.append("（なし）")
    else:
        md.append("録音あり分が長い順ではなく話の順。分けるかどうかは利用者が決める（既定では分けていない。"
                  "`--split-long` で場面の境目で分けた版を別のフォルダに作る）。")
        md.append("")
        for r in long_eps:
            md.append(f"- 第 {r['episode']} 話: 録音あり {r['recordedMinutes']} 分、削れない分 {r['fixedMinutes']} 分"
                      f"（目標 {r['targetMinutes']:g} 分に対し録音を {round(r['fixedMinutes'] - r['targetMinutes'], 1)} 分以上削る必要）")
    md += ["", BRIEF_RULES]
    return "\n".join(md) + "\n"


def write_text(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def run_label(e: dict) -> str:
    """The runs of an episode as ``a-b,c``; for a part of a split episode the runs of its scenes."""
    if e["plan"].get("partOf"):
        rs = sorted({N.scene_run(sc) for sc in e["scenes"]} - {None})
        return f"{rs[0]}-{rs[-1]}" if len(rs) > 1 else str(rs[0]) if rs else "?"
    return ",".join(f"{a_}-{b_}" if a_ != b_ else str(a_) for a_, b_ in e["plan"]["ranges"])


def write_outputs(info: dict, out_dir: str, stem: str, a) -> list[dict]:
    os.makedirs(out_dir, exist_ok=True)
    conv, whole, eps = info["conv"], info["whole"], info["eps"]
    for rgb, fn in conv.solid.items():
        with open(os.path.join(out_dir, fn), "wb") as fh:
            fh.write(N.solid_png(rgb))
    width = max(2, len(str(len(eps))))
    est = info["est"]
    rows = []
    titles = {}
    for e in eps:
        n = e["plan"]["episode"]
        povs = pov_names(e["scenes"], whole["characters"])
        month = next((sc.get("_meta", {}).get("month") for sc in e["scenes"] if sc.get("_meta", {}).get("month")), 8)
        titles[n] = f"第{n}話 {side_label(povs)} {day_text(e['plan']['days'], month)}".strip()
        if e["plan"].get("partOf"):
            titles[n] += f"（{e['plan']['partOf'][0]}/{e['plan']['partOf'][1]}）"
    for k, e in enumerate(eps):
        n = e["plan"]["episode"]
        if info["only"] and n not in info["only"]:
            continue
        name = f"{stem}.ep{n:0{width}d}.fcscript.json"
        ep = episode_json(whole, e, titles[n])
        N.write_json(os.path.join(out_dir, name), ep)
        scenes = e["scenes"]
        lines = sum(len(sc["lines"]) for sc in scenes)
        voiced = sum(1 for sc in scenes for ln in sc["lines"] if ln.get("voiceFile"))
        spoken = sum(1 for sc in scenes for ln in sc["lines"] if Estimator.spoken(ln))
        spoken_rec = sum(1 for sc in scenes for ln in sc["lines"] if Estimator.spoken(ln) and ln.get("voiceFile"))
        folded = len(e["fold"]["dropped"])
        by_kind = collections.Counter(k2 or "?" for _i, k2, _r in e["fold"]["dropped"])
        c = e["cand"]
        cand_path = f"{stem}.ep{n:0{width}d}.candidates.json"
        N.write_json(os.path.join(out_dir, cand_path), {
            "episode": n, "detour": c["detour"], "reaction": c["reaction"], "dots": c["dots"], "operation": c["operation"],
            "narration_run": c["narration_run"], "operationHits": c["operationHits"], "narrationRuns": c["narration_runs"]})
        bd = e["bd"]
        bs = bd["seconds"]
        minutes = e["seconds"] / 60
        draft_all_min = e["unfoldedSeconds"] / 60
        target = e["plan"]["minutes"]
        row = {
            "episode": n, "file": name, "title": titles[n], "runs": run_label(e),
            "povs": side_label(pov_names(scenes, whole["characters"])), "days": e["plan"]["days"],
            "scenes": len(scenes), "lines": lines, "voicedLines": voiced, "spokenLines": spoken, "spokenRecorded": spoken_rec,
            "spokenUnrecorded": spoken - spoken_rec,
            "rawLines": e["plan"]["rawLines"], "converterSegments": e["converter"]["segments"],
            "converterLines": e["converter"]["lines"], "converterByScene": dict(e["converter"]["byScene"].most_common(5)),
            "folded": folded, "foldedRerun": by_kind.get("rerun", 0), "foldedRevisit": by_kind.get("revisit", 0),
            "foldedRecorded": sum(1 for _i, _k, r in e["fold"]["dropped"] if r), "scenesDropped": len(e["fold"]["scenesDropped"]),
            "candidates": {"detour": len(c["detour"]), "reaction": len(c["reaction"]), "dots": len(c["dots"]),
                           "operation": len(c["operation"]), "narration_run": len(c["narration_run"]),
                           "narrationRuns": c["narration_runs"],
                           "total": len(c["detour"]) + len(c["reaction"]) + len(c["dots"]) + len(c["operation"]) + len(c["narration_run"])},
            "recordedMinutes": round(bs["recorded"] / 60, 1), "unrecordedMinutes": round(bs["unrecorded"] / 60, 1),
            "directionMinutes": round(bs["direction"] / 60, 1), "gapMinutes": round(bs["gap"] / 60, 1),
            "fixedMinutes": round(bd["fixed"] / 60, 1), "unrecordedRoomMinutes": round(target - bd["fixed"] / 60, 1),
            "unrecordedRoomAtMaxMinutes": round(TARGET_MINUTES[1] - bd["fixed"] / 60, 1),
            "replayLines": len(e["replay"]), "splitFrom": e["plan"].get("splitFrom"),
            "draftMinutes": round(minutes, 1), "draftMinutesBeforeFold": round(draft_all_min, 1), "targetMinutes": target,
            "keepMinutes": round(min(1.0, target / minutes), 3) if minutes > 0 else 1.0,
            "keepLines": round(min(1.0, 625 / lines), 3) if lines else 1.0,
            "starts": e["plan"]["starts"], "ends": e["plan"]["ends"],
            "firstScene": scenes[0]["id"], "lastScene": scenes[-1]["id"],
        }
        rows.append(row)
        write_text(os.path.join(out_dir, f"{stem}.ep{n:0{width}d}.context.md"), context_md(info, k, stem, titles[n], width))
    all_rows = rows
    write_text(os.path.join(out_dir, f"{stem}.plan.md"), plan_md(info, all_rows, stem, a, width))
    N.write_json(os.path.join(out_dir, f"{stem}.plan.json"), {
        "source": os.path.abspath(a.plan), "root": os.path.abspath(a.root), "minRun": a.min_run, "episodes": all_rows,
        "uncoveredRuns": info["uncovered"], "stockPhrases": info["stock"],
        "estimate": {"cps": est.cps, "pause": est.pause, "sceneGap": est.scene_gap, "directionSeconds": est.direction},
        "targetLines": list(TARGET_LINES), "targetMinutes": list(TARGET_MINUTES)})
    return all_rows


# -- checking ------------------------------------------------------------------------------------------------------
def run_check(path: str, a) -> dict:
    """check_adaptation.py of the first series (draft against itself) and script.validate of filmcraft-cli."""
    res: dict = {}
    try:
        r = subprocess.run([sys.executable, "-X", "utf8", BURST_CHECK, "--source", path, "--edited", path,
                            "--min", "0", "--max", "1000", "--cps", str(a.cps), "--pause", str(a.pause), "--scene-gap", str(a.scene_gap)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
        try:
            d = json.loads(r.stdout)
        except ValueError:
            d = {}
        res["check"] = {"exit": r.returncode, "ok": bool(d.get("ok")), "errors": d.get("errors"), "warnings": d.get("warnings"),
                        "minutes": d.get("minutes"), "draftLines": d.get("draftLines"), "stderr": r.stderr[-300:]}
    except (OSError, subprocess.SubprocessError) as e:
        res["check"] = {"exit": None, "ok": False, "error": str(e)}
    try:
        r = subprocess.run([a.cli, "exec", "script.validate", json.dumps({"path": path})], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600)
        try:
            d = json.loads(r.stdout)
        except ValueError:
            d = {}
        probs = [p for p in d.get("problems") or [] if isinstance(p, dict)]
        kinds = collections.Counter((p.get("severity"), p.get("message")) for p in probs)
        res["validate"] = {"exit": r.returncode, "ok": bool(d.get("ok")), "errors": d.get("errors"),
                           "warnings": sum(1 for p in probs if p.get("severity") == "warning"),
                           "warningKinds": [{"count": c, "message": m} for (s, m), c in kinds.most_common(10) if s == "warning"],
                           "errorList": [p for p in probs if p.get("severity") == "error"][:20], "stderr": r.stderr[-300:]}
    except (OSError, subprocess.SubprocessError) as e:
        res["validate"] = {"exit": None, "ok": False, "error": str(e)}
    return res


# -- splitting a long episode (--split-long) --------------------------------------------------------------------------
SPLIT_BALANCE_WEIGHT = 16.0     # score of a break: its quality minus this times the share of the recorded minutes it is off the even cut
SPLIT_MIN_SHARE = 0.6           # each part keeps at least this share of an even part's recorded minutes, when that is possible


def boundary_quality(prev: dict, nxt: dict) -> float:
    """How good a place to end an episode the break between two scenes is. Any break between scenes will do; a break
    between runs of the game (a site change of the play-through) is worth most with a change of day, then a movie that
    opens the next scene (a chapter card), a change of viewpoint, a fade, and a little for a new background."""
    q = 0.0
    ra, rb = N.scene_run(prev), N.scene_run(nxt)
    if ra is not None and rb is not None and ra != rb:
        q += 2.0
    if str(prev.get("when") or "")[:3] != str(nxt.get("when") or "")[:3]:
        q += 2.0
    first = next((ln for ln in nxt.get("lines") or [] if isinstance(ln, dict)), None)
    if first is not None and first.get("video"):
        q += 2.0
    if prev.get("pov") != nxt.get("pov"):
        q += 1.5
    if nxt.get("transition") == "fade":
        q += 1.0
    if prev.get("background") != nxt.get("background"):
        q += 0.25
    return q


def choose_cuts(scenes: list[dict], recorded: list[float], parts: int, max_recorded: float) -> tuple[list[int], bool]:
    """Indexes of the scenes that start parts 2..``parts``. Each part should hold at most ``max_recorded`` seconds of
    recorded lines and not much less than an even share (``SPLIT_MIN_SHARE``); among the breaks that allow that the one
    with the best ``boundary_quality`` minus the imbalance penalty wins. Returns (cuts, True), or (what could be cut,
    False) when there are not enough breaks."""
    n = len(scenes)
    cum = [0.0]
    for r in recorded:
        cum.append(cum[-1] + r)
    total = cum[-1]
    quality = {b: boundary_quality(scenes[b - 1], scenes[b]) for b in range(1, n)}
    cuts: list = []
    last = 0
    for j in range(1, parts):
        pool = [b for b in sorted(quality) if b > last]
        if not pool:
            return cuts, False
        even = total * j / parts
        part_even = total / parts

        def feasible(b, share, j=j, last=last):
            size = cum[b] - cum[last]
            return (size <= max_recorded + 1e-6 and total - cum[b] <= (parts - j) * max_recorded + 1e-6
                    and size >= share * part_even)

        use = []
        for share in (SPLIT_MIN_SHARE, 0.0):
            use = [b for b in pool if feasible(b, share)]
            if use:
                break
        use = use or pool
        best = max(use, key=lambda b: (quality[b] - (SPLIT_BALANCE_WEIGHT * abs(cum[b] - even) / total if total > 0 else 0.0), -b))
        cuts.append(best)
        last = best
    return cuts, True


def clip_ranges(ranges: list, lo, hi) -> list:
    """The run ranges restricted to runs ``lo``..``hi`` (``None`` = no limit)."""
    out = []
    for a, b in ranges:
        a2 = a if lo is None else max(a, lo)
        b2 = b if hi is None else min(b, hi)
        if a2 <= b2:
            out.append((a2, b2))
    return out


def plan_split(info: dict, a) -> tuple[list[dict], list[dict]]:
    """A new plan in which every episode whose recorded lines alone take more than ``a.max_recorded_minutes`` is cut
    into ``ceil(recorded / max)`` episodes at breaks between scenes (renumbered 1..), and a report row per original
    episode. A part gets ``fromScene`` / ``untilScene`` (the scenes of its runs from the first up to, not including,
    the first scene of the next part), so a run of the game may be shared by two parts. Rows that are not split are
    kept as they are."""
    new_plan: list = []
    report: list = []
    for e in info["eps"]:
        p = e["plan"]
        scenes = e["scenes"]
        rec = [s["recorded"] for s in e["bd"]["perScene"]]
        rec_min = sum(rec) / 60.0
        row = {"episode": p["episode"], "recordedMinutes": round(rec_min, 1), "parts": 1, "status": "kept"}
        runs = [N.scene_run(sc) for sc in scenes]
        parts = int(-(-rec_min // a.max_recorded_minutes)) if rec_min > a.max_recorded_minutes else 1
        cuts: list = []
        if parts > 1:
            if any(r is None for r in runs) or runs != sorted(runs):
                row["status"] = "not split: the scenes are not in the order of the runs"
            else:
                cuts, enough = choose_cuts(scenes, rec, parts, a.max_recorded_minutes * 60.0)
                if not cuts:
                    row["status"] = "not split: no break between scenes"
                elif not enough:
                    row["status"] = f"split in {len(cuts) + 1} (wanted {parts}: not enough breaks)"
        if not cuts:
            q = dict(p)
            q["episode"] = len(new_plan) + 1
            new_plan.append(q)
            row["newEpisodes"] = [q["episode"]]
            report.append(row)
            continue
        bounds = [0] + cuts + [len(scenes)]
        total_parts = len(bounds) - 1
        row["parts"] = total_parts
        if row["status"] == "kept":
            row["status"] = f"split in {total_parts}"
        row["newEpisodes"] = []
        row["cuts"] = []
        for i in range(total_parts):
            first_k, next_k = bounds[i], bounds[i + 1]
            q = dict(p)
            q["episode"] = len(new_plan) + 1
            q["ranges"] = clip_ranges(p["ranges"], runs[first_k] if i > 0 else None, runs[next_k] if i + 1 < total_parts else None)
            q["fromScene"] = scenes[first_k]["id"] if i > 0 else None
            q["untilScene"] = scenes[next_k]["id"] if i + 1 < total_parts else None
            q["rawLines"] = None
            q["rawRecorded"] = None
            q["splitFrom"] = p["episode"]
            q["partOf"] = (i + 1, total_parts)
            q["starts"] = p["starts"] if i == 0 else f"分割点（`{scenes[first_k]['id']}` から、前の話の続き）"
            q["ends"] = p["ends"] if i == total_parts - 1 else f"分割点（次の話は `{scenes[next_k]['id']}` から）"
            q["splitNote"] = (f"元の第 {p['episode']} 話（録音あり {rec_min:.1f} 分）を場面の境目で {total_parts} つに分けた"
                              f" {i + 1}/{total_parts} 番目。前後の話の番号もこの分け方のもの")
            new_plan.append(q)
            row["newEpisodes"].append(q["episode"])
            if i + 1 < total_parts:
                nxt, prev = scenes[next_k], scenes[next_k - 1]
                first = next((ln for ln in nxt["lines"] if isinstance(ln, dict)), {}) or {}
                row["cuts"].append({"beforeScene": nxt["id"], "afterScene": prev["id"], "run": runs[next_k],
                                    "quality": boundary_quality(prev, nxt), "siteChange": runs[next_k] != runs[next_k - 1],
                                    "dayChange": str(prev.get("when") or "")[:3] != str(nxt.get("when") or "")[:3],
                                    "viewpointChange": prev.get("pov") != nxt.get("pov"),
                                    "fade": nxt.get("transition") == "fade", "movieOpensNext": bool(first.get("video"))})
        report.append(row)
    return new_plan, report


def split_md(report: list[dict], rows: list[dict], a) -> str:
    by_ep = {r["episode"]: r for r in rows}
    md = [f"# 長い話の分割（`--split-long`、録音のある行だけで {a.max_recorded_minutes:g} 分超を分けた版）", "",
          "利用者が分けるかどうかを決めるための比較用。**既定の 29 話の版は分けていない**。分け方は、場面の境目で切り、"
          "実行（プレイの区切り＝サイトチェンジ）の境目・日が変わる所・章のムービーが次の場面を開く所・視点が変わる所・"
          "フェードを良い切れ目とし、録音あり分が各話で上限以下・ほぼ等分になるものを選んだ。実行の途中で切った話は、"
          "同じ実行が前後の話に分かれる。", "",
          "| 元の話 | 元の録音あり分 | 結果 | 新しい話 | 切れ目 |", "|---|---|---|---|---|"]
    for r in report:
        if r["parts"] == 1 and r["status"] == "kept":
            continue
        cuts = "; ".join(f"`{c['beforeScene']}` の前（実行 {c['run']}"
                         + ("、サイトチェンジ" if c["siteChange"] else "、実行の途中") + ("、フェード" if c["fade"] else "")
                         + ("、日が変わる" if c["dayChange"] else "") + ("、視点が変わる" if c["viewpointChange"] else "")
                         + ("、ムービーで始まる" if c["movieOpensNext"] else "") + "）" for c in r.get("cuts", []))
        md.append(f"| {r['episode']} | {r['recordedMinutes']} 分 | {r['status']} | {', '.join(str(x) for x in r['newEpisodes'])} | {cuts or '-'} |")
    md += ["", "## 分けた話の表（新しい番号）", "",
           "| 新しい話 | 元の話 | 場面 | 行（録音） | 録音あり分 | 録音なし分 | ト書き分 | 場面の間 | 削れない分 | 録音なしの目安 | 下書き分 |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in report:
        if r["parts"] == 1:
            continue
        for n in r["newEpisodes"]:
            x = by_ep.get(n)
            if x is None:
                continue
            room = x["unrecordedRoomMinutes"]
            md.append(f"| {n} | {r['episode']} | {x['scenes']} | {x['lines']}（{x['voicedLines']}） | {x['recordedMinutes']} | "
                      f"{x['unrecordedMinutes']} | {x['directionMinutes']} | {x['gapMinutes']} | {x['fixedMinutes']} | "
                      + (f"{room} 分" if room >= 0 else f"負（{-room} 分以上削る）") + f" | {x['draftMinutes']} |")
    md += ["", "## 話数", "",
           f"分けた版は {len(rows)} 話（もとは {len(report)} 話）。番号は分けた後のもので、元の話との対応は上の表。", ""]
    return "\n".join(md) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=DEFAULT_ROOT, help="the dump folder (read only)")
    ap.add_argument("--plan", default=DEFAULT_PLAN, help="plan_a2.tsv of runtime_estimate.py")
    ap.add_argument("--out-dir", default=DEFAULT_OUT, help="folder for the drafts and notes (outside the repository)")
    ap.add_argument("--work", default=DEFAULT_WORK, help="scratch folder for the check output (lost on reboot); default %s" % DEFAULT_WORK)
    ap.add_argument("--stem", default="eve_ng", help="file name start (default eve_ng)")
    ap.add_argument("--only", type=int, action="append", help="write only this episode (repeatable); the plan is still computed for all")
    ap.add_argument("--min-run", type=int, default=3, help="fold passages shown before of at least this many lines (default 3; 0 = fold nothing)")
    ap.add_argument("--cps", type=float, default=7.0)
    ap.add_argument("--pause", type=float, default=0.35)
    ap.add_argument("--scene-gap", type=float, default=0.6)
    ap.add_argument("--validate", action="store_true", help="check every written draft (check_adaptation.py and script.validate)")
    ap.add_argument("--cli", default=DEFAULT_CLI, help="filmcraft-cli for --validate")
    ap.add_argument("--max-recorded-minutes", type=float, default=DEFAULT_MAX_RECORDED_MINUTES,
                    help="an episode whose recorded lines alone are longer than this is listed as long (default %g)" % DEFAULT_MAX_RECORDED_MINUTES)
    ap.add_argument("--split-long", action="store_true",
                    help="also write a version in which the long episodes are cut at a break between runs, into --split-out-dir "
                         "(never the default: the user decides whether to split)")
    ap.add_argument("--split-out-dir", help="folder for the split version (default: --out-dir with _split added)")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", a.stem):
        print("episode_plan: --stem: use 1-64 letters, digits, _ . -", file=sys.stderr)
        return 2
    if a.min_run < 0:
        print("episode_plan: --min-run must not be negative", file=sys.stderr)
        return 2
    repo = os.path.normcase(os.path.abspath(REPO))
    out_abs = os.path.normcase(os.path.abspath(a.out_dir))
    if out_abs == repo or out_abs.startswith(repo + os.sep):
        print("episode_plan: --out-dir is inside the repository: the drafts hold the game's lines and must stay outside", file=sys.stderr)
        return 2
    if not (0 < a.max_recorded_minutes <= 600):
        print("episode_plan: --max-recorded-minutes must be between 0 and 600", file=sys.stderr)
        return 2
    split_dir = os.path.abspath(a.split_out_dir or (a.out_dir.rstrip("/\\") + "_split"))
    if a.split_long:
        s_abs = os.path.normcase(split_dir)
        if s_abs == repo or s_abs.startswith(repo + os.sep):
            print("episode_plan: --split-out-dir is inside the repository: the drafts hold the game's lines and must stay outside", file=sys.stderr)
            return 2
        if s_abs == out_abs:
            print("episode_plan: --split-out-dir must differ from --out-dir", file=sys.stderr)
            return 2
    split_rows: list = []
    split_report: list = []
    try:
        plan = read_plan(a.plan)
        info = build(a.root, plan, os.path.abspath(a.out_dir), a)
        rows = write_outputs(info, os.path.abspath(a.out_dir), a.stem, a)
        verify = []
        if a.validate:
            os.makedirs(a.work, exist_ok=True)
            for r in rows:
                v = run_check(os.path.join(os.path.abspath(a.out_dir), r["file"]), a)
                v["episode"] = r["episode"]
                verify.append(v)
            N.write_json(os.path.join(os.path.abspath(a.out_dir), f"{a.stem}.verify.json"), verify)
        if a.split_long:
            new_plan, split_report = plan_split(info, a)
            a2 = argparse.Namespace(**vars(a))
            a2.only = [n for r in split_report if r["episode"] in set(a.only or []) for n in r["newEpisodes"]] if a.only else None
            info2 = build(a.root, new_plan, split_dir, a2)
            split_rows = write_outputs(info2, split_dir, a.stem, a2)
            write_text(os.path.join(split_dir, f"{a.stem}.split.md"), split_md(split_report, split_rows, a))
            N.write_json(os.path.join(split_dir, f"{a.stem}.split.json"), {"maxRecordedMinutes": a.max_recorded_minutes, "episodes": split_report})
            if a.validate:
                sv = []
                for r in split_rows:
                    v = run_check(os.path.join(split_dir, r["file"]), a)
                    v["episode"] = r["episode"]
                    sv.append(v)
                N.write_json(os.path.join(split_dir, f"{a.stem}.verify.json"), sv)
                verify += sv
    except PlanError as e:
        print(f"episode_plan: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"episode_plan: {e}", file=sys.stderr)
        return 2
    def show(rs):
        for r in rs:
            room = r["unrecordedRoomMinutes"]
            print(f"{r['episode']:2d} runs {r['runs']:<10} lines {r['lines']:5d} (rec {r['voicedLines']:4d}) folded {r['folded']:4d} "
                  f"cand {r['candidates']['total']:4d} draft {r['draftMinutes']:6.1f} min -> {r['targetMinutes']:g}  "
                  f"rec {r['recordedMinutes']:5.1f} unrec {r['unrecordedMinutes']:5.1f} dir {r['directionMinutes']:4.1f} gap {r['gapMinutes']:4.1f} "
                  f"fixed {r['fixedMinutes']:5.1f} room {room:6.1f}  {r['povs']}"
                  + ("  LONG" if r["recordedMinutes"] > a.max_recorded_minutes else ""))

    show(rows)
    long_eps = [r["episode"] for r in rows if r["recordedMinutes"] > a.max_recorded_minutes]
    if long_eps:
        print(f"recorded lines alone longer than {a.max_recorded_minutes:g} min: episodes {long_eps} (not split; use --split-long to compare)")
    if split_rows:
        print(f"\n--split-long -> {split_dir}: {len(split_rows)} episodes")
        for r in split_report:
            if r["parts"] > 1 or r["status"] != "kept":
                print(f"  episode {r['episode']} (rec {r['recordedMinutes']} min): {r['status']} -> {r['newEpisodes']}")
        show([r for r in split_rows if r["splitFrom"] is not None])
    if info["uncovered"]:
        print(f"runs in no episode: {info['uncovered']}")
    if verify:
        bad = [v["episode"] for v in verify if not (v["check"].get("ok") and v["validate"].get("ok"))]
        print(f"verify: {len(verify) - len(bad)}/{len(verify)} ok" + (f", failed: {bad}" if bad else ""))
        return 1 if bad else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
