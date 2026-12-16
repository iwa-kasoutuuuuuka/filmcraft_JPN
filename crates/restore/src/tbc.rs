//! Line jitter (a software time-base corrector): every line of a VHS picture can start a little
//! early or late, so vertical edges wobble sideways from line to line.
//!
//! [`estimate`] measures, for every line, how far its content sits to the side of the lines of the
//! same field around it (two and four lines up and down, so a moving picture's other field does
//! not mislead it): an integer search followed by one Lucas–Kanade step gives the offset to a
//! fraction of a pixel. A slanted edge does not count, because the lines above and below lean
//! equally both ways. Two passes: the second measures against lines already straightened by the
//! first. Lines without texture, or that match nothing (dropouts), are left alone.
//!
//! [`correct`] moves every line back by its offset (Catmull–Rom resampling, so the picture is not
//! softened); the chroma rows follow the luma lines they cover.
//!
//! Only the quick part of the wobble can be told from the picture: a slow drift over many lines
//! looks the same as a leaning picture and is left.

use rayon::prelude::*;

use crate::{Plane, YuvPlanes};

/// The largest offset searched and corrected, in pixels.
pub const MAX_OFFSET: f32 = 6.0;
/// Integer search reach (pixels).
const SEARCH: isize = 4;

/// Per-line offsets of `y` in pixels (positive = the line's content lies to the right). The
/// bottom `skip_bottom` lines (head-switching noise) are neither measured nor used as a reference.
pub fn estimate(y: &Plane, skip_bottom: usize) -> Vec<f32> {
    let h = y.h;
    let mut offsets = vec![0.0f32; h];
    if y.w < 32 || h < 10 {
        return offsets;
    }
    let usable = h.saturating_sub(skip_bottom);
    let mut work = y.clone();
    for _ in 0..2 {
        let step: Vec<f32> = (0..h).into_par_iter().map(|r| if r < usable { line_offset(&work, r, usable) } else { 0.0 }).collect();
        // jitter wanders smoothly from line to line within a field: a light smoothing of the
        // estimates along the field cuts their noise
        let smoothed: Vec<f32> = (0..h)
            .map(|r| {
                let at = |d: isize| -> Option<f32> {
                    let i = r as isize + d;
                    (i >= 0 && (i as usize) < usable).then(|| step.get(i as usize).copied().unwrap_or(0.0))
                };
                match (at(-2), at(0), at(2)) {
                    (Some(a), Some(b), Some(c)) => 0.25 * a + 0.5 * b + 0.25 * c,
                    (_, Some(b), _) => b,
                    _ => 0.0,
                }
            })
            .collect();
        for (o, s) in offsets.iter_mut().zip(&smoothed) {
            *o = (*o + s).clamp(-MAX_OFFSET, MAX_OFFSET);
        }
        work = shift_rows(y, &offsets);
    }
    offsets
}

/// The offset of line `r` against the same-field lines around it (within the first `usable`
/// lines); 0 when the line has too little texture or matches badly.
fn line_offset(p: &Plane, r: usize, usable: usize) -> f32 {
    let w = p.w;
    // reference: the same field's lines 2 and 4 away, weighted 2:1, always in pairs above and
    // below (one-sided, a leaning edge would read as an offset)
    let mut refl = vec![0.0f32; w];
    let mut wsum = 0.0f32;
    for (d, wt) in [(2usize, 2.0f32), (4, 1.0)] {
        let (Some(up), true) = (r.checked_sub(d), r + d < usable) else { continue };
        let (a, b) = (p.row(up), p.row(r + d));
        if a.len() != w || b.len() != w {
            continue;
        }
        for ((o, x), y) in refl.iter_mut().zip(a).zip(b) {
            *o += wt * (x + y);
        }
        wsum += 2.0 * wt;
    }
    if wsum < 4.0 {
        return 0.0;
    }
    for a in refl.iter_mut() {
        *a /= wsum;
    }
    let line = p.row(r);
    if line.len() != w {
        return 0.0;
    }
    // every segment of the line votes; content (a curved edge, something moving) moves one
    // segment, jitter moves the whole line
    let seg = (w / SEGMENTS).max(24);
    let margin = (SEARCH + 2) as usize;
    let mut votes: Vec<(f32, f64)> = Vec::new();
    let mut x0 = margin;
    while x0 + seg / 2 < w - margin {
        let x1 = (x0 + seg).min(w - margin);
        if let Some(v) = segment_offset(line, &refl, x0, x1) {
            votes.push(v);
        }
        x0 = x1;
    }
    if votes.len() < 3 {
        return 0.0;
    }
    // weighted median, accepted when most of the texture agrees with it
    votes.sort_by(|a, b| a.0.total_cmp(&b.0));
    let total: f64 = votes.iter().map(|v| v.1).sum();
    let mut acc = 0.0;
    let mut med = 0.0f32;
    for v in &votes {
        acc += v.1;
        if acc >= 0.5 * total {
            med = v.0;
            break;
        }
    }
    let agree: f64 = votes.iter().filter(|v| (v.0 - med).abs() <= 0.35).map(|v| v.1).sum();
    let agreeing = votes.iter().filter(|v| (v.0 - med).abs() <= 0.35).count();
    if agree < 0.6 * total || agreeing < 3 {
        return 0.0;
    }
    let m: f64 = votes.iter().filter(|v| (v.0 - med).abs() <= 0.35).map(|v| v.0 as f64 * v.1).sum::<f64>() / agree.max(1e-12);
    if m.is_finite() { m as f32 } else { 0.0 }
}

/// Segments a line is split into for voting.
const SEGMENTS: usize = 8;

/// The offset of `line[x0..x1]` against `refl` and its texture (sum of squared gradients); None
/// when too flat, at the end of the search, or matching badly.
fn segment_offset(line: &[f32], refl: &[f32], x0: usize, x1: usize) -> Option<(f32, f64)> {
    let w = line.len();
    let at = |v: &[f32], x: isize| v.get(x.clamp(0, w as isize - 1) as usize).copied().unwrap_or(0.0);
    let lv = |x: usize| line.get(x).copied().unwrap_or(0.0);
    // integer search: L(x) ≈ R(x − s)
    let ssd = |s: isize| -> f64 { (x0..x1).map(|x| ((lv(x) - at(refl, x as isize - s)) as f64).powi(2)).sum() };
    let costs: Vec<f64> = (-SEARCH..=SEARCH).map(ssd).collect();
    let (bi, &best) = costs.iter().enumerate().min_by(|a, b| a.1.total_cmp(b.1))?;
    let s0 = bi as isize - SEARCH;
    if s0.abs() == SEARCH {
        return None;
    }
    // one Lucas–Kanade step from s0: o − s0 = Σ (R − L) R' / Σ R'²
    let (mut num, mut den) = (0.0f64, 0.0f64);
    for x in x0..x1 {
        let xi = x as isize - s0;
        let g = 0.5 * (at(refl, xi + 1) - at(refl, xi - 1));
        num += ((at(refl, xi) - lv(x)) * g) as f64;
        den += (g * g) as f64;
    }
    let n = (x1 - x0).max(1) as f64;
    // too flat to tell; or a bad match (a dropout, motion): the residual must be small
    if den / n < 1e-4 || best / n > 0.5 * den / n + 2e-3 {
        return None;
    }
    let o = s0 as f64 + (num / den).clamp(-1.0, 1.0);
    o.is_finite().then_some((o as f32, den))
}

/// `p` with row `r` moved left by `offsets[r]` (Catmull–Rom); missing offsets are 0.
pub fn shift_rows(p: &Plane, offsets: &[f32]) -> Plane {
    let mut out = p.clone();
    let w = p.w;
    if w == 0 {
        return out;
    }
    out.data.par_chunks_mut(w).enumerate().for_each(|(r, row)| {
        let d = offsets.get(r).copied().unwrap_or(0.0);
        if d == 0.0 || !d.is_finite() {
            return;
        }
        let src = p.row(r);
        if src.len() != w {
            return;
        }
        for (x, o) in row.iter_mut().enumerate() {
            *o = cubic(src, x as f32 + d);
        }
    });
    out
}

/// Catmull–Rom sample of a row at a fractional position (edges clamped).
fn cubic(row: &[f32], x: f32) -> f32 {
    let n = row.len() as isize;
    if n == 0 {
        return 0.0;
    }
    let x0 = x.floor();
    let t = x - x0;
    let i = x0 as isize;
    let at = |k: isize| row.get((i + k).clamp(0, n - 1) as usize).copied().unwrap_or(0.0);
    let (p0, p1, p2, p3) = (at(-1), at(0), at(1), at(2));
    let t2 = t * t;
    let t3 = t2 * t;
    0.5 * (2.0 * p1 + (p2 - p0) * t + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * t2 + (3.0 * p1 - p0 - 3.0 * p2 + p3) * t3)
}

/// `f` with every line moved back by its offset (luma pixels, per luma line); the chroma rows
/// take the mean offset of the luma lines they cover, scaled to the chroma width.
pub fn correct(f: &YuvPlanes, offsets: &[f32]) -> YuvPlanes {
    let mut out = f.clone();
    out.y = shift_rows(&f.y, offsets);
    let (w, h) = (f.y.w, f.y.h);
    if w == 0 || h == 0 {
        return out;
    }
    for (src, dst) in [(&f.u, &mut out.u), (&f.v, &mut out.v)] {
        if src.is_empty() {
            continue;
        }
        let sx = src.w as f32 / w as f32;
        let co: Vec<f32> = (0..src.h)
            .map(|cr| {
                let (a, b) = (cr * h / src.h, ((cr + 1) * h / src.h).max(cr * h / src.h + 1).min(h));
                let s = offsets.get(a..b).unwrap_or(&[]);
                if s.is_empty() { 0.0 } else { s.iter().sum::<f32>() / s.len() as f32 * sx }
            })
            .collect();
        *dst = shift_rows(src, &co);
    }
    out
}

/// Root-mean-square of the offsets of the lines that were measured (non-zero); 0 when fewer than
/// one line in twenty was.
pub fn rms(offsets: &[f32]) -> f32 {
    let moved: Vec<f32> = offsets.iter().copied().filter(|o| *o != 0.0 && o.is_finite()).collect();
    if moved.is_empty() || moved.len() * 20 < offsets.len() {
        return 0.0;
    }
    let s: f32 = moved.iter().map(|o| o * o).sum();
    let r = (s / moved.len() as f32).sqrt();
    if r.is_finite() { r } else { 0.0 }
}
