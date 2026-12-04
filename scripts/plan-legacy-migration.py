"""Read-only assessment of a legacy development enrollment. No cutover."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import sys
sys.dont_write_bytecode=True  # never write bytecode beside verified installed sources
import time
import winreg

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src/extensionops"))
import windows_paths as wp

REG="Software\\Microsoft\\Edge\\NativeMessagingHosts\\"
ID=re.compile(r"[a-p]{32}")
BUILD=re.compile(r"[a-f0-9]{64}")
LABEL=re.compile(r"[a-z0-9][a-z0-9-]{0,39}")

def require(ok,message):
    if not ok:raise RuntimeError(message)

def read(p):
    require(wp.existing(p) and p.is_file(),"Missing metadata: "+p.name)
    require(p.stat().st_size<=65536,"Oversized metadata: "+p.name)
    return json.loads(p.read_text(encoding="utf8"))

def registration(name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,REG+name) as key:
            subs,values,_=winreg.QueryInfoKey(key)
            if subs or values!=1:return {"state":"conflict"}
            label,value,kind=winreg.EnumValue(key,0)
            if label!="" or kind!=winreg.REG_SZ:return {"state":"conflict"}
            return {"state":"present","manifest":value}
    except FileNotFoundError:
        return {"state":"absent"}

def busy(channel):
    p=channel/"connected.lock"
    if not wp.existing(p):return False
    try:
        with p.open("rb"):return False
    except PermissionError:return True

def tree(folder):
    require(wp.existing(folder) and folder.is_dir(),"Artifact missing")
    files=[];size=0
    import os
    for parent,dirs,names in os.walk(folder,followlinks=False):
        for n in dirs+names:
            require(wp.existing(Path(parent)/n),"Artifact changed")
        for n in names:
            p=Path(parent)/n
            size+=p.stat().st_size
            files.append(p)
            require(len(files)<=10000 and size<=260*1024*1024,"Artifact exceeds inspection limit")
    require(files,"Empty artifact")
    digest=hashlib.sha256()
    for p in sorted(files,key=lambda x:x.relative_to(folder).as_posix()):
        digest.update(p.relative_to(folder).as_posix().encode("utf8")+b"\0"+hashlib.sha256(p.read_bytes()).digest())
    return digest.hexdigest()

def plan(legacy,label):
    legacy=wp.lexical(legacy)
    require(wp.existing(legacy) and legacy.is_dir(),"Legacy root unavailable")
    require(isinstance(label,str) and LABEL.fullmatch(label),"Invalid deployment label")
    dest=legacy/"deployments"/label
    ident=read(dest/"identity.json")
    require(isinstance(ident,dict) and set(ident)=={"id","source","key"},"Unknown legacy identity format")
    eid=ident["id"]
    require(isinstance(eid,str) and ID.fullmatch(eid),"Invalid extension identity")
    derived="".join(chr(97+int(x,16)) for x in hashlib.sha256(base64.b64decode(ident["key"],validate=True)).hexdigest()[:32])
    require(derived==eid,"Public key does not match extension ID")
    channel=legacy/"channels"/eid
    require(wp.existing(channel) and channel.is_dir(),"Missing legacy channel")
    old="local.agents.dev_reload."+eid
    new="org.extensionops.dev_reload."+eid
    expected={"name":old,"description":"Local development self-reload only","path":str(channel/"Host.exe"),"type":"stdio","allowed_origins":["chrome-extension://"+eid+"/"]}
    require(read(channel/"config.json")=={"extension_id":eid},"Channel identity mismatch")
    require(read(channel/"native-host.json")==expected,"Legacy native manifest mismatch")
    reg=registration(old)
    require(reg=={"state":"present","manifest":str(channel/"native-host.json")},"Legacy registration mismatch")
    candidate=registration(new)
    meta=read(dest/"staged.json")
    require(meta.get("id")==eid and meta.get("deployment")==label and meta.get("path")==str(dest/"extension") and isinstance(meta.get("build"),str) and BUILD.fullmatch(meta["build"]),"Legacy staged identity mismatch")
    target=dest/"extension"
    manifest=read(target/"manifest.json")
    require(manifest.get("manifest_version")==3 and manifest.get("key")==ident["key"] and manifest.get("name")==meta.get("name") and manifest.get("version")==meta.get("version"),"Staged manifest mismatch")
    wrapper=target/"local-dev-reload.js"
    require(wp.existing(wrapper) and wrapper.is_file() and wrapper.stat().st_size<=65536,"Legacy wrapper missing")
    script=wrapper.read_text(encoding="utf8")
    require('const HOST = "'+old+'";' in script and 'const BUILD = "'+meta["build"]+'";' in script,"Legacy wrapper identity mismatch")
    require(wp.existing(channel/"Host.exe") and (channel/"Host.exe").is_file(),"Legacy host binary missing")
    first_busy=busy(channel)
    artifact=tree(target)
    retained=wp.existing(dest/"previous")
    history=[p.name for p in dest.iterdir() if p.name.startswith("archive-")]
    pending=[p.name for p in (channel/"command.lock",channel/"request.json",dest/"command.lock",dest/"transaction.json") if wp.existing(p)]
    source=wp.lexical(Path(ident["source"]))
    source_available=wp.existing(source) and source.is_dir()
    second_busy=busy(channel)
    # This observation is not a lease or a cutover authorization.
    blockers=[]
    if read(dest/"staged.json")!=meta or read(dest/"identity.json")!=ident or registration(old)!=reg or registration(new)!=candidate:
        blockers.append("legacy_state_changed_during_observation")
    if first_busy or second_busy:blockers.append("legacy_worker_connected")
    if retained:blockers.append("previous_artifact_requires_reconciliation")
    if pending:blockers.append("pending_legacy_operation")
    if candidate["state"]!="absent":blockers.append("new_host_registration_conflict")
    if not source_available:blockers.append("reviewed_source_unavailable")
    # Host namespace and browser artifact path change even when disconnected.
    blockers.append("explicit_browser_and_host_cutover_required")
    return {"mode":"read_only","deployment":label,"id":eid,"build":meta["build"],
            "artifact_sha256":artifact,"legacy_host":old,"new_host":new,
            "legacy_connected":first_busy or second_busy,"previous_retained":retained,
            "history_count":len(history),"pending_entries":pending,"source_available":source_available,
            "blockers":blockers,"cutover_ready":False,"observed_at":int(time.time())}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--legacy-root",required=True,type=Path)
    p.add_argument("--deployment",required=True)
    a=p.parse_args()
    try:
        print(json.dumps({"ok":True,"result":plan(a.legacy_root,a.deployment)}))
        return 0
    except Exception as e:
        print(json.dumps({"ok":False,"error":str(e)}))
        return 1
if __name__=="__main__":sys.exit(main())
