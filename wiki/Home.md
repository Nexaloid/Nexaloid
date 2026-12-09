# Nexaloid

A multilingual tokenizer: one engine, nineteen compiled language profiles, five bindings, and a C ABI
other languages can call.

This wiki is the operator's view — how to install it, what each mode means, what the dictionary
formats are, and what the project actually verifies before it publishes.

## Start here

| page | what it answers |
|---|---|
| [Getting Started](Getting-Started) | install it and tokenize something in five minutes |
| [Languages](Languages) | which languages ship, what each profile does, and what happens outside them |
| [Tokenization Modes](Tokenization-Modes) | Accurate, Full, Search and RecallSearch, and when each is right |
| [Dictionaries](Dictionaries) | the text and binary formats, folding, and the on-disk layout |
| [Bindings](Bindings) | Python, Node.js, Rust, Go, C++, Zig — and what each one defaults to |
| [Plugins and Domain Bundles](Plugins-and-Domain-Bundles) | the provider ABI, HMM and entity models, bundle compatibility |
| [Releases](Releases) | how a tag becomes a GitHub Release plus PyPI, npm and crates.io packages |
| [Verified Behaviour](Verified-Behaviour) | the properties the project asserts, and how they are checked |
| [Troubleshooting](Troubleshooting) | what each error means and what to do about it |

## The one-paragraph version

Text goes through bytes → codepoints → grapheme clusters (UAX #29) → typed units → a lattice → a
Viterbi path. Every token carries its byte span, its character span, the writing system it belongs
to, the language policy that system falls under, and where the token came from. A profile decides
folding, unknown-word strategy and search expansion; a lexicon supplies words; a plugin can supply
candidates the lexicon does not know.

## Current release

**2026.1209.0** — see [Releases](Releases) for what changed and how it was verified.

## Editing these pages

The pages here are generated from `wiki/` in the [repository](https://github.com/Nexaloid/Nexaloid).
Edit them there: the sync workflow overwrites the wiki on every change under that directory, so an edit
made in the web interface would be lost on the next publish.