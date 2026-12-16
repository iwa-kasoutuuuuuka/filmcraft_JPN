//! Automatic reaction effects, the Japanese variety / gaming way of cutting: where somebody shouts,
//! laughs or says something striking, a sound effect, a quick punch-in and a bigger, coloured
//! caption underline the moment.
//!
//! | command | menu | what it does |
//! |---|---|---|
//! | `sequence.addReactions` | Sequence ▸ Add Reaction Effects… | finds the reaction moments (loud bursts, exclamation and laughter words in the transcript) and adds, for each, a sound effect on an audio track, a Motion scale punch-in on the V1 clip and an emphasized caption |
//!
//! **Moments.** A *loud burst* is a quarter second whose peak is well above the running median
//! of the mix (a shout, a laugh). *Words* come from the transcript (`sequence_words`): laughter
//! (笑, www, lol…), surprise (やばい, えっ, まじ, wow…), cheers (やった, yes…) and anything that ends
//! in `!` / `！`; the lists are the consts [`LAUGH_WORDS`], [`SURPRISE_WORDS`], [`CHEER_WORDS`]
//! and the `words` parameter adds more. A word and a burst within a second are one moment. At
//! least `minGapSeconds` apart, at most `max` (one per 20 s by default); the strongest win.
//!
//! **Effects** (each one switchable): `sfx` (a sound from `sfxFolder` picked by file-name
//! keywords, else round-robin; without a folder sounds made in code, written as WAVE files into
//! `dir`, beside the project, or the temp folder, and kept there for the next run), `zoom`
//! (Motion scale keyframes up to `zoomScale` %, held about 0.6 s, back again; clips with an
//! animated scale are left alone) and `emphasis` (the caption showing at the moment is drawn
//! 1.25 times bigger in the track's highlight colour, popping in). All of it is ordinary clips,
//! keyframes and caption data, in one undo step "Add Reaction Effects".

use filmcraft_edit::transcript::SeqWord;
use filmcraft_project::{Interpolation, ItemId, Keyframe, ParamValue};
use filmcraft_time::{TICKS_PER_SECOND, Tick, TimeRange};
use serde_json::{Value, json};

use crate::commands::{CommandSpec, bad, has_seq};
use crate::reactions_sfx::{self as sfx, Sfx};
use crate::{EngineError, Result, Session};

pub const CMD: &str = "sequence.addReactions";

/// Laughter: words that contain one of these (or are only `w`s: www, ｗｗｗ).
pub const LAUGH_WORDS: &[&str] = &["笑", "lol", "haha", "hehe", "あはは", "ははは", "ハハハ", "ワハハ", "ふふ"];
/// Surprise and excitement: words that start with one of these.
pub const SURPRISE_WORDS: &[&str] = &[
    "すご", "スゴ", "すげ", "スゲ", "やば", "ヤバ", "えっ", "エッ", "まじ", "マジ", "うそ", "ウソ", "嘘", "おお", "オオ", "うわ", "ウワ", "wow", "whoa", "omg",
    "what", "huh",
];
/// Cheers: words that start with one of these.
pub const CHEER_WORDS: &[&str] = &["やった", "ヤッタ", "よし", "いえーい", "イェーイ", "ナイス", "yes", "yay", "nice", "hooray"];
/// Words that are only a surprise together with the one before (`no way`).
const PAIR_WAY: &str = "way";
/// Most extra words one call takes, longest one.
const MAX_EXTRA_WORDS: usize = 100;
const MAX_WORD_CHARS: usize = 40;
/// Most moments, whatever `max` says.
pub const MAX_MOMENTS: usize = 100;
/// Seconds of sequence one moment is given by default.
const SECONDS_PER_MOMENT: f64 = 20.0;
/// Loudness analysis: a bin is a quarter second; the median looks this many bins each way (8 s).
const BINS_PER_SECOND: usize = 4;
const MEDIAN_REACH: usize = 32;
/// A burst is at least this many times the running median and at least this loud (about −26 dBFS).
const BURST_RATIO: f32 = 2.5;
const BURST_FLOOR: f32 = 0.05;
/// A word and a burst this close are one moment (seconds).
const MERGE_SECONDS: f64 = 1.0;
/// Longest sound effect placed (seconds).
const MAX_SFX_SECONDS: f64 = 4.0;
/// Audio file types a sound folder is searched for.
const SFX_EXTS: [&str; 9] = ["wav", "mp3", "m4a", "aac", "flac", "ogg", "opus", "aif", "aiff"];
/// The punch-in: seconds before the moment where it starts, to reach full, to hold, to be back.
const ZOOM_LEAD: f64 = 0.1;
const ZOOM_RISE: f64 = 0.15;
const ZOOM_HOLD: f64 = 0.45;
const ZOOM_FALL: f64 = 0.15;
/// A caption belongs to a moment when it shows within this many seconds of it.
const CAPTION_SLACK: f64 = 0.25;

pub(crate) fn commands() -> Vec<CommandSpec> {
    vec![CommandSpec {
        id: CMD,
        label: "Add Reaction Effects…",
        menu: &["Sequence"],
        shortcut: None,
        params: r#"{"sfx":bool=true,"zoom":bool=true,"emphasis":bool=true,"zoomScale":101..200=115,"minGapSeconds":0.5..60=4,"max":1..100?,"words":[str]?,"sfxFolder":path?,"dir":path?,"sfxDb":-40..6=-12}"#,
        enabled: has_video,
        run: add_reactions,
        journal: true,
    }]
}

fn has_video(s: &Session) -> std::result::Result<(), String> {
    has_seq(s)?;
    let q = s.active_sequence().ok_or("no sequence is open")?;
    if q.video_tracks.iter().any(|t| !t.items.is_empty()) { Ok(()) } else { Err("the sequence has no video clips".into()) }
}

// ---------------------------------------------------------------------------------------------
// parameters
// ---------------------------------------------------------------------------------------------

/// The checked parameters of `sequence.addReactions` (also what Auto Edit's `reactions` object holds).
#[derive(Clone, Debug, PartialEq)]
pub struct Opts {
    pub sfx: bool,
    pub zoom: bool,
    pub emphasis: bool,
    /// Punch-in scale in percent.
    pub zoom_scale: f64,
    pub min_gap_seconds: f64,
    pub max: Option<usize>,
    pub words: Vec<String>,
    pub sfx_folder: Option<String>,
    pub dir: Option<String>,
    pub sfx_db: f64,
}

fn flag(p: &Value, cmd: &str, k: &str, default: bool) -> Result<bool> {
    match p.get(k) {
        None | Some(Value::Null) => Ok(default),
        Some(v) => v.as_bool().ok_or_else(|| bad(cmd, format!("`{k}` must be true or false"))),
    }
}

fn num(p: &Value, cmd: &str, k: &str, lo: f64, hi: f64, default: f64) -> Result<f64> {
    match p.get(k) {
        None | Some(Value::Null) => Ok(default),
        Some(v) => v.as_f64().filter(|x| x.is_finite() && (lo..=hi).contains(x)).ok_or_else(|| bad(cmd, format!("`{k}` must be a number from {lo} to {hi}"))),
    }
}

fn text(p: &Value, cmd: &str, k: &str) -> Result<Option<String>> {
    match p.get(k) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(x)) if x.trim().is_empty() => Ok(None),
        Some(Value::String(x)) => Ok(Some(x.clone())),
        Some(_) => Err(bad(cmd, format!("`{k}` must be a text"))),
    }
}

/// Check the parameters (`cmd` names the command in error messages).
pub fn parse(p: &Value, cmd: &str) -> Result<Opts> {
    if !p.is_object() && !p.is_null() {
        return Err(bad(cmd, "the reaction parameters must be an object"));
    }
    let (sfx, zoom, emphasis) = (flag(p, cmd, "sfx", true)?, flag(p, cmd, "zoom", true)?, flag(p, cmd, "emphasis", true)?);
    if !(sfx || zoom || emphasis) {
        return Err(bad(cmd, "nothing to add: switch on at least one of `sfx`, `zoom` and `emphasis`"));
    }
    let max = match p.get("max") {
        None | Some(Value::Null) => None,
        Some(v) => Some(
            v.as_u64()
                .filter(|m| (1..=MAX_MOMENTS as u64).contains(m))
                .and_then(|m| usize::try_from(m).ok())
                .ok_or_else(|| bad(cmd, format!("`max` must be a whole number from 1 to {MAX_MOMENTS}")))?,
        ),
    };
    let words = match p.get("words") {
        None | Some(Value::Null) => Vec::new(),
        Some(Value::Array(a)) if a.len() <= MAX_EXTRA_WORDS => {
            let mut out = Vec::new();
            for w in a {
                let w = w.as_str().map(str::trim).filter(|w| !w.is_empty() && w.chars().count() <= MAX_WORD_CHARS);
                out.push(w.ok_or_else(|| bad(cmd, format!("`words` must be a list of texts of 1 to {MAX_WORD_CHARS} characters")))?.to_lowercase());
            }
            out
        }
        Some(_) => return Err(bad(cmd, format!("`words` must be a list of at most {MAX_EXTRA_WORDS} texts"))),
    };
    Ok(Opts {
        sfx,
        zoom,
        emphasis,
        zoom_scale: num(p, cmd, "zoomScale", 101.0, 200.0, 115.0)?,
        min_gap_seconds: num(p, cmd, "minGapSeconds", 0.5, 60.0, 4.0)?,
        max,
        words,
        sfx_folder: text(p, cmd, "sfxFolder")?,
        dir: text(p, cmd, "dir")?,
        sfx_db: num(p, cmd, "sfxDb", -40.0, 6.0, -12.0)?,
    })
}

// ---------------------------------------------------------------------------------------------
// finding the moments
// ---------------------------------------------------------------------------------------------

/// One reaction moment.
#[derive(Clone, Debug, PartialEq)]
pub struct Moment {
    pub at: Tick,
    /// `laugh`, `surprise`, `cheer`, `shout` (ends in `!`), `word` (one of the user's words) or `loud`.
    pub kind: &'static str,
    pub word: Option<String>,
    /// 0..1: the stronger moments are kept when there are too many.
    pub strength: f64,
    /// A loud burst coincides with it.
    pub loud: bool,
}

/// Full-width Latin letters as ASCII, repeated Latin letters collapsed (`woooow` → `wow`), anything
/// that is not a letter, digit or kana / kanji dropped.
fn core(text: &str) -> String {
    let mut out = String::new();
    for c in text.to_lowercase().chars() {
        let c = match c as u32 {
            0xFF41..=0xFF5A => char::from_u32(c as u32 - 0xFF41 + 0x61).unwrap_or(c),
            0xFF10..=0xFF19 => char::from_u32(c as u32 - 0xFF10 + 0x30).unwrap_or(c),
            _ => c,
        };
        // repeated Latin letters collapse (woooow); kana and kanji repeat on purpose (あはは)
        if c.is_alphanumeric() && !(c.is_ascii() && out.ends_with(c)) {
            out.push(c);
        }
    }
    out
}

/// The kind and strength of a word, `None` when it is not a reaction.
pub fn classify_word(word: &str, extra: &[String]) -> Option<(&'static str, f64)> {
    let t = word.trim();
    let exclaim = t.contains(['!', '！']);
    let c = core(t);
    let boost = if exclaim { 0.2 } else { 0.0 };
    if c.is_empty() {
        return None;
    }
    // www / ｗｗｗ (a lone w is a letter)
    let only_w = t.chars().filter(|ch| ch.is_alphanumeric()).all(|ch| matches!(ch, 'w' | 'W' | 'ｗ' | 'Ｗ'));
    let wide_w = t.chars().any(|ch| matches!(ch, 'ｗ' | 'Ｗ'));
    let ascii_laugh = |l: &&str| l.is_ascii() && l.chars().count() >= 3;
    if (only_w && (t.chars().filter(|ch| ch.is_alphanumeric()).count() >= 2 || wide_w))
        || LAUGH_WORDS.iter().any(|l| if ascii_laugh(l) { c.starts_with(&core(l)) } else { c.contains(*l) })
    {
        return Some(("laugh", 0.6 + boost));
    }
    let starts = |list: &[&str]| list.iter().any(|w| c.starts_with(&core(w)) && (!w.is_ascii() || c == core(w)));
    if starts(CHEER_WORDS) {
        return Some(("cheer", 0.7 + boost));
    }
    if starts(SURPRISE_WORDS) {
        return Some(("surprise", 0.7 + boost));
    }
    if extra.iter().any(|w| !w.is_empty() && c.contains(&core(w))) {
        return Some(("word", 0.6 + boost));
    }
    exclaim.then_some(("shout", 0.5))
}

/// The moments the words of the transcript make.
pub fn word_moments(words: &[SeqWord], extra: &[String]) -> Vec<Moment> {
    let mut sorted: Vec<&SeqWord> = words.iter().collect();
    sorted.sort_by_key(|w| w.start);
    let mut out: Vec<Moment> = Vec::new();
    let mut push =
        |at: Tick, kind: &'static str, word: &str, strength: f64| out.push(Moment { at, kind, word: Some(word.trim().to_string()), strength, loud: false });
    for (i, w) in sorted.iter().enumerate() {
        let prev = i.checked_sub(1).and_then(|p| sorted.get(p));
        if core(&w.text) == PAIR_WAY && prev.is_some_and(|p| core(&p.text) == "no" && w.start.0.saturating_sub(p.end.0) < TICKS_PER_SECOND) {
            if let Some(p) = prev {
                push(p.start, "surprise", "no way", 0.7);
            }
            continue;
        }
        match classify_word(&w.text, extra) {
            Some((kind, strength)) => push(w.start, kind, &w.text, strength),
            // a "!" of its own (a recogniser may split it off) belongs to the word before
            None if core(&w.text).is_empty() && w.text.contains(['!', '！']) => {
                if let Some(p) = prev {
                    push(p.start, "shout", &p.text, 0.5);
                }
            }
            None => {}
        }
    }
    out
}

/// Loud bursts in the 10 ms peaks `peaks` (`per_second` of them a second; picture-only windows are
/// infinite and ignored): (time, strength) where a quarter second is well above the running median.
pub fn loud_bursts(peaks: &[f32], per_second: usize) -> Vec<(Tick, f64)> {
    let per_bin = (per_second / BINS_PER_SECOND).max(1);
    let level: Vec<f32> = peaks.chunks(per_bin).map(|c| c.iter().copied().filter(|x| x.is_finite()).fold(0.0f32, f32::max)).collect();
    let mut out = Vec::new();
    let mut was_burst = false;
    let mut window: Vec<f32> = Vec::with_capacity(2 * MEDIAN_REACH + 1);
    for (i, &l) in level.iter().enumerate() {
        window.clear();
        window.extend(level.get(i.saturating_sub(MEDIAN_REACH)..(i + MEDIAN_REACH + 1).min(level.len())).unwrap_or_default());
        window.sort_by(f32::total_cmp);
        let median = window.get(window.len() / 2).copied().unwrap_or(0.0);
        let burst = l >= BURST_FLOOR && l >= median * BURST_RATIO;
        if burst && !was_burst {
            let ratio = f64::from(l / median.max(0.01));
            out.push((Tick::from_units(i64::try_from(i).unwrap_or(i64::MAX), BINS_PER_SECOND as i64), (ratio.ln() / 8f64.ln()).clamp(0.3, 1.0)));
        }
        was_burst = burst;
    }
    out
}

/// Word moments and bursts together: a burst within a second of a word joins it (the moment gets
/// stronger), the others are `loud` moments; then at least `gap` apart, the strongest first, at
/// most `max`; in time order.
pub fn select_moments(mut words: Vec<Moment>, bursts: &[(Tick, f64)], gap: Tick, max: usize) -> Vec<Moment> {
    let reach = (MERGE_SECONDS * TICKS_PER_SECOND as f64) as i64;
    let mut used = vec![false; bursts.len()];
    for m in &mut words {
        if let Some((k, _)) = bursts.iter().enumerate().find(|(_, (t, _))| (t.0 - m.at.0).abs() <= reach) {
            m.strength = (m.strength + 0.3).min(1.0);
            m.loud = true;
            if let Some(u) = used.get_mut(k) {
                *u = true;
            }
        }
    }
    let mut all = words;
    all.extend(bursts.iter().zip(&used).filter(|(_, u)| !**u).map(|((t, s), _)| Moment { at: *t, kind: "loud", word: None, strength: *s, loud: true }));
    all.sort_by(|a, b| b.strength.total_cmp(&a.strength).then(a.at.cmp(&b.at)));
    let mut picked: Vec<Moment> = Vec::new();
    for m in all {
        if picked.len() >= max.min(MAX_MOMENTS) {
            break;
        }
        if picked.iter().all(|p| (p.at.0 - m.at.0).abs() >= gap.0) {
            picked.push(m);
        }
    }
    picked.sort_by_key(|m| m.at);
    picked
}

/// The moments of the open sequence.
fn find_moments(s: &Session, o: &Opts) -> Result<Vec<Moment>> {
    let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
    let dur = q.duration();
    let words = filmcraft_edit::transcript::sequence_words(q, &s.project.transcripts);
    let wm = word_moments(&words, &o.words);
    let per_second = crate::silence::WINDOWS_PER_SECOND as usize;
    let bursts = crate::silence::mix_envelope(s).map(|p| loud_bursts(&p, per_second)).unwrap_or_default();
    let max = o.max.unwrap_or_else(|| ((dur.seconds() / SECONDS_PER_MOMENT).floor() as usize).max(1)).min(MAX_MOMENTS);
    let rate = q.settings.frame_rate;
    let gap = Tick::from_seconds_f64(o.min_gap_seconds);
    let mut out = select_moments(wm, &bursts, gap, max);
    out.retain(|m| m.at >= Tick::ZERO && m.at < dur);
    for m in &mut out {
        m.at = rate.snap(m.at);
    }
    Ok(out)
}

// ---------------------------------------------------------------------------------------------
// sounds
// ---------------------------------------------------------------------------------------------

/// The sounds a kind of moment likes, best first.
fn preferred(kind: &str) -> &'static [Sfx] {
    match kind {
        "laugh" => &[Sfx::Laugh, Sfx::Pop],
        "surprise" => &[Sfx::Boing, Sfx::Drop],
        "cheer" => &[Sfx::Ding, Sfx::Pop],
        "shout" => &[Sfx::Whoosh, Sfx::Drop],
        "loud" => &[Sfx::Drop, Sfx::Whoosh],
        _ => &[Sfx::Whoosh, Sfx::Pop],
    }
}

/// A sound file to place: its path and the project item it was imported as.
struct Sound {
    path: String,
    item: ItemId,
    len: Tick,
}

fn join(dir: &str, name: &str) -> String {
    let sep = if dir.ends_with('/') || dir.ends_with('\\') { "" } else { "/" };
    format!("{dir}{sep}{name}")
}

/// The folder the generated sounds are written to: `dir`, else beside the project, else the temp folder.
fn sfx_dir(s: &Session, o: &Opts) -> String {
    if let Some(d) = &o.dir {
        return d.clone();
    }
    match s.path.as_ref().and_then(|p| std::path::Path::new(p).parent().map(|d| d.to_string_lossy().into_owned())).filter(|d| !d.is_empty()) {
        Some(d) => join(&d, "reaction_sfx"),
        None => crate::temp_dir().join("filmcraft_reaction_sfx").to_string_lossy().into_owned(),
    }
}

/// Write the generated sound `kind` into `dir` unless the file is already there (cached by path).
fn generated_file(s: &Session, dir: &str, kind: Sfx) -> Result<String> {
    let path = join(dir, &format!("filmcraft_{}.wav", kind.name()));
    if s.services.read_range(&path, 0, 12).is_ok_and(|b| b.len() >= 12) {
        return Ok(path);
    }
    let data = sfx::wav(kind).ok_or_else(|| EngineError::Other(format!("no generated sound for {}", kind.name())))?;
    #[cfg(not(target_arch = "wasm32"))]
    let _ = std::fs::create_dir_all(dir);
    s.services.write_file(&path, &data).map_err(|e| EngineError::Other(format!("cannot write {path}: {e}")))?;
    Ok(path)
}

/// Audio files of `folder` (names, sorted).
fn folder_files(s: &Session, folder: &str) -> Result<Vec<String>> {
    let entries = match s.services.list_dir(folder) {
        Some(Ok(e)) => e,
        Some(Err(e)) => return Err(bad(CMD, format!("cannot read the folder {folder}: {e}"))),
        None => return Err(bad(CMD, "this host cannot list folders")),
    };
    let mut files: Vec<String> =
        entries.into_iter().filter(|n| n.rsplit_once('.').is_some_and(|(_, e)| SFX_EXTS.contains(&e.to_ascii_lowercase().as_str()))).collect();
    files.sort();
    if files.is_empty() {
        return Err(bad(CMD, format!("no audio files in {folder}")));
    }
    Ok(files)
}

/// Import `path` (or find it again when it is already in the project).
fn import_sound(s: &mut Session, path: &str) -> Result<Sound> {
    let r = s.execute("file.import", json!({"paths": [path]}))?;
    let item = r["items"].as_array().and_then(|a| a.first()).and_then(Value::as_u64).map(ItemId).ok_or_else(|| {
        let why = r["errors"].as_array().and_then(|a| a.first()).and_then(Value::as_str).unwrap_or("not an audio file").to_string();
        EngineError::Other(format!("sound {path}: {why}"))
    })?;
    let len = s.project.item(item).map(|i| i.duration()).unwrap_or_default();
    if len <= Tick::ZERO {
        return Err(EngineError::Other(format!("sound {path} is empty")));
    }
    Ok(Sound { path: path.to_string(), item, len })
}

/// An audio track with room for the sounds: the last empty unlocked one, else a new one.
fn sound_track(s: &mut Session) -> Result<filmcraft_project::TrackId> {
    let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
    if let Some(t) = q.audio_tracks.iter().rev().find(|t| t.items.is_empty() && !t.locked) {
        return Ok(t.id);
    }
    s.execute("sequence.addTracks", json!({"video": 0, "audio": 1}))?;
    s.active_sequence().and_then(|q| q.audio_tracks.last()).map(|t| t.id).ok_or(EngineError::NoSequence)
}

// ---------------------------------------------------------------------------------------------
// the command
// ---------------------------------------------------------------------------------------------

/// The keyframes of a punch-in around `at` (clip time) on a clip of length `len`, from `base`
/// to `peak` percent and back; `None` when the clip is too short to hold one.
fn punch_in(at: Tick, len: Tick, base: f64, peak: f64) -> Option<[Keyframe; 4]> {
    let s = |x: f64| Tick((x * TICKS_PER_SECOND as f64) as i64);
    let t0 = (at - s(ZOOM_LEAD)).max(Tick::ZERO);
    let t1 = at + s(ZOOM_RISE - ZOOM_LEAD);
    let t2 = t1 + s(ZOOM_HOLD);
    let t3 = t2 + s(ZOOM_FALL);
    let t3 = t3.min(len);
    let t2 = t2.min(t3 - Tick(1));
    let t1 = t1.min(t2 - Tick(1));
    if t1 <= t0 || t3 <= t2 || at >= len {
        return None;
    }
    let kf = |t: Tick, v: f64, i: Interpolation| {
        let mut k = Keyframe::new(t, ParamValue::Float(v));
        k.interp = i;
        k
    };
    Some([kf(t0, base, Interpolation::EaseOut), kf(t1, peak, Interpolation::Linear), kf(t2, peak, Interpolation::EaseIn), kf(t3, base, Interpolation::Linear)])
}

fn add_reactions(s: &mut Session, p: &Value) -> Result<Value> {
    let o = parse(p, CMD)?;
    let (dur, v1_locked) = {
        let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
        (q.duration(), q.video_tracks.first().is_some_and(|t| t.locked))
    };
    if dur <= Tick::ZERO {
        return Err(bad(CMD, "the sequence is empty"));
    }
    // a folder that cannot be used is an error before anything changes
    let folder = match o.sfx.then_some(o.sfx_folder.as_deref()).flatten() {
        Some(f) => Some((f.to_string(), folder_files(s, f)?)),
        None => None,
    };
    let moments = find_moments(s, &o)?;
    if moments.is_empty() {
        return Ok(json!({"moments": [], "added": {"sfx": 0, "zoom": 0, "emphasis": 0}, "skipped": ["no reaction moments found"]}));
    }
    let rate = s.sequence_rate();
    let n0 = s.history.undo.len();
    let active = s.state.active_sequence;
    let built = (|| -> Result<Value> {
        let mut skipped: Vec<String> = Vec::new();
        // ---- sound effects
        let mut sounds: std::collections::BTreeMap<String, Sound> = std::collections::BTreeMap::new();
        let mut placed: Vec<Option<(String, u64)>> = vec![None; moments.len()];
        let mut sfx_clips: Vec<u64> = Vec::new();
        let mut sfx_track = None;
        if o.sfx {
            let dir = sfx_dir(s, &o);
            let track = sound_track(s)?;
            sfx_track = Some(track.0);
            let mut round = 0usize;
            for (k, m) in moments.iter().enumerate() {
                let pref = preferred(m.kind);
                let path = match &folder {
                    Some((f, files)) => {
                        let name = sfx::pick_by_keyword(files, pref).or_else(|| {
                            round += 1;
                            files.get((round - 1) % files.len())
                        });
                        match name {
                            Some(n) => join(f, n),
                            None => continue,
                        }
                    }
                    None => match pref.iter().find(|x| sfx::GENERATED.contains(x)) {
                        Some(kind) => match generated_file(s, &dir, *kind) {
                            Ok(path) => path,
                            Err(e) => {
                                skipped.push(e.to_string());
                                continue;
                            }
                        },
                        None => continue,
                    },
                };
                if !sounds.contains_key(&path) {
                    match import_sound(s, &path) {
                        Ok(snd) => {
                            sounds.insert(path.clone(), snd);
                        }
                        Err(e) => {
                            skipped.push(e.to_string());
                            continue;
                        }
                    }
                }
                let Some(snd) = sounds.get(&path) else { continue };
                // not into the next moment's sound, not longer than a few seconds
                let next = moments.get(k + 1).map(|n| n.at - m.at).unwrap_or(dur);
                let len = rate.snap(snd.len.min(Tick::from_seconds_f64(MAX_SFX_SECONDS)).min(next)).max(rate.frame_duration());
                let ids =
                    crate::commands::place_item(s, snd.item, TimeRange::new(Tick::ZERO, len), m.at, None, Some(track), false, "Add Reaction Effects", None)?;
                if let Some(id) = ids.first() {
                    sfx_clips.push(id.0);
                    if let Some(slot) = placed.get_mut(k) {
                        *slot = Some((snd.path.clone(), id.0));
                    }
                }
            }
        }
        // ---- zoom and emphasis (one edit)
        let animated: std::collections::BTreeSet<u64> = s
            .active_sequence()
            .and_then(|q| q.video_tracks.first())
            .map(|t| {
                t.items.iter().filter(|i| i.effect("motion").and_then(|e| e.params.get("scale")).is_none_or(|sc| sc.is_animated())).map(|i| i.id.0).collect()
            })
            .unwrap_or_default();
        let sfx_db = o.sfx_db;
        let (zoom_on, emph_on, zoom_scale) = (o.zoom && !v1_locked, o.emphasis, o.zoom_scale);
        if o.zoom && v1_locked {
            skipped.push("zoom: the V1 track is locked".into());
        }
        let times: Vec<Tick> = moments.iter().map(|m| m.at).collect();
        let (zoomed, emphasised) = s.edit_sequence("Add Reaction Effects", |q, _, _| {
            for id in &sfx_clips {
                if let Some(l) = q.find_item_mut(filmcraft_project::ClipId(*id)).and_then(|(_, it)| it.effect_mut("volume")).and_then(|e| e.param_mut("level"))
                {
                    l.value = ParamValue::Float(sfx_db);
                }
            }
            let mut zoomed = vec![false; times.len()];
            if zoom_on && let Some(t) = q.video_tracks.first_mut() {
                for (k, at) in times.iter().enumerate() {
                    let Some(it) = t.items.iter_mut().find(|i| i.start <= *at && *at < i.end()) else { continue };
                    if animated.contains(&it.id.0) {
                        continue;
                    }
                    let (start, len) = (it.start, it.duration);
                    let Some(sc) = it.effect_mut("motion").and_then(|e| e.param_mut("scale")) else { continue };
                    let ParamValue::Float(base) = sc.value else { continue };
                    if !base.is_finite() || base <= 0.0 {
                        continue;
                    }
                    let Some(keys) = punch_in(*at - start, len, base, (base * zoom_scale / 100.0).min(10_000.0)) else { continue };
                    // earlier punch-ins of this call on the same clip stay; this one goes in order
                    sc.keyframes.retain(|k| k.time < keys[0].time || k.time > keys[3].time);
                    sc.keyframes.extend(keys);
                    sc.keyframes.sort_by_key(|k| k.time);
                    zoomed[k] = true;
                }
            }
            let mut emphasised = vec![false; times.len()];
            if emph_on {
                let slack = Tick((CAPTION_SLACK * TICKS_PER_SECOND as f64) as i64);
                for tr in q.caption_tracks.iter_mut().filter(|t| t.enabled && !t.locked) {
                    for (k, at) in times.iter().enumerate() {
                        if let Some(c) = tr.captions.iter_mut().find(|c| c.start - slack <= *at && *at < c.end()) {
                            c.emphasis = true;
                            if let Some(e) = emphasised.get_mut(k) {
                                *e = true;
                            }
                        }
                    }
                }
            }
            Ok((zoomed, emphasised))
        })?;
        if emph_on && !emphasised.iter().any(|e| *e) {
            skipped.push("emphasis: no caption shows at a moment (make captions first)".into());
        }
        let list: Vec<Value> = moments
            .iter()
            .enumerate()
            .map(|(k, m)| {
                json!({"at": m.at.0, "seconds": m.at.seconds(), "kind": m.kind, "word": m.word, "strength": m.strength, "loud": m.loud,
                       "sfx": placed.get(k).and_then(|x| x.as_ref()).map(|(path, clip)| json!({"path": path, "clip": clip})),
                       "zoom": zoomed.get(k).copied().unwrap_or(false), "emphasis": emphasised.get(k).copied().unwrap_or(false)})
            })
            .collect();
        Ok(json!({"moments": list,
                  "added": {"sfx": sfx_clips.len(), "zoom": zoomed.iter().filter(|z| **z).count(), "emphasis": emphasised.iter().filter(|e| **e).count(), "audioTrack": sfx_track},
                  "skipped": skipped}))
    })();
    match built {
        Ok(r) => {
            crate::clip_ops::collapse_history(s, n0, "Add Reaction Effects");
            Ok(r)
        }
        Err(e) => {
            while s.history.undo.len() > n0 {
                s.undo();
            }
            s.state.active_sequence = active;
            Err(e)
        }
    }
}
