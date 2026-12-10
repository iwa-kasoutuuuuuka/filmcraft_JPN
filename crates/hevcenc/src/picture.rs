//! Sample planes (8-bit) at the coded size, and the z-scan availability rule (6.4.1).

use crate::params::CTB_LOG2;

/// One 8-bit sample plane.
#[derive(Clone, Debug, Default)]
pub struct Plane {
    pub w: usize,
    pub h: usize,
    pub data: Vec<u8>,
}

impl Plane {
    pub fn new(w: usize, h: usize, fill: u8) -> Self {
        Plane { w, h, data: vec![fill; w.saturating_mul(h)] }
    }

    /// Sample at (x, y), coordinates clamped into the plane (reference picture padding, 8-228).
    #[inline]
    pub fn clamped(&self, x: isize, y: isize) -> u8 {
        let x = x.clamp(0, self.w as isize - 1) as usize;
        let y = y.clamp(0, self.h as isize - 1) as usize;
        self.data.get(y * self.w + x).copied().unwrap_or(0)
    }

    #[inline]
    pub fn at(&self, x: usize, y: usize) -> u8 {
        self.data.get(y * self.w + x).copied().unwrap_or(0)
    }

    /// Copy an `n`×`n` block at (x, y) into `out` (row-major, clamped at the edges).
    pub fn block(&self, x: usize, y: usize, n: usize, out: &mut [u8]) {
        for r in 0..n {
            for c in 0..n {
                if let Some(o) = out.get_mut(r * n + c) {
                    *o = self.clamped((x + c) as isize, (y + r) as isize);
                }
            }
        }
    }

    /// Write an `n`×`n` block at (x, y) (clipped at the plane edge).
    pub fn put_block(&mut self, x: usize, y: usize, n: usize, src: &[u8]) {
        for r in 0..n {
            if y + r >= self.h {
                break;
            }
            for c in 0..n {
                if x + c >= self.w {
                    break;
                }
                if let (Some(o), Some(&v)) = (self.data.get_mut((y + r) * self.w + x + c), src.get(r * n + c)) {
                    *o = v;
                }
            }
        }
    }
}

/// A 4:2:0 picture.
#[derive(Clone, Debug, Default)]
pub struct Picture {
    pub planes: [Plane; 3],
}

impl Picture {
    /// Mid-grey picture of `w`×`h` luma samples (both even).
    pub fn new(w: usize, h: usize) -> Self {
        Picture { planes: [Plane::new(w, h, 128), Plane::new(w / 2, h / 2, 128), Plane::new(w / 2, h / 2, 128)] }
    }

    /// From planar 4:2:0 input of `sw`×`sh` (chroma `⌈sw/2⌉`×`⌈sh/2⌉`), padded to `w`×`h` by
    /// repeating the last row and column. The caller checked the plane lengths.
    #[allow(clippy::too_many_arguments)]
    pub fn from_input(y: &[u8], u: &[u8], v: &[u8], y_stride: usize, uv_stride: usize, sw: usize, sh: usize, w: usize, h: usize) -> Self {
        let mut p = Picture::new(w, h);
        let (scw, sch) = (sw.div_ceil(2), sh.div_ceil(2));
        let fill = |dst: &mut Plane, src: &[u8], stride: usize, sw: usize, sh: usize| {
            for r in 0..dst.h {
                let sr = r.min(sh.saturating_sub(1));
                for c in 0..dst.w {
                    let sc = c.min(sw.saturating_sub(1));
                    dst.data[r * dst.w + c] = src.get(sr * stride + sc).copied().unwrap_or(128);
                }
            }
        };
        let [py, pu, pv] = &mut p.planes;
        fill(py, y, y_stride, sw, sh);
        fill(pu, u, uv_stride, scw, sch);
        fill(pv, v, uv_stride, scw, sch);
        p
    }
}

/// z-scan order address of the 4×4 block holding luma sample (x, y) (6.5.2 at minimum transform
/// block granularity, CTBs in raster order: one slice, no tiles).
#[inline]
pub fn zscan(x: usize, y: usize, width_ctbs: usize) -> usize {
    let ctb = (y >> CTB_LOG2) * width_ctbs + (x >> CTB_LOG2);
    let (bx, by) = ((x >> 2) & 7, (y >> 2) & 7);
    let mut m = 0;
    for i in 0..3 {
        m |= ((bx >> i) & 1) << (2 * i);
        m |= ((by >> i) & 1) << (2 * i + 1);
    }
    (ctb << 6) | m
}

/// 6.4.1: whether the block at luma (xn, yn) is available to the block at (xc, yc): inside the
/// picture and earlier in z-scan order.
#[inline]
pub fn available(xc: usize, yc: usize, xn: isize, yn: isize, pic_w: usize, pic_h: usize) -> bool {
    if xn < 0 || yn < 0 || xn as usize >= pic_w || yn as usize >= pic_h {
        return false;
    }
    let wc = pic_w.div_ceil(1 << CTB_LOG2);
    zscan(xn as usize, yn as usize, wc) < zscan(xc, yc, wc)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn z_order() {
        // within a CTB: (4,0) after (0,0), (0,4) after (4,0); next CTB after the whole first one
        let w = 2;
        assert!(zscan(0, 0, w) < zscan(4, 0, w));
        assert!(zscan(4, 0, w) < zscan(0, 4, w));
        assert!(zscan(28, 28, w) < zscan(32, 0, w));
        assert!(zscan(32, 0, w) < zscan(0, 32, w));
        // the above-right 16×16 of a block is coded before it, the below-left after
        assert!(available(0, 16, 16, 15, 64, 64));
        assert!(!available(16, 0, 15, 16, 64, 64));
        assert!(!available(0, 0, -1, 0, 64, 64));
    }
}
