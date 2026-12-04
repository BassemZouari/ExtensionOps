"""Channel crash and ownership regression tests; no personal browser access."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

REPO=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(REPO/"src/extensionops"))
import bridge as b

def random_id():
    return "".join(chr(97+int(c,16)) for c in uuid.uuid4().hex)

class ChannelTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.eid=random_id()
        self.p=self.root/"channels"/self.eid
        self.p.mkdir(parents=True)
        for key,value in (("ROOT",self.root),("CHANNELS",self.root/"channels")):
            p=patch.object(b,key,value)
            p.start()
            self.addCleanup(p.stop)
        p=patch.object(b,"enrolled",return_value=self.p)
        p.start()
        self.addCleanup(p.stop)

    def request(self,expiry):
        req={"type":"reload","nonce":uuid.uuid4().hex,"boot":"a"*32,"build":"build-v2","expires":expiry}
        b.atomic(self.p/"request.json",req)
        return req

    def test_pending_preserved_and_reload_refused(self):
        req=self.request(int(time.time())+30)
        with patch.object(b,"status",return_value={"connected":False}):
            result=b.recover(self.eid)
            self.assertEqual(result["state"],"pending")
            with self.assertRaisesRegex(RuntimeError,"Unreconciled"):
                b.reload(self.eid,"build-v2")
        self.assertEqual(b.read(self.p/"request.json"),req)

    def test_expired_uncertain_not_success(self):
        req=self.request(int(time.time())-3)
        with patch.object(b,"status",return_value={"connected":False}):
            result=b.recover(self.eid)
        self.assertEqual(result["state"],"expired_uncertain")
        self.assertEqual(b.read(self.p/"last-request.json")["request"],req)
        self.assertFalse((self.p/"request.json").exists())

    def test_exact_acknowledged_receipt(self):
        req=self.request(int(time.time())+30)
        status={"connected":True,"extension_id":self.eid,"boot":"b"*32,"ack":req["nonce"],"build":req["build"]}
        with patch.object(b,"status",return_value=status):
            result=b.recover(self.eid)
            self.assertEqual(b.recover(self.eid),{"state":"idle"})
        self.assertEqual(result["state"],"acknowledged")
        self.assertEqual(result["observed"],status)
        self.assertFalse((self.p/"request.json").exists())

    def test_transient_disconnected_snapshot_before_dispatch(self):
        good={"connected":True,"extension_id":self.eid,"boot":"a"*32,"build":"build-v1"}
        with patch.object(b,"status",side_effect=[{"connected":False},good]) as status:
            self.assertEqual(b.wait_for_worker(self.eid,1),good)
        self.assertEqual(status.call_count,2)
        self.assertFalse((self.p/"request.json").exists())

    def test_wrong_worker_or_id_cannot_ack(self):
        req=self.request(int(time.time())+30)
        good={"connected":True,"extension_id":self.eid,"boot":"b"*32,"ack":req["nonce"],"build":req["build"]}
        for bad in (dict(good,boot=req["boot"]),dict(good,extension_id=random_id()),dict(good,ack="d"*32),dict(good,build="wrong"),dict(good,connected=False)):
            self.assertFalse(b.acknowledgement(self.eid,req,bad))
        self.assertTrue(b.acknowledgement(self.eid,req,good))

    def test_corrupt_request_preserved(self):
        req={"type":"reload","nonce":"not-valid"}
        b.atomic(self.p/"request.json",req)
        with self.assertRaisesRegex(RuntimeError,"Invalid prior request"):
            b.recover(self.eid)
        self.assertEqual(b.read(self.p/"request.json"),req)

    def test_managed_raw_reload_refused(self):
        dest=self.root/"deployments"/"owned"
        dest.mkdir(parents=True)
        b.atomic(dest/"identity.json",{"id":self.eid})
        with patch.object(b,"_reload_locked") as reload:
            with self.assertRaisesRegex(RuntimeError,"Managed deployment"):
                b.reload(self.eid,"build-v2")
            reload.assert_not_called()

    def test_mutex_process_death_and_durable_request(self):
        req={"type":"reload","nonce":uuid.uuid4().hex,"boot":"a"*32,"build":"build-v2","expires":int(time.time())+90}
        script=("import sys,time,json;from pathlib import Path;"
                "sys.path.insert(0,sys.argv[1]);import bridge as b;"
                "ctx=b.channel_lock(sys.argv[2]);ctx.__enter__();"
                "b.atomic(Path(sys.argv[3]),json.loads(sys.argv[4]));"
                "print('LOCKED',flush=True);time.sleep(60)")
        proc=subprocess.Popen([sys.executable,"-u","-c",script,str(REPO/"src/extensionops"),self.eid,str(self.p/"request.json"),json.dumps(req)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(),"LOCKED")
            with self.assertRaisesRegex(RuntimeError,"busy"):
                b.recover(self.eid)
        finally:
            proc.kill()
            proc.wait(timeout=10)
            proc.stdout.close()
            proc.stderr.close()
        with patch.object(b,"status",return_value={"connected":False}):
            self.assertEqual(b.recover(self.eid)["state"],"pending")
        self.assertEqual(b.read(self.p/"request.json"),req)

if __name__=="__main__":
    unittest.main()
