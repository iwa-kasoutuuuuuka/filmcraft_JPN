//! Publishing: one export per platform and the text that goes with the video.
//!
//! | command | menu | what it does |
//! |---|---|---|
//! | `export.forPlatforms` | File ▸ Export ▸ Export for Platforms… | one file per `targets` entry (`youtube`, `shorts`, `tiktok`, `instagramReels`, `instagramFeed`, `x`), each at the platform's frame shape, size, codec preset and loudness (−14 LUFS), named `<name> - <Platform>.mp4`; the vertical ones come from `shortSequence` or one vertical version made from `sequence`; thumbnail candidates for YouTube |
//! | `sequence.writeDescription` | Sequence ▸ Write Video Description… | a UTF-8 text file for the video's description box: title, a summary, the chapters, the music credits and hashtags |
//!
//! The summary is an extractive selection: the transcript's sentences that carry the most
//! frequent content words, picked by counting; nothing is generated and no model is used. Words
//! come from a small tokenizer that splits at script changes and drops hiragana (particles and
//! endings), plus stop-word lists for Japanese and English.
//!
//! Exports are queued as ordinary jobs like `export.quick` (`wait: true` runs them now). The
//! vertical sequences made on the way are ordinary sequences of the project (one undo step).

use std::collections::HashMap;
use std::path::{Path, PathBuf};

use filmcraft_edit::transcript::SeqWord;
use filmcraft_project::essential::AudioType;
use filmcraft_project::transcript::{is_wide, needs_space};
use filmcraft_project::{ItemId, MarkerKind, TrackItem};
use filmcraft_time::{TICKS_PER_SECOND, Tick};
use serde_json::{Value, json};

use crate::commands::{CommandSpec, bad, has_seq};
use crate::{EngineError, Result, Session};

const FOR_PLATFORMS: &str = "export.forPlatforms";
const DESCRIPTION: &str = "sequence.writeDescription";
/// Longest name part of an exported file name, characters.
const MAX_NAME: usize = 120;
/// Most lines of a credits sidecar kept, and its longest line.
const MAX_CREDIT_LINES: usize = 8;
const MAX_CREDIT_LINE: usize = 300;
/// Largest sidecar read.
const MAX_SIDECAR_BYTES: usize = 64 * 1024;
/// Longest stretch of speech (words) taken as one sentence when nothing marks its end.
const MAX_SENTENCE_WORDS: usize = 40;
/// A pause this long (seconds) ends a sentence.
const SENTENCE_GAP: i64 = TICKS_PER_SECOND;
/// Most hashtags.
const MAX_TAGS: usize = 5;

/// The shape a platform wants.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Shape {
    /// 16:9.
    Wide,
    /// 9:16.
    Tall,
    /// 4:5.
    Feed,
}

impl Shape {
    /// The `aspect` of `sequence.makeShort` that makes it.
    pub fn aspect(self) -> &'static str {
        match self {
            Shape::Wide => "16:9",
            Shape::Tall => "9:16",
            Shape::Feed => "4:5",
        }
    }
}

/// One export target.
#[derive(Clone, Copy, Debug)]
pub struct Target {
    pub id: &'static str,
    /// Used in the file name.
    pub platform: &'static str,
    pub shape: Shape,
    pub width: u32,
    pub height: u32,
    /// Built-in export preset (codec, bitrate).
    pub preset: &'static str,
    /// Loudness target (an id of `export.loudnessTargets`).
    pub loudness: &'static str,
}

/// The loudness every platform here plays back at, LUFS ([`filmcraft_export::LOUDNESS_TARGETS`]
/// `streaming`).
pub const PLATFORM_LUFS: f64 = -14.0;

/// All targets, in the order they are exported.
pub const TARGETS: [Target; 6] = [
    Target { id: "youtube", platform: "YouTube", shape: Shape::Wide, width: 1920, height: 1080, preset: "YouTube 1080p Full HD", loudness: "streaming" },
    Target {
        id: "shorts",
        platform: "YouTube Shorts",
        shape: Shape::Tall,
        width: 1080,
        height: 1920,
        preset: "YouTube Shorts 1080×1920",
        loudness: "streaming",
    },
    Target { id: "tiktok", platform: "TikTok", shape: Shape::Tall, width: 1080, height: 1920, preset: "TikTok 1080×1920", loudness: "streaming" },
    Target {
        id: "instagramReels",
        platform: "Instagram Reels",
        shape: Shape::Tall,
        width: 1080,
        height: 1920,
        preset: "Instagram Reels 1080×1920",
        loudness: "streaming",
    },
    Target {
        id: "instagramFeed",
        platform: "Instagram Feed",
        shape: Shape::Feed,
        width: 1080,
        height: 1350,
        preset: "Instagram Feed Portrait 1080×1350",
        loudness: "streaming",
    },
    Target { id: "x", platform: "X", shape: Shape::Wide, width: 1920, height: 1080, preset: "X (Twitter) 1920×1080", loudness: "streaming" },
];

/// The targets `export: true` of Auto Edit means.
pub const DEFAULT_TARGETS: [&str; 2] = ["youtube", "shorts"];

/// A target by id or a common name (`reels`, `twitter`, `youtubeShorts`, …), ignoring case and
/// punctuation.
pub fn target(name: &str) -> Option<&'static Target> {
    let k: String = name.chars().filter(|c| c.is_ascii_alphanumeric()).map(|c| c.to_ascii_lowercase()).collect();
    let id = match k.as_str() {
        "youtube" | "yt" => "youtube",
        "shorts" | "youtubeshorts" | "ytshorts" => "shorts",
        "tiktok" => "tiktok",
        "instagramreels" | "reels" | "instagramreel" => "instagramReels",
        "instagramfeed" | "instagram" | "feed" => "instagramFeed",
        "x" | "twitter" | "xtwitter" => "x",
        _ => return None,
    };
    TARGETS.iter().find(|t| t.id == id)
}

/// The targets named by `v` (an array of names): known, not repeated, in the order of [`TARGETS`].
pub fn parse_targets(v: &Value, cmd: &str) -> Result<Vec<&'static Target>> {
    let list = v.as_array().ok_or_else(|| bad(cmd, "`targets` must be a list of platform names"))?;
    if list.is_empty() {
        return Err(bad(cmd, "`targets` is empty: name at least one platform"));
    }
    let mut out: Vec<&'static Target> = Vec::new();
    for x in list {
        let name = x.as_str().ok_or_else(|| bad(cmd, "`targets` must be a list of platform names"))?;
        let t = target(name).ok_or_else(|| bad(cmd, format!("unknown target `{name}` (one of {})", TARGETS.map(|t| t.id).join(", "))))?;
        if !out.iter().any(|o| o.id == t.id) {
            out.push(t);
        }
    }
    out.sort_by_key(|t| TARGETS.iter().position(|x| x.id == t.id));
    Ok(out)
}

/// `size` scaled by `scale` to an even number of pixels, at least 2.
pub fn scaled(size: u32, scale: f64) -> u32 {
    let px = (f64::from(size) * scale).round();
    let px = if px.is_finite() { px.clamp(2.0, f64::from(size.max(2))) as u32 } else { size };
    (px & !1).max(2)
}

pub(crate) fn commands() -> Vec<CommandSpec> {
    vec![
        CommandSpec {
            id: FOR_PLATFORMS,
            label: "Export for Platforms…",
            menu: &["File", "Export"],
            shortcut: None,
            params: r#"{"targets":["youtube"|"shorts"|"tiktok"|"instagramReels"|"instagramFeed"|"x"]=["youtube","shorts"],"sequence":id?,"shortSequence":id?,"dir":path?,"name":str?,"thumbnails":bool=true,"wait":bool=false,"scale":0.05..1=1}"#,
            enabled: has_seq,
            run: export_for_platforms,
            journal: true,
        },
        CommandSpec {
            id: DESCRIPTION,
            label: "Write Video Description…",
            menu: &["Sequence"],
            shortcut: None,
            params: r#"{"path":path?,"title":str?,"chapters":bool=true,"credits":bool=true,"summary":bool=true,"hashtags":bool=true,"maxSummary":1..20=5}"#,
            enabled: has_seq,
            run: write_description,
            journal: true,
        },
    ]
}

fn flag(p: &Value, cmd: &str, k: &str, default: bool) -> Result<bool> {
    match p.get(k) {
        None | Some(Value::Null) => Ok(default),
        Some(v) => v.as_bool().ok_or_else(|| bad(cmd, format!("`{k}` must be true or false"))),
    }
}

fn text_p(p: &Value, cmd: &str, k: &str) -> Result<Option<String>> {
    match p.get(k) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(t)) if t.trim().is_empty() => Ok(None),
        Some(Value::String(t)) => Ok(Some(t.trim().to_string())),
        Some(_) => Err(bad(cmd, format!("`{k}` must be text"))),
    }
}

fn seq_p(s: &Session, p: &Value, cmd: &str, k: &str) -> Result<Option<ItemId>> {
    match p.get(k) {
        None | Some(Value::Null) => Ok(None),
        Some(v) => {
            let id = ItemId(v.as_u64().ok_or_else(|| bad(cmd, format!("`{k}` must be a sequence id")))?);
            s.project.sequence(id).ok_or_else(|| bad(cmd, format!("`{k}`: no such sequence")))?;
            Ok(Some(id))
        }
    }
}

fn seq_name(s: &Session, seq: ItemId) -> String {
    s.project.item(seq).map(|i| i.name.clone()).filter(|n| !n.trim().is_empty()).unwrap_or_else(|| "Sequence".into())
}

/// The folder the files of `seq` go to: beside the saved project, else beside its first clip's
/// file, else the usual export folder.
pub(crate) fn output_dir(s: &Session, seq: ItemId) -> PathBuf {
    if let Some(d) = s.path.as_deref().and_then(|p| Path::new(p).parent()).filter(|d| !d.as_os_str().is_empty()) {
        return d.to_path_buf();
    }
    let first_file = s.project.sequence(seq).and_then(|q| {
        let mut clips: Vec<&TrackItem> = q.video_tracks.iter().chain(q.audio_tracks.iter()).flat_map(|t| t.items.iter()).collect();
        clips.sort_by_key(|c| c.start);
        clips.into_iter().find_map(|c| crate::auto_edit::item_path(s, c.item))
    });
    first_file
        .and_then(|f| Path::new(&f).parent().map(Path::to_path_buf))
        .filter(|d| !d.as_os_str().is_empty())
        .unwrap_or_else(|| crate::export_tools::default_export_dir(s))
}

fn has_words(s: &Session, seq: ItemId) -> bool {
    s.project.sequence(seq).is_some_and(|q| !filmcraft_edit::transcript::sequence_words(q, &s.project.transcripts).is_empty())
}

// ---------------------------------------------------------------------------------------------
// export for platforms
// ---------------------------------------------------------------------------------------------

/// A vertical (or 4:5) version of `source` made once.
fn make_version(s: &mut Session, source: ItemId, shape: Shape, steps: &mut Vec<Value>) -> Result<ItemId> {
    s.execute("sequence.open", json!({"item": source.0}))?;
    let captions = has_words(s, source);
    let r = s.execute("sequence.makeShort", json!({"aspect": shape.aspect(), "mode": "follow", "removeSilence": false, "captions": captions}))?;
    let id = r["sequence"].as_u64().map(ItemId).ok_or_else(|| EngineError::Other("the vertical version was not made".into()))?;
    steps.push(json!({"step": "makeShort", "aspect": shape.aspect(), "sequence": id.0}));
    Ok(id)
}

fn export_for_platforms(s: &mut Session, p: &Value) -> Result<Value> {
    let targets: Vec<&'static Target> = match p.get("targets") {
        None | Some(Value::Null) => parse_targets(&json!(DEFAULT_TARGETS), FOR_PLATFORMS)?,
        Some(v) => parse_targets(v, FOR_PLATFORMS)?,
    };
    let main = match seq_p(s, p, FOR_PLATFORMS, "sequence")? {
        Some(id) => id,
        None => s.state.active_sequence.ok_or(EngineError::NoSequence)?,
    };
    let short = seq_p(s, p, FOR_PLATFORMS, "shortSequence")?;
    let thumbnails = flag(p, FOR_PLATFORMS, "thumbnails", true)?;
    let wait = flag(p, FOR_PLATFORMS, "wait", false)?;
    let scale = match p.get("scale") {
        None | Some(Value::Null) => 1.0,
        Some(v) => {
            v.as_f64().filter(|x| x.is_finite() && (0.05..=1.0).contains(x)).ok_or_else(|| bad(FOR_PLATFORMS, "`scale` must be a number from 0.05 to 1"))?
        }
    };
    let name = match text_p(p, FOR_PLATFORMS, "name")? {
        Some(n) => crate::auto_edit::file_safe(&n.chars().take(MAX_NAME).collect::<String>()),
        None => crate::auto_edit::file_safe(&seq_name(s, main).chars().take(MAX_NAME).collect::<String>()),
    };
    let dir = match text_p(p, FOR_PLATFORMS, "dir")? {
        Some(d) => PathBuf::from(d),
        None => output_dir(s, main),
    };
    if s.project.sequence(main).is_some_and(|q| q.duration() <= Tick::ZERO) {
        return Err(bad(FOR_PLATFORMS, "the sequence is empty"));
    }

    let active0 = s.state.active_sequence;
    let quick0 = s.export_queue.quick_preset.clone();
    let n0 = s.history.undo.len();
    let mut steps: Vec<Value> = Vec::new();
    // the versions of the sequence the targets need, each made once
    let made = (|| -> Result<(Option<ItemId>, Option<ItemId>)> {
        let mut tall = short;
        let mut feed = None;
        for t in &targets {
            match t.shape {
                Shape::Tall if tall.is_none() => tall = Some(make_version(s, main, Shape::Tall, &mut steps)?),
                Shape::Feed if feed.is_none() => feed = Some(make_version(s, main, Shape::Feed, &mut steps)?),
                _ => {}
            }
        }
        Ok((tall, feed))
    })();
    let (tall, feed) = match made {
        Ok(v) => v,
        Err(e) => {
            while s.history.undo.len() > n0 {
                s.undo();
            }
            s.state.active_sequence = active0;
            return Err(e);
        }
    };
    if s.history.undo.len() > n0 {
        crate::clip_ops::collapse_history(s, n0, "Export for Platforms");
    }

    let mut files: Vec<Value> = Vec::new();
    let mut jobs: Vec<u64> = Vec::new();
    let mut skipped: Vec<String> = Vec::new();
    for t in &targets {
        let source = match t.shape {
            Shape::Wide => Some(main),
            Shape::Tall => tall,
            Shape::Feed => feed,
        };
        let Some(source) = source else { continue };
        let (w, h) = (scaled(t.width, scale), scaled(t.height, scale));
        let path = dir.join(format!("{name} - {}.mp4", t.platform)).to_string_lossy().into_owned();
        let q = json!({"preset": t.preset, "sequence": source.0, "path": path, "width": w, "height": h, "loudness": t.loudness, "wait": wait});
        let mut entry = json!({"target": t.id, "platform": t.platform, "path": path, "sequence": source.0, "preset": t.preset, "shape": t.shape.aspect(),
                               "width": w, "height": h, "loudnessLufs": PLATFORM_LUFS});
        match s.execute("export.resolve", q.clone()).and_then(|r| {
            let out = r["output"].clone();
            let job = s.execute("export.quick", q)?;
            Ok((out, job))
        }) {
            Ok((out, job)) => {
                entry["resolved"] = json!({"width": out["width"], "height": out["height"], "fps": out["fps"], "sampleRate": out["sampleRate"]});
                if let Some(j) = job["job"].as_u64() {
                    entry["job"] = json!(j);
                    jobs.push(j);
                    if let Some(err) = s.jobs.iter().find(|x| x.id == j).and_then(|x| x.to_json()["result"]["error"].as_str().map(str::to_string)) {
                        entry["error"] = json!(err);
                        skipped.push(format!("{}: {err}", t.id));
                    }
                }
            }
            Err(e) => {
                entry["error"] = json!(e.to_string());
                skipped.push(format!("{}: {e}", t.id));
            }
        }
        files.push(entry);
    }
    s.export_queue.quick_preset = quick0;

    // thumbnail candidates for the YouTube upload
    let mut thumbs: Vec<Value> = Vec::new();
    if thumbnails && targets.iter().any(|t| t.id == "youtube") {
        let done = s
            .execute("sequence.open", json!({"item": main.0}))
            .and_then(|_| s.execute("sequence.makeThumbnails", json!({"count": 3, "dir": dir.to_string_lossy()})));
        match done {
            Ok(r) => thumbs = r["thumbnails"].as_array().into_iter().flatten().map(|x| x["path"].clone()).collect(),
            Err(e) => skipped.push(format!("thumbnails: {e}")),
        }
    }
    if let Some(a) = active0 {
        let _ = s.execute("sequence.open", json!({"item": a.0}));
    }
    Ok(json!({"dir": dir.to_string_lossy(), "files": files, "jobs": jobs, "sequences": {"main": main.0, "short": tall.map(|x| x.0), "feed": feed.map(|x| x.0)},
              "steps": steps, "thumbnails": thumbs, "skipped": skipped}))
}

// ---------------------------------------------------------------------------------------------
// words
// ---------------------------------------------------------------------------------------------

#[derive(Clone, Copy, PartialEq, Eq)]
enum Script {
    Latin,
    Kanji,
    Katakana,
    /// Hiragana and everything else: separates words.
    Separator,
}

fn script_of(c: char) -> Script {
    match c as u32 {
        0x30FB => Script::Separator,
        0x30A0..=0x30FF | 0x31F0..=0x31FF | 0xFF66..=0xFF9F => Script::Katakana,
        0x4E00..=0x9FFF | 0x3400..=0x4DBF | 0xF900..=0xFAFF | 0x3005 => Script::Kanji,
        _ if is_wide(c) => Script::Separator,
        _ if c.is_alphanumeric() => Script::Latin,
        _ => Script::Separator,
    }
}

const STOP_EN: &[&str] = &[
    "the",
    "and",
    "that",
    "this",
    "with",
    "have",
    "from",
    "they",
    "will",
    "would",
    "there",
    "their",
    "what",
    "about",
    "which",
    "when",
    "your",
    "are",
    "was",
    "were",
    "been",
    "just",
    "like",
    "then",
    "than",
    "them",
    "some",
    "into",
    "also",
    "very",
    "really",
    "going",
    "know",
    "think",
    "yeah",
    "okay",
    "here",
    "said",
    "because",
    "for",
    "you",
    "not",
    "but",
    "can",
    "all",
    "one",
    "get",
    "got",
    "out",
    "how",
    "why",
    "who",
    "has",
    "had",
    "its",
    "our",
    "his",
    "her",
    "she",
    "him",
    "his",
    "any",
    "too",
    "now",
    "see",
    "say",
    "way",
    "let",
    "want",
    "make",
    "much",
    "more",
    "most",
    "many",
    "only",
    "over",
    "such",
    "does",
    "did",
    "don",
    "doesn",
    "didn",
    "isn",
    "wasn",
    "thing",
    "things",
    "gonna",
    "kind",
    "lot",
    "bit",
    "well",
    "right",
    "actually",
    "something",
];

const STOP_JA: &[&str] = &[
    "今日",
    "今回",
    "最近",
    "自分",
    "皆さん",
    "本当",
    "結構",
    "全然",
    "普通",
    "大丈夫",
    "一番",
    "問題",
    "場合",
    "部分",
    "感じ",
    "気持ち",
    "時間",
    "今度",
    "前回",
    "動画",
    "登録",
    "以上",
    "以下",
    "全部",
    "ホント",
    "ヤバ",
    "チャンネル",
    "コメント",
    "ありがとうございます",
];

fn is_stop(t: &str) -> bool {
    STOP_EN.contains(&t) || STOP_JA.contains(&t)
}

/// The content words of `text`, in order and with repeats: runs of letters (three or more,
/// lower-cased), of kanji (two or more) and of katakana (two or more); hiragana and punctuation
/// separate them, which also drops particles and verb endings. Stop words are left out.
pub fn tokens(text: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut cur = String::new();
    let mut kind = Script::Separator;
    let mut flush = |cur: &mut String, kind: Script| {
        let n = cur.chars().count();
        let keep = match kind {
            Script::Latin => n >= 3 && cur.chars().any(char::is_alphabetic),
            Script::Kanji => (2..=12).contains(&n),
            Script::Katakana => (2..=24).contains(&n) && cur.chars().any(|c| c != 'ー'),
            Script::Separator => false,
        };
        if keep {
            let w = if kind == Script::Latin { cur.to_lowercase() } else { cur.clone() };
            if !is_stop(&w) {
                out.push(w);
            }
        }
        cur.clear();
    };
    for c in text.chars() {
        let k = script_of(c);
        if k != kind {
            flush(&mut cur, kind);
            kind = k;
        }
        if k != Script::Separator {
            cur.push(c);
        }
    }
    flush(&mut cur, kind);
    out
}

/// The content words with how often each occurs (most frequent first, earlier first among equals).
pub fn word_counts(text: &str) -> Vec<(String, usize)> {
    let mut seen: HashMap<String, (usize, usize)> = HashMap::new();
    for (i, t) in tokens(text).into_iter().enumerate() {
        let e = seen.entry(t).or_insert((0, i));
        e.0 = e.0.saturating_add(1);
    }
    let mut v: Vec<(String, (usize, usize))> = seen.into_iter().collect();
    v.sort_by(|a, b| b.1.0.cmp(&a.1.0).then(a.1.1.cmp(&b.1.1)));
    v.into_iter().map(|(w, (n, _))| (w, n)).collect()
}

/// A sentence of the transcript.
#[derive(Clone, Debug, PartialEq)]
pub struct Sentence {
    pub start: Tick,
    pub text: String,
}

/// The transcript as sentences: they end at `。！？.!?…`, at a pause of a second and after
/// [`MAX_SENTENCE_WORDS`] words.
pub fn sentences(words: &[SeqWord]) -> Vec<Sentence> {
    let mut out: Vec<Sentence> = Vec::new();
    let mut cur = String::new();
    let mut start = Tick::ZERO;
    let mut n = 0usize;
    let mut last_end: Option<Tick> = None;
    let end = |out: &mut Vec<Sentence>, cur: &mut String, start: Tick, n: &mut usize| {
        let t = cur.trim().to_string();
        if !t.is_empty() {
            out.push(Sentence { start, text: t });
        }
        cur.clear();
        *n = 0;
    };
    for w in words {
        if n > 0 && last_end.is_some_and(|e| w.start.0.saturating_sub(e.0) > SENTENCE_GAP) {
            end(&mut out, &mut cur, start, &mut n);
        }
        if n == 0 {
            start = w.start;
        }
        if needs_space(&cur, &w.text) {
            cur.push(' ');
        }
        cur.push_str(&w.text);
        n += 1;
        last_end = Some(w.end);
        let stops = w.text.trim_end().chars().next_back().is_some_and(|c| matches!(c, '。' | '！' | '？' | '!' | '?' | '.' | '…' | '．'));
        if stops || n >= MAX_SENTENCE_WORDS {
            end(&mut out, &mut cur, start, &mut n);
        }
    }
    end(&mut out, &mut cur, start, &mut n);
    out
}

/// Up to `max` sentences, in the order they are said, that carry the most frequent content
/// words: a sentence scores the occurrences, in the whole transcript, of each distinct word it
/// has that occurs more than once, over the square root of its length in words (so long
/// sentences do not win by length alone). Sentences with no repeated word are not chosen; with no
/// repeated word at all the first sentence stands for the video.
pub fn summarize(sentences: &[Sentence], max: usize) -> Vec<Sentence> {
    let mut counts: HashMap<String, usize> = HashMap::new();
    for s in sentences {
        for t in tokens(&s.text) {
            let e = counts.entry(t).or_insert(0);
            *e = e.saturating_add(1);
        }
    }
    let mut scored: Vec<(f64, usize)> = Vec::new();
    let mut seen_text: Vec<&str> = Vec::new();
    for (i, s) in sentences.iter().enumerate() {
        let len = s.text.chars().count();
        if !(6..=200).contains(&len) || seen_text.contains(&s.text.as_str()) {
            continue;
        }
        seen_text.push(&s.text);
        let toks = tokens(&s.text);
        let mut distinct: Vec<&String> = Vec::new();
        for t in &toks {
            if !distinct.contains(&t) {
                distinct.push(t);
            }
        }
        let sum: usize = distinct.iter().filter_map(|t| counts.get(*t)).filter(|n| **n > 1).sum();
        if sum > 0 {
            scored.push((sum as f64 / (toks.len().max(1) as f64).sqrt(), i));
        }
    }
    scored.sort_by(|a, b| b.0.total_cmp(&a.0).then(a.1.cmp(&b.1)));
    scored.truncate(max);
    scored.sort_by_key(|x| x.1);
    let mut out: Vec<Sentence> = scored.iter().filter_map(|(_, i)| sentences.get(*i).cloned()).collect();
    if out.is_empty()
        && max > 0
        && let Some(first) = sentences.iter().find(|s| s.text.chars().count() >= 6)
    {
        out.push(first.clone());
    }
    out
}

/// `#tag`s of the 3–5 most frequent content words of `text` (fewer when there are fewer words).
pub fn hashtags(text: &str) -> Vec<String> {
    word_counts(text).into_iter().filter(|(w, _)| !w.chars().all(|c| c.is_ascii_digit())).take(MAX_TAGS).map(|(w, _)| format!("#{w}")).collect()
}

// ---------------------------------------------------------------------------------------------
// credits
// ---------------------------------------------------------------------------------------------

const MUSIC_WORDS: &[&str] = &[
    "bgm",
    "music",
    "song",
    "theme",
    "instrumental",
    "soundtrack",
    "melody",
    "jingle",
    "ost",
    "音楽",
    "曲",
    "ミュージック",
    "ソング",
    "テーマ",
    "楽曲",
    "lofi",
];

fn looks_like_music(name: &str) -> bool {
    let n = name.to_lowercase();
    // short Latin words ("ost", "bgm") count only as whole words, so "most" or "poster" do not
    n.split(|c: char| !c.is_alphanumeric()).any(|w| MUSIC_WORDS.iter().any(|m| m.is_ascii() && if m.len() <= 4 { w == *m } else { w.contains(m) }))
        || MUSIC_WORDS.iter().any(|m| !m.is_ascii() && n.contains(m))
}

/// A music file used in the sequence.
#[derive(Clone, Debug, PartialEq)]
pub struct Credit {
    pub file: String,
    pub path: String,
    /// Text of the `<file>.attribution` (or `.txt` of the same name) beside it.
    pub text: Vec<String>,
}

fn sidecar(s: &Session, path: &str) -> Vec<String> {
    let p = Path::new(path);
    let stem = p.with_extension("");
    let candidates = [PathBuf::from(format!("{path}.attribution")), stem.with_extension("attribution"), stem.with_extension("txt")];
    for c in candidates {
        let Ok(bytes) = s.services.read_file(&c.to_string_lossy()) else { continue };
        let bytes = bytes.get(..MAX_SIDECAR_BYTES).unwrap_or(&bytes);
        let lines: Vec<String> = String::from_utf8_lossy(bytes)
            .lines()
            .map(|l| l.split_whitespace().collect::<Vec<_>>().join(" "))
            .filter(|l| !l.is_empty())
            .map(|l| l.chars().take(MAX_CREDIT_LINE).collect())
            .take(MAX_CREDIT_LINES)
            .collect();
        if !lines.is_empty() {
            return lines;
        }
    }
    Vec::new()
}

/// The music and sound files used on the audio tracks of `seq`: audio-only files whose name looks
/// like music or that have an attribution beside them, and any clip set to the Music type in
/// Essential Sound.
pub fn credits(s: &Session, seq: ItemId) -> Vec<Credit> {
    let Some(q) = s.project.sequence(seq) else { return Vec::new() };
    let mut out: Vec<Credit> = Vec::new();
    for c in q.audio_tracks.iter().flat_map(|t| t.items.iter()) {
        let Some(item) = s.project.item(c.item) else { continue };
        let Some(path) = crate::auto_edit::item_path(s, c.item) else { continue };
        if out.iter().any(|x| x.path == path) {
            continue;
        }
        let file = Path::new(&path).file_name().map(|f| f.to_string_lossy().into_owned()).unwrap_or_else(|| item.name.clone());
        let text = sidecar(s, &path);
        let music_type = c.essential.as_ref().is_some_and(|e| e.kind == AudioType::Music);
        let audio_only = !item.has_video();
        if music_type || (audio_only && (looks_like_music(&file) || looks_like_music(&item.name) || !text.is_empty())) {
            out.push(Credit { file, path, text });
        }
    }
    out
}

// ---------------------------------------------------------------------------------------------
// description
// ---------------------------------------------------------------------------------------------

fn has_chapter_markers(s: &Session, seq: ItemId) -> bool {
    s.project.sequence(seq).is_some_and(|q| q.markers.iter().any(|m| m.kind == MarkerKind::Chapter))
}

fn write_description(s: &mut Session, p: &Value) -> Result<Value> {
    let want_chapters = flag(p, DESCRIPTION, "chapters", true)?;
    let want_credits = flag(p, DESCRIPTION, "credits", true)?;
    let want_summary = flag(p, DESCRIPTION, "summary", true)?;
    let want_tags = flag(p, DESCRIPTION, "hashtags", true)?;
    let max_summary = match p.get("maxSummary") {
        None | Some(Value::Null) => 5,
        Some(v) => v
            .as_f64()
            .filter(|x| x.is_finite() && (1.0..=20.0).contains(x))
            .map(|x| x.round() as usize)
            .ok_or_else(|| bad(DESCRIPTION, "`maxSummary` must be a number from 1 to 20"))?,
    };
    let title_p = text_p(p, DESCRIPTION, "title")?;
    let path_p = text_p(p, DESCRIPTION, "path")?;
    let seq = s.state.active_sequence.ok_or(EngineError::NoSequence)?;
    let name = seq_name(s, seq);
    let title: String = title_p.unwrap_or_else(|| name.clone()).split_whitespace().collect::<Vec<_>>().join(" ");

    let words = s.project.sequence(seq).map(|q| filmcraft_edit::transcript::sequence_words(q, &s.project.transcripts)).unwrap_or_default();
    let all_text: String = words.iter().map(|w| w.text.as_str()).collect::<Vec<_>>().join(" ");
    let wide = all_text.chars().chain(title.chars()).filter(|c| is_wide(*c)).count();
    let total = all_text.chars().chain(title.chars()).filter(|c| !c.is_whitespace()).count();
    let jp = total > 0 && wide * 10 >= total * 3;
    let mut skipped: Vec<String> = Vec::new();

    // chapters: the chapter markers there are, made first when there are none
    let mut chapter_lines: Vec<String> = Vec::new();
    if want_chapters {
        if !has_chapter_markers(s, seq)
            && let Err(e) = s.execute("sequence.autoChapters", json!({}))
        {
            skipped.push(format!("chapters: {e}"));
        }
        if has_chapter_markers(s, seq)
            && let Some(q) = s.project.sequence(seq)
        {
            let (list, _) = crate::creator::chapters(q, if jp { "はじめに" } else { "Intro" });
            chapter_lines = list.iter().map(|(t, n)| format!("{} {n}", crate::creator::youtube_time(*t))).collect();
        }
    }
    let credit_list = if want_credits { credits(s, seq) } else { Vec::new() };
    let summary: Vec<Sentence> = if want_summary { summarize(&sentences(&words), max_summary) } else { Vec::new() };
    let tags: Vec<String> = if want_tags {
        let source = if tokens(&all_text).is_empty() {
            let mut t = title.clone();
            for l in &chapter_lines {
                t.push(' ');
                t.push_str(l.split_once(' ').map_or(l.as_str(), |x| x.1));
            }
            t
        } else {
            all_text.clone()
        };
        hashtags(&source)
    } else {
        Vec::new()
    };

    let mut sections: Vec<String> = vec![title.clone()];
    if !summary.is_empty() {
        let bullet = if jp { "・" } else { "- " };
        sections.push(summary.iter().map(|x| format!("{bullet}{}", x.text)).collect::<Vec<_>>().join("\n"));
    }
    if !chapter_lines.is_empty() {
        sections.push(format!("{}\n{}", if jp { "チャプター" } else { "Chapters" }, chapter_lines.join("\n")));
    }
    if !credit_list.is_empty() {
        let mut t = String::from(if jp { "使用音源" } else { "Music credits" });
        for c in &credit_list {
            t.push_str(&format!("\n{}{}", if jp { "・" } else { "- " }, c.file));
            for l in &c.text {
                t.push_str(&format!("\n  {l}"));
            }
        }
        sections.push(t);
    }
    if !tags.is_empty() {
        sections.push(tags.join(" "));
    }
    let text = format!("{}\n", sections.join("\n\n"));

    let path = match path_p {
        Some(x) if x.ends_with('/') || x.ends_with('\\') || Path::new(&x).is_dir() => {
            Path::new(&x).join(format!("{} description.txt", crate::auto_edit::file_safe(&name)))
        }
        Some(x) => PathBuf::from(x),
        None => output_dir(s, seq).join(format!("{} description.txt", crate::auto_edit::file_safe(&name))),
    };
    let path_s = path.to_string_lossy().into_owned();
    if let Some(dir) = path.parent().filter(|d| !d.as_os_str().is_empty() && !s.services.export_in_memory()) {
        let _ = std::fs::create_dir_all(dir);
    }
    s.services.write_file(&path_s, text.as_bytes()).map_err(|e| EngineError::Other(format!("{path_s}: {e}")))?;
    Ok(json!({"path": path_s, "text": text, "title": title, "summary": summary.iter().map(|x| x.text.clone()).collect::<Vec<_>>(),
              "chapters": chapter_lines, "credits": credit_list.iter().map(|c| json!({"file": c.file, "path": c.path, "text": c.text})).collect::<Vec<_>>(),
              "hashtags": tags, "skipped": skipped}))
}
