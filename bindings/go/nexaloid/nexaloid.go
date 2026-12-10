package nexaloid

/*
// The header and the library live inside the module: these paths used to reach into
// `../../../core/zig-out`, which only resolves in a development checkout, so `go get` produced a
// package that could not compile. Linux and macOS link the static archive, which leaves a consumer
// with no shared library to install and no LD_LIBRARY_PATH to set.
#cgo CFLAGS: -I${SRCDIR}/include
#cgo linux,amd64 LDFLAGS: -L${SRCDIR}/lib/linux-x64 -lnexaloid
#cgo linux,arm64 LDFLAGS: -L${SRCDIR}/lib/linux-arm64 -lnexaloid
#cgo darwin,amd64 LDFLAGS: -L${SRCDIR}/lib/darwin-x64 -lnexaloid
#cgo darwin,arm64 LDFLAGS: -L${SRCDIR}/lib/darwin-arm64 -lnexaloid
// Windows links the import library inside the module and loads `nexaloid.dll` from the same
// directory (or PATH). The static archive is not used here: Zig 0.17's compiler-rt references
// `roundf128`, which MinGW's libgcc/libquadmath do not define.
#cgo windows,amd64 LDFLAGS: -L${SRCDIR}/lib/windows-x64 -lnexaloid
#include <stdlib.h>
#include "nexaloid.h"

extern void nxGoTokenCallback(NxToken* token, char* text, size_t text_len, void* user_data);

static inline NxStatus nx_go_tokenize(NxEngine* engine, const char* text, size_t text_len, NxMode mode, void* user_data) {
	return nx_tokenize(engine, text, text_len, mode, (NxTokenCallback)nxGoTokenCallback, user_data);
}

extern void nxGoBatchTokenCallback(uint32_t text_index, NxToken* token, char* text, size_t text_len, void* user_data);

static inline NxStatus nx_go_tokenize_batch(NxEngine* engine, void* texts, void* text_lens, size_t text_count, NxMode mode, uint32_t thread_count, void* user_data) {
	return nx_tokenize_batch(engine, (const char* const*)texts, (const size_t*)text_lens, text_count, mode, thread_count, (NxBatchTokenCallback)nxGoBatchTokenCallback, user_data);
}

extern void nxGoSentenceCallback(uint32_t start_byte, uint32_t end_byte, void* user_data);

static inline NxStatus nx_go_split_sentences(const char* text, size_t text_len, void* user_data) {
	return nx_split_sentences((const uint8_t*)text, text_len, (NxSentenceCallback)nxGoSentenceCallback, user_data);
}
*/
import "C"

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"sync"
	"unsafe"
)

var ErrTokenizerClosed = errors.New("tokenizer is closed")

type Mode int

const (
	Accurate     Mode = C.NX_MODE_ACCURATE
	Full         Mode = C.NX_MODE_FULL
	Search       Mode = C.NX_MODE_SEARCH
	RecallSearch Mode = C.NX_MODE_RECALL_SEARCH
)

type Source uint16

const (
	SourceBaseDict   Source = C.NX_SOURCE_BASE_DICT
	SourceUserDict   Source = C.NX_SOURCE_USER_DICT
	SourceDomainDict Source = C.NX_SOURCE_DOMAIN_DICT
	SourceRule       Source = C.NX_SOURCE_RULE
	SourceUnknown    Source = C.NX_SOURCE_UNKNOWN
	SourcePlugin     Source = C.NX_SOURCE_PLUGIN
)

// String returns the source's name, so a Source prints as `base_dict` and so on.
func (source Source) String() string {
	switch source {
	case SourceBaseDict:
		return "base_dict"
	case SourceUserDict:
		return "user_dict"
	case SourceDomainDict:
		return "domain_dict"
	case SourceRule:
		return "rule"
	case SourceUnknown:
		return "unknown"
	case SourcePlugin:
		return "plugin"
	default:
		return "unrecognized"
	}
}

type Token struct {
	Text      string
	StartByte uint32
	EndByte   uint32
	StartChar uint32
	EndChar   uint32
	WordID    uint32
	PosID     uint16
	Pos       string
	Source    Source
	Flags     uint16
	Script    uint16
	Score     float32
}

// CustomRuleIndex reports the 1-based index of the custom rule that produced this token,
// and whether the token came from a custom rule at all.
func (token Token) CustomRuleIndex() (uint16, bool) {
	return token.Flags, token.Source == SourceRule && token.Flags != 0
}

type Tokenizer struct {
	// Opaque native engine handle owned by this Go wrapper.
	mu     sync.Mutex
	engine *C.NxEngine
}

type Options struct {
	DictPath           string
	PreserveWhitespace bool
}

// New creates a tokenizer bound to the default language profile, loading the dictionary
// at dictPath. Use NewFromProfile when the language is defined as data.
func New(dictPath string) (*Tokenizer, error) {
	return NewWithOptions(Options{DictPath: dictPath})
}

// TokenizeBatch tokenizes every input, using `threads` workers (0 lets the core choose).
//
// Results come back in input order regardless of how the work was scheduled. Loading a plugin
// forces a single worker, because plugin thread safety is not part of the ABI.
func (t *Tokenizer) TokenizeBatch(texts []string, mode Mode, threads uint32) ([][]Token, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return nil, err
	}
	if len(texts) == 0 {
		// An empty slice, not nil: a caller marshalling the result should see [] either way.
		return [][]Token{}, nil
	}
	if uint64(len(texts)) > uint64(^uint32(0)) {
		return nil, fmt.Errorf("nexaloid: batch of %d exceeds the ABI limit", len(texts))
	}

	textsCS := make([]*C.char, len(texts))
	lengths := make([]C.size_t, len(texts))
	for index, text := range texts {
		textsCS[index] = C.CString(text)
		lengths[index] = C.size_t(len(text))
	}
	defer func() {
		for _, pointer := range textsCS {
			C.free(unsafe.Pointer(pointer))
		}
	}()

	// cgo rejects a Go pointer to memory that itself holds Go pointers, so the array of
	// `*C.char` lives in C memory: `&textsCS[0]` is exactly the shape it refuses.
	raw := C.malloc(C.size_t(len(textsCS)) * C.size_t(unsafe.Sizeof(textsCS[0])))
	if raw == nil {
		return nil, fmt.Errorf("nexaloid: cannot allocate %d pointers", len(textsCS))
	}
	defer C.free(raw)
	pointers := unsafe.Slice((**C.char)(raw), len(textsCS))
	for index := range textsCS {
		pointers[index] = textsCS[index]
	}

	ctx := &batchContext{counts: make([]int32, len(texts))}
	key, release := registerBatchContext(ctx)
	defer release()

	// The key lives in C memory so that nothing C can reach is Go memory holding Go pointers.
	cKey := (*C.uintptr_t)(C.malloc(C.size_t(unsafe.Sizeof(C.uintptr_t(0)))))
	if cKey == nil {
		return nil, fmt.Errorf("nexaloid: cannot allocate the batch key")
	}
	defer C.free(unsafe.Pointer(cKey))
	*cKey = C.uintptr_t(key)

	status := C.nx_go_tokenize_batch(
		t.engine,
		unsafe.Pointer(&pointers[0]),
		unsafe.Pointer(&lengths[0]),
		C.size_t(len(texts)),
		C.NxMode(mode),
		C.uint32_t(threads),
		unsafe.Pointer(cKey),
	)
	if status != C.NX_OK {
		return nil, statusError(status)
	}
	out := make([][]Token, len(texts))
	offset := 0
	for index, count := range ctx.counts {
		next := offset + int(count)
		if count == 0 {
			out[index] = []Token{}
		} else {
			out[index] = ctx.tokens[offset:next]
		}
		offset = next
	}
	return out, nil
}

// NewWithLanguage creates a tokenizer bound to a compiled language profile, e.g. "ja" or
// "zh-Hant".
//
// Without this a caller can only have the Chinese default engine or a language defined as JSON;
// every other compiled profile was unreachable.
func NewWithLanguage(language string) (*Tokenizer, error) {
	var cfg C.NxConfig
	cfg.enable_plugins = 1
	cLanguage := C.CString(language)
	defer C.free(unsafe.Pointer(cLanguage))
	var engine *C.NxEngine
	if status := C.nx_engine_new_with_profile(&cfg, cLanguage, &engine); status != C.NX_OK {
		return nil, statusError(status)
	}
	return &Tokenizer{engine: engine}, nil
}

// NewFromProfile creates an engine whose primary language is defined by a profile JSON
// document.
//
// This is how a language that exists only as data becomes an engine's primary language: its
// segmentation policy, folding, unknown-word strategy, and search expansion all come from the
// document instead of the compiled registry.
func NewFromProfile(profileJSON string) (*Tokenizer, error) {
	var cfg C.NxConfig
	cfg.enable_plugins = 1
	data := []byte(profileJSON)
	var engine *C.NxEngine
	if status := C.nx_engine_new_from_profile(&cfg, (*C.uint8_t)(unsafe.Pointer(&data[0])), C.size_t(len(data)), &engine); status != C.NX_OK {
		return nil, statusError(status)
	}
	return &Tokenizer{engine: engine}, nil
}

// NewWithOptions creates a tokenizer with explicit options.
func NewWithOptions(options Options) (*Tokenizer, error) {
	var cfg C.NxConfig
	var cDict *C.char
	if options.DictPath != "" {
		cDict = C.CString(options.DictPath)
		defer C.free(unsafe.Pointer(cDict))
		cfg.dict_path = cDict
	}
	if options.PreserveWhitespace {
		cfg.preserve_whitespace = 1
	}
	// A zeroed NxConfig means 0, which switches plugins off; opt in for every construction shape
	// rather than inside a branch (this used to sit inside the PreserveWhitespace block).
	cfg.enable_plugins = 1
	var engine *C.NxEngine
	if status := C.nx_engine_new(&cfg, &engine); status != C.NX_OK {
		return nil, statusError(status)
	}
	return &Tokenizer{engine: engine}, nil
}

// Close releases the native engine. Calling it twice, or after a failed construction, is
// safe.
func (t *Tokenizer) Close() {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.engine != nil {
		C.nx_engine_free(t.engine)
		t.engine = nil
	}
}

// AddWord adds a word to the user lexicon at runtime. A higher score wins over competing
// candidates, and a negative score removes the entry.
func (t *Tokenizer) AddWord(word string, score float32) error {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return err
	}
	cWord := C.CString(word)
	defer C.free(unsafe.Pointer(cWord))
	if status := C.nx_add_word(t.engine, cWord, C.size_t(len([]byte(word))), 0, C.float(score), 0); status != C.NX_OK {
		return statusError(status)
	}
	return nil
}

// LoadPlugin loads one provider plugin: a candidate proposer, edge scorer, token filter,
// token expander, or POS tagger. configJSON may be empty.
func (t *Tokenizer) LoadPlugin(path string, configJSON string) error {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return err
	}
	return t.loadPluginLocked(path, configJSON)
}

func (t *Tokenizer) loadPluginLocked(path string, configJSON string) error {
	cPath := C.CString(path)
	defer C.free(unsafe.Pointer(cPath))
	var cConfig *C.char
	if configJSON != "" {
		cConfig = C.CString(configJSON)
		defer C.free(unsafe.Pointer(cConfig))
	}
	if status := C.nx_load_plugin(t.engine, cPath, cConfig); status != C.NX_OK {
		return statusError(status)
	}
	return nil
}

// LoadRulesJSON installs custom rules from a JSON document.
func (t *Tokenizer) LoadRulesJSON(jsonText string) error {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return err
	}
	return t.loadRulesJSONLocked(jsonText)
}

func (t *Tokenizer) loadRulesJSONLocked(jsonText string) error {
	cJSON := C.CString(jsonText)
	defer C.free(unsafe.Pointer(cJSON))
	if status := C.nx_load_rules_json(t.engine, cJSON, C.size_t(len([]byte(jsonText)))); status != C.NX_OK {
		return statusError(status)
	}
	return nil
}

// LoadRules installs custom rules from a JSON file.
func (t *Tokenizer) LoadRules(path string) error {
	data, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	return t.LoadRulesJSON(string(data))
}

// ClearRules removes every custom rule. The built-in structural rules stay enabled.
func (t *Tokenizer) ClearRules() error {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return err
	}
	if status := C.nx_clear_rules(t.engine); status != C.NX_OK {
		return statusError(status)
	}
	return nil
}

// LoadPlugins loads every provider found in dir, passing configJSON to each.
func (t *Tokenizer) LoadPlugins(dir string, configJSON string) error {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return err
	}
	ext := ".so"
	if runtime.GOOS == "windows" {
		ext = ".dll"
	} else if runtime.GOOS == "darwin" {
		ext = ".dylib"
	}
	names := make([]string, 0, len(entries))
	for _, entry := range entries {
		name := entry.Name()
		if !entry.Type().IsRegular() || !strings.HasPrefix(name, "nexaloid_plugin") || !strings.HasSuffix(name, ext) {
			continue
		}
		names = append(names, name)
	}
	sort.Strings(names)
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return err
	}
	for _, name := range names {
		if err := t.loadPluginLocked(filepath.Join(dir, name), configJSON); err != nil {
			return err
		}
	}
	return nil
}

// Tokenize returns the tokens of text under mode: one best path, the candidate set, or the
// search expansions of either.
func (t *Tokenizer) Tokenize(text string, mode Mode) ([]Token, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return nil, err
	}
	cText := C.CString(text)
	defer C.free(unsafe.Pointer(cText))
	ctx := callbackContext{text: text}
	// nx_go_tokenize calls back synchronously, so passing a pointer to ctx is safe for this call.
	if status := C.nx_go_tokenize(t.engine, cText, C.size_t(len([]byte(text))), C.NxMode(mode), unsafe.Pointer(&ctx)); status != C.NX_OK {
		return nil, statusError(status)
	}
	return ctx.tokens, nil
}

func (t *Tokenizer) ensureOpenLocked() error {
	if t.engine == nil {
		return ErrTokenizerClosed
	}
	return nil
}

type callbackContext struct {
	// Keep the original Go string so token byte offsets can slice it without using C memory.
	text   string
	tokens []Token
}

//export nxGoBatchTokenCallback
func nxGoBatchTokenCallback(textIndex C.uint32_t, token *C.NxToken, text *C.char, textLen C.size_t, userData unsafe.Pointer) {
	_ = textLen
	// userData points at C memory holding an integer key, not at Go memory: passing a Go
	// pointer to a struct that contains slices is rejected by cgo as a pointer to memory that
	// itself holds (unpinned) Go pointers. A lookup table keeps both sides honest.
	key := *(*C.uintptr_t)(userData)
	ctx := batchContextFor(uintptr(key))
	if ctx == nil {
		return
	}
	start := int(token.start_byte)
	end := int(token.end_byte)
	ctx.counts[textIndex]++
	// `unsafe.Add` on the C pointer directly: rounding the address through a uintptr is what
	// `go vet` reports as a possible misuse, and it is not needed to step inside C memory.
	ctx.tokens = append(ctx.tokens, Token{
		Text:      C.GoStringN((*C.char)(unsafe.Add(unsafe.Pointer(text), start)), C.int(end-start)),
		StartByte: uint32(token.start_byte),
		EndByte:   uint32(token.end_byte),
		StartChar: uint32(token.start_char),
		EndChar:   uint32(token.end_char),
		WordID:    uint32(token.word_id),
		PosID:     uint16(token.pos_id),
		Pos:       posTagName(uint16(token.pos_id)),
		Source:    Source(token.source),
		Flags:     uint16(token.flags),
		Script:    uint16(token.script),
		Score:     float32(token.score),
	})
}

type batchContext struct {
	// Tokens in callback order (the ABI guarantees input order) and how many each text produced.
	tokens []Token
	counts []int32
}

var (
	batchStates   = map[uintptr]*batchContext{}
	batchStatesMu sync.Mutex
	batchNextKey  uintptr
)

func registerBatchContext(ctx *batchContext) (uintptr, func()) {
	batchStatesMu.Lock()
	batchNextKey++
	key := batchNextKey
	batchStates[key] = ctx
	batchStatesMu.Unlock()
	return key, func() {
		batchStatesMu.Lock()
		delete(batchStates, key)
		batchStatesMu.Unlock()
	}
}

func batchContextFor(key uintptr) *batchContext {
	batchStatesMu.Lock()
	defer batchStatesMu.Unlock()
	return batchStates[key]
}

//export nxGoTokenCallback
func nxGoTokenCallback(token *C.NxToken, text *C.char, textLen C.size_t, userData unsafe.Pointer) {
	_ = text
	_ = textLen
	ctx := (*callbackContext)(userData)
	start := int(token.start_byte)
	end := int(token.end_byte)
	// Core emits byte offsets on UTF-8 boundaries for the original input.
	ctx.tokens = append(ctx.tokens, Token{
		Text:      ctx.text[start:end],
		StartByte: uint32(token.start_byte),
		EndByte:   uint32(token.end_byte),
		StartChar: uint32(token.start_char),
		EndChar:   uint32(token.end_char),
		WordID:    uint32(token.word_id),
		PosID:     uint16(token.pos_id),
		Pos:       posTagName(uint16(token.pos_id)),
		Source:    Source(token.source),
		Flags:     uint16(token.flags),
		Script:    uint16(token.script),
		Score:     float32(token.score),
	})
}

type sentenceContext struct {
	// The original Go string, so sentence byte offsets can slice it without C memory.
	text string
	out  []string
}

//export nxGoSentenceCallback
func nxGoSentenceCallback(startByte C.uint32_t, endByte C.uint32_t, userData unsafe.Pointer) {
	ctx := (*sentenceContext)(userData)
	ctx.out = append(ctx.out, ctx.text[int(startByte):int(endByte)])
}

// RuntimeVersion reports the version string of the native library this binding loaded.
//
// Checking it is how a stale bundled binary is diagnosed: a version outside the range the
// binding was written for explains a surprising failure far better than the failure itself.
func RuntimeVersion() string {
	version := C.nx_runtime_version()
	if version == nil {
		return ""
	}
	return C.GoString(version)
}

// CoreSatisfies reports whether the loaded native library satisfies a semver range such as
// ">=2.0,<3". Unparseable ranges count as satisfied.
func CoreSatisfies(required string) bool {
	cRequired := C.CString(required)
	defer C.free(unsafe.Pointer(cRequired))
	return C.nx_core_satisfies(cRequired) != 0
}

// PluginInfo describes one provider loaded on an engine.
type PluginInfo struct {
	// Name the plugin reports, e.g. "hmm_lattice".
	Name string
	// Version is the plugin's own version string.
	Version string
	// Kind is the provider kind: 1 candidate, 2 scorer, 3 filter, 4 expander, 5 POS tagger.
	Kind uint32
	// ABIVersion is the ABI the plugin was built against.
	ABIVersion uint32
	// ThreadSafe reports whether the plugin declared itself safe to call concurrently.
	ThreadSafe bool
	// DefaultConfig is the provider's declared default config, empty when it declares none.
	DefaultConfig string
}

// Plugins describes the providers loaded on this engine, in load order.
//
// Without this a caller cannot tell which provider answered a token, nor what config keys it
// accepts, without reading each plugin's README.
func (t *Tokenizer) Plugins() ([]PluginInfo, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return nil, err
	}
	var count C.uint32_t
	if status := C.nx_plugin_count(t.engine, &count); status != C.NX_OK {
		return nil, statusError(status)
	}
	plugins := make([]PluginInfo, 0, int(count))
	for index := C.uint32_t(0); index < count; index++ {
		var metadata C.NxPluginMetadata
		if status := C.nx_plugin_metadata_at(t.engine, index, &metadata); status != C.NX_OK {
			return nil, statusError(status)
		}
		var defaults *C.char
		if status := C.nx_plugin_default_config_at(t.engine, index, &defaults); status != C.NX_OK {
			return nil, statusError(status)
		}
		plugins = append(plugins, PluginInfo{
			Name:          C.GoString(metadata.name),
			Version:       C.GoString(metadata.version),
			Kind:          uint32(metadata.kind),
			ABIVersion:    uint32(metadata.abi_version),
			ThreadSafe:    metadata.thread_safe != 0,
			DefaultConfig: C.GoString(defaults),
		})
	}
	return plugins, nil
}

// SetBigramMatrix installs a connection-cost table indexed by POS class.
//
// costs is row-major rows*cols; entry [left][right] is added when a word whose POS id is left is
// followed by one whose POS id is right. Class 0 covers rule and unknown edges. Passing nil
// clears the table and returns the decoder to its unigram fast path.
func (t *Tokenizer) SetBigramMatrix(costs []float32, rows, cols uint32) error {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return err
	}
	var pointer *C.float
	if costs != nil {
		if len(costs) != int(rows)*int(cols) {
			return fmt.Errorf("nexaloid: bigram matrix needs %d values, got %d", int(rows)*int(cols), len(costs))
		}
		pointer = (*C.float)(unsafe.Pointer(&costs[0]))
	}
	if status := C.nx_set_bigram_matrix(t.engine, pointer, C.size_t(len(costs)), C.uint32_t(rows), C.uint32_t(cols)); status != C.NX_OK {
		return statusError(status)
	}
	return nil
}

// SetBigramMatrixFor installs a connection-cost table scoped to one profile's scripts.
//
// A scoped matrix wins over the engine-wide one for transitions in those scripts, so one engine
// can carry a Japanese table and a Chinese one at the same time.
func (t *Tokenizer) SetBigramMatrixFor(language string, costs []float32, rows, cols uint32) error {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return err
	}
	cLanguage := C.CString(language)
	defer C.free(unsafe.Pointer(cLanguage))
	var pointer *C.float
	if costs != nil {
		if len(costs) != int(rows)*int(cols) {
			return fmt.Errorf("nexaloid: bigram matrix needs %d values, got %d", int(rows)*int(cols), len(costs))
		}
		pointer = (*C.float)(unsafe.Pointer(&costs[0]))
	}
	if status := C.nx_set_bigram_matrix_for(t.engine, cLanguage, pointer, C.size_t(len(costs)), C.uint32_t(rows), C.uint32_t(cols)); status != C.NX_OK {
		return statusError(status)
	}
	return nil
}

// Rule ids for SetRuleConfig.
const (
	RuleURL         = 0
	RuleEmail       = 1
	RuleTimestamp   = 2
	RuleWindowsPath = 3
	RuleIPv6        = 4
	RuleNumberUnit  = 5
	RuleMarketDay   = 6
	RuleASCIITerm   = 7
	// RuleAllMask enables every built-in rule.
	RuleAllMask = (1 << 8) - 1
)

// LoadDomainBundle loads a published domain release bundle in one call.
//
// The bundle is a directory with release.json plus the dictionary and entity artifacts it names.
// This reads the manifest, checks the running core against compat.core, loads the domain
// dictionary with domain provenance, and loads each provider the bundle declares using the config
// it carries. optionsJSON may be empty; otherwise it accepts
// {"verify":bool,"plugins":bool,"dict":bool}.
func (t *Tokenizer) LoadDomainBundle(releaseDir string, optionsJSON string) error {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return err
	}
	cDir := C.CString(releaseDir)
	defer C.free(unsafe.Pointer(cDir))
	var cOptions *C.char
	if optionsJSON != "" {
		cOptions = C.CString(optionsJSON)
		defer C.free(unsafe.Pointer(cOptions))
	}
	if status := C.nx_load_domain_bundle(t.engine, cDir, cOptions); status != C.NX_OK {
		return statusError(status)
	}
	return nil
}

// LoadProfile registers a language profile supplied as JSON, and routes its scripts to it.
//
// This is how a language that exists only as data joins an engine that is already running; the
// profile takes precedence over compiled profiles for the scripts it claims, while the engine's
// primary profile still wins for its own scripts.
func (t *Tokenizer) LoadProfile(profileJSON string) error {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return err
	}
	data := []byte(profileJSON)
	if len(data) == 0 {
		return errors.New("nexaloid: the profile JSON is empty")
	}
	if status := C.nx_load_profile(t.engine, (*C.uint8_t)(unsafe.Pointer(&data[0])), C.size_t(len(data))); status != C.NX_OK {
		return statusError(status)
	}
	return nil
}

// SetRuleConfig configures which built-in rules run, and optionally overrides their scores.
//
// enabledMask uses 1 << RuleId; scores, when given, is in RuleId order. Turning a rule off is how
// a caller stops a domain from having its version strings read as timestamps.
func (t *Tokenizer) SetRuleConfig(enabledMask uint32, scores []float32) error {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return err
	}
	var pointer *C.float
	if scores != nil {
		pointer = (*C.float)(unsafe.Pointer(&scores[0]))
	}
	if status := C.nx_set_rule_config(t.engine, C.uint32_t(enabledMask), pointer, C.size_t(len(scores))); status != C.NX_OK {
		return statusError(status)
	}
	return nil
}

// TokenizeBatchTexts tokenizes a batch and returns only token text.
//
// The blob layout exists because the object path costs one struct walk per token: the whole batch
// arrives as a single NUL-separated buffer, which is copied once here and then sliced. Go
// substrings are views, so no per-token allocation happens after the copy.
func (t *Tokenizer) TokenizeBatchTexts(texts []string, mode Mode, threads uint32) ([][]string, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := t.ensureOpenLocked(); err != nil {
		return nil, err
	}
	if len(texts) == 0 {
		return [][]string{}, nil
	}

	pointers := make([]*C.char, len(texts))
	lengths := make([]C.size_t, len(texts))
	for index, text := range texts {
		pointers[index] = C.CString(text)
		lengths[index] = C.size_t(len(text))
	}
	defer func() {
		for _, pointer := range pointers {
			C.free(unsafe.Pointer(pointer))
		}
	}()

	// cgo rejects a Go pointer to memory holding Go pointers, so the pointer array lives in C memory.
	raw := C.malloc(C.size_t(len(pointers)) * C.size_t(unsafe.Sizeof(pointers[0])))
	if raw == nil {
		return nil, fmt.Errorf("nexaloid: cannot allocate %d pointers", len(pointers))
	}
	defer C.free(raw)
	cPointers := unsafe.Slice((**C.char)(raw), len(pointers))
	for index := range pointers {
		cPointers[index] = pointers[index]
	}
	cLengths := (*C.size_t)(unsafe.Pointer(&lengths[0]))

	var batch *C.NxTokenTextBatch
	status := C.nx_tokenize_batch_text_blob(
		t.engine,
		(**C.char)(unsafe.Pointer(&cPointers[0])),
		cLengths,
		C.size_t(len(texts)),
		C.NxMode(mode),
		C.uint32_t(threads),
		&batch,
	)
	if status != C.NX_OK {
		return nil, statusError(status)
	}
	if batch == nil {
		return nil, fmt.Errorf("nexaloid: the core returned no batch")
	}
	defer C.nx_token_text_blob_free(batch)

	size := int(C.nx_token_text_blob_size(batch))
	blob := C.GoStringN(C.nx_token_text_blob(batch), C.int(size))
	textCount := int(C.nx_token_text_blob_text_count(batch))
	spans := unsafe.Slice((*C.NxTokenSpan)(unsafe.Pointer(C.nx_token_text_blob_spans(batch))), textCount)
	offsets := unsafe.Slice((*C.uint32_t)(unsafe.Pointer(C.nx_token_text_blob_offsets(batch))), C.nx_token_text_blob_token_count(batch)+1)

	out := make([][]string, textCount)
	for index := 0; index < textCount; index++ {
		span := spans[index]
		row := make([]string, 0, span.count)
		for token := span.start; token < span.start+span.count; token++ {
			start := int(offsets[token])
			// Offsets include the NUL that separates entries.
			end := int(offsets[token+1]) - 1
			row = append(row, blob[start:end])
		}
		out[index] = row
	}
	return out, nil
}

// LexiconCount reports how many lexicons are attached to this engine, including the primary one.
//
// This is how a caller confirms that a language pack actually installed: a pack that failed to load
// leaves the count unchanged, and nothing else reports it.
func (t *Tokenizer) LexiconCount() uint32 {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.engine == nil {
		return 0
	}
	return uint32(C.nx_engine_lexicon_count(t.engine))
}

// AvailableLanguages reports the BCP 47 tags of every language profile compiled into this
// build.
//
// A caller cannot hardcode a language list that stays true, and the runtime already knows it.
func AvailableLanguages() []string {
	count := int(C.nx_profile_count())
	languages := make([]string, 0, count)
	for index := 0; index < count; index++ {
		tag := C.nx_profile_tag_at(C.uint32_t(index))
		if tag == nil {
			continue
		}
		languages = append(languages, C.GoString(tag))
	}
	return languages
}

// ScriptName reports the writing-system name for a script id, e.g. "Han".
//
// It is the counterpart of Token.Script, so a caller needs no table of its own. The second
// return value is false when the id is out of range.
func ScriptName(script uint16) (string, bool) {
	name := C.nx_script_name(C.uint16_t(script))
	if name == nil {
		return "", false
	}
	return C.GoString(name), true
}

// PosTagID reports the stable id for a POS tag name ("NOUN", "ns"), or false when unknown.
func PosTagID(name string) (uint16, bool) {
	cName := C.CString(name)
	defer C.free(unsafe.Pointer(cName))
	id := uint16(C.nx_pos_tag_id(cName))
	if id == 0 {
		return 0, false
	}
	return id, true
}

// Language reports the BCP 47 tag of this engine's primary language profile.
//
// The engine is the authority: a profile supplied as JSON reports its own tag, not the default
// the constructor would otherwise have assumed.
func (t *Tokenizer) Language() string {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.engine == nil {
		return ""
	}
	tag := C.nx_engine_profile_tag(t.engine)
	if tag == nil {
		return ""
	}
	return C.GoString(tag)
}

// RuntimeProfileTags reports the BCP 47 tags of profiles this engine registered at runtime.
//
// Compiled profiles are always available and are not repeated here; this lists what was added
// afterwards, one entry per language a pack brought.
func (t *Tokenizer) RuntimeProfileTags() []string {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.engine == nil {
		return nil
	}
	count := uint32(C.nx_engine_profile_count(t.engine))
	tags := make([]string, 0, count)
	for index := uint32(0); index < count; index++ {
		tag := C.nx_engine_profile_tag_at(t.engine, C.uint32_t(index))
		if tag != nil {
			tags = append(tags, C.GoString(tag))
		}
	}
	return tags
}

// CategoryName reports the UCD General_Category name for a category value ("Ll", "Nd", "Mn"),
// or false when out of range.
func CategoryName(category uint16) (string, bool) {
	name := C.nx_category_name(C.uint16_t(category))
	if name == nil {
		return "", false
	}
	return C.GoString(name), true
}

// LoadLanguagePack installs a language pack directory.
//
// The pack's tag must resolve to a compiled profile or its own profile.json, and its lexicon
// must have been folded with that profile's fold. Packs are script-scoped: they add a lexicon
// rather than replacing the primary one. kind names the token source the pack reports:
// "base", "domain", or "user".
func (t *Tokenizer) LoadLanguagePack(packDir string, kind string) error {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.engine == nil {
		return ErrTokenizerClosed
	}
	if kind == "" {
		kind = "base"
	}
	cDir := C.CString(packDir)
	defer C.free(unsafe.Pointer(cDir))
	cOptions := C.CString(`{"kind":"` + kind + `"}`)
	defer C.free(unsafe.Pointer(cOptions))
	if status := C.nx_load_language_pack(t.engine, cDir, cOptions); status != C.NX_OK {
		return statusError(status)
	}
	return nil
}

// AddLexicon adds a script-scoped lexicon for profileTag and returns its index.
func (t *Tokenizer) AddLexicon(profileTag string) (uint32, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.engine == nil {
		return 0, ErrTokenizerClosed
	}
	cTag := C.CString(profileTag)
	defer C.free(unsafe.Pointer(cTag))
	var index C.uint32_t
	if status := C.nx_engine_add_lexicon(t.engine, cTag, &index); status != C.NX_OK {
		return 0, statusError(status)
	}
	return uint32(index), nil
}

// LoadLexiconDict loads one lexicon file into a lexicon slot (kind 0 base, 1 user, 2 domain).
func (t *Tokenizer) LoadLexiconDict(index uint32, path string, kind uint32) error {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.engine == nil {
		return ErrTokenizerClosed
	}
	cPath := C.CString(path)
	defer C.free(unsafe.Pointer(cPath))
	if status := C.nx_load_lexicon_dict(t.engine, C.uint32_t(index), cPath, C.uint32_t(kind)); status != C.NX_OK {
		return statusError(status)
	}
	return nil
}

// SentenceTokens is one sentence and the tokens of that sentence. Token offsets are
// relative to the sentence, which is what a per-sentence pipeline wants.
type SentenceTokens struct {
	Sentence string
	Tokens   []Token
}

// LanguageForScript reports the BCP 47 tag of the language profile this engine uses for a
// script id.
//
// Token.Script says which writing system a token is in; this says which language policy that
// system falls under for this engine, including a profile a language pack registered. The
// second return value is false when the id is out of range.
func (t *Tokenizer) LanguageForScript(script uint16) (string, bool) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.engine == nil {
		return "", false
	}
	tag := C.nx_engine_profile_tag_for_script(t.engine, C.uint16_t(script))
	if tag == nil {
		return "", false
	}
	return C.GoString(tag), true
}

// LanguageOf reports the language a token's script resolves to.
func (t *Tokenizer) LanguageOf(token Token) (string, bool) {
	return t.LanguageForScript(token.Script)
}

// TokenizeSentences tokenizes a document one sentence at a time.
func (t *Tokenizer) TokenizeSentences(text string, mode Mode) ([]SentenceTokens, error) {
	sentences, err := SplitSentences(text)
	if err != nil {
		return nil, err
	}
	out := make([]SentenceTokens, 0, len(sentences))
	for _, sentence := range sentences {
		tokens, err := t.Tokenize(sentence, mode)
		if err != nil {
			return nil, err
		}
		out = append(out, SentenceTokens{Sentence: sentence, Tokens: tokens})
	}
	return out, nil
}

// SplitSentences splits text into sentences with the UAX #29 rules.
//
// Script-neutral: Latin abbreviations, CJK full stops, and Arabic question marks go through
// the same rules. It needs no tokenizer, and the pieces concatenate back to the input.
func SplitSentences(text string) ([]string, error) {
	if text == "" {
		return nil, nil
	}
	cText := C.CString(text)
	defer C.free(unsafe.Pointer(cText))

	ctx := &sentenceContext{text: text}
	if status := C.nx_go_split_sentences(cText, C.size_t(len(text)), unsafe.Pointer(ctx)); status != C.NX_OK {
		return nil, statusError(status)
	}
	return ctx.out, nil
}

func posTagName(posID uint16) string {
	name := C.nx_pos_tag_name(C.uint16_t(posID))
	if name == nil {
		return ""
	}
	return C.GoString(name)
}

func statusError(status C.NxStatus) error {
	message := C.GoString(C.nx_status_message(status))
	// The status says what class of failure happened; the thread-local detail says why.
	if detail := C.GoString(C.nx_last_error()); detail != "" {
		return errors.New(message + ": " + detail)
	}
	return errors.New(message)
}
