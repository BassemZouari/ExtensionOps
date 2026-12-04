"""Explicit, installed legacy adoption phases. No browser/profile or automatic replay."""
import argparse
import errno
import msvcrt
import os
import json
from pathlib import Path
import sys
sys.dont_write_bytecode=True  # never write bytecode beside verified installed sources
import bridge as b
import handoff as h
import legacy_guard as lg
import lifecycle as lc
import ownership as ow
import stage as st
import transaction as tx
import windows_paths as wp

ACTIONS=("status","freeze","archive","provision","dispatch","observe","adopt","abort")
PHASES=("intent","frozen","archived","provisioning","provisioned","adopted","aborted")
MARKER={"schema":4,"kind":"ExtensionOps side-by-side installation"}

def require(ok,msg):b.require(ok,msg)

def installed_runtime():
    root=b.ROOT.parent
    require(b.ROOT.name=="runtime" and b.read(root/"installation.json")==MARKER,
            "Adoption requires installed shared-state contract 3")
    # Refuse source-checkout invocation against an installed runtime.
    payload=Path(__file__).resolve().parents[2]
    require(payload.parent==root/"releases","Use the selected installed adoption command")
    active=b.read(root/"active.json")
    require(active.get("version")==payload.name,"Selected release mismatch")
    token=os.environ.get("EXTENSIONOPS_ADOPTION_LEASE","")
    require(b.TOKEN.fullmatch(token),"Installed adoption execution lease required")
    lease=root/"running.json"/token
    require(wp.existing(lease) and lease.is_file(),"Installed adoption execution lease missing")
    with lease.open("r+b",buffering=0) as f:
        f.seek(1);record=json.loads(f.read(4097))
        require(record.get("token")==token and record.get("command")=="adoption"
                and record.get("version")==payload.name and record.get("generation")==active.get("generation"),
                "Installed adoption execution lease mismatch")
        f.seek(0)
        try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as exc:
            if exc.errno not in (errno.EACCES,errno.EDEADLK):raise
        else:
            msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
            raise RuntimeError("Installed adoption execution lease not held")
    return root

def entries(p):
    if not wp.existing(p):return []
    require(p.is_dir(),"Invalid runtime directory")
    result=list(p.iterdir())
    require(all(wp.existing(x) for x in result),"Runtime inventory changed")
    return result

def verify_receiving_inventory(label,eid,folder):
    """Permit committed, independent local deployments; fail closed on ambiguity.

    The exclusive installed adoption lease fences ordinary manager commands.
    Native workers may remain connected; this is not application quiescence.
    Only the target legacy writer is governed by the adoption guard.
    """
    require(not entries(b.ROOT/"lifecycle"),"Pending receiving lifecycle operation")
    require(all(p==folder for p in entries(folder.parent)),"Another migration retained")
    require(lc.registry_state(eid,b.directory(eid))=="absent","Receiving registration conflict")
    require(not wp.existing(b.ROOT/"deployments"/label),"Receiving deployment label conflict")
    siblings=set()
    for dest in entries(b.ROOT/"deployments"):
        require(dest.is_dir() and lg.LABEL.fullmatch(dest.name),"Invalid receiving deployment")
        require(dest.name!=label,"Receiving deployment label conflict")
        # Do not broaden adoption to chains of external workspaces or incomplete
        # records. This admission is only for ordinary committed local builds.
        require(not wp.existing(dest/"adoption.json"),"Receiving adoption already retained")
        require(not any(wp.existing(dest/n) for n in ("transaction.json","previous","command.lock")),
                "Pending receiving deployment operation")
        require(not any(p.name.startswith("staging-") for p in entries(dest)),
                "Retained receiving staging operation")
        ident=b.read(dest/"identity.json")
        require(isinstance(ident,dict) and set(ident)=={"id","key","source"}
                and isinstance(ident["key"],str) and isinstance(ident["source"],str),
                "Invalid receiving deployment identity")
        sid=b.eid_ok(ident["id"])
        require(sid!=eid and sid not in siblings,"Receiving deployment identity conflict")
        require(st.identity(ident["key"])==sid,"Receiving key identity mismatch")
        artifact=dest/"extension";meta=b.read(dest/"staged.json")
        tx.verify(dest,artifact,meta)
        manifest=b.read(artifact/"manifest.json")
        require(manifest.get("manifest_version")==3 and manifest.get("key")==ident["key"]
                and manifest.get("version")==meta.get("version"),"Receiving manifest identity mismatch")
        wrapper=artifact/h.WRAPPER
        require(wp.existing(wrapper) and wrapper.is_file() and wrapper.stat().st_size<=65536,
                "Receiving wrapper unavailable")
        h.validate_wrapper(wrapper.read_bytes(),h.NAMES[1],sid,meta["build"])
        channel=h.endpoint(b.ROOT,sid,h.NAMES[1])
        require(not any(wp.existing(channel/n) for n in ("request.json","application-request.json","retiring.json","command.lock")),
                "Pending receiving native operation")
        require(b.managed_deployment(sid)==dest,"Receiving ownership conflict")
        # A stale/malformed heartbeat is not evidence that an owned native
        # channel is idle. Reject any observed busy lease without a fresh,
        # exact status. Inspect before and after to fail closed on transitions.
        busy_before=b.lease_busy(channel)
        live=b.status_at(channel,sid)
        busy_after=b.lease_busy(channel)
        require(not (busy_before or busy_after) or live.get("connected") is True,
                "Receiving worker lease has uncertain status")
        require(not live.get("connected") or live.get("extension_id")==sid
                and isinstance(live.get("boot"),str) and b.TOKEN.fullmatch(live["boot"]),
                "Receiving worker identity mismatch")
        require(not live.get("connected") or live.get("build")==meta["build"],
                "Receiving worker build mismatch")
        siblings.add(sid)
    channels=entries(b.ROOT/"channels")
    require(all(p.is_dir() and b.ID.fullmatch(p.name) for p in channels),"Invalid receiving channel")
    require({p.name for p in channels}==siblings,"Unbound receiving channel or deployment")

def validate_plan(j,binding):
    require(isinstance(j,dict) and set(j)=={"schema","binding","phase","identity","old_meta","workspace","previous_digest","host_sha256"}
            and type(j["schema"]) is int and j["schema"]==1 and j["binding"]==binding
            and j["phase"] in PHASES,"Adoption plan binding mismatch")
    require(isinstance(j["identity"],dict) and set(j["identity"])=={"id","key","source"}
            and j["identity"]["id"]==binding["eid"] and st.identity(j["identity"]["key"])==binding["eid"],
            "Adoption plan identity mismatch")
    require(isinstance(j["workspace"],list) and len(j["workspace"])==2 and all(type(x) is int for x in j["workspace"])
            and j["workspace"][1]!=0,"Invalid workspace identity")
    require(j["previous_digest"] is None or tx.DIGEST.fullmatch(j["previous_digest"]),"Invalid retained digest")
    require(isinstance(j["host_sha256"],str) and tx.DIGEST.fullmatch(j["host_sha256"]),"Invalid host digest")
    require(isinstance(j["old_meta"],dict) and j["old_meta"].get("build")==binding["build"]
            and j["old_meta"].get("id")==binding["eid"] and j["old_meta"].get("deployment")==binding["label"]
            and j["old_meta"].get("path")==str(Path(binding["legacy_root"])/"deployments"/binding["label"]/"extension"),
            "Invalid predecessor metadata")
    return j

def execute(action,label,eid,tid,legacy,build,digest,source,*,confirm=False,timeout=10):
    require(action in ACTIONS,"Unknown adoption action")
    b.eid_ok(eid)
    require(lg.LABEL.fullmatch(label) and tx.TXID.fullmatch(tid),"Exact label and transaction required")
    require(tx.DIGEST.fullmatch(build) and tx.DIGEST.fullmatch(digest),"Exact source and wrapped artifact digests required")
    require(type(timeout) is int and 5<=timeout<=90,"Invalid timeout")
    require(action=="status" or confirm,"Explicit coordinated maintenance confirmation required")
    installed_runtime()
    legacy=wp.lexical(legacy);source=wp.lexical(source)
    require(legacy!=b.ROOT and legacy not in b.ROOT.parents and b.ROOT not in legacy.parents,"Runtime roots must be disjoint")
    dest=legacy/"deployments"/label;artifact=dest/"extension"
    folder=b.ROOT/"migrations"/eid;plan=folder/"adoption-plan.json";journal=folder/"handoff.json"
    guard=lg.Guard(legacy,label,eid,folder/"guard.json")
    entry=b.ROOT/"deployments"/label
    binding={"label":label,"eid":eid,"transaction_id":tid,"legacy_root":str(legacy),
             "runtime":str(b.ROOT),"source":str(source),"build":build,"artifact_sha256":digest}
    def save(j,phase):
        j=dict(j,phase=phase);b.atomic(plan,j)
        require(b.read(plan)==j,"Adoption plan readback mismatch")
        return j
    def load():return validate_plan(b.read(plan),binding)
    def workspace(j):
        guard.validate_binding()
        s=dest.stat()
        require([s.st_dev,s.st_ino]==j["workspace"] and b.read(dest/"identity.json")==j["identity"],
                "Legacy workspace or identity changed")
        require(j["identity"]["source"]==str(source),"Source path mismatch")
        require(tx.digest_tree(source)==build,"Reviewed source changed")
    def original(j):
        workspace(j)
        require(b.read(dest/"staged.json")==j["old_meta"],"Predecessor metadata changed")
        require(tx.digest_tree(artifact)==digest,"Predecessor artifact changed")
        require(not wp.existing(dest/"transaction.json"),"Pending legacy deployment")
    def fresh_inventory():
        verify_receiving_inventory(label,eid,folder)
    def handoff():
        return h.Handoff(journal,artifact,eid,build,legacy,b.ROOT,*h.NAMES,guard=guard)
    def status(j):
        result={"state":j["phase"],"binding":binding,"application_healthy":False,
                "guard_phase":guard.load()["phase"] if wp.existing(guard.path) else None,
                "handoff_phase":None}
        if wp.existing(journal):
            # For historical adopted records, later ordinary updates are allowed.
            result["handoff_phase"]=handoff().load()["phase"]
        return result

    # Installer excludes other installed invocations throughout each phase.
    # Channel mutex alone is enough for acquiring/releasing legacy guard;
    # after freeze use workspace -> channel lock order of normal deployment.
    if action in ("freeze","status","abort"):
        with b.channel_lock(eid):
            if action=="status":
                return status(load()) if wp.existing(plan) else {"state":"unrecorded","binding":binding,"application_healthy":False}
            if action=="freeze":
                if not wp.existing(plan):
                    fresh_inventory()
                    require(not wp.existing(folder),"Unbound migration directory retained")
                    guard.validate_binding()
                    ident=b.read(dest/"identity.json");meta=b.read(dest/"staged.json");s=dest.stat()
                    require(ident["source"]==str(source),"Source path mismatch")
                    # Validate original namespace and wrapper before recording intent.
                    h.endpoint(legacy,eid,h.NAMES[0])
                    require(wp.existing(artifact/h.WRAPPER) and (artifact/h.WRAPPER).stat().st_size<=65536,"Legacy wrapper unavailable")
                    h.validate_wrapper((artifact/h.WRAPPER).read_bytes(),h.NAMES[0],eid,build)
                    require(not any(wp.existing(p) for p in (*guard.locks,guard.channel/"request.json",dest/"transaction.json")),
                            "Legacy operation retained")
                    j=validate_plan({"schema":1,"binding":binding,"phase":"intent","identity":ident,"old_meta":meta,
                        "workspace":[s.st_dev,s.st_ino],"previous_digest":tx.digest_tree(dest/"previous") if wp.existing(dest/"previous") else None,
                        "host_sha256":lc.digest(b.HOST_BINARY)},binding)
                    original(j)
                    wp.mkdir(folder)
                    save(j,"intent")
                j=load()
                require(j["phase"] in ("intent","frozen"),"Freeze phase already advanced")
                fresh_inventory();original(j)
                if wp.existing(guard.path):guard.verify()
                else:guard.acquire()
                h.endpoint(legacy,eid,h.NAMES[0],guard)
                original(j)
                return status(save(j,"frozen"))
            j=load()
            require(j["phase"] in ("intent","frozen","archived","aborted"),"Provisioning or handoff intent retained; abort refused")
            require(not wp.existing(journal) and lc.load(eid) is None and not wp.existing(b.directory(eid))
                    and b.registration(eid) is None and not wp.existing(entry),"New enrollment or adoption retained")
            if wp.existing(guard.path):guard.release()
            else:
                require(not any(wp.existing(p) for p in guard.locks),"Unowned legacy lock")
                # Preserve unrecorded guard intent for inspection rather than
                # inventing a released guard journal.
                raise RuntimeError("No guard recorded; inspect or complete freeze")
            return status(save(j,"aborted"))

    with tx.lock(dest,guard=guard),b.channel_lock(eid):
        j=load()
        if action=="adopt" and j["phase"]=="adopted":return status(j)
        require(j["phase"] not in ("intent","aborted","adopted"),"Adoption phase unavailable")
        workspace(j)
        require(not wp.existing(dest/"transaction.json"),"Pending legacy deployment")
        if action=="archive":
            require(j["phase"] in ("frozen","archived"),"Archive phase already advanced")
            original(j)
            if not wp.existing(folder/"previous.json"):
                actual=tx.digest_tree(dest/"previous") if wp.existing(dest/"previous") else None
                require(actual==j["previous_digest"],"Retained artifact differs from plan")
            archived=guard.preserve_previous()
            require(archived["digest"]==j["previous_digest"],"Retained artifact differs from plan")
            return status(save(j,"archived"))
        require(j["phase"] in ("archived","provisioning","provisioned"),"Archive first")
        require(not wp.existing(dest/"previous"),"Retained previous artifact not archived")
        archived=guard.preserve_previous()
        require(archived["digest"]==j["previous_digest"],"Retained archive changed")
        if action=="provision":
            require(j["phase"] in ("archived","provisioning","provisioned") and not wp.existing(journal),"Handoff already recorded")
            original(j);h.endpoint(legacy,eid,h.NAMES[0],guard)
            require(not wp.existing(entry),"Managed label already exists")
            require(lc.digest(b.HOST_BINARY)==j["host_sha256"],"Selected native host changed")
            if j["phase"]=="archived":
                require(lc.load(eid) is None and not wp.existing(b.directory(eid)) and b.registration(eid) is None,
                        "Unexpected receiving enrollment")
                j=save(j,"provisioning")
            pending=lc.load(eid)
            if pending is not None:
                require(pending["operation"]=="provision" and pending["host_sha256"]==j["host_sha256"],
                        "Foreign lifecycle intent")
                lc.resume_provision(eid,pending)
            elif not wp.existing(b.directory(eid)) and b.registration(eid) is None:
                require(j["phase"]=="provisioning","Receiving enrollment disappeared")
                lc.provision(eid)
            p=h.endpoint(b.ROOT,eid,h.NAMES[1])
            require(lc.digest(p/"Host.exe")==j["host_sha256"] and not b.lease_busy(p),"Receiving host mismatch or already connected")
            return status(save(j,"provisioned"))
        require(j["phase"]=="provisioned","Provision first")
        obj=handoff()
        if action=="dispatch":
            require(not wp.existing(journal),"Handoff already recorded; observe only")
            original(j)
            require(not wp.existing(entry),"Managed label already exists")
            req=obj.dispatch(b.render(eid,build).encode("utf8"),timeout)
            return {"state":"dispatched","request":req,"application_healthy":False}
        recorded=obj.load()
        require(recorded["old_digest"]==digest,"Handoff predecessor digest mismatch")
        if action=="observe":
            return dict(obj.observe(),application_healthy=False)
        require(action=="adopt","Unknown phase")
        # No implicit observation or cleanup: require separate verified observe.
        require(recorded["phase"]=="verified","Observe verified handoff first")
        pair=ow.adopt(obj)
        require(pair["phase"]=="ready","Adoption not ready")
        return status(save(j,"adopted"))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=ACTIONS);p.add_argument("deployment")
    p.add_argument("--id",required=True);p.add_argument("--transaction-id",required=True)
    p.add_argument("--legacy-root",type=Path,required=True);p.add_argument("--source",type=Path,required=True)
    p.add_argument("--build",required=True);p.add_argument("--digest",required=True)
    p.add_argument("--confirm-quiesced",action="store_true");p.add_argument("--timeout",type=int,default=10)
    a=p.parse_args()
    try:
        result=execute(a.action,a.deployment,a.id,a.transaction_id,a.legacy_root,a.build,a.digest,a.source,
                       confirm=a.confirm_quiesced,timeout=a.timeout)
        print(json.dumps({"ok":True,"result":result}),flush=True);return 0
    except Exception as exc:
        print(json.dumps({"ok":False,"error":str(exc)}),flush=True);return 1

if __name__=="__main__":sys.exit(main())
