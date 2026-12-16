//! Text-based editing: the sequence transcript and the edits made through it.
//!
//! Clip transcripts (`filmcraft_project::Transcript`) hold words in **media time**. The sequence
//! transcript ([`sequence_words`]) maps them through the audio track items that play them:
//!
//! - audio tracks are read top first (A1, A2…); a word is taken from the first track whose
//!   transcribed clip covers the word's midpoint, so a dialogue clip duplicated on two tracks (or a
//!   stereo pair split over two mono tracks) reads once;
//! - a word belongs to a clip when its midpoint, mapped through the clip's speed, falls inside the
//!   clip; its timeline bounds are clamped to the clip, so a word cut by an edit is shown cut;
//! - disabled clips, reversed clips and frame holds contribute no words (they don't play speech).
//!
//! Text edits turn word ranges into timeline ranges ([`word_range`]) snapped outward to frames, then
//! reuse the ordinary [`crate::extract`] / [`crate::lift`] edits. Pause and filler-word removal
//! ([`find_pauses`], [`find_fillers`]) produce many ranges that [`ripple_delete_ranges`] removes in
//! one pass, right to left. Captions come from [`caption_blocks`].

use std::collections::BTreeMap;
use std::sync::Arc;

use filmcraft_project::transcript::{display_width, needs_space};
use filmcraft_project::{Caption, ClipId, ItemId, Sequence, TrackId, Transcript};
use filmcraft_time::{FrameRate, TICKS_PER_SECOND, Tick, TimeRange};

use crate::EditCtx;

/// A word of the sequence transcript.
#[derive(Clone, Debug, PartialEq)]
pub struct SeqWord {
    pub text: String,
    /// Sequence time.
    pub start: Tick,
    pub end: Tick,
    /// The track item it is heard through and that item's media.
    pub clip: ClipId,
    pub item: ItemId,
    /// Index of the word in the media item's transcript.
    pub index: usize,
    /// Audio track index (0 = A1).
    pub track: usize,
    pub speaker: Option<String>,
    pub confidence: f32,
}

impl SeqWord {
    pub fn normalized(&self) -> String {
        filmcraft_project::transcript::normalize_word(&self.text)
    }
    pub fn range(&self) -> TimeRange {
        TimeRange::from_bounds(self.start, self.end.max(self.start))
    }
}

/// Transcripts by media item (as in `Project::transcripts`).
pub type Transcripts = BTreeMap<ItemId, Arc<Transcript>>;

fn ticks(t: f64) -> Tick {
    Tick(t.round() as i64)
}

/// The sequence transcript: words of every transcribed clip on the audio tracks, in sequence
/// time order (see the module docs for the rules).
pub fn sequence_words(seq: &Sequence, transcripts: &Transcripts) -> Vec<SeqWord> {
    let mut out: Vec<SeqWord> = Vec::new();
    // timeline ranges already served by a higher track's transcribed clips
    let mut claimed: Vec<TimeRange> = Vec::new();
    for (ti, track) in seq.audio_tracks.iter().enumerate() {
        let mut mine = Vec::new();
        for it in &track.items {
            if !it.enabled || it.reverse || it.frame_hold.is_some() || it.speed <= 0.0 {
                continue;
            }
            let Some(tr) = transcripts.get(&it.item) else { continue };
            mine.push(it.range());
            let speed = it.speed;
            let media_end = it.source_in + ticks(it.duration.0 as f64 * speed);
            let to_tl = |m: Tick| it.start + ticks((m - it.source_in).0 as f64 / speed);
            for wi in tr.words_in(TimeRange::from_bounds(it.source_in, media_end.max(it.source_in))) {
                let w = &tr.words[wi];
                let (a, b) = (to_tl(w.start), to_tl(w.end.max(w.start)));
                let mid = Tick(a.0 + (b.0 - a.0) / 2);
                if mid < it.start || mid >= it.end() || claimed.iter().any(|r| r.contains(mid)) {
                    continue;
                }
                out.push(SeqWord {
                    text: w.text.clone(),
                    start: a.max(it.start),
                    end: b.min(it.end()).max(a.max(it.start)),
                    clip: it.id,
                    item: it.item,
                    index: wi,
                    track: ti,
                    speaker: tr.speaker_name(w),
                    confidence: w.confidence,
                });
            }
        }
        claimed.extend(mine);
    }
    out.sort_by_key(|w| (w.start, w.track));
    out
}

/// Index of the word being spoken at `t` (the last word starting at or before `t` whose end is
/// after `t`).
pub fn word_at(words: &[SeqWord], t: Tick) -> Option<usize> {
    let i = words.partition_point(|w| w.start <= t).checked_sub(1)?;
    (t < words[i].end).then_some(i)
}

/// Paragraphs (Text panel segments): runs of words split where the speaker changes or at a pause
/// of at least `gap`.
pub fn paragraphs(words: &[SeqWord], gap: Tick) -> Vec<std::ops::Range<usize>> {
    let mut out = Vec::new();
    let mut a = 0;
    for i in 1..=words.len() {
        if i == words.len() || words[i].speaker != words[i - 1].speaker || words[i].start - words[i - 1].end >= gap {
            if a < i {
                out.push(a..i);
            }
            a = i;
        }
    }
    out
}

/// Matches of `query` (one or more words, case and punctuation ignored; the last query word may be
/// a prefix) as word index ranges.
pub fn search(words: &[SeqWord], query: &str) -> Vec<std::ops::Range<usize>> {
    let q: Vec<String> = query.split_whitespace().map(filmcraft_project::transcript::normalize_word).filter(|s| !s.is_empty()).collect();
    if q.is_empty() {
        return Vec::new();
    }
    let norm: Vec<String> = words.iter().map(SeqWord::normalized).collect();
    let mut out = Vec::new();
    for i in 0..norm.len().saturating_sub(q.len() - 1) {
        let ok = q.iter().enumerate().all(|(k, qw)| if k + 1 == q.len() { norm[i + k].starts_with(qw.as_str()) } else { norm[i + k] == *qw });
        if ok {
            out.push(i..i + q.len());
        }
    }
    out
}

/// Timeline range of words `a..=b`, snapped outward to frames.
pub fn word_range(words: &[SeqWord], a: usize, b: usize, rate: FrameRate) -> Option<TimeRange> {
    let (a, b) = (a.min(b), a.max(b));
    let (s, e) = (words.get(a)?.start, words.get(b)?.end);
    let s = rate.snap(s);
    let mut e2 = rate.snap(e);
    if e2 < e || e2 <= s {
        e2 += rate.frame_duration();
    }
    Some(TimeRange::from_bounds(s, e2))
}

/// Media range of words `a..=b` of a clip transcript, snapped outward to the media's frames (for
/// Source-monitor In/Out from a text selection).
pub fn media_word_range(t: &Transcript, a: usize, b: usize, rate: FrameRate) -> Option<TimeRange> {
    let (a, b) = (a.min(b), a.max(b));
    let (s, e) = (t.words.get(a)?.start, t.words.get(b)?.end);
    let s = rate.snap(s);
    let mut e2 = rate.snap(e);
    if e2 < e || e2 <= s {
        e2 += rate.frame_duration();
    }
    Some(TimeRange::from_bounds(s, e2))
}

/// Pauses between consecutive words of at least `min`, as the ranges to remove: each keeps `keep`
/// of silence next to both words and is snapped inward to frames (pauses shorter than one frame
/// after that are skipped).
pub fn find_pauses(words: &[SeqWord], min: Tick, keep: Tick, rate: FrameRate) -> Vec<TimeRange> {
    let mut out = Vec::new();
    for p in words.windows(2) {
        let (a, b) = (p[0].end, p[1].start);
        if b - a < min || b <= a {
            continue;
        }
        let s = a + keep;
        let e = b - keep;
        let mut s2 = rate.snap(s);
        if s2 < s {
            s2 += rate.frame_duration();
        }
        let e2 = rate.snap(e);
        if e2 > s2 {
            out.push(TimeRange::from_bounds(s2, e2));
        }
    }
    out
}

/// The default filler words and phrases (configurable in preferences and per command).
/// English and Japanese hesitations. Only sounds that are never a word of their own are listed:
/// あの (that), まあ (well) and なんか (something) are left out, they are fillers only sometimes.
pub const DEFAULT_FILLERS: &[&str] = &[
    "um",
    "uh",
    "umm",
    "uhm",
    "erm",
    "er",
    "ah",
    "hmm",
    "mm",
    "mhm",
    "えー",
    "えーと",
    "えっと",
    "えーっと",
    "あー",
    "あのー",
    "うーん",
    "んー",
    "うー",
    "えーっ",
];

/// A word or filler as compared: [`normalize_word`](filmcraft_project::transcript::normalize_word),
/// with the wave dash read as the long-vowel mark and a run of long-vowel marks as one
/// (えーーと, え〜と and えーと are the same filler).
fn filler_form(s: &str) -> String {
    let mut out = String::new();
    for c in s.chars().map(|c| if matches!(c, '〜' | '～') { 'ー' } else { c }) {
        if !(c == 'ー' && out.ends_with('ー')) {
            out.push(c);
        }
    }
    filmcraft_project::transcript::normalize_word(&out)
}

/// Filler words: word index ranges matching one of `fillers` (each a word or a phrase such as
/// "you know"; case and punctuation ignored). A filler without spaces also matches a run of
/// words that spell it (the recogniser splits Japanese into pieces: え / ー / と is えーと).
pub fn find_fillers(words: &[SeqWord], fillers: &[String]) -> Vec<std::ops::Range<usize>> {
    let norm: Vec<String> = words.iter().map(|w| filler_form(&w.text)).collect();
    let mut phrases: Vec<Vec<String>> =
        fillers.iter().map(|f| f.split_whitespace().map(filler_form).filter(|s| !s.is_empty()).collect::<Vec<_>>()).filter(|p| !p.is_empty()).collect();
    // longest phrases first, so "you know" wins over a lone "you" (and えーと over えー)
    phrases.sort_by_key(|p| std::cmp::Reverse((p.len(), p.iter().map(|w| w.chars().count()).sum::<usize>())));
    // how many words from `i` spell `f` together (at least one, none of them empty)
    let spelled = |i: usize, f: &str| -> Option<usize> {
        let mut acc = String::new();
        for (k, w) in norm.get(i..)?.iter().enumerate().take(8) {
            if w.is_empty() {
                return None;
            }
            acc.push_str(w);
            if acc == f {
                return Some(k + 1);
            }
            if !f.starts_with(acc.as_str()) {
                return None;
            }
        }
        None
    };
    let mut out = Vec::new();
    let mut i = 0;
    while i < norm.len() {
        let hit = phrases.iter().find_map(|p| match p.as_slice() {
            [one] => spelled(i, one),
            _ => (i + p.len() <= norm.len() && p.iter().enumerate().all(|(k, w)| norm.get(i + k) == Some(w))).then_some(p.len()),
        });
        match hit {
            Some(n) => {
                out.push(i..i + n);
                i += n;
            }
            None => i += 1,
        }
    }
    out
}

/// Timeline ranges removing the filler words `hits`: each word range snapped to the nearest frames
/// (never into the neighbouring words' frames).
pub fn filler_ranges(words: &[SeqWord], hits: &[std::ops::Range<usize>], rate: FrameRate) -> Vec<TimeRange> {
    let mut out = Vec::new();
    for h in hits {
        let (a, b) = (h.start, h.end - 1);
        let mut s = rate.snap_nearest(words[a].start);
        let mut e = rate.snap_nearest(words[b].end);
        if a > 0 && s < words[a - 1].end {
            s = rate.snap(words[a - 1].end) + rate.frame_duration();
        }
        if let Some(n) = words.get(b + 1)
            && e > n.start
        {
            e = rate.snap(n.start);
        }
        if e > s {
            out.push(TimeRange::from_bounds(s, e));
        }
    }
    out
}

/// Options for [`find_repeats`].
#[derive(Clone, Debug, PartialEq)]
pub struct RepeatOptions {
    /// Shortest repeated phrase, in words.
    pub min_words: usize,
    /// Longest repeated phrase looked for, in words.
    pub max_words: usize,
    /// Takes are only compared within a run of words without a pause this long (nor a speaker
    /// change).
    pub max_gap: Tick,
    /// Filler words (see [`find_fillers`]): skipped when comparing takes, so "we went, um, we
    /// went" is a repeat, and never a repeat on their own.
    pub fillers: Vec<String>,
}

impl Default for RepeatOptions {
    fn default() -> Self {
        Self { min_words: 1, max_words: 8, max_gap: Tick(2 * TICKS_PER_SECOND), fillers: DEFAULT_FILLERS.iter().map(|f| f.to_string()).collect() }
    }
}

/// A repeated take found by [`find_repeat_takes`]: the abandoned take(s) and the take kept.
#[derive(Clone, Debug, PartialEq)]
pub struct RepeatTake {
    /// Word index range to remove: the false start(s) and anything said between them and the
    /// restart.
    pub removed: std::ops::Range<usize>,
    /// Word index range of the restart that matched (the take kept).
    pub kept: std::ops::Range<usize>,
}

/// Retakes: word index ranges of abandoned takes ("so the the plan", "we went to the — we went to
/// the store", 今日は、今日はですね), keeping the last take. See [`find_repeat_takes`].
pub fn find_repeats(words: &[SeqWord], opts: &RepeatOptions) -> Vec<std::ops::Range<usize>> {
    find_repeat_takes(words, opts).into_iter().map(|t| t.removed).collect()
}

fn is_kana(c: char) -> bool {
    matches!(c, '\u{3041}'..='\u{309f}' | '\u{30a0}'..='\u{30ff}')
}

/// How many abandoned words may come between an `n`-word phrase and its restart.
fn repeat_slack(n: usize) -> usize {
    // A one- or two-word repeat must be immediate ("the the"); longer phrases may be followed by
    // an abandoned word or two before the restart ("I was going to Tu- I was going to say").
    n.saturating_sub(2) / 2
}

/// Retakes with the take kept for each. Within each run of words of one speaker without a pause of
/// `max_gap` (filler words and punctuation-only words skipped), a phrase of `min_words..=max_words`
/// words that is said again right after it (one or two words: immediately; longer phrases may have
/// a few abandoned words before the restart) is an abandoned take: it and the words up to the
/// restart are removed. The longest phrase wins; takes are found left to right and a chain of
/// takes (three tries) removes all but the last. Words are compared normalised (case and
/// punctuation ignored) and by spelling, so a phrase split into different words by the recogniser
/// still matches (今日は = 今日 / は). A single word must have two characters or more (Japanese
/// particles such as の don't count) unless it is a one-letter Latin word ("I I think").
pub fn find_repeat_takes(words: &[SeqWord], opts: &RepeatOptions) -> Vec<RepeatTake> {
    let min_words = opts.min_words.clamp(1, 64);
    let max_words = opts.max_words.clamp(min_words, 64);
    let fillers: Vec<String> = opts.fillers.iter().map(|f| filler_form(f)).filter(|f| !f.is_empty()).collect();
    let mut out: Vec<RepeatTake> = Vec::new();
    for para in paragraphs(words, opts.max_gap.max(Tick(1))) {
        // the words compared: (word index, normalised form)
        let toks: Vec<(usize, String)> = para
            .filter_map(|i| {
                let w = words.get(i)?;
                let n = w.normalized();
                (!n.is_empty() && !fillers.contains(&filler_form(&w.text))).then_some((i, n))
            })
            .collect();
        // how many tokens from `j` spell `target` (case-folded words concatenated). With
        // `over`, the last token may run on past the target: an abandoned fragment of a
        // Japanese phrase ("今日は") that is the start of the restart ("今日は京都に").
        let spelled = |j: usize, target: &str, over: bool| -> Option<usize> {
            let mut acc = String::new();
            for (k, (_, t)) in toks.get(j..)?.iter().enumerate().take(max_words.saturating_mul(4)) {
                acc.push_str(t);
                if acc == target {
                    return Some(k + 1);
                }
                if over && acc.len() > target.len() && acc.starts_with(target) {
                    return Some(k + 1);
                }
                if !target.starts_with(acc.as_str()) {
                    return None;
                }
            }
            None
        };
        let mut i = 0;
        while i < toks.len() {
            let mut hit = None;
            for n in (min_words..=max_words).rev() {
                let Some(take) = toks.get(i..i.saturating_add(n)) else { continue };
                let target: String = take.iter().map(|(_, t)| t.as_str()).collect();
                let chars = target.chars().count();
                if chars < 2 && !(n == 1 && target.chars().all(|c| c.is_ascii_alphabetic())) {
                    continue;
                }
                // a kana pair said twice is usually one reduplicated word split by the
                // recogniser (いろ / いろ, どん / どん), not a restart
                if n == 1 && chars <= 2 && target.chars().all(is_kana) {
                    continue;
                }
                let first = i + n;
                // Japanese has no spaces, so a fragment may be a prefix of the next word
                let over = chars >= 2 && !target.is_ascii();
                if let Some((j, m)) = (first..=first + repeat_slack(n)).find_map(|j| spelled(j, &target, over).map(|m| (j, m))) {
                    hit = Some((j, m));
                    break;
                }
            }
            let Some((j, m)) = hit else {
                i += 1;
                continue;
            };
            let (Some((a, _)), Some((b, _)), Some((last, _))) = (toks.get(i), toks.get(j), toks.get(j + m - 1)) else { break };
            let take = RepeatTake { removed: *a..*b, kept: *b..*last + 1 };
            match out.last_mut() {
                // a chain: the previous restart was abandoned too
                Some(prev) if prev.removed.end == take.removed.start => {
                    prev.removed.end = take.removed.end;
                    prev.kept = take.kept;
                }
                _ => out.push(take),
            }
            // the restart may itself be abandoned (three takes)
            i = j;
        }
    }
    out
}

/// Sort and merge ranges (overlapping or touching).
pub fn merge_ranges(mut r: Vec<TimeRange>) -> Vec<TimeRange> {
    r.sort_by_key(|x| x.start);
    let mut out: Vec<TimeRange> = Vec::new();
    for x in r {
        match out.last_mut() {
            Some(l) if x.start <= l.end() => *l = TimeRange::from_bounds(l.start, l.end().max(x.end())),
            _ => out.push(x),
        }
    }
    out
}

/// Ripple-delete every range on every unlocked track (and sync-locked caption tracks), right to
/// left so earlier ranges keep their positions. Returns the total time removed.
pub fn ripple_delete_ranges(seq: &mut Sequence, ranges: Vec<TimeRange>, ctx: &mut EditCtx) -> Tick {
    let tracks: Vec<TrackId> = seq.all_tracks().filter(|t| !t.locked).map(|t| t.id).collect();
    let mut total = Tick::ZERO;
    for r in merge_ranges(ranges).into_iter().rev() {
        if r.duration <= Tick::ZERO {
            continue;
        }
        crate::extract(seq, &tracks, r, ctx);
        total += r.duration;
    }
    total
}

/// Rules for Create Captions from a transcript (Premiere's dialog defaults).
#[derive(Clone, Debug, PartialEq)]
pub struct CaptionRules {
    /// Maximum characters per line.
    pub max_chars: usize,
    /// Lines per caption (1 = single, 2 = double).
    pub lines: usize,
    /// Minimum caption duration; a short caption is extended into the silence after it, never
    /// over the next one.
    pub min_duration: Tick,
    /// Longest caption.
    pub max_duration: Tick,
    /// Frames left empty between consecutive captions.
    pub gap_frames: i64,
    /// A pause at least this long starts a new caption.
    pub break_pause: Tick,
}

impl Default for CaptionRules {
    fn default() -> Self {
        Self {
            max_chars: 42,
            lines: 2,
            min_duration: Tick(TICKS_PER_SECOND),
            max_duration: Tick(7 * TICKS_PER_SECOND),
            gap_frames: 0,
            break_pause: Tick(TICKS_PER_SECOND),
        }
    }
}

/// A caption block made from words.
#[derive(Clone, Debug, PartialEq)]
pub struct CaptionBlock {
    pub start: Tick,
    pub end: Tick,
    /// Lines joined by `\n`.
    pub text: String,
    pub speaker: Option<String>,
    /// The word index range it shows.
    pub words: std::ops::Range<usize>,
}

fn is_hiragana(c: char) -> bool {
    matches!(c as u32, 0x3041..=0x309F)
}
fn is_katakana(c: char) -> bool {
    matches!(c as u32, 0x30A0..=0x30FF | 0xFF66..=0xFF9F)
}
fn is_kanji(c: char) -> bool {
    matches!(c as u32, 0x3400..=0x4DBF | 0x4E00..=0x9FFF | 0xF900..=0xFAFF | 0x20000..=0x323AF) || matches!(c, '々' | '〆' | 'ヶ')
}

/// Whether a caption line may break between two adjacent words of a transcript.
///
/// Where the script has spaces, at every space. In Japanese, the recogniser's words are smaller
/// than words (東 / 京 / の / 天 / 気 / に / つ / いて), so the usual line-breaking conventions are
/// applied to keep a phrase together, without a dictionary:
///
/// - after punctuation (。、！？) a line may always break;
/// - a word starting with hiragana stays with the word before it (particles, verb endings:
///   天気 + に + ついて), and so do the long-vowel mark and closing punctuation;
/// - kanji stays with kanji and katakana with katakana (compounds: 東 + 京, スカイ + ツリー);
/// - nothing breaks right after an honorific prefix (お + 話), which itself starts a phrase.
pub fn may_break_between(prev: &str, next: &str) -> bool {
    let (Some(a), Some(b)) = (prev.chars().next_back(), next.chars().next()) else { return true };
    if needs_space(prev, next) || matches!(a, '。' | '、' | '！' | '？' | '!' | '?' | '.' | ',' | '」' | '）' | '・') {
        return true;
    }
    if matches!(prev, "お" | "ご") {
        return false;
    }
    // (the prefix itself starts a phrase: it does not hang on to the word before it)
    if matches!(next, "お" | "ご") {
        return true;
    }
    if is_hiragana(b) || matches!(b, 'ー' | '」' | '）' | '。' | '、' | '！' | '？') {
        return false;
    }
    // letters or digits written up against the katakana / kanji after them are one compound
    // (MP4ファイル, 4K動画, Windowsパソコン); half- or full-width, not kana (also "alphanumeric")
    let latin = |c: char| c.is_ascii_alphanumeric() || matches!(c, '０'..='９' | 'Ａ'..='Ｚ' | 'ａ'..='ｚ');
    if latin(a) && (is_katakana(b) || is_kanji(b)) {
        return false;
    }
    !((is_kanji(a) && is_kanji(b)) || (is_katakana(a) && is_katakana(b)))
}

/// Japanese particles a phrase ends with (は, を, から, について…).
const PARTICLES: &[&str] = &[
    "は",
    "が",
    "を",
    "に",
    "で",
    "と",
    "も",
    "へ",
    "や",
    "の",
    "から",
    "まで",
    "より",
    "には",
    "では",
    "とは",
    "にも",
    "でも",
    "について",
    "ので",
    "のに",
    "けど",
    "けれど",
    "なら",
    "ながら",
    "として",
    "によって",
];
/// Words that continue the word before them even after a particle-like ending (で + す is です,
/// に + ついて is について, と + いう is という…).
const CONTINUATIONS: &[&str] =
    &["ついて", "は", "も", "の", "ので", "のに", "いう", "よる", "よって", "より", "して", "おいて", "とって", "かけて", "ら", "り", "き", "しか"];

/// Whether a phrase that has to be broken (it is wider than a line) is best broken between
/// `prev` and `next`: after a particle (わたしは / きのう, ものを / たべました), unless the next word
/// continues it. Used only inside a unit [`may_break_between`] keeps together.
pub fn soft_break_between(prev: &str, next: &str) -> bool {
    let Some(b) = next.chars().next() else { return false };
    // small kana, the long-vowel mark and ん never start a word
    if matches!(b, 'ょ' | 'ゃ' | 'ゅ' | 'っ' | 'ぁ' | 'ぃ' | 'ぅ' | 'ぇ' | 'ぉ' | 'ー' | 'ん') {
        return false;
    }
    // a particle that is a word of its own may also be the first piece of a longer word the
    // recogniser split (で + す, で + した, と + て…): not before what would end such a word
    if prev.chars().count() == 1 && matches!(b, 'す' | 'し' | 'ま' | 'た' | 'て' | 'ね' | 'よ' | 'わ' | 'さ' | 'か' | 'ぞ' | 'ぜ') {
        return false;
    }
    if CONTINUATIONS.contains(&next) || PARTICLES.contains(&next) {
        return false;
    }
    // a particle of its own, or one ending a longer hiragana word (ものを, わたしは); not a single
    // character that is part of a noun written in kana (もの ends in の but is not one)
    PARTICLES.contains(&prev) || (prev.chars().count() >= 3 && PARTICLES.iter().any(|p| p.chars().count() == 1 && prev.ends_with(p)) && !prev.ends_with("もの"))
}

/// The units captions are laid out in, as word index ranges: runs of words no line may break
/// inside ([`may_break_between`]). A speaker change, a pause that starts a new caption and a unit
/// wider than a line end a unit anyway; a unit that is too wide is broken after its last
/// particle when it has one ([`soft_break_between`]), else at the line width.
fn caption_units(words: &[SeqWord], rules: &CaptionRules, max_chars: usize) -> Vec<std::ops::Range<usize>> {
    let mut units: Vec<std::ops::Range<usize>> = Vec::new();
    let mut width = 0usize;
    // the last word of the current unit a soft break may come before
    let mut soft: Option<usize> = None;
    let width_of = |r: std::ops::Range<usize>| words.get(r).unwrap_or_default().iter().map(|w| display_width(&w.text)).sum::<usize>();
    for (i, w) in words.iter().enumerate() {
        let len = display_width(&w.text);
        let together =
            i > 0 && words.get(i - 1).is_some_and(|p| !may_break_between(&p.text, &w.text) && p.speaker == w.speaker && w.start - p.end < rules.break_pause);
        match units.last_mut() {
            Some(u) if together && width + len <= max_chars => {
                if words.get(i - 1).is_some_and(|p| soft_break_between(&p.text, &w.text)) {
                    soft = Some(i);
                }
                u.end = i + 1;
                width += len;
            }
            Some(u) if together && soft.is_some_and(|k| k > u.start && width_of(k..i + 1) <= max_chars) => {
                // too wide: the part after the last particle goes on with this word
                let k = soft.unwrap_or(i);
                u.end = k;
                units.push(k..i + 1);
                width = width_of(k..i + 1);
                soft = words.get(i - 1).is_some_and(|p| soft_break_between(&p.text, &w.text)).then_some(i).filter(|s| *s > k);
            }
            _ => {
                units.push(i..i + 1);
                width = len;
                soft = None;
            }
        }
    }
    units
}

/// The text of a unit: its words joined as [`Transcript::text`] joins them.
fn unit_text(words: &[SeqWord], u: &std::ops::Range<usize>) -> String {
    let mut out = String::new();
    for w in words.get(u.clone()).unwrap_or_default() {
        if needs_space(&out, &w.text) {
            out.push(' ');
        }
        out.push_str(&w.text);
    }
    out
}

/// Lay words out as caption blocks: words fill lines of at most `max_chars` columns (a longer
/// single word gets a line of its own; Japanese and Chinese characters are two columns wide, are
/// joined without spaces, and break only between phrases, see [`may_break_between`]) and blocks
/// of `lines` lines; a new block starts at a speaker change,
/// at a pause of `break_pause`, after `max_duration`, or after sentence-ending punctuation once the
/// block is past half full. Times are snapped to frames, blocks never overlap and keep
/// `gap_frames` between them.
pub fn caption_blocks(words: &[SeqWord], rules: &CaptionRules, rate: FrameRate) -> Vec<CaptionBlock> {
    let max_chars = rules.max_chars.max(1);
    let max_lines = rules.lines.max(1);
    let cap_chars = max_chars * max_lines;
    // what is laid out: phrases (Japanese words that belong together), one word each elsewhere
    let units = caption_units(words, rules, max_chars);
    let texts: Vec<String> = units.iter().map(|u| unit_text(words, u)).collect();
    let mut unit_groups: Vec<std::ops::Range<usize>> = Vec::new();
    let mut a = 0;
    let mut lines: Vec<usize> = vec![0];
    for (i, (u, text)) in units.iter().zip(&texts).enumerate() {
        let (Some(w), Some(last)) = (words.get(u.start), words.get(u.end.saturating_sub(1))) else { continue };
        let len = display_width(text);
        if i > a {
            let (Some(prev), Some(first)) = (units.get(i - 1).and_then(|p| words.get(p.end.saturating_sub(1))), units.get(a).and_then(|f| words.get(f.start)))
            else {
                continue;
            };
            // the space before the unit, where the script has one
            let sp = usize::from(needs_space(&prev.text, text));
            let cur = *lines.last().unwrap_or(&0);
            let fits_line = cur + sp + len <= max_chars;
            let fits = fits_line || lines.len() < max_lines;
            let used: usize = lines.iter().sum::<usize>() + lines.len() - 1;
            let sentence_end = prev.text.ends_with(['.', '?', '!', '。', '？', '！']) && used * 2 >= cap_chars;
            let brk =
                !fits || w.speaker != prev.speaker || w.start - prev.end >= rules.break_pause || last.end - first.start > rules.max_duration || sentence_end;
            if brk {
                unit_groups.push(a..i);
                a = i;
                lines = vec![len];
                continue;
            }
            if fits_line {
                if let Some(l) = lines.last_mut() {
                    *l += sp + len;
                }
            } else {
                lines.push(len);
            }
        } else {
            lines = vec![len];
        }
    }
    if a < units.len() {
        unit_groups.push(a..units.len());
    }
    // text, frame-snapped times
    let fd = rate.frame_duration();
    let gap = Tick(fd.0 * rules.gap_frames.max(0));
    let mut out: Vec<CaptionBlock> = Vec::new();
    for ug in unit_groups {
        let (Some(first), Some(last)) = (units.get(ug.start), units.get(ug.end.saturating_sub(1))) else { continue };
        let g = first.start..last.end;
        if g.is_empty() || g.end > words.len() {
            continue;
        }
        let mut text_lines: Vec<String> = vec![String::new()];
        for t in texts.get(ug.clone()).unwrap_or_default() {
            let Some(l) = text_lines.last_mut() else { break };
            let sp = needs_space(l, t);
            if l.is_empty() {
                l.push_str(t);
            } else if display_width(l) + usize::from(sp) + display_width(t) <= max_chars {
                if sp {
                    l.push(' ');
                }
                l.push_str(t);
            } else {
                text_lines.push(t.clone());
            }
        }
        let start = rate.snap(words[g.start].start);
        let mut end = rate.snap(words[g.end - 1].end);
        if end < words[g.end - 1].end {
            end += fd;
        }
        out.push(CaptionBlock { start, end: end.max(start + fd), text: text_lines.join("\n"), speaker: words[g.start].speaker.clone(), words: g });
    }
    // no overlaps, minimum duration (into the silence after a block, never over the next one)
    for i in 0..out.len() {
        if i > 0 {
            let min_start = out[i - 1].end + gap;
            if out[i].start < min_start {
                out[i].start = min_start;
                out[i].end = out[i].end.max(min_start + fd);
            }
        }
        let next = out.get(i + 1).map(|n| n.start);
        let b = &mut out[i];
        if b.end - b.start < rules.min_duration {
            let want = b.start + rules.min_duration;
            let mut e = rate.snap(want);
            if e < want {
                e += fd;
            }
            b.end = e;
        }
        if let Some(n) = next {
            b.end = b.end.min(n - gap).max(b.start + fd);
        }
    }
    out
}

/// Caption blocks as captions (ids from `ctx`), each with the timings of its words (from `words`,
/// the words the blocks were made from) for karaoke captions.
pub fn blocks_to_captions(blocks: &[CaptionBlock], words: &[SeqWord], ctx: &mut EditCtx) -> Vec<Caption> {
    blocks
        .iter()
        .map(|b| Caption {
            id: ClipId(ctx.alloc()),
            start: b.start,
            duration: b.end - b.start,
            text: b.text.clone(),
            speaker: b.speaker.clone(),
            cue_id: None,
            settings: String::new(),
            words: words
                .get(b.words.clone())
                .unwrap_or_default()
                .iter()
                .filter(|w| !w.text.trim().is_empty())
                .take(filmcraft_project::MAX_CAPTION_WORDS)
                .map(|w| filmcraft_project::CaptionWord { at: (w.start - b.start).max(Tick::ZERO), text: w.text.trim().to_string() })
                .collect(),
            emphasis: false,
        })
        .collect()
}

#[cfg(test)]
mod tests;
