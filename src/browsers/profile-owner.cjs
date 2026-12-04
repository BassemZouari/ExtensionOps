'use strict';
const fs=require('node:fs'), path=require('node:path').win32;
const wp=require('./windows-paths.cjs');
const crypto=require('node:crypto');
function prepare(root,label){
 if(!/^[a-z0-9][a-z0-9-]{0,39}$/.test(label||''))throw Error('Invalid profile label');
 root=wp.mkdir(root);
 const dir=path.join(root,label), lock=dir+'.lock', owner=dir+'.owner.json';
 wp.existing(dir);wp.existing(lock);wp.existing(owner);
 try{fs.mkdirSync(lock)}catch{throw Error('Profile busy or stale lock: inspect before recovery')}
 const leaseToken=crypto.randomUUID();
 let initialized=false,created=false;
 try{
  fs.writeFileSync(path.join(lock,'owner.json'),JSON.stringify({pid:process.pid,profile:label,token:leaseToken}),{flag:'wx'});
  initialized=true;
  if(wp.existing(dir)){
   if(!fs.statSync(dir).isDirectory()||!wp.existing(owner))throw Error('Existing profile has no verified ExtensionOps ownership');
   const marker=JSON.parse(fs.readFileSync(owner,'utf8'));
   if(marker.schema!==1||marker.label!==label||marker.path!==dir||!/^[a-f0-9-]{36}$/.test(marker.token||''))throw Error('Profile ownership mismatch');
  }else{
   if(wp.existing(owner))throw Error('Profile ownership marker without directory; reconcile manually');
   fs.mkdirSync(dir);
   created=true;
   fs.writeFileSync(owner,JSON.stringify({schema:1,label,path:dir,token:crypto.randomUUID()}),{flag:'wx'});
  }
  if(!wp.existing(dir))throw Error('Profile directory missing');
  const markerToken=JSON.parse(fs.readFileSync(owner,'utf8')).token;
  return {dir,lock,leaseToken,owner,profile:label,created,markerToken,dirIdentity:identity(dir),lockIdentity:identity(lock)};
 }catch(e){
  try{
   if(initialized)release({lock,leaseToken});
   // A newly created, still empty lock is ours. A partial owner
   // file is ambiguous; retain it rather than deleting unknown data.
   else if(wp.existing(lock)&&fs.readdirSync(lock).length===0)fs.rmdirSync(lock);
   else console.error('Incomplete profile lease retained for inspection');
  }catch(cleanup){console.error('Profile lease cleanup incomplete: '+cleanup.message)}
  throw e;
 }
}
function release({lock,leaseToken}){
 if(!wp.existing(lock))throw Error('Profile lease disappeared');
 const file=path.join(lock,'owner.json');
 if(!wp.existing(file)||JSON.parse(fs.readFileSync(file,'utf8')).token!==leaseToken)throw Error('Profile lease ownership changed');
 if(fs.readdirSync(lock).length!==1)throw Error('Unexpected lease content; retained');
 fs.unlinkSync(file);fs.rmdirSync(lock);
}
function identity(dir){
 const s=fs.statSync(dir,{bigint:true});
 if(!s.isDirectory()||s.ino===0n)throw Error('Profile directory identity unavailable');
 return [s.dev.toString(),s.ino.toString()].join(':');
}
function verify(lease){
 const {dir,lock,leaseToken,owner,profile,markerToken,dirIdentity,lockIdentity}=lease;
 if(!wp.existing(dir)||!wp.existing(lock)||!wp.existing(owner)||identity(dir)!==dirIdentity||identity(lock)!==lockIdentity)
  throw Error('Profile lease or directory identity changed');
 const file=path.join(lock,'owner.json');
 if(!wp.existing(file)||fs.readdirSync(lock).length!==1)throw Error('Profile lease ownership changed');
 const held=JSON.parse(fs.readFileSync(file,'utf8')),marker=JSON.parse(fs.readFileSync(owner,'utf8'));
 if(held.token!==leaseToken||held.pid!==process.pid||held.profile!==profile||
    marker.schema!==1||marker.label!==profile||marker.path!==dir||marker.token!==markerToken)
  throw Error('Profile lease or marker binding changed');
 return true;
}
module.exports={prepare,release,verify};
