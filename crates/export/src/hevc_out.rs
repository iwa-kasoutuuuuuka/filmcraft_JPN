//! Software HEVC export ([`filmcraft_hevcenc`], FilmCraft's own pure-Rust encoder): used where no
//! hardware HEVC encoder takes the export (the OS encoders register in front of it, [`crate::hw`]).
//! Straight sRGB RGBA8 → 8-bit limited-range BT.709 4:2:0 (HDR sequences: the encoded R'G'B'
//! with the BT.2020 matrix, signalled PQ / HLG in the VUI and `colr`; Main profile, so 8-bit) →
//! Main profile I / P pictures in MP4 or QuickTime (`hvc1`, parameter sets in the `hvcC`).

use filmcraft_isobmff::{HevcConfig, HevcNalArray, SampleEntry};
use filmcraft_time::FrameRate;

use crate::{
    ColorSignal, EncodedPacket, EncoderFrame, ExportError, ExportSettings, Format, InputConverter, Result, VideoEncoder, rgba_to_i420, rgba_to_yuv420_8,
    rgbf_to_yuv420_8,
};

struct HevcEncoder {
    enc: filmcraft_hevcenc::Encoder,
    w: u32,
    h: u32,
    rate: FrameRate,
    y: Vec<u8>,
    u: Vec<u8>,
    v: Vec<u8>,
    sar: Option<(u32, u32)>,
    signal: ColorSignal,
}

/// The `hvcC` of the encoder's stream: Main profile (compatible with Main 10), progressive and
/// frame-only constraint flags, the level, 4:2:0 8-bit, the VPS / SPS / PPS arrays.
fn hvcc(enc: &filmcraft_hevcenc::Encoder) -> HevcConfig {
    let [vps, sps, pps] = enc.parameter_sets();
    let array = |nal_type: u8, nal: Vec<u8>| HevcNalArray { completeness: true, nal_type, nalus: vec![nal] };
    HevcConfig {
        general_profile_space: 0,
        general_tier_flag: false,
        general_profile_idc: 1,
        general_profile_compatibility_flags: 0x6000_0000,
        // progressive_source (bit 47) and frame_only_constraint (bit 44)
        general_constraint_indicator_flags: 0x9000_0000_0000,
        general_level_idc: enc.level_idc(),
        min_spatial_segmentation_idc: 0,
        parallelism_type: 0,
        chroma_format_idc: 1,
        bit_depth_luma: 8,
        bit_depth_chroma: 8,
        avg_frame_rate: 0,
        constant_frame_rate: 0,
        num_temporal_layers: 1,
        temporal_id_nested: true,
        length_size: 4,
        arrays: vec![array(32, vps), array(33, sps), array(34, pps)],
    }
}

impl VideoEncoder for HevcEncoder {
    fn sample_entry(&self) -> SampleEntry {
        let mut e = SampleEntry::hevc(hvcc(&self.enc), self.w.min(u16::MAX as u32) as u16, self.h.min(u16::MAX as u32) as u16);
        if let Some(v) = e.video.as_mut() {
            v.compressor_name = "HEVC (FilmCraft)".into();
            v.pixel_aspect = self.sar;
        }
        self.signal.apply_to(&mut e, false);
        e
    }
    fn timescale(&self) -> u32 {
        u32::try_from(self.rate.num).unwrap_or(u32::MAX).max(1)
    }
    fn encode(&mut self, f: &EncoderFrame) -> Result<Vec<EncodedPacket>> {
        let (w, h) = (f.width as usize, f.height as usize);
        // SDR frames come as RGBA8, HDR frames as R'G'B' floats (the RGBA buffer is then empty)
        let px = w.checked_mul(h).ok_or_else(|| ExportError::Encode("frame size".into()))?;
        let short = match f.hdr {
            Some(rgb) => rgb.len() < px.saturating_mul(3),
            None => f.rgba.len() < px.saturating_mul(4),
        };
        if short || (f.width, f.height) != (self.w, self.h) {
            return Err(ExportError::Encode(format!("HEVC: frame {}x{} with {} bytes for a {}x{} stream", f.width, f.height, f.rgba.len(), self.w, self.h)));
        }
        let (cw, ch) = (w.div_ceil(2), h.div_ceil(2));
        let p = match (f.hdr, f.prepared.filter(|p| f.hdr.is_none() && p.len() == w * h + 2 * cw * ch)) {
            (None, Some(p)) => {
                let (y, uv) = p.split_at(w * h);
                let (u, v) = uv.split_at(cw * ch);
                self.enc.encode(&filmcraft_hevcenc::YuvFrame { y, u, v, y_stride: w, uv_stride: cw })
            }
            (hdr, _) => {
                match hdr {
                    Some(rgb) => {
                        let (kr, kb) = self.signal.kr_kb();
                        rgbf_to_yuv420_8(rgb, w, h, kr, kb, &mut self.y, &mut self.u, &mut self.v)
                    }
                    None => rgba_to_yuv420_8(f.rgba, w, h, &mut self.y, &mut self.u, &mut self.v),
                }
                self.enc.encode(&filmcraft_hevcenc::YuvFrame { y: &self.y, u: &self.u, v: &self.v, y_stride: w, uv_stride: cw })
            }
        };
        let p = p.map_err(|e| ExportError::Encode(e.to_string()))?;
        let dur = u32::try_from(self.rate.den).unwrap_or(1).max(1);
        Ok(vec![EncodedPacket { data: p.data, key: p.keyframe, duration: dur, composition_offset: 0 }])
    }
    fn input_converter(&self) -> Option<InputConverter> {
        Some(InputConverter { id: "i420", convert: rgba_to_i420 })
    }
    fn flush(&mut self) -> Result<Vec<EncodedPacket>> {
        Ok(Vec::new())
    }
}

/// The encoder configuration of an export.
pub(crate) fn hevc_config(w: u32, h: u32, rate: FrameRate, s: &ExportSettings) -> Result<filmcraft_hevcenc::EncoderConfig> {
    let (num, den) = (u32::try_from(rate.num).ok().filter(|n| *n > 0), u32::try_from(rate.den).ok().filter(|d| *d > 0));
    let (Some(num), Some(den)) = (num, den) else {
        return Err(ExportError::Unsupported(format!("HEVC: frame rate {}/{}", rate.num, rate.den)));
    };
    let mut cfg = filmcraft_hevcenc::EncoderConfig::new(w, h, num, den);
    if let Some(k) = s.keyframe_distance.filter(|k| *k > 0) {
        cfg.keyint = k.min(filmcraft_hevcenc::MAX_KEYINT);
    }
    cfg.rate = filmcraft_hevcenc::RateControl::Bitrate { kbps: s.bitrate_kbps.max(100) };
    cfg.deblocking = true;
    if s.signal.is_hdr() {
        cfg.color = filmcraft_hevcenc::ColorConfig { primaries: s.signal.primaries, transfer: s.signal.transfer, matrix: s.signal.matrix, full_range: false };
    }
    if let Some((n, d)) = s.pixel_aspect.filter(|(n, d)| *n > 0 && *d > 0 && n != d) {
        // reduce into 16 bits for the VUI
        let g = gcd(n, d);
        let (n, d) = (n / g, d / g);
        if n <= u16::MAX as u32 && d <= u16::MAX as u32 {
            cfg.sar = (n as u16, d as u16);
        }
    }
    Ok(cfg)
}

fn gcd(a: u32, b: u32) -> u32 {
    if b == 0 { a.max(1) } else { gcd(b, a % b) }
}

pub(crate) fn hevc_factory(format: Format, w: u32, h: u32, rate: FrameRate, s: &ExportSettings) -> Option<Result<Box<dyn VideoEncoder>>> {
    if format != Format::Hevc {
        return None;
    }
    Some(hevc_config(w, h, rate, s).and_then(|cfg| {
        let enc = filmcraft_hevcenc::Encoder::new(&cfg).map_err(|e| ExportError::Unsupported(e.to_string()))?;
        let sar = s.pixel_aspect.map(|(n, d)| (n.max(1), d.max(1)));
        Ok(Box::new(HevcEncoder { enc, w, h, rate, y: Vec::new(), u: Vec::new(), v: Vec::new(), sar, signal: s.signal }) as Box<dyn VideoEncoder>)
    }))
}
