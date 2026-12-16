//! AV1 export: MP4 round trip through our demuxer + AV1 decoder against the CPU render, ffprobe
//! as an external oracle, hostile settings.

use super::*;
use filmcraft_media::generators::{DemoScene, GeneratorSource};
use filmcraft_media::{FrameRequest, Generator, MediaSource};
use filmcraft_project::{ItemKind, Label, MediaClip, MediaRef, SequenceSettings, TrackKind};
use filmcraft_render::SourceMap;
use filmcraft_time::TICKS_PER_SECOND;

/// A moving demo scene (`w`×`h`, 24 fps, 1 s) plus a tone.
fn moving_project(w: u32, h: u32) -> (Arc<Project>, ItemId, SourceMap) {
    let mut p = Project::new("av1");
    let r = FrameRate::FPS_24;
    let g = GeneratorSource::new(Generator::Demo(DemoScene::Plasma), w, h, r, Tick(2 * TICKS_PER_SECOND));
    let tone = GeneratorSource::new(Generator::Tone { hz: 440.0, db: -6.0 }, w, h, r, Tick(2 * TICKS_PER_SECOND));
    let add = |p: &mut Project, g: &GeneratorSource| {
        let info = g.info().clone();
        p.add_item(
            &info.name.clone(),
            Label::Iris,
            ItemKind::Media(MediaClip {
                media: MediaRef::Generator(g.generator.clone()),
                info,
                interpret: Default::default(),
                mark_in: None,
                mark_out: None,
                markers: vec![],
                offline: false,
                proxy: None,
                identity: None,
            }),
            None,
        )
    };
    let vid = add(&mut p, &g);
    let t = add(&mut p, &tone);
    let seq = p.new_sequence("s", SequenceSettings { width: w, height: h, frame_rate: r, ..Default::default() }, 1, 1, None);
    let v = p.make_track_item(vid, TrackKind::Video, Tick::ZERO, TimeRange::new(Tick::ZERO, r.tick_of(24)), r).unwrap();
    let a = p.make_track_item(t, TrackKind::Audio, Tick::ZERO, TimeRange::new(Tick::ZERO, r.tick_of(24)), r).unwrap();
    p.sequence_mut(seq).unwrap().video_tracks[0].items.push(v);
    p.sequence_mut(seq).unwrap().audio_tracks[0].items.push(a);
    let mut m = SourceMap::default();
    m.0.insert(vid, Arc::new(g));
    m.0.insert(t, Arc::new(tone));
    (Arc::new(p), seq, m)
}

fn tmp(name: &str) -> String {
    let d = std::env::temp_dir().join(format!("fc-export-av1-{}", std::process::id()));
    std::fs::create_dir_all(&d).unwrap();
    d.join(name).to_string_lossy().to_string()
}

/// PSNR (dB) of the RGB channels of two RGBA8 pictures.
fn psnr_rgb(a: &[u8], b: &[u8]) -> f64 {
    let (mut se, mut n) = (0f64, 0usize);
    for (pa, pb) in a.as_chunks::<4>().0.iter().zip(b.as_chunks::<4>().0) {
        for c in 0..3 {
            se += (pa[c] as f64 - pb[c] as f64).powi(2);
            n += 1;
        }
    }
    let mse = se / n.max(1) as f64;
    if mse == 0.0 { 99.0 } else { 10.0 * (255.0f64 * 255.0 / mse).log10() }
}

/// Export a moving scene to AV1 MP4, read it back with our MP4 demuxer and AV1 decoder: 24
/// frames, `av01`/`av1C`, keyframes flagged, AAC audio, and every checked frame within PSNR of
/// the CPU render of the same sequence time.
#[test]
fn av1_mp4_roundtrip_matches_cpu_render() {
    let (w, h) = (320u32, 180u32);
    let (p, seq, m) = moving_project(w, h);
    let path = tmp("av1.mp4");
    let s = ExportSettings { format: Format::Av1, path: path.clone(), bitrate_kbps: 3_000, keyframe_distance: Some(12), ..Default::default() };
    assert_eq!(s.extension(), "mp4");
    assert_eq!(s.audio_codec(), AudioCodec::Aac);
    let prog = Progress::default();
    let t0 = std::time::Instant::now();
    let r = export(&p, seq, &s, &m, &prog).unwrap();
    eprintln!("AV1 {w}x{h}: {} frames in {:.2}s ({:.1} fps), {} bytes", r.frames, t0.elapsed().as_secs_f64(), r.render_fps, r.bytes);
    assert_eq!(r.frames, 24);
    assert!(prog.finished.load(Ordering::Relaxed));

    let bytes: Arc<[u8]> = std::fs::read(&path).unwrap().into();
    let mp4 = filmcraft_isobmff::open(bytes.clone()).unwrap();
    assert!(mp4.compatible_brands.iter().any(|b| &b.0 == b"av01"), "av01 compatible brand");
    // the sample entry carries the sequence header OBU (filled in at finish)
    let vt = &mp4.tracks[mp4.track_of_kind(filmcraft_isobmff::TrackKind::Video).unwrap()];
    let entry = &vt.entries[0];
    assert_eq!(&entry.format.0, b"av01");
    let filmcraft_isobmff::CodecConfig::Av1(cfg) = &entry.codec else { panic!("av1C: {:?}", entry.codec) };
    assert_eq!(cfg.seq_profile, 0);
    assert!(cfg.chroma_subsampling_x && cfg.chroma_subsampling_y && !cfg.high_bitdepth);
    assert!(!cfg.config_obus.is_empty() && (cfg.config_obus[0] >> 3) & 0xF == 1, "sequence header OBU in configOBUs");
    assert_eq!(vt.samples.len(), 24);
    let sync = vt.sync_samples();
    assert!(sync.contains(&0) && sync.contains(&12), "keyframes at 0 and 12: {sync:?}");

    let src = filmcraft_codecs::open_bytes("av1.mp4", bytes).unwrap();
    let info = src.info();
    let vi = info.video.as_ref().unwrap();
    assert_eq!((vi.width, vi.height), (w, h));
    assert!(vi.codec.contains("AV1"), "{}", vi.codec);
    assert!((info.duration.seconds() - 1.0).abs() < 0.05, "{}", info.duration.seconds());
    let a = src.audio(0, 24_000, 48_000).unwrap();
    assert!((a.peaks()[0] - 0.5).abs() < 0.05, "AAC tone at -6 dB");

    let rate = FrameRate::FPS_24;
    let mut worst = f64::MAX;
    for f in [0i64, 1, 5, 11, 12, 13, 23] {
        let t = rate.tick_of(f);
        let reference = filmcraft_render::render_sequence(&p, seq, t, filmcraft_render::RenderOptions::default(), &m).over_black_rgba8();
        let got = src.video_frame(FrameRequest::full(t)).unwrap().to_rgba8();
        assert_eq!(got.len(), reference.len());
        let db = psnr_rgb(&reference, &got);
        worst = worst.min(db);
        assert!(db > 30.0, "frame {f}: PSNR {db:.1} dB against the CPU render");
    }
    eprintln!("AV1 round trip: worst PSNR {worst:.1} dB");

    // ffprobe (external oracle) reads the same stream
    if let Some(ffprobe) = filmcraft_testkit::ffprobe_or_skip("AV1 export") {
        let out = std::process::Command::new(ffprobe)
            .args([
                "-v",
                "error",
                "-count_frames",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name,profile,width,height,pix_fmt,nb_read_frames,color_primaries",
                "-of",
                "default=nw=1",
                &path,
            ])
            .output()
            .unwrap();
        let txt = String::from_utf8_lossy(&out.stdout).to_string();
        assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
        for want in ["codec_name=av1", "width=320", "height=180", "pix_fmt=yuv420p", "nb_read_frames=24", "color_primaries=bt709"] {
            assert!(txt.contains(want), "ffprobe: missing {want} in\n{txt}");
        }
        assert!(String::from_utf8_lossy(&out.stderr).trim().is_empty(), "ffprobe decode errors: {}", String::from_utf8_lossy(&out.stderr));
    }
}

/// Hostile AV1 settings fail with an error (or are clamped), never panic.
#[test]
fn av1_hostile_settings() {
    let (p, seq, m) = moving_project(64, 36);
    let run = |s: ExportSettings| {
        let s = ExportSettings { format: Format::Av1, include_audio: false, range: Some(TimeRange::new(Tick::ZERO, FrameRate::FPS_24.tick_of(3))), ..s };
        std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| export(&p, seq, &s, &m, &Progress::default()))).expect("no panic")
    };
    // below the AV1 encoder's minimum size: an error naming the limit
    let e = run(ExportSettings { path: tmp("tiny.mp4"), frame_size: Some((8, 8)), ..Default::default() }).unwrap_err();
    assert!(e.to_string().contains("16"), "{e}");
    // absurd frame rate
    assert!(run(ExportSettings { path: tmp("fps.mp4"), frame_rate: Some(FrameRate::new(1_000_000, 1)), ..Default::default() }).is_err());
    // extreme but representable numbers are clamped and still export
    for (i, s) in [
        ExportSettings { bitrate_kbps: u32::MAX, keyframe_distance: Some(u32::MAX), ..Default::default() },
        ExportSettings { bitrate_kbps: 0, max_bitrate_kbps: Some(0), adaptive_bitrate: Some(f32::NAN), ..Default::default() },
        ExportSettings { pixel_aspect: Some((u32::MAX, 0)), bitrate_mode: BitrateMode::Vbr2Pass, quality: 255, ..Default::default() },
        ExportSettings { bitrate_mode: BitrateMode::Cbr, adaptive_bitrate: Some(f32::INFINITY), ..Default::default() },
    ]
    .into_iter()
    .enumerate()
    {
        let r = run(ExportSettings { path: tmp(&format!("clamp{i}.mp4")), ..s }).unwrap_or_else(|e| panic!("case {i}: {e}"));
        assert_eq!(r.frames, 3, "case {i}");
    }
    // the encoder itself rejects frames that do not match the stream
    let s = ExportSettings { format: Format::Av1, bitrate_kbps: 500, ..Default::default() };
    let mut enc = av1_out::av1_factory(Format::Av1, 64, 36, FrameRate::FPS_24, &s).unwrap().unwrap();
    let rgba = vec![0u8; 10];
    assert!(enc.encode(&EncoderFrame { width: 64, height: 36, rgba: &rgba, hdr: None, index: 0, prepared: None }).is_err());
    assert!(enc.encode(&EncoderFrame { width: u32::MAX, height: u32::MAX, rgba: &rgba, hdr: None, index: 0, prepared: None }).is_err());
    assert!(av1_out::av1_factory(Format::Av1, 64, 36, FrameRate::new(0, 0), &s).unwrap().is_err());
    assert!(av1_out::av1_factory(Format::Av1, 64, 36, FrameRate::new(-24, 1), &s).unwrap().is_err());
    assert!(av1_out::av1_factory(Format::H264, 64, 36, FrameRate::FPS_24, &s).is_none());
}

#[test]
fn av1_format_names_and_presets() {
    for n in ["av1", "AV1", "av01", "aom-av1"] {
        assert_eq!(Format::from_name(n), Some(Format::Av1), "{n}");
    }
    assert_eq!(Format::from_name("mp4"), Some(Format::H264), "mp4 stays H.264");
    assert_eq!(Format::Av1.id(), "av1");
    assert_eq!(serde_json::to_string(&Format::Av1).unwrap(), "\"av1\"");
    assert!(Format::ALL.contains(&Format::Av1) && available(Format::Av1) && stepped(Format::Av1));
    let ms = presets::find_builtin("Match Source - AV1").expect("Match Source – AV1 preset");
    assert_eq!(ms.settings.format, Format::Av1);
    let r = ms.settings.resolve(1920, 1080, FrameRate::FPS_24, 48_000);
    assert_eq!(r.target_kbps, (1920.0f64 * 1080.0 * 24.0 * 0.1 / 1000.0).round() as u32);
    let sum = ms.settings.summary(1920, 1080, FrameRate::FPS_24, 48_000, Tick(TICKS_PER_SECOND));
    assert_eq!(sum.format, "AV1 (MP4)");
    assert!(sum.video.contains("AV1") && sum.audio.starts_with("AAC"), "{sum:?}");
    assert!(presets::find_builtin("AV1 1080p Full HD").is_some());
}

/// ffprobe's view of the first video stream (`key=value` lines), or None without ffprobe.
fn ffprobe_stream(path: &str, entries: &str) -> Option<String> {
    let ffprobe = filmcraft_testkit::ffprobe_or_skip("AV1 export")?;
    let out = std::process::Command::new(ffprobe)
        .args(["-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries", entries, "-of", "default=nw=1", path])
        .output()
        .unwrap();
    assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
    assert!(String::from_utf8_lossy(&out.stderr).trim().is_empty(), "ffprobe decode errors: {}", String::from_utf8_lossy(&out.stderr));
    Some(String::from_utf8_lossy(&out.stdout).to_string())
}

/// HDR sequences export 10-bit AV1 with PQ / HLG signalled in the sequence header, the `av1C`
/// (high_bitdepth), the `colr` box, and for PQ the `mdcv` / `clli` boxes and AV1 metadata OBUs; our
/// decoder reads 10-bit pictures that decode back to the red of the matte, and ffprobe agrees.
#[test]
fn av1_hdr_exports_ten_bit_pq_and_hlg() {
    use filmcraft_color::{ColorPipeline, Transfer, WorkingSpace};
    for (ws, transfer, ff_transfer) in [(WorkingSpace::Rec2100Pq, Transfer::Pq, "smpte2084"), (WorkingSpace::Rec2100Hlg, Transfer::Hlg, "arib-std-b67")] {
        let (p, seq, m) = moving_project(160, 96);
        let mut p = (*p).clone();
        p.sequence_mut(seq).unwrap().settings.color = ColorPipeline { working: ws, ..ColorPipeline::REC709 };
        let p = Arc::new(p);
        let path = tmp(&format!("hdr-{}.mp4", ws.id()));
        let range = Some(TimeRange::new(Tick::ZERO, FrameRate::FPS_24.tick_of(6)));
        let s = ExportSettings { format: Format::Av1, path: path.clone(), include_audio: false, bitrate_kbps: 2_000, range, ..Default::default() };
        let r = export(&p, seq, &s, &m, &Progress::default()).unwrap();
        assert_eq!(r.frames, 6);
        let bytes: Arc<[u8]> = std::fs::read(&path).unwrap().into();
        let mp4 = filmcraft_isobmff::open(bytes.clone()).unwrap();
        let vt = &mp4.tracks[mp4.track_of_kind(filmcraft_isobmff::TrackKind::Video).unwrap()];
        let filmcraft_isobmff::CodecConfig::Av1(cfg) = &vt.entries[0].codec else { panic!("av1C") };
        assert!(cfg.high_bitdepth && cfg.seq_profile == 0, "Main 10-bit");
        // the sequence header (our AV1 decoder's parser) signals BT.2020 + PQ / HLG
        let seqh = filmcraft_av1enc::obus(&cfg.config_obus).unwrap().into_iter().find(|o| o.obu_type == 1).unwrap();
        let sh = filmcraft_av1::SequenceHeader::parse(seqh.payload).unwrap();
        assert_eq!(sh.color.bit_depth, 10);
        let tc = if transfer == Transfer::Pq { 16 } else { 18 };
        assert_eq!((sh.color.color_primaries, sh.color.transfer_characteristics, sh.color.matrix_coefficients), (9, tc, 9));
        // the container and our decoder agree
        let src = filmcraft_codecs::open_bytes(&path, bytes).unwrap();
        let v = src.info().video.clone().unwrap();
        assert_eq!((v.color.transfer, v.color.primaries, v.color.matrix), (transfer, filmcraft_color::Primaries::Bt2020, filmcraft_color::Matrix::Bt2020Ncl));
        if transfer == Transfer::Pq {
            let hdr = v.hdr.unwrap_or_else(|| panic!("{path}: no HDR metadata"));
            assert_eq!(hdr.mastering_max_nits, Some(1000.0));
        }
        // the picture matches a 12-bit ProRes 4444 HDR export of the same frame (both decoded and
        // tone mapped to Rec. 709 the same way)
        let t = FrameRate::FPS_24.tick_of(3);
        let pr_path = tmp(&format!("hdr-{}.mov", ws.id()));
        let pr =
            ExportSettings { format: Format::ProRes, path: pr_path.clone(), prores_profile: "4444".into(), include_audio: false, range, ..Default::default() };
        export(&p, seq, &pr, &m, &Progress::default()).unwrap();
        let pr_src = filmcraft_codecs::open_bytes(&pr_path, std::fs::read(&pr_path).unwrap().into()).unwrap();
        let to709 = |f: &filmcraft_frame::VideoFrame| filmcraft_render::colorman::decode(&Project::new("x"), ItemId(0), f, 1, &ColorPipeline::REC709);
        let (a, b) = (to709(&src.video_frame(FrameRequest::full(t)).unwrap()), to709(&pr_src.video_frame(FrameRequest::full(t)).unwrap()));
        let (mut err, mut n) = (0f64, 0usize);
        for y in (0..96).step_by(5) {
            for x in (0..160).step_by(5) {
                let (pa, pb) = (filmcraft_render::Image::unpremul(a.get(x, y)), filmcraft_render::Image::unpremul(b.get(x, y)));
                for c in 0..3 {
                    err += (pa[c] as f64 - pb[c] as f64).abs();
                    n += 1;
                }
            }
        }
        let mae = err / n.max(1) as f64;
        eprintln!("{path}: mean absolute difference to ProRes 4444 {mae:.4}");
        assert!(mae < 0.03, "{path}: decoded picture differs from the ProRes export ({mae:.3})");
        if let Some(txt) = ffprobe_stream(&path, "stream=codec_name,profile,pix_fmt,nb_read_frames,color_transfer,color_primaries,color_space:stream_side_data")
        {
            for want in [
                "codec_name=av1",
                "pix_fmt=yuv420p10le",
                "nb_read_frames=6",
                &format!("color_transfer={ff_transfer}"),
                "color_primaries=bt2020",
                "color_space=bt2020nc",
            ] {
                assert!(txt.contains(want), "{path}: missing {want} in\n{txt}");
            }
            if transfer == Transfer::Pq {
                assert!(txt.contains("Mastering display metadata") && txt.contains("Content light level metadata"), "{path}: {txt}");
            }
        }
    }
}

/// `ten_bit` on an SDR sequence: Main 10-bit BT.709, decoded close to the CPU render.
#[test]
fn av1_ten_bit_sdr() {
    let (p, seq, m) = moving_project(160, 96);
    let path = tmp("sdr10.mp4");
    let range = Some(TimeRange::new(Tick::ZERO, FrameRate::FPS_24.tick_of(4)));
    let s = ExportSettings { format: Format::Av1, path: path.clone(), include_audio: false, ten_bit: true, bitrate_kbps: 2_000, range, ..Default::default() };
    export(&p, seq, &s, &m, &Progress::default()).unwrap();
    let bytes: Arc<[u8]> = std::fs::read(&path).unwrap().into();
    let src = filmcraft_codecs::open_bytes(&path, bytes).unwrap();
    let reference = filmcraft_render::render_sequence(&p, seq, Tick::ZERO, filmcraft_render::RenderOptions::default(), &m).over_black_rgba8();
    let got = src.video_frame(FrameRequest::full(Tick::ZERO)).unwrap().to_rgba8();
    let db = psnr_rgb(&reference, &got);
    assert!(db > 30.0, "PSNR {db:.1}");
    if let Some(txt) = ffprobe_stream(&path, "stream=pix_fmt,color_primaries,nb_read_frames") {
        assert!(txt.contains("pix_fmt=yuv420p10le") && txt.contains("color_primaries=bt709") && txt.contains("nb_read_frames=4"), "{txt}");
    }
}

/// WebM (video only) and Matroska (AV1 + AAC): our Matroska demuxer reads `V_AV1` with the
/// `av1C`, keyframes and colour; FilmCraft opens and decodes the file; ffprobe agrees. WebM with
/// audio on is refused with an actionable error.
#[test]
fn av1_webm_and_matroska() {
    let (p, seq, m) = moving_project(160, 96);
    let range = Some(TimeRange::new(Tick::ZERO, FrameRate::FPS_24.tick_of(12)));
    let base = ExportSettings { format: Format::Av1, bitrate_kbps: 1_500, keyframe_distance: Some(6), range, ..Default::default() };
    // WebM with audio: an error that says what to do
    let e = export(&p, seq, &ExportSettings { path: tmp("a.webm"), multiplexer: Multiplexer::Webm, ..base.clone() }, &m, &Progress::default()).unwrap_err();
    assert!(e.to_string().contains("Opus") && e.to_string().contains("Matroska"), "{e}");
    for (mux, ext, audio) in [(Multiplexer::Webm, "webm", false), (Multiplexer::Matroska, "mkv", true)] {
        let path = tmp(&format!("av1.{ext}"));
        let s = ExportSettings { path: path.clone(), multiplexer: mux, include_audio: audio, ..base.clone() };
        assert_eq!(s.extension(), ext);
        assert_eq!(s.container(), mux);
        let r = export(&p, seq, &s, &m, &Progress::default()).unwrap();
        assert_eq!(r.frames, 12);
        let bytes = std::fs::read(&path).unwrap();
        let mkv = filmcraft_matroska::open(&bytes[..]).unwrap();
        assert_eq!(mkv.is_webm(), mux == Multiplexer::Webm);
        let vt = mkv.track_of_kind(filmcraft_matroska::TrackKind::Video).unwrap();
        let t = &mkv.tracks[vt];
        assert_eq!(t.codec_id, "V_AV1");
        assert_eq!(t.codec_private.first(), Some(&0x81), "av1C record");
        assert_eq!(t.samples.len(), 12);
        let keys: Vec<usize> = t.samples.iter().enumerate().filter(|(_, s)| s.keyframe).map(|(i, _)| i).collect();
        assert_eq!(keys, vec![0, 6]);
        let c = t.video.as_ref().and_then(|v| v.colour.clone()).unwrap();
        assert_eq!((c.primaries, c.transfer_characteristics, c.matrix_coefficients, c.range), (Some(1), Some(1), Some(1), Some(1)));
        assert_eq!(mkv.track_of_kind(filmcraft_matroska::TrackKind::Audio).is_some(), audio);
        // FilmCraft opens it and decodes the picture
        let src = filmcraft_codecs::open_bytes(&path, Arc::from(bytes)).unwrap();
        let reference =
            filmcraft_render::render_sequence(&p, seq, FrameRate::FPS_24.tick_of(7), filmcraft_render::RenderOptions::default(), &m).over_black_rgba8();
        let got = src.video_frame(FrameRequest::full(FrameRate::FPS_24.tick_of(7))).unwrap().to_rgba8();
        let db = psnr_rgb(&reference, &got);
        assert!(db > 28.0, "{path}: PSNR {db:.1}");
        if audio {
            let a = src.audio(0, 12_000, 48_000).unwrap();
            assert!((a.peaks()[0] - 0.5).abs() < 0.05, "AAC tone at -6 dB: {:?}", a.peaks());
        }
        if let Some(txt) = ffprobe_stream(&path, "stream=codec_name,width,height,nb_read_frames,color_primaries") {
            for want in ["codec_name=av1", "width=160", "height=96", "nb_read_frames=12", "color_primaries=bt709"] {
                assert!(txt.contains(want), "{path}: missing {want} in\n{txt}");
            }
        }
    }
    // a multiplexer left over from another format: H.264 with WebM writes MP4
    let s = ExportSettings { format: Format::H264, multiplexer: Multiplexer::Webm, ..Default::default() };
    assert_eq!((s.container(), s.extension()), (Multiplexer::Mp4, "mp4"));
    let s = ExportSettings { format: Format::Av1, multiplexer: Multiplexer::Mov, ..Default::default() };
    assert_eq!((s.container(), s.extension()), (Multiplexer::Mp4, "mp4"));
    assert!(presets::find_builtin("AV1 WebM 1080p (video only)").is_some_and(|p| p.settings.validate().is_ok()));
    assert!(presets::find_builtin("AV1 10-bit 2160p 4K").is_some_and(|p| p.settings.ten_bit));
}
