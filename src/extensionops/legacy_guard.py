"""Durable compatibility barrier for cooperative legacy CLI writers.

Internal primitive: callers must quiesce any already-running retirement
operations and hold the extension identity mutex. No live migration command.
"""
import uuid
import os
from pathlib import Path
import re
import bridge as b
import windows_paths as wp

LABEL=re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
TOKEN=re.compile(r"[a-f0-9]{32}")

class Guard:
    def __init__(self,legacy_root,label,eid,journal):
        self.root=wp.lexical(legacy_root)
        b.require(isinstance(label,str) and LABEL.fullmatch(label),"Invalid legacy label")
        self.eid=b.eid_ok(eid)
        self.dest=self.root/"deployments"/label
        self.channel=self.root/"channels"/eid
        self.path=wp.lexical(journal)
        b.require(self.root not in self.path.parents and self.path!=self.root,"Guard journal must be outside legacy root")
        self.binding={"legacy_root":str(self.root),"label":label,"eid":eid}
        self.locks=[self.dest/"command.lock",self.channel/"command.lock"]

    def validate_binding(self):
        b.require(wp.existing(self.dest) and self.dest.is_dir() and wp.existing(self.channel) and self.channel.is_dir(),"Legacy deployment or channel unavailable")
        import stage
        ident=b.read(self.dest/"identity.json")
        b.require(ident["id"]==self.eid and stage.identity(ident["key"])==self.eid,"Legacy identity mismatch")
        b.require(b.read(self.channel/"config.json")=={"extension_id":self.eid},"Legacy channel identity mismatch")

    def load(self):
        j=b.read(self.path)
        b.require(isinstance(j,dict) and set(j)=={"schema","binding","token","phase"} and type(j["schema"]) is int and j["schema"]==1
                  and j["binding"]==self.binding and isinstance(j["token"],str) and TOKEN.fullmatch(j["token"])
                  and j["phase"] in ("acquiring","frozen","releasing","released"),"Invalid legacy guard journal")
        return j

    def marker(self,j):
        return {"kind":"ExtensionOps migration barrier","token":j["token"],"binding":self.binding}

    def owns(self,lock,j):
        if not wp.existing(lock):return False
        b.require(lock.is_dir(),"Legacy lock is not a directory")
        # Exact single-entry ownership can be established with at most two
        # directory entries; never materialize an arbitrarily large listing.
        with os.scandir(lock) as entries:
            first=next(entries,None)
            b.require(first is not None and first.name=="owner.json" and next(entries,None) is None,
                      "Ambiguous legacy lock contents")
        b.require(b.read(lock/"owner.json")==self.marker(j),"Foreign legacy lock")
        return True

    def acquire(self):
        self.validate_binding()
        b.require(not wp.existing(self.path),"Guard already recorded; inspect before proceeding")
        b.require(not any(wp.existing(lock) for lock in self.locks),"Legacy writer active or stale lock")
        b.require(not wp.existing(self.channel/"request.json"),"Pending legacy request")
        wp.mkdir(self.path.parent)
        j={"schema":1,"binding":self.binding,"token":uuid.uuid4().hex,"phase":"acquiring"}
        b.atomic(self.path,j)
        # Exclusive mkdir is the lock used by the original CLI. A partial
        # acquisition is deliberately retained and must be reconciled.
        for lock in self.locks:
            lock.mkdir()
            b.atomic(lock/"owner.json",self.marker(j))
        b.require(not wp.existing(self.channel/"request.json"),"Pending legacy request after barrier")
        j["phase"]="frozen"
        b.atomic(self.path,j)
        self.verify()
        return j

    def verify(self):
        self.validate_binding()
        j=self.load()
        b.require(j["phase"]=="frozen" and all(self.owns(lock,j) for lock in self.locks),"Legacy barrier not established")
        return j

    def release(self):
        """Explicit disposal/abort only before new host enrollment or adoption.

        No automatic release of uncertain partial ownership.
        """
        self.validate_binding()
        j=self.load()
        b.require(j["phase"] in ("frozen","releasing","released"),"Partial acquisition requires inspection")
        b.require(b.registration(self.eid) is None and b.managed_deployment(self.eid) is None,
                  "New host or managed ownership exists; legacy barrier must remain")
        b.require(not wp.existing(self.channel/"request.json"),"Pending legacy request")
        if j["phase"]=="released":
            b.require(not any(wp.existing(lock) for lock in self.locks),"Legacy lock reappeared")
            return j
        if j["phase"]=="frozen":
            self.verify()
            j["phase"]="releasing"
            b.atomic(self.path,j)
        for lock in reversed(self.locks):
            if self.owns(lock,j):
                # If interruption occurs between these two removals, the
                # empty lock is ambiguous and retained for manual inspection.
                (lock/"owner.json").unlink()
                lock.rmdir()
        j["phase"]="released"
        b.atomic(self.path,j)
        return j

    def reference(self):
        j=self.verify()
        return {"path":str(self.path),"token":j["token"]}

    def preserve_previous(self):
        """Archive retained legacy rollback bytes without claiming a verified build.

        Intent precedes rename. Reopening reconciles only exact digest evidence.
        Caller holds the workspace and extension locks with the barrier frozen.
        """
        import transaction as tx
        j=self.verify()
        previous=self.dest/"previous"
        archive=self.dest/("legacy-retained-"+j["token"])
        journal=self.path.parent/"previous.json"
        if wp.existing(journal):
            r=b.read(journal)
            b.require(isinstance(r,dict) and set(r)=={"token","digest","phase"} and r["token"]==j["token"] and r["phase"] in ("intent","archived","absent"),"Invalid previous archive journal")
        else:
            b.require(not wp.existing(archive),"Unexpected previous archive")
            r={"token":j["token"],"digest":tx.digest_tree(previous) if wp.existing(previous) else None,"phase":"intent" if wp.existing(previous) else "absent"}
            b.atomic(journal,r)
        if r["phase"]=="absent":
            b.require(r["digest"] is None and not wp.existing(previous) and not wp.existing(archive),"Unexpected retained artifact")
            return r
        b.require(isinstance(r["digest"],str) and tx.DIGEST.fullmatch(r["digest"]),"Invalid previous digest")
        if r["phase"]=="intent" and wp.existing(previous):
            b.require(not wp.existing(archive) and tx.digest_tree(previous)==r["digest"],"Previous artifact changed")
            previous.rename(archive)
        b.require(not wp.existing(previous) and tx.digest_tree(archive)==r["digest"],"Previous archive mismatch")
        r["phase"]="archived";b.atomic(journal,r)
        return r

def from_reference(ref,legacy,label,eid,runtime):
    b.require(isinstance(ref,dict) and set(ref)=={"path","token"} and isinstance(ref["token"],str) and TOKEN.fullmatch(ref["token"]),"Invalid guard reference")
    path=wp.lexical(Path(ref["path"]))
    b.require(path==runtime/"migrations"/eid/"guard.json","Guard journal outside expected runtime location")
    guard=Guard(legacy,label,eid,path)
    b.require(guard.reference()==ref,"Legacy guard reference changed")
    return guard
