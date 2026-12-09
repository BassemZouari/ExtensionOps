'use strict';
// Dedicated development profiles only; no personal browser data or TCP debugging.
const fs=require('node:fs'),path=require('node:path'),{spawn}=require('node:child_process');
{
 // Installed payloads run only through their installer (see release_route.py).
 const payload=path.resolve(__dirname,'..','..'),admitted=process.env.EXTENSIONOPS_ADMITTED_RELEASE;
 const same=(a,b)=>{try{return fs.realpathSync.native(a).toLowerCase()===fs.realpathSync.native(b).toLowerCase()}catch{return false}};
 if(fs.existsSync(path.join(payload,'installed.json'))&&path.basename(path.dirname(payload)).toLowerCase()==='releases'&&!(admitted&&same(admitted,payload))){
  console.log(JSON.stringify({ok:false,error:'Installed release files run only through the installer: python -B '+path.join(payload,'..','..','extensionops.py')+' isolated ...'}));
  process.exit(2);
 }
}
const [mode,profile,...extra]=process.argv.slice(2);
const readline=require('node:readline');
const wp=require('./windows-paths.cjs'), ownership=require('./profile-owner.cjs');
const post=require('./browser-postconditions.cjs');
const enrollmentFiles=require('./enrollment-files.cjs');
const {enrollRestartVerified}=require('./enrollment-transaction.cjs');
const actions=new Set(['list','load','inspect','reload','enable','disable','remove','diagnose','development-mode','prepare-development','capabilities','enrollment-status','enroll-restart-verified']);
const state=wp.lexical(process.env.EXTENSIONOPS_HOME || path.join(process.env.LOCALAPPDATA,'ExtensionOps'));
const root=path.join(state,'edge-extension-profiles');
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
function fail(m){throw Error(m)}
function requireId(s){if(!/^[a-p]{32}$/.test(s||''))fail('Exact extension ID required');}
function reviewedSource(arg){
 const source=wp.lexical(arg);
 if(!wp.existing(source)||!fs.statSync(source).isDirectory())fail('Reviewed source directory required');
 const todo=[source];let count=0,bytes=0,dirs=1;
 while(todo.length){
 const parent=todo.pop();
 for(const name of fs.readdirSync(parent)){
 const p=path.join(parent,name);
 if(!wp.existing(p))fail('Source changed during inspection');
 const st=fs.statSync(p);
 if(st.isDirectory()){if(++dirs>10000)fail("Artifact exceeds directory inspection limit");todo.push(p)}else{count++;bytes+=st.size;}
 if(count>10000||bytes>260*1024*1024)fail('Artifact exceeds inspection limit');
 }
 }
 return source;
}
// Each pipe and exit listener is bound to exactly one owned Edge process.
// A restart replaces this object only after verified complete shutdown.
function openBrowser(dir){
 const exe=path.join(process.env['ProgramFiles(x86)'],'Microsoft','Edge','Application','msedge.exe');
 const p=spawn(exe,['--headless=new','--remote-debugging-pipe','--enable-unsafe-extension-debugging','--no-first-run','--no-default-browser-check','--user-data-dir='+dir,'about:blank'],{stdio:['ignore','ignore','ignore','pipe','pipe'],windowsHide:true,env:post.browserEnvironment()});
 let buffer=Buffer.alloc(0),id=0,closed=false,processExited=false,exitCode=null,closeAttempted=false,verified=false,spawned=false,noChild=false,spawnError;
 let exitSignal=null;
 const pending=new Map();
 const abort=e=>{closed=true;for(const q of pending.values()){clearTimeout(q.timer);q.reject(e)}pending.clear()};
 // A launch error before a spawn event with no PID proves only that
 // this child did not start. Still inspect the profile before release.
 let settleReady;
 const ready=new Promise(resolve=>{settleReady=resolve});
 p.once('spawn',()=>{spawned=true;settleReady(true)});
 const exited=new Promise(resolve=>{
  p.once('exit',(code,signal)=>{exitCode=code;exitSignal=signal;processExited=true;abort(Error('Edge exited'));settleReady(false);resolve()});
  p.on('error',e=>{
   spawnError=e;
   if(!spawned){
    settleReady(false);
    if(p.pid===undefined){noChild=true;processExited=true;resolve()}
   }
   abort(e);
  });
 });
 p.stdio[3]?.on('error',abort);p.stdio[4]?.on('error',abort);
 p.stdio[4]?.on('data',chunk=>{
  buffer=Buffer.concat([buffer,chunk]);let n;
  while((n=buffer.indexOf(0))>=0){
   let m;try{m=JSON.parse(buffer.subarray(0,n).toString('utf8'))}catch(e){abort(e);return}
   buffer=buffer.subarray(n+1);const q=pending.get(m.id);
   if(q){pending.delete(m.id);clearTimeout(q.timer);m.error?q.reject(Error(m.error.message)):q.resolve(m.result)}
  }
 });
 async function send(method,params={},sessionId){
  if(!(await ready))throw spawnError||Error('Edge did not start');
  if(closed||verified||processExited||!p.stdio[3]||p.stdio[3].destroyed)fail('Edge closed or unavailable');
  return new Promise((resolve,reject)=>{
   const n=++id,timer=setTimeout(()=>{pending.delete(n);reject(Error('Timeout: '+method))},12000);
   pending.set(n,{resolve,reject,timer});p.stdio[3].write(JSON.stringify({id:n,method,params,sessionId})+'\0');
  });
 }
 async function close(){
  if(verified)return;
  if(closeAttempted||closed)fail('Browser connection lost or close outcome uncertain');
  closeAttempted=true;
  let closeOutcome='acknowledged';
  try{await send('Browser.close')}catch(e){if(!closed)throw e;closeOutcome='rejected_after_abort'}
  await Promise.race([exited,sleep(8000)]);
  if(!processExited||exitCode!==0){
   console.error(JSON.stringify({event:'shutdown_root_unconfirmed',
    reason:!processExited?'exit_deadline':exitCode===null?'exit_without_code':'nonzero_exit',
    closeOutcome,exitObserved:processExited,exitCode:Number.isSafeInteger(exitCode)?exitCode:null,
    signal:typeof exitSignal==='string'&&/^SIG[A-Z0-9]{1,16}$/.test(exitSignal)?exitSignal:null}));
   fail('Graceful Edge exit unconfirmed');
  }
  verified=await post.shutdownVerified({graceful:true,exited:processExited,dir,pid:p.pid,
    onObservation:diagnostic=>{
     if(!diagnostic.verified||diagnostic.observations.some(x=>x.unknown>0))console.error(JSON.stringify({event:'shutdown_inventory',...diagnostic}));
    }});
  if(!verified)fail('Complete Edge shutdown unconfirmed');
 }
 async function cleanup(){
  if(verified)return true;
  if(noChild)return post.profileAbsent({dir});
  if(!closeAttempted&&!closed){try{await close()}catch{}}
  if(!verified&&!processExited){
   // Terminate only this exact owned child, never arbitrary browser processes.
   try{p.kill()}catch{}
   await Promise.race([exited,sleep(3000)]);
  }
  return verified;
 }
 return {pid:p.pid,send,close,cleanup,get verified(){return verified}};
}
async function main(){
 if(mode!=='session'||!/^[a-z0-9][a-z0-9-]{0,39}$/.test(profile||'')||extra.length)fail('Usage: extensionops.py isolated session PROFILE');
 const lease=ownership.prepare(root,profile),dir=lease.dir;
 let browser,version,closeCommand=false,sessionBroken=false,enrollmentAvailable=lease.created;
 const send=(...args)=>browser.send(...args);
 const list=async()=>(await send('Extensions.getExtensions')).extensions;
 const find=async extId=>(await list()).find(x=>x.id===extId);
 const poll=async(fn,description)=>{for(let i=0;i<30;i++){const v=await fn();if(v)return v;await sleep(200)}fail('Postcondition failed: '+description)};
 async function launch(){
  ownership.verify(lease);
  browser=openBrowser(dir);
  version=(await send('Browser.getVersion')).product;
  if(typeof version!=='string'||!version)fail('Browser version unavailable');
 }
 async function restart(){
  try{
   ownership.verify(lease);
   const beforePid=browser.pid,beforeBrowser=version;
   await browser.close();
   if(!browser.verified)fail('Restart requires complete verified shutdown');
   ownership.verify(lease);
   await launch();
   ownership.verify(lease);
   return {beforePid,afterPid:browser.pid,beforeBrowser,afterBrowser:version,shutdownVerified:true};
  }catch(e){
   // No further commands against an old or partially launched process.
   sessionBroken=true;process.exitCode=1;
   throw e;
  }
 }
 try{
 await launch();
 async function execute(command){
 const {action,arg,confirmation,guarantee}=command;
 if(!actions.has(action))fail('Unsupported action');
 if(action==='enroll-restart-verified'){
  const {expectedDigest,transactionId}=command;
  if(Object.keys(command).sort().join(',')!=='action,arg,expectedDigest,transactionId'||
     !/^[a-f0-9]{64}$/.test(expectedDigest||'')||!/^[a-f0-9]{32}$/.test(transactionId||''))
   fail('Exact source, lowercase digest and transaction ID required');
  if(!enrollmentAvailable)fail('Restart verification requires a fresh owned profile with no earlier enrollment mutation');
  const source=reviewedSource(arg);
  const journalRoot=path.join(state,'edge-enrollment-journals');
  if(!enrollmentFiles.disjoint(source,root)||!enrollmentFiles.disjoint(source,journalRoot))fail('Artifact and browser/journal roots must be disjoint');
  const development=await execute({action:'development-mode'});
  if(!development.result.enabled)fail('Developer mode is off; explicitly run prepare-development first');
  enrollmentAvailable=false;
  const journal=enrollmentFiles.createJournal({root:journalRoot,profile,lease,source,expectedDigest,transactionId});
  try{
   const result=await enrollRestartVerified({source,expectedDigest,transactionId},{
    digest:async s=>enrollmentFiles.digestTree(s),
    inventory:list,
    manifest:async s=>JSON.parse(fs.readFileSync(path.join(s,'manifest.json'),'utf8')),
    load:async s=>(await execute({action:'load',arg:s,guarantee:'current-session'})).result,
    reload:async eid=>{
     await poll(async()=>post.workerTargets((await send('Target.getTargets')).targetInfos,eid).size>0,'observable worker before management reload');
     return (await execute({action:'reload',arg:eid})).result;
    },
    restart,record:journal.record
   });
   return {ok:true,browser:version,profile,action,result:{...result,journal:journal.dir}};
  }catch(e){
   return {ok:false,action,error:e.message,code:e.code||'ENROLLMENT_FAILED',transactionId,journal:journal.dir,
    enrollment:{verifiedGuarantee:null,durability:'not-verified',functionalHealth:'not-verified',dataPersistence:'not-verified',recoveryPerformed:false}};
  }
 }
 if(action==='load'){
  if(guarantee!==undefined&&guarantee!=='current-session'){
   if(guarantee==='durable-enrollment')fail('Unsupported guarantee: CDP load cannot certify durable enrollment; use the explicit restart-verified enrollment workflow for bounded evidence');
   fail('Unknown deployment guarantee');
  }
 }else if(guarantee!==undefined)fail('Guarantee is only accepted for load');
 if((action==='list'||action==='capabilities')&&(arg||confirmation))fail('Unexpected arguments');
 if(action==='remove'&&confirmation!=='--confirm-remove')fail('Removal requires --confirm-remove');
 if(action!=='remove'&&confirmation)fail('Unexpected argument');
 if(action==='development-mode'||action==='prepare-development'){if(arg||confirmation)fail('Unexpected arguments');}
 else if(!['list','load','capabilities'].includes(action))requireId(arg);
 let source,manifest;
 if(action==='load'){if(!arg||!path.isAbsolute(arg))fail('Absolute reviewed source directory required');source=reviewedSource(arg);manifest=JSON.parse(fs.readFileSync(path.join(source,'manifest.json'),'utf8'));if(!manifest.name||!manifest.version||!manifest.manifest_version)fail('Invalid manifest');}
 let result;
 if(action==='development-mode'||action==='prepare-development'){
 await post.withManagementTarget(send,async sessionId=>{

 await send('Emulation.setDeviceMetricsOverride',{width:1280,height:900,deviceScaleFactor:1,mobile:false},sessionId);
 const expression=(operation)=>'('+function(op){
 const all=root=>Array.from(root.querySelectorAll('*')).flatMap(e=>[e,...(e.shadowRoot?all(e.shadowRoot):[])]);
 const switches=all(document).filter(e=>e.matches('fluent-switch#dev-switch[aria-label="Developer mode"]'));
 const visible=e=>{const r=e.getBoundingClientRect();const c=getComputedStyle(e);return r.width>0&&r.height>0&&c.visibility!=='hidden'&&c.display!=='none'};
 if(!switches.length||switches.some(e=>typeof e.checked!=='boolean'))return null;
 const active=switches.filter(visible);
 const state={enabled:switches.every(e=>e.checked===true),controls:switches.length,visibleControls:active.length,disabled:switches.some(e=>e.disabled)};
 if(op==='enable'&&!state.enabled){
 if(active.length!==1||state.disabled||switches.some(e=>e.checked!==false))return {...state,refused:true};
 active[0].click();return {...state,clicked:true};
 }
 return state;
 }.toString()+')('+JSON.stringify(operation)+')';
 const evaluate=async op=>{const r=await send('Runtime.evaluate',{expression:expression(op),returnByValue:true},sessionId);if(r.exceptionDetails)fail('Development mode UI error');return r.result.value};
 const initial=await poll(async()=>{const state=await evaluate('read');return state&&(state.enabled||state.visibleControls===1)?state:null},'visible development mode switch');
 if(action==='development-mode')result=initial;
 else{
 if(!initial.enabled){const change=await evaluate('enable');if(!change||!change.clicked)fail('Developer mode toggle unavailable, ambiguous or disabled by policy');}
 result=await poll(async()=>{const state=await evaluate('read');return state?.enabled?state:null},'developer mode enabled');
 }
 });
 }
 else if(action==='capabilities')result={mechanism:'cdp-load-unpacked',environment:'owned-headless-profile',supportedGuarantees:['current-session'],durableEnrollment:'unsupported',storagePersistence:'not-verified',automaticRecovery:false,restartVerification:{action:'enroll-restart-verified',scope:'fresh-owned-profile',available:enrollmentAvailable,verifiedGuarantee:'one-tested-restart'},observations:['present','enabled','version','path']};
 else if(action==='enrollment-status'){
  const observed=await find(arg);
  result={id:arg,state:!observed?'missing':observed.enabled?'enabled':'disabled',observed:observed||null,
   durability:'not-verified',dataPersistence:'not-verified',functionalHealth:'not-verified',recoveryPerformed:false};
 }
 else if(action==='list')result=await list();
 else if(action==='load'){const development=await execute({action:'development-mode'});if(!development.result.enabled)fail('Developer mode is off in the isolated profile; explicitly run prepare-development first');const existing=(await list()).find(x=>x.path&&path.resolve(x.path).toLowerCase()===source.toLowerCase());if(existing)fail('Already installed; use reload with exact ID');const {id}=await send('Extensions.loadUnpacked',{path:source});requireId(id);result=await poll(async()=>{const x=await find(id);return x&&x.enabled===true&&x.version===manifest.version&&typeof x.path==='string'&&path.resolve(x.path).toLowerCase()===source.toLowerCase()&&x},'exact enabled extension identity, version and path');}
 else {
 const before=await find(arg);if(!before)fail('Extension not installed in managed profile');
 if(action==='inspect')result=before;
 else if(action==='diagnose'){
 await post.withManagementTarget(send,async sessionId=>{

 const expression='('+async function(eid){
 if(!globalThis.chrome?.developerPrivate?.getExtensionInfo)return null;
 return await new Promise(resolve=>{
 try{const r=chrome.developerPrivate.getExtensionInfo(eid,info=>resolve(info||null));if(r?.then)r.then(resolve,()=>resolve(null));}
 catch(e){resolve(null)}
 });
 }.toString()+')('+JSON.stringify(arg)+')';
 const info=await poll(async()=>{const r=await send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true},sessionId);return r.result?.value},'extension diagnostic information');
 result={id:arg,state:info.state,location:info.location,disableReasons:info.disableReasons,runtimeErrors:(info.runtimeErrors||[]).map(e=>({message:e.message,source:e.source})),manifestErrors:(info.manifestErrors||[]).map(e=>({message:e.message,source:e.source}))};
 });
 }
 else if(action==='remove'){await send('Extensions.uninstall',{id:arg});await poll(async()=>!(await find(arg)),'extension absent');result={id:arg,removed:true};}
 else if((action==='enable'&&before.enabled)||(action==='disable'&&!before.enabled))result=before;
 else {
 // Use the normal management UI in our own headless profile. Never use private preference writes.
 if(action==='reload'&&!before.enabled)fail('Enable before reload');
 let priorTargets;
 if(action==='reload'){
  reviewedSource(before.path);
  priorTargets=post.workerTargets((await send('Target.getTargets')).targetInfos,arg);
  if(!priorTargets.size)fail('Reload cannot be verified: no observable service worker; use native bridge where available');
 }
 if((await list()).filter(x=>x.name===before.name).length!==1)fail('Ambiguous extension name; UI operation refused');
 await post.withManagementTarget(send,async sessionId=>{

 const evaluate=async(expression)=>{const r=await send('Runtime.evaluate',{expression,returnByValue:true},sessionId);if(r.exceptionDetails)fail('Management UI error');return r.result.value};
 const expression='('+function(name,operation){
 const all=(root,selector)=>{const found=[];for(const e of root.querySelectorAll('*')){if(e.matches(selector))found.push(e);if(e.shadowRoot)found.push(...all(e.shadowRoot,selector))}return found};
 const cards=all(document,'extension-card').filter(c=>all(c.shadowRoot||c,'fluent-switch').some(s=>s.getAttribute('aria-label')==='Turn on '+name||s.getAttribute('aria-label')==='Turn off '+name));
 if(cards.length!==1)return false;
 const card=cards[0].shadowRoot||cards[0];
 const controls=operation==='reload'?all(card,'fluent-button').filter(e=>e.innerText.trim()==='Reload'):all(card,'fluent-switch').filter(e=>['Turn on '+name,'Turn off '+name].includes(e.getAttribute('aria-label')));
 if(controls.length!==1||controls[0].hasAttribute('disabled'))return false;
 controls[0].click();return true;
 }.toString()+')('+JSON.stringify(before.name)+','+JSON.stringify(action)+')';
 await poll(()=>evaluate(expression),'unique management UI action');
 if(action==='reload'){
 const manifest=JSON.parse(fs.readFileSync(path.join(before.path,'manifest.json'),'utf8'));
 result=await poll(async()=>{
 const x=await find(arg);
 const after=post.workerTargets((await send('Target.getTargets')).targetInfos,arg);
 return x&&x.enabled&&x.version===manifest.version&&post.restartObserved(priorTargets,after)&&{...x,reload_observed:true,runtime_verified:false};
 },'new extension worker target (reload outcome unconfirmed if absent)');
 }
 else result=await poll(async()=>{const x=await find(arg);return x&&x.enabled===(action==='enable')&&x},'requested enabled state');
 });
 }
 }
 return {ok:true,browser:version,profile,action,result,
  ...(action==='load'?{enrollment:{mechanism:'cdp-load-unpacked',requestedGuarantee:guarantee||'current-session',
   verifiedGuarantee:'current-session',durability:'not-verified',dataPersistence:'not-verified',
   functionalHealth:'not-verified',recoveryPerformed:false}}:{})};
 }
 const rl=readline.createInterface({input:process.stdin,crlfDelay:Infinity,terminal:false});
 console.log(JSON.stringify({ready:true,browser:version,profile,pid:browser.pid}));
 for await(const line of rl){
  if(!line.trim())continue;
  try{
   const cmd=JSON.parse(line);
   if(cmd.action==='close'){closeCommand=true;break}
   if(['load','reload','enable','disable','remove'].includes(cmd.action))enrollmentAvailable=false;
   console.log(JSON.stringify(await execute(cmd)));
  }catch(e){console.log(JSON.stringify({ok:false,error:e.message}));}
  if(sessionBroken)break;
 }
 rl.close();
 if(!sessionBroken)await browser.close();
 }finally{
  if(browser?await browser.cleanup():await post.profileAbsent({dir})){
   ownership.verify(lease);ownership.release(lease);
   if(closeCommand&&browser?.verified)console.log(JSON.stringify({ok:true,action:'close',shutdown_verified:true}));
  }else{
   console.error('Browser shutdown unconfirmed; profile lease retained');process.exitCode=1;
  }
 }
}
main().catch(e=>{console.error(e.message);process.exitCode=1});
