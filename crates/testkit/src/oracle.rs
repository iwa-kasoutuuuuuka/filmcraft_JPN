//! Discovery of the external oracle tools (ffmpeg, ffprobe).
//!
//! Search order for a tool `T` (`ffmpeg` or `ffprobe`):
//! 1. `FILMCRAFT_FFMPEG` / `FILMCRAFT_FFPROBE`: an explicit path (a set-but-wrong path is an error,
//!    not a silent skip);
//! 2. every directory on `PATH` (`T`, and `T.exe` on Windows);
//! 3. well-known install locations (`/opt/homebrew/bin`, `/usr/local/bin`, `/usr/bin`,
//!    `C:\ffmpeg\bin`, …), then per-user Windows installs (winget links, Scoop shims).
//!
//! When a tool is missing, tests print `SKIPPED: …` and pass — unless
//! `FILMCRAFT_REQUIRE_ORACLES=1` is set (CI), which turns every skip into a failure.

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

/// Environment variable that makes missing oracles a hard failure.
pub const REQUIRE_ENV: &str = "FILMCRAFT_REQUIRE_ORACLES";

const KNOWN_DIRS: &[&str] = &[
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/usr/bin",
    "/opt/local/bin",
    "/snap/bin",
    r"C:\ffmpeg\bin",
    r"C:\Program Files\ffmpeg\bin",
    r"C:\ProgramData\chocolatey\bin",
];

fn exe_names(name: &str) -> Vec<String> {
    if cfg!(windows) { vec![format!("{name}.exe"), name.to_string()] } else { vec![name.to_string(), format!("{name}.exe")] }
}

fn is_file(p: &Path) -> bool {
    p.is_file()
}

/// Find `name` given an explicit override, a `PATH`-style list and extra directories.
/// (Pure function of its inputs; [`find_tool`] supplies the process environment.)
pub fn find_tool_in(name: &str, explicit: Option<&std::ffi::OsStr>, path: Option<&std::ffi::OsStr>, extra: &[&str]) -> Result<Option<PathBuf>, String> {
    if let Some(e) = explicit.filter(|e| !e.is_empty()) {
        let p = PathBuf::from(e);
        return if is_file(&p) { Ok(Some(p)) } else { Err(format!("{} is set but `{}` is not a file", env_var(name), p.display())) };
    }
    let names = exe_names(name);
    if let Some(path) = path {
        for dir in std::env::split_paths(path) {
            for n in &names {
                let p = dir.join(n);
                if is_file(&p) {
                    return Ok(Some(p));
                }
            }
        }
    }
    for dir in extra {
        for n in &names {
            let p = Path::new(dir).join(n);
            if is_file(&p) {
                return Ok(Some(p));
            }
        }
    }
    Ok(None)
}

fn env_var(name: &str) -> String {
    format!("FILMCRAFT_{}", name.to_ascii_uppercase())
}

/// Per-user install locations on Windows: winget's links and FFmpeg packages (`<pkg>\<build>\bin`,
/// which winget only adds to the user `PATH`), and Scoop's shims. A shell or IDE started before
/// the install doesn't have them on `PATH` yet, and every oracle test would skip.
fn user_dirs() -> Vec<String> {
    let mut v = Vec::new();
    if let Some(l) = std::env::var_os("LOCALAPPDATA") {
        let winget = Path::new(&l).join(r"Microsoft\WinGet");
        v.push(winget.join("Links").to_string_lossy().into_owned());
        let subdirs = |p: &Path| std::fs::read_dir(p).into_iter().flatten().flatten().map(|e| e.path()).filter(|p| p.is_dir()).collect::<Vec<_>>();
        for pkg in subdirs(&winget.join("Packages")) {
            if pkg.file_name().is_some_and(|n| n.to_string_lossy().to_ascii_lowercase().contains("ffmpeg")) {
                v.extend(subdirs(&pkg).into_iter().map(|b| b.join("bin").to_string_lossy().into_owned()));
            }
        }
    }
    if let Some(h) = std::env::var_os("USERPROFILE") {
        v.push(Path::new(&h).join(r"scoop\shims").to_string_lossy().into_owned());
    }
    v
}

/// Find a tool using the process environment (uncached).
pub fn find_tool(name: &str) -> Option<PathBuf> {
    let explicit = std::env::var_os(env_var(name));
    let path = std::env::var_os("PATH");
    let user = user_dirs();
    let extra: Vec<&str> = KNOWN_DIRS.iter().copied().chain(user.iter().map(String::as_str)).collect();
    match find_tool_in(name, explicit.as_deref(), path.as_deref(), &extra) {
        Ok(p) => p,
        Err(e) => panic!("{e}"),
    }
}

/// Path of ffmpeg, if available (cached for the process). The first call also checks that the
/// shared fixtures were made by this ffmpeg ([`crate::fixtures::sync_with_oracle`]).
pub fn ffmpeg() -> Option<PathBuf> {
    static F: OnceLock<Option<PathBuf>> = OnceLock::new();
    F.get_or_init(|| {
        let found = find_tool("ffmpeg");
        if let Some(p) = &found {
            crate::fixtures::sync_with_oracle(p);
        }
        found
    })
    .clone()
}

/// Path of ffprobe, if available (cached for the process).
pub fn ffprobe() -> Option<PathBuf> {
    static F: OnceLock<Option<PathBuf>> = OnceLock::new();
    F.get_or_init(|| find_tool("ffprobe")).clone()
}

/// Whether `FILMCRAFT_REQUIRE_ORACLES` is set to a true value.
pub fn oracles_required() -> bool {
    std::env::var(REQUIRE_ENV).is_ok_and(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on"))
}

/// Report a skipped test: prints `SKIPPED (<context>): <reason>`. With
/// `FILMCRAFT_REQUIRE_ORACLES=1` it panics instead, so CI cannot pass by skipping.
pub fn skip(context: &str, reason: &str) {
    if oracles_required() {
        panic!("{context}: {reason}, and {REQUIRE_ENV}=1 forbids skipping oracle tests");
    }
    eprintln!("SKIPPED ({context}): {reason}");
}

fn tool_or_skip(name: &str, found: Option<PathBuf>, context: &str) -> Option<PathBuf> {
    if found.is_none() {
        skip(context, &format!("{name} not found (set {} or put {name} on PATH)", env_var(name)));
    }
    found
}

/// ffmpeg, or `None` after reporting a skip (see [`skip`]).
pub fn ffmpeg_or_skip(context: &str) -> Option<PathBuf> {
    tool_or_skip("ffmpeg", ffmpeg(), context)
}

/// ffprobe, or `None` after reporting a skip (see [`skip`]).
pub fn ffprobe_or_skip(context: &str) -> Option<PathBuf> {
    tool_or_skip("ffprobe", ffprobe(), context)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::OsString;

    fn tmpdir(tag: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("filmcraft-testkit-{tag}-{}", std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn explicit_path_wins_and_bad_path_errors() {
        let d = tmpdir("explicit");
        let f = d.join("my-ffmpeg");
        std::fs::write(&f, b"").unwrap();
        let got = find_tool_in("ffmpeg", Some(f.as_os_str()), None, &[]).unwrap();
        assert_eq!(got, Some(f.clone()));
        let missing = d.join("nope");
        assert!(find_tool_in("ffmpeg", Some(missing.as_os_str()), None, &[]).is_err());
        // empty value = unset
        assert_eq!(find_tool_in("ffmpeg", Some(OsString::new().as_os_str()), None, &[]).unwrap(), None);
    }

    #[test]
    fn path_search_finds_plain_and_exe_names() {
        let a = tmpdir("path-a");
        let b = tmpdir("path-b");
        std::fs::write(b.join("ffprobe.exe"), b"").unwrap();
        let path = std::env::join_paths([&a, &b]).unwrap();
        let got = find_tool_in("ffprobe", None, Some(&path), &[]).unwrap();
        assert_eq!(got, Some(b.join("ffprobe.exe")));
        std::fs::write(a.join("ffprobe"), b"").unwrap();
        let got = find_tool_in("ffprobe", None, Some(&path), &[]).unwrap();
        assert!(got.is_some_and(|p| p.starts_with(&a)), "earlier PATH entry wins");
    }

    #[test]
    fn known_dirs_are_the_fallback() {
        let d = tmpdir("known");
        std::fs::write(d.join("ffmpeg"), b"").unwrap();
        let ds = d.to_string_lossy().to_string();
        let got = find_tool_in("ffmpeg", None, Some(OsString::new().as_os_str()), &[ds.as_str()]).unwrap();
        assert_eq!(got, Some(d.join("ffmpeg")));
        assert_eq!(find_tool_in("ffmpeg-does-not-exist", None, None, &[ds.as_str()]).unwrap(), None);
    }
}
