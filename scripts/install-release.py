"""Explicit, side-by-side source release installation. No browser or registry access."""
import argparse
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import msvcrt
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
# Installed payloads are receipt-verified. Never write bytecode beside them,
# even when this installer is invoked without -B (it imports payload modules).
sys.dont_write_bytecode=True
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"src/extensionops"))
import windows_paths as wp
spec=importlib.util.spec_from_file_location("release_policy",ROOT/"scripts/package-release.py")
policy=importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)
lease_spec=importlib.util.spec_from_file_location("execution_leases",ROOT/"scripts/execution-leases.py")
leases=importlib.util.module_from_spec(lease_spec)
lease_spec.loader.exec_module(leases)
VERSION=re.compile(r"\d+\.\d+\.\d+(?:-[a-z0-9]+(?:\.[a-z0-9]+)*)?")
HEX=re.compile(r"[a-f0-9]{64}")
MARKER={"schema":1,"kind":"ExtensionOps side-by-side installation"}
OLD_SHARED_MARKER=dict(MARKER,schema=2)
ADOPTION_SHARED_MARKER=dict(MARKER,schema=3)
SHARED_MARKER=dict(MARKER,schema=4)
CONTRACT_PATH="src/extensionops/state-contract.json"
OLD_CONTRACT={"schema":1,"protocol":"extensionops-runtime-state"}
ADOPTION_CONTRACT=dict(OLD_CONTRACT,schema=2)
CONTRACT=dict(OLD_CONTRACT,schema=3)

def require(v,msg):
    if not v:raise RuntimeError(msg)
def version(v):
    require(isinstance(v,str) and VERSION.fullmatch(v) and len(v)<=64,"Invalid release version")
    return v
def sha(data):return hashlib.sha256(data).hexdigest()
def read(p):
    require(wp.existing(p) and p.is_file(),"Missing metadata: "+p.name)
    return json.loads(p.read_text(encoding="utf8"))
def atomic(p,obj):
    wp.existing(p)
    tmp=p.with_name(p.name+"."+uuid.uuid4().hex+".tmp")
    try:
        with tmp.open("x",encoding="utf8") as f:
            json.dump(obj,f,sort_keys=True)
            f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:tmp.unlink(missing_ok=True)

LAUNCHER=ROOT/"scripts/root-launcher.py"

LAUNCHER_HEADER=b'"""Stable ExtensionOps command for this installation root.'

def publish_launcher(root):
    """Install or refresh ROOT/extensionops.py, the stable version-independent
    command that runs the active release's installer (scripts/root-launcher.py).

    Called after install/activate have committed, so it never fails them: the
    outcome is reported instead. A file that is not a generated launcher is
    left alone."""
    target=root/"extensionops.py"
    try:
        wp.existing(target)
        data=LAUNCHER.read_bytes()
        if target.exists():
            require(target.is_file(),"Unexpected root command entry")
            current=target.read_bytes()
            if current==data:return {"command":str(target)}
            require(current.startswith(LAUNCHER_HEADER),"Existing file is not a generated launcher; left unchanged")
        tmp=target.with_name(target.name+"."+uuid.uuid4().hex+".tmp")
        try:
            with tmp.open("xb") as f:
                f.write(data);f.flush();os.fsync(f.fileno())
            os.replace(tmp,target)
        finally:tmp.unlink(missing_ok=True)
        return {"command":str(target)}
    except (OSError,RuntimeError) as exc:
        return {"command":None,"command_error":str(target)+": "+str(exc)}

def mode(root):
    marker=read(root/"installation.json")
    require(marker in (MARKER,OLD_SHARED_MARKER,ADOPTION_SHARED_MARKER,SHARED_MARKER) and type(marker.get("schema")) is int,"Installation ownership mismatch")
    return "per_version" if marker==MARKER else "shared"

def state_contract(root):
    marker=read(root/"installation.json")
    return {2:OLD_CONTRACT,3:ADOPTION_CONTRACT,4:CONTRACT}[marker["schema"]]

def runtime_state(root,v):
    return root/"runtime" if mode(root)=="shared" else root/"state"/version(v)

def compatible(root,v):
    receipt=verify(root,v)
    contract_compatible(root,v,receipt)
    return receipt

def contract_compatible(root,v,receipt):
    """Requires a payload already verified against this receipt."""
    if mode(root)=="shared":
        require(CONTRACT_PATH in receipt["files"] and read(release_dir(root,v)/CONTRACT_PATH)==state_contract(root),
                "Release lacks compatible runtime state contract")

def adoption_quiescent(state,message="Pending installed adoption; use explicit adoption phases"):
    migration_root=state/"migrations"
    if not wp.existing(migration_root):return
    require(migration_root.is_dir(),"Invalid migration directory")
    for folder in migration_root.iterdir():
        require(wp.existing(folder) and folder.is_dir() and re.fullmatch(r"[a-p]{32}",folder.name),
                "Invalid migration directory")
        plan=folder/"adoption-plan.json"
        if not wp.existing(plan):
            require(wp.existing(folder/"guard.json"),"Unbound migration directory retained")
            continue
        require(read(plan).get("phase") in ("adopted","aborted"),message)

def shared_quiescent(root):
    if mode(root)!="shared":return
    state=root/"runtime"
    # Domain ownership may already be ready (or a guard released) before
    # the outer adoption plan commits. Retain the selected code until both
    # layers agree that the operation has completed.
    adoption_quiescent(state,"Pending migration recovery; keep current release")
    # A preparing provisioning journal may require the original compiler output.
    # Do not switch code while a recorded domain operation needs reconciliation.
    def entries(directory):
        if not wp.existing(directory):return []
        require(directory.is_dir(),"Invalid runtime state directory")
        result=list(directory.iterdir())
        for entry in result:require(wp.existing(entry),"Runtime state changed during inspection")
        return result
    require(not entries(state/"lifecycle"),"Pending lifecycle recovery; keep current release")
    for channel in entries(state/"channels"):
        require(channel.is_dir(),"Invalid channel state")
        for name in ("request.json","retiring.json","command.lock","application-request.json"):
            require(not wp.existing(channel/name),"Pending native operation; keep current release")
    for deployment in entries(state/"deployments"):
        require(deployment.is_dir(),"Invalid deployment state")
        import ownership
        deployment=ownership.resolve(deployment)
        for name in ("transaction.json","previous"):
            require(not wp.existing(deployment/name),"Pending deployment recovery; keep current release")
    # Pending legacy barriers must remain on the selected migration code.
    # A completed adoption retains its barrier as part of workspace ownership.
    import ownership
    import legacy_guard
    for migration in entries(state/"migrations"):
        require(migration.is_dir() and re.fullmatch(r"[a-p]{32}",migration.name),"Invalid migration identity")
        journal=read(migration/"guard.json")
        binding=journal.get("binding",{})
        require(binding.get("eid")==migration.name and isinstance(binding.get("label"),str),"Invalid migration binding")
        guard=legacy_guard.Guard(binding["legacy_root"],binding["label"],migration.name,migration/"guard.json")
        j=guard.load()
        plan=migration/"adoption-plan.json"
        if wp.existing(plan):
            # Terminal outer phases must agree with the inner durable state.
            phase=read(plan).get("phase")
            if phase=="aborted":
                require(j["phase"]=="released" and not wp.existing(state/"channels"/migration.name)
                        and not wp.existing(state/"deployments"/binding["label"]),
                        "Aborted adoption retains receiving state or guard")
                import lifecycle
                require(lifecycle.registry_state(migration.name,state/"channels"/migration.name)=="absent",
                        "Aborted adoption retains receiving registration")
            else:
                require(phase=="adopted" and j["phase"]=="frozen","Adopted plan and guard disagree")
        if j["phase"]=="released":
            require(not any(wp.existing(p) for p in guard.locks),"Released legacy guard reappeared")
            continue
        pair=ownership.record(state/"deployments"/binding["label"])
        require(pair is not None and pair[0]["phase"]=="ready" and pair[0].get("guard")==guard.reference(),"Pending migration recovery; keep current release")
    require(not any(p.name.endswith(".lock") for p in entries(state/"edge-extension-profiles")),
            "Retained browser lease; reconcile before version selection")

def initialize(root,shared=False):
    wp.existing(root)
    if not root.exists():wp.mkdir(root)
    require(root.is_dir(),"Invalid installation directory")
    marker=root/"installation.json"
    if not wp.existing(marker):
        require(not any(root.iterdir()),"Existing installation directory is not owned")
        # Exclusive marker creation; no overwriting a competing initializer.
        with marker.open("x",encoding="utf8") as f:
            json.dump(SHARED_MARKER if shared else MARKER,f);f.flush();os.fsync(f.fileno())
    require(not shared or mode(root)=="shared","Existing per-version installation; choose a fresh shared-state root")
    require(not shared or read(marker)==SHARED_MARKER,"Existing older shared-state contract root; explicit migration required")
    mode(root)
    return root

@contextmanager
def locked(root):
    mode(root)
    lock=root/"installation.lock"
    wp.existing(lock)
    with lock.open("a+b") as f:
        if f.seek(0,os.SEEK_END)==0:f.write(b"\0");f.flush()
        f.seek(0)
        try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        except OSError as e:raise RuntimeError("Installation in use") from e
        try:yield
        finally:
            f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)

def current(root):
    p=root/"active.json"
    if not wp.existing(p):return {"generation":0,"version":None}
    obj=read(p)
    require(isinstance(obj,dict) and set(obj)=={"generation","version"} and type(obj["generation"]) is int and obj["generation"]>=0,"Invalid active pointer")
    if obj["version"] is not None:version(obj["version"])
    return obj

def archive_files(archive,expected):
    require(isinstance(expected,str) and HEX.fullmatch(expected),"Trusted SHA-256 required")
    require(wp.existing(archive) and archive.is_file() and archive.stat().st_size<=16*1024*1024,"Invalid source archive")
    data=archive.read_bytes()
    require(sha(data)==expected,"Archive checksum mismatch")
    import io
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        entries=z.infolist()
        require(1<len(entries)<=1000 and sum(x.file_size for x in entries)<=16*1024*1024,"Archive size limit")
        manifests=[x for x in entries if re.fullmatch(r"ExtensionOps-[^/]+/RELEASE-MANIFEST\.json",x.filename)]
        require(len(manifests)==1,"Missing or ambiguous release manifest")
        m=json.loads(z.read(manifests[0]))
        require(isinstance(m,dict) and set(m)=={"version","commit","files"} and isinstance(m["commit"],str) and re.fullmatch(r"[a-f0-9]{40}",m["commit"]),"Invalid release manifest")
        v=version(m["version"])
        prefix="ExtensionOps-"+v+"/"
        require(manifests[0].filename==prefix+"RELEASE-MANIFEST.json","Archive identity mismatch")
        files=m["files"]
        require(isinstance(files,dict) and {"extensionops.py","src/native-host/Host.cs","src/extensionops/bridge.py","scripts/package-release.py"}<=set(files),"Incomplete release")
        names=set()
        out={}
        for item in entries:
            require(item.filename.startswith(prefix) and not item.is_dir() and item.create_system==3 and stat.S_ISREG(item.external_attr>>16),"Nonregular archive entry")
            name=item.filename[len(prefix):]
            parts=name.split("/")
            require(all(parts) and name==PurePosixPath(name).as_posix() and name.casefold() not in names,"Ambiguous archive entry")
            names.add(name.casefold())
            # Validate all path components with the same Windows rules.
            wp.lexical(Path("C:/ExtensionOps-release")/Path(name))
            raw=z.read(item)
            if name!="RELEASE-MANIFEST.json":
                require(policy.allowed(name) and name in files and HEX.fullmatch(files[name]) and sha(raw)==files[name],"Unapproved or modified archive file: "+name)
            out[name]=raw
        require(set(out)==set(files)|{"RELEASE-MANIFEST.json"},"Archive contents mismatch")
        return m,out

def release_dir(root,v):
    return root/"releases"/version(v)
def verify(root,v):
    return verify_payload(release_dir(root,v),v)

def receipt(p,v):
    require(wp.existing(p) and p.is_dir(),"Release not installed")
    r=read(p/"installed.json")
    require(isinstance(r,dict) and set(r)=={"version","archive_sha256","commit","files"} and r["version"]==v and HEX.fullmatch(r["archive_sha256"]) and re.fullmatch(r"[a-f0-9]{40}",r["commit"]),"Invalid installation receipt")
    files=r["files"]
    require(isinstance(files,dict) and "build/Host.exe" in files and "RELEASE-MANIFEST.json" in files
            and all(isinstance(n,str) and isinstance(h,str) and HEX.fullmatch(h) for n,h in files.items()),"Invalid release receipt")
    return r

def payload_inventory(p,files):
    """Exact comparison of every payload file with the installation receipt.

    Content differences are reported, not raised. Unsafe or unreadable
    structure raises: os.walk's default silently skips unreadable folders.
    """
    def failed(exc):raise exc
    unexpected,modified,seen=[],[],set()
    for parent,dirs,names in os.walk(p,followlinks=False,onerror=failed):
        for n in dirs+names:wp.existing(Path(parent)/n)
        for n in names:
            f=Path(parent)/n
            rel=f.relative_to(p).as_posix()
            if rel=="installed.json":continue
            if rel not in files:unexpected.append(rel);continue
            seen.add(rel)
            if sha(f.read_bytes())!=files[rel]:modified.append(rel)
    return {"unexpected":sorted(unexpected),"modified":sorted(modified),"missing":sorted(set(files)-seen)}

def verify_payload(p,v):
    r=receipt(p,v)
    found=payload_inventory(p,r["files"])
    damaged=found["unexpected"]+found["modified"]
    require(not damaged,"Release file mismatch: "+(damaged[0] if damaged else "")+"; inspect status, then use repair")
    require(not found["missing"],"Missing release files: "+(found["missing"][0] if found["missing"] else "")+"; use repair with the verified archive")
    return r

def integrity(root,v):
    """Bounded per-release observation for status; never raises for one release."""
    p=release_dir(root,v)
    try:
        r=receipt(p,v)
        found=payload_inventory(p,r["files"])
    except (OSError,ValueError,RuntimeError,RecursionError) as exc:
        return {"state":"unverifiable","error":str(exc)[:300]}
    if any(found.values()):
        return {"state":"mismatch","counts":{k:len(x) for k,x in found.items()},**{k:x[:20] for k,x in found.items()}}
    return {"state":"verified"}

def ancestors(names):
    out={PurePosixPath(".")}
    for n in names:out.update(PurePosixPath(n).parents)
    return out

def incomplete_repairs(root,v,commit):
    """Find unclosed repair intents; historical records are never rewritten.

    A verified continuation establishes payload verification, not the exact
    steps taken by an interrupted repair. Ignore other versions/commits and
    unreadable or malformed records rather than certify their history.
    """
    store=root/"quarantine"
    if not wp.existing(store):return {}
    require(store.is_dir(),"Invalid quarantine directory")
    pending={};closed=[]
    for entry in sorted(store.iterdir()):
        if not re.fullmatch(re.escape(v)+r"-[a-f0-9]{32}",entry.name):continue
        path=entry/"repair.json"
        if not wp.existing(path):continue
        try:
            raw=path.read_bytes();record=json.loads(raw)
        except (OSError,ValueError,RecursionError):continue
        if not (isinstance(record,dict) and type(record.get("schema")) is int and record["schema"]==1
                and record.get("version")==v and record.get("commit")==commit):continue
        if record.get("phase")=="repairing":pending[entry.name]=sha(raw)
        elif record.get("phase")=="verified":
            links=record.get("continues",[]);digests=record.get("continues_sha256")
            if isinstance(links,list) and all(isinstance(n,str) for n in links):
                # Legacy completed records have names but no intent digests.
                if "continues_sha256" not in record:closed.extend((n,None) for n in links)
                elif isinstance(digests,dict):closed.extend((n,digests.get(n)) for n in links if isinstance(digests.get(n),str))
    for name,digest in closed:
        if name in pending and (digest is None or pending[name]==digest):del pending[name]
    return pending

def repair(root,v,archive=None,expected=None):
    """Restore an installed payload to its exact receipt, retaining evidence.

    Unreceipted files are moved (never deleted) into root/quarantine.
    Modified or missing archive files are restored only from the archive
    whose digest equals the receipt. The compiled native host cannot be
    reproduced byte-for-byte; a damaged host requires a new release version.
    Idempotent: an interrupted repair is completed by running it again.
    """
    require_idle(root)
    p=release_dir(root,version(v))
    r=receipt(p,v)
    found=payload_inventory(p,r["files"])
    damaged=found["modified"]+found["missing"]
    restore={}
    if damaged:
        require("build/Host.exe" not in damaged,"Compiled native host differs or is missing; install a new release version instead")
        require(archive is not None and expected is not None,"Modified or missing release files require --archive with the receipted --sha256: "+damaged[0])
        require(expected==r["archive_sha256"],"Archive digest differs from the installation receipt")
        m,files=archive_files(archive,expected)
        require(m["version"]==v and m["commit"]==r["commit"],"Archive identity differs from the installation receipt")
        for rel in damaged:
            require(rel in files and sha(files[rel])==r["files"][rel],"Archive lacks receipted file: "+rel)
            restore[rel]=files[rel]
    if not found["unexpected"] and not damaged:
        verified=verify_payload(p,v)
        require(verified==r,"Installation receipt changed during verification")
        prior=incomplete_repairs(root,v,r["commit"])
        result={"state":"verified","version":v,"changed":False}
        if prior:
            # This invocation observed verification, not any historical move.
            # Publish a separate continuation; preserve the old intent bytes.
            quarantine=wp.mkdir(root/"quarantine"/(v+"-"+uuid.uuid4().hex))
            record={"schema":1,"version":v,"commit":r["commit"],"phase":"verified",
                    "unexpected":[],"modified":[],"missing":[],"planned_moves":[],
                    "moved":[],"restored":[],"removed_empty_directories":[],
                    "continues":list(prior),"continues_sha256":prior,
                    "observed":"payload_verified_against_receipt",
                    "receipt":verified}
            atomic(quarantine/"repair.json",record)
            result.update(continues=list(prior),quarantine=str(quarantine))
        return result
    store=wp.mkdir(root/"quarantine")
    prior=incomplete_repairs(root,v,r["commit"])
    earlier=list(prior)
    quarantine=wp.mkdir(store/(v+"-"+uuid.uuid4().hex))
    planned=[{"path":rel,"sha256":sha((p/Path(rel)).read_bytes())} for rel in found["unexpected"]+found["modified"]]
    record={"schema":1,"version":v,"commit":r["commit"],"phase":"repairing",**found,
            "planned_moves":planned,"continues":earlier,"continues_sha256":prior}
    atomic(quarantine/"repair.json",record)
    moved=[]
    for item in planned:
        rel=item["path"];source=p/Path(rel);target=quarantine/"payload"/Path(rel)
        require(wp.existing(source) and source.is_file() and sha(source.read_bytes())==item["sha256"],"Release changed during repair: "+rel)
        wp.mkdir(target.parent)
        source.rename(target)
        moved.append(item)
    for rel,data in sorted(restore.items()):
        target=p/Path(rel);wp.mkdir(target.parent)
        tmp=target.with_name(target.name+"."+uuid.uuid4().hex+".tmp")
        try:
            with tmp.open("xb") as f:
                f.write(data);f.flush();os.fsync(f.fileno())
            os.replace(tmp,target)
        finally:tmp.unlink(missing_ok=True)
    # Remove only directories this repair emptied (ancestors of moved files)
    # that no receipted file requires; record each removal.
    required=ancestors(r["files"])
    candidates=sorted({a for item in moved for a in PurePosixPath(item["path"]).parents if a not in required},
                      key=lambda x:len(x.parts),reverse=True)
    removed=[]
    for folder in candidates:
        path=p/Path(folder.as_posix())
        if wp.existing(path) and path.is_dir() and not any(path.iterdir()):
            path.rmdir();removed.append(folder.as_posix())
    verify_payload(p,v)
    record.update(phase="verified",moved=moved,restored=sorted(restore),removed_empty_directories=removed)
    atomic(quarantine/"repair.json",record)
    return {"state":"repaired","version":v,"quarantine":str(quarantine),"moved":[x["path"] for x in moved],
            "restored":sorted(restore),"removed_empty_directories":removed,"continues":earlier}

def install(root,archive,expected):
    require_idle(root)
    m,files=archive_files(archive,expected)
    if mode(root)=="shared":
        require(CONTRACT_PATH in files and json.loads(files[CONTRACT_PATH])==state_contract(root),
                "Release lacks compatible runtime state contract")
    v=m["version"];dest=release_dir(root,v)
    wp.mkdir(dest.parent)
    require(not wp.existing(dest),"Version already installed; do not overwrite")
    work=dest.parent/(".staging-"+uuid.uuid4().hex)
    wp.mkdir(work)
    try:
        for name,data in files.items():
            target=work/Path(name)
            wp.mkdir(target.parent)
            with target.open("xb") as f:f.write(data)
        build=wp.mkdir(work/"build")
        csc=Path(os.environ["WINDIR"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        # Windows component servicing legitimately hard-links this fixed OS
        # compiler. Do not apply the managed-data link-count rule to it.
        require(wp.existing(csc.parent) and csc.is_file() and not (csc.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT),"Windows C# compiler unavailable")
        subprocess.run([str(csc),"/nologo","/target:winexe","/optimize+","/reference:System.Web.Extensions.dll","/out:"+str(build/"Host.exe"),str(work/"src/native-host/Host.cs")],cwd=work,check=True,timeout=60,creationflags=subprocess.CREATE_NO_WINDOW,capture_output=True)
        hashes={name:sha(data) for name,data in files.items()}
        hashes["build/Host.exe"]=sha((build/"Host.exe").read_bytes())
        receipt={"version":v,"archive_sha256":expected,"commit":m["commit"],"files":hashes}
        atomic(work/"installed.json",receipt)
        verify_payload(work,v)
        work.rename(dest)
        return {"state":"installed","version":v,"active":current(root),**publish_launcher(root)}
    finally:
        if work.exists():shutil.rmtree(work)

def require_idle(root):
    require(not wp.existing(root/"running.json"),"Interrupted or active execution; reconcile before mutation")

def select(root,v,generation):
    require_idle(root)
    before=current(root)
    require(type(generation) is int and generation==before["generation"],"Active generation changed")
    if v is not None:compatible(root,v)
    if v!=before["version"]:shared_quiescent(root)
    after={"generation":generation+1,"version":v}
    atomic(root/"active.json",after)
    require(current(root)==after,"Active pointer readback failed")
    # Deactivation keeps the launcher, which then reports no active release.
    return after if v is None else dict(after,**publish_launcher(root))

def uninstall(root,v):
    require_idle(root)
    require(current(root)["version"]!=v,"Deactivate release first")
    verify(root,v)
    state=runtime_state(root,v)
    if wp.existing(state):
        require(state.is_dir(),"Invalid runtime state")
        if any(state.iterdir()):
            require(mode(root)=="shared","Release has retained runtime state; retire separately")
            # Keep a verified active compatible release and all shared state.
            active=current(root)["version"]
            require(active is not None,"Shared runtime retained; select a compatible release before removal")
            compatible(root,active)
            shared_quiescent(root)
    # Reversible package removal: move verified payload to an owned archive.
    # Never recursively delete deployment/profile/channel state.
    retired=wp.mkdir(root/"retired")/(v+"-"+uuid.uuid4().hex)
    release_dir(root,v).rename(retired)
    return {"state":"uninstalled","version":v,"payload_retained":str(retired)}

def payload_env(payload,state):
    """Environment for a verified payload child: its state root, compiled host
    and the admission marker its entry points require (see release_route)."""
    return dict(os.environ,EXTENSIONOPS_HOME=str(state),EXTENSIONOPS_HOST_BINARY=str(payload/"build/Host.exe"),
                PYTHONDONTWRITEBYTECODE="1",EXTENSIONOPS_ADMITTED_RELEASE=str(payload))

def run(root,args):
    require(args and args[0] in ("bridge","stage","deploy","mcp","isolated","application","migration","adoption"),"Expected installed CLI command")
    def prepare():
        active=current(root)
        v=active["version"]
        require(v is not None,"No active release")
        compatible(root,v)
        payload=release_dir(root,v)
        state=wp.mkdir(runtime_state(root,v))
        if args[0]=="adoption":
            require(read(root/"installation.json")==SHARED_MARKER,"Adoption requires shared-state contract 3")
        else:
            adoption_quiescent(state)
        env=payload_env(payload,state)
        return (payload,env),{"version":v,"generation":active["generation"],"command":args[0]}
    # Ctrl+C reaches every process attached to the console. If this launcher
    # raised KeyboardInterrupt mid-run, its lease would be retained as
    # uncertain and every later installed command would require reconcile.
    # Record it instead: before dispatch it cancels the command; afterwards
    # the child (which received it too) decides, and the lease is released.
    with deferred_interrupts() as interrupts:
        return dispatch(root,args,prepare,interrupts)

class Interrupts:
    """Records Ctrl+C instead of unwinding through lease bookkeeping."""
    seen=False
    def __call__(self,*_):self.seen=True

@contextmanager
def deferred_interrupts():
    import signal,threading
    interrupts=Interrupts()
    if threading.current_thread() is not threading.main_thread():
        yield interrupts;return
    previous=signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT,interrupts)
    try:yield interrupts
    finally:signal.signal(signal.SIGINT,previous if previous is not None else signal.SIG_DFL)

def dispatch(root,args,prepare,interrupts):
    with leases.execution(root,wp,locked,prepare,exclusive=args[0]=="adoption") as execution:
        if args[0]=="adoption":
            (payload,env),token=execution
            env["EXTENSIONOPS_ADOPTION_LEASE"]=token
        else:payload,env=execution
        if interrupts.seen:
            # Cancelled during admission: nothing was dispatched, so the lease
            # is released normally and the command does not run.
            print(json.dumps({"ok":False,"error":"Interrupted before the command started; nothing ran"}),flush=True)
            return 1
        result=subprocess.call([sys.executable,"-B",str(payload/"extensionops.py"),*args],cwd=payload,env=env)
        # Isolated browser failures can retain a child/profile lease; do not
        # clear the installation execution record on uncertain shutdown. A
        # failure that provably retained nothing (for example a usage error
        # before any profile lease) completes normally with its exit code.
        if args[0]=="isolated" and result!=0:
            try:
                rows=processes()
                retained=(uninspectable(rows)+payload_processes(rows,payload)
                          +isolated_retained(Path(env["EXTENSIONOPS_HOME"]),rows))
            except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
                retained=["inventory_unavailable:"+type(exc).__name__]
            if retained:
                raise RuntimeError("Isolated execution failed and retained "+", ".join(retained[:3])+"; inspect, then use reconcile")
        return result

def filetime_now():
    import time
    return int((time.time()+11644473600)*10_000_000)

RELEVANT_IMAGE=re.compile(r"(python[0-9.]*w?|pyw?|node|msedge)\.exe")

def uninspectable(rows):
    """Fail closed: a relevant process whose command line or creation time
    cannot be read (for example elevated or another user's) might be ours."""
    own=os.getpid()
    return ["process_unreadable:"+str(x["pid"]) for x in rows
            if x["pid"]!=own and RELEVANT_IMAGE.fullmatch(x["name"].casefold()) and (not x["command"].strip() or x["created"]<=0)]

def payload_processes(rows,payload):
    base=folded(payload)
    markers=(base+"\\extensionops.py",base+"\\src\\")
    own=os.getpid()
    return ["payload_process:"+str(x["pid"]) for x in rows if x["pid"]!=own and any(m in x["command"].casefold() for m in markers)]

def processes(timeout=30):
    """Bounded process inventory with creation times and command lines."""
    script=("[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
            "@(Get-CimInstance Win32_Process | ForEach-Object { [pscustomobject]@{pid=[int64]$_.ProcessId;"
            "created=$(if($_.CreationDate){$_.CreationDate.ToFileTimeUtc()}else{[int64]0});"
            "name=[string]$_.Name;command=[string]$_.CommandLine} }) | ConvertTo-Json -Compress -Depth 2")
    exe=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    import base64
    r=subprocess.run([str(exe),"-NoProfile","-NonInteractive","-EncodedCommand",base64.b64encode(script.encode("utf-16-le")).decode("ascii")],
                     capture_output=True,timeout=timeout,creationflags=subprocess.CREATE_NO_WINDOW)
    require(r.returncode==0,"Process inventory unavailable")
    rows=json.loads(r.stdout.decode("utf-8-sig"))
    require(isinstance(rows,list) and len(rows)>1 and all(isinstance(x,dict) and type(x.get("pid")) is int and type(x.get("created")) is int
            and isinstance(x.get("name"),str) and isinstance(x.get("command"),str) for x in rows),"Process inventory unavailable")
    return rows

def folded(path):
    return str(path).replace("/","\\").casefold()

def isolated_retained(state,rows):
    """Evidence that an isolated execution may still own a browser or profile lease."""
    profiles=state/"edge-extension-profiles"
    retained=[]
    if wp.existing(profiles):
        require(profiles.is_dir(),"Invalid isolated profile root")
        retained+=["profile_lease:"+e.name for e in profiles.iterdir() if e.name.endswith(".lock")]
    marker=folded(profiles)+"\\"
    retained+=["browser_process:"+str(x["pid"]) for x in rows if x["name"].casefold()=="msedge.exe" and marker in x["command"].casefold()]
    return retained

def reconcile(root,rows,observed_from):
    """Retire interrupted execution records only with positive evidence that
    neither the launcher nor any payload process or isolated browser survives.

    rows is a process inventory taken (outside the installation lock) starting
    at FILETIME observed_from. Records created after that instant are not
    covered by it and are refused. New runs cannot start while an uncertain
    record exists, so no process of a covered record can begin unobserved.
    Records are moved to root/reconciled with the observation, never deleted.
    Domain journals (deployment, channel, lifecycle, migration) are not
    changed; they keep their own explicit recovery commands.
    """
    records=leases.records(root,wp)
    if not records:return {"state":"idle","reconciled":[]}
    require(all(x["state"]!="malformed" for x in records),"Malformed execution record; inspect manually")
    active=[x for x in records if x["state"]=="active"]
    uncertain=[x for x in records if x["state"]=="uncertain"]
    if not uncertain:return {"state":"active","active_executions":len(active),"reconciled":[]}
    # A surviving orphan cannot be distinguished from a live sibling run's child.
    require(not active,"Active executions present; reconcile after they finish")
    require(all(x["created_filetime"]<observed_from for x in uncertain),"Execution record newer than the process inventory; retry")
    own=os.getpid()
    blockers=uninspectable(rows)
    for x in uncertain:
        r=x["record"]
        owner=[p for p in rows if p["pid"]==r["owner_pid"] and 0<p["created"]<=x["created_filetime"]]
        if owner:blockers.append("launcher_alive:"+str(r["owner_pid"]))
        blockers+=payload_processes(rows,release_dir(root,r["version"]))
        if r["command"]=="isolated":blockers+=isolated_retained(runtime_state(root,r["version"]),rows)
    require(not blockers,"Interrupted execution still has evidence of ownership: "+", ".join(sorted(set(blockers))[:5]))
    folder=wp.mkdir(root/"reconciled")
    done=[]
    for x in uncertain:
        token=x["record"]["token"]
        evidence={"schema":1,"record":x["record"],"observed_processes":len(rows),"observed_from":observed_from,"reconciled_by_pid":own}
        # A unique evidence name keeps a repeated reconcile convergent after
        # an interruption between writing evidence and moving the record.
        atomic_new(folder/(token+"."+uuid.uuid4().hex+".json"),evidence)
        os.replace(x["path"],folder/(token+".record"))
        done.append({"token":token,"command":x["record"]["command"],"version":x["record"]["version"]})
    directory=leases.marker(root)
    if not any(directory.iterdir()):directory.rmdir()
    return {"state":"reconciled","reconciled":done,"next":"Inspect domain state (doctor); deployment and channel journals keep their own recover commands"}

def atomic_new(p,obj):
    with p.open("x",encoding="utf8") as f:
        json.dump(obj,f,sort_keys=True);f.flush();os.fsync(f.fileno())

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,required=True)
    sp=p.add_subparsers(dest="action",required=True)
    sp.add_parser("status")
    a=sp.add_parser("doctor");a.add_argument("--all",action="store_true",required=True)
    a=sp.add_parser("install");a.add_argument("--archive",type=Path,required=True);a.add_argument("--sha256",required=True);a.add_argument("--shared-state",action="store_true")
    a=sp.add_parser("activate");a.add_argument("version");a.add_argument("--expect-generation",type=int,required=True)
    a=sp.add_parser("deactivate");a.add_argument("--expect-generation",type=int,required=True)
    a=sp.add_parser("uninstall");a.add_argument("version");a.add_argument("--confirm",action="store_true",required=True)
    a=sp.add_parser("repair");a.add_argument("version");a.add_argument("--archive",type=Path);a.add_argument("--sha256")
    sp.add_parser("reconcile")
    a=sp.add_parser("run");a.add_argument("args",nargs=argparse.REMAINDER)
    a=p.parse_args()
    try:
        root=wp.lexical(a.root)
        if a.action=="install":initialize(root,a.shared_state)
        if a.action=="run":return run(root,a.args)
        if a.action=="reconcile":
            # Slow process inventory outside the installation lock.
            observed_from=filetime_now();inventory=processes()
        # Admission of a concurrent run holds this lock while it verifies the
        # payload; wait boundedly instead of failing as "Installation in use".
        with leases.metadata_lock(root,locked):
            if a.action=="install":result=install(root,a.archive,a.sha256)
            elif a.action=="activate":result=select(root,version(a.version),a.expect_generation)
            elif a.action=="deactivate":result=select(root,None,a.expect_generation)
            elif a.action=="uninstall":result=uninstall(root,version(a.version))
            elif a.action=="doctor":
                selected=current(root)
                result={"active":selected,"observation":"non_atomic_read_only",
                        "runtime":None,"runtime_status":"no_active_release"}
                try:result["execution"]=leases.inspect(root,wp)
                except (OSError,ValueError,RuntimeError,RecursionError) as exc:
                    result["execution"]={"state":"unverified","error":type(exc).__name__}
                if selected["version"] is not None:
                    try:
                        compatible(root,selected["version"])
                        payload=release_dir(root,selected["version"])
                        diagnostic=payload/"src/extensionops/doctor.py"
                        require(wp.existing(diagnostic) and diagnostic.is_file(),"Selected release does not provide doctor")
                    except (OSError,ValueError,RuntimeError,RecursionError) as exc:
                        result["runtime_status"]="release_unverified_or_diagnostic_unavailable"
                        result["diagnostic_error"]=type(exc).__name__
                        result["release_integrity"]=integrity(root,selected["version"])
                    else:
                        env=payload_env(payload,runtime_state(root,selected["version"]))
                        try:
                            response=subprocess.run([sys.executable,"-B",str(diagnostic),"--all"],cwd=payload,env=env,capture_output=True,text=True,encoding="utf8",timeout=20)
                            require(response.returncode==0,"Runtime diagnosis unavailable")
                            observed=json.loads(response.stdout)
                            require(isinstance(observed,dict) and observed.get("ok") is True and isinstance(observed.get("result"),dict),"Runtime diagnosis unavailable")
                            result["runtime"]=observed["result"]
                            result["runtime_status"]="partial" if observed["result"].get("truncated") else "observed"
                        except subprocess.TimeoutExpired:
                            result["runtime_status"]="diagnostic_timeout"
                        except (OSError,ValueError,RuntimeError,RecursionError) as exc:
                            result["runtime_status"]="diagnostic_unavailable"
                            result["diagnostic_error"]=type(exc).__name__
            elif a.action=="repair":result=repair(root,version(a.version),a.archive,a.sha256)
            elif a.action=="reconcile":result=reconcile(root,inventory,observed_from)
            else:
                releases=root/"releases"
                installed=[];incomplete=[];unverified={}
                if wp.existing(releases):
                    for entry in releases.iterdir():
                        require(wp.existing(entry) and entry.is_dir(),"Unexpected release entry")
                        if VERSION.fullmatch(entry.name):
                            # Report each release; one damaged retained payload
                            # must not hide the state of the others.
                            observed=integrity(root,entry.name)
                            if observed["state"]=="verified":
                                # The payload was just inventoried; only check the contract.
                                try:contract_compatible(root,entry.name,receipt(entry,entry.name))
                                except (OSError,ValueError,RuntimeError) as exc:observed={"state":"incompatible","error":str(exc)[:300]}
                            if observed["state"]=="verified":installed.append(entry.name)
                            else:unverified[entry.name]=observed
                        elif re.fullmatch(r"\.staging-[a-f0-9]{32}",entry.name):incomplete.append(entry.name)
                        else:raise RuntimeError("Unknown release entry; inspect before mutation")
                execution=leases.inspect(root,wp)
                active=current(root)
                result={"active":active,"installed":sorted(installed),"unverified":unverified,"all_releases_verified":not unverified,"incomplete":sorted(incomplete),"execution_reconciliation_required":bool(execution["uncertain"]),"active_executions":execution["active"],"state_mode":mode(root),"runtime_state":str(runtime_state(root,active["version"])) if mode(root)=="shared" or active["version"] is not None else None}
                if active["version"] in unverified:
                    # The observation succeeded, but the selected manager is unusable.
                    print(json.dumps({"ok":False,"error":"Active release "+active["version"]+" failed integrity verification; use repair","result":result}),flush=True)
                    return 1
        print(json.dumps({"ok":True,"result":result}),flush=True)
        return 0
    except Exception as e:
        print(json.dumps({"ok":False,"error":str(e)}),flush=True)
        return 1
if __name__=="__main__":
    sys.exit(main())
