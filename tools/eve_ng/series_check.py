#!/usr/bin/env python3
"""Cross-episode checks of the adapted *EVE new generation* series (34 scripts) against their drafts.

Each episode was adapted by a different hand, so what is wrong *between* episodes is left over: a name
written two ways, a name whose introduction was cut, a flashback whose original scene is gone, a speaker called
"man" in the first lines and by name later. This tool finds what a machine can find, in one pass, and
writes a report. It reads the scripts and changes nothing.

    python series_check.py [--adapted DIR] [--draft DIR] [--out DIR] [--work DIR] [--table TSV]
                           [--names JSON ...] [--episodes 34] [--top 15]

Inputs (defaults are the maintainer's folders): ``<adapted>/eve_ng.epNN.fcscript.json`` and the draft
``<draft>/eve_ng.epNN.fcscript.json`` (script format: docs/script.md), the character table
(登場人物表.tsv: id, display name, full name, reading, sprite, ...) and name-reading files (``{name: kana}``
or ``{"names": {...}}``).

Outputs in ``--out`` (they hold lines of the game, so keep them outside the repository): ``report.md``,
``report.json`` and one TSV per item (UTF-8 with BOM, CRLF). ``--work`` keeps a cache of recording lengths.

Items, heaviest first in the report:

 1 basics        34 episodes present, duplicate line ids, a recorded line that differs from the draft (text,
                 speaker, kind, voiceFile), a missing recording file, ``generated`` forgotten / needless
 2 reuse         one recording on several lines (flashbacks): the original kept? only the replay kept?
 3 spelling      names written two ways (edit distance 1-2, long vowel / small kana, variant kanji),
                 split into what the recorded lines say and what only unrecorded lines say (only those can be fixed)
 4 first         where each name first appears in the adapted series against the draft; later = the
                 introducing line was cut
 5 speakers      speaker ids with their display names and first episode; the same person under two ids;
                 ``characters`` defined differently from one episode to the next
 6 readings      names on lines to be synthesized with or without a reading; digits with a counter;
                 lines and characters to be synthesized per episode
 7 budget        per episode: lines / recorded / unrecorded / directions / minutes / how much of the draft's
                 recordings is kept
 8 order         (heuristic) a character described in unrecorded narration before they appear in the scene
                 and before they have spoken in the episode

Everything read is treated as hostile (size caps; a bad file is reported and skipped; nothing raises on
bad data). Standard library only. No line of the game is in this file; names are collected from the data.
Tests: tools/eve_ng/tests/test_series_check.py (invented scripts).
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import json
import os
import re
import struct
import sys
import unicodedata
import wave

DEFAULT_ADAPTED = r"E:\filmcraft_JPN\eve_ng_out\adapted34"
DEFAULT_DRAFT = r"E:\filmcraft_JPN\eve_ng_out\series_split"
DEFAULT_OUT = r"E:\filmcraft_JPN\eve_ng_out\adapted34\series_check"
DEFAULT_WORK = r"R:\eve_ng\series_check"
DEFAULT_TABLE = r"G:\PS2_EVE_NG解析データ\00_目録\登場人物表.tsv"
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_NAMES = [r"E:\filmcraft_JPN\eve_ng_out\voices\names_ng.json",
                 os.path.join(_REPO, "tools", "eve_burst", "eve_names.json")]

MAX_FILE = 256 * 1024 * 1024
MAX_SECONDS = 3600.0
MAX_MP4_BOXES = 4096
CPS, PAUSE, MIN_LINE, SCENE_GAP, DIRECTION = 7.0, 0.35, 0.8, 0.6, 1.0

RUBY = re.compile(r"[｜|]([^《｜|]+)《([^》]*)》|([一-鿿々]+)《([^》]*)》")
RUBY_READING = re.compile(r"[｜|]?([^《｜|]*)《([^》]*)》")
HAS_KANJI = re.compile(r"[一-鿿々]")
IS_KANJI = re.compile(r"^[一-鿿々]$")
KATA = re.compile(r"[ァ-ヴー]{3,}")
LATIN = re.compile(r"[Ａ-Ｚ]{2,}|[A-Z]{2,}")
QUOTE = re.compile(r"『([^』]{1,10})』")
NOT_KANJI_BEFORE = r"(?<![一-鿿々])"
NOT_KANJI_AFTER = r"(?![一-鿿々])"
HONORIFIC = r"(?=さん|君|くん|ちゃん|様|氏|先生|博士|部長|室長|課長|長官|隊長|局長|所長|主任|刑事|警部|警視|巡査)"
PLACE = re.compile(NOT_KANJI_BEFORE + r"([一-鿿々]{2,4}(?:市|区|町|村|県|府|都|島|山|川|橋|駅|港))" + NOT_KANJI_AFTER)
ORG = re.compile(NOT_KANJI_BEFORE + r"([一-鿿々]{2,4}(?:署|局|課|室|部|所|館|社|会|団|隊|学園|大学|病院|研究所|基地|本部))"
                 + NOT_KANJI_AFTER)
PERSON = re.compile(NOT_KANJI_BEFORE + r"([一-鿿々]{2,5})" + HONORIFIC)
KATA_PERSON = re.compile(r"(?<![ァ-ヴー])([ァ-ヴー]{2,})" + HONORIFIC)
# the more specific the type, the more it is trusted to be a name
TYPE_RANK = {"table": 0, "person": 1, "place": 2, "quote": 3, "kata": 4, "latin": 5, "org": 6}
D = "0-9０-９"
COUNTED = re.compile(
    rf"(?<![{D}.．,，])(?:(?P<m>[{D}]{{1,2}})月(?P<md>[{D}]{{1,2}})日"
    rf"|(?P<a>[{D}])[～〜、・,，](?P<b>[{D}])人(?![前称])"
    rf"|(?P<n>[{D}]{{1,2}})(?P<c>人(?![前称])|日(?![中本])|時|つ))")
DIGITS = re.compile(rf"[{D}]")
SMALL = str.maketrans("ァィゥェォッャュョヮヵヶ", "アイウエオツヤユヨワカケ")
# interchangeable kanji, one pair each (a short built-in list of letters; not game text)
VARIANTS = {frozenset(p) for p in ["磐盤", "沢澤", "辺邊", "斉齋", "斎齋", "島嶋", "徳德", "広廣", "国國", "崎﨑", "髙高",
                                   "桜櫻", "竜龍", "蔵藏", "浜濱", "関關", "条條", "鉄鐵", "栄榮", "亜亞"]}


def warn(msg):
    print(msg, file=sys.stderr)


# -- reading files ----------------------------------------------------------------------------------------
def load_json(path):
    try:
        if os.path.getsize(path) > MAX_FILE:
            return None, "too large"
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f), None
    except (OSError, ValueError, UnicodeDecodeError, RecursionError) as e:
        return None, f"{type(e).__name__}: {e}"


def npath(p, base):
    if not isinstance(p, str) or not p.strip():
        return None
    full = p if os.path.isabs(p) else os.path.join(base, p)
    return os.path.normcase(os.path.normpath(full))


def plain(text):
    """Text with ruby replaced by its base characters."""
    if not isinstance(text, str):
        return ""
    return RUBY.sub(lambda m: m.group(1) if m.group(1) is not None else m.group(3), text)


def speech_text(ln):
    r = ln.get("reading")
    if isinstance(r, str) and r.strip():
        return r
    t = ln.get("text") if isinstance(ln.get("text"), str) else ""
    return RUBY_READING.sub(lambda m: m.group(2), t)


def wav_seconds(path):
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
                        ext = f.read(8)
                        if len(ext) < 8:
                            return
                        size, hdr = struct.unpack(">Q", ext)[0], 16
                    elif size == 0:
                        size = end - pos
                    if size < hdr:
                        return
                    yield kind, pos + hdr, min(pos + size, end)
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
                        scale, dur = struct.unpack(">I I", data[12:16])
                    if scale <= 0:
                        return None
                    sec = dur / scale
                    return sec if 0 < sec <= MAX_SECONDS else None
    except (OSError, struct.error):
        return None
    return None


class Media:
    """Lengths of recordings and movies, cached on disk by (path, size, mtime)."""

    def __init__(self, cache_path=None):
        self.cache_path = cache_path
        self.mem = {}
        self.disk = {}
        self.dirty = False
        if cache_path:
            d, _e = load_json(cache_path)
            if isinstance(d, dict):
                self.disk = d

    def _get(self, path, kind):
        if not path:
            return None
        key = (kind, path)
        if key in self.mem:
            return self.mem[key]
        try:
            st = os.stat(path)
        except OSError:
            self.mem[key] = None
            return None
        sig = f"{kind}|{path}|{st.st_size}|{int(st.st_mtime)}"
        if sig in self.disk:
            v = self.disk[sig]
        else:
            v = (wav_seconds if kind == "wav" else mp4_seconds)(path)
            self.disk[sig] = v
            self.dirty = True
        self.mem[key] = v
        return v

    def wav(self, path):
        return self._get(path, "wav")

    def mp4(self, path):
        return self._get(path, "mp4")

    def save(self):
        if self.cache_path and self.dirty:
            try:
                os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
                with open(self.cache_path, "w", encoding="utf-8") as f:
                    json.dump(self.disk, f)
            except OSError as e:
                warn(f"cache not saved: {e}")


# -- the series ---------------------------------------------------------------------------------------------
@dataclasses.dataclass(eq=False)
class Rec:
    ep: int
    scene: str
    si: int          # position of the scene in the route
    li: int          # position of the line in its scene
    id: str
    ln: dict
    order: int       # position in the whole series
    kind: str = "direction"   # rec | voiceonly | synth | sound | direction
    voice: str = None         # normalized recording path (rec, voiceonly)
    text: str = ""            # ruby resolved to its base characters
    speaker: str = None


@dataclasses.dataclass(eq=False)
class Episode:
    n: int
    path: str
    dir: str
    data: dict
    chars: dict
    scenes: list      # scenes in route order
    recs: list
    unrouted: int = 0


EP_RE = re.compile(r"\.ep(\d+)\.fcscript\.json$", re.IGNORECASE)


def route_scenes(data):
    scenes = data.get("scenes") if isinstance(data.get("scenes"), list) else []
    by_id = {}
    for sc in scenes:
        if isinstance(sc, dict) and isinstance(sc.get("id"), str):
            by_id.setdefault(sc["id"], sc)
    route = data.get("route")
    if isinstance(route, list) and route:
        out, seen = [], set()
        for sid in route:
            if isinstance(sid, str) and sid in by_id and sid not in seen:
                seen.add(sid)
                out.append(by_id[sid])
        return out, len(by_id) - len(out)
    return [sc for sc in scenes if isinstance(sc, dict)], 0


def load_series(folder, errors):
    """{episode number: Episode} for ``*.epNN.fcscript.json`` in the folder."""
    eps = {}
    try:
        names = sorted(os.listdir(folder))
    except OSError as e:
        errors.append(f"{folder}: {e}")
        return eps
    for name in names:
        m = EP_RE.search(name)
        if not m:
            continue
        n = int(m.group(1))
        path = os.path.join(folder, name)
        data, err = load_json(path)
        if not isinstance(data, dict):
            errors.append(f"{name}: {err or 'not an object'}")
            continue
        scenes, unrouted = route_scenes(data)
        chars = data.get("characters") if isinstance(data.get("characters"), dict) else {}
        eps[n] = Episode(n, path, folder, data, chars, scenes, [], unrouted)
    order = 0
    for n in sorted(eps):
        ep = eps[n]
        for si, sc in enumerate(ep.scenes):
            lines = sc.get("lines") if isinstance(sc.get("lines"), list) else []
            for li, ln in enumerate(lines):
                if not isinstance(ln, dict):
                    continue
                lid = ln.get("id") if isinstance(ln.get("id"), str) else f"?{n}-{si}-{li}"
                text = ln.get("text") if isinstance(ln.get("text"), str) else ""
                r = Rec(n, str(sc.get("id")), si, li, lid, ln, order, text=plain(text),
                        speaker=ln.get("speaker") if isinstance(ln.get("speaker"), str) else None)
                order += 1
                if ln.get("kind") == "direction" or not text.strip():
                    r.kind = "direction"
                elif ln.get("spoken") is False:
                    r.kind = "sound"
                elif isinstance(ln.get("voiceFile"), str) and ln["voiceFile"].strip():
                    r.kind, r.voice = "rec", npath(ln["voiceFile"], ep.dir)
                else:
                    r.kind = "synth"
                ep.recs.append(r)
    return eps


def mark_voice_only(adapted, draft_voices):
    """A direction without text whose sfx is a recording of the draft is that recording played without its text."""
    for ep in adapted.values():
        for r in ep.recs:
            if r.kind == "direction" and isinstance(r.ln.get("sfx"), str):
                key = npath(r.ln["sfx"], ep.dir)
                if key in draft_voices:
                    r.kind, r.voice = "voiceonly", key


def flat(eps):
    return [r for n in sorted(eps) for r in eps[n].recs]


def clip(s, n=40):
    s = (s or "").replace("\t", " ").replace("\r", " ").replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


def lev(a, b, limit):
    """Edit distance, or limit+1 when it exceeds ``limit``."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        low = i
        for j, cb in enumerate(b, 1):
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            cur[j] = v
            if v < low:
                low = v
        if low > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def eps_text(nums):
    """1,2,3,7 -> '1-3,7'."""
    nums = sorted(set(nums))
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return ",".join(out)


# -- context ------------------------------------------------------------------------------------------------
class Ctx:
    def __init__(self, adapted, draft, media, table, readings, expected=34, load_errors=None):
        self.adapted, self.draft, self.media = adapted, draft, media
        self.table, self.readings, self.expected = table, readings, expected
        self.load_errors = load_errors or []
        self.a_recs, self.d_recs = flat(adapted), flat(draft)
        self.a_by_id, self.d_by_id = {}, {}
        for r in self.a_recs:
            self.a_by_id.setdefault((r.ep, r.id), []).append(r)
        for r in self.d_recs:
            self.d_by_id.setdefault((r.ep, r.id), []).append(r)
        self.a_any_id = collections.defaultdict(list)
        for r in self.a_recs:
            self.a_any_id[r.id].append(r)
        self.d_order = {(r.ep, r.id): r.order for r in self.d_recs}

    def episode_of(self, r, draft=False):
        return (self.draft if draft else self.adapted)[r.ep]


def load_table(path):
    """Rows of the character table: id, name, full name, reading (and its parts), sprite, generic?"""
    rows = []
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            text = f.read(8_000_000)
    except OSError:
        return rows
    for k, line in enumerate(text.splitlines()):
        cells = line.split("\t")
        if k == 0 or len(cells) < 4 or not cells[0].strip().isdigit():
            continue
        name = cells[1].strip()
        full_raw = cells[2].strip()
        read_raw = cells[3].strip()
        full = re.split(r"[（(]", full_raw)[0].strip()
        outer = re.split(r"[（(]", read_raw)[0].strip()
        inner = re.search(r"[（(]([^）)]*)[）)]", read_raw)
        rows.append({"num": int(cells[0]), "id": f"c{int(cells[0]):03d}", "name": name, "full": full,
                     "reading": outer.replace(" ", "").replace("　", ""), "parts": outer.replace("　", " ").split(),
                     "reading_extra": inner.group(1).replace(" ", "") if inner else "",
                     "generic": "一般名詞" in read_raw, "guessed": "推定" in full_raw,
                     "sprite": cells[4].strip() if len(cells) > 4 else ""})
    return rows


def table_surfaces(table):
    """{surface: (reading or '', source)} for display names, full names and the family / given part of a full name."""
    out = {}
    for t in table:
        if t["generic"]:
            continue
        name, full, parts = t["name"], t["full"], t["parts"]
        if full and name and full != name and name in full:
            name_r = rest_r = ""
            rest = full.replace(name, "", 1).strip("・＝= ") if full.startswith(name) or full.endswith(name) else ""
            if len(parts) == 2:
                if full.endswith(name):
                    name_r, rest_r = parts[1], parts[0]
                elif full.startswith(name):
                    name_r, rest_r = parts[0], parts[1]
            if len(name) >= 2:
                out.setdefault(name, (name_r, "table"))
            out.setdefault(full, ("".join(parts), "table"))
            if len(rest) >= 2:
                out.setdefault(rest, (rest_r, "table-part"))
        else:
            if len(name) >= 2:
                out.setdefault(name, (t["reading"], "table"))
            if len(full) >= 2:
                out.setdefault(full, (t["reading_extra"], "table-guess" if t["guessed"] else "table"))
    for k in list(out):
        for part in re.split(r"[・＝=]", k):
            if len(part) >= 3 and part != k:
                out.setdefault(part, ("", "table-part"))
    return out


def load_readings(paths):
    out = {}
    for p in paths:
        d, _e = load_json(p)
        if isinstance(d, dict):
            names = d.get("names") if isinstance(d.get("names"), dict) else d
            for k, v in names.items():
                if isinstance(k, str) and isinstance(v, str) and v.strip():
                    out.setdefault(k, v.strip())
    return out


# -- 1 basics -------------------------------------------------------------------------------------------------
def same_line_fields(d, a):
    """Which of text / speaker / kind / voiceFile differ between a draft line and an adapted one."""
    diff = []
    if d.ln.get("text") != a.ln.get("text"):
        diff.append("text")
    if d.ln.get("speaker") != a.ln.get("speaker"):
        diff.append("speaker")
    if d.ln.get("kind", "dialogue") != a.ln.get("kind", "dialogue"):
        diff.append("kind")
    if d.voice != a.voice:
        diff.append("voiceFile")
    return diff


def item_basics(C):
    rows, counts = [], collections.Counter()

    def add(kind, r, detail):
        counts[kind] += 1
        rows.append([kind, r.ep if r else "", r.scene if r else "", r.id if r else "", detail])

    miss_a = [n for n in range(1, C.expected + 1) if n not in C.adapted]
    miss_d = [n for n in range(1, C.expected + 1) if n not in C.draft]
    for n in miss_a:
        counts["episode_missing"] += 1
        rows.append(["episode_missing", n, "", "", "adapted"])
    for n in miss_d:
        counts["draft_missing"] += 1
        rows.append(["draft_missing", n, "", "", "draft"])
    for e in C.load_errors:
        counts["load_error"] += 1
        rows.append(["load_error", "", "", "", clip(e, 200)])
    for n, ep in sorted(C.adapted.items()):
        if ep.unrouted:
            counts["scenes_not_in_route"] += ep.unrouted
    # duplicate ids
    per_id = collections.defaultdict(list)
    for r in C.a_recs:
        per_id[r.id].append(r)
    for lid, rs in sorted(per_id.items()):
        if len(rs) < 2:
            continue
        eps = sorted({r.ep for r in rs})
        kind = "dup_id_across_episodes" if len(eps) > 1 else "dup_id_in_episode"
        add(kind, rs[0], f"{len(rs)} times, episodes {eps_text(eps)}, scenes {','.join(sorted({r.scene for r in rs}))}")
    # recorded lines against the draft
    kept = moved = voice_only = 0
    for d in C.d_recs:
        if d.kind != "rec":
            continue
        cands = C.a_by_id.get((d.ep, d.id))
        if not cands:
            other = C.a_any_id.get(d.id)
            if other:
                add("rec_moved_to_other_episode", d, f"now in episode {other[0].ep}")
            continue
        a = cands[0]
        if a.kind == "voiceonly":
            if a.voice == d.voice:
                voice_only += 1
                continue
            add("rec_changed", d, "voice-only line plays another file")
            continue
        diff = same_line_fields(d, a)
        if diff:
            add("rec_changed", d, "differs: " + ",".join(diff) + " | " + clip(d.ln.get("text"), 20) + " -> " + clip(a.ln.get("text"), 20))
        else:
            kept += 1
        if a.ln.get("generated") is True:
            add("rec_marked_generated", d, "a recorded line carries generated")
    counts["rec_kept_identical"] = kept
    counts["rec_voice_only"] = voice_only
    # recordings on adapted lines that have none in the draft; missing files
    seen_files = {}
    for a in C.a_recs:
        if a.kind not in ("rec", "voiceonly"):
            continue
        ds = C.d_by_id.get((a.ep, a.id))
        if not ds or ds[0].kind != "rec":
            if not ds or ds[0].kind != "rec":
                add("rec_not_in_draft", a, "adapted line has a recording the draft line does not")
        if a.voice not in seen_files:
            seen_files[a.voice] = os.path.isfile(a.voice) if a.voice else False
        if not seen_files[a.voice]:
            add("voice_file_missing", a, os.path.basename(a.voice or ""))
    # generated
    needless = 0
    for a in C.a_recs:
        if a.kind in ("rec", "voiceonly"):
            continue
        ds = C.d_by_id.get((a.ep, a.id))
        gen = a.ln.get("generated") is True
        if not ds:
            if (a.kind != "direction" or a.text) and not gen:
                add("generated_missing", a, "new line (not in the draft): " + clip(a.ln.get("text"), 20))
            continue
        d = ds[0]
        same = d.ln.get("text") == a.ln.get("text")
        if not same and not gen and d.kind != "rec":
            add("generated_missing", a, "text differs from the draft: " + clip(a.ln.get("text"), 20))
        elif same and gen:
            needless += 1
    counts["generated_needless"] = needless
    problems = sum(v for k, v in counts.items() if k not in ("rec_kept_identical", "rec_voice_only", "generated_needless",
                                                              "scenes_not_in_route"))
    return {"name": "basics", "title": "1 基本", "count": problems, "counts": dict(counts),
            "tables": {"01_basics.tsv": (["kind", "ep", "scene", "line", "detail"], rows)}, "rows": rows}


# -- 2 reuse of recordings --------------------------------------------------------------------------------------
def item_reuse(C):
    d_groups = collections.defaultdict(list)
    for d in C.d_recs:
        if d.kind == "rec" and d.voice:
            d_groups[d.voice].append(d)
    a_groups = collections.defaultdict(list)
    for a in C.a_recs:
        if a.kind in ("rec", "voiceonly") and a.voice:
            a_groups[a.voice].append(a)
    rows, st = [], collections.Counter()
    for key, ds in d_groups.items():
        if len(ds) < 2:
            continue
        ds.sort(key=lambda r: r.order)
        orig = ds[0]
        kept_ids = {(r.ep, r.id) for r in a_groups.get(key, [])}
        orig_kept = (orig.ep, orig.id) in kept_ids
        replays = ds[1:]
        replays_kept = [r for r in replays if (r.ep, r.id) in kept_ids]
        if orig_kept and len(replays_kept) == len(replays):
            status = "all_kept"
        elif not orig_kept and replays_kept:
            status = "original_gone_replay_kept"
        elif orig_kept and not replays_kept:
            status = "original_kept_replays_gone"
        elif orig_kept:
            status = "original_kept_some_replays_gone"
        elif not replays_kept:
            status = "all_gone"
        else:
            status = "other"
        st[status] += 1
        rows.append([status, os.path.basename(os.path.dirname(key)) + "/" + os.path.basename(key),
                     f"{orig.ep}:{orig.id}", "kept" if orig_kept else "gone",
                     " ".join(f"{r.ep}:{r.id}{'' if (r.ep, r.id) in kept_ids else '(gone)'}" for r in replays),
                     len(ds), clip(orig.ln.get("text"), 30)])
    order = {"original_gone_replay_kept": 0, "original_kept_some_replays_gone": 1, "original_kept_replays_gone": 2,
             "other": 3, "all_kept": 4, "all_gone": 5}
    rows.sort(key=lambda r: (order.get(r[0], 9), r[2]))
    suspicious = st["original_gone_replay_kept"]
    return {"name": "reuse", "title": "2 同じ録音の使い回し", "count": suspicious + st["original_kept_replays_gone"]
            + st["original_kept_some_replays_gone"], "counts": dict(st), "groups": sum(st.values()),
            "tables": {"02_voice_reuse.tsv": (["status", "voiceFile", "original(draft)", "original in adapted",
                                              "replays(draft; (gone)=cut)", "occurrences in draft", "text"], rows)},
            "rows": rows}


# -- 7 budget -----------------------------------------------------------------------------------------------------
def line_seconds(r, ep, media, stats):
    ln = r.ln
    pa = ln.get("pauseAfter")
    pa = float(pa) if isinstance(pa, (int, float)) and not isinstance(pa, bool) and 0 <= pa <= 60 else None
    if r.kind in ("rec", "synth", "sound"):
        s = None
        if r.kind == "rec":
            s = media.wav(r.voice)
            if s is None:
                stats["rec_unreadable"] += 1
        if s is None:
            s = max(MIN_LINE, len(speech_text(ln)) / CPS)
        return s + (PAUSE if pa is None else pa)
    s = None
    if r.kind == "voiceonly":
        s = media.wav(r.voice)
    elif ln.get("video"):
        s = media.mp4(npath(ln.get("video"), ep.dir))
    if s is None and ln.get("sfx") and r.kind != "voiceonly":
        s = media.wav(npath(ln.get("sfx"), ep.dir))
    return (s if s else DIRECTION) + (pa or 0.0)


def ep_budget(ep, media, stats):
    b = collections.Counter()
    sec = collections.Counter()
    for r in ep.recs:
        s = line_seconds(r, ep, media, stats)
        key = {"rec": "rec", "synth": "synth", "sound": "synth", "voiceonly": "dir", "direction": "dir"}[r.kind]
        b[key] += 1
        sec[key] += s
        if r.kind == "direction" and not r.text.strip() and not r.ln.get("sfx") and not r.ln.get("video"):
            b["dir_silent"] += 1
        if r.ln.get("kind") == "narration":
            b["narration"] += 1
    gap = SCENE_GAP * len(ep.scenes)
    sec["gap"] = gap
    sec["total"] = sec["rec"] + sec["synth"] + sec["dir"] + gap
    return b, sec


def item_budget(C):
    stats = collections.Counter()
    hdr = ["ep", "scenes", "lines", "rec lines", "rec min", "synth lines", "synth min", "synth chars", "direction lines",
           "direction min", "narration lines", "total min", "draft total min", "draft rec lines", "kept rec lines",
           "rec line kept %", "draft rec min", "kept rec min", "rec min kept %"]
    rows, tot = [], collections.Counter()
    for n in sorted(C.adapted):
        ep = C.adapted[n]
        b, sec = ep_budget(ep, C.media, stats)
        chars = sum(len(speech_text(r.ln)) for r in ep.recs if r.kind in ("synth", "sound"))
        dep = C.draft.get(n)
        d_total = d_rec_lines = d_rec_sec = kept_lines = kept_sec = 0
        if dep:
            db, dsec = ep_budget(dep, C.media, stats)
            d_total, d_rec_lines = dsec["total"], db["rec"]
            a_ids = {r.id for r in ep.recs if r.kind in ("rec", "voiceonly")}
            for r in dep.recs:
                if r.kind != "rec":
                    continue
                s = line_seconds(r, dep, C.media, stats)
                d_rec_sec += s
                if r.id in a_ids:
                    kept_lines += 1
                    kept_sec += s
        rows.append([n, len(ep.scenes), len(ep.recs), b["rec"], round(sec["rec"] / 60, 2), b["synth"], round(sec["synth"] / 60, 2),
                     chars, b["dir"], round(sec["dir"] / 60, 2), b["narration"], round(sec["total"] / 60, 2),
                     round(d_total / 60, 2), d_rec_lines, kept_lines,
                     round(100.0 * kept_lines / d_rec_lines, 1) if d_rec_lines else "", round(d_rec_sec / 60, 2),
                     round(kept_sec / 60, 2), round(100.0 * kept_sec / d_rec_sec, 1) if d_rec_sec else ""])
        for k, v in (("scenes", len(ep.scenes)), ("lines", len(ep.recs)), ("rec", b["rec"]), ("rec_sec", sec["rec"]),
                     ("synth", b["synth"]), ("synth_sec", sec["synth"]), ("synth_chars", chars), ("dir", b["dir"]),
                     ("dir_sec", sec["dir"]), ("narration", b["narration"]), ("total_sec", sec["total"]),
                     ("d_total_sec", d_total), ("d_rec", d_rec_lines), ("kept", kept_lines), ("d_rec_sec", d_rec_sec),
                     ("kept_sec", kept_sec)):
            tot[k] += v
    rows.append(["total", tot["scenes"], tot["lines"], tot["rec"], round(tot["rec_sec"] / 60, 2), tot["synth"],
                 round(tot["synth_sec"] / 60, 2), tot["synth_chars"], tot["dir"], round(tot["dir_sec"] / 60, 2),
                 tot["narration"], round(tot["total_sec"] / 60, 2), round(tot["d_total_sec"] / 60, 2), tot["d_rec"],
                 tot["kept"], round(100.0 * tot["kept"] / tot["d_rec"], 1) if tot["d_rec"] else "",
                 round(tot["d_rec_sec"] / 60, 2), round(tot["kept_sec"] / 60, 2),
                 round(100.0 * tot["kept_sec"] / tot["d_rec_sec"], 1) if tot["d_rec_sec"] else ""])
    return {"name": "budget", "title": "7 尺と配分", "count": len(rows) - 1, "totals": {k: round(v, 2) for k, v in tot.items()},
            "counts": {"rec_unreadable": stats["rec_unreadable"]}, "header": hdr, "tables": {"07_budget.tsv": (hdr, rows)},
            "rows": rows}


# -- name candidates ------------------------------------------------------------------------------------------------
def extract_candidates(text):
    """Strings in a line that may be proper names: katakana runs (3+), capital letters, 『…』, a kanji run
    ending in a place word, an organisation word or before an honorific. Returns {surface: type}."""
    out = {}
    if not text:
        return out

    def put(s, t):
        if s and (s not in out or TYPE_RANK[t] < TYPE_RANK[out[s]]):
            out[s] = t
    for m in KATA.finditer(text):
        s = m.group().lstrip("ー")
        if len(s) >= 3:
            put(s, "kata")
    for m in KATA_PERSON.finditer(text):
        put(m.group(1).lstrip("ー"), "person")
    for m in LATIN.finditer(text):
        put(m.group(), "latin")
    for m in QUOTE.finditer(text):
        put(m.group(1).strip(), "quote")
    for m in PERSON.finditer(text):
        put(m.group(1), "person")
    for m in PLACE.finditer(text):
        put(m.group(1), "place")
    for m in ORG.finditer(text):
        put(m.group(1), "org")
    return out


class NameIndex:
    """Where each name candidate occurs in one set of lines (adapted or draft)."""

    def __init__(self, recs, table_surf):
        self.occ = collections.defaultdict(list)     # surface -> [Rec] in order (one entry per line)
        self.types = {}
        tabs = sorted(table_surf, key=len, reverse=True)
        for r in recs:
            if not r.text:
                continue
            found = extract_candidates(r.text)
            for s in tabs:
                if s in r.text:
                    found[s] = "table"
            for s, t in found.items():
                self.occ[s].append(r)
                prev = self.types.get(s)
                if prev is None or TYPE_RANK[t] < TYPE_RANK[prev]:
                    self.types[s] = t

    def stats(self, s):
        rs = self.occ.get(s, [])
        rec = sum(1 for r in rs if r.kind == "rec")
        syn = sum(1 for r in rs if r.kind in ("synth", "sound"))
        return {"lines": len(rs), "rec": rec, "synth": syn, "eps": sorted({r.ep for r in rs})}


def norm_name(s):
    s = unicodedata.normalize("NFKC", s)
    for a, b in (("ヴァ", "バ"), ("ヴィ", "ビ"), ("ヴェ", "ベ"), ("ヴォ", "ボ"), ("ヴ", "ブ")):
        s = s.replace(a, b)
    s = s.translate(SMALL)
    return s.replace("ー", "").replace("・", "").replace("=", "").replace("＝", "")


def diff_kind(a, b):
    """'norm' (long vowel, small kana, width), 'kanji-known', 'kanji', 'edit1', 'edit2' or None."""
    if a == b:
        return None
    if norm_name(a) == norm_name(b):
        return "norm"
    if len(a) == len(b):
        d = [(x, y) for x, y in zip(a, b) if x != y]
        if len(d) == 1 and IS_KANJI.match(d[0][0]) and IS_KANJI.match(d[0][1]):
            if frozenset(d[0]) in VARIANTS:
                return "kanji-known"
            # one kanji of a two-character word differs: a different word, nearly always
            return "kanji" if len(a) >= 3 else None
    dist = lev(a, b, 2)
    if dist == 1:
        return "edit1"
    if dist == 2 and min(len(a), len(b)) >= 6:
        return "edit2"
    return None


def candidate_pairs(surfaces):
    """Pairs of surfaces that may be spellings of one name (cheap indexes, then diff_kind decides)."""
    surfaces = [s for s in surfaces if len(s) >= 2]
    buckets = collections.defaultdict(list)
    for s in surfaces:
        buckets[("n", norm_name(s))].append(s)
        n = len(s)
        if n >= 3:
            buckets[("d", s)].append(s)
            for i in range(n):
                buckets[("d", s[:i] + s[i + 1:])].append(s)
                buckets[("s", s[:i] + "*" + s[i + 1:])].append(s)
        elif n == 2 and HAS_KANJI.search(s):
            buckets[("s", "*" + s[1])].append(s)
            buckets[("s", s[0] + "*")].append(s)
        if n >= 6:
            buckets[("p", s[:2])].append(s)
            buckets[("q", s[-2:])].append(s)
    pairs = set()
    for key, members in buckets.items():
        if len(members) < 2 or len(members) > 300:
            continue
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                if a != b:
                    pairs.add((a, b) if a < b else (b, a))
    return pairs


def item_spelling(C, a_idx, d_idx, table_surf=None):
    kinds = {}
    surfaces = [s for s in a_idx.occ if a_idx.types.get(s) != "org"]
    canon = {s for s in (table_surf or {}) if len(s) >= 3}
    for a, b in candidate_pairs(sorted(set(surfaces) | canon)):
        k = diff_kind(a, b)
        if k:
            kinds[(a, b)] = k
    rows = []
    order = {"norm": 0, "kanji-known": 1, "kanji": 2, "edit1": 3, "edit2": 4}
    for (a, b), k in kinds.items():
        sa, sb = a_idx.stats(a), a_idx.stats(b)
        da, db = len(d_idx.occ.get(a, [])), len(d_idx.occ.get(b, []))
        # a form the draft never has was written by an adapter
        new = [x for x, n, st in ((a, da, sa), (b, db, sb)) if n == 0 and st["lines"] > 0 and x not in canon]
        off_table = [x for x, st in ((a, sa), (b, sb)) if st["lines"] > 0 and (a in canon) != (b in canon) and x not in canon]
        short = min(len(a), len(b))
        if max(len(a), len(b)) < 6 and not new and k not in ("norm", "kanji-known"):
            off_table = []        # a short table name against a short word of the game: too easily another word
        if k == "edit1" and short <= 4 and not new and not off_table:
            continue          # two short loanwords that both come from the game: a different word, not a spelling
        if sa["lines"] + sb["lines"] == 0:
            continue
        if off_table:
            tier = 0
        elif k in ("edit1", "edit2", "kanji") and not new and a_idx.types.get(a) != "table" and a_idx.types.get(b) != "table":
            tier = 3
        else:
            tier = 0 if k in ("norm", "kanji-known") else (1 if new else 2)
        fix = []
        if sa["rec"] == 0:
            fix.append(a)
        if sb["rec"] == 0:
            fix.append(b)
        if sa["rec"] and sb["rec"]:
            fixable = "both-recorded: only the unrecorded lines (%d / %d) can change" % (sa["synth"], sb["synth"])
        elif fix:
            fixable = "fixable: " + " / ".join(fix)
        else:
            fixable = "none"
        rows.append([tier, k, a, b, sa["lines"], sa["rec"], sa["synth"], eps_text(sa["eps"]), da,
                     sb["lines"], sb["rec"], sb["synth"], eps_text(sb["eps"]), db, " / ".join(new) + (("; differs from the table: " + " / ".join(off_table)) if off_table else ""), fixable,
                     a_idx.types.get(a, ""), a_idx.types.get(b, "")])
    rows.sort(key=lambda r: (r[0], order[r[1]], -(r[4] + r[9])))
    hdr = ["tier", "kind", "A", "B", "A lines", "A recorded", "A unrecorded", "A episodes", "A in draft", "B lines",
           "B recorded", "B unrecorded", "B episodes", "B in draft", "form missing from the draft", "fix", "A type", "B type"]
    by_kind = collections.Counter(r[1] for r in rows)
    tiers = collections.Counter(r[0] for r in rows)
    unfixable = sum(1 for r in rows if r[15] == "none")
    return {"name": "spelling", "title": "3 表記のゆれ", "count": len(rows),
            "counts": {**{f"tier{k}": v for k, v in sorted(tiers.items())}, **dict(by_kind)},
            "unfixable": unfixable, "header": hdr, "tables": {"03_spelling.tsv": (hdr, rows)}, "rows": rows}


# -- 4 first appearance ------------------------------------------------------------------------------------------
def draft_position(C, a1):
    """Where an adapted line stands among the draft's lines: its own, else the nearest kept line before it."""
    pos = C.d_order.get((a1.ep, a1.id))
    if pos is not None:
        return pos
    ep = C.adapted[a1.ep]
    for r in reversed(ep.recs[: ep.recs.index(a1)]):
        p = C.d_order.get((r.ep, r.id))
        if p is not None:
            return p
    first = C.draft.get(a1.ep)
    return first.recs[0].order if first and first.recs else None


def name_like(s, typ):
    """Types that are trusted as names: the table / characters, a word before an honorific, a place, a quoted
    string without hiragana (a quoted phrase has particles)."""
    if typ in ("table", "person", "place"):
        return True
    return typ == "quote" and len(s) >= 2 and not re.search(r"[ぁ-ん]", s)


def item_first(C, a_idx, d_idx, table_surf, min_draft=3):
    rows = []
    st = collections.Counter()
    for s, drs in d_idx.occ.items():
        typ = d_idx.types.get(s, "")
        if not name_like(s, typ) or (typ != "table" and len(drs) < min_draft):
            continue
        d1 = min(drs, key=lambda r: r.order)
        ars = a_idx.occ.get(s, [])
        a1 = min(ars, key=lambda r: r.order) if ars else None
        if a1 is not None and a1.ep == d1.ep and a1.id == d1.id:
            st["same"] += 1
            continue
        left = C.a_by_id.get((d1.ep, d1.id))
        why = "line cut" if not left else "name rewritten away"
        if a1 is None:
            status, shift, cut = "name_gone", "", ""
        else:
            pos = draft_position(C, a1)
            cut = (pos - d1.order) if pos is not None else ""
            if isinstance(cut, int) and cut <= 0:
                st["earlier"] += 1      # an adapter wrote the name in before the draft's first mention
                continue
            status, shift = "later", a1.ep - d1.ep
        st[status] += 1
        rows.append([status, s, typ, shift, cut, f"{d1.ep}:{d1.id}", d1.kind, d1.speaker or "", why,
                     f"{a1.ep}:{a1.id}" if a1 else "", a1.kind if a1 else "", (a1.speaker or "") if a1 else "",
                     len(drs), len(ars), clip(d1.ln.get("text"), 28), clip(a1.ln.get("text"), 28) if a1 else ""])

    def rank(r):
        recorded_first = 1 if r[10] in ("rec", "voiceonly") else 0
        return (TYPE_RANK.get(r[2], 9), 0 if r[0] == "later" else 1, -(r[3] if isinstance(r[3], int) else 0),
                -(r[4] if isinstance(r[4], int) else 0), -recorded_first, -r[12])
    rows.sort(key=rank)
    hdr = ["status", "name", "type", "episodes later", "draft lines cut before", "draft first", "draft first kind",
           "draft first speaker", "why", "adapted first", "adapted first kind", "adapted first speaker",
           "draft lines", "adapted lines", "draft text", "adapted text"]
    big = sum(1 for r in rows if r[0] == "later" and isinstance(r[3], int) and r[3] >= 1)
    named = sum(1 for r in rows if TYPE_RANK.get(r[2], 9) <= 3)
    return {"name": "first", "title": "4 固有名の初出", "count": len(rows),
            "counts": {**dict(st), "later_by_episodes": big, "table_person_place_quote": named}, "shifted_by_episode": big,
            "header": hdr, "tables": {"04_first_appearance.tsv": (hdr, rows)}, "rows": rows}


# -- 5 speakers ---------------------------------------------------------------------------------------------------
SERIAL = re.compile(r"(\d+)$")


def voice_serial(key):
    if not key:
        return None
    stem = os.path.splitext(os.path.basename(key))[0]
    m = SERIAL.search(stem)
    return (os.path.dirname(key), int(m.group(1))) if m else None


def speaker_runs(recs):
    """Per scene of one episode: the spoken lines (not narration, not directions) in order."""
    scenes = collections.OrderedDict()
    for r in recs:
        if r.kind in ("rec", "synth") and r.speaker and r.speaker != "narrator" and r.ln.get("kind", "dialogue") == "dialogue":
            scenes.setdefault((r.ep, r.si), []).append(r)
    return scenes


def handovers(C, generic_ids):
    """A generic speaker whose lines stop and a named one whose lines start, with the same partner on both sides:
    the draft's way of saying 'the man' until the name is known. Runs on the draft (all its lines)."""
    out = []
    seen_series, seen_ep = set(), collections.defaultdict(set)
    for (ep_n, _si), rs in speaker_runs(C.d_recs).items():
        before_scene_ep, before_scene_series = set(seen_ep[ep_n]), set(seen_series)
        seen_ep[ep_n].update(r.speaker for r in rs)
        seen_series.update(r.speaker for r in rs)
        first, last = {}, {}
        for i, r in enumerate(rs):
            first.setdefault(r.speaker, i)
            last[r.speaker] = i
        for x in first:
            if not (x in generic_ids or x.startswith("x")):
                continue
            for y in first:
                if y == x or y in generic_ids or y.startswith("x"):
                    continue
                if not (last[x] < first[y] and first[y] - last[x] <= 3):
                    continue
                partners = {z for z in first if z not in (x, y) and first[z] < first[y] and last[z] > last[x]
                            and first[z] <= last[x] + 1 and last[z] >= first[y] - 1}
                if not partners:
                    continue
                # a recording serial that runs on from X's last line into Y's first one
                sx, sy = voice_serial(rs[last[x]].voice), voice_serial(rs[first[y]].voice)
                serial = bool(sx and sy and sx[0] == sy[0] and 0 < sy[1] - sx[1] <= 3)
                out.append((rs[last[x]], rs[first[y]], x, y, sorted(partners), serial, last[x] - first[x] + 1,
                            y not in before_scene_ep, y not in before_scene_series))
    return out


def item_speakers(C):
    generic_ids = {t["id"] for t in C.table if t["generic"]}
    names = collections.defaultdict(lambda: collections.defaultdict(list))   # id -> name -> [ep]
    voices = collections.defaultdict(lambda: collections.defaultdict(list))
    sprites = collections.defaultdict(lambda: collections.defaultdict(list))
    expr_owner = collections.defaultdict(set)
    for n, ep in sorted(C.adapted.items()):
        for cid, ch in ep.chars.items():
            if not isinstance(ch, dict):
                continue
            nm = ch.get("name") if isinstance(ch.get("name"), str) else ""
            names[cid][nm].append(n)
            voices[cid][json.dumps(ch.get("voice"), sort_keys=True, ensure_ascii=False)].append(n)
            ex = ch.get("expressions") if isinstance(ch.get("expressions"), dict) else {}
            sprites[cid][tuple(sorted(ex))].append(n)
            for e in ex:
                expr_owner[e].add(cid)
    first, count, rec_count, undefined = {}, collections.Counter(), collections.Counter(), []
    for r in C.a_recs:
        if r.speaker is None or r.kind == "direction":
            continue
        count[r.speaker] += 1
        if r.kind == "rec":
            rec_count[r.speaker] += 1
        if r.speaker not in first:
            first[r.speaker] = r
        if r.speaker not in C.adapted[r.ep].chars and len(undefined) < 1000:
            undefined.append(r)
    rows = []
    for cid in sorted(set(names) | set(count)):
        nm = names.get(cid, {})
        f = first.get(cid)
        rows.append([cid, " | ".join(f"{k}({eps_text(v)})" if len(nm) > 1 else k for k, v in nm.items()),
                     len(nm), f"{f.ep}:{f.id}" if f else "", count[cid], rec_count[cid],
                     "generic" if (cid in generic_ids or cid.startswith("x")) else "",
                     len({s for s in sprites.get(cid, {}) if s}), len(voices.get(cid, {}))])
    rows.sort(key=lambda r: (r[3] == "", int(r[3].split(":")[0]) if r[3] else 0, r[0]))
    conflicts = []
    for cid in sorted(names):
        if len(names[cid]) > 1:
            conflicts.append([cid, "name", " | ".join(f"{k}: eps {eps_text(v)}" for k, v in names[cid].items())])
        if len(voices[cid]) > 1:
            conflicts.append([cid, "voice", " | ".join(f"{clip(k, 50)}: eps {eps_text(v)}" for k, v in voices[cid].items())])
    for cid, kinds in sorted(sprites.items()):
        nonempty = {k: v for k, v in kinds.items() if k}
        if len(nonempty) > 1:
            conflicts.append([cid, "expressions", f"{len(nonempty)} different sets; eps " +
                              " | ".join(eps_text(v) for v in nonempty.values())])
    for r in undefined[:200]:
        conflicts.append([r.speaker, "undefined-in-episode", f"{r.ep}:{r.id}"])
    by_name = collections.defaultdict(set)
    for cid, nm in names.items():
        for k in nm:
            by_name[k].add(cid)
    for k, ids in sorted(by_name.items()):
        if len(ids) > 1 and k:
            conflicts.append([",".join(sorted(ids)), "same-name-several-ids", k])
    # the same person under another id: the sprite of someone else, or a hand-over in the middle of a conversation
    infer = []
    for r in C.a_recs:
        e = r.ln.get("expression")
        if r.kind == "direction" or not isinstance(e, str) or r.speaker is None:
            continue
        own = expr_owner.get(e)
        if own and r.speaker not in own:
            infer.append(["sprite-of-another", r.ep, r.scene, r.id, r.speaker, ",".join(sorted(own)), e, "", r.kind])
    a_ids = {(r.ep, r.id) for r in C.a_recs if r.kind in ("rec", "voiceonly")} | {(r.ep, r.id) for r in C.a_recs if r.kind == "synth"}
    for lx, fy, x, y, partners, serial, nx, new_ep, new_series in handovers(C, generic_ids):
        state = ("kept" if (lx.ep, lx.id) in a_ids else "cut") + "/" + ("kept" if (fy.ep, fy.id) in a_ids else "cut")
        how = "handover" + ("+serial" if serial else "") + ("+new" if new_ep else "")
        infer.append([how, lx.ep, lx.scene, f"{lx.id} -> {fy.id}", x, y,
                      f"partner {','.join(partners)}; {nx} lines as {x}; {y} not spoken earlier in the episode: "
                      f"{'yes' if new_ep else 'no'}, in the series: {'yes' if new_series else 'no'}", "generic", state])
    infer.sort(key=lambda r: (0 if "+serial" in r[0] else 1, 0 if r[0].endswith("+new") else 1, r[0], r[1], r[3]))
    hdr = ["speaker", "display name(s)", "names", "first (ep:line)", "lines", "recorded lines", "generic", "sprite sets", "voices"]
    ihdr = ["how", "ep", "scene", "line", "speaker", "likely", "evidence", "generic", "state"]
    chdr = ["id", "what", "detail"]
    kinds = collections.Counter(r[1] for r in conflicts)
    return {"name": "speakers", "title": "5 話者", "count": len(conflicts) + len(infer),
            "counts": {"conflicts": len(conflicts), "same_person_suspected": len(infer), "speakers": len(rows), **dict(kinds)},
            "tables": {"05_speakers.tsv": (hdr, rows), "05_speaker_conflicts.tsv": (chdr, conflicts),
                       "05_same_person_other_id.tsv": (ihdr, infer)},
            "rows": conflicts + infer, "infer": infer}


# -- 6 readings ---------------------------------------------------------------------------------------------------------
def has_reading_for(r, s):
    raw = r.ln.get("text") if isinstance(r.ln.get("text"), str) else ""
    if isinstance(r.ln.get("reading"), str) and r.ln["reading"].strip():
        return True
    return (s + "《") in raw or ("｜" + s) in raw


def item_readings(C, a_idx, table_surf):
    rows, ambiguous = [], 0
    guessed_names = {t["full"] for t in C.table if t["guessed"]}
    for s, rs in a_idx.occ.items():
        typ = a_idx.types.get(s, "")
        known = C.readings.get(s) or (table_surf.get(s, ("", ""))[0]) or ""
        if not (name_like(s, typ) and (typ != "quote" or HAS_KANJI.search(s)) or s in C.readings):
            continue
        syn = [r for r in rs if r.kind in ("synth", "sound")]
        if not syn:
            continue
        with_r = [r for r in syn if has_reading_for(r, s)]
        without = [r for r in syn if not has_reading_for(r, s)]
        kanji = bool(HAS_KANJI.search(s))
        status = []
        if kanji and not known:
            status.append("no-reading-known")
        if s in guessed_names:
            status.append("reading-guessed")
        if with_r and without:
            status.append("reading-on-some-lines")
        if not with_r and kanji and known:
            status.append("known-not-on-lines")
        if not status:
            status.append("kana-or-ok")
        amb = any(x in status for x in ("no-reading-known", "reading-guessed", "reading-on-some-lines"))
        ambiguous += 1 if amb else 0
        rows.append([";".join(status), s, typ, known, len(syn), len(with_r), len(without),
                     eps_text({r.ep for r in with_r}), eps_text({r.ep for r in without}),
                     f"{without[0].ep}:{without[0].id}" if without else ""])
    rows.sort(key=lambda r: (0 if any(x in r[0] for x in ("no-reading-known", "reading-guessed", "reading-on-some-lines")) else 1,
                             TYPE_RANK.get(r[2], 9), -r[4]))
    hdr = ["status", "name", "type", "reading known", "unrecorded lines", "with reading", "without", "eps with",
           "eps without", "first line without"]
    drows, per_ep_counted, per_ep_digits = [], collections.Counter(), collections.Counter()
    for r in C.a_recs:
        if r.kind not in ("synth", "sound") or not DIGITS.search(r.text):
            continue
        per_ep_digits[r.ep] += 1
        has = isinstance(r.ln.get("reading"), str) and r.ln["reading"].strip()
        m = COUNTED.search(r.text)
        if m:
            per_ep_counted[r.ep] += 1
            drows.append([r.ep, r.id, m.group(), "has reading" if has else "no reading"])
    dhdr = ["ep", "line", "matched", "reading"]
    per_ep = []
    for n, ep in sorted(C.adapted.items()):
        syn = [r for r in ep.recs if r.kind in ("synth", "sound")]
        per_ep.append([n, len(syn), sum(len(speech_text(r.ln)) for r in syn), per_ep_counted[n], per_ep_digits[n]])
    tl, tc = sum(x[1] for x in per_ep), sum(x[2] for x in per_ep)
    phdr = ["ep", "lines to synthesize", "characters", "lines with counted digits", "lines with digits"]
    per_ep.append(["total", tl, tc, sum(per_ep_counted.values()), sum(per_ep_digits.values())])
    return {"name": "readings", "title": "6 読み", "count": ambiguous + len(drows),
            "counts": {"ambiguous_names": ambiguous, "names_listed": len(rows), "counted_digit_lines": len(drows),
                       "digit_lines": sum(per_ep_digits.values()), "synth_lines": tl, "synth_chars": tc},
            "tables": {"06_readings.tsv": (hdr, rows), "06_counted_digits.tsv": (dhdr, drows),
                       "06_synth_per_episode.tsv": (phdr, per_ep)}, "rows": rows}


# -- 8 order ------------------------------------------------------------------------------------------------------------
def item_order(C, table_surf):
    rows = []
    generic_ids = {t["id"] for t in C.table if t["generic"]}
    spoke_series = set()
    for n, ep in sorted(C.adapted.items()):
        parts = {}
        for cid, ch in ep.chars.items():
            if not isinstance(ch, dict) or not isinstance(ch.get("name"), str) or cid in generic_ids                     or cid.startswith("x"):
                continue
            ex = ch.get("expressions")
            if not (isinstance(ex, dict) and ex):
                continue
            nm = ch["name"].strip()
            if len(nm) < 2:
                continue
            s = {nm}
            for t in C.table:
                if t["id"] == cid:
                    s.update(x for x in (t["full"], t["name"]) if len(x) >= 2)
            parts[cid] = s
        expr_owner = {e: cid for cid, ch in ep.chars.items() if isinstance(ch, dict)
                      for e in (ch.get("expressions") or {})}
        spoke = set()
        draft_ep = C.draft.get(n)
        draft_spoke = collections.defaultdict(list)
        if draft_ep:
            for r in draft_ep.recs:
                if r.speaker and r.kind in ("rec", "synth") and r.ln.get("kind", "dialogue") == "dialogue":
                    draft_spoke[r.speaker].append(r.order)
        by_scene = collections.defaultdict(list)
        for r in ep.recs:
            by_scene[r.si].append(r)
        for si in sorted(by_scene):
            present = set()
            pov = ep.scenes[si].get("pov") if si < len(ep.scenes) else None
            for r in by_scene[si]:
                if r.speaker and r.speaker != "narrator":
                    present.add(r.speaker)
                e = r.ln.get("expression")
                if isinstance(e, str) and e in expr_owner:
                    present.add(expr_owner[e])
            for r in by_scene[si]:
                narr = r.kind == "synth" and (r.ln.get("kind") == "narration" or r.speaker == "narrator")
                if narr:
                    for cid, surf in parts.items():
                        if cid in present or cid in spoke or cid == pov:
                            continue
                        hit = next((s for s in sorted(surf, key=len, reverse=True) if s in r.text), None)
                        if not hit:
                            continue
                        subject = bool(re.search(re.escape(hit) + "(?:は|が|も)", r.text))
                        dpos = C.d_order.get((r.ep, r.id))
                        d_before = bool(dpos is not None and any(o < dpos for o in draft_spoke.get(cid, [])))
                        rows.append([r.ep, r.scene, r.id, cid, hit, "yes" if subject else "no",
                                     "yes" if cid in spoke_series else "no", "yes" if d_before else "no",
                                     clip(r.ln.get("text"), 30)])
                elif r.speaker and r.speaker != "narrator" and r.kind in ("rec", "synth"):
                    spoke.add(r.speaker)
        spoke_series |= spoke
    rows.sort(key=lambda r: (r[5] == "no", r[6] == "yes", r[7] == "no", r[0], r[2]))
    hdr = ["ep", "scene", "line", "character", "name found", "name is the subject (は/が/も)",
           "spoke in an earlier episode", "spoke earlier in the draft episode", "text"]
    first_ever = sum(1 for r in rows if r[6] == "no")
    strong = sum(1 for r in rows if r[5] == "yes" and r[6] == "no")
    return {"name": "order", "title": "8 順序の疑い(発見的)", "count": len(rows),
            "counts": {"never_spoke_before_in_series": first_ever, "subject_and_never_spoke": strong},
            "tables": {"08_order.tsv": (hdr, rows)}, "rows": rows}


# -- output ---------------------------------------------------------------------------------------------------------
def cell(v):
    s = "" if v is None else str(v)
    return s.replace("\t", " ").replace("\r", " ").replace("\n", " ")


def write_tsv(path, header, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write("\r\n".join("\t".join(cell(c) for c in row) for row in [header] + list(rows)) + "\r\n")


def md_table(header, rows, limit):
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for r in rows[:limit]:
        out.append("| " + " | ".join(cell(c).replace("|", "/") for c in r) + " |")
    return "\n".join(out)


def run_checks(adapted_dir, draft_dir, table_path, name_paths, work_dir, expected=34):
    errors = []
    adapted = load_series(adapted_dir, errors)
    draft = load_series(draft_dir, errors)
    draft_voices = {r.voice for ep in draft.values() for r in ep.recs if r.kind == "rec" and r.voice}
    mark_voice_only(adapted, draft_voices)
    media = Media(os.path.join(work_dir, "media_cache.json") if work_dir else None)
    table = load_table(table_path)
    readings = load_readings(name_paths)
    C = Ctx(adapted, draft, media, table, readings, expected, errors)
    tsurf = table_surfaces(table)
    for k, v in readings.items():
        if len(k) >= 2:
            tsurf.setdefault(k, (v, "names"))
    generic_names = {t["name"] for t in table if t["generic"]}
    for eps in (adapted, draft):
        for ep in eps.values():
            for cid, ch in ep.chars.items():
                nm = ch.get("name") if isinstance(ch, dict) and isinstance(ch.get("name"), str) else ""
                nm = nm.strip()
                if len(nm) < 2 or nm in generic_names or cid == "narrator":
                    continue
                # a scene-specific id (x…) is a name only when it is written in katakana
                if cid.startswith("x") and not re.fullmatch(r"[ァ-ヴー]+", nm):
                    continue
                tsurf.setdefault(nm, ("", "char"))
    a_idx = NameIndex(C.a_recs, tsurf)
    d_idx = NameIndex(C.d_recs, tsurf)
    results = [item_basics(C), item_reuse(C), item_spelling(C, a_idx, d_idx, tsurf), item_first(C, a_idx, d_idx, tsurf),
               item_speakers(C), item_readings(C, a_idx, tsurf), item_budget(C), item_order(C, tsurf)]
    media.save()
    return C, results


def render_report(C, results, top):
    by = {r["name"]: r for r in results}
    heavy = sorted(results, key=lambda r: -r["count"])
    L = ["# 通し点検 (series_check)", "",
         f"脚色済み {len(C.adapted)} 話 / 下書き {len(C.draft)} 話。行 {len(C.a_recs)}(下書き {len(C.d_recs)})。", "",
         "## 件数(重い順)", "", "| 項目 | 件数 | 内訳 |", "|---|---|---|"]
    for r in heavy:
        c = r.get("counts", {})
        L.append(f"| {r['title']} | {r['count']} | " + ", ".join(f"{k}={v}" for k, v in sorted(c.items(), key=lambda kv: -kv[1] if isinstance(kv[1], (int, float)) else 0)[:8]) + " |")
    b = by["budget"]["totals"]
    L += ["", f"合成される行: {b.get('synth', 0)} 行 / {b.get('synth_chars', 0)} 文字。録音あり {b.get('rec', 0)} 行。"
          f"合計尺 {b.get('total_sec', 0) / 60:.1f} 分(下書き {b.get('d_total_sec', 0) / 60:.1f} 分)。"
          f"録音の保持率 行 {100.0 * b.get('kept', 0) / max(1, b.get('d_rec', 1)):.1f}% / 秒 {100.0 * b.get('kept_sec', 0) / max(1.0, b.get('d_rec_sec', 1)):.1f}%。", ""]
    for r in heavy:
        L += [f"## {r['title']} ({r['count']})", ""]
        name = r["name"]
        if name == "basics":
            ks = collections.Counter(x[0] for x in r["rows"])
            L += ["| kind | 件数 |", "|---|---|"] + [f"| {k} | {v} |" for k, v in ks.most_common()]
            L += ["", "録音の同一性(下書きと同じ): %d、voiceOnly: %d、generated 不要: %d" % (
                r["counts"].get("rec_kept_identical", 0), r["counts"].get("rec_voice_only", 0),
                r["counts"].get("generated_needless", 0)), ""]
            L += [md_table(["kind", "ep", "scene", "line", "detail"], [x for x in r["rows"] if x[0] != "rec_marked_generated"], top)]
        elif name == "budget":
            L += [md_table(by["budget"]["header"], r["rows"], 60)]
        elif name == "speakers":
            L += [md_table(["id", "what", "detail"], r["rows"], top), "", "同一人物の別 id 疑い:", "",
                  md_table(["how", "ep", "scene", "line", "speaker", "likely", "evidence", "generic", "state"], r["infer"], top)]
        elif name == "readings":
            L += [md_table(["status", "name", "type", "reading known", "synth lines", "with", "without", "eps with", "eps without",
                            "first without"], r["rows"], top), "", "録音なし行の数と文字数は 06_synth_per_episode.tsv。"]
        else:
            hdr = r["tables"][next(iter(r["tables"]))][0]
            L += [md_table(hdr, r["rows"], top)]
        L.append("")
    L += ["## 機械では拾えないもの", "",
          "- 内容の矛盾(誰が何を知っているか、場所・時刻の食い違い)、前振りと受けの意味的なつながり。",
          "- 順序の疑い(項目 8)は、まだ登場も台詞もない人物の名が録音なしの語りに出る型だけ。結末の先出しや場所の描写は拾えない。", ""]
    return "\n".join(L)


def write_outputs(out_dir, C, results, top):
    os.makedirs(out_dir, exist_ok=True)
    for r in results:
        for fname, (hdr, rows) in r["tables"].items():
            write_tsv(os.path.join(out_dir, fname), hdr, rows)
    with open(os.path.join(out_dir, "report.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(render_report(C, results, top))
    js = {"episodes": len(C.adapted), "draft_episodes": len(C.draft),
          "items": {r["name"]: {"title": r["title"], "count": r["count"], "counts": r.get("counts", {}),
                                "totals": r.get("totals"), "top": [[cell(c) for c in row] for row in r["rows"][:50]]}
                    for r in results}}
    with open(os.path.join(out_dir, "report.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(js, f, ensure_ascii=False, indent=1)
    return js


def main(argv=None):
    ap = argparse.ArgumentParser(description="Cross-episode checks of the adapted EVE new generation series")
    ap.add_argument("--adapted", default=DEFAULT_ADAPTED)
    ap.add_argument("--draft", default=DEFAULT_DRAFT)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--work", default=DEFAULT_WORK)
    ap.add_argument("--table", default=DEFAULT_TABLE)
    ap.add_argument("--names", nargs="*", default=DEFAULT_NAMES)
    ap.add_argument("--episodes", type=int, default=34)
    ap.add_argument("--top", type=int, default=15)
    a = ap.parse_args(argv)
    if not os.path.isdir(a.adapted):
        warn(f"not a folder: {a.adapted}")
        return 2
    try:
        C, results = run_checks(a.adapted, a.draft, a.table, a.names, a.work, a.episodes)
        write_outputs(a.out, C, results, a.top)
    except OSError as e:
        warn(f"cannot write: {e}")
        return 2
    for r in sorted(results, key=lambda r: -r["count"]):
        print(f"{r['title']}: {r['count']}  {r.get('counts', {})}")
    print(f"written to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
