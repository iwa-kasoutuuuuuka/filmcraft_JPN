//! Restoration of analogue-video captures (VHS, Video8, Betamax, …).
//!
//! The crate works on [`Plane`]s: one channel of a picture as `f32` code values in 0..1 (the
//! Y'CbCr samples of a decoded frame, not linear light). Everything here is pure and
//! deterministic, so the same input always gives the same pixels, and every function accepts
//! hostile sizes (empty planes, mismatched neighbours) without panicking.
//!
//! - [`deinterlace`]: motion-adaptive, edge-directed field interpolation ("bob" to field rate),
//!   and the vertical flicker filter of Field Options ▸ Flicker Removal.
//! - [`field_order`]: which field of an interlaced frame comes first in time, measured from the
//!   pictures themselves.
//! - [`frame`]: the bridge between [`filmcraft_frame::VideoFrame`] and planes.
//! - [`degrade`]: a deterministic model of VHS damage (interlacing, chroma shift and bleed, noise,
//!   dropouts, line jitter, head-switching noise, dot crawl, soft luma) for tests and benches.
//! - [`vhs`]: VHS-specific repairs and their measurement from the pictures: one frame at a time
//!   (levels, line jitter, chroma delay and bleed, head-switching noise) and across frames
//!   (dropouts, dot crawl, flicker, noise). The parts: [`tbc`], [`bleed`], [`dropout`],
//!   [`temporal`], [`denoise`] (motion-compensated noise reduction on [`motion`]'s block search).
//! - [`synth`]: moving test scenes with a known progressive ground truth.
//! - [`metrics`]: PSNR and SSIM, to prove that a restoration step makes pictures closer to the
//!   ground truth.
//!
//! Clean-room: the algorithms follow textbook descriptions (edge-based line averaging,
//! motion-adaptive field interpolation, comb metrics); no code of GPL/LGPL filters was read.

pub mod bleed;
pub mod degrade;
pub mod deinterlace;
pub mod denoise;
pub mod dropout;
pub mod field_order;
pub mod frame;
pub mod metrics;
pub mod motion;
mod plane;
pub mod synth;
pub mod tbc;
pub mod temporal;
pub mod vhs;

pub use plane::{Plane, YuvPlanes};

/// Which lines of a frame belong to a field.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Parity {
    /// Even lines (0, 2, 4, …): the upper field.
    Top,
    /// Odd lines (1, 3, 5, …): the lower field.
    Bottom,
}

impl Parity {
    pub fn other(self) -> Parity {
        match self {
            Parity::Top => Parity::Bottom,
            Parity::Bottom => Parity::Top,
        }
    }
    /// 0 for the upper field, 1 for the lower.
    pub fn offset(self) -> usize {
        match self {
            Parity::Top => 0,
            Parity::Bottom => 1,
        }
    }
    /// Whether line `y` belongs to this field.
    pub fn owns(self, y: usize) -> bool {
        y % 2 == self.offset()
    }
}

/// The temporal order of the two fields of an interlaced frame.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum FieldOrder {
    /// The upper (even-line) field is displayed first.
    UpperFirst,
    /// The lower (odd-line) field is displayed first (DV, most PAL/NTSC DV captures).
    LowerFirst,
}

impl FieldOrder {
    /// The field shown first.
    pub fn first(self) -> Parity {
        match self {
            FieldOrder::UpperFirst => Parity::Top,
            FieldOrder::LowerFirst => Parity::Bottom,
        }
    }
    /// The field shown `second` (true) or first (false).
    pub fn field(self, second: bool) -> Parity {
        if second { self.first().other() } else { self.first() }
    }
    pub fn reversed(self) -> FieldOrder {
        match self {
            FieldOrder::UpperFirst => FieldOrder::LowerFirst,
            FieldOrder::LowerFirst => FieldOrder::UpperFirst,
        }
    }
}

#[cfg(test)]
mod tests;
#[cfg(test)]
mod vhs2_tests;
#[cfg(test)]
mod vhs_tests;
