//! One channel of a picture as f32 code values.

/// A single channel, row-major, `w * h` samples (code values, nominally 0..1).
#[derive(Clone, Debug, PartialEq)]
pub struct Plane {
    pub w: usize,
    pub h: usize,
    pub data: Vec<f32>,
}

impl Plane {
    /// A plane of one value. Sizes are capped so a hostile size cannot exhaust memory.
    pub fn filled(w: usize, h: usize, v: f32) -> Plane {
        let (w, h) = cap(w, h);
        Plane { w, h, data: vec![v; w * h] }
    }
    pub fn new(w: usize, h: usize) -> Plane {
        Plane::filled(w, h, 0.0)
    }
    /// A plane from samples; None when the length does not match the size.
    pub fn from_vec(w: usize, h: usize, data: Vec<f32>) -> Option<Plane> {
        (w.checked_mul(h) == Some(data.len())).then_some(Plane { w, h, data })
    }
    pub fn is_empty(&self) -> bool {
        self.w == 0 || self.h == 0
    }
    pub fn same_size(&self, o: &Plane) -> bool {
        self.w == o.w && self.h == o.h && self.data.len() == o.data.len()
    }
    /// The sample at (x, y), clamped to the edges (0 for an empty plane).
    #[inline]
    pub fn at(&self, x: isize, y: isize) -> f32 {
        if self.is_empty() {
            return 0.0;
        }
        let x = x.clamp(0, self.w as isize - 1) as usize;
        let y = y.clamp(0, self.h as isize - 1) as usize;
        self.data.get(y * self.w + x).copied().unwrap_or(0.0)
    }
    /// Row `y` (empty when out of range).
    #[inline]
    pub fn row(&self, y: usize) -> &[f32] {
        let s = y.saturating_mul(self.w);
        self.data.get(s..s.saturating_add(self.w)).unwrap_or(&[])
    }
    /// Bilinear sample at a fractional position (clamped).
    pub fn sample(&self, x: f32, y: f32) -> f32 {
        if !x.is_finite() || !y.is_finite() {
            return self.at(0, 0);
        }
        let (x0, y0) = (x.floor(), y.floor());
        let (fx, fy) = (x - x0, y - y0);
        let (xi, yi) = (x0 as isize, y0 as isize);
        let a = self.at(xi, yi) * (1.0 - fx) + self.at(xi + 1, yi) * fx;
        let b = self.at(xi, yi + 1) * (1.0 - fx) + self.at(xi + 1, yi + 1) * fx;
        a * (1.0 - fy) + b * fy
    }
}

/// The largest plane accepted (64 Mi samples, e.g. 8192 × 8192).
pub(crate) const MAX_SAMPLES: usize = 1 << 26;

fn cap(w: usize, h: usize) -> (usize, usize) {
    if w.checked_mul(h).is_some_and(|n| n <= MAX_SAMPLES) { (w, h) } else { (0, 0) }
}

/// A Y'CbCr picture as three planes; the chroma planes may be subsampled.
#[derive(Clone, Debug, PartialEq)]
pub struct YuvPlanes {
    pub y: Plane,
    pub u: Plane,
    pub v: Plane,
}

impl YuvPlanes {
    /// A 4:4:4 picture of one colour.
    pub fn filled(w: usize, h: usize, yuv: [f32; 3]) -> YuvPlanes {
        YuvPlanes { y: Plane::filled(w, h, yuv[0]), u: Plane::filled(w, h, yuv[1]), v: Plane::filled(w, h, yuv[2]) }
    }
    pub fn planes(&self) -> [&Plane; 3] {
        [&self.y, &self.u, &self.v]
    }
    pub fn planes_mut(&mut self) -> [&mut Plane; 3] {
        [&mut self.y, &mut self.u, &mut self.v]
    }
    /// Apply `f` to each plane, keeping the structure.
    pub fn map(&self, mut f: impl FnMut(&Plane) -> Plane) -> YuvPlanes {
        YuvPlanes { y: f(&self.y), u: f(&self.u), v: f(&self.v) }
    }
}
