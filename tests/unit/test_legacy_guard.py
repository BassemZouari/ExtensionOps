"""Durable legacy guard refusal and interruption tests."""
import base64
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"src/extensionops"))
import bridge as b
import legacy_guard as g

class LegacyGuardTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        root=Path(temp.name);legacy=root/"legacy"
        key=base64.b64encode(b"fixture key").decode()
        eid="".join(chr(97+int(x,16)) for x in hashlib.sha256(base64.b64decode(key)).hexdigest()[:32])
        self.guard=g.Guard(legacy,"fixture",eid,root/"guard.json")
        self.guard.dest.mkdir(parents=True);self.guard.channel.mkdir(parents=True)
        b.atomic(self.guard.dest/"identity.json",{"id":eid,"key":key,"source":str(root/"source")})
        b.atomic(self.guard.channel/"config.json",{"extension_id":eid})
        for name in ("registration","managed_deployment"):
            p=patch.object(b,name,return_value=None);p.start();self.addCleanup(p.stop)

    def test_active_foreign_writer_refused_without_guard(self):
        lock=self.guard.locks[1];lock.mkdir()
        b.atomic(lock/"owner.json",{"pid":123})
        with self.assertRaisesRegex(RuntimeError,"Legacy writer active"):
            self.guard.acquire()
        self.assertFalse(self.guard.path.exists())
        self.assertEqual(b.read(lock/"owner.json"),{"pid":123})

    def test_guard_rejects_unexpected_extra_entry(self):
        self.guard.acquire()
        (self.guard.locks[0]/"unexpected").write_bytes(b"preserve")
        with self.assertRaisesRegex(RuntimeError,"Ambiguous legacy lock"):
            self.guard.verify()
        self.assertEqual((self.guard.locks[0]/"unexpected").read_bytes(),b"preserve")

    def test_partial_acquisition_preserved(self):
        real=b.atomic
        def fail(path,obj):
            if path==self.guard.locks[1]/"owner.json":raise OSError("injected")
            return real(path,obj)
        with patch.object(b,"atomic",side_effect=fail),self.assertRaises(OSError):
            self.guard.acquire()
        self.assertEqual(self.guard.load()["phase"],"acquiring")
        self.assertTrue(all(p.exists() for p in self.guard.locks))
        with self.assertRaisesRegex(RuntimeError,"Partial acquisition"):
            self.guard.release()
        with self.assertRaisesRegex(RuntimeError,"already recorded"):
            self.guard.acquire()

    def test_new_enrollment_blocks_release(self):
        self.guard.acquire()
        with patch.object(b,"registration",return_value="new host"),self.assertRaisesRegex(RuntimeError,"barrier must remain"):
            self.guard.release()
        self.assertEqual(self.guard.verify()["phase"],"frozen")

    def test_foreign_replacement_blocks_release(self):
        self.guard.acquire()
        b.atomic(self.guard.locks[0]/"owner.json",{"pid":234})
        with self.assertRaisesRegex(RuntimeError,"Foreign legacy lock"):
            self.guard.release()
        self.assertTrue(all(p.exists() for p in self.guard.locks))

    def test_release_idempotent(self):
        self.guard.acquire()
        self.assertEqual(self.guard.release()["phase"],"released")
        self.assertEqual(self.guard.release()["phase"],"released")
        self.assertFalse(any(p.exists() for p in self.guard.locks))

    def test_archive_recovers_after_rename_before_receipt(self):
        import transaction as tx
        previous=self.guard.dest/"previous";previous.mkdir();(previous/"data").write_bytes(b"prior bytes")
        digest=tx.digest_tree(previous)
        j=self.guard.acquire();archive=self.guard.dest/("legacy-retained-"+j["token"])
        real=b.atomic
        def fail(path,obj):
            if path.name=="previous.json" and obj.get("phase")=="archived":raise OSError("injected receipt failure")
            return real(path,obj)
        with patch.object(b,"atomic",side_effect=fail),self.assertRaisesRegex(OSError,"injected receipt"):
            self.guard.preserve_previous()
        self.assertFalse(previous.exists());self.assertEqual(tx.digest_tree(archive),digest)
        self.assertEqual(self.guard.preserve_previous(),{"token":j["token"],"phase":"archived","digest":digest})
        (archive/"data").write_bytes(b"changed")
        with self.assertRaisesRegex(RuntimeError,"archive mismatch"):self.guard.preserve_previous()

    def test_archive_requires_exact_barrier(self):
        self.guard.acquire();(self.guard.locks[0]/"owner.json").unlink()
        with self.assertRaisesRegex(RuntimeError,"Ambiguous legacy lock"):self.guard.preserve_previous()
