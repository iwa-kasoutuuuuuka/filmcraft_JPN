//! Field order commands on a real file: an uncompressed (YUY2) interlaced AVI written here, the
//! way an analogue capture card stores a VHS tape.

use std::path::Path;

use filmcraft_project::{ItemId, ItemKind, SourceFieldOrder};
use filmcraft_restore::{FieldOrder, YuvPlanes, degrade, synth};
use serde_json::json;

use crate::Session;
use crate::media_test_util::tmp_dir;

const W: usize = 160;
const H: usize = 120;

fn chunk(id: &[u8; 4], body: &[u8]) -> Vec<u8> {
    let mut v = id.to_vec();
    v.extend((body.len() as u32).to_le_bytes());
    v.extend(body);
    if body.len() % 2 == 1 {
        v.push(0);
    }
    v
}

fn list(kind: &[u8; 4], body: &[u8]) -> Vec<u8> {
    let mut b = kind.to_vec();
    b.extend(body);
    chunk(b"LIST", &b)
}

fn le(v: &[u32]) -> Vec<u8> {
    v.iter().flat_map(|x| x.to_le_bytes()).collect()
}

/// A 29.97 fps YUY2 AVI of `frames` (4:4:4 planes, code values 0..1).
fn write_avi(path: &Path, frames: &[YuvPlanes]) {
    let (w, h, n) = (W as u32, H as u32, frames.len() as u32);
    let size = w * h * 2;
    let avih = le(&[33_367, size * 30, 0, 0x10, n, 0, 1, size, w, h, 0, 0, 0, 0]);
    let mut strh = b"vidsYUY2".to_vec();
    strh.extend(le(&[0, 0, 0, 1001, 30_000, 0, n, size, u32::MAX, 0]));
    strh.extend([0u8, 0, 0, 0]);
    strh.extend((w as u16).to_le_bytes());
    strh.extend((h as u16).to_le_bytes());
    let mut strf = le(&[40, w, h]);
    strf.extend(1u16.to_le_bytes());
    strf.extend(16u16.to_le_bytes());
    strf.extend(b"YUY2");
    strf.extend(le(&[size, 0, 0, 0, 0]));
    let strl = list(b"strl", &[chunk(b"strh", &strh), chunk(b"strf", &strf)].concat());
    let hdrl = list(b"hdrl", &[chunk(b"avih", &avih), strl].concat());
    let q = |v: f32| (v * 255.0).round().clamp(0.0, 255.0) as u8;
    let mut movi = b"movi".to_vec();
    let mut idx = Vec::new();
    for f in frames {
        let mut px = Vec::with_capacity(size as usize);
        for y in 0..H {
            for x in (0..W).step_by(2) {
                let i = y * W + x;
                px.extend([q(f.y.data[i]), q(0.5 * (f.u.data[i] + f.u.data[i + 1])), q(f.y.data[i + 1]), q(0.5 * (f.v.data[i] + f.v.data[i + 1]))]);
            }
        }
        idx.extend(b"00dc");
        idx.extend(le(&[0x10, movi.len() as u32, size]));
        movi.extend(chunk(b"00dc", &px));
    }
    let body = [b"AVI ".to_vec(), hdrl, chunk(b"LIST", &movi), chunk(b"idx1", &idx)].concat();
    std::fs::write(path, chunk(b"RIFF", &body)).unwrap();
}

/// A session with an interlaced capture of the test scene imported; returns the item.
fn capture(order: FieldOrder, name: &str) -> (Session, ItemId) {
    let dir = tmp_dir(name);
    let path = dir.join("tape.avi");
    write_avi(&path, &degrade::interlace(&synth::fields(W, H, 24), order));
    let mut s = Session::default();
    let r = s.execute("file.import", json!({"paths": [path.to_string_lossy()]})).unwrap();
    let item = ItemId(r["items"][0].as_u64().unwrap_or_else(|| panic!("{r}")));
    (s, item)
}

fn override_of(s: &Session, item: ItemId) -> Option<SourceFieldOrder> {
    match s.project.item(item).map(|i| &i.kind) {
        Some(ItemKind::Media(m)) => m.interpret.field_order,
        _ => None,
    }
}

#[test]
fn field_order_is_measured_from_an_interlaced_capture() {
    for (order, id) in [(FieldOrder::UpperFirst, "upperFirst"), (FieldOrder::LowerFirst, "lowerFirst")] {
        let (mut s, item) = capture(order, &format!("fo-{id}"));
        let r = s.execute("media.fieldOrder", json!({"item": item.0})).unwrap();
        assert_eq!(r["detected"]["order"], id, "{r}");
        assert_eq!(r["effective"], id, "{r}");
        assert!(r["override"].is_null());
        // detect and store it (one undo step)
        s.state.project_selection = vec![item];
        let r = s.execute("clip.detectFieldOrder", json!({})).unwrap();
        assert_eq!(r["set"][0]["fieldOrder"], id, "{r}");
        assert_eq!(override_of(&s, item).map(|o| o.id()), Some(id));
        s.execute("edit.undo", json!({})).unwrap();
        assert_eq!(override_of(&s, item), None);
    }
}

#[test]
fn interpret_footage_sets_and_clears_the_field_order() {
    let (mut s, item) = capture(FieldOrder::UpperFirst, "fo-interpret");
    let r = s.execute("clip.interpretFootage", json!({"items": [item.0], "fieldOrder": "lower"})).unwrap();
    assert_eq!(r["fieldOrder"], "lowerFirst", "{r}");
    assert_eq!(r["colorSpace"], "auto", "the colour space is unchanged");
    let r = s.execute("media.fieldOrder", json!({"item": item.0})).unwrap();
    assert_eq!(r["effective"], "lowerFirst", "the override wins over the pictures: {r}");
    s.execute("clip.interpretFootage", json!({"items": [item.0], "fieldOrder": "progressive"})).unwrap();
    assert_eq!(override_of(&s, item), Some(SourceFieldOrder::Progressive));
    s.execute("clip.interpretFootage", json!({"items": [item.0], "fieldOrder": "auto"})).unwrap();
    assert_eq!(override_of(&s, item), None);
    assert!(s.execute("clip.interpretFootage", json!({"items": [item.0], "fieldOrder": "sideways"})).is_err());
    assert!(s.execute("clip.interpretFootage", json!({"items": [item.0]})).is_err(), "nothing to set");
    // still works for colour alone
    s.execute("clip.interpretFootage", json!({"items": [item.0], "colorSpace": "auto"})).unwrap();
}

#[test]
fn always_deinterlace_renders_the_capture_without_combing() {
    let (mut s, item) = capture(FieldOrder::LowerFirst, "fo-render");
    // a 59.94p sequence from the clip, Always Deinterlace on
    s.execute("file.newSequence", json!({"name": "s", "fps": 59.94, "fromItem": item.0})).unwrap();
    let q = s.active_sequence().unwrap().clone();
    let Some(clip) = q.video_tracks.first().and_then(|t| t.items.first()).map(|c| c.id) else {
        panic!("no clip inserted: {:?}", q.video_tracks);
    };
    s.state.selection = vec![clip];
    s.execute("clip.fieldOptions", json!({"processing": "alwaysDeinterlace"})).unwrap();
    let comb = |img: &filmcraft_render::Image| {
        let lum: Vec<f32> = img.px.chunks(4).map(|p| p[1]).collect();
        let pl = filmcraft_restore::Plane::from_vec(img.w, img.h, lum).unwrap();
        // below the scene's still fine lines
        let rows: Vec<f32> = (img.h / 3..img.h).flat_map(|y| pl.row(y).to_vec()).collect();
        filmcraft_restore::field_order::comb(&filmcraft_restore::Plane::from_vec(img.w, img.h - img.h / 3, rows).unwrap())
    };
    let at = |s: &mut Session, f: i64| {
        let t = filmcraft_time::FrameRate::FPS_59_94.tick_of(f);
        s.execute("playhead.set", json!({"seconds": t.seconds()})).unwrap();
        s.render_program(1.0).unwrap()
    };
    let on = comb(&at(&mut s, 7));
    s.execute("clip.fieldOptions", json!({"processing": "none"})).unwrap();
    let off = comb(&at(&mut s, 7));
    assert!(on < off * 0.3, "deinterlaced comb {on} vs stored {off}");
}

fn vhs_of(s: &Session, item: ItemId) -> Option<filmcraft_project::VhsRepair> {
    match s.project.item(item).map(|i| &i.kind) {
        Some(ItemKind::Media(m)) => m.interpret.vhs,
        _ => None,
    }
}

#[test]
fn vhs_capture_is_analyzed_and_repaired() {
    let dir = tmp_dir("vhs-analyze");
    let path = dir.join("tape.avi");
    // a 160-wide YUY2 file: chroma delayed 4 pixels, 6 torn bottom lines, full-range capture
    let damage = degrade::Vhs { chroma_dx: 4.0, head_switch_lines: 6, black: 0.0, white: 1.0, ..degrade::Vhs::CLEAN };
    let frames = damage.capture(&synth::fields(W, H, 24), FieldOrder::UpperFirst, 9);
    write_avi(&path, &frames);
    let mut s = Session::default();
    let r = s.execute("file.import", json!({"paths": [path.to_string_lossy()]})).unwrap();
    let item = ItemId(r["items"][0].as_u64().unwrap());
    let r = s.execute("clip.analyzeVhs", json!({"items": [item.0]})).unwrap();
    let a = &r["items"][0];
    assert!((6..=8).contains(&a["headSwitchLines"].as_u64().unwrap()), "{r}");
    assert!((a["chromaDelay"].as_f64().unwrap() - 4.0).abs() < 0.8, "{r}");
    let v = vhs_of(&s, item).expect("stored");
    // the scene has no true black: its darkest grey is taken as black
    assert!(v.black < 16.0 && v.white > 235.0, "{v:?}");
    s.execute("edit.undo", json!({})).unwrap();
    assert_eq!(vhs_of(&s, item), None);

    // set by hand; the values given change, the rest stay
    s.execute("clip.vhsRepair", json!({"items": [item.0], "headSwitchLines": 8, "headSwitchFill": "extend"})).unwrap();
    s.execute("clip.vhsRepair", json!({"items": [item.0], "chromaDelay": 4})).unwrap();
    let v = vhs_of(&s, item).unwrap();
    assert_eq!((v.head_switch_lines, v.head_switch_fill.id(), v.chroma_delay, v.black, v.white), (8, "extend", 4.0, 16.0, 235.0));
    for bad in [
        json!({"headSwitchLines": 1000}),
        json!({"chromaDelay": "x"}),
        json!({"chromaDelay": 1e9}),
        json!({"headSwitchFill": "blue"}),
        json!({}),
        json!({"black": 120, "white": 130}),
    ] {
        let mut p = bad.clone();
        p["items"] = json!([item.0]);
        assert!(s.execute("clip.vhsRepair", p).is_err(), "{bad}");
    }

    // rendering: the bottom lines are the repeated clean line, not the torn ones
    s.execute("file.newSequence", json!({"name": "s", "fromItem": item.0})).unwrap();
    s.execute("playhead.set", json!({"frame": 3})).unwrap();
    let on = s.render_program(1.0).unwrap();
    let row = |img: &filmcraft_render::Image, y: usize| img.px[y * img.w * 4..(y + 1) * img.w * 4].to_vec();
    assert_eq!(row(&on, H - 1), row(&on, H - 9 - ((H - 1 - (H - 9)) % 2)), "the last line repeats the last clean line of its field");
    s.execute("clip.vhsRepair", json!({"items": [item.0], "off": true})).unwrap();
    assert_eq!(vhs_of(&s, item), None);
    let off = s.render_program(1.0).unwrap();
    assert_ne!(row(&off, H - 1), row(&on, H - 1));
}

#[test]
fn tape_noise_and_dropouts_are_repaired_in_render() {
    let dir = tmp_dir("vhs-temporal");
    let (clean_path, worn_path) = (dir.join("clean.avi"), dir.join("worn.avi"));
    let fields = synth::fields(W, H, 32);
    let clean = degrade::Vhs::CLEAN.capture(&fields, FieldOrder::UpperFirst, 1);
    let damage = degrade::Vhs { noise_y: 0.03, noise_c: 0.03, dropouts: 3, ..degrade::Vhs::CLEAN };
    write_avi(&clean_path, &clean);
    write_avi(&worn_path, &damage.capture(&fields, FieldOrder::UpperFirst, 5));
    let mut s = Session::default();
    let r = s.execute("file.import", json!({"paths": [clean_path.to_string_lossy(), worn_path.to_string_lossy()]})).unwrap();
    let (clean_item, worn_item) = (r["items"][0].as_u64().unwrap(), r["items"][1].as_u64().unwrap());
    let r = s.execute("clip.analyzeVhs", json!({"items": [worn_item]})).unwrap();
    let v = vhs_of(&s, ItemId(worn_item)).expect("stored");
    assert!(v.denoise > 0.0 && v.dropouts && !v.dot_crawl && !v.flicker, "{r}");
    let a = &r["items"][0];
    assert!((a["noise"].as_f64().unwrap() - 0.03 * 255.0).abs() < 2.5, "{r}");

    let picture = |s: &mut Session, item: u64, frame: u64| {
        s.execute("file.newSequence", json!({"name": "s", "fromItem": item})).unwrap();
        s.execute("playhead.set", json!({"frame": frame})).unwrap();
        s.render_program(1.0).unwrap()
    };
    // (linear-light RGBA, peak 1)
    let psnr = |a: &filmcraft_render::Image, b: &filmcraft_render::Image| {
        let m: f64 = a.px.iter().zip(&b.px).map(|(x, y)| (*x as f64 - *y as f64).powi(2)).sum::<f64>() / a.px.len().max(1) as f64;
        -10.0 * m.max(1e-12).log10()
    };
    let (mut on, mut off) = (0.0, 0.0);
    for frame in [4, 7, 10] {
        let truth = picture(&mut s, clean_item, frame);
        let repaired = picture(&mut s, worn_item, frame);
        s.execute("clip.vhsRepair", json!({"items": [worn_item], "off": true})).unwrap();
        let worn = picture(&mut s, worn_item, frame);
        s.execute("edit.undo", json!({})).unwrap();
        on += psnr(&repaired, &truth);
        off += psnr(&worn, &truth);
    }
    let (on, off) = (on / 3.0, off / 3.0);
    eprintln!("render: {off:.2} dB → {on:.2} dB");
    assert!(on > off + 2.5);
    // the first frame has no frames before it: still repaired, no panic
    let _ = picture(&mut s, worn_item, 0);
    // hostile values from a project file or a client are refused or made safe
    for bad in [json!({"denoise": 9}), json!({"chromaBleed": -1}), json!({"dropouts": "yes"})] {
        let mut p = bad.clone();
        p["items"] = json!([worn_item]);
        assert!(s.execute("clip.vhsRepair", p).is_err(), "{bad}");
    }
}
