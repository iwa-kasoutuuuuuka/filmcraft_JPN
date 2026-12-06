# filmcraft-restore

Restoration of analogue-video captures (VHS, Video8, Betamax, …) on Y'CbCr planes. Layer L1:
depends only on `filmcraft-frame` (and rayon). Plan and background: [docs/knowhow/vhs-restoration.md](../../docs/knowhow/vhs-restoration.md).

| Module | What it does |
|---|---|
| `deinterlace` | `bob`: one field rebuilt to a full picture. Edge-based line averaging gives the spatial guess; the opposite field from half a frame before and after gives the temporal guess; local motion (spread two pixels sideways) limits how far the result may leave the temporal guess, and where the temporal guess lies between the kept lines it is woven in even under motion. `flicker_filter`: Field Options ▸ Flicker Removal (vertical [1 2 1]/4). |
| `field_order` | Which field comes first, measured from the pictures: per pixel, the comb of the two possible cross-frame weaves is compared (after a sideways blur, capped), and the sum is judged as a z-score, so tape noise cancels out. Progressive and still material give no answer. |
| `vhs` | VHS-specific repairs: hide the head-switching lines at the bottom (black, or the last clean line of the field repeated), move delayed chroma back, map a wrong capture range to 16–235. `analyze` measures all three from frames: lines that differ from the line two above far more than the lines above the bottom do; the offset that lines chroma edges up with luma edges (normalised cross-correlation of gradient magnitudes, sub-pixel); robust darkest and brightest luma after a light blur, acted on only when clearly outside 16–235. |
| `frame` | `VideoFrame` (planar `Yuv8` / `Yuv16`, GPU pictures read back) ↔ `YuvPlanes`. |
| `degrade` | A deterministic VHS damage model (seeded): interlacing, soft luma, chroma bleed and delay, noise, dropouts, line jitter, head-switching noise, dot crawl, wrong capture range. |
| `synth` | An analytic moving test scene, so every restored picture can be compared with the exact original. |
| `metrics` | PSNR (and a 4:1:1-weighted Y'CbCr PSNR) and SSIM. |

## Where it is used

- `filmcraft-render::fields`: Interpret Footage ▸ VHS Repair first (on the frame and the neighbours the deinterlacer
  reads; scaled for proxies), then Field Options (Always Deinterlace, Flicker Removal) on decoded frames, before colour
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

- Fine horizontal detail that *moves* falls back to the spatial guess, so it is softer than in a motion-compensated
  deinterlacer (planned: R5 in the plan).
- Field order detection needs motion; a still clip gives no answer and the fallback order is used.
- Detail that changes every field (a running counter burnt into the picture) can keep a faint trace of the
  neighbouring fields. Motion is spread two pixels sideways to limit this.
