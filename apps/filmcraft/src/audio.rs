//! cpal audio output: the playback master clock. Settings ▸ Audio Hardware picks the host
//! ("Device Class"), the output device, the I/O buffer size and the sample rate.
//!
//! A stream that dies while playing never stops playback (#23: on Linux, ALSA through PipeWire
//! can leave a stream in an error state after an underrun, and cpal then reports `alsa::poll()
//! returned POLLERR` forever while no sound comes out and the device clock stands still). The
//! error callback marks the stream failed and [`AudioOut::poll`] (called by the UI every frame
//! while playing) rebuilds it with a larger buffer. The device clock holds still meanwhile, so
//! picture and sound stay in sync; after [`MAX_RESTARTS`] failed rebuilds the output gives up,
//! [`AudioOut::played_frames`] returns `None` and the monitors go on with the wall clock instead
//! of freezing. Errors are logged once per stream, not once per poll.

use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use filmcraft_engine::settings::AudioHardwarePrefs;
use filmcraft_ui_egui::{AudioDevices, AudioOut};

/// The playback callback, kept so a failed stream can be rebuilt around it.
type Fill = Arc<Mutex<Box<dyn FnMut(&mut [f32], usize) + Send>>>;

/// Rebuilds of a failed stream per `start` before giving up (the wall clock drives after that).
const MAX_RESTARTS: u32 = 4;
/// Minimum time between two rebuilds.
const RESTART_BACKOFF: Duration = Duration::from_millis(250);
/// ALSA periods smaller than this underrun on busy systems (PipeWire / PulseAudio behind the ALSA
/// plug-in), and an underrun can leave the stream in POLLERR (#23). Users found 1024 to work.
pub const ALSA_MIN_BUFFER: u32 = 1024;

/// Health of one output stream, shared with its audio thread.
#[derive(Default)]
pub struct StreamHealth {
    failed: AtomicBool,
    errors: AtomicU64,
}

impl StreamHealth {
    /// A stream error: the first one of a stream is logged, the rest only counted.
    pub fn on_error(&self, e: &str) {
        if self.errors.fetch_add(1, Ordering::SeqCst) == 0 {
            eprintln!("filmcraft: audio stream error: {e} (restarting the output; further errors of this stream are not shown)");
            log::warn!("audio stream error: {e}");
        }
        self.failed.store(true, Ordering::SeqCst);
    }
    pub fn failed(&self) -> bool {
        self.failed.load(Ordering::SeqCst)
    }
    pub fn errors(&self) -> u64 {
        self.errors.load(Ordering::SeqCst)
    }
}

/// The buffer size to ask for: the preference when the device accepts it (at least
/// [`ALSA_MIN_BUFFER`] on ALSA), doubled for every rebuild after a failure. `None` = the device
/// default.
pub fn buffer_frames(want: u32, range: Option<(u32, u32)>, alsa: bool, attempt: u32) -> Option<u32> {
    let (min, max) = range?;
    let base = if alsa { want.max(ALSA_MIN_BUFFER) } else { want };
    let size = base.saturating_mul(1u32.checked_shl(attempt.min(8)).unwrap_or(1));
    if min > max {
        return None;
    }
    if (min..=max).contains(&size) {
        Some(size)
    } else if attempt > 0 || alsa {
        // after a failure (or on ALSA) the largest buffer the device has beats its default
        Some(size.clamp(min, max))
    } else {
        None
    }
}

pub struct CpalOut {
    stream: Option<cpal::Stream>,
    played: Arc<AtomicU64>,
    rate: u32,
    hw: AudioHardwarePrefs,
    /// Sequence sample rate for "Attempt to force hardware to document sample rate".
    document_rate: Option<u32>,
    fill: Option<Fill>,
    health: Arc<StreamHealth>,
    /// Rebuilds since `start` and when the last one happened.
    restarts: u32,
    last_restart: Option<Instant>,
}

/// The host named in the settings (empty or unknown = the default host).
fn host(name: &str) -> cpal::Host {
    if !name.is_empty()
        && let Some(id) = cpal::available_hosts().into_iter().find(|h| h.name() == name)
        && let Ok(h) = cpal::host_from_id(id)
    {
        return h;
    }
    cpal::default_host()
}

/// The output device named in the settings (empty or missing = the host's default).
fn output_device(h: &cpal::Host, name: &str) -> Option<cpal::Device> {
    if !name.is_empty()
        && let Ok(mut devs) = h.output_devices()
        && let Some(d) = devs.find(|d| d.name().is_ok_and(|n| n == name))
    {
        return Some(d);
    }
    h.default_output_device()
}

impl CpalOut {
    pub fn new() -> Option<Self> {
        let host = cpal::default_host();
        let dev = host.default_output_device()?;
        let cfg = dev.default_output_config().ok()?;
        Some(Self {
            stream: None,
            played: Arc::new(AtomicU64::new(0)),
            rate: cfg.sample_rate().0,
            hw: AudioHardwarePrefs::default(),
            document_rate: None,
            fill: None,
            health: Arc::new(StreamHealth::default()),
            restarts: 0,
            last_restart: None,
        })
    }

    /// The stream configuration the settings ask for, falling back to the device default.
    fn config(&self, dev: &cpal::Device) -> Result<cpal::SupportedStreamConfig, String> {
        let default = dev.default_output_config().map_err(|e| e.to_string())?;
        let want = if self.hw.force_document_rate { self.document_rate.unwrap_or(self.hw.sample_rate) } else { self.hw.sample_rate };
        let exact = dev.supported_output_configs().ok().and_then(|mut it| {
            it.find(|c| {
                c.sample_format() == cpal::SampleFormat::F32
                    && c.channels() == default.channels()
                    && (c.min_sample_rate().0..=c.max_sample_rate().0).contains(&want)
            })
            .and_then(|c| c.try_with_sample_rate(cpal::SampleRate(want)))
        });
        Ok(exact.unwrap_or(default))
    }

    /// Open and start a stream around `fill`; `attempt` > 0 after a failure (larger buffer).
    fn open(&mut self, fill: Fill, attempt: u32) -> Result<u32, String> {
        self.stream = None;
        let host = host(&self.hw.device_class);
        let alsa = host.id().name().eq_ignore_ascii_case("alsa");
        let dev = output_device(&host, &self.hw.default_output).ok_or("no output device")?;
        let cfg = self.config(&dev)?;
        let channels = (cfg.channels() as usize).max(1);
        let mut config: cpal::StreamConfig = cfg.clone().into();
        let range = match cfg.buffer_size() {
            cpal::SupportedBufferSize::Range { min, max } => Some((*min, *max)),
            cpal::SupportedBufferSize::Unknown => None,
        };
        if let Some(n) = buffer_frames(self.hw.buffer_size, range, alsa, attempt) {
            config.buffer_size = cpal::BufferSize::Fixed(n);
        }
        let health = Arc::new(StreamHealth::default());
        let played = self.played.clone();
        let (h_err, h_cb) = (health.clone(), health.clone());
        let err = move |e: cpal::StreamError| h_err.on_error(&e.to_string());
        let stream = match cfg.sample_format() {
            cpal::SampleFormat::F32 => dev.build_output_stream(
                &config,
                move |buf: &mut [f32], _| {
                    // a panic in the mix must not cross into the audio thread: play silence
                    let ok = catch_unwind(AssertUnwindSafe(|| {
                        let mut f = fill.lock().unwrap_or_else(PoisonError::into_inner);
                        f(buf, channels);
                    }));
                    if ok.is_err() {
                        buf.fill(0.0);
                        h_cb.on_error("the playback mix failed");
                    }
                    played.fetch_add((buf.len() / channels) as u64, Ordering::SeqCst);
                },
                err,
                None,
            ),
            other => return Err(format!("unsupported sample format {other:?}")),
        }
        .map_err(|e| e.to_string())?;
        stream.play().map_err(|e| e.to_string())?;
        self.rate = cfg.sample_rate().0;
        self.stream = Some(stream);
        self.health = health;
        Ok(self.rate)
    }

    /// Errors seen on the current stream (for `filmcraft --smoke`).
    pub fn stream_errors(&self) -> u64 {
        self.health.errors()
    }

    /// Rebuilds since the last `start` (for `filmcraft --smoke`).
    pub fn restarts(&self) -> u32 {
        self.restarts
    }

    /// Rebuild a failed stream (rate-limited, at most [`MAX_RESTARTS`] times per `start`);
    /// drops it for good after that. Returns whether a stream is running.
    fn recover(&mut self) -> bool {
        if self.fill.is_none() {
            return false;
        }
        if self.stream.is_some() && !self.health.failed() {
            return true;
        }
        if self.last_restart.is_some_and(|t| t.elapsed() < RESTART_BACKOFF) {
            return false;
        }
        self.stream = None;
        let Some(fill) = self.fill.clone() else { return false };
        if self.restarts >= MAX_RESTARTS {
            eprintln!("filmcraft: audio output keeps failing; playing without sound (the picture follows the system clock)");
            self.fill = None;
            return false;
        }
        self.restarts += 1;
        self.last_restart = Some(Instant::now());
        match self.open(fill, self.restarts) {
            Ok(_) => true,
            Err(e) => {
                eprintln!("filmcraft: audio output could not be reopened: {e}");
                false
            }
        }
    }
}

impl AudioOut for CpalOut {
    fn start(&mut self, fill: Box<dyn FnMut(&mut [f32], usize) + Send>) -> Result<u32, String> {
        self.stop();
        self.played.store(0, Ordering::SeqCst);
        self.restarts = 0;
        self.last_restart = None;
        let fill: Fill = Arc::new(Mutex::new(fill));
        self.fill = Some(fill.clone());
        let r = self.open(fill, 0);
        if r.is_err() {
            self.fill = None;
        }
        r
    }
    fn stop(&mut self) {
        self.stream = None;
        self.fill = None;
    }
    fn sample_rate(&self) -> u32 {
        self.rate
    }
    fn played_frames(&self) -> Option<u64> {
        // while a failed stream is being rebuilt the clock holds; once given up there is none
        self.fill.as_ref().map(|_| self.played.load(Ordering::SeqCst))
    }
    fn poll(&mut self) {
        self.recover();
    }
    fn devices(&self) -> AudioDevices {
        let h = host(&self.hw.device_class);
        let outputs = h.output_devices().map(|d| d.filter_map(|x| x.name().ok()).collect()).unwrap_or_default();
        let inputs = h.input_devices().map(|d| d.filter_map(|x| x.name().ok()).collect()).unwrap_or_default();
        let output_channels = output_device(&h, &self.hw.default_output).and_then(|d| self.config(&d).ok()).map(|c| c.channels()).unwrap_or(0);
        AudioDevices { hosts: cpal::available_hosts().iter().map(|h| h.name().to_string()).collect(), inputs, outputs, output_channels }
    }
    fn configure(&mut self, hw: &AudioHardwarePrefs, document_rate: Option<u32>) {
        self.hw = hw.clone();
        self.document_rate = document_rate;
        // the rate playback mixes at must be known before `start`
        let host = host(&self.hw.device_class);
        if let Some(dev) = output_device(&host, &self.hw.default_output)
            && let Ok(cfg) = self.config(&dev)
        {
            self.rate = cfg.sample_rate().0;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn alsa_gets_at_least_the_minimum_buffer() {
        assert_eq!(buffer_frames(512, Some((64, 8192)), true, 0), Some(1024));
        assert_eq!(buffer_frames(2048, Some((64, 8192)), true, 0), Some(2048));
        // other hosts keep the preference
        assert_eq!(buffer_frames(512, Some((64, 8192)), false, 0), Some(512));
    }

    #[test]
    fn rebuilds_double_the_buffer_within_the_device_range() {
        assert_eq!(buffer_frames(512, Some((64, 8192)), false, 1), Some(1024));
        assert_eq!(buffer_frames(512, Some((64, 8192)), true, 2), Some(4096));
        assert_eq!(buffer_frames(512, Some((64, 3000)), true, 3), Some(3000), "clamped to the device maximum");
        // hostile / odd values never overflow or panic
        assert_eq!(buffer_frames(u32::MAX, Some((64, 8192)), true, 40), Some(8192));
        assert_eq!(buffer_frames(0, Some((64, 8192)), false, 0), None, "out of range: the device default");
        assert_eq!(buffer_frames(512, Some((9000, 64)), true, 1), None, "an inverted range is ignored");
        assert_eq!(buffer_frames(512, None, true, 1), None);
    }

    #[test]
    fn a_stream_error_is_logged_once_and_marks_the_stream_failed() {
        let h = StreamHealth::default();
        assert!(!h.failed());
        for _ in 0..1000 {
            h.on_error("alsa::poll() returned POLLERR");
        }
        assert!(h.failed());
        assert_eq!(h.errors(), 1000);
    }
}
