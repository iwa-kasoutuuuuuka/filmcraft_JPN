"""Licence restrictions per engine (restrictions.json plus a descriptor's own `restrictions`).

What is enforced:

* ``noReference``: a reference voice (refs.json, private_refs.json, ``--refs``) is refused when its file is
  the output of such an engine: inside an output folder of that engine (a folder that holds the marker
  file ``RESTRICTED_OUTPUT.txt``, or ``out/<run>/<engine>/`` / ``out/<run>/listen/<engine>/``), or with the
  same content (SHA-1) as any output registered in ``out/restricted_outputs.json`` (catches copies).
* ``noTarget``: by construction. Scoring compares every clip only with the suite's hand-written reading;
  no clip of any engine is ever used as the expected answer for another.
* ``noExport``: ``bench.py export`` leaves the audio of such engines out (always).
* ``cpuOnly``: the engine runs without the GPU lock and without VRAM sampling.
"""

from __future__ import annotations

import hashlib
import io
import json
import os

from .suites import HERE, SuiteError, read_json

RESTRICTIONS_FILE = os.path.join(HERE, "restrictions.json")
MARKER = "RESTRICTED_OUTPUT.txt"
KEYS = ("noReference", "noTarget", "noExport", "cpuOnly")


def table(path: str | None = None) -> dict[str, dict]:
    """{engine: {noReference, noTarget, noExport, cpuOnly, reason}} from restrictions.json."""
    try:
        data = read_json(path or RESTRICTIONS_FILE, 1_000_000)
    except SuiteError:
        return {}
    eng = data.get("engines") if isinstance(data, dict) else None
    out = {}
    for name, r in (eng.items() if isinstance(eng, dict) else []):
        if isinstance(name, str) and isinstance(r, dict):
            out[name] = {**{k: bool(r.get(k)) for k in KEYS}, "reason": r.get("reason") if isinstance(r.get("reason"), str) else ""}
    return out


def for_engine(name: str, descriptor_restrictions=None, tbl: dict | None = None) -> dict:
    base = (tbl if tbl is not None else table()).get(name, {})
    own = descriptor_restrictions if isinstance(descriptor_restrictions, dict) else {}
    out = {k: bool(base.get(k)) or bool(own.get(k)) for k in KEYS}
    reasons = [x for x in (base.get("reason"), own.get("reason") if isinstance(own.get("reason"), str) else "") if x]
    out["reason"] = " / ".join(reasons)
    return out


def any_set(r: dict) -> bool:
    return any(r.get(k) for k in KEYS)


def sha1_file(path: str, limit: int = 2_000_000_000) -> str | None:
    h = hashlib.sha1()
    try:
        with open(path, "rb") as f:
            n = 0
            while True:
                b = f.read(1 << 20)
                if not b:
                    break
                n += len(b)
                if n > limit:
                    return None
                h.update(b)
    except OSError:
        return None
    return h.hexdigest()


def registry_path(out_root: str) -> str:
    return os.path.join(out_root, "restricted_outputs.json")


def load_registry(out_root: str) -> dict:
    try:
        with io.open(registry_path(out_root), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and isinstance(d.get("files"), dict) else {"files": {}}
    except (OSError, ValueError):
        return {"files": {}}


def register(out_root: str, engine: str, paths: list[str], reason: str = "") -> int:
    """Record the content hash of restricted outputs; returns how many were added."""
    reg = load_registry(out_root)
    n = 0
    for p in paths:
        h = sha1_file(p)
        if h and h not in reg["files"]:
            reg["files"][h] = {"engine": engine, "path": p}
            n += 1
    if n:
        os.makedirs(out_root, exist_ok=True)
        tmp = registry_path(out_root) + ".tmp"
        with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(reg, ensure_ascii=False, indent=1))
        os.replace(tmp, registry_path(out_root))
    return n


def mark_dir(directory: str, engine: str, reason: str) -> None:
    """Put the marker file in an output folder of a restricted engine."""
    try:
        os.makedirs(directory, exist_ok=True)
        p = os.path.join(directory, MARKER)
        if not os.path.isfile(p):
            with io.open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(f"Output of {engine}. Licence restrictions: do not use as reference audio, training data or tuning target "
                        f"for another TTS; do not distribute. {reason}\n")
    except OSError:
        pass


def reference_problem(path: str, out_root: str, restricted: dict[str, dict]) -> str | None:
    """Why `path` may not be used as reference audio, or None when it may."""
    blocked = {e for e, r in restricted.items() if r.get("noReference")}
    if not blocked:
        return None
    ap = os.path.normcase(os.path.abspath(path))
    d = os.path.dirname(ap)
    for _ in range(40):  # a marker in the file's folder or any parent
        if os.path.isfile(os.path.join(d, MARKER)):
            return f"{path} is in an output folder of a restricted engine ({d})"
        nd = os.path.dirname(d)
        if nd == d:
            break
        d = nd
    root = os.path.normcase(os.path.abspath(out_root))
    if ap.startswith(root + os.sep):
        parts = ap[len(root) + 1:].split(os.sep)
        names = {os.path.normcase(e) for e in blocked}
        if len(parts) >= 2 and (parts[1] in names or (len(parts) >= 3 and parts[1] == "listen" and parts[2] in names)):
            return f"{path} is output of a restricted engine"
    h = sha1_file(path)
    hit = load_registry(out_root)["files"].get(h) if h else None
    if hit and hit.get("engine") in blocked:
        return f"{path} has the same content as output of {hit.get('engine')} ({hit.get('path')})"
    return None
