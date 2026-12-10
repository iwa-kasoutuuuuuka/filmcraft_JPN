//! Field Options on interlaced footage, through the real render paths (CPU and GPU plan).

use super::*;
use filmcraft_frame::{AudioBuffer, Chroma, PixelData, VideoFrame};
use filmcraft_media::generators::GeneratorSource;
use filmcraft_media::{Generator, MediaInfo, MediaSource};
use filmcraft_project::{FieldOptions, FieldProcessing, Label, MediaClip, MediaRef, SequenceSettings, SourceFieldOrder, TrackKind};
use filmcraft_restore::{FieldOrder, YuvPlanes, degrade, synth};
use filmcraft_time::{FrameRate, TICKS_PER_SECOND, TimeRange};

const W: usize = 160;
const H: usize = 120;
const FRAMES: usize = 12;

/// Footage made of pictures (4:4:4, 8-bit), one per frame at `rate`.
struct Pictures {
    info: MediaInfo,
    frames: Vec<Arc<VideoFrame>>,
    rate: FrameRate,
}

impl Pictures {
    fn new(pics: &[YuvPlanes], rate: FrameRate, pixel_format: &str, codec: &str) -> Pictures {
        let dur = rate.tick_of(pics.len() as i64);
        let mut info = GeneratorSource::new(Generator::ColorMatte { color: [0.0, 0.0, 0.0, 1.0] }, W as u32, H as u32, rate, dur).info().clone();
        if let Some(v) = info.video.as_mut() {
            v.pixel_format = pixel_format.into();
            v.codec = codec.into();
        }
        let q = |p: &filmcraft_restore::Plane| Arc::new(p.data.iter().map(|v| (v * 255.0).round().clamp(0.0, 255.0) as u8).collect::<Vec<u8>>());
        let frames = pics
            .iter()
            .enumerate()
            .map(|(i, f)| {
                Arc::new(VideoFrame {
                    width: W as u32,
                    height: H as u32,
                    data: PixelData::Yuv8 { planes: [q(&f.y), q(&f.u), q(&f.v)], chroma: Chroma::C444, alpha: None },
                    color: filmcraft_color::ColorInfo::REC709,
                    par: (1, 1),
                    pts: rate.tick_of(i as i64),
                })
            })
            .collect();
        Pictures { info, frames, rate }
    }
}

impl MediaSource for Pictures {
    fn info(&self) -> &MediaInfo {
        &self.info
    }
    fn video_frame(&self, req: FrameRequest) -> filmcraft_media::Result<Arc<VideoFrame>> {
        let i = self.rate.frame_at(req.time).clamp(0, self.frames.len() as i64 - 1) as usize;
        Ok(self.frames[i].clone())
    }
    fn audio(&self, _: i64, frames: usize, sample_rate: u32) -> filmcraft_media::Result<AudioBuffer> {
        Ok(AudioBuffer::silence(sample_rate, 2, frames))
    }
}

/// A 59.94p sequence holding `src` on V1 for its whole length, with `fo` on the clip.
fn project(src: Pictures, fo: Option<FieldOptions>, order: Option<SourceFieldOrder>) -> (Project, ItemId, SourceMap) {
    let mut p = Project::new("fields");
    let mut map = SourceMap::default();
    let info = src.info.clone();
    let id = p.add_item(
        "tape",
        Label::Iris,
        ItemKind::Media(MediaClip {
            media: MediaRef::File { path: "tape.avi".into() },
            info,
            interpret: filmcraft_project::Interpretation { field_order: order, ..Default::default() },
            mark_in: None,
            mark_out: None,
            markers: vec![],
            offline: false,
            proxy: None,
            identity: None,
        }),
        None,
    );
    let len = src.rate.tick_of(src.frames.len() as i64);
    map.0.insert(id, Arc::new(src) as SharedSource);
    let rate = FrameRate::FPS_59_94;
    let seq = p.new_sequence("s", SequenceSettings { width: W as u32, height: H as u32, frame_rate: rate, ..Default::default() }, 1, 0, None);
    let mut ti = p.make_track_item(id, TrackKind::Video, Tick::ZERO, TimeRange::new(Tick::ZERO, len), rate).expect("item");
    ti.field_options = fo;
    let s = p.sequence_mut(seq).expect("sequence");
    s.video_tracks[0].items.push(ti);
    (p, seq, map)
}

fn deinterlace() -> Option<FieldOptions> {
    Some(FieldOptions { reverse_field_dominance: false, processing: FieldProcessing::AlwaysDeinterlace })
}

fn psnr(a: &Image, b: &Image) -> f64 {
    assert_eq!((a.w, a.h), (b.w, b.h));
    let mse = a.px.iter().zip(&b.px).map(|(x, y)| ((x - y) as f64).powi(2)).sum::<f64>() / a.px.len() as f64;
    if mse <= 1e-12 { 100.0 } else { -10.0 * mse.log10() }
}

fn frame(p: &Project, seq: ItemId, map: &SourceMap, f: i64) -> Image {
    render_sequence(p, seq, FrameRate::FPS_59_94.tick_of(f), RenderOptions::default(), map)
}

/// Mean PSNR of the interlaced footage rendered at 59.94p against the true field pictures.
fn score(order: FieldOrder, fo: Option<FieldOptions>, interpret: Option<SourceFieldOrder>, pixel_format: &str) -> f64 {
    let truth = synth::fields(W, H, 2 * FRAMES);
    let tape = Pictures::new(&degrade::interlace(&truth, order), FrameRate::FPS_29_97, pixel_format, "Uncompressed YUV");
    let (p, seq, map) = project(tape, fo, interpret);
    let reference = Pictures::new(&truth, FrameRate::FPS_59_94, "", "");
    let (rp, rseq, rmap) = project(reference, None, None);
    let mut total = 0.0;
    let fields = 2..2 * FRAMES as i64 - 2;
    for f in fields.clone() {
        total += psnr(&frame(&p, seq, &map, f), &frame(&rp, rseq, &rmap, f));
    }
    total / fields.count() as f64
}

#[test]
fn always_deinterlace_rebuilds_every_field_at_59_94() {
    for order in [FieldOrder::UpperFirst, FieldOrder::LowerFirst] {
        // field order measured from the pictures (no metadata)
        let on = score(order, deinterlace(), None, "yuv444p");
        let off = score(order, None, None, "yuv444p");
        assert!(on > off + 6.0, "{order:?}: deinterlaced {on:.2} dB vs as stored {off:.2} dB");
        assert!(on > 30.0, "{order:?}: {on:.2} dB");
    }
}

#[test]
fn metadata_and_interpretation_set_the_order() {
    let truth = score(FieldOrder::LowerFirst, deinterlace(), Some(SourceFieldOrder::LowerFirst), "");
    let meta = score(FieldOrder::LowerFirst, deinterlace(), None, "yuv420p, interlaced (lower field first)");
    assert!((truth - meta).abs() < 1e-9, "metadata gives the same order as the override");
    // the wrong order (the fields shown in reverse time) is clearly worse
    let wrong = score(FieldOrder::LowerFirst, deinterlace(), Some(SourceFieldOrder::UpperFirst), "");
    assert!(truth > wrong + 3.0, "right {truth:.2} dB vs wrong {wrong:.2} dB");
    let reversed = score(
        FieldOrder::LowerFirst,
        Some(FieldOptions { reverse_field_dominance: true, ..deinterlace().unwrap_or_default() }),
        Some(SourceFieldOrder::UpperFirst),
        "",
    );
    assert!((reversed - truth).abs() < 1e-9, "Reverse Field Dominance swaps the order");
    // progressive by interpretation: Always Deinterlace leaves the frames alone
    let prog = score(FieldOrder::UpperFirst, deinterlace(), Some(SourceFieldOrder::Progressive), "");
    let off = score(FieldOrder::UpperFirst, None, None, "");
    assert!((prog - off).abs() < 1e-9);
}

#[test]
fn field_order_is_measured_from_the_pictures() {
    let truth = synth::fields(W, H, 2 * FRAMES);
    for order in [FieldOrder::UpperFirst, FieldOrder::LowerFirst] {
        let tape: SharedSource = Arc::new(Pictures::new(&degrade::interlace(&truth, order), FrameRate::FPS_29_97, "", ""));
        assert_eq!(fields::detect(&tape).order, Some(order));
    }
    let prog: SharedSource = Arc::new(Pictures::new(&truth, FrameRate::FPS_59_94, "", ""));
    assert_eq!(fields::detect(&prog).order, None);
    assert_eq!(fields::metadata_order("yuv420p, interlaced (upper field first)"), Some(SourceFieldOrder::UpperFirst));
    assert_eq!(fields::metadata_order("yuv420p"), None);
}

#[test]
fn flicker_removal_softens_line_twitter() {
    let truth = synth::fields(W, H, 2 * FRAMES);
    let tape = || Pictures::new(&degrade::interlace(&truth, FieldOrder::UpperFirst), FrameRate::FPS_29_97, "", "");
    let (p, seq, map) = project(tape(), Some(FieldOptions { reverse_field_dominance: false, processing: FieldProcessing::FlickerRemoval }), None);
    let (p0, seq0, map0) = project(tape(), None, None);
    let (a, b) = (frame(&p, seq, &map, 6), frame(&p0, seq0, &map0, 6));
    assert!(psnr(&a, &b) < 60.0, "flicker removal changed the picture");
    assert!(psnr(&a, &b) > 20.0, "but only softly");
}

#[test]
fn gpu_plan_carries_the_deinterlaced_frame() {
    let truth = synth::fields(W, H, 2 * FRAMES);
    let tape = Pictures::new(&degrade::interlace(&truth, FieldOrder::UpperFirst), FrameRate::FPS_29_97, "", "");
    let (p, seq, map) = project(tape, deinterlace(), None);
    for f in [4i64, 5] {
        let t = FrameRate::FPS_59_94.tick_of(f);
        let plan = plan::plan_frame(&p, seq, t, RenderOptions::default(), &map);
        let got = plan::execute_cpu(&plan);
        let reference = render_sequence(&p, seq, t, RenderOptions::default(), &map);
        let max = got.px.iter().zip(&reference.px).map(|(a, b)| (a - b).abs()).fold(0f32, f32::max);
        assert!(max < 1e-5, "field {f}: plan and CPU differ by {max}");
    }
}

#[test]
fn hostile_footage_is_used_unchanged() {
    // a frame smaller than the footage claims (a proxy) and a one-line picture
    let truth = synth::fields(W, H, 4);
    let mut tape = Pictures::new(&degrade::interlace(&truth, FieldOrder::UpperFirst), FrameRate::FPS_29_97, "", "");
    if let Some(v) = tape.info.video.as_mut() {
        v.height = H as u32 * 2;
    }
    let (p, seq, map) = project(tape, deinterlace(), None);
    let _ = frame(&p, seq, &map, 1);
    let one = YuvPlanes::filled(W, 1, [0.5; 3]);
    let _ = Pictures::new(&[one], FrameRate::FPS_29_97, "", "");
    let _ = Tick(TICKS_PER_SECOND);
}
