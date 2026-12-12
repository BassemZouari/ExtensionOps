"""Doctor must distinguish observations from proof and never mutate state."""
import base64
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"src/extensionops"))

import bridge as b
import doctor as d
import stage as st
import transaction as tx

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"e2e"))
from doctor_observations import doctor_connection_retryable

REAL_HOST_PROCESS=d.host_process
REAL_LEASE_BUSY=b.lease_busy


class DoctorTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.dest=self.root/"deployments"/"fixture"
        self.artifact=self.dest/"extension"
        self.artifact.mkdir(parents=True)
        self.key=base64.b64encode(b"fixture key").decode()
        self.eid=st.identity(self.key)
        self.ch=self.root/"channels"/self.eid
        self.ch.mkdir(parents=True)
        self.build="a"*64
        self.boot="b"*32
        self.meta={"deployment":"fixture","id":self.eid,"path":str(self.artifact),
                   "build":self.build,"version":"1.0","name":"fixture"}
        self.write(self.dest/"identity.json",{"id":self.eid,"key":self.key,"source":str(self.root/"source")})
        self.write(self.artifact/"manifest.json",{"manifest_version":3,"key":self.key,"name":"fixture","version":"1.0"})
        self.meta["artifact_sha256"]=tx.digest_tree(self.artifact)
        self.write(self.dest/"staged.json",self.meta)
        self.write(self.ch/"config.json",{"extension_id":self.eid})
        self.write(self.ch/"native-host.json",{"name":b.name(self.eid),
            "description":"Local development self-reload only","path":str(self.ch/"Host.exe"),
            "type":"stdio","allowed_origins":["chrome-extension://"+self.eid+"/"]})
        (self.ch/"Host.exe").write_bytes(b"fixture host")
        self.status={"extension_id":self.eid,"boot":self.boot,"build":self.build,"seen":100,"pid":123}
        self.write(self.ch/"status.json",self.status)
        for obj,name,val in [(b,"ROOT",self.root),(b,"CHANNELS",self.root/"channels")]:
            p=patch.object(obj,name,val);p.start();self.addCleanup(p.stop)
        for obj,name,val in [(d.lc,"registry_state","exact"),(b,"lease_busy",True),
                             (d,"host_process","image_matches"),(d.time,"time",101)]:
            p=patch.object(obj,name,return_value=val);p.start();self.addCleanup(p.stop)

    def write(self,path,obj):
        path.write_text(json.dumps(obj),encoding="utf8")

    def snapshot(self):
        return {p.relative_to(self.root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.root.rglob("*") if p.is_file()}

    def item(self):
        return d.report()["deployments"][0]

    def test_connected_not_application_health_and_no_mutation(self):
        before=self.snapshot()
        v=self.item()
        self.assertEqual(v["artifact"],"verified")
        self.assertEqual(v["native"]["connection"]["state"],"connected_observed")
        self.assertEqual(v["native"]["browser_enrollment"],"unknown")
        self.assertEqual(v["native"]["application_health"],"unknown")
        self.assertEqual(before,self.snapshot())

    def test_process_gone_with_stale_status(self):
        with patch.object(d.time,"time",return_value=120),patch.object(b,"lease_busy",return_value=False),patch.object(d,"host_process",return_value="pid_absent"):
            v=self.item()["native"]["connection"]
        self.assertEqual(v["heartbeat"]["state"],"stale")
        self.assertEqual(v["state"],"recorded_host_not_running")

    def test_busy_stale_not_connected(self):
        with patch.object(d.time,"time",return_value=120):
            self.assertEqual(self.item()["native"]["connection"]["state"],"stale_heartbeat_with_busy_lease")

    def test_transitions_and_pid_mismatch(self):
        with patch.object(b,"lease_busy",side_effect=[False,True]):
            self.assertEqual(self.item()["native"]["connection"]["state"],"uncertain_transition")
        with patch.object(d,"host_process",return_value="different_image"):
            self.assertEqual(self.item()["native"]["connection"]["state"],"uncertain_host")
        with patch.object(d,"host_process",return_value="different_image"),patch.object(b,"lease_busy",return_value=False):
            self.assertEqual(self.item()["native"]["connection"]["state"],"recorded_pid_reused_or_mismatched")

    def test_unknown_registration_not_proven_absence(self):
        with patch.object(d.lc,"registry_state",side_effect=PermissionError()):
            self.assertEqual(self.item()["native"]["connection"]["state"],"registration_unverified")

    def test_absent_and_conflicting_registration(self):
        for state in ("absent","empty","conflict"):
            with self.subTest(state=state),patch.object(d.lc,"registry_state",return_value=state):
                self.assertEqual(self.item()["native"]["connection"]["state"],"registration_problem")

    def test_wrong_config_no_native_probe(self):
        self.write(self.ch/"config.json",{"extension_id":"x"})
        with patch.object(d,"host_process") as probe:
            self.assertEqual(self.item()["native"]["connection"]["state"],"channel_unverified")
            probe.assert_not_called()

    def test_wrong_build(self):
        self.write(self.ch/"status.json",dict(self.status,build="c"*64))
        self.assertEqual(self.item()["native"]["connection"]["state"],"worker_build_mismatch")

    def test_invalid_future_missing_heartbeat(self):
        for status in (dict(self.status,seen=True),dict(self.status,pid=True),
                       dict(self.status,extension_id="a"*32),dict(self.status,seen=102)):
            self.write(self.ch/"status.json",status)
            self.assertEqual(self.item()["native"]["connection"]["state"],"heartbeat_unverified")
        (self.ch/"status.json").unlink()
        with patch.object(b,"lease_busy",return_value=False):
            self.assertEqual(self.item()["native"]["connection"]["state"],"no_heartbeat")

    def test_artifact_drift_and_retained_transaction(self):
        (self.artifact/"drift.js").write_bytes(b"drift")
        self.write(self.dest/"transaction.json",{"schema":2,"phase":"published"})
        self.write(self.ch/"application-request.json",{"operation":"prepare"})
        before=self.snapshot()
        v=self.item()
        self.assertEqual(v["artifact"],"digest_mismatch")
        self.assertEqual(v["retained"],["transaction.json"])
        self.assertEqual(v["native"]["retained"],["application-request.json"])
        self.assertIn("inspect_retained_transaction_do_not_replay",v["next_checks"])
        self.assertEqual(before,self.snapshot())

    def test_malformed_manifest_does_not_abort_report(self):
        self.write(self.artifact/"manifest.json",[])
        self.assertEqual(self.item()["artifact"],"manifest_mismatch")

    def test_oversize_metadata_and_unassociated_channel(self):
        (self.dest/"staged.json").write_bytes(b"x"*(d.MAX_METADATA+1))
        v=d.report()
        self.assertEqual(v["deployments"][0]["artifact"],"unverified")
        # A known identity is still associated even when staged metadata is invalid.
        self.assertEqual(v["unassociated_channels"],[])
        self.assertTrue(v["deployment_inventory_complete"])
        (self.root/"channels"/("a"*32)).mkdir()
        self.assertEqual(d.report()["unassociated_channels"],["a"*32])

    def test_adoption_and_lifecycle_retained_without_mutation(self):
        p=self.root/"migrations"/self.eid;p.mkdir(parents=True)
        self.write(p/"adoption-plan.json",{"phase":"provisioned"})
        p=self.root/"lifecycle";p.mkdir()
        self.write(p/(self.eid+".json"),{"phase":"preparing"})
        before=self.snapshot()
        v=d.report()
        self.assertEqual(v["adoptions"],[{"extension_id":self.eid,"phase":"provisioned"}])
        self.assertEqual(v["lifecycle_entries"],[self.eid+".json"])
        self.assertIn("lifecycle_journal",v["deployments"][0]["native"]["retained"])
        self.assertEqual(before,self.snapshot())

    def test_real_process_probe_reports_image_without_commandline(self):
        # The current Python process is a known live fixture. No browser or
        # unrelated process is opened; use the actual system API.
        p = Path(sys.executable)
        self.assertEqual(REAL_HOST_PROCESS(os.getpid(), p), "image_matches")
        self.assertEqual(REAL_HOST_PROCESS(os.getpid(), p.with_name("not-this-image.exe")), "different_image")
        self.assertEqual(REAL_HOST_PROCESS(True, p), "unknown")
        self.assertEqual(REAL_HOST_PROCESS(0, p), "unknown")

    def test_connected_build_unbound_is_not_certified(self):
        (self.dest/"staged.json").unlink()
        self.assertEqual(self.item()["native"]["connection"]["state"],"connected_build_unbound")

    def test_real_absent_free_and_busy_lease_without_mutation(self):
        path=self.ch/"connected.lock"
        self.assertFalse(REAL_LEASE_BUSY(self.ch))
        self.assertFalse(path.exists())
        path.write_bytes(b"fixture")
        self.assertFalse(REAL_LEASE_BUSY(self.ch))
        k=ctypes.WinDLL("kernel32",use_last_error=True)
        create=k.CreateFileW
        create.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,ctypes.c_void_p,
                         wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
        create.restype=wintypes.HANDLE
        close=k.CloseHandle
        close.argtypes=[wintypes.HANDLE];close.restype=wintypes.BOOL
        handle=create(str(path),0x80000000,0,None,3,0,None)
        self.assertNotEqual(handle,ctypes.c_void_p(-1).value)
        try:
            self.assertTrue(REAL_LEASE_BUSY(self.ch))
        finally:
            self.assertTrue(close(handle))
        self.assertFalse(REAL_LEASE_BUSY(self.ch))
        self.assertEqual(path.read_bytes(),b"fixture")
        with patch.object(b,"lease_busy",side_effect=PermissionError()):
            self.assertEqual(self.item()["native"]["connection"]["state"],"uncertain_transition")

    def test_recorded_process_exit(self):
        child=subprocess.Popen([sys.executable,"-B","-c","pass"],
                               creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            self.assertEqual(child.wait(timeout=10),0)
            self.assertEqual(REAL_HOST_PROCESS(child.pid,Path(sys.executable)),"pid_absent")
        finally:
            if child.poll() is None:child.kill();child.wait(timeout=10)

    def test_deep_json_and_malformed_ownership_preserve_valid_observation(self):
        bad=self.root/"deployments"/"malformed"
        bad.mkdir()
        deep="["*1600+"0"+"]"*1600
        for filename in ("identity.json","adoption.json"):
            (bad/filename).write_text(deep,encoding="utf8")
            v=d.report()
            self.assertEqual(len(v["deployments"]),2)
            items={x["label"]:x for x in v["deployments"]}
            self.assertEqual(items["fixture"]["artifact"],"verified")
            self.assertIn("inspection_error",items["malformed"])
            (bad/filename).unlink()
        (self.ch/"status.json").write_text(deep,encoding="utf8")
        self.assertEqual(self.item()["native"]["connection"]["state"],"heartbeat_unverified")
        p=self.root/"migrations"/self.eid;p.mkdir(parents=True)
        (p/"adoption-plan.json").write_text(deep,encoding="utf8")
        self.assertEqual(d.report()["adoptions"][0]["phase"],"unknown")

    def test_streaming_artifact_digest_matches_existing_format(self):
        (self.artifact/"large.bin").write_bytes(b"x"*(2*1024*1024+3))
        self.assertEqual(tx.digest_tree(self.artifact,deadline=time.monotonic()+3),
                         tx.digest_tree(self.artifact))
        with self.assertRaises(TimeoutError):
            tx.digest_tree(self.artifact,deadline=time.monotonic()-1)

    def test_exhausted_budget_marks_partial_observation(self):
        with patch.object(d,"SCAN_SECONDS",0):
            report=d.report()
        self.assertTrue(report["truncated"])
        self.assertIn("diagnostic_budget_exhausted",report["inventory_errors"])
        self.assertEqual(report["deployments"],[])
        self.assertFalse(report["deployment_inventory_complete"])

    def test_unreadable_subtree_never_certifies_partial_digest(self):
        nested=self.artifact/"unreadable";nested.mkdir()
        (nested/"file").write_bytes(b"fixture")
        real=os.scandir
        def scan(path):
            if Path(path)==nested:raise PermissionError("fixture unreadable")
            return real(path)
        # Ordinary operations and the diagnostic must both fail closed.
        with patch.object(tx.os,"scandir",side_effect=scan):
            with self.assertRaises(PermissionError):tx.digest_tree(self.artifact)
            self.assertEqual(self.item()["artifact"],"unverified")

    def test_inconsistent_connected_observation_cannot_be_resampled(self):
        rows=iter([{"state":"connected_observed","recorded_host_process":"different_image"},
                   {"state":"connected_observed","recorded_host_process":"image_matches"}])
        reads=0
        for connection in rows:
            reads+=1
            if not doctor_connection_retryable(connection,{"uncertain_transition"}):break
        self.assertEqual(reads,1)
        self.assertTrue(doctor_connection_retryable({"state":"uncertain_transition"},{"uncertain_transition"}))
        self.assertFalse(doctor_connection_retryable({"state":"recorded_host_not_running"},{"uncertain_transition"}))

    def test_unknown_deployment_identity_does_not_certify_unassociated_channel(self):
        bad=self.root/"deployments"/"malformed"
        bad.mkdir()
        (bad/"identity.json").write_text("invalid",encoding="utf8")
        other="a"*32
        (self.root/"channels"/other).mkdir()
        before=self.snapshot()
        v=d.report()
        self.assertEqual(v["unassociated_channels"],[])
        self.assertEqual(v["unresolved_channels"],[other])
        self.assertFalse(v["deployment_inventory_complete"])
        self.assertIn("deployment_identity_unresolved",v["inventory_errors"])
        self.assertEqual(before,self.snapshot())

    def test_unavailable_deployments_do_not_certify_unassociated_channels(self):
        real=d.entries
        def scan(path, **kwargs):
            if path==self.root/"deployments":
                raise PermissionError("fixture unavailable")
            return real(path, **kwargs)
        with patch.object(d,"entries",side_effect=scan):
            v=d.report()
        self.assertEqual(v["unassociated_channels"],[])
        self.assertEqual(v["unresolved_channels"],[self.eid])
        self.assertFalse(v["deployment_inventory_complete"])
        self.assertIn("deployments_unavailable",v["inventory_errors"])

    def test_missing_deployment_directory_does_not_certify_unassociated_channel(self):
        (self.root/"deployments").rename(self.root/"retained-deployments")
        before=self.snapshot()
        v=d.report()
        self.assertFalse(v["deployment_inventory_complete"])
        self.assertEqual(v["unassociated_channels"],[])
        self.assertEqual(v["unresolved_channels"],[self.eid])
        self.assertIn("deployments_unavailable",v["inventory_errors"])
        self.assertEqual(before,self.snapshot())

    def test_existing_empty_deployment_directory_is_complete(self):
        self.dest.rename(self.root/"retained-fixture")
        before=self.snapshot()
        v=d.report()
        self.assertTrue(v["deployment_inventory_complete"])
        self.assertEqual(v["unassociated_channels"],[self.eid])
        self.assertEqual(v["unresolved_channels"],[])
        self.assertEqual(v["inventory_errors"],[])
        self.assertEqual(before,self.snapshot())

    def test_complete_inventory_classifies_unassociated_channels(self):
        other="a"*32
        (self.root/"channels"/other).mkdir()
        v=d.report()
        self.assertTrue(v["deployment_inventory_complete"])
        self.assertEqual(v["unassociated_channels"],[other])
        self.assertEqual(v["unresolved_channels"],[])

    def test_partial_deployment_enumeration_is_incomplete(self):
        (self.root/"deployments"/"second").mkdir()
        clock=[0]
        real=d.inspect_deployment
        def inspect(entry,deadline):
            observed=real(entry,deadline)
            clock[0]=deadline+1
            return observed
        with patch.object(d.time,"monotonic",side_effect=lambda:clock[0]), \
                patch.object(d,"inspect_deployment",side_effect=inspect):
            v=d.report()
        self.assertEqual(len(v["deployments"]),1)
        self.assertTrue(v["truncated"])
        self.assertFalse(v["deployment_inventory_complete"])
        self.assertIn("diagnostic_budget_exhausted",v["inventory_errors"])

    def test_inventory_limit(self):
        with patch.object(d,"MAX_ENTRIES",0):
            self.assertIn("deployments_unavailable",d.report()["inventory_errors"])


if __name__=="__main__":
    unittest.main()
