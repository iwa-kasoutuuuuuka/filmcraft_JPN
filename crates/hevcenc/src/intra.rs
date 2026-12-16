//! Intra sample prediction (8.4.4.2): reference samples with substitution (8.4.4.2.2), [1 2 1]
//! filtering (8.4.4.2.3, no strong smoothing), planar, DC and the 33 angular modes with the
//! luma edge filters. Bit for bit what the decoder computes from the same reconstruction.

use crate::picture::{Plane, available};
use crate::tables::{INTRA_PRED_ANGLE, INV_ANGLE};

pub const PLANAR: u8 = 0;
pub const DC: u8 = 1;
pub const HOR: u8 = 10;
pub const VER: u8 = 26;

/// Reference samples of an `n`×`n` block at (x0, y0) of `plane` (component `cidx`; chroma
/// coordinates for cidx > 0): `left[0]` is p[−1][−1], `left[1 + i]` is p[−1][i] (i < 2n);
/// `top[0]` is p[−1][−1] too, `top[1 + i]` is p[i][−1].
pub struct Refs {
    pub left: [i32; 65],
    pub top: [i32; 65],
}

/// Build the reference samples (8.4.4.2.2): available samples from the reconstruction, the rest
/// substituted. `pic_w` / `pic_h`: luma coded size (availability is decided on luma positions).
pub fn refs(plane: &Plane, cidx: usize, x0: usize, y0: usize, n: usize, pic_w: usize, pic_h: usize) -> Refs {
    let s = if cidx > 0 { 1 } else { 0 }; // chroma → luma coordinate shift
    let (xl, yl) = (x0 << s, y0 << s);
    let avail = |dx: isize, dy: isize| available(xl, yl, (x0 as isize + dx) << s, (y0 as isize + dy) << s, pic_w, pic_h);
    // samples in the order of the substitution search: p[−1][2n−1] up to p[−1][−1], then
    // p[0][−1] .. p[2n−1][−1]
    let total = 4 * n + 1;
    let mut val = [0i32; 129];
    let mut ok = [false; 129];
    for k in 0..total {
        let (dx, dy) = if k < 2 * n + 1 { (-1isize, (2 * n) as isize - 1 - k as isize) } else { ((k - 2 * n - 1) as isize, -1isize) };
        // availability is per block; samples of one 4×4 (luma) block share it, test each
        if avail(dx, dy) {
            ok[k] = true;
            val[k] = plane.at((x0 as isize + dx) as usize, (y0 as isize + dy) as usize) as i32;
        }
    }
    if !ok[..total].iter().any(|&b| b) {
        val[..total].fill(128);
    } else {
        if !ok[0] {
            let first = ok[..total].iter().position(|&b| b).unwrap_or(0);
            val[0] = val[first];
            ok[0] = true;
        }
        for k in 1..total {
            if !ok[k] {
                val[k] = val[k - 1];
            }
        }
    }
    let mut r = Refs { left: [0; 65], top: [0; 65] };
    // left[1 + i] = p[−1][i] = val[2n − 1 − i]; corner = val[2n]
    r.left[0] = val[2 * n];
    r.top[0] = val[2 * n];
    for i in 0..2 * n {
        r.left[1 + i] = val[2 * n - 1 - i];
        r.top[1 + i] = val[2 * n + 1 + i];
    }
    r
}

/// The [1 2 1] filter (8.4.4.2.3) when the mode and size call for it (luma only).
fn filter(r: &Refs, n: usize) -> Refs {
    let mut f = Refs { left: r.left, top: r.top };
    let c = r.left[0];
    f.left[0] = (r.left[1] + 2 * c + r.top[1] + 2) >> 2;
    f.top[0] = f.left[0];
    for i in 0..2 * n - 1 {
        let up = if i == 0 { c } else { r.left[i] };
        f.left[1 + i] = (r.left[2 + i] + 2 * r.left[1 + i] + up + 2) >> 2;
        let lf = if i == 0 { c } else { r.top[i] };
        f.top[1 + i] = (r.top[2 + i] + 2 * r.top[1 + i] + lf + 2) >> 2;
    }
    f
}

fn wants_filter(n: usize, mode: u8) -> bool {
    if mode == DC || n == 4 {
        return false;
    }
    let d = (mode as i32 - 26).abs().min((mode as i32 - 10).abs());
    let thres = match n {
        8 => 7,
        16 => 1,
        _ => 0,
    };
    d > thres
}

/// Predict an `n`×`n` block with `mode` from `r` into `out` (row-major).
pub fn predict(r: &Refs, n: usize, mode: u8, luma: bool, out: &mut [i32]) {
    let filtered;
    let r = if luma && wants_filter(n, mode) {
        filtered = filter(r, n);
        &filtered
    } else {
        r
    };
    let p_left = |y: isize| r.left[(y + 1) as usize]; // p[−1][y], y ≥ −1
    let p_top = |x: isize| r.top[(x + 1) as usize]; // p[x][−1], x ≥ −1
    let log2 = n.trailing_zeros();
    match mode {
        PLANAR => {
            for y in 0..n {
                for x in 0..n {
                    let v = (n - 1 - x) as i32 * p_left(y as isize)
                        + (x + 1) as i32 * p_top(n as isize)
                        + (n - 1 - y) as i32 * p_top(x as isize)
                        + (y + 1) as i32 * p_left(n as isize)
                        + n as i32;
                    out[y * n + x] = v >> (log2 + 1);
                }
            }
        }
        DC => {
            let sum: i32 = (0..n as isize).map(|i| p_top(i) + p_left(i)).sum();
            let dc = (sum + n as i32) >> (log2 + 1);
            out[..n * n].fill(dc);
            if luma && n < 32 {
                out[0] = (p_left(0) + 2 * dc + p_top(0) + 2) >> 2;
                for x in 1..n {
                    out[x] = (p_top(x as isize) + 3 * dc + 2) >> 2;
                }
                for y in 1..n {
                    out[y * n] = (p_left(y as isize) + 3 * dc + 2) >> 2;
                }
            }
        }
        _ => angular(r, n, mode, luma, out),
    }
}

fn angular(r: &Refs, n: usize, mode: u8, luma: bool, out: &mut [i32]) {
    let angle = INTRA_PRED_ANGLE[mode as usize] as i32;
    let vertical = mode >= 18;
    // main (along the prediction direction) and side reference arrays, index 0 = corner
    let (main, side) = if vertical { (&r.top, &r.left) } else { (&r.left, &r.top) };
    // ref[k] for k in −n..=2n, stored at k + n
    let mut refa = [0i32; 3 * 32 + 1];
    let off = n as i32;
    for k in 0..=n as i32 {
        refa[(k + off) as usize] = main[k as usize];
    }
    if angle < 0 {
        let last = (n as i32 * angle) >> 5;
        if last < -1 {
            let inv = INV_ANGLE[(mode as usize).saturating_sub(11).min(14)] as i32;
            for k in last..=-1 {
                let idx = ((k * inv + 128) >> 8).clamp(0, 2 * n as i32);
                refa[(k + off) as usize] = side[idx as usize];
            }
        }
    } else {
        for k in n as i32 + 1..=2 * n as i32 {
            refa[(k + off) as usize] = main[k as usize];
        }
    }
    let at = |k: i32| refa[(k + off).clamp(0, 3 * 32) as usize];
    for j in 0..n {
        // j: position along the prediction direction (y for vertical modes, x for horizontal)
        let pos = (j as i32 + 1) * angle;
        let (idx, fact) = (pos >> 5, pos & 31);
        for i in 0..n {
            let v = if fact != 0 { ((32 - fact) * at(i as i32 + idx + 1) + fact * at(i as i32 + idx + 2) + 16) >> 5 } else { at(i as i32 + idx + 1) };
            if vertical {
                out[j * n + i] = v;
            } else {
                out[i * n + j] = v;
            }
        }
    }
    // edge filters of the pure vertical / horizontal modes (luma, below 32×32)
    if luma && n < 32 {
        let corner = r.left[0];
        if mode == VER {
            for y in 0..n {
                out[y * n] = (r.top[1] + ((r.left[1 + y] - corner) >> 1)).clamp(0, 255);
            }
        } else if mode == HOR {
            for x in 0..n {
                out[x] = (r.left[1] + ((r.top[1 + x] - corner) >> 1)).clamp(0, 255);
            }
        }
    }
}

/// The three most probable modes (8.4.2) from the left and above candidates.
pub fn mpm(cand_a: u8, cand_b: u8) -> [u8; 3] {
    if cand_a == cand_b {
        if cand_a < 2 {
            [PLANAR, DC, VER]
        } else {
            let a = cand_a as u32;
            [cand_a, (2 + ((a + 29) % 32)) as u8, (2 + ((a - 2 + 1) % 32)) as u8]
        }
    } else {
        let c = if cand_a != PLANAR && cand_b != PLANAR {
            PLANAR
        } else if cand_a != DC && cand_b != DC {
            DC
        } else {
            VER
        };
        [cand_a, cand_b, c]
    }
}

/// How a luma mode is coded given the MPM list: `Ok(mpm_idx)` or `Err(rem_intra_luma_pred_mode)`.
pub fn mode_coding(mode: u8, list: [u8; 3]) -> Result<u8, u8> {
    if let Some(i) = list.iter().position(|&m| m == mode) {
        return Ok(i as u8);
    }
    Err(mode - list.iter().filter(|&&m| m < mode).count() as u8)
}

/// scanIdx (7.4.9.11) of an intra transform block of log2 size `log2` (component size).
pub fn scan_idx(mode: u8, log2: u32, cidx: usize) -> usize {
    if log2 == 2 || (log2 == 3 && cidx == 0) {
        match mode {
            6..=14 => 2,
            22..=30 => 1,
            _ => 0,
        }
    } else {
        0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mpm_rules() {
        assert_eq!(mpm(1, 1), [0, 1, 26]);
        assert_eq!(mpm(10, 10), [10, 9, 11]);
        assert_eq!(mpm(2, 2), [2, 33, 3]);
        assert_eq!(mpm(34, 34), [34, 33, 3]);
        assert_eq!(mpm(0, 26), [0, 26, 1]);
        assert_eq!(mpm(5, 7), [5, 7, 0]);
        assert_eq!(mode_coding(7, [5, 7, 0]), Ok(1));
        // rem: 6 minus the candidates below it (0 and 5)
        assert_eq!(mode_coding(6, [5, 7, 0]), Err(4));
        // decoding rem 4 against sorted [0, 5, 7] gives back 6
        let mut m = 4u8;
        for c in [0u8, 5, 7] {
            if m >= c {
                m += 1;
            }
        }
        assert_eq!(m, 6);
    }

    #[test]
    fn unavailable_refs_are_mid_grey() {
        let p = Plane::new(64, 64, 7);
        let r = refs(&p, 0, 0, 0, 8, 64, 64);
        assert!(r.left.iter().take(17).chain(r.top.iter().take(17)).all(|&v| v == 128));
        let mut out = vec![0; 64];
        predict(&r, 8, DC, true, &mut out);
        assert!(out.iter().all(|&v| v == 128));
    }
}
