# Roadmap

## Done (0.1–0.2)

- Stable-ID staging, native reload channel, journaled activation with
  verified rollback and crash recovery.
- Native host registration lifecycle with recovery, and Windows path
  preflight.
- Isolated headless Edge harness and restart-verified enrollment for tests.
- MCP adapter with exact per-deployment grants.
- Side-by-side verified installation with repair, reconciliation and a
  stable root command.
- 0.2.0-rc.9: stage leaves the live artifact untouched, activation with a
  disconnected worker changes nothing, and installed payloads refuse direct
  entry.

## Developer preview

- v0.2.1 provides exact managed same-build reload and interrupted-request reconciliation.
- v0.2.2-preview.1 is a documentation and release-qualification candidate; experimental application migration is not promoted to a stable feature.

## Before 1.0

- **Testing by other users.** Users outside the maintainer's own workstation
  try the quick start on their extensions and report problems. The
  personal-profile flow (one manual *Load unpacked*) isn't covered by CI.
- **Chrome.** Register the host under Chrome's registry key as well and run
  the suites against Chrome for Testing.
- **Remove the compatibility layer.** Delete legacy adoption once no known
  deployment depends on it.
- **Release signing.** Signed tags and archives in addition to SHA-256
  checksums.
- **Independent security review** of the native host and transaction
  engine.

## Backlog (non-critical, from the rc.9 review)

- The admission variable is inherited by every descendant, including the
  browser and the native host. This is a cooperative guard; strip it from
  the browser's environment.
- An older installer's `doctor` can't diagnose an rc.9 or later payload. Use
  the root command.
- The root command needs an active release; the first activation uses the
  checkout's installer.
- The native host's reader thread exits on a persistent I/O error reading an
  application request. This affects the experimental protocol only; the
  worker reconnects.
- A `stage` killed mid-copy leaves an inert `staging-*` directory; `doctor`
  reports it. Clean it up automatically.
- Rename the MCP `serverInfo` from `edge-dev-reload` to `extensionops`.
- On hosted GitHub Windows runners, the restart-verified enrollment
  integration sometimes records 2 of 3 fixture boots (seen in 2 of about 5
  runs; never locally). It's an optional test-harness feature, and the core
  deploy path doesn't depend on it. Find out why the third worker boot is late
  before making the check required.

## Not planned

- macOS or Linux. Native messaging works there, but the locks, path
  checks and host would need to be rewritten. Possible later if there is
  demand.
- Hot module replacement, bundling or a dev server. Use your build tool;
  ExtensionOps deploys its output.
- Store publishing, policy-forced installation, or automating browser UI.
