# filmcraft-restore

Restoration of analogue-video captures (VHS, Video8, Betamax, …) on Y'CbCr planes. Layer L1:
depends only on `filmcraft-frame` (and rayon). Plan and background: [docs/knowhow/vhs-restoration.md](../../docs/knowhow/vhs-restoration.md).

| Module | What it does |
|---|---|
| `deinterlace` | `bob`: one field rebuilt to a full picture. Edge-based line averaging gives the spatial guess; the opposite field from half a frame before and after gives the temporal guess; local motion (spread two pixels sideways) limits how far the result may leave the temporal guess, and where the temporal guess lies between the kept lines it is woven in even under motion. `flicker_filter`: Field Options ▸ Flicker Removal (vertical [1 2 1]/4). |
| `field_order` | Which field comes first, measured from the pictures: per pixel, the comb of the two possible cross-frame weaves is compared (after a sideways blur, capped), and the sum is judged as a z-score, so tape noise cancels out. Progressive and still material give no answer. |
| `frame` | `VideoFrame` (planar `Yuv8` / `Yuv16`, GPU pictures read back) ↔ `YuvPlanes`. |
| `degrade` | A deterministic VHS damage model (seeded): interlacing, soft luma, chroma bleed and delay, noise, dropouts, line jitter, head-switching noise, dot crawl. |
| `synth` | An analytic moving test scene, so every restored picture can be compared with the exact original. |
| `metrics` | PSNR (and a 4:1:1-weighted Y'CbCr PSNR) and SSIM. |

## Where it is used

- `filmcraft-render::fields`: Field Options (Always Deinterlace, Flicker Removal) on decoded frames, before colour
  management, for the CPU compositor and the GPU plan alike. Field order: Interpret Footage override, then the
  file's metadata, then measured (cached per source), then lower-first for DV / upper-first otherwise.
- Engine commands: `clip.fieldOptions`, `clip.interpretFootage {fieldOrder}`, `media.fieldOrder`,
  `clip.detectFieldOrder`.

## Quality (unit tests)

On the synthetic scene (160 × 120, 12 interlaced frames), against the field-rate ground truth, luma PSNR:

| Method | Upper first | Lower first |
|---|---|---|
| `bob` | 37.8 dB | 37.8 dB |
| line doubling | 23.9 dB | 23.9 dB |
| weave (frame as stored) | 24.1 dB | 24.1 dB |

Still fine detail (horizontal lines in a static area) comes back exactly.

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
−65 clean, −28 VHS). ffmpeg `testsrc2` interlaced in 4:4:4: 25.2 → 34.8 dB (before the weave check).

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
