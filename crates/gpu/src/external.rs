//! GPU-resident source pictures ([`PixelData::Gpu`](filmcraft_frame::PixelData::Gpu)).
//!
//! A hardware decoder can leave its pictures in GPU memory. The platform layer that made them
//! (`filmcraft-platform`, the only crate allowed the FFI this needs) registers an [`Importer`]
//! that opens such a picture on the compositor's device as a two-plane texture (NV12 / P010: a
//! luma plane and an interleaved CbCr plane at half size). The compositor samples its planes
//! directly (`composite.wgsl` kind 3), so the picture never goes through system memory.
//!
//! Without an importer, or when it declines a picture (another device, a format the device does
//! not take), the compositor reads the picture back ([`VideoFrame::cpu`](filmcraft_frame::VideoFrame::cpu))
//! and uploads it like a decoded one: slower, never wrong.

use std::sync::{Arc, PoisonError, RwLock};

use filmcraft_frame::GpuSurface;

/// A picture opened on the compositor's device.
#[derive(Clone, Debug)]
pub struct Imported {
    /// A two-plane texture the size of the picture, with `TEXTURE_BINDING` usage.
    pub texture: wgpu::Texture,
    /// View format of the luma plane (`R8Unorm` for NV12, `R16Unorm` for P010).
    pub luma: wgpu::TextureFormat,
    /// View format of the chroma plane (`Rg8Unorm` / `Rg16Unorm`).
    pub chroma: wgpu::TextureFormat,
    /// What a sampled value is multiplied by to give the sample's code (255 for 8-bit; for P010,
    /// whose 10-bit codes sit in the high bits of 16, 65535 / 64).
    pub code_scale: f32,
}

/// Opens GPU-resident pictures on a wgpu device (implemented by the platform layer).
pub trait Importer: Send + Sync {
    /// The picture as a texture of `device`, or None when this importer cannot open it there
    /// (the compositor then reads the picture back).
    fn import(&self, device: &wgpu::Device, surface: &dyn GpuSurface) -> Option<Imported>;
}

static IMPORTER: RwLock<Option<Arc<dyn Importer>>> = RwLock::new(None);

/// Register (or, with None, remove) the process's importer.
pub fn set_importer(importer: Option<Arc<dyn Importer>>) {
    *IMPORTER.write().unwrap_or_else(PoisonError::into_inner) = importer;
}

/// The registered importer.
pub fn importer() -> Option<Arc<dyn Importer>> {
    IMPORTER.read().unwrap_or_else(PoisonError::into_inner).clone()
}

/// The optional device features GPU-resident pictures need, of those `adapter` offers: two-plane
/// 8-bit (NV12) and 10-bit (P010) textures, and 16-bit normalized views of P010's planes. Request
/// them when creating the device the compositor runs on.
pub fn wanted_features(adapter: wgpu::Features) -> wgpu::Features {
    adapter & (wgpu::Features::TEXTURE_FORMAT_NV12 | wgpu::Features::TEXTURE_FORMAT_P010 | wgpu::Features::TEXTURE_FORMAT_16BIT_NORM)
}

/// The adapter for the compositor among those wgpu enumerates: a discrete GPU before an integrated
/// one before anything else, and of equals the one on Direct3D 12 (where hardware-decoded pictures
/// can be shared with Media Foundation), then Vulkan, Metal, OpenGL. None: no adapter.
pub fn pick_adapter(adapters: &[wgpu::Adapter]) -> Option<wgpu::Adapter> {
    let rank = |a: &wgpu::Adapter| {
        let info = a.get_info();
        let kind = match info.device_type {
            wgpu::DeviceType::DiscreteGpu => 0,
            wgpu::DeviceType::IntegratedGpu => 1,
            wgpu::DeviceType::VirtualGpu | wgpu::DeviceType::Other => 2,
            wgpu::DeviceType::Cpu => 3,
        };
        let backend = match info.backend {
            wgpu::Backend::Dx12 => 0,
            wgpu::Backend::Vulkan => 1,
            wgpu::Backend::Metal => 2,
            _ => 3,
        };
        (kind, backend)
    };
    adapters.iter().min_by_key(|a| rank(a)).cloned()
}
