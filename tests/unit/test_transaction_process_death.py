"""Actual process-exit interruption at real ordinary transaction boundaries.

Only the browser-facing reload and status are synthetic. The child uses the
real transaction, filesystem and kernel-lock paths. Each interruption is
after a completed filesystem call, not inside a write or during power loss.
No browser or registry registration is performed by these tests.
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
root=Path(sys.argv[2]); boundary=sys.argv[3]; action=sys.argv[4]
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
    elif p==dest/j['work'] and target.parent==dest/'history':stop('staged-rejected')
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
    if action=='recover':
        with patch.object(tx,'wait_connected',side_effect=RuntimeError('Synthetic disconnected worker')),patch.object(b,'status',return_value={}):
            tx.execute('recover','fixture',5)
    elif action in ('discard','discard-recover'):
        def unexpected(*args,**kwargs):
            print('UNEXPECTED_WORKER_IO',flush=True)
            raise AssertionError('Discard must not interact with the worker')
        with patch.object(tx,'wait_connected',side_effect=unexpected),patch.object(b,'status',side_effect=unexpected),patch.object(b,'_reload_locked',side_effect=unexpected):
            tx.execute('rollback' if action=='discard' else 'recover','fixture',5)
    else:tx.execute('activate','fixture',5)
raise RuntimeError('Requested interruption was never reached')
'''

# phase, live, previous, staged candidate, history archive, metadata
# Artifact names refer to exact preexisting digests, not just folder presence.
LAYOUTS={
    'journal-activating':('activating','old',None,'new',None,'old'),
    'old-to-previous':('activating',None,'old','new',None,'old'),
    'candidate-to-live':('activating','new','old',None,None,'old'),
    'live-metadata':('activating','new','old',None,None,'new-retained'),
    'journal-committing':('committing','new','old',None,None,'new-retained'),
    'previous-archived':('committing','new',None,None,'previous','new-retained'),
    'committed-metadata':('committing','new',None,None,'previous','new'),
    'journal-removed':(None,'new',None,None,'previous','new'),
    'journal-rolling_back':('rolling_back','new','old',None,None,'new-retained'),
    'candidate-rejected':('rolling_back',None,'old',None,'rejected','new-retained'),
    'previous-to-live':('rolling_back','old',None,None,'rejected','new-retained'),
    'restored-metadata':('rolling_back','old',None,None,'rejected','old'),
    'journal-rollback_pending':('rollback_pending','old',None,None,'rejected','old'),
    'journal-rollback_verified':('rollback_verified','old',None,None,'rejected','old'),
    # Interrupted recovery of a swap before the candidate reached live.
    'staged-rejected':('rolling_back',None,'old',None,'rejected','old'),
}

class TransactionProcessDeathTests(unittest.TestCase):
    def assert_layout(self,dest,journal,layout):
        phase,live,previous,work,archive,metadata=layout
        before=tx.journal(dest);old=journal['old'];new=journal['new'];tid=journal['id']
        self.assertEqual(before['phase'] if before is not None else None,phase)
        if before is not None:
            self.assertEqual((before['id'],before['old'],before['new']),(tid,old,new))
            if phase=='committing':
                self.assertEqual(before['activation_receipt'],{'runtime_verified':True,'id':new['id'],'build':new['build']})
            if phase=='rollback_verified':
                self.assertEqual(before['rollback_receipt'],{'runtime_verified':True,'id':old['id'],'build':old['build']})
        for folder,artifact in ((dest/'extension',live),(dest/'previous',previous),(dest/journal['work'],work)):
            self.assertEqual(folder.exists(),artifact is not None,folder.name)
            if artifact is not None:tx.verify(dest,folder,{'old':old,'new':new}[artifact])
        history=dest/'history';expected=[] if archive is None else [tid+'-'+archive]
        self.assertEqual(sorted(p.name for p in history.iterdir()) if history.exists() else [],expected)
        if archive:tx.verify(dest,history/expected[0],old if archive=='previous' else new)
        expected_meta=old if metadata=='old' else dict(new,previous_retained=metadata=='new-retained')
        self.assertEqual(b.read(dest/'staged.json'),expected_meta)
        self.assertEqual(list(dest.glob('*.tmp')),[])
        self.assertEqual(sorted(p.name for p in dest.glob('staging-*')),[journal['work']] if work else [])

    def run_child(self,root,dest,journal,boundary,child_reloads,action):
        # Do not inherit application-specific state/admission overrides.
        env={k:v for k,v in os.environ.items() if not k.upper().startswith('EXTENSIONOPS_')}
        env.update(EXTENSIONOPS_HOME=str(root),PYTHONDONTWRITEBYTECODE='1')
        proc=subprocess.run([sys.executable,'-B','-c',CHILD,str(fixture.REPO/'src'/'extensionops'),str(root),boundary,action],env=env,capture_output=True,text=True,timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(proc.returncode,73,(proc.stdout,proc.stderr))
        self.assertEqual(proc.stdout.splitlines(),['SYNTHETIC_RELOAD:'+journal[name]['build'] for name in child_reloads]+['DURABLE:'+boundary])
        # Actual kernel locks must be available after the child has exited.
        with tx.lock(dest),b.channel_lock(journal['old']['id']):pass

    # Explicit fixture per boundary: no sharing of durable state between cases.
    def exercise(self,boundary,expected,child_reloads,second=None):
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
                self.run_child(root,dest,journal,boundary,child_reloads,'activate')
                self.assert_layout(dest,journal,LAYOUTS[boundary])
                if second is not None:
                    second_boundary,second_layout=second
                    self.run_child(root,dest,journal,second_boundary,(),'recover')
                    self.assert_layout(dest,journal,second_layout)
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
                        self.assertNotIn('prior_boots',tx.journal(dest))
                    else:
                        if expected in ('committed','rolled_back'):self.assertIs(result['runtime_verified'],True)
                        if expected=='rolled_back':self.assertEqual(result['verification'],'nonce_acknowledged_reload')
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
                # Synthetic reloads intentionally do not exercise mailbox I/O.
                final_phase='staged' if expected=='staged' else 'rollback_pending' if expected=='rollback_pending' else None
                is_commit=expected in ('committed','idle')
                self.assert_layout(dest,journal,(final_phase,'new' if is_commit else 'old',None,'new' if expected=='staged' else None,None if expected=='staged' else 'previous' if is_commit else 'rejected','new' if is_commit else 'old'))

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

    def test_interrupted_recovery_process_exit_matrix(self):
        # A second process exits inside real recovery after a prior process
        # already left the activation interrupted. No new synthetic reloads
        # are allowed in either the second child or the final recovery.
        cases=(
            ('old-to-previous',(), 'journal-rolling_back',('rolling_back',None,'old','new',None,'old'),'rollback_pending'),
            ('old-to-previous',(), 'staged-rejected',LAYOUTS['staged-rejected'],'rollback_pending'),
            ('candidate-to-live',(), 'candidate-rejected',('rolling_back',None,'old',None,'rejected','old'),'rollback_pending'),
            ('live-metadata',(), 'previous-to-live',LAYOUTS['previous-to-live'],'rollback_pending'),
            ('journal-committing',('new',), 'previous-archived',LAYOUTS['previous-archived'],'committed'),
            ('previous-archived',('new',), 'committed-metadata',LAYOUTS['committed-metadata'],'committed'),
        )
        for first,reloads,second,layout,expected in cases:
            with self.subTest(first=first,second=second):self.exercise(first,expected,reloads,(second,layout))

    def test_never_activated_discard_process_exit_matrix(self):
        # Exercise the actual rollback command, not a manually assembled
        # post-crash layout. No worker observation or reload is permitted.
        for boundary,interrupt_recovery in (
                ('staged-rejected',False),
                ('journal-removed',False),
                ('staged-rejected',True)):
            with self.subTest(boundary=boundary,interrupt_recovery=interrupt_recovery):
                with tempfile.TemporaryDirectory(prefix='eo-discard-crash-') as tmp:
                    root=Path(tmp); source=root/'source'; source.mkdir()
                    (source/'manifest.json').write_text(json.dumps({'manifest_version':3,'name':'Discard fixture','version':'1.0','background':{'service_worker':'worker.js'}}),encoding='utf8')
                    (source/'worker.js').write_text('// original',encoding='utf8')
                    (root/'channels').mkdir()
                    with patch.object(st,'ROOT',root/'deployments'),patch.object(tx,'ROOT',root/'deployments'),patch.object(b,'ROOT',root),patch.object(b,'CHANNELS',root/'channels'):
                        old=st.stage('fixture',source)
                        channel=root/'channels'/old['id']; channel.mkdir()
                        dest=tx.deployment_path('fixture')
                        identity=(dest/'identity.json').read_bytes()
                        metadata=(dest/'staged.json').read_bytes()
                        (source/'worker.js').write_text('// candidate',encoding='utf8')
                        st.stage('fixture',source)
                        journal=tx.journal(dest); tid=journal['id']
                        self.run_child(root,dest,journal,boundary,(),'discard')
                        phase='staged' if boundary=='staged-rejected' else None
                        self.assert_layout(dest,journal,(phase,'old',None,None,'rejected','old'))
                        with patch.object(tx,'wait_connected',side_effect=AssertionError('unexpected worker wait')) as wait,patch.object(b,'status',side_effect=AssertionError('unexpected worker status')) as status,patch.object(b,'_reload_locked',side_effect=AssertionError('unexpected reload')) as reload:
                            if phase:
                                with self.assertRaisesRegex(RuntimeError,'deploy recover'):
                                    tx.execute('activate','fixture',5)
                                if interrupt_recovery:
                                    self.run_child(root,dest,journal,'journal-removed',(),'discard-recover')
                                    self.assert_layout(dest,journal,(None,'old',None,None,'rejected','old'))
                                else:
                                    result=tx.execute('recover','fixture',5)
                                    self.assertEqual(result['state'],'rolled_back')
                                    self.assertIs(result['runtime_changed'],False)
                                    self.assertIs(result['runtime_verified'],False)
                                    self.assertEqual(result['verification'],'candidate_never_activated')
                            self.assertEqual(tx.execute('recover','fixture',5),{'state':'idle'})
                            wait.assert_not_called(); status.assert_not_called(); reload.assert_not_called()
                        self.assert_layout(dest,journal,(None,'old',None,None,'rejected','old'))
                        self.assertEqual((dest/'identity.json').read_bytes(),identity)
                        self.assertEqual((dest/'staged.json').read_bytes(),metadata)
                        self.assertEqual(list(channel.iterdir()),[])
                        (source/'worker.js').write_text('// next candidate',encoding='utf8')
                        st.stage('fixture',source)
                        next_journal=tx.journal(dest)
                        self.assertEqual(next_journal['phase'],'staged')
                        self.assertNotEqual(next_journal['id'],tid)
                        tx.verify(dest,dest/'extension',old)
                        tx.verify(dest,dest/'history'/(tid+'-rejected'),journal['new'])
