"""Engine descriptors (``engines/<engine>.json``, format in CONTRACT.md) and the modes an engine runs in.

A mode is one condition of comparison. Never compare a preset voice with a clone as if they were the
same condition: every clip carries its mode, and the report groups by it.

* ``clone:<ref>``           the engine clones reference voice <ref> (refAudio + refText)
* ``preset:<speaker>``      a preset voice of the engine
* ``instruct:<speaker>``    a preset voice with the line's `instruct` label (lines without one are skipped)
* ``cloneinstruct:<ref>``   a clone with the line's `instruct` label (engines that do both)
* ``design:<ref>``          a voice made up from the text description of <ref> (refs.json "design")
* ``default``               the engine's default Japanese voice (no clone, no preset list)
"""

from __future__ import annotations

import glob
import hashlib
import os
import re

from .suites import HERE, SuiteError, read_json

ENGINES_DIR = os.path.join(HERE, "engines")
NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9_\-]|\.(?!\.)){0,40}$")
MODE_KINDS = ("clone", "preset", "instruct", "cloneinstruct", "design", "default")


class DescriptorError(ValueError):
    pass


def _norm_path(p: str) -> str:
    return os.path.normpath(p) if isinstance(p, str) and p else ""


def check(d, path: str = "<descriptor>") -> dict:
    """A validated copy of a descriptor; raises DescriptorError with every problem found."""
    if not isinstance(d, dict):
        raise DescriptorError(f"{path}: a descriptor is a JSON object")
    errs = []
    name = d.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        errs.append("`name` must be lower-case letters, digits, . - or _")
    for k in ("python", "script"):
        if not isinstance(d.get(k), str) or not d.get(k):
            errs.append(f"`{k}` is required (a path)")
    if d.get("cwd") is not None and not isinstance(d.get("cwd"), str):
        errs.append("`cwd` must be a path")
    env = d.get("env", {})
    if env is None:
        env = {}
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        errs.append("`env` must map names to strings")
    caps = d.get("capabilities", {})
    if caps is None:
        caps = {}
    if not isinstance(caps, dict):
        errs.append("`capabilities` must be an object")
        caps = {}
    presets = caps.get("presets", [])
    if presets is None:
        presets = []
    if not isinstance(presets, list) or not all(isinstance(p, str) and p for p in presets):
        errs.append("`capabilities.presets` must be a list of names")
        presets = []
    args = d.get("args", [])
    if args is None:
        args = []
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        errs.append("`args` must be a list of strings")
    if errs:
        raise DescriptorError(f"{path}: " + "; ".join(errs))
    sr = d.get("sampleRate")
    return {
        "name": name, "title": d.get("title") if isinstance(d.get("title"), str) else name,
        "python": _norm_path(d["python"]), "script": _norm_path(d["script"]),
        "cwd": _norm_path(d.get("cwd") or "") or None, "env": dict(env), "args": list(args),
        "capabilities": {
            "clone": bool(caps.get("clone")), "presets": list(presets)[:50], "design": bool(caps.get("design")),
            "instruct": bool(caps.get("instruct")), "cloneInstruct": bool(caps.get("cloneInstruct")),
            "accentControl": bool(caps.get("accentControl")),
            "frontEnd": caps.get("frontEnd") if isinstance(caps.get("frontEnd"), str) else "",
            "languages": [x for x in caps.get("languages", []) if isinstance(x, str)] if isinstance(caps.get("languages"), list) else [],
        },
        "sampleRate": sr if isinstance(sr, int) and 0 < sr < 1_000_000 else None,
        "timeoutSeconds": d.get("timeoutSeconds") if isinstance(d.get("timeoutSeconds"), (int, float)) and 0 < d["timeoutSeconds"] < 86400 else None,
        "source": d.get("source") if isinstance(d.get("source"), dict) else {},
        "licence": d.get("licence") if isinstance(d.get("licence"), dict) else {},
        "measured": d.get("measured") if isinstance(d.get("measured"), dict) else {},
        "notes": d.get("notes") if isinstance(d.get("notes"), str) else "",
        "restrictions": d.get("restrictions") if isinstance(d.get("restrictions"), dict) else {},
        # CONTRACT.md: the GPU lock is for GPU jobs; a descriptor saying limits.gpu "none ..." runs without it
        "cpuOnly": isinstance(d.get("limits"), dict) and isinstance(d["limits"].get("gpu"), str)
        and d["limits"]["gpu"].strip().lower().startswith("none"),
        "path": path,
    }


def load_all(directory: str | None = None) -> tuple[list[dict], list[str]]:
    """(valid descriptors, problems). A bad descriptor is reported and left out."""
    out, problems = [], []
    seen = set()
    for p in sorted(glob.glob(os.path.join(directory or ENGINES_DIR, "*.json"))):
        try:
            raw = read_json(p, 1_000_000)
            if isinstance(raw, dict) and "script" not in raw and "python" not in raw:
                problems.append(f"{p}: not a descriptor (no python/script), ignored")
                continue
            d = check(raw, p)
        except (SuiteError, DescriptorError) as e:
            problems.append(str(e))
            continue
        if d["name"] in seen:
            problems.append(f"{p}: engine name {d['name']!r} used twice (left out)")
            continue
        seen.add(d["name"])
        out.append(d)
    return out, problems


def missing_files(d: dict) -> list[str]:
    out = []
    for k in ("python", "script"):
        if not os.path.isfile(d[k]):
            out.append(f"{k} not found: {d[k]}")
    if d.get("cwd") and not os.path.isdir(d["cwd"]):
        out.append(f"cwd not found: {d['cwd']}")
    return out


def modes_for(d: dict, refs: list[dict], want: set[str] | None = None, presets: str = "first") -> list[dict]:
    """The modes an engine runs in: [{"mode", "kind", "ref"?, "speaker"?}].

    `refs`: the chosen reference voices (dicts with name, wav, text, design?). `want`: mode kinds to
    keep (None = all the engine supports). `presets`: "first", "all" or comma-separated names."""
    caps = d["capabilities"]
    keep = (lambda k: True) if not want else (lambda k: k in want)
    out = []
    if caps["clone"]:
        for r in refs:
            if keep("clone"):
                out.append({"mode": f"clone:{r['name']}", "kind": "clone", "ref": r["name"]})
            if caps["cloneInstruct"] and keep("cloneinstruct"):
                out.append({"mode": f"cloneinstruct:{r['name']}", "kind": "cloneinstruct", "ref": r["name"]})
    names = preset_names(caps["presets"])
    if presets == "all":
        chosen = names
    elif presets == "first":
        chosen = names[:1]
    else:
        # named on the command line: passed to the wrapper as given (an engine may accept more
        # names than its descriptor lists, e.g. VOICEVOX "male")
        chosen = [p.strip() for p in presets.split(",") if p.strip()] if caps["presets"] or caps["instruct"] else []
    for sp in chosen:
        if keep("preset"):
            out.append({"mode": f"preset:{sp}", "kind": "preset", "speaker": sp})
        if caps["instruct"] and keep("instruct"):
            out.append({"mode": f"instruct:{sp}", "kind": "instruct", "speaker": sp})
    if caps["design"] and keep("design"):
        for r in refs:
            if r.get("design"):
                out.append({"mode": f"design:{r['name']}", "kind": "design", "ref": r["name"]})
    if not caps["clone"] and not names and keep("default"):
        out.append({"mode": "default", "kind": "default"})
        # a design engine reads `instruct` as the voice description: an instruct mode would change the voice per line
        if caps["instruct"] and not caps["design"] and keep("instruct"):
            out.append({"mode": "instruct:default", "kind": "instruct", "speaker": ""})
    return out


def preset_names(raw: list[str]) -> list[str]:
    """Speaker names from a descriptor's preset list. Descriptors sometimes annotate entries
    ("四国めたん/ノーマル (female default, id 2)") or add a note ("44 characters ..."): the
    annotation after " (" is cut, and entries with a comma, a colon or "see" are notes, not names
    (names may contain spaces: VOICEPEAK "Japanese Female 1")."""
    out = []
    for p in raw:
        name = re.split(r"\s+[(（]", p.strip(), maxsplit=1)[0].strip()
        if name and not re.search(r"[,，:：]|\bsee\b", name) and name not in out:
            out.append(name)
    return out


def mode_slug(mode: str) -> str:
    """A file-name-safe form of a mode, unique per mode (a hash is added when characters were replaced)."""
    first = mode.replace(":", "-", 1)
    slug = re.sub(r"[^0-9A-Za-z_\-぀-ヿ一-鿿]", "-", first)[:40]
    if slug != first:
        slug += "-" + hashlib.sha1(mode.encode("utf-8")).hexdigest()[:6]
    return slug
