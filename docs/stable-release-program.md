# Stable release program

Status: proposed engineering contract, not a current stability claim. Baseline: public v0.2.2-preview.1 (`d908795f42465230af29a60862923a84d835ca36`). The roadmap is gate-driven; no calendar date or version number establishes stability.

## Releases before 1.0

Regular 0.x releases (from v0.3.0) are not previews, but they are not the 1.0 commitment either. Each one requires:

- green hosted Windows CI, including real headless Edge, on the exact release commit;
- a byte-identical rebuild of the source archive;
- unit and disposable browser acceptance from the extracted archive;
- a qualified installed upgrade from, and rollback to, the previous public release, with a live deployment and with repair records present, checked by `status` and `doctor`;
- a full-history secret scan;
- a review of the release changes by a reviewer who did not author them, with its scope stated in the release notes (this is not the 1.0 independent security review);
- release notes that list open gates and known refusals;
- after publication, downloaded assets whose digest matches the rebuilt archive and whose manifest commit equals the tag target and the CI-tested commit.

Hold the release if any gate before publication fails. If the post-publication check fails, mark the release as a pre-release, state the failure in its notes and publish a corrected patch release; never replace assets under an existing tag. Pre-1.0 compatibility follows the [README versioning policy](../README.md#versioning-and-support). The evidence gates below remain open until met; a 0.x release does not claim them.

## Scope and compatibility contract

| Tier | Scope | Target for 1.0 |
| --- | --- | --- |
| Stable core | `stage`, `deploy activate/reload/status/rollback/recover`, `bridge provision/status/retire/recover`, read-only `doctor`; native worker reload protocol | Exact identity, artifact and runtime receipts; recoverable process interruption |
| Stable optional | Local stdio managed MCP; installed root launcher, install/activate/status/repair/reconcile/rollback; isolated development profiles and verified enrollment | Same core guarantees plus explicit grants, safe upgrades, ownership and cleanup |
| Experimental | Cooperative application prepare/resume, storage-format migration, forward recovery and migration MCP | No feature expansion; may change or be removed with notice; fail closed and retain state; no general data migration guarantee; explicitly opt-in |
| Compatibility | Legacy adoption and old journals | Preserve tested recovery and adoption, no silent migration or removal while deployments rely on them |
| Out of scope | Other browsers/platforms, store publishing, building extensions, production application health, arbitrary browser UI automation, hostile same-user isolation, power-loss durability | No 1.0 commitment |

Initial target is Windows 11 x64, locally installed Microsoft Edge Stable, Python 3.12 and Node 22, system .NET Framework C# compiler, a normal user account and local non-reparse NTFS state. Record exact OS build, Edge, Python, Node and compiler versions in each acceptance receipt. Test at least two distinct supported Windows 11 releases and clean environments, plus current and preceding Edge Stable versions where obtainable by supported means. Advertise only combinations actually qualified; later versions are unverified until tested. PowerShell execution policy must permit reviewed scripts without bypass. No assumption of support on Windows 10, ARM64, nonlocal or aliased paths, enterprise policy restrictions, or every Python/Node version newer than the minimum.

Stable CLI contracts: documented command names and arguments, stdout one JSON object (`ok`, `result` or `error`), documented state and receipt fields and exit behavior; nonzero exit alone does not classify an uncertain operation. Error prose and best-effort stderr diagnostic events are unversioned diagnostics, not parsing interfaces. Additive result fields allowed; incompatible changes require major version and migration instructions. Stable MCP contracts: local stdio, explicit exact grants and stale-transaction/digest guards, documented tool schemas, structured results/denials; no arbitrary process execution. Preserve on-disk contract 3 and supported previous journals via verified upgrade/rollback, or provide an explicit, tested migration before changing formats. Never treat a successful runtime receipt as application health or storage persistence.

## Evidence gates

These are proposed minimum gates; passing a statistical sample is not a proof of reliability. Even 30 independent successes without failure only give an approximate one-sided 95% upper failure-rate bound of 10%; correlated trials provide weaker evidence. Count and preserve failures, environment details and attempt IDs; reruns never erase failures. Expected injected refusals count as success only when their precise safety postconditions hold.

| Gate | Required evidence before 1.0 |
| --- | --- |
| Correctness and recovery | Enumerate durable write/rename/lock/mailbox boundaries for stable operations; inject process interruption before/after each relevant boundary, verify idempotent recovery, digest and identity preservation, no replay of uncertain requests and explicit retained state on uncertainty. Use real process termination for representative persisted transitions, not mocks alone. |
| Browser and installer reliability | For each advertised environment, at least 30 consecutive fresh disposable core lifecycle/upgrade/rollback cycles with no unexplained failures, verified native host retirement and cleanup, and a separate fault suite. Include delayed worker initialization, broken worker, lost native connection, restart, nonzero exit, process-inventory failure. Stop and investigate any unexpected failure; never increase timeout or retry blindly. |
| Isolation and concurrency | Exact profile/identity ownership, no personal-profile interaction, wrong identity/nonce/build rejected, stale locks and concurrent operations fail closed; repeat representative concurrent installed commands and verify no unrelated process/registry/state effects. |
| Compatibility | Clean install, manual disposable profile onboarding, normal updates, uninstall/retirement and upgrade/rollback from supported prior release; test short and longer local paths, normal policy, missing prerequisite and corrupted archive; no unsupported blanket claims. |
| External usability | At least two independent users or independent operators on fresh Windows environments follow published instructions with their own or synthetic extensions, without maintainer-specific paths; record failures and fix or document actionable workarounds. |
| Security | Independent scoped native host, path, lock, installer and MCP review; no unresolved critical/high findings within threat model, enforce least privilege, sanitize logs, public vulnerability reporting and secret scanning. Document residual risks. |
| Reproducible releases | CI on exact proposed commit, byte-identical source archive rebuild and manifest, checksummed downloaded asset, clean installed qualification; authenticated provenance or signing decision documented. Preserve all failed attempts and reviewed release notes. Do not claim compiler binaries reproducible. |
| Release operations | Freeze stable scope before RC, explicit compatibility and deprecation policy, regression tests for fixed issues, triaged open blockers, review exact package and post-publication verification; no production promotion without its separate qualification. |

## Milestones

- **Preview hardening:** instrument unresolved shutdown and forward-recovery refusals without weakening guards, add deterministic failure injection, obtain baseline repeatability evidence, inventory crash points, maintain minimal public CI and protections.
- **Beta:** finish stable-scope crash/recovery and installation coverage, supported environment matrix, independent clean-machine onboarding, documented CLI/MCP/state contracts and public feedback; keep experimental migration separate.
- **Release candidate:** freeze interfaces, close stable-scope blockers, independent security/architecture review and sustained matrix qualification, reproducible release and upgrade/rollback rehearsal.
- **1.0:** only after gates have documented evidence, explicit maintainer review and publication approval. Do not require Chrome, Linux/macOS, new migration features or deletion of legacy compatibility to meet 1.0.

## Initial audit and work queue

The public baseline already provides Python transaction journals, Windows path/lock checks, C# native messaging, injected worker protocol, Node owned-profile adapter, installer admission/execution receipts, scoped MCP and deterministic source packages. See the [qualified hosted workflow](https://github.com/bassemzouari/ExtensionOps/actions/runs/47263098281/attempts/2) for exact-commit evidence. Passing tests are bounded observations, not general reliability claims. Main risks and next tasks:

| ID | Priority | Finding and acceptance |
| --- | --- | --- |
| REL-1 | P0 | A graceful root shutdown refusal did not identify deadline versus abnormal exit. Add sanitized root-exit phase diagnostics, deterministic refusal/lease tests and real isolated repetitions; retain the exact lease when uncertain. |
| REL-2 | P0 | A compatible fallback refusal followed exact negative health evidence. Existing compound check cannot distinguish missing activation acknowledgement, worker boot change, failed-health observation or hook loss. Instrument exact checked predicates; prove no change in authorization and no replay. Diagnose actual recurrence before changing guards. |
| REL-3 | P0 | Journaled operations have many injected interruption tests but no complete mutation-boundary inventory; map each durable effect to a recovery invariant and add missing process-crash cases. Power failure is not established. |
| REL-4 | P1 | Profile inventory is conservative, not OS Job Object containment; same-user unknown processes and path aliases may block cleanup. Evaluate evidence, do not relax ownership or kill arbitrary processes. |
| REL-5 | P1 | Installed payload admission and state contract require compatibility regression across releases, clean install/upgrade/uninstall and no hidden bytecode. Native binaries are not claimed reproducible. |
| REL-6 | P1 | Quick start validated in owned headless profile, not independently in an ordinary user's profile; qualify clean Windows matrix and external walkthrough. |
| REL-7 | P1 | Public API/JSON schemas, error taxonomy and docs can drift; enumerate contract and test representative consumers, including MCP denial and transport interruption. |
| REL-8 | P1 | CI and reproducible packaging already exist; require green exact-commit checks, explicit review, secret scanning and safe public issue reporting. No untrusted PR secrets or personal fixture artifacts. |

## Canonical development and release flow

Develop new changes from public `main` using focused pull requests and reviewed redistributable source. Require passing exact-commit checks, retain failed qualification evidence, and independently review changes to security-sensitive paths. Use synthetic fixtures only. Do not copy private logs, credentials, personal paths or browser data into commits, issues or CI artifacts. Use hosted Windows/Edge acceptance; Linux static checks do not replace native Windows tests. Keep release qualification separate from deployment. Use the existing deterministic packaging tool for new candidates; never overwrite published assets or move release tags.
