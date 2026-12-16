#!/usr/bin/env python3
"""tts_bench: compare Japanese TTS engines on one PC.

    python -X utf8 bench.py list [--no-probe]
    python -X utf8 bench.py suites                       check every suite (readings in kana, key words)
    python -X utf8 bench.py run --engines a,b|all --suite readings,prosody|all --refs ref_f1,ref_m1 --seeds 1,2,3 --run NAME
    python -X utf8 bench.py evaluate --run NAME [--device auto|cuda:0|cpu]
    python -X utf8 bench.py listen --run NAME            out/NAME/index.html
    python -X utf8 bench.py compare --run NAME           out/NAME/compare.html (ranks, blind A/B)
    python -X utf8 bench.py refs [--check]               list the reference voices (and check them with the recognisers)
    python -X utf8 bench.py export --run NAME --to DIR   copy pages + listening copies (licence-restricted audio left out)

Places (CONTRACT.md): descriptors in engines/, suites in suites/, outputs in G:/Gtemp/tts_bench/out/<run>/
(TTS_BENCH_ROOT moves the G: root). Standard library only; `evaluate` and `refs --check` start
analyze.py with the Qwen3-TTS venv (TTS_BENCH_ASR_PYTHON overrides it). Bad input gives a clear
message and a non-zero exit, never a traceback. Exit codes: 0 done, 1 done with failures, 2 bad input.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from benchlib import engines as E  # noqa: E402
from benchlib import pages, report, runner  # noqa: E402
from benchlib import refs as R  # noqa: E402
from benchlib import restrict as RS  # noqa: E402
from benchlib import score as S  # noqa: E402
from benchlib import suites as SU  # noqa: E402

ROOT = os.environ.get("TTS_BENCH_ROOT", "G:/Gtemp/tts_bench")
ASR_PYTHON = os.environ.get("TTS_BENCH_ASR_PYTHON", os.path.join(os.path.dirname(HERE), "qwen3-tts", ".venv", "Scripts", "python.exe"))


class Fail(Exception):
    """A clear message for the user; exit code 2."""


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def out_root() -> str:
    return os.path.join(ROOT, "out")


def run_dir(name: str) -> str:
    safe = runner.safe_run_name(name)
    if not safe:
        raise Fail(f"bad run name {name!r}: letters, digits, - _ . only")
    return os.path.join(out_root(), safe)


def norm_path(rdir: str, clip: dict) -> str:
    """Where the loudness-matched listening copy of a clip goes (the original is never changed)."""
    return os.path.join(rdir, "listen", clip.get("engine") or "x", os.path.basename(clip.get("out") or "x.wav"))


def restrictions_of(descs: list[dict]) -> dict[str, dict]:
    tbl = RS.table()
    names = {d["name"] for d in descs} | set(tbl)
    by = {d["name"]: d for d in descs}
    return {n: RS.for_engine(n, (by.get(n) or {}).get("restrictions"), tbl) for n in names}


def lock_path() -> str:
    return os.path.join(ROOT, "gpu.lock")


# ---------------------------------------------------------------- list / suites / refs

def cmd_list(a) -> int:
    descs, problems = E.load_all()
    all_refs, _ = R.load()
    refs = [r for n, r in all_refs.items() if n == "ref_f1"]
    rows = []
    for d in descs:
        miss = E.missing_files(d)
        pr = {"error": "; ".join(miss)} if miss else ({} if a.no_probe else runner.probe(d, timeout=a.timeout))
        modes = [m["mode"] for m in E.modes_for(d, refs)]
        rows.append({"engine": d["name"], "title": d["title"], "ready": not miss and not pr.get("error"), "modes": modes,
                     "capabilities": d["capabilities"], "probe": pr, "descriptor": d["path"]})
        state = "ok" if rows[-1]["ready"] else "NOT READY"
        log(f"{d['name']:<14} {state:<9} {', '.join(modes)}" + (f"  ({pr.get('error')})" if pr.get("error") else ""))
    for p in problems:
        log(f"note: {p}")
    print(json.dumps({"engines": rows, "problems": problems}, ensure_ascii=False, indent=1))
    return 0


def cmd_suites(a) -> int:
    bad = 0
    names = SU.suite_names() + list(a.private or [])
    for n in names:
        try:
            s = SU.load(n)
        except SU.SuiteError as e:
            log(f"{n}: {e}")
            bad += 1
            continue
        cats = sorted({l["category"] for l in s["lines"]})
        log(f"{s['suite']:<10} {len(s['lines']):>3} lines  categories: {', '.join(cats)}" + ("  (private)" if s["private"] else ""))
        for p in s["problems"]:
            log(f"   problem: {p}")
        bad += bool(s["problems"])
    return 1 if bad else 0


def cmd_refs(a) -> int:
    all_refs, problems = R.load()
    for p in problems:
        log(f"note: {p}")
    descs, _ = E.load_all()
    restricted = restrictions_of(descs)
    refused = {}
    for n, r in all_refs.items():
        why = RS.reference_problem(r["wav"], out_root(), restricted) if os.path.isfile(r["wav"]) else None
        if why:
            refused[n] = why
            log(f"{n:<10} REFUSED  licence restriction: {why}")
            continue
        ok = os.path.isfile(r["wav"])
        log(f"{n:<10} {'ok' if ok else 'MISSING':<8} {'private' if r['private'] else '':<8} F0 {r.get('f0Median')}  {r['text'] if not r['private'] else ''}")
    if not a.check:
        return 0
    if not all_refs:
        raise Fail("no reference voices")
    d = os.path.join(ROOT, "refs", "_check")
    jobs = [{"key": n, "wav": r["wav"]} for n, r in all_refs.items() if os.path.isfile(r["wav"]) and n not in refused]
    raw = analyse(d, jobs, a.device)
    rows = []
    for n, r in all_refs.items():
        if n in refused:
            continue
        line = {"id": n, "category": "ref", "text": r["text"], "reading": r.get("reading") or "", "words": [],
                "readingSource": "hand" if r.get("reading") else "parser"}
        if not r.get("reading"):
            log(f"{n}: refs.json has no `reading`: only F0 is checked")
        sc = S.score_clip(line, raw.get(n), {"ok": True, "key": n})
        rows.append({"name": n, "private": r["private"], **{k: sc.get(k) for k in ("status", "perCtc", "perWhisper", "f0Median", "rangeSemitones", "seconds", "whisper", "error")}})
        log(f"{n:<10} {sc.get('status'):<8} PER ctc {sc.get('perCtc')} whisper {sc.get('perWhisper')} F0 {sc.get('f0Median')} heard: {'' if r['private'] else sc.get('whisper')}")
    runner.save_json(os.path.join(d, "check.json"), rows)
    return 0


# ---------------------------------------------------------------- run

def parse_seeds(s: str) -> list[int]:
    out = []
    for x in (s or "1").split(","):
        x = x.strip()
        if not x:
            continue
        try:
            v = int(x)
        except ValueError:
            raise Fail(f"bad seed {x!r}") from None
        if not 0 <= v < 2**31:
            raise Fail(f"seed out of range: {v}")
        if v not in out:
            out.append(v)
    if not out:
        raise Fail("no seeds")
    return out[:20]


def cmd_run(a) -> int:
    rdir = run_dir(a.run)
    seeds = parse_seeds(a.seeds)
    descs, problems = E.load_all()
    for p in problems:
        log(f"note: {p}")
    if a.engines == "all":
        chosen = descs
    else:
        want = [x.strip() for x in a.engines.split(",") if x.strip()]
        by = {d["name"]: d for d in descs}
        unknown = [w for w in want if w not in by]
        if unknown:
            raise Fail(f"unknown engine(s): {', '.join(unknown)} (found: {', '.join(by) or 'none'})")
        chosen = [by[w] for w in want]
    if not chosen:
        raise Fail("no engine descriptors found in " + E.ENGINES_DIR)
    try:
        suites = SU.load_many(a.suite, a.private_suite)
    except SU.SuiteError as e:
        raise Fail(str(e)) from None
    lines, seen = [], {}
    for s in suites:
        for p in s["problems"]:
            log(f"suite {s['suite']}: {p}")
        for l in s["lines"]:
            if l["id"] in seen:
                raise Fail(f"line id {l['id']} is in both {seen[l['id']]} and {s['suite']}")
            seen[l["id"]] = s["suite"]
            lines.append(l)
    if a.lines:
        keep = {x.strip() for x in a.lines.split(",") if x.strip()}
        lines = [l for l in lines if l["id"] in keep]
    if a.limit:
        per: dict = {}
        lines = [l for l in lines if per.setdefault(l["suite"], []).append(l) or len(per[l["suite"]]) <= a.limit]
    if not lines:
        raise Fail("no lines to synthesise")
    all_refs, rprob = R.load()
    refs, missing = R.pick(all_refs, a.refs)
    if missing:
        raise Fail("; ".join(missing + rprob))
    restricted = restrictions_of(descs)
    for r in refs:
        why = RS.reference_problem(r["wav"], out_root(), restricted)
        if why:
            raise Fail(f"reference {r['name']!r} refused (licence restriction, see restrictions.json): {why}")
    want_kinds = {x.strip() for x in a.modes.split(",") if x.strip()} if a.modes else None
    if want_kinds and not want_kinds <= set(E.MODE_KINDS):
        raise Fail(f"unknown mode kind(s): {', '.join(sorted(want_kinds - set(E.MODE_KINDS)))} (known: {', '.join(E.MODE_KINDS)})")
    os.makedirs(rdir, exist_ok=True)
    mpath = os.path.join(rdir, "manifest.json")
    man = runner.load_manifest(mpath)
    man["run"] = a.run
    man.setdefault("suites", [])
    for s in suites:
        if not any(x.get("suite") == s["suite"] for x in man["suites"]):
            man["suites"].append({"suite": s["suite"], "path": s["path"], "private": s["private"]})
    man.setdefault("refs", {})
    for r in refs:
        man["refs"][r["name"]] = {"wav": r["wav"], "text": "" if r["private"] else r["text"], "private": r["private"]}
    refmap = {r["name"]: r for r in refs}
    failures = 0
    for d in chosen:
        name = d["name"]
        ent = man["engines"].setdefault(name, {"sessions": []})
        rst = restricted.get(name) or {}
        ent.update({"title": d["title"], "descriptor": d["path"], "capabilities": d["capabilities"], "source": d.get("source"), "skipped": None,
                    "restrictions": rst if RS.any_set(rst) else None})
        cpu_only = bool(d.get("cpuOnly") or rst.get("cpuOnly"))
        miss = E.missing_files(d)
        if miss:
            ent["skipped"] = "; ".join(miss)
            log(f"{name}: skipped: {ent['skipped']}")
            failures += 1
            runner.save_json(mpath, man)
            continue
        modes = E.modes_for(d, refs, want_kinds, a.presets)
        ent["modes"] = sorted(set(ent.get("modes") or []) | {m["mode"] for m in modes})
        if not modes:
            ent["skipped"] = "no mode of this engine matches (--modes / --refs / capabilities)"
            log(f"{name}: {ent['skipped']}")
            runner.save_json(mpath, man)
            continue
        if not a.dry_run and not ent.get("probe"):
            ent["probe"] = runner.probe(d, timeout=a.probe_timeout)
            if ent["probe"].get("error"):
                log(f"{name}: --probe says: {ent['probe']['error']} (trying anyway)")
        edir = os.path.join(rdir, name)
        for seed in seeds:
            jobs = runner.build_jobs(name, modes, lines, refmap, seed, edir)
            todo = [j for j in jobs if a.force or not runner.is_done(man, j)]
            log(f"{name} seed {seed}: {len(todo)} of {len(jobs)} clips to make ({', '.join(m['mode'] for m in modes)})")
            jpath = os.path.join(rdir, "jobs", f"{name}_s{seed}.jsonl")
            if a.dry_run:
                runner.write_jobs(jpath, todo)
                continue
            if not todo:
                continue
            os.makedirs(edir, exist_ok=True)
            lock = runner.GpuLock(lock_path(), f"bench:{name}", wait=a.wait * 60, log=log)
            if a.device == "cpu" or cpu_only:
                lock.held = False  # CONTRACT.md: the lock is for GPU jobs; a CPU run does not take it
            elif not lock.acquire():
                msg = f"not run: {lock.reason}"
                log(f"{name} seed {seed}: {msg}")
                ent["sessions"].append({"seed": seed, "started": runner.now(), "error": msg, "jobs": len(todo), "ok": 0, "failed": 0})
                failures += 1
                runner.save_json(mpath, man)
                continue
            try:
                def on_clip(job, rec, _man=man):
                    _man["clips"][rec["key"]] = rec
                sess = runner.run_session(d, todo, jpath, seed, a.device, os.path.join(rdir, "logs", f"{name}_s{seed}.log"),
                                          idle=d.get("timeoutSeconds") or a.idle, on_clip=on_clip, log=log,
                                          gpu=not cpu_only and a.device != "cpu")
            finally:
                lock.release()
            ent["sessions"].append(sess)
            if rst.get("noReference") or rst.get("noExport"):
                RS.mark_dir(edir, name, rst.get("reason", ""))
                RS.register(out_root(), name, [c["out"] for c in man["clips"].values() if c.get("engine") == name and c.get("ok")])
            if sess.get("error") or sess["failed"]:
                failures += 1
            runner.save_json(mpath, man)
    runner.save_json(mpath, man)
    n_ok = sum(1 for c in man["clips"].values() if c.get("ok"))
    log(f"manifest: {mpath} ({n_ok} clips ok of {len(man['clips'])})")
    return 1 if failures else 0


# ---------------------------------------------------------------- evaluate

def analyse(work_dir: str, jobs: list[dict], device: str) -> dict:
    """Run analyze.py over jobs; returns {key: record} (the last record per key)."""
    os.makedirs(work_dir, exist_ok=True)
    jpath, rpath = os.path.join(work_dir, "analysis_jobs.jsonl"), os.path.join(work_dir, "analysis_raw.jsonl")
    runner.write_jobs(jpath, jobs)
    if not os.path.isfile(ASR_PYTHON):
        raise Fail(f"the Python with the recognisers is not there: {ASR_PYTHON} (set TTS_BENCH_ASR_PYTHON)")
    lock = None
    dev = device
    if device == "auto":
        lock = runner.GpuLock(lock_path(), "bench:evaluate", wait=0, log=log)
        dev = "cuda:0" if lock.acquire() else "cpu"
        if dev == "cpu":
            log(f"GPU not free ({lock.reason}): the recognisers run on the CPU (slower)")
    elif device.startswith("cuda"):
        lock = runner.GpuLock(lock_path(), "bench:evaluate", wait=30 * 60, log=log)
        if not lock.acquire():
            raise Fail(f"GPU not free: {lock.reason}. Try --device cpu.")
    cmd = [ASR_PYTHON, "-X", "utf8", os.path.join(HERE, "analyze.py"), "--jobs", jpath, "--out", rpath, "--device", dev]
    log(f"analysing {len(jobs)} files on {dev} ...")
    try:
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        with io.open(os.path.join(work_dir, "analysis.log"), "ab") as errf:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf, env=env, stdin=subprocess.DEVNULL)
            for raw in iter(p.stdout.readline, b""):
                log("  " + raw.decode("utf-8", "replace").strip()[:300])
            p.wait()
        if p.returncode != 0:
            raise Fail(f"analyze.py failed (exit {p.returncode}); see {os.path.join(work_dir, 'analysis.log')}")
    except OSError as e:
        raise Fail(f"cannot start analyze.py: {e}") from None
    finally:
        if lock:
            lock.release()
    return read_raw(rpath)


def read_raw(path: str) -> dict:
    out = {}
    try:
        with io.open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and isinstance(r.get("key"), str):
                    out[r["key"]] = r
    except OSError:
        pass
    return out


def manifest_lines(man: dict) -> tuple[dict, list[dict]]:
    """{(suite, id): line} for the suites of a run, and the suites' info."""
    lines, info = {}, []
    for s in man.get("suites") or []:
        try:
            su = SU.load(s.get("path") or s.get("suite"))
        except SU.SuiteError as e:
            log(f"suite {s.get('suite')}: {e} (its clips are not scored)")
            continue
        src = "parser" if any(l.get("readingSource") == "parser" for l in su["lines"]) else "hand"
        info.append({"suite": su["suite"], "private": su["private"], "readingSource": src, "description": su["description"]})
        for l in su["lines"]:
            lines[(su["suite"], l["id"])] = l
    return lines, info


def load_run(name: str) -> tuple[str, dict]:
    rdir = run_dir(name)
    mpath = os.path.join(rdir, "manifest.json")
    if not os.path.isfile(mpath):
        raise Fail(f"no manifest: {mpath} (run `bench.py run --run {name}` first)")
    man = runner.load_manifest(mpath)
    if not man.get("clips"):
        raise Fail(f"{mpath}: no clips")
    return rdir, man


def score_run(rdir: str, man: dict, raw: dict) -> tuple[list[dict], list[dict], list[str]]:
    lines, info = manifest_lines(man)
    problems = []
    clips = []
    for key, c in man["clips"].items():
        if not isinstance(c, dict):
            continue
        line = lines.get((c.get("suite"), c.get("line")))
        if line is None:
            problems.append(f"{key}: its line is no longer in the suite")
            continue
        sc = S.score_clip(line, raw.get(key), {**c, "key": key})
        if not sc.get("sampleRate") and isinstance(c.get("sampleRate"), int):
            sc["sampleRate"] = c["sampleRate"]
        clips.append({**{k: c.get(k) for k in ("engine", "mode", "kind", "suite", "category", "line", "seed", "out", "elapsed")}, **sc, "key": key})
    return clips, info, problems


def cmd_evaluate(a) -> int:
    rdir, man = load_run(a.run)
    lines, _ = manifest_lines(man)
    jobs = []
    for key, c in man["clips"].items():
        if isinstance(c, dict) and c.get("ok") and isinstance(c.get("out"), str):
            j = {"key": key, "wav": c["out"], "norm": norm_path(rdir, c)}
            l = lines.get((c.get("suite"), c.get("line")))
            if l and l.get("readingSource") == "parser":
                j["readingOf"] = l.get("readingOf") or l["text"]
                j["words"] = [w["surface"] for w in l.get("words") or []]
            jobs.append(j)
    raw = analyse(os.path.join(rdir, "analysis"), jobs, a.device) if jobs else {}
    descs, _ = E.load_all()
    restricted = restrictions_of(descs)
    for name, rst in restricted.items():
        if rst.get("noReference") or rst.get("noExport"):
            ldir = os.path.join(rdir, "listen", name)
            if os.path.isdir(ldir):
                RS.mark_dir(ldir, name, rst.get("reason", ""))
                RS.register(out_root(), name, [r["norm"] for k, r in raw.items() if r.get("norm") and (man["clips"].get(k) or {}).get("engine") == name])
            if name in (man.get("engines") or {}):
                man["engines"][name]["restrictions"] = rst
    clips, info, problems = score_run(rdir, man, raw)
    groups = {}
    for (eng, mode), rows in report.group_rows(clips, lambda c: (c["engine"], c["mode"])).items():
        groups[f"{eng} / {mode}"] = {"all": S.summarize(rows),
                                     "bySuite": {s: S.summarize(r) for s, r in report.group_rows(rows, lambda c: c["suite"]).items()},
                                     "byCategory": {s: S.summarize(r) for s, r in report.group_rows(rows, lambda c: f"{c['suite']}/{c['category']}").items()}}
    runner.save_json(os.path.join(rdir, "scores.json"), {"run": a.run, "created": runner.now(), "clips": clips, "groups": groups, "problems": problems})
    md = report.build(a.run, man, clips, info, problems)
    with io.open(os.path.join(rdir, "report.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(md)
    n_bad = sum(1 for c in clips if c.get("status") != "ok")
    log(f"scores: {os.path.join(rdir, 'scores.json')}\nreport: {os.path.join(rdir, 'report.md')} ({len(clips)} clips, {n_bad} not ok)")
    return 0


# ---------------------------------------------------------------- pages

def load_scores(rdir: str, man: dict) -> list[dict]:
    p = os.path.join(rdir, "scores.json")
    try:
        with io.open(p, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("clips"), list):
            return [c for c in data["clips"] if isinstance(c, dict)]
    except (OSError, ValueError):
        pass
    log("no scores.json yet (run `evaluate`): the page shows the audio without numbers")
    clips, _, _ = score_run(rdir, man, {})
    return clips


def page_clips(rdir: str, clips: list[dict]) -> list[dict]:
    out = []
    for c in clips:
        d = {k: c.get(k) for k in ("key", "engine", "mode", "kind", "suite", "category", "line", "seed", "status", "error", "perCtc", "perWhisper",
                                   "rangeSemitones", "f0Median", "moraePerSec", "secondsPerChar", "rtf", "misread", "misreadWords",
                                   "skippedTail", "whisper", "ctc", "seconds")}
        normed = pages.rel_audio(rdir, c.get("norm")) if c.get("norm") else None
        d["audio"] = normed or pages.rel_audio(rdir, c.get("out"))
        d["normalized"] = bool(normed)
        for k in ("sampleRate", "lufs", "rmsDb", "peakDb", "clippedSamples", "leadSilence", "tailSilence", "normGainDb", "normLimited"):
            d[k] = c.get(k)
        d["condition"] = report.condition(c)
        out.append(d)
    return out


def page_lines(man: dict) -> list[dict]:
    lines, _ = manifest_lines(man)
    return [{k: l.get(k) for k in ("id", "suite", "category", "text", "reading", "words", "note", "instruct")} for l in lines.values()]


def cmd_listen(a) -> int:
    rdir, man = load_run(a.run)
    clips = page_clips(rdir, load_scores(rdir, man))
    path = pages.listen_page(rdir, a.run, page_lines(man), clips)
    log(f"listening page: {path}")
    print(path)
    return 0


def cmd_compare(a) -> int:
    rdir, man = load_run(a.run)
    scored = load_scores(rdir, man)
    clips = page_clips(rdir, scored)
    lt = {f"{l['suite']}|{l['id']}": l["text"] for l in page_lines(man)}
    path = pages.compare_page(rdir, a.run, report.ranks(scored), clips, lt)
    for g in report.ranks(scored):
        log(g["title"])
        for i, r in enumerate(g["rows"], 1):
            rate = "–" if r["misreadWordRate"] is None else f"{r['misreadWordRate'] * 100:.1f} %"
            log(f"  {i}. {r['engine']} / {r['mode']}: misread words {rate}, PER {r['perCtc']} / {r['perWhisper']}, range {r['rangeSemitones']}")
    log(f"compare page: {path}")
    print(path)
    return 0


def cmd_export(a) -> int:
    """Copy the pages, scores, report and listening copies of a run to another folder. The audio of
    engines whose licence forbids handing it on (restrictions.json noExport, e.g. VOICEPEAK) is always
    left out; their numbers stay."""
    rdir, man = load_run(a.run)
    dest = os.path.abspath(a.to)
    if os.path.normcase(dest).startswith(os.path.normcase(os.path.abspath(rdir))):
        raise Fail("--to must be outside the run folder")
    descs, _ = E.load_all()
    restricted = restrictions_of(descs)
    blocked = {n for n, r in restricted.items() if r.get("noExport")}
    scored = load_scores(rdir, man)
    clips = page_clips(rdir, scored)
    os.makedirs(dest, exist_ok=True)
    copied = left_out = 0
    for c in clips:
        if c["engine"] in blocked:
            c["audio"] = None
            left_out += 1
            continue
        if not c.get("audio") or c["audio"].startswith("file:"):
            c["audio"] = None
            continue
        src = os.path.join(rdir, c["audio"])
        dst = os.path.join(dest, c["audio"])
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            shutil.copyfile(src, dst)
            copied += 1
        except OSError as e:
            log(f"not copied: {src}: {e}")
            c["audio"] = None
    for c in scored:
        if c.get("engine") in blocked:
            c["out"] = c["norm"] = None
    runner.save_json(os.path.join(dest, "scores.json"), {"run": a.run, "exported": runner.now(), "clips": scored,
                                                        "audioLeftOut": sorted(blocked)})
    note = f" 利用規約によりこのエンジンの音声は含めていません: {', '.join(sorted(blocked))}。" if blocked else ""
    pages.listen_page(dest, a.run, page_lines(man), clips, note)
    lt = {f"{l['suite']}|{l['id']}": l["text"] for l in page_lines(man)}
    pages.compare_page(dest, a.run, report.ranks(scored), clips, lt)
    rp = os.path.join(rdir, "report.md")
    if os.path.isfile(rp):
        shutil.copyfile(rp, os.path.join(dest, "report.md"))
    log(f"exported to {dest}: {copied} audio files; left out (licence): {left_out} clips of {', '.join(sorted(blocked)) or '-'}")
    return 0


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list", help="engines found, probe each")
    p.add_argument("--no-probe", action="store_true")
    p.add_argument("--timeout", type=float, default=300)
    p = sub.add_parser("suites", help="check the suites")
    p.add_argument("--private", action="append", help="also check a private suite (path)")
    p = sub.add_parser("refs", help="list reference voices; --check runs the recognisers on them")
    p.add_argument("--check", action="store_true")
    p.add_argument("--device", default="auto")
    p = sub.add_parser("run", help="synthesise")
    p.add_argument("--engines", required=True, help="a,b or all")
    p.add_argument("--suite", required=True, help="names or paths, comma-separated, or all (every suite but smoke)")
    p.add_argument("--private-suite", action="append", help="a private suite outside the repository (path); may repeat")
    p.add_argument("--refs", default="ref_f1", help="reference voices for clone modes (names in refs.json / private_refs.json)")
    p.add_argument("--seeds", default="1")
    p.add_argument("--run", required=True)
    p.add_argument("--modes", help=f"mode kinds to run (default: all the engine supports): {','.join(E.MODE_KINDS)}")
    p.add_argument("--presets", default="first", help="first, all, or names of preset voices")
    p.add_argument("--lines", help="only these line ids")
    p.add_argument("--limit", type=int, default=0, help="only the first N lines of each suite")
    p.add_argument("--device", default="cuda:0")
    p.add_argument("--wait", type=float, default=30, help="minutes to wait for the GPU lock per engine (then skip it)")
    p.add_argument("--idle", type=float, default=900, help="seconds without output before a wrapper is killed")
    p.add_argument("--probe-timeout", type=float, default=300)
    p.add_argument("--force", action="store_true", help="redo clips that exist")
    p.add_argument("--dry-run", action="store_true", help="write the job files only")
    p = sub.add_parser("evaluate", help="recognisers + measurements -> scores.json, report.md")
    p.add_argument("--run", required=True)
    p.add_argument("--device", default="auto", help="auto (GPU if the lock is free, else CPU), cuda:0, cpu")
    p = sub.add_parser("export", help="copy pages, scores and listening copies elsewhere (restricted engines' audio left out)")
    p.add_argument("--run", required=True)
    p.add_argument("--to", required=True)
    for name in ("listen", "compare"):
        p = sub.add_parser(name)
        p.add_argument("--run", required=True)
    a = ap.parse_args(argv)
    fn = {"list": cmd_list, "suites": cmd_suites, "refs": cmd_refs, "run": cmd_run, "evaluate": cmd_evaluate,
          "listen": cmd_listen, "compare": cmd_compare, "export": cmd_export}[a.cmd]
    try:
        return fn(a)
    except Fail as e:
        log(f"error: {e}")
        return 2
    except KeyboardInterrupt:
        log("interrupted")
        return 130
    except Exception as e:  # noqa: BLE001  last resort: a message, not a traceback
        log(f"error: unexpected {type(e).__name__}: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
