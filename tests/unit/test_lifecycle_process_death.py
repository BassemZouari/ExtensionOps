"""Abrupt process exit after completed native registry/filesystem calls.

Uses a fresh exact fixture identity and disposable channel, never a browser
or production host. No claim about power loss or a connected native worker.
"""
import os
import subprocess
import sys
import unittest

import test_lifecycle as fixture
from test_lifecycle import REPO, b, lc

CHILD = r'''
import os,sys,winreg
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
import bridge as b
import lifecycle as lc
eid,boundary=sys.argv[2:4]
channel=b.directory(eid);key=b.REG+b.name(eid)
real_create=winreg.CreateKeyEx;real_set=winreg.SetValueEx;real_delete=winreg.DeleteKey
real_unlink=Path.unlink;real_rmdir=Path.rmdir

def stop(name):
    if boundary==name:
        print('RETURNED:'+name,flush=True)
        os._exit(73)

def create(root,subkey,*args,**kwargs):
    assert root==winreg.HKEY_CURRENT_USER and subkey==key
    handle=real_create(root,subkey,*args,**kwargs)
    stop('key-created')
    return handle

def set_value(handle,name,reserved,kind,value):
    assert name is None and kind==winreg.REG_SZ and value==str(channel/'native-host.json')
    real_set(handle,name,reserved,kind,value)
    stop('value-written')

def delete(root,subkey,*args,**kwargs):
    assert root==winreg.HKEY_CURRENT_USER and subkey==key
    real_delete(root,subkey,*args,**kwargs)
    stop('key-deleted')

def unlink(path,*args,**kwargs):
    result=real_unlink(path,*args,**kwargs)
    if path==channel/'config.json':stop('config-removed')
    return result

def rmdir(path):
    result=real_rmdir(path)
    if path==channel:stop('channel-removed')
    return result

with patch.object(winreg,'CreateKeyEx',create),patch.object(winreg,'SetValueEx',set_value),patch.object(winreg,'DeleteKey',delete),patch.object(Path,'unlink',unlink),patch.object(Path,'rmdir',rmdir):
    if boundary in ('key-created','value-written'):b.provision(eid)
    else:b.retire(eid)
raise AssertionError('Requested interruption was never reached')
'''

class LifecycleProcessDeathTests(unittest.TestCase):
    setUp=fixture.LifecycleTests.setUp
    cleanup=fixture.LifecycleTests.cleanup

    def crash(self,boundary):
        env={k:v for k,v in os.environ.items() if not k.upper().startswith('EXTENSIONOPS_')}
        env.update(EXTENSIONOPS_HOME=str(self.root),EXTENSIONOPS_HOST_BINARY=str(self.host),PYTHONDONTWRITEBYTECODE='1')
        child=subprocess.run([sys.executable,'-I','-B','-c',CHILD,str(REPO/'src/extensionops'),self.eid,boundary],env=env,capture_output=True,text=True,timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(child.returncode,73,(child.stdout,child.stderr))
        self.assertEqual(child.stdout.splitlines(),['RETURNED:'+boundary])
        with b.channel_lock(self.eid):pass

    def verify_provision(self,boundary,state):
        self.crash(boundary)
        journal=lc.load(self.eid)
        self.assertEqual((journal['operation'],journal['phase']),('provision','registering'))
        self.assertEqual(lc.registry_state(self.eid,self.channel),state)
        self.assertEqual(journal['host_sha256'],lc.digest(self.host))
        lc.verify_files(self.eid,self.channel,journal)
        files={p.name:p.read_bytes() for p in self.channel.iterdir()}
        self.assertEqual(set(files),{'config.json','native-host.json','Host.exe'})
        with self.assertRaisesRegex(RuntimeError,'Lifecycle recovery'):
            b.no_unreconciled_request(self.eid)
        self.assertEqual(b.recover_lifecycle(self.eid)['state'],'provisioned')
        self.assertEqual(lc.registry_state(self.eid,self.channel),'exact')
        self.assertEqual(b.enrolled(self.eid),self.channel)
        self.assertEqual({p.name:p.read_bytes() for p in self.channel.iterdir()},files)
        self.assertEqual(b.recover_lifecycle(self.eid),{'state':'idle'})
        self.assertTrue(b.retire(self.eid)['retired'])
        self.assertEqual(lc.registry_state(self.eid,self.channel),'absent')
        self.assertFalse(self.channel.exists())

    def verify_retire(self,boundary,phase):
        self.assertEqual(b.provision(self.eid)['state'],'provisioned')
        original={p.name:p.read_bytes() for p in self.channel.iterdir()}
        self.crash(boundary)
        journal=lc.load(self.eid)
        self.assertEqual((journal['operation'],journal['phase']),('retire',phase))
        self.assertEqual(journal['host_sha256'],lc.digest(self.host))
        self.assertEqual(lc.registry_state(self.eid,self.channel),'absent')
        if boundary=='channel-removed':self.assertFalse(self.channel.exists())
        else:
            self.assertEqual(b.read(self.channel/'retiring.json'),{'extension_id':self.eid,'token':journal['token']})
            if boundary=='key-deleted':self.assertEqual({p.name:p.read_bytes() for p in self.channel.iterdir() if p.name!='retiring.json'},original)
            else:
                self.assertFalse((self.channel/'config.json').exists())
                for p in self.channel.iterdir():
                    if p.name!='retiring.json':self.assertEqual(p.read_bytes(),original[p.name])
        self.assertTrue(b.recover_lifecycle(self.eid)['retired'])
        self.assertEqual(lc.registry_state(self.eid,self.channel),'absent')
        self.assertFalse(self.channel.exists())
        self.assertEqual(b.recover_lifecycle(self.eid),{'state':'idle'})

    def test_exit_after_key_creation(self):self.verify_provision('key-created','empty')
    def test_exit_after_value_write(self):self.verify_provision('value-written','exact')
    def test_exit_after_key_deletion(self):self.verify_retire('key-deleted','unregistering')
    def test_exit_during_channel_removal(self):self.verify_retire('config-removed','removing')
    def test_exit_after_channel_removal(self):self.verify_retire('channel-removed','removing')
