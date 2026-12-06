#!/usr/bin/env python3
"""Build a language pack directory from source files.

A pack is what the runtime loads with `nx_load_language_pack`:

    <out>/pack.json        manifest: tag, files, sizes, sha256
    <out>/lexicon.nxdict   keys folded with the profile's fold
    <out>/connection.f32   optional POS-class connection costs (raw f32 LE)
    <out>/profile.json     optional policy, for a language the core does not ship

Usage:

    python tools/build_language_pack.py --tag en --lexicon words.tsv --out langs/en
    python tools/build_language_pack.py --tag xx-Latn --profile profile.json \\
        --lexicon words.tsv --bigram connection.f32 --bigram-rows 40 --bigram-cols 40 \\
        --out langs/xx-Latn --sample "hello world"

The builder compiles the lexicon with the same fold the runtime will use, records
hashes so the loader can verify the files, and (unless `--no-self-test`) loads the
pack it just wrote and tokenizes `--sample`, so a broken pack fails here instead of
at the customer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from nxdict_builder import DEFAULT_CASEFOLD, DEFAULT_FOLD, build as build_nxdict  # noqa: E402


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fold_of(profile: dict | None) -> tuple[str, bool]:
    """Fold declared by a profile, falling back to the runtime default."""
    if not profile:
        return DEFAULT_FOLD, DEFAULT_CASEFOLD
    fold = profile.get("fold") or {}
    form = fold.get("form", DEFAULT_FOLD)
    case_fold = bool(fold.get("case_fold", DEFAULT_CASEFOLD))
    return form, case_fold


def write_bigram(source: Path, out: Path, rows: int, cols: int) -> None:
    data = source.read_bytes()
    expected = rows * cols * 4
    if len(data) != expected:
        raise SystemExit(
            f"{source}: expected {expected} bytes for {rows}x{cols} f32, got {len(data)}"
        )
    out.write_bytes(data)


def self_test(out: Path, tag: str, profile: dict | None, sample: str) -> None:
    sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))
    from nexaloid import Tokenizer  # noqa: PLC0415

    if profile is None:
        tokenizer = Tokenizer(language=tag)
    else:
        tokenizer = Tokenizer(profile_json=json.dumps(profile))
    try:
        tokenizer.load_language_pack(out)
        if sample:
            tokens = tokenizer.tokenize(sample)
            print("self_test\t" + "\t".join(token.text for token in tokens))
        print(f"self_test\tlexicons={tokenizer.lexicon_count}\tlanguage={tokenizer.language}")
    finally:
        tokenizer.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", required=True, help="BCP 47 tag the pack declares")
    parser.add_argument("--out", required=True, type=Path, help="output pack directory")
    parser.add_argument("--lexicon", type=Path, help="UTF-8 TSV lexicon source")
    parser.add_argument("--bigram", type=Path, help="raw little-endian f32 matrix")
    parser.add_argument("--bigram-rows", type=int, default=0)
    parser.add_argument("--bigram-cols", type=int, default=0)
    parser.add_argument("--profile", type=Path, help="profile.json to ship with the pack")
    parser.add_argument("--version", default="0.0.0")
    parser.add_argument("--fold", choices=["none", "nfc", "nfkc"], help="override the profile fold")
    parser.add_argument("--no-casefold", action="store_true", help="override: do not case-fold")
    parser.add_argument("--sample", default="", help="text to tokenize during the self test")
    parser.add_argument("--no-self-test", action="store_true")
    args = parser.parse_args()

    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    profile = None
    if args.profile:
        profile = json.loads(args.profile.read_text(encoding="utf-8"))
        if profile.get("tag") != args.tag:
            raise SystemExit(
                f"{args.profile}: profile tag {profile.get('tag')!r} does not match --tag {args.tag!r}"
            )
        (out / "profile.json").write_text(
            json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    if not args.lexicon and not args.bigram:
        raise SystemExit("a pack needs at least a lexicon or a connection matrix")

    manifest = {"tag": args.tag, "version": args.version}

    if args.lexicon:
        form, case_fold = fold_of(profile)
        if args.fold:
            form = args.fold
        if args.no_casefold:
            case_fold = False
        lexicon_out = out / "lexicon.nxdict"
        entries, states, codes = build_nxdict(args.lexicon, lexicon_out, form, case_fold)
        print(f"lexicon\tentries={entries}\tstates={states}\tcodes={codes}\tfold={form}\tcasefold={case_fold}")
        manifest["dict"] = "lexicon.nxdict"
        manifest["dict_sha256"] = sha256_of(lexicon_out)

    if args.bigram:
        if args.bigram_rows <= 0 or args.bigram_cols <= 0:
            raise SystemExit("--bigram requires --bigram-rows and --bigram-cols")
        bigram_out = out / "connection.f32"
        write_bigram(args.bigram, bigram_out, args.bigram_rows, args.bigram_cols)
        manifest["bigram"] = "connection.f32"
        manifest["bigram_rows"] = args.bigram_rows
        manifest["bigram_cols"] = args.bigram_cols
        manifest["bigram_sha256"] = sha256_of(bigram_out)

    if profile is not None:
        manifest["profile_sha256"] = sha256_of(out / "profile.json")

    (out / "pack.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"pack\t{json.dumps(manifest, ensure_ascii=False)}")

    if not args.no_self_test:
        self_test(out, args.tag, profile, args.sample)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
