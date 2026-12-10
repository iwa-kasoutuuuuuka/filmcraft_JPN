//! FilmCraft's VST3 test plug-in with an editor window (test fixture; never shipped).
//!
//! Adapted from the `gain` example of the `vst3` crate (coupler-rs/vst3-rs, MIT OR Apache-2.0).
//! A stereo gain (parameter 0, linear 0…1) whose component saves its gain as its state, and whose
//! controller has an editor view (`IPlugView`) that, when attached to the host's window:
//!
//! - creates a child window (a static text) in it,
//! - asks the host to resize it (`IPlugFrame::resizeView`, 360 × 220 from 320 × 200),
//! - plays a user gesture on the gain: `beginEdit(0)`, `performEdit(0, 0.25)`, `endEdit(0)`.
//!
//! Misbehaviour for the host's robustness tests, chosen by environment variables read when the
//! host asks for the factory: `FCTEST_VST3_CRASH=1` aborts the process, `FCTEST_VST3_HANG=1`
//! never returns.

#![allow(non_snake_case, clippy::missing_safety_doc)]

use std::cell::Cell;
use std::ffi::{CString, c_char, c_void};
use std::ptr;
use std::sync::atomic::{AtomicU64, Ordering};

use vst3::Steinberg::Vst::*;
use vst3::Steinberg::*;
use vst3::{Class, ComPtr, ComRef, ComWrapper, uid};
use windows::Win32::Foundation::HWND;
use windows::Win32::UI::WindowsAndMessaging::{CreateWindowExW, WINDOW_EX_STYLE, WS_CHILD, WS_VISIBLE};
use windows::core::w;

const NAME: &str = "FilmCraft Test Editor";
pub const EDIT_VALUE: f64 = 0.25;

fn copy_cstring(src: &str, dst: &mut [c_char]) {
    let c = CString::new(src).unwrap_or_default();
    for (s, d) in c.as_bytes_with_nul().iter().zip(dst.iter_mut()) {
        *d = *s as c_char;
    }
    if let Some(l) = dst.last_mut() {
        *l = 0;
    }
}

fn copy_wstring(src: &str, dst: &mut [TChar]) {
    let mut n = 0;
    for (s, d) in src.encode_utf16().zip(dst.iter_mut()) {
        *d = s as TChar;
        n += 1;
    }
    if let Some(d) = dst.get_mut(n) {
        *d = 0;
    }
}

unsafe fn read_gain(state: *mut IBStream) -> Option<f64> {
    let s = unsafe { ComRef::from_raw(state) }?;
    let mut b = [0u8; 8];
    let mut n = 0;
    if unsafe { s.read(b.as_mut_ptr() as *mut c_void, 8, &mut n) } != kResultOk || n != 8 {
        return None;
    }
    Some(f64::from_le_bytes(b))
}

struct Processor {
    gain: AtomicU64,
}

impl Class for Processor {
    type Interfaces = (IComponent, IAudioProcessor);
}

impl Processor {
    const CID: TUID = uid(0x46434544, 0x49544F52, 0x54455354, 0x00000001);
}

impl IPluginBaseTrait for Processor {
    unsafe fn initialize(&self, _context: *mut FUnknown) -> tresult {
        kResultOk
    }
    unsafe fn terminate(&self) -> tresult {
        kResultOk
    }
}

impl IComponentTrait for Processor {
    unsafe fn getControllerClassId(&self, class_id: *mut TUID) -> tresult {
        unsafe { *class_id = Controller::CID };
        kResultOk
    }
    unsafe fn setIoMode(&self, _mode: IoMode) -> tresult {
        kResultOk
    }
    unsafe fn getBusCount(&self, media_type: MediaType, _dir: BusDirection) -> i32 {
        if media_type == MediaTypes_::kAudio as MediaType { 1 } else { 0 }
    }
    unsafe fn getBusInfo(&self, media_type: MediaType, dir: BusDirection, index: i32, bus: *mut BusInfo) -> tresult {
        if media_type != MediaTypes_::kAudio as MediaType || index != 0 {
            return kInvalidArgument;
        }
        let bus = unsafe { &mut *bus };
        bus.mediaType = media_type;
        bus.direction = dir;
        bus.channelCount = 2;
        copy_wstring("Main", &mut bus.name);
        bus.busType = BusTypes_::kMain as BusType;
        bus.flags = BusInfo_::BusFlags_::kDefaultActive as u32;
        kResultOk
    }
    unsafe fn getRoutingInfo(&self, _i: *mut RoutingInfo, _o: *mut RoutingInfo) -> tresult {
        kNotImplemented
    }
    unsafe fn activateBus(&self, _t: MediaType, _d: BusDirection, _i: i32, _s: TBool) -> tresult {
        kResultOk
    }
    unsafe fn setActive(&self, _state: TBool) -> tresult {
        kResultOk
    }
    unsafe fn setState(&self, state: *mut IBStream) -> tresult {
        match unsafe { read_gain(state) } {
            Some(g) => {
                self.gain.store(g.to_bits(), Ordering::Relaxed);
                kResultOk
            }
            None => kResultFalse,
        }
    }
    unsafe fn getState(&self, state: *mut IBStream) -> tresult {
        let Some(s) = (unsafe { ComRef::from_raw(state) }) else { return kInvalidArgument };
        let mut b = f64::from_bits(self.gain.load(Ordering::Relaxed)).to_le_bytes();
        let mut n = 0;
        unsafe { s.write(b.as_mut_ptr() as *mut c_void, 8, &mut n) }
    }
}

impl IAudioProcessorTrait for Processor {
    unsafe fn setBusArrangements(&self, i: *mut SpeakerArrangement, ni: i32, o: *mut SpeakerArrangement, no: i32) -> tresult {
        if ni == 1 && no == 1 && unsafe { *i == SpeakerArr::kStereo && *o == SpeakerArr::kStereo } { kResultTrue } else { kResultFalse }
    }
    unsafe fn getBusArrangement(&self, _dir: BusDirection, index: i32, arr: *mut SpeakerArrangement) -> tresult {
        if index != 0 {
            return kInvalidArgument;
        }
        unsafe { *arr = SpeakerArr::kStereo };
        kResultOk
    }
    unsafe fn canProcessSampleSize(&self, size: i32) -> tresult {
        if size == SymbolicSampleSizes_::kSample32 as i32 { kResultOk } else { kNotImplemented }
    }
    unsafe fn getLatencySamples(&self) -> u32 {
        0
    }
    unsafe fn setupProcessing(&self, _setup: *mut ProcessSetup) -> tresult {
        kResultOk
    }
    unsafe fn setProcessing(&self, _state: TBool) -> tresult {
        kResultOk
    }
    unsafe fn process(&self, data: *mut ProcessData) -> tresult {
        let d = unsafe { &*data };
        if let Some(changes) = unsafe { ComRef::from_raw(d.inputParameterChanges) } {
            for i in 0..unsafe { changes.getParameterCount() } {
                if let Some(q) = unsafe { ComRef::from_raw(changes.getParameterData(i)) } {
                    let (mut off, mut v) = (0, 0.0);
                    if unsafe { q.getParameterId() } == 0 && unsafe { q.getPoint(q.getPointCount() - 1, &mut off, &mut v) } == kResultOk {
                        self.gain.store(v.to_bits(), Ordering::Relaxed);
                    }
                }
            }
        }
        let n = d.numSamples as usize;
        if n == 0 || d.numInputs != 1 || d.numOutputs != 1 {
            return kResultOk;
        }
        let g = f64::from_bits(self.gain.load(Ordering::Relaxed)) as f32;
        let (ib, ob) = unsafe { (&*d.inputs, &*d.outputs) };
        if ib.numChannels != 2 || ob.numChannels != 2 {
            return kResultOk;
        }
        for c in 0..2 {
            let (i, o) = unsafe { (*ib.__field0.channelBuffers32.add(c), *ob.__field0.channelBuffers32.add(c)) };
            let (i, o) = unsafe { (std::slice::from_raw_parts(i, n), std::slice::from_raw_parts_mut(o, n)) };
            for (o, i) in o.iter_mut().zip(i) {
                *o = g * *i;
            }
        }
        kResultOk
    }
    unsafe fn getTailSamples(&self) -> u32 {
        0
    }
}

struct Controller {
    gain: Cell<f64>,
    handler: Cell<Option<ComPtr<IComponentHandler>>>,
}

impl Class for Controller {
    type Interfaces = (IEditController,);
}

impl Controller {
    const CID: TUID = uid(0x46434544, 0x49544F52, 0x54455354, 0x00000002);
}

impl IPluginBaseTrait for Controller {
    unsafe fn initialize(&self, _context: *mut FUnknown) -> tresult {
        kResultOk
    }
    unsafe fn terminate(&self) -> tresult {
        self.handler.set(None);
        kResultOk
    }
}

impl IEditControllerTrait for Controller {
    unsafe fn setComponentState(&self, state: *mut IBStream) -> tresult {
        if let Some(g) = unsafe { read_gain(state) } {
            self.gain.set(g);
        }
        kResultOk
    }
    unsafe fn setState(&self, _state: *mut IBStream) -> tresult {
        kResultOk
    }
    unsafe fn getState(&self, _state: *mut IBStream) -> tresult {
        kResultOk
    }
    unsafe fn getParameterCount(&self) -> i32 {
        1
    }
    unsafe fn getParameterInfo(&self, index: i32, info: *mut ParameterInfo) -> tresult {
        if index != 0 {
            return kInvalidArgument;
        }
        let info = unsafe { &mut *info };
        info.id = 0;
        copy_wstring("Gain", &mut info.title);
        copy_wstring("Gain", &mut info.shortTitle);
        copy_wstring("", &mut info.units);
        info.stepCount = 0;
        info.defaultNormalizedValue = 1.0;
        info.unitId = 0;
        info.flags = ParameterInfo_::ParameterFlags_::kCanAutomate as i32;
        kResultOk
    }
    unsafe fn getParamStringByValue(&self, _id: u32, v: f64, s: *mut String128) -> tresult {
        copy_wstring(&format!("{v:.2}"), unsafe { &mut *s });
        kResultOk
    }
    unsafe fn getParamValueByString(&self, _id: u32, _s: *mut TChar, _v: *mut f64) -> tresult {
        kNotImplemented
    }
    unsafe fn normalizedParamToPlain(&self, _id: u32, v: f64) -> f64 {
        v
    }
    unsafe fn plainParamToNormalized(&self, _id: u32, v: f64) -> f64 {
        v
    }
    unsafe fn getParamNormalized(&self, id: u32) -> f64 {
        if id == 0 { self.gain.get() } else { 0.0 }
    }
    unsafe fn setParamNormalized(&self, id: u32, v: f64) -> tresult {
        if id != 0 {
            return kInvalidArgument;
        }
        self.gain.set(v);
        kResultOk
    }
    unsafe fn setComponentHandler(&self, handler: *mut IComponentHandler) -> tresult {
        self.handler.set(unsafe { ComRef::from_raw(handler) }.map(|h| h.to_com_ptr()));
        kResultOk
    }
    unsafe fn createView(&self, _name: *const c_char) -> *mut IPlugView {
        let h = self.handler.take();
        self.handler.set(h.clone());
        let view = ComWrapper::new(View { handler: h, frame: Cell::new(None), me: Cell::new(ptr::null_mut()) });
        let Some(p) = view.to_com_ptr::<IPlugView>() else { return ptr::null_mut() };
        view.me.set(p.as_ptr());
        p.into_raw()
    }
}

struct View {
    handler: Option<ComPtr<IComponentHandler>>,
    frame: Cell<Option<ComPtr<IPlugFrame>>>,
    /// This view's own interface pointer (not owned), for `resizeView`.
    me: Cell<*mut IPlugView>,
}

impl Class for View {
    type Interfaces = (IPlugView,);
}

impl IPlugViewTrait for View {
    unsafe fn isPlatformTypeSupported(&self, t: FIDString) -> tresult {
        let t = unsafe { std::ffi::CStr::from_ptr(t) };
        if t.to_bytes() == b"HWND" { kResultTrue } else { kResultFalse }
    }
    unsafe fn attached(&self, parent: *mut c_void, _t: FIDString) -> tresult {
        if parent.is_null() {
            return kInvalidArgument;
        }
        let _ = unsafe {
            CreateWindowExW(WINDOW_EX_STYLE(0), w!("STATIC"), w!("FilmCraft Test Editor"), WS_CHILD | WS_VISIBLE, 10, 10, 300, 24, Some(HWND(parent)), None, None, None)
        };
        let f = self.frame.take();
        if let Some(f) = &f {
            let mut r = ViewRect { left: 0, top: 0, right: 360, bottom: 220 };
            unsafe { f.resizeView(self.me.get(), &mut r) };
        }
        self.frame.set(f);
        if let Some(h) = &self.handler {
            unsafe {
                h.beginEdit(0);
                h.performEdit(0, EDIT_VALUE);
                h.endEdit(0);
            }
        }
        kResultOk
    }
    unsafe fn removed(&self) -> tresult {
        kResultOk
    }
    unsafe fn onWheel(&self, _d: f32) -> tresult {
        kResultFalse
    }
    unsafe fn onKeyDown(&self, _k: char16, _c: int16, _m: int16) -> tresult {
        kResultFalse
    }
    unsafe fn onKeyUp(&self, _k: char16, _c: int16, _m: int16) -> tresult {
        kResultFalse
    }
    unsafe fn getSize(&self, size: *mut ViewRect) -> tresult {
        unsafe { *size = ViewRect { left: 0, top: 0, right: 320, bottom: 200 } };
        kResultOk
    }
    unsafe fn onSize(&self, _size: *mut ViewRect) -> tresult {
        kResultOk
    }
    unsafe fn onFocus(&self, _state: TBool) -> tresult {
        kResultOk
    }
    unsafe fn setFrame(&self, frame: *mut IPlugFrame) -> tresult {
        self.frame.set(unsafe { ComRef::from_raw(frame) }.map(|f| f.to_com_ptr()));
        kResultOk
    }
    unsafe fn canResize(&self) -> tresult {
        kResultTrue
    }
    unsafe fn checkSizeConstraint(&self, _rect: *mut ViewRect) -> tresult {
        kResultOk
    }
}

struct Factory;

impl Class for Factory {
    type Interfaces = (IPluginFactory,);
}

impl IPluginFactoryTrait for Factory {
    unsafe fn getFactoryInfo(&self, info: *mut PFactoryInfo) -> tresult {
        let info = unsafe { &mut *info };
        copy_cstring("FilmCraft tests", &mut info.vendor);
        copy_cstring("", &mut info.url);
        copy_cstring("", &mut info.email);
        info.flags = PFactoryInfo_::FactoryFlags_::kUnicode as int32;
        kResultOk
    }
    unsafe fn countClasses(&self) -> i32 {
        2
    }
    unsafe fn getClassInfo(&self, index: i32, info: *mut PClassInfo) -> tresult {
        let info = unsafe { &mut *info };
        let (cid, cat) = match index {
            0 => (Processor::CID, "Audio Module Class"),
            1 => (Controller::CID, "Component Controller Class"),
            _ => return kInvalidArgument,
        };
        info.cid = cid;
        info.cardinality = PClassInfo_::ClassCardinality_::kManyInstances as int32;
        copy_cstring(cat, &mut info.category);
        copy_cstring(NAME, &mut info.name);
        kResultOk
    }
    unsafe fn createInstance(&self, cid: FIDString, iid: FIDString, obj: *mut *mut c_void) -> tresult {
        let unknown = match unsafe { *(cid as *const TUID) } {
            Processor::CID => ComWrapper::new(Processor { gain: AtomicU64::new(1.0f64.to_bits()) }).to_com_ptr::<FUnknown>(),
            Controller::CID => ComWrapper::new(Controller { gain: Cell::new(1.0), handler: Cell::new(None) }).to_com_ptr::<FUnknown>(),
            _ => None,
        };
        match unknown {
            Some(u) => {
                let p = u.as_ptr();
                unsafe { ((*(*p).vtbl).queryInterface)(p, iid as *mut TUID, obj) }
            }
            None => kInvalidArgument,
        }
    }
}

#[unsafe(no_mangle)]
extern "system" fn InitDll() -> bool {
    true
}

#[unsafe(no_mangle)]
extern "system" fn ExitDll() -> bool {
    true
}

#[unsafe(no_mangle)]
extern "system" fn GetPluginFactory() -> *mut IPluginFactory {
    if std::env::var_os("FCTEST_VST3_CRASH").is_some_and(|v| v == "1") {
        std::process::abort();
    }
    if std::env::var_os("FCTEST_VST3_HANG").is_some_and(|v| v == "1") {
        loop {
            std::thread::sleep(std::time::Duration::from_secs(1));
        }
    }
    ComWrapper::new(Factory).to_com_ptr::<IPluginFactory>().map_or(ptr::null_mut(), |p| p.into_raw())
}
