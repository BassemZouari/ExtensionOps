import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src" / "extensionops"))
import bridge as b
import stage as st
import transaction as tx

class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        (self.source / "manifest.json").write_text(json.dumps({
            "manifest_version":3, "name":"Transaction fixture", "version":"1.0",
            "background":{"service_worker":"worker.js"}
        }), encoding="utf8")
        self.write("original")
        for module in (st, tx):
            p = patch.object(module, "ROOT", self.root / "deployments")
            p.start()
            self.addCleanup(p.stop)
        for name,value in (("ROOT",self.root),("CHANNELS",self.root/"channels")):
            p=patch.object(b,name,value)
            p.start()
            self.addCleanup(p.stop)
        (self.root/"channels").mkdir()
        self.old = st.stage("fixture", self.source)
        self.dest = tx.deployment_path("fixture")
        self.assertIsNone(tx.journal(self.dest))
        (self.root/"channels"/self.old["id"]).mkdir()

    def write(self, content):
        (self.source / "worker.js").write_text("// " + content, encoding="utf8")

    def stage_update(self, content="updated"):
        self.write(content)
        return st.stage("fixture", self.source)

    def receipt(self, eid, build, timeout):
        return {"runtime_verified": True, "build": build, "id":eid}

    def test_idle_same_build_reload_is_exact_and_disk_unchanged(self):
        before={p.name:p.read_bytes() for p in self.dest.iterdir() if p.is_file() and p.name!="deployment.lock"}
        with patch.object(b,"_reload_locked",return_value=self.receipt(self.old["id"],self.old["build"],5)) as reload:
            result=tx.execute("reload","fixture",5,expected_build=self.old["build"])
        self.assertTrue(result["runtime_verified"])
        reload.assert_called_once_with(self.old["id"],self.old["build"],5,expected_current_build=self.old["build"])
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.dest.iterdir() if p.is_file() and p.name!="deployment.lock"})
        self.assertFalse((self.dest/"history").exists())
        self.assertIsNone(tx.journal(self.dest))

    def test_idle_reload_refusals(self):
        with patch.object(b,"_reload_locked") as reload:
            with self.assertRaisesRegex(RuntimeError,"Exact build"):
                tx.execute("reload","fixture",5)
            with self.assertRaisesRegex(RuntimeError,"Expected build mismatch"):
                tx.execute("reload","fixture",5,expected_build="f"*64)
            with self.assertRaisesRegex(RuntimeError,"Exact build required only for CLI reload"):
                tx.execute("reload","fixture",5,expected_build=self.old["build"],authorized_id=self.old["id"])
            self.stage_update()
            with self.assertRaisesRegex(RuntimeError,"Pending deployment"):
                tx.execute("reload","fixture",5,expected_build=self.old["build"])
            reload.assert_not_called()

    def test_idle_reload_refuses_damaged_or_conflicting_state(self):
        channel=self.root/"channels"/self.old["id"]
        cases=((self.dest/"migration-runtime.json","{}","Pending migration"),
               (channel/"request.json","{}","Unreconciled prior request"),
               (channel/"application-request.json","{}","Application maintenance request"),
               (channel/"retiring.json","{}","Interrupted retirement"))
        with patch.object(b,"_reload_locked") as reload:
            for path,content,message in cases:
                with self.subTest(path=path.name):
                    path.write_text(content,encoding="utf8")
                    try:
                        with self.assertRaisesRegex(RuntimeError,message):
                            tx.execute("reload","fixture",5,expected_build=self.old["build"])
                    finally:path.unlink()
            lifecycle=self.root/"lifecycle"
            lifecycle.mkdir(exist_ok=True)
            pending=lifecycle/(self.old["id"]+".json")
            pending.write_text(json.dumps({"schema":1,"id":self.old["id"],"operation":"provision",
                                           "phase":"registering","host_sha256":"a"*64,"token":"a"*32}),encoding="utf8")
            with self.assertRaisesRegex(RuntimeError,"Lifecycle recovery required"):
                tx.execute("reload","fixture",5,expected_build=self.old["build"])
            pending.unlink()
            worker=self.dest/"extension"/"worker.js"
            worker.write_text("damaged",encoding="utf8")
            with self.assertRaisesRegex(RuntimeError,"Artifact digest mismatch"):
                tx.execute("reload","fixture",5,expected_build=self.old["build"])
            reload.assert_not_called()

    def test_reload_dispatch_rechecks_current_worker(self):
        with patch.object(b,"enrolled",return_value=self.root/"channels"/self.old["id"]),\
             patch.object(b,"no_unreconciled_request"),\
             patch.object(b,"wait_for_worker",return_value={"boot":"a"*32,"build":"f"*64}),\
             patch.object(b,"atomic") as dispatch:
            with self.assertRaisesRegex(RuntimeError,"Current worker build changed"):
                b._reload_locked(self.old["id"],self.old["build"],5,expected_current_build=self.old["build"])
            dispatch.assert_not_called()

    def test_interrupted_reload_recovery_does_not_replay(self):
        channel=self.root/"channels"/self.old["id"]
        (channel/"request.json").write_text("{}",encoding="utf8")
        with patch.object(b,"_reconcile_locked",return_value={"state":"expired_uncertain"}) as reconcile,\
             patch.object(b,"no_unreconciled_request"),patch.object(b,"_reload_locked") as reload:
            result=tx.execute("recover","fixture",5)
        self.assertEqual(result["state"],"expired_uncertain")
        reconcile.assert_called_once_with(self.old["id"])
        reload.assert_not_called()
        with patch.object(b,"_reconcile_locked",return_value={"state":"pending"}),\
             patch.object(b,"_reload_locked") as reload:
            with self.assertRaisesRegex(RuntimeError,"Prior reload still pending"):
                tx.execute("recover","fixture",5)
            reload.assert_not_called()

    def test_commit_and_repeat(self):
        new = self.stage_update()
        with tx.lock(self.dest), patch.object(tx, "wait_connected", return_value={"build": self.old["build"]}), patch.object(b, "_reload_locked", side_effect=self.receipt):
            result = tx.activate(self.dest, tx.journal(self.dest), 5)
        self.assertEqual(result["state"], "committed")
        self.assertEqual(result["artifact"]["build"], new["build"])
        self.assertIsNone(tx.journal(self.dest))
        self.assertEqual(len(list((self.dest/"history").iterdir())), 1)
        self.assertNotEqual(self.stage_update("third")["build"], new["build"])

    def test_automatic_rollback_after_failed_reload(self):
        new = self.stage_update()
        def reload(eid, build, timeout):
            if build == new["build"]:
                raise RuntimeError("Injected runtime failure")
            return self.receipt(eid, build, timeout)
        with tx.lock(self.dest), patch.object(tx, "wait_connected", return_value={"build":self.old["build"]}), patch.object(b, "_reload_locked", side_effect=reload):
            result = tx.activate(self.dest, tx.journal(self.dest), 5)
        self.assertEqual(result["state"], "rolled_back")
        self.assertIn("activation_error", result)
        tx.verify(self.dest, self.dest/"extension", self.old)
        self.assertIsNone(tx.journal(self.dest))

    def test_stage_leaves_live_artifact_untouched(self):
        new = self.stage_update()
        j = tx.journal(self.dest)
        self.assertEqual(j["phase"], "staged")
        tx.verify(self.dest, self.dest/"extension", self.old)
        tx.verify(self.dest, self.dest/j["work"], j["new"])
        self.assertFalse((self.dest/"previous").exists())
        self.assertEqual(b.read(self.dest/"staged.json"), self.old)
        self.assertEqual(tx.recover(self.dest, j, 5), {"state":"staged","changed":False,"artifact":j["new"]})
        with self.assertRaisesRegex(RuntimeError, "activate or roll back"):
            self.stage_update("third")
        self.assertEqual(new["build"], j["new"]["build"])

    def test_disconnected_activation_changes_nothing_then_retries(self):
        new = self.stage_update()
        before = (self.dest/"transaction.json").read_bytes()
        with tx.lock(self.dest), patch.object(tx, "wait_connected", side_effect=RuntimeError("Disconnected")), patch.object(b, "_reload_locked") as reload:
            result = tx.activate(self.dest, tx.journal(self.dest), 5)
            reload.assert_not_called()
        self.assertEqual(result["state"], "staged")
        self.assertIs(result["changed"], False)
        self.assertIn("activation_error", result)
        self.assertEqual((self.dest/"transaction.json").read_bytes(), before)
        tx.verify(self.dest, self.dest/"extension", self.old)
        with tx.lock(self.dest), patch.object(tx, "wait_connected", return_value={"build":self.old["build"]}), patch.object(b, "_reload_locked", side_effect=self.receipt):
            result = tx.activate(self.dest, tx.journal(self.dest), 5)
        self.assertEqual(result["state"], "committed")
        tx.verify(self.dest, self.dest/"extension", dict(new, artifact_sha256=result["artifact"]["artifact_sha256"]))

    def test_unexpected_running_build_changes_nothing(self):
        self.stage_update()
        with tx.lock(self.dest), patch.object(tx, "wait_connected", return_value={"build":"f"*64}), patch.object(b, "_reload_locked") as reload:
            result = tx.activate(self.dest, tx.journal(self.dest), 5)
            reload.assert_not_called()
        self.assertEqual(result["state"], "staged")
        self.assertEqual(tx.journal(self.dest)["phase"], "staged")

    def test_rollback_before_activation_keeps_runtime(self):
        self.stage_update()
        j = tx.journal(self.dest)
        with tx.lock(self.dest), patch.object(tx, "wait_connected") as connected, patch.object(b, "_reload_locked") as reload:
            result = tx.rollback(self.dest, j, 5)
            connected.assert_not_called(); reload.assert_not_called()
        self.assertEqual(result["state"], "rolled_back")
        self.assertIs(result["runtime_changed"], False)
        self.assertIsNone(tx.journal(self.dest))
        tx.verify(self.dest, self.dest/"extension", self.old)
        tx.verify(self.dest, self.dest/"history"/(j["id"]+"-rejected"), j["new"])
        self.assertNotEqual(self.stage_update("third")["build"], j["new"]["build"])

    def test_interrupted_discard_is_finished_by_recover(self):
        # Killed after archiving the never-activated candidate, before the
        # journal was removed: activation refuses, recovery finishes the discard.
        self.stage_update()
        j = tx.journal(self.dest)
        (self.dest/"history").mkdir(exist_ok=True)
        (self.dest/j["work"]).rename(self.dest/"history"/(j["id"]+"-rejected"))
        with tx.lock(self.dest), self.assertRaisesRegex(RuntimeError, "deploy recover"):
            tx.activate(self.dest, tx.journal(self.dest), 5)
        with tx.lock(self.dest), patch.object(tx, "wait_connected") as connected, patch.object(b, "_reload_locked") as reload:
            result = tx.recover(self.dest, tx.journal(self.dest), 5)
            connected.assert_not_called(); reload.assert_not_called()
        self.assertEqual((result["state"], result["runtime_changed"]), ("rolled_back", False))
        self.assertIsNone(tx.journal(self.dest))
        tx.verify(self.dest, self.dest/"extension", self.old)
        self.stage_update("third")

    def test_damaged_staged_candidate_can_be_discarded(self):
        self.stage_update()
        j = tx.journal(self.dest)
        (self.dest/j["work"]/"worker.js").write_text("// changed after staging", encoding="utf8")
        with tx.lock(self.dest), patch.object(tx, "wait_connected", return_value={"build":self.old["build"]}), patch.object(b, "_reload_locked") as reload:
            with self.assertRaises(RuntimeError):
                tx.activate(self.dest, tx.journal(self.dest), 5)
            reload.assert_not_called()
        tx.verify(self.dest, self.dest/"extension", self.old)
        with tx.lock(self.dest):
            result = tx.rollback(self.dest, tx.journal(self.dest), 5)
        self.assertEqual((result["state"], result["runtime_changed"]), ("rolled_back", False))
        self.assertIsNone(tx.journal(self.dest))
        self.assertTrue((self.dest/"history"/(j["id"]+"-rejected")/"worker.js").is_file())
        self.stage_update("third")

    def test_swap_failure_before_any_rename_changes_nothing(self):
        new = self.stage_update()
        before = (self.dest/"transaction.json").read_bytes()
        real = tx.swap
        def refused(dest, j):
            raise PermissionError("sharing violation")
        with tx.lock(self.dest), patch.object(tx, "wait_connected", return_value={"build":self.old["build"],"boot":"a"*32}),                 patch.object(tx, "swap", side_effect=refused), patch.object(b, "_reload_locked") as reload:
            result = tx.activate(self.dest, tx.journal(self.dest), 5)
            reload.assert_not_called()
        self.assertEqual((result["state"], result["changed"]), ("staged", False))
        self.assertIn("sharing violation", result["activation_error"])
        self.assertEqual((self.dest/"transaction.json").read_bytes(), before)
        tx.verify(self.dest, self.dest/"extension", self.old)
        with tx.lock(self.dest), patch.object(tx, "wait_connected", return_value={"build":self.old["build"]}), patch.object(b, "_reload_locked", side_effect=self.receipt):
            self.assertEqual(tx.activate(self.dest, tx.journal(self.dest), 5)["state"], "committed")

    def test_activation_killed_before_first_rename_returns_to_staged(self):
        self.stage_update()
        j = tx.journal(self.dest)
        with tx.lock(self.dest):
            j["prior_boots"] = ["a"*32]
            tx.save(self.dest, j, "activating")
        with tx.lock(self.dest), patch.object(tx, "wait_connected") as connected, patch.object(b, "_reload_locked") as reload:
            result = tx.recover(self.dest, tx.journal(self.dest), 5)
            connected.assert_not_called(); reload.assert_not_called()
        self.assertEqual((result["state"], result["changed"]), ("staged", False))
        self.assertEqual(tx.journal(self.dest)["phase"], "staged")
        self.assertNotIn("prior_boots", tx.journal(self.dest))
        tx.verify(self.dest, self.dest/"extension", self.old)

    def swapped_activation(self):
        """State left by a crash after activation swapped the candidate in."""
        self.stage_update()
        j = tx.journal(self.dest)
        with tx.lock(self.dest):
            tx.save(self.dest, j, "activating")
            tx.swap(self.dest, j)
        return j

    def test_offline_rollback_and_recover(self):
        j = self.swapped_activation()
        with tx.lock(self.dest), patch.object(tx, "wait_connected", side_effect=RuntimeError("Disconnected")):
            result = tx.recover(self.dest, tx.journal(self.dest), 5)
        self.assertEqual(result["state"], "rollback_pending")
        self.assertFalse(result["runtime_verified"])
        tx.verify(self.dest, self.dest/"extension", self.old)
        with self.assertRaises(RuntimeError):
            self.stage_update("third")
        with tx.lock(self.dest), patch.object(tx, "wait_connected", return_value={"build":self.old["build"]}), patch.object(b, "_reload_locked", side_effect=self.receipt):
            result = tx.recover(self.dest, tx.journal(self.dest), 5)
        self.assertEqual(result["state"], "rolled_back")
        self.assertIsNone(tx.journal(self.dest))
        tx.verify(self.dest, self.dest/"history"/(j["id"]+"-rejected"), j["new"])

    def test_interrupted_swap_during_activation_rolls_back(self):
        # Fail after the original is moved, before the candidate becomes active.
        self.stage_update()
        j = tx.journal(self.dest)
        original_rename = Path.rename
        def fail_candidate(path, target):
            if path.name.startswith("staging-") and Path(target).name == "extension":
                raise OSError("Injected interruption")
            return original_rename(path, target)
        with tx.lock(self.dest), patch.object(Path, "rename", fail_candidate), patch.object(tx, "wait_connected", return_value={"build":self.old["build"]}), patch.object(b, "_reload_locked", side_effect=self.receipt) as reload:
            result = tx.activate(self.dest, j, 5)
        self.assertEqual(result["state"], "rolled_back")
        self.assertIn("Injected interruption", result["activation_error"])
        self.assertEqual([c.args[1] for c in reload.call_args_list], [self.old["build"]])
        tx.verify(self.dest, self.dest/"extension", self.old)
        tx.verify(self.dest, self.dest/"history"/(j["id"]+"-rejected"), j["new"])
        self.assertIsNone(tx.journal(self.dest))

    def test_legacy_interrupted_prepare_recovery(self):
        # Releases up to rc.8 swapped while staging. A crash after the original
        # moved must still complete as a staged update in that layout.
        self.stage_update()
        j = tx.journal(self.dest)
        with tx.lock(self.dest):
            tx.save(self.dest, j, "prepared")
            (self.dest/"extension").rename(self.dest/"previous")
            result = tx.recover(self.dest, tx.journal(self.dest), 5)
        self.assertEqual(result["state"], "staged")
        tx.verify(self.dest, self.dest/"previous", self.old)
        tx.verify(self.dest, self.dest/"extension", j["new"])
        self.assertFalse((self.dest/j["work"]).exists())
        with tx.lock(self.dest), patch.object(tx, "wait_connected", return_value={"build":j["new"]["build"]}), patch.object(b, "_reload_locked", side_effect=self.receipt):
            result = tx.activate(self.dest, tx.journal(self.dest), 5)
        self.assertEqual(result["state"], "committed")

    def test_interrupted_activation_rolls_back(self):
        # Interrupted after the swap: the outcome is uncertain, so roll back.
        self.swapped_activation()
        with tx.lock(self.dest), patch.object(tx, "wait_connected", return_value={"build":self.old["build"]}), patch.object(b, "_reload_locked", side_effect=self.receipt):
            result = tx.recover(self.dest, tx.journal(self.dest), 5)
        self.assertEqual(result["state"], "rolled_back")

    def test_tampered_candidate_no_reload(self):
        self.stage_update()
        (self.dest/"extension"/"worker.js").write_text("// unexpected modification", encoding="utf8")
        with tx.lock(self.dest), patch.object(b, "_reload_locked") as reload:
            with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
                tx.activate(self.dest, tx.journal(self.dest), 5)
            reload.assert_not_called()
        self.assertEqual(tx.journal(self.dest)["phase"], "staged")

    def test_fresh_reconnect_requires_distinct_boot_and_advancing_heartbeat(self):
        self.stage_update()
        j = tx.journal(self.dest)
        j["prior_boots"] = ["a"*32]
        j["restored_at"] = 100
        observed = {"connected":True,"extension_id":self.old["id"],"build":self.old["build"],"boot":"b"*32,"seen":101}
        with patch.object(b,"status",return_value=dict(observed,seen=102)):
            result=tx.fresh_reconnect(j,observed)
        self.assertEqual(result["verification"],"fresh_reconnected_worker")
        self.assertTrue(result["runtime_verified"])
        with patch.object(b,"status") as status:
            self.assertIsNone(tx.fresh_reconnect(j,dict(observed,boot="a"*32)))
            self.assertIsNone(tx.fresh_reconnect(j,dict(observed,seen=99)))
            self.assertIsNone(tx.fresh_reconnect(j,dict(observed,build="c"*64)))
            status.assert_not_called()

    def test_malformed_activation_receipt_rolls_back(self):
        new=self.stage_update()
        def receipt(eid,build,timeout):
            return {"id":eid,"build":build,"runtime_verified":1 if build==new["build"] else True}
        with tx.lock(self.dest), patch.object(tx,"wait_connected",return_value={"build":self.old["build"]}), patch.object(b,"_reload_locked",side_effect=receipt):
            result=tx.activate(self.dest,tx.journal(self.dest),5)
        self.assertEqual(result["state"],"rolled_back")
        self.assertIn("activation_error",result)
        self.assertIsNone(tx.journal(self.dest))
        tx.verify(self.dest,self.dest/"extension",self.old)

    def test_malformed_rollback_receipt_remains_recoverable(self):
        self.swapped_activation()
        def bad(eid,build,timeout):return {"id":eid,"build":build,"runtime_verified":1}
        with tx.lock(self.dest), patch.object(tx,"wait_connected",return_value={"build":self.old["build"]}), patch.object(b,"_reload_locked",side_effect=bad):
            result=tx.rollback(self.dest,tx.journal(self.dest),5)
        self.assertEqual(result["state"],"rollback_pending")
        self.assertEqual(tx.journal(self.dest)["phase"],"rollback_pending")
        with tx.lock(self.dest), patch.object(tx,"wait_connected",return_value={"build":self.old["build"]}), patch.object(b,"_reload_locked",side_effect=self.receipt):
            result=tx.recover(self.dest,tx.journal(self.dest),5)
        self.assertEqual(result["state"],"rolled_back")
        self.assertIsNone(tx.journal(self.dest))

    def test_kernel_lock_process_death(self):
        child = subprocess.Popen([sys.executable, "-u", "-c",
            "import sys,time; from pathlib import Path; sys.path.insert(0,sys.argv[1]); import transaction as tx; "
            "ctx=tx.lock(Path(sys.argv[2]));ctx.__enter__(); print('LOCKED',flush=True); time.sleep(60)",
            str(REPO/"src"/"extensionops"), str(self.dest)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "LOCKED")
            with self.assertRaisesRegex(RuntimeError, "busy"):
                with tx.lock(self.dest): pass
        finally:
            child.kill()
            child.wait(timeout=10)
            child.stdout.close()
            child.stderr.close()
        with tx.lock(self.dest): pass

if __name__ == "__main__":
    unittest.main()
