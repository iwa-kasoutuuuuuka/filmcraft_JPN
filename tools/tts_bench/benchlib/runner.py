"""Running engines: GPU lock, VRAM sampling, job files, one wrapper process per engine and seed, manifest.

The wrapper protocol is the one of CONTRACT.md (``--jobs``, ``--probe``, ``--seed``, ``--device``).
Everything a wrapper prints that is not a protocol line is ignored (and logged); a wrapper that stops
talking for ``idle`` seconds is killed and its remaining lines are marked failed. A failing engine
never stops the run.
"""

from __future__ import annotations

import datetime as _dt
import io
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import wave

from . import engines as _engines

MAX_LINE = 1_000_000  # bytes of one stdout line kept
NVSMI = os.environ.get("TTS_BENCH_NVIDIA_SMI", "nvidia-smi")


def now() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


def gpu_mem_used() -> int | None:
    """MiB used on GPU 0, or None when nvidia-smi is not available."""
    if NVSMI == "none":
        return None
    try:
        r = subprocess.run([NVSMI, "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                           capture_output=True, timeout=15, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        return int(r.stdout.decode("ascii", "replace").strip().splitlines()[0].strip())
    except (ValueError, IndexError):
        return None


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class GpuLock:
    """CONTRACT.md "GPU lock": memory under `max_used` MiB, then create the lock file exclusively."""

    def __init__(self, path: str, owner: str, max_used: int = 3000, wait: float = 0.0, poll: float = 20.0, log=None):
        self.path, self.owner, self.max_used, self.wait, self.poll = path, owner, max_used, wait, poll
        self.token = f"{owner} pid {os.getpid()} {now()}"
        self.held = False
        self.log = log or (lambda s: print(s, file=sys.stderr))
        self.reason = ""

    def acquire(self) -> bool:
        deadline = time.time() + max(0.0, self.wait)
        while True:
            used = gpu_mem_used()
            if used is not None and used >= self.max_used:
                self.reason = f"GPU busy ({used} MiB used, limit {self.max_used})"
            else:
                try:
                    fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError:
                    self.reason = f"lock exists: {self.path} ({self._holder()})"
                except OSError as e:
                    self.reason = f"cannot create lock {self.path}: {e}"
                    return False
                else:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        f.write(self.token + "\n")
                    self.held = True
                    return True
            if time.time() >= deadline:
                return False
            self.log(f"waiting for the GPU: {self.reason}")
            time.sleep(min(self.poll, max(1.0, deadline - time.time())))

    def _holder(self) -> str:
        try:
            with io.open(self.path, encoding="utf-8", errors="replace") as f:
                return f.read(200).strip()
        except OSError:
            return "?"

    def release(self) -> None:
        if not self.held:
            return
        try:
            if self._holder().startswith(self.token.split(" ")[0]):
                os.remove(self.path)
        except OSError:
            pass
        self.held = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()


class VramSampler(threading.Thread):
    def __init__(self, interval: float = 0.5):
        super().__init__(daemon=True)
        self.interval = interval
        self.peak: int | None = None
        self._halt = threading.Event()

    def run(self):
        while not self._halt.is_set():
            u = gpu_mem_used()
            if u is not None and (self.peak is None or u > self.peak):
                self.peak = u
            self._halt.wait(self.interval)

    def stop(self) -> int | None:
        self._halt.set()
        if self.ident is not None:  # started
            self.join(timeout=20)
        return self.peak


# ---------------------------------------------------------------- jobs

def clip_key(engine: str, suite: str, line_id: str, mode: str, seed: int) -> str:
    return f"{engine}|{suite}|{line_id}|{mode}|s{seed}"


def build_jobs(engine: str, modes: list[dict], lines: list[dict], refs: dict[str, dict], seed: int, out_dir: str) -> list[dict]:
    """Job dicts (protocol fields plus bookkeeping under "_") for one engine and seed."""
    jobs = []
    for m in modes:
        slug = _engines.mode_slug(m["mode"])
        for l in lines:
            job = {"id": f"{l['id']}__{slug}", "text": l["text"],
                   "out": os.path.join(out_dir, f"{l['id']}__{slug}__s{seed}.wav")}
            kind = m["kind"]
            if kind in ("clone", "cloneinstruct"):
                r = refs[m["ref"]]
                job["refAudio"], job["refText"] = r["wav"], r["text"]
            if kind in ("preset", "instruct") and m.get("speaker"):
                job["speaker"] = m["speaker"]
            if kind in ("instruct", "cloneinstruct"):
                if not l.get("instruct"):
                    continue
                job["instruct"] = l["instruct"]
            if kind == "design":
                job["design"] = refs[m["ref"]]["design"]
            job["_"] = {"key": clip_key(engine, l["suite"], l["id"], m["mode"], seed), "engine": engine, "suite": l["suite"],
                        "line": l["id"], "category": l["category"], "mode": m["mode"], "kind": kind, "seed": seed}
            jobs.append(job)
    return jobs


def write_jobs(path: str, jobs: list[dict]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with io.open(path, "w", encoding="utf-8", newline="\n") as f:
        for j in jobs:
            f.write(json.dumps({k: v for k, v in j.items() if k != "_"}, ensure_ascii=False) + "\n")


def wav_info(path: str) -> dict | None:
    """{"seconds", "sampleRate", "channels"} of a PCM WAV, or None when it cannot be read."""
    try:
        with wave.open(path, "rb") as w:
            rate, n = w.getframerate(), w.getnframes()
            if rate <= 0:
                return None
            return {"seconds": round(n / rate, 3), "sampleRate": rate, "channels": w.getnchannels()}
    except (OSError, EOFError, wave.Error, ValueError):
        return None


# ---------------------------------------------------------------- manifest

def load_manifest(path: str) -> dict:
    try:
        with io.open(path, encoding="utf-8") as f:
            m = json.load(f)
        if isinstance(m, dict) and isinstance(m.get("clips"), dict):
            m.setdefault("engines", {})
            return m
    except (OSError, ValueError):
        pass
    return {"version": 1, "created": now(), "engines": {}, "clips": {}}


def save_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=1, allow_nan=False, default=str))
    os.replace(tmp, path)


def is_done(manifest: dict, job: dict) -> bool:
    rec = manifest["clips"].get(job["_"]["key"])
    if rec and rec.get("ok") and os.path.isfile(job["out"]) and os.path.getsize(job["out"]) > 44:
        return True
    return False


# ---------------------------------------------------------------- processes

def child_env(desc: dict) -> dict:
    env = dict(os.environ)
    env.update(desc.get("env") or {})
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def probe(desc: dict, timeout: float = 300) -> dict:
    """The wrapper's --probe JSON, or {"error": ...}."""
    missing = _engines.missing_files(desc)
    if missing:
        return {"error": "; ".join(missing)}
    cmd = [desc["python"], "-X", "utf8", desc["script"], "--probe"] + desc.get("args", [])
    try:
        r = subprocess.run(cmd, cwd=desc.get("cwd") or None, env=child_env(desc), capture_output=True,
                           timeout=timeout, creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return {"error": f"--probe did not answer in {timeout:.0f} s"}
    except OSError as e:
        return {"error": f"cannot start: {e}"}
    found = None
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                found = obj
    if found is None:
        tail = r.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        return {"error": f"--probe printed no JSON (exit {r.returncode}): " + " | ".join(tail)[:500]}
    if r.returncode != 0 and not found.get("error"):
        found["error"] = f"exit code {r.returncode}"
    return found


def _reader(stream, q: queue.Queue):
    try:
        for raw in iter(stream.readline, b""):
            q.put(raw[:MAX_LINE])
    except (OSError, ValueError):
        pass
    finally:
        q.put(None)


def run_session(desc: dict, jobs: list[dict], jobs_path: str, seed: int, device: str, log_path: str,
                idle: float = 900.0, on_clip=None, log=None, gpu: bool | None = None) -> dict:
    """Run one wrapper process over `jobs`. Returns the session record; calls on_clip(job, record)
    for every job (also the ones the wrapper never answered)."""
    log = log or (lambda s: print(s, file=sys.stderr))
    write_jobs(jobs_path, jobs)
    by_id = {j["id"]: j for j in jobs}
    answered: set[str] = set()
    sess = {"seed": seed, "started": now(), "jobs": len(jobs), "ok": 0, "failed": 0, "loadSeconds": None,
            "wallSeconds": None, "vramBeforeMb": None, "vramPeakMb": None, "vramGb": None, "exitCode": None, "error": None,
            "log": log_path}
    cmd = [desc["python"], "-X", "utf8", desc["script"], "--jobs", jobs_path, "--seed", str(seed), "--device", device] + desc.get("args", [])
    os.makedirs(os.path.dirname(os.path.abspath(log_path)) or ".", exist_ok=True)
    on_gpu = (device != "cpu") if gpu is None else gpu
    before = gpu_mem_used() if on_gpu else None  # on the CPU the GPU numbers would be other processes'
    sess["vramBeforeMb"] = before
    sampler = VramSampler()
    if on_gpu:
        sampler.start()
    t0 = time.time()
    last = t0
    proc = None
    with io.open(log_path, "ab") as errf:
        errf.write(f"\n==== {now()} {' '.join(cmd)}\n".encode("utf-8"))
        errf.flush()
        try:
            proc = subprocess.Popen(cmd, cwd=desc.get("cwd") or None, env=child_env(desc), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=errf, creationflags=_NO_WINDOW)
        except OSError as e:
            sess["error"] = f"cannot start the wrapper: {e}"
        if proc is not None:
            q: queue.Queue = queue.Queue()
            th = threading.Thread(target=_reader, args=(proc.stdout, q), daemon=True)
            th.start()
            while True:
                try:
                    raw = q.get(timeout=idle)
                except queue.Empty:
                    sess["error"] = f"no output for {idle:.0f} s: killed"
                    proc.kill()
                    break
                if raw is None:
                    break
                text = raw.decode("utf-8", "replace").strip()
                try:
                    obj = json.loads(text) if text.startswith("{") else None
                except ValueError:
                    obj = None
                if not isinstance(obj, dict):
                    if text:
                        errf.write(b"[stdout, not protocol] " + raw[:2000] + b"\n")
                    continue
                t = time.time()
                if obj.get("done") is True:
                    ls = obj.get("loadSeconds")
                    sess["loadSeconds"] = round(float(ls), 2) if isinstance(ls, (int, float)) and ls == ls and abs(ls) < 1e7 else None
                    continue
                jid = obj.get("id")
                if not isinstance(jid, str) or jid not in by_id or jid in answered:
                    continue
                answered.add(jid)
                job = by_id[jid]
                rec = dict(job["_"])
                rec.update({"text": job["text"], "out": job["out"], "finished": now()})
                if obj.get("ok") is True and not obj.get("error"):
                    el = obj.get("elapsed")
                    if isinstance(el, (int, float)) and el == el and 0 <= el < 1e6:
                        rec["elapsed"], rec["elapsedSource"] = round(float(el), 3), "wrapper"
                    else:
                        rec["elapsed"], rec["elapsedSource"] = round(t - last, 3), "wall"
                    info = wav_info(job["out"])
                    if info is None:
                        rec.update({"ok": False, "error": "the wrapper said ok but the WAV is missing or unreadable"})
                    else:
                        rec.update({"ok": True, **info})
                else:
                    rec.update({"ok": False, "error": str(obj.get("error") or "failed")[:1000]})
                last = t
                sess["ok" if rec["ok"] else "failed"] += 1
                if on_clip:
                    on_clip(job, rec)
            try:
                proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=30)
            sess["exitCode"] = proc.returncode
            if proc.returncode not in (0, None) and not sess["error"]:
                sess["error"] = f"wrapper exited with code {proc.returncode}"
    peak = sampler.stop()
    sess["wallSeconds"] = round(time.time() - t0, 2)
    sess["vramPeakMb"] = peak
    if peak is not None and before is not None:
        sess["vramGb"] = round(max(0, peak - before) / 1024, 2)
    for j in jobs:
        if j["id"] not in answered:
            rec = dict(j["_"])
            rec.update({"text": j["text"], "out": j["out"], "ok": False, "finished": now(),
                        "error": "no result from the wrapper" + (f" ({sess['error']})" if sess["error"] else "")})
            sess["failed"] += 1
            if on_clip:
                on_clip(j, rec)
    sess["finished"] = now()
    log(f"  seed {seed}: {sess['ok']} ok, {sess['failed']} failed, load {sess['loadSeconds']} s, wall {sess['wallSeconds']} s, VRAM {sess['vramGb']} GB"
        + (f", error: {sess['error']}" if sess["error"] else ""))
    return sess


def safe_run_name(name: str) -> str | None:
    return name if isinstance(name, str) and re.match(r"^[0-9A-Za-z][0-9A-Za-z_\-.]{0,60}$", name) and ".." not in name else None
