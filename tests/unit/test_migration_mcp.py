"""Phase-specific MCP authorization and dispatch."""
import json
import unittest
from unittest.mock import patch
import test_migration_cli
import migration_mcp as mm
import mcp_adapter as adapter

class MigrationMcpTests(unittest.TestCase):
    def setUp(self):
        self.eid="a"*32;self.tid="b"*32;self.digest="c"*64
        self.base={"deployment":"fixture","id":self.eid,"transaction_id":self.tid}
        self.args={"deployment":"fixture","transaction_id":self.tid}
        self.read=["fixture:"+self.eid+":"+self.tid]
    def grant(self,action,**kw):return json.dumps(dict(self.base,action=action,**kw))
    def invoke(self,action,scopes,**kw):
        return adapter.invoke("dev_migration_"+action,dict(self.args,**kw),set(),{},migrations=scopes)
    def test_read_only_scope(self):
        scopes=mm.parse(self.read,[])
        self.assertEqual([x["name"] for x in adapter.definitions(set(),{},migrations=scopes)],["dev_migration_status"])
        with patch.object(mm.cli,"execute",return_value={"state":"idle"}) as call:
            self.assertFalse(self.invoke("status",scopes)[1])
            call.assert_called_once_with("status","fixture",self.eid,self.tid)
            with self.assertRaisesRegex(RuntimeError,"not authorized"):self.invoke("activate",scopes,digest=self.digest)
            call.assert_called_once()
    def test_phase_operand_pinned(self):
        scopes=mm.parse([], [self.grant("publish",digest=self.digest)])
        with patch.object(mm.cli,"execute",return_value={"state":"published"}) as call:
            for action,kw in (("activate",{"digest":self.digest}),("publish",{"digest":"d"*64}),("publish",{"digest":self.digest,"timeout":90}),("publish",{"digest":self.digest,"id":"p"*32})):
                with self.subTest(action=action,kw=kw),self.assertRaises(RuntimeError):self.invoke(action,scopes,**kw)
            call.assert_not_called()
            self.invoke("publish",scopes,digest=self.digest)
            call.assert_called_once_with("publish","fixture",self.eid,self.tid,digest=self.digest)
    def test_wrong_transaction_and_label(self):
        scopes=mm.parse(self.read,[])
        for args in (dict(self.args,transaction_id="d"*32),dict(self.args,deployment="other")):
            with self.assertRaisesRegex(RuntimeError,"not authorized"):
                adapter.invoke("dev_migration_status",args,set(),{},migrations=scopes)
    def test_scope_conflicts(self):
        for steps in ([self.grant("status")],[self.grant("publish",digest=self.digest),self.grant("publish",digest=self.digest)],
                      [json.dumps(dict(self.base,action="publish",digest=self.digest,unexpected=True))],
                      [json.dumps(dict(self.base,action="prepare",build=self.digest,transaction_id="e"*32))]):
            with self.subTest(steps=steps),self.assertRaises(RuntimeError):mm.parse(self.read,steps)
        scopes=mm.parse(self.read,[])
        for ids,managed in (({self.eid},{}),(set(),{"other":self.eid}),(set(),{"fixture":"p"*32})):
            with self.assertRaisesRegex(RuntimeError,"disjoint"):adapter.definitions(ids,managed,migrations=scopes)
    def test_uncertain_observation_not_claimed_as_success(self):
        scopes=mm.parse([], [self.grant("observe-runtime",digest=self.digest)])
        result={"state":"activation_uncertain","runtime_verified":False}
        with patch.object(mm.cli,"execute",return_value=result):
            self.assertEqual(self.invoke("observe_runtime",scopes,digest=self.digest),(result,False))

    def test_rebind_requires_separate_exact_digest_grant(self):
        readonly=mm.parse(self.read,[])
        with self.assertRaisesRegex(RuntimeError,"not authorized"):
            self.invoke("rebind_runtime",readonly,digest=self.digest)
        scopes=mm.parse([], [self.grant("rebind-runtime",digest=self.digest)])
        with patch.object(mm.cli,"execute",return_value={"state":"runtime_rebound","application_healthy":False}) as call:
            with self.assertRaisesRegex(RuntimeError,"operand not authorized"):
                self.invoke("rebind_runtime",scopes,digest="d"*64)
            with self.assertRaisesRegex(RuntimeError,"not authorized"):
                self.invoke("health",scopes,digest=self.digest)
            self.assertFalse(self.invoke("rebind_runtime",scopes,digest=self.digest)[1])
            call.assert_called_once_with("rebind-runtime","fixture",self.eid,self.tid,digest=self.digest)
