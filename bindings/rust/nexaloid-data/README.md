# nexaloid-data

Runtime data for the [Nexaloid](https://crates.io/crates/nexaloid) tokenizer: dictionary, HMM
model and entity model.

## Why this is a separate crate

`nexaloid-sys` used to embed the binary dictionary. That file is 78 MB and compresses to 9.9 MB,
which put the crate at 10.02 MB - against crates.io's 10 MB limit, with no room left for the
dictionary to grow.

The text dictionary compresses to 3.8 MB, so this crate ships that instead. The trade is startup
cost: the trie is built on first use, roughly a second per process.

If you need the fast path, build the binary dictionary once and point the tokenizer at it:

```console
python tools/nxdict_builder.py data/dict/nexaloid.tsv data/dict/nexaloid.nxdict
set NEXALOID_DICT=C:\path\to\nexaloid.nxdict     # PowerShell: $env:NEXALOID_DICT = "..."
```

`nexaloid_data::dict_path()` honours that variable, then prefers a binary dictionary if one is
present in `data/dict/`, and otherwise returns the shipped text dictionary.

## Usage

`nexaloid` and `nexaloid-sys` depend on this crate, so `cargo add nexaloid` is enough. Reaching in
directly is only useful for packaging checks:

```rust
println!("{}", nexaloid_data::dict_path().display());
assert!(nexaloid_data::is_populated());
```