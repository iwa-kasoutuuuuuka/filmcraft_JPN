//! Menu long tail (M3.11): the dialogs of Find, Create Search Bin, Project Settings (General /
//! Scratch Disks / Ingest Settings), Get Media File Properties, Edit Offline, Source Settings,
//! Update Metadata, Automate to Sequence, Scene Edit Detection, Normalize Mix Track, Simplify
//! Sequence, Transcribe Sequence, Save as Template, Add Flash Cue Marker and the System
//! Compatibility Report, Auto Switch by Speaker, Auto Edit and Make Cover Image; plus the frontend side of Edit Original / Reveal Log Files (the OS
//! opener), Generate Audio Waveform (the timeline's peak cache), Import from Media Browser (the
//! Media Browser selection) and View ▸ Dynamic Audio Waveforms.
//!
//! The open dialog lives in `UiState::extras.dialog` (serde, like `clip_dialogs`): the engine
//! command it runs and the parameters being edited, so agents open it from the menu, change
//! `params` with `ui.set {"menuDialog": {...}}` and click OK. Menu items invoked without params
//! open the dialog; with params the engine command runs directly.
//!
//! Automation ids (`<p>` = the dialog prefix, `<key>` = a parameter): `<p>.ok`, `<p>.cancel` and
//! `<p>.<key>` for each control; radio buttons `<p>.<key>.<value>`; Find rows
//! `find.row.<n>.column|operator|text`; Project Settings tabs `projectSettings.tab.<general|scratchDisks|ingest>`,
//! scratch rows `projectSettings.scratch.<key>` / `.browse` / `.same`.

use egui::{Align2, RichText};
use filmcraft_project::{FindOp, find::COLUMNS};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::FilmcraftApp;
use crate::dock::PanelKind;
use crate::state::ClipDialogDraft;

/// Frontend state of the M3.11 menu items (`UiState::extras`).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Extras {
    /// The open dialog (None = closed).
    pub dialog: Option<ClipDialogDraft>,
    /// View ▸ Dynamic Audio Waveforms: logarithmic (dB) waveform display; off = linear amplitude.
    pub dynamic_waveforms: bool,
    /// Paths handed to the operating system's opener (Edit Original, Reveal Log Files), newest last.
    pub opened: Vec<String>,
}

impl Default for Extras {
    fn default() -> Self {
        Extras { dialog: None, dynamic_waveforms: true, opened: Vec::new() }
    }
}

type Elems = Vec<(String, egui::Rect, String)>;

fn push(elems: &mut Elems, id: impl Into<String>, r: &egui::Response, label: impl Into<String>) {
    elems.push((id.into(), r.rect, label.into()));
}

/// Dialog title, automation prefix and OK button text of a command's dialog.
fn meta(command: &str) -> Option<(&'static str, &'static str, &'static str)> {
    Some(match command {
        "edit.find" => ("Find", "find", "Find"),
        "file.newSearchBin" => ("Create Search Bin", "searchBin", "OK"),
        "project.settings" => ("Project Settings", "projectSettings", "OK"),
        "file.mediaProperties" => ("Properties", "properties", "Close"),
        "clip.editOffline" => ("Edit Offline File", "editOffline", "OK"),
        "clip.sourceSettings" => ("Source Settings", "sourceSettings", "OK"),
        "clip.updateMetadata" => ("Update Metadata", "updateMetadata", "OK"),
        "clip.automateToSequence" => ("Automate To Sequence", "automate", "OK"),
        "clip.sceneEditDetection" => ("Scene Edit Detection", "sceneDetect", "Analyze"),
        "sequence.normalizeMixTrack" => ("Normalize Mix Track", "normalizeMix", "OK"),
        "sequence.removeSilence" => ("Remove Silence", "removeSilence", "Remove"),
        "multicam.autoSwitch" => ("Auto Switch by Speaker", "autoSwitch", "Switch"),
        "sequence.makeVertical" => ("Make Vertical Version", "makeVertical", "Create"),
        "sequence.makeShort" => ("Make Short Video", "makeShort", "Create"),
        "sequence.autoEdit" => ("Auto Edit", "autoEdit", "Edit"),
        "sequence.makeCover" => ("Make Cover Image", "makeCover", "Export"),
        "sequence.zoomJumpCuts" => ("Zoom Jump Cuts", "zoomJumpCuts", "Zoom"),
        "sequence.autoChapters" => ("Add Chapters Automatically", "autoChapters", "Add"),
        "sequence.makeHighlight" => ("Make Highlight Short", "makeHighlight", "Create"),
        "sequence.makeHighlights" => ("Make Several Shorts", "makeHighlights", "Create"),
        "sequence.addHook" => ("Add Opening Hook", "addHook", "Add"),
        "sequence.addBroll" => ("Add B-roll Automatically", "addBroll", "Add"),
        "sequence.addReactions" => ("Add Reaction Effects", "addReactions", "Add"),
        "sequence.makeThumbnails" => ("Make Thumbnail Candidates", "makeThumbnails", "Export"),
        "export.forPlatforms" => ("Export for Platforms", "exportForPlatforms", "Export"),
        "sequence.writeDescription" => ("Write Video Description", "writeDescription", "Create"),
        "captions.styleBySpeaker" => ("Caption Colours by Speaker", "styleBySpeaker", "OK"),
        "captions.translate" => ("Translate Captions", "translateCaptions", "Translate"),
        "captions.exportAll" => ("Export All Captions", "exportAllCaptions", "Export"),
        "clip.censor" => ("Censor Area", "censor", "OK"),
        "sequence.simplify" => ("Simplify Sequence", "simplify", "Simplify"),
        "sequence.transcribe" => ("Transcribe Sequence", "transcribe", "Transcribe"),
        "file.saveAsTemplate" => ("Save as Template", "saveTemplate", "Save"),
        "markers.addFlashCue" => ("Flash Cue Marker", "flashCue", "OK"),
        "markers.addChapter" => ("Chapter Marker", "chapterMarker", "OK"),
        "clip.nest" => ("Nested Sequence Name", "nest", "OK"),
        "sequence.addTracks" => ("Add Tracks", "addTracks", "OK"),
        "sequence.settings" => ("Sequence Settings", "sequenceSettings", "OK"),
        "captions.newTrack" => ("New Caption Track", "captionTrack", "OK"),
        "help.systemCompatibilityReport" => ("System Compatibility Report", "systemReport", "Close"),
        _ => return None,
    })
}

/// Commands whose menu item opens a dialog (the Project Settings items share one).
fn dialog_command(id: &str) -> Option<&'static str> {
    Some(match id {
        "file.projectSettings.general" | "file.projectSettings.scratchDisks" | "project.ingestSettings" => "project.settings",
        "edit.find" => "edit.find",
        "file.newSearchBin" => "file.newSearchBin",
        "file.mediaProperties" => "file.mediaProperties",
        "clip.editOffline" => "clip.editOffline",
        "clip.sourceSettings" => "clip.sourceSettings",
        "clip.updateMetadata" => "clip.updateMetadata",
        "clip.automateToSequence" => "clip.automateToSequence",
        "clip.sceneEditDetection" => "clip.sceneEditDetection",
        "sequence.normalizeMixTrack" => "sequence.normalizeMixTrack",
        "sequence.removeSilence" => "sequence.removeSilence",
        "multicam.autoSwitch" => "multicam.autoSwitch",
        "sequence.makeVertical" => "sequence.makeVertical",
        "sequence.makeShort" => "sequence.makeShort",
        "sequence.autoEdit" => "sequence.autoEdit",
        "sequence.makeCover" => "sequence.makeCover",
        "sequence.zoomJumpCuts" => "sequence.zoomJumpCuts",
        "sequence.autoChapters" => "sequence.autoChapters",
        "sequence.makeHighlight" => "sequence.makeHighlight",
        "sequence.makeHighlights" => "sequence.makeHighlights",
        "sequence.addHook" => "sequence.addHook",
        "sequence.addBroll" => "sequence.addBroll",
        "sequence.addReactions" => "sequence.addReactions",
        "sequence.makeThumbnails" => "sequence.makeThumbnails",
        "export.forPlatforms" => "export.forPlatforms",
        "sequence.writeDescription" => "sequence.writeDescription",
        "captions.styleBySpeaker" => "captions.styleBySpeaker",
        "captions.translate" => "captions.translate",
        "captions.exportAll" => "captions.exportAll",
        "clip.censor" => "clip.censor",
        "sequence.simplify" => "sequence.simplify",
        "sequence.transcribe" => "sequence.transcribe",
        "file.saveAsTemplate" => "file.saveAsTemplate",
        "markers.addFlashCue" => "markers.addFlashCue",
        // these ran straight away from the menu, without their dialogs
        "markers.addChapter" => "markers.addChapter",
        "clip.nest" => "clip.nest",
        "sequence.addTracks" => "sequence.addTracks",
        "sequence.settings" => "sequence.settings",
        "captions.newTrack" => "captions.newTrack",
        _ => return None,
    })
}

fn enabled(app: &FilmcraftApp, id: &str) -> Result<(), String> {
    filmcraft_engine::find_command(id).map_or(Ok(()), |c| (c.enabled)(&app.session))
}

/// Checkmark state of this module's toggles in the menus.
pub fn checked(app: &FilmcraftApp, id: &str) -> Option<bool> {
    (id == "view.dynamicAudioWaveforms").then_some(app.ui.extras.dynamic_waveforms)
}

/// Project Settings ▸ General ▸ Renderer is "Software Only": the Program monitor composites on
/// the CPU.
pub fn software_renderer(app: &FilmcraftApp) -> bool {
    app.session.project.settings.renderer == filmcraft_engine::project_tools::RENDERER_SOFTWARE
}

/// Hand a path to the operating system (open it in its default application, or reveal it in the
/// file manager). The host hook does it on the desktop; otherwise the path is opened as a
/// `file://` URL.
pub fn open_path(app: &mut FilmcraftApp, ctx: &egui::Context, path: &str, reveal: bool) -> Result<(), String> {
    app.ui.extras.opened.push(path.to_string());
    if app.ui.extras.opened.len() > 50 {
        app.ui.extras.opened.remove(0);
    }
    match app.hooks.open_path.as_mut() {
        Some(f) => f(path, reveal),
        None => {
            let p = path.replace('\\', "/");
            ctx.open_url(egui::OpenUrl::new_tab(format!("file://{}{p}", if p.starts_with('/') { "" } else { "/" })));
            Ok(())
        }
    }
}

/// Where Reveal Log Files points: `<data dir>/Logs` (the temp folder without a data directory).
pub fn logs_dir(app: &FilmcraftApp) -> std::path::PathBuf {
    app.session.prefs_path.as_ref().and_then(|p| p.parent()).map(|d| d.join("Logs")).unwrap_or_else(|| filmcraft_engine::temp_dir().join("FilmCraft Logs"))
}

/// Write this session's log (system report and the command journal) into [`logs_dir`].
fn write_session_log(app: &FilmcraftApp) -> Result<std::path::PathBuf, String> {
    let dir = logs_dir(app);
    std::fs::create_dir_all(&dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    let path = dir.join(format!("session-{}.log", std::process::id()));
    let mut text = format!("{}\n", system_report(app));
    for (id, p) in app.session.journal.iter().rev().take(2000).collect::<Vec<_>>().into_iter().rev() {
        text.push_str(&format!("{}\n", json!({"command": id, "params": p})));
    }
    std::fs::write(&path, text).map_err(|e| format!("{}: {e}", path.display()))?;
    Ok(path)
}

/// The engine's report plus the GPU adapter (wgpu) when the GPU compositor is on.
pub fn system_report(app: &FilmcraftApp) -> Value {
    let mut r = filmcraft_engine::project_tools::system_report();
    let gpu = app.gpu.as_ref().map(|g| {
        let i = g.render_state.adapter.get_info();
        json!({"name": i.name, "backend": format!("{:?}", i.backend), "type": format!("{:?}", i.device_type), "driver": i.driver, "driverInfo": i.driver_info})
    });
    let ok = gpu.is_some();
    r["gpu"] = gpu.unwrap_or(Value::Null);
    let detail = if ok { r["gpu"]["name"].as_str().unwrap_or("wgpu adapter").to_string() } else { "no GPU adapter: the CPU compositor is used".to_string() };
    if let Some(c) = r["checks"].as_array_mut() {
        c.push(json!({"name": "GPU acceleration", "ok": ok, "detail": detail}));
    }
    r
}

/// Menu / shortcut entry points. Returns None for ids this module doesn't handle.
pub fn route(app: &mut FilmcraftApp, ctx: &egui::Context, id: &str, params: &Value) -> Option<Result<Value, String>> {
    let empty = params.as_object().is_none_or(|m| m.is_empty());
    // UI commands
    match id {
        "view.dynamicAudioWaveforms" => {
            app.ui.extras.dynamic_waveforms = params.get("on").and_then(Value::as_bool).unwrap_or(!app.ui.extras.dynamic_waveforms);
            return Some(Ok(json!({"dynamicAudioWaveforms": app.ui.extras.dynamic_waveforms})));
        }
        "help.revealLogFiles" => {
            let r = write_session_log(app).and_then(|p| {
                let s = p.to_string_lossy().to_string();
                open_path(app, ctx, &s, true).map(|_| json!({"path": s}))
            });
            return Some(r);
        }
        "help.systemCompatibilityReport" => {
            let report = system_report(app);
            app.ui.extras.dialog = Some(ClipDialogDraft { command: id.into(), params: json!({}), info: report.clone(), error: String::new() });
            return Some(Ok(json!({"dialog": "systemReport", "report": report})));
        }
        "edit.editOriginal" => {
            let r = app.session.execute(id, params.clone()).map_err(|e| e.to_string());
            return Some(r.and_then(|v| {
                for p in v["paths"].as_array().cloned().unwrap_or_default() {
                    open_path(app, ctx, p.as_str().unwrap_or_default(), false)?;
                }
                Ok(v)
            }));
        }
        "clip.generateAudioWaveform" => {
            let r = app.session.execute(id, params.clone()).map_err(|e| e.to_string());
            if let Ok(v) = &r {
                let mut peaks = app.tl.peaks.lock().unwrap_or_else(|e| e.into_inner());
                for i in v["items"].as_array().cloned().unwrap_or_default() {
                    peaks.remove(&filmcraft_engine::project::ItemId(i.as_u64().unwrap_or_default()));
                }
            }
            return Some(r);
        }
        // File ▸ Export ▸ EDL / OTIO / XML / ALE / Selection: ask where (the timeline formats used
        // to fail with "need `path`" from the menu)
        "file.exportSelectionProject" | "file.exportAle" | "file.exportEdl" | "file.exportOtio" | "file.exportFcp7Xml" | "file.exportFcpxml"
            if params.get("path").is_none() =>
        {
            if let Err(e) = enabled(app, id) {
                return Some(Err(e));
            }
            let seq = app
                .session
                .state
                .active_sequence
                .and_then(|s| app.session.project.item(s))
                .map_or_else(|| app.session.project.name.clone(), |i| i.name.clone());
            let (filter, ext, name) = match id {
                "file.exportAle" => ("Avid Log Exchange", "ale", format!("{}.ale", app.session.project.name)),
                "file.exportEdl" => ("Edit Decision List (CMX 3600)", "edl", format!("{seq}.edl")),
                "file.exportOtio" => ("OpenTimelineIO", "otio", format!("{seq}.otio")),
                "file.exportFcp7Xml" => ("Final Cut Pro XML", "xml", format!("{seq}.xml")),
                "file.exportFcpxml" => ("FCPXML", "fcpxml", format!("{seq}.fcpxml")),
                _ => ("FilmCraft Project", "fcproj", format!("{} Selection.fcproj", app.session.project.name)),
            };
            let Some(path) = app.hooks.pick_save_as.as_mut().and_then(|f| f(filter, &[ext], &name)) else {
                return Some(Ok(Value::Null));
            };
            let mut p = params.clone();
            if !p.is_object() {
                p = json!({});
            }
            p["path"] = json!(path);
            return Some(app.session.execute(id, p).map_err(|e| e.to_string()));
        }
        "file.mediaPropertiesFile" if params.get("path").is_none() => {
            let exts: Vec<&str> =
                filmcraft_media::VIDEO_EXTENSIONS.iter().chain(filmcraft_media::AUDIO_EXTENSIONS).chain(filmcraft_media::STILL_EXTENSIONS).copied().collect();
            let Some(path) = app.hooks.pick_open_file.as_mut().and_then(|f| f("Media", &exts)) else { return Some(Ok(Value::Null)) };
            let r = app.session.execute(id, json!({"path": path})).map_err(|e| e.to_string());
            if let Ok(v) = &r {
                app.ui.extras.dialog =
                    Some(ClipDialogDraft { command: "file.mediaProperties".into(), params: json!({}), info: json!([v]), error: String::new() });
            }
            return Some(r);
        }
        _ => {}
    }
    if !empty {
        return None;
    }
    let cmd = dialog_command(id)?;
    if let Err(e) = enabled(app, id) {
        app.ui.status = e.clone();
        return Some(Err(e));
    }
    let (params, info) = match defaults(app, cmd, id) {
        Ok(x) => x,
        Err(e) => return Some(Err(e)),
    };
    app.ui.extras.dialog = Some(ClipDialogDraft { command: cmd.into(), params, info, error: String::new() });
    Some(Ok(json!({"dialog": meta(cmd).map(|m| m.1)})))
}

/// Initial parameters (and display info) of a dialog.
fn defaults(app: &mut FilmcraftApp, cmd: &str, id: &str) -> Result<(Value, Value), String> {
    let s = &mut app.session;
    Ok(match cmd {
        "edit.find" => {
            let timeline = app.ui.focused == PanelKind::Timeline && s.active_sequence().is_some();
            let last = s.state.find.clone();
            let rows = match &last {
                Some(f) if f.scope == "project" => {
                    f.query.rows.iter().map(|r| json!({"column": r.column, "operator": r.op.name(), "text": r.text})).collect::<Vec<_>>()
                }
                _ => vec![json!({"column": "Name", "operator": "contains", "text": ""})],
            };
            let mut rows = rows;
            while rows.len() < 2 {
                rows.push(json!({"column": "Name", "operator": "contains", "text": ""}));
            }
            (json!({"scope": if timeline { "timeline" } else { "project" }, "rows": rows, "matchAll": true, "caseSensitive": false, "in": "all"}), json!({}))
        }
        "file.newSearchBin" => {
            let text = app.ui.project_search.clone();
            (json!({"name": "", "column": "All", "operator": "contains", "text": text}), Value::Null)
        }
        "project.settings" => {
            let tab = match id {
                "file.projectSettings.scratchDisks" => "scratchDisks",
                "project.ingestSettings" => "ingest",
                _ => "general",
            };
            let st = s.project.settings.clone();
            let general = s.execute("file.projectSettings.general", json!({})).map_err(|e| e.to_string())?;
            let scratch = filmcraft_engine::project_tools::scratch_paths(s);
            let ingest = serde_json::to_value(&st.ingest).unwrap_or_default();
            let sc = &st.scratch;
            (
                json!({
                    "tab": tab,
                    "renderer": general["renderer"], "videoDisplay": general["videoDisplay"], "audioDisplay": general["audioDisplay"],
                    "captureFormat": general["captureFormat"], "titleSafe": general["titleSafe"], "actionSafe": general["actionSafe"],
                    "captured": sc.captured, "videoPreviews": sc.video_previews, "audioPreviews": sc.audio_previews, "autoSave": sc.auto_save,
                    "ingest": ingest.clone(),
                }),
                json!({"scratch": scratch, "ingest": ingest, "project": s.project.name}),
            )
        }
        "file.mediaProperties" => {
            let v = s.execute("file.mediaProperties", json!({})).map_err(|e| e.to_string())?;
            (json!({}), v)
        }
        "clip.editOffline" => {
            let item = s.state.project_selection.first().copied().and_then(|i| s.project.item(i)).cloned();
            let mut p = json!({});
            if let Some(it) = item {
                p["item"] = json!(it.id.0);
                p["mediaName"] = json!(it.name);
                for (k, key) in filmcraft_engine::project_tools::OFFLINE_FIELDS {
                    p[k] = json!(it.metadata.get(key).cloned().unwrap_or_default());
                }
            }
            (p, Value::Null)
        }
        "clip.sourceSettings" => (json!({}), s.execute("clip.sourceSettings", json!({})).map_err(|e| e.to_string())?),
        "clip.updateMetadata" => {
            let n = s.state.project_selection.len().max(s.state.selection.len());
            (json!({}), json!({"count": n}))
        }
        "clip.automateToSequence" => (
            json!({"ordering": "sort", "placement": "sequentially", "method": "insert", "overlapFrames": 30, "stillFrames": 150, "videoTransition": true, "audioTransition": true, "ignoreAudio": false, "ignoreVideo": false}),
            json!({"sequence": s.active_sequence().map(|_| s.state.active_sequence.and_then(|q| s.project.item(q)).map(|i| i.name.clone()).unwrap_or_default())}),
        ),
        "clip.sceneEditDetection" => (json!({"applyCuts": true, "createSubclips": false, "generateMarkers": false, "sensitivity": 50.0}), Value::Null),
        "sequence.normalizeMixTrack" => (json!({"db": 0.0}), Value::Null),
        "sequence.removeSilence" => (json!({"thresholdDb": -40.0, "minSeconds": 0.5, "keepSeconds": 0.1}), Value::Null),
        "multicam.autoSwitch" => (json!({"minShotSeconds": 2.0, "marginDb": 6.0, "silenceDb": -45.0, "wideCamera": 0, "videoOnly": false}), Value::Null),
        "sequence.makeVertical" => (json!({"aspect": "9:16", "mode": "follow"}), Value::Null),
        "sequence.makeShort" => (json!({"aspect": "9:16", "mode": "follow", "removeSilence": true, "captions": true}), Value::Null),
        "sequence.autoEdit" => {
            // the Project panel selection is the footage when there is one
            let items: Vec<u64> =
                s.state.project_selection.iter().filter(|i| s.project.item(**i).is_some_and(|x| x.as_media().is_some())).map(|i| i.0).collect();
            let names: Vec<String> = items.iter().filter_map(|i| s.project.item(filmcraft_project::ItemId(*i)).map(|x| x.name.clone())).collect();
            let mut d = json!({"mediaText": "", "items": items, "style": "talk", "order": "captured", "removeSilence": true, "transcribe": true, "language": "auto",
                       "captions": true, "transitions": true, "look": true, "music": "", "duck": true, "narration": "", "vertical": "off", "cover": false, "coverTitle": "",
                       "zoomCuts": true, "chapters": false, "highlight": false, "highlightSeconds": 45.0, "karaoke": false, "speakerCaptions": true,
                       "retakes": true, "multicam": false, "reactions": false, "sfxFolder": "", "translate": false, "translateLanguages": "en"});
            // a second object: one json! literal of every field is past the macro recursion limit
            let more = json!({"hook": false, "hookSeconds": 5.0, "broll": "", "shorts": false, "shortsCount": 3.0, "thumbnails": false, "thumbnailsCount": 3.0,
                       "description": false, "export": false, "export_youtube": true, "export_shorts": true, "export_tiktok": false, "export_instagramReels": false,
                       "export_instagramFeed": false, "export_x": false, "endScreen": false, "endScreenOptions": null, "extra": {},
                       "preset": "", "presetApplied": "", "presetName": ""});
            if let (Some(d), Value::Object(more)) = (d.as_object_mut(), more) {
                d.extend(more);
            }
            (d, json!({"names": names}))
        }
        "sequence.makeCover" => (json!({"title": "", "candidates": 12.0}), Value::Null),
        "sequence.zoomJumpCuts" => (json!({"zoom": 110.0}), Value::Null),
        "sequence.autoChapters" => (json!({"minSeconds": 10.0, "replace": true}), Value::Null),
        "sequence.makeHighlight" => (json!({"seconds": 45.0, "aspect": "9:16", "captions": true}), Value::Null),
        "sequence.makeHighlights" => (json!({"count": 3.0, "seconds": 45.0, "aspect": "9:16", "captions": true}), Value::Null),
        "sequence.addHook" => (json!({"seconds": 5.0}), Value::Null),
        "sequence.addBroll" => (json!({"folder": "", "seconds": 3.0, "every": 15.0, "match": true}), Value::Null),
        "sequence.addReactions" => (json!({"sfx": true, "zoom": true, "emphasis": true, "zoomScale": 115.0, "sfxFolder": ""}), Value::Null),
        "sequence.makeThumbnails" => (json!({"count": 3.0, "title": "", "titleColor": "#ffe14d"}), Value::Null),
        "export.forPlatforms" => (
            json!({"youtube": true, "shorts": true, "tiktok": false, "instagramReels": false, "instagramFeed": false, "x": false, "dir": "", "name": "", "thumbnails": true}),
            Value::Null,
        ),
        "sequence.writeDescription" => {
            (json!({"path": "", "title": "", "chapters": true, "credits": true, "summary": true, "hashtags": true, "maxSummary": 5.0}), Value::Null)
        }
        "captions.styleBySpeaker" => (json!({"colors": true, "sides": true}), Value::Null),
        "captions.translate" => {
            // the engine Settings chose (LibreTranslate when none); the address and model stay empty = Settings'
            let engine = match s.prefs.media_analysis.translation_engine.as_str() {
                e @ ("libretranslate" | "ollama" | "openai") => e,
                _ => "libretranslate",
            };
            (json!({"language": "en", "engine": engine, "url": "", "model": "", "wrap": true, "maxChars": 42.0}), Value::Null)
        }
        "captions.exportAll" => (json!({"dir": "", "format": "srt"}), Value::Null),
        "clip.censor" => (json!({"style": "mosaic", "shape": "ellipse", "strength": 50.0, "track": "none"}), Value::Null),
        "sequence.simplify" => {
            let name = s.state.active_sequence.and_then(|q| s.project.item(q)).map(|i| format!("{} (Simplified)", i.name)).unwrap_or_default();
            (
                json!({"name": name, "removeDisabled": true, "removeEmptyTracks": true, "closeGaps": false, "moveClipsDown": false, "removeVideoEffects": false, "removeAudioEffects": false, "removeText": false, "keep": "both"}),
                Value::Null,
            )
        }
        "sequence.transcribe" => {
            let tracks: Vec<String> = s.active_sequence().map(|q| (1..=q.audio_tracks.len()).map(|i| format!("A{i}")).collect()).unwrap_or_default();
            (json!({"language": "auto", "track": "mix", "diarize": true}), json!({"tracks": tracks}))
        }
        "file.saveAsTemplate" => (json!({"name": s.project.name}), Value::Null),
        "markers.addFlashCue" | "markers.addChapter" => (json!({"name": "", "comment": ""}), Value::Null),
        "clip.nest" => {
            let n = s.project.sequences().filter(|it| it.name.starts_with("Nested Sequence")).count() + 1;
            (json!({"name": format!("Nested Sequence {n:02}")}), Value::Null)
        }
        "sequence.addTracks" => (json!({"video": 1, "audio": 0}), Value::Null),
        "sequence.settings" => {
            let name = s.state.active_sequence.and_then(|i| s.project.item(i)).map(|i| i.name.clone()).unwrap_or_default();
            let st = s.active_sequence().map(|q| q.settings.clone()).unwrap_or_default();
            (json!({"name": name, "width": st.width, "height": st.height, "fps": st.frame_rate.as_f64(), "sampleRate": st.sample_rate}), Value::Null)
        }
        "captions.newTrack" => (json!({"format": "Subtitle", "language": ""}), Value::Null),
        _ => (json!({}), Value::Null),
    })
}

fn check(ui: &mut egui::Ui, elems: &mut Elems, pre: &str, p: &mut Value, key: &str, label: &str) {
    let mut v = p.get(key).and_then(Value::as_bool).unwrap_or(false);
    let r = ui.checkbox(&mut v, crate::i18n::tr_ui(label));
    push(elems, format!("{pre}.{key}"), &r, label);
    if r.changed() {
        p[key] = json!(v);
    }
}

fn text(ui: &mut egui::Ui, elems: &mut Elems, pre: &str, p: &mut Value, key: &str, label: &str, width: f32) {
    ui.horizontal(|ui| {
        ui.label(crate::i18n::tr_ui(label));
        let mut v = p.get(key).and_then(Value::as_str).unwrap_or_default().to_string();
        let r = ui.add(egui::TextEdit::singleline(&mut v).desired_width(width));
        push(elems, format!("{pre}.{key}"), &r, label);
        if r.changed() {
            p[key] = json!(v);
        }
    });
}

fn number(ui: &mut egui::Ui, elems: &mut Elems, pre: &str, p: &mut Value, key: &str, label: &str, range: std::ops::RangeInclusive<f64>, suffix: &str) {
    ui.horizontal(|ui| {
        ui.label(crate::i18n::tr_ui(label));
        let mut v = p.get(key).and_then(Value::as_f64).unwrap_or(0.0);
        let r = ui.add(egui::DragValue::new(&mut v).range(range).suffix(suffix));
        push(elems, format!("{pre}.{key}"), &r, label);
        if r.changed() {
            p[key] = json!(v);
        }
    });
}

fn radios(ui: &mut egui::Ui, elems: &mut Elems, pre: &str, p: &mut Value, key: &str, label: &str, options: &[(&str, &str)]) {
    ui.horizontal_wrapped(|ui| {
        ui.label(crate::i18n::tr_ui(label));
        for (k, l) in options {
            let r = ui.radio(p[key].as_str() == Some(*k), crate::i18n::tr_ui(l));
            push(elems, format!("{pre}.{key}.{k}"), &r, *l);
            if r.clicked() {
                p[key] = json!(k);
            }
        }
    });
}

fn combo(ui: &mut egui::Ui, elems: &mut Elems, id: &str, label: &str, value: &mut Value, options: &[(String, String)]) {
    ui.horizontal(|ui| {
        if !label.is_empty() {
            ui.label(crate::i18n::tr_ui(label));
        }
        let cur = value.as_str().unwrap_or_default().to_string();
        let shown = options.iter().find(|o| o.0 == cur).map(|o| o.1.clone()).unwrap_or(cur.clone());
        let r = egui::ComboBox::from_id_salt(id).selected_text(crate::i18n::tr_ui(&shown)).show_ui(ui, |ui| {
            for (k, l) in options {
                if ui.selectable_label(cur == *k, crate::i18n::tr_ui(l)).clicked() {
                    *value = json!(k);
                }
            }
        });
        push(elems, id, &r.response, label);
    });
}

fn pairs(v: &[&str]) -> Vec<(String, String)> {
    v.iter().map(|x| (x.to_string(), x.to_string())).collect()
}

/// Draw the open dialog, if any.
pub fn show(app: &mut FilmcraftApp, ctx: &egui::Context) {
    let Some(mut d) = app.ui.extras.dialog.clone() else { return };
    let Some((title, pre, ok_text)) = meta(&d.command) else {
        app.ui.extras.dialog = None;
        return;
    };
    let mut elems: Elems = Vec::new();
    let mut action: Option<&'static str> = None;
    let mut browse: Option<String> = None;
    let info_only = matches!(d.command.as_str(), "file.mediaProperties" | "clip.sourceSettings" | "help.systemCompatibilityReport");
    // Auto Edit: the saved settings (name, parameters)
    let saved: Vec<(String, Value)> = if d.command == "sequence.autoEdit" {
        app.session.auto_edit_presets.user.iter().map(|x| (x.name.clone(), x.params.clone())).collect()
    } else {
        Vec::new()
    };
    egui::Window::new(crate::i18n::tr_ui(title))
        .id(egui::Id::new(("menu-dialog", title)))
        .collapsible(false)
        .resizable(false)
        .default_width(420.0)
        .anchor(Align2::CENTER_CENTER, [0.0, 0.0])
        .show(ctx, |ui| {
            let p = &mut d.params;
            match d.command.as_str() {
                "edit.find" => {
                    radios(ui, &mut elems, pre, p, "scope", "Find in:", &[("project", "Project"), ("timeline", "Timeline")]);
                    ui.separator();
                    if p["scope"] == "timeline" {
                        let mut t = p["rows"][0]["text"].as_str().unwrap_or_default().to_string();
                        ui.horizontal(|ui| {
                            ui.label(crate::i18n::t("Find:", "検索:"));
                            let r = ui.add(egui::TextEdit::singleline(&mut t).desired_width(240.0));
                            push(&mut elems, "find.row.0.text", &r, "Find");
                        });
                        p["rows"][0]["text"] = json!(t);
                        radios(ui, &mut elems, pre, p, "in", "Search:", &[("all", "Clip Names and Markers"), ("clips", "Clip Names"), ("markers", "Markers")]);
                    } else {
                        let cols = pairs(&COLUMNS);
                        let ops: Vec<(String, String)> = FindOp::ALL.iter().map(|o| (o.name().to_string(), o.label().to_string())).collect();
                        for n in 0..2 {
                            let mut row = p["rows"][n].clone();
                            ui.horizontal(|ui| {
                                combo(ui, &mut elems, &format!("find.row.{n}.column"), "", &mut row["column"], &cols);
                                combo(ui, &mut elems, &format!("find.row.{n}.operator"), "", &mut row["operator"], &ops);
                                let mut t = row["text"].as_str().unwrap_or_default().to_string();
                                let r = ui.add(egui::TextEdit::singleline(&mut t).desired_width(160.0));
                                push(&mut elems, format!("find.row.{n}.text"), &r, "Find What");
                                row["text"] = json!(t);
                            });
                            p["rows"][n] = row;
                        }
                        ui.horizontal(|ui| {
                            ui.label(crate::i18n::t("Match:", "一致:"));
                            for (v, l) in [(true, "All"), (false, "Any")] {
                                let r = ui.radio(p["matchAll"].as_bool() == Some(v), crate::i18n::tr_ui(l));
                                push(&mut elems, format!("find.match.{}", l.to_ascii_lowercase()), &r, l);
                                if r.clicked() {
                                    p["matchAll"] = json!(v);
                                }
                            }
                            check(ui, &mut elems, pre, p, "caseSensitive", "Case Sensitive");
                        });
                    }
                    if let Some(m) = d.info.get("result").and_then(Value::as_str) {
                        ui.label(RichText::new(m).weak());
                    }
                }
                "file.newSearchBin" => {
                    text(ui, &mut elems, pre, p, "name", "Name:", 220.0);
                    combo(ui, &mut elems, "searchBin.column", "Search:", &mut p["column"], &pairs(&COLUMNS));
                    let ops: Vec<(String, String)> = FindOp::ALL.iter().map(|o| (o.name().to_string(), o.label().to_string())).collect();
                    combo(ui, &mut elems, "searchBin.operator", "", &mut p["operator"], &ops);
                    text(ui, &mut elems, pre, p, "text", "Find:", 220.0);
                }
                "project.settings" => {
                    ui.label(crate::tf!("Project: {}", "プロジェクト: {}", d.info["project"].as_str().unwrap_or_default()));
                    ui.horizontal(|ui| {
                        for (k, l) in [("general", "General"), ("scratchDisks", "Scratch Disks"), ("ingest", "Ingest Settings")] {
                            let r = ui.selectable_label(p["tab"].as_str() == Some(k), crate::i18n::tr_ui(l));
                            push(&mut elems, format!("projectSettings.tab.{k}"), &r, l);
                            if r.clicked() {
                                p["tab"] = json!(k);
                            }
                        }
                    });
                    ui.separator();
                    match p["tab"].as_str().unwrap_or("general") {
                        "scratchDisks" => {
                            for (k, l) in [
                                ("captured", "Captured and Generated:"),
                                ("videoPreviews", "Video Previews:"),
                                ("audioPreviews", "Audio Previews:"),
                                ("autoSave", "Project Auto Save:"),
                            ] {
                                ui.label(RichText::new(crate::i18n::tr_ui(l)).strong());
                                ui.horizontal(|ui| {
                                    let mut v = p[k].as_str().unwrap_or_default().to_string();
                                    let r = ui.add(
                                        egui::TextEdit::singleline(&mut v)
                                            .hint_text(crate::i18n::t("Same as Project", "プロジェクトと同じ"))
                                            .desired_width(240.0),
                                    );
                                    push(&mut elems, format!("projectSettings.scratch.{k}"), &r, l);
                                    if r.changed() {
                                        p[k] = if v.is_empty() { Value::Null } else { json!(v) };
                                    }
                                    let r = ui.button(crate::i18n::t("Browse…", "参照…"));
                                    push(&mut elems, format!("projectSettings.scratch.{k}.browse"), &r, "Browse");
                                    if r.clicked() {
                                        browse = Some(k.to_string());
                                    }
                                    let r = ui.button(crate::i18n::t("Same as Project", "プロジェクトと同じ"));
                                    push(&mut elems, format!("projectSettings.scratch.{k}.same"), &r, "Same as Project");
                                    if r.clicked() {
                                        p[k] = Value::Null;
                                    }
                                });
                                let path = d.info["scratch"][k]["path"].as_str().unwrap_or_default();
                                ui.label(RichText::new(crate::tf!("Path: {path}", "パス: {path}")).weak().small());
                            }
                        }
                        "ingest" => {
                            let mut ing = p["ingest"].clone();
                            let mut on = ing["enabled"].as_bool().unwrap_or(false);
                            let r = ui.checkbox(&mut on, crate::i18n::t("Ingest", "インジェスト"));
                            push(&mut elems, "projectSettings.ingest.enabled", &r, "Ingest");
                            ing["enabled"] = json!(on);
                            let actions = vec![
                                ("copy".to_string(), "Copy".to_string()),
                                ("transcode".to_string(), "Transcode".to_string()),
                                ("createProxies".to_string(), "Create Proxies".to_string()),
                                ("copyAndCreateProxies".to_string(), "Copy and Create Proxies".to_string()),
                            ];
                            combo(ui, &mut elems, "projectSettings.ingest.action", "Action:", &mut ing["action"], &actions);
                            ui.horizontal(|ui| {
                                ui.label(crate::i18n::t("Destination:", "保存先:"));
                                let mut v = ing["destination"].as_str().unwrap_or_default().to_string();
                                let r = ui.add(
                                    egui::TextEdit::singleline(&mut v)
                                        .hint_text(crate::i18n::t("Next to the media", "メディアと同じ場所"))
                                        .desired_width(220.0),
                                );
                                push(&mut elems, "projectSettings.ingest.destination", &r, "Destination");
                                if r.changed() {
                                    ing["destination"] = if v.is_empty() { Value::Null } else { json!(v) };
                                }
                            });
                            p["ingest"] = ing;
                        }
                        _ => {
                            ui.label(RichText::new(crate::i18n::t("Video Rendering and Playback", "ビデオレンダリングおよび再生")).strong());
                            let rs = vec![
                                (filmcraft_engine::project_tools::RENDERER_GPU.to_string(), filmcraft_engine::project_tools::RENDERER_GPU.to_string()),
                                (
                                    filmcraft_engine::project_tools::RENDERER_SOFTWARE.to_string(),
                                    filmcraft_engine::project_tools::RENDERER_SOFTWARE.to_string(),
                                ),
                            ];
                            combo(ui, &mut elems, "projectSettings.renderer", "Renderer:", &mut p["renderer"], &rs);
                            ui.label(RichText::new(crate::i18n::t("Video", "ビデオ")).strong());
                            let vd: Vec<(String, String)> =
                                filmcraft_time::TimeDisplay::ALL.iter().map(|t| (t.label().to_string(), t.label().to_string())).collect();
                            combo(ui, &mut elems, "projectSettings.videoDisplay", "Display Format:", &mut p["videoDisplay"], &vd);
                            ui.label(RichText::new(crate::i18n::t("Audio", "オーディオ")).strong());
                            combo(
                                ui,
                                &mut elems,
                                "projectSettings.audioDisplay",
                                "Display Format:",
                                &mut p["audioDisplay"],
                                &pairs(&["Audio Samples", "Milliseconds"]),
                            );
                            ui.label(RichText::new(crate::i18n::t("Capture", "キャプチャ")).strong());
                            combo(ui, &mut elems, "projectSettings.captureFormat", "Capture Format:", &mut p["captureFormat"], &pairs(&["DV", "HDV"]));
                            ui.label(RichText::new(crate::i18n::t("Action and Title Safe Areas", "アクションおよびタイトルセーフエリア")).strong());
                            for (k, l) in [("titleSafe", "Title Safe Area"), ("actionSafe", "Action Safe Area")] {
                                ui.horizontal(|ui| {
                                    ui.label(crate::i18n::tr_ui(l));
                                    for (i, axis) in ["horizontal", "vertical"].iter().enumerate() {
                                        let mut v = p[k][i].as_f64().unwrap_or(0.0);
                                        let r = ui.add(egui::DragValue::new(&mut v).range(0.0..=50.0).suffix(" %"));
                                        push(&mut elems, format!("projectSettings.{k}.{axis}"), &r, format!("{l} {axis}"));
                                        p[k][i] = json!(v);
                                        ui.label(crate::i18n::tr_ui(axis));
                                    }
                                });
                            }
                        }
                    }
                }
                "file.mediaProperties" => {
                    let list = d.info.as_array().cloned().unwrap_or_default();
                    egui::ScrollArea::vertical().max_height(420.0).show(ui, |ui| {
                        for v in list {
                            ui.label(RichText::new(v["name"].as_str().unwrap_or_default()).strong());
                            let line = |ui: &mut egui::Ui, k: &str, val: String| {
                                if !val.is_empty() && val != "null" {
                                    ui.label(format!("{k}: {val}"));
                                }
                            };
                            let s = |x: &Value| x.as_str().map(str::to_string).unwrap_or_else(|| if x.is_null() { String::new() } else { x.to_string() });
                            line(ui, "File Path", s(&v["path"]));
                            line(ui, "Type", format!("{} ({})", s(&v["type"]), s(&v["container"])));
                            line(ui, "File Size", v["fileSize"].as_u64().map(|b| format!("{:.2} MB", b as f64 / 1e6)).unwrap_or_default());
                            line(ui, "Total Duration", s(&v["duration"]["timecode"]));
                            line(ui, "Average Data Rate", v["dataRateKbps"].as_f64().map(|k| format!("{k} kbit/s")).unwrap_or_default());
                            if v["video"].is_object() {
                                let x = &v["video"];
                                line(
                                    ui,
                                    "Video",
                                    format!(
                                        "{} · {} x {} ({}) · {} fps · {}",
                                        s(&x["codec"]),
                                        x["width"],
                                        x["height"],
                                        s(&x["pixelAspectRatio"]),
                                        s(&x["frameRateLabel"]),
                                        s(&x["pixelFormat"])
                                    ),
                                );
                                line(ui, "Colour", s(&x["color"]));
                            }
                            if v["audio"].is_object() {
                                let x = &v["audio"];
                                line(ui, "Audio", format!("{} · {} Hz · {} channel(s)", s(&x["codec"]), x["sampleRate"], x["channels"]));
                            }
                            ui.separator();
                        }
                    });
                }
                "clip.editOffline" => {
                    text(ui, &mut elems, pre, p, "mediaName", "Media Name:", 220.0);
                    text(ui, &mut elems, pre, p, "tapeName", "Tape Name:", 220.0);
                    text(ui, &mut elems, pre, p, "description", "Description:", 220.0);
                    text(ui, &mut elems, pre, p, "scene", "Scene:", 220.0);
                    text(ui, &mut elems, pre, p, "shot", "Shot/Take:", 220.0);
                    text(ui, &mut elems, pre, p, "logNote", "Log Note:", 220.0);
                }
                "clip.sourceSettings" => {
                    ui.label(crate::tf!("Codec: {}", "コーデック: {}", d.info["codec"].as_str().unwrap_or_default()));
                    ui.label(RichText::new(d.info["message"].as_str().unwrap_or_default()).weak());
                }
                "clip.updateMetadata" => {
                    ui.label(crate::tf!(
                        "Write the metadata of the selected clip(s) ({}) to XMP files next to their media?",
                        "選択したクリップ({})のメタデータを、メディアと同じ場所の XMP ファイルに書き込みますか?",
                        d.info["count"]
                    ));
                    ui.label(
                        RichText::new(crate::i18n::t(
                            "Existing XMP files written by other applications are left unchanged.",
                            "他のアプリケーションが書き込んだ既存の XMP ファイルは変更しません。",
                        ))
                        .weak(),
                    );
                }
                "clip.automateToSequence" => {
                    ui.label(crate::tf!("To {}", "{} へ", d.info["sequence"].as_str().unwrap_or_default()));
                    radios(ui, &mut elems, pre, p, "ordering", "Ordering:", &[("sort", "Sort Order"), ("selection", "Selection Order")]);
                    radios(
                        ui,
                        &mut elems,
                        pre,
                        p,
                        "placement",
                        "Placement:",
                        &[("sequentially", "Sequentially"), ("unnumberedMarkers", "At Unnumbered Markers")],
                    );
                    radios(ui, &mut elems, pre, p, "method", "Method:", &[("insert", "Insert Edit"), ("overwrite", "Overwrite Edit")]);
                    number(ui, &mut elems, pre, p, "overlapFrames", "Clip Overlap:", 0.0..=600.0, " frames");
                    number(ui, &mut elems, pre, p, "stillFrames", "Frames per Still:", 1.0..=100_000.0, " frames");
                    ui.label(RichText::new(crate::i18n::t("Transitions", "トランジション")).strong());
                    check(ui, &mut elems, pre, p, "audioTransition", "Apply Default Audio Transition");
                    check(ui, &mut elems, pre, p, "videoTransition", "Apply Default Video Transition");
                    ui.label(RichText::new(crate::i18n::t("Ignore Options", "無視オプション")).strong());
                    check(ui, &mut elems, pre, p, "ignoreAudio", "Ignore Audio");
                    check(ui, &mut elems, pre, p, "ignoreVideo", "Ignore Video");
                }
                "clip.sceneEditDetection" => {
                    check(ui, &mut elems, pre, p, "applyCuts", "Apply a cut at each detected cut point");
                    check(ui, &mut elems, pre, p, "createSubclips", "Create a subclip for each detected cut point");
                    check(ui, &mut elems, pre, p, "generateMarkers", "Generate clip markers at each detected cut point");
                    ui.horizontal(|ui| {
                        ui.label(crate::i18n::t("Sensitivity:", "感度:"));
                        let mut v = p["sensitivity"].as_f64().unwrap_or(50.0);
                        let r = ui.add(egui::Slider::new(&mut v, 0.0..=100.0));
                        push(&mut elems, "sceneDetect.sensitivity", &r, "Sensitivity");
                        p["sensitivity"] = json!(v);
                    });
                }
                "sequence.normalizeMixTrack" => number(ui, &mut elems, pre, p, "db", "Normalize Mix Track to:", -96.0..=24.0, " dB"),
                "sequence.removeSilence" => {
                    number(ui, &mut elems, pre, p, "thresholdDb", "Quieter than:", -96.0..=0.0, " dB");
                    number(ui, &mut elems, pre, p, "minSeconds", "Lasting at least:", 0.05..=600.0, " s");
                    number(ui, &mut elems, pre, p, "keepSeconds", "Keep around sound:", 0.0..=60.0, " s");
                    ui.label(RichText::new(crate::i18n::tr_ui("Silent stretches of the mix are removed on every unlocked track.")).weak());
                }
                "multicam.autoSwitch" => {
                    number(ui, &mut elems, pre, p, "minShotSeconds", "Shortest shot:", 0.0..=600.0, " s");
                    number(ui, &mut elems, pre, p, "marginDb", "Switch when louder by:", 0.0..=40.0, " dB");
                    number(ui, &mut elems, pre, p, "silenceDb", "Nobody talks below:", -96.0..=0.0, " dB");
                    number(ui, &mut elems, pre, p, "wideCamera", "Wide shot camera (0 = none):", 0.0..=16.0, "");
                    check(ui, &mut elems, pre, p, "videoOnly", "Switch the video only");
                    ui.label(
                        RichText::new(crate::i18n::tr_ui("Each camera's own microphone decides who is talking. The wide shot covers silence and crosstalk."))
                            .weak(),
                    );
                }
                "sequence.makeVertical" => {
                    radios(ui, &mut elems, pre, p, "aspect", "Aspect:", &[("9:16", "Vertical 9:16"), ("1:1", "Square 1:1"), ("4:5", "Vertical 4:5")]);
                    radios(
                        ui,
                        &mut elems,
                        pre,
                        p,
                        "mode",
                        "Framing:",
                        &[("follow", "Follow the subject"), ("fill", "Center crop"), ("blur", "Blurred background")],
                    );
                    ui.label(RichText::new(crate::i18n::tr_ui("A new sequence nests this one; the original is not changed.")).weak());
                }
                "sequence.makeShort" => {
                    radios(ui, &mut elems, pre, p, "aspect", "Aspect:", &[("9:16", "Vertical 9:16"), ("1:1", "Square 1:1"), ("4:5", "Vertical 4:5")]);
                    radios(
                        ui,
                        &mut elems,
                        pre,
                        p,
                        "mode",
                        "Framing:",
                        &[("follow", "Follow the subject"), ("fill", "Center crop"), ("blur", "Blurred background")],
                    );
                    check(ui, &mut elems, pre, p, "removeSilence", "Remove silences");
                    check(ui, &mut elems, pre, p, "captions", "Add captions from the transcript");
                    ui.label(
                        RichText::new(crate::i18n::tr_ui("A vertical version with the silences removed and captions; the original is not changed.")).weak(),
                    );
                }
                "sequence.autoEdit" => {
                    let mut options: Vec<(String, String)> = vec![(String::new(), "(none)".to_string())];
                    options.extend(saved.iter().map(|(n, _)| (n.clone(), n.clone())));
                    combo(ui, &mut elems, "autoEdit.preset", "Saved settings:", &mut p["preset"], &options);
                    // choosing one loads its values into the fields
                    let chosen = p["preset"].as_str().unwrap_or_default().to_string();
                    if chosen != p["presetApplied"].as_str().unwrap_or_default() {
                        if let Some((_, params)) = saved.iter().find(|(n, _)| *n == chosen) {
                            apply_auto_edit_fields(p, &auto_edit_fields(params));
                            p["presetName"] = json!(chosen);
                        }
                        p["presetApplied"] = json!(chosen);
                    }
                    ui.horizontal(|ui| {
                        text(ui, &mut elems, pre, p, "presetName", "Setting name:", 160.0);
                        let r = ui.button(crate::i18n::tr_ui("Save Settings…"));
                        push(&mut elems, "autoEdit.savePreset", &r, "Save Settings…");
                        if r.clicked() {
                            action = Some("savePreset");
                        }
                        let can_delete = p["preset"].as_str().is_some_and(|n| !n.is_empty());
                        let r = ui.add_enabled(can_delete, egui::Button::new(crate::i18n::tr_ui("Delete")));
                        push(&mut elems, "autoEdit.deletePreset", &r, "Delete");
                        if r.clicked() {
                            action = Some("deletePreset");
                        }
                    });
                    ui.separator();
                    // the many options scroll when the screen is short; the saved settings above and OK below stay in view
                    let room = (ctx.content_rect().height() - 230.0).max(240.0);
                    egui::ScrollArea::vertical().max_height(room).auto_shrink([true, true]).show(ui, |ui| {
                        ui.label(RichText::new(crate::i18n::tr_ui("Footage")).strong());
                        let names: Vec<&str> = d.info["names"].as_array().map(|a| a.iter().filter_map(Value::as_str).collect()).unwrap_or_default();
                        if !names.is_empty() {
                            ui.label(crate::tf!("Selected in the Project panel: {}", "プロジェクトパネルで選択中: {}", names.join(", ")));
                        }
                        ui.label(RichText::new(crate::i18n::tr_ui("Video files, one per line:")).weak());
                        let mut v = p["mediaText"].as_str().unwrap_or_default().to_string();
                        let r = ui.add(egui::TextEdit::multiline(&mut v).desired_rows(3).desired_width(400.0));
                        push(&mut elems, "autoEdit.mediaText", &r, "Video files");
                        if r.changed() {
                            p["mediaText"] = json!(v);
                        }
                        let r = ui.button(crate::i18n::tr_ui("Add Files…"));
                        push(&mut elems, "autoEdit.addFiles", &r, "Add Files…");
                        if r.clicked() {
                            browse = Some("mediaText".into());
                        }
                        radios(ui, &mut elems, pre, p, "order", "Order:", &[("captured", "Shooting time"), ("name", "File name"), ("given", "As listed")]);
                        check(ui, &mut elems, pre, p, "multicam", "The media are several cameras recorded at the same time");
                        ui.separator();
                        radios(
                            ui,
                            &mut elems,
                            pre,
                            p,
                            "style",
                            "Style:",
                            &[("talk", "Talk / Vlog"), ("game", "Gaming"), ("variety", "Variety"), ("cooking", "Cooking"), ("travel", "Travel"), ("unboxing", "Unboxing / Review")],
                        );
                        check(ui, &mut elems, pre, p, "removeSilence", "Cut pauses (jump cuts)");
                        check(ui, &mut elems, pre, p, "transcribe", "Transcribe the speech");
                        check(ui, &mut elems, pre, p, "retakes", "Cut retakes (a phrase said again; the last take stays)");
                        let langs = pairs(&["auto", "ja", "zh", "en", "ko", "es", "fr", "de"]);
                        combo(ui, &mut elems, "autoEdit.language", "Language:", &mut p["language"], &langs);
                        check(ui, &mut elems, pre, p, "captions", "Add captions");
                        if p["captions"] == true {
                            check(ui, &mut elems, pre, p, "karaoke", "Light up the spoken word (karaoke captions)");
                            check(ui, &mut elems, pre, p, "speakerCaptions", "A colour and side for each speaker");
                            check(ui, &mut elems, pre, p, "translate", "Translate the captions");
                            if p["translate"] == true {
                                text(ui, &mut elems, pre, p, "translateLanguages", "Languages (e.g. en, ko):", 160.0);
                            }
                        }
                        check(ui, &mut elems, pre, p, "reactions", "Reaction effects (sound effects, zoom, emphasized captions)");
                        ui.horizontal(|ui| {
                            text(ui, &mut elems, pre, p, "sfxFolder", "Sound effects (folder):", 220.0);
                            let r = ui.button(crate::i18n::tr_ui("Browse…"));
                            push(&mut elems, "autoEdit.sfxFolder.browse", &r, "Browse");
                            if r.clicked() {
                                browse = Some("sfxFolder".into());
                            }
                        });
                        check(ui, &mut elems, pre, p, "transitions", "Transitions between clips");
                        check(ui, &mut elems, pre, p, "look", "Colour look of the style");
                        check(ui, &mut elems, pre, p, "zoomCuts", "Push in on jump cuts (talk styles)");
                        check(ui, &mut elems, pre, p, "hook", "Opening hook (the best moment first)");
                        if p["hook"] == true {
                            number(ui, &mut elems, pre, p, "hookSeconds", "Hook length:", 2.0..=15.0, " s");
                        }
                        ui.horizontal(|ui| {
                            text(ui, &mut elems, pre, p, "broll", "B-roll (folder):", 220.0);
                            let r = ui.button(crate::i18n::tr_ui("Browse…"));
                            push(&mut elems, "autoEdit.broll.browse", &r, "Browse");
                            if r.clicked() {
                                browse = Some("broll".into());
                            }
                        });
                        check(ui, &mut elems, pre, p, "endScreen", "Add an end screen");
                        ui.separator();
                        ui.horizontal(|ui| {
                            text(ui, &mut elems, pre, p, "music", "Background music (file or folder):", 220.0);
                            let r = ui.button(crate::i18n::tr_ui("Browse…"));
                            push(&mut elems, "autoEdit.music.browse", &r, "Browse");
                            if r.clicked() {
                                browse = Some("music".into());
                            }
                        });
                        check(ui, &mut elems, pre, p, "duck", "Lower the music under the voice");
                        text(ui, &mut elems, pre, p, "narration", "Narration text (AI voice):", 260.0);
                        radios(ui, &mut elems, pre, p, "vertical", "Short video:", &[("off", "None"), ("9:16", "Vertical 9:16"), ("1:1", "Square 1:1"), ("4:5", "Vertical 4:5")]);
                        check(ui, &mut elems, pre, p, "chapters", "Add chapter markers (YouTube chapters)");
                        check(ui, &mut elems, pre, p, "highlight", "Make a highlight short");
                        if p["highlight"] == true {
                            number(ui, &mut elems, pre, p, "highlightSeconds", "Highlight length:", 15.0..=180.0, " s");
                        }
                        check(ui, &mut elems, pre, p, "shorts", "Make several shorts");
                        if p["shorts"] == true {
                            number(ui, &mut elems, pre, p, "shortsCount", "How many:", 1.0..=10.0, "");
                        }
                        check(ui, &mut elems, pre, p, "cover", "Make a cover image");
                        check(ui, &mut elems, pre, p, "thumbnails", "Thumbnail candidates");
                        if p["thumbnails"] == true {
                            number(ui, &mut elems, pre, p, "thumbnailsCount", "How many:", 1.0..=6.0, "");
                        }
                        if p["cover"] == true || p["thumbnails"] == true {
                            text(ui, &mut elems, pre, p, "coverTitle", "Cover title:", 260.0);
                        }
                        check(ui, &mut elems, pre, p, "description", "Write the video description text");
                        check(ui, &mut elems, pre, p, "export", "Export for each site");
                        if p["export"] == true {
                            target_checks(ui, &mut elems, pre, p, "export_");
                        }
                        ui.label(
                            RichText::new(crate::i18n::tr_ui(
                                "Makes a new sequence from your footage. Everything stays editable on the timeline; one undo removes it. Steps that cannot run (no speech model, no music) are skipped.",
                            ))
                            .weak(),
                        );
                    });
                }
                "sequence.zoomJumpCuts" => {
                    number(ui, &mut elems, pre, p, "zoom", "Push-in scale:", 101.0..=200.0, " %");
                    ui.label(RichText::new(crate::i18n::tr_ui("Every other piece of a run of jump cuts on V1 is pushed in, so the cuts read as a change of framing.")).weak());
                }
                "sequence.autoChapters" => {
                    number(ui, &mut elems, pre, p, "minSeconds", "Shortest chapter:", 1.0..=600.0, " s");
                    check(ui, &mut elems, pre, p, "replace", "Replace the chapter markers there are");
                    ui.label(RichText::new(crate::i18n::tr_ui("Chapter markers where the footage changes (and at pauses in one long take), titled from the transcript or the clip name.")).weak());
                }
                "sequence.makeHighlight" => {
                    number(ui, &mut elems, pre, p, "seconds", "Length:", 15.0..=180.0, " s");
                    radios(ui, &mut elems, pre, p, "aspect", "Shape:", &[("9:16", "Vertical 9:16"), ("1:1", "Square 1:1"), ("4:5", "Vertical 4:5"), ("none", "As the sequence")]);
                    check(ui, &mut elems, pre, p, "captions", "Add captions");
                    ui.label(RichText::new(crate::i18n::tr_ui("The liveliest part of the sequence (loud, talkative, moving) as a new sequence; the original is not changed.")).weak());
                }
                "sequence.makeHighlights" => {
                    number(ui, &mut elems, pre, p, "count", "How many:", 1.0..=10.0, "");
                    number(ui, &mut elems, pre, p, "seconds", "Length:", 15.0..=180.0, " s");
                    radios(ui, &mut elems, pre, p, "aspect", "Shape:", &[("9:16", "Vertical 9:16"), ("1:1", "Square 1:1"), ("4:5", "Vertical 4:5"), ("none", "As the sequence")]);
                    check(ui, &mut elems, pre, p, "captions", "Add captions");
                    ui.label(RichText::new(crate::i18n::tr_ui("The liveliest parts that do not overlap, each as a new sequence of its own; the original is not changed.")).weak());
                }
                "sequence.addHook" => {
                    number(ui, &mut elems, pre, p, "seconds", "Length:", 2.0..=15.0, " s");
                    ui.label(RichText::new(crate::i18n::tr_ui("A copy of the liveliest moment goes at the very start, as a teaser; everything else moves later.")).weak());
                }
                "sequence.addBroll" => {
                    ui.horizontal(|ui| {
                        text(ui, &mut elems, pre, p, "folder", "B-roll (folder):", 220.0);
                        let r = ui.button(crate::i18n::tr_ui("Browse…"));
                        push(&mut elems, "addBroll.folder.browse", &r, "Browse");
                        if r.clicked() {
                            browse = Some("folder".into());
                        }
                    });
                    number(ui, &mut elems, pre, p, "seconds", "Each clip:", 1.0..=20.0, " s");
                    number(ui, &mut elems, pre, p, "every", "About every:", 4.0..=120.0, " s");
                    check(ui, &mut elems, pre, p, "match", "Where the file name is said");
                    ui.label(RichText::new(crate::i18n::tr_ui("Cutaway clips go on a free video track above the talk, picture only; the Project panel selection is used when no folder is given.")).weak());
                }
                "sequence.addReactions" => {
                    check(ui, &mut elems, pre, p, "sfx", "Sound effect");
                    check(ui, &mut elems, pre, p, "zoom", "Punch-in zoom");
                    if p["zoom"] == true {
                        number(ui, &mut elems, pre, p, "zoomScale", "Zoom to:", 101.0..=200.0, " %");
                    }
                    check(ui, &mut elems, pre, p, "emphasis", "Emphasized caption");
                    ui.horizontal(|ui| {
                        text(ui, &mut elems, pre, p, "sfxFolder", "Sound effects (folder):", 220.0);
                        let r = ui.button(crate::i18n::tr_ui("Browse…"));
                        push(&mut elems, "addReactions.sfxFolder.browse", &r, "Browse");
                        if r.clicked() {
                            browse = Some("sfxFolder".into());
                        }
                    });
                    ui.label(RichText::new(crate::i18n::tr_ui("Where somebody shouts or laughs (loud bursts, exclamations in the transcript): a sound, a quick zoom and a bigger caption. Without a folder the sounds are made by the editor.")).weak());
                }
                "sequence.makeThumbnails" => {
                    number(ui, &mut elems, pre, p, "count", "How many:", 1.0..=6.0, "");
                    text(ui, &mut elems, pre, p, "title", "Title:", 260.0);
                    text(ui, &mut elems, pre, p, "titleColor", "Title colour:", 100.0);
                    ui.label(RichText::new(crate::i18n::tr_ui("The most striking frames that are not near each other, each as a PNG next to the project.")).weak());
                }
                "export.forPlatforms" => {
                    target_checks(ui, &mut elems, pre, p, "");
                    ui.horizontal(|ui| {
                        text(ui, &mut elems, pre, p, "dir", "Folder:", 240.0);
                        let r = ui.button(crate::i18n::tr_ui("Browse…"));
                        push(&mut elems, "exportForPlatforms.dir.browse", &r, "Browse");
                        if r.clicked() {
                            browse = Some("dir".into());
                        }
                    });
                    text(ui, &mut elems, pre, p, "name", "Name:", 240.0);
                    check(ui, &mut elems, pre, p, "thumbnails", "Also make thumbnail candidates (YouTube)");
                    ui.label(RichText::new(crate::i18n::tr_ui("One file per site, each in its own shape, size and loudness (-14 LUFS). The vertical version is made from this sequence once. Without a folder, files go next to the project.")).weak());
                }
                "sequence.writeDescription" => {
                    text(ui, &mut elems, pre, p, "title", "Title:", 260.0);
                    check(ui, &mut elems, pre, p, "summary", "Summary of what is said");
                    if p["summary"] == true {
                        number(ui, &mut elems, pre, p, "maxSummary", "Summary lines:", 1.0..=20.0, "");
                    }
                    check(ui, &mut elems, pre, p, "chapters", "Chapters (0:00 list)");
                    check(ui, &mut elems, pre, p, "credits", "Music credits");
                    check(ui, &mut elems, pre, p, "hashtags", "Hashtags");
                    text(ui, &mut elems, pre, p, "path", "Save to (file):", 260.0);
                    ui.label(RichText::new(crate::i18n::tr_ui("A text file for the description box. The summary picks sentences from the transcript; nothing is generated. Without a path it is saved next to the project.")).weak());
                }
                "captions.styleBySpeaker" => {
                    check(ui, &mut elems, pre, p, "colors", "A colour for each speaker");
                    check(ui, &mut elems, pre, p, "sides", "First speaker left, second right");
                    ui.label(RichText::new(crate::i18n::tr_ui("For every caption track of the sequence; the speakers come from the transcript.")).weak());
                }
                "captions.translate" => {
                    let langs: Vec<(String, String)> = filmcraft_engine::translate::DIALOG_LANGUAGES
                        .iter()
                        .map(|c| (c.to_string(), filmcraft_engine::translate::lang(c).map(|l| l.name).unwrap_or_else(|| c.to_string())))
                        .collect();
                    combo(ui, &mut elems, "translateCaptions.language", "Translate into:", &mut p["language"], &langs);
                    let engines = vec![
                        ("libretranslate".to_string(), "LibreTranslate".to_string()),
                        ("ollama".to_string(), "Ollama".to_string()),
                        ("openai".to_string(), "OpenAI-compatible server".to_string()),
                        ("speech".to_string(), "Speech model (English only)".to_string()),
                    ];
                    combo(ui, &mut elems, "translateCaptions.engine", "Engine:", &mut p["engine"], &engines);
                    if p["engine"] != "speech" {
                        text(ui, &mut elems, pre, p, "url", "Server address:", 260.0);
                        if p["engine"] != "libretranslate" {
                            text(ui, &mut elems, pre, p, "model", "Model:", 200.0);
                        }
                    }
                    check(ui, &mut elems, pre, p, "wrap", "Break the lines for the language");
                    if p["wrap"] == true {
                        number(ui, &mut elems, pre, p, "maxChars", "Characters per line:", 4.0..=200.0, "");
                    }
                    ui.label(
                        RichText::new(crate::i18n::tr_ui(
                            "The first caption track is translated into a new caption track with the same timings and style. Leave the address empty to use Settings ▸ Media Analysis.",
                        ))
                        .weak(),
                    );
                }
                "captions.exportAll" => {
                    ui.horizontal(|ui| {
                        text(ui, &mut elems, pre, p, "dir", "Folder:", 260.0);
                        let r = ui.button(crate::i18n::tr_ui("Browse…"));
                        push(&mut elems, "exportAllCaptions.dir.browse", &r, "Browse");
                        if r.clicked() {
                            browse = Some("dir".into());
                        }
                    });
                    radios(ui, &mut elems, pre, p, "format", "Format:", &[("srt", "SubRip (.srt)"), ("vtt", "WebVTT (.vtt)")]);
                    ui.label(RichText::new(crate::i18n::tr_ui("One file per caption track, named after the sequence and the track's language, for uploading subtitles in several languages.")).weak());
                }
                "sequence.makeCover" => {
                    text(ui, &mut elems, pre, p, "title", "Title:", 260.0);
                    number(ui, &mut elems, pre, p, "candidates", "Frames to compare:", 1.0..=48.0, "");
                    ui.label(RichText::new(crate::i18n::tr_ui("The most striking frame of the sequence is exported as a PNG next to the project.")).weak());
                }
                "clip.censor" => {
                    radios(ui, &mut elems, pre, p, "style", "Style:", &[("mosaic", "Mosaic"), ("blur", "Blur")]);
                    radios(ui, &mut elems, pre, p, "shape", "Shape:", &[("ellipse", "Ellipse"), ("rectangle", "Rectangle")]);
                    ui.horizontal(|ui| {
                        ui.label(crate::i18n::tr_ui("Strength:"));
                        let mut v = p["strength"].as_f64().unwrap_or(50.0);
                        let r = ui.add(egui::Slider::new(&mut v, 1.0..=100.0));
                        push(&mut elems, "censor.strength", &r, "Strength");
                        p["strength"] = json!(v);
                    });
                    radios(
                        ui,
                        &mut elems,
                        pre,
                        p,
                        "track",
                        "Track:",
                        &[("none", "Do not track"), ("forward", "Forward"), ("backward", "Backward"), ("both", "Both directions")],
                    );
                    ui.label(RichText::new(crate::i18n::tr_ui("The area appears in the middle of the picture; drag it on the Program monitor.")).weak());
                }
                "sequence.simplify" => {
                    text(ui, &mut elems, pre, p, "name", "Sequence Name:", 240.0);
                    ui.label(RichText::new(crate::i18n::t("Remove", "削除")).strong());
                    check(ui, &mut elems, pre, p, "removeDisabled", "Disabled clips");
                    check(ui, &mut elems, pre, p, "removeEmptyTracks", "Empty tracks");
                    check(ui, &mut elems, pre, p, "closeGaps", "Gaps");
                    check(ui, &mut elems, pre, p, "removeVideoEffects", "Video effects");
                    check(ui, &mut elems, pre, p, "removeAudioEffects", "Audio effects");
                    check(ui, &mut elems, pre, p, "removeText", "Text (graphics and captions)");
                    ui.label(RichText::new(crate::i18n::t("Clips", "クリップ")).strong());
                    check(ui, &mut elems, pre, p, "moveClipsDown", "Move clips to the lowest track possible");
                    radios(ui, &mut elems, pre, p, "keep", "Keep:", &[("both", "Video and Audio"), ("video", "Video Only"), ("audio", "Audio Only")]);
                }
                "sequence.transcribe" => {
                    let langs = pairs(&["auto", "en", "es", "fr", "de", "it", "pt", "ja", "ko", "zh", "nl", "ru"]);
                    combo(ui, &mut elems, "transcribe.language", "Language:", &mut p["language"], &langs);
                    let mut tracks: Vec<(String, String)> = vec![("mix".into(), "Mix".into())];
                    tracks.extend(
                        d.info["tracks"]
                            .as_array()
                            .cloned()
                            .unwrap_or_default()
                            .iter()
                            .filter_map(|t| t.as_str())
                            .map(|t| (t.to_string(), crate::tf!("Audio on track {t}", "トラック {t} のオーディオ"))),
                    );
                    combo(ui, &mut elems, "transcribe.track", "Audio analysis:", &mut p["track"], &tracks);
                    check(ui, &mut elems, pre, p, "diarize", "Recognize when different speakers are talking");
                }
                "file.saveAsTemplate" => text(ui, &mut elems, pre, p, "name", "Template Name:", 240.0),
                "markers.addFlashCue" | "markers.addChapter" => {
                    text(ui, &mut elems, pre, p, "name", "Name:", 220.0);
                    text(ui, &mut elems, pre, p, "comment", "Comments:", 220.0);
                }
                "clip.nest" => text(ui, &mut elems, pre, p, "name", "Name:", 240.0),
                "sequence.addTracks" => {
                    number(ui, &mut elems, pre, p, "video", "Video Tracks:", 0.0..=99.0, "");
                    number(ui, &mut elems, pre, p, "audio", "Audio Tracks:", 0.0..=99.0, "");
                }
                "sequence.settings" => {
                    text(ui, &mut elems, pre, p, "name", "Sequence Name:", 220.0);
                    number(ui, &mut elems, pre, p, "width", "Width:", 16.0..=16384.0, " px");
                    number(ui, &mut elems, pre, p, "height", "Height:", 16.0..=16384.0, " px");
                    number(ui, &mut elems, pre, p, "fps", "Frame Rate:", 1.0..=240.0, " fps");
                    number(ui, &mut elems, pre, p, "sampleRate", "Sample Rate:", 8000.0..=192_000.0, " Hz");
                }
                "captions.newTrack" => {
                    let formats: Vec<(String, String)> =
                        ["Subtitle", "CEA-608", "CEA-708", "Teletext"].iter().map(|f| (f.to_string(), f.to_string())).collect();
                    combo(ui, &mut elems, "captionTrack.format", "Format:", &mut p["format"], &formats);
                    text(ui, &mut elems, pre, p, "language", "Language:", 120.0);
                }
                "help.systemCompatibilityReport" => {
                    let r = &d.info;
                    ui.label(RichText::new(r["app"].as_str().unwrap_or_default()).strong());
                    for c in r["checks"].as_array().cloned().unwrap_or_default() {
                        let ok = c["ok"].as_bool().unwrap_or(false);
                        ui.label(format!(
                            "{} {}: {}",
                            if ok { "✔" } else { "⚠" },
                            c["name"].as_str().unwrap_or_default(),
                            c["detail"].as_str().unwrap_or_default()
                        ));
                    }
                    ui.separator();
                    let list = |ui: &mut egui::Ui, k: &str, v: &Value| {
                        let items: Vec<String> = v
                            .as_array()
                            .cloned()
                            .unwrap_or_default()
                            .iter()
                            .map(|x| {
                                x.as_str().map(str::to_string).unwrap_or_else(|| {
                                    format!("{}{}", x["format"].as_str().unwrap_or_default(), if x["available"] == false { " (unavailable)" } else { "" })
                                })
                            })
                            .collect();
                        ui.label(format!("{k}: {}", items.join(", ")));
                    };
                    list(ui, "Decoders", &r["decoders"]);
                    list(ui, "Containers", &r["containers"]);
                    list(ui, "Export formats", &r["exportFormats"]);
                }
                _ => {}
            }
            if !d.error.is_empty() {
                ui.colored_label(egui::Color32::from_rgb(0xe0, 0x60, 0x60), &d.error);
            }
            ui.add_space(6.0);
            ui.horizontal(|ui| {
                if !info_only {
                    let r = ui.button(if d.command == "edit.find" { crate::i18n::t("Done", "完了") } else { crate::i18n::t("Cancel", "キャンセル") });
                    push(&mut elems, format!("{pre}.cancel"), &r, "Cancel");
                    if r.clicked() {
                        action = Some("cancel");
                    }
                }
                let r = ui.button(crate::i18n::tr_ui(ok_text));
                push(&mut elems, format!("{pre}.ok"), &r, ok_text);
                if r.clicked() {
                    action = Some(if info_only { "cancel" } else { "ok" });
                }
            });
        });
    for (id, r, l) in elems {
        app.auto.add(&id, r, &l);
    }
    if d.command == "sequence.autoEdit" && browse.as_deref() == Some("mediaText") {
        // Add Files…: video files appended to the list
        let files = app.hooks.pick_files.as_mut().map(|f| f(&["mp4", "mov", "m4v", "mkv", "webm", "avi", "mts", "mxf"])).unwrap_or_default();
        if !files.is_empty() {
            let mut t = d.params["mediaText"].as_str().unwrap_or_default().trim_end().to_string();
            for f in files {
                if !t.is_empty() {
                    t.push('\n');
                }
                t.push_str(&f);
            }
            d.params["mediaText"] = json!(t);
        }
    } else if let Some(k) = browse
        && let Some(dir) = app.hooks.pick_folder.as_mut().and_then(|f| f())
    {
        d.params[k.as_str()] = json!(dir);
    }
    if ctx.input(|i| i.key_pressed(egui::Key::Escape)) {
        action = Some("cancel");
    }
    match action {
        Some("cancel") => {
            app.ui.extras.dialog = None;
            return;
        }
        Some("savePreset") => {
            let name = d.params["presetName"].as_str().unwrap_or_default().trim().to_string();
            if name.is_empty() {
                d.error = crate::i18n::t("Enter a name for the settings.", "設定の名前を入力してください。").to_string();
            } else {
                let q = auto_edit_params(&d.params);
                match app.session.execute("autoEdit.presets.save", json!({"name": name, "params": q})) {
                    Ok(_) => {
                        d.error.clear();
                        d.params["preset"] = json!(name);
                        d.params["presetApplied"] = json!(name);
                        app.ui.status = crate::tf!("Saved the settings {}", "設定「{}」を保存しました", name);
                    }
                    Err(e) => d.error = e.to_string(),
                }
            }
        }
        Some("deletePreset") => {
            let name = d.params["preset"].as_str().unwrap_or_default().to_string();
            match app.session.execute("autoEdit.presets.delete", json!({"name": name})) {
                Ok(_) => {
                    d.error.clear();
                    d.params["preset"] = json!("");
                    d.params["presetApplied"] = json!("");
                    app.ui.status = crate::tf!("Deleted the settings {}", "設定「{}」を削除しました", name);
                }
                Err(e) => d.error = e.to_string(),
            }
        }
        Some("ok") => match run(app, &d) {
            Ok(Some(info)) => d.info["result"] = json!(info),
            Ok(None) => {
                app.ui.extras.dialog = None;
                return;
            }
            Err(e) => d.error = e,
        },
        _ => {}
    }
    app.ui.extras.dialog = Some(d);
}

/// Run the dialog's command(s). `Ok(Some(text))` keeps the dialog open with a message (Find).
fn run(app: &mut FilmcraftApp, d: &ClipDialogDraft) -> Result<Option<String>, String> {
    let s = &mut app.session;
    let p = &d.params;
    match d.command.as_str() {
        "edit.find" => {
            let mut q = p.clone();
            if q["scope"] == "timeline" {
                q["rows"] = json!([p["rows"][0]]);
            }
            let r = s.execute("edit.find", q).map_err(|e| e.to_string())?;
            Ok(Some(crate::tf!("Match {} of {}", "{} / {} 件目", r["index"].as_u64().unwrap_or(0) + 1, r["matches"].as_u64().unwrap_or(0))))
        }
        "project.settings" => {
            s.execute(
                "file.projectSettings.general",
                json!({"renderer": p["renderer"], "videoDisplay": p["videoDisplay"], "audioDisplay": if p["audioDisplay"] == "Milliseconds" { "milliseconds" } else { "samples" },
                    "captureFormat": p["captureFormat"], "titleSafe": p["titleSafe"], "actionSafe": p["actionSafe"]}),
            )
            .map_err(|e| e.to_string())?;
            s.execute(
                "file.projectSettings.scratchDisks",
                json!({"captured": p["captured"], "videoPreviews": p["videoPreviews"], "audioPreviews": p["audioPreviews"], "autoSave": p["autoSave"]}),
            )
            .map_err(|e| e.to_string())?;
            if p["ingest"] != d.info["ingest"] {
                s.execute("project.ingestSettings", p["ingest"].clone()).map_err(|e| e.to_string())?;
            }
            Ok(None)
        }
        "file.saveAsTemplate" => {
            let r = s.execute("file.saveAsTemplate", p.clone()).map_err(|e| e.to_string())?;
            app.ui.status = crate::tf!("Saved template {}", "テンプレート {} を保存しました", r["path"].as_str().unwrap_or_default());
            Ok(None)
        }
        "sequence.autoEdit" => {
            let q = auto_edit_params(p);
            let r = s.execute("sequence.autoEdit", q).map_err(|e| e.to_string())?;
            let skipped: Vec<&str> = r["skipped"].as_array().map(|a| a.iter().filter_map(Value::as_str).collect()).unwrap_or_default();
            app.ui.status = if skipped.is_empty() {
                crate::tf!("Auto Edit: {} ({:.1} s)", "自動編集: {}（{:.1} 秒）", r["name"].as_str().unwrap_or_default(), r["seconds"].as_f64().unwrap_or(0.0))
            } else {
                crate::tf!("Auto Edit done; skipped: {}", "自動編集が完了しました。スキップ: {}", skipped.join(" / "))
            };
            Ok(None)
        }
        "sequence.autoChapters" => {
            let r = s.execute("sequence.autoChapters", p.clone()).map_err(|e| e.to_string())?;
            app.ui.status = crate::tf!("Added {} chapter markers", "チャプターマーカーを {} 個追加しました", r["added"].as_u64().unwrap_or(0));
            Ok(None)
        }
        "sequence.makeHighlight" => {
            let r = s.execute("sequence.makeHighlight", p.clone()).map_err(|e| e.to_string())?;
            app.ui.status = crate::tf!(
                "Highlight: {:.0}–{:.0} s",
                "見どころ: {:.0}〜{:.0} 秒",
                r["startSeconds"].as_f64().unwrap_or(0.0),
                r["startSeconds"].as_f64().unwrap_or(0.0) + r["seconds"].as_f64().unwrap_or(0.0)
            );
            Ok(None)
        }
        "sequence.makeHighlights" => {
            let q = json!({"count": p["count"].as_f64().unwrap_or(3.0).round().clamp(1.0, 10.0), "seconds": p["seconds"].as_f64().unwrap_or(45.0).clamp(15.0, 180.0),
                           "aspect": p["aspect"].clone(), "captions": p["captions"].clone()});
            let r = s.execute("sequence.makeHighlights", q).map_err(|e| e.to_string())?;
            app.ui.status = crate::tf!("Made {} shorts", "ショートを {} 本作りました", r["count"].as_u64().unwrap_or(0));
            Ok(None)
        }
        "sequence.addHook" => {
            let r = s.execute("sequence.addHook", json!({"seconds": p["seconds"].as_f64().unwrap_or(5.0).clamp(2.0, 15.0)})).map_err(|e| e.to_string())?;
            app.ui.status = crate::tf!(
                "Hook: {:.1} s from {:.0} s",
                "冒頭フック: {:.0} 秒からの {:.1} 秒",
                r["seconds"].as_f64().unwrap_or(0.0),
                r["fromSeconds"].as_f64().unwrap_or(0.0)
            );
            Ok(None)
        }
        "sequence.addBroll" => {
            let r = s.execute("sequence.addBroll", broll_params(p, &s.state.project_selection)).map_err(|e| e.to_string())?;
            app.ui.status = crate::tf!("Placed {} B-roll clips", "B ロールを {} 本置きました", r["placed"].as_u64().unwrap_or(0));
            Ok(None)
        }
        "sequence.addReactions" => {
            let mut q = json!({"sfx": p["sfx"] != false, "zoom": p["zoom"] != false, "emphasis": p["emphasis"] != false,
                               "zoomScale": p["zoomScale"].as_f64().unwrap_or(115.0).clamp(101.0, 200.0)});
            if let Some(f) = p["sfxFolder"].as_str().map(|f| f.trim().trim_matches('"')).filter(|f| !f.is_empty()) {
                q["sfxFolder"] = json!(f);
            }
            let r = s.execute("sequence.addReactions", q).map_err(|e| e.to_string())?;
            app.ui.status =
                crate::tf!("Added reaction effects at {} moments", "{} か所にリアクション演出を追加しました", r["moments"].as_array().map_or(0, Vec::len));
            Ok(None)
        }
        "sequence.makeThumbnails" => {
            let mut q = json!({"count": p["count"].as_f64().unwrap_or(3.0).round().clamp(1.0, 6.0)});
            if let Some(t) = p["title"].as_str().filter(|t| !t.trim().is_empty()) {
                q["title"] = json!(t);
            }
            if let Some(c) = p["titleColor"].as_str().map(str::trim).filter(|c| !c.is_empty()) {
                q["titleColor"] = json!(c);
            }
            let r = s.execute("sequence.makeThumbnails", q).map_err(|e| e.to_string())?;
            app.ui.status = crate::tf!("Exported {} thumbnail candidates", "サムネイル候補を {} 枚書き出しました", r["count"].as_u64().unwrap_or(0));
            Ok(None)
        }
        "captions.translate" => {
            let mut q = json!({"language": p["language"], "engine": p["engine"], "wrap": p["wrap"] == true});
            if p["wrap"] == true {
                q["maxChars"] = json!(p["maxChars"].as_f64().unwrap_or(42.0).round().clamp(4.0, 200.0));
            }
            if p["engine"] != "speech" {
                for k in ["url", "model"] {
                    if let Some(v) = p[k].as_str().map(str::trim).filter(|v| !v.is_empty()) {
                        q[k] = json!(v);
                    }
                }
            }
            let r = s.execute("captions.translate", q).map_err(|e| e.to_string())?;
            app.ui.status = crate::tf!("Translated captions into {}", "字幕を {} に翻訳しました", r["name"].as_str().unwrap_or_default());
            Ok(None)
        }
        "captions.exportAll" => {
            let dir = p["dir"]
                .as_str()
                .map(|d| d.trim().trim_matches('"'))
                .filter(|d| !d.is_empty())
                .ok_or_else(|| crate::i18n::t("Choose a folder", "フォルダーを選んでください").to_string())?;
            let r = s.execute("captions.exportAll", json!({"dir": dir, "format": p["format"]})).map_err(|e| e.to_string())?;
            app.ui.status = crate::tf!("Exported {} caption files", "字幕ファイルを {} 個書き出しました", r["files"].as_array().map_or(0, Vec::len));
            Ok(None)
        }
        "export.forPlatforms" => {
            let targets = export_targets(p, "");
            if targets.is_empty() {
                return Err(crate::i18n::t("Tick at least one site.", "書き出すサイトを 1 つ以上選んでください。").into());
            }
            let mut q = json!({"targets": targets, "thumbnails": p["thumbnails"] == true});
            for k in ["dir", "name"] {
                if let Some(v) = p[k].as_str().map(|v| v.trim().trim_matches('"')).filter(|v| !v.is_empty()) {
                    q[k] = json!(v);
                }
            }
            let r = s.execute("export.forPlatforms", q).map_err(|e| e.to_string())?;
            app.ui.status = crate::tf!(
                "Exporting {} files (see Progress)",
                "{} 本を書き出しています(「進行状況」を参照)",
                r["files"].as_array().map(Vec::len).unwrap_or(0)
            );
            Ok(None)
        }
        "sequence.writeDescription" => {
            let mut q = json!({"chapters": p["chapters"] != false, "credits": p["credits"] != false, "summary": p["summary"] != false, "hashtags": p["hashtags"] != false,
                               "maxSummary": p["maxSummary"].as_f64().unwrap_or(5.0).round().clamp(1.0, 20.0)});
            for k in ["path", "title"] {
                if let Some(v) = p[k].as_str().map(|v| v.trim().trim_matches('"')).filter(|v| !v.is_empty()) {
                    q[k] = json!(v);
                }
            }
            let r = s.execute("sequence.writeDescription", q).map_err(|e| e.to_string())?;
            app.ui.status = crate::tf!("Description written: {}", "説明文を書き出しました: {}", r["path"].as_str().unwrap_or_default());
            Ok(None)
        }
        "sequence.makeCover" => {
            let mut q = json!({"candidates": p["candidates"].as_f64().unwrap_or(12.0).round().clamp(1.0, 48.0) as u64});
            if let Some(t) = p["title"].as_str().filter(|t| !t.trim().is_empty()) {
                q["title"] = json!(t);
            }
            let r = s.execute("sequence.makeCover", q).map_err(|e| e.to_string())?;
            app.ui.status = crate::tf!("Cover image: {}", "カバー画像: {}", r["path"].as_str().unwrap_or_default());
            Ok(None)
        }
        "clip.sceneEditDetection" => {
            s.execute(&d.command, p.clone()).map_err(|e| e.to_string())?;
            app.ui.status = crate::i18n::t(
                "Scene Edit Detection: analysing in the background (see Progress)",
                "シーン編集の検出: バックグラウンドで分析中です(「進行状況」を参照)",
            )
            .into();
            Ok(None)
        }
        cmd => {
            let mut q = p.clone();
            if matches!(cmd, "markers.addFlashCue" | "markers.addChapter" | "captions.newTrack") && q["name"].as_str().is_some_and(str::is_empty) {
                q.as_object_mut().map(|m| m.remove("name"));
            }
            if cmd == "captions.newTrack" && q["language"].as_str().is_some_and(str::is_empty) {
                q.as_object_mut().map(|m| m.remove("language"));
            }
            if cmd == "markers.addFlashCue" && q["name"].as_str().is_some_and(str::is_empty) {
                q.as_object_mut().map(|m| m.remove("name"));
            }
            if cmd == "sequence.transcribe" && q["language"] == "auto" {
                q.as_object_mut().map(|m| m.remove("language"));
            }
            s.execute(cmd, q).map_err(|e| e.to_string())?;
            Ok(None)
        }
    }
}

/// Search bins in the Project panel's list view: one row per search bin (`project.searchBin.<id>`),
/// expanded to its live matches. Right-click: Delete.
pub fn search_bin_rows(
    app: &mut FilmcraftApp,
    ui: &mut egui::Ui,
    row: &mut usize,
    actions: &mut Vec<(String, Value)>,
    draw_items: &mut dyn FnMut(&mut FilmcraftApp, &mut egui::Ui, &filmcraft_project::Bin, &mut usize, &mut Vec<(String, Value)>),
) {
    let t = app.tokens;
    for sb in app.session.project.search_bins.clone() {
        let open = app.ui.expanded_bins.contains(&sb.id.0);
        let (r, resp) = ui.allocate_exact_size(egui::vec2(ui.available_width(), 22.0), egui::Sense::click());
        if *row % 2 == 1 {
            ui.painter().rect_filled(r, 0.0, t.row_alt);
        }
        *row += 1;
        let x = r.min.x + 6.0;
        crate::icons::paint(
            ui.painter(),
            egui::Rect::from_center_size(egui::pos2(x + 5.0, r.center().y), egui::vec2(10.0, 10.0)),
            if open { crate::icons::Icon::ChevronDown } else { crate::icons::Icon::ChevronRight },
            t.text_dim,
        );
        crate::icons::paint(
            ui.painter(),
            egui::Rect::from_center_size(egui::pos2(x + 20.0, r.center().y), egui::vec2(13.0, 13.0)),
            crate::icons::Icon::Search,
            t.icon,
        );
        let matches = sb.query.find(&app.session.project);
        ui.painter().text(
            egui::pos2(x + 32.0, r.center().y),
            Align2::LEFT_CENTER,
            format!("{} ({})", sb.name, matches.len()),
            crate::theme::Tokens::ui(12.0),
            t.text,
        );
        app.auto.add(&format!("project.searchBin.{}", sb.id.0), r.intersect(ui.clip_rect()), &sb.name);
        if resp.clicked() {
            if open {
                app.ui.expanded_bins.retain(|b| *b != sb.id.0);
            } else {
                app.ui.expanded_bins.push(sb.id.0);
            }
        }
        resp.context_menu(|ui| {
            if ui.button(crate::i18n::t("Delete Search Bin", "検索ビンを削除")).clicked() {
                actions.push(("project.deleteSearchBin".into(), json!({"bin": sb.id.0})));
                ui.close();
            }
        });
        if open {
            let bin =
                filmcraft_project::Bin { id: sb.id, name: sb.name.clone(), children: matches.into_iter().map(filmcraft_project::BinEntry::Item).collect() };
            draw_items(app, ui, &bin, row, actions);
        }
    }
}

/// The Auto Edit dialog's fields as `sequence.autoEdit` parameters: the file list (one path per
/// line) becomes `media`, empty texts are left out, "None" short video is `false`.
pub fn auto_edit_params(p: &Value) -> Value {
    let mut q = json!({});
    let media: Vec<String> =
        p["mediaText"].as_str().unwrap_or_default().lines().map(|l| l.trim().trim_matches('"').to_string()).filter(|l| !l.is_empty()).collect();
    if !media.is_empty() {
        q["media"] = json!(media);
    }
    if p["items"].as_array().is_some_and(|a| !a.is_empty()) {
        q["items"] = p["items"].clone();
    }
    for k in ["style", "order", "removeSilence", "transcribe", "captions", "transitions", "look", "duck", "cover", "chapters", "speakerCaptions"] {
        if !p[k].is_null() {
            q[k] = p[k].clone();
        }
    }
    for k in ["music", "narration", "coverTitle"] {
        if let Some(v) = p[k].as_str().map(str::trim).filter(|v| !v.is_empty()) {
            q[k] = json!(v);
        }
    }
    if let Some(l) = p["language"].as_str().filter(|l| !l.is_empty() && *l != "auto") {
        q["language"] = json!(l);
    }
    // ticked: the style decides how far (talk styles push in, travel and cooking do not)
    if p["zoomCuts"] == false {
        q["zoomCuts"] = json!(false);
    }
    if p["highlight"] == true {
        q["highlight"] = json!(p["highlightSeconds"].as_f64().unwrap_or(45.0).round().clamp(15.0, 180.0));
    }
    // unticked: the style decides (gaming, variety and unboxing light up the words)
    if p["karaoke"] == true {
        q["karaoke"] = json!(true);
    }
    // ticked: the style decides (cooking and travel keep their takes); unticked turns it off
    if p["retakes"] == false {
        q["retakes"] = json!(false);
    }
    // the media are simultaneous cameras of one recording
    if p["multicam"] == true {
        q["multicam"] = json!(true);
    }
    // unticked: the style decides (gaming and variety have reactions on)
    if p["reactions"] == true {
        q["reactions"] = json!(true);
    }
    if let Some(f) = p["sfxFolder"].as_str().map(str::trim).filter(|f| !f.is_empty()) {
        q["sfxFolder"] = json!(f.trim_matches('"'));
    }
    if p["hook"] == true {
        q["hook"] = json!(p["hookSeconds"].as_f64().unwrap_or(5.0).clamp(2.0, 15.0));
    }
    if let Some(b) = p["broll"].as_str().map(str::trim).filter(|b| !b.is_empty()) {
        q["broll"] = json!(b.trim_matches('"'));
    }
    if p["shorts"] == true {
        q["shorts"] = json!(p["shortsCount"].as_f64().unwrap_or(3.0).round().clamp(1.0, 10.0));
    }
    if p["thumbnails"] == true {
        q["thumbnails"] = json!(p["thumbnailsCount"].as_f64().unwrap_or(3.0).round().clamp(1.0, 6.0));
    }
    // "en, ko" -> ["en", "ko"]
    if p["translate"] == true {
        let langs: Vec<&str> =
            p["translateLanguages"].as_str().unwrap_or_default().split([',', ' ', '、', ';']).map(str::trim).filter(|l| !l.is_empty()).take(8).collect();
        if !langs.is_empty() {
            q["translate"] = json!(langs);
        }
    }
    if p["description"] == true {
        q["description"] = json!(true);
    }
    if p["export"] == true {
        let targets = export_targets(p, "export_");
        if !targets.is_empty() {
            q["export"] = json!(targets);
        }
    }
    q["vertical"] = match p["vertical"].as_str() {
        Some(a @ ("9:16" | "1:1" | "4:5")) => json!(a),
        _ => json!(false),
    };
    if p["endScreen"] == true {
        // the options a loaded setting carried (seconds, layout…), else the defaults
        q["endScreen"] = if p["endScreenOptions"].as_object().is_some_and(|o| !o.is_empty()) { p["endScreenOptions"].clone() } else { json!(true) };
    }
    // parameters of a loaded setting the dialog has no field for (voice, thresholds…)
    if let Some(extra) = p["extra"].as_object() {
        for (k, v) in extra {
            if q.get(k).is_none() {
                q[k.as_str()] = v.clone();
            }
        }
    }
    q
}

/// The sites a dialog's check boxes (`<prefix><target id>`) have ticked, in export order.
pub fn export_targets(p: &Value, prefix: &str) -> Vec<&'static str> {
    filmcraft_engine::publish::TARGETS.iter().map(|t| t.id).filter(|id| p[format!("{prefix}{id}").as_str()] == true).collect()
}

/// One check box per site: `<prefix><target id>`.
fn target_checks(ui: &mut egui::Ui, elems: &mut Elems, pre: &str, p: &mut Value, prefix: &str) {
    for (id, label) in [
        ("youtube", "YouTube"),
        ("shorts", "YouTube Shorts"),
        ("tiktok", "TikTok"),
        ("instagramReels", "Instagram Reels"),
        ("instagramFeed", "Instagram Feed (4:5)"),
        ("x", "X (Twitter)"),
    ] {
        check(ui, elems, pre, p, &format!("{prefix}{id}"), label);
    }
}

/// Dialog fields handled by [`auto_edit_params`]; everything else a saved setting holds goes to `extra`.
const AUTO_EDIT_FIELD_PARAMS: [&str; 33] = [
    "style",
    "order",
    "removeSilence",
    "transcribe",
    "language",
    "captions",
    "transitions",
    "look",
    "music",
    "duck",
    "narration",
    "vertical",
    "cover",
    "coverTitle",
    "zoomCuts",
    "chapters",
    "highlight",
    "karaoke",
    "speakerCaptions",
    "hook",
    "broll",
    "shorts",
    "thumbnails",
    "endScreen",
    "retakes",
    "multicam",
    "reactions",
    "sfxFolder",
    "translate",
    "description",
    "export",
    "media",
    "items",
];

/// The inverse of [`auto_edit_params`]: the dialog fields for saved `sequence.autoEdit` parameters
/// (what is not given gets the dialog's default; the file list and the Project panel items are not
/// part of a saved setting and are not set). Parameters without a field of their own are kept in
/// `extra`, so saving the loaded setting again does not lose them.
pub fn auto_edit_fields(params: &Value) -> Value {
    let flag = |k: &str, default: bool| params.get(k).and_then(Value::as_bool).unwrap_or(default);
    let text = |k: &str| params.get(k).and_then(Value::as_str).unwrap_or_default().to_string();
    // true, a number (= on, with that value) or a path (= on)
    let counted = |k: &str, default: f64| -> (bool, f64) {
        match params.get(k) {
            Some(Value::Bool(b)) => (*b, default),
            Some(v) => v.as_f64().filter(|x| x.is_finite()).map_or((false, default), |x| (true, x)),
            None => (false, default),
        }
    };
    let on = |k: &str| match params.get(k) {
        Some(Value::Bool(b)) => *b,
        Some(Value::String(s)) => !s.is_empty(),
        _ => false,
    };
    let (highlight, highlight_s) = counted("highlight", 45.0);
    let (hook, hook_s) = counted("hook", 5.0);
    let (shorts, shorts_n) = counted("shorts", 3.0);
    let (thumbs, thumbs_n) = counted("thumbnails", 3.0);
    let end = params.get("endScreen");
    let end_on = match end {
        Some(Value::Bool(b)) => *b,
        Some(Value::Object(_)) => true,
        _ => false,
    };
    // translate: "en" or ["en", "ko"] -> the languages field
    let langs: Vec<&str> = match params.get("translate") {
        Some(Value::String(l)) => vec![l.as_str()],
        Some(Value::Array(a)) => a.iter().filter_map(Value::as_str).collect(),
        _ => Vec::new(),
    };
    // export: true (= YouTube and Shorts) or a list of sites
    let sites: Vec<&str> = match params.get("export") {
        Some(Value::Bool(true)) => vec!["youtube", "shorts"],
        Some(Value::Array(a)) => a.iter().filter_map(Value::as_str).collect(),
        _ => Vec::new(),
    };
    let mut extra = serde_json::Map::new();
    if let Some(o) = params.as_object() {
        for (k, v) in o {
            if !AUTO_EDIT_FIELD_PARAMS.contains(&k.as_str()) {
                extra.insert(k.clone(), v.clone());
            }
        }
    }
    let mut fields = json!({
        "style": params.get("style").and_then(Value::as_str).unwrap_or("talk"),
        "order": params.get("order").and_then(Value::as_str).unwrap_or("captured"),
        "removeSilence": flag("removeSilence", true), "transcribe": flag("transcribe", true),
        "language": params.get("language").and_then(Value::as_str).filter(|l| !l.is_empty()).unwrap_or("auto"),
        "captions": flag("captions", true), "transitions": flag("transitions", true), "look": flag("look", true) || params.get("look").is_some_and(Value::is_string),
        "music": text("music"), "duck": flag("duck", true), "narration": text("narration"),
        "vertical": match params.get("vertical") {
            Some(Value::String(a)) if matches!(a.as_str(), "9:16" | "1:1" | "4:5") => json!(a),
            Some(Value::Bool(true)) => json!("9:16"),
            _ => json!("off"),
        },
        "cover": on("cover"), "coverTitle": text("coverTitle"),
        "zoomCuts": params.get("zoomCuts").is_none_or(|v| !matches!(v, Value::Bool(false))),
        "chapters": on("chapters"),
        "highlight": highlight, "highlightSeconds": highlight_s.clamp(15.0, 180.0),
        "karaoke": flag("karaoke", false), "speakerCaptions": flag("speakerCaptions", true),
        "hook": hook, "hookSeconds": hook_s.clamp(2.0, 15.0),
        "broll": text("broll"),
        "shorts": shorts, "shortsCount": shorts_n.round().clamp(1.0, 10.0),
        "thumbnails": thumbs, "thumbnailsCount": thumbs_n.round().clamp(1.0, 6.0),
    });
    // a second object: one json! literal of every field is past the macro recursion limit
    let more = json!({
        "retakes": flag("retakes", true), "multicam": flag("multicam", false),
        "reactions": matches!(params.get("reactions"), Some(Value::Bool(true)) | Some(Value::Object(_))), "sfxFolder": text("sfxFolder"),
        "translate": !langs.is_empty(), "translateLanguages": if langs.is_empty() { "en".to_string() } else { langs.join(", ") },
        "description": on("description"), "export": !sites.is_empty(),
        "export_youtube": sites.contains(&"youtube") || sites.is_empty(), "export_shorts": sites.contains(&"shorts") || sites.is_empty(),
        "export_tiktok": sites.contains(&"tiktok"), "export_instagramReels": sites.contains(&"instagramReels"),
        "export_instagramFeed": sites.contains(&"instagramFeed"), "export_x": sites.contains(&"x"),
        "endScreen": end_on, "endScreenOptions": if let Some(Value::Object(o)) = end { json!(o) } else { Value::Null },
        "extra": extra,
    });
    if let (Some(f), Value::Object(more)) = (fields.as_object_mut(), more) {
        f.extend(more);
    }
    fields
}

/// Sets the fields of [`auto_edit_fields`] on the dialog parameters `p` (the footage stays).
pub fn apply_auto_edit_fields(p: &mut Value, fields: &Value) {
    if let Some(o) = fields.as_object() {
        for (k, v) in o {
            p[k.as_str()] = v.clone();
        }
    }
}

/// The Add B-roll dialog's fields as `sequence.addBroll` parameters: the folder when one is given,
/// else the media items selected in the Project panel.
pub fn broll_params(p: &Value, selection: &[filmcraft_project::ItemId]) -> Value {
    let mut q = json!({"seconds": p["seconds"].as_f64().unwrap_or(3.0).clamp(1.0, 20.0), "every": p["every"].as_f64().unwrap_or(15.0).clamp(4.0, 120.0),
                       "match": p["match"] != false});
    match p["folder"].as_str().map(|f| f.trim().trim_matches('"')).filter(|f| !f.is_empty()) {
        Some(f) => q["folder"] = json!(f),
        None => q["items"] = json!(selection.iter().map(|i| i.0).collect::<Vec<_>>()),
    }
    q
}
