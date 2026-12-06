//! Deinterlacing: one interlaced frame (plus its neighbours) → one progressive picture per field.
//!
//! [`bob`] keeps the lines of one field and rebuilds the other field's lines:
//!
//! 1. **Spatial guess (edge-based line averaging).** Between the kept line above and the kept line
//!    below, look for the direction (vertical, ±1 or ±2 pixels of slant) along which the two lines
//!    match best over a 3-pixel window, and average along it. Slanted edges stay smooth instead of
//!    turning into stairs.
//! 2. **Temporal guess.** The missing line was captured by the opposite field half a frame period
//!    before and after this field. Their average is the missing line exactly where nothing moves,
//!    with full vertical detail.
//! 3. **Motion limit.** How much the picture changes around this point — the two opposite fields
//!    against each other, and the kept field against the same field one frame earlier and later —
//!    bounds how far the result may stray from the temporal guess. The spatial guess is clamped
//!    into that band: still areas take the temporal guess (no line flicker, full detail), moving
//!    areas take the spatial guess (no combing). Motion found at a pixel also counts for the two
//!    pixels on either side, so thin strokes that change shape between fields do not ghost.
//! 4. **Weave check.** Where the temporal guess lies between the kept lines above and below (with
//!    a little tolerance), weaving it in cannot comb, so it is used even when things move: slow
//!    motion keeps its fine detail (thin lit windows of a slowly panning night scene) instead of
//!    falling back to the softer spatial guess.
//!
//! Without the neighbour the temporal guess needs (the first or last frame of a clip) the spatial
//! guess is used alone.

use rayon::prelude::*;

use crate::{Parity, Plane, YuvPlanes};

/// How many pixels sideways the motion found at a pixel also counts.
const MOTION_REACH: usize = 2;
/// How far (as a share of the gap between the kept lines) the temporal guess may lie outside them
/// and still be woven in.
const WEAVE_TOLERANCE: f32 = 0.1;

/// The picture of field `keep` of `cur`, at full height. `keep_is_first`: whether `keep` is the
/// field displayed first in its frame (decides which neighbour holds the opposite field that came
/// before it). `prev` / `next`: the frames before and after `cur` (ignored unless the same size).
pub fn bob(prev: Option<&Plane>, cur: &Plane, next: Option<&Plane>, keep: Parity, keep_is_first: bool) -> Plane {
    if cur.is_empty() || cur.h < 2 {
        return cur.clone();
    }
    let prev = prev.filter(|p| p.same_size(cur));
    let next = next.filter(|p| p.same_size(cur));
    // the opposite field before (a) and after (b) the kept field in time
    let (opp_a, opp_b) = if keep_is_first { (prev, Some(cur)) } else { (Some(cur), next) };
    let temporal = match (opp_a, opp_b) {
        (Some(a), Some(b)) => Some((a, b)),
        _ => None,
    };
    let (w, h) = (cur.w, cur.h);
    let mut out = cur.clone();
    out.data.par_chunks_mut(w).enumerate().for_each(|(y, row)| {
        if keep.owns(y) {
            return;
        }
        // the kept lines around the missing one (mirrored at the picture edges)
        let ya = if y >= 1 { y - 1 } else { y + 1 };
        let yb = if y + 1 < h { y + 1 } else { y.saturating_sub(1) };
        let (ra, rb) = (cur.row(ya), cur.row(yb));
        if ra.len() != w || rb.len() != w {
            return;
        }
        let Some((oa, ob)) = temporal else {
            for x in 0..w {
                row[x] = ela(ra, rb, x);
            }
            return;
        };
        // per column: the temporal guess and the local motion
        let mut t = vec![0.0f32; w];
        let mut motion = vec![0.0f32; w];
        for x in 0..w {
            let s = ela(ra, rb, x);
            let (ta, tb) = (oa.row(y).get(x).copied().unwrap_or(s), ob.row(y).get(x).copied().unwrap_or(s));
            t[x] = 0.5 * (ta + tb);
            let mut m = 0.5 * (ta - tb).abs();
            for f in [prev, next].into_iter().flatten() {
                let d = 0.5 * ((f.at(x as isize, ya as isize) - ra[x]).abs() + (f.at(x as isize, yb as isize) - rb[x]).abs());
                m = m.max(d);
            }
            motion[x] = m;
            row[x] = s;
        }
        for x in 0..w {
            // motion counts for its neighbours too: a thin stroke that changes shape (a digit of a
            // running counter) can keep some pixels unchanged between the measured fields
            let diff = motion[x.saturating_sub(MOTION_REACH)..(x + MOTION_REACH + 1).min(w)].iter().copied().fold(0.0f32, f32::max);
            let (s, tg) = (row[x], t[x]);
            // the temporal guess woven between the kept lines makes no comb: keep its detail
            let (lo, hi) = (ra[x].min(rb[x]), ra[x].max(rb[x]));
            let tol = WEAVE_TOLERANCE * (hi - lo);
            row[x] = if !tg.is_finite() || !diff.is_finite() {
                s
            } else if tg >= lo - tol && tg <= hi + tol {
                tg
            } else {
                // (max/min, not clamp: clamp panics on NaN bounds from hostile samples)
                s.max(tg - diff).min(tg + diff)
            };
        }
    });
    out
}

/// [`bob`] for each plane of a Y'CbCr picture (subsampled chroma planes interlace line by line
/// too, so the same rule applies to them).
pub fn bob_yuv(prev: Option<&YuvPlanes>, cur: &YuvPlanes, next: Option<&YuvPlanes>, keep: Parity, keep_is_first: bool) -> YuvPlanes {
    fn one(p: Option<&YuvPlanes>, i: usize) -> Option<&Plane> {
        p.and_then(|f| f.planes().get(i).copied())
    }
    YuvPlanes {
        y: bob(one(prev, 0), &cur.y, one(next, 0), keep, keep_is_first),
        u: bob(one(prev, 1), &cur.u, one(next, 1), keep, keep_is_first),
        v: bob(one(prev, 2), &cur.v, one(next, 2), keep, keep_is_first),
    }
}

/// Edge-based line average at column `x` between line `a` (above) and `b` (below).
fn ela(a: &[f32], b: &[f32], x: usize) -> f32 {
    let w = a.len().min(b.len());
    if w == 0 {
        return 0.0;
    }
    let at = |r: &[f32], i: isize| r.get(i.clamp(0, w as isize - 1) as usize).copied().unwrap_or(0.0);
    let x = x as isize;
    let cost = |d: isize| (-1..=1).map(|i| (at(a, x + d + i) - at(b, x - d + i)).abs()).sum::<f32>();
    let mut best = (cost(0), 0isize);
    // try ±1, then ±2 only along a direction ±1 already favoured (no jumps to far false edges)
    for s in [-1isize, 1] {
        let c1 = cost(s);
        if c1 + 1e-4 < best.0 {
            best = (c1, s);
            let c2 = cost(2 * s);
            if c2 + 1e-4 < best.0 {
                best = (c2, 2 * s);
            }
        }
    }
    let d = best.1;
    0.5 * (at(a, x + d) + at(b, x - d))
}

/// Line doubling (each kept line repeated): the cheapest bob, a baseline for tests.
pub fn line_double(cur: &Plane, keep: Parity) -> Plane {
    let mut out = cur.clone();
    if cur.h < 2 {
        return out;
    }
    let w = cur.w;
    for y in 0..cur.h {
        if keep.owns(y) {
            continue;
        }
        let src = if y >= 1 { y - 1 } else { y + 1 };
        let r: Vec<f32> = cur.row(src).to_vec();
        if let Some(dst) = out.data.get_mut(y * w..(y + 1) * w)
            && r.len() == w
        {
            dst.copy_from_slice(&r);
        }
    }
    out
}

/// Field Options ▸ Flicker Removal: a vertical [1 2 1] / 4 filter that blends the two fields of
/// every line pair, so thin horizontal detail stops twittering on interlaced material.
pub fn flicker_filter(p: &Plane) -> Plane {
    if p.is_empty() || p.h < 2 {
        return p.clone();
    }
    let w = p.w;
    let mut out = p.clone();
    out.data.par_chunks_mut(w).enumerate().for_each(|(y, row)| {
        let (ya, yb) = (y as isize - 1, y as isize + 1);
        for x in 0..w {
            let xi = x as isize;
            row[x] = 0.25 * (p.at(xi, ya) + 2.0 * p.at(xi, y as isize) + p.at(xi, yb));
        }
    });
    out
}
