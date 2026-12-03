# ADR 0002: Audio plug-in hosting (VST3) in `crates/platform`

- **Status:** accepted (2026-10-20, approved by the project owner: "start plugin hosting", the
  owner decision ROADMAP.md "Where we are lacking" item 7 asked for). Amended 2026-12-02: editor
  windows, scanning in a helper process, and the out-of-process audio design (below).
- **Extends:** [ADR 0001](0001-platform-ffi.md) (the only crate allowed `unsafe`)

## Context

Professional editors rely on third-party audio plug-ins (reverbs, restoration, loudness, mastering
chains). Premiere hosts VST3 on every OS and Audio Units on macOS. Without plug-in hosting many
editors cannot use FilmCraft at all (ROADMAP: "Plugins and pro ecosystem ~0–10%").

A plug-in is native code in a shared library that speaks a C++ ABI (VST3: COM-style interfaces).
Hosting it needs FFI: loading the library, calling through virtual tables, handing it pointers to
our buffers and objects that it calls back. That is `unsafe` Rust, which the workspace forbids
everywhere except `crates/platform`.

### Licence and clean-room check

- **The VST 3 SDK is MIT-licensed.** Steinberg relicensed the VST 3 SDK, including the
  `pluginterfaces` headers the bindings are generated from, under the MIT licence with VST 3.8
  (2025). Checked against the licence text of `steinbergmedia/vst3_pluginterfaces` (`LICENSE.txt`:
  MIT, © Steinberg Media Technologies GmbH) and of the `coupler-rs/vst3_pluginterfaces` copy the
  bindings are generated from (MIT, © Steinberg Media Technologies GmbH, 2025). No GPL / dual
  licence and no proprietary SDK agreement is involved.
- **Bindings:** the [`vst3`](https://crates.io/crates/vst3) crate 0.3 (coupler-rs/vst3-rs,
  MIT OR Apache-2.0) and its only dependency `com-scrape-types` 0.1 (MIT OR Apache-2.0). Since 0.3
  the bindings are pre-generated Rust source shipped in the crate (`build = false`, no build
  script): no C/C++ toolchain, no libclang, no copy of the SDK at build time.
- **No SDK code is used.** We host plug-ins through the interface declarations only; the SDK's C++
  helper classes are not used or ported. The `gain` example of the `vst3` crate (MIT / Apache-2.0)
  is built only as a test fixture (see Testing); it is never linked into or shipped with FilmCraft.
- Dynamic loading uses the `windows` crate (already a dependency of `platform`, MIT OR Apache-2.0).

## Decision

Host audio plug-ins in `crates/platform` under the containment rules of ADR 0001, as a second
amendment of its scope rather than a new crate. A separate crate would duplicate the lint set,
the review rule and the "no other crate has `unsafe`" invariant for no gain; `platform` is already
L5, compiled per OS and excluded from the wasm check.

Layering:

| Layer | Crate | Part |
|---|---|---|
| L1 | `audio-dsp` | `plugin`: the format-neutral interface (`PluginHost`, `PluginProcessor`), the process-wide catalogue (`scan`, `find`, `instantiate`), and `PluginEffect`, a plug-in instance as an `AudioEffect` (pass-through when the plug-in is missing). Safe code, no FFI, wasm-clean. |
| L1 | `project` | plug-in effect definitions registered at run time (`register_plugin_effect`; Audio Effects ▸ VST3) and `EffectInstance::plugin` (`PluginRef`: format, class uid, name, vendor, base64 state), schema v13. |
| L3 | `render` | `audio_fx`: plug-in effect ids (`vst3.<uid>`) map to a `PluginEffect`; parameters `p<id>` (normalised, keyframable) are applied per block like built-in effects, for clip effects and track / submix / master inserts, in playback and export. |
| L4 | `engine` | `audioPlugins.scan` / `audioPlugins.list`; `effects.apply` and `mixer.addInsert` create the plug-in once (an error if it cannot load) and store its initial state. `audioPlugins.openEditor` / `closeEditor` / `editors` / `applyEditorEdit`: the plug-in's own window, its edits as undoable parameter changes and saved state. |
| L5 | `platform` | `audio_plugins` (safe: folders, bundle layout, class-id text, state container; tested on every OS), `plugin_scan` (safe: the scan helper protocol, the scan cache and block list) and `vst3host` (the FFI; Windows; `vst3host::editor`: editor windows). `register_audio_plugins()` registers the host at startup; `plugin_scan_helper()` answers the scan helper invocation in the executables' `main`. |

Containment rules (ADR 0001 rules 1–5 apply unchanged; in addition):

1. **FFI only in `vst3host`** (and later an `audiounit` module), with `#[allow(unsafe_code)]` on the
   module and a `// SAFETY:` comment on every `unsafe` block. The rest of the hosting code is safe.
2. **Safe public API returning `Result`.** Nothing outside `vst3host` sees a raw pointer, a COM type
   or an `unsafe fn`. The engine and renderer see `PluginHost` / `PluginProcessor` from
   `audio-dsp`.
3. **No panic crosses the FFI boundary.** Every host object the plug-in calls into (`IBStream`,
   `IParameterChanges`, `IParamValueQueue`, `IHostApplication`, `IComponentHandler`) runs its body
   under `catch_unwind` and answers `kInternalError`. Calls into the host are made from Rust code
   that returns `Result`, and the catalogue runs every host's `scan` / `instantiate` under
   `catch_unwind` too.
4. **Plug-in data is hostile.** Counts (classes, parameters, buses, channels), string buffers,
   state sizes and sample values a plug-in returns are clamped, length-checked and lossily
   decoded; non-finite output samples become 0; saved state is capped (64 MiB in a project) and a
   damaged blob is an error. Project files are hostile too: effect ids are validated, interned
   names are bounded, a missing plug-in passes audio through and its instance (with its state) is
   kept unchanged.
5. **Lifetime.** Plug-in modules are never unloaded (a plug-in may keep threads or callbacks
   alive); instance creation and destruction are serialised behind one lock; teardown follows the
   VST3 order (setProcessing(false), setActive(false), disconnect, terminate).

### The limit of in-process hosting

A plug-in that processes audio runs in FilmCraft's process. `catch_unwind` handles Rust panics
only: a plug-in that dereferences a bad pointer, overflows its stack or lets a C++ exception escape
terminates the process, and no in-process host can prevent that. What we do instead:

- nothing loads a plug-in until the user (or an agent) scans, or opens a project that uses one;
  startup never scans, so a broken plug-in cannot stop FilmCraft from starting;
- **the scan runs each plug-in in a helper process** (below), so the moment most broken plug-ins
  fail, their first load, cannot take FilmCraft down, and a plug-in that crashed or hung there is
  blocked: never loaded again until the user retries or the file changes;
- plug-in editor windows run on their own GUI thread, so a GUI that stalls freezes its window, not
  FilmCraft;
- Auto Save and crash recovery keep the user's work when a plug-in takes the process down.

### Scanning in a helper process (amendment, 2026-12-02)

`audioPlugins.scan` describes each plug-in file in a short-lived child process: **FilmCraft's own
executable** started with `--vst3-scan-helper` and the file in `FILMCRAFT_VST3_SCAN_BUNDLE`. Both
executables (`filmcraft`, `filmcraft-cli`) answer it first thing in `main`
(`filmcraft_platform::plugin_scan_helper()`), so no second executable ships. The helper turns off
Windows error dialogs (a crash ends it at once), loads and describes the plug-in exactly as the
in-process scan did, prints one line `FILMCRAFT-VST3-SCAN <json>` and exits. The parent
(`plugin_scan::run_scan_helper`):

- reads at most 8 MiB of output on a thread it never joins (a plug-in that leaves a child process
  holding the pipe cannot stall the scan), and parses the answer as hostile JSON (ids validated,
  texts and counts capped, values clamped);
- uses the answer whenever it is there, even if the helper then crashed while unloading;
- **blocks** the plug-in when the helper died without an answer (crash: the exit status is
  reported) or did not answer within 60 s (`FILMCRAFT_VST3_SCAN_TIMEOUT`; the helper is killed);
- falls back to describing in process (logged) only if the helper cannot be started at all.

Results and blocks are kept in a **scan cache** (`%LOCALAPPDATA%\FilmCraft\Plugins\vst3-scan-cache.json`,
`FILMCRAFT_VST3_SCAN_CACHE`), keyed by the plug-in binary's path, size and modification time:
unchanged plug-ins are not loaded again by later scans (scans get fast too), a blocked plug-in
stays blocked until `audioPlugins.scan {"retryBlocked": true}` or a new version of the file. The
file is written atomically and read as hostile input (32 MiB cap, bad entries dropped). Blocked
plug-ins appear in the scan's `blocked` list, the toast and the Events panel.

The helper is not a sandbox for audio: once a plug-in passed the scan, the instances that process
audio and the editor windows still run in FilmCraft's process (next section).

### Editor windows (amendment, 2026-12-02)

`audioPlugins.openEditor` (Effect Controls ▸ Custom Setup ▸ Edit…, the Audio Track Mixer's insert
menu ▸ Edit… or a double-click on the insert) opens the plug-in's own GUI (`IPlugView`, platform
type `HWND`) in a top-level window:

- **One plug-in GUI thread** (`vst3-editors`) owns every editor window and runs their message
  loop. FilmCraft's UI talks to it through channels; the `PluginEditor` handle is `Send` and no call
  blocks beyond opening (15 s at most). A GUI that hangs freezes its own window, not FilmCraft;
  all plug-in GUIs share the one thread, as frameworks expect of a host's UI thread; the headless
  app and tests open editors too.
- **The editor has its own instance** of the plug-in (component + controller, active, no audio).
  `IComponentHandler::beginEdit` / `performEdit` / `endEdit` from the GUI become `EditorEvent`s
  and are handed to that instance's processor in a zero-sample block (the VST3 parameter flush),
  so the state it saves includes them; `restartComponent` (a preset loaded in the GUI) reports
  every changed parameter and the new state.
- **The engine owns the meaning of the edits** (`audio_plugins::pump_editors`, every frame): one
  undo step per gesture (begin … end, through `Session::edit_merged`), values at the playhead
  (a keyframe when the clip parameter is animated, as Effect Controls does), and the plug-in's
  state saved in the effect when a gesture ends and when the window closes. The instances that
  process audio receive the values like any parameter change, so playback and export follow the
  editor. Values changed elsewhere (undo, Effect Controls, keyframes under the playhead) are sent
  to the window; a window whose effect is deleted or undone away closes.
- `IPlugFrame::resizeView` resizes the window (sizes clamped to 16384 px); the window is resizable
  only when the view says it can be. The window procedure and every host callback run under
  `catch_unwind`.

Known limits: the editor's instance does not see the audio, so meters and analysers inside a
plug-in GUI stay idle; content scaling (`IPlugViewContentScaleSupport`) is not negotiated yet
(the window follows the process's DPI awareness).

### Out-of-process audio: the design (amendment, 2026-12-02; not implemented)

The next step moves the instances that process audio out of FilmCraft's process. It needs its own
owner decision (a long-running helper and an IPC protocol become part of the product), so this
pass records the design:

- **Process:** the same executable, started as `--plugin-host <group>` (no second shipped
  binary). One host process per *sandbox group*: by default one per plug-in vendor, so a crash
  takes down that vendor's instances only; a setting runs each plug-in alone or everything in one
  process. The editor windows of a group's plug-ins live in that process too (the GUI and its
  processor are then one instance again, and meters work).
- **Control channel:** a pipe with length-prefixed, versioned messages (create / destroy instance,
  set up processing, parameters, state get / set, latency, editor open / close / edits),
  every message size and count bounded like project input.
- **Audio:** a shared-memory ring per instance (`CreateFileMapping`, later `shm_open`): for each
  block the host writes planar `f32` input, the parameter changes and the block length into a
  slot, signals the helper (an auto-reset event / futex), and waits for the slot to come back with
  the output. The wait has a deadline derived from the block length; a late block passes audio
  through (and is counted), so a stalled plug-in cannot stall playback.
- **Failure:** when a host process dies, its instances turn into pass-through stand-ins (the same
  path as a missing plug-in), the user is told which plug-in crashed, and FilmCraft restarts the
  group in the background, restoring every instance from the state last saved in the project.
  Export retries a crashed group once, then fails with the plug-in's name instead of exporting
  without it.
- **Cost:** one context switch per block per group; at 1024-sample blocks this is well under the
  audio deadline. Offline export can batch several blocks per round trip.

`PluginHost` / `PluginProcessor` / `PluginEditor` stay as they are: the out-of-process host is a
different implementation of the same traits, so the engine, renderer and UI do not change.

## Scope of this pass and next steps

Implemented (Windows): scanning the standard folders (`%CommonProgramFiles%\VST3`,
`%LOCALAPPDATA%\Programs\Common\VST3`, plus `FILMCRAFT_VST3_PATH`), bundles and single-file
modules; audio effects (`Audio Module Class`, instruments skipped) with one main input and output
bus (stereo, or the plug-in's own arrangement; side-chain buses inactive); 32-bit float
processing in blocks of up to 1024 samples; parameters (normalised values, automatable through
the normal keyframes); component + controller state saved in the project.

Implemented (2026-12-02, Windows): the plug-in's own editor window with its edits as undoable
parameter changes and its state saved in the project; scanning in a helper process with a scan
cache and a block list for plug-ins that crash or hang (above).

Next:

- out-of-process audio processing (design above);
- Audio Units on macOS (`audiounit` module behind the same `PluginHost` trait), VST3 on macOS and
  Linux (bundle entry points `bundleEntry` / `ModuleEntry`);
- per-plug-in latency compensation reported to the
  mixer, side-chain inputs, offline (`kOffline`) processing for export, `IMessage` /
  `IAttributeList` for plug-ins that message between processor and controller;
- `IPlugViewContentScaleSupport` (HiDPI editors), live meters in editors (comes with
  out-of-process hosting, where the GUI and the processor are one instance).

## Testing

- `audio-dsp`: the catalogue, `PluginEffect`, hostile ids / values / state with a stand-in host
  (`plugin::fake`), on every platform.
- `platform` (`audio_plugins`): folder walking, bundle layouts, class-id text form, state
  container; every platform.
- `engine` (`audio_plugins_tests`): scan, list, apply to clips and tracks, render, save and reopen,
  missing plug-ins and hostile parameters, with the stand-in host.
- `platform/tests/vst3_host.rs` (Windows): a real VST3 plug-in, `$FILMCRAFT_VST3_TEST_PLUGIN` or by
  default the `vst3` crate's `gain` example built from the registry copy into
  `target/fixtures/platform/vst3/` (skipped when it cannot be built); and FilmCraft's own test
  plug-in with an editor (`platform/tests/fixtures/vst3-test-editor`, adapted from that example,
  built offline into `target/fixtures`): scanning in the helper (the test binary itself), the cache,
  a plug-in that crashes or hangs while scanned (it is told to through its environment) being
  blocked and retried, and the editor window (open, the plug-in's resize request, a gesture from
  the GUI, state after the parameter flush, values from the host, reopening with state, close).
- `platform` (`plugin_scan`): the helper answer and cache formats against hostile input, every
  platform.
- `engine` (`audio_plugins_tests`): the editor flow with the stand-in editor (`plugin::fake`): one
  undo step per gesture, state saved, undo and Effect Controls changes sent to the window, track
  inserts, the window closing with its effect, hostile `applyEditorEdit` parameters.

## Consequences

- FilmCraft can use the VST3 effects users already own.
- The trust boundary grows: a plug-in can crash the process (above). Changes to `vst3host` get the
  same review as any FFI code (ADR 0001).
- Projects that use plug-ins depend on them being installed; without them they still open, play
  and export (the effect passes audio through and is kept as it was).
