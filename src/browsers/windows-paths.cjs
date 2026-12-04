'use strict';
const fs=require('node:fs'), path=require('node:path').win32;

function lexical(p){
 if(typeof p!=='string'||!/^[a-z]:[\\/]/i.test(p))throw Error('Absolute local drive path required');
 const parts=p.slice(3).split(/[\\/]/).filter(Boolean);
 for(const x of parts){
  if(x==='.'||x==='..'||/[. ]$/.test(x)||/[:<>|?*"\x00-\x1f]/.test(x)||
     /^(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³]|conin\$|conout\$)(?:\.|$)/i.test(x))
   throw Error('Unsafe Windows path component: '+x);
 }
 return path.normalize(p);
}
function existing(input){
 const p=lexical(input), base=path.parse(p).root;
 const chain=[base];let q=base;
 for(const part of p.slice(base.length).split('\\').filter(Boolean)){q=path.join(q,part);chain.push(q)}
 for(const item of chain){
  let st;
  try{st=fs.lstatSync(item)}catch(e){if(e.code==='ENOENT')return false;throw e}
  if(st.isSymbolicLink())throw Error('Reparse/symlink path refused: '+item);
  if(item!==p&&!st.isDirectory())throw Error('Non-directory ancestor: '+item);
  if(!st.isDirectory()&&!st.isFile())throw Error('Unsupported filesystem object');
  if(st.isFile()&&st.nlink!==1)throw Error('Multiply linked file refused');
  if(path.normalize(fs.realpathSync.native(item)).toLowerCase()!==item.toLowerCase())
   throw Error('Redirected or aliased path refused: '+item);
 }
 return true;
}
function mkdir(p){
 p=lexical(p);existing(p);fs.mkdirSync(p,{recursive:true});
 if(!existing(p)||!fs.statSync(p).isDirectory())throw Error('Directory verification failed');
 return p;
}
module.exports={lexical,existing,mkdir};
