//! Field-order detection from the pictures.
//!
//! In an upper-field-first stream the fields follow each other in time as
//! top(n), bottom(n), top(n+1), bottom(n+1), … — so a frame woven from top(n+1) and bottom(n) holds
//! two fields half a frame period apart, while one woven from top(n) and bottom(n+1) holds two
//! fields one and a half periods apart. Wherever something moves, the wider gap combs more.
//!
//! Every pixel gives the difference between the two weaves' comb, capped so a dropout cannot
//! outweigh the picture. Tape noise gives differences of either sign that cancel; motion gives
//! differences of one sign. The answer is how many standard deviations their sum lies from zero
//! (a z-score), so it adapts to the noise and contrast of the material by itself. Before
//! measuring, the pictures are blurred sideways: comb is an up-down alternation, so this keeps it
//! and removes most noise. Progressive material combs much less within its frames than across
//! them, and still pictures do not comb at all: both give no answer.

use crate::{FieldOrder, Plane};

/// The result of [`detect`].
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Detection {
    /// The detected order; None when the pictures give no clear answer (progressive, static or
    /// too few frames).
    pub order: Option<FieldOrder>,
    /// The evidence, in standard deviations: positive for upper field first, negative for lower.
    pub score: f64,
    /// Mean comb of the weaves an upper-first stream would make adjacent (lower = more likely).
    pub upper_first_comb: f64,
    /// The same for a lower-first stream.
    pub lower_first_comb: f64,
    /// Mean comb of the frames as stored. Interlaced frames comb about as much as the better
    /// cross-frame weave (both hold fields half a period apart); progressive frames comb far less
    /// than either.
    pub frame_comb: f64,
}

impl Detection {
    /// The strength of the evidence (the score's size, in standard deviations).
    pub fn confidence(&self) -> f64 {
        if self.score.is_finite() { self.score.abs() } else { 0.0 }
    }
}

/// The smallest score (in standard deviations) that counts as an answer. Neighbouring pixels are
/// not independent (the sideways blur, chroma bleed), so this is far above the textbook 3.
pub const MIN_CONFIDENCE: f64 = 12.0;
/// Below this mean comb per sample the pictures are treated as still.
const STILL: f64 = 1e-6;
/// Frames that comb less than this share of the better cross-frame weave are progressive.
const PROGRESSIVE: f64 = 0.4;
/// The cap on one pixel's comb difference (a 0.1 swing squared).
const CAP: f32 = 1e-2;
/// The bottom lines left out (head-switching noise of tape captures).
const BOTTOM_SKIP: f64 = 0.04;

const NONE: Detection = Detection { order: None, score: 0.0, upper_first_comb: 0.0, lower_first_comb: 0.0, frame_comb: 0.0 };

/// Measurements summed over frame pairs.
#[derive(Clone, Copy, Default)]
struct Sums {
    /// Sum and sum of squares of the capped per-pixel differences (lower-first comb minus
    /// upper-first comb).
    sum: f64,
    sq: f64,
    uf: f64,
    lf: f64,
    fc: f64,
    pairs: usize,
}

impl Sums {
    fn decide(&self) -> Detection {
        if self.pairs == 0 {
            return NONE;
        }
        let n = self.pairs as f64;
        let (uf, lf, fc) = (self.uf / n, self.lf / n, self.fc / n);
        let score = if self.sq > 0.0 { self.sum / self.sq.sqrt() } else { 0.0 };
        let d = Detection { order: None, score, upper_first_comb: uf, lower_first_comb: lf, frame_comb: fc };
        if !uf.is_finite() || !lf.is_finite() || !fc.is_finite() || uf.max(lf) < STILL || fc < PROGRESSIVE * uf.min(lf) || d.confidence() < MIN_CONFIDENCE {
            return d;
        }
        Detection { order: Some(if score > 0.0 { FieldOrder::UpperFirst } else { FieldOrder::LowerFirst }), ..d }
    }
}

/// Detect the field order from consecutive frames (luma planes, in display order).
pub fn detect(frames: &[Plane]) -> Detection {
    measure(frames).decide()
}

fn measure(frames: &[Plane]) -> Sums {
    let smooth: Vec<Plane> = frames.iter().map(smooth_h).collect();
    let mut s = Sums::default();
    for pair in smooth.windows(2) {
        let [a, b] = pair else { continue };
        if !a.same_size(b) || a.h < 8 {
            continue;
        }
        let (sum, sq) = evidence(a, b);
        s.sum += sum;
        s.sq += sq;
        s.uf += comb_of_weave(b, a);
        s.lf += comb_of_weave(a, b);
        s.fc += 0.5 * (comb(a) + comb(b));
        s.pairs += 1;
    }
    s
}

/// Sum and sum of squares of the capped per-pixel comb differences between the lower-first weave
/// (top of `a`, bottom of `b`) and the upper-first weave (top of `b`, bottom of `a`) of
/// consecutive frames `a`, `b`.
fn evidence(a: &Plane, b: &Plane) -> (f64, f64) {
    let h = a.h - ((a.h as f64 * BOTTOM_SKIP) as usize).min(a.h.saturating_sub(3));
    let line = |top: &Plane, bottom: &Plane, y: usize| if y.is_multiple_of(2) { top.row(y).to_vec() } else { bottom.row(y).to_vec() };
    let (mut sum, mut sq) = (0.0f64, 0.0f64);
    for y in 1..h.saturating_sub(1) {
        let (u0, u1, u2) = (line(b, a, y - 1), line(b, a, y), line(b, a, y + 1));
        let (l0, l1, l2) = (line(a, b, y - 1), line(a, b, y), line(a, b, y + 1));
        for x in 0..a.w {
            let c = |p: &[f32], q: &[f32], r: &[f32]| match (p.get(x), q.get(x), r.get(x)) {
                (Some(p), Some(q), Some(r)) => ((q - p) * (q - r)).max(0.0),
                _ => 0.0,
            };
            let (cu, cl) = (c(&u0, &u1, &u2), c(&l0, &l1, &l2));
            if !cu.is_finite() || !cl.is_finite() {
                continue;
            }
            let d = (cl.min(CAP) - cu.min(CAP)) as f64;
            sum += d;
            sq += d * d;
        }
    }
    (sum, sq)
}

/// One answer from several stretches of a clip (each measured with [`detect`]): their evidence is
/// pooled (scores of independent stretches add as sum / √n), comb means averaged over the
/// stretches that move.
pub fn combine(parts: &[Detection]) -> Detection {
    let moving: Vec<&Detection> = parts.iter().filter(|d| d.upper_first_comb.max(d.lower_first_comb) >= STILL).collect();
    if moving.is_empty() {
        return NONE;
    }
    let mut s = Sums::default();
    let mut z = 0.0;
    for d in &moving {
        z += if d.score.is_finite() { d.score } else { 0.0 };
        s.uf += d.upper_first_comb;
        s.lf += d.lower_first_comb;
        s.fc += d.frame_comb;
        s.pairs += 1;
    }
    // a pooled score of `z / √n` is the sum `z / √n` over a unit sum of squares
    s.sum = z / (moving.len() as f64).sqrt();
    s.sq = 1.0;
    s.decide()
}

/// Sideways [1 4 6 4 1] / 16 blur (edges clamped).
fn smooth_h(p: &Plane) -> Plane {
    const K: [f32; 5] = [1.0 / 16.0, 4.0 / 16.0, 6.0 / 16.0, 4.0 / 16.0, 1.0 / 16.0];
    let mut out = p.clone();
    for y in 0..p.h {
        for x in 0..p.w {
            let v: f32 = K.iter().enumerate().map(|(i, k)| k * p.at(x as isize + i as isize - 2, y as isize)).sum();
            if let Some(o) = out.data.get_mut(y * p.w + x) {
                *o = v;
            }
        }
    }
    out
}

/// Mean comb of the frame woven from the even lines of `top` and the odd lines of `bottom`: the
/// positive part of (r[y] − r[y−1]) · (r[y] − r[y+1]), large where lines alternate.
pub fn comb_of_weave(top: &Plane, bottom: &Plane) -> f64 {
    if !top.same_size(bottom) || top.h < 3 || top.w == 0 {
        return 0.0;
    }
    let line = |y: usize| if y.is_multiple_of(2) { top.row(y) } else { bottom.row(y) };
    let mut sum = 0.0f64;
    let mut count = 0usize;
    for y in 1..top.h - 1 {
        let (p, c, q) = (line(y - 1), line(y), line(y + 1));
        for ((a, b), d) in p.iter().zip(c).zip(q) {
            let v = (b - a) * (b - d);
            if v > 0.0 {
                sum += v as f64;
            }
            count += 1;
        }
    }
    if count == 0 { 0.0 } else { sum / count as f64 }
}

/// Mean comb of a frame as stored (both fields of one frame).
pub fn comb(frame: &Plane) -> f64 {
    comb_of_weave(frame, frame)
}
