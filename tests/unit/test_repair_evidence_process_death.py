"""Process-exit acceptance for verification-only repair continuation.

The child exits after a completed filesystem call, not during power loss.
All payloads, roots and archives are owned disposable synthetic fixtures.
"""
import os
import subprocess
import sys
import unittest

import test_install_release as fixture
from test_install_release import REPO, ins

VERSION='0.1.0-rc.2'
CHILD=r'''
import importlib.util,os,sys
from pathlib import Path
from unittest.mock import patch
spec=importlib.util.spec_from_file_location('installer',sys.argv[1])
ins=importlib.util.module_from_spec(spec);spec.loader.exec_module(ins)
root=Path(sys.argv[2]);archive=Path(sys.argv[3]);digest=sys.argv[4];boundary=sys.argv[5]
v='0.1.0-rc.2';payload=ins.release_dir(root,v)
real_replace=os.replace;real_atomic=ins.atomic;real_mkdir=ins.wp.mkdir

def stop(name):
    if boundary==name:
        print('RETURNED:'+name,flush=True)
        os._exit(73)

def replace(src,dest):
    result=real_replace(src,dest)
    if Path(dest)==payload/'extensionops.py':stop('restored')
    return result

def atomic(p,obj):
    real_atomic(p,obj)
    if p.name=='repair.json' and obj.get('observed')=='payload_verified_against_receipt':stop('continuation')

def mkdir(p):
    result=real_mkdir(p)
    if p.parent==root/'quarantine' and p.name.startswith(v+'-'):stop('empty-continuation-dir')
    return result

with patch.object(os,'replace',replace),patch.object(ins,'atomic',side_effect=atomic),patch.object(ins.wp,'mkdir',side_effect=mkdir),ins.locked(root):
    ins.repair(root,v,archive,digest)
raise AssertionError('Requested interruption was never reached')
'''

class RepairEvidenceProcessDeathTests(unittest.TestCase):
    setUp=fixture.InstallationTests.setUp

    def crash(self,boundary):
        env={k:v for k,v in os.environ.items() if not k.upper().startswith('EXTENSIONOPS_')}
        env['PYTHONDONTWRITEBYTECODE']='1'
        proc=subprocess.run([sys.executable,'-I','-B','-c',CHILD,str(REPO/'scripts/install-release.py'),str(self.root),str(self.two),self.h2,boundary],env=env,capture_output=True,text=True,timeout=60,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(proc.returncode,73,(proc.stdout,proc.stderr))
        self.assertEqual(proc.stdout.splitlines(),['RETURNED:'+boundary])
        with ins.locked(self.root):pass

    def exercise(self,second):
        with ins.locked(self.root):
            ins.install(self.root,self.one,self.h1)
            ins.select(self.root,'0.1.0-rc.1',0)
            ins.install(self.root,self.two,self.h2)
        before=ins.current(self.root);receipt=ins.verify(self.root,VERSION)
        old=ins.verify(self.root,'0.1.0-rc.1')
        payload=ins.release_dir(self.root,VERSION)
        damaged=b'synthetic damaged payload';(payload/'extensionops.py').write_bytes(damaged)
        self.crash('restored')
        first,=list((self.root/'quarantine').glob('*/repair.json'))
        raw=first.read_bytes()
        self.assertEqual(ins.read(first)['phase'],'repairing')
        self.assertEqual(ins.verify(self.root,VERSION),receipt)
        self.crash(second)
        after=list((self.root/'quarantine').glob('*/repair.json'))
        self.assertEqual(len(after),2 if second=='continuation' else 1)
        with ins.locked(self.root):
            result=ins.repair(self.root,VERSION)
            self.assertEqual((result['state'],result['changed']),('verified',False))
            self.assertEqual(ins.repair(self.root,VERSION),{'state':'verified','version':VERSION,'changed':False})
        records=list((self.root/'quarantine').glob('*/repair.json'))
        self.assertEqual(len(records),2)
        final,=[p for p in records if p!=first];record=ins.read(final)
        self.assertEqual(record['phase'],'verified')
        self.assertEqual(record['continues'],[first.parent.name])
        self.assertEqual(record['continues_sha256'],{first.parent.name:ins.sha(raw)})
        self.assertEqual(record['receipt'],receipt)
        self.assertEqual(record['observed'],'payload_verified_against_receipt')
        for field in ('moved','restored','planned_moves','removed_empty_directories'):self.assertEqual(record[field],[])
        self.assertEqual(first.read_bytes(),raw)
        self.assertEqual((first.parent/'payload/extensionops.py').read_bytes(),damaged)
        self.assertEqual(ins.verify(self.root,VERSION),receipt)
        self.assertEqual(ins.verify(self.root,'0.1.0-rc.1'),old)
        self.assertEqual(ins.current(self.root),before)

    def test_exit_after_continuation_publication(self):self.exercise('continuation')
    def test_exit_before_continuation_publication(self):self.exercise('empty-continuation-dir')
