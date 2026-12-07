//! Who is talking when, for a multi-camera source: the transcript's speakers as camera levels.
//!
//! `multicam.autoSwitch {by: "speaker"}` uses this when the cameras share one microphone (so
//! their own audio cannot tell who is talking): the words of the transcript (the cameras' media
//! transcripts laid out in the multi-camera source sequence, else a transcript kept for the source
//! sequence itself) say who talks in every 50 ms window, and the same calm-cut rules as the audio
//! version pick the angle. The first speaker (in the order they first talk) is camera 1, the
//! second camera 2, and so on; `speakers: {"name": camera}` (camera = 1-based, shown order)
//! overrides that.
//!
//! [`publish_transcript`] also gives a multi-camera source sequence a transcript of its own (the
//! words of the cameras in the source's time), which is what the sequence transcript of an edit
//! holding the multi-camera clip reads: text-based editing, captions and retake cutting then work
//! on it like on any clip.

use std::sync::Arc;

use filmcraft_edit::transcript::sequence_words;
use filmcraft_project::{ItemId, Project, Speaker, Transcript, Word};
use filmcraft_time::{TICKS_PER_SECOND, Tick};
use serde_json::Value;

use crate::commands::bad;
use crate::{EngineError, Result, Session};

/// Level windows per second (the same 50 ms as the audio analysis).
const WINDOWS_PER_SECOND: i128 = 20;
/// Level of a camera whose speaker is talking (dB; only its difference to silence matters).
const TALKING_DB: f32 = -20.0;
/// Level of a camera whose speaker is silent.
const SILENT_DB: f32 = -120.0;
/// A pause between two words of one speaker up to this long is still talking (seconds).
const BRIDGE_SECONDS: f64 = 0.6;
/// Most words looked at.
const MAX_WORDS: usize = 2_000_000;

/// One spoken word in the source's time.
#[derive(Clone, Debug, PartialEq)]
pub struct Spoken {
    pub start: Tick,
    pub end: Tick,
    pub speaker: Option<String>,
}

/// The words of a multi-camera source sequence, in its time. The cameras' media transcripts laid
/// out in the source; when there are none, the transcript kept under the source sequence's own id.
pub fn spoken_words(project: &Project, source: ItemId) -> Vec<Spoken> {
    let Some(q) = project.sequence(source) else { return Vec::new() };
    let mut out: Vec<Spoken> =
        sequence_words(q, &project.transcripts).into_iter().take(MAX_WORDS).map(|w| Spoken { start: w.start, end: w.end, speaker: w.speaker }).collect();
    if out.is_empty()
        && let Some(t) = project.transcripts.get(&source)
    {
        out = t.words.iter().take(MAX_WORDS).map(|w| Spoken { start: w.start, end: w.end, speaker: t.speaker_name(w) }).collect();
    }
    out.sort_by_key(|w| (w.start, w.end));
    out
}

/// Speaker names in the order they first talk.
pub fn speakers_in_order(words: &[Spoken]) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for n in words.iter().filter_map(|w| w.speaker.as_ref()) {
        if !out.contains(n) {
            out.push(n.clone());
        }
    }
    out
}

/// Which camera (angle) each speaker is on: `(speaker, angle)`. `candidates` are the angles that
/// may show a speaker (shown, not the wide shot); `shown` is every shown angle in order (the
/// numbering of `overrides`, 1-based). Speakers without an override take the unused candidates in
/// order; speakers left without a camera are not shown.
pub fn assign_cameras(speakers: &[String], candidates: &[u32], shown: &[u32], overrides: Option<&Value>) -> Result<Vec<(String, u32)>> {
    const CMD: &str = "multicam.autoSwitch";
    let mut fixed: Vec<(String, u32)> = Vec::new();
    match overrides {
        None | Some(Value::Null) => {}
        Some(Value::Object(m)) => {
            for (name, v) in m {
                if !speakers.contains(name) {
                    return Err(bad(CMD, format!("`speakers`: no speaker named `{name}` (the transcript has {})", speakers.join(", "))));
                }
                let n = v.as_u64().filter(|n| *n >= 1).ok_or_else(|| bad(CMD, format!("`speakers`: camera for `{name}` must be a camera number from 1")))?;
                let angle = usize::try_from(n - 1)
                    .ok()
                    .and_then(|i| shown.get(i))
                    .copied()
                    .ok_or_else(|| bad(CMD, format!("`speakers`: no camera {n} (cameras 1-{} are shown)", shown.len())))?;
                if !candidates.contains(&angle) {
                    return Err(bad(CMD, format!("`speakers`: camera {n} is the wide shot, which shows nobody in particular")));
                }
                fixed.push((name.clone(), angle));
            }
        }
        Some(_) => return Err(bad(CMD, "`speakers` must be an object of speaker name to camera number")),
    }
    let mut free = candidates.iter().copied().filter(|a| !fixed.iter().any(|f| f.1 == *a));
    let mut out = Vec::new();
    for name in speakers {
        if let Some(f) = fixed.iter().find(|f| &f.0 == name) {
            out.push(f.clone());
        } else if let Some(a) = free.next() {
            out.push((name.clone(), a));
        }
    }
    Ok(out)
}

/// Window index of tick offset `d` from the start (floor, or ceiling with `up`), clamped to
/// `0..=windows`.
fn window_of(d: i64, up: bool, windows: usize) -> usize {
    let n = i128::from(d) * WINDOWS_PER_SECOND;
    let per = i128::from(TICKS_PER_SECOND);
    let mut w = n.div_euclid(per);
    if up && n.rem_euclid(per) != 0 {
        w += 1;
    }
    usize::try_from(w.clamp(0, windows as i128)).unwrap_or(0)
}

/// Per-camera levels, `levels[k][w]` for `angles[k]`, in `windows` windows of 50 ms from source
/// time `from`: [`TALKING_DB`] while a speaker on that camera talks (short pauses between a
/// speaker's words count as talking), else [`SILENT_DB`].
pub fn speaker_levels(words: &[Spoken], map: &[(String, u32)], angles: &[u32], from: Tick, windows: usize) -> Vec<Vec<f32>> {
    let bridge = Tick::from_seconds_f64(BRIDGE_SECONDS);
    let mut levels = vec![vec![SILENT_DB; windows]; angles.len()];
    for (name, angle) in map {
        let Some(k) = angles.iter().position(|a| a == angle) else { continue };
        let Some(row) = levels.get_mut(k) else { continue };
        let mine: Vec<&Spoken> = words.iter().filter(|w| w.speaker.as_ref() == Some(name)).collect();
        for (i, w) in mine.iter().enumerate() {
            let mut end = w.end.max(w.start);
            if let Some(n) = mine.get(i + 1)
                && n.start.0.saturating_sub(end.0) <= bridge.0
            {
                end = end.max(n.start);
            }
            let a = window_of(w.start.0.saturating_sub(from.0), false, windows);
            let b = window_of(end.0.saturating_sub(from.0), true, windows);
            for v in row.get_mut(a..b.max(a)).unwrap_or_default() {
                *v = TALKING_DB;
            }
        }
    }
    levels
}

/// A transcript of the cameras' words in the source's time (speakers by name), or None when
/// nobody talks.
pub fn source_transcript(project: &Project, source: ItemId) -> Option<Transcript> {
    let words = spoken_words(project, source);
    if words.is_empty() {
        return None;
    }
    let q = project.sequence(source)?;
    let speakers = speakers_in_order(&words);
    // the text of each word comes from the cameras' own transcripts, laid out the same way
    let texts = sequence_words(q, &project.transcripts);
    let language = texts.iter().find_map(|w| project.transcripts.get(&w.item)).map(|t| t.language.clone()).unwrap_or_default();
    let mut t = Transcript {
        language,
        source: "multicam".into(),
        speakers: speakers.iter().map(|n| Speaker { name: n.clone() }).collect(),
        words: texts
            .iter()
            .map(|w| Word {
                text: w.text.clone(),
                start: w.start,
                end: w.end,
                speaker: w.speaker.as_ref().and_then(|n| speakers.iter().position(|x| x == n)).and_then(|i| u32::try_from(i).ok()),
                confidence: w.confidence,
            })
            .collect(),
    };
    if t.words.is_empty() {
        return None;
    }
    t.normalize();
    t.check().ok()?;
    Some(t)
}

/// Keep a transcript for the multi-camera source sequence from its cameras' transcripts, unless it
/// has one already. Returns the number of words, or None when there are no words to keep.
pub fn publish_transcript(s: &mut Session, source: ItemId) -> Result<Option<usize>> {
    if s.project.transcripts.contains_key(&source) {
        return Ok(s.project.transcripts.get(&source).map(|t| t.words.len()));
    }
    let Some(t) = source_transcript(&s.project, source) else { return Ok(None) };
    let n = t.words.len();
    s.edit("Transcript for Multi-Camera Source", move |pr, _| {
        pr.transcripts.insert(source, Arc::new(t));
        Ok(())
    })?;
    Ok(Some(n))
}

/// The media item of the first camera of `source` that has audio of its own.
pub fn audio_camera(project: &Project, source: ItemId) -> Result<ItemId> {
    let q = project.sequence(source).ok_or_else(|| EngineError::Other("not a multi-camera source".into()))?;
    q.cameras()
        .cameras
        .iter()
        .find(|c| !c.audio_tracks.is_empty())
        .and_then(|c| c.source)
        .ok_or_else(|| EngineError::Other("no camera has audio to transcribe".into()))
}
