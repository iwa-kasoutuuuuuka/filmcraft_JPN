//! `cargo xtask smoke [--seconds N] [--audio auto|device|null|off] [--no-build]`: the headless
//! runtime smoke test (ROADMAP "Windows and Linux at runtime"; runs in CI on Linux and Windows).
//!
//! 1. makes a fixture with ffmpeg (an external generator only, never linked or shipped):
//!    `<target>/fixtures/smoke/smoke.mp4`, 1280×720 30 fps H.264 with a 440 Hz stereo AAC tone;
//! 2. builds the desktop app (`cargo build --release -p filmcraft`) and runs `filmcraft --smoke`
//!    on it (`apps/filmcraft/src/smoke.rs`): import, a sequence from the clip, N seconds of
//!    playback through the monitor's frame scheduler and the playback audio mix, an H.264 export;
//! 3. checks the export with ffprobe (H.264, 1280×720, duration, an audio stream) and that ffmpeg
//!    decodes it without an error, and the playback report (frames shown, sound mixed).
//!
//! The report is written to `<target>/smoke/report.json`.

use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::Value;

const W: u64 = 1280;
const H: u64 = 720;
const SECONDS: f64 = 4.0;

fn fixture(dir: &Path) -> Result<PathBuf, String> {
    let path = dir.join("smoke.mp4");
    if path.exists() {
        return Ok(path);
    }
    let ff = filmcraft_testkit::ffmpeg().ok_or("ffmpeg not found (install it, or set FILMCRAFT_FFMPEG): it makes the smoke fixture")?;
    std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    let tmp = dir.join(format!(".smoke.{}.tmp.mp4", std::process::id()));
    let src = format!("testsrc2=s={W}x{H}:r=30:d={SECONDS}");
    let tone = format!("sine=f=440:sample_rate=48000:d={SECONDS}");
    let mut c = Command::new(ff);
    c.args(["-v", "error", "-y", "-f", "lavfi", "-i", &src, "-f", "lavfi", "-i", &tone]);
    c.args(["-c:v", "libx264", "-preset", "fast", "-crf", "22", "-pix_fmt", "yuv420p", "-g", "30"]);
    c.args(["-c:a", "aac", "-ac", "2", "-b:a", "128k", "-shortest", "-movflags", "+faststart"]);
    c.arg(&tmp);
    let st = c.status().map_err(|e| format!("ffmpeg: {e}"))?;
    if !st.success() {
        let _ = std::fs::remove_file(&tmp);
        return Err("ffmpeg could not make the smoke fixture (libx264 missing?)".into());
    }
    std::fs::rename(&tmp, &path).map_err(|e| e.to_string())?;
    Ok(path)
}

fn exe(target: &Path) -> PathBuf {
    target.join("release").join(format!("filmcraft{}", std::env::consts::EXE_SUFFIX))
}

/// ffprobe's streams and format of `path`.
fn probe(path: &Path) -> Result<Value, String> {
    let fp = filmcraft_testkit::ffprobe().ok_or("ffprobe not found (install ffmpeg, or set FILMCRAFT_FFPROBE)")?;
    let out = Command::new(fp)
        .args(["-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json"])
        .arg(path)
        .output()
        .map_err(|e| format!("ffprobe: {e}"))?;
    if !out.status.success() {
        return Err(format!("ffprobe failed on {}: {}", path.display(), String::from_utf8_lossy(&out.stderr)));
    }
    serde_json::from_slice(&out.stdout).map_err(|e| format!("ffprobe output: {e}"))
}

fn num(v: &Value) -> Option<f64> {
    v.as_f64().or_else(|| v.as_str().and_then(|s| s.parse().ok()))
}

/// Check ffprobe's view of the export; returns the problems found.
pub fn check_probe(p: &Value, want_secs: f64) -> Vec<String> {
    let mut bad = Vec::new();
    let streams = p["streams"].as_array().cloned().unwrap_or_default();
    let video = streams.iter().find(|s| s["codec_type"] == "video");
    let audio = streams.iter().find(|s| s["codec_type"] == "audio");
    match video {
        None => bad.push("no video stream".into()),
        Some(v) => {
            if v["codec_name"] != "h264" {
                bad.push(format!("video codec {} (want h264)", v["codec_name"]));
            }
            if (v["width"].as_u64(), v["height"].as_u64()) != (Some(W), Some(H)) {
                bad.push(format!("video {}x{} (want {W}x{H})", v["width"], v["height"]));
            }
            let frames = num(&v["nb_read_frames"]).unwrap_or(0.0);
            let want = (want_secs * 30.0).round();
            if (frames - want).abs() > 1.0 {
                bad.push(format!("{frames} video frames decoded (want {want})"));
            }
        }
    }
    match audio {
        None => bad.push("no audio stream".into()),
        Some(a) => {
            if num(&a["sample_rate"]).unwrap_or(0.0) <= 0.0 {
                bad.push(format!("audio sample rate {}", a["sample_rate"]));
            }
        }
    }
    let dur = num(&p["format"]["duration"]).unwrap_or(0.0);
    if (dur - want_secs).abs() > 0.15 {
        bad.push(format!("duration {dur:.3} s (want {want_secs} s)"));
    }
    bad
}

/// Check the app's playback report; returns the problems found.
pub fn check_report(r: &Value, audio_wanted: bool) -> Vec<String> {
    let mut bad = Vec::new();
    if r["ok"] != true {
        bad.push(format!("filmcraft --smoke failed: {}", r["error"]));
        return bad;
    }
    let pb = &r["playback"];
    let shown = pb["shown"].as_u64().unwrap_or(0);
    let dropped = pb["dropped"].as_u64().unwrap_or(0);
    // CI runners are slow and shared: only a playback that shows almost nothing fails
    if shown == 0 || shown < (shown + dropped) / 4 {
        bad.push(format!("playback showed {shown} frames and dropped {dropped}"));
    }
    if audio_wanted {
        let peak = pb["audio"]["peak"].as_f64().unwrap_or(0.0);
        if peak < 0.05 {
            bad.push(format!("the playback mix is silent (peak {peak}); the fixture has a tone"));
        }
    }
    bad
}

pub fn run(args: &[String]) -> Result<(), String> {
    let cargo = env!("CARGO");
    let target = super::target_dir();
    let mut seconds = "3".to_string();
    let mut audio = "auto".to_string();
    let mut build = true;
    let mut it = args.iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "--seconds" => seconds = it.next().cloned().ok_or("--seconds needs a value")?,
            "--audio" => audio = it.next().cloned().ok_or("--audio needs a value")?,
            "--no-build" => build = false,
            other => return Err(format!("smoke: unknown argument {other}")),
        }
    }
    let fixture = fixture(&target.join("fixtures").join("smoke"))?;
    if build {
        super::run(Command::new(cargo).args(["build", "--release", "-p", "filmcraft"]))?;
    }
    let exe = exe(&target);
    if !exe.exists() {
        return Err(format!("{} is missing (build it, or drop --no-build)", exe.display()));
    }
    let dir = target.join("smoke");
    std::fs::create_dir_all(&dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    let out_mp4 = dir.join("export.mp4");
    eprintln!("$ {} --smoke {} --seconds {seconds} --audio {audio} --out {}", exe.display(), fixture.display(), out_mp4.display());
    let out = Command::new(&exe)
        .args(["--smoke"])
        .arg(&fixture)
        .args(["--seconds", &seconds, "--audio", &audio, "--out"])
        .arg(&out_mp4)
        .output()
        .map_err(|e| format!("{}: {e}", exe.display()))?;
    let stderr = String::from_utf8_lossy(&out.stderr);
    if !stderr.trim().is_empty() {
        eprintln!("{}", stderr.trim_end());
    }
    let stdout = String::from_utf8_lossy(&out.stdout);
    let line = stdout.lines().rev().find(|l| l.trim_start().starts_with('{')).unwrap_or_default();
    let mut report: Value =
        serde_json::from_str(line).map_err(|e| format!("filmcraft --smoke printed no report ({e}; exit {:?}):\n{stdout}", out.status.code()))?;
    let mut bad = check_report(&report, audio != "off");
    if report["ok"] == true {
        match probe(&out_mp4) {
            Ok(p) => {
                bad.extend(check_probe(&p, SECONDS));
                report["ffprobe"] = p;
            }
            Err(e) => bad.push(e),
        }
        // a full decode of the export: ffmpeg must not complain
        if let Some(ff) = filmcraft_testkit::ffmpeg() {
            match Command::new(ff).args(["-v", "error", "-i"]).arg(&out_mp4).args(["-f", "null", "-"]).output() {
                Ok(o) if o.status.success() && o.stderr.is_empty() => {}
                Ok(o) => bad.push(format!("ffmpeg could not decode the export cleanly: {}", String::from_utf8_lossy(&o.stderr).trim())),
                Err(e) => bad.push(format!("ffmpeg: {e}")),
            }
        }
    }
    report["problems"] = Value::from(bad.clone());
    let path = dir.join("report.json");
    let _ = std::fs::write(&path, serde_json::to_string_pretty(&report).unwrap_or_default());
    let pb = &report["playback"];
    eprintln!(
        "smoke ({} {}): played {:.1} s, {} frames shown / {} dropped, audio {} (peak {:.2}{}), export {} bytes in {:.1} s; report {}",
        report["os"].as_str().unwrap_or("?"),
        report["arch"].as_str().unwrap_or("?"),
        pb["seconds"].as_f64().unwrap_or(0.0),
        pb["shown"],
        pb["dropped"],
        pb["audio"]["output"].as_str().unwrap_or("?"),
        pb["audio"]["peak"].as_f64().unwrap_or(0.0),
        pb["audio"]["note"].as_str().map(|n| format!("; {n}")).unwrap_or_default(),
        report["export"]["bytes"],
        report["export"]["seconds"].as_f64().unwrap_or(0.0),
        path.display()
    );
    if bad.is_empty() {
        eprintln!("smoke: OK");
        Ok(())
    } else {
        Err(format!("smoke failed:\n  - {}", bad.join("\n  - ")))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn good_probe() -> Value {
        json!({
            "streams": [
                {"codec_type": "video", "codec_name": "h264", "width": 1280, "height": 720, "nb_read_frames": "120"},
                {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000"}
            ],
            "format": {"duration": "4.000000"}
        })
    }

    #[test]
    fn a_good_export_passes() {
        assert_eq!(check_probe(&good_probe(), 4.0), Vec::<String>::new());
    }

    #[test]
    fn wrong_codec_size_length_or_missing_audio_fail() {
        let mut p = good_probe();
        p["streams"][0]["codec_name"] = json!("prores");
        p["streams"][0]["width"] = json!(640);
        p["streams"][0]["nb_read_frames"] = json!("90");
        p["streams"].as_array_mut().unwrap().pop();
        p["format"]["duration"] = json!("3.0");
        assert_eq!(check_probe(&p, 4.0).len(), 5, "{:?}", check_probe(&p, 4.0));
        assert!(!check_probe(&json!({}), 4.0).is_empty());
    }

    #[test]
    fn the_playback_report_needs_frames_and_sound() {
        let ok = json!({"ok": true, "playback": {"shown": 90, "dropped": 3, "audio": {"peak": 0.5}}});
        assert!(check_report(&ok, true).is_empty());
        let silent = json!({"ok": true, "playback": {"shown": 90, "dropped": 3, "audio": {"peak": 0.0}}});
        assert_eq!(check_report(&silent, true).len(), 1);
        assert!(check_report(&silent, false).is_empty());
        let frozen = json!({"ok": true, "playback": {"shown": 2, "dropped": 88, "audio": {"peak": 0.5}}});
        assert_eq!(check_report(&frozen, true).len(), 1);
        assert_eq!(check_report(&json!({"ok": false, "error": "x"}), true).len(), 1);
    }
}
