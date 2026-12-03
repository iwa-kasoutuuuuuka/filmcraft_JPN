# filmcraft-hevcenc

Clean-room, pure-Rust (no `unsafe`) H.265 / HEVC **encoder**, written from the public ITU-T
Rec. H.265 (ISO/IEC 23008-2) specification, edition 08/2021. L0 crate: it depends only on
`filmcraft-bitstream`, `thiserror` and optionally `rayon`.

Work in progress. This step holds the bitstream layer: NAL unit packing with emulation
prevention, VPS / SPS / PPS (with VUI) and slice segment headers for the encoder's one coding
configuration, the CABAC arithmetic encoder with a context-tracking bit-cost estimator, and the
forward DCT / quantisation with the normative scaling and inverse DCT. `src/spec_tables.rs` is a
copy of FilmCraft's own decoder table file (extracted from the specification text). No code was
taken from or written while reading x265, FFmpeg, HM or any other encoder.
