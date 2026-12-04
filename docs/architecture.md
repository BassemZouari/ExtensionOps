# Architecture and guarantees

ExtensionOps manages development deployments of unpacked MV3 extensions in an
Edge profile that is already in use. This page covers the components, the
state they own, the transaction model, and the evidence behind each
guarantee. [design-review.md](design-review.md) explains why it is built this
way.

## Responsibilities

| Layer | Responsibility | Modules |
| --- | --- | --- |
| **Core** | Stable identity and staging, the native reload channel, journaled activation with rollback and recovery, read-only diagnosis | `stage.py`, `transaction.py`, `bridge.py`, `lifecycle.py`, `channel_lock.py`, `windows_paths.py`, `application_policy.py`, `doctor.py`, `src/native-host/Host.cs`, `dev-reload.js` |
| Optional: agents | Local stdio MCP server with exact per-deployment grants | `mcp_adapter.py`, `migration_mcp.py` |
| Optional: test harness | Disposable headless Edge profiles over a CDP pipe, and restart-verified enrollment | `src/browsers/*.cjs` |
| Optional: release management | Side-by-side verified installation of ExtensionOps itself | `scripts/install-release.py`, `scripts/execution-leases.py`, `scripts/package-release.py`, `scripts/root-launcher.py`, `release_route.py` |
| Experimental | Cooperative application lifecycle hooks (prepare, resume, migration) | `application.py`, `migration*.py`, `forward_recovery.py` |
| Compatibility | Adoption of deployments created by the predecessor tool | `adoption_cli.py`, `handoff.py`, `legacy_guard.py`, `ownership.py`, `scripts/plan-legacy-migration.py` |

These stay outside ExtensionOps: building and testing the extension (use your
own build system), application-level health checks, browser UI automation,
CI, and publishing to an extension store.

The core consults the other layers in only three ways:

- When it lists or locks a deployment, it checks for an `adoption.json`
  marker (`ownership.record`).
- When it stages or rolls back, it reads an optional
  `extensionops-lifecycle.json` declaration (`application_policy.py`).
- It refuses to touch a deployment whose journal belongs to a migration.

All other adoption and migration code runs only for deployments that use
it. The native host and worker module also carry the experimental
application protocol. They never use it unless an application-lifecycle
command creates a request.

## How an update works

```
stage ──► deployments/LABEL/staging-<tx>/   (candidate, inert)
            transaction.json  phase=staged
activate ─► worker connected and running a known build?  ── no ─► unchanged ("staged", changed=false)
            │ yes
            ▼ phase=activating
            extension/ → previous/,  staging-<tx>/ → extension/
            request.json {nonce, boot, build, expires}  ─► Host.exe ─► worker: chrome.runtime.reload()
            new worker reports {boot ≠ old, ack = nonce, build = expected}?
              ├─ yes ─► phase=committing ─► previous/ archived to history/ ─► committed
              └─ no  ─► restore previous/ ─► reload old build and verify ─► rolled_back
                                            (no worker to verify) ─► rollback_pending
```

- **Identity.** On the first `stage`, Node generates an RSA key. The
  manifest `key` makes the extension ID `sha256(key)[:32]` mapped to `a`–`p`,
  so the ID never changes between builds. The label is pinned to its source
  directory. Using a different directory requires `--rebind-source`, which
  catches a mistyped label.
- **Staging.** `stage` copies the build and computes a tree digest over
  sorted paths and file hashes. It appends ` [Local Dev LABEL]` to the name
  and adds the key and the `nativeMessaging` and `storage` permissions. It
  wraps the service worker with an entry file that imports the original
  worker and `local-dev-reload.js`. After first enrollment, subsequent staging leaves the live artifact unchanged.
- **Native channel.** `bridge provision` writes `channels/ID/` (a copy of
  `Host.exe`, its config and a manifest whose `allowed_origins` is exactly
  this extension). It registers the manifest under
  `HKCU\Software\Microsoft\Edge\NativeMessagingHosts\org.extensionops.dev_reload.ID`.
  Provisioning refuses if that key already exists, so two state roots can't
  claim the same extension. Edge starts the host when the worker connects.
  The host holds `connected.lock` exclusively, writes a heartbeat to
  `status.json` every second, and delivers a request only to the worker
  whose boot ID it names, only before `expires`.
- **Verification.** A reload counts as verified only when a fresh worker
  (a different boot ID) reports the expected nonce and build. Matching the
  build without a fresh boot, or a fresh boot with the wrong build, doesn't
  count.

## State

All state lives under `EXTENSIONOPS_HOME` (default
`%LOCALAPPDATA%\ExtensionOps`), plus one registry key per enrolled extension.

```
deployments/LABEL/
  identity.json        {key, id, source}               stable identity, pinned source
  staged.json          metadata of the live artifact   build, artifact_sha256, ...
  extension/           the live artifact Edge loads
  staging-<tx>/        a staged candidate (until activation)
  previous/            the prior artifact, only during activation
  history/<tx>-previous|-rejected/   retained artifacts (not pruned)
  transaction.json     journal (absent when idle)
  deployment.lock      byte-range lock, released by the kernel on process death
channels/ID/           Host.exe, native-host.json, config.json, status.json,
                       request.json, last-request.json, connected.lock, ...
lifecycle/ID.json      journal for an interrupted provision or retire
edge-extension-profiles/   disposable profiles of the isolated test harness
```

**Locks.** Each deployment has a lock (`deployment.lock`), and each extension
ID has a Windows mutex (`Global\ExtensionOps.Channel.v1.ID`). Both are
released automatically when their process dies. They are always taken in
that order. Every mutation re-reads state under the locks. `deploy status`
takes the same locks, so it reports `Deployment busy` while an activation is
running.

## Transaction model

`transaction.json` moves through these phases:

`prepared → staged → activating → committing` (removed on commit), or
`→ rolling_back → rollback_pending → rollback_verified` (removed when done).

**Invariants**, each backed by tests:

| Invariant | Evidence |
| --- | --- |
| Staging never changes the live directory or the running worker | unit `test_stage_leaves_live_artifact_untouched`; real Edge `stage_leaves_live_artifact_and_worker` |
| A missing or unexpected worker leaves every file unchanged; the same candidate can be retried | unit `test_disconnected_activation_changes_nothing_then_retries`, `test_unexpected_running_build_changes_nothing`; real Edge `disconnected_activation_changed_nothing`, `retried_activation_verified` |
| A commit requires an exact runtime receipt (fresh boot, nonce, build) | unit `test_malformed_activation_receipt_rolls_back`; real Edge `verified_commit`, `broken_runtime_rejected` |
| Both sides of every rename are digest-verified first | unit `test_tampered_candidate_no_reload` and the transaction suite |
| An interruption at any phase can be resumed; recovery never replays a reload whose outcome is uncertain | unit `test_interrupted_swap_during_activation_rolls_back`, `test_interrupted_activation_rolls_back`, `test_offline_rollback_and_recover`, `test_channel_recovery` |
| Rolling back a never-activated candidate keeps the runtime untouched | unit `test_rollback_before_activation_keeps_runtime`; MCPorter fixture |
| Journals written by 0.2.0-rc.8 and earlier (swap at stage) still recover | unit `test_legacy_interrupted_prepare_recovery` |
| Locks are released when their owner dies | unit `test_kernel_lock_process_death`, `test_mutex_process_death_and_durable_request` |
| An installed release is entered only through its installer | unit `test_release_route`; e2e `release_integrity.py` |

**Crash model.** Each `rename` and each JSON replacement is atomic
(write-to-temp, `fsync`, then `os.replace`). Two renames together are not
atomic. That's why every step records its intent first and recovery accepts
any intermediate layout it can verify by digest. This protects against
process crashes and kills. It does not guarantee durability across a power
loss, and it doesn't protect against hostile edits by another process
running as the same user.

## Guarantees and their limits

ExtensionOps guarantees that:

- the extension ID is stable;
- a committed build was observed running as a freshly started worker;
- a failed activation restores the previous artifact and either verifies it
  or reports `rollback_pending`;
- interrupted commands are resumable, with no request replayed.

It does **not** guarantee:

- that your application works (run your own tests);
- that the extension's stored data is preserved or restored;
- that Edge keeps an unpacked extension enabled. Edge may disable developer
  extensions, for example if Developer mode is turned off;
- that a worker which crashed at start-up can be recovered without a manual
  reload;
- isolation from other programs running as the same Windows user.

## Levels of evidence

| Level | What it shows | Where |
| --- | --- | --- |
| Unit and failure injection | Logic, journals, crash points, locks, path safety | `tests/unit` (Windows; no browser) |
| Browser integration | Real headless Edge, real native messaging, real service worker reloads, browser restarts | `tests/e2e/*.py`, run in hosted Windows CI |
| Installed integration | The same suites through release archives built from the commit, plus the side-by-side installer | `--installed`, `--shared-state` variants |
| Application acceptance | The project's own tests against its deployed build | Outside ExtensionOps |
| Production qualification | Rehearsal on a copy of the live state, then a guarded switch with rollback | The operator's procedure ([operations.md](operations.md)) |

Isolated profiles are loaded through CDP `Extensions.loadUnpacked`, because a
headless test can't click *Load unpacked*. The personal-profile path uses
the same native channel and transaction code. Its one-time manual
*Load unpacked* step isn't automated or tested in CI.
