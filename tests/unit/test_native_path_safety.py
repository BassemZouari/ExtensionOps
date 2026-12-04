"""Native executable path rejection with disposable filesystem fixtures."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]
HOST=ROOT/"build/Host.exe"
EID="a"*32

class NativePathTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.channel=self.root/"channel"
        self.channel.mkdir()
        self.exe=self.channel/"Host.exe"
        shutil.copy2(HOST,self.exe)
        self.config=self.channel/"config.json"
        self.config.write_text(json.dumps({"extension_id":EID}),encoding="utf8")

    def invoke(self,exe=None):
        return subprocess.run([str(exe or self.exe),"chrome-extension://"+EID+"/"],input=b"",capture_output=True,timeout=10,creationflags=subprocess.CREATE_NO_WINDOW)

    def test_hardlinked_config_refused(self):
        original=self.root/"original.json"
        self.config.rename(original)
        os.link(original,self.config)
        result=self.invoke()
        self.assertEqual(result.returncode,1)
        self.assertIn(b"InvalidDataException",result.stderr)
        self.assertFalse((self.channel/"connected.lock").exists())

    def test_hardlinked_lock_refused(self):
        original=self.root/"original.lock"
        original.write_bytes(b"sentinel")
        os.link(original,self.channel/"connected.lock")
        result=self.invoke()
        self.assertEqual(result.returncode,1)
        self.assertIn(b"InvalidDataException",result.stderr)
        self.assertEqual(original.read_bytes(),b"sentinel")

    def test_oversized_config_refused(self):
        self.config.write_bytes(b"x"*16385)
        result=self.invoke()
        self.assertEqual(result.returncode,1)
        self.assertIn(b"InvalidDataException",result.stderr)
        self.assertFalse((self.channel/"connected.lock").exists())

    def test_directory_config_refused(self):
        self.config.unlink()
        self.config.mkdir()
        result=self.invoke()
        self.assertEqual(result.returncode,1)
        self.assertIn(b"InvalidDataException",result.stderr)
        self.assertFalse((self.channel/"connected.lock").exists())

if __name__=="__main__":
    unittest.main()
