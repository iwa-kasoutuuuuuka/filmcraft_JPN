//! Clean-room, pure-Rust H.265 / HEVC encoder (ITU-T H.265 / ISO/IEC 23008-2, Main profile),
//! written from the specification for FilmCraft's export path where no hardware HEVC encoder
//! exists. See the README for the design.
//!
//! - Input: planar 8-bit 4:2:0 ([`YuvFrame`]), any size from 16×16 to 8192×4320.
//! - Output: one [`Packet`] per picture in decoding = presentation order (I and P pictures, no
//!   reordering): the slice NAL unit, 4-byte length prefixed (MP4 / `hvcC` samples) or Annex B
//!   with the parameter sets before each IDR picture.
//! - [`Encoder::parameter_sets`] gives the VPS / SPS / PPS NAL units for the `hvcC`.
//!
//! ```no_run
//! use filmcraft_hevcenc::{Encoder, EncoderConfig, YuvFrame};
//! let cfg = EncoderConfig::new(1280, 720, 30, 1);
//! let mut enc = Encoder::new(&cfg).unwrap();
//! let (y, u, v) = (vec![128u8; 1280 * 720], vec![128u8; 640 * 360], vec![128u8; 640 * 360]);
//! let packet = enc.encode(&YuvFrame { y: &y, u: &u, v: &v, y_stride: 1280, uv_stride: 640 }).unwrap();
//! let [vps, sps, pps] = enc.parameter_sets();
//! ```

#![cfg_attr(not(test), deny(clippy::unwrap_used, clippy::expect_used, clippy::panic, clippy::unimplemented, clippy::todo, clippy::unreachable))]

mod cabac;
mod deblock;
mod enc;
mod inter;
mod intra;
mod nal;
mod params;
mod picture;
mod rc;
mod residual;
#[allow(dead_code)] // the full table file generated from the specification
mod spec_tables;
mod syntax;
mod tables;
mod transform;

use std::panic::{AssertUnwindSafe, catch_unwind};

use params::{SliceType, StreamParams};
use picture::Picture;

/// Encoder errors.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum Error {
    #[error("invalid HEVC encoder settings: {0}")]
    Config(String),
    #[error("HEVC input frame: {0}")]
    Frame(String),
    #[error("HEVC encoder: {0}")]
    Encoder(String),
}

pub type Result<T> = std::result::Result<T, Error>;

/// Smallest frame side accepted.
pub const MIN_SIZE: u32 = 16;
/// Largest frame width / height accepted (level 6.2 bounds: 8192×4320 and its rotation).
pub const MAX_SIZE: u32 = 8192;
/// Longest keyframe interval.
pub const MAX_KEYINT: u32 = 10_000;

/// Rate control.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum RateControl {
    /// One QP for every picture (P pictures + 2).
    Qp(u8),
    /// One-pass average bitrate (kbps).
    Bitrate { kbps: u32 },
}

/// How packets are framed.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PacketFormat {
    /// 4-byte big-endian length before each NAL unit (MP4 / MOV samples; parameter sets in `hvcC`).
    LengthPrefixed,
    /// Annex B start codes, with VPS / SPS / PPS before each IDR picture.
    AnnexB,
}

/// H.273 colour description written into the VUI.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ColorConfig {
    pub primaries: u8,
    pub transfer: u8,
    pub matrix: u8,
    pub full_range: bool,
}

impl Default for ColorConfig {
    /// BT.709, limited range.
    fn default() -> Self {
        ColorConfig { primaries: 1, transfer: 1, matrix: 1, full_range: false }
    }
}

/// Encoder settings, checked by [`Encoder::new`].
#[derive(Clone, Debug, PartialEq)]
pub struct EncoderConfig {
    pub width: u32,
    pub height: u32,
    pub fps_num: u32,
    pub fps_den: u32,
    pub rate: RateControl,
    /// Distance between IDR pictures (frames).
    pub keyint: u32,
    /// Sample aspect ratio (1:1 = square pixels).
    pub sar: (u16, u16),
    pub color: ColorConfig,
    pub format: PacketFormat,
    /// In-loop deblocking filter.
    pub deblocking: bool,
}

impl EncoderConfig {
    /// Defaults: QP 28, an IDR picture every 2 seconds, BT.709, length-prefixed packets.
    pub fn new(width: u32, height: u32, fps_num: u32, fps_den: u32) -> Self {
        let fps = if fps_den == 0 { 30.0 } else { fps_num as f64 / fps_den as f64 };
        EncoderConfig {
            width,
            height,
            fps_num,
            fps_den,
            rate: RateControl::Qp(28),
            keyint: (fps * 2.0).round().clamp(1.0, MAX_KEYINT as f64) as u32,
            sar: (1, 1),
            color: ColorConfig::default(),
            format: PacketFormat::LengthPrefixed,
            deblocking: false,
        }
    }

    fn check(&self) -> Result<()> {
        let ok = |v: u32| (MIN_SIZE..=MAX_SIZE).contains(&v);
        if !ok(self.width) || !ok(self.height) {
            return Err(Error::Config(format!("frame size {}x{} (HEVC export needs {MIN_SIZE}..={MAX_SIZE} per side)", self.width, self.height)));
        }
        if self.fps_num == 0 || self.fps_den == 0 || self.fps_num as f64 / self.fps_den as f64 > 1000.0 {
            return Err(Error::Config(format!("frame rate {}/{}", self.fps_num, self.fps_den)));
        }
        if self.keyint == 0 || self.keyint > MAX_KEYINT {
            return Err(Error::Config(format!("keyframe interval {} (1..={MAX_KEYINT})", self.keyint)));
        }
        match self.rate {
            RateControl::Qp(qp) if qp > 51 => return Err(Error::Config(format!("QP {qp} (0..=51)"))),
            RateControl::Bitrate { kbps: 0 } => return Err(Error::Config("bitrate 0 kbps".into())),
            _ => {}
        }
        Ok(())
    }

    fn stream_params(&self) -> StreamParams {
        let fps = self.fps_num as f64 / self.fps_den.max(1) as f64;
        let mut p = StreamParams {
            width: self.width,
            height: self.height,
            level_idc: 0,
            primaries: self.color.primaries,
            transfer: self.color.transfer,
            matrix: self.color.matrix,
            full_range: self.color.full_range,
            sar: self.sar,
            fps_num: self.fps_num,
            fps_den: self.fps_den,
            deblocking: self.deblocking,
            max_merge: 3,
        };
        let (cw, ch) = p.coded_size();
        p.level_idc = params::level_for(cw, ch, fps);
        p
    }
}

/// One 8-bit 4:2:0 picture; chroma planes are `⌈w/2⌉×⌈h/2⌉`.
pub struct YuvFrame<'a> {
    pub y: &'a [u8],
    pub u: &'a [u8],
    pub v: &'a [u8],
    pub y_stride: usize,
    pub uv_stride: usize,
}

/// One coded picture.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Packet {
    pub data: Vec<u8>,
    /// An IDR picture (MP4 sync sample).
    pub keyframe: bool,
    /// Index of the input frame (decoding = presentation order).
    pub frame_index: u64,
    /// The QP the picture was coded at.
    pub qp: u8,
}

/// The HEVC encoder.
pub struct Encoder {
    cfg: EncoderConfig,
    params: StreamParams,
    sets: [Vec<u8>; 3],
    /// Reconstruction of the previous picture (the reference of the next P picture).
    reference: Option<Picture>,
    frame: u64,
    /// POC of the next picture (0 at each IDR).
    poc: u32,
    broken: bool,
    rc: Option<rc::RateCtl>,
    /// Sum of squared errors of the reconstructions (Y, Cb, Cr) and the sample counts, for PSNR.
    sse: [u64; 3],
    samples: [u64; 3],
}

impl Encoder {
    pub fn new(cfg: &EncoderConfig) -> Result<Self> {
        cfg.check()?;
        let params = cfg.stream_params();
        let sets = [params::vps(&params), params::sps(&params), params::pps(&params)];
        let rc = match cfg.rate {
            RateControl::Bitrate { kbps } => Some(rc::RateCtl::new(kbps, cfg.fps_num as f64 / cfg.fps_den.max(1) as f64, cfg.width as f64 * cfg.height as f64)),
            RateControl::Qp(_) => None,
        };
        Ok(Encoder { cfg: cfg.clone(), params, sets, reference: None, frame: 0, poc: 0, broken: false, rc, sse: [0; 3], samples: [0; 3] })
    }

    pub fn config(&self) -> &EncoderConfig {
        &self.cfg
    }

    /// VPS, SPS and PPS NAL units (no start code or length).
    pub fn parameter_sets(&self) -> [Vec<u8>; 3] {
        self.sets.clone()
    }

    /// general_level_idc of the stream (level × 30).
    pub fn level_idc(&self) -> u8 {
        self.params.level_idc
    }

    /// PSNR (dB) of the reconstructions so far: (Y, Cb, Cr).
    pub fn psnr(&self) -> [f64; 3] {
        std::array::from_fn(|c| {
            let n = self.samples[c].max(1) as f64;
            let mse = self.sse[c] as f64 / n;
            if mse <= 0.0 { 99.0 } else { 10.0 * (255.0 * 255.0 / mse).log10() }
        })
    }

    fn check_frame(&self, f: &YuvFrame) -> Result<()> {
        let (w, h) = (self.cfg.width as usize, self.cfg.height as usize);
        let (cw, ch) = (w.div_ceil(2), h.div_ceil(2));
        if f.y_stride < w || f.uv_stride < cw {
            return Err(Error::Frame(format!("strides {} / {} for a {w}-wide frame", f.y_stride, f.uv_stride)));
        }
        let need = |stride: usize, rows: usize, width: usize| stride.checked_mul(rows.saturating_sub(1)).and_then(|n| n.checked_add(width));
        let (ny, nc) = (need(f.y_stride, h, w), need(f.uv_stride, ch, cw));
        if ny.is_none_or(|n| f.y.len() < n) || nc.is_none_or(|n| f.u.len() < n || f.v.len() < n) {
            return Err(Error::Frame(format!("planes too short for {w}x{h} ({} / {} / {} bytes)", f.y.len(), f.u.len(), f.v.len())));
        }
        Ok(())
    }

    /// Encode one picture.
    pub fn encode(&mut self, f: &YuvFrame) -> Result<Packet> {
        if self.broken {
            return Err(Error::Encoder("the encoder failed earlier; start a new export".into()));
        }
        self.check_frame(f)?;
        let key = self.frame.is_multiple_of(self.cfg.keyint as u64) || self.reference.is_none();
        if key {
            self.poc = 0;
        }
        let qp = match (self.cfg.rate, &self.rc) {
            (_, Some(rc)) => rc.qp(key),
            (RateControl::Qp(base), None) => {
                if key {
                    base as i32
                } else {
                    (base as i32 + 2).min(51)
                }
            }
            (RateControl::Bitrate { .. }, None) => 30,
        };
        let r = catch_unwind(AssertUnwindSafe(|| self.encode_picture(f, key, qp)));
        match r {
            Ok(p) => {
                if let Some(rc) = self.rc.as_mut() {
                    rc.update(key, qp, p.data.len() as f64 * 8.0);
                }
                Ok(p)
            }
            Err(e) => {
                self.broken = true;
                let msg = e.downcast_ref::<&str>().map(|s| s.to_string()).or_else(|| e.downcast_ref::<String>().cloned()).unwrap_or_else(|| "panic".into());
                Err(Error::Encoder(format!("internal error ({msg})")))
            }
        }
    }

    fn encode_picture(&mut self, f: &YuvFrame, key: bool, qp: i32) -> Packet {
        let (w, h) = (self.cfg.width as usize, self.cfg.height as usize);
        let (cw, ch) = self.params.coded_size();
        let src = Picture::from_input(f.y, f.u, f.v, f.y_stride, f.uv_stride, w, h, cw as usize, ch as usize);
        let ty = if key { SliceType::Idr } else { SliceType::P };
        let refp = if key { None } else { self.reference.as_ref() };
        let pe = enc::PictureEncoder::new(&self.params, &src, refp, qp);
        let (rbsp, rec) = pe.encode(&self.params, ty, self.poc);
        for c in 0..3 {
            let (pw, ph) = if c == 0 { (w, h) } else { (w.div_ceil(2), h.div_ceil(2)) };
            self.sse[c] += enc::plane_sse(&src.planes[c], &rec.planes[c], pw, ph);
            self.samples[c] += (pw * ph) as u64;
        }
        let slice = nal::nal_unit(params::picture_nal_type(ty), &rbsp);
        let mut data = Vec::with_capacity(slice.len() + 64);
        match self.cfg.format {
            PacketFormat::LengthPrefixed => {
                data.extend_from_slice(&(slice.len() as u32).to_be_bytes());
                data.extend_from_slice(&slice);
            }
            PacketFormat::AnnexB => {
                if key {
                    for s in &self.sets {
                        data.extend_from_slice(&[0, 0, 0, 1]);
                        data.extend_from_slice(s);
                    }
                }
                data.extend_from_slice(&[0, 0, 0, 1]);
                data.extend_from_slice(&slice);
            }
        }
        self.reference = Some(rec);
        let p = Packet { data, keyframe: key, frame_index: self.frame, qp: qp as u8 };
        self.frame += 1;
        self.poc = self.poc.wrapping_add(1);
        p
    }
}

#[cfg(test)]
mod tests;
