#!/usr/bin/env python3
"""Export the episodes of the second EVE series once more with the mouth and blink pictures there are now,
beside the mp4 each episode has (personal study; docs/knowhow/eve-burst-v2.md).

    python v2_run_variants.py                    # episodes 1..25; log in <out>/export_variants.log
    python v2_run_variants.py --audio fix2       # with the lines spoken again (tts/eve2.epNN.fix2/)
    python v2_run_variants.py --episodes 2 7     # these, in this order
    python v2_run_variants.py --dry-run          # which episodes would be made and why, nothing done

Each episode is run through v2_episode.py from its listened-back copy (`read_fix/`, `tts/eve2.epNN.fix/`) with
`--extra-variants <out>/sprites_gen` in a work folder of its own, `epNN_v/`, and written to
`epNN/epNN.withvariants.mp4`. The episode's `epNN.mp4` and its work folder `epNN/` are not touched. Of the
second folder only the PNG files at its top that `paste_report.json` marks `ok` are used (v2_episode.stage_extras),
so a `_rejected/` folder inside it is never read.

`--audio fix2` takes the line audio from `tts/eve2.epNN.fix2/` (with `tts/eve2.epNN.fix2.synth.json`) for the
episodes in which a line was spoken again: at least one line of that synth.json has a `take`. An episode without
one keeps `tts/eve2.epNN.fix/`, and is not made again for the audio's sake.

An episode is made when it has no finished mp4 of this kind, or when what it would be made from has changed:
the copy of its script, its audio (fix or fix2, and which lines were spoken again), or the pictures of the sprites it shows (the files of both folders for those sprites,
by name, size and time, and their status in the report). So after more pictures were made the same command
makes again only the episodes that show them. Before an episode is made again the mp4 it has is renamed
`epNN.withvariants_v1.mp4` (then _v2 ...), its result beside it; nothing is deleted. An episode that fails is
written down and passed over, and tried again by the next run. An episode is made at most once in a run: one
whose pictures changed after it was made is listed at the end (`notDone`) and made again by the next run.

`<out>/export_variants_summary.json` has a row per episode: length, the check's warnings, the pictures used
(from the cut-out set, from the second folder), the voiced lines on screen whose mouth moves without the
second folder and with it, the sprites still without a mouth or a blink, the failure if any; and the totals.
Standard library only; one export at a time (v2_episode's lock); nothing here uses the GPU.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import v2_episode as ve  # noqa: E402
import v2_run_all as ra  # noqa: E402
from episode_run import sha256_of  # noqa: E402

DEFAULT_ORDER = list(range(1, 26))      # the last episode (an hour long) last
AUDIO = ("fix", "fix2")
MAX_DIR_ENTRIES = 20_000


# ---------------------------------------------------------------- pure helpers (tested)

def paths(out: str, ep: int) -> dict:
    tag = f"ep{ep:02d}"
    p = ra.fix_paths(out, ep)
    return {"script": p["script"], "wavs": p["wavs"], "synth": p["synth"], "work": f"{out}/{tag}_v", "result": f"{out}/{tag}_v/{tag}.result.json",
            "made": f"{out}/{tag}_v/{tag}.madefrom.json", "mp4": f"{out}/{tag}/{tag}.withvariants.mp4", "folder": f"{out}/{tag}"}


def audio_for(out: str, ep: int, want: str) -> dict:
    """The line audio an episode is made with: {"kind", "wavs", "synth"} and, for fix2, "takes" (the ids of the
    lines spoken again) and "synthSha256". fix2 only when asked for and its synth.json has a line with a `take`
    and its folder is there; else fix."""
    p = paths(out, ep)
    fix = {"kind": "fix", "wavs": p["wavs"], "synth": p["synth"]}
    if want != "fix2":
        return fix
    wavs, synth = p["wavs"] + "2", p["wavs"] + "2.synth.json"
    lines = ra.read_json(synth).get("lines")
    takes = sorted(e["id"] for e in (lines if isinstance(lines, list) else [])[:ve.MAX_LINES]
                   if isinstance(e, dict) and isinstance(e.get("id"), str) and e.get("take") is not None)
    if not takes or not os.path.isdir(wavs):
        return fix
    return {"kind": "fix2", "wavs": wavs, "synth": synth, "takes": takes, "synthSha256": sha256_of(synth)}


def shown_bases(script) -> list[str]:
    """The sprites (file names without `_closed` and the extension, lower case) an episode puts on screen."""
    chars = script.get("characters") if isinstance(script, dict) and isinstance(script.get("characters"), dict) else {}
    out = set()
    for ln in ve.lines_of(script):
        cid = ln.get("speaker")
        c = chars.get(cid) if isinstance(cid, str) else None
        exp = ve.shown_expression(c, ln)
        sp = c["expressions"].get(exp) if exp is not None else None
        base = ve.sprite_base(sp.get("image") if isinstance(sp, dict) else None)
        if base:
            out.add(base)
    return sorted(out)


def listing(folder: str) -> dict:
    """{lower-case file name: [size, mtime in whole seconds]} of the PNG files at the top of a folder."""
    out = {}
    try:
        with os.scandir(folder) as it:
            for n, e in enumerate(it):
                if n >= MAX_DIR_ENTRIES:
                    break
                if e.name.lower().endswith(".png") and e.is_file():
                    st = e.stat()
                    out[e.name.lower()] = [st.st_size, int(st.st_mtime)]
    except OSError:
        pass
    return out


def fingerprint(script, script_sha: str | None, cut_dir: str, extra_dir: str, report, audio: dict | None = None) -> dict:
    """What an episode with variants is made from: the script, and for each sprite it shows the pictures of the
    cut-out set (`<cut_dir>/<code>/`, the first three letters of the name) and the ok pictures of the second folder."""
    ok, _ = ve.ok_extras(report)
    extra = listing(extra_dir)
    cut: dict[str, dict] = {}
    pics = {}
    for base in shown_bases(script):
        code = base[:3]
        if code not in cut:
            cut[code] = listing(os.path.join(cut_dir, code))
        mine = {n: v for n, v in cut[code].items() if n.startswith(base + "_")}
        theirs = {n: v for n, v in extra.items() if n.startswith(base + "_") and (base, n[len(base) + 1:-4]) in ok}
        if mine or theirs:
            pics[base] = {"cut": dict(sorted(mine.items())), "extra": dict(sorted(theirs.items()))}
    doc = {"scriptSha256": script_sha, "pictures": pics}
    if audio and audio.get("kind") != "fix":     # fix is what every earlier record was made with: it adds nothing to them
        doc["audio"] = {k: audio.get(k) for k in ("kind", "takes", "synthSha256")}
    doc["digest"] = hashlib.sha256(json.dumps(doc, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    return doc


def state(out: str, ep: int, now: dict) -> str:
    """"done" (its mp4 is from what there is now), "new" (no finished mp4 of this kind) or "changed"."""
    p = paths(out, ep)
    r = ra.read_json(p["result"])
    if not (r.get("ok") and ra.same_file(str(r.get("mp4") or ""), p["mp4"]) and os.path.isfile(p["mp4"])):
        return "new"
    return "done" if ra.read_json(p["made"]).get("digest") == now.get("digest") else "changed"


def keep_old(out: str, ep: int) -> str | None:
    """The finished mp4 of an earlier making is renamed epNN.withvariants_vN.mp4 (the first free N). Its new name."""
    p = paths(out, ep)
    if not os.path.isfile(p["mp4"]):
        return None
    for n in range(1, 1000):
        dst = os.path.join(p["folder"], f"ep{ep:02d}.withvariants_v{n}.mp4")
        if not os.path.exists(dst):
            os.replace(p["mp4"], dst)
            try:
                with io.open(p["result"], encoding="utf-8") as f, io.open(dst[:-4] + ".result.json", "w", encoding="utf-8") as g:
                    g.write(f.read())
                # the work folder has no finished mp4 now: a making that dies leaves a half-written file, which
                # must not be taken for a finished one (and kept as _vN) by the next run
                with io.open(p["result"], "w", encoding="utf-8", newline="\n") as g:
                    g.write(json.dumps({"ok": False, "keptAs": dst.replace("\\", "/")}, ensure_ascii=False))
            except OSError:
                pass
            return dst
    return None


def row_of(result: dict) -> dict:
    r = result if isinstance(result, dict) else {}
    v = r.get("variants") if isinstance(r.get("variants"), dict) else {}
    base = ra.row_of(r)
    return {"ok": base["ok"], "mp4": base["mp4"], "seconds": base["seconds"], "mp4Seconds": base["mp4Seconds"],
            "checkErrors": base["checkErrors"], "checkWarnings": base["checkWarnings"], "warningsByKind": base["warningsByKind"], "warnings": base["warnings"],
            "picturesUsed": v.get("files"), "fromCutOutSet": v.get("fromCutOutSet"), "fromExtra": v.get("fromExtra"), "extraFiles": v.get("extraFiles"),
            "mouthLinesWithout": v.get("mouthLinesBefore"), "mouthLinesWith": v.get("mouthLinesAfter"),
            "stillWithoutMouth": v.get("stillWithoutMouth"), "stillWithoutBlink": r.get("spritesWithoutBlink"),
            "blinkOverMadeClosedMouth": v.get("blinkOverMadeClosedMouth"), "clips": r.get("clips"), "stageSeconds": r.get("stageSeconds")}


def totals(episodes: dict) -> dict:
    done = lines = before = after = 0
    still: dict[str, int] = {}
    for row in episodes.values():
        if not (isinstance(row, dict) and row.get("ok")):
            continue
        done += 1
        a, b = row.get("mouthLinesWith"), row.get("mouthLinesWithout")
        if isinstance(a, dict) and isinstance(b, dict) and all(isinstance(x.get(k), int) for x in (a, b) for k in ("voicedLinesOnScreen", "mouthMoves")):
            lines += a["voicedLinesOnScreen"]
            before += b["mouthMoves"]
            after += a["mouthMoves"]
        for name, n in (row.get("stillWithoutMouth") or {}).items() if isinstance(row.get("stillWithoutMouth"), dict) else []:
            if isinstance(n, int):
                still[str(name)[:60]] = still.get(str(name)[:60], 0) + n
    pct = lambda x: round(100.0 * x / lines, 1) if lines else None  # noqa: E731
    return {"finished": done, "voicedLinesOnScreen": lines, "mouthMovesWithout": before, "mouthMovesWith": after,
            "percentWithout": pct(before), "percentWith": pct(after), "stillWithoutMouth": dict(sorted(still.items(), key=lambda kv: -kv[1]))}


# ---------------------------------------------------------------- the run

class All:
    def __init__(self, a):
        self.a = a
        self.out = a.out.replace("\\", "/").rstrip("/")
        self.extra = a.extra_variants or f"{self.out}/sprites_gen"
        self.report = a.extra_report or os.path.join(self.extra, "paste_report.json")
        self.summary_path = f"{self.out}/export_variants_summary.json"
        self.failed: dict[int, str] = {}
        self.made: set[int] = set()     # an episode is made once a run: pictures that arrive meanwhile wait for the next run

    def log(self, msg: str):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        try:
            print(line, flush=True)
        except (OSError, ValueError):
            pass
        if self.a.dry_run:
            return
        try:
            with io.open(f"{self.out}/export_variants.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def now(self, ep: int) -> dict:
        p = paths(self.out, ep)
        try:
            script = ve.load_json(p["script"])
        except ValueError:
            script = {}
        return fingerprint(script, sha256_of(p["script"]), self.a.sprites, self.extra, ra.read_json(self.report), audio_for(self.out, ep, self.a.audio))

    def write_summary(self):
        if self.a.dry_run:
            return
        old = ra.read_json(self.summary_path)
        eps = old.get("episodes") if isinstance(old.get("episodes"), dict) else {}
        todo = []
        for ep in self.a.episodes:
            key, st = f"{ep:02d}", state(self.out, ep, self.now(ep))
            row = row_of(ra.read_json(paths(self.out, ep)["result"])) if st != "new" else {"ok": False}
            row["state"] = st
            if st != "new":     # what the mp4 it has was made with
                au = ra.read_json(paths(self.out, ep)["made"]).get("audio")
                au = au if isinstance(au, dict) else {}
                row["audio"] = au.get("kind") if au.get("kind") in AUDIO else "fix"
                row["retakenLines"] = len(au["takes"]) if isinstance(au.get("takes"), list) else 0
            if ep in self.failed:
                row["error"] = self.failed[ep][-600:]
            eps[key] = row
            if st != "done":
                todo.append(key)
        done = {k: v for k, v in eps.items() if isinstance(v, dict) and v.get("state") == "done"}
        doc = {"updated": time.strftime("%Y-%m-%d %H:%M:%S"), "order": self.a.episodes, "extraVariants": self.extra, "audioAsked": self.a.audio,
               "byAudio": {k: sum(1 for v in done.values() if v.get("audio") == k) for k in AUDIO},
               "retakenLines": sum(v.get("retakenLines") or 0 for v in done.values()),
               "notDone": todo, "failed": [f"{e:02d}" for e in sorted(self.failed)], **totals({k: v for k, v in eps.items() if v.get("state") == "done"}),
               "episodes": dict(sorted(eps.items()))}
        tmp = self.summary_path + ".tmp"
        try:
            with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(doc, ensure_ascii=False, indent=1))
            os.replace(tmp, self.summary_path)
        except OSError as e:
            self.log(f"cannot write {self.summary_path}: {e}")

    def one(self, ep: int, st: str):
        p = paths(self.out, ep)
        tag = f"ep{ep:02d}"
        if not ra.ready(self.out, ep):
            self.failed[ep] = "the listened-back copy is not ready (v2_recheck.py)"
            self.log(f"{tag}: FAILED {self.failed[ep]}")
            return
        now = self.now(ep)      # taken before the export: pictures made during it make the episode `changed` again
        audio = audio_for(self.out, ep, self.a.audio)
        try:
            kept = keep_old(self.out, ep) if st == "changed" else None
        except OSError as e:
            self.failed[ep] = f"cannot keep the old mp4: {e}"
            self.log(f"{tag}: FAILED {self.failed[ep]}")
            return
        if kept:
            self.log(f"{tag}: the mp4 it had is kept as {kept}")
        args = [sys.executable, "-X", "utf8", os.path.join(HERE, "v2_episode.py"), "--episode", str(ep), "--out", self.out,
                "--work-dir", p["work"], "--mp4", p["mp4"], "--script", p["script"], "--wav-dir", audio["wavs"], "--synth", audio["synth"],
                "--source-kind", "fixed", "--sprites", self.a.sprites, "--extra-variants", self.extra, "--extra-report", self.report,
                "--force", "variants", *self.a.episode_args]
        self.log(f"{tag}: start ({st}; audio {audio['kind']}, {len(audio.get('takes') or [])} lines spoken again; {len(now['pictures'])} sprites with pictures)")
        t = time.time()
        try:
            r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
            code, err = r.returncode, r.stderr
        except (OSError, subprocess.SubprocessError) as e:
            code, err = -1, str(e)
        mins = (time.time() - t) / 60
        res = ra.read_json(p["result"])
        if code == 0 and res.get("ok") and os.path.isfile(p["mp4"]):
            try:
                with io.open(p["made"], "w", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(now, ensure_ascii=False, indent=1))
            except OSError as e:
                self.failed[ep] = f"cannot write {p['made']}: {e}"
                self.log(f"{tag}: FAILED {self.failed[ep]}")
                return
            row = row_of(res)
            self.log(f"{tag}: ok in {mins:.1f} min, {row['seconds']} s, check errors {row['checkErrors']} warnings {row['checkWarnings']}, "
                     f"pictures {row['fromCutOutSet']}+{row['fromExtra']}, mouth lines {(row['mouthLinesWithout'] or {}).get('percent')} % -> "
                     f"{(row['mouthLinesWith'] or {}).get('percent')} %, still {list(row['stillWithoutMouth'] or {})}")
        else:
            self.failed[ep] = (err or "").strip()[-600:] or f"exit {code}, no finished result"
            self.log(f"{tag}: FAILED after {mins:.1f} min: {self.failed[ep][-300:]}")

    def run(self) -> int:
        a = self.a
        self.log(f"run: episodes {a.episodes}; audio {a.audio}; pictures {a.sprites} then {self.extra}")
        lock, told = f"{self.out}/v2_episode.lock", False
        while True:
            if ra.lock_held(lock) and not a.dry_run:
                if not told:
                    self.log(f"waiting for the build that holds {lock}")
                    told = True
                time.sleep(15.0)
                continue
            self.write_summary()
            todo = [(e, st) for e in a.episodes if e not in self.failed and e not in self.made
                    for st in [state(self.out, e, self.now(e))] if st != "done"]
            if a.dry_run:
                self.log(f"would make: {[f'{e:02d} ({st})' for e, st in todo]}")
                return 0
            if not todo:
                break
            self.made.add(todo[0][0])
            self.one(*todo[0])
        self.write_summary()
        left = [e for e in a.episodes if state(self.out, e, self.now(e)) != "done"]
        self.log(f"end: done {len(a.episodes) - len(left)} of {len(a.episodes)}; not done {left}; failed {sorted(self.failed)}")
        return 0 if not left else 1


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=f"{ve.EVE}/eve_out_v2")
    ap.add_argument("--episodes", type=int, nargs="*", default=DEFAULT_ORDER, help="in this order (default 1..25)")
    ap.add_argument("--audio", choices=AUDIO, default="fix", help="fix2: the lines spoken again, for the episodes that have any")
    ap.add_argument("--sprites", default=f"{ve.EVE}/eve_sprites", help="the cut-out set (used first)")
    ap.add_argument("--extra-variants", help="the second folder (default <out>/sprites_gen)")
    ap.add_argument("--extra-report", help="its paste_report.json (default inside it)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("episode_args", nargs=argparse.REMAINDER, help="after --: more arguments for v2_episode.py")
    a = ap.parse_args(argv)
    a.episode_args = [x for x in a.episode_args if x != "--"]
    seen, eps = set(), []
    for e in a.episodes[:200]:
        if not 1 <= e <= 99:
            print("episodes must be 1..99", file=sys.stderr)
            return 2
        if e not in seen:
            seen.add(e)
            eps.append(e)
    a.episodes = eps
    if not os.path.isdir(a.out):
        print(f"v2_run_variants: no folder {a.out}", file=sys.stderr)
        return 1
    run = All(a)
    if not os.path.isdir(run.extra):
        print(f"v2_run_variants: no folder {run.extra}", file=sys.stderr)
        return 1
    if a.dry_run:
        return run.run()
    try:
        with ve.BuildLock(f"{run.out}/v2_run_variants.lock", run.log):
            return run.run()
    except OSError as e:
        print(f"v2_run_variants: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
