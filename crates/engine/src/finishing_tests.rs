//! Tests of [`crate::finishing`] (B-roll, thumbnails, captions by speaker), of karaoke captions
//! from a transcript and of the new Auto Edit steps, on movies made with our own encoders.

use filmcraft_media::DemoScene;
use filmcraft_time::{TICKS_PER_SECOND, Tick};
use serde_json::json;

use super::*;
use crate::finishing::{name_words, spread_best};
use crate::media_test_util::{make_movie, make_movie_with_audio, tmp_dir};

const SR: usize = 48_000;

fn tone(secs: f64, sound: &[(f64, f64)]) -> Vec<f32> {
    (0..(secs * SR as f64) as usize)
        .map(|i| {
            let t = i as f64 / SR as f64;
            let on = sound.iter().any(|(a, b)| t >= *a && t < *b);
            if on { (0.4 * (t * 440.0 * std::f64::consts::TAU).sin()) as f32 } else { 0.0 }
        })
        .collect()
}

fn sec(x: f64) -> i64 {
    (x * TICKS_PER_SECOND as f64).round() as i64
}

/// A sequence of one `secs`-second talking clip with sound throughout, transcribed with `words`
/// (text, start seconds, speaker).
fn talk(name: &str, secs: i64, words: &[(&str, f64, u32)]) -> (Session, filmcraft_project::ItemId) {
    let dir = tmp_dir(name);
    let p = dir.join("talk.mov");
    make_movie_with_audio(&p, DemoScene::Forest, 96, 54, secs * 24, &tone(secs as f64, &[(0.0, secs as f64)]));
    let mut s = Session::default();
    let item = s.execute("file.import", json!({"paths": [p.to_string_lossy()]})).unwrap()["items"][0].as_u64().unwrap();
    let w: Vec<_> = words.iter().map(|(t, a, sp)| json!({"text": t, "start": sec(*a), "end": sec(*a + 0.4), "speaker": sp})).collect();
    s.execute("transcript.set", json!({"item": item, "transcript": {"language": "en", "words": w}})).unwrap();
    s.execute("file.newSequenceFromClip", json!({"items": [item]})).unwrap();
    (s, filmcraft_project::ItemId(item))
}

#[test]
fn karaoke_captions_from_the_transcript() {
    let (mut s, _) = talk("fin-karaoke", 6, &[("Hello", 0.5, 0), ("there", 1.0, 0), ("friend", 1.5, 0)]);
    let r = s.execute("transcript.createCaptions", json!({"karaoke": true})).unwrap();
    assert_eq!(r["captions"], 1);
    let q = s.active_sequence().unwrap();
    let t = &q.caption_tracks[0];
    assert!(t.style.karaoke);
    let c = &t.captions[0];
    assert_eq!(c.words.iter().map(|w| w.text.as_str()).collect::<Vec<_>>(), ["Hello", "there", "friend"]);
    // timings from the caption's start
    assert_eq!(c.words[0].at, Tick::ZERO.max(Tick(sec(0.5)) - c.start));
    assert_eq!(c.active_word(c.start + Tick(sec(0.6))), Some(1));
    assert_eq!(c.active_word(c.start - Tick(1)), None);
    // the word timings survive a save and load
    let back = filmcraft_format::decode(&filmcraft_format::encode(&s.project, true)).unwrap();
    let q2 = back.project.sequence(s.state.active_sequence.unwrap()).unwrap();
    assert_eq!(q2.caption_tracks[0].captions[0].words.len(), 3);
    // the style switch
    s.execute("captions.setStyle", json!({"track": t.id.0, "karaoke": false, "highlightColor": "#ff0000"})).unwrap();
    let st = &s.active_sequence().unwrap().caption_tracks[0].style;
    assert!(!st.karaoke && st.highlight_color == [255, 0, 0, 255]);
    assert!(s.execute("transcript.createCaptions", json!({"karaoke": "yes"})).is_err());
}

#[test]
fn caption_colours_and_sides_by_speaker() {
    let (mut s, _) = talk("fin-speakers", 8, &[("Hi", 0.5, 0), ("there.", 0.9, 0), ("Hello", 3.0, 1), ("back.", 3.4, 1)]);
    assert!(s.execute("captions.styleBySpeaker", json!({})).is_err(), "no caption track yet");
    s.execute("transcript.createCaptions", json!({})).unwrap();
    let n0 = s.history.undo.len();
    let r = s.execute("captions.styleBySpeaker", json!({})).unwrap();
    assert_eq!(r["tracks"][0]["speakers"].as_array().unwrap().len(), 2, "{r}");
    let st = &s.active_sequence().unwrap().caption_tracks[0].style;
    assert!(st.speaker_colors && st.speaker_sides);
    assert_eq!(s.history.undo.len(), n0 + 1);
    s.execute("captions.styleBySpeaker", json!({"sides": false})).unwrap();
    assert!(!s.active_sequence().unwrap().caption_tracks[0].style.speaker_sides);
    for bad in [json!({"track": 12345}), json!({"track": "C1x"}), json!({"colors": 1})] {
        assert!(s.execute("captions.styleBySpeaker", bad.clone()).is_err(), "{bad}");
    }
}

#[test]
fn file_name_words() {
    assert_eq!(name_words("DJI_0042 東京タワー sunset.mp4"), ["東京タワー", "sunset"]);
    assert_eq!(name_words("IMG_1234.JPG"), Vec::<String>::new());
    assert_eq!(name_words("b-roll_Coffee-Beans.mov"), ["coffee", "beans"]);
    assert_eq!(name_words(""), Vec::<String>::new());
    assert_eq!(name_words("海.mov"), Vec::<String>::new(), "one wide letter is too little to match on");
}

#[test]
fn broll_goes_where_it_is_said() {
    let (mut s, _) = talk("fin-broll", 30, &[("We", 11.6, 0), ("saw", 11.8, 0), ("the", 12.0, 0), ("Sunset", 12.2, 0), ("東京", 20.0, 0), ("タワー", 20.3, 0)]);
    let dir = tmp_dir("fin-broll-clips");
    let mut paths = Vec::new();
    for (n, scene) in [("forest walk.mov", DemoScene::Forest), ("sunset.mov", DemoScene::OceanSunset), ("DJI_0001 東京タワー.mov", DemoScene::CityNight)] {
        let p = dir.join(n);
        make_movie(&p, scene, 96, 54, 5 * 24);
        paths.push(p.to_string_lossy().into_owned());
    }
    let tracks0 = s.active_sequence().unwrap().video_tracks.len();
    let audio0: usize = s.active_sequence().unwrap().audio_tracks.iter().map(|t| t.items.len()).sum();
    let n0 = s.history.undo.len();
    let r = s.execute("sequence.addBroll", json!({"media": paths, "seconds": 3, "every": 8})).unwrap();
    assert_eq!(r["placed"], 3, "{r}");
    let clips = r["clips"].as_array().unwrap();
    let find = |name: &str| clips.iter().find(|c| c["name"].as_str().unwrap().contains(name)).unwrap();
    // said at 12.2 s and 20 s (where the word starts)
    assert!((find("sunset")["startSeconds"].as_f64().unwrap() - 12.2).abs() < 0.05, "{r}");
    assert_eq!(find("sunset")["said"], "sunset");
    assert!((find("東京")["startSeconds"].as_f64().unwrap() - 20.0).abs() < 0.05, "{r}");
    // the other one on the grid, clear of them
    let forest = find("forest")["startSeconds"].as_f64().unwrap();
    assert!((forest - 8.0).abs() < 0.05, "{r}");
    let q = s.active_sequence().unwrap();
    assert_eq!(q.video_tracks.len(), tracks0 + 1, "a new V2");
    let v2 = &q.video_tracks[1];
    assert_eq!(v2.items.len(), 3);
    assert!(v2.items.iter().all(|i| (i.duration.seconds() - 3.0).abs() < 0.05));
    // from the middle of each 5 s clip
    assert!(v2.items.iter().all(|i| (i.source_in.seconds() - 1.0).abs() < 0.05), "{:?}", v2.items.iter().map(|i| i.source_in.seconds()).collect::<Vec<_>>());
    // video only
    let audio: usize = q.audio_tracks.iter().map(|t| t.items.len()).sum();
    assert_eq!(audio, audio0);
    // one undo step takes it all away, the track too
    assert_eq!(s.history.undo.len(), n0 + 1);
    s.undo();
    assert_eq!(s.active_sequence().unwrap().video_tracks.len(), tracks0);
    // without matching, all on the grid
    let r = s.execute("sequence.addBroll", json!({"media": paths, "every": 8, "match": false})).unwrap();
    let starts: Vec<f64> = r["clips"].as_array().unwrap().iter().map(|c| c["startSeconds"].as_f64().unwrap()).collect();
    assert_eq!(starts.iter().map(|x| x.round() as i64).collect::<Vec<_>>(), [8, 16, 24], "{r}");
    // a folder works too
    s.undo();
    let r = s.execute("sequence.addBroll", json!({"folder": dir.to_string_lossy()})).unwrap();
    assert_eq!(r["available"], 3, "{r}");
    for bad in [
        json!({}),
        json!({"media": ["/no/such/file.mov"]}),
        json!({"folder": "/no/such/folder"}),
        json!({"media": paths, "seconds": 0}),
        json!({"media": paths, "every": 1e9}),
    ] {
        let before = s.history.undo.len();
        assert!(s.execute("sequence.addBroll", bad.clone()).is_err(), "{bad}");
        assert_eq!(s.history.undo.len(), before, "nothing left behind: {bad}");
    }
}

#[test]
fn spread_best_keeps_its_distance() {
    let t = |x: i64| Tick(x);
    let scored = [(t(0), 1.0), (t(10), 9.0), (t(12), 8.0), (t(30), 5.0), (t(50), f64::NAN), (t(60), 4.0)];
    assert_eq!(spread_best(&scored, 3, t(5)), vec![(t(10), 9.0), (t(30), 5.0), (t(60), 4.0)]);
    assert_eq!(spread_best(&scored, 1, t(5)), vec![(t(10), 9.0)]);
    assert!(spread_best(&[], 3, t(5)).is_empty());
    assert_eq!(spread_best(&scored, 9, Tick::ZERO).len(), 5, "NaN scores are left out");
}

#[test]
fn thumbnail_candidates() {
    let (mut s, _) = talk("fin-thumbs", 12, &[]);
    let dir = tmp_dir("fin-thumbs-out");
    let n0 = s.history.undo.len();
    let r = s.execute("sequence.makeThumbnails", json!({"count": 3, "dir": dir.to_string_lossy(), "title": "見てね"})).unwrap();
    assert_eq!(r["count"], 3, "{r}");
    let list = r["thumbnails"].as_array().unwrap();
    let mut times: Vec<i64> = list.iter().map(|x| x["time"].as_i64().unwrap()).collect();
    times.sort();
    times.dedup();
    assert_eq!(times.len(), 3, "three different frames");
    for x in list {
        let path = x["path"].as_str().unwrap();
        assert!(path.ends_with(".png") && path.contains("thumbnail"), "{path}");
        let bytes = std::fs::read(path).unwrap();
        assert!(bytes.starts_with(b"\x89PNG"));
        assert_eq!(x["titled"], true);
    }
    // the title graphics were only for the pictures
    assert_eq!(s.history.undo.len(), n0);
    for bad in [json!({"count": 0}), json!({"count": 99}), json!({"titleColor": "yellow"}), json!({"titleSize": -5})] {
        assert!(s.execute("sequence.makeThumbnails", bad.clone()).is_err(), "{bad}");
    }
}

#[test]
fn auto_edit_with_every_finishing_touch() {
    let dir = tmp_dir("fin-ae-all");
    let mut paths = Vec::new();
    for (n, scene) in [("one", DemoScene::Forest), ("two", DemoScene::OceanSunset), ("three", DemoScene::CityNight)] {
        let p = dir.join(format!("{n}.mov"));
        let loud: &[(f64, f64)] = if n == "two" { &[(0.0, 12.0)] } else { &[(0.0, 3.0), (6.0, 9.0)] };
        make_movie_with_audio(&p, scene, 96, 54, 12 * 24, &tone(12.0, loud));
        paths.push(p.to_string_lossy().into_owned());
    }
    let broll = tmp_dir("fin-ae-broll");
    make_movie(&broll.join("cutaway.mov"), DemoScene::CityNight, 96, 54, 4 * 24);
    let mut s = Session::default();
    let r = s
        .execute(
            "sequence.autoEdit",
            json!({"media": paths, "order": "given", "transcribe": false, "transitions": false, "removeSilence": false,
                   "hook": 3, "broll": broll.to_string_lossy(), "shorts": 2, "highlight": 15, "thumbnails": 2}),
        )
        .unwrap();
    let steps = r["steps"].as_array().unwrap();
    let step = |n: &str| steps.iter().find(|x| x["step"] == n).unwrap_or_else(|| panic!("no {n} step: {r}"));
    assert!((step("hook")["seconds"].as_f64().unwrap() - 3.0).abs() < 0.1, "{r}");
    assert_eq!(step("broll")["placed"], 1, "{r}");
    assert_eq!(step("shorts")["count"], 2, "{r}");
    assert_eq!(r["shorts"].as_array().unwrap().len(), 2);
    assert_eq!(r["thumbnails"].as_array().unwrap().len(), 2);
    for t in r["thumbnails"].as_array().unwrap() {
        assert!(std::path::Path::new(t.as_str().unwrap()).exists());
    }
    // the main edit is 36 s plus the hook, and open again
    assert_eq!(s.state.active_sequence.map(|i| i.0), r["sequence"].as_u64());
    assert!((s.active_sequence().unwrap().duration().seconds() - 39.0).abs() < 0.1);
    // all one undo step
    s.undo();
    for x in r["shorts"].as_array().unwrap() {
        assert!(s.project.item(filmcraft_project::ItemId(x.as_u64().unwrap())).is_none());
    }
    for bad in [json!({"hook": 1}), json!({"shorts": 11}), json!({"thumbnails": 0}), json!({"broll": 5}), json!({"karaoke": "yes"})] {
        let mut q = bad.clone();
        q["media"] = json!([dir.join("one.mov").to_string_lossy()]);
        assert!(s.execute("sequence.autoEdit", q).is_err(), "{bad}");
    }
}
