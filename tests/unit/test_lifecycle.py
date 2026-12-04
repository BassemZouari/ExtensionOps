"""Disposable exact native-host identity and registry lifecycle fault injection."""
from pathlib import Path
import sys
import tempfile
import unittest
import uuid
import winreg
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src/extensionops"))
import bridge as b
import lifecycle as lc

class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.eid = "".join(chr(97+int(x,16)) for x in uuid.uuid4().hex)
        self.host = self.root/"test-host.exe"
        self.host.write_bytes(b"disposable host test binary")
        self.patches = [patch.object(b,"ROOT",self.root), patch.object(b,"CHANNELS",self.root/"channels"),
                        patch.object(b,"HOST_BINARY",self.host)]
        for p in self.patches:p.start()
        self.channel = b.directory(self.eid)
        self.key = b.REG+b.name(self.eid)
        self.assertEqual(lc.registry_state(self.eid,self.channel),"absent")
        self.addCleanup(self.cleanup)

    def cleanup(self):
        # Unique fixture identity only. Never touch a preexisting registration.
        try:winreg.DeleteKey(winreg.HKEY_CURRENT_USER,self.key)
        except FileNotFoundError:pass
        for p in reversed(self.patches):p.stop()
        self.temp.cleanup()

    def test_roundtrip_and_idempotent_recovery(self):
        self.assertEqual(b.provision(self.eid)["state"],"provisioned")
        self.assertEqual(b.enrolled(self.eid),self.channel)
        self.assertEqual(b.recover_lifecycle(self.eid),{"state":"idle"})
        self.assertTrue(b.retire(self.eid)["retired"])
        self.assertEqual(lc.registry_state(self.eid,self.channel),"absent")
        self.assertFalse(self.channel.exists())
        self.assertEqual(b.recover_lifecycle(self.eid),{"state":"idle"})

    def test_prepare_interrupted_before_binary(self):
        with patch.object(lc,"write_binary",side_effect=OSError("injected")), self.assertRaises(OSError):
            b.provision(self.eid)
        self.assertEqual(lc.load(self.eid)["phase"],"preparing")
        self.assertEqual(lc.registry_state(self.eid,self.channel),"absent")
        self.assertEqual(b.recover_lifecycle(self.eid)["state"],"provisioned")
        self.assertTrue(b.retire(self.eid)["retired"])

    def test_interrupted_registry_write(self):
        with patch.object(winreg,"SetValueEx",side_effect=OSError("injected")), self.assertRaises(OSError):
            b.provision(self.eid)
        self.assertEqual(lc.load(self.eid)["phase"],"registering")
        self.assertEqual(lc.registry_state(self.eid,self.channel),"empty")
        self.assertEqual(b.recover_lifecycle(self.eid)["state"],"provisioned")
        self.assertTrue(b.retire(self.eid)["retired"])

    def test_interrupted_after_registry_write(self):
        with patch.object(lc,"clear",side_effect=OSError("injected")), self.assertRaises(OSError):
            b.provision(self.eid)
        self.assertEqual(lc.registry_state(self.eid,self.channel),"exact")
        with self.assertRaisesRegex(RuntimeError,"Lifecycle recovery"):
            b.no_unreconciled_request(self.eid)
        self.assertEqual(b.recover_lifecycle(self.eid)["state"],"provisioned")
        self.assertTrue(b.retire(self.eid)["retired"])

    def test_registry_conflict_preserved(self):
        with patch.object(winreg,"SetValueEx",side_effect=OSError("injected")), self.assertRaises(OSError):
            b.provision(self.eid)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,self.key,0,winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k,None,0,winreg.REG_SZ,"unrelated-value")
        with self.assertRaisesRegex(RuntimeError,"Registry conflict"):
            b.recover_lifecycle(self.eid)
        self.assertEqual(b.registration(self.eid),"unrelated-value")
        self.assertTrue(lc.journal_path(self.eid).exists())

    def test_retirement_interrupted_before_registry_delete(self):
        b.provision(self.eid)
        with patch.object(winreg,"DeleteKey",side_effect=OSError("injected")), self.assertRaises(OSError):
            b.retire(self.eid)
        self.assertEqual(lc.load(self.eid)["phase"],"unregistering")
        self.assertEqual(lc.registry_state(self.eid,self.channel),"exact")
        self.assertTrue(b.recover_lifecycle(self.eid)["retired"])

    def test_retirement_interrupted_after_registry_delete(self):
        b.provision(self.eid)
        save=lc.save
        def fail_after_delete(eid,j,phase):
            if phase=="removing":raise OSError("injected")
            save(eid,j,phase)
        with patch.object(lc,"save",side_effect=fail_after_delete), self.assertRaises(OSError):
            b.retire(self.eid)
        self.assertEqual(lc.registry_state(self.eid,self.channel),"absent")
        self.assertEqual(lc.load(self.eid)["phase"],"unregistering")
        self.assertTrue(b.recover_lifecycle(self.eid)["retired"])

    def test_retirement_interrupted_during_cleanup(self):
        b.provision(self.eid)
        unlink=Path.unlink
        def fail(path,*args,**kwargs):
            if path==self.channel/"native-host.json":raise OSError("injected")
            return unlink(path,*args,**kwargs)
        with patch.object(Path,"unlink",fail), self.assertRaises(OSError):
            b.retire(self.eid)
        self.assertEqual(lc.load(self.eid)["phase"],"removing")
        self.assertEqual(lc.registry_state(self.eid,self.channel),"absent")
        self.assertTrue(b.recover_lifecycle(self.eid)["retired"])
        self.assertFalse(self.channel.exists())

    def test_retirement_cancellation_recovers_after_marker_unlink(self):
        b.provision(self.eid)
        with patch.object(b,"lease_busy",side_effect=[False,True]), patch.object(lc,"clear",side_effect=OSError("injected")), self.assertRaises(OSError):
            b.retire(self.eid)
        self.assertEqual(lc.load(self.eid)["phase"],"canceling")
        self.assertFalse((self.channel/"retiring.json").exists())
        with patch.object(b,"lease_busy",return_value=False):
            result=b.recover_lifecycle(self.eid)
        self.assertEqual(result["state"],"retirement_canceled")
        self.assertEqual(lc.registry_state(self.eid,self.channel),"exact")
        self.assertTrue((self.channel/"Host.exe").exists())
        self.assertIsNone(lc.load(self.eid))
        self.assertTrue(b.retire(self.eid)["retired"])

    def test_retirement_cancellation_recovers_before_marker_unlink(self):
        b.provision(self.eid)
        unlink=Path.unlink
        def fail(path,*args,**kwargs):
            if path==self.channel/"retiring.json":raise OSError("injected")
            return unlink(path,*args,**kwargs)
        with patch.object(b,"lease_busy",side_effect=[False,True]), patch.object(Path,"unlink",fail), self.assertRaises(OSError):
            b.retire(self.eid)
        self.assertEqual(lc.load(self.eid)["phase"],"canceling")
        self.assertTrue((self.channel/"retiring.json").exists())
        self.assertEqual(b.recover_lifecycle(self.eid)["state"],"retirement_canceled")
        self.assertFalse((self.channel/"retiring.json").exists())
        self.assertEqual(lc.registry_state(self.eid,self.channel),"exact")
        self.assertTrue(b.retire(self.eid)["retired"])

    def test_unknown_files_preserved(self):
        b.provision(self.eid)
        unexpected=self.channel/"unrelated.txt"
        unexpected.write_text("preserve")
        with self.assertRaisesRegex(RuntimeError,"Unexpected channel entry"):
            b.retire(self.eid)
        self.assertEqual(unexpected.read_text(),"preserve")
        self.assertEqual(lc.registry_state(self.eid,self.channel),"exact")

    def test_preexisting_empty_key_refused(self):
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER,self.key):pass
        with self.assertRaisesRegex(RuntimeError,"already exists"):
            b.provision(self.eid)
        self.assertEqual(lc.registry_state(self.eid,self.channel),"empty")
        self.assertFalse(lc.journal_path(self.eid).exists())

if __name__=="__main__":
    unittest.main()
