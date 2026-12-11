//! Synthetic signals and files. Everything here is computed from fixed formulas, so every run
//! writes the same bytes. No recorded, downloaded or third-party material is used.

use image::codecs::gif::{GifEncoder, Repeat};
use image::{Delay, Frame, ImageEncoder, Rgba, RgbaImage};

pub const SR: u32 = 48_000;

/// Stereo interleaved audio, `seconds` long, from a mono function of time.
pub fn stereo(seconds: f64, f: impl Fn(f64) -> f64) -> Vec<f32> {
    let frames = (seconds * f64::from(SR)).round().max(0.0) as usize;
    (0..frames)
        .flat_map(|i| {
            let v = f(i as f64 / f64::from(SR)).clamp(-1.0, 1.0) as f32;
            [v, v]
        })
        .collect()
}

fn sine(t: f64, hz: f64) -> f64 {
    (t * hz * std::f64::consts::TAU).sin()
}

/// A sine that sounds only inside `spans`, with 10 ms ramps so it does not click.
pub fn bursts(t: f64, spans: &[(f64, f64)], hz: f64, amp: f64) -> f64 {
    spans.iter().find(|(a, b)| t >= *a && t < *b).map_or(0.0, |(a, b)| {
        let ramp = ((t - a) / 0.01).min((b - t) / 0.01).clamp(0.0, 1.0);
        amp * ramp * sine(t, hz)
    })
}

/// A click and a low tone on every beat (120 BPM: one every 0.5 s).
pub fn beat(t: f64) -> f64 {
    let p = t % 0.5;
    let click = 0.7 * (-p * 60.0).exp() * sine(p, 1800.0);
    let bass = 0.4 * (-p * 12.0).exp() * sine(p, 80.0);
    click + bass
}

/// Quiet three-note pad used as background music.
pub fn pad(t: f64) -> f64 {
    let chord = [220.0, 277.18, 329.63];
    0.08 * chord.iter().map(|hz| sine(t, *hz)).sum::<f64>() * (0.8 + 0.2 * sine(t, 0.25))
}

pub fn wav(samples: &[f32]) -> Vec<u8> {
    filmcraft_export::write_wav(samples, 2, SR, 16)
}

/// A picture computed per pixel.
pub fn picture(w: u32, h: u32, f: impl Fn(u32, u32) -> [u8; 4]) -> RgbaImage {
    RgbaImage::from_fn(w, h, |x, y| Rgba(f(x, y)))
}

pub fn png(img: &RgbaImage) -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    image::codecs::png::PngEncoder::new(&mut out)
        .write_image(img.as_raw(), img.width(), img.height(), image::ExtendedColorType::Rgba8)
        .map_err(|e| e.to_string())?;
    Ok(out)
}

fn inside_circle(x: u32, y: u32, cx: f64, cy: f64, r: f64) -> bool {
    let (dx, dy) = (f64::from(x) - cx, f64::from(y) - cy);
    dx * dx + dy * dy <= r * r
}

/// Frame `i` of `n` of a disc crossing a gradient from left to right.
pub fn moving_disc(w: u32, h: u32, i: u32, n: u32) -> RgbaImage {
    let k = f64::from(i) / f64::from(n.max(2) - 1);
    let (cx, cy, r) = (f64::from(w) * (0.15 + 0.7 * k), f64::from(h) * 0.5, f64::from(h) * 0.16);
    picture(w, h, |x, y| {
        if inside_circle(x, y, cx, cy, r) { [250, 240, 220, 255] } else { [20, (40 + 80 * y / h.max(1)) as u8, (70 + 100 * x / w.max(1)) as u8, 255] }
    })
}

/// An animated GIF: a disc moving over a transparent background.
pub fn animated_gif() -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    {
        let mut enc = GifEncoder::new(&mut out);
        enc.set_repeat(Repeat::Infinite).map_err(|e| e.to_string())?;
        for i in 0..12u32 {
            let cx = 20.0 + 18.0 * f64::from(i);
            let img = picture(240, 135, |x, y| if inside_circle(x, y, cx, 67.0, 18.0) { [255, 160, 40, 255] } else { [0, 0, 0, 0] });
            enc.encode_frame(Frame::from_parts(img, 0, 0, Delay::from_numer_denom_ms(100, 1))).map_err(|e| e.to_string())?;
        }
    }
    Ok(out)
}

/// A flat 8-bit RGB PSD holding only the composite picture (what "Maximize Compatibility" saves).
pub fn psd(w: u32, h: u32) -> Vec<u8> {
    let mut v = b"8BPS".to_vec();
    v.extend(1u16.to_be_bytes());
    v.extend([0; 6]);
    v.extend(3u16.to_be_bytes());
    v.extend(h.to_be_bytes());
    v.extend(w.to_be_bytes());
    v.extend(8u16.to_be_bytes());
    v.extend(3u16.to_be_bytes()); // RGB
    v.extend(0u32.to_be_bytes()); // colour mode data
    v.extend(0u32.to_be_bytes()); // image resources
    v.extend(0u32.to_be_bytes()); // layers and masks
    v.extend(0u16.to_be_bytes()); // raw
    for channel in 0..3u32 {
        for y in 0..h {
            for x in 0..w {
                let rgb = [255 * x / w.max(1), 255 * y / h.max(1), 160];
                v.push(rgb.get(channel as usize).copied().unwrap_or(0) as u8);
            }
        }
    }
    v
}

/// An uncompressed 16-bit RGGB camera raw file (DNG): little-endian TIFF with one strip.
pub fn dng(w: u32, h: u32) -> Vec<u8> {
    const SHORT: u16 = 3;
    const LONG: u16 = 4;
    const BYTE: u16 = 1;
    const SRATIONAL: u16 = 10;
    let mut pixels = Vec::new();
    for y in 0..h {
        for x in 0..w {
            let (r, g, b) = (60_000 * x / w.max(1), 60_000 * y / h.max(1), 30_000);
            let s = match (x % 2, y % 2) {
                (0, 0) => r,
                (1, 1) => b,
                _ => g,
            };
            pixels.extend((s as u16).to_le_bytes());
        }
    }
    // identity colour matrix: camera RGB taken as XYZ, enough for a test picture
    let matrix: Vec<u8> = [1i32, 0, 0, 0, 1, 0, 0, 0, 1].iter().flat_map(|&n| [n.to_le_bytes(), 1i32.to_le_bytes()].concat()).collect();
    let short = |v: u16| v.to_le_bytes().to_vec();
    let long = |v: u32| v.to_le_bytes().to_vec();
    // (tag, type, count, value bytes); tags ascending, as TIFF requires
    let mut tags: Vec<(u16, u16, u32, Vec<u8>)> = vec![
        (254, LONG, 1, long(0)),
        (256, LONG, 1, long(w)),
        (257, LONG, 1, long(h)),
        (258, SHORT, 1, short(16)),
        (259, SHORT, 1, short(1)),
        (262, SHORT, 1, short(32803)),
        (273, LONG, 1, long(0)), // strip offset, patched below
        (277, SHORT, 1, short(1)),
        (278, LONG, 1, long(h)),
        (279, LONG, 1, long(pixels.len() as u32)),
        (284, SHORT, 1, short(1)),
        (33421, SHORT, 2, [short(2), short(2)].concat()),
        (33422, BYTE, 4, vec![0, 1, 1, 2]),
        (50706, BYTE, 4, vec![1, 4, 0, 0]),
        (50717, LONG, 1, long(65535)),
        (50721, SRATIONAL, 9, matrix),
    ];
    let ifd_len = 2 + tags.len() * 12 + 4;
    let extra_len: usize = tags.iter().filter(|t| t.3.len() > 4).map(|t| t.3.len()).sum();
    let strip = (8 + ifd_len + extra_len) as u32;
    if let Some(t) = tags.iter_mut().find(|t| t.0 == 273) {
        t.3 = long(strip);
    }
    let mut out = b"II\x2a\0".to_vec();
    out.extend(8u32.to_le_bytes());
    out.extend((tags.len() as u16).to_le_bytes());
    let mut extra = Vec::new();
    for (tag, kind, count, value) in tags {
        out.extend(tag.to_le_bytes());
        out.extend(kind.to_le_bytes());
        out.extend(count.to_le_bytes());
        if value.len() > 4 {
            out.extend(((8 + ifd_len + extra.len()) as u32).to_le_bytes());
            extra.extend(value);
        } else {
            let mut inline = value;
            inline.resize(4, 0);
            out.extend(inline);
        }
    }
    out.extend(0u32.to_le_bytes());
    out.extend(extra);
    out.extend(pixels);
    out
}
