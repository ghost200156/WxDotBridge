"""Priority and fail-closed state transitions. No live adapters or accounts."""
import unittest
from unittest.mock import patch,Mock
from core import Store,BridgeError,RetryableNetworkError,PreSendNetworkError,ReadNetworkError,process
from demo import DemoMail,DemoWx,event,NOW
class PriorityTests(unittest.TestCase):
    def fixture(self,two=False):
        s=Store(":memory:",str.encode,bytes.decode);self.addCleanup(s.c.close)
        s.configure("fixture",NOW-20000)
        msgs=[event(message_id="a",create_time_ms=NOW-1000)]
        if two:msgs.append(event(message_id="b",create_time_ms=NOW-500))
        s.ingest({"get_updates_buf":"fixture-cursor","msgs":msgs},"demo-owner","demo-bot",NOW)
        return s,DemoMail(),DemoWx()
    def ready(self,s):
        j=s.rows("queued")[0]
        s.phase(j["rid"],"queued","reply_ready",body=s.seal("already verified reply"),inbound_id="fixture-in")
        return j["rid"]
    def test_verified_reply_is_not_blocked_by_new_pre_send_failure(self):
        s,m,w=self.fixture(two=True);rid=self.ready(s)
        with patch.object(m,"send",side_effect=PreSendNetworkError("fixture-network")) as send:
            with self.assertRaises(PreSendNetworkError):process(s,m,w,lambda:NOW)
            send.assert_called_once()
        self.assertEqual(w.out,[("fictional-context","already verified reply",rid)])
        self.assertEqual(len(s.rows("done")),1)
        self.assertEqual(len(s.rows("queued")),1)
        self.assertFalse(s.rows("mail_unknown"))
    def test_inappropriate_retryable_type_after_write_is_hard_failure(self):
        s,m,w=self.fixture()
        with patch.object(m,"send",side_effect=ReadNetworkError("wrong classification")):
            with self.assertRaises(BridgeError) as failure:process(s,m,w,lambda:NOW)
            self.assertNotIsInstance(failure.exception,RetryableNetworkError)
        self.assertEqual(len(s.rows("mail_unknown")),1)
        s2,m2,w2=self.fixture()
        self.ready(s2)
        with patch.object(w2,"send",side_effect=PreSendNetworkError("wrong classification")):
            with self.assertRaises(BridgeError) as failure:process(s2,m2,w2,lambda:NOW)
            self.assertNotIsInstance(failure.exception,RetryableNetworkError)
        self.assertEqual(len(s2.rows("wx_unknown")),1)
    def test_idle_mail_connection_released_after_last_reply(self):
        s,m,w=self.fixture();process(s,m,w,lambda:NOW)
        rid=m.sent[0][0]
        m.replies[rid]=("fixture-reply","answer")
        m.close=Mock()
        process(s,m,w,lambda:NOW)
        m.close.assert_called_once()
        self.assertEqual(len(w.out),1)
