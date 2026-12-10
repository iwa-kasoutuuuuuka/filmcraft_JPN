//! Real-world media, imported, edited and delivered through engine commands, with ffmpeg /
//! ffprobe (external test oracles) making the files and judging the exports:
//!
//! - a portrait, variable-frame-rate phone clip with a flash and a beep at the same instant: the
//!   export stays portrait and as long, and picture and sound stay in sync;
//! - an iPhone-style HDR clip (HEVC Main 10, HLG, QuickTime): the export decodes and has a picture;
//! - a screen recording (VP9 + Opus WebM at 1366×768): size and audio survive;
//! - a long-GOP H.264 clip with B-frames cut in the middle: every exported frame is the source
//!   frame it should be;
//! - a download cut short: the export still completes;
//! - camera cards (XDCAM-style MPEG-2 4:2:2 MXF with timecode, Avid DNxHR MXF, AVCHD BDAV `.MTS`
//!   with AC-3 or AAC, HDV-style MPEG-2 transport stream), odd containers (DVD `.mpg`, MJPEG AVI,
//!   OBS-style MKV with FLAC, ProRes MOV with 24-bit PCM, 16 kHz 3GP, VP9 / Opus WebM), a MOV whose
//!   sound starts late and a screen recording with long held frames: cut, exported, and the
//!   flash and the beep land where they should, together;
//! - audio-only files at 22.05 / 24 / 32 / 44.1 / 88.2 / 96 kHz (WAV, FLAC, MP3, M4A, AIFF, Opus):
//!   length, timing and pitch survive;
//! - damaged files (cut short, garbage runs, zeroed heads, bit flips, empty, random) in nine
//!   containers: imported or refused with an error, never a panic;
//! - BT.601, BT.709 and full-range sources: the delivered colour matches the source (ffmpeg
//!   converting both by their tags).
//!
//! Interlaced H.264 (AVCHD 1080i) is not decoded yet: that test is `#[ignore]`d.

use std::path::{Path, PathBuf};
use std::process::Command;

use filmcraft_engine::Session;
use serde_json::{Value, json};

fn out_dir(name: &str) -> PathBuf {
    let d = filmcraft_testkit::fixtures_dir("engine").join(format!("real-media {name} {}", std::process::id()));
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

/// Import one file and make a sequence from it (its settings follow the clip).
fn session_with(file: &Path) -> Session {
    let mut s = Session::default();
    let r = run(&mut s, "file.import", json!({"paths": [file]}));
    assert_eq!(r["errors"].as_array().map(Vec::len), Some(0), "{r}");
    let item = r["items"][0].as_u64().unwrap_or_else(|| panic!("imported: {r}"));
    run(&mut s, "file.newSequenceFromClip", json!({"items": [item]}));
    s
}

fn export(s: &mut Session, path: &Path, extra: Value) -> Value {
    let mut p = json!({"path": path, "format": "h264", "wait": true});
    if let (Some(o), Some(e)) = (p.as_object_mut(), extra.as_object()) {
        o.extend(e.clone());
    }
    run(s, "file.exportMedia", p)
}

fn probe(fp: &Path, file: &Path) -> Value {
    let o = Command::new(fp)
        .args(["-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,color_transfer:format=duration", "-of", "json"])
        .arg(file)
        .output()
        .unwrap();
    serde_json::from_slice(&o.stdout).unwrap()
}

fn stream<'a>(p: &'a Value, kind: &str) -> &'a Value {
    p["streams"].as_array().and_then(|a| a.iter().find(|s| s["codec_type"] == kind)).unwrap_or(&Value::Null)
}

fn duration(p: &Value) -> f64 {
    p["format"]["duration"].as_str().and_then(|x| x.parse().ok()).unwrap_or(0.0)
}

/// Presentation times (s, relative to the first) of the video frames.
fn frame_times(fp: &Path, file: &Path) -> Vec<f64> {
    let o = Command::new(fp).args(["-v", "error", "-select_streams", "v:0", "-show_entries", "frame=pts_time", "-of", "csv=p=0"]).arg(file).output().unwrap();
    let t: Vec<f64> = String::from_utf8_lossy(&o.stdout).lines().filter_map(|l| l.trim().trim_end_matches(',').parse().ok()).collect();
    let t0 = t.first().copied().unwrap_or(0.0);
    t.into_iter().map(|x| x - t0).collect()
}

/// Every frame as 8-bit grey at `w`×`h` (display orientation, every coded frame once).
fn grey_frames(ff: &Path, file: &Path, w: usize, h: usize) -> Vec<Vec<u8>> {
    let raw =
        ffmpeg(ff, &["-i", file.to_str().unwrap(), "-fps_mode", "passthrough", "-vf", &format!("scale={w}:{h}"), "-f", "rawvideo", "-pix_fmt", "gray", "-"]);
    raw.chunks_exact(w * h).map(<[u8]>::to_vec).collect()
}

fn mean(f: &[u8]) -> f64 {
    f.iter().map(|&v| v as f64).sum::<f64>() / f.len().max(1) as f64
}

/// Time of the first frame brighter than mid grey (the flash).
fn flash_time(ff: &Path, fp: &Path, file: &Path) -> f64 {
    let frames = grey_frames(ff, file, 16, 16);
    let times = frame_times(fp, file);
    let i = frames.iter().position(|f| mean(f) > 128.0).unwrap_or_else(|| panic!("{}: no flash", file.display()));
    times[i]
}

/// Time of the first loud audio sample (the beep), from the start of the file's timeline.
fn beep_time(ff: &Path, file: &Path) -> f64 {
    let pcm = ffmpeg(ff, &["-i", file.to_str().unwrap(), "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "-"]);
    let i = pcm.as_chunks::<2>().0.iter().position(|s| i16::from_le_bytes(*s).unsigned_abs() > 8000).unwrap_or_else(|| panic!("{}: no beep", file.display()));
    i as f64 / 48_000.0
}

fn psnr(a: &[u8], b: &[u8]) -> f64 {
    let mse = a.iter().zip(b).map(|(x, y)| (*x as f64 - *y as f64).powi(2)).sum::<f64>() / a.len().max(1) as f64;
    if mse == 0.0 { 99.0 } else { 10.0 * (255.0f64 * 255.0 / mse).log10() }
}

/// ffmpeg decodes the whole file without an error.
fn decodes_cleanly(ff: &Path, file: &Path) {
    let o = Command::new(ff).args(["-v", "error", "-i"]).arg(file).args(["-f", "null", "-"]).output().unwrap();
    assert!(o.status.success() && o.stderr.is_empty(), "{}: ffmpeg decode errors: {}", file.display(), String::from_utf8_lossy(&o.stderr));
}

#[test]
fn portrait_vfr_phone_clip_keeps_orientation_length_and_sync() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir("phone");
    // 4 s, every 7th frame held 20 ms longer (variable frame rate), B-frames, AAC; a white flash
    // and a 1 kHz beep both at 2.0 s of the file's timeline
    let base = d.join("landscape.mp4");
    ffmpeg(
        &ff,
        &[
            "-f",
            "lavfi",
            "-i",
            "color=c=0x303030:s=320x176:r=30,setpts='PTS+trunc(N/7)*0.02/TB',drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='between(t,2,2.06)'",
            "-f",
            "lavfi",
            "-i",
            "aevalsrc='0.8*sin(2*PI*1000*t)*between(t,2,2.06)':s=48000",
            "-t",
            "4",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-bf",
            "2",
            "-fps_mode",
            "vfr",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            base.to_str().unwrap(),
        ],
    );
    // as a phone held upright stores it: landscape pixels with a display rotation
    let clip = d.join("portrait 縦.mp4");
    ffmpeg(&ff, &["-display_rotation", "90", "-i", base.to_str().unwrap(), "-c", "copy", clip.to_str().unwrap()]);
    let gaps: Vec<f64> = frame_times(&fp, &clip).windows(2).map(|w| w[1] - w[0]).collect();
    assert!(gaps.iter().any(|g| (g - 1.0 / 30.0).abs() > 0.01), "the clip really is variable frame rate");

    let mut s = session_with(&clip);
    let out = d.join("delivery.mp4");
    let r = export(&mut s, &out, json!({}));
    assert!(r["result"]["frames"].as_u64().unwrap_or(0) > 0, "{r}");

    let p = probe(&fp, &out);
    let v = stream(&p, "video");
    assert_eq!((v["width"].as_u64(), v["height"].as_u64()), (Some(176), Some(320)), "portrait export: {p}");
    assert_eq!(stream(&p, "audio")["codec_name"], "aac", "{p}");
    let (src_len, out_len) = (duration(&probe(&fp, &clip)), duration(&p));
    assert!((out_len - src_len).abs() < 0.1, "length {out_len} s, source {src_len} s");
    decodes_cleanly(&ff, &out);

    // picture and sound: where the source has them, and together
    let (src_flash, src_beep) = (flash_time(&ff, &fp, &clip), beep_time(&ff, &clip));
    let (out_flash, out_beep) = (flash_time(&ff, &fp, &out), beep_time(&ff, &out));
    eprintln!("flash {src_flash:.3} → {out_flash:.3} s, beep {src_beep:.3} → {out_beep:.3} s");
    assert!((out_flash - src_flash).abs() <= 1.0 / 30.0 + 0.005, "flash moved: {src_flash} → {out_flash}");
    assert!((out_beep - src_beep).abs() <= 0.01, "beep moved: {src_beep} → {out_beep}");
    assert!((out_flash - out_beep).abs() <= 1.0 / 30.0 + 0.01, "out of sync: flash {out_flash}, beep {out_beep}");
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn iphone_style_hdr_hevc_mov_exports() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let encoders = Command::new(&ff).args(["-hide_banner", "-encoders"]).output().unwrap();
    if !String::from_utf8_lossy(&encoders.stdout).contains("libx265") {
        eprintln!("this ffmpeg has no libx265: skipped");
        return;
    }
    let d = out_dir("hdr");
    let clip = d.join("IMG_0001.MOV");
    ffmpeg(
        &ff,
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-t",
            "2",
            "-c:v",
            "libx265",
            "-x265-params",
            "log-level=error:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc:frame-threads=1",
            "-pix_fmt",
            "yuv420p10le",
            "-tag:v",
            "hvc1",
            "-color_primaries",
            "bt2020",
            "-color_trc",
            "arib-std-b67",
            "-colorspace",
            "bt2020nc",
            "-c:a",
            "aac",
            clip.to_str().unwrap(),
        ],
    );
    let mut s = session_with(&clip);
    // a sequence from an HDR clip works in its HDR space (as Premiere does)
    let q = run(&mut s, "sequence.inspect", json!({}));
    assert_eq!(q["settings"]["color"]["working"], "Rec2100Hlg", "{}", q["settings"]);
    for (name, extra, transfer) in [("as the sequence.mp4", json!({}), "arib-std-b67"), ("SDR.mp4", json!({"settings": {"sdr": true}}), "bt709")] {
        let out = d.join(name);
        let r = export(&mut s, &out, extra);
        // 60, or 61 where this ffmpeg's AAC runs a few ms past the video (no edit list) and the
        // clip, like the sequence made from it, lasts as long as its longest stream
        assert!(r["result"]["frames"].as_u64().is_some_and(|f| f == 60 || f == 61), "2 s at 30 fps: {r}");
        let p = probe(&fp, &out);
        assert!((duration(&p) - 2.0).abs() < 0.1, "{name}: {p}");
        decodes_cleanly(&ff, &out);
        // a picture, not black or flat
        let frames = grey_frames(&ff, &out, 64, 36);
        let m = mean(&frames[30]);
        let var = frames[30].iter().map(|&v| (v as f64 - m).powi(2)).sum::<f64>() / frames[30].len() as f64;
        eprintln!("{name}: transfer {}, mean luma {m:.1}, variance {var:.0}", stream(&p, "video")["color_transfer"]);
        assert!((20.0..235.0).contains(&m) && var > 100.0, "{name}: mean {m}, variance {var}");
        assert_eq!(stream(&p, "video")["color_transfer"], transfer, "{name}: {p}");
    }
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn screen_recording_keeps_its_size_and_sound() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir("screen");
    let clip = d.join("画面収録 1366x768.webm");
    ffmpeg(
        &ff,
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1366x768:rate=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-t",
            "1.2",
            "-c:v",
            "libvpx-vp9",
            "-deadline",
            "realtime",
            "-cpu-used",
            "8",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "libopus",
            clip.to_str().unwrap(),
        ],
    );
    let mut s = session_with(&clip);
    let out = d.join("screen.mp4");
    export(&mut s, &out, json!({}));
    let p = probe(&fp, &out);
    let v = stream(&p, "video");
    assert_eq!((v["width"].as_u64(), v["height"].as_u64()), (Some(1366), Some(768)), "{p}");
    assert_eq!(stream(&p, "audio")["codec_name"], "aac", "{p}");
    assert!((duration(&p) - 1.2).abs() < 0.1, "{p}");
    decodes_cleanly(&ff, &out);
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn long_gop_cut_exports_the_right_frames() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir("long-gop");
    // one keyframe in 300 frames, three B-frames: the cut at 3 s is deep inside a GOP
    let clip = d.join("long gop.mp4");
    ffmpeg(
        &ff,
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x176:rate=30",
            "-t",
            "6",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-g",
            "300",
            "-bf",
            "3",
            "-crf",
            "12",
            clip.to_str().unwrap(),
        ],
    );
    let mut s = session_with(&clip);
    run(&mut s, "timeline.razor", json!({"seconds": 3.0}));
    let q = run(&mut s, "sequence.inspect", json!({}));
    let first = q["video"][0]["items"][0]["clip"].as_u64().unwrap_or_else(|| panic!("clips: {q}"));
    run(&mut s, "edit.rippleDelete", json!({"clips": [first]}));
    let out = d.join("from 3 s.mp4");
    let r = export(&mut s, &out, json!({"settings": {"bitrateKbps": 20000}}));
    assert_eq!(r["result"]["frames"].as_u64(), Some(90), "3 s left at 30 fps: {r}");
    let _ = fp;
    let src = grey_frames(&ff, &clip, 320, 176);
    let got = grey_frames(&ff, &out, 320, 176);
    assert_eq!(got.len(), 90);
    for k in [0usize, 1, 7, 29, 60, 89] {
        let right = psnr(&got[k], &src[90 + k]);
        let before = psnr(&got[k], &src[89 + k]);
        // (the last frame has no successor)
        let after = src.get(91 + k).map_or(0.0, |n| psnr(&got[k], n));
        assert!(right > 32.0 && right > before + 3.0 && right > after + 3.0, "frame {k}: {right:.1} dB vs neighbours {before:.1} / {after:.1}");
    }
    decodes_cleanly(&ff, &out);
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn download_cut_short_still_exports() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir("cut-short");
    let full = d.join("full.mp4");
    ffmpeg(
        &ff,
        &[
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x176:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-t",
            "2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-g",
            "15",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            full.to_str().unwrap(),
        ],
    );
    let data = std::fs::read(&full).unwrap();
    let clip = d.join("download cut short.mp4");
    std::fs::write(&clip, &data[..data.len() * 6 / 10]).unwrap();
    let mut s = session_with(&clip);
    let out = d.join("export.mp4");
    let r = export(&mut s, &out, json!({}));
    assert!(r["result"]["frames"].as_u64().is_some_and(|f| f >= 30), "{r}");
    let p = probe(&fp, &out);
    assert!(duration(&p) > 1.0, "{p}");
    decodes_cleanly(&ff, &out);
    // the part that was downloaded has its picture
    let frames = grey_frames(&ff, &out, 64, 36);
    let src = grey_frames(&ff, &full, 64, 36);
    assert!(psnr(&frames[5], &src[5]) > 25.0, "frame 5 is the clip's");
    let _ = std::fs::remove_dir_all(&d);
}

// ---------------------------------------------------------------------------------------------
// Camera cards, audio-only files, odd containers, damaged files and colour tags.
//
// Each camera / container clip is made the same way: a dark picture with a white flash and a
// 1 kHz beep at the same instant (1.0 s into the recording). The edit cuts the first half second
// off with a ripple delete, so in the delivery both must sit at 0.5 s, together.

/// The flash + beep source as lavfi inputs at `size` and `rate`, `secs` long, audio at `ar` Hz.
fn sync_inputs(size: &str, rate: &str, ar: u32, secs: f64) -> Vec<String> {
    vec![
        "-f".into(),
        "lavfi".into(),
        "-i".into(),
        format!("color=c=0x303030:s={size}:r={rate}:d={secs},drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='between(t,1,1.035)'"),
        "-f".into(),
        "lavfi".into(),
        "-i".into(),
        format!("aevalsrc='0.8*sin(2*PI*1000*t)*between(t,1,1.06)':s={ar}:d={secs}"),
    ]
}

fn ffmpeg_owned(ff: &Path, args: &[String]) -> Vec<u8> {
    let a: Vec<&str> = args.iter().map(String::as_str).collect();
    ffmpeg(ff, &a)
}

/// Import → cut the first 0.5 s (razor + ripple delete) → export H.264 / AAC; then the export is
/// `src_len - 0.5` long and the flash and the beep are both at 0.5 s.
fn cut_and_check_sync(ff: &Path, fp: &Path, clip: &Path, out: &Path, src_len: f64, fps: f64) {
    let mut s = session_with(clip);
    run(&mut s, "timeline.razor", json!({"seconds": 0.5}));
    let q = run(&mut s, "sequence.inspect", json!({}));
    let first = q["video"][0]["items"][0]["clip"].as_u64().unwrap_or_else(|| panic!("clips: {q}"));
    run(&mut s, "edit.rippleDelete", json!({"clips": [first]}));
    let r = export(&mut s, out, json!({}));
    assert!(r["result"]["frames"].as_u64().unwrap_or(0) > 0, "{r}");
    let p = probe(fp, out);
    assert_eq!(stream(&p, "video")["codec_name"], "h264", "{p}");
    assert_eq!(stream(&p, "audio")["codec_name"], "aac", "{}: no sound in the delivery: {p}", clip.display());
    let len = duration(&p);
    assert!((len - (src_len - 0.5)).abs() < 0.1, "{}: delivery lasts {len} s, wanted {}", clip.display(), src_len - 0.5);
    decodes_cleanly(ff, out);
    let (flash, beep) = (flash_time(ff, fp, out), beep_time(ff, out));
    eprintln!("{}: flash {flash:.3} s, beep {beep:.3} s", clip.display());
    let frame = 1.0 / fps;
    assert!((flash - 0.5).abs() <= frame + 0.005, "{}: flash at {flash}, wanted 0.5", clip.display());
    assert!((beep - 0.5).abs() <= 0.012, "{}: beep at {beep}, wanted 0.5", clip.display());
    assert!((flash - beep).abs() <= frame + 0.012, "{}: out of sync: flash {flash}, beep {beep}", clip.display());
}

fn has_encoder(ff: &Path, name: &str) -> bool {
    let o = Command::new(ff).args(["-hide_banner", "-encoders"]).output().unwrap();
    String::from_utf8_lossy(&o.stdout).split_whitespace().any(|w| w == name)
}

#[test]
fn xdcam_mxf_camera_card_cut_stays_in_sync() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir("xdcam");
    // an XDCAM HD422-style card: MPEG-2 4:2:2 long GOP + 24-bit PCM in MXF OP1a, with a timecode
    let card = d.join("XDROOT").join("Clip");
    std::fs::create_dir_all(&card).unwrap();
    let clip = card.join("C0001.MXF");
    let mut a = sync_inputs("1280x720", "25", 48_000, 3.0);
    a.extend(
        [
            "-c:v",
            "mpeg2video",
            "-pix_fmt",
            "yuv422p",
            "-b:v",
            "20M",
            "-g",
            "12",
            "-bf",
            "2",
            "-c:a",
            "pcm_s24le",
            "-ac",
            "1",
            "-timecode",
            "10:00:00:00",
            "-f",
            "mxf",
        ]
        .map(String::from),
    );
    a.push(clip.to_string_lossy().into());
    ffmpeg_owned(&ff, &a);
    cut_and_check_sync(&ff, &fp, &clip, &d.join("xdcam.mp4"), 3.0, 25.0);
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn avid_dnxhr_mxf_cut_stays_in_sync() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir("dnxhr-mxf");
    let clip = d.join("A001C002_DNxHR.mxf");
    let mut a = sync_inputs("640x360", "24000/1001", 48_000, 3.0);
    a.extend(["-c:v", "dnxhd", "-profile:v", "dnxhr_lb", "-pix_fmt", "yuv422p", "-c:a", "pcm_s16le", "-ac", "1", "-f", "mxf"].map(String::from));
    a.push(clip.to_string_lossy().into());
    ffmpeg_owned(&ff, &a);
    cut_and_check_sync(&ff, &fp, &clip, &d.join("dnxhr.mp4"), 3.0, 24000.0 / 1001.0);
    let _ = std::fs::remove_dir_all(&d);
}

/// An AVCHD card: H.264 + AC-3 (or AAC, as some muxers declare it: private data, type 0x06) in
/// a BDAV (192-byte packet) stream under `PRIVATE/AVCHD/BDMV/STREAM`.
fn avchd_card(name: &str, interlaced: bool, audio: &[&str]) {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    if audio.contains(&"ac3") && !has_encoder(&ff, "ac3") {
        eprintln!("this ffmpeg has no AC-3 encoder: skipped");
        return;
    }
    let d = out_dir(name);
    let stream_dir = d.join("PRIVATE").join("AVCHD").join("BDMV").join("STREAM");
    std::fs::create_dir_all(&stream_dir).unwrap();
    let clip = stream_dir.join("00000.MTS");
    let mut a = sync_inputs("720x576", "25", 48_000, 3.0);
    a.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "13", "-bf", "2"].map(String::from));
    if interlaced {
        a.extend(["-flags", "+ildct+ilme", "-x264-params", "tff=1:log-level=error"].map(String::from));
    }
    a.extend(audio.iter().map(|s| (*s).to_string()));
    a.extend(["-ac", "2", "-f", "mpegts", "-mpegts_m2ts_mode", "1"].map(String::from));
    a.push(clip.to_string_lossy().into());
    ffmpeg_owned(&ff, &a);
    cut_and_check_sync(&ff, &fp, &clip, &d.join("avchd.mp4"), 3.0, 25.0);
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn avchd_card_progressive_ac3_cut_stays_in_sync() {
    avchd_card("avchd-ac3", false, &["-c:a", "ac3", "-b:a", "192k"]);
}

/// Found by this suite: the AAC of a BDAV stream written as private data (type 0x06) was not
/// recognised, so the clip imported without sound.
#[test]
fn avchd_card_progressive_aac_cut_stays_in_sync() {
    avchd_card("avchd-aac", false, &["-c:a", "aac", "-b:a", "192k"]);
}

/// Interlaced (PAFF / MBAFF) H.264, as most AVCHD cameras record 1080i: our decoder refuses it
/// ("unsupported: interlaced (field / MBAFF) coding"), so the import fails with an error. Run
/// with `--ignored` once the decoder handles field coding.
#[test]
#[ignore = "interlaced H.264 is not decoded yet (codecs role)"]
fn avchd_card_interlaced_cut_stays_in_sync() {
    avchd_card("avchd-1080i", true, &["-c:a", "ac3", "-b:a", "192k"]);
}

#[test]
fn hdv_style_mpeg2_transport_stream_cut_stays_in_sync() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir("hdv");
    // HDV-like: MPEG-2 long GOP (open GOPs) + MPEG-1 Layer II in a transport stream (.m2t)
    let clip = d.join("HDV_0001.m2t");
    let mut a = sync_inputs("720x576", "25", 48_000, 3.0);
    a.extend(["-c:v", "mpeg2video", "-b:v", "8M", "-g", "15", "-bf", "2", "-c:a", "mp2", "-ac", "2", "-b:a", "256k", "-f", "mpegts"].map(String::from));
    a.push(clip.to_string_lossy().into());
    ffmpeg_owned(&ff, &a);
    cut_and_check_sync(&ff, &fp, &clip, &d.join("hdv.mp4"), 3.0, 25.0);
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn unusual_containers_cut_stays_in_sync() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir("containers");
    // (file name, frame rate, codec / container arguments)
    let cases: &[(&str, &str, &[&str])] = &[
        ("DVD.mpg", "25", &["-c:v", "mpeg2video", "-b:v", "6M", "-g", "12", "-c:a", "mp2", "-ac", "2", "-b:a", "224k", "-f", "vob"]),
        ("webcam.avi", "30", &["-c:v", "mjpeg", "-q:v", "3", "-pix_fmt", "yuvj420p", "-c:a", "pcm_s16le"]),
        ("OBS 録画.mkv", "30", &["-c:v", "libx264", "-pix_fmt", "yuv420p", "-bf", "2", "-c:a", "flac"]),
        ("ProRes 422.mov", "24", &["-c:v", "prores_ks", "-profile:v", "2", "-pix_fmt", "yuv422p10le", "-c:a", "pcm_s24le"]),
        ("feature phone.3gp", "15", &["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "16000", "-ac", "1"]),
        ("Opus.webm", "30", &["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-c:a", "libopus"]),
    ];
    let mut failures = Vec::new();
    for (name, rate, args) in cases {
        let clip = d.join(name);
        let mut a = sync_inputs("320x176", rate, 48_000, 2.5);
        a.extend(args.iter().map(|s| (*s).to_string()));
        a.push(clip.to_string_lossy().into());
        ffmpeg_owned(&ff, &a);
        let fps: f64 = rate.parse().unwrap();
        let out = d.join(format!("{name}.mp4"));
        if let Err(e) = std::panic::catch_unwind(|| cut_and_check_sync(&ff, &fp, &clip, &out, 2.5, fps)) {
            let msg = e.downcast_ref::<String>().cloned().or_else(|| e.downcast_ref::<&str>().map(|s| s.to_string())).unwrap_or_default();
            failures.push(format!("{name}: {msg}"));
        }
    }
    assert!(failures.is_empty(), "{}", failures.join("\n"));
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn audio_starting_late_in_a_mov_stays_where_it_was_recorded() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir("late-audio");
    // the recorder started its sound 0.4 s after the picture: the beep is recorded at 0.6 s of the
    // audio stream, which sits at 0.4 s on the file's timeline, so picture and sound still meet at 1.0 s
    let clip = d.join("late audio.mov");
    let v = "color=c=0x303030:s=320x176:r=25:d=3,drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='between(t,1,1.035)'";
    let au = "aevalsrc='0.8*sin(2*PI*1000*t)*between(t,0.6,0.66)':s=48000:d=2.6";
    ffmpeg(
        &ff,
        &[
            "-f",
            "lavfi",
            "-i",
            v,
            "-itsoffset",
            "0.4",
            "-f",
            "lavfi",
            "-i",
            au,
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            clip.to_str().unwrap(),
        ],
    );
    cut_and_check_sync(&ff, &fp, &clip, &d.join("late audio.mp4"), 3.0, 25.0);
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn screen_recording_with_long_held_frames_keeps_its_timing() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir("vfr-screen");
    // a screen recorder writes a frame only when something changes: 30 fps bursts with 0.5–1 s holds
    let clip = d.join("held frames.mkv");
    let v = "color=c=0x303030:s=320x176:r=30:d=2.5,setpts='PTS+if(gte(N,10),0.5/TB,0)+if(gte(N,20),0.8/TB,0)',drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='eq(n,25)'";
    let au = "aevalsrc='0.8*sin(2*PI*1000*t)*between(t,2.1333,2.1933)':s=48000:d=4";
    ffmpeg(
        &ff,
        &[
            "-f",
            "lavfi",
            "-i",
            v,
            "-f",
            "lavfi",
            "-i",
            au,
            "-fps_mode",
            "vfr",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "flac",
            clip.to_str().unwrap(),
        ],
    );
    let times = frame_times(&fp, &clip);
    let gaps: Vec<f64> = times.windows(2).map(|w| w[1] - w[0]).collect();
    assert!(gaps.iter().any(|g| *g > 0.4), "the clip has held frames: {gaps:?}");
    let src_flash = flash_time(&ff, &fp, &clip);
    let mut s = session_with(&clip);
    let out = d.join("held.mp4");
    export(&mut s, &out, json!({}));
    let p = probe(&fp, &out);
    let src_len = duration(&probe(&fp, &clip));
    assert!((duration(&p) - src_len).abs() < 0.1, "length {} vs {src_len}: {p}", duration(&p));
    decodes_cleanly(&ff, &out);
    let (flash, beep) = (flash_time(&ff, &fp, &out), beep_time(&ff, &out));
    eprintln!("source flash {src_flash:.3}; out flash {flash:.3}, beep {beep:.3}");
    assert!((flash - src_flash).abs() <= 1.0 / 30.0 + 0.005, "flash {src_flash} → {flash}");
    assert!((flash - beep).abs() <= 1.0 / 30.0 + 0.012, "out of sync: flash {flash}, beep {beep}");
    let _ = std::fs::remove_dir_all(&d);
}

/// Mono s16 PCM at 48 kHz of the whole file.
fn pcm48(ff: &Path, file: &Path) -> Vec<i16> {
    let pcm = ffmpeg(ff, &["-i", file.to_str().unwrap(), "-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "-"]);
    pcm.as_chunks::<2>().0.iter().map(|s| i16::from_le_bytes(*s)).collect()
}

#[test]
fn audio_only_files_at_odd_sample_rates_keep_length_pitch_and_timing() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir("audio-only");
    // 3 s of a quiet 440 Hz tone with a loud 1 kHz beep at 1.0 s
    let cases: &[(&str, u32, &[&str])] = &[
        ("voice memo 22k.wav", 22_050, &["-c:a", "pcm_s16le"]),
        ("hi-res 88k.flac", 88_200, &["-c:a", "flac", "-sample_fmt", "s32"]),
        ("field recorder 96k.wav", 96_000, &["-c:a", "pcm_s24le", "-ac", "2"]),
        ("music 44k.mp3", 44_100, &["-c:a", "libmp3lame", "-b:a", "192k"]),
        ("podcast 44k.m4a", 44_100, &["-c:a", "aac", "-b:a", "128k"]),
        ("ambience 32k.aiff", 32_000, &["-c:a", "pcm_s16be"]),
        ("talk 24k.opus", 24_000, &["-c:a", "libopus"]),
    ];
    let mut failures = Vec::new();
    for (name, ar, args) in cases {
        let src = d.join(name);
        let lavfi = format!("aevalsrc='0.1*sin(2*PI*440*t)+0.8*sin(2*PI*1000*t)*between(t,1,1.06)':s={ar}:d=3");
        let mut a: Vec<&str> = vec!["-f", "lavfi", "-i", &lavfi];
        a.extend_from_slice(args);
        let sp = src.to_string_lossy().to_string();
        a.push(&sp);
        if name.ends_with(".mp3") && !has_encoder(&ff, "libmp3lame") {
            continue;
        }
        ffmpeg(&ff, &a);
        let out = d.join(format!("{name}.wav"));
        let res = std::panic::catch_unwind(|| {
            let mut s = Session::default();
            let r = run(&mut s, "file.import", json!({"paths": [src]}));
            assert_eq!(r["errors"].as_array().map(Vec::len), Some(0), "{r}");
            let item = r["items"][0].as_u64().unwrap_or_else(|| panic!("imported: {r}"));
            run(&mut s, "file.newSequenceFromClip", json!({"items": [item]}));
            run(&mut s, "file.exportMedia", json!({"path": out, "format": "wav", "wait": true}));
            let p = probe(&fp, &out);
            let len = duration(&p);
            let src_len = duration(&probe(&fp, &src));
            assert!((len - src_len).abs() < 0.03, "lasts {len} s, source {src_len} s");
            let beep = beep_time(&ff, &out);
            let src_beep = beep_time(&ff, &src);
            assert!((beep - src_beep).abs() < 0.003, "beep at {beep} s, source {src_beep} s");
            // pitch: zero crossings of the 440 Hz tone from 1.3 to 2.8 s
            let pcm = pcm48(&ff, &out);
            let seg = pcm.get(62_400..134_400).unwrap_or_else(|| panic!("only {} samples", pcm.len()));
            let crossings = seg.windows(2).filter(|w| (w[0] < 0) != (w[1] < 0)).count() as f64;
            let hz = crossings / 2.0 / 1.5;
            assert!((hz - 440.0).abs() < 4.0, "tone at {hz:.1} Hz, wanted 440");
        });
        if let Err(e) = res {
            let msg = e.downcast_ref::<String>().cloned().or_else(|| e.downcast_ref::<&str>().map(|s| s.to_string())).unwrap_or_default();
            failures.push(format!("{name}: {msg}"));
        }
    }
    assert!(failures.is_empty(), "{}", failures.join("\n"));
    let _ = std::fs::remove_dir_all(&d);
}

#[test]
fn damaged_files_import_or_fail_cleanly_and_never_crash() {
    let (ff, _fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir("damaged");
    // healthy originals in several containers
    let mut originals = Vec::new();
    for (name, args) in [
        ("a.mp4", &["-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "10", "-c:a", "aac"][..]),
        ("a.mov", &["-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "10", "-c:a", "pcm_s16le"][..]),
        ("a.mxf", &["-c:v", "mpeg2video", "-g", "12", "-c:a", "pcm_s16le", "-ac", "1"][..]),
        ("a.mts", &["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-f", "mpegts", "-mpegts_m2ts_mode", "1"][..]),
        ("a.mkv", &["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "flac"][..]),
        ("a.webm", &["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-c:a", "libopus"][..]),
        ("a.avi", &["-c:v", "mjpeg", "-pix_fmt", "yuvj420p", "-c:a", "pcm_s16le"][..]),
        ("a.wav", &["-vn", "-c:a", "pcm_s16le"][..]),
        ("a.flac", &["-vn", "-c:a", "flac"][..]),
    ] {
        let p = d.join(name);
        let mut a = sync_inputs("320x176", "25", 48_000, 2.0);
        a.extend(args.iter().map(|s| (*s).to_string()));
        a.push(p.to_string_lossy().into());
        ffmpeg_owned(&ff, &a);
        originals.push(p);
    }
    // damage: cut short, a run of garbage in the middle, the head zeroed, bits flipped every 997 bytes
    let mut damaged = Vec::new();
    for o in &originals {
        let data = std::fs::read(o).unwrap();
        let ext = o.extension().unwrap().to_string_lossy().to_string();
        let n = data.len();
        let mut variants: Vec<(&str, Vec<u8>)> =
            vec![("truncated", data[..n / 3].to_vec()), ("tail missing", data[..n.saturating_sub(700)].to_vec()), ("header only", data[..n.min(600)].to_vec())];
        let mut g = data.clone();
        for (i, b) in g.iter_mut().enumerate().skip(n / 2).take(4096) {
            *b = (i as u8).wrapping_mul(151) ^ 0x5a;
        }
        variants.push(("garbage", g));
        let mut z = data.clone();
        for b in z.iter_mut().take(64) {
            *b = 0;
        }
        variants.push(("zeroed head", z));
        let mut f = data.clone();
        for i in (100..n).step_by(997) {
            f[i] ^= 0x10;
        }
        variants.push(("bit flips", f));
        for (what, bytes) in variants {
            let p = d.join(format!("{} {what}.{ext}", o.file_stem().unwrap().to_string_lossy()));
            std::fs::write(&p, bytes).unwrap();
            damaged.push(p);
        }
    }
    for (name, bytes) in [("empty.mp4", Vec::new()), ("random.mov", (0..20_000u32).map(|i| (i.wrapping_mul(2_654_435_761) >> 13) as u8).collect())] {
        let p = d.join(name);
        std::fs::write(&p, bytes).unwrap();
        damaged.push(p);
    }
    let mut panics = Vec::new();
    let mut exported = 0;
    for p in &damaged {
        let out = d.join(format!("{} out.mp4", p.file_name().unwrap().to_string_lossy()));
        let r = std::panic::catch_unwind(|| {
            let mut s = Session::default();
            let Ok(r) = s.execute("file.import", json!({"paths": [p]})) else { return false };
            let Some(item) = r["items"][0].as_u64() else { return false };
            if s.execute("file.newSequenceFromClip", json!({"items": [item]})).is_err() {
                return false;
            }
            let _ = s.execute("program.renderFrame", json!({"seconds": 1.0}));
            let _ = s.execute("timeline.razor", json!({"seconds": 0.7}));
            let audio_only = matches!(p.extension().and_then(|e| e.to_str()), Some("wav" | "flac"));
            let fmt = if audio_only { "wav" } else { "h264" };
            let out = if audio_only { out.with_extension("wav") } else { out.clone() };
            s.execute("file.exportMedia", json!({"path": out, "format": fmt, "wait": true})).is_ok()
        });
        match r {
            Ok(true) => exported += 1,
            Ok(false) => {}
            Err(e) => {
                let msg = e.downcast_ref::<String>().cloned().or_else(|| e.downcast_ref::<&str>().map(|s| s.to_string())).unwrap_or_default();
                panics.push(format!("{}: {msg}", p.display()));
            }
        }
    }
    eprintln!("{exported} of {} damaged files exported", damaged.len());
    assert!(panics.is_empty(), "panicked on:\n{}", panics.join("\n"));
    let _ = std::fs::remove_dir_all(&d);
}

/// Mean RGB of the middle of the frame at `at` s, as ffmpeg (which honours the colour tags)
/// converts it.
fn mean_rgb(ff: &Path, file: &Path, at: f64) -> [f64; 3] {
    let raw = ffmpeg(
        ff,
        &[
            "-ss",
            &at.to_string(),
            "-i",
            file.to_str().unwrap(),
            "-frames:v",
            "1",
            "-vf",
            "crop=iw/2:ih/2,scale=32:32",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
    );
    let mut m = [0.0; 3];
    for px in raw.as_chunks::<3>().0 {
        for c in 0..3 {
            m[c] += px[c] as f64;
        }
    }
    m.map(|v| v / (raw.len() / 3).max(1) as f64)
}

#[test]
fn colour_tags_survive_sd_hd_and_full_range_sources() {
    let (ff, fp) = filmcraft_testkit::require_oracles!();
    let d = out_dir("colour-tags");
    // a saturated orange: BT.601 and BT.709 matrices give visibly different RGB from the same YUV,
    // as limited and full range do, so a tag lost or misread on the way shows up as a colour shift
    let cases: &[(&str, &str, &[&str])] = &[
        (
            "SD BT.601.mp4",
            "720x480",
            &[
                "-pix_fmt",
                "yuv420p",
                "-colorspace",
                "smpte170m",
                "-color_primaries",
                "smpte170m",
                "-color_trc",
                "smpte170m",
                "-vf",
                "scale=out_color_matrix=bt601",
            ],
        ),
        (
            "HD BT.709.mp4",
            "1280x720",
            &["-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-vf", "scale=out_color_matrix=bt709"],
        ),
        (
            "phone full range.mp4",
            "640x360",
            &[
                "-pix_fmt",
                "yuvj420p",
                "-colorspace",
                "bt709",
                "-color_primaries",
                "bt709",
                "-color_trc",
                "bt709",
                "-color_range",
                "pc",
                "-vf",
                "scale=out_color_matrix=bt709:out_range=full",
            ],
        ),
        (
            "PAL DV-ish BT.601.mov",
            "720x576",
            &[
                "-pix_fmt",
                "yuv422p10le",
                "-c:v",
                "prores_ks",
                "-colorspace",
                "bt470bg",
                "-color_primaries",
                "bt470bg",
                "-color_trc",
                "gamma28",
                "-vf",
                "scale=out_color_matrix=bt601",
            ],
        ),
    ];
    let mut failures = Vec::new();
    for (name, size, args) in cases {
        let clip = d.join(name);
        let lavfi = format!("color=c=0xE07020:s={size}:r=25:d=1");
        let mut a: Vec<&str> = vec!["-f", "lavfi", "-i", &lavfi];
        if !args.contains(&"-c:v") {
            a.extend_from_slice(&["-c:v", "libx264", "-crf", "10"]);
        }
        a.extend_from_slice(args);
        let cp = clip.to_string_lossy().to_string();
        a.push(&cp);
        ffmpeg(&ff, &a);
        let src = mean_rgb(&ff, &clip, 0.5);
        let mut s = session_with(&clip);
        let out = d.join(format!("{name} out.mp4"));
        export(&mut s, &out, json!({}));
        let got = mean_rgb(&ff, &out, 0.5);
        let o = Command::new(&fp)
            .args(["-v", "error", "-select_streams", "v:0", "-show_entries", "stream=color_space,color_primaries,color_transfer,color_range", "-of", "json"])
            .arg(&out)
            .output()
            .unwrap();
        let tags = String::from_utf8_lossy(&o.stdout).split_whitespace().collect::<String>();
        let err = (0..3).map(|c| (got[c] - src[c]).abs()).fold(0.0, f64::max);
        eprintln!("{name}: source {src:.0?} → {got:.0?} (max {err:.1}), tags {tags}");
        if err > 6.0 {
            failures.push(format!("{name}: RGB {src:.0?} → {got:.0?}, delivery tags {tags}"));
        }
    }
    assert!(failures.is_empty(), "{}", failures.join("\n"));
    let _ = std::fs::remove_dir_all(&d);
}
