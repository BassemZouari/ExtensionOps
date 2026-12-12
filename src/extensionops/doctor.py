"""Read-only, bounded runtime diagnostics. Observations are not an atomic snapshot.

No browser/profile access, application storage reads, native requests, recovery,
registration writes, or deployment locks. Report ambiguous state conservatively.
"""
import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import sys
sys.dont_write_bytecode=True  # never write bytecode beside verified installed sources
import time

import bridge as b
import lifecycle as lc
import ownership as ow
import stage as st
import transaction as tx
import windows_paths as wp

MAX_ENTRIES = 64
MAX_METADATA = 1024 * 1024
FRESH_SECONDS = 3
SCAN_SECONDS = 12


def read(path):
    if not wp.existing(path):
        raise FileNotFoundError(path.name)
    if not path.is_file() or path.stat().st_size > MAX_METADATA:
        raise RuntimeError("Invalid metadata file")
    with path.open("rb") as f:
        data = f.read(MAX_METADATA + 1)
    if len(data) > MAX_METADATA:
        raise RuntimeError("Oversized metadata")
    try:
        return json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise RuntimeError("Invalid metadata JSON") from exc


def entries(path, *, require_present=False):
    if not wp.existing(path):
        if require_present:
            raise FileNotFoundError(path.name)
        return []
    if not path.is_dir():
        raise RuntimeError("Invalid inventory directory")
    result = []
    with os.scandir(path) as children:
        for entry in children:
            if len(result) >= MAX_ENTRIES:
                raise RuntimeError("Inventory limit exceeded")
            child = Path(entry.path)
            if not wp.existing(child):
                raise RuntimeError("Inventory changed")
            result.append(child)
    return sorted(result, key=lambda x: x.name)


def host_process(pid, expected):
    """Observe PID existence and image path, not command line or process data.

    PID/image matches do not establish the creation identity or parent worker.
    An inaccessible process or failed query is unknown, not absent.
    """
    if type(pid) is not int or not 0 < pid <= 0xffffffff:
        return "unknown"
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    open_process = k.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE
    close = k.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    wait = k.WaitForSingleObject
    wait.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    wait.restype = wintypes.DWORD
    image = k.QueryFullProcessImageNameW
    image.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                      ctypes.POINTER(wintypes.DWORD)]
    image.restype = wintypes.BOOL
    handle = open_process(0x00100000 | 0x1000, False, pid)
    if not handle:
        return "pid_absent" if ctypes.get_last_error() == 87 else "unknown"
    try:
        if wait(handle, 0) == 0:
            return "pid_absent"
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if not image(handle, 0, buf, ctypes.byref(size)):
            return "unknown"
        if wait(handle, 0) != 258:
            return "unknown"
        return ("image_matches" if os.path.normcase(buf.value) ==
                os.path.normcase(str(expected)) else "different_image")
    finally:
        close(handle)


def heartbeat(channel, eid, now=None):
    """Read only one bounded native heartbeat; never expose its raw payload."""
    try:
        s = read(channel / "status.json")
    except FileNotFoundError:
        return {"state": "missing"}
    except (OSError, ValueError, RuntimeError):
        return {"state": "unreadable"}
    if (not isinstance(s, dict) or s.get("extension_id") != eid or
            not isinstance(s.get("boot"), str) or not b.TOKEN.fullmatch(s["boot"]) or
            not isinstance(s.get("build"), str) or not b.BUILD.fullmatch(s["build"]) or
            type(s.get("seen")) is not int or s["seen"] < 0 or
            type(s.get("pid")) is not int or not 0 < s["pid"] <= 0xffffffff):
        return {"state": "invalid"}
    # Read the clock after reading the heartbeat, avoiding false future status.
    age = (int(time.time()) if now is None else now) - s["seen"]
    return {"state": "future" if age < 0 else "fresh" if age <= FRESH_SECONDS else "stale",
            "age_seconds": age, "pid": s["pid"], "build": s["build"],
            "boot": s["boot"]}


def pending_at(folder, names):
    return [name for name in names if wp.existing(folder / name)]


def connection(channel, eid, expected_build, registration, configuration):
    # Detect a channel transition without treating two non-atomic observations
    # as a durable lock or proof that a particular PID owns it.
    def lease():
        try:
            return "busy" if b.lease_busy(channel) else "free"
        except (OSError, RuntimeError):
            return "unknown"
    before = lease()
    beat = heartbeat(channel, eid)
    proc = host_process(beat.get("pid"), channel / "Host.exe")
    after = lease()
    state = classify_connection(beat, proc, before, after, expected_build,
                                registration, configuration)
    return {"state": state, "heartbeat": beat, "lease_before": before,
            "lease_after": after, "recorded_host_process": proc}


def classify_connection(beat, proc, before, after, expected_build,
                        registration, configuration):
    if registration == "unknown":
        return "registration_unverified"
    if registration != "exact":
        return "registration_problem"
    if configuration != "verified":
        return "channel_unverified"
    if before != after or "unknown" in (before, after):
        return "uncertain_transition"
    if beat["state"] in ("invalid", "unreadable", "future"):
        return "heartbeat_unverified"
    if beat["state"] == "missing":
        return "no_heartbeat" if after == "free" else "uncertain_transition"
    if after == "busy":
        if beat["state"] != "fresh":
            return "stale_heartbeat_with_busy_lease"
        if proc != "image_matches":
            return "uncertain_host"
        if expected_build is None:
            return "connected_build_unbound"
        if beat["build"] != expected_build:
            return "worker_build_mismatch"
        return "connected_observed"
    if proc == "pid_absent":
        return "recorded_host_not_running"
    if proc == "different_image":
        return "recorded_pid_reused_or_mismatched"
    return "no_connected_lease"


def inspect_channel(eid, build):
    ch = b.CHANNELS / eid
    result = {"registration": "unknown", "configuration": "unknown",
              "browser_enrollment": "unknown", "application_health": "unknown",
              "retained": []}
    try:
        result["registration"] = lc.registry_state(eid, ch)
    except (OSError, RuntimeError):
        pass
    try:
        if wp.existing(ch) and ch.is_dir():
            result["retained"] = pending_at(ch, ("request.json",
                "application-request.json", "retiring.json", "command.lock"))
            if wp.existing(b.ROOT / "lifecycle" / (eid + ".json")):
                result["retained"].append("lifecycle_journal")
            expected = {"name": b.name(eid),
                        "description": "Local development self-reload only",
                        "path": str(ch / "Host.exe"), "type": "stdio",
                        "allowed_origins": ["chrome-extension://" + eid + "/"]}
            if (read(ch / "config.json") == {"extension_id": eid} and
                    read(ch / "native-host.json") == expected and
                    wp.existing(ch / "Host.exe") and (ch / "Host.exe").is_file()):
                result["configuration"] = "verified"
            else:
                result["configuration"] = "invalid"
        else:
            result["configuration"] = "missing"
    except (OSError, ValueError, RuntimeError):
        result["configuration"] = "unverified"
    # Never open an unsafe/unverified channel path, or probe a foreign registry target.
    if result["configuration"] == "verified":
        result["connection"] = connection(ch, eid, build, result["registration"],
                                          result["configuration"])
    else:
        result["connection"] = {"state": classify_connection(
            {"state": "missing"}, "unknown", "unknown", "unknown",
            build, result["registration"], result["configuration"])}
    return result


def inspect_deployment(entry, deadline):
    result = {"label": entry.name, "ownership": "unknown", "artifact": "unverified",
              "retained": [], "extension_id": None}
    try:
        if not ow.LABEL.fullmatch(entry.name) or not entry.is_dir():
            raise RuntimeError("Invalid deployment entry")
        pair = ow.record(entry)
        if pair is None:
            dest = entry
            result["ownership"] = "local"
        else:
            record, dest = pair
            result["ownership"] = "adopted_" + record["phase"]
            if "guard" in record:
                import legacy_guard
                guard = legacy_guard.from_reference(record["guard"],
                    record["legacy_root"], entry.name, record["identity"]["id"], b.ROOT)
                guard.verify()
        ident = read(dest / "identity.json")
        eid = b.eid_ok(ident["id"])
        if st.identity(ident["key"]) != eid:
            raise RuntimeError("Identity key mismatch")
        result["extension_id"] = eid
        result["retained"] = pending_at(dest, ("transaction.json", "previous"))
        # A committed adopted legacy guard is expected, not a pending transaction.
        if (pair is None or "guard" not in pair[0]) and wp.existing(dest / "command.lock"):
            result["retained"].append("command.lock")
        if any(p.name.startswith("staging-") for p in entries(dest)):
            result["retained"].append("staging_directory")
        meta = read(dest / "staged.json")
        tx.checked_meta(dest, meta)
        result["build"] = meta["build"]
        version = meta.get("version")
        if not isinstance(version, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,3}", version) or len(version) > 32:
            raise RuntimeError("Invalid version metadata")
        result["version"] = version
        result["artifact"] = "verified" if tx.digest_tree(dest / "extension", deadline=deadline) == meta["artifact_sha256"] else "digest_mismatch"
        manifest = read(dest / "extension" / "manifest.json")
        if (not isinstance(manifest, dict) or manifest.get("manifest_version") != 3 or manifest.get("key") != ident["key"] or
                manifest.get("name") != meta.get("name") or manifest.get("version") != meta.get("version")):
            result["artifact"] = "manifest_mismatch"
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, RecursionError) as exc:
        # Keep report fields bounded and avoid exposing raw file contents.
        result["inspection_error"] = type(exc).__name__
        if result["artifact"] == "verified":
            result["artifact"] = "unverified"
    if result["extension_id"] is not None and time.monotonic() < deadline:
        try:
            result["native"] = inspect_channel(result["extension_id"], result.get("build"))
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            result["native"] = {"connection": {"state": "inspection_unavailable"},
                                "inspection_error": type(exc).__name__,
                                "browser_enrollment": "unknown", "application_health": "unknown"}
    return result


def report():
    deadline = time.monotonic() + SCAN_SECONDS
    result = {"schema": 1, "observed_at": int(time.time()),
              "observation": "non_atomic_read_only",
              "deployments": [], "unassociated_channels": [],
              "unresolved_channels": [], "deployment_inventory_complete": False,
              "adoptions": [], "lifecycle_entries": [], "inventory_errors": [],
              "truncated": False}
    for name in ("deployments", "channels", "migrations", "lifecycle"):
        if time.monotonic() >= deadline:
            result["truncated"] = True
            break
        try:
            items = entries(b.ROOT / name, require_present=(name == "deployments"))
            if name == "deployments":
                for item in items:
                    if time.monotonic() >= deadline:
                        result["truncated"] = True
                        break
                    result["deployments"].append(inspect_deployment(item, deadline))
                # Missing or unreadable identities cannot establish absence.
                identities_resolved = all(x["extension_id"] is not None
                                          for x in result["deployments"])
                if not identities_resolved:
                    result["inventory_errors"].append("deployment_identity_unresolved")
                result["deployment_inventory_complete"] = (
                    len(result["deployments"]) == len(items) and identities_resolved)
            elif name == "channels":
                known = {x["extension_id"] for x in result["deployments"]}
                for item in items:
                    if not b.ID.fullmatch(item.name) or not item.is_dir():
                        result["inventory_errors"].append("invalid_channel_entry")
                    elif item.name not in known:
                        field = ("unassociated_channels" if result["deployment_inventory_complete"]
                                 else "unresolved_channels")
                        result[field].append(item.name)
            elif name == "migrations":
                for item in items:
                    if not b.ID.fullmatch(item.name) or not item.is_dir():
                        result["inventory_errors"].append("invalid_adoption_entry")
                        continue
                    try:
                        plan = read(item / "adoption-plan.json")
                        phase = plan.get("phase") if isinstance(plan, dict) else None
                        phase = phase if phase in ("intent","frozen","archived","provisioning","provisioned","adopted","aborted") else "unknown"
                    except (OSError, ValueError, RuntimeError):
                        phase = "unknown"
                    result["adoptions"].append({"extension_id": item.name, "phase": phase})
            else:
                result["lifecycle_entries"] = [x.name for x in items if re.fullmatch(r"[a-p]{32}\.json", x.name)]
                if len(result["lifecycle_entries"]) != len(items):
                    result["inventory_errors"].append("invalid_lifecycle_entry")
        except (OSError, RuntimeError):
            result["inventory_errors"].append(name + "_unavailable")
    ids = [x["extension_id"] for x in result["deployments"] if x["extension_id"] is not None]
    if len(set(ids)) != len(ids):
        result["inventory_errors"].append("duplicate_deployment_identity")
    for item in result["deployments"]:
        actions = []
        native = item.get("native", {})
        state = native.get("connection", {}).get("state")
        if item.get("inspection_error") or item["artifact"] != "verified":
            actions.append("inspect_ownership_and_artifact_before_mutation")
        if item["ownership"] == "adopted_pending" or item["retained"] or native.get("retained"):
            actions.append("inspect_retained_transaction_do_not_replay")
        if state in ("registration_problem", "registration_unverified", "channel_unverified"):
            actions.append("inspect_exact_registration_and_channel")
        elif state in ("recorded_host_not_running", "recorded_pid_reused_or_mismatched",
                        "no_connected_lease", "no_heartbeat"):
            actions.append("verify_enrollment_and_worker_startup_via_supported_interface")
        elif state in ("uncertain_transition", "uncertain_host", "heartbeat_unverified",
                        "stale_heartbeat_with_busy_lease", "inspection_unavailable"):
            actions.append("repeat_read_only_observation_and_inspect_native_lifecycle")
        elif state in ("worker_build_mismatch", "connected_build_unbound"):
            actions.append("inspect_deployment_transaction_and_running_build")
        if native.get("application_health") == "unknown":
            actions.append("use_application_specific_acceptance_if_required")
        item["next_checks"] = actions
    if result["truncated"] or time.monotonic() >= deadline:
        result["truncated"] = True
        result["inventory_errors"].append("diagnostic_budget_exhausted")
    result["observed_until"] = int(time.time())
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", required=True,
                        help="inspect current runtime; no recovery or reload")
    parser.parse_args()
    try:
        print(json.dumps({"ok": True, "result": report()}), flush=True)
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": type(exc).__name__}), flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
