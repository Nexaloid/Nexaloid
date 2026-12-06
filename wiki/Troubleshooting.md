# Troubleshooting

## The constructor refuses to build an engine

### `invalid config: profile JSON: … not a profile object`

The JSON you passed is valid but not a profile. A profile needs `tag` and a non-empty `scripts` list;
`segmentation`, `fold`, `unknown` and `ngrams` refine it.

### `invalid config: profile JSON: a "scripts" entry or a mode name is not known to this runtime`

You named a script this build does not know, or misspelled a mode. The message names the offending value.

### `invalid config: dictionary … : a file could not be read`

The path is wrong, or the file is not readable. Check the path first: every binding resolves a default
dictionary differently, and a relative path resolves against the **process working directory**, not the
package.

### `invalid config: new engine: the dictionary was folded differently`

The dictionary declares a fold (for example `nfkc` + case fold) that the profile does not use. A
mismatched pair produces wrong offsets rather than an error, so it is refused. Build the dictionary with
the profile's fold, or load the profile that matches it.

### `native runtime <version> does not satisfy <range>`

The binding and the native library come from different releases. Reinstall both from the same version.

## Tokenization looks wrong

### Characters are being split that should stay together

Check the writing system. A script with no lexicon in this release (Thai, Khmer, Lao, Burmese) segments
at the grapheme cluster — correct, but coarse. Add words with `load_language_pack`.

### `Full` reports spans that `Accurate` does not

That is what `Full` is: every candidate, overlapping. `Full` is not a partition and joining its tokens
does not rebuild the input.

### Offsets do not match `len(text)`

Character offsets count **grapheme clusters**, not codepoints. `दुनि` is two clusters and four codepoints.
Use `start_byte`/`end_byte` for slicing bytes and character offsets for slicing strings; do not compare
them to `len(text)` outside CJK and Latin.

## Loading a dictionary

### `invalid config: … the compiled dictionary is NXDICT4 …`

Nothing to fix: a version-3 file is refused rather than read unsafely. Rebuild it with
`tools/nxdict_builder.py`, which emits `NXDICT4`.

### Mapping a dictionary costs memory

A mapped binary dictionary shares pages between engines (about 0.1 MB private per engine). The text form
is parsed per engine. If memory is the constraint, use `.nxdict`.

## Plugins

### `plugin error: … the library or one of its dependencies could not be loaded`

The wrong architecture, or a missing dependency beside the library. The message names the path.

### `plugin error: … targets plugin ABI <n> but this runtime accepts <m>`

The provider was built for another ABI. Rebuild it against the runtime you are loading it into.

## Domain bundles

### `domain bundle … is missing release.json`

The path is a directory but not a bundle. A bundle is a release artefact with a manifest; point at the
release directory.

### `bundle … targets plugin ABI <n> but this runtime accepts <m>..<k>`

The bundle's `compat.plugin_abi` disagrees with this runtime. Use the bundle built for this core, or
upgrade the core.

## Packaging

### npm install succeeds but the addon is missing

The prebuild for your platform is absent. Check `prebuilds/` in the installed package; if the platform
is not listed, use the native SDK instead.

### `go get` cannot resolve the module

Use the full path and the module's own version:

```bash
go get github.com/Nexaloid/Nexaloid/bindings/go@v1.0.0
```

The Go module has a `v1` line because Go reads a date-shaped version as a major number and would demand
a `/v2026` suffix.

## Still stuck

Open an issue with the exact message. Every error in this project is written to be actionable: if one
is not, that is a bug worth reporting.