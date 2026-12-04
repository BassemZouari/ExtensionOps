# Independent review record

This is a development-stage review record, not a certification or complete penetration test.

## Installer review

A scoped independent AI-assisted source review found two concrete installer correctness defects: verification after publication could strand an invalid installed release, and a child could survive launcher termination after the installation lock was released. The fixes verify staging before publication and retain a durable execution marker after interrupted dispatch. Failure-injection and real process-termination regressions cover both cases. The marker requires explicit reconciliation; it does not automatically prove descendants have stopped.

## Native bridge review

An independent AI-assisted source review examined bridge.py, Host.cs and dev-reload.js under the cooperative local Windows account threat model. The agent had source-only context and no filesystem, terminal or tool permissions. It completed normally.

| Finding | Implemented correction | Regression |
| --- | --- | --- |
| An interrupted receipt/unlink sequence could downgrade a durable acknowledged outcome | Validate an exact matching historical receipt and finish unlink without overwriting the observed result | Receipt recovery after simulated interruption and disconnection; invalid receipt refusal |
| Generic permission denial could falsely indicate a live lease | Probe the native Windows sharing violation code through CreateFileW; unknown access failures are not connected status and block retirement | Simulated access-denied and sharing-violation results; actual native lease |
| Host ignored retirement marker after startup | Suppress dispatch during retirement while preserving the live host lease; recheck immediately before dispatch | Real framed native host test with retirement marker and expired request |
| Slow atomic publication restarted the wait timeout | Start the monotonic deadline before publication; retain bounded expiry reconciliation | Injected slow publication using a deterministic clock |

A recovered historical acknowledgement records a previously observed event, not current connectivity. The retirement marker is cooperative admission/dispatch coordination, not a guarantee that an already-dispatched message can be canceled. Native file and registry operations are not race-free against a hostile same-user process. Wall-clock changes can still affect expiry; the bounded monotonic wait does not claim a power-loss or distributed-time guarantee.

## Deployment transaction and registry lifecycle review

A further independent AI-assisted source review examined transaction.py and lifecycle.py with source-only context, no tools and no edit permissions. It completed normally and identified two crash/recovery defects:

| Finding | Correction | Regression |
| --- | --- | --- |
| A refused retirement could resume after interruption between marker removal and journal clearing | Persist a canceling phase before either cleanup operation; recovery of that phase preserves the exact registration | Fault injection before and after marker removal |
| Truthy nonboolean runtime receipts could advance a journal into a phase whose stricter completion check would always fail | Require an actual boolean true before persisting committing or rollback_verified | Inject integer 1 into activation and rollback receipts; verify recovery remains possible |

These fixes address cooperative operation and process interruption. They do not make registry and file updates atomic against other same-user processes.

## Isolated browser adapter review

An independent AI-assisted source-only review completed with no tools or edits. It identified three defects in the browser adapter and profile lease.

| Finding | Correction |
| --- | --- |
| Unchanged manifest version and enabled state could be mistaken for successful reload | Require a distinct observable service-worker target for the exact extension ID; report worker-target evidence separately from native runtime verification |
| Root process exit alone could release a profile lease while browser children still use the profile | Require graceful root exit and repeated Windows process inventory checks for profile-associated Edge processes; retain lease on abnormal or unconfirmed shutdown; acknowledge close only after lease release |
| A failed lock owner write could mask its error and strand an empty lock | Remove only the newly created empty lock; preserve partial ownership data and the original error |

Browser-process inventory uses a read-only local Windows query, not foreground UI. It detects exact profile path references and direct children, refuses unavailable or unknown process observations, and never returns unrelated browser command lines. It is a conservative observation, not Windows Job Object containment or exhaustive descendant proof. An abnormal exit may leave a lease requiring manual inspection. A new worker target is observable evidence of restart, not an application-level build acknowledgement; prefer the native bridge for runtime verification. Unobservable service-worker reloads are refused rather than claiming success.

## Remaining review

The scoped installer, native bridge, transaction, registry lifecycle and browser adapter reviews do not substitute for review of migration execution or the release supply chain. Disposable namespace cutover and rollback acceptance are documented separately. Live legacy migration, including application data preservation, remains unverified and is not authorized by a read-only assessment. No public release or live runtime cutover follows solely from this record.
