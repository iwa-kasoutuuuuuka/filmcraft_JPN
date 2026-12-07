//! The sound effects of [`crate::reactions`]: original sounds made in code (no sample files), and
//! the choice of a sound from a folder of the user's own by file-name keywords.
//!
//! Every sound is a short mono 16-bit 48 kHz WAVE made from sine sweeps and enveloped noise.

use std::f64::consts::TAU;

/// Sample rate of the generated sounds.
pub const SAMPLE_RATE: u32 = 48_000;

/// A kind of sound effect.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Sfx {
    Pop,
    Whoosh,
    Ding,
    Boing,
    Drop,
    Laugh,
}

/// The sounds made in code.
pub const GENERATED: [Sfx; 5] = [Sfx::Pop, Sfx::Whoosh, Sfx::Ding, Sfx::Boing, Sfx::Drop];

/// Every sound, for round-robin choices from a folder.
pub const ALL: [Sfx; 6] = [Sfx::Pop, Sfx::Whoosh, Sfx::Ding, Sfx::Boing, Sfx::Drop, Sfx::Laugh];

impl Sfx {
    pub fn name(self) -> &'static str {
        match self {
            Sfx::Pop => "pop",
            Sfx::Whoosh => "whoosh",
            Sfx::Ding => "ding",
            Sfx::Boing => "boing",
            Sfx::Drop => "drop",
            Sfx::Laugh => "laugh",
        }
    }

    /// File name words (lower case) that mark a sound file as this kind. Easy to extend.
    pub fn keywords(self) -> &'static [&'static str] {
        match self {
            Sfx::Pop => &["pop", "ぽん", "ポン"],
            Sfx::Whoosh => &["whoosh", "swoosh", "swish", "シュッ", "ヒュッ"],
            Sfx::Ding => &["ding", "chime", "pinpon", "ピンポン", "kira", "キラ"],
            Sfx::Boing => &["boing", "spring", "bounce", "ボヨ", "びっくり"],
            Sfx::Drop => &["drum", "drop", "bass", "impact", "hit", "ドン", "ドラム", "ジャン"],
            Sfx::Laugh => &["laugh", "giggle", "chuckle", "笑", "わら", "ワハハ"],
        }
    }
}

/// A tiny deterministic noise source (no `rand`): the sounds are identical on every run.
struct Noise(u64);

impl Noise {
    fn next(&mut self) -> f64 {
        self.0 = self.0.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        ((self.0 >> 33) as f64 / (1u64 << 31) as f64) * 2.0 - 1.0
    }
}

/// `secs` seconds of samples from `f(t, i)`.
fn render(secs: f64, mut f: impl FnMut(f64, usize) -> f64) -> Vec<f32> {
    let n = (secs * f64::from(SAMPLE_RATE)) as usize;
    (0..n).map(|i| f(i as f64 / f64::from(SAMPLE_RATE), i) as f32).collect()
}

/// A sine whose frequency follows `freq(t)`, phase kept continuous.
fn sweep(secs: f64, freq: impl Fn(f64) -> f64, env: impl Fn(f64) -> f64) -> Vec<f32> {
    let mut phase = 0.0f64;
    render(secs, |t, _| {
        phase = (phase + TAU * freq(t) / f64::from(SAMPLE_RATE)) % TAU;
        phase.sin() * env(t)
    })
}

/// The samples (peak 0.8) of a generated sound, `None` for [`Sfx::Laugh`] (a laugh cannot be
/// synthesised honestly: it only comes from a folder).
pub fn samples(kind: Sfx) -> Option<Vec<f32>> {
    let mut v = match kind {
        // a bubble: a quick downward sweep, a click at the start
        Sfx::Pop => sweep(0.16, |t| 1000.0 * (-t * 14.0).exp() + 220.0, |t| (-t * 28.0).exp() * (1.0 - (-t * 2000.0).exp())),
        // air: noise through a low-pass that opens and closes, swelling and fading
        Sfx::Whoosh => {
            let mut noise = Noise(0x5EED_0001);
            let mut y = 0.0f64;
            render(0.6, |t, _| {
                let u = t / 0.6;
                let a = 0.03 + 0.5 * (std::f64::consts::PI * u).sin().powi(2);
                y += a * (noise.next() - y);
                y * (std::f64::consts::PI * u).sin().powi(2) * 4.0
            })
        }
        // a bell: two partials with a long decay
        Sfx::Ding => {
            let mut p = (0.0f64, 0.0f64);
            render(1.0, |t, _| {
                p.0 = (p.0 + TAU * 1318.5 / f64::from(SAMPLE_RATE)) % TAU;
                p.1 = (p.1 + TAU * 3951.1 / f64::from(SAMPLE_RATE)) % TAU;
                (p.0.sin() + 0.35 * p.1.sin() * (-t * 6.0).exp()) * (-t * 4.5).exp() * (1.0 - (-t * 1500.0).exp())
            })
        }
        // a spring: the pitch wobbles down while the sound dies away
        Sfx::Boing => sweep(0.55, |t| 260.0 + 340.0 * (-t * 5.0).exp() * (TAU * 11.0 * t).cos().abs(), |t| (-t * 5.5).exp() * (1.0 - (-t * 800.0).exp())),
        // a bass drop: a deep sweep downwards
        Sfx::Drop => sweep(0.8, |t| 38.0 + 120.0 * (-t * 9.0).exp(), |t| (-t * 3.2).exp() * (1.0 - (-t * 400.0).exp())),
        Sfx::Laugh => return None,
    };
    // a short fade out so a file never ends on a click
    let fade = (v.len() / 40).max(1);
    for (k, x) in v.iter_mut().rev().take(fade).enumerate() {
        *x *= k as f32 / fade as f32;
    }
    let peak = v.iter().fold(0.0f32, |m, x| m.max(x.abs()));
    if peak > 1e-6 {
        let g = 0.8 / peak;
        v.iter_mut().for_each(|x| *x *= g);
    }
    Some(v)
}

/// The sound as a mono 16-bit WAVE file.
pub fn wav(kind: Sfx) -> Option<Vec<u8>> {
    let s = samples(kind)?;
    let mut pcm = Vec::with_capacity(s.len() * 2);
    for x in s {
        pcm.extend_from_slice(&((x.clamp(-1.0, 1.0) * 32767.0).round() as i16).to_le_bytes());
    }
    Some(filmcraft_interchange::wav::wav_file(&pcm, 1, SAMPLE_RATE, 16))
}

/// The file in `files` (names) that fits `kinds` best: the first kind (in order) with a file whose
/// lower-case name holds one of its keywords. `None` when no name fits.
pub fn pick_by_keyword<'a>(files: &'a [String], kinds: &[Sfx]) -> Option<&'a String> {
    kinds.iter().find_map(|k| files.iter().find(|f| k.keywords().iter().any(|w| f.to_lowercase().contains(&w.to_lowercase()))))
}
