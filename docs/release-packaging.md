# Release packaging

A release is a deterministic source archive for Windows and Edge. Python 3.12, Node.js 22, Microsoft Edge and the Windows .NET Framework compiler are prerequisites.

From a clean reviewed commit, run:

```powershell
$commit = git rev-parse HEAD
python scripts/package-release.py --commit $commit --version 0.2.2-preview.1
```

The ZIP contains only allowlisted regular tracked files from that exact Git tree, plus a release manifest with the commit and per-file SHA-256 digests. It excludes the working tree, binaries, runtime state, logs, browser profiles and credentials. Archive entry ordering, permissions and timestamps are fixed. The custom source ZIP and its `.zip.sha256` sidecar are the release assets. GitHub-generated tag archives are different bytes and are not covered by this checksum. Obtain the expected SHA-256 through the trusted release page and compare it with `Get-FileHash -Algorithm SHA256` before extracting. A checksum alone does not authenticate the publisher.

Extract to a new local directory, inspect the manifest and run the documented native build, unit tests and disposable browser acceptance, or install it side by side ([installation.md](installation.md)). The older .NET Framework compiler is not claimed to produce byte-identical binaries. The source package does not register a native host or start Edge by itself. Keep installation state separate from source; no upgrade or migration of a live deployment is attempted.

Releases are not yet signed; publish the SHA-256 digest through a channel users already trust, such as the release page of this repository.
