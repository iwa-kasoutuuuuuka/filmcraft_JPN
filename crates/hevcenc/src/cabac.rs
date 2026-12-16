//! CABAC arithmetic encoder (9.3.4.3 as an encoder: the inverse of the decoding engine, with the
//! encoding process of the H.264 family), context initialisation (9.3.2.2) and a bit-cost
//! estimator that tracks the same context states, so one syntax writer drives both.

use crate::spec_tables::{CABAC_INIT, NUM_CTX};

/// Table 9-52 rangeTabLPS[pStateIdx][qCodIRangeIdx].
#[rustfmt::skip]
static RANGE_TAB_LPS: [[u8; 4]; 64] = [
    [128, 176, 208, 240], [128, 167, 197, 227], [128, 158, 187, 216], [123, 150, 178, 205],
    [116, 142, 169, 195], [111, 135, 160, 185], [105, 128, 152, 175], [100, 122, 144, 166],
    [95, 116, 137, 158], [90, 110, 130, 150], [85, 104, 123, 142], [81, 99, 117, 135],
    [77, 94, 111, 128], [73, 89, 105, 122], [69, 85, 100, 116], [66, 80, 95, 110],
    [62, 76, 90, 104], [59, 72, 86, 99], [56, 69, 81, 94], [53, 65, 77, 89],
    [51, 62, 73, 85], [48, 59, 69, 80], [46, 56, 66, 76], [43, 53, 63, 72],
    [41, 50, 59, 69], [39, 48, 56, 65], [37, 45, 54, 62], [35, 43, 51, 59],
    [33, 41, 48, 56], [32, 39, 46, 53], [30, 37, 43, 50], [29, 35, 41, 48],
    [27, 33, 39, 45], [26, 31, 37, 43], [24, 30, 35, 41], [23, 28, 33, 39],
    [22, 27, 32, 37], [21, 26, 30, 35], [20, 24, 29, 33], [19, 23, 27, 31],
    [18, 22, 26, 30], [17, 21, 25, 28], [16, 20, 23, 27], [15, 19, 22, 25],
    [14, 18, 21, 24], [14, 17, 20, 23], [13, 16, 19, 22], [12, 15, 18, 21],
    [12, 14, 17, 20], [11, 14, 16, 19], [11, 13, 15, 18], [10, 12, 15, 17],
    [10, 12, 14, 16], [9, 11, 13, 15], [9, 11, 12, 14], [8, 10, 12, 14],
    [8, 9, 11, 13], [7, 9, 11, 12], [7, 9, 10, 12], [7, 8, 10, 11],
    [6, 8, 9, 11], [6, 7, 9, 10], [6, 7, 8, 9], [2, 2, 2, 2],
];

/// Table 9-53 transIdxLps (transIdxMps is `min(p + 1, 62)`).
#[rustfmt::skip]
static TRANS_IDX_LPS: [u8; 64] = [
    0, 0, 1, 2, 2, 4, 4, 5, 6, 7, 8, 9, 9, 11, 11, 12,
    13, 13, 15, 15, 16, 16, 18, 18, 19, 19, 21, 21, 22, 22, 23, 24,
    24, 25, 26, 26, 27, 27, 28, 29, 29, 30, 30, 30, 31, 32, 32, 33,
    33, 33, 34, 34, 35, 35, 35, 36, 36, 36, 37, 37, 37, 38, 38, 63,
];

/// A sink for bins: the arithmetic coder, or the cost estimator.
pub trait BinSink {
    fn decision(&mut self, ctx: usize, bin: u32);
    fn bypass(&mut self, bin: u32);
    /// `n` bypass bins, most significant first.
    fn bypass_bits(&mut self, v: u32, n: u32) {
        for i in (0..n).rev() {
            self.bypass((v >> i) & 1);
        }
    }
    fn terminate(&mut self, bin: u32);
}

/// Context states, each `pStateIdx << 1 | valMps`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Contexts(pub [u8; NUM_CTX]);

impl Contexts {
    /// 9.3.2.2 for `init_type` 0 (I slices) or 1 (P slices, no cabac_init_flag) at `slice_qp`.
    pub fn new(init_type: usize, slice_qp: i32) -> Self {
        let qp = slice_qp.clamp(0, 51);
        let table = CABAC_INIT.get(init_type).unwrap_or(&CABAC_INIT[0]);
        let mut s = [0u8; NUM_CTX];
        for (o, &init) in s.iter_mut().zip(table.iter()) {
            let (slope, offset) = ((init >> 4) as i32, (init & 15) as i32);
            let (m, n) = (slope * 5 - 45, (offset << 3) - 16);
            let pre = (((m * qp) >> 4) + n).clamp(1, 126);
            *o = if pre <= 63 { ((63 - pre) as u8) << 1 } else { (((pre - 64) as u8) << 1) | 1 };
        }
        Contexts(s)
    }

    #[inline]
    fn update(&mut self, ctx: usize, lps: bool) {
        let Some(s) = self.0.get_mut(ctx) else { return };
        let (p, mps) = ((*s >> 1) as usize, *s & 1);
        *s = if lps {
            let new_mps = if p == 0 { 1 - mps } else { mps };
            (TRANS_IDX_LPS[p] << 1) | new_mps
        } else {
            (((p + 1).min(62) as u8) << 1) | mps
        };
    }

    #[inline]
    fn get(&self, ctx: usize) -> (usize, u32) {
        let s = self.0.get(ctx).copied().unwrap_or(0);
        ((s >> 1) as usize, (s & 1) as u32)
    }
}

/// The arithmetic encoder, appending to a byte buffer (the slice header comes first).
#[derive(Clone)]
pub struct CabacEncoder {
    pub ctx: Contexts,
    low: u32,
    range: u32,
    outstanding: u32,
    first_bit: bool,
    buf: Vec<u8>,
    acc: u8,
    nbits: u32,
}

impl CabacEncoder {
    /// Start after `header` (byte aligned).
    pub fn new(ctx: Contexts, header: Vec<u8>) -> Self {
        CabacEncoder { ctx, low: 0, range: 510, outstanding: 0, first_bit: true, buf: header, acc: 0, nbits: 0 }
    }

    #[inline]
    fn write_bit(&mut self, b: u32) {
        self.acc = (self.acc << 1) | (b & 1) as u8;
        self.nbits += 1;
        if self.nbits == 8 {
            self.buf.push(self.acc);
            self.acc = 0;
            self.nbits = 0;
        }
    }

    #[inline]
    fn put_bit(&mut self, b: u32) {
        if self.first_bit {
            self.first_bit = false;
        } else {
            self.write_bit(b);
        }
        while self.outstanding > 0 {
            self.write_bit(1 - b);
            self.outstanding -= 1;
        }
    }

    #[inline]
    fn renorm(&mut self) {
        while self.range < 256 {
            if self.low < 256 {
                self.put_bit(0);
            } else if self.low >= 512 {
                self.low -= 512;
                self.put_bit(1);
            } else {
                self.low -= 256;
                self.outstanding += 1;
            }
            self.range <<= 1;
            self.low <<= 1;
        }
    }

    /// end_of_slice_segment_flag = 1, the flush, and rbsp_slice_segment_trailing_bits: the slice
    /// RBSP.
    pub fn finish(mut self) -> Vec<u8> {
        self.terminate(1);
        // the flush wrote the rbsp_stop_one_bit last; zero bits to the byte boundary
        while self.nbits != 0 {
            self.write_bit(0);
        }
        self.buf
    }
}

impl BinSink for CabacEncoder {
    #[inline]
    fn decision(&mut self, ctx: usize, bin: u32) {
        let (p, mps) = self.ctx.get(ctx);
        let lps = RANGE_TAB_LPS[p][((self.range >> 6) & 3) as usize] as u32;
        self.range -= lps;
        if bin != mps {
            self.low += self.range;
            self.range = lps;
            self.ctx.update(ctx, true);
        } else {
            self.ctx.update(ctx, false);
        }
        self.renorm();
    }

    #[inline]
    fn bypass(&mut self, bin: u32) {
        self.low <<= 1;
        if bin != 0 {
            self.low += self.range;
        }
        if self.low >= 1024 {
            self.put_bit(1);
            self.low -= 1024;
        } else if self.low < 512 {
            self.put_bit(0);
        } else {
            self.low -= 512;
            self.outstanding += 1;
        }
    }

    fn terminate(&mut self, bin: u32) {
        self.range -= 2;
        if bin != 0 {
            self.low += self.range;
            // EncodeFlush (9.3.4.3.5 inverse): two more bits, the last one the stop bit
            self.range = 2;
            self.renorm();
            self.put_bit((self.low >> 9) & 1);
            let v = ((self.low >> 7) & 3) | 1;
            self.write_bit((v >> 1) & 1);
            self.write_bit(v & 1);
        } else {
            self.renorm();
        }
    }
}

/// Cost of a bin in 1/256 bit: `[pStateIdx][is_mps]`.
static COST: std::sync::OnceLock<[[u32; 2]; 64]> = std::sync::OnceLock::new();

fn cost_table() -> &'static [[u32; 2]; 64] {
    COST.get_or_init(|| {
        let mut c = [[0u32; 2]; 64];
        for (s, o) in c.iter_mut().enumerate() {
            // pLPS of the state (the probability model of 9.3.4.3: p_s = 0.5 · α^s, α = (0.01875/0.5)^(1/63))
            let alpha = (0.01875f64 / 0.5).powf(1.0 / 63.0);
            let p_lps = (0.5 * alpha.powi(s as i32)).clamp(1e-4, 0.5);
            o[0] = (-(p_lps.log2()) * 256.0).round() as u32;
            o[1] = (-((1.0 - p_lps).log2()) * 256.0).round() as u32;
        }
        c
    })
}

/// Rate estimator: tracks the context states and adds up the cost (1/256 bit).
#[derive(Clone)]
pub struct Estimator {
    pub ctx: Contexts,
    pub cost: u64,
    table: &'static [[u32; 2]; 64],
}

impl Estimator {
    pub fn new(ctx: Contexts) -> Self {
        Estimator { ctx, cost: 0, table: cost_table() }
    }
    /// Cost so far in bits.
    pub fn bits(&self) -> f64 {
        self.cost as f64 / 256.0
    }
}

impl BinSink for Estimator {
    #[inline]
    fn decision(&mut self, ctx: usize, bin: u32) {
        let (p, mps) = self.ctx.get(ctx);
        let lps = bin != mps;
        self.cost += self.table[p][usize::from(!lps)] as u64;
        self.ctx.update(ctx, lps);
    }
    #[inline]
    fn bypass(&mut self, _bin: u32) {
        self.cost += 256;
    }
    #[inline]
    fn bypass_bits(&mut self, _v: u32, n: u32) {
        self.cost += 256 * n as u64;
    }
    fn terminate(&mut self, bin: u32) {
        self.cost += if bin != 0 { 7 * 256 } else { 2 };
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A CABAC decoder (9.3.4.3) used only to round-trip the encoder.
    struct Dec<'a> {
        data: &'a [u8],
        pos: usize,
        range: u32,
        offset: u32,
        ctx: Contexts,
    }
    impl<'a> Dec<'a> {
        fn bit(&mut self) -> u32 {
            let b = self.data.get(self.pos / 8).map_or(0, |v| (v >> (7 - self.pos % 8)) & 1);
            self.pos += 1;
            b as u32
        }
        fn new(data: &'a [u8], ctx: Contexts) -> Self {
            let mut d = Dec { data, pos: 0, range: 510, offset: 0, ctx };
            for _ in 0..9 {
                d.offset = (d.offset << 1) | d.bit();
            }
            d
        }
        fn decision(&mut self, c: usize) -> u32 {
            let (p, mps) = self.ctx.get(c);
            let lps = RANGE_TAB_LPS[p][((self.range >> 6) & 3) as usize] as u32;
            self.range -= lps;
            let bin = if self.offset >= self.range {
                self.offset -= self.range;
                self.range = lps;
                self.ctx.update(c, true);
                1 - mps
            } else {
                self.ctx.update(c, false);
                mps
            };
            while self.range < 256 {
                self.range <<= 1;
                self.offset = (self.offset << 1) | self.bit();
            }
            bin
        }
        fn bypass(&mut self) -> u32 {
            self.offset = (self.offset << 1) | self.bit();
            if self.offset >= self.range {
                self.offset -= self.range;
                1
            } else {
                0
            }
        }
        fn terminate(&mut self) -> u32 {
            self.range -= 2;
            if self.offset >= self.range {
                1
            } else {
                while self.range < 256 {
                    self.range <<= 1;
                    self.offset = (self.offset << 1) | self.bit();
                }
                0
            }
        }
    }

    #[test]
    fn roundtrip_random_bins() {
        let ctx = Contexts::new(1, 30);
        let mut enc = CabacEncoder::new(ctx.clone(), Vec::new());
        let mut seed = 12345u32;
        let mut rnd = || {
            seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            seed >> 8
        };
        let mut ops = Vec::new();
        for _ in 0..20_000 {
            let kind = rnd() % 10;
            let c = (rnd() as usize) % NUM_CTX;
            let bin = if rnd() % 100 < 85 { (c % 2) as u32 } else { 1 - (c % 2) as u32 };
            if kind < 7 {
                enc.decision(c, bin);
                ops.push((0, c, bin));
            } else if kind < 9 {
                enc.bypass(bin);
                ops.push((1, 0, bin));
            } else {
                enc.terminate(0);
                ops.push((2, 0, 0));
            }
        }
        let data = enc.finish();
        let mut dec = Dec::new(&data, ctx);
        for (i, &(k, c, bin)) in ops.iter().enumerate() {
            let got = match k {
                0 => dec.decision(c),
                1 => dec.bypass(),
                _ => dec.terminate(),
            };
            assert_eq!(got, bin, "op {i}");
        }
        assert_eq!(dec.terminate(), 1);
        // rbsp_stop_one_bit right after the terminating bin's flush
        assert_eq!(data.last().map(|b| b.trailing_zeros() < 8), Some(true));
    }

    #[test]
    fn init_matches_the_formula() {
        // initValue 154 (slope 9, offset 10): m = 0, n = 64 → preCtxState 64 → pState 0, MPS 1
        let c = Contexts::new(0, 26);
        assert_eq!(c.0[crate::spec_tables::CU_TRANSQUANT_BYPASS], 1);
        // initValue 200 (sao_type_idx): preCtxState 72 → pState 8, MPS 1; the estimator charges
        // less for the likely bin
        assert_eq!(c.0[crate::spec_tables::SAO_TYPE], (8 << 1) | 1);
        let cost = |bin| {
            let mut e = Estimator::new(Contexts::new(0, 26));
            e.decision(crate::spec_tables::SAO_TYPE, bin);
            e.cost
        };
        assert!(cost(1) < cost(0));
    }
}
