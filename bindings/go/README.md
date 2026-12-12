# Nexaloid Go

Go bindings for the Nexaloid tokenizer. The module ships its own native library per platform and
its own dictionary, so `go get` is enough: no DLL to place, no `PATH`, no `LD_LIBRARY_PATH`, no
`NEXALOID_DATA_DIR`.

## Install

```bash
go get github.com/Nexaloid/Nexaloid/bindings/go/nexaloid
```

## Usage

```go
package main

import (
	"fmt"
	"log"

	"github.com/Nexaloid/Nexaloid/bindings/go/nexaloid"
)

func main() {
	tokenizer, err := nexaloid.NewDefault()
	if err != nil {
		log.Fatal(err)
	}
	defer tokenizer.Close()

	tokens, err := tokenizer.Tokenize("昨日中概股集体跌超百分之五", nexaloid.Search)
	if err != nil {
		log.Fatal(err)
	}
	for _, token := range tokens {
		fmt.Printf("%s source=%s flags=%d\n", token.Text, token.Source, token.Flags)
	}
}
```

`NewDefault()` loads the dictionary bundled at `nexaloid/data/dict/nexaloid.tsv`. Pass
`nexaloid.New(<path>)` only when a different dictionary is wanted (`.tsv` source form; the compiled
`.nxdict` is the Python/npm data-package format and is not what this binding's `New` expects).

## Token Contract

`Search` preserves every non-whitespace token on the Accurate path, including single-character and repeated-position tokens, and adds in-boundary Han 2-gram / 3-gram expansions. `RecallSearch` also adds explicit lattice candidates.

`Token.Source` uses the public `Source` type and its `String()` method returns the stable name. `Token.CustomRuleIndex()` returns the custom rule's 1-based JSON array index when the token came from `SourceRule` and `Flags` is nonzero.

## Concurrency and lifecycle

All methods serialize access to the native engine, so `Close` can safely race
with tokenization or mutation. `Close` is idempotent. Methods called after
close return `ErrTokenizerClosed`; use `errors.Is` when testing for it.

## Development and publishing

```powershell
cd bindings/go
python ..\..\tools\stage_go_module.py   # refresh lib/<platform>/ and data/dict from the core build
go test -race ./...
```

`lib/` and `data/` are committed on purpose: Go modules are fetched from git, so staged files have
to be in the tree, not in `.gitignore`. They are rebuilt by `stage_go_module.py`, whose result is
committed with the binding change.

Publishing is a tag: the version lives in [`VERSION`](VERSION), and the module release is
`git tag bindings/go/v$(cat VERSION) && git push origin bindings/go/v<VERSION>`. Bump `VERSION`
whenever the binding or its bundled native library changes; `proxy.golang.org` serves the tag as a
new module version.
