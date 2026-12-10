# -*- coding: utf-8 -*-
"""Build the asset index for the PS1 game 'EVE The Fatal Attraction' (TFA).

Read-only over the analysis data. Writes two files into the output folder:
  index.json  backgrounds / event CGs / faces / BGM / SE / movies / per-scene usage
  REPORT.md   counts, missing references, picture sizes, 16:9 layout proposal

Inputs (the analysis folder, pick the complete copy):
  00_目録\\全ファイル一覧.tsv        converted path -> original name, content
  00_目録\\素材の使用箇所.tsv        asset name -> scenes (per-scene usage)
  01_シナリオ\\台本\\**\\*.txt        scene scripts, for [背景・CG] [立ち絵] [BGM] [効果音] [ムービー]
  02_画像, 03_音声, 04_動画        the converted files themselves

Python standard library only. ffprobe is never required; with --ffprobe it is
run as an external oracle to cross-check the MP4 metadata read here.
"""

import argparse
import collections
import csv
import datetime
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import wave

PREFERRED_ROOT = r"G:\PS_EVE_TFA解析データ"
FALLBACK_ROOT = r"E:\temp\PS_EVE_TFA解析データ"
DEFAULT_OUT = r"E:\filmcraft_JPN\tfa_out\assets"

CMD_RE = re.compile(r"［([^］]*)］")
USAGE_SCENE_RE = re.compile(r"([^;()]+)\((\d+)\)")
FACE_FILE_RE = re.compile(r"^(?P<id>.+)_(?P<size>小|大)\.png$")
FACE_DIR_RE = re.compile(r"^(?P<abbr>[^_]+)_(?P<name>.+)$")

# Directory names (relative to the analysis root)
D_BG = os.path.join("02_画像", "背景")
D_CLICK = os.path.join("02_画像", "背景", "クリック領域")
D_CG = os.path.join("02_画像", "イベントCG")
D_FACE = os.path.join("02_画像", "顔")
D_STILL_OTHER = [
    os.path.join("02_画像", "地図"),
    os.path.join("02_画像", "UI"),
    os.path.join("02_画像", "CG鑑賞"),
    os.path.join("02_画像", "タイトル"),
]
D_BGM = os.path.join("03_音声", "BGM")
D_SE = os.path.join("03_音声", "ボイス", "se_効果音形式")
D_MOVIE = "04_動画"
D_SCRIPT = os.path.join("01_シナリオ", "台本")
F_FILELIST = os.path.join("00_目録", "全ファイル一覧.tsv")
F_USAGE = os.path.join("00_目録", "素材の使用箇所.tsv")
F_BGM_TABLE = os.path.join("03_音声", "BGM", "BGM一覧.tsv")
F_SE_TABLE = os.path.join("03_音声", "効果音", "効果音一覧.tsv")

TALL_HEIGHT = 240  # a still taller than the 512x240 screen is treated as scrolling
PS1_SCREEN = (512, 240)
TV_FRAME = (640, 480)  # 4:3 display frame per 02_画像 README (x1.25, x2)
TARGET = (1280, 720)


# ---------------------------------------------------------------- readers

def read_text(path):
    with open(path, encoding="utf-8-sig") as f:
        return f.read()


def read_tsv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE)
        rows = list(reader)
    if not rows:
        return [], []
    header = rows[0]
    out = []
    for r in rows[1:]:
        if not any(x.strip() for x in r):
            continue
        r = r + [""] * (len(header) - len(r))
        out.append(dict(zip(header, r)))
    return header, out


def png_info(path):
    with open(path, "rb") as f:
        head = f.read(26)
    if len(head) < 26 or head[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG: " + path)
    w, h = struct.unpack(">II", head[16:24])
    depth, ctype = head[24], head[25]
    mode = {0: "L", 2: "RGB", 3: "P", 4: "LA", 6: "RGBA"}.get(ctype, "?")
    return {"size": [w, h], "mode": "%s %dbit" % (mode, depth)}


def wav_info(path):
    with wave.open(path, "rb") as w:
        frames = w.getnframes()
        rate = w.getframerate()
        return {
            "duration_sec": round(frames / float(rate), 3) if rate else None,
            "sample_rate": rate,
            "channels": w.getnchannels(),
            "sample_width_bits": w.getsampwidth() * 8,
            "frames": frames,
        }


# ---------------------------------------------------------------- MP4 (stdlib box parser)

def _boxes(data, start, end):
    pos = start
    while pos + 8 <= end:
        size, typ = struct.unpack(">I4s", data[pos:pos + 8])
        hdr = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            break
        yield typ.decode("latin-1"), pos + hdr, pos + size
        pos += size


def _find(data, start, end, path):
    """Return list of (start, end) payload ranges for a box path like moov/trak/mdia."""
    cur = [(start, end)]
    for name in path:
        nxt = []
        for s, e in cur:
            for typ, ps, pe in _boxes(data, s, e):
                if typ == name:
                    nxt.append((ps, pe))
        cur = nxt
    return cur


def _mvhd_duration(data, s, e):
    ver = data[s]
    if ver == 1:
        ts, dur = struct.unpack(">IQ", data[s + 20:s + 32])
    else:
        ts, dur = struct.unpack(">II", data[s + 12:s + 20])
    return dur / float(ts) if ts else None


def _mdhd(data, s, e):
    ver = data[s]
    if ver == 1:
        ts, dur = struct.unpack(">IQ", data[s + 20:s + 32])
    else:
        ts, dur = struct.unpack(">II", data[s + 12:s + 20])
    return ts, dur


def _tkhd_size(data, s, e):
    ver = data[s]
    off = 88 if ver == 1 else 76
    w, h = struct.unpack(">II", data[s + off:s + off + 8])
    return w >> 16, h >> 16


def _stsd_entry(data, s, e):
    """First sample entry of stsd: codec fourcc and (audio) sample rate."""
    n = struct.unpack(">I", data[s + 4:s + 8])[0]
    if n < 1:
        return None, None
    for typ, ps, pe in _boxes(data, s + 8, e):
        rate = None
        if pe - ps >= 28 and typ.startswith(("mp4a", "samr", "sowt", "twos", "raw ")):
            rate = struct.unpack(">I", data[ps + 24:ps + 28])[0] >> 16
        return typ, rate
    return None, None


def _stsz_count(data, s, e):
    return struct.unpack(">I", data[s + 8:s + 12])[0]


def parse_mp4(path):
    with open(path, "rb") as f:
        data = f.read()
    n = len(data)
    info = {"tracks": []}
    moov = _find(data, 0, n, ["moov"])
    if not moov:
        raise ValueError("no moov box: " + path)
    ms, me = moov[0]
    mvhd = _find(data, ms, me, ["mvhd"])
    if mvhd:
        info["duration_sec"] = round(_mvhd_duration(data, mvhd[0][0], mvhd[0][1]) or 0, 3)
    for ts_, te_ in _find(data, ms, me, ["trak"]):
        trk = {}
        tk = _find(data, ts_, te_, ["tkhd"])
        if tk:
            trk["width"], trk["height"] = _tkhd_size(data, tk[0][0], tk[0][1])
        hd = _find(data, ts_, te_, ["mdia", "hdlr"])
        handler = data[hd[0][0] + 8:hd[0][0] + 12].decode("latin-1") if hd else "?"
        trk["kind"] = {"vide": "video", "soun": "audio"}.get(handler, handler)
        md = _find(data, ts_, te_, ["mdia", "mdhd"])
        if md:
            timescale, dur = _mdhd(data, md[0][0], md[0][1])
            trk["duration_sec"] = round(dur / float(timescale), 3) if timescale else None
        sd = _find(data, ts_, te_, ["mdia", "minf", "stbl", "stsd"])
        if sd:
            codec, rate = _stsd_entry(data, sd[0][0], sd[0][1])
            trk["codec"] = (codec or "").strip()
            if rate:
                trk["sample_rate"] = rate
        sz = _find(data, ts_, te_, ["mdia", "minf", "stbl", "stsz"])
        if sz:
            trk["samples"] = _stsz_count(data, sz[0][0], sz[0][1])
        info["tracks"].append(trk)
    video = [t for t in info["tracks"] if t.get("kind") == "video"]
    if video:
        v = video[0]
        info["width"], info["height"] = v.get("width"), v.get("height")
        info["frames"] = v.get("samples")
        if v.get("duration_sec") and v.get("samples"):
            info["fps"] = round(v["samples"] / v["duration_sec"], 3)
        info["video_codec"] = v.get("codec")
    audio = [t for t in info["tracks"] if t.get("kind") == "audio"]
    if audio:
        info["audio_codec"] = audio[0].get("codec")
        info["audio_sample_rate"] = audio[0].get("sample_rate")
    return info


def ffprobe_mp4(path):
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    cmd = [exe, "-v", "error", "-show_entries",
           "format=duration:stream=codec_type,width,height,nb_frames",
           "-of", "json", path]
    try:
        out = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                             check=False, timeout=120)
    except subprocess.TimeoutExpired:
        return {"error": "ffprobe timed out"}
    if out.returncode != 0:
        return {"error": out.stderr.decode("utf-8", "replace")[:300]}
    js = json.loads(out.stdout.decode("utf-8", "replace"))
    v = [s for s in js.get("streams", []) if s.get("codec_type") == "video"]
    return {
        "duration_sec": float(js.get("format", {}).get("duration", 0) or 0),
        "width": v[0].get("width") if v else None,
        "height": v[0].get("height") if v else None,
        "frames": int(v[0]["nb_frames"]) if v and v[0].get("nb_frames", "").isdigit() else None,
    }


# ---------------------------------------------------------------- source selection

def count_missing(root, filelist_rows):
    expected = [r for r in filelist_rows if r.get("変換後パス") and r.get("変換後形式")]
    missing = [r["変換後パス"] for r in expected
               if not os.path.isfile(os.path.join(root, r["変換後パス"]))]
    return len(expected), missing


def _count_files(folder):
    n = 0
    for _dp, _d, fs in os.walk(folder):
        n += len(fs)
    return n


def choose_root(cli_root):
    """Return (root, reason, candidate_stats). Stats are kept for the report."""
    if cli_root:
        return cli_root, "command line", []
    candidates = [PREFERRED_ROOT, FALLBACK_ROOT]
    stats = []
    best = None
    for c in candidates:
        if not os.path.isdir(c):
            stats.append({"root": c, "present": False})
            continue
        _, rows = read_tsv(os.path.join(c, F_FILELIST))
        total, missing = count_missing(c, rows)
        st = {"root": c, "present": True, "expected_paths": total,
              "missing_paths": len(missing),
              "files_02_image": _count_files(os.path.join(c, "02_画像")),
              "files_03_audio": _count_files(os.path.join(c, "03_音声"))}
        stats.append(st)
        if best is None or len(missing) < best[2]:
            best = (c, total, len(missing))
    if best is None:
        raise SystemExit("no analysis folder found")
    reason = "fewest missing paths from the file list (G preferred on tie)"
    return best[0], reason, stats


# ---------------------------------------------------------------- inventories

def list_pngs(folder):
    if not os.path.isdir(folder):
        return []
    return sorted(f for f in os.listdir(folder) if f.lower().endswith(".png"))


def build_backgrounds(root):
    out = {}
    folder = os.path.join(root, D_BG)
    for fn in list_pngs(folder):
        name = fn[:-4]
        path = os.path.join(folder, fn)
        info = png_info(path)
        clk = os.path.join(root, D_CLICK, name + "_クリック領域.png")
        out[name] = {
            "path": path,
            "size": info["size"],
            "mode": info["mode"],
            "clickmap": clk if os.path.isfile(clk) else None,
        }
    return out


def build_event_cgs(root):
    out = {}
    base = os.path.join(root, D_CG)
    if not os.path.isdir(base):
        return out
    for prefix in sorted(os.listdir(base)):
        sub = os.path.join(base, prefix)
        if not os.path.isdir(sub):
            continue
        for fn in list_pngs(sub):
            name = fn[:-4]
            path = os.path.join(sub, fn)
            info = png_info(path)
            clk = os.path.join(root, D_CLICK, name + "_クリック領域.png")
            entry = {
                "path": path,
                "size": info["size"],
                "mode": info["mode"],
                "group_folder": prefix,
                "tall_scroll": info["size"][1] > TALL_HEIGHT,
                "clickmap": clk if os.path.isfile(clk) else None,
            }
            if name in out:
                out[name].setdefault("duplicates", []).append(path)
            else:
                out[name] = entry
    return out


def build_other_stills(root):
    out = {}
    for d in D_STILL_OTHER:
        folder = os.path.join(root, d)
        for fn in list_pngs(folder):
            name = fn[:-4]
            path = os.path.join(folder, fn)
            info = png_info(path)
            out.setdefault(name, {"path": path, "size": info["size"],
                                  "mode": info["mode"], "folder": os.path.basename(d)})
    return out


def build_faces(root):
    """faces[abbr] = {dir, name, items: {id: {expression, small, large}}}"""
    out = {}
    base = os.path.join(root, D_FACE)
    for d in sorted(os.listdir(base)):
        full = os.path.join(base, d)
        m = FACE_DIR_RE.match(d)
        if not os.path.isdir(full) or not m:
            continue
        abbr = m.group("abbr")
        entry = out.setdefault(abbr, {"dir": full, "display_name": m.group("name"),
                                      "items": {}})
        for fn in list_pngs(full):
            fm = FACE_FILE_RE.match(fn)
            if not fm:
                continue
            fid = fm.group("id")
            size_key = "small" if fm.group("size") == "小" else "large"
            info = png_info(os.path.join(full, fn))
            item = entry["items"].setdefault(fid, {
                "expression": fid.split("_", 1)[1] if "_" in fid else fid,
            })
            item[size_key] = {"path": os.path.join(full, fn), "size": info["size"]}
    return out


def build_bgm(root):
    header, rows = read_tsv(os.path.join(root, F_BGM_TABLE))
    out = {}
    for r in rows:
        key = r["実行ファイル上の名前"].strip().lower()
        wav = os.path.join(root, D_BGM, r["WAV"])
        midi = os.path.join(root, D_BGM, r["MIDI"]) if r.get("MIDI") else None
        entry = {
            "wav": wav,
            "wav_exists": os.path.isfile(wav),
            "midi": midi if midi and os.path.isfile(midi) else None,
            "title": r.get("曲名", ""),
            "duration_sec_table": _f(r.get("長さ(秒)")),
            "loop_start_sec": _f(r.get("ループ開始(秒)")),
            "loop_end_sec": _f(r.get("ループ終了(秒)")),
            "loop_start_sample": _i(r.get("ループ開始(サンプル)")),
            "loop_end_sample": _i(r.get("ループ終了(サンプル)")),
            "loop_note": r.get("備考", ""),
            "table_no": r.get("表の番号", ""),
        }
        if entry["wav_exists"]:
            info = wav_info(wav)
            entry["duration_sec"] = info["duration_sec"]
            entry["sample_rate"] = info["sample_rate"]
            entry["channels"] = info["channels"]
            entry["sample_width_bits"] = info["sample_width_bits"]
            tbl = entry["duration_sec_table"]
            entry["duration_check_ok"] = (tbl is None or info["duration_sec"] is None
                                          or abs(tbl - info["duration_sec"]) < 0.01)
        out[key] = entry
    return out


def build_se(root):
    out = {}
    folder = os.path.join(root, D_SE)
    for fn in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if not fn.lower().endswith(".wav"):
            continue
        path = os.path.join(folder, fn)
        info = wav_info(path)
        out[fn[:-4]] = {"path": path, "duration_sec": info["duration_sec"],
                        "sample_rate": info["sample_rate"], "channels": info["channels"]}
    return out


def build_movies(root):
    out = {}
    base = os.path.join(root, D_MOVIE)
    for dirpath, _d, files in os.walk(base):
        for fn in sorted(files):
            if not fn.lower().endswith(".mp4"):
                continue
            key = fn.split("_", 1)[0]
            path = os.path.join(dirpath, fn)
            info = parse_mp4(path)
            entry = {
                "path": path,
                "folder": os.path.basename(dirpath),
                "duration_sec": info.get("duration_sec"),
                "width": info.get("width"),
                "height": info.get("height"),
                "fps": info.get("fps"),
                "frames": info.get("frames"),
                "video_codec": info.get("video_codec"),
                "audio_codec": info.get("audio_codec"),
                "audio_sample_rate": info.get("audio_sample_rate"),
            }
            if key in out:
                raise SystemExit("movie key collision: " + key)
            out[key] = entry
    return out


def _f(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _i(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- scripts

def scan_scripts(root):
    """scene -> {'bg': [...], 'face': [(pos, name)], 'bgm': [...], 'se': [...], 'movie': [...], 'unparsed': [...]}"""
    base = os.path.join(root, D_SCRIPT)
    scenes = {}
    for dirpath, _d, files in os.walk(base):
        for fn in sorted(files):
            if not fn.endswith(".txt"):
                continue
            stem = fn[:-4]
            if stem in scenes:
                raise SystemExit("duplicate scene script: " + stem)
            refs = {"bg": [], "face": [], "bgm": [], "se": [], "movie": [], "unparsed": [],
                    "folder": os.path.basename(dirpath)}
            for m in CMD_RE.finditer(read_text(os.path.join(dirpath, fn))):
                c = m.group(1).strip()
                if "消去" in c or "停止" in c:
                    continue
                if c.startswith(("背景・CG:", "CG スクロール表示:")):
                    refs["bg"].append(c.split(":", 1)[1].split("（")[0].strip())
                elif c.startswith("立ち絵 位置"):
                    mm = re.match(r"立ち絵 位置(\d+):\s*([^（\s]+)", c)
                    if mm:
                        refs["face"].append((int(mm.group(1)), mm.group(2)))
                    else:
                        refs["unparsed"].append(c)
                elif c.startswith("BGM:"):
                    refs["bgm"].append(c.split(":", 1)[1].split("（")[0].strip())
                elif c.startswith(("効果音:", "ループ効果音 開始:")):
                    refs["se"].append(c.split(":", 1)[1].split("（")[0].strip())
                elif c.startswith("ムービー:"):
                    refs["movie"].append(c.split(":", 1)[1].split("（")[0].strip())
            scenes[stem] = refs
    return scenes


def parse_usage(root):
    _, rows = read_tsv(os.path.join(root, F_USAGE))
    usage = []
    for r in rows:
        scenes = []
        for part in r["シーン（回数）"].split(";"):
            mm = USAGE_SCENE_RE.match(part.strip())
            if mm:
                scenes.append((mm.group(1).strip(), int(mm.group(2))))
        usage.append({"name": r["素材名"], "kind": r["種類"], "scenes": scenes,
                      "uses": _i(r["使用回数"])})
    return usage


# ---------------------------------------------------------------- main build

def build(root, out_dir, use_ffprobe):
    _, filelist = read_tsv(os.path.join(root, F_FILELIST))
    scenes_src = scan_scripts(root)
    usage = parse_usage(root)

    backgrounds = build_backgrounds(root)
    event_cgs = build_event_cgs(root)
    stills = build_other_stills(root)
    faces = build_faces(root)
    bgm = build_bgm(root)
    se = build_se(root)
    movies = build_movies(root)

    # face id -> (abbr, item)
    face_by_id = {}
    for abbr, e in faces.items():
        for fid, item in e["items"].items():
            face_by_id[fid] = (abbr, item)

    missing = collections.defaultdict(list)

    def resolve_still(name):
        if name in backgrounds:
            return "background", backgrounds[name]["path"]
        if name in event_cgs:
            return "event_cg", event_cgs[name]["path"]
        if name in stills:
            return "still_" + stills[name]["folder"], stills[name]["path"]
        return None, None

    # per-scene usage from the usage table (primary source)
    scene_names = set(scenes_src.keys())
    for u in usage:
        for sc, _n in u["scenes"]:
            scene_names.add(sc)
    scene_usage = collections.defaultdict(lambda: collections.defaultdict(list))
    kind_map = {"背景・CG": "bg_or_cg", "立ち絵": "faces", "BGM": "bgm",
                "効果音": "se", "ムービー": "movies"}
    for u in usage:
        kind = kind_map.get(u["kind"])
        if kind is None:
            continue  # ボイス is outside this index
        stem = u["name"].rsplit(".", 1)[0] if kind != "movies" else os.path.basename(u["name"]).split(".")[0]
        for sc, n in u["scenes"]:
            scene_usage[sc][kind].append({"name": u["name"], "count": n, "_stem": stem})

    # Each scene item comes from the usage table, from the script text, or both.
    # in_table / in_script record where it was seen, so the two sources can be told apart.
    scenes_out = {}
    for sc in sorted(scene_names):
        scr = scenes_src.get(sc, {"bg": [], "face": [], "bgm": [], "se": [], "movie": [], "unparsed": []})
        merged = collections.OrderedDict()

        def put(cat, name, path, table_count=0, in_table=False, in_script=False, extra=None):
            key = (cat, name)
            rec = merged.get(key)
            if rec is None:
                rec = {"name": name, "path": path, "table_count": 0,
                       "in_table": False, "in_script": False}
                if extra:
                    rec.update(extra)
                merged[key] = rec
            rec["table_count"] += table_count
            rec["in_table"] = rec["in_table"] or in_table
            rec["in_script"] = rec["in_script"] or in_script
            return rec

        for item in scene_usage.get(sc, {}).get("bg_or_cg", []):
            kind, path = resolve_still(item["_stem"])
            if kind is None:
                missing["背景・CG（使用箇所表）"].append((item["name"], sc))
                continue
            put(kind, item["_stem"], path, item["count"], in_table=True)
        for n in scr["bg"]:
            kind, path = resolve_still(n)
            if kind is None:
                missing["背景・CG（シナリオ）"].append((n, sc))
                continue
            put(kind, n, path, in_script=True)

        for item in scene_usage.get(sc, {}).get("faces", []):
            hit = face_by_id.get(item["_stem"])
            if not hit:
                missing["立ち絵（使用箇所表）"].append((item["name"], sc))
                continue
            put("face", item["_stem"], None, item["count"], in_table=True,
                extra={"small": hit[1].get("small", {}).get("path"),
                       "large": hit[1].get("large", {}).get("path")})
        for _pos, n in scr["face"]:
            hit = face_by_id.get(n)
            if not hit:
                missing["立ち絵（シナリオ）"].append((n, sc))
                continue
            put("face", n, None, in_script=True,
                extra={"small": hit[1].get("small", {}).get("path"),
                       "large": hit[1].get("large", {}).get("path")})

        for item in scene_usage.get(sc, {}).get("bgm", []):
            key = item["_stem"].lower()
            hit = bgm.get(key)
            if not hit:
                missing["BGM（使用箇所表）"].append((item["name"], sc))
                continue
            put("bgm", key, hit["wav"], item["count"], in_table=True)
        for n in scr["bgm"]:
            hit = bgm.get(n.lower())
            if not hit:
                missing["BGM（シナリオ）"].append((n, sc))
                continue
            put("bgm", n.lower(), hit["wav"], in_script=True)

        for item in scene_usage.get(sc, {}).get("se", []):
            hit = se.get(item["_stem"])
            if not hit:
                missing["効果音（使用箇所表）"].append((item["name"], sc))
                continue
            put("se", item["_stem"], hit["path"], item["count"], in_table=True)
        for n in scr["se"]:
            hit = se.get(n)
            if not hit:
                missing["効果音（シナリオ）"].append((n, sc))
                continue
            put("se", n, hit["path"], in_script=True)

        for item in scene_usage.get(sc, {}).get("movies", []):
            hit = movies.get(item["_stem"])
            if not hit:
                missing["ムービー（使用箇所表）"].append((item["name"], sc))
                continue
            put("movie", item["_stem"], hit["path"], item["count"], in_table=True)
        for n in scr["movie"]:
            stem = n.split(".")[0]
            hit = movies.get(stem)
            if not hit:
                missing["ムービー（シナリオ）"].append((n, sc))
                continue
            put("movie", stem, hit["path"], in_script=True)

        for n in scr["unparsed"]:
            missing["解析できない立ち絵命令"].append((n, sc))

        def pick(cat):
            return [r for (c, _n), r in merged.items() if c == cat]

        bg_items = pick("background")
        entry = {
            "backgrounds": bg_items,
            "event_cgs": pick("event_cg"),
            "other_stills": pick("still_地図") + pick("still_UI") + pick("still_CG鑑賞")
            + pick("still_タイトル"),
            "faces": pick("face"),
            "face_positions": [{"position": p, "name": n} for p, n in scr["face"]],
            "bgm": pick("bgm"),
            "se": pick("se"),
            "movies": pick("movie"),
            # True when no 背景 PNG (bl / white included) is referenced by table or script
            "background_missing": not bg_items,
        }
        scenes_out[sc] = entry

    # script-derived references (cross-check and unresolved names)
    script_check = collections.defaultdict(list)
    for sc, refs in sorted(scenes_src.items()):
        # compare script names with usage table names for each category
        tsv_bg = {x["_stem"] for x in scene_usage.get(sc, {}).get("bg_or_cg", [])}
        scr_bg = set(refs["bg"])
        if tsv_bg != scr_bg:
            script_check["背景・CG"].append({"scene": sc, "only_script": sorted(scr_bg - tsv_bg),
                                             "only_table": sorted(tsv_bg - scr_bg)})
        tsv_face = {x["_stem"] for x in scene_usage.get(sc, {}).get("faces", [])}
        scr_face = {n for _p, n in refs["face"]}
        if tsv_face != scr_face:
            script_check["立ち絵"].append({"scene": sc, "only_script": sorted(scr_face - tsv_face),
                                           "only_table": sorted(tsv_face - scr_face)})
        tsv_bgm = {x["_stem"].lower() for x in scene_usage.get(sc, {}).get("bgm", [])}
        scr_bgm = {n.lower() for n in refs["bgm"]}
        if tsv_bgm != scr_bgm:
            script_check["BGM"].append({"scene": sc, "only_script": sorted(scr_bgm - tsv_bgm),
                                        "only_table": sorted(tsv_bgm - scr_bgm)})
        tsv_se = {x["_stem"] for x in scene_usage.get(sc, {}).get("se", [])}
        scr_se = set(refs["se"])
        if tsv_se != scr_se:
            script_check["効果音"].append({"scene": sc, "only_script": sorted(scr_se - tsv_se),
                                          "only_table": sorted(tsv_se - scr_se)})
        tsv_mv = {x["_stem"] for x in scene_usage.get(sc, {}).get("movies", [])}
        scr_mv = {n.split(".")[0] for n in refs["movie"]}
        if tsv_mv != scr_mv:
            script_check["ムービー"].append({"scene": sc, "only_script": sorted(scr_mv - tsv_mv),
                                            "only_table": sorted(tsv_mv - scr_mv)})

    # file-level checks
    ffprobe_results = {}
    if use_ffprobe:
        for key, m in sorted(movies.items()):
            ffprobe_results[key] = ffprobe_mp4(m["path"])

    bgm_out = {k: v for k, v in sorted(bgm.items())}
    for k, v in bgm_out.items():
        if not v.get("wav_exists"):
            missing["BGM WAV（BGM一覧に載っているが無い）"].append((k, ""))

    counts = {
        "backgrounds": len(backgrounds),
        "background_clickmaps": sum(1 for b in backgrounds.values() if b["clickmap"]),
        "event_cg_clickmaps": sum(1 for c in event_cgs.values() if c["clickmap"]),
        "event_cgs": len(event_cgs),
        "event_cgs_tall": sum(1 for c in event_cgs.values() if c["tall_scroll"]),
        "face_speakers": len(faces),
        "face_pairs": sum(len(e["items"]) for e in faces.values()),
        "bgm": len(bgm),
        "se": len(se),
        "movies": len(movies),
        "scenes_with_script": len(scenes_src),
        "scenes_in_usage_table": len({sc for u in usage for sc, _n in u["scenes"]}),
        "scenes_total": len(scenes_out),
        "scenes_without_background": sum(1 for s in scenes_out.values() if s["background_missing"]),
    }

    index = {
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "source_root": root,
        "conventions": {
            "paths": "absolute paths into the analysis folder (nothing is copied)",
            "size": "[width, height] in pixels",
            "faces": "face-window pictures only (小 108x80 / 大 136x102); no full standing sprites exist",
            "tall_scroll": "stills taller than 240 px; treated as vertically scrolled",
        },
        "counts": counts,
        "scenes_not_in_usage_table": sorted(set(scenes_src) - {sc for u in usage for sc, _n in u["scenes"]}),
        "backgrounds": backgrounds,
        "event_cgs": event_cgs,
        "faces": {a: {"dir": e["dir"], "display_name": e["display_name"],
                      "items": dict(sorted(e["items"].items()))}
                  for a, e in sorted(faces.items())},
        "bgm": bgm_out,
        "sound_effects": se,
        "movies": movies,
        "scenes": scenes_out,
        "unresolved_references": {k: v for k, v in missing.items()},
        "script_vs_usage_table_mismatch": {k: v for k, v in script_check.items()},
        "ffprobe_check": ffprobe_results if use_ffprobe else None,
    }
    return index, filelist


def write_outputs(index, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "index.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    with open(os.path.join(out_dir, "REPORT.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(render_report(index))


def _layout_numbers():
    sw, sh = PS1_SCREEN
    tw, th = TARGET
    fw, fh = TV_FRAME
    a_h = th
    a_w = round(th * fw / fh)
    a_bar = (tw - a_w) // 2
    b_sx, b_sy = tw / float(sw), th / float(sh)
    c_w = round(600 * fw / fh)
    c_bar = (tw - c_w) // 2
    d_sx = tw / float(sw)
    return {
        "A_w": a_w, "A_h": a_h, "A_bar": a_bar,
        "A_sx": a_w / float(sw), "A_sy": a_h / float(sh),
        "B_sx": b_sx, "B_sy": b_sy,
        "C_h": 600, "C_w": c_w, "C_bar_side": c_bar, "C_bar_top": (th - 600) // 2,
        "D_sx": d_sx, "D_h": round(sh * d_sx),
        "tall_h": 464,
    }


def render_report(index):
    c = index["counts"]
    unresolved = index["unresolved_references"]
    mism = index["script_vs_usage_table_mismatch"]
    L = _layout_numbers()
    lines = []
    w = lines.append
    w("# EVE TFA アセット索引 レポート")
    w("")
    w("- 生成: %s" % index["generated_at"])
    w("- 入力: `%s`（read-only）" % index["source_root"])
    w("- 出力: `index.json`（同じフォルダ）。生成スクリプト: `tools/eve_tfa/tfa_assets.py`")
    w("")
    w("## 1. 件数")
    w("")
    w("| 種類 | 件数 | 備考 |")
    w("|---|---|---|")
    w("| 背景 | %d | 512×240。クリック領域の地図 %d 枚（`背景\\クリック領域`） |"
      % (c["backgrounds"], c["background_clickmaps"]))
    w("| イベント CG | %d | 縦長（スクロール扱い）%d 枚。クリック領域の地図 %d 枚（同じフォルダ内）|"
      % (c["event_cgs"], c["event_cgs_tall"], c["event_cg_clickmaps"]))
    w("| 顔窓（立ち絵） | %d 人物 / %d 表情（小・大の 2 サイズ組） | 全身の立ち絵は無い。顔窓の絵だけ |"
      % (c["face_speakers"], c["face_pairs"]))
    w("| BGM | %d | WAV（自作レンダリング）・MIDI・ループ情報 |" % c["bgm"])
    w("| 効果音 | %d | `se_NNN`、22,050 Hz モノラル |" % c["se"])
    w("| ムービー | %d | MP4（320×240） |" % c["movies"])
    w("| シーン | %d | 台本 %d 本、使用箇所表に出るシーン %d（表に無い: %s） |"
      % (c["scenes_total"], c["scenes_with_script"], c["scenes_in_usage_table"],
         ", ".join(index.get("scenes_not_in_usage_table", [])) or "なし"))
    w("")
    w("## 2. 入力フォルダの選択")
    w("")
    sel = index.get("source_selection", {})
    for st in sel.get("candidates", []):
        if not st.get("present"):
            w("- `%s`: 無い" % st["root"])
        else:
            w("- `%s`: 全ファイル一覧の実在しない変換後パス %d / %d、02_画像 %d ファイル、03_音声 %d ファイル"
              % (st["root"], st["missing_paths"], st["expected_paths"],
                 st["files_02_image"], st["files_03_audio"]))
    w("- 判定: %s" % sel.get("reason", ""))
    w("- 採用: `%s`" % index["source_root"])
    w("")
    w("## 3. 参照の欠落（シナリオ・使用箇所表で、実ファイルに対応しないもの）")
    w("")
    if not unresolved:
        w("- なし")
    for k, items in sorted(unresolved.items()):
        names = sorted({n for n, _ in items})
        scenes = sorted({s for _, s in items if s})
        w("- **%s**: %d 件 / 名前 %d 種 %s" % (k, len(items), len(names),
                                             ("（例: " + ", ".join(names[:12]) + "）") if names else ""))
        if scenes:
            w("  - 参照元シーン（%d）: %s" % (len(scenes), ", ".join(scenes[:40])
                                              + (" …" if len(scenes) > 40 else "")))
    w("")
    w("## 4. シナリオと使用箇所表の食い違い")
    w("")
    only_t = collections.Counter()
    only_s = collections.Counter()
    for sc_name, v in index["scenes"].items():
        for cat in ("backgrounds", "event_cgs", "other_stills", "faces", "bgm", "se", "movies"):
            for rec in v[cat]:
                if rec["in_table"] and not rec["in_script"]:
                    only_t[cat] += 1
                if rec["in_script"] and not rec["in_table"]:
                    only_s[cat] += 1
    w("- 索引は両方の和集合を載せ、各項目に `in_table`（使用箇所表）・`in_script`（台本）を付けた。")
    w("- 表だけにある項目: %s" % (dict(only_t) or "なし"))
    w("- 台本だけにある項目: %s" % (dict(only_s) or "なし"))
    w("- 表だけにある項目は、台本の全命令を読んでも見つからなかった。例: `k_01a1f` は表が `06b_00`・`06c_00` を挙げ、台本の命令は `06b_10`・`06c_10` を表示。")
    w("  どちらが実際に表示されるかは未確認。索引では両方を残し、`in_table` / `in_script` で区別できるようにした。")
    w("- 名前が解決できないものは 3. に出ている（0 件なら全て実ファイルに対応）。")
    if not mism:
        w("- なし")
    for k, rows in sorted(mism.items()):
        w("- %s: %d シーン" % (k, len(rows)))
        for r in rows[:8]:
            w("  - %s  シナリオのみ=%s  表のみ=%s" % (r["scene"], r["only_script"], r["only_table"]))
        if len(rows) > 8:
            w("  - …（残り %d）" % (len(rows) - 8))
    w("")
    w("## 5. 画像サイズと 16:9 配置案")
    w("")
    w("元画像は PS1 の 512×240 画面（背景・CG）。02_画像 の README では、4:3 テレビで見た形は 640×480")
    w("（横 ×1.25、縦 ×2）。1280×720（16:9）に入れる案は次のとおり。")
    w("")
    w("| 案 | 配置 | 拡大率（横×縦） | 黒帯 | 評価 |")
    w("|---|---|---|---|---|")
    w("| **A（推奨）** | 高さ 720 に合わせ %d×720 の 4:3 として中央、左右に黒帯 | %.3f × %.3f | 左右 %d px ずつ | 元の 4:3 の見え方を保つ（画素比を補正） |"
      % (L["A_w"], L["A_sx"], L["A_sy"], L["A_bar"]))
    w("| B | 1280×720 全面に引き伸ばし | %.3f × %.3f | なし | 横が約 33%% 広がる。歪む |"
      % (L["B_sx"], L["B_sy"]))
    w("| C | 1280×600 に等倍（2.5 倍）、上下に黒帯 | 2.500 × 2.500 | 上下 %d px ずつ | 画素は正方形扱い。横が約 33%% 広がる（B と同じ歪み） |"
      % L["C_bar_top"])
    w("| C'（4:3 を 600 高に合わせ） | %d×600 を中央 | %.3f × %.3f | 左右 %d px ずつ、上下 %d px ずつ | 画面が小さい |"
      % (L["C_w"], L["C_w"] / 512.0, 600 / 240.0, L["C_bar_side"], L["C_bar_top"]))
    w("")
    w("- 推奨は A。`1280×600` の案は、2.5 倍の等倍表示として比較した（600 ÷ 240 = 2.5）。")
    w("- 縦長 CG（512×464、`tall_scroll`）: A と同じ 3.0 倍の縦方向で表示すると %d px の高さになるため、"
      "720 高の窓（512×240 相当）を縦に動かす表示にする案。" % (L["tall_h"] * 3))
    w("- 顔窓の立ち絵（小 108×80 / 大 136×102）は高さ 720 に対して 1/9〜1/7 で、全身の立ち絵ではない。"
      "台本の `立ち絵 位置n` は顔窓を並べる指定と読むのが妥当。拡大（例 3 倍 = 408×306）するか、"
      "画面の下側に小さく置くかは判断が要る。")
    w("")
    w("## 6. 背景の無いシーン")
    w("")
    no_bg = sorted(s for s, v in index["scenes"].items() if v["background_missing"])
    w("台本の `背景・CG` と使用箇所表で、`背景\\` の PNG（黒 bl・白 white を含む）が一つも無いシーン: %d 件"
      % len(no_bg))
    w("")
    if no_bg:
        for s in no_bg:
            v = index["scenes"][s]
            kinds = []
            if v["event_cgs"]:
                kinds.append("CG " + ",".join(x["name"] for x in v["event_cgs"]))
            if v["other_stills"]:
                kinds.append("地図等 " + ",".join(x["name"] for x in v["other_stills"]))
            if v["movies"]:
                kinds.append("ムービー " + ",".join(x["name"] for x in v["movies"]))
            w("- `%s`%s" % (s, "（" + "; ".join(kinds) + "）" if kinds else "（背景・CG 参照なし）"))
    w("")
    w("## 7. 注意")
    w("")
    w("- 立ち絵は全て顔窓（mff の小・大）。全身の立ち絵・口パクのコマは無い（02_画像 README どおり）。")
    w("- BGM の WAV は自作の演奏プログラムでの再現で、実機の音とは違う。ループ位置は BGM一覧.tsv のとおり。"
      "`bgm24`・`bgm25` は循環ループ無し。")
    w("- ムービーの音声は 44.1 kHz AAC（元は 37.8 kHz）。映像は 320×240 のまま。")
    w("- 効果音 `se_NNN` は 22.05 kHz モノラル。`se01`〜`se10` は別系統（SEQ 由来）で index の `sound_effects` には入れていない。")
    w("")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", help="analysis folder (default: pick G:\\ or E:\\ copy)")
    ap.add_argument("--out", default=DEFAULT_OUT, help="output folder (default: %s)" % DEFAULT_OUT)
    ap.add_argument("--ffprobe", action="store_true",
                    help="cross-check MP4 metadata with ffprobe if it is on PATH")
    args = ap.parse_args(argv)
    root, reason, stats = choose_root(args.src)
    print("using %s (%s)" % (root, reason))
    index, _ = build(root, args.out, args.ffprobe)
    index["source_selection"] = {"reason": reason, "candidates": stats}
    write_outputs(index, args.out)
    c = index["counts"]
    for k, v in c.items():
        print("%-28s %d" % (k, v))
    print("unresolved groups: %d" % len(index["unresolved_references"]))
    print("wrote %s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
