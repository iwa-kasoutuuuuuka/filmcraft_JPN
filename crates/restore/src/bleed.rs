//! Chroma bleed: VHS records colour with a fraction of the luma's bandwidth, so colour smears
//! sideways past the edges it belongs to.
//!
//! The smear is close to a horizontal Gaussian blur of the chroma. [`sharpen`] undoes it for a
//! known width:
//!
//! 1. **Deconvolution** (Landweber iteration): repeatedly add back the difference between the
//!    captured chroma and the current estimate blurred by the same width.
//! 2. **Range limit**: after every step each sample is kept within the range of the captured
//!    chroma around it (as far as the blur reaches), so edges get steep without ringing past the
//!    colours on either side.
//! 3. **Luma guidance**: a small guided filter with the luma (brought to the chroma's size) as the
//!    guide keeps the result tied to the luma's edges and holds back noise; its window spans the
//!    same field's lines only.
//!
//! [`softness`] measures how sharp chroma edges are at sharp luma edges and [`width`] turns that
//! into the blur's width, for the analysis.

use rayon::prelude::*;

use crate::degrade::blur_h;
use crate::{Plane, YuvPlanes};

/// Regulariser of the guided filter (code values²).
const EPS: f32 = 1e-4;
/// Deconvolution steps.
const STEPS: usize = 8;
/// The widest blur undone (luma pixels).
pub const MAX_WIDTH: f32 = 12.0;

/// The luma brought to `cw` × `ch` (the mean of the luma samples each chroma sample covers).
pub fn luma_at_chroma(y: &Plane, cw: usize, ch: usize) -> Plane {
    if y.w == cw && y.h == ch {
        return y.clone();
    }
    let mut out = Plane::new(cw, ch);
    if y.is_empty() || cw == 0 || ch == 0 {
        return out;
    }
    for cy in 0..ch {
        let (ya, yb) = (cy * y.h / ch, ((cy + 1) * y.h / ch).max(cy * y.h / ch + 1).min(y.h));
        for cx in 0..cw {
            let (xa, xb) = (cx * y.w / cw, ((cx + 1) * y.w / cw).max(cx * y.w / cw + 1).min(y.w));
            let mut s = 0.0;
            let mut n = 0.0;
            for yy in ya..yb {
                for xx in xa..xb {
                    s += y.data.get(yy * y.w + xx).copied().unwrap_or(0.0);
                    n += 1.0;
                }
            }
            if let Some(o) = out.data.get_mut(cy * cw + cx) {
                *o = if n > 0.0 { s / n } else { 0.0 };
            }
        }
    }
    out
}

/// Box mean over `rx` samples each side horizontally and the rows `±vstep` (and the row itself).
fn box_mean(p: &Plane, rx: usize, vstep: usize) -> Plane {
    let (w, h) = (p.w, p.h);
    let mut horiz = p.clone();
    if p.is_empty() {
        return horiz;
    }
    horiz.data.par_chunks_mut(w).enumerate().for_each(|(y, row)| {
        let src = p.row(y);
        let at = |x: isize| src.get(x.clamp(0, w as isize - 1) as usize).copied().unwrap_or(0.0);
        let r = rx as isize;
        let n = (2 * r + 1) as f32;
        for (x, o) in row.iter_mut().enumerate() {
            let xi = x as isize;
            *o = (-r..=r).map(|k| at(xi + k)).sum::<f32>() / n;
        }
    });
    let mut out = horiz.clone();
    out.data.par_chunks_mut(w).enumerate().for_each(|(y, row)| {
        let yi = y as isize;
        let v = vstep as isize;
        let (a, b, c) = (horiz.row((yi - v).clamp(0, h as isize - 1) as usize), horiz.row(y), horiz.row((yi + v).clamp(0, h as isize - 1) as usize));
        for (x, o) in row.iter_mut().enumerate() {
            let g = |r: &[f32]| r.get(x).copied().unwrap_or(0.0);
            *o = (g(a) + g(b) + g(c)) / 3.0;
        }
    });
    out
}

/// One chroma plane passed through a guided filter with `guide` (same size).
fn guided(p: &Plane, guide: &Plane, rx: usize, vstep: usize) -> Plane {
    if !p.same_size(guide) || p.is_empty() {
        return p.clone();
    }
    let mul = |a: &Plane, b: &Plane| Plane { w: a.w, h: a.h, data: a.data.iter().zip(&b.data).map(|(x, y)| x * y).collect() };
    let mi = box_mean(guide, rx, vstep);
    let mp = box_mean(p, rx, vstep);
    let mii = box_mean(&mul(guide, guide), rx, vstep);
    let mip = box_mean(&mul(guide, p), rx, vstep);
    let mut a = Plane::new(p.w, p.h);
    let mut b = Plane::new(p.w, p.h);
    for i in 0..p.data.len() {
        let g = |q: &Plane| q.data.get(i).copied().unwrap_or(0.0);
        let var = (g(&mii) - g(&mi) * g(&mi)).max(0.0);
        let cov = g(&mip) - g(&mi) * g(&mp);
        let ai = cov / (var + EPS);
        let ai = if ai.is_finite() { ai.clamp(-4.0, 4.0) } else { 0.0 };
        if let (Some(av), Some(bv)) = (a.data.get_mut(i), b.data.get_mut(i)) {
            *av = ai;
            *bv = g(&mp) - ai * g(&mi);
        }
    }
    let ma = box_mean(&a, rx, vstep);
    let mb = box_mean(&b, rx, vstep);
    let mut out = p.clone();
    for (i, o) in out.data.iter_mut().enumerate() {
        let g = |q: &Plane| q.data.get(i).copied().unwrap_or(0.0);
        let v = g(&ma) * g(guide) + g(&mb);
        if v.is_finite() {
            *o = v;
        }
    }
    out
}

/// The running minimum and maximum of each row over `r` samples each side.
fn local_range(p: &Plane, r: usize) -> (Plane, Plane) {
    let (mut lo, mut hi) = (p.clone(), p.clone());
    let w = p.w;
    if w == 0 {
        return (lo, hi);
    }
    lo.data.par_chunks_mut(w).zip(hi.data.par_chunks_mut(w)).enumerate().for_each(|(y, (l, h))| {
        let src = p.row(y);
        for x in 0..w {
            let (a, b) = (x.saturating_sub(r), (x + r + 1).min(w));
            let s = src.get(a..b).unwrap_or(&[]);
            let (mn, mx) = s.iter().fold((f32::INFINITY, f32::NEG_INFINITY), |(m, n), &v| (m.min(v), n.max(v)));
            if let (Some(lv), Some(hv)) = (l.get_mut(x), h.get_mut(x))
                && mn.is_finite()
                && mx.is_finite()
            {
                *lv = mn;
                *hv = mx;
            }
        }
    });
    (lo, hi)
}

/// One chroma plane deblurred for a horizontal Gaussian of `sigma` samples.
fn deblur(p: &Plane, guide: &Plane, sigma: f32, vstep: usize) -> Plane {
    let reach = ((2.0 * sigma).ceil() as usize).clamp(1, 32);
    let (lo, hi) = local_range(p, reach);
    let mut est = p.clone();
    for _ in 0..STEPS {
        let blurred = blur_h(&est, sigma);
        for (i, e) in est.data.iter_mut().enumerate() {
            let g = |q: &Plane| q.data.get(i).copied().unwrap_or(0.0);
            let v = (*e + g(p) - g(&blurred)).clamp(g(&lo), g(&hi));
            if v.is_finite() {
                *e = v;
            }
        }
        est = guided(&est, guide, 1, vstep);
    }
    est
}

/// `f` with its chroma deblurred for a horizontal smear of `width` luma pixels (Gaussian σ); 0 or
/// less (or not a number) leaves it.
pub fn sharpen(f: &YuvPlanes, width: f32) -> YuvPlanes {
    let mut out = f.clone();
    let (w, h) = (f.y.w, f.y.h);
    if !width.is_finite() || width <= 0.0 || f.u.is_empty() || w == 0 || h == 0 || !f.u.same_size(&f.v) {
        return out;
    }
    let (cw, ch) = (f.u.w, f.u.h);
    let sigma = width.min(MAX_WIDTH) * cw as f32 / w as f32;
    if sigma < 0.3 {
        return out;
    }
    let guide = luma_at_chroma(&f.y, cw, ch);
    // the same field's rows: two apart when the chroma has every line
    let vstep = if ch == h { 2 } else { 1 };
    out.u = deblur(&f.u, &guide, sigma, vstep);
    out.v = deblur(&f.v, &guide, sigma, vstep);
    out
}

/// How sharp chroma edges are where the luma has a sharp edge: the share of the colour change over
/// six chroma samples that happens over the middle two (1 = a step, about 0.4 for a Gaussian smear
/// of 2.5 samples). Colour changes under `min_change` (say four times the chroma noise) are not
/// counted. None without enough such edges.
pub fn softness(frames: &[&YuvPlanes], min_change: f32) -> Option<f32> {
    let min_change = if min_change.is_finite() { min_change.max(0.03) } else { 0.03 };
    let (mut sum, mut n) = (0.0f64, 0usize);
    for f in frames {
        let (cw, ch) = (f.u.w, f.u.h);
        if cw < 16 || ch == 0 || !f.u.same_size(&f.v) {
            continue;
        }
        let guide = luma_at_chroma(&f.y, cw, ch);
        for y in 0..ch {
            let (g, u, v) = (guide.row(y), f.u.row(y), f.v.row(y));
            let at = |r: &[f32], k: usize| r.get(k).copied().unwrap_or(0.0);
            for x in 3..cw.saturating_sub(3) {
                let narrow = |r: &[f32], k: usize| (at(r, k + 1) - at(r, k - 1)).abs();
                let wide = |r: &[f32]| (at(r, x + 3) - at(r, x - 3)).abs();
                // a sharp luma edge centred here
                let (gn, gw) = (narrow(g, x), wide(g));
                if gw < 0.06 || gn < 0.6 * gw || gn < narrow(g, x - 1) || gn < narrow(g, x + 1) {
                    continue;
                }
                // with a colour change across it
                let cw6 = wide(u) + wide(v);
                if cw6 < min_change {
                    continue;
                }
                let cn = narrow(u, x) + narrow(v, x);
                sum += (cn / cw6).min(1.0) as f64;
                n += 1;
            }
        }
    }
    if n < 200 {
        return None;
    }
    let v = (sum / n as f64) as f32;
    v.is_finite().then_some(v)
}

/// The Gaussian width (in chroma samples) whose step response gives [`softness`] `s`:
/// `erf(1/(σ√2)) / erf(3/(σ√2)) = s`. 0 for a sharp edge (s ≥ 0.95).
pub fn width(s: f32) -> f32 {
    if !s.is_finite() || s >= 0.95 {
        return 0.0;
    }
    let ratio = |sigma: f64| erf(1.0 / (sigma * std::f64::consts::SQRT_2)) / erf(3.0 / (sigma * std::f64::consts::SQRT_2)).max(1e-9);
    let (mut lo, mut hi) = (0.2f64, 24.0f64);
    let target = (s.max(0.05)) as f64;
    // the ratio falls as σ grows
    for _ in 0..50 {
        let mid = 0.5 * (lo + hi);
        if ratio(mid) > target {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    (0.5 * (lo + hi)) as f32
}

/// The error function (Abramowitz & Stegun 7.1.26, error below 1.5e-7).
fn erf(x: f64) -> f64 {
    let sign = if x < 0.0 { -1.0 } else { 1.0 };
    let x = x.abs();
    let t = 1.0 / (1.0 + 0.327_591_1 * x);
    let y = 1.0 - (((((1.061_405_429 * t - 1.453_152_027) * t) + 1.421_413_741) * t - 0.284_496_736) * t + 0.254_829_592) * t * (-x * x).exp();
    sign * y
}
