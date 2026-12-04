"""Reproduce the installed-release integrity incident and its supported recovery.

Uses actual committed source archives in a disposable shared-state root:
1. the external invocation behind the 2026-12 incident (installed
   payload CLI run with a bare interpreter), now refused before any effect, and
   the stable root command that replaces it;
2. genuine bytecode contamination, refusal, observation and repair;
3. modified payload restoration from the receipted archive;
4. a clean isolated usage failure that must not retain an execution record;
5. a killed launcher whose orphaned child must block reconciliation until
   the orphan is gone.
No browser, registry or personal state is used.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import py_compile
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode=True
REPO=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location("packager",REPO/"scripts/package-release.py")
pkg=importlib.util.module_from_spec(spec);spec.loader.exec_module(pkg)
commit=subprocess.check_output(["git","-C",str(REPO),"rev-parse","HEAD"],text=True).strip()
checks=[]
def check(name,ok,detail=None):
    checks.append({"name":name,"passed":bool(ok),**({"detail":detail} if detail is not None and not ok else {})})
    print(json.dumps(checks[-1]),flush=True)
    if not ok:raise RuntimeError(name)
def bare_env(**extra):
    env={k:v for k,v in os.environ.items() if k not in ("PYTHONDONTWRITEBYTECODE","PYTHONPYCACHEPREFIX")}
    env.update(extra);return env

with tempfile.TemporaryDirectory(prefix="extensionops-integrity-") as d:
    base=Path(d);root=base/"owned"
    def invoke(*args,ok=True):
        p=subprocess.run([sys.executable,"-B",str(REPO/"scripts/install-release.py"),"--root",str(root),*args],capture_output=True,text=True,encoding="utf8",timeout=120,creationflags=subprocess.CREATE_NO_WINDOW)
        if (p.returncode==0)!=ok:raise RuntimeError(p.stdout+" "+p.stderr)
        return p
    def status(ok=True):return json.loads(invoke("status",ok=ok).stdout)
    version="0.2.0-integrity.1"
    data=pkg.build(commit,version);archive=base/(version+".zip");archive.write_bytes(data);digest=hashlib.sha256(data).hexdigest()
    check("install_shared",json.loads(invoke("install","--archive",str(archive),"--sha256",digest,"--shared-state").stdout)["result"]["version"]==version)
    check("activate",json.loads(invoke("activate",version,"--expect-generation","0").stdout)["result"]["version"]==version)
    payload=root/"releases"/version
    installed_installer=payload/"scripts/install-release.py"

    # 1. The incident invocation: installed payload CLI, bare interpreter, separate state.
    external=base/"external-state";external.mkdir()
    env=bare_env(EXTENSIONOPS_HOME=str(external),EXTENSIONOPS_HOST_BINARY=str(payload/"build/Host.exe"))
    refusals=[]
    for argv in ([str(payload/"extensionops.py"),"stage","fixture","--source",str(base/"absent")],
                 [str(payload/"extensionops.py"),"deploy","status","fixture"],
                 [str(payload/"src/extensionops/bridge.py"),"status","--id","a"*32]):
        p=subprocess.run([sys.executable,*argv],cwd=base,env=env,capture_output=True,text=True,encoding="utf8",timeout=60,creationflags=subprocess.CREATE_NO_WINDOW)
        refusals.append(p.returncode==2 and "only through the installer" in p.stdout)
    check("direct_payload_entry_refused",all(refusals),refusals)
    check("refused_entry_created_no_state",not any(external.iterdir()))
    subprocess.run([sys.executable,str(installed_installer),"--root",str(root),"status"],cwd=base,env=bare_env(),capture_output=True,timeout=60,creationflags=subprocess.CREATE_NO_WINDOW)
    check("external_bare_invocations_leave_payload_verified",not list(payload.rglob("__pycache__")) and status()["result"]["unverified"]=={})
    # The supported route is a stable, version-independent root command.
    stable=subprocess.run([sys.executable,str(root/"extensionops.py"),"bridge","render","--id","a"*32,"--build","b1"],cwd=base,env=bare_env(),
                          capture_output=True,text=True,encoding="utf8",timeout=60,creationflags=subprocess.CREATE_NO_WINDOW)
    check("stable_root_command_runs_active_release",stable.returncode==0 and "org.extensionops.dev_reload."+"a"*32 in stable.stdout,stable.stdout+stable.stderr)
    check("stable_root_command_leaves_payload_verified",not list(payload.rglob("__pycache__")) and status()["result"]["active_executions"]==0)

    # 2. Genuine bytecode, as a pre-fix release or external import would write it.
    source=payload/"src/extensionops/application_policy.py"
    pyc=payload/"src/extensionops/__pycache__/application_policy.cpython-312.pyc"
    py_compile.compile(str(source),cfile=str(pyc),doraise=True)
    rel="src/extensionops/__pycache__/application_policy.cpython-312.pyc"
    s=status(ok=False)
    check("contaminated_active_release_reported",s["ok"] is False and s["result"]["unverified"][version]["unexpected"]==[rel] and s["result"]["installed"]==[],s)
    refused=invoke("run","bridge","render","--id","a"*32,"--build","b1",ok=False).stdout
    check("contaminated_release_refuses_execution","Release file mismatch: "+rel in refused,refused)
    pyc_digest=hashlib.sha256(pyc.read_bytes()).hexdigest()
    r=json.loads(invoke("repair",version).stdout)["result"]
    q=Path(r["quarantine"])
    check("repair_quarantines_with_evidence",r["moved"]==[rel] and hashlib.sha256((q/"payload"/rel).read_bytes()).hexdigest()==pyc_digest
          and json.loads((q/"repair.json").read_text(encoding="utf8"))["phase"]=="verified",r)
    check("repaired_release_verified",status()["result"]["installed"]==[version])
    check("repaired_release_executes","hello" in invoke("run","bridge","render","--id","a"*32,"--build","b1").stdout)

    # 3. Modified payload file: restoration only from the receipted archive.
    readme=payload/"README.md";original=readme.read_bytes();readme.write_bytes(b"tampered")
    check("modified_file_requires_archive","--archive" in invoke("repair",version,ok=False).stdout)
    r=json.loads(invoke("repair",version,"--archive",str(archive),"--sha256",digest).stdout)["result"]
    check("modified_file_restored",r["restored"]==["README.md"] and readme.read_bytes()==original and status()["result"]["installed"]==[version])

    # 4. A clean isolated failure (usage error before any lease) releases its record.
    p=invoke("run","isolated","--help",ok=False)
    s=status()["result"]
    check("clean_isolated_failure_not_retained",s["execution_reconciliation_required"] is False and s["active_executions"]==0,s)

    # 5. Killed launcher with an orphaned child.
    launcher=subprocess.Popen([sys.executable,"-B",str(REPO/"scripts/install-release.py"),"--root",str(root),"run","mcp","--allow-id","a"*32],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW)
    deadline=time.monotonic()+30
    while time.monotonic()<deadline and status()["result"]["active_executions"]!=1:time.sleep(.2)
    check("long_running_execution_active",status()["result"]["active_executions"]==1)
    folded=str(payload).casefold()
    def payload_processes():
        script=("@(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine } | ForEach-Object { [pscustomobject]@{pid=[int64]$_.ProcessId;command=[string]$_.CommandLine} }) | ConvertTo-Json -Compress")
        out=subprocess.run(["powershell","-NoProfile","-NonInteractive","-Command",script],capture_output=True,text=True,timeout=60,creationflags=subprocess.CREATE_NO_WINDOW).stdout
        return [x for x in json.loads(out) if folded+"\\extensionops.py" in x["command"].casefold() or folded+"\\src\\" in x["command"].casefold()]
    def orphans():return [x["pid"] for x in payload_processes() if "mcp_adapter.py" in x["command"]]
    deadline=time.monotonic()+30
    while time.monotonic()<deadline and not orphans():time.sleep(.2)
    children=orphans()
    check("adapter_child_running",len(children)==1)
    subprocess.run(["taskkill","/PID",str(launcher.pid),"/F"],capture_output=True,timeout=30)
    launcher.wait(timeout=30)
    s=status()["result"]
    check("killed_launcher_leaves_uncertain_record",s["execution_reconciliation_required"] is True and s["active_executions"]==0,s)
    blocked=invoke("run","bridge","render","--id","a"*32,"--build","b1",ok=False).stdout
    check("uncertain_record_blocks_runs","reconcile" in blocked,blocked)
    refused=invoke("reconcile",ok=False).stdout
    check("reconcile_refused_while_orphan_survives","payload_process:"+str(children[0]) in refused,refused)
    subprocess.run(["taskkill","/PID",str(children[0]),"/F"],capture_output=True,timeout=30)
    deadline=time.monotonic()+20
    while time.monotonic()<deadline and payload_processes():time.sleep(.2)
    check("orphans_exited",not payload_processes())
    r=json.loads(invoke("reconcile").stdout)["result"]
    check("reconcile_after_orphan_exit",r["state"]=="reconciled" and r["reconciled"][0]["command"]=="mcp" and (root/"reconciled").is_dir(),r)
    s=status()["result"]
    check("execution_admission_restored",s["execution_reconciliation_required"] is False and "hello" in invoke("run","bridge","render","--id","a"*32,"--build","b1").stdout)
    check("payload_still_verified_after_all_scenarios",s["installed"]==[version] and not list(payload.rglob("__pycache__")))
print(json.dumps({"passed":True,"commit":commit,"checks":len(checks),"test_state_removed":not base.exists()}))
