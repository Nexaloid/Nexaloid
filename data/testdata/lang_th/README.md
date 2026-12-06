# Thai language-pack fixture

This directory is a **mechanical fixture for `tools/check_language_pack_quality.py`**,
not corpus data and not evidence that Thai segmentation works. The sentences are
hand-written, the "gold" segmentation is the author's, and the lexicon is derived from
`train.txt` (ten different sentences), so the numbers here prove the harness runs and
can fail -- nothing more.

Real language data lives in `NexaloidData/data/languages/th/` and is gated by the same
harness with `--release` (see `NexaloidDocs/language_pack_program.md`).

Files:

| file | purpose |
|---|---|
| `train.txt` | ten segmented sentences; the only input to `lexicon.tsv` |
| `lexicon.tsv` | `word<TAB>score`; score = `clamp(round(8*log10(freq)+2), -10, 90)` |
| `test.jsonl` | ten *different* sentences with gold word boundaries |
| `sources.json` | provenance manifest for the license gate (G7) |
| `pack/` | `tools/build_language_pack.py` output, loaded by the harness |

The fixture is non-circular by construction: `test.jsonl` contains `อาหาร ไทย อร่อย`,
which never appears in `train.txt`, so a perfect F1 is impossible.

Rebuild the pack after editing `lexicon.tsv`:

```powershell
python tools/build_language_pack.py --tag th `
  --lexicon data/testdata/lang_th/lexicon.tsv `
  --out data/testdata/lang_th/pack --version 0.1.0 `
  --fold nfc --no-casefold --sample "วันนี้อากาศดี"
```

`--fold nfc --no-casefold` is required: the `th` profile folds with NFC and no case
folding, while the builder defaults to NFKC + case folding and the loader rejects a
pack whose lexicon declares a different fold.

Run the gate:

```powershell
python tools/check_language_pack_quality.py --fixture
```

`--fixture` lowers the floor to 0.70 and disables the relative-error rule because a
ten-sentence fixture cannot support a release claim. A release run must pass the
default floors:

```powershell
python tools/check_language_pack_quality.py --tag th `
  --pack ..\NexaloidData\data\languages\th\pack `
  --gold ..\NexaloidData\data\languages\th\gold\test.jsonl `
  --sources ..\NexaloidData\data\languages\th\sources.json --release
```

Known limitation: `Tokenizer(language="th")` has no HMM provider, so this fixture
exercises the lexicon-only path. The model path (`unknown: model`) needs the plugin
change described in the program document before it can be measured.