use std::ffi::{c_char, c_void};
use std::path::{Path, PathBuf};

pub const VERSION: &str = env!("CARGO_PKG_VERSION");

fn executable_file(relative: impl AsRef<Path>) -> PathBuf {
    let relative = relative.as_ref();
    let Some(parent) = std::env::current_exe()
        .ok()
        .and_then(|executable| executable.parent().map(Path::to_path_buf))
    else {
        return relative.to_path_buf();
    };
    let direct = parent.join(relative);
    if direct.is_file() {
        return direct;
    }
    // Cargo places test binaries in `deps/`, `examples/`, `benches/`, and (since
    // cargo 1.100) `build/<pkg>/<hash>/out/`, while runtime assets are staged in
    // the profile directory next to normal binaries. Walk up to the nearest
    // `debug`/`release` directory and look there; this never leaves the target
    // tree's vicinity and keeps the shipped layout (`current_exe().parent()`)
    // as the primary contract.
    for ancestor in parent.ancestors().skip(1) {
        let name = ancestor.file_name().and_then(|name| name.to_str());
        if matches!(name, Some("debug") | Some("release")) {
            let staged = ancestor.join(relative);
            if staged.is_file() {
                return staged;
            }
            break;
        }
    }
    direct
}

fn core_library_name() -> &'static str {
    if cfg!(windows) {
        "nexaloid.dll"
    } else if cfg!(target_os = "macos") {
        "libnexaloid.dylib"
    } else {
        "libnexaloid.so"
    }
}

#[cfg(windows)]
#[link(name = "kernel32")]
extern "system" {
    #[link_name = "GetModuleHandleA"]
    fn get_module_handle_a(module_name: *const c_char) -> *mut c_void;
    #[link_name = "GetProcAddress"]
    fn get_proc_address(module: *mut c_void, procedure_name: *const c_char) -> *mut c_void;
}

pub fn runtime_version_ptr() -> *const c_char {
    #[cfg(windows)]
    unsafe {
        let module = get_module_handle_a(b"nexaloid.dll\0".as_ptr().cast());
        if module.is_null() {
            return std::ptr::null();
        }
        let symbol = get_proc_address(module, b"nx_runtime_version\0".as_ptr().cast());
        if symbol.is_null() {
            return std::ptr::null();
        }
        let function: unsafe extern "C" fn() -> *const c_char = std::mem::transmute(symbol);
        function()
    }
    #[cfg(not(windows))]
    unsafe {
        nx_runtime_version()
    }
}

pub fn core_satisfies(required: &str) -> bool {
    // Delegate to the native implementation instead of comparing versions here: this is the
    // only place the rule is defined, so the Rust side cannot drift from Python, Node or the
    // domain loader the way it did when it required an exact string match.
    let Ok(required) = std::ffi::CString::new(required) else {
        return true;
    };
    #[cfg(windows)]
    unsafe {
        let module = get_module_handle_a(b"nexaloid.dll\0".as_ptr().cast());
        if module.is_null() {
            return true;
        }
        let symbol = get_proc_address(module, b"nx_core_satisfies\0".as_ptr().cast());
        if symbol.is_null() {
            // Older cores predate this symbol; fall back to the permissive answer so a
            // library upgrade does not fail on a runtime it cannot ask.
            return true;
        }
        let function: unsafe extern "C" fn(*const c_char) -> i32 = std::mem::transmute(symbol);
        function(required.as_ptr()) != 0
    }
    #[cfg(not(windows))]
    unsafe {
        nx_core_satisfies(required.as_ptr()) != 0
    }
}

pub fn pos_tag_name(pos_id: u16) -> Option<&'static str> {
    #[cfg(windows)]
    unsafe {
        let module = get_module_handle_a(b"nexaloid.dll\0".as_ptr().cast());
        if module.is_null() {
            return None;
        }
        let symbol = get_proc_address(module, b"nx_pos_tag_name\0".as_ptr().cast());
        if symbol.is_null() {
            return None;
        }
        let function: unsafe extern "C" fn(u16) -> *const c_char = std::mem::transmute(symbol);
        c_str(function(pos_id))
    }
    #[cfg(not(windows))]
    unsafe {
        c_str(nx_pos_tag_name(pos_id))
    }
}

fn c_str(ptr: *const c_char) -> Option<&'static str> {
    if ptr.is_null() {
        return None;
    }
    unsafe { std::ffi::CStr::from_ptr(ptr).to_str().ok() }
}

/// Dictionary to load.
///
/// `NEXALOID_DICT` wins so a caller can point at a prebuilt binary dictionary and skip the parse.
/// Otherwise the copy staged next to the executable is used, preferring the binary form when one
/// was built and falling back to the text dictionary that ships in the data crate.
pub fn bundled_dict_path() -> PathBuf {
    if let Some(value) = std::env::var_os("NEXALOID_DICT") {
        return PathBuf::from(value);
    }
    let binary = bundled_data_path("dict/nexaloid.nxdict");
    if binary.is_file() {
        return binary;
    }
    bundled_data_path("dict/nexaloid.tsv")
}

pub fn bundled_hmm_artifact_path() -> PathBuf {
    bundled_data_path("hmm/bmes_hmm_wordhub_lattice.nxhmm")
}

/// A path inside the data directory staged next to the executable.
pub fn bundled_data_path(relative: impl AsRef<Path>) -> PathBuf {
    executable_file(Path::new("nexaloid-data").join(relative))
}

pub fn bundled_native_dir() -> PathBuf {
    executable_file(core_library_name())
        .parent()
        .map(Path::to_path_buf)
        .unwrap_or_default()
}

fn bundled_plugin_path(stem: &str) -> PathBuf {
    let extension = if cfg!(windows) {
        "dll"
    } else if cfg!(target_os = "macos") {
        "dylib"
    } else {
        "so"
    };
    let name = format!("nexaloid_plugin_{stem}.{extension}");
    executable_file(name)
}

pub fn bundled_hmm_plugin_path() -> PathBuf {
    bundled_plugin_path("hmm_lattice")
}

pub fn bundled_entity_plugin_path() -> PathBuf {
    bundled_plugin_path("entity_bmes")
}

#[repr(C)]
pub struct NxEngine {
    // Opaque native handle; Rust must never construct or inspect this value.
    _private: [u8; 0],
}

#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NxStatus {
    Ok = 0,
    InvalidUtf8 = 1,
    OutOfMemory = 2,
    InvalidConfig = 3,
    Io = 4,
    Plugin = 5,
    Internal = 255,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum NxMode {
    Accurate = 0,
    Full = 1,
    Search = 2,
    RecallSearch = 3,
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct NxConfig {
    pub dict_path: *const c_char,
    pub user_dict_path: *const c_char,
    pub enable_hmm: u32,
    pub enable_normalization: u32,
    pub enable_plugins: u32,
    pub preserve_whitespace: u32,
    pub reserved: [u32; 5],
    pub domain_dict_path: *const c_char,
}

impl Default for NxConfig {
    fn default() -> Self {
        Self {
            dict_path: std::ptr::null(),
            user_dict_path: std::ptr::null(),
            enable_hmm: 0,
            enable_normalization: 0,
            enable_plugins: 0,
            preserve_whitespace: 0,
            reserved: [0; 5],
            domain_dict_path: std::ptr::null(),
        }
    }
}

#[repr(C)]
#[derive(Clone, Copy, Debug)]
pub struct NxToken {
    pub start_byte: u32,
    pub end_byte: u32,
    pub start_char: u32,
    pub end_char: u32,
    pub word_id: u32,
    pub pos_id: u16,
    pub source: u16,
    pub flags: u16,
    pub score: f32,
}

pub type NxTokenCallback = Option<
    unsafe extern "C" fn(
        token: *const NxToken,
        text: *const c_char,
        text_len: usize,
        user_data: *mut c_void,
    ),
>;

/// Opaque batch handle returned by `nx_tokenize_batch_alloc`.
#[repr(C)]
pub struct NxTokenBatch {
    _private: [u8; 0],
}

/// Opaque text-only batch handle returned by `nx_tokenize_batch_text_blob`.
#[repr(C)]
pub struct NxTokenTextBatch {
    _private: [u8; 0],
}

/// Where one input landed inside a batch's flat token array.
#[repr(C)]
#[derive(Clone, Copy, Debug)]
pub struct NxTokenSpan {
    pub start: u32,
    pub count: u32,
}

#[cfg_attr(windows, link(name = "nexaloid"))]
#[cfg_attr(not(windows), link(name = "nexaloid", kind = "static"))]
extern "C" {
    // Raw C ABI declarations. Higher-level crates should use nexaloid instead of calling these directly.
    #[cfg(not(windows))]
    pub fn nx_runtime_version() -> *const c_char;
    #[cfg(not(windows))]
    pub fn nx_core_satisfies(required: *const c_char) -> i32;
    pub fn nx_pos_tag_name(pos_id: u16) -> *const c_char;
    pub fn nx_engine_new(config: *const NxConfig, out_engine: *mut *mut NxEngine) -> NxStatus;
    pub fn nx_engine_free(engine: *mut NxEngine);
    pub fn nx_set_rule_config(
        engine: *mut NxEngine,
        enabled_mask: u32,
        scores: *const f32,
        score_count: usize,
    ) -> NxStatus;
    pub fn nx_load_rules_json(
        engine: *mut NxEngine,
        json: *const c_char,
        json_len: usize,
    ) -> NxStatus;
    pub fn nx_clear_rules(engine: *mut NxEngine) -> NxStatus;
    pub fn nx_tokenize(
        engine: *mut NxEngine,
        text: *const c_char,
        text_len: usize,
        mode: NxMode,
        callback: NxTokenCallback,
        user_data: *mut c_void,
    ) -> NxStatus;
    pub fn nx_load_plugin(
        engine: *mut NxEngine,
        plugin_path: *const c_char,
        config_json: *const c_char,
    ) -> NxStatus;
    pub fn nx_tokenize_batch_alloc(
        engine: *mut NxEngine,
        texts: *const *const c_char,
        text_lens: *const usize,
        text_count: usize,
        mode: NxMode,
        thread_count: u32,
        out_batch: *mut *mut NxTokenBatch,
    ) -> NxStatus;
    pub fn nx_token_batch_token_count(batch: *const NxTokenBatch) -> usize;
    pub fn nx_token_batch_tokens(batch: *const NxTokenBatch) -> *const NxToken;
    pub fn nx_token_batch_text_count(batch: *const NxTokenBatch) -> usize;
    pub fn nx_token_batch_spans(batch: *const NxTokenBatch) -> *const NxTokenSpan;
    pub fn nx_token_batch_free(batch: *mut NxTokenBatch);
    pub fn nx_tokenize_batch_text_blob(
        engine: *mut NxEngine,
        texts: *const *const c_char,
        text_lens: *const usize,
        text_count: usize,
        mode: NxMode,
        thread_count: u32,
        out_batch: *mut *mut NxTokenTextBatch,
    ) -> NxStatus;
    pub fn nx_token_text_blob_size(batch: *const NxTokenTextBatch) -> usize;
    pub fn nx_token_text_blob(batch: *const NxTokenTextBatch) -> *const c_char;
    pub fn nx_token_text_blob_token_count(batch: *const NxTokenTextBatch) -> usize;
    pub fn nx_token_text_blob_text_count(batch: *const NxTokenTextBatch) -> usize;
    pub fn nx_token_text_blob_spans(batch: *const NxTokenTextBatch) -> *const NxTokenSpan;
    pub fn nx_token_text_blob_offsets(batch: *const NxTokenTextBatch) -> *const u32;
    pub fn nx_token_text_blob_free(batch: *mut NxTokenTextBatch);
    pub fn nx_add_word(
        engine: *mut NxEngine,
        word: *const c_char,
        word_len: usize,
        word_id: u32,
        score: f32,
        pos_id: u16,
    ) -> NxStatus;
    pub fn nx_reload_user_dict(engine: *mut NxEngine, user_dict_path: *const c_char) -> NxStatus;
    pub fn nx_status_message(status: NxStatus) -> *const c_char;
}
