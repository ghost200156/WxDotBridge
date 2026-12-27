import tempfile
import sqlite3
from unittest.mock import patch
import weixin
import unittest
from pathlib import Path
from unittest.mock import Mock
from core import Store, process, fragment_reply, digest, WINDOW, BridgeError, MAX_FRAGMENTS

NOW=1800000000000
LONG=("ABC\u4e2d\u6587 \U0001f600\n"*300)
class FragmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"fixture.sqlite"
        self.s=Store(self.path,str.encode,bytes.decode)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda:self.s.c.close())
        self.s.configure("fixture",NOW-1000)
        self.msg={"from_user_id":"owner","to_user_id":"bot","message_type":1,"message_state":2,"context_token":"fixture-ctx","message_id":1,"create_time_ms":NOW-1,"item_list":[{"type":1,"text_item":{"text":"/dot fixture"}}]}
        self.s.ingest({"get_updates_buf":"c","msgs":[self.msg]},"owner","bot",NOW)
        self.mail=Mock(spec=["send","reply","close"])
        self.mail.send.return_value=("thread","sent")
        self.mail.reply.return_value=("reply",LONG)
        self.wx=Mock()
        self.wx.send.return_value="done"
    def run_pass(self,**kwargs):
        process(self.s,self.mail,self.wx,clock=lambda:NOW,**kwargs)
    def row(self):
        return self.s.c.execute("SELECT * FROM jobs").fetchone()
    def prepare(self):
        process(self.s,self.mail,self.wx,clock=lambda:NOW,stop=lambda:False,read_mail=False,send_mail=True)
        # Force processing reply then interrupt just before the WX claim.
        stop=Mock(side_effect=lambda:self.row()["phase"]=="reply_ready")
        process(self.s,self.mail,self.wx,clock=lambda:NOW,stop=stop,send_mail=False)
        self.assertEqual(self.row()["phase"],"reply_ready")
    def test_utf8_and_chinese_marker(self):
        parts=fragment_reply(LONG)
        self.assertGreater(len(parts),1)
        self.assertEqual(parts,fragment_reply(LONG))
        self.assertIn("\u672a\u6536\u9f50",parts[0])
        reconstructed="".join(part.split("\n",2 if i==0 else 1)[-1] for i,part in enumerate(parts))
        self.assertEqual(reconstructed,LONG.strip())
        for i,p in enumerate(parts):
            self.assertTrue(p.startswith(f"[{i+1}/{len(parts)}]\n"))
            self.assertLessEqual(len(p.encode()),1800)
    def test_cap_and_notice(self):
        parts=fragment_reply("\u4e2d\U0001f600"*10000)
        self.assertEqual(len(parts),MAX_FRAGMENTS)
        self.assertIn("\u5df2\u622a\u65ad",parts[-1])
        for p in parts:self.assertLessEqual(len(p.encode()),1800)
    def test_single_keeps_original_id_and_body(self):
        self.mail.reply.return_value=("reply","short body")
        rid=self.row()["rid"]
        self.run_pass()
        self.wx.send.assert_called_once_with("fixture-ctx","short body",rid)
        self.assertEqual((self.row()["fragment_count"],self.row()["fragment_next"]),(1,1))
    def test_bounded_ack_restarts_and_no_duplicates(self):
        self.run_pass(wx_budget=1)
        first=self.row()
        self.assertEqual((first["phase"],first["fragment_next"]),("reply_ready",1))
        self.assertEqual(self.wx.send.call_count,1)
        self.s.c.close();self.s=Store(self.path,str.encode,bytes.decode);self.s.recover()
        self.run_pass(send_mail=False,read_mail=False)
        self.assertEqual(self.row()["phase"],"done")
        got=[c.args for c in self.wx.send.call_args_list]
        self.assertEqual([x[1] for x in got],fragment_reply(LONG))
        self.assertEqual(len(set(x[2] for x in got)),len(got))
        self.assertEqual([x[2] for x in got],[digest("wx-fragment-v1",first["rid"],i,len(got))[:32] for i in range(len(got))])
        self.assertIsNone(self.row()["body"]);self.assertIsNone(self.row()["ctx"])
    def test_nonfinal_unconfirmed_purges_and_stops(self):
        self.wx.send.return_value="wx_accepted_unconfirmed"
        self.run_pass()
        self.assertEqual(self.row()["phase"],"wx_unknown")
        self.assertEqual(self.row()["fragment_next"],0)
        self.assertIsNone(self.row()["body"])
        self.run_pass();self.assertEqual(self.wx.send.call_count,1)
    def test_final_unconfirmed_is_terminal(self):
        count=len(fragment_reply(LONG))
        self.wx.send.side_effect=["done"]*(count-1)+["wx_accepted_unconfirmed"]
        self.run_pass()
        self.assertEqual(self.row()["phase"],"wx_accepted_unconfirmed")
        self.assertEqual(self.row()["fragment_next"],count-1)
        self.run_pass();self.assertEqual(self.wx.send.call_count,count)
    def test_network_failure_after_ack_never_continues(self):
        self.wx.send.side_effect=["done",OSError("synthetic uncertain write")]
        with self.assertRaises(OSError):self.run_pass()
        self.assertEqual((self.row()["phase"],self.row()["fragment_next"]),("wx_unknown",1))
        self.s.recover();self.run_pass()
        self.assertEqual(self.wx.send.call_count,2)
    def test_ack_lost_before_commit_recovered_unknown(self):
        # Simulate process death after an external API ACK but before ACK CAS.
        original=self.s.finish_wx
        self.s.finish_wx=Mock(side_effect=KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):self.run_pass()
        self.assertEqual(self.row()["phase"],"wx_sending")
        self.s.finish_wx=original
        self.s.recover();self.run_pass()
        self.assertEqual(self.row()["phase"],"wx_unknown")
        self.assertEqual(self.wx.send.call_count,1)
    def test_stop_before_submit_and_resume(self):
        self.prepare()
        stopped=lambda:self.row()["phase"]=="wx_sending"
        self.run_pass(stop=stopped,send_mail=False,read_mail=False)
        self.assertEqual(self.row()["phase"],"reply_ready")
        self.wx.send.assert_not_called()
        self.run_pass(send_mail=False,read_mail=False)
        self.assertEqual(self.row()["phase"],"done")
    def test_partial_expiry_and_disable(self):
        self.run_pass(wx_budget=1)
        self.s.sweep(NOW+WINDOW*1000+1)
        self.assertEqual(self.row()["phase"],"expired")
        self.assertEqual(self.row()["fragment_next"],1)
        self.assertIsNone(self.row()["body"])
    def test_partial_disable_preserves_acknowledgements(self):
        self.run_pass(wx_budget=1)
        with self.s.tx():
            self.s.record_disabled(NOW+1)
            self.s.c.execute("UPDATE jobs SET phase='disabled',body=NULL,ctx=NULL WHERE phase='reply_ready'")
        self.assertEqual((self.row()["phase"],self.row()["fragment_next"]),("disabled",1))
        self.assertIsNone(self.row()["body"])
        self.assertIsNotNone(self.s.c.execute("SELECT terminal_ms FROM job_metrics").fetchone()[0])
        self.run_pass();self.assertEqual(self.wx.send.call_count,1)
    def test_old_db_migration_preserves_reply(self):
        oldpath=Path(self.tmp.name)/"legacy.sqlite"
        c=sqlite3.connect(oldpath)
        rid="b"*32
        c.execute("CREATE TABLE jobs(rid TEXT PRIMARY KEY,dedup TEXT UNIQUE,created INTEGER,phase TEXT,ctx BLOB,body BLOB,thread TEXT,sent_id TEXT,inbound_id TEXT)")
        c.execute("INSERT INTO jobs(rid,dedup,created,phase,ctx,body) VALUES(?,?,?,?,?,?)",(rid,"legacy",NOW-1,"reply_ready",b"ctx",b"bounded reply"))
        c.commit();c.close()
        migrated=Store(oldpath,str.encode,bytes.decode)
        try:
            self.assertIsNone(migrated.rows("reply_ready")[0]["fragment_count"])
            process(migrated,self.mail,self.wx,clock=lambda:NOW,send_mail=False,read_mail=False)
            self.wx.send.assert_called_once_with("ctx","bounded reply",rid)
            self.assertEqual(migrated.rows("done")[0]["fragment_next"],1)
        finally:migrated.c.close()
    def test_cleanup_does_not_mask_pause(self):
        def interaction(kind,payload):
            if kind=="clear_qr":raise RuntimeError("fixture cleanup")
        with patch("weixin._pair",side_effect=weixin.SessionPaused()):
            with self.assertRaises(weixin.SessionPaused):weixin.pair(interact=interaction)
    def test_legacy_reply_ready_old_format(self):
        rid=self.row()["rid"]
        self.s.phase(rid,"queued","reply_ready",body=self.s.seal("old bounded text"))
        self.assertIsNone(self.row()["fragment_count"])
        self.run_pass(send_mail=False,read_mail=False)
        self.wx.send.assert_called_once_with("fixture-ctx","old bounded text",rid)

if __name__=="__main__":unittest.main()
