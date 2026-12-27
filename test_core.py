import contextlib, io, json, os, pathlib, unittest
from unittest.mock import patch
from core import BridgeError,WINDOW,Store,accepted,process,render_reply
from bridge import main,live,config
from demo import DemoMail,DemoWx,NOW,event

class CoreTests(unittest.TestCase):
    def setUp(self):
        self.s=Store(":memory:",str.encode,bytes.decode);self.s.configure("one",NOW-30_000)
        self.m=DemoMail();self.w=DemoWx()
    def tearDown(self):self.s.c.close()
    def ingest(self,*msgs):
        return self.s.ingest({"get_updates_buf":"cursor","msgs":list(msgs)},"demo-owner","demo-bot",NOW)
    def runone(self,now=NOW):process(self.s,self.m,self.w,lambda:now)
    def test_reopen_on_disk_no_duplicate(self):
        import tempfile
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            p=pathlib.Path(tmp)/"test.db";s=Store(p,str.encode,bytes.decode);s.configure("id",NOW-5_000)
            batch={"get_updates_buf":"saved","msgs":[event()]}
            self.assertEqual(s.ingest(batch,"demo-owner","demo-bot",NOW),1)
            j=s.rows("queued")[0];s.phase(j["rid"],"queued","mail_sending");s.c.close()
            s=Store(p,str.encode,bytes.decode);s.recover()
            self.assertEqual(s.get("cursor"),"saved")
            self.assertEqual(s.ingest(batch,"demo-owner","demo-bot",NOW),0)
            self.assertEqual(len(s.rows("mail_unknown")),1)
            self.assertFalse(s.rows("queued"));s.c.close()
    def test_entry(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:main(["demo"])
        self.assertIn("没有联网",out.getvalue())
    def test_finite(self):
        self.assertEqual(self.ingest(event(),event()),1);self.runone()
        rid,txt=self.m.sent[0];self.assertEqual(txt,"今晚复习什么？")
        self.m.replies[rid]=("r","ok");self.runone();self.runone()
        self.assertEqual(self.w.out,[("fictional-context","ok",rid)])
        self.assertIsNone(self.s.rows("done")[0]["body"])
    def test_missing_bad_owner_group_time_format(self):
        bads=[{"message_type":2},{"group_id":"room"},{"to_user_id":"else"},{"from_user_id":"notowner"},
              {"delete_time_ms":1},{"context_token":""},{"message_state":1},{"message_id":None},
              {"create_time_ms":NOW-31_000},{"create_time_ms":NOW+61_000},{"item_list":[]},
              {"item_list":[{"type":2,"image_item":{}}]},
              {"item_list":[{"type":1,"text_item":{"text":"not a command"}}]},
              {"item_list":[{"type":1,"text_item":{"text":"/dot "+"汉"*3000}}]},
              {"item_list":[{"type":1,"text_item":{"text":"/dot x"},"ref_msg":{"x":1}}]},
              {"item_list":[{"type":1,"text_item":{"text":"/dot "}}]}]
        for changes in bads:
            with self.subTest(changes=list(changes)):
                self.assertEqual(self.ingest(event(**changes)),0)
    def test_wrong_config(self):
        with self.assertRaises(BridgeError):self.s.configure("two",NOW)
    def test_cursor_no_drop(self):
        with self.assertRaises(BridgeError):
            self.s.ingest({"msgs":[event()]},"demo-owner","demo-bot",NOW)
        self.assertFalse(self.s.get("cursor"))
    def test_disable_and_reenable(self):
        self.ingest(event())
        with contextlib.redirect_stdout(io.StringIO()): live("disable",None,self.s)
        self.assertFalse(self.s.get("enabled_since"))
        self.assertEqual(len(self.s.rows("disabled")),1)
        with self.assertRaises(BridgeError):self.ingest(event())
    def test_mail_unknown(self):
        self.ingest(event())
        with patch.object(self.m,"send",side_effect=TimeoutError) as f:
            with self.assertRaises(TimeoutError):self.runone()
            self.runone();self.assertEqual(f.call_count,1)
        self.assertEqual(len(self.s.rows("mail_unknown")),1)
    def test_wx_unknown_and_recover(self):
        self.ingest(event());self.runone();rid=self.m.sent[0][0];self.m.replies[rid]=("fake","ok")
        with patch.object(self.w,"send",side_effect=TimeoutError) as f:
            with self.assertRaises(TimeoutError):self.runone()
            self.runone();self.assertEqual(f.call_count,1)
        self.assertEqual(len(self.s.rows("wx_unknown")),1)
        self.ingest(event(message_id=2));j=self.s.rows("queued")[0]
        self.s.phase(j["rid"],"queued","mail_sending");self.s.recover()
        self.assertEqual(len(self.s.rows("mail_unknown")),1)
    def test_expiry(self):
        self.ingest(event());self.runone();self.m.replies[self.m.sent[0][0]]=("reply","ok")
        self.runone(NOW+WINDOW*1000);self.assertEqual(self.w.out,[]);self.assertTrue(self.s.rows("expired"))
    def test_long_reply_limits(self):
        self.assertLessEqual(len(render_reply("好"*3000).encode()),1800)
    def test_non_windows_live_rejected(self):
        if os.name=="nt":self.skipTest("Windows intentionally allowed")
        with self.assertRaises(BridgeError):main(["run"])

