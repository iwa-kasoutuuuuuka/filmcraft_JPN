//! VHS-specific repairs on Y'CbCr frames.
//!
//! [`Repair`] works on one frame at a time: video levels, line jitter ([`crate::tbc`]), chroma
//! delay, chroma bleed ([`crate::bleed`]) and head-switching noise. [`Temporal`] works on a frame
//! with its neighbours: dropouts ([`crate::dropout`]), dot crawl and flicker
//! ([`crate::temporal`]) and noise ([`crate::denoise`]).
//!
//! - **Head-switching noise**: where the playback heads swap, just before vertical sync, the
//!   bottom lines of every field are torn sideways and noisy. [`Repair::apply`] hides them, with
//!   black (as a TV's overscan would) or by repeating the last clean line of the same field.
//! - **Chroma delay**: the colour-under signal comes back later than the luma, so colour sits to
//!   the right of the edges it belongs to. The chroma planes are moved back sideways.
//! - **Levels**: captures with a wrong range setting put black below code value 16 or white above
//!   235 (BT.601). The luma is mapped so the capture's black and white land on 16 and 235. No
//!   7.5 IRE setup is assumed (NTSC-J has none): a lifted black is left to the colour tools.
//!
//! [`analyze`] measures all three from a few frames and [`Analysis::suggestion`] turns the
//! measurement into a [`Repair`]:
//!
//! - head-switching lines: from the bottom, lines far rougher (sample against the mean of its left
//!   and right neighbours) than the lines just above the bottom region; horizontal edges in the
//!   picture do not count, a tear without noise is not found (set the lines by hand);
//! - chroma delay: the sideways offset that best lines up the chroma edges with the luma edges
//!   (normalised cross-correlation of gradient magnitudes, refined to a fraction of a pixel);
//! - levels: robust darkest and brightest luma of the lightly blurred pictures, acted on only when
//!   they leave the legal range clearly (so tape noise does not move the levels).

use crate::degrade::shift;
use crate::{Plane, YuvPlanes, bleed, denoise, dropout, tbc, temporal};

/// BT.601 black and white luma code values (0..1).
pub const BLACK: f32 = 16.0 / 255.0;
pub const WHITE: f32 = 235.0 / 255.0;
const NEUTRAL: f32 = 128.0 / 255.0;
/// The most bottom lines that may be hidden.
pub const MAX_HEAD_SWITCH_LINES: usize = 64;
/// The largest chroma delay corrected, in luma pixels.
pub const MAX_CHROMA_DELAY: f32 = 32.0;
/// Delays smaller than this (luma pixels) are left: chroma siting conventions differ by half a
/// pixel, so a smaller measurement is not evidence of a delay.
const MIN_CHROMA_DELAY: f32 = 0.5;
/// How far outside the legal range the measured black or white must lie to be corrected.
const LEVEL_MARGIN: f32 = 4.0 / 255.0;

/// How hidden head-switching lines are filled.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash)]
pub enum Fill {
    /// Black (luma 16, neutral chroma), like a TV's overscan.
    #[default]
    Black,
    /// The last clean line of the same field, repeated.
    Extend,
}

/// The repairs for one capture.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Repair {
    /// Bottom lines hidden (head-switching noise); 0 = off.
    pub head_switch_lines: usize,
    pub fill: Fill,
    /// Chroma delay in luma pixels: positive when colour lies to the right of the luma edges. The
    /// chroma is moved back by this much.
    pub chroma_delay: f32,
    /// The capture's black and white luma (code values, 0..1), mapped to [`BLACK`] and [`WHITE`].
    pub black: f32,
    pub white: f32,
    /// Straighten line jitter (time-base error).
    pub line_jitter: bool,
    /// Chroma smear to undo: the width (Gaussian σ) of the sideways blur in luma pixels; 0 = off.
    pub chroma_bleed: f32,
}

impl Default for Repair {
    fn default() -> Self {
        Repair { head_switch_lines: 0, fill: Fill::Black, chroma_delay: 0.0, black: BLACK, white: WHITE, line_jitter: false, chroma_bleed: 0.0 }
    }
}

impl Repair {
    /// The repair with hostile values made safe for a picture `h` lines high: at most a quarter
    /// of the lines hidden, a finite delay within ±[`MAX_CHROMA_DELAY`], levels that are finite and
    /// at least 0.1 apart (otherwise left alone).
    pub fn sanitized(self, h: usize) -> Repair {
        let lines = self.head_switch_lines.min(h / 4).min(MAX_HEAD_SWITCH_LINES);
        let delay = if self.chroma_delay.is_finite() { self.chroma_delay.clamp(-MAX_CHROMA_DELAY, MAX_CHROMA_DELAY) } else { 0.0 };
        let levels_ok = self.black.is_finite()
            && self.white.is_finite()
            && (-0.5..=0.5).contains(&self.black)
            && (0.5..=1.5).contains(&self.white)
            && self.white - self.black >= 0.1;
        let (black, white) = if levels_ok { (self.black, self.white) } else { (BLACK, WHITE) };
        let bleed = if self.chroma_bleed.is_finite() { self.chroma_bleed.clamp(0.0, bleed::MAX_WIDTH) } else { 0.0 };
        Repair { head_switch_lines: lines, fill: self.fill, chroma_delay: delay, black, white, line_jitter: self.line_jitter, chroma_bleed: bleed }
    }

    /// Whether the repair leaves pictures unchanged.
    pub fn is_identity(&self) -> bool {
        self.head_switch_lines == 0
            && self.chroma_delay == 0.0
            && self.black == BLACK
            && self.white == WHITE
            && !self.line_jitter
            && (self.chroma_bleed.is_nan() || self.chroma_bleed <= 0.0)
    }

    /// `f` repaired: levels, line jitter, chroma delay, chroma bleed, then the head-switching
    /// lines.
    pub fn apply(&self, f: &YuvPlanes) -> YuvPlanes {
        let r = self.sanitized(f.y.h);
        let mut out = f.clone();
        if r.black != BLACK || r.white != WHITE {
            let gain = (WHITE - BLACK) / (r.white - r.black);
            for v in &mut out.y.data {
                *v = BLACK + (*v - r.black) * gain;
            }
        }
        if r.line_jitter {
            let offsets = tbc::estimate(&out.y, r.head_switch_lines);
            out = tbc::correct(&out, &offsets);
        }
        if r.chroma_delay != 0.0 && f.y.w > 0 {
            let dx = r.chroma_delay * f.u.w as f32 / f.y.w as f32;
            out.u = shift(&out.u, -dx, 0.0);
            out.v = shift(&out.v, -dx, 0.0);
        }
        if r.chroma_bleed > 0.0 {
            out = bleed::sharpen(&out, r.chroma_bleed);
        }
        if r.head_switch_lines > 0 && f.y.h > 0 {
            let h = f.y.h;
            hide_bottom(&mut out.y, r.head_switch_lines, r.fill, BLACK);
            for p in [&mut out.u, &mut out.v] {
                // subsampled chroma: the lines covering the hidden luma lines
                let lines = (r.head_switch_lines * p.h).div_ceil(h);
                hide_bottom(p, lines, r.fill, NEUTRAL);
            }
        }
        out
    }
}

/// Fill the bottom `lines` lines of `p` with `black` or the last clean line of the same field.
fn hide_bottom(p: &mut Plane, lines: usize, fill: Fill, black: f32) {
    let (w, h) = (p.w, p.h);
    let lines = lines.min(h);
    let start = h - lines;
    for y in start..h {
        // the last clean line with the same parity
        let src = match fill {
            Fill::Extend if start >= 2 => Some(if (start - 1) % 2 == y % 2 { start - 1 } else { start - 2 }),
            Fill::Extend if start == 1 => Some(0),
            _ => None,
        };
        let row: Vec<f32> = match src {
            Some(s) => p.row(s).to_vec(),
            None => vec![black; w],
        };
        if let Some(dst) = p.data.get_mut(y * w..(y + 1) * w)
            && dst.len() == row.len()
        {
            dst.copy_from_slice(&row);
        }
    }
}

/// The repairs that compare a frame with its neighbours.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Temporal {
    /// Fill dropout streaks.
    pub dropouts: bool,
    /// Cancel dot crawl and rainbows in still parts.
    pub dot_crawl: bool,
    /// Even out frame-to-frame brightness pumping.
    pub flicker: bool,
    /// Motion-compensated noise reduction strength: 0 = off, 1 = standard, up to [`MAX_DENOISE`].
    pub denoise: f32,
}

/// The strongest noise reduction.
pub const MAX_DENOISE: f32 = 4.0;

impl Temporal {
    /// Hostile values made safe (a strength that is not a number is off).
    pub fn sanitized(self) -> Temporal {
        let denoise = if self.denoise.is_finite() { self.denoise.clamp(0.0, MAX_DENOISE) } else { 0.0 };
        Temporal { denoise, ..self }
    }

    pub fn is_identity(&self) -> bool {
        !self.dropouts && !self.dot_crawl && !self.flicker && (self.denoise.is_nan() || self.denoise <= 0.0)
    }

    /// How many frames each way the repairs read (0 = none).
    pub fn radius(&self) -> usize {
        let t = self.sanitized();
        if t.denoise > 0.0 || t.flicker {
            2
        } else if t.dropouts || t.dot_crawl {
            1
        } else {
            0
        }
    }

    /// `window[centre]` repaired with the frames around it (`None` past the ends of the clip;
    /// frames of another size are ignored): dropouts, dot crawl, noise, then flicker.
    /// `interlaced`: the frames hold two fields (noise reduction then works field by field).
    pub fn apply(&self, window: &[Option<&YuvPlanes>], centre: usize, interlaced: bool) -> YuvPlanes {
        let t = self.sanitized();
        let Some(Some(cur)) = window.get(centre).copied() else { return YuvPlanes::filled(0, 0, [0.0; 3]) };
        let same = |f: &&YuvPlanes| f.y.same_size(&cur.y) && f.u.same_size(&cur.u) && f.v.same_size(&cur.v);
        let frames: Vec<Option<&YuvPlanes>> = window.iter().map(|f| f.filter(same)).collect();
        if t.is_identity() {
            return cur.clone();
        }
        let sigma = spatial_sigma(&cur.y);
        // flicker: the neighbours brought to this frame's brightness before they are compared
        let means: Vec<Option<f32>> = frames.iter().map(|f| f.and_then(temporal::mean_luma)).collect();
        let adjusted: Vec<Option<YuvPlanes>> = frames
            .iter()
            .zip(&means)
            .enumerate()
            .map(|(i, (f, m))| {
                let f = (*f)?;
                if !t.flicker || i == centre {
                    return None;
                }
                let (Some(mc), Some(mk)) = (means.get(centre).copied().flatten(), *m) else { return None };
                let g = (mc - BLACK) / (mk - BLACK);
                if !g.is_finite() || (mk - mc).abs() >= 0.1 {
                    return None;
                }
                let mut a = f.clone();
                temporal::apply_gain(&mut a, g.clamp(0.8, 1.25));
                Some(a)
            })
            .collect();
        let frame = |i: usize| -> Option<&YuvPlanes> { adjusted.get(i).and_then(|a| a.as_ref()).or_else(|| frames.get(i).copied().flatten()) };
        let prev = centre.checked_sub(1).and_then(frame);
        let next = frame(centre + 1);
        let mut out = cur.clone();
        if t.dropouts {
            out = dropout::repair(prev, &out, next, sigma).0;
        }
        if t.dot_crawl
            && let (Some(p), Some(n)) = (prev, next)
        {
            out = temporal::dot_crawl(p, &out, n, sigma);
        }
        if t.denoise > 0.0 {
            let mut list: Vec<&YuvPlanes> = Vec::with_capacity(frames.len());
            let mut c = 0;
            for i in 0..frames.len() {
                if i == centre {
                    c = list.len();
                    list.push(&out);
                } else if let Some(f) = frame(i) {
                    list.push(f);
                }
            }
            out = denoise::temporal(&list, c, interlaced, t.denoise).0;
        }
        if t.flicker {
            temporal::apply_gain(&mut out, temporal::flicker_gain(&means, centre));
        }
        out
    }
}

/// A quick luma noise estimate from one picture: the median deviation of each sample from the
/// mean of its left and right neighbours, scaled for normal noise (picture detail raises it a
/// little).
pub fn spatial_sigma(p: &Plane) -> f32 {
    let mut d: Vec<f32> = Vec::with_capacity(p.data.len());
    for y in 0..p.h {
        let row = p.row(y);
        for w in row.windows(3) {
            if let [a, b, c] = w {
                let v = (b - 0.5 * (a + c)).abs();
                if v.is_finite() {
                    d.push(v);
                }
            }
        }
    }
    if d.is_empty() {
        return 0.0;
    }
    let mid = d.len() / 2;
    let (_, m, _) = d.select_nth_unstable_by(mid, f32::total_cmp);
    // |b − (a+c)/2| of normal noise has σ·√1.5; its median is 0.6745 of that
    *m / (0.6745 * 1.2247)
}

/// What [`analyze`] measured.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Analysis {
    /// Frames measured.
    pub frames: usize,
    /// Bottom lines with head-switching noise (0 = none found).
    pub head_switch_lines: usize,
    /// Chroma delay in luma pixels (positive = colour right of the edges); None when the pictures
    /// give no clear answer (no colour edges, or the best offset is at the end of the range).
    pub chroma_delay: Option<f32>,
    /// Normalised correlation of chroma and luma edges at the measured delay (0..1).
    pub chroma_confidence: f64,
    /// Robust darkest and brightest luma (code values) after a light blur.
    pub luma_low: f32,
    pub luma_high: f32,
    /// Line jitter: root-mean-square line offset in pixels (median over the frames).
    pub jitter: f32,
    /// Chroma edge sharpness at sharp luma edges ([`bleed::softness`]; 1 = a step); None without
    /// such edges.
    pub chroma_softness: Option<f32>,
    /// The chroma smear that softness means: Gaussian σ in luma pixels (0 = sharp or unknown).
    pub chroma_bleed: f32,
    /// Dropout streaks per frame.
    pub dropouts: f32,
    /// Dot-crawl amplitude (code values); None without still colour edges to tell.
    pub dot_crawl: Option<f32>,
    /// Frame-to-frame brightness change not explained by the neighbours (share of the level).
    pub flicker: f32,
    /// Luma and chroma noise (standard deviation, code values) from consecutive frames.
    pub noise: f32,
    pub noise_chroma: f32,
}

/// Thresholds of [`Analysis::temporal_suggestion`] and the line jitter / bleed suggestions.
const JITTER_MIN: f32 = 0.2;
const BLEED_MIN: f32 = 1.2;
const DROPOUTS_MIN: f32 = 0.5;
const CRAWL_MIN: f32 = 0.003;
const FLICKER_MIN: f32 = 0.01;
const NOISE_MIN: f32 = 0.008;

impl Analysis {
    /// The one-frame repair these measurements call for (levels only when they leave the legal
    /// range by more than tape noise does; a delay of under half a pixel is left).
    pub fn suggestion(&self) -> Repair {
        let delay = self.chroma_delay.filter(|d| d.is_finite() && d.abs() >= MIN_CHROMA_DELAY).unwrap_or(0.0);
        let black = if self.luma_low.is_finite() && self.luma_low < BLACK - LEVEL_MARGIN { self.luma_low } else { BLACK };
        let white = if self.luma_high.is_finite() && self.luma_high > WHITE + LEVEL_MARGIN { self.luma_high } else { WHITE };
        Repair {
            head_switch_lines: self.head_switch_lines,
            fill: Fill::Black,
            chroma_delay: delay,
            black,
            white,
            line_jitter: self.jitter > JITTER_MIN,
            chroma_bleed: if self.chroma_bleed >= BLEED_MIN { (self.chroma_bleed * 10.0).round() / 10.0 } else { 0.0 },
        }
        .sanitized(usize::MAX)
    }

    /// The repairs across frames these measurements call for.
    pub fn temporal_suggestion(&self) -> Temporal {
        Temporal {
            dropouts: self.dropouts >= DROPOUTS_MIN,
            dot_crawl: self.dot_crawl.is_some_and(|a| a > CRAWL_MIN),
            flicker: self.flicker > FLICKER_MIN,
            denoise: if self.noise > NOISE_MIN { 1.0 } else { 0.0 },
        }
    }
}

/// Minimum normalised correlation for a chroma delay to count.
const MIN_CHROMA_CORRELATION: f64 = 0.15;
/// The correlation search reaches this many chroma pixels each way.
const CHROMA_REACH: usize = 12;

/// Measure a capture from consecutive interlaced frames (one run): see [`analyze_runs`].
pub fn analyze(frames: &[YuvPlanes]) -> Analysis {
    analyze_runs(&[frames], true)
}

/// Measure everything [`Analysis`] holds from runs of consecutive frames of one capture (frames of
/// another size than the first are skipped). `interlaced`: the frames hold two fields.
pub fn analyze_runs(runs: &[&[YuvPlanes]], interlaced: bool) -> Analysis {
    let Some(first) = runs.iter().flat_map(|r| r.iter()).next() else {
        return Analysis {
            frames: 0,
            head_switch_lines: 0,
            chroma_delay: None,
            chroma_confidence: 0.0,
            luma_low: BLACK,
            luma_high: WHITE,
            jitter: 0.0,
            chroma_softness: None,
            chroma_bleed: 0.0,
            dropouts: 0.0,
            dot_crawl: None,
            flicker: 0.0,
            noise: 0.0,
            noise_chroma: 0.0,
        };
    };
    let ok = |f: &&YuvPlanes| f.y.same_size(&first.y) && f.u.same_size(&first.u) && f.v.same_size(&first.v);
    let runs: Vec<Vec<&YuvPlanes>> = runs.iter().map(|r| r.iter().filter(ok).collect()).collect();
    let frames: Vec<&YuvPlanes> = runs.iter().flatten().copied().collect();
    let mut counts: Vec<usize> = frames.iter().map(|f| head_switch_lines(&f.y)).collect();
    counts.sort_unstable();
    // the upper quartile: the noise is on (nearly) every frame, a lucky frame should not hide it
    let lines = counts.get(counts.len() * 3 / 4).copied().unwrap_or(0);
    let (delay, confidence) = chroma_delay(&frames, lines);
    let (low, high) = luma_range(&frames, lines);
    // the rest is measured on frames with the one-frame repairs found so far
    let base = Repair { head_switch_lines: lines, chroma_delay: delay.filter(|d| d.abs() >= MIN_CHROMA_DELAY).unwrap_or(0.0), ..Repair::default() };
    let fixed: Vec<Vec<YuvPlanes>> = runs.iter().map(|r| r.iter().map(|f| base.apply(f)).collect()).collect();
    let all: Vec<&YuvPlanes> = fixed.iter().flatten().collect();
    let mut jit: Vec<f32> = all.iter().map(|f| tbc::rms(&tbc::estimate(&f.y, lines))).collect();
    jit.sort_by(f32::total_cmp);
    let jitter = jit.get(jit.len() / 2).copied().unwrap_or(0.0);
    // noise: consecutive frames of each run
    let mut ny: Vec<f32> = Vec::new();
    let mut nc: Vec<f32> = Vec::new();
    for r in &fixed {
        for pair in r.windows(2) {
            if let [a, b] = pair {
                let (y, c) = denoise::estimate_noise(a, b, interlaced);
                ny.push(y);
                nc.push(c);
            }
        }
    }
    let median = |v: &mut Vec<f32>| -> f32 {
        v.retain(|x| x.is_finite());
        v.sort_by(f32::total_cmp);
        v.get(v.len() / 2).copied().unwrap_or(0.0)
    };
    let noise = median(&mut ny);
    let noise_chroma = median(&mut nc);
    let softness = bleed::softness(&all, 4.0 * noise_chroma);
    let chroma_bleed = softness.map(bleed::width).unwrap_or(0.0) * first.y.w as f32 / first.u.w.max(1) as f32;
    // dropouts, dot crawl and flicker: frames with both neighbours
    let (mut streaks, mut tested) = (0usize, 0usize);
    let (mut ca, mut cb, mut cn) = (0.0f64, 0.0f64, 0usize);
    let mut flick: Vec<f32> = Vec::new();
    for r in &fixed {
        let means: Vec<Option<f32>> = r.iter().map(temporal::mean_luma).collect();
        for (i, tri) in r.windows(3).enumerate() {
            if let [p, c, n] = tri {
                streaks += dropout::repair(Some(p), c, Some(n), noise).1;
                tested += 1;
                let (a, b, k) = temporal::crawl_stats(p, c, n, noise);
                ca += a;
                cb += b;
                cn += k;
                if let (Some(Some(mp)), Some(Some(mc)), Some(Some(mn))) = (means.get(i), means.get(i + 1), means.get(i + 2)) {
                    let level = 0.5 * (mp + mn) - BLACK;
                    if level > 0.02 && (mp - mn).abs() < 0.05 {
                        flick.push(((mc - 0.5 * (mp + mn)) / level).abs());
                    }
                }
            }
        }
    }
    let dropouts = if tested > 0 { streaks as f32 / tested as f32 } else { 0.0 };
    let flicker = median(&mut flick);
    Analysis {
        frames: frames.len(),
        head_switch_lines: lines,
        chroma_delay: delay,
        chroma_confidence: confidence,
        luma_low: low,
        luma_high: high,
        jitter,
        chroma_softness: softness,
        chroma_bleed: if chroma_bleed.is_finite() { chroma_bleed } else { 0.0 },
        dropouts,
        dot_crawl: temporal::crawl_amplitude(ca, cb, cn),
        flicker,
        noise,
        noise_chroma,
    }
}

/// Roughness of line `r`: the mean absolute difference between each sample and the mean of its
/// left and right neighbours. Horizontal edges in the picture (rooftops, captions) do not raise
/// it; the noise of a head-switching region does.
fn roughness(p: &Plane, r: usize) -> f64 {
    let row = p.row(r);
    if row.len() < 3 {
        return 0.0;
    }
    let s: f64 = row
        .windows(3)
        .map(|w| match w {
            [a, b, c] => (b - 0.5 * (a + c)).abs() as f64,
            _ => 0.0,
        })
        .filter(|v| v.is_finite())
        .sum();
    s / (row.len() - 2) as f64
}

/// Head-switching lines at the bottom of one frame's luma.
fn head_switch_lines(y: &Plane) -> usize {
    let h = y.h;
    if h < 48 || y.w < 8 {
        return 0;
    }
    let scan = (h * 12 / 100).clamp(4, MAX_HEAD_SWITCH_LINES);
    // the lines just above the scanned region show how rough clean lines are here
    let mut base: Vec<f64> = (h.saturating_sub(scan + 24)..h - scan).map(|r| roughness(y, r)).collect();
    base.sort_by(f64::total_cmp);
    let median = base.get(base.len() / 2).copied().unwrap_or(0.0);
    let threshold = 2.0 * median + 0.004;
    let mut count = 0;
    for k in 0..scan {
        if roughness(y, h - 1 - k) > threshold {
            count = k + 1;
        } else if k >= count + 2 {
            // two clean lines in a row end the damaged region
            break;
        }
    }
    count
}

/// The chroma delay (luma pixels) and the correlation at it.
fn chroma_delay(frames: &[&YuvPlanes], skip_bottom: usize) -> (Option<f32>, f64) {
    let Some(f0) = frames.first() else { return (None, 0.0) };
    let (w, h, cw, ch) = (f0.y.w, f0.y.h, f0.u.w, f0.u.h);
    if cw < 16 || ch == 0 || w < cw || h == 0 {
        return (None, 0.0);
    }
    let reach = CHROMA_REACH.min(cw / 8);
    let n = 2 * reach + 1;
    let mut cross = vec![0.0f64; n];
    let (mut sy, mut sc) = (0.0f64, 0.0f64);
    let rows = ch.saturating_sub((skip_bottom * ch).div_ceil(h));
    let mut gy = vec![0.0f32; cw];
    let mut gc = vec![0.0f32; cw];
    for f in frames {
        for cy in 0..rows {
            let ly = (cy * h / ch).min(h - 1);
            let (yr, ur, vr) = (f.y.row(ly), f.u.row(cy), f.v.row(cy));
            if yr.len() != w || ur.len() != cw || vr.len() != cw {
                continue;
            }
            // luma at chroma resolution (the mean of the luma samples each chroma sample covers)
            let luma = |x: usize| -> f32 {
                let (a, b) = (x * w / cw, ((x + 1) * w / cw).max(x * w / cw + 1).min(w));
                let s = yr.get(a..b).unwrap_or(&[]);
                if s.is_empty() { 0.0 } else { s.iter().sum::<f32>() / s.len() as f32 }
            };
            for x in 0..cw {
                let (l, r) = (x.saturating_sub(1), (x + 1).min(cw - 1));
                gy[x] = (luma(r) - luma(l)).abs();
                let du = ur.get(r).copied().unwrap_or(0.0) - ur.get(l).copied().unwrap_or(0.0);
                let dv = vr.get(r).copied().unwrap_or(0.0) - vr.get(l).copied().unwrap_or(0.0);
                gc[x] = du.abs() + dv.abs();
            }
            let my = gy.iter().sum::<f32>() / cw as f32;
            let mc = gc.iter().sum::<f32>() / cw as f32;
            for v in gy.iter_mut() {
                *v -= my;
            }
            for v in gc.iter_mut() {
                *v -= mc;
            }
            if !my.is_finite() || !mc.is_finite() {
                continue;
            }
            sy += gy.iter().map(|v| (v * v) as f64).sum::<f64>();
            sc += gc.iter().map(|v| (v * v) as f64).sum::<f64>();
            for (k, c) in cross.iter_mut().enumerate() {
                // chroma delayed by s: gc(x + s) lines up with gy(x)
                let s = k as isize - reach as isize;
                let mut acc = 0.0f64;
                for x in reach..cw - reach {
                    let xs = (x as isize + s) as usize;
                    if let (Some(a), Some(b)) = (gy.get(x), gc.get(xs)) {
                        acc += (a * b) as f64;
                    }
                }
                *c += acc;
            }
        }
    }
    let norm = (sy * sc).sqrt();
    if norm.is_nan() || norm <= 0.0 || !norm.is_finite() {
        return (None, 0.0);
    }
    let ncc: Vec<f64> = cross.iter().map(|c| c / norm).collect();
    let Some((best, &peak)) = ncc.iter().enumerate().max_by(|a, b| a.1.total_cmp(b.1)) else { return (None, 0.0) };
    if !peak.is_finite() || peak < MIN_CHROMA_CORRELATION || best == 0 || best + 1 >= n {
        return (None, if peak.is_finite() { peak.max(0.0) } else { 0.0 });
    }
    // parabola through the peak and its neighbours
    let (a, b, c) = (ncc.get(best - 1).copied().unwrap_or(peak), peak, ncc.get(best + 1).copied().unwrap_or(peak));
    let den = a - 2.0 * b + c;
    let frac = if den < 0.0 { (0.5 * (a - c) / den).clamp(-0.5, 0.5) } else { 0.0 };
    let chroma_px = best as f64 - reach as f64 + frac;
    let luma_px = chroma_px * w as f64 / cw as f64;
    (Some(luma_px as f32), peak)
}

/// Robust darkest and brightest luma (0.2 % and 99.8 %) of the frames after a [1 2 1]² blur,
/// leaving out the head-switching lines and the outermost columns.
fn luma_range(frames: &[&YuvPlanes], skip_bottom: usize) -> (f32, f32) {
    const BINS: usize = 2048;
    const LO: f32 = -0.25;
    const SPAN: f32 = 1.5;
    let mut hist = vec![0u64; BINS];
    let mut total = 0u64;
    for f in frames {
        let p = &f.y;
        let (w, h) = (p.w, p.h);
        if w < 8 || h < 8 {
            continue;
        }
        let y_end = h.saturating_sub(skip_bottom).saturating_sub(1);
        for y in 1..y_end {
            for x in 2..w - 2 {
                let at = |dx: isize, dy: isize| p.at(x as isize + dx, y as isize + dy);
                let row = |dy: isize| at(-1, dy) + 2.0 * at(0, dy) + at(1, dy);
                let v = (row(-1) + 2.0 * row(0) + row(1)) / 16.0;
                if !v.is_finite() {
                    continue;
                }
                let bin = (((v - LO) / SPAN) * BINS as f32).floor().clamp(0.0, (BINS - 1) as f32) as usize;
                if let Some(c) = hist.get_mut(bin) {
                    *c += 1;
                }
                total += 1;
            }
        }
    }
    if total == 0 {
        return (BLACK, WHITE);
    }
    let value = |bin: usize| LO + (bin as f32 + 0.5) / BINS as f32 * SPAN;
    let at_share = |share: f64| -> usize {
        let target = (total as f64 * share) as u64;
        let mut acc = 0u64;
        for (i, c) in hist.iter().enumerate() {
            acc += c;
            if acc > target {
                return i;
            }
        }
        BINS - 1
    };
    (value(at_share(0.002)), value(at_share(0.998)))
}
