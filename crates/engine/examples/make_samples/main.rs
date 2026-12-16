//! Writes the sample data for trying FilmCraft's features (`cargo xtask samples`, docs/samples.md).
//!
//! All pictures, sounds and words are computed or written here: nothing is downloaded and no
//! third-party or game material is used. The only exception is the optional `--speech` step,
//! which asks a voice engine the user runs on their own computer.

mod media;
mod sets;
mod text;

use std::path::{Path, PathBuf};
use std::process::ExitCode;

use filmcraft_engine::Session;
use serde_json::{Value, json};

pub type Result<T> = std::result::Result<T, String>;

const MARKER: &str = "manifest.json";

type Set = (&'static str, fn(&mut Ctx) -> Result<()>);

const SETS: &[Set] = &[
    ("tutorial", sets::tutorial),
    ("silence", sets::silence),
    ("motion", sets::motion),
    ("scenes", sets::scenes),
    ("beats", sets::beats),
    ("multicam", sets::multicam),
    ("transcript", sets::transcript),
    ("graphics", sets::graphics),
    ("stills", sets::stills),
    ("proxy", sets::proxy),
    ("interchange", sets::interchange),
    ("anime", sets::anime),
];

pub struct Ctx {
    pub out: PathBuf,
    /// (path relative to `out`, the set that made it)
    files: Vec<(String, &'static str)>,
    set: &'static str,
}

impl Ctx {
    /// The absolute path of a sample file; its folder is created.
    pub fn path(&mut self, rel: &str) -> Result<String> {
        let p = self.out.join(rel);
        if let Some(dir) = p.parent() {
            std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
        }
        if !self.files.iter().any(|(f, _)| f == rel) {
            self.files.push((rel.to_string(), self.set));
        }
        Ok(p.to_string_lossy().into_owned())
    }

    pub fn write(&mut self, rel: &str, bytes: &[u8]) -> Result<String> {
        let p = self.path(rel)?;
        std::fs::write(&p, bytes).map_err(|e| format!("{p}: {e}"))?;
        Ok(p)
    }
}

pub fn exec(s: &mut Session, id: &str, params: Value) -> Result<Value> {
    s.execute(id, params).map_err(|e| format!("{id}: {e}"))
}

/// Fail with a message when a feature does not do on a sample what the sample was made for.
pub fn check(ok: bool, what: &str, got: &Value) -> Result<()> {
    if ok {
        println!("    ok: {what}");
        Ok(())
    } else {
        Err(format!("check failed: {what} (got {got})"))
    }
}

/// FNV-1a, enough to see whether two runs wrote the same bytes.
fn fnv(bytes: &[u8]) -> u64 {
    bytes.iter().fold(0xcbf2_9ce4_8422_2325, |h, b| (h ^ u64::from(*b)).wrapping_mul(0x0100_0000_01b3))
}

struct Args {
    out: PathBuf,
    only: Vec<String>,
    speech: Option<String>,
    clean: bool,
}

fn parse() -> Result<Args> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(2).unwrap_or(Path::new("."));
    let mut a = Args { out: root.join("out").join("samples"), only: Vec::new(), speech: None, clean: false };
    let mut args = std::env::args().skip(1);
    let names: Vec<&str> = SETS.iter().map(|s| s.0).collect();
    while let Some(arg) = args.next() {
        let mut value = || args.next().ok_or_else(|| format!("{arg} needs a value"));
        match arg.as_str() {
            "--out" => a.out = std::path::absolute(value()?).map_err(|e| e.to_string())?,
            "--only" => a.only = value()?.split(',').map(str::to_string).collect(),
            "--speech" => a.speech = Some(value()?),
            "--clean" => a.clean = true,
            _ => return Err(format!("usage: cargo xtask samples [--out DIR] [--only {}] [--speech voicevox|aivisspeech] [--clean]", names.join(","))),
        }
    }
    if let Some(bad) = a.only.iter().find(|o| !names.contains(&o.as_str())) {
        return Err(format!("unknown set `{bad}` (one of {})", names.join(", ")));
    }
    if let Some(e) = a.speech.as_deref().filter(|e| !matches!(*e, "voicevox" | "aivisspeech")) {
        return Err(format!("unknown speech engine `{e}` (voicevox or aivisspeech)"));
    }
    Ok(a)
}

/// Remove an earlier output folder, but only one this program wrote.
fn clean(out: &Path) -> Result<()> {
    if !out.exists() {
        return Ok(());
    }
    if !out.join(MARKER).is_file() {
        return Err(format!("--clean: {} has no {MARKER}, so it was not written by this program; not removing it", out.display()));
    }
    std::fs::remove_dir_all(out).map_err(|e| format!("{}: {e}", out.display()))
}

fn manifest(ctx: &Ctx) -> Result<()> {
    let path = ctx.out.join(MARKER);
    // keep the entries of sets that were not rebuilt (--only)
    let mut all: std::collections::BTreeMap<String, Value> = std::fs::read(&path)
        .ok()
        .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
        .and_then(|v| v["files"].as_array().cloned())
        .unwrap_or_default()
        .into_iter()
        .filter_map(|e| Some((e["path"].as_str()?.to_string(), e)))
        .collect();
    for (rel, set) in &ctx.files {
        let Ok(bytes) = std::fs::read(ctx.out.join(rel)) else { continue };
        all.insert(rel.clone(), json!({"path": rel, "set": set, "bytes": bytes.len(), "fnv1a64": format!("{:016x}", fnv(&bytes))}));
    }
    let doc = json!({"generator": "cargo xtask samples", "licence": "MIT OR Apache-2.0 (generated by code)", "files": all.into_values().collect::<Vec<_>>()});
    std::fs::write(&path, serde_json::to_vec_pretty(&doc).map_err(|e| e.to_string())?).map_err(|e| format!("{}: {e}", path.display()))
}

/// Every project written in this run must open again with all its media.
fn reopen(ctx: &Ctx) -> Result<()> {
    for (rel, _) in ctx.files.iter().filter(|(f, _)| f.ends_with(".fcproj")) {
        let path = ctx.out.join(rel);
        let r = exec(&mut Session::default(), "file.open", json!({"path": path.to_string_lossy()}))?;
        check(r["missingMedia"].as_array().is_none_or(Vec::is_empty), &format!("{rel} opens with all its media"), &r["missingMedia"])?;
    }
    Ok(())
}

fn run() -> Result<()> {
    let args = parse()?;
    if args.clean {
        clean(&args.out)?;
    }
    std::fs::create_dir_all(&args.out).map_err(|e| format!("{}: {e}", args.out.display()))?;
    let mut ctx = Ctx { out: args.out.clone(), files: Vec::new(), set: "" };
    let mut result = Ok(());
    for (name, make) in SETS {
        if !args.only.is_empty() && !args.only.iter().any(|o| o == name) {
            continue;
        }
        println!("== {name}");
        ctx.set = name;
        if let Err(e) = make(&mut ctx) {
            result = Err(format!("{name}: {e}"));
            break;
        }
    }
    if let (Ok(()), Some(engine)) = (&result, args.speech.as_deref()) {
        println!("== speech ({engine})");
        ctx.set = "speech";
        match sets::speech(&mut ctx, engine) {
            Ok(()) => {}
            // the engine is the user's own app: without it the other samples are still complete
            Err(e) => println!("    skipped: {e}"),
        }
    }
    // frames and sounds that only fed the movies
    let work = args.out.join(".work");
    if work.exists() {
        std::fs::remove_dir_all(&work).map_err(|e| format!("{}: {e}", work.display()))?;
    }
    ctx.files.retain(|(f, _)| !f.starts_with(".work/"));
    if result.is_ok() {
        result = reopen(&ctx);
    }
    ctx.set = "index";
    ctx.write("README.txt", text::OUTPUT_README.as_bytes())?;
    manifest(&ctx)?;
    result?;
    println!("samples are in {}", args.out.display());
    Ok(())
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{e}");
            ExitCode::FAILURE
        }
    }
}
