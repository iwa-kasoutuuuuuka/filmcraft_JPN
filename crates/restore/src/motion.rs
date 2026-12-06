//! Block motion search: for every block of a picture, the whole-pixel offset at which another
//! picture matches it best (sum of absolute differences).
//!
//! Two levels: a full search over the reach on pictures halved in both directions, then a ±1
//! refinement at full size around the doubled coarse vector. The zero vector is always tried and
//! wins near-ties, so still areas and flat areas (where every offset fits about as well) do not
//! pick up random vectors. Picture edges are clamped, so blocks near them may point outside.

use rayon::prelude::*;

use crate::Plane;

/// Block vectors of a picture: block (bx, by) covers pixels `bx·block .. (bx+1)·block` across and
/// `by·block ..` down; its vector (dx, dy) says the matching content of the other picture sits at
/// (x + dx, y + dy).
#[derive(Clone, Debug, PartialEq)]
pub struct Vectors {
    pub block: usize,
    pub bw: usize,
    pub bh: usize,
    pub v: Vec<(i32, i32)>,
}

impl Vectors {
    /// The vector of the block holding pixel (x, y) ((0, 0) outside the grid).
    pub fn at(&self, x: usize, y: usize) -> (i32, i32) {
        if self.block == 0 {
            return (0, 0);
        }
        let (bx, by) = (x / self.block, y / self.block);
        if bx >= self.bw || by >= self.bh {
            return (0, 0);
        }
        self.v.get(by * self.bw + bx).copied().unwrap_or((0, 0))
    }
}

/// The picture halved in both directions (2 × 2 means).
pub fn half(p: &Plane) -> Plane {
    let (w, h) = (p.w.div_ceil(2), p.h.div_ceil(2));
    let mut out = Plane::new(w, h);
    for y in 0..h {
        for x in 0..w {
            let (xi, yi) = (2 * x as isize, 2 * y as isize);
            let s = p.at(xi, yi) + p.at(xi + 1, yi) + p.at(xi, yi + 1) + p.at(xi + 1, yi + 1);
            if let Some(o) = out.data.get_mut(y * w + x) {
                *o = 0.25 * s;
            }
        }
    }
    out
}

/// Sum of absolute differences of the `size`² block of `cur` at (x0, y0) against `other` moved by
/// (dx, dy).
fn sad(cur: &Plane, other: &Plane, x0: usize, y0: usize, size: usize, dx: i32, dy: i32) -> f32 {
    let mut s = 0.0;
    for y in y0..(y0 + size).min(cur.h) {
        let row = cur.row(y);
        for x in x0..(x0 + size).min(cur.w) {
            let c = row.get(x).copied().unwrap_or(0.0);
            s += (c - other.at(x as isize + dx as isize, y as isize + dy as isize)).abs();
        }
    }
    s
}

/// Of the candidates, the vector with the lowest cost; the zero vector wins when within 2 % (plus a
/// small floor) of the best.
fn pick(cands: impl Iterator<Item = (i32, i32)>, cost: impl Fn(i32, i32) -> f32, floor: f32) -> (i32, i32) {
    let zero = cost(0, 0);
    let mut best = ((0, 0), zero);
    for (dx, dy) in cands {
        let c = cost(dx, dy);
        if c < best.1 {
            best = ((dx, dy), c);
        }
    }
    if zero <= best.1 * 1.02 + floor { (0, 0) } else { best.0 }
}

/// Block vectors of `cur` against `other` (same size), blocks of `block` pixels, searched `reach`
/// pixels each way.
pub fn search(cur: &Plane, other: &Plane, block: usize, reach: usize) -> Vectors {
    let block = block.clamp(4, 64);
    let reach = reach.min(64) as i32;
    let (bw, bh) = (cur.w.div_ceil(block), cur.h.div_ceil(block));
    if !cur.same_size(other) || cur.is_empty() {
        return Vectors { block, bw, bh, v: vec![(0, 0); bw * bh] };
    }
    let (c2, o2) = (half(cur), half(other));
    let b2 = block / 2;
    let r2 = (reach + 1) / 2;
    // the floor: a mean difference of 0.002 per sample counts as a tie
    let floor2 = 0.002 * (b2 * b2) as f32;
    let floor = 0.002 * (block * block) as f32;
    let v: Vec<(i32, i32)> = (0..bw * bh)
        .into_par_iter()
        .map(|i| {
            let (bx, by) = (i % bw, i / bw);
            let coarse = pick((-r2..=r2).flat_map(|dy| (-r2..=r2).map(move |dx| (dx, dy))), |dx, dy| sad(&c2, &o2, bx * b2, by * b2, b2, dx, dy), floor2);
            let (cx, cy) = (2 * coarse.0, 2 * coarse.1);
            pick(
                (-1..=1).flat_map(|dy| (-1..=1).map(move |dx| (cx + dx, cy + dy))).filter(|(dx, dy)| dx.abs() <= reach && dy.abs() <= reach),
                |dx, dy| sad(cur, other, bx * block, by * block, block, dx, dy),
                floor,
            )
        })
        .collect();
    Vectors { block, bw, bh, v }
}

/// `other` moved onto `cur`'s grid by `vectors` (scaled by `sx`, `sy` for a plane of another size,
/// e.g. subsampled chroma).
pub fn compensate(other: &Plane, vectors: &Vectors, sx: f32, sy: f32) -> Plane {
    let mut out = other.clone();
    let (w, h) = (other.w, other.h);
    if w == 0 || h == 0 {
        return out;
    }
    out.data.par_chunks_mut(w).enumerate().for_each(|(y, row)| {
        for (x, o) in row.iter_mut().enumerate() {
            // the luma pixel this sample sits on
            let (lx, ly) = ((x as f32 / sx.max(1e-3)) as usize, (y as f32 / sy.max(1e-3)) as usize);
            let (dx, dy) = vectors.at(lx, ly);
            *o = other.sample(x as f32 + dx as f32 * sx, y as f32 + dy as f32 * sy);
        }
    });
    out
}
