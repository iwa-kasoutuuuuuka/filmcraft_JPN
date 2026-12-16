# qwen3_ft: Qwen3-TTS 1.7B のキャラ別 LoRA ファインチューニング

調査と設計は [docs/knowhow/tts-finetune.md](../../docs/knowhow/tts-finetune.md)。個人の研究用で、録音・学習データ・モデルは
リポジトリの外に置き、公開しません。実行は Qwen3-TTS の venv で、`-I` を付けます。
置き場(2026-11-16 時点。G: は空きが無くなり、古いものと完成したものを移した): `E:\Gtemp\qwen_ft\`(雄二・モン・舞・PUR・REI、評価、聞き比べ)、
`D:\Gtemp\qwen_ft\`(RUK・AYA・HON・ADO・MAR・SAK・HIM)。新しい作業は `BASE=` で場所を選ぶ。古いスクリプトの `G:/Gtemp/qwen_ft` は読み替える。

```bash
PY=tools/qwen3-tts/.venv/Scripts/python.exe
# 1. 学習セット(lo_train_data.py の dataset から。24 kHz 化・長さ・ASR 照合・感情グループ)
$PY tools/qwen3_ft/build_dataset.py --meta G:/Gtemp/lostone_train/dataset/meta.jsonl \
    --wavs G:/Gtemp/lostone_train/dataset/wavs --code YUJ --out G:/Gtemp/qwen_ft/YUJ
# 2. 音声をコード列へ
$PY -I tools/qwen3_ft/finetune.py prepare --data G:/Gtemp/qwen_ft/YUJ/raw.jsonl --out G:/Gtemp/qwen_ft/YUJ/train.jsonl
# 3. 学習(エポックごとにマージ済みの完全なチェックポイントを保存)
$PY -I tools/qwen3_ft/finetune.py train --data G:/Gtemp/qwen_ft/YUJ/train.jsonl --out G:/Gtemp/qwen_ft/YUJ/run1 \
    --name yuji --epochs 3 [--ref-mode style]
# 4. 聞く
$PY -I tools/qwen3_ft/finetune.py synth --model G:/Gtemp/qwen_ft/YUJ/run1/checkpoint-epoch-2 --speaker yuji --text "…" --out a.wav
```

- VRAM: バッチ 1〜2、勾配チェックポイント、LoRA r=16 で約 4.5 GB(他の処理が 11.5 GB 使っていても動く)。30 クリップ 1 エポックが約 12 秒。
- `--ref-mode`: `fixed`(既定、全体の重心の 1 話者)/ `style`(感情グループごとに重心、`<name>_<group>` の話者が増える)/ `self`(各録音自身)。
- 検証済み(2026-11-13): 杏子 30 クリップの試運転(学習 → 保存 → 合成 → Whisper で読みを確認)。**聞いての品質評価はまだ**。
- ASR 照合済みの録音は、いま杏子と見城だけ(`lo_train_data.py asr --codes …` で足せる)。照合なしの行も使えるが、`--require-asr` で絞れる。

## 演技(スタイル)を増やす
`cluster_styles.py --raw OUT/raw.jsonl --train OUT/train.jsonl --k 4` で、録音の高さ・音域・強さ・速さ・語尾の動きから
スタイルグループを作り(`group` を書き換え、元は `*.neutral.jsonl`)、`finetune.py train --ref-mode style` で学習する。
推論は `--speaker <名前>_<グループ>`。雄二(516 本)の実測(2026-11-13、学習に無い 6 文): 読みの一致 0.99 はそのまま、
声の高さは high_rising 14.2 / flat_even 8.5 / falling_wide 7.8 半音(学習データの重心は 14.5 / 8.8 / 9.5)で話し分けられる。
音域と語尾の差は小さい。聞いての評価はまだ。
6 スタイル(k=7、小さい群は統合、5 エポック)の実測(同じ 6 文): 読みの一致 0.98〜0.99。high_rising は高さ 14.4 / 音域 14.2 / 語尾 +1.9 で
学習データの重心(16.5 / 11.3 / +1.4)に近い。flat_loud も平ら(音域 9.7)。falling_wide・wide_rising は音域と語尾が重心まで出ない(6 文では誤差も大きい)。

## 評価(30 文、2026-11-14、`evaluate.py` と `eval_ja.txt`)
| モデル | 読みの一致 | 誤読(30 文中、一致 0.9 未満) | 音域の平均 | スタイル間の高さの差 | スタイル間の音域の差 |
|---|---:|---:|---:|---:|---:|
| A 6 スタイル(照合なし) | 0.960 | 4.8 | 10.5 | 5.0 | 1.1 |
| B 5 スタイル(ASR 照合後 489 本) | 0.966 | 3.6 | 11.4 | 4.3 | 1.9 |
| C スタイルなし(照合なし) | 0.957 | 5.0 | 11.0 | - | - |
照合後の B が読み・音域ともわずかに良い。スタイルで効くのは高さ(high_rising)だけで、音域・語尾の話し分けは小さい。6 文の測定は楽観的だった(0.99)。

## スタイルの差を広げる(`--style-gain 3 --learn-styles`、2026-11-14)
原因: スタイルごとの話者ベクトル(重心)のコサイン類似度の最小が 0.995 で、ほぼ同じだった(話者エンコーダは声質を測り、抑揚をほとんど見ない)。
対策: 平均から 3 倍に離し、ベクトル自体を学習(`--style-lr 1e-3`)。30 文の実測(B → D): スタイル間の高さの差 4.3 → 6.8 半音、音域の差 1.9 → 3.0 半音、
high_rising の高さ 12.2 → 14.5(学習データの重心 14.65)。flat_loud は読みの一致 0.949・誤読 7 文と悪化。語尾の動きの差は小さいまま。
さらに広げた E(`--style-gain 5 --style-lr 2e-3`、6 エポック、損失 0.26 まで下がり過学習ぎみ)は、D より良くならなかった:
読みの一致 0.963 → 0.956、誤読 4.6 → 5.6、高さの差 6.8 → 6.4、音域の差 3.0 → 2.9、語尾の差 2.3 → 2.7。**ここが頭打ち。採用候補は D(ゲイン 3、5 エポック)。**

## 1 キャラを最初から最後まで(`run_character.sh`、2026-11-15)
```bash
BASE=D:/Gtemp/qwen_ft SUFFIX=3 BUILD_ARGS="--min-s 1.0 --short-s 2.0" K=7 MG=25 bash tools/qwen3_ft/run_character.sh MON mon
```
学習セット作り → コード化 → スタイル分け → D の設定(ゲイン 3、スタイルベクトルを学習、4 エポック)で学習、までを 1 本で行う。
- `--short-s 2.0`(build_dataset): 1〜2 秒の短い録音(ああ、なに？)は `short` という独立したスタイルにし、クラスタに入れない
  (`cluster_styles.py` が `short` を除外して保つ)。2 秒未満を学習から外していたせいで、短い台詞がほとんど読めなかった。
  `short` が `--min-group` 未満なら通常のグループに戻す。
- ASR 照合は全キャラ済み(`meta.jsonl`、元は `meta.jsonl.bak_before_multi_asr`)。照合は音素ベース(Whisper + HuBERT CTC)なので、
  かな/漢字の表記違いでは外れない。自前の評価(`evaluate.py`、Whisper の文字列類似度)は表記違いを誤読と数えるので低めに出る。
- `eval_ja_12.txt`: `eval_ja.txt` の先頭 12 文(速い評価用)。

## 複数キャラの結果(2026-11-15、30 文、`evaluate.py`)
| キャラ | 読みの一致 | 誤読(30 文中) | 高さの差 | 音域の差 | 備考 |
|---|---:|---:|---:|---:|---|
| モン | 0.967 | 3.8 | 2.1 | 2.0 | short 群 0.960〜0.966 |
| 舞 | 0.957 | 4.9 | 1.5 | 1.4 | |
| PUR | 0.959 | 5.2 | 3.3 | 0.7 | |
| HON / ADO | 0.917 / 0.933 | | | | 読みが弱い(データが少ない) |
| SAK / HIM | | | | | データが少なく、スタイルが 1 つだけ |
- 声の高さ・音域の差は、300 本前後だと 1.5〜3 半音止まり(雄二は 6.8 / 3.0)。k=9 に増やしても改善しなかった。**データ量が上限**。
- 短い台詞(約 7 文字以下)は原作の録音を使う(`ep22_mix.py` の方式: 発声できる文字数が 7 以下の行は元の録音の音量を合わせて差し替える)。
- **聞いての品質評価は、全 12 キャラの聞き比べ音声(`E:\Gtemp\qwen_ft\listen2\`)を作った段階。感想はこれから。**

## 複数タイトルのデータを作って混ぜる(2026-11-24、同じ声優の小次郎・まりな)
経緯と結果は [docs/knowhow/tts-multi-title-and-sbv2.md](../../docs/knowhow/tts-multi-title-and-sbv2.md)。出力先は、すべてリポジトリの外(中を指すと拒否する)。
どれも `--root` の解析データは読み取りのみ。入力は信用せず、行数・サイズに上限があり、壊れた行は数えて飛ばす(止まらない)。

```bash
PY=tools/qwen3-tts/.venv/Scripts/python.exe
# 1. タイトルごとに meta.jsonl を作る(Lost One の dataset と同じ形)。台詞表の形がタイトルで違うので、道具が分かれている
$PY -X utf8 tools/qwen3_ft/burst_dataset.py --root "<Burst Error PLUS の解析データ>" --out G:/Gtemp/burst_train [--codes koj,mar]
$PY -I -X utf8 tools/qwen3_ft/tfa_dataset.py --root "<TFA の解析データ>" --out G:/Gtemp/tfa_train [--codes koj,mar] [--drop-list …/voice_mismatch.txt]
$PY -I -X utf8 tools/qwen3_ft/ng_dataset.py  --root "<NG の解析データ>"  --out G:/Gtemp/ng_train  [--codes KOJ,MAR] [--drop-list …/voice_mismatch.txt]
# 2. 各タイトルで tools/eve_lo/lo_train_data.py asr(音素ベースの照合)→ build_dataset.py(raw.jsonl、report.json)
# 3. 混ぜる → prepare → スタイル分け → タイトルの接頭辞 → 学習
$PY -I -X utf8 tools/qwen3_ft/combine_titles.py combine --in …/BEKOJ/raw.jsonl --title BE --in …/TFAKOJ/raw.jsonl --title TFA \
    --in …/NGKOJ/raw.jsonl --title NG --out …/COMB3KOJ
$PY -I tools/qwen3_ft/finetune.py prepare --data …/COMB3KOJ/raw.jsonl --out …/COMB3KOJ/train.jsonl
$PY tools/qwen3_ft/cluster_styles.py --raw …/COMB3KOJ/raw.jsonl --train …/COMB3KOJ/train.jsonl --k 7 --min-group 40
$PY -I -X utf8 tools/qwen3_ft/combine_titles.py relabel --raw …/COMB3KOJ/raw.jsonl --train …/COMB3KOJ/train.jsonl --prefix-title TFA   # NG も同様
$PY -I tools/qwen3_ft/finetune.py train --data …/COMB3KOJ/train.jsonl --out …/COMB3KOJ/run_D --name koj --epochs 3 \
    --ref-mode style --style-gain 3 --learn-styles --style-lr 1e-3
```
- `burst_dataset.py` / `tfa_dataset.py` / `ng_dataset.py` の共通: 台詞表の話者が、その人物のものだけを使う(曖昧な話者名は、TFA だけ数えて残し、NG は使わない)。
  外した行は `exclude` に理由を書く(`no_words`、`name_label`、`mixed_speakers`、`ambiguous`、`other_speaker`、`duplicate_audio`、`voice_mismatch`、`no_recording` など)。
  `--drop-list` は、話者埋め込みで「別人の声」と判定した録音の ID(1 行 1 つ)。**混ぜる前に、同じ声かどうかを話者埋め込みで確かめる**(同じ人は 0.4〜0.7、別人は 0.25 以下)。
- `ng_dataset.py` は、録音が話者ごとのフォルダに無いので、全フォルダを番号で引く(`MAX_INDEX` の上限あり)。
- `combine_titles.py combine`: 先頭以外のタイトルの ID は `<タイトル小文字>_<元の ID>` になり(元は `src_id`)、WAV は `OUT/wavs/` にコピーされる。タイトルは最大 8。
  `relabel` は 2 回流しても、それ以上は変わらない(`--prefix` で接頭辞を変えられる)。
