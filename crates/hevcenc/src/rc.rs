//! One-pass average-bitrate rate control: a per-picture QP from a simple rate model
//! `bits = c · 2^(−(QP − 12) / 6)` kept separately for IDR and P pictures (each coded picture
//! updates its type's `c`), with the target of the next picture corrected by the bits spent so far
//! against the budget (spread over about a second). QP moves at most a few steps between P
//! pictures, so quality does not pump.

/// Rate controller state.
#[derive(Clone, Debug)]
pub struct RateCtl {
    /// Bits per picture at the target rate.
    per_frame: f64,
    fps: f64,
    pixels: f64,
    /// Model constants (IDR, P).
    c_i: Option<f64>,
    c_p: Option<f64>,
    /// Bits spent minus bits budgeted so far.
    debt: f64,
    last_qp: Option<i32>,
    /// Observed IDR / P size ratio.
    ip_ratio: f64,
}

/// QP bounds of rate-controlled pictures.
const QP_MIN: i32 = 10;
const QP_MAX: i32 = 51;

fn qstep2(qp: i32) -> f64 {
    2f64.powf(-(qp as f64 - 12.0) / 6.0)
}

impl RateCtl {
    pub fn new(kbps: u32, fps: f64, pixels: f64) -> Self {
        let fps = if fps.is_finite() && fps > 0.0 { fps } else { 30.0 };
        RateCtl { per_frame: kbps as f64 * 1000.0 / fps, fps, pixels: pixels.max(1.0), c_i: None, c_p: None, debt: 0.0, last_qp: None, ip_ratio: 4.0 }
    }

    /// QP for the next picture (`key`: an IDR picture).
    pub fn qp(&self, key: bool) -> i32 {
        // the budget of this picture, corrected by the debt over about a second
        let base = if key { self.per_frame * self.ip_ratio.clamp(1.5, 10.0) } else { self.per_frame };
        let correction = (self.debt / self.fps.max(1.0)).clamp(-0.6 * base, 0.7 * base);
        let target = (base - correction).max(base * 0.25);
        let c = if key { self.c_i.or(self.c_p.map(|c| c * self.ip_ratio)) } else { self.c_p.or(self.c_i.map(|c| c / self.ip_ratio)) };
        let qp = match c {
            Some(c) => (12.0 + 6.0 * (c / target).log2()).round() as i32,
            None => {
                // first picture: from the bits per pixel (QP 27 ≈ 0.25 bpp for an intra picture)
                let bpp = target / self.pixels;
                (27.0 - 6.0 * (bpp / 0.25).log2()).round() as i32
            }
        };
        let qp = qp.clamp(QP_MIN, QP_MAX);
        match self.last_qp {
            Some(last) if !key => qp.clamp(last - 3, last + 4),
            Some(last) => qp.clamp(last - 6, last + 6),
            None => qp,
        }
    }

    /// A picture was coded at `qp` in `bits`.
    pub fn update(&mut self, key: bool, qp: i32, bits: f64) {
        let c = bits.max(1.0) / qstep2(qp);
        let slot = if key { &mut self.c_i } else { &mut self.c_p };
        *slot = Some(match *slot {
            Some(old) if !key => 0.5 * old + 0.5 * c,
            _ => c,
        });
        if let (Some(ci), Some(cp)) = (self.c_i, self.c_p) {
            self.ip_ratio = (ci / cp).clamp(1.5, 10.0);
        }
        self.debt += bits - self.per_frame;
        self.last_qp = Some(qp);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A synthetic encoder whose bits follow the model: the controller settles on the target.
    #[test]
    fn converges_on_the_target() {
        let mut rc = RateCtl::new(2000, 25.0, 1280.0 * 720.0);
        let (ci, cp) = (4.0e6, 6.0e5);
        let mut total = 0.0;
        for i in 0..250 {
            let key = i % 50 == 0;
            let qp = rc.qp(key);
            let bits = if key { ci } else { cp } * qstep2(qp);
            rc.update(key, qp, bits);
            total += bits;
        }
        let kbps = total / 10.0 / 1000.0;
        assert!((kbps - 2000.0).abs() < 200.0, "{kbps:.0} kbps");
    }
}
