"""Disposable legacy namespace cutover and rollback; never accesses a personal profile.

CI uses the current host binary with the legacy registration namespace. An
optional reviewed legacy binary and worker template exercise actual old code.
The default mode exercises remove/load. The --in-place mode keeps the
installed path and uses native cross-namespace nonce acknowledgements
plus independent synthetic chrome.storage.local evidence. Neither mode
authorizes or implements live migration.
"""
import argparse
from contextlib import contextmanager
import ctypes
import importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
from unittest.mock import patch

from enrollment_session import BROWSER_SHUTDOWN_TIMEOUT
from doctor_observations import doctor_connection_retryable
REPO=Path(__file__).resolve().parents[2]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("--legacy-host",type=Path)
parser.add_argument("--legacy-template",type=Path)
parser.add_argument("--in-place",action="store_true",help="Retain the installed path and use cross-host native reload with application storage evidence")
parser.add_argument("--adopt",action="store_true",help="Qualify adoption and a subsequent managed update in the existing workspace")
parser.add_argument("--guarded",action="store_true",help="Qualify durable legacy barrier and previous artifact preservation through adoption")
parser.add_argument("--installed-adoption",action="store_true",help="Exercise installed exclusive adoption phases in a fresh shared-state root")
parser.add_argument("--coexistence",action="store_true",help="Exercise adoption alongside an independent committed local deployment")
args=parser.parse_args()
if args.coexistence and not args.installed_adoption:parser.error("--coexistence requires --installed-adoption")
if args.installed_adoption and not args.guarded:parser.error("--installed-adoption requires --guarded")
if args.guarded and not args.adopt:parser.error("--guarded requires --adopt")
if args.adopt and not args.in_place:parser.error("--adopt requires --in-place")
if bool(args.legacy_host)!=bool(args.legacy_template):
    parser.error("Supply both legacy fixture inputs or neither")
state=Path(tempfile.mkdtemp(prefix="extensionops-migration-"))
new=state/"new";old=state/"legacy"
installer=None
if args.installed_adoption:
    spec=importlib.util.spec_from_file_location("packager",REPO/"scripts/package-release.py")
    pkg=importlib.util.module_from_spec(spec);spec.loader.exec_module(pkg)
    commit=subprocess.check_output(["git","-C",str(REPO),"rev-parse","HEAD"],text=True).strip()
    version="0.2.0-adoption.test.1"
    archive=state/"fixture.zip";data=pkg.build(commit,version);archive.write_bytes(data)
    installed=state/"installation"
    def setup(*values):
        return subprocess.run([sys.executable,"-B",str(REPO/"scripts/install-release.py"),"--root",str(installed),*values],
            capture_output=True,text=True,encoding="utf8",timeout=90,check=True,creationflags=subprocess.CREATE_NO_WINDOW)
    setup("install","--archive",str(archive),"--sha256",__import__("hashlib").sha256(data).hexdigest(),"--shared-state")
    setup("activate",version,"--expect-generation","0")
    payload=installed/"releases"/version
    installer=[sys.executable,"-B",str(payload/"scripts/install-release.py"),"--root",str(installed)]
    new=installed/"runtime"
    os.environ["EXTENSIONOPS_HOST_BINARY"]=str(payload/"build/Host.exe")
    def installed_call(*values,ok=True):
        p=subprocess.run(installer+list(values),capture_output=True,text=True,encoding="utf8",timeout=90,creationflags=subprocess.CREATE_NO_WINDOW)
        result=json.loads(p.stdout)
        if ok:assert p.returncode==0 and result["ok"],(values,result)
        else:assert p.returncode!=0 and not result["ok"],(values,result)
        return result["result"] if ok else result["error"]
os.environ["EXTENSIONOPS_HOME"]=str(new)
sys.path.insert(0,str(REPO/"src/extensionops"))
import bridge as b
import stage as st
import transaction as tx
import windows_paths as wp
spec=importlib.util.spec_from_file_location("planner",REPO/"scripts/plan-legacy-migration.py")
planner=importlib.util.module_from_spec(spec);spec.loader.exec_module(planner)
profile="migration-"+uuid.uuid4().hex[:10]
label="fixture"
evidence={"checks":[],"passed":False,"legacy_binary_fixture":bool(args.legacy_host),"in_place":args.in_place,"installed_adoption":args.installed_adoption}
node=shutil.which("node.exe") or shutil.which("node")
eid=None;proc=None;old_owned=False;new_owned=False;focus=[];guard=None
sibling_id=None;sibling_owned=False;sibling_attempted=False
sibling_label="independent"
evidence["coexistence"]=args.coexistence
stop=threading.Event()
server=None
reports=queue.Queue()
seed_count=0
fixture_settings={"token":uuid.uuid4().hex,"enabled":False,"nested":{"rules":["alpha","beta"],"volume":37}}

class FixtureHTTP(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_GET(self):
        global seed_count
        if self.path!="/seed" or seed_count:
            self.send_error(410);return
        seed_count+=1
        data=json.dumps(fixture_settings).encode()
        self.send_response(200);self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(data)));self.end_headers()
        self.wfile.write(data)
    def do_POST(self):
        n=int(self.headers.get("Content-Length","0"))
        if self.path!="/report" or not 0<n<=4096:
            self.send_error(400);return
        reports.put(json.loads(self.rfile.read(n)))
        self.send_response(204);self.end_headers()

def observe_settings(ack):
    deadline=time.monotonic()+20
    while time.monotonic()<deadline:
        try:value=reports.get(timeout=max(.1,deadline-time.monotonic()))
        except queue.Empty:break
        if value.get("ack")==ack:
            return value.get("settings")==fixture_settings
    return False

u=ctypes.windll.user32;u.GetForegroundWindow.restype=ctypes.c_void_p
def sample():
    while not stop.wait(.05):focus.append(u.GetForegroundWindow())
threading.Thread(target=sample,daemon=True).start()

def check(name,ok):
    evidence["checks"].append({"name":name,"passed":bool(ok)})
    print(json.dumps(evidence["checks"][-1]),flush=True)
    if not ok:raise RuntimeError(name)

def until(fn,timeout=30):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        value=fn()
        if value:return value
        time.sleep(.25)
    raise RuntimeError("Runtime postcondition unavailable")

@contextmanager
def legacy():
    with patch.object(b,"ROOT",old),patch.object(b,"CHANNELS",old/"channels"),patch.object(b,"name",lambda i:"local.agents.dev_reload."+b.eid_ok(i)),patch.object(st,"ROOT",old/"deployments"),patch.object(tx,"ROOT",old/"deployments"):
        yield

def connected(build):
    s=b.status(eid)
    return s if s.get("connected") and s.get("extension_id")==eid and s.get("build")==build else None

q=queue.Queue()
def reader():
    for line in proc.stdout:
        try:q.put(json.loads(line))
        except ValueError:pass
    q.put(None)
def receive():
    item=q.get(timeout=60)
    if item is None:raise RuntimeError("Isolated manager exited")
    return item
def command(action,arg=None,confirmation=None):
    proc.stdin.write(json.dumps(dict(action=action,arg=arg,confirmation=confirmation))+"\n")
    proc.stdin.flush()
    response=receive()
    if not response.get("ok"):raise RuntimeError(str(response))
    return response

try:
    check("node_available",bool(node))
    source=wp.mkdir(state/"source")
    manifest={"manifest_version":3,"name":"Migration acceptance","version":"1.0.0","background":{"service_worker":"worker.js"}}
    worker="// Reviewed disposable application\\n"
    if args.in_place:
        server=ThreadingHTTPServer(("127.0.0.1",0),FixtureHTTP)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        manifest["host_permissions"]=["http://127.0.0.1/*"]
        worker="""(async()=>{
          const base='http://127.0.0.1:PORT';
          let {migration_fixture:settings,__local_dev_reload_ack:ack}=await chrome.storage.local.get(['migration_fixture','__local_dev_reload_ack']);
          if(settings===undefined){
            const r=await fetch(base+'/seed');
            if(!r.ok)return;
            settings=await r.json();
            await chrome.storage.local.set({migration_fixture:settings});
          }
          await fetch(base+'/report',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({settings,ack:ack||''})});
        })().catch(console.error);""".replace("PORT",str(server.server_port))
    (source/"manifest.json").write_text(json.dumps(manifest),encoding="utf8")
    (source/"worker.js").write_text(worker,encoding="utf8")
    key=st.keygen();eid=st.identity(key)
    identity={"key":key,"id":eid,"source":str(source)}
    check("both_namespaces_initially_absent",planner.registration("local.agents.dev_reload."+eid)["state"]=="absent" and b.registration(eid) is None)
    if args.legacy_host:
        check("reviewed_legacy_inputs",wp.existing(args.legacy_host) and args.legacy_host.is_file() and wp.existing(args.legacy_template) and args.legacy_template.is_file())
    with legacy():
        dest=wp.mkdir(st.ROOT/label)
        b.atomic(dest/"identity.json",identity)
        old_meta=st.stage(label,source)
        old_artifact=dest/"extension"
        if args.legacy_template:
            template=args.legacy_template.read_text(encoding="utf8")
            if "__HOST__" not in template or "__BUILD__" not in template:raise RuntimeError("Unknown legacy wrapper template")
            (old_artifact/"local-dev-reload.js").write_text(template.replace("__HOST__",b.name(eid)).replace("__BUILD__",old_meta["build"]),encoding="utf8")
        # Model the older metadata schema, which lacked an artifact digest.
        old_meta.pop("artifact_sha256")
        b.atomic(dest/"staged.json",old_meta)
        with patch.object(b,"HOST_BINARY",args.legacy_host or b.HOST_BINARY):
            b.provision(eid)
        old_owned=True
    old_digest=planner.tree(old_artifact)
    old_metadata=(dest/"staged.json").read_bytes()
    assessment=planner.plan(old,label)
    check("offline_legacy_assessed",assessment["id"]==eid and not assessment["legacy_connected"] and not assessment["cutover_ready"] and assessment["artifact_sha256"]==old_digest)
    proc=subprocess.Popen([node,str(REPO/"src/browsers/edge-isolated.cjs"),"session",profile],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,encoding="utf8",creationflags=subprocess.CREATE_NO_WINDOW)
    threading.Thread(target=reader,daemon=True).start()
    check("isolated_session_ready",receive().get("ready"))
    check("developer_mode_enabled",command("prepare-development")["result"]["enabled"])
    check("legacy_loaded_exact_id",command("load",str(old_artifact))["result"]["id"]==eid)
    with legacy():
        original=until(lambda:connected(old_meta["build"]))
    check("legacy_runtime_verified",original["build"]==old_meta["build"])
    check("active_legacy_reported",planner.plan(old,label)["legacy_connected"])
    if args.coexistence:
        sibling_source=wp.mkdir(state/"sibling-source")
        (sibling_source/"manifest.json").write_text(json.dumps({"manifest_version":3,"name":"Independent acceptance","version":"1.0.0","background":{"service_worker":"worker.js"}}),encoding="utf8")
        (sibling_source/"worker.js").write_text("// Independent reviewed fixture",encoding="utf8")
        sibling=installed_call("run","stage",sibling_label,"--source",str(sibling_source))
        sibling_id=sibling["id"];sibling_dest=Path(sibling["path"]).parent
        check("separate_deployment_identity",sibling_id!=eid and sibling_dest!=dest and b.registration(sibling_id) is None)
        sibling_attempted=True
        installed_call("run","bridge","provision","--id",sibling_id,"--confirm");sibling_owned=True
        check("sibling_loaded_exact_id",command("load",sibling["path"])["result"]["id"]==sibling_id)
        def sibling_status(build):
            st=b.status(sibling_id)
            return st if st.get("connected") and st.get("build")==build else None
        sibling_worker=until(lambda:sibling_status(sibling["build"]))
        sibling_identity=(sibling_dest/"identity.json").read_bytes()
        sibling_meta=(sibling_dest/"staged.json").read_bytes()
        sibling_registry=b.registration(sibling_id)
        sibling_digest=tx.digest_tree(Path(sibling["path"]))
        check("sibling_live_before_adoption",bool(sibling_worker["boot"]))
        def sibling_unchanged():
            current=until(lambda:sibling_status(sibling["build"]))
            return (current["boot"]==sibling_worker["boot"] and b.registration(sibling_id)==sibling_registry
                    and (sibling_dest/"identity.json").read_bytes()==sibling_identity
                    and (sibling_dest/"staged.json").read_bytes()==sibling_meta
                    and tx.digest_tree(Path(sibling["path"]))==sibling_digest)

    if args.in_place:
        check("application_settings_seeded_once",observe_settings("") and seed_count==1)
        wrapper=old_artifact/"local-dev-reload.js"
        backup=wrapper.read_bytes()
        if args.guarded:
            import legacy_guard as lg
            # Model the retained previous artifact left by a legacy stage.
            previous=dest/"previous";shutil.copytree(old_artifact,previous)
            (previous/"fixture-retained.txt").write_text("legacy retained evidence",encoding="utf8")
            previous_digest=tx.digest_tree(previous)
            guard=lg.Guard(old,label,eid,new/"migrations"/eid/"guard.json")
            if args.installed_adoption:
                tid=uuid.uuid4().hex
                operands=["--id",eid,"--transaction-id",tid,"--legacy-root",str(old),"--source",str(source),"--build",old_meta["build"],"--digest",old_digest]
                def adoption(phase,*extra,ok=True):
                    return installed_call("run","adoption",phase,label,*operands,*extra,*([] if phase=="status" else ["--confirm-quiesced"]),ok=ok)
                check("installed_adoption_unrecorded",adoption("status")["state"]=="unrecorded")
                check("installed_adoption_freeze",adoption("freeze")["state"]=="frozen")
                diagnostic=installed_call("doctor","--all")
                evidence["doctor_pending_adoption"]=diagnostic
                check("doctor_observes_pending_adoption_without_recovery",
                      diagnostic["runtime"]["adoptions"]==[{"extension_id":eid,"phase":"frozen"}]
                      and diagnostic["observation"]=="non_atomic_read_only"
                      and adoption("status")["state"]=="frozen")
                if args.coexistence:
                    check("sibling_unchanged_during_freeze",sibling_unchanged())
                    check("pending_adoption_blocks_sibling_mutation","Pending installed adoption" in installed_call("run","stage",sibling_label,"--source",str(sibling_source),ok=False))

                check("pending_adoption_blocks_ordinary_calls","Pending installed adoption" in installed_call("run","stage",label,"--source",str(source),ok=False))
                check("pending_adoption_blocks_release_selection","Pending migration recovery" in installed_call("deactivate","--expect-generation","1",ok=False))
                check("installed_adoption_archive",adoption("archive")["state"]=="archived")
                check("retained_previous_archived",not previous.exists())
                check("retained_archive_exact",tx.digest_tree(dest/("legacy-retained-"+guard.load()["token"]))==previous_digest)
            else:
                with b.channel_lock(eid):guard.acquire()
                with tx.lock(dest,guard=guard),b.channel_lock(eid):
                    archived=guard.preserve_previous()
                    check("retained_previous_archived",archived["phase"]=="archived" and archived["digest"]==previous_digest and not previous.exists())
                    check("retained_archive_exact",tx.digest_tree(dest/("legacy-retained-"+guard.load()["token"]))==previous_digest)
        if args.installed_adoption:
            check("installed_adoption_provision",adoption("provision")["state"]=="provisioned")
            new_owned=True
            check("installed_adoption_abort_after_enrollment_refused","abort refused" in adoption("abort",ok=False))
        else:b.provision(eid);new_owned=True
        import handoff as h
        def transfer(direction,sender,receiver,sn,rn,candidate):
            jpath=state/"handoffs"/(direction+".json")
            def reopen():return h.Handoff(jpath,old_artifact,eid,old_meta["build"],sender,receiver,sn,rn,guard=guard)
            with tx.lock(dest,guard=guard),b.channel_lock(eid):
                req=reopen().dispatch(candidate,5)
                check(direction+"_durable_intent",reopen().load()["request"]==req)
                # Simulate interruption after recording verified receipt, before
                # sender request cleanup. Reopen only persisted intent.
                def observe():
                    obj=reopen()
                    with patch.object(obj,"finish_sender",side_effect=OSError("injected post-receipt interruption")):
                        try:r=obj.observe()
                        except OSError as exc:
                            if "injected post-receipt" not in str(exc):raise
                            return obj.load()["phase"]=="verified"
                    return False
                until(observe,25)
                receipt=reopen().observe()
                check(direction+"_historical_receipt_recovered",receipt["state"]=="verified" and receipt["historical"] is True and receipt["request"]==req)
                check(direction+"_sender_request_cleared",not (sender/"channels"/eid/"request.json").exists())
                return req["nonce"]
        if args.installed_adoption:
            dispatch=adoption("dispatch")
            nonce=dispatch["request"]["nonce"]
            check("installed_dispatch_retained_intent",dispatch["state"]=="dispatched" and adoption("status")["handoff_phase"]=="intent")
            check("installed_duplicate_dispatch_refused","observe only" in adoption("dispatch",ok=False))
            check("installed_early_adopt_refused","Observe verified handoff first" in adoption("adopt",ok=False))
            observed=until(lambda:(lambda r:r if r["state"]=="verified" else None)(adoption("observe")),40)
            check("installed_observe_exact_nonce",observed["request"]["nonce"]==nonce and not observed["application_healthy"])
            check("installed_sender_request_cleared",not (old/"channels"/eid/"request.json").exists())
        else:
            nonce=transfer("forward",old,new,h.NAMES[0],h.NAMES[1],b.render(eid,old_meta["build"]).encode("utf8"))
        migrated=until(lambda:(lambda s:s if s and s.get("ack")==nonce else None)(connected(old_meta["build"])))
        check("cross_namespace_exact_nonce_and_fresh_worker",migrated["boot"]!=original["boot"])
        check("same_installed_path",Path(command("inspect",eid)["result"]["path"])==old_artifact)
        check("application_settings_preserved_after_native_cutover",observe_settings(nonce) and seed_count==1)
        with legacy():check("old_host_disconnected",not b.status(eid)["connected"])
        if args.adopt:
            import ownership
            if args.installed_adoption:
                check("installed_adoption_ready",adoption("adopt")["state"]=="adopted")
                adopted=ownership.record(new/"deployments"/label)[0]
                check("installed_adoption_historical_status",adoption("status")["state"]=="adopted")
            else:
                obj=h.Handoff(state/"handoffs"/"forward.json",old_artifact,eid,old_meta["build"],old,new,*h.NAMES,guard=guard)
                with tx.lock(dest,guard=guard),b.channel_lock(eid):
                    adopted=ownership.adopt(obj)
            check("adoption_ready",adopted["phase"]=="ready" and tx.deployment_path(label)==dest and b.managed_deployment(eid)==dest)
            check("adopted_artifact_digest_verified",tx.digest_tree(old_artifact)==adopted["new_meta"]["artifact_sha256"])
            try:b.reload(eid,old_meta["build"],5)
            except RuntimeError as exc:check("adopted_raw_reload_refused","Managed deployment" in str(exc))
            else:raise RuntimeError("Raw reload unexpectedly succeeded")
            (source/"worker.js").write_text(worker+"\n// subsequent managed update",encoding="utf8")
            update=installed_call("run","stage",label,"--source",str(source)) if args.installed_adoption else st.stage(label,source)
            check("adopted_stage_path_preserved",Path(update["path"])==old_artifact and update["id"]==eid)
            result=installed_call("run","deploy","activate",label,"--timeout","15") if args.installed_adoption else tx.execute("activate",label,10)
            check("adopted_update_committed",result["state"]=="committed" and result["runtime_verified"] is True and result["artifact"]["build"]==update["build"])
            active=until(lambda:connected(update["build"]))
            check("adopted_update_preserved_settings",observe_settings(active["ack"]) and seed_count==1)
            check("adopted_browser_path_unchanged",Path(command("inspect",eid)["result"]["path"])==old_artifact)
            check("adopted_legacy_disconnected",not b.status_at(old/"channels"/eid,eid)["connected"])
            if guard:
                check("guard_survives_managed_update",guard.verify()["phase"]=="frozen")
                check("legacy_archive_survives_managed_update",tx.digest_tree(dest/("legacy-retained-"+guard.load()["token"]))==previous_digest)
            if args.coexistence:
                check("sibling_unchanged_after_adoption_and_update",sibling_unchanged())
                check("both_independent_identities_managed",b.managed_deployment(sibling_id)==sibling_dest and b.managed_deployment(eid)==dest)
                # Doctor is explicitly non-atomic. Preserve each observation;
                # repeat reads only for a transient connection observation.
                # Artifact, registration, ownership and inventory mismatches
                # fail immediately; no deployment or reload is replayed.
                evidence["doctor_observations"]=[]
                confirmed=False
                for attempt in range(3):
                    diagnostic=installed_call("doctor","--all")
                    evidence["doctor_observations"].append(diagnostic)
                    runtime=diagnostic.get("runtime") or {}
                    observed={x["extension_id"]:x for x in runtime.get("deployments",[])}
                    structural=(
                        diagnostic.get("runtime_status")=="observed"
                        and set(observed)=={eid,sibling_id}
                        and all(x["artifact"]=="verified" and not x["retained"]
                                and x["native"]["registration"]=="exact"
                                and x["native"]["configuration"]=="verified"
                                and not x["native"]["retained"]
                                and x["native"]["application_health"]=="unknown"
                                for x in observed.values())
                        and observed[eid]["ownership"]=="adopted_ready"
                        and observed[sibling_id]["ownership"]=="local"
                        and runtime["adoptions"]==[{"extension_id":eid,"phase":"adopted"}]
                        and runtime["deployment_inventory_complete"]
                        and not runtime["unresolved_channels"]
                        and not runtime["unassociated_channels"]
                        and not runtime["inventory_errors"])
                    if not structural:break
                    confirmed=all(x["native"]["connection"]["state"]=="connected_observed"
                                  and x["native"]["connection"]["recorded_host_process"]=="image_matches"
                                  for x in observed.values())
                    if confirmed:break
                    transient={"heartbeat_unverified","uncertain_transition","uncertain_host",
                               "stale_heartbeat_with_busy_lease"}
                    if not all(doctor_connection_retryable(x["native"]["connection"],transient)
                               for x in observed.values()):break
                    if attempt<2:time.sleep(.5)
                check("doctor_verifies_two_managed_artifacts_and_native_connections",confirmed)
                check("doctor_does_not_change_live_sibling_or_adopted_state",
                      sibling_unchanged() and until(lambda:connected(update["build"]))["boot"]==active["boot"])
                check("two_enabled_exact_paths",set((x["id"],x["path"]) for x in command("list")["result"] if x["enabled"])=={(eid,str(old_artifact)),(sibling_id,sibling["path"])})
                adopted_boot=active["boot"];adopted_digest=tx.digest_tree(old_artifact)
                adopted_meta=(dest/"staged.json").read_bytes()
                (sibling_source/"worker.js").write_text("// Independent second build",encoding="utf8")
                second=installed_call("run","stage",sibling_label,"--source",str(sibling_source))
                check("sibling_update_same_identity",second["id"]==sibling_id and second["path"]==sibling["path"])
                # Staging is inert, so discarding the candidate leaves the
                # sibling's live artifact and running worker untouched.
                check("sibling_stage_leaves_live_unchanged",sibling_unchanged())
                restored=installed_call("run","deploy","rollback",sibling_label,"--timeout","15")
                check("sibling_rollback_verified",restored["state"]=="rolled_back" and restored["runtime_changed"] is False
                      and restored["artifact"]["build"]==sibling["build"] and sibling_unchanged())
                second=installed_call("run","stage",sibling_label,"--source",str(sibling_source))
                committed=installed_call("run","deploy","activate",sibling_label,"--timeout","15")
                check("sibling_update_verified",committed["state"]=="committed" and committed["runtime_verified"] and bool(until(lambda:sibling_status(second["build"]))))
                check("adopted_identity_untouched_by_sibling_transactions",until(lambda:connected(update["build"]))["boot"]==adopted_boot and tx.digest_tree(old_artifact)==adopted_digest and (dest/"staged.json").read_bytes()==adopted_meta)
                check("sibling_removed_exact_id",command("remove",sibling_id,"--confirm-remove")["result"]["removed"])
                check("adopted_still_present_after_sibling_removal",command("inspect",eid)["result"]["enabled"])


        else:
            reverse=transfer("reverse",new,old,h.NAMES[1],h.NAMES[0],backup)
            with legacy():
                restored=until(lambda:(lambda s:s if s and s.get("ack")==reverse else None)(connected(old_meta["build"])))
            check("reverse_exact_nonce_and_fresh_worker",restored["boot"] not in (original["boot"],migrated["boot"]))
            check("application_settings_preserved_after_rollback",observe_settings(reverse) and seed_count==1)
            check("original_artifact_restored",planner.tree(old_artifact)==old_digest and (dest/"staged.json").read_bytes()==old_metadata)
            check("rollback_same_installed_path",Path(command("inspect",eid)["result"]["path"])==old_artifact)
            check("new_host_disconnected",not b.status(eid)["connected"])
    else:
        # Prepare a fresh managed artifact with the original public identity and
        # reviewed source, without copying the legacy wrapper or altering its tree.
        new_dest=wp.mkdir(st.ROOT/label)
        b.atomic(new_dest/"identity.json",identity)
        candidate=st.stage(label,source)
        check("candidate_identity_preserved",candidate["id"]==eid and candidate["build"]==old_meta["build"])
        check("old_artifact_unchanged_before_cutover",planner.tree(old_artifact)==old_digest)
        b.provision(eid);new_owned=True
        check("both_registrations_coexist",planner.registration("local.agents.dev_reload."+eid)["state"]=="present" and b.registration(eid)==str(b.directory(eid)/"native-host.json"))
        check("legacy_removed_for_coordinated_cutover",command("remove",eid,"--confirm-remove")["result"]["removed"])
        with legacy():
            until(lambda:not b.status(eid)["connected"])
        check("legacy_disconnected",True)
        check("new_loaded_same_id",command("load",candidate["path"])["result"]["id"]==eid)
        migrated=until(lambda:connected(candidate["build"]))
        check("new_host_fresh_worker",migrated["boot"]!=original["boot"])
        # Prove that the new transactional deployment can perform a subsequent
        # version-preserving update, not merely connect once.
        (source/"worker.js").write_text("// Subsequent reviewed build\n",encoding="utf8")
        update=st.stage(label,source)
        with tx.lock(new_dest), b.channel_lock(eid):
            result=tx.activate(new_dest,tx.journal(new_dest),15)
        check("post_cutover_transaction_committed",result["state"]=="committed" and result["runtime_verified"] is True and result["artifact"]["build"]==update["build"])
        check("new_runtime_verified",bool(until(lambda:connected(update["build"]))))
        check("candidate_removed_for_rollback",command("remove",eid,"--confirm-remove")["result"]["removed"])
        until(lambda:not b.status(eid)["connected"])
        check("new_disconnected",True)
        check("legacy_backup_intact",planner.tree(old_artifact)==old_digest and (dest/"staged.json").read_bytes()==old_metadata)
        check("rollback_loaded_same_id",command("load",str(old_artifact))["result"]["id"]==eid)
        with legacy():
            restored=until(lambda:connected(old_meta["build"]))
            check("rollback_legacy_worker_verified",restored["boot"]!=original["boot"] and restored["boot"]!=migrated["boot"])
        check("new_host_stays_disconnected",not b.status(eid)["connected"])
    check("fixture_removed",command("remove",eid,"--confirm-remove")["result"]["removed"])
    check("inventory_empty",command("list")["result"]==[])
    check("shutdown_verified",command("close").get("shutdown_verified") is True)
    proc.stdin.close()
    check("manager_exit_clean",proc.wait(timeout=30)==0)
    evidence["passed"]=True
except Exception as exc:
    evidence["error"]=str(exc)
finally:
    if server:
        server.shutdown();server.server_close()
    clean=True
    if proc and proc.poll() is None:
        try:
            proc.stdin.close()
            if proc.wait(timeout=BROWSER_SHUTDOWN_TIMEOUT)!=0:clean=False
        except Exception as exc:
            evidence["browser_cleanup_error"]=str(exc);clean=False
    lock=new/"edge-extension-profiles"/(profile+".lock")
    clean=clean and not lock.exists() and (proc is None or proc.poll()==0)
    if clean and sibling_owned:
        try:
            until(lambda:not b.status(sibling_id)["connected"])
            b.retire(sibling_id)
            if b.registration(sibling_id) is not None:raise RuntimeError("Sibling registration cleanup failed")
        except Exception as exc:
            evidence["sibling_cleanup_error"]=str(exc);clean=False
    try:
        # Provisioning can fail after a durable intent or registration is
        # published. Never discard such a fixture on an absent success receipt.
        if sibling_attempted:
            import lifecycle
            channel=b.directory(sibling_id)
            evidence["sibling_registration_removed"]=(lifecycle.registry_state(sibling_id,channel)=="absent"
                and not wp.existing(channel) and lifecycle.load(sibling_id) is None)
        else:evidence["sibling_registration_removed"]=True
        clean=clean and evidence["sibling_registration_removed"]
    except Exception as exc:
        evidence["sibling_registration_removed"]=False
        evidence["sibling_cleanup_verification_error"]=str(exc);clean=False
    if clean:
        for is_old,owned in ((False,new_owned),(True,old_owned)):
            if is_old and guard is not None:
                # Explicit disposal of this isolated fixture only, after the
                # new enrollment is removed. Keep evidence on failure.
                try:
                    if not evidence["passed"] or b.registration(eid) is not None:raise RuntimeError("Guarded fixture not safe to dispose")
                    entry=new/"deployments"/label
                    obj=ownership.record(entry)
                    if obj is None or obj[0]["phase"]!="ready":raise RuntimeError("Expected fixture adoption")
                    (entry/"adoption.json").unlink();entry.rmdir()
                    with b.channel_lock(eid):guard.release()
                except Exception as exc:
                    evidence["guard_cleanup_error"]=str(exc);clean=False;break

            if not owned:continue
            try:
                from contextlib import nullcontext
                with legacy() if is_old else nullcontext():
                    until(lambda:not b.status(eid)["connected"])
                    if (b.directory(eid)/"request.json").exists():
                        until(lambda:b.recover(eid)["state"]!="pending",35)
                    b.retire(eid)
                    if b.registration(eid) is not None:raise RuntimeError("Registration cleanup failed")
            except Exception as exc:
                evidence["registration_cleanup_error"]=str(exc);clean=False
    evidence["registration_removed"]=bool(eid and planner.registration("local.agents.dev_reload."+eid)["state"]=="absent" and planner.registration("org.extensionops.dev_reload."+eid)["state"]=="absent")
    stop.set()
    evidence["foreground_transitions"]=sum(a!=b for a,b in zip(focus,focus[1:]))
    evidence["focus_samples"]=len(focus)
    if clean and evidence["registration_removed"] and evidence["sibling_registration_removed"]:
        shutil.rmtree(state)
    else:evidence["retained_state"]=str(state)
    evidence["state_removed"]=not state.exists()
    (REPO/"build").mkdir(exist_ok=True)
    (REPO/"build"/("migration-coexistence-acceptance.json" if args.coexistence else "migration-installed-adoption-acceptance.json" if args.installed_adoption else "migration-guarded-acceptance.json" if args.guarded else "migration-adoption-acceptance.json" if args.adopt else "migration-in-place-acceptance.json" if args.in_place else "migration-acceptance.json")).write_text(json.dumps(evidence,indent=2),encoding="utf8")
    print(json.dumps(evidence),flush=True)
sys.exit(0 if evidence["passed"] and evidence["registration_removed"] and evidence["state_removed"] else 1)
