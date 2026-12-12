package nexaloid

import (
	"fmt"
	"os"
	"path/filepath"
	"runtime"
)

// DefaultDictPath is the dictionary that ships inside this module.
//
// Every other binding bundles data: the Rust crate has its own data crate, the Python and npm
// packages depend on data packages. Go required a caller-supplied path, so `go get` alone produced
// a tokenizer that could not tokenize anything. This resolves the bundled copy from the module
// directory the Go toolchain extracted, so no environment variable is involved.
func DefaultDictPath() string {
	_, file, _, ok := runtime.Caller(0)
	if !ok {
		return ""
	}
	return filepath.Join(filepath.Dir(file), "data", "dict", "nexaloid.tsv")
}

// NewDefault builds a tokenizer on the bundled dictionary, the way the Python `Tokenizer()` and the
// Rust `new_default()` do.
//
// A module published without its data directory is the failure this guards: the core reports a bare
// `io error`, which sends the reader to the tokenizer instead of to the missing file.
func NewDefault() (*Tokenizer, error) {
	path := DefaultDictPath()
	if _, err := os.Stat(path); err != nil {
		return nil, fmt.Errorf("bundled dictionary missing at %s: %w (reinstall the module, the data ships with it)", path, err)
	}
	return New(path)
}
