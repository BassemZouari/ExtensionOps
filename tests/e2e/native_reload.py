import base64,hashlib,subprocess,json,uuid,time,tempfile,pathlib,shutil,sys,threading,ctypes,queue
from enrollment_session import BROWSER_SHUTDOWN_TIMEOUT
REPO=pathlib.Path(__file__).resolve().parents[2]
state=pathlib.Path(tempfile.mkdtemp(prefix="extensionops-e2e-"))
import os
os.environ["EXTENSIONOPS_HOME"]=str(state)
sys.path.insert(0,str(REPO/"src/extensionops"))
import bridge as b
root=b.ROOT
profile="native-reload-"+uuid.uuid4().hex[:10]
fixture=state/"fixture"
fixture.mkdir()
ev={"profile":profile,"checks":[],"passed":False}
p=None;eid=None;provisioned=False;stop=threading.Event()
def check(name,value):
    ev["checks"].append({"name":name,"passed":bool(value)})
    print(json.dumps(ev["checks"][-1]),flush=True)
    if not value:raise RuntimeError(name)
u=ctypes.windll.user32;u.GetForegroundWindow.restype=ctypes.c_void_p
focus=[]
def sample():
    while not stop.wait(.05):focus.append(u.GetForegroundWindow())
threading.Thread(target=sample,daemon=True).start()
def until(fn,timeout=30):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        x=fn()
        if x:return x
        time.sleep(.25)
    raise RuntimeError("Timed out waiting for native worker")
q=queue.Queue()
def reader():
    for line in p.stdout:
        try:q.put(json.loads(line))
        except ValueError:pass
    q.put(None)
def recv(timeout=45):
    v=q.get(timeout=timeout)
    if v is None:raise RuntimeError("Edge manager exited")
    return v
def cmd(action,arg=None,confirmation=None):
    p.stdin.write(json.dumps(dict(action=action,arg=arg,confirmation=confirmation))+"\n");p.stdin.flush()
    v=recv(BROWSER_SHUTDOWN_TIMEOUT if action=="close" else 45)
    if not v.get("ok"):raise RuntimeError(str(v))
    return v.get("result")
try:
    node=shutil.which("node.exe") or shutil.which("node")
    check("node_available",node is not None)
    der64=subprocess.check_output([node,"-e","console.log(require('crypto').generateKeyPairSync('rsa',{modulusLength:2048}).publicKey.export({format:'der',type:'spki'}).toString('base64'))"],text=True).strip()
    der=base64.b64decode(der64)
    eid="".join(chr(97+int(c,16)) for c in hashlib.sha256(der).hexdigest()[:32])
    ev["id"]=eid
    check("native_host_not_preexisting",b.registration(eid) is None)
    b.provision(eid);provisioned=True
    check("exact_registry_allowlist",b.read(b.directory(eid)/"native-host.json")["allowed_origins"]==["chrome-extension://"+eid+"/"])
    bad=subprocess.run([str(b.directory(eid)/"Host.exe"),"chrome-extension://"+("a"*32)+"/"],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=5)
    check("wrong_origin_rejected",bad.returncode==2 and not bad.stdout)
    (fixture/"manifest.json").write_text(json.dumps({"manifest_version":3,"name":"Native Reload Acceptance "+profile,"version":"1.0.0","key":der64,"permissions":["nativeMessaging","storage"],"background":{"service_worker":"worker.js"}}),encoding="utf8")
    (fixture/"worker.js").write_text(b.render(eid,"build-v1"),encoding="utf8")
    p=subprocess.Popen([node,str(REPO/"src/browsers/edge-isolated.cjs"),"session",profile],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,encoding="utf8",creationflags=subprocess.CREATE_NO_WINDOW)
    threading.Thread(target=reader,daemon=True).start()
    check("isolated_session_ready",recv().get("ready"))
    check("isolated_developer_mode_enabled",cmd("prepare-development")["enabled"] is True)
    loaded=cmd("load",str(fixture));check("exact_loaded_id",loaded["id"]==eid)
    # Wait for a stable worker after initial installation/startup events.
    # Require distinct advancing heartbeats from one boot before injecting
    # invalid requests, rather than capturing a possibly transient startup.
    stable={}
    def stable_worker():
        s=b.status(eid)
        if not s.get("connected") or s.get("build")!="build-v1":return None
        if s.get("boot")!=stable.get("boot"):
            stable.update(boot=s["boot"],seen=s["seen"])
            return None
        return s if s["seen"]>=stable["seen"]+2 else None
    initial=until(stable_worker,40)
    ev["initial_boot"]=initial["boot"]
    check("native_connection_and_original_worker",initial["build"]=="build-v1")
    # Expired request and wrong worker must never trigger reload.
    channel=b.directory(eid)
    for label,boot,expiry in [("wrong_boot_refused",uuid.uuid4().hex,int(time.time())+30),("expired_request_refused",initial["boot"],int(time.time())-5)]:
        request={"type":"reload","nonce":uuid.uuid4().hex,"boot":boot,"build":"build-v2","expires":expiry}
        b.atomic(channel/"request.json",request)
        try:
            samples=[]
            deadline=time.monotonic()+2
            while time.monotonic()<deadline:
                status=b.status(eid)
                if status.get("connected"):samples.append(status)
                time.sleep(.2)
            ev[label+"_observations"]=[{k:s.get(k) for k in ("boot","build","ack","seen")} for s in samples]
            check(label,bool(samples) and all(s["boot"]==initial["boot"] and s["build"]=="build-v1" and s.get("ack")!=request["nonce"] for s in samples) and samples[-1]["seen"]>samples[0]["seen"])
        finally:
            # The test owns this exact request; do not strand it on failure.
            if (channel/"request.json").exists() and b.read(channel/"request.json")==request:
                (channel/"request.json").unlink()
    (fixture/"worker.js").write_text(b.render(eid,"build-v2"),encoding="utf8")
    check("new_build_not_running_before_reload",b.status(eid).get("build")=="build-v1")
    start=time.monotonic()
    result=b.reload(eid,"build-v2",40)
    ev["reload_seconds"]=round(time.monotonic()-start,3)
    check("same_version_new_worker_ack",result["runtime_verified"] and result["previous_build"]=="build-v1" and result["build"]=="build-v2")
    # Retirement must refuse an actually connected host, not merely rely
    # on the presence of a fresh status file.
    try:
        b.retire(eid)
    except RuntimeError as exc:
        check("active_host_retirement_refused","Stop the enrolled worker" in str(exc))
    else:
        raise RuntimeError("Active host retirement unexpectedly succeeded")
    check("retirement_refusal_preserves_registration",b.registration(eid)==str(channel/"native-host.json") and not (channel/"retiring.json").exists())
    # Simulate an agent process dying after publishing a real request.
    before=until(lambda: (lambda s:s if s.get("connected") and s.get("build")=="build-v2" else None)(b.status(eid)),10)
    (fixture/"worker.js").write_text(b.render(eid,"build-v3"),encoding="utf8")
    request={"type":"reload","nonce":uuid.uuid4().hex,"boot":before["boot"],"build":"build-v3","expires":int(time.time())+30}
    script=("import sys,time,json;from pathlib import Path;"
            "sys.path.insert(0,sys.argv[1]);import bridge as b;"
            "ctx=b.channel_lock(sys.argv[2]);ctx.__enter__();"
            "b.atomic(Path(sys.argv[3]),json.loads(sys.argv[4]));"
            "print('LOCKED',flush=True);time.sleep(60)")
    child=subprocess.Popen([sys.executable,"-u","-c",script,str(REPO/"src/extensionops"),eid,str(channel/"request.json"),json.dumps(request)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        check("child_published_reload_request",child.stdout.readline().strip()=="LOCKED")
        try:b.recover(eid)
        except RuntimeError as exc:check("concurrent_recovery_refused","busy" in str(exc))
        else:raise RuntimeError("Concurrent recovery unexpectedly acquired mutex")
    finally:
        child.kill();child.wait(timeout=10);child.stdout.close();child.stderr.close()
    observed=until(lambda: (lambda s:s if b.acknowledgement(eid,request,s) else None)(b.status(eid)),25)
    check("crashed_agent_request_executed",observed["build"]=="build-v3")
    receipt=b.recover(eid)
    check("crashed_agent_ack_reconciled",receipt["state"]=="acknowledged" and receipt["request"]==request and not (channel/"request.json").exists())
    check("recovery_idempotent",b.recover(eid)=={"state":"idle"})
    (fixture/"worker.js").write_text(b.render(eid,"build-v4"),encoding="utf8")
    again=b.reload(eid,"build-v4",30)
    check("subsequent_reload_after_crash",again["runtime_verified"] and again["previous_build"]=="build-v3")
    before_ui=until(lambda: (lambda s:s if s.get("connected") and s.get("build")=="build-v4" else None)(b.status(eid)),10)
    (fixture/"worker.js").write_text(b.render(eid,"build-v5"),encoding="utf8")
    ui_result=cmd("reload",eid)
    check("isolated_reload_worker_target_observed",ui_result.get("reload_observed") is True and ui_result.get("runtime_verified") is False)
    actual=until(lambda: (lambda s:s if s.get("connected") and s.get("build")=="build-v5" and s.get("boot")!=before_ui["boot"] else None)(b.status(eid)),15)
    check("isolated_reload_runtime_independently_verified",actual["build"]=="build-v5")
    check("manifest_version_unchanged",cmd("inspect",eid)["version"]=="1.0.0")
    check("fixture_removed",cmd("remove",eid,"--confirm-remove")["removed"])
    check("isolated_inventory_empty",cmd("list")==[])
    cmd("close")
    ev["passed"]=True
except Exception as e:ev["error"]=str(e)
finally:
    if p:
        try:p.stdin.close();ev["exit"]=p.wait(timeout=BROWSER_SHUTDOWN_TIMEOUT)
        except Exception as e:ev["browser_cleanup_error"]=str(e)
    if provisioned:
        try:
            until(lambda:not b.status(eid).get("connected"),12)
            if (b.directory(eid)/"request.json").exists():
                until(lambda:b.recover(eid)["state"]!="pending",35)
            b.retire(eid)
            ev["registration_removed"]=b.registration(eid) is None
        except Exception as e:ev["registration_cleanup_error"]=str(e)
    managed=root/"edge-extension-profiles"/profile
    lock=managed.with_name(profile+".lock")
    if p and p.poll() is not None and not lock.exists() and managed.is_dir():shutil.rmtree(managed)
    ev["profile_removed"]=not managed.exists()
    if not provisioned or ev.get("registration_removed"):
        shutil.rmtree(fixture)
    ev["fixture_removed"]=not fixture.exists()
    stop.set()
    ev["focus_samples"]=len(focus);ev["distinct_foreground_windows"]=len(set(focus))
    ev["foreground_transitions"]=sum(x!=y for x,y in zip(focus,focus[1:]))
    (REPO/"build").mkdir(exist_ok=True)
    if ev.get("registration_removed") and ev["profile_removed"] and ev["fixture_removed"]:
        shutil.rmtree(state)
    else:ev["retained_state"]=str(state)
    (REPO/"build"/"acceptance-evidence.json").write_text(json.dumps(ev,indent=2),encoding="utf8")
    print(json.dumps(ev),flush=True)
sys.exit(0 if ev["passed"] and ev.get("registration_removed") and ev["profile_removed"] and ev["fixture_removed"] else 1)
