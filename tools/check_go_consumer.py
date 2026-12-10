#!/usr/bin/env python3
"""A Go program builds and runs against a copy of this module, outside the checkout.

The module's cgo directives used to reach into `../../../core/zig-out`, and the Windows archives
were import libraries, so a consumer either could not compile or needed `nexaloid.dll` beside the
executable. Neither shows up when the package is tested in place — the tests find the repository.

    python tools/check_go_consumer.py

Skips when Go is not installed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GO_ROOT = ROOT / "bindings" / "go"
WORK = ROOT / ".work" / f"go-consumer-{os.getpid()}"

MAIN = '''package main

import (
    "fmt"
    "strings"

    nexaloid "github.com/Nexaloid/Nexaloid/bindings/go/nexaloid"
)

func main() {
    tokenizer, err := nexaloid.NewDefault()
    if err != nil {
        panic(err)
    }
    defer tokenizer.Close()

    words, err := tokenizer.Tokenize("南京市长江大桥", nexaloid.Accurate)
    if err != nil {
        panic(err)
    }
    got := make([]string, 0, len(words))
    for _, word := range words {
        got = append(got, word.Text)
    }
    joined := strings.Join(got, "/")
    if joined != "南京市/长江大桥" {
        panic("unexpected segmentation: " + joined)
    }
    fmt.Println("language:", tokenizer.Language(), "joined:", joined)
}

'''


def main() -> int:
    if shutil.which("go") is None:
        print("skipping the Go consumer check: go is not installed")
        return 0

    dictionary = ROOT / "data" / "dict" / "nexaloid.nxdict"
    if not dictionary.is_file():
        print(f"the built dictionary is absent: {dictionary}")
        return 1

    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)

    # The module root is `bindings/go`; that is what `go get` downloads.
    module_copy = WORK / "nexaloid-go"
    shutil.copytree(GO_ROOT, module_copy, ignore=shutil.ignore_patterns(".git", "*.test"))

    consumer = WORK / "consumer"
    consumer.mkdir()
    (consumer / "go.mod").write_text(
        "module example.com/consumer\n\ngo 1.22\n\n"
        "require github.com/Nexaloid/Nexaloid/bindings/go v0.0.0\n\n"
        "replace github.com/Nexaloid/Nexaloid/bindings/go => ../nexaloid-go\n",
        encoding="utf-8",
    )
    # No dictionary path is handed over: the module must carry its own, or the check is pointless.
    (consumer / "main.go").write_text(MAIN, encoding="utf-8")

    env = dict(os.environ)
    env["CGO_ENABLED"] = "1"
    build = subprocess.run(
        ["go", "build", "-o", "consumer.exe" if sys.platform == "win32" else "consumer", "."],
        cwd=consumer,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if build.returncode != 0:
        print("the consumer did not build against the module copy:")
        print((build.stderr or build.stdout).strip()[-800:])
        return 1

    binary = consumer / ("consumer.exe" if sys.platform == "win32" else "consumer")
    if sys.platform == "win32":
        # The module links the DLL import library; put the DLL beside the consumer like a user
        # deploying the module would.
        dll = module_copy / "lib" / "windows-x64" / "nexaloid.dll"
        if dll.is_file():
            shutil.copy2(dll, consumer / dll.name)
    run = subprocess.run(
        [str(binary)],
        cwd=consumer,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if run.returncode != 0:
        print("the consumer did not run:")
        print(((run.stdout or "") + (run.stderr or "")).strip()[-600:])
        return 1
    print("consumer:", (run.stdout or "").strip()[-80:])
    shutil.rmtree(WORK, ignore_errors=True)
    print("the module works for a consumer outside the checkout")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())