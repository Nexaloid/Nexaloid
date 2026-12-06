# Getting Started

## Install

Pick the binding you already use. Every published artefact for a release carries the same version, so
mixing versions across registries is the one thing to avoid.

| registry | package | command |
|---|---|---|
| PyPI | `nexaloid` | `pip install nexaloid` |
| npm | `@nexaloid/nexaloid` | `npm install @nexaloid/nexaloid` |
| crates.io | `nexaloid` | `cargo add nexaloid` |
| Go modules | `github.com/Nexaloid/Nexaloid/bindings/go` | `go get github.com/Nexaloid/Nexaloid/bindings/go@v1.0.0` |
| native | C, C++, Zig | download `nexaloid-core-<version>-<platform>.zip` from [Releases](https://github.com/Nexaloid/Nexaloid/releases) |

The Python wheel is small because the dictionary and models ship separately as `nexaloid-data`
(installed automatically). If you use `--no-deps`, install `nexaloid-data` alongside, or point
`NEXALOID_DATA_DIR` at a directory holding `dict/`, `hmm/` and `entity/`.

## First tokens

```python
from nexaloid import Tokenizer

tokenizer = Tokenizer()
try:
    for token in tokenizer.tokenize("南京市长江大桥"):
        print(token.text, token.start_byte, token.end_byte, token.source)
finally:
    tokenizer.close()
```

```javascript
const { Tokenizer } = require("@nexaloid/nexaloid");

const tokenizer = new Tokenizer();
const tokens = tokenizer.tokenize("南京市长江大桥");
console.log(tokens.map((token) => [token.text, token.startByte, token.endByte]));
```

```rust
use nexaloid::{Mode, Tokenizer};

fn main() -> Result<(), nexaloid::Error> {
    let tokenizer = Tokenizer::new_default()?;
    for token in tokenizer.tokenize("南京市长江大桥", Mode::Accurate)? {
        println!("{} {}", token.text, token.start_byte);
    }
    Ok(())
}
```

```go
package main

import (
	"fmt"

	"github.com/Nexaloid/Nexaloid/bindings/go/nexaloid"
)

func main() {
	tokenizer, err := nexaloid.NewDefault()
	if err != nil {
		panic(err)
	}
	defer tokenizer.Close()
	tokens, _ := tokenizer.Tokenize("南京市长江大桥", nexaloid.Accurate)
	for _, token := range tokens {
		fmt.Println(token.Text, token.StartByte, token.EndByte)
	}
}
```

## What a token tells you

| field | meaning |
|---|---|
| `text` | the substring |
| `start_byte` / `end_byte` | offsets into the **UTF-8 bytes**; always exact |
| `start_char` / `end_char` | offsets in **grapheme clusters**, not codepoints |
| `script` / `script_name` | the writing system, e.g. `Han`, `Thai`, `Common` |
| `source` | `base_dict`, `user_dict`, `domain_dict`, `rule`, `plugin`, `unknown`, `boundary` |
| `score` | the numeric weight the decoder used |

The character offsets are the surprise: `दुनि` is **two** clusters (`दु` and `नि`) although it is four
codepoints. Slice a string with them; never compare them to `len(text)` outside CJK and Latin.

## Choosing a language

```python
from nexaloid import Tokenizer, available_languages

assert len(available_languages()) >= 19
english = Tokenizer(language="en")
assert [token.text for token in english.tokenize("don't stop")] == ["don't", "stop"]
english.close()
```

`language=` sets the **primary** profile. Anything the primary does not claim is routed to the profile
that owns it, so a Chinese engine already handles Latin and kana correctly. See [Languages](Languages).

## Next

- [Tokenization Modes](Tokenization-Modes) — pick the mode that matches your task
- [Dictionaries](Dictionaries) — ship or map the dictionary correctly
- [Troubleshooting](Troubleshooting) — when the constructor refuses to build an engine