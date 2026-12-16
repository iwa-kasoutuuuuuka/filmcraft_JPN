//! Media Foundation hardware decoding (Windows only): its pictures must be exactly our software
//! decoder's, in the same order, through seeks and a mid-stream failure, and damaged input must
//! never crash or hang. The stream is made by our own H.264 encoder, so the test needs no external
//! tool; it skips (with a note) on a machine whose GPU or session cannot decode H.264 in hardware
//! (a CI runner without a video adapter).
#![cfg(windows)]

mod common;

use std::time::Duration;

use common::*;
use filmcraft_codecs::VideoDecoder;
use filmcraft_codecs::hw::NalStreamInfo;
use filmcraft_h264enc::{Encoder, EncoderConfig, PacketFormat, Profile, YuvFrame};
use filmcraft_isobmff::SampleEntry;
use filmcraft_platform::HybridDecoder;
use filmcraft_platform::mediafoundation::MfDecoder;

/// A High-profile stream with B-frames (reordering), several GOPs (seeks) and a 360-line picture
/// (coded 368 lines: cropping), as length-prefixed samples in decode order.
fn stream(width: u32, height: u32, frames: usize) -> Stream {
    let mut cfg = EncoderConfig::new(width, height, 24, 1);
    cfg.profile = Profile::High;
    cfg.keyint = 12;
    cfg.bframes = 2;
    cfg.scenecut = false;
    cfg.threads = 2;
    cfg.format = PacketFormat::LengthPrefixed;
    let mut enc = Encoder::new(cfg).expect("encoder");
    let (w, h) = (width as usize, height as usize);
    let (cw, ch) = (w.div_ceil(2), h.div_ceil(2));
    let mut packets = Vec::new();
    let mut seed = 0x2545_F491_4F6C_DD1Du64;
    for n in 0..frames {
        // moving gradients with a little noise, so there is motion and residual to decode
        let mut y = vec![0u8; w * h];
        for (i, p) in y.iter_mut().enumerate() {
            let (px, py) = (i % w, i / w);
            *p = (((px + n * 3) * 2 + py + (xorshift(&mut seed) % 5) as usize) % 220 + 16) as u8;
        }
        let u: Vec<u8> = (0..cw * ch).map(|i| ((i % cw + n * 2) % 200 + 28) as u8).collect();
        let v: Vec<u8> = (0..cw * ch).map(|i| ((i / cw + n) % 200 + 28) as u8).collect();
        packets.extend(enc.encode(&YuvFrame { y: &y, u: &u, v: &v, y_stride: w, uv_stride: cw }, n as i64).expect("encode"));
    }
    packets.extend(enc.flush());
    let avcc = enc.avcc();
    let entry = SampleEntry::avc(filmcraft_isobmff::AvcConfig::parse(&avcc).expect("avcC"), width as u16, height as u16);
    Stream { entry, sync: packets.iter().map(|p| p.keyframe).collect(), samples: packets.into_iter().map(|p| (p.data, p.pts)).collect() }
}

fn info(s: &Stream) -> NalStreamInfo {
    NalStreamInfo::from_entry(&s.entry).expect("a NAL stream").expect("stream info")
}

/// The hardware decoder for the stream, or None (with a note) when this machine has none.
fn hardware(s: &Stream) -> Option<MfDecoder> {
    match MfDecoder::new(info(s)) {
        Ok(d) => Some(d),
        Err(why) => {
            eprintln!("no Media Foundation hardware decoder here ({why}): skipped");
            None
        }
    }
}

fn software(s: &Stream) -> Box<dyn VideoDecoder> {
    filmcraft_codecs::software_video_decoder(&s.entry).expect("software decoder")
}

#[test]
fn hardware_pictures_are_the_software_decoders() {
    for (w, h) in [(640, 360), (1280, 720), (322, 242)] {
        let s = stream(w, h, 40);
        assert!(s.samples.len() == 40 && s.sync.iter().filter(|k| **k).count() >= 3, "{w}x{h}: 40 pictures in several GOPs");
        let Some(mut hw) = hardware(&s) else { return };
        assert_eq!(hw.name(), "Media Foundation H.264");
        let reference = decode_all(software(&s).as_mut(), &s.samples);
        assert_eq!(reference.len(), 40);
        let out = decode_all(&mut hw, &s.samples);
        assert_same(&format!("{w}x{h}"), &out, &reference);

        // the same decoder again after a seek to each later key picture
        for k in (0..s.samples.len()).filter(|&i| s.sync[i]).skip(1) {
            let tail = &s.samples[k..];
            let expect = decode_all(software(&s).as_mut(), tail);
            hw.reset();
            assert_same(&format!("{w}x{h} after a seek to sample {k}"), &decode_all(&mut hw, tail), &expect);
        }
    }
}

#[test]
fn the_factory_decodes_in_hardware_and_follows_the_setting() {
    // On: the factory takes every stream it can (Auto may keep H.264 in software on a many-core CPU)
    filmcraft_codecs::hw::set_hardware_mode(filmcraft_codecs::hw::HwMode::On);
    let s = stream(640, 360, 24);
    if hardware(&s).is_none() {
        return;
    }
    assert!(filmcraft_platform::hardware_decoder_for(&s.entry));
    let mut d = filmcraft_platform::mediafoundation_factory(&s.entry).expect("taken").expect("decoder");
    assert_eq!(d.name(), "Media Foundation H.264");
    assert_same("through the factory", &decode_all(d.as_mut(), &s.samples), &decode_all(software(&s).as_mut(), &s.samples));
}

#[test]
fn a_failure_mid_stream_continues_in_software_with_the_same_pictures() {
    let s = stream(640, 360, 36);
    let reference = decode_all(software(&s).as_mut(), &s.samples);
    for fail_after in [0u64, 1, 5, 13, 20, 35] {
        let Some(mut hw) = hardware(&s) else { return };
        hw.fail_after(fail_after);
        let mut d = HybridDecoder::new(Box::new(hw), s.entry.clone(), info(&s));
        let out = decode_all(&mut d, &s.samples);
        assert!(!d.is_hardware(), "fell back after {fail_after} samples");
        assert_same(&format!("failing after {fail_after} samples"), &out, &reference);
    }
}

/// Run `f` on a thread; fail if it panics or takes longer than `limit`.
fn bounded(what: &str, limit: Duration, f: impl FnOnce() + Send + 'static) {
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(f));
        let _ = tx.send(r.is_ok());
    });
    match rx.recv_timeout(limit) {
        Ok(true) => {}
        Ok(false) => panic!("{what}: panicked"),
        Err(_) => panic!("{what}: hung"),
    }
}

#[test]
fn damaged_samples_and_parameter_sets_never_crash_or_hang() {
    // On: the factory takes every stream it can (Auto may keep H.264 in software on a many-core CPU)
    filmcraft_codecs::hw::set_hardware_mode(filmcraft_codecs::hw::HwMode::On);
    let s = stream(640, 360, 40);
    if hardware(&s).is_none() {
        return;
    }
    // damaged samples (bit flips, truncation, corrupt length prefixes, empty) through the hybrid
    for seed in 1..=6u64 {
        let (samples, entry) = (s.samples.clone(), s.entry.clone());
        bounded(&format!("seed {seed}"), Duration::from_secs(60), move || {
            let mut seed = seed.wrapping_mul(0x9E37_79B9_7F4A_7C15) | 1;
            let Some(Ok(mut d)) = filmcraft_platform::mediafoundation_factory(&entry) else { return };
            for (i, (smp, pts)) in samples.iter().enumerate() {
                let mut m = smp.clone();
                match xorshift(&mut seed) % 5 {
                    0 => {
                        for _ in 0..1 + xorshift(&mut seed) % 8 {
                            let at = (xorshift(&mut seed) as usize) % m.len().max(1);
                            if let Some(b) = m.get_mut(at) {
                                *b ^= 1 << (xorshift(&mut seed) % 8);
                            }
                        }
                    }
                    1 => m.truncate((xorshift(&mut seed) as usize) % m.len().max(1)),
                    2 if m.len() > 4 => m[..4].copy_from_slice(&(xorshift(&mut seed) as u32).to_be_bytes()),
                    3 if i % 7 == 3 => m.clear(),
                    _ => {}
                }
                let _ = d.decode(&m, *pts);
                if i % 13 == 12 {
                    d.reset();
                }
            }
            let _ = d.flush();
        });
    }
    // damaged parameter sets: the decoder is declined, errors, or decodes something; never worse
    let filmcraft_isobmff::CodecConfig::Avc(a) = &s.entry.codec else { panic!("an avc1 entry") };
    let rec = a.to_bytes();
    let mut seed = 0x1234_5678u64;
    for round in 0..24usize {
        let mut r = rec.clone();
        if round % 3 == 2 {
            r.truncate(r.len() * (round + 1) / 30);
        } else {
            for _ in 0..1 + round % 4 {
                let at = 6 + (xorshift(&mut seed) as usize) % r.len().saturating_sub(6).max(1);
                if let Some(b) = r.get_mut(at) {
                    *b ^= 1 << (xorshift(&mut seed) % 8);
                }
            }
        }
        let samples: Vec<_> = s.samples.iter().take(12).cloned().collect();
        bounded(&format!("record round {round}"), Duration::from_secs(60), move || {
            let Ok(info) = NalStreamInfo::from_avcc(&r) else { return };
            let Ok(mut mf) = MfDecoder::new(info) else { return };
            for (smp, pts) in &samples {
                if mf.decode(smp, *pts).is_err() {
                    break;
                }
            }
            let _ = mf.flush();
        });
    }
}

/// Formats the hardware path does not take are declined up front, so the software decoder is used.
#[test]
fn unsupported_formats_are_declined() {
    let s = stream(640, 360, 2);
    let base = info(&s);
    for (what, change) in [
        ("4:2:2", (|i: &mut NalStreamInfo| i.chroma_format_idc = 2) as fn(&mut NalStreamInfo)),
        ("10-bit H.264", |i| (i.bit_depth_luma, i.bit_depth_chroma) = (10, 10)),
        ("field-coded", |i| i.interlaced = true),
        ("no picture", |i| i.crop = (0, 0, 0, 0)),
        ("a picture larger than the coded size", |i| i.crop = (0, 0, i.coded.0 + 16, i.coded.1)),
        ("a huge picture", |i| (i.coded, i.crop) = ((20000, 20000), (0, 0, 20000, 20000))),
    ] {
        let mut i = base.clone();
        change(&mut i);
        assert!(MfDecoder::new(i).is_err(), "{what} is declined");
    }
}

/// Throughput of the hardware and the software decoder on the same stream (run with
/// `--ignored --nocapture`; numbers depend on the machine and its load).
#[test]
#[ignore = "a measurement, not a check"]
fn throughput() {
    for (w, h) in [(1920, 1080), (3840, 2160)] {
        let s = stream(w, h, 48);
        let Some(mut hw) = hardware(&s) else { return };
        let mut sw = software(&s);
        for (name, d) in [("hardware", &mut hw as &mut dyn VideoDecoder), ("software", sw.as_mut())] {
            decode_all(d, &s.samples);
            d.reset();
            let (t, cpu) = (std::time::Instant::now(), cpu_time());
            let n = (0..4).map(|_| decode_all(d, &s.samples).len()).sum::<usize>();
            let (wall, cpu) = (t.elapsed().as_secs_f64(), cpu_time() - cpu);
            eprintln!("{w}x{h} {name}: {:.0} fps, {:.2} ms CPU per frame", n as f64 / wall, cpu * 1000.0 / n as f64);
        }
    }
}

/// Processor time used by this process so far, in seconds (user + kernel, every thread), asked of
/// the system; 0 when it cannot be read.
fn cpu_time() -> f64 {
    let out = std::process::Command::new("powershell")
        .args(["-NoProfile", "-Command", &format!("(Get-Process -Id {}).TotalProcessorTime.TotalSeconds", std::process::id())])
        .output();
    out.ok().and_then(|o| String::from_utf8_lossy(&o.stdout).trim().replace(',', ".").parse().ok()).unwrap_or(0.0)
}

/// Decode the MP4 / MOV named by `FILMCRAFT_HW_FILE` with both decoders and compare them: a tool
/// for looking into a file the hardware path mishandles (run with `--ignored --nocapture`).
#[test]
#[ignore = "needs FILMCRAFT_HW_FILE"]
fn a_file_decodes_like_the_software_decoder() {
    // On: the factory takes every stream it can (Auto may keep H.264 in software on a many-core CPU)
    filmcraft_codecs::hw::set_hardware_mode(filmcraft_codecs::hw::HwMode::On);
    let Some(path) = std::env::var_os("FILMCRAFT_HW_FILE") else { return };
    let s = read_stream(std::path::Path::new(&path));
    eprintln!("entry: {:?} {:?}, {} samples", s.entry.format, s.entry.video.as_ref().map(|v| (v.width, v.height)), s.samples.len());
    match NalStreamInfo::from_entry(&s.entry) {
        None => panic!("not an avcC / hvcC stream"),
        Some(Err(e)) => panic!("stream info: {e}"),
        Some(Ok(i)) => eprintln!(
            "coded {:?} crop {:?} chroma {} bits {} interlaced {} reorder {}",
            i.coded, i.crop, i.chroma_format_idc, i.bit_depth_luma, i.interlaced, i.reorder
        ),
    }
    let mut hw = MfDecoder::new(info(&s)).unwrap_or_else(|why| panic!("declined: {why}"));
    assert!(filmcraft_platform::mediafoundation_factory(&s.entry).is_some(), "the factory takes it");
    assert_same("file", &decode_all(&mut hw, &s.samples), &decode_all(software(&s).as_mut(), &s.samples));
}

/// x264 / x265 streams made by ffmpeg (`common::FIXTURES`: H.264 High, HEVC Main with open GOPs,
/// HEVC Main 10; B-frames, cropping, several GOPs) decode in hardware to exactly the software
/// decoders' pictures, through seeks and resets. A fixture whose codec this machine cannot decode
/// in hardware (HEVC without the HEVC Video Extensions) is skipped with a note; so is the test
/// without ffmpeg.
#[test]
fn ffmpeg_streams_decode_bit_exact_with_the_software_decoders() {
    let ff = filmcraft_testkit::require_ffmpeg!();
    for (name, _) in FIXTURES {
        let Some(path) = named(&ff, name) else { continue };
        let s = read_stream(&path);
        let Some(mut hw) = hardware(&s) else { continue };
        let a = decode_all(&mut hw, &s.samples);
        let b = decode_all(software(&s).as_mut(), &s.samples);
        assert!(a.len() >= 60, "{name}: {} pictures", a.len());
        assert_same(name, &a, &b);
        // seek to each later key picture (reset), decode a stretch, flush mid-stream
        let syncs: Vec<usize> = (1..s.samples.len()).filter(|&i| s.sync[i]).collect();
        assert!(!syncs.is_empty(), "{name}: more than one GOP");
        for &k in syncs.iter().rev() {
            let end = (k + 17).min(s.samples.len());
            hw.reset();
            let mut sw = software(&s);
            assert_same(&format!("{name} from sample {k}"), &decode_all(&mut hw, &s.samples[k..end]), &decode_all(sw.as_mut(), &s.samples[k..end]));
        }
        hw.reset();
        assert_same(&format!("{name} after resets"), &decode_all(&mut hw, &s.samples), &b);
        eprintln!("{name}: {} pictures bit-exact in hardware ({})", a.len(), hw.name());
    }
}

/// A 4K HEVC Main stream (the size the hardware path is for) decodes bit-exact in hardware.
#[test]
fn hevc_2160p_decodes_bit_exact_with_the_software_decoder() {
    let ff = filmcraft_testkit::require_ffmpeg!();
    let args = [
        "-f",
        "lavfi",
        "-i",
        "testsrc2=s=3840x2160:r=24:d=1,noise=alls=8:allf=t",
        "-c:v",
        "libx265",
        "-preset",
        "ultrafast",
        "-tag:v",
        "hvc1",
        "-x265-params",
        "log-level=error:bframes=3:keyint=12:min-keyint=12:scenecut=0:frame-threads=1",
        "-pix_fmt",
        "yuv420p",
    ];
    let Some(path) = fixture(&ff, "hevc_2160.mp4", &args) else { return };
    let s = read_stream(&path);
    let Some(mut hw) = hardware(&s) else { return };
    let a = decode_all(&mut hw, &s.samples);
    assert_eq!(a.len(), 24);
    assert_same("hevc 2160p", &a, &decode_all(software(&s).as_mut(), &s.samples));
}

/// Held by the tests that build compositors: `GpuCompositor::new` pushes and pops a wgpu error
/// scope, and two pushed at once on one device make wgpu panic when they are popped.
static COMPOSITOR: std::sync::Mutex<()> = std::sync::Mutex::new(());

/// The compositor's device for the GPU-picture tests: wgpu on Direct3D 12 (a discrete adapter
/// first) with the features GPU pictures use. None (skipped): no such adapter.
fn d3d12_device() -> Option<(wgpu::Device, wgpu::Queue)> {
    static SHARED: std::sync::OnceLock<Option<(wgpu::Device, wgpu::Queue)>> = std::sync::OnceLock::new();
    SHARED
        .get_or_init(|| {
            let instance = wgpu::Instance::default();
            let adapters = pollster::block_on(instance.enumerate_adapters(wgpu::Backends::DX12));
            let adapter = filmcraft_gpu::external::pick_adapter(&adapters)?;
            let desc = wgpu::DeviceDescriptor { required_features: filmcraft_gpu::external::wanted_features(adapter.features()), ..Default::default() };
            pollster::block_on(adapter.request_device(&desc)).ok()
        })
        .clone()
}

/// With GPU pictures on, the hardware decoder hands out shared textures ([`PixelData::Gpu`]) whose
/// read-back is exactly the software decoder's picture, through seeks; and the compositor drawing
/// them from the GPU gives the same image as drawing the software decoder's planes.
#[test]
fn gpu_pictures_are_the_software_decoders_and_composite_the_same() {
    use filmcraft_frame::PixelData;
    let _one = COMPOSITOR.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
    let Some((device, queue)) = d3d12_device() else {
        eprintln!("no Direct3D 12 adapter: skipped");
        return;
    };
    let s = stream(1280, 720, 30);
    if hardware(&s).is_none() {
        return;
    }
    if let Err(why) = filmcraft_platform::enable_gpu_frames(&device) {
        eprintln!("GPU pictures unavailable here ({why}): skipped");
        return;
    }
    let mut hw = hardware(&s).expect("a decoder");
    let out = decode_all(&mut hw, &s.samples);
    let reference = decode_all(software(&s).as_mut(), &s.samples);
    assert!(out.iter().all(|f| f.frame.is_gpu()), "every picture stays on the GPU");
    assert_same("GPU pictures", &out, &reference);
    for k in (0..s.samples.len()).filter(|&i| s.sync[i]).skip(1) {
        hw.reset();
        assert_same(&format!("GPU pictures after a seek to {k}"), &decode_all(&mut hw, &s.samples[k..]), &decode_all(software(&s).as_mut(), &s.samples[k..]));
    }

    // composited: the shared texture sampled in place = the software planes uploaded
    let mut c = filmcraft_gpu::GpuCompositor::new(&device, &queue);
    let mut draw = |f: &filmcraft_frame::VideoFrame| {
        let plan = filmcraft_render::plan::FramePlan::Layers {
            color: Default::default(),
            width: 640,
            height: 360,
            layers: vec![filmcraft_render::plan::PlanLayer::new(
                std::sync::Arc::new(f.clone()),
                filmcraft_geom::Affine::scale(0.5, 0.5),
                1.0,
                filmcraft_render::Blend::Normal,
            )],
        };
        c.composite(&plan);
        c.read_output().expect("read-back").2
    };
    let fresh = decode_all(&mut hardware(&s).expect("a decoder"), &s.samples);
    for (a, b) in fresh.iter().zip(&reference).step_by(7) {
        assert!(matches!(a.frame.data, PixelData::Gpu(_)));
        let (x, y) = (draw(&a.frame), draw(&b.frame));
        let max = x.iter().zip(&y).map(|(p, q)| p.abs_diff(*q)).max().unwrap_or(0);
        assert_eq!(max, 0, "pts {}: the GPU picture composites differently (max diff {max})", a.pts);
    }
}

/// A second compositor device (the app's export renderer, a bench's next scenario) gets pool
/// textures that were opened on the first one: each must be opened again on the new device. Every
/// wgpu device of an adapter shares one `ID3D12Device`, so a cache keyed by it handed the first
/// device's texture to the second, and wgpu panicked ("Cannot get TextureViewId").
#[test]
fn pictures_composite_on_a_second_device() {
    let _one = COMPOSITOR.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
    let Some((first, _)) = d3d12_device() else {
        eprintln!("no Direct3D 12 adapter: skipped");
        return;
    };
    let s = stream(640, 360, 24);
    if hardware(&s).is_none() || filmcraft_platform::enable_gpu_frames(&first).is_err() {
        eprintln!("GPU pictures unavailable here: skipped");
        return;
    }
    let draw = |device: &wgpu::Device, queue: &wgpu::Queue, rounds: usize| -> Vec<Vec<u8>> {
        let mut c = filmcraft_gpu::GpuCompositor::new(device, queue);
        let mut images = Vec::new();
        for _ in 0..rounds {
            // decoded anew each round: the pool's textures are reused
            for f in decode_all(&mut hardware(&s).expect("a decoder"), &s.samples).iter().step_by(5) {
                assert!(f.frame.is_gpu());
                let plan = filmcraft_render::plan::FramePlan::Layers {
                    color: Default::default(),
                    width: 320,
                    height: 180,
                    layers: vec![filmcraft_render::plan::PlanLayer::new(
                        std::sync::Arc::new(f.frame.clone()),
                        filmcraft_geom::Affine::scale(0.5, 0.5),
                        1.0,
                        filmcraft_render::Blend::Normal,
                    )],
                };
                c.composite(&plan);
                images.push(c.read_output().expect("read-back").2);
            }
        }
        images
    };
    let (d1, q1) = d3d12_device().expect("device");
    let a = draw(&d1, &q1, 2);
    for round in 0..2 {
        let instance = wgpu::Instance::default();
        let adapters = pollster::block_on(instance.enumerate_adapters(wgpu::Backends::DX12));
        let adapter = filmcraft_gpu::external::pick_adapter(&adapters).expect("adapter");
        let desc = wgpu::DeviceDescriptor { required_features: filmcraft_gpu::external::wanted_features(adapter.features()), ..Default::default() };
        let (d2, q2) = pollster::block_on(adapter.request_device(&desc)).expect("a second device");
        filmcraft_platform::enable_gpu_frames(&d2).expect("GPU pictures on the second device");
        assert!(draw(&d2, &q2, 2) == a, "round {round}: the second device composites the same pictures");
    }
}
