//! Tests of [`crate::translate`]: the agent, LibreTranslate and chat engines (against a mocked
//! server), the numbered-answer parser, exporting every track and Auto Edit's translate step.

use std::collections::VecDeque;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use filmcraft_media::DemoScene;
use serde_json::{Value, json};

use crate::media_test_util::{make_movie_with_audio, tmp_dir};
use crate::translate::{HttpFail, HttpJson, batches, lang, parse_numbered, wrap};
use crate::{EngineError, Session};

/// A server that answers from a script and remembers what it was asked.
#[derive(Default)]
struct Mock {
    answers: Mutex<VecDeque<Result<Value, HttpFail>>>,
    asked: Mutex<Vec<(String, Value)>>,
}

impl Mock {
    fn with(answers: Vec<Result<Value, HttpFail>>) -> Arc<Mock> {
        Arc::new(Mock { answers: Mutex::new(answers.into()), asked: Mutex::default() })
    }
    fn asked(&self) -> Vec<(String, Value)> {
        self.asked.lock().unwrap().clone()
    }
}

impl HttpJson for Mock {
    fn post_json(&self, url: &str, body: &Value, _timeout: Duration) -> Result<Value, HttpFail> {
        self.asked.lock().unwrap().push((url.to_string(), body.clone()));
        self.answers.lock().unwrap().pop_front().unwrap_or(Err(HttpFail::Other("no more scripted answers".into())))
    }
}

fn chat(text: &str) -> Result<Value, HttpFail> {
    Ok(json!({"choices": [{"message": {"role": "assistant", "content": text}}]}))
}

/// The demo project with a caption track of three captions, styled.
fn with_captions() -> Session {
    let mut s = Session::default();
    s.execute("file.openDemoProject", json!({})).unwrap();
    for (t, text) in [(1.0, "Hello there"), (5.0, "How are you?\nFine thanks"), (9.0, "Goodbye")] {
        s.execute("captions.add", json!({"seconds": t, "text": text, "durationSeconds": 2.0})).unwrap();
    }
    let id = s.active_sequence().unwrap().caption_tracks[0].id.0;
    s.execute("captions.setStyle", json!({"track": id, "size": 77.0, "karaoke": true, "color": "#ffee00"})).unwrap();
    s.execute("captions.setTrack", json!({"track": id, "language": "ja", "name": "Japanese"})).unwrap();
    s
}

fn tracks(s: &Session) -> usize {
    s.active_sequence().unwrap().caption_tracks.len()
}

fn texts(s: &Session, track: usize) -> Vec<String> {
    s.active_sequence().unwrap().caption_tracks[track].captions.iter().map(|c| c.text.clone()).collect()
}

#[test]
fn agent_translates_with_the_same_timings_and_style() {
    let mut s = with_captions();
    let src = s.execute("captions.translationSource", json!({})).unwrap();
    assert_eq!(src["count"], 3);
    assert_eq!(src["language"], "ja");
    assert_eq!(src["blocks"][1]["index"], 1);
    // the plain text on one line, what the agent translates
    assert_eq!(src["blocks"][1]["text"], "How are you? Fine thanks");
    assert!(src["blocks"][1]["end"].as_i64().unwrap() > src["blocks"][1]["start"].as_i64().unwrap());

    let n0 = s.history.undo.len();
    let r = s.execute("captions.translate", json!({"language": "en", "engine": "agent", "lines": ["Hello", "How are you? Fine, thanks", "Goodbye!"]})).unwrap();
    assert_eq!(
        (r["name"].as_str(), r["language"].as_str(), r["engine"].as_str(), r["captions"].as_u64()),
        (Some("English"), Some("en"), Some("agent"), Some(3))
    );
    assert_eq!(s.history.undo.len(), n0 + 1, "one undo step");
    assert_eq!(s.history.undo.last().unwrap().0, "Translate Captions");
    let q = s.active_sequence().unwrap();
    assert_eq!(q.caption_tracks.len(), 2);
    let (new, old) = (&q.caption_tracks[0], &q.caption_tracks[1]);
    assert_eq!((new.name.as_str(), new.language.as_str()), ("English", "en"));
    assert_eq!(new.captions.len(), old.captions.len());
    for (a, b) in new.captions.iter().zip(&old.captions) {
        assert_eq!((a.start, a.duration), (b.start, b.duration));
        assert!(a.words.is_empty(), "no word timings");
        assert_ne!(a.id, b.id);
    }
    assert_eq!(texts(&s, 0), ["Hello", "How are you? Fine, thanks", "Goodbye!"]);
    // the source track's style, but never karaoke
    assert_eq!(new.style.size, 77.0);
    assert_eq!(new.style.color, [255, 238, 0, 255]);
    assert!(old.style.karaoke && !new.style.karaoke);
    // `lines` alone means the agent engine
    s.execute("captions.translate", json!({"language": "ko", "track": old.id.0, "lines": ["a", "b", "c"]})).unwrap();
    assert_eq!(s.active_sequence().unwrap().caption_tracks[0].name, "한국어");
    // undo takes the track away
    s.undo();
    s.undo();
    assert_eq!(tracks(&s), 1);
}

#[test]
fn language_names_and_tags() {
    assert_eq!(lang("zh").unwrap().code, "zh-Hans");
    assert_eq!(lang("zh_TW").unwrap().code, "zh-Hant");
    assert_eq!(lang("ZH-hans").unwrap().native, "中文");
    assert_eq!(lang("Korean").unwrap().code, "ko");
    assert_eq!(lang("pt-BR").unwrap().code, "pt-br");
    assert_eq!(lang("sv").unwrap().native, "SV");
    for bad in ["", "  ", "x", "english-ish-language-name", "e n", "12", "../..", "ab-"] {
        assert!(lang(bad).is_none(), "{bad:?}");
    }
    for code in crate::translate::DIALOG_LANGUAGES {
        assert!(lang(code).is_some(), "{code}");
    }
}

#[test]
fn agent_count_mismatch_and_bad_params_are_errors() {
    let mut s = with_captions();
    let n0 = s.history.undo.len();
    for bad in [
        json!({"language": "en", "lines": ["only one"]}),
        json!({"language": "en", "lines": ["a", "b", "c", "d"]}),
        json!({"language": "en", "lines": ["a", 2, "c"]}),
        json!({"language": "en", "lines": ["a", "", "c"]}),
        json!({"language": "en", "engine": "agent"}),
        json!({"language": "en", "lines": "a b c"}),
        json!({"engine": "agent", "lines": ["a", "b", "c"]}),
        json!({"language": "klingon!", "lines": ["a", "b", "c"]}),
        json!({"language": 5, "lines": ["a", "b", "c"]}),
        json!({"language": "en", "lines": ["a", "b", "c"], "track": 9999}),
        json!({"language": "en", "lines": ["a", "b", "c"], "track": "C7"}),
        json!({"language": "en", "lines": ["a", "b", "c"], "wrap": "yes"}),
        json!({"language": "en", "lines": ["a", "b", "c"], "maxChars": 0}),
        json!({"language": "en", "lines": ["a", "b", "c"], "maxChars": 1e12}),
        json!({"language": "en", "lines": ["a", "b", "c"], "name": ""}),
        json!({"language": "en", "lines": ["a", "b", "c"], "engine": "babelfish"}),
        json!({"language": "en", "lines": ["a", "b", "c"], "engine": 3}),
        // no engine set in Settings, none given
        json!({"language": "en"}),
        // the speech engine only does English
        json!({"language": "ko", "engine": "speech"}),
        // only plain http servers
        json!({"language": "en", "engine": "libretranslate", "url": "https://example.com"}),
        json!({"language": "en", "engine": "libretranslate", "url": "http://a b"}),
        json!({"language": "en", "engine": "ollama", "url": "ftp://x"}),
    ] {
        assert!(s.execute("captions.translate", bad.clone()).is_err(), "{bad}");
        assert_eq!(s.history.undo.len(), n0, "nothing left behind: {bad}");
        assert_eq!(tracks(&s), 1, "{bad}");
    }
    let e = s.execute("captions.translate", json!({"language": "en", "lines": ["only one"]})).unwrap_err().to_string();
    assert!(e.contains("1 lines") && e.contains("3 caption blocks"), "{e}");
    assert!(s.execute("captions.translationSource", json!({"track": 12345})).is_err());
}

#[test]
fn wrap_rebreaks_lines_for_the_language() {
    let mut s = with_captions();
    let r = s
        .execute(
            "captions.translate",
            json!({"language": "zh-Hans", "lines": ["你好，很高兴见到你。今天天气真好啊", "short", "A rather long sentence that needs breaking up"], "wrap": true, "maxChars": 12}),
        )
        .unwrap();
    assert_eq!(r["name"], "中文");
    let t = texts(&s, 0);
    // two columns a character: six characters a line, no line starting with punctuation
    for line in t[0].lines() {
        assert!(line.chars().map(|c| if c.is_ascii() { 1 } else { 2 }).sum::<usize>() <= 12, "{line}");
        assert!(!line.starts_with(['。', '，']), "{line}");
    }
    assert!(t[0].lines().count() >= 2);
    assert_eq!(t[1], "short");
    assert!(t[2].lines().count() >= 3 && t[2].lines().all(|l| l.chars().count() <= 12), "{}", t[2]);
    assert_eq!(wrap("a b c", 100), "a b c");
    assert_eq!(wrap("", 10), "");
    assert_eq!(wrap("unbreakableunbreakable word", 5), "unbreakableunbreakable\nword");
    assert_eq!(wrap("한국어 자막입니다", 8), "한국어\n자막입니다");
    // without `wrap` the text is kept on one line
    s.execute("captions.translate", json!({"language": "fr", "lines": ["a  b\n c", "b", "c"]})).unwrap();
    assert_eq!(texts(&s, 0)[0], "a b c");
}

#[test]
fn libretranslate_engine_batches_and_names_the_server() {
    let mut s = with_captions();
    let mock = Mock::with(vec![Ok(json!({"translatedText": ["Hello", "How are you? Fine thanks", "Goodbye"]}))]);
    s.http_json = Some(mock.clone());
    let r = s.execute("captions.translate", json!({"language": "zh-Hant", "engine": "libretranslate"})).unwrap();
    assert_eq!((r["name"].as_str(), r["engine"].as_str()), (Some("繁體中文"), Some("libretranslate")));
    let asked = mock.asked();
    assert_eq!(asked.len(), 1, "three captions in one request");
    assert_eq!(asked[0].0, "http://127.0.0.1:5000/translate");
    assert_eq!(asked[0].1["q"], json!(["Hello there", "How are you? Fine thanks", "Goodbye"]));
    // the track's language is the source; the target uses LibreTranslate's own code
    assert_eq!((asked[0].1["source"].as_str(), asked[0].1["target"].as_str(), asked[0].1["format"].as_str()), (Some("ja"), Some("zt"), Some("text")));
    assert_eq!(s.active_sequence().unwrap().caption_tracks[0].language, "zh-Hant");

    // a custom address and an explicit source; the same engine through Settings and `http`
    s.execute(
        "prefs.set",
        json!({"values": {"mediaAnalysis.translationEngine": "libretranslate", "mediaAnalysis.libreTranslateUrl": "http://10.0.0.5:5001/"}}),
    )
    .unwrap();
    let mock = Mock::with(vec![Ok(json!({"translatedText": ["a", "b", "c"]}))]);
    s.http_json = Some(mock.clone());
    s.execute(
        "captions.translate",
        json!({"language": "de", "engine": "http", "source": "auto", "track": s.active_sequence().unwrap().caption_tracks[1].id.0}),
    )
    .unwrap();
    assert_eq!(mock.asked()[0].0, "http://10.0.0.5:5001/translate");
    assert_eq!(mock.asked()[0].1["source"], "auto");
    // Settings alone decide when no engine is named
    let mock = Mock::with(vec![Ok(json!({"translatedText": ["x", "y", "z"]}))]);
    s.http_json = Some(mock.clone());
    s.execute("captions.translate", json!({"language": "fr", "track": s.active_sequence().unwrap().caption_tracks[2].id.0})).unwrap();
    assert_eq!(texts(&s, 0), ["x", "y", "z"]);

    // answers that cannot be used
    let tracks0 = tracks(&s);
    let n0 = s.history.undo.len();
    for answer in [
        Ok(json!({"translatedText": ["only", "two"]})),
        Ok(json!({"translatedText": 5})),
        Ok(json!({"nothing": true})),
        Ok(json!({"error": "Invalid target language"})),
        Err(HttpFail::Status(400, "bad request".into())),
        Err(HttpFail::Other("timed out".into())),
    ] {
        s.http_json = Some(Mock::with(vec![answer.clone()]));
        let e = s.execute("captions.translate", json!({"language": "es", "track": s.active_sequence().unwrap().caption_tracks[2].id.0})).unwrap_err();
        let msg = e.to_string();
        assert!(msg.contains("LibreTranslate") && msg.contains("http://10.0.0.5:5001"), "{answer:?}: {msg}");
        assert_eq!((tracks(&s), s.history.undo.len()), (tracks0, n0), "{answer:?}");
    }
}

#[test]
fn unreachable_server_changes_nothing_and_says_which() {
    let mut s = with_captions();
    let before = s.project.clone();
    let n0 = s.history.undo.len();
    for (engine, who, url) in [
        ("libretranslate", "LibreTranslate", "http://127.0.0.1:5000"),
        ("ollama", "Ollama", "http://127.0.0.1:11434"),
        ("openai", "OpenAI-compatible", "http://127.0.0.1:1234"),
    ] {
        s.http_json = Some(Mock::with(vec![Err(HttpFail::Unreachable), Err(HttpFail::Unreachable)]));
        let e = s.execute("captions.translate", json!({"language": "en", "engine": engine})).unwrap_err();
        let EngineError::Other(msg) = &e else { panic!("{e:?}") };
        assert!(msg.contains(who) && msg.contains(url) && msg.contains("could not be reached"), "{msg}");
        assert_eq!(s.history.undo.len(), n0);
        assert!(s.project == before, "the project is unchanged ({engine})");
    }
    // the real client against a port nothing listens on
    s.http_json = None;
    let e = s.execute("captions.translate", json!({"language": "en", "engine": "libretranslate", "url": "http://127.0.0.1:9"})).unwrap_err().to_string();
    assert!(e.contains("LibreTranslate") && e.contains("127.0.0.1:9"), "{e}");
    assert!(s.project == before);
}

#[test]
fn chat_engine_numbers_the_lines_and_parses_the_answer() {
    let mut s = with_captions();
    let mock = Mock::with(vec![chat("1. Hello\n2. How are you? Fine thanks\n3. Goodbye")]);
    s.http_json = Some(mock.clone());
    s.execute("prefs.set", json!({"values": {"mediaAnalysis.translationModel": "llama3"}})).unwrap();
    let r = s.execute("captions.translate", json!({"language": "en", "engine": "ollama"})).unwrap();
    assert_eq!(r["engine"], "ollama");
    let (url, body) = &mock.asked()[0];
    assert_eq!(url, "http://127.0.0.1:11434/v1/chat/completions");
    assert_eq!(body["model"], "llama3");
    assert_eq!(body["stream"], false);
    assert_eq!(body["messages"][1]["role"], "user");
    assert_eq!(body["messages"][1]["content"], "1. Hello there\n2. How are you? Fine thanks\n3. Goodbye");
    let system = body["messages"][0]["content"].as_str().unwrap();
    assert!(system.contains("Japanese") && system.contains("English"), "{system}");
    assert_eq!(texts(&s, 0), ["Hello", "How are you? Fine thanks", "Goodbye"]);

    // another server at the call's address with its own model; the model's thinking is dropped
    let mock = Mock::with(vec![chat("<think>1. wrong\n2. nope</think>\n```\n1) Un\n2) Deux\n3) Trois\n```")]);
    s.http_json = Some(mock.clone());
    s.execute("captions.translate", json!({"language": "fr", "engine": "openai", "url": "http://192.168.1.9:8080", "model": "gemma"})).unwrap();
    assert_eq!(mock.asked()[0].0, "http://192.168.1.9:8080/v1/chat/completions");
    assert_eq!(mock.asked()[0].1["model"], "gemma");
    assert_eq!(texts(&s, 0), ["Un", "Deux", "Trois"]);

    // an extra line is ignored; a dropped line is asked for again, on its own
    let mock = Mock::with(vec![chat("1. Un\n3. Trois\n4. Quatre (extra)"), chat("1. Deux")]);
    s.http_json = Some(mock.clone());
    s.execute("captions.translate", json!({"language": "fr", "engine": "ollama"})).unwrap();
    assert_eq!(texts(&s, 0), ["Un", "Deux", "Trois"]);
    let asked = mock.asked();
    assert_eq!(asked.len(), 2);
    assert_eq!(asked[1].1["messages"][1]["content"], "1. Deux");

    // still missing after the second try: an error, nothing changed
    let before = s.project.clone();
    s.http_json = Some(Mock::with(vec![chat("1. Un\n3. Trois"), chat("7. no idea")]));
    let e = s.execute("captions.translate", json!({"language": "fr", "engine": "ollama"})).unwrap_err().to_string();
    assert!(e.contains("Ollama") && e.contains("no translation for 1 of 3 lines"), "{e}");
    assert!(s.project == before);
    // an answer without choices, and a server error
    for answer in [Ok(json!({"choices": []})), Ok(json!({"error": {"message": "model not found"}})), Err(HttpFail::Status(404, "model not found".into()))] {
        s.http_json = Some(Mock::with(vec![answer.clone()]));
        let e = s.execute("captions.translate", json!({"language": "fr", "engine": "ollama"})).unwrap_err().to_string();
        assert!(e.contains("Ollama") && e.contains("127.0.0.1:11434"), "{answer:?}: {e}");
        assert!(s.project == before);
    }
}

#[test]
fn many_captions_go_in_several_requests() {
    let lines: Vec<String> = (0..45).map(|i| format!("line {i}")).collect();
    let b = batches(&lines);
    assert_eq!(b.iter().map(|r| r.len()).collect::<Vec<_>>(), [20, 20, 5]);
    // a long line makes its own request
    let mut long: Vec<String> = vec!["a".into(), "b".into()];
    long.push("x".repeat(3000));
    long.push("y".repeat(3000));
    long.push("c".into());
    assert_eq!(batches(&long), vec![0..3, 3..5]);
    assert!(batches(&[]).is_empty());
}

#[test]
fn numbered_answers_are_parsed_robustly() {
    let p = |t: &str, n: usize| parse_numbered(t, n);
    let some = |v: &[&str]| -> Vec<Option<String>> { v.iter().map(|s| Some(s.to_string())).collect() };
    assert_eq!(p("1. a\n2. b\n3. c", 3), some(&["a", "b", "c"]));
    assert_eq!(p("1) a\n2) b", 2), some(&["a", "b"]));
    assert_eq!(p("[1] a\n[2] b", 2), some(&["a", "b"]));
    assert_eq!(p("1: a\n2: b", 2), some(&["a", "b"]));
    assert_eq!(p("1、あ\n2、い", 2), some(&["あ", "い"]));
    // a preface is ignored; what follows the last line is taken as its continuation
    assert_eq!(p("Here you go:\n\n1. a\n\n2. b\nThanks!", 2), some(&["a", "b Thanks!"]));
    // a line continues the one before it
    assert_eq!(p("1. first part\nsecond part\n2. b", 2), some(&["first part second part", "b"]));
    // a missing line
    assert_eq!(p("1. a\n3. c", 3), vec![Some("a".into()), None, Some("c".into())]);
    // an extra numbered line is ignored, and does not swallow what follows
    assert_eq!(p("1. a\n2. b\n3. extra\nstill extra", 2), some(&["a", "b"]));
    // a repeated number keeps the first
    assert_eq!(p("1. a\n1. again\n2. b", 2), some(&["a", "b"]));
    // an empty line of text counts as missing
    assert_eq!(p("1.\n2. b", 2), vec![None, Some("b".into())]);
    // decimals and times are text, not numbers
    assert_eq!(p("1. It costs\n3.5 million\n2. b", 2), some(&["It costs 3.5 million", "b"]));
    // one line, no numbers
    assert_eq!(p("Just the text", 1), some(&["Just the text"]));
    assert_eq!(p("Just the text", 2), vec![None, None]);
    // nonsense
    assert_eq!(p("", 3), vec![None, None, None]);
    assert_eq!(p("99999999999999999999. x", 2), vec![None, None]);
    assert_eq!(p("0. x\n1. y", 1), some(&["y"]));
    assert!(p("1. a", 0).is_empty());
    // an unterminated <think> block swallows the rest
    assert_eq!(p("<think>1. a", 1), vec![None]);
}

#[test]
fn export_all_writes_one_file_per_caption_track() {
    let mut s = with_captions();
    s.execute("captions.translate", json!({"language": "en", "lines": ["Hello", "How are you?", "Goodbye"]})).unwrap();
    s.execute("captions.translate", json!({"language": "zh-Hans", "lines": ["你好", "你好吗？", "再见"]})).unwrap();
    // an empty track is left out
    s.execute("captions.newTrack", json!({"name": "Empty", "language": "fr"})).unwrap();
    let seq = s.project.item(s.state.active_sequence.unwrap()).unwrap().name.clone();
    let dir = tmp_dir("translate-export");
    let r = s.execute("captions.exportAll", json!({"dir": dir.to_string_lossy()})).unwrap();
    let files = r["files"].as_array().unwrap();
    assert_eq!(files.len(), 3, "{r}");
    assert_eq!(r["skipped"].as_array().unwrap().len(), 1);
    let mut names: Vec<String> = std::fs::read_dir(&dir).unwrap().map(|e| e.unwrap().file_name().to_string_lossy().into_owned()).collect();
    names.sort();
    let mut want = vec![format!("{seq}.en.srt"), format!("{seq}.ja.srt"), format!("{seq}.zh-Hans.srt")];
    want.sort();
    assert_eq!(names, want);
    let en = std::fs::read_to_string(dir.join(format!("{seq}.en.srt"))).unwrap();
    assert!(en.contains("-->") && en.contains("Hello") && en.contains("Goodbye"), "{en}");
    let zh = std::fs::read_to_string(dir.join(format!("{seq}.zh-Hans.srt"))).unwrap();
    assert!(zh.contains("再见"), "{zh}");
    // WebVTT, and two tracks of one language do not overwrite each other
    let ja = s.active_sequence().unwrap().caption_tracks.iter().find(|t| t.language == "ja").unwrap().id.0;
    s.execute("captions.translate", json!({"language": "en", "track": ja, "lines": ["1", "2", "3"]})).unwrap();
    let dir2 = tmp_dir("translate-export-vtt");
    s.execute("captions.exportAll", json!({"dir": dir2.to_string_lossy(), "format": "vtt"})).unwrap();
    let mut names: Vec<String> = std::fs::read_dir(&dir2).unwrap().map(|e| e.unwrap().file_name().to_string_lossy().into_owned()).collect();
    names.sort();
    assert_eq!(names.len(), 4, "{names:?}");
    assert!(names.iter().all(|n| n.ends_with(".vtt")));
    assert!(names.contains(&format!("{seq}.en-2.vtt")));
    assert!(std::fs::read_to_string(dir2.join(format!("{seq}.en.vtt"))).unwrap().starts_with("WEBVTT"));
    for bad in [
        json!({}),
        json!({"dir": ""}),
        json!({"dir": 5}),
        json!({"dir": dir.to_string_lossy(), "format": "doc"}),
        json!({"dir": dir.to_string_lossy(), "format": 3}),
    ] {
        assert!(s.execute("captions.exportAll", bad.clone()).is_err(), "{bad}");
    }
}

#[test]
fn auto_edit_translate_without_an_engine_is_skipped() {
    let mut s = with_captions();
    let (mut steps, mut skipped) = (Vec::new(), Vec::new());
    crate::translate::auto_step(&mut s, &json!({"translate": "en"}), &["en".to_string(), "ko".to_string()], &mut steps, &mut skipped);
    assert!(steps.is_empty());
    assert_eq!(skipped.len(), 2, "{skipped:?}");
    assert!(skipped[0].starts_with("translate en: no translation engine"), "{skipped:?}");
    assert_eq!(tracks(&s), 1);

    // with an engine in Settings it runs; one language failing does not stop the next
    s.execute("prefs.set", json!({"values": {"mediaAnalysis.translationEngine": "ollama"}})).unwrap();
    s.http_json = Some(Mock::with(vec![Err(HttpFail::Unreachable), chat("1. a\n2. b\n3. c")]));
    let (mut steps, mut skipped) = (Vec::new(), Vec::new());
    crate::translate::auto_step(&mut s, &json!({}), &["en".to_string(), "ko".to_string()], &mut steps, &mut skipped);
    assert_eq!(skipped.len(), 1, "{skipped:?}");
    assert!(skipped[0].starts_with("translate en:") && skipped[0].contains("Ollama") && skipped[0].contains("could not be reached"), "{skipped:?}");
    assert_eq!(steps.len(), 1);
    assert_eq!(steps[0]["language"], "ko");
    assert_eq!(tracks(&s), 2);

    // no captions at all
    let mut empty = Session::default();
    let (mut steps, mut skipped) = (Vec::new(), Vec::new());
    crate::translate::auto_step(&mut empty, &json!({}), &["en".to_string()], &mut steps, &mut skipped);
    assert_eq!(skipped, ["translate: there are no captions to translate"]);
}

#[test]
fn auto_edit_translate_params_are_checked() {
    use crate::translate::auto_languages;
    assert_eq!(auto_languages(&json!({}), "x").unwrap(), Vec::<String>::new());
    assert_eq!(auto_languages(&json!({"translate": false}), "x").unwrap(), Vec::<String>::new());
    assert_eq!(auto_languages(&json!({"translate": "en"}), "x").unwrap(), ["en"]);
    assert_eq!(auto_languages(&json!({"translate": ["en", "zh", "EN", "ko"]}), "x").unwrap(), ["en", "zh-Hans", "ko"]);
    for bad in [
        json!({"translate": true}),
        json!({"translate": 5}),
        json!({"translate": [1]}),
        json!({"translate": "!!"}),
        json!({"translate": ["en", "fr", "de", "es", "pt", "it", "ru", "ko", "th"]}),
        json!({"translateLines": 5}),
        json!({"translateLines": {"en": "x"}}),
        json!({"translateLines": {"??": ["x"]}}),
        json!({"translateEngine": 5}),
    ] {
        assert!(auto_languages(&bad, "x").is_err(), "{bad}");
    }
    // the whole command refuses it before doing anything
    let mut s = Session::default();
    let e = s.execute("sequence.autoEdit", json!({"media": ["/no/such.mov"], "translate": 5})).unwrap_err().to_string();
    assert!(e.contains("translate"), "{e}");
}

#[test]
fn auto_edit_translates_the_captions_it_made() {
    const SR: usize = 48_000;
    let dir = tmp_dir("translate-ae");
    let p = dir.join("talk.mov");
    let audio: Vec<f32> = (0..6 * SR).map(|i| (0.4 * (i as f64 / SR as f64 * 440.0 * std::f64::consts::TAU).sin()) as f32).collect();
    make_movie_with_audio(&p, DemoScene::Forest, 96, 54, 6 * 24, &audio);
    let mut s = Session::default();
    let item = s.execute("file.import", json!({"paths": [p.to_string_lossy()]})).unwrap()["items"][0].as_u64().unwrap();
    let w: Vec<Value> = [("こんにちは", 0.5), ("みなさん", 1.0)]
        .iter()
        .map(|(t, a)| json!({"text": t, "start": (a * 254_016_000_000.0) as i64, "end": ((a + 0.4) * 254_016_000_000.0) as i64}))
        .collect();
    s.execute("transcript.set", json!({"item": item, "transcript": {"language": "ja", "words": w}})).unwrap();
    // without an engine: captions are made, the translation is skipped and says why
    let q = json!({"items": [item], "transcribe": false, "removeSilence": false, "transitions": false, "look": false, "translate": ["en", "ko"]});
    let r = s.execute("sequence.autoEdit", q.clone()).unwrap();
    let skipped: Vec<&str> = r["skipped"].as_array().unwrap().iter().filter_map(Value::as_str).collect();
    assert_eq!(skipped.iter().filter(|x| x.starts_with("translate ") && x.contains("no translation engine")).count(), 2, "{r}");
    assert_eq!(s.active_sequence().unwrap().caption_tracks.len(), 1);
    s.undo();
    // with the agent's own lines for one language, and a server for none
    let mut q = q;
    q["translateLines"] = json!({"en": ["Hello everyone"]});
    let r = s.execute("sequence.autoEdit", q).unwrap();
    let step = r["steps"].as_array().unwrap().iter().find(|x| x["step"] == "translate").unwrap_or_else(|| panic!("{r}")).clone();
    assert_eq!((step["language"].as_str(), step["engine"].as_str(), step["captions"].as_u64()), (Some("en"), Some("agent"), Some(1)));
    let q = s.active_sequence().unwrap();
    assert_eq!(q.caption_tracks.len(), 2, "{r}");
    let (en, ja) = (&q.caption_tracks[0], &q.caption_tracks[1]);
    assert_eq!((en.name.as_str(), en.language.as_str(), en.captions[0].text.as_str()), ("English", "en", "Hello everyone"));
    assert_eq!((en.captions[0].start, en.captions[0].duration), (ja.captions[0].start, ja.captions[0].duration));
    assert!(r["skipped"].as_array().unwrap().iter().any(|x| x.as_str().unwrap().starts_with("translate ko:")), "{r}");
    // one undo step takes everything away
    s.undo();
    assert!(s.project.sequences().all(|it| it.name != r["name"].as_str().unwrap_or_default()));
}
