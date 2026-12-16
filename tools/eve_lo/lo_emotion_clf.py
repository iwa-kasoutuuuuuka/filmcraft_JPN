#!/usr/bin/env python3
"""Scenario -> emotion labels for the synthesized lines of *EVE The Lost One* (杏子, スネーク/見城, 語り).

A hybrid of
  * certain rules: a line of marks only (「……」) is silent → neutral; an inner voice （…） → whisper, with the
    feeling inside as `tone`; a short kana sound word of the narrator → neutral;
  * a text classifier (character 1–3-grams + punctuation/interjection features, multinomial naive Bayes or a
    softmax regression, pure Python) trained on lines labelled by reading them in context: the recorded lines of
    杏子 and 見城 (`labels_recorded.json`) and the synthesized lines an LLM read (`labels_llm.json`);
  * the LLM labels themselves, which win over everything.

    python lo_emotion_clf.py --recorded labels_recorded.json --llm labels_llm.json \
        --adapted E:/filmcraft_JPN/lostone_out/adapted --out labels_synth.json --eval eval.json

`--eval` writes cross-validated accuracies and confusion matrices (the honest numbers for REPORT.md).
Standard library only; inputs treated as hostile (sizes, counts and lengths capped). The taxonomy is in
E:/filmcraft_JPN/lostone_out/emotion/TAXONOMY.md.
"""

from __future__ import annotations

import argparse
import glob
import io
import json
import math
import os
import random
import re
import sys

LABELS = ("neutral", "calm", "happy", "angry", "surprised", "sad", "question", "tense", "sarcastic", "whisper")
TARGET = ("kyoko", "snake", "kenjo", "narrator", None)
SPK = {"kyoko": "KYO", "KYO": "KYO", "snake": "KEN", "kenjo": "KEN", "KEN": "KEN", "narrator": "NAR", None: "NAR"}
MAX_BYTES = 64 * 1024 * 1024
MAX_LINES = 200_000
MAX_TEXT = 2_000
WORD = re.compile(r"[0-9A-Za-zぁ-ゖァ-ヺ一-鿿０-９Ａ-Ｚａ-ｚ]")
INTERJ = re.compile(r"^(えっ|えぇ|ええっ|あっ|あれ|わっ|わーっ|きゃ|ぎゃ|うわ|なっ|なに|まさか|おや|ん[？?]|うっ|くっ|ちぇ|ふぅ|はぁ|ほっ|ははは|あはは)")
LAUGH = re.compile(r"(あはは|ははは|うふふ|ふふ|えへ|へへ)")
SHOUT = re.compile(r"(バカ|ばか|うるさい|ふざけ|黙れ|クソ|くそ|なんてことを|なにがおかしい)")


def is_silent(text: str) -> bool:
    return not WORD.search(text or "")


def strip_tag(text: str) -> str:
    t = (text or "").strip()
    return t[len("[inner]"):].strip() if t.startswith("[inner]") else t


def is_inner(text: str) -> bool:
    t = strip_tag(text)
    return (text or "").strip().startswith("[inner]") or (len(t) >= 2 and t[0] == "（" and t[-1] == "）")


def inner_text(text: str) -> str:
    t = strip_tag(text)
    return t[1:-1] if len(t) >= 2 and t[0] == "（" and t[-1] == "）" else t


def norm(text: str) -> str:
    t = (text or "")[:MAX_TEXT]
    t = t.replace("!", "！").replace("?", "？").replace("‥", "…").replace("・・・", "…")
    return re.sub(r"\s+", "", t)


def features(text: str, speaker) -> list[str]:
    t = norm(text)
    f = [f"S={SPK.get(speaker, 'NAR')}"]
    padded = f"^{t}$"
    for n in (1, 2, 3):
        for i in range(max(0, len(padded) - n + 1)):
            f.append(padded[i:i + n])
    excl, ques = t.count("！"), t.count("？")
    f += [f"E{min(excl, 3)}", f"Q{min(ques, 3)}"]
    if "！？" in t or "？！" in t:
        f.append("EQ")
    if t.endswith("？") or t.endswith("？」"):
        f.append("ENDQ")
    if t.endswith("！"):
        f.append("ENDE")
    if re.search(r"…{2,}$|…$", t):
        f.append("ENDDOTS")
    if t.startswith("…") or t.startswith("―"):
        f.append("STARTDOTS")
    if INTERJ.search(t):
        f.append("INTERJ")
    if LAUGH.search(t):
        f.append("LAUGH")
    if SHOUT.search(t):
        f.append("SHOUT")
    if re.search(r"[ーぉぅぃ～]{2,}", t):
        f.append("LONG")
    words = len(WORD.findall(t))
    f.append("L" + ("1" if words <= 4 else "2" if words <= 10 else "3" if words <= 25 else "4"))
    return f


def certain_rule(text: str, speaker) -> dict | None:
    """Labels that need no judgement."""
    if is_silent(text):
        return {"label": "neutral", "intensity": 1, "confidence": 1.0, "silent": True}
    if is_inner(text):
        return {"label": "whisper", "intensity": 2 if re.search(r"！|！？|？！", text) else 1, "confidence": 0.9}
    t = norm(text)
    if speaker in ("narrator", None) and len(t) <= 10 and re.fullmatch(r"[ぁ-ゖァ-ヺー～…。、！？っッ「」『』]+", t):
        return {"label": "neutral", "intensity": 1, "confidence": 0.9, "sfx": True}
    return None


def mark_label(text: str) -> str:
    """The punctuation-only labeller of tools/eve_burst/emotion_labels.py, mapped to this taxonomy (baseline)."""
    t = norm(text)
    if is_inner(text):
        return "whisper"
    excl, ques = t.count("！"), t.count("？")
    if LAUGH.search(t) and excl == 0:
        return "happy"
    if excl and ques and ("！？" in t or "？！" in t):
        return "surprised"
    if excl >= 2 or (excl and SHOUT.search(t)):
        return "angry"
    if excl:
        return "surprised" if len(WORD.findall(t)) <= 6 else "angry"
    if ques:
        return "question"
    if re.search(r"…{2,}", t):
        return "calm"
    return "neutral"


def intensity_of(text: str, label: str) -> int:
    t = norm(text)
    if label in ("neutral", "calm", "question", "whisper") and not re.search(r"！", t):
        return 1
    if re.search(r"！{2,}|！？|？！|[ーぉぅぃ～]{3,}", t) or (label in ("surprised", "tense") and re.match(r"^(きゃ|ぎゃ|わーっ|うわ)", t)):
        return 3
    if "！" in t or label in ("angry", "surprised", "tense", "sarcastic"):
        return 2
    return 1


class NB:
    def __init__(self, alpha: float = 0.3):
        self.alpha = alpha

    def fit(self, X: list[list[str]], y: list[str]):
        self.classes = sorted(set(y))
        self.prior, self.counts, self.total = {}, {c: {} for c in self.classes}, {c: 0 for c in self.classes}
        vocab = set()
        for f, c in zip(X, y):
            self.prior[c] = self.prior.get(c, 0) + 1
            d = self.counts[c]
            for t in f:
                d[t] = d.get(t, 0) + 1
                vocab.add(t)
            self.total[c] += len(f)
        self.V = max(1, len(vocab))
        n = max(1, len(y))
        self.logprior = {c: math.log(self.prior[c] / n) for c in self.classes}
        return self

    def proba(self, f: list[str]) -> dict[str, float]:
        s = {}
        for c in self.classes:
            d, den = self.counts[c], self.total[c] + self.alpha * self.V
            s[c] = self.logprior[c] + sum(math.log((d.get(t, 0) + self.alpha) / den) for t in f)
        return softmax(s)


class LR:
    """Multinomial logistic regression, sparse binary features, SGD with L2."""

    def __init__(self, epochs: int = 15, lr: float = 0.2, l2: float = 1e-4, seed: int = 7):
        self.epochs, self.lr, self.l2, self.seed = epochs, lr, l2, seed

    def fit(self, X, y):
        self.classes = sorted(set(y))
        self.w = {c: {} for c in self.classes}
        self.b = {c: 0.0 for c in self.classes}
        idx = list(range(len(y)))
        rnd = random.Random(self.seed)
        for ep in range(self.epochs):
            rnd.shuffle(idx)
            eta = self.lr / (1 + ep * 0.3)
            for i in idx:
                f = set(X[i])
                p = self._p(f)
                for c in self.classes:
                    g = p[c] - (1.0 if y[i] == c else 0.0)
                    if abs(g) < 1e-4:
                        continue
                    wc = self.w[c]
                    for t in f:
                        wc[t] = wc.get(t, 0.0) * (1 - eta * self.l2) - eta * g
                    self.b[c] -= eta * g
        return self

    def _p(self, f):
        return softmax({c: self.b[c] + sum(self.w[c].get(t, 0.0) for t in f) for c in self.classes})

    def proba(self, f):
        return self._p(set(f))


def softmax(s: dict[str, float]) -> dict[str, float]:
    if not s:
        return {}
    m = max(s.values())
    e = {c: math.exp(v - m) for c, v in s.items()}
    z = sum(e.values()) or 1.0
    return {c: v / z for c, v in e.items()}


def make(kind: str):
    return NB() if kind == "nb" else LR()


def top(p: dict[str, float]) -> tuple[str, float]:
    if not p:
        return "neutral", 0.0
    c = max(p, key=p.get)
    return c, p[c]


def confusion(pairs) -> dict:
    m = {a: {b: 0 for b in LABELS} for a in LABELS}
    for gold, pred in pairs:
        if gold in m and pred in m[gold]:
            m[gold][pred] += 1
    return m


def accuracy(pairs) -> float:
    pairs = list(pairs)
    return round(sum(1 for g, p in pairs if g == p) / len(pairs), 3) if pairs else 0.0


def cross_validate(ex: list[dict], kind: str, k: int = 5, extra: list[dict] | None = None, seed: int = 11) -> list[tuple]:
    """(gold, pred, conf, intensity_gold, intensity_pred) for every example in `ex`, k folds; `extra` always in training."""
    order = list(range(len(ex)))
    random.Random(seed).shuffle(order)
    out = []
    for fold in range(k):
        test = [ex[i] for j, i in enumerate(order) if j % k == fold]
        train = [ex[i] for j, i in enumerate(order) if j % k != fold] + list(extra or [])
        if not test or not train:
            continue
        m = make(kind).fit([e["f"] for e in train], [e["label"] for e in train])
        for e in test:
            lab, conf = top(m.proba(e["f"]))
            out.append((e["label"], lab, conf, e.get("intensity", 1), intensity_of(e["text"], lab)))
    return out


def load_json(path: str):
    if not os.path.isfile(path) or os.path.getsize(path) > MAX_BYTES:
        raise ValueError(f"{path}: missing or too large")
    with io.open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def examples(recorded: dict, llm: dict) -> tuple[list[dict], list[dict]]:
    """Training examples for the classifier (not silent, not inner voice): (recorded, llm)."""
    def conv(d, spk_key):
        out = []
        for k, v in list((d or {}).items())[:MAX_LINES]:
            if not isinstance(v, dict) or v.get("label") not in LABELS or not isinstance(v.get("text"), str):
                continue
            t = v["text"]
            if is_silent(t) or is_inner(t) or v.get("silent"):
                continue
            spk = v.get(spk_key)
            inten = v.get("intensity") if isinstance(v.get("intensity"), int) else 1
            out.append({"id": k, "text": t, "speaker": spk, "label": v["label"], "intensity": inten, "f": features(t, spk)})
        return out
    return conv(recorded, "speaker"), conv(llm, "speaker")


def synth_lines(adapted_dir: str) -> list[tuple[int, dict]]:
    out = []
    for path in sorted(glob.glob(os.path.join(adapted_dir, "lostone.ep*.fcscript.json")))[:200]:
        m = re.search(r"ep(\d+)", os.path.basename(path))
        try:
            d = load_json(path)
        except (OSError, ValueError):
            continue
        for sc in d.get("scenes") if isinstance(d, dict) and isinstance(d.get("scenes"), list) else []:
            for l in sc.get("lines") if isinstance(sc, dict) and isinstance(sc.get("lines"), list) else []:
                if not isinstance(l, dict) or l.get("kind") == "direction" or l.get("voiceFile"):
                    continue
                if not isinstance(l.get("text"), str) or not isinstance(l.get("id"), str) or l.get("speaker") not in TARGET:
                    continue
                out.append((int(m.group(1)) if m else 0, l))
                if len(out) >= MAX_LINES:
                    return out
    return out


def label_all(lines, llm: dict, model, threshold: float) -> dict:
    res = {}
    for ep, l in lines:
        t, spk, lid = l["text"][:MAX_TEXT], l.get("speaker"), l["id"]
        g = llm.get(lid) if isinstance(llm.get(lid), dict) else None
        if g and g.get("label") in LABELS:
            e = {"label": g["label"], "intensity": int(g.get("intensity", 1)), "source": "llm",
                 "confidence": float(g.get("confidence", 0.7))}
            for k in ("tone", "silent", "note"):
                if g.get(k):
                    e[k] = g[k]
        else:
            r = certain_rule(t, spk)
            if r:
                e = dict(r, source="rule")
                if r["label"] == "whisper":
                    tone, conf = top(model.proba(features(inner_text(t), spk)))
                    if tone not in ("neutral", "whisper"):
                        e["tone"] = tone
            else:
                lab, conf = top(model.proba(features(t, spk)))
                e = {"label": lab, "intensity": intensity_of(t, lab), "source": "clf", "confidence": round(conf, 3)}
                if conf < threshold:
                    e["unsure"] = True
        e["episode"], e["speaker"] = ep, spk
        res[lid] = e
    return res


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--recorded", required=True)
    ap.add_argument("--llm", required=True)
    ap.add_argument("--adapted", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--eval", help="JSON with cross-validated accuracies and confusion matrices")
    ap.add_argument("--model", choices=("nb", "lr"), default="lr")
    ap.add_argument("--threshold", type=float, default=0.5, help="clf confidence under this is marked unsure")
    a = ap.parse_args(argv)
    try:
        rec = load_json(a.recorded).get("lines", {})
        llm = load_json(a.llm).get("lines", {})
    except (OSError, ValueError, AttributeError) as e:
        print(f"cannot read input: {e}", file=sys.stderr)
        return 2
    ex_rec, ex_llm = examples(rec, llm)
    ev = {"n_recorded": len(ex_rec), "n_llm": len(ex_llm)}
    if a.eval:
        for kind in ("nb", "lr"):
            cv_rec = cross_validate(ex_rec, kind)
            cv_all = cross_validate(ex_llm, kind, extra=ex_rec)
            m = make(kind).fit([e["f"] for e in ex_rec], [e["label"] for e in ex_rec])
            ood = [(e["label"], top(m.proba(e["f"]))[0]) for e in ex_llm]
            ev[kind] = {"cv_recorded_acc": accuracy((g, p) for g, p, *_ in cv_rec),
                        "cv_llm_with_recorded_acc": accuracy((g, p) for g, p, *_ in cv_all),
                        "recorded_to_llm_acc": accuracy(ood),
                        "intensity_exact_cv_llm": accuracy((ig, ip) for g, p, c, ig, ip in cv_all if g == p),
                        "confusion_cv_llm": confusion((g, p) for g, p, *_ in cv_all)}
            hi = [(g, p) for g, p, c, *_ in cv_all if c >= a.threshold]
            ev[kind]["cv_llm_confident_share"] = round(len(hi) / max(1, len(cv_all)), 3)
            ev[kind]["cv_llm_confident_acc"] = accuracy(hi)
        ev["marks_baseline_llm_acc"] = accuracy((e["label"], mark_label(e["text"])) for e in ex_llm)
        ev["marks_baseline_recorded_acc"] = accuracy((e["label"], mark_label(e["text"])) for e in ex_rec)
        ev["majority_llm_acc"] = accuracy((e["label"], "neutral") for e in ex_llm)
    model = make(a.model).fit([e["f"] for e in ex_rec + ex_llm], [e["label"] for e in ex_rec + ex_llm])
    lines = synth_lines(a.adapted)
    res = label_all(lines, llm, model, a.threshold)
    with io.open(a.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"_note": f"lo_emotion_clf.py ({a.model}); source llm = read in context, rule = certain rule, clf = classifier",
                   "lines": res}, f, ensure_ascii=False, indent=1)
    if a.eval:
        with io.open(a.eval, "w", encoding="utf-8", newline="\n") as f:
            json.dump(ev, f, ensure_ascii=False, indent=1)
    src = {}
    for v in res.values():
        src[v["source"]] = src.get(v["source"], 0) + 1
    print(json.dumps({"lines": len(res), "sources": src, "unsure": sum(1 for v in res.values() if v.get("unsure"))}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
