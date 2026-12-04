"""Verify side-by-side installation from actual committed source archives."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

REPO=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location("packager",REPO/"scripts/package-release.py")
pkg=importlib.util.module_from_spec(spec);spec.loader.exec_module(pkg)
commit=subprocess.check_output(["git","-C",str(REPO),"rev-parse","HEAD"],text=True).strip()
checks=[]
def check(name,ok):
    checks.append({"name":name,"passed":bool(ok)})
    print(json.dumps(checks[-1]),flush=True)
    if not ok:raise RuntimeError(name)
with tempfile.TemporaryDirectory(prefix="extensionops-install-") as d:
    base=Path(d);root=base/"owned"
    def invoke(*args,ok=True,json_output=True):
        p=subprocess.run([sys.executable,str(REPO/"scripts/install-release.py"),"--root",str(root),*args],capture_output=True,text=True,encoding="utf8",timeout=90,creationflags=subprocess.CREATE_NO_WINDOW)
        if (p.returncode==0)!=ok:raise RuntimeError(p.stdout+" "+p.stderr)
        return json.loads(p.stdout)["result"] if json_output and ok else p.stdout
    versions=("0.1.0-test.1","0.1.0-test.2")
    for v in versions:
        data=pkg.build(commit,v);archive=base/(v+".zip");archive.write_bytes(data)
        check("install_"+v,invoke("install","--archive",str(archive),"--sha256",hashlib.sha256(data).hexdigest())["version"]==v)
    check("initial_inactive",invoke("status")["active"]=={"generation":0,"version":None})
    check("activate_first",invoke("activate",versions[0],"--expect-generation","0")["version"]==versions[0])
    check("installed_cli_first","hello" in invoke("run","bridge","render","--id","a"*32,"--build","build-v1",json_output=False))
    check("installed_migration_cli_available","fallback-publish" in invoke("run","migration","--help",json_output=False))
    check("upgrade_second",invoke("activate",versions[1],"--expect-generation","1")["version"]==versions[1])
    check("installed_cli_second","build-v2" in invoke("run","bridge","render","--id","b"*32,"--build","build-v2",json_output=False))
    check("stale_generation_refused","generation" in invoke("activate",versions[0],"--expect-generation","1",ok=False))
    check("rollback_first",invoke("activate",versions[0],"--expect-generation","2")["version"]==versions[0])
    check("rollback_cli","build-v1" in invoke("run","bridge","render","--id","a"*32,"--build","build-v1",json_output=False))
    check("active_uninstall_refused","Deactivate" in invoke("uninstall",versions[0],"--confirm",ok=False))
    r=invoke("uninstall",versions[1],"--confirm")
    check("inactive_uninstalled_with_backup",r["state"]=="uninstalled" and Path(r["payload_retained"]).is_dir())
    check("deactivate",invoke("deactivate","--expect-generation","3")["version"] is None)
    r=invoke("uninstall",versions[0],"--confirm")
    check("final_package_removed_with_backup",r["state"]=="uninstalled" and Path(r["payload_retained"]).is_dir())
    s=invoke("status")
    check("empty_installed_inventory",s["installed"]==[] and s["active"]=={"generation":4,"version":None})
    check("runtime_state_retained",all((root/"state"/v).is_dir() for v in versions))
print(json.dumps({"passed":True,"commit":commit,"checks":len(checks),"test_state_removed":not base.exists()}))
