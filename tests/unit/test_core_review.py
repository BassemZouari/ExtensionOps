"""Regression coverage for the independent native protocol review."""
import ctypes
import json
import queue
import struct
import subprocess
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch, MagicMock

import test_channel_recovery as channel
import test_native_path_safety as native
from test_channel_recovery import b

class ReconciliationReviewTests(unittest.TestCase):
    setUp=channel.ChannelTests.setUp
    request=channel.ChannelTests.request

    def test_committed_receipt_survives_interrupted_unlink_and_disconnect(self):
        req=self.request(int(time.time())-3)
        status={"connected":True,"extension_id":self.eid,"boot":"b"*32,
                "ack":req["nonce"],"build":req["build"]}
        receipt={"state":"acknowledged","request":req,"observed":status,
                 "reconciled_at":int(time.time())}
        b.atomic(self.p/"last-request.json",receipt)
        with patch.object(b,"status",side_effect=AssertionError("Do not reobserve finalized request")):
            self.assertEqual(b.recover(self.eid),receipt)
        self.assertEqual(b.read(self.p/"last-request.json"),receipt)
        self.assertFalse((self.p/"request.json").exists())

    def test_invalid_matching_receipt_fails_closed(self):
        req=self.request(int(time.time())-3)
        b.atomic(self.p/"last-request.json",{"state":"acknowledged","request":req,
                  "observed":{"connected":False},"reconciled_at":int(time.time())})
        with self.assertRaisesRegex(RuntimeError,"Invalid matching receipt outcome"):
            b.recover(self.eid)
        self.assertEqual(b.read(self.p/"request.json"),req)

    def test_access_denial_is_not_a_connection(self):
        status={"extension_id":self.eid,"boot":"a"*32,"build":"build-v1",
                "seen":int(time.time())}
        b.atomic(self.p/"status.json",status)
        (self.p/"connected.lock").touch()
        kernel=MagicMock()
        kernel.CreateFileW.return_value=ctypes.c_void_p(-1).value
        with patch.object(ctypes,"WinDLL",return_value=kernel):
            with patch.object(ctypes,"get_last_error",return_value=5):
                self.assertFalse(b.status(self.eid)["connected"])
                with self.assertRaises(OSError):
                    b.lease_busy(self.p)
            with patch.object(ctypes,"get_last_error",return_value=32):
                self.assertTrue(b.status(self.eid)["connected"])
                self.assertTrue(b.lease_busy(self.p))

    def test_slow_publication_does_not_restart_timeout(self):
        now=[1000.0]
        def sleep(seconds):now[0]+=seconds
        fake=SimpleNamespace(time=lambda:now[0],monotonic=lambda:now[0],sleep=sleep)
        real=b.atomic
        def slow(path,obj):
            real(path,obj)
            if path.name=="request.json":now[0]+=7
        before={"connected":True,"extension_id":self.eid,"boot":"a"*32,"build":"build-v1"}
        with patch.object(b,"time",fake),patch.object(b,"atomic",side_effect=slow),\
             patch.object(b,"wait_for_worker",return_value=before),\
             patch.object(b,"status",return_value={"connected":False}):
            with self.assertRaisesRegex(RuntimeError,"outcome uncertain"):
                b._reload_locked(self.eid,"build-v2",5)
        self.assertEqual(now[0],1007.0)
        self.assertEqual(b.read(self.p/"last-request.json")["state"],"expired_uncertain")
        self.assertFalse((self.p/"request.json").exists())

class NativeRetirementReviewTests(unittest.TestCase):
    setUp=native.NativePathTests.setUp

    def test_retirement_marker_suppresses_dispatch_without_killing_worker(self):
        proc=subprocess.Popen([str(self.exe),"chrome-extension://"+native.EID+"/"],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        frames=queue.Queue()
        def read_frames():
            while True:
                head=proc.stdout.read(4)
                if len(head)!=4:return
                frames.put(json.loads(proc.stdout.read(struct.unpack("<I",head)[0])))
        reader=threading.Thread(target=read_frames,daemon=True)
        reader.start()
        boot="a"*32
        hello=json.dumps({"type":"hello","boot":boot,"build":"build-v1","ack":""}).encode()
        try:
            proc.stdin.write(struct.pack("<I",len(hello))+hello);proc.stdin.flush()
            deadline=time.monotonic()+10
            while not (self.channel/"status.json").exists() and time.monotonic()<deadline:
                if proc.poll() is not None:raise RuntimeError("Native host exited")
                time.sleep(.05)
            self.assertTrue((self.channel/"status.json").exists())
            self.assertEqual(frames.get(timeout=5),{"type":"migration-capabilities","boot":boot,"build":"build-v1"})
            # A legacy worker deliberately ignores the challenge. It must
            # retain ordinary reload compatibility, without migration grants.
            status=b.read(self.channel/"status.json")
            self.assertEqual(status["migration_protocol"],0)
            self.assertIs(status["migration_activate"],False)
            self.assertIs(status["migration_health"],False)
            self.assertTrue(b.lease_busy(self.channel))
            marker=self.channel/"retiring.json"
            b.atomic(marker,{"fixture":True})
            req={"type":"reload","nonce":"b"*32,"boot":boot,"build":"build-v2",
                 "expires":int(time.time())+1}
            b.atomic(self.channel/"request.json",req)
            # Leave the retirement marker present through request expiry.
            time.sleep(2.5)
            self.assertTrue(frames.empty(),"Reload dispatched during retirement")
            self.assertIsNone(proc.poll())
            marker.unlink()
            time.sleep(.5)
            self.assertTrue(frames.empty(),"Expired request dispatched")
            b.atomic(self.channel/"request.json",dict(req,nonce="c"*32,expires=int(time.time())+10))
            result=frames.get(timeout=5)
            self.assertEqual(result["nonce"],"c"*32)
            self.assertEqual(result["build"],"build-v2")
        finally:
            proc.stdin.close()
            try:proc.wait(timeout=5)
            except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=5)
            reader.join(timeout=5)
            proc.stdout.close();proc.stderr.close()
        self.assertEqual(proc.returncode,0)
        self.assertFalse(b.lease_busy(self.channel))
