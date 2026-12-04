"""Task-scoped stdio MCP adapter for explicitly authorized development operations."""
import argparse
import json
import re
import sys
sys.dont_write_bytecode=True  # never write bytecode beside verified installed sources
import bridge as b
import transaction as tx
import migration_mcp as mm

LABEL=re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
MANAGED={"dev_deployment_status":"status","dev_deployment_activate":"activate",
         "dev_deployment_recover":"recover","dev_deployment_rollback":"rollback"}

def grants(values):
    result={}
    for value in values:
        label,sep,eid=value.partition(":")
        b.require(sep and LABEL.fullmatch(label),"Expected deployment-label:extension-id")
        b.eid_ok(eid)
        b.require(label not in result and eid not in result.values(),"Duplicate managed grant")
        result[label]=eid
    return result

def tool(name,description,properties,required):
    return {"name":name,"description":description,
            "inputSchema":{"type":"object","properties":properties,"required":required,"additionalProperties":False}}

def read_grants(allowed,managed,read_ids,read_managed):
    b.require(not (set(allowed)&set(read_ids)),"Conflicting standalone grants")
    b.require(not (set(managed)&set(read_managed)),"Conflicting managed label grants")
    b.require(not (set(managed.values())&set(read_managed.values())),"Conflicting managed identity grants")
    b.require(not ((set(allowed)|set(read_ids))&(set(managed.values())|set(read_managed.values()))),
              "Standalone and managed grants must be disjoint")
    return frozenset(allowed)|frozenset(read_ids),dict(managed,**read_managed)

def definitions(allowed,managed,read_ids=(),read_managed=None,migrations=None):
    read_managed=read_managed or {}
    ids,deployments=read_grants(allowed,managed,read_ids,read_managed)
    migrations=migrations or {}
    mm.disjoint(migrations,ids,deployments)
    tools=mm.definitions(migrations)
    if ids:
        props={"id":{"type":"string","enum":sorted(ids)}}
        tools.append(tool("dev_extension_status","Read one authorized development worker; no browser UI.",props,["id"]))
    if allowed:
        props={"id":{"type":"string","enum":sorted(allowed)}}
        tools.append(tool("dev_extension_reload","Reload a standalone authorized extension and verify its expected build. Managed deployments require transaction tools.",dict(props,build={"type":"string","pattern":"^[A-Za-z0-9._-]{1,128}$"}),["id","build"]))
    if deployments:
        props={"deployment":{"type":"string","enum":sorted(deployments)}}
        tools.append(tool("dev_deployment_status","Read the current journal for an authorized deployment. Obtain its transaction ID and new artifact digest before a mutation.",props,["deployment"]))
    if managed:
        props={"deployment":{"type":"string","enum":sorted(managed)}}
        mutation=dict(props,transaction_id={"type":"string","pattern":"^[a-f0-9]{32}$"},
                      candidate_sha256={"type":"string","pattern":"^[a-f0-9]{64}$"},
                      timeout={"type":"integer","minimum":5,"maximum":90,"default":30})
        for name,action in MANAGED.items():
            if action=="status":continue
            tools.append(tool(name,{"activate":"Activate the exact staged candidate with native runtime verification; failed activation may roll back.",
                                    "recover":"Reconcile an interrupted transaction without replaying uncertain requests.",
                                    "rollback":"Restore the prior artifact and verify its runtime; disconnected workers may require later recovery."}[action],
                              mutation,["deployment","transaction_id","candidate_sha256"]))
    return tools

def invoke(name,a,allowed,managed,read_ids=(),read_managed=None,migrations=None):
    ids,deployments=read_grants(allowed,managed,read_ids,read_managed or {})
    b.require(isinstance(a,dict),"Arguments must be an object")
    migrations=migrations or {}
    mm.disjoint(migrations,ids,deployments)
    if isinstance(name,str) and name.startswith(mm.PREFIX):return mm.invoke(name,a,migrations)
    if name in MANAGED:
        label=a.get("deployment")
        action=MANAGED[name]
        scope=deployments if action=="status" else managed
        b.require(isinstance(label,str) and label in scope,"Deployment operation not authorized for this task")
        if action=="status":
            b.require(set(a)=={"deployment"},"Unexpected arguments")
            return tx.execute(action,label,authorized_id=scope[label]),False
        required={"deployment","transaction_id","candidate_sha256"}
        b.require(required<=set(a)<=required|{"timeout"},"Missing or unexpected arguments")
        tid=a["transaction_id"];digest=a["candidate_sha256"];timeout=a.get("timeout",30)
        b.require(isinstance(tid,str) and tx.TXID.fullmatch(tid),"Exact transaction ID required")
        b.require(isinstance(digest,str) and tx.DIGEST.fullmatch(digest),"Exact candidate digest required")
        b.require(type(timeout) is int and 5<=timeout<=90,"Timeout must be 5..90 seconds")
        value=tx.execute(action,label,timeout,authorized_id=managed[label],
                         expected_transaction=tid,expected_digest=digest)
        # Return structured recovery evidence even for a failed activation.
        failed=bool(value.get("activation_error") or value.get("recovery_required") or value.get("state")=="rollback_pending")
        if action=="activate":
            failed=failed or value.get("state")!="committed" or value.get("runtime_verified") is not True
        return value,failed
    b.require(name in ("dev_extension_status","dev_extension_reload"),"Unsupported tool")
    eid=a.get("id")
    scope=ids if name=="dev_extension_status" else allowed
    b.require(isinstance(eid,str) and eid in scope,"Extension operation not authorized for this task")
    if name=="dev_extension_status":
        b.require(set(a)=={"id"},"Unexpected arguments")
        return b.status(eid),False
    b.require(set(a)=={"id","build"},"Unexpected arguments")
    return b.reload(eid,a["build"]),False

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--allow-id",action="append",default=[],help="Standalone extension ID")
    p.add_argument("--allow-managed",action="append",default=[],help="Explicit deployment-label:extension-id grant for status, activate, recover and rollback")
    p.add_argument("--allow-id-read",action="append",default=[],help="Standalone status only")
    p.add_argument("--allow-managed-read",action="append",default=[],help="Deployment-label:extension-id grant for status only")
    p.add_argument("--allow-migration-read",action="append",default=[],help="Exact LABEL:ID:TX migration status grant")
    p.add_argument("--allow-migration-step",action="append",default=[],help="Exact JSON grant for one migration phase and operand")
    args=p.parse_args()
    allowed=frozenset(b.eid_ok(x) for x in args.allow_id)
    managed=grants(args.allow_managed)
    read_ids=frozenset(b.eid_ok(x) for x in args.allow_id_read)
    read_managed=grants(args.allow_managed_read)
    migrations=mm.parse(args.allow_migration_read,args.allow_migration_step)
    if not (allowed or managed or read_ids or read_managed or migrations):p.error("At least one explicit grant required")
    tools=definitions(allowed,managed,read_ids,read_managed,migrations)
    def send(x):print(json.dumps(x,ensure_ascii=True),flush=True)
    def reply(i,r):send({"jsonrpc":"2.0","id":i,"result":r})
    def error(i,code,message):send({"jsonrpc":"2.0","id":i,"error":{"code":code,"message":message}})
    # Bound requests before JSON parsing; oversized frames are not replayed.
    while True:
        line=sys.stdin.buffer.readline(65537)
        if not line:break
        if len(line)>65536:
            error(None,-32600,"Request exceeds 64 KiB");return 1
        i=None
        try:
            x=json.loads(line)
            if not isinstance(x,dict) or x.get("jsonrpc")!="2.0" or not isinstance(x.get("method"),str):
                error(None,-32600,"Invalid request");continue
            if "id" not in x:continue
            i=x["id"]
            if type(i) not in (int,str):
                error(None,-32600,"Invalid request ID");continue
            method=x["method"];params=x.get("params",{})
            if not isinstance(params,dict):
                error(i,-32602,"Invalid parameters");continue
            if method=="initialize":
                # Advertise only the protocol implemented by this adapter.
                version=params.get("protocolVersion")
                reply(i,{"protocolVersion":version if version in ("2024-11-05","2025-03-26","2025-06-18") else "2024-11-05",
                         "capabilities":{"tools":{}},"serverInfo":{"name":"edge-dev-reload","version":"1.2.0"}})
            elif method=="ping":reply(i,{})
            elif method=="tools/list":reply(i,{"tools":tools})
            elif method=="tools/call":
                try:
                    value,failed=invoke(params.get("name"),params.get("arguments",{}),allowed,managed,read_ids,read_managed,migrations)
                    reply(i,{"content":[{"type":"text","text":json.dumps(value,ensure_ascii=True)}],"isError":failed})
                except Exception as ex:
                    reply(i,{"content":[{"type":"text","text":str(ex)[:300]}],"isError":True})
            else:error(i,-32601,"Unsupported method")
        except (ValueError,UnicodeError):
            error(None,-32700,"Parse error")
        except Exception:
            error(i,-32603,"Internal error")
    return 0
if __name__=="__main__":sys.exit(main())
