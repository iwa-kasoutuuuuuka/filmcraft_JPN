#!/usr/bin/env python3
"""Make FilmCraft move the mouths and eyes drawn into the pictures of *EVE The Lost One*.

A post-step on any Lost One script (the whole one, an episode draft in `series\\`, an adapted
episode in `adapted\\`), reading the assets index and each scene's `sourceImage.member`:

    python tools/eve_lo/lo_mouth.py --in E:/filmcraft_JPN/lostone_out/series/lostone.ep01.fcscript.json \
        --out G:/Gtemp/lostone_work/ep01/lostone.ep01.mouth.fcscript.json

No engine change: a `tose` picture (the scene picture with mouth / eye parts, `assets/index.json`
`variants`) becomes, for each person whose mouth is in it, an expression of that person:
`image` = the full-frame picture, `openImage` / `vowelImages` = the same picture with that
person's mouth open (a, i, u, e, o), `blink` = the picture with the eyes closed. The picture is
also the scene's background, and with the build options written by `--options` (background fitted,
the sprite at the same scale, `kenBurns: false`) the sprite lies exactly on it: only the mouth of
the one speaking and the eyes change.

- Who is in a picture is read from a reference script (`--owners-from`, by default the whole
  play-through `script/lostone.fcscript.json`, so every episode binds the same way): the
  speakers of the lines shown over the picture, a recorded line counting three times; the
  protagonists (杏子, スネーク, who are mostly first person) only when nobody else speaks over it.
  One mouth: the top speaker. Two mouths: the picture's name when it names the two people
  (`10__S_K_` = 見城 left, 本部長 right), else the top speaker gets the larger (primary) mouth and
  the second the other one (confidence `low`, listed in the report).
- In a scene with a bound picture (`hideCharacters` becomes false), a line of a person in it gets
  `expression`; a line of anyone else gets `offscreen: true` (with `offscreenReason:
  "notInPicture"`): the picture stays as it is, mouths closed. Narration shows no sprite (the
  background is the same picture, so nothing changes but the blinking stops). A line already
  `offscreen` (`X の声`) stays so. Lines added by the editors (`lo-add-...`) are treated alike.
- Running it again on its own output gives the same result.

Writes `--out`, and with `--report` the bindings (picture, speakers, owners, confidence), with
`--options` the anime.build options for the frame size (default 1280x720).
Standard library only.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lo_to_script import NARRATOR, Assets, RouteError, norm, read_json, write_json  # noqa: E402

PROTAGONISTS = {"kyoko", "snake"}
# letters of the two-person picture names (`10__S_K_`, `26__Y_R_`, `38__m_p_`), read from which
# speakers talk over them: K 本部長 (甲野), S 見城, H まりな, Y 雄二, R 玲奈, M/m モニカ, p プリシア
NAME_LETTERS = {"K": "honbucho", "S": "kenjo", "H": "marina", "Y": "yuji", "R": "reina", "M": "monica",
                "m": "monica", "p": "prisia"}
OFF_REASON = "notInPicture"


def picture_speakers(script: dict) -> dict[str, collections.Counter]:
    """tose member -> speaker -> weight (recorded lines count three times)."""
    cand: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for sc in script.get("scenes", []):
        src = sc.get("sourceImage") or {}
        if src.get("kind") != "tose" or not src.get("member"):
            continue
        for ln in sc.get("lines", []):
            sp = ln.get("speaker")
            if not sp or sp == NARRATOR or ln.get("kind") == "direction":
                continue
            if ln.get("offscreen") and ln.get("offscreenReason") != OFF_REASON:
                continue
            cand[src["member"]][sp] += 3 if ln.get("voiceFile") else 1
    return cand


def owners_of(member: str, cnt: collections.Counter, assets: Assets, known: set[str]) -> dict | None:
    """The binding of one picture: {"owners": [(speaker, mouth_set or None)], ...} or None."""
    v = assets.image(member) or {}
    var = v.get("variants") or {}
    if not var.get("image"):
        return None
    ranked = [s for s, _ in cnt.most_common() if s not in PROTAGONISTS] or [s for s, _ in cnt.most_common()]
    others = [s for s, _ in cnt.most_common() if s in PROTAGONISTS and s not in ranked]
    sets = sorted(var.get("mouth_sets") or [], key=lambda m: (not m.get("primary"), m.get("part", 0)))
    who = (ranked + others)[:max(1, len(sets))]
    conf = "high" if len(sets) <= 1 and len(cnt) == 1 else "medium" if len(sets) <= 1 else "low"
    how = "speakers"
    if len(sets) == 2:
        names = [str(n) for n in (v.get("script_names") or [])]
        nm = next((n for n in names if len(n) == 8 and n[4] in NAME_LETTERS and n[6] in NAME_LETTERS), None)
        if nm:
            left, right = NAME_LETTERS[nm[4]], NAME_LETTERS[nm[6]]
            if left != right and left in known and right in known:
                sets = sorted(sets, key=lambda m: m.get("cx", 0))
                who, conf, how = [left, right], "medium", "name"
    pairs = [(sp, sets[k] if k < len(sets) else None) for k, sp in enumerate(who)]
    return {"var": var, "pairs": pairs, "confidence": conf, "how": how, "mouthSets": len(sets)}


def expression_for(var: dict, ms: dict | None, assets: Assets) -> tuple[str, dict]:
    image = str(var["image"])
    stem = os.path.splitext(os.path.basename(image))[0]
    expr: dict = {"image": norm(os.path.join(assets.dir, image))}
    if ms:
        files = ms.get("files") or {}
        if files.get("open"):
            expr["openImage"] = norm(os.path.join(assets.dir, str(files["open"])))
        vow = {x: norm(os.path.join(assets.dir, str(files[x]))) for x in "aiueo" if files.get(x)}
        if vow:
            expr["vowelImages"] = vow
    if var.get("blink"):
        expr["blink"] = norm(os.path.join(assets.dir, str(var["blink"])))
    return f"t_{stem}" + (f"_p{ms['part']}" if ms else ""), expr


def bind(script: dict, assets: Assets, reference: dict | None = None) -> dict:
    """Bind the pictures of `script` in place (owners read from `reference`, else the script)."""
    report: dict = {"pictures": {}, "stats": collections.Counter()}
    if not assets.present:
        return report
    chars = script.setdefault("characters", {})
    ref_chars = (reference or script).get("characters", {})
    cand = picture_speakers(reference or script)
    used = {(sc.get("sourceImage") or {}).get("member") for sc in script.get("scenes", [])
            if (sc.get("sourceImage") or {}).get("kind") == "tose"}
    owners: dict[str, dict[str, str]] = {}
    for member in sorted(m for m in used if m):
        b = owners_of(member, cand.get(member, collections.Counter()), assets, set(chars) | set(ref_chars))
        if not b or not cand.get(member):
            continue
        owners[member] = {}
        rec = {"speakers": dict(cand[member]), "mouthSets": b["mouthSets"], "confidence": b["confidence"],
               "how": b["how"], "owners": {}}
        for sp, ms in b["pairs"]:
            if sp not in chars:
                if sp not in ref_chars:
                    continue
                chars[sp] = {"name": ref_chars[sp].get("name", sp)}
            name, expr = expression_for(b["var"], ms, assets)
            chars[sp].setdefault("expressions", {})[name] = expr
            owners[member][sp] = name
            rec["owners"][sp] = {"expression": name, "part": ms.get("part") if ms else None,
                                 "side": ms.get("side") if ms else None, "cx": ms.get("cx") if ms else None,
                                 "primary": bool(ms and ms.get("primary"))}
        report["pictures"][member] = rec
        report["stats"][f"pictures_{b['confidence']}"] += 1
    for sc in script.get("scenes", []):
        src = sc.get("sourceImage") or {}
        own = owners.get(src.get("member", "")) if src.get("kind") == "tose" else None
        if not own:
            continue
        sc["hideCharacters"] = False
        report["stats"]["scenes"] += 1
        for ln in sc.get("lines", []):
            sp = ln.get("speaker")
            if not sp or sp == NARRATOR or ln.get("kind") == "direction":
                continue
            if ln.get("offscreen") and ln.get("offscreenReason") != OFF_REASON:
                continue  # heard, not seen (X の声)
            if sp in own:
                ln["expression"] = own[sp]
                ln.pop("offscreen", None)
                ln.pop("offscreenReason", None)
                report["stats"]["animatedLines"] += 1
            else:
                ln["offscreen"] = True
                ln["offscreenReason"] = OFF_REASON
                ln.pop("expression", None)
                report["stats"]["notInPictureLines"] += 1
    for ch in chars.values():
        ex = ch.get("expressions")
        if ex and ch.get("defaultExpression") not in ex:
            ch["defaultExpression"] = sorted(ex)[0]
    report["stats"] = dict(report["stats"])
    return report


def build_options(assets: Assets, width: int = 1280, height: int = 720) -> dict:
    """anime.build options that lay the sprites exactly on their background: the same scale as the
    fitted background, centred, and no push (a pushed background would slide under the sprite)."""
    w, h = 1024, 544
    for v in (assets.index.get("images", {}) or {}).values():
        vi = (v.get("variants") or {}).get("image") if isinstance(v, dict) and v.get("kind") == "tose" else None
        if not vi:
            continue
        try:
            with open(os.path.join(assets.dir, str(vi)), "rb") as fh:
                head = fh.read(24)
        except OSError:
            continue
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
            break
    scale = min(width / max(1, w), height / max(1, h)) * 100
    return {"width": width, "height": height, "fps": 24, "kenBurns": False, "spriteAlign": "center",
            "spriteScale": round(scale, 4), "backgroundFit": "fit", "closeUpCenter": True}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--in", dest="inp", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--assets", default="E:/filmcraft_JPN/lostone_out/assets/index.json")
    ap.add_argument("--owners-from", default="E:/filmcraft_JPN/lostone_out/script/lostone.fcscript.json",
                    help="the script whose lines decide who is in each picture ('' = the input itself)")
    ap.add_argument("--report", help="write the bindings here (JSON)")
    ap.add_argument("--options", help="write the anime.build options here (JSON)")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    a = ap.parse_args(argv)
    try:
        assets = Assets(a.assets)
        if not assets.present:
            print(f"error: {a.assets}: no assets index", file=sys.stderr)
            return 2
        script = read_json(a.inp)
        ref = read_json(a.owners_from) if a.owners_from and os.path.abspath(a.owners_from) != \
            os.path.abspath(a.inp) else None
    except RouteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if os.path.abspath(a.out) == os.path.abspath(a.inp):
        print("error: --out must not be the input", file=sys.stderr)
        return 2
    rep = bind(script, assets, ref)
    write_json(a.out, script)
    if a.report:
        write_json(a.report, rep)
    if a.options:
        write_json(a.options, build_options(assets, a.width, a.height))
    print(json.dumps(rep["stats"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
