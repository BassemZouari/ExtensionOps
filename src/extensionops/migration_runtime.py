"""Internal native activation and health observation for a published migration.

Never clears the maintenance fence, replays a request, or restores old bytes.
Explicit pre-health rebind preserves prior runtime evidence without redispatch.
"""
import time
import uuid
import application as app
import bridge as b
import lifecycle
import migration as m
import transaction as tx
import windows_paths as wp

NAME="migration-runtime.json"

def request(op,tid,current,timeout):
    b.require(type(timeout) is int and 5<=timeout<=90,"Timeout must be 5..90 seconds")
    b.require(current.get("connected") is True,"Current connected worker required")
    b.require(type(current.get("migration_protocol")) is int and current["migration_protocol"]==1,"Native migration protocol 1 required")
    b.require(current.get("migration_"+op) is True,"Running application does not advertise migration "+op+" hook")
    r={"operation":op,"nonce":uuid.uuid4().hex,"transaction_id":tid,
       "boot":current["boot"],"build":current["build"],"expires":int(time.time())+timeout}
    b.require(app.valid(r),"Invalid native migration request")
    return r

def runtime_matches(j,r,s):
    return b.acknowledgement(j["new"]["id"],dict(r,build=j["new"]["build"]),s)

def exact_health(j,r,receipt):
    return (isinstance(receipt,dict) and set(receipt)=={"extension_id","operation","nonce","transaction_id","boot","build","outcome","seen"}
            and receipt["extension_id"]==j["new"]["id"] and receipt["outcome"]=="healthy"
            and all(receipt[k]==r[k] for k in ("operation","nonce","transaction_id","boot","build"))
            and type(receipt["seen"]) is int and receipt["seen"]<=r["expires"])

def load(dest,j):
    p=dest/NAME
    if not wp.existing(p):return None
    r=b.read(p)
    b.require(isinstance(r,dict) and set(r)=={"schema","transaction_id","candidate_sha256","phase","activation","worker","health","receipt"}
              and type(r["schema"]) is int and r["schema"]==1 and r["transaction_id"]==j["id"]
              and r["candidate_sha256"]==j["new"]["artifact_sha256"]
              and r["phase"] in ("activation_intent","runtime_verified","health_intent","healthy"),"Invalid migration runtime journal")
    a=r["activation"]
    sender=j.get("forward",j["preparation"])["request"]
    b.require(app.valid(a) and a["operation"]=="activate" and a["transaction_id"]==j["id"]
              and a["build"]==sender["build"] and a["boot"]==sender["boot"],
              "Invalid activation intent")
    if r["phase"]=="activation_intent":
        b.require(r["worker"] is None and r["health"] is None and r["receipt"] is None,"Unexpected activation evidence")
        return r
    b.require(isinstance(r["worker"],dict) and runtime_matches(j,a,r["worker"]),"Invalid verified replacement worker")
    if r["phase"]=="runtime_verified":
        b.require(r["health"] is None and r["receipt"] is None,"Unexpected health evidence")
        return r
    h=r["health"]
    b.require(app.valid(h) and h["operation"]=="health" and h["transaction_id"]==j["id"]
              and h["build"]==j["new"]["build"] and h["boot"]==r["worker"]["boot"],"Invalid health intent")
    b.require(exact_health(j,h,r["receipt"]) if r["phase"]=="healthy" else r["receipt"] is None,"Invalid health evidence")
    return r

def execute(action,label,tid,digest,timeout=30,*,expected_eid=None):
    b.require(action in ("activate","observe","health","rebind-runtime"),"Invalid migration runtime action")
    dest=tx.deployment_path(label);eid=b.eid_ok(b.read(dest/"identity.json")["id"])
    with tx.lock(dest),b.channel_lock(eid):
        b.require(expected_eid is None or eid==expected_eid,"Managed identity mismatch")
        j=m.load(dest)
        b.require(j["phase"]=="published" and j["id"]==tid and j["new"]["artifact_sha256"]==digest
                  and j["old"]["id"]==eid and j["new"]["id"]==eid,"Stale or unpublished migration")
        b.require(b.managed_deployment(eid)==dest,"Managed ownership mismatch")
        tx.verify(dest,dest/"extension",j["new"]);tx.verify(dest,dest/"previous",j["old"])
        b.require(b.read(dest/"staged.json")==j["new"] and not wp.existing(dest/j["work"]),"Published metadata mismatch")
        channel=b.enrolled(eid)
        b.require(lifecycle.load(eid) is None and not any(wp.existing(channel/n) for n in ("request.json","retiring.json","command.lock")),"Conflicting native operation")
        r=load(dest,j);mail=app.read_request(channel)
        sender=j.get("forward",j["preparation"])["request"]
        current=b.status_at(channel,eid)
        if action=="rebind-runtime":
            # The persisted activation nonce establishes lineage, not health.
            # Do not adopt an unobserved activation or supersede a health intent.
            b.require(r is not None and r["phase"]=="runtime_verified","Only verified activation before health can be rebound")
            b.require(mail==r["activation"] and int(time.time())>=mail["expires"],"Exact expired activation mailbox required")
            b.require(runtime_matches(j,r["activation"],current),"Current exact candidate acknowledgement required")
            b.require(current["boot"]!=r["worker"]["boot"],"Replacement boot must differ from verified worker")
            b.require(type(current.get("migration_protocol")) is int and current["migration_protocol"]==1
                      and current.get("migration_health") is True and current.get("migration_resume") is True,
                      "Current health and resume capabilities required")
            history=tx.archive_path(dest,j,"runtime-before-rebind-"+r["worker"]["boot"]+".json")
            if wp.existing(history):
                b.require(b.read(history)==r,"Prior rebind evidence differs")
            else:
                b.atomic(history,r)
            # A crash before this atomic write leaves the old journal intact.
            # On retry the exact historical record must match. No mailbox write.
            b.require(app.read_request(channel)==mail,"Activation mailbox changed")
            observed=b.status_at(channel,eid)
            b.require(runtime_matches(j,r["activation"],observed) and observed["boot"]==current["boot"]
                      and type(observed.get("migration_protocol")) is int and observed["migration_protocol"]==1
                      and observed.get("migration_health") is True and observed.get("migration_resume") is True,
                      "Replacement worker changed during rebind")
            b.atomic(dest/NAME,dict(r,worker=observed))
            return {"state":"runtime_rebound","runtime_verified":True,"application_healthy":False,"maintenance_retained":True}
        if r is None:
            b.require(mail==sender,"Preparation mailbox changed")
            if action=="observe":return {"state":"published","runtime_verified":False,"application_healthy":False}
            b.require(action=="activate","Activation intent required")
            if "forward" in j:
                import forward_recovery as fr
                b.require(fr.sender_proof(dest,j)==sender,"Forward sender proof changed")
            else:b.require(m.preparation(dest,eid,tid,j["old"]["build"])==j["preparation"],"Current preparation evidence changed")
            a=request("activate",tid,current,timeout)
            b.require(a["boot"]==mail["boot"] and a["build"]==mail["build"],"Activation worker changed")
            r={"schema":1,"transaction_id":tid,"candidate_sha256":digest,"phase":"activation_intent","activation":a,"worker":None,"health":None,"receipt":None}
            b.atomic(dest/NAME,r)
            # Intent precedes mailbox replacement. On interruption, observe
            # only; the same request is never automatically republished.
            b.require(app.read_request(channel)==mail,"Preparation mailbox changed")
            b.atomic(channel/app.REQUEST,a)
            return {"state":"activation_dispatched","runtime_verified":False,"application_healthy":False}
        b.require(action!="activate","Activation already recorded; observe only")
        if r["phase"]=="activation_intent":
            b.require(mail in (sender,r["activation"]),"Activation mailbox changed")
            b.require(action=="observe","Observe exact replacement before health")
            if mail!=r["activation"] or not runtime_matches(j,r["activation"],current):
                return {"state":"activation_uncertain","runtime_verified":False,"application_healthy":False}
            r=dict(r,phase="runtime_verified",worker=current);b.atomic(dest/NAME,r)
        current_exact=runtime_matches(j,r["activation"],current) and current["boot"]==r["worker"]["boot"]
        if r["phase"]=="runtime_verified":
            b.require(mail==r["activation"],"Activation mailbox changed")
            if action=="health":
                b.require(current_exact,"Verified replacement worker no longer current")
                h=request("health",tid,current,timeout)
                r=dict(r,phase="health_intent",health=h);b.atomic(dest/NAME,r)
                b.require(app.read_request(channel)==mail,"Activation mailbox changed")
                b.atomic(channel/app.REQUEST,h)
                return {"state":"health_dispatched","runtime_verified":True,"application_healthy":False}
            return {"state":"runtime_verified" if current_exact else "runtime_uncertain","runtime_verified":current_exact,"application_healthy":False}
        b.require(action=="observe","Health already recorded; observe only")
        b.require(mail in (r["activation"],r["health"]),"Health mailbox changed")
        result=app.observation(channel,eid,r["health"]) if mail==r["health"] else {"state":"uncertain","receipt":None}
        healthy=current_exact and result["state"]=="healthy" and exact_health(j,r["health"],result["receipt"])
        if r["phase"]=="healthy":
            healthy=healthy and result["receipt"]==r["receipt"]
        elif healthy:
            r=dict(r,phase="healthy",receipt=result["receipt"]);b.atomic(dest/NAME,r)
        return {"state":"healthy" if healthy else "health_"+("uncertain" if not current_exact or result["state"]=="healthy" else result["state"]),"runtime_verified":current_exact,
                "application_healthy":healthy,"maintenance_retained":True}
