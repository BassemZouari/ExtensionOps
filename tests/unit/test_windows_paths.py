"""Real Windows links in a disposable tree; never modify a user artifact."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(REPO/"src/extensionops"))
import bridge as b
import stage as st
import windows_paths as wp

class WindowsPathTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.real=self.root/"real"
        self.real.mkdir()
        self.link=self.root/"redirect"
        # A local directory junction does not require symlink privileges.
        result=subprocess.run(["cmd.exe","/d","/c","mklink","/J",str(self.link),str(self.real)],
                              capture_output=True,text=True,timeout=10,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)
        self.addCleanup(self.link.rmdir)

    def test_unsafe_lexical_paths(self):
        for path in (Path("relative"),Path("C:relative"),Path(r"\\server\share\state"),
                     Path(r"\\?\C:\state"),self.root/".."/"other",self.root/"NUL.txt",
                     self.root/"file:stream",self.root/"trailing.",self.root/"trailing "):
            with self.subTest(path=str(path)), self.assertRaises(RuntimeError):
                wp.lexical(path)

    def test_missing_leaf_behind_junction_refused(self):
        with self.assertRaisesRegex(RuntimeError,"Reparse point"):
            wp.mkdir(self.link/"new-state")
        self.assertFalse((self.real/"new-state").exists())

    def test_linked_metadata_ancestor_refused(self):
        (self.real/"metadata.json").write_text('{"untouched":true}',encoding="utf8")
        with self.assertRaisesRegex(RuntimeError,"Reparse point"):
            b.read(self.link/"metadata.json")
        with self.assertRaisesRegex(RuntimeError,"Reparse point"):
            b.atomic(self.link/"metadata.json",{"changed":True})
        self.assertEqual((self.real/"metadata.json").read_text(encoding="utf8"),'{"untouched":true}')

    def test_hardlinked_metadata_refused(self):
        origin=self.real/"original.json"
        origin.write_text('{"original":true}',encoding="utf8")
        link=self.root/"hardlink.json"
        os.link(origin,link)
        with self.assertRaisesRegex(RuntimeError,"Multiply linked"):
            b.atomic(link,{"changed":True})
        with self.assertRaisesRegex(RuntimeError,"Multiply linked"):
            b.read(link)
        self.assertEqual(origin.read_text(encoding="utf8"),'{"original":true}')

    def test_state_root_redirect_refused(self):
        eid="a"*32
        with patch.object(b,"CHANNELS",self.link/"channels"):
            with self.assertRaisesRegex(RuntimeError,"Reparse point"):
                b.directory(eid)
        self.assertFalse((self.real/"channels").exists())

    def test_stage_source_ancestor_redirect_refused(self):
        src=self.real/"artifact"
        src.mkdir()
        (src/"manifest.json").write_text("{}",encoding="utf8")
        dest=self.root/"deployments"
        with patch.object(st,"ROOT",dest):
            with self.assertRaisesRegex(RuntimeError,"Reparse point"):
                st.stage("fixture",self.link/"artifact")
        self.assertFalse(dest.exists())

    def test_stage_from_managed_root_refused(self):
        dest=self.real/"deployments"
        src=dest/"artifact"
        src.mkdir(parents=True)
        with patch.object(st,"ROOT",dest):
            with self.assertRaisesRegex(RuntimeError,"disjoint"):
                st.stage("fixture",src)
        self.assertFalse((dest/"fixture").exists())

if __name__=="__main__":
    unittest.main()
