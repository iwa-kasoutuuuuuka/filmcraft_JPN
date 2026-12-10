//! Dropouts: where the tape lost its oxide the picture shows a bright (sometimes dark) streak on
//! one line, often with a tail that fades to the right.
//!
//! A pixel is a dropout candidate when it lies clearly outside both the same field's lines above
//! and below it (two lines away, so the other field's motion does not count) **and** outside the
//! same pixel of the frames before and after. A streak must run at least [`MIN_RUN`] pixels along
//! the line, which spares thin details: a still thin line is in the neighbouring frames too, a
//! moving one is rarely that long and that far outside its surroundings on every side.
//!
//! The streak, its fading tail and one pixel either side are filled from the frames before and
//! after where they agree (a still part of the picture), otherwise from the same field's lines
//! above and below. The chroma under the streak is filled the same way.

use crate::{Plane, YuvPlanes};

/// The shortest streak (pixels) taken for a dropout.
pub const MIN_RUN: usize = 6;

/// How far outside its surroundings a pixel must lie to be a candidate, for luma noise `sigma`.
pub fn threshold(sigma: f32) -> f32 {
    let s = if sigma.is_finite() { sigma.max(0.0) } else { 0.0 };
    (5.0 * s).max(0.08)
}

/// Dropouts of `cur` filled. `prev` / `next`: the neighbouring frames (ignored unless the same
/// size). Returns the repaired frame and the number of streaks found.
pub fn repair(prev: Option<&YuvPlanes>, cur: &YuvPlanes, next: Option<&YuvPlanes>, sigma: f32) -> (YuvPlanes, usize) {
    let prev = prev.filter(|p| p.y.same_size(&cur.y));
    let next = next.filter(|p| p.y.same_size(&cur.y));
    // brightness flicker or a fade must not make every bright detail stand out from the neighbours
    let (pm, nm) = (prev.map(|p| crate::temporal::matched(&p.y, &cur.y)), next.map(|n| crate::temporal::matched(&n.y, &cur.y)));
    let mask = find(pm.as_ref(), &cur.y, nm.as_ref(), sigma);
    let mut out = cur.clone();
    if mask.streaks == 0 {
        return (out, 0);
    }
    let t = threshold(sigma);
    fill(&mut out.y, &cur.y, pm.as_ref(), nm.as_ref(), &mask.marked, cur.y.w, cur.y.h, t);
    let (w, h) = (cur.y.w, cur.y.h);
    for (k, plane) in [(1usize, &cur.u), (2, &cur.v)] {
        if plane.is_empty() {
            continue;
        }
        let (cw, ch) = (plane.w, plane.h);
        // a chroma sample is filled when any luma sample it covers is
        let mut cm = vec![false; cw * ch];
        for (i, &m) in mask.marked.iter().enumerate() {
            if !m {
                continue;
            }
            let (x, y) = (i % w, i / w);
            if let Some(c) = cm.get_mut((y * ch / h) * cw + x * cw / w) {
                *c = true;
            }
        }
        let pick = |f: &YuvPlanes| -> Plane { if k == 1 { f.u.clone() } else { f.v.clone() } };
        let (pp, np) = (prev.map(pick).filter(|p| p.same_size(plane)), next.map(pick).filter(|p| p.same_size(plane)));
        let dst = if k == 1 { &mut out.u } else { &mut out.v };
        fill(dst, plane, pp.as_ref(), np.as_ref(), &cm, cw, ch, t);
    }
    (out, mask.streaks)
}

struct Mask {
    marked: Vec<bool>,
    streaks: usize,
}

/// How far `v` lies outside the range of `a` and `b` (0 inside).
fn outside(v: f32, a: f32, b: f32) -> f32 {
    (v - a.max(b)).max(a.min(b) - v).max(0.0)
}

fn find(prev: Option<&Plane>, cur: &Plane, next: Option<&Plane>, sigma: f32) -> Mask {
    let (w, h) = (cur.w, cur.h);
    let mut marked = vec![false; w * h];
    let mut streaks = 0;
    if w < MIN_RUN + 2 || h < 5 {
        return Mask { marked, streaks };
    }
    let t = threshold(sigma);
    let at = |p: &Plane, x: usize, y: usize| p.data.get(y * w + x).copied().unwrap_or(0.0);
    for y in 2..h - 2 {
        // candidates on this line: +1 brighter, −1 darker than everything around, 0 not
        let cand: Vec<i8> = (0..w)
            .map(|x| {
                let v = at(cur, x, y);
                let (a, b) = (at(cur, x, y - 2), at(cur, x, y + 2));
                let spatial = outside(v, a, b);
                let temporal = match (prev, next) {
                    (Some(p), Some(n)) => outside(v, at(p, x, y), at(n, x, y)),
                    (Some(o), None) | (None, Some(o)) => (v - at(o, x, y)).abs(),
                    (None, None) => spatial,
                };
                if spatial > t && temporal > t { if v > a.max(b) { 1 } else { -1 } } else { 0 }
            })
            .collect();
        // runs of one sign (a one-pixel gap does not break a run): a streak is all brighter or all
        // darker; displaced fine texture alternates
        let mut x = 0;
        while x < w {
            let sign = cand.get(x).copied().unwrap_or(0);
            if sign == 0 {
                x += 1;
                continue;
            }
            let start = x;
            let mut end = x;
            let mut k = x + 1;
            while k < w {
                if cand.get(k).copied() == Some(sign) {
                    end = k;
                    k += 1;
                } else if cand.get(k).copied() == Some(0) && cand.get(k + 1).copied() == Some(sign) {
                    k += 1;
                } else {
                    break;
                }
            }
            x = end + 1;
            if end + 1 - start < MIN_RUN {
                continue;
            }
            streaks += 1;
            // the tail: while the line still stands out by a quarter of the threshold
            let mut tail = end + 1;
            let max_tail = (end + 1 + 2 * (end + 1 - start)).min(w);
            while tail < max_tail {
                let v = at(cur, tail, y);
                if outside(v, at(cur, tail, y - 2), at(cur, tail, y + 2)) <= 0.25 * t {
                    break;
                }
                tail += 1;
            }
            let (a, b) = (start.saturating_sub(1), (tail + 1).min(w));
            if let Some(row) = marked.get_mut(y * w + a..y * w + b) {
                row.fill(true);
            }
        }
    }
    Mask { marked, streaks }
}

/// Fill the marked samples of `dst` (a copy of `src`): from `prev` / `next` where they agree within
/// `t`, otherwise from the same field's lines above and below.
#[allow(clippy::too_many_arguments)]
fn fill(dst: &mut Plane, src: &Plane, prev: Option<&Plane>, next: Option<&Plane>, marked: &[bool], w: usize, h: usize, t: f32) {
    if !src.same_size(dst) || src.w != w || src.h != h || h == 0 {
        return;
    }
    // full-height planes hold both fields: the same field is two lines away
    let step = 2;
    let at = |p: &Plane, x: usize, y: isize| p.at(x as isize, y);
    for (i, &m) in marked.iter().enumerate() {
        if !m {
            continue;
        }
        let (x, y) = (i % w, (i / w) as isize);
        let spatial = {
            let (a, b) = (at(src, x, y - step), at(src, x, y + step));
            0.5 * (a + b)
        };
        let v = match (prev, next) {
            (Some(p), Some(n)) => {
                let (a, b) = (at(p, x, y), at(n, x, y));
                if (a - b).abs() < t { 0.5 * (a + b) } else { spatial }
            }
            _ => spatial,
        };
        if let Some(d) = dst.data.get_mut(i) {
            *d = v;
        }
    }
}
