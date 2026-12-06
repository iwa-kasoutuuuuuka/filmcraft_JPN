//! Synthetic test scenes with a known progressive ground truth.
//!
//! [`scene`] is analytic: it can be sampled at any time, so an "interlaced capture" can be made
//! from field-rate pictures and every restored picture compared with the exact original. It mixes
//! what deinterlacers find hard: a moving disc and moving slanted bars (motion), fine horizontal
//! lines in a still area (vertical detail that must survive), a colour gradient and coloured
//! patches (chroma), and a still diagonal edge (stair-stepping).

use crate::YuvPlanes;

/// The scene at time `t` (in field periods) as 4:4:4 Y'CbCr code values in 0..1.
pub fn scene(w: usize, h: usize, t: f32) -> YuvPlanes {
    let mut out = YuvPlanes::filled(w, h, [0.0, 0.5, 0.5]);
    if w == 0 || h == 0 {
        return out;
    }
    let (wf, hf) = (w as f32, h as f32);
    // disc: moves right and down, wrapping
    let (cx, cy) = ((0.2 * wf + 3.0 * t).rem_euclid(wf), (0.35 * hf + 1.0 * t).rem_euclid(hf));
    let r = 0.12 * hf.min(wf);
    for y in 0..h {
        for x in 0..w {
            let (xf, yf) = (x as f32 + 0.5, y as f32 + 0.5);
            // background: horizontal luma ramp, vertical chroma ramp
            let mut l = 0.25 + 0.4 * xf / wf;
            let mut u = 0.35 + 0.3 * yf / hf;
            let mut v = 0.6 - 0.2 * xf / wf;
            // fine horizontal lines, still, in the upper-right quarter
            if xf > 0.6 * wf && yf < 0.3 * hf {
                l = if y % 4 < 2 { 0.8 } else { 0.3 };
            }
            // still diagonal edge, lower-left
            if yf > 0.65 * hf && xf < 0.45 * wf {
                let d = (xf - (yf - 0.65 * hf) * 1.7) / 1.2;
                let k = smooth(d);
                l = l * (1.0 - k) + 0.9 * k;
            }
            // moving slanted bars, lower-right
            if yf > 0.55 * hf && xf > 0.55 * wf {
                let s = ((xf + 0.5 * yf - 2.0 * t) / 9.0).rem_euclid(2.0);
                let k = smooth((s - 1.0).abs() * 6.0 - 3.0);
                l = l * k + 0.1 * (1.0 - k);
                v = v * k + 0.3 * (1.0 - k);
            }
            // moving disc, red
            let dd = ((xf - cx).powi(2) + (yf - cy).powi(2)).sqrt();
            let k = smooth((r - dd) / 1.0);
            l = l * (1.0 - k) + 0.55 * k;
            u = u * (1.0 - k) + 0.35 * k;
            v = v * (1.0 - k) + 0.85 * k;
            let i = y * w + x;
            if let (Some(py), Some(pu), Some(pv)) = (out.y.data.get_mut(i), out.u.data.get_mut(i), out.v.data.get_mut(i)) {
                *py = l;
                *pu = u;
                *pv = v;
            }
        }
    }
    out
}

/// Field-rate pictures of [`scene`]: `n` pictures at t = 0, 1, 2, … field periods.
pub fn fields(w: usize, h: usize, n: usize) -> Vec<YuvPlanes> {
    (0..n.min(10_000)).map(|i| scene(w, h, i as f32)).collect()
}

/// 0 → 1 across d = −0.5 … 0.5 (an anti-aliased edge).
fn smooth(d: f32) -> f32 {
    (d + 0.5).clamp(0.0, 1.0)
}
