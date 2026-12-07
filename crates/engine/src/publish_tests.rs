//! Tests of [`crate::publish`]: the platform targets, Export for Platforms and the video
//! description, on movies made with our own encoders.

use std::path::{Path, PathBuf};

use filmcraft_media::DemoScene;
use filmcraft_project::ItemId;
use filmcraft_time::TICKS_PER_SECOND;
use serde_json::{Value, json};

use super::*;
use crate::media_test_util::{make_movie_with_audio, tmp_dir};
use crate::publish::{hashtags, sentences, summarize, target, tokens, word_counts};

const SR: usize = 48_000;

fn sec(x: f64) -> i64 {
    (x * TICKS_PER_SECOND as f64).round() as i64
}

/// A session with one `secs`-second 96×54 talking clip in a sequence, transcribed with `lines`
/// (each a sentence: its words get 0.3 s each, and a pause of 1.5 s follows it).
fn talk(name: &str, secs: usize, lines: &[&str]) -> (Session, PathBuf, ItemId) {
    let dir = tmp_dir(name);
    let file = dir.join("talk.mov");
    let audio: Vec<f32> = (0..secs * SR).map(|i| (0.3 * (i as f64 / SR as f64 * 440.0 * std::f64::consts::TAU).sin()) as f32).collect();
    make_movie_with_audio(&file, DemoScene::Forest, 96, 54, secs as i64 * 24, &audio);
    let mut s = Session::default();
    let item = s.execute("file.import", json!({"paths": [file.to_string_lossy()]})).unwrap()["items"][0].as_u64().unwrap();
    let mut words = Vec::new();
    let mut t = 0.2;
    for line in lines {
        for w in line.split(' ') {
            words.push(json!({"text": w, "start": sec(t), "end": sec(t + 0.28)}));
            t += 0.3;
        }
        t += 1.5;
    }
    if !words.is_empty() {
        s.execute("transcript.set", json!({"item": item, "transcript": {"language": "en", "words": words}})).unwrap();
    }
    s.execute("file.newSequenceFromClip", json!({"items": [item]})).unwrap();
    (s, dir, ItemId(item))
}

/// The pixel size an H.264 MP4 declares (from its `avc1` sample entry).
fn mp4_size(path: &Path) -> Option<(u32, u32)> {
    let b = std::fs::read(path).ok()?;
    // the sample entry inside `stsd` (the `ftyp` brands can name avc1 too)
    let stsd = b.windows(4).position(|w| w == b"stsd")?;
    let at = stsd + b.get(stsd..)?.windows(4).position(|w| w == b"avc1")?;
    let w = b.get(at + 28..at + 30)?;
    let h = b.get(at + 30..at + 32)?;
    Some((u32::from(u16::from_be_bytes([w[0], w[1]])), u32::from(u16::from_be_bytes([h[0], h[1]]))))
}

fn seq_count(s: &Session) -> usize {
    s.project.items.values().filter(|i| i.as_sequence().is_some()).count()
}

#[test]
fn targets_map_to_shapes_sizes_and_loudness() {
    let ratio = |t: &publish::Target| f64::from(t.width) / f64::from(t.height);
    for t in &publish::TARGETS {
        let want = match t.shape {
            publish::Shape::Wide => 16.0 / 9.0,
            publish::Shape::Tall => 9.0 / 16.0,
            publish::Shape::Feed => 4.0 / 5.0,
        };
        assert!((ratio(t) - want).abs() < 0.01, "{}: {}x{}", t.id, t.width, t.height);
        // a built-in preset of the right frame size, and a loudness target at −14 LUFS
        let preset = filmcraft_export::presets::find_builtin(t.preset).unwrap_or_else(|| panic!("no preset {}", t.preset));
        assert_eq!(preset.settings.frame_size, Some((t.width, t.height)), "{}", t.id);
        let l = filmcraft_export::LoudnessTarget::find(t.loudness).unwrap();
        assert_eq!(l.lufs, publish::PLATFORM_LUFS);
        assert_eq!(l.lufs, -14.0);
    }
    assert_eq!(target("YouTube").unwrap().shape, publish::Shape::Wide);
    assert_eq!(target("twitter").unwrap().id, "x");
    assert_eq!(target("Reels").unwrap().id, "instagramReels");
    assert_eq!(target("instagram-feed").unwrap().shape, publish::Shape::Feed);
    assert!(target("myspace").is_none());
    // the order of exports is the table's, repeats dropped
    let t = publish::parse_targets(&json!(["x", "youtube", "x", "TikTok"]), "t").unwrap();
    assert_eq!(t.iter().map(|t| t.id).collect::<Vec<_>>(), ["youtube", "tiktok", "x"]);
    for bad in [json!([]), json!("youtube"), json!(["nope"]), json!([3]), json!(null)] {
        assert!(publish::parse_targets(&bad, "t").is_err(), "{bad}");
    }
    // scaled sizes stay even and never reach zero
    assert_eq!(publish::scaled(1080, 1.0), 1080);
    assert_eq!(publish::scaled(1350, 0.1), 134);
    assert_eq!(publish::scaled(1080, 0.0001), 2);
    assert_eq!(publish::scaled(1080, f64::NAN), 1080);
}

#[test]
fn export_for_platforms_writes_one_file_per_target() {
    let (mut s, dir, _) = talk("pub-export", 3, &["Rust makes programming safe."]);
    let main = s.state.active_sequence.unwrap();
    let out = dir.join("out");
    let n_seq = seq_count(&s);
    let n_undo = s.history.undo.len();
    let r = s
        .execute(
            "export.forPlatforms",
            json!({"targets": ["youtube", "shorts", "tiktok", "instagramReels", "instagramFeed", "x"], "dir": out.to_string_lossy(), "name": "Demo", "scale": 0.1, "wait": true}),
        )
        .unwrap();
    let files = r["files"].as_array().unwrap();
    assert_eq!(files.len(), 6, "{r}");
    assert_eq!(r["jobs"].as_array().unwrap().len(), 6);
    let want = [
        ("youtube", "Demo - YouTube.mp4", (192, 108)),
        ("shorts", "Demo - YouTube Shorts.mp4", (108, 192)),
        ("tiktok", "Demo - TikTok.mp4", (108, 192)),
        ("instagramReels", "Demo - Instagram Reels.mp4", (108, 192)),
        ("instagramFeed", "Demo - Instagram Feed.mp4", (108, 134)),
        ("x", "Demo - X.mp4", (192, 108)),
    ];
    for (f, (id, file, (w, h))) in files.iter().zip(want) {
        assert_eq!(f["target"], id, "{r}");
        assert!(f["error"].is_null(), "{f}");
        assert_eq!(f["path"].as_str().unwrap(), out.join(file).to_string_lossy());
        assert_eq!((f["width"].as_u64(), f["height"].as_u64()), (Some(w), Some(h)), "{f}");
        assert_eq!((f["resolved"]["width"].as_u64(), f["resolved"]["height"].as_u64()), (Some(w), Some(h)), "resolved settings: {f}");
        assert_eq!(f["loudnessLufs"], -14.0);
        let size = std::fs::metadata(out.join(file)).unwrap_or_else(|e| panic!("{file}: {e}")).len();
        assert!(size > 500, "{file}: {size} bytes");
        assert_eq!(mp4_size(&out.join(file)), Some((w as u32, h as u32)), "{file}");
    }
    // every job finished well
    for j in r["jobs"].as_array().unwrap() {
        let job = s.jobs.iter().find(|x| Some(x.id) == j.as_u64()).unwrap().to_json();
        assert!(job["result"]["error"].is_null() && job["result"]["bytes"].as_u64().unwrap() > 0, "{job}");
    }
    // the vertical version is made once for the three vertical targets, the 4:5 one once
    assert_eq!(seq_count(&s), n_seq + 2, "{r}");
    let tall = s.project.sequence(ItemId(r["sequences"]["short"].as_u64().unwrap())).unwrap();
    assert_eq!((tall.settings.width, tall.settings.height), (54, 96));
    let feed = s.project.sequence(ItemId(r["sequences"]["feed"].as_u64().unwrap())).unwrap();
    assert_eq!((feed.settings.width, feed.settings.height), (54, 66));
    assert_eq!(files[1]["sequence"], files[2]["sequence"]);
    assert_eq!(files[0]["sequence"], main.0);
    // one undo step for the sequences made, and the sequence that was open is open again
    assert_eq!(s.history.undo.len(), n_undo + 1);
    assert_eq!(s.state.active_sequence, Some(main));
    // thumbnail candidates for YouTube
    let thumbs = r["thumbnails"].as_array().unwrap();
    assert!(!thumbs.is_empty() && thumbs.iter().all(|t| Path::new(t.as_str().unwrap()).exists()), "{r}");
    // the remembered Quick Export preset is not changed by it
    assert_eq!(s.export_queue.quick_preset, None);
}

#[test]
fn a_given_short_sequence_is_exported_as_it_is() {
    let (mut s, dir, item) = talk("pub-short", 3, &[]);
    let main = s.state.active_sequence.unwrap();
    let r = s.execute("sequence.makeShort", json!({"removeSilence": false, "captions": false})).unwrap();
    let short = r["sequence"].as_u64().unwrap();
    s.execute("sequence.open", json!({"item": main.0})).unwrap();
    let n_seq = seq_count(&s);
    let out = dir.join("out");
    let r = s
        .execute(
            "export.forPlatforms",
            json!({"targets": ["shorts", "tiktok"], "shortSequence": short, "dir": out.to_string_lossy(), "scale": 0.1, "wait": true, "thumbnails": true}),
        )
        .unwrap();
    assert_eq!(seq_count(&s), n_seq, "no new sequence: {r}");
    assert!(r["files"].as_array().unwrap().iter().all(|f| f["sequence"] == short && f["error"].is_null()), "{r}");
    // no YouTube target, no thumbnails; the default name is the sequence's
    assert!(r["thumbnails"].as_array().unwrap().is_empty());
    let name = s.project.item(main).unwrap().name.clone();
    assert!(out.join(format!("{name} - TikTok.mp4")).exists(), "{r}");
    // a media item is not a sequence
    assert!(s.execute("export.forPlatforms", json!({"shortSequence": item.0})).is_err());
}

#[test]
fn export_goes_beside_the_clip_by_default() {
    let (mut s, dir, _) = talk("pub-default-dir", 2, &[]);
    let r = s.execute("export.forPlatforms", json!({"targets": ["youtube"], "scale": 0.1, "wait": true, "thumbnails": false})).unwrap();
    assert_eq!(Path::new(r["files"][0]["path"].as_str().unwrap()).parent().unwrap(), dir);
    assert!(r["files"][0]["path"].as_str().unwrap().ends_with(" - YouTube.mp4"));
}

#[test]
fn export_for_platforms_refuses_bad_parameters() {
    let (mut s, dir, _) = talk("pub-bad", 2, &[]);
    let d = dir.join("o").to_string_lossy().into_owned();
    for bad in [
        json!({"targets": []}),
        json!({"targets": ["nope"]}),
        json!({"targets": "youtube"}),
        json!({"targets": [1]}),
        json!({"sequence": 987_654}),
        json!({"sequence": "x"}),
        json!({"shortSequence": 987_654}),
        json!({"scale": 0}),
        json!({"scale": 2}),
        json!({"scale": "big"}),
        json!({"thumbnails": "yes"}),
        json!({"wait": 1}),
        json!({"name": 5}),
        json!({"dir": 5}),
    ] {
        let mut p = bad.clone();
        p["dir"] = p.get("dir").cloned().unwrap_or(json!(d));
        let n = seq_count(&s);
        assert!(s.execute("export.forPlatforms", p).is_err(), "{bad}");
        assert_eq!(seq_count(&s), n, "nothing made for {bad}");
    }
    assert!(!dir.join("o").exists(), "nothing written");
    // an empty sequence is not exported
    s.execute("file.newSequence", json!({"name": "Empty", "width": 96, "height": 54, "fps": 24})).unwrap();
    assert!(s.execute("export.forPlatforms", json!({"dir": d})).is_err());
}

const TALK: [&str; 5] = [
    "Rust makes programming safe.",
    "I ate pasta yesterday.",
    "Rust programming is fast and safe.",
    "The weather was cloudy.",
    "Safe programming with Rust wins.",
];

#[test]
fn the_summary_picks_the_sentences_with_repeated_words() {
    let (s, _, _) = talk("pub-summary", 20, &TALK);
    let q = s.active_sequence().unwrap();
    let words = filmcraft_edit::transcript::sequence_words(q, &s.project.transcripts);
    let sent = sentences(&words);
    assert_eq!(sent.len(), 5, "{sent:?}");
    assert_eq!(sent[0].text, "Rust makes programming safe.");
    let best = summarize(&sent, 3);
    let texts: Vec<&str> = best.iter().map(|x| x.text.as_str()).collect();
    assert_eq!(texts, [TALK[0], TALK[2], TALK[4]], "in the order they are said");
    assert_eq!(summarize(&sent, 1).len(), 1);
    assert!(summarize(&sent, 0).is_empty());
    // no repeated word anywhere: the first sentence stands for the video
    let plain = sentences(&words[..0]);
    assert!(summarize(&plain, 3).is_empty());
    let one = vec![
        publish::Sentence { start: Tick::ZERO, text: "Only this was said here".into() },
        publish::Sentence { start: Tick(1), text: "Nothing else".into() },
    ];
    assert_eq!(summarize(&one, 3)[0].text, "Only this was said here");
    let tags = hashtags(&TALK.join(" "));
    assert_eq!(&tags[..3], ["#rust", "#programming", "#safe"]);
    assert!((3..=5).contains(&tags.len()), "{tags:?}");
}

#[test]
fn the_tokenizer_splits_japanese_at_scripts_and_drops_particles() {
    let t = tokens("今日は東京タワーに行きました。東京タワーはとても高いです");
    assert!(t.contains(&"東京".to_string()) && t.contains(&"タワー".to_string()), "{t:?}");
    assert!(!t.contains(&"今日".to_string()), "stop word");
    assert!(t.iter().all(|w| !w.contains('は') && !w.contains('に')), "{t:?}");
    let c = word_counts("東京タワーと東京スカイツリー");
    assert_eq!(c.first(), Some(&("東京".to_string(), 2)));
    // mixed text, case folded, short words and numbers left out
    let m = tokens("The Rust compiler is 100 times AI fast, and Rust is fun");
    assert_eq!(m.iter().filter(|w| *w == "rust").count(), 2);
    assert!(!m.contains(&"the".to_string()) && !m.contains(&"100".to_string()) && !m.contains(&"ai".to_string()), "{m:?}");
    assert!(tokens("ーー ー").is_empty());
    assert!(tokens("").is_empty());
}

#[test]
fn the_description_has_chapters_credits_and_hashtags() {
    let (mut s, dir, _) = talk("pub-desc", 20, &TALK);
    s.execute("markers.addChapter", json!({"seconds": 5.0, "name": "Setup"})).unwrap();
    s.execute("markers.addChapter", json!({"seconds": 10.0, "name": "Results"})).unwrap();
    // a music file with an attribution beside it, and a voice note that is not music
    let wav = crate::previews::write_wav_f32(&vec![0.05; 2 * SR], SR as u32);
    std::fs::write(dir.join("bgm_sunrise.wav"), &wav).unwrap();
    std::fs::write(dir.join("bgm_sunrise.wav.attribution"), "Sunrise by A. Composer\nCC BY 4.0  https://example.org/license\n").unwrap();
    std::fs::write(dir.join("voice note.wav"), &wav).unwrap();
    s.execute("sequence.addTracks", json!({"video": 0, "audio": 2})).unwrap();
    let tracks: Vec<u64> = s.active_sequence().unwrap().audio_tracks.iter().map(|t| t.id.0).collect();
    for (file, track) in [("bgm_sunrise.wav", tracks[tracks.len() - 2]), ("voice note.wav", tracks[tracks.len() - 1])] {
        let id = s.execute("file.import", json!({"paths": [dir.join(file).to_string_lossy()]})).unwrap()["items"][0].as_u64().unwrap();
        s.execute("timeline.place", json!({"item": id, "audioTrack": track, "time": 0, "insert": false})).unwrap();
    }
    let out = dir.join("desc.txt");
    let r = s.execute("sequence.writeDescription", json!({"path": out.to_string_lossy(), "title": "Why Rust is safe", "maxSummary": 2})).unwrap();
    let text = std::fs::read_to_string(&out).unwrap();
    assert_eq!(text, r["text"].as_str().unwrap(), "the file is the text returned");
    let lines: Vec<&str> = text.lines().collect();
    assert_eq!(lines[0], "Why Rust is safe");
    // order: title, summary, chapters, credits, hashtags
    let at = |needle: &str| text.find(needle).unwrap_or_else(|| panic!("`{needle}` missing in:\n{text}"));
    assert!(at("- Rust") < at("Chapters") && at("Chapters") < at("Music credits") && at("Music credits") < at("#rust"), "{text}");
    assert!(text.contains("\n0:00 Intro\n0:05 Setup\n0:10 Results\n"), "{text}");
    assert_eq!(text.lines().filter(|l| l.starts_with("- Rust") || l.starts_with("- Safe")).count(), 2, "maxSummary: {text}");
    assert!(text.contains("- bgm_sunrise.wav\n  Sunrise by A. Composer\n  CC BY 4.0 https://example.org/license\n"), "{text}");
    assert!(!text.contains("voice note"), "{text}");
    assert!(text.trim_end().ends_with("#rust #programming #safe") || text.contains("#rust #programming #safe "), "{text}");
    assert_eq!(r["credits"].as_array().unwrap().len(), 1);
    assert_eq!(r["chapters"].as_array().unwrap().len(), 3);

    // each section can be left out
    let r = s
        .execute("sequence.writeDescription", json!({"path": out.to_string_lossy(), "chapters": false, "credits": false, "summary": false, "hashtags": false}))
        .unwrap();
    let name = s.project.item(s.state.active_sequence.unwrap()).unwrap().name.clone();
    assert_eq!(r["text"], format!("{name}\n"));

    // by default beside the clip, named after the sequence
    let r = s.execute("sequence.writeDescription", json!({"chapters": false})).unwrap();
    let p = PathBuf::from(r["path"].as_str().unwrap());
    assert_eq!(p.parent().unwrap(), dir);
    assert_eq!(p.file_name().unwrap().to_string_lossy(), format!("{name} description.txt"));
    assert!(p.exists());
    // a folder as `path`
    let r = s.execute("sequence.writeDescription", json!({"path": format!("{}/", dir.to_string_lossy()), "chapters": false})).unwrap();
    assert_eq!(Path::new(r["path"].as_str().unwrap()).parent().unwrap(), dir);
}

#[test]
fn chapters_are_made_when_there_are_none() {
    let (mut s, dir, _) = talk("pub-desc-chapters", 20, &TALK);
    assert!(s.active_sequence().unwrap().markers.is_empty());
    let out = dir.join("d.txt");
    let r = s.execute("sequence.writeDescription", json!({"path": out.to_string_lossy()})).unwrap();
    let made = s.active_sequence().unwrap().markers.iter().any(|m| m.kind == filmcraft_project::MarkerKind::Chapter);
    assert_eq!(made, r["text"].as_str().unwrap().contains("Chapters\n0:00 "), "{r}");
    assert!(made, "{r}");
    // without a transcript the hashtags come from the title and the chapters
    let (mut s, dir, _) = talk("pub-desc-notranscript", 6, &[]);
    let r = s
        .execute("sequence.writeDescription", json!({"path": dir.join("d.txt").to_string_lossy(), "title": "Mountain hiking adventure", "chapters": false}))
        .unwrap();
    assert!(r["hashtags"].as_array().unwrap().iter().any(|t| t == "#mountain"), "{r}");
    assert!(r["summary"].as_array().unwrap().is_empty());
}

#[test]
fn a_japanese_description_has_japanese_headings() {
    let (mut s, dir, _) = talk("pub-desc-ja", 8, &[]);
    let words: Vec<Value> =
        [("東京タワーは", 0.2), ("高い塔です。", 0.8), ("東京タワーに", 3.0), ("登りました。", 3.6), ("夜景が", 5.0), ("きれいでした。", 5.5)]
            .iter()
            .map(|(t, a)| json!({"text": t, "start": sec(*a), "end": sec(a + 0.5)}))
            .collect();
    let item = s.active_sequence().unwrap().video_tracks[0].items[0].item;
    s.execute("transcript.set", json!({"item": item.0, "transcript": {"language": "ja", "words": words}})).unwrap();
    s.execute("markers.addChapter", json!({"seconds": 4.0, "name": "夜景"})).unwrap();
    let r = s.execute("sequence.writeDescription", json!({"path": dir.join("d.txt").to_string_lossy(), "title": "東京タワー"})).unwrap();
    let text = r["text"].as_str().unwrap();
    assert!(text.contains("チャプター\n0:00 はじめに\n0:04 夜景\n"), "{text}");
    assert!(text.contains("#東京") && text.contains("#タワー"), "{text}");
    assert!(text.contains("・東京タワーは高い塔です。"), "{text}");
}

#[test]
fn the_description_refuses_bad_parameters() {
    let (mut s, dir, _) = talk("pub-desc-bad", 3, &[]);
    for bad in [
        json!({"chapters": "yes"}),
        json!({"credits": 1}),
        json!({"summary": []}),
        json!({"hashtags": "no"}),
        json!({"maxSummary": 0}),
        json!({"maxSummary": 99}),
        json!({"maxSummary": "five"}),
        json!({"title": 5}),
        json!({"path": 7}),
    ] {
        assert!(s.execute("sequence.writeDescription", bad.clone()).is_err(), "{bad}");
    }
    // a path that cannot be written is an error, not a crash
    let blocked = dir.join("talk.mov").join("x.txt");
    assert!(s.execute("sequence.writeDescription", json!({"path": blocked.to_string_lossy(), "chapters": false})).is_err());
    // no sequence open
    let mut empty = Session::default();
    assert!(empty.execute("sequence.writeDescription", json!({})).is_err());
    assert!(empty.execute("export.forPlatforms", json!({})).is_err());
}

#[test]
fn auto_edit_writes_the_description_and_exports() {
    let dir = tmp_dir("pub-autoedit");
    let file = dir.join("clip.mov");
    let audio: Vec<f32> = (0..3 * SR).map(|i| (0.3 * (i as f64 / SR as f64 * 440.0 * std::f64::consts::TAU).sin()) as f32).collect();
    make_movie_with_audio(&file, DemoScene::Forest, 96, 54, 72, &audio);
    let media = file.to_string_lossy().into_owned();
    let mut s = Session::default();
    for bad in [json!({"export": ["nope"]}), json!({"export": 5}), json!({"description": 5}), json!({"export": []})] {
        let mut p = json!({"media": [media], "transcribe": false});
        for (k, v) in bad.as_object().unwrap() {
            p[k] = v.clone();
        }
        assert!(s.execute("sequence.autoEdit", p).is_err(), "{bad}");
    }
    let r = s
        .execute(
            "sequence.autoEdit",
            json!({"media": [media], "transcribe": false, "removeSilence": false, "name": "Auto", "vertical": "9:16", "description": true, "export": ["youtube", "shorts"]}),
        )
        .unwrap();
    let step = |n: &str| r["steps"].as_array().unwrap().iter().find(|x| x["step"] == n).cloned();
    assert!(step("description").is_some() && step("export").is_some(), "{r}");
    let desc = dir.join("Auto description.txt");
    assert!(std::fs::read_to_string(&desc).unwrap().starts_with("Auto\n"), "{r}");
    assert_eq!(r["description"].as_str().unwrap(), desc.to_string_lossy());
    let files = r["export"].as_array().unwrap();
    assert_eq!(files.len(), 2, "{r}");
    // the 9:16 version Auto Edit made is the one exported for Shorts
    assert_eq!(files[1]["sequence"], r["output"], "{r}");
    assert_ne!(r["output"], r["sequence"]);
    // the exports run as background jobs: wait for them
    let t0 = std::time::Instant::now();
    while s.jobs.iter().any(|j| !j.to_json()["finished"].as_bool().unwrap_or(true)) && t0.elapsed().as_secs() < 120 {
        std::thread::sleep(std::time::Duration::from_millis(20));
    }
    for (f, size) in files.iter().zip([(1920, 1080), (1080, 1920)]) {
        let path = Path::new(f["path"].as_str().unwrap());
        assert_eq!(path.parent().unwrap(), dir);
        assert_eq!(mp4_size(path), Some(size), "{f}");
    }
    // `export: true` is YouTube and Shorts; the dialog's other targets are left alone
    let r = s.execute("sequence.autoEdit", json!({"media": [media], "transcribe": false, "removeSilence": false, "name": "Auto2", "export": true})).unwrap();
    let t: Vec<&str> = r["export"].as_array().unwrap().iter().map(|f| f["target"].as_str().unwrap()).collect();
    assert_eq!(t, ["youtube", "shorts"], "{r}");
    let t0 = std::time::Instant::now();
    while s.jobs.iter().any(|j| !j.to_json()["finished"].as_bool().unwrap_or(true)) && t0.elapsed().as_secs() < 120 {
        std::thread::sleep(std::time::Duration::from_millis(20));
    }
}
