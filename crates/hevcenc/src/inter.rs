//! Inter prediction for P pictures with one reference picture: merge candidates (8.5.3.2.2 –
//! 8.5.3.2.5, spatial and zero candidates; no TMVP), AMVP candidates (8.5.3.2.6 / 8.5.3.2.7),
//! fractional sample interpolation (8.5.3.3.3) with the default weighted prediction (8.5.3.3.4.2),
//! and the encoder's motion search. Only 2N×2N prediction units.

use crate::picture::{Plane, available};
use crate::tables::{CHROMA_FILTER, LUMA_FILTER};

/// Motion vector in quarter luma samples.
pub type Mv = (i32, i32);

/// Motion of one 8×8 block of the current picture.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Motion {
    /// Inter coded (intra and not-yet-coded blocks are not).
    pub inter: bool,
    pub mv: Mv,
}

/// Per-8×8 motion field of the picture being coded.
#[derive(Clone, Debug)]
pub struct MotionField {
    pub w8: usize,
    pub h8: usize,
    pub m: Vec<Motion>,
    /// Luma coded size.
    pub pic_w: usize,
    pub pic_h: usize,
}

impl MotionField {
    pub fn new(pic_w: usize, pic_h: usize) -> Self {
        let (w8, h8) = (pic_w.div_ceil(8), pic_h.div_ceil(8));
        MotionField { w8, h8, m: vec![Motion::default(); w8 * h8], pic_w, pic_h }
    }

    pub fn set(&mut self, x: usize, y: usize, n: usize, m: Motion) {
        for by in y / 8..(y + n).div_ceil(8).min(self.h8) {
            for bx in x / 8..(x + n).div_ceil(8).min(self.w8) {
                if let Some(o) = self.m.get_mut(by * self.w8 + bx) {
                    *o = m;
                }
            }
        }
    }

    /// The motion at luma (x, y) if that prediction block is available to the PU at (xp, yp)
    /// (6.4.2: z-scan available and not intra).
    fn neighbour(&self, xp: usize, yp: usize, x: isize, y: isize) -> Option<Mv> {
        if !available(xp, yp, x, y, self.pic_w, self.pic_h) {
            return None;
        }
        let m = self.m.get((y as usize / 8) * self.w8 + x as usize / 8)?;
        m.inter.then_some(m.mv)
    }

    /// mergeCandList (8.5.3.2.2) of the 2N×2N PU at (x, y) of size n, `max` candidates.
    pub fn merge_candidates(&self, x: usize, y: usize, n: usize, max: usize) -> Vec<Mv> {
        let (xi, yi, ni) = (x as isize, y as isize, n as isize);
        // pruning compares with the neighbours' own availability (A1, B1), the B2 rule with the
        // flags after pruning
        let raw_a1 = self.neighbour(x, y, xi - 1, yi + ni - 1);
        let raw_b1 = self.neighbour(x, y, xi + ni - 1, yi - 1);
        let a1 = raw_a1;
        let b1 = raw_b1.filter(|b| raw_a1 != Some(*b));
        let b0 = self.neighbour(x, y, xi + ni, yi - 1).filter(|b| raw_b1 != Some(*b));
        let a0 = self.neighbour(x, y, xi - 1, yi + ni).filter(|a| raw_a1 != Some(*a));
        let four = [a1, b1, b0, a0].iter().all(Option::is_some);
        let b2 = if four { None } else { self.neighbour(x, y, xi - 1, yi - 1).filter(|b| raw_a1 != Some(*b) && raw_b1 != Some(*b)) };
        let mut list: Vec<Mv> = [a1, b1, b0, a0, b2].into_iter().flatten().take(max).collect();
        while list.len() < max {
            list.push((0, 0));
        }
        list
    }

    /// mvpListL0 (8.5.3.2.6) of the 2N×2N PU at (x, y) of size n: always two candidates.
    pub fn amvp_candidates(&self, x: usize, y: usize, n: usize) -> [Mv; 2] {
        let (xi, yi, ni) = (x as isize, y as isize, n as isize);
        // (prediction block availability, 6.4.2, counts intra neighbours as unavailable)
        let (a0, a1) = (self.neighbour(x, y, xi - 1, yi + ni), self.neighbour(x, y, xi - 1, yi + ni - 1));
        let is_scaled = a0.is_some() || a1.is_some();
        let mut a = a0.or(a1);
        let b = self.neighbour(x, y, xi + ni, yi - 1).or_else(|| self.neighbour(x, y, xi + ni - 1, yi - 1)).or_else(|| self.neighbour(x, y, xi - 1, yi - 1));
        if !is_scaled && b.is_some() {
            a = b;
        }
        // (with one reference picture the scaled re-derivation of B finds the same vector)
        let mut list: Vec<Mv> = Vec::with_capacity(2);
        if let Some(a) = a {
            list.push(a);
        }
        if let Some(b) = b
            && Some(b) != a
        {
            list.push(b);
        }
        while list.len() < 2 {
            list.push((0, 0));
        }
        [list[0], list[1]]
    }
}

/// Luma prediction of an `n`×`n` block at (x, y) with `mv` from `r` (8.5.3.3.3.1 then the default
/// weighted sample prediction): final 8-bit samples into `out`.
pub fn predict_luma(r: &Plane, x: usize, y: usize, n: usize, mv: Mv, out: &mut [u8]) {
    let (fx, fy) = ((mv.0 & 3) as usize, (mv.1 & 3) as usize);
    let (ix, iy) = (x as isize + (mv.0 >> 2) as isize, y as isize + (mv.1 >> 2) as isize);
    let fin = |v: i32| ((v + 32) >> 6).clamp(0, 255) as u8;
    if fx == 0 && fy == 0 {
        for row in 0..n {
            for col in 0..n {
                out[row * n + col] = r.clamped(ix + col as isize, iy + row as isize);
            }
        }
        return;
    }
    let (hf, vf) = (&LUMA_FILTER[fx], &LUMA_FILTER[fy]);
    if fy == 0 {
        for row in 0..n {
            for col in 0..n {
                let s: i32 = (0..8).map(|i| hf[i] as i32 * r.clamped(ix + col as isize + i as isize - 3, iy + row as isize) as i32).sum();
                out[row * n + col] = fin(s);
            }
        }
        return;
    }
    if fx == 0 {
        for row in 0..n {
            for col in 0..n {
                let s: i32 = (0..8).map(|i| vf[i] as i32 * r.clamped(ix + col as isize, iy + row as isize + i as isize - 3) as i32).sum();
                out[row * n + col] = fin(s);
            }
        }
        return;
    }
    // horizontal pass over n + 7 rows (shift1 = 0 at 8 bits), then vertical with shift2 = 6
    let mut tmp = vec![0i32; (n + 7) * n];
    for row in 0..n + 7 {
        for col in 0..n {
            tmp[row * n + col] = (0..8).map(|i| hf[i] as i32 * r.clamped(ix + col as isize + i as isize - 3, iy + row as isize - 3) as i32).sum();
        }
    }
    for row in 0..n {
        for col in 0..n {
            let s: i32 = (0..8).map(|i| vf[i] as i32 * tmp[(row + i) * n + col]).sum::<i32>() >> 6;
            out[row * n + col] = fin(s);
        }
    }
}

/// Chroma prediction of an `n`×`n` chroma block at chroma (x, y) with the luma `mv` (1/8 chroma
/// sample units in 4:2:0, 8.5.3.3.3.2).
pub fn predict_chroma(r: &Plane, x: usize, y: usize, n: usize, mv: Mv, out: &mut [u8]) {
    let (fx, fy) = ((mv.0 & 7) as usize, (mv.1 & 7) as usize);
    let (ix, iy) = (x as isize + (mv.0 >> 3) as isize, y as isize + (mv.1 >> 3) as isize);
    let fin = |v: i32| ((v + 32) >> 6).clamp(0, 255) as u8;
    let (hf, vf) = (&CHROMA_FILTER[fx], &CHROMA_FILTER[fy]);
    if fx == 0 && fy == 0 {
        for row in 0..n {
            for col in 0..n {
                out[row * n + col] = r.clamped(ix + col as isize, iy + row as isize);
            }
        }
    } else if fy == 0 {
        for row in 0..n {
            for col in 0..n {
                let s: i32 = (0..4).map(|i| hf[i] as i32 * r.clamped(ix + col as isize + i as isize - 1, iy + row as isize) as i32).sum();
                out[row * n + col] = fin(s);
            }
        }
    } else if fx == 0 {
        for row in 0..n {
            for col in 0..n {
                let s: i32 = (0..4).map(|i| vf[i] as i32 * r.clamped(ix + col as isize, iy + row as isize + i as isize - 1) as i32).sum();
                out[row * n + col] = fin(s);
            }
        }
    } else {
        let mut tmp = vec![0i32; (n + 3) * n];
        for row in 0..n + 3 {
            for col in 0..n {
                tmp[row * n + col] = (0..4).map(|i| hf[i] as i32 * r.clamped(ix + col as isize + i as isize - 1, iy + row as isize - 1) as i32).sum();
            }
        }
        for row in 0..n {
            for col in 0..n {
                let s: i32 = (0..4).map(|i| vf[i] as i32 * tmp[(row + i) * n + col]).sum::<i32>() >> 6;
                out[row * n + col] = fin(s);
            }
        }
    }
}

/// SAD of the `n`×`n` source block `src` against the integer-position block of `r` at (x, y).
fn sad_int(src: &[u8], r: &Plane, x: isize, y: isize, n: usize, limit: u32) -> u32 {
    let mut s = 0u32;
    let inside = x >= 0 && y >= 0 && (x as usize + n) <= r.w && (y as usize + n) <= r.h;
    for row in 0..n {
        let srow = &src[row * n..row * n + n];
        if inside {
            let o = (y as usize + row) * r.w + x as usize;
            if let Some(rrow) = r.data.get(o..o + n) {
                s += srow.iter().zip(rrow).map(|(a, b)| a.abs_diff(*b) as u32).sum::<u32>();
            }
        } else {
            for (c, &a) in srow.iter().enumerate() {
                s += a.abs_diff(r.clamped(x + c as isize, y + row as isize)) as u32;
            }
        }
        if s >= limit {
            return s;
        }
    }
    s
}

/// SATD (4×4 Hadamard, halved) of two `n`×`n` blocks.
pub fn satd(a: &[u8], b: &[u8], n: usize) -> u32 {
    let mut total = 0u32;
    for by in (0..n).step_by(4) {
        for bx in (0..n).step_by(4) {
            let mut d = [0i32; 16];
            for r in 0..4 {
                for c in 0..4 {
                    let i = (by + r) * n + bx + c;
                    d[r * 4 + c] = a[i] as i32 - b[i] as i32;
                }
            }
            for r in 0..4 {
                let (s0, s1, s2, s3) = (d[r * 4], d[r * 4 + 1], d[r * 4 + 2], d[r * 4 + 3]);
                let (t0, t1, t2, t3) = (s0 + s1, s0 - s1, s2 + s3, s2 - s3);
                d[r * 4] = t0 + t2;
                d[r * 4 + 1] = t1 + t3;
                d[r * 4 + 2] = t0 - t2;
                d[r * 4 + 3] = t1 - t3;
            }
            let mut s = 0;
            for c in 0..4 {
                let (s0, s1, s2, s3) = (d[c], d[4 + c], d[8 + c], d[12 + c]);
                let (t0, t1, t2, t3) = (s0 + s1, s0 - s1, s2 + s3, s2 - s3);
                s += (t0 + t2).abs() + (t1 + t3).abs() + (t0 - t2).abs() + (t1 - t3).abs();
            }
            total += (s as u32).div_ceil(2);
        }
    }
    total
}

/// Approximate bits of a motion vector difference component (mvd_coding, EG1).
pub fn mvd_bits(d: i32) -> u32 {
    let a = d.unsigned_abs();
    match a {
        0 => 1,
        1 => 3,
        _ => {
            let v = a - 2;
            // EG1 of v: 2·floor(log2(v/2 + 1)) + 2 bits, plus the greater flags and sign
            let k = 32 - (v / 2 + 1).leading_zeros();
            2 * k + 3
        }
    }
}

/// Motion search of the `n`×`n` block `src` at (x, y) in `r`: an integer search around each of
/// `starts` (a small diamond, then refinement), then half- and quarter-sample refinement by SATD.
/// `lambda` weighs the vector cost (bits) against SAD / SATD; `mvp` is the predictor the vector
/// is coded against. Returns (mv, cost).
#[allow(clippy::too_many_arguments)]
pub fn search(src: &[u8], r: &Plane, x: usize, y: usize, n: usize, starts: &[Mv], mvp: Mv, lambda: f64, range: i32) -> (Mv, u32) {
    let cost_mv = |mv: Mv| (lambda * (mvd_bits(mv.0 - mvp.0) + mvd_bits(mv.1 - mvp.1)) as f64) as u32;
    let (xi, yi) = (x as isize, y as isize);
    let mut best = (0i32, 0i32);
    let mut best_cost = u32::MAX;
    let eval = |ix: i32, iy: i32, best_cost: u32| -> u32 {
        let c = cost_mv((ix * 4, iy * 4));
        if c >= best_cost {
            return u32::MAX;
        }
        sad_int(src, r, xi + ix as isize, yi + iy as isize, n, best_cost - c).saturating_add(c)
    };
    let mut tried = std::collections::HashSet::new();
    let lim = range.max(1);
    let inb = |v: i32| v.clamp(-lim, lim);
    for &(sx, sy) in starts.iter().chain(std::iter::once(&(0, 0))) {
        let (ix, iy) = (inb((sx + 2) >> 2), inb((sy + 2) >> 2));
        if tried.insert((ix, iy)) {
            let c = eval(ix, iy, best_cost);
            if c < best_cost {
                best_cost = c;
                best = (ix, iy);
            }
        }
    }
    // an exhaustive ±4 window around the best start (textures alias a pure diamond search)
    let (cx, cy) = best;
    for dy in -4..=4 {
        for dx in -4..=4 {
            let (ix, iy) = (inb(cx + dx), inb(cy + dy));
            if tried.insert((ix, iy)) {
                let c = eval(ix, iy, best_cost);
                if c < best_cost {
                    best_cost = c;
                    best = (ix, iy);
                }
            }
        }
    }
    // diamond steps of decreasing size, then a final 1-sample square
    let mut step = 8;
    while step >= 1 {
        let mut moved = true;
        let mut guard = 0;
        while moved && guard < 32 {
            moved = false;
            guard += 1;
            let (cx, cy) = best;
            for (dx, dy) in [(step, 0), (-step, 0), (0, step), (0, -step)] {
                let (ix, iy) = (inb(cx + dx), inb(cy + dy));
                if !tried.insert((ix, iy)) {
                    continue;
                }
                let c = eval(ix, iy, best_cost);
                if c < best_cost {
                    best_cost = c;
                    best = (ix, iy);
                    moved = true;
                }
            }
        }
        step /= 2;
    }
    let (cx, cy) = best;
    for (dx, dy) in [(-1, -1), (1, -1), (-1, 1), (1, 1)] {
        let (ix, iy) = (inb(cx + dx), inb(cy + dy));
        if tried.insert((ix, iy)) {
            let c = eval(ix, iy, best_cost);
            if c < best_cost {
                best_cost = c;
                best = (ix, iy);
            }
        }
    }
    // sub-sample refinement by SATD (half, then quarter)
    let mut pred = vec![0u8; n * n];
    let mut mv = (best.0 * 4, best.1 * 4);
    predict_luma(r, x, y, n, mv, &mut pred);
    let mut cost = satd(src, &pred, n) + cost_mv(mv);
    for step in [2, 1] {
        let centre = mv;
        for (dx, dy) in [(-step, 0), (step, 0), (0, -step), (0, step), (-step, -step), (step, -step), (-step, step), (step, step)] {
            let cand = (centre.0 + dx, centre.1 + dy);
            predict_luma(r, x, y, n, cand, &mut pred);
            let c = satd(src, &pred, n) + cost_mv(cand);
            if c < cost {
                cost = c;
                mv = cand;
            }
        }
    }
    (mv, cost)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn textured(w: usize, h: usize, dx: usize, dy: usize) -> Plane {
        let mut p = Plane::new(w, h, 0);
        for y in 0..h {
            for x in 0..w {
                let (u, v) = (x + dx, y + dy);
                p.data[y * w + x] = ((u * 7 + v * 13 + (u * v) % 31) % 200 + 20) as u8;
            }
        }
        p
    }

    /// A shifted copy of the reference is found exactly.
    #[test]
    fn search_finds_a_translation() {
        let r = textured(64, 64, 0, 0);
        let cur = textured(64, 64, 3, 2); // cur(x, y) = r(x + 3, y + 2)
        let mut src = vec![0u8; 256];
        cur.block(24, 24, 16, &mut src);
        let (mv, _) = search(&src, &r, 24, 24, 16, &[], (0, 0), 4.0, 32);
        assert_eq!(mv, (12, 8));
        let mut pred = vec![0u8; 256];
        predict_luma(&r, 24, 24, 16, mv, &mut pred);
        assert_eq!(pred, src);
    }

    #[test]
    fn candidate_lists() {
        let mut f = MotionField::new(64, 64);
        // nothing coded yet: zero candidates
        assert_eq!(f.merge_candidates(16, 16, 16, 3), vec![(0, 0); 3]);
        assert_eq!(f.amvp_candidates(16, 16, 16), [(0, 0); 2]);
        // left neighbour inter with (4, -8); above inter with (1, 1)
        f.set(0, 16, 16, Motion { inter: true, mv: (4, -8) });
        f.set(16, 0, 16, Motion { inter: true, mv: (1, 1) });
        assert_eq!(f.merge_candidates(16, 16, 16, 3), vec![(4, -8), (1, 1), (0, 0)]);
        assert_eq!(f.amvp_candidates(16, 16, 16), [(4, -8), (1, 1)]);
    }
}
