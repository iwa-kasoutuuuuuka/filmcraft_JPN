#!/usr/bin/env python3
"""Linearize the PS1 game *EVE The Fatal Attraction* into one play-through (playback order of its lines).

The study dump (`E:/temp/PS_EVE_TFA解析データ`, copy `G:/PS_EVE_TFA解析データ`; `01_シナリオ/このフォルダについて.txt`)
holds a readable script per scene (`01_シナリオ/台本/<編>/<scene>.txt`, 96 scenes). The story has no
branches: it is a deterministic walk, and only the order in which the player investigates a day's places
and objects is free. This tool runs the scripts (a small interpreter of the readable form: assignments,
conditions, jumps, scene moves, investigation screens, maps, choices) and plays the menus by a fixed rule:

- **Exhaust new content first** (docs/knowhow/text-to-video.md 3.2, same idea as tools/eve_lo/lo_route.py).
  At every menu (investigation screen, map, choice) a uniform-cost search over the menu choices finds the
  cheapest sequence of choices that shows a line (or movie) not shown yet. A choice costs 1, a map move 5,
  leaving the game scene +1000. So the current place is emptied before the story moves on; the whole found
  sequence is committed, so every commit shows at least one new line and the walk always ends.
- **Look-again lines ("switch" lines).** An object that answers differently each time it is examined
  (a local counter +1 and `== 1`, `== 2` ... branches) is examined until it has shown all its new lines
  before the next object (lowest object number first), so its comments read in the order the game
  gives them. Each line (scene + address) is written once, at its first appearance. An unvoiced line of
  8+ characters whose text was already shown in the same scene (the repeated "not yet" refusals) is
  executed but not written, and does not count as new.
- **Order of the whole game:** g_start (intro, once) -> Kojiro side (sys[4]=1): k_start .. k_07*, g_end
  (no ending movies yet: flag 66 is not set), k_end -> Marina side (sys[4]=2, a fresh save: only flags 64
  and 65 are kept): m_start .. m_07*, g_end (flags 65 and 66 both set: SCENE12 and ENDING play), m_end.
  The interludes of c_01 (Ami's narration, DAYS01..06) are cut at its DAYSnn movies and put after the last
  scene of day n of the Kojiro side (before day n+1 starts); the DAYSnn movie that opens each piece is
  dropped, since the day card is already there.
- **System values.** sys[11] (progress) is computed as 2*(day-1)+(time of day-1) of the side's
  variables (it fits all 12 thresholds the scripts test); sys[10] (random) is fixed at 0 (first branch).

    python tools/eve_tfa/tfa_route.py --root "E:/temp/PS_EVE_TFA解析データ" \
        --out E:/filmcraft_JPN/tfa_out/route

Writes `route.json` (events in play order, with the reasoning notes and ambiguities) and `route.md`.
Standard library only; the dump is only read and nothing of it is written into the repository.
"""

from __future__ import annotations

import argparse
import collections
import heapq
import json
import os
import random
import re
import sys

SCRIPT_DIR = os.path.join("01_シナリオ", "台本")
SIDE_DIRS = {"小次郎編": "k", "まりな編": "m", "共通": "g"}

COST_CHOICE = 1
COST_MAP = 5
COST_SCENE = 1000
MAX_SEG_STEPS = 20_000
MAX_SEARCH_NODES = 20_000
MAX_RESTARTS = 1  # more restarts with shuffled menus were tried: they lost more than they found
SWEEP_STEPS = 800
PLAYOUT_MIN = 150
PLAYOUT_MAX = 1500
PLAYOUT_STEPS = 60
MAX_COMMITS = 100_000
DEDUP_TEXT_MIN = 8
MAX_PEND = 6
PROGRESS_PENALTY = 3000  # a flag set for the first time / a scene entered for the first time, without a new line

_MIRROR_K = {4: 5, 2: 3}
_MIRROR_M = {5: 4, 3: 2}

LABEL_RE = re.compile(r"^〔L([0-9a-f]{4})〕")
STMT_RE = re.compile(r"^\[([0-9a-f]{4})\] (.*)$")
LINE_RE = re.compile(r"^【([^】]*)】(.*?)(?:　［ボイス (\w+)］)?$", re.S)
NARR_RE = re.compile(r"^(.*?)　［ボイス (\w+)］$", re.S)
OPT_TARGET_RE = re.compile(r"^　　対象 (\d+) → 〔L([0-9a-f]{4})〕")
OPT_PLACE_RE = re.compile(r"^　　場所 (\d+)（([^）]*)） → 〔L([0-9a-f]{4})〕")
OPT_CHOICE_RE = re.compile(r"^　　(\d+)\. (.*?)　→ 〔L([0-9a-f]{4})〕")
SCENE_NAME_RE = re.compile(r"^([km])_(\d\d)")
HEADER_RE = re.compile(r"^\ufeff?(\S+)\.bin　(.*)$")
TOKEN_RE = re.compile(
    r"\s*(?:(\()|(\))|(かつ|または)|(システム値|フラグ|変数|局所)\[(\d+)\]|(==|!=|>=|<=|<|>)|(%)|(\+)|(-)|(\d+))")


class TfaError(Exception):
    pass


# ----------------------------------------------------------------------------------------- expressions

class ExprParser:
    """Readable condition / value -> Python source over F (flags), V (variables), L (locals), Y(n) (system)."""

    def __init__(self, text: str):
        self.toks: list[tuple[str, object]] = []
        pos = 0
        text = text.strip()
        while pos < len(text):
            m = TOKEN_RE.match(text, pos)
            if not m or m.end() == pos:
                raise TfaError(f"expression not understood: {text!r} at {pos}")
            pos = m.end()
            if m.group(1):
                self.toks.append(("(", None))
            elif m.group(2):
                self.toks.append((")", None))
            elif m.group(3):
                self.toks.append(("logic", m.group(3)))
            elif m.group(4):
                self.toks.append(("ref", (m.group(4), int(m.group(5)))))
            elif m.group(6):
                self.toks.append(("cmp", m.group(6)))
            elif m.group(7):
                self.toks.append(("arith", "%"))
            elif m.group(8):
                self.toks.append(("arith", "+"))
            elif m.group(9):
                self.toks.append(("arith", "-"))
            else:
                self.toks.append(("num", int(m.group(10))))
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def prim(self) -> str:
        k, v = self.take()
        if k == "(":
            s = self.chain()
            if self.take()[0] != ")":
                raise TfaError("missing )")
            return "(" + s + ")"
        if k == "num":
            return str(v)
        if k == "ref":
            kind, n = v
            return {"フラグ": f"F.get({n},0)", "変数": f"V.get({n},0)", "局所": f"L.get({n},0)",
                    "システム値": f"Y({n})"}[kind]
        raise TfaError(f"unexpected token {k} {v}")

    def arith(self) -> str:
        s = self.prim()
        while self.peek()[0] == "arith":
            op = self.take()[1]
            if op == "%":
                s = f"({s} % max(1, {self.prim()}))"
            else:
                s = f"({s} {op} {self.prim()})"
        return s

    def cmp(self) -> str:
        s = self.arith()
        if self.peek()[0] == "cmp":
            op = self.take()[1]
            return f"({s} {op} {self.arith()})"
        return s

    def chain(self) -> str:
        s = self.cmp()
        while self.peek()[0] == "logic":
            op = self.take()[1]
            s = f"({s} {'and' if op == 'かつ' else 'or'} {self.cmp()})"
        return s

    def compile(self):
        s = self.chain()
        if self.i != len(self.toks):
            raise TfaError("trailing tokens")
        return eval("lambda F,L,V,Y: int(bool(" + s + "))")  # noqa: S307 (our own generated source)


_expr_cache: dict[str, object] = {}


def compile_expr(text: str):
    f = _expr_cache.get(text)
    if f is None:
        f = ExprParser(text).compile()
        _expr_cache[text] = f
    return f


# ----------------------------------------------------------------------------------------- parsing

class Program:
    def __init__(self, name: str, side: str, header: str):
        self.name = name
        self.side = side  # k / m / g
        self.header = header
        m = SCENE_NAME_RE.match(name)
        self.day = int(m.group(2)) if m else 0
        self.stmts: list[tuple] = []
        self.labels: dict[str, int] = {}
        self.entry_labels: dict[str, int] = {}
        self.lines = 0
        self.movies = 0
        self.lcap: dict[int, int] = {}  # local n -> highest value that matters (larger values behave alike)


def parse_scene(path: str, name: str, side: str) -> Program:
    with open(path, encoding="utf-8-sig") as fh:
        rows = fh.read().split("\n")
    header = rows[0].strip() if rows else ""
    hm = HEADER_RE.match(rows[0]) if rows else None
    prog = Program(name, side, hm.group(2) if hm else header)
    pending_labels: list[str] = []
    i = 0
    n = len(rows)
    # skip the front matter up to the ruler line
    while i < n and not rows[i].startswith("────"):
        i += 1
    i += 1
    S = prog.stmts

    def emit(st: tuple) -> None:
        for lb in pending_labels:
            prog.labels[lb] = len(S)
        pending_labels.clear()
        S.append(st)

    while i < n:
        row = rows[i].rstrip("\r")
        i += 1
        if not row.strip():
            continue
        lm = LABEL_RE.match(row)
        if lm:
            pending_labels.append(lm.group(1))
            continue
        m = STMT_RE.match(row)
        if not m:
            continue
        addr, body = m.group(1), m.group(2)
        if body.startswith("【"):
            lm2 = LINE_RE.match(body)
            if not lm2:
                # the game's own typo: "【まりな。本文" (the closing bracket is missing, m_04fuj 0b29)
                tm = re.match(r"^【([^。】]{1,8})。(.*?)(?:　［ボイス (\w+)］)?$", body, re.S)
                if not tm:
                    raise TfaError(f"{name} {addr}: line not understood")
                lm2 = tm
            emit(("line", addr, lm2.group(1), lm2.group(2), lm2.group(3)))
            prog.lines += 1
            continue
        if body.startswith("・"):
            am = re.match(r"^・(フラグ|変数|局所)\[(\d+)\] = (.*)$", body)
            if not am:
                raise TfaError(f"{name} {addr}: assignment not understood: {body}")
            emit(("set", am.group(1), int(am.group(2)), compile_value(am.group(3))))
            continue
        if body.startswith("◇ もし "):
            cm = re.match(r"^◇ もし (.*) でなければ → 〔L([0-9a-f]{4})〕$", body)
            if not cm:
                raise TfaError(f"{name} {addr}: condition not understood: {body}")
            for lm3 in re.finditer(r"局所\[(\d+)\] (?:==|!=|>=|<=|<|>) (\d+)", cm.group(1)):
                n3 = int(lm3.group(1))
                prog.lcap[n3] = max(prog.lcap.get(n3, 1), int(lm3.group(2)) + 1)
            emit(("if", compile_expr(cm.group(1)), cm.group(2)))
            continue
        if body.startswith("→ 〔L"):
            emit(("goto", body[len("→ 〔L"):len("→ 〔L") + 4]))
            continue
        if body.startswith("→ このシーンの先頭"):
            emit(("top",))
            continue
        if body.startswith("▶ シーン移動"):
            mm = re.match(r"^▶ シーン移動 → シーン (\S+?)(?: の 〔L([0-9a-f]{4})〕)?$", body)
            if not mm:
                raise TfaError(f"{name} {addr}: move not understood: {body}")
            emit(("move", mm.group(1), mm.group(2)))
            continue
        if body.startswith("▶ 捜査画面"):
            opts = []
            while i < n:
                om = OPT_TARGET_RE.match(rows[i])
                if not om:
                    break
                opts.append((int(om.group(1)), om.group(2)))
                i += 1
            bg = re.match(r"^▶ 捜査画面（背景 ([^）]*)）", body)
            emit(("inv", addr, bg.group(1) if bg else "", opts))
            continue
        if body.startswith("▶ 移動マップ"):
            opts = []
            while i < n:
                om = OPT_PLACE_RE.match(rows[i])
                if not om:
                    break
                opts.append((int(om.group(1)), om.group(2), om.group(3)))
                i += 1
            emit(("map", addr, opts))
            continue
        if body.startswith("［選択肢］"):
            opts = []
            while i < n:
                om = OPT_CHOICE_RE.match(rows[i])
                if not om:
                    break
                opts.append((int(om.group(1)), om.group(2), om.group(3)))
                i += 1
            emit(("choice", addr, opts))
            continue
        if body.startswith("■ 実行停止"):
            emit(("end",))
            continue
        if body.startswith("［"):
            ev = parse_event(body, addr)
            if ev:
                emit(ev)
            continue
        # a narration line (no speaker) with a voice
        nm = NARR_RE.match(body)
        if nm:
            emit(("line", addr, None, nm.group(1), nm.group(2)))
            prog.lines += 1
            continue
        raise TfaError(f"{name} {addr}: statement not understood: {body[:60]}")
    # a label at the very end points past the last statement
    for lb in pending_labels:
        prog.labels[lb] = len(S)
    prog.movies = sum(1 for s in S if s[0] == "ev" and s[1] == "movie")
    return prog


def parse_event(body: str, addr: str) -> tuple | None:
    m = re.match(r"^［背景・CG: ([^（]+)（切替 (\d+)）］", body)
    if m:
        return ("ev", "bg", m.group(1), int(m.group(2)))
    m = re.match(r"^［CG スクロール表示: ([^（]+)（方向 (\d+)）", body)
    if m:
        return ("ev", "bg", m.group(1), -1)
    m = re.match(r"^［BGM: (\S+)］", body)
    if m:
        return ("ev", "bgm", m.group(1))
    if body.startswith("［BGM 停止"):
        return ("ev", "bgm", None)
    m = re.match(r"^［効果音: (\S+)］", body)
    if m:
        return ("ev", "se", m.group(1))
    m = re.match(r"^［ループ効果音 開始: (\S+)］", body)
    if m:
        return ("ev", "se", m.group(1))
    m = re.match(r"^［ムービー: (\S+)］", body)
    if m:
        return ("ev", "movie", m.group(1), addr)
    m = re.match(r"^［待ち (\d+) ms］", body)
    if m:
        return ("ev", "wait", int(m.group(1)))
    m = re.match(r"^［立ち絵 位置(\d): (\S+)］", body)
    if m:
        return ("ev", "face", int(m.group(1)), m.group(2))
    m = re.match(r"^［立ち絵 位置(\d) 消去］", body)
    if m:
        return ("ev", "face", int(m.group(1)), None)
    m = re.match(r"^［(暗転|白く飛ばす)（(\d+) ms）］", body)
    if m:
        return ("ev", "fade", m.group(1), int(m.group(2)))
    return None  # window clears, shakes, marks, disc requests, max*(..), sound waits: no effect on the order


def load_programs(root: str) -> dict[str, Program]:
    base = os.path.join(root, SCRIPT_DIR)
    progs: dict[str, Program] = {}
    for d, side in SIDE_DIRS.items():
        p = os.path.join(base, d)
        if not os.path.isdir(p):
            raise TfaError(f"{p}: not found")
        for fn in sorted(os.listdir(p)):
            if fn.endswith(".txt"):
                name = fn[:-4]
                progs[name] = parse_scene(os.path.join(p, fn), name, side)
    # resolve label addresses to statement indexes lazily at run time (labels dict per program)
    return progs


# ----------------------------------------------------------------------------------------- state

class State:
    __slots__ = ("scene", "pc", "F", "V", "L", "sysv", "side", "bg", "bgm", "faces", "pend", "fadeq", "day", "chap", "pending")

    def __init__(self):
        self.scene = ""
        self.pc = 0
        self.F: dict[int, int] = {}
        self.V: dict[int, int] = {}
        self.L: dict[int, int] = {}
        self.sysv: dict[int, int] = {4: 1}
        self.side = "k"
        self.bg: str | None = None
        self.bgm: str | None = None
        self.faces: dict[int, str] = {}
        self.pend: list[tuple] = []
        self.fadeq = 0
        self.day = 1
        self.chap = 1  # the chapter (of the chapter-select table) being played: its flags are set first
        self.pending: set = set()  # flags still to be set before the next chapter may begin

    def copy(self) -> "State":
        s = State()
        s.scene, s.pc, s.side, s.bg, s.bgm, s.fadeq, s.day = (self.scene, self.pc, self.side, self.bg, self.bgm,
                                                              self.fadeq, self.day)
        s.chap = self.chap
        s.pending = set(self.pending)
        s.F = dict(self.F)
        s.V = dict(self.V)
        s.L = dict(self.L)
        s.sysv = dict(self.sysv)
        s.faces = dict(self.faces)
        s.pend = list(self.pend)
        return s

    def key(self) -> tuple:
        return (self.scene, self.pc, tuple(sorted(self.F.items())), tuple(sorted(self.V.items())),
                tuple(sorted(self.L.items())), self.bg, self.bgm)

    def Y(self, n: int) -> int:
        if n == 11:  # progress: 2*(day-1)+(time of day-1); the day is the one of the scene's name
            t = 2 if self.side == "k" else 3
            return 2 * (self.day - 1) + (self.V.get(t, 1) - 1)
        if n == 10:
            return 0
        return self.sysv.get(n, 0)


class Rec:
    """Collects the new events of a run segment; `shown` / `texts` are the committed sets."""

    def __init__(self, shown: set, texts: set, trial: bool, seen_flags: set | None = None,
                 seen_scenes: set | None = None):
        self.shown = shown
        self.texts = texts
        self.seen_flags = seen_flags if seen_flags is not None else set()
        self.seen_scenes = seen_scenes if seen_scenes is not None else set()
        self.trial = trial
        self.lshown: set = set()
        self.ltexts: set = set()
        self.events: list[dict] = []
        self.new = 0
        self.skipped = 0
        self.progress = 0  # first-time flags and first-time scenes
        self.lflags: set = set()
        self.lscenes: set = set()

    def is_new_line(self, scene: str, addr: str, text: str, voiced: bool) -> bool:
        key = (scene, addr)
        if key in self.shown or key in self.lshown:
            return False
        if not voiced and len(text) >= DEDUP_TEXT_MIN:
            tk = (scene, text)
            if tk in self.texts or tk in self.ltexts:
                return False
        return True

    def mark(self, scene: str, addr: str, text: str, voiced: bool) -> None:
        self.lshown.add((scene, addr))
        if not voiced and len(text) >= DEDUP_TEXT_MIN:
            self.ltexts.add((scene, text))

    def commit(self) -> None:
        self.shown |= self.lshown
        self.texts |= self.ltexts
        self.seen_flags |= self.lflags
        self.seen_scenes |= self.lscenes


# ----------------------------------------------------------------------------------------- interpreter

class Machine:
    def __init__(self, progs: dict[str, Program]):
        self.progs = progs
        self.notes: collections.Counter = collections.Counter()
        self.ambig: list[str] = []

    def target(self, prog: Program, label: str | None) -> int:
        if label is None:
            return 0
        t = prog.labels.get(label)
        if t is None:
            raise TfaError(f"{prog.name}: label L{label} missing")
        return t

    def enter(self, st: State, scene: str, label: str | None) -> None:
        prog = self.progs.get(scene)
        if prog is None:
            raise TfaError(f"scene {scene} missing")
        st.scene = scene
        st.pc = self.target(prog, label)
        st.L = {}
        st.side = prog.side if prog.side in ("k", "m") else st.side
        if prog.day > 0:
            st.day = prog.day
        st.pend = []

    def run(self, st: State, rec: Rec) -> str:
        """Run until the next menu (st.pc at it), the end or a step limit. Returns 'menu' / 'end' / 'limit'."""
        steps = 0
        prog = self.progs[st.scene]
        S = prog.stmts
        while True:
            steps += 1
            if steps > MAX_SEG_STEPS:
                return "limit"
            if st.pc >= len(S):
                return "end"
            s = S[st.pc]
            k = s[0]
            if k == "line":
                _, addr, spk, text, voice = s
                voiced = voice is not None
                if rec.is_new_line(st.scene, addr, text, voiced):
                    rec.mark(st.scene, addr, text, voiced)
                    rec.new += 1
                    rec.events.extend(st.pend)
                    st.pend = []
                    rec.events.append({"type": "line", "scene": st.scene, "addr": addr, "speaker": spk,
                                       "text": text, "voice": voice, "bg": st.bg, "bgm": st.bgm,
                                       "faces": {str(p): f for p, f in sorted(st.faces.items())},
                                       "side": st.side, "day": prog.day})
                else:
                    rec.skipped += 1
                    st.pend = []
                st.pc += 1
            elif k == "set":
                _, kind, n, fn = s
                val = int(fn(st.F, st.L, st.V, st.Y))
                if kind == "局所":
                    val = min(val, prog.lcap.get(n, 2))
                    st.L[n] = val
                elif kind == "フラグ":
                    st.F[n] = val
                    if val:
                        ch = self.flag_ch.get(n)
                        if ch is not None and ch > st.chap and rec.trial:
                            return "illegal"  # a later chapter's flag before this chapter is done
                        if n not in rec.seen_flags and n not in rec.lflags:
                            rec.lflags.add(n)
                            rec.progress += 1
                        if n in st.pending:
                            st.pending.discard(n)
                            while not st.pending and st.chap < len(self.chap_flags):
                                st.chap += 1
                                rec.progress += 1
                                st.pending = ({f for f in self.chap_flags[st.chap - 1] if not st.F.get(f)}
                                              if st.chap <= len(self.chap_flags) else set())
                else:
                    st.V[n] = val
                    # the other protagonist is taken to be at the same place and time (the scripts' sync
                    # conditions: var[4] == var[5], var[2] == var[3])
                    mir = _MIRROR_K if st.side == "k" else _MIRROR_M
                    if n in mir:
                        st.V[mir[n]] = val
                st.pc += 1
            elif k == "if":
                _, fn, label = s
                if fn(st.F, st.L, st.V, st.Y):
                    st.pc += 1
                else:
                    st.pc = self.target(prog, label)
            elif k == "goto":
                st.pc = self.target(prog, s[1])
            elif k == "top":
                st.pc = 0
            elif k == "move":
                _, scene, label = s
                if scene == "chapter" or scene not in self.progs:
                    return "end"
                if self.moves_log is not None:
                    self.moves_log.append((scene, label))
                    if len(self.moves_log) == 1:
                        self.snap_flags = {k for k, v in st.F.items() if v}
                self.enter(st, scene, label)
                prog = self.progs[st.scene]
                S = prog.stmts
                if self.on_enter:
                    self.on_enter(st, rec)
            elif k in ("inv", "map", "choice"):
                if not self.options(st):
                    st.pc += 1  # a menu without options: nothing to choose
                    continue
                return "menu"
            elif k == "end":
                return "end"
            elif k == "ev":
                self.event(st, s, rec)
                st.pc += 1
            else:
                st.pc += 1

    on_enter = None
    moves_log = None
    snap_flags: set = set()
    chap_flags: list = []  # chap_flags[k-1] = flags that must all be set before chapter k+1 may begin
    flag_ch: dict = {}  # flag -> the chapter it belongs to

    def init_chap(self, st: State, chap: int = 1) -> None:
        st.chap = chap
        st.pending = ({f for f in self.chap_flags[chap - 1] if not st.F.get(f)}
                      if 0 < chap <= len(self.chap_flags) else set())

    def event(self, st: State, s: tuple, rec: Rec) -> None:
        t = s[1]
        if t == "bg":
            st.bg = s[2]
        elif t == "bgm":
            st.bgm = s[2]
        elif t == "face":
            if s[3] is None:
                st.faces.pop(s[2], None)
            else:
                st.faces[s[2]] = s[3]
        elif t == "se":
            st.pend.append({"type": "se", "name": s[2]})
            del st.pend[:-MAX_PEND]
        elif t == "wait":
            st.pend.append({"type": "wait", "ms": s[2]})
            del st.pend[:-MAX_PEND]
        elif t == "fade":
            if s[3] >= 500 or s[2] == "白く飛ばす":
                st.fadeq = 1
        elif t == "movie":
            key = (st.scene, s[3], "mv")
            if key not in rec.shown and key not in rec.lshown:
                rec.lshown.add(key)
                rec.new += 1
                rec.events.extend(st.pend)
                st.pend = []
                rec.events.append({"type": "movie", "scene": st.scene, "addr": s[3], "name": s[2],
                                   "side": st.side, "day": self.progs[st.scene].day})
            else:
                rec.skipped += 1
                st.pend = []

    def options(self, st: State) -> list[tuple]:
        """[(cost, label)] of the menu at st.pc."""
        s = self.progs[st.scene].stmts[st.pc]
        if s[0] == "inv":
            return [(COST_CHOICE, lb) for _, lb in s[3]]
        if s[0] == "map":
            return [(COST_MAP, lb) for _, _, lb in s[2]]
        if s[0] == "choice":
            return [(COST_CHOICE, lb) for _, _, lb in s[2]]
        return []

    def choose(self, st: State, i: int) -> State:
        prog = self.progs[st.scene]
        opts = self.options(st)
        st2 = st.copy()
        st2.pc = self.target(prog, opts[i][1])
        return st2


# Assignments need numbers, not truth values: compiled separately from conditions.
def compile_value(text: str):
    f = _expr_cache.get("V:" + text)
    if f is None:
        p = ExprParser(text)
        s = p.chain()
        if p.i != len(p.toks):
            raise TfaError("trailing tokens")
        f = eval("lambda F,L,V,Y: " + s)  # noqa: S307
        _expr_cache["V:" + text] = f
    return f


# ----------------------------------------------------------------------------------------- driver

class Walker:
    def __init__(self, progs: dict[str, Program], root: str):
        self.m = Machine(progs)
        self.progs = progs
        self.root = root
        self.shown: set = set()
        self.texts: set = set()
        self.events: list[dict] = []
        self.seen_flags: set = set()
        self.seen_scenes: set = set()
        self.sweeps = 0
        self.retried: dict = {}
        self.perm_seed = 0
        self._dist_cache: dict = {}
        self.scene_graph: dict = {}
        self.flag_scenes: dict = {}
        for name, prog in progs.items():
            for stmt in prog.stmts:
                if stmt[0] == "move":
                    self.scene_graph.setdefault(name, set()).add(stmt[1])
                elif stmt[0] == "set" and stmt[1] == "フラグ" and name != "chapter":
                    self.flag_scenes.setdefault(stmt[2], set()).add(name)
        self.chapters: list[tuple] = []
        self.jumps: list[dict] = []
        self.last_scene = ""
        self.cap_hits = 0
        self.fallbacks = 0
        self.passes: list[dict] = []
        self.m.on_enter = self.on_enter

    def on_enter(self, st: State, rec: Rec) -> None:
        prog = self.progs[st.scene]
        if st.scene not in rec.seen_scenes and st.scene not in rec.lscenes:
            rec.lscenes.add(st.scene)
            rec.progress += 1
        rec.events.append({"type": "enter", "scene": st.scene, "side": st.side, "day": prog.day,
                           "header": prog.header, "fade": st.fadeq})
        st.fadeq = 0

    def search(self, st0: State) -> list[int] | None:
        m = self.m
        seen = {st0.key()}
        heap: list = []
        seq = 0
        # entries: (cost, seq, kind, state, path); kind 0 = found, 1 = open menu
        expand: list[tuple] = [(0, 0, st0, ())]
        nodes = 0
        # Dijkstra: pop the cheapest; found entries return, open entries expand
        heapq.heappush(heap, (0, 0, 1, 0, st0, ()))
        counter = 1
        while heap:
            cost, _, kind, _, st, path = heapq.heappop(heap)
            if kind == 0:
                return list(path)
            opts = m.options(st)
            for i in self.order(st, len(opts)):
                c = opts[i][0]
                nodes += 1
                if nodes > MAX_SEARCH_NODES:
                    self.cap_hits += 1
                    return None
                st2 = m.choose(st, i)
                rec = Rec(self.shown, self.texts, True, self.seen_flags, self.seen_scenes)
                scene_before = st.scene
                r = m.run(st2, rec)
                if r == "illegal":
                    continue
                c2 = cost + c + (COST_SCENE if st2.scene != scene_before else 0)
                p2 = path + (i,)
                if rec.new > 0 or rec.progress > 0:
                    heapq.heappush(heap, (c2 + (0 if rec.new > 0 else PROGRESS_PENALTY), counter, 0, 0, None, p2))
                    counter += 1
                if rec.new == 0 and r == "menu":
                    kk = st2.key()
                    if kk not in seen:
                        seen.add(kk)
                        heapq.heappush(heap, (c2, counter, 1, 0, st2, p2))
                        counter += 1
        return None

    def order(self, st: State, n: int) -> list[int]:
        """Option order of a menu: as listed, or (on a restart of a chapter) a fixed shuffle per menu."""
        idx = list(range(n))
        if self.perm_seed:
            random.Random(f"{self.perm_seed}/{st.scene}/{st.pc}").shuffle(idx)
        return idx

    def goal_dist(self, pending: set) -> dict:
        """Number of scene moves from each scene to a scene that sets one of the pending flags."""
        key = frozenset(pending)
        hit = self._dist_cache.get(key)
        if hit is not None:
            return hit
        targets = set()
        for f in pending:
            targets |= self.flag_scenes.get(f, set())
        dist = {t: 0 for t in targets}
        frontier = list(targets)
        while frontier:
            nxt = []
            for sc in frontier:
                for src, dsts in self.scene_graph.items():
                    if sc in dsts and src not in dist:
                        dist[src] = dist[sc] + 1
                        nxt.append(src)
            frontier = nxt
        self._dist_cache[key] = dist
        return dist

    def sweep(self, st0: State) -> list[int] | None:
        """Fallback 1: round-robin over the options of each menu (every object is looked at in turn, so every
        counter climbs together), never leaving the game scene unless that shows something new. Stops at the
        first new line / flag / scene."""
        m = self.m
        st = st0
        path: list[int] = []
        ptr: dict[tuple, int] = {}
        for _ in range(SWEEP_STEPS):
            dist = self.goal_dist(st.pending)
            opts = m.options(st)
            if not opts:
                return None
            key = (st.scene, st.pc)
            start = ptr.get(key, 0)
            taken = None
            order = self.order(st, len(opts))
            for off in range(len(opts)):
                i = order[(start + off) % len(opts)]
                st2 = m.choose(st, i)
                rec = Rec(self.shown, self.texts, True, self.seen_flags, self.seen_scenes)
                r = m.run(st2, rec)
                if r == "illegal":
                    continue
                if rec.new > 0 or rec.progress > 0:
                    return path + [i]
                if r != "menu":
                    continue
                if st2.scene != st.scene:
                    # leave the scene only towards a scene that sets one of the flags the chapter waits for
                    if dist.get(st2.scene, 99) >= dist.get(st.scene, 99):
                        continue
                taken = (i, st2)
                break
            if taken is None:
                return None
            ptr[key] = (order.index(taken[0]) + 1) % len(opts)
            path.append(taken[0])
            st = taken[1]
        return None

    def playouts(self, st0: State) -> list[int] | None:
        """Fallback when the breadth-first search ran out of nodes: seeded random walks from the menu; the
        cheapest walk that shows a new line (or sets a new flag / enters a new scene) is taken."""
        m = self.m
        rng = random.Random(1000003 + self.fallbacks)
        self.fallbacks += 1
        best: tuple | None = None
        for n in range(PLAYOUT_MAX):
            if best is not None and n >= PLAYOUT_MIN:
                break
            st = st0
            path: list[int] = []
            cost = 0
            for _ in range(PLAYOUT_STEPS):
                opts = m.options(st)
                if not opts:
                    break
                i = rng.randrange(len(opts))
                st2 = m.choose(st, i)
                rec = Rec(self.shown, self.texts, True, self.seen_flags, self.seen_scenes)
                r = m.run(st2, rec)
                if r == "illegal":
                    break
                cost += opts[i][0] + (COST_SCENE if st2.scene != st.scene else 0)
                path.append(i)
                if rec.new > 0 or rec.progress > 0:
                    c = cost + (0 if rec.new > 0 else PROGRESS_PENALTY)
                    if best is None or (c, len(path)) < best[:2]:
                        best = (c, len(path), list(path))
                    break
                if r != "menu":
                    break
                if best is not None and cost >= best[0]:
                    break
                st = st2
        return best[2] if best else None

    def chapter_table(self, sys4: int) -> tuple[list[tuple], list[set]]:
        """Entry point (scene, label) of every chapter of one side and the flags set when it is entered: the
        chapter-select scene is run with sys[13] = n on an empty state and the first scene move is taken."""
        m = self.m
        out: list[tuple] = []
        flags: list[set] = []
        for n in range(1, 80):
            st = State()
            st.sysv = {4: sys4, 13: n}
            m.enter(st, "chapter", None)
            m.moves_log = []
            m.snap_flags = set()
            rec = Rec(set(), set(), True)
            m.run(st, rec)
            log = m.moves_log
            m.moves_log = None
            if not log or log[0][0] in ("g_start", "chapter", "c_01"):
                break
            out.append(log[0])
            flags.append(set(m.snap_flags))
        return out, flags

    def set_chapters(self, entries: list[tuple], flags: list[set]) -> None:
        """chap_flags[k-1] = the flags set when chapter k+1 is entered (all the earlier chapters done)."""
        self.chapters = entries
        # a flag no script sets (only the chapter select does) cannot be waited for
        settable = set(self.flag_scenes)
        ff = [{f for f in fs if f in settable} for fs in flags[1:]]  # F_{k+1} for k = 1 .. N-1
        self.m.chap_flags = ff
        fch: dict = {}
        seen: set = set()
        for k, fs in enumerate(ff, 1):
            for f in sorted(fs - seen):
                fch[f] = k
            seen |= fs
        self.m.flag_ch = fch

    def chapter_jump(self, st: State, n: int, rec_sink: list) -> State:
        """What the chapter select does for chapter n (flags of the earlier chapters set, variables set), then
        the scene of the chapter is played up to its first menu."""
        m = self.m
        st2 = st.copy()
        st2.sysv[13] = n
        m.enter(st2, "chapter", None)
        rec = Rec(self.shown, self.texts, False, self.seen_flags, self.seen_scenes)
        m.run(st2, rec)
        rec.commit()
        rec_sink.append({"type": "chapterJump", "chapter": n, "scene": st2.scene})
        rec_sink.extend(rec.events)
        st2.sysv[13] = 0
        m.init_chap(st2, n)
        return st2

    def play(self, st: State, label: str) -> str:
        """Play from `st` (already entered) until the walk ends or nothing new can be reached."""
        m = self.m
        rec = Rec(self.shown, self.texts, False, self.seen_flags, self.seen_scenes)
        start_events = len(self.events)
        r = m.run(st, rec)
        rec.commit()
        self.events.extend(rec.events)
        commits = 0
        why = "end"
        while r == "menu":
            commits += 1
            if commits > MAX_COMMITS:
                why = "commit limit"
                break
            self.last_scene = st.scene
            path = self.search(st)
            if path is None:
                path = self.sweep(st)
                if path is not None:
                    self.sweeps += 1
            if path is None:
                path = self.playouts(st)
            if path is None:
                nxt = st.chap + 1
                # first start the stuck chapter over (its flags and variables as the chapter select sets them,
                # the lines already shown stay shown): an out-of-order click can have closed a path of it
                tries = self.retried.get((label, st.chap), 0)
                retry = self.chapters and 1 <= st.chap <= len(self.chapters) and tries < MAX_RESTARTS
                if retry:
                    self.retried[(label, st.chap)] = tries + 1
                    self.perm_seed = tries  # 0 = menus as listed
                    nxt = st.chap
                else:
                    self.perm_seed = 0
                if self.chapters and nxt <= len(self.chapters):
                    st = self.chapter_jump(st, nxt, self.events)
                    self.jumps.append({"pass": label, "chapter": nxt, "entry": list(self.chapters[nxt - 1]),
                                       "after": self.last_scene, "restart": bool(retry)})
                    rec = Rec(self.shown, self.texts, False, self.seen_flags, self.seen_scenes)
                    r = m.run(st, rec)
                    rec.commit()
                    self.events.extend(rec.events)
                    if r != "menu":
                        why = "end" if r == "end" else "step limit"
                        break
                    continue
                why = "nothing new reachable"
                break
            for i in path:
                st = m.choose(st, i)
                rec = Rec(self.shown, self.texts, False, self.seen_flags, self.seen_scenes)
                r = m.run(st, rec)
                rec.commit()
                self.events.extend(rec.events)
                if r != "menu":
                    break
        else:
            why = "end" if r == "end" else "step limit"
        self.passes.append({"name": label, "events": len(self.events) - start_events, "stopped": why,
                            "lastScene": st.scene})
        return why


def run_all(root: str) -> tuple[Walker, list[dict], dict]:
    progs = load_programs(root)
    w = Walker(progs, root)
    m = w.m

    # ---- Kojiro side (with g_start) ----
    kt, kf = w.chapter_table(1)
    mt, mf = w.chapter_table(2)
    w.chapter_tab_k = [list(x) for x in kt]
    w.chapter_tab_m = [list(x) for x in mt]
    w.set_chapters(kt, kf)
    st = State()
    st.sysv = {4: 1}
    st.F = {}
    m.init_chap(st, 1)
    w.m.enter(st, "g_start", None)
    w.events.append({"type": "enter", "scene": "g_start", "side": "g", "day": 0, "header": progs["g_start"].header,
                     "fade": 0})
    why_k = w.play(st, "kojiro")
    k_events = len(w.events)

    # ---- Marina side: a fresh save, flags 64 and 65 kept ----
    w.set_chapters(mt, mf)
    st2 = State()
    st2.sysv = {4: 2}
    st2.F = {64: 1, 65: 1}
    st2.V = {0: 1, 1: 1, 2: 1, 3: 1}
    m.init_chap(st2, 1)
    m.enter(st2, "m_start", None)
    w.events.append({"type": "enter", "scene": "m_start", "side": "m", "day": 0, "header": progs["m_start"].header,
                     "fade": 0})
    why_m = w.play(st2, "marina")
    return w, w.events, {"kojiro": why_k, "marina": why_m, "kEvents": k_events}


def interludes(w: Walker) -> list[list[dict]]:
    """c_01 cut at its DAYSnn movies: index n-1 = the events of piece n (without its opening DAYS movie)."""
    m = w.m
    st = State()
    st.sysv = {4: 0}
    m.enter(st, "c_01", None)
    rec = Rec(set(), set(), False)
    r = m.run(st, rec)
    pieces: list[list[dict]] = []
    cur: list[dict] | None = None
    for e in rec.events:
        if e["type"] == "movie" and re.match(r"DAYS0\d\.STR", e["name"]):
            cur = []
            pieces.append(cur)
            continue  # the day card is already shown by the day's own scene
        if cur is None:
            continue
        cur.append(e)
    w.m.notes["c01_end"] = 1 if r == "end" else 0
    return pieces


def merge(events: list[dict], k_count: int, pieces: list[list[dict]], w: Walker) -> tuple[list[dict], list[str]]:
    """Insert piece n of c_01 before the first scene of day n+1 of the Kojiro side."""
    notes: list[str] = []
    kev = events[:k_count]
    mev = events[k_count:]
    out: list[dict] = []
    inserted = 0
    next_piece = 0
    pending_idx = {}
    for idx, e in enumerate(kev):
        if e["type"] == "enter":
            sm = SCENE_NAME_RE.match(e["scene"])
            if sm and sm.group(1) == "k":
                d = int(sm.group(2))
                while next_piece < len(pieces) and next_piece + 1 < d:
                    n = next_piece + 1
                    for pe in pieces[next_piece]:
                        pe = dict(pe)
                        pe["interlude"] = n
                        pe["side"] = "k"
                        out.append(pe)
                    pending_idx[n] = len(out)
                    notes.append(f"c_01 piece {n} ({len(pieces[next_piece])} events) inserted before {e['scene']}")
                    next_piece += 1
                    inserted += 1
        out.append(e)
    # pieces not placed (day beyond the Kojiro side): after the Kojiro side
    while next_piece < len(pieces):
        n = next_piece + 1
        for pe in pieces[next_piece]:
            pe = dict(pe)
            pe["interlude"] = n
            out.append(pe)
        notes.append(f"c_01 piece {n} appended after the Kojiro side")
        next_piece += 1
    out.extend(mev)
    return out, notes


def scene_coverage(progs: dict[str, Program], events: list[dict]) -> dict[str, dict]:
    shown: collections.Counter = collections.Counter()
    for e in events:
        if e["type"] == "line":
            shown[e["scene"]] += 1
    cov = {}
    for name, p in progs.items():
        cov[name] = {"lines": p.lines, "shown": shown.get(name, 0)}
    return cov


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    default_root = "E:/temp/PS_EVE_TFA解析データ"
    if not os.path.isdir(default_root) and os.path.isdir("G:/PS_EVE_TFA解析データ"):
        default_root = "G:/PS_EVE_TFA解析データ"
    ap.add_argument("--root", default=default_root)
    ap.add_argument("--out", default="E:/filmcraft_JPN/tfa_out/route")
    ap.add_argument("--verify", action="store_true", help="only parse every scene and print counts")
    a = ap.parse_args(argv)
    try:
        if a.verify:
            progs = load_programs(a.root)
            print(f"{len(progs)} scenes, {sum(p.lines for p in progs.values())} lines, "
                  f"{sum(p.movies for p in progs.values())} movie statements")
            return 0
        w, events, info = run_all(a.root)
        pieces = interludes(w)
        merged, notes = merge(events, info["kEvents"], pieces, w)
    except TfaError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    out = write_route(a.root, a.out, w, merged, notes, info, pieces)
    print(out)
    return 0


RULES = [
    "Order: g_start, Kojiro side (k_start .. k_07*, g_end without ending movies, k_end), Marina side "
    "(m_start .. m_07*, g_end with SCENE12 + ENDING, m_end); c_01 pieces after the last scene of day n of the "
    "Kojiro side.",
    "Menus (investigation screen, map, choice): the cheapest sequence of choices that shows a line or movie not "
    "shown yet is taken (choice 1, map 5, leaving the game scene +1000); lowest object number first, so an "
    "object that answers differently each time is looked at until its lines are all shown.",
    "A line (scene + address) is written once, at its first appearance; an unvoiced line of 8+ characters whose "
    "text was already shown in the same scene is executed but not written.",
    "Chapters of the chapter-select table are done in order: a flag of a later chapter may not be set before the "
    "flags of the current chapter are all set (this keeps the outings of a day from being skipped by shortcuts "
    "in the scripts' conditions).",
    "When nothing new can be reached (breadth-first search, round-robin sweep, seeded random walks all fail) the "
    "next chapter is entered as the game's chapter select does (flags of the earlier chapters set, variables "
    "set); each such jump is listed in chapterJumps.",
    "sys[11] = 2*(day-1)+(time of day-1), the day taken from the scene name; sys[10] (random) = 0; sys[4] = 1 "
    "for the Kojiro side, 2 for the Marina side; the Marina side starts from a fresh save keeping flags 64, 65.",
]


def visits(merged: list[dict]) -> list[dict]:
    """The scenes in play order: one row per scene entry with the lines written under it."""
    rows: list[dict] = []
    cur = None
    for e in merged:
        t = e.get("type")
        if t == "enter":
            cur = {"order": len(rows) + 1, "scene": e["scene"], "side": e.get("side"), "day": e.get("day"),
                   "header": str(e.get("header", "")).replace("（推定）", ""), "lines": 0, "movies": 0}
            rows.append(cur)
        elif t == "chapterJump" and cur is not None:
            cur["jumpedInto"] = e.get("chapter")
        elif t in ("line", "movie"):
            if cur is None or (e.get("interlude") and cur.get("interlude") != e.get("interlude")):
                cur = {"order": len(rows) + 1, "scene": e.get("scene"), "side": e.get("side"), "day": e.get("day"),
                       "header": "c_01 interlude", "lines": 0, "movies": 0, "interlude": e.get("interlude")}
                rows.append(cur)
            cur["lines" if t == "line" else "movies"] += 1
    return [r for r in rows if r["lines"] or r["movies"]]


def write_route(root, out_dir, w, merged, notes, info, pieces) -> str:
    cov = scene_coverage(w.progs, [e for e in merged if not e.get("interlude")])
    ambig = []
    for j in w.jumps:
        ambig.append(f"chapter {j['chapter']} of the {j['pass']} side entered by the chapter-select emulation "
                     f"(after {j.get('after')}): the walk found nothing new before it")
    if w.cap_hits:
        ambig.append(f"the breadth-first search hit its node cap {w.cap_hits} times (fallback sweeps / random walks "
                     f"then decided the next choice)")
    for name, c in sorted(cov.items()):
        if name not in ("c_01", "chapter") and c["lines"] and c["shown"] < 0.7 * c["lines"]:
            ambig.append(f"{name}: {c['shown']} of {c['lines']} lines shown (rest: other versions, gated branches, "
                         f"unreachable tails)")
    ambig.append("c_01 after its first 'stop' (hospital stake-out, general's phone call) is unreachable in the "
                 "game and is not included; its DAYS01..06 pieces are placed after the Kojiro side's day n.")
    ambig.append("sys[11] is not known from the scripts; the formula above fits all 12 thresholds the scripts test.")
    ambig.append("The random branch (sys[10] % 100 < 50) is fixed to its first branch; the other branch's variant "
                 "line is not shown.")
    os.makedirs(out_dir, exist_ok=True)
    route = {
        "version": 1,
        "game": "EVE The Fatal Attraction",
        "dump": root,
        "rules": RULES,
        "ambiguities": ambig,
        "scenes": visits(merged),
        "passes": w.passes,
        "chapterJumps": w.jumps,
        "chapterTables": {"kojiro": w.chapter_tab_k, "marina": w.chapter_tab_m},
        "interludeNotes": notes,
        "stopped": {"kojiro": info["kojiro"], "marina": info["marina"]},
        "searchCapHits": w.cap_hits,
        "coverage": cov,
        "events": merged,
    }
    path = os.path.join(out_dir, "route.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(route, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return path


if __name__ == "__main__":
    sys.exit(main())
