"""Installed payloads refuse unsupported entry; the root command delegates."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src" / "extensionops"))
import release_route as rr


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in ("EXTENSIONOPS_ADMITTED_RELEASE", "EXTENSIONOPS_HOME")}
    env.update(extra)
    return env


class ReleaseRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "installation"
        self.payload = self.root / "releases" / "9.9.9-test.1"
        for part in ("extensionops.py", "src", "scripts"):
            source = REPO / part
            if source.is_dir():
                shutil.copytree(source, self.payload / part, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                self.payload.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, self.payload / part)
        (self.payload / "installed.json").write_text("{}", encoding="utf8")
        self.state = Path(self.temp.name) / "state"
        self.state.mkdir()

    def run_payload(self, argv, **env):
        return subprocess.run([sys.executable, *argv], cwd=self.temp.name, capture_output=True, text=True,
                              encoding="utf8", timeout=60, env=clean_env(EXTENSIONOPS_HOME=str(self.state), **env),
                              creationflags=subprocess.CREATE_NO_WINDOW)

    def assert_refused(self, p):
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        error = json.loads(p.stdout.splitlines()[-1])
        self.assertIs(error["ok"], False)
        self.assertIn("only through the installer", error["error"])
        self.assertIn(str(self.root / "extensionops.py"), error["error"])

    def test_direct_payload_entry_points_refused_before_effects(self):
        for argv in ([str(self.payload / "extensionops.py"), "stage", "fixture", "--source", str(self.state)],
                     [str(self.payload / "src/extensionops/transaction.py"), "status", "fixture"],
                     [str(self.payload / "src/extensionops/bridge.py"), "status", "--id", "a" * 32]):
            self.assert_refused(self.run_payload(argv))
        self.assertEqual(list(self.payload.rglob("__pycache__")), [])
        # An external import is refused too. CPython caches the directly
        # imported module before its code runs, so at most that one file can
        # appear; installer status reports it and repair quarantines it.
        self.assert_refused(self.run_payload(["-c", "import sys; sys.path.insert(0, sys.argv[1]); import stage",
                                              str(self.payload / "src/extensionops")]))
        cached = [p.name for p in self.payload.rglob("*.pyc")]
        self.assertTrue(all(n.startswith("stage.") for n in cached), cached)
        self.assertEqual(list(self.state.iterdir()), [], "refused entry created state")

    def test_node_adapter_refused(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node.js unavailable")
        p = subprocess.run([node, str(self.payload / "src/browsers/edge-isolated.cjs"), "list", "x"],
                           capture_output=True, text=True, encoding="utf8", timeout=60,
                           env=clean_env(EXTENSIONOPS_HOME=str(self.state)), creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("only through the installer", p.stdout)

    def test_admitted_payload_and_installer_entry_allowed(self):
        p = self.run_payload([str(self.payload / "extensionops.py"), "bridge", "render", "--id", "a" * 32, "--build", "b1"],
                             EXTENSIONOPS_ADMITTED_RELEASE=str(self.payload))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("org.extensionops.dev_reload." + "a" * 32, p.stdout)
        # A marker for a different payload does not admit this one.
        other = self.root / "releases" / "9.9.8-test.1"
        other.mkdir()
        self.assert_refused(self.run_payload([str(self.payload / "extensionops.py"), "bridge", "status", "--id", "a" * 32],
                                             EXTENSIONOPS_ADMITTED_RELEASE=str(other)))
        self.assertTrue(rr.admitted(self.payload, environ={}, main=str(self.payload / "scripts" / "install-release.py")))
        self.assertFalse(rr.admitted(self.payload, environ={}, main=str(self.payload / "extensionops.py")))

    def lease(self, owner_pid, version=None):
        records = self.root / "running.json"
        records.mkdir(exist_ok=True)
        record = {"token": "c" * 32, "schema": 2, "version": version or self.payload.name,
                  "generation": 1, "command": "bridge", "owner_pid": owner_pid}
        (records / ("c" * 32)).write_bytes(b"\0" + json.dumps(record).encode())

    def test_older_installer_run_admitted_by_its_lease(self):
        # Installers before the admission variable hold a lease naming their
        # own PID and the payload version; only their direct child is admitted.
        self.lease(4242)
        main = str(self.payload / "extensionops.py")
        self.assertTrue(rr.admitted(self.payload, environ={}, main=main, parent=4242))
        self.assertFalse(rr.admitted(self.payload, environ={}, main=main, parent=4243))
        self.lease(4242, version="9.9.8-test.1")
        self.assertFalse(rr.admitted(self.payload, environ={}, main=main, parent=4242))

    def test_older_installer_lineage_end_to_end(self):
        # A stand-in for an older installer's `run`: it records a lease with
        # its own PID, then starts the payload with no admission variable.
        parent = "\n".join([
            "import json,os,subprocess,sys",
            "from pathlib import Path",
            "root=Path(sys.argv[1]);payload=Path(sys.argv[2])",
            "d=root/'running.json';d.mkdir(exist_ok=True)",
            "r={'token':'d'*32,'schema':2,'version':payload.name,'generation':1,'command':sys.argv[3],'owner_pid':os.getpid()}",
            "(d/('d'*32)).write_bytes(bytes(1)+json.dumps(r).encode())",
            "sys.exit(subprocess.call([sys.executable,'-B',str(payload/'extensionops.py'),*sys.argv[3:]]))",
        ])
        p = self.run_payload(["-c", parent, str(self.root), str(self.payload), "bridge", "render", "--id", "a" * 32, "--build", "b1"])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("org.extensionops.dev_reload." + "a" * 32, p.stdout)
        if shutil.which("node"):
            # Admission propagates to the Node adapter started by the payload.
            p = self.run_payload(["-c", parent, str(self.root), str(self.payload), "isolated", "list", "x"])
            self.assertNotEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertIn("Usage", p.stdout + p.stderr)
        self.assertEqual(list(self.payload.rglob("__pycache__")), [])

    def test_checkouts_and_extracted_archives_unaffected(self):
        self.assertTrue(rr.admitted(REPO, environ={}, main=None))
        (self.payload / "installed.json").unlink()
        self.assertTrue(rr.admitted(self.payload, environ={}, main=None))


class RootLauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copy2(REPO / "scripts/root-launcher.py", self.root / "extensionops.py")
        self.installer = self.root / "releases" / "1.0.0" / "scripts" / "install-release.py"
        self.installer.parent.mkdir(parents=True)
        # A stand-in installer that echoes its argv.
        self.installer.write_text("import json,sys;print(json.dumps(sys.argv[1:]))", encoding="utf8")

    def launch(self, *argv):
        return subprocess.run([sys.executable, str(self.root / "extensionops.py"), *argv], capture_output=True,
                              text=True, encoding="utf8", timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)

    def test_no_active_release(self):
        p = self.launch("status")
        self.assertEqual(p.returncode, 1)
        self.assertIn("No active release", json.loads(p.stdout)["error"])
        (self.root / "active.json").write_text(json.dumps({"generation": 1, "version": "..\\evil"}), encoding="utf8")
        self.assertEqual(self.launch("status").returncode, 1)

    def test_delegates_to_active_installer(self):
        (self.root / "active.json").write_text(json.dumps({"generation": 3, "version": "1.0.0"}), encoding="utf8")
        root = str(self.root)
        self.assertEqual(json.loads(self.launch("status").stdout), ["--root", root, "status"])
        self.assertEqual(json.loads(self.launch("deploy", "status", "x").stdout), ["--root", root, "run", "deploy", "status", "x"])
        self.assertEqual(json.loads(self.launch("doctor", "--all").stdout), ["--root", root, "doctor", "--all"])
        self.assertEqual(json.loads(self.launch("run", "bridge", "status").stdout), ["--root", root, "run", "bridge", "status"])


if __name__ == "__main__":
    unittest.main()
