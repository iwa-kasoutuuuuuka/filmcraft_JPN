#!/usr/bin/env python3
"""Turn the play-through of *EVE The Lost One* (`route.json` from `lo_route.py`) into FilmCraft scripts.

    python tools/eve_lo/lo_to_script.py --route E:/filmcraft_JPN/lostone_out/route/route.json \
        --out-dir E:/filmcraft_JPN/lostone_out/script

Writes, in `--out-dir`:

- `lostone.fcscript.json`: the whole play-through as one script ([docs/script.md](../../docs/script.md));
- `runs/lostone.rNNN.<scene>.fcscript.json`: one script per scene run (a stretch of the route in one
  game scene; the discs alternate, so a scene can come back in several runs), each one valid on its
  own; `runs.json` lists them (scene, side, day, lines, recorded lines, first and last line id, a
  rough length at 2.65 s a line);
- `characters.json`: every character id, its name, the name variants folded into it and the voice
  abbreviations (KYO, YUJ, ...) its recorded lines use, for the voice step;
- `stats.json`.

What becomes what:

- **Ids.** A line is `lo-<scene>-<address>` (the game shows each line once in the route, so this is
  unique and stays the same on every run); a movie is `...-mv`, an effect alone `...-se`. A script
  scene is `<scene>-<address of its first event>`.
- **Speakers.** `【name】` gives the speaker. `X の声` is folded into `X` with `offscreen: true`
  (the voice is heard, the person not seen). Main characters have readable ids (`kyoko`, `snake`,
  `yuji`, ...), the rest `c<6 hex of md5(name)>`, so ids do not move between runs. A line with no
  speaker is `kind: narration` spoken by `narrator`; its scene's `pov` is the protagonist of the side
  (杏子 / スネーク; in Disc 3 whoever speaks more in that game scene). A line wholly in （…） is a
  monologue.
- **Recordings.** A recorded line has the game's WAV as `voiceFile`; the others are synthesized.
  A recording with no text on screen (`　` + voice) gets the text `……`. A voice-slot name that is
  a sound (`tel_08`) becomes the line's `sfxName`. A line of punctuation only (no letter, digit or
  kana) without a recording is `spoken: false`. `《》` become `〈〉` (not ruby).
- **Pictures.** The scene's `background` is the picture the game shows (the first named picture of
  its last IMAGE). With `assets/index.json` present (`--assets`), it is resolved to a PNG (the
  upscaled `variant`, else the dump's PNG); without it, it is the placeholder
  `member:<disc>:<path>#<n>` that `resolve_members()` rewrites later (`--resolve-only` does that on
  existing scripts). The member always stays in `sourceImage` (with the index's `kind`: `tose`
  pictures have mouth / blink variants for the assets step). Every scene has `hideCharacters`
  (the people are drawn into the pictures).
- **Sound.** BGM: the scene's `bgm` is the song of `assets/index.json` (`bgm.by_number`), else the
  placeholder `bgm:<number>`; a scene starts where the playing song changes. SE names (no WAV in the
  dump) are written as `sfxName` on the next line or movie (a list when several come together).
  Waits add to the previous line's `pauseAfter` (at most 5 s).
- **Movies** are direction lines with `video` (the dump's MP4).
- **Dropped:** menus and choices (counted), the disc-swap hint lines (`meta` in the route).

Standard library only. The route and the dump are only read.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import sys

MAX_JSON = 256 * 1024 * 1024
MAX_PAUSE = 5.0
WAIT_FPS = 60.0
SECONDS_PER_LINE = 2.65
NARRATOR = "narrator"

MAIN_IDS = {
    "杏子": "kyoko", "SNAKE": "snake", "雄二": "yuji", "モニカ": "monica", "マイナ": "maina",
    "プリシア": "prisia", "本部長": "honbucho", "玲奈": "reina", "綾乃": "ayano", "ADONIS": "adonis",
    "まりな": "marina", "夏海": "natsumi", "氷室": "himuro", "大佐": "taisa", "おばちゃん": "obachan",
    "桜把": "sakuba", "ルカ": "ruka", "見城": "kenjo", "望月": "mochizuki", "工藤社長": "kudo",
    "女主人": "onnashujin", "小次郎": "kojiro", "大司教": "daishikyo", "瀬野尾": "senoo",
    "真弥子": "mayako", "庭師": "niwashi", "弥生": "yayoi",
}
PROTAGONIST_IDS = {"杏子": "kyoko", "スネーク": "snake"}
SIDE_NAMES = {"kyoko": "杏子編", "snake": "スネーク編", "disc3": "Lost One"}
# a line that says nothing: no letter, digit or kana / kanji
SAYS_SOMETHING_RE = re.compile(r"[0-9A-Za-z０-９Ａ-Ｚａ-ｚ\u3041-\u3096\u30a1-\u30fa\u4e00-\u9fff々〆ヵヶ]")
MONOLOGUE_RE = re.compile(r"^（[^（）]*）$")
DAY_RE = re.compile(r"(\d+)")


class RouteError(Exception):
    pass


def read_json(path: str) -> dict:
    try:
        if os.path.getsize(path) > MAX_JSON:
            raise RouteError(f"{path}: too large")
        with open(path, encoding="utf-8-sig") as fh:
            d = json.load(fh)
    except (OSError, ValueError) as e:
        raise RouteError(f"{path}: {e}") from e
    if not isinstance(d, dict):
        raise RouteError(f"{path}: not an object")
    return d


# ----------------------------------------------------------------------------------------- assets

class Assets:
    """`assets/index.json` of the assets step: member -> PNG, BGM number -> WAV. Missing = placeholders."""

    def __init__(self, index_path: str | None):
        self.index: dict = {}
        self.dir = ""
        self.dump = ""
        if index_path and os.path.exists(index_path):
            self.index = read_json(index_path)
            self.dir = os.path.dirname(os.path.abspath(index_path))
            self.dump = str(self.index.get("dump", ""))

    @property
    def present(self) -> bool:
        return bool(self.index)

    def image(self, member: str) -> dict | None:
        im = self.index.get("images", {})
        v = im.get(member) if isinstance(im, dict) else None
        return v if isinstance(v, dict) else None

    def image_path(self, member: str) -> str | None:
        v = self.image(member)
        if not v:
            return None
        if v.get("variant"):
            return norm(os.path.join(self.dir, str(v["variant"])))
        for k in ("png", "base_png"):
            if v.get(k):
                return norm(os.path.join(self.dump, str(v[k])))
        pngs = v.get("pngs")
        if isinstance(pngs, list) and pngs:
            return norm(os.path.join(self.dump, str(pngs[0])))
        return None

    def bgm_path(self, number) -> str | None:
        by = self.index.get("bgm", {}).get("by_number", {}) if self.present else {}
        v = by.get(str(number)) if isinstance(by, dict) else None
        if isinstance(v, dict) and v.get("wav"):
            return norm(os.path.join(self.dump, str(v["wav"])))
        return None


def norm(p: str) -> str:
    return p.replace("\\", "/")


def resolve_members(script: dict, assets: Assets) -> int:
    """Rewrite `member:` / `bgm:` placeholders of a script with the assets index; returns how many
    were resolved (the rest stay as placeholders)."""
    n = 0
    for sc in script.get("scenes", []):
        bg = sc.get("background")
        if isinstance(bg, str) and bg.startswith("member:"):
            p = assets.image_path(bg[len("member:"):])
            if p:
                sc["background"] = p
                n += 1
        bgm = sc.get("bgm")
        if isinstance(bgm, str) and bgm.startswith("bgm:"):
            p = assets.bgm_path(bgm[len("bgm:"):])
            if p:
                sc["bgm"] = p
                n += 1
        src = sc.get("sourceImage")
        if isinstance(src, dict) and src.get("member") and "kind" not in src:
            v = assets.image(src["member"])
            if v and v.get("kind"):
                src["kind"] = v["kind"]
    return n


# ----------------------------------------------------------------------------------------- people

def char_id(name: str) -> str:
    if name in MAIN_IDS:
        return MAIN_IDS[name]
    return "c" + hashlib.md5(name.encode("utf-8")).hexdigest()[:6]


def fold_name(name: str) -> tuple[str, bool]:
    """`杏子の声` -> (`杏子`, offscreen). A bare `声` or `男の声` stays as it is (who it is, is not said)."""
    if name.endswith("の声") and len(name) > 2:
        base = name[:-2]
        if base in MAIN_IDS:
            return base, True
    return name, False


# ----------------------------------------------------------------------------------------- convert

class Converter:
    def __init__(self, route: dict, assets: Assets, placeholders: bool):
        self.route = route
        self.assets = assets
        self.placeholders = placeholders or not assets.present
        self.chars: dict[str, dict] = {NARRATOR: {"name": "語り"}}
        self.char_info: dict[str, dict] = {NARRATOR: {"name": "語り", "variants": {}, "voices": {}, "lines": 0}}
        self.stats = collections.Counter()
        self.disc3_pov: dict[str, str] = {}
        self._disc3_povs()

    def _disc3_povs(self) -> None:
        cnt: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
        for e in self.route.get("events", []):
            if e.get("type") == "line" and e.get("side") == "disc3" and e.get("speaker") in ("杏子", "SNAKE"):
                cnt[e["scene"]][e["speaker"]] += 1
        for sc, c in cnt.items():
            self.disc3_pov[sc] = "kyoko" if c.get("杏子", 0) >= c.get("SNAKE", 0) else "snake"

    def pov(self, e: dict) -> str:
        if e.get("side") == "disc3":
            return self.disc3_pov.get(e.get("scene", ""), "kyoko")
        return PROTAGONIST_IDS.get(e.get("protagonist", ""), "kyoko" if e.get("side") == "kyoko" else "snake")

    def speaker(self, raw: str | None, voices: list[dict]) -> tuple[str, bool]:
        if raw is None:
            return NARRATOR, False
        base, off = fold_name(raw)
        cid = char_id(base)
        if cid not in self.chars:
            self.chars[cid] = {"name": base}
            self.char_info[cid] = {"name": base, "variants": {}, "voices": {}, "lines": 0}
        info = self.char_info[cid]
        info["lines"] += 1
        info["variants"][raw] = info["variants"].get(raw, 0) + 1
        for v in voices:
            if v.get("wav"):
                ab = str(v.get("name", ""))[:3]
                info["voices"][ab] = info["voices"].get(ab, 0) + 1
        return cid, off

    def background(self, images: list[dict]) -> tuple[str | None, dict | None]:
        if not images:
            return None, None
        member = str(images[0].get("member", ""))
        if not member:
            return None, None
        src = {"member": member, "name": images[0].get("name", "")}
        v = self.assets.image(member)
        if v and v.get("kind"):
            src["kind"] = v["kind"]
        if not self.placeholders:
            p = self.assets.image_path(member)
            if p:
                return p, src
            self.stats["imageUnresolved"] += 1
        return f"member:{member}", src

    def bgm(self, b: dict | None) -> str | None:
        if not b or b.get("no") is None:
            return None
        if not self.placeholders:
            p = self.assets.bgm_path(b["no"])
            if p:
                return p
        return f"bgm:{b['no']}"

    def convert(self) -> tuple[dict, list[dict]]:
        """The whole script and the list of runs (each: meta + its scene ids)."""
        events = [e for e in self.route.get("events", []) if isinstance(e, dict)]
        scenes: list[dict] = []
        runs: list[dict] = []
        cur_scene: dict | None = None
        cur_key = None
        run = None
        day_max = 0
        when_n = 0
        pending_se: list[str] = []
        pending_fade = False
        last_line: dict | None = None
        used_ids: set[str] = set()

        def uid(base: str) -> str:
            i, s = 1, base
            while s in used_ids:
                i += 1
                s = f"{base}-{i}"
            used_ids.add(s)
            return s

        def new_scene(e: dict, bg, src, bgm) -> dict:
            nonlocal day_max, when_n
            m = DAY_RE.search(str(e.get("day", "")))
            day = int(m.group(1)) if m else 0
            day_max = max(day_max, min(day, 99))
            when_n += 1
            sc = {"id": uid(f"{e['scene']}-{e.get('addr', '0000')}"),
                  "title": f"{e['scene']} {SIDE_NAMES.get(e.get('side', ''), '')} {e.get('day', '')}".strip(),
                  "pov": self.pov(e), "when": f"D{day_max:02d}-{when_n:05d}", "hideCharacters": True,
                  "lines": []}
            if bg:
                sc["background"] = bg
            if src:
                sc["sourceImage"] = src
            if bgm:
                sc["bgm"] = bgm
            sc["source"] = {"scene": e["scene"], "scen": e.get("scen", ""), "side": e.get("side", ""),
                            "disc": e.get("disc", ""), "day": e.get("day", "")}
            scenes.append(sc)
            return sc

        for e in events:
            t = e.get("type")
            if t in ("switch", "choice", "image", "bgImage", "bgm", "effect", "disc", "end"):
                if t == "choice":
                    self.stats["choicesDropped"] += 1
                if t == "image" and any(str(c).startswith("\\f") for c in e.get("ctrl", [])):
                    pending_fade = True
                continue
            if t == "scene":
                continue
            if t == "se":
                pending_se.append(str(e.get("name", "")))
                continue
            if t == "wait":
                if last_line is not None:
                    add = max(0.0, min(float(e.get("frames", 0)) / WAIT_FPS, MAX_PAUSE))
                    last_line["pauseAfter"] = round(min(MAX_PAUSE, last_line.get("pauseAfter", 0) + add), 2)
                continue
            if t not in ("line", "movie"):
                continue
            if t == "line" and e.get("meta"):
                self.stats["metaDropped"] += 1
                continue
            # where a script scene starts: a new game scene (run), picture or song
            bg, src = self.background(e.get("images", [])) if t == "line" else (None, None)
            bgm = self.bgm(e.get("bgm")) if t == "line" else None
            run_key = (e.get("scene"), e.get("side"))
            if run is None or run["key"] != run_key:
                run = {"key": run_key, "scene": e.get("scene"), "side": e.get("side"), "day": e.get("day", ""),
                       "scenes": [], "lines": 0, "recorded": 0, "first": None, "last": None}
                runs.append(run)
                cur_scene = None
            key = (bg, bgm) if t == "line" else cur_key
            if cur_scene is None or (t == "line" and key != cur_key):
                cur_scene = new_scene(e, bg if t == "line" else None, src, bgm)
                if pending_fade:
                    cur_scene["transition"] = "fade"
                    pending_fade = False
                run["scenes"].append(cur_scene["id"])
                cur_key = key
                last_line = None
            if t == "movie":
                mp4 = e.get("mp4")
                if not mp4:
                    self.stats["movieMissing"] += 1
                    continue
                ln = {"id": uid(f"lo-{e['scene']}-{e.get('addr', '0000')}-mv"), "kind": "direction",
                      "video": norm(str(mp4))}
                if pending_se:
                    ln["sfxName"] = pending_se[-1]
                    pending_se = []
                cur_scene["lines"].append(ln)
                last_line = None
                self.stats["movies"] += 1
                continue
            # a line
            voices = e.get("voices", []) or []
            cid, off = self.speaker(e.get("speaker"), voices)
            text = str(e.get("text", "")).replace("《", "〈").replace("》", "〉")
            wav = next((v.get("wav") for v in voices if v.get("wav")), None)
            sfx_voice = next((v.get("name") for v in voices if v.get("sfx")), None)
            if not text:
                text = "……"
                if wav:
                    self.stats["textlessRecorded"] += 1
            ln = {"id": uid(f"lo-{e['scene']}-{e.get('addr', '0000')}")}
            if cid == NARRATOR:
                ln["kind"] = "narration"
            elif MONOLOGUE_RE.match(text):
                ln["kind"] = "monologue"
            ln["speaker"] = cid
            ln["text"] = text
            if wav:
                ln["voiceFile"] = norm(str(wav))
                self.stats["recorded"] += 1
                run["recorded"] += 1
            elif not SAYS_SOMETHING_RE.search(text):
                ln["spoken"] = False
                self.stats["notSpoken"] += 1
            if off:
                ln["offscreen"] = True
            se = ([sfx_voice] if sfx_voice else []) + pending_se
            if se:
                ln["sfxName"] = se[0] if len(se) == 1 else se
            pending_se = []
            cur_scene["lines"].append(ln)
            last_line = ln
            run["lines"] += 1
            run["first"] = run["first"] or ln["id"]
            run["last"] = ln["id"]
            self.stats["lines"] += 1
        # scenes without lines (a movie alone keeps its direction line)
        scenes = [s for s in scenes if s["lines"]]
        keep = {s["id"] for s in scenes}
        for r in runs:
            r["scenes"] = [s for s in r["scenes"] if s in keep]
        runs = [r for r in runs if r["scenes"]]
        script = {"version": 1, "title": "EVE The Lost One", "language": "Japanese",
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


def write_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--route", default="E:/filmcraft_JPN/lostone_out/route/route.json")
    ap.add_argument("--out-dir", default="E:/filmcraft_JPN/lostone_out/script")
    ap.add_argument("--assets", default="E:/filmcraft_JPN/lostone_out/assets/index.json",
                    help="assets/index.json of the assets step (pictures and songs); missing = placeholders")
    ap.add_argument("--placeholders", action="store_true", help="keep member:/bgm: placeholders even with an index")
    ap.add_argument("--no-runs", action="store_true", help="only the whole script")
    ap.add_argument("--resolve-only", nargs="*", metavar="SCRIPT",
                    help="rewrite the placeholders of these existing scripts with --assets and stop")
    a = ap.parse_args(argv)
    try:
        assets = Assets(a.assets)
        if a.resolve_only is not None:
            if not assets.present:
                print(f"error: {a.assets}: no assets index", file=sys.stderr)
                return 2
            for p in a.resolve_only:
                s = read_json(p)
                n = resolve_members(s, assets)
                write_json(p, s)
                print(f"{p}: {n} placeholders resolved")
            return 0
        route = read_json(a.route)
        conv = Converter(route, assets, a.placeholders)
        script, runs = conv.convert()
    except RouteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    out = a.out_dir
    write_json(os.path.join(out, "lostone.fcscript.json"), script)
    index = []
    if not a.no_runs:
        for i, r in enumerate(runs, 1):
            name = f"lostone.r{i:03d}.{r['scene']}.fcscript.json"
            title = f"{r['scene']} {SIDE_NAMES.get(r['side'], '')} {r['day']}".strip()
            write_json(os.path.join(out, "runs", name), sub_script(script, r["scenes"], title))
            index.append({"run": i, "file": f"runs/{name}", "scene": r["scene"], "side": r["side"], "day": r["day"],
                          "scenes": r["scenes"], "lines": r["lines"], "recorded": r["recorded"],
                          "firstLine": r["first"], "lastLine": r["last"],
                          "estimatedSeconds": round(r["lines"] * SECONDS_PER_LINE, 1)})
        write_json(os.path.join(out, "runs.json"), {"version": 1, "runs": index})
    chars = {k: {**v, "id": k} for k, v in conv.char_info.items()}
    write_json(os.path.join(out, "characters.json"), {"version": 1, "characters": chars})
    st = dict(conv.stats)
    st["assets"] = "resolved" if not conv.placeholders else "placeholders"
    st["estimatedSeconds"] = round(st.get("lines", 0) * SECONDS_PER_LINE, 1)
    write_json(os.path.join(out, "stats.json"), st)
    print(json.dumps(st, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
