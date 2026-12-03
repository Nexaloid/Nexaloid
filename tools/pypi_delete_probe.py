"""Delete obsolete PyPI releases with a token, reporting status codes only.

Warehouse's delete surface is not as well documented as upload, so this first probes one file
and reports what the endpoint answers before touching anything else. The token comes from the
environment and is never printed or written.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

PROJECT = "nexaloid"
JSON_URL = f"https://pypi.org/pypi/{PROJECT}/json"
UA = "nexaloid-prune/1.1"

CANDIDATES = [
    "https://upload.pypi.org/legacy/{project}/{version}/{filename}",
    "https://pypi.org/pypi/{project}/{version}/{filename}",
    "https://pypi.org/manage/project/{project}/release/{version}/file/{filename}/",
]


def releases() -> dict:
    request = urllib.request.Request(JSON_URL, headers={"User-Agent": UA})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)["releases"]


def token() -> str:
    value = os.environ.get("PYPI_TOKEN", "").strip()
    if not value:
        raise SystemExit("PYPI_TOKEN is not set")
    return value


def probe(version: str, filename: str) -> None:
    """Try each candidate endpoint on one file and report the status."""
    auth = token()
    for template in CANDIDATES:
        url = template.format(project=PROJECT, version=version, filename=filename)
        request = urllib.request.Request(
            url, method="DELETE", headers={"Authorization": f"token {auth}", "User-Agent": UA}
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                print(f"DELETE {template} -> {response.status}")
        except urllib.error.HTTPError as error:
            print(f"DELETE {template} -> {error.code} {error.reason}")
        except Exception as error:  # noqa: BLE001
            print(f"DELETE {template} -> {type(error).__name__}: {error}")


def main() -> int:
    data = releases()
    targets = sorted(v for v in data if v.startswith("0.1.") and data[v])
    print(f"0.1.x releases on PyPI: {len(targets)}")
    if not targets:
        return 0
    version = targets[0]
    filename = data[version][0]["filename"]
    print(f"probing with {version}/{filename} (a release we intend to remove anyway)")
    probe(version, filename)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())