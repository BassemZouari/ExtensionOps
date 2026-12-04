"""Synthetic restart fixture evidence, independent of the manager's claims."""
import json
import queue
import re
import time

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def worker_source(endpoint):
    # A worker may be terminated between storage and HTTP delivery. Every
    # subsequent boot carries the complete durable prefix, not invented
    # replacement reports. Only fixture storage is touched.
    return """chrome.runtime.onStartup.addListener(()=>{});
(async()=>{
 const {bootEvidence: previous}=await chrome.storage.local.get('bootEvidence');
 const marker=previous===undefined?crypto.randomUUID():previous.marker;
 const boots=previous===undefined?[]:previous.boots;
 if(!Array.isArray(boots)||boots.length>=8||typeof marker!=='string')throw Error('Invalid fixture history');
 const snapshot={marker,boots:[...boots,crypto.randomUUID()],
  id:chrome.runtime.id,version:chrome.runtime.getManifest().version};
 if(previous!==undefined&&(previous.id!==snapshot.id||previous.version!==snapshot.version))throw Error('Fixture identity changed');
 await chrome.storage.local.set({bootEvidence:snapshot});
 const persisted=(await chrome.storage.local.get('bootEvidence')).bootEvidence;
 // Browser storage may return object properties in a different order.
 if(!persisted||persisted.marker!==snapshot.marker||persisted.id!==snapshot.id||
    persisted.version!==snapshot.version||!Array.isArray(persisted.boots)||
    persisted.boots.length!==snapshot.boots.length||
    !persisted.boots.every((boot,i)=>boot===snapshot.boots[i]))throw Error('Fixture storage mismatch');
 // Local networking can be briefly unavailable right after a browser
 // restart. Resend the same persisted snapshot with a freshly fetched
 // challenge a bounded number of times; never append another boot.
 for(let attempt=1;;attempt++){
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
""".replace("CHALLENGE",json.dumps(endpoint.removesuffix("/report")+"/challenge")).replace("ENDPOINT",json.dumps(endpoint))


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
        # Hosted runners can take well over 25 s to start an extension worker
        # after a browser restart; the report retries (45 x 1 s) fit inside.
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
