# Browser tokenizer in C11

The standalone WebAssembly module uses the native C11 tokenizer, built-in
language profiles, rules, and in-memory user dictionary. Each module instance
has one engine. It processes the entire input in accurate mode and returns
UTF-8 byte offsets and token sources. Files, dynamic plugins, and background
workers are unavailable in the demo.

## Build and check

Run these PowerShell commands from `core/` with Python 3, Node.js, and the
[WASI SDK](https://github.com/WebAssembly/wasi-sdk). Set `WASI_SDK_PATH` to
the extracted SDK directory.

```powershell
$dir = ".work/browser-$PID"
$wasm = "$dir/nexaloid_wasm.wasm"
python c11/wasm/build.py --cc "$env:WASI_SDK_PATH/bin/clang" -o $wasm
node c11/wasm/check.mjs $wasm
```

A system Clang with WebAssembly support, `wasm-ld`, compiler runtime builtins
for wasm32, and WASI libc also works. Use `--cc clang --sysroot /path/to/sysroot`
if the compiler needs an explicit WASI sysroot. Alternatively, use `--cc zig`
to compile the same C11 sources with `zig cc`.

The build links libc statically in reactor mode. The check rejects modules
with any host imports and tests all eight demo functions. Browsers can
instantiate the binary with an empty import object.

## Compare with the Zig reference

Use Zig 0.17.1 and the same working directory and variables as above.

```powershell
zig build wasm -Dc11=false --cache-dir "$dir/zig-cache" --prefix "$dir/reference"
node c11/wasm/check.mjs $wasm "$dir/reference/bin/nexaloid_wasm.wasm"
```

The comparison checks each token's start, end, and source across 19 language
profiles. Cases include combining marks, emoji sequences, dictionary overlap,
and an input longer than 512 grapheme clusters.

## Demo ABI

Pass UTF-8 bytes through the exported `memory`. Allocate with `demo_alloc(len)`,
copy the bytes into the returned address, and release the allocation with
`demo_free(ptr, len)` after the call. Recreate JavaScript views of memory
after calls that can grow it.

| Function | Result |
| --- | --- |
| `demo_init(tag_ptr, tag_len)` | Returns 0 on success, 1 for an unknown language, or 2 for allocation failure. A successful call clears the dictionary. |
| `demo_add_word(ptr, len, score)` | Returns 0 on success, 1 before initialization, or 2 on failure. |
| `demo_tokenize(ptr, len)` | Returns the number of tokens, or 0 for empty output or failure. |
| `demo_result_start(i)`, `demo_result_end(i)` | Return the inclusive start and exclusive end byte offsets. |
| `demo_result_source(i)` | Returns the token source ID defined in [nexaloid.h](../../include/nexaloid.h). |

Read indices from zero through the returned count minus one. Results remain
available until the next tokenization or successful initialization.
