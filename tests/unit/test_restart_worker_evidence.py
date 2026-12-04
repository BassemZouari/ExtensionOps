"""Do not mistake retransmission for actual persisted boot evidence."""
import json
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import unittest
import uuid
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"e2e"))
from restart_worker_evidence import BootEvidence,worker_source,atomic_worker_source,wait_atomic_report

class RestartWorkerEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.eid="a"*32
        self.marker=str(uuid.uuid4())
        self.boots=[str(uuid.uuid4()) for _ in range(4)]
        self.e=BootEvidence(self.eid)
        self.first=uuid.uuid4().hex
        self.second=uuid.uuid4().hex

    def row(self,n,**kw):
        return dict({"id":self.eid,"version":"1.0.0","marker":self.marker,"boots":self.boots[:n]},**kw)

    def delivered(self,n,phase=None,**kw):
        return dict(self.row(n,**kw),challenge=self.first if phase is None else phase)

    def test_lost_delivery_and_duplicate_prefix(self):
        q=queue.Queue()
        q.put(self.delivered(3));q.put(self.delivered(1));q.put(self.delivered(3));q.put(self.delivered(4,self.second))
        self.assertEqual(self.e.wait(q,3,self.first)["boots"],self.boots[:3])
        self.assertEqual(self.e.wait(q,4,self.second,prior_challenge=self.first)["boots"],self.boots)
        self.assertEqual(self.e.received,4)

    def test_missing_durable_boot_is_not_replaced_by_duplicate_delivery(self):
        q=queue.Queue()
        q.put(self.delivered(2));q.put(self.delivered(2))
        with self.assertRaisesRegex(RuntimeError,"2/3"):
            self.e.wait(q,3,self.first,timeout=.05)
        self.assertEqual(self.e.boots,self.boots[:2])

    def test_identity_marker_and_prefix_drift_fail(self):
        self.e.observe(self.row(2))
        for row in (self.row(3,id="b"*32),self.row(3,marker=str(uuid.uuid4())),
                    self.row(3,boots=[self.boots[0],str(uuid.uuid4()),self.boots[2]]),
                    self.row(3,boots=[self.boots[0]]*3)):
            with self.subTest(row=row),self.assertRaises(RuntimeError):self.e.observe(row)

    def test_extra_boot_is_not_silently_accepted(self):
        q=queue.Queue();q.put(self.delivered(4))
        with self.assertRaisesRegex(RuntimeError,"Unexpected fixture boot count"):
            self.e.wait(q,3,self.first)

    def test_prior_phase_fourth_boot_cannot_satisfy_further_restart(self):
        q=queue.Queue();q.put(self.delivered(3))
        self.e.wait(q,3,self.first)
        q.put(self.delivered(4));q.put(self.delivered(4,self.second))
        with self.assertRaisesRegex(RuntimeError,"Earlier phase"):
            self.e.wait(q,4,self.second,prior_challenge=self.first)

    def test_duplicate_prior_phase_times_out_without_fresh_report(self):
        q=queue.Queue();q.put(self.delivered(3))
        self.e.wait(q,3,self.first)
        q.put(self.delivered(3))
        with self.assertRaisesRegex(RuntimeError,"3/4"):
            self.e.wait(q,4,self.second,timeout=.05,prior_challenge=self.first)

    def test_atomic_worker_requires_fresh_challenge_boot_and_same_marker(self):
        q=queue.Queue(); first=dict(id=self.eid,version="1.0.0",marker=self.marker,boot=self.boots[0],challenge=self.first)
        later=dict(first,boot=self.boots[1],challenge=self.second)
        q.put(first);self.assertEqual(wait_atomic_report(q,self.eid,self.first),first)
        q.put(first);q.put(later)
        self.assertEqual(wait_atomic_report(q,self.eid,self.second,prior=first),later)
        for invalid in (dict(later,id="b"*32),dict(later,marker=str(uuid.uuid4())),dict(later,boot=first["boot"]),dict(later,challenge=uuid.uuid4().hex),dict(first,marker=str(uuid.uuid4()))):
            with self.subTest(invalid=invalid),self.assertRaises(RuntimeError):
                q=queue.Queue();q.put(invalid);wait_atomic_report(q,self.eid,self.second,prior=first)
        q=queue.Queue();q.put(first)
        with self.assertRaisesRegex(RuntimeError,"Missing fresh atomic"):
            wait_atomic_report(q,self.eid,self.second,prior=first,timeout=.05)

    def test_atomic_first_phase_rejects_unexpected_challenge(self):
        q=queue.Queue();q.put(dict(id=self.eid,version="1.0.0",marker=self.marker,boot=self.boots[0],challenge=self.second))
        with self.assertRaisesRegex(RuntimeError,"Unexpected atomic challenge"):
            wait_atomic_report(q,self.eid,self.first)

    def test_atomic_stale_same_marker_boot_never_satisfies_new_phase(self):
        first=dict(id=self.eid,version="1.0.0",marker=self.marker,boot=self.boots[0],challenge=self.first)
        stale=dict(first,boot=self.boots[1]);fresh=dict(first,boot=self.boots[2],challenge=self.second)
        q=queue.Queue();q.put(stale);q.put(fresh)
        self.assertEqual(wait_atomic_report(q,self.eid,self.second,prior=first),fresh)
        q=queue.Queue();q.put(stale);q.put(dict(stale,challenge=self.second))
        with self.assertRaisesRegex(RuntimeError,"fresh boot mismatch"):
            wait_atomic_report(q,self.eid,self.second,prior=first)
        q=queue.Queue();q.put(stale)
        with self.assertRaisesRegex(RuntimeError,"Missing fresh atomic"):
            wait_atomic_report(q,self.eid,self.second,prior=first,timeout=.05)

    def test_fixture_retry_reads_storage_without_fabricating_boots(self):
        node=shutil.which("node");self.assertIsNotNone(node)
        js="""
const vm=require('node:vm'),crypto=require('node:crypto');
const source=JSON.parse(process.argv[1]),corrupt=process.argv[2]==='yes';
let persisted={},gets=0,writes=0,attempts=0,reports=[],errors=[];
const chrome={runtime:{id:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',getManifest:()=>({version:'1.0.0'}),onStartup:{addListener:()=>{}}},
 storage:{local:{get:async k=>{gets++;return {[k]:persisted[k]===undefined?undefined:JSON.parse(JSON.stringify(persisted[k]))}},set:async row=>{writes++;Object.assign(persisted,JSON.parse(JSON.stringify(row)))}}}};
(async()=>{
 await vm.runInNewContext(source,{chrome,crypto:{randomUUID:()=>crypto.randomUUID()},setTimeout:f=>f(),console:{warn:()=>{},error:x=>errors.push(x)},
  fetch:async(url,request)=>{if(url.endsWith('/challenge')||url.endsWith('/atomic-challenge')){
   attempts++;if(attempts===2&&corrupt){if(persisted.atomicMarker)persisted.atomicMarker='changed';else persisted.bootEvidence.marker='changed'}
   if(attempts<=35)return {ok:false};return {ok:true,text:async()=> 'a'.repeat(32)};
  }reports.push(JSON.parse(request.body));return {ok:true}}});
 console.log(JSON.stringify({gets,writes,attempts,reports,errors,persisted}));
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        for source in (worker_source("http://127.0.0.1:12345/report"),atomic_worker_source("http://127.0.0.1:12345/atomic-report")):
            for corrupt in (False,True):
                with self.subTest(atomic="atomicMarker" in source,corrupt=corrupt):
                    r=subprocess.run([node,"-e",js,json.dumps(source),"yes" if corrupt else "no"],capture_output=True,text=True,timeout=10)
                    self.assertEqual(r.returncode,0,r.stderr);result=json.loads(r.stdout)
                    self.assertEqual(result["writes"],1)
                    if corrupt:
                        self.assertEqual(result["reports"],[]);self.assertEqual(len(result["errors"]),1)
                    else:
                        self.assertEqual(result["attempts"],36);self.assertGreaterEqual(result["gets"],37)
                        self.assertEqual(len(result["reports"]),1);self.assertEqual(result["errors"],[])
                        if "boots" in result["reports"][0]:self.assertEqual(len(result["reports"][0]["boots"]),1)

    def test_atomic_worker_source_reads_back_marker_before_reporting(self):
        source=atomic_worker_source("http://127.0.0.1:12345/atomic-report")
        self.assertIn("/atomic-challenge",source)
        self.assertLess(source.index("chrome.storage.local.set"),source.index("const readback="))
        self.assertLess(source.index("const readback="),source.index("const report=await fetch"))
        self.assertIn("attempt<120",source)

    def test_each_phase_requires_exact_durable_boot_and_fresh_restart_challenge(self):
        q=queue.Queue(); third=uuid.uuid4().hex
        q.put(self.delivered(1));q.put(self.delivered(2))
        first=self.e.wait(q,1,self.first)
        second=self.e.wait(q,2,self.first)
        q.put(self.delivered(2));q.put(self.delivered(3,self.second))
        after=self.e.wait(q,3,self.second,prior_challenge=self.first)
        q.put(self.delivered(3,self.second));q.put(self.delivered(4,third))
        final=self.e.wait(q,4,third,prior_challenge=self.second)
        for n,phase in enumerate((first,second,after,final),1):
            self.assertEqual(phase["boots"],self.boots[:n]);self.assertEqual(phase["marker"],self.marker)

    def test_fixture_delay_is_bounded_and_only_added_to_synthetic_worker(self):
        endpoint="http://127.0.0.1:12345/report"
        default=worker_source(endpoint)
        delayed=worker_source(endpoint,start_delay_ms=3000)
        statement="await new Promise(resolve=>setTimeout(resolve,3000));"
        self.assertIn(statement,delayed);self.assertNotIn(statement,default)
        self.assertLess(delayed.index(statement),delayed.index("chrome.storage.local.get"))
        for invalid in (-1,3001,True,"3000"):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                worker_source(endpoint,start_delay_ms=invalid)

    def test_real_worker_source_retains_prefix_after_transport_failure(self):
        node=shutil.which("node")
        self.assertIsNotNone(node)
        js="""
const vm=require('node:vm');
const crypto=require('node:crypto');
const source=JSON.parse(process.argv[1]);
let persisted={},reports=[],attempt=0;
const ordered=value=>value===undefined?undefined:JSON.parse(JSON.stringify(value,(k,v)=>
 v&&typeof v==='object'&&!Array.isArray(v)?Object.fromEntries(Object.keys(v).sort().map(key=>[key,v[key]])):v));
const chrome={runtime:{id:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',getManifest:()=>({version:'1.0.0'}),onStartup:{addListener:()=>{}}},
 storage:{local:{get:async k=>({[k]:ordered(persisted[k])}),set:async row=>Object.assign(persisted,ordered(row))}}};
(async()=>{
 for(let boot=0;boot<4;boot++){
  await vm.runInNewContext(source,{chrome,crypto:{randomUUID:()=>crypto.randomUUID()},console:{warn:()=>{},error:()=>{}},
   fetch:async(url,request)=>{if(url.endsWith('/challenge'))return {ok:true,text:async()=>boot<3?'a'.repeat(32):'b'.repeat(32)};attempt++;if(attempt<=2)throw Error('lost fixture delivery');reports.push(JSON.parse(request.body));return {ok:true}}});
 }
 console.log(JSON.stringify({reports,persisted,attempt}));
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        r=subprocess.run([node,"-e",js,json.dumps(worker_source("http://127.0.0.1:12345/report"))],capture_output=True,text=True,timeout=10)
        self.assertEqual(r.returncode,0,r.stderr)
        result=json.loads(r.stdout)
        self.assertEqual(result["attempt"],4)
        self.assertEqual(len(result["reports"]),2)
        q=queue.Queue()
        for row in result["reports"]:q.put(row)
        before=self.e.wait(q,3,'a'*32)
        after=self.e.wait(q,4,'b'*32,prior_challenge='a'*32)
        self.assertEqual(before["boots"],after["boots"][:3])
        self.assertEqual(after["boots"],result["persisted"]["bootEvidence"]["boots"])

if __name__=="__main__":unittest.main()
