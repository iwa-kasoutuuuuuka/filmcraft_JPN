//! The FilmCraft engine façade.
//!
//! Every user-visible action is a command with a stable id (`sequence.addEdit`,
//! `timeline.trim`, `markers.markIn`…) and JSON parameters, dispatched through
//! [`Session::execute`]. The egui UI, the CLI, the control channel and the MCP server all use this
//! one entry point; that is what makes the UI swappable and the whole app agent-drivable.
//!
//! The project is an `Arc<Project>` edited copy-on-write; undo keeps whole-project snapshots (cheap
//! thanks to structural sharing of untouched items).

#![cfg_attr(not(test), deny(clippy::unwrap_used, clippy::expect_used, clippy::panic, clippy::unimplemented, clippy::todo, clippy::unreachable))]

pub mod aaf_omf;
pub mod agent_project;
pub mod anime;
pub mod audio_plugins;
pub mod auto_edit;
pub mod auto_edit_multicam;
pub mod auto_edit_presets;
pub mod autosave;
pub mod autoswitch;
pub mod captions;
pub mod censor;
pub mod charts;
pub mod clip_ops;
pub mod color;
pub mod commands;
pub mod creator;
pub mod demo;
pub mod end_screen;
pub mod essential_sound;
pub mod export_tools;
pub mod finishing;
pub mod graphic_templates;
pub mod graphics;
pub mod highlights;
pub mod interchange;
pub mod keyboard;
pub mod masks;
pub mod media_browser;
pub mod media_pool;
pub mod mixer;
pub mod multicam;
pub mod multicam_speech;
pub mod narration;
pub mod narration_credits;
pub mod panels;
pub mod perf;
pub mod presets;
pub mod previews;
pub mod project_manager;
pub mod project_panel;
pub mod project_tools;
pub mod proxies;
pub mod publish;
pub mod reactions;
pub mod reactions_sfx;
pub mod relink;
pub mod remix;
pub mod restore;
pub mod scene_detect;
pub mod scopes;
pub mod script_tools;
pub mod sequence_extras;
pub mod sequence_tools;
pub mod settings;
pub mod shortcut_presets;
pub mod shortcuts;
pub mod silence;
pub mod speech_synth;
pub mod sync;
pub mod text_style;
pub mod transcript;
pub mod translate;
pub mod trim;
pub mod vertical;
pub mod voiceover;

use std::sync::Arc;

use filmcraft_edit::EditCtx;
use filmcraft_project::{ClipId, ItemId, Project, Sequence, TrackId, TrackKind};
use filmcraft_time::{FrameRate, Tick};
use serde::{Deserialize, Serialize};
use serde_json::Value;

pub use commands::{CommandSpec, command_specs, find as find_command};
pub use filmcraft_export as export;
pub use filmcraft_project as project;
pub use filmcraft_render as render;
pub use filmcraft_time as time;
pub use media_pool::MediaPool;

/// The OS temp folder; `/tmp` on wasm32, where `std::env::temp_dir()` panics ("no filesystem on
/// this platform"). Use this instead of `std::env::temp_dir()` in any code the web build runs.
pub fn temp_dir() -> std::path::PathBuf {
    if cfg!(target_arch = "wasm32") { std::path::PathBuf::from("/tmp") } else { std::env::temp_dir() }
}

#[derive(Debug, thiserror::Error)]
pub enum EngineError {
    #[error("unknown command `{0}`")]
    UnknownCommand(String),
    #[error("command `{0}` is not available right now: {1}")]
    Disabled(String, String),
    #[error("invalid parameters for `{cmd}`: {msg}")]
    BadParams { cmd: String, msg: String },
    #[error("no active sequence")]
    NoSequence,
    #[error("edit failed: {0}")]
    Edit(#[from] filmcraft_edit::EditError),
    #[error("media: {0}")]
    Media(#[from] filmcraft_media::MediaError),
    #[error("{0}")]
    Other(String),
}

pub type Result<T> = std::result::Result<T, EngineError>;

/// Longest stretch of audio one operation decodes into memory at once (6 hours): a damaged
/// project's durations must not turn into an allocation that aborts the app.
pub(crate) const MAX_DECODE_SECONDS: i64 = 6 * 3600;

/// First sample and sample count (per channel) of `start..end` at `rate` samples a second;
/// refused above [`MAX_DECODE_SECONDS`] (counted at 192 kHz at most).
pub(crate) fn decode_span(start: filmcraft_time::Tick, end: filmcraft_time::Tick, rate: i64) -> Result<(i64, usize)> {
    let first = start.to_units_floor(rate);
    let n = end.to_units_floor(rate).saturating_sub(first).max(0);
    if n > rate.clamp(1, 192_000).saturating_mul(MAX_DECODE_SECONDS) {
        return Err(EngineError::Other(format!("the audio is longer than {} hours", MAX_DECODE_SECONDS / 3600)));
    }
    Ok((first, usize::try_from(n).unwrap_or(0)))
}

/// Host services (file access, clipboard…) injected by the frontend.
pub trait Services: Send + Sync {
    fn read_file(&self, path: &str) -> std::io::Result<Vec<u8>>;
    fn write_file(&self, path: &str, data: &[u8]) -> std::io::Result<()>;
    /// Size of a file in bytes (an error when it is missing). Hosts should override this: the
    /// default reads the whole file.
    fn file_size(&self, path: &str) -> std::io::Result<u64> {
        self.read_file(path).map(|b| b.len() as u64)
    }
    /// Up to `len` bytes of a file starting at `offset` (fewer at the end of the file).
    fn read_range(&self, path: &str, offset: u64, len: usize) -> std::io::Result<Vec<u8>> {
        let b = self.read_file(path)?;
        let a = (offset as usize).min(b.len());
        Ok(b[a..(a + len).min(b.len())].to_vec())
    }
    /// A random-access reader for a media file, so containers are opened without reading the
    /// whole file (web: `Blob` range reads). `None`: the host has none; media are read whole.
    fn reader(&self, _path: &str) -> Option<std::io::Result<filmcraft_media::SharedReader>> {
        None
    }
    /// File names in a directory (image sequence detection). `None`: the host cannot list
    /// directories; sequences are then found by probing consecutive frame numbers.
    fn list_dir(&self, _dir: &str) -> Option<std::io::Result<Vec<String>>> {
        None
    }
    /// A loader the media pool keeps for reading files later (image sequence frames on demand).
    /// `None`: the frames are read when the sequence is opened.
    fn file_loader(&self) -> Option<filmcraft_media::sequence::FrameLoader> {
        None
    }
    /// Exports are encoded in memory and handed to [`Services::write_file`] (hosts without a
    /// filesystem, e.g. the web: the file is then offered as a download). Otherwise they stream
    /// to the output path.
    fn export_in_memory(&self) -> bool {
        false
    }
    /// Entries of a directory with their kind, size and date (the Media Browser). The default
    /// derives them from [`Services::list_dir`] (every name a file).
    fn list_entries(&self, dir: &str) -> Option<std::io::Result<Vec<media_browser::DirEntry>>> {
        self.list_dir(dir).map(|r| r.map(|names| names.into_iter().map(|name| media_browser::DirEntry { name, ..Default::default() }).collect()))
    }
    /// Drives and network locations (Media Browser ▸ Local Drives / Network).
    fn volumes(&self) -> Vec<media_browser::Volume> {
        Vec::new()
    }
    /// The user's home directory (where the Media Browser starts).
    fn home_dir(&self) -> Option<String> {
        None
    }
}

/// Native filesystem services.
pub struct FsServices;
impl Services for FsServices {
    fn read_file(&self, path: &str) -> std::io::Result<Vec<u8>> {
        std::fs::read(path)
    }
    fn write_file(&self, path: &str, data: &[u8]) -> std::io::Result<()> {
        // Atomic + durable: temp file in the same directory, fsync, rename, fsync the directory.
        filmcraft_format::atomic_write(std::path::Path::new(path), data)
    }
    fn file_size(&self, path: &str) -> std::io::Result<u64> {
        let m = std::fs::metadata(path)?;
        if m.is_file() { Ok(m.len()) } else { Err(std::io::Error::new(std::io::ErrorKind::NotFound, format!("{path} is not a file"))) }
    }
    fn list_dir(&self, dir: &str) -> Option<std::io::Result<Vec<String>>> {
        let dir = if dir.is_empty() { "." } else { dir };
        Some(std::fs::read_dir(dir).map(|rd| rd.flatten().map(|e| e.file_name().to_string_lossy().to_string()).collect()))
    }
    fn file_loader(&self) -> Option<filmcraft_media::sequence::FrameLoader> {
        Some(std::sync::Arc::new(|p: &str| std::fs::read(p)))
    }
    fn list_entries(&self, dir: &str) -> Option<std::io::Result<Vec<media_browser::DirEntry>>> {
        Some(media_browser::std_list_entries(dir))
    }
    fn volumes(&self) -> Vec<media_browser::Volume> {
        media_browser::std_volumes()
    }
    fn home_dir(&self) -> Option<String> {
        media_browser::std_home_dir()
    }
    fn read_range(&self, path: &str, offset: u64, len: usize) -> std::io::Result<Vec<u8>> {
        use std::io::{Read, Seek, SeekFrom};
        let mut f = std::fs::File::open(path)?;
        f.seek(SeekFrom::Start(offset))?;
        let mut out = Vec::with_capacity(len);
        f.take(len as u64).read_to_end(&mut out)?;
        Ok(out)
    }
}

/// Undo history of whole-project snapshots.
#[derive(Clone, Default)]
pub struct History {
    pub undo: Vec<(String, Arc<Project>)>,
    pub redo: Vec<(String, Arc<Project>)>,
    /// Labels of all applied states, oldest first (History panel).
    pub limit: usize,
    /// Key of the last [`Session::edit_merged`] step: a continuous gesture (a fader drag) with the
    /// same key folds into that one undo step.
    pub merge_key: Option<String>,
}

impl History {
    pub fn can_undo(&self) -> bool {
        !self.undo.is_empty()
    }
    pub fn can_redo(&self) -> bool {
        !self.redo.is_empty()
    }
}

/// Source patching / track targeting (the track header "V1/A1" source buttons + target toggles).
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Targeting {
    /// Timeline tracks targeted for navigation / paste / match frame.
    pub targeted: Vec<TrackId>,
    /// Destination track for the source's video (source patch), None = unpatched.
    pub video_dest: Option<TrackId>,
    pub audio_dest: Option<TrackId>,
}

/// Editing state that commands depend on (not project data, but headless-relevant).
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct EditorState {
    pub active_sequence: Option<ItemId>,
    /// Playhead per sequence.
    pub playheads: std::collections::BTreeMap<ItemId, Tick>,
    /// Item loaded in the Source monitor and its playhead (media time).
    pub source_item: Option<ItemId>,
    pub source_playhead: Tick,
    /// Selected timeline items.
    pub selection: Vec<ClipId>,
    /// Selected project panel items.
    pub project_selection: Vec<ItemId>,
    pub targeting: std::collections::BTreeMap<ItemId, Targeting>,
    pub snapping: bool,
    pub linked_selection: bool,
    /// Open sequences (timeline tabs), in tab order.
    pub open_sequences: Vec<ItemId>,
    /// Timeline clipboard (serialized track items with their relative track index).
    #[serde(skip)]
    pub clipboard: Vec<(TrackKind, usize, filmcraft_project::TrackItem)>,
    pub default_video_transition: String,
    pub default_audio_transition: String,
    /// Selected edit points (trim mode).
    #[serde(default)]
    pub edit_points: Vec<trim::EditPoint>,
    /// Trim Monitor Out/In shift counters for the selected edit point.
    #[serde(default)]
    pub trim_shift: trim::TrimShift,
    /// Selected captions (caption tracks / Captions panel).
    #[serde(default)]
    pub caption_selection: Vec<ClipId>,
    /// Selected layers (indices among the graphic layers, 0 = back) of the selected graphic clip.
    #[serde(default)]
    pub graphic_layers: Vec<usize>,
    /// The mask being edited on the Program monitor (Effect Controls selection).
    #[serde(default)]
    pub selected_mask: Option<masks::MaskSel>,
    /// Multi-Camera Audio Follows Video: switching a multi-camera clip's angle switches its linked
    /// audio clips too.
    #[serde(default)]
    pub multicam_audio_follows_video: bool,
    /// Multi-Camera view settings: grid layout and page, selection order, preview monitor,
    /// playback quality, transmit.
    #[serde(default)]
    pub multicam_view: multicam::MulticamView,
    /// Audio Clip Mixer automation mode per audio track (track id → mode; missing = Read):
    /// Latch / Touch / Write record the clip Volume and Panner moves as clip keyframes.
    #[serde(default)]
    pub clip_mixer_modes: std::collections::BTreeMap<u64, filmcraft_project::AutomationMode>,
    /// Sequence ▸ Selection Follows Playhead: moving the playhead selects the clips under it on
    /// targeted tracks.
    #[serde(default)]
    pub selection_follows_playhead: bool,
    /// Sequence ▸ Show Through Edits: the timeline marks cuts between continuous pieces of a clip.
    #[serde(default)]
    pub show_through_edits: bool,
    /// Markers ▸ Ripple Sequence Markers: ripple edits move (and delete) sequence markers too.
    #[serde(default)]
    pub ripple_sequence_markers: bool,
    /// Markers ▸ Copy Paste Includes Sequence Markers.
    #[serde(default)]
    pub copy_paste_sequence_markers: bool,
    /// Marker colours hidden in the Markers panel (Show All Marker Colors clears this).
    #[serde(default)]
    pub hidden_marker_colors: Vec<filmcraft_project::Label>,
    /// Sequence markers copied with the clipboard clips (start relative to the copied range).
    #[serde(skip)]
    pub clipboard_markers: Vec<filmcraft_project::Marker>,
    /// The last Edit ▸ Find… (Find Next continues it).
    #[serde(default)]
    pub find: Option<project_tools::FindState>,
}

/// Events for frontends (drained each frame).
#[derive(Clone, Debug, PartialEq, Serialize)]
pub enum Event {
    ProjectChanged { revision: u64 },
    Toast { message: String, error: bool },
    OpenSequence(ItemId),
    OpenSource(ItemId),
}

pub struct Session {
    pub project: Arc<Project>,
    pub history: History,
    pub revision: u64,
    pub saved_revision: u64,
    pub path: Option<String>,
    pub state: EditorState,
    pub media: Arc<MediaPool>,
    pub services: Arc<dyn Services>,
    pub events: Vec<Event>,
    /// Commands executed (for macros/debugging): (id, params).
    pub journal: Vec<(String, Value)>,
    /// Background jobs (exports, render previews…).
    pub jobs: Vec<Job>,
    /// User preferences (`prefs.*` commands) and where they persist (None = not persisted).
    pub prefs: autosave::Preferences,
    pub prefs_path: Option<std::path::PathBuf>,
    /// The data directory this session was given (`--data-dir`; None = the default one,
    /// `autosave::default_data_dir`). Downloaded speech models live under it.
    pub data_dir: Option<std::path::PathBuf>,
    /// Auto-save ring + crash-recovery journal (native frontends start it; None = off).
    pub persistence: Option<autosave::Persistence>,
    /// Schema version of the file at `path` as found on disk (older = upgraded on load; the first
    /// save over it keeps a backup of the original).
    pub loaded_schema: u32,
    /// Render preview files + render-bar segments (shared with the frontend's frame workers).
    pub previews: Arc<previews::PreviewStore>,
    /// Audio Track Mixer automation pass in progress.
    pub mixrec: mixer::Recorder,
    /// Multi-camera live switching pass in progress.
    pub mcrec: multicam::Recorder,
    /// Voice-over recording: the input device and the take in progress.
    pub voiceover: voiceover::VoiceOver,
    /// Narration (text-to-speech): cached voice lists, audio rendered in the background.
    pub narration: narration::NarrationState,
    /// Dynamic (J/K/L) trimming and trim-mode loop playback in progress.
    pub trim_play: trim::TrimPlayback,
    /// Keyboard shortcuts (active bindings, presets; `shortcuts.*` commands).
    pub shortcuts: shortcuts::Shortcuts,
    /// Missing / offline media found by the last scan (Link Media dialog).
    pub offline: relink::OfflineState,
    /// Proxy / ingest / project-manager jobs whose results still have to be applied to the project.
    pub media_jobs: Vec<proxies::PendingJob>,
    /// Mask tracking jobs whose keyframes are still being written.
    pub mask_jobs: Vec<masks::PendingTrack>,
    /// Scene Edit Detection jobs whose results are applied when they finish.
    pub scene_jobs: Vec<scene_detect::PendingScene>,
    /// Running Auto Switch by Speaker analyses (applied by [`autoswitch::poll`]).
    pub autoswitch_jobs: Vec<autoswitch::PendingSwitch>,
    /// Effect presets (built-in + the user's, persisted in the data directory).
    pub presets: presets::PresetLibrary,
    /// Saved Auto Edit settings (persisted in the data directory).
    pub auto_edit_presets: auto_edit_presets::AutoEditPresets,
    /// Export presets (built-in + the user's, persisted in the data directory) and favourites.
    pub export_presets: export_tools::ExportPresetLibrary,
    /// The export queue (session state, not saved with the project).
    pub export_queue: export_tools::ExportQueue,
    /// Exports run a batch at a time by [`Session::pump_jobs`] (hosts without threads: web).
    pub stepped: Vec<SteppedJob>,
    /// Speech recogniser for `transcript.generate` (None = the Whisper model named by the command,
    /// feature `whisper`). Hosts and tests install one here.
    pub transcriber: Option<Arc<dyn filmcraft_speech::Transcriber>>,
    /// Speech synthesiser for `speech.synthesize` (None = the Qwen3-TTS helper script run as an
    /// external process). Hosts and tests install one here.
    pub synthesizer: Option<Arc<dyn filmcraft_speech::Synthesizer>>,
    /// How caption translation reaches a local translation server (None = the built-in HTTP
    /// client). Hosts and tests install one here.
    pub http_json: Option<Arc<dyn translate::HttpJson>>,
    /// The Events panel log: failed commands, job results, auto-save errors, messages.
    pub log: panels::EventLog,
    /// Media Browser navigation (directory, back / forward history, selected files).
    pub browser: media_browser::BrowserState,
    /// Nesting depth of [`Session::execute`] (commands that run other commands).
    exec_depth: u32,
    /// Parameters the last top-level command was given that it does not take (ignored). Agents
    /// get them back as `warnings` (a misspelt key, e.g. `volume` for `volumeDb`, used to be
    /// ignored without a word).
    pub last_unknown_params: Vec<String>,
    /// The frontend is playing a monitor (set every frame by the UI). With Settings ▸ Playback ▸
    /// "Pause Media Encoder queue during playback" the export queue starts no new export while it
    /// is set (an export already encoding finishes).
    pub playback_active: bool,
    /// The interface is in Japanese (set by the UI from Settings ▸ Appearance ▸ Language). With
    /// Settings ▸ Graphics ▸ default font on Automatic (empty), new text, captions and charts
    /// then use the bundled Japanese face, so Latin and Japanese characters match.
    pub japanese_text: bool,
    /// The operating system's language as a BCP 47 tag (`ja-JP`), when the host knows it (the
    /// desktop app and the CLI set it). Settings ▸ Appearance ▸ Language "Auto" follows it where
    /// the engine itself writes text in the interface language (the narration credit heading).
    pub system_language: Option<String>,
    /// Save the project after a successful export (headless CLI / MCP sessions: agents get a
    /// `.fcproj` beside their video; see [`agent_project`]). Off in the desktop app; commands
    /// override it with `saveProject`.
    pub save_project_on_export: bool,
    /// Open audio plug-in editor windows (`audioPlugins.openEditor`; pumped by
    /// [`Session::poll_persistence`]).
    pub plugin_editors: Vec<audio_plugins::OpenEditor>,
}

/// An export advanced a batch at a time on the host's thread ([`Session::pump_jobs`]).
pub struct SteppedJob {
    pub job: u64,
    pub exporter: filmcraft_export::Exporter,
    pub provider: media_pool::PoolProvider,
    pub progress: Arc<filmcraft_export::Progress>,
    pub result: Arc<std::sync::Mutex<Option<std::result::Result<filmcraft_export::Report, String>>>>,
}

/// A background job with shared progress.
#[derive(Clone)]
pub struct Job {
    pub id: u64,
    pub label: String,
    pub progress: Arc<filmcraft_export::Progress>,
    pub result: Arc<std::sync::Mutex<Option<std::result::Result<filmcraft_export::Report, String>>>>,
}

impl Job {
    pub fn to_json(&self) -> Value {
        use std::sync::atomic::Ordering;
        let res = self.result.lock().unwrap_or_else(|e| e.into_inner()).clone();
        serde_json::json!({
            "id": self.id,
            "label": self.label,
            "progress": self.progress.fraction(),
            "done": self.progress.done.load(Ordering::Relaxed),
            "total": self.progress.total.load(Ordering::Relaxed),
            "status": self.progress.status.lock().unwrap_or_else(|e| e.into_inner()).clone(),
            "finished": res.is_some(),
            "result": match res { Some(Ok(r)) => serde_json::to_value(r).unwrap_or_default(), Some(Err(e)) => serde_json::json!({"error": e}), None => Value::Null },
        })
    }
}

impl Default for Session {
    fn default() -> Self {
        Self::new(Arc::new(FsServices))
    }
}

impl Session {
    pub fn new(services: Arc<dyn Services>) -> Self {
        Self {
            project: Arc::new(Project::new("Untitled")),
            history: History { limit: 200, ..Default::default() },
            revision: 1,
            saved_revision: 1,
            path: None,
            state: EditorState {
                snapping: true,
                linked_selection: true,
                default_video_transition: "cross_dissolve".into(),
                default_audio_transition: "constant_power".into(),
                ..Default::default()
            },
            media: Arc::new(MediaPool::default()),
            services,
            events: Vec::new(),
            journal: Vec::new(),
            jobs: Vec::new(),
            prefs: Default::default(),
            prefs_path: None,
            data_dir: None,
            persistence: None,
            loaded_schema: filmcraft_format::SCHEMA_VERSION,
            previews: Arc::new(previews::PreviewStore::temp()),
            mixrec: Default::default(),
            mcrec: Default::default(),
            voiceover: Default::default(),
            narration: Default::default(),
            trim_play: Default::default(),
            shortcuts: shortcuts::Shortcuts::new(),
            offline: Default::default(),
            media_jobs: Vec::new(),
            mask_jobs: Vec::new(),
            scene_jobs: Vec::new(),
            autoswitch_jobs: Vec::new(),
            presets: Default::default(),
            auto_edit_presets: Default::default(),
            export_presets: Default::default(),
            export_queue: Default::default(),
            stepped: Vec::new(),
            transcriber: None,
            synthesizer: None,
            http_json: None,
            log: Default::default(),
            browser: Default::default(),
            exec_depth: 0,
            last_unknown_params: Vec::new(),
            playback_active: false,
            japanese_text: false,
            system_language: None,
            save_project_on_export: false,
            plugin_editors: Vec::new(),
        }
    }

    /// The font family new text layers, caption tracks and charts start with: Settings ▸
    /// Graphics ▸ default font, or on Automatic (empty) the bundled Japanese face when the
    /// interface is Japanese ([`Session::japanese_text`]), else the default Latin face.
    pub fn default_text_font(&self) -> String {
        let chosen = self.prefs.graphics.default_font.trim();
        if !chosen.is_empty() {
            return chosen.to_string();
        }
        if self.japanese_text { filmcraft_text::fonts::JAPANESE_FAMILY } else { filmcraft_text::fonts::DEFAULT_FAMILY }.to_string()
    }

    /// Advance stepped jobs ([`SteppedJob`]) for up to `budget` (at least one step). Returns
    /// whether jobs remain. A job whose media is still loading waits for the next call.
    pub fn pump_jobs(&mut self, budget: std::time::Duration) -> bool {
        export_tools::pump_queue(self, false);
        let t0 = web_time::Instant::now();
        while let Some(j) = self.stepped.first_mut() {
            match j.exporter.step(&j.provider, &j.progress) {
                Ok(filmcraft_export::Step::Progress) => {}
                Ok(filmcraft_export::Step::Pending) => return true,
                Ok(filmcraft_export::Step::Done(r)) => {
                    *j.result.lock().unwrap_or_else(|e| e.into_inner()) = Some(Ok(r));
                    self.stepped.remove(0);
                }
                Err(e) => {
                    let e = e.to_string();
                    *j.progress.error.lock().unwrap_or_else(|x| x.into_inner()) = Some(e.clone());
                    j.progress.finished.store(true, std::sync::atomic::Ordering::Relaxed);
                    *j.result.lock().unwrap_or_else(|x| x.into_inner()) = Some(Err(e));
                    self.stepped.remove(0);
                }
            }
            if t0.elapsed() >= budget {
                break;
            }
        }
        !self.stepped.is_empty() || self.export_queue.is_active()
    }

    /// Start auto-save and the crash-recovery journal (native frontends). Loads preferences from
    /// the data directory and finds unsaved changes left by sessions that died
    /// ([`Session::recovery_candidates`]).
    pub fn start_autosave(&mut self, cfg: autosave::AutosaveConfig) -> std::io::Result<()> {
        let prefs_path = cfg.data_dir.join("preferences.json");
        self.prefs = autosave::Preferences::load(&prefs_path);
        self.prefs.apply_hardware_decoding();
        self.media.set_use_proxies(self.prefs.media.enable_proxies);
        self.shortcuts.set_dir(&cfg.data_dir);
        self.presets.set_dir(&cfg.data_dir);
        let _ = self.auto_edit_presets.set_dir(&cfg.data_dir);
        self.export_presets.set_dir(&cfg.data_dir);
        self.prefs_path = Some(prefs_path);
        self.data_dir = Some(cfg.data_dir.clone());
        self.apply_media_cache();
        self.persistence = Some(autosave::Persistence::start(&cfg, self.prefs.auto_save.clone())?);
        self.sync_persistence();
        Ok(())
    }

    /// Clean shutdown: flush and stop the worker. Unsaved changes stay in the journal (offered on
    /// the next launch); otherwise the session's journal directory is removed.
    pub fn shutdown(&mut self) {
        self.sync_persistence();
        if let Some(p) = self.persistence.take() {
            p.close();
        }
    }

    pub fn recovery_candidates(&self) -> &[autosave::RecoveryCandidate] {
        self.persistence.as_ref().map(|p| p.candidates.as_slice()).unwrap_or(&[])
    }

    /// Unsaved changes the app should ask about at launch: those not snoozed with "Not Now".
    pub fn recovery_prompt_due(&self) -> bool {
        self.recovery_candidates().iter().any(|c| !c.snoozed)
    }

    /// Tell the worker about the current project state if it changed (cheap: an `Arc` clone and a
    /// channel send; serialization happens on the worker). Called after every command.
    pub fn sync_persistence(&mut self) {
        let dirty = self.is_dirty();
        let Some(p) = self.persistence.as_mut() else { return };
        let cur = autosave::Sent { revision: self.revision, saved_revision: self.saved_revision, path: self.path.clone() };
        if p.last_sent.as_ref() == Some(&cur) {
            return;
        }
        if dirty {
            p.send_dirty(self.project.clone(), self.revision, self.path.clone());
        } else {
            p.send_clean();
        }
        p.last_sent = Some(cur);
    }

    /// Apply worker notifications (call regularly, e.g. once per UI frame). Also applies the
    /// results of finished proxy / ingest jobs.
    pub fn poll_persistence(&mut self) {
        proxies::poll(self);
        masks::poll(self);
        scene_detect::poll(self);
        autoswitch::poll(self);
        audio_plugins::pump_editors(self);
        export_tools::pump_queue(self, false);
        panels::log_jobs(self);
        // why a stream plays in software (once per reason): otherwise playback is just slow
        for why in filmcraft_codecs::hw::take_declined_reasons() {
            self.log.push(
                panels::Level::Warning,
                "playback",
                format!("Hardware decoding unavailable for {why}. Playback and export decode it in software, which is slower."),
            );
        }
        let Some(p) = self.persistence.as_mut() else { return };
        for ev in p.drain_events() {
            match ev {
                autosave::WorkerEvent::SavedProject { path, revision } => {
                    if self.path.as_deref() == Some(path.as_str()) && revision > self.saved_revision && revision <= self.revision {
                        self.saved_revision = revision;
                    }
                }
                autosave::WorkerEvent::Error(m) => {
                    self.log.push(panels::Level::Error, "autosave", m.clone());
                    self.events.push(Event::Toast { message: m, error: true });
                }
                _ => {}
            }
        }
        self.sync_persistence();
    }

    /// Replace preferences (persisting them and updating the worker).
    pub fn set_prefs(&mut self, p: autosave::Preferences) -> std::io::Result<()> {
        let cache_changed = self.prefs.media_cache != p.media_cache;
        self.prefs = p;
        self.prefs.apply_hardware_decoding();
        if cache_changed {
            self.apply_media_cache();
        }
        if self.media.use_proxies() != self.prefs.media.enable_proxies {
            self.media.set_use_proxies(self.prefs.media.enable_proxies);
            self.bump_view();
        }
        if let Some(w) = &self.persistence {
            w.set_prefs(self.prefs.auto_save.clone());
        }
        match &self.prefs_path {
            Some(path) => self.prefs.save(path),
            None => Ok(()),
        }
    }

    /// Keep render previews next to the saved project (moves an unsaved project's previews).
    pub fn previews_follow_path(&mut self) {
        if let Some(p) = &self.path
            && !cfg!(target_arch = "wasm32")
        {
            self.previews.move_to(project_tools::previews_dir(self).unwrap_or_else(|| previews::dir_for_project(p)));
        }
    }

    /// A change of what the project *looks like* that isn't an edit (proxies toggled): bumps the
    /// revision so frame caches refresh, without marking a clean project as modified.
    pub fn bump_view(&mut self) {
        let clean = !self.is_dirty();
        self.bump();
        if clean {
            self.saved_revision = self.revision;
        }
    }

    pub fn is_dirty(&self) -> bool {
        self.revision != self.saved_revision
    }

    /// Whether `spec` can run with these parameters. Explicit targets (`clips` / `clip`, `items` /
    /// `item`) stand in for the timeline / Project panel selection, so a CLI or MCP caller that
    /// names its targets needs no selection step first; every other prerequisite still applies.
    fn enabled_for(&mut self, spec: &commands::CommandSpec, params: &Value) -> std::result::Result<(), String> {
        let first = (spec.enabled)(self);
        if first.is_ok() {
            return first;
        }
        let ids = |list: &str, one: &str| -> Option<Vec<u64>> {
            if !spec.params.contains(&format!("\"{list}\"")) && !spec.params.contains(&format!("\"{one}\"")) {
                return None;
            }
            match (params.get(list).and_then(Value::as_array), params.get(one).and_then(Value::as_u64)) {
                (Some(a), _) => Some(a.iter().filter_map(Value::as_u64).collect::<Vec<_>>()).filter(|v| !v.is_empty()),
                (None, Some(id)) => Some(vec![id]),
                (None, None) => None,
            }
        };
        let (clips, items) = (ids("clips", "clip"), ids("items", "item"));
        if clips.is_none() && items.is_none() {
            return first;
        }
        let saved = (self.state.selection.clone(), self.state.project_selection.clone());
        if let Some(c) = clips {
            self.state.selection = c.into_iter().map(ClipId).collect();
        }
        if let Some(i) = items {
            self.state.project_selection = i.into_iter().map(ItemId).collect();
        }
        let r = (spec.enabled)(self);
        (self.state.selection, self.state.project_selection) = saved;
        r
    }

    /// Run a command by id.
    pub fn execute(&mut self, id: &str, params: Value) -> Result<Value> {
        let spec = commands::find(id).ok_or_else(|| EngineError::UnknownCommand(id.to_string()))?;
        if self.exec_depth == 0 && spec.journal && self.trim_play.active() {
            self.settle_trim_playback(id);
        }
        if let Err(why) = self.enabled_for(spec, &params) {
            let e = EngineError::Disabled(id.to_string(), why);
            if self.exec_depth == 0 {
                self.log.push(panels::Level::Warning, id, e.to_string());
            }
            return Err(e);
        }
        if self.exec_depth == 0 {
            self.last_unknown_params = commands::unknown_params(spec, &params);
        }
        // One command is one undo step: the steps its nested commands push are folded into one,
        // and a command that fails leaves nothing behind (Undo used to step through a command's
        // parts, e.g. Add Caption's new track, or Set Look's added Lumetri)
        let history_cmd = matches!(id, "edit.undo" | "edit.redo") || id.starts_with("history.");
        // (while a command runs, `edit` does not evict old steps, so `mark` and the marks nested
        // commands take with `collapse_history` stay valid however long the history is; the
        // history is trimmed to its limit once the command is done)
        let mark = (self.exec_depth == 0 && !history_cmd).then_some(self.history.undo.len());
        self.exec_depth += 1;
        // Last-resort guard: a panic in a command (a bug that escaped the never-crash rules)
        // becomes an error for the caller (UI, CLI, control channel, MCP) instead of taking the
        // session and its unsaved project down. The panic hook has logged where it happened.
        let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| (spec.run)(self, &params)))
            .unwrap_or_else(|_| Err(EngineError::Other(format!("internal error in `{id}` (see the crash log); the command did not complete"))));
        self.exec_depth -= 1;
        if let Some(mark) = mark
            && self.history.undo.len() > mark
        {
            if r.is_err() {
                if let Some((_, before)) = self.history.undo.get(mark).cloned() {
                    self.project = before;
                    self.history.undo.truncate(mark);
                    self.bump();
                }
            } else if self.history.undo.len() > mark + 1 {
                clip_ops::collapse_history(self, mark, spec.label.trim_end_matches('…'));
            }
        }
        if self.exec_depth == 0 {
            self.trim_history();
        }
        // source graphics: an edited instance updates the shared layers and the other instances
        if r.is_ok() && spec.journal && id.starts_with("graphics.") && !self.project.source_graphics.is_empty() {
            graphic_templates::sync_source_graphics(self);
        }
        if self.exec_depth == 0
            && let Err(e) = &r
        {
            self.log.push(panels::Level::Error, id, e.to_string());
        }
        self.sync_persistence();
        // playback reads the newest snapshot (mixer moves, mutes… are heard while playing)
        self.previews.live.publish_project(self.project.clone());
        if r.is_ok() && spec.journal {
            self.journal.push((id.to_string(), params));
            if self.journal.len() > 10_000 {
                self.journal.drain(..1000);
            }
        }
        r
    }

    /// Another command arrives while trim-mode playback runs: a dynamic trim is committed first
    /// (so e.g. Undo undoes it as one step); loop playback stops unless it is a trim command.
    fn settle_trim_playback(&mut self, id: &str) {
        const LIVE: [&str; 5] = ["trim.shuttle", "trim.tick", "trim.shuttleStop", "trim.cancelDynamic", "trim.playAround"];
        if LIVE.contains(&id) {
            return;
        }
        if self.trim_play.dynamic.is_some() {
            trim::commit(self);
        }
        if !id.starts_with("trim.") {
            self.trim_play.around = None;
        }
    }

    pub fn is_enabled(&self, id: &str) -> bool {
        commands::find(id).is_some_and(|c| (c.enabled)(self).is_ok())
    }

    /// Apply an undoable project edit. The closure gets a mutable copy; on error nothing changes.
    pub fn edit<R>(&mut self, label: &str, f: impl FnOnce(&mut Project, &mut EditorState) -> Result<R>) -> Result<R> {
        let mut p = (*self.project).clone();
        let mut st = self.state.clone();
        let r = f(&mut p, &mut st)?;
        let old = std::mem::replace(&mut self.project, Arc::new(p));
        self.history.undo.push((label.to_string(), old));
        // inside a command the oldest steps stay until it is done (see `execute`): evicting now
        // would shift the indices the command folds its steps by
        if self.exec_depth == 0 {
            self.trim_history();
        }
        self.history.redo.clear();
        self.history.merge_key = None;
        self.state = st;
        self.bump();
        Ok(r)
    }

    /// Drop the oldest undo steps beyond the history limit.
    fn trim_history(&mut self) {
        let over = self.history.undo.len().saturating_sub(self.history.limit);
        if over > 0 {
            self.history.undo.drain(..over);
        }
    }

    /// Like [`Session::edit`], but consecutive calls with the same `key` (and no other edit in
    /// between) share one undo step: dragging a control is one undoable change.
    pub fn edit_merged<R>(&mut self, label: &str, key: &str, f: impl FnOnce(&mut Project, &mut EditorState) -> Result<R>) -> Result<R> {
        let merge = self.history.merge_key.as_deref() == Some(key) && self.history.undo.last().is_some_and(|u| u.0 == label);
        if !merge {
            let r = self.edit(label, f)?;
            self.history.merge_key = Some(key.to_string());
            return Ok(r);
        }
        let mut p = (*self.project).clone();
        let mut st = self.state.clone();
        let r = f(&mut p, &mut st)?;
        self.project = Arc::new(p);
        self.state = st;
        self.bump();
        Ok(r)
    }

    /// Edit the active sequence with the edit-algebra context.
    pub fn edit_sequence<R>(&mut self, label: &str, f: impl FnOnce(&mut Sequence, &mut EditCtx, &mut EditorState) -> Result<R>) -> Result<R> {
        let seq_id = self.state.active_sequence.ok_or(EngineError::NoSequence)?;
        let media = self.media.clone();
        self.edit(label, move |p, st| {
            let project_snapshot = std::sync::Arc::new(p.clone());
            let snap = project_snapshot.clone();
            let durations = move |id: ItemId| -> Option<Tick> { media_duration(&project_snapshot, &media, id) };
            let starts = move |id: ItemId| media_start(&snap, id);
            let min = p.sequence(seq_id).map(|s| s.settings.frame_rate.frame_duration()).unwrap_or(Tick(1));
            let mut next = p.next_id;
            let r = {
                let seq = p.sequence_mut(seq_id).ok_or(EngineError::NoSequence)?;
                let mut ctx = EditCtx { next_id: &mut next, media_duration: &durations, media_start: &starts, min_duration: min };
                f(seq, &mut ctx, st)?
            };
            p.next_id = next;
            if let Some(s) = p.sequence(seq_id) {
                s.check().map_err(EngineError::Other)?;
            }
            Ok(r)
        })
    }

    pub fn undo(&mut self) -> Option<String> {
        let (label, prev) = self.history.undo.pop()?;
        self.history.merge_key = None;
        let cur = std::mem::replace(&mut self.project, prev);
        self.history.redo.push((label.clone(), cur));
        self.fix_state();
        self.bump();
        Some(label)
    }

    pub fn redo(&mut self) -> Option<String> {
        let (label, next) = self.history.redo.pop()?;
        self.history.merge_key = None;
        let cur = std::mem::replace(&mut self.project, next);
        self.history.undo.push((label.clone(), cur));
        self.fix_state();
        self.bump();
        Some(label)
    }

    /// Drop dangling references after undo/redo/delete.
    pub fn fix_state(&mut self) {
        let p = self.project.clone();
        if let Some(m) = self.state.selected_mask {
            let ok =
                self.active_sequence().and_then(|q| q.find_item(m.clip)).and_then(|(_, it)| it.effects.get(m.effect)).is_some_and(|e| m.mask < e.masks.len());
            if !ok {
                self.state.selected_mask = None;
            }
        }
        if let Some(s) = self.state.active_sequence
            && p.sequence(s).is_none()
        {
            self.state.active_sequence = p.sequences().next().map(|i| i.id);
        }
        self.state.open_sequences.retain(|s| p.sequence(*s).is_some());
        if let Some(s) = self.state.source_item
            && p.item(s).is_none()
        {
            self.state.source_item = None;
        }
        if let Some(seq) = self.state.active_sequence.and_then(|s| p.sequence(s)) {
            self.state.selection.retain(|c| seq.find_item(*c).is_some());
            self.state.caption_selection.retain(|c| seq.find_caption(*c).is_some());
        } else {
            self.state.selection.clear();
            self.state.caption_selection.clear();
        }
        self.state.project_selection.retain(|i| p.item(*i).is_some());
    }

    fn bump(&mut self) {
        self.revision += 1;
        self.events.push(Event::ProjectChanged { revision: self.revision });
    }

    pub fn toast(&mut self, msg: impl Into<String>) {
        let message = msg.into();
        self.log.push(panels::Level::Info, "app", message.clone());
        self.events.push(Event::Toast { message, error: false });
    }

    /// An error message for the user (a toast, and an Events panel entry from `source`).
    pub fn error_toast(&mut self, source: &str, msg: impl Into<String>) {
        let message = msg.into();
        self.log.push(panels::Level::Error, source, message.clone());
        self.events.push(Event::Toast { message, error: true });
    }

    pub fn drain_events(&mut self) -> Vec<Event> {
        std::mem::take(&mut self.events)
    }

    // ---- accessors ----

    pub fn active_sequence(&self) -> Option<&Sequence> {
        self.state.active_sequence.and_then(|s| self.project.sequence(s))
    }

    pub fn playhead(&self) -> Tick {
        self.state.active_sequence.and_then(|s| self.state.playheads.get(&s).copied()).unwrap_or_default()
    }

    pub fn set_playhead(&mut self, t: Tick) {
        if let Some(s) = self.state.active_sequence {
            let rate = self.active_sequence().map(|s| s.settings.frame_rate).unwrap_or_default();
            self.state.playheads.insert(s, rate.snap(t.max(Tick::ZERO)));
            if self.state.selection_follows_playhead {
                sequence_tools::select_under_playhead(self);
            }
        }
    }

    pub fn sequence_rate(&self) -> FrameRate {
        self.active_sequence().map(|s| s.settings.frame_rate).unwrap_or_default()
    }

    pub fn targeting(&self) -> Targeting {
        let Some(sid) = self.state.active_sequence else { return Targeting::default() };
        if let Some(t) = self.state.targeting.get(&sid) {
            return t.clone();
        }
        // Default: V1/A1 patched and all tracks targeted.
        let seq = self.active_sequence();
        Targeting {
            targeted: seq.map(|s| s.all_tracks().map(|t| t.id).collect()).unwrap_or_default(),
            video_dest: seq.and_then(|s| s.video_tracks.first().map(|t| t.id)),
            audio_dest: seq.and_then(|s| s.audio_tracks.first().map(|t| t.id)),
        }
    }

    /// The media source for an item (creating it on first use).
    pub fn source(&self, item: ItemId) -> Option<filmcraft_media::SharedSource> {
        self.media.source_for(&self.project, item, &*self.services)
    }

    /// Render the active sequence at the playhead in its working colour space (HDR values kept;
    /// for scopes and analysis).
    pub fn render_program_working(&self, scale: f32) -> Option<filmcraft_render::Image> {
        let seq = self.state.active_sequence?;
        let provider = self.media.provider(self.project.clone(), self.services.clone());
        let opts = filmcraft_render::RenderOptions { scale, working_output: true, ..Default::default() };
        Some(filmcraft_render::render_sequence(&self.project, seq, self.playhead(), opts, &provider))
    }

    /// Render the active sequence at the playhead (CPU reference path).
    pub fn render_program(&self, scale: f32) -> Option<filmcraft_render::Image> {
        let seq = self.state.active_sequence?;
        let provider = self.media.provider(self.project.clone(), self.services.clone());
        let opts = filmcraft_render::RenderOptions { scale, captions: true, ..Default::default() };
        Some(filmcraft_render::render_sequence(&self.project, seq, self.playhead(), opts, &provider))
    }
}

/// The earliest media time clips of an item may show: a subclip that restricts trims starts at its
/// In point, everything else at 0.
pub fn media_start(p: &Project, id: ItemId) -> Tick {
    match p.item(id).map(|i| &i.kind) {
        Some(filmcraft_project::ItemKind::Subclip { range, restrict_trims: true, .. }) => range.start,
        _ => Tick::ZERO,
    }
}

/// Media duration of an item (None for stills/adjustment layers = unlimited handles).
pub fn media_duration(p: &Project, _pool: &MediaPool, id: ItemId) -> Option<Tick> {
    let it = p.item(id)?;
    match &it.kind {
        filmcraft_project::ItemKind::Media(m) => match m.info.kind {
            filmcraft_media::MediaKind::Still | filmcraft_media::MediaKind::Synthetic => None,
            _ => Some(m.info.duration),
        },
        filmcraft_project::ItemKind::Sequence(s) => Some(s.duration()),
        // a subclip that restricts trims ends at its Out point; otherwise its parent's media is the limit
        filmcraft_project::ItemKind::Subclip { range, restrict_trims: true, .. } => Some(range.end()),
        filmcraft_project::ItemKind::Subclip { parent, .. } => media_duration(p, _pool, *parent),
        filmcraft_project::ItemKind::AdjustmentLayer { .. } | filmcraft_project::ItemKind::Graphic { .. } => None,
    }
}

#[cfg(test)]
mod aaf_omf_tests;
#[cfg(test)]
mod agent_project_tests;
#[cfg(test)]
mod animated_image_tests;
#[cfg(test)]
mod anime_tests;
#[cfg(test)]
mod audio_effects_tests;
#[cfg(test)]
mod audio_plugins_tests;
#[cfg(test)]
mod auto_edit_presets_tests;
#[cfg(test)]
mod auto_edit_tests;
#[cfg(test)]
mod autosave_tests;
#[cfg(test)]
mod autoswitch_tests;
#[cfg(test)]
mod avi_import_tests;
#[cfg(test)]
mod censor_tests;
#[cfg(test)]
mod clip_ops_tests;
#[cfg(test)]
mod color_tests;
#[cfg(test)]
mod creator_tests;
#[cfg(test)]
mod end_screen_tests;
#[cfg(test)]
mod essential_sound_tests;
#[cfg(test)]
mod export_tests;
#[cfg(test)]
mod file_tests;
#[cfg(test)]
mod finishing_tests;
#[cfg(test)]
mod highlights_tests;
#[cfg(test)]
mod image_sequence_tests;
#[cfg(test)]
mod keyboard_tests;
#[cfg(test)]
mod masks_tests;
#[cfg(test)]
mod media_browser_tests;
#[cfg(test)]
mod media_test_util;
#[cfg(test)]
mod mixer_tests;
#[cfg(test)]
mod multicam_speech_tests;
#[cfg(test)]
mod multicam_tests;
#[cfg(test)]
mod narration_credits_tests;
#[cfg(test)]
mod narration_tests;
#[cfg(test)]
mod panels_tests;
#[cfg(test)]
mod presets_tests;
#[cfg(test)]
mod previews_tests;
#[cfg(test)]
mod project_manager_tests;
#[cfg(test)]
mod project_panel_tests;
#[cfg(test)]
mod proxies_tests;
#[cfg(test)]
mod publish_tests;
#[cfg(test)]
mod reactions_tests;
#[cfg(test)]
mod relink_tests;
#[cfg(test)]
mod remix_tests;
#[cfg(test)]
mod restore_tests;
#[cfg(test)]
mod scopes_tests;
#[cfg(test)]
mod script_tools_tests;
#[cfg(test)]
mod sequence_tools_tests;
#[cfg(test)]
mod settings_tests;
#[cfg(test)]
mod shortcuts_tests;
#[cfg(test)]
mod silence_tests;
#[cfg(test)]
mod speech_route_tests;
#[cfg(test)]
mod speech_synth_tests;
#[cfg(test)]
mod tests;
#[cfg(test)]
mod text_style_tests;
#[cfg(test)]
mod transcript_tests;
#[cfg(test)]
mod translate_tests;
#[cfg(test)]
mod trim_tests;
#[cfg(test)]
mod vertical_tests;
#[cfg(test)]
mod vfx_tests;
#[cfg(test)]
mod voiceover_tests;
