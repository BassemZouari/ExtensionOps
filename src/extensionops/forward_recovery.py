"""One explicitly reviewed compatible fallback after exact health rejection.

Never restores the legacy artifact. Only a cooperating, current failed worker
can authorize the native forward handoff. No automatic retries or fallback loop.
"""
import json
import sys

import application as app
import application_policy as policy
import bridge as b
import lifecycle
import migration as m
import migration_runtime as mr
import migration_finalize as mf
import transaction as tx
import windows_paths as wp

def path(dest,tid):
    b.require(isinstance(tid,str) and tx.TXID.fullmatch(tid),"Invalid migration ID")
    return dest/"history"/(tid+"-forward.json")

def _report_refusal(j,r,current,result):
    """Best-effort diagnostic only; keep stdout, decisions and reads unchanged."""
    try:
        stream=sys.stderr
        if stream is None:return
        checks={"activation_acknowledged":bool(mr.runtime_matches(j,r["activation"],current)),
                "worker_boot_matches":"boot" in current and current["boot"]==r["worker"]["boot"],
                "rejected_health_current":result["state"]=="failed",
                "activate_hook_available":current.get("migration_activate") is True}
        diagnostic={"event":"forward_recovery_refused","checks":checks,
                    "outer_connected":current.get("connected") is True,
                    "outer_build_matches":current.get("build")==j["new"]["build"],
                    "outer_ack_matches":current.get("ack")==r["activation"]["nonce"],
                    "receipt_exact":result.get("receipt") is not None,
                    "receipt_worker_current":result.get("current_worker") is True,
                    "health_boot_matches_worker":r["health"]["boot"]==r["worker"]["boot"],
                    "health_expired":result.get("expired") is True}
        stream.write(json.dumps(diagnostic,sort_keys=True)+"\n")
        stream.flush()
    except Exception:
        # Logging failure cannot change the guard or its original exception.
        pass

def failure(dest,j,r):
    eid=j["new"]["id"]
    b.require(r is not None and r["phase"]=="health_intent","Rejected health required")
    b.require(b.managed_deployment(eid)==dest,"Managed ownership mismatch")
    channel=b.enrolled(eid)
    b.require(lifecycle.load(eid) is None and not any(wp.existing(channel/n) for n in ("request.json","retiring.json","command.lock")),"Conflicting native operation")
    b.require(app.read_request(channel)==r["health"],"Health mailbox changed")
    current=b.status_at(channel,eid)
    result=app.observation(channel,eid,r["health"])
    accepted=(mr.runtime_matches(j,r["activation"],current) and current["boot"]==r["worker"]["boot"]
              and result["state"]=="failed" and current.get("migration_activate") is True)
    if not accepted:_report_refusal(j,r,current,result)
    b.require(accepted,"Current cooperating worker with exact rejected health required")
    return result["receipt"]

def ready(dest,tid):
    j=m.load(dest)
    b.require(j["id"]==tid and j["phase"]=="published" and "forward" not in j,"Original published migration required")
    b.require(not wp.existing(path(dest,tid)) and not wp.existing(mf.path(dest,tid)),"Recovery or finalization already recorded")
    tx.verify(dest,dest/"extension",j["new"]);tx.verify(dest,dest/"previous",j["old"])
    b.require(b.read(dest/"staged.json")==j["new"],"Published metadata mismatch")
    r=mr.load(dest,j)
    return j,r,failure(dest,j,r)

def compatible(j,folder):
    declaration=policy.read(folder)
    b.require(declaration is not None and declaration["activation"]=="ordinary"
              and declaration["storage_format"]==j["to_format"],"Fallback must declare ordinary compatibility with target storage format")

def defer(dest,work,new,tid):
    j,r,receipt=ready(dest,tid)
    compatible(j,work)
    new=dict(new,artifact_sha256=tx.digest_tree(work),previous_retained=True)
    tx.checked_meta(dest,new)
    b.require(new["build"] not in (j["old"]["build"],j["new"]["build"]),"Distinct fallback build required")
    f={"schema":1,"phase":"deferred","migration":j,"runtime":r,"rejection":receipt,"work":work.name,"fallback":new}
    p=path(dest,tid);wp.mkdir(p.parent);b.atomic(p,f)
    return {"state":"fallback_deferred","artifact":new,"transaction_id":tid}

def load(dest,tid):
    f=b.read(path(dest,tid))
    b.require(isinstance(f,dict) and set(f)=={"schema","phase","migration","runtime","rejection","work","fallback"} and type(f["schema"]) is int and f["schema"]==1
              and f["phase"] in ("deferred","publishing","published"),"Invalid fallback record")
    j=f["migration"];r=f["runtime"];h=r["health"];receipt=f["rejection"]
    b.require(j["id"]==tid and j["phase"]=="published" and "forward" not in j and r["phase"]=="health_intent"
              and r["transaction_id"]==tid and r["candidate_sha256"]==j["new"]["artifact_sha256"],"Invalid fallback history binding")
    for meta in (j["old"],j["new"],f["fallback"]):tx.checked_meta(dest,meta)
    b.require(f["fallback"]["build"] not in (j["old"]["build"],j["new"]["build"]) and
              isinstance(f["work"],str) and f["work"].startswith("staging-") and tx.TXID.fullmatch(f["work"][8:]),"Invalid fallback identity")
    b.require(app.valid(h) and h["operation"]=="health" and h["transaction_id"]==tid and h["build"]==j["new"]["build"]
              and mr.runtime_matches(j,r["activation"],r["worker"]) and h["boot"]==r["worker"]["boot"]
              and mr.exact_health(j,h,dict(receipt,outcome="healthy")) and receipt["outcome"]=="failed","Invalid rejected health evidence")
    return f

def replacement(f):
    j=f["migration"]
    return dict(j,new=f["fallback"],work=f["work"],forward={"sender":j["new"],"request":f["runtime"]["health"],"receipt":f["rejection"]})

def publish(label,tid,digest,*,expected_eid=None):
    dest=tx.deployment_path(label);eid=b.eid_ok(b.read(dest/"identity.json")["id"])
    with tx.lock(dest),b.channel_lock(eid):
        b.require(expected_eid is None or eid==expected_eid,"Managed identity mismatch")
        f=load(dest,tid);j=f["migration"];new=f["fallback"];p=path(dest,tid)
        b.require(new["artifact_sha256"]==digest and j["new"]["id"]==eid and b.managed_deployment(eid)==dest,"Stale fallback binding")
        replacement_j=replacement(f)
        if f["phase"]=="published":
            b.require(m.load(dest)==replacement_j,"Published fallback changed")
            tx.verify(dest,dest/"extension",new);tx.verify(dest,dest/"previous",j["old"])
            tx.verify(dest,tx.archive_path(dest,j,"migration-failed"),j["new"])
            b.require(not wp.existing(dest/f["work"]) and b.read(dest/"staged.json")==new,"Published fallback metadata mismatch")
            return {"state":"fallback_published","artifact":new,"runtime_verified":False}
        b.require(m.load(dest) in (j,replacement_j),"Migration changed")
        target=dest/"extension";work=dest/f["work"];archive=tx.archive_path(dest,j,"migration-failed")
        tx.verify(dest,dest/"previous",j["old"])
        if f["phase"]=="deferred":
            b.require(not wp.existing(archive) and wp.existing(work),"Unexpected deferred fallback locations")
            tx.verify(dest,target,j["new"]);tx.verify(dest,work,new);compatible(j,work)
            b.require(failure(dest,j,mr.load(dest,j))==f["rejection"],"Health rejection changed")
            f=dict(f,phase="publishing");b.atomic(p,f)
        if wp.existing(work):
            tx.verify(dest,work,new);compatible(j,work)
            b.require(failure(dest,j,mr.load(dest,j))==f["rejection"],"Health rejection changed")
            if not wp.existing(archive):
                tx.verify(dest,target,j["new"]);target.rename(archive)
            tx.verify(dest,archive,j["new"])
            b.require(not wp.existing(target),"Ambiguous fallback location")
            work.rename(target)
        tx.verify(dest,target,new);compatible(j,target);tx.verify(dest,archive,j["new"])
        b.require(b.read(dest/"staged.json") in (j["new"],new),"Fallback metadata changed")
        b.atomic(dest/"staged.json",new)
        if wp.existing(dest/mr.NAME):
            b.require(mr.load(dest,j)==f["runtime"],"Failed runtime journal changed")
            (dest/mr.NAME).unlink()
        b.atomic(dest/"transaction.json",replacement_j)
        f=dict(f,phase="published");b.atomic(p,f)
        return {"state":"fallback_published","artifact":new,"runtime_verified":False}

def sender_proof(dest,j):
    f=load(dest,j["id"])
    b.require(f["phase"]=="published" and replacement(f)==j,"Fallback publication incomplete")
    tx.verify(dest,tx.archive_path(dest,j,"migration-failed"),f["migration"]["new"])
    b.require(failure(dest,f["migration"],f["runtime"])==f["rejection"],"Current health rejection changed")
    return j["forward"]["request"]
