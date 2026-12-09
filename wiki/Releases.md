# Releases

## A tag is the release

```powershell
git tag -a core-v2026.1209.0 -m "Nexaloid 2026.1209.0"
git push origin core-v2026.1209.0
```

That is the whole procedure. The tag runs the packaging pipeline, which:

1. runs the same checks CI runs (the release cannot skip a gate),
2. rewrites the package versions everywhere — bindings, Rust dependency pins, npm and PyPI
   manifests — and keeps the semantic runtime line for a date-shaped release, with
   `SUPPORTED_CORE` derived from that runtime,
3. builds wheels for the Python matrix, npm prebuilds per platform, native SDK archives for nine
   platforms, and the Cargo crates,
4. publishes PyPI (trusted publishing, no token), npm (`--provenance`), and crates.io in dependency
   order (`nexaloid-data` → shims → `nexaloid-sys` → `nexaloid`),
5. generates checksums, an SBOM and provenance, then creates the GitHub Release with those assets,
6. updates the language release branches.

Because one step rewrites the package version for every artefact, the registries cannot drift apart.

## What this release contains

| asset | contents |
|---|---|
| `nexaloid-core-<version>-<platform>.zip` | core library, providers, header, Zig module |
| `nexaloid-c-<version>-<platform>.zip` | the C SDK |
| checksums, SBOM, provenance | evidence for the artefacts above |

Nine platforms: `linux-x64`, `linux-arm64`, `linux-armv7`, `linux-musl`, `riscv64`, `windows-x64`,
`windows-arm64`, `darwin-x64`, `darwin-arm64`.

## Registry coverage

| registry | package | note |
|---|---|---|
| PyPI | `nexaloid`, `nexaloid-data` | trusted publishing via OIDC |
| npm | `@nexaloid/nexaloid` | provenance attached |
| crates.io | `nexaloid`, `nexaloid-sys`, `nexaloid-data`, `nexaloid-sys-<platform>` ×9 | published in dependency order |
| Go modules | `github.com/Nexaloid/Nexaloid/bindings/go` | tagged `bindings/go/v1.0.0`; Go needs its own semver line because a date-shaped major is not valid |
| GitHub | the Release itself | assets above |

## Version numbering

- **Release version** is date-shaped: `2026.1209.0` — year, month/day, revision.
- **Core runtime version** is semantic and independent: `2.4.0`. A date-shaped release keeps it; the
  compatibility range follows its major (`>=2.0,<3`). A semantic tag moves both lines.
- **Go module** carries `v1.0.0` instead, because Go treats the leading number as a major version and
  would require a `/v2026` path suffix otherwise.

## Rollback

Artefacts on a registry cannot be unpublished. A bad release is superseded by the next one; the tag
stays as history. This is why a release cannot skip the checks — the pipeline refuses to publish from a
tree that fails them.

## Verifying a release yourself

```bash
# the checksums and SBOM are assets on the Release
gh release download core-v2026.1209.0 --pattern '*checksums*'
sha256sum -c SHA256SUMS
```

For the source side, the gates are in the repository and runnable:

```bash
cd Nexaloid/core && zig build test          # 112 tests
cd .. && python tools/check_multilingual.py # 72 contract checks
python tools/regression_checks.py           # 42 regression checks + plugins
```