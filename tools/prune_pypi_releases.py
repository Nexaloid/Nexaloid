"""Delete obsolete releases from PyPI to stay under the project size limit.

PyPI caps total project size (10 GB by default). Every wheel embeds the dictionary, so this
project reaches that cap quickly: 36 published versions came to 10.73 GB, and uploads started
failing with "400 Project size limit". Deleting versions that predate the 1.0 line frees the
bulk of it.

Deleting a release is irreversible, so the default is a dry run that prints exactly what would
go. Pass --yes to execute.

    $env:PYPI_TOKEN = "pypi-..."          # needs "Manage" scope for this project
    python tools/prune_pypi_releases.py            # dry run
    python tools/prune_pypi_releases.py --yes      # actually delete

Only versions matching --keep-regex are protected; everything matched by --prune-regex goes.
PyPI has no bulk delete, so files are removed one by one and the release disappears once empty.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

PROJECT = "nexaloid"
JSON_URL = f"https://pypi.org/pypi/{PROJECT}/json"
DELETE_URL = f"https://upload.pypi.org/legacy/"
USER_AGENT = "nexaloid-prune/1.0"


def releases() -> dict[str, list[dict]]:
    request = urllib.request.Request(JSON_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = json.load(response)
    return payload["releases"]


def total_bytes(data: dict[str, list[dict]]) -> int:
    return sum(entry["size"] for files in data.values() for entry in files)


def main() -> int:
    parser = argparse.ArgumentParser(description="Prune obsolete PyPI releases.")
    parser.add_argument("--prune-regex", default=r"^0\.1\.")
    parser.add_argument("--keep-regex", action="append", default=[], help="never remove these")
    parser.add_argument("--yes", action="store_true", help="actually delete")
    parser.add_argument("--token-env", default="PYPI_TOKEN")
    args = parser.parse_args()

    data = releases()
    prune_pattern = re.compile(args.prune_regex)
    keep_patterns = [re.compile(pattern) for pattern in args.keep_regex]

    targets = [
        version
        for version in sorted(data)
        if data[version]
        and prune_pattern.search(version)
        and not any(pattern.search(version) for pattern in keep_patterns)
    ]
    freed = sum(entry["size"] for version in targets for entry in data[version])

    print(f"project total: {total_bytes(data) / 1e9:.2f} GB across {len(data)} versions")
    print(f"to delete:     {len(targets)} versions, {freed / 1e9:.2f} GB")
    for version in targets:
        size = sum(entry["size"] for entry in data[version]) / 1e6
        print(f"  {version:<12} {len(data[version]):>2} files  {size:7.1f} MB")

    if not targets:
        print("nothing to do")
        return 0
    if not args.yes:
        print("\ndry run; pass --yes to delete (this is irreversible)")
        return 0

    token = os.environ.get(args.token_env)
    if not token:
        print(f"\n{args.token_env} is not set; a token with Manage scope is required", file=sys.stderr)
        return 2

    # PyPI has no release-level DELETE; each file is removed individually.
    removed = 0
    for version in targets:
        for entry in data[version]:
            filename = entry["filename"]
            request = urllib.request.Request(
                f"{DELETE_URL}/{PROJECT}/{version}/{filename}",
                method="DELETE",
                headers={"Authorization": f"token {token}", "User-Agent": USER_AGENT},
            )
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    if response.status in (200, 201, 204):
                        removed += 1
            except urllib.error.HTTPError as error:
                # 404 means an earlier attempt already removed it.
                if error.code != 404:
                    print(f"  {version}/{filename}: HTTP {error.code}", file=sys.stderr)
                    return 1
    print(f"\nremoved {removed} files; project total now {total_bytes(releases()) / 1e9:.2f} GB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())