# Contributing

Thanks for helping. ExtensionOps values correctness and simplicity over
features. A change that removes a mechanism is as welcome as one that adds
one.

## Set up

Requirements are in the [README](README.md#requirements). There are no
packages to install.

```powershell
.\scripts\build-host.ps1                        # build\Host.exe from src\native-host\Host.cs
python -m unittest discover -s tests/unit -q    # about 2-3 minutes, no browser
python tests/e2e/native_reload.py               # real headless Edge, about 1 minute
python tests/e2e/transactional_deployment.py    # the main end-to-end suite
```

Integration tests start headless Edge on disposable profiles they own and
register native hosts under disposable IDs. They clean both up afterwards.
They never touch your personal profile. CI (`.github/workflows/ci.yml`)
runs every suite on a hosted Windows runner. Run it on your branch, and
please include the suites you ran locally in your pull request.

## Layout

| Path | Contents |
| --- | --- |
| `extensionops.py` | CLI entry point; dispatches to modules |
| `src/extensionops/` | Python core and optional layers (see [architecture](docs/architecture.md#responsibilities)) |
| `src/native-host/Host.cs`, `src/extensionops/dev-reload.js` | Native host and the worker module injected into staged builds |
| `src/browsers/` | Isolated headless Edge harness (Node) |
| `scripts/` | Host build, release packaging, side-by-side installer |
| `tests/unit/`, `tests/e2e/` | Unit and failure-injection tests; real-browser suites |

## Guidelines

- **Keep changes small** and focused, with a test that fails without the
  change. Changes to journals, locks or recovery need a crash or
  interruption test at each new step.
- **No new dependencies** unless a requirement can't reasonably be met
  without them. Standard-library Python, Node and the Windows C# compiler
  are the baseline.
- **Keep CLI output structured.** Each command prints one JSON object
  (`{"ok": ..., "result" | "error": ...}`). An error message should say what
  to do next.
- **Don't overclaim.** A passing reload proves which build runs, not that the
  application works. Say which evidence level a test provides (unit,
  real-browser, installed); see
  [architecture](docs/architecture.md#levels-of-evidence).
- **Keep private material out.** No local state, credentials, browser
  data, personal paths, compiled binaries or third-party extension
  artifacts in commits, fixtures or logs.
- **Compatibility.** Don't change on-disk formats (`transaction.json`,
  `staged.json`, channel files, installer receipts) without a recovery path
  for state written by the previous release, plus a test for it.
- Experimental and compatibility subsystems (application lifecycle, legacy
  adoption) are frozen: fix bugs, but don't extend them.

## Releases

`scripts/package-release.py` builds a deterministic source archive from a
commit. The [release packaging](docs/release-packaging.md) doc covers
checksums and installation. Add a `CHANGELOG.md` entry for any change users
can see.

By contributing you agree that your contribution is licensed under the MIT
License.

## Stable release work

Start new redistributable changes from public `main`; use focused pull requests
and attach exact-commit local and hosted evidence. The [stable release program](docs/stable-release-program.md)
sets scope, fault-injection expectations and gates. A rerun does not erase a
failed attempt. Use synthetic fixtures only; preserve private evidence locally,
not in public issues or CI artifacts. Report sensitive defects via private
vulnerability reporting. Do not treat a green PR as release qualification.
