//! Tests of [`crate::highlights`]: jump-cut zoom, automatic chapters and the highlight short, on
//! movies made with our own encoders.

use filmcraft_media::DemoScene;
use filmcraft_project::ParamValue;
use filmcraft_time::Tick;
use serde_json::json;

use super::*;
use crate::highlights::{best_window, chapter_starts};
use crate::media_test_util::{make_movie_with_audio, tmp_dir};

const SR: usize = 48_000;

/// Mono audio of `secs` seconds: a 440 Hz tone inside `sound` (seconds), silence elsewhere.
fn tone(secs: f64, sound: &[(f64, f64)]) -> Vec<f32> {
    (0..(secs * SR as f64) as usize)
        .map(|i| {
            let t = i as f64 / SR as f64;
            let on = sound.iter().any(|(a, b)| t >= *a && t < *b);
            if on { (0.4 * (t * 440.0 * std::f64::consts::TAU).sin()) as f32 } else { 0.0 }
        })
        .collect()
}

/// Three 4 s clips with one long pause each, auto-edited (pauses cut, nothing else).
fn talk_edit(name: &str) -> Session {
    let dir = tmp_dir(name);
    let audio = tone(4.0, &[(0.0, 1.0), (2.5, 3.5)]);
    let mut paths = Vec::new();
    for (n, scene) in [("a", DemoScene::OceanSunset), ("b", DemoScene::Forest), ("c", DemoScene::CityNight)] {
        let p = dir.join(format!("{n}.mov"));
        make_movie_with_audio(&p, scene, 160, 90, 96, &audio);
        paths.push(p.to_string_lossy().into_owned());
    }
    let mut s = Session::default();
    s.execute("sequence.autoEdit", json!({"media": paths, "order": "given", "transcribe": false, "transitions": false, "look": false, "zoomCuts": false}))
        .unwrap();
    s
}

fn motion(s: &Session, idx: usize) -> (f64, (f64, f64)) {
    let q = s.active_sequence().unwrap();
    let mut items: Vec<_> = q.video_tracks[0].items.iter().collect();
    items.sort_by_key(|i| i.start);
    let m = items[idx].effects.iter().find(|e| e.effect == "motion").unwrap();
    let ParamValue::Float(sc) = m.params["scale"].value else { panic!() };
    let ParamValue::Vec2(p) = m.params["position"].value else { panic!() };
    (sc, (p.x, p.y))
}

#[test]
fn every_other_jump_cut_is_pushed_in() {
    let mut s = talk_edit("hl-zoom");
    let q = s.active_sequence().unwrap();
    let mut v1: Vec<_> = q.video_tracks[0].items.iter().map(|i| (i.start, i.item)).collect();
    v1.sort();
    let n = v1.len();
    // the place of each piece in its clip's run of jump cuts: 0, 1, 2, … from where the clip starts
    let mut run = Vec::new();
    for (i, (_, item)) in v1.iter().enumerate() {
        run.push(if i > 0 && v1[i - 1].1 == *item { run[i - 1] + 1 } else { 0 });
    }
    assert!(n > 3, "the pauses were cut: {n} pieces");
    let before: Vec<_> = (0..n).map(|i| motion(&s, i)).collect();
    let r = s.execute("sequence.zoomJumpCuts", json!({"zoom": 120})).unwrap();
    let zoomed = run.iter().filter(|r| *r % 2 == 1).count();
    assert_eq!((r["cuts"].as_u64(), r["zoomed"].as_u64()), (Some(n as u64 - 3), Some(zoomed as u64)), "{r}");
    for i in 0..n {
        let (sc, pos) = motion(&s, i);
        if run[i] % 2 == 1 {
            assert!((sc - before[i].0 * 1.2).abs() < 1e-6, "{i}: {sc}");
            // zoomed towards a point a little above the centre: the picture moved down
            assert!(pos.1 > before[i].1.1, "{i}: {pos:?}");
        } else {
            assert_eq!((sc, pos), before[i], "{i}");
        }
    }
    // one undo step
    s.undo();
    let first = run.iter().position(|r| *r == 1).unwrap();
    assert_eq!(motion(&s, first), before[first]);
    // hostile values
    for bad in [json!({"zoom": 90}), json!({"zoom": "big"}), json!({"track": 9}), json!({"track": -1})] {
        assert!(s.execute("sequence.zoomJumpCuts", bad.clone()).is_err(), "{bad}");
    }
}

#[test]
fn auto_edit_zooms_talk_but_not_travel() {
    let dir = tmp_dir("hl-ae-zoom");
    let audio = tone(4.0, &[(0.0, 1.0), (2.5, 3.5)]);
    let p = dir.join("a.mov");
    make_movie_with_audio(&p, DemoScene::Forest, 160, 90, 96, &audio);
    let mut s = Session::default();
    let r = s.execute("sequence.autoEdit", json!({"media": [p.to_string_lossy()], "transcribe": false})).unwrap();
    assert!(r["steps"].as_array().unwrap().iter().any(|x| x["step"] == "zoomCuts" && x["zoomed"] == 1), "{r}");
    let r = s.execute("sequence.autoEdit", json!({"media": [p.to_string_lossy()], "transcribe": false, "style": "travel", "minSeconds": 0.5})).unwrap();
    assert!(r["steps"].as_array().unwrap().iter().all(|x| x["step"] != "zoomCuts"), "{r}");
}

#[test]
fn chapter_starts_follow_the_footage() {
    let s = |x: f64| Tick::from_seconds_f64(x);
    // changes closer than the minimum are merged; the last chapter must be long enough too
    let got = chapter_starts(s(60.0), &[s(5.0), s(20.0), s(25.0), s(40.0), s(55.0)], &[], s(10.0));
    assert_eq!(got, vec![s(0.0), s(20.0), s(40.0)]);
    // one long take: starts at the cuts nearest to even divisions
    let got = chapter_starts(s(600.0), &[], &[s(118.0), s(200.0), s(243.0), s(357.0), s(482.0)], s(10.0));
    // 5 chapters (one per two minutes): near 120, 240, 360, 480 s
    assert_eq!(got, vec![s(0.0), s(118.0), s(243.0), s(357.0), s(482.0)]);
    // too short for three chapters of the minimum: just the start
    assert_eq!(chapter_starts(s(25.0), &[], &[], s(10.0)), vec![s(0.0)]);
    assert_eq!(chapter_starts(Tick::ZERO, &[], &[], Tick::ZERO), vec![Tick::ZERO]);
}

#[test]
fn chapters_where_the_footage_changes() {
    let mut s = talk_edit("hl-chapters");
    let dir = tmp_dir("hl-chapters-out");
    let path = dir.join("chapters.txt");
    let r = s.execute("sequence.autoChapters", json!({"minSeconds": 1, "path": path.to_string_lossy()})).unwrap();
    let titles: Vec<&str> = r["chapters"].as_array().unwrap().iter().map(|c| c["title"].as_str().unwrap()).collect();
    assert_eq!(titles, ["a", "b", "c"], "{r}");
    assert!(std::fs::read_to_string(&path).unwrap().starts_with("0:00 a\n"));
    let q = s.active_sequence().unwrap();
    assert_eq!(q.markers.iter().filter(|m| m.kind == filmcraft_project::MarkerKind::Chapter).count(), 3);
    // running it again replaces them
    s.execute("sequence.autoChapters", json!({"minSeconds": 1, "firstTitle": "Intro"})).unwrap();
    let q = s.active_sequence().unwrap();
    assert_eq!(q.markers.len(), 3);
    assert_eq!(q.markers[0].name, "Intro");
    assert!(s.execute("sequence.autoChapters", json!({"minSeconds": 0})).is_err());
}

#[test]
fn best_window_finds_the_loud_part() {
    let mut v = vec![0.1; 100];
    for x in &mut v[60..80] {
        *x = 1.0;
    }
    assert_eq!(best_window(&v, 20), 60);
    assert_eq!(best_window(&v, 200), 0);
    assert_eq!(best_window(&[], 3), 0);
    assert_eq!(best_window(&v, 0), 0);
}

#[test]
fn highlight_is_the_lively_part() {
    let dir = tmp_dir("hl-highlight");
    let p = dir.join("long.mov");
    // 30 s, quiet but for 18–28 s of sound
    make_movie_with_audio(&p, DemoScene::Forest, 96, 54, 30 * 24, &tone(30.0, &[(18.0, 28.0)]));
    let mut s = Session::default();
    let item = s.execute("file.import", json!({"paths": [p.to_string_lossy()]})).unwrap()["items"][0].as_u64().unwrap();
    s.execute("file.newSequenceFromClip", json!({"items": [item]})).unwrap();
    let original = s.state.active_sequence.unwrap();
    let n0 = s.history.undo.len();
    let r = s.execute("sequence.makeHighlight", json!({"seconds": 15, "aspect": "none"})).unwrap();
    let (a, b) = (r["startSeconds"].as_f64().unwrap(), a_plus(&r));
    assert!(a <= 18.0 + 1e-6 && b >= 28.0 - 1e-6, "{r}");
    assert!((r["seconds"].as_f64().unwrap() - 15.0).abs() < 0.1, "{r}");
    let hl = s.state.active_sequence.unwrap();
    assert_ne!(hl, original);
    assert!((s.active_sequence().unwrap().duration().seconds() - 15.0).abs() < 0.1);
    // the original is untouched
    assert!((s.project.sequence(original).unwrap().duration().seconds() - 30.0).abs() < 0.1);
    assert_eq!(s.history.undo.len(), n0 + 1);
    s.undo();
    assert!(s.project.item(hl).is_none());

    // as a vertical short
    s.state.active_sequence = Some(original);
    let r = s.execute("sequence.makeHighlight", json!({"seconds": 20})).unwrap();
    let q = s.active_sequence().unwrap();
    assert!(q.settings.height > q.settings.width, "{r}");
    assert_eq!(r["output"].as_u64(), s.state.active_sequence.map(|i| i.0));

    for bad in [json!({"seconds": 5}), json!({"seconds": 999}), json!({"aspect": "16:9"}), json!({"captions": "yes"})] {
        s.state.active_sequence = Some(original);
        assert!(s.execute("sequence.makeHighlight", bad.clone()).is_err(), "{bad}");
    }
}

fn a_plus(r: &serde_json::Value) -> f64 {
    r["startSeconds"].as_f64().unwrap() + r["seconds"].as_f64().unwrap()
}

#[test]
fn auto_edit_adds_chapters_and_a_highlight() {
    let dir = tmp_dir("hl-ae-all");
    let mut paths = Vec::new();
    for (n, scene) in [("one", DemoScene::Forest), ("two", DemoScene::OceanSunset), ("three", DemoScene::CityNight)] {
        let p = dir.join(format!("{n}.mov"));
        make_movie_with_audio(&p, scene, 96, 54, 12 * 24, &tone(12.0, &[(0.0, 12.0)]));
        paths.push(p.to_string_lossy().into_owned());
    }
    let mut s = Session::default();
    let r = s
        .execute("sequence.autoEdit", json!({"media": paths, "order": "given", "transcribe": false, "chapters": true, "highlight": 15, "transitions": false}))
        .unwrap();
    let steps = r["steps"].as_array().unwrap();
    assert!(steps.iter().any(|x| x["step"] == "chapters" && x["count"] == 3), "{r}");
    assert!(steps.iter().any(|x| x["step"] == "highlight"), "{r}");
    let hl = filmcraft_project::ItemId(r["highlight"].as_u64().unwrap());
    let q = s.project.sequence(hl).unwrap();
    assert!(q.settings.height > q.settings.width && (q.duration().seconds() - 15.0).abs() < 0.2, "{r}");
    // the main edit is the open sequence again, with its chapters
    assert_eq!(s.state.active_sequence.map(|i| i.0), r["sequence"].as_u64());
    assert_eq!(s.active_sequence().unwrap().markers.len(), 3);
    // all of it is one undo step
    s.undo();
    assert!(s.project.item(hl).is_none());
    for bad in [json!({"highlight": 5}), json!({"zoomCuts": 300}), json!({"chapters": 3})] {
        let mut q = bad.clone();
        q["media"] = json!([dir.join("one.mov").to_string_lossy()]);
        assert!(s.execute("sequence.autoEdit", q).is_err(), "{bad}");
    }
}
