"""Installed-release integrity, repair, reconciliation and source rebinding.

Regression coverage for the 2026-12-01 production refusal: a payload process
launched without -B wrote __pycache__ into an installed release, after which
every status/run refused with "Release file mismatch".
"""
import ast
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location("installer_integrity",REPO/"scripts/install-release.py")
ins=importlib.util.module_from_spec(spec)
spec.loader.exec_module(ins)
sys.path.insert(0,str(REPO/"src/extensionops"))
sys.path.insert(0,str(REPO/"tests/unit"))
from test_install_release import bundle
import bridge as b
import stage as st
import transaction as tx

PYC="src/extensionops/__pycache__/application_policy.cpython-312.pyc"
ENTRY_MODULES=["extensionops.py","scripts/install-release.py","scripts/plan-legacy-migration.py",
               *("src/extensionops/"+n for n in ("adoption_cli.py","application.py","bridge.py","doctor.py",
                                                  "mcp_adapter.py","migration_cli.py","stage.py","transaction.py"))]

def clean_env(**extra):
    env={k:v for k,v in os.environ.items() if k not in ("PYTHONDONTWRITEBYTECODE","PYTHONPYCACHEPREFIX")}
    env.update(extra)
    return env

class BytecodeFreeExecutionTests(unittest.TestCase):
    def test_every_entry_module_disables_bytecode_before_local_imports(self):
        local={p.stem for p in (REPO/"src/extensionops").glob("*.py")}
        for name in ENTRY_MODULES:
            tree=ast.parse((REPO/name).read_text(encoding="utf8"))
            guard=first_local=None
            for i,node in enumerate(tree.body):
                if guard is None and isinstance(node,ast.Assign) and ast.unparse(node.targets[0])=="sys.dont_write_bytecode" \
                        and isinstance(node.value,ast.Constant) and node.value.value is True:
                    guard=i
                if first_local is None and isinstance(node,(ast.Import,ast.ImportFrom)):
                    names=[a.name for a in node.names] if isinstance(node,ast.Import) else [node.module or ""]
                    if any(n.split(".")[0] in local for n in names):first_local=i
            self.assertIsNotNone(guard,name)
            if first_local is not None:self.assertLess(guard,first_local,name)

    def test_cli_children_are_bytecode_free(self):
        spec=importlib.util.spec_from_file_location("cli_fixture",REPO/"extensionops.py")
        cli=importlib.util.module_from_spec(spec);spec.loader.exec_module(cli)
        argv,env=cli.command("deploy",["status","x"])
        self.assertEqual(argv[1],"-B")
        self.assertEqual(env["PYTHONDONTWRITEBYTECODE"],"1")
        # The node adapter and anything it launches inherit the setting too.
        _,env=cli.command("isolated",["--help"])
        self.assertEqual(env["PYTHONDONTWRITEBYTECODE"],"1")

    def test_payload_copy_executed_without_b_flag_writes_no_bytecode(self):
        # Reproduce the incident: a caller runs the payload's CLI and installer
        # with a bare interpreter and no PYTHONDONTWRITEBYTECODE.
        with tempfile.TemporaryDirectory() as t:
            payload=Path(t)/"payload"
            for part in ("extensionops.py","src","scripts"):
                src=REPO/part
                if src.is_dir():shutil.copytree(src,payload/part,ignore=shutil.ignore_patterns("__pycache__"))
                else:payload.mkdir(parents=True,exist_ok=True);shutil.copy2(src,payload/part)
            state=Path(t)/"state";state.mkdir()
            env=clean_env(EXTENSIONOPS_HOME=str(state))
            for argv in (["extensionops.py","deploy","status","absent"],
                         ["extensionops.py","stage","absent","--source",str(Path(t)/"missing")],
                         ["extensionops.py","bridge","status","--id","a"*32],
                         ["scripts/install-release.py","--root",str(Path(t)/"root"),"status"]):
                subprocess.run([sys.executable,str(payload/argv[0]),*argv[1:]],cwd=t,env=env,capture_output=True,timeout=60)
            self.assertEqual([str(p) for p in payload.rglob("__pycache__")],[])

class RepairAndStatusTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.dir=Path(t.name);self.root=self.dir/"installation"
        self.archive=self.dir/"one.zip"
        self.version="0.1.0-rc.1"
        self.digest=bundle(self.archive,self.version,{"src/extensionops/application_policy.py":b"# policy\n"})
        ins.initialize(self.root)
        with ins.locked(self.root):
            ins.install(self.root,self.archive,self.digest)
            ins.select(self.root,self.version,0)
        self.payload=ins.release_dir(self.root,self.version)

    def cli(self,*args):
        r=subprocess.run([sys.executable,"-B",str(REPO/"scripts/install-release.py"),"--root",str(self.root),*args],
                         capture_output=True,text=True,timeout=60)
        return r.returncode,json.loads(r.stdout.strip().splitlines()[-1])

    def contaminate(self):
        p=self.payload/PYC;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b"\xcb\r\r\nbytecode")
        return p

    def test_unexpected_bytecode_refused_reported_and_repaired_with_evidence(self):
        self.contaminate()
        with ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"Release file mismatch: "+PYC):
            ins.verify(self.root,self.version)
        code,out=self.cli("status")
        self.assertEqual(code,1)
        self.assertFalse(out["ok"])
        self.assertEqual(out["result"]["unverified"][self.version]["unexpected"],[PYC])
        self.assertEqual(out["result"]["installed"],[])
        code,out=self.cli("repair",self.version)
        self.assertEqual(code,0,out)
        self.assertEqual(out["result"]["moved"],[PYC])
        quarantine=Path(out["result"]["quarantine"])
        self.assertEqual((quarantine/"payload"/PYC).read_bytes(),b"\xcb\r\r\nbytecode")
        record=json.loads((quarantine/"repair.json").read_text(encoding="utf8"))
        self.assertEqual(record["phase"],"verified")
        self.assertEqual(record["unexpected"],[PYC])
        self.assertFalse((self.payload/"src/extensionops/__pycache__").exists())
        code,out=self.cli("status")
        self.assertEqual((code,out["result"]["installed"],out["result"]["unverified"]),(0,[self.version],{}))
        self.assertTrue(out["result"]["all_releases_verified"])
        code,out=self.cli("repair",self.version)
        self.assertEqual(out["result"],{"state":"verified","version":self.version,"changed":False})

    def test_inactive_damaged_release_does_not_hide_other_releases(self):
        second=self.dir/"two.zip";h2=bundle(second,"0.1.0-rc.2")
        with ins.locked(self.root):
            ins.install(self.root,second,h2)
        self.contaminate()
        with ins.locked(self.root):ins.select(self.root,None,1)
        code,out=self.cli("status")
        self.assertEqual(code,0)
        self.assertEqual(out["result"]["installed"],["0.1.0-rc.2"])
        self.assertIn(self.version,out["result"]["unverified"])
        self.assertFalse(out["result"]["all_releases_verified"])

    def test_modified_and_missing_files_restore_only_from_receipted_archive(self):
        (self.payload/"extensionops.py").write_bytes(b"modified")
        (self.payload/"src/extensionops/application_policy.py").unlink()
        with ins.locked(self.root):
            with self.assertRaisesRegex(RuntimeError,"require --archive"):
                ins.repair(self.root,self.version)
            other=self.dir/"other.zip";other_digest=bundle(other,self.version,{"README.md":b"x"})
            with self.assertRaisesRegex(RuntimeError,"differs from the installation receipt"):
                ins.repair(self.root,self.version,other,other_digest)
            result=ins.repair(self.root,self.version,self.archive,self.digest)
            self.assertEqual(result["restored"],["extensionops.py","src/extensionops/application_policy.py"])
            self.assertEqual((Path(result["quarantine"])/"payload/extensionops.py").read_bytes(),b"modified")
            ins.verify(self.root,self.version)

    def test_damaged_native_host_requires_new_release(self):
        (self.payload/"build/Host.exe").write_bytes(b"MZ altered")
        with ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"new release version"):
            ins.repair(self.root,self.version,self.archive,self.digest)
        self.assertEqual((self.payload/"build/Host.exe").read_bytes(),b"MZ altered")

    def test_interrupted_repair_converges_when_repeated(self):
        self.contaminate()
        extra=self.payload/"scripts/__pycache__/stray.pyc";extra.parent.mkdir();extra.write_bytes(b"x")
        original=Path.rename;calls=[]
        def interrupt(path,target):
            calls.append(path)
            if len(calls)==2:raise OSError("Injected interruption")
            return original(path,target)
        with ins.locked(self.root):
            with patch.object(Path,"rename",interrupt),self.assertRaises(OSError):
                ins.repair(self.root,self.version)
            self.assertEqual(ins.integrity(self.root,self.version)["state"],"mismatch")
            final=ins.repair(self.root,self.version)
            ins.verify(self.root,self.version)
        repairs=sorted((self.root/"quarantine").iterdir())
        self.assertEqual(len(repairs),2)
        # The completing repair links the interrupted one; both keep their bytes.
        first=[r for r in repairs if str(r)!=final["quarantine"]][0]
        self.assertEqual(final["continues"],[first.name])
        self.assertEqual(json.loads((first/"repair.json").read_text())["phase"],"repairing")
        moved=[x for r in repairs for x in (r/"payload").rglob("*") if x.is_file()]
        self.assertEqual(len(moved),2)

    def test_verified_payload_closes_interrupted_repair_without_rewriting_history(self):
        target=self.payload/"extensionops.py"
        target.write_bytes(b"modified")
        real=ins.atomic
        def interrupt(path,obj):
            if path.name=="repair.json" and obj.get("phase")=="verified":
                raise OSError("Interrupted before final record")
            real(path,obj)
        with ins.locked(self.root):
            with patch.object(ins,"atomic",side_effect=interrupt),self.assertRaisesRegex(OSError,"Interrupted"):
                ins.repair(self.root,self.version,self.archive,self.digest)
            verified=ins.verify(self.root,self.version)
            records=list((self.root/"quarantine").glob("*/repair.json"));self.assertEqual(len(records),1)
            first=records[0];raw=first.read_bytes()
            self.assertEqual(ins.read(first)["phase"],"repairing")
            result=ins.repair(self.root,self.version)
            self.assertEqual((result["state"],result["changed"],result["continues"]),("verified",False,[first.parent.name]))
            record=ins.read(Path(result["quarantine"])/"repair.json")
            self.assertEqual(record["continues_sha256"],{first.parent.name:ins.sha(raw)})
            self.assertEqual(record["receipt"],verified)
            self.assertEqual(record["observed"],"payload_verified_against_receipt")
            for k in ("moved","restored","planned_moves","removed_empty_directories"):self.assertEqual(record[k],[])
            self.assertEqual(first.read_bytes(),raw)
            self.assertEqual((first.parent/"payload/extensionops.py").read_bytes(),b"modified")
            self.assertEqual(ins.repair(self.root,self.version),{"state":"verified","version":self.version,"changed":False})
            self.assertEqual(len(list((self.root/"quarantine").glob("*/repair.json"))),2)
            self.contaminate()
            self.assertEqual(ins.repair(self.root,self.version)["continues"],[])
            self.assertEqual(first.read_bytes(),raw)

    def test_deeply_nested_historical_record_does_not_block_repair(self):
        entry=self.root/"quarantine"/(self.version+"-"+"a"*32)
        entry.mkdir(parents=True)
        historical=entry/"repair.json";raw=b"["*10000+b"0"+b"]"*10000
        historical.write_bytes(raw)
        with ins.locked(self.root):
            self.assertEqual(ins.repair(self.root,self.version),{"state":"verified","version":self.version,"changed":False})
            self.contaminate()
            result=ins.repair(self.root,self.version)
            self.assertEqual(result["state"],"repaired")
            self.assertEqual(result["continues"],[])
            ins.verify(self.root,self.version)
        self.assertEqual(historical.read_bytes(),raw)

    def test_repair_links_are_scoped_and_digest_bound(self):
        commit=ins.verify(self.root,self.version)["commit"]
        store=self.root/"quarantine"
        def record(name,**fields):
            entry=store/name;entry.mkdir(parents=True,exist_ok=True)
            path=entry/"repair.json"
            data={"schema":1,"version":self.version,"commit":commit,"phase":"repairing",**fields}
            ins.atomic(path,data)
            return path
        a=self.version+"-"+"a"*32;b=self.version+"-"+"b"*32
        intent=record(a);raw=intent.read_bytes();digest=ins.sha(raw)
        record(self.version+"-"+"c"*32,commit="f"*40)
        record(self.version+"-other-"+"d"*32)
        closure=record(b,phase="verified",continues=[a],continues_sha256=None)
        self.assertEqual(ins.incomplete_repairs(self.root,self.version,commit),{a:digest})
        record(b,phase="verified",continues=[a],continues_sha256={a:"0"*64})
        self.assertEqual(ins.incomplete_repairs(self.root,self.version,commit),{a:digest})
        record(b,phase="verified",continues=[a],continues_sha256={a:digest})
        self.assertEqual(ins.incomplete_repairs(self.root,self.version,commit),{})
        intent.write_bytes(raw+b" ")
        self.assertEqual(ins.incomplete_repairs(self.root,self.version,commit),{a:ins.sha(raw+b" ")})
        record(b,phase="verified",continues=[a])
        self.assertEqual(ins.incomplete_repairs(self.root,self.version,commit),{})
        self.assertTrue(closure.exists())

    def test_completed_repair_does_not_repeat_historical_links(self):
        self.contaminate()
        def interrupt(source,target):raise OSError("before move")
        with ins.locked(self.root):
            with patch.object(Path,"rename",interrupt),self.assertRaisesRegex(OSError,"before move"):
                ins.repair(self.root,self.version)
            prior=list((self.root/"quarantine").glob("*/repair.json"))[0];raw=prior.read_bytes()
            final=ins.repair(self.root,self.version)
            self.assertEqual(final["continues"],[prior.parent.name])
            self.assertEqual(ins.read(Path(final["quarantine"])/"repair.json")["continues_sha256"],{prior.parent.name:ins.sha(raw)})
            self.contaminate()
            self.assertEqual(ins.repair(self.root,self.version)["continues"],[])
            self.assertEqual(prior.read_bytes(),raw)

    def test_repair_removes_only_directories_it_emptied_and_records_them(self):
        self.contaminate()
        preexisting=self.payload/"docs/empty";preexisting.mkdir(parents=True)
        with ins.locked(self.root):
            result=ins.repair(self.root,self.version)
        self.assertEqual(result["removed_empty_directories"],["src/extensionops/__pycache__"])
        record=json.loads((Path(result["quarantine"])/"repair.json").read_text())
        self.assertEqual(record["removed_empty_directories"],["src/extensionops/__pycache__"])
        self.assertEqual(record["planned_moves"][0]["path"],PYC)
        self.assertTrue(preexisting.is_dir())

    def test_repair_refuses_a_file_that_changes_after_planning(self):
        p=self.contaminate()
        original=ins.atomic
        def changing(path,obj):
            # Between planning (repair.json written) and the move.
            original(path,obj);p.write_bytes(b"changed")
        with ins.locked(self.root),patch.object(ins,"atomic",changing),self.assertRaisesRegex(RuntimeError,"changed during repair"):
            ins.repair(self.root,self.version)
        self.assertEqual(p.read_bytes(),b"changed")

    def test_status_waits_boundedly_for_concurrent_admission(self):
        import threading
        held=threading.Event();release=threading.Event()
        def hold():
            with ins.locked(self.root):
                held.set();release.wait(10)
        worker=threading.Thread(target=hold);worker.start();held.wait(10)
        timer=threading.Timer(1.0,release.set);timer.start()
        try:code,out=self.cli("status")
        finally:release.set();worker.join(10);timer.cancel()
        self.assertEqual((code,out["ok"]),(0,True),out)

    def test_repair_refused_during_execution(self):
        self.contaminate()
        (self.root/"running.json").mkdir()
        with ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"reconcile before mutation"):
            ins.repair(self.root,self.version)
        self.assertTrue((self.payload/PYC).exists())

class ReconcileTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.dir=Path(t.name);self.root=self.dir/"installation"
        self.version="0.1.0-rc.1"
        archive=self.dir/"one.zip"
        digest=bundle(archive,self.version,{"extensionops.py":b"import sys\nsys.exit(1)\n"})
        ins.initialize(self.root)
        with ins.locked(self.root):
            ins.install(self.root,archive,digest)
            ins.select(self.root,self.version,0)
        self.payload=ins.release_dir(self.root,self.version)
        self.state=ins.runtime_state(self.root,self.version)

    def record(self,command="deploy",owner=999999):
        directory=self.root/"running.json";directory.mkdir(exist_ok=True)
        token="b"*32
        data={"token":token,"schema":2,"version":self.version,"generation":1,"command":command,"owner_pid":owner}
        (directory/token).write_bytes(b"\0"+json.dumps(data,sort_keys=True).encode())
        return directory/token

    def rows(self,*extra):
        return [{"pid":4,"created":1,"name":"System","command":""},{"pid":os.getpid(),"created":1,"name":"python.exe","command":"self"},*extra]

    def reconcile(self,*extra):
        return ins.reconcile(self.root,self.rows(*extra),ins.filetime_now()+10_000_000)

    def test_records_released_only_without_surviving_owner_or_payload_process(self):
        path=self.record()
        later=ins.leases.records(self.root,ins.wp)[0]["created_filetime"]+10
        with ins.locked(self.root):
            with self.assertRaisesRegex(RuntimeError,"launcher_alive"):
                self.reconcile({"pid":999999,"created":1,"name":"python.exe","command":"x"})
            child={"pid":5000,"created":later,"name":"python.exe","command":"python -B "+str(self.payload/"src/extensionops/transaction.py")}
            with self.assertRaisesRegex(RuntimeError,"payload_process:5000"):self.reconcile(child)
            # A reused PID created after the record is not the launcher.
            reused={"pid":999999,"created":later,"name":"notepad.exe","command":"notepad"}
            result=self.reconcile(reused)
        self.assertEqual(result["state"],"reconciled")
        self.assertFalse((self.root/"running.json").exists())
        self.assertTrue((self.root/"reconciled"/("b"*32+".record")).is_file())
        evidence=list((self.root/"reconciled").glob("b"*32+".*.json"))
        self.assertEqual(json.loads(evidence[0].read_text())["record"]["command"],"deploy")
        self.assertFalse(path.exists())

    def test_isolated_record_requires_released_profile_and_no_owned_browser(self):
        self.record("isolated")
        profiles=self.state/"edge-extension-profiles";(profiles/"task.lock").mkdir(parents=True)
        with ins.locked(self.root):
            with self.assertRaisesRegex(RuntimeError,"profile_lease:task.lock"):self.reconcile()
        (profiles/"task.lock").rmdir()
        browser={"pid":6000,"created":1,"name":"msedge.exe","command":"msedge --user-data-dir="+str(profiles/"task")}
        with ins.locked(self.root):
            with self.assertRaisesRegex(RuntimeError,"browser_process:6000"):self.reconcile(browser)
            self.assertEqual(self.reconcile()["state"],"reconciled")

    def test_unreadable_relevant_process_fails_closed(self):
        self.record()
        hidden=[{"pid":7000,"created":1,"name":"python.exe","command":""},
                {"pid":7001,"created":0,"name":"node.exe","command":"node x"},
                {"pid":7002,"created":1,"name":"msedge.exe","command":"  "}]
        with ins.locked(self.root):
            for row in hidden:
                with self.assertRaisesRegex(RuntimeError,"process_unreadable:"+str(row["pid"])):self.reconcile(row)
            # Unrelated images with unreadable details do not block.
            self.assertEqual(self.reconcile({"pid":7003,"created":0,"name":"svchost.exe","command":""})["state"],"reconciled")

    def test_record_newer_than_inventory_is_refused(self):
        self.record()
        with ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"newer than the process inventory"):
            ins.reconcile(self.root,self.rows(),1)
        self.assertTrue((self.root/"running.json").exists())

    def test_reconcile_converges_after_interruption(self):
        self.record()
        original=os.replace;calls=[]
        def interrupt(src,dst):
            calls.append(dst)
            if str(dst).endswith(".record") and len(calls)==1:raise OSError("Injected interruption")
            return original(src,dst)
        with ins.locked(self.root):
            with patch.object(ins.os,"replace",interrupt),self.assertRaises(OSError):self.reconcile()
            self.assertEqual(self.reconcile()["state"],"reconciled")
        self.assertEqual(len(list((self.root/"reconciled").glob("*.json"))),2)
        self.assertFalse((self.root/"running.json").exists())

    def test_malformed_record_is_never_reconciled(self):
        directory=self.root/"running.json";directory.mkdir()
        (directory/("c"*32)).write_bytes(b"\0{}")
        with ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"Malformed"):
            self.reconcile()
        self.assertTrue((directory/("c"*32)).exists())

    def test_clean_isolated_failure_releases_its_record(self):
        with patch.object(ins,"processes",return_value=self.rows()):
            self.assertEqual(ins.run(self.root,["isolated","--help"]),1)
        self.assertFalse((self.root/"running.json").exists())

    def test_isolated_failure_with_retained_lease_keeps_record(self):
        (self.state/"edge-extension-profiles"/"task.lock").mkdir(parents=True)
        with patch.object(ins,"processes",return_value=self.rows()),self.assertRaisesRegex(RuntimeError,"profile_lease"):
            ins.run(self.root,["isolated","session","task"])
        self.assertEqual(len(list((self.root/"running.json").iterdir())),1)

    def test_isolated_failure_with_surviving_payload_process_keeps_record(self):
        adapter={"pid":8000,"created":1,"name":"node.exe","command":"node "+str(self.payload/"src/browsers/edge-isolated.cjs")}
        with patch.object(ins,"processes",return_value=self.rows(adapter)),self.assertRaisesRegex(RuntimeError,"payload_process:8000"):
            ins.run(self.root,["isolated","session","task"])
        self.assertEqual(len(list((self.root/"running.json").iterdir())),1)

    def test_reconcile_cli_takes_inventory_outside_lock(self):
        self.record()
        calls=[]
        def observe(*a,**k):
            # The installation lock must be free while the inventory runs.
            with ins.locked(self.root):calls.append("free")
            return self.rows()
        # Observe from 1 s ahead, as reconcile() above does: a record created in
        # the same timestamp tick as the inventory is (correctly) refused.
        later=ins.filetime_now()+10_000_000
        with patch.object(ins,"processes",observe),patch.object(ins,"filetime_now",return_value=later),             patch.object(sys,"argv",["install-release.py","--root",str(self.root),"reconcile"]):
            self.assertEqual(ins.main(),0)
        self.assertEqual(calls,["free"])
        self.assertFalse((self.root/"running.json").exists())

    def test_live_process_inventory_is_well_formed(self):
        rows=ins.processes()
        self.assertTrue(any(r["pid"]==os.getpid() for r in rows))

class SourceRebindTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        for module in (st,tx):
            p=patch.object(module,"ROOT",self.root/"deployments");p.start();self.addCleanup(p.stop)
        self.v1=self.build("v1","1.0.0")
        self.first=st.stage("fixture",self.v1)
        self.dest=tx.deployment_path("fixture")

    def build(self,name,version):
        source=self.root/"dist"/name/"extension";source.mkdir(parents=True)
        (source/"manifest.json").write_text(json.dumps({"manifest_version":3,"name":"Rebind fixture","version":version,
            "background":{"service_worker":"worker.js"}}),encoding="utf8")
        (source/"worker.js").write_text("// "+name,encoding="utf8")
        return source

    def activate(self):
        receipt=lambda eid,build,timeout:{"runtime_verified":True,"build":build,"id":eid}
        j=tx.journal(self.dest)
        with tx.lock(self.dest),patch.object(tx,"wait_connected",return_value={"build":j["old"]["build"]}),patch.object(b,"_reload_locked",side_effect=receipt):
            return tx.activate(self.dest,j,5)

    def test_new_build_directory_requires_explicit_rebind_and_preserves_identity(self):
        v2=self.build("v2","2.0.0")
        with self.assertRaisesRegex(RuntimeError,"--rebind-source"):
            st.stage("fixture",v2)
        self.assertIsNone(tx.journal(self.dest))
        staged=st.stage("fixture",v2,rebind_source=True)
        self.assertEqual(staged["id"],self.first["id"])
        self.assertEqual(staged["source_rebound"],{"previous":str(self.v1),"source":str(v2)})
        self.assertEqual(b.read(self.dest/"identity.json")["source"],str(v2))
        self.assertEqual(self.activate()["state"],"committed")
        # Revert after commit: restage the retained older build explicitly.
        reverted=st.stage("fixture",self.v1,rebind_source=True)
        self.assertEqual((reverted["id"],reverted["build"],reverted["version"]),(self.first["id"],self.first["build"],"1.0.0"))
        self.assertEqual(self.activate()["artifact"]["build"],self.first["build"])

    def test_failed_rebind_stage_keeps_previous_binding(self):
        broken=self.build("broken","3.0.0");(broken/"worker.js").unlink()
        with self.assertRaisesRegex(RuntimeError,"Existing worker"):
            st.stage("fixture",broken,rebind_source=True)
        self.assertEqual(b.read(self.dest/"identity.json")["source"],str(self.v1))
        self.assertIsNone(tx.journal(self.dest))

    def test_rebind_refused_for_adopted_identity(self):
        v2=self.build("v2","2.0.0")
        with patch("ownership.record",return_value=({"phase":"ready"},self.dest)),patch("ownership.resolve",return_value=self.dest):
            with self.assertRaisesRegex(RuntimeError,"Adopted deployment"):
                st.stage("fixture",v2,rebind_source=True)
        self.assertEqual(b.read(self.dest/"identity.json")["source"],str(self.v1))

if __name__=="__main__":
    unittest.main()
