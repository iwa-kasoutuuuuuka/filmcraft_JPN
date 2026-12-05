//! ffmpeg as an external oracle: it decodes our Annex B streams (I and P pictures, odd sizes) to
//! the same pictures FilmCraft's own decoder produces, and the quality against the source is
//! recorded (PSNR per plane).

use filmcraft_hevcenc::{Encoder, EncoderConfig, PacketFormat, RateControl, YuvFrame};

fn picture(w: usize, h: usize, i: usize) -> (Vec<u8>, Vec<u8>, Vec<u8>) {
    let (cw, ch) = (w.div_ceil(2), h.div_ceil(2));
    let mut y = vec![0u8; w * h];
    for r in 0..h {
        for c in 0..w {
            let g = 30 + ((c + r) * 150 / (w + h)) as i32;
            let tex = (((c as f64 + i as f64 * 2.0) * 0.3).sin() * ((r as f64 - i as f64) * 0.17).cos() * 30.0) as i32;
            let sq = c >= (i * 4) % w && c < (i * 4) % w + w / 6 && r > h / 4 && r < h / 4 + h / 5;
            y[r * w + c] = if sq { 225 } else { (g + tex).clamp(16, 235) as u8 };
        }
    }
    let u = (0..cw * ch).map(|k| (80 + (k % cw) * 80 / cw + i % 7) as u8).collect();
    let v = (0..cw * ch).map(|k| (170 - (k / cw) * 60 / ch) as u8).collect();
    (y, u, v)
}

fn psnr(a: &[u8], b: &[u8]) -> f64 {
    let n = a.len().min(b.len()).max(1);
    let mse = a.iter().zip(b).map(|(x, y)| (*x as f64 - *y as f64).powi(2)).sum::<f64>() / n as f64;
    if mse == 0.0 { 99.0 } else { 10.0 * (255.0f64 * 255.0 / mse).log10() }
}

#[test]
fn ffmpeg_decodes_our_streams_like_our_decoder() {
    let Some(ffmpeg) = filmcraft_testkit::ffmpeg_or_skip("HEVC encoder oracle") else { return };
    for (w, h, frames, keyint, qp) in [(176usize, 144usize, 12usize, 8u32, 27u8), (90, 50, 5, 2, 32)] {
        let mut cfg = EncoderConfig::new(w as u32, h as u32, 25, 1);
        cfg.rate = RateControl::Qp(qp);
        cfg.keyint = keyint;
        cfg.format = PacketFormat::AnnexB;
        let mut enc = Encoder::new(&cfg).unwrap();
        let mut stream = Vec::new();
        let mut src = Vec::new();
        for i in 0..frames {
            let (y, u, v) = picture(w, h, i);
            stream.extend(enc.encode(&YuvFrame { y: &y, u: &u, v: &v, y_stride: w, uv_stride: w.div_ceil(2) }).unwrap().data);
            src.push((y, u, v));
        }
        let dir = std::env::temp_dir().join(format!("fc-hevcenc-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join(format!("t{w}x{h}.hevc"));
        std::fs::write(&path, &stream).unwrap();
        let out =
            std::process::Command::new(&ffmpeg).args(["-v", "error", "-i"]).arg(&path).args(["-f", "rawvideo", "-pix_fmt", "yuv420p", "-"]).output().unwrap();
        assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
        assert!(out.stderr.is_empty(), "ffmpeg decode errors: {}", String::from_utf8_lossy(&out.stderr));
        let (cw, ch) = (w.div_ceil(2), h.div_ceil(2));
        let fsize = w * h + 2 * cw * ch;
        assert_eq!(out.stdout.len(), fsize * frames, "{w}x{h}: frames decoded by ffmpeg");
        // our decoder gives the same pictures
        let mut dec = filmcraft_hevc::Decoder::new();
        let mut pics = dec.decode(&stream, 0).unwrap();
        pics.extend(dec.flush());
        assert_eq!(pics.len(), frames);
        let mut worst = [f64::MAX; 3];
        for (k, p) in pics.iter().enumerate() {
            let ff = &out.stdout[k * fsize..(k + 1) * fsize];
            let (fy, rest) = ff.split_at(w * h);
            let (fu, fv) = rest.split_at(cw * ch);
            for (c, (plane, ffp)) in [(&p.y, fy), (&p.u, fu), (&p.v, fv)].into_iter().enumerate() {
                let (pw, ph, stride) = if c == 0 { (w, h, p.y_stride) } else { (cw, ch, p.uv_stride) };
                let d = plane.as_u8().unwrap();
                let ours: Vec<u8> = (0..ph).flat_map(|r| d[r * stride..r * stride + pw].to_vec()).collect();
                assert_eq!(&ours[..], ffp, "{w}x{h} picture {k} plane {c}: ffmpeg and FilmCraft disagree");
            }
            let (sy, su, sv) = &src[k];
            for (c, (a, b)) in [(sy, fy), (su, fu), (sv, fv)].into_iter().enumerate() {
                worst[c] = worst[c].min(psnr(a, b));
            }
        }
        eprintln!(
            "{w}x{h} QP {qp}: {} bytes for {frames} frames, worst PSNR Y {:.1} / Cb {:.1} / Cr {:.1} dB (encoder average {:?})",
            stream.len(),
            worst[0],
            worst[1],
            worst[2],
            enc.psnr()
        );
        assert!(worst[0] > 30.0 && worst[1] > 30.0 && worst[2] > 30.0, "{worst:?}");
    }
}
