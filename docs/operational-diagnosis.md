# Operational diagnosis

Run the read-only diagnostic from a checkout, or through the stable root
command of an installation:

    python -B extensionops.py doctor --all
    python -B <installation>\extensionops.py doctor --all

The installed command verifies
the selected release, holds the existing installation metadata lock for a
bounded diagnostic subprocess (up to 20 seconds), and reports execution
lease counts. It does not create an execution lease or acquire a deployment
lock, send a native request, inspect application data, access browser tabs,
enroll an extension, repair registration, reload, or recover anything.
Ordinary manager calls can receive "Installation in use" during diagnosis;
do not poll this command continuously. The existing metadata lock mechanism
may initialize its lock file in an uninitialized installation.

JSON `ok` means the diagnostic completed, not that every deployment is healthy.
Check the installation's runtime_status and execution fields first; partial, unavailable or timed-out observation is not success of a health check. Inspect each deployment's ownership, artifact, retained operation names,
registration, configuration and connection state. A registered native host
and a fresh heartbeat alone do not prove a running application. A connection
observation includes before/after sharing-lease probes, heartbeat age and a
recorded PID/image observation; none proves the identity of the process that
owns the lease. A recorded PID that has disappeared is evidence that the
previously recorded host is no longer observed, not a diagnosis of why it
exited. A reused PID or inaccessible process is not treated as a valid host.
Missing/invalid/future/stale heartbeat, uncertain transition, wrong build and
unavailable registration are distinct. Browser enrollment and current
application health remain unknown; use supported application-specific checks
only when necessary.

A guarded adopted workspace's intentional legacy barrier is not counted as
an ordinary pending deployment. Retained adoption phases, lifecycle entries,
unassociated channels, and inventory errors remain visible. The additive JSON
field `deployment_inventory_complete` means every enumerated deployment identity
was resolved, not that every artifact or application is healthy. If enumeration
fails (including a missing deployments directory), stops early, or a deployment
identity cannot be resolved, unmatched native
channels appear in `unresolved_channels` instead of `unassociated_channels`.
Unresolved deployment identities also produce `deployment_identity_unresolved`
in `inventory_errors`, so existing consumers checking errors remain conservative.
An existing, successfully enumerated empty deployments directory is complete;
a missing directory is not evidence of an empty inventory.
Treat either incomplete inventory or unresolved association as insufficient
evidence for retirement. The doctor does
not certify a journal's recoverability or the safety of a subsequent mutation.
Follow the existing explicit migration/recovery procedures. Do not retry
uncertain operations blindly.

All results are non-atomic observations and may change during concurrent
operations. No personal storage or browser data is read. Inventory directories
are limited to 64 entries and doctor-owned metadata reads to 1 MiB per file (existing ownership validators retain their own checks); artifact
checks reuse the existing tree digest with incremental limits and streaming reads. A 12-second soft scan budget preserves completed observations and marks truncation; the installed subprocess has a 20-second hard timeout. A blocked OS read can still exceed the soft budget. These are cooperative path
checks, not a sandbox against another same-account process.

The December 1 Windows CI pilot reproduced delayed Crashpad shutdown after
graceful browser exit (child present at t+9.0s, gone by t+14.1s). The integrated
peer fix allows up to 20 seconds of bounded drain observation and still
requires two consecutive complete clean inventories. A transient unknown
ownership count resets the clean streak, just like a residual owned process.
An unresolved unknown at the original deadline, invalid inventory, or query
failure retains the lease. Startup absence checks are unchanged. It never
forces termination. Prior failed fixture
evidence remains valid as failures, not retroactively successful tests.

Failed browser-inventory queries now expose bounded timeout, elapsed duration, spawn error code, exit status and signal. Failed shutdown verification emits a bounded observation summary (at most 21 samples). No command lines, raw process output or private profile paths are included. The remaining Windows CI inventory-unavailable failure must be reproduced with this telemetry before changing the established drain budget.

An exact local restart test at a7499bb failed after one clean scan and one scan with unknown ownership (owned=0, unknown=1). Both later independent inventories were clean. This establishes transient incomplete observation, not its underlying cause. The retained failure is not reclassified; the bounded drain fix requires two new clean observations after the last unknown count and emits recovered-unknown telemetry. The 20-second/21-probe limits are unchanged.
