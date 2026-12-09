# Side-by-side installation (optional)

Most users can run ExtensionOps from a checkout. Use an installation when other
automation depends on ExtensionOps and must keep working while you upgrade
it: releases sit side by side, each verified against a checksummed archive,
and switching versions is one atomic pointer change with rollback.

Use the installer from a reviewed ExtensionOps checkout. A source archive must have a SHA-256 digest obtained from a trusted source; the checksum is not a publisher signature. The installer checks the exact digest, manifest, regular archive entries, safe Windows names and file hashes before compiling the included native-host source. It never opens Edge or registers a host by itself.

Choose a fresh absolute local directory for the installation root, separate from any existing automation runtime. Example PowerShell commands (replace the digest and archive path with independently verified values):

```powershell
python -B scripts\install-release.py --root C:\DevTools\ExtensionOps install --archive C:\Downloads\ExtensionOps-0.3.0-source.zip --sha256 VERIFIED_SHA256 --shared-state
python -B scripts\install-release.py --root C:\DevTools\ExtensionOps activate 0.3.0 --expect-generation 0
python -B C:\DevTools\ExtensionOps\extensionops.py status
python -B C:\DevTools\ExtensionOps\extensionops.py bridge --help
```

`install` and `activate` publish `ROOT\extensionops.py`, a small version-independent
launcher. It reads `active.json` and runs the active release's installer, so
once a release is active it is the only command you need. (Before the first
activation there is no active release, so use the checkout's installer as above.) Payload commands (`stage`,
`deploy`, `bridge`, `mcp`, `isolated`, `application`, `migration`, `adoption`) go
through `run`, and everything else goes to the installer.

## Upgrading and rolling back

Upgrade an existing root (for example from 0.2.2-preview.1 to 0.3.0) through the root command. First reconcile pending deployment, channel and lifecycle work (`doctor --all` should report none), and confirm `status` shows `active_executions: 0` and no `execution_reconciliation_required` (a retained profile lease is resolved as in [operations](operations.md#when-something-refuses)). Then install, read the current generation and pass it to `activate`:

```powershell
$root = 'C:\DevTools\ExtensionOps'
python -B "$root\extensionops.py" install --archive C:\Downloads\ExtensionOps-0.3.0-source.zip --sha256 VERIFIED_SHA256
if ($LASTEXITCODE -ne 0) { throw "Install failed" }
$status = python -B "$root\extensionops.py" status | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or -not $status.ok) { throw "Status failed" }
python -B "$root\extensionops.py" activate 0.3.0 --expect-generation $status.result.active.generation
if ($LASTEXITCODE -ne 0) { throw "Activation failed" }
```

To roll back, activate the retained earlier version with the generation that the 0.3.0 activation returned, for example `python -B "$root\extensionops.py" activate 0.2.2-preview.1 --expect-generation N`. Both releases keep the same `runtime` state; rollback selects code, not data. A stale generation is refused without changing anything: read `status` again and retry.

Install another version without overwriting an earlier version. Activate it using the current generation from status. Roll back by selecting a retained verified version using the new generation. The active pointer is replaced atomically. Concurrent invocations of the selected version are permitted. A short installation metadata lock serializes admission and cleanup; per-run byte-range leases protect active execution records. Activation, installation and uninstallation remain blocked while any execution record exists. Domain-level deployment, channel and profile locks still arbitrate conflicting targets.

## Stable runtime state (opt-in)

For a **fresh** installation root, specify `--shared-state` on the first `install`. New shared-state roots use installation marker schema 4 and runtime state contract 3; earlier installers reject this root rather than silently ignoring application-maintenance state. Existing schema-2 and schema-3 roots retain contracts 1 and 2 respectively; explicit migration is required before switching contracts. Install only releases that contain the exact supported, integrity-checked `src/extensionops/state-contract.json`. Subsequent installs retain the root's mode. Both activation and rollback select application code without changing `ROOT/runtime`, where deployment identities, artifact paths, channels and owned profiles reside. Inspect `state_mode` and `runtime_state` in `status`.

Existing schema-1 roots retain per-version state and cannot be implicitly converted. No state is copied or relocated by selecting a version. Native host executables are already copied into channel state at enrollment; selecting a new release does not replace a connected or enrolled native binary. Schema compatibility is an explicit release contract, not proof of arbitrary cross-version behavior. Before changing the selected release, reconcile deployment transactions, retained previous artifacts, native requests, lifecycle journals and profile leases. An interrupted provisioning journal may depend on the original compiled host, so selection refuses pending operations. The existing execution leases still prevent concurrent version switches.

Shared-state roots allow archival of an inactive payload with nonempty runtime state only while a verified compatible release remains selected and pending operations are reconciled. Runtime state is never removed. Retain prior compatible releases for rollback. The supported rollback restores code selection, not a snapshot of application data or the native host. A separate, approved migration is necessary to adopt an already installed extension or convert a legacy root. Native host names are per-user registry identities; never enroll the same ID from competing roots. Do not invoke application code directly against managed state outside the installer coordination boundary.

Deactivate using the current generation before uninstalling the selected release. Uninstall refuses active releases or nonempty version state, verifies the package, and moves the exact payload into a retained archive under the installation root. It does not delete runtime state or modify registry registrations. Interrupted staging directories remain inspectable; never force-delete uncertain state.

The initial Windows compiler output is recorded with a SHA-256 digest, not claimed bit-reproducible. The fixed Windows system compiler may be legitimately hard-linked by component servicing; the managed-data hard-link prohibition remains in effect. The installer checks cooperative filesystem use, not hostile same-user changes, and does not defend against a compromised trusted archive or system compiler. Execution records are described under "Execution records and reconciliation" below. The existing marker name deliberately makes older installers refuse mutation during both active and uncertain execution. An old-format running.json file is retained and refused. No automatic process termination is implemented. The launcher observes the direct command child, not arbitrary detached descendants. Supported command implementations must wait for their subprocesses or coordinate independently owned browser/native-host lifetimes; the isolated adapter verifies its shutdown separately. This is not general-purpose Windows Job Object containment. Synchronous pre-dispatch lease setup failures remove only their owned record. Inspect exact process ownership and associated browser/channel state before resolving an interrupted marker. 

## Payload integrity and repair

Every `status`, `activate` and `run` verifies the selected payload against its installation receipt (`installed.json`): every file must be receipted and match its SHA-256, and no receipted file may be missing. Any additional file is refused, including `__pycache__/*.pyc`, because CPython loads a matching cached bytecode file even under `-B`; an unreceipted `.pyc` is unverified executable code on the import path. The launcher, each directly executable module and the installer run bytecode-free however they are invoked (`sys.dont_write_bytecode` before any payload import, `-B` and `PYTHONDONTWRITEBYTECODE=1` for children). Since 0.2.0-rc.9, installed payload entry points (`extensionops.py`, every command module, which all import the guarded `bridge` module, and the isolated Node adapter) refuse to run unless the installer admitted them. They exit with code 2 and the supported command before any effect. The installer sets `EXTENSIONOPS_ADMITTED_RELEASE` to the exact payload path, and admitted entries pass it on to their children. Installers before rc.9 don't set it; their `run` is still admitted because it holds an execution lease that records its own process ID, and the payload checks its parent against that lease. An older installer's `doctor` holds no lease, so against an rc.9 payload it reports the runtime as unavailable. Use the root command instead. Importing an installed module from another process is refused the same way, but CPython has already cached that first module by then; `status` reports it and `repair` removes it. To test or embed a release, extract its archive elsewhere.

`status` reports each release separately. Damaged releases are listed under `unverified` with the exact `unexpected`, `modified` and `missing` paths (first 20 of each, with counts) and are excluded from `installed`; `all_releases_verified` is true only when none is. Status exits nonzero only when the **active** release is unverified; the observation is still printed in `result`.

```powershell
python -B ROOT\extensionops.py repair VERSION
python -B ROOT\extensionops.py repair VERSION --archive ARCHIVE --sha256 RECEIPTED_SHA256
```

`repair` requires no execution record, holds the installation lock, and moves every unreceipted file into `ROOT\quarantine\VERSION-<id>\payload` with a `repair.json` record of each path and digest. Nothing is deleted except directories that repair itself emptied and the receipt does not require; each is recorded in `removed_empty_directories`. Each file is moved only if its digest still equals the planned one. Modified or missing files are restored only from the archive whose digest equals the receipt's `archive_sha256` and whose manifest has the same version and commit; the modified bytes are quarantined first. A modified or missing compiled `build/Host.exe` cannot be reproduced byte-for-byte, so repair refuses it; install a new release version instead. Repair is idempotent: rerun it after an interruption; the completing record lists the interrupted ones in `continues`, and each keeps its own quarantined bytes. It ends by verifying the payload and recording `phase: verified`. If an interrupted repair already restored every file, rerunning `repair` creates a verification-only continuation for still-unclosed, readable repair intents of the same version and commit. The new record links their exact record digests and the verified installation receipt; it does not assert which earlier moves or restores occurred. The original intent and quarantined bytes are retained. Subsequent clean verification does not create another record for already linked intents. Unreadable or invalid historical records remain inspection evidence, not certified repairs. Quarantine must be a safe directory if it exists; invalid filesystem objects and unsafe paths are refused even for an otherwise clean payload.

## Execution records and reconciliation

The launcher persists per-run records in the `running.json` directory before dispatch and removes its record after the command returns. Active records permit concurrent same-version calls; a valid record whose launcher released it without completing (`execution_reconciliation_required`) or a malformed record blocks every new run and every installation mutation. An isolated execution that fails is retained only if it may still own something: a profile lease in the runtime state, an `msedge.exe` process using a profile under that state, a process running from the payload, or a Python, Node or Edge process whose command line or creation time cannot be read. A failure that provably retained nothing, such as a usage error, returns its exit code without leaving a record.

`reconcile` retires uncertain records only with positive evidence: no execution is active, no process created before the record has the recorded launcher PID, no process command line references the release payload's `extensionops.py` or `src\`, and, for isolated records, no profile lease and no owned browser process remain. It fails closed: any Python, Node or Edge process whose command line or creation time cannot be read (for example an elevated one when reconcile is not elevated) blocks it. The process inventory is taken before the installation lock, and records newer than the inventory are refused. It refuses otherwise and names the blocking evidence. Reconciled records move to `ROOT\reconciled\TOKEN.record` with a uniquely named `TOKEN.<id>.json` observation, so an interrupted reconcile can simply be repeated. It never terminates processes and never changes domain journals; afterwards inspect `doctor --all` and use the deployment, channel or lifecycle recovery commands they indicate. Malformed records are never reconciled automatically.

The compatibility-only installed adoption command requires a fresh shared-state
contract-3 root and exact transaction/identity/source bindings. It uses an
exclusive installation execution lease and refuses concurrent ordinary
commands while an adoption plan is pending. See legacy-migration.md for
the explicit phase contract.
