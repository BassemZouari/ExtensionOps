"""Durable cross-namespace handoff core, not a live migration command.

Caller must own both enrollments, quiesce all legacy writers and hold the
deployment lock and shared extension-ID mutex throughout each operation.
Recovery observes only; it never republishes a request or guesses rollback.
"""
import base64
import hashlib
import os
import re
from pathlib import Path
import time
import uuid
import winreg

import bridge as b
import transaction as tx
import windows_paths as wp

WRAPPER="local-dev-reload.js"
NAMES=("local.agents.dev_reload.","org.extensionops.dev_reload.")

def endpoint(root,eid,namespace,guard=None):
    b.require(namespace in NAMES,"Unsupported host namespace")
    b.eid_ok(eid)
    root=wp.lexical(root)
    p=root/"channels"/eid
    b.require(wp.existing(p) and p.is_dir(),"Missing channel")
    name=namespace+eid
    expected={"name":name,"description":"Local development self-reload only","path":str(p/"Host.exe"),
              "type":"stdio","allowed_origins":["chrome-extension://"+eid+"/"]}
    b.require(b.read(p/"config.json")=={"extension_id":eid},"Channel identity mismatch")
    b.require(b.read(p/"native-host.json")==expected,"Native host manifest mismatch")
    b.require(wp.existing(p/"Host.exe") and (p/"Host.exe").is_file(),"Missing host binary")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,b.REG+name) as key:
        subkeys,values,_=winreg.QueryInfoKey(key)
        b.require(subkeys==0 and values==1 and winreg.EnumValue(key,0)==("",str(p/"native-host.json"),winreg.REG_SZ),
                  "Exact registry enrollment required")
    if guard is not None:
        b.require(namespace==NAMES[0] and guard.root==root and guard.eid==eid,"Guard endpoint mismatch")
        guard.verify()
    else:b.require(not wp.existing(p/"command.lock"),"Pending legacy operation")
    for f in (root/"lifecycle"/(eid+".json"),p/"retiring.json"):
        b.require(not wp.existing(f),"Pending lifecycle or legacy operation")
    return p

def digest(data):return hashlib.sha256(data).hexdigest()
def encode(data):return base64.b64encode(data).decode("ascii")
def decode(data):
    result=base64.b64decode(data,validate=True)
    b.require(0<len(result)<=65536,"Invalid wrapper size")
    return result

def validate_wrapper(data,namespace,eid,build):
    script=data.decode("utf8")
    b.require('const HOST = "'+namespace+eid+'";' in script and
              'const BUILD = "'+build+'";' in script,"Wrapper identity mismatch")

def replace_wrapper(path,data):
    b.require(wp.existing(path) and path.is_file(),"Wrapper unavailable")
    tmp=path.with_name(path.name+"."+uuid.uuid4().hex+".tmp")
    created=False
    try:
        with tmp.open("xb") as f:
            created=True
            f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if created:tmp.unlink(missing_ok=True)

class Handoff:
    """Exact persisted intent for a single forward or reverse handoff."""
    def __init__(self,journal,artifact,eid,build,sender_root,receiver_root,sender_namespace,receiver_namespace,guard=None):
        self.path=wp.lexical(journal);self.artifact=wp.lexical(artifact)
        self.eid=b.eid_ok(eid)
        b.require(isinstance(build,str) and tx.DIGEST.fullmatch(build),"Exact build required")
        self.build=build
        b.require({sender_namespace,receiver_namespace}==set(NAMES),"Distinct namespaces required")
        self.sender=wp.lexical(sender_root);self.receiver=wp.lexical(receiver_root)
        b.require(self.sender!=self.receiver,"Distinct channel roots required")
        self.sn=sender_namespace;self.rn=receiver_namespace
        legacy_root=self.sender if self.sn==NAMES[0] else self.receiver
        b.require(self.artifact.name=="extension" and self.artifact.parent.parent==legacy_root/"deployments"
                  and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}",self.artifact.parent.name),"Exact legacy deployment path required")
        self.binding={"artifact":str(self.artifact),"eid":eid,"build":build,"sender":str(self.sender),
                      "receiver":str(self.receiver),"sender_namespace":self.sn,"receiver_namespace":self.rn}
        b.require(self.path.parent!=self.artifact and self.artifact not in self.path.parents,
                  "Journal must be outside artifact")

        self.guard=guard
        if guard is not None:
            import legacy_guard
            new_root=self.receiver if self.rn==NAMES[1] else self.sender
            ref=guard.reference()
            legacy_guard.from_reference(ref,legacy_root,self.artifact.parent.name,eid,new_root)
            self.binding["guard"]=ref

    def endpoints(self):
        if self.guard is None:
            return (endpoint(self.sender,self.eid,self.sn),endpoint(self.receiver,self.eid,self.rn))
        b.require(self.guard.reference()==self.binding["guard"],"Handoff guard changed")
        return (endpoint(self.sender,self.eid,self.sn,self.guard if self.sn==NAMES[0] else None),
                endpoint(self.receiver,self.eid,self.rn,self.guard if self.rn==NAMES[0] else None))

    def load(self):
        j=b.read(self.path)
        b.require(isinstance(j,dict) and type(j.get("schema")) is int and j["schema"]==1 and j.get("binding")==self.binding,
                  "Handoff journal binding mismatch")
        b.require(j.get("phase") in ("intent","verified"),"Unknown handoff phase")
        req=j.get("request")
        b.require(b.valid_request(req) and req["build"]==self.build,"Invalid handoff request")
        old,new=decode(j["old_wrapper"]),decode(j["new_wrapper"])
        validate_wrapper(old,self.sn,self.eid,self.build);validate_wrapper(new,self.rn,self.eid,self.build)
        for key in ("old_digest","new_digest"):
            b.require(isinstance(j.get(key),str) and tx.DIGEST.fullmatch(j[key]),"Invalid artifact digest")
        b.require(j["old_digest"]!=j["new_digest"],"Ambiguous artifact")
        if j["phase"]=="verified":
            b.require(b.acknowledgement(self.eid,req,j["observed"]),"Invalid historical handoff receipt")
        return j

    def dispatch(self,candidate,timeout=5):
        """Create one intent and publish at most once. Explicit caller action."""
        b.require(type(timeout) is int and 5<=timeout<=90,"Invalid timeout")
        b.require(not wp.existing(self.path),"Handoff already recorded; observe only")
        src,dst=self.endpoints()
        b.require(not any(wp.existing(p/"request.json") for p in (src,dst)),"Unreconciled native request")
        before=b.status_at(src,self.eid)
        b.require(before.get("connected") is True and before.get("build")==self.build
                  and isinstance(before.get("boot"),str) and b.TOKEN.fullmatch(before["boot"]),"Exact sending worker unavailable")
        b.require(not b.lease_busy(dst),"Receiving host already connected")
        manifest=b.read(self.artifact/"manifest.json")
        import stage
        b.require(manifest.get("manifest_version")==3 and stage.identity(manifest["key"])==self.eid,"Artifact identity mismatch")
        wrapper=self.artifact/WRAPPER
        b.require(wp.existing(wrapper) and wrapper.is_file() and wrapper.stat().st_size<=65536,"Invalid wrapper")
        old=wrapper.read_bytes()
        b.require(isinstance(candidate,bytes) and 0<len(candidate)<=65536,"Invalid candidate wrapper")
        validate_wrapper(old,self.sn,self.eid,self.build);validate_wrapper(candidate,self.rn,self.eid,self.build)
        old_hash=tx.digest_tree(self.artifact)
        new_hash=tx.digest_tree(self.artifact,wrapper_override=candidate)
        req={"type":"reload","nonce":uuid.uuid4().hex,"boot":before["boot"],"build":self.build,
             "expires":int(time.time())+timeout}
        j={"schema":1,"binding":self.binding,"phase":"intent","request":req,"old_wrapper":encode(old),
           "new_wrapper":encode(candidate),"old_digest":old_hash,"new_digest":new_hash}
        wp.mkdir(self.path.parent)
        b.atomic(self.path,j)
        # Failure anywhere from this point retains intent and never permits
        # automatic resend, including the window before request publication.
        b.require(tx.digest_tree(self.artifact)==old_hash,"Artifact changed before dispatch")
        replace_wrapper(wrapper,candidate)
        b.require(tx.digest_tree(self.artifact)==new_hash,"Candidate artifact mismatch")
        b.require(int(time.time())<req["expires"],"Request expired before publication")
        b.require(not wp.existing(src/"request.json"),"Unexpected sending request")
        b.atomic(src/"request.json",req)
        return req

    def observe(self):
        """Reconcile only exact evidence. No wrapper writes or request replay."""
        j=self.load();src,dst=self.endpoints();req=j["request"]
        if j["phase"]=="verified":
            # A crash after writing the journal but before sender cleanup is
            # recoverable; historical evidence is not current connectivity.
            self.finish_sender(src,req)
            return {"state":"verified","historical":True,"request":req,"observed":j["observed"]}
        b.require(tx.digest_tree(self.artifact) in (j["old_digest"],j["new_digest"]),"Artifact diverged from handoff")
        if wp.existing(src/"request.json"):
            b.require(b.read(src/"request.json")==req,"Sending request mismatch")
        # No request may mean death before publication. Never republish.
        # Only an exact receiving nonce can resolve that ambiguity.
        b.require(not wp.existing(dst/"request.json"),"Unexpected receiving request")
        observed=b.status_at(dst,self.eid)
        if not b.acknowledgement(self.eid,req,observed) or b.lease_busy(src):
            return {"state":"uncertain","request":req,"expired":int(time.time())>req["expires"]}
        b.require(tx.digest_tree(self.artifact)==j["new_digest"],"Receiving artifact mismatch")
        if int(time.time())<=req["expires"]:
            return {"state":"pending","request":req}
        j["phase"]="verified";j["observed"]=observed
        b.atomic(self.path,j)
        self.finish_sender(src,req)
        return {"state":"verified","historical":False,"request":req,"observed":observed}

    def finish_sender(self,src,req):
        if not wp.existing(src/"request.json"):return
        b.require(b.read(src/"request.json")==req,"Sending request mismatch")
        b.require(int(time.time())>req["expires"],"Sending request not expired")
        receipt=b.recorded_receipt(src,self.eid,req)
        if receipt is None:
            # Sender cannot acknowledge a worker in the receiving namespace.
            # Its local receipt remains uncertain; cross-host evidence lives
            # in this separate journal.
            observed=b.status_at(src,self.eid)
            b.require(not b.acknowledgement(self.eid,req,observed),"Unexpected sending acknowledgement")
            b.finish_request(src,req,"expired_uncertain",observed)
