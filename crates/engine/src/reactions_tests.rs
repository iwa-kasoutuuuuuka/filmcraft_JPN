//! Tests of [`crate::reactions`] (Sequence ▸ Add Reaction Effects and the Auto Edit step) on
//! movies made with our own encoders: a quiet tone with one loud burst, a transcript set by hand.

use filmcraft_media::DemoScene;
use filmcraft_project::ParamValue;
use filmcraft_time::{TICKS_PER_SECOND, Tick};
use serde_json::{Value, json};

use super::*;
use crate::media_test_util::{make_movie_with_audio, tmp_dir};
use crate::reactions::{Moment, classify_word, loud_bursts, select_moments, word_moments};
use crate::reactions_sfx::{self, Sfx};

const SR: usize = 48_000;

fn sec(x: f64) -> i64 {
    (x * TICKS_PER_SECOND as f64).round() as i64
}

/// A quiet 440 Hz tone (0.1) for `secs` seconds with a loud burst (0.8) at 5.0 - 5.6 s.
fn burst_audio(secs: usize) -> Vec<f32> {
    (0..secs * SR)
        .map(|i| {
            let t = i as f64 / SR as f64;
            let amp = if (5.0..5.6).contains(&t) { 0.8 } else { 0.1 };
            (amp * (t * 440.0 * std::f64::consts::TAU).sin()) as f32
        })
        .collect()
}

/// A 12 s sequence with the burst, transcribed with `words` (text, start seconds).
fn clip(name: &str, words: &[(&str, f64)]) -> (Session, u64) {
    let dir = tmp_dir(name);
    let p = dir.join("talk.mov");
    make_movie_with_audio(&p, DemoScene::Forest, 96, 54, 12 * 24, &burst_audio(12));
    let mut s = Session::default();
    let item = s.execute("file.import", json!({"paths": [p.to_string_lossy()]})).unwrap()["items"][0].as_u64().unwrap();
    let w: Vec<_> = words.iter().map(|(t, a)| json!({"text": t, "start": sec(*a), "end": sec(*a + 0.4)})).collect();
    s.execute("transcript.set", json!({"item": item, "transcript": {"language": "ja", "words": w}})).unwrap();
    s.execute("file.newSequenceFromClip", json!({"items": [item]})).unwrap();
    (s, item)
}

fn dir_param(name: &str) -> String {
    tmp_dir(name).to_string_lossy().into_owned()
}

#[test]
fn words_are_classified() {
    let none: &[String] = &[];
    let kind = |w: &str| classify_word(w, none).map(|x| x.0);
    for (w, k) in [
        ("やばい！", "surprise"),
        ("ヤバっ", "surprise"),
        ("えっ", "surprise"),
        ("まじで", "surprise"),
        ("うそ", "surprise"),
        ("すごい", "surprise"),
        ("おお", "surprise"),
        ("Wow!", "surprise"),
        ("woooow", "surprise"),
        ("what", "surprise"),
        ("やった", "cheer"),
        ("YES!", "cheer"),
        ("笑", "laugh"),
        ("それは笑", "laugh"),
        ("www", "laugh"),
        ("ｗｗｗ", "laugh"),
        ("ｗ", "laugh"),
        ("lol", "laugh"),
        ("hahaha", "laugh"),
        ("あはは", "laugh"),
        ("Stop!", "shout"),
        ("来た！", "shout"),
    ] {
        assert_eq!(kind(w), Some(k), "{w}");
    }
    for w in ["hello", "w", "whatever", "yesterday", "今日は", "", "。", "the"] {
        assert_eq!(kind(w), None, "{w:?}");
    }
    // the user's own words
    let extra = vec!["やっべ".to_string(), "bingo".to_string()];
    assert_eq!(classify_word("Bingo.", &extra).map(|x| x.0), Some("word"));
    assert_eq!(classify_word("bingo", none), None);
    // an exclamation makes it stronger
    assert!(classify_word("やばい！", none).unwrap().1 > classify_word("やばい", none).unwrap().1);
}

#[test]
fn no_way_and_split_exclamations() {
    let w = |text: &str, at: f64| filmcraft_edit::transcript::SeqWord {
        text: text.into(),
        start: Tick(sec(at)),
        end: Tick(sec(at + 0.3)),
        clip: filmcraft_project::ClipId(1),
        item: filmcraft_project::ItemId(1),
        index: 0,
        track: 0,
        speaker: None,
        confidence: 1.0,
    };
    let m = word_moments(&[w("no", 3.0), w("way", 3.3), w("ok", 6.0), w("!", 6.4)], &[]);
    assert_eq!(m.len(), 2, "{m:?}");
    assert_eq!((m[0].at, m[0].kind, m[0].word.as_deref()), (Tick(sec(3.0)), "surprise", Some("no way")));
    // a "!" of its own belongs to the word before
    assert_eq!((m[1].at, m[1].kind), (Tick(sec(6.0)), "shout"));
}

#[test]
fn bursts_gaps_and_limits() {
    // 10 ms peaks: quiet 0.1 for 20 s, loud at 5 s and 14 s, a second loud window right after the first
    let mut peaks = vec![0.1f32; 2000];
    for (a, b) in [(500, 560), (1400, 1450)] {
        peaks[a..b].fill(0.8);
    }
    peaks[1000] = f32::INFINITY; // a picture-only window is not a burst
    let b = loud_bursts(&peaks, 100);
    assert_eq!(b.iter().map(|x| x.0).collect::<Vec<_>>(), [Tick(sec(5.0)), Tick(sec(14.0))]);
    assert!(b.iter().all(|x| x.1 > 0.9), "{b:?}");
    // steady loudness is no burst, and neither is silence
    assert!(loud_bursts(&vec![0.5; 3000], 100).is_empty());
    assert!(loud_bursts(&vec![0.0; 3000], 100).is_empty());
    assert!(loud_bursts(&[], 100).is_empty());
    // a word 0.4 s from a burst joins it
    let w = vec![Moment { at: Tick(sec(5.4)), kind: "surprise", word: Some("やばい".into()), strength: 0.9, loud: false }];
    let m = select_moments(w, &b, Tick(sec(4.0)), 10);
    assert_eq!(m.len(), 2);
    assert!(m[0].loud && m[0].kind == "surprise" && m[0].at == Tick(sec(5.4)) && m[0].strength == 1.0, "{m:?}");
    assert_eq!((m[1].kind, m[1].at), ("loud", Tick(sec(14.0))));
    // at least the gap apart (the stronger one stays), and at most `max`
    let close = vec![
        Moment { at: Tick(sec(1.0)), kind: "laugh", word: None, strength: 0.6, loud: false },
        Moment { at: Tick(sec(3.0)), kind: "cheer", word: None, strength: 0.7, loud: false },
        Moment { at: Tick(sec(8.0)), kind: "shout", word: None, strength: 0.5, loud: false },
    ];
    let m = select_moments(close.clone(), &[], Tick(sec(4.0)), 10);
    assert_eq!(m.iter().map(|x| x.at).collect::<Vec<_>>(), [Tick(sec(3.0)), Tick(sec(8.0))]);
    assert_eq!(select_moments(close, &[], Tick(sec(1.0)), 1).len(), 1);
}

#[test]
fn sounds_are_made_in_code() {
    for k in reactions_sfx::GENERATED {
        let w = reactions_sfx::wav(k).unwrap();
        let (pcm, ch, rate, bits) = filmcraft_interchange::wav::parse_wav(&w).unwrap();
        assert_eq!((ch, rate, bits), (1, 48_000, 16), "{}", k.name());
        assert!(pcm.len() > 48_000 / 10 * 2, "{} is too short", k.name());
        // loud enough, not clipping, ends quiet
        let peak = pcm.chunks(2).map(|b| i16::from_le_bytes([b[0], b[1]]).unsigned_abs()).max().unwrap();
        assert!((20_000..=32_767).contains(&peak), "{} peak {peak}", k.name());
        assert_eq!(reactions_sfx::wav(k).unwrap(), w, "deterministic");
    }
    assert!(reactions_sfx::wav(Sfx::Laugh).is_none());
    let files: Vec<String> = ["drum_hit.wav", "My BOING.wav", "x.wav"].map(String::from).to_vec();
    assert_eq!(reactions_sfx::pick_by_keyword(&files, &[Sfx::Boing, Sfx::Drop]).map(String::as_str), Some("My BOING.wav"));
    assert_eq!(reactions_sfx::pick_by_keyword(&files, &[Sfx::Ding, Sfx::Drop]).map(String::as_str), Some("drum_hit.wav"));
    assert_eq!(reactions_sfx::pick_by_keyword(&files, &[Sfx::Laugh]), None);
}

fn moments(r: &Value) -> Vec<(f64, String)> {
    r["moments"].as_array().unwrap().iter().map(|m| (m["seconds"].as_f64().unwrap(), m["kind"].as_str().unwrap().to_string())).collect()
}

#[test]
fn reactions_at_the_right_times() {
    let (mut s, _) = clip("react-all", &[("hello", 1.0), ("やばい！", 5.1), ("あはは", 10.0)]);
    s.execute("transcript.createCaptions", json!({"maxChars": 8, "lines": 1})).unwrap();
    let before = s.active_sequence().unwrap().clone();
    let (a0, n0) = (before.audio_tracks.len(), s.history.undo.len());
    let r = s.execute("sequence.addReactions", json!({"max": 5, "dir": dir_param("react-all-sfx")})).unwrap();

    // the shout joins the burst; the laugh by its word
    let m = moments(&r);
    assert_eq!(m.len(), 2, "{r}");
    assert!((m[0].0 - 5.1).abs() < 0.3 && m[0].1 == "surprise", "{r}");
    assert!((m[1].0 - 10.0).abs() < 0.3 && m[1].1 == "laugh", "{r}");
    assert_eq!(r["moments"][0]["loud"], true);
    assert_eq!(r["moments"][0]["word"], "やばい！");
    assert_eq!(r["added"]["sfx"], 2);
    assert_eq!(r["added"]["zoom"], 2);
    assert!(r["added"]["emphasis"].as_u64().unwrap() >= 1, "{r}");
    assert_eq!(s.history.undo.len(), n0 + 1);
    assert_eq!(s.history.undo.last().unwrap().0, "Add Reaction Effects");

    let q = s.active_sequence().unwrap();
    // sounds on a new audio track, at the moments, 12 dB down
    assert_eq!(q.audio_tracks.len(), a0 + 1);
    let track = q.audio_tracks.last().unwrap();
    assert_eq!(track.id.0, r["added"]["audioTrack"].as_u64().unwrap());
    let mut starts: Vec<f64> = track.items.iter().map(|i| i.start.seconds()).collect();
    starts.sort_by(f64::total_cmp);
    assert_eq!(starts.len(), 2);
    assert!((starts[0] - 5.1).abs() < 0.3 && (starts[1] - 10.0).abs() < 0.3, "{starts:?}");
    for it in &track.items {
        assert_eq!(it.effect("volume").unwrap().f64_at("level", Tick::ZERO), -12.0);
        assert!(it.duration > Tick::ZERO && it.duration.seconds() <= 4.0);
    }
    // the sounds are WAVE files that were written once
    let wavs = r["moments"][0]["sfx"]["path"].as_str().unwrap();
    assert!(std::path::Path::new(wavs).is_file() && wavs.ends_with(".wav"), "{wavs}");

    // the punch-in on the V1 clip: four keyframes per moment, up to 115 % and back to 100 %
    let v1 = &q.video_tracks[0].items[0];
    let sc = v1.effect("motion").unwrap().params.get("scale").unwrap();
    assert_eq!(sc.keyframes.len(), 8, "{:?}", sc.keyframes);
    let vals: Vec<f64> = sc.keyframes.iter().map(|k| if let ParamValue::Float(v) = k.value { v } else { f64::NAN }).collect();
    assert_eq!(vals[..4], [100.0, 115.0, 115.0, 100.0]);
    assert!(sc.keyframes.windows(2).all(|w| w[0].time < w[1].time));
    let hold = sc.keyframes[2].time - sc.keyframes[1].time;
    assert!((0.4..0.6).contains(&hold.seconds()), "{}", hold.seconds());
    let around = sc.keyframes[1].time + v1.start;
    assert!((around.seconds() - 5.15).abs() < 0.4, "{}", around.seconds());

    // the caption at the moment is emphasized, the others are not
    let caps = &q.caption_tracks[0].captions;
    let hot: Vec<&str> = caps.iter().filter(|c| c.emphasis).map(|c| c.text.as_str()).collect();
    assert!(hot.iter().any(|t| t.contains("やばい")), "{hot:?}");
    assert!(!caps.iter().find(|c| c.text.contains("hello")).unwrap().emphasis);
    // and it is saved and loaded
    let back = filmcraft_format::decode(&filmcraft_format::encode(&s.project, true)).unwrap();
    let q2 = back.project.sequence(s.state.active_sequence.unwrap()).unwrap();
    assert_eq!(q2.caption_tracks[0].captions.iter().filter(|c| c.emphasis).count(), hot.len());

    // one undo removes everything
    s.undo();
    let q = s.active_sequence().unwrap();
    assert_eq!(q.audio_tracks.len(), a0);
    assert!(q.caption_tracks[0].captions.iter().all(|c| !c.emphasis));
    assert!(q.video_tracks[0].items[0].effect("motion").unwrap().params.get("scale").unwrap().keyframes.is_empty());
    assert_eq!(s.history.undo.len(), n0);
    assert_eq!(q, &before);
}

#[test]
fn old_caption_files_load_and_plain_captions_stay_small() {
    // a caption saved before emphasis existed
    let c: filmcraft_project::Caption = serde_json::from_value(json!({"id": 1, "start": 0, "duration": 5, "text": "x"})).unwrap();
    assert!(!c.emphasis);
    assert!(!serde_json::to_string(&c).unwrap().contains("emphasis"));
}

#[test]
fn each_part_can_be_switched_off_and_the_gap_is_kept() {
    let (mut s, _) = clip("react-parts", &[("やばい", 5.1), ("まじ", 6.0), ("あはは", 10.5)]);
    s.execute("transcript.createCaptions", json!({"maxChars": 8, "lines": 1})).unwrap();
    let r =
        s.execute("sequence.addReactions", json!({"max": 9, "sfx": false, "emphasis": false, "zoomScale": 130, "dir": dir_param("react-parts-sfx")})).unwrap();
    assert_eq!(r["added"]["sfx"], 0);
    assert_eq!(r["added"]["emphasis"], 0);
    assert_eq!(moments(&r).len(), 2, "5.1 and 6.0 are less than 4 s apart: {r}");
    let q = s.active_sequence().unwrap();
    assert_eq!(q.audio_tracks.len(), 1, "no sound track");
    assert!(q.caption_tracks[0].captions.iter().all(|c| !c.emphasis));
    let sc = q.video_tracks[0].items[0].effect("motion").unwrap().params.get("scale").unwrap();
    assert!(sc.keyframes.iter().any(|k| k.value == ParamValue::Float(130.0)));

    // only the sound
    let (mut s, _) = clip("react-sfx-only", &[("やばい", 5.1)]);
    let r = s.execute("sequence.addReactions", json!({"zoom": false, "emphasis": false, "dir": dir_param("react-sfx-only-sfx")})).unwrap();
    assert_eq!((r["added"]["sfx"].as_u64(), r["added"]["zoom"].as_u64()), (Some(1), Some(0)));
    assert!(s.active_sequence().unwrap().video_tracks[0].items[0].effect("motion").unwrap().params.get("scale").unwrap().keyframes.is_empty());
}

#[test]
fn a_clip_with_an_animated_scale_is_left_alone() {
    let (mut s, _) = clip("react-animated", &[("やばい", 5.1)]);
    s.edit_sequence("animate", |q, _, _| {
        let sc = q.video_tracks[0].items[0].effect_mut("motion").unwrap().param_mut("scale").unwrap();
        sc.keyframes.push(filmcraft_project::Keyframe::new(Tick::ZERO, ParamValue::Float(100.0)));
        sc.keyframes.push(filmcraft_project::Keyframe::new(Tick(sec(2.0)), ParamValue::Float(120.0)));
        Ok(())
    })
    .unwrap();
    let r = s.execute("sequence.addReactions", json!({"sfx": false, "emphasis": false})).unwrap();
    assert_eq!(r["added"]["zoom"], 0, "{r}");
    assert_eq!(s.active_sequence().unwrap().video_tracks[0].items[0].effect("motion").unwrap().params.get("scale").unwrap().keyframes.len(), 2);
}

#[test]
fn sounds_come_from_a_folder_by_name() {
    let (mut s, _) = clip("react-folder", &[("やばい", 5.1), ("やった", 9.5)]);
    let dir = tmp_dir("react-folder-sfx");
    for (name, kind) in [("fun_boing.wav", Sfx::Boing), ("big ding.wav", Sfx::Ding), ("notes.txt", Sfx::Pop)] {
        std::fs::write(dir.join(name), reactions_sfx::wav(kind).unwrap_or_else(|| b"text".to_vec())).unwrap();
    }
    let r = s.execute("sequence.addReactions", json!({"max": 4, "zoom": false, "emphasis": false, "sfxFolder": dir.to_string_lossy()})).unwrap();
    let path = |k: usize| r["moments"][k]["sfx"]["path"].as_str().unwrap().to_string();
    assert!(path(0).ends_with("fun_boing.wav"), "surprise → boing: {r}");
    assert!(path(1).ends_with("big ding.wav"), "cheer → ding: {r}");
    // nothing was written next to the project or into the temp folder for these
    assert!(!dir.join("filmcraft_pop.wav").exists());

    // names that fit nothing: round-robin over the files
    let dir = tmp_dir("react-folder-rr");
    for n in ["a.wav", "b.wav"] {
        std::fs::write(dir.join(n), reactions_sfx::wav(Sfx::Pop).unwrap()).unwrap();
    }
    let (mut s, _) = clip("react-folder2", &[("やばい", 5.1), ("やった", 9.5)]);
    let r = s.execute("sequence.addReactions", json!({"max": 4, "zoom": false, "emphasis": false, "sfxFolder": dir.to_string_lossy()})).unwrap();
    let p: Vec<&str> = r["moments"].as_array().unwrap().iter().map(|m| m["sfx"]["path"].as_str().unwrap()).collect();
    assert!(p[0].ends_with("a.wav") && p[1].ends_with("b.wav"), "{p:?}");
}

#[test]
fn generated_sounds_are_cached_by_path() {
    let (mut s, _) = clip("react-cache", &[("やばい", 5.1)]);
    let dir = dir_param("react-cache-sfx");
    let r = s.execute("sequence.addReactions", json!({"zoom": false, "emphasis": false, "dir": dir})).unwrap();
    let path = r["moments"][0]["sfx"]["path"].as_str().unwrap().to_string();
    // a file that is already there is reused, not written again
    std::fs::write(&path, reactions_sfx::wav(Sfx::Boing).unwrap()).unwrap();
    let before = std::fs::read(&path).unwrap();
    s.undo();
    s.execute("sequence.addReactions", json!({"zoom": false, "emphasis": false, "dir": dir})).unwrap();
    assert_eq!(std::fs::read(&path).unwrap(), before);
}

#[test]
fn nothing_found_changes_nothing() {
    // a steady tone without a transcript: no moment, no undo step
    let dir = tmp_dir("react-none");
    let p = dir.join("steady.mov");
    let steady: Vec<f32> = (0..6 * SR).map(|i| (0.3 * (i as f64 / SR as f64 * 440.0 * std::f64::consts::TAU).sin()) as f32).collect();
    make_movie_with_audio(&p, DemoScene::Forest, 96, 54, 6 * 24, &steady);
    let mut s = Session::default();
    let item = s.execute("file.import", json!({"paths": [p.to_string_lossy()]})).unwrap()["items"][0].as_u64().unwrap();
    s.execute("file.newSequenceFromClip", json!({"items": [item]})).unwrap();
    let n0 = s.history.undo.len();
    let r = s.execute("sequence.addReactions", json!({"dir": dir_param("react-none-sfx")})).unwrap();
    assert!(r["moments"].as_array().unwrap().is_empty(), "{r}");
    assert_eq!(s.history.undo.len(), n0);
}

#[test]
fn hostile_parameters_are_refused() {
    let (mut s, _) = clip("react-bad", &[("やばい", 5.1)]);
    let n0 = s.history.undo.len();
    let before = s.active_sequence().unwrap().clone();
    for bad in [
        json!({"sfx": false, "zoom": false, "emphasis": false}),
        json!({"sfx": "yes"}),
        json!({"zoom": 1}),
        json!({"emphasis": []}),
        json!({"zoomScale": 500}),
        json!({"zoomScale": 100}),
        json!({"zoomScale": "big"}),
        json!({"minGapSeconds": 0}),
        json!({"minGapSeconds": -3}),
        json!({"minGapSeconds": 1e99}),
        json!({"max": 0}),
        json!({"max": 101}),
        json!({"max": -1}),
        json!({"max": 2.5}),
        json!({"words": "wow"}),
        json!({"words": [1]}),
        json!({"words": [""]}),
        json!({"words": ["x".repeat(500)]}),
        json!({"words": vec!["a"; 500]}),
        json!({"sfxFolder": 5}),
        json!({"sfxFolder": "/no/such/folder/at/all"}),
        json!({"dir": []}),
        json!({"sfxDb": 50}),
        json!({"sfxDb": "loud"}),
    ] {
        assert!(s.execute("sequence.addReactions", bad.clone()).is_err(), "{bad}");
    }
    assert_eq!(s.history.undo.len(), n0);
    assert_eq!(s.active_sequence().unwrap(), &before);
    // an empty folder
    let empty = dir_param("react-empty-folder");
    assert!(s.execute("sequence.addReactions", json!({"sfxFolder": empty})).is_err());
    // no sequence
    assert!(Session::default().execute("sequence.addReactions", json!({})).is_err());
}

#[test]
fn auto_edit_adds_reactions_for_the_game_style() {
    let (mut s, item) = clip("react-auto", &[("hello", 1.0), ("やばい！", 5.1)]);
    let styles = s.execute("sequence.autoEditStyles", json!({})).unwrap();
    let on: Vec<(&str, bool)> = styles["styles"].as_array().unwrap().iter().map(|x| (x["id"].as_str().unwrap(), x["reactions"].as_bool().unwrap())).collect();
    assert_eq!(on, [("talk", false), ("game", true), ("variety", true), ("cooking", false), ("travel", false), ("unboxing", false)]);

    for bad in [
        json!({"reactions": 5}),
        json!({"reactions": "yes"}),
        json!({"reactions": {"zoomScale": 9999}}),
        json!({"reactions": {"max": 0}}),
        json!({"sfxFolder": 3}),
    ] {
        let mut p = json!({"items": [item], "style": "game", "transcribe": false});
        for (k, v) in bad.as_object().unwrap() {
            p[k] = v.clone();
        }
        assert!(s.execute("sequence.autoEdit", p).is_err(), "{bad}");
    }

    let dir = dir_param("react-auto-sfx");
    let p = json!({"items": [item], "style": "game", "transcribe": false, "removeSilence": false, "transitions": false, "look": false,
                   "reactions": {"dir": dir}});
    let r = s.execute("sequence.autoEdit", p.clone()).unwrap();
    let step = r["steps"].as_array().unwrap().iter().find(|x| x["step"] == "reactions").unwrap_or_else(|| panic!("{r}"));
    assert!(step["moments"].as_u64().unwrap() >= 1);
    let q = s.active_sequence().unwrap();
    assert!(q.caption_tracks[0].captions.iter().any(|c| c.emphasis), "{r}");
    assert!(q.audio_tracks.iter().any(|t| t.items.iter().any(|i| i.effect("volume").is_some_and(|e| e.f64_at("level", Tick::ZERO) == -12.0))));
    // one undo removes the whole auto edit
    s.undo();

    // switched off, and off by default for the talk style
    let mut off = p.clone();
    off["reactions"] = json!(false);
    let r = s.execute("sequence.autoEdit", off).unwrap();
    assert!(r["steps"].as_array().unwrap().iter().all(|x| x["step"] != "reactions"));
    let mut talk = p;
    talk["style"] = json!("talk");
    talk["reactions"] = Value::Null;
    let r = s.execute("sequence.autoEdit", talk).unwrap();
    assert!(r["steps"].as_array().unwrap().iter().all(|x| x["step"] != "reactions"));
}
