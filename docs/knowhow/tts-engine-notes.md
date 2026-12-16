# TTS エンジンごとの導入記録とライセンスの条件

この文書は、TTS(音声合成)エンジンごとの「導入の手順・罠・ライセンスの条件・数値」を 1 か所にそろえたものです。
エンジンの優劣、誤読の直し方、権利の考え方は既存の文書にあるので、ここでは繰り返さず参照にします。

| 知りたいこと | 読む文書 |
|---|---|
| エンジンの型の違い、どれを選ぶか | [tts-comparison.md](tts-comparison.md) の 1〜2 章、5〜6 章 |
| 誤読、抑揚、確かめ方、速さ、順位 | [tts.md](tts.md) の 3〜5 章、9 章、15 章 |
| 商用利用とクレジットの考え方、VOICEVOX の表、VOICEPEAK の規約の要約 | [tts.md](tts.md) の 11 章 |
| ファインチューニング | [tts-finetune.md](tts-finetune.md)、[tts-finetune-practice.md](tts-finetune-practice.md) |
| 声質変換(VOICEVOX → Seed-VC)の運用 | [voice-conversion-series.md](voice-conversion-series.md) |
| 比較環境の使い方、エンジンを呼ぶ決まり | [../../tools/tts_bench/README.md](../../tools/tts_bench/README.md)、[CONTRACT.md](../../tools/tts_bench/CONTRACT.md) |
| 呼び出しの仕様(コマンド、JSON Lines の約束) | [../text-to-speech.md](../text-to-speech.md) |

## 0. 読む前に(情報の出どころと印)

出どころは次のとおりです。いずれも 2026-11-12(導入と調べの日)前後の記録で、その後に変わった可能性があります。

- エンジンごとの導入記録: `G:\Gtemp\tts_bench\STATUS\<エンジン>.md`(以下「STATUS」)
- ライセンスの調べ: `G:\Gtemp\tts_bench\STATUS\licences.md`(公式ページを要約の仕組み経由で読んだもの。一字一句の照合はしていない)
- 3 文の試運転: `G:\Gtemp\tts_bench\out\smoke-bench\report.md`(以下「試運転」)
- 利用者本人の検証メモ: `E:\音読検証\日本語TTS_Qwen3-TTS検証まとめ.md`

| 印 | 意味 |
|---|---|
| 【実測】 | 導入時の 3 文の試運転などで測った数値 |
| 【原文】 | 公式ページや同梱の規約を読んだ内容 |
| 【推測】 | 記録から推した解釈 |
| 【未確認】 | 読んだだけ、または確かめていない |

**数値の注意**: 数値は RTX 5080(16 GB)で、他の作業(インストール、動画の書き出し)と重なった状態で測っています。
STATUS と試運転で同じ項目の値が食い違うものがあり(例: 読み込み秒数)、両方を載せます。
**3 文の試運転は、誰も聞いていません。** 日本語の品質の欄は、自動の測定(2 つの認識器による誤読判定)だけに基づきます。
その判定には、人の録音でも約 1 割の行が誤読と出る雑音の床があります(tools/tts_bench/README.md 4 章)。

## 1. エンジン一覧

「日本語の所見」は試運転の自動測定(3 文、9 語)で、耳での評価ではありません。VRAM は STATUS の実行中の増分です。

| エンジン | 用途 | 日本語の所見(自動測定のみ) | GPU / VRAM | 速さ | ライセンス(商用・クレジット・再配布) | 導入の難しさ | 状態 |
|---|---|---|---|---|---|---|---|
| Qwen3-TTS 1.7B(Base / CustomVoice / VoiceDesign)と 0.6B Base | 複製、既成の声、声の設計 | 誤読 0/9。複製は読み 0.000〜0.018(PER) | 4.7〜5.2 GB | 0.38〜0.77 秒/字(負荷時。試運転の RTF 1.4) | Apache-2.0。重みも Apache-2.0(表示)。クレジット義務の記述なし | 低(既存の venv を使用) | 動作(0.6B は重みが未取得だったが、試運転では動作) |
| Style-Bert-VITS2 JP-Extra | 辞書で読みを決める型。アクセント指定あり | 誤読 0/9。声の高さの幅 10.8 半音 | 約 2.2 GB | 0.018 秒/字。初回のカーネル構築が長い | コード AGPL-3.0(辞書は LGPL-3.0)。既定の声 jvnv は CC BY-SA 4.0 | 中(RTX 50 用に torch 入れ替えと修正が必要だった) | 動作 |
| GPT-SoVITS v2ProPlus / v4 | 複製(参照 3〜10 秒+書き起こし) | 誤読 0/9。音量が小さい(-40.5 LUFS)、話速 5.9 モーラ/秒 | 約 2.4 GB | 0.055 秒/字、RTF 約 0.23 | コード MIT。重み mit(表示)。同梱エンコーダの個別ライセンスは未確認 | 中(torch の版、依存、証明書の罠) | 動作 |
| Irodori-TTS v4.1-Small(と MF) | 複製、キャプションで声の指定 | 誤読 0/9。ピークが 0 dBFS に張り付く行あり | 約 5.7 GB | 0.027 秒/字、RTF 約 0.13。MF は 4 ステップ | MIT(v4-Large 系だけ Gemma の規約)。倫理条項あり。透かしあり | 中(Python 3.11、シンボリックリンク) | 動作 |
| CosyVoice 3(Fun-CosyVoice3-0.5B-2512) | 複製 | 誤読 9/9(両方の認識器が不一致)。Chinese 規則で数字が漢数字になる | 約 6.2 GB | 0.112 秒/字、RTF 約 0.42 | コード Apache-2.0。重みは表示のみ Apache-2.0、「学術目的」の断り書きが未解決 | 高(依存が多い、ビルド、ネットワーク) | 動作。商用は不明確 |
| Chatterbox Multilingual V3 | 複製 | 誤読 4/9(数字の行)。声の高さの幅 22.3 半音 | 約 4.0 GB | 0.07 秒/字(安定時) | MIT。全出力に透かし(Perth)。本体は保守終了を表明 | 中(torch の版、C: への書き込み) | 動作 |
| VOICEVOX ENGINE 0.26.1(DirectML) | 既成の声、読みとアクセントの編集 | 誤読 0/9 | 約 0.5 GB(CPU でも可) | 暖機後 0.16〜0.24 秒/行 | エンジン LGPL-3.0 または別ライセンス。声は 44 キャラクターごとの規約。クレジット必須 | 低(展開するだけ) | 動作 |
| VOICEPEAK 商用可能 6 ナレーターセット 1.2.23 | 既成の声(市販品、CLI) | 誤読 1/9(「4階」) | なし(CPU) | 1 呼び出し 約 4.5〜4.9 秒 | 商用可、クレジット義務なし。EULA の禁止事項あり(6 章) | 低(導入済みの製品を呼ぶ) | 動作(制限つきで検証) |
| Seed-VC(声質変換) | 変換の外部試験ツール | 音声→音声。テキストは受けない | 約 4.1 GB | RTF 0.085〜0.40 | GPL-3.0(コードも重みも)。外部プロセスのみ | 中 | 動作。製品利用は未決 |

## 2. 共通の約束と罠(環境)

- **置き場の約束**【原文】(CONTRACT.md): エンジンは `G:\Gtemp\tts_bench\engines\<エンジン>\`、モデルは `G:\Gtemp\tts_bench\hf\`(`HF_HOME`)か `models\<エンジン>\`。`C:` には書かない。`F:` は使わない。uv のキャッシュは `UV_CACHE_DIR`、Python は `UV_PYTHON_INSTALL_DIR` で `G:` に向ける。
- **RTX 50 系は cu128 の torch(2.7 以降)が要る**【実測】: 配布の古い torch の指定ではGPU が見えない。CosyVoice 3(2.3.1 → 2.7.1+cu128)、Chatterbox(2.6.0 → 2.11.0+cu128)、GPT-SoVITS(2.7.1+cu128)、Seed-VC(2.7.1+cu128)、Style-Bert-VITS2(2.7.1+cu128)で入れ替えた。
- **GPU ロック**: GPU を使う作業は一度に 1 つ。`nvidia-smi` の `memory.used` が 3000 未満であることを確かめ、`G:\Gtemp\tts_bench\gpu.lock` を排他的に作る。終わったら(失敗しても)消す。VOICEVOX の CPU 実行と VOICEPEAK は取らない。
- **エンジンへの呼び方**: 各エンジンに薄い呼び出し(ラッパー)があり、`--jobs <jobs.jsonl>` を読んで JSON Lines を返す。`--probe`(モデルを読み込まずに確認)、`--seed`、`--device` がある。`text` は漢字かな交じりのまま渡し、ラッパー側で読みを直さない決まり。
- **Windows 特有**: Hugging Face のキャッシュがシンボリックリンクを作れず `WinError 1314` で失敗することがある(開発者モードなし)。Irodori では 2 回目にコピーに切り替わって通った。Qwen3-TTS の呼び出しは 1 回だけ再試行する(../text-to-speech.md)。
- **`-X utf8`**: 日本語の Windows コンソールで id やパスが化けないよう、Python は `-X utf8` で起動する。FilmCraft 本体は `python -X utf8 -I script.py` で呼ぶ。`-I` では `PYTHONUTF8` が効かず、ユーザー領域の `pip install --user` も見えない(../text-to-speech.md)。
- **進捗バー**: tqdm の進捗バーがパイプされた標準エラーで EINVAL を出した。Qwen3-TTS の呼び出しは読み込みの前に進捗バーを切っている(../text-to-speech.md)。
- **FilmCraft から呼ぶときの共通の上限**【原文】: 1 回の呼び出しは 2 000 行、1 行 4 000 字まで(../text-to-speech.md)。出力が 1 時間止まると中断される。
- **ネットワーク**: 初回の実行で自動ダウンロードするエンジンがある(Seed-VC、Irodori の silentcipher)。実行中のネットワークを使わない前提の場合は、事前にキャッシュを作る。

## 3. エンジンごとの記録

### 3.1 Qwen3-TTS

- **何を使っているか**【実測】: 呼び出しは `E:\Zfilmcraft_JPN\tools\qwen3-tts\filmcraft_tts.py`(リポジトリ内)、venv は `E:\Zfilmcraft_JPN\tools\qwen3-tts\.venv`(Python 3.10.11、torch 2.12.0.dev20260408+cu128、qwen-tts 0.1.1。git のコミットは記録なし)。
- **重みの置き場**: `%USERPROFILE%\.cache\huggingface\hub`(既定のキャッシュ。呼び出し側の環境変数は `HF_HOME=%USERPROFILE%/.cache/huggingface`)。1.7B の Base、CustomVoice、VoiceDesign の 3 つ(STATUS にリビジョンの記載あり)。
- **罠**:
  - `HF_HUB_OFFLINE=1` を設定しない。ライブラリがファイル一覧を Hub に問い合わせるため、オフラインにすると読み込みが失敗する。Hub に届かないときは自動でキャッシュに戻る。
  - シードの制御: 呼び出し本体に seed の指定が無く、ラッパーが最初に `torch.manual_seed` を 1 回呼ぶ。同じジョブファイルを同じ順で回せば同じ音声になるが、1 行だけを回しても再現しない。
  - 0.6B Base の重みは、STATUS の時点ではそのシェルから huggingface.co が名前解決できず未取得だった。取得は `snapshot_download('Qwen/Qwen3-TTS-12Hz-0.6B-Base')` を `HF_HOME=G:/Gtemp/tts_bench/hf` で。【推測】試運転(同日)に 0.6B の結果があるので、その後に取得されたと読める。
  - 新しい呼び出し(`--batch`)は作業ツリーにあり、未コミットで、ツリーが消える可能性がある(STATUS の記載)。【未確認】
- **測定値**【実測】(3 文、合計 109 字。他の作業と重なった状態):

| モード | 読み込み(秒) | VRAM(GB) | 合成時間(秒) | 秒/字 |
|---|---:|---:|---|---:|
| CustomVoice(Ono_Anna) | 65.0(冷えた状態) | 4.68 | 12.1 / 12.8 / 16.6 | 0.38 |
| Base(複製) | 14.1 | 5.16 | 41.7 / 23.6 / 18.3 | 0.77(1 行目を除くと 0.56) |
| VoiceDesign | 30.1 | 4.79 | 30.4 / 20.8 / 28.8 | 0.73 |

  実時間の 2〜3 倍遅い。STATUS は「呼び出しの README は 1 行 1 秒ほどと書くが、この PC は他の作業で忙しかったので悲観的な値」と書く。静かな状態での再測定は【未確認】。VoiceDesign は他より音量が約 3 倍大きい(rms)ので、聞き比べの前にそろえる。出力は 24000 Hz、モノラル、16 ビット。
- **既知の不具合と対処**: 長文の後半の読み飛ばし、同じ行が乱数で読みを変える現象は、利用者の検証メモ(8 章)と [tts.md](tts.md) の 3〜5 章を参照。
- **FilmCraft から呼ぶとき**: 3 つのモデルを混ぜるとモデルの読み込みが 3 回かかる。複製の参照は Base、設計した声は 1 文作って複製にする([tts.md](tts.md) 7.1)。
- **ライセンス**【原文】: コードは Apache-2.0(GitHub の表示。LICENSE 本文は STATUS では開いていない)、重みは 5 モデルの配布ページに `apache-2.0` の表示のみ。商用利用の明文、クレジット義務、透かしの記述は見つからなかった。声の複製には本人の同意が要る(呼び出しの README)。

### 3.2 Style-Bert-VITS2 JP-Extra

- **場所**【実測】: `E:\filmcraft_JPN\sbv2\`(litagin02/Style-Bert-VITS2、コミット 66de777e…、バージョン 2.7.0)、venv は `E:\filmcraft_JPN\sbv2\.venv`(Python 3.10.11、torch 2.7.1+cu128)。
- **この導入に入っている変更**(2026-11-07、[eve-burst-tts-quality.md](eve-burst-tts-quality.md) の 9 章): torch を RTX 5080 用に入れ替え、pyopenjtalk-plus 0.4.1.post10、transformers 4.57.3、soxr、pyannote.audio 3.3.2、`style_bert_vits2/nlp/japanese/g2p.py` の 1 行の修正。
- **モデル**: `model_assets\` の `jvnv-F1-jp`、`jvnv-F2-jp`(公式の jvnv リポジトリ。スタイルは Neutral、Angry、Disgust、Fear、Happy、Sad、Surprise。44100 Hz)。BERT は `bert\deberta-v2-large-japanese-char-wwm`(1.3 GB)。同じ場所にゲームのキャラクターの声で学習した私的なモデルもあり、権利の確かなセットには含めない。
- **呼び出しのジョブ項目**: `speaker`、`phonemes` + `tones`(両方か、どちらも無し。長さは同じ)、`style`、`styleWeight`、`length`(大きいほど遅い)、`sdpRatio`、`noise`、`noiseW`、`intonation`、`pitch`、`seed`。同じ音素とトーンを渡すと既定の音声と同じになり、アクセントを動かすと音声が変わることを確かめた【実測】。
- **私的な声の扱い**: `G:\Gtemp\tts_bench\refs\private_voices.json`(ラベル → モデルのパス。リポジトリの外)を、`--private` を付けたときだけ使う。ラベルは中立的な名前にする。
- **罠**【実測】:
  - 初回の読み込みが約 133〜138 秒(インポートと 1.3 GB の BERT を E: から読む)。ベンチ全体では 150.6 秒。
  - 新しいテンソル形状ごとに GPU のカーネルを 1 回構築するため、最初の 1 行が 94.8 秒、別の回の最初の行が 19.7 秒かかり、数分間止まって見えた。暖機後は速い。**ベンチでは最初の 1 行を捨てるか、初回のタイムアウトを長くする。**
  - 各行を最大値(1.000)に正規化して出す。他のエンジンと音量が比べられない。
  - 呼び出しは標準出力の fd 1 を標準エラーに向け、プロトコルの行は複製した標準出力に出す(ライブラリの出力が混ざらないように)。
- **測定値**【実測】: VRAM +2.15 GB(ピーク 3.54 GB)、合成 1.60 / 0.21 / 0.16 秒、0.018 秒/字。44100 Hz。
- **ライセンス**【原文】:
  - コード AGPL-3.0、ユーザー辞書の部分は LGPL-3.0。FilmCraft は外部プロセスとして呼ぶだけで、ソースを含めない。
  - 既定の声 jvnv は CC BY-SA 4.0(もとの音声データ集 JVNV から引き継ぐ。配布ページに追加条件、クレジットの文面、商用可否の記載なし。データ集の引用依頼は論文 arXiv 2310.06072)。
  - 作った音声に「同じ条件で共有」が及ぶかは配布ページから読み取れない。【未確認】
  - BERT(ku-nlp/deberta-v2-large-japanese-char-wwm)のライセンスは読んでいない(CC BY-SA 4.0 と考えられるが【未確認】)。
  - 透かしは見当たらない。
  - 公式のキャラクター別の規約(あみたろの声素材工房のモデル)は、独自の規約を持つ。使うなら別に読む。
- **FilmCraft から呼ぶとき**: 男性の jvnv-M1/M2 は未取得(同じ公式リポジトリにある)。【未確認】

### 3.3 GPT-SoVITS

- **場所**【実測】: `G:\Gtemp\tts_bench\engines\gpt-sovits\repo`(RVC-Boss/GPT-SoVITS、コミット 6d51ffce…、2026-11-12)、venv は Python 3.11.15(uv)、全体で 8.8 GB。
- **重み**: `lj1995/GPT-SoVITS` の指定リビジョンを `GPT_SoVITS\pretrained_models\` に直接置いた(s1v3.ckpt、v2Pro/s2Gv2ProPlus.pth、gsv-v4-pretrained/s2Gv4.pth + vocoder.pth、chinese-hubert-base、chinese-roberta-wwm-ext-large、sv の eres2net)。配布の導入スクリプトが使うミラーではなく公式リポジトリから取った。
- **版の選び方**: 既定は v2ProPlus(README の説明で v2 並みの費用と速さ、品質は v4 より上、32 kHz)。v4(48 kHz、`--version v4`)も動作確認済み。v5 は dev/turbo の重みだけで `cuda_graph` ブランチが要ると README にあり、未試行。v2Pro、v3、v2 は重み未取得。
- **罠**【実測】:
  - torch 2.11+cu128 は `torchaudio.load` が torchcodec を要し、Windows の cu128 の wheel が無い。**2.7.1+cu128**(README の動作確認リスト内)にする。
  - `requirements.txt` の `--no-binary=opencc` の行を外す(コンパイラが無い)。`extra-req.txt` は `--no-deps` で入れる。`resampy` を足す(`TTS.py` が import するが、requirements に無い)。
  - fast-langdetect が `lid.176.bin` を `dl.fbaipublicfiles.com` からダウンロードしようとするが、そのサイトの TLS 証明書が期限切れで失敗した(curl: SEC_E_CERT_EXPIRED)。**証明書の検証は切らず**、呼び出し側で検出を `lite` モデル(PyPI に同梱の `lid.176.ftz`)に差し替えた。影響は日本語以外の部分の言語判定だけ。英語混じりは【未確認】。
  - 参照音声は **3〜10 秒**。範囲外は `TTS.py` が OSError("3~10 seconds")で止める。呼び出しの `--trim-ref` は先頭 9.5 秒を最も静かな点で切り、書き起こしを捨てる(v2Pro、v2ProPlus だけ書き起こしなしを受ける)。
  - 出力が小さい(rms 約 -41 dBFS)。エンジンは正規化しない。
  - 日本語の前処理は pyopenjtalk(PyPI の wheel)とリポジトリの `text/japanese.py`。外から読みを変える手段は、グローバルなユーザー辞書 `GPT_SoVITS/text/ja_userdic/userdict.csv` だけ(ファイルで編集、md5 の確認で再構築)。ジョブ単位のアクセント指定は無い。
- **測定値**【実測】(v2ProPlus、fp16): 読み込み 15.4 秒(冷えた状態 60 秒)、VRAM +2.4 GB、暖機後 0.055 秒/字、RTF 約 0.23。出力 32000 Hz(v3 は 24000、v4 は 48000)。8.4〜8.7 秒/36〜39 字は長めで、末尾の無音を含むかもしれない(試運転では末尾の無音 0.46 秒)。
- **FilmCraft から呼ぶとき**: 参照音声と書き起こしが必要で、既成の声は無い。分割の方法は `cut5`、`top_k` 15、`top_p` 1、`temperature` 1、`repetition_penalty` 1.35(呼び出しの既定)。
- **ライセンス**【原文】: コード MIT(Copyright 2024 RVC-Boss)、重みは `license: mit` の表示のみ。同梱エンコーダ(chinese-hubert-base、chinese-roberta-wwm-ext-large、eres2net)の個別のライセンスは読んでいない。【未確認】透かしは見当たらない。

### 3.4 Irodori-TTS

- **場所**【実測】: `G:\Gtemp\tts_bench\engines\irodori\repo`(Aratako/Irodori-TTS、コミット 38220567…、2026-11-09)、venv は Python 3.11(torch 2.10.0+cu128)、エンジン 5.1 GB、HF のキャッシュ約 6.3 GB。
- **重み**(`HF_HOME` は `G:\Gtemp\tts_bench\hf`): v4.1-Small(2.9 GB、fp32)、v4.1-Small-MF(2.9 GB、4 ステップ)、コーデック Semantic-DACVAE-Japanese-32dim(0.4 GB)、silentcipher(68 MB、初回の実行でコードが自動取得)。トークナイザーはチェックポイントに同梱。
- **罠**【実測】:
  - **Python 3.12 は不可**(sentencepiece 0.1.99 に cp312 の Windows wheel が無く、cmake のビルドも失敗)。3.11 を使う。
  - PyPI のタイムアウトが 1 回出た。`UV_HTTP_TIMEOUT=120` で通った。
  - `WinError 1314`(シンボリックリンクの権限)が 1 回出た。2 回目はコピーに切り替わった。管理者権限は使っていない。
  - 出力にフルスケール(±1.0)のサンプルが数個ある(smoke-1、smoke-2、キャプション+参照の行)。透かしの処理かモデルかは調べていない。
- **日本語**: G2P(読みの辞書)は無く、`irodori_tts/text_normalization.py`(置換表、NFKC、外側の括弧を除く)の後、チェックポイントのトークナイザーに入る。読みはモデルが学習したもので、まれな読みは間違うことがあると配布ページにある。絵文字がスタイルの指定として働く。「3時」「4階」「20部」の読みは耳で確かめていない。
- **測定値**【実測】: 読み込み 35 秒(初回)→ 16〜17 秒、VRAM 約 5.7 GB(torch の確保のピークは 4.6〜4.8 GB)、0.027 秒/字、RTF 約 0.13。出力 48000 Hz。
- **限界**: 参照は合計で最大 120 秒(旧版の既定は 30 秒)、30 秒以上のきれいな音声を推奨、1 回の出力は最大 30 秒、日本語のみ、書き起こしの入力なし。呼び出しは本文 4000 字まで。
- **透かし**: SilentCipher(ペイロード "IRDTS")を、パッケージとモデルが読めれば自動で付ける。止める選択肢は無く、既定のままにしている。検出は試していない。
- **ライセンス**【原文】:

| 対象 | 条件 |
|---|---|
| コード | MIT |
| v4.1-Small、v4.1-Small-MF、Quantized、v4-Small、v3 系、v2 系、500M | MIT |
| v4-Large、v4-Large-Quantized | Gemma の利用規約と禁止用途のポリシー(未導入) |
| コーデック Semantic-DACVAE-Japanese-32dim | MIT(元は Apache-2.0 の dacvae-watermarked) |
| sony/silentcipher | コードは MIT。モデルのリポジトリにライセンスの記載なし【未確認】 |

  全モデルの配布ページに倫理条項がある(同意のない人物の声の複製、なりすまし、偽情報の生成の禁止、責任の免責)。MIT に重なる利用条件。旧 500M が非商用ライセンスだったという話は確認できなかった。

### 3.5 CosyVoice 3(Fun-CosyVoice3-0.5B-2512)

- **場所**【実測】: `G:\Gtemp\tts_bench\engines\cosyvoice3\repo`(FunAudioLLM/CosyVoice、コミット 074ca6dc…、サブモジュール Matcha-TTS)、重みは `G:\Gtemp\tts_bench\models\cosyvoice3\Fun-CosyVoice3-0.5B-2512`(約 9 GB)、venv は Python 3.10.11(6.6 GB)。
- **罠**【実測】:
  - 固定の torch 2.3.1 は RTX 50 で動かない。torch/torchaudio 2.7.1+cu128、onnxruntime-gpu 1.23.2(固定を外した)。
  - 要件を削った(deepspeed、tensorrt、gradio、fastapi、uvicorn、grpc、tensorboard を入れない)。追加で必要だったもの: gdown 5.1.0、wget、matplotlib 3.7.5、pyworld 0.3.4(ソースからのビルドが通った)、openai-whisper(`--no-build-isolation` と `setuptools<81`)。一覧は `engines\cosyvoice3\reqs_win.txt`。
  - テキスト規則(wetext)が modelscope.cn から HTTP 403「too frequent」を返され、全言語の取得が終わらなかった。**取得済みの規則ファイルを呼び出しが使うようにして、通信を避けた**(`zh/tn` と `en/tn` だけ)。
  - 参照音声は 30 秒まで(`frontend.py` の assert)。`<|` を含む文は拒否する(前処理が切れてしまう)。
  - 「synthesis text too short than prompt text」の警告が全行に出る(参照 7.6 秒、文が短い)。品質を下げるかもしれない。
  - 初回(冷えた状態)の読み込みは 91.4 秒、暖機後 34.8 秒。冷えたプロセスの最初のジョブは 37 秒。
- **日本語の前処理**【実測】: 日本語の読みの辞書は無い。漢字を含む文は中国語の規則を通り、**数字が漢数字になる**(3時 → 三時、第2 → 第二、20部 → 二十部)。かなだけの文は英語の規則を通る。漢字の読みは LLM が決める。上流の例は「日本語はカタカナで渡す」としているが、呼び出しの決まり(本文をそのまま渡す)に合わせて、そのままにしてある。試運転では、本文を渡した条件で誤読 9/9 だった(PER 0.587 / 0.501)。カタカナ版の比較ファイル `extra-katakana.wav` があるが、聞いていない。
- **モード**: 参照+書き起こし → ゼロショット、参照+指示文 → `inference_instruct2`、参照のみ → `inference_cross_lingual`。参照なしは非対応(既成の声は無い)。
- **測定値**【実測】: VRAM +6.2 GB(FP32)、RTF 約 0.42、0.112 秒/字。出力 24000 Hz。
- **ライセンス**【原文】: コード Apache-2.0。重みは配布ページに `license: apache-2.0` の表示のみで、ライセンス文のファイルは無い。配布ページとコードの README の両方に「上に掲示した内容は学術目的のみ」の断り書きがあり、重みに及ぶかは読み取れない。商用利用は不明確のまま([tts.md](tts.md) 11.2 は使わない扱い)。
- **【未確認】**: onnxruntime の CUDA が実際に音声トークナイザーを GPU で動かしているか(DLL が無いと黙って CPU に戻る)。シードの決定性。

### 3.6 Chatterbox Multilingual V3(Resemble AI)

- **場所**【実測】: `G:\Gtemp\tts_bench\engines\chatterbox\repo`(resemble-ai/chatterbox、コミット ab55923c…、v0.1.7)、重みは `G:\Gtemp\tts_bench\models\chatterbox`(t3_mtl23ls_v3.safetensors 2045 MB、s3gen.pt 1008 MB など、合計約 3.0 GB)、venv は Python 3.11.15(4.8 GB)。`uv pip install -e` で、ソースは変更していない。
- **罠**【実測】:
  - 固定の torch 2.6.0 を 2.11.0+cu128 に上書き(uv の override)。残りの固定(transformers 5.2.0、diffusers 0.29.0、numpy 1.26.4 など)は上流のまま。
  - **`%USERPROFILE%\.pkuseg` に、初回のトークナイザーの読み込みで spacy_ontonotes(91 MB)が書かれる**(中国語の分かち書き器。日本語では使わないが、止めるスイッチが無い)。`C:` に書く例外。
  - 「HF に届かないときはローカルのコピーを使う」処理を、試運転の後に呼び出しへ足した。GPU では再実行しておらず、構文の確認だけ。【未確認】
- **日本語の前処理**【実測】: 公式コードの `hiragana_normalize`(pykakasi 2.3.0)。漢字を含む語は辞書の読みに置換する(文脈なし)。例: 今日は → こんにちは、3時 → 3とき、生物 → せいぶつ(常に)。数字は語に直さない。「……」は「,,」になる。試運転では「3時」「4階」「第2会議室」「20部」を両方の認識器が聞き取れなかった(誤読 4/9)。耳で確かめていない。
- **限界**: 出力 24000 Hz、参照は T3 に 6 秒、S3Gen に 10 秒を使い、長いと切る。1 回の最大 `max_new_tokens=1000`(音声で約 40 秒)。呼び出しは 1000 字超を拒否。書き起こしの入力なし。
- **測定値**【実測】: 読み込み 43.8 秒(STATUS)/ 16.6 秒(試運転)、VRAM 約 4.0 GB、約 0.07 秒/字(安定時、最初のジョブは 0.42)。既定は上流どおり(`exaggeration` 0.5、`cfg_weight` 0.5、`temperature` 0.8、`repetition_penalty` 1.2、`min_p` 0.05、`top_p` 1.0)。配布ページは、別の言語の参照のアクセントが残るのを避けるため `cfg_weight` 0 を勧める。評価はしていない。【未確認】
- **透かし**: Perth(resemble-perth 1.1.0)が全出力に入る。コードで確かめた。止める公式の設定は無い。検出は試していない。
- **ライセンス**【原文】: コード MIT(Copyright 2025 Resemble AI)、重み MIT の表示、Perth も MIT。GitHub の README は「2026 年 8 月以降は保守終了」と述べ、HF のカードは V3 を最新版と案内する。どちらを現状とするかは決めていない。

### 3.7 VOICEVOX ENGINE

- **導入**【実測】: 0.26.1(コミット 9760a028…)の windows-directml ビルド(7z、約 1.9 GB、展開後 2.2 GB)を `G:\Gtemp\tts_bench\engines\voicevox\engine\` に展開。配布の SHA-256 は、GitHub が公開する値と一致することを確かめた。同梱は VOICEVOX CORE、ONNX Runtime、DirectML.dll、44 の音声ライブラリ(128 スタイル)。インストーラーなし。
- **DirectML を選んだ理由**: CUDA ビルドが RTX 5080(Blackwell)のカーネルを持つか【未確認】。DirectML は DX12 の GPU なら動く。CPU でも速い(暖機後 0.7 秒/行)ので、GPU が塞がっているときは `--device cpu`。
- **呼び出し**: エンジン本体は `run.exe --host 127.0.0.1 --port <空き> [--use_gpu]`。呼び出しが起動して `/version` を待ち、暖機し、ジョブを回し、自分が起動したプロセスだけを止める。標準ライブラリだけで動く(venv なし)。
- **ジョブ項目**: `speaker`(id、名前、名前/スタイル、`female`、`male`)、`kana: true`(アクセント記号つきのかなを `POST /accent_phrases?is_kana=true` に通す。例: `コンニチワ'/ア'メガ/フッテ'イマス`)、`userDict`(単語の追加)。既定は女性が四国めたん/ノーマル(id 2)、男性が玄野武宏/ノーマル(id 11)。参照音声と `instruct` は無視して注記する。
- **罠**【実測】:
  - **ユーザー辞書の書き込み先が固定**: `%LOCALAPPDATA%\voicevox-engine\voicevox-engine\user_dict.json`(利用者自身の VOICEVOX エディタのエンジンと同じ場所)。フラグも環境変数も無く、`LOCALAPPDATA` を変えても効かなかった。呼び出しは、このファイルが無い、または単語が空のときだけ `userDict` を使い、追加した単語を消し、最後に元に戻す。利用者の辞書があるとジョブは `unsupported` で失敗する。
  - 辞書の優先度は呼び出しの既定を **10** にしている(API の既定 5 では内蔵辞書が勝ち、雲海が ウンカイ のままだった)。
  - 暖機後の最初の行は 2.6 秒(カーネルの暖機)。
  - アクセント記号のないかなや、空のフレーズは、エンジンが拒否する。
- **測定値**【実測】: エンジンの起動 2.1 秒(呼び出し全体 4.2 秒)、暖機後 0.16〜0.24 秒/行、VRAM 約 +0.5 GB。出力 24000 Hz、モノラル。再現性は決定的(同じ入力は同じ出力)。
- **ライセンス**【原文】: エンジンのコードは **LGPL-3.0、またはソース公開が不要な別ライセンス**(二本立て)。FilmCraft は変更なしのバイナリを外部プロセスとして呼ぶだけ。エンジンの利用規約は商用・非商用とも可で、作った音声は各音声ライブラリの規約に従い、音声の利用を他者に許す場合は同じ規約を守らせる。**「VOICEVOX を利用したことがわかるクレジット表記が必要です」**。逆コンパイル禁止。DirectML.dll は Microsoft の再配布物で、その規約は読んでいない。
- **声ごとの規約**: 44 キャラクター(128 スタイル)ごと。本体が `GET /speaker_info` の `policy` で返す。標準の文は「`VOICEVOX:{名前}` のクレジットで商用・非商用とも可」(42 人)。**非商用のみ**はNo.7、ユーレイちゃんの 2 人(商用は事前の確認)。**条件つき**は、企業が関わる利用に事前の確認(青山龍星、もち子さん、後鬼)、法人の利用は問い合わせ(Voidoll)、商用の利用は問い合わせ(ぞん子)。もち子さんは音声作品・素材・ゲームを除く。
  - 一覧表は `G:\Gtemp\tts_bench\STATUS\voicevox.md`、機械で読める形は `tools\tts_bench\engines\voicevox_terms.json`。表記の文字列は声ごとに決まり、声優名を添える声がある(もち子、Voidoll、ユーレイちゃん、里石ユカ)。
  - **各キャラクターの規約ページ(拘束力のある原文)は読んでいない**。本体が返す要約だけ。公開の前に確かめる。【未確認】
  - 内訳は、表記だけで可 37 人、条件つき 5 人、非商用のみ 2 人(合計 44 人。STATUS の「標準の文 42 人」は前の 2 つの合計)。[tts.md](tts.md) 11.3 と同じ。

### 3.8 VOICEPEAK 商用可能 6 ナレーターセット

- **導入**: 利用者が導入済みの市販品。`C:\Program Files\VOICEPEAK\voicepeak.exe`、1.2.23。何も入れず、有効化もしていない。`--list-narrator`、`--list-emotion`、`-t/-o` だけを使った。
- **ナレーター**: Japanese Female 1、2、3、Japanese Female Child、Japanese Male 1、2、3(7 つ)。感情は happy、fun、angry、sad(0〜100)、`--speed` 50〜200、`--pitch` -300〜300。
- **罠**【実測】:
  - **1 回 140 字まで**。141 字以上は rc 1 で拒否される(ファイルなし)。呼び出しは文の終わり → 読点 → 強制の順で分け、140 字までまとめ、WAV を間なしにつなぐ(つなぎ目の質は聞いていない)。
  - **同時に 1 つだけ**。2 つ目は rc 1(「up to 1 command line instance」)。呼び出しは直列で、最大 4 回、待ち時間を増やして再試行し、120 秒で自分のプロセスだけを止める。
  - 毎回、実行ファイルが起動する(`--list-narrator` でも 3.5〜3.8 秒)。35 字で 4.5〜4.9 秒、140 字で約 7 秒(音声 25 秒)。
  - CPU だけで動く。GPU のメモリはほぼ動かず(約 10 MB)、GPU ロックは不要。
  - 出力は 48 kHz、モノラル、16 ビットで、そのまま書く。
  - 呼び出しは Python 3.8 以降で標準ライブラリだけ(`py -3.10 ...voicepeak_tts.py`)。一時の本文ファイルは `G:\Gtemp\tts_bench\tmp_voicepeak\` に作って消す。
  - `--map-instruct`(既定は無効)は 怒り → angry、喜び → happy と、弱/中/強 → 30/60/90 だけを対応づける。他のラベルは無視して注記する。
- **測定値**【実測】: 3 文で 5.56 / 7.09 / 7.20 秒(女性 1)、4.6〜4.9 秒/呼び出し。「3時」などの数字の読みは、耳で聞いていない。
- **規約(要点)**【原文】:
  - 商用利用は可、個人も対象、発売元への連絡は不要。
  - クレジットは義務でなく「明示できる」。同梱の規約に文言なし。
  - 禁止(同梱の規約、番号は版で異なる): 作った音声を素材として配る(8)、**本製品または出力した音声を使った他の音声合成技術の開発の研究や実用化(14)**、製品を持たない他者のために音声を作って渡す(13)、ネットワーク越しの操作(15)、別のソフトに組み込んで商用利用するときは問い合わせ(10)、1 ライセンス 1 台(8)。
  - **コマンドラインの自動利用は、規約のどこにも書かれていない**。禁止の条文も見つからなかった。【未確認】
  - 「利用許諾範囲」のページは本文が取得できなかった。【未確認】
- **この PC での扱い**: 利用者の決定で、自分が聞き比べ・採点するだけの用途に限る。出力を、他のエンジンの参照音声、学習、調整の目標、採点の正解にしない(14 の幅広い文言を避けるため)。外に出さない(`export` が除く)。強制の仕組みは `tools/tts_bench/restrictions.json`(README 11 章)。動画に使って公開するのは許されている。
- **FilmCraft への組み込み**: FilmCraft が VOICEPEAK を同梱する、または包んで配る形は、規約 10 の「別のソフトに組み込んで商用利用する」に当たりうるので、発売元に問い合わせる。【推測】

### 3.9 Seed-VC(声質変換。外部の試験ツールのみ)

- **ライセンスの結論**【原文】: コード GPL-3.0、重み(`Plachta/Seed-VC`)の表示も `gpl-3.0`(カードの本文は空)。リポジトリは 2025-11-21 から読み取り専用。**FilmCraft のリポジトリにコードを写さず、リンクも同梱もしない**。独立した外部プロセスとして、自分のクローンから動かす(ffmpeg を試験用に使うのと同じ扱い)。変換した音声とGPL の重みを製品に使えるかは未決。
- **場所**【実測】: `G:\Gtemp\tts_bench\engines\seedvc\repo`(Plachtaa/seed-vc、コミット 51383efd…)、venv は Python 3.10.11(6.1 GB)、重みは `checkpoints\` に 1.4 GB、`hf\hub` に whisper-small と bigvgan。全体 7.5 GB。重みは初回の読み込みで自動取得(初回 100 秒)。
- **罠**: ffmpeg が PATH に要る(pydub の mp3 出力。出力は使わないが走る)。webrtcvad はビルドできないが不要。参照が約 25〜30 秒を超えると、モデルのコードが切る。`bench.py --engines all` はこの記述子も拾ってテキストを送り、エラーになる(直接呼ぶ)。
- **測定値**【実測】(VOICEVOX の音声を、6.5 秒の参照へ。25 ステップ、cfg 0.7): 読み込み 15 秒、VRAM 約 4.1 GB。RTF: f0 なし 0.40(最初)、0.085、0.12。f0 あり 0.20、0.13、0.15。声の高さの輪郭の相関: f0 なし 0.84〜0.95、f0 あり 0.98〜0.99。f0 ありは歌声のモデル(44.1 kHz)。自然さは測っていない。
- 運用の詳細(品質ゲート、設定の効き目)は [voice-conversion-series.md](voice-conversion-series.md)。

## 4. ライセンスの一覧(公開の前に確かめること)

クレジットの文面は書きません。**条件の種類**だけを並べます。法的な助言ではありません。原文は `G:\Gtemp\tts_bench\STATUS\licences.md`、整理は [tts.md](tts.md) の 11 章にあります。

| エンジン | コード | 重み・声 | 商用 | クレジット | 再配布・ソース公開 | 透かし | 確かめること |
|---|---|---|---|---|---|---|---|
| Qwen3-TTS | Apache-2.0 | Apache-2.0(表示) | 明文なし(表示から読める) | 義務なし | Apache-2.0 の通常の条件 | 見当たらない | 複製する声の本人と録音の権利者の同意 |
| Style-Bert-VITS2 | AGPL-3.0(辞書は LGPL-3.0) | jvnv は CC BY-SA 4.0。他は声ごと | 声による | 声による。CC BY-SA は表示を要する | 改造して配る、ネットワークで使わせるときはソース公開。作った音声への share-alike の及び方は未確認 | 見当たらない | 使う声の規約、BERT のライセンス |
| GPT-SoVITS | MIT | mit(表示) | 明文なし | 義務なし | MIT の通常の条件 | 見当たらない | 同梱エンコーダの個別のライセンス |
| Irodori-TTS | MIT | MIT(v4-Large 系は Gemma) | 明文なし | 義務なし(引用の依頼のみ) | MIT の通常の条件 | SilentCipher が入る | 倫理条項(同意のない声の複製、なりすまし、偽情報の禁止)、silentcipher のモデルのライセンス |
| CosyVoice 3 | Apache-2.0 | 表示のみ Apache-2.0、「学術目的」の断り書き | 不明確 | 記述なし | — | 見当たらない | 断り書きが重みに及ぶか(解決していない) |
| Chatterbox | MIT | MIT(表示) | 明文なし | 記述なし | MIT の通常の条件 | Perth が全出力に入る | 保守終了の表明と HF の案内の食い違い |
| VOICEVOX | LGPL-3.0 または別ライセンス | 声ごと(44 キャラクター) | 声による(2 人は非商用のみ、5 人は条件つき) | **必須**(声ごとに文字列が決まる) | 作った音声を他者に許すときは同じ規約を守らせる。逆コンパイル禁止 | 見当たらない | 各キャラクターの規約ページの原文、DirectML.dll の規約 |
| VOICEPEAK | 市販品 | 市販品 | 可、連絡不要 | 義務なし | 音声ファイルを素材として配らない。別のソフトへの組み込みは問い合わせ | 確かめていない | 下の「EULA の制限」 |
| Seed-VC | GPL-3.0 | GPL-3.0(表示) | 未決 | — | コピーも同梱もしない | — | 変換した音声の製品利用 |
| Fish Speech(調べのみ) | 独自のコミュニティライセンス(年間収益 50 万ドル未満などの条件) | HF の表示は CC-BY-NC-SA-4.0 | 制限あり。表示が食い違う | "Built with Fish Audio" の条項(適用条件は未確認) | — | 見当たらない | 同意のない声の模倣の禁止。使わない扱い |

**EULA の制限があるもの(VOICEPEAK)**: 次の 4 つの種類の条件を、公開と検証の前に確かめます。

1. 作った音声を素材として他者に配らない。製品を持たない人のために音声を作って渡さない。
2. 製品や出力を、他の音声合成技術の開発の研究や実用化に使わない。条文が広く、聞き比べが当たるかは断定できないので、出力を他のエンジンの参照・学習・調整の目標・採点の正解にしない。
3. 別のソフトに組み込んで商用利用するときは、発売元に問い合わせる。1 ライセンス 1 台。ネットワーク越しの操作をしない。
4. コマンドラインでの自動利用が認められているかは、規約から読み取れない(発売元に確認するまで未確認)。

**公開の前に共通で確かめること**:

- 複製する声の本人と録音の権利者の同意([tts.md](tts.md) 11.5)。道具のライセンスは声の権利を与えない。
- 透かしを持つエンジン(Chatterbox、Irodori)は、既定のまま使う。外さない。
- 規約が「声ごと」のもの(VOICEVOX、Style-Bert-VITS2 の声)は、使う声の規約ページの原文を、公開の時点で読む。
- 動画の配信先が、合成音声や、実在の声に似せたものに申告を求める場合がある。この作業では確かめていない。【未確認】
- 調べの日付は 2026-11-12。規約は変わる。

## 5. 利用者本人の検証メモ(音読検証)

`E:\音読検証\日本語TTS_Qwen3-TTS検証まとめ.md`(作成日 2026-11-06)。**このメモは、原因の整理と今後の検証の方針で、測った数値や実験の結果は書かれていない。** 実測は [tts.md](tts.md) の 3〜5 章にある。

**日本語 TTS が誤読する 4 つの壁**(メモの 1 部):
1. 同形異音語と音訓の読み分け(人気、一日、辛い、角、橋と箸と端のアクセントなど)。
2. 数詞と助数詞の音便・連濁(1本、3本、6本、4時、1日)。
3. 高低アクセントと、アクセント句の結合(1 つのアクセント句に下がり目は最大 1 つ。東京駅のように結合で核が動く)。
4. 文脈で決まるポーズと文末の抑揚。

**Qwen3-TTS に特有の 4 つの現象**(2 部):
1. 日中韓の漢字が同じトークンを共有し、`language="Japanese"` でも中国語に引かれて読みや抑揚がずれる。
2. 読みの辞書の層が無く、乱数(シード)で読みやアクセントが毎回変わる(「ガチャ」)。
3. `instruct` で感情を強くすると、日本語の平らな拍のリズムが崩れる。
4. 150〜200 字を超える長文で、後半にピッチが高止まりする、早口になる、数字や助詞を飛ばす。

**3 つの罠**(3 部):
1. 全文をひらがな・カタカナにする: 漢字の意味と文字種の境界が手がかりなので、棒読みや同音語のアクセント崩壊を招くと予想している。
2. 読点を細かく打つ: 読点はポーズと同時にピッチのリセットになる。息継ぎが要る所だけに打ち、アクセント句だけを切りたい所は半角スペース。
3. `instruct` に個別の読みを書く: `instruct` は声全体のトーン・感情・話速のためで、30〜50 字の簡潔な指示にする。

**実践の方針**(4 部)と設定値:
- 誤読しそうな語だけを局所的にかなに開く(選択的かな開き)。数詞と日付は音便を反映して展開し、英略語はカタカナにする。
- 空白(半角スペース)、読点を 1 文に 1〜2 か所、`…` と `？` で語尾を誘導する。
- CustomVoice の `Ono_Anna` に、`instruct` の雛形「落ち着いたトーンの日本人ナレーター。標準語の正確なアクセントで、聞き取りやすく丁寧に話してください。」(文面は原文のまま)。
- Base の複製は、5〜8 秒のきれいな日本語の参照音声を使う。**`ref_text` は発話に一字一句、読点の位置まで一致させる**(不一致で抑揚が崩れる)。
- 長文は「。」「！」「？」で 1 チャンク 40〜80 字に分け、間に 0.3〜0.4 秒の無音を入れる。`torch.manual_seed(seed)` で固定する。

**4 段階の検証計画**(5 部):
1. 意地悪テストの組(20〜30 文、カテゴリ A〜E: 同形異音語、数詞、複合名詞、英略語、感情と長文)を作る。
2. 前処理の 4 方式(原文、全文かな、pyopenjtalk-plus による選択的かな開き、LLM の台本書き換え)を比べる。
3. `instruct` の文言、複製とプリセットの比較、チャンクの分け方と間の長さを比べる。
4. 音声認識(kotoba-whisper または faster-whisper)で聞き取り、期待のかな列との文字誤り率が悪い行だけ別シードで作り直す、自動検品の仕組みを作る。

**【推測】** このメモの方針の多くは、その後の作業で検証された。組と認識器の仕組みは `tools/tts_bench/` に実装され(readings 42 文、prosody 16 文など)、誤読の直し方([tts.md](tts.md) 3 章)と自動の確認([tts.md](tts.md) 5 章)に反映されている。ただし各項目の結果とメモの対応は、この文書では確かめていない。

## 6. 環境の置き場

現状は `C:` `D:` `E:` `G:` に分かれています。`F:` は 2026-11-12 から外れており使いません。`R:` は RAM ディスクで、再起動で消えます(STATUS の時点で存在しなかった)。

| 場所 | 中身 |
|---|---|
| `E:\Zfilmcraft_JPN\tools\tts_bench\` | 比較環境の本体(`bench.py`、ラッパー、記述子、組)。リポジトリ内、コミットしない |
| `E:\Zfilmcraft_JPN\tools\qwen3-tts\` | Qwen3-TTS の呼び出し(`filmcraft_tts.py`、リポジトリ内)と venv。認識器の Python もここ(`TTS_BENCH_ASR_PYTHON` で変更可) |
| `E:\filmcraft_JPN\sbv2\` | Style-Bert-VITS2 と venv、`model_assets\` |
| `E:\filmcraft_JPN\models\` | 認識器のモデル: `kotoba-whisper-v2.0-faster`、`japanese-hubert-base-phoneme-ctc-v4` |
| `E:\音読検証\` | 利用者本人の検証メモ |
| `%USERPROFILE%\.cache\huggingface` | Qwen3-TTS の重み(既定のキャッシュ)。他に `.cache\torch`、`.cache\whisper`、`.cache\gdown` が既にある |
| `%USERPROFILE%\.pkuseg` | Chatterbox が初回に書いた spacy_ontonotes(91 MB) |
| `%USERPROFILE%\AppData\Local\voicevox-engine\voicevox-engine\` | VOICEVOX のユーザー辞書(`user_dict.json`)。利用者のエディタのエンジンと共有 |
| `C:\Program Files\VOICEPEAK\` | VOICEPEAK の実行ファイルと同梱の規約(`license-ja.txt`) |
| `G:\Gtemp\tts_bench\engines\` | chatterbox、cosyvoice3、gpt-sovits、irodori、seedvc、voicevox(各自の venv を含む) |
| `G:\Gtemp\tts_bench\models\` | chatterbox、cosyvoice3、irodori の重み |
| `G:\Gtemp\tts_bench\hf\` | `HF_HOME`(Irodori、Seed-VC の重み。約 6.3 GB + 0.9 GB + 0.9 GB) |
| `G:\Gtemp\tts_bench\uv-cache\`、`pip-cache\`、`python\` | uv と pip のキャッシュ、uv が入れた Python |
| `G:\Gtemp\tts_bench\refs\` | 参照音声 `ref_f1`、`ref_m1`、`ref_f2`(Qwen3-TTS で作った声)と `refs.json`。私的な参照・声は `private_refs.json`、`private_voices.json`(リポジトリに写さない) |
| `G:\Gtemp\tts_bench\STATUS\` | エンジンごとの記録とライセンスの調べ |
| `G:\Gtemp\tts_bench\out\` | 出力(`smoke\`、`smoke-bench\`、`extra\`、`dev-voicevox\`)、`restricted_outputs.json`(VOICEPEAK の出力の SHA-1) |
| `G:\Gtemp\tts_bench\tmp_voicepeak\` | VOICEPEAK の一時の本文 |
| `G:\Gtemp\tts_bench\cv3_card.md` | CosyVoice 3 の配布ページの写し(ライセンスの確認用) |
| `D:\` | この作業の記録には、TTS 関連の置き場として出てこない(別の用途の資料がある)【未確認】 |

- `G:\Gtemp\tts_bench\gpu.lock` が GPU の排他ロック。30 分より古く、持ち主が動いていないものは、報告するだけで勝手に消さない(CONTRACT.md)。
- 公式のリポジトリ以外(コミュニティの再配布、インストーラー)からは取らない。コミットとモデルのリビジョンを記録する(CONTRACT.md)。
- 各エンジンの合計の大きさは、おおよそ次のとおり: Chatterbox 4.8 GB(venv)+ 重み約 3 GB、CosyVoice 3 は venv 6.6 GB + 重み約 9 GB、GPT-SoVITS 8.8 GB、Irodori 5.1 GB + キャッシュ約 6.3 GB、Seed-VC 7.5 GB、VOICEVOX 4.0 GB。1 エンジン約 30 GB 以内が約束。

## 7. 元の記録が薄く、ここに書けなかったこと

- 耳での品質の評価(誰も聞いていない)。自然さ、アクセント、数字(3時、4階、第2、20部)の読み。
- 静かな状態での速さの再測定(Qwen3-TTS の 2〜3 倍遅いという値は、他の作業と重なった状態)。
- 透かしが実際に検出できるか、外せるか。
- CosyVoice 3 の onnxruntime が GPU を使っているか。VOICEVOX の CUDA ビルド。
- GPT-SoVITS の英語混じりの文、`--trim-ref`、v5、v3、v2Pro。Irodori の bf16、`torch.compile`、v4-Large。
- VOICEVOX の各キャラクターの規約ページの原文。VOICEPEAK のコマンドライン利用の位置づけ。
- 利用者本人の検証メモには、実験の数値が無い。
