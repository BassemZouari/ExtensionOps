"""Shared-state installation contract and version selection guards."""
import json
import unittest
from unittest.mock import patch
import test_install_release as fixture
from test_install_release import ins,bundle

class SharedStateTests(unittest.TestCase):
    setUp=fixture.InstallationTests.setUp

    def shared(self):
        self.root=self.dir/"shared"
        ins.initialize(self.root,shared=True)
        extra={ins.CONTRACT_PATH:json.dumps(ins.CONTRACT).encode()}
        self.h1=bundle(self.one,"0.1.0-rc.1",extra)
        self.h2=bundle(self.two,"0.1.0-rc.2",extra)
        with ins.locked(self.root):
            ins.install(self.root,self.one,self.h1)
            ins.install(self.root,self.two,self.h2)
            ins.select(self.root,"0.1.0-rc.1",0)

    def test_shared_path_and_state_survive_switch_and_rollback(self):
        self.shared()
        state=ins.wp.mkdir(ins.runtime_state(self.root,"0.1.0-rc.1"))
        sentinel=state/"sentinel";sentinel.write_bytes(b"persistent data")
        def command(argv,**kwargs):
            self.assertEqual(kwargs["env"]["EXTENSIONOPS_HOME"],str(state))
            self.assertEqual(sentinel.read_bytes(),b"persistent data")
            return 0
        with patch.object(ins.subprocess,"call",side_effect=command) as run:
            self.assertEqual(ins.run(self.root,["bridge"]),0)
            with ins.locked(self.root):ins.select(self.root,"0.1.0-rc.2",1)
            self.assertEqual(ins.run(self.root,["bridge"]),0)
            self.assertIn("0.1.0-rc.2",str(run.call_args.args[0][2]))
            with ins.locked(self.root):ins.select(self.root,"0.1.0-rc.1",2)
            self.assertEqual(ins.run(self.root,["bridge"]),0)
        self.assertEqual(ins.current(self.root)["generation"],3)
        with ins.locked(self.root):
            ins.select(self.root,None,3)
            with self.assertRaisesRegex(RuntimeError,"Shared runtime retained"):
                ins.uninstall(self.root,"0.1.0-rc.2")
            ins.select(self.root,"0.1.0-rc.1",4)
            archived=ins.uninstall(self.root,"0.1.0-rc.2")
        self.assertEqual(sentinel.read_bytes(),b"persistent data")
        self.assertEqual(archived["state"],"uninstalled")
        self.assertFalse(ins.release_dir(self.root,"0.1.0-rc.2").exists())
        self.assertFalse((self.root/"state").exists())

    def test_incompatible_release_refused(self):
        root=self.dir/"new"
        ins.initialize(root,shared=True)
        with ins.locked(root),self.assertRaisesRegex(RuntimeError,"compatible runtime state contract"):
            ins.install(root,self.one,self.h1)
        self.assertEqual(ins.current(root),{"generation":0,"version":None})

    def test_existing_legacy_root_never_implicitly_converted(self):
        with self.assertRaisesRegex(RuntimeError,"fresh shared-state root"):
            ins.initialize(self.root,shared=True)
        self.assertEqual(ins.read(self.root/"installation.json"),ins.MARKER)

    def test_pending_operations_block_switch(self):
        self.shared()
        state=ins.runtime_state(self.root,"0.1.0-rc.1")
        for rel in ("lifecycle/id.json","deployments/fixture/transaction.json",
                    "deployments/fixture/previous","channels/id/request.json",
                    "channels/id/retiring.json","channels/id/command.lock","channels/id/application-request.json",
                    "edge-extension-profiles/profile.lock"):
            path=state/rel;ins.wp.mkdir(path.parent);path.write_text("{}")
            with self.subTest(rel=rel),ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"recovery|operation|lease"):
                ins.select(self.root,"0.1.0-rc.2",1)
            self.assertEqual(ins.current(self.root)["generation"],1)
            path.unlink()
        with ins.locked(self.root):self.assertEqual(ins.select(self.root,"0.1.0-rc.2",1)["generation"],2)

    def test_old_shared_contract_is_not_implicitly_upgraded(self):
        root=self.dir/"old-shared";ins.initialize(root,shared=True)
        ins.atomic(root/"installation.json",ins.OLD_SHARED_MARKER)
        extra={ins.CONTRACT_PATH:json.dumps(ins.OLD_CONTRACT).encode()}
        digest=bundle(self.one,"0.1.0-rc.1",extra)
        with ins.locked(root):
            ins.install(root,self.one,digest);ins.select(root,"0.1.0-rc.1",0)
        with self.assertRaisesRegex(RuntimeError,"explicit migration required"):ins.initialize(root,shared=True)
        new_digest=bundle(self.two,"0.1.0-rc.2",{ins.CONTRACT_PATH:json.dumps(ins.CONTRACT).encode()})
        with ins.locked(root),self.assertRaisesRegex(RuntimeError,"compatible runtime state contract"):
            ins.install(root,self.two,new_digest)
        self.assertEqual(ins.current(root)["version"],"0.1.0-rc.1")

    def test_adopted_workspace_pending_transaction_blocks_selection(self):
        self.shared()
        legacy=self.dir/"legacy";dest=ins.wp.mkdir(legacy/"deployments"/"fixture")
        state=ins.runtime_state(self.root,"0.1.0-rc.1");entry=ins.wp.mkdir(state/"deployments"/"fixture")
        ident={"id":"a"*32,"key":"fixture","source":str(self.dir/"source")}
        ins.atomic(dest/"identity.json",ident)
        meta={"id":ident["id"],"deployment":"fixture","path":str(dest/"extension")}
        st=dest.stat()
        obj={"schema":1,"phase":"pending","legacy_root":str(legacy),"workspace_identity":[st.st_dev,st.st_ino],"identity":ident,"old_meta":meta,"new_meta":meta,"handoff_sha256":"a"*64}
        ins.atomic(entry/"adoption.json",obj)
        with ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"Pending adoption"):
            ins.select(self.root,"0.1.0-rc.2",1)
        ins.atomic(entry/"adoption.json",dict(obj,phase="ready"))
        ins.atomic(dest/"transaction.json",{})
        with ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"Pending deployment recovery"):
            ins.select(self.root,"0.1.0-rc.2",1)
        (dest/"transaction.json").unlink()
        with ins.locked(self.root):self.assertEqual(ins.select(self.root,"0.1.0-rc.2",1)["generation"],2)

    def test_unresolved_migration_blocks_release_selection(self):
        import base64,hashlib
        import legacy_guard as lg
        self.shared();state=ins.runtime_state(self.root,"0.1.0-rc.1")
        legacy=self.dir/"legacy";key=base64.b64encode(b"fixture key").decode()
        eid="".join(chr(97+int(x,16)) for x in hashlib.sha256(base64.b64decode(key)).hexdigest()[:32])
        guard=lg.Guard(legacy,"fixture",eid,state/"migrations"/eid/"guard.json")
        ins.wp.mkdir(guard.dest);ins.wp.mkdir(guard.channel)
        ins.atomic(guard.dest/"identity.json",{"id":eid,"key":key,"source":str(self.dir/"source")})
        ins.atomic(guard.channel/"config.json",{"extension_id":eid})
        guard.acquire()
        with ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"Pending migration recovery"):
            ins.select(self.root,"0.1.0-rc.2",1)
        self.assertEqual(ins.current(self.root)["generation"],1)

    def test_adoption_contract_rejects_application_migration_release(self):
        root=self.dir/"adoption-shared";ins.initialize(root,shared=True)
        ins.atomic(root/"installation.json",ins.ADOPTION_SHARED_MARKER)
        extra={ins.CONTRACT_PATH:json.dumps(ins.ADOPTION_CONTRACT).encode()}
        digest=bundle(self.one,"0.1.0-rc.1",extra)
        with ins.locked(root):
            ins.install(root,self.one,digest);ins.select(root,"0.1.0-rc.1",0)
        new_digest=bundle(self.two,"0.1.0-rc.2",{ins.CONTRACT_PATH:json.dumps(ins.CONTRACT).encode()})
        with ins.locked(root),self.assertRaisesRegex(RuntimeError,"compatible runtime state contract"):
            ins.install(root,self.two,new_digest)
        self.assertEqual(ins.current(root)["version"],"0.1.0-rc.1")

    def test_migration_command_uses_installed_execution_lease(self):
        self.shared()
        def command(argv,**kwargs):
            self.assertEqual(argv[-2:],["migration","--help"])
            active=ins.leases.inspect(self.root,ins.wp)
            self.assertEqual(active["active"],1)
            return 0
        with patch.object(ins.subprocess,"call",side_effect=command):
            self.assertEqual(ins.run(self.root,["migration","--help"]),0)

    def test_installed_adoption_excludes_other_leases_and_pending_plan_blocks_runs(self):
        self.shared()
        state=ins.wp.mkdir(ins.runtime_state(self.root,"0.1.0-rc.1"))
        def dispatch(argv,**kwargs):
            self.assertTrue(kwargs["env"]["EXTENSIONOPS_ADOPTION_LEASE"])
            with self.assertRaisesRegex(RuntimeError,"Exclusive adoption execution busy"):
                ins.run(self.root,["bridge"])
            return 0
        with patch.object(ins.subprocess,"call",side_effect=dispatch):
            self.assertEqual(ins.run(self.root,["adoption","--help"]),0)
        def ordinary(argv,**kwargs):
            with self.assertRaisesRegex(RuntimeError,"Exclusive adoption execution busy"):
                ins.run(self.root,["adoption","--help"])
            return 0
        with patch.object(ins.subprocess,"call",side_effect=ordinary):
            self.assertEqual(ins.run(self.root,["bridge"]),0)
        plan=ins.wp.mkdir(state/"migrations"/("a"*32))/"adoption-plan.json"
        ins.atomic(plan,{"phase":"frozen"})
        with patch.object(ins.subprocess,"call") as child:
            with self.assertRaisesRegex(RuntimeError,"Pending installed adoption"):
                ins.run(self.root,["stage"])
            child.assert_not_called()
        ins.atomic(plan,{"phase":"aborted"})
        with patch.object(ins.subprocess,"call",return_value=0):
            self.assertEqual(ins.run(self.root,["bridge"]),0)

    def test_outer_adoption_plan_blocks_selection_after_inner_commit(self):
        import base64,hashlib
        import legacy_guard as lg
        self.shared();state=ins.runtime_state(self.root,"0.1.0-rc.1")
        legacy=self.dir/"legacy";key=base64.b64encode(b"fixture key").decode()
        eid="".join(chr(97+int(x,16)) for x in hashlib.sha256(base64.b64decode(key)).hexdigest()[:32])
        folder=state/"migrations"/eid
        guard=lg.Guard(legacy,"fixture",eid,folder/"guard.json")
        ins.wp.mkdir(guard.dest);ins.wp.mkdir(guard.channel)
        ident={"id":eid,"key":key,"source":str(self.dir/"source")}
        ins.atomic(guard.dest/"identity.json",ident)
        ins.atomic(guard.channel/"config.json",{"extension_id":eid})
        guard.acquire()
        entry=ins.wp.mkdir(state/"deployments"/"fixture")
        meta={"id":eid,"deployment":"fixture","path":str(guard.dest/"extension")}
        st=guard.dest.stat()
        ins.atomic(entry/"adoption.json",{"schema":1,"phase":"ready","legacy_root":str(legacy),
            "workspace_identity":[st.st_dev,st.st_ino],"identity":ident,"old_meta":meta,"new_meta":meta,
            "handoff_sha256":"a"*64,"guard":guard.reference()})
        ins.atomic(folder/"adoption-plan.json",{"phase":"provisioned"})
        with ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"Pending migration recovery"):
            ins.uninstall(self.root,"0.1.0-rc.2")
        self.assertTrue(ins.release_dir(self.root,"0.1.0-rc.2").is_dir())
        with ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"Pending migration recovery"):
            ins.select(self.root,"0.1.0-rc.2",1)
        self.assertEqual(ins.current(self.root)["generation"],1)
        ins.atomic(folder/"adoption-plan.json",{"phase":"adopted"})
        with ins.locked(self.root):self.assertEqual(ins.select(self.root,"0.1.0-rc.2",1)["generation"],2)

    def test_released_guard_does_not_finish_outer_abort_plan(self):
        import base64,hashlib
        import legacy_guard as lg
        self.shared();state=ins.runtime_state(self.root,"0.1.0-rc.1")
        legacy=self.dir/"legacy";key=base64.b64encode(b"fixture key").decode()
        eid="".join(chr(97+int(x,16)) for x in hashlib.sha256(base64.b64decode(key)).hexdigest()[:32])
        folder=state/"migrations"/eid
        guard=lg.Guard(legacy,"fixture",eid,folder/"guard.json")
        ins.wp.mkdir(guard.dest);ins.wp.mkdir(guard.channel)
        ins.atomic(guard.dest/"identity.json",{"id":eid,"key":key,"source":str(self.dir/"source")})
        ins.atomic(guard.channel/"config.json",{"extension_id":eid})
        guard.acquire()
        with patch.object(lg.b,"registration",return_value=None),patch.object(lg.b,"managed_deployment",return_value=None):
            guard.release()
        ins.atomic(folder/"adoption-plan.json",{"phase":"archived"})
        with ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"Pending migration recovery"):
            ins.select(self.root,"0.1.0-rc.2",1)
        ins.atomic(folder/"adoption-plan.json",{"phase":"adopted"})
        with ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"Adopted plan and guard disagree"):
            ins.select(self.root,"0.1.0-rc.2",1)
        ins.atomic(folder/"adoption-plan.json",{"phase":"aborted"})
        with patch("lifecycle.registry_state",return_value="exact"):
            with ins.locked(self.root),self.assertRaisesRegex(RuntimeError,"retains receiving registration"):
                ins.select(self.root,"0.1.0-rc.2",1)
        with patch("lifecycle.registry_state",return_value="absent"):
            with ins.locked(self.root):self.assertEqual(ins.select(self.root,"0.1.0-rc.2",1)["generation"],2)
