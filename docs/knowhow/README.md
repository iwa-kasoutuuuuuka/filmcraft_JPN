# ノウハウの文書(索引)

動画化と音声合成(TTS)の知見は、すべてこのフォルダに集めます。
2026-11-12 に、別々の場所にあった文書を集め、2026-11-16 に、ほかの自作プロジェクト(TTS アプリ、動画・音声ツール)と、TTS エンジンの導入記録も加えました。
**新しい知見は、まずここを探し、あれば更新し、無ければ新しく書いて、この索引に足します。**

## 1. やりたいこと別

| やりたいこと | 読む文書 |
|---|---|
| 文章・ゲームから動画を作る(全体) | [text-to-video.md](text-to-video.md) → 詳細は [text-to-video-details.md](text-to-video-details.md) |
| 写真とナレーションだけの動画を作る | [photo-video.md](photo-video.md) |
| 読み間違い・イントネーションを直す | [tts.md](tts.md) |
| TTS エンジンを選ぶ(型・品質・速さ) | [tts-comparison.md](tts-comparison.md)、導入の罠と数値は [tts-engine-notes.md](tts-engine-notes.md) |
| 台本から誤読の候補を拾う(3 モデルの多数決) | [tts-reading-candidates.md](tts-reading-candidates.md) |
| 読みの辞書を作る・台本に反映する(形式、共通と作品別、状態、版、多数決、確認ページ) | [tts-reading-candidates.md](tts-reading-candidates.md) 7 章、道具 `tools/readdict/`、`tools/eve_burst/apply_readings.py` |
| エンジンを入れる・動かす(手順、Windows の罠) | [tts-engine-notes.md](tts-engine-notes.md) |
| 公開・商用の前に権利を確かめる | [tts.md](tts.md) 11 章、[tts-engine-notes.md](tts-engine-notes.md) 4 章 |
| キャラの声を学習させる(LoRA) | 設計と調査 [tts-finetune.md](tts-finetune.md)、実績と失敗 [tts-finetune-practice.md](tts-finetune-practice.md)、道具 [`tools/qwen3_ft/`](../../tools/qwen3_ft/README.md) |
| 声の自然さを AI で確かめる(壊した音声での検証、UTMOS、best-of-N) | [tts-naturalness-checks.md](tts-naturalness-checks.md) |
| 同じ声優の複数タイトルで学習する、SBV2 の学習と感情スタイル、感情ラベルの多数決、第 1 話の組み立て | [tts-multi-title-and-sbv2.md](tts-multi-title-and-sbv2.md)、道具 [`tools/qwen3_ft/`](../../tools/qwen3_ft/README.md) |
| 声質変換で長いシリーズを作る | [voice-conversion-series.md](voice-conversion-series.md) |
| 別の TTS アプリの作りと事故を知る | [other-tts-apps.md](other-tts-apps.md) |
| ノイズ除去・チャプター・BGM・超解像など周辺ツール | [other-video-audio-tools.md](other-video-audio-tools.md) |
| 古い VHS のキャプチャ映像をきれいにする(インターレース、色ずれ、ノイズ、GitHub の類例と計画) | [vhs-restoration.md](vhs-restoration.md) |
| PC の置き場所、RAM ディスク、長時間ジョブの扱い | [other-video-audio-tools.md](other-video-audio-tools.md) 9 章、[tts-engine-notes.md](tts-engine-notes.md) 6 章、[tts-finetune-practice.md](tts-finetune-practice.md) 8 章 |
| 既存の成果を流用して作り直す(話数の切り直し、辞書、主人公の学習) | [eve-burst-v2.md](eve-burst-v2.md) |
| 口パク・瞬きの差分を画像生成で口・目だけ作り、元の絵に貼り込む | [eve-burst-assets.md](eve-burst-assets.md) の「画像生成で口・目だけ作り…」、道具 `tools/eve_burst/paste_patches.py` |
| 作品ごとの経緯を調べる | 下の「作品ごとの記録」 |

## 2. 文書の一覧

| 文書 | 分類 | 中身 |
|---|---|---|
| [text-to-video.md](text-to-video.md) | 総まとめ | 文章から動画化の全工程、誤読の直し方、TTS の検証、運用、事故と対策。**最初に読む** |
| [text-to-video-details.md](text-to-video-details.md) | 詳細 | 前作(30話)の機能の一覧、工程ごとの経緯、課題と対策 |
| [photo-video.md](photo-video.md) | 手順 | 写真とナレーションの実録動画 |
| [tts.md](tts.md) | TTS 総合 | 誤読、イントネーション、確かめ方、速さ、商用利用とクレジット、順位 |
| [tts-reading-candidates.md](tts-reading-candidates.md) | TTS 読み | 誤読の候補を拾う手順。Sonnet・Opus・Fable 5.2 の比較テスト(第 25 話)と、採用した 6 段の手順(3 モデルの多数決)、読みの辞書の仕様(7 章) |
| [tts-comparison.md](tts-comparison.md) | TTS 比較 | エンジンとモデルの型の違い |
| [tts-engine-notes.md](tts-engine-notes.md) | TTS 導入 | エンジンごと(Qwen3-TTS、Style-Bert-VITS2、GPT-SoVITS、Irodori、CosyVoice 3、Chatterbox、VOICEVOX、VOICEPEAK、Seed-VC)の導入の罠、測定値、ライセンスの条件、環境の置き場 |
| [tts-finetune.md](tts-finetune.md) | ファインチューニング | Qwen3-TTS 1.7B のキャラ別 LoRA の調査と設計 |
| [tts-finetune-practice.md](tts-finetune-practice.md) | ファインチューニング | 12 キャラを学習した結果、データ量、`short` スタイル、評価の限界、失敗と対処、Burst Error の 2 人の学習とブラインドの聞き比べ(10 章) |
| [tts-naturalness-checks.md](tts-naturalness-checks.md) | 自然さの検査 | 壊した音声で測った、全体の特徴量・CTC アラインメント・UTMOS22 の拾える範囲。同じ行の best-of-N には使える。人が聞く最終判断は残る |
| [tts-multi-title-and-sbv2.md](tts-multi-title-and-sbv2.md) | ファインチューニング | Burst Error PLUS・TFA・NG の混ぜ学習(Qwen と SBV2)、SBV2 の落とし穴、感情ラベルの 3 モデル多数決、スタイルの測定、第 1 話の組み立て |
| [voice-conversion-series.md](voice-conversion-series.md) | 声質変換 | VOICEVOX → Seed-VC。品質ゲート、設定の効き目、GPU・ディスクの取り合い |
| [other-tts-apps.md](other-tts-apps.md) | 他プロジェクト | Q3-TTS、C-BoxTTS-C、StepAudioEX、VibeVoiceStudio(自作の TTS アプリ)の知見と事故 |
| [other-video-audio-tools.md](other-video-audio-tools.md) | 他プロジェクト | VoiceClean AI、Movie Chapter Maker、ForgeBGM、HDRemasterer、De-VIEW・NX5PR の構成、作業環境の知見 |
| [vhs-restoration.md](vhs-restoration.md) | 計画 | VHS 映像の傷みと直し方、FilmCraft の現状、GitHub の類例とライセンス、処理順、実装の段階(2026-12-06、未実装) |
| [eve-burst-v2.md](eve-burst-v2.md) | 作品の記録 | 前作の第2版(25 話)の流れ、決定、数字、事故と対策、人の確認 |

## 3. 作品ごとの記録

| 作品 | 文書 | 中身 |
|---|---|---|
| 前作(30話) | [eve-burst-plan.md](eve-burst-plan.md) | 課題、決定、作業の計画 |
| 〃 | [eve-burst-convert.md](eve-burst-convert.md) | ゲームの台本への変換、順路、話数と脚色 |
| 〃 | [eve-burst-assets.md](eve-burst-assets.md) | 素材の対応、立ち絵の差分の決まり、切り貼り |
| 〃 | [eve-burst-voices.md](eve-burst-voices.md) | 声の棚卸し、参照音声の選定、端役の声 |
| 〃 | [eve-burst-tts-quality.md](eve-burst-tts-quality.md) | TTS の測定(読み、棒読み、感情ごとの参照、Style-Bert-VITS2 の試作) |
| 〃 | [eve-burst-episode-run.md](eve-burst-episode-run.md) | 1話を一括で回す手順書 |
| 前作の第2版(25話) | [eve-burst-v2.md](eve-burst-v2.md) | 流れ、決定、数字、事故と対策、人の確認の回数。読みの辞書は [tts-reading-candidates.md](tts-reading-candidates.md) 7 章、主人公 2 人の学習と聞き比べは [tts-finetune-practice.md](tts-finetune-practice.md) 10 章 |
| 第3作(PS1、29話) | [eve-lostone.md](eve-lostone.md) | 流れ、Style-Bert-VITS2 の全員モデル、感情ラベル、帯域拡張の試験、読みの直し、事故と対策 |

## 4. このフォルダの外にある関連文書(移していない)

機能の仕様書、道具の説明書は、それぞれの場所に置いたままにしています。

| 文書 | 中身 | 移さない理由 |
|---|---|---|
| [../script.md](../script.md)、[../text-to-speech.md](../text-to-speech.md) | 台本の形式とコマンド、合成の仕様 | 機能の仕様書 |
| [../novel-to-anime.md](../novel-to-anime.md) | 小説からアニメを作る機能の検討 | 設計の検討メモ |
| [../../tools/tts_bench/README.md](../../tools/tts_bench/README.md)、[CONTRACT.md](../../tools/tts_bench/CONTRACT.md) | TTS の比較環境の使い方と、エンジンを呼ぶ決まり | 道具の説明書 |
| [../../tools/qwen3-tts/README.md](../../tools/qwen3-tts/README.md) | Qwen3-TTS を呼ぶ道具の説明 | 道具の説明書 |
| [../../tools/qwen3_ft/README.md](../../tools/qwen3_ft/README.md) | ファインチューニングの道具の使い方と結果表 | 道具の説明書 |

## 5. リポジトリの外にある元資料(このPCだけ)

要点は上の文書に取り込み済みです。原本を見るときの場所です。

| 場所 | 中身 | 取り込み先 |
|---|---|---|
| `E:\音読検証\日本語TTS_Qwen3-TTS検証まとめ.md` | 利用者本人の検証メモ(方針と計画) | [tts-engine-notes.md](tts-engine-notes.md) 5 章 |
| `G:\Gtemp\tts_bench\STATUS\` | エンジンごとの導入の記録、ライセンスの調べ(`licences.md`) | [tts-engine-notes.md](tts-engine-notes.md) |
| `G:\Gtemp\tts_bench\out\smoke-bench\report.md` | 比較の試運転(3文)の結果 | [tts-engine-notes.md](tts-engine-notes.md) |
| `E:\Q3-TTS`、`E:\C-BoxTTS-C`、`E:\StepAudioEX`、`E:\VibeVoiceStudio` | 自作の TTS アプリ(README、仕様書) | [other-tts-apps.md](other-tts-apps.md) |
| `E:\VoiceCleanAI`、`E:\MovieChapterMaker`、`E:\ForgeBGM`、`E:\ZHDRemastererAI` | 自作の周辺ツール | [other-video-audio-tools.md](other-video-audio-tools.md) |
| `E:\filmcraft_JPN\eve_ng_out\RUN.md` | 第2作(PS2)の全話を回す手順書 | [other-video-audio-tools.md](other-video-audio-tools.md) 6 章 |
| `E:\filmcraft_JPN\eve_ng_out\readings\fix_readings_review.md` | 自動で足された読みのうち、疑いのあるものの一覧 | 同上 |
| `E:\Gtemp\qwen_ft\`、`D:\Gtemp\qwen_ft\` | ファインチューニングの学習データ・チェックポイント・聞き比べ | [tts-finetune-practice.md](tts-finetune-practice.md) 8 章 |

## 6. 決まり

- 新しいノウハウの文書は、このフォルダに置き、この索引の「やりたいこと別」と「文書の一覧」に足します。
- 同じ話題の文書があれば、新しく作らず、その文書を更新します。
- 作品の文・絵・音声は書きません(公開のリポジトリです)。個人名・メールアドレス・キー・ユーザー名入りのパスは書きません。
- 印を付けて、測ったこと【実測】、読んだだけのこと【原文】、見立て【推測】、確かめていないこと【未確認】を区別します。
- **耳での評価はまだ少ない**ことに注意します。メトリクスの良し悪しは、聞いた印象と一致するとは限りません。
