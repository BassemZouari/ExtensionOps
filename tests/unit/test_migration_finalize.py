"""Exact resume evidence and interruption-safe migration finalization."""
from pathlib import Path
import unittest
from unittest.mock import patch
import test_migration_runtime as fixture
import application as app
import bridge as b
import migration_finalize as mf
import migration_runtime as mr
import migration as m
import transaction as tx

class FinalizationTests(unittest.TestCase):
    setUp=fixture.RuntimeTests.setUp
    write=fixture.RuntimeTests.write
    setup_migration=fixture.RuntimeTests.setup_migration
    ready=fixture.RuntimeTests.ready
    execute=fixture.RuntimeTests.execute
    record=fixture.RuntimeTests.record
    replacement=fixture.RuntimeTests.replacement
    receipt=fixture.RuntimeTests.receipt

    def healthy(self):
        self.ready();self.execute("activate");self.replacement();self.execute("observe");self.execute("health")
        b.atomic(self.channel/app.RECEIPT,self.receipt())
        self.assertTrue(self.execute("observe")["application_healthy"])
        self.current["migration_resume"]=True

    def finalize(self,action):
        return mf.execute(action,"fixture",self.tid,self.digest,10)

    def final_record(self):
        return mf.load(self.dest,self.tid,self.digest)

    def resumed(self):
        self.healthy();self.finalize("resume")
        q=self.final_record()["resume"]
        receipt={k:v for k,v in q.items() if k!="expires"}
        receipt.update(extension_id=self.eid,outcome="resumed",seen=q["expires"]-1)
        b.atomic(self.channel/app.RECEIPT,receipt)
        self.assertEqual(self.finalize("observe")["state"],"resumed")

    def test_requires_current_health_and_resume_hook(self):
        self.healthy()
        self.current["migration_resume"]=False
        with self.assertRaisesRegex(RuntimeError,"advertise migration resume"):self.finalize("resume")
        self.assertIsNone(self.final_record())
        self.current["migration_resume"]=True;self.current["boot"]="f"*32
        with self.assertRaisesRegex(RuntimeError,"Current exact health"):self.finalize("resume")
        self.assertIsNone(self.final_record())

    def test_interrupted_resume_dispatch_never_replays(self):
        self.healthy()
        atomic=b.atomic
        def fail(path,obj):
            if path==self.channel/app.REQUEST:raise OSError("injected mailbox")
            return atomic(path,obj)
        with patch.object(b,"atomic",side_effect=fail),self.assertRaisesRegex(OSError,"injected mailbox"):self.finalize("resume")
        self.assertEqual(self.final_record()["phase"],"resume_intent")
        self.assertEqual(self.finalize("commit")["state"],"resume_uncertain")
        with self.assertRaisesRegex(RuntimeError,"already recorded"):self.finalize("resume")
        self.assertEqual(app.read_request(self.channel),self.record()["health"])

    def test_failed_or_foreign_receipt_keeps_transaction(self):
        self.healthy();self.finalize("resume")
        q=self.final_record()["resume"];r={k:v for k,v in q.items() if k!="expires"}
        r.update(extension_id=self.eid,outcome="failed",seen=q["expires"]-1)
        b.atomic(self.channel/app.RECEIPT,r)
        self.assertEqual(self.finalize("commit")["state"],"resume_failed")
        b.atomic(self.channel/app.RECEIPT,dict(r,outcome="resumed",nonce="e"*32))
        self.assertEqual(self.finalize("commit")["state"],"resume_uncertain")
        self.assertTrue((self.dest/"transaction.json").exists())
        self.assertTrue((self.channel/app.REQUEST).exists())

    def test_interruption_after_archive_before_metadata(self):
        self.resumed()
        atomic=b.atomic
        def fail(path,obj):
            if path==self.dest/"staged.json":raise OSError("injected metadata")
            return atomic(path,obj)
        with patch.object(b,"atomic",side_effect=fail),self.assertRaisesRegex(OSError,"injected metadata"):self.finalize("commit")
        self.assertTrue((self.dest/"history"/(self.tid+"-migration-legacy")).exists())
        self.assertFalse((self.dest/"previous").exists())
        self.current={"connected":False}
        self.assertEqual(self.finalize("commit")["state"],"committed")
        self.assertIsNone(tx.journal(self.dest))
        self.assertTrue(self.finalize("observe")["historical"])

    def test_interruption_after_commit_receipt_before_unlink(self):
        self.resumed()
        unlink=Path.unlink
        def fail(path,*args,**kwargs):
            if path==self.dest/"transaction.json":raise OSError("injected unlink")
            return unlink(path,*args,**kwargs)
        with patch.object(Path,"unlink",fail),self.assertRaisesRegex(OSError,"injected unlink"):self.finalize("commit")
        self.assertEqual(self.final_record()["phase"],"committed")
        self.assertIsNone(app.read_request(self.channel))
        with self.assertRaisesRegex(RuntimeError,"Migration transaction retained"):tx.journal(self.dest)
        self.assertEqual(self.finalize("commit")["state"],"committed")
        self.assertIsNone(tx.journal(self.dest))
        self.assertFalse((self.dest/mr.NAME).exists())
        self.assertTrue(self.finalize("observe")["historical"])
