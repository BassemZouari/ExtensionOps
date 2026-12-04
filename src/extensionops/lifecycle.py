"""Recoverable native-host lifecycle, called under the extension-ID mutex.

The journal is outside the channel directory so retirement can finish after
that directory disappears. Recovery only resumes explicitly recorded intent.
Unrelated registry values, unexpected files and unowned state fail closed.
"""
import hashlib
import os
from pathlib import Path
import re
import shutil
import time
import uuid
import winreg

# bridge imports this module lazily; shared invariants remain in bridge.
import bridge as b
import windows_paths as wp


def journal_path(eid):
    root = b.ROOT / "lifecycle"
    if b.safe_existing(root):
        b.require(root.is_dir(), "Invalid lifecycle directory")
    p = root / (b.eid_ok(eid) + ".json")
    b.safe_existing(p)
    return p


def manifest(eid, channel):
    return {"name": b.name(eid), "description": "Local development self-reload only",
            "path": str(channel / "Host.exe"), "type": "stdio",
            "allowed_origins": ["chrome-extension://" + eid + "/"]}


def registry_state(eid, channel):
    """Distinguish absent key, empty key, exact owned value and conflicts."""
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, b.REG + b.name(eid))
    except FileNotFoundError:
        return "absent"
    with key:
        subkeys, values, _ = winreg.QueryInfoKey(key)
        if subkeys or values > 1:
            return "conflict"
        if values == 0:
            return "empty"
        label, value, kind = winreg.EnumValue(key, 0)
        if label == "" and kind == winreg.REG_SZ and value == str(channel / "native-host.json"):
            return "exact"
        return "conflict"


def digest(path):
    b.require(b.safe_existing(path) and path.is_file(), "Native host binary missing")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(eid):
    p = journal_path(eid)
    if not p.exists():
        return None
    j = b.read(p)
    b.require(isinstance(j, dict) and set(j) == {"schema", "id", "operation", "phase", "host_sha256", "token"},
              "Invalid lifecycle journal")
    b.require(j["schema"] == 1 and j["id"] == eid and
              isinstance(j["token"], str) and re.fullmatch(r"[a-f0-9]{32}", j["token"]) and
              isinstance(j["host_sha256"], str) and re.fullmatch(r"[a-f0-9]{64}", j["host_sha256"]),
              "Invalid lifecycle identity")
    phases = {"provision": ("preparing", "registering"), "retire": ("blocking", "canceling", "unregistering", "removing")}
    b.require(j["operation"] in phases and j["phase"] in phases[j["operation"]], "Invalid lifecycle phase")
    return j


def save(eid, j, phase):
    j["phase"] = phase
    p = journal_path(eid)
    wp.mkdir(p.parent)
    b.atomic(p, j)


def clear(eid):
    journal_path(eid).unlink()


def new_intent(eid, operation, host_hash):
    return {"schema": 1, "id": eid, "operation": operation, "phase": "",
            "host_sha256": host_hash, "token": uuid.uuid4().hex}


def verify_files(eid, channel, j):
    b.require(b.read(channel / "config.json") == {"extension_id": eid}, "Channel identity mismatch")
    b.require(b.read(channel / "native-host.json") == manifest(eid, channel), "Host manifest mismatch")
    b.require(digest(channel / "Host.exe") == j["host_sha256"], "Host binary digest mismatch")


def owned_files(channel, allowed):
    if not b.safe_existing(channel):
        return
    b.require(channel.is_dir(), "Invalid channel directory")
    for p in channel.iterdir():
        b.require(b.safe_existing(p) and p.is_file() and p.name in allowed,
                  "Unexpected channel entry; preserve for inspection: " + p.name)


def write_binary(path, data):
    # Use an exact reserved temporary name whose cleanup is journal-owned.
    temp = path.with_name("Host.exe.pending")
    b.safe_existing(temp)
    with temp.open("wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temp, path)


def provision(eid):
    channel = b.directory(eid)
    b.require(load(eid) is None, "Lifecycle recovery required")
    b.require(not channel.exists() and registry_state(eid, channel) == "absent", "Channel or registry key already exists")
    j = new_intent(eid, "provision", digest(b.HOST_BINARY))
    save(eid, j, "preparing")
    return resume_provision(eid, j)


def resume_provision(eid, j):
    channel = b.directory(eid)
    state = registry_state(eid, channel)
    if j["phase"] == "preparing":
        b.require(state == "absent", "Registry changed during provisioning")
        owned_files(channel, {"Host.exe", "Host.exe.pending", "config.json", "native-host.json"})
        b.require(digest(b.HOST_BINARY) == j["host_sha256"], "Original native host build unavailable")
        wp.mkdir(b.CHANNELS)
        wp.mkdir(channel)
        for filename, expected in (("config.json", {"extension_id": eid}),
                                   ("native-host.json", manifest(eid, channel))):
            p = channel / filename
            if p.exists():
                b.require(b.read(p) == expected, "Unexpected provisioning file: " + filename)
            else:
                b.atomic(p, expected)
        binary = channel / "Host.exe"
        if binary.exists():
            b.require(digest(binary) == j["host_sha256"], "Unexpected provisioning binary")
        else:
            write_binary(binary, b.HOST_BINARY.read_bytes())
        (channel / "Host.exe.pending").unlink(missing_ok=True)
        verify_files(eid, channel, j)
        save(eid, j, "registering")
    verify_files(eid, channel, j)
    state = registry_state(eid, channel)
    b.require(state in ("absent", "empty", "exact"), "Registry conflict; preserve for inspection")
    if state != "exact":
        # An empty key may be the result of interruption after CreateKeyEx.
        # Only a previously journaled registering intent authorizes completion.
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, b.REG + b.name(eid), 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, None, 0, winreg.REG_SZ, str(channel / "native-host.json"))
    b.require(registry_state(eid, channel) == "exact", "Registration readback failed")
    clear(eid)
    return {"state": "provisioned", "id": eid, "host": b.name(eid), "manifest": str(channel / "native-host.json")}


RETIRE_FILES = {"Host.exe", "config.json", "native-host.json", "status.json",
                "connected.lock", "retiring.json", "last-request.json", "application-receipt.json"}


def retire(eid):
    channel = b.enrolled(eid)
    b.no_unreconciled_request(eid)
    b.require(load(eid) is None, "Lifecycle recovery required")
    b.require(registry_state(eid, channel) == "exact", "Registry conflict")
    # Refuse a currently leased channel before enumerating heartbeat temporaries.
    # The later marker and lease checks still protect against admission races.
    b.require(not b.lease_busy(channel), "Stop the enrolled worker before retirement")
    owned_files(channel, RETIRE_FILES)
    j = new_intent(eid, "retire", digest(channel / "Host.exe"))
    save(eid, j, "blocking")
    return resume_retire(eid, j, fresh=True)


def resume_retire(eid, j, fresh=False):
    channel = b.directory(eid)
    marker = channel / "retiring.json"
    expected = {"extension_id": eid, "token": j["token"]}
    if j["phase"] == "canceling":
        verify_files(eid, channel, j)
        b.require(registry_state(eid, channel) == "exact", "Registration changed during cancellation")
        if marker.exists():
            b.require(b.read(marker) == expected, "Retirement marker mismatch")
            marker.unlink()
        clear(eid)
        return {"state": "retirement_canceled", "id": eid, "retired": False}
    if j["phase"] == "blocking":
        verify_files(eid, channel, j)
        b.require(registry_state(eid, channel) == "exact", "Registration changed")
        owned_files(channel, RETIRE_FILES)
        if marker.exists():
            b.require(b.read(marker) == expected, "Retirement marker mismatch")
        else:
            b.atomic(marker, expected)
        if b.lease_busy(channel):
            # Fresh request is refused without disrupting a running worker.
            # Interrupted retirement remains explicit and can be resumed.
            if fresh:
                save(eid, j, "canceling")
                resume_retire(eid, j)
            raise RuntimeError("Stop the enrolled worker before retirement")
        save(eid, j, "unregistering")
    if j["phase"] == "unregistering":
        verify_files(eid, channel, j)
        b.require(b.read(marker) == expected, "Retirement marker mismatch")
        b.require(not b.lease_busy(channel), "Native connection lease active")
        state = registry_state(eid, channel)
        b.require(state in ("exact", "absent"), "Registry conflict; preserve for inspection")
        if state == "exact":
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, b.REG + b.name(eid))
        b.require(registry_state(eid, channel) == "absent", "Registry removal not verified")
        save(eid, j, "removing")
    b.require(registry_state(eid, channel) == "absent", "Registry changed after removal")
    if b.safe_existing(channel):
        owned_files(channel, RETIRE_FILES)
        b.require(not b.lease_busy(channel), "Native connection lease active")
        if marker.exists():
            b.require(b.read(marker) == expected, "Retirement marker mismatch")
        # Delete only known, journal-owned files. Preserve the admission marker
        # until last; after a partial removal, recovery accepts missing files.
        for p in channel.iterdir():
            if p != marker:
                p.unlink()
        marker.unlink(missing_ok=True)
        channel.rmdir()
    clear(eid)
    return {"state": "retired", "id": eid, "retired": True}


def recover(eid):
    j = load(eid)
    if j is None:
        return {"state": "idle"}
    if j["operation"] == "provision":
        return resume_provision(eid, j)
    return resume_retire(eid, j)
