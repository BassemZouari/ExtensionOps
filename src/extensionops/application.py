"""Experimental local application preparation/resume; no migration activation.

A retained request fences ordinary deploy/reload operations. An application's
reviewed hook owns the durable admission boundary and all application writes.
"""
import argparse
import json
import sys
sys.dont_write_bytecode=True  # never write bytecode beside verified installed sources
import time
import uuid
import bridge as b
import transaction as tx
import windows_paths as wp

REQUEST="application-request.json"
RECEIPT="application-receipt.json"

def valid(req):
    return (isinstance(req,dict) and set(req)=={"operation","nonce","transaction_id","boot","build","expires"}
            and req["operation"] in ("prepare","resume","activate","health")
            and all(isinstance(req[k],str) and b.TOKEN.fullmatch(req[k]) for k in ("nonce","transaction_id","boot"))
            and isinstance(req["build"],str) and b.BUILD.fullmatch(req["build"]) and type(req["expires"]) is int)

def read_request(channel):
    if not wp.existing(channel/REQUEST):return None
    req=b.read(channel/REQUEST)
    b.require(valid(req),"Invalid retained application request")
    return req

def observation(channel,eid,req):
    if req is None:return {"state":"idle"}
    # Native File.Replace can briefly deny concurrent readers on Windows.
    # Retry reads only, never a dispatch. Verify current worker after reading.
    receipt=None
    for attempt in range(5):
        try:
            receipt=b.read(channel/RECEIPT) if wp.existing(channel/RECEIPT) else None
            break
        except PermissionError:
            if attempt==4:raise
            time.sleep(.025)
        except FileNotFoundError:
            break
    current=b.status_at(channel,eid)
    exact=(isinstance(receipt,dict) and set(receipt)=={"extension_id","operation","nonce","transaction_id","boot","build","outcome","seen"}
           and receipt["extension_id"]==eid
           and all(receipt[k]==req[k] for k in ("operation","nonce","transaction_id","boot","build"))
           and type(receipt["seen"]) is int and receipt["seen"]<=req["expires"]
           and receipt["outcome"] in ({"prepare":("prepared","failed","unsupported"),"resume":("resumed","failed","unsupported"),"health":("healthy","failed","unsupported"),"activate":()}[req["operation"]]))
    live=(current.get("connected") is True and current.get("extension_id")==eid
          and current.get("boot")==req["boot"] and current.get("build")==req["build"])
    return {"state":receipt["outcome"] if exact and live else "uncertain",
            "request":req,"receipt":receipt if exact else None,"current_worker":live,
            "expired":int(time.time())>=req["expires"],
            "application_quiescence_claimed":bool(exact and live and receipt["outcome"]=="prepared")}

def execute(action,label,transaction_id,build,timeout=30,*,expected_eid=None,migration=False):
    b.require(action in ("prepare","observe","resume"),"Invalid application action")
    b.require(isinstance(transaction_id,str) and b.TOKEN.fullmatch(transaction_id),"Exact application transaction ID required")
    b.require(isinstance(build,str) and tx.DIGEST.fullmatch(build),"Exact artifact build required")
    b.require(type(timeout) is int and 5<=timeout<=90,"Timeout must be 5..90 seconds")
    dest=tx.deployment_path(label);ident=b.read(dest/"identity.json");eid=b.eid_ok(ident["id"])
    with tx.lock(dest),b.channel_lock(eid):
        b.require(expected_eid is None or eid==expected_eid,"Managed identity mismatch")
        b.require(b.read(dest/"identity.json")==ident and b.managed_deployment(eid)==dest,"Deployment ownership changed")
        b.require(tx.journal(dest) is None,"Ordinary deployment transaction retained")
        meta=b.read(dest/"staged.json");tx.verify(dest,dest/"extension",meta)
        b.require(meta["build"]==build,"Expected build mismatch")
        channel=b.enrolled(eid)
        req=read_request(channel)
        if req is not None:
            b.require(req["transaction_id"]==transaction_id and req["build"]==build,"Different application transaction retained")
        result=observation(channel,eid,req)
        if action=="observe":return result
        if action=="prepare":
            b.require(req is None,"Application request retained; observe or explicitly resume")
            b.no_unreconciled_request(eid)
        else:
            b.require(req is not None,"No application preparation to resume")
            # Successful same-boot evidence permits final cleanup. A historical
            # success after reboot is not a current resumption claim.
            if (req["operation"]=="resume" and result["state"]=="resumed") or (req["operation"]=="prepare" and result["state"]=="unsupported"):
                (channel/REQUEST).unlink()
                return dict(result,request_cleared=True)
            b.require(result["state"] in ("prepared","failed","unsupported") or result["expired"],
                      "Prior application operation pending; observe before resuming")
            import lifecycle
            b.require(lifecycle.load(eid) is None and not any(wp.existing(channel/n) for n in ("request.json","retiring.json","command.lock")),
                      "Conflicting native operation")
        current=b.status(eid)
        b.require(current.get("connected") is True and current.get("extension_id")==eid and current.get("build")==build
                  and isinstance(current.get("boot"),str) and b.TOKEN.fullmatch(current["boot"]),"Exact current worker unavailable")
        b.require(type(current.get("application_protocol")) is int and current["application_protocol"]==1,"Native host does not support application protocol 1")
        req={"operation":action,"nonce":uuid.uuid4().hex,"transaction_id":transaction_id,
             "boot":current["boot"],"build":build,"expires":int(time.time())+timeout}
        if migration:
            import application_policy as policy
            import migration_finalize as mf
            import forward_recovery as fr
            declaration=policy.read(dest/"extension")
            b.require(action=="prepare" and declaration is not None and declaration["activation"]=="ordinary","Reviewed ordinary predecessor declaration required")
            b.require(current.get("migration_protocol")==1 and current.get("migration_activate") is True and current.get("migration_resume") is True,"Current migration activation/resume capabilities required")
            b.require(not wp.existing(mf.path(dest,transaction_id)) and not wp.existing(fr.path(dest,transaction_id)),"Migration transaction ID already used")
        b.atomic(channel/REQUEST,req)
        return {"state":"dispatched","request":req,"application_quiescence_claimed":False}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=("prepare","observe","resume"))
    p.add_argument("deployment");p.add_argument("--transaction-id",required=True)
    p.add_argument("--build",required=True);p.add_argument("--timeout",type=int,default=30)
    a=p.parse_args()
    try:
        r=execute(a.action,a.deployment,a.transaction_id,a.build,a.timeout)
        print(json.dumps({"ok":True,"result":r}),flush=True);return 0
    except Exception as exc:
        print(json.dumps({"ok":False,"error":str(exc)}),flush=True);return 1

if __name__=="__main__":sys.exit(main())
