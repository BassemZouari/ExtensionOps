'use strict';
const path=require('node:path');
const {spawnSync}=require('node:child_process');

function workerTargets(targets,eid){
 const prefix='chrome-extension://'+eid+'/';
 return new Set(targets.filter(t=>t.type==='service_worker'&&typeof t.url==='string'&&t.url.startsWith(prefix)).map(t=>t.targetId));
}
function restartObserved(before,after){
 return before.size>0&&after.size>0&&[...before].every(id=>!after.has(id));
}
// Conservative process inventory; does not expose unrelated browser command lines.
// Root exit alone is insufficient. Unknown inspection is never a clean result.
function profileProcesses(dir,pid,timeout=12000,spawn=spawnSync,now=()=>performance.now()){
 const ps=path.join(process.env.SystemRoot,'System32','WindowsPowerShell','v1.0','powershell.exe');
 const script=[
 "$ErrorActionPreference='Stop'",
 "$p=@(Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\")",
 "$root=[int]$env:EXTOPS_CHECK_PID",
 "$profile=$env:EXTOPS_CHECK_PROFILE",
 "$owned=@($p|Where-Object {($root -gt 0 -and ($_.ProcessId -eq $root -or $_.ParentProcessId -eq $root)) -or ($_.CommandLine -and $_.CommandLine.IndexOf($profile,[StringComparison]::OrdinalIgnoreCase) -ge 0)})",
 "$unknown=@($p|Where-Object {-not $_.CommandLine})",
 "[pscustomobject]@{owned=$owned.Count;unknown=$unknown.Count}|ConvertTo-Json -Compress"
 ].join(';');
 const started=now();
 const r=spawn(ps,['-NoProfile','-NonInteractive','-EncodedCommand',Buffer.from(script,'utf16le').toString('base64')],{windowsHide:true,encoding:'utf8',timeout,env:{...process.env,EXTOPS_CHECK_PID:String(pid),EXTOPS_CHECK_PROFILE:dir}});
 // Only bounded numeric/result fields; never emit the command, profile path,
 // environment, stderr, raw stdout, or exception messages.
 const boundedCode=value=>typeof value==='string'&&/^[A-Z0-9_]{1,24}$/.test(value)?value:null;
 const detail={timeoutMs:timeout,elapsedMs:Math.max(0,Math.round(now()-started)),
  spawnError:boundedCode(r.error?.code),exitStatus:Number.isSafeInteger(r.status)?r.status:null,
  signal:boundedCode(r.signal)};
 function fail(reason){
  const diagnostic={reason,...detail};
  const err=Error('Browser process inventory unavailable; lease retained: '+JSON.stringify(diagnostic));
  err.inventoryDiagnostic=diagnostic;
  throw err;
 }
 if(r.error||r.status!==0)fail(r.error?'spawn_error':'nonzero_exit');
 let observed;
 try{observed=JSON.parse(r.stdout)}catch{fail('invalid_output')}
 if(!Number.isSafeInteger(observed?.owned)||!Number.isSafeInteger(observed?.unknown)||observed.owned<0||observed.unknown<0)fail('invalid_counts');
 return {owned:observed.owned,unknown:observed.unknown};
}
async function profileAbsent({dir,pid=0},inspect=profileProcesses,delay=ms=>new Promise(r=>setTimeout(r,ms))){
 for(let i=0;i<2;i++){
  const result=inspect(dir,pid);
  if(result.owned!==0||result.unknown!==0)return false;
  if(i===0)await delay(300);
 }
 return true;
}

// Only after a confirmed graceful root exit, allow owned children to drain.
// Crashpad can outlive the browser by several seconds. A transient unknown
// ownership sample is not evidence of absence: reset the clean streak and
// observe again within the same budget. Invalid/unavailable inventories
// fail closed immediately. Never release the lease without two subsequent
// consecutive complete clean observations; never kill residual processes.
async function shutdownVerified({graceful,exited,dir,pid,onObservation},inspect=profileProcesses,delay=ms=>new Promise(r=>setTimeout(r,ms)),now=()=>performance.now()){
 const observations=[];
 const finish=(reason,verified=false)=>{
  // Observation cannot grant cleanup permission or affect the postcondition.
  if(typeof onObservation==='function'){
   try{onObservation({verified,reason,observations})}catch{}
  }
  return verified;
 };
 if(!graceful||!exited)return finish('root_exit_unverified');
 const deadline=now()+20000;
 let clean=0;
 // Also bound the number of inventories, including with injected clocks.
 for(let sample=0;sample<21;sample++){
  const budget=Math.floor(deadline-now());
  if(budget<=0)return finish('drain_deadline');
  const timeout=Math.min(12000,budget);
  const started=now();
  let result;
  try{result=inspect(dir,pid,timeout)}
  catch(e){
   observations.push({timeoutMs:timeout,elapsedMs:Math.max(0,Math.round(now()-started)),
    inventoryError:e?.inventoryDiagnostic??{reason:'inspection_error'}});
   finish('inventory_error');
   throw e;
  }
  observations.push({timeoutMs:timeout,elapsedMs:Math.max(0,Math.round(now()-started)),
   owned:Number.isSafeInteger(result?.owned)?result.owned:null,
   unknown:Number.isSafeInteger(result?.unknown)?result.unknown:null});
  if(now()>=deadline)return finish('drain_deadline');
  if(!Number.isSafeInteger(result?.owned)||!Number.isSafeInteger(result?.unknown)||result.owned<0||result.unknown<0)return finish('invalid_inventory');
  clean=result.owned===0&&result.unknown===0?clean+1:0;
  if(clean===2)return finish('two_clean_observations',true);
  const remaining=deadline-now();
  const interval=clean===1?300:1000;
  if(remaining<=interval)return finish('drain_deadline');
  await delay(interval);
 }
 return finish('observation_limit');
}
// An attachment or operation failure must not leak a management target.
// Do not claim successful UI operation if target closure was unsuccessful.
async function withManagementTarget(send,operation){
 const {targetId}=await send('Target.createTarget',{url:'edge://extensions/'});
 let result,primary;
 try{
  const {sessionId}=await send('Target.attachToTarget',{targetId,flatten:true});
  result=await operation(sessionId);
 }catch(e){primary=e}
 try{
  const closed=await send('Target.closeTarget',{targetId});
  if(closed?.success!==true)throw Error('Target closure unconfirmed');
 }catch(e){
  throw Error((primary?primary.message+'; ':'')+'Management target cleanup failed: '+e.message);
 }
 if(primary)throw primary;
 return result;
}
// Edge relaunches itself to drop an inherited Windows compatibility layer
// (__COMPAT_LAYER); the spawned process then exits and its CDP pipe and root
// identity are lost. Launch without the layer, exactly as the relaunch would.
// Environment names are case-insensitive on Windows.
function browserEnvironment(env=process.env){
 const out={};
 for(const [name,value] of Object.entries(env))if(name.toUpperCase()!=='__COMPAT_LAYER')out[name]=value;
 return out;
}
module.exports={workerTargets,restartObserved,shutdownVerified,profileAbsent,profileProcesses,withManagementTarget,browserEnvironment};
