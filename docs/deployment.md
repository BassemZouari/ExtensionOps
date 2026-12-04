# Deployment

ExtensionOps uses a kernel-owned byte-range lock per deployment and a durable local transaction journal. It never opens a browser, sends GUI input, enables extensions, or refreshes personal tabs.

## Workflow

1. Build and test a reviewed extension with its existing build system.
2. Run `python extensionops.py stage my-dev --source ABSOLUTE_BUILD_DIRECTORY` to prepare the separate development copy. On the first stage, provision the native host (`bridge provision --id ID --confirm`) and load the printed path once with *Load unpacked* in `edge://extensions` (Developer mode on). For automated tests, use the [isolated harness](enrollment-guarantees.md) instead and send `{"action":"prepare-development"}` before loading. Confirm the connected build with `bridge status --id ID`.
3. Stage a subsequent build. The candidate is prepared in `staging-<tx>` beside the live copy and journaled as `staged`; nothing Edge can see changes until activation. Raw bridge and MCP reloads are refused for managed deployments; use the transaction interface. An identity is pinned to the source directory of its first stage to catch a mistaken label. To stage a build from a different reviewed directory (for example `dist/<version>/extension`), add `--rebind-source`; the extension ID, key, settings and enrollment are unchanged, and the result reports `source_rebound`. The new binding is recorded only after the candidate is durably journaled. Adopted identities are bound by their adoption record and refuse rebinding.
4. Run `python extensionops.py deploy activate my-dev --timeout 30`. Activation first checks that the worker is connected and running the live (or staged) build. If not, it returns `"state": "staged", "changed": false` without touching anything, and you can retry. Otherwise it swaps the candidate in, and a new worker must acknowledge the exact nonce and build. On success the previous artifact is archived under the deployment's history directory.
5. Check the project's functional tests. Runtime acknowledgement is not proof of application correctness.

For an unchanged committed artifact, run `python extensionops.py deploy reload my-dev --build EXACT_CURRENT_BUILD --timeout 30`. This CLI-only operation requires idle transaction and migration state, exact managed ownership, intact installed metadata and tree digest, and a connected worker on that build at dispatch. The existing nonce protocol verifies a fresh worker on the same build. It does not stage, archive, or change deployment metadata. A pending request must be observed with `deploy recover LABEL`; recovery never sends another reload. An outstanding request that expires reports `expired_uncertain` with a nonzero exit code. If the timed-out command already reconciled and removed its request, recovery reports `idle`; inspect `last-request.json` for the recorded uncertain outcome.

To revert a committed deployment that passes runtime verification but fails application acceptance, keep the previous reviewed build directory and run `stage LABEL --source PREVIOUS_BUILD --rebind-source`, then `deploy activate LABEL`. This is an ordinary verified update to the older bytes, not an application-data rollback.

## Recovery

Use `deploy status my-dev` to inspect the journal. `deploy recover my-dev` resumes an interrupted stage or commit; an interrupted activation defaults to rollback. `deploy rollback my-dev` discards a staged candidate (to `history/<tx>-rejected`, runtime unchanged) or completes the rollback of an interrupted activation. Journals written by 0.2.0-rc.8 and earlier, whose stage already swapped the live directory, are still recovered. The previous artifact and candidate are checked against their recorded tree digests before moving them.

If activation fails, the prior artifact is restored on disk and the rejected artifact retained for diagnosis. When the worker is still connected, the engine verifies a fresh reload of the old build or a distinct reconnected worker with the exact expected build and an advancing post-restore heartbeat. If the worker cannot reconnect, the journal stays in `rollback_pending` and the command returns a nonzero exit code. No browser or foreground fallback is attempted. Reload the extension in `edge://extensions` or restart the browser, then run recover again. Do not manually remove a pending journal to force another deployment.

The initial stage commits an artifact to disk, not a verified running deployment. Later activation commits only after runtime acknowledgement. A recovered committing journal represents a previously observed acknowledgement, not a guarantee that the worker is still connected now.

## Limitations

This is not a power-loss durability guarantee: directory moves are individually atomic, but the two moves are not a single atomic filesystem operation. An interrupted build before journal creation may leave an orphan staging directory. Legacy deployments without recorded artifact digests need explicit migration. History is retained without automatic deletion or pruning. Managed staging and transaction commands acquire the deployment lock before the extension-ID mutex. Raw reload is refused for managed deployment identities in the enrolled state root. Legacy lock directories are not automatically deleted. An interrupted request must be reconciled before further mutation. Automatic browser startup/reconnect and disabled-extension repair are not guaranteed. The deployment engine deliberately does not repair personal browser installations. The native host and development permissions remain development-only; do not distribute them in production extensions.

## Browser restart recovery

A clean isolated Edge profile can accept a CDP installation while Developer mode is off, but a later restart and reload can disable the unpacked extension with unsupportedDeveloperExtension. Prepare the dedicated development profile using the normal Developer mode control; the adapter checks exact visible control identity, refuses ambiguity or policy-disabled controls, and verifies the result. No private preference writes, policy overrides or personal-profile changes. The load command rejects an unprepared profile. See Microsoft's official sideloading instructions: https://learn.microsoft.com/en-us/microsoft-edge/extensions/getting-started/extension-sideloading. The transactional integration test verifies recovery (including explicit reinstall if necessary), reconnection and a subsequent committed update. It does not certify native enrollment persistence.

## Channel recovery

A Windows kernel mutex serializes repository channel lifecycle commands and managed deployments by exact extension ID, across processes and state roots. It is automatically released on process/thread death. Its name uses the Global namespace with the OS's default ACL; environments that deny access fail closed. This is not a security boundary against other same-user programs. The deployment lock is always acquired before the channel mutex; no command acquires these locks in reverse order.

After an interrupted standalone reload, run `bridge recover --id ID`. For managed artifacts run `deploy recover LABEL`. Recovery observes an outstanding request; it does not replay it:

- `pending`: no matching acknowledgement and the expiry window is still open; preserve the request and return nonzero.
- `acknowledged`: a connected worker with a distinct boot ID acknowledged the exact nonce, extension ID and expected build.
- `expired_uncertain`: no such acknowledgement was observed after expiry. Reconciliation succeeded, not necessarily the original reload. Inspect status before deciding on another operation.
- `idle`: no request remains.

The last observed reconciliation is written to last-request.json before removing the request. If a crash occurs between these writes, a valid receipt matching the entire outstanding request is retained and recovery finishes unlinking without re-observation. A historical acknowledgement does not prove current connectivity. The last receipt is not a permanent audit history. Expiry prevents new dispatch by the host; it cannot cancel a message already delivered to a worker. Runtime receipt and rollback verification remain mandatory. If a prior request is still pending, transaction recovery refuses to change artifacts. Interrupted activation conservatively rolls back after reconciliation instead of assuming candidate success.

## Registration and retirement recovery

The native-host lifecycle writes an exact extension-ID journal outside the channel directory before changing files or registry state. Provisioning records the intended binary digest, verifies the manifest and channel identity, and records its registering phase before publishing the registry value. Retirement records intent, blocks new native host admission, checks the actual connection lease, removes only the exact registry key, then deletes known channel files. It never terminates a connected worker. A fresh retirement refused due to a live lease records cancellation before removing its admission marker; recovery completes that cancellation without unregistering the host.

After an interrupted operation, run bridge recover-lifecycle --id ID --confirm with the exact authorized identity and original state root. This resumes the recorded operation rather than creating a new enrollment. It returns provisioned, retired, or idle. Reloads and other channel mutations refuse an unresolved lifecycle journal. An empty registry key can be resumed only with a prior registering intent; a pre-existing empty key is refused. Registry keys containing unexpected values or subkeys and unexpected channel files are preserved.

The lifecycle journal and per-extension mutex provide cooperative process-crash recovery, not a cross-resource atomic commit or protection from hostile same-user code. Unexpected temporary files left by abrupt termination, missing original host binaries, legacy interrupted markers without a journal, and conflicting registry edits require inspection. Existing native hosts need controlled disconnected migration before relying on the admission marker behavior. Existing installations are not migrated automatically.

## Windows path preflight

Python state, deployment and host binary paths use lexical local drive paths rather than resolving a potentially redirected ancestor first. Each existing ancestor is checked for reparse-point attributes; unsafe components, UNC/device paths, alternate data stream syntax, reserved names and multiply linked files are refused. A source artifact must be disjoint from the managed deployment root. Metadata is checked before reading or atomic replacement. Tests create real disposable junctions and hard links and verify the redirected files are not modified.

These checks are conservative preflight checks for cooperative local processes, not race-free filesystem confinement. Windows drive aliases (including mapped or substituted drives), short-name aliases, hostile same-user races, native host and Node adapter path validation are not covered by this change. Do not use redirected or network-backed state directories or untrusted artifacts.

## Enrollment guarantees

See [enrollment guarantees](enrollment-guarantees.md) for the explicit current-session CDP contract, read-only observed state and strict no-reinstall restart test. The ordinary `load` action does not guarantee durable enrollment. The separate `enroll-restart-verified` operation reports evidence of one tested restart only.
