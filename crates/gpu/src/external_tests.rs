//! GPU-resident pictures ([`PixelData::Gpu`]) through an importer: drawn from their two planes
//! they must give exactly what the same picture uploaded as planes gives; a picture the importer
//! declines (or opens at the wrong size) is read back once and drawn the same.

use std::sync::atomic::{AtomicUsize, Ordering};

use super::*;
use filmcraft_frame::{GpuPicture, GpuSurface};
use filmcraft_geom::Affine;

use super::blend_tests::{device, yuv_frame};
use crate::external::{Imported, Importer};

#[derive(Clone, Copy, Debug, PartialEq)]
enum Mode {
    Import,
    Decline,
    WrongSize,
}

/// A "GPU" picture whose planes are in memory; the importer below makes an NV12 texture of them.
#[derive(Debug)]
struct Fake {
    planes: PixelData,
    size: (u32, u32),
    mode: Mode,
    downloads: AtomicUsize,
}

impl GpuSurface for Fake {
    fn download(&self) -> Option<PixelData> {
        self.downloads.fetch_add(1, Ordering::Relaxed);
        Some(self.planes.clone())
    }
    fn as_any(&self) -> &dyn std::any::Any {
        self
    }
    fn byte_size(&self) -> usize {
        (self.size.0 * self.size.1 * 3 / 2) as usize
    }
}

struct FakeImporter {
    queue: wgpu::Queue,
}

impl Importer for FakeImporter {
    fn import(&self, device: &wgpu::Device, surface: &dyn GpuSurface) -> Option<Imported> {
        let f = surface.as_any().downcast_ref::<Fake>()?;
        let PixelData::Yuv8 { planes, .. } = &f.planes else { return None };
        let (w, h) = match f.mode {
            Mode::Decline => return None,
            Mode::Import => f.size,
            Mode::WrongSize => (f.size.0 + 2, f.size.1),
        };
        let texture = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("fake nv12"),
            size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::NV12,
            usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
            view_formats: &[],
        });
        if f.mode == Mode::Import {
            let (cw, ch) = (w / 2, h / 2);
            let uv: Vec<u8> = planes[1].iter().zip(planes[2].iter()).flat_map(|(u, v)| [*u, *v]).collect();
            for (aspect, data, row, size) in
                [(wgpu::TextureAspect::Plane0, planes[0].as_slice(), w, (w, h)), (wgpu::TextureAspect::Plane1, uv.as_slice(), cw * 2, (cw, ch))]
            {
                self.queue.write_texture(
                    wgpu::TexelCopyTextureInfo { texture: &texture, mip_level: 0, origin: wgpu::Origin3d::ZERO, aspect },
                    data,
                    wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(row), rows_per_image: Some(size.1) },
                    wgpu::Extent3d { width: size.0, height: size.1, depth_or_array_layers: 1 },
                );
            }
        }
        Some(Imported { texture, luma: wgpu::TextureFormat::R8Unorm, chroma: wgpu::TextureFormat::Rg8Unorm, code_scale: 255.0 })
    }
}

fn plan_of(frame: Arc<VideoFrame>) -> FramePlan {
    FramePlan::Layers {
        color: Default::default(),
        width: 320,
        height: 180,
        // scaled and turned a little: every chroma sample is interpolated
        layers: vec![PlanLayer {
            frame,
            matrix: Affine::rotate_deg(3.0).then_apply(&Affine::scale(0.5, 0.5)),
            opacity: 1.0,
            blend: Blend::Normal,
            fx: None,
            is_adjustment: false,
        }],
    }
}

fn composite(c: &mut GpuCompositor, frame: Arc<VideoFrame>) -> Vec<u8> {
    c.composite(&plan_of(frame));
    c.read_output().expect("readback").2
}

#[test]
fn imported_two_plane_pictures_draw_like_uploaded_planes() {
    let Some((dev, q)) = device() else {
        eprintln!("no GPU adapter; skipping");
        return;
    };
    if !dev.features().contains(wgpu::Features::TEXTURE_FORMAT_NV12) {
        eprintln!("SKIPPED: the adapter has no NV12 textures");
        return;
    }
    crate::external::set_importer(Some(Arc::new(FakeImporter { queue: q.clone() })));
    let mut c = GpuCompositor::new(&dev, &q);
    let cpu = yuv_frame(640, 360);
    let want = composite(&mut c, cpu.clone());
    for mode in [Mode::Import, Mode::Decline, Mode::WrongSize] {
        let fake = Arc::new(Fake { planes: cpu.data.clone(), size: (640, 360), mode, downloads: AtomicUsize::new(0) });
        let gpu = Arc::new(VideoFrame { data: PixelData::Gpu(GpuPicture::new(fake.clone(), Chroma::C420, 8)), ..(*cpu).clone() });
        let got = composite(&mut c, gpu.clone());
        let max = want.iter().zip(&got).map(|(a, b)| a.abs_diff(*b)).max().unwrap_or(0);
        assert_eq!(max, 0, "{mode:?}: differs from the uploaded planes by up to {max}");
        // drawn again (cached): no second import or read-back
        let before = c.uploaded_bytes;
        assert_eq!(composite(&mut c, gpu), want, "{mode:?} again");
        assert_eq!(c.uploaded_bytes, before, "{mode:?}: nothing uploaded the second time");
        let reads = if mode == Mode::Import { 0 } else { 1 };
        assert_eq!(fake.downloads.load(Ordering::Relaxed), reads, "{mode:?}: read-backs");
    }
    crate::external::set_importer(None);
}

#[test]
fn adapters_rank_discrete_direct3d12_first() {
    let instance = wgpu::Instance::default();
    let adapters = pollster::block_on(instance.enumerate_adapters(wgpu::Backends::all()));
    let Some(best) = crate::external::pick_adapter(&adapters) else { return };
    let info = best.get_info();
    for a in &adapters {
        let i = a.get_info();
        if i.device_type == wgpu::DeviceType::DiscreteGpu {
            assert_eq!(info.device_type, wgpu::DeviceType::DiscreteGpu, "{info:?} over {i:?}");
        }
        if i.device_type == info.device_type && i.backend == wgpu::Backend::Dx12 {
            assert_eq!(info.backend, wgpu::Backend::Dx12, "{info:?} over {i:?}");
        }
    }
}
