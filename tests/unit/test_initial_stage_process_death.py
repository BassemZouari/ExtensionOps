"""First-stage interruption after completed filesystem calls, not power loss."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_transaction import REPO, b, st, tx

CHILD=r'''
import os,sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
import bridge as b
import stage as st
root=Path(sys.argv[2]);boundary=sys.argv[3];dest=root/'deployments/fixture'
real_atomic=b.atomic;real_rename=Path.rename;real_unlink=Path.unlink

def stop(name):
    if boundary==name:
        print('RETURNED:'+name,flush=True)
        os._exit(73)

def atomic(p,obj):
    real_atomic(p,obj)
    if p==dest/'identity.json':stop('identity')
    if p.name=='manifest.json' and p.parent.parent==dest:stop('unjournaled-candidate')
    if p==dest/'transaction.json':stop(obj['phase'])
    if p==dest/'staged.json':stop('metadata')

def rename(p,target):
    result=real_rename(p,target)
    if p.parent==dest and p.name.startswith('staging-') and target==dest/'extension':stop('live')
    return result

def unlink(p,*args,**kwargs):
    result=real_unlink(p,*args,**kwargs)
    if p==dest/'transaction.json':stop('journal-removed')
    return result

with patch.object(b,'atomic',side_effect=atomic),patch.object(Path,'rename',rename),patch.object(Path,'unlink',unlink),patch.object(b,'_reload_locked',side_effect=AssertionError('unexpected reload')),patch.object(b,'status',side_effect=AssertionError('unexpected worker observation')):
    st.stage('fixture',root/'source')
raise AssertionError('Requested interruption was never reached')
'''

class InitialStageProcessDeathTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);self.source=self.root/'source';self.source.mkdir()
        (self.source/'manifest.json').write_text(json.dumps({'manifest_version':3,'name':'Initial fixture','version':'1.0','background':{'service_worker':'worker.js'}}),encoding='utf8')
        (self.source/'worker.js').write_bytes(b'// reviewed fixture\n')
        self.original={p.name:p.read_bytes() for p in self.source.iterdir()}
        self.dest=self.root/'deployments/fixture'
        for module,name,value in ((b,'ROOT',self.root),(b,'CHANNELS',self.root/'channels'),(st,'ROOT',self.dest.parent),(tx,'ROOT',self.dest.parent)):
            p=patch.object(module,name,value);p.start();self.addCleanup(p.stop)

    def crash(self,boundary):
        env={k:v for k,v in os.environ.items() if not k.upper().startswith('EXTENSIONOPS_')}
        env.update(EXTENSIONOPS_HOME=str(self.root),PYTHONDONTWRITEBYTECODE='1')
        child=subprocess.run([sys.executable,'-I','-B','-c',CHILD,str(REPO/'src/extensionops'),str(self.root),boundary],env=env,capture_output=True,text=True,timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(child.returncode,73,(child.stdout,child.stderr))
        self.assertEqual(child.stdout.splitlines(),['RETURNED:'+boundary])
        ident=b.read(self.dest/'identity.json')
        self.assertEqual(ident['id'],st.identity(ident['key']))
        self.assertEqual(ident['source'],str(self.source))
        with tx.lock(self.dest),b.channel_lock(ident['id']):pass
        return ident

    def verify_final(self,ident,raw,meta,orphans=()):
        self.assertIsNone(tx.journal(self.dest));self.assertEqual((self.dest/'identity.json').read_bytes(),raw)
        self.assertEqual(meta['id'],ident['id']);self.assertFalse(meta['previous_retained'])
        expected=hashlib.sha256()
        for name,data in sorted(self.original.items()):expected.update(name.encode()+b'\0'+hashlib.sha256(data).digest())
        self.assertEqual(meta['build'],expected.hexdigest())
        tx.verify(self.dest,self.dest/'extension',meta)
        self.assertEqual(b.read(self.dest/'staged.json'),meta)
        self.assertEqual((self.dest/'extension/worker.js').read_bytes(),self.original['worker.js'])
        self.assertEqual(b.read(self.dest/'extension/manifest.json')['key'],ident['key'])
        self.assertEqual(sorted(p.name for p in self.dest.glob('staging-*')),sorted(orphans))
        self.assertFalse((self.dest/'previous').exists());self.assertFalse((self.dest/'history').exists())
        self.assertFalse((self.root/'channels').exists())
        self.assertEqual({p.name:p.read_bytes() for p in self.source.iterdir()},self.original)
        self.assertEqual(tx.execute('recover','fixture',5),{'state':'idle'})

    def exercise_journaled(self,boundary,phase,live,metadata):
        ident=self.crash(boundary);raw=(self.dest/'identity.json').read_bytes();j=tx.journal(self.dest)
        self.assertEqual(j['phase'] if j else None,phase)
        self.assertEqual((self.dest/'extension').exists(),live)
        self.assertEqual((self.dest/'staged.json').exists(),metadata)
        work=list(self.dest.glob('staging-*'));self.assertEqual(len(work),0 if live else 1)
        if j:
            self.assertIsNone(j['old']);self.assertNotIn('activation_receipt',j)
            self.assertEqual(j['new']['id'],ident['id'])
            tx.verify(self.dest,self.dest/'extension' if live else work[0],j['new'])
            expected=dict(j['new'],previous_retained=False)
        else:expected=b.read(self.dest/'staged.json')
        with patch.object(b,'_reload_locked',side_effect=AssertionError('unexpected reload')) as reload,patch.object(b,'status',side_effect=AssertionError('unexpected worker observation')) as status:
            result=tx.execute('recover','fixture',5)
            self.assertEqual(result['state'],'committed' if j else 'idle')
            if j:self.assertEqual(result['artifact'],expected)
            self.verify_final(ident,raw,expected)
            reload.assert_not_called();status.assert_not_called()

    def test_exit_after_identity(self):
        ident=self.crash('identity');raw=(self.dest/'identity.json').read_bytes()
        self.assertFalse((self.dest/'extension').exists());self.assertFalse(list(self.dest.glob('staging-*')))
        self.assertEqual(tx.execute('recover','fixture',5),{'state':'idle'})
        self.verify_final(ident,raw,st.stage('fixture',self.source))

    def test_exit_before_intent_preserves_inert_candidate(self):
        ident=self.crash('unjournaled-candidate');raw=(self.dest/'identity.json').read_bytes()
        orphan,=list(self.dest.glob('staging-*'));files={p.relative_to(orphan).as_posix():p.read_bytes() for p in orphan.rglob('*') if p.is_file()}
        self.assertFalse((self.dest/'extension').exists());self.assertFalse((self.dest/'staged.json').exists())
        self.assertEqual(tx.execute('recover','fixture',5),{'state':'idle'})
        meta=st.stage('fixture',self.source);self.verify_final(ident,raw,meta,(orphan.name,))
        self.assertEqual({p.relative_to(orphan).as_posix():p.read_bytes() for p in orphan.rglob('*') if p.is_file()},files)
        with patch.object(b,'_reload_locked') as reload,self.assertRaisesRegex(RuntimeError,'Unreconciled staging directory'):
            tx.execute('reload','fixture',5,expected_build=meta['build'])
        reload.assert_not_called()

    def test_exit_after_prepared_intent(self):self.exercise_journaled('prepared','prepared',False,False)
    def test_exit_after_initial_rename(self):self.exercise_journaled('live','prepared',True,False)
    def test_exit_after_committing_intent(self):self.exercise_journaled('committing','committing',True,False)
    def test_exit_after_metadata_publication(self):self.exercise_journaled('metadata','committing',True,True)
    def test_exit_after_journal_removal(self):self.exercise_journaled('journal-removed',None,True,True)
