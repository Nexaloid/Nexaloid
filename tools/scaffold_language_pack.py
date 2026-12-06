#!/usr/bin/env python3
"""Turn a word list into an installable language pack, in one command.

`build_language_pack.py` assembles a pack from files that already exist. What a new language
actually needs first is the *policy* — which scripts it claims, whether the script is written
with spaces, what an unknown word becomes, how text folds. Getting that wrong is the most
common reason a pack loads and then segments nothing, so this scaffolds the profile from
explicit flags, validates it against the engine, and only then builds.

    python tools/scaffold_language_pack.py \
        --tag th-Thai --scripts thai --segmentation lattice --unknown model \
        --lexicon words.tsv --out langs/th-Thai --sample "ภาษาไทย"

    python tools/scaffold_language_pack.py --list-scripts     # what a profile can claim
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))

UNSPACED_HINT = "lattice"


def known_scripts() -> list[str]:
    """Script names the compiled tables recognise, lower-cased as profiles spell them."""
    tables = (ROOT / "core" / "src" / "unicode" / "tables.zig").read_text(encoding="utf-8")
    match = tables.split("pub const script_names", 1)
    if len(match) < 2:
        return []
    body = match[1].split("};", 1)[0]
    names = []
    for line in body.splitlines():
        text = line.strip().strip(',').strip('"')
        if text and not text.startswith(("//", "=", "[")):
            names.append(text.lower().replace("-", "_"))
    return names


def scaffold_profile(args) -> dict:
    profile = {
        "tag": args.tag,
        "name": args.name or args.tag,
        "scripts": [script.lower().replace("-", "_") for script in args.scripts],
        "segmentation": args.segmentation,
        "fold": {
            "form": args.fold,
            "case_fold": not args.no_casefold,
        },
        "unknown": args.unknown,
        "run_boundary": args.run_boundary,
        "ngrams": {
            "enabled": args.segmentation != UNSPACED_HINT and args.ngrams,
            "min": 2,
            "max": 3,
        },
    }
    return profile


def validate(profile: dict) -> list[str]:
    problems = []
    available = known_scripts()
    if available:
        unknown_scripts = [script for script in profile["scripts"] if script not in available]
        if unknown_scripts:
            problems.append(
                f"scripts {unknown_scripts} are not in the Unicode tables; "
                f"try: python tools/scaffold_language_pack.py --list-scripts"
            )
    if profile["segmentation"] not in ("boundary", "inner", "lattice"):
        problems.append("segmentation must be boundary, inner, or lattice")
    if profile["unknown"] not in ("single", "run", "model"):
        problems.append("unknown must be single, run, or model")
    if profile["run_boundary"] not in ("class", "script"):
        problems.append("run_boundary must be class or script")
    if profile["fold"]["form"] not in ("none", "nfc", "nfkc"):
        problems.append("fold.form must be none, nfc, or nfkc")
    if not profile["scripts"]:
        problems.append("a profile must claim at least one script")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list-scripts", action="store_true", help="print the claimable scripts")
    parser.add_argument("--tag", help="BCP 47 tag, e.g. th-Thai")
    parser.add_argument("--name", help="human-readable language name")
    parser.add_argument("--scripts", nargs="+", help="scripts this language claims")
    parser.add_argument(
        "--segmentation",
        default="boundary",
        choices=["boundary", "inner", "lattice"],
        help="boundary: spaces delimit words; lattice: the lexicon decides inside a run",
    )
    parser.add_argument(
        "--unknown",
        default="run",
        choices=["single", "run", "model"],
        help="what a word no lexicon knows becomes (single = one token per cluster)",
    )
    parser.add_argument("--fold", default="nfkc", choices=["none", "nfc", "nfkc"])
    parser.add_argument("--no-casefold", action="store_true")
    parser.add_argument(
        "--run-boundary",
        default="class",
        choices=["class", "script"],
        help="group an unknown run by coarse class, or by writing system (Japanese kanji+kana)",
    )
    parser.add_argument("--ngrams", action="store_true", help="enable search 2/3-grams")
    parser.add_argument("--lexicon", type=Path, help="UTF-8 TSV word list")
    parser.add_argument("--bigram", type=Path, help="raw little-endian f32 matrix")
    parser.add_argument("--sample", default="", help="text the builder self-tests with")
    parser.add_argument("--out", type=Path, help="pack directory to create")
    args = parser.parse_args()

    if args.list_scripts:
        scripts = known_scripts()
        print("\n".join(scripts))
        print(f"{len(scripts)} scripts", file=sys.stderr)
        return 0

    missing = [name for name in ("tag", "scripts", "out") if getattr(args, name) in (None, [])]
    if missing:
        parser.error(f"missing required argument(s): {', '.join('--' + name for name in missing)}")

    profile = scaffold_profile(args)
    problems = validate(profile)
    if problems:
        for problem in problems:
            print(f"invalid: {problem}")
        return 1

    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    (out / "profile.json").write_text(
        json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"wrote {out / 'profile.json'}")

    command = [
        sys.executable,
        str(ROOT / "tools" / "build_language_pack.py"),
        "--tag",
        args.tag,
        "--out",
        str(out),
        "--profile",
        str(out / "profile.json"),
        "--version",
        "0.0.1",
    ]
    if args.lexicon:
        command += ["--lexicon", str(args.lexicon)]
    if args.bigram:
        command += ["--bigram", str(args.bigram)]
    if args.sample:
        command += ["--sample", args.sample]
    if not args.lexicon and not args.bigram:
        print("no --lexicon or --bigram given: the pack has a policy but no data")
        return 0

    result = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
    print((result.stdout or "").strip())
    if result.returncode != 0:
        print((result.stderr or "").strip())
        return result.returncode
    print(f"pack ready: python -c \"from nexaloid import Tokenizer; "
          f"Tokenizer().load_language_pack(r'{out}')\"")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
