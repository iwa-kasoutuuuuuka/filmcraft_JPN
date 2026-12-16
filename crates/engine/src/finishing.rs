//! More finishing touches for creator videos, used by Sequence ▸ Auto Edit and on their own.
//!
//! | command | menu | what it does |
//! |---|---|---|
//! | `sequence.addBroll` | Sequence ▸ Add B-roll Automatically… | cutaway clips (`items`, `media` paths or a `folder`) on a free video track above the talk: where a clip's file name is said in the transcript first, the rest spread evenly; video only, from the middle of each clip |
//! | `sequence.makeThumbnails` | Sequence ▸ Make Thumbnail Candidates… | the `count` most striking frames that are not near each other, each as a PNG with an optional big title (`sequence.makeCover` for each) |
//! | `captions.styleBySpeaker` | Sequence ▸ Transcript ▸ Caption Colours by Speaker… | each speaker's captions in their own colour and, with two speakers, on their own side |
//!
//! Each one that edits is one undo step; the B-roll is ordinary clips, the speaker look is the
//! caption track style, so all of it can be changed by hand afterwards.

use filmcraft_edit::transcript::SeqWord;
use filmcraft_project::{ItemId, ItemKind, TrackId};
use filmcraft_time::{TICKS_PER_SECOND, Tick, TimeRange};
use serde_json::{Value, json};

use crate::commands::{CommandSpec, bad, has_seq, str_p};
use crate::{EngineError, Result, Session};

const BROLL: &str = "sequence.addBroll";
const THUMBS: &str = "sequence.makeThumbnails";
const BY_SPEAKER: &str = "captions.styleBySpeaker";
/// Most cutaway clips one call takes.
const MAX_BROLL: usize = 200;
/// File types taken from a B-roll folder.
const BROLL_EXTS: [&str; 17] = ["mov", "mp4", "m4v", "mkv", "webm", "avi", "mxf", "mts", "m2ts", "jpg", "jpeg", "png", "tif", "tiff", "bmp", "gif", "webp"];
/// Parts of camera file names that say nothing about what is in the clip.
const NAME_NOISE: [&str; 14] = ["broll", "roll", "img", "dsc", "dji", "gopr", "gopro", "mvi", "clip", "video", "take", "scene", "shot", "pxl"];
/// Most thumbnail candidates.
const MAX_THUMBS: usize = 6;
/// Frames looked at for thumbnails.
const THUMB_SAMPLES: usize = 24;

pub(crate) fn commands() -> Vec<CommandSpec> {
    vec![
        CommandSpec {
            id: BROLL,
            label: "Add B-roll Automatically…",
            menu: &["Sequence"],
            shortcut: None,
            params: r#"{"items":[id]?,"media":[path]?,"folder":path?,"seconds":1..20=3,"every":4..120=15,"match":bool=true,"track":"V2"|id?}"#,
            enabled: has_seq,
            run: add_broll,
            journal: true,
        },
        CommandSpec {
            id: THUMBS,
            label: "Make Thumbnail Candidates…",
            menu: &["Sequence"],
            shortcut: None,
            params: r##"{"count":1..6=3,"dir":path?,"title":str?,"titleSize":px=140,"titleColor":"#rrggbb"="#ffe14d"}"##,
            enabled: has_seq,
            run: make_thumbnails,
            journal: false,
        },
        CommandSpec {
            id: BY_SPEAKER,
            label: "Caption Colours by Speaker…",
            menu: &["Sequence", "Transcript"],
            shortcut: None,
            params: r#"{"track":id?,"colors":bool=true,"sides":bool=true}"#,
            enabled: has_captions,
            run: style_by_speaker,
            journal: true,
        },
    ]
}

fn has_captions(s: &Session) -> std::result::Result<(), String> {
    has_seq(s)?;
    if s.active_sequence().is_some_and(|q| !q.caption_tracks.is_empty()) { Ok(()) } else { Err("the sequence has no caption track".into()) }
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

/// `#rrggbb` (or `#rrggbbaa`).
pub(crate) fn is_hex_colour(c: &str) -> bool {
    c.strip_prefix('#').is_some_and(|h| (h.len() == 6 || h.len() == 8) && h.chars().all(|x| x.is_ascii_hexdigit()))
}

// ---------------------------------------------------------------------------------------------
// B-roll
// ---------------------------------------------------------------------------------------------

/// The words of a file name that may be said in the video: split at anything that is not a letter
/// or digit, lower case, without numbers, one-letter words and camera prefixes
/// (`"DJI_0042 東京タワー sunset.mp4"` → `["東京タワー", "sunset"]`).
pub fn name_words(file_name: &str) -> Vec<String> {
    let stem = match file_name.rsplit_once('.') {
        Some((a, ext)) if !a.is_empty() && ext.len() <= 5 => a,
        _ => file_name,
    };
    let mut out: Vec<String> = Vec::new();
    for w in stem.split(|c: char| !c.is_alphanumeric()) {
        let w = w.to_lowercase();
        let wide = w.chars().any(filmcraft_project::transcript::is_wide);
        let long_enough = if wide { w.chars().count() >= 2 } else { w.chars().count() >= 3 };
        if long_enough && !w.chars().all(|c| c.is_ascii_digit()) && !NAME_NOISE.contains(&w.as_str()) && !out.contains(&w) {
            out.push(w);
        }
    }
    out
}

/// Where one of `keys` is first said (the start of the word it begins in), searched in the
/// transcript joined without spaces, so a Japanese name split over several recognised words
/// (東京 / タワー) is still found.
fn said_at(words: &[SeqWord], keys: &[String], free: impl Fn(Tick) -> bool) -> Option<(Tick, String)> {
    let mut text = String::new();
    let mut starts: Vec<(usize, Tick)> = Vec::with_capacity(words.len());
    for w in words {
        starts.push((text.len(), w.start));
        text.push_str(&w.text.to_lowercase());
    }
    let mut best: Option<(Tick, String)> = None;
    for k in keys {
        for (pos, _) in text.match_indices(k.as_str()) {
            let i = starts.partition_point(|(off, _)| *off <= pos).saturating_sub(1);
            let Some((_, t)) = starts.get(i) else { continue };
            if free(*t) {
                if best.as_ref().is_none_or(|(b, _)| t < b) {
                    best = Some((*t, k.clone()));
                }
                break;
            }
        }
    }
    best
}

/// The cutaway clips to use: project items, imported paths and the files of a folder (by name).
fn broll_items(s: &mut Session, p: &Value) -> Result<Vec<ItemId>> {
    let mut items: Vec<ItemId> = p.get("items").and_then(Value::as_array).map(|a| a.iter().filter_map(Value::as_u64).map(ItemId).collect()).unwrap_or_default();
    let mut paths: Vec<String> =
        p.get("media").and_then(Value::as_array).map(|a| a.iter().filter_map(Value::as_str).map(str::to_string).collect()).unwrap_or_default();
    if let Some(folder) = str_p(p, "folder").filter(|f| !f.trim().is_empty()) {
        let entries = match s.services.list_dir(folder) {
            Some(Ok(e)) => e,
            Some(Err(e)) => return Err(bad(BROLL, format!("cannot read the folder {folder}: {e}"))),
            None => return Err(bad(BROLL, "this host cannot list folders: pass `media` paths instead")),
        };
        let mut files: Vec<String> =
            entries.into_iter().filter(|n| n.rsplit_once('.').is_some_and(|(_, e)| BROLL_EXTS.contains(&e.to_ascii_lowercase().as_str()))).collect();
        files.sort();
        let sep = if folder.ends_with('/') || folder.ends_with('\\') { "" } else { "/" };
        paths.extend(files.into_iter().map(|f| format!("{folder}{sep}{f}")));
    }
    paths.truncate(MAX_BROLL);
    if !paths.is_empty() {
        let r = s.execute("file.import", json!({"paths": paths}))?;
        items.extend(r["items"].as_array().into_iter().flatten().filter_map(Value::as_u64).map(ItemId));
    }
    items.retain(|i| s.project.item(*i).is_some_and(|x| matches!(x.kind, ItemKind::Media(_)) && x.has_video()));
    items.dedup();
    items.truncate(MAX_BROLL);
    if items.is_empty() {
        return Err(bad(BROLL, "no B-roll: give `items`, `media` or a `folder` with video or picture files"));
    }
    Ok(items)
}

/// The video track the B-roll goes on: `track` if given, else the lowest one above V1 with nothing
/// on it (a new one when there is none).
fn broll_track(s: &mut Session, p: &Value) -> Result<TrackId> {
    if p.get("track").is_some_and(|v| !v.is_null()) {
        return crate::commands::dest_track_p(s, p, "track", true, BROLL)?.ok_or_else(|| bad(BROLL, "no such track"));
    }
    let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
    if let Some(t) = q.video_tracks.iter().skip(1).find(|t| t.items.is_empty() && !t.locked) {
        return Ok(t.id);
    }
    s.execute("sequence.addTracks", json!({"video": 1, "audio": 0}))?;
    s.active_sequence().and_then(|q| q.video_tracks.last()).map(|t| t.id).ok_or(EngineError::NoSequence)
}

/// A planned cutaway.
struct Cutaway {
    item: ItemId,
    at: Tick,
    len: Tick,
    said: Option<String>,
}

/// Where the cutaways go: first at the place each clip's name is said, then the rest at every
/// `every` seconds that is still free. `lens` is each item's length on the timeline.
fn plan_broll(items: &[(ItemId, Vec<String>, Tick)], words: &[SeqWord], dur: Tick, every: Tick, matching: bool) -> Vec<Cutaway> {
    let lead = Tick(2 * TICKS_PER_SECOND).min(every);
    let mut taken: Vec<TimeRange> = Vec::new();
    let fits = |taken: &[TimeRange], at: Tick, len: Tick| {
        // not over the very start or end, a second apart from the others
        let r = TimeRange::new(at, len);
        at >= lead
            && r.end() <= dur - Tick(TICKS_PER_SECOND).min(dur)
            && taken.iter().all(|t| !TimeRange::new(t.start - Tick(TICKS_PER_SECOND), t.duration + Tick(2 * TICKS_PER_SECOND)).overlaps(&r))
    };
    let mut out: Vec<Cutaway> = Vec::new();
    let mut left: Vec<&(ItemId, Vec<String>, Tick)> = Vec::new();
    for it in items {
        let hit = if matching && !it.1.is_empty() { said_at(words, &it.1, |t| fits(&taken, t, it.2)) } else { None };
        match hit {
            Some((at, key)) => {
                taken.push(TimeRange::new(at, it.2));
                out.push(Cutaway { item: it.0, at, len: it.2, said: Some(key) });
            }
            None => left.push(it),
        }
    }
    let mut k: i64 = 1;
    for it in left {
        // the next free slot on the grid
        loop {
            let at = Tick(every.0.saturating_mul(k));
            if at >= dur {
                return out;
            }
            k += 1;
            if fits(&taken, at, it.2) {
                taken.push(TimeRange::new(at, it.2));
                out.push(Cutaway { item: it.0, at, len: it.2, said: None });
                break;
            }
        }
    }
    out.sort_by_key(|c| c.at);
    out
}

fn add_broll(s: &mut Session, p: &Value) -> Result<Value> {
    let seconds = num(p, BROLL, "seconds", 1.0, 20.0, 3.0)?;
    let every = num(p, BROLL, "every", 4.0, 120.0, 15.0)?;
    let matching = flag(p, BROLL, "match", true)?;
    let dur = s.active_sequence().map(|q| q.duration()).ok_or(EngineError::NoSequence)?;
    if dur <= Tick::ZERO {
        return Err(bad(BROLL, "the sequence is empty"));
    }
    let n0 = s.history.undo.len();
    let active = s.state.active_sequence;
    let built = (|| -> Result<Value> {
        let items = broll_items(s, p)?;
        let track = broll_track(s, p)?;
        let rate = s.sequence_rate();
        let want = rate.snap(Tick::from_seconds_f64(seconds));
        let list: Vec<(ItemId, Vec<String>, Tick)> = items
            .iter()
            .filter_map(|id| {
                let it = s.project.item(*id)?;
                let len = match it.duration() {
                    d if d > Tick::ZERO => d.min(want),
                    _ => want,
                };
                Some((*id, name_words(&it.name), len))
            })
            .collect();
        let words = s.active_sequence().map(|q| filmcraft_edit::transcript::sequence_words(q, &s.project.transcripts)).unwrap_or_default();
        let plan = plan_broll(&list, &words, dur, Tick::from_seconds_f64(every), matching);
        let mut placed = Vec::new();
        for c in &plan {
            let full = s.project.item(c.item).map(|i| i.duration()).unwrap_or_default();
            // from the middle of the clip, where it is most likely to be steady
            let src_in = if full > c.len { rate.snap(Tick((full.0 - c.len.0) / 2)) } else { Tick::ZERO };
            let at = rate.snap(c.at);
            let ids = crate::commands::place_item(s, c.item, TimeRange::new(src_in, c.len), at, Some(track), None, false, "Add B-roll", None)?;
            let name = s.project.item(c.item).map(|i| i.name.clone()).unwrap_or_default();
            placed.push(json!({"item": c.item.0, "name": name, "clips": ids.iter().map(|x| x.0).collect::<Vec<_>>(), "start": at.0,
                               "startSeconds": at.seconds(), "seconds": c.len.seconds(), "said": c.said}));
        }
        Ok(json!({"track": track.0, "placed": placed.len(), "available": items.len(), "clips": placed}))
    })();
    match built {
        Ok(r) => {
            crate::clip_ops::collapse_history(s, n0, "Add B-roll");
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

// ---------------------------------------------------------------------------------------------
// thumbnails
// ---------------------------------------------------------------------------------------------

/// The `count` best of `scored` (time, score), no two closer than `gap`, best first.
pub fn spread_best(scored: &[(Tick, f64)], count: usize, gap: Tick) -> Vec<(Tick, f64)> {
    let mut by_score: Vec<(Tick, f64)> = scored.iter().copied().filter(|(_, v)| v.is_finite()).collect();
    by_score.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
    let mut out: Vec<(Tick, f64)> = Vec::new();
    for (t, v) in by_score {
        if out.len() >= count {
            break;
        }
        if out.iter().all(|(o, _)| (o.0 - t.0).abs() >= gap.0) {
            out.push((t, v));
        }
    }
    out
}

fn make_thumbnails(s: &mut Session, p: &Value) -> Result<Value> {
    let count = num(p, THUMBS, "count", 1.0, MAX_THUMBS as f64, 3.0)?.round() as usize;
    let size = num(p, THUMBS, "titleSize", 8.0, 1000.0, 140.0)?;
    let colour = str_p(p, "titleColor").unwrap_or("#ffe14d");
    if !is_hex_colour(colour) {
        return Err(bad(THUMBS, "`titleColor` must be #rrggbb"));
    }
    let seq = s.state.active_sequence.ok_or(EngineError::NoSequence)?;
    let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
    let dur = q.duration();
    if dur <= Tick::ZERO {
        return Err(bad(THUMBS, "the sequence is empty"));
    }
    let first_clip = q.video_tracks.first().and_then(|t| t.items.iter().min_by_key(|i| i.start)).map(|i| i.item);
    let seq_name = s.project.item(seq).map(|i| i.name.clone()).unwrap_or_else(|| "Sequence".into());
    // the folder: `dir`, else beside the project, else beside the first clip
    let dir = match str_p(p, "dir").filter(|d| !d.trim().is_empty()) {
        Some(d) => Some(d.to_string()),
        None => s.path.as_ref().and_then(|pp| std::path::Path::new(pp).parent().map(|d| d.to_string_lossy().into_owned())).or_else(|| {
            first_clip.and_then(|i| crate::auto_edit::item_path(s, i)).and_then(|f| std::path::Path::new(&f).parent().map(|d| d.to_string_lossy().into_owned()))
        }),
    };
    let playhead0 = s.playhead();
    let mut scored = Vec::with_capacity(THUMB_SAMPLES);
    for k in 0..THUMB_SAMPLES {
        // the middle 90 %, away from fades at the ends
        let t = Tick((dur.0 as f64 * (0.05 + 0.9 * (k as f64 + 0.5) / THUMB_SAMPLES as f64)) as i64);
        s.set_playhead(t);
        let Some(img) = s.render_program(0.25) else { continue };
        scored.push((s.playhead(), crate::auto_edit::frame_score(img.w, img.h, &img.over_black_rgba8())));
    }
    s.set_playhead(playhead0);
    let picks = spread_best(&scored, count, Tick(dur.0 / (count as i64 * 3).max(1)));
    let mut out = Vec::new();
    for (k, (t, score)) in picks.iter().enumerate() {
        let mut q = json!({"time": t.0, "titleSize": size, "titleColor": colour});
        if let Some(title) = str_p(p, "title").filter(|x| !x.trim().is_empty()) {
            q["title"] = json!(title);
        }
        if let Some(d) = &dir {
            let file = format!("{} thumbnail {}.png", crate::auto_edit::file_safe(&seq_name), k + 1);
            q["path"] = json!(std::path::Path::new(d).join(file).to_string_lossy());
        }
        let r = crate::auto_edit::make_cover(s, &q)?;
        out.push(json!({"path": r["path"], "time": t.0, "seconds": t.seconds(), "score": score, "titled": r["titled"]}));
    }
    Ok(json!({"count": out.len(), "thumbnails": out}))
}

// ---------------------------------------------------------------------------------------------
// captions by speaker
// ---------------------------------------------------------------------------------------------

fn style_by_speaker(s: &mut Session, p: &Value) -> Result<Value> {
    let colors = flag(p, BY_SPEAKER, "colors", true)?;
    let sides = flag(p, BY_SPEAKER, "sides", true)?;
    let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
    let tracks: Vec<TrackId> = match p.get("track") {
        None | Some(Value::Null) => q.caption_tracks.iter().map(|t| t.id).collect(),
        Some(v) => {
            let id = v.as_u64().map(TrackId).ok_or_else(|| bad(BY_SPEAKER, "`track` must be a caption track id"))?;
            if !q.caption_tracks.iter().any(|t| t.id == id) {
                return Err(bad(BY_SPEAKER, "no such caption track"));
            }
            vec![id]
        }
    };
    if tracks.is_empty() {
        return Err(bad(BY_SPEAKER, "the sequence has no caption track"));
    }
    if q.caption_tracks.iter().any(|t| tracks.contains(&t.id) && t.locked) {
        return Err(bad(BY_SPEAKER, "the caption track is locked"));
    }
    let speakers = s.edit_sequence("Caption Colours by Speaker", |q, _, _| {
        let mut out = Vec::new();
        for t in q.caption_tracks.iter_mut().filter(|t| tracks.contains(&t.id)) {
            t.style.speaker_colors = colors;
            t.style.speaker_sides = sides;
            out.push(json!({"track": t.id.0, "speakers": t.speakers()}));
        }
        Ok(out)
    })?;
    Ok(json!({"tracks": speakers}))
}
