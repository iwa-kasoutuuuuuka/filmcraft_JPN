#!/usr/bin/env python3
"""FilmCraft TTS script for EVE The Lost One backed by the trained Style-Bert-VITS2 model (personal study), with
one resident engine process so the model loads once per run, not once per episode or fix round.

FilmCraft's CLI (script.synthesize, docs/script.md; protocol in docs/text-to-speech.md) runs

    python -X utf8 -I lo_sbv2_tts.py --jobs JOBS.jsonl [--model M] [--device D] [--language L] [--batch N]

and reads JSON lines on stdout. This file is that script. It does not load the engine itself: it hands the jobs to
a server (`--serve`, the same file) on 127.0.0.1, started on first use as a detached process, and relays the
server's protocol lines. The server keeps BERT, the front end (with the project user dictionary) and the model(s)
loaded and exits after LO_SBV2_IDLE seconds without a request (default 900). Synthesis itself is
lo_sbv2_synth.Engine (speaker, style and weight from the job's `speaker` and `instruct`).

The job fields FilmCraft sends: id, text (the reading with ruby replaced by kana), out, speaker (the character's
voice.speaker: the model's voice code, written by lo_sbv2_voice_plan.py), instruct ("sbv2:style=...;w=...;
split=...;centre=..."), language. --model is the checkpoint (part of FilmCraft's cache key); --batch and
--language are accepted and ignored (one line at a time, Japanese).

Environment:
    SBV2_ROOT          the engine install (default G:/Gtemp/sbv2)
    LO_SBV2_STATE      folder of server.json / server.log / the spawn lock (default <TEMP>/lo_sbv2_server)
    LO_SBV2_IDLE       seconds the server waits for the next request before it exits (default 900)
    LO_SBV2_DICT       the project user dictionary folder (default lo_sbv2_synth.DICT_DIR)
    SERIES_TTS_VRAM_GB the GPU memory cap (GB) the series runner asks for; applied when the server starts

    python lo_sbv2_tts.py --probe [--model M]       what would speak (no engine load)
    python lo_sbv2_tts.py --status                  the server's state, if one runs
    python lo_sbv2_tts.py --stop-server             asks a running server to exit (after its current request)

The engine (AGPL-3.0) is imported from SBV2_ROOT in the server process; no engine source is copied here.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
sys.dont_write_bytecode = True

import lo_sbv2_synth as S  # noqa: E402

DEFAULT_MODEL = "G:/Gtemp/sbv2/model_assets/lo_p2_all/lo_p2_all_e20_s23100.safetensors"
STATE = os.environ.get("LO_SBV2_STATE") or os.path.join(tempfile.gettempdir(), "lo_sbv2_server")
MAX_LINE = 1 << 20          # one protocol line from the server
MAX_REQUEST = 64 << 20      # one request to the server
START_WAIT = 900.0          # seconds a client waits for a starting server (BERT on a cold disk)
_OUT = None


def emit(obj):
    out = _OUT or sys.stdout
    out.write(json.dumps(obj, ensure_ascii=False) + "\n")
    out.flush()


def state_path(name):
    return os.path.join(STATE, name)


def read_state():
    try:
        with io.open(state_path("server.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            # bytes + replace: tasklist prints a localised (cp932) sentence when the PID does not exist; decoding it as
            # utf-8 made the reader thread fail and stdout None (TypeError) when a stale server.json was left behind
            raw = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True,
                                 timeout=20).stdout
            out = (raw or b"").decode("utf-8", "replace")
            return f'"{pid}"' in out
        except (OSError, subprocess.SubprocessError):
            return True  # cannot tell: assume it lives (the connect decides)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


# ------------------------------------------------------------------------------------------------------- client
def connect(st, timeout=10.0):
    port = st.get("port")
    if not isinstance(port, int) or not (1024 <= port <= 65535):
        return None
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        s.settimeout(None)
        return s
    except OSError:
        return None


def spawn_server():
    """Start a detached server (one at a time: a lock file guards the start)."""
    os.makedirs(STATE, exist_ok=True)
    lock = state_path("spawn.lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
    except FileExistsError:
        try:
            if time.time() - os.path.getmtime(lock) < START_WAIT:
                return  # another client is starting one
            os.remove(lock)
        except OSError:
            return
        return spawn_server()
    log = io.open(state_path("server.log"), "ab")
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    args = [sys.executable, "-X", "utf8", os.path.abspath(__file__), "--serve"]
    env = dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    try:
        for extra in ((0x01000000,) if os.name == "nt" else ()) + (0,):  # CREATE_BREAKAWAY_FROM_JOB first
            try:
                subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True, creationflags=flags | extra,
                                 env=env, cwd=HERE)
                break
            except OSError:
                if extra == 0:
                    raise
    except OSError:
        try:
            os.remove(lock)
        except OSError:
            pass
        raise
    finally:
        log.close()


def wait_server(deadline):
    while time.time() < deadline:
        st = read_state()
        if st.get("ready") and pid_alive(st.get("pid")):
            s = connect(st)
            if s:
                return s, st
        if st.get("error") and st.get("pid") and not pid_alive(st.get("pid")):
            raise RuntimeError(f"the server failed to start: {st.get('error')}")
        emit({"progress": 0.0, "status": "waiting for the Style-Bert-VITS2 server to load"})
        time.sleep(3.0)
    raise RuntimeError(f"no server after {START_WAIT:.0f} s (see {state_path('server.log')})")


def get_server():
    st = read_state()
    s = connect(st) if st.get("ready") else None
    if s:
        return s, st
    if not (st.get("pid") and pid_alive(st.get("pid")) and not st.get("ready")):
        spawn_server()
    return wait_server(time.time() + START_WAIT)


def run_client(jobs, a):
    """Send the jobs, relay the results. A server that dies mid-way is started again once for the rest."""
    left = {str(j.get("id", i)): j for i, j in enumerate(jobs)}
    order = [str(j.get("id", i)) for i, j in enumerate(jobs)]
    ok = failed = 0
    for attempt in range(2):
        todo = [left[i] for i in order if i in left]
        if not todo:
            break
        try:
            s, st = get_server()
        except (RuntimeError, OSError) as e:
            for i in order:
                if i in left:
                    emit({"id": i, "error": str(e)})
                    failed += 1
            left.clear()
            break
        req = {"token": st.get("token"), "jobs": todo, "model": a.model or DEFAULT_MODEL, "device": a.device}
        try:
            data = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
            if len(data) > MAX_REQUEST:
                raise ValueError("request too large")
            s.sendall(data)
            f = s.makefile("rb")
            while True:
                raw = f.readline(MAX_LINE)
                if not raw:
                    break
                try:
                    ev = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                if ev.get("done"):
                    break
                if "id" in ev:
                    jid = str(ev["id"])
                    if jid not in left:
                        continue
                    del left[jid]
                    if ev.get("ok"):
                        ok += 1
                    else:
                        failed += 1
                emit(ev)
        except (OSError, ValueError) as e:
            sys.stderr.write(f"lo_sbv2_tts: connection: {e}\n")
        finally:
            try:
                s.close()
            except OSError:
                pass
        if left and attempt == 0:
            sys.stderr.write(f"lo_sbv2_tts: {len(left)} lines unanswered; asking a server again\n")
    for i in order:
        if i in left:
            emit({"id": i, "error": "the server ended without answering this line"})
            failed += 1
    emit({"done": True, "ok": ok, "failed": failed})
    return 0 if failed == 0 else 1


# ------------------------------------------------------------------------------------------------------- server
def write_state(d):
    os.makedirs(STATE, exist_ok=True)
    tmp = state_path("server.json.tmp")
    with io.open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, state_path("server.json"))


def apply_vram_cap():
    try:
        cap = float(os.environ.get("SERIES_TTS_VRAM_GB") or 0)
    except ValueError:
        cap = 0.0
    if cap <= 0:
        return None
    try:
        import torch

        if torch.cuda.is_available():
            total = torch.cuda.get_device_properties(0).total_memory
            frac = max(0.05, min(1.0, cap * 2**30 / total))
            torch.cuda.set_per_process_memory_fraction(frac, 0)
            return round(frac, 3)
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"vram cap: {e}\n")
    return None


def serve(a):
    os.makedirs(STATE, exist_ok=True)
    idle = S.clamp(os.environ.get("LO_SBV2_IDLE"), 30, 86400, 900.0)
    token = secrets.token_hex(16)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    st = {"pid": os.getpid(), "port": port, "token": token, "ready": False, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
          "idleSeconds": idle, "requests": 0, "lines": 0}
    write_state(st)
    try:
        os.remove(state_path("spawn.lock"))
    except OSError:
        pass
    t0 = time.time()
    try:
        st["vramFraction"] = apply_vram_cap()
        eng = S.Engine(device=a.device, dict_dir=os.environ.get("LO_SBV2_DICT") or S.DICT_DIR)
        _, _, _, ck = eng.model(a.model or DEFAULT_MODEL)
    except Exception as e:  # noqa: BLE001
        st.update(error=f"{type(e).__name__}: {e}")
        write_state(st)
        sys.stderr.write(f"load failed: {e}\n")
        return 2
    st.update(ready=True, loadSeconds=round(time.time() - t0, 1), model=ck, fastBert=bool(getattr(eng, "fast", False)))
    write_state(st)
    sys.stderr.write(f"{time.strftime('%H:%M:%S')} ready on {port} after {st['loadSeconds']} s ({ck})\n")
    srv.settimeout(5.0)
    last = time.time()
    while True:
        if time.time() - last > idle:
            sys.stderr.write(f"{time.strftime('%H:%M:%S')} idle {idle:.0f} s: exiting\n")
            break
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        stop = handle(conn, eng, token, st)
        last = time.time()
        write_state(st)
        if stop:
            sys.stderr.write(f"{time.strftime('%H:%M:%S')} stop asked: exiting\n")
            break
    st.update(ready=False, ended=time.strftime("%Y-%m-%d %H:%M:%S"))
    write_state(st)
    try:
        srv.close()
    except OSError:
        pass
    return 0


def handle(conn, eng, token, st):
    """One request; True when it asked the server to stop."""
    try:
        conn.settimeout(60.0)
        f = conn.makefile("rb")
        raw = f.readline(MAX_REQUEST)
        conn.settimeout(None)
        req = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
        if not isinstance(req, dict) or req.get("token") != token:
            return False
        if req.get("stop"):
            conn.sendall(b'{"done": true, "stopping": true}\n')
            return True
        if req.get("status"):
            conn.sendall((json.dumps(dict(st, done=True), ensure_ascii=False) + "\n").encode("utf-8"))
            return False
        jobs = [j for j in (req.get("jobs") or [])[:S.MAX_JOBS] if isinstance(j, dict)]
        model = req.get("model") if isinstance(req.get("model"), str) and req.get("model") else DEFAULT_MODEL
        st["requests"] = int(st.get("requests") or 0) + 1
        ok = failed = 0
        alive = True
        for i, j in enumerate(jobs):
            r = eng.synth(j, model, i)
            st["lines"] = int(st.get("lines") or 0) + 1
            ok += 1 if r.get("ok") else 0
            failed += 0 if r.get("ok") else 1
            if alive:
                try:
                    conn.sendall((json.dumps(r, ensure_ascii=False) + "\n").encode("utf-8"))
                    conn.sendall((json.dumps({"progress": round((i + 1) / max(1, len(jobs)), 4), "status": f"{i + 1}/{len(jobs)}"})
                                  + "\n").encode("utf-8"))
                except OSError:
                    alive = False  # the client went away: stop here, its next run asks again
                    break
        if alive:
            conn.sendall((json.dumps({"done": True, "ok": ok, "failed": failed}) + "\n").encode("utf-8"))
    except Exception as e:  # noqa: BLE001  a bad request must not end the server
        sys.stderr.write(f"request: {type(e).__name__}: {e}\n")
    finally:
        try:
            conn.close()
        except OSError:
            pass
    return False


def control(what):
    st = read_state()
    s = connect(st) if st.get("ready") else None
    if not s:
        emit(dict(st, running=False))
        return 0 if what == "status" else 1
    try:
        s.sendall((json.dumps({"token": st.get("token"), what: True}) + "\n").encode("utf-8"))
        raw = s.makefile("rb").readline(MAX_LINE)
        emit(dict(json.loads(raw.decode("utf-8")) if raw else {}, running=True))
    finally:
        s.close()
    return 0


def main(argv=None):
    global _OUT
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs")
    ap.add_argument("--model", default="")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--language", default="")
    ap.add_argument("--batch", type=int, default=1)
    ap.add_argument("--vram-fraction", type=float, default=0.0, help="ignored: the server applies SERIES_TTS_VRAM_GB")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--stop-server", action="store_true")
    a = ap.parse_args(argv)
    if a.serve:
        return serve(a)
    # protocol lines go to a copy of stdout; anything a library prints goes to stderr
    _OUT = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    S._PROTO = _OUT
    if a.status:
        return control("status")
    if a.stop_server:
        return control("stop")
    if a.probe:
        try:
            st, cfg, _ = S.model_files(a.model or DEFAULT_MODEL)
            with io.open(cfg, encoding="utf-8") as f:
                data = json.load(f).get("data", {})
            emit({"engine": "sbv2", "model": st, "speakers": list(data.get("spk2id", {})), "styles": list(data.get("style2id", {})),
                  "sampleRate": 44100, "server": read_state().get("ready", False), "error": None})
            return 0
        except (OSError, ValueError) as e:
            emit({"engine": "sbv2", "error": str(e)})
            return 2
    if not a.jobs:
        ap.error("pass --jobs, --probe, --serve, --status or --stop-server")
    jobs = S.read_jobs(a.jobs)
    emit({"progress": 0.0, "status": f"{len(jobs)} lines for Style-Bert-VITS2"})
    return run_client(jobs, a)


if __name__ == "__main__":
    sys.exit(main())
