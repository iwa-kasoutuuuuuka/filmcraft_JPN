//! NAL unit packing (7.3.1): the two-byte NAL unit header and emulation prevention (7.4.2).
//! RBSPs are written with [`filmcraft_bitstream::BitWriter`].

/// NAL unit types used by the encoder (Table 7-1).
pub mod nal_type {
    pub const TRAIL_R: u8 = 1;
    pub const IDR_W_RADL: u8 = 19;
    pub const VPS: u8 = 32;
    pub const SPS: u8 = 33;
    pub const PPS: u8 = 34;
}

/// A NAL unit (no start code or length prefix): the header (layer 0, temporal id 0) and the RBSP
/// with emulation prevention bytes.
pub fn nal_unit(nal_type: u8, rbsp: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(rbsp.len() + rbsp.len() / 64 + 2);
    out.push((nal_type & 0x3F) << 1);
    out.push(1); // nuh_layer_id 0, nuh_temporal_id_plus1 1
    let mut zeros = 0;
    for &b in rbsp {
        if zeros >= 2 && b <= 3 {
            out.push(3);
            zeros = 0;
        }
        out.push(b);
        zeros = if b == 0 { zeros + 1 } else { 0 };
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn emulation_prevention() {
        let n = nal_unit(nal_type::SPS, &[0, 0, 0, 0, 0, 1, 0, 0, 3, 0, 0, 4]);
        assert_eq!(n, vec![0x42, 0x01, 0, 0, 3, 0, 0, 3, 0, 1, 0, 0, 3, 3, 0, 0, 4]);
    }
}
