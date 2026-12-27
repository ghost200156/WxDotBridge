"""Official send response variants and continuous jobs: all HTTP mocked."""
import json,unittest
from unittest.mock import patch
from core import Store,BridgeError,process
from demo import DemoMail,NOW,event
import weixin as wx

BIND={"owner":"demo-owner","bot":"demo-bot","base":wx.DEFAULT_BASE,"token":"fake-local-token"}
RID="a"*32
class ContinuousTests(unittest.TestCase):
    def test_legal_retless_submissions_and_explicit_receipt(self):
        for result in ({},{"errcode":0},{"errmsg":""},{"message_id":"17765432109876543210"},
                       {"ret":0},{"ret":0,"errcode":0,"errmsg":"","message_id":1234567890123456}):
            with self.subTest(keys=list(result)),patch("weixin.request",return_value=result) as req:
                c=wx.WX(BIND)
                self.assertEqual(c.send("demo-ctx","reply",RID),"done" if result.get("ret")==0 else "wx_accepted_unconfirmed")
                req.assert_called_once()
                record=json.dumps(c.last_send_diagnostic)
                self.assertNotIn("17765432109876543210",record);self.assertNotIn("demo-ctx",record)
                self.assertEqual(c.last_send_diagnostic["message_id"],"present" if "message_id" in result else "missing")

    def test_error_malformed_timeout_and_cooldown_not_success(self):
        for result in ({"ret":-2},{"errcode":3},{"ret":0,"errcode":3},{"ret":"0"},{"ret":False},{"errcode":None},
                       {"msg":{"text":"secret"}},{"ret":0,"unexpected":"secret"},[],{"message_id":0},{"message_id":"secret"},{"errmsg":"error"}):
            with self.subTest(kind=type(result).__name__),patch("weixin.request",return_value=result) as req:
                c=wx.WX(BIND)
                with self.assertRaises(BridgeError):c.send("demo-ctx","reply",RID)
                req.assert_called_once()
                self.assertNotIn("secret",json.dumps(c.last_send_diagnostic))
        with patch("weixin.request",return_value={"errcode":-14}) as req:
            c=wx.WX(BIND)
            with self.assertRaises(wx.SessionPaused):c.send("demo-ctx","reply",RID)
            with self.assertRaises(wx.SessionPaused):c.poll("")
            req.assert_called_once()
            self.assertEqual(c.last_send_diagnostic["outcome"],"paused")
        with patch("weixin.request",side_effect=TimeoutError) as req:
            c=wx.WX(BIND)
            with self.assertRaises(TimeoutError):c.send("demo-ctx","reply",RID)
            req.assert_called_once()
            self.assertEqual(c.last_send_diagnostic["outcome"],"no_response")

    def make_jobs(self):
        s=Store(":memory:",str.encode,bytes.decode)
        self.addCleanup(s.c.close)
        s.configure("fixture",NOW-20000)
        m=DemoMail();c=wx.WX(BIND)
        e1=event(message_id="first",create_time_ms=NOW-1000)
        e2=event(message_id="second",create_time_ms=NOW-500)
        batch={"get_updates_buf":"demo-cursor","msgs":[e1,e2]}
        self.assertEqual(s.ingest(batch,BIND["owner"],BIND["bot"],NOW),2)
        process(s,m,c,lambda:NOW)
        for i,(rid,body) in enumerate(m.sent):m.replies[rid]=("demo-inbound-"+str(i),"demo answer")
        return s,m,c,batch

    def test_two_continuous_messages_and_replay(self):
        s,m,c,batch=self.make_jobs()
        with patch("weixin.request",side_effect=[{},{"ret":0}]) as req:
            process(s,m,c,lambda:NOW)
            self.assertEqual(len(s.rows("wx_accepted_unconfirmed")),1)
            self.assertEqual(len(s.rows("done")),1)
            self.assertEqual(len(s.rows("wx_unknown")),0)
            for stage in ("wx_accepted_unconfirmed","done"):
                j=s.rows(stage)[0];self.assertIsNone(j["ctx"]);self.assertIsNone(j["body"])
            self.assertEqual(s.ingest(batch,BIND["owner"],BIND["bot"],NOW),0)
            s.recover();process(s,m,c,lambda:NOW)
            self.assertEqual(req.call_count,2)
            self.assertEqual(len(m.sent),2)
        self.assertEqual(json.loads(s.get("last_wx_response"))["outcome"],"service_ack")

    def test_true_timeout_stops_batch_and_never_retries_unknown(self):
        s,m,c,batch=self.make_jobs()
        with patch("weixin.request",side_effect=TimeoutError) as req:
            with self.assertRaises(TimeoutError):process(s,m,c,lambda:NOW)
            self.assertEqual(req.call_count,1)
        self.assertEqual(len(s.rows("wx_unknown")),1)
        self.assertEqual(len(s.rows("reply_ready")),1)
        self.assertEqual(json.loads(s.get("last_wx_response"))["outcome"],"no_response")
        with patch("weixin.request",return_value={}) as req:
            s.recover();process(s,m,c,lambda:NOW);process(s,m,c,lambda:NOW)
            self.assertEqual(req.call_count,1)
        self.assertEqual(len(s.rows("wx_unknown")),1)
        self.assertEqual(len(s.rows("wx_accepted_unconfirmed")),1)
