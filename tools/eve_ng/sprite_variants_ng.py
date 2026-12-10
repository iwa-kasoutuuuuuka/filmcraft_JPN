#!/usr/bin/env python3
"""Put the game's own mouth pictures of *EVE new generation* into the expressions of its scripts.

    python tools/eve_ng/sprite_variants_ng.py --in E:/filmcraft_JPN/eve_ng_out/screen34 \\
        --out E:/filmcraft_JPN/eve_ng_out/anime34 [--sprites E:/filmcraft_JPN/eve_ng_out/sprites]

`mouth_frames.py` cuts the game's three mouth frames of every standing picture `bsNNNNN.png` into
whole sprites, written flat into one folder with a manifest `mouth_frames.json`:

    bsNNNNN_closed.png   the closed frame
    bsNNNNN_open.png     the half open frame              -> expressions.<name>.openImage
    bsNNNNN_a.png ...    a o: the widest frame; i u e: the half open one -> expressions.<name>.vowelImages

(`tools/eve_burst/sprite_variants.py` looks for `<variants>/<code>/<base>_<kind>.png` and finds
nothing in this flat folder, hence this tool.) For every expression of every character (the stand-in
names such as a nameless "man" included: the converter gives the sprite the game draws to the
speaker who talks, so their expressions are the real person's pictures) whose `image` is a sprite
`bsNNNNN.png` (or an already applied `bsNNNNN_closed.png`):

- `openImage` and `vowelImages` are set to the pictures that exist;
- `image` becomes `_closed` when the manifest says frame 0, the mouth drawn into the sprite, is not
  the closed one (`frame0_is_closed: false`: the sprite is drawn with an open or smiling mouth, and
  its strip runs open -> closed). Otherwise the sprite stays as it is (`_closed` is the same picture);
- a strip whose order the manifest marks `rank_uncertain` keeps the order 0, 1, 2 that
  `mouth_frames.py` gave it and is filled the same way; `--skip-uncertain` leaves those expressions
  untouched instead;
- a sprite whose manifest status is `failed`, or that is not in the manifest, or whose files are
  missing, is left as it is and counted.

Fields already set (`openImage`, `vowelImages`) are kept unless `--overwrite`. There is no blink in
the dump, so `blink` is never written. Paths are written absolute (`--paths relative`: relative to
the output folder). The input is only read: `--out` must be another folder; every relative path of
an episode (pictures, sounds, `mouth` files, ambience) is rewritten so that it still points at the
same file from there. `--in` is a folder (with `--glob`) or one script.

A report (`sprite_variants.report.json` in `--out`, or `--report`) counts, per episode and in all,
what was filled and what was not, by reason. Standard library only; the scripts, the manifest and
the folder are treated as hostile (sizes, counts and names are capped).
"""

from __future__ import annotations

import argparse
import collections
import glob
import io
import json
import os
import re
import sys

MAX_BYTES = 256 * 1024 * 1024
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_SPRITES = 20_000
MAX_DIR_ENTRIES = 200_000
DEFAULT_SPRITES = "E:/filmcraft_JPN/eve_ng_out/sprites"
MANIFEST = "mouth_frames.json"
VOWELS = ("a", "i", "u", "e", "o")
BASE_RE = re.compile(r"^(bs\d{4,7})(?:_closed)?$", re.IGNORECASE)
OK_STATUS = ("ok", "low")
# the fields that hold a file, per level of the script
EXPR_FILES = ("image", "openImage", "blink")
SCENE_FILES = ("background", "bgm")
LINE_FILES = ("voiceFile", "sfx", "video", "subCg", "mouth")


def load(path: str, limit: int = MAX_BYTES):
    try:
        if os.path.getsize(path) > limit:
            return None
        with io.open(path, encoding="utf-8-sig") as f:
            s = json.load(f)
    except (OSError, ValueError, RecursionError):
        return None
    return s if isinstance(s, dict) else None


def write_json(path: str, obj) -> None:
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    os.replace(tmp, path)


# ------------------------------------------------------------------------------------------ paths

def is_relative(p) -> bool:
    return isinstance(p, str) and bool(p) and not os.path.isabs(p) and not re.match(r"^[A-Za-z]:", p) \
        and not p.startswith(("/", "\\"))


def rebase(p, src: str, dst: str):
    """A path relative to folder `src` as one relative to folder `dst` (others as they are)."""
    if not is_relative(p):
        return p
    full = os.path.normpath(os.path.join(src, p))
    try:
        return os.path.relpath(full, dst).replace("\\", "/")
    except ValueError:  # another drive
        return full.replace("\\", "/")


def rebase_ambience(a, src: str, dst: str):
    if isinstance(a, dict) and isinstance(a.get("file"), str):
        return dict(a, file=rebase(a["file"], src, dst))
    return rebase(a, src, dst) if isinstance(a, str) else a


def rebase_script(script: dict, src: str, dst: str) -> int:
    """Every relative file path of an episode read from folder `src`, made relative to `dst`;
    returns how many were changed."""
    if os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(dst)):
        return 0
    n = 0

    def fix(d: dict, keys) -> None:
        nonlocal n
        for k in keys:
            if k in d:
                v = rebase_ambience(d[k], src, dst) if k == "ambience" else rebase(d[k], src, dst)
                if v != d[k]:
                    d[k] = v
                    n += 1

    chars = script.get("characters")
    for ch in chars.values() if isinstance(chars, dict) else []:
        if not isinstance(ch, dict):
            continue
        ex = ch.get("expressions")
        for e in ex.values() if isinstance(ex, dict) else []:
            if not isinstance(e, dict):
                continue
            fix(e, EXPR_FILES)
            if isinstance(e.get("vowelImages"), dict):
                vi = {k: rebase(v, src, dst) for k, v in e["vowelImages"].items()}
                n += sum(1 for k in vi if vi[k] != e["vowelImages"][k])
                e["vowelImages"] = vi
        v = ch.get("voice")
        if isinstance(v, dict):
            fix(v, ("refAudio",))
            st = v.get("styles")
            for sv in st.values() if isinstance(st, dict) else []:
                if isinstance(sv, dict):
                    fix(sv, ("refAudio",))
    scenes = script.get("scenes")
    for sc in scenes if isinstance(scenes, list) else []:
        if not isinstance(sc, dict):
            continue
        fix(sc, SCENE_FILES + ("ambience",))
        lines = sc.get("lines")
        for ln in lines if isinstance(lines, list) else []:
            if not isinstance(ln, dict):
                continue
            fix(ln, LINE_FILES + ("ambience",))
    return n


# ------------------------------------------------------------------------------------------ sprites

class Sprites:
    """The flat folder of mouth pictures and its manifest."""

    def __init__(self, folder: str):
        self.dir = os.path.abspath(folder)
        self.files: set[str] = set()
        self.entry: dict[str, dict] = {}
        self.problem: str | None = None
        try:
            with os.scandir(self.dir) as it:
                for i, de in enumerate(it):
                    if i >= MAX_DIR_ENTRIES:
                        break
                    if de.is_file() and de.name.lower().endswith(".png"):
                        self.files.add(de.name.lower())
        except OSError as e:
            self.problem = f"cannot list {self.dir}: {e}"
            return
        m = load(os.path.join(self.dir, MANIFEST), MAX_MANIFEST_BYTES)
        if m is None:
            self.problem = f"no readable {MANIFEST} in {self.dir}"
            return
        sp = m.get("sprites")
        items = sp.values() if isinstance(sp, dict) else sp if isinstance(sp, list) else []
        for i, e in enumerate(items):
            if i >= MAX_SPRITES:
                break
            if isinstance(e, dict) and isinstance(e.get("base"), str) and BASE_RE.match(e["base"]):
                self.entry.setdefault(e["base"].lower(), e)

    def has(self, name: str) -> bool:
        return name.lower() in self.files

    def path(self, name: str, style: str, out_dir: str) -> str:
        full = os.path.join(self.dir, name)
        if style == "relative":
            try:
                return os.path.relpath(full, out_dir).replace("\\", "/")
            except ValueError:
                pass
        return full.replace("\\", "/")


def base_of(image) -> str | None:
    """`.../bs00300.png` -> `bs00300` (also from an already applied `bs00300_closed.png`)."""
    if not isinstance(image, str) or not image or len(image) > 4096:
        return None
    stem = os.path.splitext(os.path.basename(image.replace("\\", "/")))[0]
    m = BASE_RE.match(stem)
    return m.group(1).lower() if m else None


def frame0_closed(e: dict) -> bool:
    """Whether the sprite as drawn has the closed mouth (the manifest's verdict; its frame order else)."""
    f = e.get("frame0_is_closed")
    if isinstance(f, bool):
        return f
    fo = e.get("frame_order")
    return not (isinstance(fo, list) and fo and fo[0] != 0)


def apply(script: dict, sprites: Sprites, out_dir: str, *, overwrite: bool = False,
          skip_uncertain: bool = False, paths: str = "absolute") -> dict:
    """Fill every expression of the script that has mouth pictures; returns the counts."""
    got = collections.Counter()
    why = collections.Counter()
    names: dict[str, set] = collections.defaultdict(set)
    chars = script.get("characters")
    for ch in chars.values() if isinstance(chars, dict) else []:
        ex = ch.get("expressions") if isinstance(ch, dict) else None
        for e in ex.values() if isinstance(ex, dict) else []:
            if not isinstance(e, dict):
                continue
            got["expressions"] += 1
            base = base_of(e.get("image"))
            if base is None:
                why["not a bsNNNNN sprite"] += 1
                stem = os.path.splitext(os.path.basename(str(e.get("image") or "")))[0][:40]
                names["not a bsNNNNN sprite"].add(stem)
                continue
            m = sprites.entry.get(base)
            if m is None:
                why["not in the manifest"] += 1
                names["not in the manifest"].add(base)
                continue
            if m.get("status") not in OK_STATUS:
                why[f"manifest status {str(m.get('status'))[:20]}"] += 1
                names["status"].add(base)
                continue
            if m.get("rank_uncertain") is True:
                if skip_uncertain:
                    why["frame order uncertain (skipped)"] += 1
                    names["uncertain"].add(base)
                    continue
                got["frame order uncertain (filled as 0, 1, 2)"] += 1
            if not (sprites.has(f"{base}_open.png") and sprites.has(f"{base}_closed.png")):
                why["mouth pictures missing"] += 1
                names["missing"].add(base)
                continue
            filled = False
            if overwrite or not e.get("openImage"):
                e["openImage"] = sprites.path(f"{base}_open.png", paths, out_dir)
                filled = True
            else:
                got["openImage already set (kept)"] += 1
            vi = {k: sprites.path(f"{base}_{k}.png", paths, out_dir) for k in VOWELS if sprites.has(f"{base}_{k}.png")}
            if vi:
                if overwrite or not e.get("vowelImages"):
                    e["vowelImages"] = vi
                    filled = True
                else:
                    got["vowelImages already set (kept)"] += 1
                if len(vi) < len(VOWELS):
                    got["vowelImages incomplete"] += 1
            if not frame0_closed(m):
                closed = sprites.path(f"{base}_closed.png", paths, out_dir)
                if e.get("image") != closed:
                    e["image"] = closed
                    got["image replaced by _closed (sprite drawn with an open mouth)"] += 1
                    filled = True
            if filled:
                got["filled"] += 1
    return {"counts": dict(sorted(got.items())), "notFilled": dict(sorted(why.items())),
            "names": {k: sorted(v)[:40] for k, v in sorted(names.items())}}


# ------------------------------------------------------------------------------------------ main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--in", dest="inp", required=True, help="a folder of scripts (see --glob) or one script")
    ap.add_argument("--out", required=True, help="the folder to write into (not the input folder)")
    ap.add_argument("--sprites", default=DEFAULT_SPRITES, help="the flat folder of mouth_frames.py (with its manifest)")
    ap.add_argument("--glob", default="*.fcscript.json")
    ap.add_argument("--overwrite", action="store_true", help="replace openImage / vowelImages already set")
    ap.add_argument("--skip-uncertain", action="store_true", help="leave the sprites whose frame order is uncertain")
    ap.add_argument("--paths", choices=("absolute", "relative"), default="absolute")
    ap.add_argument("--report", help="the report (default <out>/sprite_variants.report.json)")
    a = ap.parse_args(argv)
    inp = os.path.abspath(a.inp)
    out_dir = os.path.abspath(a.out)
    if os.path.isdir(inp):
        in_dir = inp
        files = sorted(glob.glob(os.path.join(inp, a.glob)))
    elif os.path.isfile(inp):
        in_dir = os.path.dirname(inp)
        files = [inp]
    else:
        print(f"error: {inp} does not exist", file=sys.stderr)
        return 2
    if os.path.normcase(in_dir) == os.path.normcase(out_dir):
        print("error: --out must differ from the folder of --in (the input is only read)", file=sys.stderr)
        return 2
    if not files:
        print(f"error: no {a.glob} in {inp}", file=sys.stderr)
        return 2
    sprites = Sprites(a.sprites)
    if sprites.problem:
        print(f"error: {sprites.problem}", file=sys.stderr)
        return 2
    os.makedirs(out_dir, exist_ok=True)
    report = {"in": inp, "out": out_dir, "sprites": sprites.dir, "manifestSprites": len(sprites.entry),
              "options": {"overwrite": a.overwrite, "skipUncertain": a.skip_uncertain, "paths": a.paths}, "episodes": {}}
    total, total_not = collections.Counter(), collections.Counter()
    rc = 0
    for f in files:
        name = os.path.basename(f)
        s = load(f)
        if s is None:
            report["episodes"][name] = {"error": "unreadable"}
            rc = 1
            continue
        moved = rebase_script(s, in_dir, out_dir)
        r = apply(s, sprites, out_dir, overwrite=a.overwrite, skip_uncertain=a.skip_uncertain, paths=a.paths)
        r["pathsRebased"] = moved
        write_json(os.path.join(out_dir, name), s)
        report["episodes"][name] = r
        total.update(r["counts"])
        total_not.update(r["notFilled"])
    report["counts"] = dict(sorted(total.items()))
    report["notFilled"] = dict(sorted(total_not.items()))
    write_json(a.report or os.path.join(out_dir, "sprite_variants.report.json"), report)
    print(json.dumps({"episodes": len(files), "counts": report["counts"], "notFilled": report["notFilled"]}, ensure_ascii=True))
    return rc


if __name__ == "__main__":
    sys.exit(main())
