"""Regression tests for browser adapter review findings."""
import json
import subprocess
import unittest
from pathlib import Path
import test_isolated_ownership as fixture

class BrowserReviewTests(unittest.TestCase):
    setUp=fixture.IsolatedOwnershipTests.setUp
    node=fixture.IsolatedOwnershipTests.node

    def test_reload_requires_new_exact_worker_target(self):
        post=fixture.REPO/"src/browsers/browser-postconditions.cjs"
        r=self.node("""const p=require(process.argv[3]);
const eid='a'.repeat(32), other='b'.repeat(32);
const t=(id,ext,type='service_worker')=>({targetId:id,type,url:'chrome-extension://'+ext+'/worker.js'});
const before=p.workerTargets([t('old',eid),t('foreign',other)],eid);
const unchanged=p.workerTargets([t('old',eid),t('newforeign',other)],eid);
const restarted=p.workerTargets([t('fresh',eid)],eid);
console.log(JSON.stringify([p.restartObserved(before,unchanged),p.restartObserved(before,restarted),p.restartObserved(before,new Set()),p.restartObserved(new Set(),restarted)]));""",self.profiles,post)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(json.loads(r.stdout),[False,True,False,False])

    def test_shutdown_refuses_live_child_unknown_or_abnormal_exit(self):
        post=fixture.REPO/"src/browsers/browser-postconditions.cjs"
        r=self.node("""const p=require(process.argv[3]);
(async()=>{
const args={graceful:true,exited:true,dir:process.argv[2],pid:42};
const check=(a,b)=>p.shutdownVerified(a,()=>b,async()=>{});
const clean={owned:0,unknown:0};
console.log(JSON.stringify([await check(args,{owned:1,unknown:0}),await check(args,{owned:0,unknown:1}),await check({...args,graceful:false},clean),await check({...args,exited:false},clean),await check(args,clean)]));
})().catch(e=>{console.error(e);process.exitCode=1});""",self.profiles,post)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(json.loads(r.stdout),[False,False,False,False,True])

    def test_shutdown_drains_children_and_requires_complete_clean_streak_after_unknown(self):
        post=fixture.REPO/"src/browsers/browser-postconditions.cjs"
        r=self.node("""const p=require(process.argv[3]);
(async()=>{
 const args={graceful:true,exited:true,dir:process.argv[2],pid:42};
 const clean={owned:0,unknown:0},owned={owned:1,unknown:0},unknown={owned:0,unknown:1};
 const run=async(rows,inspectMs=0)=>{
  let time=0,calls=0,delays=[],budgets=[];
  const value=await p.shutdownVerified(args,(dir,pid,budget)=>{
   budgets.push(budget);time+=inspectMs;return rows[Math.min(calls++,rows.length-1)];
  },async ms=>{delays.push(ms);time+=ms},()=>time);
  return {value,calls,time,delays,budgets};
 };
 console.log(JSON.stringify([
  await run([...Array(14).fill(owned),clean,clean]),
  await run([owned,clean,owned,clean,clean]),
  await run([owned,unknown,clean,clean]),
  await run([owned]),
  await run([clean,clean],11000),
  await run([{owned:-1,unknown:0},clean,clean]),
  await run([clean,unknown,clean,clean]),
  await run([unknown]),
  await run([clean,unknown]),
  await run([unknown,clean,unknown,clean,clean])
 ]));
})().catch(e=>{console.error(e);process.exitCode=1});""",self.profiles,post)
        self.assertEqual(r.returncode,0,r.stderr)
        rows=json.loads(r.stdout)
        self.assertEqual([x["value"] for x in rows],[True,True,True,False,False,False,True,False,False,True])
        self.assertEqual(rows[0]["calls"],16)
        self.assertEqual(rows[0]["delays"][-1],300)
        self.assertEqual(rows[1]["calls"],5)
        self.assertEqual(rows[2]["calls"],4)
        self.assertLessEqual(rows[3]["calls"],21)
        self.assertLessEqual(rows[3]["time"],20000)
        self.assertEqual(rows[4]["budgets"],[12000,8700])
        self.assertEqual(rows[5]["calls"],1)
        self.assertEqual(rows[6]["calls"],4)
        self.assertLessEqual(rows[7]["calls"],21)
        self.assertLessEqual(rows[8]["calls"],21)
        self.assertEqual(rows[9]["calls"],5)
        self.assertEqual(rows[6]["delays"],[300,1000,300])

    def test_shutdown_frozen_clock_and_inspection_error_fail_closed(self):
        post=fixture.REPO/"src/browsers/browser-postconditions.cjs"
        r=self.node("""const p=require(process.argv[3]);
(async()=>{
 const args={graceful:true,exited:true,dir:process.argv[2],pid:42};
 let calls=0;
 const frozen=await p.shutdownVerified(args,()=>{calls++;return {owned:1,unknown:0}},async()=>{},()=>0);
 let error;
 try{await p.shutdownVerified(args,()=>{throw Error('inventory failed')},async()=>{},()=>0)}
 catch(e){error=e.message}
 const invalid=await Promise.all([null,undefined,{owned:0,unknown:0.5}].map(value=>p.shutdownVerified(args,()=>value,async()=>{},()=>0)));
 let expiredCalls=0,clock=0;
 const expired=await p.shutdownVerified(args,()=>{expiredCalls++;return {owned:0,unknown:0}},async()=>{},()=>{clock+=20000;return clock});
 console.log(JSON.stringify({frozen,calls,error,invalid,expired,expiredCalls}));
})().catch(e=>{console.error(e);process.exitCode=1});""",self.profiles,post)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(json.loads(r.stdout),{"frozen":False,"calls":21,
            "error":"inventory failed","invalid":[False,False,False],
            "expired":False,"expiredCalls":0})

    def test_inventory_query_failure_telemetry_is_bounded_and_sanitized(self):
        post=fixture.REPO/"src/browsers/browser-postconditions.cjs"
        r=self.node("""const p=require(process.argv[3]);
(async()=>{
 const cases=[
  {error:{code:'ETIMEDOUT',message:'private command line'},status:null,signal:null,stdout:'private'},
  {status:1,signal:null,stderr:'private profile'},
  {status:0,stdout:'not-json private data'},
  {status:0,stdout:'{"owned":-1,"unknown":0}'}
 ];
 const details=cases.map(result=>{
  let time=0;
  try{p.profileProcesses(process.argv[2],42,5000,()=>{time+=3000;return result},()=>time)}
  catch(e){return {message:e.message,diagnostic:e.inventoryDiagnostic}}
 });
 let clock=0,observed;
 const args={graceful:true,exited:true,dir:process.argv[2],pid:42,onObservation:x=>observed=x};
 const value=await p.shutdownVerified(args,()=>{clock+=10000;return {owned:0,unknown:0}},async ms=>{clock+=ms},()=>clock);
 console.log(JSON.stringify({details,value,observed}));
})().catch(e=>{console.error(e);process.exitCode=1});""",self.profiles,post)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertNotIn("private",r.stdout)
        rows=json.loads(r.stdout)
        self.assertEqual([x["diagnostic"]["reason"] for x in rows["details"]],
                         ["spawn_error","nonzero_exit","invalid_output","invalid_counts"])
        self.assertEqual(rows["details"][0]["diagnostic"]["spawnError"],"ETIMEDOUT")
        self.assertEqual(rows["details"][0]["diagnostic"]["timeoutMs"],5000)
        self.assertEqual(rows["details"][0]["diagnostic"]["elapsedMs"],3000)
        self.assertFalse(rows["value"])
        self.assertEqual(rows["observed"]["reason"],"drain_deadline")
        self.assertEqual(len(rows["observed"]["observations"]),2)

    def test_failed_empty_lease_write_preserves_original_error(self):
        r=self.node("""const fs=require('node:fs'),m=require(process.argv[1]);
const real=fs.writeFileSync;
fs.writeFileSync=()=>{throw Error('injected owner write')};
try{m.prepare(process.argv[2],'fixture');process.exitCode=5}catch(e){console.log(e.message)}finally{fs.writeFileSync=real}""",self.profiles)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(r.stdout.strip(),"injected owner write")
        self.assertFalse((self.profiles/"fixture.lock").exists())

    def test_partial_lease_file_preserved(self):
        r=self.node("""const fs=require('node:fs'),m=require(process.argv[1]);
const real=fs.writeFileSync;
fs.writeFileSync=(file)=>{real(file,'partial',{flag:'wx'});throw Error('partial write')};
try{m.prepare(process.argv[2],'fixture');process.exitCode=5}catch(e){console.log(e.message)}finally{fs.writeFileSync=real}""",self.profiles)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(r.stdout.strip(),"partial write")
        self.assertEqual((self.profiles/"fixture.lock"/"owner.json").read_text(),"partial")


    def test_management_target_always_closed_and_cleanup_failure_visible(self):
        post=fixture.REPO/"src/browsers/browser-postconditions.cjs"
        r=self.node("""const p=require(process.argv[3]);
(async()=>{
 const outcomes=[];
 for(const mode of ['attach','operation','close','both','ok']){
  const calls=[];
  const send=async(method,args)=>{
   calls.push(method);
   if(method==='Target.createTarget')return {targetId:'owned'};
   if(method==='Target.attachToTarget'){
    if(mode==='attach'||mode==='both')throw Error('attach failed');
    return {sessionId:'session'};
   }
   if(method==='Target.closeTarget'){
    if(mode==='close'||mode==='both')return {success:false};
    return {success:true};
   }
   throw Error('unexpected command');
  };
  try{const value=await p.withManagementTarget(send,async sid=>{
   if(mode==='operation')throw Error('operation failed');
   return sid;
  });outcomes.push({value,calls})}catch(e){outcomes.push({error:e.message,calls})}
 }
 console.log(JSON.stringify(outcomes));
})().catch(e=>{console.error(e);process.exitCode=1});""",self.profiles,post)
        self.assertEqual(r.returncode,0,r.stderr)
        rows=json.loads(r.stdout)
        self.assertEqual([x.get("error") for x in rows[:2]],["attach failed","operation failed"])
        self.assertIn("cleanup failed",rows[2]["error"])
        self.assertIn("attach failed; Management target cleanup failed",rows[3]["error"])
        self.assertEqual(rows[4]["value"],"session")
        for row in rows:self.assertEqual(row["calls"],["Target.createTarget","Target.attachToTarget","Target.closeTarget"])


    def test_artifact_junction_cycle_and_protected_roots_refused(self):
        import subprocess
        import tempfile
        files=fixture.REPO/"src/browsers/enrollment-files.cjs"
        with tempfile.TemporaryDirectory(prefix="eo-source-links-") as tmp:
            root=Path(tmp)
            source=root/"source";source.mkdir()
            (source/"manifest.json").write_text("{}",encoding="utf8")
            profile=root/"edge-extension-profiles";profile.mkdir()
            journal=root/"edge-enrollment-journals";journal.mkdir()
            for target in (source,profile,journal):
                with self.subTest(target=target.name):
                    link=source/"redirect"
                    r=subprocess.run(["cmd.exe","/d","/c","mklink","/J",str(link),str(target)],
                                     capture_output=True,text=True,timeout=10,creationflags=subprocess.CREATE_NO_WINDOW)
                    self.assertEqual(r.returncode,0,r.stderr)
                    try:
                        r=self.node("require(process.argv[3]).digestTree(process.argv[2])",source,files)
                        self.assertNotEqual(r.returncode,0)
                        self.assertIn("Reparse/symlink path refused",r.stderr)
                    finally:
                        link.rmdir()

    def test_absence_without_child_pid_still_requires_two_clear_inventories(self):
        post=fixture.REPO/"src/browsers/browser-postconditions.cjs"
        r=self.node("""const p=require(process.argv[3]);
(async()=>{
 const run=async rows=>{
  let calls=[];
  const value=await p.profileAbsent({dir:process.argv[2]},(dir,pid)=>{
   calls.push(pid);return rows[calls.length-1];
  },async()=>{});
  return {value,calls};
 };
 const clean={owned:0,unknown:0};
 console.log(JSON.stringify([await run([clean,clean]),await run([clean,{owned:1,unknown:0}]),await run([{owned:0,unknown:1}])]));
})().catch(e=>{console.error(e);process.exitCode=1});""",self.profiles,post)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(json.loads(r.stdout),[
            {"value":True,"calls":[0,0]},
            {"value":False,"calls":[0,0]},
            {"value":False,"calls":[0]}])

    def test_browser_launch_environment_drops_compatibility_layer(self):
        # Edge relaunches itself without an inherited Windows compatibility
        # layer; the spawned root then exits and its CDP pipe is lost.
        post=fixture.REPO/"src/browsers/browser-postconditions.cjs"
        r=self.node("""const p=require(process.argv[3]);
const env={__COMPAT_LAYER:'DetectorsAppHealth',__compat_layer:'RunAsInvoker',PATH:'x',TEMP:'t',ExtraVar:'kept'};
const out=p.browserEnvironment(env);
console.log(JSON.stringify([out,Object.keys(env).length]));""",self.profiles,post)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(json.loads(r.stdout),[{"PATH":"x","TEMP":"t","ExtraVar":"kept"},5])

    def test_isolated_adapter_launches_edge_with_sanitized_environment(self):
        source=(fixture.REPO/"src/browsers/edge-isolated.cjs").read_text(encoding="utf8")
        launch=[line for line in source.splitlines() if "spawn(exe," in line]
        self.assertEqual(len(launch),1)
        self.assertIn("env:post.browserEnvironment()",launch[0])
