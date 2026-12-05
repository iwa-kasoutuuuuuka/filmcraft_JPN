//! WebM / Matroska output of the stepped exporter (AV1 exports, [`Multiplexer::Webm`] /
//! [`Multiplexer::Matroska`]), written with [`filmcraft_matroska::MkvWriter`].
//!
//! - Video: `V_AV1`, `CodecPrivate` = the `av1C` record (AV1-in-Matroska mapping), one block per
//!   temporal unit in presentation order, timestamps from the frame count (exact integer maths,
//!   1 ms timestamp scale as WebM players expect). Colour: H.273 code points, bits per channel,
//!   4:2:0 subsampling, limited range, and for PQ the MaxCLL / MaxFALL and mastering metadata.
//! - Audio (Matroska only; WebM exports are video only): `A_AAC` with the AudioSpecificConfig as
//!   `CodecPrivate` and the encoder priming as `CodecDelay`.

use filmcraft_isobmff::{CodecConfig, SampleEntry};
use filmcraft_matroska::{Colour, MasteringMetadata, MkvWriter, MuxOptions, TrackKind, TrackSpec};
use filmcraft_time::FrameRate;

use crate::settings::Multiplexer;
use crate::{ColorSignal, EncodedPacket, ExportError, ExportSettings, Out, Result};

fn mkv_err(e: filmcraft_matroska::Error) -> ExportError {
    ExportError::Io(e.to_string())
}

/// `n × num × 1e9 / den` nanoseconds, saturating (exact for every realistic export).
fn ns(n: i64, num: i64, den: i64) -> i64 {
    if den <= 0 {
        return 0;
    }
    let v = (n as i128).saturating_mul(num as i128).saturating_mul(1_000_000_000) / den as i128;
    v.clamp(i64::MIN as i128, i64::MAX as i128) as i64
}

/// The `Colour` element of an export's video track.
fn colour(signal: ColorSignal, ten_bit: bool) -> Colour {
    let mut c = Colour {
        matrix_coefficients: Some(signal.matrix as u64),
        bits_per_channel: Some(if ten_bit { 10 } else { 8 }),
        chroma_subsampling_horz: Some(1),
        chroma_subsampling_vert: Some(1),
        range: Some(1),
        transfer_characteristics: Some(signal.transfer as u64),
        primaries: Some(signal.primaries as u64),
        ..Default::default()
    };
    if signal.transfer == 16 {
        // as the MP4 `mdcv` / `clli` and the AV1 metadata OBUs: BT.2020 / D65, 1000 / 0.0001 cd/m²
        c.mastering = Some(MasteringMetadata {
            primaries: [(0.708, 0.292), (0.170, 0.797), (0.131, 0.046)],
            white_point: (0.3127, 0.3290),
            luminance_max: 1000.0,
            luminance_min: 0.0001,
        });
        c.max_cll = Some(0);
        c.max_fall = Some(0);
    }
    c
}

/// The export's Matroska / WebM writer. The file is opened with the first video packet: the AV1
/// encoder knows its sequence header (the `av1C` configOBUs, `CodecPrivate`) only then; audio
/// coded before that waits.
pub(crate) struct MkvMux {
    setup: MkvSetup,
    w: Option<MkvWriter<Out>>,
    /// Video packets written (their presentation index).
    frames: i64,
    /// Audio track index, sample rate and samples written so far.
    audio: Option<(usize, u32, i64)>,
    /// AAC encoder delay in ns (stored as `CodecDelay`).
    audio_delay_ns: i64,
    /// AAC units waiting for the file (unit, samples).
    pending_audio: Vec<(Vec<u8>, u32)>,
}

pub(crate) struct MkvSetup {
    pub settings: ExportSettings,
    pub title: Option<String>,
    pub width: u32,
    pub height: u32,
    pub rate: FrameRate,
    /// AAC sample entry, sample rate and priming (samples).
    pub audio: Option<(SampleEntry, u32, u32)>,
}

impl MkvMux {
    pub fn new(setup: MkvSetup) -> Result<MkvMux> {
        let mut audio = None;
        let mut audio_delay_ns = 0;
        if let Some((entry, sr, priming)) = &setup.audio {
            if setup.settings.container() == Multiplexer::Webm {
                return Err(ExportError::Unsupported("WebM audio is Opus or Vorbis, which FilmCraft cannot encode yet".into()));
            }
            if !matches!(entry.codec, CodecConfig::Aac(_)) {
                return Err(ExportError::Unsupported("Matroska exports carry AAC audio".into()));
            }
            audio_delay_ns = ns(*priming as i64, 1, (*sr as i64).max(1));
            audio = Some((1, *sr, 0i64));
        }
        Ok(MkvMux { setup, w: None, frames: 0, audio, audio_delay_ns, pending_audio: Vec::new() })
    }

    /// Create the file and its tracks from the video sample entry (its `av1C`).
    fn open(&mut self, video: &SampleEntry) -> Result<()> {
        let s = &self.setup;
        let webm = s.settings.container() == Multiplexer::Webm;
        let CodecConfig::Av1(av1c) = &video.codec else {
            return Err(ExportError::Unsupported("WebM / Matroska output carries AV1 only".into()));
        };
        let mut v = TrackSpec::new(TrackKind::Video, "V_AV1");
        v.codec_private = av1c.to_bytes();
        v.video_size = Some((s.width, s.height));
        if s.rate.num > 0 && s.rate.den > 0 {
            v.default_duration_ns = u64::try_from(ns(1, s.rate.den, s.rate.num)).ok().filter(|d| *d > 0);
        }
        if let Some((n, d)) = s.settings.pixel_aspect.filter(|(n, d)| *n > 0 && *d > 0 && n != d) {
            let dw = (s.width as u64).saturating_mul(n as u64) / d as u64;
            v.display_size = Some((u32::try_from(dw).unwrap_or(u32::MAX).max(1), s.height));
        }
        v.colour = Some(colour(s.settings.signal, av1c.high_bitdepth));
        let mut tracks = vec![v];
        if let Some((entry, sr, _)) = &s.audio
            && let CodecConfig::Aac(aac) = &entry.codec
        {
            let channels = entry.audio.as_ref().map_or(aac.channels(), |a| a.channels);
            let mut a = TrackSpec::new(TrackKind::Audio, "A_AAC");
            a.codec_private = aac.asc.clone();
            a.audio = Some((*sr as f64, channels as u64, None));
            a.codec_delay_ns = self.audio_delay_ns.max(0) as u64;
            tracks.push(a);
        }
        let opts = MuxOptions {
            doc_type: if webm { "webm" } else { "matroska" }.into(),
            title: s.title.clone(),
            writing_app: "FilmCraft".into(),
            ..Default::default()
        };
        let out = Out::create(&s.settings)?;
        self.w = Some(MkvWriter::new(out, tracks, opts).map_err(mkv_err)?);
        Ok(())
    }

    /// Write video packets (`entry`: the encoder's current sample entry, read when the file opens).
    pub fn write_video(&mut self, packets: Vec<EncodedPacket>, entry: impl FnOnce() -> SampleEntry) -> Result<()> {
        if packets.is_empty() {
            return Ok(());
        }
        if self.w.is_none() {
            self.open(&entry())?;
        }
        for p in packets {
            let pts = ns(self.frames, self.setup.rate.den, self.setup.rate.num);
            self.w.as_mut().ok_or_else(|| ExportError::Encode("Matroska writer missing".into()))?.write_frame(0, pts, p.key, &p.data, None).map_err(mkv_err)?;
            self.frames += 1;
        }
        for (au, n) in std::mem::take(&mut self.pending_audio) {
            self.write_audio(&au, n)?;
        }
        Ok(())
    }

    /// One AAC access unit of `samples` samples.
    pub fn write_audio(&mut self, au: &[u8], samples: u32) -> Result<()> {
        let Some(w) = self.w.as_mut() else {
            self.pending_audio.push((au.to_vec(), samples));
            return Ok(());
        };
        let Some((track, sr, done)) = self.audio.as_mut() else { return Ok(()) };
        // stored at `pts + CodecDelay`: the first unit (the priming) at 0
        let pts = ns(*done, 1, (*sr as i64).max(1)) - self.audio_delay_ns;
        *done = done.saturating_add(samples as i64);
        w.write_frame(*track, pts, true, au, None).map_err(mkv_err)
    }

    pub fn has_audio(&self) -> bool {
        self.audio.is_some()
    }

    /// Finish the file (`entry`: the encoder's final sample entry, if the file is not open yet).
    pub fn finish(mut self, entry: SampleEntry) -> Result<u64> {
        if self.w.is_none() {
            self.open(&entry)?;
            for (au, n) in std::mem::take(&mut self.pending_audio) {
                self.write_audio(&au, n)?;
            }
        }
        let w = self.w.take().ok_or_else(|| ExportError::Encode("Matroska writer missing".into()))?;
        let out = w.finish().map_err(mkv_err)?;
        out.finish(&self.setup.settings)
    }
}
