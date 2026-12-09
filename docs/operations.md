# Operations and troubleshooting

Commands are shown for a source checkout (`python extensionops.py ...`). On a
[side-by-side installation](installation.md), use the stable root command
instead. It always runs the active release through its installer:

```powershell
$ROOT = "C:\DevTools\ExtensionOps"                   # your installation root
python -B $ROOT\extensionops.py status               # installer status
python -B $ROOT\extensionops.py deploy status LABEL  # any payload command
```

The root command forwards `stage`, `deploy`, `bridge`, `mcp`, `isolated`,
`application`, `migration` and `adoption` to `install-release.py run`. It
forwards every other command, such as `status`, `doctor`, `activate`,
`repair` and `reconcile`, to the installer itself.

Installed release files refuse to run any other way. Don't run a file
under `ROOT\releases\`, import it, or point test fixtures at it. To test a
release, extract its archive to your own directory and use a separate
`EXTENSIONOPS_HOME`.

## Routine update

```powershell
python extensionops.py deploy status LABEL                       # idle
python extensionops.py stage LABEL --source BUILD_DIR [--rebind-source]
python extensionops.py deploy activate LABEL --timeout 30
```

- **`stage`** prepares the candidate next to the live copy and journals it.
  It changes nothing that Edge can see, so you can review it first and
  activate later.
- **`--rebind-source`** is needed when `BUILD_DIR` is not the directory this
  identity was first staged from (for example a versioned `dist\1.2.3`). The
  extension ID, key, settings and enrollment stay the same.
- **`activate`** needs the extension's worker connected, which means Edge is
  running with the extension enabled. If the worker isn't connected or runs
  an unexpected build, activation returns `"state": "staged",
  "changed": false` and touches nothing. Fix that, then retry.
- **`committed`** means the new worker acknowledged the exact build.
- **`rolled_back`** means the candidate didn't come up correctly and the
  previous build is verified running again.
- **`rollback_pending`** means the previous build is restored on disk but
  couldn't be verified yet, usually because the new worker crashed at
  start-up. Reload the extension in `edge://extensions` or restart Edge, then
  run `deploy recover LABEL`.
- **Revert.** To revert a committed build, stage the earlier build directory
  with `--rebind-source` and activate it.
- **Your own tests.** Runtime acknowledgement proves which build is running,
  not that it works. Run your own acceptance checks afterwards.

To discard a staged candidate without activating it, run
`deploy rollback LABEL`. It archives the candidate to
`history/<tx>-rejected` and reports `runtime_changed: false`.

## Reload without a new build

Use `doctor --all` to obtain the verified current deployment build, then run
`deploy reload LABEL --build EXACT_CURRENT_BUILD --timeout 30` through the
same supported launcher. It requires a connected worker on that exact build
and no unresolved deployment, migration, lifecycle or reload operation. No
artifact is staged or replaced. Reload may interrupt application operations;
quiesce them first. A runtime receipt is not application-level acceptance.
If dispatch is interrupted, inspect `doctor --all` and run `deploy recover LABEL`
for a retained request. An `acknowledged` recovery is historical evidence,
not proof of current connectivity; `expired_uncertain` exits nonzero. Never
retry an uncertain reload blindly. No new MCP mutation grant is exposed.

## When something refuses

| Message or symptom | Meaning | Action |
| --- | --- | --- |
| `Staged update pending; activate or roll back before another stage` | A candidate is already staged or an activation was interrupted | `deploy status LABEL`, then `deploy activate`, `deploy rollback` or `deploy recover` |
| `activation_error: Extension worker is not connected ...; nothing changed` | Edge isn't running, the extension is disabled, or the profile isn't open | Open Edge with the extension enabled, check `bridge status --id ID`, and retry `deploy activate` |
| `activation_error: Unexpected running build ...; nothing changed` | The running build is neither the live build nor the staged one (for example the extension was loaded from another directory) | Check the path in `edge://extensions` matches `deploy`'s `path` |
| `Deployment busy` | Another command holds this deployment's lock | Wait for it. The lock is released automatically if its process dies. |
| `Deployment identity/source mismatch` | `--source` differs from the identity's recorded directory | Check the label, then add `--rebind-source` |
| `Unreconciled transaction` / `Unreconciled prior request; run bridge recover or deploy recover` | An earlier command was interrupted | `deploy recover LABEL` (or `bridge recover --id ID` for a standalone reload) |
| `Prior reload still pending; retry recovery after expiry` | A reload request hasn't expired yet (at most 120 s) | Retry `deploy recover` after it expires |
| `Development worker disconnected; no GUI fallback` | Recovery needs the worker, which isn't connected | Start Edge with the extension enabled, then retry |
| `Installed release files run only through the installer` | A file under `ROOT\releases\` was started directly | Use `python -B ROOT\extensionops.py ...` |
| `No active release in ROOT` | The installation has no selected version | `install-release.py ... activate VERSION --expect-generation N` |
| Installer `status` exits 1 and `unverified` names the active release | A payload differs from its receipt, usually stray `__pycache__` | Inspect the listed paths, then `repair VERSION`. For modified or missing files add `--archive` and the receipted `--sha256`. |
| `Interrupted or active execution; reconcile before mutation` | A launcher ended without completing | `reconcile`. It names any surviving launcher, payload process, profile lease or unreadable process, and changes nothing until they're gone. Run it at the same elevation as the runs. |
| `Profile busy or stale lock: inspect before recovery`, or `reconcile` names `profile_lease:LABEL.lock` | An isolated session couldn't verify that Edge shut down, so it kept the profile lease | In the state directory's `edge-extension-profiles`, check that the `pid` in `LABEL.lock\owner.json` is not running and that no `msedge.exe` command line names that profile. Only then move (don't delete) `LABEL.lock` out of the state directory, keep it as evidence, and rerun `reconcile`. |
| `Installation in use` after about 10 s | Another installer action holds the lock | Retry. Don't delete `installation.lock`. |
| `doctor` reports `staging_directory` retained while `deploy status` is idle | A `stage` was killed mid-copy | The directory is inert; delete it. |

`repair` moves unexpected files into `ROOT\quarantine`, and `reconcile` moves
records into `ROOT\reconciled`. Both keep evidence. Neither terminates
processes or changes deployment, channel or migration journals.

`doctor --all` is read-only and bounded. For each deployment it reports the
artifact digest, registration, heartbeat age, recorded host process, and any
retained journal or request. A fresh heartbeat shows that the native host is
connected. It doesn't show that the application is healthy. See
[operational-diagnosis.md](operational-diagnosis.md) for every field.

## Retiring a deployment

```powershell
python extensionops.py bridge retire --id ID --confirm
```

This removes the native host registration and its channel state. Remove the
extension in `edge://extensions` yourself; ExtensionOps never removes it
from a personal profile. You can delete `deployments\LABEL` afterwards.

## Changing the ExtensionOps release (installations only)

```powershell
python -B EXTRACTED\scripts\install-release.py --root $ROOT install --archive ARCHIVE --sha256 SHA256
python -B $ROOT\extensionops.py status                       # note "generation"
python -B $ROOT\extensionops.py activate NEW_VERSION --expect-generation N
```

Selection is refused while any deployment, channel, lifecycle, migration or
profile operation is pending. To roll back, activate the previous verified
version with the new generation number. Selection changes neither runtime
state nor enrolled native hosts.
