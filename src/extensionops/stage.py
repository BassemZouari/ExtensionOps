"""Stage reviewed MV3 build artifacts for local development only."""
import argparse,base64,hashlib,json,os,pathlib,posixpath,re,shutil,stat,subprocess,sys,uuid
sys.dont_write_bytecode=True  # never write bytecode beside verified installed sources
import bridge as b
import transaction as tx
import windows_paths as wp
ROOT=b.ROOT/"deployments"
NODE=shutil.which("node.exe") or shutil.which("node") or str(pathlib.Path(os.environ["ProgramFiles"])/"nodejs/node.exe")
def require(v,msg):b.require(v,msg)
def safe(p):
    return wp.existing(p)
def identity(key):
    return "".join(chr(97+int(x,16)) for x in hashlib.sha256(base64.b64decode(key,validate=True)).hexdigest()[:32])
def keygen():
    return subprocess.check_output([str(NODE),"-e","console.log(require('crypto').generateKeyPairSync('rsa',{modulusLength:2048}).publicKey.export({format:'der',type:'spki'}).toString('base64'))"],text=True,timeout=15).strip()
def stage(deployment,source,*,migration_transaction=None,forward_transaction=None,expected_eid=None,rebind_source=False):
    require(migration_transaction is None or forward_transaction is None,"Choose one migration operation")
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}",deployment),"Invalid deployment label")
    require(safe(source) and source.is_dir(),"Reviewed absolute artifact directory required")
    require(not (source==ROOT or ROOT in source.parents or source in ROOT.parents),"Source and managed root must be disjoint")
    wp.mkdir(ROOT)
    dest=ROOT/deployment
    import ownership
    adopted=wp.existing(dest) and ownership.record(dest) is not None
    if wp.existing(dest):dest=ownership.resolve(dest)
    require(not (source==dest or dest in source.parents or source in dest.parents),"Source and workspace must be disjoint")
    wp.mkdir(dest)
    with tx.lock(dest):
        config=dest/"identity.json"
        if wp.existing(config):
            ident=b.read(config)
        else:
            require(migration_transaction is None and forward_transaction is None and expected_eid is None,"Migration requires an existing deployment")
            require(not rebind_source,"Source rebinding requires an existing deployment")
            key=keygen()
            ident={"key":key,"id":identity(key),"source":str(source)}
            b.atomic(config,ident)
        require(ident["id"]==identity(ident["key"]),"Deployment identity mismatch")
        # The extension ID is the stable identity (key, settings, enrollment).
        # Its source directory is pinned to catch a mistaken label; a new
        # reviewed build directory (or reverting to an older build) requires
        # the operator's explicit --rebind-source.
        rebound=None
        if ident["source"].casefold()!=str(source).casefold():
            require(rebind_source,"Deployment identity/source mismatch; stage with --rebind-source to use a new reviewed build directory for this identity")
            require(migration_transaction is None and forward_transaction is None,"Source rebinding is unavailable during migration")
            require(not adopted,"Adopted deployment identity is bound by its adoption record; source rebinding is unsupported")
            rebound={"previous":ident["source"],"source":str(source)}
        require(expected_eid is None or ident["id"]==expected_eid,"Managed identity mismatch")
        with b.channel_lock(ident["id"]):
            if forward_transaction is not None:
                import forward_recovery as fr
                fr.ready(dest,forward_transaction)
            elif migration_transaction is None:b.no_unreconciled_request(ident["id"])
            else:
                import migration
                old=b.read(dest/"staged.json")
                migration.preparation(dest,ident["id"],migration_transaction,old["build"])
            target=dest/"extension"
            previous=dest/"previous"
            if forward_transaction is None:require(tx.journal(dest) is None and not wp.existing(previous),"Staged update pending; activate or roll back before another stage")
            wp.existing(target)
            files=[]
            for parent,dirs,names in os.walk(source,followlinks=False):
                for n in dirs+names:
                    p=pathlib.Path(parent)/n
                    require(safe(p),"Reparse point in source artifact")
                for n in names:files.append(pathlib.Path(parent)/n)
            require(0<len(files)<=10000,"Unexpected artifact size")
            size=sum(p.stat().st_size for p in files)
            require(size<=256*1024*1024,"Artifact exceeds local staging limit")
            work=dest/("staging-"+uuid.uuid4().hex)
            work.mkdir()
            try:
                digest=hashlib.sha256()
                for p in sorted(files,key=lambda x:x.relative_to(source).as_posix()):
                    rel=p.relative_to(source)
                    require(wp.existing(p) and p.is_file(),"Source artifact changed during staging")
                    data=p.read_bytes()
                    digest.update(rel.as_posix().encode("utf8")+b"\0"+hashlib.sha256(data).digest())
                    out=work/rel;out.parent.mkdir(parents=True,exist_ok=True);out.write_bytes(data)
                build=digest.hexdigest()
                manifest=b.read(work/"manifest.json")
                require(manifest.get("manifest_version")==3 and isinstance(manifest.get("name"),str) and not manifest["name"].startswith("__MSG_"),"Nonlocalized MV3 manifest required")
                bg=manifest.get("background",{})
                worker=bg.get("service_worker")
                require(isinstance(worker,str) and re.fullmatch(r"[A-Za-z0-9._/-]+",worker) and not pathlib.PurePosixPath(worker).is_absolute() and ".." not in pathlib.PurePosixPath(worker).parts and (work/worker).is_file(),"Existing worker required")
                require(bg.get("type","classic") in ("classic","module"),"Unsupported worker type")
                bridgefile="local-dev-reload.js"
                # Classic importScripts resolves URLs against the service worker
                # global's entry URL, not the currently imported script. Keep
                # the generated entry beside the original worker so nested
                # workers retain their relative resource/import semantics.
                worker_path=pathlib.PurePosixPath(worker)
                entry=(worker_path.parent/"local-dev-entry.js").as_posix()
                require(not any((work/p).exists() for p in (bridgefile,"local-dev-entry.js",entry)),
                        "Reserved filename collision")
                worker_ref=worker if worker_path.parent==pathlib.PurePosixPath(".") else worker_path.name
                bridge_ref=posixpath.relpath(bridgefile,worker_path.parent.as_posix())
                require("nativeMessaging" not in manifest.get("permissions",[]),"Existing native messaging integration requires project-specific review")
                manifest["name"]+=" [Local Dev "+deployment+"]"
                manifest["key"]=ident["key"]
                manifest["permissions"]=sorted(set(manifest.get("permissions",[])+["nativeMessaging","storage"]))
                manifest["background"]=dict(bg,service_worker=entry)
                (work/bridgefile).write_text(b.render(ident["id"],build),encoding="utf8")
                if bg.get("type")=="module":
                    wrapper="import "+json.dumps("./"+worker_ref)+";\nimport "+json.dumps(bridge_ref if bridge_ref.startswith("../") else "./"+bridge_ref)+";\n"
                else:
                    wrapper="importScripts("+json.dumps(worker_ref)+","+json.dumps(bridge_ref)+");\n"
                (work/entry).write_text(wrapper,encoding="utf8")
                b.atomic(work/"manifest.json",manifest)
                result={"deployment":deployment,"id":ident["id"],"name":manifest["name"],"build":build,"path":str(target),"previous_retained":previous.exists(),"version":manifest["version"]}
                if forward_transaction is not None:return fr.defer(dest,work,result,forward_transaction)
                if migration_transaction is not None:return migration.defer(dest,work,result,migration_transaction)
                outcome=tx.prepare(dest,work,result)
                if rebound is not None:
                    # Record the new source only after the candidate is durably
                    # journaled. A crash before this write leaves the previous
                    # binding, so the next stage simply requires rebinding again.
                    latest=b.read(config)
                    require(latest["id"]==ident["id"] and latest["key"]==ident["key"],"Deployment identity changed during staging")
                    b.atomic(config,dict(latest,source=rebound["source"]))
                    outcome=dict(outcome,source_rebound=rebound)
                return outcome
            finally:
                # A durable journal owns its candidate even after an exception.
                # Preserve it for recovery rather than erasing an uncertain update.
                if work.exists() and not (dest/"transaction.json").exists():shutil.rmtree(work)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("deployment")
    p.add_argument("--source",type=pathlib.Path,required=True)
    p.add_argument("--rebind-source",action="store_true",help="Explicitly bind this existing identity to a new reviewed build directory")
    a=p.parse_args()
    try:print(json.dumps({"ok":True,"result":stage(a.deployment,a.source,rebind_source=a.rebind_source)}));return 0
    except Exception as e:print(json.dumps({"ok":False,"error":str(e)}));return 1
if __name__=="__main__":sys.exit(main())
