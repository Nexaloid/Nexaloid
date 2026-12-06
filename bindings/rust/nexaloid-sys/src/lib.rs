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
    pub enable_plugins: u32,
    pub preserve_whitespace: u32,
    pub reserved: [u32; 7],
    pub domain_dict_path: *const c_char,
}

impl Default for NxConfig {
    fn default() -> Self {
        Self {
            dict_path: std::ptr::null(),
            user_dict_path: std::ptr::null(),
            // Plugins are applied by default; 0 here would silently disable them.
            enable_plugins: 1,
            preserve_whitespace: 0,
            reserved: [0; 7],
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
    pub script: u16,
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

pub type NxSentenceCallback = extern "C" fn(start_byte: u32, end_byte: u32, user_data: *mut c_void);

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
    /// Thread-local detail for the last failure, or an empty string.
    pub fn nx_last_error() -> *const c_char;
    /// Create an engine bound to a compiled language profile.
    pub fn nx_engine_new_with_profile(
        config: *const NxConfig,
        profile_tag: *const c_char,
        out_engine: *mut *mut NxEngine,
    ) -> NxStatus;
    /// Create an engine whose primary language is defined by a JSON profile.
    pub fn nx_engine_new_from_profile(
        config: *const NxConfig,
        json: *const u8,
        json_len: usize,
        out_engine: *mut *mut NxEngine,
    ) -> NxStatus;
    /// Attach connection costs indexed by POS class, or clear them with a NULL pointer.
    pub fn nx_set_bigram_matrix(
        engine: *mut NxEngine,
        costs: *const f32,
        cost_count: usize,
        rows: u32,
        cols: u32,
    ) -> NxStatus;

    /// Attach connection costs scoped to one profile's scripts, or clear that scope.
    pub fn nx_set_bigram_matrix_for(
        engine: *mut NxEngine,
        profile_tag: *const c_char,
        costs: *const f32,
        cost_count: usize,
        rows: u32,
        cols: u32,
    ) -> NxStatus;

    /// Load a published domain release bundle in one call.
    pub fn nx_load_domain_bundle(
        engine: *mut NxEngine,
        release_dir: *const c_char,
        options_json: *const c_char,
    ) -> NxStatus;

    /// Register a language profile supplied as JSON.
    pub fn nx_load_profile(engine: *mut NxEngine, json: *const u8, json_len: usize) -> NxStatus;

    /// Number of providers loaded on this engine.
    pub fn nx_plugin_count(engine: *mut NxEngine, out_count: *mut u32) -> NxStatus;

    /// Metadata of the provider at `index`, in load order.
    pub fn nx_plugin_metadata_at(
        engine: *mut NxEngine,
        index: u32,
        out_metadata: *mut NxPluginMetadata,
    ) -> NxStatus;

    /// The provider's declared default config, or NULL when it declares none.
    pub fn nx_plugin_default_config_at(
        engine: *mut NxEngine,
        index: u32,
        out_json: *mut *const c_char,
    ) -> NxStatus;

    /// Number of lexicons attached to the engine, including the primary one.
    pub fn nx_engine_lexicon_count(engine: *mut NxEngine) -> u32;

    /// Number of language profiles compiled into this build.
    pub fn nx_profile_count() -> u32;

    /// BCP 47 tag of the compiled profile at `index`, or NULL when out of range.
    pub fn nx_profile_tag_at(index: u32) -> *const c_char;

    /// BCP 47 tag of the engine's primary profile.
    pub fn nx_engine_profile_tag(engine: *mut NxEngine) -> *const c_char;
    /// Number of profiles registered at runtime on this engine (language packs add one each).
    pub fn nx_engine_profile_count(engine: *mut NxEngine) -> u32;
    /// BCP 47 tag of runtime profile `index`, or NULL when out of range.
    pub fn nx_engine_profile_tag_at(engine: *mut NxEngine, index: u32) -> *const c_char;
    /// Writing-system name for a script id, e.g. "Han". Static storage; NULL when out of range.
    pub fn nx_script_name(script_id: u16) -> *const c_char;
    /// UCD General_Category name ("Ll", "Nd", "Mn"); NULL when out of range.
    pub fn nx_category_name(category: u16) -> *const c_char;
    /// Stable id for a POS tag name, or 0 when the name is unknown.
    pub fn nx_pos_tag_id(name: *const c_char) -> u16;
    /// Install a language pack directory; `options_json` may be NULL.
    pub fn nx_load_language_pack(
        engine: *mut NxEngine,
        pack_dir: *const c_char,
        options_json: *const c_char,
    ) -> NxStatus;
    /// Add a script-scoped lexicon and report its index.
    pub fn nx_engine_add_lexicon(engine: *mut NxEngine, profile_tag: *const c_char, out_index: *mut u32) -> NxStatus;
    /// Load one lexicon file into a lexicon slot.
    pub fn nx_load_lexicon_dict(engine: *mut NxEngine, index: u32, path: *const c_char, kind: u32) -> NxStatus;
    /// BCP 47 tag of the profile this engine resolves for a script id, or NULL.
    pub fn nx_engine_profile_tag_for_script(engine: *mut NxEngine, script_id: u16) -> *const c_char;

    /// Sentence boundaries are reported through this callback as byte ranges.
    pub fn nx_split_sentences(
        text: *const u8,
        text_len: usize,
        callback: NxSentenceCallback,
        user_data: *mut c_void,
    ) -> NxStatus;
}

/// Provider metadata, as the C ABI reports it.
#[repr(C)]
#[derive(Debug, Clone, Copy)]
pub struct NxPluginMetadata {
    pub abi_version: u32,
    /// Owned by the plugin; valid until the engine is freed.
    pub name: *const c_char,
    pub version: *const c_char,
    pub kind: u32,
    /// Non-zero when the plugin was loaded with "thread_safe": true.
    pub thread_safe: u32,
}
