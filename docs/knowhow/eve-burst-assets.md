# EVE burst error PLUS: converted assets and how scenario names map to them

Personal technical study only. The converted PS2 data lives outside the repository
(`PS2_EVE_Bursterror解析データ`, read-only); nothing from it is copied, committed or published.
`tools/eve_burst/assets.py` is the resolver: `Assets(root)` turns the names used inside the scenario
JSON files into paths relative to that root.

```python
from assets import Assets
a = Assets(r"E:\filmcraft_JPN\PS2_EVE_Bursterror解析データ")
a.background("01______")      # '02_画像/背景/01______.png'
a.sprite("kyo", 1, "b")       # '02_画像/立ち絵/kyo_氷室恭子/kyo01bd.png'  (same as a.sprite("kyo01bd"))
a.bgm("eve039")               # '03_音声/BGM/eve039_<title>.wav'
a.voice("kyo0123")            # '03_音声/ボイス/kyo_氷室恭子/kyo0123.wav'
print(Assets.format_coverage(a.coverage()))      # or: python tools/eve_burst/assets.py <root>
```

Every method returns a path relative to the root (forward slashes) or `None`, ignores case and a
trailing `.bmp/.pbd/.adx/.ahx/.sfd/.png/.wav/.mp4`, and never raises on a missing file or folder.

## Where things are

| Scenario asset type (op) | Resolver | Folder under root | File |
| --- | --- | --- | --- |
| 背景 (0x8014, 0x801a) | `background` | `02_画像/背景`, then `イベントCG`, `日付画面`, `システム画面` | `<name>.png` |
| 背景（端末画面） (0x8041) | `background` | `02_画像/ハッキング画面` | `hack_k.png`, `hack_m.png` |
| (full-screen picture) | `event_cg` | `02_画像/イベントCG`, then `背景` | `<name>.png` |
| サブCG (0x8036) | `sub_cg` | `02_画像/サブCG` | `<name>.png` |
| 立ち絵 (0x8048, 0x804b) | `sprite` | `02_画像/立ち絵/<code>_<name>/` | `<code><NN><outfit>d.png` |
| BGM (0x8026) | `bgm` | `03_音声/BGM` | `eveNNN_<title>.wav` |
| 効果音, 音声 (0x800b, 0x8039, 0x8047) | `se` | `03_音声/効果音/<group>/`, then the voice folders | `<name>.wav` |
| ボイス (the `voices` list of a 0x8035 line) | `voice` | `03_音声/ボイス/<code>_<name>/`, then `その他/ADX形式のボイス`, then `効果音` | `<name>.wav` |
| ムービー (0x8008), 演出ムービー (0x8046) | `movie` | `04_動画/イベントムービー`, `日付表示`, `オープニング` | `<name>.mp4` |

Points that are not obvious from the names:

- The scenario's "background" command (0x8014) also shows full-screen event CGs: in the 87 scenarios
  1,969 background references are real backgrounds, 644 are event CGs (`s0010`, `k07fb`, `m1210`, `ev011`...)
  and 6 are date screens (`1203md`...). `background()` therefore searches all of them.
- A background name is `NN` + time-of-day letter + variant letters padded with `_` to 8 characters
  (`01______`, `02_n____`, `14hn____`). Case differs between scenario and disk in a few places
  (10 references); lookups are case-insensitive.
- Sub CGs are small windows (e.g. 272x247, 296x194) shown over the scene, not full frames.
- Folders are named `<code>_<人物名>` (`kyo_氷室恭子`); the resolver finds them by the code part, so
  renaming the Japanese half does not matter.
- `kat` is one voice/sprite set for both 桂木 (Kojiro route) and 鈴木 (Marina route); `pul` (voice) and
  `pur` (sprite) are the same person (プリン / プリシア). See `00_目録/キャラクターコード表.tsv`.

## Sprites (立ち絵)

Files are `<code><NN><outfit>d.png`, e.g. `kyo02bd`:

- `code`: 3 letters (`aka aqu gul hon kag kat koj kyo mar mat may mid nik pur sir uwe yay`).
- `NN`: two digits, an expression/pose number of that character (`00`, `01`, ...), not a mouth state.
- `outfit`: `a`, `b`, `c`, `d` = costume/figure (`kyo..a` school uniform, `kyo..b` field uniform;
  `may` and `pur` also have `c`; `pur` has `d`). Estimated by the data's author.
- trailing `d`: constant on every file (meaning unknown).
- 94 files, transparent RGBA PNG, canvas 320x448 (some 432x448), bottom-aligned on a 640x448 screen.
  KOJIROU.PAK and MARINA.PAK hold identical copies.
- Slots: `0x8048` (show sprite) takes a slot number: slot 2 (centre) 424 times, slot 3 23 times,
  slot 1 12 times. Slot 2 is the usual single speaker; 1 and 3 are the left and right of a two-shot
  (which side is which is inferred from the numbering, not verified). `0x804b` swaps the picture in
  the slot (expression change, 1,607 uses); `0x8049` clears all sprites; `0x8012` clears the screen.
- `sprite(code, pose, outfit)` builds the name from parts; `sprite_names(code)` lists what exists.

Mouth-open and blink images: **there are no separate open-mouth or blink variants of a picture.**
Each `NN` is a whole different pose/expression. Looking at the images (kyo, aka, yay, may): `00` is the
neutral picture with a closed mouth; most other numbers have a mouth drawn open, but together with a
different eyebrow/eye/blush (e.g. kyo01 angry and open, kyo02 embarrassed and open, kyo03 a bigger
pose change). There is no closed/open pair for one expression, so a talking mouth cannot be made by
switching two stills; the usable choices are alternating `00` with another number of the same outfit
(face changes too), or drawing the mouth ourselves. Short face-change clips exist as video:
`04_動画/表情アニメ/<code>_*/<from><to NN>.mp4` (e.g. `kyo00ad01.mp4` = kyo00ad -> kyo01ad, 8 frames
at 30 fps for "only the eyes and mouth change", 20-40 frames when the whole body moves; always
back to `00` from the others: `kyo01ad00.mp4`). `sprite_transition(from, to)` resolves them. These are
transitions between stills, not lip-sync loops; they are not blink loops either (not verified
frame by frame, the movies were not yet on disk when this was written).

Six sprites are never referenced by a scenario: `kyo02ad kyo03ad pur01bd pur02bd pur04bd sir02ad`
(probably used only as intermediate states of the face clips).

## Mouth and blink variants (drawn outside, named by rule)

Because the game has no open/closed pairs, the mouth and blink pictures are made outside FilmCraft
and joined to the script by file name with `tools/eve_burst/sprite_variants.py`. Nothing is written
into the dump. **The set in use is the one cut from other expressions** ("Made by cutting from other
expressions" below, decided 2026-11-06), in `eve_sprites/`. Pictures drawn by an image model
(Antigravity with Gemini, the instruction below) are kept apart in `eve_sprites_gemini/` and not used.

**Where:** a work folder outside the dump, by default `<root>/../eve_sprites/` (for the dump at
`E:/filmcraft_JPN/PS2_EVE_Bursterror解析データ` that is `E:/filmcraft_JPN/eve_sprites/`), one
subfolder per sprite code: `eve_sprites/kyo/`, `eve_sprites/aka/`... (`--variants DIR` picks
another folder; files directly in it, without the code subfolder, are found too). Keep it on the
same drive as the script so the paths in the script stay relative.

**Names:** `<base>` is the file name of the original without `.png` (`kyo01bd`). Every variant is a
PNG of **the same canvas size as the original, with the figure at exactly the same place**
(`anime.build` stacks them over the original without moving them):

| File | Picture | Goes into the script as | Needed |
|---|---|---|---|
| `<base>_a.png` `_i` `_u` `_e` `_o` | mouth open for that vowel (あ wide, い flat, う small round, え half, お round) | `expressions.<name>.vowelImages.{a,i,u,e,o}` | yes |
| `<base>_blink.png` | eyes closed, mouth closed | `expressions.<name>.blink` (V4) | yes |
| `<base>_open.png` | a plain open mouth (for kanji without a reading, letters) | `expressions.<name>.openImage` | optional: without it `_a` is used |
| `<base>_closed.png` | the same face with the mouth **closed** | replaces `expressions.<name>.image` | only for an original whose mouth is drawn open (most numbers other than `00`) |

So a face needs 6 files (`_a _i _u _e _o _blink`), 7 with `_open`, 8 when the original is drawn
mouth-open and needs `_closed` as its resting face. Case does not matter.

```bash
# what to draw for this script (TSV: character, expression, lines shown, spoken lines, file, kind, status)
python tools/eve_burst/sprite_variants.py --script ep01.fcscript.json --root "E:/filmcraft_JPN/PS2_EVE_Bursterror解析データ" --list > need.tsv
# write what exists into the script (or --out another file); missing files are listed on stderr
python tools/eve_burst/sprite_variants.py --script ep01.fcscript.json --root "E:/filmcraft_JPN/PS2_EVE_Bursterror解析データ" --report variants.json
```

Like `apply_voices.py` it changes the script in place unless `--out` is given, and keeps
`openImage` / `vowelImages` / blink pictures that are already set (`--overwrite` replaces them; a
blink given the older way, as an expression `<name>_blink`, also counts as set).
Running it again after more pictures are drawn adds only the new ones. The expressions it looks at
are those the script shows (a non-direction line's `expression`, else `defaultExpression`, else
`normal`, else the first by name, the same rule as `anime.build`); expressions only used by
directions are not listed.

**Instruction for the image model** (one picture per request; attach the original PNG):

> 添付の立ち絵 `kyo01bd.png`（320×448、背景透過 PNG）を元に、**口だけ**を「あ」の形に大きく開いた絵を描いてください。
> キャンバスの大きさ、人物の位置・大きさ・輪郭、髪、目、眉、服、色、線の太さ、塗りの調子、背景の透過は**一切変えない**こと。
> 拡大・縮小・切り抜き・余白の追加・位置の移動をしない。出力は元と同じ 320×448 の透過 PNG で、ファイル名は `kyo01bd_a.png`。

Variants of the same request: 「い」= 横に引いて歯が少し見える、「う」= すぼめて小さく丸く、「え」= 半開きで横長、
「お」= 縦長の丸、`_open` = 自然な半開き、`_blink` = 「**目だけ**を閉じた絵（まつげの線で閉じた目、口は閉じたまま）」、
`_closed` = 「**口だけ**を閉じた絵（表情は元のまま）」. Check each result by laying it over the original at 50 %
opacity: anything other than the mouth (or the eyes) that moves shows up as a double line. Image models
tend to re-render the whole picture slightly (line weight, colours, a shifted chin); if that happens, cut
the mouth region out of the result and paste it onto the original in an image editor instead.

### Made by cutting from other expressions

Many expressions of one costume are drawn on the same body and differ only around the eyes and the
mouth (`aka00ad`..`aka04ad`, `aka06ad`). For those the variants can be made mechanically, without an
image model, by pasting the mouth rectangle of one expression onto another:
[`tools/eve_burst/mouth_cutouts.py`](../../tools/eve_burst/mouth_cutouts.py).

```bash
python tools/eve_burst/mouth_cutouts.py --root "E:/filmcraft_JPN/PS2_EVE_Bursterror解析データ" \
    aka aqu gul hon kag kat koj kyo mar mat may mid nik pur sir uwe yay [--out-dir DIR] [--blink-source aka NN] [--overwrite] [--dry-run] [--report cut.json]
```

- Per code and outfit, every pair of pictures is compared (a channel or alpha difference of
  `--threshold`, default 40). Pairs whose difference stays inside the face (the top `--face-frac`,
  default 0.30, of the figure) and is small are the same pose. The changed pixels are split into
  connected components, the components into horizontal bands: the lowest band is the mouth, the
  bands above are the eyes and eyebrows.
- The base of a pose is `00` (else the picture with the fewest dark pixels at the mouth). A mouth
  that differs from the base over 3 rows or more and adds at least 8 pixels that are not skin (the
  inside of the mouth; skin = the median colour on the rectangle's edge) is drawn open: it is a donor,
  and its picture gets `_closed` (the base's mouth pasted in). A mouth in another closed shape (a pout,
  a frown) moves its line but adds no area (measured -16..+7, against +8..+103 for open ones), so it is
  neither. The vowels are the picture with the base's mouth and then each donor's mouth, sorted by how
  far it opens (the added area): widest `_a` (= `_open`), then `_o`, `_e`, `_u`, `_i`; with fewer
  mouths they repeat. A picture whose own mouth is closed keeps it as its resting face.
- Rectangles get `--pad` (3) pixels of margin and their outer `--feather` (2) pixels blend into the
  picture below; inside, the pixels are the donor's exactly. Existing files are kept unless `--overwrite`.
- `_blink` only with `--blink-source <code> <NN>` (a picture drawn with closed eyes; its eye
  rectangle, eyebrows included, goes onto each resting face of its pose). Without it there is no blink:
  no closed eyes are guessed.
- Review: `<out>/_review/<code>.png`, one row per picture, the face at 2x: original with the
  rectangles (red mouth, blue eyes), `_closed`, `_a _i _u _e _o`, `_blink`, and the pixels that differ
  between the original and `_a` in red. A skipped picture shows only its original, framed in red. The
  JSON report lists per picture the donors, rectangles, files and the reason for anything skipped.

Limits: the five vowels are not real mouth shapes, only different openings borrowed from other
expressions (an `お`-like round mouth may land on `う`). A picture alone in its pose gets nothing: other
poses have the head redrawn, not moved (shifting `aka07ad` or the `koj` heads onto another picture
still leaves about half of the face pixels different), and a hand over the mouth (`aka05ad`, `koj01ad`)
hides it anyway. A pose whose mouths are all closed (`aka..b`, `may..c`) gets nothing either.
Measured on all 17 codes (94 pictures): 51 got the five vowels (331 files, `_closed` for 25). `aka` 6 of
10 (00 01 02 03 04 06ad; 02 is closed in another shape, so it has no `_closed`), `kyo` 8 of 10, `may`
10 of 17, `pur` 8 of 14, `yay` 8 of 9, `mid` 4 of 4, `hon` 3 of 6, `mat` 2 of 2, `nik` 2 of 3; nothing
for `aqu gul kag kat koj mar sir uwe`. No blink: no picture is drawn with plainly closed eyes
(`yay05ad` and `pur03ad` close them in a smile).

How they are used: V2 shows `image` for the whole line, V3 shows the vowel's picture (or `openImage`)
while the voice is open, V4 shows the blink picture for about 0.12 s every 3–4 s. Each is a whole
sprite laid over the one below, so the variant must match the original everywhere except the mouth or
the eyes. Because the blink picture has the mouth closed, a blink waits for a moment when the mouth
is closed (a pause between words) instead of shutting it mid-word.

To place them as on the game screen (the sprite standing on the bottom edge, in proportion to the
background), build with `spriteAlign: "bottom"` and `spriteScale: 241` (1080 / 448) for the fitted
640x448 background with bars at the sides, or `backgroundFit: "fill"` and `spriteScale: 300`
(1920 / 640) to fill the 16:9 frame and cut 44 source pixels from the top and bottom of the
background (the sprite then stands about 130 px higher on it than in the game).

### 画像生成で口・目だけ作り、元の絵に貼り込む(第2版、2026-11-17)

切り貼りで作れない差分(第2版の台本で立ち絵 81 枚・191 ファイル = 母音 110 + 瞬き 81。`eve_out_v2/assets/missing_summary.md`)を、
画像生成(Gemini。利用者のアカウントで、手作業またはブラウザ操作)で**顔の部分だけ**描かせ、**口(または目)の枠の中だけ**を元の絵に貼り込んで作る。
道具は [`tools/eve_burst/paste_patches.py`](../../tools/eve_burst/paste_patches.py)(`prepare` / `paste`、試験 `tests/test_paste_patches.py` 11 件)、
作業場所は `E:/filmcraft_JPN/eve_out_v2/gen_work/`(手順はその `README.md`)、出力は `eve_out_v2/sprites_gen/`。どちらもリポジトリの外。
元の立ち絵を外部のツールに渡すので、使う前にツールの規約を確かめ、個人の視聴・研究の範囲にとどめる。

**前作の失敗(絵全体を生成)。** 立ち絵全体を渡して「口だけ変える」と頼むと、1024×1024・白背景で返り、位置・線・塗りも少しずつ描き直された
(上の "Instruction for the image model"、[text-to-video-details.md](text-to-video-details.md))。重ねると口以外に二重線が出るので、前作では使わなかった【実測】。

**今回の方法。**
1. `prepare`: 台本で出る行数の多い順に並べ(`gen_work/priority.tsv`)、肌色の顔の中の線から口(赤)と目(青)の枠を推定する(`rects_preview.png`、全体は `_rects_review.png`)。
   推定が外れた 8 枚は手で直した(`rects.json` の `"edited": true`)。顔を **3 倍に拡大して白地に切り出した `face.png`** と、指示文 `prompt.txt` を作る。
2. 指示文は【共通】(同じ人物・絵柄・線・塗り・大きさ、縦横比と構図を変えない、指定した部分以外を描き直さない、描き足さない、1 枚だけ返す)と、
   1 枚ごとの依頼(「あ」〜「お」の口、または軽く閉じた目)。**1 枚ずつ別の依頼**にし、結果を `out/a.png … blink.png` に置く。
3. `paste`: 結果は大きさも余白もまちまちで返る(`face.png` の約 200 px 幅に対して約 2,000〜2,500 px 四方、17 通り【実測】)。
   枠の外の部分で `face.png` との相関をとり、倍率と位置を粗く探してから詰める。一致度(`score`)が 0.8 未満、または枠を覆っていなければ失敗にする。
   色をチャンネルごとに合わせ(上限あり)、元の解像度に戻して、**口・目の枠の中だけ**を貼る。枠の外は 1 画素も変えない(毎回検査し、`changedOutsideRects` に記録。全件 0【実測】)。透明度は変えない。

**貼り込みの改良。** 枠の中を全部貼ると、生成側が肌を少し柔らかく・別の色調で描き直しているため、**枠が四角く浮いて見えた**【実測】。
そこで、元の絵と一定以上(既定 18)違う画素(線・口の中・まぶた)だけを、2 画素広げてぼかした重みで貼り、さらに枠の縁 2 画素の帯で元との色の差の中央値をとって合わせる
(`change_mask`、`ring_offset`。`--diff-threshold 0` で以前の矩形全体に戻る)。試験 `test_only_changed_pixels_are_pasted` が、
枠の隅の肌が元のままであること、以前の方式では隅が変わることを確かめる。

**実測(`sprites_gen/paste_report.json`、2026-11-17 10:06 時点)。**

| 項目 | 値 |
|---|---|
| 処理した立ち絵 | 27 枚、結果 54 件(`out/` の画像 54) |
| できたファイル | 24 枚・51 ファイル(第1・2話分の上位から、ほかの行数上位の絵も一部) |
| 一致度(成功分) | 0.80〜0.998。絵ごとの最低値は 24 枚中 19 枚が 0.92 以上、低いのは kyo00ad 0.91・pur02cd 0.919・sir00ad 0.87・may00ad 0.82・yay00bd 0.80 |
| 失敗 | 瞬き 3 件(茜の 2 枚 0.73・0.78、真弥子の 1 枚 0.76)。yay00bd(弥生)の瞬きは 0.80 で閾値すれすれ |
| 1 ファイルの所要 | 約 2 分(生成・保存・貼り込み) |

失敗の原因は、**原画が低解像度のドット絵で、生成が線や形を清書してしまう**ため、位置合わせが合わないこと【推測: 失敗した絵の見た目から】。
頼み直しの指示文には「原画はドット絵の低解像度。線や形をきれいに描き直さない。眼鏡・髪・輪郭の線は元のピクセルの形のまま」を足した(`gen_work/<名前>/prompt.txt` の追加の注意)。

**起きた問題と対処。**

| 起きたこと | 対処 |
|---|---|
| 顔を 4 つ並べた絵が返る | 指示文に「顔は 1 つだけ。並べない」の一文を足して解消 |
| ダウンロードが約 1 割失敗する、別の依頼の絵と取り違える | 保存した絵を目で確かめてから `out/` に置く。取り違えは一致度で落ちることが多いが、同じ人物の別の口は通るので目視が要る |
| 片目だけ閉じたウインク風の瞬き | 貼り込みは成功してしまう(一致度では分からない)。確認用の画像で見て頼み直す |
| 約 90 分で利用上限に達する | 上限が戻るまで待つ。第1・2話の分(20 枚・55 ファイル)から順に作る |

**人の採否。** 動画に使うのは目で見て良かったものだけ。`sprites_gen/gallery.html` に、立ち絵ごとの成功した種類・失敗した種類・最低一致度と、
確認用の画像 `_check/<名前>.png`(左が貼り込んだ結果、右が元の絵を薄くして変わった画素を赤、貼った枠を青)を並べてある。
採用した分だけを `sprite_variants.py --variants` で台本に入れる【未確認: 採否はまだ】。前髪で目が隠れる絵(koj00ad・koj00bd)とサングラスの gul00ad は瞬きを作らない。

## Audio

- BGM: `03_音声/BGM/eveNNN_<title>.wav` (47 tracks `eve001`..`eve047`; the title is part of the file
  name, so `bgm("eve039")` matches by the `eve039_` prefix). The same names exist in SYSTEM, KOJIROU
  and MARINA PAKs with identical content; one converted file each.
- Voices: `03_音声/ボイス/<code>_<name>/<code><4 digits>[letter].wav`, 48 kHz mono, one folder per
  speaker code (`aka aqu dep gul hon kag kat koj kou kyo mar mat may mid nik pul sir yay`).
  Numbers are per code (`kyo0001`..`kyo1985`-ish), not per scenario. A trailing letter (`kyo0219b`,
  `may1512C`, `dep0503a/b/c`) is a continuation part of one line; the scenario writes it with any case
  (`yay1128B`). A line can carry several voice names in its `voices` list.
- Non-person voices in the same folder tree (24 kHz): `j_擬音` (`j301`..`j7xx`, Kojiro route onomatopoeia),
  `m_擬音` (`m2xx`..`m6xx`, Marina route), `se_効果音` (`se25`...), `eve_ジングル` (`eve_51b`...).
  These are dialogue-line sounds (`.ahx`).
- Effect commands play the `.adx` versions: `03_音声/効果音/{se_一般効果音, j_番号付き効果音,
  m_番号付き効果音, eve_ジングル, sysse_システム音}/<name>.wav`. The same `j`/`m`/`se` name often
  exists both as `.ahx` (ボイス) and `.adx` (効果音); the game uses `.ahx` for a message line and
  `.adx` for an effect command, so `voice()` prefers `ボイス` and `se()` prefers `効果音`, each with the
  other as fallback. Scenario type `音声` (j/m numbers) goes through `se()`.
- Nine `.adx` voices sit in `03_音声/その他/ADX形式のボイス` (`may3000`..`may3005`, `kat0995`,
  `koj9999`, `mar9999`); `voice()` and `se()` find them.
- Effect names with underscores or letters: `se04_a`, `se04_b`, `se001a`, `se018b`, `eve_51a`..`eve_51d`.

## Same name in several PAKs

SYSTEM.PAK, KOJIROU.PAK and MARINA.PAK repeat files under the same name. The converter compared MD5
and wrote one file per name; no same-name pair differed. So a name resolves to exactly one file and the
PAK (the scenario JSON's `asset.pak`) does not matter for lookup. Sprites (94) and day-movies (5) are in
KOJIROU and MARINA; BGM (47) in all three; 156 + 144 event CGs in SYSTEM+KOJIROU / SYSTEM+MARINA
(SYSTEM holds them for the gallery); backgrounds are 40 Kojiro-only, 65 Marina-only, 50 both. Origins
of each file are in `00_目録/全ファイル一覧.tsv` (columns 元PAK, PAK内番号).

## Coverage

Run `python tools/eve_burst/assets.py <root>` (or `Assets(root).coverage()`). It scans all 87 scenario
JSONs (114,906 instructions) and reports, per type, references, distinct names and unresolved names
with count, the first scenarios using them, and whether `00_目録/全ファイル一覧.tsv` lists the file
(`in_catalog`: true means "should exist but is not on disk", false means a real gap).

Final check on the completely copied data folder (every file in the catalog is on disk): every
asset reference in all 87 scenarios resolves, 0 unresolved in every type.

| Type | References | Distinct names | Unresolved |
| --- | ---: | ---: | ---: |
| 背景 | 2,619 | 490 | 0 |
| 背景（端末画面） | 23 | 1 | 0 |
| 立ち絵 | 2,066 | 88 | 0 |
| サブCG | 146 | 26 | 0 |
| BGM | 1,019 | 43 | 0 |
| ボイス (lines' `voices`) | 16,229 | 15,503 | 0 |
| 効果音 | 884 | 79 | 0 |
| 音声 (j/m numbers by effect commands) | 229 | 84 | 0 |
| ムービー | 9 | 9 | 0 |
| 演出ムービー | 12 | 7 | 0 |

Notes:

- Voices: the catalog has 15,505 voice files; `koj9999` and `mar9999` exist but no scenario uses them.
- Movies: 9 event movies (`scene01`..`scene10`, no `scene04`) and 7 day movies (`1202`..`1207`, `1209`).
- 立ち絵: 88 of the 94 sprites are referenced; the 6 others are listed above.

Gaps worth knowing (not asset-resolution failures):

- `c01` (the "???" route of `a01`) does not exist on disk, so no scenario or asset for it.
- No mouth-open or blink still images (see Sprites); drawn ones are joined by name, see
  "Mouth and blink variants".
- `hack_k`/`hack_m` are the terminal screens: they are images only, the scenario passes a flag.
- Unverified: whether the `表情アニメ` clips contain a blink; whether sprite slot 1 is left and 3 is right.


## Protagonist sprites (the hero of a route)

In their own route the game never draws the player character, so a script converted from that
route alone can have `koj` (小次郎編) or `mar` (まりな編) with no `expressions`, and a speaker with
no picture is not shown (the rule is in [script.md](../script.md): the line's `expression`, else
`defaultExpression`, else `normal`, else the first by name). The data has their sprites all the
same: `02_画像/立ち絵/koj_天城小次郎/koj00ad.png`, `koj00bd`, `koj01ad`, `koj01bd` (and mar's in
`mar_法条まりな/`).
[`tools/eve_burst/protagonist_sprites.py`](../../tools/eve_burst/protagonist_sprites.py) gives each
protagonist of a script (a scene `pov` in `--who`, default `koj,mar`) that has no expressions
every sprite of theirs, named as the converter names them (`koj00ad` -> `00ad`, resolved with
`assets.py`), and `defaultExpression` (`00ad`, else the first of outfit `a`, else the first). Lines
keep their own `expression`; the others show the default. A protagonist that already has
expressions is left alone (`--fill-default` only adds a missing `defaultExpression`).

```
python tools/eve_burst/protagonist_sprites.py --scripts "eve_out/voiced/*.fcscript.json" \
    --root "E:/filmcraft_JPN/PS2_EVE_Bursterror解析データ" --in-place     # or --out-dir DIR [--tag T]
```

Image paths are written relative to the output script, and the script's other relative paths are
rebased when the output goes to another folder. Measured on the 29 episode scripts
(`eve_out/series`, and `eve_out/adapted`): every protagonist already had the four sprites, because
the episodes carry the character table of the whole game (the protagonist's sprites from the other
route), and their lines without an `expression` show the first by name, `00ad`. The tool changed
nothing there; it matters for a script cut from one route only. Tests:
`tools/eve_burst/tests/test_protagonist_sprites.py`.
