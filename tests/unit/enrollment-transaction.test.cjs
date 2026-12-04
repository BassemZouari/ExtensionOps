'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),os=require('node:os');
const {enrollRestartVerified}=require('../../src/browsers/enrollment-transaction.cjs');
const files=require('../../src/browsers/enrollment-files.cjs'),own=require('../../src/browsers/profile-owner.cjs');
const source='C:\\fixture\\extension',digest='a'.repeat(64),tid='b'.repeat(32);
const input={source,expectedDigest:digest,transactionId:tid};
const item={id:'a'.repeat(32),name:'Fixture',version:'1.0.0',path:source,enabled:true};
function fixture(overrides={}){
 let inventory=[],calls=[],events=[],digestCalls=0,inventoryCalls=0;
 const ports={
  digest:async()=>{calls.push('digest');digestCalls++;return digest},
  inventory:async()=>{calls.push('inventory');inventoryCalls++;return inventory},
  manifest:async()=>({version:'1.0.0'}),
  load:async()=>{calls.push('load');inventory=[item];return item},
  reload:async()=>{calls.push('reload');return {...item,reload_observed:true}},
  restart:async()=>{calls.push('restart');return {beforePid:10,afterPid:11,beforeBrowser:'Edg/158',afterBrowser:'Edg/158',shutdownVerified:true}},
  record:async e=>{calls.push(e.phase);events.push(e)}
 };
 Object.assign(ports,overrides);
 return {ports,calls,events,get digestCalls(){return digestCalls},get inventoryCalls(){return inventoryCalls},setInventory:x=>inventory=x};
}
test('exact restart success is historical and intents precede mutations',async()=>{
 const f=fixture(),r=await enrollRestartVerified(input,f.ports);
 assert.equal(r.verifiedGuarantee,'one-tested-restart');assert.equal(r.functionalHealth,'not-verified');assert.equal(r.dataPersistence,'not-verified');
 assert.equal(r.recoveryPerformed,false);assert.equal(f.digestCalls,5);assert.equal(f.inventoryCalls,4);
 for(const p of ['load','reload','restart'])assert(f.calls.indexOf(p+'-intent')<f.calls.indexOf(p)&&f.calls.indexOf(p)<f.calls.indexOf(p+'-observation'));
 assert.equal(f.events.at(-1).phase,'terminal-success');
 assert.deepEqual(f.events.find(e=>e.phase==='after-restart-inventory').items,[{...item,reload_observed:undefined}]);
});
test('nonempty inventory and malformed identity refuse',async()=>{
 const f=fixture();f.setInventory([item]);
 await assert.rejects(enrollRestartVerified(input,f.ports),{code:'INVENTORY_NONEMPTY'});
 assert(!f.calls.includes('load'));assert.equal(f.events.at(-1).outcome,'negative');
 const g=fixture({load:async()=>({...item,id:'not-an-id'})});
 await assert.rejects(enrollRestartVerified(input,g.ports),{code:'DRIFT'});
 assert(!g.calls.includes('reload'));
});
test('source drift at any of five boundaries refuses further progress',async()=>{
 for(let at=1;at<=5;at++){
  let n=0;const f=fixture({digest:async()=>++n===at?'c'.repeat(64):digest});
  await assert.rejects(enrollRestartVerified(input,f.ports),{code:'SOURCE_DRIFT'});
  assert.equal(f.events.at(-1).phase,'terminal-unsuccessful');
  assert.equal(f.events.at(-1).outcome,'negative');
  assert(!f.events.some(e=>e.phase==='terminal-success'));
  if(at===1)assert(!f.calls.includes('load'));
  if(at<=2)assert(!f.calls.includes('reload'));
  if(at<=4)assert(!f.calls.includes('restart'));
 }
});
test('observed missing disabled or wrong version after restart is negative, never repaired',async()=>{
 for(const [inventory,code] of [[[],'MISSING'],[[{...item,enabled:false}],'DISABLED'],[[{...item,version:'9'}],'DRIFT'],[[item,{...item,id:'b'.repeat(32)}],'INVENTORY_EXTRA']]){
  const f=fixture();
  const restart=f.ports.restart;f.ports.restart=async()=>{const r=await restart();f.setInventory(inventory);return r};
  await assert.rejects(enrollRestartVerified(input,f.ports),{code});
  assert.equal(f.events.at(-1).outcome,'negative');assert.equal(f.events.at(-1).mutationAttempted,true);
  assert(f.events.some(e=>e.phase==='after-restart-inventory'));
  assert.equal(f.calls.filter(x=>x==='load').length,1);assert.equal(f.calls.filter(x=>x==='reload').length,1);
 }
});
test('unverified reload and shutdown block certification',async()=>{
 const f=fixture({reload:async()=>item});
 await assert.rejects(enrollRestartVerified(input,f.ports),{code:'RELOAD_UNCONFIRMED'});assert(!f.calls.includes('restart'));
 for(const patch of [{afterPid:10},{shutdownVerified:false},{afterBrowser:'Edg/159'}]){
  const g=fixture();const restart=g.ports.restart;g.ports.restart=async()=>({...await restart(),...patch});
  await assert.rejects(enrollRestartVerified(input,g.ports),{code:'RESTART_UNCONFIRMED'});
  assert.equal(g.events.at(-1).outcome,'uncertain');
 }
});
test('mutation exception is uncertain, no automatic retry',async()=>{
 const f=fixture({reload:async()=>{throw Error('lost receipt')}});
 await assert.rejects(enrollRestartVerified(input,f.ports),/lost receipt/);
 assert.equal(f.events.at(-1).outcome,'uncertain');assert(!f.calls.includes('restart'));
});
test('journal failure before intent prevents mutation; ambiguous terminal is not rewritten',async()=>{
 const f=fixture(),record=f.ports.record;f.ports.record=async e=>{if(e.phase==='reload-intent')throw Error('disk full');await record(e)};
 await assert.rejects(enrollRestartVerified(input,f.ports),{code:'JOURNAL_FAILURE'});assert(!f.calls.includes('reload'));
 const g=fixture(),r=g.ports.record;g.ports.record=async e=>{await r(e);if(e.phase==='terminal-success')throw Error('lost receipt')};
 await assert.rejects(enrollRestartVerified(input,g.ports),{code:'JOURNAL_FAILURE'});
 assert(!g.events.some(e=>e.phase==='terminal-unsuccessful'));
});
test('actual file journal binds profile lease, forbids repeat and conflicting terminal',()=>{
 const root=fs.mkdtempSync(path.join(os.tmpdir(),'eo-journal-test-'));let lease;
 try{
  lease=own.prepare(path.join(root,'profiles'),'fixture');assert(lease.created);assert(own.verify(lease));
  const options={root:path.join(root,'journals'),profile:'fixture',lease,source,expectedDigest:digest,transactionId:tid};
  const j=files.createJournal(options);j.record({transactionId:tid,phase:'load-intent'});
  assert.throws(()=>files.createJournal(options),/already recorded/);
  assert.throws(()=>j.record({transactionId:tid,phase:'load-intent'}),/duplicate/);
  j.record({transactionId:tid,phase:'terminal-unsuccessful'});
  assert.throws(()=>j.record({transactionId:tid,phase:'terminal-success'}),/Terminal/);
  const a=JSON.parse(fs.readFileSync(path.join(j.dir,'001-load-intent.json'),'utf8'));
  assert.equal(a.binding.profileToken,lease.markerToken);
  assert.equal(a.binding.expectedDigest,digest);
  assert.throws(()=>own.prepare(path.join(root,'profiles'),'fixture'),/busy/);
  own.release(lease);lease=null;
 }finally{if(lease)own.release(lease);fs.rmSync(root,{recursive:true,force:true})}
});
