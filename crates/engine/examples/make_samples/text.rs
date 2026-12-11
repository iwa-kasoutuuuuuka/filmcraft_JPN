//! Words used by the samples. All of them were written for FilmCraft.

pub const OUTPUT_README: &str = "FilmCraft sample data / FilmCraft サンプルデータ\n\
\n\
cargo xtask samples が作ったファイルです。中身はすべてコードで生成した自作物です (MIT OR Apache-2.0)。\n\
どの機能にどれを使うかは docs/samples.md を見てください。projects/ の .fcproj を FilmCraft で開くと始められます。\n\
speech/ がある場合、その音声は手元の音声合成アプリで作ったもので、声ごとの規約 (CREDITS.txt) に従います。配布しないでください。\n";

/// (speaker index, text) of the sample interview; fillers and one retake are in it on purpose.
pub const INTERVIEW: &[(usize, &[&str])] = &[
    (0, &["こんにちは。", "えー", "今日は", "新しい", "公園を", "紹介します。"]),
    (1, &["よろしく", "お願いします。"]),
    (0, &["まず、", "えっと", "入口の", "花壇です。"]),
    (1, &["今日は", "今日は", "天気も", "いいですね。"]),
    (0, &["あのー", "奥には", "池も", "あります。"]),
    (1, &["また", "来たいです。"]),
];

pub const SUBTITLES: &[&str] = &[
    "これは字幕のサンプルです。",
    "時刻と本文を直せます。",
    "スタイルはまとめて変更できます。",
    "翻訳して別のトラックにできます。",
    "SRT と VTT で書き出せます。",
    "二行にしたい場合は\n改行を入れます。",
    "話者ごとに色を分けられます。",
    "映像に焼き込むこともできます。",
    "分割と結合もできます。",
    "サンプルはここまでです。",
];

/// A bar chart race over invented regions and numbers.
pub const CHART_CSV: &str = "地域,2020,2021,2022,2023,2024,2025\n\
あおば,12,18,25,31,36,44\n\
かわせ,30,31,29,34,38,39\n\
みなと,22,27,35,37,41,47\n\
やまて,8,14,19,28,40,52\n\
ひかり,17,16,21,26,30,33\n";

pub const NARRATION: &str = "ナレーター: これはナレーションのサンプル台本です。\n\
ナレーター: グラフィックとタイトルから、ナレーションを生成を開きます。\n\
ナレーター: この台本を貼り付けると、行ごとに音声が作られます。\n";
