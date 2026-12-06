package nexaloid

import (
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
func NewDefault() (*Tokenizer, error) {
	return New(DefaultDictPath())
}