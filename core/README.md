# C11 tokenizer runtime

The shared library, static archive and two optional model providers build
from C sources. The [public header](include/nexaloid.h) is shared by all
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
The file digest helper uses the public-domain routines credited in [sha256.c](src/host/sha256.c).

## Cross builds and compatibility tests

The packaging commands use Zig 0.17.1 as a C cross compiler. Both build
systems compile the same C11 sources. The Zig binding uses the public C ABI.

```powershell
zig build install plugins -Doptimize=ReleaseFast -p ".work/native-c11-$PID"
zig build test
```

CTest and `zig build test` exercise the components and the Unicode 16.0.0
normalization, grapheme, word and sentence conformance files. CTest also
checks candidate reuse and runs the public C regression against shared and static libraries.

From the repository root, run `python tools/check_c11_parity.py` to build
a private CMake candidate or pass `--library PATH` for an existing library.
The test checks 1,044 records against the pre-migration output. Each line of
`data/golden/native_stream.sha256` covers one JSON record, including the
input and every output field. The corpus exercises all four modes, unigram
and bigram decoding, sentence splits and selected user words. Pass
`--reference PATH` for a second library to locate the first differing token.
Review any proposed fixture changes separately from implementation changes.

The C11 runtime corrects character offsets when a long segment backs up to
whitespace, preserves tokens after a filtered token, and rolls back language
pack registration after a load failure. A digest mismatch returns
`NX_ERR_INVALID_CONFIG`. Focused regression tests cover these cases separately.

## Regenerate Unicode data

The runtime uses Unicode 16.0.0. The generated C tables include an index
of 128-codepoint pages. Pages with identical property IDs share storage.
Building the components requires neither Python nor a Unicode download.

To regenerate the tables, extract the [Unicode 16.0.0 database](https://www.unicode.org/Public/zipped/16.0.0/UCD.zip)
into `.work/ucd-16.0.0` at the repository root. Run the following from the
repository root and compare the output with the checked-in table.

```powershell
$out = ".work/unicode-$PID"
python tools/unicode_gen.py --ucd .work/ucd-16.0.0 --out "$out/unicode_data.inc"
git diff --no-index --ignore-cr-at-eol core/generated/unicode_data.inc "$out/unicode_data.inc"
```

The [Unicode license](UNICODE-LICENSE.txt) covers the generated data.

## Source layout

The public C API and plugin ABI are defined in [include](include).
The implementation under [src](src) uses private headers. The generated Unicode
table lives in [generated](generated), separate from handwritten code and test fixtures.
The Python integration suite builds the [test plugins](tests/plugins) in temporary
directories. Production providers have their own [build targets](providers/CMakeLists.txt).

The [source lists](sources) contain one C file per line, relative to this directory.
CMake, Zig, the browser builder and the native SDK packager read these lists.

| List | Contents | Consumers |
|---|---|---|
| `components.txt` | Unicode processing and Viterbi algorithms | Component tests, browser and native libraries |
| `portable.txt` | In-memory dictionaries, profiles and segmentation pipeline | Browser and native libraries |
| `native.txt` | Host services and language pack loading | Native libraries |

Add each runtime source to one list. Include new private headers in the SDK
allowlist in [package_native_sdk.py](../tools/package_native_sdk.py).
The SDK contains the runtime sources for a build with `BUILD_TESTING=OFF`.
Use the repository checkout to run the tests.

## Internal contract

[tokenize.c](src/pipeline/tokenize.c) coordinates one segment at a time.
[candidates.c](src/pipeline/candidates.c) projects dictionary and rule matches
back to complete clusters, applies boundary constraints and adds fallback edges.
It releases temporary mapping tables before returning the cluster view and
candidate edges. The segment owns both arrays until output is complete.

Candidate and scoring plugins may change the graph before [decode.c](src/pipeline/decode.c)
reads it. Decoding copies the selected edges into an independent path. Filters,
expanders and taggers can edit that path without overwriting the candidate graph.
[output.c](src/pipeline/output.c) reads the path for accurate and search modes,
the graph for full mode, and both for recall search. The [pipeline test](tests/pipeline.c)
decodes one graph twice with different transition costs and checks that the
candidate bytes stay identical.

The scanner records byte offsets. Grapheme and word boundaries use codepoint
indices. Each folded codepoint records its original cluster, so a match
cannot end within an expansion such as the two letters produced by `ß`.
The legacy Turkic profile folds standalone ASCII `I` to `i` in the text
stream and to `ı` in dictionary keys. This difference is preserved for
compatibility and can prevent a dictionary match.

The caller owns the buffers specified by [internal.h](src/internal.h). Cluster positions
are half-open, and each edge must advance at least one cluster. Unigram
decoding scans stable start buckets. Bigram decoding preserves the original
insertion order of edges ending at a given position. In either case the
first maximum wins. Changing that order can change token provenance even
when both paths have the same text and total score.
