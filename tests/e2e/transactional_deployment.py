"""Real disposable Edge transaction acceptance. Never uses a personal profile."""
import argparse
import ctypes
import hashlib
import importlib.util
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

from enrollment_session import BROWSER_SHUTDOWN_TIMEOUT
REPO = Path(__file__).resolve().parents[2]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("--installed",action="store_true",help="Run the real transaction suite through a disposable exact-commit installation")
parser.add_argument("--shared-state",action="store_true",help="Qualify shared state across installed release switches")
parser.add_argument("--nested-worker",action="store_true",help="Exercise relative imports from a nested classic worker")
parser.add_argument("--other-archive",type=Path,help="With --shared-state: switch to this released source archive (for example the previous public release) instead of a second build of this commit")
parser.add_argument("--other-sha256",help="Independently obtained SHA-256 of --other-archive")
args=parser.parse_args()
if args.shared_state and not args.installed:parser.error("--shared-state requires --installed")
if (args.other_archive is None)!=(args.other_sha256 is None) or (args.other_archive and not args.shared_state):
    parser.error("--other-archive and --other-sha256 are used together, with --shared-state")
BASE=Path(tempfile.mkdtemp(prefix="eo-t-"))
STATE=BASE
PREFIX=[sys.executable,str(REPO/"extensionops.py")]
installer_prefix=None
if args.installed:
    spec=importlib.util.spec_from_file_location("pkg",REPO/"scripts/package-release.py")
    pkg=importlib.util.module_from_spec(spec);spec.loader.exec_module(pkg)
    commit=subprocess.check_output(["git","-C",str(REPO),"rev-parse","HEAD"],text=True).strip()
    version="0.2.0-i.1"
    archive=BASE/"fixture.zip";archive.write_bytes(pkg.build(commit,version))
    root=BASE/"installation"
    setup=[sys.executable,str(REPO/"scripts/install-release.py"),"--root",str(root)]
    def setup_call(*args):
        return subprocess.run(setup+list(args),capture_output=True,text=True,encoding="utf8",timeout=90,check=True,creationflags=subprocess.CREATE_NO_WINDOW)
    setup_call("install","--archive",str(archive),"--sha256",hashlib.sha256(archive.read_bytes()).hexdigest(),*(["--shared-state"] if args.shared_state else []))
    if args.shared_state and args.other_archive:
        # The installer verifies the digest, manifest and every entry; the
        # version is read only to select the release after installation.
        other=args.other_archive.resolve(strict=True)
        result=json.loads(setup_call("install","--archive",str(other),"--sha256",args.other_sha256.lower()).stdout)["result"]
        next_version=result["version"]
        if next_version==version:raise RuntimeError("Other archive has the tested version")
    elif args.shared_state:
        next_version="0.2.0-i.2"
        other=BASE/"next.zip";other.write_bytes(pkg.build(commit,next_version))
        setup_call("install","--archive",str(other),"--sha256",hashlib.sha256(other.read_bytes()).hexdigest())
    setup_call("activate",version,"--expect-generation","0")
    payload=root/"releases"/version
    installer_prefix=[sys.executable,"-B",str(payload/"scripts/install-release.py"),"--root",str(root)]
    PREFIX=installer_prefix+["run"]
    STATE=root/"runtime" if args.shared_state else root/"state"/version;STATE.mkdir(parents=True)
    os.environ["EXTENSIONOPS_HOST_BINARY"]=str(payload/"build/Host.exe")
os.environ["EXTENSIONOPS_HOME"] = str(STATE)
sys.path.insert(0, str(REPO / "src" / "extensionops"))
import bridge as b
import stage as st
import transaction as tx

PROFILE = "transaction-" + uuid.uuid4().hex[:10]
NODE = shutil.which("node.exe") or shutil.which("node")
ev = {"checks": [], "passed": False,"installed":args.installed,"shared_state":args.shared_state}
if args.shared_state:ev["other_version"]=next_version
if args.other_archive:ev["other_sha256"]=args.other_sha256.lower()
ev["compat_layer_present"]=any(k.upper()=="__COMPAT_LAYER" for k in os.environ)
source = STATE / "source"
source.mkdir()
worker_path="src/engine/worker.js" if args.nested_worker else "worker.js"
if args.nested_worker:
    (source/"src/engine").mkdir(parents=True)
    (source/"src/shared").mkdir()
    (source/"src/shared/fixture.js").write_text("const fixtureParent=42;",encoding="utf8")
    (source/"src/engine/helper.js").write_text("const fixtureSibling=17;",encoding="utf8")
(source / "manifest.json").write_text(json.dumps({
    "manifest_version": 3, "name": "Transactional acceptance",
    "version": "1.0.0", "background": {"service_worker": worker_path}
}), encoding="utf8")
proc = None
q = None
eid = None
provisioned = False
stop = threading.Event()
focus = []
u = ctypes.windll.user32
u.GetForegroundWindow.restype = ctypes.c_void_p

def sampler():
    while not stop.wait(.05):
        focus.append(u.GetForegroundWindow())

threading.Thread(target=sampler, daemon=True).start()

def check(name, value):
    ev["checks"].append({"name": name, "passed": bool(value)})
    print(json.dumps(ev["checks"][-1]), flush=True)
    if not value:
        raise RuntimeError(name)

def wait(fn, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = fn()
        if result:
            return result
        time.sleep(.25)
    raise RuntimeError("Runtime postcondition unavailable")

def connected(build):
    s = b.status(eid)
    return s if s.get("connected") and s.get("build") == build else None

def receive(timeout=45):
    r = q.get(timeout=timeout)
    if r is None:
        raise RuntimeError("Isolated manager exited")
    return r

def start():
    global proc, q
    q = queue.Queue()
    proc = subprocess.Popen(PREFIX+["isolated","session",PROFILE] if args.installed else [NODE,str(REPO/"src/browsers/edge-isolated.cjs"),"session",PROFILE],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf8",
        creationflags=subprocess.CREATE_NO_WINDOW)
    local_proc, local_queue = proc, q
    def read():
        for line in local_proc.stdout:
            try:
                local_queue.put(json.loads(line))
            except ValueError:
                pass
        local_queue.put(None)
    threading.Thread(target=read, daemon=True).start()
    if not receive().get("ready"):
        raise RuntimeError("Isolated session did not start")

def command(action, arg=None, confirmation=None):
    proc.stdin.write(json.dumps(dict(action=action, arg=arg, confirmation=confirmation))+"\n")
    proc.stdin.flush()
    r = receive(BROWSER_SHUTDOWN_TIMEOUT if action=="close" else 45)
    if not r.get("ok"):
        raise RuntimeError(str(r))
    return r.get("result")

def close():
    global proc
    if proc is None:
        return
    if proc.poll() is None:
        command("close")
        proc.stdin.close()
        if proc.wait(timeout=30) != 0:
            raise RuntimeError("Isolated manager exit failed")
    proc = None

def write_worker(code):
    if args.nested_worker:
        code='importScripts("../shared/fixture.js","./helper.js"); if(fixtureParent!==42||fixtureSibling!==17)throw Error("Relative import failed");\n'+code
    (source/worker_path).write_text(code, encoding="utf8")

def deploy(action, timeout=5, build=None):
    args = PREFIX+["deploy", action, "fixture", "--timeout", str(timeout)]
    if build is not None:args.extend(("--build",build))
    p = subprocess.run(args, capture_output=True, text=True, encoding="utf8", timeout=45,
        creationflags=subprocess.CREATE_NO_WINDOW)
    return p.returncode, json.loads(p.stdout)

def mcp(action,timeout=10,stale=False):
    name="dev_deployment_"+action
    j=tx.journal(dest)
    args={"deployment":"fixture"}
    if action!="status":
        args.update(transaction_id="0"*32 if stale else j["id"],candidate_sha256=j["new"]["artifact_sha256"],timeout=timeout)
    req={"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":name,"arguments":args}}
    p=subprocess.run(PREFIX+["mcp","--allow-managed","fixture:"+eid],
        input=json.dumps(req)+"\n",capture_output=True,text=True,encoding="utf8",timeout=90,creationflags=subprocess.CREATE_NO_WINDOW)
    if p.returncode!=0:raise RuntimeError(p.stderr)
    r=json.loads(p.stdout)["result"]
    text=r["content"][0]["text"]
    try:value=json.loads(text)
    except ValueError:value={"error":text}
    return (1 if r["isError"] else 0),{"ok":not r["isError"],"result":value}

def installed_call(*command):
    result=subprocess.run(PREFIX+list(command),capture_output=True,text=True,encoding="utf8",timeout=90,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:raise RuntimeError(result.stdout+result.stderr)
    return json.loads(result.stdout)["result"]

def stage_artifact():
    return installed_call("stage","fixture","--source",str(source)) if args.installed else st.stage("fixture",source)

try:
    check("node_available", NODE is not None)
    write_worker("// first working service worker")
    first = stage_artifact()
    dest = tx.deployment_path("fixture")
    eid = first["id"]
    if args.installed:installed_call("bridge","provision","--id",eid,"--confirm")
    else:b.provision(eid)
    provisioned = True
    start()
    ev["initial_dev_switch"]=command("development-mode")
    print(json.dumps({"initial_dev_switch":ev["initial_dev_switch"]}),flush=True)
    check("fresh_developer_mode_off", ev["initial_dev_switch"]["enabled"] is False)
    try:
        command("load", first["path"])
    except RuntimeError as exc:
        check("unprepared_load_refused", "Developer mode is off" in str(exc))
    else:
        raise RuntimeError("Unprepared load unexpectedly succeeded")
    check("unprepared_inventory_unchanged", command("list") == [])
    check("developer_mode_enabled", command("prepare-development")["enabled"] is True)
    check("developer_mode_preparation_idempotent", command("prepare-development")["enabled"] is True)
    check("initial_loaded", command("load", first["path"])["id"] == eid)
    check("initial_runtime", wait(lambda: connected(first["build"])))
    disk_before={p.name:p.read_bytes() for p in dest.iterdir() if p.is_file() and p.name!="deployment.lock"}
    before_reload=wait(lambda:connected(first["build"]))
    registration_before=b.registration(eid)
    code,r=deploy("reload",10,"f"*64)
    check("same_build_wrong_expectation_refused",code==1 and "Expected build mismatch" in r.get("error",""))
    code,r=deploy("reload",10,first["build"])
    check("same_build_reload_verified",code==0 and r["ok"] and r["result"]["runtime_verified"] is True
          and r["result"]["build"]==first["build"] and r["result"]["previous_build"]==first["build"])
    after_reload=wait(lambda:connected(first["build"]))
    receipt=b.read(b.directory(eid)/"last-request.json")
    check("same_build_distinct_worker_and_exact_nonce",after_reload["boot"]!=before_reload["boot"]
          and after_reload["ack"]==r["result"]["nonce"] and receipt["state"]=="acknowledged"
          and receipt["request"]["boot"]==before_reload["boot"] and receipt["observed"]["boot"]==after_reload["boot"])
    ev["same_build_reload"]={"before_boot":before_reload["boot"],"after_boot":after_reload["boot"],"build":first["build"],"nonce":r["result"]["nonce"]}
    check("same_build_reload_preserves_deployment",disk_before=={p.name:p.read_bytes() for p in dest.iterdir() if p.is_file() and p.name!="deployment.lock"}
          and tx.digest_tree(dest/"extension")==first["artifact_sha256"] and b.registration(eid)==registration_before
          and tx.journal(dest) is None and not (dest/"history").exists())
    command("disable",eid)
    wait(lambda:not b.status(eid).get("connected"),15)
    code,r=deploy("reload",5,first["build"])
    check("same_build_disconnected_refused_without_dispatch",code==1 and "not connected" in r.get("error","")
          and not (b.directory(eid)/"request.json").exists() and b.read(b.directory(eid)/"last-request.json")==receipt
          and tx.digest_tree(dest/"extension")==first["artifact_sha256"] and tx.journal(dest) is None)
    command("enable",eid)
    wait(lambda:connected(first["build"]))
    if args.installed:
        status=json.loads(subprocess.check_output(installer_prefix+["status"],text=True,encoding="utf8",timeout=20))["result"]
        check("installed_browser_execution_lease",status["active_executions"]==1 and not status["execution_reconciliation_required"])
        refusal=subprocess.run(installer_prefix+["deactivate","--expect-generation","1"],capture_output=True,text=True,encoding="utf8",timeout=20)
        check("installed_version_switch_refused_during_browser_session",refusal.returncode!=0 and "reconcile" in refusal.stdout)

    write_worker("// second working service worker")
    second = stage_artifact()
    code,r=deploy("reload",10,first["build"])
    check("same_build_pending_transaction_refused",code==1 and "Pending deployment" in r.get("error",""))
    check("previous_retained_and_identity_stable", second["id"] == eid and second["previous_retained"])
    # Staging prepares an inert candidate: the live directory and running
    # worker stay on the committed build until activation.
    tx.verify(dest, dest/"extension", first)
    check("stage_leaves_live_artifact_and_worker", not (dest/"previous").exists() and bool(wait(lambda: connected(first["build"]), 5)))
    try:
        b.reload(eid,second["build"],5)
    except RuntimeError as exc:
        check("raw_reload_cannot_bypass_transaction","Managed deployment" in str(exc))
    else:
        raise RuntimeError("Raw reload bypassed managed deployment")
    code,status=mcp("status")
    check("mcp_exact_managed_status",code==0 and status["result"]["transaction"]["new"]["artifact_sha256"]==second["artifact_sha256"])
    before=(dest/"transaction.json").read_bytes()
    code,denied=mcp("activate",10,stale=True)
    check("mcp_stale_transaction_refused",code==1 and "Stale transaction" in denied["result"]["error"] and (dest/"transaction.json").read_bytes()==before)
    code, r = mcp("activate", 10)
    check("verified_commit", code == 0 and r["ok"] and r["result"]["state"] == "committed" and r["result"]["runtime_verified"])
    check("second_runtime", wait(lambda: connected(second["build"])))
    check("prior_artifact_archived", len(list((dest/"history").iterdir())) == 1 and tx.journal(dest) is None)
    if args.shared_state:
        ident_before=(dest/"identity.json").read_bytes()
        manifest_path=b.registration(eid)
        host_hash=hashlib.sha256((b.directory(eid)/"Host.exe").read_bytes()).hexdigest()
        close()
        wait(lambda:not b.status(eid).get("connected"),15)
        for selected,generation in ((next_version,1),(version,2)):
            switch=json.loads(subprocess.check_output(installer_prefix+["activate",selected,"--expect-generation",str(generation)],text=True,encoding="utf8",timeout=30))["result"]
            check("shared_release_selected_"+str(generation),switch["version"]==selected)
            report=json.loads(subprocess.check_output(installer_prefix+["status"],text=True,encoding="utf8",timeout=30))["result"]
            check("shared_state_path_stable_"+str(generation),report["state_mode"]=="shared" and Path(report["runtime_state"])==STATE)
            check("identity_artifact_registration_unchanged_"+str(generation),(dest/"identity.json").read_bytes()==ident_before and b.registration(eid)==manifest_path and hashlib.sha256((b.directory(eid)/"Host.exe").read_bytes()).hexdigest()==host_hash)
            tx.verify(dest,dest/"extension",second)
            start()
            def exact_inventory():
                matches=[c for c in command("list") if c["id"]==eid]
                return matches if len(matches)==1 else None
            try:exact=wait(exact_inventory,15)
            except RuntimeError:
                ev["upgrade_inventory"]=command("list")
                ev["upgrade_worker"]=b.status(eid)
                raise
            ev["upgrade_inventory_"+str(generation)]=exact
            check("installed_extension_preserved_"+str(generation),Path(exact[0]["path"]).resolve()==Path(second["path"]).resolve())
            check("native_worker_reconnected_"+str(generation),wait(lambda:connected(second["build"])))
            diagnosis=subprocess.run(installer_prefix+["doctor","--all"],capture_output=True,text=True,encoding="utf8",timeout=90,creationflags=subprocess.CREATE_NO_WINDOW)
            doctor=json.loads(diagnosis.stdout)
            ev["doctor_"+str(generation)]=doctor
            observed=[d for d in doctor.get("result",{}).get("runtime",{}).get("deployments",[]) if d.get("label")=="fixture"]
            check("doctor_artifact_verified_"+str(generation),diagnosis.returncode==0 and doctor.get("ok") is True
                  and doctor["result"]["active"]["version"]==selected and len(observed)==1 and observed[0]["artifact"]=="verified")
            if generation==1:
                close();wait(lambda:not b.status(eid).get("connected"),15)

    # Failure is genuine: the original worker throws during import, before the
    # native reload module can run. No stubbed runtime response is involved.
    write_worker("throw new Error('deliberate disposable worker failure');")
    bad = stage_artifact()
    check("failed_candidate_staged", bad["build"] != second["build"])
    code, r = mcp("activate", 5)
    outcome = r.get("result", {})
    ev["failed_activation_state"] = outcome.get("state")
    check("broken_runtime_rejected", code == 1 and not r["ok"] and "activation_error" in outcome)
    check("old_artifact_restored", outcome.get("disk_restored") is True)
    tx.verify(dest, dest/"extension", second)
    check("restored_artifact_digest", True)
    check("rejected_artifact_archived", any(p.name.endswith("-rejected") for p in (dest/"history").iterdir()))
    # Close and reopen only the disposable browser. CDP-loaded extensions may
    # not persist in this mode; record whether explicit reinstall was needed.
    close()
    check("worker_disconnected_after_close", wait(lambda: not b.status(eid).get("connected"), 15))
    start()
    ev["restart_dev_switch"]=command("development-mode")
    print(json.dumps({"restart_dev_switch":ev["restart_dev_switch"]}),flush=True)
    check("developer_mode_persists", ev["restart_dev_switch"]["enabled"] is True)
    inventory = command("list")
    ev["isolated_installation_persisted"] = any(c["id"] == eid for c in inventory)
    if not ev["isolated_installation_persisted"]:
        check("explicit_reinstall_same_id", command("load", second["path"])["id"] == eid)
    try:
        wait(lambda: connected(second["build"]), 5)
        ev["automatic_worker_reconnect"] = True
    except RuntimeError:
        ev["automatic_worker_reconnect"] = False
        exact = [c for c in command("list") if c["id"] == eid]
        check("isolated_recovery_target_verified", len(exact) == 1 and exact[0]["name"] == second["name"] and Path(exact[0]["path"]).resolve() == Path(second["path"]).resolve())
        ev["enabled_after_restart"] = exact[0].get("enabled")
        # Explicit repair of an owned disposable fixture only. Never apply
        # removal, enablement, or GUI fallback to a personal browser.
        if exact[0].get("enabled") is True:
            check("explicit_isolated_reload", command("reload", eid)["id"] == eid)
        else:
            check("remove_disabled_isolated_fixture", command("remove", eid, "--confirm-remove")["removed"])
            check("reinstall_restored_isolated_fixture", command("load", second["path"])["id"] == eid)
    check("restored_worker_reconnected", wait(lambda: connected(second["build"])))
    code, r = mcp("recover", 10) if tx.journal(dest) is not None else deploy("recover", 10)
    ev["recovery_result"] = r
    print(json.dumps({"recovery_result":r}),flush=True)
    check("recovery_completed", code == 0 and r["ok"] and r["result"]["state"] in ("idle","rolled_back") and tx.journal(dest) is None)
    check("restored_runtime_after_recovery", wait(lambda: connected(second["build"])))
    write_worker("// third working service worker")
    third = stage_artifact()
    code, r = deploy("activate", 10)
    ev["subsequent_update_result"] = r
    print(json.dumps({"subsequent_update_result":r}),flush=True)
    if code != 0:
        ev["failed_runtime_status"]=b.status(eid)
        ev["failed_inventory"]=command("list")
        try:ev["browser_diagnostic"]=command("diagnose",eid)
        except Exception as exc:ev["diagnostic_error"]=str(exc)
        print(json.dumps({k:ev.get(k) for k in ("failed_runtime_status","failed_inventory","browser_diagnostic","diagnostic_error")}),flush=True)
    check("subsequent_update_verified", code == 0 and r["ok"] and r["result"]["artifact"]["build"] == third["build"])
    # A new reviewed build directory for the same identity requires explicit
    # rebinding; reverting after commit restages the older directory.
    rebuilt=STATE/"dist"/"fourth"/"extension"
    shutil.copytree(source,rebuilt)
    (rebuilt/worker_path).write_text((source/worker_path).read_text(encoding="utf8")+"\n// fourth build from a new directory\n",encoding="utf8")
    def stage_from(directory,rebind):
        if args.installed:return installed_call("stage","fixture","--source",str(directory),*(["--rebind-source"] if rebind else []))
        return st.stage("fixture",directory,rebind_source=rebind)
    try:
        stage_from(rebuilt,False);check("unbound_directory_refused",False)
    except RuntimeError as exc:check("unbound_directory_refused","--rebind-source" in str(exc) and tx.journal(dest) is None)
    fourth=stage_from(rebuilt,True)
    check("rebound_identity_stable",fourth["id"]==eid and fourth["source_rebound"]["source"]==str(rebuilt))
    code, r = deploy("activate", 10)
    check("rebound_build_verified", code == 0 and r["ok"] and r["result"]["artifact"]["build"] == fourth["build"] and bool(wait(lambda: connected(fourth["build"]))))
    reverted=stage_from(source,True)
    code, r = deploy("activate", 10)
    check("revert_after_commit_verified", reverted["build"]==third["build"] and code == 0 and r["ok"] and r["result"]["artifact"]["build"] == third["build"] and bool(wait(lambda: connected(third["build"]))))
    # No connected worker (disabled extension or closed browser): activation
    # changes nothing, and the same staged candidate activates once it returns.
    write_worker("// fifth working service worker")
    fifth = stage_artifact()
    before = (dest/"transaction.json").read_bytes()
    command("disable", eid)
    check("worker_disconnected_after_disable", wait(lambda: not b.status(eid).get("connected"), 15))
    code, r = deploy("activate", 10)
    outcome = r.get("result", {})
    check("disconnected_activation_changed_nothing", code == 1 and outcome.get("state") == "staged" and outcome.get("changed") is False
          and (dest/"transaction.json").read_bytes() == before and not (dest/"previous").exists())
    live = b.read(dest/"staged.json")
    tx.verify(dest, dest/"extension", live)
    check("live_artifact_still_committed_build", live["build"] == third["build"])
    command("enable", eid)
    check("worker_returned_on_committed_build", bool(wait(lambda: connected(third["build"]))))
    code, r = deploy("activate", 10)
    check("retried_activation_verified", code == 0 and r["ok"] and r["result"]["artifact"]["build"] == fifth["build"] and bool(wait(lambda: connected(fifth["build"]))))
    check("version_unchanged", command("inspect", eid)["version"] == "1.0.0")
    check("fixture_removed", command("remove", eid, "--confirm-remove")["removed"])
    check("inventory_empty", command("list") == [])
    close()
    ev["passed"] = True
except Exception as e:
    ev["error"] = str(e)
finally:
    try:
        close()
    except Exception as e:
        ev["browser_cleanup_error"] = str(e)
    if provisioned:
        try:
            wait(lambda: not b.status(eid).get("connected"), 15)
            if args.installed:installed_call("bridge","retire","--id",eid,"--confirm")
            else:b.retire(eid)
            ev["registration_removed"] = b.registration(eid) is None
        except Exception as e:
            ev["registration_cleanup_error"] = str(e)
    lock = STATE/"edge-extension-profiles"/(PROFILE+".lock")
    ev["profile_lock_absent"] = not lock.exists()
    if ev.get("registration_removed") and proc is None and ev["profile_lock_absent"]:
        if not args.installed or not (BASE/"installation"/"running.json").exists():
            try:shutil.rmtree(BASE)
            except OSError as exc:ev["state_cleanup_error"]=str(exc)
    ev["state_removed"] = not BASE.exists()
    if not ev["state_removed"]:
        ev["retained_state"] = str(STATE)
    stop.set()
    ev["focus_samples"] = len(focus)
    ev["foreground_transitions"] = sum(a!=b for a,b in zip(focus,focus[1:]))
    (REPO/"build").mkdir(exist_ok=True)
    (REPO/"build"/("shared-state-acceptance.json" if args.shared_state else "installed-transaction-acceptance.json" if args.installed else "nested-worker-acceptance.json" if args.nested_worker else "transaction-acceptance.json")).write_text(json.dumps(ev,indent=2),encoding="utf8")
    print(json.dumps(ev),flush=True)
sys.exit(0 if ev["passed"] and ev.get("registration_removed") and ev["state_removed"] else 1)
