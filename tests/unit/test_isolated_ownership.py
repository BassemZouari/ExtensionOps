"""Exercise Node preflight without opening a browser."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO=Path(__file__).resolve().parents[2]
NODE=shutil.which("node.exe") or shutil.which("node")
OWNER=REPO/"src/browsers/profile-owner.cjs"
LAUNCHER=REPO/"src/browsers/edge-isolated.cjs"

class IsolatedOwnershipTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.profiles=self.root/"edge-extension-profiles"
        self.profiles.mkdir()

    def node(self,code,*args):
        return subprocess.run([NODE,"-e",code,str(OWNER),*map(str,args)],capture_output=True,text=True,timeout=20,creationflags=subprocess.CREATE_NO_WINDOW)

    def test_owned_profile_reusable(self):
        r=self.node("const m=require(process.argv[1]);const a=m.prepare(process.argv[2],'fixture');m.release(a);const b=m.prepare(process.argv[2],'fixture');m.release(b);console.log(a.dir===b.dir)",self.profiles)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(r.stdout.strip(),"true")

    def test_unowned_profile_refused_before_launch(self):
        folder=self.profiles/"fixture";folder.mkdir()
        sentinel=folder/"sentinel.txt";sentinel.write_text("preserve")
        r=subprocess.run([NODE,str(LAUNCHER),"session","fixture"],env=dict(os.environ,EXTENSIONOPS_HOME=str(self.root)),capture_output=True,text=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertNotEqual(r.returncode,0)
        self.assertIn("no verified ExtensionOps ownership",r.stderr)
        self.assertEqual(sentinel.read_text(),"preserve")
        self.assertFalse((self.profiles/"fixture.lock").exists())

    def test_mismatched_marker_refused(self):
        (self.profiles/"fixture").mkdir()
        (self.profiles/"fixture.owner.json").write_text(json.dumps({"schema":1,"label":"other","path":str(self.profiles/"fixture"),"token":"a"*36}))
        r=self.node("require(process.argv[1]).prepare(process.argv[2],'fixture')",self.profiles)
        self.assertNotEqual(r.returncode,0)
        self.assertIn("ownership mismatch",r.stderr)

    def test_competing_lease_refused(self):
        r=self.node("const m=require(process.argv[1]);const a=m.prepare(process.argv[2],'fixture');try{m.prepare(process.argv[2],'fixture');process.exitCode=5}catch(e){console.log(e.message)}finally{m.release(a)}",self.profiles)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn("busy",r.stdout)

    def test_junction_root_refused(self):
        link=self.root/"redirect"
        r=subprocess.run(["cmd.exe","/d","/c","mklink","/J",str(link),str(self.profiles)],capture_output=True,text=True,timeout=10,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(r.returncode,0,r.stderr)
        self.addCleanup(link.rmdir)
        r=self.node("require(process.argv[1]).prepare(process.argv[2],'fixture')",link/"nested")
        self.assertNotEqual(r.returncode,0)
        self.assertIn("Reparse/symlink",r.stderr)
        self.assertFalse((self.profiles/"nested").exists())

    def test_hardlinked_marker_refused(self):
        (self.profiles/"fixture").mkdir()
        original=self.root/"metadata.json";original.write_text("{}")
        os.link(original,self.profiles/"fixture.owner.json")
        r=self.node("require(process.argv[1]).prepare(process.argv[2],'fixture')",self.profiles)
        self.assertNotEqual(r.returncode,0)
        self.assertIn("Multiply linked",r.stderr)

if __name__=="__main__":
    unittest.main()
