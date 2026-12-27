import unittest
from unittest.mock import Mock
from core import BridgeError, RetryableNetworkError, PreSendNetworkError, ReadNetworkError, Store, process

NOW=1_800_000_000_000

class V03CoreTests(unittest.TestCase):
    def setUp(self):
        self.store=Store(":memory:",lambda x:x.encode(),lambda x:x.decode())
        self.store.configure("fixture-only",NOW-1000)
        self.wx=Mock()
        self.wx.send.return_value="done"
    def tearDown(self):
        self.store.c.close()
    def queue(self,n=1):
        messages=[{"from_user_id":"owner","to_user_id":"bot","message_type":1,"message_state":2,
                   "context_token":f"ctx{i}","message_id":i,"create_time_ms":NOW-100+i,
                   "item_list":[{"type":1,"text_item":{"text":f"/dot test{i}"}}]} for i in range(n)]
        self.store.ingest({"get_updates_buf":"cursor","msgs":messages},"owner","bot",NOW)
    def process(self,mail,stop=None):
        return process(self.store,mail,self.wx,clock=lambda:NOW,stop=stop)
    def legacy(self):
        mail=Mock(spec=["send","reply"])
        mail.send.return_value=("thread","id")
        mail.reply.return_value=None
        return mail
    def test_safe_retry_retains_original_values(self):
        self.queue()
        original=dict(self.store.rows("queued")[0])
        mail=self.legacy()
        mail.send.side_effect=PreSendNetworkError("smtp_connect")
        with self.assertRaises(RetryableNetworkError):self.process(mail)
        self.assertEqual(dict(self.store.rows("queued")[0]),original)
        self.assertEqual(self.store.get("cursor"),"cursor")
        mail.send.side_effect=None
        self.process(mail)
        mail.send.assert_called_with(original["rid"],"test0")
        self.assertEqual(len(self.store.rows("mailed")),1)
    def test_ambiguous_send_never_retried(self):
        self.queue()
        mail=self.legacy()
        mail.send.side_effect=OSError("synthetic DATA timeout")
        with self.assertRaises(OSError):self.process(mail)
        self.assertEqual(len(self.store.rows("mail_unknown")),1)
        row=self.store.rows("mail_unknown")[0]
        self.assertIsNone(row["body"]);self.assertIsNone(row["ctx"])
        self.store.recover()
        self.process(mail)
        self.assertEqual(mail.send.call_count,1)
    def test_empty_receipt_unknown(self):
        self.queue()
        mail=self.legacy()
        mail.send.return_value=("","")
        with self.assertRaises(BridgeError):self.process(mail)
        self.assertEqual(len(self.store.rows("mail_unknown")),1)
    def test_legacy_and_read_errors(self):
        self.queue()
        mail=self.legacy()
        mail.reply.side_effect=ReadNetworkError("read_timeout")
        with self.assertRaises(ReadNetworkError):self.process(mail)
        before=dict(self.store.rows("mailed")[0])
        mail.reply.side_effect=BridgeError("mime_rejected")
        with self.assertRaises(BridgeError):self.process(mail)
        self.assertEqual(dict(self.store.rows("mailed")[0]),before)
        mail.reply.side_effect=None;mail.reply.return_value=("mid","response")
        self.process(mail)
        self.assertEqual(len(self.store.rows("done")),1)
        self.assertEqual(mail.send.call_count,1)
    def test_batch_shared_context_and_complete(self):
        self.queue(2)
        visited=[];closed=[]
        mail=self.legacy()
        def batch(jobs,stop):
            try:
                for job in jobs:
                    visited.append(job["rid"])
                    yield job,("mid","response")
            finally:closed.append(True)
        mail.reply_batch=Mock(side_effect=batch)
        self.process(mail)
        self.assertEqual(len(visited),2)
        self.assertEqual(closed,[True])
        mail.reply_batch.assert_called_once()
        mail.reply.assert_not_called()
        self.assertEqual(len(self.store.rows("done")),2)
    def test_batch_cancel_stops_before_next_and_closes(self):
        self.queue(2)
        mail=self.legacy();cancelled=[];closed=[];visited=[]
        def batch(jobs,stop):
            try:
                for job in jobs:
                    visited.append(job["rid"])
                    cancelled.append(True)
                    yield job,("mid","response")
            finally:closed.append(True)
        mail.reply_batch=batch
        self.process(mail,stop=lambda:bool(cancelled))
        self.assertEqual(len(visited),1)
        self.assertEqual(closed,[True])
        self.assertEqual(len(self.store.rows("mailed")),2)
        self.wx.send.assert_not_called()
    def test_batch_error_closes_and_keeps_other_jobs(self):
        self.queue(2)
        mail=self.legacy();closed=[]
        def batch(jobs,stop):
            try:
                yield jobs[0],("mid","response")
                raise ReadNetworkError("read_timeout")
            finally:closed.append(True)
        mail.reply_batch=batch
        with self.assertRaises(ReadNetworkError):self.process(mail)
        self.assertEqual(closed,[True])
        self.assertEqual(len(self.store.rows("reply_ready")),1)
        self.assertEqual(len(self.store.rows("mailed")),1)
        self.wx.send.assert_not_called()
    def test_batch_wrong_job_rejected_and_closed(self):
        self.queue()
        mail=self.legacy();closed=[]
        def batch(jobs,stop):
            try:yield {"rid":"different"},("mid","response")
            finally:closed.append(True)
        mail.reply_batch=batch
        with self.assertRaisesRegex(BridgeError,"invalid_reply_batch_job"):self.process(mail)
        self.assertEqual(closed,[True])
        self.assertEqual(len(self.store.rows("mailed")),1)
        self.wx.send.assert_not_called()

if __name__=="__main__":unittest.main()
