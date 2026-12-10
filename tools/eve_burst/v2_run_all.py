#!/usr/bin/env python3
"""Export the episodes of the second EVE series one after the other (personal study; docs/knowhow/eve-burst-v2.md).

    python v2_run_all.py                       # episodes 3..25, then 1 and 2; log in <out>/export_all.log
    python v2_run_all.py --episodes 3 4 5      # these, in this order
    python v2_run_all.py --once                # what can be done now, no waiting

Two passes, so that every episode has an mp4 before the listening back (v2_recheck.py) is finished:

  pass 1   an episode without an mp4 is exported now: from its listened-back copy when that is ready ("fixed":
           `read_fix/eve2.epNN.fix.fcscript.json`, `tts/eve2.epNN.fix/`, `tts/eve2.epNN.fix.synth.json`), else from
           the script and the audio as first synthesized ("unfixed": `read/eve2.epNN.fcscript.json`,
           `tts/eve2.epNN/`, `tts/eve2.epNN.synth.json`). An episode that has an mp4 of either kind is left alone.
  pass 2   once every episode has one, each episode whose mp4 is not from the copy as it is now is made again from
           the copy as soon as that is ready, and waited for (looked at every --poll seconds) until then; ready
           ones go first.

A copy is ready when `check/review_epNN.md` and the last check's report are there (the `review` column of
`v2_recheck.py summary` says done) with the copy, its audio folder and its synth.json. Before an episode is made
again the mp4 it has is kept: `epNN.unfixed.mp4` (for episodes 1 and 2, whose first mp4 a person has seen,
`epNN.before_fix.mp4`), its result beside it; nothing is deleted. The result of an episode says which it is
(`sourceKind`), and so does the summary (`source`).

An episode already exported from the same script is left alone, so the same command goes on where a stopped
run was. An episode that fails is written down and passed over; the rest go on, and the next run tries it again.
A build that another run is still in the middle of (v2_episode's lock file) is waited for before anything is
chosen, so a run started while an export goes on does not start the same episode again.

`<out>/export_summary.json` has a row per episode (source, length, the check's warnings, how often each screen
feature is used, sprites without mouth or blink pictures, the failure if any), `waiting` (no mp4 yet),
`pass2Waiting` (not yet made from the copy), the totals of the screen features and the features no finished
episode uses. Standard library only; one export at a time; nothing here uses the GPU.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import v2_episode as ve  # noqa: E402
from episode_run import sha256_of  # noqa: E402

DEFAULT_ORDER = list(range(3, 26)) + [1, 2]
MAX_WAIT_HOURS = 72.0
KINDS = ("fixed", "unfixed")
SEEN_BY_A_PERSON = (1, 2)      # their first mp4 is kept as before_fix, the others' as unfixed


# ---------------------------------------------------------------- pure helpers (tested)

def fix_paths(out: str, ep: int) -> dict:
    stem = f"eve2.ep{ep:02d}.fix"
    raw = f"eve2.ep{ep:02d}"
    return {"script": f"{out}/read_fix/{stem}.fcscript.json", "wavs": f"{out}/tts/{stem}", "synth": f"{out}/tts/{stem}.synth.json",
            "rawScript": f"{out}/read/{raw}.fcscript.json", "rawWavs": f"{out}/tts/{raw}", "rawSynth": f"{out}/tts/{raw}.synth.json",
            "review": f"{out}/check/review_ep{ep:02d}.md", "report3": f"{out}/check/ep{ep:02d}.r3.json",
            "work": f"{out}/ep{ep:02d}", "result": f"{out}/ep{ep:02d}/ep{ep:02d}.result.json", "mp4": f"{out}/ep{ep:02d}/ep{ep:02d}.mp4"}


def read_json(path: str) -> dict:
    try:
        v = ve.load_json(path)
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}


def ready(out: str, ep: int, report3: str | None = None) -> bool:
    """The listening back of an episode is finished and its copy and audio are there."""
    p = fix_paths(out, ep)
    return (os.path.isfile(p["review"]) and bool(read_json(report3 or p["report3"])) and os.path.isfile(p["script"])
            and os.path.isdir(p["wavs"]) and os.path.isfile(p["synth"]))


def inputs(out: str, ep: int, kind: str) -> tuple[str, str, str]:
    """The script, the folder of line audio and the synth.json of an episode, of the copy or as first made."""
    p = fix_paths(out, ep)
    return (p["script"], p["wavs"], p["synth"]) if kind == "fixed" else (p["rawScript"], p["rawWavs"], p["rawSynth"])


def same_file(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def made_from(out: str, ep: int) -> str | None:
    """"fixed" or "unfixed": the script the finished mp4 of an episode was made from, as that script is now. None
    when there is no finished mp4, or it is from a script that has changed since or from some other file."""
    p = fix_paths(out, ep)
    r = read_json(p["result"])
    if not (r.get("ok") and r.get("mp4") and os.path.isfile(p["mp4"]) and isinstance(r.get("source"), str)):
        return None
    for kind in KINDS:
        script = inputs(out, ep, kind)[0]
        if same_file(r["source"], script) and r.get("sourceSha256") == sha256_of(script):
            return kind
    return None


def finished(out: str, ep: int) -> bool:
    """The mp4 of the episode was made from the listened-back copy as it is now."""
    return made_from(out, ep) == "fixed"


def keep_old_mp4(out: str, ep: int) -> str | None:
    """Before an episode is made again from the copy: its mp4 from another script is renamed epNN.unfixed.mp4
    (epNN.before_fix.mp4 for the episodes a person has seen), never over an older one. Its new name."""
    p = fix_paths(out, ep)
    if not os.path.isfile(p["mp4"]):
        return None
    r = read_json(p["result"])
    src = r.get("source") if isinstance(r.get("source"), str) else ""
    if src and same_file(src, p["script"]):
        return None        # an earlier export of the copy itself: v2_episode writes over it
    if not (r.get("ok") and r.get("mp4")):
        return None        # a half-written file of a run that died
    word = "before_fix" if ep in SEEN_BY_A_PERSON else "unfixed"
    for n in range(100):
        dst = os.path.join(p["work"], f"ep{ep:02d}.{word}{'' if n == 0 else '.' + str(n)}.mp4")
        if not os.path.exists(dst):
            os.replace(p["mp4"], dst)
            old = p["result"]
            if os.path.isfile(old):
                try:
                    with io.open(old, encoding="utf-8") as f, io.open(dst[:-4] + ".result.json", "w", encoding="utf-8") as g:
                        g.write(f.read())
                except OSError:
                    pass
            return dst
    return None


def lock_held(path: str, now: float | None = None) -> bool:
    """The lock file of a build is there and its holder is alive (it touches the file twice a minute)."""
    try:
        return (now if now is not None else time.time()) - os.path.getmtime(path) <= ve.LOCK_STALE_SECONDS
    except OSError:
        return False


def row_of(result: dict) -> dict:
    """What the summary keeps of an episode's result."""
    r = result if isinstance(result, dict) else {}
    problems = r.get("problems") if isinstance(r.get("problems"), list) else []
    return {"ok": bool(r.get("ok")), "mp4": r.get("mp4"), "seconds": r.get("seconds"), "mp4Seconds": r.get("mp4Seconds"),
            "validateErrors": r.get("validateErrors"), "checkErrors": r.get("checkErrors"), "checkWarnings": r.get("checkWarnings"),
            "warningsByKind": r.get("warningsByKind"),
            "warnings": [{k: p.get(k) for k in ("kind", "seconds", "message") if k in p} for p in problems[:200] if isinstance(p, dict)],
            "screen": r.get("screen"), "unusedFeatures": r.get("unusedFeatures"),
            "spritesWithoutMouth": r.get("spritesWithoutMouth"), "spritesWithoutBlink": r.get("spritesWithoutBlink"),
            "voices": {k: (len(v) if isinstance(v, list) else v) for k, v in (r.get("voices") or {}).items() if k in ("bound", "recorded", "silent", "missing", "bad", "failed", "capped")}
            if isinstance(r.get("voices"), dict) else None,
            "loudness": r.get("loudness"), "soundWords": r.get("soundWords"), "source": r.get("source"), "sourceSha256": r.get("sourceSha256"),
            "stageSeconds": r.get("stageSeconds")}


def totals(episodes: dict) -> dict:
    """The screen features over the finished episodes, and the ones none of them uses."""
    tot = dict.fromkeys(ve.FEATURES, 0)
    done = 0
    secs = 0.0
    for row in episodes.values():
        if not (isinstance(row, dict) and row.get("ok")):
            continue
        done += 1
        if isinstance(row.get("seconds"), (int, float)):
            secs += row["seconds"]
        use = row.get("screen") if isinstance(row.get("screen"), dict) else {}
        for k in ve.FEATURES:
            if isinstance(use.get(k), int) and not isinstance(use.get(k), bool):
                tot[k] += use[k]
    return {"finished": done, "seconds": round(secs, 1), "screenTotals": tot, "featuresNeverUsed": [k for k in ve.FEATURES if done and not tot[k]]}


# ---------------------------------------------------------------- the run

class All:
    def __init__(self, a):
        self.a = a
        self.out = a.out.replace("\\", "/").rstrip("/")
        self.summary_path = f"{self.out}/export_summary.json"
        self.failed: dict[tuple[int, str], str] = {}

    def log(self, msg: str):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        try:
            print(line, flush=True)
        except (OSError, ValueError):
            pass
        try:
            with io.open(f"{self.out}/export_all.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def kind_now(self, ep: int) -> str:
        return "fixed" if ready(self.out, ep) else "unfixed"

    def pending(self) -> tuple[list[int], list[int]]:
        """Episodes without an mp4 (pass 1) and episodes whose mp4 is not from the copy (pass 2), without those
        that failed in this run."""
        made = {e: made_from(self.out, e) for e in self.a.episodes}
        one = [e for e in self.a.episodes if made[e] is None and (e, self.kind_now(e)) not in self.failed]
        two = [e for e in self.a.episodes if made[e] != "fixed" and (e, "fixed") not in self.failed]
        return one, two

    def write_summary(self):
        old = read_json(self.summary_path)
        eps = old.get("episodes") if isinstance(old.get("episodes"), dict) else {}
        no_mp4, not_fixed = [], []
        for ep in self.a.episodes:
            key, kind = f"{ep:02d}", made_from(self.out, ep)
            row = dict(row_of(read_json(fix_paths(self.out, ep)["result"])), source=kind) if kind else {"ok": False, "source": None}
            errs = {k: v[-600:] for (e, k), v in self.failed.items() if e == ep}
            if errs:
                row["errors"] = errs
            eps[key] = row
            if kind is None:
                no_mp4.append(key)
            if kind != "fixed":
                not_fixed.append(key)
        counts = {k: sum(1 for r in eps.values() if isinstance(r, dict) and r.get("source") == k) for k in KINDS}
        doc = {"updated": time.strftime("%Y-%m-%d %H:%M:%S"), "order": self.a.episodes, "bySource": counts,
               "waiting": no_mp4, "pass2Waiting": not_fixed,
               "pass2Ready": [f"{e:02d}" for e in self.a.episodes if f"{e:02d}" in not_fixed and ready(self.out, e)],
               "failed": sorted({f"{e:02d} ({k})" for e, k in self.failed}), **totals(eps), "episodes": dict(sorted(eps.items()))}
        tmp = self.summary_path + ".tmp"
        try:
            with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(doc, ensure_ascii=False, indent=1))
            os.replace(tmp, self.summary_path)
        except OSError as e:
            self.log(f"cannot write {self.summary_path}: {e}")

    def one(self, ep: int, kind: str):
        script, wavs, synth = inputs(self.out, ep, kind)
        if not (os.path.isfile(script) and os.path.isdir(wavs)):
            self.failed[(ep, kind)] = f"no {script} or no {wavs}"
            self.log(f"ep{ep:02d} ({kind}): FAILED {self.failed[(ep, kind)]}")
            return
        try:
            kept = keep_old_mp4(self.out, ep) if kind == "fixed" else None
        except OSError as e:
            self.failed[(ep, kind)] = f"cannot keep the old mp4: {e}"
            self.log(f"ep{ep:02d} ({kind}): FAILED {self.failed[(ep, kind)]}")
            return
        if kept:
            self.log(f"ep{ep:02d}: the mp4 it had is kept as {kept}")
        args = [sys.executable, "-X", "utf8", os.path.join(HERE, "v2_episode.py"), "--episode", str(ep), "--out", self.out,
                "--script", script, "--wav-dir", wavs, "--synth", synth, "--source-kind", kind, *self.a.episode_args]
        self.log(f"ep{ep:02d} ({kind}): start")
        t = time.time()
        try:
            r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
            code, err = r.returncode, r.stderr
        except (OSError, subprocess.SubprocessError) as e:
            code, err = -1, str(e)
        mins = (time.time() - t) / 60
        if code == 0 and made_from(self.out, ep) == kind:
            row = row_of(read_json(fix_paths(self.out, ep)["result"]))
            self.log(f"ep{ep:02d} ({kind}): ok in {mins:.1f} min, {row['seconds']} s, check errors {row['checkErrors']} warnings {row['checkWarnings']}, "
                     f"screen {row['screen']}, unused {row['unusedFeatures']}")
        else:
            self.failed[(ep, kind)] = (err or "").strip()[-600:] or f"exit {code}, no finished result"
            self.log(f"ep{ep:02d} ({kind}): FAILED after {mins:.1f} min: {self.failed[(ep, kind)][-300:]}")

    def run(self) -> int:
        a = self.a
        self.log(f"run: episodes {a.episodes}")
        started, told, lock = time.time(), None, f"{self.out}/v2_episode.lock"
        while True:
            if lock_held(lock) and not a.once:      # an export started by someone else: its episode is not chosen again
                if told != "lock":
                    self.log(f"waiting for the build that holds {lock}")
                    told = "lock"
                time.sleep(min(a.poll, 15.0))
                continue
            one, two = self.pending()
            self.write_summary()
            if one:
                told = None
                self.one(one[0], self.kind_now(one[0]))
                continue
            if not two:
                break
            go = next((e for e in two if ready(self.out, e)), None)
            if go is not None:
                told = None
                self.one(go, "fixed")
                continue
            if a.once or time.time() - started > a.max_wait_hours * 3600:
                self.log(f"pass 2: not listened back yet, left: {two}")
                break
            if told != two:
                self.log(f"pass 2: every episode has an mp4; waiting for the listening back of {two}")
                told = two
            time.sleep(a.poll)
        self.write_summary()
        kinds = [made_from(self.out, e) for e in a.episodes]
        self.log(f"end: fixed {kinds.count('fixed')}, unfixed {kinds.count('unfixed')}, no mp4 {kinds.count(None)} of {len(a.episodes)}; "
                 f"failed {sorted(self.failed)}")
        return 0 if kinds.count("fixed") == len(a.episodes) else 1


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=f"{ve.EVE}/eve_out_v2")
    ap.add_argument("--episodes", type=int, nargs="*", default=DEFAULT_ORDER, help="in this order (default 3..25, then 1 and 2)")
    ap.add_argument("--poll", type=float, default=300.0, help="seconds between looks while nothing is ready")
    ap.add_argument("--max-wait-hours", type=float, default=MAX_WAIT_HOURS)
    ap.add_argument("--once", action="store_true", help="do what is ready and stop, no waiting")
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
    if not (a.poll == a.poll and 1.0 <= a.poll <= 86400.0) or not (a.max_wait_hours == a.max_wait_hours and 0.0 <= a.max_wait_hours <= 10_000.0):
        print("--poll must be 1..86400 seconds and --max-wait-hours 0..10000", file=sys.stderr)
        return 2
    if not os.path.isdir(a.out):
        print(f"v2_run_all: no folder {a.out}", file=sys.stderr)
        return 1
    run = All(a)
    try:
        with ve.BuildLock(f"{run.out}/v2_run_all.lock", run.log):
            return run.run()
    except OSError as e:
        print(f"v2_run_all: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
