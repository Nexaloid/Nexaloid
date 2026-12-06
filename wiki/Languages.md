# Languages

Nineteen profiles are compiled into the core. A profile is not a list of words: it decides how text
is **folded**, how units may be **cut**, which **unknown-word strategy** applies, and how **search**
expands. That is why one binary behaves correctly for all of them.

| tag | writing system | what the profile does |
|---|---|---|
| `zh-Hans` | Han | dictionary; full segmentation, simplified forms |
| `zh-Hant` | Han | dictionary; traditional forms folded onto the same keys |
| `ja` | Han, Kana | dictionary; kana runs follow the Japanese boundary policy |
| `ko` | Hangul | dictionary; Hangul syllables are never split |
| `th` | Thai | dictionary segmentation via the `NexaloidThai` pack (`releases/pack-th`); the core alone falls back to clusters |
| `km` | Khmer | **no lexicon in this release** — cluster segmentation |
| `lo` | Lao | **no lexicon in this release** — cluster segmentation |
| `my` | Myanmar | **no lexicon in this release** — cluster segmentation |
| `en` | Latin | contractions (`don't`) and decimals (`3.14`) stay atomic |
| `de` | Latin | Latin folding, German run-together words left whole |
| `fr` | Latin | elision kept with its word (`l'école`) |
| `es` | Latin | Latin folding, common punctuation separate |
| `vi` | Latin | Latin folding with Vietnamese diacritics preserved |
| `tr` | Latin | dotted/dotless `i` handled per Turkish casing |
| `ru` | Cyrillic | words kept whole |
| `el` | Greek | words kept whole |
| `ar` | Arabic | harakat and ligatures stay with their base letter |
| `he` | Hebrew | words kept whole |
| `hi` | Devanagari | conjuncts are never split (one cluster stays one token) |

## Outside the nineteen

"Full support" cannot mean only the profiles that ship. Anything else still tokenizes, and the
behaviour is defined rather than an error:

- the tokens **partition** the input — nothing is dropped
- every token carries its `script_name`
- `language_of` reports **`und`**, never an invented tag

```python
from nexaloid import Tokenizer

engine = Tokenizer(preserve_whitespace=True)
try:
    sample = "გამარჯობა მსოფლიო"          # Georgian, no profile
    tokens = engine.tokenize(sample)
    assert "".join(token.text for token in tokens) == sample
    assert all(token.script_name for token in tokens)
    assert engine.language_of(tokens[0]) == "und"
finally:
    engine.close()
```

What differs is granularity: a script with no lexicon is cut at the grapheme cluster, so Tibetan
`བོད་ཡིག` comes back as clusters rather than words, and a spaced script such as Georgian returns whole
whitespace-delimited runs.

## A script with no compiled profile

Tested for Tibetan, Georgian, Armenian, Ethiopic, Sinhala, Tamil, Telugu, Bengali, Gujarati, Gurmukhi,
Cherokee, Deseret, Ogham, Runic and Mongolian: all fifteen partition correctly, name their script, and
report `und`.

## Adding a language without a core release

- **Language pack** — `load_language_pack(dir)`. A directory with `profile.json`, `pack.json` and a
  folded lexicon. Script-scoped: it adds a lexicon rather than replacing the primary one.
- **Runtime profile** — `load_profile(json)` / `NewFromProfile`. A JSON profile becomes a real
  language policy at runtime.

A pack is the right shape when you have words; a profile is the right shape when you need different
rules. Both are data, so neither needs a new build.

## How this is checked

Every profile is asserted to tile its own golden corpus in all four modes, to nest correctly
(Accurate ⊆ Search ⊆ RecallSearch), to agree across the single, object-batch and text-blob paths, and
to be deterministic across repeated calls. The corpus is asserted to still hold at least nineteen
languages, so a profile cannot be dropped quietly. See [Verified Behaviour](Verified-Behaviour).