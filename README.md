# Nexaloid

[English](README.md) | [中文](README.zh-CN.md)

Nexaloid is a Chinese tokenizer runtime. The core is implemented in C11, exposes a stable C ABI, and ships bindings for Python, Node.js, C++, Zig, Go, and Rust.

It is designed for workloads that need correctness, throughput, and cross-language consistency, such as search engines, RAG pipelines, e-commerce catalogs, and text analytics.

---

## Languages

Nineteen language profiles ship in the core. A profile decides how text is folded, how units may be
cut, which unknown-word strategy applies, and how search expands — so the same binary behaves
correctly for each of these without a separate build:

| tag | writing system | note |
|---|---|---|
| `zh-Hans` | Han | dictionary, full segmentation |
| `zh-Hant` | Han | dictionary, traditional forms routed through the same fold |
| `ja` | Han, Kana | lattice; a released pack lives in [`NexaloidJapanese`](https://github.com/Nexaloid/NexaloidJapanese) |
| `ko` | Hangul | dictionary; Hangul syllables are kept whole |
| `th` | Thai | lattice; a released pack lives in [`NexaloidThai`](https://github.com/Nexaloid/NexaloidThai) |
| `km` | Khmer | **no lexicon in this release** — cluster segmentation |
| `lo` | Lao | **no lexicon in this release** — cluster segmentation |
| `my` | Myanmar | **no lexicon in this release** — cluster segmentation |
| `en` | Latin | treebank-style punctuation: `it.` is `it` + `.`, abbreviations keep theirs |
| `de` `fr` `es` `vi` `tr` | Latin | per-language folding, including Turkish dotted/dotless `i` |
| `ru` | Cyrillic | words kept whole |
| `el` | Greek | words kept whole |
| `ar` | Arabic | harakat and ligatures stay with their base |
| `he` | Hebrew | words kept whole |
| `hi` | Devanagari | conjuncts are never split |

`ja` and `th` need a **language pack** — a directory of lexicon data downloaded from that language's
repository release — to reach their measured quality. Without it they still tokenize, but the profile
alone is coarse (Japanese 0.5025 vs 0.9471, Thai 0.0566 vs 0.8480 boundary F1), and the Python
binding warns once when that happens. `km`, `lo` and `my` ship as pilot packs (`v0.1.0`): each passes
its L1 gate against silver labels, and silver is not human gold, which is why they stay at 0.x. The
pack is loaded explicitly:

```python
from nexaloid import Tokenizer

tokenizer = Tokenizer(language="ja")
tokenizer.load_language_pack("path/to/nexaloid-pack-ja-1.0.0")
```

### What is actually proven

A profile that compiles is not a language that is measured. These are the four with
frozen gold and a release gate, scored by
[`NexaloidBench`](https://github.com/Nexaloid/NexaloidBench) against other tokenizer
families on the same data:

| language | our F1 | strongest external tool | where it is measured |
|---|---|---|---|
| Chinese | **0.7931** | jieba 0.7452, pkuseg 0.7450 | UD_Chinese-GSD test |
| Japanese | **0.9471** | Sudachi C 0.9462 at the pack's granularity; Sudachi A 0.9811 and MeCab+UniDic 0.9911 segment finer | UD_Japanese-GSD test |
| Thai | **0.8480** | attacut 0.8465 | UD_Thai-PUD test |
| English | **0.9782** | Moses 0.9567, UAX #29 0.9457 | UD_English-EWT test |

The other fifteen profiles tokenize correctly but carry no measured quality claim.
`km`, `lo` and `my` fall back to grapheme clusters until someone ships a lexicon.

Anything **outside** those nineteen still tokenizes. The tokens partition the input, each carries its
`script_name`, and `language_of` reports **`und`** rather than inventing a tag:

```python
from nexaloid import Tokenizer

engine = Tokenizer(preserve_whitespace=True)
try:
    sample = "გამარჯობა მსოფლიო"
    tokens = engine.tokenize(sample)
    assert "".join(token.text for token in tokens) == sample
    assert all(token.script_name for token in tokens)
    assert engine.language_of(tokens[0]) == "und"
finally:
    engine.close()
```

A language pack (`load_language_pack`) or a runtime profile (`load_profile`) is what turns cluster
segmentation into word segmentation without rebuilding the core.

---

## What Nexaloid Is

- A dictionary-based Chinese segmentation engine using a double-array trie and Viterbi decoding
- A conservative **Search** mode: it expands only the Accurate/Viterbi best path; **RecallSearch** is available when you need more aggressive candidate recall over all lattice edges
- An explainable tokenizer: every token carries source, offsets, and score
- An optional CandidateProvider plugin ABI; the core runs independently without plugins
- A `nexaloid` command line that tokenizes with no code and reports an installation's state with `--doctor`
- C ABI and language bindings preserve both UTF-8 byte offsets and Unicode character offsets

---

## Quick Start

### Install

| registry | package | command |
|---|---|---|
| PyPI | `nexaloid` | `pip install nexaloid` (pulls `nexaloid-data`) |
| npm | `@nexaloid/nexaloid` | `npm install @nexaloid/nexaloid` |
| crates.io | `nexaloid` | `cargo add nexaloid` |
| Go modules | `github.com/Nexaloid/Nexaloid/bindings/go` | `go get github.com/Nexaloid/Nexaloid/bindings/go@v1.0.0` |
| native SDK | C, C++, Zig | download a `nexaloid-core-<version>-<platform>.zip` from [Releases](https://github.com/Nexaloid/Nexaloid/releases) |

`pip install nexaloid` pulls `nexaloid-data` (the 78 MB dictionary and the models). With
`--no-deps`, add it explicitly; `nexaloid --doctor` names whatever is missing.

The dictionary, the language packs and the domain bundles are versioned data with their own
downloads — they are not shipped inside the wheel:

| what | how to get it | use it with |
|---|---|---|
| Chinese dictionary | `pip install nexaloid-data`, or `dict-v<version>` from [NexaloidDict releases](https://github.com/Nexaloid/NexaloidDict/releases) | `Tokenizer()` |
| Japanese pack 1.0.0 | [`nexaloid-pack-ja-1.0.0.zip`](https://github.com/Nexaloid/NexaloidJapanese/releases/latest/download/nexaloid-pack-ja-1.0.0.zip) | `Tokenizer(language="ja").load_language_pack(<dir>)` |
| Thai pack 1.0.0 | [`nexaloid-pack-th-1.0.0.zip`](https://github.com/Nexaloid/NexaloidThai/releases/latest/download/nexaloid-pack-th-1.0.0.zip) | `Tokenizer(language="th").load_language_pack(<dir>)` |
| Khmer pilot pack 0.1.0 | [`nexaloid-pack-km-0.1.0.zip`](https://github.com/Nexaloid/NexaloidKhmer/releases/latest/download/nexaloid-pack-km-0.1.0.zip) | `Tokenizer(language="km").load_language_pack(<dir>)` |
| Lao pilot pack 0.1.0 | [`nexaloid-pack-lo-0.1.0.zip`](https://github.com/Nexaloid/NexaloidLao/releases/latest/download/nexaloid-pack-lo-0.1.0.zip) | `Tokenizer(language="lo").load_language_pack(<dir>)` |
| Myanmar pilot pack 0.1.0 | [`nexaloid-pack-my-0.1.0.zip`](https://github.com/Nexaloid/NexaloidMyanmar/releases/latest/download/nexaloid-pack-my-0.1.0.zip) | `Tokenizer(language="my").load_language_pack(<dir>)` |
| finance bundle | [NexaloidFinance releases](https://github.com/Nexaloid/NexaloidFinance/releases) | `Tokenizer.load_domain_bundle(<dir>)`, on a core that satisfies the bundle's `compat.core` |

Every zip ships a `manifest.json` and a `.sha256`; a pack is a directory, so extract it once and
point `load_language_pack` at it.

The current release is **2026.1209.0**. Every published package for a release carries the same
version, and a tag is what publishes them: pushing `core-v<version>` runs the packaging pipeline,
which is why the GitHub Release, PyPI, npm and crates.io never drift apart.

### Version lines

Two numbers describe a runtime and they are not interchangeable:

- **release train** — `2026.1209.0`: what a tag publishes, and the version every package carries.
- **runtime line** — `2.4.0`: what the native library reports through `nx_runtime_version()`, and
  what `core_satisfies()` compares against.

A date-shaped release keeps the tree's runtime version and derives the binding compatibility range
from it, so `2026.1209.0` ships the `2.4.0` runtime. Domain bundles declare `core >=2.0,<3` and load
on it. A semantic tag (`core-v2.5.0`) moves both lines; `set_release_version.py --runtime-version`
is the explicit override. Language packs are data only and carry no such claim.

### Command line

The Python package installs a `nexaloid` script (`python -m nexaloid` works without it):

```powershell
nexaloid "南京市长江大桥"                  # tokens, space separated
echo 中文混排English | nexaloid -m search # read stdin, Search mode
nexaloid --output json "南京市长江大桥"    # text, offsets, POS, source, score
nexaloid --doctor                        # what is installed and what is missing
```

### Python

```python
from nexaloid import Tokenizer

tokenizer = Tokenizer()
for token in tokenizer.tokenize("武汉市长江大桥"):
    print(token.text, token.start_byte, token.end_byte, token.source, token.score)

# jieba-compatible API
import nexaloid.compat_jieba as jieba
print(jieba.lcut("研究生命起源"))
# ['研究', '生命', '起源']
```

```powershell
$env:PYTHONPATH = "$PWD\bindings\python\src"
python -c "import nexaloid.compat_jieba as jieba; print(jieba.lcut('武汉市长江大桥'))"
```

#### jieba API Compatibility

Projects that already use jieba can keep common function names by changing the import:

```python
import nexaloid.compat_jieba as jieba
```

The currently compatible module-level APIs include `cut`, `lcut`, `cut_for_search`, `lcut_for_search`, `load_userdict`, `add_word`, `del_word`, and `suggest_freq`.

`cut` returns an iterator of strings, and `lcut` returns a list. `cut_for_search` uses the conservative `Search` mode, which avoids cross-boundary candidates such as `市长` in `武汉市长江大桥`; use the native `Mode.RECALL_SEARCH` when you need more aggressive recall. `load_userdict` accepts jieba-style `word freq tag` text dictionaries. Passing `tag` to `add_word` emits a warning because the runtime `nx_add_word` ABI has no tag parameter (tagged words must come from a dictionary), while `use_paddle=True` raises `NotImplementedError`; `HMM=True` loads the bundled BMES HMM plugin to recover unknown words. Use `nexaloid.Tokenizer` directly when you need offsets, source, score, or batch tokenization.

### Node.js

```javascript
const { Tokenizer } = require("@nexaloid/nexaloid");

const tokenizer = new Tokenizer();
console.log(tokenizer.lcut("武汉市长江大桥"));
// ['武汉市', '长江大桥']
tokenizer.close();
```

```powershell
cd bindings/node
npm run build
npm run test:binding
```

### C++

```cpp
#include <nexaloid.hpp>

NxConfig cfg{};
cfg.dict_path = "data/dict/nexaloid.tsv";   // .nxdict is also supported
nexaloid::Tokenizer tokenizer(cfg);
for (const auto& word : tokenizer.cut("武汉市长江大桥"))
    std::cout << word << "\n";
```

### Go

```go
tokenizer, _ := nexaloid.New("data/dict/nexaloid.tsv")
defer tokenizer.Close()
tokens, _ := tokenizer.Tokenize("武汉市长江大桥", nexaloid.Accurate)
```

### Rust

```rust
use nexaloid::{runtime_version, Mode, Tokenizer, VERSION};

assert_eq!(runtime_version()?, VERSION);
let tokenizer = Tokenizer::new_default()?;
let tokens = tokenizer.tokenize("武汉市长江大桥", Mode::Accurate)?;
```

Every Rust engine initialization compares the `nexaloid` crate, `nexaloid-sys`, and native runtime versions. Missing or mismatched native versions fail before an engine is created; plugin ABI and model-format checks run when a plugin is loaded.

---

## Tokenization Modes

| Mode | Behavior |
|------|----------|
| **Accurate** | Viterbi shortest-path decoding; pure whitespace tokens are filtered by default, unless `preserve_whitespace` is enabled |
| **Search** | Preserves every non-whitespace token on the Accurate best path, including single-character and repeated-position tokens, then adds Han 2-gram / 3-gram expansions without crossing path boundaries |
| **RecallSearch** | Preserves the Accurate path, then adds all explicit lattice candidates and their Han 2-gram / 3-gram expansions for maximum recall |
| **Full** | Kept for compatibility with jieba's `cut_all` / full-mode API shape; in the current version it behaves exactly like Accurate |

Raw `Search` / `RecallSearch` token output is positional and is not deduplicated by text. Convenience `cut_for_search` APIs keep their search-term behavior by filtering one-character terms and deduplicating text.

---

## Whitespace

Nexaloid filters pure whitespace tokens by default, which is usually better for search and RAG pipelines. Enable whitespace preservation when you need to reconstruct the input shape; spaces, tabs, newlines, full-width spaces, and similar spans are emitted as standalone tokens:

```python
from nexaloid import Tokenizer

tokenizer = Tokenizer(preserve_whitespace=True)
print(tokenizer.lcut("中文 English\t混排\n第二行"))
# ['中文', ' ', 'English', '\t', '混排', '\n', '第二行']
```

The same switch is exposed through `NxConfig.preserve_whitespace` in the C ABI and through constructor options in each language binding.

---

## Default Dictionary and Formats

The core engine supports both the text format (`.tsv`) and the binary packed-trie format (`.nxdict`).
`.nxdict` is compact, about 75 MiB, loads quickly, and can be memory-mapped on Windows. `.tsv` must be parsed and inserted line by line, so startup is slower; it is mainly useful for development and debugging. Use `.nxdict` in production.

Default constructor behavior by binding:

| Language | Default dictionary behavior |
|----------|-----------------------------|
| **Python** | `Tokenizer()` first looks for packaged `nexaloid.nxdict`, then falls back to `.tsv` |
| **Node.js** | `new Tokenizer()` prefers `data/dict/nexaloid.nxdict` and falls back to `nexaloid.tsv` |
| **CLI** | `nexaloid` resolves the dictionary the same way `Tokenizer()` does; `--dict` overrides it |

For Python, `pip install nexaloid` also pulls in `nexaloid-data`, which carries the
dictionary and models. They are published separately because the dictionary is 78 MB and
identical for every platform and Python version; embedding it in each platform wheel cost
about 0.49 GB per release. The platform wheels are ~0.8 MB as a result. If you install with
`--no-deps`, add `nexaloid-data` alongside, or point `NEXALOID_DATA_DIR` at a directory
holding `dict/`, `hmm/` and `entity/`.

| **Rust** | `Tokenizer::new_default()` loads the bundled `nexaloid.nxdict` |
| **C++** | `Tokenizer(NxConfig{})` does not auto-load a dictionary; set `dict_path` explicitly |
| **Go** | `New("")` does not auto-load a dictionary; pass a path or use `NewWithOptions` |

### On-disk layout

The binary format is `NXDICT4`. Its magic carries the version, so a reader never guesses: the tables
after the header start on **eight-byte boundaries**, which the loader checks rather than assumes.
That matters because v3 placed the first table at byte 22 — reading it through an aligned slice is
undefined behaviour, tolerated by x86 and a `SIGBUS` on ARMv7, which is exactly how it was found.
A misaligned file is now refused with an error instead of being read.



---

## Built-in Rule Configuration

The rule matcher adds candidates for structured tokens such as URLs, email addresses, ISO timestamps, Windows paths, IPv6 addresses, number-unit spans, market-day expressions such as `T+3日`, and mixed ASCII terms such as `GPT-5.5`. Built-in rules are enabled by default.

### Configurable Built-in Rules

| Rule name | Example | Default score |
|-----------|---------|---------------|
| `url` | `https://example.com/path` | 300.0 |
| `email` | `user@example.com` | 300.0 |
| `timestamp` | `2025-03-15T10:30:00` | 300.0 |
| `windows_path` | `C:\Users\name\file.txt` | 300.0 |
| `ipv6` | `::1`, `2001:db8::1` | 300.0 |
| `number_unit` | `100mg`, `5%` | 300.0 |
| `market_day` | `T+3日`, `T-1日` | 300.0 |
| `ascii_term` | `onnxruntime-gpu`, `GPT-5.5` | 3.0 |

Scores are internal decoder weights, not strict probabilities. During Viterbi decoding, each candidate edge's `score` is added directly to the path base score. A high score such as 300.0 strongly protects structured tokens from being split, while a low score such as 3.0 for `ascii_term` can still lose to higher-scoring dictionary entries.

### Configuration Example

```python
from nexaloid import Tokenizer

tokenizer = Tokenizer(rule_config={
    "ascii_term": False,        # Disable the ascii_term rule
    "scores": {
        "url": 120.0,
        "email": 120.0,
    },
})
```

> Rule configuration only controls candidates generated by rules. Entries from the base or user dictionary can still cover the same span and keep their own source. For example, if `GPT-5.5` already exists in the dictionary, the final token may have `source=base_dict` even though the `ascii_term` rule can also propose the same span.

---

## Custom Rules

Custom rules are defined as JSON, parsed by the C11 core, and behave consistently across all language bindings.

### Supported Rule Kinds

| Kind | Description | Example |
|------|-------------|---------|
| `prefixed_number` | Prefix + digits | `SH600519` |
| `charset_span` | Continuous span constrained to a charset | Uppercase alphanumeric SKU |
| `ascii_chain` | Constrained charset span that must contain specified substrings | `onnxruntime-gpu` |
| `number_unit` | Number + unit | `50mg`, `10%` |
| `literal_sequence` | Ordered sequence of literals, numbers, or charset spans | `T+3日`-style expressions |
| `contains_span` | Left boundary + middle charset span + right boundary | Domain-specific wrapped formats |

Common fields are `name`, `kind`, `score`, `enabled`, and `boundary`. `boundary` accepts `none`, `ascii`, or `ascii_or_han`.

### JSON Rule Example

```json
{
  "version": 1,
  "rules": [
    {
      "name": "stock",
      "kind": "prefixed_number",
      "prefixes": ["SH", "SZ", "HK"],
      "digits": {"min": 4, "max": 6},
      "score": 80
    },
    {
      "name": "sku",
      "kind": "charset_span",
      "charset": "A-Z0-9-_",
      "min_len": 4,
      "max_len": 32,
      "score": 60
    },
    {
      "name": "model_name",
      "kind": "ascii_chain",
      "charset": "A-Za-z0-9.-",
      "must_contain": ["-", "."],
      "min_len": 4,
      "max_len": 32,
      "score": 80
    },
    {
      "name": "dose",
      "kind": "number_unit",
      "units": ["mg", "%", "mmol/L"],
      "score": 90
    }
  ]
}
```

### Loading APIs

| Function | Description |
|----------|-------------|
| `load_rules_json(json_str)` | Load rules from a JSON string |
| `load_rules(file_path)` | Load rules from a JSON file |
| `clear_rules()` | Clear all custom rules |

All bindings (C, Node.js, C++, Zig, Go, Rust) expose equivalent functions and pass JSON through to the core unchanged, keeping matching behavior consistent.

### Custom Rule Token Flags

For tokens produced by custom rules, the `flags` field stores the **1-based index in the JSON rules array**. The first rule has index 1. This index applies only to custom rules and does not include built-in rules. Disabled rules still occupy their array position, so indexes remain stable for auditing and debugging.

### Audit Tool

```powershell
python tools/rule_audit.py data/rules/v4_sample_rules.json data/badcases/rules_v4.json
```

---

## Architecture

All bindings call the public [C ABI](core/include/nexaloid.h). The native library and
[browser module](core/wasm/README.md) share the C11 segmentation pipeline.
The native host also manages files, locks, batches and dynamic plugins.

```text
UTF-8 input
  -> grapheme clusters, original offsets and segmentation units
  -> dictionary and rule matches, boundary and unknown-word fallbacks
  -> optional candidate providers and edge scorers
  -> unigram or bigram Viterbi decoding
  -> optional path filters, expanders and POS tagging
  -> mode-specific output with original offsets
```

### Core source files

| Directory under `core/` | Responsibility |
|---|---|
| [src/text](core/src/text) | UTF-8, normalization, Unicode boundaries and offset mapping |
| [src/lexicon](core/src/lexicon) | Dictionaries, language profiles, packs and transition costs |
| [src/pipeline](core/src/pipeline) | Chunking, rules, candidate generation, decoder selection and output modes |
| [src/decoder](core/src/decoder) | Stable edge indexing and Viterbi algorithms |
| [src/host](core/src/host) | Engine lifetime, batch API, diagnostics, plugin hooks and domain bundles |
| [providers](core/providers) | Optional HMM and entity BMES plugins |
| [tests](core/tests) | Component tests, Unicode conformance, path replay and plugin fixtures |

The [pipeline contract](core/README.md#internal-contract) explains how a candidate
graph and the selected path are used by the four output modes.

---

## Features

### Dictionary System

| Feature | Description |
|---------|-------------|
| Base dictionary | About 585k words, double-array trie; can be memory-mapped on Windows |
| User dictionary | Runtime overlay trie, supports TSV or binary NXDICT |
| Domain dictionary | Dedicated trie via `NxConfig.domain_dict_path`; tokens report `domain_dict` provenance |
| NXDICT binary | Compact packed trie, about 75 MiB, fast loading, mmap-capable |

### Performance

| Feature | Description |
|---------|-------------|
| Batch tokenization | Uses parallel worker threads only when no plugins are loaded. Loading any plugin, including the HMM CandidateProvider, currently serializes batch work because plugin thread safety is not part of the ABI. Callbacks/results are still emitted in input-array order, while token order within each input is unchanged |
| Long-text segmentation | Splits on sentence boundaries into chunks of at most 512 characters |
| Lattice index | O(1) candidate edge lookup by start character |
| Thread model | Without plugins, the same engine can tokenize concurrently. With plugins, batch tokenization stays serialized unless every loaded plugin declares `"thread_safe": true`; a single engine still must not be mutated (`nx_add_word`, `nx_reload_user_dict`) while tokenization is running |

### Cross-Language Consistency

All bindings call the same core engine. With the same input and dictionary, token text and offsets should match exactly across languages.

### Plugin ABI

`core/include/nexaloid_plugin.h` defines eight hook interfaces. Only CandidateProvider is currently available; the others are reserved.

| Hook kind | ID | Description | Status |
|-----------|----|-------------|--------|
| Candidate Provider | 1 | Inject extra candidate edges into the lattice | Implemented (ABI v2+) |
| Boundary Scorer | 2 | Adjust boundary weights | Reserved |
| Edge Scorer | 3 | Adjust edge scores before decoding | Implemented (ABI v3) |
| Token Filter | 4 | Drop final tokens | Implemented (ABI v3) |
| Token Expander | 5 | Replace a final token with sub-spans | Implemented (ABI v3) |
| POS Tagger | 6 | Part-of-speech tagging | Reserved |
| Entity Recognizer | 7 | Entity recognition | Reserved |
| Normalizer | 8 | Text normalization | Reserved |

Plugins are loaded through `nx_load_plugin`. ABI v2 gives CandidateProviders the scanner's codepoints, offsets, character classes, and flags, avoiding a second UTF-8 scan; ABI v3 adds edge scoring plus token filter/expander callbacks, and the loader remains compatible with ABI v1/v2 providers. Hook plugins are separate libraries: a candidate provider cannot also register as a filter. Edge scorers adjust scores in place before Viterbi; filters receive the decoded path and a keep bitmap; expanders replace a token with sub-spans inside its original range. Plugins write candidates into the lattice using character offsets, and the core maps those offsets back to byte offsets before Viterbi decoding. A plugin candidate cannot replace a base-dictionary word with the same span, may not cut through or sit inside a multi-character base word, and may not overlap a loaded user-dictionary span unless both edges have the same span; longer spans that fully contain base words (entity superspans) are still accepted.

Batch tokenization stays serialized when any loaded plugin is present unless **every** plugin is declared thread-safe in its config:

```json
{"artifact":"data/hmm/bmes_hmm_wordhub_lattice.nxhmm","thread_safe":true}
```

Only declare the flag for a plugin whose instance state is safe for concurrent `nx_plugin_provide_candidates` calls (read-only model data plus per-call allocations). Bindings that deliver each token through a Python/JS/Go callback may still be limited by callback overhead even when the core runs multiple workers.

### HMM Plugin

The optional BMES HMM lattice artifact is located at:

```text
data/hmm/bmes_hmm_wordhub_lattice.nxhmm
data/hmm/bmes_hmm_wordhub_lattice.manifest.json
```

This artifact is produced by the `NexaloidHMM` project and consumed by the HMM CandidateProvider plugin. It is packaged with Python, Node.js, Rust, and native SDK releases, and remains opt-in at the binding layer.

Bindings expose the bundled artifact path:

```python
from nexaloid import hmm_artifact_path, hmm_manifest
print(hmm_artifact_path())
print(hmm_manifest()["quality"]["lattice_heldout"]["token_f1"])
```

```javascript
const { hmmArtifactPath, hmmManifest } = require("@nexaloid/nexaloid");
console.log(hmmArtifactPath);
console.log(hmmManifest().quality.lattice_heldout.token_f1);
```

```rust
println!("{}", nexaloid::bundled_hmm_artifact_path().display());
```

HMM plugin configuration example, accepting either an artifact path or JSON. Pass JSON, because
a bare path cannot carry `thread_safe` and would leave batch tokenization serialized:

```json
{"artifact":"data/hmm/bmes_hmm_wordhub_lattice.nxhmm","hmm_score":-14.0,"lexicon_score":-5.0,"thread_safe":true}
```

The Python and Node bindings build this config for you (`hmm_plugin_config()` / `hmmPluginConfig()`),
reading `hmm_score` and `lexicon_score` from `manifest["runtime"]` so the shipped binary and the
binding cannot disagree. `check_nxhmm.py` in `NexaloidHMM` diffs that manifest block against the
plugin's compiled-in defaults.

`hmm_score` is an empirical weight used directly as the candidate edge score during Viterbi decoding. It is added with rule scores and dictionary log-probabilities, and controls the merge strength for unknown words. The default value, -14.0, is audited with manually selected risk cases, WordHub cases, and structured-token probes (`tools/hmm_score_audit.py`) to balance recall and segmentation precision.

Read the runtime numbers as `manifest["runtime_plugin_baseline"]`, not
`manifest["quality"]`: the latter scores a Python lexicon-lattice decoder that is stronger than
what ships, and the WordHub heldout overlaps the artifact's own lexicon by 98.3 %, so the HMM
decoder channel contributes nothing on it. See `NexaloidHMM/README.md`.

Two more knobs control candidate hygiene:

| Key | Default | Behavior |
|---|---|---|
| `lexicon_score` | `-5.0` | Score for lexicon-backed candidates. Above the unknown fallback (-10/char) but below ordinary dictionary words, so a hint cannot split or outrank a longer base-dictionary entry. |
| `max_unknown_len` | artifact `max_unknown_len` (currently `2`) | Longest HMM-only token (in characters). Longer decodes are dropped, which prevents over-merges such as `他来到了网易` while keeping 2–4 character lexicon words intact. |

A plugin candidate never replaces a base-dictionary edge with the same span: the dictionary keeps its text, source, and score. Known dictionary words therefore stay `base_dict` when the HMM plugin is loaded; only genuinely new spans come out as `plugin`. The plugin-level baseline is WordHub token F1 `0.9592` with `360/400` exact cases (`0.9498`/`350` before the hygiene rules).

### Domain Bundles

A domain release bundle publishes a dictionary, one or more entity artifacts, and (when built
with `--plugin`) the provider binaries for each target platform. Loading it is one call:

```c
NxStatus status = nx_load_domain_bundle(engine, "releases/2026.12.01", NULL);
```

```python
tokenizer.load_domain_bundle("releases/2026.12.01")
```

It reads `release.json`, checks `compat.core` against the running core, loads the domain
dictionary with `NX_SOURCE_DOMAIN_DICT` provenance, and loads every declared provider with the
config the bundle carries. `options_json` can disable steps: `{"verify": false}`,
`{"plugins": false}`, `{"dict": false}`.

This replaces the previous manual sequence — open the manifest, find the dictionary, work out
which provider binary the bundle expects, know that provider's private config keys, assemble the
JSON. `bindings/c/examples/domain_bundle.c` is the whole flow in C, and
`tools/check_domain_bundle.py` / `tools/check_c_domain_example.py` compile and run it.

### Plugin Introspection

```c
uint32_t count = 0;
nx_plugin_count(engine, &count);
NxPluginMetadata meta;
nx_plugin_metadata_at(engine, 0, &meta);
const char *defaults = NULL;
nx_plugin_default_config_at(engine, 0, &defaults);
```

Providers may export `nx_plugin_default_config_json`; the core picks it up at load and exposes it
alongside `name`/`version`/`abi_version`/`thread_safe`, so tooling can discover the tunables
instead of hardcoding a per-plugin schema. `tools/describe_plugins.py` prints them.

### Entity BMES Plugin

`core/providers/entity.c` is a model-backed CandidateProvider for entity nouns. It memory-maps a `.nxbmes` artifact produced by the separate `NexaloidBMES` project and runs an O/B/M/E/S averaged-perceptron decoder with hashed character, character-class, and gazetteer features. It remains opt-in and can propose entities that are absent from the base dictionary.

Source checkouts can build and stage the native plugin after building the core library:

```powershell
python tools/stage_assets.py
```

Load the plugin with either an artifact path or JSON configuration:

```json
{"artifact":"data/entity/entity_bmes_perceptron.nxbmes","score_per_char":3.0,"edge_penalty":10.0,"min_margin":35.0,"min_chars":2,"max_chars":64,"flags":4,"thread_safe":true}
```

Pass JSON rather than a bare path: `thread_safe` can only be declared in the config, and the provider holds no mutable state after init, so omitting the flag needlessly serializes batch tokenization (measured `1.26x` slower on an 8-thread batch). `manifest["runtime"]` publishes these values and the bindings build the config for you:

```python
from nexaloid import Tokenizer, entity_plugin_config, entity_plugin_path

tokenizer = Tokenizer()
tokenizer.load_plugin(entity_plugin_path(), entity_plugin_config())
```

For each decoded entity, `min_margin` filters the average per-character emission margin. Terms already present in the model's general lexicon are not emitted, keeping this CandidateProvider focused on unknown entities. Accepted scores are `min(400, score_per_char * margin - edge_penalty)`, so length alone cannot dominate dictionary paths. Model features are indexed at load time, and a high-precision gate skips full Viterbi inference on text without a strong entity signal. Unicode whitespace and punctuation are hard boundaries; `·`, `-`, `‐`, `‑`, `&`, and `/` remain internal only when both neighbors are letters or digits. ASCII entities still require ASCII boundaries. Emitted tokens use `source=plugin`, and `flags` defaults to `4` so it does not overlap the HMM plugin's `1`/`2` values. The bundled release-safe model is trained from THUOCL (MIT), JD comments (Apache-2.0), and deterministic synthetic examples; its manifest reports dev F1 `0.793487` and test F1 `0.864987`. At runtime the two conservative gates (proposal gate plus `min_margin`) make this a precision instrument rather than a complete extractor: measured precision `0.9355`/`0.9204` with recall `0.1815`/`0.1946` (dev/test) against human span labels. Batch tokenization runs in parallel only when the plugin declares `thread_safe`, which this provider supports.

Measure plugin overhead on a gzipped news JSONL corpus with interleaved rounds and a median threshold:

```powershell
python tools/entity_plugin_benchmark.py news.jsonl.gz --dict finance.tsv --rounds 7 --max-overhead 5
```

---

## C ABI

All exported functions use the `nx_` prefix. The main header is `core/include/nexaloid.h`.

| Function | Purpose |
|----------|---------|
| `nx_runtime_version` | Return the native runtime semantic version |
| `nx_engine_new` | Create an engine instance |
| `nx_engine_free` | Destroy an engine |
| `nx_tokenize` | Tokenize one input |
| `nx_tokenize_batch` | Batch tokenization with configurable thread count |
| `nx_add_word` | Add a word dynamically at runtime |
| `nx_reload_user_dict` | Reload the user dictionary |
| `nx_set_rule_config` | Set built-in rule enable masks and scores |
| `nx_load_rules_json` | Load custom rules from JSON |
| `nx_clear_rules` | Clear all custom rules |
| `nx_load_plugin` | Load a dynamic plugin |

Detailed declarations:

```c
NxStatus nx_engine_new(const NxConfig *config, NxEngine **out_engine);
void      nx_engine_free(NxEngine *engine);
NxStatus  nx_tokenize(NxEngine *engine, const char *text, size_t text_len,
                      NxMode mode, NxTokenCallback callback, void *user_data);
NxStatus  nx_tokenize_batch(NxEngine *engine, const char *const *texts,
                            const size_t *text_lens, size_t text_count,
                            NxMode mode, uint32_t thread_count,
                            NxBatchTokenCallback callback, void *user_data);
NxStatus  nx_add_word(NxEngine *engine, const char *word, size_t word_len,
                      uint32_t word_id, float score, uint16_t pos_id);
NxStatus  nx_reload_user_dict(NxEngine *engine, const char *user_dict_path);
NxStatus  nx_set_rule_config(NxEngine *engine, uint32_t enabled_mask,
                             const float *scores, size_t score_count);
NxStatus  nx_load_rules_json(NxEngine *engine, const char *json,
                             size_t json_len);
NxStatus  nx_clear_rules(NxEngine *engine);
NxStatus  nx_load_plugin(NxEngine *engine, const char *plugin_path,
                         const char *config_json);
```

`enabled_mask` uses `1u << NxRuleId`; pass `NX_RULE_ALL_MASK` for defaults. `scores` may be `NULL`, or an array ordered by `NxRuleId`.

Headers: `core/include/nexaloid.h`, `core/include/nexaloid_plugin.h`

---

## Token Output

Every token contains these fields:

| Field | Description |
|-------|-------------|
| `text` | Matched substring |
| `start_byte` / `end_byte` | UTF-8 byte offsets in the original input |
| `start_char` / `end_char` | Unicode codepoint offsets |
| `word_id` | Dictionary word ID; 0 for unknown and rule tokens |
| `pos_id` | Stable POS tag ID; `0` means unknown. Resolve it with `nx_pos_tag_name` |
| `source` | Origin: `base_dict`, `user_dict`, `rule`, `unknown`, or `plugin`; `domain_dict` is reserved |
| `flags` | Extra metadata; for custom-rule tokens, `flags` is the 1-based index in the JSON rules array |
| `score` | Internal decoder weight; higher is better. Scores from different sources are added directly and are not forced into a single probability scale |

### Part-of-Speech Tags

Dictionary entries carry a jieba-style tag from the TSV third column (or the NXDICT2 POS section). The core keeps a stable ID table in `core/src/host/runtime.c`: `0` is unknown, then `a, ad, ag, an, b, c, d, df, dg, e, f, g, h, i, j, k, l, m, mg, mq, n, ng, nr, nrfg, nrt, ns, nt, nz, nx, o, p, q, r, rg, rr, rz, s, t, tg, u, ud, ug, uj, ul, uv, uz, v, vd, vg, vi, vn, vq, w, x, y, z, zg`. IDs are append-only.

`const char *nx_pos_tag_name(uint16_t pos_id)` returns a static tag name, or `NULL` for `0`/out-of-range. Python exposes `token.pos`, Rust `token.pos()`, Go `token.Pos`, Node.js `token.pos`, and Zig `token.posName()`; C/C++ call the ABI directly. A runtime `add_word(word, freq, tag)` still warns because the `nx_add_word` ABI has no tag parameter; ship tagged words through a TSV/NXDICT dictionary instead.

---

## Dictionary Management

### Build the Base Dictionary

```powershell
python tools/dict_builder.py --out data/dict/nexaloid.tsv
```

The command auto-detects an installed `jieba` package; otherwise pass `--jieba-dict` with a `dict.txt` path. `data/dict/demote.tsv` lowers noisy base-word scores before `overlay.tsv` applies manual weighting.

### Compile Binary NXDICT

```powershell
python tools/nxdict_builder.py data/dict/nexaloid.tsv data/dict/nexaloid.nxdict
```

The compiled dictionary is not committed: it is 78 MB, derived and deterministic, so it was
costing 148 MB of history for two revisions. `tools/stage_assets.py` compiles it from
`data/dict/nexaloid.tsv` when it is missing, which is what a fresh clone sees. The dictionary
sources, format documentation and release artifacts live in
[NexaloidDict](https://github.com/Nexaloid/NexaloidDict);
`python tools/sync_to_checkout.py --nexaloid ../Nexaloid` there places a prebuilt copy in this
checkout when you would rather not spend the two seconds.

The builder emits the `NXDICT4` layout: the header declares the fold, every table starts on an
eight-byte boundary, the double-array metadata keeps `(word_id, score)`, and a trailing `uint16`
POS array is indexed by `word_id - 1`. The loader still accepts legacy `NXDICT1` and `NXDICT2`
files, but their tokens resolve to `pos_id = 0`.

### Validate Overlay

```powershell
python tools/validate_overlay.py data/dict/overlay.tsv
```

### Maintainer Flow: Import NexaloidData

> Normal users do not need this step. It is used to import reviewed candidate entries from the external `NexaloidData` repository.

```powershell
python tools/import_nexaloid_data.py --data-root ../NexaloidData
python tools/validate_overlay.py data/dict/generated/overlay.generated.tsv
```

---

## Development

A C11 compiler and CMake build the native libraries and both providers. These commands use PowerShell on Windows with Ninja. See the [build guide](core/README.md) for cross-compilation and regression tests.

```powershell
cd core
$build = ".work/native-$PID"
cmake -S . -B $build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build $build
ctest --test-dir $build --output-on-failure
cmake --install $build --prefix "$build/install"
$env:NEXALOID_LIB = (Resolve-Path "$build/install/bin/nexaloid.dll").Path
cd ..

# Python regression tests
$env:PYTHONPATH = "$PWD\bindings\python\src"
python tools\badcase_runner.py
python tools\validate_overlay.py
python tools\benchmark.py

cd bindings\go
go test ./nexaloid
```

## Benchmark

```powershell
$env:PYTHONPATH = "$PWD\bindings\python\src"
python tools\benchmark.py -n 1000
```

---

## Language Bindings

| Language | Directory | Status |
|----------|-----------|--------|
| C | `core/include/` | Stable C ABI |
| Python | `bindings/python/` | jieba-compatible API, batch support |
| Node.js | `bindings/node/` | N-API native addon |
| C++ | `bindings/cpp/` | RAII wrapper, header-only |
| Zig | `bindings/zig/` | SDK wrapper over the C ABI |
| Go | `bindings/go/` | cgo binding |
| Rust | `bindings/rust/` | safe wrapper + `-sys` crate |

### Using the Native SDK (C / C++ / Zig)

1. Check out the matching release branch: `release/c`, `release/cpp`, or `release/zig`
2. Download the zip for the same version and platform from [GitHub Releases](https://github.com/Nexaloid/Nexaloid/releases)
3. Extract it, then copy the zip's `lib/` directory into the root of your cloned checkout
4. Build and run the examples

Each SDK contains headers, the platform native library, examples, and `data/dict/nexaloid.nxdict`.

### Covered Platforms

| Platform |
|----------|
| linux-x64 |
| windows-x64 |
| darwin-x64 |
| darwin-arm64 |
| linux-arm64 |
| windows-arm64 |
| linux-musl |
| linux-armv7 |
| riscv64 |

Python and npm packages cover only the platforms that their pipelines actually build and test. Rust uses more granular target-specific native crates, such as `nexaloid-sys-linux-x64`, to stay within crates.io package size limits.

---

## Documentation

- **[Wiki](https://github.com/Nexaloid/Nexaloid/wiki)** — getting started, the language matrix, mode
  semantics, the dictionary formats, the release process and troubleshooting.
- **[Releases](https://github.com/Nexaloid/Nexaloid/releases)** — SDK archives, and the evidence each
  release was built from.
- **[Verified Behaviour](https://github.com/Nexaloid/Nexaloid/wiki/Verified-Behaviour)** — what the
  project asserts before it publishes, including the gate contract it holds itself to.
- **`wiki/`** — the source of the wiki pages, versioned with the code, so a documentation change is a
  reviewable diff.
