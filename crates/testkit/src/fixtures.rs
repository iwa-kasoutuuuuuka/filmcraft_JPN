//! Fixture locations and race-free generation.
//!
//! Fixtures live in `<workspace>/target/fixtures/<crate>/` whatever `CARGO_TARGET_DIR` is, so
//! parallel agents with private target dirs share one generated set. `FILMCRAFT_FIXTURES_DIR`
//! overrides the root. Media is never committed.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock, PoisonError};

/// The workspace root (the directory holding the top-level `Cargo.toml`).
pub fn workspace_root() -> PathBuf {
    let here = Path::new(env!("CARGO_MANIFEST_DIR"));
    let root = here.parent().and_then(Path::parent).unwrap_or(here);
    root.canonicalize().unwrap_or_else(|_| root.to_path_buf())
}

/// Root of all generated fixtures: `$FILMCRAFT_FIXTURES_DIR` or `<workspace>/target/fixtures`.
pub fn fixtures_root() -> PathBuf {
    match std::env::var_os("FILMCRAFT_FIXTURES_DIR").filter(|v| !v.is_empty()) {
        Some(d) => PathBuf::from(d),
        None => workspace_root().join("target").join("fixtures"),
    }
}

/// `<fixtures root>/<sub>` (created). `sub` may contain `/` (e.g. `"opus/oracle"`).
pub fn fixtures_dir(sub: &str) -> PathBuf {
    let mut d = fixtures_root();
    for part in sub.split('/').filter(|p| !p.is_empty()) {
        d.push(part);
    }
    std::fs::create_dir_all(&d).unwrap_or_else(|e| panic!("create {}: {e}", d.display()));
    d
}

/// File in the fixtures root naming the ffmpeg (first line of `ffmpeg -version`) whose output the
/// fixtures under it are.
pub const ORACLE_STAMP: &str = ".oracle-version";

/// Keep the fixtures root in step with the ffmpeg that runs the tests (called once per process when
/// [`crate::ffmpeg`] finds the tool): fixtures and the reference decodes made from them belong to
/// the ffmpeg that made them, and a newer ffmpeg next to old fixtures compared one version's
/// encodes against another's decodes.
pub fn sync_with_oracle(ffmpeg: &Path) {
    let out = std::process::Command::new(ffmpeg).args(["-hide_banner", "-version"]).output();
    let Some(version) = out.ok().filter(|o| o.status.success()).and_then(|o| String::from_utf8_lossy(&o.stdout).lines().next().map(|l| l.trim().to_string()))
    else {
        return;
    };
    if !version.is_empty() {
        sync_root(&fixtures_root(), &version);
    }
}

/// [`sync_with_oracle`] for a given root and version line. A root without a stamp is adopted (its
/// fixtures are kept and stamped); a root stamped with another version is moved aside and deleted,
/// so every fixture is made again. Returns whether the old fixtures were discarded.
pub fn sync_root(root: &Path, version: &str) -> bool {
    let stamp = root.join(ORACLE_STAMP);
    let mut discarded = false;
    match std::fs::read_to_string(&stamp) {
        Ok(s) if s.trim() == version => return false,
        Ok(old) => {
            // a rename is atomic: other processes see either the old root or none
            let name = root.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_else(|| "fixtures".into());
            let stale = root.with_file_name(format!("{name}.stale-{}", std::process::id()));
            match std::fs::rename(root, &stale) {
                Ok(()) => {
                    eprintln!("fixtures: made by `{}`, tests run `{version}`: regenerating", old.trim());
                    let _ = std::fs::remove_dir_all(&stale);
                    discarded = true;
                }
                Err(e) => {
                    // a file still open elsewhere (Windows): keep them, say so, and try next run
                    eprintln!(
                        "fixtures: made by `{}`, tests run `{version}`, but {} could not be moved aside ({e}); delete it to regenerate",
                        old.trim(),
                        root.display()
                    );
                    return false;
                }
            }
        }
        Err(_) => {}
    }
    let _ = std::fs::create_dir_all(root);
    let tmp = temp_path(&stamp);
    if std::fs::write(&tmp, format!("{version}\n")).is_ok() && std::fs::rename(&tmp, &stamp).is_err() {
        let _ = std::fs::remove_file(&tmp);
    }
    discarded
}

/// A temporary sibling of `out` that no other thread or process will pick: the stem gets
/// `.tmp-<pid>-<thread>-<n>` and the extension is kept (ffmpeg chooses the muxer from it).
pub fn temp_path(out: &Path) -> PathBuf {
    static N: AtomicUsize = AtomicUsize::new(0);
    let tid = format!("{:?}", std::thread::current().id()).replace(|c: char| !c.is_ascii_alphanumeric(), "");
    let n = N.fetch_add(1, Ordering::Relaxed);
    let stem = out.file_stem().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
    let name = match out.extension() {
        Some(ext) => format!("{stem}.tmp-{}-{tid}-{n}.{}", std::process::id(), ext.to_string_lossy()),
        None => format!("{stem}.tmp-{}-{tid}-{n}", std::process::id()),
    };
    out.with_file_name(name)
}

/// Move a finished temporary fixture into place without ever replacing a published one: the first
/// publisher wins and later ones drop their `tmp` (an existing non-empty `out` counts as success).
///
/// Never replacing matters because encoders are not always deterministic (x265 with many worker
/// threads under load emits a different stream now and then): if a second, different encode
/// replaced `out` after a reference decode had been made from the first, the pair would no longer
/// match. The no-replace publish is a hard link (atomic, fails when `out` exists); where the file
/// system has no hard links it falls back to a rename when `out` is still absent.
pub fn publish(tmp: &Path, out: &Path) -> bool {
    let linked = match std::fs::hard_link(tmp, out) {
        Ok(()) => true,
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => false,
        Err(_) => !out.exists() && std::fs::rename(tmp, out).is_ok(),
    };
    let _ = std::fs::remove_file(tmp);
    linked || std::fs::metadata(out).is_ok_and(|m| m.len() > 0)
}

/// The lock that serialises [`generate`] calls for one output path within this process.
fn path_lock(out: &Path) -> Arc<Mutex<()>> {
    static LOCKS: OnceLock<Mutex<HashMap<PathBuf, Arc<Mutex<()>>>>> = OnceLock::new();
    let mut map = LOCKS.get_or_init(Default::default).lock().unwrap_or_else(PoisonError::into_inner);
    map.entry(out.to_path_buf()).or_default().clone()
}

/// Return `out` if it already exists (non-empty); otherwise run `make(tmp)` on a [`temp_path`]
/// and [`publish`] the result. `None` when `make` reports failure (the temporary file is removed).
///
/// Test threads of one process that want the same fixture are serialised: the first makes it and
/// the others wait and then find it cached. Letting them all encode and publish at once is not
/// harmless on Windows: a thread that opens a fixture (an ffmpeg reference decode) while another
/// thread replaces or unlinks a name of that file gets "Permission denied" (VP9 conformance,
/// `default_good` / `compare_detects_mismatch`). Separate processes (parallel agents sharing the
/// fixtures root) still race, which [`publish`] keeps correct.
pub fn generate(out: &Path, make: impl FnOnce(&Path) -> bool) -> Option<PathBuf> {
    if std::fs::metadata(out).is_ok_and(|m| m.len() > 0) {
        return Some(out.to_path_buf());
    }
    let lock = path_lock(out);
    let _guard = lock.lock().unwrap_or_else(PoisonError::into_inner);
    if std::fs::metadata(out).is_ok_and(|m| m.len() > 0) {
        return Some(out.to_path_buf());
    }
    if let Some(dir) = out.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let tmp = temp_path(out);
    if !make(&tmp) || !tmp.exists() {
        let _ = std::fs::remove_file(&tmp);
        return None;
    }
    publish(&tmp, out).then(|| out.to_path_buf())
}

/// Status of one fixture for `cargo xtask fixtures`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Status {
    Made,
    Cached,
    Skipped,
}

/// Print a `FIXTURE <made|cached|skipped> <name>` line (parsed by `cargo xtask fixtures`).
pub fn report(name: &str, status: Status) {
    let s = match status {
        Status::Made => "made",
        Status::Cached => "cached",
        Status::Skipped => "skipped",
    };
    println!("FIXTURE {s} {name}");
}

/// Run a fixture generator and [`report`] it: `cached` when every path in `outputs` existed
/// before, `made` when `generate` succeeded, `skipped` otherwise.
pub fn generate_and_report<T>(name: &str, outputs: &[PathBuf], generate: impl FnOnce() -> Option<T>) -> Option<T> {
    let existed = !outputs.is_empty() && outputs.iter().all(|p| std::fs::metadata(p).is_ok_and(|m| m.len() > 0));
    let r = generate();
    report(
        name,
        match (&r, existed) {
            (None, _) => Status::Skipped,
            (Some(_), true) => Status::Cached,
            (Some(_), false) => Status::Made,
        },
    );
    r
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn root_is_the_workspace() {
        assert!(workspace_root().join("Cargo.toml").exists());
        assert!(workspace_root().join("crates").join("testkit").exists());
    }

    #[test]
    fn temp_paths_are_unique_and_keep_the_extension() {
        let out = Path::new("/x/clip.mp4");
        let a = temp_path(out);
        let b = temp_path(out);
        assert_ne!(a, b);
        assert_eq!(a.extension().unwrap(), "mp4");
        let other = std::thread::spawn(move || temp_path(Path::new("/x/clip.mp4"))).join().unwrap();
        assert_ne!(a, other);
    }

    #[test]
    fn generate_is_cached_and_atomic() {
        let dir = std::env::temp_dir().join(format!("filmcraft-testkit-gen-{}", std::process::id()));
        let out = dir.join("f.bin");
        let _ = std::fs::remove_file(&out);
        assert!(generate(&out, |_| false).is_none());
        assert!(!out.exists());
        let p = generate(&out, |t| std::fs::write(t, b"abc").is_ok()).unwrap();
        assert_eq!(std::fs::read(&p).unwrap(), b"abc");
        // cached: the generator is not called again
        let p2 = generate(&out, |_| panic!("regenerated")).unwrap();
        assert_eq!(p, p2);
    }

    /// Regression: threads that wanted the same missing fixture all made and published it, and on
    /// Windows a thread opening the published file while another replaced it got "Permission
    /// denied" (VP9 conformance). Now one thread makes it and the others get the cached file.
    #[test]
    fn concurrent_generators_make_a_fixture_once() {
        let dir = std::env::temp_dir().join(format!("filmcraft-testkit-once-{}", std::process::id()));
        let out = dir.join("f.ivf");
        let _ = std::fs::remove_dir_all(&dir);
        let made = Arc::new(AtomicUsize::new(0));
        let handles: Vec<_> = (0..8)
            .map(|i| {
                let (out, made) = (out.clone(), made.clone());
                std::thread::spawn(move || {
                    let p = generate(&out, |tmp| {
                        made.fetch_add(1, Ordering::SeqCst);
                        std::thread::sleep(std::time::Duration::from_millis(50));
                        std::fs::write(tmp, format!("encode {i}")).is_ok()
                    })
                    .unwrap();
                    std::fs::read(p).unwrap()
                })
            })
            .collect();
        let seen: Vec<Vec<u8>> = handles.into_iter().map(|h| h.join().unwrap()).collect();
        assert_eq!(made.load(Ordering::SeqCst), 1, "the fixture is made once");
        assert!(seen.windows(2).all(|w| w[0] == w[1]));
        assert_eq!(std::fs::read_dir(&dir).unwrap().count(), 1, "no temporary files are left");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// Fixtures are kept while the ffmpeg stays the same, adopted when unstamped, and discarded
    /// when another ffmpeg made them (Windows CI went from ffmpeg 9.0.2 to 9.1.0, Linux from 6.1 to
    /// 8.0, and old fixtures would have been compared with the new version's decodes).
    #[test]
    fn fixtures_follow_the_oracle_version() {
        let root = std::env::temp_dir().join(format!("filmcraft-testkit-stamp-{}", std::process::id())).join("fixtures");
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("codecs")).unwrap();
        std::fs::write(root.join("codecs").join("old.mp4"), b"made by an unknown ffmpeg").unwrap();
        // unstamped: adopted
        assert!(!sync_root(&root, "ffmpeg version 9.0.2"));
        assert!(root.join("codecs").join("old.mp4").exists());
        assert_eq!(std::fs::read_to_string(root.join(ORACLE_STAMP)).unwrap().trim(), "ffmpeg version 9.0.2");
        // same version: kept
        assert!(!sync_root(&root, "ffmpeg version 9.0.2"));
        assert!(root.join("codecs").join("old.mp4").exists());
        // another version: discarded and restamped
        assert!(sync_root(&root, "ffmpeg version 9.1.0"));
        assert!(!root.join("codecs").exists());
        assert_eq!(std::fs::read_to_string(root.join(ORACLE_STAMP)).unwrap().trim(), "ffmpeg version 9.1.0");
        let parent = root.parent().unwrap();
        assert!(std::fs::read_dir(parent).unwrap().flatten().all(|e| !e.file_name().to_string_lossy().contains(".stale-")), "the old root is deleted");
        let _ = std::fs::remove_dir_all(parent);
    }

    /// Regression: `publish` used to rename over an existing fixture, so two test threads that
    /// generated the same fixture with a non-deterministic encoder (x265 on 32 busy cores) could
    /// leave a stream next to a reference decoded from the other stream (HEVC `bframes`
    /// "mismatch at (64,0)" in WSL). The first published file must stay.
    #[test]
    fn publish_never_replaces_an_existing_fixture() {
        let dir = std::env::temp_dir().join(format!("filmcraft-testkit-pub-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let out = dir.join("f.hevc");
        let _ = std::fs::remove_file(&out);
        let first = temp_path(&out);
        std::fs::write(&first, b"first encode").unwrap();
        assert!(publish(&first, &out));
        assert!(!first.exists());
        let second = temp_path(&out);
        std::fs::write(&second, b"second, different encode").unwrap();
        assert!(publish(&second, &out));
        assert!(!second.exists(), "the losing temporary file is removed");
        assert_eq!(std::fs::read(&out).unwrap(), b"first encode");
        // Many concurrent publishers: exactly one content wins and stays.
        let _ = std::fs::remove_file(&out);
        let handles: Vec<_> = (0..8)
            .map(|i| {
                let out = out.clone();
                std::thread::spawn(move || {
                    let tmp = temp_path(&out);
                    std::fs::write(&tmp, format!("encode {i}")).unwrap();
                    assert!(publish(&tmp, &out));
                    std::fs::read(&out).unwrap()
                })
            })
            .collect();
        let seen: Vec<Vec<u8>> = handles.into_iter().map(|h| h.join().unwrap()).collect();
        assert!(seen.windows(2).all(|w| w[0] == w[1]), "every publisher reads the same fixture");
        assert_eq!(std::fs::read(&out).unwrap(), seen[0]);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
