"""Crash-boundary tests for durable native handoff (no live enrollment)."""
import base64
import hashlib
import json
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"src/extensionops"))
import handoff as h
import bridge as b
import transaction as tx

class HandoffTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.old=self.root/"legacy";self.new=self.root/"new"
        self.artifact=self.old/"deployments"/"fixture"/"extension"
        self.artifact.mkdir(parents=True)
        key=base64.b64encode(b"synthetic fixture public key").decode()
        self.eid="".join(chr(97+int(c,16)) for c in hashlib.sha256(base64.b64decode(key)).hexdigest()[:32])
        self.build="a"*64
        (self.artifact/"manifest.json").write_text(json.dumps({"manifest_version":3,"key":key}),encoding="utf8")
        self.wrapper=self.artifact/h.WRAPPER
        self.old_wrapper=('const HOST = "'+h.NAMES[0]+self.eid+'";\nconst BUILD = "'+self.build+'";').encode()
        self.new_wrapper=b.render(self.eid,self.build).encode()
        self.wrapper.write_bytes(self.old_wrapper)
        self.src=self.old/"channels"/self.eid;self.dst=self.new/"channels"/self.eid
        self.src.mkdir(parents=True);self.dst.mkdir(parents=True)
        self.path=self.root/"handoffs"/"forward.json"
        self.before={"extension_id":self.eid,"connected":True,"build":self.build,"boot":"a"*32}
        self.status={self.src:self.before,self.dst:{"connected":False}}
        self.busy={self.src:True,self.dst:False}
        for p in (patch.object(h,"endpoint",side_effect=lambda root,*_:self.src if root==self.old else self.dst),
                  patch.object(b,"status_at",side_effect=lambda p,eid:self.status[p]),
                  patch.object(b,"lease_busy",side_effect=lambda p:self.busy[p])):
            p.start();self.addCleanup(p.stop)

    def reopen(self):
        return h.Handoff(self.path,self.artifact,self.eid,self.build,self.old,self.new,*h.NAMES)

    def receive(self,req):
        self.status[self.src]={"connected":False}
        self.busy[self.src]=False
        self.status[self.dst]={"extension_id":self.eid,"connected":True,"build":self.build,"boot":"b"*32,"ack":req["nonce"]}
        self.busy[self.dst]=True

    def test_crash_before_wrapper_write_never_replays(self):
        with patch.object(h,"replace_wrapper",side_effect=OSError("injected")),self.assertRaises(OSError):
            self.reopen().dispatch(self.new_wrapper)
        self.assertEqual(self.wrapper.read_bytes(),self.old_wrapper)
        self.assertEqual(self.reopen().observe()["state"],"uncertain")
        self.assertFalse((self.src/"request.json").exists())
        with self.assertRaisesRegex(RuntimeError,"observe only"):self.reopen().dispatch(self.new_wrapper)

    def test_crash_before_publication_never_replays(self):
        atomic=b.atomic
        def fail(path,obj):
            if path.name=="request.json":raise OSError("injected")
            return atomic(path,obj)
        with patch.object(b,"atomic",side_effect=fail),self.assertRaises(OSError):
            self.reopen().dispatch(self.new_wrapper)
        self.assertEqual(self.wrapper.read_bytes(),self.new_wrapper)
        self.assertEqual(self.reopen().observe()["state"],"uncertain")
        self.assertFalse((self.src/"request.json").exists())
        with self.assertRaisesRegex(RuntimeError,"observe only"):self.reopen().dispatch(self.new_wrapper)

    def test_exact_receiver_and_durable_receipt_cleanup(self):
        req=self.reopen().dispatch(self.new_wrapper)
        self.receive(req)
        self.assertEqual(self.reopen().observe()["state"],"pending")
        self.status[self.dst]["ack"]="c"*32
        self.assertEqual(self.reopen().observe()["state"],"uncertain")
        self.status[self.dst]["ack"]=req["nonce"]
        self.busy[self.src]=True
        self.assertEqual(self.reopen().observe()["state"],"uncertain")
        self.busy[self.src]=False
        with patch.object(h.time,"time",return_value=req["expires"]+1):
            obj=self.reopen()
            with patch.object(obj,"finish_sender",side_effect=OSError("injected")),self.assertRaises(OSError):
                obj.observe()
            self.assertEqual(self.reopen().load()["phase"],"verified")
            self.status[self.dst]={"connected":False}
            receipt=self.reopen().observe()
            self.assertTrue(receipt["historical"])
            self.assertEqual(receipt["request"],req)
            self.assertFalse((self.src/"request.json").exists())
            self.assertEqual(b.read(self.src/"last-request.json")["state"],"expired_uncertain")

    def test_modified_artifact_and_foreign_request_refused(self):
        req=self.reopen().dispatch(self.new_wrapper)
        self.receive(req)
        p=self.artifact/"unreviewed";p.write_text("modified")
        with self.assertRaisesRegex(RuntimeError,"Artifact diverged"):self.reopen().observe()
        p.unlink()
        b.atomic(self.src/"request.json",dict(req,nonce="f"*32))
        with self.assertRaisesRegex(RuntimeError,"Sending request mismatch"):self.reopen().observe()
        self.assertEqual(b.read(self.src/"request.json")["nonce"],"f"*32)

    def test_wrong_receiver_identity_rejected_before_mutation(self):
        with self.assertRaisesRegex(RuntimeError,"Wrapper identity mismatch"):
            self.reopen().dispatch(self.old_wrapper)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.wrapper.read_bytes(),self.old_wrapper)

    def test_candidate_digest_exact(self):
        old=tx.digest_tree(self.artifact)
        req=self.reopen().dispatch(self.new_wrapper)
        j=self.reopen().load()
        self.assertEqual(j["old_digest"],old)
        self.assertEqual(j["new_digest"],tx.digest_tree(self.artifact))
        self.assertEqual(j["request"],req)

    def test_path_binding_refuses_unrelated_artifact(self):
        with self.assertRaisesRegex(RuntimeError,"Exact legacy deployment path"):
            h.Handoff(self.path,self.root/"unrelated",self.eid,self.build,self.old,self.new,*h.NAMES)

    def test_receiving_request_blocks_reconciliation(self):
        req=self.reopen().dispatch(self.new_wrapper)
        self.receive(req)
        b.atomic(self.dst/"request.json",dict(req,nonce="f"*32))
        with self.assertRaisesRegex(RuntimeError,"Unexpected receiving request"):
            self.reopen().observe()
        self.assertEqual(self.reopen().load()["phase"],"intent")
