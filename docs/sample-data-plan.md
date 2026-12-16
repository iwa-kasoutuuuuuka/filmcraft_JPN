# サンプルデータ作成計画（Opus 作成の要約。実装後の使い方は [samples.md](samples.md)）

作成日: 2026-12-11。機能ごとの使い方は [guide.html](guide.html)。

## 方針

- コミットするのはコードと短いテキストだけ。メディアは実行のたびにコードで同じものを生成する（乱数は固定シード）。
- 生成物は gitignore 済みの `out/samples/` に出す。無視されない場所に置くと `cargo xtask assets` が失敗する。
- ゲーム由来の素材（`tools/eve_*`、解析データ）は、素材・参照音声・台本のどれにも使わない。
- VOICEVOX / AivisSpeech の声はオープンライセンスではないため、合成音声はコミットしない。

## 入口

```text
cargo xtask samples                         # すべて（音声合成なし、ffmpeg 不要）
cargo xtask samples --only multicam,beats   # 一部だけ
cargo xtask samples --speech voicevox       # ローカルの VOICEVOX で日本語音声も作る
cargo xtask samples --out <dir> --clean
```

実体は `crates/engine/examples/make_samples.rs`（Session を直接使う）。`xtask/src/samples.rs` はそれを呼ぶだけ。

## 機能と素材

| 試せる機能 | 素材 | 期待する結果 |
|---|---|---|
| 読み込み・3 点編集・書き出し | デモ映像から書き出した 1080p MP4 3 本 | 実ファイルとして編集できる |
| ゲイン・ノーマライズ | −30 dBFS の正弦波 WAV | ピークがそろう |
| 無音カット | 音と無音が交互の 30 秒 MP4 | 5 か所が詰まる |
| 範囲を隠す・縦型・ショート | 図形が横切る MP4 | モザイクと切り出しが追従する |
| シーン検出 | ハードカット 5 回の MP4 | 5 か所を検出 |
| ビートマーカー | 120 BPM のクリック音 WAV | 0.5 秒ごとのマーカー |
| 話者に合わせた切り替え | カメラ 3 本（各マイクは話す区間だけ音） | 話者のカメラへ切り替わる |
| フィラー除去・言い直し・字幕・翻訳 | 自作の文字起こし JSON（`transcript.set`） | Whisper なしで試せる |
| 日本語の文字起こし・ナレーション | 任意の合成音声、自作台本 | `--speech` 指定時のみ |
| テロップ・ルビ・チャート | テキスト、CSV、アイコン PNG | スタイル適用、棒グラフレース |
| 字幕の読み書き・GIF・PSD・DNG | コード生成の SRT / VTT / GIF / PSD / DNG | 読み込み直してエラー 0 |
| プロキシ・再リンク | 4K の MP4 1 本 | 切り替えと再リンク |
| EDL / FCPXML / OTIO / AAF | デモから書き出し | 読み戻して並びが一致 |
| 台本からアニメ | 自作の台本、図形の立ち絵、音の断続 | `anime.check` が問題 0 件 |

## 手順

各段の終わりに `cargo xtask ci` を通す。

1. 土台とチュートリアル素材（`xtask/src/main.rs`、`samples.rs`、`make_samples.rs`）。2 回実行して `manifest.json` の sha256 が一致することを確認。
2. 音声系（無音・ビート・マルチカメラ・自動編集）。各機能を検出モードで実行し、件数が違えば終了コード 1。
3. 文字・字幕・グラフィック。フィラー 3 語、言い直し 1 件、字幕 10 行を確認。
4. 画像形式・4K・交換形式・アニメ。読み込み直してエラー 0 を確認。
5. 任意の音声合成（エンジンが無ければスキップ）、`docs/samples.md`、README と guide.html からのリンク。

大きさの見込み: コミットするソースは 60〜100 KB、生成物は約 250〜350 MB。

## 決めること

| 項目 | 推奨 |
|---|---|
| 生成物の置き場所 | `out/samples/`（`cargo clean` で消えない） |
| 日本語の本物の声 | 既定は合成なし。指定時は VOICEVOX:ずんだもん（規約の用途制限に注意） |
| Filmora `.wfp`・APNG・WebP | 今回は対象外 |
| 話し声の代わりの音 | 決定的に作れる正弦波の断続 |
