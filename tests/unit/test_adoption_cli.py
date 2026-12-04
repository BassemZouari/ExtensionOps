"""Adoption preflight and durable binding regressions (no real registry writes)."""
import base64
import hashlib
from pathlib import Path
import tempfile
import unittest
import time
from unittest.mock import patch
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"src/extensionops"))
import adoption_cli as a
import bridge as b
import stage as st
import transaction as tx

REAL_STATUS_AT=b.status_at

class AdoptionTests(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory();self.addCleanup(d.cleanup)
        self.root=Path(d.name);self.runtime=self.root/"runtime";self.legacy=self.root/"legacy"
        self.dest=self.legacy/"deployments"/"fixture";self.artifact=self.dest/"extension"
        self.artifact.mkdir(parents=True)
        self.source=self.root/"source";self.source.mkdir()
        (self.source/"worker.js").write_bytes(b"fixture")
        self.build=tx.digest_tree(self.source)
        key=base64.b64encode(b"fixture key").decode();self.eid=st.identity(key)
        self.channel=self.legacy/"channels"/self.eid;self.channel.mkdir(parents=True)
        b.atomic(self.channel/"config.json",{"extension_id":self.eid})
        b.atomic(self.dest/"identity.json",{"key":key,"id":self.eid,"source":str(self.source)})
        b.atomic(self.dest/"staged.json",{"id":self.eid,"deployment":"fixture","build":self.build,"path":str(self.artifact)})
        (self.artifact/"local-dev-reload.js").write_text('const HOST = "local.agents.dev_reload.'+self.eid+'"; const BUILD = "'+self.build+'";',encoding="utf8")
        self.digest=tx.digest_tree(self.artifact);self.tid="a"*32
        self.plan=self.runtime/"migrations"/self.eid/"adoption-plan.json"
        self.previous=self.dest/"previous";self.previous.mkdir();(self.previous/"prior").write_bytes(b"retained")
        host=self.root/"Host.exe";host.write_bytes(b"synthetic host")
        for obj,name,value in ((b,"ROOT",self.runtime),(b,"CHANNELS",self.runtime/"channels"),
            (b,"HOST_BINARY",host),(b,"registration",None),(b,"managed_deployment",None),
            (a,"installed_runtime",self.root),(a.h,"endpoint",self.channel),(a.lc,"registry_state","absent")):
            p=patch.object(obj,name,return_value=value) if callable(getattr(obj,name)) else patch.object(obj,name,value)
            p.start();self.addCleanup(p.stop)
    def call(self,action,**kw):
        args=dict(action=action,label="fixture",eid=self.eid,tid=self.tid,legacy=self.legacy,
                  build=self.build,digest=self.digest,source=self.source,confirm=True)
        args.update(kw);return a.execute(**args)
    def test_requires_confirmation_and_exact_source(self):
        with self.assertRaisesRegex(RuntimeError,"confirmation"):self.call("freeze",confirm=False)
        with self.assertRaisesRegex(RuntimeError,"Predecessor artifact changed"):self.call("freeze",digest="b"*64)
        self.assertFalse(self.plan.exists())
        self.assertEqual(self.call("status")["state"],"unrecorded")
        self.assertEqual(self.call("freeze")["state"],"frozen")
        self.assertEqual(self.call("freeze")["state"],"frozen")
        with self.assertRaisesRegex(RuntimeError,"binding mismatch"):self.call("status",tid="c"*32)
        with self.assertRaisesRegex(RuntimeError,"binding mismatch"):self.call("archive",digest="b"*64)
    def test_retained_archive_pinned_before_moving(self):
        self.call("freeze");(self.previous/"prior").write_bytes(b"altered")
        with self.assertRaisesRegex(RuntimeError,"Retained artifact differs"):self.call("archive")
        self.assertTrue(self.previous.exists())
        self.assertEqual((self.previous/"prior").read_bytes(),b"altered")
    def test_archive_and_abort_are_explicit(self):
        self.call("freeze");self.assertEqual(self.call("archive")["state"],"archived")
        self.assertEqual(self.call("archive")["state"],"archived")
        self.assertFalse(self.previous.exists())
        self.assertEqual(self.call("abort")["state"],"aborted")
        self.assertEqual(self.call("abort")["state"],"aborted")
        self.assertFalse((self.dest/"command.lock").exists())
        self.assertFalse((self.channel/"command.lock").exists())
        with self.assertRaisesRegex(RuntimeError,"advanced"):self.call("freeze")
    def test_source_drift_blocks_archive(self):
        self.call("freeze");(self.source/"worker.js").write_bytes(b"changed")
        with self.assertRaisesRegex(RuntimeError,"Reviewed source changed"):self.call("archive")
        self.assertTrue(self.previous.exists())

    def test_abort_retries_after_guard_release_and_failed_plan_save(self):
        self.call("freeze");self.call("archive")
        original=b.atomic
        def fail(path,obj):
            if path==self.plan and obj.get("phase")=="aborted":
                raise OSError("injected final abort save failure")
            return original(path,obj)
        with patch.object(b,"atomic",side_effect=fail),self.assertRaisesRegex(OSError,"final abort"):
            self.call("abort")
        status=self.call("status")
        self.assertEqual(status["state"],"archived")
        self.assertEqual(status["guard_phase"],"released")
        self.assertEqual(self.call("abort")["state"],"aborted")
        self.assertEqual(self.call("status")["guard_phase"],"released")

    def sibling(self,label="sibling",same_id=False,provision=True):
        dest=self.runtime/"deployments"/label
        artifact=dest/"extension";artifact.mkdir(parents=True)
        key=base64.b64encode(b"fixture key" if same_id else b"independent sibling").decode()
        sid=st.identity(key)
        b.atomic(dest/"identity.json",{"key":key,"id":sid,"source":str(self.source)})
        manifest={"manifest_version":3,"name":"Sibling","version":"1.0.0","key":key}
        b.atomic(artifact/"manifest.json",manifest)
        (artifact/"local-dev-reload.js").write_text('const HOST = "org.extensionops.dev_reload.'+sid+'"; const BUILD = "'+self.build+'";',encoding="utf8")
        b.atomic(dest/"staged.json",{"deployment":label,"id":sid,"path":str(artifact),"build":self.build,
                  "artifact_sha256":tx.digest_tree(artifact),"name":"Sibling","version":"1.0.0"})
        channel=self.runtime/"channels"/sid
        if provision:channel.mkdir(parents=True)
        return dest,sid,channel

    def admit_sibling(self,dest,sid,channel,live=None):
        for obj,name,side in (
            (a.h,"endpoint",lambda root,eid,namespace,*args: channel if eid==sid else self.channel),
            (b,"managed_deployment",lambda eid: dest if eid==sid else None),
            (b,"status_at",lambda *args: live or {"connected":False})):
            p=patch.object(obj,name,side_effect=side);p.start();self.addCleanup(p.stop)

    def test_committed_independent_sibling_admitted_without_mutation(self):
        dest,sid,channel=self.sibling()
        self.admit_sibling(dest,sid,channel,{"connected":True,"extension_id":sid,"boot":"b"*32,"build":self.build})
        before=tx.digest_tree(dest)
        self.assertEqual(self.call("freeze")["state"],"frozen")
        self.assertEqual(self.call("freeze")["state"],"frozen")
        self.assertEqual(tx.digest_tree(dest),before)
        self.assertTrue(channel.exists())

    def test_sibling_label_collision_rejected_before_intent(self):
        self.sibling(label="fixture")
        with self.assertRaisesRegex(RuntimeError,"label conflict"):self.call("freeze")
        self.assertFalse(self.plan.exists())

    def test_sibling_identity_collision_rejected_before_intent(self):
        self.sibling(same_id=True)
        with self.assertRaisesRegex(RuntimeError,"identity conflict"):self.call("freeze")
        self.assertFalse(self.plan.exists())

    def test_pending_sibling_deployment_refused(self):
        dest,sid,channel=self.sibling()
        self.admit_sibling(dest,sid,channel)
        for name in ("transaction.json","previous","command.lock","adoption.json"):
            with self.subTest(name=name):
                (dest/name).touch()
                with self.assertRaisesRegex(RuntimeError,"Pending receiving deployment|Receiving adoption"):self.call("freeze")
                self.assertFalse(self.plan.exists())
                (dest/name).unlink()

    def test_pending_sibling_native_request_refused(self):
        dest,sid,channel=self.sibling()
        self.admit_sibling(dest,sid,channel)
        for name in ("request.json","application-request.json","retiring.json","command.lock"):
            with self.subTest(name=name):
                (channel/name).touch()
                with self.assertRaisesRegex(RuntimeError,"Pending receiving native"):self.call("freeze")
                self.assertFalse(self.plan.exists())
                (channel/name).unlink()

    def test_orphan_channel_refused(self):
        (self.runtime/"channels"/("p"*32)).mkdir(parents=True)
        with self.assertRaisesRegex(RuntimeError,"Unbound receiving channel"):self.call("freeze")
        self.assertFalse(self.plan.exists())

    def test_sibling_artifact_drift_refused(self):
        dest,sid,channel=self.sibling()
        self.admit_sibling(dest,sid,channel)
        (dest/"extension"/"changed").write_text("unexpected",encoding="utf8")
        with self.assertRaisesRegex(RuntimeError,"Artifact digest mismatch"):self.call("freeze")
        self.assertFalse(self.plan.exists())

    def test_sibling_worker_build_mismatch_refused(self):
        dest,sid,channel=self.sibling()
        self.admit_sibling(dest,sid,channel,{"connected":True,"extension_id":sid,"boot":"b"*32,"build":"f"*64})
        with self.assertRaisesRegex(RuntimeError,"worker build mismatch"):self.call("freeze")
        self.assertFalse(self.plan.exists())

    def test_lifecycle_and_other_migration_refused(self):
        (self.runtime/"lifecycle").mkdir(parents=True)
        (self.runtime/"lifecycle"/"unknown").touch()
        with self.assertRaisesRegex(RuntimeError,"Pending receiving lifecycle"):self.call("freeze")
        (self.runtime/"lifecycle"/"unknown").unlink()
        (self.runtime/"migrations"/("p"*32)).mkdir(parents=True)
        with self.assertRaisesRegex(RuntimeError,"Another migration"):self.call("freeze")
        self.assertFalse(self.plan.exists())

    def test_case_insensitive_sibling_collision_rejected_before_intent(self):
        self.sibling(label="Fixture")
        with self.assertRaisesRegex(RuntimeError,"label conflict|Invalid receiving deployment"):self.call("freeze")
        self.assertFalse(self.plan.exists())

    def test_retained_staging_refused(self):
        dest,sid,channel=self.sibling()
        self.admit_sibling(dest,sid,channel)
        (dest/("staging-"+"1"*32)).mkdir()
        with self.assertRaisesRegex(RuntimeError,"Retained receiving staging"):self.call("freeze")
        self.assertFalse(self.plan.exists())

    def test_sibling_worker_identity_mismatch_refused(self):
        dest,sid,channel=self.sibling()
        self.admit_sibling(dest,sid,channel,{"connected":True,"extension_id":self.eid,"boot":"b"*32,"build":self.build})
        with self.assertRaisesRegex(RuntimeError,"worker identity mismatch"):self.call("freeze")
        self.assertFalse(self.plan.exists())

    def test_sibling_metadata_binding_mismatch_refused(self):
        dest,sid,channel=self.sibling()
        self.admit_sibling(dest,sid,channel)
        path=dest/"staged.json";original=b.read(path)
        for key,value in (("id",self.eid),("deployment","fixture"),("path",str(self.artifact))):
            with self.subTest(key=key):
                b.atomic(path,dict(original,**{key:value}))
                with self.assertRaisesRegex(RuntimeError,"Metadata .* mismatch"):self.call("freeze")
                self.assertFalse(self.plan.exists())
        b.atomic(path,original)

    def test_missing_sibling_channel_refused(self):
        dest,sid,channel=self.sibling(provision=False)
        self.admit_sibling(dest,sid,channel)
        with self.assertRaisesRegex(RuntimeError,"Unbound receiving channel"):self.call("freeze")
        self.assertFalse(self.plan.exists())

    def test_busy_sibling_with_unverifiable_status_refused(self):
        dest,sid,channel=self.sibling()
        self.admit_sibling(dest,sid,channel)
        path=channel/"status.json"
        now=int(time.time())
        valid={"extension_id":sid,"boot":"b"*32,"build":self.build,"seen":now}
        with patch.object(b,"status_at",side_effect=REAL_STATUS_AT),patch.object(b,"lease_busy",return_value=True):
            for name,obj in (("missing",None),("malformed",[]),("stale",dict(valid,seen=now-60)),("wrong-id",dict(valid,extension_id=self.eid))):
                with self.subTest(name=name):
                    if path.exists():path.unlink()
                    if obj is not None:b.atomic(path,obj)
                    with self.assertRaisesRegex(RuntimeError,"uncertain status"):self.call("freeze")
                    self.assertFalse(self.plan.exists())
            b.atomic(path,valid)
            self.assertEqual(self.call("freeze")["state"],"frozen")

    def test_lease_transition_without_fresh_status_refused(self):
        dest,sid,channel=self.sibling()
        self.admit_sibling(dest,sid,channel)
        for observations in ((True,False),(False,True)):
            with self.subTest(observations=observations):
                with patch.object(b,"lease_busy",side_effect=observations):
                    with self.assertRaisesRegex(RuntimeError,"uncertain status"):self.call("freeze")
                self.assertFalse(self.plan.exists())
