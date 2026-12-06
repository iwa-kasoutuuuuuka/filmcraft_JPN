//! Field-order detection from the pictures.
//!
//! In an upper-field-first stream the fields follow each other in time as
//! top(n), bottom(n), top(n+1), bottom(n+1), … — so a frame woven from top(n+1) and bottom(n) holds
//! two fields half a frame period apart, while one woven from top(n) and bottom(n+1) holds two
//! fields one and a half periods apart. Wherever something moves, the wider gap combs more. The
//! order whose cross-frame weave combs less is the true one. Progressive material combs much less
//! within its frames than across them, and still pictures do not comb at all: both give no answer.

use crate::{FieldOrder, Plane};

/// The result of [`detect`].
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Detection {
    /// The detected order; None when the pictures give no clear answer (progressive, static or
    /// too few frames).
    pub order: Option<FieldOrder>,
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
    /// How much more one order combs than the other (1 = no difference).
    pub fn confidence(&self) -> f64 {
        let (a, b) = (self.upper_first_comb, self.lower_first_comb);
        let lo = a.min(b);
        if lo <= 0.0 { if a.max(b) > 0.0 { f64::INFINITY } else { 1.0 } } else { a.max(b) / lo }
    }
}

/// The smallest ratio between the two comb sums that counts as an answer.
pub const MIN_CONFIDENCE: f64 = 1.2;
/// Below this mean comb per sample the pictures are treated as still.
const STILL: f64 = 1e-6;
/// Frames that comb less than this share of the better cross-frame weave are progressive.
const PROGRESSIVE: f64 = 0.4;

const NONE: Detection = Detection { order: None, upper_first_comb: 0.0, lower_first_comb: 0.0, frame_comb: 0.0 };

/// The order the comb means point to, if they are clear.
fn decide(uf: f64, lf: f64, fc: f64) -> Detection {
    let d = Detection { order: None, upper_first_comb: uf, lower_first_comb: lf, frame_comb: fc };
    if !uf.is_finite() || !lf.is_finite() || !fc.is_finite() || uf.max(lf) < STILL || fc < PROGRESSIVE * uf.min(lf) || d.confidence() < MIN_CONFIDENCE {
        return d;
    }
    Detection { order: Some(if uf < lf { FieldOrder::UpperFirst } else { FieldOrder::LowerFirst }), ..d }
}

/// Detect the field order from consecutive frames (luma planes, in display order).
pub fn detect(frames: &[Plane]) -> Detection {
    let (mut uf, mut lf, mut fc, mut n) = (0.0, 0.0, 0.0, 0usize);
    for pair in frames.windows(2) {
        let [a, b] = pair else { continue };
        if !a.same_size(b) || a.h < 4 {
            continue;
        }
        uf += comb_of_weave(b, a);
        lf += comb_of_weave(a, b);
        fc += 0.5 * (comb(a) + comb(b));
        n += 1;
    }
    if n == 0 {
        return NONE;
    }
    let n = n as f64;
    decide(uf / n, lf / n, fc / n)
}

/// One answer from several stretches of a clip (each measured with [`detect`]): the comb means
/// are averaged, so a long still stretch does not outvote a short moving one.
pub fn combine(parts: &[Detection]) -> Detection {
    let moving: Vec<&Detection> = parts.iter().filter(|d| d.upper_first_comb.max(d.lower_first_comb) >= STILL).collect();
    if moving.is_empty() {
        return NONE;
    }
    let n = moving.len() as f64;
    let mean = |f: fn(&Detection) -> f64| moving.iter().map(|d| f(d)).sum::<f64>() / n;
    decide(mean(|d| d.upper_first_comb), mean(|d| d.lower_first_comb), mean(|d| d.frame_comb))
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
