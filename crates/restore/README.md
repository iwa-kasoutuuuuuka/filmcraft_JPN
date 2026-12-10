# filmcraft-restore

Restoration of analogue-video captures (VHS, Video8, Betamax, …) on Y'CbCr planes. Layer L1:
depends only on `filmcraft-frame` (and rayon). Plan and background: [docs/knowhow/vhs-restoration.md](../../docs/knowhow/vhs-restoration.md).

| Module | What it does |
|---|---|
| `deinterlace` | `bob`: one field rebuilt to a full picture. Edge-based line averaging gives the spatial guess; the opposite field from half a frame before and after gives the temporal guess; local motion (spread two pixels sideways) limits how far the result may leave the temporal guess, and where the temporal guess lies between the kept lines it is woven in even under motion. `flicker_filter`: Field Options ▸ Flicker Removal (vertical [1 2 1]/4). |
| `field_order` | Which field comes first, measured from the pictures: per pixel, the comb of the two possible cross-frame weaves is compared (after a sideways blur, capped), and the sum is judged as a z-score, so tape noise cancels out. Progressive and still material give no answer. |
| `vhs` | VHS-specific repairs. `Repair` (one frame): map a wrong capture range to 16–235, straighten line jitter, move delayed chroma back, undo chroma bleed, hide the head-switching lines at the bottom (black, or the last clean line of the field repeated). `Temporal` (a window of frames): dropouts, dot crawl, noise, flicker. `analyze` / `analyze_runs` measure all of it from frames: rough bottom lines (each sample against its left and right neighbours); the offset that lines chroma edges up with luma edges (normalised cross-correlation of gradient magnitudes, sub-pixel); robust darkest and brightest luma after a light blur, acted on only when clearly outside 16–235; line offsets; chroma edge sharpness at sharp luma edges; dropout streaks; the two-frame pattern; frame brightness against its neighbours; noise from motion-compensated frame differences. |
| `tbc` | Line jitter: every line's offset against the same field's lines 2 and 4 above and below (integer search plus one Lucas–Kanade step), voted by eight segments of the line so a curved edge does not count; two passes; Catmull–Rom resampling. |
| `bleed` | Chroma bleed: Landweber deconvolution of a horizontal Gaussian, each step kept within the captured chroma's local range and passed through a small luma-guided filter. The width is measured from the chroma's step response at sharp luma edges. |
| `dropout` | Dropout streaks: samples outside both the same field's lines above and below and the neighbouring frames (brightness-matched), in runs of one sign of six pixels or more, with their fading tail; filled from the neighbouring frames where they agree, else from the field's lines above and below. |
| `temporal` | Dot crawl and rainbows: `(prev + 2·cur + next)/4` where the frames before and after (same pattern phase) agree. Flicker: luma gain to the mean of the frames around. |
| `motion` | Block motion search (SAD): full search on half-size pictures, ±1 refinement at full size, zero vector wins near-ties. Shared by the noise reduction (and later R5). |
| `denoise` | Motion-compensated temporal noise reduction, field by field: up to two frames each way moved onto the current field, weighted by how far their local difference exceeds what the measured noise explains. |
| `frame` | `VideoFrame` (planar `Yuv8` / `Yuv16`, GPU pictures read back) ↔ `YuvPlanes`. |
| `degrade` | A deterministic VHS damage model (seeded): interlacing, soft luma, chroma bleed and delay, noise, dropouts, line jitter, head-switching noise, dot crawl, wrong capture range. |
| `synth` | An analytic moving test scene, so every restored picture can be compared with the exact original. |
| `metrics` | PSNR (and a 4:1:1-weighted Y'CbCr PSNR) and SSIM. |

## Where it is used

- `filmcraft-render::fields`: Interpret Footage ▸ VHS Repair first, in two cached stages (one-frame repairs on every
  frame, then the window repairs on those; on the frame and the neighbours the deinterlacer reads; scaled for
  proxies), then Field Options (Always Deinterlace, Flicker Removal) on decoded frames, before colour
  management, for the CPU compositor and the GPU plan alike. Field order: Interpret Footage override, then the
  file's metadata, then measured (cached per source), then lower-first for DV / upper-first otherwise.
- Engine commands: `clip.fieldOptions`, `clip.interpretFootage {fieldOrder}`, `media.fieldOrder`,
  `clip.detectFieldOrder`, `clip.vhsRepair`, `clip.analyzeVhs`.

## Quality (unit tests)

On the synthetic scene (160 × 120, 12 interlaced frames), against the field-rate ground truth, luma PSNR:

| Method | Upper first | Lower first |
|---|---|---|
| `bob` | 37.8 dB | 37.8 dB |
| line doubling | 23.9 dB | 23.9 dB |
| weave (frame as stored) | 24.1 dB | 24.1 dB |

Still fine detail (horizontal lines in a static area) comes back exactly.

VHS repairs (`vhs_tests.rs`, 320 × 240): head-switching lines found exactly (6 of 6, also under the default tape
noise and under bands of horizontal edges), bottom lines 12.3 → 16.7 dB with the last clean line repeated; chroma delay measured 2.00 / −3.00 pixels
(1.98 under bleed and noise, 2.97 on 4:2:2), Cr 30.0 → 54.7 dB; a full-range capture measured as 0 / 255, luma
28.9 → 85.3 dB. Clean and noisy legal pictures get no repair.

R3 second half and R4 (`vhs2_tests.rs`, 320 × 240, the scene with still colour patches and a band of still texture):

| Damage (alone) | Measured | Repair |
|---|---|---|
| line jitter (amplitude 1) | 0.27 px RMS (clean 0.01) | luma 26.95 → 28.03 dB |
| dropouts (4 per frame, noise) | 3.7 streaks per frame | luma 32.12 → 36.20 dB |
| chroma bleed (σ 2.5 px) | width 2.57 px | Cr 34.69 → 41.05 dB |
| dot crawl (0.06) | amplitude 0.020 (noise alone 0.002) | luma 39.68 → 42.37 dB |
| flicker (5 %) | 4.2 % | luma 36.76 → 48.56 dB |
| noise (σ 0.03, luma and chroma) | 0.027 / 0.026 | luma 30.45 → 36.12 dB, Cr 32.08 → 38.55 dB; moving area 30.45 → 36.09 dB |
| the default worn tape (+2 % flicker) | everything suggested but line jitter (0.17 px, under the 0.2 threshold) | luma 25.08 → 28.08 dB, Cr 28.43 → 34.76 dB |

Flicker alone is not taken for dropouts or dot crawl; jittered texture is not taken for dropouts. Through the
engine and render (`restore_tests.rs`): a noisy capture with dropouts, analysed and rendered, 24.7 → 27.8 dB
(linear RGB).

In the app (2026-12-06), the city VHS capture deinterlaced at 59.94p: `clip.analyzeVhs` (0.8 s) measured chroma bleed
2.43 px (true 2.5), 3.1 dropouts per frame (true 3), noise 4.2 (8-bit; true 5.1), dot crawl on, no flicker; with the
suggestion RGB PSNR 27.25 → 32.16 dB (27.40 with the first-half repairs only), 0.80 s per exported frame in a dev
build (0.11 s without).

On FilmCraft's demo scenes (720 × 480, 59.94 pictures/s woven upper first; `examples/deinterlace_eval.rs`), luma PSNR:

| Scene | `bob` | weave | line doubling |
|---|---|---|---|
| city (slow pan, thin lit windows) | 41.7 dB | 35.7 dB | 24.9 dB |
| ocean | 58.2 dB | 55.3 dB | 37.4 dB |
| dunes | 54.9 dB | 53.7 dB | 40.3 dB |
| forest (fast motion) | 78.8 dB | 33.9 dB | 62.8 dB |

In the app (2026-12-06): simulated captures from `examples/vhs_capture.rs` (YUY2 AVI) on a 59.94p sequence, compared
with the progressive pictures through the same pipeline (RGB PSNR): city interlaced 37.0 → 42.9 dB with Always
Deinterlace; city through the VHS damage model 26.3 → 27.3 dB (the rest is noise, chroma and dropouts, for later
steps). Field order detected right for all four files (city upper first: score +141 clean, +55 VHS; ocean lower first:
−65 clean, −28 VHS). With VHS Repair from `clip.analyzeVhs` (6 head-switching lines and a 1.99-pixel chroma delay found; true: 6 and 2)
the deinterlaced city VHS capture goes 27.18 → 27.40 dB, Cb 31.8 → 32.2 dB; the rest is tape noise. ffmpeg `testsrc2` interlaced in 4:4:4: 25.2 → 34.8 dB (before the weave check).

## Tools

- `cargo run -p filmcraft-restore --example vhs_capture -- <out dir> [scene] [seconds] [upper|lower] [seed]`: a demo
  scene as progressive 59.94p, interlaced and VHS-damaged YUY2 AVIs (write them outside the repository).
- `cargo run -p filmcraft-restore --example deinterlace_eval -- [scene] [frames] [pgm dir]`: bob / weave / line
  doubling PSNR on a demo scene, and field-order scores clean and through the VHS model.

## Clean-room

The algorithms follow textbook descriptions: edge-based line averaging, motion-adaptive field interpolation,
comb metrics. No code of GPL/LGPL filters (yadif, bwdif, TDeint, NNEDI3, QTGMC's plugins) was read.

## Limits

- Line jitter is only measured on lines with texture in at least three of eight segments that agree; a slow drift
  over many lines looks like a leaning picture and is left. A real time-base corrector (sync pulses) does better.
- Dot crawl is cancelled only where the picture is still; moving colour edges keep it.
- Noise reduction is temporal only (no spatial NLMeans yet) and runs on the CPU; footage with fast motion keeps more
  noise where motion search fails (by design: no ghosting).
- Flicker is matched to the mean of two frames either way: slow brightness drifts stay.

- Fine horizontal detail that *moves* falls back to the spatial guess, so it is softer than in a motion-compensated
  deinterlacer (planned: R5 in the plan).
- Field order detection needs motion; a still clip gives no answer and the fallback order is used.
- Detail that changes every field (a running counter burnt into the picture) can keep a faint trace of the
  neighbouring fields. Motion is spread two pixels sideways to limit this.
