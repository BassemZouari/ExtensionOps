# Changelog

## Unreleased

- **Fix:** `doctor --all` distinguishes unresolved native-channel associations from unassociated channels when deployment inventory is incomplete. Add inventory completeness and unresolved-channel observations without changing deployment state.

- Documentation: show an observed isolated staging and candidate-discard example; documentation media lives outside the packaged source tree.

- Documentation: add verified release and CI badges and task navigation; retain native Mermaid deployment flow so source-package compatibility is unchanged.

## 0.3.0 - 2026-12-09

First non-preview release. No command or MCP schema changes since 0.2.2-preview.1. State formats are unchanged except for additive fields in `repair` results and records. Installed roots upgrade with `install` and `activate` ([upgrade steps](docs/installation.md#upgrading-and-rolling-back)) and can roll back to 0.2.2-preview.1, including after 0.3.0 has written repair records, which 0.2.2-preview.1 ignores.

- **Fix:** isolated Edge sessions failed with `Isolated session did not start` and retained the profile lease when the caller's environment carried a Windows compatibility layer (`__COMPAT_LAYER`). Edge relaunched itself without the layer, so the spawned process exited. Edge is now launched without it, and CI runs the disposable Edge integration with the layer set. 0.2.2-preview.1 is affected; after a rollback, run isolated sessions from a shell without the layer (in PowerShell, `Remove-Item Env:__COMPAT_LAYER -ErrorAction SilentlyContinue`). Recover a lease retained by this failure as described in [operations](docs/operations.md#when-something-refuses).
- Test option: the installed shared-state suite can switch a live deployment to an independently verified released archive (`--other-archive`, `--other-sha256`), and checks `doctor --all` after each release switch.
- Document pre-1.0 versioning, state compatibility and support policy, and the release gates for 0.x releases.
- Begin the stable-release engineering program with explicit scope and qualification gates.
- Distinguish conservative root-exit and migration-recovery refusals using sanitized diagnostic evidence (exit reason, close outcome, bounded inventory timings, checked fallback predicates); no change to safety predicates or retry policy.
- `repair`: rerunning after an interrupted repair that had already restored every file records a verification-only continuation linked by digest to the open intents; malformed or unreadable historical records are retained as evidence and never certified.
- Test coverage: actual process exits at durable activation and rollback, native mailbox, registry registration and retirement, installer publication and repair, and initial stage boundaries; repeated recovery; migration CLI diagnostics retained in integration logs; bounded foreground-root evidence in migration qualification.
- Documentation: engineering overview and architecture diagram, canonical repository links, known conservative refusals.

## 0.2.2-preview.1

- Separate atomic enrollment from phase-synchronized synthetic storage acceptance; retain real post-restart worker and marker evidence, and exercise delayed fixture initialization. Runtime behavior is unchanged.

Prepared as a developer preview on 2026-12-04. The published release date is recorded on the release page.

- Prepare the first developer preview from the verified v0.2.1 baseline. Clarify setup, scope, limitations and release verification. No intended runtime changes.

## 0.2.1 (private release, 2026-12-02)

- Add CLI-only `deploy reload LABEL --build BUILD` for an idle managed deployment. Verify exact ownership, installed digest and current worker build before nonce-based same-build reload; preserve deployment artifacts and existing MCP grants. `deploy recover` reports uncertain interrupted reloads without replay.

## 0.2.0-rc.9 (included in v0.2.0)

- **Stage leaves the live extension untouched.** `stage` now builds the candidate in `staging-<tx>` beside the live copy; `deploy activate` swaps it in. Previously the live directory was swapped at stage time, so pages could read new files under the old manifest until activation.
- **Activation with a disconnected worker changes nothing.** If Edge is closed, the extension is disabled, or it runs an unexpected build, `activate` returns `"state": "staged", "changed": false` and can be retried. Previously the candidate was discarded and the deployment left `rollback_pending`.
- `deploy rollback` of a never-activated candidate archives it to `history/<tx>-rejected` and reports `runtime_changed: false` without touching the browser.
- Journals written by rc.8 and earlier (swap at stage) are still recovered.
- **Installed payloads refuse direct entry.** The launcher, every module and the isolated Node adapter exit with code 2 and the supported command unless the installer admitted them. This closes the route behind the 2026-12-01 outage.
- **Stable root command.** `install` and `activate` publish `ROOT\extensionops.py`, which runs the active release through its installer. Deactivation's result is unchanged.
- Ctrl+C during `install-release.py run` no longer leaves an uncertain execution record; the launcher waits for its child and releases the lease.
- Widen the restart-verified enrollment evidence window for slow hosted runners.
- Remove retired GUI refusal stubs, application-specific acceptance records and tests; documentation rewritten for independent readers (README quick start, architecture and guarantees, design review, operations and troubleshooting).

## 0.2.0-rc.8 and earlier

- Fix the 2026-12-01 production outage: the CLI relaunched module scripts without `-B`, so a caller running an installed payload directly wrote `__pycache__` beside its receipted sources, after which every installer `status` and `run` refused. The launcher, every directly executable module and the installer itself now run bytecode-free regardless of how they are invoked.
- Add `install-release.py repair VERSION`: moves unreceipted files into `ROOT/quarantine` with a repair record (never deletes), restores modified or missing files only from the archive whose digest equals the receipt, refuses a damaged compiled native host, and is idempotent after interruption.
- `status` reports integrity per release (`unverified` with exact unexpected/modified/missing paths) instead of aborting on the first damaged payload; it still fails when the active release is unverified. Payload enumeration now fails on unreadable folders instead of skipping them.
- A failed isolated execution that provably retained nothing (no profile lease, no owned browser) no longer leaves an execution record that blocks every managed operation. Add `install-release.py reconcile` to retire interrupted records only when the launcher, every payload process and any isolated browser/profile lease are verifiably gone; records are moved to `ROOT/reconciled`, never deleted.
- Add explicit `stage LABEL --source DIR --rebind-source` for local identities, so a new reviewed build directory (or an older build, for revert after commit) keeps the same extension ID, key and settings. Adopted identities remain bound by their adoption record.
- `reconcile` and the failed-isolated-run path fail closed on Python, Node or Edge processes whose command line or creation time cannot be read; the failed-isolated-run path also checks for surviving payload processes. The process inventory runs before the installation lock, and reconcile evidence is uniquely named so an interrupted reconcile converges. `repair` moves a file only if its planned digest still matches, removes only directories it emptied, records them, and links earlier interrupted repairs. `status` adds `all_releases_verified`. Non-run installer actions wait boundedly for a concurrent run admission instead of failing with "Installation in use".
- Qualify source rebinding and revert-after-commit in real Edge (direct, installed and shared-state). The restart fixture retries delivery of the same boot report after a browser restart, fixing intermittent hosted "Missing durable fixture boot evidence" failures.
- Document the operations runbook (`docs/operations.md`) and the evidence-based reliability review and invariants (now `docs/design-review.md`).

- Fail artifact verification on inaccessible subtrees instead of silently omitting directory enumeration errors; preserve the digest format and bound diagnostic enumeration incrementally.

- Add bounded, read-only runtime doctor for local and adopted deployments, including native registration, artifact, heartbeat, recorded PID/image, and retained operation diagnostics. Keep application health and browser enrollment unknown without independent evidence. Inspect retained adoption and execution evidence without automatic recovery.
- Reuse the independently developed bounded graceful Edge child-process drain fix and separate restart-enrollment test budget.

- Permit guarded adoption alongside independently verified committed local deployments; retain exclusive installed adoption lease and fail closed on conflicts or pending sibling operations. Add two-identity lifecycle acceptance.

- Preserve nested MV3 worker entry URL semantics by generating the development entry beside the original worker. Keep the native reload bridge at the root and resolve its relative path. Preserve root-worker wrapper bytes; refuse reserved-file collisions. Add nested classic worker lifecycle regression.

- Add explicit restart-verified enrollment for fresh owned isolated Edge profiles. CDP-only loading remains current-session-only; normal management Reload followed by verified shutdown and read-only inventory observation provides evidence of one tested restart.
- Retain the same exclusive profile lease across both browser processes and bind the enrollment transaction to an exact source digest, extension identity, version and path. Persist ordered intent/observation records, distinguish negative and uncertain outcomes, and never silently reinstall.
- Harden startup and replacement-launch failure handling, preserve uncertain shutdown leases, and close management targets on failure. Add bounded source-directory inspection and explicit source-link regressions.
- Independently qualify strict enrollment, explicit recovery, installed execution leases and restart-verified enrollment. Generic enrollment does not certify application functionality or stored-data persistence.
- Qualify enrollment, worker and scoped settings of a real extension candidate across restart in an isolated profile.

- Add exact transaction- and phase-scoped local MCP migration grants; isolate read-only status, pin operands, and disallow conflicting ordinary grants.

- Expose explicit local application migration CLI phases, exact identity/transaction/digest binding, read-only status, and shared-state contract 3 compatibility boundary.

- Add bounded explicitly reviewed compatible forward recovery after exact rejected migration health, preserving both failed and legacy artifacts and authoritative indexed data.

- Add explicit migration resumption and durable finalization history; archive incompatible legacy bytes and reconcile cleanup before allowing same-format ordinary updates.

- Add internal native migration activation and distinct cooperative application health receipt, with durable dispatch intent and no automatic replay or legacy rollback.

- Add internal deferred migration publication and schema-2 transaction fence; preserve prior artifact without allowing ordinary rollback after incompatible candidate publication.

- Add conservative application storage-format preflight and experimental native application preparation/resume protocol; do not publish declared migration artifacts through ordinary staging.

- Integrate token-bound legacy barriers with native handoff and workspace adoption; preserve retained previous artifacts in a journaled archive and refuse release selection during unresolved migration.

- Fix interrupted adoption publication poisoning the deployment inventory; add independently testable durable legacy caller barrier prototype.

- Adopt verified legacy workspaces without relocating installed artifacts; bind external ownership and guard pending adoption and version selection with runtime state contract 2.

- Add durable cross-namespace handoff intent and receiving receipt recovery; test interrupted dispatch and sender cleanup without request replay.

- Add opt-in shared-state installation format and compatible-release contract; preserve deployed artifact paths, identity and native enrollment across version selection and rollback.

- Allow concurrent same-version installed CLI, browser and MCP execution through durable per-run leases; retain version-selection and interrupted-execution guards.

- Verify native namespace handoff and rollback without uninstalling the extension, including independent synthetic local-storage evidence.

- Add transaction-aware local MCP operations with exact label/ID grants, transaction and candidate-digest guards, a shared CLI transaction boundary and bounded stdio frames.

## 0.1.0 - Early-access source baseline

- Import native host, development artifact stager, worker module, scoped MCP adapter and isolated Edge manager from the initial proof of concept.
- Separate mutable runtime state from source.
- Keep GUI and store review prototypes explicitly experimental.
- Add bootstrap CLI, native build and disposable integration test.

- Retire personal Edge and store GUI entry points; reject legacy foreground opt-in and foreground RPC. Add regression tests that prohibit browser launch.
- Replace retired personal GUI adapters with inert refusal stubs; historical source remains in Git history.
- Add journaled deployment, runtime-gated activation, artifact verification, rollback and recover commands, and kernel-owned deployment locks.
- Require explicit Developer mode preparation for isolated Edge installs; verify persistence and post-recovery deployment; add exact-extension diagnostics.
- Serialize channel lifecycle and managed mutations with a Windows identity mutex, add explicit request reconciliation, exact native-host manifest checks, retirement admission marker, and real process-death regression coverage.
- Add journaled native-host provisioning and retirement, explicit lifecycle recovery, exact registry-state checks, and fault-injection tests against disposable registry keys.
- Harden Python filesystem path preflight and reject reparse-point ancestors, multiply linked files and overlapping managed source roots; add real Windows junction/hard-link regressions.

- Require explicit isolated profile ownership and check Node paths before launching Edge; add deterministic source release packaging.
- Validate native mailbox directory ancestors and regular file handles, reject multiply linked files and oversized inputs, and require integer request expiry.
- Add checksum-verified source installation, side-by-side versions, generation-guarded activation, rollback and reversible package removal with retained state protection.

- Add read-only legacy migration assessment and harden installation against failed staging verification and abrupt launcher termination, following independent installer review.

- Address independent native bridge review findings: preserve recorded outcomes, distinguish Windows sharing violations, suppress retirement-time dispatch, and bound the publication/wait timeout.
- Journal refused retirement cancellation and require exact boolean runtime receipts before terminal deployment phases, following independent transaction and lifecycle review.
- Address independent browser review: observable worker restart, conservative shutdown checks and incomplete lease initialization recovery.
- Add disposable legacy namespace migration and rollback acceptance, including optional actual legacy executable/template compatibility and explicit storage-continuity limitations.
- Pin CI actions to exact revisions and disable checkout credential persistence; record workflow and secret scans.

- Separate read-only managed and standalone MCP grants, reject conflicting scopes, and add optional real MCPorter acceptance.
