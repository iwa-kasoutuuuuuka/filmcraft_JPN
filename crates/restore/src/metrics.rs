//! Image-quality metrics against a reference.

use crate::{Plane, YuvPlanes};

/// Mean squared error; None when the sizes differ or the planes are empty.
pub fn mse(a: &Plane, b: &Plane) -> Option<f64> {
    if !a.same_size(b) || a.data.is_empty() {
        return None;
    }
    let s: f64 = a.data.iter().zip(&b.data).map(|(x, y)| ((x - y) as f64).powi(2)).filter(|v| v.is_finite()).sum();
    Some(s / a.data.len() as f64)
}

/// Peak signal-to-noise ratio in dB for a peak of 1.0 (100 dB for identical planes; 0 when the
/// sizes differ).
pub fn psnr(a: &Plane, b: &Plane) -> f64 {
    match mse(a, b) {
        None => 0.0,
        Some(m) if m <= 1e-10 => 100.0,
        Some(m) => -10.0 * m.log10(),
    }
}

/// PSNR of the three planes weighted 4:1:1 (luma counts most).
pub fn psnr_yuv(a: &YuvPlanes, b: &YuvPlanes) -> f64 {
    (4.0 * psnr(&a.y, &b.y) + psnr(&a.u, &b.u) + psnr(&a.v, &b.v)) / 6.0
}

/// Mean structural similarity over 8 × 8 windows (step 4), constants for a peak of 1.0. 1 means
/// identical; 0 when the sizes differ or the planes are smaller than one window.
pub fn ssim(a: &Plane, b: &Plane) -> f64 {
    const N: usize = 8;
    const STEP: usize = 4;
    if !a.same_size(b) || a.w < N || a.h < N {
        return 0.0;
    }
    let (c1, c2) = (0.01f64.powi(2), 0.03f64.powi(2));
    let (mut total, mut count) = (0.0, 0usize);
    let mut y = 0;
    while y + N <= a.h {
        let mut x = 0;
        while x + N <= a.w {
            let (mut sa, mut sb, mut saa, mut sbb, mut sab) = (0.0f64, 0.0, 0.0, 0.0, 0.0);
            for j in y..y + N {
                let (ra, rb) = (a.row(j), b.row(j));
                for (&p, &q) in ra.get(x..x + N).unwrap_or(&[]).iter().zip(rb.get(x..x + N).unwrap_or(&[])) {
                    let (p, q) = (p as f64, q as f64);
                    sa += p;
                    sb += q;
                    saa += p * p;
                    sbb += q * q;
                    sab += p * q;
                }
            }
            let n = (N * N) as f64;
            let (ma, mb) = (sa / n, sb / n);
            let (va, vb, cov) = (saa / n - ma * ma, sbb / n - mb * mb, sab / n - ma * mb);
            let s = ((2.0 * ma * mb + c1) * (2.0 * cov + c2)) / ((ma * ma + mb * mb + c1) * (va + vb + c2));
            if s.is_finite() {
                total += s;
                count += 1;
            }
            x += STEP;
        }
        y += STEP;
    }
    if count == 0 { 0.0 } else { total / count as f64 }
}
