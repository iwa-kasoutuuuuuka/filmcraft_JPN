//! Hardware-decoded pictures handed to the wgpu compositor without leaving the GPU (Windows).
//!
//! One of the FFI modules of this crate (docs/adr/0001-platform-ffi.md, amendment 3): every
//! `unsafe` block has a `// SAFETY:` comment, every failure is an `Err` / `None` whose fallback is
//! the read-back path that existed before.
//!
//! Media Foundation decodes into a texture array of its Direct3D 11 device. For playback each
//! picture used to be copied into a staging texture, mapped, deinterleaved into planes in system
//! memory and uploaded again by the compositor: two trips over the bus and two full-picture CPU
//! copies (about 12 MB each at 2160p). With GPU pictures on:
//!
//! 1. the decoder copies the picture's output rectangle on the GPU (`CopySubresourceRegion`) into
//!    a *shared* NV12 / P010 texture of a pool ([`take`]), ends an event query after it, and hands
//!    the picture out a few pictures later, once the query says the copy is done (the same delay
//!    the read-back ring had, so it rarely waits);
//! 2. the frame carries it as [`PixelData::Gpu`] ([`SharedPicture`], a [`GpuSurface`]);
//! 3. the compositor asks the registered [`Importer`] ([`D3d12Importer`]) for a wgpu texture: the
//!    shared texture opened on wgpu's Direct3D 12 device (`OpenSharedHandle`, once per pool
//!    texture), and samples its two planes directly;
//! 4. anything else that needs the pixels (scopes, exports on the CPU, thumbnails) reads the
//!    picture back once ([`GpuSurface::download`]).
//!
//! It is on only when [`enable`] succeeded for the compositor's device: wgpu on Direct3D 12 with
//! the NV12 texture feature, on the same adapter as the decoders' Direct3D 11 device, and a test
//! picture shared end to end. `FILMCRAFT_GPU_FRAMES=0` turns it off (comparisons, diagnosis).
//!
//! Synchronisation is the event query (the copy finished on the GPU before the picture is handed
//! out, so Direct3D 12 reads finished data) plus first-in first-out reuse of the pool's textures
//! with a lag ([`REUSE_LAG`]): a texture freed by the frame caches is overwritten only after
//! several others, long after the compositor's last draw from it was submitted.

use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock, PoisonError};
use std::time::{Duration, Instant};

use filmcraft_frame::{Chroma, GpuPicture, GpuSurface, PixelData, VideoFrame};
use filmcraft_gpu::external::{Imported, Importer};
use windows::Win32::Foundation::{CloseHandle, GENERIC_ALL, HANDLE, LUID};
use windows::Win32::Graphics::Direct3D11::{
    D3D11_BIND_SHADER_RESOURCE, D3D11_BOX, D3D11_CPU_ACCESS_READ, D3D11_MAP_READ, D3D11_MAPPED_SUBRESOURCE, D3D11_QUERY_DESC, D3D11_QUERY_EVENT,
    D3D11_RESOURCE_MISC_SHARED, D3D11_RESOURCE_MISC_SHARED_NTHANDLE, D3D11_TEXTURE2D_DESC, D3D11_USAGE_DEFAULT, D3D11_USAGE_STAGING, ID3D11Device,
    ID3D11DeviceContext, ID3D11Query, ID3D11Texture2D,
};
use windows::Win32::Graphics::Direct3D12::{ID3D12Device, ID3D12Resource};
use windows::Win32::Graphics::Dxgi::Common::{DXGI_FORMAT, DXGI_FORMAT_NV12, DXGI_FORMAT_P010, DXGI_SAMPLE_DESC};
use windows::Win32::Graphics::Dxgi::{IDXGIDevice, IDXGIResource1};
use windows::core::{BOOL, Interface};

use crate::mediafoundation::{Device, Layout, err, planar};

/// GPU memory the pool may hold, in bytes (about 120 pictures at 2160p). Beyond it pictures are
/// read back as before.
const BUDGET: usize = 1536 << 20;
/// Free textures of a size kept back before one is reused (first in, first out).
const REUSE_LAG: usize = 6;
/// Free textures of a size kept at most (the rest are released).
const MAX_FREE: usize = 48;
/// Longest wait for a copy to finish on the GPU.
const COPY_TIMEOUT: Duration = Duration::from_secs(2);

static ENABLED: AtomicBool = AtomicBool::new(false);
/// Bytes of every pool texture alive (in use or free).
static HELD: AtomicUsize = AtomicUsize::new(0);
/// The adapter the compositor runs on: the decoders' device is made there (see [`Device`]).
static PREFERRED_ADAPTER: OnceLock<LUID> = OnceLock::new();

/// Whether decoders hand out GPU pictures.
pub(crate) fn enabled() -> bool {
    ENABLED.load(Ordering::Relaxed)
}

/// The compositor's adapter, if [`enable`] was called (the decoders' device is made on it).
pub(crate) fn preferred_adapter() -> Option<LUID> {
    PREFERRED_ADAPTER.get().copied()
}

/// One shared texture of the pool.
struct Slot {
    texture: ID3D11Texture2D,
    /// NT handle of the texture (closed on drop).
    handle: HANDLE,
    size: (u32, u32),
    format: DXGI_FORMAT,
    bytes: usize,
    /// The texture opened on a wgpu device, made once per device: keyed by [`device_key`], with
    /// the device kept alive so the key is not reused. (Every wgpu device of an adapter shares one
    /// `ID3D12Device`, and wgpu's own device ids repeat across instances; a texture of one wgpu
    /// device used on another panics inside wgpu.)
    imported: Mutex<Option<(usize, wgpu::Device, Imported)>>,
}

// SAFETY: a texture of the decoders' device, which has multithread protection on, and a kernel
// handle; neither is tied to a thread. `imported` is behind a mutex.
unsafe impl Send for Slot {}
// SAFETY: as above.
unsafe impl Sync for Slot {}

impl Drop for Slot {
    fn drop(&mut self) {
        // SAFETY: the handle was made by `CreateSharedHandle` for this slot and is closed once.
        let _ = unsafe { CloseHandle(self.handle) };
        HELD.fetch_sub(self.bytes, Ordering::Relaxed);
    }
}

type PoolKey = (u32, u32, i32);

fn free_list() -> &'static Mutex<HashMap<PoolKey, VecDeque<Slot>>> {
    static FREE: OnceLock<Mutex<HashMap<PoolKey, VecDeque<Slot>>>> = OnceLock::new();
    FREE.get_or_init(Default::default)
}

/// Bytes of a 4:2:0 two-plane picture.
fn picture_bytes(w: u32, h: u32, format: DXGI_FORMAT) -> usize {
    let bps = if format == DXGI_FORMAT_P010 { 2 } else { 1 };
    (w as usize).saturating_mul(h as usize).saturating_mul(3) / 2 * bps
}

/// A pool texture for a `w`×`h` picture: the oldest free one once [`REUSE_LAG`] are free, else a
/// new one while within [`BUDGET`], else the oldest free one. None: none can be had.
fn take(device: &ID3D11Device, w: u32, h: u32, format: DXGI_FORMAT) -> Option<Slot> {
    let key = (w, h, format.0);
    let bytes = picture_bytes(w, h, format);
    {
        let mut free = free_list().lock().unwrap_or_else(PoisonError::into_inner);
        let q = free.entry(key).or_default();
        if q.len() > REUSE_LAG || (HELD.load(Ordering::Relaxed).saturating_add(bytes) > BUDGET && !q.is_empty()) {
            return q.pop_front();
        }
    }
    if HELD.load(Ordering::Relaxed).saturating_add(bytes) > BUDGET {
        return None;
    }
    match new_slot(device, w, h, format) {
        Ok(s) => Some(s),
        Err(e) => {
            log::warn!("shared decoded-picture texture: {e}");
            None
        }
    }
}

fn give_back(slot: Slot) {
    let mut free = free_list().lock().unwrap_or_else(PoisonError::into_inner);
    let q = free.entry((slot.size.0, slot.size.1, slot.format.0)).or_default();
    q.push_back(slot);
    while q.len() > MAX_FREE {
        q.pop_front();
    }
}

fn new_slot(device: &ID3D11Device, w: u32, h: u32, format: DXGI_FORMAT) -> Result<Slot, String> {
    if w == 0 || h == 0 || !w.is_multiple_of(2) || !h.is_multiple_of(2) || w > 16384 || h > 16384 {
        return Err(format!("picture size {w}x{h}"));
    }
    let desc = D3D11_TEXTURE2D_DESC {
        Width: w,
        Height: h,
        MipLevels: 1,
        ArraySize: 1,
        Format: format,
        SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
        Usage: D3D11_USAGE_DEFAULT,
        BindFlags: D3D11_BIND_SHADER_RESOURCE.0 as u32,
        CPUAccessFlags: 0,
        MiscFlags: (D3D11_RESOURCE_MISC_SHARED.0 | D3D11_RESOURCE_MISC_SHARED_NTHANDLE.0) as u32,
    };
    let mut texture: Option<ID3D11Texture2D> = None;
    // SAFETY: a valid description and out pointer; no initial data.
    unsafe { device.CreateTexture2D(&desc, None, Some(&mut texture)) }.map_err(|e| err("ID3D11Device::CreateTexture2D (shared)", e))?;
    let texture = texture.ok_or("no shared texture")?;
    let resource: IDXGIResource1 = texture.cast().map_err(|e| err("IDXGIResource1", e))?;
    // SAFETY: a valid resource; default security, no name. The handle is ours (closed by `Slot`).
    let handle = unsafe { resource.CreateSharedHandle(None, GENERIC_ALL.0, None) }.map_err(|e| err("IDXGIResource1::CreateSharedHandle", e))?;
    let bytes = picture_bytes(w, h, format);
    HELD.fetch_add(bytes, Ordering::Relaxed);
    Ok(Slot { texture, handle, size: (w, h), format, bytes, imported: Mutex::new(None) })
}

/// A decoded picture in a pool texture: the frame's [`GpuSurface`].
#[derive(Debug)]
pub(crate) struct SharedPicture {
    slot: Option<Slot>,
    layout: Layout,
}

impl std::fmt::Debug for Slot {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "shared {}x{} texture (format {})", self.size.0, self.size.1, self.format.0)
    }
}

impl Drop for SharedPicture {
    fn drop(&mut self) {
        if let Some(s) = self.slot.take() {
            give_back(s);
        }
    }
}

impl SharedPicture {
    /// The frame for this picture (its planes in GPU memory).
    pub(crate) fn into_frame(self) -> VideoFrame {
        let (w, h) = self.slot.as_ref().map_or((0, 0), |s| s.size);
        let (bits, color, par) = (self.layout.bits, self.layout.color, self.layout.par);
        VideoFrame {
            width: w,
            height: h,
            data: PixelData::Gpu(GpuPicture::new(Arc::new(self), Chroma::C420, bits)),
            color,
            par,
            pts: filmcraft_time::Tick::ZERO,
        }
    }
}

impl GpuSurface for SharedPicture {
    fn download(&self) -> Option<PixelData> {
        let slot = self.slot.as_ref()?;
        match read_back(slot, &self.layout) {
            Ok(d) => Some(d),
            Err(e) => {
                log::warn!("reading a decoded picture back: {e}");
                None
            }
        }
    }

    fn as_any(&self) -> &dyn std::any::Any {
        self
    }

    fn byte_size(&self) -> usize {
        self.slot.as_ref().map_or(0, |s| s.bytes)
    }
}

/// The planes of a pool texture in system memory (through a staging texture, kept for the next
/// read-back of the same size).
fn read_back(slot: &Slot, layout: &Layout) -> Result<PixelData, String> {
    static STAGING: Mutex<Option<(PoolKey, ID3D11Texture2DSend)>> = Mutex::new(None);
    let dev = Device::shared()?;
    let (w, h) = slot.size;
    let key = (w, h, slot.format.0);
    let mut staging = STAGING.lock().unwrap_or_else(PoisonError::into_inner);
    if staging.as_ref().is_none_or(|(k, _)| *k != key) {
        let desc = D3D11_TEXTURE2D_DESC {
            Width: w,
            Height: h,
            MipLevels: 1,
            ArraySize: 1,
            Format: slot.format,
            SampleDesc: DXGI_SAMPLE_DESC { Count: 1, Quality: 0 },
            Usage: D3D11_USAGE_STAGING,
            BindFlags: 0,
            CPUAccessFlags: D3D11_CPU_ACCESS_READ.0 as u32,
            MiscFlags: 0,
        };
        let mut tex: Option<ID3D11Texture2D> = None;
        // SAFETY: a valid description and out pointer; no initial data.
        unsafe { dev.device.CreateTexture2D(&desc, None, Some(&mut tex)) }.map_err(|e| err("ID3D11Device::CreateTexture2D", e))?;
        *staging = Some((key, ID3D11Texture2DSend(tex.ok_or("no staging texture")?)));
    }
    let Some((_, ID3D11Texture2DSend(stage))) = staging.as_ref() else { return Err("no staging texture".into()) };
    // SAFETY: a valid device; the immediate context is always there.
    let context = unsafe { dev.device.GetImmediateContext() }.map_err(|e| err("ID3D11Device::GetImmediateContext", e))?;
    // SAFETY: both textures belong to the device of `context` and have the same size and format.
    unsafe { context.CopyResource(stage, &slot.texture) };
    let mut m = D3D11_MAPPED_SUBRESOURCE::default();
    // SAFETY: a staging texture with CPU read access, its only subresource, a valid out pointer;
    // unmapped below before anything else touches it (the staging mutex is held).
    unsafe { context.Map(stage, 0, D3D11_MAP_READ, 0, Some(&mut m)) }.map_err(|e| err("ID3D11DeviceContext::Map", e))?;
    let rows = h as usize;
    let pitch = m.RowPitch as usize;
    let len = pitch.checked_mul(rows.saturating_add(rows.div_ceil(2)));
    let l = Layout { crop: (0, 0, w, h), ..layout.clone() };
    let planes = match len {
        Some(len) if !m.pData.is_null() && pitch > 0 => {
            // SAFETY: Direct3D mapped the whole subresource (`rows` luma rows then `rows / 2`
            // chroma rows, `pitch` apart), readable until the `Unmap` below; the slice is not used
            // after it.
            let data = unsafe { std::slice::from_raw_parts(m.pData as *const u8, len) };
            planar(data, pitch, rows, &l).map(|f| f.data)
        }
        _ => Err("decoded picture is not mapped".to_string()),
    };
    // SAFETY: mapped above.
    unsafe { context.Unmap(stage, 0) };
    planes
}

/// A staging texture kept in a static.
struct ID3D11Texture2DSend(ID3D11Texture2D);
// SAFETY: a texture of the decoders' device (multithread protection on); used under a mutex.
unsafe impl Send for ID3D11Texture2DSend {}

/// A picture copied into a pool texture, waiting for its copy to finish on the GPU.
pub(crate) struct InFlight {
    picture: SharedPicture,
    query: ID3D11Query,
}

// SAFETY: the query and texture belong to the decoders' device (multithread protection on); the
// decoder owning an `InFlight` uses it from one thread at a time.
unsafe impl Send for InFlight {}

/// Copy the output rectangle of a decoded picture (`texture` subresource `sub`, laid out as `l`)
/// into a pool texture and start an event query after it. None: this picture cannot go that way
/// (odd rectangle, pool full or texture creation refused): read it back instead.
pub(crate) fn copy(
    device: &ID3D11Device,
    context: &ID3D11DeviceContext,
    texture: &ID3D11Texture2D,
    sub: u32,
    format: DXGI_FORMAT,
    l: &Layout,
) -> Option<InFlight> {
    let (cx, cy, w, h) = l.crop;
    // NV12 / P010 regions start and end on even luma samples
    if !(cx | cy | w | h).is_multiple_of(2) || (format != DXGI_FORMAT_NV12 && format != DXGI_FORMAT_P010) {
        return None;
    }
    let slot = take(device, w, h, format)?;
    let mut query: Option<ID3D11Query> = None;
    let desc = D3D11_QUERY_DESC { Query: D3D11_QUERY_EVENT, MiscFlags: 0 };
    // SAFETY: a valid description and out pointer.
    if let Err(e) = unsafe { device.CreateQuery(&desc, Some(&mut query)) } {
        log::warn!("{}", err("ID3D11Device::CreateQuery", e));
        give_back(slot);
        return None;
    }
    let Some(query) = query else {
        give_back(slot);
        return None;
    };
    let region = D3D11_BOX { left: cx, top: cy, front: 0, right: cx.saturating_add(w), bottom: cy.saturating_add(h), back: 1 };
    // SAFETY: both textures belong to the device of `context` and have the same format; `sub` is
    // the picture's subresource of the decoder texture; `region` lies inside it (the caller checked
    // the output rectangle against the texture) and fits the `w`×`h` destination at (0, 0).
    unsafe {
        context.CopySubresourceRegion(&slot.texture, 0, 0, 0, 0, texture, sub, Some(&region));
        context.End(&query);
    }
    Some(InFlight { picture: SharedPicture { slot: Some(slot), layout: l.clone() }, query })
}

impl InFlight {
    /// Wait (bounded) for the copy to finish; the picture as a frame.
    pub(crate) fn finish(self, context: &ID3D11DeviceContext) -> Result<VideoFrame, String> {
        let start = Instant::now();
        loop {
            let mut done = BOOL(0);
            // SAFETY: an event query of this context's device; its data is a BOOL, `done` is one
            // and outlives the call. Without D3D11_ASYNC_GETDATA_DONOTFLUSH the call flushes.
            let r = unsafe { context.GetData(&self.query, Some(&mut done as *mut BOOL as *mut std::ffi::c_void), std::mem::size_of::<BOOL>() as u32, 0) };
            match r {
                Ok(()) if done.as_bool() => return Ok(self.picture.into_frame()),
                Ok(()) => {}
                Err(e) => return Err(err("ID3D11DeviceContext::GetData", e)),
            }
            if start.elapsed() > COPY_TIMEOUT {
                return Err("the GPU did not finish copying a decoded picture".into());
            }
            std::thread::sleep(Duration::from_micros(100));
        }
    }
}

/// Opens [`SharedPicture`]s on a wgpu Direct3D 12 device.
pub struct D3d12Importer;

impl Importer for D3d12Importer {
    fn import(&self, device: &wgpu::Device, surface: &dyn GpuSurface) -> Option<Imported> {
        let pic = surface.as_any().downcast_ref::<SharedPicture>()?;
        let slot = pic.slot.as_ref()?;
        let key = device_key(device)?;
        let mut cache = slot.imported.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some((k, _, im)) = cache.as_ref()
            && *k == key
        {
            return Some(im.clone());
        }
        let raw = d3d12_device(device)?;
        match open(device, &raw, slot) {
            Ok(im) => {
                *cache = Some((key, device.clone(), im.clone()));
                Some(im)
            }
            Err(e) => {
                log::warn!("opening a decoded picture on the compositor's device: {e}");
                None
            }
        }
    }
}

/// What tells wgpu devices apart: the address of wgpu's own device object, unique while the
/// device is alive (None on another backend).
fn device_key(device: &wgpu::Device) -> Option<usize> {
    // SAFETY: only the address of the hal device is read; the guard is dropped at once.
    let hal = unsafe { device.as_hal::<wgpu::hal::api::Dx12>() }?;
    Some(&*hal as *const wgpu::hal::dx12::Device as usize)
}

/// wgpu's Direct3D 12 device (None on another backend).
fn d3d12_device(device: &wgpu::Device) -> Option<ID3D12Device> {
    // SAFETY: the device is only read (its raw interface cloned, a new reference); the guard is
    // dropped before anything else is done with the wgpu device.
    let hal = unsafe { device.as_hal::<wgpu::hal::api::Dx12>() }?;
    Some(hal.raw_device().clone())
}

/// The formats wgpu sees a pool texture as: (texture, luma view, chroma view, code scale, the
/// device features they need).
fn wgpu_formats(format: DXGI_FORMAT) -> Option<(wgpu::TextureFormat, wgpu::TextureFormat, wgpu::TextureFormat, f32, wgpu::Features)> {
    if format == DXGI_FORMAT_NV12 {
        Some((wgpu::TextureFormat::NV12, wgpu::TextureFormat::R8Unorm, wgpu::TextureFormat::Rg8Unorm, 255.0, wgpu::Features::TEXTURE_FORMAT_NV12))
    } else if format == DXGI_FORMAT_P010 {
        let need = wgpu::Features::TEXTURE_FORMAT_P010 | wgpu::Features::TEXTURE_FORMAT_16BIT_NORM;
        Some((wgpu::TextureFormat::P010, wgpu::TextureFormat::R16Unorm, wgpu::TextureFormat::Rg16Unorm, 65535.0 / 64.0, need))
    } else {
        None
    }
}

/// Open a pool texture on wgpu's Direct3D 12 device as a wgpu texture.
fn open(device: &wgpu::Device, raw: &ID3D12Device, slot: &Slot) -> Result<Imported, String> {
    let (format, luma, chroma, code_scale, need) = wgpu_formats(slot.format).ok_or("pixel format")?;
    if !device.features().contains(need) {
        return Err(format!("the device lacks {need:?}"));
    }
    let mut resource: Option<ID3D12Resource> = None;
    // SAFETY: a valid device; `slot.handle` is an NT handle of a shared texture made on the same
    // adapter (checked in `enable`), alive while the slot is; `resource` is a valid out pointer.
    unsafe { raw.OpenSharedHandle(slot.handle, &mut resource) }.map_err(|e| err("ID3D12Device::OpenSharedHandle", e))?;
    let resource = resource.ok_or("no Direct3D 12 resource")?;
    let size = wgpu::Extent3d { width: slot.size.0, height: slot.size.1, depth_or_array_layers: 1 };
    // SAFETY: `resource` is a 2-D, single-mip, single-sample texture of `size` whose DXGI format
    // is the one wgpu maps `format` to (NV12 / P010).
    let hal = unsafe { wgpu::hal::dx12::Device::texture_from_raw(resource, format, wgpu::TextureDimension::D2, size, 1, 1) };
    let desc = wgpu::TextureDescriptor {
        label: Some("hardware-decoded picture"),
        size,
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format,
        usage: wgpu::TextureUsages::TEXTURE_BINDING,
        view_formats: &[],
    };
    // (no error scope: scopes are per device, and one pushed here while another thread has one
    // open on the same device makes wgpu panic when they are popped; what wgpu validates here,
    // the format and its feature, was checked above)
    // SAFETY: `hal` was made on this device's Direct3D 12 device (`raw`) from a resource matching
    // `desc`, and holds initialised data (decoded pictures are written before they are handed
    // out); a just-opened shared resource is in the COMMON state, which is what
    // `UNINITIALIZED` maps to.
    let texture = unsafe { device.create_texture_from_hal::<wgpu::hal::api::Dx12>(hal, &desc, wgpu::TextureUses::UNINITIALIZED) };
    Ok(Imported { texture, luma, chroma, code_scale })
}

/// The adapter of a Direct3D 11 device.
fn adapter_luid(device: &ID3D11Device) -> Result<LUID, String> {
    let dxgi: IDXGIDevice = device.cast().map_err(|e| err("IDXGIDevice", e))?;
    // SAFETY: a valid device.
    let adapter = unsafe { dxgi.GetAdapter() }.map_err(|e| err("IDXGIDevice::GetAdapter", e))?;
    // SAFETY: a valid adapter.
    let desc = unsafe { adapter.GetDesc() }.map_err(|e| err("IDXGIAdapter::GetDesc", e))?;
    Ok(desc.AdapterLuid)
}

/// Hand hardware-decoded pictures to the compositor on `device` without reading them back
/// (Windows, wgpu on Direct3D 12). Call once the compositor's device exists and before media is
/// opened (the decoders' device is then made on the compositor's adapter). `Err` (why) leaves
/// decoding as it was: pictures read back into system memory.
pub fn enable(device: &wgpu::Device) -> Result<(), String> {
    if std::env::var_os("FILMCRAFT_GPU_FRAMES").is_some_and(|v| v == "0") {
        return Err("turned off (FILMCRAFT_GPU_FRAMES=0)".into());
    }
    let raw = d3d12_device(device).ok_or("the compositor does not run on Direct3D 12")?;
    if !device.features().contains(wgpu::Features::TEXTURE_FORMAT_NV12) {
        return Err("the compositor's device has no NV12 textures".into());
    }
    // SAFETY: a valid device; a plain value out.
    let luid = unsafe { raw.GetAdapterLuid() };
    let _ = PREFERRED_ADAPTER.set(luid);
    crate::mediafoundation::runtime()?;
    let dev = Device::shared()?;
    let ours = adapter_luid(&dev.device)?;
    if (ours.LowPart, ours.HighPart) != (luid.LowPart, luid.HighPart) {
        return Err("the decoders run on another graphics adapter than the compositor".into());
    }
    // a test picture all the way: a pool texture opened on the device and viewed by plane
    let slot = new_slot(&dev.device, 64, 64, DXGI_FORMAT_NV12)?;
    let im = open(device, &raw, &slot)?;
    let _y = im.texture.create_view(&wgpu::TextureViewDescriptor { format: Some(im.luma), aspect: wgpu::TextureAspect::Plane0, ..Default::default() });
    let _c = im.texture.create_view(&wgpu::TextureViewDescriptor { format: Some(im.chroma), aspect: wgpu::TextureAspect::Plane1, ..Default::default() });
    filmcraft_gpu::external::set_importer(Some(Arc::new(D3d12Importer)));
    ENABLED.store(true, Ordering::Relaxed);
    Ok(())
}

/// Stop handing out GPU pictures (new pictures are read back; those out there stay valid).
pub fn disable() {
    ENABLED.store(false, Ordering::Relaxed);
}

/// Test hook: hand out GPU pictures without a compositor (each is read back by its consumers).
#[doc(hidden)]
pub fn enable_without_compositor(on: bool) {
    ENABLED.store(on, Ordering::Relaxed);
}
