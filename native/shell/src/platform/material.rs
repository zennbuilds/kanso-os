//! Receipt-verified native compositor glass material protocol FFI wrapper.

use crate::platform::hyprland::HyprlandClient;
use glib::translate::ToGlibPtr;
use gtk4::prelude::*;
use libloading::Library;
use sha2::{Digest, Sha256};
use std::cell::RefCell;
use std::collections::HashMap;
use std::env;
use std::ffi::c_void;
use std::fmt;
use std::fs;
use std::os::raw::{c_int, c_uint};
use std::path::{Path, PathBuf};
use std::rc::Rc;

pub const MATERIAL_SLOT_LIMIT: usize = 16;
const CLIENT_LIB_NAME: &str = "libnative-material-client.so";
const RECEIPT_FILE_NAME: &str = "build.json";

/// Errors from native material receipt verification or dynamic loading.
#[derive(Debug)]
pub enum MaterialError {
    InvalidBuildDir,
    ReceiptRead(std::io::Error),
    ReceiptJson(serde_json::Error),
    InvalidReceipt(&'static str),
    LibraryIsSymlink(PathBuf),
    LibraryRead(std::io::Error),
    HashMismatch { expected: String, actual: String },
    Load(libloading::Error),
}

impl fmt::Display for MaterialError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidBuildDir => write!(f, "Native material build directory is missing"),
            Self::ReceiptRead(e) => write!(f, "Failed to read build.json receipt: {e}"),
            Self::ReceiptJson(e) => write!(f, "Invalid build.json receipt JSON: {e}"),
            Self::InvalidReceipt(msg) => write!(f, "Invalid build.json receipt: {msg}"),
            Self::LibraryIsSymlink(p) => {
                write!(f, "Refusing to load symlinked material library: {}", p.display())
            }
            Self::LibraryRead(e) => write!(f, "Failed to read material client library: {e}"),
            Self::HashMismatch { expected, actual } => {
                write!(f, "Material library SHA-256 mismatch: expected {expected}, got {actual}")
            }
            Self::Load(e) => write!(f, "Failed to load native material library: {e}"),
        }
    }
}

impl std::error::Error for MaterialError {}

/// Parameters passed to `libnative-material-client.so` for a shell surface.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MaterialParams {
    pub radius: u32,
    pub lensing: u32,
    pub diffusion: u32,
    pub highlights: u32,
    pub adaptive_ink: bool,
    pub prepare: bool,
    pub motion: bool,
    pub follow_session: bool,
}

impl Default for MaterialParams {
    fn default() -> Self {
        Self::shell_popup()
    }
}

impl MaterialParams {
    pub fn shell_bar(square_corners: bool) -> Self {
        Self {
            radius: if square_corners { 0 } else { 24 },
            lensing: 24,
            diffusion: 9,
            highlights: 80,
            adaptive_ink: true,
            prepare: true,
            motion: true,
            follow_session: true,
        }
    }

    pub fn shell_popup() -> Self {
        Self {
            radius: 24,
            lensing: 24,
            diffusion: 9,
            highlights: 80,
            adaptive_ink: true,
            prepare: true,
            motion: true,
            follow_session: true,
        }
    }
}

/// Check whether Hyprland currently advertises an active, non-retiring `native_material_v1` renderer.
pub fn material_available(hypr: Option<&HyprlandClient>) -> bool {
    let sig_set = env::var("HYPRLAND_INSTANCE_SIGNATURE")
        .ok()
        .is_some_and(|s| !s.is_empty());
    if !sig_set {
        return false;
    }
    let Some(client) = hypr else {
        return false;
    };
    client
        .material_status()
        .map(|s| s.is_session_active())
        .unwrap_or(false)
}

/// Determine whether native compositor glass attachment is enabled for this surface style and session.
pub fn native_material_enabled(
    style: &str,
    translucent: bool,
    follow_session: bool,
    hypr: Option<&HyprlandClient>,
) -> bool {
    let env_val = env::var("KANSO_NATIVE_GLASS").ok();
    native_material_enabled_with(style, translucent, follow_session, env_val.as_deref(), || {
        material_available(hypr)
    })
}

/// Pure testable decision helper for `native_material_enabled`.
pub fn native_material_enabled_with<F>(
    style: &str,
    translucent: bool,
    follow_session: bool,
    kanso_native_glass: Option<&str>,
    session_active: F,
) -> bool
where
    F: FnOnce() -> bool,
{
    if style != "glass" || !translucent {
        return false;
    }
    match kanso_native_glass {
        Some("1") => true,
        Some(_) => false,
        None => follow_session && session_active(),
    }
}

/// Verify `libnative-material-client.so` in `build_dir` against `build.json` SHA-256 receipt.
pub fn verify_client_library(build_dir: &Path) -> Result<PathBuf, MaterialError> {
    if !build_dir.is_dir() {
        return Err(MaterialError::InvalidBuildDir);
    }
    let receipt_path = build_dir.join(RECEIPT_FILE_NAME);
    let receipt_raw = fs::read_to_string(&receipt_path).map_err(MaterialError::ReceiptRead)?;
    let receipt: serde_json::Value =
        serde_json::from_str(&receipt_raw).map_err(MaterialError::ReceiptJson)?;
    let files = receipt
        .as_object()
        .and_then(|obj| obj.get("files"))
        .and_then(|v| v.as_object())
        .ok_or(MaterialError::InvalidReceipt("missing files map"))?;
    let expected_hash = files
        .get(CLIENT_LIB_NAME)
        .and_then(|v| v.as_str())
        .ok_or(MaterialError::InvalidReceipt("missing library hash"))?;

    let lib_path = build_dir.join(CLIENT_LIB_NAME);
    let meta = fs::symlink_metadata(&lib_path).map_err(MaterialError::LibraryRead)?;
    if meta.file_type().is_symlink() {
        return Err(MaterialError::LibraryIsSymlink(lib_path));
    }
    if !meta.is_file() {
        return Err(MaterialError::InvalidReceipt("library is not a regular file"));
    }

    let bytes = fs::read(&lib_path).map_err(MaterialError::LibraryRead)?;
    let actual_hash = format!("{:x}", Sha256::digest(&bytes));
    if !actual_hash.eq_ignore_ascii_case(expected_hash) {
        return Err(MaterialError::HashMismatch {
            expected: expected_hash.to_string(),
            actual: actual_hash,
        });
    }

    lib_path.canonicalize().map_err(MaterialError::LibraryRead)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SlotState {
    Active,
    Closing,
}

type EvictCallback = Box<dyn FnOnce()>;

struct SlotEntry {
    state: SlotState,
    seq: u64,
    evict_cb: Option<EvictCallback>,
}

/// Bounded 16-slot tracker preventing material slot exhaustion during rapid popup open/close animations.
pub struct SlotTracker {
    capacity: usize,
    next_seq: u64,
    slots: HashMap<usize, SlotEntry>,
}

impl Default for SlotTracker {
    fn default() -> Self {
        Self::new(MATERIAL_SLOT_LIMIT)
    }
}

impl SlotTracker {
    pub fn new(capacity: usize) -> Self {
        Self {
            capacity,
            next_seq: 1,
            slots: HashMap::new(),
        }
    }

    pub fn used(&self) -> usize {
        self.slots.len()
    }

    pub fn active_count(&self) -> usize {
        self.slots
            .values()
            .filter(|e| e.state == SlotState::Active)
            .count()
    }

    pub fn closing_count(&self) -> usize {
        self.slots
            .values()
            .filter(|e| e.state == SlotState::Closing)
            .count()
    }

    pub fn capacity(&self) -> usize {
        self.capacity
    }

    pub fn contains(&self, id: usize) -> bool {
        self.slots.contains_key(&id)
    }

    /// Reserve a slot for `id`, evicting the oldest `Closing` surface(s) if at capacity.
    /// Returns `(reserved, evicted_callbacks)` so callers drop any `RefMut` borrow before
    /// running re-entrant window teardown callbacks.
    pub fn reserve_or_evict(&mut self, id: usize) -> (bool, Vec<EvictCallback>) {
        if self.slots.contains_key(&id) {
            return (true, Vec::new());
        }
        let mut evicted_callbacks = Vec::new();
        while self.slots.len() >= self.capacity {
            let (evicted, cb) = self.pop_oldest_closing();
            if !evicted {
                return (false, evicted_callbacks);
            }
            if let Some(func) = cb {
                evicted_callbacks.push(func);
            }
        }
        let seq = self.next_seq;
        self.next_seq += 1;
        self.slots.insert(
            id,
            SlotEntry {
                state: SlotState::Active,
                seq,
                evict_cb: None,
            },
        );
        (true, evicted_callbacks)
    }

    /// Mark an attached window as closing (animating out) with an optional immediate-destroy callback.
    pub fn mark_closing(&mut self, id: usize, evict_cb: Option<EvictCallback>) {
        if let Some(entry) = self.slots.get_mut(&id) {
            entry.state = SlotState::Closing;
            entry.evict_cb = evict_cb;
        }
    }

    /// Release a slot after the underlying `GtkWindow` is destroyed.
    pub fn release(&mut self, id: usize) -> bool {
        self.slots.remove(&id).is_some()
    }

    /// Pop the oldest closing slot and return `(evicted, optional_callback)` without invoking it.
    pub fn pop_oldest_closing(&mut self) -> (bool, Option<EvictCallback>) {
        let oldest_id = self
            .slots
            .iter()
            .filter(|(_, entry)| entry.state == SlotState::Closing)
            .min_by_key(|(_, entry)| entry.seq)
            .map(|(id, _)| *id);

        if let Some(id) = oldest_id
            && let Some(entry) = self.slots.remove(&id)
        {
            return (true, entry.evict_cb);
        }
        (false, None)
    }

    /// Evict the oldest closing surface and run its callback immediately.
    pub fn evict_oldest_closing(&mut self) -> bool {
        let (evicted, cb) = self.pop_oldest_closing();
        if let Some(func) = cb {
            func();
        }
        evicted
    }
}

type AttachFn = unsafe extern "C" fn(*mut c_void, c_uint, c_uint, c_uint, c_uint) -> c_int;
type FlagFn = unsafe extern "C" fn(*mut c_void, c_int) -> c_int;

struct LoadedSymbols {
    _library: Library,
    attach: AttachFn,
    foreground: Option<FlagFn>,
    prepare: Option<FlagFn>,
    motion: Option<FlagFn>,
}

impl LoadedSymbols {
    fn load(verified_path: &Path) -> Result<Self, MaterialError> {
        let library = unsafe { Library::new(verified_path) }.map_err(MaterialError::Load)?;
        let attach = unsafe {
            let sym = library
                .get::<AttachFn>(b"native_glass_attach\0")
                .map_err(MaterialError::Load)?;
            *sym
        };
        let foreground = unsafe {
            library
                .get::<FlagFn>(b"native_glass_foreground\0")
                .ok()
                .map(|s| *s)
        };
        let prepare = unsafe {
            library
                .get::<FlagFn>(b"native_glass_prepare\0")
                .ok()
                .map(|s| *s)
        };
        let motion = unsafe {
            library
                .get::<FlagFn>(b"native_glass_motion\0")
                .ok()
                .map(|s| *s)
        };

        Ok(Self {
            _library: library,
            attach,
            foreground,
            prepare,
            motion,
        })
    }
}

/// Receipt-verified native glass material client managing up to 16 GTK windows.
pub struct MaterialClient {
    build_dir: PathBuf,
    symbols: RefCell<Option<LoadedSymbols>>,
    slots: Rc<RefCell<SlotTracker>>,
}

impl MaterialClient {
    pub fn new(build_dir: PathBuf) -> Self {
        Self {
            build_dir,
            symbols: RefCell::new(None),
            slots: Rc::new(RefCell::new(SlotTracker::default())),
        }
    }

    pub fn used_slots(&self) -> usize {
        self.slots.borrow().used()
    }

    pub fn active_slots(&self) -> usize {
        self.slots.borrow().active_count()
    }

    pub fn slot_counts(&self) -> (usize, usize, usize) {
        let st = self.slots.borrow();
        let active = st.active_count();
        let used = st.used();
        (st.capacity(), active, used.saturating_sub(active))
    }

    fn window_raw_ptr(window: &gtk4::Window) -> *mut c_void {
        ToGlibPtr::<'_, *mut gtk4::ffi::GtkWindow>::to_glib_none(window)
            .0
            .cast::<c_void>()
    }

    /// Mark an attached window as closing so its slot can be reclaimed immediately if needed.
    pub fn mark_closing(&self, window: &impl IsA<gtk4::Window>, evict_cb: Option<EvictCallback>) {
        let id = Self::window_raw_ptr(window.as_ref()) as usize;
        self.slots.borrow_mut().mark_closing(id, evict_cb);
    }

    /// Explicitly release a window's tracked slot.
    pub fn release_window(&self, window: &impl IsA<gtk4::Window>) {
        let id = Self::window_raw_ptr(window.as_ref()) as usize;
        self.slots.borrow_mut().release(id);
    }

    fn ensure_loaded(&self) -> bool {
        if self.symbols.borrow().is_some() {
            return true;
        }
        let Ok(verified_path) = verify_client_library(&self.build_dir) else {
            return false;
        };
        let Ok(loaded) = LoadedSymbols::load(&verified_path) else {
            return false;
        };
        *self.symbols.borrow_mut() = Some(loaded);
        true
    }

    /// Attach `native_material_v1` to `window` if enabled and verified.
    /// Returns `true` if the native material descriptor was successfully attached.
    pub fn attach(
        &self,
        window: &impl IsA<gtk4::Window>,
        style: &str,
        translucent: bool,
        params: MaterialParams,
        hypr: Option<&HyprlandClient>,
    ) -> bool {
        if !native_material_enabled(style, translucent, params.follow_session, hypr) {
            return false;
        }
        if !self.ensure_loaded() {
            return false;
        }

        let gtk_win = window.as_ref();
        let raw_ptr = Self::window_raw_ptr(gtk_win);
        let id = raw_ptr as usize;

        let already_tracked = self.slots.borrow().contains(id);
        let (reserved, evicted_cbs) = if already_tracked {
            (true, Vec::new())
        } else {
            self.slots.borrow_mut().reserve_or_evict(id)
        };
        for cb in evicted_cbs {
            cb();
        }
        if !reserved {
            return false;
        }

        let attached = {
            let syms_guard = self.symbols.borrow();
            let Some(syms) = syms_guard.as_ref() else {
                self.slots.borrow_mut().release(id);
                return false;
            };
            let ok = unsafe {
                (syms.attach)(
                    raw_ptr,
                    params.radius as c_uint,
                    params.lensing as c_uint,
                    params.diffusion as c_uint,
                    params.highlights as c_uint,
                )
            } != 0;
            if ok
                && params.adaptive_ink
                && let Some(fg) = syms.foreground
            {
                unsafe {
                    fg(raw_ptr, 1);
                }
            }
            if ok
                && params.prepare
                && let Some(prep) = syms.prepare
            {
                unsafe {
                    prep(raw_ptr, 1);
                }
            }
            if ok
                && params.motion
                && let Some(mot) = syms.motion
            {
                unsafe {
                    mot(raw_ptr, 1);
                }
            }
            ok
        };

        if !attached {
            self.slots.borrow_mut().release(id);
            return false;
        }

        if !already_tracked {
            let slots_weak = Rc::downgrade(&self.slots);
            gtk_win.connect_destroy(move |_| {
                if let Some(slots) = slots_weak.upgrade() {
                    slots.borrow_mut().release(id);
                }
            });
        }
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::Arc;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_build_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = env::temp_dir().join(format!("kanso-mat-{label}-{nanos}-{}", std::process::id()));
        fs::create_dir_all(&dir).expect("create temp dir");
        dir
    }

    #[test]
    fn receipt_verification_validates_sha256_and_rejects_symlinks_and_tampering() {
        let dir = temp_build_dir("receipt");
        let lib = dir.join(CLIENT_LIB_NAME);
        let payload = b"fake-elf-shared-object-bytes";
        fs::write(&lib, payload).expect("write lib");
        let digest = format!("{:x}", Sha256::digest(payload));
        let receipt = serde_json::json!({
            "files": {
                CLIENT_LIB_NAME: digest
            }
        });
        fs::write(dir.join(RECEIPT_FILE_NAME), receipt.to_string()).expect("write receipt");

        let verified = verify_client_library(&dir).expect("valid receipt");
        assert_eq!(verified, lib.canonicalize().expect("canon"));

        // Tampered binary fails verification.
        fs::write(&lib, b"tampered-bytes").expect("tamper");
        assert!(matches!(
            verify_client_library(&dir),
            Err(MaterialError::HashMismatch { .. })
        ));

        // Symlinked library fails verification.
        let real_target = dir.join("other.so");
        fs::write(&real_target, payload).expect("write target");
        fs::remove_file(&lib).expect("remove lib");
        symlink(&real_target, &lib).expect("symlink lib");
        assert!(matches!(
            verify_client_library(&dir),
            Err(MaterialError::LibraryIsSymlink(_))
        ));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn native_material_enabled_respects_style_translucency_and_env_overrides() {
        assert!(!native_material_enabled_with("sea_glass", true, true, Some("1"), || true));
        assert!(!native_material_enabled_with("glass", false, true, Some("1"), || true));
        assert!(native_material_enabled_with("glass", true, false, Some("1"), || false));
        assert!(!native_material_enabled_with("glass", true, true, Some("0"), || true));
        assert!(native_material_enabled_with("glass", true, true, None, || true));
        assert!(!native_material_enabled_with("glass", true, true, None, || false));
        assert!(!native_material_enabled_with("glass", true, false, None, || true));
    }

    #[test]
    fn slot_tracker_enforces_limit_and_evicts_oldest_closing_surface() {
        let mut tracker = SlotTracker::new(2);
        let (ok, cbs) = tracker.reserve_or_evict(10);
        assert!(ok && cbs.is_empty());
        let (ok, cbs) = tracker.reserve_or_evict(20);
        assert!(ok && cbs.is_empty());
        // Both active -> 3rd cannot reserve.
        let (ok, cbs) = tracker.reserve_or_evict(30);
        assert!(!ok && cbs.is_empty());

        let evicted = Arc::new(AtomicBool::new(false));
        let evicted_flag = evicted.clone();
        tracker.mark_closing(
            10,
            Some(Box::new(move || {
                evicted_flag.store(true, Ordering::SeqCst);
            })),
        );

        // Reserving 30 evicts closing slot 10 and returns its callback to run outside borrow.
        let (ok, cbs) = tracker.reserve_or_evict(30);
        assert!(ok);
        assert_eq!(cbs.len(), 1);
        for cb in cbs {
            cb();
        }
        assert!(evicted.load(Ordering::SeqCst));
        assert!(!tracker.contains(10));
        assert!(tracker.contains(20));
        assert!(tracker.contains(30));
        assert_eq!(tracker.used(), 2);
    }

    #[test]
    fn reentrant_release_inside_eviction_callback_does_not_panic() {
        let slots = Rc::new(RefCell::new(SlotTracker::new(2)));
        assert!(slots.borrow_mut().reserve_or_evict(1).0);
        assert!(slots.borrow_mut().reserve_or_evict(2).0);

        let reentrant_done = Arc::new(AtomicBool::new(false));
        let reentrant_flag = reentrant_done.clone();
        let slots_cb = Rc::clone(&slots);
        slots.borrow_mut().mark_closing(
            1,
            Some(Box::new(move || {
                // Re-entrantly mutate `slots` inside callback (mirrors PopupManager::destroy_surface).
                slots_cb.borrow_mut().release(1);
                slots_cb.borrow_mut().release(2);
                reentrant_flag.store(true, Ordering::SeqCst);
            })),
        );

        let (reserved, cbs) = slots.borrow_mut().reserve_or_evict(3);
        assert!(reserved);
        for cb in cbs {
            cb();
        }
        assert!(reentrant_done.load(Ordering::SeqCst));
        assert!(!slots.borrow().contains(1));
        assert!(!slots.borrow().contains(2));
        assert!(slots.borrow().contains(3));
    }
}
