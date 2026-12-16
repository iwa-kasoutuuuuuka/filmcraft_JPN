//! A deterministic model of VHS damage.
//!
//! Every step takes a seeded [`Rng`], so a test that degrades a picture gets the same damage on
//! every run and platform. The steps model what an analogue capture of a worn tape shows:
//!
//! | Step | What it models |
//! |---|---|
//! | [`interlace`] | two fields per frame, captured half a frame period apart |
//! | [`soften_luma`] | the ~3 MHz luma bandwidth of VHS (soft horizontal detail) |
//! | [`chroma_bleed`] | the ~0.5 MHz colour-under bandwidth (colour smeared sideways) |
//! | [`chroma_shift`] | chroma delay: colour offset from the luma edges |
//! | [`noise`] | luma and (stronger, lower-frequency) chroma noise |
//! | [`dropouts`] | oxide loss: bright horizontal streaks with a decaying tail |
//! | [`line_jitter`] | time-base error: each line shifted sideways by a slowly wandering amount |
//! | [`head_switch`] | head-switching noise: the bottom lines torn sideways |
//! | [`dot_crawl`] | composite cross-luma: a fine checker on colour edges that flips every frame |
//! | [`levels`] | a capture card set to the wrong range: luma black and white off 16 / 235 |
//! | [`flicker`] | brightness pumping: every frame's luma gain off by a random amount |

use crate::{FieldOrder, Plane, YuvPlanes};

/// SplitMix64: a small, fast, seedable generator (deterministic everywhere).
#[derive(Clone, Debug)]
pub struct Rng(u64);

impl Rng {
    pub fn new(seed: u64) -> Rng {
        Rng(seed ^ 0x9E37_79B9_7F4A_7C15)
    }
    pub fn next_u64(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }
    /// Uniform in [0, 1).
    pub fn unit(&mut self) -> f32 {
        (self.next_u64() >> 40) as f32 / (1u64 << 24) as f32
    }
    /// Uniform integer in [0, n) (0 when n is 0).
    pub fn below(&mut self, n: usize) -> usize {
        if n == 0 { 0 } else { (self.next_u64() % n as u64) as usize }
    }
    /// Standard normal (Box–Muller).
    pub fn gauss(&mut self) -> f32 {
        let u1 = self.unit().max(1e-7);
        let u2 = self.unit();
        (-2.0 * u1.ln()).sqrt() * (std::f32::consts::TAU * u2).cos()
    }
}

/// Interlaced frames from field-rate pictures: frame `i` takes its first field's lines from
/// picture `2i` and its second field's lines from picture `2i + 1` (an odd last picture is
/// dropped). Pictures of different sizes end the sequence.
pub fn interlace(fields: &[YuvPlanes], order: FieldOrder) -> Vec<YuvPlanes> {
    let first = order.first();
    fields
        .as_chunks::<2>()
        .0
        .iter()
        .map_while(|[a, b]| {
            let weave = |pa: &Plane, pb: &Plane| -> Option<Plane> {
                if !pa.same_size(pb) {
                    return None;
                }
                let mut out = pa.clone();
                for y in 0..pa.h {
                    if first.owns(y) {
                        continue;
                    }
                    let src = pb.row(y);
                    if let Some(dst) = out.data.get_mut(y * pa.w..(y + 1) * pa.w)
                        && src.len() == dst.len()
                    {
                        dst.copy_from_slice(src);
                    }
                }
                Some(out)
            };
            Some(YuvPlanes { y: weave(&a.y, &b.y)?, u: weave(&a.u, &b.u)?, v: weave(&a.v, &b.v)? })
        })
        .collect()
}

/// Horizontal Gaussian blur of `sigma` pixels (radius 3σ, capped at 32).
pub fn blur_h(p: &Plane, sigma: f32) -> Plane {
    if sigma.is_nan() || sigma <= 0.05 || p.is_empty() {
        return p.clone();
    }
    let r = ((3.0 * sigma).ceil() as isize).clamp(1, 32);
    let k: Vec<f32> = (-r..=r).map(|i| (-(i * i) as f32 / (2.0 * sigma * sigma)).exp()).collect();
    let ks: f32 = k.iter().sum();
    let mut out = p.clone();
    for y in 0..p.h {
        for x in 0..p.w {
            let s: f32 = (-r..=r).zip(&k).map(|(i, w)| p.at(x as isize + i, y as isize) * w).sum();
            if let Some(o) = out.data.get_mut(y * p.w + x) {
                *o = s / ks;
            }
        }
    }
    out
}

/// Soft luma: horizontal blur of the Y plane.
pub fn soften_luma(f: &mut YuvPlanes, sigma: f32) {
    f.y = blur_h(&f.y, sigma);
}

/// Chroma bleed: wide horizontal blur of the chroma planes.
pub fn chroma_bleed(f: &mut YuvPlanes, sigma: f32) {
    f.u = blur_h(&f.u, sigma);
    f.v = blur_h(&f.v, sigma);
}

/// Shift a plane by (dx, dy) pixels (positive = right / down), bilinear, edges clamped.
pub fn shift(p: &Plane, dx: f32, dy: f32) -> Plane {
    let mut out = p.clone();
    for y in 0..p.h {
        for x in 0..p.w {
            if let Some(o) = out.data.get_mut(y * p.w + x) {
                *o = p.sample(x as f32 - dx, y as f32 - dy);
            }
        }
    }
    out
}

/// Chroma delay: the chroma planes shifted by (dx, dy) chroma pixels.
pub fn chroma_shift(f: &mut YuvPlanes, dx: f32, dy: f32) {
    f.u = shift(&f.u, dx, dy);
    f.v = shift(&f.v, dx, dy);
}

/// Gaussian noise of `sigma_y` on luma and `sigma_c` on chroma; chroma noise is smeared
/// horizontally (it comes through the narrow colour-under channel).
pub fn noise(f: &mut YuvPlanes, sigma_y: f32, sigma_c: f32, rng: &mut Rng) {
    for v in &mut f.y.data {
        *v += sigma_y * rng.gauss();
    }
    for p in [&mut f.u, &mut f.v] {
        let mut n = Plane::new(p.w, p.h);
        for v in &mut n.data {
            *v = rng.gauss();
        }
        let n = blur_h(&n, 1.5);
        // (blurring lowers the variance; 1.9 brings it back near sigma_c)
        for (v, d) in p.data.iter_mut().zip(&n.data) {
            *v += sigma_c * 1.9 * d;
        }
    }
}

/// `count` dropouts: bright streaks 10–120 pixels long on random lines, fading into a tail.
pub fn dropouts(f: &mut YuvPlanes, count: usize, rng: &mut Rng) {
    let (w, h) = (f.y.w, f.y.h);
    if w == 0 || h == 0 {
        return;
    }
    for _ in 0..count.min(10_000) {
        let y = rng.below(h);
        let x0 = rng.below(w);
        let len = 10 + rng.below(110);
        let peak = 0.85 + 0.15 * rng.unit();
        for i in 0..len {
            let x = x0 + i;
            if x >= w {
                break;
            }
            // full white for the first third, then an exponential tail
            let k = if i < len / 3 { 1.0 } else { (-((i - len / 3) as f32) / (len as f32 / 6.0)).exp() };
            if let Some(v) = f.y.data.get_mut(y * w + x) {
                *v = *v * (1.0 - k) + peak * k;
            }
        }
    }
}

/// Time-base error: line `y` is shifted sideways by a smooth random walk of amplitude `amp`
/// pixels.
pub fn line_jitter(f: &mut YuvPlanes, amp: f32, rng: &mut Rng) -> Vec<f32> {
    let h = f.y.h;
    let mut offs = Vec::with_capacity(h);
    let mut o = 0.0f32;
    for _ in 0..h {
        o = 0.85 * o + 0.15 * amp * 2.5 * rng.gauss();
        offs.push(o.clamp(-4.0 * amp.abs(), 4.0 * amp.abs()));
    }
    let shift_rows = |p: &mut Plane, scale_y: usize, scale_x: f32| {
        let src = p.clone();
        for y in 0..p.h {
            let d = offs.get(y * scale_y).copied().unwrap_or(0.0) * scale_x;
            for x in 0..p.w {
                if let Some(v) = p.data.get_mut(y * p.w + x) {
                    *v = src.sample(x as f32 - d, y as f32);
                }
            }
        }
    };
    let sy = f.y.h.checked_div(f.u.h).unwrap_or(1).max(1);
    let sx = if f.y.w > 0 { f.u.w as f32 / f.y.w as f32 } else { 1.0 };
    shift_rows(&mut f.y, 1, 1.0);
    shift_rows(&mut f.u, sy, sx);
    shift_rows(&mut f.v, sy, sx);
    offs
}

/// Head-switching noise: the bottom `lines` lines torn sideways (more towards the bottom) with
/// noise added.
pub fn head_switch(f: &mut YuvPlanes, lines: usize, rng: &mut Rng) {
    let (w, h) = (f.y.w, f.y.h);
    let lines = lines.min(h);
    if lines == 0 || w == 0 {
        return;
    }
    let tear = 0.03 * w as f32 + 0.05 * w as f32 * rng.unit();
    let src = f.y.clone();
    for y in h - lines..h {
        let k = (y + 1 - (h - lines)) as f32 / lines as f32;
        for x in 0..w {
            if let Some(v) = f.y.data.get_mut(y * w + x) {
                *v = src.sample(x as f32 - tear * k, y as f32) + 0.08 * rng.gauss();
            }
        }
    }
}

/// Dot crawl: a fine luma checker of `amount` on chroma edges; its phase flips every frame.
pub fn dot_crawl(f: &mut YuvPlanes, amount: f32, frame: usize) {
    if f.u.is_empty() || f.y.is_empty() {
        return;
    }
    let (sx, sy) = (f.u.w as f32 / f.y.w as f32, f.u.h as f32 / f.y.h as f32);
    let (w, h) = (f.y.w, f.y.h);
    for y in 0..h {
        for x in 0..w {
            let (cx, cy) = (x as f32 * sx, y as f32 * sy);
            let g = (f.u.sample(cx + 1.0, cy) - f.u.sample(cx - 1.0, cy)).abs() + (f.v.sample(cx + 1.0, cy) - f.v.sample(cx - 1.0, cy)).abs();
            let s = if (x + y + frame).is_multiple_of(2) { 1.0 } else { -1.0 };
            if let Some(v) = f.y.data.get_mut(y * w + x) {
                *v += amount * s * g.min(1.0);
            }
        }
    }
}

/// Wrong capture range: luma black (16) and white (235) moved to `black` and `white` (code
/// values, 0..1).
pub fn levels(f: &mut YuvPlanes, black: f32, white: f32) {
    use crate::vhs::{BLACK, WHITE};
    let gain = (white - black) / (WHITE - BLACK);
    for v in &mut f.y.data {
        *v = black + (*v - BLACK) * gain;
    }
}

/// Brightness flicker: luma above black scaled by `gain` (1 = unchanged).
pub fn flicker(f: &mut YuvPlanes, gain: f32) {
    use crate::vhs::BLACK;
    for v in &mut f.y.data {
        *v = BLACK + (*v - BLACK) * gain;
    }
}

/// How hard to degrade.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Vhs {
    pub luma_sigma: f32,
    pub bleed_sigma: f32,
    pub chroma_dx: f32,
    pub chroma_dy: f32,
    pub noise_y: f32,
    pub noise_c: f32,
    pub dropouts: usize,
    pub jitter: f32,
    pub head_switch_lines: usize,
    pub dot_crawl: f32,
    /// The capture's luma black and white (code values); 16 / 235 = right.
    pub black: f32,
    pub white: f32,
    /// Standard deviation of the per-frame luma gain (0 = no flicker).
    pub flicker: f32,
}

impl Default for Vhs {
    /// A worn but watchable SP tape.
    fn default() -> Self {
        Vhs {
            luma_sigma: 0.8,
            bleed_sigma: 2.5,
            chroma_dx: 2.0,
            chroma_dy: 0.0,
            noise_y: 0.02,
            noise_c: 0.03,
            dropouts: 3,
            jitter: 0.6,
            head_switch_lines: 6,
            dot_crawl: 0.04,
            black: crate::vhs::BLACK,
            white: crate::vhs::WHITE,
            flicker: 0.0,
        }
    }
}

impl Vhs {
    /// Everything off (for tests that isolate one defect).
    pub const CLEAN: Vhs = Vhs {
        luma_sigma: 0.0,
        bleed_sigma: 0.0,
        chroma_dx: 0.0,
        chroma_dy: 0.0,
        noise_y: 0.0,
        noise_c: 0.0,
        dropouts: 0,
        jitter: 0.0,
        head_switch_lines: 0,
        dot_crawl: 0.0,
        black: crate::vhs::BLACK,
        white: crate::vhs::WHITE,
        flicker: 0.0,
    };

    /// Degrade one (already interlaced) frame, number `index` of its sequence.
    pub fn apply(&self, f: &mut YuvPlanes, index: usize, rng: &mut Rng) {
        soften_luma(f, self.luma_sigma);
        chroma_bleed(f, self.bleed_sigma);
        if self.chroma_dx != 0.0 || self.chroma_dy != 0.0 {
            chroma_shift(f, self.chroma_dx, self.chroma_dy);
        }
        if self.dot_crawl > 0.0 {
            dot_crawl(f, self.dot_crawl, index);
        }
        if self.jitter > 0.0 {
            line_jitter(f, self.jitter, rng);
        }
        if self.noise_y > 0.0 || self.noise_c > 0.0 {
            noise(f, self.noise_y, self.noise_c, rng);
        }
        dropouts(f, self.dropouts, rng);
        head_switch(f, self.head_switch_lines, rng);
        if self.black != crate::vhs::BLACK || self.white != crate::vhs::WHITE {
            levels(f, self.black, self.white);
        }
        if self.flicker > 0.0 {
            flicker(f, (1.0 + self.flicker * rng.gauss()).clamp(0.5, 1.5));
        }
    }

    /// Interlace field-rate pictures and degrade every frame (deterministic for a seed).
    pub fn capture(&self, fields: &[YuvPlanes], order: FieldOrder, seed: u64) -> Vec<YuvPlanes> {
        let mut rng = Rng::new(seed);
        let mut frames = interlace(fields, order);
        for (i, f) in frames.iter_mut().enumerate() {
            self.apply(f, i, &mut rng);
        }
        frames
    }
}
