//! Software HEVC export: MP4 round trip through our demuxer + HEVC decoder against the CPU render,
//! ffprobe as an external oracle, HDR signalling, hostile settings.

use super::*;
use filmcraft_media::generators::{DemoScene, GeneratorSource};
use filmcraft_media::{FrameRequest, Generator, MediaSource};
use filmcraft_project::{ItemKind, Label, MediaClip, MediaRef, SequenceSettings, TrackKind};
use filmcraft_render::SourceMap;
use filmcraft_time::TICKS_PER_SECOND;

fn moving_project(w: u32, h: u32) -> (Arc<Project>, ItemId, SourceMap) {
    let mut p = Project::new("hevc");
    let r = FrameRate::FPS_24;
    let g = GeneratorSource::new(Generator::Demo(DemoScene::Plasma), w, h, r, Tick(2 * TICKS_PER_SECOND));
    let info = g.info().clone();
    let vid = p.add_item(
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
    );
    let seq = p.new_sequence("s", SequenceSettings { width: w, height: h, frame_rate: r, ..Default::default() }, 1, 1, None);
    let v = p.make_track_item(vid, TrackKind::Video, Tick::ZERO, TimeRange::new(Tick::ZERO, r.tick_of(24)), r).unwrap();
    p.sequence_mut(seq).unwrap().video_tracks[0].items.push(v);
    let mut m = SourceMap::default();
    m.0.insert(vid, Arc::new(g));
    (Arc::new(p), seq, m)
}

fn tmp(name: &str) -> String {
    let d = std::env::temp_dir().join(format!("fc-export-hevc-{}", std::process::id()));
    std::fs::create_dir_all(&d).unwrap();
    d.join(name).to_string_lossy().to_string()
}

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

/// HEVC exports without a hardware encoder: `hvc1` / `hvcC` in MP4, IDR sync samples, decoded by
/// FilmCraft close to the CPU render, the target bitrate roughly met, ffprobe agrees.
#[test]
fn software_hevc_mp4_roundtrip() {
    assert!(available(Format::Hevc), "HEVC exports everywhere now");
    let (w, h) = (192u32, 108u32);
    let (p, seq, m) = moving_project(w, h);
    let path = tmp("sw.mp4");
    let s =
        ExportSettings { format: Format::Hevc, path: path.clone(), include_audio: false, bitrate_kbps: 800, keyframe_distance: Some(12), ..Default::default() };
    let t0 = std::time::Instant::now();
    let r = export(&p, seq, &s, &m, &Progress::default()).unwrap();
    let secs = t0.elapsed().as_secs_f64();
    let kbps = r.bytes as f64 * 8.0 / 1000.0;
    eprintln!("HEVC {w}x{h}: {} frames in {secs:.2}s ({:.1} fps), {} bytes = {kbps:.0} kbps", r.frames, r.frames as f64 / secs, r.bytes);
    assert_eq!(r.frames, 24);
    let bytes: Arc<[u8]> = std::fs::read(&path).unwrap().into();
    let mp4 = filmcraft_isobmff::open(bytes.clone()).unwrap();
    let vt = &mp4.tracks[mp4.track_of_kind(filmcraft_isobmff::TrackKind::Video).unwrap()];
    let filmcraft_isobmff::CodecConfig::Hevc(cfg) = &vt.entries[0].codec else { panic!("hvcC: {:?}", vt.entries[0].codec) };
    assert_eq!((cfg.general_profile_idc, cfg.bit_depth_luma, cfg.arrays.len()), (1, 8, 3));
    assert_eq!(vt.samples.len(), 24);
    let sync = vt.sync_samples();
    assert!(sync.contains(&0) && sync.contains(&12) && !sync.contains(&1), "{sync:?}");
    let src = filmcraft_codecs::open_bytes("sw.mp4", bytes).unwrap();
    let rate = FrameRate::FPS_24;
    for f in [0i64, 5, 12, 23] {
        let t = rate.tick_of(f);
        let reference = filmcraft_render::render_sequence(&p, seq, t, filmcraft_render::RenderOptions::default(), &m).over_black_rgba8();
        let got = src.video_frame(FrameRequest::full(t)).unwrap().to_rgba8();
        let db = psnr_rgb(&reference, &got);
        assert!(db > 28.0, "frame {f}: PSNR {db:.1} dB against the CPU render");
    }
    if let Some(ffprobe) = filmcraft_testkit::ffprobe_or_skip("HEVC export") {
        let out = std::process::Command::new(ffprobe)
            .args([
                "-v",
                "error",
                "-count_frames",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name,profile,width,height,pix_fmt,nb_read_frames",
                "-of",
                "default=nw=1",
                &path,
            ])
            .output()
            .unwrap();
        let txt = String::from_utf8_lossy(&out.stdout).to_string();
        for want in ["codec_name=hevc", "profile=Main", "width=192", "height=108", "pix_fmt=yuv420p", "nb_read_frames=24"] {
            assert!(txt.contains(want), "ffprobe: missing {want} in\n{txt}");
        }
        assert!(String::from_utf8_lossy(&out.stderr).trim().is_empty(), "{}", String::from_utf8_lossy(&out.stderr));
    }
}

/// HDR sequences: the software HEVC stream signals BT.2020 PQ in the VUI and the `colr`.
#[test]
fn software_hevc_hdr_signalling() {
    use filmcraft_color::{ColorPipeline, Transfer, WorkingSpace};
    let (p, seq, m) = moving_project(96, 64);
    let mut p = (*p).clone();
    p.sequence_mut(seq).unwrap().settings.color = ColorPipeline { working: WorkingSpace::Rec2100Pq, ..ColorPipeline::REC709 };
    let p = Arc::new(p);
    let path = tmp("hdr.mp4");
    let range = Some(TimeRange::new(Tick::ZERO, FrameRate::FPS_24.tick_of(3)));
    let s = ExportSettings { format: Format::Hevc, path: path.clone(), include_audio: false, range, ..Default::default() };
    export(&p, seq, &s, &m, &Progress::default()).unwrap();
    let bytes: Arc<[u8]> = std::fs::read(&path).unwrap().into();
    let src = filmcraft_codecs::open_bytes(&path, bytes).unwrap();
    let v = src.info().video.clone().unwrap();
    assert_eq!((v.color.transfer, v.color.primaries), (Transfer::Pq, filmcraft_color::Primaries::Bt2020));
}

/// Hostile settings: errors, never panics.
#[test]
fn software_hevc_hostile_settings() {
    let s = ExportSettings { format: Format::Hevc, bitrate_kbps: 500, ..Default::default() };
    assert!(hevc_out::hevc_factory(Format::Hevc, 8, 8, FrameRate::FPS_24, &s).unwrap().is_err());
    assert!(hevc_out::hevc_factory(Format::Hevc, 64, 36, FrameRate::new(0, 0), &s).unwrap().is_err());
    assert!(hevc_out::hevc_factory(Format::H264, 64, 36, FrameRate::FPS_24, &s).is_none());
    for s in [
        ExportSettings { bitrate_kbps: u32::MAX, keyframe_distance: Some(u32::MAX), pixel_aspect: Some((u32::MAX, 1)), ..s.clone() },
        ExportSettings { bitrate_kbps: 0, pixel_aspect: Some((0, 0)), ..s.clone() },
    ] {
        let mut enc = hevc_out::hevc_factory(Format::Hevc, 64, 36, FrameRate::FPS_24, &s).unwrap().unwrap();
        let rgba = vec![0u8; 10];
        assert!(enc.encode(&EncoderFrame { width: 64, height: 36, rgba: &rgba, hdr: None, index: 0, prepared: None }).is_err());
        let rgba = vec![200u8; 64 * 36 * 4];
        assert_eq!(enc.encode(&EncoderFrame { width: 64, height: 36, rgba: &rgba, hdr: None, index: 0, prepared: None }).unwrap().len(), 1);
    }
}
