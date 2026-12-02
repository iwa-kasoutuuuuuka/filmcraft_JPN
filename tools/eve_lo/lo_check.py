#!/usr/bin/env python3
"""Checks for lo_assets.py: references resolve, variants have the size of their base and differ only inside their part.

    python tools/eve_lo/lo_assets.py check
Writes <OUT>/check.json (counts, problems) and <OUT>/samples/overlay_*.png (half-transparent overlay of a mouth / blink
variant on its base, plus the amplified difference) for three scenes.
"""

from __future__ import annotations

import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np  # noqa: E402
from PIL import Image, ImageChops, ImageDraw  # noqa: E402

from lo_common import DUMP, OUT, parse_scripts  # noqa: E402
from lo_lib import Resolver, analyze_tose, part_rects, scene_disc  # noqa: E402

OVERLAY_SCENES = [("SCEN000", 34), ("SCEN005", 126), ("SCEN001", 93)]


def load_index():
    with io.open(os.path.join(OUT, "index.json"), encoding="utf-8") as f:
        return json.load(f)


def check_refs(idx, S):
    problems = []
    n = {"image": 0, "movie": 0, "bgm": 0, "se": 0}
    for scene, addr, op, name, i, mem in S["image"]:
        n["image"] += 1
        e = idx["images"].get(mem)
        if not e or e.get("kind") == "missing":
            problems.append({"kind": "image", "scene": scene, "addr": addr, "ref": mem})
            continue
        if e["kind"] in ("scene",) and not os.path.exists(os.path.join(DUMP, e["png"])):
            problems.append({"kind": "image-file", "ref": mem, "png": e["png"]})
        if e["kind"] in ("system", "frame") and not all(os.path.exists(os.path.join(DUMP, p)) for p in e["pngs"]):
            problems.append({"kind": "image-file", "ref": mem})
        if e["kind"] == "tose":
            if not e.get("base_png") and not e.get("base_rebuilt_from_composites"):
                problems.append({"kind": "tose-base", "ref": mem})
            if not os.path.exists(os.path.join(OUT, e["variant"])):
                problems.append({"kind": "variant-file-missing", "ref": mem, "variant": e["variant"]})
    for scene, addr, disc, name, no, file in S["movie"]:
        n["movie"] += 1
        u = next((u for u in idx["movies"]["uses"] if u["scene"] == scene and u["addr"] == addr), None)
        if not u or not u["mp4"] or not os.path.exists(os.path.join(DUMP, u["mp4"])):
            problems.append({"kind": "movie", "scene": scene, "addr": addr, "disc": disc, "name": name, "no": no, "file": file})
    for scene, addr, s, num in S["bgm"]:
        n["bgm"] += 1
        b = idx["bgm"]["by_number"].get(str(num))
        if not b or not os.path.exists(os.path.join(DUMP, b["wav"])):
            problems.append({"kind": "bgm", "scene": scene, "addr": addr, "number": num})
    for scene, addr, name in S["se"]:
        n["se"] += 1
        if name not in idx["sfx"]["script_se_names"]:
            problems.append({"kind": "se-not-indexed", "scene": scene, "name": name})
    return n, problems


def check_variants(idx, R):
    """Every variant: same size as its base; differs from the base only inside its part (+ filter margin);
    our composition of the native frames equals the dump's own composite."""
    stats = {"variants_checked": 0, "size_ok": 0, "outside_ok": 0, "native_matches_dump": 0, "native_checked": 0}
    problems = []
    margin = 5  # source pixels: lanczos support 3 + unsharp
    done = set()
    factor = idx["upscale"]["factor"]
    for key, e in idx["images"].items():
        if e.get("kind") != "tose" or e["canonical"] in done or "variants" not in e:
            continue
        done.add(e["canonical"])
        v = e["variants"]
        base_p = os.path.join(OUT, v["image"])
        base = Image.open(base_p).convert("RGB")
        barr = np.asarray(base).astype(int)
        sets = [(None, v["blink"], [p for p in e["parts"] if p["part"] in v.get("blink_parts", [])])]
        for ms in v["mouth_sets"]:
            for vow, fp in ms["files"].items():
                if vow == "open":
                    continue
                sets.append((vow, fp, [p for p in e["parts"] if p["part"] == ms["part"]]))
        for vow, fp, parts in sets:
            if not fp:
                continue
            stats["variants_checked"] += 1
            p = os.path.join(OUT, fp)
            if not os.path.exists(p):
                problems.append({"kind": "variant-missing", "file": fp})
                continue
            im = Image.open(p).convert("RGB")
            if im.size != base.size:
                problems.append({"kind": "variant-size", "file": fp, "size": im.size, "base": base.size})
                continue
            stats["size_ok"] += 1
            d = np.abs(np.asarray(im).astype(int) - barr).sum(2) > 0
            mask = np.zeros_like(d)
            for q in parts:
                x0, y0 = max(0, (q["x"] - margin) * factor), max(0, (q["y"] - margin) * factor)
                x1, y1 = (q["x"] + q["w"] + margin) * factor, (q["y"] + q["frame_h"] + margin) * factor
                mask[y0:y1, x0:x1] = True
            outside = int((d & ~mask).sum())
            if outside:
                problems.append({"kind": "variant-outside-diff", "file": fp, "pixels": outside})
            else:
                stats["outside_ok"] += 1
    # native composition equals the dump's composites (all parts with composites)
    for (tag, num), t in sorted(R.tose.items()):
        canon = f"{scene_disc(tag)}:{tag}/{tag}.BIN#{num}"
        base, rebuilt, parts = analyze_tose(R, canon, t)
        if base is None or rebuilt:
            continue
        for p in parts:
            if not p.get("part_png"):
                continue
            part = Image.open(os.path.join(DUMP, p["part_png"])).convert("RGBA")
            for j in range(p["frames"]):
                comp_p = t["frames"].get((p["part"], j + 1))
                if not comp_p:
                    continue
                fr = part.crop((0, j * p["frame_h"], p["w"], (j + 1) * p["frame_h"]))
                im = base.copy()
                im.paste(fr, (p["x"], p["y"]), fr)
                stats["native_checked"] += 1
                if ImageChops.difference(im, Image.open(comp_p).convert("RGB")).getbbox() is None:
                    stats["native_matches_dump"] += 1
                else:
                    problems.append({"kind": "native-composite-differs", "scene": f"{tag}_{num:04d}", "part": p["part"], "frame": j + 1})
    return stats, problems


def overlay_samples(idx):
    os.makedirs(os.path.join(OUT, "samples"), exist_ok=True)
    made = []
    for tag, num in OVERLAY_SCENES:
        key = next((k for k, e in idx["images"].items() if e.get("kind") == "tose" and e["variant"].endswith(f"{tag}_{num:04d}.png")), None)
        if not key:
            continue
        e = idx["images"][key]
        v = e["variants"]
        base = Image.open(os.path.join(OUT, v["image"])).convert("RGB")
        panels = []
        if v["mouth_sets"]:
            ms = next((m for m in v["mouth_sets"] if m["primary"]), v["mouth_sets"][0])
            a = Image.open(os.path.join(OUT, ms["files"]["a"])).convert("RGB")
            panels.append(("base + mouth 'a' (50 %)", Image.blend(base, a, 0.5)))
            diff = ImageChops.difference(base, a).point(lambda x: min(255, x * 4))
            panels.append(("difference x4 (mouth)", diff))
        if v["blink"]:
            b = Image.open(os.path.join(OUT, v["blink"])).convert("RGB")
            panels.append(("base + blink (50 %)", Image.blend(base, b, 0.5)))
            panels.append(("difference x4 (blink)", ImageChops.difference(base, b).point(lambda x: min(255, x * 4))))
        if not panels:
            continue
        w, h = base.size
        s = 0.5
        pw, ph = int(w * s), int(h * s)
        cols = 2
        rows = (len(panels) + 1) // 2
        sheet = Image.new("RGB", (cols * pw, rows * (ph + 16)), (30, 30, 30))
        d = ImageDraw.Draw(sheet)
        for i, (name, im) in enumerate(panels):
            x, y = (i % cols) * pw, (i // cols) * (ph + 16)
            sheet.paste(im.resize((pw, ph), Image.LANCZOS), (x, y + 16))
            d.text((x + 4, y + 2), f"{tag}_{num:04d}  {name}", fill=(255, 255, 255))
        fn = os.path.join(OUT, "samples", f"overlay_{tag}_{num:04d}.png")
        sheet.save(fn)
        made.append(fn)
    return made


def check():
    idx = load_index()
    S = parse_scripts()
    R = Resolver()
    n, p1 = check_refs(idx, S)
    st, p2 = check_variants(idx, R)
    made = overlay_samples(idx)
    res = {"references_checked": n, "reference_problems": p1, "variant_stats": st, "variant_problems": p2,
           "overlay_samples": made}
    with io.open(os.path.join(OUT, "check.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps({"references_checked": n, "reference_problems": len(p1), "variant_stats": st,
                      "variant_problems": len(p2), "overlay_samples": made}, ensure_ascii=False, indent=1))
    for p in (p1 + p2)[:20]:
        print(p)
    return 0 if not (p1 or p2) else 1
