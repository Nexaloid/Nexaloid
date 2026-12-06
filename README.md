# Nexaloid CPP Release Branch

This branch tracks the latest released Nexaloid CPP entry files.

Version: core-v2026.1202.9

## Use

Download the matching `nexaloid-cpp-<version>-<platform>.zip` asset from the GitHub Release for native libraries, or copy its `lib/` directory into this checkout.

```sh
c++ -std=c++17 -Iinclude examples/regression.cpp -Llib -lnexaloid -o regression
```

The dictionary is bundled at `data/dict/nexaloid.nxdict`.

## Token Contract

Search preserves every non-whitespace token on the Accurate path, including single-character and repeated-position tokens, and adds in-boundary Han 2-gram / 3-gram expansions. RecallSearch also adds explicit lattice candidates.

`NxToken.source` identifies the token origin. For rule tokens, a nonzero `flags` value is the custom rule's 1-based JSON array index. Plugin tokens use `flags` for plugin-defined subtypes.

The optional BMES HMM lattice artifact is bundled at `data/hmm/bmes_hmm_wordhub_lattice.nxhmm`.
The optional HMM CandidateProvider plugin source is bundled at `plugins/hmm_lattice_plugin.zig`.
The entity CandidateProvider plugin source is bundled at `plugins/entity_bmes_plugin.zig`.
Matching release assets include prebuilt `lib/nexaloid_plugin_hmm_lattice.*` and
`lib/nexaloid_plugin_entity_bmes.*` libraries when available.
Prefer JSON over a bare artifact path, for example `{"artifact":"data/hmm/bmes_hmm_wordhub_lattice.nxhmm","hmm_score":-14.0,"lexicon_score":-5.0,"thread_safe":true}`: it calibrates the HMM candidate weight and, unlike a bare path, can declare `thread_safe`, without which batch tokenization stays serialized.
The release-safe entity model is bundled at `data/entity/entity_bmes_perceptron.nxbmes`.
Load it with the JSON config `{"artifact":"data/entity/entity_bmes_perceptron.nxbmes","score_per_char":3.0,"edge_penalty":10.0,"min_margin":35.0,"thread_safe":true}`;
a bare artifact path cannot carry `thread_safe`, which leaves batch tokenization serialized (~1.26x slower).
