//! Caption layout and burn-in.
//!
//! [`overlay`] lays out the caption showing on a track at a time with the track's
//! [`CaptionStyle`] (size relative to a 1080-line frame, colour, background box, outline,
//! alignment, anchor and margin; WebVTT `line:N%` and `align:` cue settings override the style)
//! and rasterises it into a small premultiplied linear-light RGBA [`Overlay`] positioned in the
//! frame. Renderers composite overlays over the finished picture.

use filmcraft_color::srgb_to_linear;
use filmcraft_project::{Caption, CaptionAlign, CaptionAnchor, CaptionStyle, CaptionTrack, CaptionWord, Sequence, plain_text};
use filmcraft_time::Tick;

use filmcraft_text::{ParagraphStyle, TextStyle, layout, render};

/// A rendered caption: premultiplied linear-light RGBA f32 pixels at `(x, y)` in the frame.
#[derive(Clone, Debug, PartialEq)]
pub struct Overlay {
    pub x: i32,
    pub y: i32,
    pub w: usize,
    pub h: usize,
    pub px: Vec<f32>,
}

impl Overlay {
    /// Composite over a premultiplied RGBA f32 canvas of `cw`×`ch` pixels.
    pub fn composite_onto(&self, canvas: &mut [f32], cw: usize, ch: usize) {
        for y in 0..self.h {
            let cy = self.y + y as i32;
            if cy < 0 || cy >= ch as i32 {
                continue;
            }
            for x in 0..self.w {
                let cx = self.x + x as i32;
                if cx < 0 || cx >= cw as i32 {
                    continue;
                }
                let s = &self.px[(y * self.w + x) * 4..(y * self.w + x) * 4 + 4];
                if s[3] <= 0.0 {
                    continue;
                }
                let i = (cy as usize * cw + cx as usize) * 4;
                let k = 1.0 - s[3];
                for c in 0..4 {
                    canvas[i + c] = s[c] + canvas[i + c] * k;
                }
            }
        }
    }
}

/// The caption face: Inter SemiBold at `px`.
fn caption_style(px: f32) -> TextStyle {
    TextStyle { style: "SemiBold".into(), size: px, ..Default::default() }
}

fn measure(text: &str, px: f32) -> f32 {
    filmcraft_text::measure(text, &caption_style(px))
}

fn lin(c: [u8; 4]) -> [f32; 4] {
    let a = c[3] as f32 / 255.0;
    [srgb_to_linear(c[0] as f32 / 255.0) * a, srgb_to_linear(c[1] as f32 / 255.0) * a, srgb_to_linear(c[2] as f32 / 255.0) * a, a]
}

/// Word-wrap one line to `max_w` pixels.
fn wrap(line: &str, px: f32, max_w: f32) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    for word in line.split(' ') {
        let cand = if cur.is_empty() { word.to_string() } else { format!("{cur} {word}") };
        if !cur.is_empty() && measure(&cand, px) > max_w {
            out.push(std::mem::take(&mut cur));
            cur = word.to_string();
        } else {
            cur = cand;
        }
    }
    out.push(cur);
    out
}

/// Placement overrides from WebVTT cue settings.
fn vtt_overrides(settings: &str) -> (Option<f32>, Option<CaptionAlign>) {
    let mut line = None;
    let mut align = None;
    for kv in settings.split_whitespace() {
        let Some((k, v)) = kv.split_once(':') else { continue };
        match k {
            "line" => {
                let v = v.split(',').next().unwrap_or("");
                if let Some(p) = v.strip_suffix('%').and_then(|p| p.parse::<f32>().ok()) {
                    line = Some((p / 100.0).clamp(0.0, 1.0));
                }
            }
            "align" => {
                align = match v {
                    "start" | "left" => Some(CaptionAlign::Left),
                    "end" | "right" => Some(CaptionAlign::Right),
                    "center" | "middle" => Some(CaptionAlign::Center),
                    _ => None,
                }
            }
            _ => {}
        }
    }
    (line, align)
}

/// Where word `k` of `words` is in the laid-out `lines`: (line, byte start, byte end). The words
/// are looked for in order, so a word that appears twice is found where it is spoken; `None` when
/// the text no longer holds the words (it was edited after the timings were made).
fn locate_word(lines: &[String], words: &[CaptionWord], k: usize) -> Option<(usize, usize, usize)> {
    let (mut li, mut at) = (0usize, 0usize);
    for (i, w) in words.iter().enumerate().take(k.saturating_add(1)) {
        let plain = plain_text(&w.text);
        let needle = plain.trim();
        if needle.is_empty() {
            if i == k {
                return None;
            }
            continue;
        }
        loop {
            let line = lines.get(li)?;
            if let Some(pos) = line.get(at..).and_then(|rest| rest.find(needle)) {
                let start = at + pos;
                let end = start + needle.len();
                if i == k {
                    return Some((li, start, end));
                }
                at = end;
                break;
            }
            li += 1;
            at = 0;
        }
    }
    None
}

/// How much bigger an emphasized caption (a reaction moment) is drawn.
pub const EMPHASIS_SIZE: f32 = 1.25;
/// Seconds an emphasized caption takes to pop in.
const EMPHASIS_POP_SECONDS: f64 = 0.18;

/// The size factor of `c` at timeline time `t`: 1 for a plain caption; for an emphasized one
/// [`EMPHASIS_SIZE`], popping in from smaller with a little overshoot during its first moments
/// (`t` of `None`: the settled size).
pub fn emphasis_scale(c: &Caption, t: Option<Tick>) -> f32 {
    if !c.emphasis {
        return 1.0;
    }
    let pop = t
        .map(|t| t.0.saturating_sub(c.start.0))
        .filter(|rel| *rel >= 0)
        .map(|rel| rel as f64 / filmcraft_time::TICKS_PER_SECOND as f64 / EMPHASIS_POP_SECONDS)
        .filter(|u| *u < 1.0)
        .map_or(1.0, |u| 0.7 + 0.3 * u + 0.15 * (std::f64::consts::PI * u).sin());
    EMPHASIS_SIZE * pop as f32
}

/// Lay out and rasterise one caption for a `w`×`h` frame.
pub fn render_caption(c: &Caption, style: &CaptionStyle, w: usize, h: usize) -> Option<Overlay> {
    render_caption_at(c, style, w, h, None)
}

/// [`render_caption`] at timeline time `t`: with [`CaptionStyle::karaoke`] on, the word being
/// spoken at `t` is drawn in the highlight colour.
pub fn render_caption_at(c: &Caption, style: &CaptionStyle, w: usize, h: usize, t: Option<Tick>) -> Option<Overlay> {
    if w == 0 || h == 0 {
        return None;
    }
    let scale = h as f32 / 1080.0;
    let px = (style.size * scale * emphasis_scale(c, t)).max(4.0);
    let max_w = w as f32 * 0.9;
    let mut lines: Vec<String> = Vec::new();
    // (speaker names are metadata; like Premiere, they are not burned in)
    for l in c.plain_lines() {
        lines.extend(wrap(l.trim(), px, max_w));
    }
    lines.retain(|l| !l.is_empty());
    if lines.is_empty() {
        return None;
    }
    let vm = filmcraft_text::fonts::face(filmcraft_text::resolve("Inter", "SemiBold").face).metrics(px);
    let (asc, desc) = (vm.ascent, vm.descent);
    let lh = px * style.line_spacing.max(0.8);
    let pad_x = (px * 0.3).round();
    let block_h = lh * lines.len() as f32;
    let (line_override, align_override) = vtt_overrides(&c.settings);
    let align = align_override.unwrap_or(style.align);
    let margin = style.margin.clamp(0.0, 0.45) * h as f32;
    let top = match (line_override, style.anchor) {
        (Some(f), _) => (f * h as f32).min(h as f32 - block_h),
        (None, CaptionAnchor::Top) => margin,
        (None, CaptionAnchor::Middle) => (h as f32 - block_h) / 2.0,
        (None, CaptionAnchor::Bottom) => h as f32 - margin - block_h,
    }
    .max(0.0)
    .round();
    let side = w as f32 * 0.05;
    let widths: Vec<f32> = lines.iter().map(|l| measure(l, px)).collect();
    let xs: Vec<f32> = widths
        .iter()
        .map(|&lw| match align {
            CaptionAlign::Left => side + pad_x,
            CaptionAlign::Right => w as f32 - side - pad_x - lw,
            CaptionAlign::Center => (w as f32 - lw) / 2.0,
        })
        .collect();
    let outline = (style.outline * scale).max(0.0);
    let grow = outline.ceil() + 1.0;
    let bx0 = xs.iter().zip(&widths).map(|(x, _)| x - pad_x - grow).fold(f32::MAX, f32::min).floor();
    let bx1 = xs.iter().zip(&widths).map(|(x, lw)| x + lw + pad_x + grow).fold(f32::MIN, f32::max).ceil();
    let by0 = (top - grow).floor();
    let by1 = (top + block_h + grow).ceil();
    let (ox, oy) = (bx0 as i32, by0 as i32);
    let ow = (bx1 - bx0).max(1.0) as usize;
    let oh = (by1 - by0).max(1.0) as usize;
    let mut cover = vec![0.0f32; ow * oh];
    let mut bg = vec![0.0f32; ow * oh];
    let spoken = if style.karaoke { t.and_then(|t| c.active_word(t)).and_then(|k| locate_word(&lines, &c.words, k)) } else { None };
    let mut lit = if spoken.is_some() { vec![0.0f32; ow * oh] } else { Vec::new() };
    for (i, line) in lines.iter().enumerate() {
        let lt = top + lh * i as f32;
        if style.background && style.background_color[3] > 0 {
            let (x0, x1) = (xs[i] - pad_x, xs[i] + widths[i] + pad_x);
            let (y0, y1) = (lt, lt + lh);
            for y in (y0.floor() as i32).max(oy)..(y1.ceil() as i32).min(oy + oh as i32) {
                let fy = ((y as f32 + 1.0).min(y1) - (y as f32).max(y0)).clamp(0.0, 1.0);
                for x in (x0.floor() as i32).max(ox)..(x1.ceil() as i32).min(ox + ow as i32) {
                    let fx = ((x as f32 + 1.0).min(x1) - (x as f32).max(x0)).clamp(0.0, 1.0);
                    let j = (y - oy) as usize * ow + (x - ox) as usize;
                    bg[j] = (bg[j] + fx * fy).min(1.0);
                }
            }
        }
        let baseline = lt + (lh - (asc + desc)) / 2.0 + asc;
        let l = layout(line, &caption_style(px), &ParagraphStyle::default());
        let mut m = filmcraft_text::Mask { w: ow, h: oh, a: std::mem::take(&mut cover) };
        render::draw(&l, &render::at(xs[i], baseline.round()), &mut m, (ox, oy));
        cover = m.a;
        // the spoken word, drawn again where it sits in the line, into its own mask
        if let Some((_, a, b)) = spoken.filter(|(li, _, _)| *li == i)
            && let (Some(before), Some(word)) = (line.get(..a), line.get(a..b))
        {
            let x = xs.get(i).copied().unwrap_or(0.0) + measure(before, px);
            let lw = layout(word, &caption_style(px), &ParagraphStyle::default());
            let mut m = filmcraft_text::Mask { w: ow, h: oh, a: std::mem::take(&mut lit) };
            render::draw(&lw, &render::at(x, baseline.round()), &mut m, (ox, oy));
            lit = m.a;
        }
    }
    let stroke = if outline > 0.0 { dilate(&cover, ow, oh, outline) } else { Vec::new() };
    let text_color = if c.emphasis { style.highlight_color } else { style.color };
    let (tc, bc, oc, hc) = (lin(text_color), lin(style.background_color), lin(style.outline_color), lin(style.highlight_color));
    let mut out = vec![0.0f32; ow * oh * 4];
    for j in 0..ow * oh {
        let mut p = [0.0f32; 4];
        let over = |p: &mut [f32; 4], c: [f32; 4], a: f32| {
            if a > 0.0 {
                for k in 0..4 {
                    p[k] = c[k] * a + p[k] * (1.0 - c[3] * a);
                }
            }
        };
        over(&mut p, bc, bg[j]);
        if !stroke.is_empty() {
            over(&mut p, oc, stroke[j]);
        }
        over(&mut p, tc, cover[j]);
        if let Some(a) = lit.get(j) {
            over(&mut p, hc, *a);
        }
        out[j * 4..j * 4 + 4].copy_from_slice(&p);
    }
    Some(Overlay { x: ox, y: oy, w: ow, h: oh, px: out })
}

/// Max-filter a coverage mask with a disc of radius `r`.
fn dilate(m: &[f32], w: usize, h: usize, r: f32) -> Vec<f32> {
    let ri = r.ceil() as i32;
    let mut offs = Vec::new();
    for dy in -ri..=ri {
        for dx in -ri..=ri {
            let d = ((dx * dx + dy * dy) as f32).sqrt();
            if d <= r + 0.5 {
                offs.push((dx, dy, (r + 0.5 - d).clamp(0.0, 1.0)));
            }
        }
    }
    let mut out = vec![0.0f32; w * h];
    for y in 0..h as i32 {
        for x in 0..w as i32 {
            let mut v = 0.0f32;
            for &(dx, dy, wgt) in &offs {
                let (sx, sy) = (x + dx, y + dy);
                if sx >= 0 && sy >= 0 && sx < w as i32 && sy < h as i32 {
                    v = v.max(m[sy as usize * w + sx as usize] * wgt);
                }
            }
            out[y as usize * w + x as usize] = v;
        }
    }
    out
}

/// The overlay for a caption track at timeline time `t` (None when nothing shows).
pub fn track_overlay(track: &CaptionTrack, t: Tick, w: usize, h: usize) -> Option<Overlay> {
    if !track.enabled {
        return None;
    }
    let c = track.caption_at(t)?;
    if track.style.speaker_colors || track.style.speaker_sides {
        let speakers = track.speakers();
        let color = track.style.text_color(&speakers, c.speaker.as_deref());
        let align = track.style.speaker_align(&speakers, c.speaker.as_deref()).unwrap_or(track.style.align);
        return render_caption_at(c, &CaptionStyle { color, align, ..track.style.clone() }, w, h, Some(t));
    }
    render_caption_at(c, &track.style, w, h, Some(t))
}

/// Overlays of every visible caption track of a sequence at `t`, bottom track first.
pub fn sequence_overlays(seq: &Sequence, t: Tick, w: usize, h: usize) -> Vec<Overlay> {
    seq.caption_tracks.iter().rev().filter_map(|tr| track_overlay(tr, t, w, h)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use filmcraft_project::{CaptionFormat, ClipId, TrackId};

    fn cap(text: &str) -> Caption {
        Caption {
            id: ClipId(1),
            start: Tick(0),
            duration: Tick(100),
            text: text.into(),
            speaker: None,
            cue_id: None,
            settings: String::new(),
            words: Vec::new(),
            emphasis: false,
        }
    }

    #[test]
    fn bottom_centre_with_box() {
        let st = CaptionStyle::default();
        let o = render_caption(&cap("Hello world"), &st, 1920, 1080).unwrap();
        // centred horizontally, in the lower part of the frame
        let cx = o.x as f32 + o.w as f32 / 2.0;
        assert!((cx - 960.0).abs() < 4.0, "centre {cx}");
        assert!(o.y > 800 && (o.y as usize + o.h) < 1080, "y {} h {}", o.y, o.h);
        // white text pixels exist and the box is dark translucent
        let mut white = 0;
        let mut boxy = 0;
        for p in o.px.chunks(4) {
            if p[3] > 0.99 && p[0] > 0.9 {
                white += 1;
            } else if p[3] > 0.7 && p[0] < 0.01 {
                boxy += 1;
            }
        }
        assert!(white > 500, "{white}");
        assert!(boxy > 1000, "{boxy}");
    }

    #[test]
    fn top_anchor_and_vtt_line() {
        let st = CaptionStyle { anchor: CaptionAnchor::Top, ..Default::default() };
        let o = render_caption(&cap("Top"), &st, 1280, 720).unwrap();
        assert!(o.y < 100);
        let mut c = cap("Line");
        c.settings = "line:50% align:start".into();
        let o = render_caption(&c, &CaptionStyle::default(), 1280, 720).unwrap();
        assert!((o.y - 360).abs() < 4, "{}", o.y);
        assert!(o.x < 120, "{}", o.x);
    }

    #[test]
    fn wraps_and_composites() {
        let long = "word ".repeat(60);
        let o = render_caption(&cap(&long), &CaptionStyle::default(), 640, 360).unwrap();
        assert!(o.w <= 640 && o.h > 40, "{}x{}", o.w, o.h);
        let mut canvas = vec![0.0f32; 640 * 360 * 4];
        o.composite_onto(&mut canvas, 640, 360);
        assert!(canvas.chunks(4).any(|p| p[0] > 0.9));
    }

    #[test]
    fn outline_draws_around_text() {
        let st = CaptionStyle { background: false, outline: 4.0, outline_color: [255, 0, 0, 255], ..Default::default() };
        let o = render_caption(&cap("O"), &st, 1920, 1080).unwrap();
        assert!(o.px.chunks(4).any(|p| p[0] > 0.9 && p[1] < 0.05 && p[3] > 0.9), "red outline pixels");
    }

    /// With speaker colours on, the second speaker's captions are drawn in the first palette colour
    /// and the first speaker keeps the track colour; off, everyone has the track colour.
    #[test]
    fn speakers_get_their_own_colours() {
        let mut t = CaptionTrack::new(TrackId(1), "S".into(), CaptionFormat::Subtitle);
        t.style.background = false;
        for (i, who) in ["Ann", "Bo", "Ann"].iter().enumerate() {
            let mut c = cap("Hi");
            c.id = ClipId(i as u64 + 1);
            c.start = Tick(i as i64 * 100);
            c.speaker = Some(who.to_string());
            t.captions.push(c);
        }
        let colour = |t: &CaptionTrack, at: i64| {
            let o = track_overlay(t, Tick(at), 640, 360).unwrap();
            // the most opaque text pixel
            let p = o.px.chunks(4).max_by(|a, b| a[3].total_cmp(&b[3])).unwrap().to_vec();
            [p[0], p[1], p[2]]
        };
        assert_eq!(t.speakers(), ["Ann", "Bo"]);
        let white = colour(&t, 150);
        assert!(white.iter().all(|v| *v > 0.95), "{white:?}");
        t.style.speaker_colors = true;
        let first = colour(&t, 50);
        let second = colour(&t, 150);
        assert!(first.iter().all(|v| *v > 0.95), "the first speaker keeps the track colour: {first:?}");
        // yellow: red and green high, blue low (linear light)
        assert!(second[0] > 0.9 && second[1] > 0.7 && second[2] < 0.2, "{second:?}");
        assert_eq!(t.style.text_color(&["Ann", "Bo"], None), t.style.color);
        assert_eq!(t.style.text_color(&["Ann", "Bo"], Some("nobody")), t.style.color);
    }

    /// An emphasized caption is bigger (more text pixels), drawn in the highlight colour and
    /// pops in from smaller; after the pop it settles at 1.25 times the size.
    #[test]
    fn emphasized_caption_is_bigger_and_highlighted() {
        let st = CaptionStyle { background: false, ..Default::default() };
        let covered = |o: &Overlay| o.px.chunks(4).map(|p| p[3]).sum::<f32>();
        let mut c = cap("Wow");
        let plain = render_caption_at(&c, &st, 1280, 720, Some(Tick(filmcraft_time::TICKS_PER_SECOND))).unwrap();
        c.emphasis = true;
        c.duration = Tick(10 * filmcraft_time::TICKS_PER_SECOND);
        let late = render_caption_at(&c, &st, 1280, 720, Some(Tick(filmcraft_time::TICKS_PER_SECOND))).unwrap();
        let early = render_caption_at(&c, &st, 1280, 720, Some(Tick(filmcraft_time::TICKS_PER_SECOND / 100))).unwrap();
        assert!(covered(&late) > covered(&plain) * 1.3, "{} vs {}", covered(&late), covered(&plain));
        assert!(covered(&early) < covered(&late), "pops in from smaller");
        assert_eq!(emphasis_scale(&c, None), EMPHASIS_SIZE);
        assert_eq!(emphasis_scale(&cap("x"), None), 1.0);
        // the highlight colour (yellow: blue low) instead of the text colour (white)
        let tone = |o: &Overlay| {
            let p = o.px.chunks(4).max_by(|a, b| a[3].total_cmp(&b[3])).unwrap().to_vec();
            (p[0], p[2])
        };
        let (r, b) = tone(&late);
        assert!(r > 0.9 && b < 0.2, "{r} {b}");
        let (_, b) = tone(&plain);
        assert!(b > 0.9, "{b}");
    }

    /// Columns (x in the overlay) holding pixels of `colour`-ish text: red high, green low.
    fn red_columns(o: &Overlay) -> Vec<usize> {
        let mut xs: Vec<usize> = Vec::new();
        for (j, p) in o.px.chunks(4).enumerate() {
            if p[3] > 0.5 && p[0] > 0.5 * p[3] && p[1] < 0.2 * p[3] {
                xs.push(j % o.w);
            }
        }
        xs
    }

    /// Karaoke: the word being spoken is drawn in the highlight colour, the others in the text
    /// colour; before the first word, without timings or with edited text, nothing is lit.
    #[test]
    fn karaoke_lights_the_spoken_word() {
        let mut c = cap("Hello wide world");
        c.words = ["Hello", "wide", "world"].iter().enumerate().map(|(i, w)| CaptionWord { at: Tick(i as i64 * 30), text: w.to_string() }).collect();
        let st = CaptionStyle { background: false, karaoke: true, highlight_color: [255, 0, 0, 255], ..Default::default() };
        let first = render_caption_at(&c, &st, 1280, 720, Some(Tick(5))).unwrap();
        let last = render_caption_at(&c, &st, 1280, 720, Some(Tick(70))).unwrap();
        let (a, b) = (red_columns(&first), red_columns(&last));
        assert!(!a.is_empty() && !b.is_empty());
        let mid = first.w / 2;
        // "Hello" is on the left of the line, "world" on the right
        assert!(a.iter().all(|x| *x < mid), "{:?}", (a.first(), a.last(), mid));
        assert!(b.iter().all(|x| *x > mid), "{:?}", (b.first(), b.last(), mid));
        // white text is still there for the other words
        assert!(first.px.chunks(4).any(|p| p[3] > 0.9 && p[1] > 0.9));
        // off: no colour
        let plain = CaptionStyle { karaoke: false, ..st.clone() };
        assert!(red_columns(&render_caption_at(&c, &plain, 1280, 720, Some(Tick(5))).unwrap()).is_empty());
        // without a time (the Text panel preview) or before the caption, nothing is lit
        assert!(red_columns(&render_caption(&c, &st, 1280, 720).unwrap()).is_empty());
        // text edited afterwards so the words are no longer in it: nothing is lit, nothing breaks
        let mut edited = c.clone();
        edited.text = "Something else".into();
        assert!(red_columns(&render_caption_at(&edited, &st, 1280, 720, Some(Tick(70))).unwrap()).is_empty());
        // the same word twice: the second one is lit when it is spoken
        let mut twice = cap("go go");
        twice.words = vec![CaptionWord { at: Tick(0), text: "go".into() }, CaptionWord { at: Tick(50), text: "go".into() }];
        let one = red_columns(&render_caption_at(&twice, &st, 1280, 720, Some(Tick(10))).unwrap());
        let two = red_columns(&render_caption_at(&twice, &st, 1280, 720, Some(Tick(60))).unwrap());
        assert!(!one.is_empty() && !two.is_empty());
        assert!(two.iter().min() > one.iter().max(), "the second go");
        // Japanese, no spaces
        let mut ja = cap("今日はいい天気");
        ja.words = ["今日", "は", "いい", "天気"].iter().enumerate().map(|(i, w)| CaptionWord { at: Tick(i as i64 * 10), text: w.to_string() }).collect();
        let o = render_caption_at(&ja, &st, 1280, 720, Some(Tick(35))).unwrap();
        let r = red_columns(&o);
        assert!(!r.is_empty() && r.iter().all(|x| *x > o.w / 2), "天気 is the right half");
    }

    #[test]
    fn locate_word_is_safe() {
        let lines = vec!["ab cd".to_string(), "ef".to_string()];
        let w = |t: &str| CaptionWord { at: Tick(0), text: t.into() };
        assert_eq!(locate_word(&lines, &[w("ab"), w("cd"), w("ef")], 2), Some((1, 0, 2)));
        assert_eq!(locate_word(&lines, &[w("ab"), w("zz")], 1), None);
        assert_eq!(locate_word(&lines, &[w(" ")], 0), None);
        assert_eq!(locate_word(&lines, &[], 0), None);
        assert_eq!(locate_word(&[], &[w("ab")], usize::MAX), None);
    }

    /// With speaker sides on, the first speaker's captions sit on the left and the second's on the
    /// right; with one speaker they stay where the style puts them.
    #[test]
    fn speakers_get_their_own_side() {
        let mut t = CaptionTrack::new(TrackId(1), "S".into(), CaptionFormat::Subtitle);
        for (i, who) in ["Ann", "Bo"].iter().enumerate() {
            let mut c = cap("Hi");
            c.id = ClipId(i as u64 + 1);
            c.start = Tick(i as i64 * 100);
            c.speaker = Some(who.to_string());
            t.captions.push(c);
        }
        t.style.speaker_sides = true;
        let left = track_overlay(&t, Tick(50), 1280, 720).unwrap();
        let right = track_overlay(&t, Tick(150), 1280, 720).unwrap();
        assert!(left.x < 200, "{}", left.x);
        assert!(right.x as usize + right.w > 1080 && right.x > 640, "{}", right.x);
        t.captions.truncate(1);
        let alone = track_overlay(&t, Tick(50), 1280, 720).unwrap();
        assert!((alone.x as f32 + alone.w as f32 / 2.0 - 640.0).abs() < 8.0, "one speaker stays centred");
    }

    #[test]
    fn hidden_track_draws_nothing() {
        let mut t = CaptionTrack::new(TrackId(1), "S".into(), CaptionFormat::Subtitle);
        t.captions.push(cap("x"));
        assert!(track_overlay(&t, Tick(5), 100, 100).is_some());
        t.enabled = false;
        assert!(track_overlay(&t, Tick(5), 100, 100).is_none());
    }
}
