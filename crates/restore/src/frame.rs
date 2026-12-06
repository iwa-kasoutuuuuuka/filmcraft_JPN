//! The bridge between decoded [`VideoFrame`]s and [`YuvPlanes`].
//!
//! Only planar Y'CbCr frames (what every video decoder gives) are converted; RGBA frames (stills,
//! generators) and frames whose planes do not match their size give None, and callers then use
//! the frame unchanged.

use std::sync::Arc;

use filmcraft_frame::{PixelData, VideoFrame};

use crate::{Plane, YuvPlanes};

/// The planes of a planar Y'CbCr frame as code values in 0..1 (a GPU picture is read back).
pub fn to_planes(f: &VideoFrame) -> Option<YuvPlanes> {
    let cpu = f.cpu();
    let (w, h) = (cpu.width as usize, cpu.height as usize);
    let (cw, ch) = chroma_size(&cpu.data, w, h)?;
    let sizes = [(w, h), (cw, ch), (cw, ch)];
    let mut out: Vec<Plane> = Vec::with_capacity(3);
    match &cpu.data {
        PixelData::Yuv8 { planes, .. } => {
            for (p, &(pw, ph)) in planes.iter().zip(&sizes) {
                let n = pw.checked_mul(ph)?;
                let src = p.get(..n)?;
                out.push(Plane::from_vec(pw, ph, src.iter().map(|&v| v as f32 / 255.0).collect())?);
            }
        }
        PixelData::Yuv16 { planes, bits, .. } => {
            let max = ((1u32 << (*bits).clamp(1, 16)) - 1) as f32;
            for (p, &(pw, ph)) in planes.iter().zip(&sizes) {
                let n = pw.checked_mul(ph)?;
                let src = p.get(..n)?;
                out.push(Plane::from_vec(pw, ph, src.iter().map(|&v| v as f32 / max).collect())?);
            }
        }
        _ => return None,
    }
    let v = out.pop()?;
    let u = out.pop()?;
    let y = out.pop()?;
    Some(YuvPlanes { y, u, v })
}

/// `f` with its Y'CbCr planes replaced by `p` (same sizes required; alpha, colour metadata and
/// timing kept). None when `f` is not planar Y'CbCr or the sizes differ.
pub fn with_planes(f: &VideoFrame, p: &YuvPlanes) -> Option<VideoFrame> {
    let cpu = f.cpu();
    let (w, h) = (cpu.width as usize, cpu.height as usize);
    let (cw, ch) = chroma_size(&cpu.data, w, h)?;
    if (p.y.w, p.y.h) != (w, h) || (p.u.w, p.u.h) != (cw, ch) || (p.v.w, p.v.h) != (cw, ch) {
        return None;
    }
    let data = match &cpu.data {
        PixelData::Yuv8 { chroma, alpha, .. } => {
            let q = |pl: &Plane| Arc::new(pl.data.iter().map(|&v| (v * 255.0).round().clamp(0.0, 255.0) as u8).collect::<Vec<u8>>());
            PixelData::Yuv8 { planes: [q(&p.y), q(&p.u), q(&p.v)], chroma: *chroma, alpha: alpha.clone() }
        }
        PixelData::Yuv16 { chroma, bits, alpha, .. } => {
            let max = ((1u32 << (*bits).clamp(1, 16)) - 1) as f32;
            let q = |pl: &Plane| Arc::new(pl.data.iter().map(|&v| (v * max).round().clamp(0.0, max) as u16).collect::<Vec<u16>>());
            PixelData::Yuv16 { planes: [q(&p.y), q(&p.u), q(&p.v)], chroma: *chroma, bits: *bits, alpha: alpha.clone() }
        }
        _ => return None,
    };
    Some(VideoFrame { data, ..cpu.into_owned() })
}

fn chroma_size(d: &PixelData, w: usize, h: usize) -> Option<(usize, usize)> {
    let chroma = match d {
        PixelData::Yuv8 { chroma, .. } | PixelData::Yuv16 { chroma, .. } => *chroma,
        _ => return None,
    };
    let (sx, sy) = chroma.shifts();
    Some((w.div_ceil(1 << sx), h.div_ceil(1 << sy)))
}
