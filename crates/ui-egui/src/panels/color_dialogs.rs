//! Colour dialogs: Clip ▸ Modify ▸ Interpret Footage… (Color Management) and Sequence ▸ Color
//! Management… (working space, wide gamut, Auto Tone Map Media). Each applies one engine command
//! on OK, so it is a single undo step. Automation ids: `colorDialog.space.<id>`,
//! `colorDialog.working.<id>`, `colorDialog.wideGamut`, `colorDialog.autoToneMap`,
//! `colorDialog.fieldOrder.<id>`, `colorDialog.fieldOrder.detect`, `colorDialog.vhs.section` (folds
//! the VHS Repair controls open), `colorDialog.vhs.enabled`,
//! `colorDialog.vhs.lines`, `colorDialog.vhs.fill.<black|extend>`, `colorDialog.vhs.chromaDelay`,
//! `colorDialog.vhs.black`, `colorDialog.vhs.white`, `colorDialog.vhs.lineJitter`,
//! `colorDialog.vhs.chromaBleed`, `colorDialog.vhs.dropouts`, `colorDialog.vhs.dotCrawl`,
//! `colorDialog.vhs.flicker`, `colorDialog.vhs.denoise`, `colorDialog.vhs.analyze`,
//! `colorDialog.ok`, `colorDialog.cancel`. Interpret Footage's VHS Repair is applied with a second
//! command (`clip.vhsRepair`) only when it was changed.

use filmcraft_color::{ColorSpace, WorkingSpace};
use serde_json::{Value, json};

use crate::FilmcraftApp;
use crate::state::{ColorDialog, VhsDraft};

pub fn open_interpret(app: &mut FilmcraftApp, params: &Value) {
    let items: Vec<u64> = match params.get("items").and_then(Value::as_array) {
        Some(a) => a.iter().filter_map(Value::as_u64).collect(),
        None => {
            let s = &app.session;
            let mut v: Vec<u64> = s.state.project_selection.iter().map(|i| i.0).collect();
            if v.is_empty()
                && let Some(q) = s.active_sequence()
            {
                v = s.state.selection.iter().filter_map(|c| q.find_item(*c).map(|(_, it)| it.item.0)).collect();
                v.dedup();
            }
            v
        }
    };
    let current = items
        .first()
        .and_then(|i| app.session.execute("media.colorInfo", json!({"item": i})).ok())
        .and_then(|v| v["override"].as_str().map(str::to_string))
        .unwrap_or_else(|| "auto".into());
    let field_order = items
        .first()
        .and_then(|i| match app.session.project.item(filmcraft_project::ItemId(*i)).map(|it| &it.kind) {
            Some(filmcraft_project::ItemKind::Media(m)) => m.interpret.field_order.map(|o| o.id().to_string()),
            _ => None,
        })
        .unwrap_or_else(|| "auto".into());
    let vhs = VhsDraft::from_repair(items.first().and_then(|i| match app.session.project.item(filmcraft_project::ItemId(*i)).map(|it| &it.kind) {
        Some(filmcraft_project::ItemKind::Media(m)) => m.interpret.vhs,
        _ => None,
    }));
    app.ui.color_dialog = Some(ColorDialog::Interpret { items, color_space: current, field_order, vhs_was: vhs.clone(), vhs });
}

pub fn open_sequence(app: &mut FilmcraftApp) {
    let c = app.session.active_sequence().map(|q| q.settings.color).unwrap_or(filmcraft_color::ColorPipeline::REC709);
    app.ui.color_dialog = Some(ColorDialog::Sequence { working_space: c.working.id().into(), wide_gamut: c.wide_gamut, auto_tone_map: c.auto_tone_map });
}

fn radio(app: &mut FilmcraftApp, ui: &mut egui::Ui, id: &str, selected: bool, label: &str) -> bool {
    let r = ui.radio(selected, crate::i18n::tr_ui(label));
    app.auto.add(id, r.rect, label);
    r.clicked()
}

fn buttons(app: &mut FilmcraftApp, ui: &mut egui::Ui) -> (bool, bool) {
    let mut out = (false, false);
    ui.add_space(6.0);
    ui.horizontal(|ui| {
        let c = ui.button(crate::i18n::t("Cancel", "キャンセル"));
        app.auto.add("colorDialog.cancel", c.rect, "Cancel");
        let o = ui.button("OK");
        app.auto.add("colorDialog.ok", o.rect, "OK");
        out = (o.clicked(), c.clicked());
    });
    out
}

pub fn show(app: &mut FilmcraftApp, ctx: &egui::Context) {
    let Some(mut d) = app.ui.color_dialog.clone() else { return };
    let mut open = true;
    let mut apply: Vec<(&'static str, Value)> = Vec::new();
    let mut close = false;
    match &mut d {
        ColorDialog::Interpret { items, color_space, field_order, vhs, vhs_was } => {
            let detected = items
                .first()
                .and_then(|i| app.session.execute("media.colorInfo", json!({"item": i})).ok())
                .and_then(|v| v["detectedLabel"].as_str().map(str::to_string))
                .unwrap_or_else(|| "—".into());
            let n = items.len();
            egui::Window::new(crate::i18n::t("Interpret Footage", "フッテージを変換"))
                .open(&mut open)
                .collapsible(false)
                .resizable(false)
                .default_width(380.0)
                .show(ctx, |ui| {
                    // the body scrolls on small screens; OK / Cancel stay visible
                    let max_h = (ctx.content_rect().height() - 140.0).max(200.0);
                    egui::ScrollArea::vertical().id_salt("colorDialog.interpret.body").max_height(max_h).show(ui, |ui| {
                        ui.label(
                            egui::RichText::new(crate::tf!(
                                "Color Management · {n} item{}",
                                "カラーマネジメント · {n} 項目{:.0}",
                                if n == 1 { "" } else { "s" }
                            ))
                            .strong(),
                        );
                        ui.label(crate::tf!(
                            "Media colour space (from file metadata): {detected}",
                            "メディアのカラースペース(ファイルのメタデータより): {detected}"
                        ));
                        ui.add_space(4.0);
                        ui.label(crate::i18n::t("Override media colour space:", "メディアのカラースペースを上書き:"));
                        if radio(app, ui, "colorDialog.space.auto", color_space == "auto", "Use file metadata") {
                            *color_space = "auto".into();
                        }
                        egui::ScrollArea::vertical().max_height(300.0).show(ui, |ui| {
                            for cs in ColorSpace::ALL {
                                if radio(app, ui, &format!("colorDialog.space.{}", cs.id()), color_space == cs.id(), cs.label()) {
                                    *color_space = cs.id().into();
                                }
                            }
                        });
                        ui.add_space(6.0);
                        ui.label(egui::RichText::new(crate::i18n::t("Field Order", "フィールドオーダー")).strong());
                        let fo_auto = field_order.is_empty() || field_order == "auto";
                        if radio(app, ui, "colorDialog.fieldOrder.auto", fo_auto, "Auto (file metadata, else measured from the pictures)") {
                            *field_order = "auto".into();
                        }
                        for o in filmcraft_project::SourceFieldOrder::ALL {
                            if radio(app, ui, &format!("colorDialog.fieldOrder.{}", o.id()), field_order == o.id(), o.label()) {
                                *field_order = o.id().into();
                            }
                        }
                        let b = ui.button(crate::i18n::tr_ui("Detect from Pictures"));
                        app.auto.add("colorDialog.fieldOrder.detect", b.rect, "Detect from Pictures");
                        if b.clicked()
                            && let Some(i) = items.first()
                            && let Ok(v) = app.session.execute("media.fieldOrder", json!({"item": i}))
                            && let Some(o) = v["detected"]["order"].as_str()
                        {
                            *field_order = o.into();
                        }
                        ui.add_space(6.0);
                        vhs_section(app, ui, items, vhs);
                    });
                    let (ok, cancel) = buttons(app, ui);
                    if ok {
                        let fo = if field_order.is_empty() { "auto" } else { field_order.as_str() };
                        apply.push(("clip.interpretFootage", json!({"items": items, "colorSpace": color_space, "fieldOrder": fo})));
                        if vhs != vhs_was {
                            apply.push(("clip.vhsRepair", vhs_params(items, vhs)));
                        }
                    }
                    close = ok || cancel;
                });
        }
        ColorDialog::Sequence { working_space, wide_gamut, auto_tone_map } => {
            egui::Window::new(crate::i18n::t("Sequence Color Management", "シーケンスのカラーマネジメント"))
                .open(&mut open)
                .collapsible(false)
                .resizable(false)
                .default_width(340.0)
                .show(ctx, |ui| {
                    ui.label(egui::RichText::new(crate::i18n::t("Working Color Space", "作業用カラースペース")).strong());
                    for w in WorkingSpace::ALL {
                        if radio(app, ui, &format!("colorDialog.working.{}", w.id()), working_space == w.id(), w.label()) {
                            *working_space = w.id().into();
                        }
                    }
                    ui.add_space(4.0);
                    let r = ui.checkbox(wide_gamut, crate::i18n::t("Wide gamut color (composite in BT.2020)", "広色域カラー(BT.2020 で合成)"));
                    app.auto.add("colorDialog.wideGamut", r.rect, "Wide gamut");
                    let r = ui.checkbox(
                        auto_tone_map,
                        crate::i18n::t("Auto tone map media (HDR and log into SDR)", "メディアを自動トーンマップ(HDR とログを SDR に)"),
                    );
                    app.auto.add("colorDialog.autoToneMap", r.rect, "Auto tone map");
                    let (ok, cancel) = buttons(app, ui);
                    if ok {
                        apply.push(("sequence.colorSettings", json!({"workingSpace": working_space, "wideGamut": *wide_gamut, "autoToneMap": *auto_tone_map})));
                    }
                    close = ok || cancel;
                });
        }
    }
    app.ui.color_dialog = if close || !open { None } else { Some(d) };
    for (cmd, p) in apply {
        if let Err(e) = app.session.execute(cmd, p) {
            app.ui.status = e.to_string();
            break;
        }
    }
}

fn vhs_params(items: &[u64], v: &VhsDraft) -> Value {
    if !v.enabled {
        return json!({"items": items, "off": true});
    }
    json!({
        "items": items,
        "headSwitchLines": v.head_switch_lines,
        "headSwitchFill": v.fill,
        "chromaDelay": v.chroma_delay,
        "black": v.black,
        "white": v.white,
        "lineJitter": v.line_jitter,
        "chromaBleed": v.chroma_bleed,
        "dropouts": v.dropouts,
        "dotCrawl": v.dot_crawl,
        "flicker": v.flicker,
        "denoise": v.denoise,
    })
}

/// Interpret Footage ▸ VHS Repair: head-switching lines, chroma delay and levels, line jitter,
/// chroma bleed, dropouts, dot crawl, flicker and noise reduction, with Analyze Pictures filling
/// them in from the first item's frames.
fn vhs_section(app: &mut FilmcraftApp, ui: &mut egui::Ui, items: &[u64], v: &mut VhsDraft) {
    // folded unless the repair is on, so the dialog fits small screens
    let head = egui::CollapsingHeader::new(egui::RichText::new(crate::i18n::tr_ui("VHS Repair")).strong())
        .id_salt("colorDialog.vhs.section")
        .default_open(v.enabled)
        .show(ui, |ui| vhs_controls(app, ui, items, v));
    app.auto.add("colorDialog.vhs.section", head.header_response.rect, "VHS Repair");
}

fn vhs_controls(app: &mut FilmcraftApp, ui: &mut egui::Ui, items: &[u64], v: &mut VhsDraft) {
    let r = ui.checkbox(&mut v.enabled, crate::i18n::tr_ui("Repair this capture"));
    app.auto.add("colorDialog.vhs.enabled", r.rect, "Repair this capture");
    ui.add_enabled_ui(v.enabled, |ui| {
        egui::Grid::new("vhs_repair").num_columns(2).spacing([8.0, 4.0]).show(ui, |ui| {
            ui.label(crate::i18n::tr_ui("Head-switching lines (bottom):"));
            let r = ui.add(egui::DragValue::new(&mut v.head_switch_lines).range(0..=64));
            app.auto.add("colorDialog.vhs.lines", r.rect, "Head-switching lines");
            ui.end_row();
            ui.label("");
            ui.vertical(|ui| {
                if radio(app, ui, "colorDialog.vhs.fill.black", v.fill != "extend", "Fill with black") {
                    v.fill = "black".into();
                }
                if radio(app, ui, "colorDialog.vhs.fill.extend", v.fill == "extend", "Repeat the last clean line") {
                    v.fill = "extend".into();
                }
            });
            ui.end_row();
            ui.label(crate::i18n::tr_ui("Chroma delay (pixels):"));
            let r = ui.add(egui::DragValue::new(&mut v.chroma_delay).range(-32.0..=32.0).speed(0.05).fixed_decimals(2));
            app.auto.add("colorDialog.vhs.chromaDelay", r.rect, "Chroma delay");
            ui.end_row();
            ui.label(crate::i18n::tr_ui("Black level:"));
            let r = ui.add(egui::DragValue::new(&mut v.black).range(-64.0..=128.0).speed(0.2).fixed_decimals(1));
            app.auto.add("colorDialog.vhs.black", r.rect, "Black level");
            ui.end_row();
            ui.label(crate::i18n::tr_ui("White level:"));
            let r = ui.add(egui::DragValue::new(&mut v.white).range(128.0..=320.0).speed(0.2).fixed_decimals(1));
            app.auto.add("colorDialog.vhs.white", r.rect, "White level");
            ui.end_row();
            ui.label(crate::i18n::tr_ui("Chroma bleed (pixels):"));
            let r = ui.add(egui::DragValue::new(&mut v.chroma_bleed).range(0.0..=12.0).speed(0.05).fixed_decimals(1));
            app.auto.add("colorDialog.vhs.chromaBleed", r.rect, "Chroma bleed");
            ui.end_row();
            ui.label(crate::i18n::tr_ui("Noise reduction:"));
            let r = ui.add(egui::DragValue::new(&mut v.denoise).range(0.0..=4.0).speed(0.05).fixed_decimals(2));
            app.auto.add("colorDialog.vhs.denoise", r.rect, "Noise reduction");
            ui.end_row();
        });
        for (id, flag, label) in [
            ("colorDialog.vhs.lineJitter", &mut v.line_jitter, "Straighten line jitter"),
            ("colorDialog.vhs.dropouts", &mut v.dropouts, "Fill dropouts"),
            ("colorDialog.vhs.dotCrawl", &mut v.dot_crawl, "Remove dot crawl"),
            ("colorDialog.vhs.flicker", &mut v.flicker, "Even out flicker"),
        ] {
            let r = ui.checkbox(flag, crate::i18n::tr_ui(label));
            app.auto.add(id, r.rect, label);
        }
    });
    let b = ui.button(crate::i18n::tr_ui("Analyze Pictures"));
    app.auto.add("colorDialog.vhs.analyze", b.rect, "Analyze Pictures");
    if b.clicked()
        && let Some(i) = items.first()
    {
        match app.session.execute("clip.analyzeVhs", json!({"items": [i], "apply": false})) {
            Ok(r) => {
                let s = &r["items"][0]["suggestion"];
                if s.is_null() {
                    *v = VhsDraft { fill: v.fill.clone(), ..VhsDraft::default() };
                } else {
                    v.enabled = true;
                    v.head_switch_lines = s["headSwitchLines"].as_u64().unwrap_or(0).min(64) as u32;
                    v.chroma_delay = s["chromaDelay"].as_f64().unwrap_or(0.0) as f32;
                    v.black = s["black"].as_f64().unwrap_or(16.0) as f32;
                    v.white = s["white"].as_f64().unwrap_or(235.0) as f32;
                    v.line_jitter = s["lineJitter"].as_bool().unwrap_or(false);
                    v.chroma_bleed = (s["chromaBleed"].as_f64().unwrap_or(0.0) as f32).clamp(0.0, 12.0);
                    v.dropouts = s["dropouts"].as_bool().unwrap_or(false);
                    v.dot_crawl = s["dotCrawl"].as_bool().unwrap_or(false);
                    v.flicker = s["flicker"].as_bool().unwrap_or(false);
                    v.denoise = (s["denoise"].as_f64().unwrap_or(0.0) as f32).clamp(0.0, 4.0);
                }
            }
            Err(e) => app.ui.status = e.to_string(),
        }
    }
}
