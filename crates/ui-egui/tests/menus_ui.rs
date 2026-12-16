//! Headless UI tests of the M3.11 menu long tail: Find, Create Search Bin (and its Project panel
//! rows), Project Settings, Scene Edit Detection, Simplify Sequence, Automate to Sequence,
//! Normalize Mix Track, Dynamic Audio Waveforms, Reveal Log Files and the System Compatibility
//! Report, all driven by automation id through the control channel.

use std::sync::mpsc::{Sender, channel};

use egui_kittest::Harness;
use filmcraft_engine::Session;
use filmcraft_engine::project::ItemId;
use filmcraft_ui_egui::FilmcraftApp;
use filmcraft_ui_egui::control::ControlRequest;
use serde_json::{Value, json};

struct Driver {
    harness: Harness<'static, FilmcraftApp>,
    tx: Sender<ControlRequest>,
}

impl Driver {
    fn new() -> Self {
        let mut s = Session::default();
        s.execute("file.openDemoProject", json!({})).unwrap();
        let (tx, rx) = channel();
        let mut app = FilmcraftApp::new(s).with_control(rx);
        // never hand paths to the real OS opener from a test
        app.hooks.open_path = Some(Box::new(|_, _| Ok(())));
        let harness = Harness::builder().with_size(egui::vec2(1600.0, 980.0)).with_max_steps(10_000).build_eframe(move |_cc| app);
        let mut d = Driver { harness, tx };
        d.frames(4);
        d
    }

    fn frames(&mut self, n: usize) {
        for _ in 0..n {
            let ctx = self.harness.ctx.clone();
            let mut raw = std::mem::take(self.harness.input_mut());
            eframe::App::raw_input_hook(self.harness.state_mut(), &ctx, &mut raw);
            *self.harness.input_mut() = raw;
            self.harness.step();
        }
    }

    fn call(&mut self, method: &str, params: Value) -> Value {
        let (req, reply) = ControlRequest::new(method, params.clone());
        self.tx.send(req).unwrap();
        for _ in 0..600 {
            self.frames(1);
            if let Ok(v) = reply.try_recv() {
                return v;
            }
        }
        panic!("no reply to {method} {params}");
    }

    fn ok(&mut self, method: &str, params: Value) -> Value {
        let v = self.call(method, params.clone());
        assert_eq!(v["ok"], json!(true), "{method} {params} failed: {v}");
        v["result"].clone()
    }

    fn exec(&mut self, command: &str, params: Value) -> Value {
        self.ok("engine.execute", json!({"command": command, "params": params}))
    }

    fn menu(&mut self, id: &str) -> Value {
        let r = self.ok("ui.menu.invoke", json!({"id": id}));
        self.frames(3);
        r
    }

    fn click(&mut self, id: &str) {
        self.ok("ui.click", json!({"id": id}));
        self.frames(3);
    }

    fn has(&mut self, id: &str) -> bool {
        let v = self.ok("ui.elements", json!({"prefix": id}));
        v.as_array().unwrap().iter().any(|e| e["id"] == json!(id))
    }

    fn app(&mut self) -> &mut FilmcraftApp {
        self.harness.state_mut()
    }

    fn item_named(&mut self, name: &str) -> u64 {
        self.app().session.project.items.values().find(|i| i.name == name).unwrap().id.0
    }

    fn dialog_open(&mut self) -> bool {
        self.app().ui.extras.dialog.is_some()
    }
}

#[test]
fn menu_items_toggles_and_help() {
    let mut d = Driver::new();
    let menus = d.ok("ui.menu.list", json!({}));
    let find = |id: &str| menus.as_array().unwrap().iter().find(|m| m["id"] == id).cloned().unwrap_or_else(|| panic!("{id} not in menus"));
    assert_eq!(find("view.dynamicAudioWaveforms")["checked"], true);
    assert_eq!(find("help.systemCompatibilityReport")["path"], json!(["Help"]));
    assert_eq!(find("file.mediaProperties")["path"], json!(["File", "Get Media File Properties for"]));
    assert_eq!(find("clip.sceneEditDetection")["label"], "Scene Edit Detection…");
    // Dynamic Audio Waveforms toggles
    d.menu("view.dynamicAudioWaveforms");
    assert!(!d.app().ui.extras.dynamic_waveforms);
    let menus = d.ok("ui.menu.list", json!({}));
    assert_eq!(menus.as_array().unwrap().iter().find(|m| m["id"] == "view.dynamicAudioWaveforms").unwrap()["checked"], false);
    // System Compatibility Report
    assert_eq!(d.menu("help.systemCompatibilityReport")["dialog"], "systemReport");
    assert!(d.has("systemReport.ok"));
    d.click("systemReport.ok");
    assert!(!d.dialog_open());
    // Reveal Log Files writes this session's log and reveals it
    let r = d.menu("help.revealLogFiles");
    let path = r["path"].as_str().unwrap().to_string();
    assert!(std::fs::read_to_string(&path).unwrap().contains("\"os\""));
    assert_eq!(d.app().ui.extras.opened.last(), Some(&path));
    let _ = std::fs::remove_file(&path);
    // Import from Media Browser needs a Media Browser selection
    assert_eq!(d.call("ui.menu.invoke", json!({"id": "file.importFromMediaBrowser"}))["ok"], false);
}

#[test]
fn import_image_sequence_from_the_file_menu_and_media_browser() {
    let dir = std::env::temp_dir().join(format!("fc-ui-imgseq-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let paths: Vec<String> = (1..=5)
        .map(|n| {
            let p = dir.join(format!("plate_{n:03}.png"));
            image::RgbaImage::from_pixel(16, 9, image::Rgba([n as u8 * 40, 0, 0, 255])).save(&p).unwrap();
            p.to_string_lossy().to_string()
        })
        .collect();
    let mut d = Driver::new();
    let menus = d.ok("ui.menu.list", json!({}));
    let item = menus.as_array().unwrap().iter().find(|m| m["id"] == "file.importImageSequence").cloned().expect("File ▸ Import Image Sequence…");
    assert_eq!(item["path"], json!(["File"]));
    // File ▸ Import Image Sequence… with the first frame chosen
    let r = d.ok("ui.menu.invoke", json!({"id": "file.importImageSequence", "params": {"path": paths[0]}}));
    assert_eq!(r["imageSequences"][0]["frames"], 5);
    let id = ItemId(r["items"][0].as_u64().unwrap());
    let kind = d.app().session.project.item(id).unwrap().as_media().unwrap().info.kind;
    assert_eq!(kind, filmcraft_media::MediaKind::ImageSequence);
    // Media Browser ▸ Import as Image Sequence (the selection, from frame 3)
    d.exec("mediaBrowser.select", json!({"paths": [paths[2]]}));
    let r = d.ok("ui.menu.invoke", json!({"id": "file.importFromMediaBrowser", "params": {"imageSequence": true}}));
    assert_eq!(r["imageSequences"][0]["frames"], 3);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn find_dialog_and_search_bins() {
    let mut d = Driver::new();
    d.ok("ui.set", json!({"focused": "Project"}));
    assert_eq!(d.menu("edit.find")["dialog"], "find");
    for id in
        ["find.scope.project", "find.row.0.column", "find.row.0.operator", "find.row.0.text", "find.row.1.text", "find.match.any", "find.ok", "find.cancel"]
    {
        assert!(d.has(id), "{id}");
    }
    d.ok(
        "ui.set",
        json!({"menuDialog": {"rows": [{"column": "Name", "operator": "beginsWith", "text": "Neon"}, {"column": "Name", "operator": "contains", "text": ""}]}}),
    );
    d.click("find.ok");
    let neon = d.item_named("Neon_Loop.mov");
    assert_eq!(d.app().session.state.project_selection, vec![ItemId(neon)]);
    assert!(d.dialog_open(), "Find stays open until Done");
    d.click("find.cancel");
    assert!(!d.dialog_open());
    // timeline Find from the Timeline panel
    d.ok("ui.set", json!({"focused": "Timeline"}));
    d.menu("edit.find");
    assert_eq!(d.app().ui.extras.dialog.as_ref().unwrap().params["scope"], "timeline");
    d.ok("ui.set", json!({"menuDialog": {"rows": [{"column": "Name", "operator": "contains", "text": "forest"}]}}));
    d.click("find.ok");
    assert_eq!(d.app().session.state.selection.len(), 1);
    d.click("find.cancel");

    // Create Search Bin, shown in the Project panel's list view with its live contents
    d.exec("project.view.set", json!({"view": "list"}));
    d.ok("ui.panel.show", json!({"panel": "Project"}));
    d.menu("file.newSearchBin");
    assert!(d.has("searchBin.text") && d.has("searchBin.column"));
    d.ok("ui.set", json!({"menuDialog": {"text": "ocean", "name": "Ocean shots"}}));
    d.click("searchBin.ok");
    let bin = d.app().session.project.search_bins[0].id.0;
    d.frames(3);
    assert!(d.has(&format!("project.searchBin.{bin}")));
    d.click(&format!("project.searchBin.{bin}"));
    let ocean = d.item_named("Ocean_Sunset.mp4");
    assert!(d.app().ui.expanded_bins.contains(&bin));
    let items = d.ok("ui.elements", json!({"prefix": format!("project.item.{ocean}")}));
    assert!(!items.as_array().unwrap().is_empty(), "listed under the expanded search bin: {items}");
}

#[test]
fn project_settings_dialog() {
    let mut d = Driver::new();
    assert_eq!(d.menu("file.projectSettings.scratchDisks")["dialog"], "projectSettings");
    assert_eq!(d.app().ui.extras.dialog.as_ref().unwrap().params["tab"], "scratchDisks");
    for id in ["projectSettings.scratch.captured", "projectSettings.scratch.videoPreviews.browse", "projectSettings.scratch.autoSave.same"] {
        assert!(d.has(id), "{id}");
    }
    d.click("projectSettings.tab.general");
    for id in ["projectSettings.renderer", "projectSettings.videoDisplay", "projectSettings.titleSafe.horizontal", "projectSettings.captureFormat"] {
        assert!(d.has(id), "{id}");
    }
    d.ok(
        "ui.set",
        json!({"menuDialog": {"titleSafe": [15.0, 12.0], "renderer": filmcraft_engine::project_tools::RENDERER_SOFTWARE, "captured": "/tmp/fc-captured"}}),
    );
    d.click("projectSettings.tab.ingest");
    assert!(d.has("projectSettings.ingest.enabled"));
    d.click("projectSettings.ok");
    assert!(!d.dialog_open());
    let st = d.app().session.project.settings.clone();
    assert_eq!(st.title_safe, (15.0, 12.0));
    assert_eq!(st.renderer, filmcraft_engine::project_tools::RENDERER_SOFTWARE);
    assert_eq!(st.scratch.captured.as_deref(), Some("/tmp/fc-captured"));
    assert!(filmcraft_ui_egui::panels::menu_dialogs::software_renderer(d.app()));
}

#[test]
fn clip_and_sequence_dialogs() {
    let mut d = Driver::new();
    // Scene Edit Detection needs a selected video clip
    assert_eq!(d.call("ui.menu.invoke", json!({"id": "clip.sceneEditDetection"}))["ok"], false);
    let c = d.app().session.active_sequence().unwrap().video_tracks[0].items[0].id.0;
    d.exec("timeline.select", json!({"clips": [c]}));
    d.menu("clip.sceneEditDetection");
    for id in ["sceneDetect.applyCuts", "sceneDetect.createSubclips", "sceneDetect.generateMarkers", "sceneDetect.sensitivity", "sceneDetect.ok"] {
        assert!(d.has(id), "{id}");
    }
    d.click("sceneDetect.cancel");
    assert!(!d.dialog_open());
    // Normalize Mix Track
    d.menu("sequence.normalizeMixTrack");
    d.ok("ui.set", json!({"menuDialog": {"db": -6.0}}));
    d.click("normalizeMix.ok");
    assert!(!d.dialog_open());
    assert!(d.app().session.active_sequence().unwrap().master_volume_db != 0.0);
    // Simplify Sequence
    let n = d.app().session.project.items.len();
    d.menu("sequence.simplify");
    assert!(d.has("simplify.keep.audio") && d.has("simplify.closeGaps"));
    d.click("simplify.closeGaps");
    d.click("simplify.ok");
    assert_eq!(d.app().session.project.items.len(), n + 1);
    let active = d.app().session.state.active_sequence.unwrap();
    assert_eq!(d.app().session.project.item(active).unwrap().name, "Main Edit (Simplified)");
    // Automate to Sequence into a new sequence
    d.exec("file.newSequence", json!({"name": "Auto"}));
    let ids: Vec<u64> = ["Ocean_Sunset.mp4", "Misty_Forest.mp4"].iter().map(|n| d.item_named(n)).collect();
    d.exec("project.select", json!({"items": ids}));
    assert_eq!(d.menu("clip.automateToSequence")["dialog"], "automate");
    d.click("automate.method.overwrite");
    d.click("automate.ordering.selection");
    d.click("automate.ok");
    assert!(!d.dialog_open());
    let q = d.app().session.active_sequence().unwrap().clone();
    assert_eq!(q.video_tracks[0].items.iter().map(|i| i.item.0).collect::<Vec<_>>(), ids);
    // Get Media File Properties for ▸ Selection shows the probe info
    d.exec("project.select", json!({"items": [ids[0]]}));
    assert_eq!(d.menu("file.mediaProperties")["dialog"], "properties");
    assert_eq!(d.app().ui.extras.dialog.as_ref().unwrap().info[0]["video"]["width"], 1920);
    d.click("properties.ok");
    assert!(!d.dialog_open());
}

/// The dialogs of the features of this edition: Remove Silence, Make Vertical Version and Censor
/// Area open from their menu items with the defaults, their controls are reachable by automation
/// id, Cancel changes nothing and OK runs the command with what the dialog holds.
#[test]
fn silence_vertical_and_censor_dialogs() {
    let mut d = Driver::new();
    let menus = d.ok("ui.menu.list", json!({}));
    let find = |id: &str| menus.as_array().unwrap().iter().find(|m| m["id"] == id).cloned().unwrap_or_else(|| panic!("{id} not in menus"));
    assert_eq!(find("sequence.removeSilence")["label"], "Remove Silence…");
    assert_eq!(find("sequence.makeVertical")["path"], json!(["Sequence"]));
    assert_eq!(find("clip.censor")["label"], "Censor Area (Mosaic / Blur)…");

    // ---- Remove Silence: Cancel leaves the sequence alone; OK with a threshold above the mix removes it all
    let before = d.app().session.active_sequence().unwrap().duration();
    assert_eq!(d.menu("sequence.removeSilence")["dialog"], "removeSilence");
    for id in ["removeSilence.thresholdDb", "removeSilence.minSeconds", "removeSilence.keepSeconds", "removeSilence.ok", "removeSilence.cancel"] {
        assert!(d.has(id), "{id}");
    }
    d.click("removeSilence.cancel");
    assert!(!d.dialog_open());
    assert_eq!(d.app().session.active_sequence().unwrap().duration(), before);
    d.menu("sequence.removeSilence");
    d.ok("ui.set", json!({"menuDialog": {"thresholdDb": 0.0, "minSeconds": 0.2, "keepSeconds": 0.0}}));
    d.click("removeSilence.ok");
    assert!(!d.dialog_open());
    assert!(d.app().session.active_sequence().unwrap().duration() < before, "everything below 0 dB counts as silence");
    assert_eq!(d.app().session.history.undo.last().unwrap().0, "Remove Silence");
    d.exec("edit.undo", json!({}));
    assert_eq!(d.app().session.active_sequence().unwrap().duration(), before);

    // ---- Censor Area: needs a video clip; the dialog's choices reach the command
    d.exec("timeline.select", json!({"clips": []}));
    assert_eq!(d.call("ui.menu.invoke", json!({"id": "clip.censor"}))["ok"], false, "nothing selected");
    let c = d.app().session.active_sequence().unwrap().video_tracks[0].items[0].id;
    d.exec("timeline.select", json!({"clips": [c.0]}));
    assert_eq!(d.menu("clip.censor")["dialog"], "censor");
    for id in ["censor.style.mosaic", "censor.style.blur", "censor.shape.rectangle", "censor.strength", "censor.track.none", "censor.track.both", "censor.ok"] {
        assert!(d.has(id), "{id}");
    }
    d.click("censor.style.blur");
    d.click("censor.shape.rectangle");
    d.click("censor.ok");
    assert!(!d.dialog_open());
    let it = d.app().session.active_sequence().unwrap().find_item(c).unwrap().1.clone();
    let blur = it.effects.iter().find(|e| e.effect == "gaussian_blur").expect("the blur was applied");
    assert_eq!(blur.masks.len(), 1, "with its mask");
    assert!(it.effects.iter().all(|e| e.effect != "mosaic"));
    assert_eq!(d.app().session.history.undo.last().unwrap().0, "Censor Area");

    // ---- Make Vertical Version: a square, centre-cropped sequence that nests this one
    let src = d.app().session.state.active_sequence.unwrap();
    assert_eq!(d.menu("sequence.makeVertical")["dialog"], "makeVertical");
    for id in [
        "makeVertical.aspect.9:16",
        "makeVertical.aspect.1:1",
        "makeVertical.aspect.4:5",
        "makeVertical.mode.follow",
        "makeVertical.mode.blur",
        "makeVertical.ok",
    ] {
        assert!(d.has(id), "{id}");
    }
    d.click("makeVertical.aspect.1:1");
    d.click("makeVertical.mode.fill");
    d.click("makeVertical.ok");
    assert!(!d.dialog_open());
    let active = d.app().session.state.active_sequence.unwrap();
    assert_ne!(active, src);
    let q = d.app().session.active_sequence().unwrap().clone();
    assert_eq!((q.settings.width, q.settings.height), (1080, 1080));
    assert_eq!(q.video_tracks.iter().map(|t| t.items.len()).sum::<usize>(), 1);
    assert_eq!(d.app().session.project.item(active).unwrap().name, "Main Edit (Square 1x1)");

    // ---- Make Short Video: the same choices plus silence removal and captions, one undo step
    d.exec("sequence.open", json!({"item": src.0}));
    assert_eq!(d.menu("sequence.makeShort")["dialog"], "makeShort");
    for id in ["makeShort.aspect.9:16", "makeShort.mode.blur", "makeShort.removeSilence", "makeShort.captions", "makeShort.ok", "makeShort.cancel"] {
        assert!(d.has(id), "{id}");
    }
    d.click("makeShort.removeSilence");
    d.click("makeShort.captions");
    d.click("makeShort.ok");
    assert!(!d.dialog_open());
    let q = d.app().session.active_sequence().unwrap().clone();
    assert_eq!((q.settings.width, q.settings.height), (1080, 1920));
    assert_eq!(d.app().session.history.undo.last().unwrap().0, "Make Short Video");
    // Markers ▸ Copy YouTube Chapters and the other new items are in the menus
    for id in ["markers.exportChapters", "markers.addBeats", "sequence.cutToBeats", "transcript.createTranslatedCaptions"] {
        find(id);
    }

    // with parameters the commands run directly, without a dialog (agents, scripts)
    d.exec("edit.undo", json!({}));
    let r = d.exec("sequence.removeSilence", json!({"action": "detect"}));
    assert!(r["found"].is_u64() && !d.dialog_open(), "{r}");
}

/// Sequence ▸ Auto Edit…: the dialog takes the Project panel selection (or files), a style and
/// options, and makes a new sequence in one undo step; Make Cover Image… has its own dialog.
#[test]
fn auto_edit_dialog() {
    let mut d = Driver::new();
    let menus = d.ok("ui.menu.list", json!({}));
    let find = |id: &str| menus.as_array().unwrap().iter().find(|m| m["id"] == id).cloned().unwrap_or_else(|| panic!("{id} not in menus"));
    assert_eq!(find("sequence.autoEdit")["label"], "Auto Edit…");
    assert_eq!(find("sequence.autoEdit")["path"], json!(["Sequence"]));
    assert_eq!(find("sequence.makeCover")["label"], "Make Cover Image…");

    let media: Vec<u64> = {
        let p = &d.app().session.project;
        let mut v: Vec<u64> = p.items.values().filter(|i| i.as_media().is_some_and(|m| m.info.video.is_some())).map(|i| i.id.0).collect();
        v.sort_unstable();
        v.truncate(2);
        v
    };
    assert_eq!(media.len(), 2);
    assert_eq!(d.menu("sequence.autoEdit")["dialog"], "autoEdit");
    for id in [
        "autoEdit.mediaText",
        "autoEdit.addFiles",
        "autoEdit.order.captured",
        "autoEdit.style.game",
        "autoEdit.style.travel",
        "autoEdit.removeSilence",
        "autoEdit.captions",
        "autoEdit.music",
        "autoEdit.music.browse",
        "autoEdit.vertical.9:16",
        "autoEdit.cover",
        "autoEdit.zoomCuts",
        "autoEdit.chapters",
        "autoEdit.highlight",
        "autoEdit.hook",
        "autoEdit.broll",
        "autoEdit.broll.browse",
        "autoEdit.shorts",
        "autoEdit.thumbnails",
        "autoEdit.karaoke",
        "autoEdit.speakerCaptions",
        "autoEdit.retakes",
        "autoEdit.multicam",
        "autoEdit.ok",
        "autoEdit.cancel",
    ] {
        assert!(d.has(id), "{id}");
    }
    d.click("autoEdit.cancel");
    assert!(!d.dialog_open());

    let undo0 = d.app().session.history.undo.len();
    d.menu("sequence.autoEdit");
    d.ok("ui.set", json!({"menuDialog": {"items": media, "transcribe": false, "removeSilence": false}}));
    d.click("autoEdit.style.game");
    d.click("autoEdit.order.name");
    d.click("autoEdit.ok");
    assert!(!d.dialog_open(), "{:?}", d.app().ui.extras.dialog);
    let active = d.app().session.state.active_sequence.unwrap();
    assert_eq!(d.app().session.project.item(active).unwrap().name, "Auto Edit (Gaming)");
    assert_eq!(d.app().session.active_sequence().unwrap().video_tracks[0].items.len(), 2);
    assert_eq!(d.app().session.history.undo.len(), undo0 + 1);
    assert_eq!(d.app().session.history.undo.last().unwrap().0, "Auto Edit");

    assert_eq!(d.menu("sequence.makeCover")["dialog"], "makeCover");
    for id in ["makeCover.title", "makeCover.candidates", "makeCover.ok", "makeCover.cancel"] {
        assert!(d.has(id), "{id}");
    }
    d.click("makeCover.cancel");
    assert!(!d.dialog_open());
}

#[test]
fn auto_edit_dialog_params() {
    let q = filmcraft_ui_egui::panels::menu_dialogs::auto_edit_params(&json!({
        "mediaText": "  a.mov

\"C:/x y/b.mp4\"
", "items": [], "style": "travel", "order": "captured", "removeSilence": true,
        "language": "auto", "music": "  ", "narration": "こんにちは", "vertical": "off", "cover": true, "coverTitle": ""
    }));
    assert_eq!(q["media"], json!(["a.mov", "C:/x y/b.mp4"]));
    assert!(q.get("items").is_none() && q.get("music").is_none() && q.get("language").is_none() && q.get("coverTitle").is_none(), "{q}");
    assert_eq!(q["vertical"], false);
    assert_eq!(q["narration"], "こんにちは");
    let q = filmcraft_ui_egui::panels::menu_dialogs::auto_edit_params(&json!({"vertical": "4:5", "language": "ja"}));
    assert_eq!((q["vertical"].as_str(), q["language"].as_str()), (Some("4:5"), Some("ja")));
    // ticked zoom is the style's choice; unticked turns it off; the highlight carries its length
    assert!(q.get("zoomCuts").is_none() && q.get("highlight").is_none(), "{q}");
    let q =
        filmcraft_ui_egui::panels::menu_dialogs::auto_edit_params(&json!({"zoomCuts": false, "chapters": true, "highlight": true, "highlightSeconds": 500.0}));
    assert_eq!((q["zoomCuts"].clone(), q["chapters"].clone(), q["highlight"].clone()), (json!(false), json!(true), json!(180.0)));
    // unticked karaoke is the style's choice; the counts and lengths are clamped; the B-roll folder is passed on
    assert!(q.get("karaoke").is_none() && q.get("hook").is_none() && q.get("shorts").is_none() && q.get("broll").is_none(), "{q}");
    let q = filmcraft_ui_egui::panels::menu_dialogs::auto_edit_params(&json!({
        "karaoke": true, "speakerCaptions": false, "hook": true, "hookSeconds": 99.0, "broll": " \"D:/b roll\" ", "shorts": true, "shortsCount": 0.0,
        "thumbnails": true, "thumbnailsCount": 4.0
    }));
    assert_eq!(
        (q["karaoke"].clone(), q["speakerCaptions"].clone(), q["hook"].clone(), q["broll"].clone(), q["shorts"].clone(), q["thumbnails"].clone()),
        (json!(true), json!(false), json!(15.0), json!("D:/b roll"), json!(1.0), json!(4.0))
    );
    // retakes: ticked is the style's choice, unticked turns them off; multicam only when ticked
    let q = filmcraft_ui_egui::panels::menu_dialogs::auto_edit_params(&json!({"retakes": true, "multicam": false}));
    assert!(q.get("retakes").is_none() && q.get("multicam").is_none(), "{q}");
    let q = filmcraft_ui_egui::panels::menu_dialogs::auto_edit_params(&json!({"retakes": false, "multicam": true}));
    assert_eq!((q["retakes"].clone(), q["multicam"].clone()), (json!(false), json!(true)));
    // reactions: unticked is the style's choice, ticked is on; the sound folder is passed on
    assert!(q.get("reactions").is_none() && q.get("sfxFolder").is_none(), "{q}");
    let q = filmcraft_ui_egui::panels::menu_dialogs::auto_edit_params(&json!({"reactions": true, "sfxFolder": " \"D:/sfx\" "}));
    assert_eq!((q["reactions"].clone(), q["sfxFolder"].clone()), (json!(true), json!("D:/sfx")));
    // Add B-roll: the folder, else the Project panel selection
    let b = filmcraft_ui_egui::panels::menu_dialogs::broll_params(
        &json!({"folder": "", "seconds": 0.0, "every": 15.0, "match": false}),
        &[filmcraft_project::ItemId(7)],
    );
    assert_eq!((b["items"].clone(), b["seconds"].clone(), b["match"].clone()), (json!([7]), json!(1.0), json!(false)));
    let b = filmcraft_ui_egui::panels::menu_dialogs::broll_params(&json!({"folder": "E:/clips"}), &[]);
    assert_eq!(b["folder"], "E:/clips");
    assert!(b.get("items").is_none());
}

/// Sequence ▸ Zoom Jump Cuts…, Markers ▸ Add Chapters Automatically…, Sequence ▸ Make Highlight
/// Short…: each opens its dialog and runs as one undo step.
#[test]
fn finishing_touch_dialogs() {
    let mut d = Driver::new();
    let menus = d.ok("ui.menu.list", json!({}));
    let find = |id: &str| menus.as_array().unwrap().iter().find(|m| m["id"] == id).cloned().unwrap_or_else(|| panic!("{id} not in menus"));
    assert_eq!(find("sequence.zoomJumpCuts")["path"], json!(["Sequence"]));
    assert_eq!(find("sequence.autoChapters")["path"], json!(["Markers"]));
    assert_eq!(find("sequence.makeHighlight")["label"], "Make Highlight Short…");
    for (cmd, pre, ids) in [
        ("sequence.zoomJumpCuts", "zoomJumpCuts", vec!["zoom"]),
        ("sequence.autoChapters", "autoChapters", vec!["minSeconds", "replace"]),
        ("sequence.makeHighlight", "makeHighlight", vec!["seconds", "aspect.9:16", "aspect.none", "captions"]),
        ("sequence.makeHighlights", "makeHighlights", vec!["count", "seconds", "aspect.9:16", "captions"]),
        ("sequence.addHook", "addHook", vec!["seconds"]),
        ("sequence.addBroll", "addBroll", vec!["folder", "folder.browse", "seconds", "every", "match"]),
        ("sequence.addReactions", "addReactions", vec!["sfx", "zoom", "zoomScale", "emphasis", "sfxFolder", "sfxFolder.browse"]),
        ("sequence.makeThumbnails", "makeThumbnails", vec!["count", "title", "titleColor"]),
    ] {
        assert_eq!(d.menu(cmd)["dialog"], pre);
        for id in ids.iter().map(|i| format!("{pre}.{i}")).chain([format!("{pre}.ok"), format!("{pre}.cancel")]) {
            assert!(d.has(&id), "{id}");
        }
        d.click(&format!("{pre}.cancel"));
        assert!(!d.dialog_open());
    }
    let undo0 = d.app().session.history.undo.len();
    d.menu("sequence.autoChapters");
    d.ok("ui.set", json!({"menuDialog": {"minSeconds": 1.0}}));
    d.click("autoChapters.ok");
    assert!(!d.dialog_open(), "{:?}", d.app().ui.status);
    assert_eq!(d.app().session.history.undo.len(), undo0 + 1);
    assert!(d.app().session.active_sequence().unwrap().markers.iter().any(|m| m.kind == filmcraft_project::MarkerKind::Chapter));

    // the opening hook from its dialog: the sequence grows by the hook, one undo step
    let dur0 = d.app().session.active_sequence().unwrap().duration();
    let undo0 = d.app().session.history.undo.len();
    d.menu("sequence.addHook");
    d.ok("ui.set", json!({"menuDialog": {"seconds": 2.0}}));
    d.click("addHook.ok");
    assert!(!d.dialog_open(), "{:?}", d.app().ui.status);
    let grown = d.app().session.active_sequence().unwrap().duration() - dur0;
    assert!((grown.seconds() - 2.0).abs() < 0.1, "{}", grown.seconds());
    assert_eq!(d.app().session.history.undo.len(), undo0 + 1);

    // Add Reaction Effects: the dialog runs the command (no moment in a silent demo clip is fine)
    let undo0 = d.app().session.history.undo.len();
    d.menu("sequence.addReactions");
    d.ok("ui.set", json!({"menuDialog": {"sfx": false, "zoomScale": 130.0}}));
    d.click("addReactions.ok");
    assert!(!d.dialog_open(), "{:?}", d.app().ui.status);
    assert!(d.app().session.history.undo.len() <= undo0 + 1);

    // Caption Colours by Speaker is there once the sequence has captions
    d.app().session.execute("captions.newTrack", json!({})).unwrap();
    let found = d.ok("ui.menu.list", json!({}));
    assert!(found.as_array().unwrap().iter().any(|m| m["id"] == "captions.styleBySpeaker"));
    assert_eq!(d.menu("captions.styleBySpeaker")["dialog"], "styleBySpeaker");
    for id in ["styleBySpeaker.colors", "styleBySpeaker.sides", "styleBySpeaker.ok"] {
        assert!(d.has(id), "{id}");
    }
    d.click("styleBySpeaker.ok");
    assert!(!d.dialog_open(), "{:?}", d.app().ui.status);
    let st = &d.app().session.active_sequence().unwrap().caption_tracks[0].style;
    assert!(st.speaker_colors && st.speaker_sides);
}

/// A translation server that answers every request with the same words.
struct EchoServer;

impl filmcraft_engine::translate::HttpJson for EchoServer {
    fn post_json(&self, _url: &str, body: &Value, _t: std::time::Duration) -> Result<Value, filmcraft_engine::translate::HttpFail> {
        let n = body["q"].as_array().map_or(0, Vec::len);
        Ok(json!({"translatedText": (0..n).map(|i| format!("Translated {i}")).collect::<Vec<_>>()}))
    }
}

/// Sequence ▸ Transcript ▸ Translate Captions… and Export All Captions…: the dialogs, their
/// automation ids, one undo step, the status line and the files.
#[test]
fn translate_and_export_caption_dialogs() {
    let mut d = Driver::new();
    // the items are there once the sequence has captions
    let menus = d.ok("ui.menu.list", json!({}));
    let item = |menus: &Value, id: &str| menus.as_array().unwrap().iter().find(|m| m["id"] == id).cloned();
    assert!(item(&menus, "captions.translate").is_none_or(|m| m["enabled"] == false), "nothing to translate yet");
    for (t, text) in [(1.0, "こんにちは"), (4.0, "ありがとう")] {
        d.exec("captions.add", json!({"seconds": t, "text": text, "durationSeconds": 2.0}));
    }
    d.exec("captions.setTrack", json!({"track": "C1", "language": "ja", "name": "Japanese"}));
    d.app().session.http_json = Some(std::sync::Arc::new(EchoServer));
    let menus = d.ok("ui.menu.list", json!({}));
    let m = item(&menus, "captions.translate").expect("in the menu");
    assert_eq!((m["path"].clone(), m["label"].clone()), (json!(["Sequence", "Transcript"]), json!("Translate Captions…")));
    assert_eq!(item(&menus, "captions.exportAll").unwrap()["label"], "Export All Captions…");

    assert_eq!(d.menu("captions.translate")["dialog"], "translateCaptions");
    for id in ["language", "engine", "url", "wrap", "maxChars", "ok", "cancel"] {
        assert!(d.has(&format!("translateCaptions.{id}")), "{id}");
    }
    d.click("translateCaptions.cancel");
    assert!(!d.dialog_open());

    let undo0 = d.app().session.history.undo.len();
    d.menu("captions.translate");
    d.ok("ui.set", json!({"menuDialog": {"language": "ko", "engine": "libretranslate", "wrap": true, "maxChars": 20.0}}));
    d.click("translateCaptions.ok");
    assert!(!d.dialog_open(), "{:?}", d.app().ui.extras.dialog);
    assert_eq!(d.app().session.history.undo.len(), undo0 + 1);
    let q = d.app().session.active_sequence().unwrap();
    assert_eq!((q.caption_tracks[0].name.as_str(), q.caption_tracks[0].language.as_str()), ("한국어", "ko"));
    assert_eq!(q.caption_tracks[0].captions[1].text, "Translated 1");
    assert!(d.app().ui.status.contains("한국어"), "{:?}", d.app().ui.status);
    // an unreachable server keeps the dialog open with the message
    d.app().session.http_json = None;
    d.menu("captions.translate");
    d.ok("ui.set", json!({"menuDialog": {"language": "fr", "engine": "ollama", "url": "http://127.0.0.1:9"}}));
    d.click("translateCaptions.ok");
    assert!(d.dialog_open());
    assert!(d.app().ui.extras.dialog.as_ref().unwrap().error.contains("Ollama"), "{:?}", d.app().ui.extras.dialog);
    assert_eq!(d.app().session.history.undo.len(), undo0 + 1, "nothing changed");
    d.click("translateCaptions.cancel");

    // Export All Captions…
    assert_eq!(d.menu("captions.exportAll")["dialog"], "exportAllCaptions");
    for id in ["dir", "dir.browse", "format.srt", "format.vtt", "ok", "cancel"] {
        assert!(d.has(&format!("exportAllCaptions.{id}")), "{id}");
    }
    let dir = std::env::temp_dir().join(format!("fc-export-all-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    d.click("exportAllCaptions.ok");
    assert!(d.dialog_open(), "a folder is needed");
    d.ok("ui.set", json!({"menuDialog": {"dir": dir.to_string_lossy(), "format": "vtt"}}));
    d.click("exportAllCaptions.ok");
    assert!(!d.dialog_open(), "{:?}", d.app().ui.status);
    let mut names: Vec<String> = std::fs::read_dir(&dir).unwrap().map(|e| e.unwrap().file_name().to_string_lossy().into_owned()).collect();
    names.sort();
    assert_eq!(names.len(), 2, "{names:?}");
    assert!(names.iter().any(|n| n.ends_with(".ja.vtt")) && names.iter().any(|n| n.ends_with(".ko.vtt")), "{names:?}");

    // Auto Edit's "Translate the captions" and its languages
    let q = filmcraft_ui_egui::panels::menu_dialogs::auto_edit_params(&json!({"translate": true, "translateLanguages": "en, ko、zh-Hans"}));
    assert_eq!(q["translate"], json!(["en", "ko", "zh-Hans"]));
    let q = filmcraft_ui_egui::panels::menu_dialogs::auto_edit_params(&json!({"translate": true, "translateLanguages": "  "}));
    assert!(q.get("translate").is_none(), "{q}");
    let q = filmcraft_ui_egui::panels::menu_dialogs::auto_edit_params(&json!({"translate": false, "translateLanguages": "en"}));
    assert!(q.get("translate").is_none(), "{q}");
    d.menu("sequence.autoEdit");
    for id in ["captions", "translate"] {
        assert!(d.has(&format!("autoEdit.{id}")), "{id}");
    }
    d.ok("ui.set", json!({"menuDialog": {"translate": true}}));
    d.frames(2);
    assert!(d.has("autoEdit.translateLanguages"));
    d.click("autoEdit.cancel");
}

/// File ▸ Export ▸ Export for Platforms… and Sequence ▸ Write Video Description…: their dialogs,
/// the sites ticked, and the description written from the dialog.
#[test]
fn publishing_dialogs() {
    let mut d = Driver::new();
    let menus = d.ok("ui.menu.list", json!({}));
    let find = |id: &str| menus.as_array().unwrap().iter().find(|m| m["id"] == id).cloned().unwrap_or_else(|| panic!("{id} not in menus"));
    assert_eq!(find("export.forPlatforms")["path"], json!(["File", "Export"]));
    assert_eq!(find("export.forPlatforms")["label"], "Export for Platforms…");
    assert_eq!(find("sequence.writeDescription")["path"], json!(["Sequence"]));
    assert_eq!(d.menu("export.forPlatforms")["dialog"], "exportForPlatforms");
    for k in ["youtube", "shorts", "tiktok", "instagramReels", "instagramFeed", "x", "dir", "dir.browse", "name", "thumbnails", "ok", "cancel"] {
        let id = format!("exportForPlatforms.{k}");
        assert!(d.has(&id), "{id}");
    }
    // no site ticked: the dialog stays open with a message and nothing is exported
    for k in ["youtube", "shorts"] {
        d.click(&format!("exportForPlatforms.{k}"));
    }
    let jobs0 = d.app().session.jobs.len();
    d.click("exportForPlatforms.ok");
    assert!(d.dialog_open(), "needs a site");
    assert_eq!(d.app().session.jobs.len(), jobs0);
    d.click("exportForPlatforms.cancel");
    assert!(!d.dialog_open());
    assert_eq!(filmcraft_ui_egui::panels::menu_dialogs::export_targets(&json!({"x": true, "youtube": true, "tiktok": false}), ""), ["youtube", "x"]);
    assert_eq!(filmcraft_ui_egui::panels::menu_dialogs::export_targets(&json!({"export_shorts": true}), "export_"), ["shorts"]);

    assert_eq!(d.menu("sequence.writeDescription")["dialog"], "writeDescription");
    for k in ["title", "summary", "maxSummary", "chapters", "credits", "hashtags", "path", "ok", "cancel"] {
        let id = format!("writeDescription.{k}");
        assert!(d.has(&id), "{id}");
    }
    let dir = std::env::temp_dir().join(format!("filmcraft-menus-desc-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let file = dir.join("description.txt");
    d.ok("ui.set", json!({"menuDialog": {"path": file.to_string_lossy(), "title": "My video", "chapters": false}}));
    d.click("writeDescription.ok");
    assert!(!d.dialog_open(), "{:?}", d.app().ui.status);
    assert!(std::fs::read_to_string(&file).unwrap().starts_with("My video\n"));
    let _ = std::fs::remove_dir_all(&dir);

    // Auto Edit: the two new check boxes, and the sites that go with Export
    assert_eq!(d.menu("sequence.autoEdit")["dialog"], "autoEdit");
    for id in ["autoEdit.description", "autoEdit.export"] {
        assert!(d.has(id), "{id}");
    }
    assert!(!d.has("autoEdit.export_youtube"));
    // set rather than clicked: the box sits below the fold of the dialog's scroll area
    d.ok("ui.set", json!({"menuDialog": {"export": true}}));
    d.frames(2);
    for id in ["autoEdit.export_youtube", "autoEdit.export_shorts", "autoEdit.export_x"] {
        assert!(d.has(id), "{id}");
    }
    d.click("autoEdit.cancel");
    let q =
        filmcraft_ui_egui::panels::menu_dialogs::auto_edit_params(&json!({"description": true, "export": true, "export_youtube": true, "export_tiktok": true}));
    assert_eq!((q["description"].clone(), q["export"].clone()), (json!(true), json!(["youtube", "tiktok"])));
    let q = filmcraft_ui_egui::panels::menu_dialogs::auto_edit_params(&json!({"export": true}));
    assert!(q.get("export").is_none() && q.get("description").is_none(), "{q}");
}

/// Auto Edit "my settings": saving the dialog's fields under a name and choosing it again puts the
/// same values back; deleting removes it; the end screen check box is a parameter.
#[test]
fn auto_edit_saved_settings_round_trip() {
    let mut d = Driver::new();
    d.menu("sequence.autoEdit");
    for id in ["autoEdit.preset", "autoEdit.presetName", "autoEdit.savePreset", "autoEdit.deletePreset", "autoEdit.endScreen"] {
        assert!(d.has(id), "{id}");
    }
    let fields = |d: &mut Driver| d.app().ui.extras.dialog.as_ref().unwrap().params.clone();
    // saving without a name is refused
    d.click("autoEdit.savePreset");
    assert!(!d.app().ui.extras.dialog.as_ref().unwrap().error.is_empty());
    assert!(d.app().session.auto_edit_presets.user.is_empty());

    d.ok(
        "ui.set",
        json!({"menuDialog": {"presetName": "  Cooking weekly ", "style": "cooking", "order": "name", "music": "D:/music", "endScreen": true, "zoomCuts": false,
                              "hook": true, "hookSeconds": 7.0, "shorts": true, "shortsCount": 2.0, "karaoke": true, "language": "ja", "vertical": "9:16",
                              "broll": "D:/b roll", "removeSilence": false, "mediaText": "a.mov", "items": [3]}}),
    );
    let before = fields(&mut d);
    d.click("autoEdit.savePreset");
    assert!(d.app().ui.extras.dialog.as_ref().unwrap().error.is_empty(), "{:?}", d.app().ui.extras.dialog);
    let saved = d.app().session.auto_edit_presets.find("Cooking weekly").cloned().expect("saved under the trimmed name");
    assert_eq!(saved.params["style"], "cooking");
    assert_eq!(saved.params["endScreen"], true);
    assert_eq!(saved.params["hook"], 7.0);
    // the footage of this one video is not part of it
    assert!(saved.params.get("media").is_none() && saved.params.get("items").is_none(), "{}", saved.params);
    assert_eq!(fields(&mut d)["preset"], "Cooking weekly");

    // other values, then the saved setting chosen again
    d.ok(
        "ui.set",
        json!({"menuDialog": {"preset": "", "presetApplied": "", "style": "game", "order": "captured", "music": "", "endScreen": false, "zoomCuts": true, "hook": false,
                              "shorts": false, "karaoke": false, "language": "auto", "vertical": "off", "broll": "", "removeSilence": true}}),
    );
    d.frames(2);
    assert_eq!(fields(&mut d)["style"], "game");
    d.ok("ui.set", json!({"menuDialog": {"preset": "Cooking weekly"}}));
    d.frames(2);
    let after = fields(&mut d);
    for k in [
        "style",
        "order",
        "music",
        "endScreen",
        "zoomCuts",
        "hook",
        "hookSeconds",
        "shorts",
        "shortsCount",
        "karaoke",
        "language",
        "vertical",
        "broll",
        "removeSilence",
    ] {
        assert_eq!(after[k], before[k], "{k}");
    }
    // the footage typed into the dialog stays
    assert_eq!((after["mediaText"].clone(), after["items"].clone()), (json!("a.mov"), json!([3])));
    assert_eq!(after["presetName"], "Cooking weekly");
    // and what the engine would run is what was saved
    let q = filmcraft_ui_egui::panels::menu_dialogs::auto_edit_params(&after);
    for k in ["style", "order", "music", "endScreen", "zoomCuts", "hook", "shorts", "karaoke", "language", "vertical", "broll", "removeSilence"] {
        assert_eq!(q[k], saved.params[k], "{k}: {q}");
    }

    // delete
    d.click("autoEdit.deletePreset");
    assert!(d.app().session.auto_edit_presets.user.is_empty());
    assert_eq!(fields(&mut d)["preset"], "");
    d.click("autoEdit.cancel");
    assert!(!d.dialog_open());
}

#[test]
fn auto_edit_fields_are_the_inverse_of_the_parameters() {
    use filmcraft_ui_egui::panels::menu_dialogs::{auto_edit_fields, auto_edit_params};
    // every field set to something other than its default survives fields -> params -> fields
    let fields = json!({
        "style": "travel", "order": "given", "removeSilence": false, "transcribe": false, "language": "en", "captions": false, "transitions": false, "look": false,
        "music": "D:/m", "duck": false, "narration": "こんにちは", "vertical": "4:5", "cover": true, "coverTitle": "Title", "zoomCuts": false, "chapters": true,
        "highlight": true, "highlightSeconds": 60.0, "karaoke": true, "speakerCaptions": false, "hook": true, "hookSeconds": 9.0, "broll": "D:/b",
        "shorts": true, "shortsCount": 4.0, "thumbnails": true, "thumbnailsCount": 2.0, "endScreen": true, "endScreenOptions": null, "extra": {},
    });
    // the fields of retakes, multi-camera, reactions, translation and publishing
    let more = json!({
        "retakes": false, "multicam": true, "reactions": true, "sfxFolder": "D:/s", "translate": true, "translateLanguages": "en, ko",
        "description": true, "export": true, "export_youtube": false, "export_shorts": true, "export_tiktok": true,
        "export_instagramReels": false, "export_instagramFeed": false, "export_x": false,
    });
    let mut fields = fields;
    fields.as_object_mut().unwrap().extend(more.as_object().unwrap().clone());
    let params = auto_edit_params(&fields);
    assert_eq!(auto_edit_fields(&params), fields, "{params}");
    // the defaults too (an empty setting is the dialog's defaults)
    let defaults = auto_edit_fields(&json!({}));
    assert_eq!(defaults["style"], "talk");
    assert_eq!(
        (defaults["removeSilence"].clone(), defaults["zoomCuts"].clone(), defaults["endScreen"].clone(), defaults["vertical"].clone()),
        (json!(true), json!(true), json!(false), json!("off"))
    );
    // parameters from the API without a field are kept and passed on again
    let from_api = json!({"style": "variety", "voice": "alice", "thresholdDb": -35.0, "endScreen": {"seconds": 12, "layout": "oneVideo"}, "highlight": 30});
    let f = auto_edit_fields(&from_api);
    assert_eq!(f["extra"], json!({"voice": "alice", "thresholdDb": -35.0}));
    assert_eq!((f["endScreen"].clone(), f["highlight"].clone(), f["highlightSeconds"].clone()), (json!(true), json!(true), json!(30.0)));
    let q = auto_edit_params(&f);
    assert_eq!(q["voice"], "alice");
    assert_eq!(q["thresholdDb"], -35.0);
    assert_eq!(q["endScreen"], json!({"seconds": 12, "layout": "oneVideo"}));
    assert_eq!(q["highlight"], 30.0);
    // hostile values do not panic
    for bad in [json!(null), json!(5), json!([1]), json!({"style": 5, "hook": "x", "shorts": f64::MAX, "highlight": -1.0, "vertical": 3, "endScreen": 7})] {
        let _ = auto_edit_params(&auto_edit_fields(&bad));
    }
}
