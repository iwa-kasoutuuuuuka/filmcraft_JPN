//! Motion-compensated temporal noise reduction.
//!
//! Tape noise is different in every field, the picture mostly is not. For every field of the
//! current frame, the same field of each neighbouring frame (up to two each way) is moved onto it
//! by block motion search ([`crate::motion`]), and each pixel becomes a weighted mean of itself
//! and the moved neighbours. A neighbour's weight falls as its local difference (3 × 3 mean of
//! absolute differences) exceeds what the noise alone would give, so where motion search fails
//! (things appearing, cuts, fast motion) the pixel keeps its own value instead of ghosting.
//!
//! Interlaced frames are processed field by field: the fields of one frame were captured at
//! different moments, so matching a field against the same field of the next frame compares
//! pictures one frame period apart, with no combing in the way. The noise level is measured from
//! the moved neighbours, so the strength needs no tuning per tape.

use rayon::prelude::*;

use crate::motion::{self, Vectors};
use crate::{Plane, YuvPlanes};

/// Block size and search reach (pixels of the field) of the motion search.
const BLOCK: usize = 8;
const REACH: usize = 12;

/// The lines of `p` of one parity (0 = even lines), as a plane of their own.
pub fn field(p: &Plane, parity: usize) -> Plane {
    let rows: Vec<usize> = (parity.min(1)..p.h).step_by(2).collect();
    let mut data = Vec::with_capacity(rows.len() * p.w);
    for &r in &rows {
        data.extend_from_slice(p.row(r));
    }
    Plane::from_vec(p.w, rows.len(), data).unwrap_or_else(|| Plane::new(0, 0))
}

/// Write `f` back into the lines of `p` of one parity.
pub fn put_field(p: &mut Plane, f: &Plane, parity: usize) {
    let w = p.w;
    if f.w != w {
        return;
    }
    for (i, r) in (parity.min(1)..p.h).step_by(2).enumerate() {
        let src = f.row(i);
        if let Some(dst) = p.data.get_mut(r * w..(r + 1) * w)
            && dst.len() == src.len()
        {
            dst.copy_from_slice(src);
        }
    }
}

fn split(f: &YuvPlanes, parity: usize) -> YuvPlanes {
    YuvPlanes { y: field(&f.y, parity), u: field(&f.u, parity), v: field(&f.v, parity) }
}

/// Noise standard deviation from the difference of a picture and a neighbour moved onto it: the
/// median absolute difference, scaled for a normal distribution of two independent noises.
pub fn sigma_from_difference(a: &Plane, b: &Plane) -> f32 {
    if !a.same_size(b) || a.data.is_empty() {
        return 0.0;
    }
    let mut d: Vec<f32> = a.data.iter().zip(&b.data).map(|(x, y)| (x - y).abs()).filter(|v| v.is_finite()).collect();
    if d.is_empty() {
        return 0.0;
    }
    let mid = d.len() / 2;
    let (_, m, _) = d.select_nth_unstable_by(mid, f32::total_cmp);
    let s = *m / (0.6745 * std::f32::consts::SQRT_2);
    if s.is_finite() { s } else { 0.0 }
}

/// 3 × 3 mean of |a − b|.
fn local_difference(a: &Plane, b: &Plane) -> Plane {
    let (w, h) = (a.w, a.h);
    let mut d = Plane::new(w, h);
    for (o, (x, y)) in d.data.iter_mut().zip(a.data.iter().zip(&b.data)) {
        *o = (x - y).abs();
    }
    let mut out = Plane::new(w, h);
    out.data.par_chunks_mut(w.max(1)).enumerate().for_each(|(y, row)| {
        for (x, o) in row.iter_mut().enumerate() {
            let mut s = 0.0;
            for dy in -1..=1isize {
                for dx in -1..=1isize {
                    s += d.at(x as isize + dx, y as isize + dy);
                }
            }
            *o = s / 9.0;
        }
    });
    out
}

/// The weight of a neighbour whose local difference is `d` for noise `sigma` and `strength`.
#[inline]
fn weight(d: f32, sigma: f32, tolerance: f32) -> f32 {
    let excess = (d - 1.13 * sigma).max(0.0) / (tolerance * sigma).max(1e-4);
    (-excess * excess).exp()
}

/// One field (or progressive frame) `cur` denoised with its neighbours (same parity, same size),
/// and the measured luma noise.
fn denoise_planes(cur: &YuvPlanes, nbrs: &[&YuvPlanes], strength: f32) -> (YuvPlanes, f32) {
    let (w, h) = (cur.y.w, cur.y.h);
    let nbrs: Vec<&YuvPlanes> = nbrs.iter().copied().filter(|n| n.y.same_size(&cur.y) && n.u.same_size(&cur.u) && n.v.same_size(&cur.v)).collect();
    if nbrs.is_empty() || w < BLOCK || h < BLOCK {
        return (cur.clone(), 0.0);
    }
    let (sx, sy) = (cur.u.w as f32 / w as f32, cur.u.h as f32 / h as f32);
    let moved: Vec<YuvPlanes> = nbrs
        .par_iter()
        .map(|n| {
            let v: Vectors = motion::search(&cur.y, &n.y, BLOCK, REACH);
            YuvPlanes { y: motion::compensate(&n.y, &v, 1.0, 1.0), u: motion::compensate(&n.u, &v, sx, sy), v: motion::compensate(&n.v, &v, sx, sy) }
        })
        .collect();
    // the noise: from the best-matching neighbour (the least affected by motion)
    let sig_y = moved.iter().map(|m| sigma_from_difference(&cur.y, &m.y)).fold(f32::INFINITY, f32::min);
    let sig_c = moved.iter().map(|m| 0.5 * (sigma_from_difference(&cur.u, &m.u) + sigma_from_difference(&cur.v, &m.v))).fold(f32::INFINITY, f32::min);
    let sig_y = if sig_y.is_finite() { sig_y.max(0.002) } else { 0.002 };
    let sig_c = if sig_c.is_finite() { sig_c.max(0.002) } else { 0.002 };
    let s = strength.clamp(0.1, 4.0);
    let wy: Vec<Plane> = moved
        .iter()
        .map(|m| {
            let d = local_difference(&cur.y, &m.y);
            Plane { w, h, data: d.data.iter().map(|&v| weight(v, sig_y, 0.6 * s)).collect() }
        })
        .collect();
    let mut out = cur.clone();
    // luma
    for (i, o) in out.y.data.iter_mut().enumerate() {
        let c = cur.y.data.get(i).copied().unwrap_or(0.0);
        let (mut acc, mut wsum) = (c, 1.0f32);
        for (m, wp) in moved.iter().zip(&wy) {
            let wk = wp.data.get(i).copied().unwrap_or(0.0);
            acc += wk * m.y.data.get(i).copied().unwrap_or(c);
            wsum += wk;
        }
        let v = acc / wsum;
        if v.is_finite() {
            *o = v;
        }
    }
    // chroma: the luma weight at the sample's luma position, times a chroma check
    let (cw, ch) = (cur.u.w, cur.u.h);
    let wc: Vec<Plane> = moved
        .iter()
        .zip(&wy)
        .map(|(m, wl)| {
            let du = local_difference(&cur.u, &m.u);
            let dv = local_difference(&cur.v, &m.v);
            let mut p = Plane::new(cw, ch);
            for (i, o) in p.data.iter_mut().enumerate() {
                let (x, y) = (i % cw.max(1), i / cw.max(1));
                let (lx, ly) = (((x as f32 / sx.max(1e-3)) as usize).min(w - 1), ((y as f32 / sy.max(1e-3)) as usize).min(h - 1));
                let l = wl.data.get(ly * w + lx).copied().unwrap_or(0.0);
                let d = 0.5 * (du.data.get(i).copied().unwrap_or(1.0) + dv.data.get(i).copied().unwrap_or(1.0));
                *o = l * weight(d, sig_c, 1.0 * s);
            }
            p
        })
        .collect();
    for (k, plane) in [(0usize, &cur.u), (1, &cur.v)] {
        let dst = if k == 0 { &mut out.u } else { &mut out.v };
        for (i, o) in dst.data.iter_mut().enumerate() {
            let c = plane.data.get(i).copied().unwrap_or(0.0);
            let (mut acc, mut wsum) = (c, 1.0f32);
            for (m, wp) in moved.iter().zip(&wc) {
                let mp = if k == 0 { &m.u } else { &m.v };
                let wk = wp.data.get(i).copied().unwrap_or(0.0);
                acc += wk * mp.data.get(i).copied().unwrap_or(c);
                wsum += wk;
            }
            let v = acc / wsum;
            if v.is_finite() {
                *o = v;
            }
        }
    }
    (out, sig_y)
}

/// `frames[centre]` denoised with the other frames of the window (frames of another size are
/// skipped). `interlaced`: process each field on its own. `strength`: 1 = standard (0 = off,
/// up to 4). Also returns the measured luma noise.
pub fn temporal(frames: &[&YuvPlanes], centre: usize, interlaced: bool, strength: f32) -> (YuvPlanes, f32) {
    let Some(cur) = frames.get(centre) else { return (YuvPlanes::filled(0, 0, [0.0; 3]), 0.0) };
    if strength.is_nan() || strength <= 0.0 || frames.len() < 2 {
        return ((*cur).clone(), 0.0);
    }
    let nbrs: Vec<&YuvPlanes> = frames.iter().enumerate().filter(|(i, _)| *i != centre).map(|(_, f)| *f).collect();
    if !interlaced {
        return denoise_planes(cur, &nbrs, strength);
    }
    let mut out = (*cur).clone();
    let mut sig = 0.0f32;
    for parity in 0..2 {
        let cf = split(cur, parity);
        let nf: Vec<YuvPlanes> = nbrs.iter().map(|n| split(n, parity)).collect();
        let nrefs: Vec<&YuvPlanes> = nf.iter().collect();
        let (d, n) = denoise_planes(&cf, &nrefs, strength);
        put_field(&mut out.y, &d.y, parity);
        put_field(&mut out.u, &d.u, parity);
        put_field(&mut out.v, &d.v, parity);
        sig += 0.5 * n;
    }
    (out, sig)
}

/// The luma and chroma noise of a capture from two consecutive frames (same field against same
/// field, motion compensated): (luma, chroma).
pub fn estimate_noise(a: &YuvPlanes, b: &YuvPlanes, interlaced: bool) -> (f32, f32) {
    if !a.y.same_size(&b.y) || !a.u.same_size(&b.u) || a.y.w < BLOCK || a.y.h < 2 * BLOCK {
        return (0.0, 0.0);
    }
    let parts: Vec<(YuvPlanes, YuvPlanes)> = if interlaced { (0..2).map(|p| (split(a, p), split(b, p))).collect() } else { vec![(a.clone(), b.clone())] };
    let (mut sy, mut sc) = (0.0f32, 0.0f32);
    for (x, y) in &parts {
        let v = motion::search(&x.y, &y.y, BLOCK, REACH);
        let (sx, ssy) = (x.u.w as f32 / x.y.w.max(1) as f32, x.u.h as f32 / x.y.h.max(1) as f32);
        sy += sigma_from_difference(&x.y, &motion::compensate(&y.y, &v, 1.0, 1.0));
        sc += 0.5 * (sigma_from_difference(&x.u, &motion::compensate(&y.u, &v, sx, ssy)) + sigma_from_difference(&x.v, &motion::compensate(&y.v, &v, sx, ssy)));
    }
    let n = parts.len().max(1) as f32;
    (sy / n, sc / n)
}
