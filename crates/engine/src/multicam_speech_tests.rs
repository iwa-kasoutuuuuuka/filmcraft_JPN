//! Retakes and multi-camera in Auto Edit: `multicam.autoSwitch {by: "speaker"}` on cameras that
//! share one microphone, and `sequence.autoEdit {multicam: true}`.

use filmcraft_media::DemoScene;
use filmcraft_time::TICKS_PER_SECOND;
use serde_json::{Value, json};

use super::*;
use crate::media_test_util::{make_movie_with_audio, tmp_dir};

const SR: usize = 48_000;
const FRAMES: i64 = 96; // 4 s at 24 fps

fn sec(x: f64) -> i64 {
    (x * TICKS_PER_SECOND as f64).round() as i64
}

/// A tone of `hz` at `gain` for `secs` seconds.
fn tone(secs: f64, hz: f64, gain: f32) -> Vec<f32> {
    (0..(secs * SR as f64) as usize).map(|i| gain * (i as f64 / SR as f64 * hz * std::f64::consts::TAU).sin() as f32).collect()
}

/// Two cameras on one microphone (different tones and levels, both always "talking"), imported.
fn cameras(name: &str) -> (Session, Vec<u64>) {
    let dir = tmp_dir(name);
    let files = [dir.join("a.mov"), dir.join("b.mov")];
    make_movie_with_audio(&files[0], DemoScene::OceanSunset, 160, 90, FRAMES, &tone(4.0, 220.0, 0.4));
    make_movie_with_audio(&files[1], DemoScene::CityNight, 160, 90, FRAMES, &tone(4.0, 330.0, 0.1));
    let mut s = Session::default();
    let paths: Vec<String> = files.iter().map(|p| p.to_string_lossy().into_owned()).collect();
    let r = s.execute("file.import", json!({"paths": paths})).unwrap();
    let items: Vec<u64> = r["items"].as_array().unwrap().iter().map(|v| v.as_u64().unwrap()).collect();
    (s, items)
}

/// Words of speakers A (0–2 s) and B (2–4 s), a word every half second.
fn talk_transcript(words_a: &[&str], words_b: &[&str]) -> Value {
    let mut w = Vec::new();
    for (i, t) in words_a.iter().enumerate() {
        let a = i as f64 * 0.5;
        w.push(json!({"text": t, "start": sec(a), "end": sec(a + 0.4), "speaker": 0}));
    }
    for (i, t) in words_b.iter().enumerate() {
        let a = 2.0 + i as f64 * 0.5;
        w.push(json!({"text": t, "start": sec(a), "end": sec(a + 0.4), "speaker": 1}));
    }
    json!({"language": "ja", "speakers": [{"name": "A"}, {"name": "B"}], "words": w})
}

fn plain() -> Value {
    talk_transcript(&["one", "two", "three", "four"], &["five", "six", "seven", "eight"])
}

/// An edit sequence holding one multi-camera clip of the two cameras.
fn with_multicam(name: &str, tr: Value) -> Session {
    let (mut s, items) = cameras(name);
    s.execute("transcript.set", json!({"item": items[0], "transcript": tr})).unwrap();
    s.execute("project.select", json!({"items": items})).unwrap();
    let r = s.execute("clip.createMulticam", json!({"items": items, "method": "in", "audio": "camera1"})).unwrap();
    s.execute("file.newSequenceFromClip", json!({"items": [r["sequence"]]})).unwrap();
    s
}

fn v1_angles(s: &Session) -> Vec<u32> {
    let q = s.active_sequence().unwrap();
    q.video_tracks[0].items.iter().map(|i| i.multicam.map_or(99, |m| m.angle)).collect()
}

fn cuts(r: &Value) -> Vec<(f64, u64)> {
    r["cuts"].as_array().unwrap().iter().map(|c| (c["seconds"].as_f64().unwrap(), c["angle"].as_u64().unwrap())).collect()
}

#[test]
fn cuts_follow_the_speakers_when_the_cameras_share_a_microphone() {
    let mut s = with_multicam("mcs_cuts", plain());
    // the cameras' own audio cannot tell who talks (both always sound): by speaker it can
    let r = s.execute("multicam.autoSwitch", json!({"by": "speaker", "action": "detect"})).unwrap();
    let c = cuts(&r);
    assert_eq!(c.len(), 2, "{r}");
    assert_eq!((c[0].0, c[0].1), (0.0, 0), "A talks first and is camera 1: {r}");
    assert_eq!(c[1].1, 1, "then B: {r}");
    assert!((c[1].0 - 2.0).abs() <= 0.2, "the cut is where B starts: {r}");

    // `speakers` overrides the mapping: A on camera 2, B on camera 1
    let r = s.execute("multicam.autoSwitch", json!({"by": "speaker", "action": "detect", "speakers": {"A": 2, "B": 1}})).unwrap();
    let c = cuts(&r);
    assert_eq!(c.iter().map(|x| x.1).collect::<Vec<_>>(), vec![1, 0], "{r}");

    // a minimum shot longer than the clip holds the first camera
    let r = s.execute("multicam.autoSwitch", json!({"by": "speaker", "action": "detect", "minShotSeconds": 10})).unwrap();
    assert_eq!(cuts(&r).len(), 1, "{r}");

    // applied: one undo step, the video is cut and the audio left alone
    let n = s.history.undo.len();
    s.execute("multicam.autoSwitch", json!({"by": "speaker", "wait": true, "videoOnly": true})).unwrap();
    assert_eq!(s.history.undo.len(), n + 1);
    assert_eq!(v1_angles(&s), vec![0, 1]);
    s.execute("edit.undo", json!({})).unwrap();
    assert_eq!(v1_angles(&s), vec![0]);
}

#[test]
fn both_talking_shows_the_wide_camera_and_a_short_pause_does_not_cut() {
    // three cameras: 1 and 2 on A and B, 3 wide
    let dir = tmp_dir("mcs_wide");
    let files: Vec<_> = ["a.mov", "b.mov", "c.mov"].iter().map(|f| dir.join(f)).collect();
    for (f, sc) in files.iter().zip([DemoScene::OceanSunset, DemoScene::CityNight, DemoScene::Aurora]) {
        make_movie_with_audio(f, sc, 160, 90, FRAMES, &tone(4.0, 220.0, 0.2));
    }
    let mut s = Session::default();
    let paths: Vec<String> = files.iter().map(|p| p.to_string_lossy().into_owned()).collect();
    let items: Vec<u64> = s.execute("file.import", json!({"paths": paths})).unwrap()["items"].as_array().unwrap().iter().map(|v| v.as_u64().unwrap()).collect();
    // A talks 0-1.7 s (a 0.4 s pause inside the sentence), both talk 1.7-2.5 s (words taking turns:
    // one transcript cannot overlap), B talks 2.5-4 s
    let w = |t: &str, a: f64, b: f64, sp: u32| json!({"text": t, "start": sec(a), "end": sec(b), "speaker": sp});
    let tr = json!({"language": "en", "speakers": [{"name": "A"}, {"name": "B"}], "words": [
        w("a", 0.0, 0.4, 0), w("b", 0.8, 1.2, 0), w("c", 1.5, 1.7, 0),
        w("d", 1.7, 1.9, 1), w("e", 1.9, 2.1, 0), w("f", 2.1, 2.3, 1), w("g", 2.3, 2.5, 0),
        w("h", 2.5, 3.0, 1), w("i", 3.0, 4.0, 1)]});
    s.execute("transcript.set", json!({"item": items[0], "transcript": tr})).unwrap();
    s.execute("project.select", json!({"items": items})).unwrap();
    let r = s.execute("clip.createMulticam", json!({"items": items, "method": "in", "audio": "camera1"})).unwrap();
    s.execute("file.newSequenceFromClip", json!({"items": [r["sequence"]]})).unwrap();
    let r = s.execute("multicam.autoSwitch", json!({"by": "speaker", "action": "detect", "wideCamera": 3, "minShotSeconds": 0.5})).unwrap();
    let angles: Vec<u64> = cuts(&r).iter().map(|c| c.1).collect();
    // A, then the wide shot while both talk, then B (the 0.4 s pause inside A's sentence did not cut)
    assert_eq!(angles, vec![0, 2, 1], "{r}");
}

#[test]
fn by_speaker_needs_a_transcript_and_hostile_parameters_are_refused() {
    let (mut s, items) = cameras("mcs_bad");
    s.execute("project.select", json!({"items": items})).unwrap();
    let r = s.execute("clip.createMulticam", json!({"items": items, "method": "in"})).unwrap();
    s.execute("file.newSequenceFromClip", json!({"items": [r["sequence"]]})).unwrap();
    let before = s.project.clone();
    for p in [
        json!({"by": "speaker", "wait": true}),
        json!({"by": "psychic", "wait": true}),
        json!({"speakers": {"A": 1}, "wait": true}),
        json!({"by": "speaker", "speakers": {"Nobody": 1}, "wait": true}),
        json!({"by": "speaker", "speakers": [1, 2], "wait": true}),
    ] {
        assert!(s.execute("multicam.autoSwitch", p.clone()).is_err(), "{p}");
        assert!(std::sync::Arc::ptr_eq(&before, &s.project), "{p} changed the project");
    }
    // with a transcript: unknown names, camera 0, camera 9 and the wide camera are refused
    let (mut s, items) = cameras("mcs_bad2");
    s.execute("transcript.set", json!({"item": items[0], "transcript": plain()})).unwrap();
    s.execute("project.select", json!({"items": items})).unwrap();
    let r = s.execute("clip.createMulticam", json!({"items": items, "method": "in"})).unwrap();
    s.execute("file.newSequenceFromClip", json!({"items": [r["sequence"]]})).unwrap();
    for p in [
        json!({"speakers": {"Nobody": 1}}),
        json!({"speakers": {"A": 0}}),
        json!({"speakers": {"A": 9}}),
        json!({"speakers": {"A": "x"}}),
        json!({"wideCamera": 2, "speakers": {"A": 2}}),
    ] {
        let mut q = p.clone();
        q["by"] = json!("speaker");
        q["action"] = json!("detect");
        assert!(s.execute("multicam.autoSwitch", q).is_err(), "{p}");
    }
}

#[test]
fn auto_edit_multicam_syncs_switches_by_speaker_and_cuts_retakes_in_one_undo_step() {
    let (mut s, items) = cameras("mcs_auto");
    // A restarts a sentence (今日は → 今日は京都に), then B answers
    s.execute(
        "transcript.set",
        json!({"item": items[0], "transcript": talk_transcript(&["今日は", "今日は京都に", "来ています", "ね"], &["いい", "ですね", "本当に", "そう"])}),
    )
    .unwrap();
    let n = s.history.undo.len();
    let r = s.execute("sequence.autoEdit", json!({"items": items, "multicam": true, "multicamSync": "in", "music": null})).unwrap();
    assert_eq!(s.history.undo.len(), n + 1, "one undo step: {r}");
    assert_eq!(s.history.undo.last().map(|u| u.0.as_str()), Some("Auto Edit"));
    let steps: Vec<&str> = r["steps"].as_array().unwrap().iter().map(|x| x["step"].as_str().unwrap()).collect();
    for want in ["assemble", "multicamSync", "transcribe", "multicamSwitch", "retakes", "captions"] {
        assert!(steps.contains(&want), "{want} missing in {steps:?}: {r}");
    }
    let skipped: Vec<&str> = r["skipped"].as_array().unwrap().iter().map(|x| x.as_str().unwrap()).collect();
    assert!(!skipped.iter().any(|x| x.starts_with("multicam") || x.starts_with("retakes")), "{skipped:?}");
    let switch = r["steps"].as_array().unwrap().iter().find(|x| x["step"] == "multicamSwitch").unwrap();
    assert_eq!(switch["by"], "speaker", "two speakers on one transcript: {r}");
    // the angles switched at the speaker change, and the retake was cut
    let angles = v1_angles(&s);
    assert!(angles.contains(&0) && angles.contains(&1), "{angles:?}");
    let retakes = r["steps"].as_array().unwrap().iter().find(|x| x["step"] == "retakes").unwrap();
    assert_eq!(retakes["removed"], 1, "{r}");
    assert!(r["seconds"].as_f64().unwrap() < 3.9, "the abandoned take is gone: {r}");
    s.execute("edit.undo", json!({})).unwrap();
    assert_eq!(s.history.undo.len(), n, "undo removes everything the Auto Edit did");
}

#[test]
fn auto_edit_multicam_refuses_one_clip_and_bad_parameters() {
    let (mut s, items) = cameras("mcs_auto_bad");
    let before = s.project.clone();
    for p in [
        json!({"items": [items[0]], "multicam": true}),
        json!({"items": items, "multicam": true, "multicamBy": "magic"}),
        json!({"items": items, "multicam": true, "multicamSync": "magic"}),
        json!({"items": items, "multicam": true, "wideCamera": 99}),
        json!({"items": items, "multicam": true, "speakers": {"A": 0}}),
        json!({"items": items, "multicam": "yes"}),
        json!({"items": items, "retakes": "sure"}),
    ] {
        assert!(s.execute("sequence.autoEdit", p.clone()).is_err(), "{p}");
    }
    assert!(std::sync::Arc::ptr_eq(&before, &s.project), "a refused Auto Edit changed the project");
}

#[test]
fn retakes_follow_the_style_and_are_listed_as_skipped_without_a_transcript() {
    // style defaults
    let on: Vec<&str> = auto_edit::STYLES.iter().filter(|st| st.retakes).map(|st| st.id).collect();
    assert_eq!(on, vec!["talk", "game", "variety", "unboxing"]);
    let (mut s, items) = cameras("retake_style");
    let r = s.execute("sequence.autoEditStyles", json!({})).unwrap();
    assert_eq!(r["styles"][0]["retakes"], true);
    // no speech model and no transcript: skipped, the rest still happens
    let r = s.execute("sequence.autoEdit", json!({"items": [items[0]], "transcribe": false})).unwrap();
    let skipped: Vec<&str> = r["skipped"].as_array().unwrap().iter().map(|x| x.as_str().unwrap()).collect();
    assert!(skipped.iter().any(|x| x.starts_with("retakes")), "{skipped:?}");
    // off by style or by parameter: not even mentioned
    let r = s.execute("sequence.autoEdit", json!({"items": [items[0]], "transcribe": false, "style": "cooking"})).unwrap();
    assert!(!r["skipped"].as_array().unwrap().iter().any(|x| x.as_str().unwrap().starts_with("retakes")), "{r}");
    let r = s.execute("sequence.autoEdit", json!({"items": [items[0]], "transcribe": false, "retakes": false})).unwrap();
    assert!(!r["skipped"].as_array().unwrap().iter().any(|x| x.as_str().unwrap().starts_with("retakes")), "{r}");
    // with a transcript the abandoned take goes
    s.execute("transcript.set", json!({"item": items[0], "transcript": talk_transcript(&["今日は", "えーと", "今日は京都に", "来ています"], &[])})).unwrap();
    let r = s.execute("sequence.autoEdit", json!({"items": [items[0]], "transcribe": false, "captions": false, "removeSilence": false})).unwrap();
    let retakes = r["steps"].as_array().unwrap().iter().find(|x| x["step"] == "retakes").unwrap();
    assert_eq!(retakes["removed"], 1, "{r}");
}
