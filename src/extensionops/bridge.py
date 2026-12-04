"""Per-extension native reload bridge. Local account only, no network or shell."""
import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import shutil
import sys
sys.dont_write_bytecode=True  # never write bytecode beside verified installed sources
import time
import uuid
import winreg
import stat
import release_route
release_route.require_admitted(Path(__file__).resolve().parents[2])
from channel_lock import channel_lock
import windows_paths as wp

SOURCE=Path(__file__).resolve().parent
ROOT=wp.lexical(Path(os.environ.get("EXTENSIONOPS_HOME",str(Path(os.environ["LOCALAPPDATA"])/"ExtensionOps"))).expanduser())
HOST_BINARY=wp.lexical(Path(os.environ.get("EXTENSIONOPS_HOST_BINARY",str(SOURCE.parent.parent/"build"/"Host.exe"))).expanduser())
CHANNELS=ROOT/"channels"
ID=re.compile(r"^[a-p]{32}$")
BUILD=re.compile(r"^[A-Za-z0-9._-]{1,128}$")
TOKEN=re.compile(r"^[a-f0-9]{32}$")
REG=r"Software\Microsoft\Edge\NativeMessagingHosts" + chr(92)
def require(value,msg):
    if not value:raise RuntimeError(msg)
def eid_ok(eid):
    require(isinstance(eid,str) and ID.fullmatch(eid),"Exact Chromium extension ID required")
    return eid
def name(eid):
    return "org.extensionops.dev_reload."+eid_ok(eid)
def safe_existing(p):
    return wp.existing(p)
def directory(eid):
    p=CHANNELS/eid_ok(eid)
    safe_existing(CHANNELS)
    if safe_existing(p):
        require(p.is_dir(),"Invalid channel directory")
        for name in ("config.json","native-host.json","Host.exe","status.json","request.json","connected.lock","retiring.json","last-request.json","command.lock","application-request.json","application-receipt.json"):
            safe_existing(p/name)
    return p
def managed_deployment(eid):
    """Detect repo-managed deployments in this enrollment's state root."""
    root=ROOT/"deployments"
    if not safe_existing(root):return None
    require(root.is_dir(),"Invalid deployment root")
    matches=[]
    for dest in root.iterdir():
        require(safe_existing(dest),"Invalid deployment entry")
        if not dest.is_dir():continue
        import ownership
        pair=ownership.record(dest)
        if pair is not None:
            record,workspace=pair
            if record["identity"]["id"]==eid:matches.append(workspace)
            continue
        identity=dest/"identity.json"
        if not safe_existing(identity):continue
        obj=read(identity)
        require(isinstance(obj,dict) and ID.fullmatch(obj.get("id","")),"Invalid deployment identity")
        if obj["id"]==eid:matches.append(dest)
    require(len(matches)<=1,"Ambiguous managed extension identity")
    return matches[0] if matches else None
def no_unreconciled_request(eid):
    import lifecycle
    require(lifecycle.load(eid) is None,"Lifecycle recovery required")
    p=directory(eid)
    require(not (p/"command.lock").exists(),"Legacy command lock present; reconcile manually")
    require(not (p/"retiring.json").exists(),"Interrupted retirement; inspect before continuing")
    require(not (p/"request.json").exists(),"Unreconciled prior request; run bridge recover or deploy recover")
    require(not (p/"application-request.json").exists(),"Application maintenance request retained; reconcile before ordinary operation")
def atomic(p,obj):
    safe_existing(p)
    require(safe_existing(p.parent) and p.parent.is_dir(),"Missing metadata directory")
    tmp=p.with_name(p.name+"."+uuid.uuid4().hex+".tmp")
    try:
        with tmp.open("x",encoding="utf8") as f:
            json.dump(obj,f,separators=(",",":"));f.flush();os.fsync(f.fileno())
        for i in range(10):
            try:os.replace(tmp,p);return
            except PermissionError:
                if i==9:raise
                time.sleep(.05)
    finally:tmp.unlink(missing_ok=True)
def read(p):
    if not safe_existing(p):raise FileNotFoundError(str(p))
    require(p.is_file(),"Metadata must be a regular file")
    return json.loads(p.read_text(encoding="utf8"))
def registration(eid):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,REG+name(eid)) as k:
            return winreg.QueryValueEx(k,None)[0]
    except FileNotFoundError:return None
def provision(eid):
    import lifecycle
    with channel_lock(eid):
        return lifecycle.provision(eid)
def enrolled(eid):
    p=directory(eid)
    require(registration(eid)==str(p/"native-host.json"),"Not enrolled in exact native host")
    require(read(p/"config.json")=={"extension_id":eid},"Channel identity mismatch")
    expected={"name":name(eid),"description":"Local development self-reload only","path":str(p/"Host.exe"),"type":"stdio","allowed_origins":["chrome-extension://"+eid+"/"]}
    require(read(p/"native-host.json")==expected,"Native host manifest mismatch")
    return p
def status(eid):
    return status_at(enrolled(eid),eid)

def status_at(p,eid):
    """Observe a previously validated channel (including migration endpoints)."""
    try:s=read(p/"status.json")
    except (OSError,ValueError):return {"id":eid,"connected":False}
    if not isinstance(s,dict):return {"id":eid,"connected":False}
    now=int(time.time())
    fresh=s.get("extension_id")==eid and isinstance(s.get("seen"),int) and 0<=now-s["seen"]<=3
    if fresh:
        # A live process holds connected.lock with FileShare.None. Do not
        # treat a recently terminated host's status file as connected.
        try:fresh=lease_busy(p)
        except OSError:fresh=False
    return dict(s,connected=fresh)
def valid_request(req):
    return (isinstance(req,dict) and set(req)=={"type","nonce","boot","build","expires"}
            and req.get("type")=="reload"
            and isinstance(req.get("nonce"),str) and TOKEN.fullmatch(req["nonce"])
            and isinstance(req.get("boot"),str) and TOKEN.fullmatch(req["boot"])
            and isinstance(req.get("build"),str) and BUILD.fullmatch(req["build"])
            and type(req.get("expires")) is int)
def acknowledgement(eid,req,s):
    return (s.get("connected") is True and s.get("extension_id")==eid
            and isinstance(s.get("boot"),str) and TOKEN.fullmatch(s["boot"])
            and s["boot"]!=req["boot"] and s.get("ack")==req["nonce"] and s.get("build")==req["build"])
def finish_request(p,req,outcome,observed):
    # Preserve the exact observed outcome before removing the request.
    # A crash between the two operations is recoverable by repeating the
    # observation, not by replaying the command.
    require(read(p/"request.json")==req,"Reload request changed unexpectedly")
    receipt={"state":outcome,"request":req,"observed":observed,"reconciled_at":int(time.time())}
    atomic(p/"last-request.json",receipt)
    require(read(p/"request.json")==req,"Reload request changed unexpectedly")
    (p/"request.json").unlink()
    return receipt
def recorded_receipt(p,eid,req):
    """Resume the unlink after a crash, preserving an already recorded outcome."""
    path=p/"last-request.json"
    if not safe_existing(path):return None
    receipt=read(path)
    require(isinstance(receipt,dict),"Invalid prior receipt")
    if receipt.get("request")!=req:return None
    observed=receipt.get("observed")
    stamp=receipt.get("reconciled_at")
    require(isinstance(observed,dict) and type(stamp) is int,"Invalid matching receipt")
    state=receipt.get("state")
    require((state=="acknowledged" and acknowledgement(eid,req,observed)) or
            (state=="expired_uncertain" and stamp>req["expires"] and not acknowledgement(eid,req,observed)),
            "Invalid matching receipt outcome")
    require(read(p/"request.json")==req,"Reload request changed unexpectedly")
    (p/"request.json").unlink()
    return receipt

def _reconcile_locked(eid):
    """Caller holds the identity mutex. Never sends a new request."""
    import lifecycle
    require(lifecycle.load(eid) is None,"Lifecycle recovery required")
    p=enrolled(eid)
    require(not (p/"command.lock").exists(),"Legacy command lock present; reconcile manually")
    require(not (p/"retiring.json").exists(),"Interrupted retirement; inspect before continuing")
    if not (p/"request.json").exists():return {"state":"idle"}
    req=read(p/"request.json")
    require(valid_request(req),"Invalid prior request; preserve for inspection")
    receipt=recorded_receipt(p,eid,req)
    if receipt is not None:return receipt
    observed=status(eid)
    if acknowledgement(eid,req,observed):
        return finish_request(p,req,"acknowledged",observed)
    if int(time.time())>req["expires"]:
        return finish_request(p,req,"expired_uncertain",observed)
    return {"state":"pending","expires":req["expires"],"request":req}
def recover(eid):
    with channel_lock(eid):
        return _reconcile_locked(eid)
def reload(eid,build,timeout=30):
    with channel_lock(eid):
        require(managed_deployment(eid) is None,"Managed deployment: use deploy reload, deploy activate or deploy recover")
        return _reload_locked(eid,build,timeout)
def wait_for_worker(eid,timeout):
    deadline=time.monotonic()+timeout
    while True:
        observed=status(eid)
        if (observed.get("connected") is True and observed.get("extension_id")==eid
                and isinstance(observed.get("boot"),str) and TOKEN.fullmatch(observed["boot"])
                and isinstance(observed.get("build"),str) and BUILD.fullmatch(observed["build"])):
            return observed
        if time.monotonic()>=deadline:
            raise RuntimeError("Extension worker is not connected")
        time.sleep(.1)
def _reload_locked(eid,build,timeout=30,*,expected_current_build=None):
    """Caller holds the identity mutex, including across a managed transaction."""
    require(isinstance(build,str) and BUILD.fullmatch(build),"Expected embedded build marker required")
    require(5<=timeout<=90,"Timeout must be 5..90 seconds")
    p=enrolled(eid)
    no_unreconciled_request(eid)
    # Status snapshots can briefly be unavailable during native-host startup
    # or atomic heartbeat replacement. Retry observation only, not dispatch.
    before=wait_for_worker(eid,min(3,timeout))
    if expected_current_build is not None:
        require(before["build"]==expected_current_build,"Current worker build changed before reload dispatch")
    nonce=uuid.uuid4().hex
    deadline=time.monotonic()+timeout
    req={"type":"reload","nonce":nonce,"boot":before["boot"],"build":build,"expires":int(time.time())+timeout}
    atomic(p/"request.json",req)
    def success(s):
        finish_request(p,req,"acknowledged",s)
        return {"id":eid,"runtime_verified":True,"build":build,"previous_build":before["build"],"new_worker":True,"nonce":nonce}
    while time.monotonic()<deadline:
        s=status(eid)
        if acknowledgement(eid,req,s):return success(s)
        time.sleep(.25)
    # The native host accepts requests through the inclusive expiry second.
    # Wait briefly for that window to close before reconciling a normal timeout.
    grace=time.monotonic()+1.5
    while int(time.time())<=req["expires"] and time.monotonic()<grace:
        time.sleep(.1)
    s=status(eid)
    if acknowledgement(eid,req,s):return success(s)
    if int(time.time())>req["expires"]:
        finish_request(p,req,"expired_uncertain",s)
    # On crashes or unexpected exceptions the request stays durable.
    raise RuntimeError("Reload outcome uncertain: expected fresh worker/build/nonce not observed; reconcile status before retry")
def probe_sharing_violation(path):
    """Use the native Windows error code, not the CRT's ambiguous EACCES."""
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    create=kernel.CreateFileW
    create.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,ctypes.c_void_p,
                     wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    create.restype=wintypes.HANDLE
    close=kernel.CloseHandle
    close.argtypes=[wintypes.HANDLE]
    close.restype=wintypes.BOOL
    handle=create(str(path),0x80000000,7,None,3,0x00200000,None)
    if handle==ctypes.c_void_p(-1).value:
        error=ctypes.get_last_error()
        if error==32:return True
        if error in (2,3):return False
        raise ctypes.WinError(error)
    if not close(handle):raise ctypes.WinError(ctypes.get_last_error())
    return False
def lease_busy(p):
    lock=p/"connected.lock"
    if not safe_existing(lock):return False
    return probe_sharing_violation(lock)
def retire(eid):
    import lifecycle
    import ownership
    with channel_lock(eid):
        dest=managed_deployment(eid)
        if dest is not None:
            pair=ownership.record(ROOT/"deployments"/dest.name)
            require(pair is None or pair[0]["phase"]=="ready","Pending adoption; coordinated migration recovery required")
            require(not wp.existing(dest/"transaction.json"),"Pending deployment; recover before retirement")
        return lifecycle.retire(eid)
def recover_lifecycle(eid):
    import lifecycle
    with channel_lock(eid):
        return lifecycle.recover(eid)
def render(eid,build):
    require(BUILD.fullmatch(build),"Invalid build marker")
    return (SOURCE/"dev-reload.js").read_text(encoding="utf8").replace("__HOST__",name(eid)).replace("__BUILD__",build)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    sp=p.add_subparsers(dest="action",required=True)
    for action in ("provision","status","reload","recover","recover-lifecycle","retire","render"):
        s=sp.add_parser(action);s.add_argument("--id",required=True)
        if action in ("reload","render"):s.add_argument("--build",required=True)
        if action=="reload":s.add_argument("--timeout",type=int,default=30)
        if action in ("provision","retire","recover-lifecycle"):s.add_argument("--confirm",action="store_true",required=True)
    a=p.parse_args()
    try:
        if a.action=="render":print(render(a.id,a.build));return 0
        if a.action=="provision":r=provision(a.id)
        elif a.action=="status":r=status(a.id)
        elif a.action=="reload":r=reload(a.id,a.build,a.timeout)
        elif a.action=="recover":r=recover(a.id)
        elif a.action=="recover-lifecycle":r=recover_lifecycle(a.id)
        else:r=retire(a.id)
        ok=r.get("state")!="pending"
        print(json.dumps({"ok":ok,"result":r}),flush=True);return 0 if ok else 1
    except Exception as e:
        print(json.dumps({"ok":False,"error":str(e)}),flush=True);return 1
if __name__=="__main__":sys.exit(main())
