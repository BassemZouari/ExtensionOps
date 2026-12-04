# Security policy

## Reporting a vulnerability

After public release, use GitHub's **Report a vulnerability** button
(Security → Advisories), once private vulnerability reporting is enabled.
Before public release, contact the maintainer through an existing private
channel. Do not open a public issue. Leave credentials, browser data and real extension
artifacts out of reports, logs and test cases. You should get a response
within 14 days.

Only the latest developer preview is supported. Scoped reviews exist; no
comprehensive independent security audit or certification is claimed.

## Threat model

ExtensionOps is a development tool for one Windows user. **It is not a
security boundary between programs running as that user.** Any such program
can already edit your browser profile, the registry and ExtensionOps' state.
The checks below protect against mistakes, crashes, misdirected automation
and stale requests, not against a hostile local process.

What it does enforce:

- **Native messaging.** Each registration is per user (HKCU) and limited to
  one exact extension ID (`allowed_origins`). The host implements a bounded reload protocol and
  experimental cooperative application lifecycle messages. It is not a general shell or
  browser-data API.
- **Requests.** Every request carries an expiry (at most 120 s), the
  expected worker boot ID and a single-use nonce. Only a fresh worker
  reporting the expected build counts as success. Expired requests aren't
  dispatched. A message already delivered can't be recalled, so an expired
  request's outcome is reported as uncertain.
- **Files.** State paths must be local drive paths. Reparse points (links,
  junctions), multiply linked files, device and UNC paths, and alternate
  data streams are refused before access. Mailbox reads are limited to
  16 KiB. These are preflight checks, not race-free confinement.
- **Agents.** The MCP adapter exposes only exact, per-task grants: status
  and, if granted, activate, recover or rollback for one named deployment.
  Experimental migration has separate exact identity, transaction and phase
  grants, with reviewed source path or candidate digest bindings. No grant
  permits arbitrary paths, host registration or shell commands. It speaks
  stdio only. Don't publish it through a remote gateway. See
  [experimental migration grants](docs/application-lifecycle.md#task-scoped-migration-mcp),
  `src/extensionops/migration_mcp.py` and `tests/unit/test_migration_mcp.py`.
- **Desktop.** No component opens a personal browser window, takes the
  foreground, sends input or uses remote debugging on a personal profile.
  The isolated test harness runs only headless Edge on profiles it owns, over
  a CDP pipe, not a TCP port.
- **Installed releases.** Each file is verified against its installation
  receipt before it runs, and payloads refuse to run unless the installer
  admitted them. A SHA-256 checksum is not a publisher signature: get
  archive digests from a source you trust.

## What you must not do

- Don't enroll code you haven't reviewed. An extension ID is not a
  cryptographic attestation of its source.
- Don't publish a staged copy. It contains the reload module and extra
  `nativeMessaging` and `storage` permissions.
- Don't remove active locks, journals or registrations to force an operation.
  Use `recover`, `reconcile` or `repair`, which keep evidence.

## Known limitations

- Windows only. The native host, locks and path checks are Windows-specific.
- Power loss: individual renames and JSON replacements are atomic, but
  durability across a power failure isn't tested.
- Path aliases such as mapped or substituted drives and 8.3 short names
  aren't fully covered. Don't use redirected or network-backed state
  directories.
- Process inventory is used for reconciliation, not Job Object containment.

The [review record](docs/security-review.md) lists earlier scoped reviews
and their fixes, and the [design review](docs/design-review.md) lists the
rc.9 findings. Neither is a certification.
