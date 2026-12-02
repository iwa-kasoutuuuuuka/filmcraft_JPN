"""Static pages beside the audio: ``index.html`` (listening, marking) and ``compare.html`` (ranks, blind A/B).

Both are single files that work from the file system (no server, no network): the data is embedded
as JSON, audio is referenced by relative path, marks are kept in the browser (localStorage) and can
be exported to / imported from a JSON file. Every string from the data is inserted with textContent,
never as HTML.
"""

from __future__ import annotations

import io
import json
import os

STYLE = """
:root{--bg:#fafaf8;--fg:#1d1d1f;--mut:#666;--line:#ddd;--card:#fff;--bad:#c62828;--good:#2e7d32;--warn:#b26a00;--acc:#1f5fbf}
@media (prefers-color-scheme:dark){:root{--bg:#161618;--fg:#e8e8ea;--mut:#9a9aa0;--line:#333;--card:#1f1f22;--bad:#ef6b6b;--good:#6fcf75;--warn:#e0a040;--acc:#7aa7ff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,"Segoe UI","Yu Gothic UI","Meiryo",sans-serif}
header{position:sticky;top:0;z-index:2;background:var(--bg);border-bottom:1px solid var(--line);padding:8px 16px;display:flex;flex-wrap:wrap;gap:8px;align-items:center}
header h1{font-size:16px;margin:0 12px 0 0}select,button,input[type=text]{font:inherit;padding:3px 6px;border:1px solid var(--line);border-radius:4px;background:var(--card);color:var(--fg)}
button{cursor:pointer}button.on{border-color:var(--acc);outline:1px solid var(--acc)}main{padding:12px 16px;max-width:1500px}
.line{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:10px 12px;margin:0 0 14px}
.line h2{font-size:15px;margin:0 0 2px}.mut{color:var(--mut)}.small{font-size:12px}.rd{font-size:12px;color:var(--mut)}
table{border-collapse:collapse;width:100%}td,th{border-top:1px solid var(--line);padding:4px 6px;vertical-align:top;text-align:left}
th{font-weight:600;font-size:12px;color:var(--mut)}td.num{white-space:nowrap;font-variant-numeric:tabular-nums}
.flag{color:var(--bad);font-weight:600}.ok{color:var(--good)}.warn{color:var(--warn)}audio{height:30px;width:260px;max-width:100%}
.heard{font-size:12px;max-width:420px;word-break:break-all}.mark button{padding:1px 6px;margin-right:2px}.mark input{width:150px}
.tw{overflow-x:auto}@media (max-width:800px){audio{width:180px}.heard{max-width:200px}}
"""

LISTEN_JS = r"""
const D = JSON.parse(document.getElementById('data').textContent);
const KEY = 'tts_bench_marks_' + D.run;
let marks = {};
try { marks = JSON.parse(localStorage.getItem(KEY) || '{}') || {}; } catch (e) { marks = {}; }
function save() { try { localStorage.setItem(KEY, JSON.stringify(marks)); } catch (e) {} }
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) { if (k === 'class') e.className = v; else if (k === 'text') e.textContent = v; else e.setAttribute(k, v); }
  for (const k of kids) { if (k == null) continue; e.append(k instanceof Node ? k : document.createTextNode(String(k))); }
  return e;
}
function fmt(x, d) { return (x === null || x === undefined || !isFinite(x)) ? '–' : Number(x).toFixed(d); }
function opts(sel, values) { sel.append(el('option', {value: ''}, '(すべて)')); for (const v of values) sel.append(el('option', {value: v}, v)); }
const F = {suite: document.getElementById('f-suite'), category: document.getElementById('f-category'), engine: document.getElementById('f-engine'), mode: document.getElementById('f-mode'), flag: document.getElementById('f-flag')};
const uniq = (k) => [...new Set(D.clips.map(c => c[k]))].sort();
opts(F.suite, uniq('suite')); opts(F.category, uniq('category')); opts(F.engine, uniq('engine')); opts(F.mode, uniq('mode'));
for (const s of Object.values(F)) s.addEventListener('change', render);
function markCell(c) {
  const m = marks[c.key] || {};
  const box = el('span', {class: 'mark'});
  for (const [v, label] of [['good', '良'], ['bad', '悪']]) {
    const b = el('button', {title: v}, label);
    if (m.verdict === v) b.classList.add('on');
    b.onclick = () => { const cur = marks[c.key] || {}; cur.verdict = cur.verdict === v ? undefined : v; cur.engine = c.engine; cur.mode = c.mode; cur.line = c.line; cur.seed = c.seed; marks[c.key] = cur; save(); render(); };
    box.append(b);
  }
  const inp = el('input', {type: 'text', placeholder: 'メモ'});
  inp.value = m.note || '';
  inp.onchange = () => { const cur = marks[c.key] || {}; cur.note = inp.value; cur.engine = c.engine; cur.mode = c.mode; cur.line = c.line; cur.seed = c.seed; marks[c.key] = cur; save(); };
  box.append(inp);
  return box;
}
function render() {
  const main = document.getElementById('main'); main.textContent = '';
  const f = Object.fromEntries(Object.entries(F).map(([k, s]) => [k, s.value]));
  let shown = 0;
  for (const L of D.lines) {
    if (f.suite && L.suite !== f.suite) continue;
    if (f.category && L.category !== f.category) continue;
    let clips = D.clips.filter(c => c.suite === L.suite && c.line === L.id && (!f.engine || c.engine === f.engine) && (!f.mode || c.mode === f.mode));
    if (f.flag === 'flagged') clips = clips.filter(c => c.misread || c.status !== 'ok' || c.skippedTail);
    if (f.flag === 'unmarked') clips = clips.filter(c => !(marks[c.key] || {}).verdict);
    if (!clips.length) continue;
    shown += clips.length;
    const box = el('section', {class: 'line'});
    box.append(el('h2', {}, L.id + '  ', el('span', {class: 'mut small'}, L.suite + ' / ' + L.category)));
    box.append(el('div', {}, L.text));
    if (L.reading) box.append(el('div', {class: 'rd'}, '期待する読み: ' + L.reading));
    if (L.words && L.words.length) box.append(el('div', {class: 'rd'}, '要点の語: ' + L.words.map(w => w.surface + '（' + (w.reading || '?') + '）').join('、')));
    if (L.note) box.append(el('div', {class: 'rd'}, '注: ' + L.note + (L.instruct ? '　instruct: ' + L.instruct : '')));
    const t = el('table');
    t.append(el('tr', {}, ...['エンジン / モード', 's', '音声', 'whisper が聞いた文 / 音素認識', '誤読', 'PER c/w', '幅(半音)', 'F0', 'モーラ/秒', '秒/字', 'RTF', '元の音声', '判定'].map(h => el('th', {}, h))));
    for (const c of clips) {
      const flagged = (c.misreadWords || []).map(w => w.surface + '（' + w.reading + '）').join('、');
      let status = null;
      if (c.status !== 'ok') status = el('span', {class: 'flag'}, c.status + (c.error ? ': ' + c.error : ''));
      const heard = el('td', {class: 'heard'}, status, el('div', {}, c.whisper || ''), el('div', {class: 'mut'}, c.ctc || ''));
      const audio = c.audio ? el('audio', {controls: '', preload: 'none', src: c.audio}) : '–';
      t.append(el('tr', {},
        el('td', {}, el('b', {}, c.engine), el('div', {class: 'mut small'}, c.mode)),
        el('td', {class: 'num'}, c.seed),
        el('td', {}, audio),
        heard,
        el('td', {class: flagged ? 'flag' : 'ok'}, flagged || (c.status === 'ok' ? 'なし' : ''), c.skippedTail ? el('div', {class: 'flag'}, '末尾の読み飛ばし') : null),
        el('td', {class: 'num'}, fmt(c.perCtc, 2) + ' / ' + fmt(c.perWhisper, 2)),
        el('td', {class: 'num'}, fmt(c.rangeSemitones, 1)),
        el('td', {class: 'num'}, fmt(c.f0Median, 0)),
        el('td', {class: 'num'}, fmt(c.moraePerSec, 1)),
        el('td', {class: 'num'}, fmt(c.secondsPerChar, 3)),
        el('td', {class: 'num'}, fmt(c.rtf, 2)),
        el('td', {class: 'num small'}, (c.sampleRate ? Math.round(c.sampleRate / 100) / 10 + ' kHz' : '–'),
          el('div', {}, fmt(c.lufs, 1) + ' LUFS, ピーク ' + fmt(c.peakDb, 1)),
          el('div', {class: (c.clippedSamples > 0) ? 'flag' : 'mut'}, '張り付き ' + (c.clippedSamples == null ? '–' : c.clippedSamples)),
          el('div', {class: 'mut'}, '無音 頭 ' + fmt(c.leadSilence, 2) + ' / 末尾 ' + fmt(c.tailSilence, 2)),
          el('div', {class: c.normalized ? 'mut' : 'warn'}, c.normalized ? ('再生は音量調整済み ' + (c.normGainDb >= 0 ? '+' : '') + fmt(c.normGainDb, 1) + ' dB' + (c.normLimited ? '（ピーク制限）' : '')) : '再生は元の音量')),
        el('td', {}, markCell(c))));
    }
    box.append(el('div', {class: 'tw'}, t));
    main.append(box);
  }
  document.getElementById('count').textContent = shown + ' クリップ / 判定済み ' + Object.values(marks).filter(m => m.verdict).length;
}
document.getElementById('export').onclick = () => {
  const blob = new Blob([JSON.stringify({run: D.run, exported: new Date().toISOString(), marks}, null, 1)], {type: 'application/json'});
  const a = el('a', {href: URL.createObjectURL(blob), download: 'marks_' + D.run + '.json'}); document.body.append(a); a.click(); a.remove();
};
document.getElementById('import').onchange = (ev) => {
  const f = ev.target.files[0]; if (!f) return;
  const r = new FileReader();
  r.onload = () => { try { const j = JSON.parse(r.result); if (j && typeof j.marks === 'object') { Object.assign(marks, j.marks); save(); render(); } } catch (e) { alert('読めないファイルです'); } };
  r.readAsText(f);
};
render();
"""

COMPARE_JS = r"""
const D = JSON.parse(document.getElementById('data').textContent);
const KEY = 'tts_bench_ab_' + D.run;
let votes = [];
try { votes = JSON.parse(localStorage.getItem(KEY) || '[]') || []; } catch (e) { votes = []; }
function save() { try { localStorage.setItem(KEY, JSON.stringify(votes)); } catch (e) {} }
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) { if (k === 'class') e.className = v; else e.setAttribute(k, v); }
  for (const k of kids) { if (k == null) continue; e.append(k instanceof Node ? k : document.createTextNode(String(k))); }
  return e;
}
function fmt(x, d) { return (x === null || x === undefined || !isFinite(x)) ? '–' : Number(x).toFixed(d); }
// rank tables
const rt = document.getElementById('ranks');
for (const g of D.ranks) {
  rt.append(el('h3', {}, g.title));
  const t = el('table');
  t.append(el('tr', {}, ...['順位', 'エンジン / モード', '誤読語率', '誤読のある行', 'PER c/w', '幅(半音)', 'モーラ/秒', 'RTF', '失敗/無音', '末尾読み飛ばし'].map(h => el('th', {}, h))));
  g.rows.forEach((r, i) => t.append(el('tr', {},
    el('td', {class: 'num'}, i + 1), el('td', {}, el('b', {}, r.engine), ' ', el('span', {class: 'mut small'}, r.mode)),
    el('td', {class: 'num'}, fmt(r.misreadWordRate * 100, 1) + ' %'), el('td', {class: 'num'}, r.misreadClips + ' / ' + r.ok),
    el('td', {class: 'num'}, fmt(r.perCtc, 3) + ' / ' + fmt(r.perWhisper, 3)), el('td', {class: 'num'}, fmt(r.rangeSemitones, 1)),
    el('td', {class: 'num'}, fmt(r.moraePerSec, 1)), el('td', {class: 'num'}, fmt(r.rtf, 2)),
    el('td', {class: 'num'}, r.failed + ' / ' + r.silent), el('td', {class: 'num'}, r.skippedTail + ' / ' + r.tailChecked))));
  rt.append(el('div', {class: 'tw'}, t));
}
// blind A/B: two clips of the same line and seed, same kind of condition, different engines
const pairs = [];
const groups = {};
for (const c of D.clips) { if (!c.audio) continue; const k = c.suite + '|' + c.line + '|' + c.condition + '|' + c.seed; (groups[k] = groups[k] || []).push(c); }
for (const g of Object.values(groups)) for (let i = 0; i < g.length; i++) for (let j = i + 1; j < g.length; j++) if (g[i].engine !== g[j].engine) pairs.push([g[i], g[j]]);
let cur = null, revealed = false;
function next() {
  const ab = document.getElementById('ab'); ab.textContent = '';
  if (!pairs.length) { ab.append(el('p', {class: 'mut'}, '同じ条件で比べられる組がありません（同じ行・同じシード・同じ条件の種類で、エンジンが2つ以上必要です）。')); return; }
  const p = pairs[Math.floor(Math.random() * pairs.length)];
  cur = Math.random() < 0.5 ? [p[0], p[1]] : [p[1], p[0]]; revealed = false;
  const L = D.lineText[cur[0].suite + '|' + cur[0].line] || '';
  ab.append(el('div', {}, el('b', {}, cur[0].line), ' ', el('span', {class: 'mut small'}, '条件: ' + cur[0].condition)), el('div', {}, L));
  const row = el('div', {class: 'abrow'});
  ['A', 'B'].forEach((n, i) => row.append(el('div', {class: 'abcell'}, el('div', {}, el('b', {}, n), ' ', el('span', {class: 'name', id: 'name' + n}, '（隠しています）')), el('audio', {controls: '', preload: 'none', src: cur[i].audio}))));
  ab.append(row);
  const bar = el('div', {class: 'bar'});
  for (const [v, label] of [['A', 'A がよい'], ['B', 'B がよい'], ['=', '同じくらい']]) { const b = el('button', {}, label); b.onclick = () => vote(v); bar.append(b); }
  const rv = el('button', {}, 'エンジン名を見る'); rv.onclick = reveal; bar.append(rv);
  const nx = el('button', {}, '次へ'); nx.onclick = next; bar.append(nx);
  ab.append(bar);
}
function reveal() { if (!cur) return; revealed = true; document.getElementById('nameA').textContent = cur[0].engine + ' ' + cur[0].mode; document.getElementById('nameB').textContent = cur[1].engine + ' ' + cur[1].mode; }
function vote(v) {
  if (!cur) return;
  votes.push({line: cur[0].line, suite: cur[0].suite, seed: cur[0].seed, a: cur[0].engine + ' ' + cur[0].mode, b: cur[1].engine + ' ' + cur[1].mode, vote: v, seenNames: revealed, time: new Date().toISOString()});
  save(); tally(); reveal();
}
function tally() {
  const s = {};
  for (const v of votes) { for (const n of [v.a, v.b]) s[n] = s[n] || {win: 0, lose: 0, tie: 0}; if (v.vote === 'A') { s[v.a].win++; s[v.b].lose++; } else if (v.vote === 'B') { s[v.b].win++; s[v.a].lose++; } else { s[v.a].tie++; s[v.b].tie++; } }
  const t = document.getElementById('tally'); t.textContent = '';
  const tb = el('table'); tb.append(el('tr', {}, ...['エンジン / モード', '勝ち', '負け', '引き分け'].map(h => el('th', {}, h))));
  Object.entries(s).sort((x, y) => (y[1].win - y[1].lose) - (x[1].win - x[1].lose)).forEach(([n, r]) => tb.append(el('tr', {}, el('td', {}, n), el('td', {class: 'num'}, r.win), el('td', {class: 'num'}, r.lose), el('td', {class: 'num'}, r.tie))));
  t.append(el('p', {class: 'mut small'}, '投票 ' + votes.length + ' 件（名前を見てからの投票も含む。seenNames で区別できます）'), tb);
}
document.getElementById('export').onclick = () => {
  const blob = new Blob([JSON.stringify({run: D.run, exported: new Date().toISOString(), votes}, null, 1)], {type: 'application/json'});
  const a = el('a', {href: URL.createObjectURL(blob), download: 'ab_' + D.run + '.json'}); document.body.append(a); a.click(); a.remove();
};
document.getElementById('clear').onclick = () => { if (confirm('このブラウザに保存した投票を消しますか？')) { votes = []; save(); tally(); } };
tally(); next();
"""


def _embed(data) -> str:
    s = json.dumps(data, ensure_ascii=False, allow_nan=False, default=str)
    return s.replace("</", "<\\/").replace("<!--", "<\\!--")


def _write(path: str, html: str) -> None:
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(html)
    os.replace(tmp, path)


def rel_audio(run_dir: str, wav: str | None) -> str | None:
    if not wav or not os.path.isfile(wav):
        return None
    try:
        rel = os.path.relpath(wav, run_dir)
    except ValueError:  # another drive
        return "file:///" + os.path.abspath(wav).replace("\\", "/")
    return rel.replace("\\", "/")


def listen_page(run_dir: str, run: str, lines: list[dict], clips: list[dict], title_note: str = "") -> str:
    data = {"run": run, "lines": lines, "clips": clips}
    html = ("<!doctype html><html lang=\"ja\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>TTS bench listening</title><style>" + STYLE + "</style></head><body>"
            "<header><h1>TTS 聞き比べ: " + _esc(run) + "</h1>"
            "<label>組 <select id=\"f-suite\"></select></label><label>分類 <select id=\"f-category\"></select></label>"
            "<label>エンジン <select id=\"f-engine\"></select></label><label>モード <select id=\"f-mode\"></select></label>"
            "<label>表示 <select id=\"f-flag\"><option value=\"\">すべて</option><option value=\"flagged\">誤読・失敗・読み飛ばしのみ</option>"
            "<option value=\"unmarked\">未判定のみ</option></select></label>"
            "<button id=\"export\">判定を書き出す (JSON)</button><label class=\"small\">読み込む <input id=\"import\" type=\"file\" accept=\".json\"></label>"
            "<span id=\"count\" class=\"mut small\"></span></header>"
            "<main><p class=\"mut small\">誤読は2つの認識器（kotoba-whisper と音素認識）がどちらも期待の読みと食い違った語だけを数えています。"
            "人の録音でも約1割の行が誤って誤読と判定されます（雑音の床）。数値は目安で、自然さとアクセントは耳で判断してください。再生する音声は、音量の差で印象が決まらないよう -23 LUFS（ピーク -1 dBFS 以下）にそろえた写しです（元の音声は変えていません。採点は元の音声）。"
            "判定はこのブラウザに保存されます。消える前に「書き出す」で JSON にしてください。" + _esc(title_note) + "</p><div id=\"main\"></div></main>"
            "<script id=\"data\" type=\"application/json\">" + _embed(data) + "</script><script>" + LISTEN_JS + "</script></body></html>")
    path = os.path.join(run_dir, "index.html")
    _write(path, html)
    return path


def compare_page(run_dir: str, run: str, ranks: list[dict], clips: list[dict], line_text: dict) -> str:
    data = {"run": run, "ranks": ranks, "clips": clips, "lineText": line_text}
    style = STYLE + ".abrow{display:flex;flex-wrap:wrap;gap:16px;margin:8px 0}.abcell{border:1px solid var(--line);border-radius:6px;padding:8px}.bar button{margin:4px 6px 4px 0}"
    html = ("<!doctype html><html lang=\"ja\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>TTS bench compare</title><style>" + style + "</style></head><body>"
            "<header><h1>TTS 比較: " + _esc(run) + "</h1><button id=\"export\">投票を書き出す (JSON)</button><button id=\"clear\">投票を消す</button></header><main>"
            "<h2>目隠し A/B</h2><p class=\"mut small\">同じ行・同じシード・同じ条件の種類（クローン同士、プリセット同士…）の2本を、名前を隠して並べます。"
            "聞いてから選び、そのあと名前を見てください。</p><div id=\"ab\" class=\"line\"></div><div id=\"tally\"></div>"
            "<h2>順位（自動の数値）</h2><p class=\"mut small\">誤読語率の低い順、同じなら PER の低い順。条件の種類ごとに別の表です。"
            "クローンとプリセットは同じ条件ではないので比べないでください。誤読判定には約1割の雑音の床があります。</p><div id=\"ranks\"></div>"
            "</main><script id=\"data\" type=\"application/json\">" + _embed(data) + "</script><script>" + COMPARE_JS + "</script></body></html>")
    path = os.path.join(run_dir, "compare.html")
    _write(path, html)
    return path


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
