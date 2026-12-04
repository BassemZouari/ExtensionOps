"""Actual process-exit interruption at real ordinary transaction boundaries.

Only the browser-facing reload and status are synthetic. The child uses the
real transaction, filesystem and kernel-lock paths. No browser or registry
registration is performed by these tests.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_transaction as fixture
import bridge as b
import stage as st
import transaction as tx

# Execute the real production operation, then exit immediately after the
# requested durable effect. os._exit deliberately bypasses Python cleanup.
CHILD = r'''
import os, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
import bridge as b
import transaction as tx
root=Path(sys.argv[2]); boundary=sys.argv[3]
dest=root/'deployments'/'fixture'
j=tx.journal(dest); old=j['old']; new=j['new']
real_atomic=b.atomic; real_rename=Path.rename; real_unlink=Path.unlink

def stop(name):
    if name==boundary:
        print('DURABLE:'+name,flush=True)
        os._exit(73)

def atomic(p,obj):
    real_atomic(p,obj)
    if p==dest/'transaction.json':stop('journal-'+obj['phase'])
    elif p==dest/'staged.json':
        stop('live-metadata' if obj['build']==new['build'] and obj['previous_retained'] else
             'committed-metadata' if obj['build']==new['build'] else 'restored-metadata')

def rename(p,target):
    result=real_rename(p,target)
    if p==dest/'extension' and target==dest/'previous':stop('old-to-previous')
    elif p==dest/j['work'] and target==dest/'extension':stop('candidate-to-live')
    elif p==dest/'previous' and target==dest/'extension':stop('previous-to-live')
    elif p==dest/'previous' and target.parent==dest/'history':stop('previous-archived')
    elif p==dest/'extension' and target.parent==dest/'history':stop('candidate-rejected')
    return result

def unlink(p,*args,**kwargs):
    result=real_unlink(p,*args,**kwargs)
    if p==dest/'transaction.json':stop('journal-removed')
    return result

def reload(eid,build,timeout):
    print('SYNTHETIC_RELOAD:'+build,flush=True)
    if boundary in {'journal-rolling_back','candidate-rejected','previous-to-live',
                    'restored-metadata','journal-rollback_pending','journal-rollback_verified'} and build==new['build']:
        raise RuntimeError('Synthetic candidate runtime failure')
    return {'runtime_verified':True,'id':eid,'build':build}

status={'connected':True,'build':old['build'],'boot':'a'*32}
with patch.object(b,'atomic',side_effect=atomic),patch.object(Path,'rename',rename),patch.object(Path,'unlink',unlink),patch.object(tx,'wait_connected',return_value=status),patch.object(b,'status',return_value=status),patch.object(b,'_reload_locked',side_effect=reload):
    tx.execute('activate','fixture',5)
raise RuntimeError('Requested interruption was never reached')
'''

class TransactionProcessDeathTests(unittest.TestCase):
    # Explicit fixture per boundary: no sharing of durable state between cases.
    def exercise(self,boundary,expected,child_reloads):
        with tempfile.TemporaryDirectory(prefix='eo-crash-') as tmp:
            root=Path(tmp); source=root/'source'; source.mkdir()
            (source/'manifest.json').write_text(json.dumps({'manifest_version':3,'name':'Crash fixture','version':'1.0','background':{'service_worker':'worker.js'}}),encoding='utf8')
            (source/'worker.js').write_text('// original',encoding='utf8')
            (root/'channels').mkdir()
            with patch.object(st,'ROOT',root/'deployments'),patch.object(tx,'ROOT',root/'deployments'),patch.object(b,'ROOT',root),patch.object(b,'CHANNELS',root/'channels'):
                old=st.stage('fixture',source)
                (root/'channels'/old['id']).mkdir()
                dest=tx.deployment_path('fixture')
                (source/'worker.js').write_text('// candidate',encoding='utf8')
                st.stage('fixture',source)
                journal=tx.journal(dest); new=journal['new']; tid=journal['id']
                env=dict(os.environ,EXTENSIONOPS_HOME=str(root),PYTHONDONTWRITEBYTECODE='1')
                proc=subprocess.run([sys.executable,'-B','-c',CHILD,str(fixture.REPO/'src'/'extensionops'),str(root),boundary],env=env,capture_output=True,text=True,timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
                self.assertEqual(proc.returncode,73,(proc.stdout,proc.stderr))
                self.assertEqual(proc.stdout.splitlines(),['SYNTHETIC_RELOAD:'+({'old':old,'new':new}[name]['build']) for name in child_reloads]+['DURABLE:'+boundary])
                # Kernel locks must be available to the new process after exit.
                with tx.lock(dest),b.channel_lock(old['id']):pass
                before=tx.journal(dest)
                if expected=='staged':
                    self.assertEqual(before['phase'],'activating')
                elif expected=='committed':
                    self.assertEqual(before['phase'],'committing')
                elif expected=='idle':
                    self.assertIsNone(before)
                else:
                    self.assertIsNotNone(before)
                # No live browser: permit disk-only recovery, never a reload.
                # A durable rollback receipt permits completion without new I/O.
                with patch.object(tx,'wait_connected',side_effect=RuntimeError('Synthetic disconnected worker')),patch.object(b,'status',return_value={}),patch.object(b,'_reload_locked') as reload:
                    result=tx.execute('recover','fixture',5)
                    self.assertEqual(result['state'],expected,result)
                    reload.assert_not_called()
                    if expected=='rollback_pending':
                        self.assertFalse(result['runtime_verified'])
                        self.assertEqual(tx.execute('recover','fixture',5)['state'],'rollback_pending')
                        self.assertIsNotNone(tx.journal(dest))
                    elif expected=='staged':
                        self.assertEqual(tx.execute('recover','fixture',5)['state'],'staged')
                    else:
                        self.assertEqual(tx.execute('recover','fixture',5)['state'],'idle')
                        self.assertIsNone(tx.journal(dest))
                    reload.assert_not_called()
                if expected in ('committed','idle'):
                    tx.verify(dest,dest/'extension',new)
                    tx.verify(dest,dest/'history'/(tid+'-previous'),old)
                elif expected=='staged':
                    tx.verify(dest,dest/'extension',old)
                    tx.verify(dest,dest/journal['work'],new)
                else:
                    tx.verify(dest,dest/'extension',old)
                    tx.verify(dest,dest/'history'/(tid+'-rejected'),new)
                self.assertFalse((dest/'previous').exists())
                self.assertEqual(b.read(dest/'identity.json')['id'],old['id'])
                self.assertEqual(b.read(dest/'staged.json')['build'],new['build'] if expected in ('committed','idle') else old['build'])
                self.assertFalse((root/'channels'/old['id']/'request.json').exists())

    def test_activation_and_commit_process_exit_matrix(self):
        cases=(('journal-activating','staged',()),
               ('old-to-previous','rollback_pending',()),
               ('candidate-to-live','rollback_pending',()),
               ('live-metadata','rollback_pending',()),
               ('journal-committing','committed',('new',)),
               ('previous-archived','committed',('new',)),
               ('committed-metadata','committed',('new',)),
               ('journal-removed','idle',('new',)))
        for boundary,expected,reloads in cases:
            with self.subTest(boundary=boundary):self.exercise(boundary,expected,reloads)

    def test_rollback_process_exit_matrix(self):
        cases=(('journal-rolling_back','rollback_pending',('new',)),
               ('candidate-rejected','rollback_pending',('new',)),
               ('previous-to-live','rollback_pending',('new',)),
               ('restored-metadata','rollback_pending',('new',)),
               ('journal-rollback_pending','rollback_pending',('new',)),
               ('journal-rollback_verified','rolled_back',('new','old')))
        for boundary,expected,reloads in cases:
            with self.subTest(boundary=boundary):self.exercise(boundary,expected,reloads)
