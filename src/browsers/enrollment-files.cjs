'use strict';
const fs=require('node:fs'),path=require('node:path').win32,crypto=require('node:crypto');
const wp=require('./windows-paths.cjs');
const own=require('./profile-owner.cjs');
const LIMIT=260*1024*1024;
function requireValue(value,message){if(!value)throw Error(message)}
function digestTree(source){
 source=wp.lexical(source);
 requireValue(wp.existing(source)&&fs.statSync(source).isDirectory(),'Artifact directory unavailable');
 const todo=[source],files=[];let size=0,dirs=1;
 while(todo.length){
  const parent=todo.pop();
  for(const name of fs.readdirSync(parent)){
   const file=path.join(parent,name);
   requireValue(wp.existing(file),'Artifact changed during inspection');
   const st=fs.statSync(file);
   if(st.isDirectory()){requireValue(++dirs<=10000,"Artifact exceeds directory inspection limit");todo.push(file)}
   else{
    requireValue(st.isFile(),'Artifact is not a regular file');
    size+=st.size;
    files.push({file,relative:path.relative(source,file).split('\\').join('/')});
    requireValue(files.length<=10000&&size<=LIMIT,'Artifact exceeds inspection limit');
   }
  }
 }
 requireValue(files.length>0,'Empty artifact');
 files.sort((a,b)=>Buffer.compare(Buffer.from(a.relative),Buffer.from(b.relative)));
 const hash=crypto.createHash('sha256');let read=0;
 for(const {file,relative} of files){
  requireValue(wp.existing(file)&&fs.statSync(file).isFile(),'Artifact changed during hashing');
  requireValue(fs.statSync(file).size<=LIMIT-read,'Artifact exceeds hashing limit');
  const bytes=fs.readFileSync(file);read+=bytes.length;
  requireValue(read<=LIMIT,'Artifact exceeds hashing limit');
  hash.update(relative,'utf8').update(Buffer.from([0])).update(crypto.createHash('sha256').update(bytes).digest());
 }
 return hash.digest('hex');
}
function disjoint(a,b){
 a=wp.lexical(a).toLowerCase();b=wp.lexical(b).toLowerCase();
 const nested=(parent,child)=>parent===child||child.startsWith(parent.endsWith('\\')?parent:parent+'\\');
 return !nested(a,b)&&!nested(b,a);
}
function directoryIdentity(dir){
 const s=fs.statSync(dir,{bigint:true});
 requireValue(s.isDirectory()&&s.ino!==0n,'Directory identity unavailable');
 return [s.dev.toString(),s.ino.toString()].join(':');
}
// Append-only records; a partial/ambiguous file stays on disk. A new
// invocation cannot reuse a retained transaction directory.
function createJournal({root,profile,lease,source,expectedDigest,transactionId}){
 requireValue(/^[a-z0-9][a-z0-9-]{0,39}$/.test(profile)&&/^[a-f0-9]{32}$/.test(transactionId)&&/^[a-f0-9]{64}$/.test(expectedDigest),'Invalid journal binding');
 own.verify(lease);
 const base=wp.mkdir(path.join(root,profile)),dir=path.join(base,transactionId);
 requireValue(!wp.existing(dir),'Enrollment transaction already recorded');
 fs.mkdirSync(dir);
 requireValue(wp.existing(dir),'Journal directory unavailable');
 const identity=directoryIdentity(dir);let sequence=0,terminal=false,uncertain=false;
 const phases=new Set();
 const binding={schema:1,profile,profilePath:lease.dir,profileToken:lease.markerToken,source,expectedDigest,transactionId};
 function record(event){
  requireValue(!terminal&&!uncertain,'Terminal or uncertain journal retained');
  requireValue(event&&event.transactionId===transactionId&&/^[a-z][a-z0-9-]{0,50}$/.test(event.phase)&&!phases.has(event.phase),'Invalid or duplicate journal event');
  own.verify(lease);
  requireValue(wp.existing(dir)&&directoryIdentity(dir)===identity,'Enrollment journal ownership changed');
  const index=sequence+1;
  const file=path.join(dir,String(index).padStart(3,'0')+'-'+event.phase+'.json');
  const bytes=JSON.stringify({binding,sequence:index,event})+'\n';
  let fd;
  try{
   fd=fs.openSync(file,'wx');
   fs.writeFileSync(fd,bytes,'utf8');fs.fsyncSync(fd);
   fs.closeSync(fd);fd=undefined;
   requireValue(wp.existing(file)&&fs.readFileSync(file,'utf8')===bytes,'Enrollment journal readback mismatch');
   sequence=index;phases.add(event.phase);terminal=event.phase.startsWith('terminal-');
  }catch(e){uncertain=true;if(fd!==undefined)try{fs.closeSync(fd)}catch{};throw e}
 }
 return {dir,record};
}
module.exports={digestTree,disjoint,createJournal};
