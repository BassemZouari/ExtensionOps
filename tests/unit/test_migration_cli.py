"""Local migration CLI phase binding and read-only status."""
import unittest
from unittest.mock import patch
import test_migration_runtime as fixture
import migration_cli as cli
import migration_runtime as mr
import application as app
import bridge as b
import transaction as tx

class CliTests(unittest.TestCase):
    setUp=fixture.RuntimeTests.setUp
    write=fixture.RuntimeTests.write
    setup_migration=fixture.RuntimeTests.setup_migration
    ready=fixture.RuntimeTests.ready
    execute=fixture.RuntimeTests.execute
    record=fixture.RuntimeTests.record
    replacement=fixture.RuntimeTests.replacement
    receipt=fixture.RuntimeTests.receipt

    def call(self,action,**kw):
        return cli.execute(action,"fixture",self.eid,self.tid,**kw)

    def test_status_never_advances_receipts(self):
        self.ready();self.execute("activate");self.replacement()
        before=(self.dest/mr.NAME).read_bytes()
        self.assertEqual(self.call("status")["runtime_phase"],"activation_intent")
        self.assertEqual((self.dest/mr.NAME).read_bytes(),before)
        self.assertTrue(self.call("observe-runtime",digest=self.digest)["runtime_verified"])
        self.assertEqual(self.call("status")["runtime_phase"],"runtime_verified")

    def test_explicit_id_transaction_and_digest_required(self):
        self.ready()
        with self.assertRaisesRegex(RuntimeError,"Managed identity mismatch"):
            cli.execute("activate","fixture","p"*32,self.tid,digest=self.digest)
        with self.assertRaisesRegex(RuntimeError,"Different migration transaction"):
            cli.execute("status","fixture",self.eid,"f"*32)
        with self.assertRaisesRegex(RuntimeError,"Exact candidate digest"):
            self.call("activate")
        with self.assertRaisesRegex(RuntimeError,"Stale or unpublished migration"):
            self.call("activate",digest="f"*64)
        with self.assertRaisesRegex(RuntimeError,"Source required only"):
            self.call("status",source=self.source)
        self.assertIsNone(self.record())
        self.assertEqual(app.read_request(self.channel),self.proof["request"])

    def test_cancellation_cannot_cross_publication(self):
        self.ready()
        with self.assertRaisesRegex(RuntimeError,"Migration transaction retained"):
            self.call("cancel-preparation",build=self.old["build"])
        self.assertIsNotNone(app.read_request(self.channel))
        self.assertTrue((self.dest/"transaction.json").exists())

    def test_stage_and_prepare_dispatch_exact_identity(self):
        self.ready()
        with patch.object(cli.st,"stage",return_value={"state":"deferred"}) as stage:
            self.call("defer",source=self.source)
            stage.assert_called_once_with("fixture",self.source,migration_transaction=self.tid,expected_eid=self.eid)
        with patch.object(cli.app,"execute",return_value={"state":"dispatched"}) as prepare:
            self.call("prepare",build=self.old["build"])
            prepare.assert_called_once_with("prepare","fixture",self.tid,self.old["build"],30,expected_eid=self.eid,migration=True)
