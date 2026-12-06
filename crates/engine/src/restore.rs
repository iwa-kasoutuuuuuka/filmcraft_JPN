//! Restoration of analogue captures (VHS and other interlaced SD footage).
//!
//! - `media.fieldOrder {item}`: how a media item's frames are scanned: what the file says, the
//!   Interpret Footage override, what the pictures say (measured now) and what rendering uses.
//! - `clip.detectFieldOrder {items?}`: measure the field order of the selected footage and store
//!   it as its Interpret Footage ▸ Field Order (one undo step). Items whose pictures give no clear
//!   answer are left as they are and reported.
//!
//! - `clip.vhsRepair {items?, headSwitchLines?, headSwitchFill?, chromaDelay?, black?, white?,
//!   off?}`: set Interpret Footage ▸ VHS Repair of the selected footage (the values given change,
//!   the rest stay; `off` clears it). One undo step.
//! - `clip.analyzeVhs {items?, apply?}`: measure head-switching noise, chroma delay and levels from
//!   the pictures and (unless `apply` is false) store the suggested repair. Items whose pictures
//!   show nothing to repair get none.
//!
//! Interpret Footage ▸ Field Order itself is `clip.interpretFootage {fieldOrder}`
//! ([`crate::color`]); Field Options… (`clip.fieldOptions`) turns on Always Deinterlace.

use filmcraft_project::{HeadSwitchFill, ItemId, ItemKind, SourceFieldOrder, VhsRepair};
use filmcraft_restore::FieldOrder;
use serde_json::{Value, json};

use crate::commands::{CommandSpec, always, bad, bool_p, f64_p, item_p, str_p, u64_p};
use crate::{Result, Session};

pub(crate) fn commands() -> Vec<CommandSpec> {
    vec![
        CommandSpec {
            id: "media.fieldOrder",
            label: "Media Field Order",
            menu: &[],
            shortcut: None,
            params: r#"{"item":id}"#,
            enabled: always,
            run: field_order_info,
            journal: false,
        },
        CommandSpec {
            id: "clip.detectFieldOrder",
            label: "Detect Field Order",
            // (not in Premiere's Video Options menu; the Interpret Footage dialog has the button)
            menu: &[],
            shortcut: None,
            params: r#"{"items":[id]?}"#,
            enabled: has_footage,
            run: detect_field_order,
            journal: true,
        },
        CommandSpec {
            id: "clip.vhsRepair",
            label: "VHS Repair",
            // (set from the Interpret Footage dialog)
            menu: &[],
            shortcut: None,
            params: r#"{"items":[id]?,"headSwitchLines":int?,"headSwitchFill":"black"|"extend"?,"chromaDelay":number?,"black":number?,"white":number?,"off":bool?}"#,
            enabled: has_footage,
            run: vhs_repair,
            journal: true,
        },
        CommandSpec {
            id: "clip.analyzeVhs",
            label: "Analyze VHS Capture",
            menu: &[],
            shortcut: None,
            params: r#"{"items":[id]?,"apply":bool?}"#,
            enabled: has_footage,
            run: analyze_vhs,
            journal: true,
        },
    ]
}

fn has_footage(s: &Session) -> std::result::Result<(), String> {
    if crate::color::footage_targets(s, &json!({})).is_empty() { Err("select footage in the Project panel or a clip in the timeline".into()) } else { Ok(()) }
}

fn source_order(o: FieldOrder) -> SourceFieldOrder {
    match o {
        FieldOrder::UpperFirst => SourceFieldOrder::UpperFirst,
        FieldOrder::LowerFirst => SourceFieldOrder::LowerFirst,
    }
}

fn detection_json(d: &filmcraft_restore::field_order::Detection) -> Value {
    json!({
        "order": d.order.map(|o| source_order(o).id()),
        "confidence": if d.confidence().is_finite() { json!(d.confidence()) } else { Value::Null },
        "score": d.score,
        "upperFirstComb": d.upper_first_comb,
        "lowerFirstComb": d.lower_first_comb,
        "frameComb": d.frame_comb,
    })
}

fn field_order_info(s: &mut Session, p: &Value) -> Result<Value> {
    let id = item_p(p, "item").ok_or_else(|| bad("media.fieldOrder", "need `item`"))?;
    let Some(ItemKind::Media(m)) = s.project.item(id).map(|i| &i.kind) else { return Err(bad("media.fieldOrder", "not a media item")) };
    let Some(v) = m.info.video.as_ref() else { return Err(bad("media.fieldOrder", "the item has no video")) };
    let metadata = filmcraft_render::fields::metadata_order(&v.pixel_format);
    let over = m.interpret.field_order;
    let src = s.source(id).ok_or_else(|| bad("media.fieldOrder", "the media is offline"))?;
    let detected = filmcraft_render::fields::detect(&src);
    let effective = match filmcraft_render::fields::effective_order(&s.project, id, &src) {
        None => SourceFieldOrder::Progressive,
        Some(o) => source_order(o),
    };
    Ok(json!({
        "item": id.0,
        "pixelFormat": v.pixel_format,
        "metadata": metadata.map(|o| o.id()),
        "override": over.map(|o| o.id()),
        "detected": detection_json(&detected),
        "effective": effective.id(),
        "effectiveLabel": effective.label(),
    }))
}

fn detect_field_order(s: &mut Session, p: &Value) -> Result<Value> {
    let items = crate::color::footage_targets(s, p);
    if items.is_empty() {
        return Err(bad("clip.detectFieldOrder", "no footage selected"));
    }
    let mut found: Vec<(ItemId, SourceFieldOrder)> = Vec::new();
    let mut report = Vec::new();
    for id in &items {
        let has_video = matches!(s.project.item(*id).map(|i| &i.kind), Some(ItemKind::Media(m)) if m.info.video.is_some());
        let Some(src) = s.source(*id).filter(|_| has_video) else {
            report.push(json!({"item": id.0, "order": null, "reason": "no video or offline"}));
            continue;
        };
        let d = filmcraft_render::fields::detect(&src);
        if let Some(o) = d.order {
            found.push((*id, source_order(o)));
        }
        report.push(json!({"item": id.0, "detected": detection_json(&d)}));
    }
    if !found.is_empty() {
        s.edit("Detect Field Order", |pr, _| {
            for (id, o) in &found {
                if let Some(ItemKind::Media(m)) = pr.item_mut(*id).map(|it| &mut it.kind) {
                    m.interpret.field_order = Some(*o);
                }
            }
            Ok(())
        })?;
    }
    Ok(json!({"items": report, "set": found.iter().map(|(i, o)| json!({"item": i.0, "fieldOrder": o.id()})).collect::<Vec<_>>()}))
}

fn vhs_of(s: &Session, id: ItemId) -> Option<VhsRepair> {
    match s.project.item(id).map(|i| &i.kind) {
        Some(ItemKind::Media(m)) => m.interpret.vhs,
        _ => None,
    }
}

pub(crate) fn vhs_json(r: Option<VhsRepair>) -> Value {
    match r {
        None => Value::Null,
        Some(r) => json!({
            "headSwitchLines": r.head_switch_lines,
            "headSwitchFill": r.head_switch_fill.id(),
            "chromaDelay": r.chroma_delay,
            "black": r.black,
            "white": r.white,
        }),
    }
}

/// A finite number parameter within `lo..=hi` (Err for anything else).
fn ranged(p: &Value, k: &str, lo: f64, hi: f64) -> Result<Option<f32>> {
    match p.get(k) {
        None | Some(Value::Null) => Ok(None),
        Some(_) => match f64_p(p, k) {
            Some(v) if v.is_finite() && (lo..=hi).contains(&v) => Ok(Some(v as f32)),
            _ => Err(bad("clip.vhsRepair", format!("`{k}` must be a number from {lo} to {hi}"))),
        },
    }
}

fn store_vhs(s: &mut Session, label: &str, set: &[(ItemId, Option<VhsRepair>)]) -> Result<()> {
    s.edit(label, |pr, _| {
        for (id, r) in set {
            if let Some(ItemKind::Media(m)) = pr.item_mut(*id).map(|it| &mut it.kind) {
                m.interpret.vhs = r.filter(|r| !r.is_identity() || r.head_switch_fill != HeadSwitchFill::Black);
            }
        }
        Ok(())
    })
    .map(|_| ())
}

fn vhs_repair(s: &mut Session, p: &Value) -> Result<Value> {
    let items = crate::color::footage_targets(s, p);
    if items.is_empty() {
        return Err(bad("clip.vhsRepair", "no footage selected"));
    }
    let off = bool_p(p, "off").unwrap_or(false);
    let lines = match p.get("headSwitchLines") {
        None | Some(Value::Null) => None,
        Some(_) => Some(u64_p(p, "headSwitchLines").filter(|n| *n <= 64).ok_or_else(|| bad("clip.vhsRepair", "`headSwitchLines` must be 0 to 64"))? as u32),
    };
    let fill = match str_p(p, "headSwitchFill") {
        None => None,
        Some(x) => Some(HeadSwitchFill::parse(x).ok_or_else(|| bad("clip.vhsRepair", format!("unknown headSwitchFill `{x}`")))?),
    };
    let delay = ranged(p, "chromaDelay", -32.0, 32.0)?;
    let black = ranged(p, "black", -64.0, 128.0)?;
    let white = ranged(p, "white", 128.0, 320.0)?;
    if !off && lines.is_none() && fill.is_none() && delay.is_none() && black.is_none() && white.is_none() {
        return Err(bad("clip.vhsRepair", "nothing to set: give headSwitchLines, headSwitchFill, chromaDelay, black, white or off"));
    }
    let set: Vec<(ItemId, Option<VhsRepair>)> = items
        .iter()
        .map(|id| {
            if off {
                return (*id, None);
            }
            let mut r = vhs_of(s, *id).unwrap_or_default();
            if let Some(v) = lines {
                r.head_switch_lines = v;
            }
            if let Some(v) = fill {
                r.head_switch_fill = v;
            }
            if let Some(v) = delay {
                r.chroma_delay = v;
            }
            if let Some(v) = black {
                r.black = v;
            }
            if let Some(v) = white {
                r.white = v;
            }
            (*id, Some(r))
        })
        .collect();
    if let Some((_, Some(r))) = set.first()
        && r.white - r.black < 25.0
    {
        return Err(bad("clip.vhsRepair", "white must be at least 25 code values above black"));
    }
    store_vhs(s, "VHS Repair", &set)?;
    let first = items.first().and_then(|id| vhs_of(s, *id));
    Ok(json!({"items": items.len(), "vhs": vhs_json(first)}))
}

fn analyze_vhs(s: &mut Session, p: &Value) -> Result<Value> {
    let items = crate::color::footage_targets(s, p);
    if items.is_empty() {
        return Err(bad("clip.analyzeVhs", "no footage selected"));
    }
    let apply = bool_p(p, "apply").unwrap_or(true);
    let mut set = Vec::new();
    let mut report = Vec::new();
    for id in &items {
        let has_video = matches!(s.project.item(*id).map(|i| &i.kind), Some(ItemKind::Media(m)) if m.info.video.is_some());
        let Some(src) = s.source(*id).filter(|_| has_video) else {
            report.push(json!({"item": id.0, "reason": "no video or offline"}));
            continue;
        };
        let a = filmcraft_render::fields::analyze_vhs(&src);
        if a.frames == 0 {
            report.push(json!({"item": id.0, "reason": "the frames are not Y'CbCr video"}));
            continue;
        }
        let g = a.suggestion();
        // keep the fill the user chose
        let fill = vhs_of(s, *id).map(|r| r.head_switch_fill).unwrap_or_default();
        let r = VhsRepair {
            head_switch_lines: g.head_switch_lines as u32,
            head_switch_fill: fill,
            chroma_delay: (g.chroma_delay * 100.0).round() / 100.0,
            black: (g.black * 2550.0).round() / 10.0,
            white: (g.white * 2550.0).round() / 10.0,
        };
        report.push(json!({
            "item": id.0,
            "frames": a.frames,
            "headSwitchLines": a.head_switch_lines,
            "chromaDelay": a.chroma_delay,
            "chromaConfidence": a.chroma_confidence,
            "lumaLow": a.luma_low * 255.0,
            "lumaHigh": a.luma_high * 255.0,
            "suggestion": vhs_json((!r.is_identity()).then_some(r)),
        }));
        set.push((*id, (!r.is_identity()).then_some(r)));
    }
    if apply && !set.is_empty() {
        store_vhs(s, "Analyze VHS Capture", &set)?;
    }
    Ok(json!({"items": report, "applied": apply && !set.is_empty()}))
}
