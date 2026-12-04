# Isolated test harness and enrollment guarantees

`extensionops.py isolated session PROFILE` starts a dedicated headless Edge
with its own profile directory under the state root. It controls that
browser over a CDP pipe (`--remote-debugging-pipe`), never a TCP port. It
reads one JSON command per line on stdin and writes one JSON result per line.
It never touches a personal profile and never opens a visible window.

The integration tests use this harness to load staged extensions, observe
real service-worker reloads, and restart the browser. You can use it the
same way in your own tests.

## Commands

    {"action":"capabilities"}
    {"action":"prepare-development"}
    {"action":"load","arg":"ABSOLUTE_STAGED_PATH","guarantee":"current-session"}
    {"action":"list"}
    {"action":"inspect","arg":"EXTENSION_ID"}
    {"action":"reload","arg":"EXTENSION_ID"}
    {"action":"enable","arg":"EXTENSION_ID"}
    {"action":"disable","arg":"EXTENSION_ID"}
    {"action":"diagnose","arg":"EXTENSION_ID"}
    {"action":"enrollment-status","arg":"EXTENSION_ID"}
    {"action":"remove","arg":"EXTENSION_ID","confirmation":"--confirm-remove"}
    {"action":"enroll-restart-verified","arg":"ABSOLUTE_SOURCE","expectedDigest":"HEX64","transactionId":"HEX32"}
    {"action":"close"}

**Profile ownership.** Profiles are named `[a-z0-9-]{1,40}` and owned through
an exclusive lease file. A second manager on the same profile is refused
with `Profile busy`. If shutdown can't be verified, the lease is kept rather
than released on a guess. The browser is started with `--headless=new`, and
the profile is created and later removed only by its owner.

## What `load` guarantees

`load` uses CDP `Extensions.loadUnpacked`. The only guarantee it offers is
`current-session`: the exact ID, version and source path were observed
enabled in this browser process. It doesn't certify that the worker or your
application works, that stored data persists, or that the extension
survives a browser restart. Requests for any stronger guarantee are refused
before the artifact is inspected.

This limit is real, not just caution. On Edge 158, an extension loaded only
through CDP was missing after a verified complete browser restart, with or
without a manifest `key` or a startup listener. When the extension was also
reloaded once through the browser's own management reload before shutdown,
it was present and enabled after restart. Its worker then ran with its
original storage intact. This is how the tested Edge versions behave, not a
documented browser contract.

## Restart-verified enrollment

`enroll-restart-verified` turns that observation into an explicit,
checkable operation for a **fresh** owned profile:

1. Check that the source tree digest equals `expectedDigest`. The digest
   is the ExtensionOps tree hash: SHA-256 over the sorted POSIX relative
   paths, each followed by NUL and the file's SHA-256.
2. Load it, then do one ordinary management reload.
3. Close the browser gracefully and verify that every browser process of
   the profile is gone.
4. Reopen the same profile without any extension-loading argument and
   observe the inventory read-only.

The profile lease spans both browser processes. Every step writes an
intent record before it acts and an observation record afterwards, under
`edge-enrollment-journals/PROFILE/TRANSACTION_ID`. Records are written
exclusively, flushed and read back. A negative or uncertain outcome is
recorded as such and never followed by a silent reinstall. A transaction ID
can't be reused.

Success reports `verifiedGuarantee: "one-tested-restart"`. This is
historical evidence of one restart, not a permanent enrollment certificate.
`functionalHealth` and `dataPersistence` stay `not-verified`; test those in
your own suite.

## Why not headed automation or policy installs

- **Clicking *Load unpacked* in a headed browser.** Automating it from an
  isolated desktop session was attempted. A fresh headed Edge profile showed
  an automatic account sign-in prompt instead of the folder picker.
  Implicit sign-in follows the Windows account and [can't be scoped to one
  profile](https://learn.microsoft.com/en-us/deployedge/microsoft-edge-policies/implicitsigninenabled).
  Without a separate Windows identity, this route risks touching the user's
  browser account, so it isn't used.
- **Forced installation by policy** (`ExtensionInstallForcelist`,
  `ExtensionSettings`) needs packed, hosted extensions and, on Windows
  outside a managed domain, a store listing. It also changes machine or user
  policy. That's out of scope for a development tool.
- **Playwright persistent contexts** pass extension flags on every launch.
  Branded Edge and Chrome no longer accept those flags
  ([Playwright docs](https://playwright.dev/docs/chrome-extensions)).

For your everyday profile, the supported path is the one-time manual
*Load unpacked* in the [README quick start](../README.md#quick-start-about-10-minutes).

## Tests

| Test | Shows |
| --- | --- |
| `tests/e2e/strict_enrollment.py` | A CDP-only load does not survive a strict restart. Explicit same-ID recovery restores the worker and its storage marker. `--require-durable` turns the negative into a failure. |
| `tests/e2e/strict_enrollment.py --fixture-reload --fixture-startup --require-durable` | A management reload before shutdown makes enrollment survive the restart. |
| `tests/e2e/restart_verified_enrollment.py [--installed]` | The atomic enrollment contract (lease continuity, competing manager refusal, exact journal, one tested and one further restart, wrong-digest refusal and cleanup). Fresh challenges independently prove actual synthetic worker execution after the atomic operation and after the further restart, with marker continuity across that further restart. The atomic operation does not wait for application initialization during its internal reload/restart; it does not prove that earlier boot writes completed or survived. A separate real synthetic worker/profile uses current-session load and explicit management reload, then verified shutdown/reopen, to verify durable storage with an observed boot before each subsequent mutation, unchanged marker and exact 1/2/3/4 boot prefix. `--fixture-start-delay-ms 3000` exercises slow fixture initialization without changing runtime behavior. |
| `tests/e2e/transactional_deployment.py` | Staging, activation, rollback and recovery against a real worker, with browser restarts and disable/enable. |
| `tests/unit/test_enrollment_*.py`, `test_browser_review.py` | Journal ordering, binding, uncertain outcomes, spawn and shutdown failures, and junction refusal, without a browser. |
