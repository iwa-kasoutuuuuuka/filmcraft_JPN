//! Analogue and interlaced footage: Interpret Footage ▸ VHS Repair, then Field Options (Always
//! Deinterlace, Flicker Removal), applied to the decoded Y'CbCr frame before colour management, for
//! both the CPU compositor and the GPU plan.
//!
//! **VHS Repair** ([`filmcraft_restore::vhs`]) hides head-switching noise, moves delayed chroma
//! back and maps a wrong capture range to 16–235. It runs first, on the frame and on the
//! neighbours deinterlacing reads, so the deinterlacer sees repaired pictures.
//!
//! **Always Deinterlace** shows one field per half frame period, rebuilt to a full picture by
//! [`filmcraft_restore::deinterlace::bob`]: on a sequence at the field rate (59.94p for NTSC,
//! 50p for PAL) every field becomes its own frame; at the frame rate the first field is shown.
//! Which field comes first is, in order: Interpret Footage ▸ Field Order, the file's metadata, then
//! measured from the pictures ([`detect`], cached per media item), and when the pictures give no
//! answer, lower field first for DV and upper field first otherwise. Reverse Field Dominance
//! swaps it.
//!
//! Frames that are not planar Y'CbCr, or arrive smaller than the footage (proxies, decimated
//! decodes whose lines no longer hold fields), are used unchanged.

use std::collections::HashMap;
use std::sync::{Arc, Mutex, OnceLock, PoisonError, Weak};

use filmcraft_frame::VideoFrame;
use filmcraft_media::{FrameRequest, MediaSource, SharedSource};
use filmcraft_project::{FieldOptions, FieldProcessing, HeadSwitchFill, ItemId, ItemKind, Project, SourceFieldOrder, TrackItem, VhsRepair};
use filmcraft_restore::field_order::{self, Detection};
use filmcraft_restore::{FieldOrder, deinterlace, vhs};
use filmcraft_time::Tick;

/// The decoded frame at media `time` of a track item's source with its footage's VHS Repair and
/// the clip's Field Options applied.
pub(crate) fn fetch(project: &Project, item: &TrackItem, src: &SharedSource, time: Tick, scale: f32) -> Option<Arc<VideoFrame>> {
    let raw = src.video_frame(FrameRequest { time, scale }).ok()?;
    let repair = vhs_repair(project, item.item);
    let frame = repaired(src, &raw, repair.as_ref());
    let Some(fo) = item.field_options else { return Some(frame) };
    Some(process(project, item.item, src, &raw, &frame, repair.as_ref(), time, scale, fo).unwrap_or(frame))
}

/// A media item's Interpret Footage ▸ VHS Repair, when it changes anything.
fn vhs_repair(project: &Project, item: ItemId) -> Option<VhsRepair> {
    match project.item(item).map(|i| &i.kind) {
        Some(ItemKind::Media(m)) => m.interpret.vhs.filter(|r| !r.is_identity()),
        _ => None,
    }
}

/// `frame` with `repair` applied (scaled to the frame's size, so proxies and reduced-resolution
/// decodes hide the same part of the picture); the frame itself when there is nothing to do or it
/// is not planar Y'CbCr.
fn repaired(src: &SharedSource, frame: &Arc<VideoFrame>, repair: Option<&VhsRepair>) -> Arc<VideoFrame> {
    let Some(r) = repair else { return frame.clone() };
    let Some(v) = src.info().video.as_ref() else { return frame.clone() };
    let (fw, fh) = (frame.width.max(1) as f32, frame.height.max(1) as f32);
    let (sw, sh) = (v.width.max(1) as f32, v.height.max(1) as f32);
    let lines = if r.head_switch_lines == 0 { 0 } else { (r.head_switch_lines as f32 * fh / sh).ceil().max(1.0) as usize };
    let rr = vhs::Repair {
        head_switch_lines: lines,
        fill: match r.head_switch_fill {
            HeadSwitchFill::Black => vhs::Fill::Black,
            HeadSwitchFill::Extend => vhs::Fill::Extend,
        },
        chroma_delay: r.chroma_delay * fw / sw,
        black: r.black / 255.0,
        white: r.white / 255.0,
    };
    let Some(p) = filmcraft_restore::frame::to_planes(frame) else { return frame.clone() };
    filmcraft_restore::frame::with_planes(frame, &rr.apply(&p)).map(Arc::new).unwrap_or_else(|| frame.clone())
}

/// `frame` (the source's picture at `time`, `raw` before VHS Repair) after Field Options; None =
/// use it unchanged.
#[allow(clippy::too_many_arguments)]
fn process(
    project: &Project,
    item: ItemId,
    src: &SharedSource,
    raw: &Arc<VideoFrame>,
    frame: &Arc<VideoFrame>,
    repair: Option<&VhsRepair>,
    time: Tick,
    scale: f32,
    fo: FieldOptions,
) -> Option<Arc<VideoFrame>> {
    let full_h = src.info().video.as_ref()?.height;
    if frame.height != full_h || frame.height < 2 {
        return None;
    }
    match fo.processing {
        FieldProcessing::None => None,
        FieldProcessing::FlickerRemoval => {
            let p = filmcraft_restore::frame::to_planes(frame)?;
            filmcraft_restore::frame::with_planes(frame, &p.map(deinterlace::flicker_filter)).map(Arc::new)
        }
        FieldProcessing::AlwaysDeinterlace => {
            let mut order = effective_order(project, item, src)?;
            if fo.reverse_field_dominance {
                order = order.reversed();
            }
            let rate = src.info().frame_rate();
            if rate.frame_duration().0 <= 0 {
                return None;
            }
            let f = rate.frame_at(time);
            let start = rate.tick_of(f);
            let dur = (rate.tick_of(f.saturating_add(1)) - start).0;
            // the second half of the frame period shows the second field
            let second = dur > 0 && (time - start).0.saturating_mul(2) >= dur;
            let neighbour = |g: i64| -> Option<Arc<VideoFrame>> {
                if g < 0 {
                    return None;
                }
                let n = src.video_frame(FrameRequest { time: rate.tick_of(g), scale }).ok()?;
                // a source clamps requests past its ends to the end frame: that is not a neighbour
                let same = Arc::ptr_eq(&n, raw) || (n.pts == raw.pts && raw.pts != Tick::ZERO);
                (!same && n.width == raw.width && n.height == raw.height).then(|| repaired(src, &n, repair))
            };
            let (prev, next) = (neighbour(f.saturating_sub(1)), neighbour(f.saturating_add(1)));
            let planes = |x: &Option<Arc<VideoFrame>>| x.as_ref().and_then(|v| filmcraft_restore::frame::to_planes(v));
            let cur = filmcraft_restore::frame::to_planes(frame)?;
            let out = deinterlace::bob_yuv(planes(&prev).as_ref(), &cur, planes(&next).as_ref(), order.field(second), !second);
            filmcraft_restore::frame::with_planes(frame, &out).map(Arc::new)
        }
    }
}

/// The scan of a media item's frames: None = progressive, else the order of its fields.
pub fn effective_order(project: &Project, item: ItemId, src: &SharedSource) -> Option<FieldOrder> {
    let interpreted = match project.item(item).map(|i| &i.kind) {
        Some(ItemKind::Media(m)) => m.interpret.field_order,
        _ => None,
    };
    let known = interpreted.or_else(|| metadata_order(&src.info().video.as_ref()?.pixel_format));
    match known {
        Some(SourceFieldOrder::Progressive) => None,
        Some(SourceFieldOrder::UpperFirst) => Some(FieldOrder::UpperFirst),
        Some(SourceFieldOrder::LowerFirst) => Some(FieldOrder::LowerFirst),
        None => Some(detected_order(item, src).unwrap_or_else(|| fallback_order(src))),
    }
}

/// The field order a file's pixel-format description states (the decoders write
/// "interlaced (upper field first)" / "(lower field first)").
pub fn metadata_order(pixel_format: &str) -> Option<SourceFieldOrder> {
    let p = pixel_format.to_ascii_lowercase();
    if p.contains("upper field first") || p.contains("top field first") {
        Some(SourceFieldOrder::UpperFirst)
    } else if p.contains("lower field first") || p.contains("bottom field first") {
        Some(SourceFieldOrder::LowerFirst)
    } else {
        None
    }
}

/// When the pictures give no answer: DV is lower field first by definition of the format; most
/// other SD captures (capture cards, DVD recorders) are upper field first.
fn fallback_order(src: &SharedSource) -> FieldOrder {
    let dv = src.info().video.as_ref().is_some_and(|v| v.codec.to_ascii_uppercase().contains("DV") && !v.codec.to_ascii_uppercase().contains("DNX"));
    if dv { FieldOrder::LowerFirst } else { FieldOrder::UpperFirst }
}

/// Keyed by media item and the open source's address. The entry holds a weak reference to that
/// source: while it lives the address cannot be reused by another source, and an entry whose
/// source is gone (or is a different one) is measured again.
type OrderCache = Mutex<HashMap<(ItemId, usize), (Weak<dyn MediaSource>, Option<FieldOrder>)>>;

fn order_cache() -> &'static OrderCache {
    static C: OnceLock<OrderCache> = OnceLock::new();
    C.get_or_init(Default::default)
}

/// [`detect`]'s answer for a media item, measured once per item and open source.
fn detected_order(item: ItemId, src: &SharedSource) -> Option<FieldOrder> {
    let key = (item, Arc::as_ptr(src) as *const () as usize);
    if let Some((w, o)) = order_cache().lock().unwrap_or_else(PoisonError::into_inner).get(&key)
        && w.upgrade().is_some_and(|live| Arc::ptr_eq(&live, src))
    {
        return *o;
    }
    let o = detect(src).order;
    let mut c = order_cache().lock().unwrap_or_else(PoisonError::into_inner);
    // drop entries of sources that are gone (and everything, if it still grows too large)
    c.retain(|_, (w, _)| w.strong_count() > 0);
    if c.len() > 4096 {
        c.clear();
    }
    c.insert(key, (Arc::downgrade(src), o));
    o
}

/// Frames per sampled stretch, and stretches per clip.
const RUN: i64 = 6;
const STRETCHES: [f64; 4] = [0.1, 0.35, 0.6, 0.85];

/// Frames of a source for measuring: a few short stretches spread over the clip, decoded at full
/// size, as Y'CbCr planes.
pub fn sample_frames(src: &SharedSource) -> Vec<Vec<filmcraft_restore::YuvPlanes>> {
    let info = src.info();
    let rate = info.frame_rate();
    let total = if rate.frame_duration().0 > 0 { rate.frame_at(info.duration).max(0) } else { 0 };
    let mut starts: Vec<i64> = STRETCHES.iter().map(|f| ((total as f64 * f) as i64).min((total - RUN).max(0))).collect();
    starts.dedup();
    starts
        .into_iter()
        .map(|s| {
            (s..s + RUN)
                .filter_map(|g| src.video_frame(FrameRequest::full(rate.tick_of(g))).ok())
                .filter_map(|f| filmcraft_restore::frame::to_planes(&f))
                .collect()
        })
        .collect()
}

/// Measure a capture's head-switching noise, chroma delay and levels from its pictures
/// ([`vhs::analyze`] on [`sample_frames`]).
pub fn analyze_vhs(src: &SharedSource) -> vhs::Analysis {
    let frames: Vec<_> = sample_frames(src).into_iter().flatten().collect();
    vhs::analyze(&frames)
}

/// Measure a source's field order from its pictures: a few short stretches spread over the clip
/// (decoded at full size), combined by [`field_order::combine`].
pub fn detect(src: &SharedSource) -> Detection {
    let parts: Vec<Detection> = sample_frames(src).into_iter().map(|run| field_order::detect(&run.into_iter().map(|p| p.y).collect::<Vec<_>>())).collect();
    field_order::combine(&parts)
}

/// Forget measured field orders (after a relink or replace).
pub fn clear_field_order_cache() {
    order_cache().lock().unwrap_or_else(PoisonError::into_inner).clear();
}
