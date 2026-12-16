//! Development tool: encode synthetic moving content and report speed, size and PSNR.
//!
//! `cargo run --release -p filmcraft-hevcenc --example hevcenc_bench -- [W H FRAMES KBPS]`
//! (default 1920 1080 24 8000).

use filmcraft_hevcenc::{Encoder, EncoderConfig, RateControl, YuvFrame};
use std::time::Instant;

fn main() {
    let a: Vec<String> = std::env::args().collect();
    let arg = |i: usize, d: usize| a.get(i).and_then(|s| s.parse().ok()).unwrap_or(d);
    let (w, h, n, kbps) = (arg(1, 1920), arg(2, 1080), arg(3, 24), arg(4, 8000));
    let mut cfg = EncoderConfig::new(w as u32, h as u32, 24, 1);
    cfg.rate = RateControl::Bitrate { kbps: kbps as u32 };
    cfg.deblocking = true;
    let mut enc = match Encoder::new(&cfg) {
        Ok(e) => e,
        Err(e) => {
            eprintln!("{e}");
            return;
        }
    };
    let (cw, ch) = (w.div_ceil(2), h.div_ceil(2));
    let t0 = Instant::now();
    let mut bytes = 0usize;
    for i in 0..n {
        // a gradient with a moving textured disc and a horizontal pan
        let mut y = vec![0u8; w * h];
        for r in 0..h {
            for c in 0..w {
                let (dx, dy) = (c as f64 - (w as f64 * 0.3 + i as f64 * 6.0), r as f64 - h as f64 * 0.5);
                let disc = dx * dx + dy * dy < (h as f64 * 0.2).powi(2);
                let v = if disc {
                    128.0 + 60.0 * ((c as f64 * 0.2).sin() * (r as f64 * 0.15).cos())
                } else {
                    40.0 + ((c + i * 3) % w) as f64 * 150.0 / w as f64 + 10.0 * ((r as f64) * 0.05).sin()
                };
                y[r * w + c] = v.clamp(16.0, 235.0) as u8;
            }
        }
        let u = vec![(110 + i % 20) as u8; cw * ch];
        let v = vec![140u8; cw * ch];
        match enc.encode(&YuvFrame { y: &y, u: &u, v: &v, y_stride: w, uv_stride: cw }) {
            Ok(p) => bytes += p.data.len(),
            Err(e) => {
                eprintln!("{e}");
                return;
            }
        }
    }
    let s = t0.elapsed().as_secs_f64();
    let [py, pu, pv] = enc.psnr();
    println!(
        "{w}x{h}: {n} frames in {s:.1}s = {:.2} fps, {:.0} kbps (target {kbps}), PSNR Y {py:.2} / Cb {pu:.2} / Cr {pv:.2} dB",
        n as f64 / s,
        bytes as f64 * 8.0 / 1000.0 / (n as f64 / 24.0)
    );
}
