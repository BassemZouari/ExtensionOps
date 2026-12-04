# Application lifecycle hooks (experimental)

**Status: experimental, frozen.** Most extensions don't need this. It is for an
extension whose update changes its stored-data format, where reloading and
rolling back code isn't safe. The extension must implement the cooperative
hooks described below. The interfaces may change, and no MCP mutation grant
is offered except the exact per-phase migration grants.

## Decision and evidence

The motivating case is an extension moving its authoritative state from a
`chrome.storage.local` value to an IndexedDB store. Its old code writes
asynchronously, and the new code requires a quiescent single-writer cutover.
A native reload nonce proves that a fresh worker is running the expected
build. It doesn't prove that storage has drained, that a migration completed
or that the application is healthy. Ordinary automatic rollback is unsafe
once the storage authority has changed.

Official references:

- https://developer.chrome.com/docs/extensions/reference/api/runtime/#method-reload — reload returns void; unpacked reload is treated as an update. No application drain guarantee is specified.
- https://developer.chrome.com/docs/extensions/reference/api/storage — storage operations are asynchronous and multiple extension contexts can access the API.
- https://developer.chrome.com/docs/extensions/develop/concepts/service-workers/lifecycle — worker lifecycle and unexpected termination require durable state.
- https://chromium.googlesource.com/chromium/src/+/42b022b36244f99067ec9a6aabbcb00d28c7beaf/extensions/browser/api/storage/storage_frontend.cc — StorageFrontend::RunWithStorage posts work to a backend task runner; SetWithValueStore applies the write before posting the result to the UI task runner. Worker death is not a cancellation contract for submitted storage work. This source does not prove ordering for every Edge version or that a legacy write completes after any particular new worker starts.
- https://developer.chrome.com/docs/extensions/reference/api/management/#method-setEnabled — user gesture and confirmation may be required.
- https://learn.microsoft.com/en-us/microsoft-edge/extensions/developer-guide/api-support — Edge supports management and runtime APIs.

| Approach | Decision |
| --- | --- |
| Native reload alone | Retain for ordinary reviewed compatible code; not an application drain or migration proof. |
| Cooperative hooks over native messaging | Preferred for future autonomous migration. Reuse exact native enrollment and worker identity. |
| Migration-aware journal and health acceptance | Required before publishing incompatible candidate bytes. Keep forward-compatible recovery separate from storage restoration. |
| Broadly privileged management extension | Not justified now: user gesture/confirmation, profile enrollment and broad permission; disable does not document an application-data drain. |
| Existing isolated lifecycle adapter | Useful for disposable tests; no authority over the personal profile. |
| External maintenance | Supported project-specific fallback for uncooperative versions; use reviewed runbook and explicitly coordinated user boundary. |
| Native namespace adoption | Independent prerequisite for this legacy enrollment; do not combine with an application format change. |

## Implemented interfaces and boundaries

An optional artifact file named extensionops-lifecycle.json contains exactly:

```json
{"schema":1,"storage_format":"example-v1","activation":"ordinary"}
```

Use activation "migration" to declare an incompatible or maintenance-dependent update. Ordinary staging refuses that declaration before any installed artifact rename or transaction publication. It also refuses missing or different format declarations if the predecessor declared a format. An undeclared-to-declared ordinary update is a reviewed forward compatibility assertion, not verified by the framework. Automatic/explicit rollback to an undeclared predecessor from a declared artifact is refused. Old undeclared-to-undeclared ordinary behavior remains unchanged; unknown capabilities are not a guarantee. Both artifact declaration and code are included in build/tree digests. Malformed declarations fail closed. There is no override flag for ordinary migration.

The newly compiled native host advertises application_protocol=1 in status. Existing installed hosts are not silently upgraded and do not have this capability. The worker wrapper remains compatible with the old four-field hello; the extended host accepts framed responses only to matching application requests. No arbitrary script, URL or shell command is sent. The optional app registers globalThis.extensionOpsLifecycle with version:1 and prepare/resume functions **before the wrapper runs**. Each receives a frozen object with transactionId and expires (epoch seconds), and returns true only on completion. The application must ensure all mutation contexts respect admission; a hook return is a cooperative claim, not independent proof.

Local CLI (development candidate, no live invocation):

```powershell
python extensionops.py application prepare LABEL --transaction-id TX32 --build BUILD64 --timeout 30
python extensionops.py application observe LABEL --transaction-id TX32 --build BUILD64
python extensionops.py application resume LABEL --transaction-id TX32 --build BUILD64
python extensionops.py application observe LABEL --transaction-id TX32 --build BUILD64
python extensionops.py application resume LABEL --transaction-id TX32 --build BUILD64
```

Use a fresh lowercase 32-hex transaction ID and exact 64-hex build from the reviewed current managed artifact. Prepare dispatch is not success. Observe must report prepared and application_quiescence_claimed=true for the same connected boot/build/ID, operation, transaction and nonce. A retained request fences ordinary staging, reload and retirement; it also prevents shared-state release selection. An expired, disconnected or mismatched receipt is not current evidence; a completed preparation receipt may remain valid after its dispatch deadline while the same worker stays connected and the app remains gated. Explicit resume requests a bounded application-side resumption. On observing resumed, the second explicit resume clears the exact retained request. Unsupported prepare can be explicitly cleared without invoking a resume hook, because no prepare hook was invoked. Unsupported or failed resume after possible preparation must not be cleared automatically. Requests are not automatically retried; reconnect can redeliver the same nonce, so hooks must be idempotent and durable. Timeout never implicitly resumes admission.

The prepare/resume protocol is a prototype with actual Edge acceptance, not a migration activation protocol. Ordinary staging stays blocked during preparation. Do not manually delete the mailbox to bypass the fence. No MCP mutation grant is exposed for this prototype; use the exact local CLI only in reviewed disposable tasks.

## Application integration contract (illustrative)

Use a single admission gate for every mutating operation, not just the storage save function. Register listeners synchronously, then route events through a startup guard that reads the durable maintenance token before allowing any operation. Reject/defer new mutating events while closed. Track admitted operations until their awaited storage promises and relevant side effects settle. A prepare hook must close admission synchronously, persist the exact token, wait for every admitted operation to finish, verify the resulting application state and report true only if all writers participate. A restarted worker must honor the token before admitting work. Resume must validate the token, reconcile any unfinished work, clear it durably and then reopen admission. Do not use a timer alone to infer quiescence. The reference fixture in tests/e2e/application_preparation.py shows this for a single service worker; it is not a drop-in gate for multiple trusted contexts or arbitrary extensions. Real implementation must handle interrupted writes and failure/abort explicitly.

## Acceptance

Run:
```powershell
python -m unittest discover -s tests/unit -q
python tests/e2e/application_preparation.py
python tests/e2e/native_reload.py
```

Compile the native host first using the existing build script. The disposable browser fixture issues real chrome.storage.local operations with an intentionally outstanding asynchronous mutation and newly arriving events. It verifies receipt binding, admission rejection, drain completion, unchanged installed artifact under the fence, explicit cancellation/resume, and refusal of declared incompatible migration before publication. It does not perform an actual IndexedDB migration or prove crash consistency for a non-cooperating application.

## Deferred migration publication (internal primitive)

`stage.stage(label, source, migration_transaction=tid)` constructs the reviewed candidate in a separate staging directory under the existing workspace. It requires an existing verified managed deployment, declared predecessor format, declared incompatible migration candidate, and the exact currently connected worker's preparation receipt. It does not change the installed path. The returned candidate metadata includes its wrapped artifact digest. Ordinary staging remains unchanged. No CLI or MCP mutation is exposed for migration publication in this revision.

The internal `migration.publish(label, tid, expected_digest)` acquires the deployment and channel locks, verifies the exact journal binding and rechecks the preparation evidence before publication. A schema-2 transaction journal retains the old/new artifact identities, format declarations, candidate path, and complete preparation request/receipt. It records `publishing` before any rename. The existing ordinary transaction reader refuses schema 2, so ordinary activate, recover, rollback, staging and application resumption cannot accidentally cross the migration boundary. The existing bridge retirement and shared-state selection guards also reject a retained transaction. Keep the application maintenance request intact. No ordinary rollback is permitted once publication is attempted, even when it is not known whether the new worker has started.

If publication is interrupted between moving the previous artifact and moving the candidate, the original workspace may temporarily lack an installed extension directory. Exact current preparation proof is required to resume publication; a disconnected/restarted old worker is an explicit unresolved state, not permission to guess. If the candidate is already at the installed path, exact artifact digests permit metadata reconciliation without claiming runtime or application success. The original bytes remain in `previous`. A published result always reports `runtime_verified: false`. This publication primitive does not expose cancellation, commit or compatible forward recovery. The separate runtime primitive below supplies native activation and cooperative health observation. Do not clear the schema-2 journal or application fence to force ordinary operations. A future coordinated activation must resolve these states and independently prove application health before finalizing the transaction.

`python tests/e2e/application_preparation.py --publish` verifies the deferred boundary, real IndexedDB import of a synthetic legacy counter and exact maintenance token, refusal of ordinary recovery/rollback, and cleanup in a disposable Edge profile. The updated test uses the internal native activation protocol instead of an isolated adapter reload. Tests inject rename interruption both before candidate publication and after candidate publication but before metadata completion; recovery verifies the exact bytes. No real application state or personal browser profile is used.

## Native migration activation and health (internal)

After exact deferred publication, `migration_runtime.execute(action, label, tid, digest, timeout)` supports activate, observe and health. The host challenges the running wrapper after its unchanged four-field hello, so old wrappers can ignore the challenge and old hosts can ignore the new feature entirely. Status advertises `migration_protocol: 1` only after a matching response, and the specific migration_activate/migration_health capability only when the corresponding application hook exists. Missing capabilities are refused before recording dispatch intent. The currently connected original worker must still have the exact verified preparation receipt. Its optional lifecycle `activate` hook must confirm the persisted transaction token and drained admission gate before the wrapper saves the activation nonce and calls runtime.reload. The candidate is already published; an unexpected restart before this step can execute it, so lack of exact acknowledgement is not permission to roll back. The wrapper remains compatible with older ordinary reload hosts.

The workspace `migration-runtime.json` records intent before replacing the application mailbox. Activation dispatch does not prove reload, and a new worker without the exact nonce/build is not accepted. Observation requires the enrolled receiving worker, exact candidate build, different boot and activation nonce. A persisted replacement receipt is historical; subsequent health requires that exact worker still connected. Health dispatch uses a fresh nonce and calls the candidate's `extensionOpsLifecycle.health` hook. A true return produces a separate bounded receipt for that transaction, boot and build. The caller must design and review the hook to verify actual authoritative state; this cooperative claim is not arbitrary application correctness or notification delivery. No arbitrary code execution or browser management permissions are introduced. The native host uses separate JSON serializers for concurrent reader/writer operations.

Both activation and health dispatch are recorded before mailbox replacement. An interruption in that window is ambiguous and retained; observe never republishes the mailbox or repeats the mutation. Unsupported, failed, stale, timed-out or disconnected health evidence does not satisfy acceptance. The runtime observation primitive has no automatic retry or fallback: a healthy result retains the schema-2 migration journal, previous artifact and application maintenance fence until the separate explicit finalization protocol runs. A restarted worker does not inherit current health proof. Same-nonce delivery after a native port reconnect is possible, so application hooks must be idempotent. This is an internal primitive, not a production CLI or MCP migration interface.

The real Edge fixture `python tests/e2e/application_preparation.py --publish` now requires the native activation acknowledgement, an actual IndexedDB import, independent loopback observation of expected stored counter/token, a health hook that reopens IndexedDB, and rejection of activation replay. `--publish --fail-health` uses a deliberately rejecting health hook after the actual import; it verifies the unresolved intent and maintained fence rather than legacy restoration. Unit tests inject interrupted activation/health mailbox publication, wrong nonce, stale worker, old protocol and failed health. Test-only cleanup removes the stopped disposable fixture; it is not a production detachment or migration finalization mechanism.

## Explicit migration resumption and finalization (internal)

`migration_finalize.execute(action, label, tid, digest, timeout)` supports resume, observe and commit. The exact published candidate, managed enrollment, current replacement boot/build, matching persisted health receipt and advertised resume hook are prerequisites for the explicit resume request. The native capability response remains compatible with the previous two-hook response; a missing resume capability is refused before dispatch. The application's resume hook must persist the new storage authority and clear its maintenance state only after validating the transaction. It must be idempotent across same-nonce delivery and must never reinitialize legacy data on subsequent starts.

The permanent `history/TID-migration.json` record binds the full migration, activation and health evidence to the resume nonce before replacing the mailbox. If interrupted before publication, observe does not resend. Failed, unsupported, foreign or stale resume receipts retain both fences. Only an exact current resumed receipt can advance the record to resumed. Explicit commit can then reconcile disk-only cleanup using that historical evidence even if the worker disconnects; this does not establish current health. It verifies and moves the exact previous artifact to `history/TID-migration-legacy`, sets previous_retained=false, removes the matching runtime journal and resume mailbox, persists committed evidence and removes the schema-2 transaction journal **last**. Interruption at any cleanup step leaves ordinary operations blocked until reconciliation. Completed history is retained, not replayed.

The migrated artifact declaration is left intact to preserve its exact verified bytes. Ordinary staging accepts a subsequent ordinary declaration with the same storage format and rejects a different or missing format. A migrated artifact with activation=migration is conservatively not accepted as an ordinary rollback target; a separate reviewed compatible fallback is still needed. This is not a general storage restoration operation. These phases are exposed through the experimental CLI and exact scoped MCP grants described below; unknown outcomes require explicit recovery rather than guessing. The history record is trusted local evidence in the cooperative account model, not a signature or hostile-user security boundary.

The successful synthetic Edge fixture now performs the native migration, exact health observation, explicit resume with an idempotent indexed increment, commit, and a subsequent same-format ordinary deployment that independently reads the updated indexed value. Negative health still retains the maintenance and migration fences. Unit tests inject interrupted resume dispatch, failed/foreign receipt, interrupted archive/metadata cleanup and interruption before the last journal unlink. It is synthetic evidence, not acceptance of a real application's migration.

## Explicit compatible forward recovery (internal)

A single reviewed fallback is supported after the original published candidate has produced an exact negative health receipt and its current worker remains connected, advertises the activation hook, and can cooperatively confirm the maintenance boundary. The caller supplies the same reviewed deployment source path (updated to the fallback build) to `stage.stage(label, source, forward_transaction=tid)`. The fallback must declare activation=ordinary with the exact target storage format, and its build must differ from both the failed candidate and legacy build. Neither a missing declaration nor a legacy-format artifact is accepted. The returned digest pins the actual wrapped candidate, not merely a source version. A storage declaration is a reviewed application claim, not a schema verifier.

`forward_recovery.publish(label, tid, digest)` persists intent before moving the failed candidate to `history/TID-migration-failed` and publishing the fallback at the same installed path. The legacy artifact remains in `previous`. The complete original migration, rejected health receipt and runtime journal are retained in `history/TID-forward.json`. Exact digest checks and current failed-worker evidence gate publication; interrupted publication can reconcile already-published bytes without claiming runtime success. The original migration journal remains a schema-2 fence throughout. The replacement journal binds the failed candidate as the native activation sender; the existing activation, health, resume and commit protocol then verifies the fallback independently. Successful finalization archives the original legacy artifact as well. No automatic fallback selection, retries, legacy restoration or data checkpoint restoration occur.

This is deliberately bounded to one fallback from a connected cooperating worker with a verified negative health receipt. A missing or uncertain receipt, crashed/disconnected worker, incompatible fallback, lost maintenance boundary, or failed fallback remains fenced. A repeated attempt or arbitrary offline repair is not implemented. The application must implement a safe same-format activation hook and an authoritative recovery startup path that does not re-import legacy data. An ordinary same-format declaration does not itself prove those properties. Review the exact fallback bytes before publication. These primitives are exposed through the experimental CLI/MCP interface below; synthetic fixture coverage does not qualify a real application migration.

The isolated fixture `python tests/e2e/application_preparation.py --publish --fail-health --recover` creates an indexed value deliberately distinct from the original legacy counter, rejects the original candidate health, publishes a compatible fallback, uses native activation and independently observes that value, verifies health, resumes with an indexed increment, commits, and performs a subsequent ordinary update. It verifies both archived artifacts and complete disposable cleanup. Four targeted tests cover format refusal, exact sender/digest binding, interrupted rename with stale worker, and interruption after removing the old runtime journal. This is synthetic evidence, not qualification of a real application.

## Local application migration CLI

`python extensionops.py migration --help` exposes the verified phase primitives through a single local interface. Each invocation requires `--id ID --transaction-id TX32` in addition to the deployment label. Use a fresh exact transaction ID. `prepare` and `cancel-preparation` require `--build BUILD64`; `defer` and `fallback-defer` require the reviewed absolute `--source` path; all candidate operations require `--digest SHA256` from the deferred result. Dispatch results are not application acceptance. `status` reads phase records and the currently observed mailbox without advancing evidence (it acquires ordinary coordination locks); `observe-runtime` and `observe-resume` explicitly persist exact acknowledgement evidence. Status after successful commit reports historical evidence, not a claim of current application health. No command automatically advances to another phase or repeats uncertain dispatch. Cancellation is only supported before a retained migration transaction exists. Ambiguous outcomes must be inspected and left fenced rather than manually clearing journals.

Example phase sequence (each call requires the exact label, ID and transaction arguments): prepare, status until prepared, defer, review returned digest, publish, activate, observe-runtime until verified, health, observe-runtime until healthy, resume, observe-resume until resumed, commit, status. On exact rejected health, explicitly review the target-format fallback and use fallback-defer, review its new digest, fallback-publish, then repeat activation/health/resume/commit with that new digest. Never use the old digest to address the fallback. A connected cooperating sender is required; no offline repair or automatic retry. All calls validate identity under domain locks; the native application receipts tolerate brief Windows replacement sharing conflicts with bounded read-only retries, not dispatch retries.

Installed invocation: `python -B ROOT\extensionops.py migration ...`. Fresh shared-state roots now require runtime contract 3 (installation marker schema 4), which prevents older releases from ignoring the application maintenance mailbox and schema-2 migration records. Existing older roots remain bound to their own compatible packages; no implicit conversion or native host upgrade is performed. A fresh compatible native host and application hooks are required. Direct local CLI execution assumes a trusted operator with existing local execution permissions. Scoped MCP access is available through explicitly granted phases (see below). A real application's migration still needs its own acceptance tests and a deliberate cutover.

Acceptance: `python tests/e2e/application_preparation.py --publish --migration-cli` and `python tests/e2e/application_preparation.py --publish --fail-health --recover --migration-cli`. These exercise the actual CLI as separate processes, including status and explicit receipt advancement. Tests use disposable identities, not personal browser profiles.

## Task-scoped migration MCP

The local stdio adapter exposes `dev_migration_status` only with `--allow-migration-read LABEL:ID:TX32`. An independent `--allow-migration-step` JSON argument grants exactly one phase, label, extension ID, transaction ID, and the required build, source or candidate digest. Example grant (illustrative identifiers):

```json
{"deployment":"fixture","id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","transaction_id":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","action":"publish","digest":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"}
```

Pass each grant as one process argument in a task-local MCPorter configuration. The corresponding tool is `dev_migration_publish`; its required arguments are deployment, transaction_id, and digest. The ID comes from the immutable server grant, not caller input. `status` is the only read-only migration tool; observation of runtime or resumption persists evidence and requires a separate phase grant. Source grants bind the absolute reviewed source path, not the mutable contents; publication requires an independently reviewed exact wrapped candidate digest. The adapter rejects conflicting grants for the same identity/label, duplicates, and overlapping ordinary/standalone grants. Each mutation uses the domain default timeout and reuses the CLI implementation. No wildcard grants, filesystem or terminal tool, global MCP config changes, remote service, or automatic next-phase execution are introduced. A successful MCP call may contain an uncertain/rejected application state; inspect the structured result before authorizing the next phase.

For the actual MCPorter browser fixture, run `python tests/e2e/application_preparation.py --publish --fail-health --recover --migration-mcp PATH_TO_MCPORTER_CLI_JS`. The fixture constructs a fresh task-local configuration for each exact phase, independently binds the returned candidate digest, and exercises the recovery lifecycle in a disposable Edge profile. Scope enforcement is also tested without a browser. Qualifying a real application and its live cutover are separate steps.

## Explicit pre-health runtime rebind

An already verified activation can become stale when the replacement worker
restarts before health intent. Use the explicit migration phase
`rebind-runtime` with the exact deployment label, ID, transaction ID, and
published artifact digest. It is also available through a separate exact
task-scoped MCP phase grant; observe-runtime does not implicitly rebind.

The operation requires a published migration, runtime_verified phase, unchanged
expired activation mailbox, exact published and predecessor artifact digests,
and a current connected candidate with the original activation acknowledgement,
a different boot, and negotiated health/resume capabilities. It archives the
previous runtime record under the old boot, rechecks the current worker and
atomically replaces only the runtime evidence. It never writes the mailbox,
replays activation, claims application health, restores old bytes or clears
the maintenance fence. An interrupted journal write can be retried only if
the historical record still exactly matches. Health must be explicitly
dispatched and independently verified against the new boot before resume.

This intentionally does not repair an unobserved activation, a health or
resume intent, missing acknowledgement, corrupted data, or disconnected
candidate. Historical activation acknowledgement is lineage evidence within
the cooperative trusted-local model, not cryptographic proof of application
correctness. A distinct fresh application health receipt remains mandatory.
