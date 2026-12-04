"""Real mailbox persistence and process-death tests; synthetic worker only."""
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

import test_channel_recovery as fixture
import bridge as b

CHILD = r'''
import os,sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
import bridge as b
eid,boundary,outcome=sys.argv[2:5]
p=b.directory(eid)
real_atomic=b.atomic
real_unlink=Path.unlink

def stop(name):
    if boundary==name:
        print('DURABLE:'+name,flush=True)
        os._exit(73)

def atomic(path,obj):
    real_atomic(path,obj)
    if path==p/'request.json':stop('request-persisted')
    if path==p/'last-request.json':stop('receipt-persisted')

def unlink(path,*args,**kwargs):
    result=real_unlink(path,*args,**kwargs)
    if path==p/'request.json':stop('request-removed')
    return result

def status(eid):
    if outcome=='expired_uncertain':return {'connected':False}
    req=b.read(p/'request.json')
    return {'connected':True,'extension_id':eid,'boot':'b'*32,'ack':req['nonce'],'build':req['build']}

before={'connected':True,'extension_id':eid,'boot':'a'*32,'build':'build-v1'}
with patch.object(b,'enrolled',return_value=p),patch.object(b,'atomic',side_effect=atomic),patch.object(Path,'unlink',unlink),patch.object(b,'wait_for_worker',return_value=before),patch.object(b,'status',side_effect=status):
    if boundary=='request-persisted':b.reload(eid,'build-v2',30)
    else:b.recover(eid)
raise RuntimeError('Requested interruption was never reached')
'''

class ChannelProcessDeathTests(unittest.TestCase):
    setUp=fixture.ChannelTests.setUp
    request=fixture.ChannelTests.request

    def crash(self,boundary,outcome):
        env=dict(os.environ,EXTENSIONOPS_HOME=str(self.root),PYTHONDONTWRITEBYTECODE='1')
        child=subprocess.run([sys.executable,'-B','-c',CHILD,str(fixture.REPO/'src'/'extensionops'),self.eid,boundary,outcome],env=env,capture_output=True,text=True,timeout=20,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(child.returncode,73,(child.stdout,child.stderr))
        self.assertEqual(child.stdout.splitlines(),['DURABLE:'+boundary])
        # Reacquire the actual identity mutex after abrupt child exit.
        with b.channel_lock(self.eid):pass

    def test_interrupted_real_dispatch_retains_exact_request(self):
        self.crash('request-persisted','acknowledged')
        path=self.p/'request.json'
        raw=path.read_bytes();req=b.read(path)
        self.assertTrue(b.valid_request(req))
        self.assertEqual((req['boot'],req['build']),('a'*32,'build-v2'))
        self.assertFalse((self.p/'last-request.json').exists())
        with patch.object(b,'status',return_value={'connected':False}),patch.object(b,'atomic',wraps=b.atomic) as writes:
            # Fixed observation clock derived from the exact persisted request.
            with patch.object(b.time,'time',return_value=req['expires']-1):
                self.assertEqual(b.recover(self.eid)['state'],'pending')
                with self.assertRaisesRegex(RuntimeError,'Unreconciled'):
                    b.reload(self.eid,'build-v2',30)
            writes.assert_not_called()
        self.assertEqual(path.read_bytes(),raw)

    def exercise_receipt(self,boundary,outcome):
        path=self.p/'request.json';receipt=self.p/'last-request.json'
        req=self.request(int(time.time())+60 if outcome=='acknowledged' else int(time.time())-60)
        raw=path.read_bytes()
        self.crash(boundary,outcome)
        self.assertEqual(path.exists(),boundary=='receipt-persisted')
        if path.exists():self.assertEqual(path.read_bytes(),raw)
        saved=receipt.read_bytes();record=b.read(receipt)
        self.assertEqual(record['state'],outcome)
        self.assertEqual(record['request'],req)
        if outcome=='acknowledged':
            self.assertTrue(b.acknowledgement(self.eid,req,record['observed']))
        else:
            self.assertGreater(record['reconciled_at'],req['expires'])
            self.assertFalse(b.acknowledgement(self.eid,req,record['observed']))
        # Historical receipt is authoritative for finishing this unlink, even
        # if the worker has disappeared. No new status read or mailbox write.
        with patch.object(b,'status',side_effect=AssertionError('unexpected fresh observation')) as status,patch.object(b,'atomic',wraps=b.atomic) as writes:
            expected=record if boundary=='receipt-persisted' else {'state':'idle'}
            self.assertEqual(b.recover(self.eid),expected)
            self.assertEqual(b.recover(self.eid),{'state':'idle'})
            status.assert_not_called();writes.assert_not_called()
        self.assertFalse(path.exists())
        self.assertEqual(receipt.read_bytes(),saved)

    def test_acknowledgement_receipt_persisted(self):
        self.exercise_receipt('receipt-persisted','acknowledged')

    def test_acknowledgement_request_removed(self):
        self.exercise_receipt('request-removed','acknowledged')

    def test_uncertain_receipt_persisted(self):
        self.exercise_receipt('receipt-persisted','expired_uncertain')

    def test_uncertain_request_removed(self):
        self.exercise_receipt('request-removed','expired_uncertain')
