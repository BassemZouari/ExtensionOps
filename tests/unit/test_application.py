"""Application maintenance evidence and compatibility preflight."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import test_transaction as fixture
import application as app
import application_policy as policy
import bridge as b
import transaction as tx
import stage as st

class PolicyTests(unittest.TestCase):
    setUp=fixture.TransactionTests.setUp
    write=fixture.TransactionTests.write
    def declaration(self,folder,fmt,activation="ordinary"):
        b.atomic(folder/policy.NAME,{"schema":1,"storage_format":fmt,"activation":activation})
    def test_migration_refused_without_installed_path_change(self):
        self.declaration(self.source,"indexed","migration")
        before=tx.digest_tree(self.dest/"extension")
        with self.assertRaisesRegex(RuntimeError,"migration requires"):st.stage("fixture",self.source)
        self.assertEqual(tx.digest_tree(self.dest/"extension"),before)
        self.assertIsNone(tx.journal(self.dest))
        self.assertFalse((self.dest/"previous").exists())
    def test_declared_compatibility_and_unknown_candidate(self):
        self.declaration(self.source,"legacy")
        new=st.stage("fixture",self.source)
        with tx.lock(self.dest),patch.object(tx,"wait_connected",return_value={"build":self.old["build"]}),patch.object(b,"_reload_locked",return_value={"runtime_verified":True,"id":new["id"],"build":new["build"]}):
            tx.activate(self.dest,tx.journal(self.dest),5)
        for fmt in ("indexed",None):
            self.write("new candidate")
            if fmt:self.declaration(self.source,fmt)
            else:(self.source/policy.NAME).unlink()
            with self.assertRaisesRegex(RuntimeError,"compatibility unknown or changed"):st.stage("fixture",self.source)
        self.assertIsNone(tx.journal(self.dest))
        tx.verify(self.dest,self.dest/"extension",new)
    def test_incompatible_rollback_declaration(self):
        self.declaration(self.dest/"extension","legacy")
        self.declaration(self.source,"indexed","migration")
        with self.assertRaisesRegex(RuntimeError,"Incompatible application rollback"):policy.rollback(self.dest/"extension",self.source)

    def test_undeclared_predecessor_not_safe_rollback(self):
        self.declaration(self.source,"legacy")
        new=st.stage("fixture",self.source)
        with tx.lock(self.dest),patch.object(tx,"wait_connected",return_value={"build":self.old["build"]}),patch.object(b,"_reload_locked",side_effect=RuntimeError("injected activation failure")):
            result=tx.activate(self.dest,tx.journal(self.dest),5)
            self.assertEqual(result["state"],"activating")
            self.assertIn("Incompatible application rollback",result["recovery_required"])
        tx.verify(self.dest,self.dest/"extension",new)
        tx.verify(self.dest,self.dest/"previous",self.old)
        self.assertEqual(tx.journal(self.dest)["phase"],"activating")

class ReceiptTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.channel=Path(tmp.name)
        self.eid="a"*32
        self.req={"operation":"prepare","nonce":"1"*32,"transaction_id":"2"*32,"boot":"3"*32,"build":"b"*64,"expires":int(time.time())+30}
        self.receipt=dict(self.req);self.receipt.pop("expires");self.receipt.update(extension_id=self.eid,outcome="prepared",seen=int(time.time()))
        self.live={"connected":True,"extension_id":self.eid,"boot":self.req["boot"],"build":self.req["build"]}
    def observe(self,receipt,current):
        b.atomic(self.channel/app.RECEIPT,receipt)
        with patch.object(b,"status_at",return_value=current):return app.observation(self.channel,self.eid,self.req)
    def test_exact_receipt_only(self):
        self.assertTrue(self.observe(self.receipt,self.live)["application_quiescence_claimed"])
        for key,value in (("nonce","9"*32),("transaction_id","9"*32),("boot","9"*32),("build","c"*64),("extension_id","b"*32),("seen",self.req["expires"]+1),("outcome","resumed")):
            with self.subTest(key=key):
                self.assertFalse(self.observe(dict(self.receipt,**{key:value}),self.live)["application_quiescence_claimed"])
    def test_restarted_or_disconnected_worker_not_quiesced(self):
        for current in (dict(self.live,boot="4"*32),dict(self.live,connected=False)):
            r=self.observe(self.receipt,current)
            self.assertEqual(r["state"],"uncertain");self.assertFalse(r["application_quiescence_claimed"]);self.assertIsNotNone(r["receipt"])
    def test_missing_hook_or_failure_not_quiesced(self):
        for outcome in ("unsupported","failed"):
            r=self.observe(dict(self.receipt,outcome=outcome),self.live)
            self.assertEqual(r["state"],outcome);self.assertFalse(r["application_quiescence_claimed"])
    def test_exact_request_schema(self):
        self.assertTrue(app.valid(self.req))
        self.assertFalse(app.valid(dict(self.req,expires=True)))
        self.assertFalse(app.valid(dict(self.req,operation="arbitrary")))
        self.assertFalse(app.valid(dict(self.req,extra="unexpected")))

    def test_receipt_read_sharing_conflict_retried_without_mutation(self):
        b.atomic(self.channel/app.RECEIPT,self.receipt)
        with patch.object(b,"read",side_effect=[PermissionError("sharing violation"),self.receipt]) as read,patch.object(b,"status_at",return_value=self.live),patch.object(b,"atomic") as mutate:
            self.assertTrue(app.observation(self.channel,self.eid,self.req)["application_quiescence_claimed"])
            self.assertEqual(read.call_count,2);mutate.assert_not_called()
        with patch.object(b,"read",side_effect=PermissionError("persistent access denial")),self.assertRaises(PermissionError):app.observation(self.channel,self.eid,self.req)
