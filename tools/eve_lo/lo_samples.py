#!/usr/bin/env python3
"""Side-by-side upscale samples for the Lost One scene pictures (a handful only; one tiny GPU job for the AI sample).

    python tools/eve_lo/lo_samples.py
Writes <OUT>/samples/upscale_<n>.png: six panels of the same crop at output size (1920 px wide scene -> 7.5x):
 bilinear (what the editor would do alone) | nearest x4 | lanczos x4 + unsharp | scale2x twice + blur | 4x-UltraSharp (AI) | source.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from PIL import Image, ImageDraw  # noqa: E402

from lo_lib import OUT, Resolver, upscale  # noqa: E402

ESRGAN = "C:/Users/Gisa_M3/ComfyUI/models/upscale_models/4x-UltraSharp.pth"
PICKS = [("SCEN000", 34, (30, 8, 120, 58)), ("SCEN005", 126, (140, 10, 230, 60)),
         ("SCEN001", 93, (40, 0, 130, 50)), ("SCEN000", 1, (60, 40, 150, 90))]


def ai_up(img):
    try:
        import numpy as np
        import torch
        from spandrel import ModelLoader
        m = ModelLoader().load_from_file(ESRGAN).cuda().eval()
        x = torch.from_numpy(np.asarray(img.convert("RGB")).astype("float32") / 255).permute(2, 0, 1)[None].cuda()
        with torch.no_grad():
            y = m(x)
        a = (y[0].permute(1, 2, 0).clamp(0, 1).cpu().numpy() * 255).round().astype("uint8")
        del m
        torch.cuda.empty_cache()
        return Image.fromarray(a)
    except Exception as e:  # noqa: BLE001
        print("AI sample failed:", e)
        return None


def main():
    R = Resolver()
    os.makedirs(os.path.join(OUT, "samples"), exist_ok=True)
    for n, (tag, num, crop) in enumerate(PICKS, 1):
        r = R.resolve(f"disc1:{tag}/{tag}.BIN#{num}")
        p = r["png"] if r["kind"] == "scene" else r["tose"]["base"]
        src = Image.open(p).convert("RGB")
        W, H = src.size
        target = (1920, round(1920 * H / W))
        panels = []
        panels.append(("bilinear (engine alone)", src.resize(target, Image.BILINEAR)))
        panels.append(("nearest x4", upscale(src, "nearest").resize(target, Image.BILINEAR)))
        panels.append(("lanczos x4 + unsharp", upscale(src, "lanczos").resize(target, Image.BILINEAR)))
        panels.append(("scale2x twice + blur", upscale(src, "scale4x").resize(target, Image.BILINEAR)))
        ai = ai_up(src)
        if ai is not None:
            panels.append(("4x-UltraSharp (AI, not for batch)", ai.resize(target, Image.BILINEAR)))
        s = target[0] / W
        box = tuple(round(v * s) for v in crop)
        cw, ch = box[2] - box[0], box[3] - box[1]
        cols = 3
        rows = (len(panels) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * (cw + 6), rows * (ch + 26)), (30, 30, 30))
        d = ImageDraw.Draw(sheet)
        for i, (name, im) in enumerate(panels):
            x, y = (i % cols) * (cw + 6), (i // cols) * (ch + 26)
            sheet.paste(im.crop(box), (x, y + 20))
            d.text((x + 4, y + 4), name, fill=(255, 255, 255))
        sheet.save(os.path.join(OUT, "samples", f"upscale_{n}_{tag}_{num:04d}.png"))
        print("wrote sample", n, tag, num)


if __name__ == "__main__":
    main()
