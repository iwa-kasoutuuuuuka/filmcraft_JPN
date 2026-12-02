#!/usr/bin/env python3
"""Linearize the PS1 game *EVE The Lost One* into one play-through by executing its scripts.

The study dump (`G:/PS_EVE_LostOne解析データ`, `はじめにお読みください.txt` at its root) holds every
scenario script as a disassembly, one instruction per line (`01_シナリオ/全命令/<SCENnnn_mmmm_name>.txt`).
Unlike the NG dump, nothing there says in which order a player sees the lines, so this tool runs the
scripts: a small interpreter of the 28 opcodes (TEXT, GOTO_SCENE, FLAG_*, IF_FLAG, CHOICE, MAP_SELECT,
IMAGE, BGM_*, SE, MOVIE, BG_IMAGE, END, GOTO, DISC_CHECK, MODE, EFFECT, no-ops) plus an explorer that
plays the menus the way the knowhow (docs/knowhow/text-to-video.md 3.2) asks:

- **Exhaust new content first.** At every menu (CHOICE / MAP_SELECT) a uniform-cost search over the
  menu choices finds the cheapest sequence of choices that shows a line not shown yet. Choosing costs 1,
  a map move 5, a jump to another section of the same scene 30, a jump to another scene 1000, so the
  current section is emptied before the story moves on. The whole found sequence is committed, so
  every commit shows at least one new line and the walk always ends (no ping-pong).
- **No repeats.** A line (scene + address) already shown is executed but not written again; an
  unvoiced line of 8+ characters whose text was already shown in the same scene (the short "not yet"
  refusals that many menu branches repeat) is not written either, and does not count as new.
- **Two discs.** Disc 1 (杏子編) and Disc 2 (スネーク編) share the flags above 100; the section flags
  0..100 are kept per disc (as the save of each side). A side runs until nothing new is reachable
  (the game then asks for the other disc, or loops at its end); then the other side runs. The sync
  flags that made a stuck side move again are recorded at every switch. Disc 3 is entered from the
  end of the Snake side (DISC_CHECK + GOTO_SCENE lst11l01) and runs to END.
- **Loops without a menu** (the disc-swap hint loop, the last scene of Disc 1) are detected by
  state hashing; their unspoken hint lines are marked `meta`.

    python tools/eve_lo/lo_route.py --root "G:/PS_EVE_LostOne解析データ" \
        --out E:/filmcraft_JPN/lostone_out/route

Writes `route.json` (events in play order) and `route.md` (a summary in Japanese). `--verify` only
parses everything and checks the instruction / line counts. Standard library only; the dump is only
read and nothing of it is written into the repository.
"""

from __future__ import annotations

import argparse
import collections
import heapq
import json
import os
import re
import sys

SCEN_DIR = os.path.join("01_シナリオ", "全命令")
LIST_TSV = os.path.join("01_シナリオ", "シーン一覧.tsv")
VOICE_TSV = os.path.join("00_目録", "ボイスと台詞の対応表.tsv")
VOICE_XA_TSV = os.path.join("01_シナリオ", "参照表", "声の名前とXAの表.tsv")
BGM_TSV = os.path.join("01_シナリオ", "参照表", "BGM番号の表.tsv")
FILES_TSV = os.path.join("00_目録", "全ファイル一覧.tsv")
VOICE_DIR = os.path.join("03_音声", "ボイス")

EXPECT_INSTRS = 35858
EXPECT_TEXTS = 18603

NFLAGS = 4416
LOCAL_FLAGS = 101  # flags 0..100: the section flags, cleared at section heads
LOCAL_MASK = (1 << LOCAL_FLAGS) - 1

SYNC_FLAGS = (2100, 3000, 3002, 2102, 2103, 2104, 3004, 3005, 2106, 3007, 2108, 3100, 3101, 3102,
              3103, 3110, 3120, 3130, 3500)

SKIP_SCRIPTS = {"sna10e02", "SCEN048_0000", "SCEN048_0001"}
DISC1_START = "kyo02j01"
DISC2_START = "sna02j01"
START_PC = 0x14

COST_CHOICE = 1
COST_MAP = 5
COST_SECTION = 30
COST_SCENE = 1000

MAX_SEG_INSTRS = 20_000
MAX_SEARCH_NODES = 30_000
POTENTIAL_NODES = 400
PICK_SEARCH_NODES = 2_000
MAX_ENTRIES_KEPT = 40
EAGER = "menu"  # when a side that waits for a sync flag takes over: "menu" or "scene"
PICK_MAX_EXTRA = 60  # a branch-saving detour may cost this much more than the cheapest
MAX_COMMITS = 200_000
MAX_EVENTS = 400_000
MAX_SWITCHES = 200
DEDUP_TEXT_MIN = 8

VOICE_NAME_RE = re.compile(r"^[A-Z]{3}\d{4}$")
LINE_RE = re.compile(r"^([0-9a-f]{4})  ([0-9a-f]{2}) ([0-9a-f]{2})  (\S+)\s*(.*)$")
ITEM_RE = re.compile(r'\[(\d+)\] flag=(\S+) val=(\d+) unused=\d+ label=[0-9a-f]+ "(.*?)" '
                     r'scene="([^"]*)" offset=([0-9a-f]+)')
IMG_RE = re.compile(r'img="([^"]*)" idx=(\d+)(?:\(([^)]*)\))?')
CTRL_RE = re.compile(r'\\([a-zA-Z]) (\S+)')
SPEAKER_RE = re.compile(r"^【([^】]*)】(.*)$", re.S)
CONTROL_RE = re.compile(r"\{\\([a-zA-Z])(?: ([^}]*))?\}")


class DumpError(Exception):
    pass


# ----------------------------------------------------------------------------------------- parsing

def split_comment(rest: str) -> tuple[str, str]:
    """`args ; comment` -> (args, comment). The args are hex words and parenthesised groups."""
    i = rest.find(" ; ")
    if i < 0:
        if rest.startswith("; "):
            return "", rest[2:]
        return rest.strip(), ""
    return rest[:i].strip(), rest[i + 3:]


def parse_text_comment(c: str) -> tuple[str, list[str]]:
    """`text=XXXX "..." voice=XXXX "NAME" ...` -> (text, voices)."""
    voices: list[str] = []
    s = c.rstrip()
    while True:
        m = re.search(r' voice=[0-9a-f]+ "([^"]*)"$', s)
        if not m:
            break
        voices.insert(0, m.group(1))
        s = s[:m.start()]
    m = re.match(r'^text=[0-9a-f]+ "(.*)"$', s, re.S)
    if not m:
        raise DumpError(f"TEXT comment not understood: {c[:80]}")
    return m.group(1), voices


def parse_items(c: str) -> list[dict]:
    items = []
    for m in ITEM_RE.finditer(c):
        flag = None if m.group(2) == "none" else int(m.group(2))
        items.append({"n": int(m.group(1)), "flag": flag, "val": int(m.group(3)), "label": m.group(4),
                      "scene": m.group(5), "offset": int(m.group(6), 16)})
    return items


def parse_instr(line: str) -> dict | None:
    m = LINE_RE.match(line)
    if not m:
        return None
    addr = int(m.group(1), 16)
    op = m.group(4)
    args, c = split_comment(m.group(5))
    ins: dict = {"addr": addr, "op": op, "c": c, "nargs": int(m.group(3), 16)}
    try:
        if op == "TEXT":
            ins["text"], ins["voices"] = parse_text_comment(c)
        elif op in ("GOTO", "IF_FLAG"):
            t = re.search(r"target=([0-9a-f]+)", c)
            ins["target"] = int(t.group(1), 16) if t else int(args.split()[0], 16)
            if op == "IF_FLAG":
                f = re.search(r"flag=(\d+) value=(\d+)", c)
                if not f:
                    raise DumpError(f"IF_FLAG not understood: {line}")
                ins["flag"], ins["val"] = int(f.group(1)), int(f.group(2))
        elif op == "GOTO_SCENE":
            g = re.search(r'scene="([^"]*)" offset=([0-9a-f]+)', c)
            if not g:
                raise DumpError(f"GOTO_SCENE not understood: {line}")
            ins["scene"], ins["offset"] = g.group(1), int(g.group(2), 16)
        elif op in ("FLAG_SET", "FLAG_CLR"):
            f = re.search(r"flag=(\d+)", c)
            ins["flag"] = int(f.group(1)) if f else int(args.split()[0], 16)
        elif op in ("FLAG_SET_RANGE", "FLAG_CLR_RANGE"):
            f = re.search(r"from=(\d+) to=(\d+)", c)
            if not f:
                raise DumpError(f"range not understood: {line}")
            ins["lo"], ins["hi"] = int(f.group(1)), int(f.group(2))
        elif op in ("CHOICE", "MAP_SELECT"):
            ins["items"] = parse_items(c)
            n = re.search(r"\bn=(\d+)", c)
            if not n or int(n.group(1)) != len(ins["items"]):
                raise DumpError(f"{op} items not understood: {line[:120]}")
            if op == "MAP_SELECT":
                mm = re.search(r'map="([^"]*)"(?:\(([^)]*)\))?', c)
                ins["map"] = mm.group(1) if mm else ""
                ins["mapMember"] = (mm.group(2) or "") if mm else ""
        elif op in ("IMAGE", "BG_IMAGE"):
            ins["images"] = [{"name": a, "idx": int(b), "member": cc or ""}
                             for a, b, cc in IMG_RE.findall(c) if a]
            rest = IMG_RE.sub(" ", c)
            ins["ctrl"] = [(k, v) for k, v in CTRL_RE.findall(rest)]
            ins["params"] = [int(b) for a, b, cc in IMG_RE.findall(c) if not a]
        elif op == "BGM_LOAD":
            b = re.search(r'str="(\d+)" → (\d+)', c)
            ins["bgm"] = int(b.group(2)) if b else None
        elif op == "BGM_CTRL":
            s = c.strip()
            ins["mode"] = "play" if s.startswith("\\p") else "fade" if s.startswith("\\f") else \
                "stop" if s.startswith("\\s") else s
            ins["ctrlRaw"] = s
        elif op == "SE":
            n = re.search(r'"([^"]*)"', c)
            ins["se"] = n.group(1) if n else ""
            lp = re.search(r"\\l (\d+)", c)
            ins["loop"] = int(lp.group(1)) if lp else None
        elif op == "MOVIE":
            mv = re.search(r'movie="([^"]*)" no=(\d+) file=(\S+)', c)
            if mv:
                ins["movie"], ins["no"], ins["file"] = mv.group(1), int(mv.group(2)), mv.group(3)
            else:
                ins["movie"], ins["no"], ins["file"] = "", None, ""
        elif op == "END":
            ins["arg"] = c.strip()
    except (AttributeError, ValueError, IndexError) as e:
        raise DumpError(f"cannot parse: {line[:120]} ({e})") from e
    return ins


class Script:
    def __init__(self, stem: str, member: str, instrs: list[dict]):
        self.stem = stem  # SCEN000_0000_kyo02j01
        parts = stem.split("_", 2)
        self.name = parts[2] if len(parts) == 3 else stem
        self.short = "_".join(parts[:2])
        self.member = member  # disc1:SCEN000/SCEN000.BIN#0
        self.disc = member.split(":", 1)[0] if ":" in member else ""
        self.instrs = instrs
        self.at = {ins["addr"]: i for i, ins in enumerate(instrs)}


def read_script(path: str) -> Script:
    stem = os.path.splitext(os.path.basename(path))[0]
    member = ""
    instrs: list[dict] = []
    with open(path, encoding="utf-8-sig") as fh:
        for raw in fh:
            line = raw.rstrip("\r\n")
            if line.startswith("; ---- 文字列領域"):
                break
            if line.startswith(";"):
                m = re.search(r"元: (\S+)", line)
                if m and not member:
                    member = m.group(1)
                continue
            if not line or line.startswith("L"):
                continue
            ins = parse_instr(line)
            if ins is None:
                raise DumpError(f"{path}: line not understood: {line[:100]}")
            instrs.append(ins)
    return Script(stem, member, instrs)


def read_tsv(path: str) -> list[dict]:
    with open(path, encoding="utf-8-sig") as fh:
        rows = [r.rstrip("\r\n").split("\t") for r in fh]
    if not rows:
        return []
    head = rows[0]
    return [dict(zip(head, r)) for r in rows[1:] if any(r)]


# ----------------------------------------------------------------------------------------- the dump

class Dump:
    def __init__(self, root: str):
        self.root = root
        d = os.path.join(root, SCEN_DIR)
        if not os.path.isdir(d):
            raise DumpError(f"{d}: not found")
        self.scripts: dict[str, Script] = {}
        self.all_scripts: list[Script] = []
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".txt"):
                continue
            s = read_script(os.path.join(d, fn))
            self.all_scripts.append(s)
            if s.name in SKIP_SCRIPTS or s.short in SKIP_SCRIPTS:
                continue
            self.scripts[s.name] = s
        self.scene_info = {}
        p = os.path.join(root, LIST_TSV)
        if os.path.exists(p):
            for r in read_tsv(p):
                self.scene_info[r.get("シーン名", "")] = r
        self.voice_rows: dict[tuple[str, int], list[dict]] = collections.defaultdict(list)
        p = os.path.join(root, VOICE_TSV)
        if os.path.exists(p):
            for r in read_tsv(p):
                try:
                    key = (r["場面"], int(r["番地"], 16))
                except (KeyError, ValueError):
                    continue
                self.voice_rows[key].append(r)
        self.voice_xa: dict[str, dict] = {}
        p = os.path.join(root, VOICE_XA_TSV)
        if os.path.exists(p):
            for r in read_tsv(p):
                self.voice_xa.setdefault(r.get("声の名前", ""), r)
        self.wavs: dict[str, str] = {}
        vd = os.path.join(root, VOICE_DIR)
        for dp, dns, fns in os.walk(vd):
            dns.sort()
            for fn in sorted(fns):
                if fn.lower().endswith(".wav"):
                    self.wavs.setdefault(os.path.splitext(fn)[0].upper(), os.path.join(dp, fn))
        self.bgm: dict[int, list[str]] = {}
        p = os.path.join(root, BGM_TSV)
        if os.path.exists(p):
            for r in read_tsv(p):
                vals = list(r.values())
                try:
                    self.bgm[int(vals[0])] = [vals[1], vals[2]]
                except (ValueError, IndexError):
                    pass
        self.movies: dict[str, str] = {}
        p = os.path.join(root, FILES_TSV)
        if os.path.exists(p):
            for r in read_tsv(p):
                out = r.get("変換後パス", "")
                if not out.lower().endswith(".mp4"):
                    continue
                for src in r.get("元ファイル名", "").split(";"):
                    src = src.strip()
                    if src:
                        self.movies.setdefault(src.upper(), os.path.join(root, out))

    def voices_of(self, script: Script, ins: dict) -> list[dict]:
        rows = self.voice_rows.get((script.stem, ins["addr"]), [])
        out = []
        for k, name in enumerate(ins.get("voices", [])):
            v: dict = {"name": name}
            if not VOICE_NAME_RE.match(name):
                v["sfx"] = True
                out.append(v)
                continue
            row = next((r for r in rows if r.get("声の名前") == name
                        and r.get("台詞内の何番目の声", "").startswith(f"{k + 1}/")), None)
            row = row or next((r for r in rows if r.get("声の名前") == name), None)
            wavname = row.get("ボイス担当の WAV 名", "") if row else ""
            if not wavname:
                x = self.voice_xa.get(name)
                wavname = x.get("ボイス担当の WAV 名", "") if x else ""
            if wavname:
                v["wavName"] = wavname
                v["wav"] = self.wavs.get(wavname.upper(), "")
                if row:
                    v["xa"] = row.get("元ファイル名", "")
                    v["channel"] = row.get("チャンネル", "")
            out.append(v)
        return out

    def movie_path(self, script: Script, file: str) -> str:
        return self.movies.get(f"{script.disc}:{file}".upper(), "")


# ----------------------------------------------------------------------------------------- text

def clean_text(raw: str) -> dict:
    """Split speaker, controls and the shown text of a TEXT string."""
    m = SPEAKER_RE.match(raw)
    speaker, body = (m.group(1), m.group(2)) if m else (None, raw)
    wait = 0
    for k, v in CONTROL_RE.findall(body):
        if k == "t":
            try:
                wait += max(0, min(int(v), 6000))
            except ValueError:
                pass
    parts = []
    for seg in body.split("{\\s}"):
        out = []
        for piece in re.split(r"\{\\n\}", seg):
            piece = CONTROL_RE.sub("", piece)
            if out and out[-1] and piece and out[-1][-1] not in "。、！？…」』）―!?～ー" and \
                    piece[0] not in "…」』）―":
                out.append("　")
            out.append(piece)
        parts.append("".join(out).strip())
    text = "".join(parts)
    # a line of the dump's 18,603: anything besides the controls (an ideographic space with a
    # sound or a voice counts; a pure wait `{\t 60}{\m}` does not)
    content = speaker is not None or bool(CONTROL_RE.sub("", body))
    return {"speaker": speaker, "text": text, "parts": parts, "wait": wait, "content": content}


# ----------------------------------------------------------------------------------------- machine

class Seg:
    """The result of running from a node (with a choice) to the next node."""
    __slots__ = ("events", "end", "kind", "cross", "loop_from")

    def __init__(self):
        self.events: list[tuple] = []  # ("ins", script_name, index) and ("choice", ...)
        self.end: tuple | None = None  # (scene, index, flags) of the next node
        self.kind = "menu"  # menu | end | loop | dead
        self.cross: list[tuple[str, str, int]] = []  # (kind, scene, offset) of every scene jump
        self.loop_from = -1


class Machine:
    def __init__(self, dump: Dump):
        self.dump = dump
        self.scripts = dump.scripts

    def options(self, scene: str, idx: int, flags: int) -> list[dict]:
        ins = self.scripts[scene].instrs[idx]
        out = []
        for it in ins.get("items", []):
            if it["flag"] is not None and it["flag"] < NFLAGS:
                if ((flags >> it["flag"]) & 1) != (1 if it["val"] else 0):
                    continue
            out.append(it)
        return out

    def run(self, scene: str, idx: int, flags: int, choice: dict | None) -> Seg:
        seg = Seg()
        if choice is not None:
            ins = self.scripts[scene].instrs[idx]
            seg.events.append(("choice", scene, idx, choice["label"], ins["op"], choice["scene"], choice["offset"]))
            dest = choice["scene"]
            kind = "map" if ins["op"] == "MAP_SELECT" else "choice"
            if dest not in self.scripts:
                seg.kind = "dead"
                return seg
            s2 = self.scripts[dest]
            j = s2.at.get(choice["offset"])
            if j is None:
                seg.kind = "dead"
                return seg
            if dest != scene:
                seg.cross.append(("scene", dest, choice["offset"]))
            elif kind == "map":
                seg.cross.append(("map", dest, choice["offset"]))
            else:
                # a choice that re-enters its own scene at a section head
                if s2.instrs[j]["op"] in ("FLAG_CLR_RANGE", "FLAG_SET_RANGE"):
                    seg.cross.append(("section", dest, choice["offset"]))
            scene, idx = dest, j
        seen: dict[tuple[str, int, int], int] = {}
        for _ in range(MAX_SEG_INSTRS):
            sc = self.scripts.get(scene)
            if sc is None or idx < 0 or idx >= len(sc.instrs):
                seg.kind = "dead"
                seg.end = (scene, idx, flags)
                return seg
            ins = sc.instrs[idx]
            op = ins["op"]
            key = (scene, idx, flags)
            if key in seen:
                seg.kind = "loop"
                seg.loop_from = seen[key]
                seg.end = key
                return seg
            seen[key] = len(seg.events)
            if op in ("CHOICE", "MAP_SELECT"):
                seg.end = (scene, idx, flags)
                seg.kind = "menu"
                return seg
            seg.events.append(("ins", scene, idx))
            nxt = idx + 1
            if op == "GOTO":
                j = sc.at.get(ins["target"])
                if j is None:
                    seg.kind = "dead"
                    seg.end = (scene, idx, flags)
                    return seg
                nxt = j
            elif op == "IF_FLAG":
                f = ins["flag"]
                cur = (flags >> f) & 1 if 0 <= f < NFLAGS else 0
                if cur != ins["val"]:
                    j = sc.at.get(ins["target"])
                    if j is None:
                        seg.kind = "dead"
                        seg.end = (scene, idx, flags)
                        return seg
                    nxt = j
            elif op == "FLAG_SET":
                if 0 <= ins["flag"] < NFLAGS:
                    flags |= 1 << ins["flag"]
            elif op == "FLAG_CLR":
                if 0 <= ins["flag"] < NFLAGS:
                    flags &= ~(1 << ins["flag"])
            elif op in ("FLAG_SET_RANGE", "FLAG_CLR_RANGE"):
                lo, hi = max(0, ins["lo"]), min(NFLAGS - 1, ins["hi"])
                if lo <= hi:
                    mask = ((1 << (hi - lo + 1)) - 1) << lo
                    flags = flags | mask if op == "FLAG_SET_RANGE" else flags & ~mask
            elif op == "GOTO_SCENE":
                dest = ins["scene"]
                s2 = self.scripts.get(dest)
                j = s2.at.get(ins["offset"]) if s2 else None
                if j is None:
                    seg.kind = "dead"
                    seg.end = (scene, idx, flags)
                    return seg
                if dest != scene:
                    kind = "scene"
                elif s2.instrs[j]["op"] in ("FLAG_CLR_RANGE", "FLAG_SET_RANGE"):
                    kind = "section"  # a section head: the section flags are cleared there
                else:
                    kind = "jump"
                seg.cross.append((kind, dest, ins["offset"]))
                scene, nxt = dest, j
            elif op == "END":
                seg.kind = "end"
                seg.end = (scene, idx, flags)
                return seg
            idx = nxt
        seg.kind = "loop"
        seg.end = (scene, idx, flags)
        return seg


def seg_cost(seg: Seg, choice_op: str | None) -> int:
    c = COST_CHOICE if choice_op else 0
    for kind, _, off in seg.cross:
        c += COST_SCENE if kind == "scene" else COST_SECTION if kind == "section" else \
            COST_MAP if kind == "map" else 0
        if kind == "scene":
            # of two ways into the next scene, take the one nearer its head: a later entry point
            # (kyo04j01 "タワー" -> kyo04j02 L026a) skips what the head shows
            c += max(0, off) // 16
    return c


def seg_keys(m: Machine, seg: Seg) -> set:
    """(scene, addr) of every TEXT a segment runs."""
    return {(ev[1], m.scripts[ev[1]].instrs[ev[2]]["addr"]) for ev in seg.events
            if ev[0] == "ins" and m.scripts[ev[1]].instrs[ev[2]]["op"] == "TEXT"}


# ----------------------------------------------------------------------------------------- explorer

class Explorer:
    def __init__(self, dump: Dump):
        self.dump = dump
        self.m = Machine(dump)
        self.emitted: set[tuple[str, int]] = set()  # (scene, addr) of shown lines
        self.emitted_texts: set[tuple[str, str | None, str]] = set()
        self.emitted_movies: set[tuple[str, int]] = set()
        self.events: list[dict] = []
        self.guesses: list[str] = []
        self.suppressed = collections.Counter()
        self.text_cache: dict[tuple[str, int], dict] = {}
        self.img_state: dict = {"images": [], "bg": [], "bgm": None, "bgmPlaying": False}
        self.pending: list[dict] = []
        self.flag_reads: set[int] = set()  # sync flags read by the last search
        self.entries: dict[str, list[tuple]] = {}  # first menus after entering a scene / section

    # -- what counts as new
    def text_of(self, scene: str, idx: int) -> dict:
        key = (scene, idx)
        t = self.text_cache.get(key)
        if t is None:
            ins = self.m.scripts[scene].instrs[idx]
            t = clean_text(ins["text"])
            t["voiced"] = any(VOICE_NAME_RE.match(v) for v in ins.get("voices", []))
            self.text_cache[key] = t
        return t

    def is_new(self, scene: str, idx: int) -> bool:
        ins = self.m.scripts[scene].instrs[idx]
        if (scene, ins["addr"]) in self.emitted:
            return False
        t = self.text_of(scene, idx)
        if not t["content"]:
            return False  # a pure wait
        if not t["voiced"] and len(t["text"]) >= DEDUP_TEXT_MIN and \
                (scene, t["speaker"], t["text"]) in self.emitted_texts:
            return False
        return True

    def seg_has_new(self, seg: Seg) -> bool:
        for ev in seg.events:
            if ev[0] == "ins":
                ins = self.m.scripts[ev[1]].instrs[ev[2]]
                if ins["op"] == "TEXT" and self.is_new(ev[1], ev[2]):
                    return True
        return False

    # -- search
    def search(self, node: tuple, stalled: bool, only: dict | None = None,
               cap: int = MAX_SEARCH_NODES, want: set | None = None) -> tuple[list, str]:
        """Cheapest choice sequence from `node` that shows a new line. Returns (path, why) where path is
        a list of (node, choice-or-None); [] when nothing new is reachable. `only`: the first choice."""
        scene, idx, flags = node
        self.flag_reads = set()
        start_choices = [None] if stalled else [only] if only is not None else \
            self.m.options(scene, idx, flags)
        heap: list = []
        seq = 0
        best_scene_change = None
        visited: set = set()
        for ch in start_choices:
            heapq.heappush(heap, (0, seq, 0, node, ch, ()))
            seq += 1
        nodes = 0
        while heap and nodes < cap:
            cost, _, goal, nd, ch, path = heapq.heappop(heap)
            if goal:
                return list(path), "new"
            vkey = (nd, None if ch is None else (ch["scene"], ch["offset"], ch["label"]))
            if vkey in visited:
                continue
            visited.add(vkey)
            nodes += 1
            seg = self.m.run(nd[0], nd[1], nd[2], ch)
            for ev in seg.events:
                if ev[0] == "ins":
                    ins = self.m.scripts[ev[1]].instrs[ev[2]]
                    if ins["op"] == "IF_FLAG" and ins["flag"] in SYNC_FLAGS:
                        self.flag_reads.add(ins["flag"])
            newpath = path + ((nd, ch),)
            # the step's own cost counts before it is taken as the goal (a jump to another scene
            # that shows something new is dearer than a choice here that does)
            c2 = cost + seg_cost(seg, "x" if ch is not None else None)
            if (self.seg_has_new(seg) if want is None else bool(seg_keys(self.m, seg) & want)):
                heapq.heappush(heap, (c2, seq, 1, None, None, newpath))
                seq += 1
                continue
            if seg.kind != "menu" or seg.end is None:
                continue
            if best_scene_change is None and seg.end[0] != scene:
                best_scene_change = list(newpath)
            for it in self.m.scripts[seg.end[0]].instrs[seg.end[1]].get("items", []):
                if it["flag"] in SYNC_FLAGS:
                    self.flag_reads.add(it["flag"])
            for ch2 in self.m.options(*seg.end):
                heapq.heappush(heap, (c2, seq, 0, seg.end, ch2, newpath))
                seq += 1
        while heap:  # the node cap was hit with a goal already found
            cost, _, goal, nd, ch, path = heapq.heappop(heap)
            if goal:
                return list(path), "new"
        if best_scene_change is not None:
            return best_scene_change, "advance"
        return [], ("cap" if nodes >= cap else "exhausted")

    def new_keys(self, seg: Seg) -> set:
        out = set()
        for ev in seg.events:
            if ev[0] == "ins":
                ins = self.m.scripts[ev[1]].instrs[ev[2]]
                if ins["op"] == "TEXT" and self.is_new(ev[1], ev[2]):
                    out.add((ev[1], ins["addr"]))
        return out

    def potential(self, node: tuple, cap: int | None = None) -> set:
        """New lines reachable from a menu without leaving its scene section (an over-estimate: all
        futures together). Used to see which choice would close a branch."""
        if node is None:
            return set()
        cap = cap or POTENTIAL_NODES
        scene = node[0]
        out: set = set()
        seen = {node}
        queue = collections.deque([node])
        n = 0
        while queue and n < cap:
            nd = queue.popleft()
            for ch in self.m.options(*nd):
                n += 1
                seg = self.m.run(nd[0], nd[1], nd[2], ch)
                out |= self.new_keys(seg)
                if seg.kind != "menu" or seg.end is None or seg.end[0] != scene or \
                        any(c[0] != "map" for c in seg.cross):
                    continue
                if seg.end not in seen:
                    seen.add(seg.end)
                    queue.append(seg.end)
        return out

    def reachable_lines(self, node: tuple, cap: int = 60_000) -> set:
        """Every line (scene, addr) some choices from `node` reach without leaving its scene; for
        explaining what the route did not show."""
        scene = node[0]
        out: set = set()
        seen = {node}
        queue = collections.deque([node])
        n = 0
        while queue and n < cap:
            nd = queue.popleft()
            for ch in self.m.options(*nd):
                n += 1
                seg = self.m.run(nd[0], nd[1], nd[2], ch)
                out |= seg_keys(self.m, seg)
                if seg.kind == "menu" and seg.end is not None and seg.end[0] == scene and seg.end not in seen:
                    seen.add(seg.end)
                    queue.append(seg.end)
        return out

    def path_cost_and_end(self, path: list) -> tuple[int, set, tuple | None, bool]:
        cost, keys, end, left = 0, set(), None, False
        for nd, ch in path:
            seg = self.m.run(nd[0], nd[1], nd[2], ch)
            cost += seg_cost(seg, "x" if ch is not None else None)
            keys |= self.new_keys(seg)
            end = seg.end if seg.kind == "menu" else None
            left = left or any(c[0] not in ("map", "jump") for c in seg.cross)
        return cost, keys, end, left

    def pick_root(self, node: tuple, path: list) -> list:
        """Of the first new things each choice at this menu leads to, take the one that closes the
        fewest other branches: a later answer of a topic can depend on not having asked another
        one first (sna04j04: listening to the quarrel before looking and thinking). The loss of a
        candidate is what the menu could still show (all futures together) minus what is shown on
        the way and stays reachable after it; the cheapest wins a tie."""
        if not path or path[0][1] is None:
            return path
        opts = self.m.options(*node)
        if len(opts) < 2:
            return path
        before = self.potential(node)
        if not before:
            return path
        base_cost = self.path_cost_and_end(path)[0]
        best, best_key = path, None
        for ch in opts:
            if path[0][1] is ch:
                cand = path
            else:
                cand, _ = self.search(node, False, only=ch, cap=PICK_SEARCH_NODES)
                if not cand:
                    continue
            cost, keys, end, left = self.path_cost_and_end(cand)
            after = set() if left else self.potential(end)
            loss = len(before - keys - after)
            key = (loss, cost, 0 if cand is path else 1)
            if best_key is None or key < best_key:
                best, best_key = cand, key
        if best is not path and best_key is not None and best_key[1] > base_cost + PICK_MAX_EXTRA:
            return path
        return best

    # -- committing
    def ctx(self, scene: str, disc_side: str) -> dict:
        info = self.dump.scene_info.get(scene, {})
        return {"scene": scene, "scen": self.m.scripts[scene].stem, "side": disc_side,
                "disc": self.m.scripts[scene].disc, "protagonist": info.get("主人公（推定）", ""),
                "day": info.get("日（推定）", "")}

    def emit(self, ev: dict) -> None:
        if len(self.events) < MAX_EVENTS:
            ev["seq"] = len(self.events)
            self.events.append(ev)

    def flush_pending(self) -> None:
        for p in self.pending:
            self.emit(p)
        self.pending.clear()

    def drop_pending(self) -> None:
        # keep only the state changes (pictures, music); a sound or wait that belonged to a
        # suppressed line goes with it
        keep = [p for p in self.pending if p["type"] in ("image", "bgImage", "bgm")]
        self.pending = keep

    def commit(self, seg: Seg, side: str) -> None:
        meta_from = seg.loop_from if seg.kind == "loop" else None
        for k, ev in enumerate(seg.events):
            if ev[0] == "choice":
                _, scene, idx, label, op, dest, off = ev
                sc = self.m.scripts[scene]
                self.emit({"type": "choice", **self.ctx(scene, side), "addr": f"{sc.instrs[idx]['addr']:04x}",
                           "label": label, "menu": "map" if op == "MAP_SELECT" else "choice"})
                if dest != scene and dest in self.m.scripts:
                    self.emit({"type": "scene", **self.ctx(dest, side), "from": scene, "addr": f"{off:04x}"})
                continue
            _, scene, idx = ev
            sc = self.m.scripts[scene]
            ins = sc.instrs[idx]
            op = ins["op"]
            base = {**self.ctx(scene, side), "addr": f"{ins['addr']:04x}"}
            if op == "TEXT":
                t = self.text_of(scene, idx)
                if not t["content"]:
                    if t["wait"]:
                        self.pending.append({"type": "wait", **base, "frames": t["wait"]})
                    continue
                if not self.is_new(scene, idx):
                    self.suppressed["repeat" if (scene, ins["addr"]) in self.emitted else "sameText"] += 1
                    self.drop_pending()
                    continue
                self.flush_pending()
                self.emitted.add((scene, ins["addr"]))
                self.emitted_texts.add((scene, t["speaker"], t["text"]))
                voices = self.dump.voices_of(sc, ins)
                line = {"type": "line", **base, "speaker": t["speaker"], "text": t["text"],
                        "raw": ins["text"], "voices": voices,
                        "images": list(self.img_state["images"]), "bgImage": list(self.img_state["bg"]),
                        "bgm": self.img_state["bgm"] if self.img_state["bgmPlaying"] else None}
                if len(t["parts"]) > 1:
                    line["parts"] = t["parts"]
                if t["wait"]:
                    line["waitFrames"] = t["wait"]
                if meta_from is not None and k >= meta_from and t["speaker"] is None:
                    line["meta"] = True
                self.emit(line)
            elif op in ("IMAGE", "BG_IMAGE"):
                imgs = [{"name": i["name"], "idx": i["idx"], "member": i["member"]} for i in ins["images"]]
                if op == "IMAGE":
                    if imgs:
                        self.img_state["images"] = imgs
                    elif any(k2 == "c" for k2, _ in ins["ctrl"]):
                        self.img_state["images"] = []
                else:
                    self.img_state["bg"] = imgs
                self.pending.append({"type": "image" if op == "IMAGE" else "bgImage", **base, "images": imgs,
                                     "ctrl": [f"\\{a} {b}" for a, b in ins["ctrl"]]})
            elif op == "BGM_LOAD":
                n = ins.get("bgm")
                self.img_state["bgm"] = {"no": n, "names": self.dump.bgm.get(n, [])} if n is not None else None
                self.img_state["bgmPlaying"] = False
                self.pending.append({"type": "bgm", **base, "action": "load", "no": n,
                                     "names": self.dump.bgm.get(n, []) if n is not None else []})
            elif op == "BGM_CTRL":
                mode = ins.get("mode")
                self.img_state["bgmPlaying"] = mode == "play"
                b = self.img_state["bgm"] or {}
                self.pending.append({"type": "bgm", **base, "action": mode, "no": b.get("no"),
                                     "names": b.get("names", []), "ctrl": ins.get("ctrlRaw", "")})
            elif op == "SE":
                if ins.get("se"):
                    self.pending.append({"type": "se", **base, "name": ins["se"], "loop": ins.get("loop")})
            elif op == "MOVIE":
                key = (scene, ins["addr"])
                if key in self.emitted_movies:
                    continue
                self.emitted_movies.add(key)
                self.flush_pending()
                self.emit({"type": "movie", **base, "name": ins.get("movie", ""), "no": ins.get("no"),
                           "file": ins.get("file", ""), "mp4": self.dump.movie_path(sc, ins.get("file", ""))})
            elif op == "GOTO_SCENE":
                if ins["scene"] != scene:
                    self.flush_pending()
                    self.emit({"type": "scene", **self.ctx(ins["scene"], side), "from": scene,
                               "addr": f"{ins['offset']:04x}"})
            elif op == "DISC_CHECK":
                self.flush_pending()
                self.emit({"type": "disc", **base, "check": ins["c"].strip()})
            elif op == "END":
                self.flush_pending()
                self.emit({"type": "end", **base, "arg": ins.get("arg", "")})
            elif op == "EFFECT":
                self.pending.append({"type": "effect", **base, "arg": ins["c"].strip()})


# ----------------------------------------------------------------------------------------- driver

SHARED_FLAGS = tuple(SYNC_FLAGS) + (4414, 4415)
SHARED_MASK = sum(1 << f for f in SHARED_FLAGS)


class Side:
    """One disc's play: its own flags (its save) except the shared sync flags, its position, and
    the picture / music on its screen."""

    def __init__(self, name: str, scene: str, idx: int):
        self.name = name
        self.node: tuple = (scene, idx)
        self.stalled = True  # the start is "run from here", not a menu
        self.flags = 0
        self.done = False
        self.reason = ""
        self.waiting: set[int] = set()  # sync flags its last failed search read
        self.screen: dict = {"images": [], "bg": [], "bgm": None, "bgmPlaying": False}


def scene_sync_reads(m: Machine, scene: str) -> set[int]:
    """The sync flags a scene tests (IF_FLAG and menu item conditions)."""
    out: set[int] = set()
    s = m.scripts.get(scene)
    for ins in (s.instrs if s else []):
        if ins["op"] == "IF_FLAG" and ins["flag"] in SYNC_FLAGS:
            out.add(ins["flag"])
        for it in ins.get("items", []):
            if it["flag"] in SYNC_FLAGS:
                out.add(it["flag"])
    return out


def play(dump: Dump, log=None) -> dict:
    """Run both discs, switching when one side cannot go on (or, at the next change of scene, when
    the side waiting for a flag can go on), then Disc 3."""
    ex = Explorer(dump)
    m = ex.m
    s1 = m.scripts.get(DISC1_START)
    s2 = m.scripts.get(DISC2_START)
    if s1 is None or s2 is None:
        raise DumpError("start scripts missing")
    sides = {"kyoko": Side("kyoko", DISC1_START, s1.at.get(START_PC, 0)),
             "snake": Side("snake", DISC2_START, s2.at.get(START_PC, 0))}
    shared = 0
    cur = "kyoko"
    switches: list[dict] = []
    commits = 0
    disc3 = False
    stuck_in_row = 0
    shared_at_switch = 0
    deferred: set[int] = set()
    side_reads: dict[str, set[int]] = {"kyoko": set(), "snake": set()}
    for name in m.scripts:
        key = "kyoko" if name.startswith("kyo") else "snake" if name.startswith("sna") else None
        if key:
            side_reads[key] |= scene_sync_reads(m, name)
    while commits < MAX_COMMITS and len(switches) < MAX_SWITCHES:
        side = sides[cur]
        other = sides["snake" if cur == "kyoko" else "kyoko"]
        flags = (side.flags & ~SHARED_MASK) | shared
        node = side.node
        ex.img_state = side.screen
        ex.pending = []
        start_events = len(ex.events)
        eager = pre_switch = False
        while commits < MAX_COMMITS and not eager:
            path, why = ex.search((node[0], node[1], flags), side.stalled)
            if side.stalled and len(path) > 1:
                # run up to the first menu only, so the choice there is weighed by pick_root
                path = path[:1]
            elif path and not side.stalled:
                path = ex.pick_root((node[0], node[1], flags), path)
            if not path:
                side.reason = why
                side.waiting = set(ex.flag_reads)
                break
            side.waiting = set()
            # about to set a sync flag the other side tests while that side still has something new
            # to show: play the other side first, since its content can depend on the flag being
            # still unset (sna04j03 searches the computer before kyo04j03 sets 2102; kyo04j04 shows
            # the quarrel before sna04j03 sets 3005)
            if not disc3 and not other.done:
                end_flags = path[-1][0][2]
                last = m.run(path[-1][0][0], path[-1][0][1], end_flags, path[-1][1])
                if last.end is not None:
                    end_flags = last.end[2]
                newly = {f for f in SYNC_FLAGS if (end_flags >> f) & 1 and not (flags >> f) & 1}
                hit = (newly & side_reads[other.name]) - deferred
                if hit:
                    o_flags = (other.flags & ~SHARED_MASK) | (flags & SHARED_MASK)
                    o_path, _ = ex.search((other.node[0], other.node[1], o_flags), other.stalled)
                    deferred |= hit
                    if o_path:
                        side.reason = f"the other side first (before {sorted(hit)})"
                        side.waiting = set()
                        eager = pre_switch = True
                        break
            for nd, ch in path:
                seg = m.run(nd[0], nd[1], nd[2], ch)
                ex.commit(seg, "disc3" if disc3 else cur)
                commits += 1
                if seg.end is None:
                    side.done, side.reason = True, seg.kind
                    break
                flags = seg.end[2]
                node = (seg.end[0], seg.end[1])
                side.stalled = seg.kind == "loop"
                if seg.kind in ("end", "dead"):
                    side.done, side.reason = True, seg.kind
                    break
                if node[0].startswith("lst"):
                    disc3 = True
                if seg.kind == "menu" and any(c[0] in ("scene", "section") for c in seg.cross):
                    lst = ex.entries.setdefault(seg.end[0], [])
                    if len(lst) < MAX_ENTRIES_KEPT:
                        lst.append(seg.end)
                # the other side waits for a flag this side has just set: go there at the next menu
                # (or change of scene with --eager scene), as a player swapping discs would; the
                # waiting side then also shows what it shows before the next flag (kyo04j04 with
                # 3004 set but not yet 3005)
                if not disc3 and other.waiting and seg.kind == "menu" and \
                        (EAGER == "menu" or any(c[0] == "scene" for c in seg.cross)) and \
                        any((flags >> f) & 1 for f in other.waiting):
                    eager = True
                    side.reason = "the other side can go on"
                    break
            if side.done:
                break
        ex.flush_pending()
        side.node = node
        side.flags = flags
        shared = flags & SHARED_MASK
        if eager and not pre_switch:
            # paused while it could go on: it takes over again as soon as the other side sets a
            # sync flag that one of its own scenes tests
            prefix = node[0][:3]
            reads: set[int] = set()
            for name in m.scripts:
                if name.startswith(prefix):
                    reads |= scene_sync_reads(m, name)
            side.waiting = {f for f in reads if not (flags >> f) & 1}
        new_lines = sum(1 for e in ex.events[start_events:] if e["type"] == "line")
        if log:
            log(f"[{cur}] {new_lines} lines, stop at {node[0]}@{m.scripts[node[0]].instrs[node[1]]['addr']:04x} "
                f"({side.reason}{', loop' if side.stalled else ''}; waits for {sorted(side.waiting)})")
        if side.done:
            break
        stuck_in_row = stuck_in_row + 1 if new_lines == 0 else 0
        if stuck_in_row >= 2:
            ex.guesses.append(f"両方の編が進めなくなった所で止めた: 杏子編 {sides['kyoko'].node[0]}、"
                              f"スネーク編 {sides['snake'].node[0]}")
            break
        if other.done:
            break
        set_now = [f for f in SYNC_FLAGS if (shared >> f) & 1 and not (shared_at_switch >> f) & 1]
        switches.append({"from": cur, "to": other.name, "at": node[0],
                         "addr": f"{m.scripts[node[0]].instrs[node[1]]['addr']:04x}",
                         "linesBefore": sum(1 for e in ex.events if e["type"] == "line"),
                         "syncFlagsSetSinceLastSwitch": set_now, "waitsFor": sorted(side.waiting),
                         "eager": eager, "loop": side.stalled, "linesInRun": new_lines,
                         "reason": side.reason})
        ex.emit({"type": "switch", "from": cur, "to": other.name, "scene": node[0], "syncFlags": set_now,
                 "waitsFor": sorted(side.waiting)})
        shared_at_switch = shared
        cur = other.name
    return {"explorer": ex, "switches": switches, "sides": sides, "commits": commits}


def static_reachable(dump: Dump) -> set[tuple[str, int]]:
    """(scene, addr) of every instruction reachable when every condition may go either way, from
    the start of every script and every place another script (or a menu) enters it."""
    entries: list[tuple[str, int]] = []
    for s in dump.scripts.values():
        entries.append((s.name, START_PC))
        for ins in s.instrs:
            if ins["op"] == "GOTO_SCENE":
                entries.append((ins["scene"], ins["offset"]))
            for it in ins.get("items", []):
                entries.append((it["scene"], it["offset"]))
    seen: set[tuple[str, int]] = set()
    stack = [e for e in entries if e[0] in dump.scripts]
    while stack:
        name, addr = stack.pop()
        if (name, addr) in seen:
            continue
        s = dump.scripts.get(name)
        if s is None or addr not in s.at:
            continue
        seen.add((name, addr))
        i = s.at[addr]
        ins = s.instrs[i]
        op = ins["op"]
        nxt = s.instrs[i + 1]["addr"] if i + 1 < len(s.instrs) else None
        if op == "GOTO":
            stack.append((name, ins["target"]))
        elif op == "IF_FLAG":
            stack.append((name, ins["target"]))
            if nxt is not None:
                stack.append((name, nxt))
        elif op in ("CHOICE", "MAP_SELECT", "END"):
            pass
        elif op == "GOTO_SCENE":
            stack.append((ins["scene"], ins["offset"]))
        elif nxt is not None:
            stack.append((name, nxt))
    return seen



# ----------------------------------------------------------------------------------------- output

def coverage(dump: Dump, ex: Explorer) -> dict:
    total_lines = total_voiced = 0
    emitted_lines = emitted_voiced = 0
    missing_voiced = []
    per_scene = {}
    reach = static_reachable(dump)
    reach_route: dict[str, set] = {}
    for s in dump.all_scripts:
        st = per_scene.setdefault(s.name, {"scen": s.stem, "lines": 0, "voiced": 0, "shownLines": 0,
                                           "shownVoiced": 0})
        for i, ins in enumerate(s.instrs):
            if ins["op"] != "TEXT" or not clean_text(ins["text"])["content"]:
                continue
            total_lines += 1
            st["lines"] += 1
            voiced = any(VOICE_NAME_RE.match(v) for v in ins.get("voices", []))
            if voiced:
                total_voiced += 1
                st["voiced"] += 1
            if (s.name, ins["addr"]) in ex.emitted:
                emitted_lines += 1
                st["shownLines"] += 1
                if voiced:
                    emitted_voiced += 1
                    st["shownVoiced"] += 1
            elif voiced:
                if s.name in SKIP_SCRIPTS or s.short in SKIP_SCRIPTS:
                    why = "skippedScript"
                elif (s.name, ins["addr"]) not in reach:
                    why = "deadCode"
                else:
                    if s.name not in reach_route:
                        acc: set = set()
                        for nd in ex.entries.get(s.name, []):
                            acc |= ex.reachable_lines(nd, cap=20_000)
                        reach_route[s.name] = acc
                    # reachable from a state the route was in (another order of choices shows it),
                    # or not (a menu condition that never holds, or flags another order of the
                    # discs would set)
                    why = "orderVariant" if (s.name, ins["addr"]) in reach_route[s.name] else "notFromRoute"
                missing_voiced.append({"scene": s.name, "addr": f"{ins['addr']:04x}", "why": why,
                                       "voices": ins.get("voices", []), "text": clean_text(ins["text"])["text"]})
    return {"codeLines": total_lines, "voicedLines": total_voiced, "shownLines": emitted_lines,
            "shownVoiced": emitted_voiced, "missingVoiced": missing_voiced, "perScene": per_scene,
            "missingWhy": dict(collections.Counter(m["why"] for m in missing_voiced))}


def write_outputs(dump: Dump, res: dict, out_dir: str) -> dict:
    ex: Explorer = res["explorer"]
    cov = coverage(dump, ex)
    lines = [e for e in ex.events if e["type"] == "line"]
    voiced = [e for e in lines if any("wav" in v for v in e["voices"])]
    meta = [e for e in lines if e.get("meta")]
    scene_order = []
    for e in ex.events:
        if e["type"] in ("line", "movie") and (not scene_order or scene_order[-1][0] != e["scene"]):
            scene_order.append([e["scene"], e["side"], 0])
        if e["type"] == "line" and scene_order:
            scene_order[-1][2] += 1
    stats = {"events": len(ex.events), "lines": len(lines), "voicedLines": len(voiced), "metaLines": len(meta),
             "movies": sum(1 for e in ex.events if e["type"] == "movie"),
             "choices": sum(1 for e in ex.events if e["type"] == "choice"),
             "suppressed": dict(ex.suppressed), "commits": res["commits"],
             "codeLines": cov["codeLines"], "codeVoiced": cov["voicedLines"],
             "shownLines": cov["shownLines"], "shownVoiced": cov["shownVoiced"],
             "missingVoicedWhy": cov["missingWhy"],
             "estimatedSeconds": round(len(lines) * 2.65, 1)}
    doc = {"version": 1, "game": "EVE The Lost One", "source": dump.root, "stats": stats,
           "switches": res["switches"], "sceneOrder": scene_order, "guesses": ex.guesses,
           "missingVoiced": cov["missingVoiced"], "events": ex.events}
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "route.json"), "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=0)
    write_md(os.path.join(out_dir, "route.md"), doc, cov)
    return stats


def write_md(path: str, doc: dict, cov: dict) -> None:
    st = doc["stats"]
    side_ja = {"kyoko": "杏子編", "snake": "スネーク編", "disc3": "Disc 3"}
    o = ["# EVE The Lost One 再生順(route.json の要約)", "",
         "`tools/eve_lo/lo_route.py` がスクリプトを実行して作った 1 本道。", "",
         "## 数", "",
         f"- 書き出した台詞 {st['lines']:,} 行(コードの台詞 {st['codeLines']:,} 行のうち {st['shownLines']:,} 行 = "
         f"{100 * st['shownLines'] / max(1, st['codeLines']):.1f}%)",
         f"- 声付き {st['voicedLines']:,} 行(コードの声付き {st['codeVoiced']:,} 行のうち {st['shownVoiced']:,} 行 = "
         f"{100 * st['shownVoiced'] / max(1, st['codeVoiced']):.1f}%)",
         f"- ムービー {st['movies']} 回、選んだ選択肢 {st['choices']:,} 回、メタ行(ディスク入れ替えのヒント){st['metaLines']} 行",
         f"- 書かなかった繰り返し: 同じ番地 {st['suppressed'].get('repeat', 0):,}、同じ場面の同じ文 "
         f"{st['suppressed'].get('sameText', 0):,}",
         f"- 1 行 2.65 秒で概算 {st['estimatedSeconds'] / 3600:.1f} 時間", "",
         "## ディスクの入れ替え(実際の順)", "",
         "入れ替えの理由: 「詰まり」= 新しい台詞に届かない(相手の編のフラグ待ち)、「相手が進める」= 相手が待っていたフラグを"
         "立てた、「相手を先に」= 相手が調べるフラグを立てる前に、相手の編の残りを先に見せた(相手の台詞がフラグの立つ前"
         "だけに出ることがあるため)。行数 0〜数行の細かい行き来は本部の場面(kyo04j04 / sna04j03)に多い。", "",
         "| # | 編 | この編の行数 | 止まった場面 | 理由 | この編が立てた待ち合わせフラグ | 次に待つフラグ |",
         "|---|---|---|---|---|---|---|"]
    def reason_ja(r: str) -> str:
        if r.startswith("the other side first"):
            return f"相手を先に({', '.join(re.findall(r'[0-9]+', r))} を立てる前)"
        return {"exhausted": "詰まり", "the other side can go on": "相手が進める", "cap": "探索の上限"}.get(r, r)
    for i, s in enumerate(doc["switches"], 1):
        o.append(f"| {i} | {side_ja.get(s['from'], s['from'])} | {s.get('linesInRun', '')} | {s['at']} [{s['addr']}]"
                 f"{'(ループ)' if s.get('loop') else ''} | {reason_ja(s.get('reason', ''))} | "
                 f"{', '.join(map(str, s['syncFlagsSetSinceLastSwitch'])) or '-'} | "
                 f"{', '.join(map(str, s.get('waitsFor', []))) or '-'} |")
    o += ["", "## 場面の順(連続する同じ場面はまとめた)", "", "| # | 場面 | 編 | 台詞 |", "|---|---|---|---|"]
    for i, (sc, side, n) in enumerate(doc["sceneOrder"], 1):
        o.append(f"| {i} | {sc} | {side_ja.get(side, side)} | {n} |")
    o += ["", "## 場面ごとの網羅", "", "| 場面 | 台詞 | 書いた | 声付き | 書いた声付き |", "|---|---|---|---|---|"]
    for name, p in cov["perScene"].items():
        o.append(f"| {name} | {p['lines']} | {p['shownLines']} | {p['voiced']} | {p['shownVoiced']} |")
    why_ja = {"skippedScript": "通らない別版の台本(sna10e02 など)", "deadCode": "どの入口からも届かないコード",
              "orderVariant": "通った場面の状態から別の選び方なら届く(順番違いの言い回しなど)",
              "notFromRoute": "通った場面の状態からは届かない(成り立たない選択肢の条件など)"}
    o += ["", f"## 書かれなかった声付きの台詞({len(doc['missingVoiced'])} 行)", ""]
    for w, n in cov["missingWhy"].items():
        o.append(f"- {why_ja.get(w, w)}: {n} 行")
    o += ["", "場面ごと(理由別):", ""]
    by = collections.Counter((m["scene"], m["why"]) for m in doc["missingVoiced"])
    for (sc, w), n in sorted(by.items(), key=lambda kv: -kv[1]):
        o.append(f"- {sc}({why_ja.get(w, w)}): {n} 行")
    o += ["", "一覧は route.json の `missingVoiced`。"]
    o += ["", "## 推測した所・注意", ""]
    for g in doc["guesses"]:
        o.append(f"- {g}")
    o += ["- 選び方: 新しい台詞が出る一番安い選び方を探して進む(選択 1、地図 5、同じ場面の別の節 30、別の場面 1000)。"
          "同じ番地の台詞と、同じ場面で同じ文の声の無い 8 字以上の台詞は書かない。",
          "- 一つのメニューで新しい台詞に届く選び方が複数あるときは、ほかの枝を閉ざさない方を選ぶ(先に別の話題を選ぶと"
          "出なくなる返事があるため。例: sna04j04 の言い争いは「見る」「考える」より先に「聞く」)。",
          "- 順番で台詞が変わる所(先に別の場所を済ませた場合の言い回しなど)は、通った順の方だけが出る。"
          "例: kyo04j01 の地図は水族館を済ませると「タワー」(kyo04j02 L026a)、済ませないと「本部ビル」(頭から。綾乃の台詞)"
          "の片方しか出ない。",
          "- フラグは編ごとに持ち(各ディスクのセーブ)、待ち合わせの 19 個と 4414・4415 だけを両方の編で共有した。"
          "1700 は杏子編 kyo10l04 とスネーク編 sna10e11 で別の意味に使われているため、共有すると kyo10l04 の台詞が大きく欠ける。",
          "- ディスク入れ替えのヒント(kyo04j03・sna04j02 の、話者の無いループの中の文)は `meta: true`。台本にするときは外す。",
          "- kyo10l04 の最後の繰り返し(3500 を立てて同じ 2 行に戻る)は 1 回だけ書いて Disc 2 へ移った。",
          "- sna10e02(SCEN045)、SCEN048_0000/0001 は通らない別版として除いた。"]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(o) + "\n")


def verify(dump: Dump) -> tuple[int, int]:
    n_ins = sum(len(s.instrs) for s in dump.all_scripts)
    n_txt = sum(1 for s in dump.all_scripts for i in s.instrs
                if i["op"] == "TEXT" and clean_text(i["text"])["content"])
    return n_ins, n_txt


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default="G:/PS_EVE_LostOne解析データ")
    ap.add_argument("--out", default="E:/filmcraft_JPN/lostone_out/route")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("-q", "--quiet", action="store_true")
    a = ap.parse_args(argv)
    try:
        dump = Dump(a.root)
    except (DumpError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    n_ins, n_txt = verify(dump)
    print(f"scripts {len(dump.all_scripts)}, instructions {n_ins} (expect {EXPECT_INSTRS}), "
          f"TEXT {n_txt} (expect {EXPECT_TEXTS})")
    if a.verify:
        return 0 if (n_ins, n_txt) == (EXPECT_INSTRS, EXPECT_TEXTS) else 1
    log = None if a.quiet else (lambda s: print(s, flush=True))
    res = play(dump, log)
    st = write_outputs(dump, res, a.out)
    print(json.dumps(st, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
