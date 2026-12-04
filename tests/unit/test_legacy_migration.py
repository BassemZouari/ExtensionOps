"""Read-only migration preflight tests with synthetic legacy state."""
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

REPO=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location("migration",REPO/"scripts/plan-legacy-migration.py")
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

class MigrationTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.legacy=self.root/"legacy";self.dest=self.legacy/"deployments"/"fixture"
        self.target=self.dest/"extension";self.target.mkdir(parents=True)
        self.key=base64.b64encode(b"synthetic public key material").decode()
        self.eid="".join(chr(97+int(c,16)) for c in hashlib.sha256(base64.b64decode(self.key)).hexdigest()[:32])
        self.old="local.agents.dev_reload."+self.eid
        self.new="org.extensionops.dev_reload."+self.eid
        self.channel=self.legacy/"channels"/self.eid;self.channel.mkdir(parents=True)
        self.source=self.root/"source";self.source.mkdir()
        self.write(self.dest/"identity.json",{"id":self.eid,"key":self.key,"source":str(self.source)})
        self.write(self.dest/"staged.json",{"id":self.eid,"deployment":"fixture","path":str(self.target),"name":"Fixture","version":"1.0","build":"a"*64})
        self.write(self.channel/"config.json",{"extension_id":self.eid})
        self.write(self.channel/"native-host.json",{"name":self.old,"description":"Local development self-reload only","path":str(self.channel/"Host.exe"),"type":"stdio","allowed_origins":["chrome-extension://"+self.eid+"/"]})
        self.write(self.target/"manifest.json",{"manifest_version":3,"key":self.key,"name":"Fixture","version":"1.0"})
        (self.target/"local-dev-reload.js").write_text('const HOST = "'+self.old+'";\nconst BUILD = "'+"a"*64+'";',encoding="utf8")
        (self.channel/"Host.exe").write_bytes(b"fixture")
        self.regs={self.old:{"state":"present","manifest":str(self.channel/"native-host.json")},self.new:{"state":"absent"}}
        p=patch.object(m,"registration",side_effect=lambda name:self.regs[name]);p.start();self.addCleanup(p.stop)
    def write(self,path,obj):path.write_text(json.dumps(obj),encoding="utf8")
    def snapshot(self):
        return {p.relative_to(self.root).as_posix():p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
    def test_idle_is_read_only_not_cutover(self):
        before=self.snapshot()
        p=m.plan(self.legacy,"fixture")
        self.assertEqual(before,self.snapshot())
        self.assertEqual(p["blockers"],["explicit_browser_and_host_cutover_required"])
        self.assertFalse(p["cutover_ready"])
        self.assertEqual(p["artifact_sha256"],m.tree(self.target))
    def test_active_previous_pending_and_conflict_reported(self):
        (self.dest/"previous").mkdir()
        (self.dest/"archive-1").mkdir()
        (self.channel/"request.json").write_text("{}")
        self.regs[self.new]={"state":"conflict"}
        with patch.object(m,"busy",return_value=True):
            p=m.plan(self.legacy,"fixture")
        self.assertTrue(p["legacy_connected"])
        self.assertEqual(p["history_count"],1)
        self.assertIn("legacy_worker_connected",p["blockers"])
        self.assertIn("previous_artifact_requires_reconciliation",p["blockers"])
        self.assertIn("pending_legacy_operation",p["blockers"])
        self.assertIn("new_host_registration_conflict",p["blockers"])
    def test_wrong_registry_refused(self):
        self.regs[self.old]={"state":"present","manifest":"other"}
        with self.assertRaisesRegex(RuntimeError,"registration mismatch"):m.plan(self.legacy,"fixture")
    def test_wrong_wrapper_refused(self):
        (self.target/"local-dev-reload.js").write_text("other")
        with self.assertRaisesRegex(RuntimeError,"wrapper identity"):m.plan(self.legacy,"fixture")
    def test_wrong_public_key_refused(self):
        self.write(self.dest/"identity.json",{"id":"a"*32,"key":self.key,"source":str(self.source)})
        with self.assertRaisesRegex(RuntimeError,"Public key"):m.plan(self.legacy,"fixture")
if __name__=="__main__":unittest.main()
