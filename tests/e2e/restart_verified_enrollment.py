"""Real isolated Edge acceptance of explicit restart-verified enrollment."""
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
from restart_worker_evidence import BootEvidence,worker_source
REPO=Path(__file__).resolve().parents[2]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("--installed",action="store_true",help="Qualify exact committed shared-state installation")
parser.add_argument("--release-version",help="Exact source archive version for installed qualification")
args=parser.parse_args()
if args.release_version and not args.installed:parser.error("--release-version requires --installed")
root=Path(tempfile.mkdtemp(prefix="eo-restart-verified-")).resolve()
source=root/"source";source.mkdir()
runtime=root/"runtime"
env=dict(os.environ,EXTENSIONOPS_HOME=str(runtime))
node=shutil.which("node.exe") or shutil.which("node")
launcher=REPO/"src/browsers/edge-isolated.cjs"
profile="fixture";current=None;safe=True;installer=None;installed_ready=False
command_prefix=[node,str(launcher)]
ev={"checks":[],"passed":False,"recoveryPerformed":False,"installed":args.installed}
reports=queue.Queue(maxsize=32)
boot_evidence=None
phase_challenge=uuid.uuid4().hex
def check(name,value):
    ev["checks"].append({"name":name,"passed":bool(value)})
    print(json.dumps(ev["checks"][-1]),flush=True)
    require(value,name)
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        if self.path!="/challenge":self.send_error(404);return
        data=phase_challenge.encode("ascii")
        self.send_response(200);self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store");self.end_headers();self.wfile.write(data)
    def do_POST(self):
        size=int(self.headers.get("Content-Length","0"))
        if self.path!="/report" or not 0<size<4096:self.send_error(400);return
        try:reports.put_nowait(json.loads(self.rfile.read(size)))
        except (ValueError,queue.Full):
            self.send_error(400);return
        self.send_response(204);self.end_headers()
server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
threading.Thread(target=server.serve_forever,daemon=True).start()
def digest():
    h=hashlib.sha256()
    for f in sorted(source.rglob("*"),key=lambda f:f.relative_to(source).as_posix()):
        if f.is_file():h.update(f.relative_to(source).as_posix().encode()+b"\0"+hashlib.sha256(f.read_bytes()).digest())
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
              "permissions":["storage"],"host_permissions":["http://127.0.0.1/*"],"background":{"service_worker":"worker.js"}}
    (source/"manifest.json").write_text(json.dumps(manifest),encoding="utf8")
    (source/"worker.js").write_text(worker_source(f"http://127.0.0.1:{server.server_port}/report"),encoding="utf8")
    exact=digest();tid=uuid.uuid4().hex
    journal=runtime/"edge-enrollment-journals"/profile/tid
    lease=runtime/"edge-extension-profiles"/(profile+".lock")/"owner.json"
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
    eid=result["identity"]["id"];r=result["restart"];ev["browser"]=r["afterBrowser"]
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
    boot_evidence=BootEvidence(eid)
    initial_challenge=phase_challenge
    initial=boot_evidence.wait(reports,3,initial_challenge)
    ev["initialWorkerEvidence"]=initial
    check("real_worker_data_survived_reload_and_restart",len(initial["boots"])==3 and bool(initial["marker"]))
    check("post_restart_observation",s.cmd("enrollment-status",arg=eid)["result"]["state"]=="enabled")
    check("second_enrollment_refused",s.cmd("enroll-restart-verified",ok=False,arg=str(source),expectedDigest=exact,transactionId=uuid.uuid4().hex)["ok"] is False)
    close()
    check("lease_released_only_after_verified_shutdown",not lease.exists())
    # Rotate only after close() verifies graceful exit and profile absence.
    phase_challenge=uuid.uuid4().hex
    require(phase_challenge!=initial_challenge,"Fixture challenge collision")
    s=start(profile)
    check("further_restart_different_process",s.log["ready"]["pid"]!=r["afterPid"])
    status=s.cmd("enrollment-status",arg=eid)["result"]
    check("further_restart_without_reinstall",status["state"]=="enabled" and status["observed"]["version"]=="1.0.0" and Path(status["observed"]["path"])==source)
    later=boot_evidence.wait(reports,4,phase_challenge,prior_challenge=initial_challenge)
    check("further_restart_worker_data",later["marker"]==initial["marker"] and later["boots"][:3]==initial["boots"] and len(later["boots"])==4)
    check("strict_observation_before_removal",[x["action"] for x in s.log["commands"]]==["enrollment-status"])
    check("explicit_exact_removal",s.cmd("remove",arg=eid,confirmation="--confirm-remove")["result"]["removed"] is True and s.cmd("list")["result"]==[])
    close()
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
    check("source_unchanged",digest()==exact)
    ev["passed"]=True
except Exception as exc:
    ev["error"]=str(exc)
    if boot_evidence is not None and current is not None:
        # Exact fixture only: inspect runtime/manifest errors through the
        # manager's existing read-only diagnostic, preserving the primary error.
        try:
            diagnostic=current.cmd("diagnose",arg=boot_evidence.eid)["result"]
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
