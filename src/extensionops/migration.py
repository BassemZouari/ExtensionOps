"""Internal deferred migration publication primitive.

No production CLI or activation is exposed. The ordinary transaction engine
rejects schema-2 journals; the application maintenance fence remains in place.
"""
import bridge as b
import transaction as tx
import application as app
import application_policy as policy
import windows_paths as wp

def preparation(dest,eid,tid,build):
    import lifecycle
    b.require(b.managed_deployment(eid)==dest,"Managed ownership mismatch")
    channel=b.enrolled(eid)
    b.require(lifecycle.load(eid) is None and not any(wp.existing(channel/n) for n in ("request.json","retiring.json","command.lock")),
              "Conflicting native operation")
    req=app.read_request(channel)
    b.require(req is not None and req["operation"]=="prepare" and req["transaction_id"]==tid and req["build"]==build,
              "Exact preparation request required")
    result=app.observation(channel,eid,req)
    b.require(result["application_quiescence_claimed"] is True,"Current preparation evidence required")
    return {"request":req,"receipt":result["receipt"]}

def declarations(old,new):
    a=policy.read(old);c=policy.read(new)
    b.require(a is not None and a["activation"]=="ordinary" and c is not None and c["activation"]=="migration"
              and a["storage_format"]!=c["storage_format"],"Explicit incompatible migration declaration required")
    return a,c

def load(dest):
    j=b.read(dest/"transaction.json")
    b.require(isinstance(j,dict) and set(j) in ({"schema","id","phase","work","old","new","preparation","from_format","to_format"},{"schema","id","phase","work","old","new","preparation","from_format","to_format","forward"})
              and type(j["schema"]) is int and j["schema"]==2 and isinstance(j["id"],str) and tx.TXID.fullmatch(j["id"])
              and j["phase"] in ("deferred","publishing","published")
              and isinstance(j["work"],str) and j["work"].startswith("staging-") and tx.TXID.fullmatch(j["work"][8:]),
              "Invalid migration journal")
    for key in ("old","new"):tx.checked_meta(dest,j[key])
    b.require(j["old"]["build"]!=j["new"]["build"],"Ambiguous migration builds")
    p=j["preparation"]
    b.require(isinstance(p,dict) and set(p)=={"request","receipt"},"Invalid persisted preparation evidence")
    r=p["request"];receipt=p["receipt"]
    b.require(isinstance(receipt,dict) and set(receipt)=={"extension_id","operation","nonce","transaction_id","boot","build","outcome","seen"},"Invalid persisted preparation receipt")
    b.require(app.valid(r) and r["operation"]=="prepare" and r["transaction_id"]==j["id"] and r["build"]==j["old"]["build"]
              and receipt["outcome"]=="prepared" and receipt["extension_id"]==j["old"]["id"]
              and all(receipt[k]==r[k] for k in ("operation","nonce","transaction_id","boot","build"))
              and type(receipt["seen"]) is int and receipt["seen"]<=r["expires"],"Invalid persisted preparation evidence")
    b.require(isinstance(j["from_format"],str) and policy.FORMAT.fullmatch(j["from_format"])
              and isinstance(j["to_format"],str) and policy.FORMAT.fullmatch(j["to_format"])
              and j["from_format"]!=j["to_format"],"Invalid migration format boundary")
    if "forward" in j:
        f=j["forward"]
        b.require(j["phase"]=="published" and isinstance(f,dict) and set(f)=={"sender","request","receipt"},"Invalid forward sender binding")
        tx.checked_meta(dest,f["sender"])
        q=f["request"];receipt=f["receipt"]
        b.require(f["sender"]["build"] not in (j["old"]["build"],j["new"]["build"]) and app.valid(q) and q["operation"]=="health" and q["transaction_id"]==j["id"] and q["build"]==f["sender"]["build"],"Invalid forward sender request")
        import migration_runtime as mr
        b.require(isinstance(receipt,dict) and receipt.get("outcome")=="failed" and mr.exact_health(dict(j,new=f["sender"]),q,dict(receipt,outcome="healthy")),"Invalid forward rejection")
    return j

def save(dest,j,phase):
    j=dict(j,phase=phase);b.atomic(dest/"transaction.json",j);return j

def defer(dest,work,new,tid):
    """Called under both locks, after the candidate was constructed."""
    b.require(isinstance(tid,str) and tx.TXID.fullmatch(tid),"Exact migration transaction required")
    b.require(not wp.existing(dest/"transaction.json") and not wp.existing(dest/"previous"),"Transaction retained")
    old=b.read(dest/"staged.json")
    tx.verify(dest,dest/"extension",old)
    new=dict(new,artifact_sha256=tx.digest_tree(work),previous_retained=True)
    tx.checked_meta(dest,new)
    b.require(old["build"]!=new["build"],"Artifact build unchanged")
    a,c=declarations(dest/"extension",work)
    proof=preparation(dest,old["id"],tid,old["build"])
    j={"schema":2,"id":tid,"work":work.name,"old":old,"new":new,"preparation":proof,
       "from_format":a["storage_format"],"to_format":c["storage_format"]}
    save(dest,j,"deferred")
    return {"state":"deferred","transaction_id":tid,"artifact":new,"published":False}

def publish(label,tid,digest,*,expected_eid=None):
    """Explicit internal publication; never restores old code or sends reload."""
    dest=tx.deployment_path(label)
    eid=b.eid_ok(b.read(dest/"identity.json")["id"])
    with tx.lock(dest),b.channel_lock(eid):
        b.require(expected_eid is None or eid==expected_eid,"Managed identity mismatch")
        j=load(dest)
        b.require(j["id"]==tid and j["new"]["artifact_sha256"]==digest and j["old"]["id"]==eid,"Stale migration binding")
        b.require(b.managed_deployment(eid)==dest,"Managed ownership mismatch")
        target=dest/"extension";previous=dest/"previous";work=dest/j["work"]
        # All three locations are verified before mutating. After publication
        # starts, even uncertain startup requires forward recovery, not rollback.
        if j["phase"]=="published":
            tx.verify(dest,target,j["new"]);tx.verify(dest,previous,j["old"])
            b.require(not wp.existing(work) and b.read(dest/"staged.json")==j["new"],"Published metadata mismatch")
            return {"state":"published","artifact":j["new"],"runtime_verified":False}
        old_folder=previous if wp.existing(previous) else target
        new_folder=work if wp.existing(work) else target
        tx.verify(dest,old_folder,j["old"]);tx.verify(dest,new_folder,j["new"])
        a,c=declarations(old_folder,new_folder)
        b.require(a["storage_format"]==j["from_format"] and c["storage_format"]==j["to_format"],"Format binding changed")
        if j["phase"]=="deferred":
            b.require(old_folder==target and new_folder==work,"Deferred locations changed")
            b.require(preparation(dest,eid,tid,j["old"]["build"])==j["preparation"],"Preparation evidence changed")
            j=save(dest,j,"publishing")
        if wp.existing(work):
            # Recheck the current old worker before making the candidate
            # executable. On interruption/restart, retain evidence and stop.
            b.require(preparation(dest,eid,tid,j["old"]["build"])==j["preparation"],"Preparation evidence changed")
            if not wp.existing(previous):target.rename(previous)
            b.require(not wp.existing(target),"Ambiguous installed artifact location")
            work.rename(target)
        tx.verify(dest,target,j["new"]);tx.verify(dest,previous,j["old"])
        b.require(not wp.existing(work),"Unexpected deferred artifact")
        b.atomic(dest/"staged.json",j["new"])
        save(dest,j,"published")
        return {"state":"published","artifact":j["new"],"runtime_verified":False}
