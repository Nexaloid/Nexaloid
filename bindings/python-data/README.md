# nexaloid-data

Runtime data for the [Nexaloid](https://pypi.org/project/nexaloid/) tokenizer: the dictionary,
the HMM model and the entity model.

It is a separate distribution because the data is identical for every platform and Python
version while the dictionary alone is 78 MB. Shipping it inside each platform wheel cost about
0.49 GB per release; as one `py3-none-any` wheel it costs about 16 MB.

## Usage

`nexaloid` depends on this package, so installing the tokenizer pulls it in and everything works
without extra steps:

```console
pip install nexaloid
```

If you install `nexaloid` with `--no-deps`, or vendor the two wheels manually, import the data
package explicitly so the tokenizer can find it:

```python
from nexaloid_data import dict_path, hmm_dir, entity_dir
print(dict_path())
```

## Contents

| Path | What it is |
|---|---|
| `data/dict/nexaloid.nxdict` | binary dictionary, memory-mapped by the core |
| `data/hmm/` | HMM artifact and its manifest |
| `data/entity/` | entity model artifact, manifest and licence files |

The `.tsv` dictionary is kept in the repository as the source the binary form is built from, and
is not shipped here.