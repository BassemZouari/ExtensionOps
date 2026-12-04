"""Real concurrent launcher and interruption checks."""
import json
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
import test_install_release as fixture
from test_install_release import ins, bundle, REPO

class ExecutionLeaseTests(unittest.TestCase):
    setUp=fixture.InstallationTests.setUp
    def test_concurrent_runs_block_version_selection(self):
        v="0.1.0-parallel.1"
        source=b"""import os,sys,time
from pathlib import Path
root=Path(os.environ['EXTENSIONOPS_HOME'])
name=sys.argv[1]
(root/(name+'.ready')).write_text('ready')
until=time.monotonic()+15
while not (root/(name+'.stop')).exists() and time.monotonic()<until:time.sleep(.05)
"""
        archive=self.dir/"parallel.zip";digest=bundle(archive,v,{"extensionops.py":source})
        with ins.locked(self.root):
            ins.install(self.root,archive,digest);ins.select(self.root,v,0)
        state=self.root/"state"/v
        children=[]
        def launch(name):
            p=subprocess.Popen([sys.executable,str(REPO/"scripts/install-release.py"),"--root",str(self.root),"run",name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
            children.append(p)
            deadline=time.monotonic()+10
            while not (state/(name+".ready")).exists() and time.monotonic()<deadline:
                if p.poll() is not None:raise RuntimeError("Launcher exited early")
                time.sleep(.05)
            self.assertTrue((state/(name+".ready")).exists())
            return p
        try:
            a=launch("mcp");b=launch("bridge")
            with ins.locked(self.root):
                self.assertEqual(ins.leases.inspect(self.root,ins.wp),{"active":2,"uncertain":0,"legacy":False})
                with self.assertRaisesRegex(RuntimeError,"reconcile"):ins.select(self.root,None,1)
            (state/"bridge.stop").touch();self.assertEqual(b.wait(timeout=10),0)
            with ins.locked(self.root):
                self.assertEqual(ins.leases.inspect(self.root,ins.wp)["active"],1)
            (state/"mcp.stop").touch();self.assertEqual(a.wait(timeout=10),0)
            with ins.locked(self.root):
                self.assertEqual(ins.leases.inspect(self.root,ins.wp)["active"],0)
                self.assertEqual(ins.select(self.root,None,1)["generation"],2)
        finally:
            if state.exists():
                for name in ("mcp","bridge"):(state/(name+".stop")).touch()
            for child in children:child.wait(timeout=20)
    def test_old_marker_refused(self):
        (self.root/"running.json").write_text(json.dumps({"schema":1}))
        with self.assertRaisesRegex(RuntimeError,"reconcile"):ins.run(self.root,["bridge"])
        self.assertTrue((self.root/"running.json").is_file())

    def test_empty_interrupted_lease_directory_refused(self):
        (self.root/"running.json").mkdir()
        self.assertEqual(ins.leases.inspect(self.root,ins.wp)["uncertain"],1)
        with self.assertRaisesRegex(RuntimeError,"reconcile"):ins.run(self.root,["bridge"])

    def test_console_interrupt_releases_lease_after_child_exit(self):
        # Ctrl+C is delivered to the launcher as well as the child. The child
        # handles it; the launcher must still release its record normally.
        import signal
        with ins.locked(self.root):
            ins.install(self.root,self.one,self.h1);ins.select(self.root,"0.1.0-rc.1",0)
        def interrupted_child(*args,**kwargs):
            signal.raise_signal(signal.SIGINT)
            return 3221225786  # STATUS_CONTROL_C_EXIT
        with patch.object(ins.subprocess,"call",side_effect=interrupted_child):
            self.assertEqual(ins.run(self.root,["bridge"]),3221225786)
        self.assertFalse((self.root/"running.json").exists())
        self.assertIs(signal.getsignal(signal.SIGINT),signal.default_int_handler)
        with ins.locked(self.root):self.assertEqual(ins.select(self.root,None,1)["generation"],2)

    def test_interrupt_during_admission_cancels_command(self):
        # Ctrl+C before dispatch: the command must not run, and the lease
        # is released normally rather than left uncertain.
        import signal
        with ins.locked(self.root):
            ins.install(self.root,self.one,self.h1);ins.select(self.root,"0.1.0-rc.1",0)
        real=ins.compatible
        def interrupted(*args,**kwargs):
            signal.raise_signal(signal.SIGINT)
            return real(*args,**kwargs)
        with patch.object(ins,"compatible",side_effect=interrupted),patch.object(ins.subprocess,"call") as dispatch:
            self.assertEqual(ins.run(self.root,["deploy","status","x"]),1)
            dispatch.assert_not_called()
        self.assertFalse((self.root/"running.json").exists())
        self.assertIs(signal.getsignal(signal.SIGINT),signal.default_int_handler)

    def test_launcher_publication_never_fails_a_committed_selection(self):
        with ins.locked(self.root):
            r=ins.install(self.root,self.one,self.h1)
            self.assertEqual(r["command"],str(self.root/"extensionops.py"))
            foreign=b"# operator's own script\n"
            (self.root/"extensionops.py").write_bytes(foreign)
            r=ins.select(self.root,"0.1.0-rc.1",0)
        self.assertEqual(r["generation"],1)
        self.assertIsNone(r["command"])
        self.assertIn("not a generated launcher",r["command_error"])
        self.assertEqual((self.root/"extensionops.py").read_bytes(),foreign)

    def test_synchronous_lease_setup_failure_cleans_owned_record(self):
        with ins.locked(self.root):
            ins.install(self.root,self.one,self.h1);ins.select(self.root,"0.1.0-rc.1",0)
        with patch.object(ins.leases.os,"fsync",side_effect=OSError("injected fsync")),patch.object(ins.subprocess,"call") as dispatch:
            with self.assertRaisesRegex(OSError,"injected fsync"):ins.run(self.root,["bridge"])
            dispatch.assert_not_called()
        self.assertFalse((self.root/"running.json").exists())
        with ins.locked(self.root):self.assertEqual(ins.select(self.root,None,1)["generation"],2)
