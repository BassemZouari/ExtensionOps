"""Real Edge application preparation fixture, not an application migration."""
import ctypes
import argparse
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

from enrollment_session import BROWSER_SHUTDOWN_TIMEOUT

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("--publish",action="store_true",help="Qualify deferred migration publication in a disposable browser")
parser.add_argument("--fail-health",action="store_true",help="Inject a rejected candidate health hook")
parser.add_argument("--recover",action="store_true",help="Recover a rejected migration using a compatible fallback")
parser.add_argument("--migration-cli",action="store_true",help="Exercise public local migration CLI instead of internal primitives")
parser.add_argument("--migration-mcp",type=Path,help="Exercise exact per-phase grants through the installed MCPorter JS CLI")
args=parser.parse_args()
if args.migration_mcp:
    if not args.migration_mcp.is_file():parser.error("MCPorter CLI unavailable")
    args.migration_cli=True
if args.migration_cli and not args.publish:parser.error("--migration-cli requires --publish")
if args.recover and not (args.publish and args.fail_health):parser.error("--recover requires --publish --fail-health")
if args.fail_health and not args.publish:parser.error("--fail-health requires --publish")
REPO=Path(__file__).resolve().parents[2]
root=Path(tempfile.mkdtemp(prefix="eo-app-"))
os.environ["EXTENSIONOPS_HOME"]=str(root)
sys.path.insert(0,str(REPO/"src/extensionops"))
import bridge as b
import stage as st
import transaction as tx
import application as app

events=[];events_lock=threading.Lock()
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_POST(self):
        try:
            n=int(self.headers.get("Content-Length","0"))
            if self.path!="/event" or not 0<n<=2048:raise ValueError()
            x=json.loads(self.rfile.read(n))
            with events_lock:events.append(x)
            self.send_response(204);self.end_headers()
        except Exception:self.send_error(400)

server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
threading.Thread(target=server.serve_forever,daemon=True).start()
stop=threading.Event();focus=[]
u=ctypes.windll.user32;u.GetForegroundWindow.restype=ctypes.c_void_p
def sample():
    while not stop.wait(.05):focus.append(u.GetForegroundWindow())
threading.Thread(target=sample,daemon=True).start()
checks=[];manager=None;eid=None;provisioned=False;passed=False
def check(name,ok):
    checks.append({"name":name,"passed":bool(ok)});print(json.dumps(checks[-1]),flush=True)
    if not ok:raise RuntimeError(name)
def until(fn,seconds=30):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        result=fn()
        if result:return result
        time.sleep(.1)
    raise RuntimeError("Expected evidence unavailable")
def snapshot():
    with events_lock:return list(events)
def action(name,arg=None,confirmation=None):
    manager.stdin.write(json.dumps({"action":name,"arg":arg,"confirmation":confirmation})+"\n");manager.stdin.flush()
    result=responses.get(timeout=BROWSER_SHUTDOWN_TIMEOUT if name=="close" else 45)
    if not result or not result.get("ok"):raise RuntimeError(str(result))
    return result
def cli(action_name,tid,build,timeout=8):
    p=subprocess.run([sys.executable,"-B",str(REPO/"extensionops.py"),"application",action_name,"fixture","--transaction-id",tid,"--build",build,"--timeout",str(timeout)],capture_output=True,text=True,encoding="utf8",timeout=20,creationflags=subprocess.CREATE_NO_WINDOW)
    return p.returncode,json.loads(p.stdout)
def mcp_call(name,tid,**kwargs):
    kwargs.pop("timeout",None) # grants fix the domain default timeout
    params={"deployment":"fixture","transaction_id":tid,**{k:str(v) for k,v in kwargs.items()}}
    grant={"deployment":"fixture","id":eid,"transaction_id":tid,"action":name,**{k:str(v) for k,v in kwargs.items()}}
    flags=["--allow-migration-read","fixture:"+eid+":"+tid] if name=="status" else ["--allow-migration-step",json.dumps(grant)]
    config=root/"mcporter.json"
    config.write_text(json.dumps({"mcpServers":{"migration":{"command":sys.executable,"args":["-B",str(REPO/"extensionops.py"),"mcp",*flags],"env":{"EXTENSIONOPS_HOME":str(root)}}}}),encoding="utf8")
    p=subprocess.run([shutil.which("node.exe") or shutil.which("node"),str(args.migration_mcp),"--config",str(config),"call","migration.dev_migration_"+name.replace("-","_"),"--args",json.dumps(params),"--output","json","--timeout","30000","--no-oauth"],capture_output=True,text=True,encoding="utf8",timeout=45,creationflags=subprocess.CREATE_NO_WINDOW)
    result=json.loads(p.stdout) if p.stdout.strip() else None
    if p.returncode or not isinstance(result,dict) or result.get("isError"):raise RuntimeError(str(result or p.stderr))
    return result

def migration_cli(name,tid,**kwargs):
    if args.migration_mcp:return mcp_call(name,tid,**kwargs)
    argv=[sys.executable,"-B",str(REPO/"extensionops.py"),"migration",name,"fixture","--id",eid,"--transaction-id",tid]
    for key,value in kwargs.items():argv.extend(["--"+key,str(value)])
    # Keep JSON stdout separate, but inherit stderr so bounded refusal diagnostics
    # reach the enclosing test log even when the CLI reports a failure.
    p=subprocess.run(argv,stdout=subprocess.PIPE,text=True,encoding="utf8",timeout=25,creationflags=subprocess.CREATE_NO_WINDOW)
    result=json.loads(p.stdout)
    if p.returncode or not result.get("ok"):raise RuntimeError(result)
    return result["result"]

def observe(tid,build,state):
    code,result=cli("observe",tid,build)
    if code:raise RuntimeError(result)
    r=result["result"]
    return r if r["state"]==state else None
try:
    source=root/"source";source.mkdir()
    manifest={"manifest_version":3,"name":"Application preparation fixture","version":"1.0","permissions":["storage"],"host_permissions":["http://127.0.0.1/*"],"background":{"service_worker":"worker.js"}}
    (source/"manifest.json").write_text(json.dumps(manifest),encoding="utf8")
    worker=r'''
const report = async (event, extra={}) => {
  await fetch("http://127.0.0.1:PORT/event", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({event,...extra})});
};
let accepting=false, pending=null, blocked=false;
const ready=(async()=>{
  const {maintenance}=await chrome.storage.local.get("maintenance");
  accepting=maintenance===undefined;
  await report("boot",{maintenance:maintenance||null});
})();
function tick(){
  if(!accepting){
    if(!blocked){blocked=true;void report("blocked");}
    return;
  }
  if(pending)return;
  pending=(async()=>{
    const {count=0}=await chrome.storage.local.get("count");
    await report("admitted",{count});
    await new Promise(r=>setTimeout(r,3500));
    await chrome.storage.local.set({count:count+1});
    await report("committed",{count:count+1});
  })().finally(()=>pending=null);
}
void ready.then(()=>setInterval(tick,100));
globalThis.extensionOpsLifecycle={
  version:1,
  async prepare({transactionId}){
    await ready;
    accepting=false;blocked=false;
    const {maintenance}=await chrome.storage.local.get("maintenance");
    if(maintenance!==undefined&&maintenance!==transactionId)return false;
    await chrome.storage.local.set({maintenance:transactionId});
    await report("draining"); blocked=false;
    if(pending)await pending;
    const {count=0}=await chrome.storage.local.get("count");
    await report("prepared",{count});
    return true;
  },
  async activate({transactionId}){
    await ready;
    const {maintenance}=await chrome.storage.local.get("maintenance");
    return maintenance===transactionId && !accepting && pending===null;
  },
  async resume({transactionId}){
    await ready;
    const {maintenance}=await chrome.storage.local.get("maintenance");
    if(maintenance!==undefined&&maintenance!==transactionId)return false;
    await chrome.storage.local.remove("maintenance");
    await report("resumed");
    accepting=true;blocked=false;
    return true;
  }
};
'''.replace("PORT",str(server.server_port))
    if args.migration_mcp:worker=worker.replace("setTimeout(r,3500)","setTimeout(r,6500)")
    (source/"worker.js").write_text(worker,encoding="utf8")
    (source/"extensionops-lifecycle.json").write_text(json.dumps({"schema":1,"storage_format":"fixture-v1","activation":"ordinary"}),encoding="utf8")
    meta=st.stage("fixture",source);eid=meta["id"];build=meta["build"];dest=tx.deployment_path("fixture")
    b.provision(eid);provisioned=True
    manager=subprocess.Popen([shutil.which("node.exe") or shutil.which("node"),str(REPO/"src/browsers/edge-isolated.cjs"),"session","app-"+uuid.uuid4().hex[:8]],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,encoding="utf8",creationflags=subprocess.CREATE_NO_WINDOW)
    responses=queue.Queue()
    def reader():
        for line in manager.stdout:
            try:responses.put(json.loads(line))
            except ValueError:pass
        responses.put(None)
    threading.Thread(target=reader,daemon=True).start()
    check("isolated_session_ready",responses.get(timeout=45).get("ready"))
    action("prepare-development");check("exact_identity",action("load",meta["path"])["result"]["id"]==eid)
    check("application_protocol_advertised",until(lambda:b.status(eid) if b.status(eid).get("connected") else None)["application_protocol"]==1)
    until(lambda:len([x for x in snapshot() if x["event"]=="admitted"])>len([x for x in snapshot() if x["event"]=="committed"]))
    tid=uuid.uuid4().hex
    if args.migration_cli:
        until(lambda:b.status(eid).get("migration_activate") is True and b.status(eid).get("migration_resume") is True)
        result={"result":migration_cli("prepare",tid,build=build,timeout=30)};code=0
    else:code,result=cli("prepare",tid,build,30 if args.publish else 8)
    check("prepare_dispatched",code==0 and result["result"]["state"]=="dispatched")
    code,result=cli("prepare",uuid.uuid4().hex,build)
    check("competing_preparation_refused",code!=0)
    receipt=until(lambda:observe(tid,build,"prepared"))
    check("exact_application_receipt",receipt["application_quiescence_claimed"] is True and receipt["receipt"]["transaction_id"]==tid)
    ev=snapshot();drain=next(i for i,x in enumerate(ev) if x["event"]=="draining");prep=next(i for i,x in enumerate(ev) if x["event"]=="prepared")
    check("outstanding_write_drained",any(x["event"]=="committed" for x in ev[drain+1:prep]))
    check("new_events_rejected_during_drain",any(x["event"]=="blocked" for x in ev[drain+1:prep]))
    count=ev[prep]["count"];time.sleep(1.8)
    check("no_new_writes_while_prepared",len([x for x in snapshot()[prep+1:] if x["event"] in ("admitted","committed")])==0)
    before=tx.digest_tree(dest/"extension")
    (source/"worker.js").write_text(worker+"\n// ordinary update",encoding="utf8")
    try:st.stage("fixture",source)
    except RuntimeError as exc:check("ordinary_stage_fenced","Application maintenance request" in str(exc))
    else:raise RuntimeError("Unexpected stage")
    check("artifact_unchanged",tx.digest_tree(dest/"extension")==before and tx.journal(dest) is None)
    if args.publish:
        import migration as m
        candidate_worker=r"""
const migrated=(async()=>{
  const {maintenance,count}=await chrome.storage.local.get(["maintenance","count"]);
  if(!Number.isInteger(count))throw Error("Missing legacy counter");
  const db=await new Promise((resolve,reject)=>{
    const req=indexedDB.open("fixture-ledger",1);
    req.onupgradeneeded=()=>req.result.createObjectStore("ledger");
    req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);
  });
  const result=await new Promise((resolve,reject)=>{
    const t=db.transaction("ledger","readwrite"),store=t.objectStore("ledger"),get=store.get("state");
    let value;get.onsuccess=()=>{value=get.result;if(!value){if(!maintenance){t.abort();return;}value={count,maintenance};store.add(value,"state");}else if(!maintenance&&!value.resumed){t.abort();}};
    t.oncomplete=()=>resolve(value);t.onabort=()=>reject(t.error);
  });
  db.close();
  await fetch("http://127.0.0.1:PORT/event",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({event:"indexed",...result})});
  return result;
})();
globalThis.extensionOpsLifecycle={version:1,async health({transactionId}){
  const result=await migrated;
  const {maintenance,count}=await chrome.storage.local.get(["maintenance","count"]);
  const db=await new Promise((resolve,reject)=>{const req=indexedDB.open("fixture-ledger",1);req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error);});
  const stored=await new Promise((resolve,reject)=>{const t=db.transaction("ledger","readonly"),r=t.objectStore("ledger").get("state");r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error);});
  db.close();return maintenance===transactionId&&stored?.maintenance===transactionId&&stored?.count===count&&result.count===count;
},async resume({transactionId}){
  const result=await migrated;
  const {maintenance}=await chrome.storage.local.get("maintenance");
  if(result.maintenance!==transactionId||(maintenance!==transactionId&&!(maintenance===undefined&&result.resumed)))return false;
  const db=await new Promise((resolve,reject)=>{const q=indexedDB.open("fixture-ledger",1);q.onsuccess=()=>resolve(q.result);q.onerror=()=>reject(q.error);});
  const next=await new Promise((resolve,reject)=>{const t=db.transaction("ledger","readwrite"),store=t.objectStore("ledger"),q=store.get("state");let next;
    q.onsuccess=()=>{if(q.result.maintenance!==transactionId){t.abort();return;}next=q.result.resumed?q.result:{...q.result,count:q.result.count+1,resumed:true};store.put(next,"state");};t.oncomplete=()=>resolve(next);t.onabort=()=>reject(t.error);});
  db.close();
  await chrome.storage.local.remove("maintenance");
  await fetch("http://127.0.0.1:PORT/event",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({event:"indexed-resumed",count:next.count,transactionId})});
  return true;
}};
""".replace("PORT",str(server.server_port))
        fallback_worker=candidate_worker
        if args.recover:
            candidate_worker=candidate_worker.replace('value={count,maintenance};','value={count:count+7,maintenance};')
            candidate_worker=candidate_worker.replace('version:1,async health','version:1,async activate({transactionId}){const result=await migrated;const {maintenance}=await chrome.storage.local.get("maintenance");return maintenance===transactionId&&result.maintenance===transactionId;},async health')
        if args.fail_health:candidate_worker=candidate_worker.replace("db.close();return maintenance===transactionId", "db.close();return false && maintenance===transactionId")
        (source/"worker.js").write_text(candidate_worker,encoding="utf8")
        (source/"extensionops-lifecycle.json").write_text(json.dumps({"schema":1,"storage_format":"fixture-v2","activation":"migration"}),encoding="utf8")
        deferred=migration_cli("defer",tid,source=source) if args.migration_cli else st.stage("fixture",source,migration_transaction=tid)
        new=deferred["artifact"]
        check("candidate_deferred",deferred["published"] is False and m.load(dest)["phase"]=="deferred")
        check("old_artifact_unchanged_before_publication",tx.digest_tree(dest/"extension")==before and not (dest/"previous").exists())
        check("new_runtime_not_observed_before_publication",not any(x["event"]=="indexed" for x in snapshot()))
        if args.migration_cli:
            journal_before=(dest/"transaction.json").read_bytes()
            status=migration_cli("status",tid)
            check("cli_status_deferred_without_mutation",status["migration_phase"]=="deferred" and status["candidate_sha256"]==new["artifact_sha256"] and (dest/"transaction.json").read_bytes()==journal_before)
        result=migration_cli("publish",tid,digest=new["artifact_sha256"]) if args.migration_cli else m.publish("fixture",tid,new["artifact_sha256"])
        check("publication_is_not_runtime_acceptance",result["state"]=="published" and result["runtime_verified"] is False)
        check("candidate_and_previous_exact",tx.digest_tree(dest/"extension")==new["artifact_sha256"] and tx.digest_tree(dest/"previous")==before)
        check("publication_idempotent",m.publish("fixture",tid,new["artifact_sha256"])==result)
        for operation in ("activate","rollback","recover"):
            try:tx.execute(operation,"fixture",5)
            except RuntimeError as exc:check("ordinary_"+operation+"_refused","Migration transaction retained" in str(exc))
            else:raise RuntimeError("Unsafe ordinary transaction action")
        # Activate through the migration-specific native mailbox; the legacy
        # maintenance fence remains held.
        import migration_runtime as mr
        def runtime(action,timeout=30):
            return migration_cli("observe-runtime" if action=="observe" else action,tid,digest=new["artifact_sha256"],timeout=timeout) if args.migration_cli else mr.execute(action,"fixture",tid,new["artifact_sha256"],timeout)
        check("old_worker_activation_hook_negotiated",until(lambda:b.status(eid).get("migration_activate") is True))
        until(lambda:app.observation(b.enrolled(eid),eid,receipt["request"])["application_quiescence_claimed"])
        check("native_activation_dispatched",runtime("activate",15)["state"]=="activation_dispatched")
        def observed_runtime():
            r=runtime("observe")
            return r if r["state"]=="runtime_verified" else None
        check("exact_native_activation_verified",until(observed_runtime)["runtime_verified"] is True)
        new_live=until(lambda:(lambda s:s if s.get("connected") and s.get("build")==new["build"] else None)(b.status(eid)))
        check("candidate_identity_and_fresh_boot",new_live["extension_id"]==eid and new_live["boot"]!=receipt["receipt"]["boot"])
        indexed=until(lambda:next((x for x in snapshot() if x["event"]=="indexed"),None))
        check("actual_indexeddb_import_preserves_count_and_token",indexed=={"event":"indexed","count":count+(7 if args.recover else 0),"maintenance":tid})
        check("candidate_health_hook_negotiated",until(lambda:b.status(eid).get("migration_health") is True))
        check("health_request_dispatched",runtime("health",15)["state"]=="health_dispatched")
        def healthy():
            r=runtime("observe")
            return r if r["application_healthy"] else None
        if args.fail_health:
            def rejected():
                r=runtime("observe")
                return r if r["state"]=="health_failed" else None
            result=until(rejected)
            check("negative_health_not_accepted",result["runtime_verified"] is True and result["application_healthy"] is False)
            check("negative_health_retains_intent_and_fence",mr.load(dest,m.load(dest))["phase"]=="health_intent" and result["maintenance_retained"])
        else:
            check("separate_application_health_verified",until(healthy)["runtime_verified"] is True)
            check("health_receipt_persisted",mr.load(dest,m.load(dest))["phase"]=="healthy")
        try:runtime("activate")
        except RuntimeError as exc:check("activation_replay_refused","already recorded" in str(exc))
        else:raise RuntimeError("Activation replay")
        check("legacy_rollback_still_refused_after_import",m.load(dest)["phase"]=="published" and (b.directory(eid)/app.REQUEST).exists())
        if args.recover:
            import forward_recovery as fr
            failed=new
            fallback_worker=fallback_worker.replace('if(!value){if(!maintenance){t.abort();return;}value={count,maintenance};store.add(value,"state");}', 'if(!value){t.abort();return;}')
            fallback_worker=fallback_worker.replace('stored?.count===count&&result.count===count','stored?.count===result.count')
            (source/"worker.js").write_text(fallback_worker,encoding="utf8")
            (source/"extensionops-lifecycle.json").write_text(json.dumps({"schema":1,"storage_format":"fixture-v2","activation":"ordinary"}),encoding="utf8")
            deferred=migration_cli("fallback-defer",tid,source=source) if args.migration_cli else st.stage("fixture",source,forward_transaction=tid);new=deferred["artifact"]
            check("compatible_fallback_deferred",deferred["state"]=="fallback_deferred" and tx.digest_tree(dest/"extension")==failed["artifact_sha256"])
            check("fallback_published_not_verified",(migration_cli("fallback-publish",tid,digest=new["artifact_sha256"]) if args.migration_cli else fr.publish("fixture",tid,new["artifact_sha256"]))["runtime_verified"] is False)
            check("failed_and_legacy_artifacts_retained",tx.digest_tree(dest/"history"/(tid+"-migration-failed"))==failed["artifact_sha256"] and tx.digest_tree(dest/"previous")==before)
            check("fallback_native_activation_dispatched",runtime("activate",15)["state"]=="activation_dispatched")
            check("fallback_native_activation_verified",until(observed_runtime)["runtime_verified"] is True)
            check("fallback_preserved_indexed_authority",bool(until(lambda:len([x for x in snapshot() if x=={"event":"indexed","count":count+7,"maintenance":tid}])>=2)))
            count+=7
            check("fallback_health_hook_negotiated",until(lambda:b.status(eid).get("migration_health") is True))
            check("fallback_health_dispatched",runtime("health",15)["state"]=="health_dispatched")
            check("fallback_healthy",until(healthy)["application_healthy"] is True)
        if not args.fail_health or args.recover:
            import migration_finalize as mf
            def finalize(action,timeout=30):
                return migration_cli("observe-resume" if action=="observe" else action,tid,digest=new["artifact_sha256"],timeout=timeout) if args.migration_cli else mf.execute(action,"fixture",tid,new["artifact_sha256"],timeout)
            check("resume_hook_negotiated",until(lambda:b.status(eid).get("migration_resume") is True))
            check("explicit_migration_resume_dispatched",finalize("resume",15)["state"]=="resume_dispatched")
            def resumed():
                r=finalize("observe")
                return r if r["state"]=="resumed" else None
            until(resumed)
            check("indexed_application_resumed",bool(until(lambda:any(x=={"event":"indexed-resumed","count":count+1,"transactionId":tid} for x in snapshot()))))
            check("resume_still_fenced_before_commit",(dest/"transaction.json").exists() and (b.directory(eid)/app.REQUEST).exists())
            result=finalize("commit")
            check("migration_committed",result["state"]=="committed" and result["application_resume_verified"] is True)
            check("migration_fences_cleared",tx.journal(dest) is None and not (b.directory(eid)/app.REQUEST).exists() and not (dest/mr.NAME).exists())
            check("legacy_archive_preserved",tx.digest_tree(dest/"history"/(tid+"-migration-legacy"))==before)
            check("historical_commit_observable",finalize("observe")["historical"] is True)
            if args.migration_cli:check("cli_historical_status_committed",migration_cli("status",tid)["state"]=="committed")
            # An ordinary same-format update must read the indexed authority,
            # never initialize from the old storage value again.
            (source/"extensionops-lifecycle.json").write_text(json.dumps({"schema":1,"storage_format":"fixture-v2","activation":"ordinary"}),encoding="utf8")
            ordinary=r"""
(async()=>{
const db=await new Promise((resolve,reject)=>{const q=indexedDB.open("fixture-ledger",1);q.onsuccess=()=>resolve(q.result);q.onerror=()=>reject(q.error);});
const stored=await new Promise((resolve,reject)=>{const t=db.transaction("ledger","readonly"),q=t.objectStore("ledger").get("state");q.onsuccess=()=>resolve(q.result);q.onerror=()=>reject(q.error);});db.close();
const {maintenance}=await chrome.storage.local.get("maintenance");
await fetch("http://127.0.0.1:PORT/event",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({event:"ordinary-indexed",count:stored.count,paused:maintenance!==undefined})});
})();
""".replace("PORT",str(server.server_port))
            (source/"worker.js").write_text(ordinary,encoding="utf8")
            update=st.stage("fixture",source)
            check("ordinary_same_format_stage_after_commit",update["id"]==eid and update["path"]==new["path"])
            committed=tx.execute("activate","fixture",15)
            check("ordinary_same_format_update_verified",committed["state"]=="committed" and committed["runtime_verified"] is True)
            check("indexed_authority_preserved_after_update",bool(until(lambda:any(x=={"event":"ordinary-indexed","count":count+1,"paused":False} for x in snapshot()))))

    else:
        old_boot=receipt["receipt"]["boot"]
        # Disposable-only browser lifecycle interruption. This is not a supported
        # bypass of the maintenance fence on an enrolled personal extension.
        reload_result=action("reload",eid)["result"]
        check("disposable_worker_restart_observed",reload_result.get("reload_observed") is True)
        def restarted():
            s=b.status(eid)
            return s if s.get("connected") and s.get("build")==build and s.get("boot")!=old_boot else None
        fresh=until(restarted)
        check("fresh_boot_after_preparation",fresh["boot"]!=old_boot)
        check("durable_maintenance_token_survives_restart",bool(until(lambda:any(x["event"]=="boot" and x.get("maintenance")==tid for x in snapshot()))))
        code,result=cli("observe",tid,build)
        check("historical_receipt_not_current_after_restart",code==0 and result["result"]["state"]=="uncertain" and not result["result"]["application_quiescence_claimed"])
        until(lambda:int(time.time())>=receipt["request"]["expires"])
        check("no_new_writes_after_restart",len([x for x in snapshot()[prep+1:] if x["event"] in ("admitted","committed")])==0)
        code,result=cli("resume",tid,build)
        check("resume_dispatched",code==0 and result["result"]["state"]=="dispatched")
        until(lambda:observe(tid,build,"resumed"))
        code,result=cli("resume",tid,build)
        check("resume_clears_exact_request",code==0 and result["result"]["request_cleared"] is True and not (b.directory(eid)/app.REQUEST).exists())
        check("writes_resume_after_cancel",bool(until(lambda:any(x["event"]=="committed" and x["count"]>count for x in snapshot()))))
        # A real candidate declaring an incompatible migration must be refused
        # before the installed directory or transaction journal changes.
        (source/"extensionops-lifecycle.json").write_text(json.dumps({"schema":1,"storage_format":"fixture-v2","activation":"migration"}),encoding="utf8")
        try:st.stage("fixture",source)
        except RuntimeError as exc:check("migration_refused_before_publish","migration requires" in str(exc))
        else:raise RuntimeError("Unexpected migration stage")
        check("migration_refusal_preserves_artifact",tx.digest_tree(dest/"extension")==before and tx.journal(dest) is None)
    check("fixture_removed",action("remove",eid,"--confirm-remove")["result"]["removed"])
    check("shutdown_verified",action("close").get("shutdown_verified") is True)
    manager.stdin.close();check("manager_exit_clean",manager.wait(timeout=30)==0)
    until(lambda:not b.status(eid).get("connected"))
    if args.publish and args.fail_health and not args.recover:
        # Dispose only our stopped synthetic deployment after checking exact
        # ownership. Never use this cleanup as a live migration operation.
        assert m.load(dest)["id"]==tid and m.load(dest)["phase"]=="published"
        assert app.read_request(b.directory(eid))["transaction_id"]==tid
        (dest/"transaction.json").unlink();(b.directory(eid)/app.REQUEST).unlink()
    b.retire(eid);provisioned=False
    check("registration_removed",b.registration(eid) is None)
    passed=True
finally:
    if manager and manager.poll() is None:
        manager.stdin.close()
        try:manager.wait(timeout=BROWSER_SHUTDOWN_TIMEOUT)
        except subprocess.TimeoutExpired:pass
    server.shutdown();server.server_close();stop.set()
    if passed and not provisioned:shutil.rmtree(root)
    evidence={"passed":passed,"checks":checks,"state_removed":not root.exists(),"foreground_transitions":sum(a!=b for a,b in zip(focus,focus[1:]))}
    if not passed:evidence["retained_state"]=str(root)
    (REPO/"build"/(("migration-mcp-forward-acceptance.json" if args.recover else "migration-mcp-acceptance.json") if args.migration_mcp else ("migration-cli-forward-acceptance.json" if args.recover else "migration-cli-acceptance.json") if args.migration_cli else "migration-forward-recovery-acceptance.json" if args.recover else "migration-health-failure-acceptance.json" if args.fail_health else "migration-publication-acceptance.json" if args.publish else "application-preparation-acceptance.json")).write_text(json.dumps(evidence,indent=2),encoding="utf8")
    print(json.dumps(evidence),flush=True)
