"""Installation lifecycle tests using owned temporary source bundles."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import subprocess
import sys
import unittest
import zipfile

REPO=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location("installer",REPO/"scripts/install-release.py")
ins=importlib.util.module_from_spec(spec)
spec.loader.exec_module(ins)

def bundle(path,version,extra=None):
    files={"extensionops.py":b"print('fixture CLI')\n",
           "src/native-host/Host.cs":b"internal static class Host { static int Main() { return 0; } }\n",
           "src/extensionops/bridge.py":b"# fixture\n",
           "scripts/package-release.py":b"# fixture\n"}
    if extra:files.update(extra)
    manifest={"version":version,"commit":"a"*40,
              "files":{name:ins.sha(data) for name,data in files.items()}}
    files["RELEASE-MANIFEST.json"]=json.dumps(manifest).encode()
    with zipfile.ZipFile(path,"w") as z:
        for name,data in files.items():
            info=zipfile.ZipInfo("ExtensionOps-"+version+"/"+name)
            info.create_system=3
            info.external_attr=0o100644<<16
            z.writestr(info,data)
    return ins.sha(path.read_bytes())

class InstallationTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir=Path(t.name)
        self.root=self.dir/"installation"
        self.one=self.dir/"one.zip"
        self.two=self.dir/"two.zip"
        self.h1=bundle(self.one,"0.1.0-rc.1")
        self.h2=bundle(self.two,"0.1.0-rc.2")
        ins.initialize(self.root)

    def test_install_activate_upgrade_rollback_uninstall(self):
        with ins.locked(self.root):
            ins.install(self.root,self.one,self.h1)
            self.assertEqual(ins.select(self.root,"0.1.0-rc.1",0)["generation"],1)
            ins.install(self.root,self.two,self.h2)
            self.assertEqual(ins.select(self.root,"0.1.0-rc.2",1)["version"],"0.1.0-rc.2")
            self.assertEqual(ins.select(self.root,"0.1.0-rc.1",2)["version"],"0.1.0-rc.1")
            with self.assertRaisesRegex(RuntimeError,"generation"):
                ins.select(self.root,"0.1.0-rc.2",1)
            with self.assertRaisesRegex(RuntimeError,"Deactivate"):
                ins.uninstall(self.root,"0.1.0-rc.1")
            result=ins.uninstall(self.root,"0.1.0-rc.2")
            self.assertTrue(Path(result["payload_retained"]).is_dir())
            self.assertFalse(ins.release_dir(self.root,"0.1.0-rc.2").exists())
            self.assertIsNone(ins.select(self.root,None,3)["version"])
            ins.uninstall(self.root,"0.1.0-rc.1")

    def test_doctor_inspects_uncertain_execution_without_recovery(self):
        # The installed command can report evidence even when ordinary run
        # admission refuses an unresolved execution. No new state or lease.
        version="0.1.0-diagnostic.1"
        source=b'import json,os; print(json.dumps({"ok":True,"result":{"state":os.environ["EXTENSIONOPS_HOME"]}}))'
        archive=self.dir/"diagnostic.zip"
        digest=bundle(archive,version,{"src/extensionops/doctor.py":source})
        with ins.locked(self.root):
            ins.install(self.root,archive,digest)
            ins.select(self.root,version,0)
        retained=self.root/"running.json"
        retained.mkdir()
        state=self.root/"state"/version
        self.assertFalse(state.exists())
        payload=ins.release_dir(self.root,version)
        # Test fixture bundle intentionally lacks its own installer; dispatch
        # through this repository's launcher using verified payload selection.
        command=[sys.executable,"-B",str(REPO/"scripts/install-release.py"),
                 "--root",str(self.root),"doctor","--all"]
        result=subprocess.run(command,capture_output=True,text=True,timeout=30,check=True)
        v=json.loads(result.stdout)["result"]
        self.assertEqual(v["active"],{"version":version,"generation":1})
        self.assertEqual(v["execution"]["uncertain"],1)
        self.assertEqual(v["runtime"]["state"],str(state))
        self.assertEqual(list(retained.iterdir()),[])
        self.assertFalse(state.exists())
        self.assertTrue(payload.exists())
        # Invalid execution metadata is visible, not a reason to discard
        # independent runtime observations. An invalid selected release must
        # never execute the diagnostic payload.
        unexpected=retained/"unexpected"
        unexpected.write_bytes(b"retain")
        v=json.loads(subprocess.run(command,capture_output=True,text=True,timeout=30,check=True).stdout)["result"]
        self.assertEqual(v["execution"]["state"],"unverified")
        self.assertEqual(v["runtime_status"],"observed")
        self.assertEqual(unexpected.read_bytes(),b"retain")
        (payload/"src/extensionops/doctor.py").write_text("raise Exception('tampered')")
        v=json.loads(subprocess.run(command,capture_output=True,text=True,timeout=30,check=True).stdout)["result"]
        self.assertEqual(v["runtime_status"],"release_unverified_or_diagnostic_unavailable")
        self.assertIsNone(v["runtime"])

    def test_checksum_and_collision_refused(self):
        with ins.locked(self.root):
            with self.assertRaisesRegex(RuntimeError,"checksum"):
                ins.install(self.root,self.one,"b"*64)
            ins.install(self.root,self.one,self.h1)
            with self.assertRaisesRegex(RuntimeError,"already installed"):
                ins.install(self.root,self.one,self.h1)

    def test_unowned_directory_refused(self):
        other=self.dir/"unowned"
        other.mkdir()
        sentinel=other/"sentinel.txt"
        sentinel.write_text("preserve")
        with self.assertRaisesRegex(RuntimeError,"not owned"):
            ins.initialize(other)
        self.assertEqual(sentinel.read_text(),"preserve")

    def test_unsafe_archive_refused(self):
        p=self.dir/"unsafe.zip"
        digest=bundle(p,"0.1.0-rc.3",{"src/../escaped.py":b"bad"})
        with self.assertRaises(RuntimeError):
            ins.archive_files(p,digest)

    def test_tampered_release_refused(self):
        with ins.locked(self.root):
            ins.install(self.root,self.one,self.h1)
            (ins.release_dir(self.root,"0.1.0-rc.1")/"extensionops.py").write_bytes(b"modified")
            with self.assertRaisesRegex(RuntimeError,"Release file mismatch"):
                ins.select(self.root,"0.1.0-rc.1",0)
            self.assertEqual(ins.current(self.root),{"version":None,"generation":0})

    def test_runtime_state_preserved(self):
        with ins.locked(self.root):
            ins.install(self.root,self.one,self.h1)
            state=ins.wp.mkdir(self.root/"state"/"0.1.0-rc.1")
            (state/"sentinel").write_bytes(b"keep")
            with self.assertRaisesRegex(RuntimeError,"retained runtime state"):
                ins.uninstall(self.root,"0.1.0-rc.1")
            self.assertEqual((state/"sentinel").read_bytes(),b"keep")

if __name__=="__main__":
    unittest.main()
