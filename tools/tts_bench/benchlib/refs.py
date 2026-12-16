"""Reference voices: ``G:/Gtemp/tts_bench/refs/refs.json`` and the optional private list.

``refs.json``: ``{"refs": [{"name", "path", "text", "reading"?, "seconds"?, "made"?, "f0Median"?, "design"?}]}``
(a bare list is accepted too). ``private_refs.json`` (same shape, outside the repository, may be absent)
holds the user's own references for personal use; they are used only when named with ``--refs``, and
their audio is never copied anywhere.
"""

from __future__ import annotations

import os
import re

from .suites import SuiteError, read_json

BENCH_ROOT = os.environ.get("TTS_BENCH_ROOT", "G:/Gtemp/tts_bench")
REFS_DIR = os.path.join(BENCH_ROOT, "refs")
NAME_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_\-]{0,40}$")


def _entries(data) -> list:
    if isinstance(data, dict):
        data = data.get("refs")
    return data if isinstance(data, list) else []


def load(refs_dir: str | None = None) -> tuple[dict[str, dict], list[str]]:
    """({name: ref}, problems). Each ref: name, wav, text, reading, design, private, seconds, f0Median."""
    d = refs_dir or REFS_DIR
    out: dict[str, dict] = {}
    problems: list[str] = []
    for fname, private in (("refs.json", False), ("private_refs.json", True)):
        p = os.path.join(d, fname)
        if not os.path.isfile(p):
            if not private:
                problems.append(f"{p}: missing")
            continue
        try:
            data = read_json(p, 5_000_000)
        except SuiteError as e:
            problems.append(str(e))
            continue
        for i, r in enumerate(_entries(data)[:500]):
            if not isinstance(r, dict):
                continue
            name, wav, text = r.get("name"), r.get("path"), r.get("text")
            if not isinstance(name, str) or not NAME_RE.match(name):
                problems.append(f"{fname} entry {i}: bad name")
                continue
            if not isinstance(wav, str) or not wav:
                problems.append(f"{fname} {name}: no path")
                continue
            if not os.path.isabs(wav):
                wav = os.path.join(d, wav)
            if not isinstance(text, str) or not text.strip():
                txt = os.path.splitext(wav)[0] + ".txt"
                try:
                    with open(txt, encoding="utf-8-sig") as f:
                        text = f.read(2000).strip()
                except OSError:
                    text = ""
            if not text:
                problems.append(f"{fname} {name}: no transcript")
                continue
            if name in out:
                problems.append(f"{fname} {name}: name used twice (the first one is kept)")
                continue
            out[name] = {"name": name, "wav": os.path.normpath(wav), "text": text[:2000],
                         "reading": r.get("reading") if isinstance(r.get("reading"), str) else "",
                         "design": r.get("design") if isinstance(r.get("design"), str) else "",
                         "seconds": r.get("seconds"), "f0Median": r.get("f0Median"), "private": private}
    return out, problems


def pick(all_refs: dict[str, dict], spec: str) -> tuple[list[dict], list[str]]:
    names = [s.strip() for s in (spec or "").split(",") if s.strip()]
    chosen, missing = [], []
    for n in names:
        r = all_refs.get(n)
        if r is None:
            missing.append(f"reference {n!r} is not in refs.json / private_refs.json")
        elif not os.path.isfile(r["wav"]):
            missing.append(f"reference {n!r}: audio not found: {r['wav']}")
        else:
            chosen.append(r)
    return chosen, missing
