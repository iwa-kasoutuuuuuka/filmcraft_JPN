# filmcraft-restore

Restoration of analogue-video captures (VHS, Video8, Betamax, …) on Y'CbCr planes. Layer L1:
depends only on `filmcraft-frame` (and rayon). Plan and background: [docs/knowhow/vhs-restoration.md](../../docs/knowhow/vhs-restoration.md).

| Module | What it does |
|---|---|
| `deinterlace` | `bob`: one field rebuilt to a full picture. Edge-based line averaging gives the spatial guess; the opposite field from half a frame before and after gives the temporal guess; local motion limits how far the result may leave the temporal guess. `flicker_filter`: Field Options ▸ Flicker Removal (vertical [1 2 1]/4). |
| `field_order` | Which field comes first, measured from the pictures by comparing the comb of the two possible cross-frame weaves. Progressive and still material give no answer. |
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
| `bob` | 37.5 dB | 37.5 dB |
| line doubling | 23.9 dB | 23.9 dB |
| weave (frame as stored) | 24.1 dB | 24.1 dB |

Still fine detail (horizontal lines in a static area) comes back exactly.

## Clean-room

The algorithms follow textbook descriptions: edge-based line averaging, motion-adaptive field interpolation,
comb metrics. No code of GPL/LGPL filters (yadif, bwdif, TDeint, NNEDI3, QTGMC's plugins) was read.

## Limits

- Fine horizontal detail that *moves* falls back to the spatial guess, so it is softer than in a motion-compensated
  deinterlacer (planned: R5 in the plan).
- Field order detection needs motion; a still clip gives no answer and the fallback order is used.
