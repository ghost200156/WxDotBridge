import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from core import Store, process, PreSendNetworkError, WINDOW
from task_metrics import read_recent

NOW=1800000000000
class TaskMetricsTests(unittest.TestCase):
    def setUp(self):
        self.s=Store(":memory:",lambda x:x.encode(),lambda x:x.decode())
        self.s.configure("fixture",NOW-1000)
    def tearDown(self):
        self.s.c.close()
    def queue(self,mid=1):
        return self.s.ingest({"get_updates_buf":"c","msgs":[{"from_user_id":"owner","to_user_id":"bot","message_type":1,
          "message_state":2,"context_token":"hidden-ctx","message_id":mid,"create_time_ms":NOW-1,
          "item_list":[{"type":1,"text_item":{"text":"/dot hidden-body"}}]}]},"owner","bot",NOW)
    def test_durations_and_only_safe_fields(self):
        self.queue(); rid=self.s.rows("queued")[0]["rid"]
        self.s.phase(rid,"queued","mail_sending",now=NOW+10)
        self.s.phase(rid,"mail_sending","mailed",now=NOW+20)
        self.s.phase(rid,"mailed","reply_ready",now=NOW+50)
        self.s.phase(rid,"reply_ready","wx_sending",now=NOW+60)
        self.s.finish_wx(rid,"done",None,now=NOW+70)
        self.assertEqual(read_recent(self.s.c,"submitted"),[dict(rid=rid,created_ms=NOW-1,phase="done",mail_ms=20,reply_ms=30,return_ms=20,total_ms=70,retries=0,fragment_count=1,fragment_next=1,reply_matched=True,input_kind="unknown")])
    def test_old_schema_read_and_migration(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"fixture.sqlite"
            old=sqlite3.connect(p)
            old.execute("CREATE TABLE jobs(rid TEXT PRIMARY KEY,dedup TEXT UNIQUE,created INTEGER,phase TEXT,ctx BLOB,body BLOB,thread TEXT,sent_id TEXT,inbound_id TEXT)")
            rid="a"*32
            old.execute("INSERT INTO jobs(rid,dedup,created,phase) VALUES(?,?,?,?)",(rid,"fixture",NOW,"mailed")); old.commit()
            first=read_recent(old)
            self.assertIsNone(first[0]["retries"])
            self.assertIsNone(first[0]["mail_ms"])
            self.assertIsNone(old.execute("SELECT name FROM sqlite_master WHERE name='job_metrics'").fetchone())
            old.close()
            migrated=Store(p,lambda s:s.encode(),lambda s:s.decode())
            try:
                self.assertEqual(read_recent(migrated.c),first)
                migrated.phase(rid,"mailed","reply_ready",now=NOW+4)
                migrated.phase(rid,"reply_ready","wx_sending",now=NOW+6)
                migrated.finish_wx(rid,"done",None,now=NOW+10)
                row=read_recent(migrated.c)[0]
                self.assertIsNone(row["mail_ms"]);self.assertIsNone(row["reply_ms"]);self.assertIsNone(row["total_ms"])
                self.assertEqual(row["return_ms"],6)
            finally:migrated.c.close()
    def test_negative_clock_not_invented(self):
        self.queue();rid=self.s.rows("queued")[0]["rid"]
        self.s.phase(rid,"queued","mail_sending",now=NOW+20)
        self.s.phase(rid,"mail_sending","mailed",now=NOW+10)
        self.assertIsNone(read_recent(self.s.c)[0]["mail_ms"])
    def test_precise_cancel_and_dedup_cleanup(self):
        self.queue();row=self.s.rows("queued")[0];rid=row["rid"]
        self.assertFalse(self.s.cancel_queued(rid[:8],NOW+1))
        self.assertTrue(self.s.cancel_queued(rid,NOW+2))
        cancelled=self.s.rows("cancelled")[0]
        self.assertIsNone(cancelled["body"]); self.assertIsNone(cancelled["ctx"]);self.assertEqual(cancelled["dedup"],row["dedup"])
        self.assertFalse(self.s.cancel_queued(rid,NOW+3))
        self.assertEqual(self.queue(),0)
        self.assertEqual(read_recent(self.s.c,"closed")[0]["total_ms"],2)
        self.s.sweep(NOW+7*WINDOW*1000+10)
        self.assertEqual(self.s.c.execute("SELECT COUNT(*) FROM job_metrics").fetchone()[0],0)
    def test_claim_prevents_cancel_and_disable_mark(self):
        self.queue();rid=self.s.rows("queued")[0]["rid"]
        self.s.phase(rid,"queued","mail_sending",now=NOW+1)
        self.assertFalse(self.s.cancel_queued(rid,NOW+2))
        with self.s.tx():
            self.s.record_disabled(NOW+3)
            self.s.c.execute("UPDATE jobs SET phase='disabled',body=NULL,ctx=NULL")
        self.assertEqual(read_recent(self.s.c,"closed")[0]["total_ms"],3)
    def test_split_passes_and_retry_metrics(self):
        self.queue()
        mail=Mock(spec=["send","reply","close"])
        wx=Mock();wx.send.return_value="done"
        mail.send.return_value=("thread","message");mail.reply.return_value=("reply","result")
        process(self.s,mail,wx,clock=lambda:NOW+1,send_mail=False,read_mail=False)
        mail.send.assert_not_called();mail.reply.assert_not_called()
        mail.send.side_effect=PreSendNetworkError("synthetic")
        with self.assertRaises(PreSendNetworkError):
            process(self.s,mail,wx,clock=lambda:NOW+2,read_mail=False)
        self.assertEqual(read_recent(self.s.c,"pending")[0]["retries"],1)
        mail.send.side_effect=None
        process(self.s,mail,wx,clock=lambda:NOW+3,read_mail=False)
        mail.reply.assert_not_called()
        process(self.s,mail,wx,clock=lambda:NOW+4,send_mail=False)
        self.assertEqual(mail.send.call_count,2)
        wx.send.assert_called_once()
        row=read_recent(self.s.c)[0]
        self.assertEqual(row["phase"],"done");self.assertEqual(row["retries"],1)
    def test_limits_and_filter_allowlist(self):
        for i in range(110):self.queue(i)
        self.assertEqual(len(read_recent(self.s.c,limit=999)),100)
        with self.assertRaises(ValueError):read_recent(self.s.c,"' OR 1=1")
        with self.assertRaises(ValueError):read_recent(self.s.c,limit=0)
        self.assertFalse(read_recent(self.s.c,"attention"))

if __name__=="__main__":unittest.main()
