//! Clean-room, pure-Rust H.265 / HEVC encoder (ITU-T H.265 / ISO/IEC 23008-2, Main profile),
//! written from the specification for FilmCraft's export path where no hardware HEVC encoder
//! exists. This first step holds the bitstream layer: NAL unit packing, the parameter sets and
//! slice headers, the CABAC engine with its rate estimator, and the transform / quantisation.
//! The picture coder that uses them follows.

#![cfg_attr(not(test), deny(clippy::unwrap_used, clippy::expect_used, clippy::panic, clippy::unimplemented, clippy::todo, clippy::unreachable))]
#![allow(dead_code)] // used by the picture coder (next step)

mod cabac;
mod nal;
mod params;
#[allow(dead_code)] // the full table file generated from the specification
mod spec_tables;
mod tables;
mod transform;

#[cfg(test)]
mod tests {
    use crate::params::{StreamParams, level_for, pps, sps, vps};

    /// The parameter sets parse with FilmCraft's HEVC decoder's parsers.
    #[test]
    fn parameter_sets_parse() {
        let p = StreamParams {
            width: 1918,
            height: 1080,
            level_idc: level_for(1920, 1080, 29.97),
            primaries: 9,
            transfer: 16,
            matrix: 9,
            full_range: false,
            sar: (4, 3),
            fps_num: 30000,
            fps_den: 1001,
            deblocking: true,
            max_merge: 3,
        };
        assert_eq!(p.level_idc, 120, "1080p at 29.97: level 4");
        let unescape = |n: &[u8]| {
            let mut out = Vec::new();
            let mut z = 0;
            for &b in &n[2..] {
                if z >= 2 && b == 3 {
                    z = 0;
                    continue;
                }
                out.push(b);
                z = if b == 0 { z + 1 } else { 0 };
            }
            out
        };
        let (v, s, q) = (vps(&p), sps(&p), pps(&p));
        assert_eq!((v[0] >> 1, s[0] >> 1, q[0] >> 1), (32, 33, 34));
        filmcraft_hevc::params::Vps::parse(&unescape(&v)).unwrap();
        let sp = filmcraft_hevc::params::Sps::parse(&unescape(&s)).unwrap();
        filmcraft_hevc::params::Pps::parse(&unescape(&q)).unwrap();
        let dbg = format!("{sp:?}");
        assert!(dbg.contains("1920") && dbg.contains("1080"), "coded size: {dbg}");
    }
}
