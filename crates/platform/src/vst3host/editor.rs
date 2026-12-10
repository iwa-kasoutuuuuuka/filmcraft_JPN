//! VST3 editor windows: a plug-in's own GUI (`IPlugView`) in a top-level window.
//!
//! Every editor lives on one process-wide **plug-in GUI thread** ("vst3-editors") that owns the
//! windows and runs their message loop. FilmCraft's UI talks to it through channels only
//! ([`Vst3Editor`] is `Send` and never blocks for long), so:
//!
//! - a plug-in GUI that stalls freezes its own window, not FilmCraft;
//! - all plug-in GUIs share one thread, as plug-in frameworks expect of a host's "UI thread";
//! - the headless app and the tests open editors too (no egui window needed).
//!
//! Each editor runs its own instance of the plug-in (component + controller, active, no audio):
//! edits made in the GUI (`IComponentHandler::beginEdit` / `performEdit` / `endEdit`) are reported
//! as [`EditorEvent`]s and handed to that instance's processor in a zero-sample block (the VST3
//! parameter flush), so the state it saves includes them. The host (the engine) turns the events
//! into undoable parameter changes and stores the state in the project; the instances that
//! process audio pick the values up like any other parameter change. Values changed elsewhere
//! (undo, keyframes, Effect Controls) are sent back with [`PluginEditor::set_param`].
//!
//! Containment as in the parent module: `// SAFETY:` on every `unsafe` block, the window procedure
//! and the `IPlugFrame` callback run under `catch_unwind`, plug-in sizes are clamped.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::ffi::{c_char, c_void};
use std::sync::atomic::{AtomicIsize, AtomicU64, Ordering};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender, TryRecvError};
use std::sync::{Arc, Mutex, OnceLock, PoisonError};
use std::time::Duration;

use filmcraft_audio_dsp::plugin::{EditorEvent, EditorRequest, MAX_EDITOR_EVENTS, PluginDescriptor, PluginEditor, PluginProcessor, ProcessConfig};
use vst3::Steinberg::Vst::IEditControllerTrait;
use vst3::Steinberg::*;
use vst3::{Class, ComPtr, ComRef, ComWrapper};
use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, RECT, WPARAM};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::WindowsAndMessaging::*;
use windows::core::{PCWSTR, w};

use super::{EditSink, Instance, Vst3Processor, guard, load_module, ok, tuid_of};
use crate::audio_plugins::vst3_binary;

/// How long opening an editor may take before the caller gives up (the plug-in GUI thread may
/// still finish or stay stuck; FilmCraft carries on).
const OPEN_TIMEOUT: Duration = Duration::from_secs(15);
/// Largest editor size accepted from a plug-in, in pixels.
const MAX_SIZE: i32 = 16384;
/// Size used when a plug-in reports none.
const DEFAULT_SIZE: (i32, i32) = (480, 320);
/// The `IPlugView` platform type of a Win32 window handle (`kPlatformTypeHWND`).
const HWND_TYPE: &[u8] = b"HWND\0";
/// The view name of the main editor (`ViewType::kEditor`).
const EDITOR_VIEW: &[u8] = b"editor\0";

/// A request to the plug-in GUI thread.
enum Req {
    Open {
        id: u64,
        desc: Box<PluginDescriptor>,
        title: String,
        state: Option<Vec<u8>>,
        params: Vec<(u32, f64)>,
        sample_rate: f32,
        events: Sender<EditorEvent>,
        reply: Sender<Result<(), String>>,
    },
    SetParam(u64, u32, f64),
    State(u64),
    Focus(u64),
    Close(u64),
}

/// What the GUI thread reports about open windows (tests and diagnostics).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EditorWindowInfo {
    pub title: String,
    /// The client area, in pixels.
    pub width: i32,
    pub height: i32,
}

fn window_infos() -> &'static Mutex<HashMap<u64, EditorWindowInfo>> {
    static W: OnceLock<Mutex<HashMap<u64, EditorWindowInfo>>> = OnceLock::new();
    W.get_or_init(Default::default)
}

/// The plug-in editor windows open now.
pub fn open_editor_windows() -> Vec<EditorWindowInfo> {
    let mut v: Vec<(u64, EditorWindowInfo)> = window_infos().lock().unwrap_or_else(PoisonError::into_inner).iter().map(|(k, v)| (*k, v.clone())).collect();
    v.sort_by_key(|(k, _)| *k);
    v.into_iter().map(|(_, i)| i).collect()
}

/// The channel to the plug-in GUI thread, started on first use (and again if it stopped).
fn gui_thread() -> Result<Sender<Req>, String> {
    static TX: OnceLock<Mutex<Option<Sender<Req>>>> = OnceLock::new();
    let mut g = TX.get_or_init(Default::default).lock().unwrap_or_else(PoisonError::into_inner);
    if let Some(tx) = g.as_ref() {
        return Ok(tx.clone());
    }
    let (tx, rx) = mpsc::channel::<Req>();
    std::thread::Builder::new()
        .name("vst3-editors".into())
        .spawn(move || {
            if std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| run(rx))).is_err() {
                log::error!("the plug-in editor thread stopped unexpectedly; open editors were closed");
            }
            window_infos().lock().unwrap_or_else(PoisonError::into_inner).clear();
        })
        .map_err(|e| format!("cannot start the plug-in editor thread: {e}"))?;
    *g = Some(tx.clone());
    Ok(tx)
}

/// An open editor, as seen from FilmCraft (any thread).
pub struct Vst3Editor {
    id: u64,
    tx: Sender<Req>,
    events: Receiver<EditorEvent>,
    finished: bool,
}

/// Open the editor of plug-in `desc` (see the module docs).
pub fn open(desc: &PluginDescriptor, request: EditorRequest<'_>) -> Result<Vst3Editor, String> {
    static NEXT: AtomicU64 = AtomicU64::new(1);
    let id = NEXT.fetch_add(1, Ordering::Relaxed);
    let tx = gui_thread()?;
    let (etx, erx) = mpsc::channel();
    let (rtx, rrx) = mpsc::channel();
    let req = Req::Open {
        id,
        desc: Box::new(desc.clone()),
        title: request.title.chars().take(256).collect(),
        state: request.state.map(<[u8]>::to_vec),
        params: request.params.to_vec(),
        sample_rate: request.sample_rate,
        events: etx,
        reply: rtx,
    };
    tx.send(req).map_err(|_| "the plug-in editor thread is not running".to_string())?;
    match rrx.recv_timeout(OPEN_TIMEOUT) {
        Ok(Ok(())) => Ok(Vst3Editor { id, tx, events: erx, finished: false }),
        Ok(Err(e)) => Err(e),
        Err(RecvTimeoutError::Timeout) => {
            let _ = tx.send(Req::Close(id));
            Err(format!("{} did not open its editor within {} s", desc.name, OPEN_TIMEOUT.as_secs()))
        }
        Err(RecvTimeoutError::Disconnected) => Err(format!("opening the editor of {} failed unexpectedly", desc.name)),
    }
}

impl PluginEditor for Vst3Editor {
    fn poll(&mut self) -> Vec<EditorEvent> {
        let mut out = Vec::new();
        while out.len() < MAX_EDITOR_EVENTS {
            match self.events.try_recv() {
                Ok(e) => {
                    self.finished |= matches!(e, EditorEvent::Closed | EditorEvent::Failed(_));
                    out.push(e);
                }
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => {
                    if !self.finished {
                        self.finished = true;
                        out.push(EditorEvent::Failed("the plug-in editor stopped".into()));
                    }
                    break;
                }
            }
        }
        out
    }
    fn set_param(&mut self, id: u32, normalized: f64) {
        if normalized.is_finite() {
            let _ = self.tx.send(Req::SetParam(self.id, id, normalized.clamp(0.0, 1.0)));
        }
    }
    fn request_state(&mut self) {
        let _ = self.tx.send(Req::State(self.id));
    }
    fn focus(&mut self) {
        let _ = self.tx.send(Req::Focus(self.id));
    }
    fn close(&mut self) {
        let _ = self.tx.send(Req::Close(self.id));
    }
}

impl Drop for Vst3Editor {
    fn drop(&mut self) {
        let _ = self.tx.send(Req::Close(self.id));
    }
}

// ------------------------------------------------------------------------------------------------
// The plug-in GUI thread
// ------------------------------------------------------------------------------------------------

/// `IPlugFrame`: the plug-in asks for a new size of its window.
struct PlugFrame {
    hwnd: AtomicIsize,
}

impl Class for PlugFrame {
    type Interfaces = (IPlugFrame,);
}

thread_local! {
    /// Window handle → (editor id, its view): the window procedure's lookup. Borrowed only
    /// briefly, never across a call into a plug-in.
    static WINDOWS: RefCell<HashMap<isize, (u64, ComPtr<IPlugView>)>> = RefCell::new(HashMap::new());
    /// Editors whose window the user closed (handled by the loop, outside the window procedure).
    static CLOSING: RefCell<Vec<u64>> = const { RefCell::new(Vec::new()) };
    /// Set while the host resizes a window on the plug-in's request (the plug-in is told the new
    /// size by `resizeView` itself, not again by `WM_SIZE`).
    static IN_RESIZE: Cell<bool> = const { Cell::new(false) };
}

fn hwnd_of(h: isize) -> HWND {
    HWND(h as *mut c_void)
}

fn clamp_rect(r: ViewRect) -> (i32, i32) {
    let w = r.right.saturating_sub(r.left);
    let h = r.bottom.saturating_sub(r.top);
    if w <= 0 || h <= 0 { DEFAULT_SIZE } else { (w.min(MAX_SIZE), h.min(MAX_SIZE)) }
}

/// The window style: resizable only when the view says it can be.
fn style(resizable: bool) -> WINDOW_STYLE {
    let s = WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX | WS_CLIPCHILDREN;
    if resizable { s | WS_THICKFRAME | WS_MAXIMIZEBOX } else { s }
}

/// The outer window size for a client size.
fn outer_size(client: (i32, i32), style: WINDOW_STYLE) -> (i32, i32) {
    let mut r = RECT { left: 0, top: 0, right: client.0, bottom: client.1 };
    // SAFETY: `r` is a valid, writable RECT.
    if unsafe { AdjustWindowRectEx(&mut r, style, false, WINDOW_EX_STYLE(0)) }.is_err() {
        return client;
    }
    (r.right.saturating_sub(r.left), r.bottom.saturating_sub(r.top))
}

fn client_size(hwnd: HWND) -> Option<(i32, i32)> {
    let mut r = RECT::default();
    // SAFETY: `hwnd` is a window of this thread; `r` is writable.
    unsafe { GetClientRect(hwnd, &mut r) }.ok()?;
    Some((r.right.saturating_sub(r.left), r.bottom.saturating_sub(r.top)))
}

fn note_size(id: u64, size: (i32, i32)) {
    if let Some(i) = window_infos().lock().unwrap_or_else(PoisonError::into_inner).get_mut(&id) {
        (i.width, i.height) = size;
    }
}

impl IPlugFrameTrait for PlugFrame {
    unsafe fn resizeView(&self, view: *mut IPlugView, new_size: *mut ViewRect) -> tresult {
        guard(|| {
            if view.is_null() || new_size.is_null() {
                return kInvalidArgument;
            }
            let h = self.hwnd.load(Ordering::Relaxed);
            if h == 0 {
                return kResultFalse;
            }
            let hwnd = hwnd_of(h);
            // SAFETY: non-null pointer from the plug-in, valid for the call.
            let size = clamp_rect(unsafe { *new_size });
            // SAFETY: plain window query on our own window.
            let st = WINDOW_STYLE(unsafe { GetWindowLongW(hwnd, GWL_STYLE) } as u32);
            let (ow, oh) = outer_size(size, st);
            IN_RESIZE.with(|f| f.set(true));
            // SAFETY: our window, on its own thread (the plug-in calls back on the GUI thread).
            let r = unsafe { SetWindowPos(hwnd, None, 0, 0, ow, oh, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE) };
            IN_RESIZE.with(|f| f.set(false));
            if r.is_err() {
                return kResultFalse;
            }
            let mut vr = ViewRect { left: 0, top: 0, right: size.0, bottom: size.1 };
            // SAFETY: `view` is the plug-in's live view (it is calling us about it); the rect is
            // ours for the call.
            if let Some(v) = unsafe { ComRef::from_raw(view) } {
                // SAFETY: as above: the plug-in's live view and a rect we own for the call.
                unsafe { v.onSize(&mut vr) };
            }
            if let Some(id) = WINDOWS.with(|w| w.try_borrow().ok().and_then(|m| m.get(&h).map(|e| e.0))) {
                note_size(id, size);
            }
            kResultOk
        })
    }
}

unsafe extern "system" fn wnd_proc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    let handled = std::panic::catch_unwind(|| {
        let h = hwnd.0 as isize;
        match msg {
            WM_CLOSE => {
                let id = WINDOWS.with(|w| w.try_borrow().ok().and_then(|m| m.get(&h).map(|e| e.0)));
                if let Some(id) = id {
                    CLOSING.with(|c| {
                        if let Ok(mut c) = c.try_borrow_mut() {
                            c.push(id);
                        }
                    });
                    // the loop tears the editor down (state saved first)
                    return Some(LRESULT(0));
                }
                None
            }
            WM_SIZE if !IN_RESIZE.with(Cell::get) => {
                let found = WINDOWS.with(|w| w.try_borrow().ok().and_then(|m| m.get(&h).map(|(id, v)| (*id, Clone::clone(v)))));
                if let (Some((id, view)), Some(size)) = (found, client_size(hwnd))
                    && size.0 > 0
                    && size.1 > 0
                {
                    let mut vr = ViewRect { left: 0, top: 0, right: size.0, bottom: size.1 };
                    // SAFETY: `view` is a live view attached to this window (AddRef'd clone).
                    unsafe { view.onSize(&mut vr) };
                    note_size(id, size);
                }
                Some(LRESULT(0))
            }
            _ => None,
        }
    });
    match handled {
        Ok(Some(r)) => r,
        // SAFETY: default processing of a message for our own window.
        _ => unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
    }
}

const CLASS_NAME: PCWSTR = w!("FilmCraftPluginEditor");

fn register_class() -> Result<(), String> {
    // SAFETY: the module handle of this executable.
    let inst = unsafe { GetModuleHandleW(None) }.map_err(|e| e.to_string())?;
    let wc = WNDCLASSEXW {
        cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
        style: CS_HREDRAW | CS_VREDRAW,
        lpfnWndProc: Some(wnd_proc),
        hInstance: inst.into(),
        // SAFETY: a system cursor.
        hCursor: unsafe { LoadCursorW(None, IDC_ARROW) }.unwrap_or_default(),
        lpszClassName: CLASS_NAME,
        ..Default::default()
    };
    // SAFETY: `wc` is fully initialised; the class name and procedure are 'static.
    if unsafe { RegisterClassExW(&wc) } == 0 {
        return Err("cannot register the plug-in editor window class".into());
    }
    Ok(())
}

/// One editor on the GUI thread.
struct Editor {
    proc: Vst3Processor,
    view: ComPtr<IPlugView>,
    _frame: ComWrapper<PlugFrame>,
    hwnd: isize,
    events: Sender<EditorEvent>,
    sink: Arc<Mutex<EditSink>>,
}

impl Editor {
    fn controller(&self) -> Option<&ComPtr<vst3::Steinberg::Vst::IEditController>> {
        self.proc.inst.controller.as_ref()
    }

    fn send_state(&mut self) {
        match self.proc.inst.save_state() {
            Ok(s) => {
                let _ = self.events.send(EditorEvent::State(s));
            }
            Err(e) => log::info!("plug-in editor: {e}"),
        }
    }

    /// Forward the controller's edits, hand them to the processor, re-read values after a
    /// restart request.
    fn pump(&mut self) {
        let (events, restart) = {
            let mut s = self.sink.lock().unwrap_or_else(PoisonError::into_inner);
            (std::mem::take(&mut s.events), std::mem::take(&mut s.restart))
        };
        for e in events {
            if let EditorEvent::PerformEdit(id, v) = e {
                self.proc.queue_param(id, v);
            }
            let _ = self.events.send(e);
        }
        if restart && let Some(c) = self.controller().cloned() {
            // the plug-in changed values as a whole (a preset): report every changed parameter
            let ids: Vec<(u32, f64)> = self.proc.values.iter().map(|(k, v)| (*k, *v)).collect();
            let mut changed = Vec::new();
            for (id, old) in ids {
                // SAFETY: plain controller query for a listed parameter.
                let v = unsafe { c.getParamNormalized(id) };
                if v.is_finite() && (v - old).abs() > 1e-9 {
                    changed.push((id, v.clamp(0.0, 1.0)));
                }
            }
            for (id, v) in changed {
                self.proc.queue_param(id, v);
                let _ = self.events.send(EditorEvent::PerformEdit(id, v));
            }
            self.proc.flush();
            self.send_state();
        }
        self.proc.flush();
    }

    /// Detach the view and destroy the window (the instance is dropped by the caller).
    fn teardown(self) {
        WINDOWS.with(|w| {
            if let Ok(mut m) = w.try_borrow_mut() {
                m.remove(&self.hwnd);
            }
        });
        // SAFETY: the VST3 detach order: forget the frame, `removed`, release the view (dropped
        // below), then destroy the window it was attached to; all on the GUI thread.
        unsafe {
            self.view.setFrame(std::ptr::null_mut());
            self.view.removed();
        }
        let hwnd = hwnd_of(self.hwnd);
        drop(self.view);
        // SAFETY: our window, destroyed on the thread that created it.
        let _ = unsafe { DestroyWindow(hwnd) };
        drop(self.proc);
    }
}

fn open_on_gui_thread(
    id: u64,
    desc: &PluginDescriptor,
    title: &str,
    state: Option<&[u8]>,
    params: &[(u32, f64)],
    sample_rate: f32,
    events: Sender<EditorEvent>,
) -> Result<Editor, String> {
    let bin = vst3_binary(&desc.path).ok_or_else(|| format!("{}: the plug-in file is gone", desc.path.display()))?;
    let m = load_module(&bin)?;
    let cid = tuid_of(&desc.uid, &m).ok_or_else(|| format!("{} no longer contains this plug-in", desc.path.display()))?;
    let inst = Instance::new(&m, &cid)?;
    inst.load_state(state)?;
    if inst.controller.is_none() {
        return Err(format!("{} has no editor window", desc.name));
    }
    let sink = Arc::new(Mutex::new(EditSink::default()));
    inst.set_edit_sink(sink.clone());
    let mut proc = Vst3Processor::new(inst, ProcessConfig { sample_rate, channels: 2, max_block: 1024 })?;
    for &(pid, v) in params {
        proc.set_param(pid, v);
    }
    proc.flush();
    // the GUI shows the project's values, not edits the plug-in reported while loading
    sink.lock().unwrap_or_else(PoisonError::into_inner).events.clear();
    let ctrl = proc.inst.controller.clone().ok_or_else(|| format!("{} has no editor window", desc.name))?;
    // SAFETY: the view name is a NUL-terminated literal; a non-null result is an owned reference.
    let raw = unsafe { ctrl.createView(EDITOR_VIEW.as_ptr() as *const c_char) };
    // SAFETY: as above.
    let view = unsafe { ComPtr::from_raw(raw) }.ok_or_else(|| format!("{} has no editor window", desc.name))?;
    // SAFETY: plain view query with a NUL-terminated literal.
    if !ok(unsafe { view.isPlatformTypeSupported(HWND_TYPE.as_ptr() as *const c_char) }) {
        return Err(format!("the editor of {} does not support Windows windows", desc.name));
    }
    let frame = ComWrapper::new(PlugFrame { hwnd: AtomicIsize::new(0) });
    let fptr = frame.as_com_ref::<IPlugFrame>().map(|r| r.as_ptr()).ok_or("plug frame")?;
    // SAFETY: `fptr` is our live frame, kept alive by the editor until `setFrame(null)`.
    unsafe { view.setFrame(fptr) };
    let mut vr = ViewRect { left: 0, top: 0, right: 0, bottom: 0 };
    // SAFETY: `vr` is writable for the call.
    let size = if ok(unsafe { view.getSize(&mut vr) }) { clamp_rect(vr) } else { DEFAULT_SIZE };
    // SAFETY: plain view query.
    let resizable = ok(unsafe { view.canResize() });
    let st = style(resizable);
    let (ow, oh) = outer_size(size, st);
    let wtitle: Vec<u16> = title.encode_utf16().chain(std::iter::once(0)).collect();
    // SAFETY: the class is registered on this thread; the title is NUL-terminated and outlives the
    // call.
    let hwnd =
        unsafe { CreateWindowExW(WINDOW_EX_STYLE(0), CLASS_NAME, PCWSTR(wtitle.as_ptr()), st, CW_USEDEFAULT, CW_USEDEFAULT, ow, oh, None, None, None, None) };
    let hwnd = match hwnd {
        Ok(h) => h,
        Err(e) => {
            // SAFETY: undo `setFrame` before the frame and view go.
            unsafe { view.setFrame(std::ptr::null_mut()) };
            return Err(format!("cannot create the editor window: {e}"));
        }
    };
    let h = hwnd.0 as isize;
    frame.hwnd.store(h, Ordering::Relaxed);
    WINDOWS.with(|w| {
        if let Ok(mut m) = w.try_borrow_mut() {
            m.insert(h, (id, Clone::clone(&view)));
        }
    });
    // SAFETY: `hwnd` is our live window; the type is a NUL-terminated literal.
    if !ok(unsafe { view.attached(hwnd.0, HWND_TYPE.as_ptr() as *const c_char) }) {
        let ed = Editor { proc, view, _frame: frame, hwnd: h, events, sink };
        // `removed` after a failed `attached` is harmless for plug-ins and keeps one teardown path
        ed.teardown();
        return Err(format!("the editor of {} could not be opened", desc.name));
    }
    // SAFETY: show and raise our own window.
    unsafe {
        let _ = ShowWindow(hwnd, SW_SHOWNORMAL);
        let _ = SetForegroundWindow(hwnd);
    }
    let shown = client_size(hwnd).unwrap_or(size);
    window_infos().lock().unwrap_or_else(PoisonError::into_inner).insert(id, EditorWindowInfo { title: title.to_string(), width: shown.0, height: shown.1 });
    Ok(Editor { proc, view, _frame: frame, hwnd: h, events, sink })
}

/// The GUI thread: requests, the message loop, the editors' edits.
fn run(rx: Receiver<Req>) {
    if let Err(e) = register_class() {
        log::error!("plug-in editors unavailable: {e}");
        // answer every open request with the error
        while let Ok(r) = rx.recv() {
            if let Req::Open { reply, .. } = r {
                let _ = reply.send(Err(e.clone()));
            }
        }
        return;
    }
    let mut editors: HashMap<u64, Editor> = HashMap::new();
    let close = |editors: &mut HashMap<u64, Editor>, id: u64| {
        if let Some(mut ed) = editors.remove(&id) {
            ed.pump();
            ed.send_state();
            let _ = ed.events.send(EditorEvent::Closed);
            window_infos().lock().unwrap_or_else(PoisonError::into_inner).remove(&id);
            ed.teardown();
        }
    };
    loop {
        // window messages (the plug-ins' child windows included)
        let mut msg = MSG::default();
        // SAFETY: `msg` is writable; messages of this thread's windows are dispatched to their
        // window procedures (ours and the plug-ins').
        while unsafe { PeekMessageW(&mut msg, None, 0, 0, PM_REMOVE) }.as_bool() {
            // SAFETY: a message just retrieved.
            unsafe {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }
        // windows the user closed
        for id in CLOSING.with(|c| c.try_borrow_mut().map(|mut c| std::mem::take(&mut *c)).unwrap_or_default()) {
            close(&mut editors, id);
        }
        // requests
        loop {
            let r = match rx.try_recv() {
                Ok(r) => r,
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => {
                    let ids: Vec<u64> = editors.keys().copied().collect();
                    for id in ids {
                        close(&mut editors, id);
                    }
                    return;
                }
            };
            match r {
                Req::Open { id, desc, title, state, params, sample_rate, events, reply } => {
                    let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                        open_on_gui_thread(id, &desc, &title, state.as_deref(), &params, sample_rate, events)
                    }))
                    .unwrap_or_else(|_| Err(format!("opening the editor of {} failed unexpectedly", desc.name)));
                    match r {
                        Ok(ed) => {
                            editors.insert(id, ed);
                            if reply.send(Ok(())).is_err() {
                                // the caller gave up waiting
                                close(&mut editors, id);
                            }
                        }
                        Err(e) => {
                            let _ = reply.send(Err(e));
                        }
                    }
                }
                Req::SetParam(id, pid, v) => {
                    if let Some(ed) = editors.get_mut(&id) {
                        ed.proc.set_param(pid, v);
                        ed.proc.flush();
                    }
                }
                Req::State(id) => {
                    if let Some(ed) = editors.get_mut(&id) {
                        ed.pump();
                        ed.send_state();
                    }
                }
                Req::Focus(id) => {
                    if let Some(ed) = editors.get(&id) {
                        let hwnd = hwnd_of(ed.hwnd);
                        // SAFETY: our own window.
                        unsafe {
                            let _ = ShowWindow(hwnd, SW_RESTORE);
                            let _ = SetForegroundWindow(hwnd);
                        }
                    }
                }
                Req::Close(id) => close(&mut editors, id),
            }
        }
        for ed in editors.values_mut() {
            ed.pump();
        }
        // sleep until a message arrives or for a short while (requests have no wake-up handle)
        // SAFETY: no handles; waits for input to this thread's queue.
        let _ = unsafe { MsgWaitForMultipleObjects(None, false, 10, QS_ALLINPUT) };
    }
}
