# Roadmap

ExtensionOps v0.3.0 is a regular 0.x release for Windows and Microsoft Edge.
The [stable release program](docs/stable-release-program.md) defines the
scope, compatibility contract, evidence gates and prioritized risk inventory
for 1.0. Pre-1.0 versioning is described in the
[README](README.md#versioning-and-support).

## Completed foundation

- Stable identity and inert staging, native reload channel, journaled activation,
  verified rollback, same-build reload and interrupted-request reconciliation.
- Native host registration lifecycle, Windows path preflight, read-only doctor.
- Local scoped MCP, isolated headless Edge and restart-verified enrollment.
- Side-by-side verified installation, repair and stable root command.
- v0.2.2-preview.1: first public source preview, exact-commit reproducible package,
  installed acceptance and hosted Windows CI. No stable release claim.
- v0.3.0: first non-preview release. Sanitized refusal diagnostics, actual
  process exits at durable activation and rollback, native mailbox, registry,
  installer, repair and initial stage boundaries, isolated Edge launch
  without an inherited compatibility layer, documented pre-1.0 versioning
  and a qualified installed upgrade from, and rollback to, v0.2.2-preview.1.

## Toward 1.0 (gated, not date-driven)

- Preview hardening: distinguish root shutdown and migration refusal evidence;
  inventory crash points, extend fault injection and repeatability checks.
- Beta: stable CLI/MCP/state contracts, clean-machine compatibility matrix,
  external quick-start feedback, upgrade and rollback validation.
- RC: freeze interfaces, independent security review, sustained qualification,
  reproducible package and documented provenance.
- 1.0: meet all documented stable-scope gates; no unexplained stable-scope
  reliability blockers or unresolved high-severity security findings.

Experimental application lifecycle/migration and legacy compatibility remain
explicitly separate. New platforms, Chrome, removal of legacy adoption and
unrestricted feature expansion are not prerequisites for 1.0.

## Deferred maintainability backlog

- Limit inherited installer-admission marker to the cooperating execution tree.
- Improve initial installation and old-installer diagnostics without changing
  admission guarantees.
- Inspect persistent native host application request I/O failures (experimental).
- Reconcile inert staging remnants only with verified ownership and evidence.
- Evaluate MCP server naming compatibility; avoid breaking clients.
- Continue independent evidence for real worker startup and storage behavior;
  earlier fixture timing issues do not establish a general worker lifetime or
  application persistence guarantee.

Outside scope: hot module replacement, bundling, a development server,
store publishing and browser UI automation.
