//! R3 (second half) and R4: line jitter, dropouts, chroma bleed, dot crawl, flicker and noise.

use crate::degrade::{Rng, Vhs, interlace};
use crate::metrics::psnr;
use crate::vhs::{Analysis, Repair, Temporal, analyze};
use crate::{FieldOrder, Plane, YuvPlanes, denoise, dropout, synth, tbc};

const W: usize = 320;
const H: usize = 240;
const FRAMES: usize = 12;

/// The synthetic scene with still coloured patches in the upper left (still colour edges, where
/// dot crawl can be seen and cancelled).
fn scene() -> Vec<YuvPlanes> {
    synth::fields(W, H, 2 * FRAMES)
        .into_iter()
        .map(|mut f| {
            // still vertical texture across the picture (real pictures have detail everywhere;
            // line jitter can only be measured where there is some)
            for y in 64..104 {
                for x in 0..W {
                    let xf = x as f32;
                    f.y.data[y * W + x] = 0.5 + 0.2 * (0.7 * xf).sin() + 0.1 * (0.23 * xf).sin();
                }
            }
            for (x0, u, v) in [(12usize, 0.3f32, 0.75f32), (52, 0.7, 0.35), (92, 0.25, 0.3)] {
                for y in 20..60 {
                    for x in x0..x0 + 30 {
                        f.y.data[y * W + x] = 0.5;
                        f.u.data[y * W + x] = u;
                        f.v.data[y * W + x] = v;
                    }
                }
            }
            f
        })
        .collect()
}

/// Interlaced frames of the synthetic scene (the truth) and the same frames with `damage`.
fn capture(damage: Vhs, seed: u64) -> (Vec<YuvPlanes>, Vec<YuvPlanes>) {
    let truth = interlace(&scene(), FieldOrder::UpperFirst);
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

/// Mean luma / Cr PSNR against the truth over the frames that have two neighbours each way.
fn score(truth: &[YuvPlanes], got: &[YuvPlanes]) -> (f64, f64) {
    let (mut y, mut v, mut n) = (0.0, 0.0, 0.0);
    for (t, g) in truth.iter().zip(got).take(FRAMES - 2).skip(2) {
        y += psnr(&t.y, &g.y);
        v += psnr(&t.v, &g.v);
        n += 1.0;
    }
    (y / n, v / n)
}

/// `worn` with `t` applied to every frame that has two neighbours each way (the rest unchanged).
fn temporal(worn: &[YuvPlanes], t: Temporal) -> Vec<YuvPlanes> {
    (0..worn.len())
        .map(|i| {
            if i < 2 || i + 2 >= worn.len() {
                return worn.get(i).cloned().unwrap_or_else(|| YuvPlanes::filled(0, 0, [0.0; 3]));
            }
            let window: Vec<Option<&YuvPlanes>> = (i - 2..=i + 2).map(|k| worn.get(k)).collect();
            t.apply(&window, 2, true)
        })
        .collect()
}

fn report(label: &str, a: &Analysis) {
    eprintln!(
        "{label}: jitter {:.3}, softness {:?} (bleed {:.2}), dropouts {:.2}/frame, crawl {:?}, flicker {:.4}, noise {:.4} / {:.4}",
        a.jitter, a.chroma_softness, a.chroma_bleed, a.dropouts, a.dot_crawl, a.flicker, a.noise, a.noise_chroma
    );
}

#[test]
fn clean_pictures_need_no_temporal_repair() {
    let (truth, _) = capture(Vhs::CLEAN, 1);
    let a = analyze(&truth);
    report("clean", &a);
    assert!(a.suggestion().is_identity(), "{:?}", a.suggestion());
    assert!(a.temporal_suggestion().is_identity(), "{:?}", a.temporal_suggestion());
}

#[test]
fn line_jitter_is_measured_and_straightened() {
    let (truth, worn) = capture(Vhs { jitter: 1.0, ..Vhs::CLEAN }, 2);
    let a = analyze(&worn);
    report("jitter", &a);
    assert!(a.suggestion().line_jitter && !a.temporal_suggestion().dropouts, "{a:?}");
    let r = Repair { line_jitter: true, ..Repair::default() };
    let fixed: Vec<YuvPlanes> = worn.iter().map(|f| r.apply(f)).collect();
    let (before, _) = score(&truth, &worn);
    let (after, _) = score(&truth, &fixed);
    eprintln!("jitter: luma {before:.2} dB → {after:.2} dB");
    assert!(after > before + 1.0);
    // a clean picture is left (nearly) as it is
    let still = r.apply(&truth[3]);
    assert!(psnr(&still.y, &truth[3].y) > 45.0, "{}", psnr(&still.y, &truth[3].y));
}

#[test]
fn dropouts_are_found_and_filled() {
    let (truth, worn) = capture(Vhs { dropouts: 4, noise_y: 0.015, ..Vhs::CLEAN }, 3);
    let a = analyze(&worn);
    report("dropouts", &a);
    assert!(a.temporal_suggestion().dropouts && !a.temporal_suggestion().dot_crawl, "{a:?}");
    let fixed = temporal(&worn, Temporal { dropouts: true, ..Temporal::default() });
    let (before, _) = score(&truth, &worn);
    let (after, _) = score(&truth, &fixed);
    eprintln!("dropouts: luma {before:.2} dB → {after:.2} dB");
    assert!(after > before + 2.0);
    // nothing found in clean pictures (the still thin lines stay)
    let (_, n) = dropout::repair(Some(&truth[2]), &truth[3], Some(&truth[4]), 0.0);
    assert_eq!(n, 0);
}

#[test]
fn chroma_bleed_is_pulled_onto_the_edges() {
    let (truth, worn) = capture(Vhs { bleed_sigma: 2.5, ..Vhs::CLEAN }, 4);
    let a = analyze(&worn);
    report("bleed", &a);
    assert!((a.chroma_bleed - 2.5).abs() < 0.5, "{a:?}");
    let r = a.suggestion();
    assert!(r.chroma_bleed > 0.0);
    let fixed: Vec<YuvPlanes> = worn.iter().map(|f| r.apply(f)).collect();
    let (_, before) = score(&truth, &worn);
    let (_, after) = score(&truth, &fixed);
    eprintln!("bleed: Cr {before:.2} dB → {after:.2} dB");
    assert!(after > before + 1.5);
}

#[test]
fn dot_crawl_is_cancelled_in_still_parts() {
    let (truth, worn) = capture(Vhs { dot_crawl: 0.06, noise_y: 0.01, ..Vhs::CLEAN }, 5);
    let a = analyze(&worn);
    report("dot crawl", &a);
    assert!(a.temporal_suggestion().dot_crawl, "{a:?}");
    let fixed = temporal(&worn, Temporal { dot_crawl: true, ..Temporal::default() });
    let (before, _) = score(&truth, &worn);
    let (after, _) = score(&truth, &fixed);
    eprintln!("dot crawl: luma {before:.2} dB → {after:.2} dB");
    assert!(after > before + 1.0);
    // without dot crawl the same noise does not ask for it
    let (_, noisy) = capture(Vhs { noise_y: 0.01, ..Vhs::CLEAN }, 5);
    let b = analyze(&noisy);
    report("noise only", &b);
    assert!(!b.temporal_suggestion().dot_crawl, "{b:?}");
}

#[test]
fn flicker_is_evened_out() {
    let (truth, worn) = capture(Vhs { flicker: 0.05, ..Vhs::CLEAN }, 6);
    let a = analyze(&worn);
    report("flicker", &a);
    assert!(a.temporal_suggestion().flicker, "{a:?}");
    // flicker alone is not taken for dropouts or dot crawl
    assert!(!a.temporal_suggestion().dropouts && !a.temporal_suggestion().dot_crawl, "{a:?}");
    let fixed = temporal(&worn, Temporal { flicker: true, ..Temporal::default() });
    let (before, _) = score(&truth, &worn);
    let (after, _) = score(&truth, &fixed);
    eprintln!("flicker: luma {before:.2} dB → {after:.2} dB");
    assert!(after > before + 2.0);
}

#[test]
fn noise_is_reduced_without_ghosting() {
    let (truth, worn) = capture(Vhs { noise_y: 0.03, noise_c: 0.03, ..Vhs::CLEAN }, 7);
    let a = analyze(&worn);
    report("noise", &a);
    assert!((a.noise - 0.03).abs() < 0.008, "{a:?}");
    assert!(a.temporal_suggestion().denoise > 0.0);
    let fixed = temporal(&worn, Temporal { denoise: 1.0, ..Temporal::default() });
    let (by, bv) = score(&truth, &worn);
    let (ay, av) = score(&truth, &fixed);
    eprintln!("noise: luma {by:.2} → {ay:.2} dB, Cr {bv:.2} → {av:.2} dB");
    assert!(ay > by + 3.0 && av > bv + 3.0);
    // the moving disc and bars: better too, not smeared (crop of the lower right quarter)
    let crop = |p: &Plane| {
        let (x0, y0) = (W / 2, H / 2);
        let d: Vec<f32> = (y0..H).flat_map(|y| p.row(y).get(x0..W).unwrap_or(&[]).to_vec()).collect();
        Plane::from_vec(W - x0, H - y0, d).expect("crop")
    };
    let (mut b, mut f) = (0.0, 0.0);
    for i in 2..FRAMES - 2 {
        b += psnr(&crop(&worn[i].y), &crop(&truth[i].y));
        f += psnr(&crop(&fixed[i].y), &crop(&truth[i].y));
    }
    eprintln!("moving area: {:.2} → {:.2} dB", b / 8.0, f / 8.0);
    assert!(f > b + 1.5);
    // clean pictures stay (nearly) as they are
    let window: Vec<Option<&YuvPlanes>> = truth.iter().take(5).map(Some).collect();
    let still = Temporal { denoise: 1.0, ..Temporal::default() }.apply(&window, 2, true);
    assert!(psnr(&still.y, &truth[2].y) > 40.0, "{}", psnr(&still.y, &truth[2].y));
}

#[test]
fn the_whole_chain_improves_a_worn_tape() {
    let damage = Vhs { flicker: 0.02, ..Vhs::default() };
    let (truth, worn) = capture(damage, 8);
    let a = analyze(&worn);
    report("worn tape", &a);
    // (repeating the last clean line keeps the score about the rest of the picture)
    let r = Repair { fill: crate::vhs::Fill::Extend, ..a.suggestion() };
    let t = a.temporal_suggestion();
    eprintln!("suggested: {r:?} {t:?}");
    let spatial: Vec<YuvPlanes> = worn.iter().map(|f| r.apply(f)).collect();
    let fixed = temporal(&spatial, t);
    let (by, bv) = score(&truth, &worn);
    let (sy, sv) = score(&truth, &spatial);
    let (ay, av) = score(&truth, &fixed);
    eprintln!("worn tape: luma {by:.2} → {sy:.2} → {ay:.2} dB, Cr {bv:.2} → {sv:.2} → {av:.2} dB");
    assert!(ay > by + 2.0 && av > bv + 3.0);
}

#[test]
fn hostile_frames_do_not_panic() {
    let tiny = [YuvPlanes::filled(0, 0, [0.5; 3]), YuvPlanes::filled(1, 1, [0.5; 3]), YuvPlanes::filled(7, 3, [0.5; 3])];
    let odd = YuvPlanes { y: Plane::new(40, 30), u: Plane::new(0, 0), v: Plane::new(3, 1) };
    let nan = YuvPlanes::filled(64, 48, [f32::NAN, f32::INFINITY, -1e30]);
    let all = Temporal { dropouts: true, dot_crawl: true, flicker: true, denoise: 1e9 };
    let spatial = Repair { line_jitter: true, chroma_bleed: 3.0, ..Repair::default() };
    for f in tiny.iter().chain([&odd, &nan]) {
        let _ = spatial.apply(f);
        let window = [Some(f), Some(&tiny[2]), Some(f), None, Some(&nan)];
        let _ = all.apply(&window, 2, true);
        let _ = all.apply(&window, 9, false);
        let _ = Temporal { denoise: 2.0, ..Temporal::default() }.apply(&[Some(f), Some(f)], 0, false);
        let _ = tbc::estimate(&f.y, usize::MAX);
        let _ = denoise::estimate_noise(f, &nan, true);
        let _ = analyze(&[f.clone(), nan.clone(), f.clone()]);
    }
    assert!(Temporal { denoise: f32::NAN, ..Temporal::default() }.is_identity());
    assert_eq!(Temporal { denoise: f32::INFINITY, ..Temporal::default() }.sanitized().denoise, 0.0);
    assert_eq!(all.sanitized().denoise, crate::vhs::MAX_DENOISE);
}
