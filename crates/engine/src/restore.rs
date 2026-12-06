//! Restoration of analogue captures (VHS and other interlaced SD footage).
//!
//! - `media.fieldOrder {item}`: how a media item's frames are scanned: what the file says, the
//!   Interpret Footage override, what the pictures say (measured now) and what rendering uses.
//! - `clip.detectFieldOrder {items?}`: measure the field order of the selected footage and store
//!   it as its Interpret Footage ▸ Field Order (one undo step). Items whose pictures give no clear
//!   answer are left as they are and reported.
//!
//! Interpret Footage ▸ Field Order itself is `clip.interpretFootage {fieldOrder}`
//! ([`crate::color`]); Field Options… (`clip.fieldOptions`) turns on Always Deinterlace.

use filmcraft_project::{ItemId, ItemKind, SourceFieldOrder};
use filmcraft_restore::FieldOrder;
use serde_json::{Value, json};

use crate::commands::{CommandSpec, always, bad, item_p};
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
