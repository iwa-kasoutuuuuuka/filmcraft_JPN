//! residual_coding (7.3.8.11) with its binarizations (9.3.3.3 EGk, 9.3.3.11 coeff_abs_level_
//! remaining, last position prefix / suffix) and context selection (9.3.4.2.4 coded_sub_block_flag,
//! 9.3.4.2.5 sig_coeff_flag, 9.3.4.2.6 / 9.3.4.2.7 greater1 / greater2). No transform skip, sign
//! data hiding, RDPCM or persistent Rice adaptation (all off in the PPS / SPS).

use crate::cabac::BinSink;
use crate::tables::{CODED_SUB_BLOCK, CTX_IDX_MAP, GT1, GT2, LAST_X_PREFIX, LAST_Y_PREFIX, SIG_COEFF, scan_order};

/// Prefix / suffix of a last significant coefficient coordinate.
fn last_prefix_suffix(p: u32) -> (u32, u32, u32) {
    if p < 4 {
        return (p, 0, 0);
    }
    let k = 31 - p.leading_zeros(); // floor(log2 p) ≥ 2
    let prefix = 2 * k + ((p >> (k - 1)) & 1);
    let base = (2 + (prefix & 1)) << (k - 1);
    (prefix, p - base, k - 1)
}

/// EGk (9.3.3.3), bypass bins.
fn exp_golomb<S: BinSink>(s: &mut S, v: u32, mut k: u32) {
    let mut abs = v;
    loop {
        if k < 31 && abs >= (1 << k) {
            s.bypass(1);
            abs -= 1 << k;
            k += 1;
        } else {
            s.bypass(0);
            s.bypass_bits(abs, k);
            return;
        }
    }
}

/// coeff_abs_level_remaining (9.3.3.11) with Rice parameter `k`.
fn level_remaining<S: BinSink>(s: &mut S, v: u32, k: u32) {
    let c_max = 4u32 << k;
    if v < c_max {
        let q = v >> k;
        for _ in 0..q {
            s.bypass(1);
        }
        s.bypass(0);
        s.bypass_bits(v & ((1 << k) - 1), k);
    } else {
        s.bypass_bits(0xF, 4);
        exp_golomb(s, v - c_max, k + 1);
    }
}

/// Write residual_coding for an `n`×`n` block of levels (row-major `levels[y * n + x]`, at least
/// one non-zero) of component `cidx` with scan `scan_idx` (0 diagonal, 1 horizontal, 2 vertical).
pub fn write<S: BinSink>(s: &mut S, levels: &[i32], n: usize, cidx: usize, scan_idx: usize) {
    let log2 = n.trailing_zeros();
    let sb_log2 = log2 - 2; // sub-blocks per side, log2
    let sb_n = 1usize << sb_log2;
    let sb_scan = scan_order(sb_log2, scan_idx);
    let pos_scan = scan_order(2, scan_idx);
    let at = |x: usize, y: usize| levels.get(y * n + x).copied().unwrap_or(0);
    // the last significant coefficient in scan order
    let mut last = None;
    'find: for i in (0..sb_n * sb_n).rev() {
        let (xs, ys) = sb_scan[i];
        for p in (0..16).rev() {
            let (xp, yp) = pos_scan[p];
            let (x, y) = ((xs as usize) << 2 | xp as usize, (ys as usize) << 2 | yp as usize);
            if at(x, y) != 0 {
                last = Some((i, p, x, y));
                break 'find;
            }
        }
    }
    let Some((last_sb, last_pos, lx, ly)) = last else { return };
    // last_sig_coeff_{x,y}_prefix / suffix (swapped for the vertical scan)
    let (sx, sy) = if scan_idx == 2 { (ly as u32, lx as u32) } else { (lx as u32, ly as u32) };
    let (px, sfx, nbx) = last_prefix_suffix(sx);
    let (py, sfy, nby) = last_prefix_suffix(sy);
    let (ctx_off, ctx_shift) = if cidx == 0 { (3 * (log2 - 2) + ((log2 - 1) >> 2), (log2 + 1) >> 2) } else { (15, log2 - 2) };
    let c_max = (log2 << 1) - 1;
    for (base, prefix) in [(LAST_X_PREFIX, px), (LAST_Y_PREFIX, py)] {
        for b in 0..prefix.min(c_max) {
            s.decision(base + (ctx_off + (b >> ctx_shift)) as usize, 1);
        }
        if prefix < c_max {
            s.decision(base + (ctx_off + (prefix >> ctx_shift)) as usize, 0);
        }
    }
    if px > 3 {
        s.bypass_bits(sfx, nbx);
    }
    if py > 3 {
        s.bypass_bits(sfy, nby);
    }

    let mut csbf = [[false; 8]; 8];
    let mut prev_c1: Option<u32> = None; // greater1Ctx left by the previous coded sub-block
    for i in (0..=last_sb).rev() {
        let (xs, ys) = (sb_scan[i].0 as usize, sb_scan[i].1 as usize);
        // levels of this sub-block in reverse scan order (n = 15..0)
        let mut lv = [0i32; 16];
        for (p, l) in lv.iter_mut().enumerate() {
            let (xp, yp) = pos_scan[p];
            *l = at(xs << 2 | xp as usize, ys << 2 | yp as usize);
        }
        let any = lv.iter().any(|&v| v != 0);
        let mut infer_dc = false;
        if i < last_sb && i > 0 {
            let mut c = 0;
            if xs + 1 < sb_n {
                c += csbf[xs + 1][ys] as usize;
            }
            if ys + 1 < sb_n {
                c += csbf[xs][ys + 1] as usize;
            }
            s.decision(CODED_SUB_BLOCK + c.min(1) + if cidx == 0 { 0 } else { 2 }, any as u32);
            infer_dc = true;
        }
        let coded = i == last_sb || i == 0 || any;
        csbf[xs][ys] = coded;
        if !coded {
            continue;
        }
        // sig_coeff_flag
        let prev_csbf = {
            let mut v = 0;
            if xs + 1 < sb_n && csbf[xs + 1][ys] {
                v |= 1;
            }
            if ys + 1 < sb_n && csbf[xs][ys + 1] {
                v |= 2;
            }
            v
        };
        let start = if i == last_sb { last_pos as isize - 1 } else { 15 };
        for p in (0..=start.max(-1)).rev() {
            let p = p as usize;
            if p == 0 && infer_dc {
                break; // inferred 1 (every other position of the coded sub-block was 0)
            }
            let (xp, yp) = (pos_scan[p].0 as usize, pos_scan[p].1 as usize);
            let (xc, yc) = (xs << 2 | xp, ys << 2 | yp);
            let sig = lv[p] != 0;
            let mut sig_ctx = if log2 == 2 {
                CTX_IDX_MAP[(yc << 2) + xc] as usize
            } else if xc + yc == 0 {
                0
            } else {
                let mut c = match prev_csbf {
                    0 => match xp + yp {
                        0 => 2,
                        1 | 2 => 1,
                        _ => 0,
                    },
                    1 => match yp {
                        0 => 2,
                        1 => 1,
                        _ => 0,
                    },
                    2 => match xp {
                        0 => 2,
                        1 => 1,
                        _ => 0,
                    },
                    _ => 2,
                };
                if cidx == 0 && (xs > 0 || ys > 0) {
                    c += 3;
                }
                if log2 == 3 {
                    c += if scan_idx == 0 { 9 } else { 15 };
                } else {
                    c += if cidx == 0 { 21 } else { 12 };
                }
                c
            };
            if cidx > 0 {
                sig_ctx += 27;
            }
            s.decision(SIG_COEFF + sig_ctx, sig as u32);
            if sig {
                infer_dc = false;
            }
        }
        // greater1 / greater2 flags
        let mut ctx_set = if i == 0 || cidx > 0 { 0 } else { 2 };
        if prev_c1 == Some(0) {
            ctx_set += 1;
        }
        let mut c1 = 1u32;
        let mut n_g1 = 0;
        let mut first_g1: Option<usize> = None;
        let mut g1_flags = [false; 16];
        for p in (0..16).rev() {
            if lv[p] == 0 || n_g1 >= 8 {
                continue;
            }
            let g1 = lv[p].unsigned_abs() > 1;
            s.decision(GT1 + ctx_set * 4 + c1.min(3) as usize + if cidx > 0 { 16 } else { 0 }, g1 as u32);
            g1_flags[p] = true;
            n_g1 += 1;
            if g1 {
                c1 = 0;
                if first_g1.is_none() {
                    first_g1 = Some(p);
                }
            } else if c1 > 0 {
                c1 += 1;
            }
        }
        if n_g1 > 0 {
            prev_c1 = Some(c1);
        }
        if let Some(p) = first_g1 {
            s.decision(GT2 + ctx_set + if cidx > 0 { 4 } else { 0 }, (lv[p].unsigned_abs() > 2) as u32);
        }
        // signs
        for p in (0..16).rev() {
            if lv[p] != 0 {
                s.bypass((lv[p] < 0) as u32);
            }
        }
        // remaining absolute levels
        let mut num_sig = 0;
        let (mut last_abs, mut last_k) = (0u32, 0u32);
        let mut first_rem = true;
        for p in (0..16).rev() {
            if lv[p] == 0 {
                continue;
            }
            let a = lv[p].unsigned_abs();
            let base = 1 + u32::from(g1_flags[p] && a > 1) + u32::from(first_g1 == Some(p) && a > 2);
            let threshold = if num_sig < 8 { if first_g1 == Some(p) { 3 } else { 2 } } else { 1 };
            if base == threshold {
                let k = if first_rem { 0 } else { (last_k + u32::from(last_abs > 3 * (1 << last_k))).min(4) };
                first_rem = false;
                level_remaining(s, a - base, k);
                last_abs = a;
                last_k = k;
            }
            num_sig += 1;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn last_position_binarization() {
        // prefix → (min value) per 7.4.9.11: (1 << ((p >> 1) − 1)) · (2 + (p & 1)) + suffix
        for v in 0..32u32 {
            let (p, s, n) = last_prefix_suffix(v);
            let back = if p > 3 { (1 << ((p >> 1) - 1)) * (2 + (p & 1)) + s } else { p };
            assert_eq!(back, v, "{v}");
            assert!(s < (1 << n).max(1));
        }
        assert_eq!(last_prefix_suffix(31).0, 9);
    }
}
