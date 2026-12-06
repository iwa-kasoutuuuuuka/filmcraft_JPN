//! Finishing touches for talk, gaming and vlog edits, used by Sequence ▸ Auto Edit and on their own.
//!
//! | command | menu | what it does |
//! |---|---|---|
//! | `sequence.zoomJumpCuts` | Sequence ▸ Zoom Jump Cuts… | every other piece of a run of jump cuts (one source clip cut into pieces that follow each other) is pushed in a little, so the cuts read as a change of framing |
//! | `sequence.autoChapters` | Markers ▸ Add Chapters Automatically… | chapter markers where the footage changes (and at pauses, for one long take), titled from the transcript or the clip name; the YouTube chapter list in the result (`path` writes it) |
//! | `sequence.makeHighlight` | Sequence ▸ Make Highlight Short… | the liveliest `seconds` of the open sequence (loud, talkative, moving) as a new sequence, and by default as a vertical short of it |
//! | `sequence.makeHighlights` | Sequence ▸ Make Several Shorts… | the `count` liveliest parts that do not overlap, each as its own sequence (and short), numbered in the order they come |
//! | `sequence.addHook` | Sequence ▸ Add Opening Hook… | a copy of the liveliest `seconds` (not from the first tenth) at the very start, with everything else moved later: a teaser of what is coming |
//!
//! Each one is one undo step. The pictures and the sound are analysed, nothing is invented: the
//! zoom is Motion ▸ Scale / Position, the chapters are ordinary chapter markers, a highlight is a
//! copy of the sequence with the rest ripple-deleted and the hook is copies of its clips, all
//! editable afterwards.

use filmcraft_edit::transcript::SeqWord;
use filmcraft_project::{ItemId, ItemKind, Label, Marker, MarkerId, MarkerKind, ParamValue, Sequence, TrackItem};
use filmcraft_time::{TICKS_PER_SECOND, Tick, TimeRange};
use serde_json::{Value, json};

use crate::commands::{CommandSpec, bad, has_seq, str_p};
use crate::{EngineError, Result, Session};

const ZOOM: &str = "sequence.zoomJumpCuts";
const CHAPTERS: &str = "sequence.autoChapters";
const HIGHLIGHT: &str = "sequence.makeHighlight";
const HIGHLIGHTS: &str = "sequence.makeHighlights";
const HOOK: &str = "sequence.addHook";
/// Point the push-in zooms towards, as a fraction of the frame: centred, a little above the middle
/// (where faces usually are).
const ZOOM_FOCUS: (f64, f64) = (0.5, 0.42);
/// Most chapters made.
const MAX_CHAPTERS: usize = 60;
/// Words in a chapter title taken from the transcript.
const TITLE_WORDS: usize = 6;
/// Characters in a chapter title.
const TITLE_CHARS: usize = 40;
/// Highlight analysis: bins per second, most pictures looked at.
const BINS_PER_SECOND: i64 = 2;
const MAX_PICTURES: usize = 120;
/// Longest sequence the highlight finder looks at (3 hours).
const MAX_HIGHLIGHT_SOURCE_SECONDS: i64 = 3 * 3600;

pub(crate) fn commands() -> Vec<CommandSpec> {
    vec![
        CommandSpec {
            id: ZOOM,
            label: "Zoom Jump Cuts…",
            menu: &["Sequence"],
            shortcut: None,
            params: r#"{"zoom":f=110,"track":n=0}"#,
            enabled: has_video,
            run: zoom_jump_cuts,
            journal: true,
        },
        CommandSpec {
            id: CHAPTERS,
            label: "Add Chapters Automatically…",
            menu: &["Markers"],
            shortcut: None,
            params: r#"{"minSeconds":f=10,"replace":bool=true,"firstTitle":str?,"path":str?}"#,
            enabled: has_video,
            run: auto_chapters,
            journal: true,
        },
        CommandSpec {
            id: HIGHLIGHT,
            label: "Make Highlight Short…",
            menu: &["Sequence"],
            shortcut: None,
            params: r#"{"seconds":15..180=45,"aspect":"9:16"|"1:1"|"4:5"|"none"="9:16","captions":bool=true,"name":str?}"#,
            enabled: has_video,
            run: make_highlight,
            journal: true,
        },
        CommandSpec {
            id: HIGHLIGHTS,
            label: "Make Several Shorts…",
            menu: &["Sequence"],
            shortcut: None,
            params: r#"{"count":1..10=3,"seconds":15..180=45,"aspect":"9:16"|"1:1"|"4:5"|"none"="9:16","captions":bool=true,"name":str?}"#,
            enabled: has_video,
            run: make_highlights,
            journal: true,
        },
        CommandSpec {
            id: HOOK,
            label: "Add Opening Hook…",
            menu: &["Sequence"],
            shortcut: None,
            params: r#"{"seconds":2..15=5}"#,
            enabled: has_video,
            run: add_hook,
            journal: true,
        },
    ]
}

fn has_video(s: &Session) -> std::result::Result<(), String> {
    has_seq(s)?;
    let q = s.active_sequence().ok_or("no sequence is open")?;
    if q.video_tracks.iter().any(|t| !t.items.is_empty()) { Ok(()) } else { Err("the sequence has no video clips".into()) }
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

// ---------------------------------------------------------------------------------------------
// jump-cut zoom
// ---------------------------------------------------------------------------------------------

/// Whether `b` continues `a` as a jump cut: the same media, right after it on the timeline, but
/// from a later place in the source (a pause was cut between them). A through edit (the source
/// running on) and clips at another speed are not jump cuts.
fn is_jump_cut(a: &TrackItem, b: &TrackItem) -> bool {
    let same_speed = (a.speed - 1.0).abs() < 1e-9 && (b.speed - 1.0).abs() < 1e-9 && !a.reverse && !b.reverse;
    let touching = (b.start.0 - a.end().0).abs() <= 1;
    same_speed && touching && a.item == b.item && b.source_in.0 > a.source_in.0.saturating_add(a.duration.0).saturating_add(1)
}

/// The indices (into `items`, sorted by start) of the pieces to push in: the 2nd, 4th, … piece of
/// every run of jump cuts.
pub fn pieces_to_zoom(items: &[&TrackItem]) -> (Vec<usize>, usize) {
    let mut out = Vec::new();
    let mut cuts = 0;
    let mut in_run = 0usize;
    for (i, pair) in items.windows(2).enumerate() {
        let (Some(a), Some(b)) = (pair.first(), pair.get(1)) else { continue };
        if is_jump_cut(a, b) {
            cuts += 1;
            in_run += 1;
            if in_run % 2 == 1 {
                out.push(i + 1);
            }
        } else {
            in_run = 0;
        }
    }
    (out, cuts)
}

fn zoom_jump_cuts(s: &mut Session, p: &Value) -> Result<Value> {
    let zoom = num(p, ZOOM, "zoom", 100.5, 200.0, 110.0)?;
    let track = match p.get("track") {
        None | Some(Value::Null) => 0usize,
        Some(v) => v.as_u64().and_then(|t| usize::try_from(t).ok()).ok_or_else(|| bad(ZOOM, "`track` must be a video track index (0 = V1)"))?,
    };
    let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
    let t = q.video_tracks.get(track).ok_or_else(|| bad(ZOOM, "no such video track"))?;
    if t.locked {
        return Err(bad(ZOOM, "the track is locked"));
    }
    let (fw, fh) = (f64::from(q.settings.width), f64::from(q.settings.height));
    let mut items: Vec<&TrackItem> = t.items.iter().collect();
    items.sort_by_key(|i| i.start);
    let (picks, cuts) = pieces_to_zoom(&items);
    let ids: Vec<_> = picks.iter().filter_map(|i| items.get(*i)).map(|i| i.id).collect();
    if ids.is_empty() {
        return Ok(json!({"zoomed": 0, "cuts": cuts, "zoom": zoom}));
    }
    let k = zoom / 100.0;
    let focus = (fw * ZOOM_FOCUS.0, fh * ZOOM_FOCUS.1);
    let zoomed = s.edit_sequence("Zoom Jump Cuts", |q, _, _| {
        let mut n = 0;
        for id in &ids {
            let Some((_, it)) = q.find_item_mut(*id) else { continue };
            let Some(m) = it.effect_mut("motion") else { continue };
            // a scale someone animated is left alone
            let scaled = match m.param_mut("scale") {
                Some(sc) if sc.keyframes.is_empty() => match sc.value {
                    ParamValue::Float(v) if v.is_finite() => {
                        // rounded so 100 × 1.1 is stored as 110, not 110.00000000000001
                        sc.value = ParamValue::Float(((v * k * 1e6).round() / 1e6).min(10_000.0));
                        true
                    }
                    _ => false,
                },
                _ => false,
            };
            if !scaled {
                continue;
            }
            // zooming about the anchor moves the picture's centre; move it so the focus point stays put
            if let Some(pos) = m.param_mut("position").filter(|x| x.keyframes.is_empty())
                && let ParamValue::Vec2(v) = pos.value
                && v.x.is_finite()
                && v.y.is_finite()
            {
                pos.value = ParamValue::Vec2(filmcraft_geom::Vec2::new(focus.0 + (v.x - focus.0) * k, focus.1 + (v.y - focus.1) * k));
            }
            n += 1;
        }
        Ok(n)
    })?;
    Ok(json!({"zoomed": zoomed, "cuts": cuts, "zoom": zoom}))
}

// ---------------------------------------------------------------------------------------------
// chapters
// ---------------------------------------------------------------------------------------------

/// A chapter title from the words heard from `t` on (at most [`TITLE_WORDS`] in the first 15
/// seconds), else `fallback`.
fn title_at(words: &[SeqWord], t: Tick, fallback: &str) -> String {
    let until = t + Tick(15 * TICKS_PER_SECOND);
    let mut out = String::new();
    for w in words.iter().filter(|w| w.start >= t && w.start < until).take(TITLE_WORDS) {
        let text = w.text.trim();
        if text.is_empty() {
            continue;
        }
        // Japanese and Chinese words follow each other without spaces
        let joins = out.chars().last().is_some_and(|c| !c.is_ascii()) && text.chars().next().is_some_and(|c| !c.is_ascii());
        if !out.is_empty() && !joins {
            out.push(' ');
        }
        out.push_str(text);
    }
    let out = out.trim_end_matches([',', '、', '。', '.', ' ']).to_string();
    let out = if out.is_empty() { fallback.to_string() } else { out };
    let mut short: String = out.chars().take(TITLE_CHARS).collect();
    if out.chars().count() > TITLE_CHARS {
        short.push('…');
    }
    short
}

/// Chapter start times for a sequence of `dur`: `changes` (where the footage changes, sorted) with
/// every chapter at least `min` long; when that leaves fewer than three and the sequence is long
/// enough, more starts are added at the cuts nearest to even divisions of it (`cuts`, sorted).
pub fn chapter_starts(dur: Tick, changes: &[Tick], cuts: &[Tick], min: Tick) -> Vec<Tick> {
    let keep_spaced = |cands: &mut Vec<Tick>| {
        cands.sort();
        let mut out: Vec<Tick> = vec![Tick::ZERO];
        for c in cands.iter().copied() {
            if out.last().is_some_and(|l| c - *l >= min) && dur - c >= min {
                out.push(c);
            }
        }
        out
    };
    let mut cands: Vec<Tick> = changes.iter().copied().filter(|t| *t > Tick::ZERO && *t < dur).collect();
    let mut out = keep_spaced(&mut cands);
    if out.len() < 3 && min > Tick::ZERO && dur.0 / min.0.max(1) >= 3 {
        // one long take: about one chapter per two minutes, 3 to 12, at the nearest cut (a pause)
        let max_fit = usize::try_from(dur.0 / min.0.max(1)).unwrap_or(3);
        let n = usize::try_from((dur.0 / (120 * TICKS_PER_SECOND)).max(3)).unwrap_or(3).min(12).min(max_fit);
        for k in 1..n {
            let target = Tick(i64::try_from(i128::from(dur.0) * k as i128 / n as i128).unwrap_or(0));
            let near = cuts.iter().copied().filter(|c| (c.0 - target.0).abs() <= min.0 / 2).min_by_key(|c| (c.0 - target.0).abs());
            cands.push(near.unwrap_or(target));
        }
        out = keep_spaced(&mut cands);
    }
    out.truncate(MAX_CHAPTERS);
    out
}

fn stem(name: &str) -> String {
    match name.rsplit_once('.') {
        Some((a, ext)) if !a.is_empty() && ext.len() <= 5 => a.to_string(),
        _ => name.to_string(),
    }
}

fn auto_chapters(s: &mut Session, p: &Value) -> Result<Value> {
    let min = num(p, CHAPTERS, "minSeconds", 1.0, 3600.0, 10.0)?;
    let replace = flag(p, CHAPTERS, "replace", true)?;
    let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
    let dur = q.duration();
    if dur <= Tick::ZERO {
        return Err(bad(CHAPTERS, "the sequence is empty"));
    }
    let rate = q.settings.frame_rate;
    let mut v1: Vec<&TrackItem> = q.video_tracks.first().map(|t| t.items.iter().collect()).unwrap_or_default();
    v1.sort_by_key(|i| i.start);
    let changes: Vec<Tick> = v1
        .windows(2)
        .filter_map(|w| match (w.first(), w.get(1)) {
            (Some(a), Some(b)) if a.item != b.item => Some(b.start),
            _ => None,
        })
        .collect();
    let cuts: Vec<Tick> = v1.iter().skip(1).map(|i| i.start).collect();
    let starts = chapter_starts(dur, &changes, &cuts, Tick::from_seconds_f64(min));
    let words = filmcraft_edit::transcript::sequence_words(q, &s.project.transcripts);
    let first_title = str_p(p, "firstTitle").map(str::trim).filter(|t| !t.is_empty());
    let marks: Vec<(Tick, String)> = starts
        .iter()
        .enumerate()
        .map(|(i, t)| {
            let t = rate.snap(*t);
            let clip = v1.iter().rev().find(|c| c.start <= t).map(|c| stem(&c.name)).unwrap_or_default();
            let fallback = if clip.is_empty() { format!("Part {}", i + 1) } else { clip };
            let title = match (i, first_title) {
                (0, Some(f)) => f.to_string(),
                _ => title_at(&words, t, &fallback),
            };
            (t, title)
        })
        .collect();
    let added = marks.len();
    s.edit_sequence("Add Chapters Automatically", |q, ctx, _| {
        if replace {
            q.markers.retain(|m| m.kind != MarkerKind::Chapter);
        }
        for (t, name) in marks {
            let id = MarkerId(ctx.alloc());
            q.markers.push(Marker { id, start: t, duration: Tick::ZERO, name, comment: String::new(), kind: MarkerKind::Chapter, color: Label::Mango });
        }
        q.markers.sort_by_key(|m| m.start);
        Ok(())
    })?;
    let mut e = json!({});
    if let Some(path) = str_p(p, "path").filter(|x| !x.trim().is_empty()) {
        e["path"] = json!(path);
    }
    let mut r = s.execute("markers.exportChapters", e)?;
    r["added"] = json!(added);
    Ok(r)
}

// ---------------------------------------------------------------------------------------------
// highlight
// ---------------------------------------------------------------------------------------------

/// `v` scaled to 0..1 by its largest value (all zeros stay zeros).
fn normalized(v: &[f64]) -> Vec<f64> {
    let max = v.iter().copied().filter(|x| x.is_finite()).fold(0.0, f64::max);
    v.iter().map(|x| if max > 0.0 && x.is_finite() { (x / max).clamp(0.0, 1.0) } else { 0.0 }).collect()
}

/// The start bin of the `len`-bin window with the highest total `score`, the earliest on a tie.
pub fn best_window(score: &[f64], len: usize) -> usize {
    if len == 0 || score.len() <= len {
        return 0;
    }
    let mut sum: f64 = score.iter().take(len).sum();
    let (mut best, mut at) = (sum, 0);
    for i in len..score.len() {
        sum += score.get(i).copied().unwrap_or(0.0) - score.get(i - len).copied().unwrap_or(0.0);
        if sum > best + 1e-12 {
            best = sum;
            at = i + 1 - len;
        }
    }
    at
}

/// How lively each half second of the open sequence is: loudness of the mix, words spoken and
/// how much the picture changes (sampled), each scaled to 0..1 and weighted.
fn liveliness(s: &mut Session, bins: usize) -> Result<Vec<f64>> {
    let per_bin = (crate::silence::WINDOWS_PER_SECOND / BINS_PER_SECOND).max(1) as usize;
    // loudness: the mean of the 10 ms peaks in each bin
    let peaks = crate::silence::mix_envelope(s).unwrap_or_default();
    let loud: Vec<f64> = (0..bins)
        .map(|b| {
            let w = peaks.get(b * per_bin..((b + 1) * per_bin).min(peaks.len())).unwrap_or_default();
            if w.is_empty() { 0.0 } else { w.iter().map(|x| f64::from(x.min(1.0))).sum::<f64>() / w.len() as f64 }
        })
        .collect();
    // speech: words starting in each bin
    let mut talk = vec![0.0; bins];
    if let Some(q) = s.active_sequence() {
        for w in filmcraft_edit::transcript::sequence_words(q, &s.project.transcripts) {
            let b = usize::try_from(w.start.to_units_floor(BINS_PER_SECOND)).unwrap_or(usize::MAX);
            if let Some(x) = talk.get_mut(b) {
                *x += 1.0;
            }
        }
    }
    // picture: change between samples plus how striking each one is
    let mut moving = vec![0.0; bins];
    let samples = bins.clamp(1, MAX_PICTURES);
    let playhead0 = s.playhead();
    let mut prev: Option<Vec<u8>> = None;
    for k in 0..samples {
        let b = k * bins / samples;
        s.set_playhead(Tick::from_units(i64::try_from(b).unwrap_or(0), BINS_PER_SECOND));
        let Some(img) = s.render_program(0.1) else { continue };
        let px = img.over_black_rgba8();
        let change = prev
            .as_ref()
            .filter(|p| p.len() == px.len() && !px.is_empty())
            .map(|p| p.iter().zip(&px).map(|(a, b)| f64::from(a.abs_diff(*b))).sum::<f64>() / px.len() as f64 / 255.0);
        let score = change.unwrap_or(0.0) * 4.0 + crate::auto_edit::frame_score(img.w, img.h, &px) * 0.25;
        let end = ((k + 1) * bins / samples).max(b + 1);
        for x in moving.get_mut(b..end.min(bins)).into_iter().flatten() {
            *x = score;
        }
        prev = Some(px);
    }
    s.set_playhead(playhead0);
    let (loud, talk, moving) = (normalized(&loud), normalized(&talk), normalized(&moving));
    Ok((0..bins)
        .map(|i| 0.45 * loud.get(i).copied().unwrap_or(0.0) + 0.35 * talk.get(i).copied().unwrap_or(0.0) + 0.2 * moving.get(i).copied().unwrap_or(0.0))
        .collect())
}

/// `t` moved to the nearest of `cuts` within `reach`, else left where it is.
fn to_cut(t: Tick, cuts: &[Tick], reach: Tick) -> Tick {
    cuts.iter().copied().filter(|c| (c.0 - t.0).abs() <= reach.0).min_by_key(|c| (c.0 - t.0).abs()).unwrap_or(t)
}

/// What the highlight finders need to know about the open sequence.
struct Source {
    original: ItemId,
    name: String,
    dur: Tick,
    rate: filmcraft_time::FrameRate,
    /// Where the pictures on V1 cut (a pause cut out, or the next clip).
    cuts: Vec<Tick>,
}

fn source(s: &Session, cmd: &str) -> Result<Source> {
    let original = s.state.active_sequence.ok_or(EngineError::NoSequence)?;
    let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
    let dur = q.duration();
    if dur <= Tick::ZERO {
        return Err(bad(cmd, "the sequence is empty"));
    }
    if dur.0 / TICKS_PER_SECOND > MAX_HIGHLIGHT_SOURCE_SECONDS {
        return Err(bad(cmd, "the sequence is longer than 3 hours"));
    }
    let cuts: Vec<Tick> = q.video_tracks.first().map(|t| t.items.iter().map(|i| i.start).filter(|t| *t > Tick::ZERO).collect()).unwrap_or_default();
    let name = s.project.item(original).map(|i| i.name.clone()).unwrap_or_default();
    Ok(Source { original, name, dur, rate: q.settings.frame_rate, cuts })
}

/// Bins scored lower than any real window when they are not to be used again (or not at all).
const TAKEN: f64 = -1.0e6;

/// Up to `count` windows of `len` that do not overlap, liveliest first: (start, end, mean score).
/// Each starts and ends on a cut within `reach` where there is one. Bins before `skip` are not
/// used. A sequence no longer than `len` is one window, all of it.
fn lively_windows(s: &mut Session, src: &Source, len: Tick, count: usize, skip: Tick, reach: Tick) -> Result<Vec<(Tick, Tick, f64)>> {
    if src.dur <= len {
        return Ok(vec![(Tick::ZERO, src.dur, 1.0)]);
    }
    let bins = usize::try_from(src.dur.to_units_floor(BINS_PER_SECOND).max(1)).unwrap_or(1);
    let score = liveliness(s, bins)?;
    let len_bins = usize::try_from(len.to_units_floor(BINS_PER_SECOND)).unwrap_or(1).max(1);
    let mut masked = score.clone();
    let skip_bins = usize::try_from(skip.to_units_floor(BINS_PER_SECOND)).unwrap_or(0);
    for x in masked.iter_mut().take(skip_bins) {
        *x = TAKEN;
    }
    let mut out: Vec<(Tick, Tick, f64)> = Vec::new();
    for _ in 0..count {
        if masked.len() < len_bins {
            break;
        }
        let at = best_window(&masked, len_bins);
        let window = masked.get(at..(at + len_bins).min(masked.len())).unwrap_or_default();
        if window.is_empty() || window.iter().any(|x| *x <= TAKEN / 2.0) {
            break;
        }
        let mean = score.get(at..(at + len_bins).min(score.len())).map(|w| w.iter().sum::<f64>() / w.len().max(1) as f64).unwrap_or(0.0);
        for x in masked.iter_mut().skip(at).take(len_bins) {
            *x = TAKEN;
        }
        // start and end on cuts (pauses that were cut, or a change of clip) so no word is cut in half
        let a = src.rate.snap(to_cut(Tick::from_units(i64::try_from(at).unwrap_or(0), BINS_PER_SECOND), &src.cuts, reach)).clamp(Tick::ZERO, src.dur);
        let b = src.rate.snap(to_cut((a + len).min(src.dur), &src.cuts, reach)).clamp(a, src.dur);
        let b = if b > a { b } else { (a + len).min(src.dur) };
        // snapping may make neighbours touch, never overlap
        if b > a && out.iter().all(|(x, y, _)| b <= *x || a >= *y) {
            out.push((a, b, mean));
        }
    }
    Ok(out)
}

/// The `aspect` parameter of the highlight commands.
fn aspect_p(p: &Value, cmd: &str) -> Result<Option<&'static str>> {
    match p.get("aspect") {
        None | Some(Value::Null) => Ok(Some("9:16")),
        Some(Value::String(a)) => match a.as_str() {
            "9:16" => Ok(Some("9:16")),
            "1:1" => Ok(Some("1:1")),
            "4:5" => Ok(Some("4:5")),
            "none" => Ok(None),
            _ => Err(bad(cmd, "`aspect` must be \"9:16\", \"1:1\", \"4:5\" or \"none\"")),
        },
        Some(_) => Err(bad(cmd, "`aspect` must be \"9:16\", \"1:1\", \"4:5\" or \"none\"")),
    }
}

/// A copy of the source sequence cut down to `start..end`, opened, and made into a short when
/// `aspect` is given. Leaves the new sequence (or short) open.
fn build_highlight(s: &mut Session, src: &Source, start: Tick, end: Tick, name: &str, aspect: Option<&str>, captions: bool) -> Result<(ItemId, ItemId, Value)> {
    let original = src.original;
    let kind = s.project.item(original).map(|i| i.kind.clone()).ok_or(EngineError::NoSequence)?;
    if !matches!(kind, ItemKind::Sequence(_)) {
        return Err(EngineError::NoSequence);
    }
    let label = s.project.item(original).map(|i| i.label).unwrap_or(Label::Forest);
    let hl_name = name.to_string();
    let hl = s.edit("Make Highlight", move |pr, _| Ok(pr.add_item(&hl_name, label, kind, None)))?;
    s.execute("sequence.open", json!({"item": hl.0}))?;
    let mut cut: Vec<TimeRange> = Vec::new();
    if start > Tick::ZERO {
        cut.push(TimeRange::from_bounds(Tick::ZERO, start));
    }
    let total = s.active_sequence().map(Sequence::duration).unwrap_or(src.dur);
    if end < total {
        cut.push(TimeRange::from_bounds(end, total));
    }
    if !cut.is_empty() {
        s.edit_sequence("Make Highlight", |q, ctx, _| {
            q.markers.retain(|m| m.start >= start && m.start < end);
            Ok(filmcraft_edit::transcript::ripple_delete_ranges(q, cut, ctx))
        })?;
    }
    let mut out = hl;
    let mut short = Value::Null;
    if let Some(a) = aspect {
        let r = s.execute("sequence.makeShort", json!({"aspect": a, "removeSilence": false, "captions": captions, "name": format!("{name} {a}")}))?;
        if let Some(v) = r["sequence"].as_u64() {
            out = ItemId(v);
        }
        short = r;
    }
    Ok((hl, out, short))
}

/// Run `f` as one undo step named `label`; on an error everything it did is undone and the
/// sequence that was open is opened again.
fn one_step(s: &mut Session, label: &str, f: impl FnOnce(&mut Session) -> Result<Value>) -> Result<Value> {
    let n0 = s.history.undo.len();
    let active = s.state.active_sequence;
    match f(s) {
        Ok(r) => {
            crate::clip_ops::collapse_history(s, n0, label);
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

fn make_highlight(s: &mut Session, p: &Value) -> Result<Value> {
    let seconds = num(p, HIGHLIGHT, "seconds", 15.0, 180.0, 45.0)?;
    let aspect = aspect_p(p, HIGHLIGHT)?;
    let captions = flag(p, HIGHLIGHT, "captions", true)?;
    let src = source(s, HIGHLIGHT)?;
    let len = Tick::from_seconds_f64(seconds);
    let (start, end, score) =
        lively_windows(s, &src, len, 1, Tick::ZERO, Tick(2 * TICKS_PER_SECOND))?.first().copied().unwrap_or((Tick::ZERO, src.dur.min(len), 0.0));
    let name = str_p(p, "name").map(str::trim).filter(|n| !n.is_empty()).map(str::to_string).unwrap_or_else(|| format!("{} Highlight", src.name));
    one_step(s, "Make Highlight", |s| {
        let (hl, out, short) = build_highlight(s, &src, start, end, &name, aspect, captions)?;
        Ok(json!({"sequence": hl.0, "output": out.0, "name": name, "start": start.0, "end": end.0,
                  "startSeconds": start.seconds(), "seconds": (end - start).seconds(), "score": score, "short": short}))
    })
}

/// Most shorts `sequence.makeHighlights` makes at once.
const MAX_SHORTS: usize = 10;

fn make_highlights(s: &mut Session, p: &Value) -> Result<Value> {
    let count = num(p, HIGHLIGHTS, "count", 1.0, MAX_SHORTS as f64, 3.0)?.round() as usize;
    let seconds = num(p, HIGHLIGHTS, "seconds", 15.0, 180.0, 45.0)?;
    let aspect = aspect_p(p, HIGHLIGHTS)?;
    let captions = flag(p, HIGHLIGHTS, "captions", true)?;
    let src = source(s, HIGHLIGHTS)?;
    let len = Tick::from_seconds_f64(seconds);
    let mut windows = lively_windows(s, &src, len, count, Tick::ZERO, Tick(2 * TICKS_PER_SECOND))?;
    // numbered in the order they come in the video
    windows.sort_by_key(|w| w.0);
    let base = str_p(p, "name").map(str::trim).filter(|n| !n.is_empty()).map(str::to_string).unwrap_or_else(|| format!("{} Highlight", src.name));
    let original = src.original;
    one_step(s, "Make Highlights", |s| {
        let mut list = Vec::new();
        for (k, (start, end, score)) in windows.iter().enumerate() {
            let name = format!("{base} {}", k + 1);
            let (hl, out, _) = build_highlight(s, &src, *start, *end, &name, aspect, captions)?;
            list.push(json!({"sequence": hl.0, "output": out.0, "name": name, "start": start.0, "end": end.0,
                             "startSeconds": start.seconds(), "seconds": (*end - *start).seconds(), "score": score}));
            s.execute("sequence.open", json!({"item": original.0}))?;
        }
        Ok(json!({"count": list.len(), "asked": count, "shorts": list}))
    })
}

// ---------------------------------------------------------------------------------------------
// opening hook
// ---------------------------------------------------------------------------------------------

/// Copies of everything in `hook` (a sequence cut down to the hook) are put at the start of `q`,
/// whose contents move later by the hook's length. Chapter markers at the very start stay there,
/// so the first chapter takes the hook in.
fn prepend(q: &mut Sequence, hook: &Sequence, ctx: &mut filmcraft_edit::EditCtx) -> Tick {
    let len = hook.duration();
    for t in q.all_tracks_mut() {
        filmcraft_edit::shift_track_from(t, Tick::ZERO, len);
    }
    for ct in &mut q.caption_tracks {
        filmcraft_edit::captions::shift_from(ct, Tick::ZERO, len);
    }
    for m in &mut q.markers {
        if !(m.kind == MarkerKind::Chapter && m.start == Tick::ZERO) {
            m.start += len;
        }
    }
    let mut clips = std::collections::HashMap::new();
    let mut links = std::collections::HashMap::new();
    fn fresh(map: &mut std::collections::HashMap<u64, u64>, old: u64, ctx: &mut filmcraft_edit::EditCtx) -> u64 {
        *map.entry(old).or_insert_with(|| ctx.alloc())
    }
    for ht in hook.all_tracks() {
        let Some(t) = q.track_mut(ht.id) else { continue };
        for it in &ht.items {
            let mut c = it.clone();
            c.id = filmcraft_project::ClipId(fresh(&mut clips, it.id.0, ctx));
            c.link = it.link.map(|l| fresh(&mut links, l, ctx));
            c.group = it.group.map(|g| fresh(&mut links, g, ctx));
            t.items.push(c);
        }
        for tr in &ht.transitions {
            let mut c = tr.clone();
            c.id = filmcraft_project::TransitionId(ctx.alloc());
            c.from = tr.from.and_then(|f| clips.get(&f.0).map(|n| filmcraft_project::ClipId(*n)));
            c.to = tr.to.and_then(|f| clips.get(&f.0).map(|n| filmcraft_project::ClipId(*n)));
            if c.from.is_some() || c.to.is_some() {
                t.transitions.push(c);
            }
        }
        t.sort();
    }
    for hc in &hook.caption_tracks {
        let Some(ct) = q.caption_track_mut(hc.id) else { continue };
        for c in &hc.captions {
            let mut c = c.clone();
            c.id = filmcraft_project::ClipId(ctx.alloc());
            c.cue_id = None;
            ct.captions.push(c);
        }
        ct.sort();
    }
    len
}

fn add_hook(s: &mut Session, p: &Value) -> Result<Value> {
    let seconds = num(p, HOOK, "seconds", 2.0, 15.0, 5.0)?;
    let src = source(s, HOOK)?;
    let len = Tick::from_seconds_f64(seconds);
    if src.dur.0 < len.0.saturating_mul(4) {
        return Err(bad(HOOK, format!("the sequence is too short for a {seconds} s hook (it needs at least four times as long)")));
    }
    if s.active_sequence().is_some_and(|q| q.all_tracks().any(|t| t.locked && !t.items.is_empty()) || q.caption_tracks.iter().any(|t| t.locked)) {
        return Err(bad(HOOK, "unlock the tracks first: the whole sequence moves later"));
    }
    // not from the first tenth: the hook shows what is coming
    let skip = Tick(src.dur.0 / 10).max(len);
    let window = lively_windows(s, &src, len, 1, skip, Tick(TICKS_PER_SECOND))?;
    let (a, b, score) = window.first().copied().ok_or_else(|| bad(HOOK, "no part of the sequence stands out"))?;
    let added = s.edit_sequence("Add Opening Hook", |q, ctx, _| {
        let mut hook = q.clone();
        let total = hook.duration();
        let mut cut = vec![TimeRange::from_bounds(Tick::ZERO, a)];
        if b < total {
            cut.push(TimeRange::from_bounds(b, total));
        }
        filmcraft_edit::transcript::ripple_delete_ranges(&mut hook, cut, ctx);
        Ok(prepend(q, &hook, ctx))
    })?;
    Ok(json!({"from": a.0, "to": b.0, "fromSeconds": a.seconds(), "seconds": added.seconds(), "score": score}))
}
