//! Make a simulated VHS capture for trying restoration in the app.
//!
//! ```text
//! cargo run -p filmcraft-restore --example vhs_capture -- <out dir> [scene] [seconds] [upper|lower] [seed]
//! ```
//!
//! Renders one of FilmCraft's procedural demo scenes (`ocean`, `aurora`, `city`, `dunes`, `forest`,
//! `plasma`; default `city`) at 720 × 480 and 59.94 pictures per second, then writes three
//! uncompressed YUY2 AVIs (29.97 or 59.94 fps, BT.601 limited-range code values):
//!
//! - `<scene>_progressive_5994.avi`: every picture, the ground truth;
//! - `<scene>_interlaced.avi`: the pictures woven into interlaced frames, nothing else;
//! - `<scene>_vhs.avi`: interlaced and damaged with [`filmcraft_restore::degrade::Vhs`]'s default
//!   (soft luma, chroma bleed and delay, noise, dropouts, line jitter, head-switching noise, dot
//!   crawl), deterministic for the seed.
//!
//! Media are written outside the repository (e.g. `target/fixtures/vhs`), never committed.

use std::io::Write;
use std::path::Path;

use filmcraft_frame::PixelData;
use filmcraft_media::generators::GeneratorSource;
use filmcraft_media::{DemoScene, FrameRequest, Generator, MediaSource};
use filmcraft_restore::degrade::{Rng, Vhs, interlace};
use filmcraft_restore::{FieldOrder, Plane, YuvPlanes};
use filmcraft_time::{FrameRate, Tick};

const W: usize = 720;
const H: usize = 480;

fn main() {
    if let Err(e) = run() {
        eprintln!("vhs_capture: {e}");
        std::process::exit(1);
    }
}

fn run() -> Result<(), String> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let out = args.first().ok_or("usage: vhs_capture <out dir> [scene] [seconds] [upper|lower] [seed]")?;
    let scene_name = args.get(1).map(String::as_str).unwrap_or("city");
    let scene = match scene_name {
        "ocean" => DemoScene::OceanSunset,
        "aurora" => DemoScene::Aurora,
        "city" => DemoScene::CityNight,
        "dunes" => DemoScene::Dunes,
        "forest" => DemoScene::Forest,
        "plasma" => DemoScene::Plasma,
        s => return Err(format!("unknown scene `{s}`")),
    };
    let seconds = args.get(2).and_then(|s| s.parse::<f64>().ok()).unwrap_or(6.0).clamp(0.5, 60.0);
    let order = match args.get(3).map(String::as_str) {
        Some("lower") => FieldOrder::LowerFirst,
        _ => FieldOrder::UpperFirst,
    };
    let seed: u64 = args.get(4).and_then(|s| s.parse().ok()).unwrap_or(1);
    let dir = Path::new(out);
    std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;

    let rate = FrameRate::FPS_59_94;
    let n = ((seconds * rate.as_f64()) as usize / 2) * 2;
    let src = GeneratorSource::new(Generator::Demo(scene), W as u32, H as u32, rate, rate.tick_of(n as i64 + 2));
    let mut prog = Avi::create(&dir.join(format!("{scene_name}_progressive_5994.avi")), 60_000)?;
    let mut clean = Avi::create(&dir.join(format!("{scene_name}_interlaced.avi")), 30_000)?;
    let mut vhs = Avi::create(&dir.join(format!("{scene_name}_vhs.avi")), 30_000)?;
    let damage = Vhs::default();
    let mut rng = Rng::new(seed);
    for i in (0..n).step_by(2) {
        let pics = [picture(&src, rate.tick_of(i as i64))?, picture(&src, rate.tick_of(i as i64 + 1))?];
        for p in &pics {
            prog.frame(p)?;
        }
        let Some(mut frame) = interlace(&pics, order).pop() else { continue };
        clean.frame(&frame)?;
        damage.apply(&mut frame, i / 2, &mut rng);
        vhs.frame(&frame)?;
        if i % 60 == 0 {
            eprint!("\r{}/{} pictures", i, n);
        }
    }
    eprintln!();
    for a in [prog, clean, vhs] {
        println!("{}", a.finish()?);
    }
    Ok(())
}

/// The demo scene at `t` as 4:4:4 BT.601 limited-range Y'CbCr code values (0..1).
fn picture(src: &GeneratorSource, t: Tick) -> Result<YuvPlanes, String> {
    let f = src.video_frame(FrameRequest::full(t)).map_err(|e| e.to_string())?;
    let rgba = match &f.data {
        PixelData::Rgba8(d) => d.to_vec(),
        _ => f.to_rgba8(),
    };
    let (w, h) = (f.width as usize, f.height as usize);
    if (w, h) != (W, H) || rgba.len() < W * H * 4 {
        return Err(format!("the demo frame is {w}×{h}"));
    }
    let mut out = YuvPlanes::filled(W, H, [0.0; 3]);
    for (i, px) in rgba.as_chunks::<4>().0.iter().take(W * H).enumerate() {
        let [r, g, b] = [px[0], px[1], px[2]].map(|v| v as f32 / 255.0);
        let y = 0.299 * r + 0.587 * g + 0.114 * b;
        let (cb, cr) = ((b - y) / 1.772, (r - y) / 1.402);
        out.y.data[i] = (16.0 + 219.0 * y) / 255.0;
        out.u.data[i] = (128.0 + 224.0 * cb) / 255.0;
        out.v.data[i] = (128.0 + 224.0 * cr) / 255.0;
    }
    Ok(out)
}

/// A minimal uncompressed YUY2 AVI writer (one video stream, `idx1` index).
struct Avi {
    path: String,
    file: std::io::BufWriter<std::fs::File>,
    rate: u32,
    frames: u32,
    movi: Vec<u8>,
    index: Vec<u8>,
}

const HEADER: usize = 12 + 8 + 4 + (8 + 56) + 12 + (8 + 56) + (8 + 40) + 12;

impl Avi {
    fn create(path: &Path, rate: u32) -> Result<Avi, String> {
        let mut file = std::io::BufWriter::new(std::fs::File::create(path).map_err(|e| format!("{}: {e}", path.display()))?);
        // room for the headers, written at the end once the frame count is known
        file.write_all(&vec![0u8; HEADER]).map_err(|e| e.to_string())?;
        Ok(Avi { path: path.display().to_string(), file, rate, frames: 0, movi: Vec::new(), index: Vec::new() })
    }

    fn frame(&mut self, f: &YuvPlanes) -> Result<(), String> {
        let q = |v: f32| (v * 255.0).round().clamp(0.0, 255.0) as u8;
        let at = |p: &Plane, i: usize| p.data.get(i).copied().unwrap_or(0.0);
        self.movi.clear();
        for y in 0..H {
            for x in (0..W).step_by(2) {
                let i = y * W + x;
                self.movi.extend([q(at(&f.y, i)), q(0.5 * (at(&f.u, i) + at(&f.u, i + 1))), q(at(&f.y, i + 1)), q(0.5 * (at(&f.v, i) + at(&f.v, i + 1)))]);
            }
        }
        let offset = 4 + self.frames as usize * (8 + W * H * 2);
        self.index.extend(b"00dc");
        self.index.extend(le(&[0x10, offset as u32, (W * H * 2) as u32]));
        self.file.write_all(b"00dc").map_err(|e| e.to_string())?;
        self.file.write_all(&((W * H * 2) as u32).to_le_bytes()).map_err(|e| e.to_string())?;
        self.file.write_all(&self.movi).map_err(|e| e.to_string())?;
        self.frames += 1;
        Ok(())
    }

    fn finish(mut self) -> Result<String, String> {
        use std::io::Seek;
        let size = (W * H * 2) as u32;
        let movi_len = 4 + self.frames * (8 + size);
        self.file.write_all(b"idx1").map_err(|e| e.to_string())?;
        self.file.write_all(&(self.index.len() as u32).to_le_bytes()).map_err(|e| e.to_string())?;
        self.file.write_all(&self.index).map_err(|e| e.to_string())?;
        let total = (HEADER - 8) as u32 + movi_len - 4 + 8 + self.index.len() as u32;
        let (w, h, n) = (W as u32, H as u32, self.frames);
        let mut hd = b"RIFF".to_vec();
        hd.extend(total.to_le_bytes());
        hd.extend(b"AVI LIST");
        hd.extend((4 + 64 + 12 + 64 + 48u32).to_le_bytes());
        hd.extend(b"hdrlavih");
        hd.extend(56u32.to_le_bytes());
        hd.extend(le(&[(1_001_000_000u64 / self.rate as u64) as u32, size * 60, 0, 0x10, n, 0, 1, size, w, h, 0, 0, 0, 0]));
        hd.extend(b"LIST");
        hd.extend((4 + 64 + 48u32).to_le_bytes());
        hd.extend(b"strlstrh");
        hd.extend(56u32.to_le_bytes());
        hd.extend(b"vidsYUY2");
        hd.extend(le(&[0, 0, 0, 1001, self.rate, 0, n, size, u32::MAX, 0]));
        hd.extend([0u8; 4]);
        hd.extend((w as u16).to_le_bytes());
        hd.extend((h as u16).to_le_bytes());
        hd.extend(b"strf");
        hd.extend(40u32.to_le_bytes());
        hd.extend(le(&[40, w, h]));
        hd.extend(1u16.to_le_bytes());
        hd.extend(16u16.to_le_bytes());
        hd.extend(b"YUY2");
        hd.extend(le(&[size, 0, 0, 0, 0]));
        hd.extend(b"LIST");
        hd.extend(movi_len.to_le_bytes());
        hd.extend(b"movi");
        if hd.len() != HEADER {
            return Err(format!("header is {} bytes, expected {HEADER}", hd.len()));
        }
        self.file.flush().map_err(|e| e.to_string())?;
        let mut f = self.file.into_inner().map_err(|e| e.to_string())?;
        f.seek(std::io::SeekFrom::Start(0)).map_err(|e| e.to_string())?;
        f.write_all(&hd).map_err(|e| e.to_string())?;
        Ok(format!("{} ({} frames)", self.path, self.frames))
    }
}

fn le(v: &[u32]) -> Vec<u8> {
    v.iter().flat_map(|x| x.to_le_bytes()).collect()
}
