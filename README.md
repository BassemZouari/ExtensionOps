# ExtensionOps

Update an unpacked Manifest V3 extension inside the Microsoft Edge profile you
already use, from a script or an AI agent, and know whether the new build is
actually running. If activation fails, restore the previous build and verify
its runtime when possible; otherwise retain explicit recovery evidence.

**Status: v0.2.2-preview.1, developer preview for Windows and Microsoft Edge.**
The deployment core is based on v0.2.1, tested on Windows 11 Pro build 26300
and in GitHub Windows CI. This preview is not a stable release or a
claim of broad external-user validation. See [limitations](#limitations).

[Release preview](https://github.com/bassemzouari/ExtensionOps-Public/releases) | [Architecture](docs/architecture.md) | [Operational diagnosis](docs/operational-diagnosis.md) | [Windows CI](https://github.com/bassemzouari/ExtensionOps-Public/actions/workflows/ci.yml)

## At a glance

| Capability | Engineering approach |
| --- | --- |
| Stable extension identity | Preserve the enrolled extension ID across development builds. |
| Staged activation | Prepare an inert candidate before changing the live directory. |
| Runtime verification | Require a new worker to report the expected build and reload nonce. |
| Recovery | Journal the transaction, restore the previous build on failure, and retain unresolved recovery state when verification is unavailable. |

### Deployment lifecycle

~~~mermaid
flowchart TD
    A["Stage candidate"] --> B["Check connected worker"]
    B --> C{"Ready to activate?"}
    C -->|No| D["Leave candidate staged"]
    C -->|Yes| E["Swap build and request reload"]
    E --> F{"Expected new worker verified?"}
    F -->|Yes| G["Commit deployment"]
    F -->|No| H["Restore previous build"]
    H --> I{"Previous build verified running?"}
    I -->|Yes| J["Rollback verified"]
    I -->|No| K["Recovery pending"]
~~~

The diagram summarizes the deployment core, not every transaction or experimental lifecycle operation. See the architecture and limitations for the exact guarantees. ExtensionOps is a developer tool, not a bundler or browser-store deployment service.

## The problem

You develop an extension and want to run each new build in your everyday
profile, with your logins, settings and the extension's own stored data.

Build tools and live-reload development servers solve a different problem.
ExtensionOps focuses on an already enrolled unpacked extension, explicit
activation, runtime evidence and recoverable deployment. It does not replace
a bundler or the browser's normal installation controls.

ExtensionOps loads the extension once with *Load unpacked*, then updates it
in place without the GUI, without a debugging port and without a dev server:

1. **`stage`** copies a build into a stable directory. It adds a fixed `key`
   (so the extension ID never changes) and a small worker module. The
   first stage creates the enrollment copy; subsequent candidates stay inert
   next to the live copy.
2. A **native messaging host**, registered for exactly one extension ID,
   lets that worker receive one reload request with a time limit and a
   single-use nonce.
3. **`deploy activate`** checks that the worker is connected and then swaps
   the candidate in. It asks the running worker to call
   `chrome.runtime.reload()`, and commits only when a *new* worker reports
   the exact expected build and nonce. Otherwise it restores the previous
   build and verifies that build when the worker is available. If verification
   is unavailable, the journal retains the pending recovery.

Every step is journaled, so an interrupted command can be resumed with
`deploy recover` without being replayed.

## Requirements

- Windows 11 and Microsoft Edge. The tested workstation build is 26300;
  other Windows builds, including Windows 10, are not independently qualified.
- Python 3.12+ and Node.js 22+.
- The .NET Framework 4.x C# compiler, which ships with Windows
  (`%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe`).
- No packages to install.

## Quick start (about 10 minutes)

The example uses a build directory `C:\src\my-ext\dist`. It must contain an
MV3 `manifest.json` with a background service worker and a literal
(non-`__MSG_`) name. All paths must be absolute.

Choose one of these source acquisition paths:

- Clone the exact release tag (requires Git):

  ```powershell
  git clone --branch v0.2.2-preview.1 https://github.com/bassemzouari/ExtensionOps-Public.git ExtensionOps
  if ($LASTEXITCODE -ne 0) { throw "Clone failed" }
  cd ExtensionOps
  ```

- Download the custom `ExtensionOps-0.2.2-preview.1-source.zip` release asset
  and compare its SHA-256 with the digest published on the trusted release
  page. Do not substitute GitHub's automatically generated source archives;
  they are not the checksummed release package. Extract to a fresh short
  local directory and enter the `ExtensionOps-0.2.2-preview.1` directory
  containing `extensionops.py`. See [release packaging](docs/release-packaging.md).

Continue from the selected source directory. Use a short writable canonical
`TEMP` and `TMP` for the tests. PowerShell must permit the reviewed local build
script under your normal execution policy. If it is blocked, stop and follow
[Microsoft's execution-policy guidance](https://learn.microsoft.com/powershell/module/microsoft.powershell.core/about/about_execution_policies)
and your organization's approved process. Do not disable or bypass the policy.

```powershell
$ErrorActionPreference = 'Stop'
# Use a dedicated fresh state directory for this example.
$env:EXTENSIONOPS_HOME = Join-Path $env:LOCALAPPDATA ("EO-" + [guid]::NewGuid().ToString("N").Substring(0,8))
$env:EXTENSIONOPS_HOME # Save this exact path; set it again in new shells.
.\scripts\build-host.ps1                 # compiles build\Host.exe
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath .\build\Host.exe -PathType Leaf)) {
    throw "Native host build failed"
}
python -B -m unittest discover -s tests/unit -q
if ($LASTEXITCODE -ne 0) { throw "Tests failed" }

# 1. Create a development copy with a stable identity.
$source = "C:\src\my-ext\dist"
$stage = python -B extensionops.py stage my-ext --source $source | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or -not $stage.ok) { throw "Stage failed" }
$id = $stage.result.id
$stage.result.path

# 2. Register the native host for exactly that ID (HKCU, per user).
$provision = python -B extensionops.py bridge provision --id $id --confirm | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or -not $provision.ok) { throw "Provision failed" }
```

3. Use a disposable or dedicated development Edge profile for the first trial.
   In Edge, open `edge://extensions`, turn on **Developer mode** and choose
   **Load unpacked**. Select the `path` printed in step 1, which ends in
   `...\deployments\my-ext\extension`. This is the only manual step, and you
   do it once. Do not enroll the same staged identity in multiple profiles.

```powershell
# 4. Check that the worker is connected and reporting its build.
$status = python -B extensionops.py bridge status --id $id | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or -not $status.ok -or -not $status.result.connected -or
    $status.result.build -ne $stage.result.build) { throw "Worker not verified" }

# 5. Rebuild the extension first, then stage and activate the changed build.
$next = python -B extensionops.py stage my-ext --source $source | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or -not $next.ok) { throw "Stage failed" }
$activation = python -B extensionops.py deploy activate my-ext | ConvertFrom-Json
$activation | ConvertTo-Json -Depth 10
if ($LASTEXITCODE -ne 0 -or -not $activation.ok -or
    $activation.result.state -ne "committed" -or -not $activation.result.runtime_verified) {
    throw "Activation not verified; inspect status and recovery guidance below"
}
```

Every command prints one JSON object, `{"ok": true, "result": ...}` or
`{"ok": false, "error": ...}`, and exits non-zero on failure.

What `activate` can report:

- **`committed`.** The new build is verified running.
- **`rolled_back`.** The new build didn't come up correctly. The previous
  build was restored and verified running again.
- **`rollback_pending`.** The previous build is restored on disk, but no
  worker could confirm it. This happens when the new worker crashes on
  start-up, because a crashed worker can't receive a reload. Reload the
  extension in `edge://extensions` (or restart Edge), then run
  `deploy recover my-ext`.
- **`staged` with `"changed": false`.** Edge is closed or the extension is
  disabled. Nothing was touched; start Edge and run the same command again.

Then run your own tests. Runtime verification proves that the build is
running, not that your features work. For a first disposable trial, remove
the exact test extension from the development profile when finished, then
run `python -B extensionops.py bridge retire --id $id --confirm` after its
worker disconnects. Check the command exit code and `ok` result. Retain the
dedicated state directory until you have verified cleanup; it contains the
identity and deployment history. Keep using the exact same `EXTENSIONOPS_HOME`
in every shell. Do not remove pending journals or active state by hand.

## Commands

| Command | Purpose |
| --- | --- |
| `stage LABEL --source DIR [--rebind-source]` | Prepare a candidate. `--rebind-source` accepts a build from a different directory for the same identity. |
| `deploy activate LABEL [--timeout S]` | Activate the staged candidate, verify it, then commit it or roll back. |
| `deploy reload LABEL --build BUILD [--timeout S]` | Reload an idle managed deployment on its exact current build and verify a fresh worker. CLI only. |
| `deploy status LABEL` | Show the deployment journal (`idle` when nothing is pending). |
| `deploy rollback LABEL` | Discard a staged candidate, or finish rolling back an interrupted activation. |
| `deploy recover LABEL` | Resume after a crash, without replaying any reload. |
| `bridge provision\|status\|retire --id ID` | Register, inspect or remove the native host for one extension. |
| `bridge recover --id ID` | Reconcile an interrupted standalone reload. |
| `doctor --all` | Read-only diagnosis of all deployments, registrations and heartbeats. |
| `mcp --allow-managed LABEL:ID` | Local stdio MCP server that exposes only these deployments to an agent ([docs](docs/managed-mcp.md)). |
| `isolated session TASK` | Disposable headless Edge profile, used for tests ([docs](docs/enrollment-guarantees.md)). |

To revert a committed build, stage the older build directory with
`--rebind-source` and activate it. State lives in `%LOCALAPPDATA%\ExtensionOps`;
set `EXTENSIONOPS_HOME` to use a different root.

## Optional components

The core is `stage`, `deploy`, `bridge` and `doctor`. Everything below is
optional and separately documented:

- **[Side-by-side installation](docs/installation.md)** keeps verified,
  checksummed releases of ExtensionOps itself, with atomic version switching
  and rollback. Use it if other automation depends on ExtensionOps and must
  not break during upgrades. Installed roots get a stable command,
  `python -B ROOT\extensionops.py <command>`.
- **[MCP adapter](docs/managed-mcp.md)** gives an AI agent exact, per-task
  grants. Ordinary managed grants allow status, activation, recovery and rollback for one
  named deployment, not arbitrary source paths, host registration or shell
  commands. Experimental migration has separate exact-phase grants.
- **[Application lifecycle hooks](docs/application-lifecycle.md)**
  (experimental) let an extension that changes its storage format coordinate
  a migration through the same channel.
- **[Legacy adoption](docs/legacy-migration.md)** (compatibility) adopts
  deployments created by the predecessor of this tool. New users don't need
  it.

## Limitations

- **Platforms.** Windows and Edge only. The native host is registered under
  Edge's registry key; Chrome isn't supported.
- **Extension shape.** The extension must have an MV3 background service
  worker and a literal manifest name. Extensions that already use
  `nativeMessaging` are refused.
- **Development builds only.** The staged copy gains `nativeMessaging` and
  `storage` permissions and a reload module. Never publish it.
- **Worker lifetime.** While the native port is connected, the service
  worker isn't suspended when idle. Bugs that only appear after idle
  shutdown can therefore hide during development.
- **Same-user trust.** Anything running as your Windows user can already
  tamper with your browser. ExtensionOps protects against mistakes, crashes
  and misuse, not against hostile local programs ([SECURITY.md](SECURITY.md)).
- **No general storage protection.** Rolling back restores code, not the
  extension's stored data. Back up important development data before testing.
- **Preview evidence.** The automated harness uses isolated headless Edge;
  personal-profile onboarding, broad Windows compatibility and external-user
  acceptance are not established.
- **Windows test path length.** Use a short writable canonical directory for
  `TEMP` and `TMP` when running the disposable browser tests. Edge can create
  deeply nested profile files, and Windows configurations without long-path
  support may prevent cleanup. For example, use an existing writable short
  directory such as `C:\t` for both environment variables. Deep deployment
  or history paths may also be affected; those limits are not fully assessed.
  Treat cleanup failure as failed acceptance;
  retain evidence and inspect ownership before removing retained state.

## Documentation

- [Architecture and guarantees](docs/architecture.md): components, state,
  the transaction model, and which tests back each guarantee.
- [Deployment](docs/deployment.md) and [Operations and troubleshooting](docs/operations.md).
- [Design review](docs/design-review.md): why it is built this way, the
  alternatives considered, and the 2026-12 incident.
- [Security](SECURITY.md), [Contributing](CONTRIBUTING.md),
  [Roadmap](ROADMAP.md), [Changelog](CHANGELOG.md), and the [stable release program](docs/stable-release-program.md).

MIT licensed.
