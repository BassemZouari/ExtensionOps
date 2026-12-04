"""Optional real MCPorter (third-party MCP CLI) acceptance using an offline disposable deployment.

No browser launch, native registration or persistent MCP config changes.
Run with --cli pointing to the installed MCPorter JavaScript CLI.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

REPO=Path(__file__).resolve().parents[2]
p=argparse.ArgumentParser(description=__doc__)
p.add_argument("--cli",required=True,type=Path)
args=p.parse_args()
node=shutil.which("node.exe") or shutil.which("node")
assert node and args.cli.is_file()
with tempfile.TemporaryDirectory(prefix="extensionops-mcporter-") as d:
    root=Path(d)
    os.environ["EXTENSIONOPS_HOME"]=str(root/"state")
    sys.path.insert(0,str(REPO/"src/extensionops"))
    import bridge as b
    import stage as st
    import transaction as tx
    source=root/"source";source.mkdir()
    (source/"manifest.json").write_text(json.dumps({"manifest_version":3,"name":"MCPorter fixture","version":"1.0.0","background":{"service_worker":"worker.js"}}),encoding="utf8")
    worker=source/"worker.js";worker.write_text("// first",encoding="utf8")
    old=st.stage("fixture",source)
    worker.write_text("// second",encoding="utf8")
    new=st.stage("fixture",source)
    dest=tx.deployment_path("fixture")
    j=tx.journal(dest)
    config=root/"mcporter.json"
    def server(grant):
        return {"command":sys.executable,"args":[str(REPO/"extensionops.py"),"mcp",grant,"fixture:"+old["id"]],
                "env":{"EXTENSIONOPS_HOME":str(b.ROOT)}}
    config.write_text(json.dumps({"mcpServers":{"readonly":server("--allow-managed-read"),"mutable":server("--allow-managed")}}),encoding="utf8")
    def call(server,tool,values):
        r=subprocess.run([node,str(args.cli),"--config",str(config),"call",server+"."+tool,"--args",json.dumps(values),"--output","json","--timeout","30000","--no-oauth"],capture_output=True,text=True,encoding="utf8",timeout=45,creationflags=subprocess.CREATE_NO_WINDOW)
        if r.stdout.strip():
            try:result=json.loads(r.stdout)
            except ValueError:raise RuntimeError("Invalid MCPorter JSON output")
        else:result=None
        return r.returncode,result,r.stderr
    def unwrap(result):
        assert isinstance(result,dict),result
        return result
    checks=[]
    def check(name,ok):
        print(json.dumps({"name":name,"passed":bool(ok)}),flush=True)
        assert ok,name
        checks.append(name)
    before=(dest/"transaction.json").read_bytes()
    code,result,err=call("readonly","dev_deployment_status",{"deployment":"fixture"})
    check("mcporter_readonly_status",code==0 and unwrap(result)["transaction"]["id"]==j["id"])
    values={"deployment":"fixture","transaction_id":j["id"],"candidate_sha256":new["artifact_sha256"],"timeout":5}
    code,result,err=call("readonly","dev_deployment_activate",values)
    check("mcporter_readonly_mutation_denied",(code==1 and isinstance(result,dict) and result.get("isError") is True and "not authorized" in result["content"][0]["text"]) and before==(dest/"transaction.json").read_bytes())
    code,result,err=call("mutable","dev_deployment_status",{"deployment":"fixture"})
    check("mcporter_mutable_status",code==0 and unwrap(result)["transaction"]["id"]==j["id"])
    # No host enrollment: rolling back a staged candidate never touched the
    # live artifact, so it completes without claiming runtime verification.
    code,result,err=call("mutable","dev_deployment_rollback",values)
    value=unwrap(result)
    check("mcporter_offline_rollback_evidence",code==0 and value["state"]=="rolled_back" and value["runtime_changed"] is False and value["runtime_verified"] is False)
    tx.verify(dest,dest/"extension",old)
    check("old_artifact_kept_live",tx.journal(dest) is None)
    check("no_native_registration",b.registration(old["id"]) is None)
print(json.dumps({"passed":True,"checks":len(checks),"state_removed":not root.exists()}),flush=True)
