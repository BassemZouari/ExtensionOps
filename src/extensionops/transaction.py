"""Journaled development deployment; never opens a browser or sends GUI input."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import re
import stat
import sys
sys.dont_write_bytecode=True  # never write bytecode beside verified installed sources
import time

import bridge as b
import windows_paths as wp

ROOT = b.ROOT / "deployments"
DIGEST = re.compile(r"^[a-f0-9]{64}$")
TXID = re.compile(r"^[a-f0-9]{32}$")
BOOT = TXID

def require(ok, msg):
    b.require(ok, msg)

def safe(path):
    return wp.existing(path)

def existing(path):
    return wp.existing(path)

def deployment_path(label):
    require(isinstance(label, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", label), "Invalid deployment label")
    dest = ROOT / label
    require(existing(ROOT) and ROOT.is_dir(), "Managed root unavailable")
    require(existing(dest) and dest.is_dir(), "Deployment unavailable")
    import ownership
    return ownership.resolve(dest)

@contextmanager
def lock(dest,*,guard=None):
    """Kernel-owned byte-range lock automatically released on process death."""
    if guard is not None:
        require(guard.dest==dest,"Legacy guard workspace mismatch");guard.verify()
    elif existing(dest/"command.lock"):
        import ownership
        pair=ownership.record(ROOT/dest.name)
        require(pair is not None and pair[1]==dest and pair[0]["phase"]=="ready" and "guard" in pair[0],"Legacy deployment lock present; reconcile manually")
    # Recheck guarded ownership even if a legacy writer has removed its lock.
    elif dest.parent!=ROOT and existing(ROOT/dest.name/"adoption.json"):
        import ownership
        ownership.resolve(ROOT/dest.name)
    p = dest / "deployment.lock"
    existing(p)
    with p.open("a+b") as f:
        if f.seek(0, os.SEEK_END) == 0:
            f.write(b"\0")
            f.flush()
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as e:
            raise RuntimeError("Deployment busy") from e
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

def digest_tree(folder, *, wrapper_override=None, deadline=None):
    require(existing(folder) and folder.is_dir(), "Artifact directory unavailable")
    files = []
    inspected = 0
    def budget():
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("Artifact diagnostic budget exceeded")
    # Incremental enumeration propagates access errors. os.walk's default
    # onerror=None silently skips unreadable directories, which is not an
    # acceptable integrity check. Keep the existing sorted relative-path hash.
    dirs = [folder]
    total_bytes = 0
    while dirs:
        budget()
        parent = dirs.pop()
        require(safe(parent) and parent.is_dir(), "Artifact directory changed")
        with os.scandir(parent) as children:
            for child in children:
                budget()
                inspected += 1
                if deadline is not None:
                    require(inspected <= 10000, "Diagnostic tree entry limit exceeded")
                p = Path(child.path)
                require(safe(p), "Artifact reparse point refused")
                if child.is_dir(follow_symlinks=False):
                    dirs.append(p)
                else:
                    require(child.is_file(follow_symlinks=False), "Artifact file changed")
                    files.append(p)
                    require(len(files) <= 10000, "Unexpected artifact file count")
                    total_bytes += p.stat().st_size
                    require(total_bytes <= 260*1024*1024, "Artifact exceeds size limit")
    require(files, "Unexpected artifact file count")
    digest = hashlib.sha256()
    actual_bytes = 0
    for p in sorted(files, key=lambda x: x.relative_to(folder).as_posix()):
        relative=p.relative_to(folder).as_posix()
        budget()
        if deadline is None or (relative=="local-dev-reload.js" and wrapper_override is not None):
            data=wrapper_override if relative=="local-dev-reload.js" and wrapper_override is not None else p.read_bytes()
            content_digest=hashlib.sha256(data).digest()
        else:
            # Stream diagnostic reads, preserving the exact existing digest.
            # Recheck byte and time limits if a file grows after enumeration.
            h=hashlib.sha256()
            with p.open("rb") as f:
                while True:
                    budget()
                    chunk=f.read(1024*1024)
                    if not chunk:break
                    actual_bytes+=len(chunk)
                    require(actual_bytes<=260*1024*1024,"Artifact exceeds size limit")
                    h.update(chunk)
            content_digest=h.digest()
        digest.update(relative.encode("utf8") + b"\0" + content_digest)
    return digest.hexdigest()

def checked_meta(dest, meta):
    require(isinstance(meta, dict), "Invalid artifact metadata")
    require(meta.get("deployment") == dest.name and meta.get("path") == str(dest / "extension"), "Metadata path mismatch")
    ident = b.read(dest / "identity.json")
    require(b.eid_ok(meta.get("id")) == ident.get("id"), "Metadata identity mismatch")
    require(isinstance(meta.get("build"), str) and DIGEST.fullmatch(meta["build"]), "Invalid build marker")
    require(isinstance(meta.get("artifact_sha256"), str) and DIGEST.fullmatch(meta["artifact_sha256"]), "Missing artifact digest; legacy deployment requires migration")
    return meta

def verify(dest, folder, meta):
    checked_meta(dest, meta)
    require(digest_tree(folder) == meta["artifact_sha256"], "Artifact digest mismatch: " + folder.name)
    require(b.read(folder / "manifest.json").get("name") == meta.get("name"), "Manifest name mismatch")

def journal(dest):
    p = dest / "transaction.json"
    if not existing(p):
        return None
    j = b.read(p)
    require(not isinstance(j,dict) or j.get("schema")!=2,"Migration transaction retained; ordinary deployment and rollback refused")
    require(isinstance(j, dict) and j.get("schema") == 1 and isinstance(j.get("id"), str) and TXID.fullmatch(j["id"]), "Invalid transaction journal")
    require(j.get("phase") in ("prepared", "staged", "activating", "committing", "rolling_back", "rollback_pending", "rollback_verified"), "Unknown transaction phase")
    require(j.get("work") == "staging-" + j["id"], "Invalid staged directory identity")
    checked_meta(dest, j.get("new"))
    if j.get("old") is not None:
        checked_meta(dest, j["old"])
        require(j["old"]["build"] != j["new"]["build"], "Ambiguous transaction builds")
    else:
        require(j["phase"] in ("prepared", "committing"), "Initial deployment has no rollback target")
    return j

def save(dest, j, phase):
    j["phase"] = phase
    b.atomic(dest / "transaction.json", j)

def archive_path(dest, j, suffix):
    history = dest / "history"
    wp.mkdir(history)
    return history / (j["id"] + "-" + suffix)

def commit_disk(dest, j):
    target, previous = dest / "extension", dest / "previous"
    verify(dest, target, j["new"])
    if j["old"] is not None:
        receipt = j.get("activation_receipt", {})
        require(receipt.get("runtime_verified") is True and receipt.get("build") == j["new"]["build"] and receipt.get("id") == j["new"]["id"], "Missing exact activation receipt")
    if j["old"] is not None:
        archive = archive_path(dest, j, "previous")
        if existing(previous):
            require(not existing(archive), "Ambiguous prior artifact archive")
            verify(dest, previous, j["old"])
            previous.rename(archive)
        verify(dest, archive, j["old"])
    else:
        require(not existing(previous), "Unexpected previous artifact")
    meta = dict(j["new"], previous_retained=False)
    b.atomic(dest / "staged.json", meta)
    (dest / "transaction.json").unlink()
    return {"state": "committed", "artifact": meta, "runtime_verified": j["old"] is not None}

def swapped(dest):
    """True once the candidate occupies the live directory (or a swap began).
    Releases up to 0.2.0-rc.8 swapped while staging; current releases swap
    only during activation. Both layouts remain recoverable."""
    return existing(dest / "previous")

def swap(dest, j):
    """Idempotently move the live artifact to previous/ and the candidate into place."""
    target, previous, work = dest / "extension", dest / "previous", dest / j["work"]
    if not existing(previous):
        verify(dest, target, j["old"])
        verify(dest, work, j["new"])
        target.rename(previous)
    verify(dest, previous, j["old"])
    if not existing(target):
        verify(dest, work, j["new"])
        work.rename(target)
    require(not existing(work), "Ambiguous candidate location")
    verify(dest, target, j["new"])
    b.atomic(dest / "staged.json", j["new"])

def staged_folders(dest, j):
    """(live old artifact, candidate) for a staged update in either layout."""
    if swapped(dest):
        return dest / "previous", dest / "extension"
    return dest / "extension", dest / j["work"]

def finish_prepared(dest, j):
    target, previous, work = dest / "extension", dest / "previous", dest / j["work"]
    # Validate before any rename, including recovery of a previously journaled
    # ordinary transaction. A candidate may already be on disk after a crash.
    import application_policy as policy
    old_folder=(previous if existing(previous) else target) if j["old"] is not None else None
    new_folder=work if existing(work) else target
    if old_folder is not None:verify(dest,old_folder,j["old"])
    verify(dest,new_folder,j["new"])
    policy.ordinary(old_folder,new_folder)
    if j["old"] is None:
        require(not existing(previous), "Unexpected previous artifact")
        if not existing(target):
            verify(dest, work, j["new"])
            work.rename(target)
        require(not existing(work), "Ambiguous candidate location")
        verify(dest, target, j["new"])
        save(dest, j, "committing")
        return commit_disk(dest, j)["artifact"]
    if swapped(dest):
        # Complete a swap that an older release began while staging.
        swap(dest, j)
    # The candidate stays inert beside the live artifact until activation:
    # a browser restart or an unactivated stage keeps running the old build.
    save(dest, j, "staged")
    return j["new"]

def prepare(dest, work, new):
    """Called under deployment lock after building and validating a candidate."""
    require(journal(dest) is None and not existing(dest / "previous"), "Unreconciled transaction")
    old = b.read(dest / "staged.json") if existing(dest / "staged.json") else None
    if old is not None:
        verify(dest, dest / "extension", old)
        require(old["build"] != new["build"], "Artifact build is unchanged")
    else:
        require(not existing(dest / "extension"), "Existing artifact without metadata")
    import application_policy as policy
    policy.ordinary(dest/"extension" if old is not None else None,work)
    new = dict(new, artifact_sha256=digest_tree(work), previous_retained=old is not None)
    checked_meta(dest, new)
    txid = work.name.removeprefix("staging-")
    require(TXID.fullmatch(txid), "Invalid candidate directory")
    j = {"schema": 1, "id": txid, "work": work.name, "old": old, "new": new}
    save(dest, j, "prepared")
    return finish_prepared(dest, j)

def wait_connected(eid, timeout):
    deadline = time.monotonic() + timeout
    while True:
        status = b.status(eid)
        if status.get("connected"):
            return status
        if time.monotonic() >= deadline:
            raise RuntimeError("Development worker disconnected; no GUI fallback")
        time.sleep(.25)

def reject_candidate(dest, j):
    """Archive a candidate that never reached the live directory."""
    work, rejected = dest / j["work"], archive_path(dest, j, "rejected")
    if existing(work):
        require(not existing(rejected), "Ambiguous rejected artifact archive")
        verify(dest, work, j["new"])
        work.rename(rejected)
    verify(dest, rejected, j["new"])

def discarded(dest, j):
    """An interrupted discard already archived the never-activated candidate."""
    return (not swapped(dest) and not existing(dest / j["work"])
            and existing(dest / "history" / (j["id"] + "-rejected")))

def discard_candidate(dest, j):
    """Archive a candidate that never reached the live directory and clear the
    journal. It never ran, so it is archived even if it changed after staging
    (antivirus, an editor, disk errors); only the live artifact must verify.
    Idempotent after interruption."""
    work, rejected = dest / j["work"], archive_path(dest, j, "rejected")
    if existing(work):
        require(not existing(rejected), "Ambiguous rejected artifact archive")
        work.rename(rejected)
    verify(dest, dest / "extension", j["old"])
    require(b.read(dest / "staged.json") == j["old"], "Live artifact metadata mismatch")
    (dest / "transaction.json").unlink()
    return {"state": "rolled_back", "disk_restored": True, "runtime_verified": False,
            "runtime_changed": False, "verification": "candidate_never_activated",
            "artifact": dict(j["old"], previous_retained=False)}

def restore_disk(dest, j):
    target, previous = dest / "extension", dest / "previous"
    rejected = archive_path(dest, j, "rejected")
    if existing(previous):
        verify(dest, previous, j["old"])
        if existing(target) and not existing(rejected):
            verify(dest, target, j["new"])
            target.rename(rejected)
        if not existing(rejected):
            # Interrupted swap: the candidate never reached the live directory.
            reject_candidate(dest, j)
        verify(dest, rejected, j["new"])
        require(not existing(target), "Ambiguous rollback artifact location")
        previous.rename(target)
    else:
        reject_candidate(dest, j)
    require(not existing(dest / j["work"]), "Ambiguous candidate location")
    verify(dest, target, j["old"])
    b.atomic(dest / "staged.json", dict(j["old"], previous_retained=False))
    j["restored_at"] = int(time.time())
    save(dest, j, "rollback_pending")

def fresh_reconnect(j, observed):
    """A distinct live worker with an advancing post-restore heartbeat suffices.

    This avoids restarting a worker that was just explicitly recovered.
    If prior boot identity is missing or evidence is ambiguous, fall back to
    a nonce-acknowledged native reload rather than guessing.
    """
    old = j["old"]
    prior = j.get("prior_boots", [])
    boot = observed.get("boot")
    seen = observed.get("seen")
    restored_at = j.get("restored_at")
    if not (isinstance(prior, list) and prior and
            isinstance(boot, str) and BOOT.fullmatch(boot) and boot not in prior and
            observed.get("extension_id") == old["id"] and observed.get("build") == old["build"] and
            isinstance(seen, int) and isinstance(restored_at, int) and seen >= restored_at):
        return None
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        latest = b.status(old["id"])
        if (latest.get("connected") and latest.get("extension_id") == old["id"] and
                latest.get("boot") == boot and latest.get("build") == old["build"] and
                isinstance(latest.get("seen"), int) and latest["seen"] > seen):
            return {"id":old["id"], "build":old["build"], "runtime_verified":True,
                    "verification":"fresh_reconnected_worker", "boot":boot}
        time.sleep(.2)
    return None

def finish_rollback(dest, j, timeout):
    if j["phase"] == "rolling_back":
        restore_disk(dest, j)
    if j["phase"] == "rollback_pending":
        verify(dest, dest / "extension", j["old"])
        try:
            # A fresh acknowledgement is required even if the old build is
            # already reported. A disconnected worker cannot self-reload.
            status = wait_connected(j["old"]["id"], min(5, timeout))
            require(status.get("build") in (j["old"]["build"], j["new"]["build"]), "Unexpected running build; refusing rollback reload")
            result = fresh_reconnect(j, status) or b._reload_locked(j["old"]["id"], j["old"]["build"], timeout)
            require(isinstance(result, dict) and result.get("runtime_verified") is True and result.get("build") == j["old"]["build"] and result.get("id") == j["old"]["id"], "Rollback runtime verification failed")
        except Exception as e:
            return {"state": "rollback_pending", "disk_restored": True, "runtime_verified": False, "error": str(e)}
        j["rollback_receipt"] = result
        save(dest, j, "rollback_verified")
    receipt = j.get("rollback_receipt", {})
    require(receipt.get("runtime_verified") is True and receipt.get("build") == j["old"]["build"] and receipt.get("id") == j["old"]["id"], "Missing exact rollback receipt")
    verify(dest, dest / "extension", j["old"])
    verify(dest, archive_path(dest, j, "rejected"), j["new"])
    (dest / "transaction.json").unlink()
    return {"state": "rolled_back", "disk_restored": True, "runtime_verified": True, "verification": receipt.get("verification", "nonce_acknowledged_reload"), "artifact": dict(j["old"], previous_retained=False)}

def rollback(dest, j, timeout):
    require(j["old"] is not None, "No prior deployment")
    # Refuse even manual rollback after a declared incompatible migration.
    # In-progress disk restoration is only reachable from an accepted ordinary transaction.
    if j["phase"] == "prepared":
        finish_prepared(dest, j)
    if j["phase"] in ("staged", "activating") and not swapped(dest):
        # Nothing live changed (never activated, or activation stopped before
        # the first rename, so no reload was requested): keep the running build.
        return discard_candidate(dest, j)
    if j["phase"] == "staged" or (j["phase"] == "activating" and swapped(dest)
                                  and existing(dest / "extension") and not existing(dest / j["work"])):
        # Refuse even manual rollback after a declared incompatible migration.
        import application_policy as policy
        old_folder, new_folder = staged_folders(dest, j)
        verify(dest, old_folder, j["old"]); verify(dest, new_folder, j["new"])
        policy.rollback(old_folder, new_folder)
    if j["phase"] in ("staged", "activating"):
        prior = set(j.get("prior_boots", []))
        try:
            boot = b.status(j["old"]["id"]).get("boot")
            if isinstance(boot, str) and BOOT.fullmatch(boot):
                prior.add(boot)
        except Exception:
            # No enrolled/connected worker is also a legitimate reason to
            # restore disk while leaving runtime recovery pending.
            pass
        j["prior_boots"] = sorted(prior)
        save(dest, j, "rolling_back")
    require(j["phase"] in ("rolling_back", "rollback_pending", "rollback_verified"), "Cannot roll back committed transaction")
    return finish_rollback(dest, j, timeout)

def unchanged_staged(dest, j, error):
    """Return an activation that stopped before the first rename to staged."""
    j.pop("prior_boots", None)
    save(dest, j, "staged")
    return {"state": "staged", "runtime_verified": False, "changed": False,
            "activation_error": str(error) + "; nothing changed: retry, or roll back to discard the candidate"}

def failed_activation(dest, j, error, timeout):
    try:
        b.no_unreconciled_request(j["new"]["id"])
        outcome = rollback(dest, j, timeout)
    except Exception as refused:
        current = journal(dest)
        return {"state": current["phase"] if current else "unknown", "runtime_verified": False,
                "activation_error": str(error), "recovery_required": str(refused)}
    return dict(outcome, activation_error=str(error))

def activate(dest, j, timeout):
    require(j and j["phase"] == "staged" and j["old"] is not None, "No staged update awaiting activation")
    require(not discarded(dest, j), "Candidate was discarded by an interrupted rollback; run deploy recover")
    old_folder, new_folder = staged_folders(dest, j)
    verify(dest, old_folder, j["old"])
    verify(dest, new_folder, j["new"])
    import application_policy as policy
    policy.ordinary(old_folder, new_folder)
    # Preconditions first: a closed browser or an unexpected worker leaves the
    # staged candidate and the live artifact exactly as they were.
    try:
        status = wait_connected(j["new"]["id"], min(5, timeout))
        require(status.get("build") in (j["old"]["build"], j["new"]["build"]), "Unexpected running build")
    except Exception as e:
        return {"state": "staged", "runtime_verified": False, "changed": False,
                "activation_error": str(e) + "; nothing changed: open the browser profile with the extension enabled, then retry"}
    boot = status.get("boot")
    if isinstance(boot, str) and BOOT.fullmatch(boot):
        j["prior_boots"] = [boot]
    save(dest, j, "activating")
    try:
        swap(dest, j)
    except Exception as e:
        if not swapped(dest):
            # The live directory never moved and no reload was requested.
            return unchanged_staged(dest, j, e)
        return failed_activation(dest, j, e, timeout)
    try:
        result = b._reload_locked(j["new"]["id"], j["new"]["build"], timeout)
        require(isinstance(result, dict) and result.get("runtime_verified") is True and result.get("build") == j["new"]["build"] and result.get("id") == j["new"]["id"], "Candidate runtime verification failed")
    except Exception as e:
        return failed_activation(dest, j, e, timeout)
    j["activation_receipt"] = result
    save(dest, j, "committing")
    return commit_disk(dest, j)

def recover(dest, j, timeout):
    if j is None:
        return {"state": "idle"}
    if j["phase"] == "prepared":
        artifact = finish_prepared(dest, j)
        return {"state": "staged" if j["old"] is not None else "committed", "artifact": artifact}
    if j["phase"] in ("staged", "activating") and discarded(dest, j):
        return discard_candidate(dest, j)
    if j["phase"] == "activating" and not swapped(dest):
        # Interrupted before the first rename: nothing live changed and no
        # reload was requested. Keep the candidate staged for a retry.
        j.pop("prior_boots", None)
        save(dest, j, "staged")
    if j["phase"] == "staged":
        old_folder, new_folder = staged_folders(dest, j)
        verify(dest, old_folder, j["old"])
        verify(dest, new_folder, j["new"])
        return {"state": "staged", "changed": False, "artifact": j["new"]}
    if j["phase"] == "committing":
        return commit_disk(dest, j)
    # Interrupted activation has uncertain outcome. Prefer rollback rather
    # than inferring success from an old or unrelated acknowledgement.
    return rollback(dest, j, timeout)

def reload_current(dest, eid, expected_build, timeout):
    require(journal(dest) is None and not existing(dest/"previous"),"Pending deployment transaction")
    require(not existing(dest/"migration-runtime.json"),"Pending migration runtime")
    require(not any(entry.name.startswith("staging-") for entry in dest.iterdir()),"Unreconciled staging directory")
    import stage
    ident=b.read(dest/"identity.json")
    require(stage.identity(ident["key"])==eid,"Deployment key identity mismatch")
    meta=b.read(dest/"staged.json")
    checked_meta(dest,meta)
    require(meta["id"]==eid and meta["build"]==expected_build,"Expected build mismatch")
    require(meta.get("previous_retained") is False,"Uncommitted deployment metadata")
    verify(dest,dest/"extension",meta)
    require(b.read(dest/"extension"/"manifest.json").get("key")==ident["key"],"Installed manifest key mismatch")
    b.no_unreconciled_request(eid)
    result=b._reload_locked(eid,expected_build,timeout,expected_current_build=expected_build)
    require(isinstance(result,dict) and result.get("runtime_verified") is True and
            result.get("id")==eid and result.get("build")==expected_build,
            "Same-build runtime verification failed")
    return result

def execute(action,label,timeout=30,*,authorized_id=None,expected_transaction=None,expected_digest=None,expected_build=None):
    """Single CLI/MCP transaction boundary. Exact scope and stale guards precede mutation."""
    require(action in ("status","activate","rollback","recover","reload"),"Unsupported deployment operation")
    require(type(timeout) is int and 5<=timeout<=90,"Timeout must be 5..90 seconds")
    require((action=="reload" and authorized_id is None and isinstance(expected_build,str) and DIGEST.fullmatch(expected_build))
            or (action!="reload" and expected_build is None),"Exact build required only for CLI reload")
    dest=deployment_path(label)
    ident=b.read(dest/"identity.json")
    eid=b.eid_ok(ident.get("id"))
    if authorized_id is not None:
        require(eid==authorized_id,"Deployment identity not authorized for this task")
    with lock(dest), b.channel_lock(eid):
        require(b.read(dest/"identity.json")==ident,"Deployment identity changed")
        if action=="reload":
            require(b.managed_deployment(eid)==dest,"Ambiguous or mismatched managed deployment")
        if authorized_id is not None:
            require(b.managed_deployment(eid)==dest,"Ambiguous or mismatched managed deployment")
        j=journal(dest)
        if action=="status":
            return {"state":j["phase"] if j else "idle","transaction":j}
        if action=="reload":return reload_current(dest,eid,expected_build,timeout)
        if authorized_id is not None:
            require(j is not None and j["id"]==expected_transaction and
                    j["new"]["artifact_sha256"]==expected_digest,
                    "Stale transaction or candidate digest; inspect status again")
        channel=b.directory(eid)
        prior=None
        if (channel/"request.json").exists() and action in ("recover","rollback"):
            prior=b._reconcile_locked(eid)
            require(prior["state"]!="pending","Prior reload still pending; retry recovery after expiry")
        b.no_unreconciled_request(eid)
        if action=="activate":return activate(dest,j,timeout)
        if action=="rollback":
            require(j is not None,"No pending transaction")
            return rollback(dest,j,timeout)
        result=recover(dest,j,timeout)
        return prior if j is None and prior is not None else result

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("status", "activate", "rollback", "recover", "reload"))
    p.add_argument("deployment")
    p.add_argument("--build", dest="expected_build")
    p.add_argument("--timeout", type=int, default=30)
    a = p.parse_args()
    try:
        require(5 <= a.timeout <= 90, "Timeout must be 5..90 seconds")
        result=execute(a.action,a.deployment,a.timeout,expected_build=a.expected_build)
        ok = result.get("state") not in ("rollback_pending","expired_uncertain") and not result.get("activation_error")
        print(json.dumps({"ok": ok, "result": result}), flush=True)
        return 0 if ok else 1
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}), flush=True)
        return 1

if __name__ == "__main__":
    sys.exit(main())
