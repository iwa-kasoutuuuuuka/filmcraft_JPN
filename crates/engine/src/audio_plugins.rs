//! Audio plug-in commands (`audioPlugins.*`) and the glue between the plug-in catalogue
//! (`filmcraft_audio_dsp::plugin`, filled by the VST3 host in `filmcraft-platform`) and the effect
//! catalogue (`filmcraft_project::register_plugin_effect`).
//!
//! | command | does |
//! |---|---|
//! | `audioPlugins.scan` | search the plug-in folders, load and describe every plug-in, add the effects to the catalogue |
//! | `audioPlugins.list` | the plug-ins found by the last scan (effect ids, parameters), failures, blocked plug-ins and searched folders |
//! | `audioPlugins.openEditor` | open a plug-in effect's own editor window (a clip effect or a track insert) |
//! | `audioPlugins.closeEditor` | close it (its state is saved in the effect first) |
//! | `audioPlugins.editors` | the open editor windows |
//! | `audioPlugins.applyEditorEdit` | apply parameter values / state from an editor (what the editor windows send; one undo step per gesture) |
//!
//! Plug-in editors: the window runs on the platform's plug-in GUI thread with its own instance of
//! the plug-in. [`pump_editors`] (called every frame through `Session::poll_persistence`, and by
//! `audioPlugins.editors`) turns what the user does there into `audioPlugins.applyEditorEdit`:
//! one undo step per knob gesture (begin … end), keyframes on animated clip parameters like the
//! Effect Controls sliders, and the plug-in's state saved in the effect when a gesture ends and
//! when the window closes. Values changed anywhere else (undo, Effect Controls, keyframes under the
//! playhead) are sent back to the window.
//!
//! Plug-in effects are then ordinary audio effects: `effects.apply {"effect":"vst3.<uid>"}` (or the
//! plug-in's name), `mixer.addInsert`, `effects.setParam` with `p<id>` parameters (normalised 0…1,
//! keyframable). Applying one creates an instance once, so a plug-in that cannot load is an error
//! right away, and stores the plug-in's initial state in the effect (saved with the project).

use std::collections::{HashMap, HashSet};

use serde_json::{Value, json};

use filmcraft_audio_dsp::plugin::{self, EditorEvent, EditorRequest, PluginDescriptor, PluginEditor, ProcessConfig, ScanOptions};
use filmcraft_project::effect::{PluginEffectSpec, PluginParamSpec};
use filmcraft_project::{ClipId, EffectInstance, ParamValue, Project, Sequence, TrackId};
use filmcraft_time::Tick;

use crate::commands::{CommandSpec, always, bad, clip_p, str_p, u64_p};
use crate::{EngineError, Result, Session};

/// The effect-catalogue entry of a scanned plug-in.
fn spec_of(d: &PluginDescriptor) -> PluginEffectSpec {
    PluginEffectSpec {
        effect_id: d.effect_id(),
        format: d.format.id().to_string(),
        uid: d.uid.clone(),
        name: d.name.clone(),
        vendor: d.vendor.clone(),
        folder: d.format.label().to_string(),
        params: d
            .params
            .iter()
            .take(plugin::MAX_PARAMS)
            .map(|p| PluginParamSpec { key: plugin::param_key(p.id), label: p.name.clone(), default: p.default, automatable: p.automatable })
            .collect(),
    }
}

/// Add every plug-in of the catalogue to the effect catalogue.
pub fn register_catalog() -> usize {
    plugin::plugins().iter().filter_map(|d| filmcraft_project::effect::register_plugin_effect(spec_of(d))).count()
}

/// Scan for plug-ins and register them as effects (the desktop app may call this off the UI
/// thread; it is what `audioPlugins.scan` runs).
pub fn scan_and_register() -> plugin::ScanReport {
    scan_and_register_with(ScanOptions::default())
}

/// [`scan_and_register`] with options (`retry_blocked`: scan plug-ins that crashed or hung before).
pub fn scan_and_register_with(options: ScanOptions) -> plugin::ScanReport {
    let r = plugin::scan_with(options);
    register_catalog();
    r
}

fn uses_plugins(p: &Project) -> bool {
    let fx = |v: &[EffectInstance]| v.iter().any(|e| plugin::is_plugin_effect(&e.effect));
    p.sequences()
        .filter_map(|i| i.as_sequence())
        .any(|q| fx(&q.master_effects) || q.all_tracks().chain(q.submix_tracks.iter()).any(|t| fx(&t.effects) || t.items.iter().any(|i| fx(&i.effects))))
}

/// A project was opened: when it uses plug-ins and nothing was scanned yet, scan now so its
/// plug-in effects show their parameters (rendering would scan on first use anyway).
pub(crate) fn on_project_installed(p: &Project) {
    if !plugin::scanned() && !plugin::host_formats().is_empty() && uses_plugins(p) {
        plugin::ensure_scanned();
        register_catalog();
    }
}

/// Make a new effect instance ready: for a plug-in effect, create the plug-in once (so one that
/// cannot load fails now, with its reason) and store its initial state. Other effects are left
/// as they are.
pub(crate) fn prepare_instance(inst: &mut EffectInstance, sample_rate: u32, cmd: &str) -> Result<()> {
    if !plugin::is_plugin_effect(&inst.effect) {
        return Ok(());
    }
    let sr = if sample_rate == 0 { 48000.0 } else { sample_rate as f32 };
    let (_, mut p) = plugin::instantiate(&inst.effect, ProcessConfig { sample_rate: sr, channels: 2, max_block: 1024 }, None).map_err(|e| bad(cmd, e.0))?;
    if let Ok(state) = p.save_state()
        && let Some(r) = inst.plugin.as_mut()
    {
        r.set_state(&state);
    }
    Ok(())
}

fn describe(d: &PluginDescriptor) -> Value {
    json!({
        "effect": d.effect_id(),
        "format": d.format.label(),
        "name": d.name,
        "vendor": d.vendor,
        "version": d.version,
        "categories": d.categories,
        "path": d.path.display().to_string(),
        "params": d.params.iter().take(plugin::MAX_PARAMS).map(|p| json!({
            "id": plugin::param_key(p.id),
            "name": p.name,
            "units": p.units,
            "default": p.default,
            "steps": p.steps,
            "automatable": p.automatable,
        })).collect::<Vec<_>>(),
    })
}

fn report(plugins: &[Value], failures: &[(std::path::PathBuf, String)], blocked: &[(std::path::PathBuf, String)], folders: &[std::path::PathBuf]) -> Value {
    json!({
        "hosts": plugin::host_formats().iter().map(|f| f.label()).collect::<Vec<_>>(),
        "scanned": plugin::scanned(),
        "plugins": plugins,
        "failures": failures.iter().map(|(p, why)| json!({"path": p.display().to_string(), "error": why})).collect::<Vec<_>>(),
        "blocked": blocked.iter().map(|(p, why)| json!({"path": p.display().to_string(), "reason": why})).collect::<Vec<_>>(),
        "folders": folders.iter().map(|p| p.display().to_string()).collect::<Vec<_>>(),
    })
}

fn scan_cmd(s: &mut Session, p: &Value) -> Result<Value> {
    if plugin::host_formats().is_empty() {
        return Err(bad("audioPlugins.scan", "audio plug-ins are not supported on this system yet (VST3 hosting is available on Windows)"));
    }
    let retry_blocked = p.get("retryBlocked").and_then(Value::as_bool).unwrap_or(false);
    let r = scan_and_register_with(ScanOptions { retry_blocked });
    s.toast(format!(
        "Audio plug-ins: {} found{}{}",
        r.plugins.len(),
        if r.failures.is_empty() { String::new() } else { format!(", {} could not be loaded", r.failures.len()) },
        if r.blocked.is_empty() { String::new() } else { format!(", {} blocked (crashed or hung while scanning)", r.blocked.len()) }
    ));
    for (path, why) in &r.blocked {
        s.log.push(crate::panels::Level::Warning, "plug-ins", format!("{} was blocked: {why}", path.display()));
    }
    let plugins: Vec<Value> = r.plugins.iter().map(describe).collect();
    Ok(report(&plugins, &r.failures, &r.blocked, &r.folders))
}

fn list_cmd(_s: &mut Session, _p: &Value) -> Result<Value> {
    let plugins: Vec<Value> = plugin::plugins().iter().map(|d| describe(d)).collect();
    let (failures, folders) = plugin::last_scan_problems();
    Ok(report(&plugins, &failures, &plugin::last_scan_blocked(), &folders))
}

// ------------------------------------------------------------------------------------------------
// Plug-in editor windows
// ------------------------------------------------------------------------------------------------

/// The effect a plug-in editor edits.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum EditorTarget {
    /// Effect `index` of a clip.
    Clip { clip: ClipId, index: usize },
    /// Insert `slot` of a track / submix / the Mix.
    Insert { strip: TrackId, slot: usize },
}

impl EditorTarget {
    fn to_json(self, seq: Option<&Sequence>) -> Value {
        match self {
            EditorTarget::Clip { clip, index } => json!({"clip": clip.0, "effect": index}),
            EditorTarget::Insert { strip, slot } => {
                json!({"strip": seq.map_or_else(|| strip.0.to_string(), |q| crate::mixer::strip_label(q, strip)), "slot": slot})
            }
        }
    }
}

/// An open plug-in editor window ([`Session::plugin_editors`]).
pub struct OpenEditor {
    pub id: u64,
    pub target: EditorTarget,
    pub effect: String,
    pub name: String,
    editor: Box<dyn PluginEditor>,
    /// The values the window shows (sent to it or received from it).
    last: HashMap<u32, f64>,
    /// Parameters the user is dragging in the window (begin without end yet).
    active: HashSet<u32>,
    /// Undo-merge key of the gesture in progress (or of the last one, for its state).
    gesture: Option<String>,
    gestures: u64,
}

impl OpenEditor {
    fn new_gesture(&mut self) -> String {
        self.gestures = self.gestures.wrapping_add(1);
        let k = format!("plugin-editor:{}:{}", self.id, self.gestures);
        self.gesture = Some(k.clone());
        k
    }
}

/// Most editor windows open at once.
const MAX_EDITORS: usize = 32;
const EDIT_LABEL: &str = "Edit Plug-in Parameter";

fn target_p(s: &Session, p: &Value, cmd: &str) -> Result<EditorTarget> {
    let seq = s.active_sequence().ok_or(EngineError::NoSequence)?;
    if let Some(clip) = clip_p(p, "clip") {
        let index = u64_p(p, "effect").or_else(|| u64_p(p, "index")).ok_or_else(|| bad(cmd, "need `effect` (the effect's index on the clip)"))?;
        return Ok(EditorTarget::Clip { clip, index: usize::try_from(index).unwrap_or(usize::MAX) });
    }
    if let Some(v) = p.get("strip").or_else(|| p.get("track")) {
        let strip = crate::mixer::strip_ref(seq, v).ok_or_else(|| bad(cmd, format!("no strip {v}")))?;
        let slot = u64_p(p, "slot").ok_or_else(|| bad(cmd, "need `slot` (0-based)"))?;
        return Ok(EditorTarget::Insert { strip, slot: usize::try_from(slot).unwrap_or(usize::MAX) });
    }
    Err(bad(cmd, "need `clip` + `effect`, or `strip` + `slot`"))
}

/// The effect instance of a target, and the media time its clip parameters are read at.
fn target_effect(seq: &Sequence, t: EditorTarget, at: Tick) -> Option<(EffectInstance, Option<Tick>)> {
    match t {
        EditorTarget::Clip { clip, index } => {
            let (_, it) = seq.find_item(clip)?;
            let mt = it.source_time_at(at.clamp(it.start, it.end() - Tick(1)));
            Some((it.effects.get(index)?.clone(), Some(mt)))
        }
        EditorTarget::Insert { strip, slot } => Some((seq.strip(strip)?.effects.get(slot)?.clone(), None)),
    }
}

/// The plug-in parameter values of an effect (normalised; at media time `mt` for clip effects).
fn effect_values(e: &EffectInstance, mt: Option<Tick>) -> Vec<(u32, f64)> {
    let mut v: Vec<(u32, f64)> = e
        .params
        .iter()
        .filter_map(|(k, p)| {
            let id = plugin::parse_param_key(k)?;
            let val = match mt {
                Some(t) => p.value_at(t),
                None => p.value.clone(),
            };
            Some((id, val.as_f64()?.clamp(0.0, 1.0)))
        })
        .collect();
    v.sort_by_key(|(id, _)| *id);
    v.truncate(plugin::MAX_PARAMS);
    v
}

fn target_name(seq: &Sequence, t: EditorTarget) -> String {
    match t {
        EditorTarget::Clip { clip, .. } => seq.find_item(clip).map(|(_, it)| it.name.clone()).unwrap_or_default(),
        EditorTarget::Insert { strip, .. } => crate::mixer::strip_label(seq, strip),
    }
}

/// Apply values and / or a state blob from an editor to the target effect, as one undo step per
/// `key` (a gesture). Clip parameters are set at the playhead (a keyframe when animated).
pub fn apply_editor_edit(s: &mut Session, t: EditorTarget, params: &[(u32, f64)], state: Option<&[u8]>, key: &str) -> Result<()> {
    const CMD: &str = "audioPlugins.applyEditorEdit";
    let seq_id = s.state.active_sequence.ok_or(EngineError::NoSequence)?;
    let ph = s.playhead();
    let params: Vec<(String, f64)> =
        params.iter().filter(|(_, v)| v.is_finite()).take(plugin::MAX_PARAMS).map(|&(id, v)| (plugin::param_key(id), v.clamp(0.0, 1.0))).collect();
    let state = state.map(<[u8]>::to_vec);
    s.edit_merged(EDIT_LABEL, key, move |p, _| {
        let seq = p.sequence_mut(seq_id).ok_or(EngineError::NoSequence)?;
        let apply = |e: &mut EffectInstance, mt: Option<Tick>| -> Result<()> {
            if !plugin::is_plugin_effect(&e.effect) {
                return Err(bad(CMD, "not a plug-in effect"));
            }
            for (k, v) in &params {
                if e.param(k).is_none()
                    && let Some(d) = e.def().and_then(|d| d.param(k))
                {
                    e.params.insert(k.clone(), filmcraft_project::Param::new(d.default.clone()));
                }
                let Some(prm) = e.param_mut(k) else { continue };
                match mt {
                    Some(t) => prm.set_at(t, ParamValue::Float(*v)),
                    None => prm.value = ParamValue::Float(*v),
                }
            }
            if let (Some(b), Some(r)) = (&state, e.plugin.as_mut())
                && !r.set_state(b)
            {
                return Err(bad(CMD, "the plug-in's state is too large to save in the project"));
            }
            Ok(())
        };
        match t {
            EditorTarget::Clip { clip, index } => {
                let (_, it) = seq.find_item_mut(clip).ok_or_else(|| bad(CMD, "no such clip"))?;
                let mt = it.source_time_at(ph.clamp(it.start, it.end() - Tick(1)));
                let e = it.effects.get_mut(index).ok_or_else(|| bad(CMD, "no such effect on the clip"))?;
                apply(e, Some(mt))
            }
            EditorTarget::Insert { strip, slot } => {
                seq.with_strip_mut(strip, |tr| tr.effects.get_mut(slot).map(|e| apply(e, None))).flatten().ok_or_else(|| bad(CMD, "no effect in that slot"))?
            }
        }
    })
}

fn editor_json(s: &Session, e: &OpenEditor) -> Value {
    json!({"editor": e.id, "effect": e.effect, "name": e.name, "target": e.target.to_json(s.active_sequence())})
}

fn open_editor_cmd(s: &mut Session, p: &Value) -> Result<Value> {
    const CMD: &str = "audioPlugins.openEditor";
    let t = target_p(s, p, CMD)?;
    if let Some(i) = s.plugin_editors.iter().position(|e| e.target == t) {
        s.plugin_editors[i].editor.focus();
        return Ok(editor_json(s, &s.plugin_editors[i]));
    }
    if s.plugin_editors.len() >= MAX_EDITORS {
        return Err(bad(CMD, format!("{MAX_EDITORS} plug-in editors are open; close one first")));
    }
    let seq = s.active_sequence().ok_or(EngineError::NoSequence)?;
    let (e, mt) = target_effect(seq, t, s.playhead()).ok_or_else(|| bad(CMD, "no such effect"))?;
    if !plugin::is_plugin_effect(&e.effect) {
        return Err(bad(CMD, "only audio plug-in effects have an editor window"));
    }
    let values = effect_values(&e, mt);
    let state = e.plugin.as_ref().and_then(|r| r.state_bytes());
    let pname = e.plugin.as_ref().map(|r| r.name.clone()).or_else(|| e.def().map(|d| d.name.to_string())).unwrap_or_else(|| e.effect.clone());
    let title = format!("{pname} — {}", target_name(seq, t));
    let sample_rate = if seq.settings.sample_rate == 0 { 48000.0 } else { seq.settings.sample_rate as f32 };
    let (_, editor) = plugin::open_editor(&e.effect, EditorRequest { title: &title, state: state.as_deref(), params: &values, sample_rate })
        .map_err(|err| bad(CMD, err.0))?;
    static NEXT: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);
    let ed = OpenEditor {
        id: NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed),
        target: t,
        effect: e.effect.clone(),
        name: pname,
        editor,
        last: values.into_iter().collect(),
        active: HashSet::new(),
        gesture: None,
        gestures: 0,
    };
    let out = editor_json(s, &ed);
    s.plugin_editors.push(ed);
    Ok(out)
}

fn close_editor_cmd(s: &mut Session, p: &Value) -> Result<Value> {
    const CMD: &str = "audioPlugins.closeEditor";
    let i = match u64_p(p, "editor") {
        Some(id) => s.plugin_editors.iter().position(|e| e.id == id),
        None => {
            let t = target_p(s, p, CMD)?;
            s.plugin_editors.iter().position(|e| e.target == t)
        }
    }
    .ok_or_else(|| bad(CMD, "no such editor window"))?;
    s.plugin_editors[i].editor.close();
    // the window answers with its state and Closed on the next pump
    pump_editors(s);
    Ok(Value::Null)
}

fn editors_cmd(s: &mut Session, _p: &Value) -> Result<Value> {
    pump_editors(s);
    Ok(json!({"editors": s.plugin_editors.iter().map(|e| editor_json(s, e)).collect::<Vec<_>>()}))
}

fn apply_edit_cmd(s: &mut Session, p: &Value) -> Result<Value> {
    const CMD: &str = "audioPlugins.applyEditorEdit";
    let t = target_p(s, p, CMD)?;
    let mut params = Vec::new();
    if let Some(obj) = p.get("params").and_then(Value::as_object) {
        for (k, v) in obj.iter().take(plugin::MAX_PARAMS) {
            let id = plugin::parse_param_key(k).ok_or_else(|| bad(CMD, format!("`{k}` is not a plug-in parameter (p<id>)")))?;
            let v = v.as_f64().filter(|v| v.is_finite()).ok_or_else(|| bad(CMD, format!("`{k}` needs a number 0…1")))?;
            params.push((id, v));
        }
    }
    let state = match str_p(p, "state") {
        Some(b) => Some(filmcraft_project::gtemplate::base64_decode(b).ok_or_else(|| bad(CMD, "`state` is not base64"))?),
        None => None,
    };
    let key = str_p(p, "gesture").map_or_else(|| format!("plugin-edit:{}", s.revision), |g| format!("plugin-gesture:{g}"));
    apply_editor_edit(s, t, &params, state.as_deref(), &key)?;
    Ok(Value::Null)
}

/// Apply what the user did in the open editor windows and keep the windows in step with the
/// project (call every frame; [`Session::poll_persistence`] does).
pub fn pump_editors(s: &mut Session) {
    if s.plugin_editors.is_empty() {
        return;
    }
    let revision = s.revision;
    let editors = std::mem::take(&mut s.plugin_editors);
    let mut keep = Vec::with_capacity(editors.len());
    for mut ed in editors {
        if pump_one(s, &mut ed) {
            keep.push(ed);
        }
    }
    // (nothing opens editors while pumping, but keep any that were)
    keep.append(&mut s.plugin_editors);
    s.plugin_editors = keep;
    if s.revision != revision {
        // as after a command: auto-save sees the change, playback hears it
        s.sync_persistence();
        s.previews.live.publish_project(s.project.clone());
    }
}

/// One editor: `false` when it is finished.
fn pump_one(s: &mut Session, ed: &mut OpenEditor) -> bool {
    let mut batch: Vec<(u32, f64)> = Vec::new();
    let mut alive = true;
    let flush = |s: &mut Session, ed: &mut OpenEditor, batch: &mut Vec<(u32, f64)>| {
        if batch.is_empty() {
            return;
        }
        let key = match &ed.gesture {
            Some(k) if !ed.active.is_empty() => k.clone(),
            _ => ed.new_gesture(),
        };
        for &(id, v) in batch.iter() {
            ed.last.insert(id, v);
        }
        if let Err(e) = apply_editor_edit(s, ed.target, batch, None, &key) {
            s.log.push(crate::panels::Level::Warning, "plug-ins", format!("{}: {e}", ed.name));
        }
        batch.clear();
    };
    for ev in ed.editor.poll() {
        match ev {
            EditorEvent::BeginEdit(id) => {
                if ed.active.is_empty() {
                    flush(s, ed, &mut batch);
                    ed.new_gesture();
                }
                ed.active.insert(id);
            }
            EditorEvent::PerformEdit(id, v) if v.is_finite() => {
                let v = v.clamp(0.0, 1.0);
                if let Some(b) = batch.iter_mut().find(|(p, _)| *p == id) {
                    b.1 = v;
                } else if batch.len() < plugin::MAX_PARAMS {
                    batch.push((id, v));
                }
            }
            EditorEvent::PerformEdit(..) => {}
            EditorEvent::EndEdit(id) => {
                flush(s, ed, &mut batch);
                ed.active.remove(&id);
                if ed.active.is_empty() {
                    ed.editor.request_state();
                }
            }
            EditorEvent::State(b) => {
                flush(s, ed, &mut batch);
                let key = ed.gesture.clone().unwrap_or_else(|| ed.new_gesture());
                if let Err(e) = apply_editor_edit(s, ed.target, &[], Some(&b), &key) {
                    s.log.push(crate::panels::Level::Warning, "plug-ins", format!("{}: {e}", ed.name));
                }
            }
            EditorEvent::Closed => alive = false,
            EditorEvent::Failed(why) => {
                s.toast(format!("{}: {why}", ed.name));
                alive = false;
            }
        }
    }
    flush(s, ed, &mut batch);
    if !alive {
        return false;
    }
    // the effect is gone (deleted, undone) or replaced: close the window
    let Some(seq) = s.active_sequence() else {
        ed.editor.close();
        return false;
    };
    let Some((e, mt)) = target_effect(seq, ed.target, s.playhead()).filter(|(e, _)| e.effect == ed.effect) else {
        ed.editor.close();
        return false;
    };
    // values changed elsewhere go to the window (not the ones the user is dragging)
    for (id, v) in effect_values(&e, mt) {
        if ed.active.contains(&id) {
            continue;
        }
        if ed.last.get(&id).is_none_or(|l| (l - v).abs() > 1e-9) {
            ed.last.insert(id, v);
            ed.editor.set_param(id, v);
        }
    }
    true
}

pub fn commands() -> Vec<CommandSpec> {
    vec![
        CommandSpec {
            id: "audioPlugins.scan",
            label: "Scan Audio Plug-ins",
            menu: &[],
            shortcut: None,
            params: "{}",
            enabled: always,
            run: scan_cmd,
            journal: false,
        },
        CommandSpec {
            id: "audioPlugins.list",
            label: "List Audio Plug-ins",
            menu: &[],
            shortcut: None,
            params: "{}",
            enabled: always,
            run: list_cmd,
            journal: false,
        },
        CommandSpec {
            id: "audioPlugins.openEditor",
            label: "Open Plug-in Editor",
            menu: &[],
            shortcut: None,
            params: r#"{"clip":id,"effect":index} | {"strip":"A1"|"S1"|"Mix"|id,"slot":n}"#,
            enabled: always,
            run: open_editor_cmd,
            journal: false,
        },
        CommandSpec {
            id: "audioPlugins.closeEditor",
            label: "Close Plug-in Editor",
            menu: &[],
            shortcut: None,
            params: r#"{"editor":n} | {"clip":id,"effect":index} | {"strip":ref,"slot":n}"#,
            enabled: always,
            run: close_editor_cmd,
            journal: false,
        },
        CommandSpec {
            id: "audioPlugins.editors",
            label: "List Plug-in Editors",
            menu: &[],
            shortcut: None,
            params: "{}",
            enabled: always,
            run: editors_cmd,
            journal: false,
        },
        CommandSpec {
            id: "audioPlugins.applyEditorEdit",
            label: "Edit Plug-in Parameter",
            menu: &[],
            shortcut: None,
            params: r#"{"clip":id,"effect":index | "strip":ref,"slot":n, "params":{"p<id>":0..1}?, "state":base64?, "gesture":str? (same gesture = one undo step)}"#,
            enabled: always,
            run: apply_edit_cmd,
            journal: true,
        },
    ]
}
