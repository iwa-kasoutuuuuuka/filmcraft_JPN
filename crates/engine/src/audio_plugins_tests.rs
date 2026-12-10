//! Audio plug-in effects through engine commands, with the stand-in plug-in host
//! (`filmcraft_audio_dsp::plugin::fake`): scan, list, apply to clips and tracks, parameters by
//! id, rendering, saving and reopening, and hostile parameters.

use super::*;
use filmcraft_audio_dsp::plugin::{EditorEvent, fake};
use serde_json::json;

fn demo() -> Session {
    fake::install();
    let mut s = Session::default();
    s.execute("file.openDemoProject", json!({})).unwrap();
    s
}

fn fake_id() -> String {
    fake::FakeHost::descriptor().effect_id()
}

fn a1_clip(s: &Session) -> u64 {
    s.active_sequence().unwrap().audio_tracks[0].items[0].id.0
}

fn clip_peak(s: &Session, clip: u64) -> f32 {
    let it = s.active_sequence().unwrap().find_item(ClipId(clip)).unwrap().1.clone();
    let provider = s.media.provider(s.project.clone(), s.services.clone());
    let a0 = it.start.to_units_floor(48000);
    let sig = filmcraft_render::audio::clip_signal(&it, a0, 4800, 48000, &provider).unwrap();
    sig.iter().flatten().fold(0.0f32, |a, v| a.max(v.abs()))
}

#[test]
fn scan_lists_plugins_as_vst3_effects() {
    let mut s = demo();
    let r = s.execute("audioPlugins.scan", json!({})).unwrap();
    let id = fake_id();
    let p = r["plugins"].as_array().unwrap().iter().find(|p| p["effect"] == id.as_str()).unwrap_or_else(|| panic!("{r}"));
    assert_eq!(p["name"], "Fake Gain");
    assert_eq!(p["params"][0]["id"], "p7");
    assert!(r["hosts"].as_array().unwrap().iter().any(|h| h == "VST3"));
    let l = s.execute("audioPlugins.list", json!({})).unwrap();
    assert!(l["plugins"].as_array().unwrap().iter().any(|p| p["effect"] == id.as_str()));
    let fx = s.execute("effects.list", json!({"folder": "Audio Effects/VST3", "detail": true})).unwrap();
    let e = fx.as_array().unwrap().iter().find(|e| e["id"] == id.as_str()).unwrap_or_else(|| panic!("{fx}"));
    assert_eq!(e["kind"], "Audio");
    assert_eq!(e["folder"], "VST3");
    assert_eq!(e["params"][0], "p7");
}

#[test]
fn plugin_effect_applies_renders_and_survives_save() {
    let mut s = demo();
    s.execute("audioPlugins.scan", json!({})).unwrap();
    let clip = a1_clip(&s);
    let before = clip_peak(&s, clip);
    assert!(before > 1e-3);
    // by name, like any effect
    s.execute("effects.apply", json!({"clips": [clip], "effect": "Fake Gain"})).unwrap();
    let it = s.active_sequence().unwrap().find_item(ClipId(clip)).unwrap().1.clone();
    let idx = it.effects.iter().position(|e| e.effect == fake_id()).unwrap();
    let pr = it.effects[idx].plugin.as_ref().expect("plug-in reference");
    assert_eq!(pr.name, "Fake Gain");
    assert_eq!(pr.state_bytes().unwrap(), 0.5f64.to_le_bytes().to_vec(), "initial state captured at apply time");
    // unity at the default
    assert!((clip_peak(&s, clip) - before).abs() < 1e-4);
    // gain 0.25 → ×0.5
    s.execute("effects.setParam", json!({"clip": clip, "effect": idx, "param": "p7", "value": 0.25})).unwrap();
    let half = clip_peak(&s, clip);
    assert!((half - before * 0.5).abs() < 1e-3, "{half} vs {before}");
    // keyframable like any parameter
    s.execute("effects.toggleAnimation", json!({"clip": clip, "effect": idx, "param": "p7"})).unwrap();
    // save, reopen: the effect, its parameter and its plug-in state come back
    let dir = std::env::temp_dir().join(format!("fc-plugins-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join("plugins.filmcraft");
    let path = path.to_str().unwrap();
    s.execute("file.saveAs", json!({"path": path})).unwrap();
    let text = std::fs::read_to_string(path).unwrap();
    assert!(text.contains("\"plugin\"") && text.contains(&fake_id()), "plug-in saved");
    let mut s2 = demo();
    s2.execute("file.open", json!({"path": path})).unwrap();
    let it2 = s2.active_sequence().unwrap().find_item(ClipId(clip)).unwrap().1.clone();
    assert_eq!(it2.effects[idx].effect, fake_id());
    assert_eq!(it2.effects[idx].plugin, it.effects[idx].plugin);
    assert!((clip_peak(&s2, clip) - half).abs() < 1e-3);
    let _ = std::fs::remove_dir_all(&dir);
    // a track insert
    s.execute("mixer.addInsert", json!({"strip": "A1", "effect": fake_id()})).unwrap();
    let t = &s.active_sequence().unwrap().audio_tracks[0];
    assert!(t.effects.iter().any(|e| e.effect == fake_id() && e.plugin.is_some()));
}

#[test]
fn missing_or_hostile_plugins_never_crash() {
    let mut s = demo();
    let clip = a1_clip(&s);
    // an id that is not installed is an unknown effect
    let e = s.execute("effects.apply", json!({"clips": [clip], "effect": "vst3.00000000000000000000000000000BAD"}));
    assert!(e.is_err());
    for bad in ["vst3.", "vst3.../../x", "vst3.\u{0}", &"vst3.A".repeat(100)] {
        assert!(s.execute("effects.apply", json!({"clips": [clip], "effect": bad})).is_err(), "{bad}");
    }
    // a project whose clip has a plug-in that is not installed (hand-edited file) still renders
    let before = clip_peak(&s, clip);
    s.edit_sequence("test", |q, _, _| {
        for t in q.all_tracks_mut() {
            for i in t.items.iter_mut().filter(|i| i.id.0 == clip) {
                let mut e = filmcraft_project::EffectInstance {
                    effect: "vst3.0000000000000000000000000000DEAD".into(),
                    enabled: true,
                    params: Default::default(),
                    masks: Vec::new(),
                    post_fader: false,
                    essential: false,
                    layer: None,
                    plugin: Some(Box::new(filmcraft_project::PluginRef {
                        format: "vst3".into(),
                        uid: "DEAD".into(),
                        name: "Gone".into(),
                        vendor: String::new(),
                        state: "!!not base64!!".into(),
                    })),
                };
                e.params.insert("p1".into(), filmcraft_project::Param::new(filmcraft_project::ParamValue::Float(f64::NAN)));
                e.params.insert("p99999999999".into(), filmcraft_project::Param::new(filmcraft_project::ParamValue::Float(1e300)));
                i.effects.push(e);
            }
        }
        Ok(())
    })
    .unwrap();
    assert!((clip_peak(&s, clip) - before).abs() < 1e-4, "missing plug-in passes audio through");
    // hostile values on a real plug-in parameter are refused or clamped, never a crash
    s.execute("audioPlugins.scan", json!({})).unwrap();
    s.execute("effects.apply", json!({"clips": [clip], "effect": fake_id()})).unwrap();
    let it = s.active_sequence().unwrap().find_item(ClipId(clip)).unwrap().1.clone();
    let idx = it.effects.iter().position(|e| e.effect == fake_id()).unwrap();
    for v in [json!(1e308), json!(-5), json!("x"), json!(null)] {
        let _ = s.execute("effects.setParam", json!({"clip": clip, "effect": idx, "param": "p7", "value": v}));
        assert!(clip_peak(&s, clip).is_finite());
    }
}

fn p7(s: &Session, clip: u64, idx: usize) -> f64 {
    let it = s.active_sequence().unwrap().find_item(ClipId(clip)).unwrap().1.clone();
    it.effects[idx].params["p7"].value.as_f64().unwrap()
}

/// The plug-in's own editor window (the fake host's stand-in editor): gestures become one undo
/// step each, the state is saved in the effect, changes made elsewhere reach the window, and the
/// window closes with its effect. The fake editor is one process-wide stand-in, so this is the
/// only test that opens editors.
#[test]
fn plugin_editor_edits_are_undoable_and_saved() {
    let mut s = demo();
    s.execute("audioPlugins.scan", json!({})).unwrap();
    let clip = a1_clip(&s);
    s.execute("effects.apply", json!({"clips": [clip], "effect": fake_id()})).unwrap();
    let it = s.active_sequence().unwrap().find_item(ClipId(clip)).unwrap().1.clone();
    let idx = it.effects.iter().position(|e| e.effect == fake_id()).unwrap();
    // only plug-ins have editor windows; bad targets are errors
    assert!(s.execute("audioPlugins.openEditor", json!({"clip": clip, "effect": 0})).is_err());
    for bad in [json!({}), json!({"clip": clip}), json!({"clip": clip, "effect": 99}), json!({"clip": 424242, "effect": 0}), json!({"strip": "A9", "slot": 0})]
    {
        assert!(s.execute("audioPlugins.openEditor", bad.clone()).is_err(), "{bad}");
    }
    let opened = fake::editor_shared().opened;
    let r = s.execute("audioPlugins.openEditor", json!({"clip": clip, "effect": idx})).unwrap();
    let ed = r["editor"].as_u64().unwrap();
    assert_eq!(r["name"], "Fake Gain");
    {
        let f = fake::editor_shared();
        assert_eq!(f.opened, opened + 1);
        assert!(f.title.starts_with("Fake Gain — "), "{}", f.title);
        assert_eq!(f.gain, 0.5, "the window shows the effect's value");
    }
    // opening again raises the same window
    let again = s.execute("audioPlugins.openEditor", json!({"clip": clip, "effect": idx})).unwrap();
    assert_eq!(again["editor"].as_u64(), Some(ed));
    assert_eq!(fake::editor_shared().opened, opened + 1);
    // a knob gesture in the window: one undo step, the value at the end, the state saved
    let undo0 = s.history.undo.len();
    fake::editor_shared().queue.extend([EditorEvent::BeginEdit(7), EditorEvent::PerformEdit(7, 0.3)]);
    s.poll_persistence();
    assert_eq!(p7(&s, clip, idx), 0.3, "visible while dragging");
    fake::editor_shared().queue.extend([EditorEvent::PerformEdit(7, 0.2), EditorEvent::PerformEdit(7, 0.25), EditorEvent::EndEdit(7)]);
    s.poll_persistence();
    s.poll_persistence(); // the state requested at the end of the gesture
    assert_eq!(p7(&s, clip, idx), 0.25);
    assert_eq!(s.history.undo.len(), undo0 + 1, "one undo step per gesture");
    assert_eq!(s.history.undo.last().unwrap().0, "Edit Plug-in Parameter");
    let state = |s: &Session| s.active_sequence().unwrap().find_item(ClipId(clip)).unwrap().1.effects[idx].plugin.as_ref().unwrap().state_bytes().unwrap();
    assert_eq!(state(&s), 0.25f64.to_le_bytes().to_vec(), "the plug-in's state is saved in the effect");
    // undo: the value goes back, and so does the window
    fake::editor_shared().sent.clear();
    s.execute("edit.undo", json!({})).unwrap();
    assert_eq!(p7(&s, clip, idx), 0.5);
    s.execute("audioPlugins.editors", json!({})).unwrap();
    assert_eq!(fake::editor_shared().sent, vec![(7, 0.5)]);
    // Effect Controls changes reach the window too (once)
    s.execute("effects.setParam", json!({"clip": clip, "effect": idx, "param": "p7", "value": 0.8})).unwrap();
    s.poll_persistence();
    s.poll_persistence();
    assert_eq!(fake::editor_shared().sent, vec![(7, 0.5), (7, 0.8)]);
    // an edit without a gesture is its own step; hostile values are clamped / dropped
    let n = s.history.undo.len();
    fake::editor_shared().queue.extend([EditorEvent::PerformEdit(7, 7.0), EditorEvent::PerformEdit(99, 0.5)]);
    s.poll_persistence();
    assert_eq!(p7(&s, clip, idx), 1.0);
    assert_eq!(s.history.undo.len(), n + 1);
    // the listing
    let l = s.execute("audioPlugins.editors", json!({})).unwrap();
    assert_eq!(l["editors"][0]["editor"].as_u64(), Some(ed));
    assert_eq!(l["editors"][0]["target"], json!({"clip": clip, "effect": idx}));
    // closing saves the state and removes the window
    fake::editor_shared().gain = 0.125;
    s.execute("audioPlugins.closeEditor", json!({"editor": ed})).unwrap();
    assert_eq!(state(&s), 0.125f64.to_le_bytes().to_vec());
    assert!(s.execute("audioPlugins.editors", json!({})).unwrap()["editors"].as_array().unwrap().is_empty());
    assert!(s.execute("audioPlugins.closeEditor", json!({"editor": ed})).is_err());

    // a track insert: values are set (inserts are not keyframed); the window closes with its effect
    s.execute("mixer.addInsert", json!({"strip": "A1", "effect": fake_id()})).unwrap();
    s.execute("audioPlugins.openEditor", json!({"strip": "A1", "slot": 0})).unwrap();
    fake::editor_shared().queue.push(EditorEvent::PerformEdit(7, 0.1));
    s.poll_persistence();
    let insert_p7 = |s: &Session| {
        let seq = s.active_sequence().unwrap();
        seq.audio_tracks[0].effects[0].params["p7"].value.as_f64().unwrap()
    };
    assert_eq!(insert_p7(&s), 0.1);
    s.execute("mixer.removeInsert", json!({"strip": "A1", "slot": 0})).unwrap();
    s.poll_persistence();
    assert!(s.plugin_editors.is_empty(), "the window closed with its effect");
    assert!(!fake::editor_shared().open);

    // applyEditorEdit directly (agents): same gesture = one step; hostile parameters
    let n = s.history.undo.len();
    for v in [0.6, 0.65] {
        s.execute("audioPlugins.applyEditorEdit", json!({"clip": clip, "effect": idx, "params": {"p7": v}, "gesture": "g1"})).unwrap();
    }
    assert_eq!(p7(&s, clip, idx), 0.65);
    assert_eq!(s.history.undo.len(), n + 1);
    let st = filmcraft_project::gtemplate::base64_encode(&0.3f64.to_le_bytes());
    s.execute("audioPlugins.applyEditorEdit", json!({"clip": clip, "effect": idx, "state": st})).unwrap();
    assert_eq!(state(&s), 0.3f64.to_le_bytes().to_vec());
    for bad in [
        json!({"clip": clip, "effect": idx, "params": {"gain": 0.5}}),
        json!({"clip": clip, "effect": idx, "params": {"p7": "loud"}}),
        json!({"clip": clip, "effect": idx, "params": {"p7": null}}),
        json!({"clip": clip, "effect": idx, "state": "!!not base64!!"}),
        json!({"clip": clip, "effect": 0, "params": {"p7": 0.5}}),
        json!({"clip": clip, "effect": 77, "params": {"p7": 0.5}}),
        json!({"params": {"p7": 0.5}}),
    ] {
        assert!(s.execute("audioPlugins.applyEditorEdit", bad.clone()).is_err(), "{bad}");
    }
}

#[test]
fn scan_reports_blocked_plugins() {
    let mut s = demo();
    let r = s.execute("audioPlugins.scan", json!({"retryBlocked": true})).unwrap();
    assert!(r["blocked"].as_array().unwrap().is_empty());
    assert!(s.execute("audioPlugins.list", json!({})).unwrap()["blocked"].is_array());
}
