//! Auto Edit with `multicam: true`: the media are simultaneous camera angles of one recording.
//!
//! Instead of laying the clips one after the other, [`assemble`] syncs them (by audio, else by
//! timecode; `multicamSync` picks one), makes one multi-camera source sequence
//! (`clip.createMulticam`, camera 1 = the first media) and a new sequence holding one multi-camera
//! clip. [`transcribe`] transcribes the first camera with audio and keeps the words for the
//! multi-camera clip (so retakes, pauses, fillers and captions work on it as on any clip), and
//! [`switch`] cuts the angles with `multicam.autoSwitch` (`multicamBy`: `"audio"` = each camera's
//! own microphone, `"speaker"` = the transcript's speakers for cameras that share one microphone,
//! `"auto"` = by speaker when the transcript has two or more speakers, else by audio;
//! `wideCamera` and `speakers` go to it). The rest of the pipeline then runs as usual.

use filmcraft_project::ItemId;
use serde_json::{Value, json};

use crate::commands::{bad, str_p};
use crate::multicam_speech as speech;
use crate::{EngineError, Result, Session};

const CMD: &str = "sequence.autoEdit";

/// The multi-camera parameters are valid (also when `multicam` is off, so a typo is not silent).
pub(crate) fn check_params(p: &Value) -> Result<()> {
    if !matches!(str_p(p, "multicamBy").unwrap_or("auto"), "auto" | "audio" | "speaker") {
        return Err(bad(CMD, "`multicamBy` must be auto, audio or speaker"));
    }
    if !matches!(str_p(p, "multicamSync").unwrap_or("auto"), "auto" | "audio" | "timecode" | "in") {
        return Err(bad(CMD, "`multicamSync` must be auto, audio, timecode or in"));
    }
    match p.get("wideCamera") {
        None | Some(Value::Null) => {}
        Some(v) if v.as_u64().is_some_and(|n| n <= 16) => {}
        Some(_) => return Err(bad(CMD, "`wideCamera` must be a camera number from 1 to 16 (0 = none)")),
    }
    match p.get("speakers") {
        None | Some(Value::Null) => {}
        Some(Value::Object(m)) if m.values().all(|v| v.as_u64().is_some_and(|n| (1..=16).contains(&n))) => {}
        Some(_) => return Err(bad(CMD, "`speakers` must be an object of speaker name to camera number (1 to 16)")),
    }
    Ok(())
}

/// Sync `items` into a multi-camera source and open a new sequence holding it. Returns the
/// sequence, the multi-camera source and the step for the result.
pub(crate) fn assemble(s: &mut Session, items: &[u64], p: &Value, name: &str) -> Result<(ItemId, ItemId, Value)> {
    let methods: &[&str] = match str_p(p, "multicamSync").unwrap_or("auto") {
        "audio" => &["audio"],
        "timecode" => &["timecode"],
        "in" => &["in"],
        _ => &["audio", "timecode"],
    };
    let mut errors: Vec<String> = Vec::new();
    let mut made = None;
    for m in methods {
        match s.execute("clip.createMulticam", json!({"items": items, "method": m, "audio": "camera1", "name": format!("{name} Multicam")})) {
            Ok(r) => {
                made = Some((*m, r));
                break;
            }
            Err(e) => errors.push(format!("{m}: {e}")),
        }
    }
    let Some((method, r)) = made else {
        let hint = if methods.len() > 1 { " (pass `multicamSync: \"in\"` to line the starts up instead)" } else { "" };
        return Err(EngineError::Other(format!("could not sync the cameras: {}{hint}", errors.join("; "))));
    };
    let source = r["sequence"].as_u64().map(ItemId).ok_or(EngineError::NoSequence)?;
    let made = s.execute("file.newSequenceFromClip", json!({"items": [source.0]}))?;
    let seq = made["sequence"].as_u64().map(ItemId).ok_or(EngineError::NoSequence)?;
    Ok((seq, source, json!({"step": "multicamSync", "method": method, "source": source.0, "cameras": r["cameras"], "clips": r["clips"]})))
}

/// Transcribe the first camera with audio (unless the cameras have a transcript already) and keep
/// the words for the multi-camera source. None when there is nothing to report.
pub(crate) fn transcribe(s: &mut Session, source: ItemId, language: Option<&str>) -> Result<Option<Value>> {
    let mut generated = None;
    if speech::spoken_words(&s.project, source).is_empty() {
        let cam = speech::audio_camera(&s.project, source)?;
        let mut q = json!({"items": [cam.0]});
        if let Some(l) = language {
            q["language"] = json!(l);
        }
        generated = Some(s.execute("transcript.generate", q)?);
    }
    let words = speech::publish_transcript(s, source)?;
    Ok(match (generated, words) {
        (Some(r), w) => Some(json!({"step": "transcribe", "items": r["items"], "multicam": true, "words": w})),
        (None, Some(w)) => Some(json!({"step": "transcribe", "multicam": true, "words": w, "existing": true})),
        (None, None) => None,
    })
}

/// Cut the angles of the multi-camera clip of the active sequence (`multicam.autoSwitch`, finished
/// before returning, video only so the audio stays one piece).
pub(crate) fn switch(s: &mut Session, source: ItemId, p: &Value) -> Result<Value> {
    let clip = s
        .active_sequence()
        .and_then(|q| {
            q.video_tracks.iter().flat_map(|t| t.items.iter()).filter(|i| i.item == source && i.multicam.is_some()).min_by_key(|i| i.start).map(|i| i.id)
        })
        .ok_or_else(|| EngineError::Other("the multi-camera clip is not in the sequence".into()))?;
    let talkers = speech::speakers_in_order(&speech::spoken_words(&s.project, source)).len();
    let by = str_p(p, "multicamBy").unwrap_or("auto");
    let order: Vec<&str> = match by {
        "audio" => vec!["audio"],
        "speaker" => vec!["speaker"],
        _ if talkers >= 2 => vec!["speaker", "audio"],
        _ => vec!["audio", "speaker"],
    };
    let mut errors = Vec::new();
    for how in order {
        let mut q = json!({"clip": clip.0, "by": how, "wait": true, "videoOnly": true});
        if let Some(w) = p.get("wideCamera").filter(|w| !w.is_null()) {
            q["wideCamera"] = w.clone();
        }
        if how == "speaker"
            && let Some(m) = p.get("speakers").filter(|m| !m.is_null())
        {
            q["speakers"] = m.clone();
        }
        match s.execute("multicam.autoSwitch", q) {
            Ok(r) => return Ok(json!({"step": "multicamSwitch", "by": how, "switches": r["switches"], "cuts": r["cuts"]})),
            Err(e) => errors.push(format!("{how}: {e}")),
        }
    }
    Err(EngineError::Other(errors.join("; ")))
}
