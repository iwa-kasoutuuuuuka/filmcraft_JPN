//! Tests of [`crate::end_screen`]: the layout, the command on a movie made with our own encoders,
//! the 9:16 layout, one undo step, Auto Edit's `endScreen` and hostile parameters.

use filmcraft_media::DemoScene;
use filmcraft_time::{TICKS_PER_SECOND, Tick};
use serde_json::{Value, json};

use super::*;
use crate::end_screen::{Layout, plan};
use crate::media_test_util::{make_movie_with_audio, tmp_dir};

const SR: usize = 48_000;

/// A session with a `secs`-second sequence of one clip (video and a tone).
fn session(name: &str, secs: i64, w: u32, h: u32) -> Session {
    session_sized(name, secs, w, h, 160, 90)
}

/// The same, with a movie of `mw` x `mh` pixels.
fn session_sized(name: &str, secs: i64, w: u32, h: u32, mw: u32, mh: u32) -> Session {
    let dir = tmp_dir(name);
    let p = dir.join("a.mov");
    let audio: Vec<f32> = (0..secs as usize * SR).map(|i| (0.3 * (i as f64 / SR as f64 * 440.0 * std::f64::consts::TAU).sin()) as f32).collect();
    make_movie_with_audio(&p, DemoScene::Forest, mw, mh, secs * 24, &audio);
    let mut s = Session::default();
    let item = s.execute("file.import", json!({"paths": [p.to_string_lossy()]})).unwrap()["items"][0].as_u64().unwrap();
    s.execute("file.newSequenceFromClip", json!({"items": [item]})).unwrap();
    if (w, h) != (mw, mh) {
        s.execute("sequence.settings", json!({"width": w, "height": h})).unwrap();
    }
    s
}

fn dur(s: &Session) -> Tick {
    s.active_sequence().unwrap().duration()
}

fn layers(r: &Value, kind: &str) -> usize {
    r["layers"].as_array().unwrap().iter().filter(|l| l["kind"] == kind).count()
}

#[test]
fn plan_keeps_to_the_lower_two_thirds_and_off_the_edges() {
    for (w, h) in [(1920.0, 1080.0), (3840.0, 2160.0), (1080.0, 1920.0), (1080.0, 1350.0), (1080.0, 1080.0), (1280.0, 960.0), (2160.0, 3840.0)] {
        for layout in [Layout::TwoVideos, Layout::OneVideo, Layout::VideoAndPlaylist] {
            for subscribe in [true, false] {
                let pl = plan(w, h, layout, subscribe);
                assert_eq!(pl.boxes.len(), layout.labels().len());
                assert_eq!(pl.circle.is_some(), subscribe);
                let all: Vec<_> = pl.boxes.iter().map(|b| b.0).chain(pl.circle).collect();
                for r in &all {
                    let what = format!("{w}x{h} {layout:?} {subscribe}: {r:?}");
                    assert!(r.top() >= h / 3.0 - 0.5, "{what}");
                    assert!(r.bottom() <= h * 0.95, "{what}");
                    assert!(r.left() >= w * 0.08 && r.right() <= w * 0.92, "{what}");
                }
                for (i, a) in all.iter().enumerate() {
                    for b in all.iter().skip(i + 1) {
                        assert!(!a.overlaps(b), "{w}x{h} {layout:?}: {a:?} {b:?}");
                    }
                }
                // the title is above them
                assert!(pl.title_y + pl.title_size < all.iter().map(|r| r.top()).fold(f64::MAX, f64::min), "{w}x{h}");
            }
        }
    }
    // the same fractions at 4K as at HD
    let (a, b) = (plan(1920.0, 1080.0, Layout::TwoVideos, true), plan(3840.0, 2160.0, Layout::TwoVideos, true));
    assert!((a.boxes[0].0.cx * 2.0 - b.boxes[0].0.cx).abs() < 1e-6 && (a.circle.unwrap().w * 2.0 - b.circle.unwrap().w).abs() < 1e-6);
    // a degenerate frame does not panic
    let _ = plan(0.0, 0.0, Layout::OneVideo, true);
}

#[test]
fn adds_seconds_graphics_and_one_undo_step() {
    let mut s = session("end-basic", 4, 1920, 1080);
    let before = dur(&s);
    let n0 = s.history.undo.len();
    let r = s.execute("sequence.addEndScreen", json!({"seconds": 8})).unwrap();
    assert_eq!(dur(&s), before + Tick(8 * TICKS_PER_SECOND), "{r}");
    assert_eq!(r["extended"], true);
    assert_eq!(r["boxes"], 2);
    assert_eq!((layers(&r, "text"), r["subscribe"].clone()), (4, json!(true)), "two box labels + subscribe label + title: {r}");
    assert_eq!(layers(&r, "rectangle"), 5, "background dim + two boxes with their fills: {r}");
    assert_eq!(layers(&r, "ellipse"), 2);
    // one undo step
    assert_eq!(s.history.undo.len(), n0 + 1);
    assert_eq!(s.history.undo.last().unwrap().0, "Add End Screen");
    // the blurred freeze and the graphic are on their own tracks above V1, covering the extension
    let q = s.active_sequence().unwrap();
    assert_eq!(q.video_tracks.len(), 3);
    let freeze = &q.video_tracks[1].items[0];
    assert_eq!((freeze.start, freeze.duration), (before, Tick(8 * TICKS_PER_SECOND)));
    assert!(freeze.frame_hold.is_some() && freeze.effect("gaussian_blur").is_some());
    let g = &q.video_tracks[2].items[0];
    assert_eq!((g.start, g.duration), (before, Tick(8 * TICKS_PER_SECOND)));
    assert!(crate::graphics::is_graphic(&s, q, g.id));
    // the fade: opacity keyframes over half a second
    let k = &g.effect("opacity").unwrap().param("opacity").unwrap().keyframes;
    assert_eq!(k.len(), 2);
    assert_eq!(k[1].time - k[0].time, Tick(TICKS_PER_SECOND / 2));
    // the layers fit the frame (graphics.list reports their bounds)
    let l = s.execute("graphics.list", json!({"clip": g.id.0})).unwrap();
    let list = l["layers"].as_array().unwrap();
    assert_eq!(list.len(), r["layers"].as_array().unwrap().len());
    // the title text is on screen, and the placeholder labels are the Japanese ones
    let names: Vec<String> = list.iter().map(|x| x["name"].as_str().unwrap_or_default().to_string()).collect();
    assert!(names.iter().any(|n| n.contains("次の動画")) && names.iter().any(|n| n.contains("チャンネル登録")), "{names:?}");
    // undo removes everything, redo brings it back
    s.undo();
    assert_eq!(dur(&s), before);
    assert_eq!(s.active_sequence().unwrap().video_tracks.len(), 1);
    s.redo();
    assert_eq!(dur(&s), before + Tick(8 * TICKS_PER_SECOND));
}

#[test]
fn the_end_screen_renders_and_fades_in() {
    let mut s = session("end-render", 4, 320, 180);
    let before = dur(&s);
    s.execute("sequence.addEndScreen", json!({"seconds": 6, "background": "dark", "title": "Thanks"})).unwrap();
    let px = |s: &mut Session, t: Tick| {
        s.set_playhead(t);
        let img = s.render_program(1.0).unwrap();
        let rgba = img.over_black_rgba8();
        rgba.chunks(4).map(|p| u64::from(p[0]) + u64::from(p[1]) + u64::from(p[2])).sum::<u64>()
    };
    let early = px(&mut s, before + Tick(TICKS_PER_SECOND / 24));
    let late = px(&mut s, before + Tick(3 * TICKS_PER_SECOND));
    // the title and boxes are drawn in white over the dark background: later is brighter than the first frame
    assert!(late > early, "{early} {late}");
}

#[test]
fn backgrounds_and_layouts() {
    for (bg, extra) in [("dark", json!({})), ("color", json!({"color": "#336699"})), ("blur", json!({}))] {
        let mut s = session(&format!("end-bg-{bg}"), 3, 640, 360);
        let mut q = json!({"background": bg, "layout": "oneVideo", "subscribe": false, "title": ""});
        for (k, v) in extra.as_object().unwrap() {
            q[k] = v.clone();
        }
        let r = s.execute("sequence.addEndScreen", q).unwrap();
        assert_eq!(r["background"], bg, "{r}");
        assert_eq!((r["boxes"].clone(), r["subscribe"].clone()), (json!(1), json!(false)));
        assert_eq!(layers(&r, "ellipse"), 0);
        assert_eq!(layers(&r, "text"), 1, "only the box label (no title, no subscribe): {r}");
        assert_eq!(s.active_sequence().unwrap().video_tracks.len(), if bg == "blur" { 3 } else { 2 });
    }
    let mut s = session("end-vp", 3, 640, 360);
    let r = s.execute("sequence.addEndScreen", json!({"layout": "videoAndPlaylist"})).unwrap();
    let names: Vec<&str> = r["layers"].as_array().unwrap().iter().filter_map(|l| l["name"].as_str()).collect();
    assert!(names.contains(&"次の動画 label") && names.contains(&"再生リスト label"), "{names:?}");
    // the default is two videos
    let mut s = session("end-two", 3, 640, 360);
    assert_eq!(s.execute("sequence.addEndScreen", json!({})).unwrap()["boxes"], 2);
}

#[test]
fn without_extending_the_last_seconds_are_used() {
    let mut s = session("end-noext", 8, 640, 360);
    let before = dur(&s);
    let r = s.execute("sequence.addEndScreen", json!({"seconds": 5, "extend": false})).unwrap();
    assert_eq!(dur(&s), before);
    assert_eq!(r["extended"], false);
    let q = s.active_sequence().unwrap();
    let g = q.video_tracks.last().unwrap().items.first().unwrap();
    assert_eq!(g.end(), before);
    assert_eq!(g.duration, Tick(5 * TICKS_PER_SECOND));
    // too long for the sequence
    let mut s = session("end-noext2", 3, 640, 360);
    assert!(s.execute("sequence.addEndScreen", json!({"seconds": 5, "extend": false})).is_err());
    assert_eq!(s.active_sequence().unwrap().video_tracks.len(), 1, "nothing was left behind");
}

#[test]
fn a_vertical_sequence_gets_a_stacked_layout() {
    let mut s = session("end-916", 3, 1080, 1920);
    let r = s.execute("sequence.addEndScreen", json!({"layout": "twoVideos"})).unwrap();
    let g = r["clip"].as_u64().unwrap();
    let l = s.execute("graphics.list", json!({"clip": g})).unwrap();
    assert_eq!(l["canvas"], json!([1080, 1920]));
    // stacked: the two boxes share a centre column, the second below the first, all in the frame
    let boxes: Vec<&Value> = r["layers"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|x| x["kind"] == "rectangle" && x["name"].as_str().unwrap().contains("Box") && !x["name"].as_str().unwrap().contains("Fill"))
        .collect();
    assert_eq!(boxes.len(), 2);
    let (a, b) = (boxes[0], boxes[1]);
    assert_eq!(a["x"], b["x"]);
    assert!(b["y"].as_f64().unwrap() > a["y"].as_f64().unwrap() + a["h"].as_f64().unwrap() * 0.9, "{a} {b}");
    for x in r["layers"].as_array().unwrap().iter().filter(|x| x["kind"] != "text") {
        let (cx, cy, w, h) = (x["x"].as_f64().unwrap(), x["y"].as_f64().unwrap(), x["w"].as_f64().unwrap(), x["h"].as_f64().unwrap());
        assert!(cx - w / 2.0 >= -0.5 && cx + w / 2.0 <= 1080.5 && cy - h / 2.0 >= -0.5 && cy + h / 2.0 <= 1920.5, "{x}");
    }
    assert!(boxes.iter().all(|b| b["y"].as_f64().unwrap() - b["h"].as_f64().unwrap() / 2.0 >= 1920.0 / 3.0 - 1.0), "lower two thirds");
}

#[test]
fn music_goes_on_under_the_end_screen() {
    let mut s = session("end-music", 4, 640, 360);
    let dir = tmp_dir("end-music-file");
    let m = dir.join("m.wav");
    let audio: Vec<f32> = (0..30 * SR)
        .flat_map(|i| {
            let v = (0.2 * (i as f64 / SR as f64 * 220.0 * std::f64::consts::TAU).sin()) as f32;
            [v, v]
        })
        .collect();
    std::fs::write(&m, crate::previews::write_wav_f32(&audio, SR as u32)).unwrap();
    let item = s.execute("file.import", json!({"paths": [m.to_string_lossy()]})).unwrap()["items"][0].as_u64().unwrap();
    s.execute("sequence.addTracks", json!({"video": 0, "audio": 1})).unwrap();
    let track = s.active_sequence().unwrap().audio_tracks.last().unwrap().id.0;
    let before = dur(&s);
    let c = s.execute("timeline.place", json!({"item": item, "audioTrack": track, "time": 0, "duration": before.0, "insert": false})).unwrap()["clips"][0]
        .as_u64()
        .unwrap();
    s.execute("essentialSound.setType", json!({"clips": [c], "type": "music"})).unwrap();
    let r = s.execute("sequence.addEndScreen", json!({"seconds": 6})).unwrap();
    assert_eq!(r["music"].as_array().unwrap().len(), 1, "{r}");
    let q = s.active_sequence().unwrap();
    let (_, it) = q.find_item(filmcraft_project::ClipId(c)).unwrap();
    assert_eq!(it.end(), before + Tick(6 * TICKS_PER_SECOND), "{r}");
}

#[test]
fn hostile_parameters_are_refused_without_changes() {
    let mut s = session("end-bad", 3, 640, 360);
    let n0 = s.history.undo.len();
    for bad in [
        json!({"seconds": 4.9}),
        json!({"seconds": 20.1}),
        json!({"seconds": "ten"}),
        json!({"seconds": null, "layout": "threeVideos"}),
        json!({"layout": 7}),
        json!({"background": "plaid"}),
        json!({"background": false}),
        json!({"background": "color", "color": "red"}),
        json!({"color": 12}),
        json!({"title": 5}),
        json!({"title": "x".repeat(500)}),
        json!({"subscribe": "yes"}),
        json!({"extend": 1}),
        json!({"track": "A1"}),
        json!({"track": 123456}),
    ] {
        assert!(s.execute("sequence.addEndScreen", bad.clone()).is_err(), "{bad}");
    }
    assert_eq!(s.history.undo.len(), n0);
    assert_eq!(s.active_sequence().unwrap().video_tracks.len(), 1);
    // no sequence at all
    let mut e = Session::default();
    assert!(e.execute("sequence.addEndScreen", json!({})).is_err());
}

#[test]
fn a_given_track_is_used_for_the_graphics() {
    let mut s = session("end-track", 3, 640, 360);
    let r = s.execute("sequence.addEndScreen", json!({"track": "V4"})).unwrap();
    assert_eq!(r["track"], 3);
    let q = s.active_sequence().unwrap();
    assert_eq!(q.video_tracks.len(), 4);
    assert!(q.video_tracks[3].items.len() == 1);
    // the blurred freeze sits on a free track below it
    assert_eq!(r["background"], "blur");
    assert!(r["freezeClip"].is_u64(), "{r}");
}

#[test]
fn auto_edit_runs_the_end_screen_before_the_music() {
    let dir = tmp_dir("end-auto");
    let audio: Vec<f32> = (0..3 * SR).map(|i| (0.3 * (i as f64 / SR as f64 * 440.0 * std::f64::consts::TAU).sin()) as f32).collect();
    let a = dir.join("a.mov");
    make_movie_with_audio(&a, DemoScene::Forest, 160, 90, 72, &audio);
    let music = dir.join("music.wav");
    let wav: Vec<f32> = (0..2 * SR)
        .flat_map(|i| {
            let v = (0.2 * (i as f64 / SR as f64 * 330.0 * std::f64::consts::TAU).sin()) as f32;
            [v, v]
        })
        .collect();
    std::fs::write(&music, crate::previews::write_wav_f32(&wav, SR as u32)).unwrap();
    let mut s = Session::default();
    let r = s
        .execute(
            "sequence.autoEdit",
            json!({"media": [a.to_string_lossy()], "transcribe": false, "removeSilence": false, "captions": false, "transitions": false, "look": false,
                   "music": music.to_string_lossy(), "endScreen": {"seconds": 5, "layout": "oneVideo"}}),
        )
        .unwrap();
    let steps: Vec<&str> = r["steps"].as_array().unwrap().iter().filter_map(|x| x["step"].as_str()).collect();
    let (e, m) = (steps.iter().position(|x| *x == "endScreen"), steps.iter().position(|x| *x == "music"));
    assert!(e.is_some() && m.is_some() && e < m, "{steps:?} {r}");
    // 3 s of video + 5 s end screen, and the music covers all of it
    let q = s.active_sequence().unwrap();
    assert_eq!(q.duration(), Tick(8 * TICKS_PER_SECOND));
    let music_end = q.audio_tracks.last().unwrap().items.iter().map(|i| i.end()).max().unwrap();
    assert_eq!(music_end, q.duration());
    assert_eq!(s.history.undo.last().unwrap().0, "Auto Edit");
    // bad `endScreen` values are refused before anything happens
    let n0 = s.history.undo.len();
    for bad in [json!("yes"), json!({"seconds": 99}), json!({"layout": "x"}), json!(3)] {
        let e = s.execute("sequence.autoEdit", json!({"media": [a.to_string_lossy()], "endScreen": bad.clone()}));
        assert!(e.is_err(), "{bad}");
    }
    assert_eq!(s.history.undo.len(), n0);
}
