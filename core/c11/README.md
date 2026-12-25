# C11 tokenizer runtime

The shared library, static archive and two optional model providers build
from C sources. The [public header](../include/nexaloid.h) is shared by all
native bindings. The [browser demo](wasm/README.md) uses the same tokenizer
with a single-threaded, in-memory adapter.

## Native build

Run from `core/` with CMake 3.16 or newer, Ninja and a C11 compiler.
Tests use the repository dictionary. If the binary dictionary is missing,
run `python tools/nxdict_builder.py data/dict/nexaloid.tsv data/dict/nexaloid.nxdict`
from the repository root first.

```powershell
$build = ".work/native-$PID"
cmake -S . -B $build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build $build
ctest --test-dir $build --output-on-failure
cmake --install $build --prefix "$build/install"
```

Use `-DNEXALOID_PROVIDERS=OFF` to omit model providers. The install tree
contains headers in `include/`, archives in `lib/`, and shared libraries
in `bin/` on Windows or `lib/` on Linux and macOS. Set `NEXALOID_LIB` to
the absolute path of the installed shared library when testing Python.
The CMake build uses the bundled [yyjson](vendor/yyjson/LICENSE) parser.
The providers use [miniz](providers/vendor/miniz/LICENSE) for decompression.
The file digest helper uses the public-domain routines credited in `sha256.c`.

## Cross builds and reference tests

The existing packaging commands use Zig 0.17.1 as a C cross compiler.
The production libraries contain C11 translation units. Use `-Dc11=false`
to select the original implementation for native, provider or browser builds.

```powershell
zig build install plugins -Doptimize=ReleaseFast -p ".work/native-c11-$PID"
zig build install plugins -Dc11=false -Doptimize=ReleaseFast -p ".work/reference-$PID"
zig build test test-plugins
zig build test -Dc11=false
```

The Zig tests exercise the reference and, by default, compare C11 components
against it on deterministic random lattices, every valid Unicode scalar and
random byte strings. The comparison covers full case folding and origin spans
under 24 combinations of folding options. The suite uses Unicode 16.0.0
normalization and boundary conformance files.

From the repository root, run `python tools/check_c11_parity.py` for an
end-to-end comparison. It builds both libraries in temporary directories,
loads each in a separate Python process, and compares the callback payload
and every token field for all four modes with and without a bigram matrix.
It also compares sentence splits. Inputs use the repository dictionary,
built-in profiles and selected user words with nontrivial folding.
Agreement checks compatibility with existing behavior. Use the language
quality tests to evaluate segmentation accuracy separately.

The C11 runtime corrects character offsets when a long segment backs up to
whitespace, preserves tokens after a filtered token, and rolls back language
pack registration after a load failure. A digest mismatch returns
`NX_ERR_INVALID_CONFIG`. Focused regression tests cover these cases separately.

## Regenerate Unicode data

Both backends use Unicode 16.0.0. The generated C tables include an index
of 128-codepoint pages. Pages with identical property IDs share storage.
Building the components requires neither Python nor a Unicode download.

To regenerate the tables, extract the [Unicode 16.0.0 database](https://www.unicode.org/Public/zipped/16.0.0/UCD.zip)
into `.work/ucd-16.0.0` at the repository root. Run the following from the
repository root and compare both outputs with the checked-in files.

```powershell
$out = ".work/unicode-$PID"
python tools/unicode_gen.py --ucd .work/ucd-16.0.0 --out "$out/tables.zig" --c-out "$out/unicode_data.inc"
git diff --no-index --ignore-cr-at-eol core/src/unicode/tables.zig "$out/tables.zig"
git diff --no-index --ignore-cr-at-eol core/c11/unicode_data.inc "$out/unicode_data.inc"
```

The [Unicode license](UNICODE-LICENSE.txt) covers the generated data.

## Internal contract

The scanner records byte offsets. Grapheme and word boundaries use codepoint
indices. Each folded codepoint records its original cluster, so a match
cannot end within an expansion such as the two letters produced by `ß`.
The legacy Turkic profile folds standalone ASCII `I` to `i` in the text
stream and to `ı` in dictionary keys. This difference is preserved for
compatibility and can prevent a dictionary match.

The caller owns the buffers specified by `internal.h`. Cluster positions
are half-open, and each edge must advance at least one cluster. Unigram
decoding scans stable start buckets. Bigram decoding preserves the original
insertion order of edges ending at a given position. In either case the
first maximum wins. Changing that order can change token provenance even
when both paths have the same text and total score.
