"""Exact task-scoped migration grants; never grant an arbitrary CLI or filesystem."""
import json
from pathlib import Path
import re
import bridge as b
import migration_cli as cli
import transaction as tx
import windows_paths as wp

PREFIX="dev_migration_"
LABEL=re.compile(r"[a-z0-9][a-z0-9-]{0,39}")

def operand(action):
    if action in cli.BUILD_ACTIONS:return "build"
    if action in cli.SOURCE_ACTIONS:return "source"
    if action in cli.DIGEST_ACTIONS:return "digest"
    return None

def parse(read,steps):
    """Read grants are LABEL:ID:TX; step grants are exact JSON objects."""
    result={}
    for item in read:
        label,eid,tid=item.split(":")
        add(result,{"deployment":label,"id":eid,"transaction_id":tid,"action":"status"})
    for item in steps:
        grant=json.loads(item)
        b.require(isinstance(grant,dict) and grant.get("action") in cli.ACTIONS[1:],"Invalid migration step grant")
        add(result,grant)
    return result

def add(result,g):
    action=g.get("action");key=operand(action)
    base={"deployment","id","transaction_id","action"}
    b.require(set(g)==base|({key} if key else set()),"Migration grant requires exact phase operands")
    label=g["deployment"];eid=b.eid_ok(g["id"]);tid=g["transaction_id"]
    b.require(isinstance(label,str) and LABEL.fullmatch(label),"Invalid migration label")
    b.require(isinstance(tid,str) and tx.TXID.fullmatch(tid),"Invalid migration transaction ID")
    if key in ("build","digest"):
        b.require(isinstance(g[key],str) and tx.DIGEST.fullmatch(g[key]),"Invalid migration grant digest")
    elif key=="source":
        b.require(isinstance(g[key],str) and str(wp.lexical(Path(g[key])))==g[key],"Exact absolute source path required")
    for existing in result.values():
        if existing["deployment"]==label or existing["id"]==eid:
            b.require((existing["deployment"],existing["id"],existing["transaction_id"])==(label,eid,tid),"Conflicting migration grants")
    scope=(action,label,tid)
    b.require(scope not in result,"Duplicate migration phase grant")
    result[scope]=dict(g)

def disjoint(scopes,ids,deployments):
    b.require(not any(g["deployment"] in deployments or g["id"] in ids or g["id"] in deployments.values() for g in scopes.values()),
              "Migration and ordinary grants must be disjoint")

def definitions(scopes):
    tools=[]
    for action in cli.ACTIONS:
        grants=[g for g in scopes.values() if g["action"]==action]
        if not grants:continue
        key=operand(action)
        required=["deployment","transaction_id"]+([key] if key else [])
        properties={k:{"type":"string","enum":sorted({g[k] for g in grants})} for k in required}
        description=("Read migration phase and current mailbox evidence without advancing." if action=="status" else
                     "Execute only the explicitly granted migration phase and exact operand. No automatic next phase or replay.")
        tools.append({"name":PREFIX+action.replace("-","_"),"description":description,
                      "inputSchema":{"type":"object","properties":properties,"required":required,"additionalProperties":False},
                      "annotations":{"readOnlyHint":action=="status"}})
    return tools

def invoke(name,a,scopes):
    action=name[len(PREFIX):].replace("_","-")
    b.require(action in cli.ACTIONS and name==PREFIX+action.replace("-","_"),"Unsupported migration tool")
    label=a.get("deployment");tid=a.get("transaction_id")
    b.require(isinstance(label,str) and isinstance(tid,str),"Exact migration binding required")
    g=scopes.get((action,label,tid))
    b.require(g is not None,"Migration phase not authorized for this task")
    key=operand(action)
    b.require(set(a)=={"deployment","transaction_id"}|({key} if key else set()),"Unexpected migration arguments")
    b.require(key is None or a[key]==g[key],"Migration operand not authorized for this task")
    kw={key:Path(g[key]) if key=="source" else g[key]} if key else {}
    value=cli.execute(action,label,g["id"],tid,**kw)
    # Successful transport is not acceptance. Observe exposes uncertainty or
    # rejection as structured state; no hidden mutation or implicit retry.
    return value,False
