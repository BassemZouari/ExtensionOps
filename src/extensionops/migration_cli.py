"""Explicit local application migration phases (no automatic advance or replay)."""
import argparse
import json
from pathlib import Path
import sys
sys.dont_write_bytecode=True  # never write bytecode beside verified installed sources
import application as app
import bridge as b
import forward_recovery as fr
import migration as m
import migration_finalize as mf
import migration_runtime as mr
import stage as st
import transaction as tx
import windows_paths as wp

ACTIONS=("status","prepare","cancel-preparation","defer","publish","activate","observe-runtime","health","rebind-runtime",
         "fallback-defer","fallback-publish","resume","observe-resume","commit")
BUILD_ACTIONS=("prepare","cancel-preparation")
SOURCE_ACTIONS=("defer","fallback-defer")
DIGEST_ACTIONS=("publish","activate","observe-runtime","health","rebind-runtime","fallback-publish","resume","observe-resume","commit")

def status(label,eid,tid):
    """Report durable phases and current mailbox observation without advancing."""
    dest=tx.deployment_path(label)
    with tx.lock(dest),b.channel_lock(eid):
        b.require(b.read(dest/"identity.json")["id"]==eid and b.managed_deployment(eid)==dest,"Managed identity mismatch")
        result={"deployment":label,"extension_id":eid,"transaction_id":tid,
                "migration_phase":None,"runtime_phase":None,"fallback_phase":None,"finalization_phase":None,
                "candidate_sha256":None,"fallback_sha256":None,"mailbox":None}
        if wp.existing(dest/"transaction.json"):
            j=m.load(dest)
            b.require(j["id"]==tid,"Different migration transaction retained")
            result.update(migration_phase=j["phase"],candidate_sha256=j["new"]["artifact_sha256"],
                          from_format=j["from_format"],to_format=j["to_format"])
            if wp.existing(fr.path(dest,tid)):
                f=fr.load(dest,tid)
                result.update(fallback_phase=f["phase"],fallback_sha256=f["fallback"]["artifact_sha256"])
            if wp.existing(dest/mr.NAME):
                # During interrupted fallback publication, the original
                # runtime evidence can still be present. Validate its binding.
                r=mr.load(dest,j)
                result["runtime_phase"]=r["phase"]
            if wp.existing(mf.path(dest,tid)):
                f=mf.load(dest,tid,j["new"]["artifact_sha256"])
                result["finalization_phase"]=f["phase"]
        elif wp.existing(mf.path(dest,tid)):
            raw=b.read(mf.path(dest,tid))
            digest=raw["migration"]["new"]["artifact_sha256"]
            f=mf.load(dest,tid,digest)
            b.require(f["phase"]=="committed","Incomplete finalization without migration journal")
            return dict(result,state="committed",candidate_sha256=digest,finalization_phase="committed",historical=True)
        else:
            b.require(not wp.existing(fr.path(dest,tid)) and not wp.existing(dest/mr.NAME),"Orphan migration evidence")
        channel=b.enrolled(eid)
        q=app.read_request(channel)
        if q is not None:
            b.require(q["transaction_id"]==tid,"Different application transaction retained")
            o=app.observation(channel,eid,q)
            result["mailbox"]={"operation":q["operation"],"nonce":q["nonce"],"build":q["build"],
                               "state":o["state"],"expired":o["expired"],"current_worker":o["current_worker"]}
        result["state"]="retained" if result["migration_phase"] or q is not None else "idle"
        return result

def execute(action,label,eid,tid,*,build=None,source=None,digest=None,timeout=30):
    b.require(action in ACTIONS,"Unknown migration action")
    b.eid_ok(eid)
    b.require(isinstance(tid,str) and tx.TXID.fullmatch(tid),"Exact transaction ID required")
    b.require(type(timeout) is int and 5<=timeout<=90,"Timeout must be 5..90 seconds")
    b.require((build is not None)==(action in BUILD_ACTIONS),"Build required only for preparation/cancellation")
    b.require((source is not None)==(action in SOURCE_ACTIONS),"Source required only for deferred staging")
    b.require((digest is not None)==(action in DIGEST_ACTIONS),"Exact candidate digest required for this phase")
    if build is not None:b.require(isinstance(build,str) and tx.DIGEST.fullmatch(build),"Invalid build")
    if digest is not None:b.require(isinstance(digest,str) and tx.DIGEST.fullmatch(digest),"Invalid candidate digest")
    if action=="status":return status(label,eid,tid)
    dest=tx.deployment_path(label)
    b.require(b.read(dest/"identity.json")["id"]==eid,"Managed identity mismatch")
    if action=="prepare":
        return app.execute("prepare",label,tid,build,timeout,expected_eid=eid,migration=True)
    if action=="cancel-preparation":
        return app.execute("resume",label,tid,build,timeout,expected_eid=eid)
    if action=="defer":
        return st.stage(label,wp.lexical(source),migration_transaction=tid,expected_eid=eid)
    if action=="fallback-defer":
        return st.stage(label,wp.lexical(source),forward_transaction=tid,expected_eid=eid)
    # Every subsequent primitive validates the transaction/digest and identity
    # under the deployment/channel locks; no new authorization is inferred.
    if action=="publish":return m.publish(label,tid,digest,expected_eid=eid)
    if action=="fallback-publish":return fr.publish(label,tid,digest,expected_eid=eid)
    if action in ("activate","observe-runtime","health","rebind-runtime"):
        return mr.execute("observe" if action=="observe-runtime" else action,label,tid,digest,timeout,expected_eid=eid)
    return mf.execute("observe" if action=="observe-resume" else action,label,tid,digest,timeout,expected_eid=eid)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=ACTIONS)
    p.add_argument("deployment")
    p.add_argument("--id",required=True)
    p.add_argument("--transaction-id",required=True)
    p.add_argument("--build")
    p.add_argument("--source",type=Path)
    p.add_argument("--digest")
    p.add_argument("--timeout",type=int,default=30)
    a=p.parse_args()
    try:
        result=execute(a.action,a.deployment,a.id,a.transaction_id,build=a.build,source=a.source,digest=a.digest,timeout=a.timeout)
        print(json.dumps({"ok":True,"result":result}),flush=True)
        return 0
    except Exception as exc:
        print(json.dumps({"ok":False,"error":str(exc)}),flush=True)
        return 1

if __name__=="__main__":sys.exit(main())
