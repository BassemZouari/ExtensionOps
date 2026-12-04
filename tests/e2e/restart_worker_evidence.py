"""Synthetic restart fixture evidence, independent of the manager's claims."""
import json
import queue
import re
import time

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def worker_source(endpoint, *, start_delay_ms=0):
    if type(start_delay_ms) is not int or not 0<=start_delay_ms<=3000:
        raise ValueError("Invalid synthetic fixture delay")
    # A worker may be terminated between storage and HTTP delivery. Every
    # subsequent boot carries the complete durable prefix, not invented
    # replacement reports. Only fixture storage is touched.
    return """chrome.runtime.onStartup.addListener(()=>{});
(async()=>{
 START_DELAY
 const {bootEvidence: previous}=await chrome.storage.local.get('bootEvidence');
 const marker=previous===undefined?crypto.randomUUID():previous.marker;
 const boots=previous===undefined?[]:previous.boots;
 if(!Array.isArray(boots)||boots.length>=8||typeof marker!=='string')throw Error('Invalid fixture history');
 const snapshot={marker,boots:[...boots,crypto.randomUUID()],
  id:chrome.runtime.id,version:chrome.runtime.getManifest().version};
 if(previous!==undefined&&(previous.id!==snapshot.id||previous.version!==snapshot.version))throw Error('Fixture identity changed');
 await chrome.storage.local.set({bootEvidence:snapshot});
 // Each bounded retry reads the same snapshot through an extension API.
 // This also avoids relying on timers/fetch to keep a synthetic MV3 worker
 // alive. Never rewrite storage or invent a new boot to repair a report.
 async function verifySnapshot(){
  const persisted=(await chrome.storage.local.get('bootEvidence')).bootEvidence;
  if(!persisted||persisted.marker!==snapshot.marker||persisted.id!==snapshot.id||
     persisted.version!==snapshot.version||!Array.isArray(persisted.boots)||
     persisted.boots.length!==snapshot.boots.length||
     !persisted.boots.every((boot,i)=>boot===snapshot.boots[i]))throw Error('Fixture storage mismatch');
  return persisted;
 }
 // Local networking can be briefly unavailable right after a browser
 // restart. Resend the same persisted snapshot with a freshly fetched
 // challenge a bounded number of times; never append another boot.
 for(let attempt=1;;attempt++){
  const persisted=await verifySnapshot();
  try{
   const challengeResponse=await fetch(CHALLENGE,{cache:'no-store'});
   if(!challengeResponse.ok)throw Error('Fixture challenge unavailable');
   const challenge=await challengeResponse.text();
   if(!/^[a-f0-9]{32}$/.test(challenge))throw Error('Invalid fixture challenge');
   const response=await fetch(ENDPOINT,{method:'POST',body:JSON.stringify({...persisted,challenge})});
   if(!response.ok)throw Error('Fixture report rejected');
   break;
  }catch{
   if(attempt>=45){console.warn('Fixture report delivery failed; durable prefix retained');break}
   await new Promise(resolve=>setTimeout(resolve,1000));
  }
 }
})().catch(error=>console.error('Fixture evidence unavailable: '+(error instanceof Error?error.name:'unknown')));
""".replace("START_DELAY",f"await new Promise(resolve=>setTimeout(resolve,{start_delay_ms}));" if start_delay_ms else "").replace("CHALLENGE",json.dumps(endpoint.removesuffix("/report")+"/challenge")).replace("ENDPOINT",json.dumps(endpoint))


def atomic_worker_source(endpoint):
    # The atomic enrollment command does not wait for application setup. A
    # fresh post-command challenge proves that actual worker code is executing
    # in the restarted browser. Read back a marker to test subsequent storage
    # continuity without claiming the earlier internal boots committed data.
    return """chrome.runtime.onStartup.addListener(()=>{});
(async()=>{
 const boot=crypto.randomUUID();
 let {atomicMarker:marker}=await chrome.storage.local.get('atomicMarker');
 if(marker===undefined){marker=crypto.randomUUID();await chrome.storage.local.set({atomicMarker:marker});}
 for(let attempt=0;attempt<120;attempt++){
  // Use only the synthetic marker, revalidated on each bounded retry.
  const readback=(await chrome.storage.local.get('atomicMarker')).atomicMarker;
  if(readback!==marker||typeof marker!=='string')throw Error('Atomic marker mismatch');
  try{
   const response=await fetch(CHALLENGE,{cache:'no-store'});
   if(response.ok){
    const challenge=await response.text();
    if(/^[a-f0-9]{32}$/.test(challenge)){
     const report=await fetch(ENDPOINT,{method:'POST',body:JSON.stringify({id:chrome.runtime.id,
       version:chrome.runtime.getManifest().version,marker:readback,boot,challenge})});
     if(report.ok)break;
    }
   }
  }catch{}
  await new Promise(resolve=>setTimeout(resolve,500));
 }
})().catch(error=>console.error('Atomic fixture evidence unavailable: '+(error instanceof Error?error.name:'unknown')));
""".replace("CHALLENGE",json.dumps(endpoint.removesuffix("/atomic-report")+"/atomic-challenge")).replace("ENDPOINT",json.dumps(endpoint))


def wait_atomic_report(reports,eid,challenge,*,prior=None,timeout=60):
    deadline=time.monotonic()+timeout
    previous_boots={prior["boot"]} if prior is not None else set()
    while True:
        remaining=deadline-time.monotonic()
        if remaining<=0:raise RuntimeError("Missing fresh atomic worker evidence")
        try:row=reports.get(timeout=remaining)
        except queue.Empty:raise RuntimeError("Missing fresh atomic worker evidence") from None
        if (not isinstance(row,dict) or set(row)!={"id","version","marker","boot","challenge"}
                or row["id"]!=eid or row["version"]!="1.0.0"
                or any(not isinstance(row[k],str) or not UUID.fullmatch(row[k]) for k in ("marker","boot"))):
            raise RuntimeError("Invalid atomic worker evidence")
        if prior is not None and row["challenge"]==prior["challenge"]:
            if row["marker"]!=prior["marker"]:raise RuntimeError("Prior atomic marker changed")
            # A previous browser may have spontaneously started another
            # worker. Retain every observed old boot; none proves a restart.
            previous_boots.add(row["boot"])
            continue
        if row["challenge"]!=challenge:raise RuntimeError("Unexpected atomic challenge")
        if prior is not None and (row["marker"]!=prior["marker"] or row["boot"] in previous_boots):
            raise RuntimeError("Atomic fixture marker or fresh boot mismatch")
        return row


class BootEvidence:
    def __init__(self,eid):
        self.eid=eid
        self.marker=None
        self.boots=[]
        self.received=0

    def observe(self,row):
        if not isinstance(row,dict) or set(row)!={"marker","boots","id","version"}:
            raise RuntimeError("Invalid fixture evidence shape")
        marker=row["marker"]
        boots=row["boots"]
        if (row["id"]!=self.eid or row["version"]!="1.0.0" or
                not isinstance(marker,str) or not UUID.fullmatch(marker) or
                not isinstance(boots,list) or not 1<=len(boots)<=8 or
                any(not isinstance(boot,str) or not UUID.fullmatch(boot) for boot in boots) or
                len(set(boots))!=len(boots)):
            raise RuntimeError("Invalid fixture identity or boot history")
        if self.marker is not None and marker!=self.marker:
            raise RuntimeError("Fixture marker changed")
        common=min(len(boots),len(self.boots))
        if boots[:common]!=self.boots[:common]:
            raise RuntimeError("Fixture boot history diverged")
        self.marker=marker
        if len(boots)>len(self.boots):
            self.boots=list(boots)
        self.received+=1

    def wait(self,reports,expected,challenge,timeout=60,prior_challenge=None):
        # Bounded observation includes worker startup and delivery. A slow
        # startup or exhausted retry budget still fails closed.
        deadline=time.monotonic()+timeout
        # The next phase's nonce is issued only after the previous browser
        # has been verified absent. No queued report can satisfy it.
        while True:
            remaining=deadline-time.monotonic()
            if remaining<=0:
                raise RuntimeError(f"Missing durable fixture boot evidence: {len(self.boots)}/{expected}; reports={self.received}")
            try:row=reports.get(timeout=remaining)
            except queue.Empty:
                raise RuntimeError(f"Missing durable fixture boot evidence: {len(self.boots)}/{expected}; reports={self.received}") from None
            if not isinstance(row,dict) or "challenge" not in row:
                raise RuntimeError("Missing fixture challenge")
            observed_challenge=row["challenge"]
            if observed_challenge!=challenge and (prior_challenge is None or observed_challenge!=prior_challenge):
                raise RuntimeError("Unexpected fixture challenge")
            payload={k:v for k,v in row.items() if k!="challenge"}
            if observed_challenge!=challenge:
                before=len(self.boots)
                self.observe(payload)
                if len(self.boots)!=before:
                    raise RuntimeError("Earlier phase contains additional fixture boots")
                continue
            self.observe(payload)
            if len(self.boots)>expected:
                raise RuntimeError(f"Unexpected fixture boot count: {len(self.boots)}/{expected}")
            if len(payload["boots"])==expected and len(self.boots)==expected:
                return self.summary()

    def summary(self):
        return {"marker":self.marker,"boots":list(self.boots),"reports_received":self.received}
