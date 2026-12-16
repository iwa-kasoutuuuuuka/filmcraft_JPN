//! Sequence ▸ Add End Screen: the last seconds of a video made ready for a platform's end-screen
//! elements (next video, playlist, subscribe), as ordinary timeline data.
//!
//! `sequence.addEndScreen {seconds=10 (5..20), title?, subscribe=true, layout, background, color?,
//! extend=true, track?}`:
//!
//! - **where**: `extend` (the default) adds `seconds` after the end of the sequence; `extend: false`
//!   uses the last `seconds` instead;
//! - **background**: `blur` = a freeze of the last frame (the frame the end screen starts on when
//!   not extending) under a Gaussian Blur that grows in over the fade, darkened a little; `dark`
//!   and `color` = a plain rectangle. A sequence without video under it gets `dark`;
//! - **elements**: a graphic clip with rounded, outlined placeholder boxes (`"次の動画"`,
//!   `"再生リスト"`) where the platform puts its video and playlist cards, and a circle
//!   (`"チャンネル登録"`) for the subscribe button, laid out by [`plan`] relative to the frame (so
//!   4K and 1080p match; a tall frame stacks them) in the lower two thirds, away from the edges;
//!   the title is at the top. No pictures are used: every shape is a graphic layer;
//! - **fade**: everything fades in over half a second;
//! - **music**: Music clips (Essential Sound) that reach the old end are lengthened, as far as
//!   their file goes, when the screen is added after the sequence;
//! - one undo step, "Add End Screen". Auto Edit runs it as `endScreen`, before the music.

use filmcraft_project::{ClipId, EffectInstance, ItemKind, Keyframe, ParamValue, Sequence, TrackItem};
use filmcraft_time::{Tick, TimeRange};
use serde_json::{Value, json};

use crate::commands::{CommandSpec, bad, has_seq, str_p};
use crate::{EngineError, Result, Session};

pub const CMD: &str = "sequence.addEndScreen";
/// The default title.
pub const DEFAULT_TITLE: &str = "ご視聴ありがとうございました";
const MIN_SECONDS: f64 = 5.0;
const MAX_SECONDS: f64 = 20.0;
const MAX_TITLE_CHARS: usize = 120;
/// Everything fades in over this long.
const FADE_SECONDS: f64 = 0.5;

pub(crate) fn commands() -> Vec<CommandSpec> {
    vec![CommandSpec {
        id: CMD,
        label: "Add End Screen",
        menu: &["Sequence"],
        shortcut: None,
        params: r##"{"seconds":5..20=10,"title":str?="ご視聴ありがとうございました","subscribe":bool=true,"layout":"twoVideos"|"oneVideo"|"videoAndPlaylist"="twoVideos","background":"blur"|"dark"|"color"="blur","color":"#rrggbb"?,"extend":bool=true,"track":"V3"|id?}"##,
        enabled: has_seq,
        run: add_end_screen,
        journal: true,
    }]
}

/// Which boxes the end screen holds.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Layout {
    TwoVideos,
    OneVideo,
    VideoAndPlaylist,
}

impl Layout {
    pub fn name(self) -> &'static str {
        match self {
            Layout::TwoVideos => "twoVideos",
            Layout::OneVideo => "oneVideo",
            Layout::VideoAndPlaylist => "videoAndPlaylist",
        }
    }
    /// Labels of the boxes, in order.
    pub fn labels(self) -> &'static [&'static str] {
        match self {
            Layout::TwoVideos => &["次の動画", "次の動画"],
            Layout::OneVideo => &["次の動画"],
            Layout::VideoAndPlaylist => &["次の動画", "再生リスト"],
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Background {
    Blur,
    Dark,
    Color,
}

impl Background {
    pub fn name(self) -> &'static str {
        match self {
            Background::Blur => "blur",
            Background::Dark => "dark",
            Background::Color => "color",
        }
    }
}

/// The validated parameters.
#[derive(Clone, Debug)]
pub struct EndScreenParams {
    pub seconds: f64,
    pub title: String,
    pub subscribe: bool,
    pub layout: Layout,
    pub background: Background,
    pub color: String,
    pub extend: bool,
}

/// Checks the parameters (`p` may be `{}`); a hostile value is an error, never a panic.
pub fn parse(p: &Value) -> Result<EndScreenParams> {
    let seconds = match p.get("seconds") {
        None | Some(Value::Null) => 10.0,
        Some(v) => v
            .as_f64()
            .filter(|x| x.is_finite() && (MIN_SECONDS..=MAX_SECONDS).contains(x))
            .ok_or_else(|| bad(CMD, format!("`seconds` must be a number from {MIN_SECONDS} to {MAX_SECONDS}")))?,
    };
    let title = match p.get("title") {
        None | Some(Value::Null) => DEFAULT_TITLE.to_string(),
        Some(Value::String(t)) if t.chars().count() <= MAX_TITLE_CHARS && !t.chars().any(|c| c.is_control() && c != '\n') => t.trim().to_string(),
        Some(_) => return Err(bad(CMD, format!("`title` must be text of at most {MAX_TITLE_CHARS} characters"))),
    };
    let flag = |k: &str, default: bool| -> Result<bool> {
        match p.get(k) {
            None | Some(Value::Null) => Ok(default),
            Some(v) => v.as_bool().ok_or_else(|| bad(CMD, format!("`{k}` must be true or false"))),
        }
    };
    let layout = match str_p(p, "layout") {
        None | Some("twoVideos") => Layout::TwoVideos,
        Some("oneVideo") => Layout::OneVideo,
        Some("videoAndPlaylist") => Layout::VideoAndPlaylist,
        Some(x) => return Err(bad(CMD, format!("unknown layout `{x}` (twoVideos, oneVideo or videoAndPlaylist)"))),
    };
    if p.get("layout").is_some_and(|v| !v.is_null() && !v.is_string()) {
        return Err(bad(CMD, "`layout` must be twoVideos, oneVideo or videoAndPlaylist"));
    }
    let background = match str_p(p, "background") {
        None | Some("blur") => Background::Blur,
        Some("dark") => Background::Dark,
        Some("color") => Background::Color,
        Some(x) => return Err(bad(CMD, format!("unknown background `{x}` (blur, dark or color)"))),
    };
    if p.get("background").is_some_and(|v| !v.is_null() && !v.is_string()) {
        return Err(bad(CMD, "`background` must be blur, dark or color"));
    }
    let color = match p.get("color") {
        None | Some(Value::Null) => "#1b2a4a".to_string(),
        Some(Value::String(c)) if crate::finishing::is_hex_colour(c) => c.clone(),
        Some(_) => return Err(bad(CMD, "`color` must be #rrggbb")),
    };
    Ok(EndScreenParams { seconds, title, subscribe: flag("subscribe", true)?, layout, background, color, extend: flag("extend", true)? })
}

// ---------------------------------------------------------------- layout

/// A box or circle: centre and size, in frame pixels.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Rect {
    pub cx: f64,
    pub cy: f64,
    pub w: f64,
    pub h: f64,
}

impl Rect {
    pub fn left(&self) -> f64 {
        self.cx - self.w / 2.0
    }
    pub fn right(&self) -> f64 {
        self.cx + self.w / 2.0
    }
    pub fn top(&self) -> f64 {
        self.cy - self.h / 2.0
    }
    pub fn bottom(&self) -> f64 {
        self.cy + self.h / 2.0
    }
    pub fn overlaps(&self, o: &Rect) -> bool {
        self.left() < o.right() && o.left() < self.right() && self.top() < o.bottom() && o.top() < self.bottom()
    }
}

/// Where the elements go in a `w` × `h` frame.
#[derive(Clone, Debug, PartialEq)]
pub struct Plan {
    /// 16:9 boxes with their labels.
    pub boxes: Vec<(Rect, &'static str)>,
    /// The subscribe circle (`w == h`).
    pub circle: Option<Rect>,
    /// Centre of the title and the largest size of its text.
    pub title_y: f64,
    pub title_size: f64,
}

/// Lays the elements out relative to the frame: boxes and circle in the lower two thirds, at least
/// a tenth of the frame from the sides; a tall frame (taller than 1.05 × its width) stacks them.
pub fn plan(w: f64, h: f64, layout: Layout, subscribe: bool) -> Plan {
    let (w, h) = (w.max(1.0), h.max(1.0));
    let labels = layout.labels();
    let mut boxes = Vec::new();
    let mut circle = None;
    if h > w * 1.05 {
        // stacked, from 0.35 h down to 0.93 h
        let gap = 0.025 * h;
        let base_bw = if layout == Layout::OneVideo { 0.78 * w } else { 0.62 * w };
        let base_d = 0.26 * w;
        let n = labels.len() as f64;
        let total = n * base_bw * 9.0 / 16.0 + if subscribe { base_d } else { 0.0 } + gap * (n - 1.0 + if subscribe { 1.0 } else { 0.0 });
        let k = (0.58 * h / total.max(1.0)).min(1.0);
        let (bw, d) = (base_bw * k, base_d * k);
        let bh = bw * 9.0 / 16.0;
        let mut y = 0.35 * h;
        for l in labels {
            boxes.push((Rect { cx: w / 2.0, cy: y + bh / 2.0, w: bw, h: bh }, *l));
            y += bh + gap;
        }
        if subscribe {
            circle = Some(Rect { cx: w / 2.0, cy: y + d / 2.0, w: d, h: d });
        }
    } else if layout == Layout::OneVideo {
        let bw = (0.44 * w).min(0.46 * h * 16.0 / 9.0);
        let bh = bw * 9.0 / 16.0;
        let cx = if subscribe { 0.34 * w } else { 0.5 * w };
        boxes.push((Rect { cx, cy: 0.58 * h, w: bw, h: bh }, labels.first().copied().unwrap_or("")));
        if subscribe {
            let d = (0.26 * h).min(0.2 * w);
            circle = Some(Rect { cx: 0.76 * w, cy: 0.58 * h, w: d, h: d });
        }
    } else {
        let bw = 0.32 * w;
        let bh = bw * 9.0 / 16.0;
        for (i, l) in labels.iter().enumerate() {
            let cx = if i == 0 { 0.26 * w } else { 0.74 * w };
            boxes.push((Rect { cx, cy: 0.58 * h, w: bw, h: bh }, *l));
        }
        if subscribe {
            let d = (0.24 * h).min(0.9 * 0.16 * w);
            circle = Some(Rect { cx: 0.5 * w, cy: 0.58 * h, w: d, h: d });
        }
    }
    let portrait = h > w * 1.05;
    Plan { boxes, circle, title_y: if portrait { 0.17 * h } else { 0.15 * h }, title_size: if portrait { 0.07 * w } else { 0.075 * h } }
}

/// Text size that keeps `text` inside 88 % of `w` on one line: wide characters count 1 em, others 0.55.
fn fit_size(text: &str, base: f64, w: f64) -> f64 {
    let em: f64 = text.chars().map(|c| if c.is_ascii() { 0.55 } else { 1.0 }).sum();
    if em <= 0.0 { base } else { base.min(0.88 * w / em).max(4.0) }
}

// ---------------------------------------------------------------- the command

fn is_free(q: &Sequence, idx: usize, range: &TimeRange) -> bool {
    q.video_tracks.get(idx).is_some_and(|t| !t.locked && !t.items.iter().any(|i| i.range().overlaps(range)))
}

/// The footage clip to freeze at `t`: the topmost video-track clip of a media file there; when
/// `last` and there is none, the one that ends latest (frozen on its last frame).
fn hold_source(s: &Session, t: Tick, last: bool, frame: Tick) -> Option<(TrackItem, Tick)> {
    let q = s.active_sequence()?;
    let footage = |i: &TrackItem| i.enabled && s.project.item(i.item).is_some_and(|x| matches!(x.kind, ItemKind::Media(_)) && x.has_video());
    for tr in q.video_tracks.iter().rev() {
        if let Some(it) = tr.items.iter().find(|i| i.start <= t && t < i.end() && footage(i)) {
            return Some((it.clone(), it.moving_source_time_at(t).max(Tick::ZERO)));
        }
    }
    if last {
        let it = q.video_tracks.iter().flat_map(|t| t.items.iter()).filter(|i| footage(i)).max_by_key(|i| i.end())?;
        return Some((it.clone(), it.moving_source_time_at((it.end() - frame).max(it.start)).max(Tick::ZERO)));
    }
    None
}

/// A parameter of `e` animated from `from` at `t0` to `to` at `t1`.
fn animate(e: &mut EffectInstance, param: &str, t0: Tick, t1: Tick, from: f64, to: f64) {
    if let Some(p) = e.params.get_mut(param) {
        p.value = ParamValue::Float(from);
        p.keyframes = vec![Keyframe::new(t0, ParamValue::Float(from)), Keyframe::new(t1, ParamValue::Float(to))];
    }
}

fn add_end_screen(s: &mut Session, p: &Value) -> Result<Value> {
    let prm = parse(p)?;
    let (rate, w, h, old_end) = {
        let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
        (q.settings.frame_rate, q.settings.width, q.settings.height, q.duration())
    };
    let frame = rate.frame_duration();
    let len = rate.snap_nearest(Tick::from_seconds_f64(prm.seconds)).max(frame);
    if old_end <= Tick::ZERO && !prm.extend {
        return Err(bad(CMD, "the sequence is empty"));
    }
    if !prm.extend && old_end < len {
        return Err(bad(CMD, format!("the sequence is shorter than {} seconds: lower `seconds` or use `extend`", prm.seconds)));
    }
    let start = if prm.extend { old_end } else { old_end - len };
    let range = TimeRange::new(start, len);
    let fade = rate.snap_nearest(Tick::from_seconds_f64(FADE_SECONDS)).max(frame).min(len);

    let n0 = s.history.undo.len();
    let active0 = s.state.active_sequence;
    let built = (|| -> Result<Value> {
        // the freeze under a blurred background
        let mut background = prm.background;
        let mut note = Value::Null;
        let hold = if background == Background::Blur {
            let at = if prm.extend { (old_end - frame).max(Tick::ZERO) } else { start };
            let h = hold_source(s, at, prm.extend, frame);
            if h.is_none() {
                background = Background::Dark;
                note = json!("no video to blur: a dark background is used");
            }
            h
        } else {
            None
        };

        // tracks: `track` for the graphics (the freeze goes on a free one below), else new ones
        let given = crate::commands::dest_track_p(s, p, "track", true, CMD)?;
        let (gfx_idx, freeze_idx) = match given {
            Some(id) => {
                let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
                let gi = q.video_tracks.iter().position(|t| t.id == id).ok_or_else(|| bad(CMD, "`track` must be a video track"))?;
                if !is_free(q, gi, &range) {
                    return Err(bad(CMD, format!("V{} is locked or not free for the end screen", gi + 1)));
                }
                let fi = if hold.is_some() { (0..gi).rev().find(|&i| is_free(q, i, &range)) } else { None };
                (gi, fi)
            }
            None => {
                let need = if hold.is_some() { 2 } else { 1 };
                s.execute("sequence.addTracks", json!({"video": need, "audio": 0}))?;
                let n = s.active_sequence().map_or(0, |q| q.video_tracks.len());
                if n < need {
                    return Err(EngineError::Other("end screen: no video track could be added".into()));
                }
                if need == 2 { (n - 1, Some(n - 2)) } else { (n - 1, None) }
            }
        };
        if hold.is_some() && freeze_idx.is_none() {
            background = Background::Dark;
            note = json!("no free track below the end screen for the blurred freeze: a dark background is used");
        }

        // the blurred freeze of the frame
        let mut freeze_clip = None;
        if let (Some((src, held)), Some(fi), true) = (hold, freeze_idx, background == Background::Blur) {
            let blur_px = 30.0 * f64::from(h.max(1)) / 1080.0;
            freeze_clip = Some(s.edit_sequence("Add End Screen Background", |q, ctx, _| {
                let mut seg = src.clone();
                seg.id = ClipId(ctx.alloc());
                seg.name = format!("{} (End Screen)", src.name);
                seg.start = start;
                seg.duration = len;
                seg.source_in = held;
                seg.speed = 1.0;
                seg.reverse = false;
                seg.frame_hold = Some(held);
                seg.link = None;
                seg.group = None;
                seg.markers.clear();
                seg.multicam = None;
                seg.enabled = true;
                let mut blur = crate::presets::effect_instance("gaussian_blur");
                animate(&mut blur, "blurriness", held, held + fade, 0.0, blur_px);
                if let Some(pr) = blur.params.get_mut("repeat_edge") {
                    pr.value = ParamValue::Bool(true);
                }
                // standard effects go before the intrinsic ones (render order)
                let at = seg.effects.iter().position(|e| e.def().is_some_and(|d| d.intrinsic)).unwrap_or(seg.effects.len());
                seg.effects.insert(at, blur);
                let id = seg.id;
                let tr = q.video_tracks.get_mut(fi).ok_or_else(|| bad(CMD, "the track went away"))?;
                tr.items.push(seg);
                tr.sort();
                Ok(id)
            })?);
        }

        // the graphic: background, elements, title
        let (fw, fh) = (f64::from(w), f64::from(h));
        let short = fw.min(fh);
        let pl = plan(fw, fh, prm.layout, prm.subscribe);
        let stroke = (0.0045 * short).max(2.0);
        let base = json!({"time": start.0, "seconds": len.seconds()});
        let mut clip: Option<u64> = None;
        let mut layers: Vec<Value> = Vec::new();
        let mut shape = |s: &mut Session, name: &str, kind: &str, r: &Rect, props: Value| -> Result<()> {
            let mut q = json!({"shape": kind, "position": [r.cx, r.cy], "size": [r.w, r.h]});
            match clip {
                Some(c) => q["clip"] = json!(c),
                None => {
                    q["time"] = base["time"].clone();
                    q["seconds"] = base["seconds"].clone();
                    q["track"] = json!(gfx_idx);
                }
            }
            let r0 = s.execute("graphics.newShape", q)?;
            let c = r0["clip"].as_u64().ok_or_else(|| EngineError::Other("end screen: no graphic clip".into()))?;
            clip = Some(c);
            let mut props = props;
            props["name"] = json!(name);
            s.execute("graphics.set", json!({"clip": c, "layer": r0["layer"], "props": props, "time": start.0}))?;
            layers.push(json!({"name": name, "kind": kind, "layer": r0["layer"], "x": r.cx, "y": r.cy, "w": r.w, "h": r.h}));
            Ok(())
        };
        let frame_rect = Rect { cx: fw / 2.0, cy: fh / 2.0, w: fw, h: fh };
        match background {
            Background::Blur => {
                shape(s, "End Screen Dim", "rectangle", &frame_rect, json!({"fill": true, "fill_color": "#000000", "stroke": false, "opacity": 45.0}))?
            }
            Background::Dark => shape(s, "End Screen Background", "rectangle", &frame_rect, json!({"fill": true, "fill_color": "#0d0f14", "stroke": false}))?,
            Background::Color => shape(s, "End Screen Background", "rectangle", &frame_rect, json!({"fill": true, "fill_color": prm.color, "stroke": false}))?,
        }
        // a see-through fill (layer opacity) under the outline: the renderer ignores a fill colour's alpha
        for (i, (r, _)) in pl.boxes.iter().enumerate() {
            let radius = 0.08 * r.h;
            let fill = json!({"fill": true, "fill_color": "#ffffff", "stroke": false, "corner_radius": radius, "opacity": 14.0});
            shape(s, &format!("End Screen Box {} Fill", i + 1), "rectangle", r, fill)?;
            let outline =
                json!({"fill": false, "stroke": true, "stroke_color": "#ffffff", "stroke_width": stroke, "stroke_type": "Center", "corner_radius": radius});
            shape(s, &format!("End Screen Box {}", i + 1), "rectangle", r, outline)?;
        }
        if let Some(r) = &pl.circle {
            shape(s, "End Screen Subscribe Fill", "ellipse", r, json!({"fill": true, "fill_color": "#ff5a5f", "stroke": false, "opacity": 22.0}))?;
            shape(
                s,
                "End Screen Subscribe",
                "ellipse",
                r,
                json!({"fill": false, "stroke": true, "stroke_color": "#ff5a5f", "stroke_width": stroke, "stroke_type": "Center"}),
            )?;
        }
        let mut text = |s: &mut Session, name: &str, text: &str, cx: f64, cy: f64, size: f64, color: &str, shadow: bool| -> Result<()> {
            let c = clip.ok_or_else(|| EngineError::Other("end screen: no graphic clip".into()))?;
            let r0 = s.execute("graphics.newText", json!({"text": text, "clip": c, "position": [cx, cy], "size": size}))?;
            let props = json!({"name": name, "font_style": "Bold", "fill_color": color, "align": "center", "position": [cx, cy], "shadow": shadow});
            s.execute("graphics.set", json!({"clip": c, "layer": r0["layer"], "props": props, "time": start.0}))?;
            layers.push(json!({"name": name, "kind": "text", "layer": r0["layer"], "text": text, "x": cx, "y": cy, "size": size}));
            Ok(())
        };
        for (r, label) in &pl.boxes {
            let size = (r.h * 0.16).min(r.w * 0.12);
            text(s, &format!("{label} label"), label, r.cx, r.cy, size, "#ffffff", false)?;
        }
        if let Some(r) = &pl.circle {
            text(s, "チャンネル登録 label", "チャンネル登録", r.cx, r.cy, r.w * 0.105, "#ffffff", false)?;
        }
        if !prm.title.is_empty() {
            let size = fit_size(&prm.title, pl.title_size, fw);
            text(s, "End Screen Title", &prm.title, fw / 2.0, pl.title_y, size, "#ffffff", true)?;
        }
        let gfx = clip.ok_or_else(|| EngineError::Other("end screen: no graphic clip".into()))?;

        // everything fades in
        s.edit_sequence("Fade In End Screen", |q, _, st| {
            let (_, it) = q.find_item_mut(ClipId(gfx)).ok_or(filmcraft_edit::EditError::NoItem(ClipId(gfx)))?;
            let t0 = it.source_in;
            if let Some(e) = it.effect_mut("opacity") {
                animate(e, "opacity", t0, t0 + fade, 0.0, 100.0);
            }
            st.selection = vec![ClipId(gfx)];
            Ok(())
        })?;

        // the music keeps going: Music clips that reach the old end are lengthened as far as their file allows
        let mut music = Vec::new();
        if prm.extend && old_end > Tick::ZERO {
            let plan: Vec<(ClipId, Tick)> = s
                .active_sequence()
                .map(|q| {
                    q.audio_tracks
                        .iter()
                        .filter(|t| !t.locked)
                        .flat_map(|t| t.items.iter())
                        .filter(|i| i.essential.as_ref().is_some_and(|e| e.kind == filmcraft_project::essential::AudioType::Music))
                        .filter(|i| i.end() <= old_end && i.end() + frame > old_end && i.speed > 0.0 && !i.reverse)
                        .filter_map(|i| {
                            let file = s.project.item(i.item)?.duration();
                            let spare = Tick(((file - i.source_out()).0.max(0) as f64 / i.speed) as i64);
                            let add = rate.snap(spare.min(len));
                            (add >= frame).then_some((i.id, add))
                        })
                        .collect()
                })
                .unwrap_or_default();
            if !plan.is_empty() {
                s.edit_sequence("Extend Music", |q, _, _| {
                    for (c, add) in &plan {
                        if let Some((_, it)) = q.find_item_mut(*c) {
                            it.duration += *add;
                            music.push(json!({"clip": c.0, "added": add.0, "addedSeconds": add.seconds()}));
                        }
                    }
                    Ok(())
                })?;
            }
        }

        let new_end = s.active_sequence().map(|q| q.duration()).unwrap_or_default();
        Ok(json!({
            "clip": gfx, "freezeClip": freeze_clip.map(|c| c.0), "track": gfx_idx, "layout": prm.layout.name(), "background": background.name(),
            "start": start.0, "startSeconds": start.seconds(), "duration": len.0, "seconds": len.seconds(), "extended": prm.extend,
            "boxes": pl.boxes.len(), "subscribe": pl.circle.is_some(), "layers": layers, "music": music,
            "sequenceDuration": new_end.0, "sequenceSeconds": new_end.seconds(), "note": note,
            "frame": [w, h], "fadeSeconds": fade.seconds(), "rate": rate.as_f64(),
        }))
    })();
    match built {
        Ok(r) => {
            crate::clip_ops::collapse_history(s, n0, "Add End Screen");
            Ok(r)
        }
        Err(e) => {
            while s.history.undo.len() > n0 {
                s.undo();
            }
            s.state.active_sequence = active0;
            Err(e)
        }
    }
}
