#!/usr/bin/env python3
"""Index the images, movies, BGM and SFX of EVE The Lost One for the FilmCraft series (read-only on the dump).

    python tools/eve_lo/lo_assets.py index      # writes <OUT>/index.json (no pictures)
    python tools/eve_lo/lo_assets.py variants   # index + the full-size scene / mouth / blink PNGs in <OUT>/scenes
    python tools/eve_lo/lo_assets.py check      # every IMAGE/BG_IMAGE/MOVIE/BGM_LOAD/SE of every script resolves; alignment

<OUT> = E:/filmcraft_JPN/lostone_out/assets. Member keys of index.json are exactly the strings the disassembled scripts
print (`disc1:SCEN000/SCEN000.BIN#1`, `disc2:PRG/PRG.BIN#15`). The game's pictures never go into the repo.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lo_common import DUMP, OUT, TMP, parse_member, parse_scripts  # noqa: E402
from lo_lib import (Image, Resolver, paste_boxes, analyze_tose, index_bgm, index_movies, index_sfx, png_info,  # noqa: E402
                    rel, scene_disc, upscale)

UPSCALE_DEFAULT = ("lanczos", 4)


def usage_table(S):
    """member key -> script names, number of uses, scenes."""
    use = {}
    for scene, addr, op, name, idx, mem in S["image"]:
        if not mem:
            continue
        e = use.setdefault(mem, {"script_names": [], "uses": 0, "scenes": [], "ops": []})
        if name not in e["script_names"]:
            e["script_names"].append(name)
        e["uses"] += 1
        sc = "_".join(scene.split("_")[:2])
        if sc not in e["scenes"]:
            e["scenes"].append(sc)
        if op not in e["ops"]:
            e["ops"].append(op)
    return use


def vname(tag: str, num: int) -> str:
    return f"{tag}_{num:04d}"


def tose_variants(base, parts, tag, num, outdir, mode, factor, write):
    """Full-size variants of one Tose scene (all the same size as the base); returns the index record.

    <name>.png        the base picture (mouth as the game draws it at rest)
    <name>_blink.png  base with every usable eye part on its closed frame
    <name>_a/_i/_u/_e/_o.png  base with the primary mouth part on the frame of that vowel
    <name>_m<part>_<v>.png    the same for the other mouth parts (other characters of a two-shot)
    """
    name = vname(tag, num)
    rec = {"image": f"scenes/{name}.png", "blink": None, "mouth_sets": []}

    ai = mode == "esrgan"
    base_up = upscale(base, mode, factor) if (write and ai) else None

    def save(img, fname, boxes=None):
        if write:
            os.makedirs(outdir, exist_ok=True)
            up = upscale(img, mode, factor)
            if ai and boxes:
                up = paste_boxes(base_up, up, boxes, factor)
            up.save(os.path.join(outdir, fname), compress_level=3)

    save(base, f"{name}.png")
    eyes = [p for p in parts if p["role"] == "eye" and p["confidence"] in ("high", "medium") and p.get("part_png")]
    if eyes:
        im = base.copy().convert("RGB")
        for p in eyes:
            part = Image.open(os.path.join(DUMP, p["part_png"])).convert("RGBA")
            j = p["eye_closed_frame"] - 1
            fr = part.crop((0, j * p["frame_h"], p["w"], (j + 1) * p["frame_h"]))
            im.paste(fr, (p["x"], p["y"]), fr)
        save(im, f"{name}_blink.png", [(p["x"], p["y"], p["w"], p["frame_h"]) for p in eyes])
        rec["blink"] = f"scenes/{name}_blink.png"
        rec["blink_parts"] = [p["part"] for p in eyes]
    mouths = [p for p in parts if p["role"] == "mouth" and p.get("part_png")]
    if mouths:
        primary = max(mouths, key=lambda p: (p["area"], -p["x"]))
        for p in sorted(mouths, key=lambda p: p["x"]):
            part = Image.open(os.path.join(DUMP, p["part_png"])).convert("RGBA")
            files = {}
            for v, k in p["mouth_frames"].items():
                if v == "closed":
                    continue
                j = k - 1
                fr = part.crop((0, j * p["frame_h"], p["w"], (j + 1) * p["frame_h"]))
                im = base.copy().convert("RGB")
                im.paste(fr, (p["x"], p["y"]), fr)
                fn = f"{name}_{v}.png" if p is primary else f"{name}_m{p['part']}_{v}.png"
                save(im, fn, [(p["x"], p["y"], p["w"], p["frame_h"])])
                files[v] = f"scenes/{fn}"
            files["open"] = files["o"]  # openImage = the `o` picture (round, half open)
            cx = p["cx"]
            rec["mouth_sets"].append({
                "part": p["part"], "primary": p is primary, "x": p["x"], "y": p["y"], "w": p["w"], "h": p["frame_h"],
                "cx": cx, "side": "left" if cx < 100 else "right" if cx > 156 else "center", "files": files})
    return rec


def build(mode, factor, write_variants=False, limit=None):
    R = Resolver()
    S = parse_scripts()
    use = usage_table(S)
    out = {"schema": 1, "generated_by": "tools/eve_lo/lo_assets.py", "dump": DUMP,
           "upscale": {"mode": mode, "factor": factor},
           "notes": {"paths": "png/mp4/wav/part_png are relative to `dump`; variant paths ('scenes/...') are relative to the folder of index.json",
                     "keys": "`images` keys are the member strings printed by the disassembled scripts"}}
    images, unresolved_images, tose_done = {}, [], {}
    outdir = os.path.join(TMP, "scenes_ai" if mode == "esrgan" else "scenes")  # staged on the RAM disk, then copied (writes to E: take ~2 s per file)
    keys = sorted(use, key=lambda k: parse_member(k))
    for key in keys:
        r = R.resolve(key)
        u = use[key]
        if not r:
            unresolved_images.append(key)
            images[key] = {"kind": "missing", **u}
            continue
        e = {"canonical": r["canonical"], **u}
        if r["kind"] == "scene":
            fn = os.path.basename(r["png"])
            e.update(kind="scene", png=rel(r["png"]), size=list(png_info(r["png"])[0]),
                     variant=f"scenes/{vname(fn[:7], int(fn[8:12]))}.png")
        elif r["kind"] == "system":
            e.update(kind="frame" if any("EVSFRM" in os.path.basename(p) for p in r["pngs"]) else "system",
                     pngs=[rel(p) for p in r["pngs"]], size=list(png_info(r["pngs"][0])[0]))
        else:
            ck = (r["tag"], r["num"])
            if ck not in tose_done:
                canon = f"{scene_disc(r['tag'])}:{r['tag']}/{r['tag']}.BIN#{r['num']}"
                base, rebuilt, parts = analyze_tose(R, canon, r["tose"])
                tose_done[ck] = (base, rebuilt, parts, canon, r["tose"])
            base, rebuilt, parts, canon, t = tose_done[ck]
            e.update(kind="tose", size=list(base.size) if base else None,
                     base_png=rel(t["base"]) if t["base"] else None, base_rebuilt_from_composites=rebuilt,
                     parts=parts,
                     has_mouth=any(p["role"] == "mouth" for p in parts),
                     has_blink=any(p["role"] == "eye" and p["confidence"] in ("high", "medium") for p in parts),
                     variant=f"scenes/{vname(*ck)}.png")
        images[key] = e
    # variants: one record per Tose scene, shared by every key with that content
    recs = {}
    for n, (ck, (base, rebuilt, parts, canon, t)) in enumerate(sorted(tose_done.items())):
        if limit and n >= limit:
            break
        recs[canon] = tose_variants(base, parts, ck[0], ck[1], outdir, mode, factor, write_variants)
    for e in images.values():
        if e.get("kind") == "tose" and e["canonical"] in recs:
            e["variants"] = recs[e["canonical"]]
    if write_variants:
        seen = set()
        for e in images.values():
            if e.get("kind") == "scene" and e["variant"] not in seen:
                seen.add(e["variant"])
                os.makedirs(outdir, exist_ok=True)
                upscale(Image.open(os.path.join(DUMP, e["png"])).convert("RGB"), mode, factor).save(
                    os.path.join(outdir, os.path.basename(e["variant"])), compress_level=3)
        # system pictures (PRG screens, game window frames): AI/Lanczos too, 320x240 -> x4
        for e in images.values():
            if e.get("kind") in ("system", "frame"):
                e["variants_png"] = []
                for pth in e["pngs"]:
                    fn = "SYS_" + os.path.splitext(os.path.basename(pth))[0].split("_")[2] + "_" + str(len(e["variants_png"])) + ".png"
                    upscale(Image.open(os.path.join(DUMP, pth)).convert("RGB"), mode, factor).save(os.path.join(outdir, fn), compress_level=3)
                    e["variants_png"].append(f"scenes/{fn}")
        publish_staged(outdir)
    out["images"] = images
    out["movies"], un_movies = index_movies(S)
    out["bgm"], un_bgm = index_bgm(S)
    out["sfx"] = index_sfx(S)
    out["unresolved"] = {"images": unresolved_images, "movies": un_movies, "bgm": un_bgm,
                         "sfx_without_audio": sorted(out["sfx"]["script_se_names"])}
    tp = [p for v in tose_done.values() for p in v[2]]
    out["stats"] = {
        "image_refs_in_scripts": len(S["image"]), "image_keys": len(images),
        "image_kinds": dict(Counter(e["kind"] for e in images.values())),
        "canonical_pngs": len({e.get("canonical") for e in images.values()}),
        "tose_scenes": len(tose_done),
        "tose_with_mouth": sum(1 for v in tose_done.values() if any(p["role"] == "mouth" for p in v[2])),
        "tose_with_blink": sum(1 for v in tose_done.values()
                               if any(p["role"] == "eye" and p["confidence"] in ("high", "medium") for p in v[2])),
        "tose_without_mouth_or_blink": sum(1 for v in tose_done.values() if not any(
            p["role"] in ("mouth", "eye") and p["confidence"] != "low" for p in v[2])),
        "tose_base_rebuilt": sum(1 for v in tose_done.values() if v[1]),
        "parts_by_role_confidence": dict(Counter(f"{p['role']}/{p['confidence']}" for p in tp)),
        "movie_files": len(out["movies"]["files"]), "movie_uses": len(S["movie"]),
        "bgm_songs": len(out["bgm"]["songs"]), "bgm_uses": len(S["bgm"]),
        "se_uses": len(S["se"]), "se_names": len(out["sfx"]["script_se_names"])}
    return out


def publish_staged(src):
    """Copy R:/.../scenes to <OUT>/scenes with 16 threads (skips files already there with the same size)."""
    import shutil
    from concurrent.futures import ThreadPoolExecutor
    dst = os.path.join(OUT, "scenes")
    os.makedirs(dst, exist_ok=True)
    jobs = []
    for n in os.listdir(src):
        d = os.path.join(dst, n)
        s_ = os.path.join(src, n)
        if not (os.path.exists(d) and os.path.getsize(d) == os.path.getsize(s_)):
            jobs.append((s_, d))
    with ThreadPoolExecutor(16) as ex:
        list(ex.map(lambda a: shutil.copyfile(*a), jobs))
    print("published", len(jobs), "files of", len(os.listdir(src)))


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["index", "variants", "check"], nargs="?", default="index")
    ap.add_argument("--upscale", default=UPSCALE_DEFAULT[0], choices=["none", "nearest", "lanczos", "scale4x", "esrgan"])
    ap.add_argument("--factor", type=int, default=UPSCALE_DEFAULT[1])
    ap.add_argument("--limit", type=int, default=None, help="only the first N Tose scenes (tests)")
    a = ap.parse_args(argv)
    if a.cmd == "check":
        from lo_check import check
        return check()
    idx = build(a.upscale, a.factor, write_variants=(a.cmd == "variants"), limit=a.limit)
    write_json(os.path.join(OUT, "index.json"), idx)
    print(json.dumps(idx["stats"], ensure_ascii=False, indent=1))
    print("unresolved:", {k: len(v) for k, v in idx["unresolved"].items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
