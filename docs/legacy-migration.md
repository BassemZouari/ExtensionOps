# Legacy adoption (compatibility)

**Status: compatibility only, frozen.** New users don't need this. It
exists for deployments created by the single-workstation predecessor of
ExtensionOps, which used a different native host namespace. One adopted
deployment still depends on it; it will be removed once that deployment is
re-enrolled from a normal state root.

The predecessor bridge uses the native host prefix local.agents.dev_reload; the repository runtime uses org.extensionops.dev_reload. Copying the old deployment directory into the new version state is not a migration: its existing worker still connects to the old host, and its browser installation still references the original artifact directory.

Use the read-only planner from a reviewed checkout:

```powershell
python scripts/plan-legacy-migration.py --legacy-root ABSOLUTE_LEGACY_ROOT --deployment LABEL
```

The planner checks the development identity derived from the public key, exact registry value and manifest, wrapper host/build constants, staged artifact digest, source availability, outstanding legacy operations, connection lease and retained previous artifact. It reports blockers, not authorization or a stable snapshot. Legacy callers do not cooperate with the new mutex, and a read-only observation is not an exclusive lease. All plans require explicit cutover coordination.

## Migration options

Prefer a side-by-side validation with a new development identity and a disposable browser profile. Do not move, replace, disable or reload an active personal deployment for testing. Identity-preserving migration needs a separately verified protocol: quiesce legacy callers, reconcile any retained previous artifact, verify backups of the deployed tree and metadata, enroll the new exact host, preserve the identity and decide how the browser will load the updated worker, verify application functionality and rollback, and retire the old registration only after verified cutover. A changed artifact path may require coordinated browser intervention. Never edit personal profile preferences or force a foreground fallback.

A live legacy enrollment and an installed new release can coexist as long as they do not independently manipulate the same extension or state. The planner makes no filesystem writes, registry writes, browser requests or native reload requests. It deliberately never returns cutover_ready=true. Migration is not executed by the planner. Disposable migration and rollback are tested separately; live cutover remains unverified.
## Disposable acceptance

Run `python tests/e2e/legacy_migration.py` after building the native host. CI uses a freshly generated extension key and the current host binary registered under the legacy namespace. A local test can instead supply `--legacy-host` and `--legacy-template` with explicitly reviewed original legacy executable and wrapper-template paths. Inputs are read-only; the test copies the binary into its disposable channel and renders the wrapper for the fresh identity. No live legacy identity, channel, profile or artifact is used.

The test prepares a new managed artifact from the same reviewed source and public key, retains the old artifact and registration, removes and loads the candidate in an explicitly owned headless browser profile, verifies the new host connection, performs a subsequent transactional update, then rolls back by removing the candidate and loading the original artifact. Both registrations and all disposable state are removed after verified shutdown. If shutdown or ownership cannot be verified, the test retains evidence rather than deleting uncertain state.

Important: remove/load may erase extension-local browser storage. The test proves extension identity, reviewed artifact integrity, native connection, subsequent deployment and rollback, not browser storage or application-level data continuity. A live migration requires quiescing callers, reconciling the previous artifact, verified application-specific state preservation and explicitly coordinated browser cutover. Do not apply the disposable test procedure directly to a live extension.
## In-place native handoff with synthetic storage continuity

The alternative fixture `python tests/e2e/legacy_migration.py --in-place` keeps the same installed extension ID and absolute artifact path. It provisions a second native host in a separate disposable channel root, replaces only the development bridge wrapper and requests reload through the currently connected host. The sender cannot see the new namespace, so its bounded request ends with an expired_uncertain receipt. The fixture independently checks the receiving host for the exact request nonce, expected build, distinct worker boot and live lease. It never retries the uncertain request. The reverse handoff restores the original wrapper bytes and checks the opposite host using the same method.

A one-time loopback fixture seeds synthetic nested settings in chrome.storage.local. Each worker reports the observed settings and persisted reload acknowledgement independently of the native host. The seed cannot be requested a second time; the test checks exact settings and seed count after migration and rollback. It proves continuity for this fixture without uninstalling/reinstalling or changing the installed path. Both representative and copied legacy host/template inputs are supported. It uses no personal profile, real application settings or persistent service.

This is feasibility evidence, not a migration command. A production procedure still needs a durable cross-host handoff journal, verified backup/restore, caller quiescence, correct adoption of the existing artifact path into managed deployment metadata, reconciliation of retained legacy builds, exact real application functional checks and explicit live cutover authorization. The native reload timeout alone cannot establish migration success. Do not edit the active wrapper or apply the fixture procedure to a real installation before those gates pass.

## Durable native handoff core

`src/extensionops/handoff.py` is an internal protocol primitive, not a production migration CLI. With the deployment lock, extension-ID mutex and all legacy callers quiesced, its caller validates both exact registry enrollments, binds the journal to the legacy artifact path, captures original/candidate wrapper bytes and full artifact digests, and persists the exact nonce, sending boot and expiry before altering the wrapper or publishing a request. Recovery never publishes or replays a request. An interruption before publication retains an uncertain intent; only exact receiving-host acknowledgement evidence can resolve it. The sender must be disconnected and the request expired before a receiving receipt is recorded and sender cleanup proceeds. Historical receiving evidence is not a claim of current connectivity or application health.

The disposable in-place test uses the same core for forward and reverse handoffs and injects an interruption between recording verified receiving evidence and clearing the sender request. Unit tests exercise interrupted wrapper replacement, interrupted publication, incorrect nonce, live sender, changed artifact, foreign request and path-binding refusal. The caller verifies application settings independently. No live deployment adoption, caller quiescence implementation, automatic uncertain rollback, or retirement of a legacy enrollment is provided by this primitive. Both native registrations remain intact until the disposable test removes them. Do not run it against a live artifact without the remaining migration orchestration and acceptance gates.

## Existing workspace adoption (internal)

`ownership.adopt` publishes a pending record in the new runtime deployment inventory after a verified forward handoff, exact current receiver acknowledgement, sender disconnection and request reconciliation. It binds the existing legacy workspace directory identity, extension identity and source, metadata and handoff digest. A pending record blocks stage/deploy and standalone reload; retry the same verified handoff to finish metadata publication. Ready records resolve to the original workspace, without junctions or relocating the installed artifact. The normal transaction engine stages and renames candidates within that workspace; the new runtime retains native channel ownership. The installer refuses version selection while an adopted workspace has pending adoption, previous artifact or transaction evidence. New shared-state roots use contract 2 (installation marker schema 3), so older launchers cannot ignore external workspace references. The earlier contract remains supported for its own compatible releases only.

The `--in-place --adopt` disposable fixture verifies subsequent native transactional update at the original installed path and synthetic storage continuity. The internal primitive refuses retained `previous` or transaction state, requires caller-held locks and legacy caller quiescence, and is not a complete production migration command. Legacy writers do not honor the new ownership record. The legacy root must remain in place; no automated retirement, detachment, or rollback to legacy after a subsequent managed update is implemented. Application functional verification and production caller coordination remain separate gates.

## Cooperative legacy caller barrier (internal prototype)

The original legacy stage and reload commands acquire exclusive command.lock directories; retirement checks both the channel lock and pending request. The new `legacy_guard.Guard` primitive creates those exact directories with a durable, token-bound acquisition journal outside the legacy root. It does not stop or reload the worker. A partial acquisition or ambiguous lock is retained; explicit release is allowed only before new enrollment or managed ownership, and never deletes a foreign owner record. Legacy read-only status remains available. The actual copied legacy CLI acceptance (`python tests/e2e/legacy_caller_guard.py --legacy-root <reviewed legacy root>`) uses a disposable identity and confirms blocked stage/reload/retire, unchanged artifact, explicit release and normal post-release stage/retirement. It does not run against the live identity.

The legacy retirement implementation does not acquire its own lock before the entire retirement sequence, and direct filesystem writers do not honor these locks. An orchestrator must exclude already-running retirement and direct writers before acquiring the barrier. Guarded handoff, adoption and later managed updates now accept only the exact migration-owned barrier, verified against the token-bound journal under the new runtime. Both legacy locks remain in place. An adopted workspace refuses ordinary operations if its barrier is missing or replaced. The barrier is not yet a production cutover mechanism. Interrupted adoption directory publication now stages its record outside the deployment inventory; orphan preparations retain evidence without poisoning deployment discovery.

## Guarded migration acceptance

The internal guarded migration fixture (`python tests/e2e/legacy_migration.py --in-place --adopt --guarded`) holds the legacy barrier through native handoff, adoption and a subsequent managed deployment. The actual legacy binary and template can also be supplied. `Guard.preserve_previous()` records the exact retained artifact digest before moving `previous` to a token-bound archive in the original workspace; recovery accepts only matching archived bytes. This preserves historical evidence, not a proven rollback build. Pending migration guards block shared-runtime release selection. Ready adoption records bind the guard and require its continuing validity. Installed adoption requires a frozen guard. Earlier unguarded standalone fixtures remain available for testing the lower-level primitives.

No production migration CLI is provided. The outer orchestrator still needs to coordinate all writers (including retirement already in progress), prevent competing new-host operations before adoption, verify actual application behavior, and provide explicit reverse migration and legacy retirement. The fixture's post-test disposal of its own adoption record is not a supported live detachment operation. In particular the old channel and its barrier must remain intact until a separately qualified retirement protocol exists.

## Installed explicit adoption phases

The development adoption command is available through the selected contract-3
shared-state installation. The existing per-version installation is not
converted. A receiving runtime can be empty or contain independent committed
local deployments, subject to the inventory checks described below. For example, with exact
reviewed input operands:

    python scripts/install-release.py --root OWNED_SHARED_ROOT run adoption status LABEL --id ID --transaction-id TID --legacy-root LEGACY_ROOT --source EXACT_SOURCE --build SOURCE_SHA256 --digest WRAPPED_PREDECESSOR_SHA256

Use the same operands for every subsequent explicit phase. Mutating phases
require --confirm-quiesced; this records the caller's assertion, not proof
of writer quiescence. Do not execute against a real deployment before
coordinated maintenance, cold scoped backup and separate authorization.

- freeze: verify exact predecessor/source digests, namespace and identity,
  pin workspace identity, metadata, previous artifact and receiving host
  binary, persist plan, acquire and verify legacy guard. An interrupted
  partial guard remains retained; no automatic removal.
- archive: preserve only the originally pinned previous artifact, using
  the existing durable archive primitive. Repeated exact calls reconcile
  the prior archive; changed retained data is refused before rename.
- provision: persist intent, use the existing native provisioning lifecycle;
  repeated calls reconcile only matching provisioning evidence or the exact
  already provisioned endpoint. Reject foreign enrollment/host.
- dispatch: issue one cross-namespace request using the reviewed wrapper.
  A recorded handoff intent always blocks a second dispatch.
- observe: observe exact receiving nonce and distinct boot, wait for
  sender disconnection/expiry, reconcile sender mailbox only with verified
  evidence. No request replay or implicit handoff.
- adopt: requires separately verified handoff and current receiving
  acknowledgement; publish existing workspace ownership. It never claims
  application health. A repeated exact historical adoption reports the
  committed phase without changing current application data.
- abort: explicit only before any receiving provisioning/handoff or
  ownership; release only the verified guard. Archived history stays
  retained. Partial or unrecorded guard evidence requires inspection.

The selected installer publishes an exclusive adoption execution lease;
the CLI verifies the active selected release and held lease. Other installed
commands are refused while the lease is active or the plan is pending.
Pending guard evidence blocks release selection. This is a cooperative
boundary, not a sandbox against hostile same-user programs or older
launchers invoked directly. Use only the selected reviewed launcher and
exclude competing direct writers/old retirement before freezing. An
interrupted installer execution record may itself require reconciliation.

The exact committed installed rehearsal at 8e4ee0d passed 44 checks:

    python -B tests/e2e/legacy_migration.py --in-place --adopt --guarded --installed-adoption --legacy-host REVIEWED_OLD_HOST --legacy-template REVIEWED_OLD_TEMPLATE

The test created a fresh shared-state contract-3 installation from an exact
committed source archive, and exercised the actual copied legacy host and
template, not the live registration. Native handoff, identity/path/settings,
explicit refusal of duplicate dispatch, premature adoption, post-enrollment
abort, pending ordinary operation and release selection, retained archive,
and subsequent installed ordinary update all passed. Both registrations and
the isolated profile were removed; 487 foreground samples contained zero
transitions. The first run failed before installation at package version
validation because of unsupported prerelease syntax; the corrected run passed.
The native handoff/application test here uses synthetic settings, not a
real predecessor deployment. Old namespace retirement and arbitrary
interrupted phase recovery are not implemented.

## Receiving-runtime coexistence

The installed adoption lease still excludes ordinary installed operations and
all other retained migration folders. An already committed local sibling may
remain enrolled and connected if its label, extension ID, key, wrapped
artifact, metadata and exact native registration are independently validated.
Unbound channels, duplicate identities/labels, other adopted workspaces,
pending deployment/lifecycle/application/native requests, retained previous
artifacts and connected wrong-build workers are refused. No sibling state is
mutated by adoption admission. The guard still applies only to the target
legacy writer; this does not certify application quiescence.

Run the synthetic two-identity acceptance in a disposable installation:

    python -B tests/e2e/legacy_migration.py --in-place --adopt --guarded --installed-adoption --coexistence

It checks that one sibling remains enrolled and connected during adoption and
that later transactions target only their respective identities. This does not
qualify any actual personal-profile application or enroll a live extension.
