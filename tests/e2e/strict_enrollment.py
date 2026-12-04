"""Strict restart observation and separately labelled recovery, on fresh Edge fixtures.

Never touches an existing profile or browser. No load or recovery command is
issued during the strict second session. A missing extension is a negative
durability observation, not a failed current-session contract.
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

REPO=Path(__file__).resolve().parents[2]
p=argparse.ArgumentParser(description=__doc__)
p.add_argument("--pilot",type=Path,help="Reviewed private pilot source directory")
p.add_argument("--integrity",type=Path,help="Reviewed pilot fileSha256 manifest")
p.add_argument("--require-durable",action="store_true",help="Fail if strict native restart observation fails")
p.add_argument("--fixture-startup",action="store_true",help="Register a real onStartup listener in the synthetic worker")
p.add_argument("--fixture-keyed",action="store_true",help="Generate a fresh explicit public extension key")
p.add_argument("--fixture-reload",action="store_true",help="Perform normal management reload before strict restart")
a=p.parse_args()
if a.pilot and (a.fixture_keyed or a.fixture_startup):p.error("Fixture variations cannot modify the reviewed pilot")
if bool(a.pilot)!=bool(a.integrity):p.error("Provide pilot and integrity together")
root=Path(tempfile.mkdtemp(prefix="eo-enrollment-")).resolve()
source=root/"source";source.mkdir()
profile="strict-"+uuid.uuid4().hex[:8]
env=dict(os.environ,EXTENSIONOPS_HOME=str(root/"runtime"))
node=shutil.which("node.exe") or shutil.which("node")
reports=queue.Queue();checks=[];focus=[];stop=threading.Event()
user32=ctypes.windll.user32;user32.GetForegroundWindow.restype=ctypes.c_void_p
def sample():
    while not stop.wait(.05):focus.append(user32.GetForegroundWindow())
threading.Thread(target=sample,daemon=True).start()
ev={"synthetic":not bool(a.pilot),"mechanism":"cdp-load-unpacked","profile":profile,
    "checks":checks,"sessions":[],"durableEnrollment":"not-verified","dataPersistence":"not-verified",
    "recoveryPerformed":False,"functionalHealth":"not-verified","passed":False,"fixtureKeyed":a.fixture_keyed,"fixtureReload":a.fixture_reload,"fixtureStartup":a.fixture_startup}
def check(name,value):
    checks.append({"name":name,"passed":bool(value)})
    print(json.dumps(checks[-1]),flush=True)
    if not value:raise RuntimeError(name)
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_POST(self):
        n=int(self.headers.get("Content-Length","0"))
        if self.path!="/report" or not 0<n<4096:self.send_error(400);return
        reports.put(json.loads(self.rfile.read(n)))
        self.send_response(204);self.end_headers()
server=None;current=None;safe_cleanup=True
def start():
    global current,safe_cleanup
    require(current is None,"Previous manager not closed")
    current=Session([node,str(REPO/"src/browsers/edge-isolated.cjs"),"session",profile],env)
    ev["sessions"].append(current.log)
    safe_cleanup=False
    current.launch()
    require(current.log["ready"].get("profile")==profile,"Unexpected browser profile")
    return current
def close():
    global current,safe_cleanup
    if current is not None:
        current.close()
        safe_cleanup=current.shutdown_verified
        current=None
def report():
    try:return reports.get(timeout=20)
    except queue.Empty:raise RuntimeError("No fresh extension worker report")
try:
    if a.pilot:
        sys.path.insert(0,str(REPO/"src/extensionops"))
        import windows_paths as wp
        src=wp.lexical(a.pilot)
        expected=json.loads(a.integrity.read_text(encoding="utf8"))["fileSha256"]
        for file in src.rglob("*"):
            require(wp.existing(file),"Pilot source changed")
        actual={f.relative_to(src).as_posix():hashlib.sha256(f.read_bytes()).hexdigest() for f in src.rglob("*") if f.is_file()}
        check("exact_pilot_source_hashes",actual==expected)
        shutil.copytree(src,source,dirs_exist_ok=True)
        manifest=json.loads((source/"manifest.json").read_text(encoding="utf8"))
        check("pilot_no_content_injection",not any(k in manifest for k in ("key","update_url","content_scripts","externally_connectable")))
        ev["pilotVersion"]=manifest["version"]
    else:
        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        url=f"http://127.0.0.1:{server.server_port}/report"
        manifest={"manifest_version":3,"name":"ExtensionOps strict enrollment fixture",
                  "version":"1.0.0","permissions":["storage"],"host_permissions":["http://127.0.0.1/*"],
                  "background":{"service_worker":"worker.js"}}
        if a.fixture_keyed:
            sys.path.insert(0,str(REPO/"src/extensionops"))
            import stage as st
            manifest["key"]=st.keygen()
        (source/"manifest.json").write_text(json.dumps(manifest),encoding="utf8")
        (source/"worker.js").write_text(
            ("chrome.runtime.onStartup.addListener(()=>{});" if a.fixture_startup else "")+
            "(async()=>{let {marker}=await chrome.storage.local.get('marker');"
            "if(!marker){marker=crypto.randomUUID();await chrome.storage.local.set({marker});}"
            "await fetch("+json.dumps(url)+",{method:'POST',body:JSON.stringify({marker,boot:crypto.randomUUID(),id:chrome.runtime.id,version:chrome.runtime.getManifest().version})});})()",
            encoding="utf8")
    s=start()
    check("fresh_inventory_empty",s.cmd("list")["result"]==[])
    caps=s.cmd("capabilities")["result"]
    check("cdp_does_not_offer_durable_guarantee",caps["supportedGuarantees"]==["current-session"] and caps["durableEnrollment"]=="unsupported")
    refusal=s.cmd("load",ok=False,arg=str(source),guarantee="durable-enrollment")
    check("durable_load_refused_without_installation","Unsupported guarantee" in refusal["error"] and s.cmd("list")["result"]==[])
    s.cmd("prepare-development")
    result=s.cmd("load",arg=str(source),guarantee="current-session")
    extension=result["result"];eid=extension["id"]
    check("exact_current_session_enrollment",extension["enabled"] and extension["version"]==manifest["version"] and Path(extension["path"])==source)
    check("no_false_durability_or_health",result["enrollment"]["durability"]=="not-verified" and result["enrollment"]["functionalHealth"]=="not-verified")
    first=report() if server else None
    if first:check("fixture_actual_worker_and_storage",first["id"]==eid and first["version"]==manifest["version"])
    if a.fixture_keyed:check("explicit_public_key_identity",st.identity(manifest["key"])==eid)
    if a.fixture_reload:
        r=s.cmd("reload",arg=eid)["result"]
        check("normal_ui_reload_observed",r["id"]==eid and r["reload_observed"] is True)
        if first:
            later=report()
            check("reloaded_worker_fresh_and_storage_intact",later["id"]==eid and later["version"]==manifest["version"] and later["boot"]!=first["boot"] and later["marker"]==first["marker"])
            first=later
    close()
    s=start()
    check("new_browser_pid",ev["sessions"][0]["ready"]["pid"]!=s.log["ready"]["pid"])
    observed=s.cmd("enrollment-status",arg=eid)["result"]
    inventory=s.cmd("list")["result"]
    exact=[x for x in inventory if x["id"]==eid]
    check("inventory_consistent_with_enrollment_status",
          exact==([] if observed["state"]=="missing" else [observed["observed"]])
          and observed["id"]==eid and observed["state"]==("missing" if not exact else "enabled" if exact[0]["enabled"] is True else "disabled"))
    ev["strictObservation"]=observed
    ev["durableEnrollment"]="verified-for-tested-restart" if observed["state"]=="enabled" and observed["observed"]["version"]==manifest["version"] and Path(observed["observed"]["path"])==source else "failed"
    if ev["durableEnrollment"]=="verified-for-tested-restart" and first:
        later=report()
        ev["dataPersistence"]="verified-after-restart" if first["marker"]==later["marker"] and first["boot"]!=later["boot"] and later["id"]==eid and later["version"]==manifest["version"] else "failed"
        check("native_restart_storage_and_fresh_worker",ev["dataPersistence"]=="verified-after-restart")
        ev["functionalHealth"]="verified-worker-after-restart"
    close()
    check("strict_restart_has_no_mutating_commands",[x["action"] for x in ev["sessions"][1]["commands"]]==["enrollment-status","list","close"])
    if first and observed["state"]=="missing" and not a.require_durable and not (a.fixture_keyed or a.fixture_reload or a.fixture_startup):
        # Separate, explicitly authorized fixture recovery; never performed
        # inside the strict restart observation.
        s=start()
        check("missing_still_observed_before_recovery",s.cmd("enrollment-status",arg=eid)["result"]["state"]=="missing")
        result=s.cmd("load",arg=str(source),guarantee="current-session")
        ev["recoveryPerformed"]=True
        check("explicit_recovery_same_id",result["result"]["id"]==eid)
        later=report()
        check("recovered_worker_functional",later["id"]==eid and later["version"]==manifest["version"] and later["boot"]!=first["boot"])
        ev["functionalHealth"]="verified-worker-after-explicit-recovery"
        ev["dataPersistence"]="verified-after-explicit-reload" if later["marker"]==first["marker"] else "failed-after-explicit-reload"
        check("recovery_preserves_fixture_data",ev["dataPersistence"]=="verified-after-explicit-reload")
        check("explicit_removal",s.cmd("remove",arg=eid,confirmation="--confirm-remove")["result"]["removed"])
        check("removed_inventory_empty",s.cmd("list")["result"]==[])
        close()
    if a.require_durable:check("required_durable_enrollment",ev["durableEnrollment"]=="verified-for-tested-restart")
    ev["passed"]=True
except Exception as exc:
    ev["error"]=str(exc)
finally:
    operations=[close]
    if server:operations.extend([server.shutdown,server.server_close])
    cleanup_fixture(root,lambda:safe_cleanup,ev,operations)
    stop.set()
    ev["foregroundSamples"]=len(focus);ev["foregroundTransitions"]=sum(a!=b for a,b in zip(focus,focus[1:]))
    variant=("-pilot" if a.pilot and a.fixture_reload else "")+("-keyed" if a.fixture_keyed else "")+("-reload" if a.fixture_reload else "")+("-startup" if a.fixture_startup else "")
    out=REPO/"build"/("strict-enrollment"+variant+".json" if variant else "strict-enrollment-required.json" if a.require_durable else "strict-enrollment-pilot.json" if a.pilot else "strict-enrollment-fixture.json")
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(ev,indent=2)+"\n",encoding="utf8")
    print(json.dumps({k:v for k,v in ev.items() if k not in ("sessions","checks")}),flush=True)
sys.exit(0 if ev["passed"] and ev["cleanup"] else 1)
