"""Verify read-only scopes in tool discovery and actual request dispatch."""
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch
import test_managed_mcp as fixture
import mcp_adapter as m
import transaction as tx
import bridge as b

class ReadOnlyMcpTests(unittest.TestCase):
    setUp=fixture.ManagedMcpTests.setUp
    write=fixture.ManagedMcpTests.write
    stage_update=fixture.ManagedMcpTests.stage_update
    init_grant=fixture.ManagedMcpTests.init_grant

    def test_read_only_managed_denies_all_mutations(self):
        self.init_grant()
        before=(self.dest/"transaction.json").read_bytes()
        result,failed=m.invoke("dev_deployment_status",{"deployment":"fixture"},set(),{},read_managed=self.grant)
        self.assertFalse(failed)
        self.assertEqual(result["transaction"]["id"],self.args["transaction_id"])
        for name in ("activate","recover","rollback"):
            with patch.object(tx,"execute") as run, self.assertRaisesRegex(RuntimeError,"not authorized"):
                m.invoke("dev_deployment_"+name,self.args,set(),{},read_managed=self.grant)
                run.assert_not_called()
        self.assertEqual(before,(self.dest/"transaction.json").read_bytes())

    def test_standalone_read_only(self):
        eid="a"*32
        with patch.object(b,"status",return_value={"connected":False}) as status,patch.object(b,"reload") as reload:
            self.assertFalse(m.invoke("dev_extension_status",{"id":eid},set(),{},read_ids={eid})[1])
            status.assert_called_once_with(eid)
            with self.assertRaisesRegex(RuntimeError,"not authorized"):
                m.invoke("dev_extension_reload",{"id":eid,"build":"test"},set(),{},read_ids={eid})
            reload.assert_not_called()

    def test_mixed_grants_schema_is_least_privilege(self):
        a,c,d,e=("a"*32,"c"*32,"d"*32,"e"*32)
        defs={x["name"]:x["inputSchema"]["properties"] for x in m.definitions({a},{"write":c},{d},{"read":e})}
        self.assertEqual(defs["dev_extension_status"]["id"]["enum"],[a,d])
        self.assertEqual(defs["dev_extension_reload"]["id"]["enum"],[a])
        self.assertEqual(defs["dev_deployment_status"]["deployment"]["enum"],["read","write"])
        for n in ("activate","recover","rollback"):
            self.assertEqual(defs["dev_deployment_"+n]["deployment"]["enum"],["write"])

    def test_overlapping_grants_rejected(self):
        a,c="a"*32,"c"*32
        for args in (({a},{},{a},{}),(set(),{"write":a},set(),{"write":c}),
                     (set(),{"write":a},set(),{"read":a}),({a},{},set(),{"read":a})):
            with self.subTest(args=args),self.assertRaises(RuntimeError):
                m.definitions(*args)

    def test_real_stdio_read_only(self):
        self.init_grant()
        reqs=[{"jsonrpc":"2.0","id":1,"method":"tools/list"},
              {"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"dev_deployment_status","arguments":{"deployment":"fixture"}}}]
        for i,name in enumerate(("activate","recover","rollback"),3):
            reqs.append({"jsonrpc":"2.0","id":i,"method":"tools/call","params":{"name":"dev_deployment_"+name,"arguments":self.args}})
        before=(self.dest/"transaction.json").read_bytes()
        p=subprocess.run([sys.executable,str(fixture.fixture.REPO/"extensionops.py"),"mcp","--allow-managed-read","fixture:"+self.eid],
                         input="\n".join(map(json.dumps,reqs))+"\n",capture_output=True,text=True,encoding="utf8",
                         env=dict(os.environ,EXTENSIONOPS_HOME=str(self.root)),timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(p.returncode,0,p.stderr)
        out=[json.loads(line)["result"] for line in p.stdout.splitlines()]
        self.assertEqual([t["name"] for t in out[0]["tools"]],["dev_deployment_status"])
        self.assertFalse(out[1]["isError"])
        self.assertTrue(all(x["isError"] for x in out[2:]))
        self.assertEqual(before,(self.dest/"transaction.json").read_bytes())
