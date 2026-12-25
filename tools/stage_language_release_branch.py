from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from package_native_sdk import (
    C11_BUILD,
    ROOT,
    copy,
    copy_dict,
    copy_entity,
    copy_hmm,
    copy_language_files,
    write_text,
)


def stage(language: str, version: str, out_dir: Path) -> None:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)

    copy(ROOT / "LICENSE", out_dir / "LICENSE")
    copy_language_files(language, out_dir)
    copy_dict(out_dir)
    copy_hmm(out_dir)
    copy_entity(out_dir)

    if language == "c":
        command = "cc -std=c11 -Iinclude examples/c/regression.c -Llib -lnexaloid -o regression"
    elif language == "cpp":
        command = "c++ -std=c++17 -Iinclude examples/cpp/regression.cpp -Llib -lnexaloid -o regression"
    elif language == "zig":
        command = (
            "zig translate-c -lc -Iinclude include/nexaloid.h > c.zig\n"
            "zig build-exe --dep nexaloid -Mroot=examples/zig/tokenize.zig --dep c "
            "-Mnexaloid=zig/nexaloid.zig -Mc=c.zig -lc -Iinclude -Llib -lnexaloid -femit-bin=tokenize"
        )
    else:
        raise ValueError(language)

    write_text(
        out_dir / "README.md",
        f"""# Nexaloid {language.upper()} Release Branch

This branch tracks the latest released Nexaloid {language.upper()} entry files.

Version: {version.removeprefix("v")}

## Use

Download the matching `nexaloid-{language}-<version>-<platform>.zip` asset from the GitHub Release for native libraries, or copy its `lib/` directory into this checkout.

```sh
{command}
```

The dictionary is bundled at `data/dict/nexaloid.nxdict`. Set the runtime library path to
`lib/` on Linux or macOS. On Windows, place `lib/nexaloid.dll` beside the executable.

{C11_BUILD}

## Token Contract

Search preserves every non-whitespace token on the Accurate path, including single-character and repeated-position tokens, and adds in-boundary Han 2-gram / 3-gram expansions. RecallSearch also adds explicit lattice candidates.

`NxToken.source` identifies the token origin. For rule tokens, a nonzero `flags` value is the custom rule's 1-based JSON array index. Plugin tokens use `flags` for plugin-defined subtypes.

The C11 provider sources are `c11/providers/hmm.c` and `c11/providers/entity.c`.
Load the matching release library with the supplied model configuration.

- `lib/nexaloid_plugin_hmm_lattice.*` uses `{{"artifact":"data/hmm/bmes_hmm_wordhub_lattice.nxhmm","hmm_score":-14.0,"lexicon_score":-5.0,"thread_safe":true}}`.
- `lib/nexaloid_plugin_entity_bmes.*` uses `{{"artifact":"data/entity/entity_bmes_perceptron.nxbmes","score_per_char":3.0,"edge_penalty":10.0,"min_margin":35.0,"thread_safe":true}}`.

Use the filename extension for your platform. Both providers accept a bare artifact path.
The JSON form also allows score calibration and parallel batch tokenization with `thread_safe`.
""",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--language", choices=["c", "cpp", "zig"], required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    stage(args.language, args.version, args.out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
