//! Repairs that compare a frame with its neighbours in time: dot crawl / rainbows and flicker.
//!
//! - **Dot crawl and rainbows**: the leftover colour subcarrier of a composite signal draws a
//!   fine pattern on colour edges (and false colour on fine luma detail) whose phase flips every
//!   frame. In a still part of the picture the frames before and after carry the same pattern
//!   with the opposite sign to the current one, so `(prev + 2·cur + next) / 4` cancels it. Still
//!   parts are where the frames before and after (which share the pattern's phase) agree; moving
//!   parts are left as they are.
//! - **Flicker**: the brightness of a worn tape pumps from frame to frame. Each frame's luma above
//!   black is scaled so its mean matches the mean of the frames around it; neighbours much darker
//!   or brighter (a cut, a flash) are left out of the target.

use rayon::prelude::*;

use crate::vhs::BLACK;
use crate::{Plane, YuvPlanes};

/// `[1 2 1]²`-blurred sample at (x, y) (cancels a one-pixel checker).
fn blur(p: &Plane, x: usize, y: usize) -> f32 {
    let (xi, yi) = (x as isize, y as isize);
    let row = |dy: isize| p.at(xi - 1, yi + dy) + 2.0 * p.at(xi, yi + dy) + p.at(xi + 1, yi + dy);
    (row(-1) + 2.0 * row(0) + row(1)) / 16.0
}

/// How still each luma sample is (1 = still, 0 = moving), from the frames before and after;
/// `sigma` is the luma noise.
fn stillness(prev: &Plane, next: &Plane, sigma: f32) -> Plane {
    let (w, h) = (prev.w, prev.h);
    let t = (3.0 * sigma).max(0.02);
    let mut out = Plane::new(w, h);
    out.data.par_chunks_mut(w.max(1)).enumerate().for_each(|(y, row)| {
        for (x, o) in row.iter_mut().enumerate() {
            let d = (blur(prev, x, y) - blur(next, x, y)).abs();
            *o = (1.0 - d / t).clamp(0.0, 1.0);
        }
    });
    out
}

/// `cur` with dot crawl and rainbows cancelled where the picture is still. `sigma`: luma noise.
pub fn dot_crawl(prev: &YuvPlanes, cur: &YuvPlanes, next: &YuvPlanes, sigma: f32) -> YuvPlanes {
    let same = |a: &YuvPlanes| a.y.same_size(&cur.y) && a.u.same_size(&cur.u) && a.v.same_size(&cur.v);
    if !same(prev) || !same(next) || cur.y.is_empty() {
        return cur.clone();
    }
    let k = stillness(&prev.y, &next.y, sigma);
    let (w, h) = (cur.y.w, cur.y.h);
    let mix = |p: &Plane, c: &Plane, n: &Plane| -> Plane {
        let mut out = c.clone();
        let (pw, ph) = (c.w, c.h);
        for (i, o) in out.data.iter_mut().enumerate() {
            let (x, y) = (i % pw.max(1), i / pw.max(1));
            // the stillness of the luma sample this one sits on
            let ki = k.data.get((y * h / ph.max(1)) * w + x * w / pw.max(1)).copied().unwrap_or(0.0);
            let g = |q: &Plane| q.data.get(i).copied().unwrap_or(0.0);
            let avg = 0.25 * (g(p) + 2.0 * g(c) + g(n));
            *o = g(c) + ki * (avg - g(c));
        }
        out
    };
    YuvPlanes { y: mix(&prev.y, &cur.y, &next.y), u: mix(&prev.u, &cur.u, &next.u), v: mix(&prev.v, &cur.v, &next.v) }
}

/// A frame's mean luma (None for an empty frame).
pub fn mean_luma(f: &YuvPlanes) -> Option<f32> {
    if f.y.data.is_empty() {
        return None;
    }
    let s: f64 = f.y.data.iter().map(|&v| v as f64).filter(|v| v.is_finite()).sum();
    let m = (s / f.y.data.len() as f64) as f32;
    m.is_finite().then_some(m)
}

/// The luma gain that brings the frame of mean `means[centre]` to the mean of the frames around
/// it (those within 0.1 of it; at least two needed), clamped to 0.8–1.25. 1 when there is
/// nothing to match.
pub fn flicker_gain(means: &[Option<f32>], centre: usize) -> f32 {
    let Some(Some(mc)) = means.get(centre).copied() else { return 1.0 };
    let near: Vec<f32> = means.iter().flatten().copied().filter(|m| (m - mc).abs() < 0.1).collect();
    if near.len() < 3 || mc - BLACK < 0.02 {
        return 1.0;
    }
    let target = near.iter().sum::<f32>() / near.len() as f32;
    let g = (target - BLACK) / (mc - BLACK);
    if g.is_finite() { g.clamp(0.8, 1.25) } else { 1.0 }
}

/// `n`'s luma brought to `cur`'s mean brightness (luma above black scaled; unchanged when the
/// means are far apart, a cut or a flash, or the gain would leave 0.8–1.25).
pub fn matched(n: &Plane, cur: &Plane) -> Plane {
    let mean = |p: &Plane| -> Option<f32> {
        if p.data.is_empty() {
            return None;
        }
        let m = (p.data.iter().map(|&v| v as f64).filter(|v| v.is_finite()).sum::<f64>() / p.data.len() as f64) as f32;
        m.is_finite().then_some(m)
    };
    let (Some(mn), Some(mc)) = (mean(n), mean(cur)) else { return n.clone() };
    let g = (mc - BLACK) / (mn - BLACK);
    if !g.is_finite() || (mn - mc).abs() >= 0.1 || !(0.8..=1.25).contains(&g) || g == 1.0 {
        return n.clone();
    }
    Plane { w: n.w, h: n.h, data: n.data.iter().map(|&v| BLACK + (v - BLACK) * g).collect() }
}

/// Luma above black scaled by `gain`.
pub fn apply_gain(f: &mut YuvPlanes, gain: f32) {
    if gain == 1.0 || !gain.is_finite() {
        return;
    }
    for v in &mut f.y.data {
        *v = BLACK + (*v - BLACK) * gain;
    }
}

/// Evidence of a two-frame pattern (dot crawl) in still parts near colour edges: sums of
/// `(cur − (prev + next)/2)²` and `((prev − next)/2)²` and the number of samples. Plain noise
/// gives a first sum of three times the second; [`crawl_amplitude`] turns the excess into the
/// pattern's size.
pub fn crawl_stats(prev: &YuvPlanes, cur: &YuvPlanes, next: &YuvPlanes, sigma: f32) -> (f64, f64, usize) {
    let none = (0.0, 0.0, 0);
    let same = |a: &YuvPlanes| a.y.same_size(&cur.y) && a.u.same_size(&cur.u) && a.v.same_size(&cur.v);
    if !same(prev) || !same(next) || cur.y.w < 8 || cur.y.h < 8 || cur.u.is_empty() {
        return none;
    }
    let (w, h, cw, ch) = (cur.y.w, cur.y.h, cur.u.w, cur.u.h);
    let t = (1.5 * sigma).max(0.006);
    // brightness flicker is not a pattern; single-frame outliers (dropouts) are left out
    let (py, ny) = (matched(&prev.y, &cur.y), matched(&next.y, &cur.y));
    let outlier = (8.0 * sigma).max(0.1);
    let (mut a, mut b, mut n) = (0.0f64, 0.0f64, 0usize);
    for y in 1..h - 1 {
        for x in 1..w - 1 {
            // near a colour edge (where the pattern sits)
            let (cx, cy) = ((x * cw / w) as isize, (y * ch / h) as isize);
            let ce = (cur.u.at(cx + 1, cy) - cur.u.at(cx - 1, cy)).abs() + (cur.v.at(cx + 1, cy) - cur.v.at(cx - 1, cy)).abs();
            if ce < 0.05 || (blur(&py, x, y) - blur(&ny, x, y)).abs() > t {
                continue;
            }
            let g = |p: &Plane| p.data.get(y * w + x).copied().unwrap_or(0.0);
            let d1 = g(&cur.y) - 0.5 * (g(&py) + g(&ny));
            let d2 = 0.5 * (g(&py) - g(&ny));
            if d1.abs() > outlier {
                continue;
            }
            a += (d1 * d1) as f64;
            b += (d2 * d2) as f64;
            n += 1;
        }
    }
    (a, b, n)
}

/// The dot-crawl amplitude (code values) from summed [`crawl_stats`]; None with too few samples.
pub fn crawl_amplitude(a: f64, b: f64, n: usize) -> Option<f32> {
    if n < 2000 {
        return None;
    }
    let excess = (a - 3.0 * b) / n as f64;
    let amp = (excess.max(0.0).sqrt() / 2.0) as f32;
    amp.is_finite().then_some(amp)
}
