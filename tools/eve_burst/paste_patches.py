"""Paste generated mouth and eye patches onto the sprites, leaving every other pixel as it was.

    python paste_patches.py prepare [--base E:/filmcraft_JPN] [--only koj00ad ...] [--overwrite]
    python paste_patches.py paste   [--base E:/filmcraft_JPN] [--only koj00ad ...] [--overwrite] [--min-score 0.8]
    python paste_patches.py dummy   --work DIR --name koj00ad     # a fake "generated" set, for a dry run

The game has no open-mouth or closed-eye pictures of most sprites, and pictures redrawn whole by an
image generator move the canvas, the place and the lines (docs/knowhow/eve-burst-assets.md). So the
generator is only asked for the face, and only the mouth rectangle (vowels) or the eye rectangle
(blink) of its answer is pasted back into the original sprite. Outside those rectangles the output is
byte for byte the original; that is checked for every file and written to the report.

`prepare` (nothing is generated, nothing is sent anywhere):
  - counts, per sprite, the lines that show it in the episode scripts (`--scripts`, the same rule as
    `sprite_variants.usage`) for the sprites `missing_all.json` lists, and orders them by that count;
  - finds the face (the skin-coloured region near the top of the figure that holds enclosed lines),
    estimates the mouth and eye rectangles inside it, and writes, per sprite, `<work>/<name>/`:
    `face.png` (the face cut out on white, enlarged `zoom` times), `prompt.txt` (what to ask for),
    `rects.json` (the rectangles in sprite pixels, editable: set `"edited": true` and run `prepare
    --only <name>` again to rebuild `face.png` from them), `rects_preview.png`, `meta.json`
    (source file and its sha256, crop box, zoom, kinds needed) and an empty `out/`;
  - writes `<work>/priority.tsv`, `<work>/priority.json` and `<work>/_rects_review.png`.
  The source is the dump picture, or `<sprites>/<code>/<name>_closed.png` when that exists (a picture
  drawn with an open mouth; a blink keeps the mouth closed).

`paste`: for each `<work>/<name>/out/{a,i,u,e,o,blink}.png` (any size or margin), finds the scale and
offset that put it onto `face.png` (normalised correlation outside the patch rectangles, coarse search
then refinement), refuses it when the match is poor or the patch is not covered, matches its colours to
the face (gain and offset per channel, bounded), takes the mouth or eye rectangles back to sprite
resolution and blends them in with a feathered edge. Alpha is never changed. Output:
`<out>/<name>_<kind>.png` (the original's size), `<out>/_check/<name>.png` (per kind: the result and the
original faded with the changed pixels in red, rectangles in blue), `<out>/_check/<name>.json` and
`<out>/paste_report.json`. Existing outputs are kept unless `--overwrite`. The output folder may not be
inside the sprite folder or the dump.

Input is treated as hostile: file sizes, image sizes and counts are capped, names must look like
sprite names, a broken image or a bad rectangle is reported and skipped. Needs numpy and Pillow;
scipy (optional) improves the face finder.
"""

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time

try:
    import numpy as np
    from PIL import Image, ImageDraw
except ImportError as exc:  # pragma: no cover - reported, not raised
    np = None
    Image = None
    _IMPORT_ERROR = str(exc)
else:
    _IMPORT_ERROR = ""
    Image.MAX_IMAGE_PIXELS = 64 * 1024 * 1024

try:
    from scipy import ndimage
except ImportError:  # pragma: no cover
    ndimage = None

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    import sprite_variants as sv
except ImportError:  # pragma: no cover
    sv = None

MAX_FILE_BYTES = 48 * 1024 * 1024
MAX_DIM = 8192
MAX_PIXELS = 40 * 1024 * 1024
MAX_SPRITE_DIM = 4096
MAX_PICTURES = 1000
MAX_SCRIPTS = 200
MAX_JSON_BYTES = 64 * 1024 * 1024
MAX_FACE_SIDE = 1400  # face.png longest side
VOWELS = ("a", "i", "u", "e", "o")
KINDS = VOWELS + ("blink",)
KIND_JA = {"a": "あ", "i": "い", "u": "う", "e": "え", "o": "お"}
NAME_RE = re.compile(r"^[a-z]{3}\d\d[a-z]{1,3}$")
WHITE = (255, 255, 255)


class PatchError(Exception):
    pass


# ---------------------------------------------------------------- files


def read_json(path, cap=MAX_JSON_BYTES):
    try:
        if os.path.getsize(path) > cap:
            raise PatchError(f"{path}: larger than {cap} bytes")
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        raise PatchError(f"{path}: {e}") from None


def write_json(path, data):
    # a name of its own: two runs writing the same report at once must not share one temporary file
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except OSError:
            if attempt == 5:
                raise
            time.sleep(0.2 * (attempt + 1))


def merge_report(path, mine, touched):
    """Write `mine` (this run's pictures) into the report on disk, keeping what other runs wrote meanwhile."""
    current = {}
    if os.path.isfile(path):
        try:
            old = read_json(path)
            current = old.get("pictures", {}) if isinstance(old, dict) else {}
        except PatchError:
            current = {}
    for name in touched:
        if name in mine:
            current[name] = mine[name]
    write_json(path, {"pictures": current})


def sha256(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                b = f.read(1 << 20)
                if not b:
                    break
                h.update(b)
    except OSError as e:
        raise PatchError(f"{path}: {e}") from None
    return h.hexdigest()


def load_rgba(path, max_dim=MAX_DIM):
    """-> uint8 array (h, w, 4). Raises PatchError for anything odd."""
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise PatchError(f"{path}: {e}") from None
    if size > MAX_FILE_BYTES:
        raise PatchError(f"{path}: file larger than {MAX_FILE_BYTES} bytes")
    try:
        with Image.open(path) as im:
            w, h = im.size
            if w < 1 or h < 1 or w > max_dim or h > max_dim or w * h > MAX_PIXELS:
                raise PatchError(f"{path}: image size {w}x{h} out of range")
            im.load()
            a = np.array(im.convert("RGBA"), dtype=np.uint8)
    except PatchError:
        raise
    except Exception as e:  # Pillow raises many kinds for broken files
        raise PatchError(f"{path}: cannot read image ({type(e).__name__}: {e})") from None
    if a.ndim != 3 or a.shape[2] != 4:
        raise PatchError(f"{path}: unexpected image layout")
    return a


def save_png(path, arr):
    Image.fromarray(arr).save(path + ".tmp.png")
    os.replace(path + ".tmp.png", path)


def inside(path, parent):
    try:
        p = os.path.normcase(os.path.realpath(path))
        q = os.path.normcase(os.path.realpath(parent))
        return os.path.commonpath([p, q]) == q
    except (ValueError, OSError):
        return False


# ---------------------------------------------------------------- usage / priority


def count_lines(scripts_dir, wanted):
    """{name: {"lines": n, "episodes": [..]}} for the sprite names in `wanted`."""
    out = {n: {"lines": 0, "episodes": []} for n in wanted}
    if sv is None:
        raise PatchError("sprite_variants.py not found next to this tool")
    try:
        files = sorted(f for f in os.listdir(scripts_dir) if f.endswith(".fcscript.json"))[:MAX_SCRIPTS]
    except OSError as e:
        raise PatchError(f"{scripts_dir}: {e}") from None
    for fn in files:
        m = re.search(r"ep(\d\d)", fn)
        ep = f"ep{m.group(1)}" if m else fn
        try:
            script = read_json(os.path.join(scripts_dir, fn))
        except PatchError as e:
            print(f"warning: {e}", file=sys.stderr)
            continue
        chars = sv.characters_of(script)
        for (who, name), (shown, _spoken) in sv.usage(script).items():
            c = chars.get(who) or {}
            e = sv.expressions_of(c).get(name) or {}
            base = sv.base_of(e.get("image"))
            if base in out and isinstance(shown, int):
                out[base]["lines"] += shown
                if ep not in out[base]["episodes"]:
                    out[base]["episodes"].append(ep)
    return out


def pictures_needed(missing):
    u = missing.get("uniquePictures") if isinstance(missing, dict) else None
    if not isinstance(u, dict):
        raise PatchError("missing_all.json: no uniquePictures")
    out = {}
    for name in sorted(u)[:MAX_PICTURES]:
        v = u[name]
        if not isinstance(name, str) or not NAME_RE.match(name) or not isinstance(v, dict):
            continue
        kinds = [k for k in KINDS if k in (v.get("missingKinds") or [])]
        if kinds:
            out[name] = kinds
    return out


def find_source(name, root, sprites):
    code = name[:3]
    closed = os.path.join(sprites, code, f"{name}_closed.png")
    if os.path.isfile(closed):
        return closed
    d = os.path.join(root, "02_画像", "立ち絵")
    try:
        for sub in sorted(os.listdir(d)):
            if sub.startswith(code + "_") or sub == code:
                p = os.path.join(d, sub, name + ".png")
                if os.path.isfile(p):
                    return p
    except OSError:
        pass
    return None


# ---------------------------------------------------------------- face and rectangles


def skin_mask(a):
    r, g, b, al = (a[..., i].astype(np.int32) for i in range(4))
    return (
        (al > 250) & (r > 170) & (g > 105) & (b > 70) & (r > g) & (g > b)
        & (r - b > 20) & (r - b < 120) & (r - g < 80) & (g - b > 5)
    )


def _components(mask):
    """Labelled components (scipy when present, else one box over the whole mask)."""
    if ndimage is not None:
        lab, n = ndimage.label(mask)
        return lab, int(n)
    return mask.astype(np.int32), int(mask.any())


def _fill_holes(mask):
    if ndimage is not None:
        return ndimage.binary_fill_holes(mask)
    return mask.copy()


def find_face(a):
    """-> (x0, y0, x1, y1) inclusive box of the face, the face mask and its holes, or None."""
    h, w = a.shape[:2]
    ys, _ = np.nonzero(a[..., 3] > 0)
    if ys.size == 0:
        return None
    top = int(ys.min())
    lim = top + int((h - top) * 0.34)
    s = skin_mask(a)
    s[lim:] = False
    lab, n = _components(s)
    best = None
    for k in range(1, min(n, 5000) + 1):
        c = lab == k
        size = int(c.sum())
        if size < 150:
            continue
        holes = int((_fill_holes(c) & ~c).sum())
        cy = np.nonzero(c)[0]
        rel = (int(cy.min()) - top) / max(1, h - top)
        score = size * (1 + min(holes, 0.25 * size) / max(1.0, 0.02 * size)) * math.exp(-3.0 * rel)
        if best is None or score > best[0]:
            best = (score, k)
    if best is None:
        return None
    comp = lab == best[1]
    filled = _fill_holes(comp)
    cy, _ = np.nonzero(comp)
    fy0, fy1 = int(cy.min()), int(cy.max())
    rows = filled.sum(1)[fy0:fy1 + 1]
    up = rows[: max(1, int(len(rows) * 0.7))]
    mx = int(np.argmax(up))
    cut = fy1
    for i in range(mx, len(rows)):
        if rows[i] < 0.5 * up[mx]:
            cut = fy0 + i
            break
    comp[cut + 1:] = False
    filled[cut + 1:] = False
    cy, cx = np.nonzero(comp)
    if cy.size == 0:
        return None
    return (int(cx.min()), int(cy.min()), int(cx.max()), int(cy.max())), comp, filled & ~comp


def estimate_rects(a):
    """{"face", "mouth": [x0,y0,x1,y1], "eyes": [[...]], "method"}; boxes are half-open, sprite pixels."""
    h, w = a.shape[:2]
    if w < 8 or h < 8:
        raise PatchError(f"picture too small ({w}x{h})")
    found = find_face(a)
    if found is None:
        # no face found: a generic guess in the upper middle, to be edited by hand
        x0, x1 = w // 3, 2 * w // 3
        y0, y1 = h // 10, h // 3
        face = (x0, y0, x1, y1)
        holes = np.zeros(a.shape[:2], bool)
        method = "fallback (no face found; edit rects.json)"
    else:
        face, _comp, holes = found
        method = "skin" + ("+holes" if ndimage is not None else "")
    fx0, fy0, fx1, fy1 = face
    fw, fh = max(8, fx1 - fx0 + 1), max(8, fy1 - fy0 + 1)
    lab, n = _components(holes)
    parts = []
    if ndimage is not None and n:
        for i, sl in enumerate(ndimage.find_objects(lab)[:5000]):
            if sl is None:
                continue
            size = int((lab[sl] == i + 1).sum())
            if size < 6:
                continue
            ys, xs = sl
            parts.append((xs.start, ys.start, xs.stop, ys.stop, size))
    # mouth: the lowest enclosed line in the middle of the lower face
    mcx, mcy, mw, mh = fx0 + fw / 2, fy0 + 0.8 * fh, 0, 0
    cands = [
        p for p in parts
        if (p[1] + p[3]) / 2 > fy0 + 0.55 * fh and fx0 + 0.2 * fw < (p[0] + p[2]) / 2 < fx1 - 0.2 * fw
        and p[2] - p[0] < 0.6 * fw
    ]
    if cands:
        p = max(cands, key=lambda q: ((q[1] + q[3]) / 2, q[4]))
        mcx, mcy, mw, mh = (p[0] + p[2]) / 2, (p[1] + p[3]) / 2, p[2] - p[0], p[3] - p[1]
    rw = max(0.4 * fw, mw + 0.2 * fw)
    rh = max(0.24 * fh, mh + 0.14 * fh)
    mouth = [mcx - rw / 2, mcy - 0.4 * rh, mcx + rw / 2, mcy + 0.6 * rh]
    mouth[3] = min(mouth[3], fy1 + 3)
    # eyes: the enclosed lines of the upper face (eyes, brows, glasses), else a band
    ups = [p for p in parts if fy0 + 0.08 * fh < (p[1] + p[3]) / 2 < fy0 + 0.62 * fh]
    pad = 0.05 * fw
    if ups:
        ex0 = min(p[0] for p in ups) - pad
        ex1 = max(p[2] for p in ups) + pad
        ey0 = min(p[1] for p in ups) - pad
        ey1 = max(p[3] for p in ups) + pad
        ex0, ex1 = min(ex0, fx0 + 0.1 * fw), max(ex1, fx1 - 0.1 * fw)
    else:
        ex0, ex1 = fx0 + 0.05 * fw, fx1 - 0.05 * fw
        ey0, ey1 = fy0 + 0.18 * fh, fy0 + 0.56 * fh
    ey1 = min(ey1, mouth[1] - 1)
    eyes = [ex0, ey0, ex1, ey1]

    def clip(r):
        x0, y0, x1, y1 = (int(round(v)) for v in r)
        x0, y0 = max(0, min(x0, w - 2)), max(0, min(y0, h - 2))
        x1, y1 = min(w, max(x0 + 2, x1)), min(h, max(y0 + 2, y1))
        return [x0, y0, x1, y1]

    return {
        "face": clip([fx0, fy0, fx1 + 1, fy1 + 1]),
        "mouth": clip(mouth),
        "eyes": [clip(eyes)],
        "method": method,
    }


def valid_rect(r, w, h):
    if not (isinstance(r, list) and len(r) == 4 and all(isinstance(v, int) and not isinstance(v, bool) for v in r)):
        return False
    x0, y0, x1, y1 = r
    return 0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h and (x1 - x0) * (y1 - y0) <= w * h


def check_rects(rects, w, h):
    if not isinstance(rects, dict):
        raise PatchError("rects.json: not an object")
    m = rects.get("mouth")
    eyes = rects.get("eyes")
    if not valid_rect(m, w, h):
        raise PatchError(f"rects.json: bad mouth rectangle {m!r}")
    if not isinstance(eyes, list) or not 1 <= len(eyes) <= 4 or not all(valid_rect(e, w, h) for e in eyes):
        raise PatchError(f"rects.json: bad eyes rectangles {eyes!r}")
    return m, eyes


def crop_box(rects, w, h, margin):
    boxes = [rects["mouth"]] + list(rects["eyes"])
    x0 = max(0, min(b[0] for b in boxes) - margin)
    y0 = max(0, min(b[1] for b in boxes) - margin)
    x1 = min(w, max(b[2] for b in boxes) + margin)
    y1 = min(h, max(b[3] for b in boxes) + margin)
    return [x0, y0, x1, y1]


def on_white(a):
    al = a[..., 3:4].astype(np.float32) / 255.0
    rgb = a[..., :3].astype(np.float32) * al + 255.0 * (1 - al)
    return np.clip(np.rint(rgb), 0, 255).astype(np.uint8)


def make_face(a, box, zoom):
    x0, y0, x1, y1 = box
    crop = on_white(a[y0:y1, x0:x1])
    im = Image.fromarray(crop).resize(((x1 - x0) * zoom, (y1 - y0) * zoom), Image.LANCZOS)
    return np.array(im, dtype=np.uint8)


# ---------------------------------------------------------------- prompts


def prompt_text(name, kinds, size):
    w, h = size
    lines = [
        f"# {name} — Gemini などに渡す指示文(face.png と一緒に)",
        "# 1 枚ずつ別の会話(または別の依頼)で、下の【共通】と【n 枚目】を続けて貼ってください。",
        "# 出てきた画像は out/ に、括弧の中の名前で保存します。",
        "",
        "【共通】",
        "添付の画像は、アニメ絵の人物の顔の部分です。この画像をもとに、次の点を必ず守って 1 枚の画像を作ってください。",
        "- 同じ人物・同じ絵柄・同じ線(太さ・色)・同じ塗り(色・影の形)・同じ大きさのままにする。",
        f"- 画像の縦横比({w}×{h})、顔の位置と大きさ、構図、背景の白は変えない。切り抜き・回転・余白や枠の追加をしない(解像度が上がるのは構わない)。",
        "- 指定した部分(口、または目)以外は描き直さない。髪・前髪・顔の輪郭・眉・鼻・耳・首・服・メガネは、元の画像のまま一切変えない。",
        "- 新しい描き込み(汗・涙・頬の赤み・効果線・文字・影の追加など)をしない。写実的にしない。元の画像と同じ平らなアニメ塗りにする。",
        "- 結果は 1 枚の画像だけで返す(並べた一覧や比較画像にしない)。",
        "",
    ]
    n = 0
    for k in kinds:
        n += 1
        if k in VOWELS:
            lines += [
                f"【{n} 枚目】({k}.png)",
                f"口だけを、日本語の「{KIND_JA[k]}」と発音しているときの形に変えてください。"
                "目・眉は元のまま開いた状態で、口の周り以外は変えないでください。",
                "",
            ]
        else:
            lines += [
                f"【{n} 枚目】(blink.png)",
                "目だけを、まばたきで軽く閉じた状態(まぶたを下ろした閉じ目)に変えてください。"
                "口は元の閉じた形のまま、眉・前髪・メガネは変えないでください。",
                "",
            ]
    return "\n".join(lines)


# ---------------------------------------------------------------- prepare


def draw_rects(img_rgb, rects, scale=1, offset=(0, 0)):
    im = Image.fromarray(img_rgb).convert("RGB")
    d = ImageDraw.Draw(im)
    ox, oy = offset

    def box(r, col):
        d.rectangle([(r[0] - ox) * scale, (r[1] - oy) * scale, (r[2] - ox) * scale - 1, (r[3] - oy) * scale - 1], outline=col)

    box(rects["mouth"], (255, 0, 0))
    for e in rects["eyes"]:
        box(e, (0, 90, 255))
    return im


def prepare(args):
    base = args.base
    missing = read_json(args.missing)
    need = pictures_needed(missing)
    counts = count_lines(args.scripts, need)
    names = sorted(need, key=lambda n: (-counts[n]["lines"], n))
    if args.only:
        bad = [n for n in args.only if n not in need]
        for n in bad:
            print(f"warning: {n} is not in missing_all.json", file=sys.stderr)
    os.makedirs(args.work, exist_ok=True)
    early = {"ep01", "ep02"}
    rows, prio, tiles = [], [], []
    for rank, name in enumerate(names, 1):
        eps = sorted(counts[name]["episodes"])
        entry = {
            "rank": rank, "name": name, "lines": counts[name]["lines"], "episodes": eps,
            "ep01_02": bool(early & set(eps)), "kinds": need[name],
        }
        prio.append(entry)
        rows.append(f"{rank}\t{name}\t{entry['lines']}\t{'yes' if entry['ep01_02'] else ''}\t{' '.join(need[name])}\t{','.join(eps)}")
        if args.only and name not in args.only:
            continue
        try:
            tile = prepare_one(args, name, need[name], entry)
            if tile is not None:
                tiles.append(tile)
        except (PatchError, ValueError, KeyError, TypeError, OSError, MemoryError) as e:
            entry["error"] = str(e)
            print(f"{name}: {e}", file=sys.stderr)
    if not args.only:
        with open(os.path.join(args.work, "priority.tsv"), "w", encoding="utf-8") as f:
            f.write("rank\tname\tlines\tep01_02\tkinds\tepisodes\n" + "\n".join(rows) + "\n")
        write_json(os.path.join(args.work, "priority.json"), {"base": base, "pictures": prio})
        if tiles:
            review_sheet(tiles, os.path.join(args.work, "_rects_review.png"))
    print(f"prepared {len(tiles)} folder(s) in {args.work}")
    return 0


def prepare_one(args, name, kinds, entry):
    src = find_source(name, args.root, args.sprites)
    if src is None:
        raise PatchError("source sprite not found")
    a = load_rgba(src, MAX_SPRITE_DIM)
    h, w = a.shape[:2]
    d = os.path.join(args.work, name)
    os.makedirs(os.path.join(d, "out"), exist_ok=True)
    rp = os.path.join(d, "rects.json")
    rects = None
    if os.path.isfile(rp):
        try:
            old = read_json(rp)
            if isinstance(old, dict) and (old.get("edited") is True or not args.overwrite):
                check_rects(old, w, h)
                rects = old
        except PatchError as e:
            print(f"{name}: {e}; estimating again", file=sys.stderr)
    if rects is None:
        rects = estimate_rects(a)
        rects["edited"] = False
        write_json(rp, rects)
    check_rects(rects, w, h)
    box = crop_box(rects, w, h, args.margin)
    side = max(box[2] - box[0], box[3] - box[1])
    zoom = max(1, min(args.zoom, MAX_FACE_SIDE // max(1, side)))
    face = make_face(a, box, zoom)
    save_png(os.path.join(d, "face.png"), face)
    pv = draw_rects(face, rects, zoom, (box[0], box[1]))
    pv.save(os.path.join(d, "rects_preview.png"))
    with open(os.path.join(d, "prompt.txt"), "w", encoding="utf-8") as f:
        f.write(prompt_text(name, kinds, (face.shape[1], face.shape[0])))
    meta = {
        "name": name, "source": src.replace("\\", "/"), "sourceSha256": sha256(src), "size": [w, h],
        "box": box, "zoom": zoom, "kinds": kinds, "lines": entry["lines"], "episodes": entry["episodes"],
        "rank": entry["rank"],
    }
    write_json(os.path.join(d, "meta.json"), meta)
    return name, np.array(pv)


def review_sheet(tiles, path, cols=9):
    cw = min(360, max(t.shape[1] for _, t in tiles))
    ch = min(360, max(t.shape[0] for _, t in tiles)) + 14
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new("RGB", (cw * cols, ch * rows), (40, 40, 40))
    d = ImageDraw.Draw(sheet)
    for i, (name, t) in enumerate(tiles):
        im = Image.fromarray(t)
        im.thumbnail((cw - 4, ch - 18))
        x, y = (i % cols) * cw, (i // cols) * ch
        sheet.paste(im, (x + 2, y + 14))
        d.text((x + 3, y + 1), f"{i + 1}. {name}", fill=(255, 255, 0))
    sheet.save(path)


# ---------------------------------------------------------------- alignment


def gray(rgb):
    return rgb[..., 0].astype(np.float32) * 0.299 + rgb[..., 1] * 0.587 + rgb[..., 2] * 0.114


def ncc(a, b, m):
    if int(m.sum()) < 16:
        return -1.0
    x = a[m].astype(np.float64)
    y = b[m].astype(np.float64)
    x -= x.mean()
    y -= y.mean()
    den = math.sqrt(float((x * x).sum()) * float((y * y).sum()))
    if not den > 1e-6:
        return -1.0
    return float((x * y).sum() / den)


def resize_arr(arr, w, h, resample=None):
    w, h = max(1, int(w)), max(1, int(h))
    im = Image.fromarray(arr)
    return np.array(im.resize((w, h), resample if resample is not None else Image.LANCZOS))


def warp(src, s, tx, ty, shape):
    """Sample `src` (h, w[, c]) at face pixels: face = s * src + t. -> (values, valid mask)."""
    hh, ww = shape
    v, u = np.mgrid[0:hh, 0:ww].astype(np.float32)
    p = (u - tx) / s
    q = (v - ty) / s
    sh, sw = src.shape[:2]
    valid = (p >= 0) & (q >= 0) & (p <= sw - 1) & (q <= sh - 1)
    p = np.clip(p, 0, sw - 1)
    q = np.clip(q, 0, sh - 1)
    p0 = np.floor(p).astype(np.int32)
    q0 = np.floor(q).astype(np.int32)
    p1 = np.minimum(p0 + 1, sw - 1)
    q1 = np.minimum(q0 + 1, sh - 1)
    fp = p - p0
    fq = q - q0
    s32 = src.astype(np.float32)
    if s32.ndim == 3:
        fp = fp[..., None]
        fq = fq[..., None]
    top = s32[q0, p0] * (1 - fp) + s32[q0, p1] * fp
    bot = s32[q1, p0] * (1 - fp) + s32[q1, p1] * fp
    return top * (1 - fq) + bot * fq, valid


def coarse_search(F, M, O, scales, R):
    """Integer shifts at one level: best (score, s, tx, ty) of O scaled by each s onto F."""
    hf, wf = F.shape
    best = (-2.0, 1.0, 0, 0)
    need = max(16, int(M.sum() * 0.85))
    for s in scales:
        wo, ho = int(round(O.shape[1] * s)), int(round(O.shape[0] * s))
        if wo < 4 or ho < 4 or wo > 4 * wf + 64 or ho > 4 * hf + 64:
            continue
        Os = resize_arr(O.astype(np.uint8), wo, ho, Image.BILINEAR).astype(np.float32)
        txs = range(min(0, wf - wo) - R, max(0, wf - wo) + R + 1)
        tys = range(min(0, hf - ho) - R, max(0, hf - ho) + R + 1)
        if len(txs) * len(tys) > 40000:
            continue
        P = np.full((ho + 2 * hf + 2 * R, wo + 2 * wf + 2 * R), np.nan, np.float32)
        oy, ox = hf + R, wf + R
        P[oy:oy + ho, ox:ox + wo] = Os
        for ty in tys:
            for tx in txs:
                win = P[oy - ty:oy - ty + hf, ox - tx:ox - tx + wf]
                m = M & ~np.isnan(win)
                if int(m.sum()) < need:
                    continue
                sc = ncc(F, win, m)
                if sc > best[0]:
                    best = (sc, s, tx, ty)
    return best


def align(face_rgb, out_rgb, exclude):
    """-> dict(score, s, tx, ty, src) where face ≈ s * src + t and `src` is the pre-scaled result."""
    F = gray(face_rgb)
    O = gray(out_rgb)
    hf, wf = F.shape
    M = ~exclude
    # coarse level: the face about 80 px wide
    d = max(1.0, wf / 80.0)
    Fc = resize_arr(F.astype(np.uint8), wf / d, hf / d, Image.BOX).astype(np.float32)
    Mc = resize_arr((M * 255).astype(np.uint8), wf / d, hf / d, Image.BOX) > 250
    inits = sorted({round(wf / out_rgb.shape[1], 4), round(hf / out_rgb.shape[0], 4)})
    scales = [s0 * f / d for s0 in inits for f in np.linspace(0.84, 1.19, 15)]
    R = max(3, int(Fc.shape[1] * 0.12))
    sc, s, tx, ty = coarse_search(Fc, Mc, O, scales, R)
    if sc < 0:
        raise PatchError("no placement covers the face")
    s_full = s * d  # out -> face pixels
    # pre-scale the result to face resolution, then refine with a pattern search
    wo, ho = int(round(out_rgb.shape[1] * s_full)), int(round(out_rgb.shape[0] * s_full))
    if wo < 4 or ho < 4 or wo * ho > MAX_PIXELS:
        raise PatchError("scale out of range")
    src = resize_arr(out_rgb, wo, ho, Image.LANCZOS)
    Sg = gray(src)
    # parameters: scale about the face centre, then a shift (decouples scale and offset)
    cx, cy = (wf - 1) / 2.0, (hf - 1) / 2.0
    params = [1.0, tx * d, ty * d]
    steps = [0.02, d, d]

    def full(p):
        return p[0], (1 - p[0]) * cx + p[1], (1 - p[0]) * cy + p[2]

    def score(p):
        if not 0.7 < p[0] < 1.4:
            return -2.0
        s_, tx_, ty_ = full(p)
        vals, valid = warp(Sg, s_, tx_, ty_, (hf, wf))
        m = M & valid
        if int(m.sum()) < int(M.sum() * 0.85):
            return -2.0
        return ncc(F, vals, m)

    # a small grid around the coarse answer first (the correlation of flat cel shading has side peaks)
    best = (score(params), params)
    for fs in np.linspace(-0.03, 0.03, 13):
        for fx in np.linspace(-1.5, 1.5, 7):
            for fy in np.linspace(-1.5, 1.5, 7):
                q = [1.0 + float(fs), params[1] + float(fx) * d, params[2] + float(fy) * d]
                v = score(q)
                if v > best[0]:
                    best = (v, q)
    cur, params = best
    steps = [0.0025, 0.25 * d, 0.25 * d]
    for _ in range(300):
        improved = False
        for i in range(3):
            for sign in (1, -1):
                q = list(params)
                q[i] += sign * steps[i]
                v = score(q)
                if v > cur + 1e-6:
                    params, cur, improved = q, v, True
        if not improved:
            steps = [steps[0] / 2, steps[1] / 2, steps[2] / 2]
            if steps[1] < 0.1 and steps[0] < 0.0005:
                break
    s_, tx_, ty_ = full(params)
    return {"score": cur, "s": s_, "tx": tx_, "ty": ty_, "src": src, "scaleFromResult": s_full * s_}


# ---------------------------------------------------------------- paste


def feather_weights(rect, feather):
    x0, y0, x1, y1 = rect
    yy, xx = np.mgrid[y0:y1, x0:x1]
    dist = np.minimum(np.minimum(xx - x0, x1 - 1 - xx), np.minimum(yy - y0, y1 - 1 - yy)).astype(np.float32)
    return np.clip((dist + 1) / (feather + 1), 0, 1)


def color_fit(face, warped, m):
    gains, offs = [], []
    out = warped.copy()
    for c in range(3):
        x = warped[..., c][m].astype(np.float64)
        y = face[..., c][m].astype(np.float64)
        vx = float(x.var()) if x.size else 0.0
        if x.size < 32 or vx < 1.0:
            g, b = 1.0, 0.0
        else:
            g = float(((x - x.mean()) * (y - y.mean())).mean() / vx)
            g = min(1.25, max(0.8, g))
            b = float(y.mean() - g * x.mean())
            b = min(40.0, max(-40.0, b))
        out[..., c] = warped[..., c] * g + b
        gains.append(round(g, 4))
        offs.append(round(b, 2))
    return np.clip(out, 0, 255), gains, offs


def change_mask(new, old, threshold, grow=2):
    """Soft weights (0..1) that are high only where `new` really differs from `old` (the line, the mouth, the lid).

    A generator redraws the whole patch a little softer and in slightly other skin tones; pasting the whole
    rectangle shows its edge as a box. Only pixels that differ by `threshold` or more (in any channel), grown by
    `grow` pixels and blurred once, are taken; the rest of the rectangle stays as the sprite has it.
    """
    d = np.abs(new.astype(np.float32) - old[..., :3].astype(np.float32)).max(axis=2)
    m = d >= threshold
    for _ in range(max(0, grow)):
        p = np.pad(m, 1)
        m = p[1:-1, 1:-1] | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
    p = np.pad(m.astype(np.float32), 1, mode="edge")
    soft = sum(p[dy:dy + m.shape[0], dx:dx + m.shape[1]] for dy in range(3) for dx in range(3)) / 9.0
    return np.clip(soft * 1.5, 0, 1)


def ring_offset(new, old, width=2):
    """Per-channel shift that makes the border ring of `new` match `old` (the ring is skin in both)."""
    h, w = new.shape[:2]
    if h < 2 * width + 2 or w < 2 * width + 2:
        return np.zeros(3, np.float32)
    ring = np.ones((h, w), bool)
    ring[width:h - width, width:w - width] = False
    opaque = old[..., 3] > 0 if old.shape[2] > 3 else np.ones((h, w), bool)
    ring &= opaque
    if int(ring.sum()) < 8:
        return np.zeros(3, np.float32)
    diff = old[..., :3].astype(np.float32)[ring] - new[ring]
    return np.clip(np.median(diff, axis=0), -40, 40).astype(np.float32)


def paste_one(src_a, face, meta, rects, kind, out_rgb, feather, min_score, diff_threshold=18):
    """-> (result RGBA, info). Raises PatchError when the result cannot be used."""
    h, w = src_a.shape[:2]
    box, zoom = meta["box"], meta["zoom"]
    hf, wf = face.shape[:2]
    targets = [rects["mouth"]] if kind in VOWELS else list(rects["eyes"])
    every = [rects["mouth"]] + list(rects["eyes"])
    exclude = np.zeros((hf, wf), bool)
    grow = 2 * zoom
    for r in every:
        x0 = max(0, (r[0] - box[0]) * zoom - grow)
        y0 = max(0, (r[1] - box[1]) * zoom - grow)
        x1 = min(wf, (r[2] - box[0]) * zoom + grow)
        y1 = min(hf, (r[3] - box[1]) * zoom + grow)
        exclude[y0:y1, x0:x1] = True
    if int((~exclude).sum()) < 64:
        raise PatchError("the rectangles cover the whole face; nothing left to align with")
    al = align(face, out_rgb, exclude)
    info = {
        "score": round(al["score"], 4), "scale": round(al["scaleFromResult"], 5),
        "offset": [round(al["tx"], 2), round(al["ty"], 2)], "resultSize": [out_rgb.shape[1], out_rgb.shape[0]],
    }
    if al["score"] < min_score:
        raise PatchError(f"the result does not match face.png (score {al['score']:.3f} < {min_score})")
    vals, valid = warp(al["src"], al["s"], al["tx"], al["ty"], (hf, wf))
    m = ~exclude & valid
    vals, gains, offs = color_fit(face.astype(np.float32), vals, m)
    info["colour"] = {"gain": gains, "offset": offs}
    res = src_a.copy()
    allowed = np.zeros((h, w), bool)
    for r in targets:
        fx0, fy0 = (r[0] - box[0]) * zoom, (r[1] - box[1]) * zoom
        fx1, fy1 = (r[2] - box[0]) * zoom, (r[3] - box[1]) * zoom
        if fx0 < 0 or fy0 < 0 or fx1 > wf or fy1 > hf:
            raise PatchError(f"rectangle {r} is outside face.png")
        if not bool(valid[fy0:fy1, fx0:fx1].all()):
            raise PatchError(f"the result does not cover rectangle {r}")
        rw, rh = r[2] - r[0], r[3] - r[1]
        new = vals[fy0:fy1, fx0:fx1].reshape(rh, zoom, rw, zoom, 3).mean(axis=(1, 3))
        wgt = feather_weights(r, feather)
        old = res[r[1]:r[3], r[0]:r[2]]
        if diff_threshold > 0:
            new = np.clip(new + ring_offset(new, old), 0, 255)
            wgt = wgt * change_mask(new, old, diff_threshold)
        opaque = (src_a[r[1]:r[3], r[0]:r[2], 3] > 0).astype(np.float32)
        wgt = (wgt * opaque)[..., None]
        blended = old[..., :3].astype(np.float32) * (1 - wgt) + new * wgt
        old[..., :3] = np.clip(np.rint(blended), 0, 255).astype(np.uint8)
        allowed[r[1]:r[3], r[0]:r[2]] = True
    changed = np.any(res != src_a, axis=2)
    info["changedPixels"] = int(changed.sum())
    info["changedOutsideRects"] = int((changed & ~allowed).sum())
    info["alphaChanged"] = int((res[..., 3] != src_a[..., 3]).sum())
    if info["changedOutsideRects"] or info["alphaChanged"]:
        raise PatchError("internal check failed: pixels outside the rectangles changed")
    return res, info


def check_tile(src_a, res, rects, kind, box, scale=3):
    x0, y0, x1, y1 = box
    o = on_white(src_a[y0:y1, x0:x1]).astype(np.float32)
    r = on_white(res[y0:y1, x0:x1])
    diff = np.abs(res[y0:y1, x0:x1, :3].astype(np.int32) - src_a[y0:y1, x0:x1, :3]).max(axis=2)
    faded = o * 0.45 + 255 * 0.55
    k = np.clip(diff / 64.0, 0, 1)[..., None]
    k = np.where(diff[..., None] > 0, np.maximum(k, 0.35), 0)
    over = faded * (1 - k) + np.array([255, 0, 0], np.float32) * k
    pair = np.concatenate([r, np.full((y1 - y0, 2, 3), 80, np.uint8), np.clip(over, 0, 255).astype(np.uint8)], axis=1)
    im = Image.fromarray(pair).resize((pair.shape[1] * scale, pair.shape[0] * scale), Image.NEAREST)
    d = ImageDraw.Draw(im)
    targets = [rects["mouth"]] if kind in VOWELS else rects["eyes"]
    off = (x1 - x0 + 2) * scale
    for t in targets:
        d.rectangle([(t[0] - x0) * scale + off, (t[1] - y0) * scale, (t[2] - x0) * scale + off - 1, (t[3] - y0) * scale - 1], outline=(0, 90, 255))
    d.text((3, 2), kind, fill=(255, 0, 255))
    return np.array(im)


def paste(args):
    for prot in (args.sprites, args.root, os.path.join(args.base, "eve_out")):
        if prot and inside(args.out, prot):
            raise PatchError(f"refusing to write into {prot}")
    os.makedirs(os.path.join(args.out, "_check"), exist_ok=True)
    try:
        names = sorted(n for n in os.listdir(args.work) if NAME_RE.match(n) and os.path.isdir(os.path.join(args.work, n)))
    except OSError as e:
        raise PatchError(f"{args.work}: {e}") from None
    if args.only:
        names = [n for n in names if n in args.only]
    rp = os.path.join(args.out, "paste_report.json")
    report = {}
    if os.path.isfile(rp):
        try:
            old = read_json(rp)
            report = old.get("pictures", {}) if isinstance(old, dict) else {}
        except PatchError:
            report = {}
    done = failed = 0
    touched = []
    for name in names[:MAX_PICTURES]:
        d = os.path.join(args.work, name)
        outdir = os.path.join(d, "out")
        present = [k for k in KINDS if os.path.isfile(os.path.join(outdir, k + ".png"))]
        if not present:
            continue
        touched.append(name)
        entry = {"kinds": {}}
        try:
            meta = read_json(os.path.join(d, "meta.json"))
            src = meta.get("source") if isinstance(meta, dict) else None
            if not isinstance(src, str) or sha256(src) != meta.get("sourceSha256"):
                raise PatchError("the source sprite changed since prepare (run prepare --only again)")
            src_a = load_rgba(src, MAX_SPRITE_DIM)
            h, w = src_a.shape[:2]
            if meta.get("size") != [w, h]:
                raise PatchError("meta.json size does not match the source")
            rects = read_json(os.path.join(d, "rects.json"))
            check_rects(rects, w, h)
            box, zoom = meta.get("box"), meta.get("zoom")
            if not valid_rect(box, w, h) or not isinstance(zoom, int) or not 1 <= zoom <= 16:
                raise PatchError("meta.json: bad box or zoom")
            for r in [rects["mouth"]] + rects["eyes"]:
                if r[0] < box[0] or r[1] < box[1] or r[2] > box[2] or r[3] > box[3]:
                    raise PatchError("rects.json changed since prepare (run prepare --only again)")
            face = load_rgba(os.path.join(d, "face.png"))[..., :3]
            if face.shape[:2] != ((box[3] - box[1]) * zoom, (box[2] - box[0]) * zoom):
                raise PatchError("face.png does not match meta.json (run prepare --only again)")
        except (PatchError, ValueError, KeyError, TypeError, AttributeError) as e:
            entry["error"] = str(e)
            report[name] = entry
            failed += 1
            print(f"{name}: {e}", file=sys.stderr)
            continue
        tiles = []
        for kind in present:
            target = os.path.join(args.out, f"{name}_{kind}.png")
            ke = {"result": os.path.join(outdir, kind + ".png").replace("\\", "/")}
            if os.path.exists(target) and not args.overwrite:
                prev = (report.get(name) or {}).get("kinds", {}).get(kind)
                if isinstance(prev, dict) and prev.get("status") == "ok" and prev.get("file"):
                    ke = prev  # already pasted and recorded: the record stays as it was
                else:
                    ke["status"] = "kept (exists; --overwrite to replace)"
                entry["kinds"][kind] = ke
                continue
            try:
                out_rgb = on_white(load_rgba(os.path.join(outdir, kind + ".png")))
                res, info = paste_one(src_a, face, meta, rects, kind, out_rgb, args.feather, args.min_score,
                                      args.diff_threshold)
                save_png(target, res)
                ke.update(info)
                ke["status"] = "ok"
                ke["file"] = target.replace("\\", "/")
                tiles.append(check_tile(src_a, res, rects, kind, box))
                done += 1
            except (PatchError, ValueError, KeyError, TypeError, OSError, MemoryError) as e:
                ke["status"] = "failed"
                ke["error"] = str(e)
                failed += 1
                print(f"{name} {kind}: {e}", file=sys.stderr)
            entry["kinds"][kind] = ke
        if tiles:
            wmax = max(t.shape[1] for t in tiles)
            tiles = [np.pad(t, ((0, 4), (0, wmax - t.shape[1]), (0, 0)), constant_values=40) for t in tiles]
            Image.fromarray(np.concatenate(tiles, axis=0)).save(os.path.join(args.out, "_check", name + ".png"))
            entry["check"] = os.path.join(args.out, "_check", name + ".png").replace("\\", "/")
        entry["source"] = meta.get("source")
        report[name] = entry
        write_json(os.path.join(args.out, "_check", name + ".json"), entry)
    merge_report(rp, report, touched)
    print(f"pasted {done} file(s), {failed} failure(s); report: {rp}")
    return 0 if failed == 0 else 1


# ---------------------------------------------------------------- dummy


def dummy(args):
    """Stand-in for the generator: face.png rescaled and moved, the mouth (and eyes) altered."""
    d = os.path.join(args.work, args.name)
    meta = read_json(os.path.join(d, "meta.json"))
    rects = read_json(os.path.join(d, "rects.json"))
    face = load_rgba(os.path.join(d, "face.png"))[..., :3]
    box, zoom = meta["box"], meta["zoom"]
    os.makedirs(os.path.join(d, "out"), exist_ok=True)
    hf, wf = face.shape[:2]
    for n, kind in enumerate(meta.get("kinds", KINDS)):
        f = face.copy()
        regs = [rects["mouth"]] if kind in VOWELS else rects["eyes"]
        for r in regs:
            x0, y0 = (r[0] - box[0]) * zoom, (r[1] - box[1]) * zoom
            x1, y1 = (r[2] - box[0]) * zoom, (r[3] - box[1]) * zoom
            dy = min((n % 3 + 1) * zoom, max(0, (y1 - y0) // 3))  # moved down a little: a visible change
            if dy:
                f[y0 + dy:y1, x0:x1] = face[y0:y1 - dy, x0:x1]
        scale = 1.0 + 0.04 * (n % 3)
        big = resize_arr(f, wf * scale, hf * scale, Image.LANCZOS)
        canvas = np.full((big.shape[0] + 40, big.shape[1] + 30, 3), 255, np.uint8)
        ox, oy = 11 + n, 23 - n
        canvas[oy:oy + big.shape[0], ox:ox + big.shape[1]] = big
        save_png(os.path.join(d, "out", kind + ".png"), canvas)
    print(f"dummy results written to {os.path.join(d, 'out')}")
    return 0


# ---------------------------------------------------------------- main


def main(argv=None):
    if _IMPORT_ERROR:
        print(f"error: needs numpy and Pillow ({_IMPORT_ERROR})", file=sys.stderr)
        return 2
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("prepare", "paste", "dummy"))
    ap.add_argument("--base", default="E:/filmcraft_JPN")
    ap.add_argument("--missing")
    ap.add_argument("--scripts")
    ap.add_argument("--root", help="the dump (only read)")
    ap.add_argument("--sprites", help="existing variants (only read)")
    ap.add_argument("--work")
    ap.add_argument("--out")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--name")
    ap.add_argument("--overwrite", action="store_true")
    ap.add_argument("--zoom", type=int, default=3)
    ap.add_argument("--margin", type=int, default=10)
    ap.add_argument("--feather", type=int, default=2)
    ap.add_argument("--min-score", type=float, default=0.8)
    ap.add_argument("--diff-threshold", type=int, default=18,
                    help="paste only pixels that differ from the sprite by this much (0 = the whole rectangle, as before)")
    args = ap.parse_args(argv)
    b = args.base
    args.missing = args.missing or os.path.join(b, "eve_out_v2", "assets", "missing_all.json")
    args.scripts = args.scripts or os.path.join(b, "eve_out_v2", "read_fix")
    args.root = args.root or os.path.join(b, "PS2_EVE_Bursterror解析データ")
    args.sprites = args.sprites or os.path.join(b, "eve_sprites")
    args.work = args.work or os.path.join(b, "eve_out_v2", "gen_work")
    args.out = args.out or os.path.join(b, "eve_out_v2", "sprites_gen")
    if not 1 <= args.zoom <= 8 or not 0 <= args.margin <= 200 or not 0 <= args.feather <= 20:
        print("error: --zoom 1..8, --margin 0..200, --feather 0..20", file=sys.stderr)
        return 2
    if not 0 <= args.diff_threshold <= 255:
        print("error: --diff-threshold 0..255", file=sys.stderr)
        return 2
    if not -1.0 <= args.min_score <= 1.0:
        print("error: --min-score -1..1", file=sys.stderr)
        return 2
    if args.only:
        args.only = [n for n in args.only if NAME_RE.match(n)]
    try:
        if args.command == "prepare":
            return prepare(args)
        if args.command == "paste":
            return paste(args)
        if not args.name or not NAME_RE.match(args.name):
            print("error: dummy needs --name <sprite>", file=sys.stderr)
            return 2
        return dummy(args)
    except PatchError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (OSError, MemoryError, ValueError, KeyError, TypeError) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
