"""Atomic enrollment and separately synchronized real-worker storage acceptance.

Worker target visibility is not an application readiness/storage barrier. Do
not require an atomic enrollment to wait for application-specific boot writes.
The separate storage fixture proves each durable boot before the next mutation.
"""
import argparse
import ctypes
import hashlib
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from enrollment_session import Session,cleanup_fixture,require
from restart_worker_evidence import BootEvidence,worker_source,atomic_worker_source,wait_atomic_report
REPO=Path(__file__).resolve().parents[2]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("--installed",action="store_true",help="Qualify exact committed shared-state installation")
parser.add_argument("--release-version",help="Exact source archive version for installed qualification")
parser.add_argument("--fixture-start-delay-ms",type=int,default=0,choices=(0,3000),
                    help="Delay only synthetic storage fixture initialization to exercise phase barriers")
args=parser.parse_args()
if args.release_version and not args.installed:parser.error("--release-version requires --installed")
root=Path(tempfile.mkdtemp(prefix="eo-restart-verified-")).resolve()
source=root/"source";source.mkdir()
storage_source=root/"storage-source";storage_source.mkdir()
runtime=root/"runtime"
env=dict(os.environ,EXTENSIONOPS_HOME=str(runtime))
node=shutil.which("node.exe") or shutil.which("node")
launcher=REPO/"src/browsers/edge-isolated.cjs"
profile="fixture";current=None;safe=True;installer=None;installed_ready=False
command_prefix=[node,str(launcher)]
ev={"checks":[],"passed":False,"recoveryPerformed":False,"installed":args.installed,
    "storageFixtureDelayMs":args.fixture_start_delay_ms,"storageFixtureMode":"separate-current-session"}
reports=queue.Queue(maxsize=32)
atomic_reports=queue.Queue(maxsize=32)
boot_evidence=None;atomic_id=None
phase_challenge=uuid.uuid4().hex;atomic_challenge=None
def check(name,value):
    ev["checks"].append({"name":name,"passed":bool(value)})
    print(json.dumps(ev["checks"][-1]),flush=True)
    require(value,name)
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        if self.path=="/challenge":challenge=phase_challenge
        elif self.path=="/atomic-challenge":challenge=atomic_challenge
        else:self.send_error(404);return
        if challenge is None:self.send_error(409);return
        data=challenge.encode("ascii")
        self.send_response(200);self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store");self.end_headers();self.wfile.write(data)
    def do_POST(self):
        size=int(self.headers.get("Content-Length","0"))
        if self.path not in ("/report","/atomic-report") or not 0<size<4096:self.send_error(400);return
        target=reports if self.path=="/report" else atomic_reports
        try:target.put_nowait(json.loads(self.rfile.read(size)))
        except (ValueError,queue.Full):
            self.send_error(400);return
        self.send_response(204);self.end_headers()
server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
threading.Thread(target=server.serve_forever,daemon=True).start()
def digest(directory):
    h=hashlib.sha256()
    for f in sorted(directory.rglob("*"),key=lambda f:f.relative_to(directory).as_posix()):
        if f.is_file():h.update(f.relative_to(directory).as_posix().encode()+b"\0"+hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()
def install_call(*operands,ok=True):
    r=subprocess.run(installer+list(operands),env=env,capture_output=True,text=True,encoding="utf8",
                     timeout=90,creationflags=subprocess.CREATE_NO_WINDOW)
    result=json.loads(r.stdout)
    require((r.returncode==0)==ok and result["ok"]==ok,"Unexpected installed operation: "+str(result))
    return result["result"] if ok else result["error"]
def safe_installed_cleanup():
    if not installed_ready:return True
    if list((runtime/"edge-extension-profiles").glob("*.lock")):return False
    r=install_call("status")
    return not r["execution_reconciliation_required"] and r["active_executions"]==0 and not r["incomplete"]
def start(label):
    global current,safe
    require(current is None,"Prior session still owned")
    current=Session(command_prefix+["session",label],env,timeout=90)
    safe=False;current.launch()
    require(current.log["ready"]["profile"]==label,"Wrong profile")
    return current
def close():
    global current,safe
    if current:
        current.close();safe=current.shutdown_verified;current=None
focus=[];stop=threading.Event()
u=ctypes.windll.user32;u.GetForegroundWindow.restype=ctypes.c_void_p
def sample():
    while not stop.wait(.05):focus.append(u.GetForegroundWindow())
threading.Thread(target=sample,daemon=True).start()
competitor=None;competition=queue.Queue()
try:
    if args.installed:
        import importlib.util
        spec=importlib.util.spec_from_file_location("packager",REPO/"scripts/package-release.py")
        pkg=importlib.util.module_from_spec(spec);spec.loader.exec_module(pkg)
        commit=subprocess.check_output(["git","-C",str(REPO),"rev-parse","HEAD"],text=True).strip()
        require(not subprocess.check_output(["git","-C",str(REPO),"status","--porcelain"],text=True).strip(),"Commit acceptance harness before installed test")
        version=args.release_version or ("0.2.0-enrollment."+commit[:7])
        archive=root/"fixture.zip";data=pkg.build(commit,version);archive.write_bytes(data)
        installation=root/"installation"
        installer=[sys.executable,"-B",str(REPO/"scripts/install-release.py"),"--root",str(installation)]
        sha=hashlib.sha256(data).hexdigest()
        install_call("install","--archive",str(archive),"--sha256",sha,"--shared-state")
        install_call("activate",version,"--expect-generation","0")
        installer=[sys.executable,"-B",str(installation/"releases"/version/"scripts/install-release.py"),"--root",str(installation)]
        runtime=installation/"runtime"
        env["EXTENSIONOPS_HOME"]=str(runtime)
        command_prefix=installer+["run","isolated"]
        installed_ready=True
        status=install_call("status")
        check("exact_committed_installation_active",status["active"]=={"version":version,"generation":1}
              and status["runtime_state"]==str(runtime) and status["state_mode"]=="shared")
        ev["commit"]=commit;ev["archiveSha256"]=sha;ev["version"]=version
    manifest={"manifest_version":3,"name":"ExtensionOps restart-verified fixture","version":"1.0.0",
              "permissions":["storage"],"host_permissions":["http://127.0.0.1/*"],
              "background":{"service_worker":"worker.js"}}
    (source/"manifest.json").write_text(json.dumps(manifest),encoding="utf8")
    # Challenge the actual enrolled worker after the atomic operation returns.
    # Do not presume its earlier internal boots finished application setup.
    (source/"worker.js").write_text(atomic_worker_source(f"http://127.0.0.1:{server.server_port}/atomic-report"),encoding="utf8")
    exact=digest(source);tid=uuid.uuid4().hex
    journal=runtime/"edge-enrollment-journals"/profile/tid
    lease_dir=runtime/"edge-extension-profiles"/(profile+".lock")
    lease=lease_dir/"owner.json"
    s=start(profile)
    caps=s.cmd("capabilities")["result"]
    check("explicit_bounded_capability",caps["supportedGuarantees"]==["current-session"] and caps["restartVerification"]["available"] is True)
    check("fresh_inventory",s.cmd("list")["result"]==[])
    s.cmd("prepare-development")
    held=lease.read_bytes()
    def compete():
        try:
            until=time.monotonic()+70
            while time.monotonic()<until:
                if journal.exists() and any(journal.glob("*-restart-intent.json")):break
                time.sleep(.05)
            else:raise RuntimeError("Restart intent not observed")
            if args.installed:
                status=install_call("status")
                require(status["active_executions"]==1 and not status["execution_reconciliation_required"],"Installed execution lease not held")
                error=install_call("deactivate","--expect-generation","1",ok=False)
                competition.put((1,error))
            else:
                p=subprocess.run([node,str(launcher),"session",profile],env=env,input='{"action":"close"}\n',
                    capture_output=True,text=True,encoding="utf8",timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
                competition.put((p.returncode,p.stderr))
        except Exception as exc:competition.put((None,str(exc)))
    competitor=threading.Thread(target=compete,daemon=True);competitor.start()
    result=s.cmd("enroll-restart-verified",arg=str(source),expectedDigest=exact,transactionId=tid)["result"]
    eid=result["identity"]["id"];atomic_id=eid;r=result["restart"];ev["browser"]=r["afterBrowser"]
    check("verified_bounded_result",result["verifiedGuarantee"]=="one-tested-restart" and result["functionalHealth"]=="not-verified" and result["dataPersistence"]=="not-verified" and result["recoveryPerformed"] is False)
    check("exact_restart_evidence",r["beforePid"]==s.log["ready"]["pid"] and r["afterPid"]!=r["beforePid"] and r["shutdownVerified"] is True)
    check("same_lease_across_restart",lease.read_bytes()==held)
    code,error=competition.get(timeout=35)
    if args.installed:check("installed_release_selection_refused_during_restart",code==1 and "Interrupted or active execution" in error)
    else:check("competing_manager_refused_during_restart",code is not None and code!=0 and "Profile busy" in error)
    rows=[json.loads(p.read_text(encoding="utf8")) for p in sorted(journal.glob("*.json"))]
    phases=[x["event"]["phase"] for x in rows]
    expected=["preflight-verified","before-load-verified","load-intent","load-observation","after-load-verified",
              "after-load-inventory","reload-intent","reload-observation","after-reload-verified","after-reload-inventory",
              "before-restart-verified","restart-intent","restart-observation","after-restart-inventory","after-restart-verified","terminal-success"]
    check("exact_ordered_journal",phases==expected and [x["sequence"] for x in rows]==list(range(1,len(rows)+1)))
    check("journal_binding",all(x["binding"]==rows[0]["binding"] for x in rows) and rows[0]["binding"]["expectedDigest"]==exact and rows[0]["binding"]["transactionId"]==tid)
    check("strict_inventory_journal",rows[-3]["event"]["items"][0]["id"]==eid and rows[-3]["event"]["items"][0]["enabled"] is True)
    check("atomic_exact_identity",result["identity"]["enabled"] is True
          and result["identity"]["version"]==manifest["version"]
          and result["identity"]["name"]==manifest["name"]
          and Path(result["identity"]["path"])==source)
    observed=s.cmd("enrollment-status",arg=eid)["result"]
    check("post_restart_observation",observed["state"]=="enabled"
          and observed["observed"]["id"]==eid and Path(observed["observed"]["path"])==source
          and observed["observed"]["version"]==manifest["version"])
    # The earlier browser is verified absent by the operation. Only now issue
    # an unpredictable challenge for the actual worker in the restarted one.
    atomic_challenge=uuid.uuid4().hex
    atomic_first=wait_atomic_report(atomic_reports,eid,atomic_challenge)
    ev["atomicWorkerEvidence"]=[atomic_first]
    check("atomic_post_restart_worker_executed",atomic_first["id"]==eid)
    check("second_enrollment_refused",s.cmd("enroll-restart-verified",ok=False,arg=str(source),expectedDigest=exact,transactionId=uuid.uuid4().hex)["ok"] is False)
    close()
    check("lease_released_only_after_verified_shutdown",not lease_dir.exists())
    atomic_challenge=uuid.uuid4().hex
    require(atomic_challenge!=atomic_first["challenge"],"Atomic challenge collision")
    s=start(profile)
    check("further_restart_different_process",s.log["ready"]["pid"]!=r["afterPid"])
    status=s.cmd("enrollment-status",arg=eid)["result"]
    check("further_restart_without_reinstall",status["state"]=="enabled" and status["observed"]["version"]=="1.0.0" and Path(status["observed"]["path"])==source)
    atomic_later=wait_atomic_report(atomic_reports,eid,atomic_challenge,prior=atomic_first)
    ev["atomicWorkerEvidence"].append(atomic_later)
    check("atomic_further_restart_worker_and_storage",atomic_later["marker"]==atomic_first["marker"]
          and atomic_later["boot"]!=atomic_first["boot"])
    check("strict_observation_before_removal",[x["action"] for x in s.log["commands"]]==["enrollment-status"])
    check("explicit_exact_removal",s.cmd("remove",arg=eid,confirmation="--confirm-remove")["result"]["removed"] is True and s.cmd("list")["result"]==[])
    close()
    check("atomic_profile_lease_released",not lease_dir.exists())
    atomic_id=None

    # A separate exact synthetic extension and profile test actual application
    # storage. Observe each persisted report *before* dispatching the next
    # reload or shutdown. No sleeps, recovery loads, or changes to runtime code.
    storage_manifest={**manifest,"name":"ExtensionOps synchronized storage fixture"}
    (storage_source/"manifest.json").write_text(json.dumps(storage_manifest),encoding="utf8")
    (storage_source/"worker.js").write_text(worker_source(f"http://127.0.0.1:{server.server_port}/report",
        start_delay_ms=args.fixture_start_delay_ms),encoding="utf8")
    storage_digest=digest(storage_source)
    storage_profile="storage";storage_lease=runtime/"edge-extension-profiles"/(storage_profile+".lock")
    s=start(storage_profile)
    check("storage_fresh_inventory",s.cmd("list")["result"]==[])
    s.cmd("prepare-development")
    loaded=s.cmd("load",arg=str(storage_source),guarantee="current-session")["result"]
    storage_id=loaded["id"]
    check("storage_exact_distinct_identity",storage_id!=eid and loaded["enabled"] is True
          and loaded["version"]==storage_manifest["version"] and Path(loaded["path"])==storage_source)
    boot_evidence=BootEvidence(storage_id)
    first=boot_evidence.wait(reports,1,phase_challenge)
    check("storage_initial_durable_boot",len(first["boots"])==1 and bool(first["marker"]))
    ev["storagePhaseEvidence"]=[first]
    reloaded=s.cmd("reload",arg=storage_id)["result"]
    check("storage_management_reload_observed",reloaded["id"]==storage_id and reloaded["enabled"] is True
          and reloaded["reload_observed"] is True and Path(reloaded["path"])==storage_source
          and reloaded["version"]==storage_manifest["version"])
    second=boot_evidence.wait(reports,2,phase_challenge)
    check("storage_reload_preserves_marker_and_prefix",second["marker"]==first["marker"]
          and second["boots"][:1]==first["boots"] and len(second["boots"])==2)
    ev["storagePhaseEvidence"].append(second)
    for expected_boots in (3,4):
        prior_pid=s.log["ready"]["pid"]
        prior_challenge=phase_challenge
        close()
        check(f"storage_restart_{expected_boots}_lease_released",not storage_lease.exists())
        # Only after verified shutdown can a new challenge be issued. Reports
        # queued in the previous session cannot prove the next fresh boot.
        phase_challenge=uuid.uuid4().hex
        require(phase_challenge!=prior_challenge,"Fixture challenge collision")
        s=start(storage_profile)
        status=s.cmd("enrollment-status",arg=storage_id)["result"]
        check(f"storage_restart_{expected_boots}_exact_no_reinstall",s.log["ready"]["pid"]!=prior_pid
              and status["state"]=="enabled" and status["observed"]["id"]==storage_id
              and status["observed"]["version"]==storage_manifest["version"]
              and Path(status["observed"]["path"])==storage_source)
        previous=ev["storagePhaseEvidence"][-1]
        phase=boot_evidence.wait(reports,expected_boots,phase_challenge,prior_challenge=prior_challenge)
        check(f"storage_restart_{expected_boots}_preserves_marker_and_prefix",phase["marker"]==first["marker"]
              and phase["boots"][:-1]==previous["boots"] and len(phase["boots"])==expected_boots)
        ev["storagePhaseEvidence"].append(phase)
        check(f"storage_restart_{expected_boots}_strict_observation",[x["action"] for x in s.log["commands"]]==["enrollment-status"])
    check("storage_exact_removal",s.cmd("remove",arg=storage_id,confirmation="--confirm-remove")["result"]["removed"] is True
          and s.cmd("list")["result"]==[])
    close()
    check("storage_lease_released",not storage_lease.exists())
    check("storage_source_unchanged",digest(storage_source)==storage_digest)

    s=start("negative");s.cmd("prepare-development")
    bad=uuid.uuid4().hex
    rejection=s.cmd("enroll-restart-verified",ok=False,arg=str(source),expectedDigest="0"*64,transactionId=bad)
    check("wrong_digest_refused_before_load",rejection["code"]=="SOURCE_DRIFT" and s.cmd("list")["result"]==[])
    neg=[json.loads(p.read_text(encoding="utf8"))["event"] for p in sorted(Path(rejection["journal"]).glob("*.json"))]
    check("negative_journal_never_dispatches",not any(x["phase"]=="load-intent" for x in neg) and neg[-1]["phase"]=="terminal-unsuccessful" and neg[-1]["outcome"]=="negative")
    close()
    if args.installed:
        check("installed_execution_and_profile_leases_clean",safe_installed_cleanup())
        r=install_call("deactivate","--expect-generation","1")
        check("installed_deactivation_after_verified_shutdown",r=={"version":None,"generation":2})
    check("source_unchanged",digest(source)==exact)
    ev["passed"]=True
except Exception as exc:
    ev["error"]=str(exc)
    diagnostic_id=atomic_id if atomic_id is not None else (boot_evidence.eid if boot_evidence is not None else None)
    if diagnostic_id is not None and current is not None:
        # Exact fixture only: inspect runtime/manifest errors through the
        # manager's existing read-only diagnostic, preserving the primary error.
        try:
            diagnostic=current.cmd("diagnose",arg=diagnostic_id)["result"]
            ev["fixtureDiagnostic"]={k:diagnostic.get(k) for k in
                ("id","state","runtimeErrors","manifestErrors","disableReasons")}
        except Exception as diagnostic_error:
            ev["fixtureDiagnosticUnavailable"]=type(diagnostic_error).__name__
finally:
    if boot_evidence is not None:ev["workerEvidence"]=boot_evidence.summary()
    if competitor and competitor.is_alive():
        competitor.join(timeout=5)
        if competitor.is_alive():safe=False
    cleanup_fixture(root,lambda:safe and not (competitor and competitor.is_alive()) and safe_installed_cleanup(),ev,[close,server.shutdown,server.server_close])
    stop.set();ev["foregroundSamples"]=len(focus);ev["foregroundTransitions"]=sum(a!=b for a,b in zip(focus,focus[1:]))
    out=REPO/"build"/("restart-verified-enrollment-installed.json" if args.installed else "restart-verified-enrollment.json");out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(ev,indent=2)+"\n",encoding="utf8")
    print(json.dumps({k:v for k,v in ev.items() if k!="checks"}),flush=True)
sys.exit(0 if ev["passed"] and ev["cleanup"] else 1)
