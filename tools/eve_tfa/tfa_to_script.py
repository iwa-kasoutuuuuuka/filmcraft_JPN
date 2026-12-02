#!/usr/bin/env python3
"""Turn the play-through of *EVE The Fatal Attraction* (`route.json` from `tfa_route.py`) into FilmCraft scripts.

    python tools/eve_tfa/tfa_to_script.py --route E:/filmcraft_JPN/tfa_out/route/route.json \
        --out-dir E:/filmcraft_JPN/tfa_out/script

Writes, in `--out-dir`:

- `tfa.fcscript.json`: the whole play-through as one script ([docs/script.md](../../docs/script.md));
- `runs/tfa.rNNN.<scene>.fcscript.json`: one script per run (a stretch of the route inside one game scene
  of one side), each valid on its own; `runs.json` lists them (scene, side, day, lines, recorded lines,
  first and last line id, a rough length at 2.65 s a line);
- `characters.json`: every character id, its name, the name variants folded into it, the voice
  abbreviations (koj, mar, ...) its recorded lines use and its face pictures, for the voice step;
- `stats.json`.

What becomes what:

- **Ids.** A line is `tfa-<scene>-<address>` (the route shows each line once, so this is unique and stays the
  same on every run; the route is deterministic); a movie is `...-mv`. A script scene is
  `<scene>-<address of its first event>` (`c_01` interludes: `c_01-<address>`).
- **Speakers.** `【name】` gives the speaker; `X の声` is folded into `X` with `offscreen: true`; the surname
  栗栖野 is 亜美, 少年 / 男の子 are 貴史. Main characters have readable ids (`kojiro`, `marina`, `ami`, ...),
  the rest `c<6 hex of md5(name)>`. A line with no speaker is `kind: narration` by `narrator`. A line wholly
  in （…） is a monologue.
- **Recordings.** A voiced line has the game's WAV as `voiceFile` (an absolute path in the dump; a missing
  file is counted and the line is synthesized); the others are synthesized. A line of punctuation only (no
  letter, digit or kana) without a recording is `spoken: false`. `《》` become `〈〉` (not ruby).
- **Faces.** Characters appear only as face windows (108x80 / 136x102), so every scene has
  `hideCharacters: true`; `face` on a line is the picture of the speaker shown at that moment (also given
  as `expression`), and `characters.<id>.expressions` lists the face pictures of the character (large size).
- **Pictures.** A scene's `background` is the picture the game shows (with `assets/index.json`: its PNG; the
  dump's PNG otherwise; `bl` / `white` are the black / white fills). Pictures are 512x240; the 6 tall CGs
  scroll (`sourceImage.tallScroll`). A script scene starts where the picture or the song changes.
- **Sound.** BGM per scene (`assets/index.json` `bgm.<name>.wav`), SE as `sfx` (the dump's WAV) with `sfxName`
  next to it, waits add to the previous line's `pauseAfter` (at most 5 s), movies are direction lines with
  `video` (the dump's MP4).
- **Time.** `when` is `P<part>-D<day>-<n>` in play order (part 1 Kojiro, 2 Marina), so it never runs backwards.

Standard library only. The route and the dump are only read.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import subprocess
import sys

MAX_JSON = 512 * 1024 * 1024
MAX_PAUSE = 5.0
SECONDS_PER_LINE = 2.65
NARRATOR = "narrator"

MAIN_IDS = {
    "小次郎": "kojiro", "まりな": "marina", "氷室": "himuro", "亜美": "ami", "安藤": "ando", "本部長": "honbucho",
    "ユカ": "yuka", "弥生": "yayoi", "貴史": "takashi", "プリーチャー": "preacher", "ブレード": "blade",
    "夕子": "yuko", "プリシア": "prisia", "美紀": "miki", "美佳": "mika", "美作": "mimasaka", "冴子": "saeko",
    "アドリア": "adria", "平井": "hirai", "ジョーンズ": "jones", "杏子": "kyoko", "唯": "yui", "シュミット": "schmidt",
    "バーテンダー": "bartender", "ヒルツ": "hirtz", "警官": "police", "受付嬢": "receptionist",
    "ウェイトレス": "waitress", "医者": "doctor", "看護婦": "nurse", "大使館員": "embassy", "森田": "morita",
    "尚子": "naoko", "香織": "kaori",
}
ALIASES = {"栗栖野": "亜美", "少年": "貴史", "男の子": "貴史", "ジョーンス": "ジョーンズ"}
POV = {"k": "kojiro", "m": "marina"}
SIDE_NAMES = {"k": "小次郎編", "m": "まりな編", "g": "共通", "c": "幕間"}
SAYS_SOMETHING_RE = re.compile(r"[0-9A-Za-z０-９Ａ-Ｚａ-ｚ\u3041-\u3096\u30a1-\u30fa\u4e00-\u9fff々〆ヵヶ]")
MONOLOGUE_RE = re.compile(r"^（[^（）]*）$")
VOICE_ABBR_RE = re.compile(r"^([a-z]{3})", re.I)


class ScriptError(Exception):
    pass


def norm(p: str) -> str:
    return p.replace("\\", "/")


def read_json(path: str) -> dict:
    try:
        if os.path.getsize(path) > MAX_JSON:
            raise ScriptError(f"{path}: too large")
        with open(path, encoding="utf-8-sig") as fh:
            d = json.load(fh)
    except (OSError, ValueError) as e:
        raise ScriptError(f"{path}: {e}") from e
    if not isinstance(d, dict):
        raise ScriptError(f"{path}: not an object")
    return d


def write_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ----------------------------------------------------------------------------------------- the dump

class Dump:
    """Files of the dump found by name: voice WAVs, pictures, songs, movies; the assets index wins when present."""

    def __init__(self, scan_root: str, public_root: str, index: dict):
        self.scan_root = scan_root
        self.public_root = public_root
        self.index = index
        self.voices: dict[str, str] = {}
        self.sfx: dict[str, str] = {}
        self.images: dict[str, tuple[str, list | None, bool]] = {}
        self.bgm: dict[str, str] = {}
        self.movies: dict[str, str] = {}
        self._scan()

    def pub(self, path: str) -> str:
        """A path under scan_root as written into scripts (under public_root)."""
        p = norm(path)
        sr = norm(self.scan_root).rstrip("/")
        if p.lower().startswith(sr.lower() + "/"):
            return norm(self.public_root).rstrip("/") + p[len(sr):]
        return p

    def _scan(self) -> None:
        root = self.scan_root
        vdir = os.path.join(root, "03_音声", "ボイス")
        if os.path.isdir(vdir):
            for d in sorted(os.listdir(vdir)):
                full = os.path.join(vdir, d)
                if not os.path.isdir(full):
                    continue
                for fn in os.listdir(full):
                    if fn.lower().endswith(".wav"):
                        stem = fn[:-4].lower()
                        (self.sfx if d.startswith("se_") else self.voices)[stem] = self.pub(os.path.join(full, fn))
        idir = os.path.join(root, "02_画像")
        for sub, tall in (("背景", False), ("イベントCG", True), ("地図", False)):
            base = os.path.join(idir, sub)
            for dp, _dn, fns in os.walk(base):
                if "クリック" in dp or "サムネイル" in dp:
                    continue
                for fn in fns:
                    if fn.lower().endswith(".png") and "クリック" not in fn:
                        self.images.setdefault(fn[:-4], (self.pub(os.path.join(dp, fn)), None, False))
        bdir = os.path.join(root, "03_音声", "BGM")
        if os.path.isdir(bdir):
            for fn in os.listdir(bdir):
                if fn.lower().endswith(".wav"):
                    self.bgm[fn.split("_")[0].lower()] = self.pub(os.path.join(bdir, fn))
        mdir = os.path.join(root, "04_動画")
        for dp, _dn, fns in os.walk(mdir):
            for fn in fns:
                if fn.lower().endswith(".mp4"):
                    self.movies[fn.split("_")[0].upper()] = self.pub(os.path.join(dp, fn))
        # the assets index (pictures with sizes, songs, movies) overrides the scan
        ix = self.index
        for grp in ("backgrounds", "event_cgs"):
            for name, v in (ix.get(grp) or {}).items():
                if isinstance(v, dict) and v.get("path"):
                    self.images[name] = (norm(v["path"]), v.get("size"), bool(v.get("tall_scroll")))
        for name, v in (ix.get("bgm") or {}).items():
            if isinstance(v, dict) and v.get("wav"):
                self.bgm[name.lower()] = norm(v["wav"])
        for name, v in (ix.get("sound_effects") or {}).items():
            if isinstance(v, dict) and v.get("path"):
                self.sfx[name.lower()] = norm(v["path"])
        for name, v in (ix.get("movies") or {}).items():
            if isinstance(v, dict) and v.get("path"):
                self.movies[name.upper()] = norm(v["path"])

    def faces(self) -> dict[str, dict[str, str]]:
        """abbreviation -> {face name: large PNG path}."""
        out: dict[str, dict[str, str]] = {}
        for ab, v in (self.index.get("faces") or {}).items():
            items = (v or {}).get("items") or {}
            for nm, it in items.items():
                big = (it.get("large") or {}).get("path") or (it.get("small") or {}).get("path")
                if big:
                    out.setdefault(ab, {})[nm] = norm(big)
        if out:
            return out
        fdir = os.path.join(self.scan_root, "02_画像", "顔")
        if os.path.isdir(fdir):
            for d in sorted(os.listdir(fdir)):
                full = os.path.join(fdir, d)
                if os.path.isdir(full):
                    ab = d.split("_")[0]
                    for fn in sorted(os.listdir(full)):
                        if fn.endswith("_大.png"):
                            out.setdefault(ab, {})[fn[:-len("_大.png")]] = self.pub(os.path.join(full, fn))
        return out


# ----------------------------------------------------------------------------------------- convert

def char_id(name: str) -> str:
    if name in MAIN_IDS:
        return MAIN_IDS[name]
    return "c" + hashlib.md5(name.encode("utf-8")).hexdigest()[:6]


def fold_name(name: str) -> tuple[str, bool]:
    """`杏子の声` -> (`杏子`, offscreen); the surname and nickname aliases are folded; the rest stays."""
    off = False
    if name.endswith("の声") and len(name) > 2:
        base = name[:-2]
        base = ALIASES.get(base, base)
        if base in MAIN_IDS:
            return base, True
    return ALIASES.get(name, name), off


class Converter:
    def __init__(self, route: dict, dump: Dump):
        self.route = route
        self.dump = dump
        self.chars: dict[str, dict] = {NARRATOR: {"name": "語り"}}
        self.info: dict[str, dict] = {NARRATOR: {"name": "語り", "variants": {}, "voices": {}, "lines": 0}}
        self.stats = collections.Counter()
        self.face_table = dump.faces()
        self.voice_missing: list[str] = []
        self.unresolved: collections.Counter = collections.Counter()

    # ---- speakers
    def speaker(self, raw: str | None, voice: str | None) -> tuple[str, bool]:
        if raw is None or raw in ("（地の文）", "地の文"):
            return NARRATOR, False
        base, off = fold_name(raw)
        cid = char_id(base)
        if cid not in self.chars:
            self.chars[cid] = {"name": base}
            self.info[cid] = {"name": base, "variants": {}, "voices": {}, "faces": [], "lines": 0}
        inf = self.info[cid]
        inf["lines"] += 1
        inf["variants"][raw] = inf["variants"].get(raw, 0) + 1
        if voice:
            m = VOICE_ABBR_RE.match(voice)
            if m:
                ab = m.group(1).lower()
                inf["voices"][ab] = inf["voices"].get(ab, 0) + 1
        return cid, off

    def face_of(self, cid: str, faces: dict) -> str | None:
        """The face picture of this speaker among the faces on screen (matched by voice abbreviation)."""
        if not faces:
            return None
        abbrs = list(self.info.get(cid, {}).get("voices", {}))
        abbrs.sort(key=lambda a: -self.info[cid]["voices"][a])
        for ab in abbrs + [a for a in self.face_table if a not in abbrs and self.face_table[a] and
                           self.face_table_name(a) == self.info.get(cid, {}).get("name")]:
            for pos in sorted(faces):
                nm = faces[pos]
                if nm.lower().startswith(ab + "_"):
                    return nm
        return None

    def face_table_name(self, ab: str) -> str:
        d = (self.dump.index.get("faces") or {}).get(ab) or {}
        return d.get("display_name", "") if isinstance(d, dict) else ""

    # ---- pictures and songs
    def background(self, name: str | None) -> tuple[str | None, dict | None]:
        if not name:
            return None, None
        hit = self.dump.images.get(name)
        src = {"name": name}
        if hit:
            path, size, tall = hit
            if size:
                src["size"] = size
            if tall:
                src["tallScroll"] = True
            return path, src
        self.unresolved["image:" + name] += 1
        return f"member:{name}", src

    def bgm(self, name: str | None) -> str | None:
        if not name:
            return None
        p = self.dump.bgm.get(name.lower())
        if p:
            return p
        self.unresolved["bgm:" + name] += 1
        return f"bgm:{name}"

    def convert(self) -> tuple[dict, list[dict]]:
        events = [e for e in self.route.get("events", []) if isinstance(e, dict)]
        scenes: list[dict] = []
        runs: list[dict] = []
        cur_scene: dict | None = None
        cur_key = None
        run = None
        when_n = 0
        pending_se: list[str] = []
        pending_fade = False
        last_line: dict | None = None
        used_ids: set[str] = set()
        game_scene = ""
        entry_title = ""
        part = 1
        part_seen = 1
        day_max = 0
        day = 0

        def uid(base: str) -> str:
            i, s = 1, base
            while s in used_ids:
                i += 1
                s = f"{base}-{i}"
            used_ids.add(s)
            return s

        def new_scene(e: dict, bg, src, bgm) -> dict:
            nonlocal when_n
            when_n += 1
            side = e.get("side", "")
            if e.get("interlude"):
                pov = "ami"
            else:
                pov = POV.get(side, "kojiro" if part == 1 else "marina")
            sc = {"id": uid(f"{e['scene']}-{e.get('addr', '0000')}"),
                  "title": f"{e['scene']} {entry_title}".strip(),
                  "pov": pov, "when": f"P{part}-D{day:02d}-{when_n:05d}", "hideCharacters": True, "lines": []}
            if bg:
                sc["background"] = bg
                if bg.startswith("member:") is False and src and src.get("name") in ("bl", "white"):
                    sc["fill"] = "black" if src["name"] == "bl" else "white"
            if src:
                sc["sourceImage"] = src
            if bgm:
                sc["bgm"] = bgm
            sc["source"] = {"scene": e["scene"], "side": side, "day": e.get("day", 0)}
            if e.get("interlude"):
                sc["source"]["interlude"] = e["interlude"]
            scenes.append(sc)
            return sc

        for e in events:
            t = e.get("type")
            if t == "enter":
                game_scene = e.get("scene", "")
                entry_title = str(e.get("header", "")).replace("（推定）", "")
                if e.get("fade"):
                    pending_fade = True
                continue
            if t == "chapterJump":
                self.stats["chapterJumps"] += 1
                continue
            if t == "se":
                pending_se.append(str(e.get("name", "")))
                continue
            if t == "wait":
                if last_line is not None:
                    add = max(0.0, min(float(e.get("ms", 0)) / 1000.0, MAX_PAUSE))
                    last_line["pauseAfter"] = round(min(MAX_PAUSE, last_line.get("pauseAfter", 0) + add), 2)
                continue
            if t not in ("line", "movie"):
                continue
            side = e.get("side", "")
            if t == "line" and not e.get("interlude") and side == "m" and part == 1:
                part = 2
            if e.get("interlude"):
                d_now = int(e["interlude"])
            else:
                d_now = int(e.get("day", 0) or 0)
            if part != part_seen:
                part_seen = part
                day_max = 0
            day_max = max(day_max, d_now)
            day = day_max
            sc_name = e.get("scene", game_scene)
            run_key = (sc_name, side, bool(e.get("interlude")))
            bg, src = (self.background(e.get("bg")) if t == "line" else (None, None))
            bgm = self.bgm(e.get("bgm")) if t == "line" else None
            if run is None or run["key"] != run_key:
                run = {"key": run_key, "scene": sc_name, "side": side, "day": day, "scenes": [], "lines": 0,
                       "recorded": 0, "first": None, "last": None,
                       "interlude": e.get("interlude")}
                runs.append(run)
                cur_scene = None
            key = (bg, bgm) if t == "line" else cur_key
            if cur_scene is None or (t == "line" and key != cur_key):
                cur_scene = new_scene({**e, "scene": sc_name}, bg, src, bgm)
                if pending_fade:
                    cur_scene["transition"] = "fade"
                    pending_fade = False
                run["scenes"].append(cur_scene["id"])
                cur_key = key
                last_line = None
            if t == "movie":
                name = str(e.get("name", "")).replace(".STR", "").upper()
                mp4 = self.dump.movies.get(name)
                if not mp4:
                    self.stats["movieMissing"] += 1
                    continue
                ln = {"id": uid(f"tfa-{sc_name}-{e.get('addr', '0000')}-mv"), "kind": "direction", "video": mp4,
                      "movieName": name}
                if pending_se:
                    ln["sfxName"] = pending_se[-1]
                    pending_se = []
                cur_scene["lines"].append(ln)
                last_line = None
                self.stats["movies"] += 1
                continue
            # a line
            voice = e.get("voice")
            cid, off = self.speaker(e.get("speaker"), voice)
            text = str(e.get("text", "")).replace("《", "〈").replace("》", "〉")
            wav = self.dump.voices.get(str(voice).lower()) if voice else None
            if voice and not wav:
                self.voice_missing.append(str(voice))
            if not text:
                text = "……"
            ln = {"id": uid(f"tfa-{sc_name}-{e.get('addr', '0000')}")}
            if cid == NARRATOR:
                ln["kind"] = "narration"
            elif MONOLOGUE_RE.match(text):
                ln["kind"] = "monologue"
            ln["speaker"] = cid
            ln["text"] = text
            if wav:
                ln["voiceFile"] = wav
                self.stats["recorded"] += 1
                run["recorded"] += 1
            elif not SAYS_SOMETHING_RE.search(text):
                ln["spoken"] = False
                self.stats["notSpoken"] += 1
            if off:
                ln["offscreen"] = True
            if cid != NARRATOR:
                fn = self.face_of(cid, e.get("faces") or {})
                if fn:
                    ln["face"] = fn
                    ln["expression"] = fn
                    fl = self.info[cid].setdefault("faces", [])
                    if fn not in fl:
                        fl.append(fn)
            if pending_se:
                names = [n for n in pending_se if n]
                sf = [self.dump.sfx.get(n.lower()) for n in names]
                if len(names) == 1:
                    ln["sfxName"] = names[0]
                    if sf[0]:
                        ln["sfx"] = sf[0]
                elif names:
                    ln["sfxName"] = names
                    if sf[-1]:
                        ln["sfx"] = sf[-1]
                    self.stats["multiSe"] += 1
                pending_se = []
            cur_scene["lines"].append(ln)
            last_line = ln
            run["lines"] += 1
            run["first"] = run["first"] or ln["id"]
            run["last"] = ln["id"]
            self.stats["lines"] += 1
            self.stats["lines_" + (side or "g")] += 1
        scenes = [s for s in scenes if s["lines"]]
        keep = {s["id"] for s in scenes}
        for r in runs:
            r["scenes"] = [s for s in r["scenes"] if s in keep]
        runs = [r for r in runs if r["scenes"]]
        # characters: the face pictures of every character that has them
        for cid, inf in self.info.items():
            if cid == NARRATOR:
                continue
            exprs = {}
            for ab, cnt in sorted(inf.get("voices", {}).items(), key=lambda kv: -kv[1]):
                for nm, pth in (self.face_table.get(ab) or {}).items():
                    exprs.setdefault(nm, {"image": pth})
            if not exprs:
                for ab, tbl in self.face_table.items():
                    if self.face_table_name(ab) == inf["name"]:
                        for nm, pth in tbl.items():
                            exprs.setdefault(nm, {"image": pth})
            if exprs:
                self.chars[cid]["expressions"] = exprs
                self.chars[cid]["defaultExpression"] = sorted(exprs)[0]
        script = {"version": 1, "title": "EVE The Fatal Attraction", "language": "Japanese",
                  "characters": self.chars, "scenes": scenes, "route": [s["id"] for s in scenes]}
        self.stats["scenes"] = len(scenes)
        self.stats["runs"] = len(runs)
        self.stats["characters"] = len(self.chars)
        return script, runs


def sub_script(full: dict, scene_ids: list[str], title: str) -> dict:
    want = set(scene_ids)
    scenes = [s for s in full["scenes"] if s["id"] in want]
    used = {NARRATOR}
    for s in scenes:
        used.add(s.get("pov", ""))
        for ln in s["lines"]:
            if ln.get("speaker"):
                used.add(ln["speaker"])
    chars = {k: v for k, v in full["characters"].items() if k in used}
    return {"version": 1, "title": title, "language": "Japanese", "characters": chars, "scenes": scenes,
            "route": [s["id"] for s in scenes]}


def structural_check(script: dict) -> list[str]:
    """What `script.validate` would call an error, checked here when there is no CLI."""
    errs: list[str] = []
    chars = script.get("characters", {})
    seen_scene: set[str] = set()
    seen_line: set[str] = set()
    low: set[str] = set()
    for sc in script.get("scenes", []):
        if sc["id"] in seen_scene:
            errs.append(f"duplicate scene {sc['id']}")
        seen_scene.add(sc["id"])
        if sc.get("pov") and sc["pov"] not in chars and sc["pov"] != "ami":
            errs.append(f"{sc['id']}: pov {sc['pov']} unknown")
        for ln in sc.get("lines", []):
            i = ln["id"]
            if i in seen_line:
                errs.append(f"duplicate line {i}")
            seen_line.add(i)
            if i.lower() in low and i not in seen_line:
                errs.append(f"ids differ only in case: {i}")
            low.add(i.lower())
            if len(ln.get("text", "")) > 500:
                errs.append(f"{i}: text too long")
            if ln.get("speaker") and ln["speaker"] not in chars:
                errs.append(f"{i}: speaker {ln['speaker']} unknown")
    if [s["id"] for s in script.get("scenes", [])] != script.get("route", []):
        errs.append("route differs from scene order")
    return errs


DEFAULT_CLI = "G:/Gtemp/eve_ng/cli/filmcraft-cli.exe"


def cli_validate(cli: str, path: str) -> dict:
    """`filmcraft-cli exec script.validate` on one script: ok, error / warning counts by message."""
    try:
        p = subprocess.run([cli, "--compact", "exec", "script.validate", json.dumps({"path": path})],
                           capture_output=True, text=True, encoding="utf-8", timeout=600)
        res = json.loads(p.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return {"ran": False, "error": str(e)[:200]}
    msgs: collections.Counter = collections.Counter()
    errors = []
    for pr in res.get("problems", []):
        key = (pr.get("severity"), re.sub(r"\d+", "N", str(pr.get("message", "")))[:90])
        msgs[key] += 1
        if pr.get("severity") == "error" and len(errors) < 10:
            errors.append(pr)
    return {"ran": True, "ok": res.get("ok"), "errors": res.get("errors"), "stats": res.get("stats"),
            "problemKinds": [{"severity": k[0], "message": k[1], "count": c} for k, c in msgs.most_common(12)],
            "firstErrors": errors}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--route", default="E:/filmcraft_JPN/tfa_out/route/route.json")
    ap.add_argument("--out-dir", default="E:/filmcraft_JPN/tfa_out/script")
    ap.add_argument("--assets", default="E:/filmcraft_JPN/tfa_out/assets/index.json",
                    help="assets/index.json of the assets step (pictures, songs, movies); missing = scan the dump")
    ap.add_argument("--root", default="", help="the dump to scan (default: the route's dump)")
    ap.add_argument("--public-root", default="", help="dump root written into paths (default: the index's source_root)")
    ap.add_argument("--no-runs", action="store_true", help="only the whole script")
    ap.add_argument("--cli", default=DEFAULT_CLI, help="filmcraft-cli for script.validate ('' = structural check only)")
    a = ap.parse_args(argv)
    try:
        route = read_json(a.route)
        index = read_json(a.assets) if os.path.exists(a.assets) else {}
        root = a.root or str(route.get("dump", ""))
        if not os.path.isdir(root):
            for cand in ("E:/temp/PS_EVE_TFA解析データ", "G:/PS_EVE_TFA解析データ"):
                if os.path.isdir(cand):
                    root = cand
                    break
        public = a.public_root or str(index.get("source_root", "")) or root
        dump = Dump(root, public, index)
        conv = Converter(route, dump)
        script, runs = conv.convert()
    except ScriptError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    out = a.out_dir
    write_json(os.path.join(out, "tfa.fcscript.json"), script)
    index_rows = []
    if not a.no_runs:
        for i, r in enumerate(runs, 1):
            tag = r["scene"]
            name = f"tfa.r{i:03d}.{tag}.fcscript.json"
            title = f"{tag} {SIDE_NAMES.get(r['side'], '')} 第{r['day']}日".strip()
            write_json(os.path.join(out, "runs", name), sub_script(script, r["scenes"], title))
            index_rows.append({"run": i, "file": f"runs/{name}", "scene": r["scene"], "side": r["side"],
                               "day": r["day"], "scenes": r["scenes"], "lines": r["lines"],
                               "recorded": r["recorded"], "firstLine": r["first"], "lastLine": r["last"],
                               "interlude": r["interlude"],
                               "estimatedSeconds": round(r["lines"] * SECONDS_PER_LINE, 1)})
        write_json(os.path.join(out, "runs.json"), {"version": 1, "runs": index_rows})
    chars = {k: {**v, "id": k} for k, v in conv.info.items()}
    write_json(os.path.join(out, "characters.json"), {"version": 1, "characters": chars})
    st = dict(conv.stats)
    st["recordedShare"] = round(st.get("recorded", 0) / max(1, st.get("lines", 0)), 4)
    st["toSynthesize"] = st.get("lines", 0) - st.get("recorded", 0) - st.get("notSpoken", 0)
    st["voiceMissing"] = len(conv.voice_missing)
    st["voiceMissingExamples"] = sorted(set(conv.voice_missing))[:10]
    st["unresolved"] = dict(conv.unresolved)
    st["assets"] = "index" if index else "scan"
    st["estimatedSeconds"] = round(st.get("lines", 0) * SECONDS_PER_LINE, 1)
    errs = structural_check(script)
    st["structuralErrors"] = errs[:20]
    if a.cli and os.path.isfile(a.cli):
        st["validate"] = cli_validate(a.cli, os.path.join(out, "tfa.fcscript.json"))
        if not a.no_runs:
            bad = []
            for row in index_rows:
                v = cli_validate(a.cli, os.path.join(out, row["file"]))
                if not v.get("ran") or v.get("errors"):
                    bad.append({"file": row["file"], **{k: v.get(k) for k in ("errors", "firstErrors", "error")}})
            st["validateRuns"] = {"runs": len(index_rows), "withErrors": len(bad), "examples": bad[:5]}
    write_json(os.path.join(out, "stats.json"), st)
    print(json.dumps(st, ensure_ascii=False))
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
