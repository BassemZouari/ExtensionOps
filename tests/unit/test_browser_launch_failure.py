"""Integrated JSONL manager failure injection. No real Edge launch."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import uuid
import test_isolated_ownership as fixture

class BrowserLaunchFailureTests(unittest.TestCase):
    def run_case(self,mode):
        with tempfile.TemporaryDirectory(prefix="eo-spawn-unit-") as temp:
            root=Path(temp)
            source=root/"source";source.mkdir()
            manifest=source/"manifest.json"
            manifest.write_text(json.dumps({"manifest_version":3,"name":"Fixture","version":"1.0.0"}),encoding="utf8")
            digest=hashlib.sha256(b"manifest.json\0"+hashlib.sha256(manifest.read_bytes()).digest()).hexdigest()
            trace=root/"trace.txt";tid=uuid.uuid4().hex
            commands=[{"action":"enroll-restart-verified","arg":str(source),"expectedDigest":digest,"transactionId":tid},
                      {"action":"list"},{"action":"close"}]
            runtime=root/"runtime"
            env=dict(os.environ,EXTENSIONOPS_HOME=str(runtime),EO_FIXTURE_FAILURE=mode,EO_FIXTURE_TRACE=str(trace))
            r=subprocess.run([fixture.NODE,"--require",str(fixture.REPO/"tests/unit/browser-launch-failure-fixture.cjs"),str(fixture.LAUNCHER),"session","fixture"],
                input="\n".join(map(json.dumps,commands))+"\n",env=env,capture_output=True,text=True,timeout=25,creationflags=subprocess.CREATE_NO_WINDOW)
            rows=[json.loads(line) for line in r.stdout.splitlines() if line.strip()]
            log=trace.read_text(encoding="utf8").splitlines()
            lock=runtime/"edge-extension-profiles"/"fixture.lock"
            journals=runtime/"edge-enrollment-journals"/"fixture"/tid
            events=[json.loads(f.read_text(encoding="utf8"))["event"] for f in sorted(journals.glob("*.json"))]
            return r,rows,log,lock.exists(),events

    def test_initial_failed_spawn_releases_only_after_absence_check(self):
        for mode,retained in (("initial-absent",False),("initial-live-unknown",True)):
            with self.subTest(mode=mode):
                r,rows,log,locked,events=self.run_case(mode)
                self.assertNotEqual(r.returncode,0,r.stderr)
                self.assertEqual(rows,[])
                self.assertEqual(log,["spawn-1","profile-absence-checked"])
                self.assertEqual(locked,retained)
                self.assertEqual(events,[])

    def test_failed_replacement_never_uses_old_handle_or_certifies_restart(self):
        for mode in ("replacement-sync","replacement-async"):
            with self.subTest(mode=mode):
                r,rows,log,locked,events=self.run_case(mode)
                self.assertNotEqual(r.returncode,0,r.stderr)
                self.assertEqual(len(rows),2,(rows,r.stderr))
                self.assertTrue(rows[0]["ready"])
                self.assertFalse(rows[1]["ok"])
                self.assertEqual(rows[1]["action"],"enroll-restart-verified")
                self.assertFalse(locked,r.stderr)
                self.assertEqual(log.count("1:Browser.close"),1)
                self.assertEqual(log.count("spawn-2"),1)
                self.assertIn("shutdown-verified",log)
                self.assertEqual(log[-1],"profile-absence-checked" if mode=="replacement-async" else "spawn-2")
                self.assertEqual(events[-1]["phase"],"terminal-unsuccessful")
                self.assertEqual(events[-1]["outcome"],"uncertain")
                self.assertNotIn("restart-observation",[e["phase"] for e in events])
                self.assertNotIn("terminal-success",[e["phase"] for e in events])

    def test_root_exit_refusal_identifies_reason_without_releasing_lease(self):
        for mode,reason,code,signal,observed,close_outcome in (
                ("close-nonzero","nonzero_exit",7,None,True,"acknowledged"),
                ("close-exit-before-ack","nonzero_exit",7,None,True,"rejected_after_abort"),
                ("close-signal","exit_without_code",None,"SIGTERM",True,"acknowledged"),
                ("close-deadline","exit_deadline",None,None,False,"acknowledged")):
            with self.subTest(mode=mode):
                r,rows,log,locked,events=self.run_case(mode)
                self.assertNotEqual(r.returncode,0,r.stderr)
                self.assertTrue(locked,r.stderr)
                self.assertEqual(log.count("1:Browser.close"),1)
                self.assertNotIn("spawn-2",log)
                self.assertNotIn("shutdown-verified",log)
                self.assertFalse(any(row.get("shutdown_verified") for row in rows))
                diagnostic=[json.loads(line) for line in r.stderr.splitlines() if line.startswith('{')]
                self.assertEqual(diagnostic,[{"event":"shutdown_root_unconfirmed","reason":reason,
                    "closeOutcome":close_outcome,"exitObserved":observed,"exitCode":code,"signal":signal}])
                self.assertIn("Browser shutdown unconfirmed; profile lease retained",r.stderr)
