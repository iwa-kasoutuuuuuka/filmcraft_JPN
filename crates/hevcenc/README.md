# filmcraft-hevcenc

Clean-room, pure-Rust (no `unsafe`) H.265 / HEVC **encoder**, written from the public ITU-T
Rec. H.265 (ISO/IEC 23008-2) specification, edition 08/2021 (V8). FilmCraft exports HEVC with
it where the system has no hardware HEVC encoder. It is an L0 crate: it depends only on
`filmcraft-bitstream`, `thiserror` and optionally `rayon` (feature `threads`), and builds for
`wasm32-unknown-unknown`.

No code was taken from or written while reading x265, FFmpeg, libde265, Kvazaar, the HM reference
software or any other encoder. The specification tables (CABAC `initValue`s, the DCT matrix,
`intraPredAngle` / `invAngle`, the interpolation filters, the chroma QP table) are
`src/spec_tables.rs`, a copy of FilmCraft's own decoder table file, which
`crates/hevc/tools/extract_tables.py` extracted from the specification text. ffmpeg is used only
as an external test oracle (`tests/oracle.rs`).

## What it produces

| | |
|---|---|
| Profile / tier | Main, main tier (4:2:0, 8-bit); the level is the lowest that fits size and rate |
| Pictures | IDR (`IDR_W_RADL`) every `keyint` frames, P pictures (`TRAIL_R`) referencing the previous picture; no reordering (decode order = output order) |
| Structure | one slice per picture; CTB 32×32; CUs 32 / 16 / 8, 2N×2N only; the transform block is the CU (no RQT split: TBs 8..32 luma, 4..16 chroma) |
| Intra | all 35 luma modes (planar, DC, 33 angular), chroma = luma mode (`intra_chroma_pred_mode` 4) |
| Inter | merge (spatial and zero candidates, `MaxNumMergeCand` 3), skip, AMVP with quarter-sample motion; one reference picture |
| Entropy coding | CABAC for every syntax element |
| In-loop filter | deblocking (8.7.2) on CU edges, one QP per picture |
| Rate control | fixed QP, or one-pass average bitrate (per-picture QP from a rate model per picture type, corrected by the bits spent against the budget) |
| Off | AMP, SAO, PCM, scaling lists, transform skip, sign data hiding, TMVP, tiles / WPP, weighted prediction, `cu_qp_delta` |
| Signalling | VUI colour description (H.273 code points, full / limited range), sample aspect ratio, timing |
| Output | 4-byte length-prefixed NAL units (MP4 / MOV samples, parameter sets for `hvcC`) or Annex B |

## Design

Per CTB the encoder runs a rate-distortion search and then writes the decisions:

1. **Coding quadtree.** For each CU size from 32 down to 8, the best CU at this size is coded and
   reconstructed; then the four children are searched recursively and the cheaper of the two is
   kept (cost = SSE + λ·bits, λ = 0.57 · 2^((QP − 12) / 3)). The reconstruction and the neighbour
   maps (CU depth, skip flag, intra mode, motion) are saved and restored around each trial, so
   every trial predicts from exactly what the decoder will have.
2. **Intra.** Planar, DC and every second angular mode, plus the three most probable modes, are
   scored by SATD + √λ·(mode bits); the neighbours of the best angular mode are added; the two
   best are fully coded (luma and chroma) and compared by RD cost.
3. **Inter (P pictures).** Every distinct merge candidate is tried as skip (prediction only) and
   as merge with residual; then a motion search (integer diamond from the AMVP and merge
   candidates, ±64 samples, then half- and quarter-sample refinement by SATD + √λ·(mvd bits))
   gives an AMVP CU with the cheaper predictor. Intra is tried too unless a skip is already cheap.
4. **Bits.** The same syntax writer (`syntax.rs`, `residual.rs`) drives the arithmetic coder and a
   CABAC cost estimator that tracks the context states, so RD decisions see the real binarization
   and context costs (the estimator starts from the contexts at the CTB start).
5. **Transform / quantisation.** Forward DCT by the specification matrix; quantisation with a
   dead zone (rounding offset 1/3 intra, 1/6 inter). Scaling and the inverse DCT follow 8.6.3 /
   8.6.4.2 exactly (16-bit clipping of the first stage), so the encoder's reconstruction is the
   decoder's.
6. **Pictures.** Inputs whose size is not a multiple of 8 are padded by edge repetition and the
   conformance window crops them (4:2:0 crops in whole chroma samples, so an odd width or height
   keeps one repeated column / row). With fixed QP, P pictures use QP + 2.
7. **Deblocking.** After the last CTB the whole reconstruction is deblocked as 8.7.2 specifies
   (bS from intra / coded luma / motion, the luma strong / weak filters, chroma where bS is 2);
   intra prediction inside the picture uses the unfiltered samples, as in the decoder.
8. **Rate control.** `RateControl::Bitrate` picks each picture's QP from
   `bits = c · 2^(−(QP − 12) / 6)` (one `c` per picture type, updated after every picture), with
   the target corrected by the overspend so far over about a second; QP steps between P pictures
   are bounded.

Each piece is checked against the specification by decoding: every test stream is decoded by
FilmCraft's own HEVC decoder (`filmcraft-hevc`, dev-dependency) and must reproduce the encoder's
reconstruction **sample for sample**; ffmpeg decodes the same streams in `tests/oracle.rs`.

## Never crash

Settings are validated (16..=8192 per side, 0 < fps ≤ 1000, keyframe interval 1..=10000,
QP 0..=51) and frames bounds-checked before use; picture encoding runs under `catch_unwind`, so a
bug becomes `Error::Encoder` and the encoder refuses further work. Hostile-setting tests live in
`src/tests.rs`.

## Not yet

SAO, B pictures, Main 10, RQT transform splits and NxN intra, AMP, rate-distortion optimised
quantisation, WPP / slice-parallel encoding (one picture is encoded on one thread today).
