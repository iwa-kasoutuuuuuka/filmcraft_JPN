#!/usr/bin/env python3
"""Runtime estimate and episode split for the "EVE new generation" (PS2) analysis dump.

The dump is read-only input. This tool plays the 266 scene runs of the through-play (``runs`` with
``source`` 通しプレイ in ``01_シナリオ/全命令/<編>/<シーン>.json``) in order and, for every run, adds up:

* lines: a recorded line (``voice`` set) by the length of its WAV file (header only), an unrecorded
  line by its characters at ``--cps`` (at least ``--min-line`` s), then the pause after it
  (``--pause``, the default of ``anime.build``);
* movies (``movie_play`` events) by the ``mvhd`` duration of their mp4;
* a gap at the start of each scene (``--scene-gap``, as ``episode_plan.py`` does).

It then totals by 編 / chapter / date (a chapter-door movie ``k0809d`` ... ``m0816d`` moves that side to
the next day), counts what would be wasted as film (details in ``waste_class``), and drafts three ways to
cut the series into episodes (same length as the first series / one per date / one per chapter).

Constants and where they come from (measured on the first series, ``tools/eve_burst``):

* ``DEFAULT_CPS`` = 7.0 characters per second for an unrecorded line. The first series' final build
  had 5 916 synthesised lines (episodes 2 to 24 under ``eve_out``): 130 201 characters in 18 555.6 s
  = 7.02 characters/s (median of the lines 6.9), which is also ``anime.build``'s ``charsPerSecond``.
  Original recordings are slower (4 815 lines: 5.67 characters/s); this tool uses the recording's own
  length wherever there is one, so that figure only matters as a check (the summary prints the same
  ratio for this dump).
* ``DEFAULT_PAUSE`` = 0.35 s after a spoken line (``anime.build`` ``pause``), ``DEFAULT_MIN_LINE`` = 0.8 s,
  ``DEFAULT_SCENE_GAP`` = 0.6 s (``episode_plan.Estimator``).
* ``DEFAULT_KEEP`` = 0.41: the first series kept about 14.9 h of the 36.3 h that were left after its
  trimming of passages shown again (``docs/knowhow/eve-burst-convert.md``, "A series of episodes"; 14.9 h is 38 %
  of the 39 h unedited), 24 to 30 minutes per episode (``docs/knowhow/eve-burst-plan.md`` section 6, decision 1).
  Here the keep ratio applies to the play time without the waste candidates (``net``), which is the
  counterpart of that trimmed 36.3 h.

No text of the game is written into this file or its tests. Outputs (which may hold lines of the game)
go to ``--out`` outside the repository. Everything read is treated as hostile: unreadable files are
skipped and reported, counts are capped, the tool never raises on bad data (exit 2 with a message on a
missing dump). Standard library only.

    python tools/eve_ng/runtime_estimate.py --data "G:/PS2_EVE_NG解析データ" --out "E:/filmcraft_JPN/eve_ng_out/plan"
"""

from __future__ import annotations

import argparse
import collections
import glob
import json
import math
import os
import re
import struct
import sys
import wave

DEFAULT_DATA = r"G:\PS2_EVE_NG解析データ"
DEFAULT_OUT = r"E:\filmcraft_JPN\eve_ng_out\plan"
DEFAULT_WORK = r"R:\eve_ng\plan"
DEFAULT_CPS = 7.0
DEFAULT_PAUSE = 0.35
DEFAULT_MIN_LINE = 0.8
DEFAULT_SCENE_GAP = 0.6
DEFAULT_KEEP = 0.41
DEFAULT_EP_MINUTES = 27.0
THROUGH = "通しプレイ"
HEN_NAMES = {"K": "小次郎編", "M": "まりな編", "E": "終章"}
SIDE_NAMES = {"K": "小次郎", "M": "まりな"}

MAX_SECONDS = 3600.0
MAX_MP4_BOXES = 4096
MAX_RUNS = 5000
MAX_EVENTS_PER_RUN = 2_000_000
MAX_JSON_BYTES = 512 * 1024 * 1024
MAX_TEXT_BYTES = 64 * 1024 * 1024

SCENE_RE = re.compile(r"^([KM])(\d)_(\d{3})$")
DOOR_RE = re.compile(r"^([km])08(\d\d)d$", re.IGNORECASE)
VOICE_RE = re.compile(r"^(\d{5})\.wav$", re.IGNORECASE)
# a line that says nothing (dots, dashes, marks); the same rule as episode_plan.py
SILENT_RE = re.compile(r"^[\s　‥…・、。，．,.！？!?ー～〜―\-「」『』（）()〈〉]*$")


class EstimateError(Exception):
    pass


# -- reading media lengths ---------------------------------------------------------------------------------
def wav_seconds(path):
    """Seconds from the WAV header, or None when the file cannot be read as a WAV."""
    try:
        with wave.open(path, "rb") as w:
            rate = w.getframerate()
            if rate <= 0:
                return None
            s = w.getnframes() / rate
    except (OSError, EOFError, wave.Error, ValueError, struct.error):
        return None
    return s if 0 < s <= MAX_SECONDS else None


def mp4_seconds(path):
    """The movie header's duration (``moov``/``mvhd``), read box by box without loading the file."""
    try:
        size_all = os.path.getsize(path)
        with open(path, "rb") as f:

            def boxes(start, end):
                pos, n = start, 0
                while pos + 8 <= end and n < MAX_MP4_BOXES:
                    n += 1
                    f.seek(pos)
                    head = f.read(8)
                    if len(head) < 8:
                        return
                    size, kind = struct.unpack(">I4s", head)
                    hdr = 8
                    if size == 1:
                        big = f.read(8)
                        if len(big) < 8:
                            return
                        size = struct.unpack(">Q", big)[0]
                        hdr = 16
                    elif size == 0:
                        size = end - pos
                    if size < hdr or pos + size > end:
                        return
                    yield kind, pos + hdr, pos + size
                    pos += size

            for kind, s, e in boxes(0, size_all):
                if kind != b"moov":
                    continue
                for k2, s2, _e2 in boxes(s, e):
                    if k2 != b"mvhd":
                        continue
                    f.seek(s2)
                    ver = f.read(4)
                    if len(ver) < 4:
                        return None
                    if ver[0] == 1:
                        data = f.read(28)
                        if len(data) < 28:
                            return None
                        scale, dur = struct.unpack(">I Q", data[16:28])
                    else:
                        data = f.read(16)
                        if len(data) < 16:
                            return None
                        scale, dur = struct.unpack(">II", data[8:16])
                    if scale <= 0:
                        return None
                    sec = dur / scale
                    return sec if 0 < sec <= MAX_SECONDS else None
    except (OSError, struct.error, ValueError):
        return None
    return None


# -- reading the dump -----------------------------------------------------------------------------------------
def read_json(path):
    try:
        if os.path.getsize(path) > MAX_JSON_BYTES:
            return None
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError, UnicodeError, RecursionError, MemoryError):
        return None


def parse_scene(scene):
    """``K2_015`` -> ('K', 2, 15). None for anything else."""
    m = SCENE_RE.match(scene) if isinstance(scene, str) else None
    return (m.group(1), int(m.group(2)), int(m.group(3))) if m else None


def hen_of(side, chapter):
    return "E" if chapter >= 6 else side


def chapter_label(chapter):
    if chapter == 0:
        return "序章"
    if chapter >= 6:
        return "終章"
    return "第%d章" % chapter


def read_kj_text(path):
    """{line number: text} of one テキスト file (``N<TAB>text``, ``\\n`` inside a line removed)."""
    out = {}
    try:
        if os.path.getsize(path) > MAX_TEXT_BYTES:
            return out
        with open(path, "r", encoding="utf-8-sig") as f:
            for raw in f:
                if not raw or raw[0] == "#" or "\t" not in raw:
                    continue
                num, _, body = raw.rstrip("\r\n").partition("\t")
                if num.isdigit():
                    out[int(num)] = body.replace("\\n", "")
    except (OSError, UnicodeError):
        return out
    return out


class Dump:
    """Paths into the dump and small caches. Nothing is written."""

    def __init__(self, root):
        self.root = root
        self.cmd_dir = os.path.join(root, "01_シナリオ", "全命令")
        self.text_dir = os.path.join(root, "01_シナリオ", "テキスト")
        self.voice_dir = os.path.join(root, "03_音声", "ボイス")
        self.movie_dir = os.path.join(root, "04_動画")
        self._text = {}
        self._text_paths = None
        self._movies = None
        self.warnings = []

    def check(self):
        if not os.path.isdir(self.cmd_dir):
            raise EstimateError("not a dump folder (no 01_シナリオ/全命令): %s" % self.root)

    def text_path(self, kj):
        if self._text_paths is None:
            self._text_paths = {}
            for p in glob.glob(os.path.join(self.text_dir, "*", "*.txt")):
                self._text_paths.setdefault(os.path.splitext(os.path.basename(p))[0], p)
        return self._text_paths.get(kj)

    def text(self, kj):
        if kj not in self._text:
            p = self.text_path(kj) if isinstance(kj, str) else None
            self._text[kj] = read_kj_text(p) if p else {}
        return self._text[kj]

    def movie_files(self):
        if self._movies is None:
            self._movies = {}
            for p in glob.glob(os.path.join(self.movie_dir, "*", "*.mp4")):
                self._movies.setdefault(os.path.splitext(os.path.basename(p))[0].lower(), p)
        return self._movies

    def movie_seconds(self, name):
        p = self.movie_files().get(str(name).lower())
        return mp4_seconds(p) if p else None

    def load_runs(self):
        """The through-play runs, sorted by ``run``: [{'scene', 'run', 'visit', 'next', 'exit_flag', 'events'}]."""
        out = []
        for p in sorted(glob.glob(os.path.join(self.cmd_dir, "*", "*.json"))):
            d = read_json(p)
            if not isinstance(d, dict) or not isinstance(d.get("runs"), list):
                self.warnings.append("unreadable or not a scene file: %s" % os.path.basename(p))
                continue
            scene = d.get("scene") if isinstance(d.get("scene"), str) else os.path.splitext(os.path.basename(p))[0]
            for r in d["runs"]:
                if not isinstance(r, dict) or r.get("source") != THROUGH:
                    continue
                n = r.get("run")
                if isinstance(n, bool) or not isinstance(n, int):
                    continue
                ev = r.get("events") if isinstance(r.get("events"), list) else []
                out.append({"scene": scene, "run": n, "visit": r.get("visit"), "next": r.get("next"),
                            "exit_flag": r.get("exit_flag"), "events": ev[:MAX_EVENTS_PER_RUN]})
                if len(out) >= MAX_RUNS:
                    break
        out.sort(key=lambda r: r["run"])
        return out

    def voice_seconds(self, cache_path=None):
        """{'00030': seconds} for every voice WAV (headers only). Cached as JSON in ``cache_path`` when given."""
        if cache_path:
            c = read_json(cache_path)
            if isinstance(c, dict) and c.get("root") == self.root and isinstance(c.get("seconds"), dict):
                return c["seconds"]
        secs = {}
        for dirpath, _dirs, files in os.walk(self.voice_dir):
            for fn in files:
                m = VOICE_RE.match(fn)
                if not m:
                    continue
                s = wav_seconds(os.path.join(dirpath, fn))
                if s is not None:
                    secs.setdefault(m.group(1), round(s, 4))
        if cache_path:
            try:
                os.makedirs(os.path.dirname(cache_path), exist_ok=True)
                with open(cache_path, "w", encoding="utf-8") as f:
                    json.dump({"root": self.root, "seconds": secs}, f)
            except OSError:
                pass
        return secs


# -- one run -------------------------------------------------------------------------------------------------
class Params:
    def __init__(self, cps=DEFAULT_CPS, pause=DEFAULT_PAUSE, min_line=DEFAULT_MIN_LINE, scene_gap=DEFAULT_SCENE_GAP):
        if not (cps > 0) or pause < 0 or min_line < 0 or scene_gap < 0:
            raise EstimateError("--cps must be positive, the pauses not negative")
        self.cps, self.pause, self.min_line, self.scene_gap = cps, pause, min_line, scene_gap


def line_seconds(rec_sec, chars, p):
    """(seconds of speech, seconds with the pause). A recording wins; else characters at cps."""
    s = rec_sec if rec_sec else max(p.min_line, chars / p.cps)
    return s, s + p.pause


def build_run(dump, run, voices, p):
    """Everything one run adds up to; ``lines`` keeps each line for the waste count."""
    ps = parse_scene(run["scene"])
    if ps is None:
        side, chapter, number = "?", 0, 0
    else:
        side, chapter, number = ps
    lines, movies, doors = [], [], []
    seg, seg_cmd = 0, False
    inputs = buzzers = 0
    last_movie, said_since = None, True
    for e in run["events"]:
        if not isinstance(e, dict):
            continue
        t = e.get("type")
        api = e.get("api")
        if t == "say" or api == "say_line":
            kj = e.get("kj") if isinstance(e.get("kj"), str) else run["scene"]
            idx = e.get("text_idx")
            idx = idx if isinstance(idx, int) and not isinstance(idx, bool) else -1
            text = dump.text(kj).get(idx, "")
            v = e.get("voice")
            v = v if isinstance(v, str) and v else None
            rec = voices.get(v) if v else None
            chars = len(text)
            sp, tot = line_seconds(rec, chars, p)
            lines.append({"kj": kj, "idx": idx, "voice": v, "recorded": rec is not None, "voice_missing": bool(v) and rec is None,
                          "chars": chars, "speech": sp, "sec": tot, "text": text, "seg": seg, "seg_cmd": seg_cmd,
                          "dots": rec is None and bool(SILENT_RE.match(text))})
            said_since = True
        elif t == "input":
            inputs += 1
            seg += 1
            ch = e.get("choice")
            seg_cmd = e.get("kind") == "p" and isinstance(ch, int) and ch not in (0, 1, 32)
        elif api == "buzzer":
            buzzers += 1
        elif api == "movie_play" or e.get("movie"):
            name = e.get("movie")
            if not isinstance(name, str) or not name:
                continue
            if name == last_movie and not said_since:
                continue  # the same call twice in a row is one showing
            last_movie, said_since = name, False
            sec = dump.movie_seconds(name)
            m = DOOR_RE.match(name)
            movies.append({"name": name, "sec": sec if sec is not None else 0.0, "known": sec is not None, "door": bool(m)})
            if m:
                doors.append((m.group(1).upper(), int(m.group(2))))
    return {"run": run["run"], "scene": run["scene"], "side": side, "chapter": chapter, "number": number,
            "hen": hen_of(side, chapter), "visit": run.get("visit"), "next": run.get("next"),
            "site_change": run.get("exit_flag") == 3, "lines": lines, "movies": movies, "doors": doors,
            "inputs": inputs, "buzzers": buzzers}


def assign_dates(runs):
    """Set ``date`` (August day) on every run. A door movie moves its own side to that day; the
    last chapters (6 and 7, the two sides taking turns) follow the latest day seen on either side."""
    cur = {"K": None, "M": None}
    for r in runs:
        for side, day in r["doors"]:
            if side in cur:
                cur[side] = day
        known = [d for d in cur.values() if d is not None]
        if r["chapter"] >= 6:
            r["date"] = max(known) if known else None
        else:
            r["date"] = cur.get(r["side"])
    # before a side's first door the day is the first door of that side
    first = {}
    for r in runs:
        for side, day in r["doors"]:
            first.setdefault(side, day)
    for r in runs:
        if r["date"] is None:
            r["date"] = first.get(r["side"]) or (min(first.values()) if first else None)


def finish_run(r, p):
    sp = sum(l["sec"] for l in r["lines"])
    mv = sum(m["sec"] for m in r["movies"])
    r["line_sec"] = sp
    r["rec_sec"] = sum(l["speech"] for l in r["lines"] if l["recorded"])
    r["est_sec"] = sum(l["speech"] for l in r["lines"] if not l["recorded"])
    r["pause_sec"] = len(r["lines"]) * p.pause
    r["movie_sec"] = mv
    r["gap_sec"] = p.scene_gap
    r["sec"] = sp + mv + p.scene_gap
    r["n_lines"] = len(r["lines"])
    r["n_rec"] = sum(1 for l in r["lines"] if l["recorded"])
    r["chars_est"] = sum(l["chars"] for l in r["lines"] if not l["recorded"])
    return r


# -- waste -------------------------------------------------------------------------------------------------------
WASTE_ORDER = ["detour", "revisit", "rerun", "dots", "stock", "brute"]
# these can be dropped by a tool without reading (a line shown again, a line of dots); the rest needs a person
MECHANICAL = ("revisit", "rerun", "dots")
WASTE_LABELS = {
    "detour": "9xx の寄り道シーン（調べ済みの場所や違う場所へ行ったときの短いシーン）",
    "revisit": "同じシーンへの再訪で前と同じ行の繰り返し",
    "rerun": "同じ実行の中で同じ行を何度も出し直す（総当たり・ループ）",
    "dots": "録音の無い「…」だけの行",
    "stock": "定型の短い反応（同じ文句が別の調べで何度も出る）",
    "brute": "捜査コマンドの短い反応（2 行以内で 6 秒以内、上のどれでもない）",
}
STOCK_MIN_SEGMENTS = 4   # the same text in this many different reaction segments makes it a stock phrase
STOCK_MAX_CHARS = 30
BRUTE_MAX_LINES = 2
BRUTE_MAX_SEC = 6.0


def classify_waste(runs, p):
    """Mark each line ``waste`` with one class of WASTE_ORDER or None (first match wins in that order).
    Returns (stock phrase table, report). Lines are not removed; this is a list of candidates."""
    # stock phrases: short texts that show up in many separate reaction segments
    seg_texts = collections.defaultdict(set)
    for r in runs:
        for l in r["lines"]:
            if l["seg_cmd"] and l["text"] and len(l["text"]) <= STOCK_MAX_CHARS:
                seg_texts[l["text"]].add((r["run"], l["seg"]))
    stock = {t for t, s in seg_texts.items() if len(s) >= STOCK_MIN_SEGMENTS}
    seen_scene = collections.defaultdict(set)   # scene -> keys shown in earlier occurrences
    occurrence = collections.Counter()
    for r in runs:
        occurrence[r["scene"]] += 1
        r["occurrence"] = occurrence[r["scene"]]
        earlier = seen_scene[r["scene"]]
        seen_run = set()
        seg_lines = collections.defaultdict(list)
        for l in r["lines"]:
            seg_lines[l["seg"]].append(l)
        for l in r["lines"]:
            key = (l["kj"], l["idx"], l["voice"])
            if r["number"] >= 900:
                w = "detour"
            elif r["occurrence"] > 1 and key in earlier:
                w = "revisit"
            elif key in seen_run:
                w = "rerun"
            elif l["dots"]:
                w = "dots"
            elif l["seg_cmd"] and l["text"] in stock and len(seg_lines[l["seg"]]) <= BRUTE_MAX_LINES:
                w = "stock"
            elif (l["seg_cmd"] and len(seg_lines[l["seg"]]) <= BRUTE_MAX_LINES
                  and sum(x["sec"] for x in seg_lines[l["seg"]]) <= BRUTE_MAX_SEC):
                w = "brute"
            else:
                w = None
            l["waste"] = w
            seen_run.add(key)
        for l in r["lines"]:
            earlier.add((l["kj"], l["idx"], l["voice"]))
        r["waste_sec"] = sum(l["sec"] for l in r["lines"] if l["waste"])
        r["waste_lines"] = sum(1 for l in r["lines"] if l["waste"])
        r["net_sec"] = r["sec"] - r["waste_sec"]
        r["mech_sec"] = sum(l["sec"] for l in r["lines"] if l["waste"] in MECHANICAL)
        r["net_lines"] = sum(1 for l in r["lines"] if not l["waste"])
        r["net_rec"] = sum(1 for l in r["lines"] if not l["waste"] and l["recorded"])
    table = collections.defaultdict(lambda: [0, 0.0])
    for r in runs:
        for l in r["lines"]:
            if l["waste"] == "stock":
                table[l["text"]][0] += 1
                table[l["text"]][1] += l["sec"]
    rep = {}
    total_lines = sum(r["n_lines"] for r in runs)
    total_sec = sum(r["sec"] for r in runs)
    for k in WASTE_ORDER:
        n = sum(1 for r in runs for l in r["lines"] if l["waste"] == k)
        s = sum(l["sec"] for r in runs for l in r["lines"] if l["waste"] == k)
        rep[k] = {"label": WASTE_LABELS[k], "lines": n, "seconds": round(s, 1), "share_lines": round(n / total_lines, 4) if total_lines else 0,
                  "share_seconds": round(s / total_sec, 4) if total_sec else 0}
    # buzzers are events without lines: counted, no seconds
    rep["buzzer_events"] = sum(r["buzzers"] for r in runs)
    tl = sum(rep[k]["lines"] for k in WASTE_ORDER)
    ts = sum(rep[k]["seconds"] for k in WASTE_ORDER)
    rep["total"] = {"lines": tl, "seconds": round(ts, 1), "share_lines": round(tl / total_lines, 4) if total_lines else 0,
                    "share_seconds": round(ts / total_sec, 4) if total_sec else 0}
    rep["stock_phrases"] = len(stock)
    rep["params"] = {"stock_min_segments": STOCK_MIN_SEGMENTS, "stock_max_chars": STOCK_MAX_CHARS,
                     "brute_max_lines": BRUTE_MAX_LINES, "brute_max_seconds": BRUTE_MAX_SEC}
    return table, rep


# -- totals ----------------------------------------------------------------------------------------------------------
def group_totals(runs, keyfn):
    """Totals per key in order of first appearance."""
    out = collections.OrderedDict()
    for r in runs:
        k = keyfn(r)
        g = out.setdefault(k, {"runs": 0, "lines": 0, "recorded": 0, "rec_sec": 0.0, "est_sec": 0.0, "pause_sec": 0.0,
                               "movie_sec": 0.0, "gap_sec": 0.0, "sec": 0.0, "waste_sec": 0.0, "waste_lines": 0,
                               "first_run": r["run"], "last_run": r["run"]})
        g["runs"] += 1
        g["lines"] += r["n_lines"]
        g["recorded"] += r["n_rec"]
        for f in ("rec_sec", "est_sec", "pause_sec", "movie_sec", "gap_sec", "sec", "waste_sec"):
            g[f] += r[f]
        g["waste_lines"] += r["waste_lines"]
        g["last_run"] = r["run"]
    for g in out.values():
        g["net_sec"] = g["sec"] - g["waste_sec"]
    return out


# -- episode plans ------------------------------------------------------------------------------------------------
def cut_penalties(runs):
    """Cost of cutting after run i: 0 at a site change or just before a chapter door, 3 just before a
    9xx detour, else 1."""
    pen = []
    for i, r in enumerate(runs):
        nxt = runs[i + 1] if i + 1 < len(runs) else None
        if r["site_change"]:
            pen.append(0)
        elif nxt is not None and nxt["doors"]:
            pen.append(0)
        elif nxt is not None and nxt["number"] >= 900:
            pen.append(3)
        else:
            pen.append(1)
    return pen


def split_even(secs, pens, n, weight=0.15):
    """Cut a sequence into ``n`` parts of about equal total, at the cheapest boundary near each ideal
    point. Returns the inclusive end index of each part. Parts are never empty."""
    count = len(secs)
    if count == 0:
        return []
    n = max(1, min(n, count))
    total = sum(secs)
    if n == 1 or total <= 0:
        return [count - 1]
    cum, c = [], 0.0
    for s in secs:
        c += s
        cum.append(c)
    each = total / n
    ends, prev = [], -1
    for k in range(1, n):
        ideal = k * each
        lo, hi = prev + 1, count - 1 - (n - k)
        best, best_score = lo, None
        for i in range(lo, hi + 1):
            score = abs(cum[i] - ideal) / each + weight * pens[i]
            if best_score is None or score < best_score:
                best, best_score = i, score
        ends.append(best)
        prev = best
    ends.append(count - 1)
    return ends


def spans(run_numbers):
    """[3, 4, 5, 9, 10] -> '3-5,9-10'"""
    out, start, prev = [], None, None
    for n in sorted(run_numbers):
        if start is None:
            start = prev = n
        elif n == prev + 1:
            prev = n
        else:
            out.append((start, prev))
            start = prev = n
    if start is not None:
        out.append((start, prev))
    return ",".join(str(a) if a == b else "%d-%d" % (a, b) for a, b in out)


def make_episode(idx, title, rs, keep, ep_minutes=None):
    raw = sum(r["sec"] for r in rs)
    net = sum(r["net_sec"] for r in rs)
    mech = sum(r["sec"] - r["mech_sec"] for r in rs)  # what is left after the mechanical drops only
    target = ep_minutes * 60.0 if ep_minutes else net * keep
    return {"episode": idx, "title": title, "runs": spans([r["run"] for r in rs]), "n_runs": len(rs),
            "first_scene": rs[0]["scene"], "last_scene": rs[-1]["scene"],
            "dates": sorted({r["date"] for r in rs if r["date"]}),
            "lines": sum(r["n_lines"] for r in rs), "recorded": sum(r["n_rec"] for r in rs),
            "lines_net": sum(r["net_lines"] for r in rs), "recorded_net": sum(r["net_rec"] for r in rs),
            "raw_min": round(raw / 60, 2), "mech_min": round(mech / 60, 2), "net_min": round(net / 60, 2), "target_min": round(target / 60, 2),
            "keep_of_raw": round(target / raw, 4) if raw > 0 else None,
            "keep_of_net": round(target / net, 4) if net > 0 else None,
            "starts_at": start_kind(rs[0]), "ends_at": end_kind(rs[-1])}


def start_kind(r):
    return "door" if r["doors"] else "scene"


def end_kind(r):
    return "site-change" if r["site_change"] else "scene"


def plan_a(runs, keep, ep_minutes):
    """Same length as the first series: the through-play in order, cut into equal parts of play time."""
    total_net = sum(r["net_sec"] for r in runs)
    n = max(1, int(round(total_net * keep / (ep_minutes * 60.0))))
    ends = split_even([r["net_sec"] for r in runs], cut_penalties(runs), n)
    eps, start = [], 0
    for k, e in enumerate(ends, 1):
        eps.append(make_episode(k, "第%d話" % k, runs[start:e + 1], keep, ep_minutes))
        start = e + 1
    return eps


def stretches(runs):
    """Maximal stretches of consecutive runs of one side on one day (a day's unit of the story)."""
    out = []
    for r in runs:
        if out and out[-1][0] == (r["side"], r["date"]) and r["chapter"] < 6 and out[-1][1][-1]["chapter"] < 6:
            out[-1][1].append(r)
        elif out and out[-1][0][1] == r["date"] and r["chapter"] >= 6 and out[-1][1][-1]["chapter"] >= 6:
            out[-1][1].append(r)
        else:
            out.append(((r["side"], r["date"]), [r]))
    return out


def plan_groups(groups, keep, ep_minutes):
    """``groups`` = [(label, runs)] in order. A group that would fill under half an episode joins the one
    before it (the first one, the one after); then each group is cut into episodes of the target length
    at the cheapest boundaries. Episodes never span two groups unless a small one was joined."""
    joined = []
    for label, rs in groups:
        small = sum(r["net_sec"] for r in rs) * keep < 0.5 * ep_minutes * 60.0
        if small and joined:
            joined[-1][0].append(label)
            joined[-1][1].extend(rs)
        else:
            joined.append(([label], list(rs)))
    if len(joined) > 1 and sum(r["net_sec"] for r in joined[0][1]) * keep < 0.5 * ep_minutes * 60.0:
        first = joined.pop(0)
        joined[0][0][:0] = first[0]
        joined[0][1][:0] = first[1]
    out = []
    for labels, rs in joined:
        label = "/".join(labels)
        net = sum(r["net_sec"] for r in rs)
        n = max(1, int(round(net * keep / (ep_minutes * 60.0))))
        ends = split_even([r["net_sec"] for r in rs], cut_penalties(rs), n)
        start = 0
        for j, e in enumerate(ends, 1):
            nm = label + (" (%d/%d)" % (j, len(ends)) if len(ends) > 1 else "")
            out.append(make_episode(len(out) + 1, nm, rs[start:e + 1], keep, ep_minutes))
            start = e + 1
    return out


def day_label(d):
    return "8月%d日" % d if d else "日付なし"


def plan_b(runs, keep, ep_minutes):
    """By date. Strict (one episode per date) and split (each date cut into episodes of the target length)."""
    by_date = collections.OrderedDict()
    for r in runs:
        by_date.setdefault(r["date"], []).append(r)
    days = sorted(by_date, key=lambda d: (d is None, d))
    strict = [make_episode(i, day_label(d), by_date[d], keep) for i, d in enumerate(days, 1)]
    split = plan_groups([(day_label(d), by_date[d]) for d in days], keep, ep_minutes)
    return strict, split


def plan_a2(runs, keep, ep_minutes):
    """The first series' length again, but cut at the game's own joints: every site change ends a group,
    and each group is cut into episodes."""
    groups, cur = [], []
    for r in runs:
        cur.append(r)
        if r["site_change"]:
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return plan_groups([("%s %d-%d" % (SIDE_NAMES.get(g[0]["side"], g[0]["side"]), g[0]["run"], g[-1]["run"]), g) for g in groups], keep, ep_minutes)


def plan_c(runs, keep):
    """By chapter: all runs of one chapter number (both sides), in play order. One long episode each."""
    groups = collections.OrderedDict()
    for r in runs:
        groups.setdefault(min(r["chapter"], 6), []).append(r)
    eps = []
    for ch in sorted(groups):
        rs = groups[ch]
        eps.append(make_episode(len(eps) + 1, chapter_label(ch), rs, keep))
        eps[-1]["fragments"] = len(spans([r["run"] for r in rs]).split(","))
    return eps


def run_set(ep):
    nums = set()
    for part in ep["runs"].split(","):
        a, _, b = part.partition("-")
        nums.update(range(int(a), int(b or a) + 1))
    return nums


def cut_report(runs, eps):
    """What each episode asks of the one who adapts it, from where it starts:

    * ``entries``: how each stretch of the episode begins: ``site-change`` (the run before it was left by
      a site change, so the viewpoint changes), ``door`` (a chapter-door movie starts it), ``continue``
      (the scene goes on from one that another episode holds: the adapter needs that episode's end), or
      ``start`` (the very beginning).
    * ``revisits``: runs that come back to a scene whose earlier showing is in another episode (what was
      said there is needed to know what not to repeat).
    * ``viewpoint_gap``: episodes since the first run's side last appeared (0 = the one before).
    """
    ep_of = {}
    for e in eps:
        for n in run_set(e):
            ep_of[n] = e["episode"]
    by_ep = collections.defaultdict(list)
    for r in runs:
        by_ep[ep_of.get(r["run"])].append(r)
    last_scene_ep = {}
    revisit = collections.Counter()
    last_side_ep = {}
    first_side_gap = {}
    prev_run = None
    entries = collections.defaultdict(list)
    for r in runs:
        e = ep_of.get(r["run"])
        p = last_scene_ep.get(r["scene"])
        if p is not None and p != e:
            revisit[e] += 1
        last_scene_ep[r["scene"]] = e
        if prev_run is None:
            entries[e].append("start")
        elif ep_of.get(prev_run["run"]) != e:
            entries[e].append("site-change" if prev_run["site_change"] else ("door" if r["doors"] else "continue"))
        if e not in first_side_gap:
            ls = last_side_ep.get(r["side"])
            first_side_gap[e] = None if ls is None else e - ls - 1
        last_side_ep[r["side"]] = e
        prev_run = r
    return [{"episode": e["episode"], "entries": entries.get(e["episode"], []), "revisits": revisit.get(e["episode"], 0),
             "viewpoint_gap": first_side_gap.get(e["episode"])} for e in eps]


def sc_stretches(runs):
    """The through-play cut at every site change: [(first run, last run, side, ...)]. These are the
    natural joints between viewpoints."""
    out, cur = [], []
    for r in runs:
        cur.append(r)
        if r["site_change"]:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return [{"runs": "%d-%d" % (c[0]["run"], c[-1]["run"]), "n_runs": len(c), "side": SIDE_NAMES.get(c[0]["side"], c[0]["side"]),
             "first_scene": c[0]["scene"], "last_scene": c[-1]["scene"], "lines": sum(r["n_lines"] for r in c),
             "raw_min": round(sum(r["sec"] for r in c) / 60, 1), "net_min": round(sum(r["net_sec"] for r in c) / 60, 1),
             "sides_in_it": sorted({r["side"] for r in c})} for c in out]


def plan_stats(runs, eps):
    cuts = cut_report(runs, eps)
    return {"episodes": len(eps), "target_hours": round(sum(e["target_min"] for e in eps) / 60, 2),
            "raw_hours": round(sum(e["raw_min"] for e in eps) / 60, 2), "net_hours": round(sum(e["net_min"] for e in eps) / 60, 2),
            "longest_raw_min": max((e["raw_min"] for e in eps), default=0), "longest_net_min": max((e["net_min"] for e in eps), default=0),
            "shortest_net_min": min((e["net_min"] for e in eps), default=0),
            "entries": len(sum((c["entries"] for c in cuts), [])),
            "entries_at_site_change": sum(c["entries"].count("site-change") for c in cuts),
            "entries_at_door": sum(c["entries"].count("door") for c in cuts),
            "entries_mid_scene_flow": sum(c["entries"].count("continue") for c in cuts),
            "revisits_of_other_episodes": sum(c["revisits"] for c in cuts),
            "episodes_over_30_min_target": sum(1 for e in eps if e["target_min"] > 30.0),
            "episodes_under_24_min_target": sum(1 for e in eps if e["target_min"] < 24.0)}


# -- parallel adaptation ----------------------------------------------------------------------------------------
def parallel_advice(runs, eps, max_lines=1500):
    """Per-episode size of the draft (lines left after the waste candidates are taken out) and the
    number of sessions at ``max_lines`` of draft per session."""
    out = []
    for e in eps:
        nums = run_set(e)
        rs = [r for r in runs if r["run"] in nums]
        kept = sum(r["net_lines"] for r in rs)
        mech_kept = sum(r["n_lines"] - sum(1 for l in r["lines"] if l["waste"] in MECHANICAL) for r in rs)
        out.append({"episode": e["episode"], "title": e["title"], "lines_raw": e["lines"], "lines_after_mechanical": mech_kept,
                    "lines_after_cut": kept, "sessions": max(1, math.ceil(kept / max_lines))})
    return out


# -- output ----------------------------------------------------------------------------------------------------------
def write_tsv(path, header, rows):
    """UTF-8 with BOM, CRLF."""
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write("\r\n".join("\t".join(str(c) for c in row) for row in [header] + list(rows)) + "\r\n")


def write_json(path, obj):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def f1(x):
    return "%.1f" % x


def hms(sec):
    sec = int(round(sec))
    return "%d:%02d:%02d" % (sec // 3600, sec % 3600 // 60, sec % 60)


GROUP_HEADER = ["区分", "実行数", "最初の実行", "最後の実行", "行数", "録音あり行", "録音の秒", "推定の秒", "間の秒", "ムービーの秒", "シーン間の秒",
                "尺（秒）", "尺", "削る候補の行", "削る候補の秒", "候補を引いた尺"]


def group_rows(groups):
    rows = []
    for k, g in groups.items():
        rows.append([k, g["runs"], g["first_run"], g["last_run"], g["lines"], g["recorded"], f1(g["rec_sec"]), f1(g["est_sec"]),
                     f1(g["pause_sec"]), f1(g["movie_sec"]), f1(g["gap_sec"]), f1(g["sec"]), hms(g["sec"]), g["waste_lines"],
                     f1(g["waste_sec"]), hms(g["net_sec"])])
    return rows


EP_HEADER = ["話", "題", "実行の範囲", "実行数", "最初のシーン", "最後のシーン", "日付", "行数", "録音あり行", "無編集の分", "候補を引いた分",
             "目標の分", "目標/無編集", "目標/候補を引いた", "始まり", "終わり"]


def ep_rows(eps):
    return [[e["episode"], e["title"], e["runs"], e["n_runs"], e["first_scene"], e["last_scene"],
             "/".join(str(d) for d in e["dates"]), e["lines"], e["recorded"], e["raw_min"], e["net_min"], e["target_min"],
             e["keep_of_raw"], e["keep_of_net"], e["starts_at"], e["ends_at"]] for e in eps]


def run_header():
    return ["実行", "シーン", "編", "章", "日付", "訪問", "次", "サイトチェンジ", "行数", "録音あり", "録音の秒", "推定の秒", "間の秒",
            "ムービー", "ムービーの秒", "尺（秒）", "入力数", "ブザー", "削る候補の行", "削る候補の秒"]


def run_rows(runs):
    return [[r["run"], r["scene"], HEN_NAMES.get(r["hen"], r["hen"]), chapter_label(r["chapter"]),
             ("8/%d" % r["date"]) if r["date"] else "", r["occurrence"], r["next"] or "", "◯" if r["site_change"] else "",
             r["n_lines"], r["n_rec"], f1(r["rec_sec"]), f1(r["est_sec"]), f1(r["pause_sec"]),
             " ".join(m["name"] for m in r["movies"]), f1(r["movie_sec"]), f1(r["sec"]), r["inputs"], r["buzzers"],
             r["waste_lines"], f1(r["waste_sec"])] for r in runs]


def calibration(runs, p):
    rec = [(l["chars"], l["speech"]) for r in runs for l in r["lines"] if l["recorded"] and l["chars"]]
    unrec = [l["chars"] for r in runs for l in r["lines"] if not l["recorded"]]
    out = {"recorded_lines": len(rec), "unrecorded_lines": len(unrec), "unrecorded_chars": sum(unrec),
           "voice_numbers_without_wav": sum(1 for r in runs for l in r["lines"] if l["voice_missing"]),
           "unknown_movies": sorted({m["name"] for r in runs for m in r["movies"] if not m["known"]})}
    if rec:
        out["recorded_chars_per_second"] = round(sum(a for a, _ in rec) / sum(b for _, b in rec), 3)
    return out


def analyse(dump, p, voice_cache=None):
    dump.check()
    raw = dump.load_runs()
    if not raw:
        raise EstimateError("no through-play runs found in %s" % dump.cmd_dir)
    voices = dump.voice_seconds(voice_cache)
    runs = [finish_run(build_run(dump, r, voices, p), p) for r in raw]
    assign_dates(runs)
    stock, waste = classify_waste(runs, p)
    return runs, stock, waste


def distinct_lines(runs):
    first = {}
    for r in runs:
        for l in r["lines"]:
            first.setdefault((l["kj"], l["idx"], l["voice"]), l["sec"])
    return len(first), sum(first.values())


def summarise(runs, waste, p, keep, ep_minutes):
    total = sum(r["sec"] for r in runs)
    d_lines, d_sec = distinct_lines(runs)
    net = sum(r["net_sec"] for r in runs)
    by_hen = group_totals(runs, lambda r: HEN_NAMES.get(r["hen"], r["hen"]))
    by_ch = group_totals(runs, lambda r: "%s %s" % (HEN_NAMES.get(r["hen"], r["hen"]) if r["hen"] != "E" else "終章", chapter_label(r["chapter"]))
                         if r["hen"] != "E" else "終章")
    by_date = group_totals(runs, lambda r: ("8月%d日" % r["date"]) if r["date"] else "日付なし")
    by_side_date = group_totals(runs, lambda r: ("8月%d日 %s" % (r["date"], SIDE_NAMES.get(r["side"], r["side"]))) if r["date"] else "日付なし")
    a = plan_a(runs, keep, ep_minutes)
    a2 = plan_a2(runs, keep, ep_minutes)
    b_strict, b_split = plan_b(runs, keep, ep_minutes)
    c = plan_c(runs, keep)
    return {
        "params": {"cps": p.cps, "pause": p.pause, "min_line": p.min_line, "scene_gap": p.scene_gap, "keep": keep, "episode_minutes": ep_minutes},
        "totals": {"runs": len(runs), "lines": sum(r["n_lines"] for r in runs), "recorded_lines": sum(r["n_rec"] for r in runs),
                   "seconds": round(total, 1), "hours": round(total / 3600, 2), "hms": hms(total),
                   "net_seconds": round(net, 1), "net_hours": round(net / 3600, 2), "net_hms": hms(net),
                   "recorded_seconds": round(sum(r["rec_sec"] for r in runs), 1),
                   "estimated_seconds": round(sum(r["est_sec"] for r in runs), 1),
                   "pause_seconds": round(sum(r["pause_sec"] for r in runs), 1),
                   "movie_seconds": round(sum(r["movie_sec"] for r in runs), 1),
                   "gap_seconds": round(sum(r["gap_sec"] for r in runs), 1),
                   "site_changes": sum(1 for r in runs if r["site_change"]),
                   "distinct_lines": d_lines, "distinct_hours_without_gaps": round(d_sec / 3600, 2),
                   "after_mechanical_hours": round(sum(r["sec"] - r["mech_sec"] for r in runs) / 3600, 2),
                   "net_lines": sum(r["net_lines"] for r in runs), "net_recorded_lines": sum(r["net_rec"] for r in runs)},
        "by_hen": by_hen, "by_chapter": by_ch, "by_date": by_date, "by_side_date": by_side_date,
        "waste": waste,
        "plans": {"a": a, "a2": a2, "b_strict": b_strict, "b_split": b_split, "c": c},
        "plan_stats": {"a": plan_stats(runs, a), "a2": plan_stats(runs, a2), "b_strict": plan_stats(runs, b_strict), "b_split": plan_stats(runs, b_split), "c": plan_stats(runs, c)},
        "site_change_stretches": sc_stretches(runs),
        "waste_top_runs": [{"run": r["run"], "scene": r["scene"], "lines": r["n_lines"], "waste_lines": r["waste_lines"],
                            "raw_min": round(r["sec"] / 60, 1), "waste_min": round(r["waste_sec"] / 60, 1)}
                           for r in sorted(runs, key=lambda r: -r["waste_sec"])[:15]],
        "cuts": {"a": cut_report(runs, a), "a2": cut_report(runs, a2), "b_strict": cut_report(runs, b_strict), "b_split": cut_report(runs, b_split), "c": cut_report(runs, c)},
        "parallel": {"a": parallel_advice(runs, a), "a2": parallel_advice(runs, a2), "b_split": parallel_advice(runs, b_split), "c": parallel_advice(runs, c)},
        "keep_table": keep_table(runs, ep_minutes),
        "calibration": calibration(runs, p),
    }


def keep_table(runs, ep_minutes):
    total = sum(r["sec"] for r in runs)
    net = sum(r["net_sec"] for r in runs)
    rows = []
    for keep in (0.25, 0.30, 0.38, 0.45, 0.50, 0.60):
        rows.append({"keep": keep, "episodes_from_raw": round(total * keep / (ep_minutes * 60)),
                     "episodes_from_net": round(net * keep / (ep_minutes * 60)),
                     "hours_from_raw": round(total * keep / 3600, 2), "hours_from_net": round(net * keep / 3600, 2)})
    return rows


def write_all(out_dir, runs, stock, summary):
    os.makedirs(out_dir, exist_ok=True)
    write_tsv(os.path.join(out_dir, "runs.tsv"), run_header(), run_rows(runs))
    write_json(os.path.join(out_dir, "summary.json"), summary)
    for name, key in (("by_hen", "by_hen"), ("by_chapter", "by_chapter"), ("by_date", "by_date"), ("by_side_date", "by_side_date")):
        write_tsv(os.path.join(out_dir, name + ".tsv"), GROUP_HEADER, group_rows(summary[key]))
    w = summary["waste"]
    write_tsv(os.path.join(out_dir, "waste.tsv"), ["区分", "内容", "行数", "秒", "行の割合", "尺の割合"],
              [[k, w[k]["label"], w[k]["lines"], w[k]["seconds"], w[k]["share_lines"], w[k]["share_seconds"]] for k in WASTE_ORDER]
              + [["合計", "", w["total"]["lines"], w["total"]["seconds"], w["total"]["share_lines"], w["total"]["share_seconds"]]])
    write_tsv(os.path.join(out_dir, "waste_phrases.tsv"), ["行数", "秒", "文句"],
              [[n, f1(s), t] for t, (n, s) in sorted(stock.items(), key=lambda kv: -kv[1][1])[:300]])
    for key, fn in (("a", "plan_a"), ("a2", "plan_a2"), ("b_strict", "plan_b_strict"), ("b_split", "plan_b_split"), ("c", "plan_c")):
        write_tsv(os.path.join(out_dir, fn + ".tsv"), EP_HEADER, ep_rows(summary["plans"][key]))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Runtime estimate and episode split for the EVE new generation dump.")
    ap.add_argument("--data", default=DEFAULT_DATA, help="the dump folder (read only)")
    ap.add_argument("out", nargs="?", default=None, help="output folder (outside the repository); default %s" % DEFAULT_OUT)
    ap.add_argument("--out", dest="out_opt", default=None, help="same as the positional output folder")
    ap.add_argument("--work", default=DEFAULT_WORK, help="scratch folder (voice length cache); lost on reboot")
    ap.add_argument("--cps", type=float, default=DEFAULT_CPS)
    ap.add_argument("--pause", type=float, default=DEFAULT_PAUSE)
    ap.add_argument("--min-line", type=float, default=DEFAULT_MIN_LINE)
    ap.add_argument("--scene-gap", type=float, default=DEFAULT_SCENE_GAP)
    ap.add_argument("--keep", type=float, default=DEFAULT_KEEP, help="share of the play time kept after adaptation")
    ap.add_argument("--episode-minutes", type=float, default=DEFAULT_EP_MINUTES)
    a = ap.parse_args(argv)
    a.out = a.out_opt or a.out or DEFAULT_OUT
    try:
        if not (0 < a.keep <= 1) or not (a.episode_minutes > 0):
            raise EstimateError("--keep must be in (0, 1] and --episode-minutes positive")
        p = Params(a.cps, a.pause, a.min_line, a.scene_gap)
        dump = Dump(a.data)
        cache = os.path.join(a.work, "voice_seconds.json") if a.work else None
        runs, stock, _waste = analyse(dump, p, cache)
        summary = summarise(runs, _waste, p, a.keep, a.episode_minutes)
        summary["warnings"] = dump.warnings[:50]
        write_all(a.out, runs, stock, summary)
    except EstimateError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    except OSError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    t = summary["totals"]
    print("runs %d, lines %d (recorded %d), total %s (%.2f h), without waste candidates %s (%.2f h)"
          % (t["runs"], t["lines"], t["recorded_lines"], t["hms"], t["hours"], t["net_hms"], t["net_hours"]))
    print("written to %s" % a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
