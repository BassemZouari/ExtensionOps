"""Internal migration resumption and crash-reconcilable commit.

The permanent history record precedes mailbox changes and is retained after
commit. No legacy restoration, replay, or inferred current application health.
"""
import application as app
import bridge as b
import lifecycle
import migration as m
import migration_runtime as mr
import transaction as tx
import windows_paths as wp

def path(dest,tid):
    b.require(isinstance(tid,str) and tx.TXID.fullmatch(tid),"Invalid migration ID")
    return dest/"history"/(tid+"-migration.json")

def exact_resume(j,r,receipt):
    return (isinstance(receipt,dict) and set(receipt)=={"extension_id","operation","nonce","transaction_id","boot","build","outcome","seen"}
            and receipt["extension_id"]==j["new"]["id"] and receipt["outcome"]=="resumed"
            and all(receipt[k]==r[k] for k in ("operation","nonce","transaction_id","boot","build"))
            and type(receipt["seen"]) is int and receipt["seen"]<=r["expires"])

def load(dest,tid,digest):
    p=path(dest,tid)
    if not wp.existing(p):return None
    f=b.read(p)
    b.require(isinstance(f,dict) and set(f)=={"schema","phase","migration","runtime","resume","receipt"} and
              type(f["schema"]) is int and f["schema"]==1 and f["phase"] in ("resume_intent","resumed","committed"),"Invalid finalization record")
    j=f["migration"];r=f["runtime"];q=f["resume"]
    b.require(j["schema"]==2 and j["phase"]=="published" and j["id"]==tid and j["new"]["artifact_sha256"]==digest,"Finalization binding mismatch")
    for key in ("old","new"):tx.checked_meta(dest,j[key])
    b.require(r["phase"]=="healthy" and r["transaction_id"]==tid and r["candidate_sha256"]==digest
              and mr.runtime_matches(j,r["activation"],r["worker"]) and mr.exact_health(j,r["health"],r["receipt"])
              and r["health"]["boot"]==r["worker"]["boot"] and r["health"]["build"]==j["new"]["build"]
              and r["health"]["transaction_id"]==tid and r["health"]["operation"]=="health","Invalid historical health")
    b.require(app.valid(q) and q["operation"]=="resume" and q["transaction_id"]==tid and
              q["boot"]==r["worker"]["boot"] and q["build"]==j["new"]["build"],"Invalid resume intent")
    b.require(f["receipt"] is None if f["phase"]=="resume_intent" else exact_resume(j,q,f["receipt"]),"Invalid resumption receipt")
    return f

def execute(action,label,tid,digest,timeout=30,*,expected_eid=None):
    b.require(action in ("resume","observe","commit"),"Invalid finalization action")
    dest=tx.deployment_path(label);eid=b.eid_ok(b.read(dest/"identity.json")["id"])
    with tx.lock(dest),b.channel_lock(eid):
        b.require(expected_eid is None or eid==expected_eid,"Managed identity mismatch")
        b.require(b.managed_deployment(eid)==dest,"Managed ownership mismatch")
        p=path(dest,tid);f=load(dest,tid,digest)
        if not wp.existing(dest/"transaction.json"):
            b.require(f is not None and f["phase"]=="committed","No migration awaiting finalization")
            return {"state":"committed","historical":True,"artifact":dict(f["migration"]["new"],previous_retained=False)}
        j=m.load(dest)
        b.require(j["phase"]=="published" and j["id"]==tid and j["new"]["artifact_sha256"]==digest and j["new"]["id"]==eid,"Stale migration binding")
        tx.verify(dest,dest/"extension",j["new"])
        channel=b.enrolled(eid)
        b.require(lifecycle.load(eid) is None and not any(wp.existing(channel/n) for n in ("request.json","retiring.json","command.lock")),"Conflicting native operation")
        mail=app.read_request(channel)
        if f is None:
            b.require(action=="resume","Explicit resume required")
            r=mr.load(dest,j)
            b.require(r is not None and r["phase"]=="healthy" and mail==r["health"],"Verified health required")
            current=b.status_at(channel,eid)
            result=app.observation(channel,eid,mail)
            b.require(mr.runtime_matches(j,r["activation"],current) and current["boot"]==r["worker"]["boot"]
                      and result["state"]=="healthy" and result["receipt"]==r["receipt"],"Current exact health required")
            tx.verify(dest,dest/"previous",j["old"])
            b.require(b.read(dest/"staged.json")==j["new"],"Published metadata mismatch")
            q=mr.request("resume",tid,current,timeout)
            f={"schema":1,"phase":"resume_intent","migration":j,"runtime":r,"resume":q,"receipt":None}
            wp.mkdir(p.parent);b.atomic(p,f)
            b.require(app.read_request(channel)==mail,"Health mailbox changed")
            b.atomic(channel/app.REQUEST,q)
            return {"state":"resume_dispatched","committed":False}
        b.require(f["migration"]==j,"Migration journal changed")
        b.require(action!="resume","Resume already recorded; observe only")
        q=f["resume"]
        if f["phase"]=="resume_intent":
            b.require(mail in (f["runtime"]["health"],q),"Resume mailbox changed")
            result=app.observation(channel,eid,q) if mail==q else {"state":"uncertain","receipt":None}
            if result["state"]!="resumed" or not exact_resume(j,q,result["receipt"]):
                return {"state":"resume_"+result["state"],"committed":False}
            f=dict(f,phase="resumed",receipt=result["receipt"]);b.atomic(p,f)
        if action=="observe":
            return {"state":f["phase"],"committed":False,"historical_resume":True}
        # Exact persisted successful resume permits disk-only reconciliation.
        # Never claim that the worker is currently healthy after interruption.
        b.require(mail is None or mail==q,"Resume mailbox changed")
        archive=tx.archive_path(dest,j,"migration-legacy")
        previous=dest/"previous"
        if wp.existing(previous):
            b.require(not wp.existing(archive),"Ambiguous legacy archive")
            tx.verify(dest,previous,j["old"]);previous.rename(archive)
        tx.verify(dest,archive,j["old"])
        meta=dict(j["new"],previous_retained=False)
        b.require(b.read(dest/"staged.json") in (j["new"],meta),"Migration metadata changed")
        b.atomic(dest/"staged.json",meta)
        if wp.existing(dest/mr.NAME):
            b.require(mr.load(dest,j)==f["runtime"],"Runtime journal changed")
            (dest/mr.NAME).unlink()
        if mail is not None:
            b.require(app.read_request(channel)==q,"Resume mailbox changed")
            (channel/app.REQUEST).unlink()
        f=dict(f,phase="committed");b.atomic(p,f)
        # Last mutation: until this unlink, ordinary deployment remains fenced.
        (dest/"transaction.json").unlink()
        return {"state":"committed","historical":False,"artifact":meta,"application_resume_verified":True}
