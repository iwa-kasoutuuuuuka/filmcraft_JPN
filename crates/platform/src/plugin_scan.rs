//! Scanning plug-ins in a helper process, and the scan cache / block list
//! (docs/adr/0002-audio-plugin-hosting.md, "Scanning in a helper process").
//!
//! Loading a plug-in runs its native code. A plug-in that crashes or hangs while it is loaded and
//! described would take FilmCraft down with it if the scan ran in FilmCraft's own process, so each
//! plug-in file is described by a short-lived helper process: FilmCraft's own executable started
//! with [`SCAN_HELPER_ARG`] (no second shipped executable). The helper prints one line,
//! `FILMCRAFT-VST3-SCAN <json>`, and exits. The parent:
//!
//! - takes the line when there is one (even if the helper then crashed while unloading);
//! - **blocks** the plug-in when the helper died without the line (a crash) or did not answer in
//!   time (it is killed): the scan carries on, the plug-in is listed as blocked, and later scans skip
//!   it until the user asks to retry (`audioPlugins.scan {"retryBlocked":true}`) or the file
//!   changes;
//! - caches the descriptions by the plug-in binary's size and modification time, so later scans
//!   load nothing for unchanged plug-ins.
//!
//! Everything here is safe code, tested on every platform; the helper's describing step is the
//! VST3 host (`vst3host`, Windows).

use std::collections::HashMap;
use std::ffi::{OsStr, OsString};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use filmcraft_audio_dsp::plugin::{self as fp, PluginDescriptor, PluginFormat, PluginParamInfo};
use serde_json::{Value, json};

/// The command-line switch that makes FilmCraft's executables run as the scan helper
/// ([`plugin_scan_helper`]).
pub const SCAN_HELPER_ARG: &str = "--vst3-scan-helper";
/// The environment variable that tells the helper which plug-in file to describe.
pub const SCAN_BUNDLE_ENV: &str = "FILMCRAFT_VST3_SCAN_BUNDLE";
/// Overrides the scan cache file (an empty value disables the cache).
pub const SCAN_CACHE_ENV: &str = "FILMCRAFT_VST3_SCAN_CACHE";
/// Overrides the per-plug-in scan timeout, in seconds.
pub const SCAN_TIMEOUT_ENV: &str = "FILMCRAFT_VST3_SCAN_TIMEOUT";
/// The helper's answer line starts with this.
const MARKER: &str = "FILMCRAFT-VST3-SCAN ";
/// Most helper output read (a plug-in that prints megabytes cannot exhaust memory).
const MAX_HELPER_OUTPUT: u64 = 8 << 20;
/// Largest cache file read.
const MAX_CACHE_FILE: u64 = 32 << 20;
/// Most cache entries kept.
const MAX_CACHE_ENTRIES: usize = 4096;
/// Longest text taken from a helper answer or the cache.
const MAX_TEXT: usize = 512;
/// Most plug-in classes taken from one file's answer.
const MAX_CLASSES: usize = 1024;
/// How long one plug-in may take to load and describe itself by default.
pub const DEFAULT_SCAN_TIMEOUT: Duration = Duration::from_secs(60);

/// How the scan helper is started: a program and its arguments (the plug-in file goes in
/// [`SCAN_BUNDLE_ENV`]).
#[derive(Clone, Debug)]
pub struct ScanHelper {
    pub program: PathBuf,
    pub args: Vec<OsString>,
    /// Extra environment for the helper.
    pub env: Vec<(OsString, OsString)>,
    /// A plug-in that takes longer is killed and blocked.
    pub timeout: Duration,
}

impl ScanHelper {
    /// This executable as the helper (`<exe> --vst3-scan-helper`): the desktop app and the CLI
    /// answer it first thing in `main` ([`plugin_scan_helper`]).
    pub fn current_exe() -> Option<ScanHelper> {
        let program = std::env::current_exe().ok()?;
        Some(ScanHelper { program, args: vec![SCAN_HELPER_ARG.into()], env: Vec::new(), timeout: scan_timeout() })
    }
}

/// The scan timeout: `$FILMCRAFT_VST3_SCAN_TIMEOUT` seconds (1…3600) or [`DEFAULT_SCAN_TIMEOUT`].
pub fn scan_timeout() -> Duration {
    std::env::var(SCAN_TIMEOUT_ENV)
        .ok()
        .and_then(|v| v.trim().parse::<u64>().ok())
        .filter(|s| (1..=3600).contains(s))
        .map_or(DEFAULT_SCAN_TIMEOUT, Duration::from_secs)
}

/// The scan cache file: `$FILMCRAFT_VST3_SCAN_CACHE` (empty: none), else
/// `%LOCALAPPDATA%\FilmCraft\Plugins\vst3-scan-cache.json` (Windows) or
/// `$XDG_CACHE_HOME` / `~/.cache` / `~/Library/Caches` `/FilmCraft/vst3-scan-cache.json`.
pub fn default_cache_file() -> Option<PathBuf> {
    if let Some(v) = std::env::var_os(SCAN_CACHE_ENV) {
        return (!v.is_empty()).then(|| PathBuf::from(v));
    }
    let env = |k: &str| std::env::var_os(k).filter(|v| !v.is_empty()).map(PathBuf::from);
    let base = if cfg!(windows) {
        env("LOCALAPPDATA").map(|d| d.join("FilmCraft").join("Plugins"))
    } else if cfg!(target_os = "macos") {
        env("HOME").map(|d| d.join("Library/Caches/FilmCraft"))
    } else {
        env("XDG_CACHE_HOME").or_else(|| env("HOME").map(|h| h.join(".cache"))).map(|d| d.join("FilmCraft"))
    };
    base.map(|d| d.join("vst3-scan-cache.json"))
}

/// What describing one plug-in file in the helper gave.
#[derive(Clone, Debug, PartialEq)]
pub enum HelperOutcome {
    /// The plug-in's effects.
    Described(Vec<PluginDescriptor>),
    /// The plug-in loaded but could not be used (an ordinary failure; tried again next scan).
    Failed(String),
    /// The helper died without answering: the plug-in crashed. It is blocked.
    Crashed(String),
    /// The helper did not answer in time and was killed. The plug-in is blocked.
    TimedOut(Duration),
    /// The helper could not be started (the caller describes in process instead).
    Unavailable(String),
}

fn text(v: &Value) -> String {
    v.as_str().unwrap_or_default().chars().take(MAX_TEXT).collect()
}

/// A plug-in description as JSON (the helper's answer and the cache).
pub fn descriptor_json(d: &PluginDescriptor) -> Value {
    json!({
        "format": d.format.id(),
        "uid": d.uid,
        "name": d.name,
        "vendor": d.vendor,
        "version": d.version,
        "categories": d.categories,
        "params": d.params.iter().take(fp::MAX_PARAMS).map(|p| json!({
            "id": p.id, "name": p.name, "units": p.units, "default": p.default, "steps": p.steps, "automatable": p.automatable,
        })).collect::<Vec<_>>(),
    })
}

/// Read [`descriptor_json`] back for plug-in file `path` (hostile: an invalid uid is `None`,
/// texts and counts are capped, values clamped).
pub fn descriptor_from_json(v: &Value, path: &Path) -> Option<PluginDescriptor> {
    let format = PluginFormat::from_id(v.get("format")?.as_str()?)?;
    let uid = text(v.get("uid")?);
    fp::parse_effect_id(&format!("{}.{uid}", format.id()))?;
    let params = v
        .get("params")
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .take(fp::MAX_PARAMS)
                .filter_map(|p| {
                    let id = u32::try_from(p.get("id")?.as_u64()?).ok()?;
                    let d = p.get("default").and_then(Value::as_f64).filter(|d| d.is_finite()).unwrap_or(0.0);
                    Some(PluginParamInfo {
                        id,
                        name: text(p.get("name").unwrap_or(&Value::Null)),
                        units: text(p.get("units").unwrap_or(&Value::Null)),
                        default: d.clamp(0.0, 1.0),
                        steps: p.get("steps").and_then(Value::as_i64).unwrap_or(0).clamp(0, i32::MAX as i64) as i32,
                        automatable: p.get("automatable").and_then(Value::as_bool).unwrap_or(false),
                    })
                })
                .collect()
        })
        .unwrap_or_default();
    let field = |k: &str| v.get(k).map(text).unwrap_or_default();
    Some(PluginDescriptor {
        format,
        uid,
        name: field("name"),
        vendor: field("vendor"),
        version: field("version"),
        categories: field("categories"),
        path: path.to_path_buf(),
        params,
    })
}

/// The helper's answer line.
pub fn helper_line(result: &Result<Vec<PluginDescriptor>, String>) -> String {
    let v = match result {
        Ok(d) => json!({"ok": d.iter().map(descriptor_json).collect::<Vec<_>>()}),
        Err(e) => json!({"error": e}),
    };
    format!("{MARKER}{v}")
}

/// The answer in a helper's output (the last marker line), for plug-in file `path`.
pub fn parse_helper_output(out: &[u8], path: &Path) -> Option<Result<Vec<PluginDescriptor>, String>> {
    let s = String::from_utf8_lossy(out);
    // the marker may follow other output on the same line (a plug-in's own prints, a test harness)
    let line = s.lines().rev().find_map(|l| l.trim_end().split_once(MARKER).map(|(_, r)| r))?;
    let v: Value = serde_json::from_str(line).ok()?;
    if let Some(e) = v.get("error") {
        return Some(Err(text(e)));
    }
    let a = v.get("ok")?.as_array()?;
    Some(Ok(a.iter().take(MAX_CLASSES).filter_map(|d| descriptor_from_json(d, path)).collect()))
}

/// Describe plug-in file `bundle` in a helper process (see the module docs).
pub fn run_scan_helper(h: &ScanHelper, bundle: &Path) -> HelperOutcome {
    let mut cmd = std::process::Command::new(&h.program);
    cmd.args(&h.args)
        .envs(h.env.iter().map(|(k, v)| (k.as_os_str(), v.as_os_str())))
        .env(SCAN_BUNDLE_ENV, bundle)
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        // CREATE_NO_WINDOW: no console flashes up for the helper
        cmd.creation_flags(0x0800_0000);
    }
    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => return HelperOutcome::Unavailable(format!("cannot start the scan helper {}: {e}", h.program.display())),
    };
    let stdout = child.stdout.take();
    let (tx, rx) = std::sync::mpsc::channel();
    // the reader is never joined: a plug-in that started a process holding the pipe open must not
    // stall the scan
    let _ = std::thread::Builder::new().name("vst3-scan-output".into()).spawn(move || {
        let mut buf = Vec::new();
        if let Some(o) = stdout {
            let _ = o.take(MAX_HELPER_OUTPUT).read_to_end(&mut buf);
        }
        let _ = tx.send(buf);
    });
    let deadline = Instant::now() + h.timeout;
    let status = loop {
        match child.try_wait() {
            Ok(Some(s)) => break Some(s),
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(10)),
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                break None;
            }
        }
    };
    let out = rx.recv_timeout(Duration::from_secs(2)).unwrap_or_default();
    match (parse_helper_output(&out, bundle), status) {
        (Some(Ok(d)), _) => HelperOutcome::Described(d),
        (Some(Err(e)), _) => HelperOutcome::Failed(e),
        (None, None) => HelperOutcome::TimedOut(h.timeout),
        (None, Some(s)) => HelperOutcome::Crashed(format!("the plug-in crashed while it was being scanned ({s})")),
    }
}

/// Answer a scan-helper invocation: when this process was started with [`SCAN_HELPER_ARG`] as its
/// first argument, describe the plug-in file named by [`SCAN_BUNDLE_ENV`], print the answer line
/// and return the exit code; otherwise `None`. Call it first thing in `main`:
///
/// ```no_run
/// if let Some(code) = filmcraft_platform::plugin_scan_helper() {
///     std::process::exit(code);
/// }
/// ```
pub fn plugin_scan_helper() -> Option<i32> {
    (std::env::args_os().nth(1).as_deref() == Some(OsStr::new(SCAN_HELPER_ARG))).then(scan_helper_main)
}

/// The helper's work (also what tests run in a child process): describe, print, return the exit
/// code (0 when an answer was printed).
pub fn scan_helper_main() -> i32 {
    let Some(bundle) = std::env::var_os(SCAN_BUNDLE_ENV).filter(|v| !v.is_empty()).map(PathBuf::from) else {
        println!("{}", helper_line(&Err(format!("no plug-in file given ({SCAN_BUNDLE_ENV})"))));
        return 2;
    };
    #[cfg(windows)]
    let r = crate::vst3host::describe_in_helper(&bundle);
    #[cfg(not(windows))]
    let r: Result<Vec<PluginDescriptor>, String> = Err(format!("{}: no VST3 host on this system yet", bundle.display()));
    println!("{}", helper_line(&r));
    use std::io::Write;
    let _ = std::io::stdout().flush();
    0
}

/// A plug-in file's identity for the cache: the binary's size and modification time.
pub fn file_stamp(binary: &Path) -> Option<String> {
    let m = std::fs::metadata(binary).ok()?;
    let t = m.modified().ok()?.duration_since(std::time::UNIX_EPOCH).ok()?;
    Some(format!("{}:{}", m.len(), t.as_nanos()))
}

/// What the cache remembers about one plug-in file.
#[derive(Clone, Debug, PartialEq)]
pub enum CachedScan {
    Described(Vec<PluginDescriptor>),
    /// Crashed or hung while being scanned (the reason).
    Blocked(String),
}

/// The scan cache and block list, keyed by plug-in file path.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct ScanCache {
    entries: HashMap<PathBuf, (String, CachedScan)>,
}

impl ScanCache {
    /// Read a cache file (a missing, oversized or damaged file is an empty cache).
    pub fn load(path: &Path) -> ScanCache {
        let Ok(f) = std::fs::File::open(path) else { return ScanCache::default() };
        let mut buf = Vec::new();
        if f.take(MAX_CACHE_FILE + 1).read_to_end(&mut buf).is_err() || buf.len() as u64 > MAX_CACHE_FILE {
            return ScanCache::default();
        }
        ScanCache::from_json(&serde_json::from_slice(&buf).unwrap_or(Value::Null))
    }

    /// The cache from its JSON form (hostile: bad entries are dropped).
    pub fn from_json(v: &Value) -> ScanCache {
        let mut c = ScanCache::default();
        if v.get("version").and_then(Value::as_u64) != Some(1) {
            return c;
        }
        for e in v.get("entries").and_then(Value::as_array).into_iter().flatten().take(MAX_CACHE_ENTRIES) {
            let (Some(path), Some(stamp)) = (e.get("path").and_then(Value::as_str), e.get("stamp").and_then(Value::as_str)) else { continue };
            let path = PathBuf::from(path);
            let entry = if let Some(why) = e.get("blocked") {
                CachedScan::Blocked(text(why))
            } else if let Some(a) = e.get("plugins").and_then(Value::as_array) {
                CachedScan::Described(a.iter().take(MAX_CLASSES).filter_map(|d| descriptor_from_json(d, &path)).collect())
            } else {
                continue;
            };
            c.entries.insert(path, (stamp.chars().take(64).collect(), entry));
        }
        c
    }

    pub fn to_json(&self) -> Value {
        let mut entries: Vec<(&PathBuf, &(String, CachedScan))> = self.entries.iter().collect();
        entries.sort_by(|a, b| a.0.cmp(b.0));
        json!({
            "version": 1,
            "entries": entries.iter().map(|(p, (stamp, e))| match e {
                CachedScan::Described(d) => json!({"path": p.to_string_lossy(), "stamp": stamp, "plugins": d.iter().map(descriptor_json).collect::<Vec<_>>()}),
                CachedScan::Blocked(why) => json!({"path": p.to_string_lossy(), "stamp": stamp, "blocked": why}),
            }).collect::<Vec<_>>(),
        })
    }

    /// Write the cache (atomically: a temporary file renamed over the old one).
    pub fn save(&self, path: &Path) -> std::io::Result<()> {
        if let Some(d) = path.parent() {
            std::fs::create_dir_all(d)?;
        }
        let tmp = path.with_extension(format!("tmp{}", std::process::id()));
        std::fs::write(&tmp, serde_json::to_vec_pretty(&self.to_json()).unwrap_or_default())?;
        std::fs::rename(&tmp, path).inspect_err(|_| {
            let _ = std::fs::remove_file(&tmp);
        })
    }

    /// The cached result for `bundle` when its stamp still matches.
    pub fn get(&self, bundle: &Path, stamp: &str) -> Option<&CachedScan> {
        self.entries.get(bundle).filter(|(s, _)| s == stamp).map(|(_, e)| e)
    }

    pub fn insert(&mut self, bundle: &Path, stamp: String, entry: CachedScan) {
        if self.entries.len() < MAX_CACHE_ENTRIES || self.entries.contains_key(bundle) {
            self.entries.insert(bundle.to_path_buf(), (stamp, entry));
        }
    }

    pub fn remove(&mut self, bundle: &Path) {
        self.entries.remove(bundle);
    }

    /// Forget plug-in files that no longer exist.
    pub fn prune_missing(&mut self) {
        self.entries.retain(|p, _| p.exists());
    }

    /// The blocked plug-in files and why.
    pub fn blocked(&self) -> Vec<(PathBuf, String)> {
        let mut v: Vec<(PathBuf, String)> =
            self.entries.iter().filter_map(|(p, (_, e))| if let CachedScan::Blocked(w) = e { Some((p.clone(), w.clone())) } else { None }).collect();
        v.sort();
        v
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn desc() -> PluginDescriptor {
        PluginDescriptor {
            format: PluginFormat::Vst3,
            uid: "6E33225254224A00AA69301AF318797D".into(),
            name: "Gain".into(),
            vendor: "V".into(),
            version: "1".into(),
            categories: "Fx".into(),
            path: PathBuf::from("x.vst3"),
            params: vec![PluginParamInfo { id: 3, name: "Gain".into(), units: "dB".into(), default: 0.25, steps: 0, automatable: true }],
        }
    }

    #[test]
    fn helper_answers_round_trip() {
        let p = PathBuf::from("x.vst3");
        let line = helper_line(&Ok(vec![desc()]));
        let out = format!("running 1 test\nnoise\n{line}\ntest ok\n");
        assert_eq!(parse_helper_output(out.as_bytes(), &p), Some(Ok(vec![desc()])));
        // after other output on the same line, as a test harness prints it
        let same_line = format!("running 1 test\ntest scan_helper_entry ... {line}\n");
        assert_eq!(parse_helper_output(same_line.as_bytes(), &p), Some(Ok(vec![desc()])));
        let e = helper_line(&Err("no factory".into()));
        assert_eq!(parse_helper_output(e.as_bytes(), &p), Some(Err("no factory".into())));
        assert_eq!(parse_helper_output(b"crash", &p), None);
        assert_eq!(parse_helper_output(b"FILMCRAFT-VST3-SCAN {broken", &p), None);
        assert_eq!(parse_helper_output(&[0xFF; 64], &p), None);
    }

    #[test]
    fn hostile_answers_are_cleaned() {
        let p = PathBuf::from("x.vst3");
        let bad = json!({"ok": [
            {"format": "vst3", "uid": "../../evil", "name": "x"},
            {"format": "vst9", "uid": "AB"},
            {"format": "vst3", "uid": "AB", "name": "n".repeat(10_000), "params": [
                {"id": -1}, {"id": 5_000_000_000u64}, {"id": 2, "default": 9.0, "steps": -4}, {"id": 3, "default": "x"}
            ]},
        ]});
        let out = format!("{MARKER}{bad}");
        let r = parse_helper_output(out.as_bytes(), &p).unwrap().unwrap();
        assert_eq!(r.len(), 1);
        assert_eq!(r[0].name.len(), MAX_TEXT);
        assert_eq!(r[0].params.len(), 2);
        assert_eq!((r[0].params[0].default, r[0].params[0].steps), (1.0, 0));
        assert_eq!(r[0].params[1].default, 0.0);
    }

    #[test]
    fn cache_round_trips_and_checks_stamps() {
        let dir = std::env::temp_dir().join(format!("filmcraft-vst3-cache-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let file = dir.join("sub").join("cache.json");
        let a = dir.join("A.vst3");
        let b = dir.join("B.vst3");
        let mut c = ScanCache::default();
        c.insert(&a, "1:2".into(), CachedScan::Described(vec![PluginDescriptor { path: a.clone(), ..desc() }]));
        c.insert(&b, "3:4".into(), CachedScan::Blocked("crashed".into()));
        c.save(&file).unwrap();
        let l = ScanCache::load(&file);
        assert_eq!(l, c);
        assert!(matches!(l.get(&a, "1:2"), Some(CachedScan::Described(d)) if d[0].path == a));
        assert!(l.get(&a, "1:3").is_none(), "a changed file is scanned again");
        assert_eq!(l.blocked(), vec![(b.clone(), "crashed".to_string())]);
        // damaged / foreign files are an empty cache
        std::fs::write(&file, b"{not json").unwrap();
        assert_eq!(ScanCache::load(&file), ScanCache::default());
        std::fs::write(&file, br#"{"version":2,"entries":[{"path":"x","stamp":"1","blocked":"y"}]}"#).unwrap();
        assert_eq!(ScanCache::load(&file), ScanCache::default());
        assert_eq!(ScanCache::load(&dir.join("missing.json")), ScanCache::default());
        // entries for files that are gone are pruned
        let mut c2 = c.clone();
        c2.prune_missing();
        assert_eq!(c2, ScanCache::default());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_missing_helper_is_unavailable() {
        let h = ScanHelper { program: PathBuf::from("/no/such/filmcraft-helper"), args: vec![], env: vec![], timeout: Duration::from_secs(1) };
        assert!(matches!(run_scan_helper(&h, Path::new("x.vst3")), HelperOutcome::Unavailable(_)));
    }

    #[test]
    fn stamps_change_with_the_file() {
        let f = std::env::temp_dir().join(format!("filmcraft-vst3-stamp-{}", std::process::id()));
        std::fs::write(&f, b"one").unwrap();
        let s1 = file_stamp(&f).unwrap();
        std::fs::write(&f, b"three").unwrap();
        assert_ne!(file_stamp(&f).unwrap(), s1);
        assert!(file_stamp(Path::new("/no/such/file")).is_none());
        let _ = std::fs::remove_file(&f);
    }
}
