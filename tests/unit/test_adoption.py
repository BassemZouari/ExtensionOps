"""Pending adoption recovery and exact external workspace ownership."""
import shutil
from pathlib import Path
import unittest
from unittest.mock import patch
import test_handoff as fixture
import ownership as own
import bridge as b
import stage as st
import transaction as tx

class AdoptionTests(unittest.TestCase):
    def setUp(self):
        fixture.HandoffTests.setUp(self)
        self.dest=self.artifact.parent
        self.entry=self.new/"deployments"/"fixture"
        key=b.read(self.artifact/"manifest.json")["key"]
        self.source=self.root/"source";self.source.mkdir()
        self.ident={"id":self.eid,"key":key,"source":str(self.source)}
        b.atomic(self.dest/"identity.json",self.ident)
        b.atomic(self.artifact/"manifest.json",{"manifest_version":3,"key":key,"name":"Fixture","version":"1.0"})
        b.atomic(self.dest/"staged.json",{"deployment":"fixture","id":self.eid,"path":str(self.artifact),
                                         "name":"Fixture","version":"1.0","build":self.build})
        for module,attr,value in ((b,"ROOT",self.new),(b,"CHANNELS",self.new/"channels"),
                                  (st,"ROOT",self.new/"deployments"),(tx,"ROOT",self.new/"deployments")):
            p=patch.object(module,attr,value);p.start();self.addCleanup(p.stop)
        req=self.reopen().dispatch(self.new_wrapper)
        self.receive(req)
        with patch.object(fixture.h.time,"time",return_value=req["expires"]+1):
            self.assertEqual(self.reopen().observe()["state"],"verified")

    reopen=fixture.HandoffTests.reopen
    receive=fixture.HandoffTests.receive

    def test_pending_adoption_blocks_mutation_and_resumes(self):
        real=b.atomic
        def fail(path,obj):
            if path==self.dest/"staged.json":raise OSError("injected metadata failure")
            return real(path,obj)
        with patch.object(b,"atomic",side_effect=fail),self.assertRaises(OSError):
            own.adopt(self.reopen())
        self.assertEqual(own.record(self.entry)[0]["phase"],"pending")
        with self.assertRaisesRegex(RuntimeError,"Pending adoption"):tx.deployment_path("fixture")
        with self.assertRaisesRegex(RuntimeError,"Pending adoption"):st.stage("fixture",self.source)
        self.assertEqual(b.managed_deployment(self.eid),self.dest)
        with self.assertRaisesRegex(RuntimeError,"Managed deployment"):
            b.reload(self.eid,self.build,5)
        with self.assertRaisesRegex(RuntimeError,"Pending adoption"):b.retire(self.eid)
        ready=own.adopt(self.reopen())
        self.assertEqual(ready["phase"],"ready")
        self.assertEqual(tx.deployment_path("fixture"),self.dest)
        tx.verify(self.dest,self.artifact,ready["new_meta"])
        self.assertEqual(own.adopt(self.reopen()),ready)

    def test_directory_replacement_refused(self):
        own.adopt(self.reopen())
        moved=self.dest.with_name("moved")
        self.dest.rename(moved)
        shutil.copytree(moved,self.dest)
        with self.assertRaisesRegex(RuntimeError,"workspace identity changed"):
            tx.deployment_path("fixture")

    def test_wrong_live_nonce_refused(self):
        self.status[self.dst]["ack"]="f"*32
        with self.assertRaisesRegex(RuntimeError,"Current exact receiving worker required"):
            own.adopt(self.reopen())
        self.assertFalse(self.entry.exists())

    def test_retained_previous_refused(self):
        (self.dest/"previous").mkdir()
        with self.assertRaisesRegex(RuntimeError,"Retained legacy operation"):
            own.adopt(self.reopen())
        self.assertFalse(self.entry.exists())

    def test_existing_label_refused(self):
        self.entry.mkdir(parents=True)
        with self.assertRaisesRegex(RuntimeError,"Managed label already exists"):
            own.adopt(self.reopen())

    def test_ready_record_requires_exact_identity(self):
        own.adopt(self.reopen())
        b.atomic(self.dest/"identity.json",dict(self.ident,source=str(self.root/"unreviewed")))
        with self.assertRaisesRegex(RuntimeError,"Adopted identity mismatch"):
            tx.deployment_path("fixture")

    def test_interrupted_record_publication_does_not_poison_inventory(self):
        original=Path.rename
        def interrupted(path,target):
            if target==self.entry:raise OSError("injected publication failure")
            return original(path,target)
        with patch.object(Path,"rename",interrupted),self.assertRaisesRegex(OSError,"injected publication"):
            own.adopt(self.reopen())
        self.assertFalse(self.entry.exists())
        self.assertIsNone(b.managed_deployment(self.eid))
        self.assertEqual(len(list((self.new/"adoption-preparations").iterdir())),1)
        self.assertEqual(own.adopt(self.reopen())["phase"],"ready")
        self.assertEqual(b.managed_deployment(self.eid),self.dest)

    def test_guarded_ownership_refuses_removed_barrier(self):
        import legacy_guard as lg
        guard=lg.Guard(self.old,"fixture",self.eid,self.new/"migrations"/self.eid/"guard.json")
        b.atomic(self.src/"config.json",{"extension_id":self.eid})
        guard.acquire()
        # Bind the verified disposable receipt to the exact guard, mirroring
        # a guarded dispatch. Other tests cover actual guarded dispatch.
        obj=self.reopen();obj.guard=guard;obj.binding["guard"]=guard.reference()
        journal=b.read(obj.path);journal["binding"]=obj.binding;b.atomic(obj.path,journal)
        ready=own.adopt(obj)
        self.assertEqual(ready["guard"],guard.reference())
        with tx.lock(self.dest):pass
        (guard.locks[0]/"owner.json").unlink();guard.locks[0].rmdir()
        with self.assertRaisesRegex(RuntimeError,"barrier not established"):tx.deployment_path("fixture")
        with self.assertRaisesRegex(RuntimeError,"barrier not established"):tx.lock(self.dest).__enter__()
