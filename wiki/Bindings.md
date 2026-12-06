# Bindings

Every binding is a thin wrapper over the same C ABI — none of them reimplements the tokenizer, so the
results are identical across languages for the same dictionary and profile.

| binding | package | native source |
|---|---|---|
| Python | `nexaloid` (+ `nexaloid-data`) | `libnexaloid` via `ctypes` |
| Node.js | `@nexaloid/nexaloid` | N-API addon, prebuilt per platform |
| Rust | `nexaloid` → `nexaloid-sys` → `nexaloid-sys-<platform>` | static archive per target |
| Go | `github.com/Nexaloid/Nexaloid/bindings/go` | cgo against the C ABI |
| C++ | header-only `nexaloid.hpp` | `libnexaloid` |
| Zig | `bindings/zig` SDK | `libnexaloid` |

## Version agreement

Each binding declares a range of core versions it accepts (`SUPPORTED_CORE`), and refuses to open a
native library outside it. The range moves with the release: publishing `2026.1202.9` moves both the
runtime version and the range together, so a release always accepts its own core. If you see

```
native runtime 2026.1202.6 does not satisfy >=2026.0,<2027
```

the binding and the native library come from different releases. Reinstall both from the same version
rather than mixing them.

## Python

```python
from nexaloid import Tokenizer
tokenizer = Tokenizer()                 # packaged dictionary by default
tokens = tokenizer.tokenize("南京市长江大桥")
tokenizer.close()                       # the engine holds a native handle: always close it
```

`nexaloid.compat_jieba` offers `cut`, `lcut`, `cut_for_search`, `lcut_for_search`, `load_userdict`,
`add_word`, `del_word` and `suggest_freq` for code that already uses jieba.

## Node.js

```javascript
const { Tokenizer } = require("@nexaloid/nexaloid");
const tokenizer = new Tokenizer();
```

The addon reports its platform through `prebuilds/`; a missing prebuild is an install problem, not a
code problem.

## Rust

```rust
use nexaloid::{Mode, Tokenizer};

let tokenizer = Tokenizer::new_default()?;
let tokens = tokenizer.tokenize("南京市长江大桥", Mode::Accurate)?;
```

The facade crate carries no binaries. It depends on `nexaloid-sys`, which depends on the per-platform
crate for its target — so `cargo add nexaloid` downloads only what that platform needs.

## Go

```go
import "github.com/Nexaloid/Nexaloid/bindings/go/nexaloid"

tokenizer, err := nexaloid.NewWithOptions(nexaloid.Options{
	DictPath: "data/dict/nexaloid.nxdict",
})
```

The module ships static archives under `lib/<platform>/`, so a cgo build needs no DLL beside the
executable. Version tags are `bindings/go/v1.0.0` — the module has its own semantic version because
Go does not accept a date-shaped major.

## C and C++

```c
NxConfig config = {0};
config.dict_path = "data/dict/nexaloid.nxdict";
NxEngine *engine = NULL;
if (nx_engine_new(&config, &engine) != NX_OK) { /* nx_last_error() says why */ }
```

The header documents the whole ABI. Two rules worth knowing: every array parameter carries its length,
and a `NULL` costs pointer **clears** a connection matrix rather than meaning "no change".

## Zig

The SDK in `bindings/zig` exposes the same engine with Zig types. The example in its README is a
complete program and is compiled by the project's own checks.

## What is verified per binding

Each binding's regression suite runs against the freshly built core in CI, on the platforms the release
targets. The binding surface is also checked for **coverage**: every exported C function that a binding
claims to wrap is asserted to be present, so a new ABI entry cannot quietly go unwrapped.