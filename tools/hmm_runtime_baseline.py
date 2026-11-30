"""Measure the *runtime* HMM baseline: the shipped CandidateProvider plugin driving
the real core, scored on the WordHub heldout.

The quality gate in NexaloidHMM scores a Python lexicon-lattice decoder, which is a
stronger strategy than what ships. Both numbers are legitimate but they answer
different questions, and only the lattice one was ever machine-computed. This tool
computes the other one and writes it next to the model artifact so `export_nxhmm.py`
embeds it into the manifest and `check_nxhmm.py` can fail on a stale copy.

Usage (from the Nexaloid repository):

    python tools/hmm_runtime_baseline.py
    python tools/hmm_runtime_baseline.py --scores -20 -16 -14 -12 -10 -8
"""
from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import hashlib
import json
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if sys.platform == "win32":
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "bin" / "nexaloid.dll"))
elif sys.platform == "darwin":
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "lib" / "libnexaloid.dylib"))
else:
    os.environ.setdefault("NEXALOID_LIB", str(ROOT / "core" / "zig-out" / "lib" / "libnexaloid.so"))

PY_SRC = ROOT / "bindings" / "python" / "src"
for entry in (str(PY_SRC), str(ROOT / "tools")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from nexaloid import Tokenizer  # noqa: E402
from nexaloid import tokenizer as _nexaloid_tokenizer  # noqa: E402
from plugin_integration_checks import build_hmm_plugin, hmm_plugin_name  # noqa: E402


def core_version() -> str:
    lib = _nexaloid_tokenizer._LIB
    lib.nx_runtime_version.restype = ctypes.c_char_p
    return lib.nx_runtime_version().decode("utf-8", "replace")

ARTIFACT = ROOT / "data" / "hmm" / "bmes_hmm_wordhub_lattice.nxhmm"
HMM_ROOT = ROOT.parent / "NexaloidHMM"
CASES_DEFAULT = HMM_ROOT / "data" / "tasks" / "unk_hmm" / "eval_wordhub.tsv"
DEFAULT_CASES = CASES_DEFAULT
DEFAULT_OUT = ROOT.parent / "NexaloidHMM" / "data" / "releases" / "hmm" / "runtime_plugin_baseline.json"
DEFAULT_SCORES = [-20.0, -16.0, -14.0, -12.0, -10.0, -8.0]


def read_cases(path: Path) -> list[tuple[str, list[str]]]:
    cases = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        text, expected = line.split("\t", 1)
        cases.append((text, expected.split()))
    return cases


def f1(tp: int, pred: int, gold: int) -> float:
    precision = tp / pred if pred else 0.0
    recall = tp / gold if gold else 0.0
    return 2 * precision * recall / (precision + recall) if precision + recall else 0.0


def spans(words: list[str]) -> set[tuple[int, int]]:
    out: set[tuple[int, int]] = set()
    position = 0
    for word in words:
        out.add((position, position + len(word)))
        position += len(word)
    return out


def score_run(cases: list[tuple[str, list[str]]], decode) -> dict:
    exact = 0
    token_tp = token_pred = token_gold = 0
    boundary_tp = boundary_pred = boundary_gold = 0
    for text, expected in cases:
        actual = decode(text)
        if actual == expected:
            exact += 1
        actual_spans, expected_spans = spans(actual), spans(expected)
        token_tp += len(actual_spans & expected_spans)
        token_pred += len(actual_spans)
        token_gold += len(expected_spans)
        actual_bounds = {end for _, end in actual_spans if end < len(text)}
        expected_bounds = {end for _, end in expected_spans if end < len(text)}
        boundary_tp += len(actual_bounds & expected_bounds)
        boundary_pred += len(actual_bounds)
        boundary_gold += len(expected_bounds)
    return {
        "exact": exact,
        "total": len(cases),
        "token_f1": round(f1(token_tp, token_pred, token_gold), 6),
        "boundary_f1": round(f1(boundary_tp, boundary_pred, boundary_gold), 6),
    }


def build_dropout_artifact(rate: float, seed: int, workdir: Path) -> tuple[Path, int, int]:
    """Rebuild the artifact with a slice of its lexicon removed.

    On the shipped artifact the embedded lexicon already contains 98.3% of the expected
    words, so the BMES channel has nothing to contribute and a runtime baseline cannot
    tell a working decoder from a dead one. Dropping the gold words makes them unknown
    by construction, which is the only way to measure the provider honestly.
    """
    exporter = HMM_ROOT / "tools" / "export_nxhmm.py"
    if not exporter.exists():
        raise SystemExit(f"NexaloidHMM exporter not found at {exporter}")

    lexicon = {
        word
        for raw in (HMM_ROOT / "data" / "tasks" / "unk_hmm" / "lexicon_wordhub.txt")
        .read_text(encoding="utf-8")
        .splitlines()
        for word in raw.split()
    }
    gold = {
        word
        for raw in CASES_DEFAULT.read_text(encoding="utf-8").splitlines()
        if raw.strip() and not raw.startswith("#")
        for word in raw.split("\t", 1)[1].split()
    }
    droppable = lexicon & gold
    rng = random.Random(seed)
    dropped = {word for word in sorted(droppable) if rng.random() < rate}
    kept = sorted(droppable - dropped | (lexicon - droppable))

    kept_path = workdir / "lexicon_kept.txt"
    kept_path.write_text("\n".join(kept) + "\n", encoding="utf-8", newline="\n")
    artifact = workdir / f"dropout_{rate:g}_{seed}.nxhmm"
    subprocess.run(
        [
            sys.executable,
            str(exporter),
            "--lexicon",
            str(kept_path),
            "--out",
            str(artifact),
            "--manifest",
            str(workdir / "dropout_manifest.json"),
            "--skip-quality",
            "--allow-missing-runtime-baseline",
        ],
        check=True,
        cwd=HMM_ROOT,
        stdout=subprocess.DEVNULL,
    )
    return artifact, len(dropped), len(droppable)


def channel_attribution(plugin_path, cases, artifact, default_score, lexicon_score, kill_score) -> dict:
    """Ablate each candidate channel so a dictionary-shaped eval set cannot report a
    dead BMES decoder as an HMM win."""
    attribution: dict[str, object] = {}
    for label, config in (
        ("lexicon_only", {"hmm_score": kill_score, "lexicon_score": lexicon_score}),
        ("hmm_only", {"hmm_score": default_score, "lexicon_score": kill_score}),
        ("both", {"hmm_score": default_score, "lexicon_score": lexicon_score}),
    ):
        tokenizer = Tokenizer()
        try:
            tokenizer.load_plugin(
                plugin_path, json.dumps({"artifact": str(artifact), "thread_safe": True, **config})
            )
            attribution[label] = score_run(cases, tokenizer.lcut)
        finally:
            tokenizer.close()
        print(f"  channel[{label}]\t{attribution[label]['exact']}/{attribution[label]['total']}\ttoken_f1={attribution[label]['token_f1']:.4f}")
    attribution["hmm_marginal_token_f1"] = round(
        attribution["both"]["token_f1"] - attribution["lexicon_only"]["token_f1"], 6
    )
    return attribution


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--artifact", type=Path, default=ARTIFACT)
    parser.add_argument("--scores", type=float, nargs="+", default=DEFAULT_SCORES)
    parser.add_argument("--default-score", type=float, default=-14.0)
    parser.add_argument("--lexicon-score", type=float, default=-5.0)
    parser.add_argument(
        "--kill-score",
        type=float,
        default=-1000.0,
        help="Score used to disable one candidate channel for ablation.",
    )
    parser.add_argument(
        "--lexicon-dropout",
        type=float,
        default=None,
        help="Also rebuild the artifact with this fraction of gold lexicon words removed "
        "and re-run channel attribution, to measure real unknown-word recovery.",
    )
    parser.add_argument("--dropout-seed", type=int, default=0)
    args = parser.parse_args()

    cases = read_cases(args.cases)
    if not cases:
        raise SystemExit(f"no cases in {args.cases}")
    eval_sha = hashlib.sha256(args.cases.read_bytes()).hexdigest()

    with tempfile.TemporaryDirectory() as tmp:
        plugin_path = Path(tmp) / hmm_plugin_name()
        build_hmm_plugin(plugin_path)

        matrix: list[dict] = []
        default_run: dict | None = None
        for score in args.scores:
            tokenizer = Tokenizer()
            try:
                tokenizer.load_plugin(
                    plugin_path,
                    json.dumps(
                        {
                            "artifact": str(args.artifact),
                            "hmm_score": score,
                            "lexicon_score": args.lexicon_score,
                            "thread_safe": True,
                        }
                    ),
                )
                run = score_run(cases, tokenizer.lcut)
            finally:
                tokenizer.close()
            run["hmm_score"] = score
            matrix.append(run)
            print(f"hmm_score={score:g}\t{run['exact']}/{run['total']}\ttoken_f1={run['token_f1']:.4f}\tboundary_f1={run['boundary_f1']:.4f}")
            if score == args.default_score:
                default_run = run

        # Channel attribution on the shipped artifact.
        attribution = channel_attribution(
            plugin_path, cases, args.artifact, args.default_score, args.lexicon_score, args.kill_score
        )
        print(f"channel[hmm_marginal_token_f1]\t{attribution['hmm_marginal_token_f1']:+.4f}")

        # Repeat on an artifact whose lexicon no longer contains the gold words. That is
        # the only honest runtime measurement of unknown-word recovery: on the shipped
        # artifact the embedded dictionary makes the decoder channel redundant by
        # construction.
        dropout_payload: dict | None = None
        if args.lexicon_dropout:
            artifact, dropped, droppable = build_dropout_artifact(
                args.lexicon_dropout, args.dropout_seed, Path(tmp)
            )
            print(f"dropout\trate={args.lexicon_dropout:g}\tdropped={dropped}/{droppable}")
            dropout_attribution = channel_attribution(
                plugin_path, cases, artifact, args.default_score, args.lexicon_score, args.kill_score
            )
            dropout_payload = {
                "rate": args.lexicon_dropout,
                "seed": args.dropout_seed,
                "dropped_words": dropped,
                "droppable_words": droppable,
                "attribution": dropout_attribution,
            }
            print(
                f"dropout_hmm_marginal_token_f1\t{dropout_attribution['hmm_marginal_token_f1']:+.4f}"
                f"\tboth={dropout_attribution['both']['exact']}/{dropout_attribution['both']['total']}"
                f"\tlexicon_only={dropout_attribution['lexicon_only']['exact']}"
            )

        # Base dictionary without the plugin, as the reference point the plugin has
        # to beat. Kept separate so a dictionary regression cannot masquerade as an
        # HMM regression.
        plain = Tokenizer()
        try:
            no_plugin = score_run(cases, plain.lcut)
        finally:
            plain.close()
    if default_run is None:
        raise SystemExit(f"default score {args.default_score} missing from --scores")

    payload = {
        "schema": "nexaloid.hmm_runtime_baseline.v1",
        "generated": dt.datetime.now(dt.timezone.utc).date().isoformat(),
        "decoder": "nexaloid_plugin_hmm_lattice CandidateProvider (runtime)",
        "core_version": core_version(),
        "artifact": str(args.artifact.relative_to(ROOT)).replace("\\", "/"),
        "artifact_sha256": hashlib.sha256(args.artifact.read_bytes()).hexdigest(),
        "cases": str(args.cases).replace("\\", "/"),
        "eval_sha256": eval_sha,
        "hmm_score": args.default_score,
        "lexicon_score": args.lexicon_score,
        "runtime": default_run,
        "without_plugin": no_plugin,
        "channel_attribution": attribution,
        "lexicon_dropout": dropout_payload,
        "score_matrix": matrix,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"runtime_plugin\t{default_run['exact']}/{default_run['total']}\ttoken_f1={default_run['token_f1']:.4f}")
    print(f"without_plugin\t{no_plugin['exact']}/{no_plugin['total']}\ttoken_f1={no_plugin['token_f1']:.4f}")
    print(f"wrote\t{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
