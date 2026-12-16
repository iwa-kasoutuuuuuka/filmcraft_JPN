//! Sequence ▸ Auto Edit: your own footage in, an edited, still editable sequence out.
//!
//! Not generative video: the clips you shot are put in shooting order, the pauses are cut out,
//! captions, a look, transitions and background music are added, and everything stays ordinary
//! timeline data (clips, effects, keyframes, caption tracks) that the user can fine-tune by hand
//! or that an agent can keep editing over MCP. One undo step ("Auto Edit") removes it all.
//!
//! | command | menu | what it does |
//! |---|---|---|
//! | `sequence.autoEdit` | Sequence ▸ Auto Edit… | the whole pipeline below, in one undo step |
//! | `sequence.autoEditStyles` | — | the styles and what each one sets (agents, the dialog) |
//! | `media.captureTimes` | — | when each clip was shot (file metadata, else the file date) |
//! | `sequence.makeCover` | Sequence ▸ Make Cover Image… | the most striking frame (or one you pick) with an optional title, as a PNG |
//!
//! `sequence.autoEdit` steps, each one optional; a step that cannot run (no speech model, no
//! music, no TTS engine) is reported in `skipped` and the rest still happens:
//!
//! 1. **assemble**: `media` (paths, imported) and/or `items` (project items), in `order`
//!    `"captured"` (shooting time: [`filmcraft_codecs::capture`], else the file's modified date),
//!    `"name"` or `"given"`, one after the other on V1/A1 of a new sequence sized like the first;
//! 2. **transcribe** the clips (`transcript.generate`, when a speech model is installed and the
//!    clips have no transcript yet); `removeFillers` drops "um"/"えー" words;
//! 3. **remove silence** (`sequence.removeSilence`, the style's thresholds): jump cuts;
//! 4. **captions** from the transcript (`transcript.createCaptions`), styled for the style;
//! 5. **transitions** where one source clip meets the next (not on the jump cuts);
//!    the talk, gaming, variety and unboxing styles also push every other piece of a jump-cut run
//!    in a little (`zoomCuts`, `sequence.zoomJumpCuts`);
//! 6. **look**: a Lumetri preset on every video clip;
//!    **reactions** (the game and variety styles; `reactions`: true, false or an object, `sfxFolder`):
//!    sound effects, a punch-in and emphasized captions at the shouts and laughs
//!    (`sequence.addReactions`), after the captions exist and before the music;
//! 6. **look**: a Lumetri preset on every video clip; an `endScreen` (`true` or `sequence.addEndScreen` parameters) comes after it, so the music covers it;
//! 7. **music**: a file, or a folder to pick from (a file whose name has one of the style's
//!    keywords first), on its own audio track for the whole sequence: remixed to the length when
//!    it is longer (or shorter), else looped; faded out; Essential Sound types set (dialogue and
//!    music), loudness matched and the music ducked under the voice;
//! 8. **narration**: `narration` text read by the TTS engine (`tts.synthesize`) at the start;
//!    then `chapters` (`sequence.autoChapters`: chapter markers where the footage changes) and
//!    `highlight` (`sequence.makeHighlight`: the liveliest 15–180 s as a short of its own);
//! 9. **vertical**: a 9:16 / 1:1 / 4:5 version with captions styled for it (`sequence.makeShort`
//!    without removing silence again, since that already happened);
//! 10. **cover**: `cover` = a PNG path (or `true` for one beside the project, else beside the first clip): see `makeCover`;
//! 11. **thumbnails**: `thumbnails` = how many candidates (`sequence.makeThumbnails`), in the same folder;
//! 12. **description**: `description` = `true` or a path: the video description text (`sequence.writeDescription`);
//! 13. **export**: `export` = `true` (YouTube and Shorts) or a list of platforms: one file each (`export.forPlatforms`),
//!     the 9:16 version of step 9 used for the vertical ones.
//!
//! Also: `karaoke` (the style's choice by default) lights up the word being spoken in the
//! captions, and with two or more speakers in the transcript their captions get their own colour
//! and side (`speakerCaptions`, `captions.styleBySpeaker`); after the jump-cut zoom, `hook` puts
//! the liveliest 2–15 s at the very start (`sequence.addHook`) and `broll` (a folder or files)
//! lays cutaways over the talk (`sequence.addBroll`); `shorts` makes that many highlight shorts
//! that do not overlap (`sequence.makeHighlights`).
//!
//! `retakes` (the style's choice by default: on for talk, gaming, variety and unboxing) cuts the
//! abandoned takes from the transcript right after transcription (`transcript.removeRepeats`: a
//! phrase said again, a sentence started, dropped and restarted; the last take stays), before the
//! pauses are cut; without a transcript it is listed in `skipped`.
//!
//! `multicam: true` means the media are simultaneous camera angles of ONE recording: they are synced
//! (by audio, else timecode), made into one multi-camera clip, cut between the angles
//! (`multicam.autoSwitch`: by each camera's microphone or, for one shared microphone, by the
//! transcript's speakers) and the rest of the pipeline runs on that: see [`crate::auto_edit_multicam`].
//! `translate` (a language code or a list: `"en"`, `["en", "ko"]`) puts the captions into other
//! languages, one new caption track each, right after the captions (`captions.translate`; engine
//! from Settings ▸ Media Analysis ▸ Caption translation, or `translateEngine` / `translateUrl` /
//! `translateModel`, or `translateLines`: language → one translated line per caption block, for an
//! agent that translates itself). Without an engine the step is listed in `skipped`.
//!
//! `preset: "name"` takes the defaults from a saved setting (`autoEdit.presets.save`, see
//! [`crate::auto_edit_presets`]); parameters given next to it win. `project: "path.fcproj"` saves the
//! project afterwards.
//!
//! The styles (game, variety, cooking, travel, unboxing, talk) differ in how tight the cuts are,
//! the caption look, the transition, the colour look, how loud the music sits and whether cuts
//! between clips move onto the beat and how far jump cuts are pushed in. They are this project's own choices.

use std::io::{Read, Seek, SeekFrom};
use std::sync::{Arc, Mutex, PoisonError};

use filmcraft_project::{ClipId, ItemId, ItemKind, MediaRef};
use filmcraft_time::Tick;
use serde_json::{Value, json};

use crate::commands::{CommandSpec, always, bad, f64_p, has_seq, str_p, u64_p};
use crate::{EngineError, Result, Session};

/// Most clips one auto edit assembles (hostile parameters must not make it loop for hours).
const MAX_CLIPS: usize = 500;
/// Most frames looked at when picking a cover frame.
const MAX_COVER_CANDIDATES: u64 = 48;
/// Files up to this size are read whole to find their capture time when the host has no reader.
const MAX_WHOLE_READ: u64 = 256 << 20;
/// Most copies of a short music file laid end to end.
const MAX_MUSIC_LOOPS: usize = 200;
/// Audio file extensions a music folder is searched for.
const MUSIC_EXTS: [&str; 9] = ["wav", "mp3", "m4a", "aac", "flac", "ogg", "opus", "aif", "aiff"];

/// One editing style: how the footage is cut and dressed.
#[derive(Clone, Copy, Debug)]
pub struct Style {
    pub id: &'static str,
    pub name: &'static str,
    pub description: &'static str,
    /// Remove Silence: level below which the mix counts as silent, shortest pause cut, pause kept
    /// next to the sound.
    pub threshold_db: f64,
    pub min_seconds: f64,
    pub keep_seconds: f64,
    /// Drop filler words ("um", "えー") from the transcript.
    pub fillers: bool,
    /// Captions: characters per line, size (px at 1080p), fill, outline width / colour, box.
    pub caption_chars: u64,
    pub caption_size: f32,
    pub caption_color: &'static str,
    pub caption_outline: f32,
    pub caption_outline_color: &'static str,
    pub caption_background: bool,
    /// Transition between different source clips and its length in frames.
    pub transition: Option<(&'static str, i64)>,
    /// Lumetri preset name.
    pub look: Option<&'static str>,
    /// Music loudness (LUFS) under dialogue at about −16 LUFS.
    pub music_lufs: f64,
    /// Move the cuts between clips onto the music's beats.
    pub beat_sync: bool,
    /// Push every other piece of a jump-cut run in to this Motion scale (percent), or leave them.
    pub zoom: Option<f64>,
    /// Karaoke captions: the word being spoken lights up.
    pub karaoke: bool,
    /// Cut abandoned takes (a phrase said again, a restarted sentence) from the transcript.
    pub retakes: bool,
    /// Reaction effects (sound effects, punch-in zoom, emphasized captions) at the funny / loud moments.
    pub reactions: bool,
    /// File name words that make a music file fit this style.
    pub music_keywords: &'static [&'static str],
}

/// The built-in styles. The first is the default.
pub const STYLES: [Style; 6] = [
    Style {
        id: "talk",
        name: "Talk / Vlog",
        description: "Someone talking to camera: pauses cut, clean captions, soft dissolves between clips, music well under the voice",
        threshold_db: -40.0,
        min_seconds: 0.5,
        keep_seconds: 0.12,
        fillers: true,
        caption_chars: 16,
        caption_size: 56.0,
        caption_color: "#ffffff",
        caption_outline: 4.0,
        caption_outline_color: "#000000",
        caption_background: false,
        transition: Some(("cross_dissolve", 8)),
        look: None,
        music_lufs: -30.0,
        beat_sync: false,
        zoom: Some(110.0),
        karaoke: false,
        retakes: true,
        reactions: false,
        music_keywords: &["talk", "vlog", "chill", "lofi", "トーク"],
    },
    Style {
        id: "game",
        name: "Gaming",
        description: "Game play with commentary: tight cuts, big yellow captions, glitch transitions, more vivid colour",
        threshold_db: -42.0,
        min_seconds: 0.35,
        keep_seconds: 0.08,
        fillers: true,
        caption_chars: 14,
        caption_size: 72.0,
        caption_color: "#ffe14a",
        caption_outline: 6.0,
        caption_outline_color: "#1a1a1a",
        caption_background: false,
        transition: Some(("glitch", 8)),
        look: Some("Boost Vibrance"),
        music_lufs: -32.0,
        beat_sync: false,
        zoom: Some(115.0),
        karaoke: true,
        retakes: true,
        reactions: true,
        music_keywords: &["game", "gaming", "edm", "electro", "ゲーム"],
    },
    Style {
        id: "variety",
        name: "Variety",
        description: "Fast, bright and loud: the tightest cuts, large captions with a heavy outline, flashes to white between clips",
        threshold_db: -40.0,
        min_seconds: 0.3,
        keep_seconds: 0.06,
        fillers: true,
        caption_chars: 12,
        caption_size: 80.0,
        caption_color: "#ffffff",
        caption_outline: 8.0,
        caption_outline_color: "#e8336d",
        caption_background: false,
        transition: Some(("dip_to_white", 6)),
        look: Some("Boost Vibrance"),
        music_lufs: -28.0,
        beat_sync: false,
        zoom: Some(120.0),
        karaoke: true,
        retakes: true,
        reactions: true,
        music_keywords: &["variety", "pop", "funny", "comedy", "バラエティ"],
    },
    Style {
        id: "cooking",
        name: "Cooking",
        description: "Recipes: relaxed cuts that keep the sounds of cooking, warm colour, captions on a box, long dissolves",
        threshold_db: -45.0,
        min_seconds: 0.8,
        keep_seconds: 0.2,
        fillers: false,
        caption_chars: 18,
        caption_size: 52.0,
        caption_color: "#ffffff",
        caption_outline: 0.0,
        caption_outline_color: "#000000",
        caption_background: true,
        transition: Some(("cross_dissolve", 12)),
        look: Some("Golden Dusk"),
        music_lufs: -30.0,
        beat_sync: false,
        zoom: None,
        karaoke: false,
        retakes: false,
        reactions: false,
        music_keywords: &["cooking", "kitchen", "acoustic", "jazz", "料理"],
    },
    Style {
        id: "travel",
        name: "Travel",
        description: "Scenery and moments: only long silences cut, cinematic colour, film dissolves, louder music with cuts on the beat",
        threshold_db: -48.0,
        min_seconds: 1.2,
        keep_seconds: 0.3,
        fillers: false,
        caption_chars: 18,
        caption_size: 52.0,
        caption_color: "#ffffff",
        caption_outline: 3.0,
        caption_outline_color: "#000000",
        caption_background: false,
        transition: Some(("film_dissolve", 18)),
        look: Some("Teal Shadows, Warm Skin"),
        music_lufs: -22.0,
        beat_sync: true,
        zoom: None,
        karaoke: false,
        retakes: false,
        reactions: false,
        music_keywords: &["travel", "cinematic", "upbeat", "adventure", "旅"],
    },
    Style {
        id: "unboxing",
        name: "Unboxing / Review",
        description: "Products on a table: pauses cut, highlights held so labels stay readable, blur dissolves between clips",
        threshold_db: -42.0,
        min_seconds: 0.5,
        keep_seconds: 0.12,
        fillers: true,
        caption_chars: 16,
        caption_size: 56.0,
        caption_color: "#ffffff",
        caption_outline: 4.0,
        caption_outline_color: "#000000",
        caption_background: false,
        transition: Some(("blur_dissolve", 10)),
        look: Some("Protect Highlights"),
        music_lufs: -30.0,
        beat_sync: false,
        zoom: Some(108.0),
        karaoke: true,
        retakes: true,
        reactions: false,
        music_keywords: &["unboxing", "review", "tech", "corporate", "開封"],
    },
];

/// The style with this id (case-insensitive); `None` for an unknown one.
pub fn style(id: &str) -> Option<&'static Style> {
    STYLES.iter().find(|s| s.id.eq_ignore_ascii_case(id))
}

fn style_json(s: &Style) -> Value {
    json!({
        "id": s.id, "name": s.name, "description": s.description,
        "removeSilence": {"thresholdDb": s.threshold_db, "minSeconds": s.min_seconds, "keepSeconds": s.keep_seconds},
        "removeFillers": s.fillers,
        "captions": {"maxChars": s.caption_chars, "size": s.caption_size, "color": s.caption_color, "outline": s.caption_outline, "outlineColor": s.caption_outline_color, "background": s.caption_background},
        "transition": s.transition.map(|(e, f)| json!({"effect": e, "frames": f})),
        "look": s.look,
        "musicLufs": s.music_lufs,
        "beatSync": s.beat_sync,
        "zoomCuts": s.zoom,
        "karaoke": s.karaoke,
        "retakes": s.retakes,
        "reactions": s.reactions,
        "musicKeywords": s.music_keywords,
    })
}

pub(crate) fn commands() -> Vec<CommandSpec> {
    vec![
        CommandSpec {
            id: "sequence.autoEdit",
            label: "Auto Edit…",
            menu: &["Sequence"],
            shortcut: None,
            params: r#"{"media":[path]?,"items":[id]?,"order":"captured"|"name"|"given"="captured","style":"talk"|"game"|"variety"|"cooking"|"travel"|"unboxing"="talk","name":str?,"removeSilence":bool=true,"thresholdDb":f64?,"minSeconds":f64?,"keepSeconds":f64?,"transcribe":bool=true,"language":"auto"|"ja"|"zh"|"en"|ISO 639-1?,"removeFillers":bool?,"retakes":bool?,"multicam":bool=false,"multicamBy":"auto"|"audio"|"speaker"="auto","multicamSync":"auto"|"audio"|"timecode"|"in"="auto","wideCamera":0..16?,"speakers":{"name":camera}?,"captions":bool=true,"transitions":bool=true,"look":bool|"<Lumetri preset>"=true,"music":path|folder?,"musicLufs":f64?,"duck":bool=true,"beatSync":bool?,"narration":str?,"voice":str?,"zoomCuts":bool|f64?,"chapters":bool|path=false,"highlight":bool|15..180=false,"shorts":bool|1..10=false,"hook":bool|2..15=false,"endScreen":bool|{sequence.addEndScreen parameters}=false,"preset":str?,"broll":folder|path|[path]?,"karaoke":bool?,"reactions":bool|{sfx,zoom,emphasis,zoomScale,minGapSeconds,max,words,dir,sfxDb}?,"sfxFolder":folder?,"speakerCaptions":bool=true,"translate":"en"|["en","ko",…]?,"translateEngine":"libretranslate"|"ollama"|"openai"?,"translateLines":{lang:[str]}?,"translateUrl":str?,"translateModel":str?,"thumbnails":bool|1..6=false,"vertical":false|"9:16"|"1:1"|"4:5"=false,"cover":bool|path?,"coverTitle":str?,"description":bool|path=false,"export":bool|[target]=false,"project":path?}"#,
            enabled: always,
            run: auto_edit,
            journal: true,
        },
        CommandSpec {
            id: "sequence.autoEditStyles",
            label: "Auto Edit Styles",
            menu: &[],
            shortcut: None,
            params: "{}",
            enabled: always,
            run: |_, _| Ok(json!({"styles": STYLES.iter().map(style_json).collect::<Vec<_>>(), "default": STYLES[0].id})),
            journal: false,
        },
        CommandSpec {
            id: "media.captureTimes",
            label: "Capture Times",
            menu: &[],
            shortcut: None,
            params: r#"{"items":[id]?,"paths":[path]?}"#,
            enabled: always,
            run: capture_times,
            journal: false,
        },
        CommandSpec {
            id: "sequence.makeCover",
            label: "Make Cover Image…",
            menu: &["Sequence"],
            shortcut: None,
            params: r##"{"path":str?,"time":ticks?,"seconds":f64?,"title":str?,"titleSize":px=120,"titleColor":"#rrggbb"="#ffffff","candidates":n=12}"##,
            enabled: has_seq,
            run: make_cover,
            journal: false,
        },
    ]
}

// ---------------------------------------------------------------- capture time

/// A file on disk as a random-access reader (for hosts without their own reader).
struct FileReader {
    file: Mutex<std::fs::File>,
    len: u64,
}

impl filmcraft_media::reader::ByteReader for FileReader {
    fn len(&self) -> u64 {
        self.len
    }
    fn read_at(&self, offset: u64, buf: &mut [u8]) -> std::io::Result<()> {
        let mut f = self.file.lock().unwrap_or_else(PoisonError::into_inner);
        f.seek(SeekFrom::Start(offset))?;
        f.read_exact(buf)
    }
}

fn open_reader(s: &Session, path: &str) -> Option<filmcraft_media::SharedReader> {
    if let Some(Ok(r)) = s.services.reader(path) {
        return Some(r);
    }
    if let Ok(file) = std::fs::File::open(path) {
        let len = file.metadata().ok()?.len();
        return Some(Arc::new(FileReader { file: Mutex::new(file), len }));
    }
    // web hosts: a named blob, read whole when it is not huge
    let size = s.services.file_size(path).ok()?;
    if size > MAX_WHOLE_READ {
        return None;
    }
    let bytes: Arc<[u8]> = s.services.read_file(path).ok()?.into();
    Some(Arc::new(filmcraft_media::reader::MemReader(bytes)))
}

/// When the file at `path` was shot, as Unix seconds, and where that came from: `"metadata"`,
/// `"header"` (the container), `"file"` (the file's modified date).
pub fn capture_time(s: &Session, path: &str) -> Option<(i64, &'static str)> {
    use filmcraft_codecs::capture::CaptureSource;
    if let Some(r) = open_reader(s, path)
        && let Some((t, src)) = filmcraft_codecs::capture::capture_time(path, r)
    {
        return Some((t, if src == CaptureSource::Metadata { "metadata" } else { "header" }));
    }
    let modified = std::fs::metadata(path).ok()?.modified().ok()?;
    let secs = modified.duration_since(std::time::UNIX_EPOCH).ok()?.as_secs();
    Some((i64::try_from(secs).ok()?, "file"))
}

pub(crate) fn item_path(s: &Session, id: ItemId) -> Option<String> {
    match &s.project.item(id)?.as_media()?.media {
        MediaRef::File { path } => Some(path.clone()),
        MediaRef::Generator(_) => None,
    }
}

/// `name` with the characters Windows does not allow in file names replaced by `_`.
pub(crate) fn file_safe(name: &str) -> String {
    let s: String = name.chars().map(|c| if matches!(c, '\\' | '/' | ':' | '*' | '?' | '"' | '<' | '>' | '|') || c.is_control() { '_' } else { c }).collect();
    let s = s.trim().trim_end_matches('.').to_string();
    if s.is_empty() { "cover".to_string() } else { s }
}

/// `2024-05-01T03:34:56Z` for Unix seconds.
fn iso(t: i64) -> String {
    let days = t.div_euclid(86_400);
    let rem = t.rem_euclid(86_400);
    // civil from days (Howard Hinnant's algorithm)
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + i64::from(m <= 2);
    format!("{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}Z", rem / 3600, rem % 3600 / 60, rem % 60)
}

fn time_json(t: Option<(i64, &'static str)>) -> Value {
    match t {
        Some((t, src)) => json!({"captured": t, "capturedIso": iso(t), "source": src}),
        None => json!({"captured": null, "source": "none"}),
    }
}

fn capture_times(s: &mut Session, p: &Value) -> Result<Value> {
    let mut out = Vec::new();
    for id in ids_p(p, "items") {
        let mut v = time_json(item_path(s, id).and_then(|path| capture_time(s, &path)));
        v["item"] = json!(id.0);
        v["name"] = json!(s.project.item(id).map(|i| i.name.clone()));
        out.push(v);
    }
    for path in strs_p(p, "paths") {
        let mut v = time_json(capture_time(s, &path));
        v["path"] = json!(path);
        out.push(v);
    }
    Ok(json!({"clips": out}))
}

// ---------------------------------------------------------------- parameters

fn ids_p(p: &Value, k: &str) -> Vec<ItemId> {
    p.get(k).and_then(Value::as_array).map(|a| a.iter().filter_map(Value::as_u64).map(ItemId).take(MAX_CLIPS).collect()).unwrap_or_default()
}

fn strs_p(p: &Value, k: &str) -> Vec<String> {
    match p.get(k) {
        Some(Value::String(x)) => vec![x.clone()],
        Some(Value::Array(a)) => a.iter().filter_map(|v| v.as_str().map(str::to_string)).take(MAX_CLIPS).collect(),
        _ => Vec::new(),
    }
}

/// A boolean parameter that defaults to `default`; anything but true / false / null is refused.
fn flag(p: &Value, k: &str, default: bool) -> Result<bool> {
    match p.get(k) {
        None | Some(Value::Null) => Ok(default),
        Some(v) => v.as_bool().ok_or_else(|| bad("sequence.autoEdit", format!("`{k}` must be true or false"))),
    }
}

/// A finite number parameter inside `lo..=hi`.
fn num(p: &Value, k: &str, lo: f64, hi: f64) -> Result<Option<f64>> {
    match f64_p(p, k) {
        None => Ok(None),
        Some(x) if x.is_finite() && (lo..=hi).contains(&x) => Ok(Some(x)),
        Some(x) => Err(bad("sequence.autoEdit", format!("`{k}` must be between {lo} and {hi} (got {x})"))),
    }
}

// ---------------------------------------------------------------- the pipeline

fn is_footage(s: &Session, id: ItemId) -> bool {
    s.project.item(id).is_some_and(|i| match &i.kind {
        ItemKind::Media(m) => m.info.video.is_some() || m.info.audio.is_some(),
        _ => false,
    })
}

/// V1 clips in time order: (clip, source item, start, end).
fn v1_clips(s: &Session) -> Vec<(ClipId, ItemId, Tick, Tick)> {
    let Some(q) = s.active_sequence() else { return Vec::new() };
    let mut v: Vec<_> = q.video_tracks.first().map(|t| t.items.iter().map(|i| (i.id, i.item, i.start, i.end())).collect()).unwrap_or_default();
    v.sort_by_key(|c| c.2);
    v
}

fn all_clips(s: &Session, video: bool) -> Vec<u64> {
    let Some(q) = s.active_sequence() else { return Vec::new() };
    let tracks = if video { &q.video_tracks } else { &q.audio_tracks };
    tracks.iter().flat_map(|t| t.items.iter().map(|i| i.id.0)).collect()
}

/// The music file to use: `music` itself, or from a folder the first (by name) whose name holds
/// one of the style's keywords, else the first.
fn pick_music(s: &Session, music: &str, st: &Style) -> std::result::Result<String, String> {
    let entries = match s.services.list_dir(music) {
        Some(Ok(e)) => e,
        _ => return Ok(music.to_string()),
    };
    let mut files: Vec<String> =
        entries.into_iter().filter(|n| n.rsplit_once('.').is_some_and(|(_, e)| MUSIC_EXTS.contains(&e.to_ascii_lowercase().as_str()))).collect();
    files.sort();
    let lower = |n: &str| n.to_lowercase();
    let chosen = files
        .iter()
        .find(|n| st.music_keywords.iter().any(|k| lower(n).contains(&lower(k))))
        .or_else(|| files.first())
        .ok_or_else(|| format!("music: no audio files in {music}"))?;
    let sep = if music.ends_with('/') || music.ends_with('\\') { "" } else { "/" };
    Ok(format!("{music}{sep}{chosen}"))
}

/// Lays the music under the whole sequence on a new audio track. Returns the music clip ids.
fn add_music(s: &mut Session, path: &str, steps: &mut Vec<Value>) -> Result<Vec<u64>> {
    let r = s.execute("file.import", json!({"paths": [path]}))?;
    let item = r["items"].as_array().and_then(|a| a.first()).and_then(Value::as_u64).map(ItemId).ok_or_else(|| {
        let why = r["errors"].as_array().and_then(|a| a.first()).and_then(Value::as_str).unwrap_or("not a media file").to_string();
        EngineError::Other(format!("music: {why}"))
    })?;
    let music_len = s.project.item(item).map(|i| i.duration()).unwrap_or_default();
    let seq_len = s.active_sequence().map(|q| q.duration()).unwrap_or_default();
    if music_len <= Tick::ZERO || seq_len <= Tick::ZERO {
        return Err(EngineError::Other("music: the file or the sequence is empty".into()));
    }
    s.execute("sequence.addTracks", json!({"video": 0, "audio": 1}))?;
    let track = s.active_sequence().and_then(|q| q.audio_tracks.last()).map(|t| t.id.0).ok_or(EngineError::NoSequence)?;
    let place = |s: &mut Session, at: Tick, dur: Tick| -> Result<Option<u64>> {
        let r = s.execute("timeline.place", json!({"item": item.0, "audioTrack": track, "time": at.0, "duration": dur.0, "insert": false}))?;
        Ok(r["clips"].as_array().and_then(|a| a.first()).and_then(Value::as_u64))
    };
    let first = place(s, Tick::ZERO, music_len.min(seq_len))?.ok_or_else(|| EngineError::Other("music: nothing was placed".into()))?;
    let mut clips = vec![first];
    let mut how = "fits";
    if music_len > seq_len {
        // ends on the music's own ending instead of a hard cut, when the music has a beat
        how = "trimmed";
        if s.execute("clip.remix", json!({"clip": first, "duration": seq_len.0})).is_ok() {
            how = "remixed";
        }
    } else if music_len < seq_len {
        if s.execute("clip.remix", json!({"clip": first, "duration": seq_len.0})).is_ok() {
            how = "remixed";
        } else {
            how = "looped";
            let mut at = music_len;
            while at < seq_len && clips.len() < MAX_MUSIC_LOOPS {
                let dur = music_len.min(seq_len - at);
                match place(s, at, dur)? {
                    Some(c) => clips.push(c),
                    None => break,
                }
                at += dur;
            }
        }
    }
    // fade the last piece out over 1.5 s
    let rate = s.sequence_rate();
    let frames = (rate.as_f64() * 1.5).round().max(1.0) as i64;
    if let Some(&last) = clips.last() {
        let _ = s.execute("sequence.applyAudioTransition", json!({"clip": last, "edge": "out", "frames": frames}));
    }
    steps.push(json!({"step": "music", "path": path, "clips": clips, "fit": how}));
    Ok(clips)
}

fn style_captions(s: &mut Session, st: &Style) -> Result<usize> {
    let tracks: Vec<u64> = s.active_sequence().map(|q| q.caption_tracks.iter().map(|t| t.id.0).collect()).unwrap_or_default();
    // sizes are for a 1080-line frame; smaller frames get proportionally smaller text
    let lines = s.active_sequence().map(|q| q.settings.width.min(q.settings.height)).unwrap_or(1080).max(1) as f32;
    let scale = (lines / 1080.0).clamp(0.05, 4.0);
    for t in &tracks {
        s.execute(
            "captions.setStyle",
            json!({"track": t, "size": st.caption_size * scale, "color": st.caption_color, "outline": st.caption_outline * scale,
                   "outlineColor": st.caption_outline_color, "background": st.caption_background, "anchor": "bottom", "margin": 0.08}),
        )?;
    }
    Ok(tracks.len())
}

fn auto_edit(s: &mut Session, p: &Value) -> Result<Value> {
    const CMD: &str = "sequence.autoEdit";
    // a saved setting (`preset`) gives the defaults, the parameters given with it win
    let resolved = crate::auto_edit_presets::resolve(s, p)?;
    let p = &resolved;
    let st = match str_p(p, "style") {
        None => &STYLES[0],
        Some(id) => style(id).ok_or_else(|| bad(CMD, format!("unknown style `{id}` (one of {})", STYLES.map(|s| s.id).join(", "))))?,
    };
    let order = str_p(p, "order").unwrap_or("captured");
    if !matches!(order, "captured" | "name" | "given") {
        return Err(bad(CMD, "`order` must be captured, name or given"));
    }
    let threshold_db = num(p, "thresholdDb", -120.0, 0.0)?.unwrap_or(st.threshold_db);
    let min_seconds = num(p, "minSeconds", 0.05, 60.0)?.unwrap_or(st.min_seconds);
    let keep_seconds = num(p, "keepSeconds", 0.0, 10.0)?.unwrap_or(st.keep_seconds);
    let music_lufs = num(p, "musicLufs", -60.0, 0.0)?.unwrap_or(st.music_lufs);
    let (silence, transcribe, captions, transitions, duck) =
        (flag(p, "removeSilence", true)?, flag(p, "transcribe", true)?, flag(p, "captions", true)?, flag(p, "transitions", true)?, flag(p, "duck", true)?);
    let fillers = flag(p, "removeFillers", st.fillers)?;
    let retakes = flag(p, "retakes", st.retakes)?;
    let multicam = flag(p, "multicam", false)?;
    crate::auto_edit_multicam::check_params(p)?;
    let beat_sync = flag(p, "beatSync", st.beat_sync)?;
    let look: Option<String> = match p.get("look") {
        None | Some(Value::Null) | Some(Value::Bool(true)) => st.look.map(str::to_string),
        Some(Value::Bool(false)) => None,
        Some(Value::String(name)) => {
            filmcraft_render::lumetri_presets::find(name).ok_or_else(|| bad(CMD, format!("no Lumetri preset `{name}`")))?;
            Some(name.clone())
        }
        Some(_) => return Err(bad(CMD, "`look` must be true, false or a Lumetri preset name")),
    };
    let vertical: Option<&str> = match p.get("vertical") {
        None | Some(Value::Null) | Some(Value::Bool(false)) => None,
        Some(Value::Bool(true)) => Some("9:16"),
        Some(Value::String(a)) if matches!(a.as_str(), "9:16" | "1:1" | "4:5") => Some(a.as_str()),
        Some(_) => return Err(bad(CMD, "`vertical` must be false, true, \"9:16\", \"1:1\" or \"4:5\"")),
    };
    let cover: Option<Option<String>> = match p.get("cover") {
        None | Some(Value::Null) | Some(Value::Bool(false)) => None,
        Some(Value::Bool(true)) => Some(None),
        Some(Value::String(path)) if !path.is_empty() => Some(Some(path.clone())),
        Some(_) => return Err(bad(CMD, "`cover` must be true, false or a file path")),
    };
    let zoom_cuts: Option<f64> = match p.get("zoomCuts") {
        None | Some(Value::Null) => st.zoom,
        Some(Value::Bool(false)) => None,
        Some(Value::Bool(true)) => Some(st.zoom.unwrap_or(110.0)),
        Some(v) => Some(
            v.as_f64()
                .filter(|z| z.is_finite() && (100.5..=200.0).contains(z))
                .ok_or_else(|| bad(CMD, "`zoomCuts` must be true, false or a scale from 100.5 to 200 (%)"))?,
        ),
    };
    let chapters: Option<Option<String>> = match p.get("chapters") {
        None | Some(Value::Null) | Some(Value::Bool(false)) => None,
        Some(Value::Bool(true)) => Some(None),
        Some(Value::String(path)) if !path.is_empty() => Some(Some(path.clone())),
        Some(_) => return Err(bad(CMD, "`chapters` must be true, false or a text file path")),
    };
    let highlight: Option<f64> = match p.get("highlight") {
        None | Some(Value::Null) | Some(Value::Bool(false)) => None,
        Some(Value::Bool(true)) => Some(45.0),
        Some(v) => Some(
            v.as_f64()
                .filter(|x| x.is_finite() && (15.0..=180.0).contains(x))
                .ok_or_else(|| bad(CMD, "`highlight` must be true, false or a length from 15 to 180 seconds"))?,
        ),
    };
    let karaoke = flag(p, "karaoke", st.karaoke)?;
    let sfx_folder = match p.get("sfxFolder") {
        None | Some(Value::Null) => None,
        Some(Value::String(f)) => Some(f.trim().to_string()).filter(|f| !f.is_empty()),
        Some(_) => return Err(bad(CMD, "`sfxFolder` must be a folder path")),
    };
    // reaction effects: true / false, or an object with the sequence.addReactions parameters
    let reactions: Option<Value> = match p.get("reactions") {
        None | Some(Value::Null) => st.reactions.then(|| json!({})),
        Some(Value::Bool(b)) => b.then(|| json!({})),
        Some(v @ Value::Object(_)) => Some(v.clone()),
        Some(_) => return Err(bad(CMD, "`reactions` must be true, false or an object of reaction settings")),
    }
    .map(|mut v| {
        if let (Some(f), Some(o)) = (&sfx_folder, v.as_object_mut()) {
            o.entry("sfxFolder").or_insert_with(|| json!(f));
        }
        v
    });
    if let Some(r) = &reactions {
        crate::reactions::parse(r, CMD)?;
    }
    let speaker_captions = flag(p, "speakerCaptions", true)?;
    let translate_langs = crate::translate::auto_languages(p, CMD)?;
    let hook: Option<f64> = match p.get("hook") {
        None | Some(Value::Null) | Some(Value::Bool(false)) => None,
        Some(Value::Bool(true)) => Some(5.0),
        Some(v) => Some(
            v.as_f64()
                .filter(|x| x.is_finite() && (2.0..=15.0).contains(x))
                .ok_or_else(|| bad(CMD, "`hook` must be true, false or a length from 2 to 15 seconds"))?,
        ),
    };
    let end_screen: Option<Value> = match p.get("endScreen") {
        None | Some(Value::Null) | Some(Value::Bool(false)) => None,
        Some(Value::Bool(true)) => Some(json!({})),
        Some(v @ Value::Object(_)) => {
            crate::end_screen::parse(v)?;
            Some(v.clone())
        }
        Some(_) => return Err(bad(CMD, "`endScreen` must be true, false or an object of sequence.addEndScreen parameters")),
    };
    let broll: Option<Value> = match p.get("broll") {
        None | Some(Value::Null) | Some(Value::Bool(false)) => None,
        Some(Value::String(f)) if !f.trim().is_empty() => {
            Some(if s.services.list_dir(f).is_some_and(|r| r.is_ok()) { json!({"folder": f}) } else { json!({"media": [f]}) })
        }
        Some(Value::Array(a)) if a.iter().all(Value::is_string) && !a.is_empty() => Some(json!({"media": a})),
        Some(_) => return Err(bad(CMD, "`broll` must be a folder, a file path or a list of file paths")),
    };
    let count_p = |k: &str, max: f64| -> Result<Option<usize>> {
        match p.get(k) {
            None | Some(Value::Null) | Some(Value::Bool(false)) => Ok(None),
            Some(Value::Bool(true)) => Ok(Some(3)),
            Some(v) => v
                .as_f64()
                .filter(|x| x.is_finite() && (1.0..=max).contains(x))
                .map(|x| Some(x.round() as usize))
                .ok_or_else(|| bad(CMD, format!("`{k}` must be true, false or a number from 1 to {max}"))),
        }
    };
    // `description`: write the video description text (a path, or beside the project / first clip)
    let description: Option<Option<String>> = match p.get("description") {
        None | Some(Value::Null) | Some(Value::Bool(false)) => None,
        Some(Value::Bool(true)) => Some(None),
        Some(Value::String(path)) if !path.is_empty() => Some(Some(path.clone())),
        Some(_) => return Err(bad(CMD, "`description` must be true, false or a text file path")),
    };
    // `export`: one file per platform at the end (true = YouTube and Shorts)
    let export: Option<Vec<&'static str>> = match p.get("export") {
        None | Some(Value::Null) | Some(Value::Bool(false)) => None,
        Some(Value::Bool(true)) => Some(crate::publish::DEFAULT_TARGETS.to_vec()),
        Some(v) => Some(crate::publish::parse_targets(v, CMD)?.iter().map(|t| t.id).collect()),
    };
    let shorts = count_p("shorts", 10.0)?;
    let thumbnails = count_p("thumbnails", 6.0)?;
    let media = strs_p(p, "media");
    let given_items = ids_p(p, "items");
    if media.is_empty() && given_items.is_empty() {
        return Err(bad(CMD, "pass `media` (video files) or `items` (project items) to edit"));
    }

    let n0 = s.history.undo.len();
    let active0 = s.state.active_sequence;
    let built = (|| -> Result<Value> {
        let mut steps: Vec<Value> = Vec::new();
        let mut skipped: Vec<String> = Vec::new();

        // 1. assemble
        let mut items: Vec<ItemId> = Vec::new();
        if !media.is_empty() {
            let r = s.execute("file.import", json!({"paths": media}))?;
            items.extend(r["items"].as_array().into_iter().flatten().filter_map(Value::as_u64).map(ItemId));
            for e in r["errors"].as_array().into_iter().flatten().filter_map(Value::as_str) {
                skipped.push(format!("import: {e}"));
            }
        }
        items.extend(given_items.iter().copied());
        let mut seen = std::collections::BTreeSet::new();
        items.retain(|i| is_footage(s, *i) && seen.insert(*i));
        items.truncate(MAX_CLIPS);
        if items.is_empty() {
            return Err(bad(CMD, "none of the media could be imported as video or audio"));
        }
        if multicam && items.len() < 2 {
            return Err(bad(CMD, "`multicam` needs at least two media (the camera angles)"));
        }
        // simultaneous cameras keep the order given (camera 1 first) unless sorted by name
        let order = if multicam && order == "captured" { "given" } else { order };
        let mut info: Vec<(ItemId, String, Option<(i64, &'static str)>)> = items
            .iter()
            .map(|&i| {
                let name = s.project.item(i).map(|x| x.name.clone()).unwrap_or_default();
                let t = if order == "captured" { item_path(s, i).and_then(|path| capture_time(s, &path)) } else { None };
                (i, name, t)
            })
            .collect();
        match order {
            // clips without a time go last, by name
            "captured" => info.sort_by(|a, b| (a.2.is_none(), a.2.map(|t| t.0), &a.1).cmp(&(b.2.is_none(), b.2.map(|t| t.0), &b.1))),
            "name" => info.sort_by(|a, b| a.1.to_lowercase().cmp(&b.1.to_lowercase()).then(a.1.cmp(&b.1))),
            _ => {}
        }
        let ordered: Vec<u64> = info.iter().map(|x| x.0.0).collect();
        let name = str_p(p, "name").map(str::to_string).unwrap_or_else(|| format!("Auto Edit ({})", st.name));
        // `multicam`: the media are angles of one recording, synced into one multi-camera clip
        let mut mc_source: Option<ItemId> = None;
        let r = if multicam {
            let (seq, source, step) = crate::auto_edit_multicam::assemble(s, &ordered, p, &name)?;
            mc_source = Some(source);
            steps.push(step);
            json!({"sequence": seq.0})
        } else {
            s.execute("file.newSequenceFromClip", json!({"items": ordered}))?
        };
        let seq = r["sequence"].as_u64().map(ItemId).ok_or(EngineError::NoSequence)?;
        let new_name = name.clone();
        s.edit("Rename", move |pr, _| {
            if let Some(it) = pr.item_mut(seq) {
                it.name = new_name;
            }
            Ok(())
        })?;
        let clips: Vec<Value> = info
            .iter()
            .map(|(i, n, t)| {
                let mut v = time_json(*t);
                v["item"] = json!(i.0);
                v["name"] = json!(n);
                v
            })
            .collect();
        steps.push(json!({"step": "assemble", "sequence": seq.0, "clips": clips.len()}));

        // 2. transcribe
        if transcribe && let Some(source) = mc_source {
            match crate::auto_edit_multicam::transcribe(s, source, str_p(p, "language").filter(|l| !l.is_empty())) {
                Ok(step) => steps.extend(step),
                Err(e) => skipped.push(format!("transcribe: {e}")),
            }
        }
        // 2b. multi-camera: cut the angles (by each camera's audio, or by the transcript's speakers)
        if let Some(source) = mc_source {
            match crate::auto_edit_multicam::switch(s, source, p) {
                Ok(step) => steps.push(step),
                Err(e) => skipped.push(format!("multicam: {e}")),
            }
        }
        if transcribe && mc_source.is_none() {
            let missing: Vec<u64> = items.iter().filter(|i| !s.project.transcripts.contains_key(i)).map(|i| i.0).collect();
            if !missing.is_empty() {
                let mut q = json!({"items": missing});
                if let Some(l) = str_p(p, "language") {
                    q["language"] = json!(l);
                }
                match s.execute("transcript.generate", q) {
                    Ok(r) => steps.push(json!({"step": "transcribe", "items": r["items"]})),
                    Err(e) => skipped.push(format!("transcribe: {e}")),
                }
            }
        }
        let has_words = |s: &Session| s.active_sequence().is_some_and(|q| !filmcraft_edit::transcript::sequence_words(q, &s.project.transcripts).is_empty());
        if fillers && has_words(s) {
            match s.execute("transcript.removeFillers", json!({})) {
                Ok(r) => steps.push(json!({"step": "removeFillers", "result": r})),
                Err(e) => skipped.push(format!("removeFillers: {e}")),
            }
        }

        // 2c. retakes: an abandoned take (a phrase said again, a restarted sentence) is cut, the last one stays
        if retakes {
            if has_words(s) {
                match s.execute("transcript.removeRepeats", json!({})) {
                    Ok(r) => steps.push(json!({"step": "retakes", "removed": r["removed"], "seconds": r["seconds"]})),
                    Err(e) => skipped.push(format!("retakes: {e}")),
                }
            } else {
                skipped.push("retakes: no transcript (install a speech model, or bring one with transcript.set)".into());
            }
        }

        // 3. remove silence
        if silence {
            let before = s.active_sequence().map(|q| q.duration()).unwrap_or_default();
            match s.execute("sequence.removeSilence", json!({"thresholdDb": threshold_db, "minSeconds": min_seconds, "keepSeconds": keep_seconds})) {
                Ok(r) => {
                    let after = s.active_sequence().map(|q| q.duration()).unwrap_or_default();
                    steps.push(json!({"step": "removeSilence", "removed": r["removed"], "seconds": (before - after).seconds()}));
                }
                Err(e @ EngineError::BadParams { .. }) => return Err(e),
                Err(e) => skipped.push(format!("removeSilence: {e}")),
            }
        }

        // 4. captions
        if captions {
            if has_words(s) {
                match s.execute("transcript.createCaptions", json!({"maxChars": st.caption_chars, "lines": 2, "name": "Auto Edit", "karaoke": karaoke})) {
                    Ok(r) => {
                        let styled = style_captions(s, st)?;
                        steps.push(json!({"step": "captions", "captions": r["captions"], "tracks": styled, "karaoke": karaoke}));
                        // a conversation: each speaker in their own colour, on their own side
                        let talkers = s.active_sequence().map(|q| q.caption_tracks.iter().map(|t| t.speakers().len()).max().unwrap_or(0)).unwrap_or(0);
                        if speaker_captions && talkers >= 2 {
                            match s.execute("captions.styleBySpeaker", json!({})) {
                                Ok(_) => steps.push(json!({"step": "speakerCaptions", "speakers": talkers})),
                                Err(e) => skipped.push(format!("speakerCaptions: {e}")),
                            }
                        }
                    }
                    Err(e) => skipped.push(format!("captions: {e}")),
                }
            } else {
                skipped.push("captions: no transcript (install a speech model, or bring one with transcript.set)".into());
            }
        }
        // 4b. the captions in other languages, as tracks of their own
        crate::translate::auto_step(s, p, &translate_langs, &mut steps, &mut skipped);

        // 5. transitions where one source clip meets the next
        if transitions && let Some((effect, frames)) = st.transition {
            let v1 = v1_clips(s);
            let joins: Vec<u64> = v1.windows(2).filter(|w| w[0].3 == w[1].2 && w[0].1 != w[1].1).map(|w| w[1].0.0).collect();
            let (mut done, mut failed) = (0usize, Vec::new());
            for c in joins {
                match s.execute("sequence.applyVideoTransition", json!({"clip": c, "edge": "in", "effect": effect, "frames": frames})) {
                    Ok(_) => done += 1,
                    Err(e) => failed.push(e.to_string()),
                }
            }
            if done > 0 {
                steps.push(json!({"step": "transitions", "effect": effect, "frames": frames, "count": done}));
            }
            if let Some(e) = failed.first() {
                skipped.push(format!("transitions: {} not applied ({e})", failed.len()));
            }
        }

        // 5b. push in on every other jump cut
        if let Some(z) = zoom_cuts {
            match s.execute("sequence.zoomJumpCuts", json!({"zoom": z})) {
                Ok(r) if r["zoomed"].as_u64().unwrap_or(0) > 0 => steps.push(json!({"step": "zoomCuts", "zoom": z, "zoomed": r["zoomed"], "cuts": r["cuts"]})),
                Ok(_) => {}
                Err(e) => skipped.push(format!("zoomCuts: {e}")),
            }
        }

        // 5c. opening hook: the liveliest few seconds again at the very start
        if let Some(secs) = hook {
            match s.execute("sequence.addHook", json!({"seconds": secs})) {
                Ok(r) => steps.push(json!({"step": "hook", "fromSeconds": r["fromSeconds"], "seconds": r["seconds"]})),
                Err(e) => skipped.push(format!("hook: {e}")),
            }
        }

        // 5d. B-roll over the talk
        if let Some(q) = &broll {
            match s.execute("sequence.addBroll", q.clone()) {
                Ok(r) => steps.push(json!({"step": "broll", "placed": r["placed"], "track": r["track"]})),
                Err(e) => skipped.push(format!("broll: {e}")),
            }
        }

        // 6. look
        if let Some(look) = &look {
            let clips = all_clips(s, true);
            if !clips.is_empty() {
                match s.execute("lumetri.applyPreset", json!({"name": look, "clips": clips})) {
                    Ok(_) => steps.push(json!({"step": "look", "preset": look, "clips": clips.len()})),
                    Err(e) => skipped.push(format!("look: {e}")),
                }
            }
        }

        // 6b. reaction effects: sounds, punch-ins and emphasized captions where somebody reacts
        let mut reaction_sfx: Vec<u64> = Vec::new();
        if let Some(q) = &reactions {
            match s.execute("sequence.addReactions", q.clone()) {
                Ok(r) if r["moments"].as_array().is_some_and(|m| !m.is_empty()) => {
                    reaction_sfx.extend(r["moments"].as_array().into_iter().flatten().filter_map(|m| m["sfx"]["clip"].as_u64()));
                    steps.push(json!({"step": "reactions", "moments": r["moments"].as_array().map(Vec::len), "added": r["added"]}));
                }
                Ok(_) => {}
                Err(e) => skipped.push(format!("reactions: {e}")),
            }
        }

        // 6b. end screen: after the look (the graphics stay ungraded), before the music (which covers it)
        if let Some(q) = &end_screen {
            match s.execute("sequence.addEndScreen", q.clone()) {
                Ok(r) => {
                    steps.push(json!({"step": "endScreen", "seconds": r["seconds"], "layout": r["layout"], "background": r["background"], "clip": r["clip"]}))
                }
                Err(e) => skipped.push(format!("endScreen: {e}")),
            }
        }

        // 7. music
        if let Some(music) = str_p(p, "music").filter(|m| !m.is_empty()) {
            // the reaction sounds are not dialogue: they keep their own level
            let dialogue: Vec<u64> = all_clips(s, false).into_iter().filter(|c| !reaction_sfx.contains(c)).collect();
            match pick_music(s, music, st).map_err(EngineError::Other).and_then(|path| add_music(s, &path, &mut steps)) {
                Ok(music_clips) => {
                    if beat_sync && v1_clips(s).len() > 1 {
                        match s.execute("sequence.cutToBeats", json!({"clip": music_clips.first(), "track": "V1"})) {
                            Ok(r) => steps.push(json!({"step": "beatSync", "result": r})),
                            Err(e) => skipped.push(format!("beatSync: {e}")),
                        }
                    }
                    if duck {
                        let r = (|| -> Result<()> {
                            if !dialogue.is_empty() {
                                s.execute("essentialSound.setType", json!({"clips": dialogue, "type": "dialogue"}))?;
                                s.execute("essentialSound.autoMatch", json!({"clips": dialogue, "target": -16.0}))?;
                            }
                            s.execute("essentialSound.setType", json!({"clips": music_clips, "type": "music"}))?;
                            s.execute("essentialSound.autoMatch", json!({"clips": music_clips, "target": music_lufs}))?;
                            if !dialogue.is_empty() {
                                s.execute("essentialSound.generateDucking", json!({"clips": music_clips}))?;
                            }
                            Ok(())
                        })();
                        match r {
                            Ok(()) => steps.push(json!({"step": "mix", "musicLufs": music_lufs, "ducked": !dialogue.is_empty()})),
                            Err(e) => skipped.push(format!("mix: {e}")),
                        }
                    }
                }
                Err(e) => skipped.push(e.to_string()),
            }
        }

        // 8. narration
        if let Some(text) = str_p(p, "narration").filter(|t| !t.trim().is_empty()) {
            let mut q = json!({"text": text, "seconds": 0.0, "captions": false, "duck": true, "name": "Narration"});
            if let Some(v) = str_p(p, "voice") {
                q["voice"] = json!(v);
            }
            match s.execute("tts.synthesize", q) {
                Ok(_) => steps.push(json!({"step": "narration"})),
                Err(e) => skipped.push(format!("narration: {e}")),
            }
        }

        // 8b. chapters
        if let Some(path) = &chapters {
            let mut q = json!({});
            if let Some(path) = path {
                q["path"] = json!(path);
            }
            match s.execute("sequence.autoChapters", q) {
                Ok(r) => steps.push(json!({"step": "chapters", "count": r["added"], "text": r["text"], "tooFew": r["tooFew"]})),
                Err(e) => skipped.push(format!("chapters: {e}")),
            }
        }

        // 8c. highlight short (from the main edit, which is opened again afterwards)
        let mut highlight_out = Value::Null;
        if let Some(secs) = highlight {
            let q = json!({"seconds": secs, "aspect": vertical.unwrap_or("9:16"), "captions": captions && has_words(s), "name": format!("{name} Highlight")});
            match s.execute("sequence.makeHighlight", q) {
                Ok(r) => {
                    highlight_out = r["output"].clone();
                    steps.push(json!({"step": "highlight", "sequence": r["output"], "startSeconds": r["startSeconds"], "seconds": r["seconds"]}));
                }
                Err(e) => skipped.push(format!("highlight: {e}")),
            }
            s.execute("sequence.open", json!({"item": seq.0}))?;
        }

        // 8d. several shorts
        let mut shorts_out = Value::Null;
        if let Some(n) = shorts {
            let q = json!({"count": n, "seconds": highlight.unwrap_or(45.0), "aspect": vertical.unwrap_or("9:16"), "captions": captions && has_words(s), "name": format!("{name} Short")});
            match s.execute("sequence.makeHighlights", q) {
                Ok(r) => {
                    shorts_out = json!(r["shorts"].as_array().into_iter().flatten().map(|x| x["output"].clone()).collect::<Vec<_>>());
                    steps.push(json!({"step": "shorts", "count": r["count"], "sequences": shorts_out}));
                }
                Err(e) => skipped.push(format!("shorts: {e}")),
            }
            s.execute("sequence.open", json!({"item": seq.0}))?;
        }

        // 9. vertical version
        let mut out_seq = seq;
        if let Some(aspect) = vertical {
            let short_captions = captions && has_words(s);
            match s.execute(
                "sequence.makeShort",
                json!({"aspect": aspect, "mode": "follow", "removeSilence": false, "captions": short_captions, "name": format!("{name} {aspect}")}),
            ) {
                Ok(r) => {
                    if let Some(v) = r["sequence"].as_u64() {
                        out_seq = ItemId(v);
                    }
                    steps.push(json!({"step": "vertical", "sequence": r["sequence"], "width": r["width"], "height": r["height"]}));
                }
                Err(e) => skipped.push(format!("vertical: {e}")),
            }
        }

        // 10. cover
        let mut cover_out = Value::Null;
        if let Some(path) = &cover {
            let mut q = json!({});
            // `cover: true` puts it beside the project, else beside the first clip
            let path = path.clone().or_else(|| {
                let project = str_p(p, "project").filter(|x| !x.is_empty()).map(str::to_string);
                let dir = project.or_else(|| info.first().and_then(|x| item_path(s, x.0)))?;
                let dir = std::path::Path::new(&dir).parent()?;
                let out_name = s.project.item(out_seq).map(|x| x.name.clone()).unwrap_or_else(|| name.clone());
                Some(dir.join(format!("{} cover.png", file_safe(&out_name))).to_string_lossy().into_owned())
            });
            if let Some(path) = path {
                q["path"] = json!(path);
            }
            if let Some(t) = str_p(p, "coverTitle") {
                q["title"] = json!(t);
            }
            match make_cover(s, &q) {
                Ok(r) => {
                    cover_out = r.clone();
                    steps.push(json!({"step": "cover", "path": r["path"], "seconds": r["seconds"]}));
                }
                Err(e) => skipped.push(format!("cover: {e}")),
            }
        }
        // 11. thumbnail candidates, beside the cover
        let mut thumbs_out = Value::Null;
        if let Some(n) = thumbnails {
            let project = str_p(p, "project").filter(|x| !x.is_empty()).map(str::to_string);
            let dir = project
                .or_else(|| info.first().and_then(|x| item_path(s, x.0)))
                .and_then(|f| std::path::Path::new(&f).parent().map(|d| d.to_string_lossy().into_owned()));
            let mut q = json!({"count": n});
            if let Some(d) = dir {
                q["dir"] = json!(d);
            }
            if let Some(t) = str_p(p, "coverTitle") {
                q["title"] = json!(t);
            }
            match s.execute("sequence.makeThumbnails", q) {
                Ok(r) => {
                    thumbs_out = json!(r["thumbnails"].as_array().into_iter().flatten().map(|x| x["path"].clone()).collect::<Vec<_>>());
                    steps.push(json!({"step": "thumbnails", "count": r["count"], "paths": thumbs_out}));
                }
                Err(e) => skipped.push(format!("thumbnails: {e}")),
            }
        }
        // 12. the description text and 13. one export per platform, from the main edit
        let mut description_out = Value::Null;
        let mut export_out = Value::Null;
        if description.is_some() || export.is_some() {
            let project = str_p(p, "project").filter(|x| !x.is_empty()).map(str::to_string);
            let dir = project
                .or_else(|| info.first().and_then(|x| item_path(s, x.0)))
                .and_then(|f| std::path::Path::new(&f).parent().map(|d| d.to_string_lossy().into_owned()));
            let before = s.state.active_sequence;
            s.execute("sequence.open", json!({"item": seq.0}))?;
            if let Some(path) = &description {
                let mut q = json!({});
                match (path, &dir) {
                    (Some(path), _) => q["path"] = json!(path),
                    (None, Some(d)) => {
                        q["path"] = json!(std::path::Path::new(d).join(format!("{} description.txt", file_safe(&name))).to_string_lossy());
                    }
                    (None, None) => {}
                }
                match s.execute("sequence.writeDescription", q) {
                    Ok(r) => {
                        description_out = r["path"].clone();
                        steps.push(json!({"step": "description", "path": r["path"], "chapters": r["chapters"].as_array().map(Vec::len)}));
                    }
                    Err(e) => skipped.push(format!("description: {e}")),
                }
            }
            if let Some(targets) = &export {
                let mut q = json!({"targets": targets, "sequence": seq.0, "name": name, "thumbnails": false});
                if vertical == Some("9:16") && out_seq != seq {
                    q["shortSequence"] = json!(out_seq.0);
                }
                if let Some(d) = &dir {
                    q["dir"] = json!(d);
                }
                match s.execute("export.forPlatforms", q) {
                    Ok(r) => {
                        export_out = r["files"].clone();
                        steps.push(json!({"step": "export", "files": r["files"].as_array().map(|a| a.iter().map(|x| x["path"].clone()).collect::<Vec<_>>())}));
                        for e in r["skipped"].as_array().into_iter().flatten().filter_map(Value::as_str) {
                            skipped.push(format!("export: {e}"));
                        }
                    }
                    Err(e) => skipped.push(format!("export: {e}")),
                }
            }
            if let Some(b) = before {
                s.execute("sequence.open", json!({"item": b.0}))?;
            }
        }
        let duration = s.project.sequence(seq).map(|q| q.duration()).unwrap_or_default();
        let mut result = json!({"sequence": seq.0, "output": out_seq.0, "name": name, "style": st.id, "order": order, "clips": clips,
                  "duration": duration.0, "seconds": duration.seconds(), "steps": steps, "skipped": skipped, "cover": cover_out, "highlight": highlight_out,
                  "shorts": shorts_out, "thumbnails": thumbs_out});
        result["description"] = description_out;
        result["export"] = export_out;
        Ok(result)
    })();
    match built {
        Ok(mut r) => {
            crate::clip_ops::collapse_history(s, n0, "Auto Edit");
            if let Some(path) = str_p(p, "project").filter(|x| !x.is_empty()) {
                match s.execute("file.saveAs", json!({"path": path})) {
                    Ok(_) => r["project"] = json!(path),
                    Err(e) => r["projectError"] = json!(e.to_string()),
                }
            }
            let n = r["skipped"].as_array().map(Vec::len).unwrap_or(0);
            s.toast(if n == 0 { "Auto Edit finished".to_string() } else { format!("Auto Edit finished ({n} steps skipped)") });
            Ok(r)
        }
        Err(e) => {
            while s.history.undo.len() > n0 {
                s.undo();
            }
            s.state.active_sequence = active0;
            Err(e)
        }
    }
}

// ---------------------------------------------------------------- cover image

/// How striking a frame is (straight RGBA8): contrast, colourfulness and detail, with dark,
/// washed-out and flat frames (black frames, fades) scored down.
pub fn frame_score(w: usize, h: usize, rgba: &[u8]) -> f64 {
    let n = w.saturating_mul(h);
    if n == 0 || rgba.len() < n.saturating_mul(4) {
        return 0.0;
    }
    let luma: Vec<f64> =
        rgba.as_chunks::<4>().0.iter().take(n).map(|&[r, g, b, _]| 0.2126 * f64::from(r) + 0.7152 * f64::from(g) + 0.0722 * f64::from(b)).collect();
    let nf = n as f64;
    let mean = luma.iter().sum::<f64>() / nf;
    let std = (luma.iter().map(|l| (l - mean) * (l - mean)).sum::<f64>() / nf).sqrt();
    // Hasler–Süsstrunk colourfulness
    let (mut rg, mut yb) = (Vec::with_capacity(n), Vec::with_capacity(n));
    for &[r, g, b, _] in rgba.as_chunks::<4>().0.iter().take(n) {
        let (r, g, b) = (f64::from(r), f64::from(g), f64::from(b));
        rg.push(r - g);
        yb.push(0.5 * (r + g) - b);
    }
    let ms = |v: &[f64]| {
        let m = v.iter().sum::<f64>() / nf;
        (m, (v.iter().map(|x| (x - m) * (x - m)).sum::<f64>() / nf).sqrt())
    };
    let ((mrg, srg), (myb, syb)) = (ms(&rg), ms(&yb));
    let colour = (srg * srg + syb * syb).sqrt() + 0.3 * (mrg * mrg + myb * myb).sqrt();
    // detail: mean absolute horizontal + vertical gradient
    let mut grad = 0.0;
    let mut cnt = 0usize;
    for y in 0..h.saturating_sub(1) {
        for x in 0..w.saturating_sub(1) {
            let i = y * w + x;
            if let (Some(a), Some(r), Some(d)) = (luma.get(i), luma.get(i + 1), luma.get(i + w)) {
                grad += (a - r).abs() + (a - d).abs();
                cnt += 1;
            }
        }
    }
    let detail = if cnt > 0 { grad / cnt as f64 } else { 0.0 };
    let exposure = if (40.0..=215.0).contains(&mean) { 1.0 } else { 0.4 };
    (std + 0.6 * colour + 2.0 * detail) * exposure
}

pub(crate) fn make_cover(s: &mut Session, p: &Value) -> Result<Value> {
    const CMD: &str = "sequence.makeCover";
    let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
    let dur = q.duration();
    if dur <= Tick::ZERO {
        return Err(bad(CMD, "the sequence is empty"));
    }
    let playhead0 = s.playhead();
    let rate = s.sequence_rate();
    let chosen = match crate::commands::time_p(s, p, "") {
        Some(t) => t.clamp(Tick::ZERO, dur - rate.frame_duration().min(dur)),
        None => {
            let n = u64_p(p, "candidates").unwrap_or(12).clamp(1, MAX_COVER_CANDIDATES) as i64;
            let mut best = (f64::MIN, Tick::ZERO);
            for k in 0..n {
                // spread over the middle 80 %, away from fades at the ends
                let t = Tick((dur.0 as f64 * (0.1 + 0.8 * (k as f64 + 0.5) / n as f64)) as i64);
                s.set_playhead(t);
                let Some(img) = s.render_program(0.25) else { continue };
                let score = frame_score(img.w, img.h, &img.over_black_rgba8());
                if score > best.0 {
                    best = (score, s.playhead());
                }
            }
            best.1
        }
    };
    s.set_playhead(chosen);
    let n0 = s.history.undo.len();
    let mut titled = false;
    if let Some(title) = str_p(p, "title").filter(|t| !t.trim().is_empty()) {
        let (w, h) = s.active_sequence().map(|q| (q.settings.width, q.settings.height)).unwrap_or((1920, 1080));
        let size = f64_p(p, "titleSize").filter(|x| x.is_finite()).unwrap_or(120.0).clamp(8.0, 1000.0) * f64::from(w.min(h).max(1)) / 1080.0;
        let r = s.execute("graphics.newText", json!({"text": title, "size": size, "time": chosen.0, "seconds": 1.0, "newClip": true}));
        if r.is_ok() {
            titled = true;
            let _ = s.execute(
                "graphics.set",
                json!({"props": {"font_style": "Bold", "fill_color": str_p(p, "titleColor").filter(|c| crate::finishing::is_hex_colour(c)).unwrap_or("#ffffff"), "stroke": true, "stroke_width": (size / 12.0).max(1.0), "align": "center",
                                  "position": [f64::from(w) / 2.0, f64::from(h) * 0.82]}, "time": chosen.0}),
            );
        }
    }
    let mut q = json!({"format": "png"});
    if let Some(path) = str_p(p, "path") {
        q["path"] = json!(path);
    }
    let r = s.execute("file.exportFrame", q);
    // the title graphic was only for the picture
    while s.history.undo.len() > n0 {
        s.undo();
    }
    s.set_playhead(playhead0);
    let mut r = r?;
    r["time"] = json!(chosen.0);
    r["seconds"] = json!(chosen.seconds());
    r["titled"] = json!(titled);
    Ok(r)
}
