'use strict';
// Deliberate failure injection for a subprocess of the real JSONL adapter.
// This preloader never launches a browser and is only used by unit tests.
const cp=require('node:child_process'),fs=require('node:fs'),path=require('node:path');
const {EventEmitter}=require('node:events');
const post=require('../../src/browsers/browser-postconditions.cjs');
const mode=process.env.EO_FIXTURE_FAILURE,trace=process.env.EO_FIXTURE_TRACE;
let launches=0;
function log(value){fs.appendFileSync(trace,value+'\n','utf8')}
post.shutdownVerified=async()=>{log('shutdown-verified');return true};
post.profileAbsent=async()=>{log('profile-absence-checked');return mode!=='initial-live-unknown'};
cp.spawn=(exe,args)=>{
 if(path.basename(exe).toLowerCase()!=='msedge.exe'||!args.includes('--headless=new'))throw Error('Unexpected spawn');
 const n=++launches;log('spawn-'+n);
 if(mode==='replacement-sync'&&n===2)throw Error('Injected synchronous spawn failure');
 const p=new EventEmitter();
 p.stdio=[null,null,null,new EventEmitter(),new EventEmitter()];
 const fails=n===1&&mode.startsWith('initial-')||n===2&&mode==='replacement-async';
 if(fails){queueMicrotask(()=>p.emit('error',Error('Injected asynchronous spawn failure')));return p}
 p.pid=42000+n;
 let inventory=[],worker='worker-old';
 p.kill=()=>{log('kill-'+n);p.emit('exit',1)};
 p.stdio[3].write=raw=>{
  const {id,method,params}=JSON.parse(raw.slice(0,-1));log(n+':'+method);
  let result={};
  if(method==='Browser.getVersion')result={product:'Edg/158'};
  else if(method==='Extensions.getExtensions')result={extensions:inventory};
  else if(method==='Target.createTarget')result={targetId:'management'};
  else if(method==='Target.attachToTarget')result={sessionId:'session'};
  else if(method==='Target.closeTarget')result={success:true};
  else if(method==='Emulation.setDeviceMetricsOverride')result={};
  else if(method==='Runtime.evaluate'){
   if(params.expression.includes('dev-switch'))result={result:{value:{enabled:true,visibleControls:1}}};
   else{worker='worker-new';result={result:{value:true}}}
  }
  else if(method==='Extensions.loadUnpacked'){
   inventory=[{id:'a'.repeat(32),enabled:true,version:'1.0.0',name:'Fixture',path:params.path}];
   result={id:inventory[0].id};
  }
  else if(method==='Target.getTargets')result={targetInfos:inventory.map(x=>({type:'service_worker',targetId:worker,url:'chrome-extension://'+x.id+'/worker.js'}))};
  else if(method==='Browser.close'){}
  else throw Error('Unexpected fake CDP method: '+method);
  queueMicrotask(()=>{
   if(method==='Browser.close'&&mode==='close-exit-before-ack'){p.emit('exit',7);return}
   p.stdio[4].emit('data',Buffer.from(JSON.stringify({id,result})+'\0'));
   if(method==='Browser.close'){
    if(mode==='close-nonzero')p.emit('exit',7);
    else if(mode==='close-signal')p.emit('exit',null,'SIGTERM');
    else if(mode!=='close-deadline')p.emit('exit',0);
   }
  });
  return true;
 };
 queueMicrotask(()=>p.emit('spawn'));
 return p;
};
