"""Qualify the actual legacy CLI's cooperative locks with a disposable identity."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

REPO=Path(__file__).resolve().parents[2]
p=argparse.ArgumentParser(description=__doc__)
p.add_argument("--legacy-root",required=True,type=Path)
a=p.parse_args()
root=Path(tempfile.mkdtemp(prefix="eo-guard-"))
legacy=root/"legacy";legacy.mkdir()
os.environ["EXTENSIONOPS_HOME"]=str(root/"new")
sys.path.insert(0,str(REPO/"src/extensionops"))
import bridge as b
import transaction as tx
import legacy_guard as g
import handoff as h

checks=[]
def check(name,ok):
    print(json.dumps({"name":name,"passed":bool(ok)}),flush=True)
    if not ok:raise RuntimeError(name)
    checks.append(name)
def cli(script,*args):
    r=subprocess.run([sys.executable,"-B",str(legacy/script),*map(str,args)],capture_output=True,text=True,encoding="utf8",timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
    return r.returncode,json.loads(r.stdout)
eid=None;enrolled=False;guard=None;passed=False
try:
    for filename in ("bridge.py","stage.py","Host.exe","dev-reload.js","mcp_adapter.py"):
        shutil.copyfile(a.legacy_root/filename,legacy/filename)
    source=root/"source";source.mkdir()
    (source/"manifest.json").write_text(json.dumps({"manifest_version":3,"name":"Guard fixture","version":"1.0","background":{"service_worker":"worker.js"}}),encoding="utf8")
    (source/"worker.js").write_text("// original",encoding="utf8")
    rc,r=cli("stage.py","fixture","--source",source)
    check("legacy_initial_stage",rc==0 and r["ok"])
    meta=r["result"];eid=meta["id"];dest=legacy/"deployments"/"fixture";artifact=dest/"extension"
    check("new_registration_absent",b.registration(eid) is None)
    rc,r=cli("bridge.py","provision","--id",eid,"--confirm")
    check("legacy_fixture_provisioned",rc==0 and r["ok"]);enrolled=True
    h.endpoint(legacy,eid,h.NAMES[0])
    before=tx.digest_tree(artifact)
    guard=g.Guard(legacy,"fixture",eid,root/"guard.json")
    with b.channel_lock(eid):
        guard.acquire()
        check("durable_barrier_verified",guard.verify()["phase"]=="frozen")
    (source/"worker.js").write_text("// update",encoding="utf8")
    rc,r=cli("stage.py","fixture","--source",source)
    check("actual_legacy_stage_blocked",rc!=0 and "lock" in r["error"].lower())
    rc,r=cli("bridge.py","reload","--id",eid,"--build",meta["build"],"--timeout","5")
    check("actual_legacy_reload_blocked",rc!=0 and "lock" in r["error"].lower())
    rc,r=cli("bridge.py","retire","--id",eid,"--confirm")
    check("actual_legacy_retire_blocked",rc!=0 and "busy" in r["error"].lower())
    rc,r=cli("bridge.py","status","--id",eid)
    check("legacy_readonly_status_available",rc==0 and r["ok"])
    check("artifact_unchanged",tx.digest_tree(artifact)==before)
    check("no_legacy_request",not (legacy/"channels"/eid/"request.json").exists())
    with b.channel_lock(eid):
        check("explicit_barrier_release",guard.release()["phase"]=="released")
    rc,r=cli("stage.py","fixture","--source",source)
    check("legacy_stage_after_release",rc==0 and r["ok"] and r["result"]["build"]!=meta["build"])
    rc,r=cli("bridge.py","retire","--id",eid,"--confirm")
    check("legacy_fixture_retired",rc==0 and r["ok"])
    enrolled=False
    passed=True
finally:
    # Never erase a possibly enrolled host or an uncertain lock on failure.
    if not enrolled and passed:
        shutil.rmtree(root)
        print(json.dumps({"passed":True,"checks":len(checks),"state_removed":not root.exists()}),flush=True)
    else:
        print("Retained disposable fixture for inspection: "+str(root),flush=True)
