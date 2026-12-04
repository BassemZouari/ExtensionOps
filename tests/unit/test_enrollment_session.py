"""Failure-injection tests for strict enrollment acceptance evidence."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"e2e"))
from enrollment_session import Session,cleanup_fixture,BROWSER_SHUTDOWN_TIMEOUT,RESTART_ENROLLMENT_TIMEOUT

MANAGER="""
import sys,json,time
mode=sys.argv[1]
if mode=='late':time.sleep(.35)
if mode=='bad-ready':print('not json',flush=True)
else:print(json.dumps({'ready':True,'pid':123}),flush=True)
for line in sys.stdin:
    if json.loads(line).get('action')=='close':
        if mode!='no-receipt':
            print(json.dumps({'action':'close','ok':mode!='bad-close',
                   'shutdown_verified':mode!='unverified-close'}),flush=True)
        sys.exit(7 if mode=='bad-exit' else 0)
"""

class EnrollmentSessionTests(unittest.TestCase):
    def make(self,mode,timeout=2):
        s=Session([sys.executable,"-u","-c",MANAGER,mode],dict(os.environ),
                  timeout=timeout,shutdown_timeout=3)
        def cleanup():
            if s.process and s.process.poll() is None:
                s.process.terminate();s.process.wait(timeout=3)
            if s.process:
                for pipe in (s.process.stdin,s.process.stdout):
                    if pipe and not pipe.closed:pipe.close()
        self.addCleanup(cleanup)
        return s
    def test_default_shutdown_budget_covers_browser_close_and_drain(self):
        session=Session([], {})
        self.assertEqual(session.shutdown_timeout,BROWSER_SHUTDOWN_TIMEOUT)
        self.assertGreaterEqual(session.shutdown_timeout,12+8+20+10)

    def test_restart_command_gets_its_own_budget(self):
        from unittest.mock import MagicMock
        s=Session([],{},timeout=45)
        s.process=MagicMock()
        s.process.poll.return_value=None
        with patch.object(s,"receive",return_value={"ok":True,"action":"enroll-restart-verified"}) as receive:
            s.cmd("enroll-restart-verified")
            receive.assert_called_once_with(timeout=RESTART_ENROLLMENT_TIMEOUT)
        with patch.object(s,"receive",return_value={"ok":True,"action":"list"}) as receive:
            s.cmd("list")
            receive.assert_called_once_with(timeout=45)
        s.timeout=120
        with patch.object(s,"receive",return_value={"ok":True,"action":"enroll-restart-verified"}) as receive:
            s.cmd("enroll-restart-verified")
            receive.assert_called_once_with(timeout=120)

    def test_startup_timeout_still_owns_and_closes_manager(self):
        s=self.make("late",.1)
        with self.assertRaisesRegex(RuntimeError,"timed out"):s.launch()
        self.assertIsNotNone(s.process)
        s.close()
        self.assertTrue(s.shutdown_verified)
        self.assertEqual(s.process.poll(),0)
    def test_malformed_readiness_can_be_cleaned_up(self):
        s=self.make("bad-ready")
        with self.assertRaisesRegex(RuntimeError,"invalid JSON"):s.launch()
        s.close()
        self.assertTrue(s.shutdown_verified)
        self.assertEqual(s.process.poll(),0)
    def test_bad_shutdown_evidence_waits_but_never_certifies(self):
        for mode in ("bad-close","unverified-close","no-receipt","bad-exit"):
            with self.subTest(mode=mode):
                s=self.make(mode).launch()
                with self.assertRaisesRegex(RuntimeError,"shutdown receipt|exited with code"):s.close()
                self.assertFalse(s.shutdown_verified)
                self.assertIsNotNone(s.process.poll())
    def test_cleanup_retains_lock_and_original_error(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"fixture"
            (root/"runtime"/"edge-extension-profiles"/"owned.lock").mkdir(parents=True)
            ev={"error":"strict durability failed"}
            cleanup_fixture(root,lambda:True,ev)
            self.assertEqual(ev["error"],"strict durability failed")
            self.assertFalse(ev["cleanup"])
            self.assertEqual(ev["retainedRoot"],str(root))
            self.assertIn("lease retained",ev["cleanupErrors"][0])
    def test_cleanup_records_multiple_errors_and_retained_root(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"fixture";root.mkdir()
            ev={"error":"primary"}
            def fail():raise OSError("server close failed")
            def remove(_):raise PermissionError("locked fixture")
            cleanup_fixture(root,lambda:True,ev,[fail],remove=remove)
            self.assertEqual(ev["error"],"primary")
            self.assertEqual(ev["cleanupErrors"],["server close failed","locked fixture"])
            self.assertEqual(ev["retainedRoot"],str(root))
    def test_unverified_shutdown_never_removes_root(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)/"fixture";root.mkdir()
            ev={}
            cleanup_fixture(root,lambda:False,ev)
            self.assertFalse(ev["cleanup"]);self.assertTrue(root.exists())
