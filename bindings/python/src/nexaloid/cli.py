"""Command line front end: try the tokenizer without writing a script.

    nexaloid 南京市长江大桥
    echo 中文混排English | nexaloid --mode search
    nexaloid --doctor

The CLI is a thin wrapper over :class:`nexaloid.Tokenizer`: it adds argument parsing, stdin and
output formatting, and nothing else. Anything the flags cannot express is a few lines of Python.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
from pathlib import Path

from . import __version__
from .tokenizer import (
    SUPPORTED_CORE,
    Mode,
    Tokenizer,
    available_languages,
    core_satisfies,
    runtime_version,
)

MODES = {
    "accurate": Mode.ACCURATE,
    "full": Mode.FULL,
    "search": Mode.SEARCH,
    "recall": Mode.RECALL_SEARCH,
}


def _utf8_streams() -> None:
    """A Windows console defaults to a legacy code page; Chinese in and out must not crash."""
    for stream, encoding in ((sys.stdout, "utf-8"), (sys.stderr, "utf-8"), (sys.stdin, "utf-8-sig")):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding=encoding, errors="replace")
            except (ValueError, OSError):
                pass


def _read_input(paths: list[str]) -> str:
    if paths:
        return " ".join(paths)
    if sys.stdin.isatty():
        raise SystemExit("no input: pass text as an argument or pipe it on stdin")
    # A shell that pipes UTF-16 or writes a BOM still lands here; drop it rather than
    # emitting a U+FEFF token.
    return sys.stdin.read().lstrip("\ufeff")


def _token_record(token) -> dict:
    return {
        "text": token.text,
        "start_byte": token.start_byte,
        "end_byte": token.end_byte,
        "start_char": token.start_char,
        "end_char": token.end_char,
        "pos": token.pos,
        "source": token.source,
        "score": token.score,
        "flags": token.flags,
    }


def _format(tokens, output: str, separator: str) -> str:
    if output == "lines":
        return "\n".join(token.text for token in tokens)
    if output == "json":
        return json.dumps([_token_record(token) for token in tokens], ensure_ascii=False)
    return separator.join(token.text for token in tokens)


def _doctor() -> int:
    """Report what this installation can actually do, and why when it cannot."""
    from . import entity_artifact_path, hmm_artifact_path
    from .tokenizer import _resolve_dict_path

    lines = [
        f"nexaloid package   {__version__}",
        f"native runtime     {runtime_version()}",
        f"supported core     {SUPPORTED_CORE}"
        f" ({'satisfied' if core_satisfies(SUPPORTED_CORE) else 'NOT satisfied'})",
        f"python             {platform.python_version()} ({platform.platform()})",
    ]
    status = 0

    def report(label: str, path, hint: str) -> None:
        nonlocal status
        try:
            resolved = Path(path)
            size = resolved.stat().st_size
        except (OSError, TypeError):
            lines.append(f"{label:<18} missing")
            lines.append(f"  {hint}")
            return
        lines.append(f"{label:<18} {resolved} ({size / 1e6:.1f} MB)")

    try:
        report("dictionary", _resolve_dict_path(None),
               "install nexaloid-data, or point NEXALOID_DATA_DIR at a directory holding dict/.")
    except FileNotFoundError as error:
        status = 1
        lines.append(f"{'dictionary':<18} missing")
        lines.append(f"  {error}")

    for label, getter, hint in (
        ("hmm artifact", hmm_artifact_path, "needed only for HMM=True / unknown words"),
        ("entity artifact", entity_artifact_path, "needed only for entity plugins"),
    ):
        try:
            report(label, getter(), hint)
        except FileNotFoundError:
            lines.append(f"{label:<18} missing")
            lines.append(f"  {hint}")

    tags = available_languages()
    lines.append(f"profiles           {len(tags)}: {' '.join(tags)}")
    lines.append("language packs     per language, from their repository releases:")
    for tag, score in (("ja", "0.9471 with the pack, 0.5025 without"), ("th", "0.8480 with the pack")):
        if tag in tags:
            lines.append(f"  {tag}: {score} -- load it with Tokenizer.load_language_pack(<dir>)")
    if os.environ.get("NEXALOID_DATA_DIR"):
        lines.append(f"NEXALOID_DATA_DIR  {os.environ['NEXALOID_DATA_DIR']}")
    print("\n".join(lines))
    return status


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nexaloid",
        description="Tokenize text with the Nexaloid runtime.",
        epilog="Run 'nexaloid --doctor' when something is missing.",
    )
    parser.add_argument("text", nargs="*", help="text to tokenize; reads stdin when omitted")
    parser.add_argument("-l", "--language", default="zh-Hans", help="language profile tag")
    parser.add_argument(
        "-m", "--mode", choices=sorted(MODES), default="accurate",
        help="accurate (default), full, search or recall",
    )
    parser.add_argument("-d", "--dict", dest="dict_path", help="dictionary file (.nxdict or .tsv)")
    parser.add_argument(
        "--pack", action="append", default=[], metavar="DIR",
        help="language pack directory to load before tokenizing (repeatable)",
    )
    parser.add_argument(
        "--pack-kind", choices=("base", "domain", "user"), default="base",
        help="token source the packs report (default: base)",
    )
    parser.add_argument(
        "--preserve-whitespace", action="store_true", help="keep whitespace as tokens",
    )
    parser.add_argument(
        "--no-plugins", action="store_true", help="do not load the bundled plugins",
    )
    parser.add_argument(
        "-o", "--output", choices=("joined", "lines", "json"), default="joined",
        help="joined (default), one token per line, or JSON records",
    )
    parser.add_argument("--sep", default=" ", help="separator for --output joined (default: space)")
    parser.add_argument("--doctor", action="store_true", help="report the installed data and exit")
    parser.add_argument("--version", action="version", version=f"nexaloid {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    _utf8_streams()
    args = build_parser().parse_args(argv)
    if args.doctor:
        return _doctor()

    text = _read_input(args.text)
    tokenizer = None
    try:
        tokenizer = Tokenizer(
            dict_path=args.dict_path,
            language=args.language,
            preserve_whitespace=args.preserve_whitespace,
            enable_plugins=not args.no_plugins,
        )
        for pack in args.pack:
            tokenizer.load_language_pack(pack, kind=args.pack_kind)
        tokens = tokenizer.tokenize(text, MODES[args.mode])
        print(_format(tokens, args.output, args.sep))
    except Exception as error:  # noqa: BLE001 - a CLI reports the message, not a traceback
        print(f"nexaloid: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    finally:
        if tokenizer is not None:
            tokenizer.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
