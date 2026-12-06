//! Tests of [`crate::auto_edit`]: Sequence ▸ Auto Edit on movies made with our own encoders
//! (tone bursts as speech, silences between them), capture-time ordering, music, the vertical
//! version and the cover image.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, SystemTime};

use filmcraft_media::DemoScene;
use filmcraft_project::{Transcript, Word};
use filmcraft_speech::FixedTranscriber;
use filmcraft_time::Tick;
use serde_json::{Value, json};

use super::*;
use crate::auto_edit::{STYLES, frame_score, style};
use crate::media_test_util::{make_movie_with_audio, tmp_dir};

const SR: usize = 48_000;
const FRAMES: i64 = 96; // 4 s at 24 fps

/// Mono 4 s: a 440 Hz tone in 0–1 s and 2.5–3.5 s, silence elsewhere (one long pause inside).
fn talk() -> Vec<f32> {
    (0..4 * SR)
        .map(|i| {
            let t = i as f64 / SR as f64;
            let on = (0.0..1.0).contains(&t) || (2.5..3.5).contains(&t);
            if on { (0.4 * (t * 440.0 * std::f64::consts::TAU).sin()) as f32 } else { 0.0 }
        })
        .collect()
}

fn set_mtime(p: &Path, unix: u64) {
    let f = std::fs::File::options().write(true).open(p).unwrap();
    f.set_modified(SystemTime::UNIX_EPOCH + Duration::from_secs(unix)).unwrap();
}

/// Three movies named a/b/c whose file dates run c, a, b.
fn footage(name: &str) -> (PathBuf, Vec<String>) {
    let dir = tmp_dir(name);
    let audio = talk();
    let mut paths = Vec::new();
    for (n, scene, when) in [("a", DemoScene::OceanSunset, 1_700_000_100), ("b", DemoScene::Forest, 1_700_000_200), ("c", DemoScene::CityNight, 1_700_000_000)]
    {
        let p = dir.join(format!("{n}.mov"));
        make_movie_with_audio(&p, scene, 160, 90, FRAMES, &audio);
        set_mtime(&p, when);
        paths.push(p.to_string_lossy().into_owned());
    }
    (dir, paths)
}

fn names_on_v1(s: &Session) -> Vec<String> {
    let q = s.active_sequence().unwrap();
    let mut v: Vec<_> = q.video_tracks[0].items.iter().map(|i| (i.start, s.project.item(i.item).unwrap().name.clone())).collect();
    v.sort();
    v.dedup_by(|a, b| a.1 == b.1);
    v.into_iter().map(|x| x.1).collect()
}

fn sources_on_v1(s: &Session) -> Vec<String> {
    let q = s.active_sequence().unwrap();
    let mut v: Vec<_> = q.video_tracks[0].items.iter().map(|i| (i.start, s.project.item(i.item).unwrap().name.clone())).collect();
    v.sort();
    v.into_iter().map(|x| x.1).collect()
}

#[test]
fn styles_use_real_transitions_and_presets() {
    assert!(STYLES.len() >= 6);
    let mut ids = std::collections::BTreeSet::new();
    for st in &STYLES {
        assert!(ids.insert(st.id), "duplicate {}", st.id);
        if let Some((e, f)) = st.transition {
            assert!(filmcraft_project::vtransition::find_transition(e, filmcraft_project::EffectKind::VideoTransition).is_some(), "{}: {e}", st.id);
            assert!(f > 0);
        }
        if let Some(l) = st.look {
            assert!(filmcraft_render::lumetri_presets::find(l).is_some(), "{}: {l}", st.id);
        }
        assert!(st.min_seconds > 0.0 && st.keep_seconds * 2.0 < st.min_seconds, "{}", st.id);
    }
    assert_eq!(style("GAME").unwrap().id, "game");
    assert!(style("nope").is_none());
    let mut s = Session::default();
    let r = s.execute("sequence.autoEditStyles", json!({})).unwrap();
    assert_eq!(r["styles"].as_array().unwrap().len(), STYLES.len());
    assert_eq!(r["default"], "talk");
}

/// Clips go in shooting order (here: the file dates), pauses are cut, transitions land only where
/// one source meets the next, the style's look is on every clip; one undo removes it all.
#[test]
fn assembles_in_capture_order_and_cuts_pauses() {
    let (_dir, paths) = footage("autoedit-order");
    let mut s = Session::default();
    let times = s.execute("media.captureTimes", json!({"paths": paths})).unwrap();
    assert!(times["clips"].as_array().unwrap().iter().all(|c| c["source"] == "file"), "{times}");
    assert_eq!(times["clips"][2]["capturedIso"], "2023-11-14T22:13:20Z");

    let undo0 = s.history.undo.len();
    let r = s.execute("sequence.autoEdit", json!({"media": paths, "style": "game", "transcribe": false})).unwrap();
    assert_eq!(names_on_v1(&s), ["c.mov", "a.mov", "b.mov"], "{r}");
    let clips: Vec<&str> = r["clips"].as_array().unwrap().iter().map(|c| c["name"].as_str().unwrap()).collect();
    assert_eq!(clips, ["c.mov", "a.mov", "b.mov"]);

    // 3 × 4 s, each with a 1.5 s pause inside and 0.5 s of silence at its end
    let secs = r["seconds"].as_f64().unwrap();
    assert!(secs < 12.0 - 3.0 && secs > 5.0, "{secs} {r}");
    let steps: Vec<&str> = r["steps"].as_array().unwrap().iter().map(|x| x["step"].as_str().unwrap()).collect();
    assert!(steps.contains(&"removeSilence") && steps.contains(&"look"), "{r}");
    assert!(r["skipped"].as_array().unwrap().iter().any(|x| x.as_str().unwrap().starts_with("captions")), "{r}");

    // a transition between c→a and a→b, none on the jump cuts inside a clip
    let q = s.active_sequence().unwrap();
    let srcs = sources_on_v1(&s);
    assert!(srcs.len() > 3, "jump cuts expected: {srcs:?}");
    let n_trans = q.video_tracks[0].transitions.len();
    let joins = srcs.windows(2).filter(|w| w[0] != w[1]).count();
    assert_eq!(joins, 2);
    assert_eq!(n_trans, joins, "{r}");
    // the look on every video clip
    assert!(q.video_tracks[0].items.iter().all(|i| i.effects.iter().any(|e| e.effect.contains("lumetri"))), "{r}");
    assert_eq!(s.state.active_sequence.and_then(|id| s.project.item(id)).map(|i| i.name.as_str()), Some("Auto Edit (Gaming)"));

    assert_eq!(s.history.undo.len(), undo0 + 1);
    assert_eq!(s.history.undo.last().unwrap().0, "Auto Edit");
    s.undo();
    assert!(s.project.items.values().all(|i| !matches!(i.kind, filmcraft_project::ItemKind::Sequence(_))));
}

#[test]
fn name_and_given_order() {
    let (_dir, paths) = footage("autoedit-names");
    let mut s = Session::default();
    s.execute("sequence.autoEdit", json!({"media": paths.clone(), "order": "name", "removeSilence": false, "transcribe": false, "look": false})).unwrap();
    assert_eq!(names_on_v1(&s), ["a.mov", "b.mov", "c.mov"]);
    let rev: Vec<String> = paths.iter().rev().cloned().collect();
    let mut s = Session::default();
    s.execute("sequence.autoEdit", json!({"media": rev, "order": "given", "removeSilence": false, "transcribe": false, "transitions": false})).unwrap();
    assert_eq!(names_on_v1(&s), ["c.mov", "b.mov", "a.mov"]);
    // nothing removed: 3 × 4 s
    assert!((s.active_sequence().unwrap().duration().seconds() - 12.0).abs() < 0.05);
    assert!(s.active_sequence().unwrap().video_tracks[0].transitions.is_empty());
}

/// With a transcript, captions are made from the words that survive the cuts and styled.
#[test]
fn captions_from_transcript() {
    let (_dir, paths) = footage("autoedit-captions");
    let mut s = Session::default();
    let mut t = Transcript { language: "ja".into(), ..Default::default() };
    let sec = Tick::from_seconds_f64;
    for (w, a, b) in [("今日", 0.1, 0.4), ("は", 0.4, 0.6), ("晴れ", 2.6, 3.0), ("です。", 3.0, 3.4)] {
        t.words.push(Word::new(w, sec(a), sec(b)));
    }
    t.normalize();
    s.transcriber = Some(Arc::new(FixedTranscriber { transcript: t, id: "fixed".into() }));
    let r = s.execute("sequence.autoEdit", json!({"media": paths, "style": "variety"})).unwrap();
    let steps: Vec<&str> = r["steps"].as_array().unwrap().iter().map(|x| x["step"].as_str().unwrap()).collect();
    assert!(steps.contains(&"transcribe") && steps.contains(&"captions"), "{r}");
    let q = s.active_sequence().unwrap();
    assert_eq!(q.caption_tracks.len(), 1, "{r}");
    let caps = &q.caption_tracks[0];
    assert!(!caps.captions.is_empty());
    // every caption lies inside the edited sequence
    assert!(caps.captions.iter().all(|c| c.start >= Tick::ZERO && c.start + c.duration <= q.duration() + s.sequence_rate().frame_duration()), "{r}");
    assert!(caps.style.outline > 0.0, "styled");
}

/// Music under the whole sequence, typed as music and ducked under the dialogue.
#[test]
fn music_fills_the_sequence_and_ducks() {
    let (dir, paths) = footage("autoedit-music");
    // 3 s of a quiet chord, much shorter than the edit: looped or remixed to fill it
    let music: Vec<f32> = (0..3 * SR)
        .flat_map(|i| {
            let t = i as f64 / SR as f64;
            let v = (0.2 * ((t * 220.0 * std::f64::consts::TAU).sin() + (t * 330.0 * std::f64::consts::TAU).sin()) / 2.0) as f32;
            [v, v]
        })
        .collect();
    let mdir = dir.join("music");
    std::fs::create_dir_all(&mdir).unwrap();
    std::fs::write(mdir.join("calm piano.wav"), crate::previews::write_wav_f32(&music, SR as u32)).unwrap();
    std::fs::write(mdir.join("travel upbeat.wav"), crate::previews::write_wav_f32(&music, SR as u32)).unwrap();
    std::fs::write(mdir.join("notes.txt"), b"not music").unwrap();

    let mut s = Session::default();
    let r = s.execute("sequence.autoEdit", json!({"media": paths, "style": "travel", "transcribe": false, "music": mdir.to_string_lossy()})).unwrap();
    let m = r["steps"].as_array().unwrap().iter().find(|x| x["step"] == "music").unwrap_or_else(|| panic!("{r}"));
    assert!(m["path"].as_str().unwrap().ends_with("travel upbeat.wav"), "keyword pick: {m}");
    let q = s.active_sequence().unwrap();
    let mt = q.audio_tracks.last().unwrap();
    assert!(!mt.items.is_empty());
    let end = mt.items.iter().map(|i| i.end()).max().unwrap();
    assert!((end - q.duration()).abs() <= s.sequence_rate().frame_duration(), "music runs to the end: {r}");
    assert!(r["steps"].as_array().unwrap().iter().any(|x| x["step"] == "mix" && x["ducked"] == true), "{r}");
    let es = s.execute("essentialSound.inspect", json!({"clips": mt.items.iter().map(|i| i.id.0).collect::<Vec<_>>()})).unwrap();
    assert!(es["clips"].as_array().unwrap().iter().all(|c| c["type"] == "Music"), "{es}");
}

/// The vertical version is the open sequence at the end, 9:16, nesting the edit.
#[test]
fn vertical_version_and_cover() {
    let (dir, paths) = footage("autoedit-vertical");
    let cover = dir.join("cover.png");
    let mut s = Session::default();
    let r = s
        .execute(
            "sequence.autoEdit",
            json!({"media": paths, "transcribe": false, "vertical": "9:16", "cover": cover.to_string_lossy(), "coverTitle": "テスト"}),
        )
        .unwrap();
    let q = s.active_sequence().unwrap();
    assert!(q.settings.height > q.settings.width, "{r}");
    assert_eq!(r["output"].as_u64(), s.state.active_sequence.map(|i| i.0));
    assert_ne!(r["output"], r["sequence"]);
    let png = std::fs::read(&cover).unwrap();
    assert_eq!(&png[1..4], b"PNG", "{r}");
    assert_eq!(r["cover"]["titled"], true, "{r}");
    // the title graphic was only for the picture
    assert!(s.active_sequence().unwrap().video_tracks.iter().all(|t| t.items.iter().all(|i| !i.name.contains("テスト"))));
}

#[test]
fn cover_prefers_a_lively_frame() {
    let flat = vec![128u8; 16 * 16 * 4];
    let mut lively = Vec::new();
    for y in 0..16 {
        for x in 0..16 {
            lively.extend_from_slice(&[(x * 16) as u8, (y * 16) as u8, if (x + y) % 2 == 0 { 255 } else { 0 }, 255]);
        }
    }
    let black = vec![0u8; 16 * 16 * 4];
    assert!(frame_score(16, 16, &lively) > frame_score(16, 16, &flat));
    assert!(frame_score(16, 16, &flat) >= frame_score(16, 16, &black));
    // hostile sizes
    assert_eq!(frame_score(0, 0, &[]), 0.0);
    assert_eq!(frame_score(100, 100, &flat), 0.0);
}

#[test]
fn hostile_parameters_are_refused_without_changes() {
    let mut s = Session::default();
    for p in [
        json!({}),
        json!({"media": []}),
        json!({"media": ["/no/such/file.mov"]}),
        json!({"media": ["x.mov"], "style": "horror"}),
        json!({"media": ["x.mov"], "order": "random"}),
        json!({"media": ["x.mov"], "thresholdDb": 5.0}),
        json!({"media": ["x.mov"], "minSeconds": f64::MAX}),
        json!({"media": ["x.mov"], "vertical": "16:9"}),
        json!({"media": ["x.mov"], "look": "Nope"}),
        json!({"media": ["x.mov"], "removeSilence": "yes"}),
        json!({"items": [u64::MAX]}),
    ] {
        let undo0 = s.history.undo.len();
        assert!(s.execute("sequence.autoEdit", p.clone()).is_err(), "{p}");
        assert_eq!(s.history.undo.len(), undo0, "{p}");
        assert!(s.project.items.values().all(|i| !matches!(i.kind, filmcraft_project::ItemKind::Sequence(_))), "{p}");
    }
    // capture times of nonsense
    let r = s.execute("media.captureTimes", json!({"paths": ["/no/such.mp4"], "items": [12345]})).unwrap();
    assert!(r["clips"].as_array().unwrap().iter().all(|c| c["source"] == "none"), "{r}");
    assert!(s.execute("sequence.makeCover", json!({})).is_err(), "no sequence");
    let _: Value = r;
}

/// An MP4 whose `mvhd` says when it was shot sorts by that, not by the file date.
#[test]
fn header_capture_time_wins_over_file_date() {
    let dir = tmp_dir("autoedit-mvhd");
    let p = dir.join("cam.mp4");
    make_movie_with_audio(&p, DemoScene::Dunes, 64, 36, 24, &talk()[..SR]);
    let mut bytes = std::fs::read(&p).unwrap();
    let at = bytes.windows(4).position(|w| w == b"mvhd").unwrap();
    let version = bytes[at + 4];
    // 2024-05-01T03:34:56Z in QuickTime seconds
    let qt = 1_714_534_496u64 + 2_082_844_800;
    if version == 1 {
        bytes[at + 8..at + 16].copy_from_slice(&qt.to_be_bytes());
    } else {
        bytes[at + 8..at + 12].copy_from_slice(&(qt as u32).to_be_bytes());
    }
    std::fs::write(&p, bytes).unwrap();
    set_mtime(&p, 1_600_000_000);
    let mut s = Session::default();
    let r = s.execute("media.captureTimes", json!({"paths": [p.to_string_lossy()]})).unwrap();
    assert_eq!(r["clips"][0]["source"], "header", "{r}");
    assert_eq!(r["clips"][0]["capturedIso"], "2024-05-01T03:34:56Z", "{r}");
}

/// Footage shot without sound (or a still) is picture, not a pause: Remove Silence used to cut a
/// video-only clip down to nothing because the mix is silent under it.
#[test]
fn clips_without_sound_survive_the_pause_cut() {
    let (dir, mut paths) = footage("autoedit-mute");
    let mute = dir.join("d_mute.mov");
    crate::media_test_util::make_movie(&mute, DemoScene::Forest, 160, 90, FRAMES);
    set_mtime(&mute, 1_700_000_300);
    paths.push(mute.to_string_lossy().into_owned());
    let mut s = Session::default();
    let r = s.execute("sequence.autoEdit", json!({"media": paths, "transcribe": false, "transitions": false})).unwrap();
    let q = s.active_sequence().unwrap();
    let rate = s.sequence_rate();
    let kept: i64 = q.video_tracks[0].items.iter().filter(|i| i.name == "d_mute.mov").map(|i| i.duration.0).sum();
    assert_eq!(Tick(kept), Tick(rate.frame_duration().0 * FRAMES), "{r}");
    // the pauses in the clips with sound were still cut
    assert!(r["steps"].as_array().unwrap().iter().any(|x| x["step"] == "removeSilence" && x["removed"].as_u64() >= Some(3)), "{r}");
}

/// `cover: true` writes the picture beside the project (or the first clip), not into some
/// per-user folder.
#[test]
fn cover_true_goes_beside_the_project() {
    let (dir, paths) = footage("autoedit-cover-default");
    let project = dir.join("trip.fcproj");
    let mut s = Session::default();
    let r = s
        .execute(
            "sequence.autoEdit",
            json!({"media": paths, "transcribe": false, "cover": true, "name": "Day 2: \"Kyoto\"", "project": project.to_string_lossy()}),
        )
        .unwrap();
    let path = PathBuf::from(r["cover"]["path"].as_str().unwrap());
    assert_eq!(path.parent(), Some(dir.as_path()), "{r}");
    assert_eq!(path.file_name().and_then(|n| n.to_str()), Some("Day 2_ _Kyoto_ cover.png"), "{r}");
    assert!(std::fs::read(&path).unwrap().starts_with(b"\x89PNG"));
}
