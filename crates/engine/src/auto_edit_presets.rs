//! Saved Auto Edit settings ("my settings"): the options of Sequence ▸ Auto Edit kept under a name,
//! so the next video is one click away.
//!
//! | command | what it does |
//! |---|---|
//! | `autoEdit.presets.list` | the saved settings with their parameters |
//! | `autoEdit.presets.save` | `name` + `params` (an existing name is replaced) |
//! | `autoEdit.presets.delete` | by `name` |
//! | `autoEdit.presets.rename` | `name` → `newName` |
//! | `autoEdit.presets.export` / `.import` | a `.json` file of settings, for another machine |
//!
//! Only the known `sequence.autoEdit` parameters are stored (the list is read from the command's own
//! parameter schema, so new options are covered without a second list). `media`, `items` and
//! `project` belong to one video and are dropped, and so is `preset`. `sequence.autoEdit {preset:
//! "name", …}` uses a saved setting as the defaults; parameters given with it win.
//!
//! The library persists in `<data dir>/auto-edit-presets.json`:
//! `{"format":"filmcraft.auto-edit-presets","version":1,"presets":[{"name":…,"params":{…}}]}`.
//! Limits: 200 settings, 64 KiB each, names of 1–80 characters.

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

use crate::commands::{CommandSpec, always, bad, str_p};
use crate::{EngineError, Result, Session};

pub const FILE_FORMAT: &str = "filmcraft.auto-edit-presets";
const LIBRARY_FILE: &str = "auto-edit-presets.json";
const AUTO_EDIT: &str = "sequence.autoEdit";
/// Most saved settings.
pub const MAX_PRESETS: usize = 200;
/// Largest stored parameter set (serialized).
pub const MAX_PRESET_BYTES: usize = 64 * 1024;
/// Longest name, in characters.
pub const MAX_NAME_CHARS: usize = 80;
/// Largest settings file read.
const MAX_FILE_BYTES: u64 = 32 << 20;
/// Parameters that belong to one video (or to this mechanism) and are never stored.
const NOT_STORED: [&str; 4] = ["media", "items", "project", "preset"];

/// One saved setting.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct SavedPreset {
    pub name: String,
    pub params: Value,
}

#[derive(Serialize, Deserialize)]
struct PresetFile {
    format: String,
    version: u32,
    presets: Vec<SavedPreset>,
}

/// The saved settings (+ where they persist).
#[derive(Default)]
pub struct AutoEditPresets {
    pub user: Vec<SavedPreset>,
    dir: Option<PathBuf>,
}

impl AutoEditPresets {
    /// Persist in `data_dir` and load what is there. A damaged file is reported (and left alone
    /// until the next save) instead of failing.
    pub fn set_dir(&mut self, data_dir: &Path) -> Option<String> {
        self.dir = Some(data_dir.to_path_buf());
        let path = data_dir.join(LIBRARY_FILE);
        match std::fs::read(&path) {
            Ok(bytes) => match parse_file(&bytes) {
                Ok(p) => {
                    self.user = p;
                    None
                }
                Err(e) => {
                    log::warn!("{}: {e}", path.display());
                    Some(format!("{}: {e}", path.display()))
                }
            },
            Err(_) => None,
        }
    }

    pub fn find(&self, name: &str) -> Option<&SavedPreset> {
        self.user.iter().find(|p| p.name == name)
    }

    fn persist(&self) -> Result<()> {
        let Some(d) = &self.dir else { return Ok(()) };
        let _ = std::fs::create_dir_all(d);
        filmcraft_format::atomic_write(&d.join(LIBRARY_FILE), &file_bytes(&self.user)).map_err(|e| EngineError::Other(format!("auto-edit-presets.json: {e}")))
    }
}

fn file_bytes(presets: &[SavedPreset]) -> Vec<u8> {
    let f = PresetFile { format: FILE_FORMAT.into(), version: 1, presets: presets.to_vec() };
    serde_json::to_vec_pretty(&f).unwrap_or_default()
}

fn parse_file(bytes: &[u8]) -> std::result::Result<Vec<SavedPreset>, String> {
    let f: PresetFile = serde_json::from_slice(bytes).map_err(|e| format!("not an Auto Edit settings file: {e}"))?;
    if f.format != FILE_FORMAT {
        return Err(format!("not an Auto Edit settings file (format `{}`)", f.format));
    }
    if f.version > 1 {
        return Err(format!("settings file version {} is newer than this build reads (1)", f.version));
    }
    if f.presets.len() > MAX_PRESETS {
        return Err(format!("too many settings in the file ({}, at most {MAX_PRESETS})", f.presets.len()));
    }
    let mut out: Vec<SavedPreset> = Vec::with_capacity(f.presets.len());
    for p in f.presets {
        let name = check_name(&p.name, "file").map_err(|e| e.to_string())?;
        let params = clean_params(&p.params, "file").map_err(|e| e.to_string())?;
        out.retain(|x| x.name != name);
        out.push(SavedPreset { name, params });
    }
    Ok(out)
}

// ---------------------------------------------------------------- the known parameters

/// The top-level parameter names of a schema string such as `{"a":int?,"b":{"c":str}|bool}`.
fn schema_keys(schema: &str) -> Vec<String> {
    let chars: Vec<char> = schema.chars().collect();
    let mut keys = Vec::new();
    let (mut depth, mut i) = (0i32, 0usize);
    while let Some(&c) = chars.get(i) {
        match c {
            '{' | '[' => depth += 1,
            '}' | ']' => depth -= 1,
            '"' => {
                let start = i + 1;
                let mut j = start;
                while chars.get(j).is_some_and(|&x| x != '"') {
                    j += 1;
                }
                if depth == 1
                    && chars.get(j + 1) == Some(&':')
                    && let Some(word) = chars.get(start..j)
                    && !word.is_empty()
                    && word.iter().all(|c| c.is_ascii_alphanumeric() || *c == '_')
                {
                    keys.push(word.iter().collect());
                }
                i = j;
            }
            _ => {}
        }
        i += 1;
    }
    keys
}

/// The `sequence.autoEdit` parameters a saved setting may hold.
pub fn stored_keys() -> &'static [String] {
    static KEYS: OnceLock<Vec<String>> = OnceLock::new();
    KEYS.get_or_init(|| {
        let schema = crate::auto_edit::commands().into_iter().find(|c| c.id == AUTO_EDIT).map(|c| c.params).unwrap_or("{}");
        schema_keys(schema).into_iter().filter(|k| !NOT_STORED.contains(&k.as_str())).collect()
    })
}

fn check_name(name: &str, cmd: &str) -> Result<String> {
    let name = name.trim();
    let n = name.chars().count();
    if n == 0 || n > MAX_NAME_CHARS {
        return Err(bad(cmd, format!("a name has 1 to {MAX_NAME_CHARS} characters")));
    }
    if name.chars().any(char::is_control) {
        return Err(bad(cmd, "a name cannot hold control characters"));
    }
    Ok(name.to_string())
}

/// `params` reduced to the known parameters, refused when it is not an object, names an unknown
/// style or is too big.
pub fn clean_params(params: &Value, cmd: &str) -> Result<Value> {
    let o = params.as_object().ok_or_else(|| bad(cmd, "`params` must be an object of Auto Edit parameters"))?;
    let mut out = Map::new();
    for k in stored_keys() {
        if let Some(v) = o.get(k) {
            out.insert(k.clone(), v.clone());
        }
    }
    if let Some(st) = out.get("style") {
        match st.as_str() {
            Some(id) if crate::auto_edit::style(id).is_some() => {}
            _ => return Err(bad(cmd, "`style` is not one of the Auto Edit styles")),
        }
    }
    let size = serde_json::to_vec(&out).map(|b| b.len()).unwrap_or(usize::MAX);
    if size > MAX_PRESET_BYTES {
        return Err(bad(cmd, format!("the settings are too big ({size} bytes, at most {MAX_PRESET_BYTES})")));
    }
    Ok(Value::Object(out))
}

/// `sequence.autoEdit` parameters with `preset` resolved: the saved setting's values are the
/// defaults, parameters given next to `preset` win. Without `preset`, `p` as it is.
pub fn resolve(s: &Session, p: &Value) -> Result<Value> {
    let name = match p.get("preset") {
        None | Some(Value::Null) => return Ok(p.clone()),
        Some(Value::String(n)) if !n.trim().is_empty() => n.trim(),
        Some(_) => return Err(bad(AUTO_EDIT, "`preset` must be the name of a saved Auto Edit setting")),
    };
    let saved = s.auto_edit_presets.find(name).ok_or_else(|| bad(AUTO_EDIT, format!("no saved Auto Edit setting `{name}` (see autoEdit.presets.list)")))?;
    let mut merged = saved.params.as_object().cloned().unwrap_or_default();
    if let Some(o) = p.as_object() {
        for (k, v) in o.iter().filter(|(k, _)| k.as_str() != "preset") {
            merged.insert(k.clone(), v.clone());
        }
    }
    Ok(Value::Object(merged))
}

// ---------------------------------------------------------------- commands

pub(crate) fn commands() -> Vec<CommandSpec> {
    fn spec(id: &'static str, label: &'static str, params: &'static str, run: fn(&mut Session, &Value) -> Result<Value>, journal: bool) -> CommandSpec {
        CommandSpec { id, label, menu: &[], shortcut: None, params, enabled: always, run, journal }
    }
    vec![
        spec("autoEdit.presets.list", "List Saved Auto Edit Settings", "{}", list, false),
        spec("autoEdit.presets.save", "Save Auto Edit Settings", r#"{"name":str,"params":{sequence.autoEdit parameters}}"#, save, true),
        spec("autoEdit.presets.delete", "Delete Saved Auto Edit Settings", r#"{"name":str}"#, delete, true),
        spec("autoEdit.presets.rename", "Rename Saved Auto Edit Settings", r#"{"name":str,"newName":str}"#, rename, true),
        spec("autoEdit.presets.export", "Export Saved Auto Edit Settings", r#"{"path":str,"names":[str]?}"#, export, false),
        spec("autoEdit.presets.import", "Import Saved Auto Edit Settings", r#"{"path":str}"#, import, true),
    ]
}

fn preset_json(p: &SavedPreset) -> Value {
    json!({"name": p.name, "params": p.params})
}

fn list(s: &mut Session, _: &Value) -> Result<Value> {
    Ok(json!({"presets": s.auto_edit_presets.user.iter().map(preset_json).collect::<Vec<_>>(), "count": s.auto_edit_presets.user.len(), "max": MAX_PRESETS}))
}

fn save(s: &mut Session, p: &Value) -> Result<Value> {
    const CMD: &str = "autoEdit.presets.save";
    let name = check_name(str_p(p, "name").ok_or_else(|| bad(CMD, "need a `name`"))?, CMD)?;
    let params = clean_params(p.get("params").ok_or_else(|| bad(CMD, "need `params`"))?, CMD)?;
    let lib = &mut s.auto_edit_presets;
    let old = lib.user.clone();
    let full = lib.user.len() >= MAX_PRESETS;
    match lib.user.iter_mut().find(|x| x.name == name) {
        Some(x) => x.params = params.clone(),
        None if full => return Err(bad(CMD, format!("there are already {MAX_PRESETS} saved settings; delete one first"))),
        None => lib.user.push(SavedPreset { name: name.clone(), params: params.clone() }),
    }
    if let Err(e) = lib.persist() {
        lib.user = old;
        return Err(e);
    }
    Ok(json!({"name": name, "params": params, "count": lib.user.len()}))
}

fn delete(s: &mut Session, p: &Value) -> Result<Value> {
    const CMD: &str = "autoEdit.presets.delete";
    let name = str_p(p, "name").map(str::trim).ok_or_else(|| bad(CMD, "need `name`"))?;
    let lib = &mut s.auto_edit_presets;
    let old = lib.user.clone();
    lib.user.retain(|x| x.name != name);
    if lib.user.len() == old.len() {
        return Err(bad(CMD, format!("no saved Auto Edit setting `{name}`")));
    }
    if let Err(e) = lib.persist() {
        lib.user = old;
        return Err(e);
    }
    Ok(json!({"deleted": name, "count": lib.user.len()}))
}

fn rename(s: &mut Session, p: &Value) -> Result<Value> {
    const CMD: &str = "autoEdit.presets.rename";
    let name = str_p(p, "name").map(str::trim).ok_or_else(|| bad(CMD, "need `name`"))?;
    let to = check_name(str_p(p, "newName").ok_or_else(|| bad(CMD, "need `newName`"))?, CMD)?;
    let lib = &mut s.auto_edit_presets;
    if to != name && lib.user.iter().any(|x| x.name == to) {
        return Err(bad(CMD, format!("a saved setting named `{to}` exists")));
    }
    let old = lib.user.clone();
    lib.user.iter_mut().find(|x| x.name == name).ok_or_else(|| bad(CMD, format!("no saved Auto Edit setting `{name}`")))?.name = to.clone();
    if let Err(e) = lib.persist() {
        lib.user = old;
        return Err(e);
    }
    Ok(json!({"name": to}))
}

fn export(s: &mut Session, p: &Value) -> Result<Value> {
    const CMD: &str = "autoEdit.presets.export";
    let path = str_p(p, "path").filter(|x| !x.trim().is_empty()).ok_or_else(|| bad(CMD, "need `path`"))?;
    let chosen: Vec<SavedPreset> = match p.get("names") {
        None | Some(Value::Null) => s.auto_edit_presets.user.clone(),
        Some(Value::Array(a)) => {
            let mut v = Vec::new();
            for n in a {
                let n = n.as_str().ok_or_else(|| bad(CMD, "`names` must be a list of names"))?;
                v.push(s.auto_edit_presets.find(n.trim()).cloned().ok_or_else(|| bad(CMD, format!("no saved Auto Edit setting `{n}`")))?);
            }
            v
        }
        Some(_) => return Err(bad(CMD, "`names` must be a list of names")),
    };
    if chosen.is_empty() {
        return Err(bad(CMD, "no saved settings to export"));
    }
    filmcraft_format::atomic_write(Path::new(path), &file_bytes(&chosen)).map_err(|e| EngineError::Other(format!("{path}: {e}")))?;
    Ok(json!({"path": path, "count": chosen.len()}))
}

fn import(s: &mut Session, p: &Value) -> Result<Value> {
    const CMD: &str = "autoEdit.presets.import";
    let path = str_p(p, "path").filter(|x| !x.trim().is_empty()).ok_or_else(|| bad(CMD, "need `path`"))?;
    let len = std::fs::metadata(path).map_err(|e| EngineError::Other(format!("{path}: {e}")))?.len();
    if len > MAX_FILE_BYTES {
        return Err(bad(CMD, format!("{path} is too big to be a settings file")));
    }
    let bytes = std::fs::read(path).map_err(|e| EngineError::Other(format!("{path}: {e}")))?;
    let presets = parse_file(&bytes).map_err(|e| EngineError::Other(format!("{path}: {e}")))?;
    let lib = &mut s.auto_edit_presets;
    let old = lib.user.clone();
    let names: Vec<String> = presets.iter().map(|x| x.name.clone()).collect();
    for pr in presets {
        let full = lib.user.len() >= MAX_PRESETS;
        match lib.user.iter_mut().find(|x| x.name == pr.name) {
            Some(x) => x.params = pr.params,
            None if full => {
                lib.user = old;
                return Err(bad(CMD, format!("importing would exceed {MAX_PRESETS} saved settings")));
            }
            None => lib.user.push(pr),
        }
    }
    if let Err(e) = lib.persist() {
        lib.user = old;
        return Err(e);
    }
    Ok(json!({"imported": names, "count": lib.user.len()}))
}
