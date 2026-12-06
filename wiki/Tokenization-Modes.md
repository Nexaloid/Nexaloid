# Tokenization Modes

Four modes. They differ in **how many candidates the engine reports**, not in how it reads text.

| mode | what it returns | use it for |
|---|---|---|
| `Accurate` | the best path: one partition of the input | indexing, counting, anything that needs one answer |
| `Full` | **every** word-level candidate the lexicon and rules produced, overlapping spans included | dictionary-style suggestions, autocomplete, "which words are in here" |
| `Search` | the Accurate path plus expansions from each token's own policy | search indexing that must not lose a query term |
| `RecallSearch` | every lattice candidate plus n-grams, deduplicated | maximum recall; you will filter afterwards |

## How they relate

- `Full` is **not** a segmentation. Its spans overlap, so joining them does not reconstruct the input.
- `Search` preserves every **non-whitespace** token on the Accurate path, then adds expansions. It does
  not wander into unrelated spans.
- `RecallSearch` is a superset of `Search`.
- All four modes agree on offsets: `start_byte`/`end_byte` slice the UTF-8 bytes exactly, in every mode.

```python
from nexaloid import Mode, Tokenizer

tokenizer = Tokenizer()
try:
    text = "南京市长江大桥"
    accurate = tokenizer.tokenize(text, Mode.Accurate)
    search = tokenizer.tokenize(text, Mode.Search)
    recall = tokenizer.tokenize(text, Mode.RecallSearch)
    full = tokenizer.tokenize(text, Mode.Full)

    assert {(t.start_char, t.end_char) for t in accurate} <= {
        (t.start_char, t.end_char) for t in search
    }
    assert {(t.start_char, t.end_char) for t in search} <= {
        (t.start_char, t.end_char) for t in recall
    }
    assert len(full) >= len(accurate)
finally:
    tokenizer.close()
```

## Choosing, in practice

- **Indexing documents**: `Search`. It keeps every token the accurate path used and adds the
  expansions the profile declares, which is what stops a query from missing a document.
- **Rendering a highlighted view**: `Accurate`. You need a partition, and this one tiles the input.
- **Doing your own scoring over candidates**: `RecallSearch`, then keep whatever wins your score.
- **Showing "words in this text"**: `Full`. It is the only mode that reports candidates the path did
  not choose.

## Whitespace

By default, whitespace is not reported as a token. With `preserveWhitespace` (Python
`Tokenizer(preserve_whitespace=True)`) the tokens reconstruct the input byte for byte — asserted for
Chinese, Thai, Japanese and Arabic mixed text.

## Unknown runs

A run of characters the lexicon does not know is reported according to the profile's unknown-word
strategy: as one token (spaced scripts), as a cluster run (scripts without a lexicon), or split per
cluster. `Full` splits such a run per cluster even when `Accurate` reports the whole run — that is why
`Accurate ⊄ Full` for Japanese and Korean text, and it is documented behaviour rather than a defect.