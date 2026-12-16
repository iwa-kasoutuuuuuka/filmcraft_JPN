//! Deterministic tests of the transcript → sequence mapping and the text-based edits, on the
//! hand-made interview transcript (`tests/fixtures/interview.transcript.json`, 10 s, two speakers,
//! a 2 s pause after "show.", fillers "Um," and "uh", phrase "you know.").

use super::*;
use filmcraft_project::{Label, Project, SequenceSettings, TrackItem};
use filmcraft_time::FrameRate;

const R: FrameRate = FrameRate { num: 25, den: 1 };
const MEDIA: ItemId = ItemId(1);

fn s(x: f64) -> Tick {
    Tick((x * TICKS_PER_SECOND as f64).round() as i64)
}

fn fixture() -> Transcript {
    let mut t: Transcript = serde_json::from_str(include_str!("../../tests/fixtures/interview.transcript.json")).unwrap();
    t.normalize();
    t.check().unwrap();
    t
}

fn transcripts() -> Transcripts {
    let mut m = Transcripts::new();
    m.insert(MEDIA, Arc::new(fixture()));
    m
}

fn seq() -> Sequence {
    let mut p = Project::new("t");
    let id = p.new_sequence("s", SequenceSettings { frame_rate: R, ..Default::default() }, 1, 2, None);
    p.sequence(id).unwrap().clone()
}

fn clip(id: u64, start: f64, dur: f64, src_in: f64) -> TrackItem {
    TrackItem {
        id: ClipId(id),
        item: MEDIA,
        name: "interview".into(),
        label: Label::Iris,
        start: s(start),
        duration: s(dur),
        source_in: s(src_in),
        speed: 1.0,
        reverse: false,
        enabled: true,
        link: None,
        group: None,
        effects: vec![],
        markers: vec![],
        gain_db: 0.0,
        frame_hold: None,
        scale_to_frame: false,
        essential: None,
        multicam: None,
        time_interpolation: Default::default(),
        hold_filters: false,
        field_options: None,
        source_channels: Vec::new(),
        graphic: None,
    }
}

fn texts(w: &[SeqWord]) -> Vec<&str> {
    w.iter().map(|w| w.text.as_str()).collect()
}

fn media_dur(_: ItemId) -> Option<Tick> {
    Some(s(10.0))
}

fn whole() -> Sequence {
    let mut q = seq();
    q.audio_tracks[0].items.push(clip(100, 0.0, 10.0, 0.0));
    q
}

#[test]
fn words_map_through_the_clip() {
    let mut q = seq();
    // media 3.5 s – 6.5 s at timeline 2 s
    q.audio_tracks[0].items.push(clip(100, 2.0, 3.0, 3.5));
    let w = sequence_words(&q, &transcripts());
    assert_eq!(texts(&w), ["Um,", "today", "we", "talk", "about", "rivers."]);
    assert_eq!(w[0].start, s(2.2));
    assert_eq!(w[0].end, s(2.5));
    assert_eq!(w[5].end, s(4.4));
    assert!(w.iter().all(|x| x.clip == ClipId(100) && x.item == MEDIA && x.track == 0));
    assert_eq!(w[0].index, 4);
    assert_eq!(w[0].speaker.as_deref(), Some("Speaker 1"));
}

#[test]
fn a_cut_word_is_kept_by_its_midpoint_and_clamped() {
    let mut q = seq();
    // cut inside "show." (1.20–1.70, midpoint 1.45): the clip starts at media 1.4
    q.audio_tracks[0].items.push(clip(100, 0.0, 1.0, 1.4));
    let w = sequence_words(&q, &transcripts());
    assert_eq!(texts(&w), ["show."]);
    assert_eq!(w[0].start, Tick::ZERO);
    assert_eq!(w[0].end, s(0.3));
}

#[test]
fn speed_scales_word_times() {
    let mut q = seq();
    let mut c = clip(100, 0.0, 5.0, 0.0);
    c.speed = 2.0;
    q.audio_tracks[0].items.push(c);
    let w = sequence_words(&q, &transcripts());
    assert_eq!(w.len(), 20);
    assert_eq!((w[3].start, w[3].end), (s(0.6), s(0.85)));
}

#[test]
fn duplicate_tracks_read_once_and_disabled_or_reversed_clips_are_silent() {
    let mut q = whole();
    q.audio_tracks[1].items.push(clip(101, 0.0, 10.0, 0.0));
    let w = sequence_words(&q, &transcripts());
    assert_eq!(w.len(), 20);
    assert!(w.iter().all(|x| x.track == 0));
    q.audio_tracks[0].items[0].enabled = false;
    let w = sequence_words(&q, &transcripts());
    assert_eq!(w.len(), 20);
    assert!(w.iter().all(|x| x.track == 1));
    q.audio_tracks[1].items[0].reverse = true;
    assert!(sequence_words(&q, &transcripts()).is_empty());
}

#[test]
fn two_clips_of_the_same_media_repeat_words_in_edit_order() {
    let mut q = seq();
    // "rivers." twice: media 5.3–5.9 at 0 s and again at 1 s
    q.audio_tracks[0].items.push(clip(100, 0.0, 1.0, 5.2));
    q.audio_tracks[0].items.push(clip(101, 1.0, 1.0, 5.2));
    let w = sequence_words(&q, &transcripts());
    assert_eq!(texts(&w), ["rivers.", "rivers."]);
    assert_eq!(w[1].start, s(1.1));
    assert_eq!(w[1].clip, ClipId(101));
}

#[test]
fn search_word_at_and_paragraphs() {
    let w = sequence_words(&whole(), &transcripts());
    assert_eq!(search(&w, "rivers"), vec![9..10, 17..18]);
    assert_eq!(search(&w, "YOU kn"), vec![18..20]);
    assert_eq!(search(&w, "talk about"), vec![7..9]);
    assert!(search(&w, "  ").is_empty());
    assert_eq!(word_at(&w, s(4.2)), Some(5));
    assert_eq!(word_at(&w, s(2.5)), None); // in the pause
    assert_eq!(word_at(&w, s(0.1)), None);
    // pause ≥ 1.5 s after "show.", speaker change before "Thanks"
    assert_eq!(paragraphs(&w, s(1.5)), vec![0..4, 4..10, 10..20]);
}

#[test]
fn word_ranges_snap_outward() {
    let w = sequence_words(&whole(), &transcripts());
    // "Welcome to the show." 0.50–1.70 → frames 12..43 (0.48–1.72)
    let r = word_range(&w, 3, 0, R).unwrap();
    assert_eq!((r.start, r.end()), (s(0.48), s(1.72)));
    let m = media_word_range(&fixture(), 4, 9, R).unwrap();
    assert_eq!((m.start, m.end()), (s(3.68), s(5.92)));
    assert!(word_range(&w, 0, 99, R).is_none());
}

#[test]
fn extract_text_closes_the_gap() {
    let mut q = whole();
    let w = sequence_words(&q, &transcripts());
    let r = word_range(&w, 0, 3, R).unwrap();
    let mut next = 1000;
    let mut ctx = EditCtx { next_id: &mut next, media_duration: &media_dur, media_start: &|_| Tick::ZERO, min_duration: R.frame_duration() };
    let tracks: Vec<TrackId> = q.all_tracks().map(|t| t.id).collect();
    crate::extract(&mut q, &tracks, r, &mut ctx);
    q.check().unwrap();
    let w2 = sequence_words(&q, &transcripts());
    assert_eq!(w2.len(), 16);
    assert_eq!(w2[0].text, "Um,");
    assert_eq!(w2[0].start, s(3.70) - r.duration);
}

#[test]
fn pauses_are_found_and_removed_in_one_pass() {
    let mut q = whole();
    let w = sequence_words(&q, &transcripts());
    // only the 2 s pause after "show." is ≥ 1 s; 0.1 s is kept on each side
    let p = find_pauses(&w, s(1.0), s(0.1), R);
    assert_eq!(p.len(), 1);
    assert_eq!((p[0].start, p[0].end()), (s(1.80), s(3.60)));
    // 0.4 s threshold also finds 5.90→6.40 and 7.60→8.00
    let p2 = find_pauses(&w, s(0.4), s(0.1), R);
    assert_eq!(p2.len(), 3);
    let mut next = 1000;
    let mut ctx = EditCtx { next_id: &mut next, media_duration: &media_dur, media_start: &|_| Tick::ZERO, min_duration: R.frame_duration() };
    let removed = ripple_delete_ranges(&mut q, p2.clone(), &mut ctx);
    q.check().unwrap();
    assert_eq!(removed, p2.iter().map(|r| r.duration).fold(Tick::ZERO, |a, b| a + b));
    let w2 = sequence_words(&q, &transcripts());
    assert_eq!(texts(&w2), texts(&w));
    // the long pause is now 0.2 s
    assert_eq!(w2[4].start - w2[3].end, s(0.2));
    assert_eq!(w2.last().unwrap().end, s(10.0) - removed);
    assert!(find_pauses(&w2, s(0.4), s(0.1), R).is_empty());
}

#[test]
fn fillers_are_found_with_phrases_and_removed() {
    let mut q = whole();
    let w = sequence_words(&q, &transcripts());
    let defaults: Vec<String> = DEFAULT_FILLERS.iter().map(|x| x.to_string()).collect();
    let hits = find_fillers(&w, &defaults);
    assert_eq!(hits, vec![4..5, 15..16]);
    let mut more = defaults.clone();
    more.push("You know".into());
    more.push("you".into());
    assert_eq!(find_fillers(&w, &more), vec![4..5, 15..16, 18..20]);
    let ranges = filler_ranges(&w, &hits, R);
    // "Um," 3.70–4.00 → nearest frames 3.68–4.00; "uh" 8.20–8.50 → 8.20–8.48
    assert_eq!(ranges.iter().map(|r| (r.start, r.end())).collect::<Vec<_>>(), vec![(s(3.68), s(4.00)), (s(8.20), s(8.48))]);
    let mut next = 1000;
    let mut ctx = EditCtx { next_id: &mut next, media_duration: &media_dur, media_start: &|_| Tick::ZERO, min_duration: R.frame_duration() };
    ripple_delete_ranges(&mut q, ranges, &mut ctx);
    q.check().unwrap();
    let w2 = sequence_words(&q, &transcripts());
    assert_eq!(w2.len(), 18);
    assert!(find_fillers(&w2, &defaults).is_empty());
    assert_eq!(q.audio_tracks[0].items.len(), 3);
}

/// Japanese hesitations are fillers too, also when the recogniser splits them (え / ー / と) or
/// writes them with a wave dash or a longer vowel; あの and words that only contain a filler
/// (ええ is "yes") are not touched.
#[test]
fn japanese_fillers_are_found() {
    let w = japanese(&["えーと", "今日", "は", "え", "ー", "と", "東京", "に", "あのー", "行き", "ます", "え〜〜", "あの", "人", "うーん、", "ええ"], 0.3);
    let defaults: Vec<String> = DEFAULT_FILLERS.iter().map(|x| x.to_string()).collect();
    assert_eq!(find_fillers(&w, &defaults), vec![0..1, 3..6, 8..9, 11..12, 14..15]);
    // a filler of the user's own, spelled over two words
    assert_eq!(find_fillers(&japanese(&["まあ", "その", "まあ"], 0.3), &["まあ".to_string()]), vec![0..1, 2..3]);
    assert_eq!(find_fillers(&japanese(&["ま", "あ"], 0.3), &["まあ".to_string()]), vec![0..2]);
    // English is unchanged
    assert_eq!(find_fillers(&japanese(&["Um,", "so", "uh"], 0.3), &defaults), vec![0..1, 2..3]);
}

#[test]
fn merge_ranges_joins_overlaps() {
    let r = |a: f64, b: f64| TimeRange::from_bounds(s(a), s(b));
    let m = merge_ranges(vec![r(5.0, 6.0), r(1.0, 2.0), r(1.5, 3.0), r(3.0, 4.0)]);
    assert_eq!(m, vec![r(1.0, 4.0), r(5.0, 6.0)]);
}

fn check_blocks(b: &[CaptionBlock], rules: &CaptionRules) {
    for (i, x) in b.iter().enumerate() {
        assert!(x.end > x.start, "{x:?}");
        assert_eq!(R.snap(x.start), x.start);
        assert_eq!(R.snap(x.end), x.end);
        let lines: Vec<&str> = x.text.lines().collect();
        assert!(lines.len() <= rules.lines, "{x:?}");
        assert!(lines.iter().all(|l| l.chars().count() <= rules.max_chars), "{x:?}");
        if i > 0 {
            assert!(x.start >= b[i - 1].end + Tick(R.frame_duration().0 * rules.gap_frames), "{:?} overlaps {:?}", b[i - 1], x);
        }
    }
}

#[test]
fn captions_follow_line_length_speaker_and_pause_rules() {
    let w = sequence_words(&whole(), &transcripts());
    let rules = CaptionRules::default();
    let b = caption_blocks(&w, &rules, R);
    check_blocks(&b, &rules);
    assert_eq!(
        b.iter().map(|x| x.text.as_str()).collect::<Vec<_>>(),
        ["Welcome to the show.", "Um, today we talk about rivers.", "Thanks for having me. I uh love rivers,\nyou know."]
    );
    assert_eq!((b[0].start, b[0].end), (s(0.48), s(1.72)));
    assert_eq!(b[2].speaker.as_deref(), Some("Speaker 2"));
    assert_eq!(b[2].words, 10..20);

    // single 20-character lines, two-frame gaps, 3 s minimum
    let tight = CaptionRules { max_chars: 20, lines: 1, gap_frames: 2, min_duration: s(3.0), ..Default::default() };
    let b = caption_blocks(&w, &tight, R);
    check_blocks(&b, &tight);
    assert!(b.len() >= 5);
    // the first block is extended to 3 s (room before "Um,")
    assert_eq!(b[0].end - b[0].start, s(3.0));
    // every word is shown exactly once, in order
    let all: Vec<usize> = b.iter().flat_map(|x| x.words.clone()).collect();
    assert_eq!(all, (0..20).collect::<Vec<_>>());
}

#[test]
fn captions_never_overlap_with_dense_words() {
    // 30 one-frame words back to back
    let words: Vec<SeqWord> = (0..30)
        .map(|i| SeqWord {
            text: format!("w{i}."),
            start: R.tick_of(i),
            end: R.tick_of(i + 1),
            clip: ClipId(1),
            item: MEDIA,
            index: i as usize,
            track: 0,
            speaker: if i % 3 == 0 { Some("A".into()) } else { Some("B".into()) },
            confidence: 1.0,
        })
        .collect();
    let rules = CaptionRules { gap_frames: 1, ..Default::default() };
    let b = caption_blocks(&words, &rules, R);
    check_blocks(&b, &rules);
}

/// Japanese words (one per token of the recogniser, no spaces) as sequence words `gap` seconds
/// apart from 0 s.
fn japanese(words: &[&str], each: f64) -> Vec<SeqWord> {
    words
        .iter()
        .enumerate()
        .map(|(i, t)| SeqWord {
            text: t.to_string(),
            start: s(i as f64 * each),
            end: s((i + 1) as f64 * each - 0.02),
            clip: ClipId(1),
            item: MEDIA,
            index: i,
            track: 0,
            speaker: None,
            confidence: 1.0,
        })
        .collect()
}

/// Japanese captions: no spaces between words, full-width characters count two columns, and 。
/// ends a sentence. (Before: "こんにちは。 今日 は 東京 …", lines twice as wide as asked for,
/// and no break at 。.)
#[test]
fn japanese_captions_have_no_spaces_and_count_wide_characters() {
    let w = japanese(
        &["こんにちは。", "今日", "は", "東京", "の", "天気", "について", "お話し", "します。", "午後", "から", "雨", "が", "降る", "でしょう。"],
        0.5,
    );
    // 26 columns = 13 full-width characters a line, one line
    let rules = CaptionRules { max_chars: 26, lines: 1, ..Default::default() };
    let b = caption_blocks(&w, &rules, R);
    let text: Vec<&str> = b.iter().map(|x| x.text.as_str()).collect();
    assert!(text.iter().all(|t| !t.contains(' ')), "{text:?}");
    assert!(text.iter().all(|t| filmcraft_project::transcript::display_width(t) <= 26), "{text:?}");
    assert_eq!(text.concat(), w.iter().map(|x| x.text.as_str()).collect::<String>(), "nothing lost, nothing added");
    assert_eq!(text, ["こんにちは。今日は東京の", "天気についてお話しします。", "午後から雨が降るでしょう。"]);
    check_blocks(&b, &rules);
    // two lines of 10 full-width characters: lines break between phrases
    let two = CaptionRules { max_chars: 20, lines: 2, ..Default::default() };
    let b = caption_blocks(&w, &two, R);
    let text: Vec<&str> = b.iter().map(|x| x.text.as_str()).collect();
    // (天気についてお話しします。 is wider than a line, so that phrase is broken after its particle;
    // before, at the line width: "天気についてお話し" / "します。")
    assert_eq!(text, ["こんにちは。今日は\n東京の天気について", "お話しします。\n午後から雨が", "降るでしょう。"]);
    // a block ends at 。 once it is past half full (as at a full stop in English)
    let short = japanese(&["今日は", "晴れ", "です。", "明日は", "雨", "でしょう。"], 0.5);
    let b = caption_blocks(&short, &CaptionRules { max_chars: 20, lines: 1, ..Default::default() }, R);
    assert_eq!(b.iter().map(|x| x.text.as_str()).collect::<Vec<_>>(), ["今日は晴れです。", "明日は雨でしょう。"]);
    check_blocks(&b, &two);
    // mixed text keeps its spaces between Latin words only
    let m = japanese(&["FilmCraft", "is", "a", "動画", "編集", "ソフト", "です。"], 0.4);
    let b = caption_blocks(&m, &CaptionRules { max_chars: 60, lines: 1, ..Default::default() }, R);
    assert_eq!(b[0].text, "FilmCraft is a動画編集ソフトです。");
}

/// The recogniser's words are smaller than words (東 / 京 / の / 天 / 気 / に / つ / いて / お / 話):
/// lines break between phrases, not inside them. (Before: "今日は東京の天気についてお" / "話します。".)
#[test]
fn japanese_captions_break_between_phrases() {
    let w = japanese(
        &[
            "こんにちは。",
            "今日は",
            "東",
            "京",
            "の",
            "天",
            "気",
            "に",
            "つ",
            "いて",
            "お",
            "話",
            "します。",
            "午",
            "後",
            "から",
            "雨",
            "が",
            "降",
            "る",
            "でしょう。",
        ],
        0.3,
    );
    let rules = CaptionRules { max_chars: 26, lines: 1, ..Default::default() };
    let b = caption_blocks(&w, &rules, R);
    let text: Vec<&str> = b.iter().map(|x| x.text.as_str()).collect();
    assert_eq!(text, ["こんにちは。今日は東京の", "天気についてお話します。", "午後から雨が降るでしょう。"]);
    // no line ends inside 東京, 天気について or お話します
    assert!(text.iter().all(|t| !t.ends_with('東') && !t.ends_with('お') && !t.ends_with("天気")), "{text:?}");
    check_blocks(&b, &rules);
    // every word is in exactly one caption, in order
    assert_eq!(b.iter().map(|x| x.words.len()).sum::<usize>(), w.len());
    assert!(b.windows(2).all(|p| p[0].words.end == p[1].words.start));

    // the rules one by one
    for (a, n, ok) in [
        ("hello", "world", true),
        ("です。", "今日", true),
        ("雨、", "風", true),
        ("天気", "に", false),
        ("に", "つ", false),
        ("東", "京", false),
        ("スカイ", "ツリー", false),
        ("お", "話", false),
        ("ご", "案内", false),
        ("について", "お", true),
        ("の", "天", true),
        ("は", "スカイ", true),
        ("コーヒ", "ー", false),
        ("東京", "Tower", true),
        // letters / digits before katakana or kanji are one compound
        ("MP4", "ファイル", false),
        ("4K", "動画", false),
        ("ＭＰ４", "ファイル", false),
        ("Windows", "パソコン", false),
        ("して、", "MP4", true),
        ("", "東", true),
        ("東", "", true),
    ] {
        assert_eq!(may_break_between(a, n), ok, "{a:?} | {n:?}");
    }
    // …and one that has to be broken is broken after a particle, not inside a verb
    // (before: "おいしい" / "ものをたべ" / "ました")
    let kana = japanese(&["わたし", "は", "きのう", "とても", "おいしい", "ものを", "たべ", "ました"], 0.2);
    let b = caption_blocks(&kana, &CaptionRules { max_chars: 12, lines: 1, ..Default::default() }, R);
    let text: Vec<&str> = b.iter().map(|x| x.text.as_str()).collect();
    assert!(text.contains(&"たべました"), "{text:?}");
    assert!(text.iter().all(|t| filmcraft_project::transcript::display_width(t) <= 12), "{text:?}");
    assert_eq!(text.concat(), "わたしはきのうとてもおいしいものをたべました");
    for (a, n, ok) in
        [("は", "きのう", true), ("ものを", "たべ", true), ("で", "す", false), ("に", "ついて", false), ("もの", "を", false), ("たべ", "ました", false)]
    {
        assert_eq!(soft_break_between(a, n), ok, "{a:?} | {n:?}");
    }
    // a phrase wider than a line is still broken (never a line longer than asked for)
    let long = japanese(&["あ", "い", "う", "え", "お", "か", "き", "く", "け", "こ"], 0.2);
    let b = caption_blocks(&long, &CaptionRules { max_chars: 8, lines: 1, ..Default::default() }, R);
    assert!(b.iter().all(|x| filmcraft_project::transcript::display_width(&x.text) <= 8), "{:?}", b.iter().map(|x| &x.text).collect::<Vec<_>>());
    assert_eq!(b.iter().map(|x| x.text.as_str()).collect::<String>(), "あいうえおかきくけこ");
}

fn repeats(words: &[&str]) -> Vec<std::ops::Range<usize>> {
    find_repeats(&japanese(words, 0.3), &RepeatOptions::default())
}

#[test]
fn immediate_duplicate_word_is_a_repeat() {
    assert_eq!(repeats(&["so", "the", "the", "plan", "is"]), vec![1..2]);
    // one-letter stutter
    assert_eq!(repeats(&["I", "I", "think", "so"]), vec![0..1]);
    // case and punctuation ignored
    assert_eq!(repeats(&["The,", "the", "plan"]), vec![0..1]);
}

#[test]
fn multi_word_restart_removes_the_false_start() {
    let w = japanese(&["We", "went", "to", "the", "—", "we", "went", "to", "the", "store."], 0.3);
    let t = find_repeat_takes(&w, &RepeatOptions::default());
    // the dash (no letters) goes with the abandoned take
    assert_eq!(t, vec![RepeatTake { removed: 0..5, kept: 5..9 }]);
    // an abandoned word before the restart of a long phrase
    assert_eq!(repeats(&["I", "was", "going", "to", "Tu-", "I", "was", "going", "to", "say", "hi"]), vec![0..5]);
    // a filler between the takes is removed with the false start
    assert_eq!(repeats(&["we", "went", "um", "we", "went", "home"]), vec![0..3]);
}

#[test]
fn three_takes_keep_the_last() {
    let w = japanese(&["today", "today", "today", "is", "sunny"], 0.3);
    assert_eq!(find_repeat_takes(&w, &RepeatOptions::default()), vec![RepeatTake { removed: 0..2, kept: 2..3 }]);
    assert_eq!(repeats(&["the", "plan", "the", "plan", "the", "plan", "works"]), vec![0..4]);
}

#[test]
fn legitimate_repeats_are_kept() {
    // the same words far apart, or with other words between short phrases
    assert!(repeats(&["I", "like", "rivers", "and", "I", "like", "lakes"]).is_empty());
    assert!(repeats(&["in", "the", "box", "in", "the", "bag"]).is_empty());
    assert!(repeats(&["the", "cat", "saw", "the", "dog"]).is_empty());
    // fillers alone are not repeats (Remove Filler Words handles them)
    assert!(repeats(&["um", "um", "yes"]).is_empty());
    // single-character Japanese words (particles) and split reduplicated words are not repeats
    assert!(repeats(&["私", "の", "の", "本"]).is_empty());
    assert!(repeats(&["いろ", "いろ", "あり", "ます"]).is_empty());
    assert!(repeats(&[]).is_empty());
}

#[test]
fn repeats_stay_within_a_speaker_and_a_pause() {
    let mut w = japanese(&["the", "plan", "the", "plan", "works"], 0.3);
    for x in &mut w[2..] {
        x.speaker = Some("B".into());
    }
    assert!(find_repeats(&w, &RepeatOptions::default()).is_empty());
    // a long pause between the takes
    let mut w = japanese(&["the", "plan", "the", "plan", "works"], 0.3);
    for x in &mut w[2..] {
        x.start += s(5.0);
        x.end += s(5.0);
    }
    assert!(find_repeats(&w, &RepeatOptions::default()).is_empty());
    assert_eq!(find_repeats(&w, &RepeatOptions { max_gap: s(10.0), ..Default::default() }), vec![0..2]);
}

#[test]
fn japanese_restarts_are_found() {
    assert_eq!(repeats(&["今日", "は", "今日", "は", "晴れ"]), vec![0..2]);
    // split differently by the recogniser, with a comma
    assert_eq!(repeats(&["今日は、", "今日", "は", "です", "ね"]), vec![0..1]);
    assert_eq!(repeats(&["えーと", "東京", "に", "東京", "に", "行き", "ます"]), vec![1..3]);
}

#[test]
fn repeat_options_are_clamped_and_honoured() {
    let w = japanese(&["the", "the", "we", "went", "to", "we", "went", "to", "town"], 0.3);
    assert_eq!(find_repeats(&w, &RepeatOptions::default()), vec![0..1, 2..5]);
    assert_eq!(find_repeats(&w, &RepeatOptions { min_words: 2, ..Default::default() }), vec![2..5]);
    assert_eq!(find_repeats(&w, &RepeatOptions { min_words: 1, max_words: 1, ..Default::default() }), vec![0..1]);
    // hostile values don't panic
    let _ = find_repeats(&w, &RepeatOptions { min_words: 0, max_words: 0, max_gap: Tick(i64::MIN), fillers: vec![] });
    let _ = find_repeats(&w, &RepeatOptions { min_words: usize::MAX, max_words: 3, max_gap: Tick(i64::MAX), fillers: vec![String::new()] });
}

#[test]
fn repeats_are_cut_between_the_neighbouring_words() {
    let w = japanese(&["so", "the", "the", "plan", "is", "good"], 0.4);
    let hits = find_repeats(&w, &RepeatOptions::default());
    let ranges = filler_ranges(&w, &hits, R);
    assert_eq!(ranges.len(), 1);
    assert!(ranges[0].start >= w[0].end && ranges[0].end() <= w[2].start, "{ranges:?}");
}

#[test]
fn japanese_started_abandoned_and_restarted_sentences_keep_the_last_take() {
    // 今日は、えーと、今日は京都に来ています: the filler goes between the takes
    assert_eq!(repeats(&["今日は、", "えーと、", "今日は", "京都", "に", "来", "て", "い", "ます"]), vec![0..2]);
    // words run together (no spaces in the transcript): the fragment is a prefix of the next word
    let w = japanese(&["今日は、", "えーと、", "今日は京都に来ています"], 0.3);
    assert_eq!(find_repeat_takes(&w, &RepeatOptions::default()), vec![RepeatTake { removed: 0..2, kept: 2..3 }]);
    // a cut-off fragment, no filler
    let w = japanese(&["今日は京", "今日は京都に", "来ています"], 0.3);
    assert_eq!(find_repeat_takes(&w, &RepeatOptions::default()), vec![RepeatTake { removed: 0..1, kept: 1..2 }]);
    // a fragment that is a prefix of the next phrase, split into short words
    assert_eq!(repeats(&["昨日", "は", "昨日", "は", "雨", "でした"]), vec![0..2]);
    assert_eq!(repeats(&["私は", "私は買い物に", "行きました"]), vec![0..1]);
    // three takes: only the last survives
    let w = japanese(&["今日は", "今日は京都", "今日は京都に来ています"], 0.3);
    let t = find_repeat_takes(&w, &RepeatOptions::default());
    assert_eq!(t.iter().map(|x| x.removed.clone()).collect::<Vec<_>>(), vec![0..2]);
    assert_eq!(t.first().map(|x| x.kept.clone()), Some(2..3));
}

#[test]
fn a_prefix_only_counts_for_japanese_text() {
    // Latin words that merely start alike are not retakes
    assert!(repeats(&["is", "island", "life"]).is_empty());
    assert!(repeats(&["to", "tomorrow"]).is_empty());
    // a one-character fragment is not enough
    assert!(repeats(&["私", "私は行く"]).is_empty());
}
