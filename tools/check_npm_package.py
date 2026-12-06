#!/usr/bin/env python3
"""The npm package, installed from its own tarball, tokenizes.

Contents checks and install checks catch different things. The tarball used to carry `.pdb` and
`.lib` link artifacts and **both** forms of the dictionary — 15 MB of text source no consumer loads —
and a `requireCore` check that passed on a directory listing would have found none of that.

    python tools/check_npm_package.py

Skips when npm is not available. Work happens under `.work/`, not the system temp directory, because
a full system drive turns a packaging check into an ENOSPC error that says nothing about the package.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BINDING = ROOT / "bindings" / "node"
WORK = ROOT / ".work"

EXPECTED_PREBUILDS = ("windows-x64", "linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64")
FORBIDDEN_SUFFIXES = (".pdb", ".lib", ".tsv")

SMOKE = """
const pkg = require("@nexaloid/nexaloid");
const tokenizer = new pkg.Tokenizer();
try {
  const words = tokenizer.lcut("南京市长江大桥");
  const expected = ["南京市", "长江大桥"];
  if (JSON.stringify(words) !== JSON.stringify(expected)) {
    throw new Error(`unexpected tokens: ${JSON.stringify(words)}`);
  }
  console.log("language:", tokenizer.language, "tokens:", words.join("/"));
} finally {
  tokenizer.close();
}
"""


def find_npm() -> str | None:
    for candidate in (
        shutil.which("npm.cmd"),
        shutil.which("npm"),
        r"C:\Program Files\nodejs\npm.cmd",
    ):
        if candidate:
            return candidate
    return None


def find_node() -> str | None:
    for candidate in (shutil.which("node.exe"), shutil.which("node"), r"C:\Program Files\nodejs\node.exe"):
        if candidate:
            return candidate
    return None


def run(command: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def main() -> int:
    npm = find_npm()
    node = find_node()
    if npm is None or node is None:
        print("skipping the npm package check: npm or node is not available")
        return 0

    WORK.mkdir(parents=True, exist_ok=True)
    pack_dir = Path(tempfile.mkdtemp(prefix="npm-pack-", dir=WORK))
    problems: list[str] = []
    try:
        packed = run([npm, "pack", "--pack-destination", str(pack_dir)], BINDING)
        if packed.returncode != 0:
            print((packed.stderr or packed.stdout).strip()[-600:])
            return 1
        tarballs = sorted(pack_dir.glob("*.tgz"))
        if not tarballs:
            print("npm pack produced no tarball")
            return 1
        tarball = tarballs[0]
        print(f"tarball  {tarball.name} ({tarball.stat().st_size / 1e6:.1f} MB)")

        listing = run(["tar", "-tzf", str(tarball)], pack_dir)
        entries = [line.strip() for line in (listing.stdout or "").splitlines() if line.strip()]
        for entry in entries:
            if entry.endswith(FORBIDDEN_SUFFIXES):
                problems.append(f"the tarball ships a non-runtime file: {entry}")
        for platform in EXPECTED_PREBUILDS:
            if not any(f"prebuilds/{platform}/" in entry for entry in entries):
                problems.append(f"the tarball has no prebuild for {platform}")

        project = Path(tempfile.mkdtemp(prefix="npm-use-", dir=WORK))
        (project / "package.json").write_text('{"name":"smoke","private":true}', encoding="utf-8")
        installed = run([npm, "install", "--no-audit", "--no-fund", str(tarball)], project)
        if installed.returncode != 0:
            problems.append(f"npm install failed: {(installed.stderr or '').strip()[-200:]}")
        else:
            smoke = project / "smoke.js"
            smoke.write_text(SMOKE, encoding="utf-8")
            result = run([node, str(smoke)], project)
            if result.returncode != 0:
                problems.append(f"the installed package did not tokenize: {(result.stderr or '').strip()[-200:]}")
            else:
                print("installed package tokenizes:", (result.stdout or "").strip()[-80:])
    finally:
        shutil.rmtree(pack_dir, ignore_errors=True)

    for problem in problems:
        print(f"NPM  {problem}")
    if problems:
        return 1
    print("the npm package ships what it needs and works when installed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())