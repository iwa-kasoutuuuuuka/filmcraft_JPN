use crate::degrade::{Rng, Vhs, interlace};
use crate::metrics::psnr;
use crate::vhs::{self, BLACK, Fill, Repair, WHITE, analyze};
use crate::{FieldOrder, Plane, YuvPlanes, synth};

const W: usize = 320;
const H: usize = 240;

/// The synthetic scene with a black (16) and a white (235) patch in a still area.
fn scene(n: usize) -> Vec<YuvPlanes> {
    synth::fields(W, H, n)
        .into_iter()
        .map(|mut f| {
            for y in 90..110 {
                for x in 10..40 {
                    f.y.data[y * W + x] = BLACK;
                    f.y.data[y * W + x + 40] = WHITE;
                }
            }
            f
        })
        .collect()
}

/// Interlaced frames of the scene (the ground truth) and the same frames damaged by `damage`.
fn capture(damage: Vhs, seed: u64) -> (Vec<YuvPlanes>, Vec<YuvPlanes>) {
    let truth = interlace(&scene(16), FieldOrder::UpperFirst);
    let mut rng = Rng::new(seed);
    let worn = truth
        .iter()
        .enumerate()
        .map(|(i, f)| {
            let mut f = f.clone();
            damage.apply(&mut f, i, &mut rng);
            f
        })
        .collect();
    (truth, worn)
}

fn crop_rows(p: &Plane, y0: usize, y1: usize) -> Plane {
    Plane::from_vec(p.w, y1 - y0, p.data[y0 * p.w..y1 * p.w].to_vec()).expect("crop")
}

#[test]
fn clean_pictures_need_no_repair() {
    let (truth, _) = capture(Vhs::CLEAN, 1);
    let a = analyze(&truth);
    eprintln!("{a:?}");
    assert_eq!(a.head_switch_lines, 0);
    assert!(a.chroma_delay.is_none_or(|d| d.abs() < 0.3), "{a:?}");
    assert!(a.suggestion().is_identity(), "{:?}", a.suggestion());
}

#[test]
fn head_switching_lines_are_found_and_hidden() {
    for (damage, label) in [(Vhs { head_switch_lines: 6, ..Vhs::CLEAN }, "alone"), (Vhs { head_switch_lines: 6, ..Vhs::default() }, "with the default damage")]
    {
        let (_, worn) = capture(damage, 3);
        let a = analyze(&worn);
        eprintln!("head switching {label}: {} lines", a.head_switch_lines);
        assert!((6..=8).contains(&a.head_switch_lines), "{label}: {a:?}");
    }
    // repeating the last clean line of the field is closer to the truth than the torn lines
    let (truth, worn) = capture(Vhs { head_switch_lines: 6, ..Vhs::CLEAN }, 3);
    let r = Repair { head_switch_lines: 6, fill: Fill::Extend, ..Repair::default() };
    let (mut before, mut after) = (0.0, 0.0);
    for (t, w) in truth.iter().zip(&worn) {
        let fixed = r.apply(w);
        before += psnr(&crop_rows(&w.y, H - 6, H), &crop_rows(&t.y, H - 6, H));
        after += psnr(&crop_rows(&fixed.y, H - 6, H), &crop_rows(&t.y, H - 6, H));
        // nothing above the hidden lines changes
        assert_eq!(crop_rows(&fixed.y, 0, H - 6), crop_rows(&w.y, 0, H - 6));
    }
    let n = truth.len() as f64;
    eprintln!("bottom lines: {:.2} dB → {:.2} dB", before / n, after / n);
    assert!(after > before + 6.0);
    // black fill: luma 16, neutral chroma
    let black = Repair { head_switch_lines: 6, ..Repair::default() }.apply(&worn[0]);
    assert!(black.y.row(H - 1).iter().all(|&v| v == BLACK));
    assert!(black.u.row(H - 1).iter().all(|&v| (v - 128.0 / 255.0).abs() < 1e-6));
}

#[test]
fn chroma_delay_is_measured_and_corrected() {
    for (dx, damage) in
        [(2.0, Vhs { chroma_dx: 2.0, ..Vhs::CLEAN }), (-3.0, Vhs { chroma_dx: -3.0, ..Vhs::CLEAN }), (2.0, Vhs { chroma_dx: 2.0, ..Vhs::default() })]
    {
        let (truth, worn) = capture(damage, 5);
        let a = analyze(&worn);
        let got = a.chroma_delay.expect("a delay");
        eprintln!("chroma delay {dx}: measured {got:.2} (correlation {:.2})", a.chroma_confidence);
        assert!((got - dx).abs() < 0.5, "{dx}: {a:?}");
        if damage.noise_c == 0.0 {
            let r = a.suggestion();
            let (mut before, mut after) = (0.0, 0.0);
            for (t, w) in truth.iter().zip(&worn) {
                let fixed = r.apply(w);
                before += psnr(&w.v, &t.v);
                after += psnr(&fixed.v, &t.v);
            }
            eprintln!("  Cr {:.2} dB → {:.2} dB", before / truth.len() as f64, after / truth.len() as f64);
            assert!(after > before + 3.0);
        }
    }
}

#[test]
fn chroma_delay_on_subsampled_chroma_is_in_luma_pixels() {
    // 4:2:2: chroma at half width, delayed by 1.5 chroma pixels = 3 luma pixels
    let (_, worn) = capture(Vhs::CLEAN, 1);
    let half = |p: &Plane| {
        let mut d = Vec::with_capacity(p.w / 2 * p.h);
        for y in 0..p.h {
            for x in 0..p.w / 2 {
                d.push(0.5 * (p.data[y * p.w + 2 * x] + p.data[y * p.w + 2 * x + 1]));
            }
        }
        Plane::from_vec(p.w / 2, p.h, d).expect("half")
    };
    let f422: Vec<YuvPlanes> = worn
        .iter()
        .map(|f| YuvPlanes { y: f.y.clone(), u: crate::degrade::shift(&half(&f.u), 1.5, 0.0), v: crate::degrade::shift(&half(&f.v), 1.5, 0.0) })
        .collect();
    let a = analyze(&f422);
    let got = a.chroma_delay.expect("a delay");
    eprintln!("4:2:2 delay: {got:.2} luma pixels");
    assert!((got - 3.0).abs() < 0.6, "{a:?}");
    let fixed = a.suggestion().apply(&f422[0]);
    assert_eq!((fixed.u.w, fixed.u.h), (W / 2, H));
}

#[test]
fn wrong_capture_range_is_mapped_back() {
    // a capture card set to full range: 16 → 0, 235 → 255
    let (truth, worn) = capture(Vhs { black: 0.0, white: 1.0, ..Vhs::CLEAN }, 1);
    let a = analyze(&worn);
    eprintln!("full range: low {:.1}, high {:.1}", a.luma_low * 255.0, a.luma_high * 255.0);
    let r = a.suggestion();
    assert!(r.black.abs() < 3.0 / 255.0 && (r.white - 1.0).abs() < 3.0 / 255.0, "{r:?}");
    let (mut before, mut after) = (0.0, 0.0);
    for (t, w) in truth.iter().zip(&worn) {
        before += psnr(&w.y, &t.y);
        after += psnr(&r.apply(w).y, &t.y);
    }
    eprintln!("luma {:.2} dB → {:.2} dB", before / truth.len() as f64, after / truth.len() as f64);
    assert!(after > before + 10.0);
    // super-whites only: black stays
    let (_, hot) = capture(Vhs { white: 250.0 / 255.0, ..Vhs::CLEAN }, 1);
    let r = analyze(&hot).suggestion();
    assert_eq!(r.black, BLACK);
    assert!((r.white * 255.0 - 250.0).abs() < 3.0, "{r:?}");
}

#[test]
fn tape_noise_does_not_move_the_levels() {
    let (_, worn) = capture(Vhs::default(), 7);
    let a = analyze(&worn);
    eprintln!("noisy legal capture: low {:.1}, high {:.1}", a.luma_low * 255.0, a.luma_high * 255.0);
    let r = a.suggestion();
    assert_eq!((r.black, r.white), (BLACK, WHITE), "{a:?}");
}

#[test]
fn hostile_values_do_not_panic() {
    let r = Repair {
        head_switch_lines: usize::MAX,
        fill: Fill::Extend,
        chroma_delay: f32::NAN,
        black: f32::INFINITY,
        white: -3.0,
        line_jitter: true,
        chroma_bleed: f32::NAN,
    };
    let s = r.sanitized(480);
    assert_eq!(s.head_switch_lines, 120.min(vhs::MAX_HEAD_SWITCH_LINES));
    assert_eq!((s.chroma_delay, s.black, s.white), (0.0, BLACK, WHITE));
    for f in [YuvPlanes::filled(0, 0, [0.5; 3]), YuvPlanes::filled(1, 1, [0.5; 3]), YuvPlanes { y: Plane::new(8, 8), u: Plane::new(0, 0), v: Plane::new(3, 1) }]
    {
        let _ = r.apply(&f);
        let _ = Repair { chroma_delay: 1e9, black: 0.0, white: 1.0, head_switch_lines: 3, fill: Fill::Black, line_jitter: true, chroma_bleed: 1e9 }.apply(&f);
        let _ = analyze(&[f.clone(), YuvPlanes::filled(4, 4, [0.1; 3])]).suggestion();
    }
    let a = analyze(&[]);
    assert_eq!(a.frames, 0);
    assert!(a.suggestion().is_identity());
}

#[test]
fn horizontal_edges_near_the_bottom_are_not_head_switching() {
    // rooftop-like bands just above the bottom: lines differ strongly from the lines two above
    let banded = |mut f: YuvPlanes| {
        for y in H - 40..H {
            let v = if (y / 3) % 2 == 0 { 0.2 } else { 0.8 };
            f.y.data[y * W..(y + 1) * W].fill(v);
        }
        f
    };
    let truth: Vec<YuvPlanes> = interlace(&scene(16), FieldOrder::UpperFirst).into_iter().map(banded).collect();
    assert_eq!(analyze(&truth).head_switch_lines, 0);
    let mut rng = Rng::new(4);
    let damage = Vhs { head_switch_lines: 6, ..Vhs::default() };
    let worn: Vec<YuvPlanes> = truth
        .iter()
        .enumerate()
        .map(|(i, f)| {
            let mut f = f.clone();
            damage.apply(&mut f, i, &mut rng);
            f
        })
        .collect();
    let a = analyze(&worn);
    assert!((6..=8).contains(&a.head_switch_lines), "{a:?}");
}
