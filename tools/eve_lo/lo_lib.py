#!/usr/bin/env python3
"""Index the images, movies, BGM and SFX of EVE The Lost One for the FilmCraft series (read-only on the dump).

    python tools/eve_lo/lo_assets.py index            # writes <OUT>/index.json
    python tools/eve_lo/lo_assets.py variants         # writes the full-size mouth / blink pictures
    python tools/eve_lo/lo_assets.py check            # resolves every reference of every script, overlay checks

index.json keys: see README.md written next to it. Member keys are exactly the ones the disassembled
scripts print, e.g. `disc1:SCEN000/SCEN000.BIN#1`, `disc2:PRG/PRG.BIN#15`.
"""

from __future__ import annotations

import argparse
import glob
import io
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lo_common import (DUMP, OUT, TMP, find_dir, parse_member, parse_scripts, read_tsv)  # noqa: E402,F401

from PIL import Image  # noqa: E402

IMG = os.path.join(DUMP, "02_画像")
FFPROBE = "ffprobe"


def rel(p: str) -> str:
    """Path under the dump, with forward slashes."""
    return os.path.relpath(p, DUMP).replace("\\", "/")


# ----------------------------------------------------------------------------------- image files

def scan_images():
    """name tables of the converted PNGs: prefix -> files."""
    scene_dir = find_dir(IMG, "01_")
    tose_dir = find_dir(IMG, "02_")
    sys_dir = find_dir(IMG, "03_")
    plain = {}   # (SCENnnn, num) -> path
    tose = defaultdict(lambda: {"base": None, "parts": {}, "frames": {}})  # (SCENnnn, num)
    for scen in sorted(os.listdir(scene_dir)):
        for n in os.listdir(os.path.join(scene_dir, scen)):
            m = re.match(r"^(SCEN\d+)_(\d{4})(?:_[^.]*)?\.png$", n)
            if m:
                plain[(m.group(1), int(m.group(2)))] = os.path.join(scene_dir, scen, n)
    for scen in sorted(os.listdir(tose_dir)):
        for n in os.listdir(os.path.join(tose_dir, scen)):
            p = os.path.join(tose_dir, scen, n)
            m = re.match(r"^(SCEN\d+)_(\d{4})_基本\.png$", n)
            if m:
                tose[(m.group(1), int(m.group(2)))]["base"] = p
                continue
            m = re.match(r"^(SCEN\d+)_(\d{4})_差分(\d+)（(\d+)コマ）\.png$", n)
            if m:
                tose[(m.group(1), int(m.group(2)))]["parts"][int(m.group(3))] = p
                continue
            m = re.match(r"^(SCEN\d+)_(\d{4})_差分(\d+)_コマ(\d+)_合成\.png$", n)
            if m:
                tose[(m.group(1), int(m.group(2)))]["frames"][(int(m.group(3)), int(m.group(4)))] = p
    system = defaultdict(list)  # num -> [paths]
    for n in sorted(os.listdir(sys_dir)):
        m = re.match(r"^PRG_d(\d)_(\d{4})_", n)
        if m:
            system[(int(m.group(1)), int(m.group(2)))].append(os.path.join(sys_dir, n))
    return plain, tose, system


def load_member_table():
    """(disc, archive, num) -> canonical (disc, archive, num) (the first place with the same content)."""
    rows = read_tsv(os.path.join(DUMP, "00_目録", "BIN全メンバー一覧.tsv"))[1:]
    disc_tag = {"Disc 1": "disc1", "Disc 2": "disc2", "Disc 3": "disc3", "Disc 4": "disc4"}
    canon = {}
    kinds = {}
    for r in rows:
        disc = disc_tag.get(r[0].split("（")[0].strip(), r[0])
        key = f"{disc}:{r[1]}#{r[2]}"
        canon[key] = r[8] or key
        kinds[key] = r[7]
    return canon, kinds


def load_tose_parts():
    """member key (first place) -> list of part rows from 02_画像_Tose差分.tsv."""
    rows = read_tsv(os.path.join(DUMP, "00_目録", "02_画像_Tose差分.tsv"))[1:]
    parts = defaultdict(list)
    for r in rows:
        parts[r[0]].append({
            "part": int(r[1]), "frames": int(r[4]), "x": int(r[5]), "y": int(r[6]),
            "w": int(r[7]), "h": int(r[8]), "tim_w": int(r[12]), "tim_h": int(r[13]),
            "head": int(r[3]), "b6": int(r[9]), "b7": int(r[10]),
        })
    return parts


def png_info(p: str):
    with Image.open(p) as im:
        return im.size, im.mode


def scene_disc(tag: str) -> str:
    n = int(tag[4:])
    return "disc1" if n <= 21 else "disc2" if n <= 47 else "disc3"


class Resolver:
    def __init__(self):
        self.plain, self.tose, self.system = scan_images()
        self.canon, self.kinds = load_member_table()
        self.tose_parts = load_tose_parts()

    def canonical(self, key: str) -> str:
        c = self.canon.get(key)
        return c if c else key

    def resolve(self, key: str):
        """-> dict(kind, canonical, path(s)) or None."""
        pm = parse_member(key)
        if not pm:
            return None
        canon = self.canonical(key)
        cm = parse_member(canon)
        disc, arch, num = cm
        if arch.startswith("SCEN"):
            tag = arch.split("/")[0]
            if (tag, num) in self.plain:
                return {"kind": "scene", "canonical": canon, "png": self.plain[(tag, num)]}
            if (tag, num) in self.tose:
                return {"kind": "tose", "canonical": canon, "tose": self.tose[(tag, num)], "tag": tag, "num": num}
            return None
        if arch.startswith("PRG"):
            for d in (1, 2) if disc != "disc2" else (2, 1):
                if (d, num) in self.system:
                    return {"kind": "system", "canonical": canon, "pngs": self.system[(d, num)]}
        return None


def part_rects(R: Resolver, canon: str, t: dict):
    """part number -> (x, y, w, frame_h, frames) from the Tose diff table (key = any member with that content)."""
    # the table is keyed by the first place of each content; the canonical key is that place
    rows = R.tose_parts.get(canon)
    if rows is None:
        # try the other members that share the content
        for k, v in R.canon.items():
            if v == canon and k in R.tose_parts:
                rows = R.tose_parts[k]
                break
    out = {}
    for r in rows or []:
        f = max(1, r["frames"])
        out[r["part"]] = (r["x"], r["y"], r["w"], r["h"] // f, f)
    return out


def get_base(R: Resolver, canon: str, t: dict, rects: dict):
    """The base picture (256x136 RGB). Rebuilt from the composites when the dump lacks the file."""
    if t["base"]:
        return Image.open(t["base"]).convert("RGB"), False
    ks = sorted(rects)
    comp = {k: Image.open(t["frames"][(k, 1)]).convert("RGB") for k in ks if (k, 1) in t["frames"]}
    if not comp:
        return None, True
    first = comp[ks[0]]
    base = first.copy()
    for k in ks:
        x, y, w, fh, _ = rects[k]
        box = (x, y, x + w, y + fh)
        for k2 in ks:
            if k2 == k or k2 not in comp:
                continue
            x2, y2, w2, fh2, _ = rects[k2]
            if x2 + w2 <= x or x + w <= x2 or y2 + fh2 <= y or y + fh <= y2:
                base.paste(comp[k2].crop(box), box[:2])
                break
        else:
            # nothing else covers it: leave the first frame's pixels (best effort)
            pass
    return base, True


# ----------------------------------------------------------------------------------- Tose analysis

VOWELS = ("a", "i", "u", "e", "o")


def region_diff(a: Image.Image, b: Image.Image, box) -> int:
    """Sum of absolute RGB differences between two images inside box."""
    import numpy as np
    aa = np.asarray(a.crop(box).convert("RGB")).astype(int)
    bb = np.asarray(b.crop(box).convert("RGB")).astype(int)
    return int(np.abs(aa - bb).sum())


def dark_count(fr: Image.Image) -> int:
    import numpy as np
    arr = np.asarray(fr.convert("RGBA")).astype(int)
    lum = arr[..., :3].sum(2) / 3
    return int(((lum < 120) & (arr[..., 3] > 0)).sum())


def classify_part(nf: int, w: int, fh: int):
    """-> (role, layout, confidence). Verified by eye on ~30 parts (see README)."""
    if nf == 6:
        return "mouth", "closed+aiueo", "high"
    if nf == 5:
        return "mouth", "aiueo", "high"
    if nf == 2:
        if w >= 24:
            return "eye", "open/closed", "high"
        if w >= 14:
            return "eye", "open/closed", "medium"
        return "other", "small 2-frame (eye of a small figure or an object)", "low"
    if nf == 3 and w >= 20 and fh <= 20:
        return "eye", "3-stage", "low"
    return "other", f"{nf}-frame animation or static overlay", "low"


def analyze_tose(R: Resolver, canon: str, t: dict):
    rects = part_rects(R, canon, t)
    base, rebuilt = get_base(R, canon, t, rects)
    parts = []
    for k in sorted(rects):
        x, y, w, fh, nf = rects[k]
        role, layout, conf = classify_part(nf, w, fh)
        pimg = Image.open(t["parts"][k]).convert("RGBA") if k in t["parts"] else None
        e = {"part": k, "frames": nf, "x": x, "y": y, "w": w, "frame_h": fh, "role": role, "layout": layout,
             "confidence": conf, "cx": x + w / 2, "area": w * fh,
             "part_png": rel(t["parts"][k]) if k in t["parts"] else None,
             "frame_pngs": [rel(t["frames"][(k, j)]) for j in range(1, nf + 1) if (k, j) in t["frames"]]}
        if base is not None and pimg is not None:
            box = (x, y, x + w, y + fh)
            if role == "eye":
                comps = [Image.open(t["frames"][(k, j)]).convert("RGB") for j in range(1, nf + 1)]
                d = [region_diff(base, c, box) for c in comps]
                closed = d.index(max(d)) + 1
                opn = d.index(min(d)) + 1
                e["eye_closed_frame"] = closed
                e["eye_open_frame"] = opn
                e["eye_ratio"] = round(max(d) / (min(d) + 1), 2)
                # the base picture has the eyes open: the frame nearest to it is the open one
                # (checked by eye on 8 scenes); two frames about as far from the base = no blink here
                e["confidence"] = "high" if e["eye_ratio"] >= 1.6 else "medium" if e["eye_ratio"] >= 1.25 else "low"
                if e["w"] < 24 and e["confidence"] == "high":
                    e["confidence"] = "medium"
            elif role == "mouth":
                names = ["closed"] + list(VOWELS) if nf == 6 else list(VOWELS)
                e["mouth_frames"] = {n: i + 1 for i, n in enumerate(names)}
                frames = [pimg.crop((0, j * fh, w, (j + 1) * fh)) for j in range(nf)]
                dk_open = dark_count(frames[names.index("a")])
                comp = base.convert("RGBA").crop((x, y, x + w, y + fh))
                dk_base = dark_count(comp)
                e["base_mouth_open_suspect"] = bool(dk_open and dk_base >= 0.85 * dk_open)
        parts.append(e)
    return base, rebuilt, parts


# ----------------------------------------------------------------------------------- upscaling

def scale2x(arr):
    import numpy as np
    h, w = arr.shape[:2]
    p = np.pad(arr, ((1, 1), (1, 1), (0, 0)), mode="edge")
    E = arr
    B = p[0:h, 1:w + 1]
    D = p[1:h + 1, 0:w]
    F = p[1:h + 1, 2:w + 2]
    H = p[2:h + 2, 1:w + 1]
    eq = lambda a, b: (a == b).all(-1)[..., None]  # noqa: E731
    e0 = np.where(eq(D, B) & ~eq(B, F) & ~eq(D, H), D, E)
    e1 = np.where(eq(B, F) & ~eq(B, D) & ~eq(F, H), F, E)
    e2 = np.where(eq(D, H) & ~eq(D, B) & ~eq(H, F), D, E)
    e3 = np.where(eq(H, F) & ~eq(D, H) & ~eq(B, F), F, E)
    out = np.empty((h * 2, w * 2) + arr.shape[2:], dtype=arr.dtype)
    out[0::2, 0::2] = e0
    out[0::2, 1::2] = e1
    out[1::2, 0::2] = e2
    out[1::2, 1::2] = e3
    return out


def upscale(img: Image.Image, mode: str = "scale4x", factor: int = 4) -> Image.Image:
    """Deterministic, translation-invariant: the mouth/blink variants stay aligned with the base."""
    import numpy as np
    from PIL import ImageFilter
    img = img.convert("RGB")
    if mode == "none" or factor == 1:
        return img
    W, H = img.size
    if mode == "nearest":
        return img.resize((W * factor, H * factor), Image.NEAREST)
    if mode == "lanczos":
        up = img.resize((W * factor, H * factor), Image.LANCZOS)
        return up.filter(ImageFilter.UnsharpMask(radius=1.2, percent=60, threshold=2))
    if mode == "esrgan":
        return esrgan_up(img)
    if mode == "scale4x":
        a = scale2x(scale2x(np.asarray(img)))
        up = Image.fromarray(a)
        up = up.filter(ImageFilter.GaussianBlur(0.7))
        return up
    raise ValueError(mode)


# ----------------------------------------------------------------------------------- movies / bgm / sfx

def ffprobe_duration(path: str):
    try:
        out = subprocess.run([FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
                             capture_output=True, timeout=60).stdout.decode('utf-8', 'replace')
        j = json.loads(out)
        dur = float(j["format"].get("duration", 0))
        v = next((s for s in j["streams"] if s.get("codec_type") == "video"), {})
        has_audio = any(s.get("codec_type") == "audio" for s in j["streams"])
        return round(dur, 3), v.get("width"), v.get("height"), v.get("r_frame_rate"), has_audio
    except Exception:  # noqa: BLE001 - index must not die on one bad file
        return None, None, None, None, None


def index_movies(S: dict):
    allrows = read_tsv(os.path.join(DUMP, "00_目録", "全ファイル一覧.tsv"))[1:]
    by_ref = {}
    files = {}
    for r in allrows:
        if not r[0].startswith("04_動画") or not r[0].lower().endswith(".mp4"):
            continue
        path = r[0].replace("\\", "/")
        name = os.path.basename(path)[:-4]
        refs = [x.strip() for x in re.split(r"[;；]", r[2]) if x.strip()]
        dur, w, h, fps, aud = ffprobe_duration(os.path.join(DUMP, path))
        files[path] = {"name": name, "mp4": path, "size_bytes": int(os.path.getsize(os.path.join(DUMP, path))),
                       "duration_sec": dur, "width": w, "height": h, "fps": fps, "audio": aud,
                       "discs": r[1], "refs": refs, "note": r[6][:200]}
        for ref in refs:
            by_ref[ref] = path
    # numbered table: disc -> no -> file
    table = read_tsv(os.path.join(DUMP, "01_シナリオ", "参照表", "ムービー番号の表.tsv"))[1:]
    by_no = defaultdict(dict)
    for r in table:
        d = re.search(r"Disc (\d)", r[0])
        if d:
            by_no[f"disc{d.group(1)}"][int(r[1])] = r[2]
    uses = []
    unresolved = []
    for scene, addr, disc, name, no, file in S["movie"]:
        key = f"{disc}:{file}"
        path = by_ref.get(key)
        if not path:
            # same name on another disc (same content when the dump kept one copy)
            alt = [p for k, p in by_ref.items() if k.split(":", 1)[1].upper() == file.upper()]
            path = alt[0] if alt else None
        u = {"scene": scene, "addr": addr, "disc": disc, "name": name, "no": no, "file": file, "mp4": path}
        uses.append(u)
        if not path:
            unresolved.append(u)
    return {"files": files, "by_ref": by_ref, "by_number": {d: {str(k): v for k, v in m.items()} for d, m in by_no.items()},
            "uses": uses}, unresolved


def index_bgm(S: dict):
    base = find_dir(os.path.join(DUMP, "03_音声"), "BGM")
    rows = read_tsv(os.path.join(base, "BGM一覧.tsv"))
    head = rows[0]
    col = {n: i for i, n in enumerate(head)}
    songs = {}
    by_number = {}
    for r in rows[1:]:
        wav = rel(os.path.join(base, r[0]))
        nums = [int(x) for x in re.split(r"[,、 ]+", r[col["シナリオのBGM番号"]]) if x.strip().isdigit()]
        e = {"wav": wav, "seq": int(r[col["SEQ番号"]]), "title_en": r[col["曲名（英）"]], "title_ja": r[col["曲名（日）"]],
             "labels": r[col["番号表の札"]], "scenario_numbers": nums, "duration_sec": float(r[col["長さ(秒)"]]),
             "loop_start_sec": float(r[col["ループ開始(秒)"]]), "loop_end_sec": float(r[col["ループ終了(秒)"]]),
             "bpm": r[col["BPM"]], "source_member": r[col["元"]],
             "note": "WAV is rendered from the SEQ/VAB by the dump's own player (not heard); it ends at the loop end"}
        songs[str(e["seq"])] = e
        for n in nums:
            by_number[str(n)] = {"seq": e["seq"], **{k: e[k] for k in ("wav", "title_en", "title_ja", "labels", "duration_sec", "loop_start_sec", "loop_end_sec")}}
    # cross-check with the number table (number -> seq)
    tab = read_tsv(os.path.join(DUMP, "01_シナリオ", "参照表", "BGM番号の表.tsv"))[1:]
    mism = []
    for r in tab:
        n, seq = str(int(r[0])), int(r[3])
        if n not in by_number or by_number[n]["seq"] != seq:
            mism.append({"number": n, "table_seq": seq, "list": by_number.get(n)})
    uses = []
    unresolved = []
    for scene, addr, s, n in S["bgm"]:
        u = {"scene": scene, "addr": addr, "script_string": s, "number": n, "wav": by_number.get(str(n), {}).get("wav")}
        uses.append(u)
        if not u["wav"]:
            unresolved.append(u)
    return {"songs": songs, "by_number": by_number, "table_mismatch": mism, "uses": uses}, unresolved


SFX_CATEGORY = {  # guessed from the names (推定)
    "act": "action / body", "bed": "bed / bedding", "bom": "bomb / explosion", "car": "car", "com": "computer",
    "dis": "disc / misc", "dol": "doll", "doo": "door", "ele": "elevator", "etc": "misc", "fax": "fax",
    "foo": "footstep / food", "gun": "gun", "kno": "knock", "leg": "legs / steps", "noi": "noise",
    "sec": "security", "sou": "sound", "syb": "symbol / misc", "tel": "telephone", "wat": "water",
}


def index_sfx(S: dict):
    base = find_dir(os.path.join(DUMP, "03_音声"), "効果音")
    ui = []
    for r in read_tsv(os.path.join(base, "効果音一覧.tsv"))[1:]:
        if r[2].startswith("本編"):
            ui.append({"wav": rel(os.path.join(base, r[0])), "tone": int(r[3]), "name": r[4].replace(".WAV", ""),
                       "use": r[5], "duration_sec": float(r[8])})
    names = {}
    for scene, addr, n in S["se"]:
        e = names.setdefault(n, {"uses": 0, "scenes": []})
        e["uses"] += 1
        if scene not in e["scenes"]:
            e["scenes"].append(scene)
    for n, e in names.items():
        e["category_guess"] = SFX_CATEGORY.get(n[:3], "unknown")
        e["wav"] = None  # no recording of these names is in the dump
    # SE names that sit in a line's voice slot (15 uses, "台詞と同時")
    voice_slot = []
    rows = read_tsv(os.path.join(DUMP, "01_シナリオ", "全台詞.tsv"))[1:]
    for r in rows:
        v = r[6]
        if v and not re.match(r"^[A-Z]{3}\d{4}$", v):
            voice_slot.append({"scene": r[1], "addr": r[4], "name": v})
    return {"script_se_names": names, "voice_slot_se": voice_slot, "ui_tones": ui,
            "note": "The dump has no WAV for the scenario SE names (tel_08, doo_01, ...); only the 9 UI tones of PRG.BIN#9 exist."}


_ESRGAN = None
_AI_CACHE = {}
ESRGAN_PATH = "C:/Users/Gisa_M3/ComfyUI/models/upscale_models/4x-UltraSharp.pth"


def esrgan_up(img: Image.Image) -> Image.Image:
    """4x-UltraSharp through spandrel (user decision 2026-11-13: AI for all scene pictures). LO_DEVICE=cpu|cuda
    (default cuda), LO_THREADS for the CPU. Identical inputs are computed once (hash cache)."""
    global _ESRGAN
    import hashlib

    import numpy as np
    import torch
    from spandrel import ModelLoader
    img = img.convert("RGB")
    key = hashlib.sha1(img.tobytes() + str(img.size).encode()).hexdigest()
    hit = _AI_CACHE.get(key)
    if hit is not None:
        return hit
    dev = os.environ.get("LO_DEVICE", "cuda")
    if dev == "cpu":
        torch.set_num_threads(int(os.environ.get("LO_THREADS", "6")))
    if _ESRGAN is None:
        _ESRGAN = ModelLoader().load_from_file(ESRGAN_PATH).to(dev).eval()
    x = torch.from_numpy(np.asarray(img).astype("float32") / 255).permute(2, 0, 1)[None].to(dev)
    with torch.no_grad():
        y = _ESRGAN(x)
    out = Image.fromarray((y[0].permute(1, 2, 0).clamp(0, 1).cpu().numpy() * 255).round().astype("uint8"))
    if len(_AI_CACHE) > 64:
        _AI_CACHE.clear()
    _AI_CACHE[key] = out
    return out


def paste_boxes(base_up: Image.Image, var_up: Image.Image, boxes, factor=4, margin=4, feather=6) -> Image.Image:
    """The AI upscale of a variant differs from the AI base outside the changed part (context effects), so take only
    the part boxes (+ margin source px, feathered over `feather` output px) from the variant, the rest from the base."""
    import numpy as np
    W, H = base_up.size
    m = np.zeros((H, W), dtype="float32")
    for x, y, w, h in boxes:
        x0, y0 = (x - margin) * factor, (y - margin) * factor
        x1, y1 = (x + w + margin) * factor, (y + h + margin) * factor
        yy, xx = np.mgrid[0:H, 0:W]
        d = np.minimum.reduce([xx - x0 + 1, x1 - xx, yy - y0 + 1, y1 - yy]).astype("float32")  # >0 inside
        m = np.maximum(m, np.clip(d / feather, 0, 1))
    a = np.asarray(base_up).astype("float32")
    b = np.asarray(var_up).astype("float32")
    o = a + (b - a) * m[..., None]
    return Image.fromarray(o.round().astype("uint8"))
