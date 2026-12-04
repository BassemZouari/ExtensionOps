"""Installer interruption after completed filesystem calls (not power loss).

Every child owns a synthetic installation and exits without Python cleanup.
No browser, personal runtime or registry operation is performed.
"""
import os
import subprocess
import sys
import unittest

import test_install_release as fixture
from test_install_release import REPO, ins

ONE='0.1.0-rc.1'
TWO='0.1.0-rc.2'
CHILD=r'''
import importlib.util,os,sys
from pathlib import Path
from unittest.mock import patch
spec=importlib.util.spec_from_file_location('installer',sys.argv[1])
ins=importlib.util.module_from_spec(spec);spec.loader.exec_module(ins)
root=Path(sys.argv[2]);archive=Path(sys.argv[3]);digest=sys.argv[4]
operation,boundary=sys.argv[5:7]
version='0.1.0-rc.2';payload=ins.release_dir(root,version)
real_atomic=ins.atomic;real_rename=Path.rename;real_replace=os.replace

def stop(name):
    if name==boundary:
        print('RETURNED:'+name,flush=True)
        os._exit(73)

def atomic(p,obj):
    real_atomic(p,obj)
    if p.name=='installed.json':stop('receipt-written')
    if p==root/'active.json':stop('active-written')
    if p.name=='repair.json':stop('repair-'+obj['phase'])

def rename(p,target):
    result=real_rename(p,target)
    if target==payload:stop('release-published')
    if p==payload and target.parent==root/'retired':stop('release-retired')
    if p==payload/'extensionops.py' and 'quarantine' in target.parts:stop('damaged-quarantined')
    return result

def replace(src,dest):
    result=real_replace(src,dest)
    if Path(dest)==payload/'extensionops.py':stop('damaged-restored')
    return result

with patch.object(ins,'atomic',side_effect=atomic),patch.object(Path,'rename',rename),patch.object(os,'replace',replace),ins.locked(root):
    if operation=='install':ins.install(root,archive,digest)
    elif operation=='select':ins.select(root,version,1)
    elif operation=='repair':ins.repair(root,version,archive,digest)
    elif operation=='uninstall':ins.uninstall(root,version)
    else:raise AssertionError(operation)
raise AssertionError('Requested interruption was never reached')
'''

class InstallerProcessDeathTests(unittest.TestCase):
    setUp=fixture.InstallationTests.setUp

    def prepare(self,second=False):
        with ins.locked(self.root):
            ins.install(self.root,self.one,self.h1)
            ins.select(self.root,ONE,0)
            if second:ins.install(self.root,self.two,self.h2)
        state=ins.runtime_state(self.root,ONE)
        state.mkdir(parents=True,exist_ok=True)
        (state/'sentinel').write_bytes(b'preserve runtime')
        self.old_receipt=ins.verify(self.root,ONE)
        self.pointer=(self.root/'active.json').read_bytes()
        self.launcher=(self.root/'extensionops.py').read_bytes()

    def crash(self,operation,boundary):
        env={k:v for k,v in os.environ.items() if not k.upper().startswith('EXTENSIONOPS_')}
        env['PYTHONDONTWRITEBYTECODE']='1'
        child=subprocess.run([sys.executable,'-B','-c',CHILD,str(REPO/'scripts/install-release.py'),str(self.root),str(self.two),self.h2,operation,boundary],env=env,capture_output=True,text=True,timeout=80,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(child.returncode,73,(child.stdout,child.stderr))
        self.assertEqual(child.stdout.splitlines(),['RETURNED:'+boundary])
        with ins.locked(self.root):pass
        self.assertEqual(ins.verify(self.root,ONE),self.old_receipt)
        self.assertEqual((ins.runtime_state(self.root,ONE)/'sentinel').read_bytes(),b'preserve runtime')
        self.assertEqual((self.root/'extensionops.py').read_bytes(),self.launcher)
        if operation!='select':self.assertEqual((self.root/'active.json').read_bytes(),self.pointer)
        self.assertFalse((self.root/'running.json').exists())

    def test_receipt_before_publication_remains_inert(self):
        self.prepare();self.crash('install','receipt-written')
        self.assertFalse(ins.release_dir(self.root,TWO).exists())
        staged=list((self.root/'releases').glob('.staging-*'))
        self.assertEqual(len(staged),1)
        receipt=ins.verify_payload(staged[0],TWO)
        self.assertEqual(receipt['archive_sha256'],self.h2)
        with ins.locked(self.root):ins.install(self.root,self.two,self.h2)
        self.assertEqual(ins.verify(self.root,TWO)['archive_sha256'],self.h2)
        # Abandoned staging remains inert; don't destroy retained evidence.
        self.assertEqual(ins.verify_payload(staged[0],TWO),receipt)

    def test_published_release_never_overwritten(self):
        self.prepare();self.crash('install','release-published')
        receipt=ins.verify(self.root,TWO)
        self.assertEqual(receipt['archive_sha256'],self.h2)
        self.assertEqual(list((self.root/'releases').glob('.staging-*')),[])
        with ins.locked(self.root):
            with self.assertRaisesRegex(RuntimeError,'already installed'):ins.install(self.root,self.two,self.h2)
        self.assertEqual(ins.verify(self.root,TWO),receipt)

    def test_active_generation_readback_after_crash(self):
        self.prepare(second=True);receipt=ins.verify(self.root,TWO)
        self.crash('select','active-written')
        self.assertEqual(ins.current(self.root),{'version':TWO,'generation':2})
        with ins.locked(self.root):
            with self.assertRaisesRegex(RuntimeError,'generation'):ins.select(self.root,TWO,1)
            self.assertEqual(ins.select(self.root,ONE,2)['generation'],3)
        self.assertEqual(ins.verify(self.root,TWO),receipt)

    def test_retired_release_retained_after_crash(self):
        self.prepare(second=True);receipt=ins.verify(self.root,TWO)
        self.crash('uninstall','release-retired')
        self.assertFalse(ins.release_dir(self.root,TWO).exists())
        retired=list((self.root/'retired').glob(TWO+'-*'))
        self.assertEqual(len(retired),1)
        self.assertEqual(ins.verify_payload(retired[0],TWO),receipt)

    def exercise_repair(self,boundary):
        self.prepare(second=True);payload=ins.release_dir(self.root,TWO)
        original=ins.verify(self.root,TWO);target=payload/'extensionops.py'
        damaged=b'test-only modified payload';target.write_bytes(damaged)
        self.crash('repair',boundary)
        records=list((self.root/'quarantine').glob(TWO+'-*/repair.json'))
        self.assertEqual(len(records),1)
        record=ins.read(records[0]);quarantine=records[0].parent/'payload'/'extensionops.py'
        first=records[0];first_bytes=first.read_bytes()
        self.assertEqual(record['phase'],'verified' if boundary=='repair-verified' else 'repairing')
        self.assertEqual(record['planned_moves'],[{'path':'extensionops.py','sha256':ins.sha(damaged)}])
        if boundary=='repair-repairing':self.assertEqual(target.read_bytes(),damaged);self.assertFalse(quarantine.exists())
        else:
            self.assertEqual(quarantine.read_bytes(),damaged)
            if boundary=='damaged-quarantined':self.assertFalse(target.exists())
            else:self.assertEqual(ins.sha(target.read_bytes()),original['files']['extensionops.py'])
        with ins.locked(self.root):result=ins.repair(self.root,TWO,self.two,self.h2)
        needs_repair=boundary in ('repair-repairing','damaged-quarantined')
        self.assertEqual(result['state'],'repaired' if needs_repair else 'verified')
        self.assertEqual(first.read_bytes(),first_bytes)
        records_after=list((self.root/'quarantine').glob(TWO+'-*/repair.json'))
        # A verification-only continuation is optional for the older preview
        # runtime and required by the separate repair evidence change.
        if needs_repair:
            self.assertEqual(result['continues'],[first.parent.name])
            self.assertEqual(len(records_after),2)
        elif boundary=='repair-verified':self.assertEqual(len(records_after),1)
        else:
            self.assertIn(len(records_after),(1,2))
            if len(records_after)==2:self.assertEqual(result['continues'],[first.parent.name])
        self.assertEqual(ins.verify(self.root,TWO),original)
        retained=list((self.root/'quarantine').glob(TWO+'-*/payload/extensionops.py'))
        self.assertEqual(len(retained),1)
        self.assertEqual(retained[0].read_bytes(),damaged)
        self.assertEqual(ins.current(self.root),{'version':ONE,'generation':1})
        with ins.locked(self.root):self.assertEqual(ins.repair(self.root,TWO)['state'],'verified')
        # Payload convergence is distinct from completing a historical repair
        # record; the latter needs a separate evidence/diagnostic decision.

    def test_repair_intent(self):self.exercise_repair('repair-repairing')
    def test_repair_quarantine_move(self):self.exercise_repair('damaged-quarantined')
    def test_repair_restored_file(self):self.exercise_repair('damaged-restored')
    def test_repair_verified_record(self):self.exercise_repair('repair-verified')
