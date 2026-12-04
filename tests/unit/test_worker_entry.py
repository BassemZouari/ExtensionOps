"""Ensure staging preserves worker URL semantics and reserved-file boundaries."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(REPO/"src/extensionops"))
import bridge as b
import stage as st
import transaction as tx

class WorkerEntryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        self.source=self.root/"source"
        self.source.mkdir()
        for module,root in ((b,self.root/"runtime"),(st,self.root/"runtime/deployments"),(tx,self.root/"runtime/deployments")):
            p=patch.object(module,"ROOT",root)
            p.start();self.addCleanup(p.stop)

    def prepare(self,worker,kind="classic"):
        manifest={"manifest_version":3,"name":"Fixture","version":"1.0","background":{"service_worker":worker,"type":kind}}
        (self.source/"manifest.json").write_text(json.dumps(manifest),encoding="utf8")
        original=self.source/worker
        original.parent.mkdir(parents=True,exist_ok=True)
        original.write_text("// original worker\n",encoding="utf8")
        return original

    def check_wrapper(self,worker,kind,entry,expected):
        original=self.prepare(worker,kind)
        before=original.read_bytes()
        result=st.stage("fixture",self.source)
        staged=Path(result["path"])
        manifest=json.loads((staged/"manifest.json").read_text(encoding="utf8"))
        self.assertEqual(manifest["background"]["service_worker"],entry)
        self.assertEqual((staged/entry).read_text(encoding="utf8"),expected)
        self.assertEqual((staged/worker).read_bytes(),before)
        self.assertEqual(original.read_bytes(),before)
        self.assertTrue((staged/"local-dev-reload.js").is_file())
        self.assertEqual(tx.digest_tree(staged),result["artifact_sha256"])

    def test_nested_classic(self):
        self.check_wrapper("src/engine/index.js","classic","src/engine/local-dev-entry.js",
                           'importScripts("index.js","../../local-dev-reload.js");\n')

    def test_nested_module(self):
        self.check_wrapper("src/engine/index.js","module","src/engine/local-dev-entry.js",
                           'import "./index.js";\nimport "../../local-dev-reload.js";\n')

    def test_root_classic_unchanged(self):
        self.check_wrapper("worker.js","classic","local-dev-entry.js",
                           'importScripts("worker.js","local-dev-reload.js");\n')

    def test_root_module_unchanged(self):
        self.check_wrapper("worker.js","module","local-dev-entry.js",
                           'import "./worker.js";\nimport "./local-dev-reload.js";\n')

    def test_reserved_nested_entry_refused(self):
        self.prepare("src/engine/index.js")
        p=self.source/"src/engine/LOCAL-DEV-ENTRY.js"
        p.write_text("original",encoding="utf8")
        with self.assertRaisesRegex(RuntimeError,"Reserved filename collision"):
            st.stage("fixture",self.source)
        self.assertEqual(p.read_text(encoding="utf8"),"original")
        self.assertFalse((st.ROOT/"fixture"/"extension").exists())

    def test_reserved_root_bridge_refused(self):
        self.prepare("src/engine/index.js")
        p=self.source/"local-dev-reload.js"
        p.write_text("original",encoding="utf8")
        with self.assertRaisesRegex(RuntimeError,"Reserved filename collision"):
            st.stage("fixture",self.source)
        self.assertEqual(p.read_text(encoding="utf8"),"original")
