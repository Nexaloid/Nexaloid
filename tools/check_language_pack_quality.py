#!/usr/bin/env python3
"""Language pack quality gate: does a pack actually turn clusters into words?

A pack that loads is not a pack that works. This harness measures the one thing a
language pack exists for -- word boundaries -- against a frozen gold file, and refuses
to call a language supported when the numbers do not clear the floor.

It is data-driven: the same script runs on the synthetic fixture in
`data/testdata/lang_th/` (a mechanical check that the harness itself is alive) and on
a real language pack with `--release`, where the provenance gate G7 also runs.

    python tools/check_language_pack_quality.py --fixture
    python tools/check_language_pack_quality.py --tag th \
        --pack ../NexaloidData/data/languages/th/pack \
        --gold ../NexaloidData/data/languages/th/gold/test.jsonl \
        --sources ../NexaloidData/data/languages/th/sources.json --release

Gold format, one JSON object per line:

    {"text": "วันนี้อากาศดี", "words": ["วันนี้", "อากาศ", "ดี"]}
    {"text": "...", "spans": [[0, 18], [18, 30]]}

`spans` are UTF-8 *byte* offsets and are required for spaced scripts (a token may
contain a space). `words` is accepted only when the words concatenate to `text`
exactly, which is the normal case for the four tier-3 languages.

Gates (see NexaloidDocs/language_pack_program.md):

    G1 installs and changes output        G5 deterministic under repetition/threads
    G2 boundary F1 on frozen gold         G6 not measured here (benchmark.py)
    G3 tiles input, no cluster split      G7 license/provenance
    G4 other languages unchanged          G8 over-merge guard

Exit code is 1 when any gate fails, and every failure names the rule and the number.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import threading
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bindings" / "python" / "src"))

from nexaloid import Tokenizer  # noqa: E402

DICT_SOURCES = {"base_dict", "domain_dict", "user_dict"}
ALLOWED_LICENSES = {
    "cc0-1.0",
    "cc-by-2.0-fr",
    "cc-by-4.0",
    "cc-by-sa-3.0",
    "cc-by-sa-4.0",
    "apache-2.0",
    "mit",
    "bsd-2-clause",
    "bsd-3-clause",
    "unlicense",
    "public-domain",
}
COMBINING = {"Mn", "Mc", "Me"}

# A pack for one language must not disturb another. These samples cover the scripts a
# mis-scoped pack would most plausibly claim: Han, Kana, and a spaced Latin word.
REGRESSION_SAMPLES = ("南京市长江大桥，我爱北京天安门。", "東京都に行く", "New York")


class GateFailure(Exception):
    """A gate failed, with the number that failed it."""


def _fail(gate: str, message: str) -> None:
    raise GateFailure(f"{gate}: {message}")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_combining(char: str) -> bool:
    return unicodedata.category(char) in COMBINING


def _decode_at(raw: bytes, offset: int) -> str:
    try:
        return raw[offset:].decode("utf-8")
    except UnicodeDecodeError:
        return ""


def _validate_spans(raw: bytes, spans: list[tuple[int, int]], where: str) -> None:
    previous_end = -1
    for start, end in spans:
        if not (0 <= start < end <= len(raw)):
            _fail("G3", f"{where}: span ({start}, {end}) is outside the text")
        if start < previous_end:
            _fail("G3", f"{where}: span ({start}, {end}) overlaps the previous span")
        try:
            raw[start:end].decode("utf-8")
        except UnicodeDecodeError as exc:
            _fail("G3", f"{where}: span ({start}, {end}) cuts a UTF-8 sequence ({exc})")
        head = _decode_at(raw, start)[:1]
        if head and _is_combining(head):
            _fail("G3", f"{where}: span ({start}, {end}) starts inside a grapheme cluster")
        tail = _decode_at(raw, end)[:1]
        if tail and _is_combining(tail):
            _fail("G3", f"{where}: span ({start}, {end}) ends inside a grapheme cluster")
        previous_end = end


def load_gold(path: Path) -> list[dict]:
    rows: list[dict] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            _fail("G3", f"gold line {lineno}: not JSON ({exc})")
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            _fail("G3", f"gold line {lineno}: expected an object with a string 'text'")
        text = item["text"]
        raw = text.encode("utf-8")
        if item.get("spans") is not None:
            try:
                spans = [(int(start), int(end)) for start, end in item["spans"]]
            except (TypeError, ValueError):
                _fail("G3", f"gold line {lineno}: 'spans' must be [start, end] pairs")
        else:
            words = item.get("words")
            if not isinstance(words, list) or not all(isinstance(word, str) for word in words):
                _fail("G3", f"gold line {lineno}: expected 'spans' or a 'words' list")
            if "".join(words) != text:
                _fail(
                    "G3",
                    f"gold line {lineno}: words do not concatenate to the text "
                    "(use byte 'spans' for a spaced script)",
                )
            spans = []
            cursor = 0
            for word in words:
                length = len(word.encode("utf-8"))
                spans.append((cursor, cursor + length))
                cursor += length
        _validate_spans(raw, spans, f"gold line {lineno}")
        rows.append({"text": text, "spans": spans})
    if not rows:
        _fail("G3", f"{path} contains no gold sentences")
    return rows


def boundary_scores(predicted: int, gold: int, matched: int) -> dict:
    precision = matched / predicted if predicted else 0.0
    recall = matched / gold if gold else 0.0
    denominator = precision + recall
    f1 = 2 * precision * recall / denominator if denominator else 0.0
    return {
        "matched": matched,
        "predicted": predicted,
        "gold": gold,
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def merge_split_counts(
    predicted: list[tuple[int, int]], gold: list[tuple[int, int]]
) -> tuple[int, int]:
    merges = 0
    for start, end in predicted:
        overlap = sum(1 for g_start, g_end in gold if g_start < end and start < g_end)
        merges += max(0, overlap - 1)
    splits = 0
    for g_start, g_end in gold:
        overlap = sum(1 for start, end in predicted if g_start < end and start < g_end)
        splits += max(0, overlap - 1)
    return merges, splits


def tokenize_spans(tokenizer: Tokenizer, text: str) -> tuple[list, list[tuple[int, int]]]:
    tokens = tokenizer.tokenize(text)
    rebuilt = "".join(token.text for token in tokens)
    if rebuilt != text:
        _fail(
            "G3",
            f"tokens do not tile the input: rebuilt {rebuilt!r} != {text!r} "
            f"(len {len(rebuilt)} vs {len(text)})",
        )
    spans = [
        (token.start_byte, token.end_byte)
        for token in tokens
        if token.text.strip()
    ]
    return tokens, spans


def signature(tokens: list) -> tuple:
    return tuple(
        (token.text, token.start_byte, token.end_byte, token.source) for token in tokens
    )


def measure(tokenizer: Tokenizer, gold: list[dict], label: str) -> dict:
    tokens_by_text: list[list] = []
    spans_by_text: list[list[tuple[int, int]]] = []
    predicted_lengths: list[int] = []
    gold_lengths: list[int] = []
    matched = 0
    predicted_total = 0
    gold_total = 0
    merges = 0
    splits = 0

    for row in gold:
        tokens, spans = tokenize_spans(tokenizer, row["text"])
        tokens_by_text.append(tokens)
        spans_by_text.append(spans)
        matched += len(set(spans) & set(row["spans"]))
        predicted_total += len(spans)
        gold_total += len(row["spans"])
        predicted_lengths.extend(end - start for start, end in spans)
        gold_lengths.extend(end - start for start, end in row["spans"])
        merge_count, split_count = merge_split_counts(spans, row["spans"])
        merges += merge_count
        splits += split_count

    # F1 is aggregated over per-sentence counts, not over a union of spans: two
    # sentences can legitimately share a byte span (every sentence starts at offset 0),
    # and a union silently deletes one of them.
    scores = boundary_scores(predicted_total, gold_total, matched)
    scores["label"] = label
    scores["tokens_by_text"] = tokens_by_text
    scores["spans_by_text"] = spans_by_text
    scores["predicted_lengths"] = predicted_lengths
    scores["gold_lengths"] = gold_lengths
    scores["merges"] = merges
    scores["splits"] = splits

    # Per-sentence F1 for the delta that a single easy sentence can hide.
    per_sentence = []
    for row, spans in zip(gold, spans_by_text):
        sentence = boundary_scores(
            len(spans), len(row["spans"]), len(set(spans) & set(row["spans"]))
        )
        per_sentence.append(sentence["f1"])
    scores["per_sentence_f1"] = per_sentence
    return scores


def p99(values: list[int]) -> int:
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(len(ordered) * 0.99) - 1))
    return ordered[index]


def _dict_hits(tokens: list) -> int:
    return sum(1 for token in tokens if token.source in DICT_SOURCES)


def check_sources(path: Path, gold_path: Path, release: bool) -> dict:
    if not path.exists():
        if release:
            _fail("G7", f"{path} is missing; a release needs a license/provenance manifest")
        return {"pass": True, "detail": "no sources.json (not a release run)"}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        _fail("G7", f"{path} is not JSON ({exc})")
    sources = document.get("sources")
    if not isinstance(sources, list) or not sources:
        _fail("G7", f"{path} declares no sources")
    for source in sources:
        if not isinstance(source, dict):
            _fail("G7", "a source entry is not an object")
        identifier = source.get("id", "<unnamed>")
        verdict = source.get("verdict", "ship")
        if verdict in ("eval", "excluded"):
            # A declared non-shipping source can carry any license; what matters is
            # that it is labelled, so it cannot silently feed the lexicon.
            continue
        if verdict != "ship":
            _fail("G7", f"source {identifier!r} has unknown verdict {verdict!r}")
        if source.get("status", "downloaded") != "downloaded":
            # Declared but not fetched: it cannot have fed this pack, so it cannot be
            # the reason the pack's provenance is invalid.
            continue
        license_text = str(source.get("license", "")).strip().lower()
        if license_text not in ALLOWED_LICENSES:
            _fail(
                "G7",
                f"source {identifier!r} license {license_text!r} is not allowlisted "
                f"(allowed: {', '.join(sorted(ALLOWED_LICENSES))})",
            )
        if not source.get("synthetic"):
            digest = str(source.get("sha256", ""))
            if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                _fail("G7", f"source {identifier!r} has no 64-hex sha256")
    expected_key = "gold_dev_sha256" if gold_path.stem.startswith("dev") else "gold_sha256"
    expected = document.get(expected_key)
    if expected is not None:
        actual = _sha256(gold_path)
        if actual != expected:
            _fail("G7", f"gold sha256 {actual} does not match {expected_key} {expected}")
    elif release:
        _fail("G7", f"{path} does not pin {expected_key}")
    return {"pass": True, "detail": f"{len(sources)} source(s) allowlisted"}


def evaluate(args: argparse.Namespace) -> dict:
    pack = Path(args.pack)
    gold_path = Path(args.gold)
    if not pack.is_dir():
        _fail("G1", f"pack directory {pack} does not exist")
    if not gold_path.is_file():
        _fail("G3", f"gold file {gold_path} does not exist")

    manifest_path = pack / "pack.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except OSError as exc:
        _fail("G1", f"cannot read {manifest_path}: {exc}")
    except json.JSONDecodeError as exc:
        _fail("G1", f"{manifest_path} is not valid JSON ({exc})")
    if not isinstance(manifest, dict):
        _fail("G1", f"{manifest_path} is not a JSON object")
    pack_tag = manifest.get("tag")
    if pack_tag != args.tag:
        _fail("G1", f"pack tag {pack_tag!r} does not match --tag {args.tag!r}")

    gold = load_gold(gold_path)

    profile_path = pack / "profile.json"
    try:
        tokenizer = Tokenizer(language=args.tag, preserve_whitespace=True)
    except Exception as exc:  # noqa: BLE001 - a pack-only language needs its own policy
        if not profile_path.is_file():
            _fail("G1", f"no engine for tag {args.tag!r} and the pack ships no profile.json: {exc}")
        try:
            tokenizer = Tokenizer(
                profile_json=profile_path.read_text(encoding="utf-8"),
                preserve_whitespace=True,
            )
        except Exception as profile_exc:  # noqa: BLE001
            _fail("G1", f"the pack's profile.json cannot build an engine: {profile_exc}")
    try:
        baseline = measure(tokenizer, gold, "baseline")
        before_count = tokenizer.lexicon_count

        # G4 needs "other languages": a sample written entirely in the pack's own
        # language is not one (measuring it is G2's job). This matters for profiles
        # that claim a shared script -- Japanese claims Han, so a Chinese sentence is
        # legitimately inside its scope and cross-language isolation for it is the
        # documented limitation of script-scoped routing.
        other_samples = []
        skipped_own = 0
        for sample in REGRESSION_SAMPLES:
            languages = {
                tokenizer.language_of(token)
                for token in tokenizer.tokenize(sample)
                if token.text.strip()
            }
            languages.discard(None)  # punctuation and symbols belong to no language
            languages.discard("und")  # a Han token can be undecidable between zh and ja
            if languages and languages <= {args.tag}:
                skipped_own += 1
                continue
            other_samples.append(sample)

        regression_before = [
            signature(tokenizer.tokenize(sample)) for sample in other_samples
        ]

        try:
            tokenizer.load_language_pack(pack)
        except Exception as exc:  # noqa: BLE001 - every failure is a G1 failure
            _fail("G1", f"pack did not load: {exc}")
        if tokenizer.lexicon_count != before_count + 1:
            _fail(
                "G1",
                f"lexicon_count is {tokenizer.lexicon_count}, expected {before_count + 1}",
            )

        packed = measure(tokenizer, gold, "packed")

        # G1: something must actually change, and the pack's own lexicon must be the
        # source -- a pack whose words never win is installed but not in use.
        changed = sum(
            1
            for old, new in zip(baseline["spans_by_text"], packed["spans_by_text"])
            if old != new
        )
        hits = sum(_dict_hits(tokens) for tokens in packed["tokens_by_text"])
        base_hits = sum(
            1
            for tokens in packed["tokens_by_text"]
            for token in tokens
            if token.source == "base_dict"
        )
        if changed == 0:
            _fail("G1", "loading the pack changed no token boundaries")
        if hits == 0:
            _fail("G1", "no token came from a lexicon after loading the pack")
        if base_hits == 0:
            # A language pack loads as `kind=base`. If its words arrive as `user_dict`,
            # the binary dictionary path sent an added lexicon to the user trie and the
            # pack's declared kind is a lie.
            _fail("G1", "the pack's words did not report source=base_dict")

        # G4: other languages must be byte-identical before and after the pack.
        regression_after = [
            signature(tokenizer.tokenize(sample)) for sample in other_samples
        ]
        if regression_before != regression_after:
            _fail("G4", "the pack changed tokenization of a language it does not own")
        if skipped_own:
            print(
                f"note G4: {skipped_own} sample(s) are in this pack's own script scope and are"
                " measured by G2 instead",
                file=sys.stderr,
            )

        # G5: deterministic across a repeat call and two threads.
        repeat = [signature(tokenizer.tokenize(row["text"])) for row in gold]
        threaded: list[tuple | None] = [None] * len(gold)
        barrier = threading.Barrier(3)

        def worker(offset: int) -> None:
            barrier.wait()
            for index in range(offset, len(gold), 2):
                threaded[index] = signature(tokenizer.tokenize(gold[index]["text"]))

        threads = [threading.Thread(target=worker, args=(offset,)) for offset in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join()
        if repeat != [signature(tokens) for tokens in packed["tokens_by_text"]]:
            _fail("G5", "a repeated call returned different tokens")
        if any(item is None for item in threaded) or list(threaded) != repeat:
            _fail("G5", "two threads produced different tokens")
    finally:
        tokenizer.close()

    # G2: the floor, the delta, and the per-sentence distribution.
    floor = args.threshold
    if packed["f1"] < floor:
        _fail("G2", f"boundary F1 {packed['f1']:.3f} is below the floor {floor:.3f}")
    if baseline["f1"] > 0:
        reduction = (packed["f1"] - baseline["f1"]) / (1.0 - baseline["f1"])
    else:
        reduction = 1.0
    if reduction < args.min_error_reduction:
        _fail(
            "G2",
            f"boundary-error reduction {reduction:.3f} is below {args.min_error_reduction:.3f}",
        )

    # G8: a pack that merges everything scores well on recall and destroys search terms.
    # The trigger is the merge ratio, not the precision/recall gap: an out-of-vocabulary
    # word is expected to split into clusters, which lowers precision without being the
    # failure this gate exists for.
    merge_ratio = packed["merges"] / max(1, packed["gold"])
    if merge_ratio > args.max_merge_ratio:
        _fail(
            "G8",
            f"merge ratio {merge_ratio:.3f} is above {args.max_merge_ratio:.3f} "
            f"({packed['merges']} merges over {packed['gold']} gold spans)",
        )
    gold_p99 = p99(packed["gold_lengths"])
    longest = max(packed["predicted_lengths"], default=0)
    if longest > 3 * gold_p99:
        _fail(
            "G8",
            f"longest token is {longest} bytes, more than 3x the gold p99 ({gold_p99})",
        )

    provenance = check_sources(Path(args.sources), gold_path, args.release)

    gates = {
        "G1_installed": {
            "pass": True,
            "detail": (
                f"lexicon_count +1; {changed}/{len(gold)} sentences changed; "
                f"{hits} dictionary tokens ({base_hits} base)"
            ),
        },
        "G2_boundary_f1": {
            "pass": True,
            "detail": (
                f"F1 {packed['f1']:.3f} >= {floor:.3f}; error reduction {reduction:.3f}; "
                f"baseline {baseline['f1']:.3f}"
            ),
        },
        "G3_tiling": {"pass": True, "detail": "every gold span and token tiles the input"},
        "G4_other_languages": {"pass": True, "detail": "zh/ja/en samples unchanged"},
        "G5_determinism": {"pass": True, "detail": "repeat + two threads identical"},
        "G7_provenance": provenance,
        "G8_over_merge": {
            "pass": True,
            "detail": (
                f"merge ratio {merge_ratio:.3f} <= {args.max_merge_ratio:.3f}; "
                f"longest {longest} <= 3x p99 {gold_p99}"
            ),
        },
    }

    report = {
        "schema": "nexaloid.language_pack_quality.v1",
        "tag": args.tag,
        "pack": str(pack.resolve()),
        "gold": str(gold_path.resolve()),
        "fixture": bool(args.fixture),
        "sentences": len(gold),
        "baseline": {
            key: baseline[key]
            for key in ("precision", "recall", "f1", "merges", "splits", "gold")
        },
        "packed": {
            key: packed[key]
            for key in ("precision", "recall", "f1", "merges", "splits", "gold")
        },
        "delta": packed["f1"] - baseline["f1"],
        "gates": gates,
        "passed": all(gate["pass"] for gate in gates.values()),
    }
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    default_root = ROOT / "data" / "testdata" / "lang_th"
    parser.add_argument("--tag", default="th", help="BCP 47 tag the pack declares")
    parser.add_argument("--pack", default=str(default_root / "pack"))
    parser.add_argument("--gold", default=str(default_root / "test.jsonl"))
    parser.add_argument("--sources", default=str(default_root / "sources.json"))
    parser.add_argument("--threshold", type=float, default=0.93, help="absolute boundary-F1 floor")
    parser.add_argument(
        "--min-error-reduction",
        type=float,
        default=0.60,
        help="fraction of the baseline's boundary errors that must disappear",
    )
    parser.add_argument(
        "--max-merge-ratio",
        type=float,
        default=0.02,
        help="fraction of gold spans a single token may swallow before G8 fails",
    )
    parser.add_argument("--report", type=Path, help="write the deterministic JSON report here")
    parser.add_argument("--release", action="store_true", help="enforce provenance (G7)")
    parser.add_argument(
        "--fixture",
        action="store_true",
        help="run the synthetic mechanical fixture (lower floors; never for a release)",
    )
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    if args.fixture:
        # The synthetic fixture cannot support a release claim: ten sentences and a
        # lexicon derived from ten other sentences. It only proves the harness runs.
        args.threshold = 0.70
        args.min_error_reduction = 0.0

    try:
        report = evaluate(args)
    except GateFailure as exc:
        print(f"FAIL {exc}")
        return 1

    for name, gate in report["gates"].items():
        if not args.quiet:
            print(f"{'PASS' if gate['pass'] else 'FAIL'} {name}: {gate['detail']}")
    print(
        f"language_pack_quality tag={report['tag']} sentences={report['sentences']} "
        f"baseline_f1={report['baseline']['f1']:.3f} pack_f1={report['packed']['f1']:.3f} "
        f"delta={report['delta']:+.3f}"
    )
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        print(f"report {args.report}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())