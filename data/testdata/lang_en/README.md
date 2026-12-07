# English gold fixture

English is written with spaces, so there is no lexicon to ship: the tokenizer's
`boundary` profile already finds the words. What this fixture pins is the **rule
layer** around them — the conventions a treebank uses and a naive splitter gets
wrong.

## Target convention

Gold is the surface layer of UD_English-EWT, rebuilt from the CoNLL-U `# text` line:
an MWT range (`1-2 don't`) replaces the two syntactic words it expands to, so `don't`
stays one token. Everything else is the plain word form.

| case | gold | why |
|---|---|---|
| `it.` | `it` `.` | a sentence period is its own token |
| `U.S.` | `U.S.` | an abbreviation keeps its final period (letter-dot-letter, or a known list) |
| `al-Qaeda` | `al` `-` `Qaeda` | EWT separates the hyphen; `e-mail` is the exception it accepts |
| `85%` | `85` `%` | a percent sign is not part of the number |
| `...` / `!!!` / `--` | one token | a repeated punctuation run is one token |
| `:)` | `:)` | an emoticon is one token |
| `3.5` | `3.5` | a decimal point is internal, not a separator |

## Files

- `gold/dev.jsonl`, `gold/test.jsonl` — `{"text", "spans"}` with UTF-8 byte spans.
- `sources.json` — UD_English-EWT, CC BY-SA 4.0, sentence counts and gold SHA-256.

## Gate

```powershell
python tools/check_boundary_gold.py --tag en --gold data/testdata/lang_en/gold
```

Checks the gold hashes against `sources.json`, token tiling, determinism, and a
boundary-F1 floor (default 0.975). Measured on the frozen test split:

| build | F1 |
|---|---|
| before the rule policy (`term_punctuation = .attach`) | 0.8997 |
| current (`en` profile sets `.split`) | **0.9782** |

To confirm the gate can fail, set the `en` profile's `term_punctuation` back to
`.attach`, rebuild, and re-run: it drops to 0.8997 and G2 fails.
