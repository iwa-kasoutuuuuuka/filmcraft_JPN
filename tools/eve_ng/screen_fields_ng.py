#!/usr/bin/env python3
"""Copy the new screen and sound fields of a fresh conversion into the adapted episodes of *EVE new generation*.

`ng_to_script.py` now writes `offscreen` (a speaker the game does not draw), `ambience` (the game's looping
ambience and loop effects, on their own track) and `mouth` (the game's recorded mouth openings). The 34
adapted episodes were cut, rewritten and bridged from an earlier conversion with the same scene and line
ids, so this tool takes those fields from the new conversion (the donor) by id and writes the episodes
into another folder; the adapted ones are only read:

    python tools/eve_ng/screen_fields_ng.py --root "G:/PS2_EVE_NG解析データ" \\
        --in E:/filmcraft_JPN/eve_ng_out/adapted34 --out E:/filmcraft_JPN/eve_ng_out/screen34

`--root` converts the dump in memory (`--offscreen line --env ambience --mouth inline`); `--donor FILE`
reads a conversion written before (`eve_ng.fcscript.json`, any `--mouth` mode) instead. What is written:

- **`offscreen`**: a line the donor has gets the donor's `offscreen` when its speaker is the donor's and
  the adaptation gave it no `expression` (a line the adapter chose to show stays shown). A line the
  adaptation added (`…-gNN`) or whose id the donor lacks, with a speaker other than the narrator, is
  off screen when the nearest line of the same speaker in the scene that the donor knows (before it,
  else after it) is off screen, or, when the speaker has no such line in the scene, when the game shows
  no picture of them in the scene at all. Nothing in a `hideCharacters` scene, on narration or on a
  direction.
- **`ambience`**: a scene gets the donor's; inside a scene, each line the donor knows plays what the donor
  plays at that line, so a start or stop on a line the adaptation cut moves to the next line kept in the
  scene. A change after the last line kept in a scene is dropped (the scene's end stops the loop anyway),
  and a scene cut as a whole loses nothing, since the next scene names what it starts with. A one-shot
  `sfx` the older conversion made of a loop (`環境音/env…`, `効果音/lse…`) is removed where the donor no
  longer has it (a direction left empty stays, with its id).
- **`mouth`**: every line with a `voiceFile` whose recording has mouth data, found by the recording's name,
  as `mouth/<voice>.mouth.json` beside the episode (only the recordings used; the mouths that never open
  share one file per length); `--mouth inline` writes the levels into the line, `--mouth none` nothing.
- **Screen fields the adaptation lacks**: a scene's `transition` / `hideCharacters` and a line's `slot` /
  `subCg` / `subCgAnchor` / `video` are filled from the donor only where the adapted episode has none;
  a different value in the episode is kept and counted.
- `--variants DIR` also puts the game's mouth pictures (`<sprite>_open.png`, `_a` … `_o`, `_closed`,
  written by `mouth_frames.py`) into the expressions with `sprite_variants_ng.py`
  (`--variants E:/filmcraft_JPN/eve_ng_out/sprites`); that tool can also be run on its own later.

A report (`screen_fields.report.json` in `--out`) counts what was written and what could not be, by
reason. Exit code 1 when an episode shares no line with the donor. Standard library only.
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
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_BYTES = 256 * 1024 * 1024
MAX_MOUTH_BYTES = 16 * 1024 * 1024
NARRATOR = "narrator"
LOOP_SFX_RE = re.compile(r"(環境音/env\d+|効果音/lse\d+)\.wav$", re.IGNORECASE)
SCENE_FILL = ("transition", "hideCharacters")
LINE_FILL = ("slot", "subCg", "subCgAnchor", "video")
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_\-]{1,80}\.mouth\.json$")


def load(path: str):
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return None
        with io.open(path, encoding="utf-8-sig") as f:
            s = json.load(f)
    except (OSError, ValueError, RecursionError):
        return None
    return s if isinstance(s, dict) else None


def scenes_of(script) -> list:
    sc = script.get("scenes") if isinstance(script, dict) else None
    return [s for s in sc if isinstance(s, dict)] if isinstance(sc, list) else []


def lines_of(scene) -> list:
    ls = scene.get("lines") if isinstance(scene, dict) else None
    return [x for x in ls if isinstance(x, dict)] if isinstance(ls, list) else []


def is_spoken_by(line: dict) -> str | None:
    """The speaker of a line that can be off screen (not narration, not a direction), else None."""
    if line.get("kind") in ("direction", "narration"):
        return None
    sp = line.get("speaker")
    if not isinstance(sp, str) or not sp or sp == NARRATOR:
        return None
    return sp


def voice_stem(path) -> str | None:
    if not isinstance(path, str) or not path:
        return None
    return os.path.splitext(os.path.basename(path.replace("\\", "/")))[0].lower() or None


def amb_key(a) -> object:
    """An ambience value as something comparable (None: nothing plays)."""
    if a is None or a == "":
        return None
    if isinstance(a, dict):
        f = a.get("file")
        if not isinstance(f, str) or not f:
            return None
        g = a.get("gainDb")
        return (f, g if isinstance(g, (int, float)) and not isinstance(g, bool) else None)
    if isinstance(a, str):
        return (a, None)
    return None


def amb_value(k) -> object:
    if k is None:
        return ""
    f, g = k
    return f if g is None else {"file": f, "gainDb": g}


class Donor:
    """The new conversion, indexed by scene and line id."""

    def __init__(self, script: dict, base_dir: str):
        self.base = base_dir
        self.scene: dict[str, dict] = {}
        self.line: dict[str, tuple[str, dict]] = {}
        self.amb_at: dict[str, object] = {}        # line id -> what plays at that line
        self.mouth_by_voice: dict[str, object] = {}
        self.pictured: dict[str, set] = {}          # scene id -> speakers the game shows in it
        self.characters = script.get("characters") if isinstance(script.get("characters"), dict) else {}
        for sc in scenes_of(script):
            sid = sc.get("id")
            if not isinstance(sid, str):
                continue
            self.scene[sid] = sc
            cur = amb_key(sc.get("ambience"))
            shown = self.pictured.setdefault(sid, set())
            for ln in lines_of(sc):
                lid = ln.get("id")
                if not isinstance(lid, str):
                    continue
                self.line[lid] = (sid, ln)
                if "ambience" in ln:
                    cur = amb_key(ln.get("ambience"))
                self.amb_at[lid] = cur
                if ln.get("expression") and isinstance(ln.get("speaker"), str):
                    shown.add(ln["speaker"])
                v = voice_stem(ln.get("voiceFile"))
                if v and ln.get("mouth") is not None:
                    self.mouth_by_voice.setdefault(v, ln["mouth"])

    def mouth_levels(self, m) -> dict | None:
        """The donor's `mouth` of a recording as {"fps", "levels"} (read from its file), or None."""
        if isinstance(m, dict):
            return m if isinstance(m.get("levels"), list) else None
        if not isinstance(m, str) or not m:
            return None
        p = m if os.path.isabs(m) else os.path.join(self.base, m)
        try:
            if os.path.getsize(p) > MAX_MOUTH_BYTES:
                return None
            with io.open(p, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError, RecursionError):
            return None
        return d if isinstance(d, dict) and isinstance(d.get("levels"), list) else None


def nearest_expression(lines: list, i: int, sp: str) -> tuple[str, object] | None:
    """(expression, slot) of the line of speaker `sp` with a picture nearest to line `i` (before first)."""
    order = list(range(i - 1, -1, -1)) + list(range(max(i + 1, 0), len(lines)))
    for j in order:
        ln = lines[j]
        if ln.get("speaker") == sp and isinstance(ln.get("expression"), str) and ln["expression"]:
            return ln["expression"], ln.get("slot")
    return None


def mouth_file_name(voice: str, levels: list) -> str:
    if not any(levels):
        return f"silent_{len(levels)}.mouth.json"
    name = f"{voice}.mouth.json"
    return name if SAFE_NAME_RE.match(name) else "v%08x.mouth.json" % (zlib.crc32(voice.encode("utf-8")) & 0xFFFFFFFF)


class Copier:
    def __init__(self, donor: Donor, out_dir: str, mouth: str = "sidecar"):
        self.d = donor
        self.out_dir = out_dir
        self.mouth_mode = mouth
        self.mouth_files: dict[str, list] = {}
        self.total = collections.Counter()
        self.failed = collections.Counter()

    # -------------------------------------------------------------------- one episode
    def episode(self, script: dict) -> dict:
        got = collections.Counter()
        fail = collections.Counter()
        known = 0
        for sc in scenes_of(script):
            sid = sc.get("id")
            dsc = self.d.scene.get(sid) if isinstance(sid, str) else None
            lines = lines_of(sc)
            known += sum(1 for ln in lines if ln.get("id") in self.d.line)
            if dsc is None:
                fail["scene not in the donor"] += 1
                # nothing to copy but the recordings' mouths; no off screen or ambience is guessed
                for ln in lines:
                    ln.pop("mouth", None)
                    if self.mouth_mode != "none" and ln.get("voiceFile") and ln.get("spoken") is not False:
                        self.mouth(ln, got, fail)
                continue
            # scene fields
            for f in SCENE_FILL:
                if f in dsc and f not in sc:
                    sc[f] = dsc[f]
                    got["scene." + f] += 1
                elif f in dsc and sc.get(f) != dsc[f]:
                    fail[f"scene.{f}: the episode's own value kept"] += 1
            amb = amb_key(dsc.get("ambience"))
            if amb is not None:
                sc["ambience"] = amb_value(amb)
                got["scene.ambience"] += 1
            else:
                sc.pop("ambience", None)
            self.lines(sc, dsc, lines, amb, got, fail)
        for k, v in got.items():
            self.total[k] += v
        for k, v in fail.items():
            self.failed[k] += v
        return {"known": known, "written": dict(sorted(got.items())), "notWritten": dict(sorted(fail.items()))}

    def lines(self, sc: dict, dsc: dict, lines: list, amb, got, fail) -> None:
        sid = sc.get("id")
        hidden = bool(sc.get("hideCharacters"))
        cur = amb
        # the ambience changes that the donor makes in this scene after the last line kept
        donor_ids = [ln.get("id") for ln in lines_of(dsc)]
        kept = {ln.get("id") for ln in lines}
        last_kept = max((i for i, x in enumerate(donor_ids) if x in kept), default=-1)
        for x in donor_ids[last_kept + 1:]:
            dl = self.d.line.get(x)
            if dl and "ambience" in dl[1]:
                fail["ambience: change after the last line kept in the scene (dropped)"] += 1
        # the off screen state of each speaker at each known line, for the lines the donor lacks
        known_off: list[tuple[int, str, bool]] = []
        for i, ln in enumerate(lines):
            d = self.d.line.get(ln.get("id"))
            if d and d[0] == sid:
                sp = is_spoken_by(d[1])
                if sp:
                    known_off.append((i, sp, bool(d[1].get("offscreen"))))
        for i, ln in enumerate(lines):
            lid = ln.get("id")
            d = self.d.line.get(lid)
            dl = d[1] if d and d[0] == sid else None
            # ambience: what the donor plays at this line
            ln.pop("ambience", None)
            if dl is not None:
                want = self.d.amb_at.get(lid)
                if want != cur:
                    ln["ambience"] = amb_value(want)
                    got["line.ambience " + ("start" if want else "stop")] += 1
                    if "ambience" not in dl:
                        got["line.ambience moved from a line cut"] += 1
                    cur = want
                # a loop the older conversion wrote as a one-shot
                sfx = ln.get("sfx")
                if isinstance(sfx, str) and LOOP_SFX_RE.search(sfx.replace("\\", "/")) and dl.get("sfx") != sfx:
                    del ln["sfx"]
                    got["line.sfx loop removed"] += 1
                    if ln.get("kind") == "direction" and not any(k in ln for k in ("video", "sfx", "subCg", "text")):
                        got["direction left without sfx"] += 1
                for f in LINE_FILL:
                    if f in dl and f not in ln:
                        ln[f] = dl[f]
                        got["line." + f] += 1
                    elif f in dl and ln.get(f) != dl[f]:
                        fail[f"line.{f}: the episode's own value kept"] += 1
            elif d is not None:
                fail["line of another scene of the donor (no ambience, screen from the speaker)"] += 1
            # offscreen
            ln.pop("offscreen", None)
            sp = is_spoken_by(ln)
            if sp and not hidden:
                off, why = self.offscreen(ln, dl, sp, i, known_off, sid)
                if off:
                    ln["offscreen"] = True
                    ln.pop("slot", None)
                    got["line.offscreen" + (" (decided: " + why + ")" if why else "")] += 1
                elif why.startswith("!"):
                    fail["offscreen: " + why[1:]] += 1
                elif (dl is None or dl.get("speaker") != sp) and not ln.get("expression"):
                    # shown, but with no picture of its own: the default picture may be another person's
                    # (a stand-in name such as 男 is used for several people), so take the picture of the
                    # speaker's nearest line in the scene
                    # (else the speaker's first picture in the donor's scene, whose lines may all be cut)
                    near = nearest_expression(lines, i, sp) or nearest_expression(lines_of(dsc), -1, sp)
                    if near:
                        ln["expression"] = near[0]
                        if near[1] is not None and "slot" not in ln:
                            ln["slot"] = near[1]
                        got["line.expression (an added line, from the speaker's nearest line)"] += 1
            # mouth
            ln.pop("mouth", None)
            if self.mouth_mode != "none" and ln.get("voiceFile") and ln.get("spoken") is not False:
                self.mouth(ln, got, fail)

    def offscreen(self, ln: dict, dl: dict | None, sp: str, i: int, known: list, sid: str) -> tuple[bool, str]:
        if ln.get("expression"):
            return False, "!the adaptation shows the speaker (expression)" if dl is not None and dl.get("offscreen") else ""
        if dl is not None:
            if dl.get("speaker") != sp:
                # the adapter gave the line to another speaker: decide as for a new line
                pass
            else:
                return bool(dl.get("offscreen")), ""
        before = [off for j, s, off in known if s == sp and j < i]
        if before:
            return before[-1], "the speaker's line before"
        after = [off for j, s, off in known if s == sp and j > i]
        if after:
            return after[0], "the speaker's line after"
        if sp in self.d.pictured.get(sid, set()):
            return False, ""
        return True, "the speaker is not shown in the scene"

    def mouth(self, ln: dict, got, fail) -> None:
        v = voice_stem(ln.get("voiceFile"))
        m = self.d.mouth_by_voice.get(v) if v else None
        if m is None:
            fail["mouth: no data for the recording"] += 1
            return
        lv = self.d.mouth_levels(m)
        if lv is None:
            fail["mouth: the donor's file is unreadable"] += 1
            return
        levels, fps = lv.get("levels"), lv.get("fps", 30)
        if self.mouth_mode == "inline":
            ln["mouth"] = {"fps": fps, "levels": levels}
        else:
            fn = mouth_file_name(v, levels)
            self.mouth_files.setdefault(fn, {"fps": fps, "levels": levels})
            ln["mouth"] = "mouth/" + fn
        got["line.mouth"] += 1

    def write_mouths(self) -> int:
        if not self.mouth_files:
            return 0
        d = os.path.join(self.out_dir, "mouth")
        os.makedirs(d, exist_ok=True)
        n = 0
        for fn, obj in sorted(self.mouth_files.items()):
            body = json.dumps(obj, separators=(",", ":")) + "\n"
            p = os.path.join(d, fn)
            try:
                with io.open(p, encoding="utf-8") as f:
                    if f.read() == body:
                        continue
            except OSError:
                pass
            with io.open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(body)
            n += 1
        return n


# ------------------------------------------------------------------------------------------ main

def convert_in_memory(root: str) -> dict:
    sys.path.insert(0, HERE)
    import ng_to_script as N  # noqa: E402
    a = N.Assets(root)
    c = N.Converter(a, root, env="ambience", offscreen="line", mouth="inline")
    s = c.convert(N.load_runs(root))
    return dict(s, scenes=N.strip_meta(s["scenes"]))


def rebase_script(script: dict, src: str, dst: str) -> None:
    """Every relative file path of an episode read from `src`, made relative to `dst` (pictures,
    sounds, `mouth` files, ambience, voice references)."""
    sys.path.insert(0, HERE)
    import sprite_variants_ng as SV  # noqa: E402
    SV.rebase_script(script, src, dst)


def write_json(path: str, obj) -> None:
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    os.replace(tmp, path)


def apply_variants(script: dict, variants: str, script_dir: str) -> dict:
    """The game's mouth pictures into the expressions (sprite_variants_ng.py; the burst error tool
    finds nothing in this game's flat folder)."""
    sys.path.insert(0, HERE)
    import sprite_variants_ng as SV  # noqa: E402
    sprites = SV.Sprites(variants)
    if sprites.problem:
        return {"error": sprites.problem}
    rep = SV.apply(script, sprites, script_dir)
    return dict(rep.get("counts", {}), notFilled=rep.get("notFilled", {}))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--root", help="the dump: convert it in memory as the donor")
    src.add_argument("--donor", help="a conversion written by ng_to_script.py (eve_ng.fcscript.json)")
    ap.add_argument("--in", dest="in_dir", default="E:/filmcraft_JPN/eve_ng_out/adapted34")
    ap.add_argument("--out", dest="out_dir", default="E:/filmcraft_JPN/eve_ng_out/screen34")
    ap.add_argument("--glob", default="eve_ng.ep*.fcscript.json")
    ap.add_argument("--mouth", choices=("sidecar", "inline", "none"), default="sidecar")
    ap.add_argument("--variants", help="also put the mouth pictures found here into the expressions (sprite_variants_ng.py)")
    a = ap.parse_args(argv)
    in_dir, out_dir = os.path.abspath(a.in_dir), os.path.abspath(a.out_dir)
    if os.path.normcase(in_dir) == os.path.normcase(out_dir):
        print("--out must differ from --in (the adapted episodes are only read)", file=sys.stderr)
        return 2
    if a.root:
        try:
            donor_script = convert_in_memory(a.root)
        except Exception as e:  # the converter's DumpError and anything a broken dump causes
            print(f"error: cannot convert {a.root}: {e}", file=sys.stderr)
            return 2
        base = a.root
    else:
        donor_script = load(a.donor)
        if donor_script is None:
            print(f"error: cannot read {a.donor}", file=sys.stderr)
            return 2
        base = os.path.dirname(os.path.abspath(a.donor))
    donor = Donor(donor_script, base)
    files = sorted(glob.glob(os.path.join(in_dir, a.glob)))
    if not files:
        print(f"error: no {a.glob} in {in_dir}", file=sys.stderr)
        return 2
    os.makedirs(out_dir, exist_ok=True)
    cp = Copier(donor, out_dir, a.mouth)
    report = {"in": in_dir, "out": out_dir, "donor": a.donor or f"in memory from {a.root}", "episodes": {}}
    rc = 0
    outputs = []
    for f in files:
        s = load(f)
        name = os.path.basename(f)
        if s is None:
            report["episodes"][name] = {"error": "unreadable"}
            rc = 1
            continue
        rebase_script(s, in_dir, out_dir)
        r = cp.episode(s)
        if not r["known"]:
            report["episodes"][name] = {"error": "no line of the donor", **r}
            rc = 1
            continue
        if a.variants:
            r["variants"] = apply_variants(s, a.variants, out_dir)
        outputs.append((os.path.join(out_dir, name), s))
        report["episodes"][name] = r
    if rc:
        write_json(os.path.join(out_dir, "screen_fields.report.json"), report)
        print("error: some episodes could not be done; nothing written but the report", file=sys.stderr)
        return rc
    for p, s in outputs:
        write_json(p, s)
    report["mouthFiles"] = len(cp.mouth_files)
    report["mouthFilesWritten"] = cp.write_mouths()
    report["written"] = dict(sorted(cp.total.items()))
    report["notWritten"] = dict(sorted(cp.failed.items()))
    write_json(os.path.join(out_dir, "screen_fields.report.json"), report)
    print(json.dumps({"episodes": len(outputs), "written": report["written"], "notWritten": report["notWritten"],
                      "mouthFiles": report["mouthFiles"]}, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
