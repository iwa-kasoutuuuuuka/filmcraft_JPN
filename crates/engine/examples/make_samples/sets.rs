//! One function per sample set. Each builds its files with FilmCraft's own commands and, where a
//! feature can be run without changing the project, runs it to prove the sample works.

use filmcraft_engine::Session;
use filmcraft_time::TICKS_PER_SECOND;
use serde_json::{Value, json};

use crate::media::{self, bursts, pad, stereo, wav};
use crate::{Ctx, Result, check, exec, text};

const FPS: u32 = 30;
const SCENES: [&str; 6] = ["OceanSunset", "Aurora", "CityNight", "Dunes", "Plasma", "Forest"];

fn ticks(seconds: f64) -> i64 {
    (seconds * TICKS_PER_SECOND as f64).round() as i64
}

fn session(name: &str, w: u32, h: u32) -> Result<Session> {
    let mut s = Session::default();
    s.prefs.media.indeterminate_timebase = FPS.to_string();
    exec(&mut s, "file.newSequence", json!({"name": name, "width": w, "height": h, "fps": FPS, "video": 3, "audio": 3}))?;
    Ok(s)
}

fn first_item(r: &Value, command: &str) -> Result<u64> {
    r["items"][0].as_u64().ok_or_else(|| format!("{command}: nothing imported ({r})"))
}

fn import(s: &mut Session, path: &str) -> Result<u64> {
    let r = exec(s, "file.import", json!({"paths": [path]}))?;
    check_quiet(r["errors"].as_array().is_none_or(Vec::is_empty), "import", &r)?;
    first_item(&r, "file.import")
}

fn check_quiet(ok: bool, what: &str, got: &Value) -> Result<()> {
    if ok { Ok(()) } else { Err(format!("{what} failed: {got}")) }
}

fn demo(s: &mut Session, scene: &str) -> Result<u64> {
    let r = exec(s, "file.importDemoFootage", json!({"scene": scene}))?;
    first_item(&r, "file.importDemoFootage")
}

/// Put `item` at `at` seconds on V1 and / or A1.
fn place(s: &mut Session, item: u64, at: f64, seconds: Option<f64>, video: bool, audio: &str) -> Result<()> {
    let mut p = json!({"item": item, "seconds": at, "insert": false, "audioTrack": audio});
    if video {
        p["track"] = json!("V1");
    }
    if let Some(d) = seconds {
        p["duration"] = json!(ticks(d));
    }
    exec(s, "timeline.place", p)?;
    Ok(())
}

fn export(s: &mut Session, path: &str) -> Result<()> {
    exec(s, "file.exportMedia", json!({"path": path, "format": "h264", "wait": true, "saveProject": false}))?;
    let size = std::fs::metadata(path).map_err(|e| format!("{path}: {e}"))?.len();
    check_quiet(size > 0, "export", &json!(path))
}

fn save(ctx: &mut Ctx, s: &mut Session, rel: &str) -> Result<()> {
    let path = ctx.path(rel)?;
    exec(s, "file.saveAs", json!({"path": path}))?;
    Ok(())
}

/// A movie of demo footage with the given sound.
fn clip(ctx: &mut Ctx, rel: &str, scene: &str, size: (u32, u32), sound: &[f32]) -> Result<String> {
    let seconds = sound.len() as f64 / 2.0 / f64::from(media::SR);
    let wav_path = ctx.write(&format!(".work/{}.wav", rel.replace(['/', '.'], "_")), &wav(sound))?;
    let mut s = session("clip", size.0, size.1)?;
    // the demo footage is 1280x720: scaled to the frame, so a larger movie has no black borders
    s.prefs.media.default_media_scaling = "scaleToFrameSize".into();
    let v = demo(&mut s, scene)?;
    place(&mut s, v, 0.0, Some(seconds), true, "A2")?;
    exec(&mut s, "timeline.setTrack", json!({"track": "A2", "muted": true}))?;
    let a = import(&mut s, &wav_path)?;
    place(&mut s, a, 0.0, None, false, "A1")?;
    let out = ctx.path(rel)?;
    export(&mut s, &out)?;
    Ok(out)
}

/// A new project with `paths` imported and laid end to end on V1 / A1.
fn laid_out(name: &str, paths: &[String], each: f64, size: (u32, u32)) -> Result<Session> {
    // the sequence is as large as the footage: placed clips are not scaled, so any other size
    // shows black borders (smaller footage) or only a part of the picture (larger footage)
    let mut s = session(name, size.0, size.1)?;
    for (i, p) in paths.iter().enumerate() {
        let item = import(&mut s, p)?;
        place(&mut s, item, i as f64 * each, None, true, "A1")?;
    }
    Ok(s)
}

pub fn tutorial(ctx: &mut Ctx) -> Result<()> {
    let mut clips = Vec::new();
    for (i, (scene, name)) in [("OceanSunset", "Ocean"), ("CityNight", "City"), ("Forest", "Forest")].iter().enumerate() {
        let hz = 220.0 + 110.0 * i as f64;
        let sound = stereo(6.0, |t| bursts(t, &[(0.5, 5.5)], hz, 0.25));
        clips.push(clip(ctx, &format!("footage/0{}_{name}.mp4", i + 1), scene, (1920, 1080), &sound)?);
    }
    ctx.write("audio/quiet_tone.wav", &wav(&stereo(8.0, |t| bursts(t, &[(0.0, 8.0)], 440.0, 0.0316))))?;
    ctx.write("audio/bgm_pad.wav", &wav(&stereo(30.0, pad)))?;
    // footage in the Project panel, empty timeline: the first thing the tutorial does is cut
    let mut s = session("チュートリアル", 1920, 1080)?;
    for c in &clips {
        import(&mut s, c)?;
    }
    let quiet = ctx.path("audio/quiet_tone.wav")?;
    import(&mut s, &quiet)?;
    save(ctx, &mut s, "projects/01_tutorial.fcproj")
}

pub fn silence(ctx: &mut Ctx) -> Result<()> {
    let talk = [(0.0, 4.0), (5.5, 9.0), (10.5, 14.0), (15.5, 20.0), (21.5, 25.0), (26.5, 30.0)];
    let sound = stereo(30.0, |t| bursts(t, &talk, 330.0, 0.4));
    let c = clip(ctx, "footage/silence_talk.mp4", "Dunes", (1280, 720), &sound)?;
    let mut s = laid_out("無音カット", &[c], 30.0, (1280, 720))?;
    save(ctx, &mut s, "projects/02_silence.fcproj")?;
    let r = exec(&mut s, "sequence.removeSilence", json!({"action": "detect"}))?;
    check(r["found"] == 5, "5 silent stretches are found", &r["found"])
}

/// A disc crossing the frame: for censor tracking and the vertical / short versions.
pub fn motion(ctx: &mut Ctx) -> Result<()> {
    let frames = 10 * FPS;
    let mut first = String::new();
    for i in 0..frames {
        let rel = format!(".work/disc/f_{i:04}.png");
        let p = ctx.write(&rel, &media::png(&media::moving_disc(1280, 720, i, frames))?)?;
        if i == 0 {
            first = p;
        }
    }
    let mut s = session("motion", 1280, 720)?;
    let r = exec(&mut s, "file.importImageSequence", json!({"path": first}))?;
    let v = first_item(&r, "file.importImageSequence")?;
    place(&mut s, v, 0.0, None, true, "A2")?;
    let out = ctx.path("footage/moving_disc.mp4")?;
    export(&mut s, &out)?;
    let mut s = laid_out("追従と縦型", &[out], 10.0, (1280, 720))?;
    save(ctx, &mut s, "projects/03_motion.fcproj")
}

pub fn scenes(ctx: &mut Ctx) -> Result<()> {
    let mut s = session("scenes", 1280, 720)?;
    for (i, scene) in SCENES.iter().enumerate() {
        let v = demo(&mut s, scene)?;
        place(&mut s, v, i as f64 * 3.0, Some(3.0), true, "A2")?;
    }
    let out = ctx.path("footage/six_scenes.mp4")?;
    export(&mut s, &out)?;
    let mut s = laid_out("シーン検出", &[out], 18.0, (1280, 720))?;
    save(ctx, &mut s, "projects/04_scenes.fcproj")?;
    let clip = s.active_sequence().and_then(|q| q.video_tracks.first()).and_then(|t| t.items.first()).map(|i| i.id.0);
    exec(&mut s, "clip.sceneEditDetection", json!({"clips": [clip], "wait": true}))?;
    let n = s.active_sequence().and_then(|q| q.video_tracks.first()).map_or(0, |t| t.items.len());
    check(n == SCENES.len(), "scene detection finds the 6 scenes", &json!(n))
}

pub fn beats(ctx: &mut Ctx) -> Result<()> {
    let music = ctx.write("audio/beat_120bpm.wav", &wav(&stereo(20.0, media::beat)))?;
    let mut s = session("ビート", 1920, 1080)?;
    // cuts deliberately between the beats
    let cuts = [0.0, 3.2, 6.8, 9.7, 13.3, 16.2, 20.0];
    for (scene, pair) in SCENES.iter().zip(cuts.windows(2)) {
        let [from, to] = [pair.first().copied().unwrap_or(0.0), pair.get(1).copied().unwrap_or(0.0)];
        let v = demo(&mut s, scene)?;
        place(&mut s, v, from, Some(to - from), true, "A2")?;
    }
    let a = import(&mut s, &music)?;
    place(&mut s, a, 0.0, None, false, "A1")?;
    save(ctx, &mut s, "projects/05_beats.fcproj")?;
    // markers go on the selected music clip; the project saved above has none yet
    let clip = s.active_sequence().and_then(|q| q.audio_tracks.first()).and_then(|t| t.items.first()).map(|i| i.id.0);
    let r = exec(&mut s, "markers.addBeats", json!({"clip": clip}))?;
    check(r["added"].as_u64().is_some_and(|n| (38..=42).contains(&n)), "about 40 beats in 20 s at 120 BPM", &r)
}

/// A voice-like signal: a tone whose loudness wobbles like syllables.
fn voice(t: f64, spans: &[(f64, f64)], hz: f64, amp: f64) -> f64 {
    let syllable = 0.65 + 0.35 * (t * 4.3 * std::f64::consts::TAU).sin() * (t * 0.7 * std::f64::consts::TAU).cos();
    bursts(t, spans, hz, amp) * syllable
}

pub fn multicam(ctx: &mut Ctx) -> Result<()> {
    let a = [(1.0, 5.0), (10.0, 14.0), (19.0, 22.0)];
    let b = [(5.5, 9.5), (14.5, 18.5), (22.5, 24.0)];
    // three claps at uneven times on every camera, for syncing by sound
    let claps = |t: f64| [0.15, 0.42, 0.55].iter().map(|c| bursts(t, &[(*c, c + 0.03)], 2500.0, 0.8)).sum::<f64>();
    // each microphone hears its own speaker loudly and the other faintly; the wide one hears both
    let mics = [(0.5, 0.05), (0.05, 0.5), (0.2, 0.2)];
    let mut paths = Vec::new();
    for (i, ((ga, gb), scene)) in mics.iter().zip(["CityNight", "Dunes", "Forest"]).enumerate() {
        let sound = stereo(24.0, |t| claps(t) + voice(t, &a, 210.0, *ga) + voice(t, &b, 320.0, *gb));
        paths.push(clip(ctx, &format!("multicam/cam{}.mp4", i + 1), scene, (1280, 720), &sound)?);
    }
    let mut s = session("multicam", 1280, 720)?;
    let mut items = Vec::new();
    for p in &paths {
        items.push(import(&mut s, p)?);
    }
    let r = exec(&mut s, "clip.createMulticam", json!({"items": items, "name": "対談マルチカメラ", "method": "audio"}))?;
    let multi = r["sequence"].as_u64().ok_or_else(|| format!("createMulticam: no sequence ({r})"))?;
    exec(&mut s, "file.newSequence", json!({"name": "対談", "width": 1280, "height": 720, "fps": FPS}))?;
    place(&mut s, multi, 0.0, None, true, "A1")?;
    save(ctx, &mut s, "projects/06_multicam.fcproj")?;
    let clip = s.active_sequence().and_then(|q| q.video_tracks.first()).and_then(|t| t.items.first()).map(|i| i.id.0);
    let r = exec(&mut s, "multicam.autoSwitch", json!({"clip": clip, "action": "detect", "wideCamera": 3}))?;
    check(r["cuts"].as_array().is_some_and(|c| c.len() >= 5), "the angle changes with the speaker", &r)
}

pub fn transcript(ctx: &mut Ctx) -> Result<()> {
    // lay the words out in time, then make a sound for each one
    let mut words = Vec::new();
    let mut spans: Vec<(usize, f64, f64)> = Vec::new();
    let mut t = 0.5;
    for (speaker, line) in text::INTERVIEW {
        for w in *line {
            let d = 0.12 * w.chars().count().max(3) as f64;
            words.push(json!({"text": w, "start": ticks(t), "end": ticks(t + d), "speaker": speaker}));
            spans.push((*speaker, t, t + d));
            t += d + 0.05;
        }
        t += 1.0;
    }
    let sound = stereo(t + 0.5, |x| {
        spans.iter().find(|(_, a, b)| x >= *a && x < *b).map_or(0.0, |(who, a, b)| voice(x, &[(*a, *b)], if *who == 0 { 200.0 } else { 300.0 }, 0.4))
    });
    let c = clip(ctx, "footage/interview.mp4", "Aurora", (1280, 720), &sound)?;
    let transcript = json!({"language": "ja", "speakers": [{"name": "司会"}, {"name": "ゲスト"}], "words": words});
    ctx.write("text/interview_transcript.json", &serde_json::to_vec_pretty(&transcript).map_err(|e| e.to_string())?)?;

    let mut s = session("対談の文字起こし", 1280, 720)?;
    let item = import(&mut s, &c)?;
    place(&mut s, item, 0.0, None, true, "A1")?;
    exec(&mut s, "transcript.set", json!({"item": item, "transcript": transcript}))?;
    save(ctx, &mut s, "projects/07_transcript.fcproj")?;
    let r = exec(&mut s, "transcript.findRepeats", json!({}))?;
    check(r["count"].as_u64().is_some_and(|n| n >= 1), "the retake 今日は、今日は is found", &r)?;
    let before = exec(&mut s, "transcript.inspect", json!({}))?["words"].as_array().map_or(0, Vec::len);
    exec(&mut s, "transcript.removeFillers", json!({}))?;
    let after = exec(&mut s, "transcript.inspect", json!({}))?["words"].as_array().map_or(0, Vec::len);
    check(before == after + 3, "3 fillers are removed", &json!([before, after]))?;
    exec(&mut s, "transcript.createCaptions", json!({}))?;
    Ok(())
}

fn srt_time(seconds: u32, sep: char) -> String {
    format!("00:{:02}:{:02}{sep}000", seconds / 60, seconds % 60)
}

fn subtitle_files(ctx: &mut Ctx) -> Result<String> {
    let mut srt = String::new();
    let mut vtt = String::from("WEBVTT\n\n");
    for (i, line) in text::SUBTITLES.iter().enumerate() {
        let (a, b) = (i as u32 * 6 + 1, i as u32 * 6 + 5);
        srt.push_str(&format!("{}\n{} --> {}\n{line}\n\n", i + 1, srt_time(a, ','), srt_time(b, ',')));
        vtt.push_str(&format!("{} --> {}\n{line}\n\n", srt_time(a, '.'), srt_time(b, '.')));
    }
    ctx.write("text/sample.vtt", vtt.as_bytes())?;
    ctx.write("text/sample.srt", srt.as_bytes())
}

pub fn graphics(ctx: &mut Ctx) -> Result<()> {
    let srt = subtitle_files(ctx)?;
    ctx.write("text/chart.csv", text::CHART_CSV.as_bytes())?;
    ctx.write("text/narration.txt", text::NARRATION.as_bytes())?;
    let mut icons = serde_json::Map::new();
    for (i, name) in ["あおば", "かわせ", "みなと", "やまて", "ひかり"].iter().enumerate() {
        let color = [[80, 160, 90], [60, 130, 200], [220, 140, 50], [180, 80, 160], [210, 190, 60]].get(i).copied().unwrap_or([128; 3]);
        let icon = media::picture(128, 128, |x, y| {
            let (dx, dy) = (i64::from(x) - 64, i64::from(y) - 64);
            if dx * dx + dy * dy <= 60 * 60 { [color[0], color[1], color[2], 255] } else { [0, 0, 0, 0] }
        });
        let path = ctx.write(&format!("images/icon_{}.png", i + 1), &media::png(&icon)?)?;
        icons.insert((*name).to_string(), json!(path));
    }

    let mut s = session("テロップと字幕", 1920, 1080)?;
    for (i, scene) in SCENES.iter().enumerate() {
        let v = demo(&mut s, scene)?;
        place(&mut s, v, i as f64 * 10.0, Some(10.0), true, "A2")?;
    }
    for (at, line) in [(1.0, "テロップのサンプル"), (11.0, "東京《とうきょう》の漢字《かんじ》にルビ")] {
        exec(&mut s, "graphics.newText", json!({"text": line, "newClip": true, "time": ticks(at), "seconds": 6.0}))?;
        // Ruby is opt-in per text; without it the 《》 markup would be drawn as typed.
        if line.contains('《') {
            exec(&mut s, "graphics.ruby", json!({"enabled": true}))?;
        }
    }
    for (at, name) in [(0.0, "はじめに"), (15.0, "テロップ"), (30.0, "チャート"), (45.0, "まとめ")] {
        exec(&mut s, "markers.addChapter", json!({"time": ticks(at), "name": name}))?;
    }
    exec(
        &mut s,
        "graphics.newChart",
        json!({"kind": "barRace", "table": text::CHART_CSV, "title": "架空の地域の数値", "images": icons, "time": ticks(30.0), "seconds": 15.0}),
    )?;
    exec(&mut s, "captions.import", json!({"path": srt}))?;
    let r = exec(&mut s, "captions.list", json!({}))?;
    check(r["tracks"][0]["captions"].as_array().is_some_and(|c| c.len() == 10), "10 subtitles are imported", &r["tracks"][0]["captions"])?;
    save(ctx, &mut s, "projects/08_graphics.fcproj")?;
    exec(&mut s, "markers.exportChapters", json!({}))?;
    Ok(())
}

pub fn stills(ctx: &mut Ctx) -> Result<()> {
    let files = [
        ctx.write("images/animated_disc.gif", &media::animated_gif()?)?,
        ctx.write("images/gradient.psd", &media::psd(640, 360))?,
        ctx.write("images/gradient_raw.dng", &media::dng(640, 360))?,
    ];
    let mut s = session("画像形式", 1920, 1080)?;
    for f in &files {
        import(&mut s, f)?;
    }
    println!("    ok: GIF, PSD and DNG are readable");
    save(ctx, &mut s, "projects/09_stills.fcproj")
}

pub fn proxy(ctx: &mut Ctx) -> Result<()> {
    let sound = stereo(5.0, pad);
    let c = clip(ctx, "footage/uhd_ocean.mp4", "OceanSunset", (3840, 2160), &sound)?;
    let mut s = laid_out("プロキシ", &[c], 5.0, (3840, 2160))?;
    save(ctx, &mut s, "projects/10_proxy.fcproj")
}

pub fn interchange(ctx: &mut Ctx) -> Result<()> {
    let mut s = Session::default();
    exec(&mut s, "file.openDemoProject", json!({}))?;
    for (command, rel) in [
        ("file.exportEdl", "interchange/demo.edl"),
        ("file.exportFcp7Xml", "interchange/demo.xml"),
        ("file.exportFcpxml", "interchange/demo.fcpxml"),
        ("file.exportOtio", "interchange/demo.otio"),
    ] {
        let path = ctx.path(rel)?;
        exec(&mut s, command, json!({"path": path}))?;
        let mut back = Session::default();
        let r = exec(&mut back, "file.import", json!({"paths": [path]}))?;
        check(r["sequences"].as_array().is_some_and(|q| !q.is_empty()), &format!("{rel} reads back as a sequence"), &r)?;
    }
    Ok(())
}

pub fn anime(ctx: &mut Ctx) -> Result<()> {
    let sky = media::picture(1280, 720, |x, y| [(120 + 80 * y / 720) as u8, (170 + 40 * x / 1280) as u8, 230, 255]);
    ctx.write("anime/bg/roof.png", &media::png(&sky)?)?;
    let room = media::picture(1280, 720, |_, y| if y > 480 { [150, 110, 80, 255] } else { [230, 220, 200, 255] });
    ctx.write("anime/bg/room.png", &media::png(&room)?)?;
    let mut characters = serde_json::Map::new();
    for (id, name, color) in [("aka", "あかね", [220u8, 90, 90]), ("ao", "あおい", [80u8, 120, 210])] {
        // a head and body from circles; the mouth and eyes change between the three pictures
        for (suffix, mouth, eyes) in [("normal", 3i64, 9i64), ("open", 16, 9), ("blink", 3, 2)] {
            let img = media::picture(400, 640, |x, y| {
                let (x, y) = (i64::from(x) - 200, i64::from(y));
                let oval = |cx: i64, cy: i64, rx: i64, ry: i64| (x - cx).pow(2) * ry * ry + (y - cy).pow(2) * rx * rx <= rx * rx * ry * ry;
                if oval(-45, 180, 10, eyes) || oval(45, 180, 10, eyes) || oval(0, 245, 24, mouth) {
                    [40, 30, 30, 255]
                } else if oval(0, 200, 110, 120) {
                    [250, 220, 195, 255]
                } else if oval(0, 640, 170, 320) {
                    [color[0], color[1], color[2], 255]
                } else {
                    [0, 0, 0, 0]
                }
            });
            ctx.write(&format!("anime/sprites/{id}_{suffix}.png"), &media::png(&img)?)?;
        }
        let normal =
            json!({"image": format!("sprites/{id}_normal.png"), "openImage": format!("sprites/{id}_open.png"), "blink": format!("sprites/{id}_blink.png")});
        characters.insert(id.to_string(), json!({"name": name, "expressions": {"normal": normal}, "defaultExpression": "normal"}));
    }
    let lines = [
        ("aka", "ここは屋上のサンプル場面です。"),
        ("ao", "声の代わりに、音が鳴ります。"),
        ("aka", "口の形と字幕も付きます。"),
        ("ao", "場面を変えましょう。"),
        ("aka", "ここは部屋のサンプル場面です。"),
        ("ao", "おしまいです。"),
    ];
    let mut made = Vec::new();
    for (i, (who, said)) in lines.iter().enumerate() {
        let seconds = 0.16 * said.chars().count() as f64;
        let hz = if *who == "aka" { 330.0 } else { 220.0 };
        ctx.write(&format!("anime/voice/{:02}.wav", i + 1), &wav(&stereo(seconds, |t| voice(t, &[(0.0, seconds)], hz, 0.3))))?;
        made.push(json!({"id": format!("l{:02}", i + 1), "speaker": who, "text": said, "voiceFile": format!("voice/{:02}.wav", i + 1)}));
    }
    ctx.write("anime/bgm/pad.wav", &wav(&stereo(20.0, pad)))?;
    let (first, second) = made.split_at(made.len() / 2 + 1);
    let script = json!({
        "version": 1,
        "title": "サンプル台本",
        "language": "Japanese",
        "characters": characters,
        "scenes": [
            {"id": "s1", "title": "屋上", "background": "bg/roof.png", "bgm": "bgm/pad.wav", "lines": first},
            {"id": "s2", "title": "部屋", "background": "bg/room.png", "bgm": "bgm/pad.wav", "transition": "fade", "lines": second},
        ],
    });
    let path = ctx.write("anime/sample.fcscript.json", &serde_json::to_vec_pretty(&script).map_err(|e| e.to_string())?)?;
    let mut s = Session::default();
    exec(&mut s, "anime.build", json!({"path": path}))?;
    let r = exec(&mut s, "anime.check", json!({"path": path}))?;
    check(r["ok"] == true, "anime.check finds no errors", &r["problems"])?;
    save(ctx, &mut s, "projects/11_anime.fcproj")
}

/// Optional: narration spoken by a voice app on this computer. Never committed or shared by us.
pub fn speech(ctx: &mut Ctx, engine: &str) -> Result<()> {
    let mut s = session("ナレーション", 1920, 1080)?;
    let v = demo(&mut s, "Aurora")?;
    place(&mut s, v, 0.0, Some(20.0), true, "A3")?;
    // saving first puts the generated audio in speech/Narration/ beside the project
    save(ctx, &mut s, "speech/narration.fcproj")?;
    exec(&mut s, "tts.synthesize", json!({"engine": engine, "script": text::NARRATION, "time": 0}))?;
    exec(&mut s, "file.save", json!({}))?;
    let credits = ctx.path("CREDITS.txt")?;
    exec(&mut s, "tts.exportCredits", json!({"path": credits}))?;
    println!("    ok: narration and CREDITS.txt are written");
    Ok(())
}
