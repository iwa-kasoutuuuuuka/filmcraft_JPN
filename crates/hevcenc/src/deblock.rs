//! Deblocking filter (8.7.2) of a whole coded picture, as the decoder applies it: vertical edges
//! of the picture first, then horizontal edges, on the 8×8 luma grid where coding unit (= transform
//! = prediction unit) boundaries lie; chroma edges (on the 8×8 chroma grid) only where bS is 2.
//! One QP per picture, slice offsets 0, 8-bit samples.

use crate::inter::Mv;
use crate::picture::Picture;
use crate::tables::{BETA_TABLE, TC_TABLE, qpc_420};

/// What the filter needs of one 8×8 luma block.
#[derive(Clone, Copy, Debug, Default)]
pub struct EdgeInfo {
    /// Index of the coding unit the block belongs to (edges lie between different CUs).
    pub cu: u32,
    pub intra: bool,
    /// The luma transform block has non-zero levels.
    pub cbf: bool,
    pub mv: Mv,
}

/// Boundary strength (8.7.2.4) between blocks p and q on a CU edge.
fn bs(p: &EdgeInfo, q: &EdgeInfo) -> u8 {
    if p.intra || q.intra {
        2
    } else if p.cbf || q.cbf {
        1
    } else {
        // one reference picture: only the vectors can differ
        u8::from((p.mv.0 - q.mv.0).abs() >= 4 || (p.mv.1 - q.mv.1).abs() >= 4)
    }
}

/// Deblock `pic` (coded size) in place; `info` holds the 8×8 blocks in raster order.
pub fn deblock(pic: &mut Picture, info: &[EdgeInfo], qp: i32) {
    let (w, h) = (pic.planes[0].w, pic.planes[0].h);
    let (w8, h8) = (w / 8, h / 8);
    if w8 == 0 || h8 == 0 || info.len() < w8 * h8 {
        return;
    }
    let at = |bx: usize, by: usize| info[by * w8 + bx];
    // bS of the vertical edge left of 8×8 block (bx, by) and the horizontal edge above it
    let mut bs_v = vec![0u8; w8 * h8];
    let mut bs_h = vec![0u8; w8 * h8];
    for by in 0..h8 {
        for bx in 0..w8 {
            let q = at(bx, by);
            if bx > 0 && at(bx - 1, by).cu != q.cu {
                bs_v[by * w8 + bx] = bs(&at(bx - 1, by), &q);
            }
            if by > 0 && at(bx, by - 1).cu != q.cu {
                bs_h[by * w8 + bx] = bs(&at(bx, by - 1), &q);
            }
        }
    }
    let (tc_l1, beta) = (TC_TABLE[qp.clamp(0, 53) as usize] as i32, BETA_TABLE[qp.clamp(0, 51) as usize] as i32);
    let tc_l2 = TC_TABLE[(qp + 2).clamp(0, 53) as usize] as i32;
    let qpc = qpc_420(qp);
    let tc_c = TC_TABLE[(qpc + 2).clamp(0, 53) as usize] as i32;
    for vertical in [true, false] {
        let bsm = if vertical { &bs_v } else { &bs_h };
        // luma: every 4-sample segment of every edge
        let y = &mut pic.planes[0];
        for by in 0..h8 {
            for bx in 0..w8 {
                let b = bsm[by * w8 + bx];
                if b == 0 {
                    continue;
                }
                let tc = if b == 2 { tc_l2 } else { tc_l1 };
                for seg in 0..2 {
                    // samples along the edge: (x0, y0) is q0 of the segment's first line
                    let (x0, y0) = if vertical { (bx * 8, by * 8 + seg * 4) } else { (bx * 8 + seg * 4, by * 8) };
                    luma_segment(&mut y.data, y.w, x0, y0, vertical, tc, beta);
                }
            }
        }
        // chroma: edges on the 8×8 chroma grid (16 luma), bS 2 only
        for c in 1..3 {
            let pl = &mut pic.planes[c];
            for by in 0..h8 {
                for bx in 0..w8 {
                    if bsm[by * w8 + bx] != 2 {
                        continue;
                    }
                    let on_grid = if vertical { bx % 2 == 0 } else { by % 2 == 0 };
                    if !on_grid {
                        continue;
                    }
                    // the 8 luma lines of this block edge are 4 chroma lines
                    let (x0, y0) = (bx * 4, by * 4);
                    for k in 0..4 {
                        let (xq, yq) = if vertical { (x0, y0 + k) } else { (x0 + k, y0) };
                        chroma_line(&mut pl.data, pl.w, xq, yq, vertical, tc_c);
                    }
                }
            }
        }
    }
}

/// Sample index of p_i / q_i on line k of an edge whose q0 of line 0 is (x0, y0).
#[inline]
fn idx(stride: usize, x0: usize, y0: usize, vertical: bool, k: usize, i: isize) -> usize {
    // i ≥ 0: q_i, i < 0: p_(−i−1)
    if vertical { (y0 + k) * stride + (x0 as isize + i) as usize } else { ((y0 as isize + i) as usize) * stride + x0 + k }
}

fn luma_segment(d: &mut [u8], stride: usize, x0: usize, y0: usize, vertical: bool, tc: i32, beta: i32) {
    let s = |d: &[u8], k: usize, i: isize| d[idx(stride, x0, y0, vertical, k, i)] as i32;
    let (p, q) = (|i: isize| -1 - i, |i: isize| i);
    let dp = |d: &[u8], k| (s(d, k, p(2)) - 2 * s(d, k, p(1)) + s(d, k, p(0))).abs();
    let dq = |d: &[u8], k| (s(d, k, q(2)) - 2 * s(d, k, q(1)) + s(d, k, q(0))).abs();
    let (dp0, dp3, dq0, dq3) = (dp(d, 0), dp(d, 3), dq(d, 0), dq(d, 3));
    let (dpq0, dpq3) = (dp0 + dq0, dp3 + dq3);
    if dpq0 + dpq3 >= beta {
        return;
    }
    let strong_line = |d: &[u8], k: usize, dpq: i32| {
        2 * dpq < (beta >> 2)
            && (s(d, k, p(3)) - s(d, k, p(0))).abs() + (s(d, k, q(0)) - s(d, k, q(3))).abs() < (beta >> 3)
            && (s(d, k, p(0)) - s(d, k, q(0))).abs() < ((5 * tc + 1) >> 1)
    };
    let strong = strong_line(d, 0, dpq0) && strong_line(d, 3, dpq3);
    let dep = dp0 + dp3 < ((beta + (beta >> 1)) >> 3);
    let deq = dq0 + dq3 < ((beta + (beta >> 1)) >> 3);
    for k in 0..4 {
        let v: [i32; 8] = std::array::from_fn(|j| s(d, k, j as isize - 4)); // p3 p2 p1 p0 q0 q1 q2 q3
        let [p3, p2, p1, p0, q0, q1, q2, q3] = v;
        let put = |d: &mut [u8], i: isize, val: i32| d[idx(stride, x0, y0, vertical, k, i)] = val.clamp(0, 255) as u8;
        if strong {
            let c = |x: i32, v: i32| v.clamp(x - 2 * tc, x + 2 * tc);
            put(d, p(0), c(p0, (p2 + 2 * p1 + 2 * p0 + 2 * q0 + q1 + 4) >> 3));
            put(d, p(1), c(p1, (p2 + p1 + p0 + q0 + 2) >> 2));
            put(d, p(2), c(p2, (2 * p3 + 3 * p2 + p1 + p0 + q0 + 4) >> 3));
            put(d, q(0), c(q0, (p1 + 2 * p0 + 2 * q0 + 2 * q1 + q2 + 4) >> 3));
            put(d, q(1), c(q1, (p0 + q0 + q1 + q2 + 2) >> 2));
            put(d, q(2), c(q2, (p0 + q0 + q1 + 3 * q2 + 2 * q3 + 4) >> 3));
        } else {
            let delta = (9 * (q0 - p0) - 3 * (q1 - p1) + 8) >> 4;
            if delta.abs() >= tc * 10 {
                continue;
            }
            let delta = delta.clamp(-tc, tc);
            put(d, p(0), p0 + delta);
            put(d, q(0), q0 - delta);
            if dep {
                let dpv = ((((p2 + p0 + 1) >> 1) - p1 + delta) >> 1).clamp(-(tc >> 1), tc >> 1);
                put(d, p(1), p1 + dpv);
            }
            if deq {
                let dqv = ((((q2 + q0 + 1) >> 1) - q1 - delta) >> 1).clamp(-(tc >> 1), tc >> 1);
                put(d, q(1), q1 + dqv);
            }
        }
    }
}

fn chroma_line(d: &mut [u8], stride: usize, xq: usize, yq: usize, vertical: bool, tc: i32) {
    let i = |o: isize| if vertical { yq * stride + (xq as isize + o) as usize } else { ((yq as isize + o) as usize) * stride + xq };
    let (p1, p0, q0, q1) = (d[i(-2)] as i32, d[i(-1)] as i32, d[i(0)] as i32, d[i(1)] as i32);
    let delta = ((((q0 - p0) << 2) + p1 - q1 + 4) >> 3).clamp(-tc, tc);
    d[i(-1)] = (p0 + delta).clamp(0, 255) as u8;
    d[i(0)] = (q0 - delta).clamp(0, 255) as u8;
}
