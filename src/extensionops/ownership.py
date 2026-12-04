"""Explicit legacy-workspace ownership; no filesystem aliases or relocation.

Only the coordinated migration caller may publish an adoption. Ordinary
deployment operations resolve ready records and refuse pending records.
"""
import hashlib
import json
from pathlib import Path
import re
import uuid

import windows_paths as wp

LABEL=re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
ID=re.compile(r"[a-p]{32}")
HEX=re.compile(r"[a-f0-9]{64}")

def require(ok,msg):
    if not ok:raise RuntimeError(msg)

def read(path):
    require(wp.existing(path) and path.is_file(),"Missing ownership metadata")
    require(path.stat().st_size<=1024*1024,"Oversized ownership metadata")
    return json.loads(path.read_text(encoding="utf8"))

def record(entry):
    path=entry/"adoption.json"
    if not wp.existing(path):return None
    obj=read(path)
    require(isinstance(obj,dict) and set(obj) in ({"schema","phase","legacy_root","workspace_identity","identity","old_meta","new_meta","handoff_sha256"},{"schema","phase","legacy_root","workspace_identity","identity","old_meta","new_meta","handoff_sha256","guard"}) and
            type(obj["schema"]) is int and obj["schema"]==1 and obj["phase"] in ("pending","ready"),"Invalid adoption record")
    require(LABEL.fullmatch(entry.name),"Invalid adoption label")
    legacy=wp.lexical(Path(obj["legacy_root"]))
    require(legacy!=entry.parent and legacy not in entry.parents and entry.parent not in legacy.parents,
            "Adopted and managed roots must be disjoint")
    dest=legacy/"deployments"/entry.name
    require(wp.existing(dest) and dest.is_dir(),"Adopted workspace unavailable")
    st=dest.stat()
    require(st.st_ino!=0 and obj["workspace_identity"]==[st.st_dev,st.st_ino],"Adopted workspace identity changed")
    ident=obj["identity"]
    require(isinstance(ident,dict) and set(ident)=={"key","id","source"} and isinstance(ident.get("id"),str) and ID.fullmatch(ident["id"]) and read(dest/"identity.json")==ident,
            "Adopted identity mismatch")
    require(not wp.existing(entry/"identity.json"),"Ambiguous local and adopted ownership")
    require(isinstance(obj["handoff_sha256"],str) and HEX.fullmatch(obj["handoff_sha256"]),"Invalid handoff digest")
    for key in ("old_meta","new_meta"):
        meta=obj[key]
        require(isinstance(meta,dict) and meta.get("id")==ident["id"] and meta.get("deployment")==entry.name and meta.get("path")==str(dest/"extension"),"Adopted metadata binding mismatch")
    if "guard" in obj:
        import legacy_guard
        legacy_guard.from_reference(obj["guard"],legacy,entry.name,ident["id"],entry.parent.parent)
    return obj,dest

def resolve(entry):
    pair=record(entry)
    if pair is None:return entry
    obj,dest=pair
    require(obj["phase"]=="ready","Pending adoption; coordinated migration recovery required")
    return dest

def adopt(h):
    """Called with legacy workspace lock + channel mutex; caller quiesced.

    No browser action, registry mutation or arbitrary source path is accepted.
    A published pending record is resumed only from the same verified handoff.
    """
    import bridge as b
    import transaction as tx
    import stage
    import handoff
    require(h.sn==handoff.NAMES[0] and h.rn==handoff.NAMES[1] and h.receiver==b.ROOT,
            "Forward handoff into current runtime required")
    # Installed roots with the old contract must not gain external ownership.
    # The production orchestrator will use only schema-3 shared installations.
    require(not wp.existing(b.ROOT.parent.parent/"installation.json"),"Adoption requires shared-state contract 2")
    if wp.existing(b.ROOT.parent/"installation.json"):
        marker=read(b.ROOT.parent/"installation.json")
        require(b.ROOT.name=="runtime" and marker in ({"schema":3,"kind":"ExtensionOps side-by-side installation"},{"schema":4,"kind":"ExtensionOps side-by-side installation"}),
                "Adoption requires shared-state contract 2")
    dest=h.artifact.parent
    entry=b.ROOT/"deployments"/dest.name
    j=h.load()
    require(j["phase"]=="verified","Verified receiving receipt required")
    src,dst=h.endpoints()
    require(not b.lease_busy(src) and not any(wp.existing(p/"request.json") for p in (src,dst)),"Handoff not quiescent")
    require(b.acknowledgement(h.eid,j["request"],b.status_at(dst,h.eid)),"Current exact receiving worker required")
    require(tx.digest_tree(h.artifact)==j["new_digest"],"Handoff artifact changed")
    if h.guard is not None:h.guard.verify()
    else:
        require(not wp.existing(dest/"command.lock"),"Retained legacy operation requires reconciliation")
        require(not wp.existing(b.ROOT.parent/"installation.json"),"Installed adoption requires frozen legacy guard")
    require(not any(wp.existing(dest/name) for name in ("previous","transaction.json")),
            "Retained legacy operation requires reconciliation")
    ident=read(dest/"identity.json")
    require(stage.identity(ident["key"])==ident["id"]==h.eid,"Legacy identity mismatch")
    manifest=read(h.artifact/"manifest.json")
    require(manifest.get("key")==ident["key"] and manifest.get("manifest_version")==3,"Manifest identity mismatch")
    require(wp.existing(Path(ident["source"])) and Path(ident["source"]).is_dir(),"Reviewed source unavailable")
    current=read(dest/"staged.json")
    pair=record(entry)
    if pair is not None:
        previous,bound=pair
        require(bound==dest and previous["handoff_sha256"]==hashlib.sha256(h.path.read_bytes()).hexdigest(),"Adoption belongs to another handoff")
        old_meta,new_meta=previous["old_meta"],previous["new_meta"]
        require(current in (old_meta,new_meta),"Legacy metadata changed during adoption")
        if previous["phase"]=="ready":
            require(current==new_meta,"Ready adoption metadata changed")
            return previous
        obj=previous
    else:
        require(not wp.existing(entry),"Managed label already exists")
        require(b.managed_deployment(h.eid) is None,"Managed identity already exists")
        require(current.get("id")==h.eid and current.get("deployment")==dest.name and current.get("path")==str(h.artifact)
                and current.get("build")==h.build and current.get("name")==manifest.get("name") and current.get("version")==manifest.get("version"),"Legacy staged metadata mismatch")
        old_meta=current
        new_meta=dict(current,artifact_sha256=j["new_digest"],previous_retained=False)
        st=dest.stat();require(st.st_ino!=0,"Workspace identity unavailable")
        obj={"schema":1,"phase":"pending","legacy_root":str(h.sender),"workspace_identity":[st.st_dev,st.st_ino],
             "identity":ident,"old_meta":old_meta,"new_meta":new_meta,"handoff_sha256":hashlib.sha256(h.path.read_bytes()).hexdigest()}
        if h.guard is not None:obj["guard"]=h.guard.reference()
        wp.mkdir(entry.parent)
        # Publish from outside the deployment inventory. An interrupted
        # rename leaves only an inert preparation directory, never an invalid
        # deployment label. Keep its evidence if publication is uncertain.
        preparations=wp.mkdir(entry.parent.parent/"adoption-preparations")
        tmp=preparations/uuid.uuid4().hex
        tmp.mkdir()
        b.atomic(tmp/"adoption.json",obj)
        tmp.rename(entry)
    require(record(entry)[0]==obj,"Adoption record readback mismatch")
    b.atomic(dest/"staged.json",new_meta)
    tx.verify(dest,h.artifact,new_meta)
    obj=dict(obj,phase="ready")
    b.atomic(entry/"adoption.json",obj)
    require(resolve(entry)==dest,"Adoption publication failed")
    return obj
