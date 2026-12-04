"""Validate release input policy and archive construction without enrollment."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import unittest
import zipfile
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location("release_package",ROOT/"scripts/package-release.py")
pkg=importlib.util.module_from_spec(spec)
spec.loader.exec_module(pkg)

class ReleasePackagingTests(unittest.TestCase):
    def test_source_allowlist(self):
        for name in ("src/extensionops/bridge.py","scripts/package-release.py","README.md"):
            self.assertTrue(pkg.allowed(name))
        for name in ("../README.md","/README.md","build/Host.exe","src/channels/config.json",
                     "tests/.env","src/data.exe","src/../README.md","src/a\\b.py"):
            self.assertFalse(pkg.allowed(name),name)

    def test_archive_reproducible_and_manifest_matches(self):
        commit="a"*40
        def git(*args):
            if args[0]=="rev-parse":return (commit+"\n").encode()
            if args[0]=="ls-tree":return b"100644 blob abc\tREADME.md\0"
            if args[0]=="cat-file":return b"Fixture readme\n"
            raise AssertionError(args)
        with patch.object(pkg,"git",side_effect=git):
            a=pkg.build(commit,"0.1.0-rc.1")
            b=pkg.build(commit,"0.1.0-rc.1")
        self.assertEqual(a,b)
        with zipfile.ZipFile(io.BytesIO(a)) as z:
            prefix="ExtensionOps-0.1.0-rc.1/"
            manifest=json.loads(z.read(prefix+"RELEASE-MANIFEST.json"))
            self.assertEqual(manifest["commit"],commit)
            self.assertEqual(manifest["files"]["README.md"],hashlib.sha256(z.read(prefix+"README.md")).hexdigest())

    def test_nonregular_entry_refused(self):
        with patch.object(pkg,"git",side_effect=[b"a"*40+b"\n",b"120000 blob abc\tREADME.md\0"]):
            with self.assertRaisesRegex(RuntimeError,"Non-regular"):
                pkg.build("a"*40,"0.1.0-rc.1")

if __name__=="__main__":
    unittest.main()
