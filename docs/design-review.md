# Design review

This review was written for 0.2.0-rc.9 in December 2026. It records what
ExtensionOps must do and the alternatives considered. It explains why it is
built the way it is, what went wrong in production, and what is still
limited. Mechanics are in [architecture.md](architecture.md).

## Requirements

1. **Update in place.** Replace the code of an unpacked extension inside a
   browser profile that is in use, without restarting the browser, clicking
   through browser UI or creating a new profile.
2. **Know what is running.** Report the build that is actually executing,
   not the build that was copied.
3. **Never silently treat an unknown state as success.** After a failed or interrupted update,
   the previous build is running, or the tool says exactly what is
   uncertain and how to resolve it.
4. **Safe for automated callers.** A script or AI agent can update one named
   extension but can't load arbitrary code, register hosts or touch other
   extensions.
5. **No interference.** No foreground windows, no input injection and no
   remote debugging of the personal profile.

## Alternatives

| Option | Meets | Fails |
| --- | --- | --- |
| Dev servers with live reload (WXT, CRXJS, Plasmo, vite-plugin-web-extension) | 1 within their own browser, partly 2 | Start a dedicated browser profile (fresh by default) or need an injected dev client and a running server. They don't verify which build started. [WXT browser startup](https://wxt.dev/guide/essentials/config/browser-startup), [vite-plugin-web-extension discussion](https://github.com/aklinker1/vite-plugin-web-extension/discussions/109) |
| `web-ext run --target chromium` | 1 in a launched browser | Launches the browser itself, with a temporary profile by default. There's no Edge-specific target. [web-ext reference](https://extensionworkshop.com/documentation/develop/web-ext-command-reference) |
| `--load-extension` | 1 at startup only | Needs a browser restart. Branded Chrome ignores it from version 137. [Chromium announcement](https://groups.google.com/a/chromium.org/g/chromium-extensions/c/1-g8EFx2BBY) |
| CDP `Extensions.loadUnpacked`, Playwright | 1, 2 | Need `--remote-debugging-pipe` and full browser control. Chrome 136+ refuses remote debugging for the default profile directory, which conflicts with 5. [Chrome blog](https://developer.chrome.com/blog/remote-debugging-port), [CDP announcement](https://groups.google.com/a/chromium.org/g/chromium-extensions/c/tACReR62YPs) |
| *Load unpacked*, then *Reload* in `edge://extensions` | 1 | Fails 2, 3 and 5. [Edge sideloading](https://learn.microsoft.com/en-IE/microsoft-edge/extensions-chromium/getting-started/extension-sideloading) |
| Localhost WebSocket or HTTP polling from the worker | 1, 2 | Needs a running server, `host_permissions` or CSP changes for localhost, and any local process can connect. |
| **Native messaging to the extension's own worker, which calls `chrome.runtime.reload()`** | 1–5 | Windows registry registration, one manual *Load unpacked*, and the worker stays alive while connected. |

The `chrome.management` API can't reload another extension, and
`developerPrivate` isn't available to ordinary extensions. Only the
extension itself can reload itself, so the trigger has to reach its worker.
Native messaging is the supported channel from a local program to one exact
extension ID (`allowed_origins`). It needs no listening port and no extra host
permissions, and the browser starts the host on demand.

## Decisions

| Decision | Why | Cost |
| --- | --- | --- |
| Fixed manifest `key` per deployment | The extension ID, its storage and its native host registration survive every update | The staged copy differs from the release build (key, name suffix, permissions). It is development-only. |
| One native host registration per extension ID, refused if already present | `allowed_origins` limits the host to one extension, and two state roots can't claim the same ID | One HKCU key per enrolled extension. `bridge retire` removes it. |
| Request bound to boot ID, nonce, build and expiry | An old worker, a replayed request or a late reload can't satisfy a new activation | Small JSON mailbox protocol in `Host.cs` and `dev-reload.js` |
| Commit only after a fresh worker reports the expected build | Copying files proves nothing about what runs | Activation needs the browser running with the extension enabled |
| Journal plus digest verification for every transition | Two renames aren't atomic, so recovery must accept any layout it can verify | `transaction.py` is the largest core module |
| **Stage inert, swap at activation** (new in rc.9) | Before rc.9, `stage` swapped the live directory immediately. Pages opened from disk could load new files under the old manifest, and an activation with Edge closed discarded the candidate and left `rollback_pending`. Now `stage` never touches the live copy, and activation checks the worker before changing anything. | Recovery must also accept journals from the old layout. A unit test covers this. |
| No storage snapshots | Restoring `chrome.storage` needs extension cooperation and can lose user data | Rolling back code with a changed storage format is the application's problem. The experimental lifecycle hooks exist for this. |
| The installer is optional; installed payloads refuse direct entry (rc.9) | Running a receipted payload with a bare interpreter caused the outage below. A stable root command makes the supported route the short one. | Fixtures and tests must extract archives to their own directory |

## Component assessment

| Component | Decision | Reason |
| --- | --- | --- |
| Stager, transactions, native channel, doctor | Core; keep | They meet requirements 1–3 and 5, with real-Edge evidence. |
| MCP adapter | Optional; keep | Thin. It meets requirement 4 with exact per-deployment grants and no staging or registration tools. |
| Isolated headless Edge manager | Test harness; keep | The only way to test real reloads and browser restarts without a personal profile. It uses CDP over a pipe on profiles it owns. |
| Side-by-side installer and execution leases | Optional; keep | Needed where other automation depends on ExtensionOps during upgrades. It caused the incident below and was repaired, not removed. |
| Application lifecycle and migration protocol | Experimental; keep, frozen | One real deployment depends on it. It adds code paths only for deployments that opt in through `extensionops-lifecycle.json`. |
| Legacy adoption | Compatibility; keep, frozen | An adopted deployment in production still resolves through its adoption record. It can be removed once that deployment is re-enrolled from a normal state root. |
| Retired personal-GUI and store-review stubs, focus-policy test | **Removed** | They were inert refusal stubs kept only for history. Git history keeps them. |
| Application-specific acceptance records and tests | **Removed** | They documented private projects, not ExtensionOps. The generic suites cover the same mechanisms. |

## Incident: installed-release integrity refusal (2026-12-01)

**What happened.** Every `install-release.py status` and `run` refused with
`Release file mismatch: src/extensionops/__pycache__/...pyc`. No update or
diagnosis was possible, though enrolled extensions kept working because
native hosts run from the state directory.

**Cause.** An application's qualification script ran the installed payload's
`extensionops.py` directly with a bare interpreter and its own
`EXTENSIONOPS_HOME`, bypassing `install-release.py run`. The launcher started
child modules without `-B`, so Python wrote bytecode next to the receipted
sources. The seven `.pyc` files were faithful compilations of their
sources: contamination, not tampering. The integrity check was right to
refuse, because CPython loads a matching cached `.pyc` even under `-B`.

**Amplifiers.**

- `status` aborted on the first damaged release.
- There was no supported repair.
- A failed isolated run left an execution record that blocked every managed
  operation.

**Fixes.**

- rc.7–rc.8:
  - every entry point runs bytecode-free;
  - `status` reports per release;
  - `repair` quarantines extra files and restores only from the receipted
    archive;
  - `reconcile` retires interrupted records only with positive process
    evidence;
  - a clean isolated failure leaves no record.
- rc.9 removes the route itself. Installed payloads refuse direct entry
  before any import or effect, and the root gets a version-independent
  command, `python -B ROOT\extensionops.py <command>`.

**Lesson.** Detection and repair weren't enough while the wrong route was
also the easiest one. The supported route now has to be both the shortest
and the only one that works.

## Stabilization review findings (rc.9)

These come from an independent architecture review plus our own
verification. "Confirmed" means it was reproduced or shown in code.

| ID | Finding | Status |
| --- | --- | --- |
| D1 | Confirmed: an activation while Edge was closed restored the old artifact and discarded the candidate, leaving `rollback_pending` | **Fixed.** Activation checks the worker first and changes nothing if it is absent. Unit and real-Edge tests cover it. |
| D2 | Confirmed: `stage` swapped the live directory before activation | **Fixed.** Deferred swap. |
| D3 | Confirmed: Ctrl+C during `install-release.py run` could kill the launcher before it released its execution lease | **Fixed.** The launcher defers SIGINT while its child runs. Unit test added. |
| D4 | A malformed deployment entry makes standalone `bridge` commands in that state root fail | Kept deliberately (fails closed). `doctor` names the entry. |
| D5 | Some messages used internal vocabulary | Partly fixed: stage and activation messages now say what to do. |
| D6 | The native host's reader thread exits on a persistent I/O error reading an application request | Not changed. Only the experimental application protocol uses it, the read already retries, and the worker reconnects within 2 s. |
| D7 | `deploy status` takes the deployment lock | Kept. It never reports a torn state; during activation it says `Deployment busy`. |
| D8 | A stage killed mid-copy leaves an unjournaled `staging-*` directory | Documented. It is inert; `doctor` reports it and it may be deleted when `deploy status` is idle. |
| H1 | Hypothetical: a late reload from a timed-out activation could race the rollback reload | Not reproduced. Each request is boot-bound and single-use, and rollback verification requires a fresh boot on the old build. |

## Remaining limitations

- Windows and Edge only. The registry key, host binary and locks are
  Windows-specific.
- Same-user hostile processes are outside the security boundary.
- A worker that throws at start-up can't receive a reload. The previous build
  is restored on disk, but the browser needs a manual reload, which leaves
  the deployment `rollback_pending`.
- An open native port keeps the MV3 worker alive, so idle-suspension bugs can
  hide during development.
- Importing an installed payload as a library is refused, but CPython has
  already cached the first imported module by then. `status` detects it and
  `repair` removes it.
- The personal-profile *Load unpacked* step is manual and isn't covered by
  CI. Isolated tests load the extension through CDP instead.
- Hosted CI depends on GitHub Windows runners. The restart-verified
  enrollment test has needed wider timing margins (rc.7, rc.9).
