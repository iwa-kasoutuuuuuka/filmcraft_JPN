//! Forward DCT and quantisation (the encoder's own choice), and the normative scaling (8.6.3) and
//! inverse DCT (8.6.4.2) that the decoder runs, so the reconstruction matches it bit for bit.
//! 8-bit samples only; no DST (the encoder never codes 4×4 luma transform blocks).

use crate::tables::{LEVEL_SCALE, QUANT_SCALE, TRANS_MATRIX};

/// Bit depth of the samples.
const BIT_DEPTH: i32 = 8;

/// Forward DCT of an `n`×`n` residual block (row-major) into `out`: the transposed matrix product
/// with the scaling that leaves coefficients at the range the quantiser expects
/// (first stage shift log2(n) − 1 + BitDepth − 8, second log2(n) + 6).
pub fn forward(res: &[i32], n: usize, out: &mut [i32]) {
    let log2 = n.trailing_zeros() as i32;
    let step = 32 / n.max(1);
    let (s1, s2) = (log2 - 1 + BIT_DEPTH - 8, log2 + 6);
    let mut tmp = [0i32; 32 * 32];
    // rows: tmp[y][k] = sum_x M[k][x] · r[y][x]
    for y in 0..n {
        let row = &res[y * n..y * n + n];
        for k in 0..n {
            let basis = &TRANS_MATRIX[k * step];
            let s: i64 = row.iter().zip(basis.iter()).map(|(&r, &m)| r as i64 * m as i64).sum();
            tmp[y * n + k] = ((s + (1 << s1 >> 1)) >> s1) as i32;
        }
    }
    // columns: out[k][x] = sum_y M[k][y] · tmp[y][x]
    for k in 0..n {
        let basis = &TRANS_MATRIX[k * step];
        for x in 0..n {
            let mut s = 0i64;
            for y in 0..n {
                s += basis[y] as i64 * tmp[y * n + x] as i64;
            }
            out[k * n + x] = ((s + (1 << (s2 - 1))) >> s2) as i32;
        }
    }
}

/// Quantise coefficients to levels at `qp` with a dead-zone rounding offset (`intra`: 1/3,
/// inter: 1/6). Returns the number of non-zero levels.
pub fn quantize(coef: &[i32], n: usize, qp: i32, intra: bool, levels: &mut [i32]) -> usize {
    let log2 = n.trailing_zeros() as i32;
    let qp = qp.clamp(0, 51);
    let transform_shift = 15 - BIT_DEPTH - log2;
    let qbits = 14 + qp / 6 + transform_shift;
    let scale = QUANT_SCALE[(qp % 6) as usize] as i64;
    let offset = (if intra { 171i64 } else { 85 }) << (qbits - 9);
    let mut nz = 0;
    for (l, &c) in levels.iter_mut().zip(coef.iter()).take(n * n) {
        let a = ((c.unsigned_abs() as i64 * scale + offset) >> qbits).min(32767) as i32;
        *l = if c < 0 { -a } else { a };
        nz += usize::from(a != 0);
    }
    nz
}

/// The scaling process (8.6.3, flat scaling, m = 16): levels → coefficients `d`.
pub fn dequantize(levels: &[i32], n: usize, qp: i32, out: &mut [i32]) {
    let log2 = n.trailing_zeros() as i32;
    let qp = qp.clamp(0, 51);
    let bd_shift = BIT_DEPTH + log2 + 10 - 15;
    let scale = 16 * LEVEL_SCALE[(qp % 6) as usize] as i64;
    let round = 1i64 << (bd_shift - 1);
    for (o, &l) in out.iter_mut().zip(levels.iter()).take(n * n) {
        let v = ((l as i64 * scale) << (qp / 6)) + round;
        *o = (v >> bd_shift).clamp(-32768, 32767) as i32;
    }
}

/// Inverse DCT (8.6.4.2) of `c` in place, giving residuals (bdShift = 20 − BitDepth).
pub fn inverse(c: &mut [i32], n: usize) {
    let bd_shift = (20 - BIT_DEPTH) as u32;
    match n {
        4 => inverse_n::<4>(c, bd_shift),
        8 => inverse_n::<8>(c, bd_shift),
        16 => inverse_n::<16>(c, bd_shift),
        _ => inverse_n::<32>(c, bd_shift),
    }
}

fn inverse_n<const N: usize>(c: &mut [i32], bd_shift: u32) {
    if c.len() < N * N {
        return;
    }
    let step = 32 / N;
    let basis = |j: usize| -> &[i8] { &TRANS_MATRIX[j * step][..N] };
    // first stage (columns), intermediate clipped to 16 bits; stored transposed
    let mut col = [[0i32; N]; N];
    for (x, acc) in col.iter_mut().enumerate() {
        for j in 0..N {
            let d = c[j * N + x];
            if d != 0 {
                for (a, &m) in acc.iter_mut().zip(basis(j)) {
                    *a += m as i32 * d;
                }
            }
        }
        for a in acc.iter_mut() {
            *a = ((*a + 64) >> 7).clamp(-32768, 32767);
        }
    }
    let round = 1 << (bd_shift - 1);
    for y in 0..N {
        let mut out = [round; N];
        for (j, g) in col.iter().enumerate() {
            let g = g[y];
            if g != 0 {
                for (o, &m) in out.iter_mut().zip(basis(j)) {
                    *o += m as i32 * g;
                }
            }
        }
        for (r, o) in c[y * N..y * N + N].iter_mut().zip(out) {
            *r = o >> bd_shift;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// forward → (no quantisation: qp 4 has a unit step) → inverse returns the residual closely.
    #[test]
    fn forward_inverse_roundtrip() {
        let mut seed = 7u32;
        for &n in &[4usize, 8, 16, 32] {
            let res: Vec<i32> = (0..n * n)
                .map(|_| {
                    seed = seed.wrapping_mul(1_103_515_245).wrapping_add(12_345);
                    ((seed >> 16) % 511) as i32 - 255
                })
                .collect();
            let mut coef = vec![0i32; n * n];
            forward(&res, n, &mut coef);
            let mut lv = vec![0i32; n * n];
            quantize(&coef, n, 4, true, &mut lv);
            let mut d = vec![0i32; n * n];
            dequantize(&lv, n, 4, &mut d);
            inverse(&mut d, n);
            let err: i32 = res.iter().zip(&d).map(|(a, b)| (a - b).abs()).max().unwrap();
            assert!(err <= 4, "n {n}: max error {err}");
        }
    }

    #[test]
    fn quantisation_steps_with_qp() {
        let n = 8;
        let res = vec![40i32; n * n];
        let mut coef = vec![0; n * n];
        forward(&res, n, &mut coef);
        let mut a = vec![0; n * n];
        let mut b = vec![0; n * n];
        quantize(&coef, n, 22, true, &mut a);
        quantize(&coef, n, 28, true, &mut b);
        // six QP steps halve the level
        assert!((a[0] - 2 * b[0]).abs() <= 1, "{} {}", a[0], b[0]);
        assert!(a[1..].iter().all(|&v| v == 0), "flat block: DC only");
    }
}
