//! Tests of [`crate::auto_edit_presets`]: saved Auto Edit settings (save, list, apply through
//! `sequence.autoEdit`, rename, delete, export / import, persistence, damaged files and limits).

use filmcraft_media::DemoScene;
use serde_json::{Value, json};

use super::*;
use crate::auto_edit_presets::{AutoEditPresets, MAX_NAME_CHARS, MAX_PRESETS, stored_keys};
use crate::media_test_util::{make_movie, tmp_dir};

fn names(s: &mut Session) -> Vec<String> {
    s.execute("autoEdit.presets.list", json!({})).unwrap()["presets"].as_array().unwrap().iter().map(|p| p["name"].as_str().unwrap().to_string()).collect()
}

fn movie(name: &str) -> String {
    let p = tmp_dir(name).join("a.mov");
    make_movie(&p, DemoScene::Forest, 96, 54, 48);
    p.to_string_lossy().into_owned()
}

#[test]
fn the_known_parameters_come_from_the_command_schema() {
    let keys = stored_keys();
    for k in ["style", "order", "music", "karaoke", "hook", "broll", "vertical", "thumbnails", "endScreen", "removeSilence", "zoomCuts"] {
        assert!(keys.iter().any(|x| x == k), "{k} in {keys:?}");
    }
    for k in ["media", "items", "project", "preset"] {
        assert!(!keys.iter().any(|x| x == k), "{k} is not stored");
    }
}

#[test]
fn save_list_and_apply_through_auto_edit() {
    let mut s = Session::default();
    let params = json!({"style": "game", "removeSilence": false, "transcribe": false, "captions": false, "order": "name",
                        "media": ["x.mov"], "items": [1, 2], "project": "p.fcproj", "unknown": 5, "preset": "loop"});
    let r = s.execute("autoEdit.presets.save", json!({"name": "  My Game  ", "params": params})).unwrap();
    assert_eq!(r["name"], "My Game");
    // only the known, per-style parameters are kept
    assert_eq!(r["params"], json!({"style": "game", "removeSilence": false, "transcribe": false, "captions": false, "order": "name"}));
    assert_eq!(names(&mut s), ["My Game"]);

    // the preset's style is used ...
    let a = movie("aep-apply");
    let r = s.execute("sequence.autoEdit", json!({"media": [a], "preset": "My Game"})).unwrap();
    assert_eq!(r["style"], "game", "{r}");
    assert_eq!(r["name"], "Auto Edit (Gaming)");
    assert!(r["steps"].as_array().unwrap().iter().all(|x| x["step"] != "captions"));
    // ... and a parameter given with it wins
    let r = s.execute("sequence.autoEdit", json!({"media": [a], "preset": "My Game", "style": "travel", "name": "Mine"})).unwrap();
    assert_eq!((r["style"].clone(), r["name"].clone()), (json!("travel"), json!("Mine")), "{r}");
    // an unknown name is an error, and nothing is changed
    let n0 = s.history.undo.len();
    for bad in [json!({"preset": "nope"}), json!({"preset": 3}), json!({"preset": ""})] {
        let mut q = json!({"media": [a]});
        q["preset"] = bad["preset"].clone();
        assert!(s.execute("sequence.autoEdit", q).is_err(), "{bad}");
    }
    assert_eq!(s.history.undo.len(), n0);
    // saving again under the name replaces it
    s.execute("autoEdit.presets.save", json!({"name": "My Game", "params": {"style": "cooking"}})).unwrap();
    assert_eq!(names(&mut s).len(), 1);
    let r = s.execute("sequence.autoEdit", json!({"media": [a], "preset": "My Game", "transcribe": false})).unwrap();
    assert_eq!(r["style"], "cooking");
}

#[test]
fn rename_and_delete() {
    let mut s = Session::default();
    for n in ["a", "b", "c"] {
        s.execute("autoEdit.presets.save", json!({"name": n, "params": {"style": "talk"}})).unwrap();
    }
    s.execute("autoEdit.presets.rename", json!({"name": "b", "newName": "bee"})).unwrap();
    assert_eq!(names(&mut s), ["a", "bee", "c"], "the order stays");
    assert!(s.execute("autoEdit.presets.rename", json!({"name": "a", "newName": "c"})).is_err(), "taken");
    assert!(s.execute("autoEdit.presets.rename", json!({"name": "zzz", "newName": "q"})).is_err());
    assert!(s.execute("autoEdit.presets.rename", json!({"name": "a", "newName": " "})).is_err());
    s.execute("autoEdit.presets.delete", json!({"name": "a"})).unwrap();
    assert!(s.execute("autoEdit.presets.delete", json!({"name": "a"})).is_err());
    assert_eq!(names(&mut s), ["bee", "c"]);
    assert!(s.execute("sequence.autoEdit", json!({"media": ["x.mov"], "preset": "a"})).is_err());
}

#[test]
fn export_and_import_round_trip() {
    let dir = tmp_dir("aep-export");
    let path = dir.join("settings.json").to_string_lossy().into_owned();
    let mut s = Session::default();
    s.execute("autoEdit.presets.save", json!({"name": "One", "params": {"style": "travel", "music": "D:/music", "hook": 6.0}})).unwrap();
    s.execute("autoEdit.presets.save", json!({"name": "Two", "params": {"style": "variety", "endScreen": {"seconds": 12, "layout": "oneVideo"}}})).unwrap();
    assert!(s.execute("autoEdit.presets.export", json!({"path": path, "names": ["One", "nope"]})).is_err());
    let r = s.execute("autoEdit.presets.export", json!({"path": path})).unwrap();
    assert_eq!(r["count"], 2);
    let text = std::fs::read_to_string(&path).unwrap();
    let v: Value = serde_json::from_str(&text).unwrap();
    assert_eq!((v["format"].clone(), v["version"].clone()), (json!("filmcraft.auto-edit-presets"), json!(1)));
    // only "One"
    let one = dir.join("one.json").to_string_lossy().into_owned();
    assert_eq!(s.execute("autoEdit.presets.export", json!({"path": one, "names": ["One"]})).unwrap()["count"], 1);

    let mut t = Session::default();
    t.execute("autoEdit.presets.save", json!({"name": "One", "params": {"style": "cooking"}})).unwrap();
    let r = t.execute("autoEdit.presets.import", json!({"path": path})).unwrap();
    assert_eq!(r["imported"], json!(["One", "Two"]));
    let l = t.execute("autoEdit.presets.list", json!({})).unwrap();
    let p = l["presets"].as_array().unwrap();
    assert_eq!(p.len(), 2, "an imported setting replaces the one with its name");
    assert_eq!(p[0]["params"], json!({"style": "travel", "music": "D:/music", "hook": 6.0}));
    assert_eq!(p[1]["params"]["endScreen"], json!({"seconds": 12, "layout": "oneVideo"}));
}

#[test]
fn the_library_persists_in_the_data_directory() {
    let dir = tmp_dir("aep-persist");
    let mut s = Session::default();
    assert!(s.auto_edit_presets.set_dir(&dir).is_none());
    s.execute("autoEdit.presets.save", json!({"name": "Mine", "params": {"style": "unboxing", "karaoke": true}})).unwrap();
    s.execute("autoEdit.presets.save", json!({"name": "Other", "params": {"style": "talk"}})).unwrap();
    s.execute("autoEdit.presets.rename", json!({"name": "Other", "newName": "Other 2"})).unwrap();
    let text = std::fs::read_to_string(dir.join("auto-edit-presets.json")).unwrap();
    assert!(text.contains("filmcraft.auto-edit-presets"));
    let mut lib = AutoEditPresets::default();
    assert!(lib.set_dir(&dir).is_none());
    assert_eq!(lib.user.iter().map(|p| p.name.as_str()).collect::<Vec<_>>(), ["Mine", "Other 2"]);
    s.execute("autoEdit.presets.delete", json!({"name": "Mine"})).unwrap();
    let mut lib = AutoEditPresets::default();
    lib.set_dir(&dir);
    assert_eq!(lib.user.len(), 1);
}

#[test]
fn damaged_files_are_errors_not_crashes() {
    let dir = tmp_dir("aep-corrupt");
    let mut s = Session::default();
    s.execute("autoEdit.presets.save", json!({"name": "Keep", "params": {"style": "talk"}})).unwrap();
    for (i, bytes) in [
        b"".to_vec(),
        b"not json".to_vec(),
        b"{\"format\":\"something.else\",\"version\":1,\"presets\":[]}".to_vec(),
        b"{\"format\":\"filmcraft.auto-edit-presets\",\"version\":99,\"presets\":[]}".to_vec(),
        b"{\"format\":\"filmcraft.auto-edit-presets\",\"version\":1,\"presets\":[{\"name\":\"x\",\"params\":5}]}".to_vec(),
        b"{\"format\":\"filmcraft.auto-edit-presets\",\"version\":1,\"presets\":[{\"name\":\"\",\"params\":{}}]}".to_vec(),
        b"{\"format\":\"filmcraft.auto-edit-presets\",\"version\":1,\"presets\":[{\"name\":\"x\",\"params\":{\"style\":\"nope\"}}]}".to_vec(),
        vec![0xff, 0xfe, 0x00, 0x7b],
        b"{\"format\":\"filmcraft.auto-edit-presets\",\"version\":1,\"presets\":[".to_vec(),
    ]
    .into_iter()
    .enumerate()
    {
        let f = dir.join(format!("bad{i}.json"));
        std::fs::write(&f, &bytes).unwrap();
        assert!(s.execute("autoEdit.presets.import", json!({"path": f.to_string_lossy()})).is_err(), "{i}");
        // a damaged library file at startup leaves an empty library and reports it
        let d = dir.join(format!("lib{i}"));
        std::fs::create_dir_all(&d).unwrap();
        std::fs::write(d.join("auto-edit-presets.json"), &bytes).unwrap();
        let mut lib = AutoEditPresets::default();
        assert!(lib.set_dir(&d).is_some(), "{i}");
        assert!(lib.user.is_empty());
    }
    assert!(s.execute("autoEdit.presets.import", json!({"path": dir.join("missing.json").to_string_lossy()})).is_err());
    assert!(s.execute("autoEdit.presets.import", json!({})).is_err());
    assert_eq!(names(&mut s), ["Keep"], "nothing changed");
}

#[test]
fn limits_and_hostile_parameters() {
    let mut s = Session::default();
    let ok = json!({"style": "talk"});
    assert!(s.execute("autoEdit.presets.save", json!({"name": "x".repeat(MAX_NAME_CHARS), "params": ok})).is_ok());
    for bad in [
        json!({"name": "", "params": ok}),
        json!({"name": "   ", "params": ok}),
        json!({"name": "x".repeat(MAX_NAME_CHARS + 1), "params": ok}),
        json!({"name": "a\nb", "params": ok}),
        json!({"name": 5, "params": ok}),
        json!({"name": "n"}),
        json!({"name": "n", "params": "text"}),
        json!({"name": "n", "params": [1]}),
        json!({"name": "n", "params": {"style": "nope"}}),
        json!({"name": "n", "params": {"style": 5}}),
        json!({"name": "n", "params": {"narration": "あ".repeat(40_000)}}),
    ] {
        assert!(s.execute("autoEdit.presets.save", bad.clone()).is_err(), "{}", bad.to_string().chars().take(80).collect::<String>());
    }
    // 80 Japanese characters are fine (the limit counts characters, not bytes)
    assert!(s.execute("autoEdit.presets.save", json!({"name": "あ".repeat(MAX_NAME_CHARS), "params": ok})).is_ok());
    // just under the size limit is fine
    assert!(s.execute("autoEdit.presets.save", json!({"name": "big", "params": {"narration": "a".repeat(60_000)}})).is_ok());
    // the count limit
    let mut s = Session::default();
    for i in 0..MAX_PRESETS {
        s.execute("autoEdit.presets.save", json!({"name": format!("p{i}"), "params": ok})).unwrap();
    }
    assert!(s.execute("autoEdit.presets.save", json!({"name": "one too many", "params": ok})).is_err());
    assert!(s.execute("autoEdit.presets.save", json!({"name": "p7", "params": {"style": "game"}})).is_ok(), "replacing is not adding");
    assert_eq!(names(&mut s).len(), MAX_PRESETS);
    // an import that would pass the limit changes nothing
    let dir = tmp_dir("aep-limit");
    let f = dir.join("one.json");
    std::fs::write(
        &f,
        serde_json::to_vec(&json!({"format": "filmcraft.auto-edit-presets", "version": 1, "presets": [{"name": "extra", "params": {}}]})).unwrap(),
    )
    .unwrap();
    assert!(s.execute("autoEdit.presets.import", json!({"path": f.to_string_lossy()})).is_err());
    assert_eq!(names(&mut s).len(), MAX_PRESETS);
    // a file with too many settings is refused
    let many: Vec<Value> = (0..=MAX_PRESETS).map(|i| json!({"name": format!("q{i}"), "params": {}})).collect();
    let f = dir.join("many.json");
    std::fs::write(&f, serde_json::to_vec(&json!({"format": "filmcraft.auto-edit-presets", "version": 1, "presets": many})).unwrap()).unwrap();
    assert!(Session::default().execute("autoEdit.presets.import", json!({"path": f.to_string_lossy()})).is_err());
}
