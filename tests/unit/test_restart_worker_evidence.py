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
from restart_worker_evidence import BootEvidence,worker_source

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
