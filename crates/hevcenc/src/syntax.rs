//! Coding tree syntax (7.3.8.4 coding_quadtree, 7.3.8.5 coding_unit, 7.3.8.6 prediction_unit,
//! 7.3.8.8 transform_tree, 7.3.8.10 transform_unit, 7.3.8.9 mvd_coding) for the decided coding
//! units, written into any [`BinSink`] (the arithmetic coder or the rate estimator).

use crate::cabac::BinSink;
use crate::inter::Mv;
use crate::intra::scan_idx;
use crate::params::{CTB_LOG2, MIN_CB_LOG2};
use crate::picture::available;
use crate::residual;
use crate::tables::{
    ABS_MVD_GT0, ABS_MVD_GT1, CBF_CHROMA, CBF_LUMA, CU_SKIP, INTRA_CHROMA, MERGE_FLAG, MERGE_IDX, MVP_FLAG, PART_MODE, PRED_MODE, PREV_INTRA_LUMA,
    RQT_ROOT_CBF, SPLIT_CU,
};

/// What a coding unit is.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum CuKind {
    /// Intra 2N×2N with its luma mode; chroma uses the luma mode (intra_chroma_pred_mode 4).
    /// `mpm`: Ok(mpm_idx) or Err(rem_intra_luma_pred_mode).
    Intra { mode: u8, mpm: Result<u8, u8> },
    /// Merge without residual.
    Skip { merge_idx: u8 },
    /// Merge with residual.
    Merge { merge_idx: u8 },
    /// AMVP: motion vector difference and predictor index.
    Amvp { mvd: Mv, mvp_idx: u8 },
}

/// A decided coding unit with its quantised levels (Y n×n, Cb / Cr (n/2)×(n/2); empty = cbf 0).
#[derive(Clone, Debug)]
pub struct Cu {
    pub x: usize,
    pub y: usize,
    pub log2: u32,
    pub kind: CuKind,
    pub levels: [Vec<i32>; 3],
}

impl Cu {
    pub fn cbf(&self, c: usize) -> bool {
        self.levels[c].iter().any(|&v| v != 0)
    }
    pub fn is_intra(&self) -> bool {
        matches!(self.kind, CuKind::Intra { .. })
    }
}

/// The coding quadtree of a CTB: a leaf CU or four (or, at the picture edge, fewer) children.
#[derive(Clone, Debug)]
pub enum Node {
    Leaf(Box<Cu>),
    /// Children in z-order with their positions; quadrants outside the picture are absent.
    Split(Vec<Node>),
}

/// Per-8×8 information the syntax contexts read from neighbours.
#[derive(Clone, Copy, Debug, Default)]
pub struct BlockInfo {
    /// CtDepth (0 = CTB-sized CU).
    pub depth: u8,
    pub skip: bool,
    pub intra: bool,
    /// IntraPredModeY (intra blocks).
    pub mode: u8,
}

/// Neighbour information of the picture (8×8 granularity).
#[derive(Clone, Debug)]
pub struct InfoMap {
    pub w8: usize,
    pub h8: usize,
    pub b: Vec<BlockInfo>,
    pub pic_w: usize,
    pub pic_h: usize,
}

impl InfoMap {
    pub fn new(pic_w: usize, pic_h: usize) -> Self {
        let (w8, h8) = (pic_w.div_ceil(8), pic_h.div_ceil(8));
        InfoMap { w8, h8, b: vec![BlockInfo::default(); w8 * h8], pic_w, pic_h }
    }

    pub fn set(&mut self, x: usize, y: usize, n: usize, v: BlockInfo) {
        for by in y / 8..(y + n).div_ceil(8).min(self.h8) {
            for bx in x / 8..(x + n).div_ceil(8).min(self.w8) {
                if let Some(o) = self.b.get_mut(by * self.w8 + bx) {
                    *o = v;
                }
            }
        }
    }

    /// The block at luma (xn, yn) if available to the block at (x, y).
    pub fn neighbour(&self, x: usize, y: usize, xn: isize, yn: isize) -> Option<BlockInfo> {
        if !available(x, y, xn, yn, self.pic_w, self.pic_h) {
            return None;
        }
        self.b.get((yn as usize / 8) * self.w8 + xn as usize / 8).copied()
    }

    /// candIntraPredModeA / B (8.4.2) for the PU at (x, y).
    pub fn intra_candidates(&self, x: usize, y: usize) -> (u8, u8) {
        let cand = |n: Option<BlockInfo>| n.filter(|b| b.intra).map_or(crate::intra::DC, |b| b.mode);
        let a = cand(self.neighbour(x, y, x as isize - 1, y as isize));
        // B in the CTB row above counts as DC
        let b = if (y >> CTB_LOG2) << CTB_LOG2 == y { crate::intra::DC } else { cand(self.neighbour(x, y, x as isize, y as isize - 1)) };
        (a, b)
    }
}

/// split_cu_flag (with its context, 9.3.4.2.2) when it is coded.
pub fn split_flag<S: BinSink>(s: &mut S, map: &InfoMap, x: usize, y: usize, log2: u32, split: bool) {
    let n = 1usize << log2;
    if x + n > map.pic_w || y + n > map.pic_h || log2 <= MIN_CB_LOG2 {
        return; // inferred
    }
    let depth = (CTB_LOG2 - log2) as u8;
    let l = map.neighbour(x, y, x as isize - 1, y as isize).is_some_and(|b| b.depth > depth);
    let a = map.neighbour(x, y, x as isize, y as isize - 1).is_some_and(|b| b.depth > depth);
    s.decision(SPLIT_CU + l as usize + a as usize, split as u32);
}

/// merge_idx (TR, first bin context coded, the rest bypass).
fn merge_idx<S: BinSink>(s: &mut S, idx: u8, max_merge: usize) {
    if max_merge <= 1 {
        return;
    }
    let max = (max_merge - 1) as u8;
    for b in 0..max {
        let bin = (idx > b) as u32;
        if b == 0 {
            s.decision(MERGE_IDX, bin);
        } else {
            s.bypass(bin);
        }
        if bin == 0 {
            break;
        }
    }
}

/// mvd_coding (7.3.8.9) with EG1 for abs_mvd_minus2.
fn mvd<S: BinSink>(s: &mut S, d: Mv) {
    let (ax, ay) = (d.0.unsigned_abs(), d.1.unsigned_abs());
    s.decision(ABS_MVD_GT0, (ax > 0) as u32);
    s.decision(ABS_MVD_GT0, (ay > 0) as u32);
    if ax > 0 {
        s.decision(ABS_MVD_GT1, (ax > 1) as u32);
    }
    if ay > 0 {
        s.decision(ABS_MVD_GT1, (ay > 1) as u32);
    }
    for (a, neg) in [(ax, d.0 < 0), (ay, d.1 < 0)] {
        if a > 0 {
            if a > 1 {
                eg1(s, a - 2);
            }
            s.bypass(neg as u32);
        }
    }
}

fn eg1<S: BinSink>(s: &mut S, v: u32) {
    let (mut abs, mut k) = (v, 1u32);
    loop {
        if k < 31 && abs >= (1 << k) {
            s.bypass(1);
            abs -= 1 << k;
            k += 1;
        } else {
            s.bypass(0);
            s.bypass_bits(abs, k);
            return;
        }
    }
}

/// coding_unit (7.3.8.5) of a decided CU. `p_slice`: the slice is P.
pub fn coding_unit<S: BinSink>(s: &mut S, map: &InfoMap, cu: &Cu, p_slice: bool, max_merge: usize) {
    let (x, y, log2) = (cu.x, cu.y, cu.log2);
    if p_slice {
        let l = map.neighbour(x, y, x as isize - 1, y as isize).is_some_and(|b| b.skip);
        let a = map.neighbour(x, y, x as isize, y as isize - 1).is_some_and(|b| b.skip);
        s.decision(CU_SKIP + l as usize + a as usize, matches!(cu.kind, CuKind::Skip { .. }) as u32);
    }
    match &cu.kind {
        CuKind::Skip { merge_idx: i } => {
            merge_idx(s, *i, max_merge);
            return;
        }
        CuKind::Intra { mpm, .. } => {
            if p_slice {
                s.decision(PRED_MODE, 1);
            }
            if log2 == MIN_CB_LOG2 {
                s.decision(PART_MODE, 1); // PART_2Nx2N
            }
            s.decision(PREV_INTRA_LUMA, mpm.is_ok() as u32);
            match *mpm {
                Ok(i) => {
                    s.bypass((i > 0) as u32);
                    if i > 0 {
                        s.bypass((i > 1) as u32);
                    }
                }
                Err(rem) => s.bypass_bits(rem as u32, 5),
            }
            s.decision(INTRA_CHROMA, 0); // intra_chroma_pred_mode 4: the luma mode
        }
        CuKind::Merge { merge_idx: i } => {
            s.decision(PRED_MODE, 0);
            s.decision(PART_MODE, 1); // PART_2Nx2N
            s.decision(MERGE_FLAG, 1);
            merge_idx(s, *i, max_merge);
        }
        CuKind::Amvp { mvd: d, mvp_idx } => {
            s.decision(PRED_MODE, 0);
            s.decision(PART_MODE, 1);
            s.decision(MERGE_FLAG, 0);
            mvd(s, *d);
            s.decision(MVP_FLAG, *mvp_idx as u32);
        }
    }
    let (cbf_y, cbf_cb, cbf_cr) = (cu.cbf(0), cu.cbf(1), cu.cbf(2));
    let intra = cu.is_intra();
    if !intra {
        // rqt_root_cbf (2N×2N merge always has residual here: a merge without one is a skip)
        if !matches!(cu.kind, CuKind::Merge { .. }) {
            s.decision(RQT_ROOT_CBF, (cbf_y || cbf_cb || cbf_cr) as u32);
            if !(cbf_y || cbf_cb || cbf_cr) {
                return;
            }
        }
    }
    // transform_tree at depth 0, no split
    s.decision(CBF_CHROMA, cbf_cb as u32);
    s.decision(CBF_CHROMA, cbf_cr as u32);
    if intra || cbf_cb || cbf_cr {
        s.decision(CBF_LUMA + 1, cbf_y as u32);
    }
    let mode = match cu.kind {
        CuKind::Intra { mode, .. } => Some(mode),
        _ => None,
    };
    let n = 1usize << log2;
    if cbf_y {
        let sc = mode.map_or(0, |m| scan_idx(m, log2, 0));
        residual::write(s, &cu.levels[0], n, 0, sc);
    }
    for c in 1..3 {
        if cu.cbf(c) {
            let sc = mode.map_or(0, |m| scan_idx(m, log2 - 1, c));
            residual::write(s, &cu.levels[c], n / 2, c, sc);
        }
    }
}

/// Write a coding quadtree. `map` must hold the final information of every CU of the CTB.
pub fn coding_quadtree<S: BinSink>(s: &mut S, map: &InfoMap, node: &Node, x: usize, y: usize, log2: u32, p_slice: bool, max_merge: usize) {
    match node {
        Node::Leaf(cu) => {
            split_flag(s, map, x, y, log2, false);
            coding_unit(s, map, cu, p_slice, max_merge);
        }
        Node::Split(children) => {
            split_flag(s, map, x, y, log2, true);
            let h = 1usize << (log2 - 1);
            let mut it = children.iter();
            for (dx, dy) in [(0, 0), (h, 0), (0, h), (h, h)] {
                let (cx, cy) = (x + dx, y + dy);
                if cx < map.pic_w
                    && cy < map.pic_h
                    && let Some(c) = it.next()
                {
                    coding_quadtree(s, map, c, cx, cy, log2 - 1, p_slice, max_merge);
                }
            }
        }
    }
}
