"""Test suites: loading and checking.

A suite is a JSON file ``{"suite", "version", "description", "lines": [...]}``; each line has
``id``, ``category``, ``text`` (what the engine reads), ``reading`` (the expected reading in kana,
as pronounced), ``words`` (``[{"surface", "reading", "alt"?}]``, the words that are the point of the
sentence, in the order they appear), ``note`` and optionally ``instruct`` (a short direction for
engines that take one) and ``readingAlt`` (other complete readings that are also right).

A private suite (outside the repository) can be given by path. Besides the format above, the shape
of the earlier project's ``lines20.json`` is accepted: a list of ``{"id", "gold", "flagged",
"variants": {"raw", ...}}``. Such lines have no hand-written reading; their ``reading`` is left
empty and ``readingSource`` is ``"parser"``: ``evaluate`` then asks the analyser (pyopenjtalk) for
the reading of ``gold`` and marks the scores as parser-based.
"""

from __future__ import annotations

import io
import json
import os
import re

from . import kana

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUITES_DIR = os.path.join(HERE, "suites")
MAX_FILE = 20_000_000
MAX_LINES = 5_000
MAX_TEXT = 2_000
ID_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_\-]{0,63}$")


class SuiteError(ValueError):
    pass


def read_json(path: str, max_bytes: int = MAX_FILE):
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise SuiteError(f"{path}: cannot read ({e.strerror or e})") from None
    if size > max_bytes:
        raise SuiteError(f"{path}: larger than {max_bytes} bytes")
    try:
        with io.open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise SuiteError(f"{path}: not valid UTF-8 JSON ({e})") from None


def suite_names() -> list[str]:
    try:
        return sorted(f[:-5] for f in os.listdir(SUITES_DIR) if f.endswith(".json"))
    except OSError:
        return []


def resolve(name_or_path: str) -> str:
    """A suite name (file in suites/) or a path to a JSON file."""
    if name_or_path.lower().endswith(".json") or os.sep in name_or_path or "/" in name_or_path:
        return name_or_path
    return os.path.join(SUITES_DIR, name_or_path + ".json")


def _str(v, limit: int = MAX_TEXT) -> str:
    return v[:limit] if isinstance(v, str) else ""


def _words(raw) -> list[dict]:
    out = []
    for w in raw[:100] if isinstance(raw, list) else []:
        if not isinstance(w, dict):
            continue
        s, r = _str(w.get("surface"), 100), _str(w.get("reading"), 200)
        if not s:
            continue
        alt = [a[:200] for a in (w.get("alt") or []) if isinstance(a, str) and a][:5] if isinstance(w.get("alt"), list) else []
        out.append({"surface": s, "reading": r, "alt": alt})
    return out


def _private_line(raw: dict, i: int, suite: str) -> dict | None:
    """One line of the lines20.json shape."""
    variants = raw.get("variants") if isinstance(raw.get("variants"), dict) else {}
    text = _str(variants.get("raw")) or _str(raw.get("text")) or _str(raw.get("gold"))
    if not text:
        return None
    lid = _str(raw.get("id"), 64) or f"p{i:03d}"
    return {
        "id": re.sub(r"[^0-9A-Za-z_\-]", "_", lid)[:64], "suite": suite, "category": _str(raw.get("category"), 40) or "private",
        "text": text, "reading": "", "readingAlt": [], "readingSource": "parser", "readingOf": _str(raw.get("gold")) or text,
        "words": [{"surface": f[:100], "reading": "", "alt": []} for f in (raw.get("flagged") or []) if isinstance(f, str) and f][:50]
        if isinstance(raw.get("flagged"), list) else [],
        "note": "", "instruct": "",
    }


def load(name_or_path: str) -> dict:
    """{"suite", "description", "path", "private", "lines": [line...], "problems": [str]}.
    Raises SuiteError when the file cannot be used at all; problems with single lines are listed
    (and those lines dropped), not raised."""
    path = resolve(name_or_path)
    data = read_json(path)
    in_repo = os.path.abspath(path).lower().startswith(os.path.abspath(HERE).lower())
    problems: list[str] = []
    if isinstance(data, list):
        name = os.path.splitext(os.path.basename(path))[0]
        name = re.sub(r"[^0-9A-Za-z_\-]", "_", name)[:40] or "private"
        lines = [l for l in (_private_line(r, i, name) for i, r in enumerate(data[:MAX_LINES]) if isinstance(r, dict)) if l]
        return {"suite": name, "description": "private suite (readings from the parser)", "path": path,
                "private": not in_repo, "lines": _dedupe(lines, problems), "problems": problems}
    if not isinstance(data, dict) or not isinstance(data.get("lines"), list):
        raise SuiteError(f"{path}: a suite is a JSON object with a `lines` list")
    name = _str(data.get("suite"), 40) or os.path.splitext(os.path.basename(path))[0]
    if not ID_RE.match(name):
        raise SuiteError(f"{path}: bad suite name {name!r}")
    lines = []
    for i, raw in enumerate(data["lines"][:MAX_LINES]):
        if not isinstance(raw, dict):
            problems.append(f"line {i}: not an object")
            continue
        if isinstance(raw.get("variants"), dict) and "reading" not in raw:
            l = _private_line(raw, i, name)
            if l:
                lines.append(l)
            continue
        lid, text, reading = _str(raw.get("id"), 80), _str(raw.get("text")), _str(raw.get("reading"))
        if not ID_RE.match(lid):
            problems.append(f"line {i}: bad id {lid!r}")
            continue
        if not text.strip():
            problems.append(f"{lid}: empty text")
            continue
        line = {"id": lid, "suite": name, "category": _str(raw.get("category"), 40) or "other", "text": text,
                "reading": reading, "readingAlt": [r for r in (raw.get("readingAlt") or [])[:5] if isinstance(r, str) and r]
                if isinstance(raw.get("readingAlt"), list) else [],
                "readingSource": "hand" if reading else "parser", "readingOf": text,
                "words": _words(raw.get("words")), "note": _str(raw.get("note"), 400), "instruct": _str(raw.get("instruct"), 200)}
        problems.extend(check_line(line))
        lines.append(line)
    return {"suite": name, "description": _str(data.get("description"), 1000), "path": path,
            "private": not in_repo, "lines": _dedupe(lines, problems), "problems": problems}


def _dedupe(lines: list[dict], problems: list[str]) -> list[dict]:
    seen, out = set(), []
    for l in lines:
        if l["id"] in seen:
            problems.append(f"{l['id']}: duplicate id (dropped)")
            continue
        seen.add(l["id"])
        out.append(l)
    return out


def check_line(line: dict) -> list[str]:
    """Problems with a hand-written reading: characters that are not kana, key words not found."""
    out = []
    if line.get("readingSource") != "hand":
        return out
    for r in [line["reading"]] + list(line.get("readingAlt") or []):
        _, _, bad = kana.phonemes(r)
        if bad:
            out.append(f"{line['id']}: reading has characters that are not kana: {''.join(sorted(set(bad)))[:20]}")
    spans = kana.find_words(line["reading"], [w["reading"] for w in line["words"]])
    for w, sp in zip(line["words"], spans):
        if not w["reading"]:
            out.append(f"{line['id']}: word {w['surface']!r} has no reading")
        elif sp is None:
            out.append(f"{line['id']}: word {w['surface']!r} ({w['reading']}) not found in the reading (words go in order)")
        if w["surface"] not in line["text"]:
            out.append(f"{line['id']}: word {w['surface']!r} is not in the text")
    return out


def load_many(spec: str, private: list[str] | None = None) -> list[dict]:
    """`spec`: comma-separated names or paths, or "all" (every suite in suites/ except smoke)."""
    names = [s.strip() for s in spec.split(",") if s.strip()] if spec else []
    if names == ["all"]:
        names = [n for n in suite_names() if n != "smoke"]
    out = [load(n) for n in names]
    out += [load(p) for p in (private or [])]
    return out
