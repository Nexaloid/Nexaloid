#pragma once

// <cstdint> and <cstddef> are required for std::uint32_t and std::size_t below. They were missing
// for many rounds: MSVC pulls them in transitively, so the header only failed on Linux, where g++
// does not.
#include <cstddef>
#include <cstdint>

#include <exception>
#include <fstream>
#include <iterator>
#include <stdexcept>
#include <utility>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "nexaloid.h"

namespace nexaloid {

enum class Mode {
    Accurate = NX_MODE_ACCURATE,
    Full = NX_MODE_FULL,
    Search = NX_MODE_SEARCH,
    RecallSearch = NX_MODE_RECALL_SEARCH,
};

enum class Source : uint16_t {
    BaseDict = NX_SOURCE_BASE_DICT,
    UserDict = NX_SOURCE_USER_DICT,
    DomainDict = NX_SOURCE_DOMAIN_DICT,
    Rule = NX_SOURCE_RULE,
    Unknown = NX_SOURCE_UNKNOWN,
    Plugin = NX_SOURCE_PLUGIN,
};

inline const char* source_name(Source source) noexcept {
    switch (source) {
    case Source::BaseDict: return "base_dict";
    case Source::UserDict: return "user_dict";
    case Source::DomainDict: return "domain_dict";
    case Source::Rule: return "rule";
    case Source::Unknown: return "unknown";
    case Source::Plugin: return "plugin";
    default: return "unrecognized";
    }
}

struct Token {
    std::string text;
    uint32_t start_byte;
    uint32_t end_byte;
    uint32_t start_char;
    uint32_t end_char;
    uint32_t word_id;
    uint16_t pos_id;
    Source source;
    uint16_t flags;
    uint16_t script; /* writing system of the first cluster */
    float score;
};

/// Version string of the native library this header compiled against.
///
/// Checking it is how a stale bundled binary is diagnosed.
inline std::string runtime_version() {
    const char* version = nx_runtime_version();
    return version == nullptr ? std::string() : std::string(version);
}

/// Whether the loaded native library satisfies a semver range such as ">=2.0,<3".
inline bool core_satisfies(const char* required) {
    return nx_core_satisfies(required) != 0;
}

/// Writing-system name for a script id, e.g. "Han"; empty when the id is out of range.
///
/// The counterpart of `Token::script`, so a caller needs no table of its own.
inline std::string script_name(uint16_t script) {
    const char* name = nx_script_name(script);
    return name == nullptr ? std::string() : std::string(name);
}

/// UCD General_Category name for a category value ("Ll", "Nd", "Mn"); empty when out of range.
///
/// A plugin ABI callback receives the category as a number; this resolves it without the
/// plugin carrying its own table.
inline std::string category_name(uint16_t category) {
    const char* name = nx_category_name(category);
    return name == nullptr ? std::string() : std::string(name);
}

/// Stable id for a POS tag name ("NOUN", "ns"); 0 when the name is unknown.
inline uint16_t pos_tag_id(std::string_view name) {
    const std::string owned(name);
    return nx_pos_tag_id(owned.c_str());
}

inline const char* pos_tag_name(uint16_t pos_id) {
    return nx_pos_tag_name(pos_id);
}

class Error : public std::runtime_error {
public:
    explicit Error(NxStatus status)
        : std::runtime_error(detailFor(status)), status_(status) {}

private:
    // The status says what class of failure happened; the thread-local detail says why.
    static std::string detailFor(NxStatus status) {
        std::string message = nx_status_message(status);
        const char *detail = nx_last_error();
        if (detail != nullptr && detail[0] != '\0') {
            message += ": ";
            message += detail;
        }
        return message;
    }

public:

    NxStatus status() const { return status_; }

private:
    NxStatus status_;
};

/// Split text into sentences with the UAX #29 rules. Defined at the end of this header.
std::vector<std::string> split_sentences(const std::string& text);

/// Per-call state for the batch callback. The callback hands over the whole input, so a token's
/// text is a byte range inside `texts[text_index]` — no copy of the input is kept alive on the
/// C side.
struct BatchTarget {
    const std::vector<std::string>* texts = nullptr;
    const std::vector<const char*>* pointers = nullptr;
    std::vector<std::vector<Token>> rows;
};

inline void on_batch_token(
    std::uint32_t text_index,
    const NxToken* token,
    const char* /*text*/,
    std::size_t /*text_len*/,
    void* user_data) {
    auto* target = static_cast<BatchTarget*>(user_data);
    if (target == nullptr || target->texts == nullptr || text_index >= target->texts->size()) {
        return;
    }
    if (target->rows.size() <= text_index) {
        target->rows.resize(text_index + 1);
    }
    const std::string& source = (*(target->texts))[text_index];
    target->rows[text_index].push_back(Token{
        source.substr(token->start_byte, token->end_byte - token->start_byte),
        token->start_byte,
        token->end_byte,
        token->start_char,
        token->end_char,
        token->word_id,
        token->pos_id,
        static_cast<Source>(token->source),
        token->flags,
        token->script,
        token->score,
    });
}

class Tokenizer {
public:
    explicit Tokenizer(const NxConfig& supplied = NxConfig{}) {
    // A zeroed NxConfig leaves plugins off; plugins are the default behaviour.
    NxConfig config = supplied;
    config.enable_plugins = 1;
        NxStatus status = nx_engine_new(&config, &engine_);
        if (status != NX_OK) {
            throw Error(status);
        }
    }

    ~Tokenizer() {
        nx_engine_free(engine_);
    }

    // The wrapper owns exactly one native engine handle; copying would double-free it.
    Tokenizer(const Tokenizer&) = delete;
    Tokenizer& operator=(const Tokenizer&) = delete;

    Tokenizer(Tokenizer&& other) noexcept : engine_(other.engine_) {
        other.engine_ = nullptr;
    }

    Tokenizer& operator=(Tokenizer&& other) noexcept {
        if (this != &other) {
            nx_engine_free(engine_);
            engine_ = other.engine_;
            other.engine_ = nullptr;
        }
        return *this;
    }

    void add_word(std::string_view word, float score = 10.0f, uint16_t pos_id = 0) {
        NxStatus status = nx_add_word(engine_, word.data(), word.size(), 0, score, pos_id);
        if (status != NX_OK) {
            throw Error(status);
        }
    }

    void load_userdict(const char* path) {
        NxStatus status = nx_reload_user_dict(engine_, path);
        if (status != NX_OK) {
            throw Error(status);
        }
    }

    void load_plugin(const char* path, const char* config_json = nullptr) {
        NxStatus status = nx_load_plugin(engine_, path, config_json);
        if (status != NX_OK) {
            throw Error(status);
        }
    }

    void load_rules_json(std::string_view json) {
        NxStatus status = nx_load_rules_json(engine_, json.data(), json.size());
        if (status != NX_OK) {
            throw Error(status);
        }
    }

    void load_rules(const char* path) {
        std::ifstream file(path);
        if (!file) {
            throw std::runtime_error("failed to open rules file");
        }
        std::string json((std::istreambuf_iterator<char>(file)), std::istreambuf_iterator<char>());
        load_rules_json(json);
    }

    void clear_rules() {
        NxStatus status = nx_clear_rules(engine_);
        if (status != NX_OK) {
            throw Error(status);
        }
    }

    std::vector<Token> tokenize(std::string_view text, Mode mode = Mode::Accurate) {
        std::vector<Token> out;
        CallbackData data{&out, nullptr};
        // C ABI callbacks are synchronous, so stack-owned CallbackData is safe here.
        NxStatus status = nx_tokenize(
            engine_,
            text.data(),
            text.size(),
            static_cast<NxMode>(mode),
            &Tokenizer::on_token,
            &data);
        if (data.exception) {
            std::rethrow_exception(data.exception);
        }
        if (status != NX_OK) {
            throw Error(status);
        }
        return out;
    }

    /// Tokenize a batch, using `threads` workers (0 lets the core choose).
    ///
    /// Results come back in input order regardless of how the work was scheduled. Loading a
    /// plugin forces a single worker, because plugin thread safety is not part of the ABI.
    std::vector<std::vector<Token>> tokenize_batch(
        const std::vector<std::string>& texts,
        Mode mode = Mode::Accurate,
        std::uint32_t threads = 0) const {
        if (texts.empty()) {
            return {};
        }
        std::vector<const char*> pointers;
        std::vector<std::size_t> lengths;
        pointers.reserve(texts.size());
        lengths.reserve(texts.size());
        for (const auto& text : texts) {
            pointers.push_back(text.data());
            lengths.push_back(text.size());
        }

        BatchTarget target{&texts, &pointers};
        const NxStatus status = nx_tokenize_batch(
            engine_,
            pointers.data(),
            lengths.data(),
            texts.size(),
            static_cast<NxMode>(mode),
            threads,
            &on_batch_token,
            &target);
        if (status != NX_OK) {
            throw Error(status);
        }
        return std::move(target.rows);
    }

    /// Load a published domain release bundle in one call.
    ///
    /// The bundle is a directory with `release.json` plus the dictionary and entity artifacts it
    /// names. This reads the manifest, checks the running core against `compat.core`, loads the
    /// domain dictionary with domain provenance, and loads each provider the bundle declares using
    /// the config it carries.
    void load_domain_bundle(const char* release_dir, const char* options_json = nullptr) {
        const NxStatus status = nx_load_domain_bundle(engine_, release_dir, options_json);
        if (status != NX_OK) {
            throw Error(status);
        }
    }

    /// Register a language profile supplied as JSON, and route its scripts to it.
    ///
    /// This is how a language that exists only as data joins an engine that is already running.
    void load_profile(std::string_view profile_json) {
        const NxStatus status = nx_load_profile(
            engine_,
            reinterpret_cast<const uint8_t*>(profile_json.data()),
            profile_json.size());
        if (status != NX_OK) {
            throw Error(status);
        }
    }

    /// Configure which built-in rules run, and optionally override their scores.
    ///
    /// `enabled_mask` uses `1 << NxRuleId`; `scores`, when given, is in rule-id order.
    void set_rule_config(std::uint32_t enabled_mask, const std::vector<float>& scores = {}) {
        const float* pointer = scores.empty() ? nullptr : scores.data();
        const NxStatus status = nx_set_rule_config(engine_, enabled_mask, pointer, scores.size());
        if (status != NX_OK) {
            throw Error(status);
        }
    }

    /// A batch of token text living in one buffer, sliced lazily.
    ///
    /// The flat token batch costs one struct walk per token; this layout arrives as a single
    /// buffer, so a caller copies it once and slices. Measured at roughly twice the throughput of
    /// the object path for the same inputs.
    class TextBatch {
    public:
        TextBatch() = default;
        explicit TextBatch(NxTokenTextBatch* batch) : batch_(batch) {}
        TextBatch(TextBatch&& other) noexcept : batch_(other.batch_) { other.batch_ = nullptr; }
        TextBatch& operator=(TextBatch&& other) noexcept {
            if (this != &other) {
                reset();
                batch_ = other.batch_;
                other.batch_ = nullptr;
            }
            return *this;
        }
        TextBatch(const TextBatch&) = delete;
        TextBatch& operator=(const TextBatch&) = delete;
        ~TextBatch() { reset(); }

        void reset() {
            if (batch_ != nullptr) {
                nx_token_text_blob_free(batch_);
                batch_ = nullptr;
            }
        }

        /// Number of inputs the batch covers.
        std::size_t text_count() const { return nx_token_text_blob_text_count(batch_); }
        /// Total tokens across every input.
        std::size_t token_count() const { return nx_token_text_blob_token_count(batch_); }
        /// Bytes in the token-text buffer.
        std::size_t size() const { return batch_ == nullptr ? 0 : nx_token_text_blob_size(batch_); }

        /// Token text of one input, as views into the batch buffer.
        std::vector<std::string_view> row(std::size_t index) const {
            if (batch_ == nullptr || index >= text_count()) {
                return {};
            }
            const NxTokenSpan* spans = nx_token_text_blob_spans(batch_);
            const std::uint32_t* offsets = nx_token_text_blob_offsets(batch_);
            const char* blob = nx_token_text_blob(batch_);
            const NxTokenSpan span = spans[index];
            std::vector<std::string_view> out;
            out.reserve(span.count);
            const std::size_t buffer_size = size();
            for (std::uint32_t token = span.start; token < span.start + span.count; ++token) {
                // Each entry is NUL-terminated in the buffer, and offsets carry one extra entry.
                const std::size_t end = offsets[token + 1];
                if (end > buffer_size) {
                    break;
                }
                out.emplace_back(blob + offsets[token], end - offsets[token] - 1);
            }
            return out;
        }

        /// Every row, in input order.
        std::vector<std::vector<std::string_view>> rows() const {
            std::vector<std::vector<std::string_view>> out;
            out.reserve(text_count());
            for (std::size_t index = 0; index < text_count(); ++index) {
                out.push_back(row(index));
            }
            return out;
        }

    private:
        NxTokenTextBatch* batch_ = nullptr;
    };

    /// Tokenize a batch into one text buffer, with `threads` workers (0 lets the core choose).
    TextBatch tokenize_batch_texts(
        const std::vector<std::string>& texts,
        Mode mode = Mode::Accurate,
        std::uint32_t threads = 0) const {
        if (texts.empty()) {
            return TextBatch();
        }
        std::vector<const char*> pointers;
        std::vector<std::size_t> lengths;
        pointers.reserve(texts.size());
        lengths.reserve(texts.size());
        for (const auto& text : texts) {
            pointers.push_back(text.data());
            lengths.push_back(text.size());
        }
        NxTokenTextBatch* batch = nullptr;
        const NxStatus status = nx_tokenize_batch_text_blob(
            engine_,
            pointers.data(),
            lengths.data(),
            texts.size(),
            static_cast<NxMode>(mode),
            threads,
            &batch);
        if (status != NX_OK) {
            throw Error(status);
        }
        return TextBatch(batch);
    }

    /// Install a connection-cost table indexed by POS class.
    ///
    /// `costs` is row-major `rows * cols`; entry `[left][right]` is added when a word whose POS
    /// id is `left` is followed by one whose POS id is `right`. Class 0 covers rule and unknown
    /// edges. Passing an empty vector clears the table and returns the decoder to its unigram
    /// fast path.
    void set_bigram_matrix(const std::vector<float>& costs, std::uint32_t rows, std::uint32_t cols) {
        if (!costs.empty() && costs.size() != static_cast<std::size_t>(rows) * cols) {
            throw std::invalid_argument("bigram matrix size does not match rows * cols");
        }
        const float* pointer = costs.empty() ? nullptr : costs.data();
        const NxStatus status =
            nx_set_bigram_matrix(engine_, pointer, costs.size(), rows, cols);
        if (status != NX_OK) {
            throw Error(status);
        }
    }

    /// Install a connection-cost table scoped to one profile's scripts.
    ///
    /// A scoped matrix wins over the engine-wide one for transitions in those scripts, so one
    /// engine can carry a Japanese table and a Chinese one at the same time.
    void set_bigram_matrix_for(
        const char* language,
        const std::vector<float>& costs,
        std::uint32_t rows,
        std::uint32_t cols) {
        if (!costs.empty() && costs.size() != static_cast<std::size_t>(rows) * cols) {
            throw std::invalid_argument("bigram matrix size does not match rows * cols");
        }
        const float* pointer = costs.empty() ? nullptr : costs.data();
        const NxStatus status =
            nx_set_bigram_matrix_for(engine_, language, pointer, costs.size(), rows, cols);
        if (status != NX_OK) {
            throw Error(status);
        }
    }

    /// Built-in rule ids for `set_rule_config`.
    enum Rule : std::uint32_t {
        RuleUrl = NX_RULE_URL,
        RuleEmail = NX_RULE_EMAIL,
        RuleTimestamp = NX_RULE_TIMESTAMP,
        RuleWindowsPath = NX_RULE_WINDOWS_PATH,
        RuleIPv6 = NX_RULE_IPV6,
        RuleNumberUnit = NX_RULE_NUMBER_UNIT,
        RuleMarketDay = NX_RULE_MARKET_DAY,
        RuleAsciiTerm = NX_RULE_ASCII_TERM,
        RuleAllMask = NX_RULE_ALL_MASK,
    };

    /// One provider loaded on an engine.
    struct PluginInfo {
        std::string name;
        std::string version;
        std::uint32_t kind = 0;
        std::uint32_t abi_version = 0;
        bool thread_safe = false;
        std::string default_config;
    };

    /// Describe the providers loaded on this engine, in load order.
    ///
    /// Without this a caller cannot tell which provider answered a token, nor what config keys it
    /// accepts, without reading each plugin's README.
    std::vector<PluginInfo> plugins() const {
        std::uint32_t count = 0;
        const NxStatus counted = nx_plugin_count(engine_, &count);
        if (counted != NX_OK) {
            throw Error(counted);
        }
        std::vector<PluginInfo> out;
        out.reserve(count);
        for (std::uint32_t index = 0; index < count; ++index) {
            NxPluginMetadata metadata{};
            const NxStatus described = nx_plugin_metadata_at(engine_, index, &metadata);
            if (described != NX_OK) {
                throw Error(described);
            }
            const char* defaults = nullptr;
            const NxStatus defaulted = nx_plugin_default_config_at(engine_, index, &defaults);
            if (defaulted != NX_OK) {
                throw Error(defaulted);
            }
            out.push_back(PluginInfo{
                metadata.name == nullptr ? std::string() : std::string(metadata.name),
                metadata.version == nullptr ? std::string() : std::string(metadata.version),
                metadata.kind,
                metadata.abi_version,
                metadata.thread_safe != 0,
                defaults == nullptr ? std::string() : std::string(defaults),
            });
        }
        return out;
    }

    /// Number of lexicons attached to this engine, including the primary one.
    ///
    /// This is how a caller confirms that a language pack actually installed: a pack that failed to
    /// load leaves the count unchanged, and nothing else reports it.
    std::uint32_t lexicon_count() const { return nx_engine_lexicon_count(engine_); }

    /// BCP 47 tags of every language profile compiled into this build.
    ///
    /// A caller cannot hardcode a language list that stays true, and the runtime already knows it.
    static std::vector<std::string> available_languages() {
        std::vector<std::string> languages;
        const std::uint32_t count = nx_profile_count();
        languages.reserve(count);
        for (std::uint32_t index = 0; index < count; ++index) {
            const char* tag = nx_profile_tag_at(index);
            if (tag != nullptr) {
                languages.emplace_back(tag);
            }
        }
        return languages;
    }

    /// Create a tokenizer bound to a compiled language profile, e.g. "ja" or "zh-Hant".
    ///
    /// Without this a caller can only have the Chinese default engine or a language defined as
    /// JSON; every other compiled profile was unreachable.
    static Tokenizer from_language(const char* language) {
        NxConfig config{};
        config.enable_plugins = 1;
        NxEngine* engine = nullptr;
        const NxStatus status = nx_engine_new_with_profile(&config, language, &engine);
        if (status != NX_OK) {
            throw Error(status);
        }
        if (engine == nullptr) {
            throw std::runtime_error("the engine was not created");
        }
        Tokenizer tokenizer;
        tokenizer.engine_ = engine;
        return tokenizer;
    }

    /// Create an engine whose primary language is defined by a profile JSON document.
    ///
    /// This is how a language that exists only as data becomes an engine's primary language:
    /// its segmentation policy, folding, unknown-word strategy, and search expansion all come
    /// from the document instead of the compiled registry.
    static Tokenizer from_profile(std::string_view profile_json) {
        NxConfig config{};
        config.enable_plugins = 1;
        NxEngine* engine = nullptr;
        const NxStatus status = nx_engine_new_from_profile(
            &config,
            reinterpret_cast<const uint8_t*>(profile_json.data()),
            profile_json.size(),
            &engine);
        if (status != NX_OK) {
            throw Error(status);
        }
        if (engine == nullptr) {
            throw std::runtime_error("the engine was not created");
        }
        Tokenizer tokenizer;
        tokenizer.engine_ = engine;
        return tokenizer;
    }

    /// BCP 47 tag of this engine's primary language profile.
    ///
    /// The engine is the authority: a profile supplied as JSON reports its own tag, not the
    /// default the constructor would otherwise have assumed.
    std::string language() const {
        const char* tag = nx_engine_profile_tag(engine_);
        return tag == nullptr ? std::string() : std::string(tag);
    }

    /// BCP 47 tags of the profiles this engine registered at runtime.
    ///
    /// Compiled profiles are always available and are not repeated here; this lists what was
    /// added afterwards, one entry per language a pack brought. A caller showing "which
    /// languages are installed" reads this rather than guessing from the packs on disk.
    std::vector<std::string> runtime_profile_tags() const {
        const uint32_t count = nx_engine_profile_count(engine_);
        std::vector<std::string> out;
        out.reserve(count);
        for (uint32_t index = 0; index < count; ++index) {
            const char* tag = nx_engine_profile_tag_at(engine_, index);
            if (tag != nullptr) {
                out.emplace_back(tag);
            }
        }
        return out;
    }

    /// Install a language pack directory (`pack.json`, a lexicon, an optional matrix).
    ///
    /// The pack's tag must resolve to a compiled profile or its own `profile.json`, and its
    /// lexicon must have been folded with that profile's fold. Packs are script-scoped: they
    /// add a lexicon instead of replacing the primary one. `kind` names the token source the
    /// pack's lexicon reports: "base", "domain", or "user".
    void load_language_pack(const char* pack_dir, const char* kind = "base") {
        const std::string options = std::string("{\"kind\":\"") + kind + "\"}";
        const NxStatus status = nx_load_language_pack(engine_, pack_dir, options.c_str());
        if (status != NX_OK) {
            throw Error(status);
        }
    }

    /// Add a script-scoped lexicon for `profile_tag` and return its index.
    uint32_t add_lexicon(const char* profile_tag) {
        uint32_t index = 0;
        const NxStatus status = nx_engine_add_lexicon(engine_, profile_tag, &index);
        if (status != NX_OK) {
            throw Error(status);
        }
        return index;
    }

    /// Load one lexicon file into a lexicon slot (kind 0 base, 1 user, 2 domain).
    void load_lexicon_dict(uint32_t index, const char* path, uint32_t kind = 0) {
        const NxStatus status = nx_load_lexicon_dict(engine_, index, path, kind);
        if (status != NX_OK) {
            throw Error(status);
        }
    }

    /// BCP 47 tag of the language profile this engine uses for a script id.
    ///
    /// `Token::script` says which writing system a token is in; this says which language
    /// policy that system falls under for *this* engine, including a profile a language pack
    /// registered. An empty optional means the id is out of range.
    std::optional<std::string> language_for_script(uint16_t script) const {
        const char* tag = nx_engine_profile_tag_for_script(engine_, script);
        if (tag == nullptr) {
            return std::nullopt;
        }
        return std::string(tag);
    }

    /// The language a token's script resolves to; a convenience over language_for_script.
    std::optional<std::string> language_of(const Token& token) const {
        return language_for_script(token.script);
    }

    /// Tokenize a document one sentence at a time.
    ///
    /// Each pair carries the sentence text and its tokens, with token offsets relative to the
    /// sentence — what a per-sentence pipeline wants.
    std::vector<std::pair<std::string, std::vector<Token>>> tokenize_sentences(
        std::string_view text,
        Mode mode = Mode::Accurate) {
        std::vector<std::pair<std::string, std::vector<Token>>> out;
        for (std::string& sentence : split_sentences(std::string(text))) {
            std::vector<Token> tokens = tokenize(sentence, mode);
            out.emplace_back(std::move(sentence), std::move(tokens));
        }
        return out;
    }

    std::vector<std::string> cut(std::string_view text, Mode mode = Mode::Accurate) {
        std::vector<std::string> out;
        for (const auto& token : tokenize(text, mode)) {
            out.push_back(token.text);
        }
        return out;
    }

private:
    struct CallbackData {
        std::vector<Token>* out;
        std::exception_ptr exception;
    };

    static void on_token(const NxToken* token, const char* text, size_t, void* user_data) noexcept {
        auto* data = static_cast<CallbackData*>(user_data);
        if (data->exception) {
            return;
        }
        // Copy token text immediately; the callback text pointer belongs to the native call frame.
        try {
            data->out->push_back(Token{
                std::string(text + token->start_byte, text + token->end_byte),
                token->start_byte,
                token->end_byte,
                token->start_char,
                token->end_char,
                token->word_id,
                token->pos_id,
                static_cast<Source>(token->source),
                token->flags,
                token->script,
                token->score,
            });
        } catch (...) {
            data->exception = std::current_exception();
        }
    }

    NxEngine* engine_ = nullptr;
};

/// Split text into sentences with the UAX #29 rules.
///
/// Script-neutral: Latin abbreviations, CJK full stops, and Arabic question marks go through
/// the same rules. Sentence splitting needs no engine or dictionary, so this is a free
/// function; each returned string is one sentence, in order, and their concatenation is the
/// input.
inline std::vector<std::string> split_sentences(const std::string& text) {
    struct Collector {
        const std::string* text;
        std::vector<std::string> out;
        std::exception_ptr error;
    };

    auto callback = [](uint32_t start_byte, uint32_t end_byte, void* user_data) {
        auto* collector = static_cast<Collector*>(user_data);
        try {
            collector->out.push_back(
                collector->text->substr(start_byte, end_byte - start_byte));
        } catch (...) {
            collector->error = std::current_exception();
        }
    };

    Collector collector{&text, {}, nullptr};
    NxStatus status = nx_split_sentences(
        reinterpret_cast<const uint8_t*>(text.data()),
        text.size(),
        callback,
        &collector);
    if (collector.error) {
        std::rethrow_exception(collector.error);
    }
    if (status != NX_OK) {
        throw Error(status);
    }
    return collector.out;
}

} // namespace nexaloid
