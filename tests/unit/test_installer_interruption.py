"""Regressions for independently reviewed installer failure modes."""
import ctypes
from ctypes import wintypes
import unittest
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

import test_install_release as fixture
from test_install_release import bundle, ins, REPO

class InstallerInterruptionTests(unittest.TestCase):
    setUp=fixture.InstallationTests.setUp
    def test_failed_staging_verification_does_not_publish_version(self):
        with ins.locked(self.root):
            with patch.object(ins,"verify_payload",side_effect=RuntimeError("injected verification failure")):
                with self.assertRaisesRegex(RuntimeError,"injected"):
                    ins.install(self.root,self.one,self.h1)
            self.assertFalse(ins.release_dir(self.root,"0.1.0-rc.1").exists())
            self.assertEqual(list((self.root/"releases").iterdir()),[])
            ins.install(self.root,self.one,self.h1)

    def test_killed_launcher_blocks_mutation(self):
        version="0.1.0-crash.1"
        archive=self.dir/"crash.zip"
        source=b"""import os,time
from pathlib import Path
state=Path(os.environ['EXTENSIONOPS_HOME'])
(state/'started').write_text(str(os.getpid()))
deadline=time.monotonic()+15
while not (state/'stop').exists() and time.monotonic()<deadline:time.sleep(.05)
(state/'finished').write_text('done')
"""
        checksum=bundle(archive,version,{"extensionops.py":source})
        with ins.locked(self.root):
            ins.install(self.root,archive,checksum)
            ins.select(self.root,version,0)
        state=self.root/"state"/version
        proc=subprocess.Popen([sys.executable,str(REPO/"scripts/install-release.py"),"--root",str(self.root),"run","bridge"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
        kernel=ctypes.WinDLL("kernel32",use_last_error=True)
        kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
        kernel.OpenProcess.restype=wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
        kernel.WaitForSingleObject.restype=wintypes.DWORD
        kernel.CloseHandle.argtypes=[wintypes.HANDLE]
        handle=None
        try:
            deadline=time.monotonic()+10
            while not (state/"started").exists() and time.monotonic()<deadline:
                if proc.poll() is not None:raise RuntimeError("Launcher exited early")
                time.sleep(.05)
            self.assertTrue((state/"started").exists())
            pid=int((state/"started").read_text())
            handle=kernel.OpenProcess(0x00100000,False,pid)
            self.assertTrue(handle)
            proc.kill();proc.wait(timeout=10)
            self.assertTrue((self.root/"running.json").exists())
            with ins.locked(self.root):
                for operation in (lambda:ins.select(self.root,None,1),
                                  lambda:ins.install(self.root,self.one,self.h1),
                                  lambda:ins.uninstall(self.root,version)):
                    with self.assertRaisesRegex(RuntimeError,"reconcile"):
                        operation()
            with self.assertRaisesRegex(RuntimeError,"reconcile"):
                ins.run(self.root,["bridge"])
        finally:
            if state.exists():
                (state/"stop").write_text("stop")
                deadline=time.monotonic()+17
                while not (state/"finished").exists() and time.monotonic()<deadline:
                    if not (state/"started").exists() and proc.poll() is not None:break
                    time.sleep(.05)
            if handle:
                try:self.assertEqual(kernel.WaitForSingleObject(handle,20000),0)
                finally:kernel.CloseHandle(handle)
            if proc.poll() is None:proc.kill();proc.wait(timeout=10)
        self.assertTrue((state/"finished").exists())
        self.assertTrue((self.root/"running.json").exists())
