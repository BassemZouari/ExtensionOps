"""Migration runtime mailbox interruption, receipt binding and failure tests."""
import unittest
from unittest.mock import patch
import test_migration as fixture
import application as app
import bridge as b
import migration as m
import migration_runtime as mr
import lifecycle
import transaction as tx

class RuntimeTests(unittest.TestCase):
    setUp=fixture.MigrationTests.setUp
    write=fixture.MigrationTests.write
    setup_migration=fixture.MigrationTests.setup_migration

    def ready(self):
        self.setup_migration()
        m.publish("fixture",self.tid,self.digest)
        self.channel=self.root/"migration-channel";self.channel.mkdir()
        self.eid=self.old["id"]
        self.current={"connected":True,"extension_id":self.eid,"boot":self.proof["request"]["boot"],
                      "build":self.old["build"],"migration_protocol":1,"migration_activate":True,"migration_health":False}
        b.atomic(self.channel/app.REQUEST,self.proof["request"])
        for mod,attr,value in ((b,"enrolled",self.channel),(lifecycle,"load",None)):
            p=patch.object(mod,attr,return_value=value);p.start();self.addCleanup(p.stop)
        p=patch.object(b,"status_at",side_effect=lambda *a:self.current);p.start();self.addCleanup(p.stop)
    def execute(self,action):
        return mr.execute(action,"fixture",self.tid,self.digest,10)
    def record(self):
        return mr.load(self.dest,m.load(self.dest))
    def replacement(self):
        a=self.record()["activation"]
        self.current=dict(self.current,boot="d"*32,build=self.candidate["artifact"]["build"],ack=a["nonce"],migration_activate=False,migration_health=True)
    def receipt(self,outcome="healthy"):
        h=self.record()["health"]
        r={k:v for k,v in h.items() if k!="expires"}
        r.update(extension_id=self.eid,outcome=outcome,seen=h["expires"]-1)
        return r

    def test_exact_activation_then_health(self):
        self.ready()
        self.assertEqual(self.execute("activate")["state"],"activation_dispatched")
        self.assertEqual(self.execute("observe")["state"],"activation_uncertain")
        self.replacement()
        self.current["ack"]="e"*32
        self.assertFalse(self.execute("observe")["runtime_verified"])
        self.replacement()
        self.assertTrue(self.execute("observe")["runtime_verified"])
        self.assertFalse(self.execute("health")["application_healthy"])
        r=self.receipt()
        b.atomic(self.channel/app.RECEIPT,dict(r,transaction_id="e"*32))
        self.assertFalse(self.execute("observe")["application_healthy"])
        b.atomic(self.channel/app.RECEIPT,r)
        self.assertTrue(self.execute("observe")["application_healthy"])
        self.assertEqual(self.record()["phase"],"healthy")
        self.current=dict(self.current,boot="f"*32)
        result=self.execute("observe")
        self.assertFalse(result["application_healthy"])
        self.assertFalse(result["runtime_verified"])

    def test_interrupted_activation_mailbox_no_replay(self):
        self.ready()
        atomic=b.atomic
        def fail(path,obj):
            if path==self.channel/app.REQUEST:raise OSError("injected mailbox")
            return atomic(path,obj)
        with patch.object(b,"atomic",side_effect=fail),self.assertRaisesRegex(OSError,"injected mailbox"):
            self.execute("activate")
        self.assertEqual(self.record()["phase"],"activation_intent")
        self.assertEqual(app.read_request(self.channel),self.proof["request"])
        self.assertEqual(self.execute("observe")["state"],"activation_uncertain")
        with self.assertRaisesRegex(RuntimeError,"already recorded"):self.execute("activate")
        self.assertEqual(app.read_request(self.channel),self.proof["request"])

    def test_interrupted_health_mailbox_no_replay(self):
        self.ready();self.execute("activate");self.replacement();self.execute("observe")
        atomic=b.atomic
        def fail(path,obj):
            if path==self.channel/app.REQUEST:raise OSError("injected mailbox")
            return atomic(path,obj)
        with patch.object(b,"atomic",side_effect=fail),self.assertRaisesRegex(OSError,"injected mailbox"):
            self.execute("health")
        self.assertEqual(self.record()["phase"],"health_intent")
        self.assertEqual(self.execute("observe")["state"],"health_uncertain")
        with self.assertRaisesRegex(RuntimeError,"observe only"):self.execute("health")
        self.assertEqual(app.read_request(self.channel),self.record()["activation"])

    def test_failed_health_retains_fence(self):
        self.ready();self.execute("activate");self.replacement();self.execute("observe");self.execute("health")
        b.atomic(self.channel/app.RECEIPT,self.receipt("failed"))
        result=self.execute("observe")
        self.assertEqual(result["state"],"health_failed")
        self.assertFalse(result["application_healthy"])
        self.assertTrue(result["maintenance_retained"])
        with self.assertRaisesRegex(RuntimeError,"Migration transaction retained"):tx.execute("rollback","fixture",5)
        self.assertEqual(self.record()["phase"],"health_intent")
        tx.verify(self.dest,self.dest/"previous",self.old)

    def test_old_protocol_refused_before_intent(self):
        self.ready()
        self.current.pop("migration_protocol")
        with self.assertRaisesRegex(RuntimeError,"migration protocol"):self.execute("activate")
        self.assertIsNone(self.record())
        self.assertEqual(app.read_request(self.channel),self.proof["request"])

    def test_unadvertised_hooks_refused_before_dispatch(self):
        self.ready();self.current["migration_activate"]=False
        with self.assertRaisesRegex(RuntimeError,"advertise migration activate"):self.execute("activate")
        self.assertIsNone(self.record())
        self.current["migration_activate"]=True;self.execute("activate");self.replacement();self.execute("observe")
        self.current["migration_health"]=False
        with self.assertRaisesRegex(RuntimeError,"advertise migration health"):self.execute("health")
        self.assertEqual(self.record()["phase"],"runtime_verified")

    def test_rebind_requires_exact_expired_activation_and_new_capable_boot(self):
        self.ready();self.execute("activate");self.replacement();self.execute("observe")
        original=self.record()
        mailbox=(self.channel/app.REQUEST).read_bytes()
        self.current=dict(self.current,boot="f"*32,migration_resume=True)
        with self.assertRaisesRegex(RuntimeError,"expired activation"):
            self.execute("rebind-runtime")
        with patch.object(mr.time,"time",return_value=original["activation"]["expires"]+1):
            for change,pattern in (({"ack":"e"*32},"acknowledgement"),({"build":"e"*64},"acknowledgement"),
                                   ({"connected":False},"acknowledgement"),({"migration_health":False},"capabilities"),
                                   ({"migration_resume":False},"capabilities"),({"boot":original["worker"]["boot"]},"differ")):
                saved=self.current
                self.current=dict(saved,**change)
                with self.subTest(change=change),self.assertRaisesRegex(RuntimeError,pattern):
                    self.execute("rebind-runtime")
                self.current=saved
                self.assertEqual(self.record(),original)
            self.assertEqual(self.execute("rebind-runtime")["state"],"runtime_rebound")
            self.assertEqual(self.record()["worker"]["boot"],"f"*32)
            history=self.dest/"history"/(self.tid+"-runtime-before-rebind-"+original["worker"]["boot"]+".json")
            self.assertEqual(b.read(history),original)
            self.assertEqual((self.channel/app.REQUEST).read_bytes(),mailbox)
            self.assertFalse(self.execute("observe")["application_healthy"])
            self.assertEqual(self.execute("health")["state"],"health_dispatched")
            self.assertEqual(self.record()["health"]["boot"],"f"*32)
            with self.assertRaisesRegex(RuntimeError,"before health"):
                self.execute("rebind-runtime")
            b.atomic(self.channel/app.RECEIPT,self.receipt())
            self.assertTrue(self.execute("observe")["application_healthy"])

    def test_rebind_interruption_preserves_history_and_never_writes_mailbox(self):
        self.ready();self.execute("activate");self.replacement();self.execute("observe")
        original=self.record();self.current=dict(self.current,boot="f"*32,migration_resume=True)
        mailbox=(self.channel/app.REQUEST).read_bytes()
        atomic=b.atomic
        def fail(path,obj):
            if path==self.dest/mr.NAME:raise OSError("injected rebind journal failure")
            return atomic(path,obj)
        with patch.object(mr.time,"time",return_value=original["activation"]["expires"]+1):
            with patch.object(b,"atomic",side_effect=fail),self.assertRaisesRegex(OSError,"injected rebind"):
                self.execute("rebind-runtime")
            self.assertEqual(self.record(),original)
            self.assertEqual((self.channel/app.REQUEST).read_bytes(),mailbox)
            self.assertEqual(self.execute("rebind-runtime")["state"],"runtime_rebound")
            self.assertEqual((self.channel/app.REQUEST).read_bytes(),mailbox)
