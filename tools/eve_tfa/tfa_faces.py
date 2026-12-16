#!/usr/bin/env python3
"""Face windows (136x102, grey textured backdrop, hard frame) turned into portraits that stand on the picture's bottom
edge: derived PNGs with alpha, written under the work folder only (never the repository). Needs Pillow, numpy, scipy.

styles: vignette (soft edges, backdrop kept), cutout (backdrop removed by flood fill from the border), halo (cutout plus
the backdrop faded to a faint glow)."""
from __future__ import annotations
import os
import numpy as np
from PIL import Image
from scipy import ndimage as ndi

CROP = 3  # the hard frame of the window


def _cutout_mask(a: np.ndarray) -> np.ndarray:
    """True = subject. The backdrop is grey (low saturation, 25..150) and touches the border; flood fill from the
    border over such pixels; the subject is the rest (holes filled, small specks dropped)."""
    f = a.astype(np.int16)
    sat = f.max(2) - f.min(2)
    lum = f.mean(2)
    back_like = (sat < 26) & (lum > 20) & (lum < 178)
    # dark hair is dark and bluish/black: keep very dark pixels as subject
    back_like &= ~(lum < 34)
    lab, n = ndi.label(back_like)
    border = np.zeros_like(back_like)
    border[0, :] = border[:, 0] = border[:, -1] = True
    border[-1, :10] = border[-1, -10:] = True  # the bottom row only at its ends: the body stands between
    ids = set(np.unique(lab[border & back_like])) - {0}
    bg = np.isin(lab, list(ids))
    bg = ndi.binary_opening(bg, iterations=1)
    subj = ~bg
    subj = ndi.binary_closing(subj, iterations=2)
    subj = ndi.binary_fill_holes(subj)
    lab, n = ndi.label(subj)
    if n > 1:
        sizes = ndi.sum(subj, lab, range(1, n + 1))
        subj = np.isin(lab, [i + 1 for i, s in enumerate(sizes) if s > 0.15 * sizes.max()])
    return subj


def portrait(path: str, style: str, scale: float = 2.5) -> Image.Image:
    im = Image.open(path).convert("RGB")
    w, h = im.size
    im = im.crop((CROP, CROP, w - CROP, h - 1))  # keep the bottom row: the body stands on the picture's edge
    a = np.asarray(im)
    H, W = a.shape[:2]
    if style == "vignette":
        yy, xx = np.mgrid[0:H, 0:W]
        fade = 16
        dx = np.minimum(xx, W - 1 - xx) / fade
        dy = yy / fade  # top only; the bottom edge stays solid
        al = np.clip(np.minimum(dx, dy), 0, 1) ** 1.5
    else:
        subj = _cutout_mask(a)
        m = ndi.gaussian_filter(subj.astype(float), 1.4)
        if style == "halo":
            yy, xx = np.mgrid[0:H, 0:W]
            r = np.hypot((xx - W / 2) / (W / 2), (yy - H * 0.55) / (H * 0.6))
            glow = np.clip(1 - r, 0, 1) ** 1.2 * 0.35
            al = np.maximum(m, glow)
        else:
            al = m
        # the window's dark rim at the sides and top: ramp it out
        yy, xx = np.mgrid[0:H, 0:W]
        ramp = np.clip(np.minimum(np.minimum(xx, W - 1 - xx) / 9.0 - 0.3, yy / 5.0), 0, 1)
        al = al * ramp
    rgba = np.dstack([a, (al * 255).astype(np.uint8)])
    out = Image.fromarray(rgba, "RGBA")
    return out.resize((round(W * scale), round(H * scale)), Image.LANCZOS)


def render(path: str, dst: str, style: str, scale: float = 2.5) -> str:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = f"{dst}.{os.getpid()}.tmp"
    portrait(path, style, scale).save(tmp, "PNG")
    os.replace(tmp, dst)
    return dst
