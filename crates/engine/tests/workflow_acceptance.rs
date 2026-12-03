//! Workflow acceptance: one real job, end to end, driven only through engine commands (what the
//! CLI, MCP and the UI dispatch), with ffmpeg / ffprobe judging the delivered files.
//!
//! An interview and a B-roll shot (made by ffmpeg) are imported; the interview is cut and its
//! head ripple-deleted; the B-roll goes on V2, is trimmed and brightened with Lumetri; a Japanese
//! caption is added and exported as SRT; the sequence is delivered as H.264 / AAC with loudness
//! normalisation; and the edit survives an FCPXML round trip.
//! Each step checks the timeline, so a regression names the step that broke.
//!
//! Also: a podcast (three rates of audio-only sources mixed, bed ducked and faded, loudness-
//! normalised WAV and FLAC, AAF round trip) and a camera-card job (MXF + MTS + 30 fps phone clip in
//! a 25 fps sequence, ripple trim, dissolve, black-and-white grade, ProRes and H.264 masters,
//! FCP 7 XML / OTIO / AAF round trips and an EDL).

use std::path::{Path, PathBuf};
use std::process::Command;

use filmcraft_engine::Session;
use serde_json::{Value, json};

const TPS: f64 = 254_016_000_000.0;

fn secs(t: &Value) -> f64 {
    t.as_i64().unwrap_or(i64::MIN) as f64 / TPS
}

fn out_dir() -> PathBuf {
    let d = filmcraft_testkit::fixtures_dir("engine").join(format!("workflow 受け入れ {}", std::process::id()));
    let _ = std::fs::remove_dir_all(&d);
    std::fs::create_dir_all(&d).unwrap();
    d
}

fn ffmpeg(ff: &Path, args: &[&str]) -> Vec<u8> {
    let o = Command::new(ff).args(["-v", "error", "-y"]).args(args).output().unwrap();
    assert!(o.status.success(), "ffmpeg {args:?}: {}", String::from_utf8_lossy(&o.stderr));
    o.stdout
}

fn run(s: &mut Session, id: &str, p: Value) -> Value {
    s.execute(id, p.clone()).unwrap_or_else(|e| panic!("{id} {p}: {e}"))
}

/// Video track `n` of the active sequence: (clip id, start s, end s, item id) per clip.
fn track(s: &mut Session, n: usize) -> Vec<(u64, f64, f64, u64)> {
    let q = run(s, "sequence.inspect", json!({}));
    q["video"][n]["items"]
        .as_array()
        .map(|a| {
            a.iter()
                .map(|c| {
                    let start = secs(&c["start"]);
                    (c["clip"].as_u64().unwrap(), start, start + secs(&c["duration"]), c["item"].as_u64().unwrap_or(0))
                })
                .collect()
        })
        .unwrap_or_default()
}

fn close(a: f64, b: f64) -> bool {
    (a - b).abs() < 0.05
}

#[test]
fn interview_cut_broll_colour_captions_and_delivery() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir();

    // ---- footage: a 6 s interview (picture + quiet speech-like tone) and a 4 s silent B-roll
    let interview = d.join("インタビュー.mp4");
    ffmpeg(
        &ff,
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:sample_rate=48000,volume=0.05",
            "-t",
            "6",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            interview.to_str().unwrap(),
        ],
    );
    let broll = d.join("B-roll 夜景.mov");
    ffmpeg(&ff, &["-f", "lavfi", "-i", "mandelbrot=size=640x360:rate=25", "-t", "4", "-c:v", "libx264", "-pix_fmt", "yuv420p", broll.to_str().unwrap()]);

    let mut s = Session::default();
    // ---- 1. import
    let r = run(&mut s, "file.import", json!({"paths": [interview, broll]}));
    assert_eq!(r["errors"].as_array().map(Vec::len), Some(0), "{r}");
    let items: Vec<u64> = r["items"].as_array().unwrap().iter().filter_map(Value::as_u64).collect();
    let [iv, br] = items[..] else { panic!("two items: {r}") };

    // ---- 2. a sequence from the interview (its settings follow the clip)
    run(&mut s, "file.newSequenceFromClip", json!({"items": [iv]}));
    let v1 = track(&mut s, 0);
    assert_eq!(v1.len(), 1);
    assert!(close(v1[0].2, 6.0), "interview fills 6 s: {v1:?}");

    // ---- 3. cut at 1 s and ripple-delete the head (the linked audio goes with it)
    run(&mut s, "timeline.razor", json!({"seconds": 1.0}));
    let v1 = track(&mut s, 0);
    assert_eq!(v1.len(), 2, "razor made two clips: {v1:?}");
    run(&mut s, "edit.rippleDelete", json!({"clips": [v1[0].0]}));
    let v1 = track(&mut s, 0);
    assert_eq!(v1.len(), 1);
    assert!(close(v1[0].1, 0.0) && close(v1[0].2, 5.0), "rippled to 0..5 s: {v1:?}");
    let q = run(&mut s, "sequence.inspect", json!({}));
    let a1 = q["audio"][0]["items"].as_array().cloned().unwrap_or_default();
    assert_eq!(a1.len(), 1, "linked audio rippled too: {a1:?}");
    assert!(close(secs(&a1[0]["duration"]), 5.0));

    // ---- 4. B-roll on V2 at 2 s, trimmed to 2 s
    run(&mut s, "timeline.place", json!({"item": br, "track": "V2", "seconds": 2.0}));
    let v2 = track(&mut s, 1);
    assert_eq!(v2.len(), 1, "B-roll on V2: {v2:?}");
    assert!(close(v2[0].1, 2.0) && close(v2[0].2, 6.0), "{v2:?}");
    run(&mut s, "timeline.trim", json!({"clip": v2[0].0, "edge": "out", "mode": "regular", "delta": (-2.0 * TPS) as i64}));
    let v2 = track(&mut s, 1);
    assert!(close(v2[0].1, 2.0) && close(v2[0].2, 4.0), "trimmed to 2..4 s: {v2:?}");
    let broll_clip = v2[0].0;

    // ---- 5. colour: Lumetri exposure +1 on the B-roll
    run(&mut s, "effects.apply", json!({"clips": [broll_clip], "effect": "lumetri"}));
    run(&mut s, "effects.setParam", json!({"clip": broll_clip, "effect": "lumetri", "param": "exposure", "value": 1.0}));

    // ---- 6. a Japanese caption, exported as SRT
    run(&mut s, "captions.newTrack", json!({"format": "Subtitle", "language": "ja"}));
    run(&mut s, "captions.add", json!({"text": "こんにちは、FilmCraft です", "seconds": 0.6, "durationSeconds": 2.0}));
    let srt = d.join("字幕.srt");
    run(&mut s, "captions.export", json!({"path": srt}));
    let text = std::fs::read_to_string(&srt).expect("SRT is UTF-8");
    assert!(text.contains("こんにちは、FilmCraft です"), "{text}");
    assert!(text.contains("00:00:00,600 --> 00:00:02,600"), "{text}");

    // ---- 7. deliver: H.264 / AAC, loudness normalised to -16 LUFS
    let mp4 = d.join("納品 -16LUFS.mp4");
    let r = run(
        &mut s,
        "file.exportMedia",
        json!({"path": mp4, "format": "h264", "wait": true, "settings": {"effects": {"loudness": {"enabled": true, "target_lufs": -16.0, "true_peak_dbtp": -1.0}}}}),
    );
    // 125, or 126 where this ffmpeg's AAC runs a few ms past the video (no edit list): the
    // sequence lasts as long as its longest track
    assert!(r["result"]["frames"].as_u64().is_some_and(|f| f == 125 || f == 126), "5 s at 25 fps: {r}");
    let probe =
        Command::new(&fp).args(["-v", "error", "-show_entries", "stream=codec_name,width,height:format=duration", "-of", "json"]).arg(&mp4).output().unwrap();
    let pj: Value = serde_json::from_slice(&probe.stdout).unwrap();
    let codecs: Vec<&str> = pj["streams"].as_array().unwrap().iter().filter_map(|x| x["codec_name"].as_str()).collect();
    assert_eq!(codecs, ["h264", "aac"], "{pj}");
    let dur: f64 = pj["format"]["duration"].as_str().and_then(|x| x.parse().ok()).unwrap_or(0.0);
    assert!((dur - 5.0).abs() < 0.1, "duration {dur}");
    // integrated loudness by ffmpeg's EBU R128 meter
    let o = Command::new(&ff).args(["-hide_banner", "-nostats", "-i"]).arg(&mp4).args(["-af", "ebur128", "-f", "null", "-"]).output().unwrap();
    let log = String::from_utf8_lossy(&o.stderr);
    let lufs: f64 = log
        .rsplit("Integrated loudness:")
        .next()
        .and_then(|t| t.split("I:").nth(1))
        .and_then(|t| t.split_whitespace().next())
        .and_then(|t| t.parse().ok())
        .unwrap_or_else(|| panic!("no ebur128 summary: {log}"));
    assert!((lufs + 16.0).abs() <= 1.0, "integrated loudness {lufs} LUFS, wanted -16 ±1");

    // the B-roll is on top from 2 to 4 s and brighter than the source (Lumetri +1 stop)
    let luma = |file: &Path, at: f64| -> f64 {
        let raw = ffmpeg(&ff, &["-ss", &at.to_string(), "-i", file.to_str().unwrap(), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"]);
        raw.iter().map(|&v| v as f64).sum::<f64>() / raw.len().max(1) as f64
    };
    let (out_broll, src_broll, out_interview) = (luma(&mp4, 3.0), luma(&broll, 1.0), luma(&mp4, 1.0));
    assert!(out_broll > src_broll + 10.0, "Lumetri brightened the B-roll: {out_broll:.1} vs source {src_broll:.1}");
    assert!((out_broll - out_interview).abs() > 5.0, "V2 covers V1 at 3 s");

    // ---- 8. interchange: FCPXML out and back in keeps the edit
    let xml = d.join("編集.fcpxml");
    run(&mut s, "file.exportFcpxml", json!({"path": xml}));
    let mut s2 = Session::default();
    let r = run(&mut s2, "file.import", json!({"paths": [xml]}));
    assert_eq!(r["errors"].as_array().map(Vec::len), Some(0), "{r}");
    let seq = s2.project.items.values().find(|i| matches!(i.kind, filmcraft_project::ItemKind::Sequence(_))).map(|i| i.id);
    let seq = seq.expect("a sequence came back");
    run(&mut s2, "sequence.open", json!({"item": seq.0}));
    let (v1, v2) = (track(&mut s2, 0), track(&mut s2, 1));
    assert!(v1.len() == 1 && close(v1[0].1, 0.0) && close(v1[0].2, 5.0), "V1 after the round trip: {v1:?}");
    assert!(v2.len() == 1 && close(v2[0].1, 2.0) && close(v2[0].2, 4.0), "V2 after the round trip: {v2:?}");

    let _ = std::fs::remove_dir_all(&d);
}

/// A second job, end to end: two camera angles of one event (a shared clap in their sound) are
/// synchronised into a multi-camera source sequence by audio, cut between angles, mixed (one
/// track down, one muted), captioned and burned in, sent through the export queue, and the
/// project survives save and reopen.
#[test]
fn multicam_mix_burned_captions_queue_and_reopen() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = filmcraft_testkit::fixtures_dir("engine").join(format!("workflow マルチカム {}", std::process::id()));
    let _ = std::fs::remove_dir_all(&d);
    std::fs::create_dir_all(&d).unwrap();

    // ---- two angles: different pictures, the same clap 1 s / 1.5 s into each recording
    let mut angles = Vec::new();
    for (i, (src, delay)) in [("testsrc2=size=640x360:rate=25", 1000), ("mandelbrot=size=640x360:rate=25", 1500)].iter().enumerate() {
        let p = d.join(format!("カメラ{}.mp4", i + 1));
        let clap = format!("sine=frequency=1000:sample_rate=48000:duration=0.1,adelay={delay}|{delay},apad=whole_dur=6");
        ffmpeg(
            &ff,
            &[
                "-f",
                "lavfi",
                "-i",
                src,
                "-f",
                "lavfi",
                "-i",
                &clap,
                "-t",
                "6",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                p.to_str().unwrap(),
            ],
        );
        angles.push(p);
    }
    let mut s = Session::default();
    let r = run(&mut s, "file.import", json!({"paths": angles.iter().map(|p| p.to_string_lossy()).collect::<Vec<_>>()}));
    let items: Vec<u64> = r["items"].as_array().unwrap().iter().filter_map(Value::as_u64).collect();
    assert_eq!(items.len(), 2, "{r}");

    // ---- multi-camera source sequence, synchronised by audio
    let mc = run(&mut s, "clip.createMulticam", json!({"items": items, "method": "audio", "name": "イベント マルチカム"}));
    let mc_item = mc["item"].as_u64().or_else(|| mc["sequence"].as_u64()).unwrap_or_else(|| panic!("multicam item: {mc}"));
    run(&mut s, "file.newSequence", json!({"name": "本編", "width": 640, "height": 360, "fps": 25}));
    run(&mut s, "timeline.place", json!({"item": mc_item, "track": "V1", "seconds": 0.0}));
    let v1 = track(&mut s, 0);
    assert_eq!(v1.len(), 1, "{v1:?}");
    // cut to camera 2 at 2 s
    run(&mut s, "playhead.set", json!({"seconds": 2.0}));
    run(&mut s, "timeline.select", json!({"clips": [v1[0].0]}));
    // Ctrl+2: an edit at the playhead and camera 2 from there (a plain 2 only switches the clip)
    run(&mut s, "multicam.cutToCamera", json!({"camera": 2, "time": (2.0 * TPS) as i64}));
    let v1 = track(&mut s, 0);
    assert_eq!(v1.len(), 2, "the cut splits the multi-camera clip: {v1:?}");
    assert!(close(v1[1].1, 2.0), "{v1:?}");

    // ---- mix: A1 down 6 dB
    run(&mut s, "mixer.setStrip", json!({"strip": "A1", "volumeDb": -6.0}));
    let mixer = run(&mut s, "mixer.inspect", json!({}));
    assert!(mixer.to_string().contains("-6"), "{mixer}");

    // ---- captions, burned in
    run(&mut s, "captions.newTrack", json!({"format": "Subtitle", "language": "ja"}));
    run(&mut s, "captions.add", json!({"text": "乾杯！", "seconds": 0.5, "durationSeconds": 3.0}));
    let list = run(&mut s, "captions.list", json!({}));
    assert!(list.to_string().contains("乾杯"), "{list}");

    // ---- the export queue: plain and burned-in versions
    let plain = d.join("本編.mp4");
    let burned = d.join("本編 字幕入り.mp4");
    run(&mut s, "export.queue.add", json!({"format": "h264", "path": plain.to_string_lossy()}));
    run(&mut s, "export.queue.add", json!({"format": "h264", "path": burned.to_string_lossy(), "burnCaptions": true}));
    let q = run(&mut s, "export.queue.list", json!({}));
    assert_eq!(q["items"].as_array().map(Vec::len).or_else(|| q.as_array().map(Vec::len)), Some(2), "{q}");
    run(&mut s, "export.queue.start", json!({"wait": true}));
    for p in [&plain, &burned] {
        let o = Command::new(&fp).args(["-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0"]).arg(p).output().unwrap();
        let dur: f64 = String::from_utf8_lossy(&o.stdout).trim().parse().unwrap_or(0.0);
        assert!(dur > 5.0, "{} lasts {dur} s", p.display());
    }
    // the burned-in version differs from the plain one where the caption is (1 s in)
    let grab = |p: &Path| ffmpeg(&ff, &["-ss", "1.0", "-i", p.to_str().unwrap(), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"]);
    let (a, b) = (grab(&plain), grab(&burned));
    let diff = a.iter().zip(&b).filter(|(x, y)| x.abs_diff(**y) > 40).count();
    assert!(diff > 500, "the caption is burned in ({diff} pixels differ)");

    // ---- save and reopen
    let proj = d.join("イベント.fcproj");
    run(&mut s, "file.saveAs", json!({"path": proj.to_string_lossy()}));
    let before = run(&mut s, "sequence.inspect", json!({}));
    let mut t = Session::default();
    run(&mut t, "file.open", json!({"path": proj.to_string_lossy()}));
    let after = run(&mut t, "sequence.inspect", json!({}));
    assert_eq!(before["video"], after["video"], "the cut survives save / open");
    assert_eq!(before["captions"].to_string(), after["captions"].to_string());
    let _ = std::fs::remove_dir_all(&d);
}

/// Integrated loudness (LUFS) by ffmpeg's EBU R128 meter.
fn lufs(ff: &Path, file: &Path) -> f64 {
    let o = Command::new(ff).args(["-hide_banner", "-nostats", "-i"]).arg(file).args(["-af", "ebur128", "-f", "null", "-"]).output().unwrap();
    let log = String::from_utf8_lossy(&o.stderr);
    log.rsplit("Integrated loudness:")
        .next()
        .and_then(|t| t.split("I:").nth(1))
        .and_then(|t| t.split_whitespace().next())
        .and_then(|t| t.parse().ok())
        .unwrap_or_else(|| panic!("no ebur128 summary: {log}"))
}

/// The first channel as f32 samples at 48 kHz (not a downmix: ffmpeg folds stereo to mono at
/// −3 dB per side, which would make a mono source look 3 dB louder in a stereo mix).
fn pcm(ff: &Path, file: &Path) -> Vec<f32> {
    let raw = ffmpeg(ff, &["-i", file.to_str().unwrap(), "-vn", "-af", "pan=mono|c0=c0", "-ar", "48000", "-f", "f32le", "-"]);
    raw.as_chunks::<4>().0.iter().map(|b| f32::from_le_bytes(*b)).collect()
}

/// RMS of `x` from `a` to `b` seconds (48 kHz).
fn rms(x: &[f32], a: f64, b: f64) -> f64 {
    let s = x.get((a * 48_000.0) as usize..(b * 48_000.0) as usize).unwrap_or(&[]);
    (s.iter().map(|v| (*v as f64).powi(2)).sum::<f64>() / s.len().max(1) as f64).sqrt()
}

/// Audio track `n` of the active sequence: (clip id, start s, end s).
fn audio_track(s: &mut Session, n: usize) -> Vec<(u64, f64, f64)> {
    let q = run(s, "sequence.inspect", json!({}));
    q["audio"][n]["items"]
        .as_array()
        .map(|a| {
            a.iter()
                .map(|c| {
                    let start = secs(&c["start"]);
                    (c["clip"].as_u64().unwrap(), start, start + secs(&c["duration"]))
                })
                .collect()
        })
        .unwrap_or_default()
}

/// A podcast, audio only: two voices recorded at different rates (96 kHz 24-bit stereo, 22.05 kHz
/// mono) and a 44.1 kHz FLAC music bed are laid out on three tracks, the bed is turned down 12 dB
/// and faded out, the mix is loudness-normalised and delivered as WAV and FLAC, and the edit
/// survives an AAF round trip.
#[test]
fn podcast_mix_normalise_deliver_and_aaf_round_trip() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = filmcraft_testkit::fixtures_dir("engine").join(format!("workflow ポッドキャスト {}", std::process::id()));
    let _ = std::fs::remove_dir_all(&d);
    std::fs::create_dir_all(&d).unwrap();
    let host = d.join("ホスト 96k.wav");
    let guest = d.join("ゲスト 22k.wav");
    let bed = d.join("BGM 44k.flac");
    // voices: tones with a slow syllable-like envelope; the bed a quieter, higher tone
    ffmpeg(
        &ff,
        &[
            "-f",
            "lavfi",
            "-i",
            "aevalsrc='0.3*sin(2*PI*200*t)*(0.6+0.4*sin(2*PI*3*t))|0.3*sin(2*PI*200*t)*(0.6+0.4*sin(2*PI*3*t))':s=96000:d=3",
            "-c:a",
            "pcm_s24le",
            host.to_str().unwrap(),
        ],
    );
    ffmpeg(&ff, &["-f", "lavfi", "-i", "aevalsrc='0.3*sin(2*PI*300*t)*(0.6+0.4*sin(2*PI*2.5*t))':s=22050:d=3", "-c:a", "pcm_s16le", guest.to_str().unwrap()]);
    ffmpeg(&ff, &["-f", "lavfi", "-i", "aevalsrc='0.2*sin(2*PI*1500*t)':s=44100:d=8", "-c:a", "flac", bed.to_str().unwrap()]);

    let mut s = Session::default();
    let r = run(&mut s, "file.import", json!({"paths": [host, guest, bed]}));
    assert_eq!(r["errors"].as_array().map(Vec::len), Some(0), "{r}");
    let items: Vec<u64> = r["items"].as_array().unwrap().iter().filter_map(Value::as_u64).collect();
    let [h, g, b] = items[..] else { panic!("three items: {r}") };
    run(&mut s, "file.newSequence", json!({"name": "ポッドキャスト #1", "width": 1280, "height": 720, "fps": 25, "video": 1, "audio": 3}));
    // host 0–3 s on A1, guest 4–7 s on A2 (a 1 s pause between them), the bed under all of it on A3
    run(&mut s, "timeline.place", json!({"item": h, "audioTrack": "A1", "seconds": 0.0}));
    run(&mut s, "timeline.place", json!({"item": g, "audioTrack": "A2", "seconds": 4.0}));
    run(&mut s, "timeline.place", json!({"item": b, "audioTrack": "A3", "seconds": 0.0}));
    let (a1, a2, a3) = (audio_track(&mut s, 0), audio_track(&mut s, 1), audio_track(&mut s, 2));
    assert!(a1.len() == 1 && close(a1[0].1, 0.0) && close(a1[0].2, 3.0), "A1 {a1:?}");
    assert!(a2.len() == 1 && close(a2[0].1, 4.0) && close(a2[0].2, 7.0), "A2 {a2:?}");
    assert!(a3.len() == 1 && close(a3[0].1, 0.0) && close(a3[0].2, 8.0), "A3 {a3:?}");
    // trim the bed to end with the guest, turn it down 12 dB, fade it out
    run(&mut s, "timeline.trim", json!({"clip": a3[0].0, "edge": "out", "mode": "regular", "delta": -(TPS as i64)}));
    run(&mut s, "timeline.select", json!({"clips": [a3[0].0]}));
    run(&mut s, "clip.audioGain", json!({"mode": "adjust", "db": -12.0}));
    run(&mut s, "sequence.applyAudioTransition", json!({"clip": a3[0].0, "edge": "out", "frames": 25}));
    let a3 = audio_track(&mut s, 2);
    assert!(close(a3[0].2, 7.0), "bed trimmed to 7 s: {a3:?}");

    // deliver: WAV loudness-normalised for podcasts, and FLAC
    let wav = d.join("配信 podcast.wav");
    run(&mut s, "file.exportMedia", json!({"path": wav, "format": "wav", "wait": true, "loudness": -16.0, "truePeakDbtp": -1.0}));
    let flac = d.join("アーカイブ.flac");
    run(&mut s, "file.exportMedia", json!({"path": flac, "format": "flac", "wait": true}));
    for f in [&wav, &flac] {
        let o =
            Command::new(&fp).args(["-v", "error", "-show_entries", "stream=codec_type,sample_rate:format=duration", "-of", "json"]).arg(f).output().unwrap();
        let p: Value = serde_json::from_slice(&o.stdout).unwrap();
        let dur: f64 = p["format"]["duration"].as_str().and_then(|x| x.parse().ok()).unwrap_or(0.0);
        assert!((dur - 7.0).abs() < 0.05, "{}: {p}", f.display());
        assert_eq!(p["streams"][0]["sample_rate"], "48000", "{}: {p}", f.display());
        assert_eq!(p["streams"].as_array().map(Vec::len), Some(1), "audio only: {p}");
    }
    let loud = lufs(&ff, &wav);
    assert!((loud + 16.0).abs() <= 1.0, "integrated loudness {loud} LUFS, wanted -16 ±1");

    // the mix: the bed sits 12 dB lower relative to the host than in the sources, the pause has
    // only the bed, and the fade takes the bed out by the end
    let (out, src_host, src_bed) = (pcm(&ff, &flac), pcm(&ff, &host), pcm(&ff, &bed));
    let bed_only = rms(&out, 3.2, 3.8);
    let host_plus_bed = rms(&out, 0.5, 2.5);
    let host_out = (host_plus_bed.powi(2) - bed_only.powi(2)).max(0.0).sqrt();
    let ratio_out = 20.0 * (bed_only / host_out).log10();
    let ratio_src = 20.0 * (rms(&src_bed, 3.2, 3.8) / rms(&src_host, 0.5, 2.5)).log10();
    let host_gain = 20.0 * (host_out / rms(&src_host, 0.5, 2.5)).log10();
    let bed_gain = 20.0 * (bed_only / rms(&src_bed, 3.2, 3.8)).log10();
    eprintln!("bed vs host: source {ratio_src:.1} dB, mix {ratio_out:.1} dB; host {host_gain:.1} dB, bed {bed_gain:.1} dB");
    assert!((ratio_out - (ratio_src - 12.0)).abs() < 0.5, "bed {ratio_out:.1} dB under the host, wanted {:.1}", ratio_src - 12.0);
    assert!(host_gain.abs() < 0.5 && (bed_gain + 12.0).abs() < 0.5, "unnormalised FLAC: host {host_gain:.1} dB, bed {bed_gain:.1} dB");
    // the 22.05 kHz guest keeps its pitch (300 Hz) in the 48 kHz mix
    let guest_seg = out.get(4 * 48_000 + 12_000..6 * 48_000).unwrap();
    let bed_seg = out.get(3 * 48_000 + 12_000..3 * 48_000 + 36_000).unwrap();
    let goertzel = |x: &[f32], f: f64| -> f64 {
        let w = 2.0 * std::f64::consts::PI * f / 48_000.0;
        let (mut s1, mut s2) = (0.0f64, 0.0f64);
        for v in x {
            let s0 = *v as f64 + 2.0 * w.cos() * s1 - s2;
            s2 = s1;
            s1 = s0;
        }
        (s1 * s1 + s2 * s2 - 2.0 * w.cos() * s1 * s2).sqrt() / x.len() as f64
    };
    assert!(goertzel(guest_seg, 300.0) > 10.0 * goertzel(guest_seg, 300.0 * 22_050.0 / 48_000.0), "the guest is at 300 Hz");
    assert!(goertzel(bed_seg, 1500.0) > 10.0 * goertzel(bed_seg, 1500.0 * 44_100.0 / 48_000.0), "the bed is at 1500 Hz");
    // the bed (1500 Hz; the guest talks over it) fades out over its last second
    let bed_at = |a: f64, b: f64| goertzel(out.get((a * 48_000.0) as usize..(b * 48_000.0) as usize).unwrap(), 1500.0);
    let (full, mid, end) = (bed_at(5.0, 5.9), bed_at(6.45, 6.55), bed_at(6.9, 7.0));
    eprintln!("bed level: before the fade {full:.4}, halfway {mid:.4}, last 0.1 s {end:.4}");
    assert!(mid < full * 0.85 && mid > full * 0.5 && end < full * 0.15, "fade out: {full} → {mid} → {end}");

    // AAF out (audio embedded) and back in keeps the three tracks
    let aaf = d.join("ポッドキャスト.aaf");
    run(&mut s, "file.exportAaf", json!({"path": aaf, "audio": "embedded"}));
    let mut t = Session::default();
    let r = run(&mut t, "file.importAaf", json!({"path": aaf}));
    let seq = t.project.items.values().find(|i| matches!(i.kind, filmcraft_project::ItemKind::Sequence(_))).map(|i| i.id);
    let seq = seq.unwrap_or_else(|| panic!("a sequence came back: {r}"));
    run(&mut t, "sequence.open", json!({"item": seq.0}));
    let back: Vec<Vec<(f64, f64)>> = (0..3).map(|n| audio_track(&mut t, n).iter().map(|c| (c.1, c.2)).collect()).collect();
    assert_eq!(back.iter().map(Vec::len).collect::<Vec<_>>(), [1, 1, 1], "{back:?}");
    for (n, (a, b)) in [(0.0, 3.0), (4.0, 7.0), (0.0, 7.0)].iter().enumerate() {
        assert!(close(back[n][0].0, *a) && close(back[n][0].1, *b), "A{} after AAF: {:?}", n + 1, back[n]);
    }
    let _ = std::fs::remove_dir_all(&d);
}

/// A camera-card job: an XDCAM-style MXF, an AVCHD-style MTS and a 30 fps phone clip are
/// assembled into a 25 fps 720p sequence, trimmed with a ripple, joined by a cross dissolve, one
/// shot graded to black-and-white, delivered as a ProRes master and an H.264 web file, and the
/// cut survives FCP 7 XML, AAF and OTIO round trips and an EDL.
#[test]
fn camera_cards_assemble_grade_master_and_interchange() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = filmcraft_testkit::fixtures_dir("engine").join(format!("workflow カメラカード {}", std::process::id()));
    let _ = std::fs::remove_dir_all(&d);
    std::fs::create_dir_all(&d).unwrap();
    let xd = d.join("C0001.MXF");
    let mts = d.join("00000.MTS");
    let phone = d.join("IMG_0420.MOV");
    let tone = |f: u32| format!("sine=frequency={f}:sample_rate=48000");
    ffmpeg(
        &ff,
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1280x720:rate=25",
            "-f",
            "lavfi",
            "-i",
            &tone(440),
            "-t",
            "4",
            "-c:v",
            "mpeg2video",
            "-pix_fmt",
            "yuv422p",
            "-b:v",
            "15M",
            "-g",
            "12",
            "-c:a",
            "pcm_s24le",
            "-ac",
            "1",
            "-f",
            "mxf",
            xd.to_str().unwrap(),
        ],
    );
    ffmpeg(
        &ff,
        &[
            "-f",
            "lavfi",
            "-i",
            "smptehdbars=size=1280x720:rate=25",
            "-f",
            "lavfi",
            "-i",
            &tone(550),
            "-t",
            "4",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-f",
            "mpegts",
            "-mpegts_m2ts_mode",
            "1",
            mts.to_str().unwrap(),
        ],
    );
    ffmpeg(
        &ff,
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=1280x720:rate=30",
            "-f",
            "lavfi",
            "-i",
            &tone(660),
            "-t",
            "4",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            phone.to_str().unwrap(),
        ],
    );
    let mut s = Session::default();
    let r = run(&mut s, "file.import", json!({"paths": [xd, mts, phone]}));
    assert_eq!(r["errors"].as_array().map(Vec::len), Some(0), "{r}");
    let items: Vec<u64> = r["items"].as_array().unwrap().iter().filter_map(Value::as_u64).collect();
    let [ix, im, ip] = items[..] else { panic!("three items: {r}") };
    run(&mut s, "file.newSequence", json!({"name": "本編 720p25", "width": 1280, "height": 720, "fps": 25}));
    // assemble end to end, then ripple-trim 1 s off the end of the first shot
    run(&mut s, "timeline.place", json!({"item": ix, "track": "V1", "seconds": 0.0}));
    run(&mut s, "timeline.place", json!({"item": im, "track": "V1", "seconds": 4.0}));
    run(&mut s, "timeline.place", json!({"item": ip, "track": "V1", "seconds": 8.0}));
    let v1 = track(&mut s, 0);
    assert_eq!(v1.len(), 3, "{v1:?}");
    run(&mut s, "timeline.trim", json!({"clip": v1[0].0, "edge": "out", "mode": "ripple", "delta": -(TPS as i64)}));
    let v1 = track(&mut s, 0);
    let spans: Vec<(f64, f64)> = v1.iter().map(|c| (c.1, c.2)).collect();
    let want = [(0.0, 3.0), (3.0, 7.0), (7.0, 11.0)];
    assert!(spans.iter().zip(&want).all(|(a, b)| close(a.0, b.0) && close(a.1, b.1)), "after the ripple trim: {spans:?}");
    let a1 = audio_track(&mut s, 0);
    assert!(a1.len() == 3 && close(a1[1].1, 3.0) && close(a1[2].1, 7.0), "linked audio rippled too: {a1:?}");
    // a 12-frame cross dissolve into the phone shot; the phone shot graded to black-and-white
    run(&mut s, "sequence.applyVideoTransition", json!({"clip": v1[2].0, "edge": "in", "frames": 12}));
    run(&mut s, "effects.apply", json!({"clips": [v1[2].0], "effect": "lumetri"}));
    run(&mut s, "effects.setParam", json!({"clip": v1[2].0, "effect": "lumetri", "param": "saturation", "value": 0.0}));

    // masters
    let master = d.join("マスター ProRes.mov");
    let web = d.join("Web H264.mp4");
    run(&mut s, "file.exportMedia", json!({"path": master, "format": "prores", "proresProfile": "lt", "wait": true}));
    run(&mut s, "file.exportMedia", json!({"path": web, "format": "h264", "wait": true}));
    for (f, codec) in [(&master, "prores"), (&web, "h264")] {
        let o = Command::new(&fp)
            .args([
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,codec_name,width,height,r_frame_rate,color_primaries,color_transfer:format=duration",
                "-of",
                "json",
            ])
            .arg(f)
            .output()
            .unwrap();
        let p: Value = serde_json::from_slice(&o.stdout).unwrap();
        let v = p["streams"].as_array().and_then(|a| a.iter().find(|x| x["codec_type"] == "video")).cloned().unwrap_or_default();
        assert_eq!(v["codec_name"], codec, "{p}");
        assert_eq!((v["width"].as_u64(), v["height"].as_u64(), v["r_frame_rate"].as_str()), (Some(1280), Some(720), Some("25/1")), "{p}");
        assert_eq!(v["color_primaries"], "bt709", "{}: Rec. 709 tags: {p}", f.display());
        let dur: f64 = p["format"]["duration"].as_str().and_then(|x| x.parse().ok()).unwrap_or(0.0);
        assert!((dur - 11.0).abs() < 0.1, "{}: {dur} s", f.display());
        assert!(p["streams"].as_array().is_some_and(|a| a.iter().any(|x| x["codec_type"] == "audio")), "{}: has sound", f.display());
    }
    // the phone shot is grey after the dissolve, the MTS shot is colour bars before it
    let chroma = |file: &Path, at: f64| -> f64 {
        let raw = ffmpeg(
            &ff,
            &["-ss", &at.to_string(), "-i", file.to_str().unwrap(), "-frames:v", "1", "-vf", "scale=64:36", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        );
        raw.as_chunks::<3>().0.iter().map(|p| (p[0] as f64 - p[1] as f64).abs() + (p[1] as f64 - p[2] as f64).abs()).sum::<f64>() / (raw.len() / 3) as f64
    };
    let (bars, bw) = (chroma(&master, 5.0), chroma(&master, 9.0));
    eprintln!("colourfulness: bars {bars:.1}, graded phone shot {bw:.1}");
    assert!(bars > 30.0 && bw < 3.0, "bars {bars:.1}, black-and-white {bw:.1}");

    // interchange: the three-shot cut comes back from every format
    let check = |what: &str, t: &mut Session| {
        let seq = t.project.items.values().find(|i| matches!(i.kind, filmcraft_project::ItemKind::Sequence(_))).map(|i| i.id);
        let seq = seq.unwrap_or_else(|| panic!("{what}: a sequence came back"));
        run(t, "sequence.open", json!({"item": seq.0}));
        let v1 = track(t, 0);
        let spans: Vec<(f64, f64)> = v1.iter().map(|c| (c.1, c.2)).collect();
        eprintln!("{what}: {spans:?}");
        // a transition may be represented as an overlap or a separate item; check cut points only
        assert!(spans.len() >= 3, "{what}: {spans:?}");
        assert!(close(spans[0].0, 0.0) && spans.last().is_some_and(|l| close(l.1, 11.0)), "{what}: {spans:?}");
        assert!(spans.iter().any(|sp| close(sp.0, 3.0) || close(sp.1, 3.0)), "{what}: no cut at 3 s: {spans:?}");
    };
    let xml = d.join("本編.xml");
    run(&mut s, "file.exportFcp7Xml", json!({"path": xml}));
    let mut t = Session::default();
    run(&mut t, "file.import", json!({"paths": [&xml]}));
    check("FCP 7 XML", &mut t);
    let otio = d.join("本編.otio");
    run(&mut s, "file.exportOtio", json!({"path": otio}));
    let mut t = Session::default();
    run(&mut t, "file.import", json!({"paths": [&otio]}));
    check("OTIO", &mut t);
    let aaf = d.join("本編.aaf");
    run(&mut s, "file.exportAaf", json!({"path": aaf, "audio": "linked"}));
    let mut t = Session::default();
    run(&mut t, "file.importAaf", json!({"path": aaf}));
    check("AAF", &mut t);
    let edl = d.join("本編.edl");
    run(&mut s, "file.exportEdl", json!({"path": edl}));
    let text = std::fs::read_to_string(&edl).unwrap();
    let events = text.lines().filter(|l| l.split_whitespace().next().is_some_and(|w| w.len() == 3 && w.chars().all(|c| c.is_ascii_digit()))).count();
    assert!(events >= 3, "three events (and a dissolve) in the EDL:\n{text}");
    assert!(text.contains("00:00:11:00"), "the EDL ends at 11 s:\n{text}");
    let _ = std::fs::remove_dir_all(&d);
}
