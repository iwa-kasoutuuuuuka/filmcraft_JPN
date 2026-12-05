//! Picture encoding: per CTB a rate-distortion search over the coding quadtree (32 / 16 / 8) and
//! the CU modes (intra 2N×2N with a SATD pre-selection of the 35 luma modes; in P pictures skip,
//! merge and AMVP with motion search), cost = SSE + λ · bits (bits from the CABAC estimator), the
//! reconstruction kept as the decoder will compute it, then the CTB written with the arithmetic
//! coder.

use crate::cabac::{BinSink, CabacEncoder, Contexts, Estimator};
use crate::deblock::{EdgeInfo, deblock};
use crate::inter::{Motion, MotionField, Mv, predict_chroma, predict_luma, satd, search};
use crate::intra::{self, DC, PLANAR, mode_coding, mpm};
use crate::params::{CTB_LOG2, MIN_CB_LOG2, SliceType, StreamParams, slice_header};
use crate::picture::{Picture, Plane};
use crate::syntax::{BlockInfo, Cu, CuKind, InfoMap, Node, coding_quadtree, coding_unit, split_flag};
use crate::tables::qpc_420;
use crate::transform;

/// Motion search range in whole luma samples.
const SEARCH_RANGE: i32 = 64;

/// The state of one picture being encoded.
pub struct PictureEncoder<'a> {
    src: &'a Picture,
    refp: Option<&'a Picture>,
    pub rec: Picture,
    pub map: InfoMap,
    pub mf: MotionField,
    qp: i32,
    qpc: i32,
    lambda: f64,
    sqrt_lambda: f64,
    w: usize,
    h: usize,
    max_merge: usize,
    deblocking: bool,
    /// Per 8×8 block: what the deblocking filter needs.
    edges: Vec<EdgeInfo>,
    next_cu: u32,
}

/// A saved region of the reconstruction and the neighbour maps.
struct Snapshot {
    x: usize,
    y: usize,
    n: usize,
    planes: [Vec<u8>; 3],
    info: Vec<BlockInfo>,
    motion: Vec<Motion>,
    edges: Vec<EdgeInfo>,
}

fn sse(a: &[u8], b: &[u8]) -> u64 {
    a.iter().zip(b).map(|(x, y)| (*x as i32 - *y as i32).pow(2) as u64).sum()
}

/// Result of coding a residual block: levels (empty when all zero), reconstruction, distortion.
struct Coded {
    levels: Vec<i32>,
    rec: Vec<u8>,
    sse: u64,
}

impl<'a> PictureEncoder<'a> {
    pub fn new(p: &StreamParams, src: &'a Picture, refp: Option<&'a Picture>, qp: i32) -> Self {
        let (w, h) = (src.planes[0].w, src.planes[0].h);
        let qp = qp.clamp(0, 51);
        let lambda = 0.57 * 2f64.powf((qp as f64 - 12.0) / 3.0) * if refp.is_some() { 1.1 } else { 1.0 };
        PictureEncoder {
            src,
            refp,
            rec: Picture::new(w, h),
            map: InfoMap::new(w, h),
            mf: MotionField::new(w, h),
            qp,
            qpc: qpc_420(qp),
            lambda,
            sqrt_lambda: lambda.sqrt(),
            w,
            h,
            max_merge: p.max_merge.clamp(1, 5) as usize,
            deblocking: p.deblocking,
            edges: vec![EdgeInfo::default(); (w / 8) * (h / 8)],
            next_cu: 0,
        }
    }

    fn snapshot(&self, x: usize, y: usize, n: usize) -> Snapshot {
        let mut planes: [Vec<u8>; 3] = Default::default();
        for (c, out) in planes.iter_mut().enumerate() {
            let (px, py, pn) = if c == 0 { (x, y, n) } else { (x / 2, y / 2, n / 2) };
            *out = vec![0; pn * pn];
            self.rec.planes[c].block(px, py, pn, out);
        }
        let mut info = Vec::new();
        let mut motion = Vec::new();
        let mut edges = Vec::new();
        for by in y / 8..((y + n) / 8).min(self.map.h8) {
            for bx in x / 8..((x + n) / 8).min(self.map.w8) {
                info.push(self.map.b[by * self.map.w8 + bx]);
                motion.push(self.mf.m[by * self.mf.w8 + bx]);
                edges.push(self.edges.get(by * self.map.w8 + bx).copied().unwrap_or_default());
            }
        }
        Snapshot { x, y, n, planes, info, motion, edges }
    }

    fn restore(&mut self, s: &Snapshot) {
        for c in 0..3 {
            let (px, py, pn) = if c == 0 { (s.x, s.y, s.n) } else { (s.x / 2, s.y / 2, s.n / 2) };
            self.rec.planes[c].put_block(px, py, pn, &s.planes[c]);
        }
        let mut k = 0;
        for by in s.y / 8..((s.y + s.n) / 8).min(self.map.h8) {
            for bx in s.x / 8..((s.x + s.n) / 8).min(self.map.w8) {
                if let (Some(i), Some(m), Some(e)) = (s.info.get(k), s.motion.get(k), s.edges.get(k)) {
                    self.map.b[by * self.map.w8 + bx] = *i;
                    self.mf.m[by * self.mf.w8 + bx] = *m;
                    if let Some(o) = self.edges.get_mut(by * self.map.w8 + bx) {
                        *o = *e;
                    }
                }
                k += 1;
            }
        }
    }

    /// Transform, quantise and reconstruct `src − pred` (n×n).
    fn code_block(&self, src: &[u8], pred: &[u8], n: usize, qp: i32, intra: bool) -> Coded {
        let mut res = vec![0i32; n * n];
        for (r, (s, p)) in res.iter_mut().zip(src.iter().zip(pred)) {
            *r = *s as i32 - *p as i32;
        }
        let mut coef = vec![0i32; n * n];
        transform::forward(&res, n, &mut coef);
        let mut levels = vec![0i32; n * n];
        let nz = transform::quantize(&coef, n, qp, intra, &mut levels);
        if nz == 0 {
            return Coded { levels: Vec::new(), rec: pred.to_vec(), sse: sse(src, pred) };
        }
        let mut d = vec![0i32; n * n];
        transform::dequantize(&levels, n, qp, &mut d);
        transform::inverse(&mut d, n);
        let rec: Vec<u8> = pred.iter().zip(&d).map(|(p, r)| (*p as i32 + r).clamp(0, 255) as u8).collect();
        let e = sse(src, &rec);
        Coded { levels, rec, sse: e }
    }

    fn src_block(&self, c: usize, x: usize, y: usize, n: usize) -> Vec<u8> {
        let mut b = vec![0u8; n * n];
        self.src.planes[c].block(x, y, n, &mut b);
        b
    }

    /// Bits of a CU's syntax (with the split flag that ends it) under `ctx`.
    fn cu_bits(&self, ctx: &Contexts, cu: &Cu) -> f64 {
        let mut e = Estimator::new(ctx.clone());
        split_flag(&mut e, &self.map, cu.x, cu.y, cu.log2, false);
        coding_unit(&mut e, &self.map, cu, self.refp.is_some(), self.max_merge);
        e.bits()
    }

    /// The best intra CU at (x, y) of size 2^log2: (cost, CU, reconstructed planes).
    fn best_intra(&self, ctx: &Contexts, x: usize, y: usize, log2: u32) -> (f64, Cu, [Vec<u8>; 3]) {
        let n = 1usize << log2;
        let src = self.src_block(0, x, y, n);
        let refs = intra::refs(&self.rec.planes[0], 0, x, y, n, self.w, self.h);
        let (ca, cb) = self.map.intra_candidates(x, y);
        let list = mpm(ca, cb);
        // SATD pre-selection: planar, DC and every second angular mode, then the neighbours of
        // the best angular one, plus the MPMs
        let mut pred = vec![0i32; n * n];
        let mut pb = vec![0u8; n * n];
        let mut scored: Vec<(f64, u8)> = Vec::new();
        let mut score = |m: u8, scored: &mut Vec<(f64, u8)>| {
            if scored.iter().any(|s| s.1 == m) {
                return;
            }
            intra::predict(&refs, n, m, true, &mut pred);
            for (o, v) in pb.iter_mut().zip(&pred) {
                *o = *v as u8;
            }
            let bits = if list.contains(&m) { 2.0 } else { 6.0 };
            scored.push((satd(&src, &pb, n) as f64 + self.sqrt_lambda * bits, m));
        };
        for m in [PLANAR, DC].into_iter().chain((2..=34).step_by(2)).chain(list) {
            score(m, &mut scored);
        }
        scored.sort_by(|a, b| a.0.total_cmp(&b.0));
        if let Some(&(_, best)) = scored.iter().find(|s| s.1 >= 2) {
            for m in [best.saturating_sub(1).max(2), (best + 1).min(34)] {
                score(m, &mut scored);
            }
            scored.sort_by(|a, b| a.0.total_cmp(&b.0));
        }
        let mut best: Option<(f64, Cu, [Vec<u8>; 3])> = None;
        for &(_, m) in scored.iter().take(2) {
            intra::predict(&refs, n, m, true, &mut pred);
            let pl: Vec<u8> = pred.iter().map(|v| *v as u8).collect();
            let y_coded = self.code_block(&src, &pl, n, self.qp, true);
            // chroma with the same mode
            let (cn, cx, cy) = (n / 2, x / 2, y / 2);
            let mut chroma: [Coded; 2] = [Coded { levels: vec![], rec: vec![], sse: 0 }, Coded { levels: vec![], rec: vec![], sse: 0 }];
            for c in 1..3 {
                let r = intra::refs(&self.rec.planes[c], c, cx, cy, cn, self.w, self.h);
                let mut cp = vec![0i32; cn * cn];
                intra::predict(&r, cn, m, false, &mut cp);
                let cpl: Vec<u8> = cp.iter().map(|v| *v as u8).collect();
                chroma[c - 1] = self.code_block(&self.src_block(c, cx, cy, cn), &cpl, cn, self.qpc, true);
            }
            let [cb_c, cr_c] = chroma;
            let cu = Cu { x, y, log2, kind: CuKind::Intra { mode: m, mpm: mode_coding(m, list) }, levels: [y_coded.levels, cb_c.levels, cr_c.levels] };
            let d = (y_coded.sse + cb_c.sse + cr_c.sse) as f64;
            let cost = d + self.lambda * self.cu_bits(ctx, &cu);
            if best.as_ref().is_none_or(|b| cost < b.0) {
                best = Some((cost, cu, [y_coded.rec, cb_c.rec, cr_c.rec]));
            }
        }
        // (scored always holds at least planar and DC)
        best.unwrap_or_else(|| {
            let cn = n / 2;
            let cu = Cu { x, y, log2, kind: CuKind::Intra { mode: DC, mpm: mode_coding(DC, list) }, levels: Default::default() };
            (f64::MAX, cu, [vec![128; n * n], vec![128; cn * cn], vec![128; cn * cn]])
        })
    }

    /// Inter prediction of the CU with `mv`, then its residual: (levels, recons, sse) per plane.
    fn inter_coded(&self, refp: &Picture, x: usize, y: usize, n: usize, mv: Mv) -> ([Coded; 3], [Vec<u8>; 3]) {
        let mut preds: [Vec<u8>; 3] = [vec![0; n * n], vec![0; n * n / 4], vec![0; n * n / 4]];
        predict_luma(&refp.planes[0], x, y, n, mv, &mut preds[0]);
        for c in 1..3 {
            predict_chroma(&refp.planes[c], x / 2, y / 2, n / 2, mv, &mut preds[c]);
        }
        let coded = [
            self.code_block(&self.src_block(0, x, y, n), &preds[0], n, self.qp, false),
            self.code_block(&self.src_block(1, x / 2, y / 2, n / 2), &preds[1], n / 2, self.qpc, false),
            self.code_block(&self.src_block(2, x / 2, y / 2, n / 2), &preds[2], n / 2, self.qpc, false),
        ];
        (coded, preds)
    }

    /// The best inter CU (skip, merge or AMVP) at (x, y): (cost, CU, recon, mv).
    fn best_inter(&self, ctx: &Contexts, refp: &Picture, x: usize, y: usize, log2: u32) -> Option<(f64, Cu, [Vec<u8>; 3], Mv)> {
        let n = 1usize << log2;
        let mut best: Option<(f64, Cu, [Vec<u8>; 3], Mv)> = None;
        let consider = |cost: f64, cu: Cu, rec: [Vec<u8>; 3], mv: Mv, best: &mut Option<(f64, Cu, [Vec<u8>; 3], Mv)>| {
            if best.as_ref().is_none_or(|b| cost < b.0) {
                *best = Some((cost, cu, rec, mv));
            }
        };
        let merge = self.mf.merge_candidates(x, y, n, self.max_merge);
        let src = [self.src_block(0, x, y, n), self.src_block(1, x / 2, y / 2, n / 2), self.src_block(2, x / 2, y / 2, n / 2)];
        let mut seen: Vec<Mv> = Vec::new();
        for (i, &mv) in merge.iter().enumerate() {
            if seen.contains(&mv) {
                continue; // a later duplicate never beats the earlier (cheaper) index
            }
            seen.push(mv);
            let (coded, preds) = self.inter_coded(refp, x, y, n, mv);
            // skip: the prediction as is
            let skip = Cu { x, y, log2, kind: CuKind::Skip { merge_idx: i as u8 }, levels: Default::default() };
            let d = (0..3).map(|c| sse(&src[c], &preds[c])).sum::<u64>() as f64;
            let cost = d + self.lambda * self.cu_bits(ctx, &skip);
            consider(cost, skip, preds.clone(), mv, &mut best);
            // merge with residual
            if coded.iter().any(|c| !c.levels.is_empty()) {
                let [cy, cb, cr] = coded;
                let cu = Cu { x, y, log2, kind: CuKind::Merge { merge_idx: i as u8 }, levels: [cy.levels, cb.levels, cr.levels] };
                let d = (cy.sse + cb.sse + cr.sse) as f64;
                let cost = d + self.lambda * self.cu_bits(ctx, &cu);
                consider(cost, cu, [cy.rec, cb.rec, cr.rec], mv, &mut best);
            }
        }
        // AMVP with motion search
        let amvp = self.mf.amvp_candidates(x, y, n);
        let mut starts: Vec<Mv> = amvp.to_vec();
        starts.extend(merge.iter().copied());
        let (mv, _) = search(&src[0], &refp.planes[0], x, y, n, &starts, amvp[0], self.sqrt_lambda, SEARCH_RANGE);
        if !seen.contains(&mv) {
            let bits = |p: Mv| crate::inter::mvd_bits(mv.0 - p.0) + crate::inter::mvd_bits(mv.1 - p.1);
            let mvp_idx = usize::from(bits(amvp[1]) < bits(amvp[0]));
            let p = amvp[mvp_idx];
            let (coded, _) = self.inter_coded(refp, x, y, n, mv);
            let [cy, cb, cr] = coded;
            let cu = Cu { x, y, log2, kind: CuKind::Amvp { mvd: (mv.0 - p.0, mv.1 - p.1), mvp_idx: mvp_idx as u8 }, levels: [cy.levels, cb.levels, cr.levels] };
            let d = (cy.sse + cb.sse + cr.sse) as f64;
            let cost = d + self.lambda * self.cu_bits(ctx, &cu);
            consider(cost, cu, [cy.rec, cb.rec, cr.rec], mv, &mut best);
        }
        best
    }

    /// Commit a CU: reconstruction, neighbour info, motion.
    fn commit(&mut self, cu: &Cu, rec: &[Vec<u8>; 3], mv: Option<Mv>) {
        let n = 1usize << cu.log2;
        self.rec.planes[0].put_block(cu.x, cu.y, n, &rec[0]);
        self.rec.planes[1].put_block(cu.x / 2, cu.y / 2, n / 2, &rec[1]);
        self.rec.planes[2].put_block(cu.x / 2, cu.y / 2, n / 2, &rec[2]);
        let (intra, mode) = match cu.kind {
            CuKind::Intra { mode, .. } => (true, mode),
            _ => (false, DC),
        };
        let info = BlockInfo { depth: (CTB_LOG2 - cu.log2) as u8, skip: matches!(cu.kind, CuKind::Skip { .. }), intra, mode };
        self.map.set(cu.x, cu.y, n, info);
        self.mf.set(cu.x, cu.y, n, Motion { inter: !intra, mv: mv.unwrap_or((0, 0)) });
        self.next_cu = self.next_cu.wrapping_add(1);
        let e = EdgeInfo { cu: self.next_cu, intra, cbf: cu.cbf(0), mv: mv.unwrap_or((0, 0)) };
        let w8 = self.map.w8;
        for by in cu.y / 8..(cu.y + n) / 8 {
            for bx in cu.x / 8..(cu.x + n) / 8 {
                if let Some(o) = self.edges.get_mut(by * w8 + bx) {
                    *o = e;
                }
            }
        }
    }

    /// The best leaf CU at (x, y): committed; returns its cost.
    fn best_cu(&mut self, ctx: &Contexts, x: usize, y: usize, log2: u32) -> (f64, Cu) {
        let inter = self.refp.and_then(|r| self.best_inter(ctx, r, x, y, log2));
        // a skip that is already cheap: no intra search
        let try_intra = match &inter {
            Some((c, cu, _, _)) => !(matches!(cu.kind, CuKind::Skip { .. }) && *c < self.lambda * 4.0 * (1 << (2 * log2)) as f64 / 64.0),
            None => true,
        };
        let intra = if try_intra { Some(self.best_intra(ctx, x, y, log2)) } else { None };
        match (inter, intra) {
            (Some((ci, cu, rec, mv)), Some((ca, _, _))) if ci <= ca => {
                self.commit(&cu, &rec, Some(mv));
                (ci, cu)
            }
            (Some((ci, cu, rec, mv)), None) => {
                self.commit(&cu, &rec, Some(mv));
                (ci, cu)
            }
            (_, Some((ca, cu, rec))) => {
                self.commit(&cu, &rec, None);
                (ca, cu)
            }
            (None, None) => {
                // unreachable in practice (intra is always tried without an inter result)
                let (ca, cu, rec) = self.best_intra(ctx, x, y, log2);
                self.commit(&cu, &rec, None);
                (ca, cu)
            }
        }
    }

    /// Decide the coding quadtree below (x, y, log2); the reconstruction ends up as decided.
    fn decide(&mut self, ctx: &Contexts, x: usize, y: usize, log2: u32) -> (f64, Node) {
        let n = 1usize << log2;
        let inside = x + n <= self.w && y + n <= self.h;
        if !inside || log2 > CTB_LOG2 {
            return self.decide_split(ctx, x, y, log2);
        }
        let before = (log2 > MIN_CB_LOG2).then(|| self.snapshot(x, y, n));
        let (cost_leaf, cu) = self.best_cu(ctx, x, y, log2);
        let Some(before) = before else {
            return (cost_leaf, Node::Leaf(Box::new(cu)));
        };
        // a skip CU rarely gains from splitting
        if matches!(cu.kind, CuKind::Skip { .. }) {
            return (cost_leaf, Node::Leaf(Box::new(cu)));
        }
        let leaf_state = self.snapshot(x, y, n);
        self.restore(&before);
        let (mut cost_split, node) = self.decide_split(ctx, x, y, log2);
        let mut e = Estimator::new(ctx.clone());
        split_flag(&mut e, &self.map, x, y, log2, true);
        cost_split += self.lambda * e.bits();
        if cost_leaf <= cost_split {
            self.restore(&leaf_state);
            (cost_leaf, Node::Leaf(Box::new(cu)))
        } else {
            (cost_split, node)
        }
    }

    fn decide_split(&mut self, ctx: &Contexts, x: usize, y: usize, log2: u32) -> (f64, Node) {
        let h = 1usize << (log2 - 1);
        let mut total = 0.0;
        let mut kids = Vec::with_capacity(4);
        for (dx, dy) in [(0, 0), (h, 0), (0, h), (h, h)] {
            let (cx, cy) = (x + dx, y + dy);
            if cx < self.w && cy < self.h {
                let (c, node) = self.decide(ctx, cx, cy, log2 - 1);
                total += c;
                kids.push(node);
            }
        }
        (total, Node::Split(kids))
    }

    /// Encode the picture: the slice NAL unit's RBSP (slice header + slice data).
    pub fn encode(mut self, p: &StreamParams, ty: SliceType, poc: u32) -> (Vec<u8>, Picture) {
        let header = slice_header(p, ty, poc, self.qp).finish();
        let init_type = if ty == SliceType::P { 1 } else { 0 };
        let mut cabac = CabacEncoder::new(Contexts::new(init_type, self.qp), header);
        let wc = self.w.div_ceil(1 << CTB_LOG2);
        let hc = self.h.div_ceil(1 << CTB_LOG2);
        for cy in 0..hc {
            for cx in 0..wc {
                let (x, y) = (cx << CTB_LOG2, cy << CTB_LOG2);
                let ctx = cabac.ctx.clone();
                let (_, node) = self.decide(&ctx, x, y, CTB_LOG2);
                coding_quadtree(&mut cabac, &self.map, &node, x, y, CTB_LOG2, ty == SliceType::P, self.max_merge);
                let last = cy + 1 == hc && cx + 1 == wc;
                if !last {
                    cabac.terminate(0); // end_of_slice_segment_flag
                }
            }
        }
        if self.deblocking {
            deblock(&mut self.rec, &self.edges, self.qp);
        }
        (cabac.finish(), self.rec)
    }
}

/// Sum of squared differences of two planes (for PSNR).
pub fn plane_sse(a: &Plane, b: &Plane, w: usize, h: usize) -> u64 {
    let mut s = 0u64;
    for y in 0..h.min(a.h).min(b.h) {
        for x in 0..w.min(a.w).min(b.w) {
            s += (a.at(x, y) as i32 - b.at(x, y) as i32).pow(2) as u64;
        }
    }
    s
}
