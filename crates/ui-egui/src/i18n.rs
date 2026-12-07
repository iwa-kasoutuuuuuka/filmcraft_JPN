//! Internationalization (i18n): the UI language and the English → Japanese dictionary.
//!
//! The source language is English. Text reaches the screen in one of two ways:
//! - [`t`] / [`tf!`](crate::tf) carry both languages at the call site (`t("Save", "保存")`);
//! - [`tr`] and its siblings look English text that comes from elsewhere (command labels, effect
//!   names, the settings schema) up in the dictionary.
//!
//! Automation ids and labels, command ids and everything stored in projects stay English whatever
//! the language is, so agents and files do not depend on it.

use std::borrow::Cow;
use std::collections::HashMap;
use std::sync::atomic::{AtomicU8, Ordering};
use std::sync::{OnceLock, PoisonError, RwLock};

/// The language of the user interface (Settings ▸ Appearance ▸ Language).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Language {
    Japanese,
    English,
}

impl Language {
    pub const ALL: [Language; 2] = [Language::Japanese, Language::English];
    /// The value stored in the preferences (`ja`, `en`).
    pub fn pref_name(self) -> &'static str {
        match self {
            Language::Japanese => "ja",
            Language::English => "en",
        }
    }
    /// The language of a Settings ▸ Appearance ▸ Language value. `auto` (and anything unknown)
    /// follows `system`, the operating system's language as a BCP 47 tag: Japanese on a Japanese
    /// system, English on any other, and Japanese when the system does not say.
    pub fn from_pref(s: &str, system: Option<&str>) -> Language {
        match s.trim().to_ascii_lowercase().as_str() {
            "en" | "english" => Language::English,
            "ja" | "japanese" => Language::Japanese,
            _ => match system.map(|t| t.trim().to_ascii_lowercase()) {
                Some(t) if !(t == "ja" || t.starts_with("ja-") || t.starts_with("ja_")) => Language::English,
                _ => Language::Japanese,
            },
        }
    }
    /// The language's own name, as shown in the language picker.
    pub fn native_name(self) -> &'static str {
        match self {
            Language::Japanese => "日本語",
            Language::English => "English",
        }
    }
}

static LANGUAGE: AtomicU8 = AtomicU8::new(0);

fn system() -> &'static RwLock<Option<String>> {
    static SYSTEM: OnceLock<RwLock<Option<String>>> = OnceLock::new();
    SYSTEM.get_or_init(Default::default)
}

/// Tell the UI the operating system's language (a BCP 47 tag such as `ja-JP`), which the `Auto`
/// language setting follows. The desktop app sets it at startup; this crate asks no OS itself.
pub fn set_system_language(tag: Option<String>) {
    *system().write().unwrap_or_else(PoisonError::into_inner) = tag;
}

/// The operating system's language, when the host told us ([`set_system_language`]).
pub fn system_language() -> Option<String> {
    system().read().unwrap_or_else(PoisonError::into_inner).clone()
}

/// The language text is shown in now.
pub fn language() -> Language {
    if LANGUAGE.load(Ordering::Relaxed) == 1 { Language::English } else { Language::Japanese }
}

/// Switch the language; takes effect from the next frame.
pub fn set_language(l: Language) {
    LANGUAGE.store(if l == Language::English { 1 } else { 0 }, Ordering::Relaxed);
}

pub fn is_japanese() -> bool {
    language() == Language::Japanese
}

/// `en` or `ja`, whichever the language is.
pub fn t(en: &'static str, ja: &'static str) -> &'static str {
    if is_japanese() {
        remember(en, ja);
        ja
    } else {
        en
    }
}

/// Japanese text that has been shown → the English it stands for. Filled by [`t`] and [`tr`] as
/// text is translated, read by [`english_of`].
fn shown() -> &'static RwLock<HashMap<String, String>> {
    static SHOWN: OnceLock<RwLock<HashMap<String, String>>> = OnceLock::new();
    SHOWN.get_or_init(Default::default)
}

pub(crate) fn remember(en: &str, ja: &str) {
    if en == ja || shown().read().unwrap_or_else(PoisonError::into_inner).contains_key(ja) {
        return;
    }
    shown().write().unwrap_or_else(PoisonError::into_inner).entry(ja.to_string()).or_insert_with(|| en.to_string());
}

/// The English of text shown in the UI language: automation labels are English in every language
/// (`crate::automation::Registry::add`), so agents read the same labels whatever the user chose.
/// Covers text that came from [`t`] or [`tr`], alone or put together from such parts
/// (`再生 (Space)`). Text that is not wholly made of them (a name the user typed) is returned
/// unchanged, never half translated.
pub fn english_of(label: &str) -> Cow<'_, str> {
    if label.is_ascii() {
        return label.into();
    }
    let map = shown().read().unwrap_or_else(PoisonError::into_inner);
    if let Some(en) = map.get(label) {
        return en.clone().into();
    }
    // composed labels are worked out once per label and vocabulary (this runs for every element
    // of every frame)
    static COMPOSED: OnceLock<RwLock<(usize, HashMap<String, Option<String>>)>> = OnceLock::new();
    let cache = COMPOSED.get_or_init(Default::default);
    {
        let c = cache.read().unwrap_or_else(PoisonError::into_inner);
        if c.0 == map.len()
            && let Some(known) = c.1.get(label)
        {
            return known.clone().map_or(label.into(), Cow::Owned);
        }
    }
    let en = compose_english(&map, label);
    let mut c = cache.write().unwrap_or_else(PoisonError::into_inner);
    if c.0 != map.len() || c.1.len() >= COMPOSED_MAX {
        *c = (map.len(), HashMap::new());
    }
    c.1.insert(label.to_string(), en.clone());
    en.map_or(label.into(), Cow::Owned)
}

/// Labels remembered by [`english_of`] before it starts over.
const COMPOSED_MAX: usize = 8192;

/// `label` in English when all of it is known text and plain ASCII, else None.
fn compose_english(map: &HashMap<String, String>, label: &str) -> Option<String> {
    // parts between separators: `Ctrl+Down (プログラム), Ctrl+Down (プロパティ)`
    let mut out = String::with_capacity(label.len());
    let mut rest = label;
    while !rest.is_empty() {
        let end = rest.find(PART_SEPARATORS).unwrap_or(rest.len());
        let (part, tail) = rest.split_at(end);
        out.push_str(map.get(part).map_or(part, String::as_str));
        let sep = tail.chars().next().map_or(0, char::len_utf8);
        let (sep, tail) = tail.split_at(sep);
        out.push_str(sep);
        rest = tail;
    }
    if out.is_ascii() {
        return Some(out);
    }
    // parts that hold a separator themselves (`1 フレーム戻る / Undo`): the longest known text at
    // each position
    let mut out = String::with_capacity(label.len());
    let mut rest = label;
    while let Some(c) = rest.chars().next() {
        match map.iter().filter(|(ja, _)| rest.starts_with(ja.as_str())).max_by_key(|(ja, _)| ja.len()) {
            Some((ja, en)) => {
                out.push_str(en);
                rest = rest.get(ja.len()..).unwrap_or_default();
            }
            None => {
                out.push(c);
                rest = rest.get(c.len_utf8()..).unwrap_or_default();
            }
        }
    }
    out.is_ascii().then_some(out)
}

/// What separates the parts of a composed label.
const PART_SEPARATORS: [char; 8] = [' ', '(', ')', ',', ':', '…', '/', '·'];

/// [`format!`] with an English and a Japanese format string and one set of arguments:
/// `tf!("Queue ({n})", "キュー ({n})")`.
#[macro_export]
macro_rules! tf {
    ($en:literal, $ja:literal $(, $($arg:tt)*)?) => {
        if $crate::i18n::is_japanese() { format!($ja $(, $($arg)*)?) } else { format!($en $(, $($arg)*)?) }
    };
}

/// Translate English text to the UI language; text the dictionary does not know is returned as it is.
pub fn tr(s: &str) -> &str {
    if !is_japanese() {
        return s;
    }
    let ja = tr_ja(s);
    remember(s, ja);
    ja
}

fn tr_ja(s: &str) -> &str {
    match s {
        // --- Top-level Menus ---
        "File" => "ファイル",
        "Edit" => "編集",
        "Clip" => "クリップ",
        "Sequence" => "シーケンス",
        "Markers" => "マーカー",
        "Graphics and Titles" => "グラフィックとタイトル",
        "View" => "表示",
        "Window" => "ウィンドウ",
        "Help" => "ヘルプ",

        // --- Common Submenus ---
        "New" => "新規",
        "Open Recent" => "最近使用したファイルを開く",
        "Close" => "閉じる",
        "Export" => "書き出し",
        "Preferences" => "環境設定",
        "Playback Resolution" => "再生解像度",
        "Paused Resolution" => "一時停止解像度",
        "Display Mode" => "表示モード",
        "Magnification" => "ズーム",
        "Guide Templates" => "ガイドテンプレート",
        "Appearance" => "アピアランス",
        "Workspaces" => "ワークスペース",
        "Label" => "ラベル",
        "New Layer" => "新規レイヤー",
        "Video Options" => "ビデオオプション",
        "Audio Options" => "オーディオオプション",
        "Get Media File Properties for" => "メディアファイルプロパティの取得",
        "Project Settings" => "プロジェクト設定",

        // --- File Menu Commands ---
        "Project…" => "プロジェクト…",
        "Demo Project" => "デモプロジェクト",
        "Sequence…" => "シーケンス…",
        "Bin" => "ビン",
        "Adjustment Layer…" => "調整レイヤー…",
        "Bars and Tone…" => "カラーバーとトーン…",
        "Black Video…" => "ブラックビデオ…",
        "Color Matte…" => "カラーマット…",
        "Animated Chart…" => "アニメーションチャート…",
        "Generate Narration…" => "ナレーションを生成…",
        "Add Narration Credit Roll" => "ナレーションのエンドロールを追加",
        "Export Narration Credits" => "ナレーションのクレジットを書き出し",
        "Edit Chart…" => "チャートを編集…",
        "Chart" => "チャート",
        "Universal Counting Leader…" => "万国規格カウントダウンリーダー…",
        "Transparent Video…" => "透明ビデオ…",
        "Open Project…" => "プロジェクトを開く…",
        "Close Project" => "プロジェクトを閉じる",
        "Save" => "保存",
        "Save As…" => "別名で保存…",
        "Save a Copy…" => "コピーを保存…",
        "Save All" => "すべて保存",
        "Revert" => "復帰",
        "Import…" => "読み込み…",
        "Import from Media Browser" => "メディアブラウザーから読み込み",
        "Import Image Sequence…" => "連番画像を読み込み…",
        "Link Media…" => "メディアをリンク…",
        "Make Offline…" => "オフラインにする…",
        "Create Proxies…" => "プロキシを作成…",
        "Attach Proxies…" => "プロキシを添付…",
        "Reconnect Full Resolution Media…" => "フル解像度メディアを再接続…",
        "Project Manager…" => "プロジェクトマネージャー…",
        "Exit" => "終了",
        "Quit FilmCraft" => "FilmCraft を終了",

        // --- Edit Menu Commands ---
        "Undo" => "元に戻す",
        "Redo" => "やり直し",
        "Cut" => "カット",
        "Copy" => "コピー",
        "Paste" => "ペースト",
        "Paste Insert" => "インサートペースト",
        "Paste Attributes…" => "属性をペースト…",
        "Remove Attributes…" => "属性を削除…",
        "Clear" => "消去",
        "Ripple Delete" => "リップル削除",
        "Duplicate" => "複製",
        "Select All" => "すべてを選択",
        "Deselect All" => "選択を解除",
        "Find…" => "検索…",
        "Find Next" => "次を検索",
        "Edit Original" => "オリジナルを編集",
        "Keyboard Shortcuts…" => "キーボードショートカット…",

        // --- Clip Menu Commands ---
        "Rename…" => "名前を変更…",
        "Make Subclip…" => "サブクリップを作成…",
        "Edit Subclip…" => "サブクリップを編集…",
        "Modify" => "変更",
        "Audio Channels…" => "オーディオチャンネル…",
        "Timecode…" => "タイムコード…",
        "Interpret Footage…" => "フッテージの変換…",
        "Audio Gain…" => "オーディオゲイン…",
        "Speed/Duration…" => "速度・デュレーション…",
        "Replace Footage…" => "フッテージを置き換え…",
        "Render and Replace…" => "レンダリングして置き換え…",
        "Restore Unrendered" => "未レンダリングに戻す",
        "Enable" => "有効",
        "Link" => "リンク",
        "Unlink" => "リンク解除",
        "Group" => "グループ化",
        "Ungroup" => "グループ解除",
        "Synchronize…" => "同期…",
        "Nest…" => "ネスト…",
        "Scale to Frame Size" => "フレームサイズに合わせてスケーリング",
        "Set to Frame Size" => "フレームサイズに合わせる",
        "Frame Hold Options…" => "フレーム保持オプション…",
        "Add Frame Hold" => "フレーム保持を追加",
        "Insert Frame Hold Segment" => "フレーム保持セグメントを挿入",
        "Field Options…" => "フィールドオプション…",
        "Time Remapping" => "タイムリマップ",
        "Generate Audio Waveform" => "オーディオ波形を生成",
        "Scene Edit Detection…" => "シーン編集の検出…",
        "Automate to Sequence…" => "シーケンスへオートメーション…",
        "Automate To Sequence" => "シーケンスへオートメーション",

        // --- Sequence Menu Commands ---
        "Sequence Settings…" => "シーケンス設定…",
        "Render In to Out" => "インからアウトまでをレンダリング",
        "Render Effects In to Out" => "インからアウトまでエフェクトをレンダリング",
        "Render Selection" => "選択範囲をレンダリング",
        "Delete Render Files" => "レンダリングファイルを削除",
        "Delete Render Files In to Out" => "インからアウトのレンダリングファイルを削除",
        "Render Audio" => "オーディオをレンダリング",
        "Match Frame" => "マッチフレーム",
        "Reverse Match Frame" => "リバースマッチフレーム",
        "Apply Video Transition" => "ビデオトランジションを適用",
        "Apply Audio Transition" => "オーディオトランジションを適用",
        "Lift" => "リフト",
        "Extract" => "抽出",
        "Delete Tracks…" => "トラックを削除…",
        "Normalize Mix Track…" => "ミックストラックをノーマライズ…",
        "Remove Silence…" => "無音部分を削除…",
        "Remove Silence" => "無音部分を削除",
        "Auto Switch by Speaker…" => "話者に合わせて自動切り替え…",
        "Auto Switch by Speaker" => "話者に合わせて自動切り替え",
        "Make Vertical Version…" => "縦型バージョンを作成…",
        "Make Vertical Version" => "縦型バージョンを作成",
        "Make Short Video…" => "ショート動画を作成…",
        "Auto Edit…" => "自動編集…",
        "Add End Screen" => "終了画面を追加",
        "Make Cover Image…" => "カバー画像を作成…",
        "Zoom Jump Cuts…" => "ジャンプカットをズーム…",
        "Add Chapters Automatically…" => "チャプターを自動で追加…",
        "Make Highlight Short…" => "見どころショートを作成…",
        "Make Several Shorts…" => "ショートをまとめて作成…",
        "Add Opening Hook…" => "冒頭フックを追加…",
        "Add B-roll Automatically…" => "B ロールを自動で追加…",
        "Add Reaction Effects…" => "リアクション演出を追加…",
        "Make Thumbnail Candidates…" => "サムネイル候補を作成…",
        "Export for Platforms…" => "各サイト向けに書き出す…",
        "Write Video Description…" => "動画の説明文を作成…",
        "Caption Colours by Speaker…" => "話者ごとに字幕の色を分ける…",
        "Auto Edit Styles" => "自動編集のスタイル",
        "Capture Times" => "撮影日時",
        "Make Short Video" => "ショート動画を作成",
        "Copy YouTube Chapters" => "YouTube 用チャプターをコピー",
        "Add Beat Markers" => "ビートにマーカーを追加",
        "Cut to the Beat" => "カットをビートに合わせる",
        "Create English Captions…" => "英語字幕を作成…",
        "Create English Captions" => "英語字幕を作成",
        "Apply Text Style" => "テキストスタイルを適用",
        "Ruby (Furigana)" => "ルビ (ふりがな)",
        "Subtitle: White, Black Outline" => "字幕: 白文字・黒フチ",
        "Subtitle: Yellow, Black Outline" => "字幕: 黄文字・黒フチ",
        "Double Outline: White on Red" => "袋文字: 白・赤フチ",
        "Double Outline: White on Blue" => "袋文字: 白・青フチ",
        "Double Outline: Pink, White, Black" => "袋文字: ピンク・白・黒",
        "Band: White on Navy" => "帯: 白文字・紺",
        "Soft Shadow" => "ソフトシャドウ",
        "Glow: Cyan" => "グロー: シアン",
        "Censor Area (Mosaic / Blur)…" => "範囲を隠す (モザイク / ぼかし)…",
        "Censor Area" => "範囲を隠す",
        "Simplify Sequence…" => "シーケンスを簡略化…",
        "Transcribe Sequence…" => "シーケンスを文字起こし…",
        "Join Through Edits" => "スルー編集を結合",

        // --- Markers Menu Commands ---
        "Mark In" => "インをマーク",
        "Mark Out" => "アウトをマーク",
        "Mark Clip" => "クリップをマーク",
        "Mark Selection" => "選択範囲をマーク",
        "Go to In" => "インへ移動",
        "Go to Out" => "アウトへ移動",
        "Clear In and Out" => "インとアウトを消去",
        "Clear In" => "インを消去",
        "Clear Out" => "アウトを消去",
        "Add Marker" => "マーカーを追加",
        "Go to Next Marker" => "次のマーカーへ移動",
        "Go to Previous Marker" => "前のマーカーへ移動",
        "Clear Selected Marker" => "選択したマーカーを消去",
        "Clear All Markers" => "すべてのマーカーを消去",
        "Flash Cue Marker…" => "フラッシュキューマーカー…",

        // --- Graphics and Titles Menu Commands ---
        "Text" => "テキスト",
        "Vertical Text" => "縦書きテキスト",
        "Rectangle" => "長方形",
        "Ellipse" => "楕円形",
        "From File…" => "ファイルから…",
        "Upgrade Legacy Title" => "レガシータイトルをアップグレード",
        "Export as Motion Graphics Template…" => "モーショングラフィックステンプレートとして書き出し…",
        "Install Motion Graphics Template…" => "モーショングラフィックステンプレートをインストール…",

        // --- View Menu Commands ---
        "Zoom In" => "ズームイン",
        "Zoom Out" => "ズームアウト",
        "Zoom to Sequence" => "シーケンス全体を表示",
        "Full" => "フル画質",
        "1/2" => "1/2",
        "1/4" => "1/4",
        "1/8" => "1/8",
        "1/16" => "1/16",
        "High Quality Playback" => "高品質再生",
        "Composite Video" => "コンポジットビデオ",
        "Alpha" => "アルファ",
        "Red" => "赤",
        "Green" => "緑",
        "Blue" => "青",
        "Multi-Camera" => "マルチカメラ",
        "Audio Waveform" => "オーディオ波形",
        "Comparison View" => "比較表示",
        "Video and Audio Waveform Split" => "ビデオとオーディオ波形を分割",
        "Fit" => "全体表示",
        "Show Rulers" => "定規を表示",
        "Show Guides" => "ガイドを表示",
        "Lock Guides" => "ガイドをロック",
        "Add Guide…" => "ガイドを追加…",
        "Clear Guides" => "ガイドを消去",
        "Snap in Program Monitor" => "プログラムモニターでスナップ",
        "Safe Margins" => "セーフマージン",
        "Save Guides as Template…" => "ガイドをテンプレートとして保存…",
        "Manage Guides…" => "ガイドの管理…",
        "Apply Guide Template" => "ガイドテンプレートを適用",
        "Delete Guide Template" => "ガイドテンプレートを削除",
        "Set Comparison Reference" => "比較参照を設定",
        "Dynamic Audio Waveforms" => "ダイナミックオーディオ波形",
        "Multi-Camera View" => "マルチカメラ表示",
        "Multi-Camera Record On/Off Toggle" => "マルチカメラ録音・録画切り替え",
        "Edit Cameras…" => "カメラを編集…",
        "Darkest" => "最も暗い",
        "Medium" => "中低明度",
        "Light" => "明るい",

        // --- Help Menu Commands ---
        "Join the ArtCraft Discord…" => "ArtCraft Discord に参加…",
        "ArtCraft Website" => "ArtCraft 公式サイト",
        "FilmCraft on getartcraft.com" => "FilmCraft 公式ページ",
        "FilmCraft on GitHub" => "GitHub リポジトリ",
        "Report an Issue…" => "問題を報告…",
        "Reveal Log Files…" => "ログファイルを表示…",
        "System Compatibility Report…" => "システム互換性レポート…",
        "About FilmCraft" => "FilmCraft について",

        // --- Workspaces ---
        "Editing" => "編集",
        "Assembly" => "アセンブリ",
        "Color" => "カラー",
        "Effects" => "エフェクト",
        "Audio" => "オーディオ",
        "Captions and Graphics" => "キャプションとグラフィック",
        "Captions & Graphics" => "キャプションとグラフィック",
        "Learning" => "学習",
        "Review" => "レビュー",
        "All Panels" => "すべてのパネル",
        "Reset to Saved Layout" => "保存したレイアウトにリセット",

        // --- Panels ---
        "Project" => "プロジェクト",
        "Media Browser" => "メディアブラウザー",
        "Libraries" => "ライブラリ",
        "Info" => "情報",
        "History" => "ヒストリー",
        "Source" => "ソース",
        "Effect Controls" => "エフェクトコントロール",
        "Audio Clip Mixer" => "オーディオクリップミキサー",
        "Metadata" => "メタデータ",
        "Program" => "プログラム",
        "Timeline" => "タイムライン",
        "Tools" => "ツール",
        "Audio Meters" => "オーディオメーター",
        "Audio Track Mixer" => "オーディオトラックミキサー",
        "Lumetri Color" => "Lumetri カラー",
        "Lumetri Scopes" => "Lumetri スコープ",
        "Essential Graphics" => "エッセンシャルグラフィックス",
        "Essential Sound" => "エッセンシャルサウンド",
        "Properties" => "プロパティ",
        "Events" => "イベント",
        "Progress" => "進行状況",
        "Reference Monitor" => "リファレンスモニター",
        "Timecode" => "タイムコード",

        // --- Tools ---
        "Selection Tool" => "選択ツール",
        "Track Select Forward Tool" => "前方選択ツール",
        "Track Select Backward Tool" => "後方選択ツール",
        "Ripple Edit Tool" => "リップル編集ツール",
        "Rolling Edit Tool" => "ローリング編集ツール",
        "Rate Stretch Tool" => "レート調整ツール",
        "Remix Tool" => "リミックスツール",
        "Razor Tool" => "レーザーツール",
        "Slip Tool" => "スリップツール",
        "Slide Tool" => "スライドツール",
        "Pen Tool" => "ペンツール",
        "Rectangle Tool" => "長方形ツール",
        "Ellipse Tool" => "楕円形ツール",
        "Hand Tool" => "手のひらツール",
        "Zoom Tool" => "ズームツール",
        "Type Tool" => "文字ツール",

        // --- Playback / Transport ---
        "Play/Stop" => "再生/停止",
        "Shuttle Right" => "右シャトル (高速再生)",
        "Shuttle Stop" => "シャトル停止",
        "Shuttle Left" => "左シャトル (逆再生)",
        "Shuttle Slow Right" => "スロー再生",
        "Shuttle Slow Left" => "スロー逆再生",
        "Play Around" => "周辺を再生",
        "Play In to Out" => "インからアウトまで再生",
        "Loop" => "ループ再生",

        // --- Settings / Preferences Categories ---
        "General" => "一般",
        "Auto Save" => "自動保存",
        "Labels" => "ラベル",
        "Media" => "メディア",
        "Media Analysis & Transcription" => "メディア分析と文字起こし",
        "Media Cache" => "メディアキャッシュ",
        "Memory" => "メモリ",
        "Narration" => "ナレーション",
        "Playback" => "再生",
        "Plugins" => "プラグイン",
        "Trim" => "トリム",

        // --- Common Dialogs & Actions ---
        "(no sequences)" => "(シーケンスがありません)",
        "(no clips)" => "(クリップがありません)",
        "(no clip selected)" => "(クリップが選択されていません)",
        "(no sequence)" => "(シーケンスがありません)",
        "(empty)" => "(空)",
        "Cancel" => "キャンセル",
        "OK" => "OK",
        "Apply" => "適用",
        "Reset…" => "初期化…",
        "Reset" => "初期化",
        "Save Preset…" => "プリセットを保存…",
        "Delete" => "削除",
        "Yes" => "はい",
        "No" => "いいえ",
        "Discard" => "破棄",
        "Recover" => "復元",
        "Not Now" => "後で",
        "Search" => "検索",
        "Search effects" => "エフェクトを検索",
        "Find" => "検索",
        "New Item" => "新規項目",
        "New Bin" => "新規ビン",
        "Clear (Delete)" => "消去 (Delete)",
        "Sort Icons" => "アイコンを並べ替え",
        "List View" => "リスト表示",
        "Icon View" => "アイコン表示",
        "Freeform View" => "フリーフォーム表示",
        "Up one level" => "1つ上の階層へ",
        "Button Editor" => "ボタンエディター",
        "Toggle Proxies" => "プロキシの切り替え",
        "Export Frame" => "フレームを書き出し",
        "Export Frame (Shift+E)" => "フレームを書き出し (Shift+E)",

        // --- Effect Categories & Effects ---
        "Presets" => "プリセット",
        "Lumetri Presets" => "Lumetri プリセット",
        "Video Effects" => "ビデオエフェクト",
        "Audio Effects" => "オーディオエフェクト",
        "Video Transitions" => "ビデオトランジション",
        "Audio Transitions" => "オーディオトランジション",
        "Legacy" => "レガシー",
        "Motion" => "モーション",
        "Opacity" => "不透明度",
        "Volume" => "ボリューム",
        "Channel Volume" => "チャンネルボリューム",
        "Panner" => "パン",
        "Position" => "位置",
        "Scale" => "スケール",
        "Scale Width" => "幅を拡大縮小",
        "Uniform Scale" => "縦横比を固定",
        "Rotation" => "回転",
        "Anchor Point" => "アンカーポイント",
        "Anti-flicker Filter" => "アンチフリッカーフィルター",
        "Blend Mode" => "描画モード",
        "Reset Effect" => "エフェクトをリセット",

        // Default: return itself
        // --- Commands (shortcut editor, menus, command search) ---
        "Sequence From Clip" => "クリップからシーケンスを作成",
        "Bin From Selection" => "選択項目からビンを作成",
        "Search Bin" => "検索ビン",
        "Offline File…" => "オフラインファイル…",
        "Close All Projects" => "すべてのプロジェクトを閉じる",
        "Close All Other Projects" => "他のプロジェクトをすべて閉じる",
        "Save as Template…" => "テンプレートとして保存…",
        "Recover Unsaved Changes…" => "未保存の変更を復元…",
        "Discard Unsaved Changes" => "未保存の変更を破棄",
        "Auto Save Now" => "今すぐ自動保存",
        "Select All Matching" => "一致するものをすべて選択",
        "Select Label Group" => "ラベルグループを選択",
        "Violet" => "バイオレット",
        "Iris" => "アイリス",
        "Caribbean" => "カリビアン",
        "Lavender" => "ラベンダー",
        "Cerulean" => "セルリアン",
        "Forest" => "フォレスト",
        "Rose" => "ローズ",
        "Mango" => "マンゴー",
        "Purple" => "パープル",
        "Teal" => "ティール",
        "Magenta" => "マゼンタ",
        "Tan" => "タン",
        "Brown" => "ブラウン",
        "Yellow" => "イエロー",
        "Remove Unused" => "未使用項目を削除",
        "Consolidate Duplicates" => "重複を統合",
        "Edit Offline…" => "オフラインを編集…",
        "Frame Sampling" => "フレームサンプリング",
        "Frame Blending" => "フレームブレンド",
        "Optical Flow" => "オプティカルフロー",
        "Fit to frame" => "フレームに合わせる",
        "Fill frame" => "フレームを埋める",
        "Breakout to Mono" => "モノラルに分割",
        "Extract Audio" => "オーディオを抽出",
        "Close Sequence" => "シーケンスを閉じる",
        "Add Edit" => "編集点を追加",
        "Add Edit to All Tracks" => "すべてのトラックに編集点を追加",
        "Trim Edit" => "編集点をトリム",
        "Trimming" => "トリミング",
        "Apply Default Transitions to Selection" => "選択項目にデフォルトのトランジションを適用",
        "Next in Sequence" => "シーケンス内の次へ",
        "Previous in Sequence" => "シーケンス内の前へ",
        "Next in Track" => "トラック内の次へ",
        "Previous in Track" => "トラック内の前へ",
        "Snap in Timeline" => "タイムラインでスナップ",
        "Linked Selection" => "リンクされた選択",
        "Selection Follows Playhead" => "選択を再生ヘッドに追従",
        "Show Through Edits" => "スルー編集点を表示",
        "Make Subsequence" => "サブシーケンスを作成",
        "Add Tracks…" => "トラックを追加…",
        "Color Management…" => "カラーマネジメント…",
        "Add Audio Submix Track" => "オーディオサブミックストラックを追加",
        "Add Range Marker" => "範囲マーカーを追加",
        "Add Range Marker to In and Out" => "インからアウトに範囲マーカーを追加",
        "Clear Markers" => "マーカーを消去",
        "Show All Marker Colors" => "すべてのマーカーカラーを表示",
        "Add Chapter Marker…" => "チャプターマーカーを追加…",
        "Add Flash Cue Marker…" => "Flash キューマーカーを追加…",
        "Ripple Sequence Markers" => "シーケンスマーカーをリップル",
        "Copy Paste Includes Sequence Markers" => "コピー＆ペーストにシーケンスマーカーを含める",
        "Step Forward One Frame" => "1 フレーム進む",
        "Navigation" => "ナビゲーション",
        "Step Back One Frame" => "1 フレーム戻る",
        "Step Forward Five Frames" => "5 フレーム進む",
        "Step Back Five Frames" => "5 フレーム戻る",
        "Go to Next Edit Point" => "次の編集点へ移動",
        "Go to Previous Edit Point" => "前の編集点へ移動",
        "Go to Sequence Start" => "シーケンスの先頭へ移動",
        "Go to Sequence End" => "シーケンスの末尾へ移動",
        "Open in Source Monitor" => "ソースモニターで開く",
        "Insert" => "インサート",
        "Overwrite" => "上書き",
        "From Source Monitor" => "ソースモニターから",
        "From Source Monitor, Match Frame" => "ソースモニターから(マッチフレーム)",
        "From Bin" => "ビンから",
        "Restore Captions from Source Clip" => "ソースクリップからキャプションを復元",
        "Update Metadata…" => "メタデータを更新…",
        "Clear Edit Point Selection" => "編集点の選択を解除",
        "Toggle Trim Type" => "トリムの種類を切り替え",
        "Trim Backward" => "後方にトリム",
        "Trim Forward" => "前方にトリム",
        "Trim Backward Many" => "後方に大きくトリム",
        "Trim Forward Many" => "前方に大きくトリム",
        "Dynamic Trim Stop" => "ダイナミックトリムを停止",
        "Cancel Dynamic Trim" => "ダイナミックトリムをキャンセル",
        "Extend Selected Edit to Playhead" => "選択した編集点を再生ヘッドまで拡張",
        "Ripple Trim Previous Edit to Playhead" => "前の編集点を再生ヘッドまでリップルトリム",
        "Ripple Trim Next Edit to Playhead" => "次の編集点を再生ヘッドまでリップルトリム",
        "Trim Previous Edit to Playhead" => "前の編集点を再生ヘッドまでトリム",
        "Trim Next Edit to Playhead" => "次の編集点を再生ヘッドまでトリム",
        "Add New Caption Track…" => "新規キャプショントラックを追加…",
        "Captions" => "キャプション",
        "Add Caption at Playhead" => "再生ヘッド位置にキャプションを追加",
        "Split Caption" => "キャプションを分割",
        "Merge Captions" => "キャプションを結合",
        "Edit Caption Text" => "キャプションのテキストを編集",
        "Delete Captions" => "キャプションを削除",
        "Go to Next Caption Segment" => "次のキャプションセグメントへ移動",
        "Go to Previous Caption Segment" => "前のキャプションセグメントへ移動",
        "Show All Caption Tracks" => "すべてのキャプショントラックを表示",
        "Show Active Caption Tracks Only" => "アクティブなキャプショントラックのみ表示",
        "Hide All Caption Tracks" => "すべてのキャプショントラックを隠す",
        "Delete Media Cache Files" => "メディアキャッシュファイルを削除",
        "MediaCache" => "メディアキャッシュ",
        "Write Automation" => "オートメーションを書き込み",
        "Mixer" => "ミキサー",
        "Flatten" => "統合",
        "Stop Multi-Camera Recording" => "マルチカメラ記録を停止",
        "Multicam" => "マルチカメラ",
        "Multi-Camera Audio Follows Video" => "マルチカメラのオーディオをビデオに追従",
        "Next Multi-Camera Page" => "次のマルチカメラページ",
        "Previous Multi-Camera Page" => "前のマルチカメラページ",
        "Multi-Camera Selection Top Down" => "マルチカメラの選択を上から順に",
        "Show Multi-Camera Preview Monitor" => "マルチカメラプレビューモニターを表示",
        "Auto-Adjust Multi-Camera Playback Quality" => "マルチカメラの再生品質を自動調整",
        "Transmit Multi-Camera View" => "マルチカメラビューを送信",
        "Select Camera 1" => "カメラ 1 を選択",
        "Cut to Camera 1" => "カメラ 1 にカット",
        "Select Camera 2" => "カメラ 2 を選択",
        "Cut to Camera 2" => "カメラ 2 にカット",
        "Select Camera 3" => "カメラ 3 を選択",
        "Cut to Camera 3" => "カメラ 3 にカット",
        "Select Camera 4" => "カメラ 4 を選択",
        "Cut to Camera 4" => "カメラ 4 にカット",
        "Select Camera 5" => "カメラ 5 を選択",
        "Cut to Camera 5" => "カメラ 5 にカット",
        "Select Camera 6" => "カメラ 6 を選択",
        "Cut to Camera 6" => "カメラ 6 にカット",
        "Select Camera 7" => "カメラ 7 を選択",
        "Cut to Camera 7" => "カメラ 7 にカット",
        "Select Camera 8" => "カメラ 8 を選択",
        "Cut to Camera 8" => "カメラ 8 にカット",
        "Select Camera 9" => "カメラ 9 を選択",
        "Cut to Camera 9" => "カメラ 9 にカット",
        "Clear Audio Type" => "オーディオタイプを消去",
        "EssentialSound" => "エッセンシャルサウンド",
        "Auto-Match Loudness" => "ラウドネスを自動一致",
        "Generate Ducking Keyframes" => "ダッキングのキーフレームを生成",
        "Set Input LUT" => "入力 LUT を設定",
        "Set Creative Look" => "クリエイティブ Look を設定",
        "Apply Match" => "一致を適用",
        "Delete Graphic Layer" => "グラフィックレイヤーを削除",
        "Graphics" => "グラフィック",
        "Polygon" => "多角形",
        "Left" => "左",
        "Center Horizontally" => "水平方向中央",
        "Right" => "右",
        "Top" => "上",
        "Center Vertically" => "垂直方向中央",
        "Bottom" => "下",
        "Distribute Vertically" => "垂直方向に分布",
        "Distribute Space Vertically" => "垂直方向に等間隔で分布",
        "Distribute Horizontally" => "水平方向に分布",
        "Distribute Space Horizontally" => "水平方向に等間隔で分布",
        "Bring to Front" => "最前面へ",
        "Bring Forward" => "前面へ",
        "Send Backward" => "背面へ",
        "Send to Back" => "最背面へ",
        "Select Next Graphic" => "次のグラフィックを選択",
        "Select Previous Graphic" => "前のグラフィックを選択",
        "Select Next Layer" => "次のレイヤーを選択",
        "Select Previous Layer" => "前のレイヤーを選択",
        "Reset Duration" => "デュレーションをリセット",
        "Upgrade to Source Graphic" => "ソースグラフィックにアップグレード",
        "Replace Fonts in Projects…" => "プロジェクト内のフォントを置換…",
        "Detach Proxies" => "プロキシの関連付けを解除",
        "General…" => "一般…",
        "Scratch Disks…" => "スクラッチディスク…",
        "Ingest Settings…" => "インジェスト設定…",
        "Delete Mask" => "マスクを削除",
        "Masks" => "マスク",
        "Change Mask" => "マスクを変更",
        "Track Selected Mask" => "選択したマスクをトラッキング",
        "Start Export Queue" => "書き出しキューを開始",
        "Stop Export Queue" => "書き出しキューを停止",
        "Cancel Queued Export" => "キュー内の書き出しをキャンセル",
        "Clear Finished Exports" => "完了した書き出しを消去",
        "Transcribe…" => "文字起こし…",
        "Delete Transcript" => "文字起こしを削除",
        "Download Speech Model" => "音声モデルをダウンロード",
        "Transcript" => "文字起こし",
        "Remove Pauses" => "無音区間を削除",
        "Remove Filler Words" => "フィラーワードを削除",
        "Find Repeats" => "言い直しを検出",
        "Remove Repeats" => "言い直しを削除",
        "Create Captions from Transcript…" => "文字起こしからキャプションを作成…",
        "Clear All Events" => "すべてのイベントを消去",
        "Enable Remix" => "リミックスを有効にする",
        "Remix Properties…" => "リミックスのプロパティ…",
        "Revert Remix" => "リミックスを元に戻す",
        "Remix" => "リミックス",
        "Voice-Over Record Settings" => "ボイスオーバー録音設定",
        "Start Voice-over Recording" => "ボイスオーバー録音を開始",
        "Sync Voice-over Capture" => "ボイスオーバー録音を同期",
        "Stop Voice-over Recording" => "ボイスオーバー録音を停止",
        "Go to Next Edit Point on Any Track" => "任意のトラックの次の編集点へ移動",
        "Go to Previous Edit Point on Any Track" => "任意のトラックの前の編集点へ移動",
        "Go to Selected Clip Start" => "選択したクリップの先頭へ移動",
        "Go to Selected Clip End" => "選択したクリップの末尾へ移動",
        "Reveal Nested Sequence" => "ネストされたシーケンスを表示",
        "Select Clip at Playhead" => "再生ヘッド位置のクリップを選択",
        "Select Next Clip" => "次のクリップを選択",
        "Select Previous Clip" => "前のクリップを選択",
        "Extend Previous Edit To Playhead" => "前の編集点を再生ヘッドまで拡張",
        "Extend Next Edit To Playhead" => "次の編集点を再生ヘッドまで拡張",
        "Nudge Clip Selection Left One Frame" => "選択クリップを左へ 1 フレーム移動",
        "Nudge Clip Selection Right One Frame" => "選択クリップを右へ 1 フレーム移動",
        "Nudge Clip Selection Left Five Frames" => "選択クリップを左へ 5 フレーム移動",
        "Nudge Clip Selection Right Five Frames" => "選択クリップを右へ 5 フレーム移動",
        "Nudge Clip Selection Up" => "選択クリップを上へ移動",
        "Nudge Clip Selection Down" => "選択クリップを下へ移動",
        "Slip Clip Selection Left One Frame" => "選択クリップを左へ 1 フレームスリップ",
        "Slip Clip Selection Right One Frame" => "選択クリップを右へ 1 フレームスリップ",
        "Slip Clip Selection Left Five Frames" => "選択クリップを左へ 5 フレームスリップ",
        "Slip Clip Selection Right Five Frames" => "選択クリップを右へ 5 フレームスリップ",
        "Slide Clip Selection Left One Frame" => "選択クリップを左へ 1 フレームスライド",
        "Slide Clip Selection Right One Frame" => "選択クリップを右へ 1 フレームスライド",
        "Slide Clip Selection Left Five Frames" => "選択クリップを左へ 5 フレームスライド",
        "Slide Clip Selection Right Five Frames" => "選択クリップを右へ 5 フレームスライド",
        "Toggle All Video Targets" => "すべてのビデオターゲットを切り替え",
        "Toggle All Audio Targets" => "すべてのオーディオターゲットを切り替え",
        "Toggle All Source Video" => "すべてのソースビデオを切り替え",
        "Toggle All Source Audio" => "すべてのソースオーディオを切り替え",
        "Move All Video Targets Up" => "すべてのビデオターゲットを上へ移動",
        "Move All Video Targets Down" => "すべてのビデオターゲットを下へ移動",
        "Move All Audio Targets Up" => "すべてのオーディオターゲットを上へ移動",
        "Move All Audio Targets Down" => "すべてのオーディオターゲットを下へ移動",
        "Toggle Mute for All Targeted Audio Tracks" => "ターゲットのオーディオトラックすべてのミュートを切り替え",
        "Toggle Solo for All Targeted Audio Tracks" => "ターゲットのオーディオトラックすべてのソロを切り替え",
        "Toggle Track Output for All Targeted Video Tracks" => "ターゲットのビデオトラックすべての出力を切り替え",
        "Increase Clip Volume" => "クリップのボリュームを上げる",
        "Decrease Clip Volume" => "クリップのボリュームを下げる",
        "Increase Clip Volume Many" => "クリップのボリュームを大きく上げる",
        "Decrease Clip Volume Many" => "クリップのボリュームを大きく下げる",
        "Nudge Volume +1dB" => "ボリュームを +1dB",
        "Nudge Volume +3dB" => "ボリュームを +3dB",
        "Nudge Volume -1dB" => "ボリュームを -1dB",
        "Nudge Volume -3dB" => "ボリュームを -3dB",
        "Toggle Audio During Scrubbing" => "スクラブ中のオーディオを切り替え",
        "Increase Font Size by One Unit" => "フォントサイズを 1 単位大きく",
        "Decrease Font Size by One Unit" => "フォントサイズを 1 単位小さく",
        "Increase Font Size by Five Units" => "フォントサイズを 5 単位大きく",
        "Decrease Font Size by Five Units" => "フォントサイズを 5 単位小さく",
        "Increase Leading by One Unit" => "行送りを 1 単位大きく",
        "Decrease Leading by One Unit" => "行送りを 1 単位小さく",
        "Increase Leading by Five Units" => "行送りを 5 単位大きく",
        "Decrease Leading by Five Units" => "行送りを 5 単位小さく",
        "Left align text" => "テキストを左揃え",
        "Center align text" => "テキストを中央揃え",
        "Right align text" => "テキストを右揃え",
        "Nudge Selected Object to left by one" => "選択オブジェクトを左へ 1 移動",
        "Nudge Selected Object to right by one" => "選択オブジェクトを右へ 1 移動",
        "Nudge Selected Object up by one" => "選択オブジェクトを上へ 1 移動",
        "Nudge Selected Object down by one" => "選択オブジェクトを下へ 1 移動",
        "Nudge Selected Object to left by five" => "選択オブジェクトを左へ 5 移動",
        "Nudge Selected Object to right by five" => "選択オブジェクトを右へ 5 移動",
        "Nudge Selected Object up by five" => "選択オブジェクトを上へ 5 移動",
        "Nudge Selected Object down by five" => "選択オブジェクトを下へ 5 移動",
        "Set Poster Frame" => "ポスターフレームを設定",
        "Clear Poster Frame" => "ポスターフレームを消去",
        "Toggle Target Video 1" => "ビデオ 1 のターゲットを切り替え",
        "Toggle Target Video 2" => "ビデオ 2 のターゲットを切り替え",
        "Toggle Target Video 3" => "ビデオ 3 のターゲットを切り替え",
        "Toggle Target Video 4" => "ビデオ 4 のターゲットを切り替え",
        "Toggle Target Video 5" => "ビデオ 5 のターゲットを切り替え",
        "Toggle Target Video 6" => "ビデオ 6 のターゲットを切り替え",
        "Toggle Target Video 7" => "ビデオ 7 のターゲットを切り替え",
        "Toggle Target Video 8" => "ビデオ 8 のターゲットを切り替え",
        "Toggle Target Audio 1" => "オーディオ 1 のターゲットを切り替え",
        "Toggle Target Audio 2" => "オーディオ 2 のターゲットを切り替え",
        "Toggle Target Audio 3" => "オーディオ 3 のターゲットを切り替え",
        "Toggle Target Audio 4" => "オーディオ 4 のターゲットを切り替え",
        "Toggle Target Audio 5" => "オーディオ 5 のターゲットを切り替え",
        "Toggle Target Audio 6" => "オーディオ 6 のターゲットを切り替え",
        "Toggle Target Audio 7" => "オーディオ 7 のターゲットを切り替え",
        "Toggle Target Audio 8" => "オーディオ 8 のターゲットを切り替え",
        "Set Project Panel View" => "プロジェクトパネルの表示を設定",
        "Save Current View Preset" => "現在のビュープリセットを保存",
        "Save As New View Preset" => "新規ビュープリセットとして保存",
        "Clip Size" => "クリップサイズ",
        "Align to Grid" => "グリッドに整列",
        "Reset to Grid" => "グリッドにリセット",
        "Stack Clips" => "クリップをスタック",
        "Unstack Clips" => "クリップのスタックを解除",
        "Freeform View Options…" => "フリーフォーム表示オプション…",
        "Add to Favorites" => "お気に入りに追加",
        "MediaBrowser" => "メディアブラウザー",
        "Clear Recent Directories" => "最近使用したディレクトリを消去",
        "Media Browser Settings" => "メディアブラウザー設定",
        "Import" => "読み込み",
        "Open In Source Monitor" => "ソースモニターで開く",
        "Voice-over Record" => "ボイスオーバー録音",
        "Voiceover" => "ボイスオーバー",
        "Voice-Over Record Settings…" => "ボイスオーバー録音設定…",
        "Application" => "アプリケーション",
        "Appearance…" => "アピアランス…",
        "Audio…" => "オーディオ…",
        "Audio Hardware…" => "オーディオハードウェア…",
        "Auto Save…" => "自動保存…",
        "Color…" => "カラー…",
        "Graphics…" => "グラフィック…",
        "Labels…" => "ラベル…",
        "Media…" => "メディア…",
        "Media Analysis & Transcription…" => "メディア分析と文字起こし…",
        "Media Cache…" => "メディアキャッシュ…",
        "Memory…" => "メモリ…",
        "Narration…" => "ナレーション…",
        "Playback…" => "再生…",
        "Plugins…" => "プラグイン…",
        "Timeline…" => "タイムライン…",
        "Trim…" => "トリム…",
        "Maximize or Restore Active Frame" => "アクティブなフレームを最大化／元に戻す",
        "Maximize or Restore Frame Under Cursor" => "カーソル位置のフレームを最大化／元に戻す",
        "Toggle Full Screen" => "フルスクリーンを切り替え",
        "Select Next Panel" => "次のパネルを選択",
        "Select Previous Panel" => "前のパネルを選択",
        "Toggle Source/Program Monitor Focus" => "ソース／プログラムモニターのフォーカスを切り替え",
        "Open Search" => "検索を開く",
        "Select Find Box" => "検索ボックスを選択",
        "Panel" => "パネル",
        "Zoom Program Monitor to 100%" => "プログラムモニターを 100% に拡大",
        "Zoom Program Monitor to Fit" => "プログラムモニターを全体表示",
        "Zoom Source Monitor to 100%" => "ソースモニターを 100% に拡大",
        "Zoom Source Monitor to Fit" => "ソースモニターを全体表示",
        "Play In to Out with Preroll/Postroll" => "プリロール／ポストロール付きでインからアウトを再生",
        "Play from Playhead to Out Point" => "再生ヘッドからアウトポイントまで再生",
        "Expand All Tracks" => "すべてのトラックを展開",
        "Minimize All Tracks" => "すべてのトラックを最小化",
        "Increase Video Tracks Height" => "ビデオトラックの高さを広げる",
        "Decrease Video Tracks Height" => "ビデオトラックの高さを狭める",
        "Increase Audio Tracks Height" => "オーディオトラックの高さを広げる",
        "Decrease Audio Tracks Height" => "オーディオトラックの高さを狭める",
        "Show Next Screen" => "次の画面を表示",
        "Show Previous Screen" => "前の画面を表示",
        "List" => "リスト",
        "ProjectPanel" => "プロジェクトパネル",
        "Icon" => "アイコン",
        "Toggle View" => "表示を切り替え",
        "Hover Scrub" => "ホバースクラブ",
        "Thumbnail Size Next" => "サムネールサイズを次へ",
        "Thumbnail Size Previous" => "サムネールサイズを前へ",
        "Move Selection Up" => "選択を上へ移動",
        "Move Selection Down" => "選択を下へ移動",
        "Move Selection Left" => "選択を左へ移動",
        "Move Selection Right" => "選択を右へ移動",
        "Move Selection Home" => "選択を先頭へ移動",
        "Move Selection End" => "選択を末尾へ移動",
        "Move Selection Page Up" => "選択を 1 ページ上へ移動",
        "Move Selection Page Down" => "選択を 1 ページ下へ移動",
        "Extend Selection Up" => "選択範囲を上へ拡張",
        "Extend Selection Down" => "選択範囲を下へ拡張",
        "Extend Selection Left" => "選択範囲を左へ拡張",
        "Extend Selection Right" => "選択範囲を右へ拡張",
        "Mark In (Hover Scrub)" => "インをマーク(ホバースクラブ)",
        "Mark Out (Hover Scrub)" => "アウトをマーク(ホバースクラブ)",
        "Rename" => "名前を変更",
        "Open Bin" => "ビンを開く",
        "Up One Level" => "1 つ上の階層へ",
        "Close Bin" => "ビンを閉じる",
        "Metadata Display…" => "メタデータの表示…",
        "Manage Saved View Presets" => "保存したビュープリセットを管理",
        "Save Arrangement…" => "配置を保存…",
        "Reveal Project in Finder…" => "エクスプローラーでプロジェクトを表示…",
        "New Project Panel" => "新規プロジェクトパネル",
        "Navigate to Previous Word" => "前の単語へ移動",
        "TextPanel" => "テキストパネル",
        "Navigate to Next Word" => "次の単語へ移動",
        "Select to Previous Word" => "前の単語まで選択",
        "Select to Next Word" => "次の単語まで選択",
        "Navigate to Previous Line" => "前の行へ移動",
        "Navigate to Next Line" => "次の行へ移動",
        "Select to Previous Line" => "前の行まで選択",
        "Select to Next Line" => "次の行まで選択",
        "Navigate to Start of Segment" => "セグメントの先頭へ移動",
        "Navigate to End of Segment" => "セグメントの末尾へ移動",
        "Select to Segment Start" => "セグメントの先頭まで選択",
        "Select to Segment End" => "セグメントの末尾まで選択",
        "Show Program Transcript" => "プログラムの文字起こしを表示",
        "Begin Text Editing for a Graphic Layer" => "グラフィックレイヤーのテキスト編集を開始",
        "FilmCraft Help…" => "FilmCraft ヘルプ…",
        "Demo Footage" => "デモ映像",
        "Import From" => "読み込み元",
        "Export Interchange" => "交換形式で書き出し",
        "Selection as FilmCraft Project…" => "選択項目を FilmCraft プロジェクトとして…",
        "Import AAF…" => "AAF を読み込み…",
        "List Recoverable Sessions" => "復元可能なセッションを一覧",
        "Auto Save Status" => "自動保存の状態",
        "Browse Auto-Saves" => "自動保存を参照",
        "Get Preferences" => "環境設定を取得",
        "Set Preferences" => "環境設定を設定",
        "Reset Preferences" => "環境設定をリセット",
        "List Jobs" => "ジョブを一覧",
        "Performance Statistics" => "パフォーマンス統計",
        "Cancel Job" => "ジョブをキャンセル",
        "Source Settings…" => "ソース設定…",
        "Time Interpolation" => "時間補間",
        "Audio Clip Peak Amplitude" => "オーディオクリップのピーク振幅",
        "Open in Timeline" => "タイムラインで開く",
        "Close Gap" => "ギャップを詰める",
        "Go to Gap" => "ギャップへ移動",
        "Edit Transition Settings" => "トランジション設定を編集",
        "List Through Edits" => "スルー編集点を一覧",
        "Delete Track" => "トラックを削除",
        "Render Bar" => "レンダリングバー",
        "Video In" => "ビデオイン",
        "Mark Split" => "スプリットをマーク",
        "Video Out" => "ビデオアウト",
        "Audio In" => "オーディオイン",
        "Audio Out" => "オーディオアウト",
        "Go to Split" => "スプリットへ移動",
        "Marker Colour Filter" => "マーカーカラーフィルター",
        "Edit Marker…" => "マーカーを編集…",
        "Set Playhead" => "再生ヘッドを設定",
        "Step Frames" => "フレーム単位で移動",
        "Set Source Playhead" => "ソースの再生ヘッドを設定",
        "Inspect Source Monitor" => "ソースモニターを調査",
        "Replace With Clip" => "クリップで置き換え",
        "Place Clip" => "クリップを配置",
        "Select Clips" => "クリップを選択",
        "Move Clips" => "クリップを移動",
        "Select Edit Point" => "編集点を選択",
        "Select Nearest Edit Point" => "最も近い編集点を選択",
        "Dynamic Trim (Shuttle)" => "ダイナミックトリム(シャトル)",
        "Play Around Edit" => "編集点の前後を再生",
        "Advance Trim Playback" => "トリム再生を進める",
        "Trim Monitor State" => "トリムモニターの状態",
        "Trim by Frames" => "フレーム単位でトリム",
        "Rolling Edit" => "ローリング編集",
        "Slip" => "スリップ",
        "Slide" => "スライド",
        "Rate Stretch" => "レート調整",
        "Razor" => "レーザー",
        "Track Settings" => "トラック設定",
        "Track Targeting" => "トラックターゲット",
        "Apply Effect" => "エフェクトを適用",
        "Remove Effect" => "エフェクトを削除",
        "Scan Audio Plug-ins" => "オーディオプラグインをスキャン",
        "List Audio Plug-ins" => "オーディオプラグインの一覧",
        "Set Effect Parameter" => "エフェクトのパラメーターを設定",
        "Toggle Animation" => "アニメーションを切り替え",
        "Toggle Effect" => "エフェクトを切り替え",
        "Add/Remove Keyframe" => "キーフレームを追加／削除",
        "Delete Keyframe" => "キーフレームを削除",
        "Move Keyframe" => "キーフレームを移動",
        "Keyframe Interpolation" => "キーフレーム補間",
        "Edit Keyframe" => "キーフレームを編集",
        "Select Project Items" => "プロジェクト項目を選択",
        "Move to Bin" => "ビンに移動",
        "Set Source In/Out" => "ソースのイン／アウトを設定",
        "List Commands" => "コマンドを一覧",
        "Inspect Project" => "プロジェクトを調査",
        "Inspect Sequence" => "シーケンスを調査",
        "Inspect Editor State" => "エディターの状態を調査",
        "List Effects" => "エフェクトを一覧",
        "List History" => "ヒストリーを一覧",
        "Delete Caption Track" => "キャプショントラックを削除",
        "Caption Track Settings" => "キャプショントラック設定",
        "Caption Track Style" => "キャプショントラックのスタイル",
        "Set Caption In/Out" => "キャプションのイン／アウトを設定",
        "Trim Caption" => "キャプションをトリム",
        "Move Captions" => "キャプションを移動",
        "Select Captions" => "キャプションを選択",
        "Go to Caption" => "キャプションへ移動",
        "Import Captions…" => "キャプションを読み込み…",
        "Captions…" => "キャプション…",
        "List Captions" => "キャプションを一覧",
        "Settings Schema" => "設定スキーマ",
        "Media Cache Info" => "メディアキャッシュ情報",
        "Inspect Audio Track Mixer" => "オーディオトラックミキサーを調査",
        "Track Mixer Settings" => "トラックミキサー設定",
        "Set Mixer Control" => "ミキサーコントロールを設定",
        "Touch Mixer Control" => "ミキサーコントロールをタッチ",
        "Release Mixer Control" => "ミキサーコントロールをリリース",
        "Start Automation Pass" => "オートメーションパスを開始",
        "Audio Clip Mixer Adjust" => "オーディオクリップミキサーを調整",
        "Audio Clip Mixer Automation Mode" => "オーディオクリップミキサーのオートメーションモード",
        "Touch Clip Mixer Control" => "クリップミキサーコントロールをタッチ",
        "Release Clip Mixer Control" => "クリップミキサーコントロールをリリース",
        "Set Selected as Default Transition" => "選択項目をデフォルトのトランジションに設定",
        "Delete Submix Track" => "サブミックストラックを削除",
        "Add Track Effect" => "トラックエフェクトを追加",
        "Remove Track Effect" => "トラックエフェクトを削除",
        "Track Effect Settings" => "トラックエフェクト設定",
        "Add Send" => "センドを追加",
        "Send Settings" => "センド設定",
        "Remove Send" => "センドを削除",
        "Add Track Keyframe" => "トラックキーフレームを追加",
        "Delete Track Keyframe" => "トラックキーフレームを削除",
        "Move Track Keyframe" => "トラックキーフレームを移動",
        "Clear Track Keyframes" => "トラックキーフレームを消去",
        "Write Automation Points" => "オートメーションポイントを書き込み",
        "Merge Clips…" => "クリップを結合…",
        "Create Multi-Camera Source Sequence…" => "マルチカメラソースシーケンスを作成…",
        "Switch Multi-Camera Angle" => "マルチカメラのアングルを切り替え",
        "Start Multi-Camera Recording" => "マルチカメラ記録を開始",
        "Cut to Camera" => "カメラにカット",
        "Multi-Camera Layout" => "マルチカメラのレイアウト",
        "Multi-Camera Page" => "マルチカメラのページ",
        "Multi-Camera Grid" => "マルチカメラのグリッド",
        "Inspect Multi-Camera" => "マルチカメラを調査",
        "Inspect Essential Sound" => "エッセンシャルサウンドを調査",
        "Set Audio Type" => "オーディオタイプを設定",
        "Essential Sound Setting" => "エッセンシャルサウンド設定",
        "Apply Sound Preset" => "サウンドプリセットを適用",
        "Save Sound Preset" => "サウンドプリセットを保存",
        "Delete Sound Preset" => "サウンドプリセットを削除",
        "List Colour Spaces" => "カラースペースを一覧",
        "List Lumetri Presets" => "Lumetri プリセットを一覧",
        "Apply Lumetri Preset" => "Lumetri プリセットを適用",
        "Lumetri Preset Thumbnails" => "Lumetri プリセットのサムネール",
        "Media Colour Info" => "メディアのカラー情報",
        "Import LUT…" => "LUT を読み込み…",
        "List LUTs" => "LUT を一覧",
        "Remove LUT" => "LUT を削除",
        "Export LUT" => "LUT を書き出し",
        "Toggle Lumetri Section" => "Lumetri セクションを切り替え",
        "Shape" => "シェイプ",
        "Edit Text" => "テキストを編集",
        "Set Graphic Properties" => "グラフィックのプロパティを設定",
        "Select Graphic Layer" => "グラフィックレイヤーを選択",
        "Arrange Graphic Layer" => "グラフィックレイヤーを重ね順変更",
        "Align Layers" => "レイヤーを整列",
        "Distribute Layers" => "レイヤーを分布",
        "List Graphic Layers" => "グラフィックレイヤーを一覧",
        "List Fonts" => "フォントを一覧",
        "From file…" => "ファイルから…",
        "Align to Video Frame" => "ビデオフレームに整列",
        "Align to Video Frame as Group" => "グループとしてビデオフレームに整列",
        "Align to Selection" => "選択範囲に整列",
        "Distribute" => "分布",
        "Arrange" => "重ね順",
        "Select" => "選択",
        "Reset All Parameters" => "すべてのパラメーターをリセット",
        "List Graphics Templates" => "グラフィックテンプレートを一覧",
        "Apply Graphics Template" => "グラフィックテンプレートを適用",
        "Export As Motion Graphics Template…" => "モーショングラフィックステンプレートとして書き出し…",
        "Motion Graphics Template…" => "モーショングラフィックステンプレート…",
        "Remove Graphics Template" => "グラフィックテンプレートを削除",
        "Set Template Property" => "テンプレートのプロパティを設定",
        "List Template Properties" => "テンプレートのプロパティを一覧",
        "Graphics Template Thumbnail" => "グラフィックテンプレートのサムネール",
        "Roll/Crawl Options" => "ロール／クロールオプション",
        "Responsive Design - Time" => "レスポンシブデザイン - 時間",
        "Responsive Design - Position" => "レスポンシブデザイン - 位置",
        "Character Style" => "文字スタイル",
        "List Text Styles" => "テキストスタイルを一覧",
        "Upgrade Caption to Graphic" => "キャプションをグラフィックにアップグレード",
        "List Fonts Used" => "使用フォントを一覧",
        "List Keyboard Shortcuts" => "キーボードショートカットを一覧",
        "Get Shortcuts of a Command" => "コマンドのショートカットを取得",
        "Assign Shortcut" => "ショートカットを割り当て",
        "Clear Shortcut" => "ショートカットを消去",
        "Undo Shortcut Change" => "ショートカットの変更を取り消し",
        "Redo Shortcut Change" => "ショートカットの変更をやり直し",
        "Shortcut Conflicts" => "ショートカットの競合",
        "Shortcuts on a Key" => "キーのショートカット",
        "Resolve Shortcut" => "ショートカットを解決",
        "Keyboard Shortcut Presets" => "キーボードショートカットプリセット",
        "Load Shortcut Preset" => "ショートカットプリセットを読み込み",
        "Save Shortcut Preset As" => "ショートカットプリセットを別名で保存",
        "Delete Shortcut Preset" => "ショートカットプリセットを削除",
        "Export Keyboard Shortcuts" => "キーボードショートカットを書き出し",
        "Import Keyboard Shortcuts" => "キーボードショートカットを読み込み",
        "Shortcut Audit" => "ショートカットの監査",
        "Find Missing Media" => "見つからないメディアを検索",
        "Media Status" => "メディアの状態",
        "Relink Media" => "メディアを再リンク",
        "Relink Moved Media" => "移動したメディアを再リンク",
        "Search for Media" => "メディアを検索",
        "Offline All" => "すべてオフライン",
        "Proxy" => "プロキシ",
        "Proxy Presets" => "プロキシプリセット",
        "File…" => "ファイル…",
        "Selection…" => "選択項目…",
        "Create Mask" => "マスクを作成",
        "Move Mask Vertex" => "マスクの頂点を移動",
        "Move Mask" => "マスクを移動",
        "Add Mask Vertex" => "マスクの頂点を追加",
        "Delete Mask Vertex" => "マスクの頂点を削除",
        "Convert Mask Vertex" => "マスクの頂点を変換",
        "Select Mask" => "マスクを選択",
        "List Masks" => "マスクを一覧",
        "List Effect Presets" => "エフェクトプリセットを一覧",
        "Save Preset" => "プリセットを保存",
        "Apply Preset" => "プリセットを適用",
        "Delete Preset" => "プリセットを削除",
        "Rename Preset" => "プリセットの名前を変更",
        "Export Presets" => "プリセットを書き出し",
        "Import Presets" => "プリセットを読み込み",
        "List Export Presets" => "書き出しプリセットを一覧",
        "Get Export Preset" => "書き出しプリセットを取得",
        "Save Export Preset" => "書き出しプリセットを保存",
        "Delete Export Preset" => "書き出しプリセットを削除",
        "Favorite Export Preset" => "書き出しプリセットをお気に入りに設定",
        "Import Export Presets" => "書き出しプリセットを読み込み",
        "Export Export Presets" => "書き出しプリセットを書き出し",
        "List Export Formats" => "書き出し形式を一覧",
        "Resolve Export Settings" => "書き出し設定を解決",
        "Send to Export Queue" => "書き出しキューに送信",
        "List Export Queue" => "書き出しキューを一覧",
        "Retry Queued Export" => "キュー内の書き出しを再試行",
        "Remove Queued Export" => "キュー内の書き出しを削除",
        "Reorder Queued Export" => "キュー内の書き出しを並べ替え",
        "Quick Export" => "クイック書き出し",
        "Import Transcript" => "文字起こしを読み込み",
        "Inspect Transcript" => "文字起こしを調査",
        "Search Transcript" => "文字起こしを検索",
        "List Speech Models" => "音声モデルを一覧",
        "Mark Selected Text" => "選択テキストをマーク",
        "Extract Selected Text" => "選択テキストを抽出",
        "Lift Selected Text" => "選択テキストをリフト",
        "Rename Speaker…" => "話者の名前を変更…",
        "List Events" => "イベントを一覧",
        "Get Metadata" => "メタデータを取得",
        "Edit Metadata" => "メタデータを編集",
        "Read Lumetri Scopes" => "Lumetri スコープを読み取り",
        "Project Panel View" => "プロジェクトパネルの表示",
        "List Project Columns" => "プロジェクトの列を一覧",
        "Metadata Display" => "メタデータの表示",
        "Resize Column" => "列のサイズを変更",
        "Sort Project Items" => "プロジェクト項目を並べ替え",
        "List Project Panel Rows" => "プロジェクトパネルの行を一覧",
        "List View Presets" => "ビュープリセットを一覧",
        "Restore View Preset" => "ビュープリセットを復元",
        "Rename View Preset" => "ビュープリセットの名前を変更",
        "Delete View Preset" => "ビュープリセットを削除",
        "Freeform Layout" => "フリーフォームレイアウト",
        "Move Clip Cards" => "クリップカードを移動",
        "Save Arrangement" => "配置を保存",
        "Restore Arrangement" => "配置を復元",
        "Delete Arrangement" => "配置を削除",
        "List Arrangements" => "配置を一覧",
        "Rename Bin" => "ビンの名前を変更",
        "Media Browser Locations" => "メディアブラウザーの場所",
        "List Directory" => "ディレクトリを一覧",
        "Go to Directory" => "ディレクトリへ移動",
        "Select Files" => "ファイルを選択",
        "Media File Properties" => "メディアファイルのプロパティ",
        "Set Time Interpolation" => "時間補間を設定",
        "Search Bin Contents" => "検索ビンの内容",
        "Edit Search Bin" => "検索ビンを編集",
        "Delete Search Bin" => "検索ビンを削除",
        "List Project Templates" => "プロジェクトテンプレートを一覧",
        "New Project from Template" => "テンプレートから新規プロジェクト",
        "System Compatibility Report" => "システム互換性レポート",
        // --- Export mode rows ---
        "Frame Size" => "フレームサイズ",
        "Frame Rate" => "フレームレート",
        "Match Source" => "ソースに合わせる",
        "Field Order" => "フィールドオーダー",
        "Aspect" => "アスペクト",
        "Profile" => "プロファイル",
        "Level" => "レベル",
        "Bitrate Encoding" => "ビットレート方式",
        "Performance" => "パフォーマンス",
        "Hardware Encoding" => "ハードウェアエンコーディング",
        "Software Encoding" => "ソフトウェアエンコーディング",
        "Target Bitrate" => "ターゲットビットレート",
        "Key Frame Distance" => "キーフレーム間隔",
        "Render at Maximum Depth" => "最大深度でレンダリング",
        "Use Maximum Render Quality" => "最高レンダリング品質を使用",
        "Export Audio" => "オーディオを書き出し",
        "Audio Format" => "オーディオ形式",
        "Sample Rate" => "サンプルレート",
        "Channels" => "チャンネル",
        "Audio Bitrate" => "オーディオビットレート",
        "Bit Depth" => "ビット深度",
        "Quality" => "品質",
        "Codec" => "コーデック",
        "Video Codec" => "ビデオコーデック",
        "Audio Codec" => "オーディオコーデック",
        _ => s,
    }
}

/// Translate workspace name for human display.
pub fn tr_workspace(ws: &str) -> &str {
    if !is_japanese() {
        return ws;
    }
    let ja = tr_workspace_ja(ws);
    remember(ws, ja);
    ja
}

fn tr_workspace_ja(ws: &str) -> &str {
    match ws {
        "Editing" => "編集",
        "Assembly" => "アセンブリ",
        "Color" => "カラー",
        "Effects" => "エフェクト",
        "Audio" => "オーディオ",
        "Captions and Graphics" | "Captions & Graphics" => "キャプションとグラフィック",
        "Learning" => "学習",
        "Review" => "レビュー",
        "All Panels" => "すべてのパネル",
        _ => tr(ws),
    }
}

/// The status-bar hint of a tool.
pub fn tr_hint(tool: crate::state::Tool) -> &'static str {
    use crate::state::Tool;
    if !is_japanese() {
        return match tool {
            Tool::Selection => "Click to select, or click in empty space and drag to marquee select. Use Shift, Opt, and Cmd for other options.",
            Tool::TrackSelectForward => "Click to select all clips to the right in all tracks. Shift-click for a single track.",
            Tool::TrackSelectBackward => "Click to select all clips to the left in all tracks. Shift-click for a single track.",
            Tool::Ripple => "Drag an edit point to ripple trim; later clips move to keep the gap closed.",
            Tool::Rolling => "Drag an edit point to roll it: the out of one clip and the in of the next move together.",
            Tool::RateStretch => "Drag an edge to change the clip's speed so it fills the new duration.",
            Tool::Remix => "Drag the edge of a music clip to remix it to the new duration at musically matching beats.",
            Tool::Razor => "Click to split a clip. Shift-click to split all tracks.",
            Tool::Slip => "Drag a clip to slip its source in/out without moving it.",
            Tool::Slide => "Drag a clip to slide it between its neighbours.",
            Tool::Pen => "Click to draw a path for a shape or a mask.",
            Tool::Rectangle => "Drag to draw a rectangle.",
            Tool::Ellipse => "Drag to draw an ellipse.",
            Tool::Hand => "Drag to scroll the timeline.",
            Tool::Zoom => "Click to zoom in; Opt-click to zoom out.",
            Tool::Type => "Click to type text in a new text layer.",
        };
    }
    match tool {
        Tool::Selection => "クリックして選択、ドラッグして矩形選択。Shift、Alt(Option)、Ctrl(Cmd)キーで拡張操作。",
        Tool::TrackSelectForward => "クリックした位置より右側にある全トラックのクリップを選択。Shift+クリックで単一トラックのみ選択。",
        Tool::TrackSelectBackward => "クリックした位置より左側にある全トラックのクリップを選択。Shift+クリックで単一トラックのみ選択。",
        Tool::Ripple => "編集点をドラッグしてリップルトリムを実行。後続のクリップが自動的に前後に詰まります。",
        Tool::Rolling => "編集点をドラッグしてローリング編集。隣り合う2つのクリップの境界を同時に移動します。",
        Tool::RateStretch => "クリップの端をドラッグして再生速度を変更し、新しいデュレーションに合わせます。",
        Tool::Remix => "音楽クリップの端をドラッグし、曲の拍やリズムに合わせて指定した長さに自動リミックスします。",
        Tool::Razor => "クリックしてクリップを分割。Shift+クリックですべてのトラックをまとめて分割します。",
        Tool::Slip => "クリップをドラッグして、タイムライン上の配置を変えずにイン・アウト位置を移動します。",
        Tool::Slide => "クリップをドラッグして、前後のクリップの長さを保ったまま配置位置をスライドします。",
        Tool::Pen => "クリックしてパスを描画。シェイプやマスクを作成します。",
        Tool::Rectangle => "ドラッグして長方形シェイプを描画します。",
        Tool::Ellipse => "ドラッグして楕円形シェイプを描画します。",
        Tool::Hand => "ドラッグしてタイムラインやモニターの表示位置をスクロールします。",
        Tool::Zoom => "クリックしてズームイン。Alt(Option)+クリックでズームアウトします。",
        Tool::Type => "クリックしてテキストを入力し、新しいテキストレイヤーを作成します。",
    }
}

/// A track's name for display: the default names (`Video 1`, `Audio 2`) are shown in Japanese;
/// a name the user typed is shown as it is. The project keeps the stored name.
pub fn tr_track_name(name: &str) -> Cow<'_, str> {
    if !is_japanese() {
        return name.into();
    }
    for (en, ja) in [("Video ", "ビデオ "), ("Audio ", "オーディオ ")] {
        if let Some(n) = name.strip_prefix(en)
            && !n.is_empty()
            && n.bytes().all(|b| b.is_ascii_digit())
        {
            let shown = format!("{ja}{n}");
            remember(name, &shown);
            return shown.into();
        }
    }
    if name == "Mix" {
        return t("Mix", "ミックス").into();
    }
    name.into()
}

/// Settings dialog text (labels, group titles, choices and notes of the schema in
/// `filmcraft_engine::settings`). Falls back to [`tr`], then to the original.
pub fn tr_settings(s: &str) -> &str {
    // modifier keys are named as on macOS; elsewhere they are Ctrl and Alt (in every language)
    if !cfg!(target_os = "macos") {
        match s {
            "+ Cmd" => return "+ Ctrl",
            "+ Opt" => return "+ Alt",
            _ => {}
        }
    }
    if !is_japanese() {
        return s;
    }
    let ja = tr_settings_ja(s);
    remember(s, ja);
    ja
}

fn tr_settings_ja(s: &str) -> &str {
    match s {
        // --- General ---
        "At Startup" => "起動時",
        "When Opening a Project" => "プロジェクトを開くとき",
        "Show Home" => "ホームを表示",
        "Open Most Recent" => "最近使用したプロジェクトを開く",
        "Start with an Empty Project" => "空のプロジェクトで開始",
        "Show Open Dialog" => "「開く」ダイアログを表示",
        "Open in place" => "同じ場所で開く",
        "Open new tab" => "新規タブで開く",
        "Open in new window" => "新規ウィンドウで開く",
        "Bins" => "ビン",
        "Double-click" => "ダブルクリック",
        "Projects" => "プロジェクト",
        "Show Event Indicator" => "イベントインジケーターを表示",
        "Show Tool Tips" => "ツールヒントを表示",
        "Show Rich Tool Tips" => "リッチツールヒントを表示",
        "Show Workspace Reset Warning dialog on double click" => "ダブルクリック時にワークスペースのリセット警告を表示",
        "Show Project Load Error Dialog" => "プロジェクト読み込みエラーのダイアログを表示",
        "Show system compatibility issues at startup" => "起動時にシステムの互換性の問題を表示",
        "Show \"Project:\" and \"Bin:\" in Project panel tab" => "プロジェクトパネルのタブに「プロジェクト:」「ビン:」を表示",
        "Show Mask Tracker Preview" => "マスクトラッカーのプレビューを表示",
        // --- Appearance ---
        "Language" => "言語",
        "Color Theme" => "カラーテーマ",
        "Accessible color contrast" => "アクセシブルなカラーコントラスト",
        "Highlight Color" => "ハイライトカラー",
        "Darkest" => "最も暗い",
        "Dark" => "ダーク",
        "Light" => "ライト",
        // --- Audio ---
        "Automatch Time" => "オートマッチ時間",
        "5.1 Mixdown Type" => "5.1 ミックスダウンの種類",
        "Front Only" => "フロントのみ",
        "Front + Rear" => "フロント + リア",
        "Front + LFE" => "フロント + LFE",
        "Front + Rear + LFE" => "フロント + リア + LFE",
        "Large Volume Adjustment" => "ボリュームの大幅調整",
        "Sum multichannel outputs to mono in Source Monitor" => "ソースモニターでマルチチャンネル出力をモノラルに合成",
        "Play audio while scrubbing in Source and Program Monitors" => "ソース／プログラムモニターでスクラブ中にオーディオを再生",
        "Maintain pitch while shuttling" => "シャトル中にピッチを維持",
        "Mute input during timeline recording" => "タイムライン録音中は入力をミュート",
        "Generate waveforms automatically during import" => "読み込み時に波形を自動生成",
        "Generate waveforms and conform audio using multithreading" => "マルチスレッドで波形生成とオーディオの最適化を実行",
        "Render audio when rendering video" => "ビデオのレンダリング時にオーディオもレンダリング",
        "Auto-tag audio types in the timeline" => "タイムラインでオーディオの種類を自動タグ付け",
        "Always override audio tags" => "オーディオタグを常に上書き",
        "Automation Keyframe Optimization" => "オートメーションキーフレームの最適化",
        "Linear keyframe thinning" => "リニアキーフレームの間引き",
        "Minimum time interval thinning" => "最小時間間隔で間引き",
        "Minimum time" => "最小時間",
        "Render Edit in Audition files to:" => "「Audition で編集」のファイルのレンダリング先:",
        "Location" => "場所",
        "Scratch disk location for Captured Audio" => "キャプチャしたオーディオのスクラッチディスク",
        "Next to original media files" => "元のメディアファイルと同じ場所",
        // --- Audio Hardware ---
        "Audio Hardware" => "オーディオハードウェア",
        "Device Class" => "デバイスクラス",
        "Default Input" => "デフォルト入力",
        "Default Output" => "デフォルト出力",
        "I/O Buffer Size" => "I/O バッファサイズ",
        "Sample Rate" => "サンプルレート",
        "Attempt to force hardware to document sample rate" => "ハードウェアをドキュメントのサンプルレートに合わせる",
        "Output Mapping" => "出力マッピング",
        "Left channel to device output" => "左チャンネルのデバイス出力",
        "Right channel to device output" => "右チャンネルのデバイス出力",
        // --- Auto Save ---
        "Local Projects" => "ローカルプロジェクト",
        "Automatically save projects" => "プロジェクトを自動保存",
        "Automatically Save Every" => "自動保存の間隔",
        "Maximum Project Versions" => "プロジェクトバージョンの最大数",
        "Auto Save also saves the current project(s)" => "自動保存時に現在のプロジェクトも保存",
        "Crash Recovery" => "クラッシュからの復旧",
        "Keep a recovery copy of unsaved changes" => "未保存の変更の復旧用コピーを保持",
        "Update it at least every" => "更新間隔(最長)",
        "Changes are copied in the background a moment after each edit. If FilmCraft quits unexpectedly, they are offered the next time it starts." => {
            "変更は編集のたびにバックグラウンドでコピーされます。FilmCraft が予期せず終了した場合は、次回の起動時に復元を選べます。"
        }
        // --- Color ---
        "Display Color Settings" => "ディスプレイのカラー設定",
        "Display Color Management" => "ディスプレイのカラーマネジメント",
        "Extended Dynamic Range Monitoring" => "拡張ダイナミックレンジのモニタリング",
        "HDR Graphics White (Nits)" => "HDR グラフィックホワイト(ニト)",
        "For color management parameters, go to the Settings tab in the Lumetri Color panel." => {
            "カラーマネジメントのパラメーターは、Lumetri カラーパネルの「設定」タブにあります。"
        }
        // --- Graphics ---
        "Ligatures" => "合字",
        "Hindi digits" => "ヒンディー数字",
        "Smart quotes" => "スマート引用符",
        "Default paragraph direction" => "デフォルトの段落方向",
        "Left to right" => "左から右",
        "Right to left" => "右から左",
        "Stroke line join" => "ストロークの線の結合",
        "Miter join" => "マイター結合",
        "Round join" => "ラウンド結合",
        "Bevel join" => "ベベル結合",
        "Miter limit" => "マイター制限",
        "Stroke line cap" => "ストロークの線端",
        "Butt cap" => "バット",
        "Round cap" => "丸型",
        "Projecting cap" => "突出",
        "Background fill" => "背景の塗り",
        "All lines" => "すべての行",
        "Per line" => "行ごと",
        "Default subtitle and text font" => "字幕とテキストのデフォルトフォント",
        "Missing font replacement" => "見つからないフォントの置き換え",
        "Default Emoji font" => "デフォルトの絵文字フォント",
        "Shapes" => "シェイプ",
        "Closed Captions" => "クローズドキャプション",
        "Default closed caption font" => "クローズドキャプションのデフォルトフォント",
        "Monospace only" => "等幅のみ",
        "Always import embedded CEA-708 closed captions with wide aspect." => "埋め込み CEA-708 クローズドキャプションを常にワイドアスペクトで読み込む",
        // --- Labels ---
        "Label Defaults" => "ラベルの初期設定",
        "Label Colors" => "ラベルカラー",
        "Movie (audio and video)" => "ムービー(オーディオとビデオ)",
        "Still" => "静止画",
        "Dynamic Link" => "Dynamic Link",
        // --- Media ---
        "Indeterminate Media Timebase" => "不確定メディアのタイムベース",
        "29.97 fps Drop-Frame" => "29.97 fps ドロップフレーム",
        "29.97 fps Non Drop-Frame" => "29.97 fps ノンドロップフレーム",
        "59.94 fps Drop-Frame" => "59.94 fps ドロップフレーム",
        "59.94 fps Non Drop-Frame" => "59.94 fps ノンドロップフレーム",
        "Use Media Source" => "メディアソースを使用",
        "Generate Timecode" => "タイムコードを生成",
        "Start at 0" => "0 から開始",
        "Start at 1" => "1 から開始",
        "Timecode Conversion" => "タイムコード変換",
        "Frame Count" => "フレーム数",
        "Default Media Scaling" => "デフォルトのメディアスケーリング",
        "Scale to frame size" => "フレームサイズに合わせてスケール",
        "Set to frame size" => "フレームサイズに設定",
        "Write XMP ID to files on import" => "読み込み時に XMP ID をファイルに書き込む",
        "Validate Content Credentials on import" => "読み込み時にコンテンツクレデンシャルを検証",
        "Write clip markers to XMP" => "クリップマーカーを XMP に書き込む",
        "Enable clip and XMP metadata linking" => "クリップと XMP メタデータのリンクを有効にする",
        "Include captions on import" => "読み込み時にキャプションを含める",
        "Enable proxies" => "プロキシを有効にする",
        "Allow duplicate media during project import" => "プロジェクト読み込み時にメディアの重複を許可",
        "Create folder for imported projects" => "読み込んだプロジェクト用のフォルダーを作成",
        "Automatically Hide Dependent Clips" => "依存するクリップを自動的に隠す",
        "Import numbered stills as image sequences" => "連番の静止画を画像シーケンスとして読み込む",
        "Growing Files" => "追記中のファイル",
        "Automatically refresh growing files" => "追記中のファイルを自動的に更新",
        "Automatically resume playback for growing files in Source Monitor" => "ソースモニターで追記中のファイルの再生を自動的に再開",
        "Refresh growing Files Every" => "追記中のファイルの更新間隔",
        "Enable hardware accelerated decoding (requires restart)" => "ハードウェアによる高速デコードを有効にする(再起動が必要)",
        "Enable ProRes hardware accelerated encoding, if available" => "利用可能な場合、ProRes のハードウェアエンコードを有効にする",
        // --- Media Analysis & Transcription ---
        "Media analysis and transcriptions will be cached in the Media Cache folder. Reanalysis won't be required if the media is imported into another project on this computer." => {
            "メディアの分析結果と文字起こしは、メディアキャッシュフォルダーに保存されます。このコンピューターの別のプロジェクトに同じメディアを読み込んでも、再分析は不要です。"
        }
        "Media Analysis" => "メディア分析",
        "Analyze all imported media to search for visuals or audio" => "読み込んだすべてのメディアを分析し、映像や音声で検索できるようにする",
        "Cache analysis results for re-use" => "分析結果をキャッシュして再利用",
        "In the Media Cache" => "メディアキャッシュ内",
        "In the project" => "プロジェクト内",
        "Transcription" => "文字起こし",
        "Transcription preferences" => "文字起こしの設定",
        "Automatically transcribe clips" => "クリップを自動的に文字起こし",
        "Auto-transcribe only clips in sequences" => "シーケンス内のクリップのみ自動文字起こし",
        "Auto-transcribe all imported clips" => "読み込んだすべてのクリップを自動文字起こし",
        "Speaker Labeling" => "話者のラベル付け",
        "Label speakers" => "話者にラベルを付ける",
        "Don't label speakers" => "話者にラベルを付けない",
        "Enable language auto-detection" => "言語の自動検出を有効にする",
        "Default language" => "デフォルトの言語",
        "English" => "英語",
        "Spanish" => "スペイン語",
        "French" => "フランス語",
        "German" => "ドイツ語",
        "Italian" => "イタリア語",
        "Portuguese" => "ポルトガル語",
        "Dutch" => "オランダ語",
        "Japanese" => "日本語",
        "Korean" => "韓国語",
        "Chinese" => "中国語",
        "Russian" => "ロシア語",
        "Hindi" => "ヒンディー語",
        "Speech model" => "音声モデル",
        // --- Narration ---
        "Default engine" => "既定のエンジン",
        "AivisSpeech address" => "AivisSpeech のアドレス",
        "VOICEVOX address" => "VOICEVOX のアドレス",
        "Default voice (Speaker/Style)" => "既定の声(話者/スタイル)",
        "Folder for narration audio" => "ナレーション音声の保存先",
        "Pause after each line" => "各行のあとの間",
        "Make captions from the lines" => "セリフからキャプションを作成",
        "Split captions longer than" => "この文字数を超えるキャプションを分割",
        "Auto-level narration (Dialogue type, loudness match)" => "ナレーションの音量を自動調整(会話タイプ、ラウドネスを一致)",
        "Duck other audio under the narration" => "ナレーション中はほかの音声を下げる(ダッキング)",
        "Duck other audio by" => "ほかの音声を下げる量",
        "Add a credit roll of the voices at the end" => "最後に声のクレジット(エンドロール)を追加",
        "characters" => "文字",
        "Narration uses the free AivisSpeech or VOICEVOX app, installed and started separately; FilmCraft talks to it on this computer. Every voice has its own terms: credit the voices you use (Generate Narration lists the credits)." => {
            "ナレーションには、別途インストールして起動した無料の AivisSpeech または VOICEVOX アプリを使います(FilmCraft はこのコンピューター上のアプリと通信します)。声ごとに利用規約があります。使った声のクレジットを表記してください(「ナレーションを生成」がクレジットを一覧表示します)。"
        }
        "Whisper tiny (fastest)" => "Whisper tiny(最速)",
        "Whisper base (balanced)" => "Whisper base(バランス)",
        "Whisper small (most accurate)" => "Whisper small(最高精度)",
        // --- Media Cache ---
        "Media Cache Files" => "メディアキャッシュファイル",
        "Save .cfa and .pek media cache files next to original media files when possible" => {
            "可能な場合、.cfa と .pek のキャッシュファイルを元のメディアファイルと同じ場所に保存"
        }
        "Delete…" => "削除…",
        "Media Cache Database" => "メディアキャッシュデータベース",
        "Media Cache Management" => "メディアキャッシュの管理",
        "Policy" => "ポリシー",
        "Do not delete cache files automatically" => "キャッシュファイルを自動的に削除しない",
        "Automatically delete cache files older than" => "次の期間より古いキャッシュファイルを自動的に削除",
        "Automatically delete oldest cache files when cache exceeds" => "キャッシュが次のサイズを超えたら古いファイルから自動的に削除",
        "Delete files older than" => "次の期間より古いファイルを削除",
        "Delete oldest files when the cache exceeds" => "サイズ超過時に古いファイルを削除",
        "The media cache holds render previews of unsaved projects and other files FilmCraft can recreate. Deleting them is always safe; FilmCraft rebuilds them as needed." => {
            "メディアキャッシュには、未保存プロジェクトのレンダリングプレビューなど、FilmCraft が再作成できるファイルが入っています。削除しても安全で、必要に応じて再作成されます。"
        }
        // --- Memory ---
        "RAM reserved for other applications" => "他のアプリケーション用に確保する RAM",
        "Frame cache for monitors and thumbnails" => "モニターとサムネール用のフレームキャッシュ",
        // --- Playback ---
        "Preroll" => "プリロール",
        "Postroll" => "ポストロール",
        "Step forward/back many" => "複数フレームの前後移動",
        "Pause Media Encoder queue during playback" => "再生中は Media Encoder のキューを一時停止",
        "Enable Mercury Transmit" => "Mercury Transmit を有効にする",
        "Disable video output when in the background" => "バックグラウンド時はビデオ出力を無効にする",
        "Draft decoding at reduced playback resolution (H.264: faster, some frames less filtered)" => {
            "再生解像度を下げたときはドラフトデコードを使う(H.264: 高速、一部フレームはフィルターが弱め)"
        }
        "Hardware decoding" => "ハードウェアデコード",
        "Hardware decoding: Auto uses the system's video decoder (VideoToolbox on macOS) for the H.264 and HEVC streams it supports, and FilmCraft's own decoder for everything else or if the hardware fails. Media that is already open keeps its decoder until it is reopened." => {
            "ハードウェアデコード:「自動」では、対応する H.264 / HEVC ストリームにシステムのビデオデコーダー(macOS では VideoToolbox)を使い、それ以外やハードウェアが失敗した場合は FilmCraft 独自のデコーダーを使います。すでに開いているメディアは、開き直すまで現在のデコーダーのままです。"
        }
        // --- Plugins ---
        "Enable developer mode" => "開発者モードを有効にする",
        "No plugins are installed. Changes will take effect the next time you start FilmCraft." => {
            "プラグインはインストールされていません。変更は FilmCraft の次回起動時に反映されます。"
        }
        // --- Timeline ---
        "Timeline Playback Auto-Scrolling" => "タイムライン再生時の自動スクロール",
        "No Scroll" => "スクロールなし",
        "Page Scroll" => "ページスクロール",
        "Smooth Scroll" => "スムーズスクロール",
        "Timeline Mouse Scrolling" => "タイムラインのマウススクロール",
        "Vertical" => "垂直",
        "Horizontal" => "水平",
        "Still Image Default Duration" => "静止画の既定の長さ",
        "Video Transition Default Duration" => "ビデオトランジションの既定の長さ",
        "Audio Transition Default Duration" => "オーディオトランジションの既定の長さ",
        "Frames" => "フレーム",
        "Seconds" => "秒",
        "Default Audio Tracks" => "デフォルトのオーディオトラック",
        "Mono Media" => "モノラルメディア",
        "Stereo Media" => "ステレオメディア",
        "5.1 Media" => "5.1 メディア",
        "Multichannel Mono Media" => "マルチチャンネルモノラルメディア",
        "Use File" => "ファイルを使用",
        "Mono" => "モノラル",
        "Stereo" => "ステレオ",
        "Adaptive" => "アダプティブ",
        "Set focus on the Timeline when performing Insert/Overwrite edits" => "インサート／上書き編集の実行時にタイムラインにフォーカスを設定",
        "Snap playhead in Timeline when Snap is enabled" => "スナップが有効なとき、タイムラインの再生ヘッドをスナップ",
        "At playback end, return to beginning when restarting playback" => "再生終了後に再生を再開するときは先頭に戻る",
        "Display out of sync indicators for unlinked clips" => "リンク解除したクリップの同期ずれインジケーターを表示",
        "Play after rendering previews" => "プレビューのレンダリング後に再生",
        "Show Clip Mismatch Warning dialog" => "クリップの不一致に関する警告ダイアログを表示",
        "Match frame sets in point" => "マッチフレームでインポイントを設定",
        "Restore open sequences when opening projects" => "プロジェクトを開くときに、開いていたシーケンスを復元",
        "Add tracks automatically when editing source clips onto the Timeline" => "ソースクリップをタイムラインに編集するとき、トラックを自動的に追加",
        // --- Trim ---
        "Large Trim Offset" => "トリムの大幅オフセット",
        "Audio Time Units" => "オーディオタイムユニット",
        "Allow Selection tool to choose Roll and Ripple trims without modifier key" => "選択ツールで修飾キーなしにロール／リップルトリムを選択可能にする",
        "Allow current tool to change trim type of previously selected edit point" => "現在のツールで、選択済みの編集点のトリムの種類を変更可能にする",
        "Shift clips that overlap trim point during ripple trimming" => "リップルトリム中に、トリムポイントと重なるクリップをシフト",
        "Ripple trim adds edits to keep both sides of trim in sync" => "リップルトリムで編集点を追加し、トリムの両側の同期を保つ",
        "Playhead position determines trim monitor loop playback" => "再生ヘッドの位置でトリムモニターのループ再生を決定",
        "Update timeline dynamically during ripple edits." => "リップル編集中にタイムラインを動的に更新",
        "Graphics" => "グラフィック",
        "Remove Media Cache Files" => "メディアキャッシュファイルを削除",
        "Keyboard Shortcuts" => "キーボードショートカット",
        "seconds" | "second(s)" => "秒",
        "minute(s)" => "分",
        "frames" => "フレーム",
        "days" => "日",
        "milliseconds" => "ミリ秒",
        "Video" => "ビデオ",
        // --- shared words ---
        "None" => "なし",
        "Auto" => "自動",
        "On" => "オン",
        "Off" => "オフ",
        // --- Media Analysis ▸ Caption translation ---
        "Caption translation" => "字幕の翻訳",
        "Translation engine" => "翻訳エンジン",
        "LibreTranslate address" => "LibreTranslate のアドレス",
        "Ollama address" => "Ollama のアドレス",
        "OpenAI-compatible server address" => "OpenAI 互換サーバーのアドレス",
        "Translation model" => "翻訳モデル",
        "OpenAI-compatible server (LM Studio…)" => "OpenAI 互換サーバー（LM Studio など）",
        _ => tr_ja(s),
    }
}

/// Export mode: row labels and option labels of the settings column. Falls back to [`tr`].
pub fn tr_export(s: &str) -> &str {
    if !is_japanese() {
        return s;
    }
    let ja = tr_export_ja(s);
    remember(s, ja);
    ja
}

fn tr_export_ja(s: &str) -> &str {
    match s {
        "Image" => "画像",
        "Luma Min / Max" => "輝度の最小 / 最大",
        "Maximum Bitrate" => "最大ビットレート",
        "Sample Size" => "サンプルサイズ",
        "Size / Opacity" => "サイズ / 不透明度",
        "Target Loudness" => "ターゲットラウドネス",
        "Delivery Target" => "配信先の基準",
        "Streaming (YouTube, Spotify): -14 LUFS, -1 dBTP" => "ストリーミング(YouTube、Spotify):-14 LUFS、-1 dBTP",
        "Podcast: -16 LUFS, -1 dBTP" => "ポッドキャスト:-16 LUFS、-1 dBTP",
        "Broadcast EBU R 128: -23 LUFS, -1 dBTP" => "放送 EBU R 128:-23 LUFS、-1 dBTP",
        "Broadcast ATSC A/85: -24 LKFS, -2 dBTP" => "放送 ATSC A/85:-24 LKFS、-2 dBTP",
        "Broadcast ARIB TR-B32 (Japan): -24 LKFS, -1 dBTP" => "放送 ARIB TR-B32(日本):-24 LKFS、-1 dBTP",
        "True Peak Limit" => "トゥルーピーク制限",
        "Progressive" => "プログレッシブ",
        "Upper First" => "上位フィールド優先",
        "Lower First" => "下位フィールド優先",
        "Square Pixels (1.0)" => "正方形ピクセル (1.0)",
        "HD Anamorphic 1080 (1.333)" => "HD アナモルフィック 1080 (1.333)",
        "Anamorphic 2:1 (2.0)" => "アナモルフィック 2:1 (2.0)",
        "Custom" => "カスタム",
        "Auto" => "自動",
        "VBR, 1 pass" => "VBR、1 パス",
        "VBR, 2 pass" => "VBR、2 パス",
        "Mono" => "モノラル",
        "Stereo" => "ステレオ",
        "Top Left" => "左上",
        "Top Center" => "中央上",
        "Top Right" => "右上",
        "Center Left" => "左中央",
        "Center" => "中央",
        "Center Right" => "右中央",
        "Bottom Left" => "左下",
        "Bottom Center" => "中央下",
        "Bottom Right" => "右下",
        "Not supported by FilmCraft's encoders yet" => "FilmCraft のエンコーダーはまだ対応していません",
        "Include Alpha Channel" => "アルファチャンネルを含める",
        "FLAC (lossless)" => "FLAC（ロスレス）",
        _ => tr(s),
    }
}

/// A label colour's name as shown: the built-in English names (Iris, Mango…) in Japanese when the
/// interface is Japanese; a name the user typed in Settings ▸ Labels is shown as typed.
pub fn label_name(name: &str) -> std::borrow::Cow<'_, str> {
    if !is_japanese() {
        return name.into();
    }
    let Some(ja) = label_name_ja(name) else { return name.into() };
    remember(name, ja);
    ja.into()
}

/// The Japanese name of a built-in label colour name (`None` for any other text).
fn label_name_ja(name: &str) -> Option<&'static str> {
    Some(match name {
        "Violet" => "バイオレット",
        "Iris" => "アイリス",
        "Caribbean" => "カリビアン",
        "Lavender" => "ラベンダー",
        "Cerulean" => "セルリアン",
        "Forest" => "フォレスト",
        "Rose" => "ローズ",
        "Mango" => "マンゴー",
        "Purple" => "パープル",
        "Blue" => "ブルー",
        "Teal" => "ティール",
        "Magenta" => "マゼンタ",
        "Tan" => "タン",
        "Green" => "グリーン",
        "Brown" => "ブラウン",
        "Yellow" => "イエロー",
        _ => return None,
    })
}

/// A built-in export preset's description in Japanese (user presets keep the text the user wrote).
/// The descriptions are short comma-separated specs ("H.264 1920×1080, VBR 1 pass, 20 Mbps
/// target, AAC 320 kbps"), translated phrase by phrase.
pub fn preset_description(d: &str) -> std::borrow::Cow<'_, str> {
    if !is_japanese() {
        return d.into();
    }
    preset_description_ja(d).into()
}

fn preset_description_ja(d: &str) -> String {
    let whole = match d {
        "Avid-style OP-Atom: DNxHR HQ picture file plus one 24-bit 48 kHz PCM file per channel (_A1, _A2…)" => {
            Some("Avid 形式の OP-Atom: DNxHR HQ の映像ファイルと、チャンネルごとの 24 ビット 48 kHz PCM ファイル(_A1、_A2…)")
        }
        "Numbered PNG stills at the sequence's frame size" => Some("連番の PNG 静止画(シーケンスと同じフレームサイズ)"),
        "Numbered TIFF stills (RGB, 8-bit)" => Some("連番の TIFF 静止画(RGB、8 ビット)"),
        "Numbered BMP stills (24-bit)" => Some("連番の BMP 静止画(24 ビット)"),
        "Looping GIF, 640×360 at 15 fps" => Some("ループする GIF、640×360・15 fps"),
        _ => None,
    };
    if let Some(ja) = whole {
        return ja.to_string();
    }
    // longest phrases first, so a short one doesn't eat part of a longer one
    const PHRASES: &[(&str, &str)] = &[
        ("at the sequence's frame size and rate", "(シーケンスと同じフレームサイズとフレームレート)"),
        ("bitrate adapts to the frame size", "ビットレートはフレームサイズに合わせて変化"),
        ("9:16 portrait for short-form social video", "9:16 縦型(ショート動画向け)"),
        ("1:1 square feed post", "1:1 正方形(フィード投稿)"),
        ("4:5 portrait feed post", "4:5 縦型(フィード投稿)"),
        ("4:5 portrait feed video", "4:5 縦型(フィード動画)"),
        ("for video sharing sites", "(動画共有サイト向け)"),
        ("loudness normalized to", "音量をそろえる:"),
        ("fast software encode", "高速ソフトウェアエンコード"),
        ("with alpha channel", "アルファチャンネル付き"),
        ("scaled to fill", "画面いっぱいに拡大"),
        ("start timecode", "開始タイムコード付き"),
        ("bits per pixel", "ビット/ピクセル"),
        ("9:16 portrait", "9:16 縦型"),
        ("16:9 landscape", "16:9 横型"),
        ("long GOP", "ロング GOP"),
        ("(lossless)", "(ロスレス)"),
        ("Mbps target", "Mbps(目標)"),
        ("Mbps average", "Mbps(平均)"),
        ("1 pass", "1 パス"),
        ("2 pass", "2 パス"),
        ("stereo", "ステレオ"),
        ("-bit", " ビット"),
    ];
    let mut out = d.to_string();
    for (en, ja) in PHRASES {
        out = out.replace(en, ja);
    }
    out.replace("; ", "、").replace(", ", "、").replace(" (", "(")
}

/// Text drawn by the panels' own helpers (rows, sections, switches, sliders, dialog fields). The
/// helpers keep the English text as the automation label and show this. Falls back to the
/// export and settings dictionaries, then to [`tr`].
pub fn tr_ui(s: &str) -> &str {
    if !is_japanese() {
        return s;
    }
    let ja = tr_ui_ja(s);
    remember(s, ja);
    ja
}

fn tr_ui_ja(s: &str) -> &str {
    match s {
        "Furigana from 《 》 marks" => "《 》の読みをふりがなにする",
        "Remove silences" => "無音部分を詰める",
        "Add captions from the transcript" => "文字起こしから字幕を付ける",
        "A vertical version with the silences removed and captions; the original is not changed." => {
            "無音を詰めて字幕を付けた縦型バージョンを作ります。元のシーケンスは変更しません。"
        }
        "Auto Edit" => "自動編集",
        "Make Cover Image" => "カバー画像を作成",
        "Footage" => "素材",
        "Video files, one per line:" => "動画ファイル（1 行に 1 つ）:",
        "Add Files…" => "ファイルを追加…",
        "Browse…" => "参照…",
        "Order:" => "並び順:",
        "Shooting time" => "撮影日時",
        "File name" => "ファイル名",
        "As listed" => "リストの順",
        "Talk / Vlog" => "トーク / Vlog",
        "Gaming" => "ゲーム実況",
        "Variety" => "バラエティ",
        "Cooking" => "料理",
        "Travel" => "旅行",
        "Unboxing / Review" => "開封 / レビュー",
        "Cut pauses (jump cuts)" => "間をカットする（ジャンプカット）",
        "Transcribe the speech" => "音声を文字起こしする",
        "Add captions" => "字幕を付ける",
        "Transitions between clips" => "クリップの間にトランジション",
        "Colour look of the style" => "スタイルのカラールック",
        "Background music (file or folder):" => "BGM（ファイルまたはフォルダー）:",
        "Lower the music under the voice" => "声の間は BGM を下げる",
        "Narration text (AI voice):" => "ナレーション原稿（AI 音声）:",
        "Short video:" => "ショート動画:",
        "Make a cover image" => "カバー画像を作る",
        "Add an end screen" => "終了画面を追加",
        "Saved settings:" => "保存した設定:",
        "(none)" => "（なし）",
        "Setting name:" => "設定の名前:",
        "Save Settings…" => "設定を保存…",
        "Cover title:" => "カバーのタイトル:",
        "Push in on jump cuts (talk styles)" => "ジャンプカットでズームする（トーク系スタイル）",
        "Add chapter markers (YouTube chapters)" => "チャプターマーカーを付ける（YouTube チャプター）",
        "Make a highlight short" => "見どころショートを作る",
        "Highlight length:" => "見どころの長さ:",
        "Zoom Jump Cuts" => "ジャンプカットをズーム",
        "Add Chapters Automatically" => "チャプターを自動で追加",
        "Make Highlight Short" => "見どころショートを作成",
        "Make Several Shorts" => "ショートをまとめて作成",
        "Add Opening Hook" => "冒頭フックを追加",
        "Add B-roll Automatically" => "B ロールを自動で追加",
        "Add Reaction Effects" => "リアクション演出を追加",
        "Sound effect" => "効果音",
        "Punch-in zoom" => "パンチインズーム",
        "Zoom to:" => "ズーム倍率:",
        "Emphasized caption" => "強調字幕",
        "Sound effects (folder):" => "効果音（フォルダー）:",
        "Reaction effects (sound effects, zoom, emphasized captions)" => "リアクション演出（効果音・ズーム・強調字幕）",
        "Where somebody shouts or laughs (loud bursts, exclamations in the transcript): a sound, a quick zoom and a bigger caption. Without a folder the sounds are made by the editor." => {
            "叫び声や笑い声（大きな音の山、文字起こしの感嘆語）の場所に、効果音・素早いズーム・大きな字幕を付けます。フォルダーを指定しない場合は、効果音をエディター内で作ります。"
        }
        "Make Thumbnail Candidates" => "サムネイル候補を作成",
        "Caption Colours by Speaker" => "話者ごとに字幕の色を分ける",
        "Light up the spoken word (karaoke captions)" => "しゃべっている単語を光らせる（カラオケ字幕）",
        "Cut retakes (a phrase said again; the last take stays)" => "言い直し・取り直しをカット（最後のテイクを残す）",
        "The media are several cameras recorded at the same time" => "素材は同時に撮った複数カメラ",
        "A colour and side for each speaker" => "話者ごとに色と左右を分ける",
        "Opening hook (the best moment first)" => "冒頭フック（いちばんの見どころを最初に）",
        "Hook length:" => "フックの長さ:",
        "B-roll (folder):" => "B ロール（フォルダー）:",
        "Make several shorts" => "ショートをまとめて作る",
        "How many:" => "本数:",
        "Thumbnail candidates" => "サムネイル候補",
        "Export for Platforms" => "各サイト向けに書き出す",
        "Write Video Description" => "動画の説明文を作成",
        "Write the video description text" => "動画の説明文を書き出す",
        "Export for each site" => "各サイト向けに書き出す",
        "YouTube" => "YouTube",
        "YouTube Shorts" => "YouTube ショート",
        "TikTok" => "TikTok",
        "Instagram Reels" => "Instagram リール",
        "Instagram Feed (4:5)" => "Instagram フィード（4:5）",
        "X (Twitter)" => "X（Twitter）",
        "Folder:" => "フォルダー:",
        "Also make thumbnail candidates (YouTube)" => "サムネイル候補も作る（YouTube）",
        "Tick at least one site." => "書き出すサイトを 1 つ以上選んでください。",
        "Summary of what is said" => "話した内容の要約",
        "Summary lines:" => "要約の行数:",
        "Chapters (0:00 list)" => "チャプター（0:00 の一覧）",
        "Music credits" => "使用音源のクレジット",
        "Hashtags" => "ハッシュタグ",
        "Save to (file):" => "保存先（ファイル）:",
        "One file per site, each in its own shape, size and loudness (-14 LUFS). The vertical version is made from this sequence once. Without a folder, files go next to the project." => {
            "サイトごとに 1 ファイル、それぞれの縦横比・サイズ・音量（-14 LUFS）で書き出します。縦長版はこのシーケンスから 1 度だけ作ります。フォルダー未指定ならプロジェクトの隣に保存します。"
        }
        "A text file for the description box. The summary picks sentences from the transcript; nothing is generated. Without a path it is saved next to the project." => {
            "説明欄に貼るテキストファイルです。要約は文字起こしから文を選ぶだけで、文章は生成しません。保存先未指定ならプロジェクトの隣に保存します。"
        }
        "The liveliest parts that do not overlap, each as a new sequence of its own; the original is not changed." => {
            "重ならない盛り上がり部分を、それぞれ新しいシーケンスにします。元のシーケンスは変更しません。"
        }
        "A copy of the liveliest moment goes at the very start, as a teaser; everything else moves later." => {
            "いちばん盛り上がる場面のコピーを予告として先頭に置きます。それ以外は後ろにずれます。"
        }
        "Each clip:" => "1 本の長さ:",
        "About every:" => "間隔（目安）:",
        "Where the file name is said" => "ファイル名の言葉が出てくる所に置く",
        "Cutaway clips go on a free video track above the talk, picture only; the Project panel selection is used when no folder is given." => {
            "B ロールを、しゃべりの上の空いたビデオトラックに映像だけで置きます。フォルダーを指定しないときは、プロジェクトパネルで選んだクリップを使います。"
        }
        "Title colour:" => "タイトルの色:",
        "The most striking frames that are not near each other, each as a PNG next to the project." => {
            "互いに離れた、映えるフレームを選び、それぞれプロジェクトの隣に PNG で書き出します。"
        }
        "A colour for each speaker" => "話者ごとに色を分ける",
        "First speaker left, second right" => "1 人目を左、2 人目を右に置く",
        // --- Translate Captions / Export All Captions ---
        "Translate Captions…" => "字幕を翻訳…",
        "Translate Captions" => "字幕を翻訳",
        "Translate" => "翻訳",
        "Export All Captions…" => "すべての字幕を書き出す…",
        "Export All Captions" => "すべての字幕を書き出す",
        "Caption Translation Source" => "字幕の翻訳元",
        "Translate into:" => "翻訳先の言語:",
        "Engine:" => "エンジン:",
        "Server address:" => "サーバーのアドレス:",
        "Model:" => "モデル:",
        "Chinese (Simplified)" => "中国語（簡体字）",
        "Chinese (Traditional)" => "中国語（繁体字）",
        "Indonesian" => "インドネシア語",
        "Thai" => "タイ語",
        "Vietnamese" => "ベトナム語",
        "OpenAI-compatible server" => "OpenAI 互換サーバー",
        "Speech model (English only)" => "音声モデル（英語のみ）",
        "Break the lines for the language" => "言語に合わせて改行する",
        "Characters per line:" => "1 行の文字数:",
        "The first caption track is translated into a new caption track with the same timings and style. Leave the address empty to use Settings ▸ Media Analysis." => {
            "先頭の字幕トラックを、同じタイミングとスタイルの新しい字幕トラックに翻訳します。アドレスを空にすると、設定 ▸ メディア分析の値を使います。"
        }
        "SubRip (.srt)" => "SubRip（.srt）",
        "WebVTT (.vtt)" => "WebVTT（.vtt）",
        "One file per caption track, named after the sequence and the track's language, for uploading subtitles in several languages." => {
            "字幕トラックごとに 1 ファイルを、シーケンス名とトラックの言語名で書き出します。多言語の字幕をアップロードするときに使います。"
        }
        "Translate the captions" => "字幕を翻訳する",
        "Languages (e.g. en, ko):" => "言語（例: en, ko）:",
        "Caption translation" => "字幕の翻訳",
        "Translation engine" => "翻訳エンジン",
        "LibreTranslate address" => "LibreTranslate のアドレス",
        "Ollama address" => "Ollama のアドレス",
        "OpenAI-compatible server address" => "OpenAI 互換サーバーのアドレス",
        "Translation model" => "翻訳モデル",
        "OpenAI-compatible server (LM Studio…)" => "OpenAI 互換サーバー（LM Studio など）",
        "For every caption track of the sequence; the speakers come from the transcript." => {
            "シーケンスのすべての字幕トラックに適用します。話者は文字起こしから取ります。"
        }
        "Push-in scale:" => "ズームの拡大率:",
        "Every other piece of a run of jump cuts on V1 is pushed in, so the cuts read as a change of framing." => {
            "V1 のジャンプカットで、1 つおきのカットを少し拡大します。カットが画角の切り替えに見えるようになります。"
        }
        "Shortest chapter:" => "最短のチャプター:",
        "Replace the chapter markers there are" => "今あるチャプターマーカーを置き換える",
        "Chapter markers where the footage changes (and at pauses in one long take), titled from the transcript or the clip name." => {
            "素材が切り替わる所（長回し 1 本なら間の所）にチャプターマーカーを打ちます。タイトルは文字起こしかクリップ名から付けます。"
        }
        "Length:" => "長さ:",
        "As the sequence" => "シーケンスと同じ",
        "The liveliest part of the sequence (loud, talkative, moving) as a new sequence; the original is not changed." => {
            "シーケンスでいちばん盛り上がる部分（音が大きい・よくしゃべる・動きがある）を新しいシーケンスにします。元のシーケンスは変更しません。"
        }
        "Add" => "追加",
        "Makes a new sequence from your footage. Everything stays editable on the timeline; one undo removes it. Steps that cannot run (no speech model, no music) are skipped." => {
            "素材から新しいシーケンスを作ります。結果はすべてタイムライン上で編集でき、1 回の取り消しで元に戻せます。実行できない手順（音声認識モデルや BGM がない等）は飛ばします。"
        }
        "Title:" => "タイトル:",
        "Frames to compare:" => "比べるフレーム数:",
        "The most striking frame of the sequence is exported as a PNG next to the project." => {
            "シーケンスでいちばん映えるフレームを、プロジェクトの隣に PNG で書き出します。"
        }
        "Create" => "作成",
        "Quieter than:" => "次より小さい音量:",
        "Shortest shot:" => "最短のカット:",
        "Switch when louder by:" => "次の差で大きいと切り替え:",
        "Nobody talks below:" => "次より小さいと無音:",
        "Wide shot camera (0 = none):" => "引きのカメラ（0 = なし）:",
        "Switch the video only" => "映像だけを切り替える",
        "Each camera's own microphone decides who is talking. The wide shot covers silence and crosstalk." => {
            "各カメラのマイクの音量で話している人を判断します。無音や同時に話している間は引きのカメラにします。"
        }
        "Switch" => "切り替え",
        "Lasting at least:" => "次の長さ以上続く:",
        "Keep around sound:" => "音の前後に残す:",
        "Silent stretches of the mix are removed on every unlocked track." => "ミックスの無音区間を、ロックされていない全トラックから削除します。",
        "Aspect:" => "縦横比:",
        "Framing:" => "フレーミング:",
        "Vertical 9:16" => "縦型 9:16",
        "Square 1:1" => "正方形 1:1",
        "Vertical 4:5" => "縦型 4:5",
        "Follow the subject" => "被写体を追う",
        "Center crop" => "中央を切り出す",
        "Blurred background" => "余白をぼかしで埋める",
        "A new sequence nests this one; the original is not changed." => {
            "このシーケンスを入れ子にした新しいシーケンスを作ります。元のシーケンスは変更しません。"
        }
        "Style:" => "種類:",
        "Shape:" => "形:",
        "Strength:" => "強さ:",
        "Track:" => "追従:",
        "Mosaic" => "モザイク",
        "Blur" => "ぼかし",
        "Do not track" => "追従しない",
        "Forward" => "順方向",
        "Backward" => "逆方向",
        "Both directions" => "両方向",
        "The area appears in the middle of the picture; drag it on the Program monitor." => {
            "範囲は画面中央に表示されます。プログラムモニター上でドラッグして合わせてください。"
        }
        "Read" => "読み取り",
        "Latch" => "ラッチ",
        "Touch" => "タッチ",
        "Write" => "書き込み",
        "Off" => "オフ",
        "Edit" => "編集",
        "Dialogue" => "会話",
        "Music" => "ミュージック",
        "SFX" => "効果音",
        "Ambience" => "環境音",
        "8 Bit" => "8 ビット",
        "Stereo" => "ステレオ",
        "Mono" => "モノラル",
        "horizontal" => "水平",
        "vertical" => "垂直",
        "Copy" => "コピー",
        "Timecode" => "タイムコード",
        "Project Settings" => "プロジェクト設定",
        "FilmCraft on getartcraft.com" => "getartcraft.com の FilmCraft",
        "Feet + Frames 16mm" => "フィート + フレーム 16mm",
        "Feet + Frames 35mm" => "フィート + フレーム 35mm",
        "Frames" => "フレーム",
        "General" => "一般",
        "Effect" => "エフェクト",
        "Clip Fx Editor" => "クリップ Fx エディター",
        "Track Fx Editor" => "トラック Fx エディター",
        "Response" => "レスポンス",
        "Master Gain" => "マスターゲイン",
        "Transfer curve" => "伝達曲線",
        "Crossover" => "クロスオーバー",
        "Solo" => "ソロ",
        "Bypass" => "バイパス",
        "Thr" => "しきい値",
        "Ratio" => "レシオ",
        "Att" => "アタック",
        "Rel" => "リリース",
        "Gain" => "ゲイン",
        "Output Gain" => "出力ゲイン",
        "Limiter" => "リミッター",
        "Link Channels" => "チャンネルをリンク",
        "Limiter Threshold" => "リミッターのしきい値",
        "Limiter Release" => "リミッターのリリース",
        "Auto Gate" => "オートゲート",
        "Threshold" => "しきい値",
        "Attack" => "アタック",
        "Release" => "リリース",
        "Hold" => "ホールド",
        "Compressor" => "コンプレッサー",
        "Auto Makeup" => "自動メイクアップ",
        "Makeup" => "メイクアップ",
        "Expander" => "エクスパンダー",
        "Soft Clip" => "ソフトクリップ",
        "Paste Attributes" => "属性をペースト",
        "Remove Attributes" => "属性を削除",
        "New Offline File" => "新規オフラインファイル",
        "New Color Matte" => "新規カラーマット",
        "Clip Speed / Duration" => "クリップ速度・デュレーション",
        "Format:" => "形式:",
        "New Caption Track" => "新規キャプショントラック",
        "Sequence Settings" => "シーケンス設定",
        "Add Tracks" => "トラックを追加",
        "Nested Sequence Name" => "ネストされたシーケンス名",
        "Chapter Marker" => "チャプターマーカー",
        "New Sequence" => "新規シーケンス",
        "Sample Rate:" => "サンプルレート:",
        "Video Tracks:" => "ビデオトラック:",
        "Audio Tracks:" => "オーディオトラック:",
        "Speed:" => "速度:",
        "Reverse Speed" => "逆再生",
        "Ripple Edit, Shifting Trailing Clips" => "後続のクリップをシフトしてリップル編集",
        "Time Interpolation" => "時間補間",
        "Frame Sampling" => "フレームサンプリング",
        "Frame Blending" => "フレームブレンド",
        "Optical Flow" => "オプティカルフロー",
        "New Bars and Tone" => "新規カラーバー＆トーン",
        "New Black Video" => "新規ブラックビデオ",
        "Adjustment Layer" => "調整レイヤー",
        "New Transparent Video" => "新規透明ビデオ",
        "Universal Counting Leader Setup" => "ユニバーサルカウントリーダー設定",
        "Make Subclip" => "サブクリップを作成",
        "Edit Subclip" => "サブクリップを編集",
        "Modify Clip: Audio Channels" => "クリップを変更: オーディオチャンネル",
        "Modify Clip: Timecode" => "クリップを変更: タイムコード",
        "Frame Hold Options" => "フレーム保持オプション",
        "Field Options" => "フィールドオプション",
        "Save Project" => "プロジェクトを保存",
        "In Point" => "インポイント",
        "Out Point" => "アウトポイント",
        "Playhead" => "再生ヘッド",
        "Source Timecode" => "ソースタイムコード",
        "Sequence Time" => "シーケンス時間",
        "Tape Name" => "テープ名",
        "Scale Attribute Times" => "属性の時間をスケール",
        "File Name:" => "ファイル名:",
        "Clip Name:" => "クリップ名:",
        "Tape Name:" => "テープ名:",
        "Description:" => "説明:",
        "Width:" => "幅:",
        "Height:" => "高さ:",
        "Frame Rate:" => "フレームレート:",
        "Media Start:" => "メディア開始:",
        "Duration:" => "デュレーション:",
        "Name:" => "名前:",
        "Start:" => "開始:",
        "End:" => "終了:",
        "Restrict Trims To Subclip Boundaries" => "トリムをサブクリップの範囲内に制限",
        "Convert to Master Clip" => "マスタークリップに変換",
        "Set Timecode:" => "タイムコードを設定:",
        "Use the file's timecode" => "ファイルのタイムコードを使用",
        "Hold On" => "保持位置",
        "Timecode:" => "タイムコード:",
        "Hold Filters" => "フィルターを保持",
        "Reverse Field Dominance" => "フィールドの優先順位を反転",
        "Always Deinterlace" => "常にインターレースを解除",
        "No Fields (Progressive Scan)" => "フィールドなし(プログレッシブスキャン)",
        "Upper Field First" => "上位フィールド優先",
        "Lower Field First" => "下位フィールド優先",
        "Auto (file metadata, else measured from the pictures)" => "自動(ファイルのメタデータ、無ければ映像から判定)",
        "Detect from Pictures" => "映像から判定",
        "Detect Field Order" => "フィールドオーダーを判定",
        "VHS Repair" => "VHS 修復",
        "Analyze VHS Capture" => "VHS キャプチャを解析",
        "Repair this capture" => "このキャプチャを修復",
        "Head-switching lines (bottom):" => "ヘッド切替ノイズの行数(下端):",
        "Fill with black" => "黒で埋める",
        "Repeat the last clean line" => "最後のきれいな行を繰り返す",
        "Chroma delay (pixels):" => "色ずれ(画素):",
        "Black level:" => "黒レベル:",
        "White level:" => "白レベル:",
        "Analyze Pictures" => "映像を解析",
        "Chroma bleed (pixels):" => "色にじみ(画素):",
        "Noise reduction:" => "ノイズ除去:",
        "Straighten line jitter" => "横揺れを補正",
        "Fill dropouts" => "ドロップアウトを埋める",
        "Remove dot crawl" => "ドットクロールを消す",
        "Even out flicker" => "ちらつきを抑える",
        "Flicker Removal" => "フリッカー除去",
        "Use file metadata" => "ファイルのメタデータを使用",
        "All Empty Tracks" => "空のトラックすべて",
        "Join the ArtCraft Discord" => "ArtCraft の Discord に参加",
        "Source code on GitHub" => "GitHub のソースコード",
        "Report an issue" => "問題を報告",
        "Linear" => "リニア",
        "Bezier" => "ベジェ",
        "Auto Bezier" => "自動ベジェ",
        "Continuous Bezier" => "連続ベジェ",
        "Ease In" => "イーズイン",
        "Ease Out" => "イーズアウト",
        "Transform" => "トランスフォーム",
        "Anchor point" => "アンカーポイント",
        "Crop" => "クロップ",
        "Obsolete" => "旧バージョン",
        "Color Correction" => "カラー補正",
        "Blur & Sharpen" => "ブラー&シャープ",
        "Distort" => "ディストーション",
        "Generate" => "描画",
        "Keying" => "キーイング",
        "Noise & Grain" => "ノイズ&グレイン",
        "Perspective" => "遠近",
        "Stylize" => "スタイライズ",
        "Time" => "時間",
        "Transition" => "トランジション",
        "Utility" => "ユーティリティ",
        "Dissolve" => "ディゾルブ",
        "Wipe" => "ワイプ",
        "Zoom" => "ズーム",
        "Page Peel" => "ページピール",
        "Crossfade" => "クロスフェード",
        "Cinematic" => "シネマティック",
        "Monochrome" => "モノクロ",
        "Temperature" => "色温度",
        "Clean" => "クリーン",
        "Browse" => "参照",
        "Multiple Clips Selected" => "複数のクリップを選択中",
        "(Custom)" => "(カスタム)",
        "Reduce Noise" => "ノイズを軽減",
        "Reduce Rumble" => "雑音を削減",
        "DeHum" => "ハムノイズ音を除去",
        "DeEss" => "歯擦音を除去",
        "Reduce Reverb" => "リバーブを低減",
        "Dynamics" => "ダイナミクス",
        "Amount" => "適用量",
        "Enhance Speech" => "スピーチを強調",
        "Low Tone" => "低音",
        "High Tone" => "高音",
        "Mix" => "ミックス",
        "Reverb" => "リバーブ",
        "Stereo Width" => "ステレオ幅",
        "Pan" => "パン",
        "Auto-Match" => "自動一致",
        "Not matched yet" => "まだ一致させていません",
        "Sensitivity" => "感度",
        "Reduce By" => "ダッキング適用量",
        "Fades" => "フェード",
        "Generate Keyframes" => "キーフレームを生成",
        "Clip Volume" => "クリップボリューム",
        "Mute" => "ミュート",
        "All Events" => "すべてのイベント",
        "Warnings and Errors" => "警告とエラー",
        "Errors Only" => "エラーのみ",
        "Job" => "ジョブ",
        "Cancelled" => "キャンセルしました",
        "Done" => "完了",
        "Ready" => "準備完了",
        "Burn Captions Into Video" => "キャプションをビデオに焼き付け",
        "Create Sidecar File" => "サイドカーファイルを作成",
        "SubRip Subtitle (.srt)" => "SubRip 字幕 (.srt)",
        "Uncompressed (PCM)" => "非圧縮 (PCM)",
        "Image Overlay" => "画像オーバーレイ",
        "PNG or JPEG file" => "PNG または JPEG ファイル",
        "Name Overlay" => "名前オーバーレイ",
        "Name" => "名前",
        "Timecode Overlay" => "タイムコードオーバーレイ",
        "Prefix" => "プレフィックス",
        "Video Limiter" => "ビデオリミッター",
        "Loudness Normalization" => "ラウドネスの正規化",
        "Search presets" => "プリセットを検索",
        "Favorites only" => "お気に入りのみ",
        "Export presets" => "プリセットを書き出し",
        "Web & Social" => "Web とソーシャル",
        "Text layer" => "テキストレイヤー",
        "Layers" => "レイヤー",
        "New Rectangle" => "新規長方形",
        "Toggle visibility" => "表示／非表示を切り替え",
        "Template Properties" => "テンプレートのプロパティ",
        "Align and Transform" => "整列と変形",
        "Align Left" => "左揃え",
        "Align Center Horizontally" => "水平方向中央揃え",
        "Align Right" => "右揃え",
        "Align Top" => "上揃え",
        "Align Center Vertically" => "垂直方向中央揃え",
        "Align Bottom" => "下揃え",
        "Source Text" => "ソーステキスト",
        "Bold" => "ボールド",
        "Italic" => "イタリック",
        "Bold Italic" => "ボールドイタリック",
        "Left Align Text" => "テキストを左揃え",
        "Center Align Text" => "テキストを中央揃え",
        "Right Align Text" => "テキストを右揃え",
        "Justify" => "均等配置",
        "Tracking" => "トラッキング",
        "Leading" => "行送り",
        "Baseline Shift" => "ベースラインシフト",
        "Text Box Width" => "テキストボックスの幅",
        "Faux Bold" => "太字",
        "All Caps" => "オールキャップス",
        "Small Caps" => "スモールキャップス",
        "Underline" => "下線",
        "Kerning" => "カーニング",
        "Size" => "サイズ",
        "Corner Radius" => "角丸の半径",
        "Polygon Sides" => "多角形の辺の数",
        "Stroke" => "ストローク",
        "Stroke 2" => "ストローク 2",
        "   Opacity" => "   不透明度",
        "   Size" => "   サイズ",
        "   Corner Radius" => "   角丸の半径",
        "   Angle" => "   角度",
        "   Distance" => "   距離",
        "   Blur" => "   ブラー",
        "Category" => "カテゴリ",
        "Install" => "インストール",
        "Intro Duration" => "イントロの長さ",
        "Outro Duration" => "アウトロの長さ",
        "Roll" => "ロール",
        "Start Off Screen" => "画面外から開始",
        "End Off Screen" => "画面外で終了",
        "Pin To" => "ピン留め先",
        "Pinned Edges" => "ピン留めする辺",
        "FilmCraft Graphics Template" => "FilmCraft グラフィックテンプレート",
        "Description" => "説明",
        "Replace" => "置換",
        "With" => "置換後",
        "OMF Export Settings" => "OMF 書き出し設定",
        "AAF Export Settings" => "AAF 書き出し設定",
        "Encapsulate" => "カプセル化",
        "Separate Audio" => "オーディオを分離",
        "Embed" => "埋め込み",
        "Separate Files" => "別ファイル",
        "Link to Media" => "メディアにリンク",
        "Trim audio files" => "オーディオファイルをトリム",
        "Render audio clip effects" => "オーディオクリップエフェクトをレンダリング",
        "Basic Correction" => "基本補正",
        "Creative" => "クリエイティブ",
        "Curves" => "カーブ",
        "HDR Range" => "HDR 範囲",
        "Color Wheels & Match" => "カラーホイールとカラーマッチ",
        "HSL Secondary" => "HSL セカンダリ",
        "Vignette" => "ビネット",
        "Create ellipse mask" => "楕円形マスクを作成",
        "Create 4-point polygon mask" => "4 点の多角形マスクを作成",
        "Free draw bezier" => "ベジェのペンマスクを作成",
        "Track selected mask backward" => "選択したマスクを逆方向にトラック",
        "Track selected mask backward 1 frame" => "選択したマスクを 1 フレーム逆方向にトラック",
        "Track selected mask forward 1 frame" => "選択したマスクを 1 フレーム順方向にトラック",
        "Track selected mask forward" => "選択したマスクを順方向にトラック",
        "Go Back" => "戻る",
        "Go Forward" => "進む",
        "Thumbnail View" => "サムネール表示",
        "Favorites" => "お気に入り",
        "Local Drives" => "ローカルドライブ",
        "Network" => "ネットワーク",
        "Recent Directories" => "最近使用したディレクトリ",
        "Remove from Favorites" => "お気に入りから削除",
        "Media Duration" => "メディアデュレーション",
        "Video Info" => "ビデオ情報",
        "Audio Info" => "オーディオ情報",
        "Edit Columns…" => "列を編集…",
        "Import as Image Sequence" => "画像シーケンスとして読み込み",
        "New Media Browser Panel" => "新規メディアブラウザーパネル",
        "Create Folder For Imported Projects" => "読み込んだプロジェクト用のフォルダーを作成",
        "Allow Duplicate Media During Project Import" => "プロジェクト読み込み時にメディアの重複を許可",
        "Refresh" => "更新",
        "Offline" => "オフライン",
        "Missing" => "見つかりません",
        "Nothing found with that name." => "その名前のファイルは見つかりませんでした。",
        "Create Search Bin" => "検索ビンを作成",
        "Edit Offline File" => "オフラインファイルを編集",
        "Source Settings" => "ソース設定",
        "Update Metadata" => "メタデータを更新",
        "Scene Edit Detection" => "シーン編集の検出",
        "Analyze" => "分析",
        "Normalize Mix Track" => "ミックストラックをノーマライズ",
        "Simplify Sequence" => "シーケンスを簡略化",
        "Simplify" => "簡略化",
        "Transcribe Sequence" => "シーケンスを文字起こし",
        "Transcribe" => "文字起こし",
        "Save as Template" => "テンプレートとして保存",
        "Flash Cue Marker" => "Flash キューマーカー",
        "Logs" => "ログ",
        "FilmCraft Logs" => "FilmCraft ログ",
        "FilmCraft Project" => "FilmCraft プロジェクト",
        "Find in:" => "検索対象:",
        "Search:" => "検索:",
        "Clip Names and Markers" => "クリップ名とマーカー",
        "Clip Names" => "クリップ名",
        "All" => "すべて",
        "Any" => "いずれか",
        "Case Sensitive" => "大文字と小文字を区別",
        "Find:" => "検索:",
        "Scratch Disks" => "スクラッチディスク",
        "Ingest Settings" => "インジェスト設定",
        "Captured and Generated:" => "キャプチャおよび生成したファイル:",
        "Video Previews:" => "ビデオプレビュー:",
        "Audio Previews:" => "オーディオプレビュー:",
        "Project Auto Save:" => "プロジェクトの自動保存:",
        "Transcode" => "トランスコード",
        "Create Proxies" => "プロキシを作成",
        "Copy and Create Proxies" => "コピーしてプロキシを作成",
        "Action:" => "アクション:",
        "Renderer:" => "レンダラー:",
        "Display Format:" => "表示形式:",
        "Audio Samples" => "オーディオサンプル",
        "Milliseconds" => "ミリ秒",
        "Capture Format:" => "キャプチャ形式:",
        "Title Safe Area" => "タイトルセーフエリア",
        "Action Safe Area" => "アクションセーフエリア",
        "File Path" => "ファイルパス",
        "Type" => "種類",
        "File Size" => "ファイルサイズ",
        "Total Duration" => "合計デュレーション",
        "Average Data Rate" => "平均データレート",
        "Colour" => "カラー",
        "Media Name:" => "メディア名:",
        "Scene:" => "シーン:",
        "Shot/Take:" => "ショット／テイク:",
        "Log Note:" => "ログノート:",
        "Ordering:" => "並び順:",
        "Sort Order" => "並べ替え順",
        "Selection Order" => "選択順",
        "Placement:" => "配置:",
        "Sequentially" => "連続して",
        "At Unnumbered Markers" => "番号なしマーカーの位置",
        "Method:" => "方法:",
        "Insert Edit" => "インサート編集",
        "Overwrite Edit" => "上書き編集",
        "Clip Overlap:" => "クリップの重なり:",
        "Frames per Still:" => "静止画あたりのフレーム数:",
        "Apply Default Audio Transition" => "デフォルトのオーディオトランジションを適用",
        "Apply Default Video Transition" => "デフォルトのビデオトランジションを適用",
        "Ignore Audio" => "オーディオを無視",
        "Ignore Video" => "ビデオを無視",
        "Apply a cut at each detected cut point" => "検出した各カットポイントでカットを適用",
        "Create a subclip for each detected cut point" => "検出した各カットポイントでサブクリップを作成",
        "Generate clip markers at each detected cut point" => "検出した各カットポイントにクリップマーカーを生成",
        "Normalize Mix Track to:" => "ミックストラックのノーマライズ先:",
        "Sequence Name:" => "シーケンス名:",
        "Disabled clips" => "無効なクリップ",
        "Empty tracks" => "空のトラック",
        "Gaps" => "ギャップ",
        "Video effects" => "ビデオエフェクト",
        "Audio effects" => "オーディオエフェクト",
        "Text (graphics and captions)" => "テキスト(グラフィックとキャプション)",
        "Move clips to the lowest track possible" => "クリップを可能な限り下のトラックへ移動",
        "Keep:" => "保持:",
        "Video and Audio" => "ビデオとオーディオ",
        "Video Only" => "ビデオのみ",
        "Audio Only" => "オーディオのみ",
        "Language:" => "言語:",
        "Audio analysis:" => "オーディオ分析:",
        "Recognize when different speakers are talking" => "話者の違いを認識",
        "Template Name:" => "テンプレート名:",
        "Comments:" => "コメント:",
        "Decoders" => "デコーダー",
        "Containers" => "コンテナ",
        "Export formats" => "書き出し形式",
        "Marker" => "マーカー",
        "Type:" => "種類:",
        "Codec:" => "コーデック:",
        "Audio:" => "オーディオ:",
        "Settings:" => "設定:",
        "Playhead:" => "再生ヘッド:",
        "Go to In Point" => "インポイントへ移動",
        "Go to Out Point" => "アウトポイントへ移動",
        "Play-Stop Toggle (Space)" => "再生／停止 (Space)",
        "Record (voice-over on the record-enabled track)" => "録音(録音が有効なトラックにボイスオーバー)",
        "Guides" => "ガイド",
        "Set" => "設定",
        "Set the reference to the playhead" => "リファレンスを再生ヘッドに設定",
        "Reference: next frame" => "リファレンス: 次のフレーム",
        "Reference: previous frame" => "リファレンス: 前のフレーム",
        "Add Guide" => "ガイドを追加",
        "Save Guides as Template" => "ガイドをテンプレートとして保存",
        "Manage Guides" => "ガイドを管理",
        "Waveform (RGB)" => "波形 (RGB)",
        "Waveform (Luma)" => "波形 (ルミナンス)",
        "Parade (RGB)" => "パレード (RGB)",
        "Vectorscope (YUV)" => "ベクトルスコープ (YUV)",
        "Vectorscope + Waveform YC" => "ベクトルスコープ + 波形 YC",
        "Four Scopes (YUV, float, no clamp)" => "4 スコープ (YUV、float、クランプなし)",
        "Four Scopes (RGB, 8 bit)" => "4 スコープ (RGB、8 ビット)",
        "HLS Vectorscope + Histogram" => "HLS ベクトルスコープ + ヒストグラム",
        "Current Time" => "現在の時間",
        "Media Time" => "メディア時間",
        "Duration" => "デュレーション",
        "In/Out Duration" => "イン／アウトのデュレーション",
        "Remaining" => "残り時間",
        "Active Monitor" => "アクティブなモニター",
        "Effect presets" => "エフェクトプリセット",
        "Anchor to In Point" => "インポイントを基準",
        "Anchor to Out Point" => "アウトポイントを基準",
        "Without keyframes" => "キーフレームなし",
        "Media Type" => "メディアの種類",
        "Media Start" => "メディア開始",
        "Media End" => "メディア終了",
        "Date Created" => "作成日",
        "Refresh Project" => "プロジェクトを更新",
        "New Bin From Selection" => "選択項目から新規ビン",
        "New Search Bin" => "新規検索ビン",
        "New Project Shortcut" => "新規プロジェクトショートカット",
        "Freeform" => "フリーフォーム",
        "Preview Area" => "プレビュー領域",
        "Thumbnails" => "サムネール",
        "Thumbnails show effects applied" => "サムネールにエフェクトを反映",
        "Thumbnail controls for all pointing devices" => "すべてのポインティングデバイスでサムネールコントロールを表示",
        "Freeform View Options" => "フリーフォーム表示オプション",
        "Grid spacing" => "グリッド間隔",
        "Default clip size" => "デフォルトのクリップサイズ",
        "Snap to grid" => "グリッドにスナップ",
        "Show clip names" => "クリップ名を表示",
        "Show durations" => "デュレーションを表示",
        "Search fields" => "フィールドを検索",
        "Add Property…" => "プロパティを追加…",
        "Move up" => "上へ移動",
        "Move down" => "下へ移動",
        "Restore" => "復元",
        "Overwrite with Current View" => "現在の表示で上書き",
        "Media missing" => "メディアが見つかりません",
        "Unreadable" => "読み取れません",
        "Larger" => "大きく",
        "Smaller" => "小さく",
        "Step Back 1 Frame" => "1 フレーム戻る",
        "Step Forward 1 Frame" => "1 フレーム進む",
        "Match Playhead" => "再生ヘッドに合わせる",
        "Gang to Program" => "プログラムに連動",
        "Clamp Signal" => "信号をクランプ",
        "Parade Type" => "パレードの種類",
        "Waveform Type" => "波形の種類",
        "Vectorscope Targets" => "ベクトルスコープのターゲット",
        "Colour Space" => "カラースペース",
        "Brightness" => "明るさ",
        "Signal Scale" => "信号スケール",
        "System Default" => "システムデフォルト",
        "Remove Row" => "行を削除",
        "Add Row" => "行を追加",
        "Play Around Edit (Space loops, Shift+K once)" => "編集点の前後を再生(Space でループ、Shift+K で 1 回)",
        "Apply Default Transitions" => "デフォルトのトランジションを適用",
        "Apply Default Transitions to Selection (Shift+D)" => "選択項目にデフォルトのトランジションを適用 (Shift+D)",
        "Voice-over recording stopped (nothing recorded)" => "ボイスオーバー録音を停止しました(録音なし)",
        "Post-roll" => "ポストロール",
        "Countdown Sound Cues" => "カウントダウンの効果音",
        "Position" => "位置",
        "Opacity" => "不透明度",
        "Scale" => "スケール",
        "Rotation" => "回転",
        "Volume" => "ボリューム",
        "Level" => "レベル",
        "Left" => "左",
        "Right" => "右",
        "Top" => "上",
        "Bottom" => "下",
        "Font" => "フォント",
        "Font Style" => "フォントスタイル",
        "Font Size" => "フォントサイズ",
        "Fill" => "塗り",
        "Background" => "背景",
        "Shadow" => "シャドウ",
        "Shape" => "シェイプ",
        "Style" => "スタイル",
        "Alignment" => "整列",
        "Motion" => "モーション",
        "Time Remapping" => "タイムリマップ",
        "Channel Volume" => "チャンネルボリューム",
        "Panner" => "パンナー",
        "Cancel" => "キャンセル",
        "Close" => "閉じる",
        "Reset" => "リセット",
        "Delete Layer" => "レイヤーを削除",
        "All Categories" => "すべてのカテゴリ",
        "Remove" => "削除",
        "Show finished jobs" => "完了したジョブを表示",
        "Clear All" => "すべて消去",
        "Video" => "ビデオ",
        "Audio" => "オーディオ",
        _ => {
            let e = tr_export(s);
            if e != s { e } else { tr_settings(s) }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// (The language is process-wide: this test only reads the vocabulary it adds itself.)
    #[test]
    fn english_of_translates_known_text_and_leaves_names_alone() {
        remember("Play", "再生テスト");
        remember("Program", "プログラムテスト");
        remember("Step Back 1 Frame", "1 コマ戻るテスト");
        assert_eq!(english_of("Play"), "Play");
        assert_eq!(english_of("再生テスト"), "Play");
        assert_eq!(english_of("再生テスト (Space)"), "Play (Space)");
        assert_eq!(english_of("Ctrl+Down (プログラムテスト),  Ctrl+Up (プログラムテスト)"), "Ctrl+Down (Program),  Ctrl+Up (Program)");
        assert_eq!(english_of("1 コマ戻るテスト / Undo ()"), "Step Back 1 Frame / Undo ()");
        // a name the user typed is not UI text, even when part of it is
        assert_eq!(english_of("夕焼けのカット"), "夕焼けのカット");
        assert_eq!(english_of("再生テスト用の素材"), "再生テスト用の素材");
        assert_eq!(english_of("再生テスト用の素材"), "再生テスト用の素材", "the same from the cache");
        assert_eq!(english_of(""), "");
    }

    #[test]
    fn label_names_and_preset_descriptions_in_japanese() {
        assert_eq!(label_name_ja("Iris"), Some("アイリス"));
        assert_eq!(label_name_ja("Mango"), Some("マンゴー"));
        assert_eq!(label_name_ja("My Label"), None, "a name the user typed stays");
        for l in filmcraft_project::Label::ALL {
            assert!(label_name_ja(l.name()).is_some(), "{} has a Japanese name", l.name());
        }
        assert_eq!(
            preset_description_ja("H.264 9:16 portrait, scaled to fill, VBR 1 pass, 10 Mbps, loudness normalized to −14 LUFS"),
            "H.264 9:16 縦型、画面いっぱいに拡大、VBR 1 パス、10 Mbps、音量をそろえる: −14 LUFS"
        );
        assert_eq!(preset_description_ja("WAV, stereo 48 kHz 24-bit PCM"), "WAV、ステレオ 48 kHz 24 ビット PCM");
        assert_eq!(preset_description_ja("Numbered BMP stills (24-bit)"), "連番の BMP 静止画(24 ビット)");
        // every built-in description loses its English phrases
        for p in filmcraft_engine::export::builtin_presets() {
            let ja = preset_description_ja(&p.description);
            for en in ["portrait", "scaled to fill", "pass,", "bits per pixel", "stereo", "-bit", "loudness"] {
                assert!(!ja.contains(en), "{:?} → {ja:?} still has {en:?}", p.description);
            }
        }
    }

    #[test]
    fn language_of_a_preference() {
        assert_eq!(Language::from_pref("en", None), Language::English);
        assert_eq!(Language::from_pref("ja", Some("en-US")), Language::Japanese);
        assert_eq!(Language::from_pref("auto", Some("ja-JP")), Language::Japanese);
        assert_eq!(Language::from_pref("auto", Some("de-DE")), Language::English);
        assert_eq!(Language::from_pref("", None), Language::Japanese);
    }
    /// Every Settings page title, group, field label, choice, note and button has Japanese text.
    #[test]
    fn settings_text_in_japanese() {
        use filmcraft_engine::settings::{Kind, Row, categories};
        fn walk(rows: &[Row], out: &mut Vec<&'static str>) {
            for r in rows {
                match r {
                    Row::Field(f) => {
                        out.push(f.label);
                        if let Kind::Choice(opts) = f.kind {
                            out.extend(opts.iter().map(|o| o.1));
                        }
                    }
                    Row::Group(title, rows) => {
                        out.push(title);
                        walk(rows, out);
                    }
                    Row::Note(n) => out.push(n),
                    Row::Button { label, .. } => out.push(label),
                    _ => {}
                }
            }
        }
        let mut words = Vec::new();
        for c in categories() {
            words.push(c.title);
            walk(c.rows, &mut words);
        }
        // numbers, units, codecs and product names read the same in Japanese
        let kept = |s: &str| {
            s.is_empty()
                || !s.chars().any(|c| c.is_ascii_alphabetic())
                || s.ends_with(" fps")
                || s.contains("% HLG")
                || ["+ Cmd", "+ Opt", "Dynamic Link", "Whisper"].iter().any(|k| s.starts_with(k))
                || ["AivisSpeech", "VOICEVOX", "LibreTranslate", "Ollama"].contains(&s)
        };
        let mut missing: Vec<&str> = words.into_iter().filter(|w| !kept(w) && tr_settings_ja(w).is_ascii()).collect();
        missing.sort_unstable();
        missing.dedup();
        assert!(missing.is_empty(), "{} Settings texts without Japanese: {missing:#?}", missing.len());
    }
}
