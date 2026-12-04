"""Managed MCP authorization and shared transaction boundary regressions."""
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch
import test_transaction as fixture
import mcp_adapter as m
import bridge as b
import transaction as tx

class ManagedMcpTests(unittest.TestCase):
    setUp=fixture.TransactionTests.setUp
    write=fixture.TransactionTests.write
    stage_update=fixture.TransactionTests.stage_update
    receipt=fixture.TransactionTests.receipt

    def init_grant(self):
        self.eid=self.old["id"]
        self.grant={"fixture":self.eid}
        p=patch.object(b,"ROOT",self.root);p.start();self.addCleanup(p.stop)
        p=patch.object(b,"CHANNELS",self.root/"channels");p.start();self.addCleanup(p.stop)
        self.new=self.stage_update()
        j=tx.journal(self.dest)
        self.args={"deployment":"fixture","transaction_id":j["id"],"candidate_sha256":self.new["artifact_sha256"],"timeout":5}

    def test_scope_and_stale_guards_do_not_mutate(self):
        self.init_grant()
        before=(self.dest/"transaction.json").read_bytes()
        for args,grant,message in [
            (dict(self.args,deployment="other"),self.grant,"not authorized"),
            (self.args,{"fixture":"a"*32 if self.eid!="a"*32 else "b"*32},"identity not authorized"),
            (dict(self.args,transaction_id="0"*32),self.grant,"Stale transaction"),
            (dict(self.args,candidate_sha256="0"*64),self.grant,"Stale transaction"),
            (dict(self.args,timeout=True),self.grant,"Timeout"),
            (dict(self.args,path="unapproved"),self.grant,"unexpected arguments")]:
            with self.subTest(message=message),patch.object(b,"_reload_locked") as reload:
                with self.assertRaisesRegex(RuntimeError,message):
                    m.invoke("dev_deployment_activate",args,frozenset(),grant)
                reload.assert_not_called()
            self.assertEqual((self.dest/"transaction.json").read_bytes(),before)

    def test_authorized_status_and_commit_then_replay_refused(self):
        self.init_grant()
        result,failed=m.invoke("dev_deployment_status",{"deployment":"fixture"},set(),self.grant)
        self.assertFalse(failed);self.assertEqual(result["transaction"]["id"],self.args["transaction_id"])
        with patch.object(tx,"wait_connected",return_value={"build":self.old["build"]}),patch.object(b,"_reload_locked",side_effect=self.receipt) as reload:
            result,failed=m.invoke("dev_deployment_activate",self.args,set(),self.grant)
            self.assertFalse(failed)
            self.assertEqual(result["artifact"]["build"],self.new["build"])
            self.assertIs(result["runtime_verified"],True)
            with self.assertRaisesRegex(RuntimeError,"Stale transaction"):
                m.invoke("dev_deployment_activate",self.args,set(),self.grant)
            reload.assert_called_once()

    def test_failed_activation_retains_recovery_evidence(self):
        self.init_grant()
        with patch.object(tx,"wait_connected",side_effect=RuntimeError("Disconnected")):
            result,failed=m.invoke("dev_deployment_activate",self.args,set(),self.grant)
        self.assertTrue(failed);self.assertEqual(result["state"],"staged")
        self.assertIn("activation_error",result);self.assertIs(result["changed"],False)
        # The same exact grant can retry once the worker is connected.
        with patch.object(tx,"wait_connected",return_value={"build":self.old["build"]}),patch.object(b,"_reload_locked",side_effect=self.receipt):
            result,failed=m.invoke("dev_deployment_activate",self.args,set(),self.grant)
        self.assertFalse(failed);self.assertEqual(result["state"],"committed")

    def test_runtime_failure_after_swap_is_recoverable(self):
        self.init_grant()
        def reload(eid,build,timeout):
            if build==self.new["build"]:raise RuntimeError("Injected runtime failure")
            raise RuntimeError("Disconnected during rollback")
        with patch.object(tx,"wait_connected",return_value={"build":self.old["build"]}),patch.object(b,"_reload_locked",side_effect=reload):
            result,failed=m.invoke("dev_deployment_activate",self.args,set(),self.grant)
        self.assertTrue(failed);self.assertEqual(result["state"],"rollback_pending")
        with patch.object(tx,"wait_connected",return_value={"build":self.old["build"]}),patch.object(b,"_reload_locked",side_effect=self.receipt):
            result,failed=m.invoke("dev_deployment_recover",self.args,set(),self.grant)
        self.assertFalse(failed);self.assertEqual(result["state"],"rolled_back")

    def test_rollback_exact_candidate(self):
        self.init_grant()
        with patch.object(tx,"wait_connected",return_value={"build":self.old["build"]}),patch.object(b,"_reload_locked",side_effect=self.receipt):
            result,failed=m.invoke("dev_deployment_rollback",self.args,set(),self.grant)
        self.assertFalse(failed);self.assertEqual(result["artifact"]["build"],self.old["build"])

    def test_duplicate_and_invalid_grants(self):
        for grants in [["../bad:"+("a"*32)],["fixture:bad"],["fixture:"+("a"*32),"fixture:"+("b"*32)],["first:"+("a"*32),"second:"+("a"*32)]]:
            with self.assertRaises(RuntimeError):m.grants(grants)

    def test_real_stdio_scope_and_protocol(self):
        self.init_grant()
        env=dict(os.environ,EXTENSIONOPS_HOME=str(self.root))
        cmds=[{"jsonrpc":"2.0","id":i,"method":method,"params":params} for i,(method,params) in enumerate([
            ("initialize",{"protocolVersion":"unknown"}),
            ("tools/list",{}),
            ("tools/call",{"name":"dev_deployment_status","arguments":{"deployment":"fixture"}}),
            ("tools/call",{"name":"dev_extension_status","arguments":{"id":self.eid}}),
            ("tools/call",{"name":"dev_deployment_activate","arguments":dict(self.args,transaction_id="0"*32)})],1)]
        proc=subprocess.run([sys.executable,str(fixture.REPO/"extensionops.py"),"mcp","--allow-managed","fixture:"+self.eid],
                            input="\n".join(map(json.dumps,cmds))+"\n",capture_output=True,text=True,encoding="utf8",timeout=30,env=env,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(proc.returncode,0,proc.stderr)
        out=[json.loads(line)["result"] for line in proc.stdout.splitlines()]
        self.assertEqual(out[0]["protocolVersion"],"2024-11-05")
        self.assertEqual({x["name"] for x in out[1]["tools"]},set(m.MANAGED))
        self.assertFalse(out[2]["isError"])
        self.assertTrue(out[3]["isError"])
        self.assertTrue(out[4]["isError"])
        self.assertEqual(tx.journal(self.dest)["id"],self.args["transaction_id"])

    def test_oversized_frame_refused(self):
        p=subprocess.run([sys.executable,str(fixture.REPO/"extensionops.py"),"mcp","--allow-id","a"*32],input=b" "*65537+b"\n",capture_output=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(p.returncode,1)
        self.assertEqual(json.loads(p.stdout)["error"]["code"],-32600)
