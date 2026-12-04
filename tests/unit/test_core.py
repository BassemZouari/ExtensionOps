import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src" / "extensionops"))
import bridge
import stage

class CoreTests(unittest.TestCase):
    def test_identity(self):
        self.assertEqual(bridge.name("a"*32), "org.extensionops.dev_reload."+"a"*32)
        for value in ("", "../bad", "q"*32, "a"*31, None):
            with self.assertRaises(RuntimeError):
                bridge.eid_ok(value)

    def test_render(self):
        rendered = bridge.render("b"*32, "build-123")
        self.assertIn("org.extensionops.dev_reload."+"b"*32, rendered)
        self.assertIn("build-123", rendered)
        self.assertNotIn("__HOST__", rendered)
        with self.assertRaises(RuntimeError):
            bridge.render("b"*32, "unsafe build")

    def test_atomic_and_lock(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            bridge.atomic(p/"state.json", {"generation": 1})
            bridge.atomic(p/"state.json", {"generation": 2})
            self.assertEqual(bridge.read(p/"state.json"), {"generation": 2})

    def test_mcp_deny_unapproved_id(self):
        request = {"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"dev_extension_status","arguments":{"id":"b"*32}}}
        p = subprocess.run([sys.executable, str(REPO/"extensionops.py"), "mcp", "--allow-id", "a"*32], input=json.dumps(request)+"\n", text=True, capture_output=True, timeout=15)
        self.assertEqual(p.returncode, 0)
        self.assertTrue(json.loads(p.stdout)["result"]["isError"])

    def test_stager_separate_artifact(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            source=root/"source"
            source.mkdir()
            manifest={"manifest_version":3,"name":"Example","version":"1.0","background":{"service_worker":"worker.js"}}
            (source/"manifest.json").write_text(json.dumps(manifest), encoding="utf8")
            (source/"worker.js").write_text("// original", encoding="utf8")
            with patch.object(stage,"ROOT",root/"deployments"):
                first=stage.stage("unit-dev",source)
                self.assertEqual(bridge.read(source/"manifest.json"),manifest)
                staged=bridge.read(Path(first["path"])/"manifest.json")
                self.assertIn("nativeMessaging",staged["permissions"])
                self.assertNotEqual(staged["name"],manifest["name"])
                (source/"worker.js").write_text("// updated",encoding="utf8")
                second=stage.stage("unit-dev",source)
                self.assertEqual(first["id"],second["id"])
                self.assertNotEqual(first["build"],second["build"])
                self.assertTrue(second["previous_retained"])
                with self.assertRaises(RuntimeError):
                    stage.stage("unit-dev",source)

if __name__ == "__main__":
    unittest.main()
