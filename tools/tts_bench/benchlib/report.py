"""report.md and the rank tables, from scores."""

from __future__ import annotations

import math

from . import score as _score

CAVEAT = (
    "**読み方の注意（必ず読むこと）**\n\n"
    "- 誤読は、2つの認識器（kotoba-whisper v2.0 と HuBERT 音素認識 CTC）が**どちらも**期待の読みと食い違った要点の語だけを数えています。"
    "それでも、人の声優の録音を同じ方法で測ると**約1割の行が誤って「誤読」と判定されます**（雑音の床）。"
    "1割前後の差はエンジンの差とは言えません。判定された行は必ず耳で確かめてください。\n"
    "- PER（音素誤り率）は認識器の誤りも含みます。笑い・ため息・ささやき・叫びの行では認識器が当てにならず、PER が高く出ます。\n"
    "- 自然さは自動では測れません（辞書のアクセントとの一致率は、声優より合成のほうが高かった）。"
    "声の高さの幅（半音）は「棒読み」の目安です（録音 15.5、Qwen3-TTS 12〜13 は自然、8.8 は棒読みと聞こえた）。\n"
    "- 条件の違うもの（クローンとプリセット、参照音声の違い）は同じ表に並んでいても同じ条件ではありません。条件ごとに比べてください。\n"
)


def _f(x, nd=2, pct=False):
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return "–"
    return f"{x * 100:.1f} %" if pct else f"{x:.{nd}f}"


def condition(clip: dict) -> str:
    kind = clip.get("kind") or ""
    return clip.get("mode") or kind if kind in ("clone", "cloneinstruct", "design") else kind


def group_rows(clips: list[dict], keyf) -> dict:
    out: dict = {}
    for c in clips:
        out.setdefault(keyf(c), []).append(c)
    return out


def _row(name: str, s: dict) -> str:
    return (f"| {name} | {s['ok']}/{s['clips']} | {s['failed']} / {s['silent']} | {s['misreadWords']}/{s['wordsChecked']} ({_f(s['misreadWordRate'], pct=True)}) | "
            f"{s['misreadClips']} | {_f(s['perCtc'], 3)} / {_f(s['perWhisper'], 3)} | {_f(s['rangeSemitones'], 1)} | {_f(s['f0Median'], 0)} | "
            f"{_f(s['rmsDb'], 1)} | {_f(s['moraePerSec'], 1)} | {_f(s['secondsPerChar'], 3)} | {_f(s['rtf'], 2)} | {s['skippedTail']}/{s['tailChecked']} | {s['unstableLines']} |")


HEAD = ("| エンジン / モード | 成功 | 失敗/無音 | 誤読語 | 誤読行 | PER ctc / whisper | 幅(半音) | F0 中央(Hz) | 音量(dBFS) | モーラ/秒 | 秒/字 | RTF | 末尾読み飛ばし | シードで揺れた行 |\n"
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")


AUDIO_HEAD = ("| エンジン / モード | サンプルレート | 長さ(秒, 中央) | 頭の無音(秒) | 末尾の無音(秒) | ラウドネス(LUFS) | 発話の音量(dBFS) | ピーク最大(dBFS) | 張り付き(本 / サンプル) | 写しでピーク制限 |\n"
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")


def _audio_row(name: str, s: dict) -> str:
    rates = ", ".join(f"{r // 1000}k" if r % 1000 == 0 else str(r) for r in s.get("sampleRates") or []) or "–"
    return (f"| {name} | {rates} | {_f(s.get('seconds'), 2)} | {_f(s.get('leadSilence'), 2)} | {_f(s.get('tailSilence'), 2)} | {_f(s.get('lufs'), 1)} | "
            f"{_f(s.get('rmsDb'), 1)} | {_f(s.get('peakMaxDb'), 1)} | {s.get('clippedClips', 0)} / {s.get('clippedSamples', 0)} | {s.get('normLimited', 0)} |")


def ranks(clips: list[dict]) -> list[dict]:
    """Per condition, engine/mode rows sorted by misread word rate, then PER."""
    out = []
    for cond, rows in sorted(group_rows(clips, condition).items()):
        table = []
        for (eng, mode), rr in group_rows(rows, lambda c: (c["engine"], c["mode"])).items():
            s = _score.summarize(rr)
            table.append({"engine": eng, "mode": mode, **s})
        def num(x):
            return x if isinstance(x, (int, float)) else 9.0
        table.sort(key=lambda r: (num(r["misreadWordRate"]), num(r["perCtc"]) + num(r["perWhisper"])))
        out.append({"title": f"条件: {cond}", "condition": cond, "rows": table})
    return out


def build(run: str, manifest: dict, clips: list[dict], suites_info: list[dict], problems: list[str]) -> str:
    """clips: scored clip dicts with engine, mode, kind, suite, category, line, seed."""
    md = [f"# TTS ベンチ結果: {run}", "", CAVEAT, ""]
    md += ["## エンジン", "", "| エンジン | 名前 | モード | 読み込み(秒) | VRAM(GB) | 合成時間計(秒) | 問題 |", "|---|---|---|---:|---:|---:|---|"]
    for name, e in sorted((manifest.get("engines") or {}).items()):
        sess = e.get("sessions") or []
        loads = [s.get("loadSeconds") for s in sess if isinstance(s.get("loadSeconds"), (int, float))]
        vram = [s.get("vramGb") for s in sess if isinstance(s.get("vramGb"), (int, float))]
        errs = sorted({str(s.get("error")) for s in sess if s.get("error")} | ({str(e.get("skipped"))} if e.get("skipped") else set()))
        modes = ", ".join(e.get("modes") or [])
        el = sum(c.get("elapsed") or 0 for c in clips if c.get("engine") == name and isinstance(c.get("elapsed"), (int, float)))
        md.append(f"| {name} | {e.get('title') or ''} | {modes} | {_f(max(loads) if loads else None, 1)} | {_f(max(vram) if vram else None, 2)} | {el:.1f} | {'; '.join(errs)[:300]} |")
    md.append("")
    md.append("読み込みはシードごとの最大値、VRAM は実行中の最大使用量から開始前を引いた値（他の処理が GPU を使っていると不正確）。")
    md.append("")
    restricted = {n: e.get("restrictions") for n, e in (manifest.get("engines") or {}).items() if isinstance(e.get("restrictions"), dict)
                  and any(e["restrictions"].get(k) for k in ("noReference", "noTarget", "noExport"))}
    if restricted:
        md += ["## 利用規約による制限", "",
               "次のエンジンの出力は、ほかの TTS の参照音声・学習・調整の目標・採点の正解に使いません（ベンチが参照音声として指定されたら断る）。"
               "音声ファイルは外に出しません（`export` は除外する）。素材として配らない、製品を持たない人に渡さないこと。", ""]
        for n, r in sorted(restricted.items()):
            md.append(f"- **{n}**: {r.get('reason') or ''}")
        md.append("")
    for si in suites_info:
        name = si["suite"]
        rows = [c for c in clips if c.get("suite") == name]
        if not rows:
            continue
        md += [f"## 組: {name}" + ("（非公開。文面は載せない）" if si.get("private") else ""), ""]
        if si.get("readingSource") == "parser":
            md.append("この組の期待の読みは人が書いたものではなく、解析器（pyopenjtalk）の読みです。誤読の数は参考程度に。")
            md.append("")
        md.append(HEAD)
        for (eng, mode), rr in sorted(group_rows(rows, lambda c: (c["engine"], c["mode"])).items()):
            md.append(_row(f"{eng} / {mode}", _score.summarize(rr)))
        md.append("")
        md += ["### 元の音声の性質（聞き比べのページは音量をそろえた写しを再生する。採点は元の音声）", "",
               AUDIO_HEAD]
        for (eng, mode), rr in sorted(group_rows(rows, lambda c: (c["engine"], c["mode"])).items()):
            md.append(_audio_row(f"{eng} / {mode}", _score.summarize(rr)))
        md.append("")
        cats = sorted({c.get("category") or "" for c in rows})
        if len(cats) > 1:
            md += [f"### 分類別（誤読語 / 確認した語、PER ctc/whisper の平均）", ""]
            keys = sorted({(c["engine"], c["mode"]) for c in rows})
            md.append("| 分類 | " + " | ".join(f"{e} / {m}" for e, m in keys) + " |")
            md.append("|---|" + "---:|" * len(keys))
            for cat in cats:
                cells = []
                for k in keys:
                    s = _score.summarize([c for c in rows if c.get("category") == cat and (c["engine"], c["mode"]) == k])
                    cells.append(f"{s['misreadWords']}/{s['wordsChecked']}, {_f(s['perCtc'], 2)}/{_f(s['perWhisper'], 2)}" if s["clips"] else "–")
                md.append(f"| {cat} | " + " | ".join(cells) + " |")
            md.append("")
        if not si.get("private"):
            flagged = [c for c in rows if c.get("misreadWords")]
            if flagged:
                md += ["### 誤読と判定された語（耳で確かめる候補）", "", "| エンジン / モード | 行 | シード | 語（期待の読み） | whisper が聞いた文 |", "|---|---|---:|---|---|"]
                for c in sorted(flagged, key=lambda c: (c["engine"], c["mode"], c["line"], c.get("seed") or 0))[:300]:
                    words = "、".join(f"{w['surface']}（{w['reading']}）" for w in c["misreadWords"])
                    md.append(f"| {c['engine']} / {c['mode']} | {c['line']} | {c.get('seed')} | {words} | {(c.get('whisper') or '').replace('|', '｜')[:120]} |")
                md.append("")
        bad = [c for c in rows if c.get("status") not in ("ok",)]
        if bad:
            md += ["### 失敗・無音・未解析", ""]
            for c in bad[:200]:
                md.append(f"- {c['engine']} / {c['mode']} / {c['line']} / s{c.get('seed')}: {c.get('status')} {c.get('error') or ''}"[:300])
            md.append("")
    md += ["## 条件ごとの順位（自動の数値だけ。耳での判断が優先）", ""]
    for g in ranks(clips):
        md += [f"### {g['title']}", "", "| 順位 | エンジン / モード | 誤読語率 | PER ctc / whisper | 幅(半音) | モーラ/秒 |", "|---:|---|---:|---:|---:|---:|"]
        for i, r in enumerate(g["rows"], 1):
            md.append(f"| {i} | {r['engine']} / {r['mode']} | {_f(r['misreadWordRate'], pct=True)} | {_f(r['perCtc'], 3)} / {_f(r['perWhisper'], 3)} | {_f(r['rangeSemitones'], 1)} | {_f(r['moraePerSec'], 1)} |")
        md.append("")
    md += ["## 用語", "",
           "- **誤読語**: 要点の語のうち、両方の認識器が期待の読みと食い違った語の数 / 確認できた語の数。",
           "- **PER**: 音素誤り率（期待の音素列と聞こえた音素列の編集距離 ÷ 期待の長さ）。ctc は音素認識、whisper は書き起こしを pyopenjtalk で音素にしたもの。",
           "- **幅(半音)**: 有声区間の F0 の 5〜95 パーセンタイルの幅（12·log2(p95/p5)）。",
           "- **モーラ/秒**: 期待の読みのモーラ数 ÷ 発話区間の秒数（頭と末尾の無音を除く。文中の間は含む）。普通の話速は 7〜8 程度。音声が長いのが末尾の無音のせいか話す速さのせいかは、この値と「末尾の無音」で区別できる。",
           "- **ラウドネス**: ITU-R BS.1770 の積分ラウドネス（K 特性、ゲートあり）。聞き比べ用の写しは -23 LUFS にそろえ、サンプルのピークが -1 dBFS を超えるときはそこで止める（「写しでピーク制限」の本数。その写しは目標より小さい）。",
           "- **張り付き**: 16 ビットの最大値（±32767）に達したサンプルのある音声の本数 / サンプル数。音割れの疑い。",
           "- **サンプルレート**: 元の音声のもの。写しも同じレートのまま。",
           "- **秒/字**: 音声の長さ ÷ 本文の字数（記号を除く）。",
           "- **RTF**: 合成にかかった時間 ÷ 音声の長さ（1 未満なら実時間より速い）。ラッパーが elapsed を返さないときは行の間隔で近似。",
           "- **末尾読み飛ばし**: 長文で、最後の 2 割の音素の半分以上を両方の認識器が聞き取れなかった。",
           "- **シードで揺れた行**: シードによって誤読の有無が変わった行の数。", ""]
    if problems:
        md += ["## 実行中の注意", ""] + [f"- {p}" for p in problems[:200]] + [""]
    return "\n".join(md)
