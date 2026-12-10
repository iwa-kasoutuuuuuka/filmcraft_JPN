//! Translated caption tracks: an existing caption track in any language, as a new track with the
//! same timings and style.
//!
//! | command | menu | what it does |
//! |---|---|---|
//! | `captions.translate` | Sequence ▸ Transcript ▸ Translate Captions… | translate `track` into `language` with an `engine`; one undo step ("Translate Captions") |
//! | `captions.translationSource` | — | the blocks of a track (`index`, `start`, `end`, `text`) for an agent to translate |
//! | `captions.exportAll` | Sequence ▸ Transcript ▸ Export All Captions… | one `<sequence>.<lang>.srt` (or `.vtt`) per caption track in `dir`, to upload multilingual subtitles |
//!
//! Engines (`engine`):
//!
//! - `agent`: the translations come in the call, `lines` = one string per caption block, in
//!   order (`captions.translationSource` lists the blocks). For an MCP agent such as Claude that
//!   does the translating itself. A count that does not match is an error.
//! - `libretranslate`: a LibreTranslate server (`POST /translate {q, source, target, format}`),
//!   by default `http://127.0.0.1:5000`.
//! - `ollama` / `openai`: an OpenAI-compatible chat endpoint (`POST /v1/chat/completions`), by
//!   default Ollama at `http://127.0.0.1:11434` or another server (LM Studio…) at
//!   `http://127.0.0.1:1234`, with the model of Settings ▸ Media Analysis ▸ Caption translation.
//!   Blocks go several to a request as numbered lines and the numbered answer is parsed back;
//!   lines the model dropped are asked for again once.
//! - `http`: whichever of the three servers Settings chose (LibreTranslate when none).
//! - `speech`: the speech model's own translation of the audio into English
//!   (`transcript.createTranslatedCaptions`); only for `language: "en"`.
//!
//! The servers are plain `http://` (on this computer or the local network). The call goes through
//! [`HttpJson`], so hosts and tests can install their own as [`Session::http_json`]. A server that
//! cannot be reached, answers an error or gives an unusable answer fails the command with a message
//! that names it, before anything is edited.
//!
//! The new track is named after the language ("English", "中文", "한국어"…), marked with its
//! language tag, and has the source track's style and caption times. Word timings stay empty (the
//! translation has other words), so the track is never karaoke. `wrap` re-breaks each caption's
//! lines for the language (`maxChars` columns, a Japanese / Chinese / Korean character counts two).
//!
//! Auto Edit's `translate` step ([`auto_step`]) runs this for each language after the captions.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;
use std::time::Duration;

use filmcraft_captions::{Format, WriteOptions};
use filmcraft_project::transcript::{is_wide, needs_space};
use filmcraft_project::{Caption, CaptionTrack, ClipId, TrackId};
use filmcraft_time::Tick;
use serde_json::{Value, json};

use crate::captions::track_param;
use crate::commands::{CommandSpec, bad, str_p};
use crate::{EngineError, Result, Session};

/// Where a LibreTranslate server answers by default.
pub const DEFAULT_LIBRETRANSLATE_URL: &str = "http://127.0.0.1:5000";
/// Where Ollama answers by default.
pub const DEFAULT_OLLAMA_URL: &str = "http://127.0.0.1:11434";
/// Where LM Studio (and other OpenAI-compatible servers) answer by default.
pub const DEFAULT_CHAT_URL: &str = "http://127.0.0.1:1234";
/// The model asked to translate when the settings name none.
pub const DEFAULT_MODEL: &str = "qwen2.5:7b";

/// Most caption blocks one translation takes.
const MAX_BLOCKS: usize = 5000;
/// Longest caption (characters) sent to a server.
const MAX_LINE_CHARS: usize = 4000;
/// Lines and characters per request.
const BATCH_LINES: usize = 20;
const BATCH_CHARS: usize = 4000;
/// Longest answer read from a server.
const MAX_ANSWER: u64 = 4 << 20;
/// Time one request may take (a local model on a slow machine is slow).
const LIBRE_TIMEOUT: Duration = Duration::from_secs(60);
const CHAT_TIMEOUT: Duration = Duration::from_secs(180);
/// Time one translation may take in all.
const TOTAL_BUDGET: Duration = Duration::from_secs(30 * 60);
/// Most languages one Auto Edit translates into.
const MAX_AUTO_LANGUAGES: usize = 8;

// ------------------------------------------------------------------------------------ languages

/// A target (or source) language.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Lang {
    /// BCP-47 tag as the track's `language` (`en`, `zh-Hans`).
    pub code: String,
    /// English name (prompts, the dialog).
    pub name: String,
    /// The language's own name: the track's name.
    pub native: String,
    /// The code LibreTranslate uses.
    pub libre: String,
}

/// (tag, English name, own name, LibreTranslate code) of the languages the dialog offers and more.
const LANGS: [(&str, &str, &str, &str); 18] = [
    ("en", "English", "English", "en"),
    ("zh-Hans", "Chinese (Simplified)", "中文", "zh"),
    ("zh-Hant", "Chinese (Traditional)", "繁體中文", "zt"),
    ("ko", "Korean", "한국어", "ko"),
    ("es", "Spanish", "Español", "es"),
    ("fr", "French", "Français", "fr"),
    ("de", "German", "Deutsch", "de"),
    ("pt", "Portuguese", "Português", "pt"),
    ("id", "Indonesian", "Bahasa Indonesia", "id"),
    ("th", "Thai", "ไทย", "th"),
    ("vi", "Vietnamese", "Tiếng Việt", "vi"),
    ("ja", "Japanese", "日本語", "ja"),
    ("it", "Italian", "Italiano", "it"),
    ("ru", "Russian", "Русский", "ru"),
    ("ar", "Arabic", "العربية", "ar"),
    ("hi", "Hindi", "हिन्दी", "hi"),
    ("tr", "Turkish", "Türkçe", "tr"),
    ("nl", "Dutch", "Nederlands", "nl"),
];

/// The language codes the Translate Captions dialog offers.
pub const DIALOG_LANGUAGES: [&str; 11] = ["en", "zh-Hans", "zh-Hant", "ko", "es", "fr", "de", "pt", "id", "th", "vi"];

fn lang_from_row(r: &(&str, &str, &str, &str)) -> Lang {
    Lang { code: r.0.into(), name: r.1.into(), native: r.2.into(), libre: r.3.into() }
}

/// The language a code or name stands for: `en`, `zh-Hans` (also `zh`, `zh-CN`), `zh-Hant`
/// (`zh-TW`), `ko`… or its English name; any other well-formed tag (`sv`, `pt-BR`) is taken as
/// it is. `None` for anything else.
pub fn lang(code: &str) -> Option<Lang> {
    let t = code.trim().replace('_', "-");
    if t.is_empty() || t.len() > 16 {
        return None;
    }
    let k = t.to_ascii_lowercase();
    let k = match k.as_str() {
        "zh" | "zh-cn" | "zh-sg" | "cn" | "chinese" | "zh-hans-cn" => "zh-hans",
        "zh-tw" | "zh-hk" | "zh-mo" | "zh-hant-tw" => "zh-hant",
        "jp" | "jpn" => "ja",
        other => other,
    };
    if let Some(r) = LANGS.iter().find(|r| r.0.eq_ignore_ascii_case(k) || r.1.eq_ignore_ascii_case(k)) {
        return Some(lang_from_row(r));
    }
    // another well-formed tag: 2-3 letters, then up to three subtags
    let mut parts = k.split('-');
    let primary = parts.next()?;
    let ok = (2..=3).contains(&primary.len())
        && primary.chars().all(|c| c.is_ascii_lowercase())
        && parts.all(|p| (1..=8).contains(&p.len()) && p.chars().all(|c| c.is_ascii_alphanumeric()));
    ok.then(|| {
        let code = match k.split_once('-') {
            Some((a, b)) => format!("{a}-{b}"),
            None => k.to_string(),
        };
        Lang { name: code.clone(), native: code.to_uppercase(), libre: primary.to_string(), code }
    })
}

fn lang_p(p: &Value, key: &str, cmd: &str) -> Result<Lang> {
    let v = str_p(p, key).ok_or_else(|| bad(cmd, format!("`{key}` is required (en, zh-Hans, zh-Hant, ko, es, fr, de, pt, id, th, vi…)")))?;
    lang(v).ok_or_else(|| bad(cmd, format!("`{key}`: `{v}` is not a language code")))
}

// ------------------------------------------------------------------------------------ HTTP

/// Why a request to a translation server failed.
#[derive(Clone, Debug, PartialEq)]
pub enum HttpFail {
    /// Nothing answers at the address.
    Unreachable,
    /// The server answered with an HTTP error.
    Status(u16, String),
    /// Anything else (unusable answer, timeout, no HTTP client in this build).
    Other(String),
}

/// How a translation request reaches a server: POST a JSON body to a URL and read JSON back.
/// [`Session::http_json`] replaces the built-in client (hosts, tests).
pub trait HttpJson: Send + Sync {
    fn post_json(&self, url: &str, body: &Value, timeout: Duration) -> std::result::Result<Value, HttpFail>;
}

/// The built-in client: the one the narration engines use (native builds with the `tts` feature).
pub struct NativeHttp;

impl HttpJson for NativeHttp {
    fn post_json(&self, url: &str, body: &Value, timeout: Duration) -> std::result::Result<Value, HttpFail> {
        use filmcraft_speech::tts::{PostError, post_json};
        post_json(url, body, timeout, MAX_ANSWER).map_err(|e| match e {
            PostError::Unreachable => HttpFail::Unreachable,
            PostError::Status(c, m) => HttpFail::Status(c, m),
            PostError::Other(m) => HttpFail::Other(m),
        })
    }
}

fn http_of(s: &Session) -> Arc<dyn HttpJson> {
    s.http_json.clone().unwrap_or_else(|| Arc::new(NativeHttp))
}

/// A server address: plain `http://host[:port]`, no query, a trailing `/` dropped.
fn check_url(url: &str, label: &str, cmd: &str) -> Result<String> {
    let u = url.trim().trim_end_matches('/');
    let ok = u.len() <= 2048
        && u.strip_prefix("http://").is_some_and(|rest| !rest.is_empty() && !rest.starts_with('/'))
        && !u.chars().any(|c| c.is_whitespace() || c.is_control() || matches!(c, '?' | '#'));
    if ok {
        Ok(u.to_string())
    } else {
        Err(bad(cmd, format!("{label} address must look like http://127.0.0.1:5000 (plain http, on this computer or network; got `{url}`)")))
    }
}

// ------------------------------------------------------------------------------------ engines

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum RemoteKind {
    Libre,
    Chat,
}

#[derive(Clone, Debug)]
struct Remote {
    kind: RemoteKind,
    /// Engine id as reported.
    id: &'static str,
    /// What the error messages call the server.
    label: &'static str,
    url: String,
    model: String,
}

enum Engine {
    Agent(Vec<String>),
    Speech,
    Remote(Remote),
}

impl Engine {
    fn id(&self) -> &'static str {
        match self {
            Engine::Agent(_) => "agent",
            Engine::Speech => "speech",
            Engine::Remote(r) => r.id,
        }
    }
}

/// The engine a call asks for: `engine` (`agent`, `speech`, `libretranslate`, `ollama`, `openai`,
/// `http`), else `agent` when the call has `lines`, else the one set in Settings.
fn engine_p(s: &Session, p: &Value, cmd: &str, blocks: usize) -> Result<Engine> {
    let prefs = &s.prefs.media_analysis;
    let named = match p.get("engine") {
        None | Some(Value::Null) => None,
        Some(Value::String(e)) if !e.trim().is_empty() => Some(e.trim().to_ascii_lowercase().replace(['-', '_', ' '], "")),
        Some(_) => return Err(bad(cmd, "`engine` must be agent, libretranslate, ollama, openai, http or speech")),
    };
    let id = match named.as_deref() {
        Some("http") => match prefs.translation_engine.as_str() {
            "off" | "" => "libretranslate".to_string(),
            other => other.to_string(),
        },
        Some(e) => e.to_string(),
        None if p.get("lines").is_some_and(|l| !l.is_null()) => "agent".into(),
        None => match prefs.translation_engine.as_str() {
            "off" | "" => {
                return Err(bad(
                    cmd,
                    "no translation engine: pass `engine` (agent with `lines`, libretranslate, ollama, openai or speech) or choose one in Settings ▸ Media Analysis ▸ Caption translation",
                ));
            }
            other => other.to_string(),
        },
    };
    let url_p = |default: &str, label: &str| -> Result<String> {
        let u = str_p(p, "url").filter(|u| !u.trim().is_empty()).unwrap_or(default);
        check_url(u, label, cmd)
    };
    let model = str_p(p, "model").map(str::trim).filter(|m| !m.is_empty()).unwrap_or(prefs.translation_model.trim()).to_string();
    let model = if model.is_empty() { DEFAULT_MODEL.to_string() } else { model };
    match id.as_str() {
        "agent" => {
            let lines = p.get("lines").and_then(Value::as_array).ok_or_else(|| {
                bad(cmd, "the agent engine needs `lines`: one translated string per caption block, in order (see captions.translationSource)")
            })?;
            if lines.len() != blocks {
                return Err(bad(
                    cmd,
                    format!(
                        "`lines` has {} lines but the track has {blocks} caption blocks (one line per block, in order; captions.translationSource lists them)",
                        lines.len()
                    ),
                ));
            }
            let mut out = Vec::with_capacity(lines.len());
            for (i, l) in lines.iter().enumerate() {
                let t = l.as_str().ok_or_else(|| bad(cmd, format!("lines[{i}] must be a string")))?;
                if t.chars().count() > MAX_LINE_CHARS {
                    return Err(bad(cmd, format!("lines[{i}] is longer than {MAX_LINE_CHARS} characters")));
                }
                out.push(t.to_string());
            }
            Ok(Engine::Agent(out))
        }
        "speech" => Ok(Engine::Speech),
        "libretranslate" | "libre" => Ok(Engine::Remote(Remote {
            kind: RemoteKind::Libre,
            id: "libretranslate",
            label: "LibreTranslate",
            url: url_p(&prefs.libre_translate_url, "LibreTranslate")?,
            model,
        })),
        "ollama" => Ok(Engine::Remote(Remote { kind: RemoteKind::Chat, id: "ollama", label: "Ollama", url: url_p(&prefs.ollama_url, "Ollama")?, model })),
        "openai" | "chat" | "lmstudio" => Ok(Engine::Remote(Remote {
            kind: RemoteKind::Chat,
            id: "openai",
            label: "The OpenAI-compatible translation server",
            url: url_p(&prefs.chat_url, "OpenAI-compatible server")?,
            model,
        })),
        other => Err(bad(cmd, format!("unknown engine `{other}` (agent, libretranslate, ollama, openai, http or speech)"))),
    }
}

/// An error that names the server and says nothing was changed.
fn server_err(r: &Remote, f: HttpFail) -> EngineError {
    match f {
        HttpFail::Unreachable => {
            EngineError::Other(format!("{} could not be reached at {} (is the server running?). The captions were not changed.", r.label, r.url))
        }
        HttpFail::Status(code, msg) => {
            EngineError::Other(format!("{} at {} answered HTTP {code}: {}. The captions were not changed.", r.label, r.url, msg.trim()))
        }
        HttpFail::Other(msg) => EngineError::Other(format!("{} at {}: {msg}. The captions were not changed.", r.label, r.url)),
    }
}

fn unusable(r: &Remote, why: impl std::fmt::Display) -> EngineError {
    EngineError::Other(format!("{} at {} sent an answer that cannot be used ({why}). The captions were not changed.", r.label, r.url))
}

/// Split `lines` into requests: at most [`BATCH_LINES`] lines and [`BATCH_CHARS`] characters each
/// (a longer single line is a request of its own).
pub fn batches(lines: &[String]) -> Vec<std::ops::Range<usize>> {
    let mut out = Vec::new();
    let (mut a, mut chars) = (0usize, 0usize);
    for (i, l) in lines.iter().enumerate() {
        let n = l.chars().count();
        if i > a && (i - a >= BATCH_LINES || chars + n > BATCH_CHARS) {
            out.push(a..i);
            a = i;
            chars = 0;
        }
        chars += n;
    }
    if a < lines.len() {
        out.push(a..lines.len());
    }
    out
}

/// Translate `lines` on a server, batch after batch. Nothing is returned unless every line came back.
fn run_remote(http: &dyn HttpJson, r: &Remote, lines: &[String], source: Option<&Lang>, target: &Lang) -> Result<Vec<String>> {
    let t0 = web_time::Instant::now();
    let mut out: Vec<String> = Vec::with_capacity(lines.len());
    for range in batches(lines) {
        if t0.elapsed() > TOTAL_BUDGET {
            return Err(EngineError::Other(format!("{} took longer than {} minutes; the captions were not changed", r.label, TOTAL_BUDGET.as_secs() / 60)));
        }
        let chunk = lines.get(range).unwrap_or_default();
        let done = match r.kind {
            RemoteKind::Libre => libre_batch(http, r, chunk, source, target)?,
            RemoteKind::Chat => chat_batch(http, r, chunk, source, target)?,
        };
        out.extend(done);
    }
    Ok(out)
}

fn libre_batch(http: &dyn HttpJson, r: &Remote, chunk: &[String], source: Option<&Lang>, target: &Lang) -> Result<Vec<String>> {
    let body = json!({"q": chunk, "source": source.map_or("auto", |l| l.libre.as_str()), "target": target.libre, "format": "text"});
    let v = http.post_json(&format!("{}/translate", r.url), &body, LIBRE_TIMEOUT).map_err(|e| server_err(r, e))?;
    if let Some(e) = v.get("error").and_then(Value::as_str) {
        return Err(EngineError::Other(format!("{} at {} refused the request: {e}. The captions were not changed.", r.label, r.url)));
    }
    let got: Vec<String> = match v.get("translatedText") {
        Some(Value::Array(a)) => a.iter().map(|x| x.as_str().unwrap_or_default().to_string()).collect(),
        Some(Value::String(t)) => vec![t.clone()],
        _ => return Err(unusable(r, "no `translatedText`")),
    };
    if got.len() != chunk.len() {
        return Err(unusable(r, format!("{} translations for {} lines", got.len(), chunk.len())));
    }
    Ok(got)
}

fn chat_batch(http: &dyn HttpJson, r: &Remote, chunk: &[String], source: Option<&Lang>, target: &Lang) -> Result<Vec<String>> {
    let mut got = chat_ask(http, r, chunk, source, target)?;
    // lines the model dropped are asked for once more, on their own
    let missing: Vec<usize> = got.iter().enumerate().filter(|(_, g)| g.is_none()).map(|(i, _)| i).collect();
    if !missing.is_empty() {
        let again: Vec<String> = missing.iter().filter_map(|i| chunk.get(*i).cloned()).collect();
        let second = chat_ask(http, r, &again, source, target)?;
        for (k, i) in missing.iter().enumerate() {
            if let (Some(slot), Some(v)) = (got.get_mut(*i), second.get(k)) {
                *slot = v.clone();
            }
        }
    }
    let lacking = got.iter().filter(|g| g.is_none()).count();
    if lacking > 0 {
        return Err(unusable(r, format!("no translation for {lacking} of {} lines", chunk.len())));
    }
    Ok(got.into_iter().flatten().collect())
}

fn chat_ask(http: &dyn HttpJson, r: &Remote, lines: &[String], source: Option<&Lang>, target: &Lang) -> Result<Vec<Option<String>>> {
    let from = source.map_or("the original language".to_string(), |l| l.name.clone());
    let system = format!(
        "You translate subtitles from {from} into {to}. The user sends numbered lines. Reply with the same numbers, one translated line per number, and nothing else: no notes, no quotes, no merged or split lines. Keep names, numbers and tone.",
        to = target.name
    );
    let numbered: String = lines.iter().enumerate().map(|(i, l)| format!("{}. {l}", i + 1)).collect::<Vec<_>>().join("\n");
    let body = json!({
        "model": r.model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": numbered}],
        "temperature": 0,
        "stream": false,
    });
    let v = http.post_json(&format!("{}/v1/chat/completions", r.url), &body, CHAT_TIMEOUT).map_err(|e| server_err(r, e))?;
    if let Some(e) = v.pointer("/error/message").and_then(Value::as_str) {
        return Err(EngineError::Other(format!("{} at {} refused the request: {e}. The captions were not changed.", r.label, r.url)));
    }
    let content = v.pointer("/choices/0/message/content").and_then(Value::as_str).ok_or_else(|| unusable(r, "no `choices[0].message.content`"))?;
    Ok(parse_numbered(content, lines.len()))
}

/// The translations in a model's numbered answer (`1. text`, `2) text`, `[3] text`, `4: text`),
/// slot `i` for number `i + 1`. A line without a number continues the line before it; numbers
/// outside `1..=expected` and numbers that come twice are ignored (extra lines); a number that
/// is missing, or has no text, is `None`. A plain answer with no numbers for one line is that line.
/// `<think>` blocks and code fences are dropped.
pub fn parse_numbered(content: &str, expected: usize) -> Vec<Option<String>> {
    let cleaned = strip_wrappers(content);
    let mut out: Vec<Option<String>> = vec![None; expected];
    let mut current: Option<usize> = None;
    let mut any_marker = false;
    for raw in cleaned.lines() {
        let line = raw.trim();
        if line.is_empty() {
            continue;
        }
        match marker(line) {
            Some((n, rest)) => {
                any_marker = true;
                current = None;
                if let Some(i) = n.checked_sub(1).filter(|i| *i < expected)
                    && let Some(slot) = out.get_mut(i)
                    && slot.is_none()
                {
                    *slot = Some(rest.to_string());
                    current = Some(i);
                }
            }
            None => {
                if let Some(i) = current
                    && let Some(Some(t)) = out.get_mut(i)
                {
                    if !t.is_empty() && needs_space(t, line) {
                        t.push(' ');
                    }
                    t.push_str(line);
                }
            }
        }
    }
    if expected == 1 && !any_marker {
        let t = cleaned.lines().map(str::trim).filter(|l| !l.is_empty()).collect::<Vec<_>>().join(" ");
        if let (Some(slot), false) = (out.get_mut(0), t.is_empty()) {
            *slot = Some(t);
        }
    }
    for slot in &mut out {
        if slot.as_deref().is_some_and(|t| t.trim().is_empty()) {
            *slot = None;
        }
    }
    out
}

fn strip_wrappers(content: &str) -> String {
    let mut s = content.to_string();
    // reasoning models: <think> … </think>
    while let Some(a) = s.find("<think>") {
        let end = s.get(a..).and_then(|t| t.find("</think>")).map(|b| a + b + "</think>".len()).unwrap_or(s.len());
        s.replace_range(a..end, "");
    }
    s.lines().filter(|l| !l.trim_start().starts_with("```")).collect::<Vec<_>>().join("\n")
}

/// `(number, text)` of a line that starts with a number marker (`1.`, `2)`, `[3]`, `4:`, `5、`).
fn marker(line: &str) -> Option<(usize, &str)> {
    let t = line.trim_start_matches(['[', '(', '#', '「', '（']);
    let digits = t.find(|c: char| !c.is_ascii_digit()).unwrap_or(t.len());
    if digits == 0 || digits > 5 {
        return None;
    }
    let n: usize = t.get(..digits)?.parse().ok()?;
    let mut rest = t.get(digits..)?.chars();
    let sep = rest.next()?;
    if !matches!(sep, '.' | ')' | ']' | ':' | '、' | '．' | '：' | '）' | '」') {
        return None;
    }
    let after = rest.as_str();
    // 3.5 million, 10:30 pm: a decimal or a time is text, not a marker
    if matches!(sep, '.' | ':') && after.chars().next().is_some_and(|c| c.is_ascii_digit()) {
        return None;
    }
    Some((n, after.trim()))
}

// ------------------------------------------------------------------------------------ text

/// The text of a caption as one line (what is translated): markup removed, lines joined.
fn flatten(c: &Caption) -> String {
    let mut out = String::new();
    for l in c.plain_lines() {
        let l = l.trim();
        if l.is_empty() {
            continue;
        }
        if !out.is_empty() && needs_space(&out, l) {
            out.push(' ');
        }
        out.push_str(l);
    }
    out
}

/// Columns a character takes: two for Japanese, Chinese and Korean characters, else one.
fn cols(c: char) -> usize {
    if is_wide(c) || matches!(c as u32, 0x1100..=0x11FF | 0x3130..=0x318F | 0xAC00..=0xD7AF) { 2 } else { 1 }
}

fn width(s: &str) -> usize {
    s.chars().map(cols).sum()
}

/// Characters that do not start a line (closing punctuation).
fn no_start(c: char) -> bool {
    matches!(c, '。' | '、' | '，' | '．' | '！' | '？' | '）' | '」' | '』' | '】' | '”' | '’' | ',' | '.' | '!' | '?' | ':' | ';' | ')' | '％' | '：' | '；')
}

/// Break `text` into lines of at most `max` columns: between words where the script has spaces,
/// between any two characters in Japanese / Chinese / Korean text (never before closing
/// punctuation). A word longer than a line stays whole.
pub fn wrap(text: &str, max: usize) -> String {
    let max = max.max(1);
    // (token, a space came before it)
    let mut tokens: Vec<(String, bool)> = Vec::new();
    let (mut cur, mut cur_space, mut pending) = (String::new(), false, false);
    for ch in text.chars() {
        if ch.is_whitespace() {
            if !cur.is_empty() {
                tokens.push((std::mem::take(&mut cur), cur_space));
            }
            pending = true;
        } else if is_wide(ch) {
            if !cur.is_empty() {
                tokens.push((std::mem::take(&mut cur), cur_space));
            }
            tokens.push((ch.to_string(), pending));
            pending = false;
        } else {
            if cur.is_empty() {
                cur_space = pending;
                pending = false;
            }
            cur.push(ch);
        }
    }
    if !cur.is_empty() {
        tokens.push((cur, cur_space));
    }
    let mut lines: Vec<String> = Vec::new();
    let (mut line, mut w) = (String::new(), 0usize);
    for (tok, space) in tokens {
        let tw = width(&tok);
        let sp = usize::from(space && !line.is_empty());
        let keep = tok.chars().next().is_some_and(no_start);
        if !line.is_empty() && w + sp + tw > max && !keep {
            lines.push(std::mem::take(&mut line));
            w = 0;
        }
        if !line.is_empty() && space {
            line.push(' ');
            w += 1;
        }
        line.push_str(&tok);
        w += tw;
    }
    if !line.is_empty() {
        lines.push(line);
    }
    lines.join("\n")
}

// ------------------------------------------------------------------------------------ commands

type Run = fn(&mut Session, &Value) -> Result<Value>;
type Enabled = fn(&Session) -> std::result::Result<(), String>;

fn spec(id: &'static str, label: &'static str, menu: &'static [&'static str], params: &'static str, enabled: Enabled, run: Run, journal: bool) -> CommandSpec {
    CommandSpec { id, label, menu, shortcut: None, params, enabled, run, journal }
}

fn has_caption_text(s: &Session) -> std::result::Result<(), String> {
    crate::commands::has_seq(s)?;
    if s.active_sequence().is_some_and(|q| q.caption_tracks.iter().any(|t| !t.captions.is_empty())) { Ok(()) } else { Err("there are no captions".into()) }
}

pub(crate) fn commands() -> Vec<CommandSpec> {
    vec![
        spec(
            "captions.translate",
            "Translate Captions…",
            &["Sequence", "Transcript"],
            r#"{"track":id|"C1"?,"language":"en"|"zh-Hans"|"zh-Hant"|"ko"|"es"|"fr"|"de"|"pt"|"id"|"th"|"vi"|BCP-47,"engine":"agent"|"libretranslate"|"ollama"|"openai"|"http"|"speech"?,"lines":[str]? (agent: one per caption block, in order),"url":http://host:port?,"model":str?,"source":lang?,"name":str?,"wrap":bool=false,"maxChars":4..200=42}"#,
            has_caption_text,
            translate,
            true,
        ),
        spec("captions.translationSource", "Caption Translation Source", &[], r#"{"track":id|"C1"?}"#, has_caption_text, translation_source, false),
        spec(
            "captions.exportAll",
            "Export All Captions…",
            &["Sequence", "Transcript"],
            r#"{"dir":path,"format":"srt"|"vtt"="srt"}"#,
            has_caption_text,
            export_all,
            false,
        ),
    ]
}

/// The blocks of a track: (start, duration, plain text on one line).
fn blocks_of(track: &CaptionTrack) -> Vec<(Tick, Tick, String)> {
    track.captions.iter().map(|c| (c.start, c.duration, flatten(c))).collect()
}

fn translation_source(s: &mut Session, p: &Value) -> Result<Value> {
    const CMD: &str = "captions.translationSource";
    let tid = track_param(s, p).ok_or_else(|| bad(CMD, "no such caption track"))?;
    let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
    let t = q.caption_track(tid).ok_or_else(|| bad(CMD, "no such caption track"))?;
    let blocks: Vec<Value> =
        blocks_of(t).into_iter().enumerate().map(|(i, (a, d, text))| json!({"index": i, "start": a.0, "end": (a + d).0, "text": text})).collect();
    Ok(json!({"track": t.id.0, "name": t.name, "language": t.language, "count": blocks.len(), "blocks": blocks}))
}

fn translate(s: &mut Session, p: &Value) -> Result<Value> {
    const CMD: &str = "captions.translate";
    let target = lang_p(p, "language", CMD)?;
    // None: the track's language; Some(None): detected ("auto")
    let source: Option<Option<Lang>> = match p.get("source") {
        None | Some(Value::Null) => None,
        Some(Value::String(l)) if l.trim().is_empty() || l.trim().eq_ignore_ascii_case("auto") => Some(None),
        Some(Value::String(l)) => Some(Some(lang(l).ok_or_else(|| bad(CMD, format!("`source`: `{l}` is not a language code")))?)),
        Some(_) => return Err(bad(CMD, "`source` must be a language code")),
    };
    let wrap_on = match p.get("wrap") {
        None | Some(Value::Null) => false,
        Some(v) => v.as_bool().ok_or_else(|| bad(CMD, "`wrap` must be true or false"))?,
    };
    let max_chars = match p.get("maxChars") {
        None | Some(Value::Null) => 42usize,
        Some(v) => v
            .as_u64()
            .or_else(|| v.as_f64().filter(|f| f.is_finite() && f.fract() == 0.0 && *f >= 0.0).map(|f| f as u64))
            .filter(|n| (4..=200).contains(n))
            .and_then(|n| usize::try_from(n).ok())
            .ok_or_else(|| bad(CMD, "`maxChars` must be a whole number from 4 to 200"))?,
    };
    let name = match p.get("name") {
        None | Some(Value::Null) => target.native.clone(),
        Some(Value::String(n)) if !n.trim().is_empty() && n.chars().count() <= 100 => n.trim().to_string(),
        Some(_) => return Err(bad(CMD, "`name` must be a text of 1 to 100 characters")),
    };
    let tid = track_param(s, p).ok_or_else(|| bad(CMD, "no such caption track (pass `track`: an id or \"C1\")"))?;
    let (blocks, src_tag) = {
        let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
        let t = q.caption_track(tid).ok_or_else(|| bad(CMD, "no such caption track"))?;
        (blocks_of(t), t.language.clone())
    };
    if blocks.is_empty() {
        return Err(bad(CMD, "the caption track has no captions"));
    }
    if blocks.len() > MAX_BLOCKS {
        return Err(bad(CMD, format!("the track has more than {MAX_BLOCKS} captions")));
    }
    let engine = engine_p(s, p, CMD, blocks.len())?;
    let source: Option<Lang> = source.unwrap_or_else(|| lang(&src_tag));
    let engine_id = engine.id();

    let mut lines: Vec<String> = match engine {
        Engine::Speech => return translate_with_speech(s, p, &target, &name),
        Engine::Agent(l) => l,
        Engine::Remote(r) => {
            let src_lines: Vec<String> = blocks.iter().map(|b| b.2.clone()).collect();
            if let Some(i) = src_lines.iter().position(|l| l.chars().count() > MAX_LINE_CHARS) {
                return Err(bad(CMD, format!("caption {} is longer than {MAX_LINE_CHARS} characters", i + 1)));
            }
            // blanks are not sent: a caption with only markup stays blank
            let idx: Vec<usize> = src_lines.iter().enumerate().filter(|(_, l)| !l.trim().is_empty()).map(|(i, _)| i).collect();
            let send: Vec<String> = idx.iter().filter_map(|i| src_lines.get(*i).cloned()).collect();
            let done = run_remote(http_of(s).as_ref(), &r, &send, source.as_ref(), &target)?;
            let mut all = vec![String::new(); src_lines.len()];
            for (k, i) in idx.iter().enumerate() {
                if let (Some(slot), Some(v)) = (all.get_mut(*i), done.get(k)) {
                    *slot = v.clone();
                }
            }
            all
        }
    };
    for (i, l) in lines.iter_mut().enumerate() {
        let t = l.split_whitespace().collect::<Vec<_>>().join(" ");
        let blank_source = blocks.get(i).is_none_or(|b| b.2.trim().is_empty());
        if t.is_empty() && !blank_source {
            return Err(bad(CMD, format!("the translation of caption {} is empty", i + 1)));
        }
        *l = if wrap_on { wrap(&t, max_chars) } else { t };
    }

    let lang_code = target.code.clone();
    let track_name = name.clone();
    let n = lines.len();
    let new_id = s.edit_sequence("Translate Captions", |q, ctx, st| {
        let src = q.caption_track(tid).ok_or_else(|| bad(CMD, "the caption track is gone"))?.clone();
        if src.captions.len() != lines.len() {
            return Err(bad(CMD, "the captions changed during the translation"));
        }
        let id = TrackId(ctx.alloc());
        let mut t = CaptionTrack::new(id, track_name, src.format);
        t.language = lang_code;
        t.style = src.style.clone();
        // the translation has other words than the speech: nothing to light up
        t.style.karaoke = false;
        t.enabled = src.enabled;
        t.sync_lock = src.sync_lock;
        t.captions = src
            .captions
            .iter()
            .zip(lines)
            .map(|(c, text)| Caption {
                id: ClipId(ctx.alloc()),
                start: c.start,
                duration: c.duration,
                text,
                speaker: c.speaker.clone(),
                cue_id: None,
                settings: c.settings.clone(),
                words: Vec::new(),
                emphasis: false,
            })
            .collect();
        q.caption_tracks.insert(0, t);
        st.caption_selection.clear();
        Ok(id)
    })?;
    Ok(json!({"track": new_id.0, "name": name, "language": target.code, "engine": engine_id, "captions": n, "source": tid.0}))
}

/// The speech model's translation of the audio, English only.
fn translate_with_speech(s: &mut Session, p: &Value, target: &Lang, name: &str) -> Result<Value> {
    const CMD: &str = "captions.translate";
    if target.code != "en" {
        return Err(bad(
            CMD,
            "the speech engine only translates into English (`language: \"en\"`); use agent, libretranslate, ollama or openai for other languages",
        ));
    }
    let mut q = json!({"name": name});
    for k in ["model", "maxChars", "lines", "format"] {
        if let Some(v) = p.get(k) {
            q[k] = v.clone();
        }
    }
    if let Some(l) = str_p(p, "source").filter(|l| !l.is_empty()) {
        q["language"] = json!(l);
    }
    let n0 = s.history.undo.len();
    let r = s.execute("transcript.createTranslatedCaptions", q)?;
    crate::clip_ops::collapse_history(s, n0, "Translate Captions");
    Ok(json!({"track": r["track"], "name": name, "language": "en", "engine": "speech", "captions": r["captions"]}))
}

// ------------------------------------------------------------------------------------ export all

/// A file-name part: letters, digits and `-_.`; anything else becomes `_`.
fn file_part(s: &str, max: usize) -> String {
    let t: String = s.chars().map(|c| if c.is_alphanumeric() || matches!(c, '-' | '_' | '.' | ' ' | '(' | ')') { c } else { '_' }).take(max).collect();
    t.trim_matches(|c: char| c == ' ' || c == '.').to_string()
}

fn export_all(s: &mut Session, p: &Value) -> Result<Value> {
    const CMD: &str = "captions.exportAll";
    let dir = str_p(p, "dir").map(str::trim).filter(|d| !d.is_empty()).ok_or_else(|| bad(CMD, "`dir` (the folder to write to) is required"))?.to_string();
    let format = match p.get("format") {
        None | Some(Value::Null) => Format::Srt,
        Some(v) => match v.as_str().map(str::to_ascii_lowercase).as_deref() {
            Some("srt") => Format::Srt,
            Some("vtt") => Format::WebVtt,
            _ => return Err(bad(CMD, "`format` must be srt or vtt")),
        },
    };
    let seq_name = {
        let id = s.state.active_sequence.ok_or(EngineError::NoSequence)?;
        s.project.item(id).map(|i| i.name.clone()).unwrap_or_default()
    };
    let stem = Some(file_part(&seq_name, 80)).filter(|t| !t.is_empty()).unwrap_or_else(|| "captions".into());
    let q = s.active_sequence().ok_or(EngineError::NoSequence)?;
    let rate = q.settings.frame_rate;
    let mut used: BTreeSet<String> = BTreeSet::new();
    let mut files: Vec<(String, Value, Vec<u8>)> = Vec::new();
    let mut skipped: Vec<Value> = Vec::new();
    for (i, t) in q.caption_tracks.iter().enumerate() {
        if t.captions.is_empty() {
            skipped.push(json!({"track": t.id.0, "reason": "no captions"}));
            continue;
        }
        let tag = Some(file_part(&t.language, 20))
            .filter(|l| !l.is_empty())
            .unwrap_or_else(|| Some(file_part(&t.name, 20)).filter(|l| !l.is_empty()).unwrap_or_else(|| format!("track{}", i + 1)));
        let mut file = format!("{stem}.{tag}.{}", format.extension());
        let mut k = 2;
        while !used.insert(file.to_lowercase()) {
            file = format!("{stem}.{tag}-{k}.{}", format.extension());
            k += 1;
        }
        let doc = filmcraft_captions::document_from_track(t, Tick::ZERO);
        let bytes = filmcraft_captions::write(&doc, format, WriteOptions { drop_frame: true, rate: Some(rate) });
        let info = json!({"track": t.id.0, "name": t.name, "language": t.language, "captions": doc.cues.len(), "bytes": bytes.len()});
        files.push((file, info, bytes));
    }
    if files.is_empty() {
        return Err(bad(CMD, "there are no captions to export"));
    }
    let dir_trim = dir.trim_end_matches(['/', '\\']);
    let _ = std::fs::create_dir_all(&dir);
    let mut written: Vec<Value> = Vec::new();
    for (file, mut info, bytes) in files {
        let path = format!("{dir_trim}/{file}");
        s.services.write_file(&path, &bytes).map_err(|e| EngineError::Other(format!("{path}: {e}")))?;
        info["path"] = json!(path);
        written.push(info);
    }
    Ok(json!({"dir": dir, "format": format.extension(), "files": written, "skipped": skipped}))
}

// ------------------------------------------------------------------------------------ Auto Edit

/// Auto Edit's `translate`: a language, or a list of them (at most 8), as codes. `translateLines`
/// (language → one line per caption block) is checked here too.
pub(crate) fn auto_languages(p: &Value, cmd: &str) -> Result<Vec<String>> {
    let mut out: Vec<String> = Vec::new();
    let mut add = |v: &Value| -> Result<()> {
        let t = v.as_str().ok_or_else(|| bad(cmd, "`translate` must be a language code or a list of them (\"en\" or [\"en\", \"ko\"])"))?;
        let l = lang(t).ok_or_else(|| bad(cmd, format!("`translate`: `{t}` is not a language code")))?;
        if !out.contains(&l.code) {
            out.push(l.code);
        }
        Ok(())
    };
    match p.get("translate") {
        None | Some(Value::Null) | Some(Value::Bool(false)) => {}
        Some(Value::Array(a)) => a.iter().try_for_each(&mut add)?,
        Some(v @ Value::String(_)) => add(v)?,
        Some(_) => return Err(bad(cmd, "`translate` must be a language code or a list of them (\"en\" or [\"en\", \"ko\"])")),
    }
    if out.len() > MAX_AUTO_LANGUAGES {
        return Err(bad(cmd, format!("`translate` takes at most {MAX_AUTO_LANGUAGES} languages")));
    }
    match p.get("translateLines") {
        None | Some(Value::Null) => {}
        Some(Value::Object(m)) => {
            for (k, v) in m {
                lang(k).ok_or_else(|| bad(cmd, format!("`translateLines`: `{k}` is not a language code")))?;
                if !v.as_array().is_some_and(|a| a.iter().all(Value::is_string)) {
                    return Err(bad(cmd, format!("`translateLines.{k}` must be a list of texts")));
                }
            }
        }
        Some(_) => return Err(bad(cmd, "`translateLines` must be an object: language -> list of translated lines")),
    }
    for k in ["translateEngine", "translateUrl", "translateModel"] {
        if p.get(k).is_some_and(|v| !v.is_null() && !v.is_string()) {
            return Err(bad(cmd, format!("`{k}` must be a text")));
        }
    }
    Ok(out)
}

/// Auto Edit's translate step: each of `langs` as a new caption track from the captions the
/// edit just made (the first caption track). A language with no engine to translate it (none set
/// in Settings, no `translateEngine`, no `translateLines` for it), or whose server fails, is
/// listed in `skipped` and the others still happen.
pub(crate) fn auto_step(s: &mut Session, p: &Value, langs: &[String], steps: &mut Vec<Value>, skipped: &mut Vec<String>) {
    if langs.is_empty() {
        return;
    }
    let source = s.active_sequence().and_then(|q| q.caption_tracks.first()).filter(|t| !t.captions.is_empty()).map(|t| t.id);
    let Some(source) = source else {
        skipped.push("translate: there are no captions to translate".into());
        return;
    };
    let lines: BTreeMap<String, Value> = p
        .get("translateLines")
        .and_then(Value::as_object)
        .map(|m| m.iter().filter_map(|(k, v)| lang(k).map(|l| (l.code, v.clone()))).collect())
        .unwrap_or_default();
    let engine = str_p(p, "translateEngine").map(str::trim).filter(|e| !e.is_empty()).map(str::to_string);
    let configured = !matches!(s.prefs.media_analysis.translation_engine.as_str(), "off" | "");
    for code in langs {
        let mut q = json!({"track": source.0, "language": code, "wrap": true, "maxChars": 32});
        if let Some(l) = lines.get(code) {
            q["engine"] = json!("agent");
            q["lines"] = l.clone();
        } else if let Some(e) = &engine {
            q["engine"] = json!(e);
        } else if !configured {
            skipped.push(format!(
                "translate {code}: no translation engine (set one in Settings ▸ Media Analysis ▸ Caption translation, or pass `translateEngine` or `translateLines`)"
            ));
            continue;
        }
        for (from, to) in [("translateUrl", "url"), ("translateModel", "model")] {
            if let Some(v) = str_p(p, from).filter(|v| !v.trim().is_empty()) {
                q[to] = json!(v);
            }
        }
        match s.execute("captions.translate", q) {
            Ok(r) => steps.push(json!({"step": "translate", "language": code, "track": r["track"], "engine": r["engine"], "captions": r["captions"]})),
            Err(e) => skipped.push(format!("translate {code}: {e}")),
        }
    }
}
