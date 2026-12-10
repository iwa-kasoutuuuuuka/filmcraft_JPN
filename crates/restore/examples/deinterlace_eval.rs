//! Measure the deinterlacer on FilmCraft's demo scenes against the progressive ground truth.
//!
//! ```text
//! cargo run -p filmcraft-restore --example deinterlace_eval -- [scene] [frames] [png dir]
//! ```
//!
//! Renders `scene` (default `city`) at 720 × 480, 59.94 pictures per second, weaves pictures
//! 2i / 2i+1 into interlaced frames (upper field first) and rebuilds every field with
//! [`filmcraft_restore::deinterlace::bob`]. Prints the luma PSNR of bob, weave (the frame as stored)
//! and line doubling against the true picture. With a PNG directory, also writes luma PNGs (as
//! portable graymaps, `.pgm`) of the middle frame's first field: truth, bob and weave.

use filmcraft_frame::PixelData;
use filmcraft_media::generators::GeneratorSource;
use filmcraft_media::{DemoScene, FrameRequest, Generator, MediaSource};
use filmcraft_restore::degrade::interlace;
use filmcraft_restore::deinterlace::{bob, line_double};
use filmcraft_restore::metrics::psnr;
use filmcraft_restore::{FieldOrder, Plane, YuvPlanes};
use filmcraft_time::FrameRate;

const W: usize = 720;
const H: usize = 480;

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let scene = match args.first().map(String::as_str).unwrap_or("city") {
        "ocean" => DemoScene::OceanSunset,
        "aurora" => DemoScene::Aurora,
        "dunes" => DemoScene::Dunes,
        "forest" => DemoScene::Forest,
        "plasma" => DemoScene::Plasma,
        _ => DemoScene::CityNight,
    };
    let frames: usize = args.get(1).and_then(|s| s.parse().ok()).unwrap_or(12).clamp(3, 600);
    let png = args.get(2);
    let rate = FrameRate::FPS_59_94;
    let src = GeneratorSource::new(Generator::Demo(scene), W as u32, H as u32, rate, rate.tick_of(2 * frames as i64 + 2));
    let pics: Vec<YuvPlanes> = (0..2 * frames).filter_map(|i| luma(&src, rate.tick_of(i as i64))).collect();
    let ilv = interlace(&pics, FieldOrder::UpperFirst);
    let (mut b, mut w, mut l, mut n) = (0.0, 0.0, 0.0, 0.0);
    for i in 1..ilv.len().saturating_sub(1) {
        for second in [false, true] {
            let keep = FieldOrder::UpperFirst.field(second);
            let got = bob(Some(&ilv[i - 1].y), &ilv[i].y, Some(&ilv[i + 1].y), keep, !second);
            let truth = &pics[2 * i + usize::from(second)].y;
            b += psnr(&got, truth);
            w += psnr(&ilv[i].y, truth);
            l += psnr(&line_double(&ilv[i].y, keep), truth);
            n += 1.0;
            if let Some(dir) = png
                && i == ilv.len() / 2
                && !second
            {
                for (name, p) in [("truth", truth), ("bob", &got), ("weave", &ilv[i].y)] {
                    pgm(&format!("{dir}/eval_{name}.pgm"), p);
                }
            }
        }
    }
    println!("bob {:.2} dB, weave {:.2} dB, line doubling {:.2} dB ({} fields)", b / n, w / n, l / n, n);
    // field order, clean and through the default VHS damage (seeds 1..=3)
    let lumas = |f: Vec<YuvPlanes>| f.into_iter().map(|p| p.y).collect::<Vec<_>>();
    let d = filmcraft_restore::field_order::detect(&lumas(ilv.clone()));
    println!("field order (clean): {:?}, confidence {:.2}", d.order, d.confidence());
    for seed in 1..=3 {
        let mut rng = filmcraft_restore::degrade::Rng::new(seed);
        let mut worn = ilv.clone();
        for (i, f) in worn.iter_mut().enumerate() {
            // (chroma planes are placeholders here: damage luma only)
            let mut full = YuvPlanes { y: f.y.clone(), u: Plane::filled(W, H, 0.5), v: Plane::filled(W, H, 0.5) };
            filmcraft_restore::degrade::Vhs::default().apply(&mut full, i, &mut rng);
            f.y = full.y;
        }
        let d = filmcraft_restore::field_order::detect(&lumas(worn));
        println!("field order (VHS, seed {seed}): {:?}, confidence {:.2}", d.order, d.confidence());
    }
}

fn luma(src: &GeneratorSource, t: filmcraft_time::Tick) -> Option<YuvPlanes> {
    let f = src.video_frame(FrameRequest::full(t)).ok()?;
    let rgba = match &f.data {
        PixelData::Rgba8(d) => d.to_vec(),
        _ => f.to_rgba8(),
    };
    let y: Vec<f32> =
        rgba.as_chunks::<4>().0.iter().map(|p| (16.0 + 219.0 * (0.299 * p[0] as f32 + 0.587 * p[1] as f32 + 0.114 * p[2] as f32) / 255.0) / 255.0).collect();
    let y = Plane::from_vec(f.width as usize, f.height as usize, y)?;
    Some(YuvPlanes { u: Plane::new(1, 1), v: Plane::new(1, 1), y })
}

fn pgm(path: &str, p: &Plane) {
    let mut v = format!("P5\n{} {}\n255\n", p.w, p.h).into_bytes();
    v.extend(p.data.iter().map(|x| (x * 255.0).round().clamp(0.0, 255.0) as u8));
    if let Err(e) = std::fs::write(path, v) {
        eprintln!("{path}: {e}");
    }
}
