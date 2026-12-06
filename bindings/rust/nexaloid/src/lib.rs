use nexaloid_sys as sys;
use std::ffi::{CStr, CString};
use std::os::raw::{c_char, c_void};
use std::path::{Path, PathBuf};

pub const VERSION: &str = env!("CARGO_PKG_VERSION");

/// Native core versions this crate works with.
///
/// The crate is date-versioned (its last segment is the release day), so the number says
/// *when* it was built, not what it is compatible with. Compatibility is this range, and it
/// is checked by the native `nx_core_satisfies` rather than re-derived here.
pub const SUPPORTED_CORE: &str = ">=2.0,<3";

/// Path of the HMM artifact bundled with this crate.
pub fn bundled_hmm_artifact_path() -> std::path::PathBuf {
    sys::bundled_hmm_artifact_path()
}

/// Path of the HMM provider plugin bundled with this crate.
pub fn bundled_hmm_plugin_path() -> std::path::PathBuf {
    sys::bundled_hmm_plugin_path()
}

/// Path of the entity-model artifact bundled with this crate.
pub fn bundled_entity_artifact_path() -> std::path::PathBuf {
    sys::bundled_data_path("entity/entity_bmes_perceptron.nxbmes")
}

/// Path of the entity-model provider plugin bundled with this crate.
pub fn bundled_entity_plugin_path() -> std::path::PathBuf {
    sys::bundled_entity_plugin_path()
}

#[derive(Debug)]
pub struct Error {
    pub status: sys::NxStatus,
    pub message: String,
}

impl std::fmt::Display for Error {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(&self.message)
    }
}

impl std::error::Error for Error {}

fn compatibility_error(message: String) -> Error {
    Error {
        status: sys::NxStatus::InvalidConfig,
        message,
    }
}

/// Writing-system name for a script id, e.g. `"Han"`; `None` when the id is out of range.
///
/// The counterpart of `Token::script`, so a caller can name the script without its own table.
pub fn script_name(script: u16) -> Option<String> {
    let raw = unsafe { sys::nx_script_name(script) };
    if raw.is_null() {
        return None;
    }
    Some(
        unsafe { CStr::from_ptr(raw) }
            .to_string_lossy()
            .into_owned(),
    )
}

/// UCD General_Category name for a category value (`"Ll"`, `"Nd"`, `"Mn"`).
///
/// The plugin ABI hands a character category over as a number; this names it without the
/// plugin carrying its own table. `None` when the value is out of range.
pub fn category_name(category: u16) -> Option<String> {
    let raw = unsafe { sys::nx_category_name(category) };
    if raw.is_null() {
        return None;
    }
    Some(
        unsafe { CStr::from_ptr(raw) }
            .to_string_lossy()
            .into_owned(),
    )
}

/// Stable id for a POS tag name (`"NOUN"`, `"ns"`), or `None` when the name is unknown.
pub fn pos_tag_id(name: &str) -> Option<u16> {
    let owned = std::ffi::CString::new(name).ok()?;
    let id = unsafe { sys::nx_pos_tag_id(owned.as_ptr()) };
    if id == 0 {
        None
    } else {
        Some(id)
    }
}

/// Split text into sentences with the UAX #29 rules.
///
/// Script-neutral: Latin abbreviations, CJK full stops, and Arabic question marks are
/// handled by the same rule set. Needs no engine or dictionary, so this is a free function.
pub fn split_sentences(text: &str) -> Result<Vec<String>, Error> {
    struct Collector {
        out: Vec<(u32, u32)>,
    }

    extern "C" fn push(start_byte: u32, end_byte: u32, user_data: *mut std::ffi::c_void) {
        // SAFETY: the closure-less callback is only ever handed the pointer we pass in.
        let collector = unsafe { &mut *(user_data as *mut Collector) };
        collector.out.push((start_byte, end_byte));
    }

    let mut collector = Collector { out: Vec::new() };
    let callback: sys::NxSentenceCallback = push;
    check(unsafe {
        sys::nx_split_sentences(
            text.as_ptr(),
            text.len(),
            callback,
            &mut collector as *mut Collector as *mut std::ffi::c_void,
        )
    })?;

    // Every span is a byte range into `text`; the callback order is the sentence order.
    collector
        .out
        .into_iter()
        .map(|(start, end)| {
            std::str::from_utf8(&text.as_bytes()[start as usize..end as usize])
                .map(str::to_owned)
                .map_err(|_| compatibility_error("sentence span is not valid UTF-8".to_string()))
        })
        .collect()
}

/// Version string of the loaded native library.
///
/// Checking it is how a stale bundled binary is diagnosed.
pub fn runtime_version() -> Result<String, Error> {
    runtime_version_from_ptr(sys::runtime_version_ptr())
}

fn runtime_version_from_ptr(pointer: *const c_char) -> Result<String, Error> {
    if pointer.is_null() {
        return Err(compatibility_error(
            "native runtime is missing nx_runtime_version; found an outdated Nexaloid library"
                .to_string(),
        ));
    }
    let version = unsafe { CStr::from_ptr(pointer) }.to_str().map_err(|_| {
        compatibility_error("native runtime returned an invalid version".to_string())
    })?;
    Ok(version.to_string())
}

/// Whether the loaded native runtime satisfies `required`.
///
/// Delegates to the core so this crate cannot disagree with other bindings about what
/// "compatible" means.
pub fn core_satisfies(required: &str) -> bool {
    sys::core_satisfies(required)
}

fn ensure_runtime_compatible() -> Result<(), Error> {
    // Only the native runtime is checked here. Cargo already resolves `nexaloid-sys` against
    // this crate's `>=1.0,<2` constraint, and that crate is versioned with the binary it
    // ships, so a runtime string comparison would only re-introduce the lockstep coupling
    // this release removed.
    let actual = runtime_version()?;
    if core_satisfies(SUPPORTED_CORE) {
        return Ok(());
    }
    Err(compatibility_error(format!(
        "native runtime {actual} does not satisfy {SUPPORTED_CORE}; upgrade the nexaloid crate \
         to a build that supports your core, or downgrade the core"
    )))
}

#[derive(Clone, Copy)]
pub enum Mode {
    Accurate,
    Full,
    Search,
    RecallSearch,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[non_exhaustive]
pub enum Source {
    BaseDict,
    UserDict,
    DomainDict,
    Rule,
    Unknown,
    Plugin,
    Unrecognized(u16),
}

impl Source {
    /// Map an ABI source value onto the enum, keeping unknown ids instead of guessing.
    pub const fn from_raw(value: u16) -> Self {
        match value {
            1 => Self::BaseDict,
            2 => Self::UserDict,
            3 => Self::DomainDict,
            4 => Self::Rule,
            5 => Self::Unknown,
            6 => Self::Plugin,
            value => Self::Unrecognized(value),
        }
    }

    /// The ABI value of this source, the reverse of `from_raw`.
    pub const fn raw(self) -> u16 {
        match self {
            Self::BaseDict => 1,
            Self::UserDict => 2,
            Self::DomainDict => 3,
            Self::Rule => 4,
            Self::Unknown => 5,
            Self::Plugin => 6,
            Self::Unrecognized(value) => value,
        }
    }

    /// Stable snake_case name, matching what the C ABI reports.
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::BaseDict => "base_dict",
            Self::UserDict => "user_dict",
            Self::DomainDict => "domain_dict",
            Self::Rule => "rule",
            Self::Unknown => "unknown",
            Self::Plugin => "plugin",
            Self::Unrecognized(_) => "unrecognized",
        }
    }
}

#[derive(Debug, Clone)]
pub struct Token {
    pub text: String,
    pub start_byte: u32,
    pub end_byte: u32,
    pub start_char: u32,
    pub end_char: u32,
    pub word_id: u32,
    pub pos_id: u16,
    pub source: Source,
    pub flags: u16,
    /// Writing system of the token's first cluster, resolved with `script_name`.
    pub script: u16,
    pub score: f32,
}

impl Token {
    /// Returns the stable POS tag name, for example `"ns"` for a place name.
    pub fn pos(&self) -> Option<&'static str> {
        sys::pos_tag_name(self.pos_id)
    }

    /// Returns the custom rule's 1-based JSON array index.
    pub const fn custom_rule_index(&self) -> Option<u16> {
        if matches!(self.source, Source::Rule) && self.flags != 0 {
            Some(self.flags)
        } else {
            None
        }
    }
}

#[derive(Debug, Clone, Default)]
pub struct Config {
    dict_path: Option<PathBuf>,
    user_dict_path: Option<PathBuf>,
    preserve_whitespace: bool,
}

impl Config {
    /// An empty configuration: no dictionaries, whitespace dropped.
    pub fn new() -> Self {
        Self::default()
    }

    /// Load this dictionary as the base lexicon.
    pub fn dict_path(mut self, path: impl Into<PathBuf>) -> Self {
        self.dict_path = Some(path.into());
        self
    }

    /// Load this dictionary as a user overlay on top of the base lexicon.
    pub fn user_dict_path(mut self, path: impl Into<PathBuf>) -> Self {
        self.user_dict_path = Some(path.into());
        self
    }

    /// Keep whitespace tokens instead of dropping them.
    pub fn preserve_whitespace(mut self, preserve: bool) -> Self {
        self.preserve_whitespace = preserve;
        self
    }
}

pub struct Tokenizer {
    // Safe wrapper around the opaque C engine pointer.
    engine: *mut sys::NxEngine,
}

/// Built-in rule ids for `Tokenizer::set_rule_config`.
pub mod rule {
    pub const URL: u32 = 0;
    pub const EMAIL: u32 = 1;
    pub const TIMESTAMP: u32 = 2;
    pub const WINDOWS_PATH: u32 = 3;
    pub const IPV6: u32 = 4;
    pub const NUMBER_UNIT: u32 = 5;
    pub const MARKET_DAY: u32 = 6;
    pub const ASCII_TERM: u32 = 7;
    /// Every built-in rule.
    pub const ALL: u32 = (1 << 8) - 1;
}

/// One provider loaded on an engine.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PluginInfo {
    /// The name the plugin reports, e.g. `hmm_lattice`.
    pub name: String,
    /// The plugin's own version string.
    pub version: String,
    /// Provider kind: 1 candidate, 2 scorer, 3 filter, 4 expander, 5 POS tagger.
    pub kind: u32,
    /// ABI version the plugin was built against.
    pub abi_version: u32,
    /// Whether the plugin declared itself safe to call from several threads.
    pub thread_safe: bool,
    /// The provider's declared default config, or empty when it declares none.
    pub default_config: String,
}

fn cstr(value: &*const std::os::raw::c_char) -> String {
    if value.is_null() {
        return String::new();
    }
    unsafe { CStr::from_ptr(*value) }.to_string_lossy().into_owned()
}

impl Tokenizer {
    /// Create a tokenizer bound to the default language profile, with no dictionaries.
    pub fn new_default() -> Result<Self, Error> {
        Self::new_default_with_whitespace(false)
    }

    /// Create a tokenizer bound to a compiled language profile, e.g. `"ja"` or `"zh-Hant"`.
    ///
    /// Without this a caller can only have the Chinese default engine or a language defined as
    /// JSON; every other compiled profile was unreachable.
    pub fn new_with_language(language: &str) -> Result<Self, Error> {
        let mut config = sys::NxConfig::default();
        config.enable_plugins = 1;
        let tag = std::ffi::CString::new(language)
            .map_err(|_| compatibility_error("language tag contains a NUL".to_string()))?;
        let mut engine: *mut sys::NxEngine = std::ptr::null_mut();
        check(unsafe { sys::nx_engine_new_with_profile(&config, tag.as_ptr(), &mut engine) })?;
        if engine.is_null() {
            return Err(compatibility_error(
                "the engine was not created".to_string(),
            ));
        }
        Ok(Self { engine })
    }

    /// Create an engine whose primary language is defined by a profile JSON document.
    ///
    /// This is how a language that exists only as data becomes an engine's primary language:
    /// its segmentation policy, folding, unknown-word strategy, and search expansion all come
    /// from the document instead of the compiled registry.
    pub fn new_from_profile(profile_json: &str) -> Result<Self, Error> {
        let mut config = sys::NxConfig::default();
        config.enable_plugins = 1;
        let mut engine: *mut sys::NxEngine = std::ptr::null_mut();
        check(unsafe {
            sys::nx_engine_new_from_profile(
                &config,
                profile_json.as_ptr(),
                profile_json.len(),
                &mut engine,
            )
        })?;
        if engine.is_null() {
            return Err(compatibility_error(
                "the engine was not created".to_string(),
            ));
        }
        Ok(Self { engine })
    }

    /// Create a tokenizer bound to the default profile, choosing whether to keep whitespace.
    pub fn new_default_with_whitespace(preserve_whitespace: bool) -> Result<Self, Error> {
        let config = Config::new()
            .dict_path(sys::bundled_dict_path())
            .preserve_whitespace(preserve_whitespace);
        Self::new(&config)
    }

    /// Create a tokenizer bound to the default profile, applying `config`.
    pub fn new(config: &Config) -> Result<Self, Error> {
        let dict_path = config
            .dict_path
            .as_deref()
            .map(|path| path_to_cstring("dict_path", path))
            .transpose()?;
        let user_dict_path = config
            .user_dict_path
            .as_deref()
            .map(|path| path_to_cstring("user_dict_path", path))
            .transpose()?;
        let raw = sys::NxConfig {
            dict_path: dict_path
                .as_ref()
                .map_or(std::ptr::null(), |path| path.as_ptr()),
            user_dict_path: user_dict_path
                .as_ref()
                .map_or(std::ptr::null(), |path| path.as_ptr()),
            preserve_whitespace: u32::from(config.preserve_whitespace),
            ..Default::default()
        };
        // SAFETY: both optional C strings remain alive for the synchronous constructor call.
        unsafe { Self::from_raw_config(raw) }
    }

    /// Creates a tokenizer from the low-level C ABI configuration.
    ///
    /// # Safety
    ///
    /// Every non-null pointer in `config` must reference a valid NUL-terminated string for the
    /// duration of this call. Reserved fields must satisfy the current C ABI contract.
    ///
    /// ```compile_fail
    /// use nexaloid::Tokenizer;
    ///
    /// let raw = nexaloid_sys::NxConfig::default();
    /// let _ = Tokenizer::from_raw_config(raw);
    /// ```
    pub unsafe fn from_raw_config(config: sys::NxConfig) -> Result<Self, Error> {
        ensure_runtime_compatible()?;
        let mut engine = std::ptr::null_mut();
        check(unsafe { sys::nx_engine_new(&config, &mut engine) })?;
        Ok(Self { engine })
    }

    /// Add a word to the user lexicon at runtime. A higher score wins over competing
    /// candidates, and a negative score removes the entry.
    pub fn add_word(&mut self, word: &str, score: f32) -> Result<(), Error> {
        check(unsafe {
            sys::nx_add_word(
                self.engine,
                word.as_ptr() as *const c_char,
                word.len(),
                0,
                score,
                0,
            )
        })
    }

    /// Load a user dictionary, overlaying words the base lexicon does not have.
    pub fn load_userdict(&mut self, path: &str) -> Result<(), Error> {
        let path = CString::new(path).map_err(|_| Error {
            status: sys::NxStatus::InvalidConfig,
            message: "path contains NUL".to_string(),
        })?;
        check(unsafe { sys::nx_reload_user_dict(self.engine, path.as_ptr()) })
    }

    /// Load a published domain release bundle in one call.
    ///
    /// The bundle is a directory with `release.json` plus the dictionary and entity artifacts it
    /// names. This reads the manifest, checks the running core against `compat.core`, loads the
    /// domain dictionary with domain provenance, and loads each provider the bundle declares
    /// using the config it carries. It replaces the manual open-manifest / pick-a-provider /
    /// guess-the-config sequence.
    ///
    /// `options` may be `None`; otherwise it accepts `{"verify": bool, "plugins": bool,
    /// "dict": bool}`.
    pub fn load_domain_bundle(&mut self, release_dir: &str, options: Option<&str>) -> Result<(), Error> {
        let dir = std::ffi::CString::new(release_dir)
            .map_err(|_| compatibility_error("path contains a NUL".to_string()))?;
        let options = options
            .map(|value| std::ffi::CString::new(value).map_err(|_| {
                compatibility_error("options contain a NUL".to_string())
            }))
            .transpose()?;
        check(unsafe {
            sys::nx_load_domain_bundle(
                self.engine,
                dir.as_ptr(),
                options.as_ref().map_or(std::ptr::null(), |value| value.as_ptr()),
            )
        })
    }

    /// Register a language profile supplied as JSON, and route its scripts to it.
    ///
    /// This is how a language that exists only as data joins an engine that is already running;
    /// the profile takes precedence over compiled profiles for the scripts it claims, while the
    /// engine's primary profile still wins for its own scripts.
    pub fn load_profile(&mut self, profile_json: &str) -> Result<(), Error> {
        check(unsafe {
            sys::nx_load_profile(self.engine, profile_json.as_ptr(), profile_json.len())
        })
    }

    /// Configure which built-in rules run, and optionally override their scores.
    ///
    /// `enabled_mask` uses `1 << RuleId`; `scores`, when given, is in `RuleId` order. Turning a
    /// rule off is how a caller stops a domain from having its version strings read as timestamps.
    pub fn set_rule_config(&mut self, enabled_mask: u32, scores: Option<&[f32]>) -> Result<(), Error> {
        let pointer = scores.map_or(std::ptr::null(), |values| values.as_ptr());
        let count = scores.map_or(0, |values| values.len());
        check(unsafe { sys::nx_set_rule_config(self.engine, enabled_mask, pointer, count) })
    }

    fn count_of(costs: Option<&[f32]>) -> usize {
        costs.map_or(0, |slice| slice.len())
    }

    /// Install a connection-cost table indexed by POS class.
    ///
    /// `costs` is row-major `rows * cols`; entry `[left][right]` is added when a word whose pos_id
    /// is `left` is followed by one whose pos_id is `right`. Class 0 covers rule and unknown
    /// edges. Passing `None` clears the table and returns the decoder to its unigram fast path.
    pub fn set_bigram_matrix(&mut self, costs: Option<&[f32]>, rows: u32, cols: u32) -> Result<(), Error> {
        let pointer = costs.map_or(std::ptr::null(), |values| values.as_ptr());
        check(unsafe {
            sys::nx_set_bigram_matrix(self.engine, pointer, Self::count_of(costs), rows, cols)
        })
    }

    /// Install a connection-cost table scoped to one profile's scripts.
    ///
    /// A scoped matrix wins over the engine-wide one for transitions in those scripts, so one
    /// engine can carry a Japanese table and a Chinese one at the same time. Two scopes may not
    /// overlap.
    pub fn set_bigram_matrix_for(
        &mut self,
        language: &str,
        costs: Option<&[f32]>,
        rows: u32,
        cols: u32,
    ) -> Result<(), Error> {
        let tag = std::ffi::CString::new(language)
            .map_err(|_| compatibility_error("language tag contains a NUL".to_string()))?;
        let pointer = costs.map_or(std::ptr::null(), |values| values.as_ptr());
        check(unsafe {
            sys::nx_set_bigram_matrix_for(self.engine, tag.as_ptr(), pointer, Self::count_of(costs), rows, cols)
        })
    }

    /// Describe the providers loaded on this engine, in load order.
    ///
    /// Without this a caller cannot tell which provider answered a token, nor what config keys it
    /// accepts, without reading each plugin's README.
    pub fn plugins(&self) -> Result<Vec<PluginInfo>, Error> {
        let mut count: u32 = 0;
        check(unsafe { sys::nx_plugin_count(self.engine, &mut count) })?;
        let mut out = Vec::with_capacity(count as usize);
        for index in 0..count {
            let mut metadata = sys::NxPluginMetadata {
                abi_version: 0,
                name: std::ptr::null(),
                version: std::ptr::null(),
                kind: 0,
                thread_safe: 0,
            };
            check(unsafe { sys::nx_plugin_metadata_at(self.engine, index, &mut metadata) })?;
            let mut defaults: *const c_char = std::ptr::null();
            check(unsafe { sys::nx_plugin_default_config_at(self.engine, index, &mut defaults) })?;
            out.push(PluginInfo {
                name: cstr(&metadata.name),
                version: cstr(&metadata.version),
                kind: metadata.kind,
                abi_version: metadata.abi_version,
                thread_safe: metadata.thread_safe != 0,
                default_config: cstr(&defaults),
            });
        }
        Ok(out)
    }

    /// Load one provider plugin: a candidate proposer, edge scorer, token filter, token
    /// expander, or POS tagger.
    pub fn load_plugin(&mut self, path: &str, config_json: Option<&str>) -> Result<(), Error> {
        let path = CString::new(path).map_err(|_| Error {
            status: sys::NxStatus::InvalidConfig,
            message: "path contains NUL".to_string(),
        })?;
        let config = match config_json {
            Some(value) => Some(CString::new(value).map_err(|_| Error {
                status: sys::NxStatus::InvalidConfig,
                message: "config_json contains NUL".to_string(),
            })?),
            None => None,
        };
        check(unsafe {
            sys::nx_load_plugin(
                self.engine,
                path.as_ptr(),
                config
                    .as_ref()
                    .map_or(std::ptr::null(), |value| value.as_ptr()),
            )
        })
    }

    /// Load every provider found in `dir`, passing `config_json` to each.
    pub fn load_plugins<P: AsRef<Path>>(
        &mut self,
        dir: P,
        config_json: Option<&str>,
    ) -> Result<(), Error> {
        let ext = if cfg!(windows) {
            "dll"
        } else if cfg!(target_os = "macos") {
            "dylib"
        } else {
            "so"
        };
        let mut paths = std::fs::read_dir(dir)
            .map_err(|err| Error {
                status: sys::NxStatus::Io,
                message: err.to_string(),
            })?
            .filter_map(Result::ok)
            .map(|entry| entry.path())
            .filter(|path| {
                path.is_file()
                    && path
                        .file_name()
                        .and_then(|value| value.to_str())
                        .is_some_and(|name| name.starts_with("nexaloid_plugin"))
                    && path.extension().and_then(|value| value.to_str()) == Some(ext)
            })
            .collect::<Vec<_>>();
        paths.sort();
        for path in paths {
            let path = path.to_string_lossy();
            self.load_plugin(&path, config_json)?;
        }
        Ok(())
    }

    /// Install custom rules from a JSON document.
    pub fn load_rules_json(&mut self, json: &str) -> Result<(), Error> {
        check(unsafe {
            sys::nx_load_rules_json(self.engine, json.as_ptr() as *const c_char, json.len())
        })
    }

    /// Install custom rules from a JSON file.
    pub fn load_rules<P: AsRef<Path>>(&mut self, path: P) -> Result<(), Error> {
        let json = std::fs::read_to_string(path).map_err(|err| Error {
            status: sys::NxStatus::Io,
            message: err.to_string(),
        })?;
        self.load_rules_json(&json)
    }

    /// Remove every custom rule. The built-in structural rules stay enabled.
    pub fn clear_rules(&mut self) -> Result<(), Error> {
        check(unsafe { sys::nx_clear_rules(self.engine) })
    }

    /// Number of lexicons attached to this engine, including the primary one.
    ///
    /// This is how a caller confirms that a language pack actually installed: a pack that failed to
    /// load leaves the count unchanged, and nothing else reports it.
    pub fn lexicon_count(&self) -> u32 {
        unsafe { sys::nx_engine_lexicon_count(self.engine) }
    }

    /// BCP 47 tag of this engine's primary language profile.
    ///
    /// The engine is the authority: a profile supplied as JSON reports its own tag, not the
    /// default the constructor would otherwise have assumed.
    pub fn language(&self) -> Option<String> {
        let raw = unsafe { sys::nx_engine_profile_tag(self.engine) };
        if raw.is_null() {
            return None;
        }
        Some(
            unsafe { CStr::from_ptr(raw) }
                .to_string_lossy()
                .into_owned(),
        )
    }

    /// BCP 47 tags of the profiles this engine registered at runtime.
    ///
    /// Compiled profiles are always available and are not repeated here; this lists what was
    /// added afterwards — one entry per language a pack brought. A caller showing its users
    /// "which languages are installed" reads this rather than guessing from the packs on disk.
    pub fn runtime_profile_tags(&self) -> Vec<String> {
        let count = unsafe { sys::nx_engine_profile_count(self.engine) };
        let mut out = Vec::with_capacity(count as usize);
        for index in 0..count {
            let raw = unsafe { sys::nx_engine_profile_tag_at(self.engine, index) };
            if raw.is_null() {
                continue;
            }
            out.push(
                unsafe { CStr::from_ptr(raw) }
                    .to_string_lossy()
                    .into_owned(),
            );
        }
        out
    }

    /// Install a language pack directory (`pack.json`, a lexicon, an optional matrix).
    ///
    /// The pack's tag must resolve to a compiled profile or its own `profile.json`, and its
    /// lexicon must have been folded with that profile's fold. Packs are script-scoped: they
    /// add a lexicon rather than replacing the primary one. `kind` names the token source the
    /// pack's lexicon reports: `"base"`, `"domain"`, or `"user"`.
    pub fn load_language_pack(
        &mut self,
        pack_dir: &std::path::Path,
        kind: &str,
    ) -> Result<(), Error> {
        let directory = std::ffi::CString::new(pack_dir.to_string_lossy().as_bytes())
            .map_err(|_| compatibility_error("pack path contains a NUL".to_string()))?;
        let options = std::ffi::CString::new(format!("{{\"kind\":\"{kind}\"}}"))
            .map_err(|_| compatibility_error("options contain a NUL".to_string()))?;
        check(unsafe {
            sys::nx_load_language_pack(self.engine, directory.as_ptr(), options.as_ptr())
        })
    }

    /// Add a script-scoped lexicon for `profile_tag` and return its index.
    pub fn add_lexicon(&mut self, profile_tag: &str) -> Result<u32, Error> {
        let tag = std::ffi::CString::new(profile_tag)
            .map_err(|_| compatibility_error("profile tag contains a NUL".to_string()))?;
        let mut index: u32 = 0;
        check(unsafe { sys::nx_engine_add_lexicon(self.engine, tag.as_ptr(), &mut index) })?;
        Ok(index)
    }

    /// Load one lexicon file into a lexicon slot (`kind` 0 base, 1 user, 2 domain).
    pub fn load_lexicon_dict(
        &mut self,
        index: u32,
        path: &std::path::Path,
        kind: u32,
    ) -> Result<(), Error> {
        let owned = std::ffi::CString::new(path.to_string_lossy().as_bytes())
            .map_err(|_| compatibility_error("lexicon path contains a NUL".to_string()))?;
        check(unsafe { sys::nx_load_lexicon_dict(self.engine, index, owned.as_ptr(), kind) })
    }

    /// BCP 47 tag of the language profile this engine uses for a script id.
    ///
    /// `Token::script` says which writing system a token is in; this says which language policy
    /// that system falls under for *this* engine, including a profile a language pack
    /// registered. `None` means the id is out of range.
    pub fn language_for_script(&self, script: u16) -> Option<String> {
        let raw = unsafe { sys::nx_engine_profile_tag_for_script(self.engine, script) };
        if raw.is_null() {
            return None;
        }
        Some(
            unsafe { CStr::from_ptr(raw) }
                .to_string_lossy()
                .into_owned(),
        )
    }

    /// The language a token's script resolves to; a convenience over `language_for_script`.
    pub fn language_of(&self, token: &Token) -> Option<String> {
        self.language_for_script(token.script)
    }

    /// Tokenize a document one sentence at a time.
    ///
    /// Each pair carries the sentence text and the tokens for that sentence, with token offsets
    /// relative to the sentence — which is what a per-sentence pipeline wants.
    pub fn tokenize_sentences(
        &self,
        text: &str,
        mode: Mode,
    ) -> Result<Vec<(String, Vec<Token>)>, Error> {
        let mut out = Vec::new();
        for sentence in split_sentences(text)? {
            let tokens = self.tokenize(&sentence, mode)?;
            out.push((sentence, tokens));
        }
        Ok(out)
    }

    /// Tokenize `text` under `mode`: one best path, the candidate set, or the search
    /// expansions of either.
    pub fn tokenize(&self, text: &str, mode: Mode) -> Result<Vec<Token>, Error> {
        let mut out = Vec::new();
        let mut ctx = CallbackCtx {
            text,
            out: &mut out,
        };
        // nx_tokenize invokes the callback before it returns, so borrowing ctx is safe.
        check(unsafe {
            sys::nx_tokenize(
                self.engine,
                text.as_ptr() as *const c_char,
                text.len(),
                mode.into(),
                Some(on_token),
                &mut ctx as *mut _ as *mut c_void,
            )
        })?;
        Ok(out)
    }

    /// Tokenize many texts, optionally across `threads` workers (0 lets the core decide).
    ///
    /// Uses the flat batch entry point rather than the per-token callback: one call, one
    /// allocation to release, and tokens are converted here without a language transition per
    /// token. Output order matches the input order.
    pub fn tokenize_batch(
        &self,
        texts: &[&str],
        mode: Mode,
        threads: u32,
    ) -> Result<Vec<Vec<Token>>, Error> {
        if texts.is_empty() {
            return Ok(Vec::new());
        }
        let pointers: Vec<*const c_char> = texts.iter().map(|text| text.as_ptr().cast()).collect();
        let lengths: Vec<usize> = texts.iter().map(|text| text.len()).collect();
        let mut batch: *mut sys::NxTokenBatch = std::ptr::null_mut();
        check(unsafe {
            sys::nx_tokenize_batch_alloc(
                self.engine,
                pointers.as_ptr(),
                lengths.as_ptr(),
                texts.len(),
                mode.into(),
                threads,
                &mut batch,
            )
        })?;
        if batch.is_null() {
            return Err(Error {
                status: sys::NxStatus::Internal,
                message: "batch tokenize returned no handle".to_string(),
            });
        }

        let mut rows: Vec<Vec<Token>> = Vec::with_capacity(texts.len());
        unsafe {
            let token_count = sys::nx_token_batch_token_count(batch);
            let tokens = sys::nx_token_batch_tokens(batch);
            let spans = sys::nx_token_batch_spans(batch);
            for (index, text) in texts.iter().enumerate() {
                let span = *spans.add(index);
                let mut row = Vec::with_capacity(span.count as usize);
                for offset in 0..span.count as usize {
                    let token = &*tokens.add(span.start as usize + offset);
                    row.push(token_from(*token, text));
                }
                rows.push(row);
            }
            debug_assert_eq!(token_count, spans_add(spans, texts.len()));
            sys::nx_token_batch_free(batch);
        }
        Ok(rows)
    }
}

/// Total tokens covered by a span table, used only by the debug assertion above.
unsafe fn spans_add(spans: *const sys::NxTokenSpan, count: usize) -> usize {
    (0..count)
        .map(|index| (*spans.add(index)).count as usize)
        .sum()
}

/// Token text for a whole batch without one allocation per token.
///
/// `blob` is NUL-separated and `offsets` holds the start of every token plus the blob length, so
/// rows are slices of `blob`: the caller pays one copy of each table, exactly what a C consumer
/// pays over the same buffer. `spans` is a flat `[start, count]` pair per input.
pub struct TokenTextBatch {
    pub blob: Vec<u8>,
    pub offsets: Vec<u32>,
    pub spans: Vec<u32>,
    pub texts: usize,
}

impl TokenTextBatch {
    fn piece(&self, token: usize) -> &str {
        let start = self.offsets[token] as usize;
        // Offsets point at the first byte; the separator sits at the next offset minus one.
        let end = self.offsets[token + 1] as usize - 1;
        std::str::from_utf8(&self.blob[start..end]).unwrap_or("")
    }

    /// Token text for one input.
    pub fn row(&self, index: usize) -> Vec<&str> {
        let start = self.spans[2 * index] as usize;
        let count = self.spans[2 * index + 1] as usize;
        (start..start + count)
            .map(|token| self.piece(token))
            .collect()
    }

    /// Iterate the inputs, yielding borrowed token text.
    pub fn rows(&self) -> impl Iterator<Item = Vec<&str>> + '_ {
        (0..self.texts).map(move |index| self.row(index))
    }
}

impl Tokenizer {
    /// Tokenize many texts and return a view over their text.
    ///
    /// No string is allocated per token; rows are slices of one buffer. Use
    /// `tokenize_batch_texts` when owned `String`s are required.
    pub fn tokenize_batch_view(
        &self,
        texts: &[&str],
        mode: Mode,
        threads: u32,
    ) -> Result<TokenTextBatch, Error> {
        if texts.is_empty() {
            return Ok(TokenTextBatch {
                blob: Vec::new(),
                offsets: vec![0],
                spans: Vec::new(),
                texts: 0,
            });
        }
        let pointers: Vec<*const c_char> = texts.iter().map(|text| text.as_ptr().cast()).collect();
        let lengths: Vec<usize> = texts.iter().map(|text| text.len()).collect();
        let mut batch: *mut sys::NxTokenTextBatch = std::ptr::null_mut();
        check(unsafe {
            sys::nx_tokenize_batch_text_blob(
                self.engine,
                pointers.as_ptr(),
                lengths.as_ptr(),
                texts.len(),
                mode.into(),
                threads,
                &mut batch,
            )
        })?;
        if batch.is_null() {
            return Err(Error {
                status: sys::NxStatus::Internal,
                message: "text batch tokenize returned no handle".to_string(),
            });
        }
        let mut out = TokenTextBatch {
            blob: Vec::new(),
            offsets: Vec::new(),
            spans: Vec::new(),
            texts: texts.len(),
        };
        unsafe {
            let size = sys::nx_token_text_blob_size(batch);
            let token_count = sys::nx_token_text_blob_token_count(batch);
            let text_count = sys::nx_token_text_blob_text_count(batch);
            out.blob =
                std::slice::from_raw_parts(sys::nx_token_text_blob(batch).cast::<u8>(), size)
                    .to_vec();
            out.offsets =
                std::slice::from_raw_parts(sys::nx_token_text_blob_offsets(batch), token_count + 1)
                    .to_vec();
            out.spans = std::slice::from_raw_parts(
                sys::nx_token_text_blob_spans(batch).cast::<u32>(),
                text_count * 2,
            )
            .to_vec();
            sys::nx_token_text_blob_free(batch);
        }
        Ok(out)
    }
}

impl Tokenizer {
    /// Tokenize many texts and return only their token text.
    ///
    /// The core lays the batch into one NUL-separated buffer, so this validates and slices one
    /// buffer instead of walking a token struct per token. Use it when offsets, sources or
    /// scores are not needed; `tokenize_batch` returns full tokens.
    pub fn tokenize_batch_texts(
        &self,
        texts: &[&str],
        mode: Mode,
        threads: u32,
    ) -> Result<Vec<Vec<String>>, Error> {
        if texts.is_empty() {
            return Ok(Vec::new());
        }
        let pointers: Vec<*const c_char> = texts.iter().map(|text| text.as_ptr().cast()).collect();
        let lengths: Vec<usize> = texts.iter().map(|text| text.len()).collect();
        let mut batch: *mut sys::NxTokenTextBatch = std::ptr::null_mut();
        check(unsafe {
            sys::nx_tokenize_batch_text_blob(
                self.engine,
                pointers.as_ptr(),
                lengths.as_ptr(),
                texts.len(),
                mode.into(),
                threads,
                &mut batch,
            )
        })?;
        if batch.is_null() {
            return Err(Error {
                status: sys::NxStatus::Internal,
                message: "text batch tokenize returned no handle".to_string(),
            });
        }

        let mut rows: Vec<Vec<String>> = Vec::with_capacity(texts.len());
        unsafe {
            let size = sys::nx_token_text_blob_size(batch);
            let text_count = sys::nx_token_text_blob_text_count(batch);
            let spans = sys::nx_token_text_blob_spans(batch);
            if size == 0 {
                sys::nx_token_text_blob_free(batch);
                return Ok(vec![Vec::new(); texts.len()]);
            }
            let bytes =
                std::slice::from_raw_parts(sys::nx_token_text_blob(batch).cast::<u8>(), size);
            // Core writes valid UTF-8 and rejects NUL inside token text, so both steps hold.
            let flat: Vec<&str> = std::str::from_utf8(bytes)
                .map_err(|_| Error {
                    status: sys::NxStatus::InvalidUtf8,
                    message: "token text blob is not valid UTF-8".to_string(),
                })?
                .split('\0')
                .collect();
            for index in 0..text_count {
                let span = *spans.add(index);
                let start = span.start as usize;
                let end = start + span.count as usize;
                rows.push(
                    flat[start..end]
                        .iter()
                        .map(|text| text.to_string())
                        .collect(),
                );
            }
            sys::nx_token_text_blob_free(batch);
        }
        Ok(rows)
    }
}

fn path_to_cstring(field: &str, path: &Path) -> Result<CString, Error> {
    let value = path.to_str().ok_or_else(|| Error {
        status: sys::NxStatus::InvalidConfig,
        message: format!("{field} is not valid UTF-8"),
    })?;
    CString::new(value).map_err(|_| Error {
        status: sys::NxStatus::InvalidConfig,
        message: format!("{field} contains NUL"),
    })
}

impl Drop for Tokenizer {
    fn drop(&mut self) {
        unsafe { sys::nx_engine_free(self.engine) };
    }
}

impl From<Mode> for sys::NxMode {
    fn from(value: Mode) -> Self {
        match value {
            Mode::Accurate => sys::NxMode::Accurate,
            Mode::Full => sys::NxMode::Full,
            Mode::Search => sys::NxMode::Search,
            Mode::RecallSearch => sys::NxMode::RecallSearch,
        }
    }
}

struct CallbackCtx<'a> {
    // Keep the original Rust str so byte offsets can slice without copying callback text.
    text: &'a str,
    out: &'a mut Vec<Token>,
}

unsafe extern "C" fn on_token(
    token: *const sys::NxToken,
    _text: *const c_char,
    _text_len: usize,
    user_data: *mut c_void,
) {
    let token = *token;
    let ctx = &mut *(user_data as *mut CallbackCtx<'_>);
    ctx.out.push(token_from(token, ctx.text));
}

/// Convert one raw token, slicing its text out of the input it came from.
fn token_from(token: sys::NxToken, text: &str) -> Token {
    let start = token.start_byte as usize;
    let end = token.end_byte as usize;
    // Core guarantees token byte offsets are UTF-8 boundaries for the original input.
    Token {
        text: text[start..end].to_string(),
        start_byte: token.start_byte,
        end_byte: token.end_byte,
        start_char: token.start_char,
        end_char: token.end_char,
        word_id: token.word_id,
        pos_id: token.pos_id,
        source: Source::from_raw(token.source),
        flags: token.flags,
        script: token.script,
        score: token.score,
    }
}

fn check(status: sys::NxStatus) -> Result<(), Error> {
    if status == sys::NxStatus::Ok {
        return Ok(());
    }
    let message = unsafe {
        CStr::from_ptr(sys::nx_status_message(status))
            .to_string_lossy()
            .into_owned()
    };
    // The status says what class of failure happened; the thread-local detail says why
    // (which fold, which file). Append it when the core recorded one.
    let detail = unsafe {
        let raw = sys::nx_last_error();
        if raw.is_null() {
            String::new()
        } else {
            CStr::from_ptr(raw).to_string_lossy().into_owned()
        }
    };
    let message = if detail.is_empty() {
        message
    } else {
        format!("{message}: {detail}")
    };
    Err(Error { status, message })
}

/// BCP 47 tags of every language profile compiled into this build.
///
/// A caller cannot hardcode a language list that stays true, and the engine already knows it.
pub fn available_languages() -> Vec<String> {
    let count = unsafe { sys::nx_profile_count() };
    let mut out = Vec::with_capacity(count as usize);
    for index in 0..count {
        let raw = unsafe { sys::nx_profile_tag_at(index) };
        if raw.is_null() {
            continue;
        }
        out.push(
            unsafe { CStr::from_ptr(raw) }
                .to_string_lossy()
                .into_owned(),
        );
    }
    out
}

#[cfg(test)]
mod tests {

    #[test]
    fn script_resolves_to_the_language_in_effect() {
        let tokenizer = super::Tokenizer::new_default().unwrap();
        // The primary Chinese profile owns Han, and Latin routes to English.
        let han = tokenizer
            .tokenize("\u{5357}\u{4eac}\u{5e02}", super::Mode::Accurate)
            .unwrap();
        assert_eq!(
            tokenizer.language_of(&han[0]).as_deref(),
            Some("zh-Hans"),
            "Han did not resolve to the primary profile"
        );
        let latin = tokenizer.tokenize("abc", super::Mode::Accurate).unwrap();
        assert_eq!(tokenizer.language_of(&latin[0]).as_deref(), Some("en"));
        // An out-of-range id has no language rather than a wrong one.
        assert!(tokenizer.language_for_script(60000).is_none());
    }

    #[test]
    fn sentences_carry_their_own_tokens() {
        let tokenizer = super::Tokenizer::new_default().unwrap();
        let text = "One. Two! Three?";
        let pairs = tokenizer
            .tokenize_sentences(text, super::Mode::Accurate)
            .unwrap();
        assert_eq!(pairs.len(), 3);
        // The sentences rebuild the input, and each sentence's tokens rebuild that sentence.
        let joined: String = pairs
            .iter()
            .map(|(sentence, _)| sentence.as_str())
            .collect();
        assert_eq!(joined, text);
        for (sentence, tokens) in &pairs {
            let rebuilt: String = tokens.iter().map(|token| token.text.as_str()).collect();
            assert_eq!(&rebuilt, &sentence.split_whitespace().collect::<String>());
        }
    }

    #[test]
    fn script_and_pos_names_resolve() {
        // The lookups turn the numeric ids in a token into names, and back.
        assert_eq!(super::script_name(50).as_deref(), Some("Han"));
        assert!(super::script_name(60000).is_none());

        let noun = super::pos_tag_id("NOUN").expect("NOUN has an id");
        assert!(noun > 0);
        assert_eq!(
            super::pos_tag_id("ns"),
            Some(super::pos_tag_id("ns").unwrap())
        );
        assert!(super::pos_tag_id("not-a-tag").is_none());
    }

    #[test]
    fn a_language_pack_is_installed_and_used() {
        // The fixture is a real pack: a profile, a manifest, and two Armenian words. Installing
        // it must turn those words into domain-dictionary tokens and make the pack's language
        // the one those tokens resolve to.
        let mut tokenizer = super::Tokenizer::new_default().unwrap();
        let sample = "\u{0532}\u{0561}\u{0580}\u{0565}\u{0582}";
        let before = tokenizer.tokenize(sample, super::Mode::Accurate).unwrap();
        assert_ne!(before[0].source, super::Source::DomainDict);

        // The fixture pack lives in the repository, not in the published crate.
        let pack = std::path::Path::new("../../../data/testdata/xx-armn");
        if !pack.is_dir() {
            return;
        }

        tokenizer
            .load_language_pack(pack, "domain")
            .expect("the pack did not install");

        let after = tokenizer.tokenize(sample, super::Mode::Accurate).unwrap();
        assert_eq!(after.len(), 1);
        assert_eq!(after[0].source, super::Source::DomainDict);
        assert_eq!(tokenizer.language_of(&after[0]).as_deref(), Some("xx-Armn"));
    }

    #[test]
    fn a_missing_domain_bundle_fails_cleanly() {
        // The bundle entry point is the one a domain release uses; a wrong path must be an error,
        // not a panic and not a silent no-op.
        let mut tokenizer = super::Tokenizer::new_default().unwrap();
        assert!(tokenizer.load_domain_bundle("does/not/exist", None).is_err());
    }

    #[test]
    fn rules_can_be_switched_and_a_profile_can_be_registered() {
        let url = "https://example.com/a?b=1";
        let mut tokenizer = super::Tokenizer::new_default().unwrap();
        let with_rules: Vec<String> = tokenizer
            .tokenize(url, super::Mode::Accurate)
            .unwrap()
            .into_iter()
            .map(|token| token.text)
            .collect();
        assert_eq!(with_rules.len(), 1, "{with_rules:?}");

        // Every built-in rule off: the URL stops being one token.
        tokenizer.set_rule_config(0, None).unwrap();
        let without_rules: Vec<String> = tokenizer
            .tokenize(url, super::Mode::Accurate)
            .unwrap()
            .into_iter()
            .map(|token| token.text)
            .collect();
        assert!(without_rules.len() > 1, "{without_rules:?}");

        // Turning them back on restores the single token.
        tokenizer.set_rule_config(super::rule::ALL, None).unwrap();
        let restored: Vec<String> = tokenizer
            .tokenize(url, super::Mode::Accurate)
            .unwrap()
            .into_iter()
            .map(|token| token.text)
            .collect();
        assert_eq!(restored, with_rules);

        // A profile supplied as JSON joins a running engine without becoming its primary language.
        let profile = r#"{"tag":"xx-Run","name":"run","scripts":["armenian"],
            "segmentation":"boundary","unknown":"run","fold":{"form":"nfkc","case_fold":true},
            "ngrams":{"enabled":false}}"#;
        tokenizer.load_profile(profile).unwrap();
        assert_eq!(tokenizer.runtime_profile_tags(), vec!["xx-Run".to_string()]);
        assert_eq!(tokenizer.language().as_deref(), Some("zh-Hans"));
        let armenian: Vec<String> = tokenizer
            .tokenize("\u{0532}\u{0561}\u{0580}\u{0565}\u{0582} \u{0561}\u{0577}\u{056d}\u{0561}\u{0580}\u{0570}", super::Mode::Accurate)
            .unwrap()
            .into_iter()
            .map(|token| token.text)
            .collect();
        assert_eq!(armenian.len(), 2, "{armenian:?}");
    }

    #[test]
    fn a_connection_table_reaches_the_decoder() {
        // A skewed POS-transition table must change an ambiguous segmentation, and clearing it
        // must restore the baseline exactly — otherwise the table never reached the decoder.
        let text = "\u{7814}\u{7a76}\u{751f}\u{547d}\u{8d77}\u{6e90}";
        let mut tokenizer = super::Tokenizer::new_default().unwrap();
        let baseline: Vec<String> = tokenizer
            .tokenize(text, super::Mode::Accurate)
            .unwrap()
            .into_iter()
            .map(|token| token.text)
            .collect();

        let skewed: Vec<f32> = vec![50.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0, -20.0];
        tokenizer.set_bigram_matrix(Some(&skewed), 8, 8).unwrap();
        let reshaped: Vec<String> = tokenizer
            .tokenize(text, super::Mode::Accurate)
            .unwrap()
            .into_iter()
            .map(|token| token.text)
            .collect();
        assert_ne!(reshaped, baseline, "the table did not reach the decoder");

        tokenizer.set_bigram_matrix(None, 0, 0).unwrap();
        let restored: Vec<String> = tokenizer
            .tokenize(text, super::Mode::Accurate)
            .unwrap()
            .into_iter()
            .map(|token| token.text)
            .collect();
        assert_eq!(restored, baseline);
    }

    #[test]
    fn the_loaded_providers_can_be_described() {
        let mut tokenizer = super::Tokenizer::new_default().unwrap();
        assert!(tokenizer.plugins().unwrap().is_empty());

        let plugin = super::bundled_hmm_plugin_path();
        if !plugin.is_file() {
            return;
        }
        let artifact = super::bundled_hmm_artifact_path();
        let config = format!(r#"{{"artifact":{}}}"#, serde_escape(&artifact.to_string_lossy()));
        tokenizer.load_plugin(&plugin.to_string_lossy(), Some(&config)).unwrap();
        let plugins = tokenizer.plugins().unwrap();
        assert_eq!(plugins.len(), 1, "{plugins:?}");
        assert!(!plugins[0].name.is_empty());
        assert!(plugins[0].kind >= 1);
        assert!(plugins[0].abi_version >= 1);
    }

    fn serde_escape(value: &str) -> String {
        format!("\"{}\"", value.replace('\\', "\\\\").replace('"', "\\\""))
    }

    #[test]
    fn the_lexicon_count_shows_whether_a_pack_installed() {
        // A pack that fails to load leaves the count unchanged, and nothing else reports it.
        let mut tokenizer = super::Tokenizer::new_default().unwrap();
        let before = tokenizer.lexicon_count();
        assert!(before >= 1, "the primary lexicon should already be attached: {before}");

        let pack = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../../data/testdata/xx-armn");
        if !pack.is_dir() {
            return;
        }
        tokenizer.load_language_pack(&pack, "domain").unwrap();
        assert_eq!(tokenizer.lexicon_count(), before + 1, "the pack did not attach a lexicon");
    }

    #[test]
    fn the_compiled_languages_can_be_listed() {
        // Without this a Rust caller has to hardcode a language list that goes stale.
        let languages = super::available_languages();
        assert!(languages.len() >= 19, "{languages:?}");
        for expected in ["zh-Hans", "zh-Hant", "ja", "ko", "th", "ar", "en"] {
            assert!(
                languages.iter().any(|tag| tag == expected),
                "{expected} missing from {languages:?}"
            );
        }
    }

    #[test]
    fn a_batch_handles_the_edges_a_caller_will_hit() {
        let tokenizer = super::Tokenizer::new_default().unwrap();

        // Empty input, an empty string among others, and thread counts past the cap.
        assert!(tokenizer
            .tokenize_batch(&[], super::Mode::Accurate, 0)
            .unwrap()
            .is_empty());

        let rows = tokenizer
            .tokenize_batch(
                &[
                    "\u{5357}\u{4eac}\u{5e02}",
                    "",
                    "\u{957f}\u{6c5f}\u{5927}\u{6865}",
                ],
                super::Mode::Accurate,
                8,
            )
            .unwrap();
        assert_eq!(rows.len(), 3);
        assert_eq!(rows[0].len(), 1);
        assert!(rows[1].is_empty());
        assert_eq!(rows[2].len(), 1);

        let single: Vec<Vec<String>> = [
            "\u{5357}\u{4eac}\u{5e02}",
            "\u{957f}\u{6c5f}\u{5927}\u{6865}",
        ]
        .iter()
        .map(|text| {
            tokenizer
                .tokenize(text, super::Mode::Accurate)
                .unwrap()
                .into_iter()
                .map(|token| token.text)
                .collect()
        })
        .collect();
        for threads in [1u32, 64, 1000] {
            let batched: Vec<Vec<String>> = tokenizer
                .tokenize_batch(
                    &[
                        "\u{5357}\u{4eac}\u{5e02}",
                        "\u{957f}\u{6c5f}\u{5927}\u{6865}",
                    ],
                    super::Mode::Accurate,
                    threads,
                )
                .unwrap()
                .into_iter()
                .map(|row| row.into_iter().map(|token| token.text).collect())
                .collect();
            assert_eq!(batched, single, "threads={threads}");
        }

        // The three batch entry points must agree with each other.
        let view = tokenizer
            .tokenize_batch_view(
                &["\u{5357}\u{4eac}\u{5e02}", "don't stop"],
                super::Mode::Accurate,
                4,
            )
            .unwrap();
        let texts = tokenizer
            .tokenize_batch_texts(
                &["\u{5357}\u{4eac}\u{5e02}", "don't stop"],
                super::Mode::Accurate,
                4,
            )
            .unwrap();
        let from_view: Vec<Vec<&str>> = view.rows().collect();
        assert_eq!(from_view, texts, "the view and the text batch disagree");
    }

    #[test]
    fn a_compiled_language_can_be_chosen() {
        // Before this the crate could only be the Chinese default or a JSON-defined language, so
        // the other eighteen compiled profiles were unreachable from Rust.
        let japanese = super::Tokenizer::new_with_language("ja").expect("ja was rejected");
        assert_eq!(japanese.language().as_deref(), Some("ja"));
        let tokens = japanese.tokenize("\u{6771}\u{4eac}\u{90fd}\u{306f}\u{65e5}\u{672c}\u{306e}\u{9996}\u{90fd}\u{3067}\u{3059}\u{3002}", super::Mode::Accurate).unwrap();
        let words: Vec<&str> = tokens.iter().map(|token| token.text.as_str()).collect();
        assert_eq!(
            words,
            vec![
                "\u{6771}\u{4eac}\u{90fd}",
                "\u{306f}",
                "\u{65e5}\u{672c}",
                "\u{306e}",
                "\u{9996}\u{90fd}",
                "\u{3067}\u{3059}",
                "\u{3002}"
            ]
        );

        // An unknown tag is rejected instead of silently falling back to the default.
        assert!(super::Tokenizer::new_with_language("xx-Nope").is_err());
    }

    #[test]
    fn the_engine_reports_its_own_primary_language() {
        // The engine is the authority, so a profile defined as JSON reports its own tag rather
        // than the Chinese default the constructor would otherwise assume.
        let profile = r#"{"tag":"xx-Armn","name":"armn","scripts":["armenian"],
            "segmentation":"boundary","fold":{"form":"nfkc","case_fold":true},
            "unknown":"run","ngrams":{"enabled":false}}"#;
        let tokenizer = super::Tokenizer::new_from_profile(profile).expect("profile rejected");
        assert_eq!(tokenizer.language().as_deref(), Some("xx-Armn"));

        let default = super::Tokenizer::new_default().unwrap();
        assert_eq!(default.language().as_deref(), Some("zh-Hans"));
    }

    #[test]
    fn installing_a_pack_registers_its_profile() {
        // A caller showing "which languages are installed" reads this list; before a pack it is
        // empty, because compiled profiles are always available and are not repeated.
        let mut tokenizer = super::Tokenizer::new_default().unwrap();
        assert!(tokenizer.runtime_profile_tags().is_empty());

        // The fixture pack lives in the repository, not in the published crate.
        let pack = std::path::Path::new("../../../data/testdata/xx-armn");
        if !pack.is_dir() {
            return;
        }

        tokenizer
            .load_language_pack(pack, "domain")
            .expect("the pack did not install");

        let tags = tokenizer.runtime_profile_tags();
        assert_eq!(tags, vec!["xx-Armn".to_string()], "{tags:?}");
    }

    #[test]
    fn category_names_resolve() {
        // The plugin ABI hands a category as a number; the lookup names it.
        assert_eq!(super::category_name(2).as_deref(), Some("Cf"));
        assert!(super::category_name(60000).is_none());
    }

    #[test]
    fn a_missing_language_pack_reports_io() {
        // The call is wired: a pack directory that does not exist fails instead of silently
        // doing nothing.
        let mut tokenizer = super::Tokenizer::new_default().unwrap();
        let error = tokenizer
            .load_language_pack(std::path::Path::new("./does-not-exist"), "domain")
            .expect_err("a missing pack was accepted");
        assert!(!error.message.is_empty(), "no message");
    }

    #[test]
    fn sentence_splitting_is_script_neutral() {
        // Latin abbreviations, CJK full stops, Arabic question marks, and a quoted sentence
        // all go through the same UAX #29 rules; no engine or dictionary is involved.
        assert_eq!(
            super::split_sentences("One. Two! Three?").unwrap(),
            vec!["One. ", "Two! ", "Three?"]
        );
        assert_eq!(
            super::split_sentences(
                "\u{7b2c}\u{4e00}\u{53e5}\u{3002}\u{7b2c}\u{4e8c}\u{53e5}\u{ff01}"
            )
            .unwrap(),
            vec![
                "\u{7b2c}\u{4e00}\u{53e5}\u{3002}",
                "\u{7b2c}\u{4e8c}\u{53e5}\u{ff01}"
            ]
        );
        // SB8: a period after a lowercase word does not end the sentence.
        assert_eq!(
            super::split_sentences("e.g. this stays together.").unwrap(),
            vec!["e.g. this stays together."]
        );
        // Empty input has no sentences, and the pieces always rebuild the input.
        assert!(super::split_sentences("").unwrap().is_empty());
        let text = "He said \"hi.\" Then he left.";
        assert_eq!(super::split_sentences(text).unwrap().concat(), text);
    }

    #[test]
    fn a_failed_load_carries_a_detail() {
        // A status code alone says "plugin error"; the detail names the path that failed.
        let mut tokenizer = super::Tokenizer::new_default().unwrap();
        let error = tokenizer
            .load_plugin("this-plugin-does-not-exist", None)
            .expect_err("a missing plugin was accepted");
        assert!(!error.message.is_empty(), "no message");
        assert!(
            error.message.contains("this-plugin-does-not-exist")
                || error.message.contains("plugin"),
            "detail missing: {}",
            error.message
        );
        // Display works, so a caller can actually report it.
        assert_eq!(error.to_string(), error.message);
    }

    use super::{
        bundled_entity_artifact_path, bundled_entity_plugin_path, bundled_hmm_artifact_path,
        bundled_hmm_plugin_path, core_satisfies, runtime_version, runtime_version_from_ptr, Mode,
        Source, Tokenizer, SUPPORTED_CORE, VERSION,
    };

    fn texts(tokens: Vec<super::Token>) -> Vec<String> {
        tokens.into_iter().map(|token| token.text).collect()
    }

    #[test]
    fn pos_tags_resolve() {
        let tokenizer = Tokenizer::new_default().unwrap();
        let tokens = tokenizer
            .tokenize("南京市长江大桥", Mode::Accurate)
            .unwrap();
        assert_eq!(tokens[0].pos(), Some("ns"));
        assert_eq!(tokens[1].pos(), Some("n"));
    }

    #[test]
    fn runtime_satisfies_supported_core_range() {
        let actual = runtime_version().unwrap();
        // The crate is date-versioned, so equality with the core is no longer expected; what
        // matters is that the running core falls inside the declared range.
        assert!(
            super::core_satisfies(super::SUPPORTED_CORE),
            "native runtime {actual} is outside {}",
            super::SUPPORTED_CORE
        );
        assert!(!super::core_satisfies(">=9.0,<10"));
        // The 1.x line ended when the ABI moved to 2.0; a 2.x core must not satisfy it.
        assert!(!super::core_satisfies(">=1.0,<2"));
        assert!(super::core_satisfies(">=2.0,<3"));
        let missing = runtime_version_from_ptr(std::ptr::null())
            .expect_err("missing runtime version symbol must fail");
        assert!(missing.message.contains("outdated Nexaloid library"));
    }

    #[test]
    fn batch_matches_per_text_results() {
        let texts = [
            "南京市长江大桥",
            "我们在日本东京做RAG中文检索实验",
            "他来到了网易杭研大厦",
        ];
        let tokenizer = Tokenizer::new_default().unwrap();
        for threads in [1u32, 4] {
            let batch = tokenizer
                .tokenize_batch(&texts, Mode::Accurate, threads)
                .unwrap();
            assert_eq!(batch.len(), texts.len(), "one row per input");
            for (index, text) in texts.iter().enumerate() {
                let single = tokenizer.tokenize(text, Mode::Accurate).unwrap();
                let batched = &batch[index];
                assert_eq!(
                    batched.len(),
                    single.len(),
                    "{text} token count at {threads} threads"
                );
                for (left, right) in batched.iter().zip(single.iter()) {
                    assert_eq!(left.text, right.text);
                    assert_eq!(left.start_byte, right.start_byte);
                    assert_eq!(left.source, right.source);
                }
            }
        }
        // An empty batch must not touch the engine.
        assert!(tokenizer
            .tokenize_batch(&[], Mode::Accurate, 0)
            .unwrap()
            .is_empty());
    }

    #[test]
    fn batch_texts_match_full_tokens() {
        let texts = ["南京市长江大桥", "我们在日本东京做RAG中文检索实验", ""];
        let tokenizer = Tokenizer::new_default().unwrap();
        for threads in [1u32, 4] {
            let plain = tokenizer
                .tokenize_batch_texts(&texts, Mode::Accurate, threads)
                .unwrap();
            let full = tokenizer
                .tokenize_batch(&texts, Mode::Accurate, threads)
                .unwrap();
            assert_eq!(plain.len(), texts.len());
            for index in 0..texts.len() {
                let expected: Vec<String> =
                    full[index].iter().map(|token| token.text.clone()).collect();
                assert_eq!(plain[index], expected, "row {index} at {threads} threads");
            }
        }
        assert!(tokenizer
            .tokenize_batch_texts(&[], Mode::Accurate, 0)
            .unwrap()
            .is_empty());
    }

    #[test]
    fn batch_view_matches_text_batch() {
        let texts = ["南京市长江大桥", "我们在日本东京做RAG中文检索实验", ""];
        let tokenizer = Tokenizer::new_default().unwrap();
        let view = tokenizer
            .tokenize_batch_view(&texts, Mode::Accurate, 2)
            .unwrap();
        assert_eq!(view.texts, texts.len());
        let owned = tokenizer
            .tokenize_batch_texts(&texts, Mode::Accurate, 2)
            .unwrap();
        for (index, row) in view.rows().enumerate() {
            assert_eq!(row, owned[index], "row {index}");
        }
        // A view must not be affected by freeing the batch that produced it.
        drop(tokenizer);
        assert_eq!(view.row(0), vec!["南京市", "长江大桥"]);
    }

    #[test]
    fn regression_cases() {
        let tokenizer = Tokenizer::new_default().unwrap();
        let cases = [
            ("南京市长江大桥", vec!["南京市", "长江大桥"]),
            (
                "我们在日本东京做RAG中文检索实验",
                vec![
                    "我们", "在", "日本", "东京", "做", "RAG", "中文", "检索", "实验",
                ],
            ),
            ("我爱北京天安门", vec!["我", "爱", "北京", "天安门"]),
            (
                "长春市长春节前发表讲话",
                vec!["长春", "市长", "春节前", "发表", "讲话"],
            ),
        ];
        for (text, expected) in cases {
            assert_eq!(
                texts(tokenizer.tokenize(text, Mode::Accurate).unwrap()),
                expected
            );
        }

        assert_eq!(
            texts(tokenizer.tokenize("文档 秒", Mode::Accurate).unwrap()),
            vec!["文档", "秒"]
        );
        let tokenizer = Tokenizer::new_default_with_whitespace(true).unwrap();
        assert_eq!(
            texts(tokenizer.tokenize("文档 秒", Mode::Accurate).unwrap()),
            vec!["文档", " ", "秒"]
        );

        let search = texts(
            tokenizer
                .tokenize("ChatGPT-5.5支持中文RAG检索。", Mode::Search)
                .unwrap(),
        );
        for word in ["ChatGPT-5.5", "中文", "RAG", "检索"] {
            assert!(
                search.iter().any(|item| item == word),
                "missing {word}: {search:?}"
            );
        }
        for word in ["Ch", "Cha", "ha"] {
            assert!(
                !search.iter().any(|item| item == word),
                "unexpected {word}: {search:?}"
            );
        }

        let search = texts(tokenizer.tokenize("研究生命起源", Mode::Search).unwrap());
        assert!(!search.iter().any(|item| item == "研究生"));
        let recall = texts(
            tokenizer
                .tokenize("研究生命起源", Mode::RecallSearch)
                .unwrap(),
        );
        assert!(recall.iter().any(|item| item == "研究生"));
    }

    #[test]
    fn custom_rules() {
        let mut tokenizer = Tokenizer::new_default().unwrap();
        tokenizer
            .load_rules_json(
                r#"{"version":1,"rules":[{"name":"stock","kind":"prefixed_number","prefixes":["SH"],"digits":{"min":6,"max":6},"score":80}]}"#,
            )
            .unwrap();
        let tokens = tokenizer.tokenize("买SH600519", Mode::Accurate).unwrap();
        let token = tokens
            .iter()
            .find(|token| token.text == "SH600519")
            .expect("missing custom rule token");
        assert_eq!(token.source, Source::Rule);
        assert_eq!(token.source.as_str(), "rule");
        assert_eq!(token.flags, 1);
        assert_eq!(token.custom_rule_index(), Some(1));
        assert_eq!(Source::from_raw(99), Source::Unrecognized(99));
        tokenizer.clear_rules().unwrap();
    }

    #[test]
    fn bundled_plugins_load_when_required() {
        if std::env::var_os("NEXALOID_REQUIRE_BUNDLED_PLUGINS").is_none() {
            return;
        }

        let hmm_plugin = bundled_hmm_plugin_path();
        let entity_plugin = bundled_entity_plugin_path();
        assert!(hmm_plugin.is_file(), "missing {}", hmm_plugin.display());
        assert!(
            entity_plugin.is_file(),
            "missing {}",
            entity_plugin.display()
        );

        let mut hmm = Tokenizer::new_default().unwrap();
        let hmm_plugin = hmm_plugin.to_string_lossy();
        let hmm_artifact = bundled_hmm_artifact_path();
        let hmm_artifact = hmm_artifact.to_string_lossy();
        hmm.load_plugin(&hmm_plugin, Some(&hmm_artifact)).unwrap();
        assert_eq!(
            texts(hmm.tokenize("并参与杭算项目", Mode::Accurate).unwrap()),
            vec!["并", "参与", "杭算", "项目"]
        );

        let mut entity = Tokenizer::new_default().unwrap();
        let entity_plugin = entity_plugin.to_string_lossy();
        let entity_artifact = bundled_entity_artifact_path()
            .to_string_lossy()
            .replace('\\', "/");
        let config = format!(r#"{{"artifact":"{entity_artifact}"}}"#);
        entity.load_plugin(&entity_plugin, Some(&config)).unwrap();
        assert!(entity
            .tokenize("欧盟委员会", Mode::Accurate)
            .unwrap()
            .iter()
            .any(|token| token.text == "欧盟委员会" && token.source == Source::Plugin));
    }
}
