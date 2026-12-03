//! Parameter sets and slice segment headers (7.3.2.1 VPS, 7.3.2.2 SPS, 7.3.2.3 PPS, E.2.1 VUI,
//! 7.3.6.1 slice segment header) for the one coding configuration the encoder uses:
//!
//! - Main profile, 8-bit 4:2:0, one slice per picture, no tiles / WPP;
//! - CTB 32×32, coding blocks 32 / 16 / 8, transform blocks 4..32 with no transform split
//!   (`max_transform_hierarchy_depth_*` = 0: the transform block is the coding block);
//! - no AMP, SAO, PCM, scaling lists, transform skip, TMVP or long-term pictures;
//! - one short-term RPS in the SPS: the previous picture (P pictures reference it);
//! - deblocking on (or off), `cu_qp_delta` off: one QP per picture.

use filmcraft_bitstream::BitWriter;

use crate::nal::{nal_type, nal_unit};

/// log2 of the CTB size.
pub const CTB_LOG2: u32 = 5;
/// log2 of the smallest coding block.
pub const MIN_CB_LOG2: u32 = 3;
pub const MIN_CB: usize = 1 << MIN_CB_LOG2;
/// log2 of the POC LSB field.
pub const POC_LSB_BITS: u32 = 8;

/// What the parameter sets describe.
#[derive(Clone, Debug, PartialEq)]
pub struct StreamParams {
    /// Displayed size.
    pub width: u32,
    pub height: u32,
    /// general_level_idc (level × 30).
    pub level_idc: u8,
    /// H.273 colour description.
    pub primaries: u8,
    pub transfer: u8,
    pub matrix: u8,
    pub full_range: bool,
    /// Sample aspect ratio (1:1 = square).
    pub sar: (u16, u16),
    /// Frame rate `fps_num / fps_den` (VUI timing).
    pub fps_num: u32,
    pub fps_den: u32,
    /// Deblocking filter on.
    pub deblocking: bool,
    /// MaxNumMergeCand (1..=5).
    pub max_merge: u8,
}

impl StreamParams {
    /// Coded size: the displayed size rounded up to whole minimum coding blocks.
    pub fn coded_size(&self) -> (u32, u32) {
        let r = |v: u32| v.div_ceil(MIN_CB as u32) * MIN_CB as u32;
        (r(self.width), r(self.height))
    }
}

/// profile_tier_level(1, 0) (7.3.3): Main profile (compatible with Main 10), main tier.
fn profile_tier_level(w: &mut BitWriter, level_idc: u8) {
    w.write_bits(0, 2); // general_profile_space
    w.write_bit(false); // general_tier_flag
    w.write_bits(1, 5); // general_profile_idc: Main
    // general_profile_compatibility_flag[j]: Main (1) and Main 10 (2)
    w.write_bits(0x6000_0000, 32);
    w.write_bit(true); // general_progressive_source_flag
    w.write_bit(false); // general_interlaced_source_flag
    w.write_bit(false); // general_non_packed_constraint_flag
    w.write_bit(true); // general_frame_only_constraint_flag
    w.write_bits(0, 32); // general_reserved_zero_43bits (32 + 11) + general_inbld_flag
    w.write_bits(0, 12);
    w.write_bits(level_idc as u32, 8);
}

/// video_parameter_set_rbsp (7.3.2.1).
pub fn vps(p: &StreamParams) -> Vec<u8> {
    let mut w = BitWriter::new();
    w.write_bits(0, 4); // vps_video_parameter_set_id
    w.write_bit(true); // vps_base_layer_internal_flag
    w.write_bit(true); // vps_base_layer_available_flag
    w.write_bits(0, 6); // vps_max_layers_minus1
    w.write_bits(0, 3); // vps_max_sub_layers_minus1
    w.write_bit(true); // vps_temporal_id_nesting_flag
    w.write_bits(0xFFFF, 16); // vps_reserved_0xffff_16bits
    profile_tier_level(&mut w, p.level_idc);
    w.write_bit(true); // vps_sub_layer_ordering_info_present_flag
    w.write_ue(1); // vps_max_dec_pic_buffering_minus1
    w.write_ue(0); // vps_max_num_reorder_pics
    w.write_ue(0); // vps_max_latency_increase_plus1
    w.write_bits(0, 6); // vps_max_layer_id
    w.write_ue(0); // vps_num_layer_sets_minus1
    w.write_bit(false); // vps_timing_info_present_flag
    w.write_bit(false); // vps_extension_flag
    w.rbsp_trailing();
    nal_unit(nal_type::VPS, &w.finish())
}

/// seq_parameter_set_rbsp (7.3.2.2) with VUI (E.2.1).
pub fn sps(p: &StreamParams) -> Vec<u8> {
    let (cw, ch) = p.coded_size();
    let mut w = BitWriter::new();
    w.write_bits(0, 4); // sps_video_parameter_set_id
    w.write_bits(0, 3); // sps_max_sub_layers_minus1
    w.write_bit(true); // sps_temporal_id_nesting_flag
    profile_tier_level(&mut w, p.level_idc);
    w.write_ue(0); // sps_seq_parameter_set_id
    w.write_ue(1); // chroma_format_idc: 4:2:0
    w.write_ue(cw);
    w.write_ue(ch);
    let (crop_r, crop_b) = (cw - p.width.min(cw), ch - p.height.min(ch));
    w.write_bit(crop_r > 0 || crop_b > 0); // conformance_window_flag
    if crop_r > 0 || crop_b > 0 {
        // offsets in chroma sample units (SubWidthC = SubHeightC = 2)
        w.write_ue(0);
        w.write_ue(crop_r / 2);
        w.write_ue(0);
        w.write_ue(crop_b / 2);
    }
    w.write_ue(0); // bit_depth_luma_minus8
    w.write_ue(0); // bit_depth_chroma_minus8
    w.write_ue(POC_LSB_BITS - 4); // log2_max_pic_order_cnt_lsb_minus4
    w.write_bit(true); // sps_sub_layer_ordering_info_present_flag
    w.write_ue(1); // sps_max_dec_pic_buffering_minus1
    w.write_ue(0); // sps_max_num_reorder_pics
    w.write_ue(0); // sps_max_latency_increase_plus1
    w.write_ue(MIN_CB_LOG2 - 3); // log2_min_luma_coding_block_size_minus3
    w.write_ue(CTB_LOG2 - MIN_CB_LOG2); // log2_diff_max_min_luma_coding_block_size
    w.write_ue(0); // log2_min_luma_transform_block_size_minus2 (4×4)
    w.write_ue(3); // log2_diff_max_min_luma_transform_block_size (32×32)
    w.write_ue(0); // max_transform_hierarchy_depth_inter
    w.write_ue(0); // max_transform_hierarchy_depth_intra
    w.write_bit(false); // scaling_list_enabled_flag
    w.write_bit(false); // amp_enabled_flag
    w.write_bit(false); // sample_adaptive_offset_enabled_flag
    w.write_bit(false); // pcm_enabled_flag
    w.write_ue(1); // num_short_term_ref_pic_sets
    // st_ref_pic_set(0): the previous picture (7.3.7)
    w.write_ue(1); // num_negative_pics
    w.write_ue(0); // num_positive_pics
    w.write_ue(0); // delta_poc_s0_minus1
    w.write_bit(true); // used_by_curr_pic_s0_flag
    w.write_bit(false); // long_term_ref_pics_present_flag
    w.write_bit(false); // sps_temporal_mvp_enabled_flag
    w.write_bit(false); // strong_intra_smoothing_enabled_flag
    w.write_bit(true); // vui_parameters_present_flag
    vui(&mut w, p);
    w.write_bit(false); // sps_extension_present_flag
    w.rbsp_trailing();
    nal_unit(nal_type::SPS, &w.finish())
}

/// vui_parameters (E.2.1): aspect ratio, colour description, timing.
fn vui(w: &mut BitWriter, p: &StreamParams) {
    let sar = p.sar != (1, 1) && p.sar.0 > 0 && p.sar.1 > 0;
    w.write_bit(sar); // aspect_ratio_info_present_flag
    if sar {
        w.write_bits(255, 8); // EXTENDED_SAR
        w.write_bits(p.sar.0 as u32, 16);
        w.write_bits(p.sar.1 as u32, 16);
    }
    w.write_bit(false); // overscan_info_present_flag
    w.write_bit(true); // video_signal_type_present_flag
    w.write_bits(5, 3); // video_format: unspecified
    w.write_bit(p.full_range);
    w.write_bit(true); // colour_description_present_flag
    w.write_bits(p.primaries as u32, 8);
    w.write_bits(p.transfer as u32, 8);
    w.write_bits(p.matrix as u32, 8);
    w.write_bit(false); // chroma_loc_info_present_flag
    w.write_bit(false); // neutral_chroma_indication_flag
    w.write_bit(false); // field_seq_flag
    w.write_bit(false); // frame_field_info_present_flag
    w.write_bit(false); // default_display_window_flag
    let timing = p.fps_num > 0 && p.fps_den > 0;
    w.write_bit(timing); // vui_timing_info_present_flag
    if timing {
        w.write_bits(p.fps_den, 32); // vui_num_units_in_tick
        w.write_bits(p.fps_num, 32); // vui_time_scale
        w.write_bit(false); // vui_poc_proportional_to_timing_flag
        w.write_bit(false); // vui_hrd_parameters_present_flag
    }
    w.write_bit(false); // bitstream_restriction_flag
}

/// pic_parameter_set_rbsp (7.3.2.3).
pub fn pps(p: &StreamParams) -> Vec<u8> {
    let mut w = BitWriter::new();
    w.write_ue(0); // pps_pic_parameter_set_id
    w.write_ue(0); // pps_seq_parameter_set_id
    w.write_bit(false); // dependent_slice_segments_enabled_flag
    w.write_bit(false); // output_flag_present_flag
    w.write_bits(0, 3); // num_extra_slice_header_bits
    w.write_bit(false); // sign_data_hiding_enabled_flag
    w.write_bit(false); // cabac_init_present_flag
    w.write_ue(0); // num_ref_idx_l0_default_active_minus1
    w.write_ue(0); // num_ref_idx_l1_default_active_minus1
    w.write_se(0); // init_qp_minus26
    w.write_bit(false); // constrained_intra_pred_flag
    w.write_bit(false); // transform_skip_enabled_flag
    w.write_bit(false); // cu_qp_delta_enabled_flag
    w.write_se(0); // pps_cb_qp_offset
    w.write_se(0); // pps_cr_qp_offset
    w.write_bit(false); // pps_slice_chroma_qp_offsets_present_flag
    w.write_bit(false); // weighted_pred_flag
    w.write_bit(false); // weighted_bipred_flag
    w.write_bit(false); // transquant_bypass_enabled_flag
    w.write_bit(false); // tiles_enabled_flag
    w.write_bit(false); // entropy_coding_sync_enabled_flag
    w.write_bit(false); // pps_loop_filter_across_slices_enabled_flag
    w.write_bit(true); // deblocking_filter_control_present_flag
    w.write_bit(false); // deblocking_filter_override_enabled_flag
    w.write_bit(!p.deblocking); // pps_deblocking_filter_disabled_flag
    if p.deblocking {
        w.write_se(0); // pps_beta_offset_div2
        w.write_se(0); // pps_tc_offset_div2
    }
    w.write_bit(false); // pps_scaling_list_data_present_flag
    w.write_bit(false); // lists_modification_present_flag
    w.write_ue(0); // log2_parallel_merge_level_minus2
    w.write_bit(false); // slice_segment_header_extension_present_flag
    w.write_bit(false); // pps_extension_present_flag
    w.rbsp_trailing();
    nal_unit(nal_type::PPS, &w.finish())
}

/// Picture coding type.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SliceType {
    /// IDR picture, intra only.
    Idr,
    /// P picture referencing the previous picture.
    P,
}

/// slice_segment_header (7.3.6.1) up to and including byte_alignment(), as the start of the
/// slice RBSP (CABAC data follows).
pub fn slice_header(p: &StreamParams, ty: SliceType, poc: u32, slice_qp: i32) -> BitWriter {
    let mut w = BitWriter::new();
    w.write_bit(true); // first_slice_segment_in_pic_flag
    if ty == SliceType::Idr {
        w.write_bit(false); // no_output_of_prior_pics_flag
    }
    w.write_ue(0); // slice_pic_parameter_set_id
    w.write_ue(if ty == SliceType::Idr { 2 } else { 1 }); // slice_type: I = 2, P = 1
    if ty != SliceType::Idr {
        w.write_bits(poc & ((1 << POC_LSB_BITS) - 1), POC_LSB_BITS); // slice_pic_order_cnt_lsb
        w.write_bit(true); // short_term_ref_pic_set_sps_flag (the only set: no index coded)
        w.write_bit(false); // num_ref_idx_active_override_flag
        w.write_ue(5 - p.max_merge.clamp(1, 5) as u32); // five_minus_max_num_merge_cand
    }
    w.write_se(slice_qp - 26); // slice_qp_delta (init_qp = 26)
    // byte_alignment(): alignment_bit_equal_to_one, then zeros
    w.write_bit(true);
    w.align_zero();
    w
}

/// NAL unit type of a coded picture.
pub fn picture_nal_type(ty: SliceType) -> u8 {
    match ty {
        SliceType::Idr => nal_type::IDR_W_RADL,
        SliceType::P => nal_type::TRAIL_R,
    }
}

/// The lowest level (× 30) whose luma picture size and sample rate fit (Table A.8, main tier).
pub fn level_for(width: u32, height: u32, fps: f64) -> u8 {
    let ps = width as u64 * height as u64;
    let sr = ps as f64 * fps.max(0.0);
    const LEVELS: [(u8, u64, f64); 13] = [
        (30, 36_864, 552_960.0),
        (60, 122_880, 3_686_400.0),
        (63, 245_760, 7_372_800.0),
        (90, 552_960, 16_588_800.0),
        (93, 983_040, 33_177_600.0),
        (120, 2_228_224, 66_846_720.0),
        (123, 2_228_224, 133_693_440.0),
        (150, 8_912_896, 267_386_880.0),
        (153, 8_912_896, 534_773_760.0),
        (156, 8_912_896, 1_069_547_520.0),
        (180, 35_651_584, 1_069_547_520.0),
        (183, 35_651_584, 2_139_095_040.0),
        (186, 35_651_584, 4_278_190_080.0),
    ];
    // (each level also bounds the width / height to sqrt(8 × MaxLumaPs))
    let side_ok = |max_ps: u64| {
        let lim = ((max_ps as f64) * 8.0).sqrt() as u64;
        (width as u64) <= lim && (height as u64) <= lim
    };
    LEVELS.iter().find(|(_, max_ps, max_sr)| ps <= *max_ps && sr <= *max_sr && side_ok(*max_ps)).map_or(186, |l| l.0)
}
