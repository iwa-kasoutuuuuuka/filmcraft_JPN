//! `filmcraft --smoke <media> [--seconds N] [--out <file.mp4>] [--audio auto|device|null|off]`:
//! a headless runtime check of the shipped binary, without a window.
//!
//! 1. imports the media and makes a sequence from it (`file.import`, `file.newSequenceFromClip`);
//! 2. plays `--seconds` through the Program monitor's playback path: the frame server's
//!    scheduler, prefetch and cache with the playback meter, as the UI does, and the playback
//!    audio mix ([`filmcraft_ui_egui::playback_audio_fill`]) on the audio device through cpal
//!    (`--audio device`, `auto` when one opens) or pulled at real time by a null sink (`null`, and
//!    `auto` without a device: CI runners have none). The audio device is the clock, as in the app,
//!    and a device that fails is reported, never fatal (#23);
//! 3. exports the sequence as H.264 (`file.exportMedia`) to `--out`.
//!
//! Prints one JSON report on stdout and exits non-zero when a step fails. `cargo xtask smoke`
//! makes the fixture with ffmpeg, runs this and checks the export with ffprobe; on a user's Linux
//! machine it tells whether playback and the audio device work (`filmcraft --smoke clip.mp4
//! --audio device`).

use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use filmcraft_engine::Session;
use filmcraft_project::ItemId;
use filmcraft_time::Tick;
use filmcraft_ui_egui::AudioOut;
use filmcraft_ui_egui::frames::{FrameKey, FrameServer, PREROLL_TIMEOUT_S, PlaybackMeter, Target};
use serde_json::{Value, json};

use crate::audio::CpalOut;

const USAGE: &str = "usage: filmcraft --smoke <media> [--seconds N] [--out <file.mp4>] [--audio auto|device|null|off]";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum AudioMode {
    /// The device when one opens, else the null sink.
    Auto,
    /// The device, and fail without one.
    Device,
    Null,
    Off,
}

struct Args {
    media: PathBuf,
    seconds: f64,
    out: PathBuf,
    audio: AudioMode,
}

fn parse(args: &[String]) -> Result<Args, String> {
    let mut media = None;
    let mut seconds = 3.0;
    let mut out = None;
    let mut audio = AudioMode::Auto;
    let mut it = args.iter();
    while let Some(a) = it.next() {
        match a.as_str() {
            "--seconds" => {
                let v = it.next().and_then(|s| s.parse::<f64>().ok()).filter(|s| s.is_finite() && *s > 0.0 && *s <= 600.0);
                seconds = v.ok_or("--seconds needs a number of seconds (0–600)")?;
            }
            "--out" => out = Some(PathBuf::from(it.next().ok_or("--out needs a path")?)),
            "--audio" => {
                audio = match it.next().map(String::as_str) {
                    Some("auto") => AudioMode::Auto,
                    Some("device") => AudioMode::Device,
                    Some("null") => AudioMode::Null,
                    Some("off") => AudioMode::Off,
                    _ => return Err("--audio is auto, device, null or off".into()),
                }
            }
            s if s.starts_with("--") => return Err(format!("unknown option {s}")),
            s => media = Some(PathBuf::from(s)),
        }
    }
    let media = media.ok_or("no media file")?;
    let out = out.unwrap_or_else(|| std::env::temp_dir().join(format!("filmcraft-smoke-{}.mp4", std::process::id())));
    Ok(Args { media, seconds, out, audio })
}

/// What the audio side reports while playing.
#[derive(Default)]
struct AudioProbe {
    /// Peak of the mixed samples (f32 bits).
    peak: AtomicU32,
    callbacks: AtomicU64,
}

impl AudioProbe {
    fn wrap(self: &Arc<Self>, mut fill: Box<dyn FnMut(&mut [f32], usize) + Send>) -> Box<dyn FnMut(&mut [f32], usize) + Send> {
        let me = self.clone();
        Box::new(move |buf: &mut [f32], ch: usize| {
            fill(buf, ch);
            let peak = buf.iter().fold(0.0f32, |m, x| if x.is_finite() { m.max(x.abs()) } else { m });
            let _ = me.peak.fetch_max(peak.to_bits(), Ordering::SeqCst);
            me.callbacks.fetch_add(1, Ordering::SeqCst);
        })
    }
    fn peak(&self) -> f32 {
        f32::from_bits(self.peak.load(Ordering::SeqCst))
    }
}

/// A sink without a device: pulls the playback mix at real time on its own thread, so the mix
/// path runs and the clock behaves as with a device.
struct NullOut {
    rate: u32,
    played: Arc<AtomicU64>,
    stop: Arc<AtomicBool>,
    thread: Option<std::thread::JoinHandle<()>>,
}

impl NullOut {
    fn new(rate: u32) -> Self {
        Self { rate, played: Arc::new(AtomicU64::new(0)), stop: Arc::new(AtomicBool::new(false)), thread: None }
    }
}

impl AudioOut for NullOut {
    fn start(&mut self, fill: Box<dyn FnMut(&mut [f32], usize) + Send>) -> Result<u32, String> {
        self.stop();
        self.stop.store(false, Ordering::SeqCst);
        self.played.store(0, Ordering::SeqCst);
        let (played, stop, rate) = (self.played.clone(), self.stop.clone(), u64::from(self.rate.max(1)));
        let fill = Mutex::new(fill);
        let t = std::thread::Builder::new()
            .name("smoke-null-audio".into())
            .spawn(move || {
                const BLOCK: usize = 1024;
                let mut buf = vec![0.0f32; BLOCK * 2];
                let t0 = Instant::now();
                while !stop.load(Ordering::SeqCst) {
                    let done = played.load(Ordering::SeqCst);
                    let due = (t0.elapsed().as_secs_f64() * rate as f64) as u64;
                    if done + BLOCK as u64 <= due + BLOCK as u64 / 2 {
                        let ok = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                            let mut f = fill.lock().unwrap_or_else(PoisonError::into_inner);
                            f(&mut buf, 2);
                        }));
                        if ok.is_err() {
                            eprintln!("smoke: the playback mix panicked");
                            return;
                        }
                        played.fetch_add(BLOCK as u64, Ordering::SeqCst);
                    } else {
                        std::thread::sleep(Duration::from_millis(5));
                    }
                }
            })
            .map_err(|e| e.to_string())?;
        self.thread = Some(t);
        Ok(self.rate)
    }
    fn stop(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
    fn sample_rate(&self) -> u32 {
        self.rate
    }
    fn played_frames(&self) -> Option<u64> {
        self.thread.as_ref().map(|_| self.played.load(Ordering::SeqCst))
    }
}

/// The output playing: the device or the null sink.
enum Out {
    Device(CpalOut),
    Null(NullOut),
}

impl Out {
    fn get(&mut self) -> &mut dyn AudioOut {
        match self {
            Out::Device(d) => d,
            Out::Null(n) => n,
        }
    }
}

/// Run the smoke test; returns the process exit code.
pub fn main(args: &[String]) -> i32 {
    let a = match parse(args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("filmcraft --smoke: {e}\n{USAGE}");
            return 2;
        }
    };
    let mut report = json!({"media": a.media.to_string_lossy(), "os": std::env::consts::OS, "arch": std::env::consts::ARCH});
    let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| run(&a, &mut report)));
    let ok = match r {
        Ok(Ok(())) => true,
        Ok(Err(e)) => {
            report["error"] = json!(e);
            false
        }
        Err(_) => {
            report["error"] = json!("panicked (see the message above)");
            false
        }
    };
    report["ok"] = json!(ok);
    println!("{report}");
    if ok { 0 } else { 1 }
}

fn run(a: &Args, report: &mut Value) -> Result<(), String> {
    let t0 = Instant::now();
    let mut s = Session::default();
    // 1. import and a sequence from the clip
    let r = s.execute("file.import", json!({"paths": [a.media.to_string_lossy()]})).map_err(|e| format!("import: {e}"))?;
    let item = r["items"].as_array().and_then(|v| v.first()).and_then(Value::as_u64).ok_or_else(|| format!("import: no item ({r})"))?;
    s.execute("project.select", json!({"items": [item]})).map_err(|e| format!("select: {e}"))?;
    let r = s.execute("file.newSequenceFromClip", json!({})).map_err(|e| format!("new sequence: {e}"))?;
    let seq = ItemId(r["sequence"].as_u64().ok_or_else(|| format!("new sequence: {r}"))?);
    let q = s.project.sequence(seq).ok_or("the sequence is missing")?;
    let (rate, dur) = (q.settings.frame_rate, q.duration());
    report["sequence"] =
        json!({"width": q.settings.width, "height": q.settings.height, "fps": rate.as_f64(), "seconds": dur.seconds(), "sampleRate": q.settings.sample_rate});
    report["importS"] = json!(t0.elapsed().as_secs_f64());
    if dur <= Tick::ZERO {
        return Err("the sequence is empty".into());
    }
    // 2. play
    report["playback"] = play(&s, seq, a)?;
    // 3. export
    let t1 = Instant::now();
    if let Some(dir) = a.out.parent().filter(|d| !d.as_os_str().is_empty()) {
        std::fs::create_dir_all(dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    }
    let _ = std::fs::remove_file(&a.out);
    let r = s.execute("file.exportMedia", json!({"path": a.out.to_string_lossy(), "format": "h264", "wait": true})).map_err(|e| format!("export: {e}"))?;
    let size = std::fs::metadata(&a.out).map(|m| m.len()).unwrap_or(0);
    report["export"] = json!({"path": a.out.to_string_lossy(), "bytes": size, "seconds": t1.elapsed().as_secs_f64(), "result": r.get("result")});
    if size == 0 {
        return Err(format!("export wrote nothing to {}", a.out.display()));
    }
    Ok(())
}

/// Play `a.seconds` (or the whole sequence) from the start, refreshing at 60 Hz like the UI.
fn play(s: &Session, seq: ItemId, a: &Args) -> Result<Value, String> {
    let q = s.project.sequence(seq).ok_or("the sequence is missing")?;
    let rate = q.settings.frame_rate;
    let end = Tick::from_seconds_f64(a.seconds).min(q.duration());
    let project = s.project.clone();
    let server = FrameServer::new(s.media.clone(), s.services.clone(), s.previews.clone(), FrameServer::default_workers());
    let target = Target::Sequence(seq);
    let (scale, size) = (1.0f32, 1000);
    let key_at = |frame: i64| FrameKey { target, frame, size, revision: s.revision, draft: false };
    let period = Duration::from_secs_f64(1.0 / 60.0);
    let last_frame = rate.frame_at(q.duration()) - 1;

    // the audio output: the device as the app opens it (`main.rs`), else the null sink
    let mut audio_note = None;
    let mut device = None;
    if matches!(a.audio, AudioMode::Auto | AudioMode::Device) {
        match CpalOut::new() {
            Some(d) => device = Some(d),
            None => audio_note = Some("no audio output device".to_string()),
        }
    }
    let probe = Arc::new(AudioProbe::default());

    // preroll: refresh without moving the playhead until the first frames are ready
    let mut meter = PlaybackMeter::default();
    meter.start(1.0);
    let t_pre = Instant::now();
    loop {
        let key = key_at(0);
        server.schedule_playback(key, rate, scale, &project, 1.0, true);
        meter.refresh(0, server.get(&key).is_some());
        if server.preroll_ready(key, 1.0, last_frame) || t_pre.elapsed().as_secs_f64() >= PREROLL_TIMEOUT_S {
            break;
        }
        std::thread::sleep(period);
    }
    let preroll_s = t_pre.elapsed().as_secs_f64();
    // the preroll is over: start the sound (`end_preroll` in the app)
    let mut out: Option<Out> = None;
    if let Some(mut d) = device {
        let fill = probe.wrap(filmcraft_ui_egui::playback_audio_fill(s, seq, Tick::ZERO, d.sample_rate()));
        match d.start(fill) {
            Ok(_) => out = Some(Out::Device(d)),
            Err(e) => audio_note = Some(format!("the audio device did not start: {e}")),
        }
    }
    if out.is_none() && a.audio == AudioMode::Device {
        return Err(audio_note.unwrap_or_else(|| "no audio device".into()));
    }
    if out.is_none() && a.audio != AudioMode::Off {
        let mut n = NullOut::new(48_000);
        n.start(probe.wrap(filmcraft_ui_egui::playback_audio_fill(s, seq, Tick::ZERO, 48_000)))?;
        out = Some(Out::Null(n));
    }
    let kind = match &out {
        Some(Out::Device(_)) => "device",
        Some(Out::Null(_)) => "null",
        None => "off",
    };
    let audio_started = out.is_some();
    let anchor = Instant::now();
    let mut audio_clock = audio_started;
    let mut wall_anchor = (Tick::ZERO, anchor);
    let mut played_at_end = 0u64;
    let mut clock_fell_back = false;
    let mut t = Tick::ZERO;
    let mut next = anchor;
    let mut black = 0u64;
    let mut checked = 0u64;
    while t < end {
        // the clock as in the app: the device's played frames, else the wall clock
        if audio_clock && let Some(o) = out.as_mut() {
            o.get().poll();
        }
        let audio_t = if audio_clock {
            out.as_mut().and_then(|o| {
                let o = o.get();
                o.played_frames().map(|f| f as f64 / f64::from(o.sample_rate().max(1)))
            })
        } else {
            None
        };
        t = match audio_t {
            Some(e) => {
                played_at_end = (e * 1000.0) as u64;
                Tick::from_seconds_f64(e)
            }
            None => {
                if audio_clock {
                    audio_clock = false;
                    clock_fell_back = true;
                    wall_anchor = (t, Instant::now());
                }
                wall_anchor.0 + Tick::from_seconds_f64(wall_anchor.1.elapsed().as_secs_f64())
            }
        };
        if anchor.elapsed().as_secs_f64() > a.seconds * 3.0 + 10.0 {
            return Err(format!("the playback clock stalled at {:.2} s (audio: {kind})", t.seconds()));
        }
        let frame = rate.frame_at(t.min(end));
        let key = key_at(frame);
        server.schedule_playback(key, rate, scale, &project, 1.0, false);
        let img = server.get(&key);
        if let Some(img) = &img
            && checked < 8
        {
            // a decoded picture, not an empty frame
            checked += 1;
            if img.px.as_chunks::<4>().0.iter().all(|p| p[0] < 8 && p[1] < 8 && p[2] < 8) {
                black += 1;
            }
        }
        meter.refresh(frame, img.is_some());
        next += period;
        let now = Instant::now();
        if next > now {
            std::thread::sleep(next - now);
        } else {
            next = now;
        }
    }
    meter.finish();
    let wall = anchor.elapsed().as_secs_f64();
    server.stop_prefetch();
    let (device_errors, restarts) = match &out {
        Some(Out::Device(d)) => (Some(d.stream_errors()), Some(d.restarts())),
        _ => (None, None),
    };
    if let Some(o) = out.as_mut() {
        o.get().stop();
    }
    let (shown, dropped) = meter.counts();
    let peak = probe.peak();
    let callbacks = probe.callbacks.load(Ordering::SeqCst);
    let rep = json!({
        "seconds": wall,
        "prerollS": preroll_s,
        "shown": shown,
        "dropped": dropped,
        "workers": server.workers(),
        "framesChecked": checked,
        "blackFrames": black,
        "audio": {
            "output": kind,
            "note": audio_note,
            "clockFellBack": clock_fell_back,
            "playedMs": played_at_end,
            "callbacks": callbacks,
            "peak": peak,
            "deviceErrors": device_errors,
            "deviceRestarts": restarts,
        },
    });
    if shown == 0 {
        return Err(format!("no frame was shown in {wall:.1} s of playback: {rep}"));
    }
    if checked > 0 && black == checked {
        return Err(format!("every frame checked was black: {rep}"));
    }
    if kind != "off" && callbacks == 0 {
        return Err(format!("the audio mix never ran: {rep}"));
    }
    Ok(rep)
}
