use super::*;

/// A moving test picture: a gradient, a bright square moving right, a sine texture, and chroma
/// ramps (planes y, u, v of `w`×`h`).
pub(crate) fn picture(w: usize, h: usize, i: usize) -> (Vec<u8>, Vec<u8>, Vec<u8>) {
    let (cw, ch) = (w.div_ceil(2), h.div_ceil(2));
    let mut y = vec![0u8; w * h];
    for r in 0..h {
        for c in 0..w {
            let g = 30 + ((c + r) * 150 / (w + h)) as i32;
            let tex = (((c as f64 + i as f64 * 1.5) * 0.35).sin() * ((r as f64) * 0.21).cos() * 25.0) as i32;
            let sq = c >= (i * 3) % w && c < (i * 3) % w + w / 5 && r > h / 3 && r < h / 3 + h / 4;
            y[r * w + c] = if sq { 220 } else { (g + tex).clamp(16, 235) as u8 };
        }
    }
    let u = (0..cw * ch).map(|k| (90 + (k % cw) * 60 / cw.max(1) + i) as u8).collect();
    let v = (0..cw * ch).map(|k| (160 - (k / cw) * 50 / ch.max(1)) as u8).collect();
    (y, u, v)
}

/// Encode `frames` pictures (Annex B) and return the stream plus the encoder's reconstructions.
fn encode(cfg: &EncoderConfig, frames: usize) -> (Vec<u8>, Vec<Picture>, Encoder, Vec<Packet>) {
    let (w, h) = (cfg.width as usize, cfg.height as usize);
    let mut enc = Encoder::new(cfg).unwrap();
    let mut stream = Vec::new();
    let mut recs = Vec::new();
    let mut packets = Vec::new();
    for i in 0..frames {
        let (y, u, v) = picture(w, h, i);
        let p = enc.encode(&YuvFrame { y: &y, u: &u, v: &v, y_stride: w, uv_stride: w.div_ceil(2) }).unwrap();
        stream.extend_from_slice(&p.data);
        recs.push(enc.reference.clone().unwrap());
        packets.push(p);
    }
    (stream, recs, enc, packets)
}

/// Decode with FilmCraft's HEVC decoder; every picture must equal the encoder's reconstruction
/// (cropped to the display size) sample for sample.
fn decode_matches(stream: &[u8], recs: &[Picture], w: usize, h: usize) {
    let mut dec = filmcraft_hevc::Decoder::new();
    let mut pics = dec.decode(stream, 0).unwrap();
    pics.extend(dec.flush());
    assert!(dec.take_error().is_none());
    assert_eq!(pics.len(), recs.len(), "decoded pictures");
    // 4:2:0 cropping works in whole chroma samples: odd sizes keep one more (repeated) column / row
    let (w, h) = (w.next_multiple_of(2), h.next_multiple_of(2));
    for (k, (p, r)) in pics.iter().zip(recs).enumerate() {
        assert_eq!((p.width as usize, p.height as usize, p.bit_depth), (w, h, 8));
        for (c, plane) in [&p.y, &p.u, &p.v].into_iter().enumerate() {
            let (pw, ph) = if c == 0 { (w, h) } else { (w.div_ceil(2), h.div_ceil(2)) };
            let stride = if c == 0 { p.y_stride } else { p.uv_stride };
            let d = plane.as_u8().unwrap();
            for yy in 0..ph {
                for xx in 0..pw {
                    let (a, b) = (d[yy * stride + xx], r.planes[c].at(xx, yy));
                    assert_eq!(a, b, "picture {k} plane {c} at ({xx}, {yy})");
                }
            }
        }
    }
}

/// The parameter sets parse with our decoder's parsers and say what was configured.
#[test]
fn parameter_sets_parse() {
    let mut cfg = EncoderConfig::new(1918, 1080, 30000, 1001);
    cfg.sar = (4, 3);
    cfg.color = ColorConfig { primaries: 9, transfer: 16, matrix: 9, full_range: false };
    let enc = Encoder::new(&cfg).unwrap();
    let [vps, sps, pps] = enc.parameter_sets();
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
    assert_eq!((vps[0] >> 1, sps[0] >> 1, pps[0] >> 1), (32, 33, 34));
    filmcraft_hevc::params::Vps::parse(&unescape(&vps)).unwrap();
    let s = filmcraft_hevc::params::Sps::parse(&unescape(&sps)).unwrap();
    filmcraft_hevc::params::Pps::parse(&unescape(&pps)).unwrap();
    let dbg = format!("{s:?}");
    assert!(dbg.contains("1920") && dbg.contains("1080"), "coded size: {dbg}");
    assert_eq!(enc.level_idc(), 120, "1080p at 29.97: level 4");
}

/// Intra pictures: our decoder reproduces the reconstruction exactly, odd sizes included, and the
/// quality is what the QP promises.
#[test]
fn intra_pictures_decode_exactly() {
    for (w, h, qp) in [(64usize, 64usize, 22u8), (72, 40, 30), (35, 21, 26)] {
        let mut cfg = EncoderConfig::new(w as u32, h as u32, 25, 1);
        cfg.rate = RateControl::Qp(qp);
        cfg.keyint = 1;
        cfg.format = PacketFormat::AnnexB;
        let (stream, recs, enc, packets) = encode(&cfg, 3);
        assert!(packets.iter().all(|p| p.keyframe));
        decode_matches(&stream, &recs, w, h);
        let [py, pu, pv] = enc.psnr();
        eprintln!("intra {w}x{h} QP {qp}: {} bytes, PSNR {py:.1} / {pu:.1} / {pv:.1}", stream.len());
        assert!(py > if qp <= 22 { 38.0 } else { 32.0 }, "Y PSNR {py:.1}");
    }
}

/// P pictures: merge / skip / AMVP with motion search, exact reconstruction in our decoder, and
/// far fewer bits than intra pictures of the same content.
#[test]
fn p_pictures_decode_exactly() {
    let (w, h) = (96usize, 64usize);
    let mut cfg = EncoderConfig::new(w as u32, h as u32, 25, 1);
    cfg.rate = RateControl::Qp(26);
    cfg.keyint = 6;
    cfg.format = PacketFormat::AnnexB;
    let (stream, recs, enc, packets) = encode(&cfg, 8);
    let keys: Vec<bool> = packets.iter().map(|p| p.keyframe).collect();
    assert_eq!(keys, vec![true, false, false, false, false, false, true, false]);
    decode_matches(&stream, &recs, w, h);
    let intra = packets[0].data.len();
    let inter: usize = packets[1..6].iter().map(|p| p.data.len()).sum::<usize>() / 5;
    eprintln!("P pictures: intra {intra} bytes, P average {inter} bytes, PSNR {:?}", enc.psnr());
    assert!(inter * 2 < intra, "P {inter} vs I {intra} bytes");
    assert!(enc.psnr()[0] > 33.0);
}

/// Hostile settings and frames are errors, never panics.
#[test]
fn hostile_settings_are_errors() {
    let base = EncoderConfig::new(64, 64, 30, 1);
    for cfg in [
        EncoderConfig { width: 0, ..base.clone() },
        EncoderConfig { height: 15, ..base.clone() },
        EncoderConfig { width: 9000, ..base.clone() },
        EncoderConfig { fps_num: 0, ..base.clone() },
        EncoderConfig { fps_den: 0, ..base.clone() },
        EncoderConfig { fps_num: u32::MAX, fps_den: 1, ..base.clone() },
        EncoderConfig { keyint: 0, ..base.clone() },
        EncoderConfig { keyint: u32::MAX, ..base.clone() },
        EncoderConfig { rate: RateControl::Qp(52), ..base.clone() },
    ] {
        assert!(Encoder::new(&cfg).is_err(), "{cfg:?}");
    }
    let mut enc = Encoder::new(&base).unwrap();
    let (y, u, v) = (vec![0u8; 64 * 64], vec![0u8; 32 * 32], vec![0u8; 32 * 32]);
    for f in [
        YuvFrame { y: &y[..100], u: &u, v: &v, y_stride: 64, uv_stride: 32 },
        YuvFrame { y: &y, u: &u[..10], v: &v, y_stride: 64, uv_stride: 32 },
        YuvFrame { y: &y, u: &u, v: &v, y_stride: 0, uv_stride: 32 },
        YuvFrame { y: &y, u: &u, v: &v, y_stride: usize::MAX, uv_stride: usize::MAX },
    ] {
        assert!(matches!(enc.encode(&f), Err(Error::Frame(_))));
    }
    // extreme content (all black / all white / noise) at the QP extremes
    for qp in [0u8, 51] {
        let mut cfg = EncoderConfig::new(48, 32, 30, 1);
        cfg.rate = RateControl::Qp(qp);
        cfg.format = PacketFormat::AnnexB;
        let mut enc = Encoder::new(&cfg).unwrap();
        let mut stream = Vec::new();
        let mut recs = Vec::new();
        let mut seed = 99u32;
        for fill in [0u8, 255, 1] {
            let y: Vec<u8> = (0..48 * 32)
                .map(|_| {
                    seed = seed.wrapping_mul(1_103_515_245).wrapping_add(12_345);
                    if fill == 1 { (seed >> 24) as u8 } else { fill }
                })
                .collect();
            let c = vec![fill; 24 * 16];
            stream.extend(enc.encode(&YuvFrame { y: &y, u: &c, v: &c, y_stride: 48, uv_stride: 24 }).unwrap().data);
            recs.push(enc.reference.clone().unwrap());
        }
        decode_matches(&stream, &recs, 48, 32);
    }
}

/// Bitrate mode follows the target: two targets give sizes near each, the higher one better
/// quality.
#[test]
fn bitrate_mode_follows_the_target() {
    let (w, h, frames) = (128usize, 72usize, 50usize);
    let run = |kbps: u32| {
        let mut cfg = EncoderConfig::new(w as u32, h as u32, 25, 1);
        cfg.rate = RateControl::Bitrate { kbps };
        cfg.keyint = 25;
        let (stream, _, enc, _) = encode(&cfg, frames);
        (stream.len() as f64 * 8.0 / (frames as f64 / 25.0) / 1000.0, enc.psnr()[0])
    };
    let (lo, plo) = run(40);
    let (hi, phi) = run(120);
    eprintln!("40 kbps → {lo:.0} kbps ({plo:.1} dB), 120 kbps → {hi:.0} kbps ({phi:.1} dB)");
    assert!(lo < 40.0 * 1.35 && lo > 40.0 * 0.5, "{lo:.0}");
    assert!(hi < 120.0 * 1.35 && hi > 120.0 * 0.5, "{hi:.0}");
    assert!(phi > plo);
}

/// With the deblocking filter on, our decoder (which filters too) still reproduces the
/// reconstruction exactly, I and P pictures, at a coarse QP where edges get filtered.
#[test]
fn deblocked_pictures_decode_exactly() {
    for (w, h) in [(96usize, 64usize), (72, 40)] {
        let mut cfg = EncoderConfig::new(w as u32, h as u32, 25, 1);
        cfg.rate = RateControl::Qp(37);
        cfg.keyint = 4;
        cfg.deblocking = true;
        cfg.format = PacketFormat::AnnexB;
        let (stream, recs, enc, _) = encode(&cfg, 6);
        decode_matches(&stream, &recs, w, h);
        eprintln!("deblocked {w}x{h}: {} bytes, PSNR {:?}", stream.len(), enc.psnr());
    }
}
