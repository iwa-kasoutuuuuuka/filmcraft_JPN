"""Cut the game's own mouth frames of EVE new generation (PS2) into sprite-sized transparent PNGs.

    python mouth_frames.py [--root "G:/PS2_EVE_NG解析データ"] [--out E:/filmcraft_JPN/eve_ng_out/sprites]
                           [--work R:/eve_ng/sprites] [--jobs N] [--no-vowels] [--only bs00300 ...]

The dump has, per standing picture `02_画像/立ち絵/<NNN_name>/bsCCPE.png` (CC character, P pose,
E expression), a strip `02_画像/口パク/<NNN_name>/bsCCPEf.png`: three frames side by side, each
`strip width / 3` wide, the same height. The dump does not say where the strip goes (the engine
has a table in the executable, not in the data), so the place is found by matching frame 0 against
the standing picture: frame 0 is a literal copy of the pixels of the sprite (the mouth drawn into
it), so the match is exact (mean absolute RGB difference 0 on 235 of 236, 0.06 on the last, and the
best place is unique every time). Pixels with alpha 0 in the strip are not compared and not pasted.

Frame 0 is NOT always the closed mouth: the engine never shows it while talking (it shows frame 1 or
2 every 100 ms), and a sprite drawn with an open or smiling mouth has that mouth in frame 0 and
the talking frames closer to closed (68 strips are ordered open -> closed). So the frames are
ranked by how open they are (see rank_frames: the middle one differs least from both others, the
closed end shows the most skin where the frames differ). The manifest records the choice, the
scores and `rank_uncertain`; an uncertain strip keeps the order 0, 1, 2.

For each sprite the outputs are the sprite itself (same size, same place) with the chosen frame
pasted at the found place; the sprite's own alpha is kept (the strips are opaque, but pasting
them opaque would square off the silhouette where it crosses the rectangle):

    <base>_closed.png   the closed frame -> replaces expressions.<name>.image when it differs from the sprite
    <base>_open.png     the half open frame        -> expressions.<name>.openImage
    <base>_a.png        the open frame (widest)    -> vowelImages.a
    <base>_o.png        the open frame
    <base>_i.png        the half open frame (_u and _e too)

`_a _i _u _e _o` are what tools/eve_burst/sprite_variants.py asks for. The game has only two
talking shapes, so the vowels are the two of them (wide: a o; half: i u e), switching as the
vowel changes, much like the game's own random choice between frames 1 and 2. `--no-vowels` writes
only the three `_closed _open _a` files. There is no blink picture in the dump: `_blink` is never
written (sprite_variants lists it as missing).

`<base>` is the file name of the sprite without `.png` (`bs00300`). The names do not match
sprite_variants.SPRITE_STEM (three letters then digits), so it falls back to the script's
character id as the sub-folder and then to the folder itself: write the files flat (the default)
and pass the folder as `--variants`.

A manifest `mouth_frames.json` in the output folder lists, per sprite, the place (x, y), the
frame size, the mean absolute difference, the share of exact pixels, the number of equally good
places and the status (`ok`, `low` when the difference is above `--low-mad` or fewer than 90 % of
pixels are exact, `failed` when above `--max-mad`: nothing is written for it).

Work pictures are written to `--work` first (a RAM disk is fine; nothing there is kept) and copied
to `--out` when the sprite is done. The dump is only read. Needs Pillow, numpy and OpenCV
(cv2.matchTemplate); input is treated as hostile: sizes, counts and names are capped, a broken PNG
is reported and skipped.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import sys

MAX_DIM = 4096
MAX_FILES = 5000
MAX_TIES = 64
SAFE_STEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-.]*$")
FRAMES = 3
DEFAULT_ROOT = "G:/PS2_EVE_NG解析データ"
DEFAULT_OUT = "E:/filmcraft_JPN/eve_ng_out/sprites"
DEFAULT_WORK = "R:/eve_ng/sprites"

# kind -> rank: 0 closed, 1 half open, 2 widest
BASE_KINDS = {"closed": 0, "open": 1, "a": 2}
VOWEL_KINDS = {"o": 2, "i": 1, "u": 1, "e": 1}


def _deps():
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
        from PIL import Image  # noqa: F401
    except ImportError as e:  # pragma: no cover - environment
        raise SystemExit(f"mouth_frames.py needs Pillow, numpy and opencv-python: {e}")


def split_strip(strip, frames: int = FRAMES):
    """Strip (H x W x 4 uint8) -> list of `frames` arrays W/frames wide, or None when W does not divide."""
    if strip is None or strip.ndim != 3 or strip.shape[2] != 4:
        return None
    h, w = strip.shape[:2]
    if h < 1 or w < frames or w % frames != 0 or h > MAX_DIM or w > MAX_DIM * frames:
        return None
    fw = w // frames
    return [strip[:, i * fw:(i + 1) * fw] for i in range(frames)]


def rank_frames(frames):
    """Order the frames by how open the mouth is -> `(order, scores, uncertain)`.

    `order` is `[closed, half, wide]` as frame indices. D is the set of pixels where any two frames
    differ (the mouth). The skin colours are the two most common colours of the rectangle outside D;
    a frame's score is how many pixels of D it shows in a skin colour: a closed mouth leaves most of
    D as skin, a wide one the least. The middle frame is the one not in the most different pair
    (pairwise pixel difference). When the scores of the ends differ by under 3 pixels (a mouth of a
    few pixels, or none outside D to learn the skin from) the order is left as the strip's
    `[0, 1, 2]` (the commonest: 142 of 236) and `uncertain` is True.
    """
    import numpy as np

    n = len(frames)
    if n != FRAMES:
        return list(range(n)), [0] * n, True
    f = [x[..., :3].astype(np.int32) for x in frames]
    pairs = {}
    changed = np.zeros(f[0].shape[:2], bool)
    for i in range(n):
        for j in range(i + 1, n):
            d = np.abs(f[i] - f[j]).sum(axis=2) > 30
            pairs[(i, j)] = int(d.sum())
            changed |= d
    outside = ~changed
    if int(outside.sum()) < 10 or not changed.any():
        return [0, 1, 2], [0] * n, True
    uniq, cnt = np.unique(f[0][outside].reshape(-1, 3), axis=0, return_counts=True)
    skins = uniq[np.argsort(-cnt, kind="stable")[:2]]
    scores = []
    for x in f:
        px = x[changed]
        near = np.zeros(len(px), bool)
        for t in skins:
            near |= np.abs(px - t).sum(axis=1) <= 24
        scores.append(int(near.sum()))
    far = max(pairs, key=lambda k: (pairs[k], -k[0]))
    mid = ({0, 1, 2} - set(far)).pop()
    wide, closed = sorted(far, key=lambda i: (scores[i], i))  # fewest skin pixels = widest
    if abs(scores[closed] - scores[wide]) < 3:
        return [0, 1, 2], scores, True
    return [closed, mid, wide], scores, False


def find_place(sprite, frame0):
    """Where frame 0 sits in the sprite.

    Both are H x W x 4 uint8. Returns `(x, y, mad, exact, ties)` or None: `mad` is the mean absolute
    RGB difference over the frame's pixels with alpha > 0, `exact` the share of them equal, `ties`
    the number of places as good as the best (the best of them is taken: fewest sprite pixels with
    alpha 0 under it, then the one nearest the horizontal centre).
    """
    import cv2
    import numpy as np

    sh, sw = sprite.shape[:2]
    th, tw = frame0.shape[:2]
    if th < 1 or tw < 1 or th > sh or tw > sw:
        return None
    mask = frame0[..., 3] > 0
    n = int(mask.sum())
    if n == 0:
        return None
    s = sprite[..., :3].astype(np.float32)
    t = frame0[..., :3].astype(np.float32)
    mk = np.repeat(mask[..., None].astype(np.float32), 3, axis=2)
    r = cv2.matchTemplate(s, t, cv2.TM_SQDIFF, mask=mk)
    r = np.nan_to_num(r, nan=3.0e38, posinf=3.0e38)
    best = float(r.min())
    # candidates as good as the best (float32 sums are not exact: allow a tiny slack per pixel)
    slack = best + 0.5 * n
    ys, xs = np.nonzero(r <= slack)
    if len(ys) == 0:
        return None
    ties = int(len(ys))
    order = np.argsort(r[ys, xs], kind="stable")[:MAX_TIES]
    cand = []
    for k in order:
        y, x = int(ys[k]), int(xs[k])
        win = sprite[y:y + th, x:x + tw]
        d = np.abs(win[..., :3].astype(np.int32) - frame0[..., :3].astype(np.int32)).mean(axis=2)[mask]
        gone = int((win[..., 3][mask] == 0).sum())
        cand.append((float(d.mean()), gone, abs((x + tw / 2) - sw / 2), x, y, float((d == 0).mean())))
    cand.sort(key=lambda c: (round(c[0], 6), c[1], c[2]))
    mad, _gone, _c, x, y, exact = cand[0]
    return x, y, mad, exact, ties


def paste_frame(sprite, frame, x: int, y: int):
    """The sprite with `frame` pasted at (x, y): colour blended by the frame's alpha, the sprite's alpha kept."""
    import numpy as np

    out = sprite.copy()
    h, w = frame.shape[:2]
    win = out[y:y + h, x:x + w]
    if win.shape[0] != h or win.shape[1] != w:
        return out
    fa = frame[..., 3:4].astype(np.float32) / 255.0
    rgb = win[..., :3].astype(np.float32) * (1.0 - fa) + frame[..., :3].astype(np.float32) * fa
    win[..., :3] = np.clip(np.rint(rgb), 0, 255).astype(np.uint8)
    return out


def kinds_for(vowels: bool) -> dict:
    k = dict(BASE_KINDS)
    if vowels:
        k.update(VOWEL_KINDS)
    return k


def safe_base(name: str):
    stem = os.path.splitext(os.path.basename(name))[0]
    if not stem or len(stem) > 100 or not SAFE_STEM.match(stem) or ".." in stem:
        return None
    return stem


def list_pairs(root: str, only=None):
    """[(base, sprite_path, strip_path)] from `<root>/02_画像/立ち絵/*/bs*.png` and `口パク/*/bs*f.png`."""
    img = os.path.join(root, "02_画像")
    sp_dir = os.path.join(img, "立ち絵")
    mo_dir = os.path.join(img, "口パク")
    out, warnings = [], []
    if not os.path.isdir(sp_dir) or not os.path.isdir(mo_dir):
        return out, [f"missing folder: {sp_dir} or {mo_dir}"]
    for sub in sorted(os.listdir(sp_dir)):
        d = os.path.join(sp_dir, sub)
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.lower().endswith(".png"):
                continue
            base = safe_base(fn)
            if base is None:
                warnings.append(f"unsafe name skipped: {sub}/{fn}")
                continue
            if only and base not in only:
                continue
            strip = os.path.join(mo_dir, sub, base + "f.png")
            if not os.path.isfile(strip):
                warnings.append(f"no mouth strip for {sub}/{fn}")
                continue
            out.append((base, os.path.join(d, fn), strip))
            if len(out) >= MAX_FILES:
                warnings.append(f"more than {MAX_FILES} sprites: the rest is ignored")
                return out, warnings
    return out, warnings


def _read_rgba(path: str):
    import numpy as np
    from PIL import Image

    with Image.open(path) as im:
        w, h = im.size
        if w < 1 or h < 1 or w > MAX_DIM * 3 or h > MAX_DIM:
            raise ValueError(f"image size {w}x{h} out of range")
        return np.asarray(im.convert("RGBA"), dtype=np.uint8).copy()


def process(job):
    """One sprite -> manifest entry (and files in the work folder)."""
    from PIL import Image

    base, sprite_p, strip_p, work, vowels, low_mad, max_mad = job
    entry = {"base": base, "status": "failed", "files": []}
    try:
        sprite = _read_rgba(sprite_p)
        strip = _read_rgba(strip_p)
        frames = split_strip(strip)
        if frames is None:
            entry["reason"] = f"strip {strip.shape[1]}x{strip.shape[0]} does not split into {FRAMES} frames"
            return entry
        entry["sprite_size"] = [int(sprite.shape[1]), int(sprite.shape[0])]
        entry["frame_size"] = [int(frames[0].shape[1]), int(frames[0].shape[0])]
        found = find_place(sprite, frames[0])
        if found is None:
            entry["reason"] = "no place found (frame larger than the sprite, or empty)"
            return entry
        x, y, mad, exact, ties = found
        entry.update(x=x, y=y, mad=round(mad, 4), exact=round(exact, 4), ties=ties)
        if mad > max_mad:
            entry["reason"] = f"best match differs by {mad:.2f} (> {max_mad})"
            return entry
        entry["status"] = "low" if (mad > low_mad or exact < 0.9) else "ok"
        os.makedirs(work, exist_ok=True)
        order, counts, uncertain = rank_frames(frames)
        entry.update(frame_order=order, open_scores=counts, rank_uncertain=uncertain, frame0_is_closed=order[0] == 0)
        made = {}
        for kind, rank in kinds_for(vowels).items():
            idx = order[rank]
            if idx not in made:
                made[idx] = paste_frame(sprite, frames[idx], x, y)
            p = os.path.join(work, f"{base}_{kind}.png")
            Image.fromarray(made[idx], "RGBA").save(p, optimize=False, compress_level=6)
            entry["files"].append(os.path.basename(p))
        return entry
    except Exception as e:  # a broken file must not stop the others
        entry["reason"] = f"{type(e).__name__}: {e}"
        return entry


def run(root, out, work, jobs=0, vowels=True, only=None, low_mad=1.0, max_mad=8.0):
    _deps()
    pairs, warnings = list_pairs(root, set(only) if only else None)
    os.makedirs(out, exist_ok=True)
    os.makedirs(work, exist_ok=True)
    tasks = [(b, s, m, work, vowels, low_mad, max_mad) for b, s, m in pairs]
    n = jobs if jobs and jobs > 0 else min(8, os.cpu_count() or 1)
    entries = []
    if n <= 1 or len(tasks) <= 1:
        entries = [process(t) for t in tasks]
    else:
        with concurrent.futures.ProcessPoolExecutor(max_workers=n) as ex:
            entries = list(ex.map(process, tasks, chunksize=4))
    copied = 0
    for e in entries:
        for fn in e["files"]:
            shutil.copyfile(os.path.join(work, fn), os.path.join(out, fn))
            copied += 1
    manifest = {
        "root": root.replace("\\", "/"),
        "frames": "per sprite: frame_order = [closed, half, wide] frame indices",
        "kinds": {k: i for k, i in kinds_for(vowels).items()},
        "warnings": warnings,
        "sprites": entries,
    }
    with open(os.path.join(out, "mouth_frames.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    return manifest, copied


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=DEFAULT_ROOT, help="the dump (only read)")
    ap.add_argument("--out", default=DEFAULT_OUT, help="where the pictures go (flat)")
    ap.add_argument("--work", default=DEFAULT_WORK, help="work folder for pictures before copying (RAM disk)")
    ap.add_argument("--jobs", type=int, default=0, help="processes (default min(8, CPUs))")
    ap.add_argument("--no-vowels", action="store_true", help="only _closed _open _a")
    ap.add_argument("--only", nargs="*", help="sprite names, e.g. bs00300")
    ap.add_argument("--low-mad", type=float, default=1.0)
    ap.add_argument("--max-mad", type=float, default=8.0)
    a = ap.parse_args(argv)
    manifest, copied = run(a.root, a.out, a.work, a.jobs, not a.no_vowels, a.only, a.low_mad, a.max_mad)
    sp = manifest["sprites"]
    by = {s: [e for e in sp if e["status"] == s] for s in ("ok", "low", "failed")}
    for w in manifest["warnings"]:
        print("warning:", w, file=sys.stderr)
    print(f"{len(sp)} sprites: {len(by['ok'])} ok, {len(by['low'])} low, {len(by['failed'])} failed; {copied} files -> {a.out}")
    for e in by["low"] + by["failed"]:
        print(f"  {e['status']}: {e['base']} {e.get('mad', '-')} exact={e.get('exact', '-')} {e.get('reason', '')}", file=sys.stderr)
    return 0 if not by["failed"] else 1


if __name__ == "__main__":
    sys.exit(main())
