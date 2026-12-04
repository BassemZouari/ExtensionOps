"""Compatible fallback and forward publication interruption tests."""
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import sys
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

    def test_refusal_diagnostics_distinguish_exact_predicates_without_mutation(self):
        self.rejected()
        original=dict(self.current)
        journal=(self.dest/"transaction.json").read_bytes()
        request=(self.channel/app.REQUEST).read_bytes()
        runtime=self.record()
        cases=(
            (dict(original,connected=False),original,(False,True,True,True)),
            (dict(original,boot="f"*32),original,(True,False,True,True)),
            (original,dict(original,connected=False),(True,True,False,True)),
            (dict(original,migration_activate=False),original,(True,True,True,False)),
            ({"connected":False},original,(False,False,True,False)),
        )
        for outer,inner,expected in cases:
            with self.subTest(expected=expected):
                stream=io.StringIO()
                with patch.object(b,"status_at",side_effect=[outer,inner]) as status,redirect_stderr(stream):
                    with self.assertRaisesRegex(RuntimeError,"^Current cooperating worker with exact rejected health required$"):
                        fr.failure(self.dest,self.original,runtime)
                self.assertEqual(status.call_count,2)
                diagnostic=json.loads(stream.getvalue())
                self.assertEqual(diagnostic["event"],"forward_recovery_refused")
                self.assertEqual(diagnostic["checks"],dict(zip(("activation_acknowledged","worker_boot_matches",
                    "rejected_health_current","activate_hook_available"),expected)))
                self.assertTrue(all(type(v) is bool for v in diagnostic["checks"].values()))
                self.assertTrue(all(type(v) is bool for k,v in diagnostic.items() if k not in ("event","checks")))
                self.assertNotIn(self.eid,stream.getvalue())
                self.assertNotIn(self.tid,stream.getvalue())
                self.assertNotIn(original["ack"],stream.getvalue())
                self.assertNotIn(original["boot"],stream.getvalue())
                self.assertNotIn(original["build"],stream.getvalue())
                self.assertNotIn(str(self.dest),stream.getvalue())
                self.assertEqual((self.dest/"transaction.json").read_bytes(),journal)
                self.assertEqual((self.channel/app.REQUEST).read_bytes(),request)
                self.assertFalse(fr.path(self.dest,self.tid).exists())
                tx.verify(self.dest,self.dest/"extension",self.original["new"])
        self.assertEqual(fr.failure(self.dest,self.original,runtime),self.receipt("failed"))

    def test_refusal_diagnostic_failure_cannot_change_error_or_stdout(self):
        self.rejected()
        original=dict(self.current,migration_activate=False)
        journal=(self.dest/"transaction.json").read_bytes()
        request=(self.channel/app.REQUEST).read_bytes()
        runtime=self.record()
        class BrokenStream:
            def write(self,*args):raise OSError("diagnostic output unavailable")
        for stream in (None,BrokenStream()):
            with self.subTest(stream=type(stream).__name__):
                output=io.StringIO()
                with patch.object(b,"status_at",return_value=original) as status,patch.object(sys,"stderr",stream),redirect_stdout(output):
                    with self.assertRaisesRegex(RuntimeError,"^Current cooperating worker with exact rejected health required$"):
                        fr.failure(self.dest,self.original,runtime)
                self.assertEqual(status.call_count,2)
                self.assertEqual(output.getvalue(),"")
                self.assertEqual((self.dest/"transaction.json").read_bytes(),journal)
                self.assertEqual((self.channel/app.REQUEST).read_bytes(),request)
        self.assertFalse(fr.path(self.dest,self.tid).exists())
        tx.verify(self.dest,self.dest/"extension",self.original["new"])
