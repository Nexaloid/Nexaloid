# Verified Behaviour

This page lists what the project asserts before it publishes, and how. The point is not the count — it
is that each of these has been **seen to fail** on the defect it exists for.

## The pipeline

```
bytes → codepoints → grapheme clusters (UAX #29) → typed units → lattice → Viterbi path
```

## Invariants, per profile

Asserted for each of the nineteen profiles against its own golden corpus:

| property | what it means |
|---|---|
| tiles | `Accurate` with whitespace preserved joins back to the exact input |
| contiguous | character spans start at zero and leave no gaps |
| byte spans exact | `raw[start_byte:end_byte]` is the token text, in every mode |
| modes nest | non-whitespace `Accurate` spans ⊆ `Search` ⊆ `RecallSearch` |
| `Full` covers | every non-whitespace cluster appears in at least one `Full` span |
| no duplicate spans | no mode reports the same span twice |
| paths agree | single call, object batch and text-blob batch produce identical rows |
| deterministic | tokenizing the same text twice produces the same output |

## Scripts without a profile

Fifteen scripts with no compiled profile (Tibetan, Georgian, Armenian, Ethiopic, Sinhala, Tamil, Telugu,
Bengali, Gujarati, Gurmukhi, Cherokee, Deseret, Ogham, Runic, Mongolian) are asserted to partition the
input, name their script, and report `und`.

## The ABI

- **53 exports**, all declared, with the header, exports and shared struct layouts agreeing.
- **Every array parameter carries a length.** A bigram matrix buffer shorter than `rows*cols` is refused
  by name, not read past its end.
- **Every failure names its reason.** Configuration problems report `invalid config` plus a message;
  the same mistake made through two different entry points gets the same kind of answer.

## Cross-platform

- Zig tests on the host, plus six POSIX suites through WSL (C++, Node, Go, Rust, contracts, golden).
- The C regression runs under **qemu** on arm64, armv7 and riscv64 in CI — which is how the dictionary
  alignment defect was found: it passed on x86 and raised `SIGBUS` on ARMv7.
- Every native SDK archive is inspected to confirm the binaries inside match the platform in its name.

## The gates themselves

Four rules the checks are held to, each learned by breaking it:

1. **A gate must be able to fail.** Before trusting a check, plant the defect it exists for, watch it go
   red, remove it, watch it go green.
2. **A gate must not modify what it observes.** Build into a scratch directory, never into the tree
   being checked.
3. **A gate must say what is wrong.** Name the file, the byte, or the two versions that disagree.
4. **A gate must survive being run twice at once.** No shared mutable path between concurrent runs.

Eleven gates have been verified by planting their defect, and a dedicated check snapshots every build
directory around a run to prove the second rule still holds.

## Golden baseline

19 languages, 57 sentences, 701 tokens. Any change to segmentation shows up as a diff in that baseline,
which is reviewed rather than regenerated casually.