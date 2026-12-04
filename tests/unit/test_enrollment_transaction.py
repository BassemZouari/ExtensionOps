"""Run transport-independent enrollment and filesystem journal tests."""
import subprocess, unittest, shutil
from pathlib import Path
REPO=Path(__file__).resolve().parents[2]
class EnrollmentTransactionTests(unittest.TestCase):
    def test_node_transaction_suite(self):
        node=shutil.which("node.exe") or shutil.which("node")
        r=subprocess.run([node,"--test",str(REPO/"tests/unit/enrollment-transaction.test.cjs")],
                         capture_output=True,text=True,timeout=40,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(r.returncode,0,r.stdout+r.stderr)
