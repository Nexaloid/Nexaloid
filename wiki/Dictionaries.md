# Dictionaries

Two on-disk forms, one loader. The binary form is what you ship; the text form is what you edit.

| format | size | startup | use it for |
|---|---|---|---|
| `nexaloid.tsv` | ~14 MB | parsed and inserted line by line | development, review, small dictionaries |
| `nexaloid.nxdict` | ~75 MB | memory-mapped; shared between engines | production |

The text form is a TSV: `word<TAB>score[<TAB>pos]`. The binary form is a double-array trie plus a
POS table, compiled from the TSV by `tools/nxdict_builder.py`.

## The binary format

Magic `NXDICT4`. The magic carries the version, so a reader never guesses what follows.

```
magic "NXDICT4\0"   (8)
fold form, casefold (2)
codepoint count, state count, entry count (12)
codepoint table      u32 × codes     — padded to 8
state base table     u32 × states    — padded to 8
state check table    u32 × states    — padded to 8
word id + score      u32,f32 × states — padded to 8
entries              (u16 len, u16 pos, f32 score, key bytes)…
POS table            u16 × entries   — padded to 8
```

Every table starts on an **eight-byte boundary**, and the loader **verifies** that instead of assuming
it. This is not cosmetic: version 3 placed the first table at byte 22, so reading it through an aligned
slice was undefined behaviour — tolerated by x86, a `SIGBUS` on ARMv7. That is exactly how the defect
was found, and why the format moved to v4. A misaligned file is now refused with an error rather than
read.

## Folding

A dictionary records the fold its keys were written with, and the loader **refuses** a dictionary whose
fold differs from the profile that would own it — a silently mismatched pair produces wrong offsets
rather than an error, which is worse.

| fold | applies |
|---|---|
| `none` | identity: raw codepoints |
| `nfc` | canonical composition |
| `nfkc` | compatibility composition |
| `nfkc` + case fold | the shipped Chinese and Latin dictionaries |

If you build your own dictionary, build it with the fold the profile declares. `tools/nxdict_builder.py`
takes `--fold` and `--casefold`; `tools/build_language_pack.py` applies the pack's own fold for you.

## Which path resolves by default

| binding | default |
|---|---|
| Python | packaged `nexaloid.nxdict`, then `.tsv` |
| Node.js | `data/dict/nexaloid.tsv` |
| Rust | `Tokenizer::new_default()` loads the bundled `nexaloid.nxdict` |
| Go | `New("")` loads nothing; pass a path or use `NewWithOptions` |
| C++ | `Tokenizer(NxConfig{})` loads nothing; set `dict_path` |
| C | set `NxConfig.dict_path` |

## Memory behaviour

A mapped binary dictionary costs about **0.1 MB of private committed memory per engine**, because the
pages are shared. Parsing the text form into an engine costs tens of MB and tens of milliseconds, so the
difference is a performance property, never a correctness one.

## Adding words at runtime

- `add_word(word, score, pos_id)` — one word into the engine's own lexicon.
- `load_lexicon_dict` — a dictionary file into a specific lexicon index, with a target kind (base, user,
  domain).
- `add_lexicon(profile_tag)` — a new script-scoped lexicon, so an engine can hold several at once.

Runtime words live in the engine; they are not persisted. Vocabulary that must survive a restart belongs
in a dictionary file.

## Languages without a lexicon

Thai, Khmer, Lao and Burmese ship without a lexicon in the current release. They segment at the grapheme
cluster, which is correct but coarse. `load_language_pack` or `load_profile` is how you add words without
rebuilding the core.