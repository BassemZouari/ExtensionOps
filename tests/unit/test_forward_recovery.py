"""Compatible fallback and forward publication interruption tests."""
from pathlib import Path
import unittest
from unittest.mock import patch
import test_migration_runtime as fixture
import application as app
import application_policy as policy
import bridge as b
import forward_recovery as fr
import migration as m
import migration_runtime as mr
import migration_finalize as mf
import stage as st
import transaction as tx

class ForwardTests(unittest.TestCase):
    setUp=fixture.RuntimeTests.setUp
    write=fixture.RuntimeTests.write
    setup_migration=fixture.RuntimeTests.setup_migration
    ready=fixture.RuntimeTests.ready
    execute=fixture.RuntimeTests.execute
    record=fixture.RuntimeTests.record
    replacement=fixture.RuntimeTests.replacement
    receipt=fixture.RuntimeTests.receipt

    def rejected(self):
        self.ready();self.execute("activate");self.replacement();self.execute("observe");self.execute("health")
        b.atomic(self.channel/app.RECEIPT,self.receipt("failed"))
        self.current["migration_activate"]=True
        self.original=m.load(self.dest)
        self.write("compatible recovery")
        b.atomic(self.source/policy.NAME,{"schema":1,"storage_format":"indexed","activation":"ordinary"})
    def defer(self):
        self.fallback=st.stage("fixture",self.source,forward_transaction=self.tid)["artifact"]
    def publish(self):
        return fr.publish("fixture",self.tid,self.fallback["artifact_sha256"])

    def test_wrong_format_and_unhealthy_sender_refused(self):
        self.rejected()
        b.atomic(self.source/policy.NAME,{"schema":1,"storage_format":"legacy","activation":"ordinary"})
        with self.assertRaisesRegex(RuntimeError,"target storage format"):self.defer()
        b.atomic(self.source/policy.NAME,{"schema":1,"storage_format":"indexed","activation":"ordinary"})
        self.current["migration_activate"]=False
        with self.assertRaisesRegex(RuntimeError,"Current cooperating worker"):self.defer()
        self.assertFalse(fr.path(self.dest,self.tid).exists())
        tx.verify(self.dest,self.dest/"extension",self.original["new"])

    def test_exact_fallback_and_sender_binding(self):
        self.rejected();self.defer()
        tx.verify(self.dest,self.dest/"extension",self.original["new"])
        with self.assertRaisesRegex(RuntimeError,"Stale fallback binding"):fr.publish("fixture",self.tid,"f"*64)
        self.assertEqual(self.publish()["state"],"fallback_published")
        self.assertEqual(self.publish()["state"],"fallback_published")
        j=m.load(self.dest)
        self.assertEqual(j["new"],self.fallback)
        self.assertEqual(j["old"],self.original["old"])
        tx.verify(self.dest,self.dest/"previous",j["old"])
        tx.verify(self.dest,self.dest/"history"/(self.tid+"-migration-failed"),self.original["new"])
        self.assertEqual(mr.execute("activate","fixture",self.tid,self.fallback["artifact_sha256"])["state"],"activation_dispatched")
        a=mr.load(self.dest,j)["activation"]
        self.assertEqual(a["build"],self.original["new"]["build"])
        self.assertEqual(a["boot"],self.current["boot"])
        with self.assertRaisesRegex(RuntimeError,"Migration transaction retained"):tx.execute("rollback","fixture",5)

    def test_interrupted_fallback_rename_recovers_only_with_current_sender(self):
        self.rejected();self.defer()
        rename=Path.rename
        def fail(path,target):
            if path.name.startswith("staging-"):raise OSError("injected rename")
            return rename(path,target)
        with patch.object(Path,"rename",fail),self.assertRaisesRegex(OSError,"injected rename"):self.publish()
        self.assertEqual(fr.load(self.dest,self.tid)["phase"],"publishing")
        self.assertFalse((self.dest/"extension").exists())
        self.current["connected"]=False
        with self.assertRaisesRegex(RuntimeError,"Current cooperating worker"):self.publish()
        self.current["connected"]=True
        self.assertEqual(self.publish()["state"],"fallback_published")

    def test_interrupted_publication_after_runtime_unlink(self):
        self.rejected();self.defer()
        atomic=b.atomic
        def fail(path,obj):
            if path==self.dest/"transaction.json" and "forward" in obj:raise OSError("injected journal")
            return atomic(path,obj)
        with patch.object(b,"atomic",side_effect=fail),self.assertRaisesRegex(OSError,"injected journal"):self.publish()
        self.assertFalse((self.dest/mr.NAME).exists())
        self.current["connected"]=False
        self.assertEqual(self.publish()["state"],"fallback_published")
        tx.verify(self.dest,self.dest/"extension",self.fallback)
        self.assertEqual(fr.load(self.dest,self.tid)["phase"],"published")
