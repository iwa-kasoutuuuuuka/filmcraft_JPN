use std::sync::Arc;

use filmcraft_frame::{Chroma, PixelData, VideoFrame};

use crate::degrade::{self, Rng, Vhs};
use crate::deinterlace::{bob, bob_yuv, flicker_filter, line_double};
use crate::field_order::{self, comb};
use crate::metrics::{psnr, psnr_yuv, ssim};
use crate::{FieldOrder, Parity, Plane, YuvPlanes, synth};

const W: usize = 160;
const H: usize = 120;

/// Region of a plane (x0..x1, y0..y1) as its own plane.
fn crop(p: &Plane, x0: usize, x1: usize, y0: usize, y1: usize) -> Plane {
    let mut d = Vec::new();
    for y in y0..y1 {
        d.extend_from_slice(&p.row(y)[x0..x1]);
    }
    Plane::from_vec(x1 - x0, y1 - y0, d).expect("crop")
}

/// Mean PSNR (luma) of bob / line doubling / weave against the field-rate ground truth.
fn scores(order: FieldOrder) -> (f64, f64, f64, f64) {
    let truth = synth::fields(W, H, 16);
    let frames = degrade::interlace(&truth, order);
    let (mut b, mut l, mut wv, mut still, mut n) = (0.0, 0.0, 0.0, 0.0, 0.0);
    for i in 1..frames.len() - 1 {
        for second in [false, true] {
            let keep = order.field(second);
            let got = bob(Some(&frames[i - 1].y), &frames[i].y, Some(&frames[i + 1].y), keep, !second);
            let want = &truth[2 * i + usize::from(second)].y;
            b += psnr(&got, want);
            l += psnr(&line_double(&frames[i].y, keep), want);
            wv += psnr(&frames[i].y, want);
            // the still fine lines (upper right) must come back exactly
            still += psnr(&crop(&got, 100, 160, 0, 34), &crop(want, 100, 160, 0, 34));
            n += 1.0;
        }
    }
    eprintln!("{order:?}: bob {:.2} dB, line doubling {:.2} dB, weave {:.2} dB, still detail {:.2} dB", b / n, l / n, wv / n, still / n);
    (b / n, l / n, wv / n, still / n)
}

#[test]
fn bob_beats_line_doubling_and_weave_upper_first() {
    let (b, l, w, still) = scores(FieldOrder::UpperFirst);
    assert!(b > l + 2.0, "bob {b:.2} dB vs line doubling {l:.2} dB");
    assert!(b > w + 2.0, "bob {b:.2} dB vs weave {w:.2} dB");
    assert!(still > 40.0, "still detail {still:.2} dB");
}

#[test]
fn bob_beats_line_doubling_and_weave_lower_first() {
    let (b, l, w, still) = scores(FieldOrder::LowerFirst);
    assert!(b > l + 2.0, "bob {b:.2} dB vs line doubling {l:.2} dB");
    assert!(b > w + 2.0, "bob {b:.2} dB vs weave {w:.2} dB");
    assert!(still > 40.0, "still detail {still:.2} dB");
}

#[test]
fn bob_without_neighbours_does_not_comb() {
    let truth = synth::fields(W, H, 6);
    let frames = degrade::interlace(&truth, FieldOrder::UpperFirst);
    let cur = &frames[1].y;
    // below the still fine lines (lines at the field's Nyquist rate cannot be rebuilt spatially)
    let low = |p: &Plane| crop(p, 0, W, 40, H);
    let truth_comb = comb(&low(&truth[2].y));
    assert!(comb(&low(cur)) > truth_comb * 3.0 + 1e-4, "the interlaced frame combs");
    for (prev, next) in [(None, None), (None, Some(&frames[2].y)), (Some(&frames[0].y), None)] {
        let out = bob(prev, cur, next, Parity::Top, true);
        let c = comb(&low(&out));
        assert!(c < truth_comb * 1.5 + 2e-5, "{c} vs truth {truth_comb} (interlaced {})", comb(&low(cur)));
    }
}

#[test]
fn edge_directed_interpolation_keeps_diagonals_smooth() {
    // a still diagonal edge, no neighbours: the spatial guess alone
    let truth = synth::scene(W, H, 0.0);
    let out = bob(None, &truth.y, None, Parity::Top, true);
    let ld = line_double(&truth.y, Parity::Top);
    let region = |p: &Plane| crop(p, 0, 70, 80, 120);
    let (e, l) = (psnr(&region(&out), &region(&truth.y)), psnr(&region(&ld), &region(&truth.y)));
    assert!(e > l + 3.0, "ELA {e:.2} dB vs line doubling {l:.2} dB");
}

/// A running counter: a thin bar that jumps 2 px between frames and is absent from the fields in
/// between (pixels it covers in both frames show no change there).
#[test]
fn changing_thin_strokes_do_not_ghost() {
    let pic = |j: usize| {
        let mut p = YuvPlanes::filled(64, 32, [0.2, 0.5, 0.5]);
        let x0 = match j % 4 {
            0 => Some(20),
            2 => Some(22),
            _ => None,
        };
        if let Some(x0) = x0 {
            for y in 8..24 {
                for x in x0..x0 + 4 {
                    p.y.data[y * 64 + x] = 0.9;
                }
            }
        }
        p
    };
    let truth: Vec<YuvPlanes> = (0..12).map(pic).collect();
    let frames = degrade::interlace(&truth, FieldOrder::UpperFirst);
    for i in 1..frames.len() - 1 {
        let got = bob(Some(&frames[i - 1].y), &frames[i].y, Some(&frames[i + 1].y), Parity::Top, true);
        // inside the bar, away from its top and bottom edges (ambiguous for any bob)
        let p = psnr(&crop(&got, 16, 30, 10, 22), &crop(&truth[2 * i].y, 16, 30, 10, 22));
        assert!(p > 30.0, "frame {i}: {p:.2} dB");
    }
}

/// Thin lit windows (2 lines tall) of a night scene panning slowly sideways: weaving would
/// barely comb, so the deinterlacer must not throw their detail away for the spatial guess.
#[test]
fn slow_pans_keep_thin_detail() {
    let pic = |j: usize| {
        let mut p = YuvPlanes::filled(96, 48, [0.08, 0.5, 0.5]);
        let dx = 0.5 * j as f32;
        for y in 0..48 {
            for x in 0..96 {
                // windows: 6 wide, 2 tall, on a 10 × 5 grid, moving right
                let xf = (x as f32 - dx).rem_euclid(10.0);
                let k = (6.0 - xf).clamp(0.0, 1.0);
                if y % 5 < 2 {
                    p.y.data[y * 96 + x] = 0.08 + 0.7 * k;
                }
            }
        }
        p
    };
    let truth: Vec<YuvPlanes> = (0..16).map(pic).collect();
    let frames = degrade::interlace(&truth, FieldOrder::UpperFirst);
    let (mut b, mut w, mut n) = (0.0, 0.0, 0.0);
    for i in 1..frames.len() - 1 {
        for second in [false, true] {
            let keep = FieldOrder::UpperFirst.field(second);
            let got = bob(Some(&frames[i - 1].y), &frames[i].y, Some(&frames[i + 1].y), keep, !second);
            let want = &truth[2 * i + usize::from(second)].y;
            b += psnr(&got, want);
            w += psnr(&frames[i].y, want);
            n += 1.0;
        }
    }
    let (b, w) = (b / n, w / n);
    assert!(b > w + 1.0, "bob {b:.2} dB vs weave {w:.2} dB");
}

#[test]
fn bob_handles_hostile_sizes() {
    let empty = Plane::new(0, 0);
    assert_eq!(bob(None, &empty, None, Parity::Top, true), empty);
    let one = Plane::filled(5, 1, 0.3);
    assert_eq!(bob(Some(&one), &one, Some(&one), Parity::Bottom, false), one);
    let a = Plane::filled(8, 6, 0.5);
    let other = Plane::filled(7, 6, 0.1);
    let out = bob(Some(&other), &a, Some(&other), Parity::Bottom, false);
    assert_eq!(out, a, "mismatched neighbours are ignored");
    assert_eq!(flicker_filter(&empty), empty);
    let yuv = YuvPlanes::filled(4, 4, [0.5; 3]);
    assert_eq!(bob_yuv(None, &yuv, None, Parity::Top, true), yuv);
    // non-finite samples never panic
    let mut nan = Plane::filled(6, 6, 0.5);
    nan.data[7] = f32::NAN;
    let _ = bob(Some(&nan), &nan, Some(&nan), Parity::Top, true);
    nan.data.fill(f32::INFINITY);
    let _ = bob(Some(&nan), &nan, Some(&nan), Parity::Bottom, false);
    let _ = crate::field_order::detect(&[nan.clone(), nan.clone()]);
    assert_eq!(Plane::filled(usize::MAX, 2, 0.0).data.len(), 0, "huge sizes are refused");
}

#[test]
fn flicker_filter_keeps_flat_areas_and_softens_line_twitter() {
    let flat = Plane::filled(10, 10, 0.4);
    assert!(flicker_filter(&flat).data.iter().all(|v| (v - 0.4).abs() < 1e-6));
    let mut lines = Plane::new(10, 10);
    for y in 0..10 {
        for x in 0..10 {
            lines.data[y * 10 + x] = if y % 2 == 0 { 1.0 } else { 0.0 };
        }
    }
    assert!(comb(&flicker_filter(&lines)) < comb(&lines) * 0.5);
}

#[test]
fn field_order_is_detected_both_ways() {
    let truth = synth::fields(W, H, 20);
    for order in [FieldOrder::UpperFirst, FieldOrder::LowerFirst] {
        let frames: Vec<Plane> = degrade::interlace(&truth, order).into_iter().map(|f| f.y).collect();
        let d = field_order::detect(&frames);
        assert_eq!(d.order, Some(order), "{d:?}");
        assert!(d.confidence() > 2.0 * field_order::MIN_CONFIDENCE, "{d:?}");
    }
}

#[test]
fn field_order_detection_survives_vhs_damage() {
    let truth = synth::fields(W, H, 20);
    for order in [FieldOrder::UpperFirst, FieldOrder::LowerFirst] {
        let frames: Vec<Plane> = Vhs::default().capture(&truth, order, 7).into_iter().map(|f| f.y).collect();
        assert_eq!(field_order::detect(&frames).order, Some(order));
    }
}

/// A noisy, worn tape: heavy noise and jitter must not hide the order.
#[test]
fn field_order_detection_survives_heavy_tape_noise() {
    let truth = synth::fields(W, H, 20);
    let worn = Vhs { noise_y: 0.08, noise_c: 0.08, jitter: 1.2, dropouts: 8, ..Vhs::default() };
    for order in [FieldOrder::UpperFirst, FieldOrder::LowerFirst] {
        for seed in 1..4 {
            let frames: Vec<Plane> = worn.capture(&truth, order, seed).into_iter().map(|f| f.y).collect();
            let d = field_order::detect(&frames);
            assert_eq!(d.order, Some(order), "seed {seed}: {d:?}");
        }
    }
}

#[test]
fn progressive_and_still_material_give_no_order() {
    let truth = synth::fields(W, H, 20);
    // progressive frames: every other field-rate picture, whole
    let prog: Vec<Plane> = truth.iter().step_by(2).map(|f| f.y.clone()).collect();
    assert_eq!(field_order::detect(&prog).order, None);
    let still = vec![truth[0].y.clone(); 6];
    assert_eq!(field_order::detect(&still).order, None);
    assert_eq!(field_order::detect(&[]).order, None);
    assert_eq!(field_order::detect(&[Plane::new(0, 0), Plane::new(3, 3)]).order, None);
}

#[test]
fn degradation_is_deterministic_and_damaging() {
    let truth = synth::fields(W, H, 6);
    let a = Vhs::default().capture(&truth, FieldOrder::UpperFirst, 42);
    let b = Vhs::default().capture(&truth, FieldOrder::UpperFirst, 42);
    let c = Vhs::default().capture(&truth, FieldOrder::UpperFirst, 43);
    assert_eq!(a, b);
    assert_ne!(a, c);
    let clean = Vhs::CLEAN.capture(&truth, FieldOrder::UpperFirst, 42);
    assert_eq!(clean, degrade::interlace(&truth, FieldOrder::UpperFirst));
    assert!(psnr_yuv(&a[1], &clean[1]) < psnr_yuv(&clean[1], &clean[1]) - 20.0);
}

#[test]
fn chroma_shift_moves_colour_only() {
    let mut f = synth::scene(W, H, 0.0);
    let orig = f.clone();
    degrade::chroma_shift(&mut f, 3.0, 0.0);
    assert_eq!(f.y, orig.y);
    // shifting back restores the chroma away from the edges
    let back = degrade::shift(&f.u, -3.0, 0.0);
    assert!(psnr(&crop(&back, 10, 150, 0, H), &crop(&orig.u, 10, 150, 0, H)) > 40.0);
}

#[test]
fn line_jitter_and_head_switch_stay_in_bounds() {
    let mut f = synth::scene(W, H, 0.0);
    let mut rng = Rng::new(1);
    let offs = degrade::line_jitter(&mut f, 1.0, &mut rng);
    assert_eq!(offs.len(), H);
    assert!(offs.iter().all(|o| o.abs() <= 4.0));
    let before = f.clone();
    degrade::head_switch(&mut f, 8, &mut rng);
    assert_eq!(crop(&f.y, 0, W, 0, H - 8), crop(&before.y, 0, W, 0, H - 8), "only the bottom lines change");
    degrade::head_switch(&mut f, 10_000, &mut rng);
    let mut empty = YuvPlanes::filled(0, 0, [0.0; 3]);
    degrade::Vhs::default().apply(&mut empty, 0, &mut rng);
}

#[test]
fn metrics_are_sane() {
    let a = synth::scene(W, H, 0.0).y;
    assert_eq!(psnr(&a, &a), 100.0);
    assert!((ssim(&a, &a) - 1.0).abs() < 1e-9);
    let mut n = a.clone();
    let mut rng = Rng::new(3);
    for v in &mut n.data {
        *v += 0.05 * rng.gauss();
    }
    let p = psnr(&a, &n);
    assert!((24.0..28.0).contains(&p), "σ = 0.05 → ~26 dB, got {p}");
    assert!(ssim(&a, &n) < 0.95);
    assert_eq!(psnr(&a, &Plane::new(3, 3)), 0.0);
    assert_eq!(ssim(&a, &Plane::new(3, 3)), 0.0);
}

fn yuv8_frame(w: u32, h: u32, chroma: Chroma) -> VideoFrame {
    let (sx, sy) = chroma.shifts();
    let (cw, ch) = (w.div_ceil(1 << sx) as usize, h.div_ceil(1 << sy) as usize);
    let n = (w * h) as usize;
    let y: Vec<u8> = (0..n).map(|i| (i * 7 % 256) as u8).collect();
    let u: Vec<u8> = (0..cw * ch).map(|i| (i * 3 % 256) as u8).collect();
    let v: Vec<u8> = (0..cw * ch).map(|i| (255 - i % 256) as u8).collect();
    VideoFrame { data: PixelData::Yuv8 { planes: [Arc::new(y), Arc::new(u), Arc::new(v)], chroma, alpha: None }, ..VideoFrame::rgba8(w, h, vec![0; n * 4]) }
}

#[test]
fn frames_round_trip_through_planes() {
    for chroma in [Chroma::C420, Chroma::C422, Chroma::C444] {
        let f = yuv8_frame(13, 9, chroma);
        let p = crate::frame::to_planes(&f).expect("planar");
        let back = crate::frame::with_planes(&f, &p).expect("same size");
        match (&f.data, &back.data) {
            (PixelData::Yuv8 { planes: a, .. }, PixelData::Yuv8 { planes: b, .. }) => assert_eq!(a, b),
            _ => panic!("format changed"),
        }
    }
    // 10-bit
    let n = 4 * 4;
    let f = VideoFrame {
        data: PixelData::Yuv16 {
            planes: [Arc::new((0..n as u16).map(|i| i * 60).collect()), Arc::new(vec![512; 4]), Arc::new(vec![1023; 4])],
            chroma: Chroma::C420,
            bits: 10,
            alpha: None,
        },
        ..VideoFrame::rgba8(4, 4, vec![0; n * 4])
    };
    let p = crate::frame::to_planes(&f).expect("planar");
    let back = crate::frame::with_planes(&f, &p).expect("same size");
    match (&f.data, &back.data) {
        (PixelData::Yuv16 { planes: a, .. }, PixelData::Yuv16 { planes: b, .. }) => assert_eq!(a, b),
        _ => panic!("format changed"),
    }
}

#[test]
fn non_planar_or_broken_frames_are_left_alone() {
    let rgba = VideoFrame::rgba8(4, 4, vec![0; 64]);
    assert!(crate::frame::to_planes(&rgba).is_none());
    // planes shorter than the size claims
    let broken = VideoFrame {
        data: PixelData::Yuv8 { planes: [Arc::new(vec![0; 3]), Arc::new(vec![0; 4]), Arc::new(vec![0; 4])], chroma: Chroma::C420, alpha: None },
        ..VideoFrame::rgba8(4, 4, vec![0; 64])
    };
    assert!(crate::frame::to_planes(&broken).is_none());
    let f = yuv8_frame(8, 8, Chroma::C420);
    let wrong = YuvPlanes::filled(8, 8, [0.5; 3]);
    assert!(crate::frame::with_planes(&f, &wrong).is_none(), "4:4:4 planes on a 4:2:0 frame");
}
