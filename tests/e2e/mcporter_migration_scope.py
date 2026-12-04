"""Real MCPorter denial checks; no browser or native registration."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

p=argparse.ArgumentParser(description=__doc__)
p.add_argument("--cli",required=True,type=Path)
a=p.parse_args()
repo=Path(__file__).resolve().parents[2]
node=shutil.which("node.exe") or shutil.which("node")
assert node and a.cli.is_file()
eid="a"*32;tid="b"*32;digest="c"*64
base={"deployment":"fixture","transaction_id":tid}
with tempfile.TemporaryDirectory(prefix="eo-mcp-scope-") as d:
    root=Path(d);config=root/"mcporter.json";state=root/"state"
    def server(*flags):
        return {"command":sys.executable,"args":["-B",str(repo/"extensionops.py"),"mcp",*flags],"env":{"EXTENSIONOPS_HOME":str(state)}}
    grant=dict(base,id=eid,action="publish",digest=digest)
    config.write_text(json.dumps({"mcpServers":{"read":server("--allow-migration-read","fixture:"+eid+":"+tid),
        "write":server("--allow-migration-step",json.dumps(grant))}}),encoding="utf8")
    cases=[
        ("read.dev_migration_publish",dict(base,digest=digest),"not authorized"),
        ("write.dev_migration_activate",dict(base,digest=digest),"not authorized"),
        ("write.dev_migration_publish",dict(base,digest="d"*64),"not authorized"),
        ("write.dev_migration_publish",dict(base,transaction_id="e"*32,digest=digest),"not authorized"),
        ("write.dev_migration_publish",dict(base,digest=digest,id="p"*32),"Unexpected migration arguments"),
    ]
    for tool,values,error in cases:
        r=subprocess.run([node,str(a.cli),"--config",str(config),"call",tool,"--args",json.dumps(values),"--output","json","--timeout","30000","--no-oauth"],capture_output=True,text=True,encoding="utf8",timeout=45,creationflags=subprocess.CREATE_NO_WINDOW)
        result=json.loads(r.stdout)
        assert r.returncode!=0 and result["isError"] is True and error in result["content"][0]["text"],(tool,result)
        print(json.dumps({"tool":tool,"expected":error,"passed":True}),flush=True)
    assert not state.exists() or not any(state.iterdir())
print(json.dumps({"passed":True,"checks":len(cases),"state_removed":not root.exists()}))
