//! Analogue and interlaced footage: Interpret Footage ▸ VHS Repair, then Field Options (Always
//! Deinterlace, Flicker Removal), applied to the decoded Y'CbCr frame before colour management, for
//! both the CPU compositor and the GPU plan.
//!
//! **VHS Repair** ([`filmcraft_restore::vhs`]) runs first, in two stages: the one-frame repairs
//! (levels, line jitter, chroma delay and bleed, head-switching noise) on every frame, then the
//! repairs that read neighbouring frames (dropouts, dot crawl, noise, flicker) on a window of
//! those. Both stages are cached per source frame, so the deinterlacer's neighbours and the two
//! fields of a 59.94p sequence reuse the work. The deinterlacer sees repaired pictures.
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

use std::collections::{HashMap, VecDeque};
use std::hash::{Hash, Hasher};
use std::sync::{Arc, Mutex, OnceLock, PoisonError, Weak};

use filmcraft_frame::VideoFrame;
use filmcraft_media::{FrameRequest, MediaSource, SharedSource};
use filmcraft_project::{FieldOptions, FieldProcessing, HeadSwitchFill, ItemId, ItemKind, Project, SourceFieldOrder, TrackItem, VhsRepair};
use filmcraft_restore::field_order::{self, Detection};
use filmcraft_restore::{FieldOrder, YuvPlanes, deinterlace, vhs};
use filmcraft_time::Tick;

/// The decoded frame at media `time` of a track item's source with its footage's VHS Repair and
/// the clip's Field Options applied.
pub(crate) fn fetch(project: &Project, item: &TrackItem, src: &SharedSource, time: Tick, scale: f32) -> Option<Arc<VideoFrame>> {
    let raw = src.video_frame(FrameRequest { time, scale }).ok()?;
    let vhs = vhs_repair(project, item.item).and_then(|r| Vhs::new(project, item.item, src, &r, &raw, scale));
    let rate = src.info().frame_rate();
    let index = if rate.frame_duration().0 > 0 { rate.frame_at(time) } else { 0 };
    let frame = match &vhs {
        Some(v) => v.frame(&raw, index),
        None => raw.clone(),
    };
    let Some(fo) = item.field_options else { return Some(frame) };
    Some(process(project, item.item, src, &raw, &frame, vhs.as_ref(), time, scale, fo).unwrap_or(frame))
}

/// A media item's Interpret Footage ▸ VHS Repair, when it changes anything.
fn vhs_repair(project: &Project, item: ItemId) -> Option<VhsRepair> {
    match project.item(item).map(|i| &i.kind) {
        Some(ItemKind::Media(m)) => m.interpret.vhs.filter(|r| !r.is_identity()),
        _ => None,
    }
}

/// VHS Repair of one source at one decode size.
struct Vhs<'a> {
    src: &'a SharedSource,
    item: ItemId,
    spatial: vhs::Repair,
    temporal: vhs::Temporal,
    interlaced: bool,
    scale: f32,
    /// Frames in the source (window frames past the end do not exist).
    total: i64,
    /// Hash of the settings, part of the cache key.
    hash: u64,
}

impl<'a> Vhs<'a> {
    /// The repair scaled to `frame`'s size (proxies and reduced-resolution decodes hide the same
    /// part of the picture); None for frames that are not planar Y'CbCr.
    fn new(project: &Project, item: ItemId, src: &'a SharedSource, r: &VhsRepair, frame: &VideoFrame, scale: f32) -> Option<Vhs<'a>> {
        let info = src.info();
        let v = info.video.as_ref()?;
        let (fw, fh) = (frame.width.max(1) as f32, frame.height.max(1) as f32);
        let (sw, sh) = (v.width.max(1) as f32, v.height.max(1) as f32);
        let lines = if r.head_switch_lines == 0 { 0 } else { (r.head_switch_lines as f32 * fh / sh).ceil().max(1.0) as usize };
        let spatial = vhs::Repair {
            head_switch_lines: lines,
            fill: match r.head_switch_fill {
                HeadSwitchFill::Black => vhs::Fill::Black,
                HeadSwitchFill::Extend => vhs::Fill::Extend,
            },
            chroma_delay: r.chroma_delay * fw / sw,
            black: r.black / 255.0,
            white: r.white / 255.0,
            line_jitter: r.line_jitter,
            chroma_bleed: r.chroma_bleed * fw / sw,
        };
        let temporal = vhs::Temporal { dropouts: r.dropouts, dot_crawl: r.dot_crawl, flicker: r.flicker, denoise: r.denoise }.sanitized();
        // fields only survive at the full height
        let interlaced = frame.height == v.height && effective_order(project, item, src).is_some();
        let rate = info.frame_rate();
        let total = if rate.frame_duration().0 > 0 { rate.frame_at(info.duration).max(0) } else { 0 };
        let mut h = std::collections::hash_map::DefaultHasher::new();
        format!("{spatial:?}{temporal:?}{interlaced}").hash(&mut h);
        (frame.width, frame.height).hash(&mut h);
        Some(Vhs { src, item, spatial, temporal, interlaced, scale, total, hash: h.finish() })
    }

    /// `raw` (the source's frame number `index`) repaired; `raw` itself when it is not planar
    /// Y'CbCr.
    fn frame(&self, raw: &Arc<VideoFrame>, index: i64) -> Arc<VideoFrame> {
        let Some(p) = self.stage2(index, Some(raw)) else { return raw.clone() };
        filmcraft_restore::frame::with_planes(raw, &p).map(Arc::new).unwrap_or_else(|| raw.clone())
    }

    fn key(&self, index: i64, stage: u8) -> CacheKey {
        CacheKey { src: Arc::as_ptr(self.src) as *const () as usize, item: self.item, index, scale: self.scale.to_bits(), hash: self.hash, stage }
    }

    /// Frame `index` with the one-frame repairs (`raw`: the frame, when already decoded).
    fn stage1(&self, index: i64, raw: Option<&Arc<VideoFrame>>) -> Option<Arc<YuvPlanes>> {
        if index < 0 || (self.total > 0 && index >= self.total) {
            return None;
        }
        let key = self.key(index, 1);
        if let Some(p) = cache_get(&key, self.src) {
            return Some(p);
        }
        let decoded;
        let f = match raw {
            Some(f) => f,
            None => {
                let rate = self.src.info().frame_rate();
                decoded = self.src.video_frame(FrameRequest { time: rate.tick_of(index), scale: self.scale }).ok()?;
                &decoded
            }
        };
        let planes = filmcraft_restore::frame::to_planes(f)?;
        let out = Arc::new(if self.spatial.is_identity() { planes } else { self.spatial.apply(&planes) });
        cache_put(key, self.src, out.clone());
        Some(out)
    }

    /// Frame `index` with every repair: the window repairs on the one-frame repaired frames around
    /// it.
    fn stage2(&self, index: i64, raw: Option<&Arc<VideoFrame>>) -> Option<Arc<YuvPlanes>> {
        let radius = self.temporal.radius() as i64;
        if radius == 0 {
            return self.stage1(index, raw);
        }
        let key = self.key(index, 2);
        if let Some(p) = cache_get(&key, self.src) {
            return Some(p);
        }
        let cur = self.stage1(index, raw)?;
        let window: Vec<Option<Arc<YuvPlanes>>> =
            (index - radius..=index + radius).map(|g| if g == index { Some(cur.clone()) } else { self.stage1(g, None) }).collect();
        let refs: Vec<Option<&YuvPlanes>> = window.iter().map(|w| w.as_deref()).collect();
        let out = Arc::new(self.temporal.apply(&refs, radius as usize, self.interlaced));
        cache_put(key, self.src, out.clone());
        Some(out)
    }
}

/// A repaired frame in the cache.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
struct CacheKey {
    src: usize,
    item: ItemId,
    index: i64,
    scale: u32,
    hash: u64,
    stage: u8,
}

type RepairCache = Mutex<VecDeque<(CacheKey, Weak<dyn MediaSource>, Arc<YuvPlanes>)>>;

/// The most bytes of repaired frames kept (most recently used first).
const CACHE_BYTES: usize = 384 << 20;

fn repair_cache() -> &'static RepairCache {
    static C: OnceLock<RepairCache> = OnceLock::new();
    C.get_or_init(Default::default)
}

fn cache_get(key: &CacheKey, src: &SharedSource) -> Option<Arc<YuvPlanes>> {
    let mut c = repair_cache().lock().unwrap_or_else(PoisonError::into_inner);
    let i = c.iter().position(|(k, w, _)| k == key && w.upgrade().is_some_and(|live| Arc::ptr_eq(&live, src)))?;
    let e = c.remove(i)?;
    let p = e.2.clone();
    c.push_front(e);
    Some(p)
}

fn cache_put(key: CacheKey, src: &SharedSource, p: Arc<YuvPlanes>) {
    let bytes = |p: &YuvPlanes| (p.y.data.len() + p.u.data.len() + p.v.data.len()) * 4;
    let mut c = repair_cache().lock().unwrap_or_else(PoisonError::into_inner);
    c.retain(|(k, w, _)| *k != key && w.strong_count() > 0);
    c.push_front((key, Arc::downgrade(src), p));
    let mut total = 0usize;
    let mut keep = 0usize;
    for (_, _, q) in c.iter() {
        total = total.saturating_add(bytes(q));
        if total > CACHE_BYTES && keep > 0 {
            break;
        }
        keep += 1;
    }
    c.truncate(keep);
}

/// Forget repaired frames (after a relink or replace).
pub fn clear_repair_cache() {
    repair_cache().lock().unwrap_or_else(PoisonError::into_inner).clear();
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
    vhs: Option<&Vhs>,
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
                (!same && n.width == raw.width && n.height == raw.height).then(|| match vhs {
                    Some(v) => v.frame(&n, g),
                    None => n,
                })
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

/// Measure a capture's damage from its pictures ([`vhs::analyze_runs`] on [`sample_frames`]).
/// `interlaced`: the frames hold two fields.
pub fn analyze_vhs(src: &SharedSource, interlaced: bool) -> vhs::Analysis {
    let runs = sample_frames(src);
    let slices: Vec<&[YuvPlanes]> = runs.iter().map(Vec::as_slice).collect();
    vhs::analyze_runs(&slices, interlaced)
}

/// Measure a source's field order from its pictures: a few short stretches spread over the clip
/// (decoded at full size), combined by [`field_order::combine`].
pub fn detect(src: &SharedSource) -> Detection {
    let parts: Vec<Detection> = sample_frames(src).into_iter().map(|run| field_order::detect(&run.into_iter().map(|p| p.y).collect::<Vec<_>>())).collect();
    field_order::combine(&parts)
}

/// Forget measured field orders and repaired frames (after a relink or replace).
pub fn clear_field_order_cache() {
    order_cache().lock().unwrap_or_else(PoisonError::into_inner).clear();
    clear_repair_cache();
}
