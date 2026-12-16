#!/usr/bin/env python3
"""Turn the study dump of the PS2 game *EVE new generation* into FilmCraft scripts (`*.fcscript.json`).

The dump (`はじめにお読みください.txt` at its root) holds, for every scene of the game, the engine calls
that the scene's program made when the whole game was played through once
(`01_シナリオ/全命令/<編>/<scene>.json`, `runs` with `source` 通しプレイ, numbered 1…266), and the text of
every line by row number (`01_シナリオ/テキスト/<編>/<kj>.txt`). The play order is already decided, so
this tool does not explore anything: it lays the runs out in their order and turns the calls into the
lines, scenes and screen fields of a script ([docs/script.md](../../docs/script.md)).

    python tools/eve_ng/ng_to_script.py --root "G:/PS2_EVE_NG解析データ" \
        --out-dir E:/filmcraft_JPN/eve_ng_out/script --episodes --episode-lines 600

Writes `<stem>.fcscript.json` (the whole play-through), with `--episodes` also `<stem>.epNN.fcscript.json`
(cut where a chapter title movie plays and where the side changes, then by `--episode-lines`), and
`<stem>.stats.json`. The dump is only read. Standard library only.

`--ranges 1-8,9-16,...` writes instead one script per range of scene-run numbers
(`<stem>.epNN.fcscript.json`, NN of two digits), cut from the same whole conversion, so that what
the repeat rule left out stays out (see `episode_plan.py`, which uses the same functions).

What each engine call becomes:

- **Lines.** `say_line`: the text row `text_idx` of the line's `.kj`, the speaker row `speaker_id` (no
  speaker: narration, spoken by `narrator`), the recording `voice` (`03_音声/ボイス/**/<voice>.wav`) as
  `voiceFile`. A line wholly in （…） is a monologue. `《》` become `〈〉` so they are not read as ruby.
- **Scenes** start at a new background, a change of music, a new scene run, a chapter title movie and a
  change of side. `pov` is the run's protagonist; `when` is `Dnn-ssss` (story day, scene number).
- **Days.** The chapter title movies (`04_動画/章扉/k0810d` …: month 2 digits, day 2 digits) move the
  day. A date earlier than the current one does not move time back (`--when monotonic`, the default:
  the game switches sides, and one side can be a day behind the other); `--when side` writes each
  side's own day instead (`script.validate` then warns where time runs backwards).
- **Screen** (as `--screen` of the burst error converter): movies are direction lines with `video`;
  inset pictures (`重ね物`, and the engine's picture effects) are `subCg`, centred; a sprite at the
  game's left or right positions gives its speaker `slot` 1 or 3, the centre `slot` 2; a scene after a
  fade-out to a colour gets `transition: "fade"`; a scene in which the game shows no sprite gets
  `hideCharacters`. A background of one colour is written as a 640x448 PNG beside the script.
- **Sound.** `se_play` is the `sfx` of the next line; a sound with no line after it is a direction. A
  wait adds to the previous line's `pauseAfter`.
- **Loops** (`--env ambience`, the default): the ambience `env_play` / `env_stop` and the loop effect
  `lse_play` / `lse_stop` are the `ambience` of the script (one track): a loop playing when a scene
  opens is the scene's `ambience`, a change inside a scene goes on the next line written (`""` when it
  stops). A loop effect takes the place of the ambience while it plays and the ambience comes back when
  it stops (the effect belongs to the moment; the ambience is the place). The game resets both at a new
  scene run. A loop effect gets `gainDb` -14 (between the build's effects and ambience levels) lowered
  by its volume argument (256 = full); an ambience has no volume argument and uses the build's level.
  `--env sfx` writes them as the one-shot `sfx` of the next line instead (the older output), `--env drop`
  leaves the ambience out. Line ids are the same in every mode: where the `sfx` mode writes a direction
  for a loop alone, the `ambience` mode writes a direction too (carrying the ambience, no `sfx`).
- **Off screen** (`--offscreen line`, the default): a line whose speaker the game does not draw at that
  moment, in a scene that shows sprites, gets `offscreen: true`, so `anime.build` keeps whoever stands on
  screen instead of putting the speaker's default picture in the centre. `--offscreen alias` gives such
  lines to a pictureless twin `<id>_off`; `--offscreen keep` writes nothing.
- **Mouth** (`--mouth sidecar`): a line with a recording gets `mouth`, the path of
  `<out-dir>/mouth/<voice>.mouth.json` (`{"fps": 30, "levels": [...]}`, from
  `03_音声/ボイス/口パクデータ.tsv`); only the recordings the conversion uses are written, and the
  recordings whose mouth never opens share one file per length (`silent_<frames>.mouth.json`).
  `--mouth inline` writes the levels into the line; `--mouth none` (the default) nothing.
- **Dropped:** investigation commands, the move menu, choices, the buzzer of a command that does
  nothing, the side-change button. They are counted in the stats (`dropped`). Calls with no
  counterpart in a script (zooms, shakes, weather, wipes…) are counted under `ignoredApis`.
- **Repeats.** The play-through repeats some passages many times (a maze walked hundreds of times, a
  hub scene visited again). A stretch between two inputs whose lines are all the same as a stretch
  already shown in the same scene is left out (`--keep-repeats` keeps it); its pictures and music
  still change the state.
"""

from __future__ import annotations

import argparse
import collections
import glob
import json
import math
import os
import re
import struct
import sys
import zlib

PLAY = "通しプレイ"
SCENARIO_DIR = os.path.join("01_シナリオ", "全命令")
TEXT_DIR = os.path.join("01_シナリオ", "テキスト")
IMG_DIR = "02_画像"
SND_DIR = "03_音声"
MOV_DIR = "04_動画"
EVENT_CG = "イベントCG"
CHAPTER_DIR = "章扉"
NAME_ROWS = 105  # rows 0..104 of every .kj are the shared speaker-name table
CHAPTER_RE = re.compile(r"^([km])(\d\d)(\d\d)d$")
MAX_JSON = 64 * 1024 * 1024
MAX_TEXT = 4000
MAX_PAUSE = 5.0
WAIT_FPS = 60.0
SOLID_W, SOLID_H = 640, 448
MAX_LINES = 200_000
MAX_SCENES = 10_000
NARRATOR = "narrator"
MOUTH_TSV = os.path.join(SND_DIR, "ボイス", "口パクデータ.tsv")
MOUTH_FPS = 30
MAX_MOUTH_LEVELS = 432_000
MAX_MOUTH_ROWS = 100_000
LOOP_GAIN_DB = -14.0  # a loop effect at full volume (the build: effects -10 dB, ambience -20 dB)

# a sprite position code of the engine: 4 is the centre, smaller to the left, larger to the right
# (pairs shown together are 2/6 and 3/5); -12345 keeps where the sprite is (inferred from the data)
POS_KEEP = -12345
HIDDEN_MODES = {253, 255}

SOUND_APIS = {"se_play", "flash_quake", "jingle_020", "jingle_408", "se410_play_wait", "se022_play_wait",
              "ambient_se_start"}
IMAGE_SHOW_APIS = {"billboard_show", "0x119c08", "dual_scroll_start", "wave_image_show", "pulse_overlay_start",
                   "0x119970", "anim0685_start"}
IMAGE_HIDE_APIS = {"cg_overlay_remove", "cutin_release", "sprite_3bfec_clear", "anim1062_stop",
                   "cg0685_effect_stop", "mm_stop", "0x119a48"}
OVERLAY_SHOW_APIS = {"overlay_show", "char_sprite_show", "0x1180a8"}
OVERLAY_HIDE_APIS = {"overlay_hide", "overlay_remove", "char_sprite_hide"}
FADE_APIS = {"fade_out", "fade_out_to_color", "scene_fade_out_all", "zoom_fade_out", "scene_transition",
             "curtain_down"}
BGM_STOP_APIS = {"bgm_stop"}
# calls that only manage the engine's own state: not counted as ignored
NOISE_APIS = {"lvar_set", "sysvar_set", "section_commit", "command_input_poll", "section_mark",
              "section_sprite_hide", "frame_wait", "map_hotspot_set", "0x11a5c0", "overlay_slot_clear",
              "movemenu_set_slot", "msg_clear", "mark_sprite_show", "lvars_flush", "chapter_set", "kj_load",
              "0x115150", "lvars_init", "lvars_clear", "0x1152e0", "scene_push_and_flag", "push_next_scene",
              "lvars_all_set", "novel_mode_on", "loadinit_off", "se_stop",
              "show_indicator_if", "cursor_sprites_hide", "memcard_sync_system", "list_add",
              "ui_pair_select", "bars_init", "sound_state_restore", "bg_restore_from_kv",
              "busts_restore_from_sysvars", "effect_clip_reset"}


class DumpError(Exception):
    pass


# ----------------------------------------------------------------------------------------- the dump

def read_json(path: str) -> dict:
    try:
        if os.path.getsize(path) > MAX_JSON:
            raise DumpError(f"{path}: larger than {MAX_JSON} bytes")
        with open(path, encoding="utf-8-sig") as fh:
            d = json.load(fh)
    except (OSError, ValueError) as e:
        raise DumpError(f"{path}: {e}") from e
    if not isinstance(d, dict):
        raise DumpError(f"{path}: not an object")
    return d


def walk_files(top: str, exts: tuple[str, ...]) -> dict[str, str]:
    """stem (lower case) -> path of every file under `top` with one of `exts`; the first by sorted path wins."""
    out: dict[str, str] = {}
    if not os.path.isdir(top):
        return out
    for dirpath, dirnames, filenames in os.walk(top):
        dirnames.sort()
        for fn in sorted(filenames):
            stem, ext = os.path.splitext(fn)
            if ext.lower() in exts:
                out.setdefault(stem.lower(), os.path.join(dirpath, fn))
    return out


class Assets:
    """Where every picture, sound, movie and text table of the dump is, by name."""

    def __init__(self, root: str):
        self.root = root
        img = os.path.join(root, IMG_DIR)
        snd = os.path.join(root, SND_DIR)
        self.bg = walk_files(os.path.join(img, "背景"), (".png",))
        self.cg = walk_files(os.path.join(img, EVENT_CG), (".png",))
        self.bust = walk_files(os.path.join(img, "立ち絵"), (".png",))
        self.overlay = walk_files(os.path.join(img, "重ね物"), (".png",))
        self.images = walk_files(img, (".png",))
        self.voice = walk_files(os.path.join(snd, "ボイス"), (".wav",))
        self.bgm = walk_files(os.path.join(snd, "BGM"), (".wav",))
        self.se = walk_files(os.path.join(snd, "効果音"), (".wav",))
        self.env = walk_files(os.path.join(snd, "環境音"), (".wav",))
        self.movie = walk_files(os.path.join(root, MOV_DIR), (".mp4",))
        self.text = walk_files(os.path.join(root, TEXT_DIR), (".txt",))
        self._kj: dict[str, list[str] | None] = {}
        self._mouth: dict[str, list[int]] | None = None

    def mouth(self, voice: str) -> list[int] | None:
        """The recorded mouth openings of a voice (0..255, 30 a second), or None."""
        if self._mouth is None:
            self._mouth = read_mouth_table(os.path.join(self.root, MOUTH_TSV))
        return self._mouth.get(str(voice).lower())

    @staticmethod
    def stem(name: str) -> str:
        base = os.path.basename(str(name))
        s, ext = os.path.splitext(base)
        return (s if ext else base).lower()

    def background(self, name: str) -> str | None:
        s = self.stem(name)
        return self.bg.get(s) or self.cg.get(s)

    def is_event_cg(self, path: str | None) -> bool:
        return bool(path) and os.path.normcase(os.path.join(self.root, IMG_DIR, EVENT_CG)) in os.path.normcase(path)

    def picture(self, name: str) -> str | None:
        s = self.stem(name)
        return self.overlay.get(s) or self.cg.get(s) or self.images.get(s)

    def kj(self, name: str) -> list[str] | None:
        """Rows of a text table (`\\n` inside a row removed), or None when it is not in the dump."""
        key = self.stem(name)
        if key in self._kj:
            return self._kj[key]
        path = self.text.get(key)
        rows: list[str] | None = None
        if path:
            rows = []
            try:
                with open(path, encoding="utf-8-sig") as fh:
                    for raw in fh:
                        m = re.match(r"^(\d+)\t(.*)$", raw.rstrip("\r\n"))
                        if not m:
                            continue
                        i = int(m.group(1))
                        if i > 100_000:
                            continue
                        while len(rows) <= i:
                            rows.append("")
                        rows[i] = m.group(2).replace("\\n", "")
            except OSError:
                rows = None
        self._kj[key] = rows
        return rows


def read_mouth_table(path: str) -> dict[str, list[int]]:
    """`口パクデータ.tsv` (voice, frames, seconds, levels separated by spaces) as voice (lower case) ->
    levels. Rows that do not parse, levels outside 0..255 and overlong rows are left out; a missing
    file is an empty table."""
    out: dict[str, list[int]] = {}
    try:
        if os.path.getsize(path) > MAX_JSON:
            return out
        with open(path, encoding="utf-8-sig") as fh:
            for n, raw in enumerate(fh):
                if n > MAX_MOUTH_ROWS:
                    break
                parts = raw.rstrip("\r\n").split("\t")
                if len(parts) < 4 or not parts[0] or len(parts[0]) > 64:
                    continue
                bits = parts[3].split()
                if not bits or len(bits) > MAX_MOUTH_LEVELS:
                    continue
                try:
                    vals = [int(x) for x in bits]
                except ValueError:
                    continue
                if any(v < 0 or v > 255 for v in vals):
                    continue
                out.setdefault(parts[0].strip().lower(), vals)
    except OSError:
        return {}
    return out


def load_runs(root: str) -> list[dict]:
    """The play-through runs in their order: run number, scene, folder (編), protagonist, label, events…"""
    top = os.path.join(root, SCENARIO_DIR)
    files = sorted(glob.glob(os.path.join(top, "*", "*.json")))
    if not files:
        raise DumpError(f"no scenario JSON under {top}")
    runs = []
    for f in files:
        d = read_json(f)
        folder = os.path.basename(os.path.dirname(f))
        for r in d.get("runs") or []:
            if not isinstance(r, dict) or r.get("source") != PLAY:
                continue
            n = r.get("run")
            if not isinstance(n, int):
                continue
            ev = r.get("events")
            runs.append({
                "run": n, "visit": r.get("visit"), "scene": str(d.get("scene") or os.path.splitext(os.path.basename(f))[0]),
                "folder": folder, "protagonist": str(d.get("protagonist") or ""), "label": str(d.get("label") or ""),
                "chapter": str(d.get("chapter") or ""), "next": str(r.get("next") or ""),
                "siteChange": r.get("exit_flag") == 3, "events": ev if isinstance(ev, list) else [],
            })
    runs.sort(key=lambda x: x["run"])
    return runs


# ----------------------------------------------------------------------------------------- helpers

def args_of(e: dict) -> list[int]:
    a = e.get("args")
    if not isinstance(a, list):
        return []
    return [x if isinstance(x, int) and not isinstance(x, bool) else 0 for x in a]


def arg(a: list[int], i: int, default: int = 0) -> int:
    return a[i] if 0 <= i < len(a) else default


def assets_of(e: dict, kind: str) -> list[str]:
    out = []
    for x in e.get("assets") or []:
        if isinstance(x, list) and len(x) == 2 and x[0] == kind and isinstance(x[1], str):
            out.append(x[1])
    return out


def clean_text(s: str) -> str:
    return s.replace("《", "〈").replace("》", "〉").replace("\r", "").replace("\n", "")[:MAX_TEXT]


def loop_gain(left: int, right: int) -> float:
    """`gainDb` of a loop effect from the engine's volume pair (256 = full; out of range = full)."""
    vols = [v for v in (left, right) if 0 < v <= 256]
    v = sum(vols) / len(vols) if vols else 256
    return round(LOOP_GAIN_DB + 20.0 * math.log10(v / 256.0), 1)


SAFE_VOICE_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def mouth_file_name(voice: str, levels: list[int]) -> str:
    """The sidecar of a recording: `<voice>.mouth.json`; a mouth that never opens shares
    `silent_<frames>.mouth.json` with every other of its length."""
    if not any(levels):
        return f"silent_{len(levels)}.mouth.json"
    v = str(voice).lower()
    if not SAFE_VOICE_RE.match(v):
        v = "v%08x" % (zlib.crc32(v.encode("utf-8")) & 0xFFFFFFFF)
    return f"{v}.mouth.json"


def write_mouth_files(out_dir: str, files: dict[str, list[int]]) -> int:
    """Write the sidecars into `<out_dir>/mouth/`; returns how many were (re)written."""
    d = os.path.join(out_dir, "mouth")
    os.makedirs(d, exist_ok=True)
    n = 0
    for fn, levels in sorted(files.items()):
        body = json.dumps({"fps": MOUTH_FPS, "levels": levels}, separators=(",", ":")) + "\n"
        p = os.path.join(d, fn)
        try:
            with open(p, encoding="utf-8") as fh:
                if fh.read() == body:
                    continue
        except OSError:
            pass
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        n += 1
    return n


def slot_of(pos: int) -> int:
    if pos < 4:
        return 1
    if pos > 4:
        return 3
    return 2


def solid_png(rgb: int) -> bytes:
    """A 640x448 PNG of one colour (`rgb` = 0xRRGGBB), standard library only."""
    r, g, b = (rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255
    row = b"\x00" + bytes((r, g, b)) * SOLID_W
    raw = zlib.compress(row * SOLID_H, 9)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", SOLID_W, SOLID_H, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")


def chapter_day(movie: str) -> tuple[str, int, int] | None:
    m = CHAPTER_RE.match(movie.lower())
    if not m:
        return None
    return m.group(1), int(m.group(2)), int(m.group(3))


def is_command_segment(seg: list) -> bool:
    """A stretch that starts at an investigation command (not the move menu, a choice or the side change)."""
    first = seg[0] if seg and isinstance(seg[0], dict) else {}
    ch = first.get("choice")
    return (first.get("type") == "input" and first.get("kind") == "p" and isinstance(ch, int)
            and not isinstance(ch, bool) and ch not in (0, 1, 32))


# ----------------------------------------------------------------------------------------- converter

class Converter:
    def __init__(self, assets: Assets, out_dir: str, *, when: str = "monotonic", env: str = "sfx",
                 keep_repeats: bool = False, path_style: str = "absolute", offscreen: str = "keep",
                 mouth: str = "none", trace: bool = False):
        # the class keeps the older defaults (episode_plan.py builds on them); the command line has the new ones
        self.a = assets
        self.out_dir = out_dir
        self.when_mode = when
        self.env_mode = env
        self.keep_repeats = keep_repeats
        self.path_style = path_style
        self.offscreen = offscreen
        self.mouth_mode = mouth
        # sidecar mouth files to write: file name -> levels
        self.mouth_files: dict[str, list[int]] = {}
        self.characters: dict[str, dict] = {}
        self.char_by_name: dict[str, str] = {}
        self.expr_use: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
        self.scenes: list[dict] = []
        self.solid: dict[int, str] = {}
        self.stats = {
            "runs": 0, "lines": 0, "directions": 0, "videos": 0, "scenes": 0,
            "linesByFolder": collections.Counter(), "linesByPov": collections.Counter(),
            "recordedBySpeaker": collections.Counter(), "unrecordedBySpeaker": collections.Counter(),
            "unresolved": collections.Counter(), "unresolvedList": [],
            "dropped": collections.Counter(), "ignoredApis": collections.Counter(),
            "repeats": {"segments": 0, "lines": 0}, "soundsDroppedForAnother": collections.Counter(),
            "solidBackgrounds": collections.Counter(), "fades": 0, "hiddenScenes": 0, "slots": collections.Counter(),
            "subCgs": 0, "subCgClears": 0, "chapterMovies": [], "days": collections.Counter(), "whenBehindSide": 0,
            "waits": 0, "offscreenLines": 0, "offscreenNoPicture": 0,
            "ambience": {"envPlays": 0, "envStops": 0, "lsePlays": 0, "lseStops": 0, "scenes": 0, "lineStarts": 0,
                         "lineStops": 0, "loopDirections": 0, "lseOverEnv": 0},
            "mouth": {"lines": 0, "files": 0, "silentShared": 0, "noData": 0},
        }
        self.env_cur: object = None   # the ambience the game plays now (a path), or None
        self.lse_cur: object = None   # the loop effect the game plays now ({"file", "gainDb"}), or None
        self.amb_written: object = None  # what the scene being written plays at its last line
        # state that lasts across runs; the screen is black until the game shows a picture
        self.bg: str | None = self.solid_bg(0)
        self.bg_key: str | None = "#000000"
        self.bg_is_cg = False
        self.bgm: str | None = None
        self.seen_by_scene: dict[str, set] = {}
        self.scene: dict | None = None
        self.new_scene = True
        self.subcg_on = False
        self.last_slot: dict[str, int] = {}
        self.day = 0
        self.side_day: dict[str, int] = {}
        self.side_chapter: dict[str, str] = {}
        self.month = 0
        self.scene_no_in_day: collections.Counter = collections.Counter()
        self.pending_fade = True
        self.prev_pov: str | None = None
        self.chapter_pending = False
        # with `trace`: what the repeat rule left out and which lines came from a command's reaction (read
        # by episode_plan.py); `shown` maps a say event (kj, row, voice) to the id of the line that showed it
        self.trace: dict | None = {"dropped": [], "segments": []} if trace else None
        self.shown: dict = {}
        self.seg_lines: list = []

    # ---------------------------------------------------------------- paths and characters
    def path(self, p: str) -> str:
        if self.path_style == "relative":
            try:
                rel = os.path.relpath(p, self.out_dir)
                return rel.replace("\\", "/")
            except ValueError:
                pass
        return os.path.abspath(p).replace("\\", "/")

    def unresolved(self, kind: str, name: str, where: str) -> None:
        self.stats["unresolved"][kind] += 1
        if len(self.stats["unresolvedList"]) < 500:
            self.stats["unresolvedList"].append({"kind": kind, "name": name, "where": where})

    def char_id(self, name: str, speaker_id: int) -> str:
        cid = self.char_by_name.get(name)
        if cid:
            return cid
        if 0 <= speaker_id < NAME_ROWS:
            cid = f"c{speaker_id:03d}"
        else:
            cid = f"x{sum(1 for k in self.characters if k.startswith('x')) + 1:03d}"
        while cid in self.characters:
            cid += "_"
        self.char_by_name[name] = cid
        self.characters[cid] = {"name": name}
        return cid

    def pov_id(self, protagonist: str, kj: list[str] | None) -> str | None:
        if not protagonist:
            return None
        if protagonist in self.char_by_name:
            return self.char_by_name[protagonist]
        for i, n in enumerate((kj or [])[:NAME_ROWS]):
            if n == protagonist:
                return self.char_id(n, i)
        return self.char_id(protagonist, -1)

    # ---------------------------------------------------------------- scenes and lines
    def solid_bg(self, rgb: int) -> str:
        if rgb not in self.solid:
            fn = f"solid_{rgb:06x}.png"
            self.solid[rgb] = fn
        return self.solid[rgb]

    def set_background(self, n: int, where: str) -> None:
        if n < 0:
            key = f"#{n & 0xFFFFFF:06x}"
            self.stats["solidBackgrounds"][key[1:]] += 1
            if key != self.bg_key:
                self.bg = self.solid_bg(n & 0xFFFFFF)
                self.bg_key = key
                self.bg_is_cg = False
                self.new_scene = True
            return
        p = self.a.background(f"{n:04d}")
        if not p:
            self.unresolved("background", f"{n:04d}", where)
            return
        if p != self.bg_key:
            self.bg = self.path(p)
            self.bg_key = p
            self.bg_is_cg = self.a.is_event_cg(p)
            self.new_scene = True

    def open_scene(self) -> dict:
        if len(self.scenes) >= MAX_SCENES:
            raise DumpError(f"more than {MAX_SCENES} scenes")
        self.run_scene_no += 1
        sid = f"r{self.run['run']:03d}-{self.run_scene_no:02d}"
        day = self.day
        self.scene_no_in_day[day] += 1
        sc = {"id": sid, "title": f"{self.run['scene']} {self.run['label']}".strip(),
              "pov": self.pov, "when": f"D{day:02d}-{self.scene_no_in_day[day]:04d}", "lines": []}
        if self.bg:
            sc["background"] = self.bg
        if self.bgm:
            sc["bgm"] = self.bgm
        if self.pending_fade:
            sc["transition"] = "fade"
            self.stats["fades"] += 1
        self.pending_fade = False
        if self.env_mode == "ambience":
            eff = self.ambience_now()
            if eff:
                sc["ambience"] = eff
                self.stats["ambience"]["scenes"] += 1
            self.amb_written = eff
        side_day = self.side_day.get(self.side, 0)
        for other, d in self.side_day.items():
            # both sides in a chapter of the same name (the finale): one calendar
            if other != self.side and self.side_chapter.get(other) == self.run["chapter"] and d > side_day:
                side_day = d
        if side_day and side_day < day:
            self.stats["whenBehindSide"] += 1
        sc["_meta"] = {"folder": self.run["folder"], "scene": self.run["scene"], "run": self.run["run"],
                       "chapter": self.chapter_pending, "side": self.side, "sideDay": side_day,
                       "month": self.month, "chapterName": self.run["chapter"], "protagonist": self.run["protagonist"],
                       "anyBust": False, "bgIsCg": self.bg_is_cg,
                       "solid": str(self.bg_key or "").startswith("#")}
        self.chapter_pending = False
        self.scenes.append(sc)
        self.scene = sc
        self.line_no = 0
        self.video_no = 0
        self.new_scene = False
        self.subcg_on = False
        self.last_slot.clear()
        self.stats["scenes"] += 1
        return sc

    def current_scene(self) -> dict:
        if self.scene is None or self.new_scene:
            return self.open_scene()
        return self.scene

    def add_line(self, line: dict, *, video: bool = False) -> dict:
        sc = self.current_scene()
        if self.stats["lines"] + self.stats["directions"] >= MAX_LINES:
            raise DumpError(f"more than {MAX_LINES} lines")
        if video:
            self.video_no += 1
            line = {"id": f"{sc['id']}-v{self.video_no:02d}", **line}
        else:
            self.line_no += 1
            line = {"id": f"{sc['id']}-{self.line_no:03d}", **line}
        if self.pending_subcg is not None:
            line["subCg"] = self.pending_subcg
            if self.pending_subcg:
                self.stats["subCgs"] += 1
                self.subcg_on = True
            else:
                self.stats["subCgClears"] += 1
                self.subcg_on = False
            self.pending_subcg = None
        if self.env_mode == "ambience":
            eff = self.ambience_now()
            if eff != self.amb_written:
                line["ambience"] = eff if eff else ""
                self.stats["ambience"]["lineStarts" if eff else "lineStops"] += 1
                self.amb_written = eff
        if self.visible:
            sc["_meta"]["anyBust"] = True
        sc["lines"].append(line)
        self.last_line = line
        if self.trace is not None:
            self.seg_lines.append(line["id"])
        return line

    def take_sound(self) -> str | None:
        """The effect waiting for the next line (None for a loop written as an ambience)."""
        s, self.pending_sfx = self.pending_sfx, None
        loop, self.pending_loop = self.pending_loop, False
        return None if loop else s

    def flush_sound(self) -> None:
        if self.pending_sfx and not self.muted:
            loop = self.pending_loop
            s = self.take_sound()
            # a loop alone still gets its direction in the ambience mode, so that ids do not move
            self.add_line({"kind": "direction", "sfx": s} if s else {"kind": "direction"})
            self.stats["directions"] += 1
            if loop:
                self.stats["ambience"]["loopDirections"] += 1
        self.pending_sfx = None
        self.pending_loop = False

    def queue_sound(self, path: str, kind: str, loop: bool = False) -> None:
        """An effect for the next line. `loop`: a loop sound that the ambience mode writes as an
        ambience; it still takes its place in the queue as in the `sfx` mode, so ids stay the same."""
        if self.muted:
            return
        if self.pending_sfx:
            if kind == "env":  # an ambience does not push out an effect waiting for its line
                self.stats["soundsDroppedForAnother"]["env"] += 1
                return
            self.flush_sound()
        self.pending_sfx = path
        self.pending_loop = loop

    # ---------------------------------------------------------------- ambience
    def ambience_now(self) -> object:
        """What the single ambience track plays now: the loop effect over the ambience."""
        return self.lse_cur or self.env_cur

    def set_loop(self, which: str, value: object) -> None:
        if which == "lse":
            if value and self.env_cur and not self.lse_cur:
                self.stats["ambience"]["lseOverEnv"] += 1
            self.lse_cur = value
        else:
            self.env_cur = value

    # ---------------------------------------------------------------- sprites
    def show_bust(self, obj: int, name: str | None, pos: int, mode: int, where: str) -> None:
        if not name:
            return
        if mode in HIDDEN_MODES:
            self.visible.pop(obj, None)
            return
        p = self.a.bust.get(Assets.stem(name))
        if not p:
            self.unresolved("sprite", name, where)
            return
        old = self.visible.get(obj)
        if pos == POS_KEEP or pos < 0:
            pos = old[1] if old else 4
        self.visible[obj] = (p, pos)
        if self.scene is not None and not self.new_scene:
            self.scene["_meta"]["anyBust"] = True

    # ---------------------------------------------------------------- runs
    def convert(self, runs: list[dict]) -> dict:
        self.scene = None
        for run in runs:
            self.do_run(run)
        self.finish_characters()
        script = {"version": 1, "title": "", "language": "Japanese", "characters": self.characters,
                  "scenes": self.scenes, "route": [s["id"] for s in self.scenes]}
        return script

    def segments(self, events: list) -> list[tuple[bool, list]]:
        """The run's events cut at each input; each with whether it only repeats lines shown before."""
        segs, cur = [], []
        for e in events:
            if isinstance(e, dict) and e.get("type") == "input":
                segs.append(cur)
                cur = [e]
            else:
                cur.append(e)
        segs.append(cur)
        out = []
        for seg in segs:
            key = tuple((e.get("kj"), e.get("text_idx"), e.get("voice")) for e in seg
                        if isinstance(e, dict) and e.get("type") == "say")
            rep = False
            if key and not self.keep_repeats:
                if key in self.seen_segments:
                    rep = True
                    self.stats["repeats"]["segments"] += 1
                    self.stats["repeats"]["lines"] += len(key)
                    if self.trace is not None:
                        self.trace["dropped"].append({"run": self.run["run"], "scene": self.run["scene"], "keys": list(key)})
                else:
                    self.seen_segments.add(key)
            out.append((rep, seg))
        return out

    def do_run(self, run: dict) -> None:
        self.run = run
        self.stats["runs"] += 1
        self.run_scene_no = 0
        self.new_scene = True
        self.pending_sfx = None
        self.pending_loop = False
        self.env_cur = None  # a new scene run starts in silence (the game resets its loops)
        self.lse_cur = None
        self.pending_subcg = None
        self.last_line = None
        self.visible: dict[int, tuple[str, int]] = {}
        self.last_slot: dict[str, int] = {}
        self.muted = False
        side = run["folder"]
        self.side = run["protagonist"] or side
        kj0 = self.a.kj(run["scene"])
        self.pov = self.pov_id(run["protagonist"], kj0)
        if self.prev_pov is not None and self.pov != self.prev_pov:
            self.pending_fade = True
        self.prev_pov = self.pov
        self.seen_segments = self.seen_by_scene.setdefault(run["scene"], set())
        where = f"run {run['run']} {run['scene']}"
        for rep, seg in self.segments(run["events"]):
            self.muted = rep
            self.seg_lines = []
            for e in seg:
                if isinstance(e, dict):
                    self.event(e, where)
            if self.muted:
                self.pending_sfx = None
            self.muted = False
            if self.trace is not None and not rep:
                self.trace["segments"].append({"run": run["run"], "command": is_command_segment(seg), "lines": self.seg_lines})
        self.flush_sound()

    def event(self, e: dict, where: str) -> None:
        t = e.get("type")
        api = e.get("api")
        a = args_of(e)
        if t == "say":
            self.say(e, where)
            return
        if t == "input":
            k, c = e.get("kind"), e.get("choice")
            if k == "p":
                if c == 32:
                    self.stats["dropped"]["siteChange"] += 1
                elif c == 1:
                    self.stats["dropped"]["moveMenu"] += 1
                else:
                    self.stats["dropped"]["investigate"] += 1
            elif k == "m":
                self.stats["dropped"]["moveMenu"] += 1
            elif k == "c":
                self.stats["dropped"]["choice"] += 1
            else:
                self.stats["dropped"]["input"] += 1
            return
        if api == "buzzer":
            self.stats["dropped"]["buzzer"] += 1
        elif api in ("choice_menu", "move_scene_select"):
            self.stats["dropped"]["menu"] += 1
        elif api == "bg_change":
            self.set_background(arg(a, 1), where)
        elif api == "bg_show_ex":
            self.set_background(arg(a, 2), where)
            se = assets_of(e, "se")
            if se:
                self.sound(se[0], "se", where)
        elif api in ("overlay_image_fadein", "bg_set_image"):
            n = arg(a, 1, -1)
            if n >= 0:
                self.set_background(n, where)
        elif api in ("bust_and_bg_crossfade", "bg_and_two_busts_crossfade"):
            self.set_background(arg(a, 2), where)
            busts = assets_of(e, "bust")
            st = e.get("stack") if isinstance(e.get("stack"), list) else []
            st = [x if isinstance(x, int) else 0 for x in st]
            self.show_bust(arg(a, 3), busts[0] if busts else None, arg(a, 6, POS_KEEP), 9, where)
            if api == "bg_and_two_busts_crossfade" and len(busts) > 1:
                self.show_bust(arg(st, 0), busts[1], arg(st, 3, POS_KEEP), 9, where)
        elif api == "enter_characters":
            busts = assets_of(e, "bust")
            st = e.get("stack") if isinstance(e.get("stack"), list) else []
            st = [x if isinstance(x, int) else 0 for x in st]
            self.show_bust(arg(a, 1), busts[0] if busts else None, arg(a, 4, POS_KEEP), 9, where)
            if len(busts) > 1:
                self.show_bust(arg(a, 5), busts[1], arg(st, 0, POS_KEEP), 9, where)
        elif api == "bust_show":
            busts = assets_of(e, "bust")
            self.show_bust(arg(a, 0), busts[0] if busts else None, arg(a, 3, POS_KEEP), arg(a, 4, 9), where)
        elif api in ("chr_remove", "bust_alpha_fade"):
            if api == "chr_remove":
                self.visible.pop(arg(a, 0), None)
            else:
                self.stats["ignoredApis"][api] += 1
        elif api == "busts_hide_all":
            self.visible.clear()
        elif api in ("chr_move_wait", "chr_move_start"):
            obj, pos = arg(a, 0), arg(a, 1, POS_KEEP)
            if obj in self.visible and pos >= 0 and pos != POS_KEEP:
                self.visible[obj] = (self.visible[obj][0], pos)
        elif api == "chr_move_pair":
            for obj, pos in ((arg(a, 2), arg(a, 3, -1)), (arg(a, 4), arg(a, 5, -1))):
                if obj in self.visible and pos >= 0:
                    self.visible[obj] = (self.visible[obj][0], pos)
        elif api == "bgm_play":
            n = arg(a, 1, -1)
            if n < 0:
                self.set_bgm(None)
            else:
                p = self.a.bgm.get(f"m{n:02d}")
                if p:
                    self.set_bgm(self.path(p))
                else:
                    self.unresolved("bgm", f"m{n:02d}", where)
        elif api in BGM_STOP_APIS:
            self.set_bgm(None)
        elif api in SOUND_APIS:
            names = assets_of(e, "se") + assets_of(e, "lse")
            if names:
                self.sound(names[0], "se", where)
                for extra in names[1:]:
                    self.stats["soundsDroppedForAnother"]["se"] += 1
            if api == "flash_quake":
                self.stats["ignoredApis"][api] += 1
        elif api == "lse_play":
            names = assets_of(e, "lse")
            if names:
                p = self.sound(names[0], "se", where, loop=self.env_mode == "ambience")
                if p and self.env_mode == "ambience":
                    self.stats["ambience"]["lsePlays"] += 1
                    self.set_loop("lse", {"file": p, "gainDb": loop_gain(arg(a, 3, 256), arg(a, 4, 256))})
        elif api == "lse_stop":
            if self.env_mode == "ambience":
                self.stats["ambience"]["lseStops"] += 1
                self.set_loop("lse", None)
        elif api == "env_play":
            names = assets_of(e, "env")
            if not names:
                self.unresolved("env", f"number {arg(a, 1)}", where)
            elif self.env_mode in ("sfx", "ambience"):
                p = self.sound(names[0], "env", where, loop=self.env_mode == "ambience")
                if p and self.env_mode == "ambience":
                    self.stats["ambience"]["envPlays"] += 1
                    self.set_loop("env", p)
            else:
                self.stats["dropped"]["ambience"] += 1
        elif api == "env_stop":
            if self.env_mode == "ambience":
                self.stats["ambience"]["envStops"] += 1
                self.set_loop("env", None)
        elif api == "movie_play":
            self.movie(str(e.get("movie") or (assets_of(e, "movie") or [""])[0]), where)
        elif api in OVERLAY_SHOW_APIS:
            ov = assets_of(e, "overlay")
            if ov:
                self.subcg(ov[0], where)
        elif api in IMAGE_SHOW_APIS:
            im = assets_of(e, "image")
            if im:
                self.subcg(im[0], where)
                if len(im) > 1:
                    self.stats["ignoredApis"][api + " (more pictures)"] += 1
        elif api in OVERLAY_HIDE_APIS or api in IMAGE_HIDE_APIS:
            if self.subcg_on_now():
                self.pending_subcg = ""
            elif self.pending_subcg:
                self.pending_subcg = None
        elif api in FADE_APIS:
            self.pending_fade = True
            self.new_scene = True
        elif api in ("wait", "wait_ms"):
            self.wait(a, api)
        elif api in NOISE_APIS or api is None:
            pass
        else:
            self.stats["ignoredApis"][str(api)] += 1

    def subcg_on_now(self) -> bool:
        return bool(self.scene is not None and not self.new_scene and self.subcg_on)

    def set_bgm(self, p: str | None) -> None:
        if p != self.bgm:
            self.bgm = p
            self.new_scene = True

    def sound(self, name: str, kind: str, where: str, loop: bool = False) -> str | None:
        """Queue an effect; returns its path as written (None when it is not in the dump)."""
        s = Assets.stem(name)
        p = (self.a.env if kind == "env" else self.a.se).get(s)
        if not p:
            if s == "se000":  # the engine's "no sound"
                return None
            self.unresolved("env" if kind == "env" else "sfx", s, where)
            return None
        wp = self.path(p)
        self.queue_sound(wp, kind, loop)
        return wp

    def subcg(self, name: str, where: str) -> None:
        p = self.a.picture(name)
        if not p:
            self.unresolved("subCg", Assets.stem(name), where)
            return
        if not self.muted:
            self.pending_subcg = self.path(p)

    def wait(self, a: list[int], api: str) -> None:
        if self.muted or self.last_line is None or self.scene is None or self.new_scene:
            return
        if not self.scene["lines"] or self.scene["lines"][-1] is not self.last_line:
            return
        v = arg(a, 1)
        if v <= 0:
            return
        sec = v / 1000.0 if (api == "wait_ms" or arg(a, 2) == 1) else v / WAIT_FPS
        cur = float(self.last_line.get("pauseAfter", 0.35 if self.last_line.get("kind") != "direction" else 0.0))
        self.last_line["pauseAfter"] = round(min(MAX_PAUSE, cur + sec), 3)
        self.stats["waits"] += 1

    def movie(self, name: str, where: str) -> None:
        s = Assets.stem(name)
        p = self.a.movie.get(s)
        cd = chapter_day(s)
        if cd:
            side, month, day = cd
            self.stats["chapterMovies"].append({"movie": s, "run": self.run["run"], "scene": self.run["scene"], "day": day})
            self.month = month
            self.side_day[self.side] = day
            self.side_chapter[self.side] = self.run["chapter"]
            if self.when_mode == "side":
                self.day = day
            else:
                self.day = max(self.day, day)
            self.new_scene = True
            self.pending_fade = True
            self.chapter_pending = True
        if not p:
            self.unresolved("video", s, where)
            return
        if self.muted:
            return
        self.flush_sound()
        self.add_line({"kind": "direction", "video": self.path(p)}, video=True)
        self.stats["videos"] += 1

    def say(self, e: dict, where: str) -> None:
        kj_name = str(e.get("kj") or self.run["scene"])
        rows = self.a.kj(kj_name)
        ti = e.get("text_idx")
        if rows is None:
            self.unresolved("text", kj_name, where)
            return
        if not isinstance(ti, int) or not 0 <= ti < len(rows):
            self.unresolved("text", f"{kj_name}:{ti}", where)
            return
        if self.muted:
            return
        text = clean_text(rows[ti])
        sid = e.get("speaker_id")
        sid = sid if isinstance(sid, int) else -1
        name = rows[sid] if 0 <= sid < len(rows) else ""
        line: dict = {}
        if sid < 0 or not name:
            cid = NARRATOR
            if NARRATOR not in self.characters:
                self.characters[NARRATOR] = {"name": "語り"}
            line["kind"] = "narration"
            line["speaker"] = NARRATOR
        else:
            cid = self.char_id(name, sid)
            line["speaker"] = cid
            if text.startswith("（") and text.endswith("）"):
                line["kind"] = "monologue"
        line["text"] = text
        v = e.get("voice")
        if isinstance(v, str) and v:
            p = self.a.voice.get(v.lower())
            if p:
                line["voiceFile"] = self.path(p)
                self.stats["recordedBySpeaker"][self.characters[cid]["name"]] += 1
                if self.mouth_mode != "none":
                    m = self.mouth_of(v)
                    if m is not None:
                        line["mouth"] = m
            else:
                self.unresolved("voice", v, where)
                self.stats["unrecordedBySpeaker"][self.characters[cid]["name"]] += 1
        else:
            self.stats["unrecordedBySpeaker"][self.characters[cid]["name"]] += 1
        snd = self.take_sound()
        if snd:
            line["sfx"] = snd
        # the speaker's sprite: the one the game shows on the object that speaks
        obj = arg(args_of(e), 0)
        shown = self.visible.get(obj)
        if shown and cid != NARRATOR:
            p, pos = shown
            stem = os.path.splitext(os.path.basename(p))[0]
            ch = self.characters[cid]
            ch.setdefault("expressions", {})[stem] = {"image": self.path(p)}
            self.expr_use[cid][stem] += 1
            line["expression"] = stem
            slot = slot_of(pos)
            # a side is written always; the centre only when it moves someone back from a side
            if slot != 2 or self.last_slot.get(cid, 2) != 2 or len(self.visible) > 1:
                line["slot"] = slot
                self.stats["slots"][str(slot)] += 1
        elif cid != NARRATOR:
            line["_offscreen"] = True
        self.add_line(line)
        if self.trace is not None:
            self.shown.setdefault((e.get("kj"), ti, e.get("voice")), self.last_line["id"])
        if shown and cid != NARRATOR:
            self.last_slot[cid] = slot_of(shown[1])
        self.stats["lines"] += 1
        self.stats["linesByFolder"][self.run["folder"]] += 1
        self.stats["linesByPov"][self.run["protagonist"]] += 1

    def mouth_of(self, voice: str) -> object:
        """The `mouth` of a line with this recording: a sidecar path or the levels, None without data."""
        levels = self.a.mouth(voice)
        if not levels:
            self.stats["mouth"]["noData"] += 1
            return None
        self.stats["mouth"]["lines"] += 1
        if self.mouth_mode == "inline":
            return {"fps": MOUTH_FPS, "levels": levels}
        fn = mouth_file_name(voice, levels)
        if fn not in self.mouth_files:
            self.mouth_files[fn] = levels
            self.stats["mouth"]["files"] += 1
            if fn.startswith("silent_"):
                self.stats["mouth"]["silentShared"] += 1
        return self.path(os.path.join(self.out_dir, "mouth", fn))

    def finish_characters(self) -> None:
        for cid, ch in self.characters.items():
            use = self.expr_use.get(cid)
            if use:
                ch["defaultExpression"] = sorted(use.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        aliases: dict[str, str] = {}
        for sc in self.scenes:
            meta = sc["_meta"]
            if not meta["anyBust"]:
                sc["hideCharacters"] = True
                self.stats["hiddenScenes"] += 1
            for ln in sc["lines"]:
                off = ln.pop("_offscreen", False)
                sp = ln.get("speaker")
                if not off or sc.get("hideCharacters") or not sp:
                    continue
                if not self.characters.get(sp, {}).get("expressions"):
                    # a speaker with no picture at all: anime.build shows nothing for them, but would
                    # take away whoever stands in the centre (as for narration); `offscreen` keeps them
                    if self.offscreen == "line":
                        ln["offscreen"] = True
                        self.stats["offscreenNoPicture"] += 1
                    continue
                # the game does not draw this speaker now, but anime.build would put their picture in the
                # centre (ending a two-shot): `offscreen: true` keeps the screen as it is; with
                # --offscreen alias the line goes to a pictureless twin instead
                self.stats["offscreenLines"] += 1
                if self.offscreen == "line":
                    ln["offscreen"] = True
                elif self.offscreen == "alias":
                    if sp not in aliases:
                        aliases[sp] = sp + "_off"
                    ln["speaker"] = aliases[sp]
        for sp, al in aliases.items():
            self.characters[al] = {"name": self.characters[sp]["name"], "aliasOf": sp}
        for sc in self.scenes:
            self.stats["days"][sc["when"][:3]] += sum(1 for ln in sc["lines"] if ln.get("kind") != "direction")


# ----------------------------------------------------------------------------------------- episodes

def chars_used(script: dict, scenes: list[dict]) -> dict:
    used = set()
    for sc in scenes:
        if sc.get("pov"):
            used.add(sc["pov"])
        for ln in sc["lines"]:
            if ln.get("speaker"):
                used.add(ln["speaker"])
    return {k: v for k, v in script["characters"].items() if k in used}


def balanced_cut(scenes: list[dict], max_lines: int) -> list[list[dict]]:
    """Cut a run of scenes between scenes into parts of at most `max_lines` lines (a longer scene is a
    part of its own) that are as full as possible and never tiny: the least sum of the squared room
    left in each part (as in breaking a paragraph into lines)."""
    sizes = [len(sc["lines"]) for sc in scenes]
    n = len(sizes)
    if max_lines <= 0 or sum(sizes) <= max_lines or n < 2:
        return [scenes]
    inf = float("inf")
    best = [inf] * (n + 1)
    back = [0] * (n + 1)
    best[0] = 0.0
    for j in range(1, n + 1):
        total = 0
        for i in range(j - 1, -1, -1):
            total += sizes[i]
            if total > max_lines and i < j - 1:
                break
            cost = 0.0 if total > max_lines else float(max_lines - total) ** 2
            if best[i] + cost < best[j]:
                best[j] = best[i] + cost
                back[j] = i
    cuts, j = [], n
    while j > 0:
        cuts.append(j)
        j = back[j]
    cuts.reverse()
    out, prev = [], 0
    for c in cuts:
        out.append(scenes[prev:c])
        prev = c
    return out


def split_episodes(script: dict, max_lines: int = 0) -> list[list[dict]]:
    """Scene groups: a new one at each chapter title movie and each change of side; with `max_lines`,
    neighbours with no chapter title between them are joined while they fit (the finale switches side
    every scene), and a longer group is cut between scenes into parts of about equal length."""
    parts: list[list[dict]] = []
    cur: list[dict] = []
    prev_side = None
    for sc in script["scenes"]:
        meta = sc.get("_meta", {})
        side = meta.get("side")
        if cur and (meta.get("chapter") or side != prev_side):
            parts.append(cur)
            cur = []
        cur.append(sc)
        prev_side = side
    if cur:
        parts.append(cur)
    if max_lines <= 0:
        return parts

    def size(g: list[dict]) -> int:
        return sum(len(sc["lines"]) for sc in g)

    joined: list[list[dict]] = []
    for p in parts:
        fits = size(joined[-1]) + size(p) <= max_lines if joined else False
        tiny = size(p) * 8 < max_lines
        if joined and not p[0].get("_meta", {}).get("chapter") and (fits or tiny):
            joined[-1] = joined[-1] + p
        else:
            joined.append(p)
    out = []
    for p in joined:
        out.extend(balanced_cut(p, max_lines))
    return out


def episode_title(n: int, scenes: list[dict], part: int) -> str:
    meta = scenes[0].get("_meta", {})
    bits = [f"第{n}話"]
    if meta.get("protagonist"):
        bits.append(f"{meta['protagonist']}編")
    if meta.get("chapterName"):
        bits.append(meta["chapterName"])
    if meta.get("month") and meta.get("sideDay"):
        bits.append(f"{meta['month']}月{meta['sideDay']}日")
    t = " ".join(bits)
    return t + (f"（{part}）" if part > 1 else "")


def strip_meta(scenes: list[dict]) -> list[dict]:
    return [{k: v for k, v in sc.items() if k != "_meta"} for sc in scenes]


RUN_ID_RE = re.compile(r"^r(\d+)-\d+$")
MAX_RANGES = 1000


def scene_run(sc: dict) -> int | None:
    """The scene run a scene came from: its `_meta`, else its id (`r012-03`)."""
    meta = sc.get("_meta")
    if isinstance(meta, dict) and isinstance(meta.get("run"), int):
        return meta["run"]
    m = RUN_ID_RE.match(str(sc.get("id") or ""))
    return int(m.group(1)) if m else None


def parse_ranges(text: str) -> list[tuple[int, int]]:
    """`1-8,9-16,20` -> [(1, 8), (9, 16), (20, 20)]. Raises ValueError on anything else."""
    out: list[tuple[int, int]] = []
    for part in str(text).split(","):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d{1,6})(?:\s*-\s*(\d{1,6}))?", part)
        if not m:
            raise ValueError(f"not a run range: {part!r}")
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else a
        if b < a:
            raise ValueError(f"empty run range: {part!r}")
        out.append((a, b))
        if len(out) > MAX_RANGES:
            raise ValueError(f"more than {MAX_RANGES} ranges")
    if not out:
        raise ValueError("no run range")
    return out


def scenes_in_runs(scenes: list[dict], first: int, last: int) -> list[dict]:
    """The scenes of the runs `first`..`last` (inclusive), in script order. A run the repeat rule left
    empty has no scene and is simply absent."""
    out = []
    for sc in scenes:
        r = scene_run(sc)
        if r is not None and first <= r <= last:
            out.append(sc)
    return out


def episode_for_runs(script: dict, scenes: list[dict], n: int, title: str | None = None) -> dict:
    """One script for a group of scenes (with or without `_meta`) of the whole conversion."""
    return {"version": 1, "title": title or episode_title(n, scenes, 1) if scenes else (title or f"第{n}話"),
            "language": "Japanese", "characters": chars_used(script, scenes), "scenes": strip_meta(scenes),
            "route": [sc["id"] for sc in scenes]}


# ----------------------------------------------------------------------------------------- checks

PATH_FIELDS_SCENE = ("background", "bgm", "ambience")
PATH_FIELDS_LINE = ("voiceFile", "sfx", "video", "subCg", "ambience", "mouth")


def script_paths(script: dict, base: str) -> list[tuple[str, str]]:
    """(field, absolute path) of every file the script names."""
    out = []

    def add(field: str, p: object) -> None:
        if isinstance(p, dict) and field == "ambience":
            p = p.get("file")
        if isinstance(p, str) and p:
            out.append((field, p if os.path.isabs(p) else os.path.join(base, p)))

    for ch in (script.get("characters") or {}).values():
        for ex in (ch.get("expressions") or {}).values():
            for f in ("image", "openImage", "blink"):
                add("expression." + f, ex.get(f))
        v = ch.get("voice") or {}
        add("voice.refAudio", v.get("refAudio"))
    for sc in script.get("scenes") or []:
        for f in PATH_FIELDS_SCENE:
            add(f, sc.get(f))
        for ln in sc.get("lines") or []:
            for f in PATH_FIELDS_LINE:
                add(f, ln.get(f))
    return out


def verify_files(paths: list[str]) -> dict:
    """Every path named by the scripts, checked on disk."""
    checked, missing = 0, []
    seen = set()
    by_field = collections.Counter()
    for sp in paths:
        script = read_json(sp)
        for field, p in script_paths(script, os.path.dirname(os.path.abspath(sp))):
            by_field[field] += 1
            if p in seen:
                continue
            seen.add(p)
            checked += 1
            if not os.path.isfile(p):
                missing.append({"script": os.path.basename(sp), "field": field, "path": p})
    return {"scripts": len(paths), "references": sum(by_field.values()), "distinctFiles": checked,
            "byField": dict(by_field), "missing": len(missing), "missingList": missing[:200]}


# ----------------------------------------------------------------------------------------- main

def write_json(path: str, obj: object) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    os.replace(tmp, path)


def plain(o):
    if isinstance(o, collections.Counter):
        return dict(sorted(o.items(), key=lambda kv: (-kv[1], str(kv[0]))))
    if isinstance(o, dict):
        return {k: plain(v) for k, v in o.items()}
    if isinstance(o, list):
        return [plain(v) for v in o]
    return o


def run(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True, help="the dump folder (holds 01_シナリオ, 02_画像, 03_音声, 04_動画)")
    ap.add_argument("--out-dir", default="E:/filmcraft_JPN/eve_ng_out/script")
    ap.add_argument("--stem", default="eve_ng")
    ap.add_argument("--title", default="EVE new generation")
    ap.add_argument("--episodes", action="store_true", help="also one script per chapter and side")
    ap.add_argument("--episode-lines", type=int, default=0, help="cut an episode with more lines between scenes (implies --episodes)")
    ap.add_argument("--first-run", type=int, default=1)
    ap.add_argument("--last-run", type=int, default=10**9)
    ap.add_argument("--when", choices=("monotonic", "side"), default="monotonic")
    ap.add_argument("--env", choices=("ambience", "sfx", "drop"), default="ambience",
                    help="the game's loops (ambience env_play, loop effects lse_play): the script's `ambience` "
                         "(default), the one-shot sfx of the next line (the older output), or the ambience left out")
    ap.add_argument("--keep-repeats", action="store_true", help="keep stretches that repeat lines already shown in the scene")
    ap.add_argument("--paths", choices=("absolute", "relative"), default="absolute",
                    help="how the dump's files are written (relative works only on the dump's drive)")
    ap.add_argument("--offscreen", choices=("line", "keep", "alias"), default="line",
                    help="a line whose speaker the game does not draw, in a scene with sprites: `offscreen: true` "
                         "(default; the screen stays as it is), nothing (anime.build shows their default picture "
                         "in the centre) or the line given to a pictureless twin `<id>_off`")
    ap.add_argument("--mouth", choices=("none", "sidecar", "inline"), default="none",
                    help="the game's recorded mouth openings of each recorded line: none (default), a file "
                         "<out-dir>/mouth/<voice>.mouth.json named by `mouth`, or the levels in the line")
    ap.add_argument("--ranges", default="", help="also one script per range of scene-run numbers, e.g. 1-8,9-16 "
                    "(<stem>.epNN.fcscript.json; not with --episodes)")
    ap.add_argument("--no-verify", action="store_true", help="do not check every written path on disk")
    a = ap.parse_args(argv)
    if a.episode_lines < 0 or a.episode_lines > 1_000_000:
        print("--episode-lines must be 0..1000000", file=sys.stderr)
        return 2
    ranges: list[tuple[int, int]] = []
    if a.ranges:
        if a.episodes or a.episode_lines:
            print("--ranges cannot be combined with --episodes", file=sys.stderr)
            return 2
        try:
            ranges = parse_ranges(a.ranges)
        except ValueError as e:
            print(f"--ranges: {e}", file=sys.stderr)
            return 2
    try:
        if not os.path.isdir(os.path.join(a.root, SCENARIO_DIR)):
            raise DumpError(f"{a.root}: no {SCENARIO_DIR}")
        out_dir = os.path.abspath(a.out_dir)
        os.makedirs(out_dir, exist_ok=True)
        assets = Assets(a.root)
        runs = [r for r in load_runs(a.root) if a.first_run <= r["run"] <= a.last_run]
        conv = Converter(assets, out_dir, when=a.when, env=a.env, keep_repeats=a.keep_repeats, path_style=a.paths,
                         offscreen=a.offscreen, mouth=a.mouth)
        script = conv.convert(runs)
    except DumpError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    script["title"] = a.title
    written = []
    for rgb, fn in conv.solid.items():
        with open(os.path.join(out_dir, fn), "wb") as fh:
            fh.write(solid_png(rgb))
    mouth_written = write_mouth_files(out_dir, conv.mouth_files) if conv.mouth_files else 0
    whole = dict(script, scenes=strip_meta(script["scenes"]))
    wp = os.path.join(out_dir, f"{a.stem}.fcscript.json")
    write_json(wp, whole)
    written.append(wp)
    episodes = []
    if a.episodes or a.episode_lines:
        groups = split_episodes(script, a.episode_lines)
        part = 0
        prev_key = None
        for n, g in enumerate(groups, 1):
            key = (g[0]["_meta"].get("side"), g[0]["_meta"].get("chapterName"), g[0]["_meta"].get("sideDay"))
            starts = g[0]["_meta"].get("chapter") or key != prev_key
            part = 1 if starts else part + 1
            prev_key = key
            ep = {"version": 1, "title": episode_title(n, g, part), "language": "Japanese",
                  "characters": chars_used(script, g), "scenes": strip_meta(g), "route": [s["id"] for s in g]}
            p = os.path.join(out_dir, f"{a.stem}.ep{n:03d}.fcscript.json")
            write_json(p, ep)
            written.append(p)
            episodes.append({"file": os.path.basename(p), "title": ep["title"], "scenes": len(g),
                             "lines": sum(len(s["lines"]) for s in g),
                             "runs": [g[0]["_meta"]["run"], g[-1]["_meta"]["run"]]})
    if ranges:
        width = max(2, len(str(len(ranges))))
        for n, (lo, hi) in enumerate(ranges, 1):
            g = scenes_in_runs(script["scenes"], lo, hi)
            ep = episode_for_runs(script, g, n, f"第{n}話 実行 {lo}-{hi}")
            p = os.path.join(out_dir, f"{a.stem}.ep{n:0{width}d}.fcscript.json")
            write_json(p, ep)
            written.append(p)
            episodes.append({"file": os.path.basename(p), "title": ep["title"], "scenes": len(g),
                             "lines": sum(len(x["lines"]) for x in g), "runs": [lo, hi]})
    st = conv.stats
    report = {
        "root": os.path.abspath(a.root), "outDir": out_dir, "options": vars(a),
        "sceneRuns": st["runs"], "scenes": st["scenes"], "lines": st["lines"], "directions": st["directions"],
        "videos": st["videos"], "linesByFolder": st["linesByFolder"], "linesByPov": st["linesByPov"],
        "recorded": sum(st["recordedBySpeaker"].values()), "unrecorded": sum(st["unrecordedBySpeaker"].values()),
        "recordedBySpeaker": st["recordedBySpeaker"], "unrecordedBySpeaker": st["unrecordedBySpeaker"],
        "unresolved": sum(st["unresolved"].values()), "unresolvedByKind": st["unresolved"],
        "unresolvedList": st["unresolvedList"], "dropped": st["dropped"], "ignoredApis": st["ignoredApis"],
        "repeatsLeftOut": st["repeats"], "soundsDroppedForAnother": st["soundsDroppedForAnother"],
        "screen": {"fades": st["fades"], "hideCharacters": st["hiddenScenes"], "slots": st["slots"],
                   "subCgs": st["subCgs"], "subCgClears": st["subCgClears"], "solidBackgrounds": st["solidBackgrounds"],
                   "waitsAsPause": st["waits"], "offscreenLines": st["offscreenLines"],
                   "offscreenNoPicture": st["offscreenNoPicture"],
                   "offscreenWritten": (st["offscreenLines"] + st["offscreenNoPicture"]) if a.offscreen == "line" else 0},
        "ambience": st["ambience"], "mouth": dict(st["mouth"], filesWritten=mouth_written),
        "chapterMovies": st["chapterMovies"], "linesByWhenDay": st["days"],
        "scenesWhoseWhenIsAheadOfTheirSide": st["whenBehindSide"],
        "characters": len(script["characters"]), "files": [os.path.basename(p) for p in written],
        "episodes": episodes,
    }
    if not a.no_verify:
        report["verify"] = verify_files(written)
    write_json(os.path.join(out_dir, f"{a.stem}.stats.json"), plain(report))
    print(json.dumps({k: plain(report[k]) for k in ("sceneRuns", "scenes", "lines", "recorded", "unrecorded",
                                                     "unresolved", "dropped", "ambience", "mouth")}, ensure_ascii=False))
    if not a.no_verify:
        print(f"verify: {report['verify']['distinctFiles']} files, missing {report['verify']['missing']}")
    return 0


if __name__ == "__main__":
    sys.exit(run())
