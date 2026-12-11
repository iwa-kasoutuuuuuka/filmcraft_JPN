# サンプルデータ

FilmCraft の機能を試すための素材を、手元で生成します。操作方法は [guide.html](guide.html) を見てください。

```powershell
cargo xtask samples
```

出力先は `out/samples/`（Git の管理外）です。ffmpeg は不要です。4K と 1080p の映像を CPU で書き出すため、全部作ると 11 分ほど（約 120 MB）かかります。

```powershell
cargo xtask samples --only silence,beats
```

```powershell
cargo xtask samples --speech voicevox
```

```powershell
cargo xtask samples --clean
```

| 指定 | 内容 |
|---|---|
| `--only a,b` | 一部だけ作る（下の表の名前） |
| `--speech voicevox` / `aivisspeech` | 起動中の音声合成アプリでナレーションも作る。起動していなければその部分だけ飛ばす |
| `--out DIR` | 出力先を変える |
| `--clean` | 出力先を消してから作る（このコマンドが作ったフォルダーだけを消す） |

## 中身と試し方

`projects/` の `.fcproj` を FilmCraft で開いてから試します。

| 名前 | プロジェクト | 試すこと | 期待する結果 |
|---|---|---|---|
| `tutorial` | `01_tutorial` | 映像 3 本を並べて切る、書き出す。`quiet_tone.wav` を置いて `G` でノーマライズ | ピークがそろう |
| `silence` | `02_silence` | シーケンス ▸ 無音部分を削除… | 5 か所が詰まる |
| `motion` | `03_motion` | クリップ ▸ 範囲を隠す、シーケンス ▸ 縦型バージョンを作成… | 動く円をモザイクと切り出しが追う |
| `scenes` | `04_scenes` | クリップを右クリックしてシーン検出 | 6 つのシーンに分かれる |
| `beats` | `05_beats` | 音楽クリップを選び、ビートにマーカーを追加 → カットをビートに合わせる | 0.5 秒ごとのマーカー、カットが拍に寄る |
| `multicam` | `06_multicam` | クリップ ▸ マルチカメラ ▸ 話者に合わせて自動切り替え…（引きはカメラ 3） | 話す人のカメラに切り替わる |
| `transcript` | `07_transcript` | テキストパネルで言い直し・フィラーの削除、キャプション作成 | 「えー」「えっと」「あのー」と言い直しが消える |
| `graphics` | `08_graphics` | テロップ、ルビ、棒グラフレース、字幕、YouTube チャプターのコピー | |
| `stills` | `09_stills` | アニメーション GIF・PSD・DNG の読み込み | |
| `proxy` | `10_proxy` | プロキシの作成と切り替え | |
| `interchange` | なし（`interchange/`） | EDL・XML・FCPXML・OTIO の読み込み | デモプロジェクトの並びが入る |
| `anime` | `11_anime`（元は `anime/sample.fcscript.json`） | 台本から組んだシーケンスを確認する | 立ち絵・口パク・瞬き・字幕 |

自動編集（シーケンス ▸ 自動編集…）は、新しいプロジェクトで `footage/` の映像と `audio/bgm_pad.wav` を指定して試せます。`text/narration.txt` は、ナレーションの生成画面に貼り付けて使います。

## 素材について

- 映像・音・画像・文章はすべてコードで作る自作物です（MIT OR Apache-2.0）。ダウンロードや他者の素材、ゲームの素材は使いません。
- 話し声は「音の断続」で代用しています。そのため **音声認識（Whisper）はこの素材では試せません**。`07_transcript` には文字起こし結果を直接入れてあります。認識そのものは、自分の録音か `--speech` の音声で試してください。
- `--speech` で作った音声は、声ごとの規約（[voice-terms.md](voice-terms.md)、出力の `CREDITS.txt`）に従います。リポジトリに入れたり配布したりしないでください。
- `manifest.json` に、生成したファイルの一覧とハッシュ（FNV-1a）があります。

生成プログラムは [`crates/engine/examples/make_samples/`](../crates/engine/examples/make_samples/main.rs) です。
