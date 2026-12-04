"""Deferred migration publication and interruption boundaries."""
from pathlib import Path
import unittest
from unittest.mock import patch
import test_transaction as fixture
import bridge as b
import stage as st
import transaction as tx
import migration as m
import application_policy as policy

class MigrationTests(unittest.TestCase):
    setUp=fixture.TransactionTests.setUp
    write=fixture.TransactionTests.write

    def setup_migration(self):
        # Establish a reviewed declared predecessor through ordinary staging.
        b.atomic(self.source/policy.NAME,{"schema":1,"storage_format":"legacy","activation":"ordinary"})
        self.old=st.stage("fixture",self.source)
        with tx.lock(self.dest),patch.object(tx,"wait_connected",return_value={"build":self.old["build"]}),patch.object(b,"_reload_locked",return_value={"runtime_verified":True,"id":self.old["id"],"build":self.old["build"]}):
            tx.activate(self.dest,tx.journal(self.dest),5)
        self.old=b.read(self.dest/"staged.json")
        self.write("indexed")
        b.atomic(self.source/policy.NAME,{"schema":1,"storage_format":"indexed","activation":"migration"})
        self.tid="a"*32
        req={"operation":"prepare","nonce":"b"*32,"transaction_id":self.tid,"boot":"c"*32,"build":self.old["build"],"expires":2000}
        receipt={k:v for k,v in req.items() if k!="expires"}
        receipt.update(extension_id=self.old["id"],outcome="prepared",seen=1999)
        self.proof={"request":req,"receipt":receipt}
        for mod,attr,value in ((m,"preparation",self.proof),(b,"managed_deployment",self.dest)):
            p=patch.object(mod,attr,return_value=value);p.start();self.addCleanup(p.stop)
        self.candidate=st.stage("fixture",self.source,migration_transaction=self.tid)
        self.digest=self.candidate["artifact"]["artifact_sha256"]

    def test_deferred_and_explicit_publish(self):
        self.setup_migration()
        self.assertFalse(self.candidate["published"])
        tx.verify(self.dest,self.dest/"extension",self.old)
        self.assertFalse((self.dest/"previous").exists())
        self.assertEqual(m.load(self.dest)["phase"],"deferred")
        with self.assertRaisesRegex(RuntimeError,"Migration transaction retained"):tx.journal(self.dest)
        with self.assertRaisesRegex(RuntimeError,"Stale migration binding"):m.publish("fixture",self.tid,"f"*64)
        result=m.publish("fixture",self.tid,self.digest)
        self.assertEqual(result["state"],"published")
        self.assertFalse(result["runtime_verified"])
        tx.verify(self.dest,self.dest/"extension",self.candidate["artifact"])
        tx.verify(self.dest,self.dest/"previous",self.old)
        self.assertEqual(m.publish("fixture",self.tid,self.digest),result)
        with self.assertRaisesRegex(RuntimeError,"Migration transaction retained"):tx.execute("rollback","fixture",5)

    def test_changed_preparation_refused_before_publication(self):
        self.setup_migration()
        m.preparation.return_value={"changed":True}
        with self.assertRaisesRegex(RuntimeError,"Preparation evidence changed"):m.publish("fixture",self.tid,self.digest)
        tx.verify(self.dest,self.dest/"extension",self.old)
        self.assertEqual(m.load(self.dest)["phase"],"deferred")

    def test_interruption_before_candidate_rename(self):
        self.setup_migration()
        rename=Path.rename
        def fail(path,target):
            if path.name.startswith("staging-"):raise OSError("injected rename")
            return rename(path,target)
        with patch.object(Path,"rename",fail),self.assertRaisesRegex(OSError,"injected rename"):
            m.publish("fixture",self.tid,self.digest)
        self.assertEqual(m.load(self.dest)["phase"],"publishing")
        self.assertFalse((self.dest/"extension").exists())
        tx.verify(self.dest,self.dest/"previous",self.old)
        with self.assertRaisesRegex(RuntimeError,"Migration transaction retained"):tx.execute("recover","fixture",5)
        m.preparation.return_value={"changed":True}
        with self.assertRaisesRegex(RuntimeError,"Preparation evidence changed"):m.publish("fixture",self.tid,self.digest)
        m.preparation.return_value=self.proof
        self.assertEqual(m.publish("fixture",self.tid,self.digest)["state"],"published")

    def test_interruption_after_candidate_rename(self):
        self.setup_migration()
        atomic=b.atomic
        def fail(path,obj):
            if path==self.dest/"staged.json":raise OSError("injected metadata")
            return atomic(path,obj)
        with patch.object(b,"atomic",side_effect=fail),self.assertRaisesRegex(OSError,"injected metadata"):
            m.publish("fixture",self.tid,self.digest)
        self.assertEqual(m.load(self.dest)["phase"],"publishing")
        tx.verify(self.dest,self.dest/"extension",self.candidate["artifact"])
        # Old worker may already have disappeared. Disk reconciliation alone
        # can finish publication, never imply application health or reload.
        m.preparation.side_effect=RuntimeError("old worker gone")
        result=m.publish("fixture",self.tid,self.digest)
        self.assertFalse(result["runtime_verified"])
        self.assertEqual(m.load(self.dest)["phase"],"published")
        tx.verify(self.dest,self.dest/"previous",self.old)

    def test_tampered_candidate_refused(self):
        self.setup_migration()
        j=m.load(self.dest)
        (self.dest/j["work"]/"worker.js").write_text("// changed")
        with self.assertRaisesRegex(RuntimeError,"Artifact digest mismatch"):m.publish("fixture",self.tid,self.digest)
        tx.verify(self.dest,self.dest/"extension",self.old)
        self.assertEqual(m.load(self.dest)["phase"],"deferred")

    def test_persisted_receipt_identity_and_schema(self):
        self.setup_migration()
        j=m.load(self.dest)
        receipt=j["preparation"]["receipt"]
        for change in ({"extension_id":"p"*32},{"extra":"unrecognized"}):
            with self.subTest(change=change):
                modified=dict(j,preparation=dict(j["preparation"],receipt=dict(receipt,**change)))
                b.atomic(self.dest/"transaction.json",modified)
                with self.assertRaisesRegex(RuntimeError,"Invalid persisted preparation"):m.load(self.dest)

    def test_real_preparation_mailbox_separation(self):
        import application as app
        import lifecycle
        import time
        channel=self.root/"channel";channel.mkdir()
        req={"operation":"prepare","nonce":"1"*32,"transaction_id":"2"*32,"boot":"3"*32,"build":self.old["build"],"expires":int(time.time())+30}
        receipt={k:v for k,v in req.items() if k!="expires"};receipt.update(extension_id=self.old["id"],outcome="prepared",seen=int(time.time()))
        live={"connected":True,"extension_id":self.old["id"],"boot":req["boot"],"build":req["build"]}
        b.atomic(channel/app.REQUEST,req);b.atomic(channel/app.RECEIPT,receipt)
        with patch.object(b,"managed_deployment",return_value=self.dest),patch.object(b,"enrolled",return_value=channel),patch.object(lifecycle,"load",return_value=None),patch.object(b,"status_at",return_value=live):
            self.assertEqual(m.preparation(self.dest,self.old["id"],req["transaction_id"],req["build"]),{"request":req,"receipt":receipt})
            for name in ("request.json","retiring.json","command.lock"):
                path=channel/name;path.touch()
                with self.assertRaisesRegex(RuntimeError,"Conflicting native operation"):m.preparation(self.dest,self.old["id"],req["transaction_id"],req["build"])
                path.unlink()
