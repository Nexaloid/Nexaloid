# Plugins and Domain Bundles

Two extension mechanisms, with different jobs.

| mechanism | supplies | lives in |
|---|---|---|
| **plugin** (CandidateProvider) | new candidates from a model — words the lexicon does not know | a shared library, ABI-checked |
| **domain bundle** | a dictionary plus optional model, versioned and hashed | a directory with `release.json` |

## Plugins

A plugin implements the candidate-provider ABI. The core runs without any plugin; loading one is a
deliberate opt-in per engine.

- **ABI version is checked at load.** A plugin built for a different ABI is refused with a message that
  names both versions, rather than crashing later.
- **Failures name their cause.** A missing file, a wrong architecture, a bad manifest — each produces a
  message that says which.
- **Introspection.** A loaded provider can be described: name, version, ABI, and whether it is thread
  safe, so tooling does not have to guess.

Two models ship as plugins:

| plugin | model | what it does |
|---|---|---|
| HMM lattice | `.nxhmm` | recovers unknown words over a Han run with a word-discovery model |
| Entity BMES | `.nxbmes` | tags entity spans (organisation, person, place, and domain-specific types) |

```python
from nexaloid import Tokenizer, hmm_artifact_path, hmm_plugin_path

tokenizer = Tokenizer()
tokenizer.load_plugin(hmm_plugin_path(), str(hmm_artifact_path()))
```

## Domain bundles

A bundle is a **release artefact**, not a directory of loose files:

```
releases/2026.12.05/
  release.json          schema, versions, compatibility, hashes
  dict/…                the domain lexicon
  providers/…           optional ABI-matched providers
```

`release.json` declares, under `compat`:

| field | meaning |
|---|---|
| `core` | the range of core versions this bundle supports |
| `plugin_abi` | the plugin ABI the providers inside were built for |
| `artifact_format` | the model format version |

All three are **enforced** at load. A bundle naming an unsupported schema, or a plugin ABI this runtime
does not accept, is refused with a message that says which field disagreed — the failure mode being
prevented is a bundle that loads and then produces wrong tokens.

## Immutability

Published bundles carry per-file hashes and a recorded manifest hash. A release-integrity check verifies
them, so a bundle that was edited after publication is detected rather than trusted. The check is part
of the release pipeline, not a separate ritual.

## Which repository owns what

Domain repositories (finance, legal, medical) depend on the generic ones, never the reverse:

```
data factory → model repositories (HMM, BMES) → domain repositories → releases
```

A domain bundle therefore names versions of things it did not build, which is why `compat` is a
first-class field rather than a comment.